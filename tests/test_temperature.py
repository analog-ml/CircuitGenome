"""Temperature in a deck (issue #497):
:mod:`circuitgenome.sizer.spice.temperature`."""
import numpy as np
import pytest

from circuitgenome.sizer import load_tech
from circuitgenome.sizer.devices.bjt_table import BjtTable
from circuitgenome.sizer.spice.netlist import dut, inject_sizes, parse_subckt
from circuitgenome.sizer.spice.ngspice import PRECISE_OPTIONS, ngspice_available, run
from circuitgenome.sizer.spice.temperature import (
    at_temperature,
    read_sweep,
    temperature_grid,
    temperature_sweep,
)
from tests.test_bjt import MOS_ONLY, PAIR, _counts

TECH = load_tech("gf180mcu")


def ngspice(test):
    """Mark ``test`` ``spice`` and skip it when ngspice is not on PATH."""
    skip = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
    return pytest.mark.spice(skip(test))


def _pair_deck(control: str, temp_c: float | None = None) -> str:
    """A deck around one PNP and eight in parallel, 10 µA into each.

    :param control: the ``.control`` block's commands.
    :param temp_c: the temperature the deck runs at; ``None`` for the default.
    :returns: the deck text.
    """
    name, ports, body = parse_subckt(PAIR)
    return (dut(TECH, name, inject_sizes(body, _counts(q2_core=8)))
            .replace("__PORTS__", " ".join(ports))
            + f"I1 0 a dc 10u\nI2 0 b dc 10u\nXdut a b 0 {name}\n"
            + PRECISE_OPTIONS + at_temperature(temp_c)
            + f".control\n{control}\n.endc\n.end\n")


def test_the_default_temperature_writes_nothing_into_a_deck():
    """A deck that asks for no temperature is the deck it always was."""
    assert at_temperature(None) == ""
    assert at_temperature(85.0) == ".options temp=85\n"
    assert at_temperature(-40.0) == ".options temp=-40\n"


def test_the_grid_runs_from_the_first_temperature_in_whole_steps():
    assert list(temperature_grid(-40.0, 125.0, 55.0)) == [-40.0, 15.0, 70.0, 125.0]
    assert list(temperature_grid(-40.0, 125.0, 50.0)) == [-40.0, 10.0, 60.0, 110.0]
    assert len(temperature_grid(-40.0, 125.0, 5.0)) == 34


def test_the_sweep_stops_half_a_step_past_its_last_point():
    assert temperature_sweep(-40.0, 125.0, 5.0, ["v(a)", "v(b)"]) == \
        "dc temp -40 127.5 5\nwrdata __OUT__ v(a) v(b)"


def test_a_sweeps_table_is_read_per_vector():
    """``wrdata`` repeats the temperature before each vector's values."""
    table = np.array([[-40.0, 0.81, -40.0, 0.77], [125.0, 0.51, 125.0, 0.44]])
    temps, values = read_sweep(table, 2)
    assert list(temps) == [-40.0, 125.0]
    assert values.tolist() == [[0.81, 0.51], [0.77, 0.44]]


@ngspice
def test_a_sweep_reads_what_single_temperature_runs_read():
    """One PNP and eight in parallel over −40 to 125 °C: each point of the
    sweep equals a run at that temperature alone, to a microvolt, and both
    equal the PNP table."""
    temps, (single, eight) = read_sweep(
        run(_pair_deck(temperature_sweep(-40.0, 125.0, 55.0, ["v(a)", "v(b)"]))), 2)
    assert list(temps) == [-40.0, 15.0, 70.0, 125.0]
    table = BjtTable(TECH.bjt_table)
    for temp_c, v1, v8 in zip(temps, single, eight):
        alone = run(_pair_deck("op\nwrdata __OUT__ v(a) v(b)", temp_c))
        assert (v1, v8) == (pytest.approx(alone[0, 1], abs=1e-6),
                            pytest.approx(alone[0, 3], abs=1e-6))
        assert v1 == pytest.approx(table.veb(10e-6, temp_c), abs=1e-4)
    assert single[0] - eight[0] == pytest.approx(41.94e-3, abs=0.01e-3)
    assert single[-1] - eight[-1] == pytest.approx(71.60e-3, abs=0.01e-3)


@ngspice
def test_a_deck_without_a_temperature_runs_at_27_degrees():
    default = run(_pair_deck("op\nwrdata __OUT__ v(a)"))[0, 1]
    assert default == pytest.approx(run(_pair_deck("op\nwrdata __OUT__ v(a)", 27.0))[0, 1],
                                    abs=1e-9)
    assert default != pytest.approx(run(_pair_deck("op\nwrdata __OUT__ v(a)", 28.0))[0, 1],
                                    abs=1e-4)


def test_no_existing_deck_gains_a_temperature():
    """The deck builder itself writes no temperature: only a bench that asks
    for one adds the line."""
    name, ports, body = parse_subckt(MOS_ONLY)
    assert "temp" not in dut(TECH, name, body)
