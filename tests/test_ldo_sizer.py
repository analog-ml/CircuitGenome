"""The LDO sizer at DC (issue #389, PR 2 of 3).

The pass device is sized to stay saturated at dropout, the divider to set
``vout``, and the error amplifier by the op-amp sizer.  The predicted DC
readings are checked against ngspice on a resistor-load and a mirror-load
error amplifier.
"""
from __future__ import annotations

import math
import re
from dataclasses import replace
from functools import cache

import pytest

from circuitgenome.sizer import load_tech
from circuitgenome.sizer.devices.gmid_lut import GmIdLut
from circuitgenome.sizer.devices.gmid_model import GmIdModel
from circuitgenome.sizer.ldo import LDO_METRICS, LdoSpec, load_ldo_spec, size_ldo
from circuitgenome.sizer.ldo.error_amp import (
    error_amp_spec,
    gate_range,
    output_window,
    size_error_amp,
)
from circuitgenome.sizer.ldo.pass_device import (
    PASS_REF,
    VDSAT_FRACTION,
    size_divider,
    size_pass_device,
)
from circuitgenome.sizer.opamp.gmid.intent import intent_for_tech
from circuitgenome.sizer.opamp.verify.rig import _iref_sink, _rig
from circuitgenome.sizer.spice.netlist import dut, inject_sizes, parse_subckt
from circuitgenome.sizer.spice.ngspice import ngspice_available, run_capture
from circuitgenome.synthesizer import synthesize, to_flat_spice

#: The LDO benchmark's operating point (#384): 3.3 V in, 1.8 V out.
SPEC = LdoSpec(vdd=3.3, vref=1.2, vout=1.8, iload_min=10e-6, iload_max=5e-3,
               cl=1e-6, esr=0.1, ibias=20e-6, dropout_max_v=0.3,
               loop_gain_min_db=40)


@cache
def _tech():
    return load_tech("gf180mcu")


@cache
def _model():
    tech = _tech()
    return GmIdModel(tech, GmIdLut(tech.gmid_lut), intent_for_tech(tech.name).role_policy())


@cache
def _circuit(input_pair, load, tail):
    """The LDO built from an error amplifier's three variants."""
    return next(c for c in synthesize(circuit_type="ldo")
                if (c.variant_map["input_pair"].name, c.variant_map["load"].name,
                    c.variant_map["tail_current"].name) == (input_pair, load, tail))


MIRROR_EA = ("differential_pair_nmos", "active_load_pmos", "current_mirror_tail_nmos")
RESISTOR_EA = ("differential_pair_nmos", "resistor_load_vdd", "current_mirror_tail_nmos")
PMOS_EA = ("differential_pair_pmos", "active_load_nmos", "current_mirror_tail_pmos")


# --- the spec ---------------------------------------------------------------

def test_spec_refuses_an_operating_point_it_cannot_regulate():
    with pytest.raises(ValueError, match="vref < vout < vdd"):
        replace(SPEC, vout=1.0)
    with pytest.raises(ValueError, match="iload_min < iload_max"):
        replace(SPEC, iload_min=1e-2)


def test_spec_loader_refuses_an_op_amp_spec(tmp_path):
    path = tmp_path / "spec.yaml"
    path.write_text("vdd: 3.3\nvref: 1.2\nvout: 1.8\niload_min: 1.0e-5\n"
                    "iload_max: 5.0e-3\ncl: 1.0e-6\nesr: 0.1\nibias: 2.0e-5\n")
    assert load_ldo_spec(path) == replace(SPEC, dropout_max_v=None, loop_gain_min_db=None)
    path.write_text(path.read_text() + "gain_min_db: 60\n")
    with pytest.raises(ValueError, match="Not LDO spec fields: gain_min_db"):
        load_ldo_spec(path)


def test_every_metric_names_a_spec_bound():
    assert all(hasattr(SPEC, m.spec_field) for m in LDO_METRICS)


# --- the pass device and the divider ---------------------------------------

def test_pass_device_stays_saturated_at_dropout():
    """At iload_max its Vdsat fits under the dropout budget's fraction, at the
    strongest inversion that does, and it carries the load and the bleed."""
    model, s = _model(), size_pass_device(_model(), SPEC)
    lut, l_um = model.lut, model.tech.length.min
    assert abs(s.vds_sat_v) <= VDSAT_FRACTION * SPEC.dropout_max_v
    assert s.ids_a == pytest.approx(SPEC.iload_max + SPEC.i_bleed)
    gm_id = lut.min_gm_id_for_vdsat("pmos", l_um, VDSAT_FRACTION * SPEC.dropout_max_v)
    assert s.w_um == pytest.approx(s.ids_a / lut.id_per_w("pmos", gm_id, l_um), rel=1e-3)
    assert s.fingers == math.ceil(s.w_um / model.tech.width.max)


def test_pass_device_refuses_a_dropout_below_the_table():
    with pytest.raises(ValueError, match="below what"):
        size_pass_device(_model(), replace(SPEC, dropout_max_v=0.02))


def test_divider_sets_vout_at_the_bleed_current():
    r = size_divider(SPEC)
    r1, r2 = r["r1_feedback_network"], r["r2_feedback_network"]
    assert SPEC.vref * (1 + r1 / r2) == pytest.approx(SPEC.vout)
    assert SPEC.vout / (r1 + r2) == pytest.approx(SPEC.i_bleed)


# --- the error amplifier's spec and swing ----------------------------------

def test_error_amp_spec_sits_between_vref_and_the_pass_gate():
    model = _model()
    pass_sizing = size_pass_device(model, SPEC)
    ea = error_amp_spec(model, pass_sizing, SPEC)
    assert ea.vcm == SPEC.vref
    assert ea.vout_level == pytest.approx(SPEC.vdd - abs(pass_sizing.vgs_v))
    assert ea.cl == pytest.approx(model.cgg("pmos", pass_sizing.w_um, pass_sizing.l_um,
                                            pass_sizing.ids_a))
    assert ea.output_swing_max_v == gate_range(model, pass_sizing, SPEC)[1]
    # The error amplifier makes up what the pass device and divider lack.
    assert 0 < ea.gain_min_db < SPEC.loop_gain_min_db


def test_gate_range_spans_fully_on_at_dropout_to_nearly_off_at_light_load():
    low, high = gate_range(_model(), size_pass_device(_model(), SPEC), SPEC)
    assert 0 < low < SPEC.vout + SPEC.dropout_max_v
    assert low < high < SPEC.vdd


def test_a_pmos_input_error_amp_cannot_turn_the_pass_device_off():
    """A PMOS pair's output tops out about one Vgs above vref, short of the
    gate level that turns the pass device down to iload_min."""
    result = size_ldo(_circuit(*PMOS_EA), _tech(), SPEC)
    assert not result.bias_feasible
    assert any("turns the pass device down to iload_min" in w for w in result.warnings)


def test_an_nmos_input_error_amp_reaches_the_pass_gate():
    result = size_ldo(_circuit(*MIRROR_EA), _tech(), SPEC)
    assert result.bias_feasible, result.warnings
    assert set(result.transistors) >= {PASS_REF, "m1_input_pair", "m2_load"}
    assert set(result.resistors) >= {"r1_feedback_network", "r2_feedback_network"}
    assert result.margins["loop_gain_db"] == pytest.approx(
        result.metrics["loop_gain_db"] - SPEC.loop_gain_min_db)


# --- the predictions against ngspice ---------------------------------------

def ngspice(test):
    """Mark ``test`` ``spice`` and skip it when ngspice is not on PATH."""
    skip = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
    return pytest.mark.spice(skip(test))


def _op(name, ports, body, vdd, iload, probes):
    """A DC operating point of a sized LDO, started near regulation.

    The ideal load sink has no DC path, so ngspice can otherwise settle on a
    dead state with ``vout`` far below ground; the nodeset starts it at the
    regulated levels.  The tight tolerances keep the millivolt differences the
    regulation readings take above the solver's convergence noise.
    """
    netmap = {"ibias": "ibias", "vref": "vref", "vout": "vout", "vdd!": "vdd", "gnd!": "0"}
    deck = (dut(_tech(), name, body).replace("__PORTS__", " ".join(ports))
            + _rig(vdd, SPEC.ibias, sink=_iref_sink(body))
            + f"Vref vref 0 dc {SPEC.vref}\nIload vout 0 dc {iload}\n"
            + f".nodeset v(vout)={SPEC.vout} v(xdut.fb)={SPEC.vref}\n"
            + ".options reltol=1e-6 vntol=1e-9 abstol=1e-15\n"
            + f"Xdut {' '.join(netmap[p] for p in ports)} {name}\n.control\nop\n"
            + "".join(f"print v({p})\n" for p in probes) + ".endc\n.end\n")
    text = run_capture(deck) or ""
    return {m.group(1): float(m.group(2))
            for m in re.finditer(r"^v\(([\w.]+)\)\s*=\s*([-\d.eE+]+)", text, re.M)}


def _measured(circuit, result, iload):
    """Loop gain, line and load regulation of a sized LDO, from ngspice.

    :returns: ``(loop gain in dB, line regulation in V/V, load regulation in Ω)``.
    """
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    body = inject_sizes(body, result)

    def vout(vdd, i):
        return _op(name, ports, body, vdd, i, ["vout"])["vout"]

    # Central differences: 0.1 V of supply, 10 % of the load current.
    line = abs(vout(SPEC.vdd + 0.1, iload) - vout(SPEC.vdd - 0.1, iload)) / 0.2
    load = abs(vout(SPEC.vdd, 1.1 * iload) - vout(SPEC.vdd, 0.9 * iload)) / (0.2 * iload)
    base = _op(name, ports, body, SPEC.vdd, iload, ["xdut.fb"])
    # Open the loop at the error amplifier's fb input and step that input.
    opened = [line_.replace(" fb ", " ea_in ", 1) if line_.startswith("m1_input_pair")
              else line_ for line_ in body]
    fb = [_op(name, ports, opened + [f"Vin ea_in 0 dc {base['xdut.fb'] + step}"],
              SPEC.vdd, iload, ["xdut.fb"])["xdut.fb"] for step in (-1e-4, 1e-4)]
    gain = -(fb[1] - fb[0]) / 2e-4
    return 20 * math.log10(gain), line, load


@ngspice
@pytest.mark.parametrize("variants", [RESISTOR_EA, MIRROR_EA], ids=["resistor", "mirror"])
def test_dc_readings_match_ngspice(variants):
    """Loop gain within 2 dB at both loads; line and load regulation within
    30 % at iload_max, where they are reported."""
    circuit = _circuit(*variants)
    result = size_ldo(circuit, _tech(), SPEC)
    measured = {iload: _measured(circuit, result, iload)
                for iload in (SPEC.iload_min, SPEC.iload_max)}
    assert result.metrics["loop_gain_db"] == pytest.approx(
        min(gain for gain, _, _ in measured.values()), abs=2.0)
    _, line, load = measured[SPEC.iload_max]
    assert result.metrics["line_reg_v_per_v"] == pytest.approx(line, rel=0.3)
    assert result.metrics["load_reg_v_per_a"] == pytest.approx(load, rel=0.3)


# --- the theory page's worked example (docs/theory/ldo_sizing.rst) ---------

def test_docs_ldo_sizing_worked_example():
    """Every number the page quotes for the LDO benchmark on GF180."""
    model, lut = _model(), _model().lut
    l_um = model.tech.length.min
    gm_id = lut.min_gm_id_for_vdsat("pmos", l_um, VDSAT_FRACTION * SPEC.dropout_max_v)
    assert (gm_id, round(lut.id_per_w("pmos", gm_id, l_um) * 1e6, 2)) == (7.5, 4.77)
    p = size_pass_device(model, SPEC)
    assert (round(p.w_um), p.fingers, round(p.vds_sat_v * 1e3), round(abs(p.vgs_v), 3)) == \
        (1050, 11, 236, 0.945)
    assert {k: round(v / 1e3) for k, v in size_divider(SPEC).items()} == \
        {"r1_feedback_network": 120, "r2_feedback_network": 240}
    ea = error_amp_spec(model, p, SPEC)
    assert (round(ea.vout_level, 3), round(ea.cl * 1e12, 2), round(ea.gain_min_db, 1)) == \
        (2.355, 0.97, 9.8)
    gm = model.gm("pmos", p.w_um, p.l_um, p.ids_a)
    g_out = model.gds("pmos", p.w_um, p.l_um, p.ids_a, vds=SPEC.vdd - SPEC.vout) \
        + SPEC.i_bleed / SPEC.vout
    assert (round(gm * 1e3, 1), round(g_out * 1e3, 3), round(gm / g_out, 1),
            round(20 * math.log10(gm / g_out), 1)) == (37.5, 0.775, 48.4, 33.7)
    assert tuple(round(v, 2) for v in gate_range(model, p, SPEC)) == (1.16, 2.72)
    windows = {}
    for variants in (MIRROR_EA, PMOS_EA):
        circuit, sized = size_error_amp(_circuit(*variants), _tech(), ea)
        windows[variants] = tuple(round(v, 2) for v in output_window(
            circuit, sized.transistors, ea))
    assert windows[MIRROR_EA] == (0.49, 3.13)
    assert windows[PMOS_EA][1] == 2.01
