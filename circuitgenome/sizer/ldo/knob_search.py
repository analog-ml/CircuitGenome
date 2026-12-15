"""The knob search for an LDO: search the LDO sizer's own design knobs for a
sizing SPICE accepts.

The retarget loop (:mod:`~circuitgenome.sizer.ldo.retarget`) moves the
targets the LDO sizer is given.  The knob search turns the choices it makes
on its own instead (:class:`~.sizer.LdoIntent`), and lets it work out the
rest.  An LDO's knobs (:func:`ldo_knobs`) are:

* the error amplifier's block knobs, the op-amp's own
  (:func:`~circuitgenome.sizer.opamp.knob_space.circuit_knobs`): each block's
  channel length and, where it is a fixed choice, its gm/Id;
* ``pass_device.l_mult`` and ``pass_device.vdsat_fraction``: the pass
  device's channel length, and how much of the dropout budget its ``Vdsat``
  may use, which sets its width;
* ``buffer.gm_id`` and ``buffer.current_ratio``, on a buffered template: the
  pass-gate follower's gm/Id and its share of the bias current;
* ``compensation.zero_ratio`` and ``compensation.esr_zero_fraction``, on a
  two-stage template whose compensation has a series resistor: where the
  compensation's zero and the heavy-load crossover sit
  (:mod:`~circuitgenome.sizer.ldo.compensation`);
* ``compensation.pass_crossover_ratio``, on a capacitor-less template: how
  far below its second pole the loop's crossover sits;
* ``ibias``: the error amplifier's bias current, where the sizer's
  phase-margin loop starts.

Each runs from half to twice its default, within what the technology allows.
:func:`knob_search_ldo` runs the op-amp's search
(:func:`~circuitgenome.sizer.opamp.knob_search.search_knobs`) on them with the
LDO's sizer, benches and metric table.  :doc:`/theory/knob_search` explains
the search.
"""
from __future__ import annotations

import math
import zlib
from collections.abc import Callable

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..devices.gmid_lut import GmIdLut
from ..models import SizingResult, TechParams
from ..opamp.embedded import EmbeddedOpamp, recognize_embedded_opamp
from ..opamp.knob_search import KnobSearchResult, require_scikit_learn, search_knobs
from ..opamp.knob_space import Knob, circuit_knobs, decode_knobs, knob_around
from ..opamp.models import SizingSpec
from .buffer import has_buffer
from .compensation import compensates_pass_device, compensation_refs
from .models import LDO_METRICS, LdoSpec
from .sizer import LdoIntent, size_ldo
from .verify import simulate_ldo

#: The knob that replaces the spec's ``ibias``.
BIAS_KNOB = "ibias"


def _own_knob_limits(circuit: SynthesizedCircuit,
                     tech: TechParams) -> dict[str, tuple[float, float]]:
    """The knobs the LDO sizer adds to the error amplifier's, each with the
    smallest and largest value the technology allows.

    A knob ``"<block>.<field>"`` is the :class:`~.sizer.LdoIntent` field
    ``<block>_<field>``.

    :param circuit: the LDO circuit; only a buffered one has the buffer's
        knobs, only a two-stage one whose compensation network has a resistor
        and a capacitor that network's two, and only a capacitor-less one the
        pass device's compensation's.
    :param tech: the technology, for its length and gm/Id limits.
    :returns: knob name -> ``(floor, ceiling)``.
    """
    limits = {"pass_device.l_mult": (1.0, tech.length.max / tech.length.min),
              "pass_device.vdsat_fraction": (0.0, 1.0)}
    if has_buffer(circuit):
        axis = GmIdLut(tech.gmid_lut).gm_id_axis
        limits["buffer.gm_id"] = (float(axis[0]), float(axis[-1]))
        limits["buffer.current_ratio"] = (0.0, math.inf)
    if compensates_pass_device(circuit):
        limits["compensation.pass_crossover_ratio"] = (1.0, math.inf)
    elif None not in compensation_refs(circuit):
        limits["compensation.zero_ratio"] = (1.0, math.inf)
        limits["compensation.esr_zero_fraction"] = (0.0, 1.0)
    return limits


def ldo_knobs(circuit: SynthesizedCircuit, error_amp: EmbeddedOpamp, tech: TechParams,
              spec: LdoSpec) -> list[Knob]:
    """The knobs of one LDO, with their ranges.

    :param circuit: the LDO circuit.
    :param error_amp: its recognised error amplifier.
    :param tech: the technology; it needs a gm/Id table.
    :param spec: the LDO spec, whose ``ibias`` is the bias knob's default.
    :returns: the error amplifier's block knobs, then the LDO's own, then the
        bias current.  A two-stage error amplifier's stage current ratio is
        no knob: the LDO sizer leaves it at the op-amp spec's default.
    """
    # Only the block knobs are kept, and they do not read the spec.
    opamp_spec = SizingSpec(vdd=spec.ea_vdd, vss=spec.vss, ibias=spec.ibias, cl=spec.cl)
    knobs = [k for k in circuit_knobs(error_amp.fbr, error_amp.topology, tech, opamp_spec)
             if "." in k.name]
    defaults = LdoIntent()
    knobs += [knob_around(name, getattr(defaults, _intent_field(name)), floor, ceiling)
              for name, (floor, ceiling) in _own_knob_limits(circuit, tech).items()]
    return knobs + [knob_around(BIAS_KNOB, spec.ibias)]


def _intent_field(knob_name: str) -> str:
    """The :class:`~.sizer.LdoIntent` field one of the LDO's own knobs sets.

    :param knob_name: ``"<block>.<field>"``.
    :returns: ``"<block>_<field>"``.
    """
    return knob_name.replace(".", "_")


def decode_ldo_knobs(circuit: SynthesizedCircuit, knobs: list[Knob], values: list[float],
                     spec: LdoSpec, tech: TechParams) -> tuple[LdoIntent, LdoSpec]:
    """The intent and spec that size an LDO at one knob vector.

    :param circuit: the LDO circuit.
    :param knobs: its knobs (:func:`ldo_knobs`).
    :param values: one value per knob.
    :param spec: the LDO spec.
    :param tech: the technology, whose own intent is the error amplifier's
        starting point.
    :returns: ``(intent, spec)``: the :class:`~.sizer.LdoIntent` with the
        knobbed choices replaced, and the spec with ``ibias`` replaced.
    """
    own = _own_knob_limits(circuit, tech)
    setting = dict(zip(knobs, values))
    rest = {knob: value for knob, value in setting.items() if knob.name not in own}
    error_amp_intent, knob_spec = decode_knobs(list(rest), list(rest.values()), spec, tech)
    return LdoIntent(error_amp=error_amp_intent,
                     **{_intent_field(knob.name): value
                        for knob, value in setting.items() if knob.name in own}), knob_spec


def size_ldo_knob_setting(circuit: SynthesizedCircuit, error_amp: EmbeddedOpamp,
                          tech: TechParams, spec: LdoSpec, knobs: list[Knob],
                          values: list[float]) -> tuple[SizingResult | None, str]:
    """Size an LDO at one knob setting, and say whether the sizer itself
    rejects it.

    :param circuit: the LDO circuit.
    :param error_amp: its recognised error amplifier.
    :param tech: the technology.
    :param spec: the LDO spec; the bias knob replaces its ``ibias`` only in
        the spec the sizer is given.
    :param knobs: the LDO's knobs.
    :param values: one value per knob.
    :returns: ``(sizing, "")``; ``(sizing, "sizing failed")`` or ``(sizing,
        "not bias-feasible")`` when the sizer rejects it; ``(None, "sizing
        raised")`` when the sizer raised.
    """
    intent, knob_spec = decode_ldo_knobs(circuit, knobs, values, spec, tech)
    try:
        sizing = size_ldo(circuit, tech, knob_spec, intent=intent, error_amp=error_amp)
    except Exception:   # a knob setting the sizer cannot handle
        return None, "sizing raised"
    if not sizing.transistors or sizing.solver_status != "GMID":
        return sizing, "sizing failed"
    if not sizing.bias_feasible:
        return sizing, "not bias-feasible"
    return sizing, ""


def knob_search_ldo(
    circuit: SynthesizedCircuit,
    tech: TechParams,
    spec: LdoSpec,
    netlist_text: str,
    start: SizingResult,
    start_measured: dict,
    budget: int,
    *,
    simulate: Callable[[str, SizingResult, TechParams, LdoSpec], dict] = simulate_ldo,
) -> KnobSearchResult:
    """Search an LDO's design knobs for a sizing that meets ``spec``.

    An LDO has no SPICE bias gate, so every pick the sizer finds
    bias-feasible is measured.

    :param circuit: the LDO circuit, as ``synthesize(circuit_type="ldo")``
        builds it.
    :param tech: the technology to size and simulate in.
    :param spec: the spec; every point is judged against it.
    :param netlist_text: the unsized flat netlist the benches read; its text
        also seeds the search.
    :param start: the sizing at the default knobs and ``spec``, already
        bias-feasible.
    :param start_measured: its measurement.
    :param budget: the most measured points, the start included.
    :param simulate: measures a sizing; ngspice's
        :func:`~.verify.simulate_ldo` unless a test injects one.
    :returns: the best point, the start when none beats it, and the trace.
    :raises RuntimeError: when scikit-learn is not installed.
    """
    require_scikit_learn()
    error_amp = recognize_embedded_opamp(circuit)
    knobs = ldo_knobs(circuit, error_amp, tech, spec)
    return search_knobs(
        knobs, spec, start, start_measured, budget, zlib.crc32(netlist_text.encode()),
        size=lambda values: size_ldo_knob_setting(circuit, error_amp, tech, spec,
                                                  knobs, values),
        measure=lambda sizing: (simulate(netlist_text, sizing, tech, spec), ""),
        metrics=LDO_METRICS)
