"""The knob search on an LDO (``sizer/ldo/knob_search.py``, issue #401).

``knob_search_ldo`` runs the search of ``sizer/opamp/knob_search.py`` over the
LDO sizer's own design choices (``LdoIntent``) with the LDO's metric table.
The first tests check the knobs and what each one moves in a sizing; the next
run the search with the real sizer and a fake bench; the last ones run
ngspice on the LDO benchmark.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("sklearn", reason="the knob search needs circuitgenome[optimize]")

from circuitgenome.designer import designer as designer_module  # noqa: E402
from circuitgenome.designer.designer import _evaluate_ldo  # noqa: E402
from circuitgenome.sizer.ldo import (  # noqa: E402
    LDO_METRICS,
    LdoIntent,
    knob_search_ldo,
    load_ldo_spec,
    simulate_ldo,
    size_ldo,
)
from circuitgenome.sizer.ldo.buffer import (  # noqa: E402
    BUFFER_CURRENT_RATIO,
    FOLLOWER_GM_ID,
    FOLLOWER_REF,
)
from circuitgenome.sizer.ldo.knob_search import (  # noqa: E402
    decode_ldo_knobs,
    ldo_knobs,
    size_ldo_knob_setting,
)
from circuitgenome.sizer.ldo.pass_device import PASS_REF, VDSAT_FRACTION  # noqa: E402
from circuitgenome.sizer.models import worst_margin  # noqa: E402
from circuitgenome.sizer.opamp.embedded import recognize_embedded_opamp  # noqa: E402
from circuitgenome.sizer.opamp import knob_search as opamp_knob_search  # noqa: E402
from circuitgenome.sizer.opamp.knob_search import KnobSearchResult  # noqa: E402
from circuitgenome.sizer.spice.ngspice import ngspice_available  # noqa: E402
from circuitgenome.synthesizer import synthesize, to_flat_spice  # noqa: E402
from tests.test_ldo_retarget import NEAR_MISS  # noqa: E402
from tests.test_ldo_sizer import (  # noqa: E402
    BUFFERED,
    MIRROR_EA,
    PMOS_CASCODE_EA,
    PMOS_EA,
    SPEC,
    _circuit,
    _tech,
)


def _knobs(circuit):
    """An LDO's knobs, by name."""
    return {k.name: k for k in ldo_knobs(circuit, recognize_embedded_opamp(circuit),
                                         _tech(), SPEC)}


def _size(circuit, **moved):
    """Size an LDO with some knobs moved off their defaults.

    :param moved: knob name, with ``__`` for the dot, -> value.
    """
    knobs = list(_knobs(circuit).values())
    moved = {name.replace("__", "."): value for name, value in moved.items()}
    assert set(moved) <= {k.name for k in knobs}
    sizing, _ = size_ldo_knob_setting(
        circuit, recognize_embedded_opamp(circuit), _tech(), SPEC, knobs,
        [moved.get(k.name, k.default) for k in knobs])
    return sizing


# --- the knobs ----------------------------------------------------------------

def test_an_ldo_has_its_error_amplifiers_block_knobs_its_own_and_the_bias_current():
    knobs = _knobs(_circuit(*MIRROR_EA))
    assert {"input_stage.l_mult", "tail_current.l_mult", "tail_current.gm_id"} <= set(knobs)
    assert list(knobs)[-3:] == ["pass_device.l_mult", "pass_device.vdsat_fraction", "ibias"]
    assert not any(name.startswith("buffer.") for name in knobs)
    assert not any("ratio" in name for name in knobs)


def test_the_ldos_own_knobs_start_at_the_sizers_rules_and_stay_in_range():
    knobs = _knobs(_circuit(*PMOS_CASCODE_EA, BUFFERED))
    ranges = {name: (k.low, k.default, k.high) for name, k in knobs.items()}
    assert ranges["pass_device.l_mult"] == (1.0, 1.0, 2.0)
    assert ranges["pass_device.vdsat_fraction"] == (VDSAT_FRACTION / 2, VDSAT_FRACTION, 1.0)
    # The gm/Id table ends below twice the follower's gm/Id.
    assert ranges["buffer.gm_id"] == (FOLLOWER_GM_ID / 2, FOLLOWER_GM_ID, 24.0)
    assert ranges["buffer.current_ratio"] == (BUFFER_CURRENT_RATIO / 2, BUFFER_CURRENT_RATIO,
                                              2 * BUFFER_CURRENT_RATIO)
    assert ranges["ibias"] == (SPEC.ibias / 2, SPEC.ibias, 2 * SPEC.ibias)


@pytest.mark.parametrize("variants", [MIRROR_EA, (*PMOS_CASCODE_EA, BUFFERED)])
def test_the_default_knob_setting_sizes_as_the_sizer_does_on_its_own(variants):
    circuit = _circuit(*variants)
    knobs = list(_knobs(circuit).values())
    intent, spec = decode_ldo_knobs(circuit, knobs, [k.default for k in knobs], SPEC, _tech())
    assert spec == SPEC
    assert replace(intent, error_amp=None) == LdoIntent()
    own, defaults = size_ldo(circuit, _tech(), SPEC), _size(circuit)
    assert defaults.transistors == own.transistors and defaults.metrics == own.metrics


def test_each_of_the_ldos_own_knobs_moves_what_it_names():
    circuit = _circuit(*PMOS_CASCODE_EA, BUFFERED)
    start = _size(circuit)
    pass_device, follower = start.transistors[PASS_REF], start.transistors[FOLLOWER_REF]

    longer = _size(circuit, pass_device__l_mult=2.0).transistors[PASS_REF]
    assert longer.l_um == pytest.approx(2 * pass_device.l_um)
    # Half the Vdsat budget: a weaker inversion, so a wider device.
    wider = _size(circuit, pass_device__vdsat_fraction=0.4).transistors[PASS_REF]
    assert wider.w_um > 2 * pass_device.w_um
    assert abs(wider.vds_sat_v) <= 0.4 * SPEC.dropout_max_v
    stronger = _size(circuit, buffer__current_ratio=1.0).transistors[FOLLOWER_REF]
    assert stronger.ids_a == pytest.approx(2 * follower.ids_a)
    weaker = _size(circuit, buffer__gm_id=25.0).transistors[FOLLOWER_REF]
    assert weaker.w_um > follower.w_um and weaker.ids_a == follower.ids_a
    assert _size(circuit, ibias=30e-6).ibias_a == pytest.approx(30e-6)


def test_an_error_amplifier_knob_reaches_the_op_amp_sizer():
    circuit = _circuit(*MIRROR_EA)
    pair = next(ref for ref in _size(circuit).transistors if ref.endswith("_input_pair"))
    assert _size(circuit, input_stage__l_mult=4.0).transistors[pair].l_um == \
        pytest.approx(2 * _size(circuit).transistors[pair].l_um)


def test_a_knob_setting_the_sizer_rejects_is_named():
    """A PMOS-input mirror load cannot turn the pass device down without a
    buffer, and a 20 mV dropout is below what the technology reaches."""
    def verdict(circuit, spec):
        error_amp = recognize_embedded_opamp(circuit)
        knobs = ldo_knobs(circuit, error_amp, _tech(), spec)
        return size_ldo_knob_setting(circuit, error_amp, _tech(), spec, knobs,
                                     [k.default for k in knobs])

    sizing, problem = verdict(_circuit(*PMOS_EA), SPEC)
    assert sizing.transistors and problem == "not bias-feasible"
    assert verdict(_circuit(*MIRROR_EA), replace(SPEC, dropout_max_v=0.02)) == \
        (None, "sizing raised")


# --- the search, with the real sizer and a fake bench -------------------------------

def test_the_search_finds_a_lower_bias_current_for_a_quiescent_current_miss(monkeypatch):
    """The bench measures what the sizer predicts.  The default sizing draws
    more than the bound; the search finds a knob setting that draws less."""
    monkeypatch.setattr(opamp_knob_search, "POOL_SIZE", 24)
    circuit = _circuit(*MIRROR_EA)
    start = size_ldo(circuit, _tech(), SPEC)
    spec = replace(SPEC, iq_max_a=0.8 * start.metrics["iq_a"])

    def bench(netlist_text, sizing, tech, spec):
        return {**sizing.metrics, "notes": ["fake bench"]}

    result = knob_search_ldo(circuit, _tech(), spec, to_flat_spice(circuit), start,
                             bench("", start, None, spec), 10, simulate=bench)
    assert (result.stop, result.round) == ("met", len(result.trace) - 1)
    assert result.trace[0].worst_margin < 0 <= worst_margin(result.measured, spec, LDO_METRICS)
    assert result.trace[-1].knobs["ibias"] < SPEC.ibias
    assert result.sizing.metrics["iq_a"] <= spec.iq_max_a
    assert set(result.trace[0].measured) == {m.key for m in LDO_METRICS}
    assert result.measured["notes"] == ["fake bench"] and result.op_failures == 0


def _searching(monkeypatch, measured):
    """Swap the designer's sizer, bench and knob search for fakes.

    :param measured: the phase margin the bench reads on the first sizing.
    :returns: the budgets the fake search was called with.
    """
    start = size_ldo(_circuit(*MIRROR_EA), _tech(), SPEC)
    found = replace(start, ibias_a=2 * start.ibias_a)
    calls = []

    def fake_search(circuit, tech, spec, netlist_text, first, first_measured, budget):
        calls.append(budget)
        return KnobSearchResult(found, {"phase_margin_deg": 50.0}, 3, "met",
                                [None, None, "an .op failure", None], {})

    monkeypatch.setattr(KnobSearchResult, "bench_sets", property(lambda self: 3))
    monkeypatch.setattr(designer_module, "size_ldo", lambda *a, **k: start)
    monkeypatch.setattr(designer_module, "simulate_ldo",
                        lambda *a, **k: {"phase_margin_deg": measured})
    monkeypatch.setattr(designer_module, "knob_search_ldo", fake_search)
    return calls


def test_the_designer_sends_an_ldo_that_misses_to_the_knob_search(monkeypatch):
    spec = replace(SPEC, dropout_max_v=None, loop_gain_min_db=None, phase_margin_min_deg=45.0)
    circuit = _circuit(*MIRROR_EA)
    item = (1, to_flat_spice(circuit, name="circuit_0001"), {}, circuit)
    calls = _searching(monkeypatch, measured=40.0)
    assert _evaluate_ldo(item, None, _tech(), spec).stage == "spec_failed" and not calls
    outcome = _evaluate_ldo(item, None, _tech(), spec, knob_search_budget=10)
    assert (outcome.stage, outcome.knob_search_sims, calls) == ("accepted", 3, [10])
    assert outcome.ibias_a == pytest.approx(2 * size_ldo(circuit, _tech(), SPEC).ibias_a)


def test_the_designer_does_not_search_an_ldo_that_already_meets_the_spec(monkeypatch):
    spec = replace(SPEC, dropout_max_v=None, loop_gain_min_db=None, phase_margin_min_deg=45.0)
    circuit = _circuit(*MIRROR_EA)
    item = (1, to_flat_spice(circuit, name="circuit_0001"), {}, circuit)
    calls = _searching(monkeypatch, measured=60.0)
    outcome = _evaluate_ldo(item, None, _tech(), spec, knob_search_budget=10)
    assert (outcome.stage, outcome.knob_search_sims, calls) == ("accepted", 0, [])


# --- on the LDO benchmark, in ngspice ---------------------------------------------

spice = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")


#: The knob-search page's example: a PMOS-input, NMOS-mirror first stage with a
#: resistor tail and a plain Miller capacitor, in front of an NMOS follower.
DOCS_EXAMPLE = {"input_pair": "differential_pair_pmos", "load": "active_load_nmos",
                "tail_current": "resistor_tail_vdd", "compensation": "miller_cap",
                "second_stage": "common_source_nmos"}


@pytest.mark.spice
@spice
def test_docs_knob_search_ldo_example():
    """``docs/theory/knob_search.rst``: the two-stage NMOS-pass LDO behind a
    plain Miller capacitor that measures 16.1° meets the spec at the
    search's third pick, with 70.1° and 199.5 µA."""
    spec = load_ldo_spec("examples/ldo_specs/spec_gf180.yaml")
    circuit = next(c for c in synthesize({"topology": "ldo_two_stage_ea_nmos_pass"},
                                         circuit_type="ldo")
                   if all(c.variant_map[slot].name == name for slot, name in DOCS_EXAMPLE.items()))
    # The netlist seeds the pool; the designer names this LDO circuit_0016.
    start, text = size_ldo(circuit, _tech(), spec), to_flat_spice(circuit, name="circuit_0016")
    assert (round(start.metrics["phase_margin_deg"], 1),
            round(start.metrics["iq_a"] * 1e6, 1)) == (15.2, 85.0)
    search = knob_search_ldo(circuit, _tech(), spec, text, start,
                             simulate_ldo(text, start, _tech(), spec), 10)
    first, *_, pick = search.trace
    assert len(first.knobs) == 9
    assert search.screened_out == {}
    assert round(first.predicted_margin, 3) == 0.083 > opamp_knob_search.EARLY_GIVE_UP_MARGIN
    assert (search.stop, search.round, search.bench_sets) == ("met", 3, 3)
    assert [(round(r.measured["phase_margin_deg"], 1), round(r.measured["iq_a"] * 1e6, 1),
             round(r.measured["loop_gain_db"], 1)) for r in search.trace] == \
        [(16.1, 87.0, 67.5), (83.2, 113.4, 35.4), (85.1, 135.5, 30.7), (70.1, 199.5, 43.7)]
    assert [{name for name, margin in r.margins.items() if margin < 0}
            for r in search.trace] == \
        [{"phase_margin_deg"}, {"loop_gain_db"}, {"loop_gain_db"}, set()]
    assert spec.loop_gain_min_db == 40 and spec.iq_max_a == 200e-6
    assert {name: (first.knobs[name], round(pick.knobs[name], 2))
            for name in ("input_stage.l_mult", "gain_stage.l_mult", "stage_load.l_mult")} == \
        {"input_stage.l_mult": (2.0, 1.18), "gain_stage.l_mult": (2.0, 1.15),
         "stage_load.l_mult": (4.0, 6.51)}
    assert (round(pick.knobs["ibias"] * 1e6, 1), round(search.sizing.ibias_a * 1e6, 1)) == \
        (25.5, 46.3)
