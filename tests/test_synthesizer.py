import itertools

import pytest
from circuitgenome.synthesizer import synthesizer as synthesizer_module
from circuitgenome.synthesizer.bias_construction import (
    construct_bias_generation,
    rail_flavor_from_diode,
    required_rail_kinds,
)
from circuitgenome.synthesizer.compatibility import (
    CANONICAL_CMFB_VARIANT,
    CANONICAL_TAIL_CURRENT_VARIANT,
    has_cm_control,
    is_cmfb_compatible,
    is_combination_valid,
    is_compensation_compatible,
    is_load_branch_compatible,
    is_output_type_compatible,
    is_stage_interface_compatible,
    is_tail_current_compatible,
    prune_cmfb,
    prune_tail_current,
    required_pair_type,
    signal_device_type,
    stage_inversions,
    untapped_branch_is_dc_defined,
)
from circuitgenome.synthesizer.loader import (
    CIRCUIT_TYPE_FILES,
    load_bias_legs,
    load_circuit_type,
    load_modules,
    load_topologies,
)
from circuitgenome.synthesizer.synthesizer import build_circuit, enumerate_circuits, synthesize
from circuitgenome.synthesizer.netlist import to_flat_spice, to_hierarchical_spice


def test_load_modules():
    modules = load_modules()
    assert "input_pair" in modules
    assert "load" in modules
    assert "tail_current" in modules
    # bias_generation has no enumerated variants: the bias generator is
    # constructed per combination (bias_construction.py).
    assert "bias_generation" not in modules
    assert "compensation" in modules
    assert "amplification_stage" in modules
    assert "output_stage" in modules
    # Spot-check a known variant
    names = [v.name for v in modules["input_pair"]]
    assert "differential_pair_pmos" in names


def test_load_variant_names():
    """The load category exposes 14 variants: alias-based simple loads (each
    split into a VDD-side and a GND-side variant, since a PMOS-input pair and
    an NMOS-input pair can't draw current from the same rail), plus
    PMOS/NMOS-input single-output and differential-output folded-cascode
    loads, plus PMOS/NMOS self-biased telescopic-cascode loads and their
    PMOS/NMOS wide-swing (Sooch) twins (issue #129)."""
    modules = load_modules()
    names = {v.name for v in modules["load"]}
    assert names == {
        "resistor_load_vdd",
        "resistor_load_gnd",
        "active_load_pmos",
        "active_load_nmos",
        "current_source_load_pmos",
        "current_source_load_nmos",
        "folded_cascode_load_nmos_input_single_output",
        "folded_cascode_load_pmos_input_single_output",
        "folded_cascode_load_nmos_input_differential_output",
        "folded_cascode_load_pmos_input_differential_output",
        "telescopic_cascode_load_pmos",
        "telescopic_cascode_load_nmos",
        "telescopic_cascode_load_wideswing_pmos",
        "telescopic_cascode_load_wideswing_nmos",
    }


def test_load_bias_infeasible_variants():
    """Only telescopic_cascode_load_nmos is tagged ``bias_infeasible`` (issue
    #189): its self-biased PMOS diode stack pins the cascode node too low and
    the input-side NMOS cascode lands ~25 mV in triode (18/18 on gf180).
    Functionally-correct wiring dropped from default enumeration and kept for
    design-space exploration; the wide-swing twin is the feasible equivalent.
    Its PMOS sibling (telescopic_cascode_load_pmos) biases fine and is untagged."""
    modules = load_modules()
    infeasible = {v.name for v in modules["load"] if v.bias_infeasible}
    assert infeasible == {"telescopic_cascode_load_nmos"}


def test_load_ports_identical_across_variants():
    """Every load variant declares the same canonical 11-port signature, in
    the same order — only the per-port `role` (and `alias_of`) differs."""
    modules = load_modules()
    canonical = [
        "in1", "in2", "out", "out1", "out2",
        "bias1", "bias2", "bias3", "bias_cmfb", "vdd", "gnd",
    ]
    for variant in modules["load"]:
        names = [p.name for p in variant.ports]
        assert names == canonical, f"{variant.name}: {names}"


def test_cascode_loads_do_not_use_signal_nodes_as_bias():
    """Folded-cascode and telescopic-cascode loads must not reuse the
    in1/in2/out/out1/out2 signal nodes as gate/bias references."""
    modules = load_modules()
    cascode_variants = [
        v for v in modules["load"]
        if v.name.startswith(("folded_cascode_load", "telescopic_cascode_load"))
    ]
    assert len(cascode_variants) == 8
    for variant in cascode_variants:
        for device in variant.devices:
            gate = device.terminals.get("g")
            assert gate not in ("in1", "in2", "out", "out1", "out2"), (
                f"{variant.name}.{device.ref}: gate tied to signal node {gate!r}"
            )


def test_folded_cascode_bias_port_roles():
    """Single-output folded-cascode loads require bias1+bias2 (bias3
    optional); self-biased telescopic-cascode loads require only bias1
    (bias2/bias3 optional); wide-swing telescopic-cascode loads require
    bias1+bias2 (the rail-driven cascode gate, issue #129); differential-
    output folded-cascode loads require bias1+bias2+bias3+bias_cmfb."""
    modules = load_modules()
    by_name = {v.name: v for v in modules["load"]}

    for name in (
        "folded_cascode_load_nmos_input_single_output",
        "folded_cascode_load_pmos_input_single_output",
    ):
        roles = {p.name: p.role for p in by_name[name].ports}
        assert roles["bias1"] == "input"
        assert roles["bias2"] == "input"
        assert roles["bias3"] == "optional"
        assert roles["bias_cmfb"] == "optional"

    for name in (
        "telescopic_cascode_load_pmos",
        "telescopic_cascode_load_nmos",
    ):
        roles = {p.name: p.role for p in by_name[name].ports}
        assert roles["bias1"] == "input"
        assert roles["bias2"] == "optional"
        assert roles["bias3"] == "optional"
        assert roles["bias_cmfb"] == "optional"

    for name in (
        "telescopic_cascode_load_wideswing_pmos",
        "telescopic_cascode_load_wideswing_nmos",
    ):
        roles = {p.name: p.role for p in by_name[name].ports}
        assert roles["bias1"] == "input"
        assert roles["bias2"] == "input"
        assert roles["bias3"] == "optional"
        assert roles["bias_cmfb"] == "optional"

    for name in (
        "folded_cascode_load_nmos_input_differential_output",
        "folded_cascode_load_pmos_input_differential_output",
    ):
        roles = {p.name: p.role for p in by_name[name].ports}
        assert roles["bias1"] == "input"
        assert roles["bias2"] == "input"
        assert roles["bias3"] == "input"
        assert roles["bias_cmfb"] == "input"


def test_synthesize_differential_output_folded_cascode_wires_distinct_bias_rails():
    """bias1/bias2/bias3 of a differential-output folded-cascode load each
    resolve to a distinct net_bias rail (no floating gates, no accidental
    rail sharing); bias_cmfb resolves to net_cmfb_out, driven by the cmfb
    module's output."""
    modules = load_modules()
    topologies = load_topologies()
    topo = next(t for t in topologies if t.name == "two_stage_opamp_fully_differential")

    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == "differential_pair_nmos"],
        "load": [v for v in modules["load"] if v.name == "folded_cascode_load_nmos_input_differential_output"],
        "tail_current": [v for v in modules["tail_current"] if v.name == "current_mirror_tail_nmos"],
        "cmfb": [v for v in modules["cmfb"] if v.name == "resistive_sense_cmfb_nmos_mirror"],
        "compensation": [v for v in modules["compensation"] if v.name == "miller_cap"],
        "amplification_stage": [v for v in modules["amplification_stage"] if v.name == "common_source_pmos"],
    }

    circuit = next(enumerate_circuits(topo, simple_modules))
    load_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_load")}

    assert len(load_devices) == 8
    bias_gates = {dev.terminals["g"] for dev in load_devices.values()}
    assert bias_gates == {"net_bias1", "net_bias2", "net_bias3", "net_cmfb_out"}


def test_tail_current_variant_names():
    """The tail_current category exposes 8 variants: each implementation
    (current mirror, wide-swing cascode current mirror, stacked-diode cascode
    current mirror, resistor) comes in a PMOS/VDD-side flavor (for PMOS input
    pairs, whose tail sources current down from vdd) and an NMOS/GND-side
    flavor (for NMOS input pairs, whose tail sinks current to gnd). The two
    stacked-diode cascode variants are tagged ``bias_infeasible`` (issue #111):
    functionally-correct wiring the default spec class cannot bias, kept for
    design-space exploration and dropped from default enumeration."""
    modules = load_modules()
    names = {v.name for v in modules["tail_current"]}
    assert names == {
        "current_mirror_tail_pmos",
        "current_mirror_tail_nmos",
        "cascode_current_mirror_tail_pmos",
        "cascode_current_mirror_tail_nmos",
        "stacked_cascode_current_mirror_tail_pmos",
        "stacked_cascode_current_mirror_tail_nmos",
        "resistor_tail_vdd",
        "resistor_tail_gnd",
    }
    infeasible = {v.name for v in modules["tail_current"] if v.bias_infeasible}
    assert infeasible == {
        "stacked_cascode_current_mirror_tail_pmos",
        "stacked_cascode_current_mirror_tail_nmos",
    }


def test_cmfb_variant_names_and_ports():
    """The cmfb category exposes the resistive-sense and differential-
    difference amps, each in a PMOS- and an NMOS-mirror output form (the
    low-gain CMFB, issue #208), all sharing the canonical
    in1/in2/vref/bias/out/vdd/gnd port signature and untagged for polarity/
    output_cardinality.  Every form's ``out`` is a diode-connected device."""
    modules = load_modules()
    names = {v.name for v in modules["cmfb"]}
    assert names == {f"{amp}_cmfb_{form}_mirror"
                     for amp in ("resistive_sense", "dda")
                     for form in ("pmos", "nmos")}

    for variant in modules["cmfb"]:
        port_names = [p.name for p in variant.ports]
        assert port_names == ["in1", "in2", "vref", "bias", "out", "vdd", "gnd"], variant.name
        assert variant.polarity is None
        assert variant.output_cardinality is None
        diode = [d for d in variant.devices
                 if d.terminals.get("d") == d.terminals.get("g") == "out"]
        assert [d.type for d in diode] == [variant.name.split("_")[-2]], variant.name


def test_is_cmfb_compatible_matches_output_diode_to_load():
    """Issue #208: the CMFB's output diode is the mirror reference of the
    load devices it gates, so it must share their type; a load without a
    CMFB input admits only the canonical variant."""
    modules = load_modules()
    loads = {v.name: v for v in modules["load"]}
    cmfbs = {v.name: v for v in modules["cmfb"]}
    for load, form in (("current_source_load_nmos", "nmos"),
                       ("current_source_load_pmos", "pmos"),
                       ("folded_cascode_load_nmos_input_differential_output", "nmos"),
                       ("folded_cascode_load_pmos_input_differential_output", "pmos")):
        ok = {n for n, c in cmfbs.items()
              if is_cmfb_compatible({"load": loads[load], "cmfb": c})}
        assert ok == {f"resistive_sense_cmfb_{form}_mirror",
                      f"dda_cmfb_{form}_mirror"}, load
    ok = {n for n, c in cmfbs.items()
          if is_cmfb_compatible({"load": loads["resistor_load_gnd"], "cmfb": c})}
    assert ok == {CANONICAL_CMFB_VARIANT}


def test_bias_leg_library_structure():
    """The leg library provides the multi-reference core plus exactly the
    seven rail kinds, and every template's nets stay within the contract
    (ibias/pref/out/mid/vdd/gnd).  Legs referencing pref are the ones the
    pref branch exists for; the gate_vdd, current_sink, and cascode_vdd legs
    mirror the master directly via ibias."""
    library = load_bias_legs()

    assert set(library.legs) == {
        "gate_vdd", "gate_gnd", "current_source", "current_sink",
        "cascode_gnd", "cascode_vdd", "tunable",
    }
    assert len(library.reference) == 1
    (mref,) = library.reference
    assert mref.type == "nmos"
    assert mref.terminals["d"] == mref.terminals["g"] == "ibias"

    # Cascoded pref branch: NMOS mirror of the master, cascoded by an NMOS
    # riding the wide-swing ncasc level, into a diode-connected PMOS. The
    # ncasc generator (mpcasc + narrow diode) mirrors the small feed_pref
    # feeder copy, NOT pref itself -- gating it from pref would close a
    # startup loop with a degenerate all-off operating point.
    assert [d.type for d in library.pref_branch] == [
        "nmos", "pmos", "pmos", "nmos", "nmos", "nmos", "pmos"]
    by_ref = {d.ref: d for d in library.pref_branch}
    assert by_ref["mppref"].terminals["d"] == by_ref["mppref"].terminals["g"] == "pref"
    assert by_ref["mpfeed"].terminals["d"] == by_ref["mpfeed"].terminals["g"] == "feed_pref"
    assert by_ref["mnfeed"].terminals["g"] == "ibias"
    assert by_ref["mncasc"].terminals["g"] == "ncasc"
    assert by_ref["mncasc"].terminals["s"] == by_ref["mnpref"].terminals["d"]
    assert by_ref["mncdio"].terminals["d"] == by_ref["mncdio"].terminals["g"] == "ncasc"
    assert by_ref["mpcasc"].terminals["d"] == "ncasc"
    assert by_ref["mpcasc"].terminals["g"] == "feed_pref"

    allowed_nets = {"ibias", "pref", "out", "mid", "vdd", "gnd"}
    for kind, devices in library.legs.items():
        for dev in devices:
            assert set(dev.terminals.values()) <= allowed_nets, (kind, dev.ref)
        assert any("out" in d.terminals.values() for d in devices), kind

    uses_pref = {
        kind
        for kind, devices in library.legs.items()
        if any("pref" in d.terminals.values() for d in devices)
    }
    assert uses_pref == {"gate_gnd", "current_source", "tunable", "cascode_gnd"}

    # Current legs are bare mirrors: no diode of their own (the consumer's
    # reference diode owns the rail voltage).
    for kind in ("current_source", "current_sink"):
        (dev,) = library.legs[kind]
        assert dev.terminals["d"] == "out" and dev.terminals["g"] != "out"

    # Cascode legs: a level diode on the rail riding a floor resistor to the
    # back supply (out = V_GS + I*R, the V_GS part tracking the consumer).
    for kind, dtype, back in (("cascode_gnd", "nmos", "gnd"),
                              ("cascode_vdd", "pmos", "vdd")):
        diode = next(d for d in library.legs[kind] if d.type == dtype)
        assert diode.terminals["d"] == diode.terminals["g"] == "out"
        assert diode.terminals["s"] == "mid"
        r = next(d for d in library.legs[kind] if d.type == "resistor")
        assert {r.terminals["t1"], r.terminals["t2"]} == {"mid", back}


def test_polarity_tags_cover_input_pair_load_tail_current():
    """input_pair, load, and tail_current variants are split into pmos_input
    and nmos_input polarity groups (except inverter_based_input, which has no
    current-direction requirement); bias_generation variants are untagged
    (compatible with either polarity)."""
    modules = load_modules()

    input_pair_polarities = {v.name: v.polarity for v in modules["input_pair"]}
    assert input_pair_polarities["inverter_based_input"] is None
    for name in ("differential_pair_pmos", "differential_pair_pmos_degenerated"):
        assert input_pair_polarities[name] == "pmos_input"
    for name in ("differential_pair_nmos", "differential_pair_nmos_degenerated"):
        assert input_pair_polarities[name] == "nmos_input"

    load_polarities = [v.polarity for v in modules["load"]]
    assert load_polarities.count("pmos_input") == 7
    assert load_polarities.count("nmos_input") == 7

    tail_polarities = [v.polarity for v in modules["tail_current"]]
    assert tail_polarities.count("pmos_input") == 4
    assert tail_polarities.count("nmos_input") == 4


def test_is_combination_valid_denies_polarity_mismatches():
    """differential_pair_nmos (drains out1/out2 into the tail) can't pair with
    active_load_nmos (which also sinks out1/out2 to gnd) or
    current_mirror_tail_pmos (which also sources current into the tail) --
    both leave a node with no DC current path. The mirror-image pmos/vdd
    pairing is invalid for the same reason."""
    modules = load_modules()
    by_name = {v.name: v for cat in modules.values() for v in cat}

    bad_combos = [
        {"input_pair": "differential_pair_nmos", "load": "active_load_nmos", "tail_current": "current_mirror_tail_nmos"},
        {"input_pair": "differential_pair_nmos", "load": "active_load_pmos", "tail_current": "current_mirror_tail_pmos"},
        {"input_pair": "differential_pair_pmos", "load": "resistor_load_vdd", "tail_current": "resistor_tail_vdd"},
    ]
    for combo in bad_combos:
        variant_map = {slot: by_name[name] for slot, name in combo.items()}
        assert not is_combination_valid(variant_map), combo

    good_combo = {
        "input_pair": by_name["differential_pair_nmos"],
        "load": by_name["active_load_pmos"],
        "tail_current": by_name["current_mirror_tail_nmos"],
    }
    assert is_combination_valid(good_combo)


def test_inverter_based_input_compatible_with_every_load_and_tail():
    """inverter_based_input has no polarity tag, so it has no
    current-direction requirement: it's valid alongside every load x
    tail_current combination, including ones that mismatch each other's
    polarity tags."""
    modules = load_modules()
    by_name = {v.name: v for cat in modules.values() for v in cat}
    input_pair = by_name["inverter_based_input"]

    for load in modules["load"]:
        for tail in modules["tail_current"]:
            variant_map = {"input_pair": input_pair, "load": load, "tail_current": tail}
            assert is_combination_valid(variant_map), (load.name, tail.name)


def test_enumerate_circuits_excludes_polarity_mismatches():
    """Every synthesized 2-stage single-ended circuit has a load and
    tail_current whose polarity tag (if any) matches its input_pair's
    polarity tag (if any)."""
    modules = load_modules()
    topologies = load_topologies()
    topo = next(t for t in topologies if t.name == "two_stage_opamp_single_ended")

    for circuit in enumerate_circuits(topo, modules):
        input_pair = circuit.variant_map["input_pair"]
        if input_pair.polarity is None:
            continue
        for slot_name in ("load", "tail_current"):
            variant = circuit.variant_map[slot_name]
            assert variant.polarity in (None, input_pair.polarity), (
                f"{circuit.name}: input_pair={input_pair.name} "
                f"({input_pair.polarity}) vs {slot_name}={variant.name} "
                f"({variant.polarity})"
            )


def test_second_stage_signal_device_types():
    """Each second_stage variant's signal device (the transistor whose gate
    is the `in` port) is detected structurally: NMOS for common_source_nmos,
    common_drain_nmos, differential_ota_second_stage, and
    noninverting_stage_nmos; PMOS for common_source_pmos, common_drain_pmos,
    and noninverting_stage_pmos.  A cascoded common-source stage (#544) is
    read like the plain one: the cascode's gate is a bias rail, not `in`."""
    modules = load_modules()
    stages = modules["amplification_stage"] + modules["output_stage"]
    types = {v.name: signal_device_type(v) for v in stages}
    assert types == {
        "common_source_nmos": "nmos",
        "common_source_pmos": "pmos",
        "cascode_common_source_nmos": "nmos",
        "cascode_common_source_pmos": "pmos",
        "common_drain_pmos": "pmos",
        "common_drain_nmos": "nmos",
        "differential_ota_second_stage": "nmos",
        "noninverting_stage_nmos": "nmos",
        "noninverting_stage_pmos": "pmos",
    }


def test_second_stage_required_pair_types():
    """The required input-pair type follows from the signal device's source
    terminal: common-source stages (source on a supply) need the
    opposite-type pair, followers (source on the output node) need the
    same-type pair (issues #109/#110)."""
    modules = load_modules()
    stages = modules["amplification_stage"] + modules["output_stage"]
    required = {v.name: required_pair_type(v) for v in stages}
    assert required == {
        "common_source_nmos": "pmos",
        "common_source_pmos": "nmos",
        "cascode_common_source_nmos": "pmos",
        "cascode_common_source_pmos": "nmos",
        "common_drain_pmos": "pmos",
        "common_drain_nmos": "nmos",
        "differential_ota_second_stage": "pmos",
        "noninverting_stage_nmos": "pmos",
        "noninverting_stage_pmos": "nmos",
    }


def test_second_stage_filter_rejects_unreachable_gate_levels():
    """A second_stage whose required gate level falls outside the input
    pair's output window is structurally unbiasable (issue #109): an NMOS
    pair (output confined high) is rejected with the low-gate stages (NMOS
    CS, the PMOS follower), a PMOS pair (output confined low) with the
    high-gate stages (PMOS CS, the NMOS follower)."""
    modules = load_modules()
    topologies = load_topologies()
    two_stage_se_topo = next(t for t in topologies if t.name == "two_stage_opamp_single_ended")
    by_name = {v.name: v for cat in modules.values() for v in cat}

    bad_combos = [
        ("differential_pair_nmos", "common_source_nmos"),
        ("differential_pair_nmos", "differential_ota_second_stage"),
        ("differential_pair_nmos", "common_drain_pmos"),
        ("differential_pair_nmos_degenerated", "common_source_nmos"),
        ("differential_pair_pmos", "common_source_pmos"),
        ("differential_pair_pmos", "common_drain_nmos"),
        ("differential_pair_pmos_degenerated", "common_drain_nmos"),
    ]
    for input_pair, second_stage in bad_combos:
        variant_map = {
            "input_pair": by_name[input_pair],
            "second_stage": by_name[second_stage],
        }
        assert not is_stage_interface_compatible(two_stage_se_topo, variant_map), (
            input_pair, second_stage,
        )


def test_second_stage_filter_allows_reachable_gate_levels_and_untagged_pair():
    """The level-matched pairings pass -- an NMOS pair's high output suits
    the PMOS-gate CS stages and the NMOS follower, a PMOS pair's low output
    suits the NMOS-gate CS stages and the PMOS follower (issue #110's
    re-wired common_drain_pmos) -- and the untagged inverter_based_input imposes
    no constraint at all (its output sits near mid-rail, reachable by
    either gate type)."""
    modules = load_modules()
    topologies = load_topologies()
    two_stage_se_topo = next(t for t in topologies if t.name == "two_stage_opamp_single_ended")
    by_name = {v.name: v for cat in modules.values() for v in cat}

    good_combos = [
        ("differential_pair_nmos", "common_drain_nmos"),
        ("differential_pair_nmos", "common_source_pmos"),
        ("differential_pair_nmos_degenerated", "common_source_pmos"),
        ("differential_pair_pmos", "common_source_nmos"),
        ("differential_pair_pmos", "differential_ota_second_stage"),
        ("differential_pair_pmos", "common_drain_pmos"),
        ("differential_pair_pmos_degenerated", "common_drain_pmos"),
        ("differential_pair_pmos_degenerated", "common_source_nmos"),
    ]
    good_combos += [
        ("inverter_based_input", ss.name)
        for ss in modules["amplification_stage"] + modules["output_stage"]
    ]
    for input_pair, second_stage in good_combos:
        variant_map = {
            "input_pair": by_name[input_pair],
            "second_stage": by_name[second_stage],
        }
        assert is_stage_interface_compatible(two_stage_se_topo, variant_map), (
            input_pair, second_stage,
        )


def test_second_stage_filter_leaves_third_stage_unconstrained():
    """Only the slot sensing the first stage's output is constrained: the
    3-stage topologies' third_stage slot senses net_mid2 -- the second
    stage's wide-swing common-source output, which can meet either gate
    level -- so any third_stage variant passes as long as second_stage
    itself is compatible."""
    modules = load_modules()
    topologies = load_topologies()
    topo = next(t for t in topologies if t.name == "three_stage_opamp_nmc_single_ended")
    by_name = {v.name: v for cat in modules.values() for v in cat}

    for third_stage in modules["amplification_stage"] + modules["output_stage"]:
        variant_map = {
            "input_pair": by_name["differential_pair_nmos"],
            "second_stage": by_name["common_source_pmos"],
            "third_stage": third_stage,
        }
        assert is_stage_interface_compatible(topo, variant_map), third_stage.name

    # ...but the same NMOS-gate variant in the *second_stage* slot still fails.
    variant_map = {
        "input_pair": by_name["differential_pair_nmos"],
        "second_stage": by_name["common_source_nmos"],
        "third_stage": by_name["common_source_nmos"],
    }
    assert not is_stage_interface_compatible(topo, variant_map)


def test_enumerate_circuits_excludes_unreachable_second_stages():
    """Every synthesized 2-stage single-ended circuit pairs a tagged input
    pair with a second_stage whose required gate level its output window
    can reach."""
    modules = load_modules()
    topologies = load_topologies()
    topo = next(t for t in topologies if t.name == "two_stage_opamp_single_ended")

    pair_type = {"nmos_input": "nmos", "pmos_input": "pmos"}
    for circuit in enumerate_circuits(topo, modules):
        input_pair = circuit.variant_map["input_pair"]
        if input_pair.polarity is None:
            continue
        required = required_pair_type(circuit.variant_map["second_stage"])
        assert required == pair_type[input_pair.polarity], circuit.name


def test_stage_inversions_per_variant():
    """Each second_stage variant's in -> out inversion count is detected
    structurally: 1 for the common-source stages (one gate-to-drain hop),
    0 for the followers (gate-to-source hop), 2 for
    differential_ota_second_stage (two cascaded common-source hops through
    its internal d1 node -- the non-inverting composite of issue #114) and
    for the noninverting_stage_* variants (CS input hop + current-mirror
    output hop; the diode-connected mirror master is skipped, issue #139).
    A cascoded common-source stage counts 1: the walk steps through its
    cascode, source to drain, without counting an inversion (issue #544)."""
    modules = load_modules()
    stages = modules["amplification_stage"] + modules["output_stage"]
    inversions = {v.name: stage_inversions(v) for v in stages}
    assert inversions == {
        "common_source_nmos": 1,
        "common_source_pmos": 1,
        "cascode_common_source_nmos": 1,
        "cascode_common_source_pmos": 1,
        "common_drain_pmos": 0,
        "common_drain_nmos": 0,
        "differential_ota_second_stage": 2,
        "noninverting_stage_nmos": 2,
        "noninverting_stage_pmos": 2,
    }


def test_compensation_filter_rejects_noninverting_gain_second_stage():
    """Miller-family compensation around differential_ota_second_stage (a
    non-inverting composite with gain) is positive feedback -- the RHP
    response of issue #114 -- for every compensation variant in the
    library."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_single_ended")
    by_name = {v.name: v for cat in modules.values() for v in cat}

    for comp in modules["compensation"]:
        variant_map = {
            "second_stage": by_name["differential_ota_second_stage"],
            "compensation": comp,
        }
        assert not is_compensation_compatible(topo, variant_map), comp.name


def test_compensation_filter_allows_inverting_and_follower_second_stages():
    """A single common-source stage (inverting -- true pole-splitting) and
    the followers (zero inversions but also zero gain: the Miller capacitor
    is bootstrapped to ~0, benign) all stay enumerable -- a strict
    odd-parity rule would have banned the issue #110 followers."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_single_ended")
    by_name = {v.name: v for cat in modules.values() for v in cat}

    for second_stage in ("common_source_nmos", "common_source_pmos",
                         "common_drain_pmos", "common_drain_nmos"):
        for comp in modules["compensation"]:
            variant_map = {
                "second_stage": by_name[second_stage],
                "compensation": comp,
            }
            assert is_compensation_compatible(topo, variant_map), (
                second_stage, comp.name,
            )


def test_compensation_filter_nmc_composite_chain():
    """In the NMC 3-stage topology comp1 wraps the second+third stage
    cascade (net_mid1 -> out), so the chain parity composes: two
    common-source stages (non-inverting with gain -- standard NMC requires a
    non-inverting second stage and an inverting output stage) are rejected,
    a CS + follower cascade (one inversion) passes, and
    differential_ota_second_stage + CS (three inversions, the sign-correct
    nesting) passes the parity rule."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "three_stage_opamp_nmc_single_ended")
    by_name = {v.name: v for cat in modules.values() for v in cat}
    miller = by_name["miller_cap"]

    def variant_map(ss, ts):
        return {
            "second_stage": by_name[ss],
            "third_stage": by_name[ts],
            "comp1": miller,
            "comp2": miller,
        }

    assert not is_compensation_compatible(topo, variant_map("common_source_nmos", "common_source_nmos"))
    assert not is_compensation_compatible(topo, variant_map("common_source_nmos", "common_source_pmos"))
    assert is_compensation_compatible(topo, variant_map("common_source_nmos", "common_drain_pmos"))
    assert is_compensation_compatible(topo, variant_map("common_drain_pmos", "common_source_nmos"))
    assert is_compensation_compatible(topo, variant_map("common_drain_pmos", "common_drain_nmos"))
    assert is_compensation_compatible(
        topo, variant_map("differential_ota_second_stage", "common_source_nmos")
    )


def test_compensation_filter_rnmc_requires_noninverting_third_stage():
    """RNMC 3-stage (issue #236): both caps start at the first-stage output --
    comp1 wraps second+third to the output (the outer loop), comp2 wraps the
    second stage alone.  So the second stage must invert and the third must
    not: CS + noninverting_stage passes; CS + CS (comp1 around a
    non-inverting cascade with gain) and a non-inverting second stage (comp2
    around it alone) are both rejected."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "three_stage_opamp_rnmc_single_ended")
    by_name = {v.name: v for cat in modules.values() for v in cat}
    miller = by_name["miller_cap"]

    def variant_map(ss, ts):
        return {
            "second_stage": by_name[ss],
            "third_stage": by_name[ts],
            "comp1": miller,
            "comp2": miller,
        }

    assert is_compensation_compatible(
        topo, variant_map("common_source_nmos", "noninverting_stage_nmos"))
    assert not is_compensation_compatible(
        topo, variant_map("common_source_nmos", "common_source_nmos"))
    assert not is_compensation_compatible(
        topo, variant_map("noninverting_stage_nmos", "common_source_nmos"))
    assert not is_compensation_compatible(
        topo, variant_map("differential_ota_second_stage", "common_source_nmos"))


def test_enumerate_circuits_excludes_positive_feedback_compensation():
    """No enumerated NMC circuit wraps comp1 around a non-inverting
    second+third stage cascade with gain: the composed inversion count
    along every compensation path is either odd (inverting) or zero (pure
    follower chain, no gain)."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "three_stage_opamp_nmc_single_ended")

    for circuit in enumerate_circuits(topo, modules):
        total = (
            stage_inversions(circuit.variant_map["second_stage"])
            + stage_inversions(circuit.variant_map["third_stage"])
        )
        assert total == 0 or total % 2 == 1, circuit.name


def test_output_cardinality_tags_cover_cascode_and_current_source_loads():
    """Single-output folded-cascode and telescopic-cascode loads declare a
    mandatory `out` (wired only in single_ended topologies) and are tagged
    output_cardinality "single"; differential-output folded-cascode loads
    declare mandatory `out1`/`out2` (wired only in fully_differential
    topologies) and are tagged "differential". current_source_load_* are
    also tagged "differential" -- their bias_cmfb-gated branch devices need
    the CMFB loop that only fully_differential topologies wire (issue #112).
    The 4 resistor/active loads have no such constraint and are untagged
    (compatible with either output type)."""
    modules = load_modules()
    cardinalities = {v.name: v.output_cardinality for v in modules["load"]}

    for name in (
        "folded_cascode_load_nmos_input_single_output",
        "folded_cascode_load_pmos_input_single_output",
        "telescopic_cascode_load_pmos",
        "telescopic_cascode_load_nmos",
    ):
        assert cardinalities[name] == "single", name

    for name in (
        "folded_cascode_load_nmos_input_differential_output",
        "folded_cascode_load_pmos_input_differential_output",
        "current_source_load_pmos",
        "current_source_load_nmos",
    ):
        assert cardinalities[name] == "differential", name

    for name in (
        "resistor_load_vdd",
        "resistor_load_gnd",
        "active_load_pmos",
        "active_load_nmos",
    ):
        assert cardinalities[name] is None, name


def test_current_source_loads_consume_bias_cmfb():
    """current_source_load_* declare bias_cmfb as a real input and gate both
    branch devices from it (the CMFB loop sets the branch currents); bias1
    is optional and unreferenced (issue #112)."""
    modules = load_modules()
    for name in ("current_source_load_pmos", "current_source_load_nmos"):
        variant = next(v for v in modules["load"] if v.name == name)
        roles = {p.name: p.role for p in variant.ports}
        assert roles["bias_cmfb"] == "input", name
        assert roles["bias1"] == "optional", name
        for dev in variant.devices:
            assert dev.terminals["g"] == "bias_cmfb", (name, dev.ref)


def test_is_output_type_compatible_denies_cardinality_mismatches():
    """A differential-output folded-cascode load (output_cardinality
    "differential") would leave its mandatory out1/out2 ports floating in a
    single_ended topology (no net_loadout1/net_loadout2 defined there); a
    single-output folded-cascode load (output_cardinality "single") would
    leave its mandatory out port floating in a fully_differential topology.
    Both are rejected."""
    modules = load_modules()
    topologies = load_topologies()
    by_name = {v.name: v for v in modules["load"]}
    se_topo = next(t for t in topologies if t.name == "one_stage_opamp")
    fd_topo = next(t for t in topologies if t.name == "two_stage_opamp_fully_differential")

    diff_load = by_name["folded_cascode_load_nmos_input_differential_output"]
    single_load = by_name["folded_cascode_load_nmos_input_single_output"]

    assert not is_output_type_compatible(se_topo, {"load": diff_load})
    assert not is_output_type_compatible(fd_topo, {"load": single_load})


def test_is_output_type_compatible_allows_matches_and_untagged():
    """A differential-output load matches a fully_differential topology, a
    single-output load matches a single_ended topology, and an untagged load
    (output_cardinality None) is compatible with either."""
    modules = load_modules()
    topologies = load_topologies()
    by_name = {v.name: v for v in modules["load"]}
    se_topo = next(t for t in topologies if t.name == "one_stage_opamp")
    fd_topo = next(t for t in topologies if t.name == "two_stage_opamp_fully_differential")

    diff_load = by_name["folded_cascode_load_nmos_input_differential_output"]
    single_load = by_name["folded_cascode_load_nmos_input_single_output"]
    untagged_load = by_name["resistor_load_gnd"]

    assert is_output_type_compatible(fd_topo, {"load": diff_load})
    assert is_output_type_compatible(se_topo, {"load": single_load})
    assert is_output_type_compatible(se_topo, {"load": untagged_load})
    assert is_output_type_compatible(fd_topo, {"load": untagged_load})


def test_enumerate_circuits_excludes_output_cardinality_mismatches():
    """Every synthesized circuit's load has an output_cardinality compatible
    with its topology's output_type: a differential-output cascode load never
    appears in a single_ended circuit, and a single-output cascode or
    telescopic load never appears in a fully_differential circuit."""
    modules = load_modules()
    topologies = load_topologies()

    se_topo = next(t for t in topologies if t.name == "two_stage_opamp_single_ended")
    for circuit in enumerate_circuits(se_topo, modules):
        assert circuit.variant_map["load"].output_cardinality != "differential"

    fd_topo = next(t for t in topologies if t.name == "two_stage_opamp_fully_differential")
    for circuit in enumerate_circuits(fd_topo, modules):
        assert circuit.variant_map["load"].output_cardinality != "single"


def test_untapped_branch_dc_definition_covers_all_loads():
    """The untapped branch node (in1) is DC-defined for 12 of the 14 loads:
    by a resistor (resistor_load_*), a diode-connected MOSFET
    (active_load_*'s reference side), or a MOSFET source terminal (the
    cascode loads' folding/cascode devices ride the node one V_GS below
    their gate rail). Only current_source_load_* put a bare, rail-gated
    drain on in1 with nothing to define its voltage (issue #112)."""
    modules = load_modules()
    defined = {v.name: untapped_branch_is_dc_defined(v) for v in modules["load"]}
    assert defined == {
        "resistor_load_vdd": True,
        "resistor_load_gnd": True,
        "active_load_pmos": True,
        "active_load_nmos": True,
        "current_source_load_pmos": False,
        "current_source_load_nmos": False,
        "folded_cascode_load_nmos_input_single_output": True,
        "folded_cascode_load_pmos_input_single_output": True,
        "folded_cascode_load_nmos_input_differential_output": True,
        "folded_cascode_load_pmos_input_differential_output": True,
        "telescopic_cascode_load_pmos": True,
        "telescopic_cascode_load_nmos": True,
        "telescopic_cascode_load_wideswing_pmos": True,
        "telescopic_cascode_load_wideswing_nmos": True,
    }


def test_is_load_branch_compatible_denies_current_source_loads_in_single_ended():
    """In a single_ended topology only one first-stage branch is tapped;
    current_source_load_* leave the untapped branch node (net_diff1)
    high-impedance between two series current sources -- no operating point
    is reachable by sizing (issue #112). Rejected in every single-ended
    topology."""
    modules = load_modules()
    topologies = load_topologies()
    by_name = {v.name: v for v in modules["load"]}

    se_names = (
        "one_stage_opamp",
        "two_stage_opamp_single_ended",
        "three_stage_opamp_nmc_single_ended",
        "three_stage_opamp_rnmc_single_ended",
    )
    for topo_name in se_names:
        topo = next(t for t in topologies if t.name == topo_name)
        for load_name in ("current_source_load_pmos", "current_source_load_nmos"):
            assert not is_load_branch_compatible(topo, {"load": by_name[load_name]}), (
                topo_name,
                load_name,
            )


def test_is_load_branch_compatible_allows_defined_branches_and_fd():
    """The other 12 loads define the untapped branch node and pass in
    single-ended topologies; fully_differential topologies tap both branches
    (CM definition is the CMFB loop's job there), so even
    current_source_load_* are not constrained by this filter."""
    modules = load_modules()
    topologies = load_topologies()
    se_topo = next(t for t in topologies if t.name == "two_stage_opamp_single_ended")
    fd_topo = next(t for t in topologies if t.name == "two_stage_opamp_fully_differential")

    for load in modules["load"]:
        if load.name not in ("current_source_load_pmos", "current_source_load_nmos"):
            assert is_load_branch_compatible(se_topo, {"load": load}), load.name
        assert is_load_branch_compatible(fd_topo, {"load": load}), load.name


def test_enumerate_circuits_excludes_high_z_untapped_branch_loads():
    """No synthesized single-ended circuit uses current_source_load_*; the
    fully-differential enumeration still includes them."""
    modules = load_modules()
    topologies = load_topologies()
    cs_loads = {"current_source_load_pmos", "current_source_load_nmos"}

    se_topo = next(t for t in topologies if t.name == "two_stage_opamp_single_ended")
    for circuit in enumerate_circuits(se_topo, modules):
        assert circuit.variant_map["load"].name not in cs_loads

    fd_topo = next(t for t in topologies if t.name == "two_stage_opamp_fully_differential")
    fd_loads = {c.variant_map["load"].name for c in enumerate_circuits(fd_topo, modules)}
    assert cs_loads <= fd_loads


def test_load_branch_is_redundant_with_output_cardinality_today():
    """Invariant pinning issue #150: on the shipped catalog the untapped-
    load-branch filter (``is_load_branch_compatible``) prunes nothing the
    output-cardinality filter (``is_output_type_compatible``) hasn't already
    pruned -- every load it rejects in a single_ended topology is also
    rejected there by its ``output_cardinality`` tag.

    The filter is kept as a *structural* guard against a future or mistagged
    rail-gated single-ended load that the tag alone would wave through (the
    tag is declared intent; load_branch is derived from device wiring). This
    test makes that dormant-by-design redundancy explicit and flips the day a
    load makes load_branch load-bearing -- if it fails, load_branch is now
    catching something the tag doesn't, and issue #150's "no-op today"
    premise is stale (which is the signal to keep the filter, not remove it).
    """
    modules = load_modules()
    topologies = load_topologies()

    for topo in topologies:
        if topo.config.get("output_type") != "single_ended":
            continue
        for load in modules["load"]:
            variant_map = {"load": load}
            if not is_load_branch_compatible(topo, variant_map):
                # load_branch rejects it -> output_cardinality must too,
                # else the guard is silently load-bearing.
                assert not is_output_type_compatible(topo, variant_map), (
                    topo.name,
                    load.name,
                )


def test_is_cmfb_compatible_differential_load_allows_both_cmfb_variants():
    """A load with output_cardinality "differential" has a real bias_cmfb
    consumer (folded_cascode_load_*_input_differential_output's mn3/mn4 or
    mp1/mp2), so either cmfb amp produces a meaningfully different circuit --
    both are compatible in the mirror form matching the gated devices (NMOS
    mn3/mn4 here; the pairing rule is test_is_cmfb_compatible_matches_output_diode_to_load)."""
    modules = load_modules()
    diff_load = next(v for v in modules["load"] if v.name == "folded_cascode_load_nmos_input_differential_output")

    for cmfb_variant in modules["cmfb"]:
        if cmfb_variant.name.endswith("_nmos_mirror"):
            assert is_cmfb_compatible({"load": diff_load, "cmfb": cmfb_variant})


def test_is_cmfb_compatible_other_loads_only_allow_canonical_variant():
    """A load with output_cardinality None declares bias_cmfb as optional and
    never references it, so cmfb.out drives nothing -- only
    CANONICAL_CMFB_VARIANT is allowed through, to avoid enumerating the other
    cmfb variant as a duplicate no-op circuit."""
    modules = load_modules()
    untagged_load = next(v for v in modules["load"] if v.name == "resistor_load_gnd")
    cmfb_by_name = {v.name: v for v in modules["cmfb"]}

    assert is_cmfb_compatible({"load": untagged_load, "cmfb": cmfb_by_name[CANONICAL_CMFB_VARIANT]})
    for name, variant in cmfb_by_name.items():
        if name == CANONICAL_CMFB_VARIANT:
            continue
        assert not is_cmfb_compatible({"load": untagged_load, "cmfb": variant})


def test_is_cmfb_compatible_topology_without_cmfb_slot():
    """A variant_map with no "cmfb" key (single_ended topologies have no cmfb
    slot) is always compatible -- the filter is a no-op."""
    modules = load_modules()
    untagged_load = next(v for v in modules["load"] if v.name == "resistor_load_gnd")
    assert is_cmfb_compatible({"load": untagged_load})


def test_prune_cmfb_keeps_variant_for_differential_load():
    """A load with output_cardinality "differential" has a real bias_cmfb
    consumer -- the cmfb variant is returned unchanged."""
    modules = load_modules()
    diff_load = next(v for v in modules["load"] if v.name == "folded_cascode_load_nmos_input_differential_output")
    cmfb_variant = next(v for v in modules["cmfb"] if v.name == CANONICAL_CMFB_VARIANT)

    assert prune_cmfb(cmfb_variant, diff_load) is cmfb_variant


def test_prune_cmfb_empties_variant_for_other_loads():
    """A load with output_cardinality None has no bias_cmfb consumer -- the
    cmfb variant is replaced with an empty placeholder (no ports, no
    devices), so it contributes nothing to the assembled circuit and
    cmfb.bias is not consumed (required_rail_kinds)."""
    modules = load_modules()
    untagged_load = next(v for v in modules["load"] if v.name == "resistor_load_gnd")
    cmfb_variant = next(v for v in modules["cmfb"] if v.name == CANONICAL_CMFB_VARIANT)

    pruned = prune_cmfb(cmfb_variant, untagged_load)
    assert pruned.name == "cmfb_absent"
    assert pruned.ports == []
    assert pruned.devices == []


def test_has_cm_control():
    """Issue #208: an FD combination whose load doesn't consume the cmfb has
    nothing regulating its output CM; a differential load or a topology
    without a cmfb slot is fine."""
    from circuitgenome.synthesizer.compatibility import has_cm_control
    modules = load_modules()
    loads = {v.name: v for v in modules["load"]}
    cmfb = next(v for v in modules["cmfb"] if v.name == CANONICAL_CMFB_VARIANT)
    assert has_cm_control({"load": loads["current_source_load_nmos"], "cmfb": cmfb})
    assert not has_cm_control({"load": loads["resistor_load_gnd"], "cmfb": cmfb})
    assert has_cm_control({"load": loads["resistor_load_gnd"]})


def test_cmfb_absent_skipped_unless_include_infeasible():
    """Issue #208: default FD enumeration never yields a cmfb_absent circuit;
    include_infeasible brings them back for design-space exploration."""
    modules = load_modules()
    topo = next(t for t in load_topologies()
                if t.name == "two_stage_opamp_fully_differential")
    assert all(c.variant_map["cmfb"].name != "cmfb_absent"
               for c in enumerate_circuits(topo, modules))
    assert any(c.variant_map["cmfb"].name == "cmfb_absent"
               for c in enumerate_circuits(topo, modules,
                                           config={"include_infeasible": True}))


def test_is_half_symmetric():
    """Issue #208: FD _p/_n stage slots must use the same variant (mixed
    halves sit at different DC levels and split the outputs); compensation
    may differ between the halves."""
    from circuitgenome.synthesizer.compatibility import is_half_symmetric
    modules = load_modules()
    topo3 = next(t for t in load_topologies()
                 if t.name == "three_stage_opamp_rnmc_fully_differential")
    topo_buf = next(t for t in load_topologies()
                    if t.name == "two_stage_opamp_buffered_fully_differential")
    same = _stage_variants(modules, third_stage_p="common_source_nmos",
                           third_stage_n="common_source_nmos")
    mixed = _stage_variants(modules, third_stage_p="common_source_nmos",
                            third_stage_n="common_source_pmos")
    assert is_half_symmetric(topo3, same)
    assert not is_half_symmetric(topo3, mixed)

    comps = {v.name: v for v in modules["compensation"]}
    assert is_half_symmetric(topo3, {**same, "comp1_p": comps["miller_cap"],
                                     "comp1_n": comps["indirect_compensation"]})

    followers = {v.name: v for v in modules["output_stage"]}
    assert not is_half_symmetric(topo_buf, {
        "output_stage_p": followers["common_drain_pmos"],
        "output_stage_n": followers["common_drain_nmos"]})


def _stage_variants(modules, **slot_names):
    """Variant-map fragment: {slot: variant} for the named stage variants."""
    stages = {v.name: v for v in modules["amplification_stage"]}
    return {slot: stages[name] for slot, name in slot_names.items()}


def test_orient_cmfb_inverts_for_two_stage_fd():
    """Two-stage FD (issue #165): the output-sensing CM loop traverses one
    inverting stage, so orient_cmfb swaps the amp's sense/vref gates (sense
    from the m1/m3 gates to m2/m4) and renames the variant *_inverting.  The
    resistive averager and every non-amp device are untouched."""
    from circuitgenome.synthesizer.compatibility import orient_cmfb
    modules = load_modules()
    topo2 = next(t for t in load_topologies()
                 if t.name == "two_stage_opamp_fully_differential")
    vmap = _stage_variants(modules, second_stage_p="common_source_nmos",
                           second_stage_n="common_source_nmos")
    rs = next(v for v in modules["cmfb"] if v.name == "resistive_sense_cmfb_pmos_mirror")
    inv = orient_cmfb(rs, topo2, vmap)
    assert inv.name == "resistive_sense_cmfb_pmos_mirror_inverting"
    gates = {d.ref: d.terminals.get("g") for d in inv.devices if d.type != "resistor"}
    assert gates["m1"] == "vref" and gates["m2"] == "sense"
    assert gates["m5"] == "bias"  # tail untouched
    # dda: both pairs swap; the sensed outputs land on the output-side gates.
    dda = next(v for v in modules["cmfb"] if v.name == "dda_cmfb_pmos_mirror")
    dinv = orient_cmfb(dda, topo2, vmap)
    assert dinv.name == "dda_cmfb_pmos_mirror_inverting"
    dg = {d.ref: d.terminals.get("g") for d in dinv.devices}
    assert dg["m1"] == "vref" and dg["m2"] == "in1"
    assert dg["m3"] == "vref" and dg["m4"] == "in2"


def test_orient_cmfb_keeps_stock_polarity_for_even_parity_chain():
    """A net non-inverting chain (CS+CS: two inversions) makes the stock amp
    orientation the negative-feedback one, so it is returned unchanged — no
    shipped template enumerates one since RNMC's rewire (issue #236), but the
    rule is parity, not topology.  The cmfb_absent placeholder also passes
    through untouched."""
    from circuitgenome.synthesizer.compatibility import orient_cmfb
    import dataclasses
    modules = load_modules()
    topo3 = next(t for t in load_topologies()
                 if t.name == "three_stage_opamp_rnmc_fully_differential")
    topo2 = next(t for t in load_topologies()
                 if t.name == "two_stage_opamp_fully_differential")
    vmap3 = _stage_variants(modules, second_stage_p="common_source_nmos",
                            third_stage_p="common_source_pmos",
                            second_stage_n="common_source_nmos",
                            third_stage_n="common_source_pmos")
    rs = next(v for v in modules["cmfb"] if v.name == "resistive_sense_cmfb_pmos_mirror")
    assert orient_cmfb(rs, topo3, vmap3) is rs
    absent = dataclasses.replace(rs, name="cmfb_absent", ports=[], devices=[])
    assert orient_cmfb(absent, topo2, {}) is absent


def test_orient_cmfb_inverts_for_rnmc_three_stage_fd():
    """RNMC three-stage FD (issue #236): common source + noninverting_stage is
    one net inversion — odd, like NMC — so the amp is swapped."""
    from circuitgenome.synthesizer.compatibility import orient_cmfb
    modules = load_modules()
    topo = next(t for t in load_topologies()
                if t.name == "three_stage_opamp_rnmc_fully_differential")
    vmap = _stage_variants(modules, second_stage_p="common_source_nmos",
                           third_stage_p="noninverting_stage_pmos",
                           second_stage_n="common_source_nmos",
                           third_stage_n="noninverting_stage_pmos")
    rs = next(v for v in modules["cmfb"] if v.name == "resistive_sense_cmfb_pmos_mirror")
    assert orient_cmfb(rs, topo, vmap).name == "resistive_sense_cmfb_pmos_mirror_inverting"


def test_orient_cmfb_inverts_for_nmc_three_stage_fd():
    """NMC three-stage FD: the chain is noninverting_stage + common source —
    ONE net inversion despite the three stages, the same odd parity as a
    two-stage (the stage-count rule would wrongly keep stock polarity and
    make the CM loop positive: every CMFB variant railed at the .op gate)."""
    from circuitgenome.synthesizer.compatibility import orient_cmfb
    modules = load_modules()
    topo = next(t for t in load_topologies()
                if t.name == "three_stage_opamp_nmc_fully_differential")
    vmap = _stage_variants(modules, second_stage_p="noninverting_stage_nmos",
                           third_stage_p="common_source_pmos",
                           second_stage_n="noninverting_stage_nmos",
                           third_stage_n="common_source_pmos")
    rs = next(v for v in modules["cmfb"] if v.name == "resistive_sense_cmfb_pmos_mirror")
    assert orient_cmfb(rs, topo, vmap).name == "resistive_sense_cmfb_pmos_mirror_inverting"
    dda = next(v for v in modules["cmfb"] if v.name == "dda_cmfb_pmos_mirror")
    assert orient_cmfb(dda, topo, vmap).name == "dda_cmfb_pmos_mirror_inverting"


def test_enumerate_circuits_cmfb_present_iff_differential_load():
    """For every synthesized fully-differential circuit, the cmfb slot's
    variant has devices iff the load's output_cardinality is "differential" --
    otherwise cmfb is pruned to an empty placeholder and no cmfb_* devices
    appear in the assembled circuit."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_fully_differential")

    for circuit in enumerate_circuits(topo, modules):
        is_differential = circuit.variant_map["load"].output_cardinality == "differential"
        assert bool(circuit.variant_map["cmfb"].devices) == is_differential
        cmfb_device_refs = [ref for ref, _ in circuit.devices if ref.endswith("_cmfb")]
        assert bool(cmfb_device_refs) == is_differential


def test_is_tail_current_compatible_tail_consuming_input_pair_allows_all_variants():
    """differential_pair_pmos references its tail port (s/b: tail on the tail
    transistor), so every tail_current variant supplies a real bias current
    -- all of them are compatible."""
    modules = load_modules()
    by_name = {v.name: v for cat in modules.values() for v in cat}
    input_pair = by_name["differential_pair_pmos"]

    for tail_variant in modules["tail_current"]:
        assert is_tail_current_compatible({"input_pair": input_pair, "tail_current": tail_variant})


def test_is_tail_current_compatible_inverter_based_input_only_allows_canonical_variant():
    """inverter_based_input never references its tail port, so
    tail_current.out drives nothing -- only CANONICAL_TAIL_CURRENT_VARIANT is
    allowed through, to avoid enumerating the other tail_current variants as
    duplicate no-op circuits."""
    modules = load_modules()
    by_name = {v.name: v for cat in modules.values() for v in cat}
    input_pair = by_name["inverter_based_input"]
    tail_by_name = {v.name: v for v in modules["tail_current"]}

    assert is_tail_current_compatible(
        {"input_pair": input_pair, "tail_current": tail_by_name[CANONICAL_TAIL_CURRENT_VARIANT]}
    )
    for name, variant in tail_by_name.items():
        if name == CANONICAL_TAIL_CURRENT_VARIANT:
            continue
        assert not is_tail_current_compatible({"input_pair": input_pair, "tail_current": variant})


def test_prune_tail_current_keeps_variant_for_tail_consuming_input_pair():
    """differential_pair_pmos references its tail port -- the tail_current
    variant is returned unchanged."""
    modules = load_modules()
    by_name = {v.name: v for cat in modules.values() for v in cat}
    input_pair = by_name["differential_pair_pmos"]
    tail_variant = by_name[CANONICAL_TAIL_CURRENT_VARIANT]

    assert prune_tail_current(tail_variant, input_pair) is tail_variant


@pytest.mark.parametrize("template, placeholder", [
    ("two_stage_opamp_single_ended", "tail_current_absent"),
    ("two_stage_opamp_fully_differential", "cmfb_absent"),
])
def test_build_circuit_accepts_its_own_output_with_a_pruned_slot(template, placeholder):
    """A slot pruned to its empty placeholder -- an inverter-based input's
    unused tail current, a single-ended load's unused CMFB -- passes the
    filters again, so the circuit's own variants rebuild it as it was."""
    topology = next(t for t in load_topologies() if t.name == template)
    circuit = next(
        c for c in enumerate_circuits(topology, load_modules(),
                                      {"include_unsupported": True, "include_infeasible": True})
        if any(v.name == placeholder for v in c.variant_map.values()))
    rebuilt = build_circuit(topology, circuit.variant_map)
    assert rebuilt is not None
    assert (rebuilt.name, rebuilt.devices) == (circuit.name, circuit.devices)


def test_prune_tail_current_empties_variant_for_inverter_based_input():
    """inverter_based_input never references its tail port -- the
    tail_current variant is replaced with an empty placeholder (no ports, no
    devices), so it contributes nothing to the assembled circuit and
    tail_current.bias is not consumed (required_rail_kinds)."""
    modules = load_modules()
    by_name = {v.name: v for cat in modules.values() for v in cat}
    input_pair = by_name["inverter_based_input"]
    tail_variant = by_name[CANONICAL_TAIL_CURRENT_VARIANT]

    pruned = prune_tail_current(tail_variant, input_pair)
    assert pruned.name == "tail_current_absent"
    assert pruned.ports == []
    assert pruned.devices == []


def test_enumerate_circuits_tail_current_present_iff_not_inverter_based_input():
    """For every synthesized circuit, the tail_current slot's variant has
    devices iff input_pair is not inverter_based_input -- for
    inverter_based_input circuits, tail_current is pruned to an empty
    placeholder, no tail_current_* devices appear, net_tail is never a device
    terminal (no longer floating), and bias_gen has no rail-7 leg (out7),
    closing out Issue #17. inverter_based_input is parked as unsupported
    (issue #113), so include_unsupported is needed to reach the prune
    path."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "one_stage_opamp")

    for circuit in enumerate_circuits(topo, modules, {"include_unsupported": True}):
        is_inverter_based = circuit.variant_map["input_pair"].name == "inverter_based_input"
        assert bool(circuit.variant_map["tail_current"].devices) != is_inverter_based

        tail_current_device_refs = [ref for ref, _ in circuit.devices if ref.endswith("_tail_current")]
        assert bool(tail_current_device_refs) != is_inverter_based

        if is_inverter_based:
            assert circuit.variant_map["tail_current"].name == "tail_current_absent"

            all_terms = {t for _, dev in circuit.devices for t in dev.terminals.values()}
            assert "net_tail" not in all_terms

            bias_variant = circuit.variant_map["bias_gen"]
            assert "out7" not in {p.name for p in bias_variant.ports}


def test_inverter_based_input_is_parked_unsupported():
    """inverter_based_input carries an ``unsupported:`` reason tag (issue
    #113: self-biased with Vgs pinned at Vcm, and the gm/Id sizer has no
    fixed-Vgs sizing path); differential_ota_second_stage likewise (issue
    #114: two cascaded common-source stages, non-inverting composite --
    positive feedback under every Miller-family compensation variant, and a
    second gain stage/pole the single-gm2 sizing model cannot see); the two
    source followers (common_drain_pmos/common_drain_nmos) are no longer parked --
    they moved to the new output_stage category and enumerate in the
    *_buffered_* topologies; every other variant is enumerable."""
    parked = {
        "inverter_based_input": "#113",
        "differential_ota_second_stage": "#114",
    }
    modules = load_modules()
    for variants in modules.values():
        for v in variants:
            if v.name in parked:
                assert v.unsupported is not None
                assert parked[v.name] in v.unsupported
            else:
                assert v.unsupported is None


def test_enumerate_circuits_excludes_unsupported_variants():
    """Default enumeration never yields a parked variant;
    config={"include_unsupported": True} restores it (used by the
    recognizer round-trip tests and future un-parking work)."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "one_stage_opamp")

    default_pairs = {
        c.variant_map["input_pair"].name for c in enumerate_circuits(topo, modules)
    }
    assert "inverter_based_input" not in default_pairs

    opt_in_pairs = {
        c.variant_map["input_pair"].name
        for c in enumerate_circuits(topo, modules, {"include_unsupported": True})
    }
    assert opt_in_pairs - default_pairs == {"inverter_based_input"}


def test_load_topologies():
    topologies = load_topologies()
    names = [t.name for t in topologies]
    assert "two_stage_opamp_single_ended" in names
    assert "one_stage_opamp" in names
    assert "three_stage_opamp_nmc_single_ended" in names
    assert "three_stage_opamp_rnmc_single_ended" in names
    assert "three_stage_opamp_nmc_fully_differential" in names
    assert "three_stage_opamp_rnmc_fully_differential" in names
    assert "two_stage_opamp_buffered_single_ended" in names
    assert "two_stage_opamp_buffered_fully_differential" in names
    assert "three_stage_opamp_nmc_buffered_single_ended" in names
    assert "three_stage_opamp_rnmc_buffered_single_ended" in names
    assert "three_stage_opamp_nmc_buffered_fully_differential" in names
    assert "three_stage_opamp_rnmc_buffered_fully_differential" in names


def test_enumerate_circuits_nonempty():
    modules = load_modules()
    topologies = load_topologies()
    topo = next(t for t in topologies if t.name == "two_stage_opamp_single_ended")
    circuits = list(enumerate_circuits(topo, modules))
    assert len(circuits) > 0


def test_enumerate_circuits_count():
    """2-stage single-ended: inverter_based_input is parked as unsupported
    (issue #113: no fixed-Vgs sizing path), the two stacked-diode cascode
    tails are tagged bias_infeasible (issue #111), and telescopic_cascode_load_nmos
    is likewise tagged bias_infeasible (issue #189: its self-biased PMOS stack
    pins the cascode node too low, triode-ing the input-side cascode) -- all
    dropped from default enumeration, kept only with include_infeasible for
    design-space exploration. Enumeration covers the 4 tail-consuming input
    pairs x 14 loads x 6 (of 8) tails = 336 input_pair/load/tail_current
    combinations, of which 84 are
    polarity-valid (see test_*_polarity_mismatches). Of those, 60 also have an
    output_cardinality compatible with single_ended (the 24 combos using a
    differential-output cascode load or a current_source_load_* are
    excluded -- the latter carry the "differential" tag for the CMFB-loop
    reason, with is_load_branch_compatible as the structural guard for the
    untapped branch node; issue #112; see
    test_is_output_type_compatible_*); the 6 NMOS-pair combos using the
    bias_infeasible telescopic_cascode_load_nmos (issue #189) drop out, leaving
    54. is_stage_interface_compatible keeps the level-reachable
    amplification_stage variant
    (differential_ota_second_stage is parked as unsupported, issue #114;
    the two followers are no longer in the amplification pool -- they moved
    to the output_stage category and enumerate in the buffered topologies,
    so the count is unchanged): common_source_nmos and its cascoded form
    (cascode_common_source_nmos, issue #544) for the 30
    PMOS-pair combos, common_source_pmos and cascode_common_source_pmos for
    the 24 NMOS-pair combos (see
    test_second_stage_filter_*); all remaining stages have 1 inversion, so
    is_compensation_compatible prunes nothing further here. The two
    wide-swing telescopic loads (issue #129) each add one single-output
    cascode load per polarity, contributing exactly like their self-biased
    twins. The bias generator is constructed, not enumerated, so it
    contributes no factor: (30 x 2 + 24 x 2) x 3 comp = 324."""
    modules = load_modules()
    topologies = load_topologies()
    topo = next(t for t in topologies if t.name == "two_stage_opamp_single_ended")
    circuits = list(enumerate_circuits(topo, modules))
    assert len(circuits) == 324


def _stacked_tail_names(circuits):
    return {
        c.variant_map["tail_current"].name
        for c in circuits
        if c.variant_map.get("tail_current") is not None
        and c.variant_map["tail_current"].name.startswith("stacked_")
    }


def test_enumerate_circuits_drops_bias_infeasible_by_default():
    """The stacked-diode cascode tails (bias_infeasible, issue #111) are
    functionally-correct wiring but do not bias on low-voltage specs, so they
    are dropped from default enumeration -- just like unsupported variants.
    The default two_stage_opamp_single_ended count (324) also drops
    telescopic_cascode_load_nmos (bias_infeasible, issue #189); see
    test_enumerate_circuits_count for the derivation."""
    modules = load_modules()
    topo = next(t for t in load_topologies()
                if t.name == "two_stage_opamp_single_ended")
    circuits = list(enumerate_circuits(topo, modules))
    assert _stacked_tail_names(circuits) == set()
    assert len(circuits) == 324


def test_enumerate_circuits_include_infeasible_keeps_stacked_tails():
    """config={"include_infeasible": True} keeps the bias_infeasible variants
    for design-space exploration. The stacked-diode cascode tails enumerate
    exactly where the wide-swing cascode tails do (same polarity/output
    reachability), adding one stacked-tail circuit per wide-swing cascode-tail
    circuit -- 60 combos (30 PMOS + 30 NMOS); telescopic_cascode_load_nmos
    (issue #189) adds back its 18. Each comes with the plain and the cascoded
    second stage (issue #544), so the default 324 grows by 2 x (60 + 18) = 156
    to 480."""
    modules = load_modules()
    topo = next(t for t in load_topologies()
                if t.name == "two_stage_opamp_single_ended")
    circuits = list(enumerate_circuits(
        topo, modules, config={"include_infeasible": True}))
    assert _stacked_tail_names(circuits) == {
        "stacked_cascode_current_mirror_tail_pmos",
        "stacked_cascode_current_mirror_tail_nmos",
    }
    assert len(circuits) == 480


def test_stacked_cascode_tail_builds_valid_bias_without_rail8():
    """The stacked-diode cascode tail self-biases its cascode gate from the
    reference stack, so it declares no bias_casc port and consumes only rail 7
    (a current interface). The constructed bias generator therefore builds an
    out7 leg but no out8 leg, and the emitted netlist references net_bias7 but
    not net_bias8 -- a complete, valid netlist whose only defect is headroom."""
    modules = load_modules()
    topo = next(t for t in load_topologies()
                if t.name == "two_stage_opamp_single_ended")
    circuit = next(
        c for c in enumerate_circuits(
            topo, modules, config={"include_infeasible": True})
        if c.variant_map["tail_current"].name
        == "stacked_cascode_current_mirror_tail_pmos")
    bias = next(v for v in circuit.variant_map.values()
                if v is not None and v.category == "bias_generation")
    bias_ports = {p.name for p in bias.ports}
    assert "out7" in bias_ports
    assert "out8" not in bias_ports
    netlist = to_flat_spice(circuit)
    assert "net_bias7" in netlist
    assert "net_bias8" not in netlist


def test_enumerate_circuits_fully_differential_count():
    """2-stage fully-differential: of the 84 polarity-valid tail-consuming
    input_pair/load/tail_current combinations (inverter_based_input is
    parked as unsupported, issue #113 -- see test_enumerate_circuits_count),
    48 have an output_cardinality compatible with fully_differential (the 36
    "single"-cardinality combos are excluded). Of those 48, 24 use a
    "differential"-cardinality load (the 2 differential-output cascode loads
    and the 2 current_source_load_*, all real bias_cmfb consumers; issue
    #112) and keep both cmfb variants (24 x 2 = 48); the other 24 have no
    bias_cmfb consumer -- nothing regulates their output CM, so has_cm_control
    skips them by default (issue #208; include_infeasible restores them,
    collapsed to 1 canonical cmfb variant each). 48 effective load/cmfb
    combinations -- 24 PMOS-pair and 24 NMOS-pair, each with 2 reachable
    amplification_stage
    variants, the common-source stage and its cascoded form (issue #544),
    the same one on both output paths (is_half_symmetric)
    (differential_ota_second_stage is parked as
    unsupported, issue #114; the two followers moved to the output_stage
    category, issue #125, so the count is unchanged; see
    test_second_stage_filter_*; both second_stage_p and second_stage_n
    sense the first stage). The bias generator is constructed, not
    enumerated, so it contributes no factor:
    48 x 2 x 9 (comp_p x comp_n) = 864."""
    modules = load_modules()
    topologies = load_topologies()
    topo = next(t for t in topologies if t.name == "two_stage_opamp_fully_differential")
    circuits = list(enumerate_circuits(topo, modules))
    assert len(circuits) == 864


def test_flat_spice_structure():
    modules = load_modules()
    topologies = load_topologies()
    topo = next(t for t in topologies if t.name == "one_stage_opamp")

    # Use the simplest variants for a deterministic test
    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == "differential_pair_pmos"],
        "load": [v for v in modules["load"] if v.name == "resistor_load_gnd"],
        "tail_current": [v for v in modules["tail_current"] if v.name == "resistor_tail_vdd"],
    }

    circuit = next(enumerate_circuits(topo, simple_modules))
    spice = to_flat_spice(circuit, name="test_opamp")

    assert spice.startswith(".subckt test_opamp")
    assert spice.endswith(".ends")
    # Should have the external ports in the header
    for port in topo.external_ports:
        assert port in spice.split("\n")[0]


def test_flat_spice_has_devices():
    modules = load_modules()
    topologies = load_topologies()
    topo = next(t for t in topologies if t.name == "one_stage_opamp")

    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == "differential_pair_pmos"],
        "load": [v for v in modules["load"] if v.name == "resistor_load_gnd"],
        "tail_current": [v for v in modules["tail_current"] if v.name == "resistor_tail_vdd"],
    }

    circuit = next(enumerate_circuits(topo, simple_modules))
    spice = to_flat_spice(circuit)
    lines = [l for l in spice.split("\n") if l and not l.startswith(".")]
    assert len(lines) > 0


def test_hierarchical_spice_has_subckt_definitions():
    modules = load_modules()
    topologies = load_topologies()
    topo = next(t for t in topologies if t.name == "one_stage_opamp")

    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == "differential_pair_pmos"],
        "load": [v for v in modules["load"] if v.name == "resistor_load_gnd"],
        "tail_current": [v for v in modules["tail_current"] if v.name == "resistor_tail_vdd"],
    }

    circuit = next(enumerate_circuits(topo, simple_modules))
    spice = to_hierarchical_spice(circuit, name="test_opamp_hier")

    # Should have module subcircuit definitions
    assert ".subckt differential_pair_pmos" in spice
    assert ".subckt resistor_load_gnd" in spice
    # Should have top-level definition
    assert ".subckt test_opamp_hier" in spice
    # Should have X-instances
    assert "Xinput_pair" in spice


def test_synthesize_api():
    circuits = synthesize({"stages": 1, "output_type": "single_ended"})
    assert len(circuits) > 0
    # All circuits should come from the one_stage_opamp topology
    for c in circuits:
        assert c.topology == "one_stage_opamp"


def test_synthesize_topology_filter():
    circuits = synthesize({"topology": "two_stage_opamp_single_ended"})
    assert len(circuits) > 0
    for c in circuits:
        assert c.topology == "two_stage_opamp_single_ended"


def test_enumerate_three_stage_single_ended_count():
    """3-stage single-ended (NMC/RNMC): 54 single-ended-valid
    input_pair/load/tail_current combinations (polarity, output-cardinality,
    and untapped-branch filters, with inverter_based_input parked as
    unsupported, issue #113, and telescopic_cascode_load_nmos tagged
    bias_infeasible, issue #189; see test_enumerate_circuits_count -- the 54
    includes the two wide-swing telescopic loads, issue #129).

    The enumerable amplification variants per pair polarity are one CS stage
    (common_source_nmos or _pmos, level-reachable) and one non-inverting
    stage (noninverting_stage_nmos or _pmos, issue #139); the second_stage
    slot senses the first stage so the stage-interface filter keeps only the
    matching-polarity pair (1 CS + 1 non-inverting = 2 candidates), while the
    third_stage slot is unconstrained by that filter and keeps both CS
    variants plus both non-inverting variants (see test_second_stage_filter_*).
    differential_ota_second_stage stays parked (issue #114) and the followers
    live in output_stage (issue #125), so neither is a gain-slot candidate.

    The compensation parity filter (issues #114/#139) then splits the schemes:
    - RNMC comp2 wraps the second stage alone and comp1 wraps the
      second+third cascade (issue #236): comp2 forces the second stage
      inverting (the 1 level-reachable CS stage), and comp1 then forces the
      third stage non-inverting (either of the 2 non-inverting variants), so
      54 x 1 second x 2 third x 3 comp1 x 3 comp2 = 972.
    - NMC comp1 wraps the second+third cascade and comp2 wraps the third
      alone: comp2 forces the third stage inverting (CS, either of the 2 CS
      variants), and comp1 then forces the second stage non-inverting (the
      1 level-reachable non-inverting stage), so 54 x 1 second x 2 third
      x 3 comp1 x 3 comp2 = 972. Before issue #139 no non-inverting gain
      stage existed, so NMC enumerated zero.
    The cascoded common-source stage (issue #544) inverts like the plain
    one, so it doubles the choice in each scheme's inverting slot: the
    second stage under RNMC, the third under NMC.  2 x 972 = 1,944 each.
    The bias generator is constructed, not enumerated, so it adds no factor."""
    modules = load_modules()
    topologies = load_topologies()
    expected = {
        "three_stage_opamp_nmc_single_ended": 1944,
        "three_stage_opamp_rnmc_single_ended": 1944,
    }
    for name, count in expected.items():
        topo = next(t for t in topologies if t.name == name)
        circuits = list(enumerate_circuits(topo, modules))
        assert len(circuits) == count, name


def test_enumerate_three_stage_fully_differential_nonempty():
    """FD RNMC enumerates 15 552 circuits (48 effective load/cmfb combos x
    ss x ts shared by both paths -- is_half_symmetric, issue #208 -- x
    comp1 x comp2 per path: 48 x 2 x 2 x 9^2; see
    test_enumerate_circuits_fully_differential_count for the 48-combo
    split, and test_enumerate_three_stage_fully_differential_count for the
    full set); here just check the iterator's first circuit. FD NMC is now
    non-empty too: the
    noninverting_stage_* variants (issue #139) supply the non-inverting
    second stage that comp1 needs (comp1 wraps second+third, comp2 wraps the
    inverting CS third), so the parity filter (issue #114) admits the chain."""
    modules = load_modules()
    topologies = load_topologies()
    topo = next(t for t in topologies
                if t.name == "three_stage_opamp_rnmc_fully_differential")
    circuit = next(enumerate_circuits(topo, modules))
    assert circuit.topology == "three_stage_opamp_rnmc_fully_differential"
    # The cmfb_absent loads are skipped by default (issue #208), so the first
    # circuit has a real cmfb and keeps vcm_ref (issue #18); see
    # test_vcm_ref_dropped_when_cmfb_pruned for both branches.
    assert circuit.variant_map["load"].output_cardinality == "differential"
    assert circuit.external_ports == [
        "ibias", "vcm_ref", "in1", "in2", "outp", "outn", "vdd!", "gnd!"]

    topo = next(t for t in topologies
                if t.name == "three_stage_opamp_nmc_fully_differential")
    assert next(enumerate_circuits(topo, modules), None) is not None


def test_vcm_ref_dropped_when_cmfb_pruned():
    """vcm_ref is present only when cmfb is a real consumer (issue #18).

    vcm_ref is wired solely via cmfb.vref. For a load whose output_cardinality
    isn't "differential", prune_cmfb empties the cmfb variant, so vcm_ref would
    be an unconnected external pin -- it is dropped from external_ports. A
    differential-output load keeps a real cmfb, so vcm_ref stays. The
    cmfb_absent combinations are bias-infeasible (issue #208), so they are
    enumerated only with include_infeasible."""
    modules = load_modules()
    topologies = load_topologies()
    topo = next(t for t in topologies
                if t.name == "two_stage_opamp_fully_differential")

    seen: dict[str, list[str]] = {}
    for circuit in enumerate_circuits(topo, modules,
                                      config={"include_infeasible": True}):
        cardinality = circuit.variant_map["load"].output_cardinality
        key = "differential" if cardinality == "differential" else "other"
        if key not in seen:
            seen[key] = circuit.external_ports
        if len(seen) == 2:
            break

    assert "vcm_ref" in seen["differential"]
    assert "vcm_ref" not in seen["other"]
    # Only vcm_ref differs; the rest of the interface is unchanged.
    assert [p for p in seen["differential"] if p != "vcm_ref"] == seen["other"]


def test_enumerate_two_stage_opamp_buffered_count():
    """The buffered 2-stage topologies insert a follower output_stage slot
    after the amplification stage (issue #125's un-parked followers, now in
    the output_stage category). Each buffered circuit's amplification stage
    is the same as its unbuffered sibling's, and the follower senses that
    stage's output, not the first stage's, so no filter ties it to the input
    pair: each combination takes either follower (common_drain_pmos or
    common_drain_nmos), so the count is exactly the unbuffered count x 2:
    SE 324 -> 648, FD 864 -> 1,728 (FD
    output_stage_p/_n must use the same follower, is_half_symmetric, issue
    #208)."""
    modules = load_modules()
    topologies = load_topologies()
    expected = {
        "two_stage_opamp_buffered_single_ended": 648,
        "two_stage_opamp_buffered_fully_differential": 1728,
    }
    for name, count in expected.items():
        topo = next(t for t in topologies if t.name == name)
        circuits = list(enumerate_circuits(topo, modules))
        assert len(circuits) == count, name


def test_enumerate_three_stage_buffered_single_ended_count():
    """Buffered 3-stage single-ended: like the unbuffered siblings, NMC's
    comp1 wraps the second+third cascade and comp2 the inverting CS third, so
    the second stage must be non-inverting -- supplied by the
    noninverting_stage_* variants (issue #139); the follower output_stage then
    doubles the unbuffered 1,944 to 3,888. RNMC's comp2 wraps the inverting CS
    second stage alone and comp1 the second+third cascade, so the third stage
    must be non-inverting, and the follower likewise doubles the
    unbuffered 1,944 to 3,888."""
    modules = load_modules()
    topologies = load_topologies()
    expected = {
        "three_stage_opamp_nmc_buffered_single_ended": 3888,
        "three_stage_opamp_rnmc_buffered_single_ended": 3888,
    }
    for name, count in expected.items():
        topo = next(t for t in topologies if t.name == name)
        circuits = list(enumerate_circuits(topo, modules))
        assert len(circuits) == count, name


def test_enumerate_three_stage_buffered_fully_differential_nonempty():
    """Buffered FD RNMC yields a valid first circuit (the full set is counted
    by test_enumerate_three_stage_fully_differential_count); buffered FD NMC
    is now also non-empty -- the
    non-inverting second stage (noninverting_stage_*, issue #139) satisfies the
    comp1_p/comp1_n parity requirement (comp wraps second+third), so the chain
    is admitted. Mirror of the buffered NMC SE == 3888 assertion above."""
    modules = load_modules()
    topologies = load_topologies()
    topo = next(t for t in topologies
                if t.name == "three_stage_opamp_rnmc_buffered_fully_differential")
    assert next(enumerate_circuits(topo, modules), None) is not None

    topo = next(t for t in topologies
                if t.name == "three_stage_opamp_nmc_buffered_fully_differential")
    assert next(enumerate_circuits(topo, modules), None) is not None


# ---------------------------------------------------------------------------
# Early pruning: the slots are filled one at a time and the filters asked
# after each one, so a rejected choice takes its whole subtree with it.
# ---------------------------------------------------------------------------

_FD_THREE_STAGE_COUNTS = {
    "three_stage_opamp_nmc_fully_differential": 15_552,
    "three_stage_opamp_rnmc_fully_differential": 15_552,
    "three_stage_opamp_nmc_buffered_fully_differential": 31_104,
    "three_stage_opamp_rnmc_buffered_fully_differential": 31_104,
}
_INCLUDE_ALL = {"include_unsupported": True, "include_infeasible": True}


def _candidate_pools(topology, modules, config):
    """The slots :func:`enumerate_circuits` fills and each one's candidates.

    :param topology: The template.
    :param modules: Module variant pool, keyed by category name.
    :param config: The enumeration config, or ``None``.
    :returns: ``(slots, pools)``: the slots without ``bias_generation`` and,
        in the same order, each slot's variants under ``config``.
    """
    config = config or {}
    slots = [s for s in topology.slots if s.category != "bias_generation"]
    pools = [[v for v in modules.get(s.category, [])
              if (config.get("include_unsupported") or v.unsupported is None)
              and (config.get("include_infeasible") or v.bias_infeasible is None)]
             for s in slots]
    return slots, pools


def _plain_product(topology, modules, config):
    """The enumeration without early pruning: every combination of the full
    product, filtered once it is complete.

    :param topology: The template.
    :param modules: Module variant pool, keyed by category name.
    :param config: The enumeration config, or ``None``.
    :returns: The circuits, in product order.
    """
    slots, pools = _candidate_pools(topology, modules, config)
    circuits = []
    for combination in itertools.product(*pools):
        variant_map = {slot.name: variant for slot, variant in zip(slots, combination)}
        if not (config or {}).get("include_infeasible") and not has_cm_control(variant_map):
            continue
        circuit = build_circuit(topology, variant_map)
        if circuit is not None:
            circuits.append(circuit)
    return circuits


def _small_templates(largest_product):
    """Every built-in template whose full product is small enough to walk.

    :param largest_product: The most combinations a template may have with
        every opt-in variant included.
    :returns: ``pytest.param(circuit_type, template name)`` for each.
    """
    params = []
    for circuit_type in CIRCUIT_TYPE_FILES:
        modules, topologies = load_circuit_type(circuit_type)
        for topology in topologies:
            _slots, pools = _candidate_pools(topology, modules, _INCLUDE_ALL)
            product = 1
            for pool in pools:
                product *= len(pool)
            if product <= largest_product:
                params.append(pytest.param(circuit_type, topology.name,
                                           id=f"{circuit_type}:{topology.name}"))
    return params


@pytest.mark.parametrize("circuit_type, name", _small_templates(largest_product=20_000))
@pytest.mark.parametrize("config", [None, _INCLUDE_ALL], ids=["default", "include_all"])
def test_early_pruning_enumerates_what_the_plain_product_does(circuit_type, name, config):
    """Dropping a rejected choice with everything built on it loses no circuit
    and adds none: the circuits and their order are those of the full product
    filtered at the end.  This holds only while every filter accepts a partial
    combination (a slot the map does not hold imposes no constraint)."""
    modules, topologies = load_circuit_type(circuit_type)
    topology = next(t for t in topologies if t.name == name)
    assert list(enumerate_circuits(topology, modules, config)) == \
        _plain_product(topology, modules, config)


@pytest.mark.parametrize("name", _FD_THREE_STAGE_COUNTS)
def test_fd_three_stage_reaches_its_first_circuit_without_walking_the_product(name, monkeypatch):
    """A fully-differential three-stage template has 131 million combinations
    (524 million buffered), and the first 12.8 million of the plain template
    are all invalid: the first loads are single-output ones.  Asking the
    filters after each slot rejects such a load once, so the first circuit
    comes after a few hundred filter calls."""
    calls = []
    passes_filters = synthesizer_module._passes_filters
    monkeypatch.setattr(synthesizer_module, "_passes_filters",
                        lambda *args: calls.append(1) or passes_filters(*args))
    topology = next(t for t in load_topologies() if t.name == name)
    assert next(enumerate_circuits(topology, load_modules())).topology == name
    assert len(calls) < 1_000


@pytest.mark.slow
@pytest.mark.parametrize("name, count", _FD_THREE_STAGE_COUNTS.items())
def test_enumerate_three_stage_fully_differential_count(name, count):
    """The fully-differential three-stage templates build exactly the counts
    ``docs/topology_counts.rst`` gives for them."""
    topology = next(t for t in load_topologies() if t.name == name)
    assert sum(1 for _ in enumerate_circuits(topology, load_modules())) == count


def test_synthesize_three_stage_single_ended_filters():
    """Filtering by stages=3 + output_type + compensation_scheme now selects
    the 3-stage single-ended *family* -- both the plain topology and its
    buffered sibling share the same config triple (the buffered variant just
    inserts a follower output_stage), so the filter spans both. Filtering by
    exact topology name still selects exactly one."""
    nmc = synthesize({"stages": 3, "output_type": "single_ended", "compensation_scheme": "nested_miller"})
    rnmc = synthesize({"stages": 3, "output_type": "single_ended", "compensation_scheme": "reversed_nested_miller"})

    # NMC now enumerates: the noninverting_stage_* variants (issue #139) supply
    # the non-inverting second stage comp1 requires, so the config triple
    # matches both the plain (1,944) and buffered (3,888) NMC single-ended
    # topologies.
    assert len(nmc) == 1944 + 3888
    assert {c.topology for c in nmc} == {
        "three_stage_opamp_nmc_single_ended",
        "three_stage_opamp_nmc_buffered_single_ended",
    }

    # The config triple now matches both the plain (1,944) and buffered
    # (3,888) RNMC single-ended topologies.
    assert len(rnmc) == 1944 + 3888
    assert {c.topology for c in rnmc} == {
        "three_stage_opamp_rnmc_single_ended",
        "three_stage_opamp_rnmc_buffered_single_ended",
    }

    # The exact-topology filter still isolates just the plain topology.
    plain = synthesize({"topology": "three_stage_opamp_rnmc_single_ended"})
    assert len(plain) == 1944
    assert all(c.topology == "three_stage_opamp_rnmc_single_ended" for c in plain)


def test_three_stage_opamp_rnmc_buffered_flat_spice_structure():
    # The follower moved to the output_stage category (issue #125), so it can
    # no longer be a gain (second/third) stage; the 3-stage buffered RNMC
    # topology inserts it in the output_stage slot after the amplification
    # stages.  RNMC's comp1 wraps second+third (issue #236), so the parity
    # filter pairs an inverting CS second stage with a non-inverting third.
    modules = load_modules()
    topologies = load_topologies()
    topo = next(t for t in topologies if t.name == "three_stage_opamp_rnmc_buffered_single_ended")

    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == "differential_pair_pmos"],
        "load": [v for v in modules["load"] if v.name == "resistor_load_gnd"],
        "tail_current": [v for v in modules["tail_current"] if v.name == "resistor_tail_vdd"],
        "amplification_stage": [v for v in modules["amplification_stage"]
                                if v.name in ("common_source_nmos", "noninverting_stage_nmos")],
        "output_stage": [v for v in modules["output_stage"] if v.name == "common_drain_pmos"],
        "compensation": [v for v in modules["compensation"] if v.name == "miller_cap"],
    }

    circuit = next(enumerate_circuits(topo, simple_modules))
    assert circuit.variant_map["second_stage"].name == "common_source_nmos"
    assert circuit.variant_map["third_stage"].name == "noninverting_stage_nmos"
    assert circuit.variant_map["output_stage"].name == "common_drain_pmos"
    spice = to_flat_spice(circuit, name="test_3stage")

    assert spice.startswith(".subckt test_3stage")
    assert spice.endswith(".ends")
    for port in topo.external_ports:
        assert port in spice.split("\n")[0]

    lines = spice.split("\n")
    assert sum(1 for l in lines if l.split()[0].endswith("_comp1")) == 1
    assert sum(1 for l in lines if l.split()[0].endswith("_comp2")) == 1
    assert any(l.split()[0].endswith("_second_stage") for l in lines)
    assert any(l.split()[0].endswith("_third_stage") for l in lines)
    assert any(l.split()[0].endswith("_output_stage") for l in lines)


def test_three_stage_opamp_rnmc_buffered_hierarchical_spice():
    # The follower (common_drain_nmos) moved to the output_stage category
    # (issue #125), so this hierarchical-serialization structure check now
    # exercises it in the buffered RNMC topology's output_stage slot.
    modules = load_modules()
    topologies = load_topologies()
    topo = next(t for t in topologies if t.name == "three_stage_opamp_rnmc_buffered_single_ended")

    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == "differential_pair_nmos"],
        "load": [v for v in modules["load"] if v.name == "active_load_pmos"],
        "tail_current": [v for v in modules["tail_current"] if v.name == "current_mirror_tail_nmos"],
        "amplification_stage": [v for v in modules["amplification_stage"]
                                if v.name in ("common_source_pmos", "noninverting_stage_pmos")],
        "output_stage": [v for v in modules["output_stage"] if v.name == "common_drain_nmos"],
        "compensation": [v for v in modules["compensation"] if v.name == "miller_cap_with_nulling_resistor"],
    }

    circuit = next(enumerate_circuits(topo, simple_modules))
    spice = to_hierarchical_spice(circuit, name="test_3stage_rnmc_hier")

    assert ".subckt common_drain_nmos" in spice
    assert ".subckt miller_cap_with_nulling_resistor" in spice
    assert ".subckt test_3stage_rnmc_hier" in spice
    assert "Xsecond_stage" in spice
    assert "Xthird_stage" in spice
    assert "Xoutput_stage" in spice
    assert "Xcomp1" in spice
    assert "Xcomp2" in spice


def _variant_map_for(modules, topo, overrides):
    """Build a variant_map covering every enumerated slot in *topo*:
    ``overrides`` picks a variant by name for specific slots, every other
    slot gets its first available variant (its choice doesn't affect
    bias-rail usage).  The bias_generation slot is skipped -- its variant is
    constructed from the others, not enumerated."""
    variant_map = {}
    for slot in topo.slots:
        if slot.category == "bias_generation":
            continue
        if slot.name in overrides:
            variant_map[slot.name] = next(
                v for v in modules[slot.category] if v.name == overrides[slot.name]
            )
        else:
            variant_map[slot.name] = modules[slot.category][0]
    return variant_map


# ─── Typed rail-kind demand analysis (bias_construction.py) ─────────────────


def test_required_rail_kinds_simple_load_one_stage():
    """A simple load (no bias inputs) with a resistor tail (no bias rail) in
    a topology with no second_stage/third_stage slot consumes none of the
    bias rails -- there is nothing to construct."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "one_stage_opamp")
    variant_map = _variant_map_for(
        modules, topo, {"load": "resistor_load_gnd", "tail_current": "resistor_tail_vdd"}
    )
    assert required_rail_kinds(topo, variant_map) == {}


def test_required_rail_kinds_telescopic_cascode_is_cascode_kind():
    """A telescopic cascode load only references bias1
    (bias2/bias3/bias_cmfb are declared optional but unused), and its
    consumers are PMOS cascode gates whose source is an internal node -- the
    rail needs |V_GS| plus the stack's saturation ceiling below vdd, i.e.
    the cascode_vdd level leg."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "one_stage_opamp")
    variant_map = _variant_map_for(
        modules,
        topo,
        {"load": "telescopic_cascode_load_pmos", "tail_current": "resistor_tail_vdd"},
    )
    assert required_rail_kinds(topo, variant_map) == {1: "cascode_vdd"}


def test_required_rail_kinds_folded_cascode_single_output():
    """A single-output folded-cascode load references bias1 (folding-source
    gates with source on a supply -> gate kind of that supply) and bias2
    (PMOS cascode gates, internal-node source -> cascode_vdd)."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "one_stage_opamp")
    variant_map = _variant_map_for(
        modules,
        topo,
        {
            "load": "folded_cascode_load_nmos_input_single_output",
            "tail_current": "resistor_tail_gnd",
        },
    )
    assert required_rail_kinds(topo, variant_map) == {1: "gate_vdd", 2: "cascode_vdd"}


def test_required_rail_kinds_folded_cascode_differential_output():
    """A differential-output folded-cascode load references all four of its
    bias rails: folding sources at vdd (rail 1 gate_vdd), the PMOS cascode
    rank off the folding nodes (rail 2 cascode_vdd), the NMOS cascode rank
    over the output tails (rail 3 cascode_gnd), and the output tail sinks at
    gnd (rail 4 gate_gnd -- wired straight to net_bias4 in topologies
    without a cmfb slot)."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "one_stage_opamp")
    variant_map = _variant_map_for(
        modules,
        topo,
        {
            "load": "folded_cascode_load_nmos_input_differential_output",
            "tail_current": "resistor_tail_gnd",
        },
    )
    assert required_rail_kinds(topo, variant_map) == {
        1: "gate_vdd", 2: "cascode_vdd", 3: "cascode_gnd", 4: "gate_gnd",
    }


@pytest.mark.parametrize(
    "stage_name,expected",
    [
        ("common_source_nmos", "gate_vdd"),        # PMOS current source, source at vdd
        ("common_source_pmos", "gate_gnd"),   # NMOS sink, source at gnd
        ("differential_ota_second_stage", "gate_vdd"),
    ],
)
def test_required_rail_kinds_second_stage_rail_5(stage_name, expected):
    """Even with a simple load, two_stage_opamp_single_ended's second_stage
    slot taps its own dedicated rail 5; the kind follows the supply its bias
    gate's source sits on."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_single_ended")
    variant_map = _variant_map_for(
        modules,
        topo,
        {
            "load": "resistor_load_gnd",
            "tail_current": "resistor_tail_vdd",
            "second_stage": stage_name,
        },
    )
    assert required_rail_kinds(topo, variant_map) == {5: expected}


@pytest.mark.parametrize(
    "stage_name,expected",
    [
        ("common_drain_pmos", "gate_vdd"),         # PMOS current source, source at vdd
        ("common_drain_nmos", "gate_gnd"),    # NMOS sink, source at gnd
    ],
)
def test_required_rail_kinds_output_stage_rail_6(stage_name, expected):
    """The source followers moved to the output_stage category (issue #125);
    two_stage_opamp_buffered_single_ended's output_stage slot taps its own dedicated
    rail 6, and the kind follows the supply its bias gate's source sits on."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_buffered_single_ended")
    # Each follower gets the opposite-type CS amp stage: common_source_nmos +
    # common_drain_pmos, common_source_pmos + common_drain_nmos. No filter
    # requires that pairing (either follower builds with either stage).
    amp_stage = "common_source_nmos" if stage_name == "common_drain_pmos" else "common_source_pmos"
    variant_map = _variant_map_for(
        modules,
        topo,
        {
            "load": "resistor_load_gnd",
            "tail_current": "resistor_tail_vdd",
            "second_stage": amp_stage,
            "output_stage": stage_name,
        },
    )
    assert required_rail_kinds(topo, variant_map)[6] == expected


@pytest.mark.parametrize(
    "tail_name,expected",
    [
        ("current_mirror_tail_nmos", {7: "current_source"}),
        ("cascode_current_mirror_tail_nmos",
         {7: "current_source", 8: "cascode_gnd"}),
        ("current_mirror_tail_pmos", {7: "current_sink"}),
        ("cascode_current_mirror_tail_pmos",
         {7: "current_sink", 8: "cascode_vdd"}),
    ],
)
def test_required_rail_kinds_mirror_tails_are_current_interfaces(tail_name, expected):
    """A mirror tail brings its own reference diode on rail 7, making the
    rail a *current* interface: an NMOS diode wants current sourced in, a
    PMOS diode wants it sunk out. The diode vote wins over the tail's own
    mirror-output gate riding on the same rail. The wide-swing cascode
    tails (issue #111) additionally consume rail 8 as a cascode level
    (output cascode gate with its source on an internal stack node)."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "one_stage_opamp")
    variant_map = _variant_map_for(
        modules, topo, {"load": "resistor_load_gnd", "tail_current": tail_name}
    )
    assert required_rail_kinds(topo, variant_map) == expected


def test_required_rail_kinds_third_stage_uses_rail_6():
    """In a three-stage topology, second_stage and third_stage tap their own
    dedicated rails 5 and 6, independent of load/tail_current rails."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "three_stage_opamp_nmc_single_ended")
    variant_map = _variant_map_for(
        modules, topo, {"load": "resistor_load_gnd", "tail_current": "resistor_tail_vdd"}
    )
    assert required_rail_kinds(topo, variant_map) == {5: "gate_vdd", 6: "gate_vdd"}


@pytest.mark.parametrize("cmfb_name", ["resistive_sense_cmfb_nmos_mirror", "dda_cmfb_nmos_mirror"])
def test_required_rail_kinds_cmfb_rail_4(cmfb_name):
    """Both cmfb variants sink their tail current through an NMOS gated by
    rail 4 (source at gnd), so a real cmfb always makes rail 4 gate_gnd --
    one generator now serves it alongside the vdd-flavored rails 1/5 (the
    consumer set that used to be routed to resistor_bias only)."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_fully_differential")
    variant_map = _variant_map_for(
        modules,
        topo,
        {
            "load": "folded_cascode_load_nmos_input_differential_output",
            "tail_current": "resistor_tail_gnd",
            "cmfb": cmfb_name,
            "second_stage_p": "common_source_nmos",
            "second_stage_n": "common_source_nmos",
        },
    )
    assert required_rail_kinds(topo, variant_map) == {
        1: "gate_vdd", 2: "cascode_vdd", 3: "cascode_gnd", 4: "gate_gnd",
        5: "gate_vdd",
    }


def test_required_rail_kinds_conflicting_gate_votes_fall_to_tunable():
    """second_stage_p and second_stage_n share rail 5; picking one variant of
    each flavor makes the rail demand both supplies at once -- no diode leg
    can serve both, so the rail falls back to the tunable resistor leg."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_fully_differential")
    variant_map = _variant_map_for(
        modules,
        topo,
        {
            "load": "resistor_load_gnd",
            "tail_current": "resistor_tail_vdd",
            "second_stage_p": "common_source_nmos",
            "second_stage_n": "common_source_pmos",
        },
    )
    assert required_rail_kinds(topo, variant_map)[5] == "tunable"


def test_required_rail_kinds_ignores_pruned_placeholders():
    """Construction runs after prune_cmfb: a load with no real bias_cmfb
    consumer gets an empty cmfb placeholder, so rail 4 is not consumed at
    all -- whereas the raw (unpruned) cmfb variant would demand a gate_gnd
    leg for a rail that drives nothing. build_circuit guarantees this
    ordering (see the enumerate_circuits pipeline)."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_fully_differential")
    variant_map = _variant_map_for(
        modules,
        topo,
        {
            "load": "resistor_load_gnd",
            "tail_current": "resistor_tail_vdd",
            "cmfb": CANONICAL_CMFB_VARIANT,
            "second_stage_p": "common_source_nmos",
            "second_stage_n": "common_source_nmos",
        },
    )
    assert 4 in required_rail_kinds(topo, variant_map)  # raw cmfb: wrong
    variant_map["cmfb"] = prune_cmfb(variant_map["cmfb"], variant_map["load"])
    assert required_rail_kinds(topo, variant_map) == {5: "gate_vdd"}


def test_required_rail_kinds_all_seven_rails():
    """A differential-output folded-cascode load (rails 1-4), second_stage
    and third_stage (rails 5, 6), and a current-mirror tail (rail 7)
    together consume rails 1-7, each with its own kind."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "three_stage_opamp_nmc_single_ended")
    variant_map = _variant_map_for(
        modules,
        topo,
        {
            "load": "folded_cascode_load_nmos_input_differential_output",
            "tail_current": "current_mirror_tail_nmos",
        },
    )
    assert required_rail_kinds(topo, variant_map) == {
        1: "gate_vdd", 2: "cascode_vdd", 3: "cascode_gnd", 4: "gate_gnd",
        5: "gate_vdd", 6: "gate_vdd", 7: "current_source",
    }


@pytest.mark.parametrize(
    "tail_name,expected",
    [
        ("current_mirror_tail_pmos", "vdd"),
        ("cascode_current_mirror_tail_pmos", "vdd"),
        ("current_mirror_tail_nmos", "gnd"),
        ("cascode_current_mirror_tail_nmos", "gnd"),
        ("resistor_tail_vdd", None),
        ("resistor_tail_gnd", None),
    ],
)
def test_rail_flavor_from_diode_tail_reference(tail_name, expected):
    """The mirror tails' reference diode on ``bias`` resolves by channel
    type; resistor tails have no diode."""
    modules = load_modules()
    tail = next(v for v in modules["tail_current"] if v.name == tail_name)
    assert rail_flavor_from_diode(tail.devices, "bias") == expected


# ─── Bias construction (bias_construction.py) ───────────────────────────────


def _constructed_for(topo_name, overrides):
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == topo_name)
    variant_map = _variant_map_for(modules, topo, overrides)
    return construct_bias_generation(topo, variant_map, load_bias_legs())


def test_construct_bias_generation_no_consumed_rails():
    """No consumed rails -> just the master reference (which also gives the
    ibias pin its DC path), no pref branch, no out ports."""
    variant = _constructed_for(
        "one_stage_opamp",
        {"load": "resistor_load_gnd", "tail_current": "resistor_tail_vdd"},
    )
    assert variant.name == "constructed_bias"
    assert variant.category == "bias_generation"
    assert [p.name for p in variant.ports] == ["ibias", "vdd", "gnd"]
    assert [d.ref for d in variant.devices] == ["mnref"]


def test_construct_bias_generation_gate_vdd_leg_mirrors_master_directly():
    """A gate_vdd rail needs no pref branch: its NMOS mirror gates on ibias
    and its diode-connected PMOS is the mirror master of the consumer's
    gate."""
    variant = _constructed_for(
        "two_stage_opamp_single_ended",
        {
            "load": "resistor_load_gnd",
            "tail_current": "resistor_tail_vdd",
            "second_stage": "common_source_nmos",
        },
    )
    assert [p.name for p in variant.ports] == ["ibias", "out5", "vdd", "gnd"]
    devices = {d.ref: d for d in variant.devices}
    assert set(devices) == {"mnref", "mn5", "mp5"}
    assert devices["mn5"].terminals == {"d": "out5", "g": "ibias", "s": "gnd", "b": "gnd"}
    assert devices["mp5"].terminals == {"d": "out5", "g": "out5", "s": "vdd", "b": "vdd"}


def test_construct_bias_generation_gate_gnd_leg_brings_pref_branch():
    """A gate_gnd rail mirrors from the PMOS-side reference: the pref branch
    is emitted (once) and the leg's diode-connected NMOS is the mirror
    master of the consumer's gate. pref is not a port -- it stays a
    slot-internal net."""
    variant = _constructed_for(
        "two_stage_opamp_single_ended",
        {
            "load": "resistor_load_gnd",
            "tail_current": "resistor_tail_vdd",
            "second_stage": "common_source_pmos",
        },
    )
    assert [p.name for p in variant.ports] == ["ibias", "out5", "vdd", "gnd"]
    devices = {d.ref: d for d in variant.devices}
    assert set(devices) == {"mnref", "mnfeed", "mpfeed", "mpcasc", "mncdio",
                            "mnpref", "mncasc", "mppref", "mp5", "mn5"}
    assert devices["mp5"].terminals == {"d": "out5", "g": "pref", "s": "vdd", "b": "vdd"}
    assert devices["mn5"].terminals == {"d": "out5", "g": "out5", "s": "gnd", "b": "gnd"}
    # The cascoded pref branch pins mnpref's drain via the ncasc level.
    assert devices["mncasc"].terminals["s"] == devices["mnpref"].terminals["d"]
    assert devices["mncasc"].terminals["g"] == devices["mncdio"].terminals["d"]
    assert {p.name for p in variant.ports}.isdisjoint({"pref", "prefsrc", "ncasc"})


def test_construct_bias_generation_mixed_flavors_share_one_generator():
    """The redesign's flagship case: a real-cmfb fully-differential consumer
    set mixes gate_vdd (rails 1, 5), gate_gnd (rail 4), and cascode (rails
    2, 3) demands -- one constructed generator serves all of them, with a
    single shared (cascoded) pref branch.  Under the retired single-flavor
    variants this set could only enumerate with resistor_bias."""
    variant = _constructed_for(
        "two_stage_opamp_fully_differential",
        {
            "load": "folded_cascode_load_nmos_input_differential_output",
            "tail_current": "resistor_tail_gnd",
            "cmfb": "resistive_sense_cmfb_nmos_mirror",
            "second_stage_p": "common_source_nmos",
            "second_stage_n": "common_source_nmos",
        },
    )
    assert [p.name for p in variant.ports] == [
        "ibias", "out1", "out2", "out3", "out4", "out5", "vdd", "gnd",
    ]
    devices = {d.ref: d for d in variant.devices}
    # master + cascoded pref branch (7) + gate legs of 2 (rails 1, 4, 5)
    # + cascode legs of 3 (rails 2, 3)
    assert len(devices) == 20
    assert {"mnfeed", "mpfeed", "mpcasc", "mncdio",
            "mnpref", "mncasc", "mppref"} <= set(devices)
    # gate_vdd legs (rails 1, 5): PMOS diode on the rail
    for i in (1, 5):
        assert devices[f"mp{i}"].terminals["g"] == f"out{i}"
    # gate_gnd leg (rail 4): NMOS diode on the rail, PMOS mirror from pref
    assert devices["mn4"].terminals["g"] == "out4"
    assert devices["mp4"].terminals["g"] == "pref"
    # cascode_vdd leg (rail 2, PMOS cascode consumers): PMOS diode riding a
    # floor resistor to vdd, mirror off ibias
    assert devices["mp2"].terminals == {"d": "out2", "g": "out2", "s": "mid2", "b": "vdd"}
    assert devices["r2"].terminals == {"t1": "mid2", "t2": "vdd"}
    assert devices["mn2"].terminals["g"] == "ibias"
    # cascode_gnd leg (rail 3, NMOS cascode consumers): NMOS diode riding a
    # floor resistor to gnd, mirror off pref
    assert devices["mn3"].terminals == {"d": "out3", "g": "out3", "s": "mid3", "b": "gnd"}
    assert devices["r3"].terminals == {"t1": "mid3", "t2": "gnd"}
    assert devices["mp3"].terminals["g"] == "pref"


@pytest.mark.parametrize(
    "tail_name,out_ports,leg_refs",
    [
        # NMOS tail diode: current sourced in from a bare PMOS mirror (pref;
        # the pref branch arrives cascoded, with its ncasc level branch).
        ("current_mirror_tail_nmos", ["out7"],
         {"mnref", "mnfeed", "mpfeed", "mpcasc", "mncdio", "mnpref", "mncasc",
          "mppref", "mp7"}),
        # Wide-swing cascode tails (issue #111) also consume rail 8 as a
        # cascode level leg (diode + floor resistor).
        ("cascode_current_mirror_tail_nmos", ["out7", "out8"],
         {"mnref", "mnfeed", "mpfeed", "mpcasc", "mncdio", "mnpref", "mncasc",
          "mppref", "mp7", "mp8", "mn8", "r8"}),
        # PMOS tail diode: current sunk out by a bare NMOS mirror (ibias).
        ("current_mirror_tail_pmos", ["out7"], {"mnref", "mn7"}),
        ("cascode_current_mirror_tail_pmos", ["out7", "out8"],
         {"mnref", "mn7", "mn8", "mp8", "r8"}),
    ],
)
def test_construct_bias_generation_rail_7_is_bare_current_leg(
    tail_name, out_ports, leg_refs
):
    """Rail 7 legs carry current into/out of the tail's own reference diode
    and bring no diode of their own -- a second diode would either split the
    reference current (same flavor) or fight the tail's diode for the rail
    voltage (cross flavor, the measured 22x contention of issue #99). Both
    failure modes are unconstructable now."""
    variant = _constructed_for(
        "one_stage_opamp",
        {"load": "resistor_load_gnd", "tail_current": tail_name},
    )
    assert [p.name for p in variant.ports if p.name.startswith("out")] == out_ports
    assert {d.ref for d in variant.devices} == leg_refs
    assert not any(
        d.terminals.get("d") == "out7" and d.terminals.get("g") == "out7"
        for d in variant.devices
    )



def test_a_cascoded_stage_gets_a_bias_rail_for_each_cascode_gate():
    """Issue #544: the two cascodes of a cascoded common-source stage are
    gated from rails 10 and 11, each built as a cascode level leg (a diode on
    a floor resistor) of the cascode's own type.  A plain stage leaves both
    rails out of the bias generator."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_single_ended")
    expected = {"cascode_common_source_nmos": {10: "cascode_gnd", 11: "cascode_vdd"},
                "cascode_common_source_pmos": {10: "cascode_vdd", 11: "cascode_gnd"}}
    seen = set()
    for circuit in enumerate_circuits(topo, modules):
        stage = circuit.variant_map["second_stage"].name
        kinds = required_rail_kinds(topo, circuit.variant_map)
        ports = {p.name for p in circuit.variant_map["bias_gen"].ports}
        if stage not in expected:
            assert not {10, 11} & set(kinds) and not {"out10", "out11"} & ports
            continue
        seen.add(stage)
        assert {rail: kinds[rail] for rail in (10, 11)} == expected[stage]
        devices = dict(circuit.devices)
        signal = next(d for ref, d in devices.items()
                      if ref.endswith("_second_stage") and d.terminals["g"] == "net_mid")
        gated = {rail: [d for ref, d in devices.items() if ref.endswith("_second_stage")
                        and d.terminals["g"] == f"net_bias{rail}"] for rail in (10, 11)}
        assert [len(gated[10]), len(gated[11])] == [1, 1]
        # Rail 10 gates the signal device's cascode, rail 11 the load's.
        assert gated[10][0].terminals["s"] == signal.terminals["d"]
        assert gated[10][0].type == signal.type != gated[11][0].type
        assert gated[10][0].terminals["d"] == gated[11][0].terminals["d"] == "out"
    assert seen == set(expected)


def test_a_cascoded_stage_only_fills_an_inverting_slot():
    """It inverts once, like the plain common-source stage, so the parity
    filter lets it in wherever that stage goes: the second stage under
    reversed nested Miller, the third under nested Miller."""
    modules = load_modules()
    cascoded = {"cascode_common_source_nmos", "cascode_common_source_pmos"}
    slots = {"three_stage_opamp_nmc_single_ended": "third_stage",
             "three_stage_opamp_rnmc_single_ended": "second_stage"}
    for name, slot in slots.items():
        topo = next(t for t in load_topologies() if t.name == name)
        other = "second_stage" if slot == "third_stage" else "third_stage"
        circuits = list(enumerate_circuits(topo, modules))
        assert cascoded <= {c.variant_map[slot].name for c in circuits}, name
        assert not cascoded & {c.variant_map[other].name for c in circuits}, name


def test_enumerate_circuits_constructed_bias_matches_consumer_flavors():
    """Every synthesized 2-stage single-ended circuit gets one constructed
    generator, and its rail-5 leg tracks the second stage's demand: a PMOS
    diode (vdd-referenced mirror master) for gate-at-vdd stages, an NMOS
    diode for gate-at-gnd stages. The structurally unbiasable flavor
    mismatches issue #99 had to prune can no longer be expressed."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_single_ended")

    rail5_diode = {"common_source_nmos": "pmos", "common_source_pmos": "nmos",
                   "cascode_common_source_nmos": "pmos",
                   "cascode_common_source_pmos": "nmos",
                   "common_drain_pmos": "pmos", "common_drain_nmos": "nmos",
                   "differential_ota_second_stage": "pmos"}
    for circuit in enumerate_circuits(topo, modules):
        bias = circuit.variant_map["bias_gen"]
        assert bias.name == "constructed_bias"
        expected = rail5_diode[circuit.variant_map["second_stage"].name]
        diode = next(
            d for d in bias.devices
            if d.terminals.get("d") == "out5" and d.terminals.get("g") == "out5"
        )
        assert diode.type == expected, circuit.name


def test_enumerate_circuits_constructs_bare_reference_for_simple_load_one_stage():
    """one_stage_opamp has no second_stage slot and resistor_tail_vdd needs no
    bias rail, so a simple load consumes no rails: the constructed generator
    is just the master reference (mnref: ibias -> gnd), keeping the ibias
    pin's DC path."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "one_stage_opamp")
    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == "differential_pair_pmos"],
        "load": [v for v in modules["load"] if v.name == "resistor_load_gnd"],
        "tail_current": [v for v in modules["tail_current"] if v.name == "resistor_tail_vdd"],
    }

    circuit = next(enumerate_circuits(topo, simple_modules))
    bias_variant = circuit.variant_map["bias_gen"]

    assert [p.name for p in bias_variant.ports] == ["ibias", "vdd", "gnd"]
    assert len(bias_variant.devices) == 1

    bias_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_bias_gen")}
    (dev,) = bias_devices.values()
    assert dev.ref == "mnref_bias_gen"
    assert dev.terminals["d"] == "ibias"
    assert dev.terminals["g"] == "ibias"
    assert dev.terminals["s"] == "gnd!"
    assert dev.terminals["b"] == "gnd!"


def test_enumerate_circuits_constructs_rail_5_leg_for_two_stage_simple_load():
    """two_stage_opamp_single_ended's second_stage taps its own dedicated rail
    5, and resistor_tail_vdd needs no bias rail, so even a simple load gets
    exactly one leg: the master reference (mnref) plus the rail-5 gate_vdd
    leg (mn5, mp5) for common_source_nmos's PMOS current-source gate."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_single_ended")
    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == "differential_pair_pmos"],
        "load": [v for v in modules["load"] if v.name == "resistor_load_gnd"],
        "tail_current": [v for v in modules["tail_current"] if v.name == "resistor_tail_vdd"],
        "compensation": [v for v in modules["compensation"] if v.name == "miller_cap"],
        "amplification_stage": [v for v in modules["amplification_stage"] if v.name == "common_source_nmos"],
    }

    circuit = next(enumerate_circuits(topo, simple_modules))
    bias_variant = circuit.variant_map["bias_gen"]

    assert [p.name for p in bias_variant.ports] == ["ibias", "out5", "vdd", "gnd"]
    assert len(bias_variant.devices) == 3

    bias_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_bias_gen")}
    assert set(bias_devices) == {"mnref_bias_gen", "mn5_bias_gen", "mp5_bias_gen"}
    assert bias_devices["mn5_bias_gen"].terminals["d"] == "net_bias5"
    assert bias_devices["mn5_bias_gen"].terminals["g"] == "ibias"
    assert bias_devices["mp5_bias_gen"].terminals["d"] == "net_bias5"
    assert bias_devices["mp5_bias_gen"].terminals["g"] == "net_bias5"
    assert bias_devices["mp5_bias_gen"].terminals["s"] == "vdd!"


def test_enumerate_circuits_fd_mixed_flavor_bias_in_one_generator():
    """A real-cmfb fully-differential combination mixes rail kinds --
    gate_vdd (rail 1), tunable (rails 2, 3), gate_gnd (rails 4 and 5, the
    cmfb tail and the PMOS second stage's NMOS sink gate), and
    current_source (rail 7, the NMOS mirror tail's diode) -- and
    the constructed generator serves all of them at once, with a single
    shared pref branch and no rail-7 diode of its own. Under the retired
    single-flavor variants this consumer set could only enumerate with
    resistor_bias (and #100's mis-sized rails)."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_fully_differential")
    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == "differential_pair_nmos"],
        "load": [v for v in modules["load"] if v.name == "folded_cascode_load_nmos_input_differential_output"],
        "tail_current": [v for v in modules["tail_current"] if v.name == "current_mirror_tail_nmos"],
        "cmfb": [v for v in modules["cmfb"] if v.name == "resistive_sense_cmfb_nmos_mirror"],
        "compensation": [v for v in modules["compensation"] if v.name == "miller_cap"],
        "amplification_stage": [v for v in modules["amplification_stage"] if v.name == "common_source_pmos"],
    }

    circuit = next(enumerate_circuits(topo, simple_modules))
    bias_variant = circuit.variant_map["bias_gen"]

    assert [p.name for p in bias_variant.ports] == [
        "ibias", "out1", "out2", "out3", "out4", "out5", "out7", "vdd", "gnd",
    ]
    # master + cascoded pref branch (7) + 3 two-device gate legs
    # + 2 three-device cascode legs + 1 bare current leg
    assert len(bias_variant.devices) == 21

    bias_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_bias_gen")}
    # rail 7: bare PMOS current source from pref into the tail's own diode
    assert bias_devices["mp7_bias_gen"].terminals["d"] == "net_bias7"
    assert bias_devices["mp7_bias_gen"].terminals["g"] == "bias_gen_pref"
    assert "r7_bias_gen" not in bias_devices
    # rail 4 (cmfb tail): gnd-referenced diode leg
    assert bias_devices["mn4_bias_gen"].terminals["g"] == "net_bias4"
    # rails 2/3 (cascode gates): level diodes riding floor resistors to the
    # back supply (rail 2 serves PMOS cascodes -> vdd, rail 3 NMOS -> gnd)
    assert bias_devices["r2_bias_gen"].terminals["t2"] == "vdd!"
    assert bias_devices["mp2_bias_gen"].terminals["g"] == "net_bias2"
    assert bias_devices["r3_bias_gen"].terminals["t2"] == "gnd!"
    assert bias_devices["mn3_bias_gen"].terminals["g"] == "net_bias3"

    tail_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_tail_current")}
    assert tail_devices["m1_tail_current"].terminals["d"] == "net_bias7"
    assert tail_devices["m1_tail_current"].terminals["g"] == "net_bias7"


# Rail kinds whose leg carries a sizer-set floor/level resistor; every other
# consumed kind (gate_vdd/gate_gnd = mirror diodes, current_source/current_sink
# = bare mirrors) must have no resistor -- see the #100 guard below.
_RESISTIVE_RAIL_KINDS = frozenset({"cascode_gnd", "cascode_vdd", "tunable"})


@pytest.mark.parametrize("topo_name", [
    "one_stage_opamp",
    "two_stage_opamp_single_ended",
    "two_stage_opamp_fully_differential",
])
def test_bias_resistor_only_on_resistive_rail_kinds(topo_name):
    """Regression guard for #100: no bias leg puts a resistor on a rail whose
    kind sets its level structurally.

    The single-global-``v_gate`` bug lived entirely on two rail kinds --
    supply-referenced gates (``gate_vdd``/``gate_gnd``) and current-interface
    mirror tails (``current_source``/``current_sink``). The demand-driven bias
    construction (#103) builds those as mirror diodes / bare mirrors with **no
    resistor at all**, so the sizer has nothing to mis-size there; only the
    ``cascode_*``/``tunable`` legs keep a per-rail resistor (sized by
    ``resistors.size_resistors`` / ``bias_levels.tune_bias_levels``). This
    asserts that invariant structurally across every enumerated combination of
    a few representative topologies, so a future leg-library change cannot
    silently reintroduce a resistor onto a current-interface tail rail.
    """
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == topo_name)
    checked_resistive = checked_non_resistive = 0
    for circuit in enumerate_circuits(topo, modules):
        kinds = required_rail_kinds(topo, circuit.variant_map)
        bias_res = {ref for ref, dev in circuit.devices
                    if ref.endswith("_bias_gen") and dev.type == "resistor"}
        for idx, kind in kinds.items():
            has_r = f"r{idx}_bias_gen" in bias_res
            if kind in _RESISTIVE_RAIL_KINDS:
                checked_resistive += has_r
            else:
                assert not has_r, (
                    f"{topo_name}: rail {idx} is {kind!r} but got a resistor "
                    f"r{idx}_bias_gen -- #100 regression")
                checked_non_resistive += 1
    # Both arms must actually fire, or the guard proves nothing.
    assert checked_non_resistive > 0
    assert checked_resistive > 0


@pytest.mark.parametrize(
    "tail_variant_name,expected_out_ports,expected_bias_refs",
    [
        # NMOS tail diode -> bare PMOS current-source leg (needs the pref
        # branch, which arrives cascoded with its ncasc level branch)
        ("current_mirror_tail_nmos", ["out7"],
         {"mnref_bias_gen", "mnfeed_bias_gen", "mpfeed_bias_gen",
          "mpcasc_bias_gen", "mncdio_bias_gen", "mnpref_bias_gen",
          "mncasc_bias_gen", "mppref_bias_gen", "mp7_bias_gen"}),
        # Wide-swing cascode tails (issue #111) also consume rail 8 as a
        # cascode level leg (diode + floor resistor).
        ("cascode_current_mirror_tail_nmos", ["out7", "out8"],
         {"mnref_bias_gen", "mnfeed_bias_gen", "mpfeed_bias_gen",
          "mpcasc_bias_gen", "mncdio_bias_gen", "mnpref_bias_gen",
          "mncasc_bias_gen", "mppref_bias_gen", "mp7_bias_gen",
          "mp8_bias_gen", "mn8_bias_gen", "r8_bias_gen"}),
        # PMOS tail diode -> bare NMOS current-sink leg (master only)
        ("current_mirror_tail_pmos", ["out7"],
         {"mnref_bias_gen", "mn7_bias_gen"}),
        ("cascode_current_mirror_tail_pmos", ["out7", "out8"],
         {"mnref_bias_gen", "mn7_bias_gen",
          "mn8_bias_gen", "mp8_bias_gen", "r8_bias_gen"}),
    ],
)
def test_enumerate_circuits_rail_7_current_leg_feeds_tail_diode(
    tail_variant_name, expected_out_ports, expected_bias_refs
):
    """Every mirror tail gets a bare current leg on its dedicated rail 7 --
    no bias-side diode to duplicate the tail's reference (the parallel-diode
    current split) or to fight it (issue #99's cross-flavor 22x contention;
    those combinations used to be rejected outright, now the failure mode is
    unconstructable)."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "one_stage_opamp")
    polarity_nmos = tail_variant_name.endswith("_nmos")
    input_pair = "differential_pair_nmos" if polarity_nmos else "differential_pair_pmos"
    load = "active_load_pmos" if polarity_nmos else "active_load_nmos"
    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == input_pair],
        "load": [v for v in modules["load"] if v.name == load],
        "tail_current": [v for v in modules["tail_current"] if v.name == tail_variant_name],
    }

    circuit = next(enumerate_circuits(topo, simple_modules))
    bias_variant = circuit.variant_map["bias_gen"]
    assert [p.name for p in bias_variant.ports
            if p.name.startswith("out")] == expected_out_ports
    assert not any(
        d.terminals.get("d") == "out7" and d.terminals.get("g") == "out7"
        for d in bias_variant.devices
    )

    bias_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_bias_gen")}
    assert set(bias_devices) == expected_bias_refs

    # the tail's own reference diode is the only diode on the rail
    tail_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_tail_current")}
    assert any(
        dev.terminals.get("d") == "net_bias7" and dev.terminals.get("g") == "net_bias7"
        for dev in tail_devices.values()
    )


def test_enumerate_circuits_second_stage_and_tail_current_get_distinct_rails():
    """two_stage_opamp_single_ended + simple load + second_stage (rail 5) +
    current_mirror_tail_nmos (rail 7): the two roles get distinct,
    independent bias rails -- and *each* gets its structurally right leg
    (gnd-referenced diode for common_source_pmos, bare current source for
    the tail), where the retired single-flavor generators could only cover
    this mixed set with resistor_bias."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_single_ended")
    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == "differential_pair_nmos"],
        "load": [v for v in modules["load"] if v.name == "resistor_load_vdd"],
        "tail_current": [v for v in modules["tail_current"] if v.name == "current_mirror_tail_nmos"],
        "compensation": [v for v in modules["compensation"] if v.name == "miller_cap"],
        "amplification_stage": [v for v in modules["amplification_stage"] if v.name == "common_source_pmos"],
    }

    circuits = list(enumerate_circuits(topo, simple_modules))
    assert len(circuits) == 1
    circuit = circuits[0]
    bias_variant = circuit.variant_map["bias_gen"]

    assert [p.name for p in bias_variant.ports if p.name.startswith("out")] == ["out5", "out7"]
    # master + cascoded pref branch (7) + gate_gnd leg (2)
    # + bare current-source leg (1)
    assert len(bias_variant.devices) == 11

    tail_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_tail_current")}
    assert tail_devices["m1_tail_current"].terminals["d"] == "net_bias7"

    second_stage_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_second_stage")}
    second_stage_terms = {t for dev in second_stage_devices.values() for t in dev.terminals.values()}
    assert "net_bias5" in second_stage_terms


def test_enumerate_circuits_resistor_tail_vdd_needs_no_bias_rail():
    """resistor_tail_vdd needs no bias rail: bias construction is driven
    purely by the load's demands, no extra rail consumed."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "one_stage_opamp")
    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == "differential_pair_pmos"],
        "load": [v for v in modules["load"] if v.name == "resistor_load_gnd"],
        "tail_current": [v for v in modules["tail_current"] if v.name == "resistor_tail_vdd"],
    }

    circuit = next(enumerate_circuits(topo, simple_modules))
    bias_variant = circuit.variant_map["bias_gen"]

    assert [p.name for p in bias_variant.ports if p.name.startswith("out")] == []
    assert len(bias_variant.devices) == 1

    tail_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_tail_current")}
    all_terms = {t for dev in tail_devices.values() for t in dev.terminals.values()}
    assert not any(t.startswith("net_bias") for t in all_terms)


def test_enumerate_circuits_resistor_tail_gnd_needs_no_bias_rail():
    """resistor_tail_gnd needs no bias rail (mirror of the vdd case above)."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "one_stage_opamp")
    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == "differential_pair_nmos"],
        "load": [v for v in modules["load"] if v.name == "resistor_load_vdd"],
        "tail_current": [v for v in modules["tail_current"] if v.name == "resistor_tail_gnd"],
    }

    circuit = next(enumerate_circuits(topo, simple_modules))
    bias_variant = circuit.variant_map["bias_gen"]

    assert [p.name for p in bias_variant.ports if p.name.startswith("out")] == []
    assert len(bias_variant.devices) == 1

    tail_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_tail_current")}
    all_terms = {t for dev in tail_devices.values() for t in dev.terminals.values()}
    assert not any(t.startswith("net_bias") for t in all_terms)


def test_enumerate_circuits_third_stage_uses_rail_6():
    """In three_stage_opamp_rnmc_buffered_single_ended, a simple load and resistor
    tail need no bias rails, but second_stage, third_stage, and the follower
    output_stage each tap their own dedicated rail (5, 6, and 9 respectively).
    RNMC's comp1 wraps second+third (issue #236), so the parity filter pairs
    the inverting CS second stage with a non-inverting third; the PMOS-input
    one keeps rail 6 on a PMOS current source, like the other two rails.
    The follower moved to the output_stage category (issue #125)."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "three_stage_opamp_rnmc_buffered_single_ended")
    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == "differential_pair_pmos"],
        "load": [v for v in modules["load"] if v.name == "resistor_load_gnd"],
        "tail_current": [v for v in modules["tail_current"] if v.name == "resistor_tail_vdd"],
        "amplification_stage": [v for v in modules["amplification_stage"]
                                if v.name in ("common_source_nmos", "noninverting_stage_pmos")],
        "output_stage": [v for v in modules["output_stage"] if v.name == "common_drain_pmos"],
        "compensation": [v for v in modules["compensation"] if v.name == "miller_cap"],
    }

    circuit = next(enumerate_circuits(topo, simple_modules))
    assert circuit.variant_map["second_stage"].name == "common_source_nmos"
    assert circuit.variant_map["third_stage"].name == "noninverting_stage_pmos"
    assert circuit.variant_map["output_stage"].name == "common_drain_pmos"
    bias_variant = circuit.variant_map["bias_gen"]

    # rails 5, 6 (the two amp stages) and 9 (the follower) -- all gate_vdd
    # PMOS-on-vdd legs off the master, no pref branch.
    assert [p.name for p in bias_variant.ports if p.name.startswith("out")] == ["out5", "out6", "out9"]
    assert len(bias_variant.devices) == 7  # master + 3 gate_vdd legs

    second_stage_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_second_stage")}
    third_stage_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_third_stage")}
    output_stage_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_output_stage")}
    second_stage_terms = {t for dev in second_stage_devices.values() for t in dev.terminals.values()}
    third_stage_terms = {t for dev in third_stage_devices.values() for t in dev.terminals.values()}
    output_stage_terms = {t for dev in output_stage_devices.values() for t in dev.terminals.values()}
    assert "net_bias5" in second_stage_terms
    assert "net_bias6" in third_stage_terms
    assert "net_bias9" in output_stage_terms


def test_enumerate_circuits_second_stage_p_and_n_share_rail_5():
    """two_stage_opamp_fully_differential's second_stage_p and second_stage_n
    both statically wire bias to the same rail (net_bias5) -- shared via the
    topology's wiring, with no per-combination grouping logic needed.
    resistor_load_gnd has output_cardinality None (no bias_cmfb consumer), so
    is_cmfb_compatible/prune_cmfb collapse the cmfb slot to an empty
    placeholder and rail 4 (cmfb.bias) is not consumed -- only rail 5 gets a
    leg. (cmfb_absent combinations need include_infeasible, issue #208.)"""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_fully_differential")
    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == "differential_pair_pmos"],
        "load": [v for v in modules["load"] if v.name == "resistor_load_gnd"],
        "tail_current": [v for v in modules["tail_current"] if v.name == "resistor_tail_vdd"],
        "cmfb": [v for v in modules["cmfb"] if v.name == "resistive_sense_cmfb_pmos_mirror"],
        "amplification_stage": [v for v in modules["amplification_stage"] if v.name == "common_source_nmos"],
        "compensation": [v for v in modules["compensation"] if v.name == "miller_cap"],
    }

    circuit = next(enumerate_circuits(topo, simple_modules,
                                      config={"include_infeasible": True}))
    bias_variant = circuit.variant_map["bias_gen"]

    assert [p.name for p in bias_variant.ports if p.name.startswith("out")] == ["out5"]
    assert len(bias_variant.devices) == 3  # master + 1 gate_vdd leg (rail 5)

    cmfb_variant = circuit.variant_map["cmfb"]
    assert cmfb_variant.devices == []

    p_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_second_stage_p")}
    n_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_second_stage_n")}
    p_terms = {t for dev in p_devices.values() for t in dev.terminals.values()}
    n_terms = {t for dev in n_devices.values() for t in dev.terminals.values()}
    assert "net_bias5" in p_terms
    assert "net_bias5" in n_terms


def test_enumerate_circuits_all_seven_bias_rails_independent():
    """A differential-output folded-cascode load (rails 1-3, plus
    bias_cmfb -> net_cmfb_out via the cmfb slot), second_stage and
    third_stage (rails 5 and 6), a current-mirror tail (rail 7), the cmfb
    slot itself (rail 4, via cmfb.bias), and the follower output_stage (rail
    9) together consume rails 1-7 and 9 -- the constructed generator carries
    one leg per rail, and each role's devices reference a distinct
    net_bias{N}. A differential-output folded-cascode load is only
    output_cardinality-compatible with fully_differential topologies, so this
    uses the fully-differential buffered RNMC topology. The stage-interface
    filter puts the NMOS pair's second_stage_p/n on common_source_pmos (rail
    5), RNMC's parity rule makes third_stage_p/n non-inverting (issue #236;
    rail 6), and the follower moved to the output_stage category (issue #125):
    common_drain_nmos on rail 9."""
    modules = load_modules()
    topo = next(t for t in load_topologies() if t.name == "three_stage_opamp_rnmc_buffered_fully_differential")
    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == "differential_pair_nmos"],
        "load": [v for v in modules["load"] if v.name == "folded_cascode_load_nmos_input_differential_output"],
        "tail_current": [v for v in modules["tail_current"] if v.name == "current_mirror_tail_nmos"],
        "cmfb": [v for v in modules["cmfb"] if v.name == "resistive_sense_cmfb_nmos_mirror"],
        "amplification_stage": [v for v in modules["amplification_stage"]
                                if v.name in ("common_source_pmos", "noninverting_stage_nmos")],
        "output_stage": [v for v in modules["output_stage"] if v.name == "common_drain_nmos"],
        "compensation": [v for v in modules["compensation"] if v.name == "miller_cap"],
    }

    circuit = next(enumerate_circuits(topo, simple_modules))
    assert circuit.variant_map["second_stage_p"].name == "common_source_pmos"
    assert circuit.variant_map["third_stage_p"].name == "noninverting_stage_nmos"
    assert circuit.variant_map["output_stage_p"].name == "common_drain_nmos"
    bias_variant = circuit.variant_map["bias_gen"]

    assert [p.name for p in bias_variant.ports if p.name.startswith("out")] == [
        "out1", "out2", "out3", "out4", "out5", "out6", "out7", "out9",
    ]

    load_terms = {t for ref, dev in circuit.devices if ref.endswith("_load") for t in dev.terminals.values()}
    second_stage_terms = {t for ref, dev in circuit.devices if "_second_stage" in ref for t in dev.terminals.values()}
    third_stage_terms = {t for ref, dev in circuit.devices if "_third_stage" in ref for t in dev.terminals.values()}
    output_stage_terms = {t for ref, dev in circuit.devices if "_output_stage" in ref for t in dev.terminals.values()}
    tail_terms = {t for ref, dev in circuit.devices if ref.endswith("_tail_current") for t in dev.terminals.values()}
    cmfb_terms = {t for ref, dev in circuit.devices if ref.endswith("_cmfb") for t in dev.terminals.values()}

    assert {"net_bias1", "net_bias2", "net_bias3"} <= load_terms
    assert "net_cmfb_out" in load_terms
    assert "net_bias5" in second_stage_terms
    assert "net_bias6" in third_stage_terms
    assert "net_bias9" in output_stage_terms
    assert "net_bias7" in tail_terms
    assert "net_bias4" in cmfb_terms
    # CMFB senses the external outputs, not the first-stage nodes (issue #165).
    assert {"outp", "outn"} <= cmfb_terms
    assert "net_cmfb_out" in cmfb_terms



def test_synthesize_differential_output_folded_cascode_has_nondegenerate_cascode_devices():
    """folded_cascode_load_nmos_input_differential_output's out1/out2 are
    wired to dedicated net_loadout1/net_loadout2 nets, distinct from in1/in2
    (net_diff1/net_diff2) -- so the cascode devices whose drain is out1/out2
    have a different source net (no longer Vds=0). cmfb's sense inputs land
    on the external outputs outp/outn (issue #165), not on the load's
    cascode outputs or the folding nodes."""
    modules = load_modules()
    topologies = load_topologies()
    topo = next(t for t in topologies if t.name == "two_stage_opamp_fully_differential")

    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == "differential_pair_nmos"],
        "load": [v for v in modules["load"] if v.name == "folded_cascode_load_nmos_input_differential_output"],
        "tail_current": [v for v in modules["tail_current"] if v.name == "current_mirror_tail_nmos"],
        "cmfb": [v for v in modules["cmfb"] if v.name == "resistive_sense_cmfb_nmos_mirror"],
        "compensation": [v for v in modules["compensation"] if v.name == "miller_cap"],
        "amplification_stage": [v for v in modules["amplification_stage"] if v.name == "common_source_pmos"],
    }

    circuit = next(enumerate_circuits(topo, simple_modules))
    load_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_load")}
    cmfb_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_cmfb")}

    cascode_outputs = {"net_loadout1", "net_loadout2"}
    cascode_devices = [dev for dev in load_devices.values() if dev.terminals.get("d") in cascode_outputs]
    assert len(cascode_devices) == 4  # mp3/mp4 (cascode) + mn1/mn2 (folded branch)
    for dev in cascode_devices:
        assert dev.terminals["d"] != dev.terminals["s"]

    cmfb_sensed = {dev.terminals["t1"] for dev in cmfb_devices.values() if "t1" in dev.terminals}
    # CMFB senses the external outputs, not the cascode nodes (issue #165).
    assert cmfb_sensed == {"outp", "outn"}


def test_synthesize_single_output_cascode_load_has_nondegenerate_output_device():
    """telescopic_cascode_load_pmos's out is wired to the stage's output net
    (out), distinct from in1/in2 (net_diff1/net_fold2) -- so the cascode
    device whose drain is out has a different source net (no longer
    Vds=0)."""
    modules = load_modules()
    topologies = load_topologies()
    topo = next(t for t in topologies if t.name == "one_stage_opamp")

    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == "differential_pair_pmos"],
        "load": [v for v in modules["load"] if v.name == "telescopic_cascode_load_pmos"],
        "tail_current": [v for v in modules["tail_current"] if v.name == "resistor_tail_vdd"],
    }

    circuit = next(enumerate_circuits(topo, simple_modules))
    load_devices = {ref: dev for ref, dev in circuit.devices if ref.endswith("_load")}

    output_device = next(dev for dev in load_devices.values() if dev.terminals.get("d") == "out")
    assert output_device.terminals["s"] != "out"


def test_synthesize_alias_of_load_merges_in_and_out_nets():
    """resistor_load_vdd declares out1/out2 as alias_of in1/in2. The topology
    wires load.in1 and load.out1 to separate nets (net_diff1 and
    net_loadout1), but the net-merge pass collapses them back into one --
    so r1_load (load.in1), m1_input_pair (input_pair.out1), and
    mp1_second_stage_n (which senses the load's output) all land on the same
    net, restoring the single shared in/out node these devices assume.
    (A cmfb_absent FD combination, so it needs include_infeasible, issue
    #208.)"""
    modules = load_modules()
    topologies = load_topologies()
    topo = next(t for t in topologies if t.name == "two_stage_opamp_fully_differential")

    simple_modules = {
        "input_pair": [v for v in modules["input_pair"] if v.name == "differential_pair_nmos"],
        "load": [v for v in modules["load"] if v.name == "resistor_load_vdd"],
        "tail_current": [v for v in modules["tail_current"] if v.name == "resistor_tail_gnd"],
        "cmfb": [v for v in modules["cmfb"] if v.name == "resistive_sense_cmfb_pmos_mirror"],
        "compensation": [v for v in modules["compensation"] if v.name == "miller_cap"],
        "amplification_stage": [v for v in modules["amplification_stage"] if v.name == "common_source_pmos"],
    }

    circuit = next(enumerate_circuits(topo, simple_modules,
                                      config={"include_infeasible": True}))
    devices = dict(circuit.devices)

    load_in1_net = devices["r1_load"].terminals["t2"]
    input_pair_out1_net = devices["m1_input_pair"].terminals["d"]
    second_stage_n_sense_net = devices["mp1_second_stage_n"].terminals["g"]

    assert load_in1_net == input_pair_out1_net == second_stage_n_sense_net
