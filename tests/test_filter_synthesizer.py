"""The active-filter circuit type in the synthesizer (issue #491).

``synthesize(circuit_type="filter")`` builds one op-amp with a
resistor-capacitor network around it: a Sallen-Key filter, whose op-amp is a
unity-gain follower, or a multiple-feedback filter, whose op-amp inverts,
each as a low-pass or a high-pass (#546) around a one-stage, a two-stage or a
buffered two-stage (#545) single-ended op-amp.  The op-amp's devices keep the names they have in that op-amp, and with the op-amp sized and
the network set for a cutoff, the circuit filters in ngspice.
"""
from __future__ import annotations

import math
import re
from dataclasses import replace
from functools import cache

import pytest

from circuitgenome.sizer import SizingSpec, load_tech
from circuitgenome.sizer.opamp.embedded import (
    equivalent_opamp,
    recognize_embedded_opamp,
    size_embedded_opamp,
)
from circuitgenome.sizer.spice.netlist import dut, inject_sizes, parse_subckt
from circuitgenome.sizer.spice.ngspice import ngspice_available, run_capture
from circuitgenome.sizer.spice.rig import iref_sink, supply_and_bias
from circuitgenome.synthesizer import synthesize, to_flat_spice
from circuitgenome.synthesizer.loader import load_circuit_type, load_modules

SALLEN_KEY, MFB = "sallen_key_lowpass", "mfb_lowpass"
SALLEN_KEY_HP, MFB_HP = "sallen_key_highpass", "mfb_highpass"
LOWPASS_SHAPES, HIGHPASS_SHAPES = (SALLEN_KEY, MFB), (SALLEN_KEY_HP, MFB_HP)
ONE_STAGE, TWO_STAGE, BUFFERED = "one_stage", "two_stage", "two_stage_buffered"

#: Supply, input rest level, and the cutoff and corner shape (Butterworth) the
#: hand-set networks aim at.
VDD, VCM, F_CUTOFF, Q = 3.3, 1.65, 10e3, 1 / math.sqrt(2)

#: The op-amp's spec: its inputs rest at VCM, and it is a hundred times faster
#: than the cutoff, so the network sets the response.
OPAMP_SPEC = SizingSpec(vdd=VDD, vss=0.0, ibias=20e-6, cl=5e-12, gain_min_db=30,
                        gbw_min_hz=100 * F_CUTOFF, vcm_v=VCM)

#: An op-amp with enough gain to hold a follower's gain at one: an NMOS pair
#: into a PMOS mirror, and its two-stage form.
MIRROR = {"input_pair": "differential_pair_nmos", "load": "active_load_pmos",
          "tail_current": "current_mirror_tail_nmos"}
TWO_STAGE_MIRROR = {**MIRROR, "compensation": "miller_cap",
                    "second_stage": "common_source_pmos"}
BUFFERED_MIRROR = {**TWO_STAGE_MIRROR, "output_stage": "common_drain_pmos"}


def _network(shape: str, r_ohm: float) -> tuple[dict[str, float], dict[str, float]]:
    """A network's resistors and capacitors for ``F_CUTOFF`` and ``Q``, with
    every resistor equal (so the multiple-feedback gain is −1).

    A high-pass network is the dual: every capacitor equal, at
    ``1/(2π·F_CUTOFF·r_ohm)``, and the two resistors spread about ``r_ohm``.

    :param shape: ``SALLEN_KEY``, ``MFB`` or one of their high-pass forms.
    :param r_ohm: the resistance of every resistor of a low-pass network, or
        the one a high-pass network's capacitors are sized against.
    :returns: ``(resistors, capacitors)`` by device reference.
    """
    c = 1 / (2 * math.pi * F_CUTOFF * r_ohm)        # √(c1·c2)
    if shape in HIGHPASS_SHAPES:
        # Q = ½·√(r2/r1) for a Sallen-Key, ⅓·√(r2/r1) for a multiple-feedback.
        capacitors, ratio = (("c1", "c2"), 2 * Q) if shape == SALLEN_KEY_HP \
            else (("c1", "c2", "c3"), 3 * Q)
        return ({"r1_filter_network": r_ohm / ratio, "r2_filter_network": r_ohm * ratio},
                {f"{name}_filter_network": c for name in capacitors})
    if shape == SALLEN_KEY:                          # Q = ½·√(c1/c2)
        resistors, ratio = ("r1", "r2"), 2 * Q
    else:                                            # Q = ⅓·√(c1/c2)
        resistors, ratio = ("r1", "r2", "r3"), 3 * Q
    return ({f"{r}_filter_network": r_ohm for r in resistors},
            {"c1_filter_network": c * ratio, "c2_filter_network": c / ratio})


@cache
def _circuits(shape: str, stages: str):
    """Every circuit of one filter template, built once.

    :param shape: ``SALLEN_KEY``, ``MFB`` or one of their high-pass forms.
    :param stages: ``ONE_STAGE``, ``TWO_STAGE`` or ``BUFFERED``.
    :returns: the circuits.
    """
    return tuple(synthesize({"topology": f"{shape}_{stages}"}, circuit_type="filter"))


def _circuit(shape: str, stages: str, variants: dict[str, str]):
    """The circuit of a template with the given op-amp variants.

    :param shape: ``SALLEN_KEY``, ``MFB`` or one of their high-pass forms.
    :param stages: ``ONE_STAGE``, ``TWO_STAGE`` or ``BUFFERED``.
    :param variants: slot name -> variant name.
    :returns: the circuit.
    """
    return next(c for c in _circuits(shape, stages)
                if all(c.variant_map[s].name == v for s, v in variants.items()))


def _device(circuit, ref: str):
    """One device of a circuit.

    :param circuit: the circuit.
    :param ref: the device's reference in the netlist.
    :returns: the device.
    """
    return next(d for r, d in circuit.devices if r == ref)


# --- structure ---------------------------------------------------------------

def test_filter_modules_add_their_networks_to_the_op_amp_pool():
    modules, topologies = load_circuit_type("filter")
    assert [t.name for t in topologies] == [
        "sallen_key_lowpass_one_stage", "sallen_key_lowpass_two_stage",
        "mfb_lowpass_one_stage", "mfb_lowpass_two_stage",
        "sallen_key_lowpass_two_stage_buffered", "mfb_lowpass_two_stage_buffered",
        "sallen_key_highpass_one_stage", "sallen_key_highpass_two_stage",
        "mfb_highpass_one_stage", "mfb_highpass_two_stage",
        "sallen_key_highpass_two_stage_buffered", "mfb_highpass_two_stage_buffered"]
    assert [v.name for v in modules["sallen_key_network"]] == ["sallen_key_lowpass"]
    assert [v.name for v in modules["mfb_network"]] == ["mfb_lowpass"]
    assert [v.name for v in modules["sallen_key_highpass_network"]] == \
        ["sallen_key_highpass"]
    assert [v.name for v in modules["mfb_highpass_network"]] == ["mfb_highpass"]
    assert [v.name for v in modules["input_pair"]] == \
        [v.name for v in load_modules()["input_pair"]]


@pytest.mark.parametrize("shape", [*LOWPASS_SHAPES, *HIGHPASS_SHAPES])
def test_one_filter_per_op_amp(shape):
    """Each shape has one network, so a template builds exactly one filter
    per op-amp of the template it embeds."""
    assert len(_circuits(shape, ONE_STAGE)) == len(synthesize({"topology": "one_stage_opamp"})) == 54
    assert len(_circuits(shape, TWO_STAGE)) == \
        len(synthesize({"topology": "two_stage_opamp_single_ended"})) == 324
    assert len(_circuits(shape, BUFFERED)) == \
        len(synthesize({"topology": "two_stage_opamp_buffered_single_ended"})) == 648


def test_only_the_sallen_key_low_pass_has_no_vcm_port():
    """Its input's own DC level reaches the op-amp through the two
    resistors.  The others take the level from the port."""
    assert _circuits(SALLEN_KEY, ONE_STAGE)[0].external_ports == \
        ["ibias", "in", "out", "vdd!", "gnd!"]
    for shape in (MFB, SALLEN_KEY_HP, MFB_HP):
        assert _circuits(shape, TWO_STAGE)[0].external_ports == \
            ["ibias", "in", "out", "vcm", "vdd!", "gnd!"]


@pytest.mark.parametrize("shape", [*LOWPASS_SHAPES, *HIGHPASS_SHAPES])
@pytest.mark.parametrize("stages", [ONE_STAGE, TWO_STAGE, BUFFERED])
def test_the_op_amp_inside_is_the_op_amp_the_template_embeds(shape, stages):
    """Built from the filter's variants, it is an op-amp the synthesizer
    builds, with the same device names as in the filter."""
    filt = _circuits(shape, stages)[0]
    topology, opamp = equivalent_opamp(filt)
    assert opamp in synthesize({"topology": topology.name})
    assert {ref for ref, _ in opamp.devices} < {ref for ref, _ in filt.devices}


@pytest.mark.parametrize("stages, inverting, other", [(ONE_STAGE, "m2", "m1"),
                                                      (TWO_STAGE, "m1", "m2"),
                                                      (BUFFERED, "m1", "m2")])
def test_a_sallen_key_op_amp_is_a_follower(stages, inverting, other):
    """Its inverting input is on its output, and the network drives the
    other.  A one-stage op-amp inverts from ``in2`` (``m2``); a second stage
    inverts once more, so a two-stage op-amp inverts from ``in1`` (``m1``),
    and the follower of a buffered one does not invert."""
    for circuit in _circuits(SALLEN_KEY, stages):
        assert _device(circuit, f"{inverting}_input_pair").terminals["g"] == "out"
        assert _device(circuit, f"{other}_input_pair").terminals["g"] == "net_ampin"
        assert _device(circuit, "c2_filter_network").terminals["p"] == "net_ampin"


@pytest.mark.parametrize("stages, inverting, other", [(ONE_STAGE, "m2", "m1"),
                                                      (TWO_STAGE, "m1", "m2"),
                                                      (BUFFERED, "m1", "m2")])
def test_a_multiple_feedback_op_amp_inverts(stages, inverting, other):
    """The network drives its inverting input, and its other input is on
    ``vcm``."""
    for circuit in _circuits(MFB, stages):
        assert _device(circuit, f"{inverting}_input_pair").terminals["g"] == "net_ampin"
        assert _device(circuit, f"{other}_input_pair").terminals["g"] == "vcm"
        assert _device(circuit, "r2_filter_network").terminals["t2"] == "out"


@pytest.mark.parametrize("stages, inverting, other", [(ONE_STAGE, "m2", "m1"),
                                                      (TWO_STAGE, "m1", "m2"),
                                                      (BUFFERED, "m1", "m2")])
def test_a_high_pass_filter_wires_its_op_amp_as_its_low_pass_twin(stages, inverting, other):
    """A Sallen-Key high-pass is a follower and a multiple-feedback one
    inverts, on the same op-amp inputs as the low-pass forms."""
    for circuit in _circuits(SALLEN_KEY_HP, stages):
        assert _device(circuit, f"{inverting}_input_pair").terminals["g"] == "out"
        assert _device(circuit, f"{other}_input_pair").terminals["g"] == "net_ampin"
    for circuit in _circuits(MFB_HP, stages):
        assert _device(circuit, f"{inverting}_input_pair").terminals["g"] == "net_ampin"
        assert _device(circuit, f"{other}_input_pair").terminals["g"] == "vcm"


def test_a_high_pass_network_blocks_dc_from_the_input():
    """Only a capacitor touches ``in``, so the network sets the op-amp
    input's DC level itself: a Sallen-Key's ``r2`` ties it to ``vcm`` (not to
    ground, where no op-amp input could rest), and a multiple-feedback's
    ``r2`` ties it to the output, which the feedback holds at ``vcm``."""
    for shape in HIGHPASS_SHAPES:
        circuit = _circuits(shape, ONE_STAGE)[0]
        on_input = [ref for ref, d in circuit.devices if "in" in d.terminals.values()]
        assert on_input == ["c1_filter_network"]
    sallen_key = _circuits(SALLEN_KEY_HP, ONE_STAGE)[0]
    assert _device(sallen_key, "r2_filter_network").terminals == \
        {"t1": "net_ampin", "t2": "vcm"}
    mfb = _circuits(MFB_HP, ONE_STAGE)[0]
    assert _device(mfb, "r2_filter_network").terminals == {"t1": "net_ampin", "t2": "out"}
    assert _device(mfb, "r1_filter_network").terminals["t2"] == "gnd!"


@pytest.mark.parametrize("shape", [SALLEN_KEY, MFB])
def test_a_buffered_filters_output_is_its_followers(shape):
    """The second stage drives only the follower (``net_ampout``); the
    follower drives the filter's output and, through it, the network."""
    for circuit in _circuits(shape, BUFFERED):
        follower = next(d for ref, d in circuit.devices
                        if ref.endswith("_output_stage") and d.terminals["g"] == "net_ampout")
        assert follower.terminals["s"] == "out"
        assert not any("net_ampout" in d.terminals.values() for ref, d in circuit.devices
                       if ref.endswith("_filter_network"))


# --- simulation (requires ngspice) -------------------------------------------

def ngspice(test):
    """Mark ``test`` ``spice`` and skip it when ngspice is not on PATH."""
    skip = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
    return pytest.mark.spice(skip(test))


def _response(circuit, shape: str, r_ohm: float, freqs: tuple[float, ...]) -> dict:
    """Size a filter and read its output level and its gain at some frequencies.

    The op-amp is sized by the op-amp sizer to ``OPAMP_SPEC`` and the network
    set by :func:`_network`.

    :param circuit: a filter circuit.
    :param shape: its shape, ``SALLEN_KEY``, ``MFB`` or a high-pass form.
    :param r_ohm: the resistance of every network resistor.
    :param freqs: the frequencies to read the gain at, in Hz.
    :returns: ``{"out": DC level in V, <frequency>: gain in dB, ...}``; empty
        when ngspice prints nothing.
    """
    tech = load_tech("gf180mcu")
    sizing = size_embedded_opamp(recognize_embedded_opamp(circuit), tech, OPAMP_SPEC)
    resistors, capacitors = _network(shape, r_ohm)
    sizing = replace(sizing, resistors={**sizing.resistors, **resistors},
                     capacitors={**sizing.capacitors, **capacitors})
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    netmap = {"ibias": "ibias", "in": "in", "out": "out", "vcm": "vcm",
              "vdd!": "vdd", "gnd!": "0"}
    deck = (dut(tech, name, inject_sizes(body, sizing)).replace("__PORTS__", " ".join(ports))
            + supply_and_bias(VDD, OPAMP_SPEC.ibias, sink=iref_sink(body))
            + f"Vin in 0 dc {VCM} ac 1\nVcm vcm 0 dc {VCM}\nCl out 0 {OPAMP_SPEC.cl}\n"
            + f"Xdut {' '.join(netmap[p] for p in ports)} {name}\n"
            + ".control\nop\nprint v(out)\nac dec 50 100 100meg\n"
            + "".join(f"meas ac g{i} find vdb(out) at={f}\n" for i, f in enumerate(freqs))
            + ".endc\n.end\n")
    text = run_capture(deck) or ""
    found = {m.group(1): float(m.group(2))
             for m in re.finditer(r"^(v\(out\)|g\d+)\s*=\s*([-\d.eE+]+)", text, re.M)}
    if "v(out)" not in found or any(f"g{i}" not in found for i in range(len(freqs))):
        return {}
    return {"out": found["v(out)"], **{f: found[f"g{i}"] for i, f in enumerate(freqs)}}


@ngspice
@pytest.mark.parametrize("shape, stages, variants, r_ohm", [
    # Large resistors beside a one-stage op-amp: its output resistance, about
    # 1/gm, lets the signal leak past it through a Sallen-Key's c1, and a
    # multiple-feedback's r2 loads its output and takes its gain.
    (SALLEN_KEY, ONE_STAGE, MIRROR, 1e6),
    (SALLEN_KEY, TWO_STAGE, TWO_STAGE_MIRROR, 200e3),
    (MFB, ONE_STAGE, MIRROR, 2e6),
    (MFB, TWO_STAGE, TWO_STAGE_MIRROR, 200e3),
    (SALLEN_KEY, BUFFERED, BUFFERED_MIRROR, 200e3),
    (MFB, BUFFERED, BUFFERED_MIRROR, 200e3),
])
def test_a_sized_filter_passes_low_frequencies_and_blocks_high_ones(shape, stages,
                                                                    variants, r_ohm):
    """Unity gain in the passband, 3 dB down at the cutoff (the Butterworth
    corner), and falling 40 dB per decade above it."""
    gain = _response(_circuit(shape, stages, variants), shape, r_ohm,
                     (1e3, F_CUTOFF, 10 * F_CUTOFF))
    assert gain[1e3] == pytest.approx(0.0, abs=0.5)
    assert gain[F_CUTOFF] - gain[1e3] == pytest.approx(-3.0, abs=1.0)
    assert gain[10 * F_CUTOFF] - gain[1e3] == pytest.approx(-40.0, abs=3.0)


@ngspice
@pytest.mark.parametrize("shape, stages, variants, r_ohm", [
    (SALLEN_KEY_HP, ONE_STAGE, MIRROR, 1e6),
    (SALLEN_KEY_HP, TWO_STAGE, TWO_STAGE_MIRROR, 200e3),
    (MFB_HP, TWO_STAGE, TWO_STAGE_MIRROR, 200e3),
    (SALLEN_KEY_HP, BUFFERED, BUFFERED_MIRROR, 200e3),
    (MFB_HP, BUFFERED, BUFFERED_MIRROR, 200e3),
])
def test_a_sized_high_pass_filter_passes_high_frequencies_and_blocks_low_ones(
        shape, stages, variants, r_ohm):
    """Unity gain a decade above the cutoff, 3 dB down at the cutoff (the
    Butterworth corner), and 40 dB down a decade below it."""
    gain = _response(_circuit(shape, stages, variants), shape, r_ohm,
                     (F_CUTOFF / 10, F_CUTOFF, 10 * F_CUTOFF))
    assert gain[10 * F_CUTOFF] == pytest.approx(0.0, abs=0.5)
    assert gain[F_CUTOFF] - gain[10 * F_CUTOFF] == pytest.approx(-3.0, abs=1.0)
    assert gain[F_CUTOFF / 10] - gain[10 * F_CUTOFF] == pytest.approx(-40.0, abs=3.0)


@ngspice
@pytest.mark.parametrize("shape", [*LOWPASS_SHAPES, *HIGHPASS_SHAPES])
def test_every_one_stage_filter_simulates(shape):
    """Each circuit reaches an operating point with its output inside the
    rails, and its AC sweep completes.  Whether it meets a filter spec depends
    on its op-amp, which the filter sizer checks (#492)."""
    for circuit in _circuits(shape, ONE_STAGE):
        response = _response(circuit, shape, 1e6, (1e3,))
        assert 0.0 <= response.get("out", -1.0) <= VDD, circuit.name
        assert math.isfinite(response[1e3]), circuit.name
