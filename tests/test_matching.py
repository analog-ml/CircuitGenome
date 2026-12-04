"""Matched devices and current mirrors, shared by both sizers
(circuitgenome/sizer/opamp/physics/plan/matching and recognition.mirror_groups)."""
import pytest

from circuitgenome.sizer.opamp.physics.plan.matching import matched_groups, mirror_ratios
from circuitgenome.sizer.opamp.physics.structure.recognition import mirror_groups
from circuitgenome.synthesizer.models import Device


def D(ref, t, **term):
    return Device(ref=ref, type=t, terminals=term)


REF = D("m1", "nmos", g="x", d="x", s="0")
OUT = D("m2", "nmos", g="x", d="y", s="0")


def test_a_mirror_is_a_gate_net_with_a_diode_on_it():
    """Devices of one type on one gate net copy the diode's current; a
    same-net device of the other type, and a group with no diode, are not
    part of it."""
    other_type = D("m3", "pmos", g="x", d="z", s="vdd!")
    lone_diode = D("m4", "nmos", g="w", d="w", s="0")
    biased = [D("m5", "nmos", g="net_bias1", d="a", s="0"),
              D("m6", "nmos", g="net_bias1", d="b", s="0")]
    assert mirror_groups([OUT, REF, other_type, lone_diode, *biased]) == [
        (REF, [OUT]), (lone_diode, [])]


def test_mirror_ratios_follow_the_planned_currents():
    """An output carries its current over the reference's; a device with no
    planned current sets no ratio."""
    idle = D("m3", "nmos", g="x", d="z", s="0")
    assert mirror_ratios([REF, OUT, idle], {"m1": 10e-6, "m2": 30e-6}) == [
        (REF, OUT, pytest.approx(3.0))]
    assert mirror_ratios([REF, OUT], {"m2": 30e-6}) == []


def test_a_matched_slot_splits_by_planned_current():
    """A folded-cascode load's folding devices (pair plus cascode current)
    and its cascodes are two matched sets, not one."""
    fold = [D("mf1", "pmos", g="b1", d="f1", s="vdd!"),
            D("mf2", "pmos", g="b1", d="f2", s="vdd!")]
    casc = [D("mc1", "pmos", g="b2", d="o1", s="f1"),
            D("mc2", "pmos", g="b2", d="o2", s="f2")]
    ids = {"mf1": 20e-6, "mf2": 20e-6, "mc1": 10e-6, "mc2": 10e-6}
    assert matched_groups({"load": fold + casc}, ids) == [fold, casc]
    assert matched_groups({"second_stage": fold}, ids) == []


def test_the_halves_of_a_stage_match_type_by_type():
    """Across a fully-differential stage, a type is matched only when both
    halves have it: the half that lacks one has no counterpart."""
    sig_p = D("mn_p", "nmos", g="o1", d="outp", s="0")
    load_p = D("mp_p", "pmos", g="net_bias5", d="outp", s="vdd!")
    sig_n = D("mn_n", "nmos", g="o2", d="outn", s="0")
    assert matched_groups({"second_stage_p": [sig_p, load_p],
                           "second_stage_n": [sig_n]}, {}) == [[sig_p, sig_n]]
