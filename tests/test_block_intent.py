"""Tests for the functional-block design-intent layer (Spec → Block → Transistor)."""
import dataclasses

import pytest

from circuitgenome.recognizer import assign_slots, parse, recognize
from circuitgenome.sizer.opamp.gmid import size_gmid
from circuitgenome.sizer.opamp.gmid.intent import (
    DEFAULT_BLOCK_INTENTS,
    DEFAULT_INTENT,
    INTENT_BY_TECH,
    GmIdIntent,
    functional_block,
    intent_for_tech,
    make_intent,
    resolve_transistor_intents,
)
from circuitgenome.sizer.opamp.gmid.structure import analyze_circuit
from circuitgenome.sizer.devices.device_model import (
    CASCODE,
    CURRENT_SOURCE,
    SIGNAL,
)
from circuitgenome.sizer.devices.gmid_lut import GmIdLut
from circuitgenome.sizer.devices.gmid_model import GmIdPolicy
from circuitgenome.sizer import load_tech, size_circuit, SizingSpec
from circuitgenome.synthesizer.loader import load_modules, load_topologies
from circuitgenome.synthesizer.netlist import to_flat_spice
from circuitgenome.synthesizer.synthesizer import enumerate_circuits

from tests.synthesized import ACTIVE_LOAD_TWO_STAGE, PLAIN_TWO_STAGE, TWO_STAGE_SE, make_circuit

_TOPO = "two_stage_opamp_single_ended"


def _spec():
    return SizingSpec(vdd=1.0, vss=0.0, ibias=15e-6, cl=2e-12,
                      second_stage_current_ratio=2.5, gain_min_db=55, gbw_min_hz=1e6,
                      phase_margin_min_deg=60, slew_rate_min_vps=0.65e6)


@pytest.fixture(scope="module")
def sized():
    topo = next(t for t in load_topologies() if t.name == _TOPO)
    circ = next(enumerate_circuits(topo, load_modules()))
    parsed = parse(to_flat_spice(circ))
    fbr = assign_slots(recognize(parsed), topo)
    return parsed, recognize(parsed), fbr, topo, load_tech("ptm45")


def test_functional_block_mapping():
    # Signal precedence + stage split; non-signal → current-source blocks.
    assert functional_block("input_pair", is_signal=True, is_cascode=False) == "input_stage"
    assert functional_block("second_stage", True, False) == "gain_stage"
    # Numbered gain stages are all gain stages; only the follower slot is the
    # output_stage (buffer) block.
    assert functional_block("third_stage", True, False) == "gain_stage"
    assert functional_block("output_stage", True, False) == "output_stage"
    # Same slot, non-signal device → a current-source load, not a gain stage.
    assert functional_block("second_stage", False, False) == "stage_load"
    assert functional_block("load", False, False) == "active_load"
    # A signal device outside the input pair and the stages is a gain_stage
    # device too: a mirror load's gates sit on its own diode node, a signal net.
    assert functional_block("load", True, False) == "gain_stage"
    assert functional_block("tail_current", False, False) == "tail_current"
    assert functional_block("bias_gen", False, False) == "bias_generator"
    # Cascode modifier (never a signal device).
    assert functional_block("load", False, True) == "cascode"
    # The cascode on a gain stage's signal device has a block of its own, and
    # so does the bias generator's level diode it is a ratio copy of (#544).
    assert functional_block("second_stage", False, True, on_signal_device=True) == \
        "stage_cascode"
    assert functional_block("bias_gen", False, False, on_signal_device=True) == \
        "stage_cascode"
    assert functional_block("second_stage", True, False, on_signal_device=True) == \
        "gain_stage"


def _recognised(variants):
    """A single-ended two-stage op-amp, parsed and with its slots assigned.

    :param variants: slot name to variant name.
    :returns: ``(parsed, structure, fbr, topology)``, what ``size_circuit`` takes.
    """
    topo, circ = make_circuit(TWO_STAGE_SE, variants)
    parsed = parse(to_flat_spice(circ))
    sr = recognize(parsed)
    return parsed, sr, assign_slots(sr, topo), topo


def _load_blocks(fbr, topo):
    """The functional block of every device in the ``load`` slot.

    :param fbr: the circuit's functional-block recognition result.
    :param topo: the topology it was assigned against.
    :returns: device ref -> block name.
    """
    view = analyze_circuit(fbr, topo)
    intents = resolve_transistor_intents(view.all_transistors, view.cascode_refs)
    return {d.ref: intents[d.ref].block for d in view.slot_transistors["load"]}


def test_a_mirror_load_is_sized_as_a_gain_stage_device():
    """A mirror load's gates sit on its own diode node, a signal net, so its
    devices are ``gain_stage`` devices, not ``active_load``: they take the
    signal channel length, and the current-source gm/Id, since no gm is
    required of them."""
    parsed, sr, fbr, topo = _recognised(ACTIVE_LOAD_TWO_STAGE)
    assert _load_blocks(fbr, topo) == {"m1_load": "gain_stage", "m2_load": "gain_stage"}

    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12, gain_min_db=50,
                      gbw_min_hz=1e6, phase_margin_min_deg=55)
    sizing = size_circuit(parsed, sr, fbr, topo, tech, spec).transistors
    gain_stage, active_load, current_source = (
        DEFAULT_BLOCK_INTENTS[b] for b in ("gain_stage", "active_load", "current_source"))
    assert gain_stage.l_mult < active_load.l_mult
    lut = GmIdLut(tech.gmid_lut)
    for ref in ("m1_load", "m2_load"):
        s = sizing[ref]
        assert s.l_um == pytest.approx(gain_stage.l_mult * tech.length.min)
        assert lut.gm_id_from_idw("nmos", abs(s.ids_a) / s.w_um, s.l_um) == pytest.approx(
            current_source.gm_id, rel=0.01)


def test_active_load_is_the_loads_devices_gated_from_a_bias_net():
    """In a folded-cascode load only the folding current sources, gated from
    a bias net, are ``active_load``; its mirror is ``gain_stage``, like any
    mirror load."""
    _parsed, _sr, fbr, topo = _recognised(
        {**PLAIN_TWO_STAGE, "load": "folded_cascode_load_pmos_input_single_output"})
    blocks = _load_blocks(fbr, topo)
    assert {ref for ref, block in blocks.items() if block == "active_load"} == {
        "mn3_load", "mn4_load"}
    assert {ref for ref, block in blocks.items() if block == "gain_stage"} == {
        "mp1_load", "mp2_load", "mp3_load", "mp4_load"}


def test_registry_is_complete_and_documented():
    # Every default block has a role and a non-empty rationale (consumed data).
    for name, bi in DEFAULT_BLOCK_INTENTS.items():
        assert bi.role in (SIGNAL, CURRENT_SOURCE, CASCODE), name
        assert bi.rationale.strip(), name
        # Signal blocks solve gm/Id from the spec (no fixed region); others fix
        # it.  The source-follower output stage is the one exception: a signal
        # device with a fixed region, since it never gets a gm requirement.
        if bi.role == SIGNAL and name != "output_stage":
            assert bi.gm_id is None, name
        else:
            assert bi.gm_id and bi.gm_id > 0, name
        # Only the input stage carries the signal role's nominal gm/Id.
        assert (bi.nominal_gm_id is not None) == (name == "input_stage"), name


def test_make_intent_default_matches_default_intent():
    # make_intent() with no overrides must reproduce DEFAULT_INTENT block-for-block
    # — otherwise an "unchanged" per-tech entry would silently perturb sizing.
    d = make_intent()
    for name, bi in DEFAULT_INTENT.block_intents.items():
        got = d.block_intents[name]
        assert (got.role, got.gm_id, got.l_mult, got.nominal_gm_id) == (
            bi.role, bi.gm_id, bi.l_mult, bi.nominal_gm_id), name


def test_make_intent_moves_the_blocks_and_their_role_policy():
    # A knob moves every block of its role (drives geometry), and so the role
    # policy read from those blocks (drives the pre-geometry gds estimate).
    t = make_intent(signal_l_mult=3.0, signal_gm_id=16.0, cs_l_mult=6.0, cs_gm_id=12.0)
    # Signal blocks: L moved, gm/Id still solved (None); current sources: both moved.
    assert t.block_intents["gain_stage"].l_mult == 3.0
    assert t.block_intents["gain_stage"].gm_id is None
    assert t.block_intents["input_stage"].nominal_gm_id == 16.0
    assert t.block_intents["tail_current"].l_mult == 6.0
    assert t.block_intents["tail_current"].gm_id == 12.0
    policy = t.role_policy()
    assert (policy.signal_l_mult, policy.signal_nominal_gmid) == (3.0, 16.0)
    assert (policy.cs_l_mult, policy.cs_gmid) == (6.0, 12.0)
    # Untouched knobs keep their defaults.
    assert t.block_intents["cascode"] == DEFAULT_BLOCK_INTENTS["cascode"]


def test_role_policy_reads_the_role_blocks():
    # An intent built without make_intent has no second copy of the role
    # choices to keep in step: each role's L and gm/Id is read from one block.
    bi = dict(DEFAULT_BLOCK_INTENTS)
    bi["input_stage"] = dataclasses.replace(bi["input_stage"], l_mult=2.5, nominal_gm_id=12.0)
    bi["current_source"] = dataclasses.replace(bi["current_source"], l_mult=5.0, gm_id=9.0)
    bi["cascode"] = dataclasses.replace(bi["cascode"], l_mult=3.5, gm_id=7.0)
    assert GmIdIntent(block_intents=bi).role_policy() == GmIdPolicy(
        signal_l_mult=2.5, cs_l_mult=5.0, cascode_l_mult=3.5,
        signal_nominal_gmid=12.0, cs_gmid=9.0, cascode_gmid=7.0)


def test_intent_for_tech_registry_fallback():
    # Unregistered tech → DEFAULT_INTENT; a registered entry is returned verbatim.
    assert intent_for_tech("ptm45_hp") is DEFAULT_INTENT
    assert intent_for_tech("does_not_exist") is DEFAULT_INTENT
    custom = make_intent(signal_l_mult=3.0)
    INTENT_BY_TECH["__test_tech__"] = custom
    try:
        assert intent_for_tech("__test_tech__") is custom
    finally:
        INTENT_BY_TECH.pop("__test_tech__", None)


def test_per_block_override_is_local(sized):
    parsed, sr, fbr, topo, tech = sized
    # A headroom-comfortable supply: at 1.0 V the DC headroom repair re-sizes
    # the tail regardless of intent, which would (correctly) mask the override.
    spec = dataclasses.replace(_spec(), vdd=2.5)
    base = size_gmid(parsed, sr, fbr, topo, tech, spec)

    # Retune only the tail current source to a weaker gm/Id (higher Vdsat).
    bi = dict(DEFAULT_BLOCK_INTENTS)
    bi["tail_current"] = dataclasses.replace(bi["tail_current"], gm_id=6.0)
    tuned = size_gmid(parsed, sr, fbr, topo, tech, spec, GmIdIntent(block_intents=bi))

    t0, t1 = base.transistors["m1_tail_current"], tuned.transistors["m1_tail_current"]
    assert t1.vds_sat_v > t0.vds_sat_v          # lower gm/Id → larger Vdsat
    assert t1.w_um != t0.w_um                    # geometry changed
    # The input pair (a different block) is untouched.
    assert (tuned.transistors["m1_input_pair"].w_um
            == base.transistors["m1_input_pair"].w_um)


def test_size_circuit_sizes_at_the_intent_it_is_given(sized):
    # A caller's intent reaches the gm/Id sizer: a longer input stage gives
    # the input pair a longer channel.
    parsed, sr, fbr, topo, tech = sized
    bi = dict(DEFAULT_BLOCK_INTENTS)
    bi["input_stage"] = dataclasses.replace(bi["input_stage"], l_mult=3.0)
    base = size_circuit(parsed, sr, fbr, topo, tech, _spec())
    tuned = size_circuit(parsed, sr, fbr, topo, tech, _spec(),
                         intent=GmIdIntent(block_intents=bi))
    assert base.transistors["m1_input_pair"].l_um == pytest.approx(2.0 * tech.length.min)
    assert tuned.transistors["m1_input_pair"].l_um == pytest.approx(3.0 * tech.length.min)


def test_size_circuit_without_an_intent_sizes_at_the_tech_intent(sized, monkeypatch):
    # No intent: the circuit is sized at the intent registered for its
    # technology, as it was before callers could pass one.
    parsed, sr, fbr, topo, tech = sized
    registered = make_intent(signal_l_mult=3.0)
    monkeypatch.setitem(INTENT_BY_TECH, tech.name, registered)
    result = size_circuit(parsed, sr, fbr, topo, tech, _spec())
    assert result == size_gmid(parsed, sr, fbr, topo, tech, _spec(), registered)
    assert result != size_gmid(parsed, sr, fbr, topo, tech, _spec(), DEFAULT_INTENT)


def test_size_circuit_refuses_an_intent_on_the_square_law_path(sized):
    # The square-law sizer has no gm/Id knobs, so an intent it would ignore
    # is refused instead.
    parsed, sr, fbr, topo, _ = sized
    with pytest.raises(ValueError, match="intent"):
        size_circuit(parsed, sr, fbr, topo, load_tech("generic"), _spec(),
                     intent=DEFAULT_INTENT)


def test_a_stage_cascode_and_its_rails_diode_are_sized_short():
    """Issue #544: the cascode on a gain stage's signal device passes the
    stage's signal current, so it takes the shortest channel, and so does the
    bias generator's level diode on its gate rail, which it is a ratio copy
    of.  The load's cascode is not in the signal path and keeps the cascode
    block's length."""
    from circuitgenome.sizer.opamp.gmid.intent import stage_cascode_refs
    from circuitgenome.sizer.opamp.gmid.structure import analyze_circuit
    from circuitgenome.sizer import SizingSpec, load_tech, size_circuit

    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_single_ended")
    circ = next(c for c in enumerate_circuits(topo, load_modules())
                if c.variant_map["second_stage"].name == "cascode_common_source_nmos")
    parsed = parse(to_flat_spice(circ))
    sr = recognize(parsed)
    fbr = assign_slots(sr, topo)
    view = analyze_circuit(fbr, topo)
    refs = stage_cascode_refs(view.all_transistors)
    assert "mn2_second_stage" in refs and "mp2_second_stage" not in refs
    assert [r for r in refs if r.endswith("_bias_gen")] == ["mn10_bias_gen"]

    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12, gain_min_db=50,
                      gbw_min_hz=1e6, phase_margin_min_deg=55)
    sizing = size_circuit(parsed, sr, fbr, topo, tech, spec).transistors
    assert sizing["mn2_second_stage"].l_um == pytest.approx(tech.length.min)
    assert sizing["mn10_bias_gen"].l_um == pytest.approx(tech.length.min)
    assert sizing["mp2_second_stage"].l_um > 2 * tech.length.min
