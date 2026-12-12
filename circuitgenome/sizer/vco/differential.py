"""How fast a sized differential ring oscillates, what it draws and how much
its edges jitter (``ring_vco_diff_*``, issue #432).

Each stage is a differential pair on a tail current ``I``, with a *symmetric
load* on each output: a diode-connected PMOS in parallel with one gated by a
bias level.  The two together behave much like a resistor.  When the pair
has steered the whole tail current to one side, that side's load drops the
swing ``V_sw``, so the load looks like ``R = V_sw / I``, and the other
output rests at ``vdd``.

A stage switches the way a resistor charges a capacitor.  Its output crosses
half the swing ``ln 2·R·C`` after its input does, and one period sends every
stage through both directions:

    ``T = 2·Σ_k ln 2 · C_k · V_sw / I``,  ``f = 1/T``.

Both ``I`` and ``V_sw`` follow the control voltage.  ``vctrl`` gates every
tail device, so it sets ``I``.  The replica bias, half a stage with its load
diode-connected, carries the same ``I`` and so sits at exactly the level a
stage's output falls to: it hands that level to every stage's load as its
gate bias.  The swing is the gate-source voltage at which the two PMOS of
one load pass ``I`` between them.

The supply enters only through the devices' output conductances: the tail
current is set against ground and the swing is counted down from ``vdd``,
whatever ``vdd`` is.  That is what the differential ring is for.

The power is ``vdd`` times everything the ring draws all the time, plus the
load's switching:

    ``P = vdd·(N·I + I_static) + f·vdd²·cl``.

**Jitter.**  A node's noise is a resistor-loaded capacitor's: ``kT/C`` from
the load, and the stage's noise currents through ``R``, filtered by the same
``RC``.  The differential signal crosses zero at the slope ``I/C``, and the
two sides' noise adds, so one switching's timing variance is twice the
single-ended ring's edge
(:func:`~circuitgenome.sizer.vco.ring.edge_jitter_variance`) with the swing
in place of the supply.  Two devices set the noise current: the tail, and
the input pair.  While a stage switches, its two input devices share the
tail current and amplify; they are wide, for the capacitance, so their
transconductance per ampere is high and theirs is the larger part.

The output buffer adds jitter of its own, once per edge it passes on: its
internal node moves through half the supply on its input device's current,
with the noise of that device, the other input device and the mirror.  It
does not build up from period to period as the ring's does.

:doc:`/theory/vco_sizing` explains the models and what they leave out.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .ring import edge_jitter_variance


@dataclass(frozen=True)
class DifferentialRingState:
    """What the models read of a sized differential ring at one control
    voltage.

    :param node_caps: the capacitance on one output of each stage in F, the
        output buffer's input included on the stage it taps.
    :param i_tail: a stage's tail current in A.
    :param swing_v: how far below ``vdd`` an output falls, in V.
    :param i_static: what the replica bias and the output buffer draw from
        ``vdd`` on average, in A.
    :param noise_g_stage: the noise conductance, in A/V, of the devices that
        set a switching stage's current: the tail's ``γ·gm + gds`` and the
        two input devices' ``γ·gm`` at half the tail current.
    :param buffer_cap: the capacitance on the output buffer's internal node
        in F.
    :param i_buffer: the current that moves it, in A.
    :param noise_g_buffer: the noise conductance of the buffer's devices
        that carry that current, in A/V.
    """
    node_caps: tuple[float, ...]
    i_tail: float
    swing_v: float
    i_static: float
    noise_g_stage: float
    buffer_cap: float
    i_buffer: float
    noise_g_buffer: float


def frequency(state: DifferentialRingState) -> float:
    """The oscillation frequency, ``1 / (2·Σ_k ln 2·C_k·V_sw/I)``.

    :param state: the sized ring at one control voltage.
    :returns: the frequency in Hz.
    """
    return state.i_tail / (2.0 * math.log(2.0) * sum(state.node_caps) * state.swing_v)


def power(state: DifferentialRingState, vdd: float, cl: float) -> float:
    """The power drawn from ``vdd``: every stage's tail current, the replica
    bias and the output buffer, and the load charged once per period.

    :param state: the sized ring at one control voltage.
    :param vdd: the supply in V.
    :param cl: the load on the output in F.
    :returns: the power in W.
    """
    return (vdd * (len(state.node_caps) * state.i_tail + state.i_static)
            + frequency(state) * vdd ** 2 * cl)


def period_jitter(state: DifferentialRingState, vdd: float) -> float:
    """The period jitter from thermal noise, as one standard deviation.

    Every stage switches twice a period, and each switching's variance is
    twice :func:`~circuitgenome.sizer.vco.ring.edge_jitter_variance` at the
    swing.  The output buffer adds one such variance, at the supply, for
    each of the two edges that bound a period.

    :param state: the sized ring at one control voltage.
    :param vdd: the supply in V.
    :returns: the jitter in s.
    """
    ring = sum(2.0 * 2.0 * edge_jitter_variance(cap, state.i_tail, state.noise_g_stage,
                                                state.swing_v)
               for cap in state.node_caps)
    buffer = 2.0 * edge_jitter_variance(state.buffer_cap, state.i_buffer,
                                        state.noise_g_buffer, vdd)
    return math.sqrt(ring + buffer)
