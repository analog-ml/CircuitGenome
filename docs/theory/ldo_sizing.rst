Sizing an LDO
=============

*How does the sizer turn an LDO spec into transistor sizes, and how does it
predict the regulator's metrics without a simulator?*

This page explains :mod:`circuitgenome.sizer.ldo`, planned in issues #389,
#395, #396, #397 and #398.
Its entry point, :func:`~circuitgenome.sizer.ldo.sizer.size_ldo`, sizes an
LDO circuit that ``synthesize(circuit_type="ldo")`` built
(:ref:`synthesizer-ldo`) to an :class:`~circuitgenome.sizer.ldo.models.LdoSpec`.

----

What an LDO is
--------------

A low-dropout regulator holds its output, ``vout``, at a fixed voltage while
the supply and the load current change.  It is a feedback loop of three
blocks:

- the **pass device**, a big PMOS between the supply ``vdd`` and ``vout``: a
  valve whose gate sets how much current flows to the output
  (:ref:`ldo-nmos-pass` says what an NMOS one changes);
- the **feedback divider**, two resistors that hand the error amplifier the
  fraction ``β = vref / vout`` of the output;
- the **error amplifier**, an op-amp that compares that fraction
  with the reference ``vref`` and drives the pass gate.  The steps below
  describe a one-stage one; :ref:`ldo-two-stage-error-amp` says what a second
  stage changes.

The steps also assume a large capacitor on the output, as the LDO benchmark
has (1 µF).  :ref:`ldo-capless` says what changes without one.

If ``vout`` sags, the divider's tap falls below ``vref``.  The error
amplifier then pulls the pass gate down, which opens the valve, and ``vout``
comes back up.  The output capacitor ``cl`` (with its series resistance
``esr``) holds ``vout`` steady between corrections.

"Dropout" is the smallest supply-to-output gap at which this still works.
Below it the pass device is fully open and can do no more.

----

Step 1: the pass device
-----------------------

At ``iload_max`` and the lowest supply, ``vdd = vout + dropout_max_v``, the
pass device has only ``dropout_max_v`` across it.  To keep regulating there
it must stay **saturated**: its ``Vdsat`` must fit under that budget.  A
saturated device still has gain, so the loop still works; a device pushed
into triode has almost none.

:func:`~circuitgenome.sizer.ldo.pass_device.size_pass_device` therefore picks
the strongest inversion (the lowest gm/Id, which gives the narrowest device)
whose ``Vdsat`` is at most :data:`~circuitgenome.sizer.ldo.pass_device.VDSAT_FRACTION`
of the budget, at the shortest channel.  It then takes the width that carries
the full current at that gm/Id: ``W = I / (I/W)``, the current per micron
read from the gm/Id table.  The current is the load plus the divider's bleed
current.

For the LDO benchmark (3.3 V in, 1.8 V out, 5 mA, 0.3 V dropout) on GF180:

- the budget is 0.8 × 300 mV = 240 mV;
- the lowest gm/Id whose ``Vdsat`` fits it at L = 0.28 µm is **7.5**, at
  4.77 µA per µm of width;
- 5.005 mA then needs **1,050 µm**, built as **11 fingers** of at most
  100 µm, with ``Vdsat`` = 236 mV and ``|Vgs|`` = 0.945 V.

That ``Vdsat`` is the gap below which the pass device leaves saturation and
the loop gain collapses.  The predicted **dropout** comes later, from the
whole loop (step 7): a strong error amplifier holds the output well past it.

----

Step 2: the divider
-------------------

:func:`~circuitgenome.sizer.ldo.pass_device.size_divider` solves
``vout = vref · (1 + R1/R2)`` at the spec's bleed current
(``i_bleed``, 5 µA by default): ``R1 = (vout − vref)/i_bleed`` and
``R2 = vref/i_bleed``.  For the benchmark that is **R1 = 120 kΩ** and
**R2 = 240 kΩ**.  The bleed current also loads the output when the external
load is light.

----

Step 3: the error amplifier
---------------------------

The error amplifier *is* an op-amp: the LDO template embeds an op-amp
template (``one_stage_opamp`` here, :ref:`synthesizer-embeds`), so
:func:`~circuitgenome.sizer.opamp.embedded.equivalent_opamp` can build that
op-amp from the LDO's own variants.  The op-amp sizer then sizes it, and its
devices carry the same names in both netlists, so the sizes carry over to the
LDO by name.

:func:`~circuitgenome.sizer.ldo.error_amp.error_amp_spec` turns the LDO spec
into the op-amp spec it is sized to:

.. list-table::
   :header-rows: 1
   :widths: 28 72

   * - Op-amp field
     - From the LDO
   * - ``vcm_v``
     - ``vref``: the inputs sit at the reference.
   * - ``vout_level_v``
     - The pass gate at ``iload_max``, ``vdd − |Vgs|``: 3.3 − 0.945 =
       **2.355 V** for the benchmark.  An op-amp in a unity-feedback bench
       would sit at its inputs' level instead.
   * - ``cl``
     - The pass device's gate capacitance, **1.29 pF**: ``Cgs + Cgd`` below.
   * - ``gain_min_db``
     - The gain the pass device and the divider do not give.  The loop gain
       is ``T = A_ea · β · A_pass``; at ``iload_max`` the pass device's gain
       ``A_pass = gm / (gds + i_bleed/vout)`` is 37.5 mS / 0.775 mS =
       **48.4** (33.7 dB) and ``β`` = 2/3 (−3.5 dB), so a 40 dB loop gain
       asks the error amplifier for 40 − 33.7 + 3.5 = **9.8 dB**.
   * - ``output_swing_max_v``
     - The top of the gate range below.

**Can the error amplifier reach the pass gate?**  The gate must move across
a range, :func:`~circuitgenome.sizer.ldo.error_amp.gate_range`:

- down to *fully on*, ``vdd − |Vgs|`` at ``iload_max`` and the lowest supply
  ``vout + dropout_max_v``: 2.1 − 0.945 = **1.16 V**;
- up to *nearly off*, ``vdd − |Vgs|`` at ``iload_min``: **2.72 V**.

Below threshold (the pass device at 15 µA) the gm/Id table answers poorly,
so the "off" level is read from the technology's I–V table instead, at the
pass device's own ``Vds``
(:func:`~circuitgenome.sizer.ldo.error_amp.gate_level`, #476).

The one-stage op-amp sizer does not check this.
:func:`~circuitgenome.sizer.ldo.error_amp.output_window` walks each stack of
transistors that hangs from the error amplifier's output down to a rail or to
the input pair, adding up their ``Vdsat``
(:func:`~circuitgenome.sizer.network.stacks.stack_bound`).  That gives how low
and how high the output can go with every device under it saturated.  On the
benchmark:

- an **NMOS** input pair into a PMOS mirror reaches **0.49–3.13 V**, which
  covers the range;
- a **PMOS** input pair tops out at **2.01 V**, about one ``|Vgs|`` above
  ``vref`` before its own transistor leaves saturation.  It can never turn the
  pass device down at light load, so ``vout`` would drift up.

:func:`~circuitgenome.sizer.ldo.error_amp.swing_misses` turns such a miss into
a warning, and ``size_ldo`` marks the sizing ``bias_feasible = False``.

----

Step 4: the loop at DC
----------------------

:mod:`~circuitgenome.sizer.ldo.loop` writes the whole LDO as nodal equations
(:class:`~circuitgenome.sizer.network.nodal.Network`): every transistor at
its own bias point, ``(gm, gds, gmb)`` from the gm/Id table at the ``Vds``
and ``Vsb`` the quiescent node levels give it, and every resistor at its
value.  The levels are pinned at the rails, ``vref``, ``fb = vref`` (the loop
holds it there), ``vout`` and the pass gate.  The load is an ideal current
sink, so it adds nothing to the small-signal network.  It is solved at
``iload_min`` and ``iload_max``, the pass device read at each current
(:func:`~circuitgenome.sizer.ldo.loop.loop_readings`):

.. list-table::
   :header-rows: 1
   :widths: 24 76

   * - Metric
     - How it is read
   * - DC loop gain
     - The loop is opened at the error amplifier's ``fb`` input: that
       transistor's gate reads a separate, driven net, while the divider still
       loads the output.  Driving it with 1 V, minus the voltage that comes
       back on ``fb`` is the loop gain.  The lower of the two loads is
       reported.
   * - Line regulation
     - The loop closed, ``vdd`` driven with 1 V: how far ``vout`` moves, at
       ``iload_max``.
   * - Load regulation
     - The loop closed, 1 A drawn out of ``vout``: how far it drops (the
       output resistance), at ``iload_max``.
   * - PSRR
     - ``−20·log10`` of the line regulation: at DC they are the same number.
   * - Quiescent current
     - The error amplifier's and bias generator's supply current (the op-amp
       sizer's power over ``vdd``) plus the divider's bleed.
   * - Output error
     - How far the closed loop holds ``vout`` from its target, the worse of
       the two loads: below.

**The output's DC level** (#482).  The readings above take the loop as
holding ``fb`` at ``vref``.  It holds ``fb`` where the error amplifier puts
the pass gate at its level for the load, and that is ``vref`` only when the
amplifier's output rests at that level with its inputs equal.  Where it
rests elsewhere, the inputs part by the difference over the first stage's
gain, and the divider multiplies that at the output: a second stage does not
help, since the difference sits at the first stage's output.
:func:`~circuitgenome.sizer.ldo.reach.output_error` finds the real level.  It
settles the error amplifier, and any buffer, on the I–V table with ``fb``
held, halves the feedback range until the pass gate sits at its level, and
reads ``vout = fb / β``.  The farther of the two loads from the target is
the output error, which ``vout_error_max_v`` bounds (1 % on the benchmarks).
The sizer predicts it once, after the bias loop, for an LDO that passes its
checks.  A cascode-loaded error amplifier often does not settle there and
gets no reading; on GF180 those measure within 2 mV.

The two-stage LDO with a PMOS mirror (the example of
:ref:`ldo-two-stage-error-amp`) is predicted 2.7 mV off and measures
3.1 mV.  With a resistor load in its first stage, a gain of about 3, it is
predicted 179.9 mV off and measures 164.4 mV, 9 % of the output.

Step 7 below compares these with what ngspice measures.

----

Step 5: the phase margin, and the bias current that sets it
-----------------------------------------------------------

**The capacitances.**  For the phase margin the same network gets every
transistor's capacitances and the output capacitor, ``cl`` in series with
its ``esr``.  ``Cdb`` is the device model's junction capacitance.  ``Cgs``
and ``Cgd`` are read from the gm/Id table, which measures them by driving a
small AC signal on each terminal of the PDK's device
(:meth:`~circuitgenome.sizer.devices.gmid_model.GmIdModel.gate_caps`).  They
include the *overlaps*: the strips where the gate lies over the source and
the drain, which make about half of a short device's gate capacitance.  The
table's ``fT`` comes from the channel's charge alone and leaves them out:
for the pass device it gives 0.97 pF, where the AC reading gives
``Cgs`` = 1.15 pF and ``Cgd`` = 0.14 pF.  ``Cgd`` is small, but the pass
device's own gain (48 at 5 mA) multiplies it at the gate (the Miller
effect), so it sets the pole there.

**The reading.**  The opened loop is swept over frequency and its 0 dB
crossings found
(:func:`~circuitgenome.sizer.network.frequency_response.gain_sweep`,
:func:`~circuitgenome.sizer.network.frequency_response.zero_db_crossings`),
as for an op-amp's open loop (:doc:`open_loop_model`).  The margin is
``180° + ∠T`` at the crossing, the worst over every crossing; a pole in the
right half plane gives 0.  The worse of the two loads is reported.

**Why the load matters.**  The output capacitor makes the loop's slowest pole,
at ``vout``; the loop then crosses 0 dB near ``ω_u ≈ A_ea·β·gm_pass / cl``.
The second pole sits at the pass gate, ``p_g ≈ g_out,ea / C_gate``: the
error amplifier's output conductance against the gate's capacitance,
Miller-multiplied.  ``gm_pass`` grows with the load current, so heavy load
pulls the crossover up towards ``p_g``, and that is where the margin is
lowest.  On the benchmark at the spec's 20 µA bias:

.. list-table::
   :header-rows: 1
   :widths: 40 30 30

   * - Error amplifier (NMOS pair)
     - Phase margin at 5 mA
     - Why
   * - resistor load
     - **90.5°**
     - low output resistance: ``p_g`` far above ``ω_u``
   * - PMOS mirror load
     - **35.8°**
     - ``p_g`` near ``ω_u``
   * - folded cascode
     - **6.6°**
     - high output resistance: ``p_g`` far below ``ω_u``

**The bias current.**  Raising the error amplifier's gain-bandwidth at a
fixed current would raise its gain, and with it ``ω_u``, while ``p_g`` stays
put: the margin would get worse.  Its bias current is the lever that works.
The output conductance grows with the current while the gain ``A_ea =
gm/g_out`` stays about the same, so ``p_g`` rises and ``ω_u`` does not
move.  For a two-pole loop ``PM ≈ 90° − atan(ω_u / p_g)``, so reaching the
target takes ``tan(90° − PM) / tan(90° − target)`` times the current.

:func:`~circuitgenome.sizer.ldo.sizer.size_ldo` therefore raises ``ibias`` by
that factor (:func:`~circuitgenome.sizer.ldo.sizer.bias_step`) and sizes the
error amplifier again, for up to
:data:`~circuitgenome.sizer.ldo.sizer.PM_ROUNDS` rounds.  The rules:

- the target is the spec's floor plus a **design margin**,
  :data:`~circuitgenome.sizer.ldo.sizer.PM_MODEL_MARGIN_DEG` (2°).  The model
  reads the loop's margin within about 1.5° of ngspice on most of the
  benchmark (the :doc:`prediction-error page <../prediction_error>`), so the
  sizer aims the *predicted* margin that much higher and the *measured* one
  meets the spec.  Where the model reads more than 2° high, the designer's
  retarget loop can raise the floor by the measured shortfall
  (:ref:`retarget-loop-ldo`);
- each raise aims :data:`~circuitgenome.sizer.ldo.sizer.PM_AIM_DEG` past the
  target, because the two-pole estimate undershoots;
- each round raises at most
  :data:`~circuitgenome.sizer.ldo.sizer.PM_MAX_STEP` times;
- no raise goes past the ``iq_max_a`` budget.  The quiescent current above
  the divider's bleed grows with the bias, since it is the error amplifier's
  and the bias generator's;
- a raise that gains less than half of what the two-pole estimate promised
  is not kept, and ends the loop
  (:func:`~circuitgenome.sizer.ldo.sizer.raise_pays`,
  :data:`~circuitgenome.sizer.ldo.sizer.PM_MIN_GAIN`).  Where the pole that
  sets the margin does not follow the bias current, a raise only costs
  quiescent current, and on some loops it even costs margin.

The current it settles on is the result's ``ibias_a``, the current a
testbench must bias the circuit at.  On the benchmark with a 45° floor:

- the **mirror-load** error amplifier goes from 20 µA to **38.0 µA**, and its
  predicted margin from 35.8° to **47.6°**; ngspice measures **48.8°**, so it
  meets the 45° floor;
- a **cascode** error amplifier cannot be compensated this way.  A higher
  current also lowers its gain: the first raise, to four times the current,
  gains 6° where the estimate promised 18°, so the loop gives it up and
  leaves the bias at 20 µA.  It needs a buffer in front of the pass gate
  (:ref:`ldo-buffered-pass-gate`).

A margin still short at the end is a warning, with the current it reached.

----

Step 6: the load step
---------------------

Steps 4 and 5 describe an LDO at rest.  The **load-transient droop** is what
happens when the load jumps from ``iload_min`` to ``iload_max``: how far
``vout`` dips below the level it had before the step.  The spec bounds it
with ``droop_max_v``.

At the instant of the step the pass device is still set for the light load,
so the output capacitor supplies the difference and ``vout`` starts to fall.
In the valve picture: someone opens a tap downstream, the valve has not moved
yet, and the tank's level drops until the valve has opened far enough.
:func:`~circuitgenome.sizer.ldo.load_step.droop` adds up three parts.

- **The capacitor's series resistance.**  The capacitor's current passes
  through ``esr``, so ``vout`` drops ``Δi·esr`` at once.
- **The race for the gate.**  ``vout`` falls at ``Δi/cl``.  The error
  amplifier turns the error ``β·Δvout`` into a current ``gm_ea·β·Δvout``
  that discharges the gate's capacitance ``C_g``.  The pass device has taken
  over once its gate has moved by ``ΔV_g``, the difference between the gate's
  levels at the two loads (step 3's ``gate_level``).  The gate has moved that
  far at ``t* = √(2·C_g·ΔV_g·cl / (gm_ea·β·Δi))``, and by then ``vout`` has
  fallen ``Δi·t*/cl``:

  .. math::

     \Delta v_{race} = \sqrt{\frac{2\,\Delta i\,C_g\,\Delta V_g}
                                    {g_{m,ea}\,\beta\,c_l}}

- **Holding the gate there.**  After the step the error amplifier must keep
  the gate ``ΔV_g`` lower for good, and that takes an output error of
  ``ΔV_g / (A_ea·β)``, with ``A_ea = gm_ea·r_gate`` its DC gain.  An error
  amplifier with little gain leaves ``vout`` that much lower.

The last two are the two ends of one settling.  Where the error amplifier
has much gain, the race sets the dip and the output then recovers; where it
has little, the output just sinks to its new level.  The model combines them
as a root sum of squares, which keeps whichever dominates:

.. math::

   \Delta v = \Delta i \cdot esr
       + \sqrt{\Delta v_{race}^2 + \Delta v_{hold}^2}

``gm_ea``, ``r_gate`` and ``C_g`` are read from step 4's network with the
loop opened (:func:`~circuitgenome.sizer.ldo.loop.loop_readings`): how far the
gate moves per volt on the opened input and per ampere drawn out of the gate,
and the capacitance on the gate.

On the benchmark, sized to a 45° phase margin, the gate moves 362 mV between
the two loads and carries about 1.3 pF:

.. list-table::
   :header-rows: 1
   :widths: 22 14 12 13 13 13 13

   * - Error amplifier
     - ``gm_ea``
     - ``A_ea``
     - Race
     - Hold
     - Predicted
     - ngspice
   * - PMOS mirror load
     - 113.6 µS
     - 80
     - 7.9 mV
     - 6.8 mV
     - **10.9 mV**
     - 9.7 mV
   * - resistor load
     - 33.7 µS
     - 3.1
     - 14.4 mV
     - 170 mV
     - **175 mV**
     - 187 mV

The series resistance adds 0.5 mV to each.  The mirror-load amplifier wins
the race in 1.6 µs.  The resistor-load amplifier has a gain of only 3, so
its output simply settles 0.17 V low: the same weakness that gives it
38 dB of loop gain.

The sizer does not size to ``droop_max_v``; the bound is judged like the
regulation bounds.

----

Step 7: measuring it in ngspice
-------------------------------

:func:`~circuitgenome.sizer.ldo.verify.simulate_ldo` measures a sized LDO
with one testbench per metric (:mod:`~circuitgenome.sizer.ldo.verify`).
Every bench shares one rig:

- the supply, and the bias current at the one the sizer chose
  (``result.ibias_a``);
- ``vref`` from an ideal source;
- the load as an ideal current sink;
- ``cl`` in series with its ``esr``.

Two details matter.  The ideal sink has no DC path, so without a starting
point ngspice can settle on a dead state, ``vout`` hundreds of volts below
ground.  A ``.nodeset`` at the regulated levels starts it in the right place.  And the regulation readings are
millivolt differences, so the solver's tolerances are tightened well below
them.

.. list-table::
   :header-rows: 1
   :widths: 24 76

   * - Metric
     - Bench
   * - Loop gain, phase margin
     - AC, with the loop broken at the error amplifier's ``fb`` input by a
       1 TH inductor (closed at DC, open at every frequency swept) and the
       input driven through a large capacitor.  The loop gain is read at
       1 mHz, below every LDO's dominant pole, and the margin at every 0 dB
       crossing; the worse of the two loads is reported.
   * - Dropout, line regulation
     - A DC sweep of the supply down from just above ``vdd``, at
       ``iload_max``.  Line regulation is the slope at ``vdd``; dropout is
       ``vin − vout`` where ``vout`` leaves the band 1 % either side of its
       value at ``vdd``.
   * - Load regulation
     - A DC sweep of the load ±10 % around ``iload_max``.
   * - PSRR
     - The loop closed, 1 V AC on the supply, read at 1 mHz.
   * - Quiescent current
     - The supply current at no external load.
   * - Load-transient droop
     - A transient from the operating point at ``iload_min``.  The load steps
       to ``iload_max`` and the bench follows ``vout`` for five times
       ``cl·vout/Δiload``, the time the step alone would take to empty the
       output capacitor (1.8 ms on the benchmark).  The step takes 100 ns,
       or a thousandth of that window where it is shorter, so it is as good
       as instant on a small capacitor too.  The droop is how far ``vout``
       dips below its level before the step.
   * - Output error
     - The operating point at ``iload_min`` and at ``iload_max``: how far
       ``vout`` sits from its target.

An earlier check stepped the opened loop's input by ±0.1 mV to read its DC
gain.  That only works while the output's swing stays small: a cascode error
amplifier's 90 dB and more turns the step into volts and clips the opened
loop.  The AC reading has no such limit.

**The predictions against the benches.**  ``tests/test_ldo_verify.py``
holds them, for the resistor-load and the mirror-load error amplifier:

- the loop gain and PSRR within 2 dB;
- the phase margin within 2°;
- line and load regulation within 30 %;
- the quiescent current within 5 %;
- the load-transient droop within 25 %.

**Dropout depends on the error amplifier**, not on the pass device's
``Vdsat`` (236 mV on the benchmark):

- the **mirror-load** error amplifier pulls the pass gate far down as the
  supply falls.  The pass device goes into triode with a large overdrive, a
  switch of about 13 Ω at 5 mA, and the output holds within 1 % down to
  **65 mV** of dropout;
- the **resistor-load** error amplifier, with only 38 dB of loop gain, lets
  ``vout`` drift with the supply (0.017 V/V), so the output is already 1 %
  low at about **0.6 V**.

The ``Vdsat`` rule is still the right one for *sizing*: it keeps the loop's
gain at dropout.  The *prediction* follows the bench
(:func:`~circuitgenome.sizer.ldo.reach.dropout`, #483).  At a lowered
supply, and with the error amplifier on it unless the pass device has an
input supply of its own, it settles the error amplifier on the I–V table
and finds where the closed loop holds the output, as for the output's DC
level (step 4).  The pass gate's level there comes from the I–V table at
the pass device's own ``Vds``, triode included.  Halving the supply range
finds the lowest supply at which the output stays in its 1 % band: 63 mV
for the mirror load and 0.6 V for the resistor load.  Where the error
amplifier does not settle, the prediction stays the ``Vdsat``.

----

.. _ldo-buffered-pass-gate:

The buffered pass gate
----------------------

Step 5 ends on a problem: a cascode error amplifier has a very high output
resistance, the pass gate is a large capacitor, and together they make a slow
pole that leaves the loop almost no phase margin.  The
``ldo_one_stage_ea_buffered`` template (:ref:`synthesizer-ldo`) puts a
**source follower** between the two.  A follower copies its input to its
output, one ``Vgs`` away, with no voltage gain but a low output resistance,
``1/gm``.  In the valve picture the pass gate is a heavy handle and the error
amplifier a weak hand; the follower is the power assist in between.

**The follower is a PMOS.**  Its input sits one ``|Vgs|`` *below* the pass
gate.  The other choice, an NMOS follower, would need its input one ``Vgs``
above the gate, above ``vdd`` when the pass device is off, so the synthesizer
does not build it.

**The rules** (:mod:`~circuitgenome.sizer.ldo.buffer`):

- the follower runs at
  :data:`~circuitgenome.sizer.ldo.buffer.BUFFER_CURRENT_RATIO` times the
  error amplifier's bias current.  More current makes the follower faster,
  but also larger, and its own gate then loads the amplifier's output;
- it sits at gm/Id :data:`~circuitgenome.sizer.ldo.buffer.FOLLOWER_GM_ID`
  and the minimum length;
- its current source mirrors a new leg of the bias generator, which carries
  the bias current.  The leg's NMOS copies the generator's reference device;
  the current source is the leg's PMOS diode scaled by the ratio.

On the benchmark at the 20 µA bias the follower carries 10 µA with a
``|Vgs|`` of 0.78 V.

**What changes for the error amplifier**
(:func:`~circuitgenome.sizer.ldo.error_amp.error_amp_spec`):

- it drives the follower's gate, 14 fF, instead of the pass device's
  1.29 pF;
- its output must reach 0.37–1.94 V instead of the pass gate's 1.16–2.72 V
  (:func:`~circuitgenome.sizer.ldo.error_amp.output_range`).

That shift decides which error amplifiers fit.  A PMOS-input amplifier's
output tops out at about 2.0 V: too low for the pass gate itself, so without
a buffer every one is rejected, but high enough for the follower's input.  An
NMOS-input amplifier's output cannot go below 0.49 V, short of the 0.37 V the
follower needs to turn the pass device fully on at dropout.  So the buffered
template swaps which half is usable: 18 of its 54 LDOs pass the sizer's
checks, all PMOS-input (the telescopic loads still fall short at the top).

**What it does to the loop.**  The cascode error amplifier, 20 µA bias:

.. list-table::
   :header-rows: 1
   :widths: 40 30 30

   * -
     - Unbuffered (NMOS input)
     - Buffered (PMOS input)
   * - Predicted phase margin
     - 6.6°
     - 39.1°
   * - ngspice
     - 6.3°
     - 38°

Behind the buffer ngspice also measures 107 dB of loop gain and a 0.9 mV
droop.  The model reads the margin 1° high there.

**It fails at dropout.**  As the one supply falls toward
``vout + dropout_max_v``, the PMOS input pair, with its gates at the 1.2 V
reference, runs out of headroom before the pass device runs out of drive:
the error amplifier drives its output to the rail, the pass device turns
fully on, and the output rises out of its band at 2.46 V.  ngspice
measures a dropout of 646 mV and the sizer predicts 606 mV, both past the
0.3 V bound (#483).

**Why it stops near 40°.**  The follower removes the pole at the pass gate
but the error amplifier's output is still a high-resistance node, now with
the follower's gate and its own devices on it.  A larger follower loads that
node more and a smaller one is too slow for the gate, so the margin has a
peak: it is highest at the ratio the sizer uses, and lower at a fifth or
eight times it.  The bias-current loop of step 5 does not help either: the
node's resistance and the currents scale together.

The quiescent current counts the buffer: the leg and the follower's branch,
1.5 times the bias current.

**The rules are defaults.**  The pass device's length and ``Vdsat`` share,
the follower's gm/Id and current ratio and the error amplifier's design
intent are the sizer's own choices, held in
:class:`~circuitgenome.sizer.ldo.sizer.LdoIntent`.  The designer's knob
search tries other settings of them on an LDO that misses its spec.  On the
benchmark it brings this cascode from 38° to 46.5° with a shorter output
mirror and a lower bias current (:ref:`knob-search-ldo`).

----

.. _ldo-two-stage-error-amp:

The two-stage error amplifier
-----------------------------

``ldo_two_stage_ea`` gives the error amplifier a second gain stage, a
common-source device between the first stage's output and the pass gate.
It buys two things:

- **Reach.**  A common-source stage swings almost from rail to rail, so the
  check of step 3 passes for every load and every input pair.  The only
  two-stage LDOs the sizer still turns away are those whose cascode tail has
  no headroom at the reference.
- **Loop gain.**  The second stage multiplies the amplifier's gain: 100 dB
  and more of loop gain, where a one-stage mirror load gives 64 dB.

It also adds a pole, and that is the hard part.

**Why the op-amp's own compensation fails here.**  An op-amp is stabilised
with a Miller capacitor across its second stage, which turns it into an
integrator.  The LDO's loop already holds one integrator: the pass device
filling the output capacitor.  Two integrators in a row give a phase lag of
180°, so the loop rings or oscillates.  With the network the op-amp sizer
picks for the amplifier alone, 20.8 kΩ and 0.32 pF on the benchmark, ngspice
measures an 11.9° margin.

Think of filling a bath from a tap you turn with a slow motor.  The water
level lags the tap (one integrator), and the tap lags your command (a
second).  Steering by the level alone, you overshoot every time.  The fix is
to make the tap answer *at once* in proportion to the error, and let the slow
motor only trim what is left.

**The rule.**  A resistor ``R`` in series with the compensation capacitor
``C`` does exactly that (:mod:`~circuitgenome.sizer.ldo.compensation`).
Below the zero ``1/(2π·R·C)`` the amplifier still integrates.  Above it the
capacitor is a short, and the second stage, with ``R`` around it, turns the
first stage's current straight into a gate voltage: a flat gain
``K = gm1·R``.  The loop then has one integrator left and crosses 0 dB at

.. math::

   f_c = K \cdot \frac{\beta \, g_{m,pass}}{2\pi \, c_l}

The crossover moves with the load, because the pass device's ``gm`` does: by
about a hundred times between ``iload_min`` and ``iload_max``.
:func:`~circuitgenome.sizer.ldo.compensation.size_compensation` places it
from both ends:

- **Heavy load sets K.**  The crossover is highest at ``iload_max``.  Above
  the output capacitor's ESR zero, ``1/(2π·esr·cl)``, the loop gain stops
  falling, so the crossover must come before it:
  :data:`~circuitgenome.sizer.ldo.compensation.ESR_ZERO_FRACTION` (a quarter)
  of the way, which leaves the loop gain 12 dB under 0 dB where it flattens.
  It must also stay
  :data:`~circuitgenome.sizer.ldo.compensation.STAGE_BANDWIDTH_RATIO` times
  below the second stage's own bandwidth with ``R`` around it,
  ``√(gm2 / (R·C_mid·C_gate)) / 2π``.  ``K`` is the largest gain that keeps
  both.
- **Light load sets the zero.**  The crossover is lowest at ``iload_min``.
  The zero sits :data:`~circuitgenome.sizer.ldo.compensation.ZERO_RATIO`
  (three) times below it, where the amplifier's integration still costs
  ``atan(1/3)``, 18° of phase.

A plain Miller capacitor has no resistor and so no zero to place.  It keeps
the op-amp sizer's value, the sizer warns that the margin is short, and the
phase-margin floor rejects it.

**On the benchmark**, for an NMOS pair into a PMOS mirror with a PMOS
common-source second stage:

.. list-table::
   :header-rows: 1
   :widths: 44 28 28

   * - Quantity
     - ``iload_min``
     - ``iload_max``
   * - Pass device ``gm``
     - 0.356 mS
     - 37.5 mS
   * - Crossover per V/V of amplifier gain
     - 37.7 Hz
     - 3983 Hz
   * - Crossover at ``K`` = 100
     - 3.77 kHz
     - 398 kHz
   * - Predicted phase margin
     - 72.2°
     - 101.7°

The ESR zero is at 1.59 MHz, and a quarter of it is 398 kHz, so ``K`` is 100;
the second stage's bandwidth would allow more.  The first stage's ``gm`` is
59.9 µS, so ``R = 100 / 59.9 µS = 1.67 MΩ``.  The zero goes to
``3.77 kHz / 3 = 1.26 kHz``, which makes ``C`` 75.9 pF.

ngspice measures a 70.6° margin against the predicted 72.2°, and 101.2 dB of
loop gain against 103.3 dB.

**The load step.**  The resistor also changes how the gate is moved when the
load steps (:mod:`~circuitgenome.sizer.ldo.load_step`).  The first stage's
current through ``R`` shifts the gate at once, by ``K·β`` volts for each volt
the output has fallen.  The gate has 0.362 V to travel, so the output dips
``0.362 V / (100·0.667) = 5.4 mV``, plus 0.5 mV across the capacitor's series
resistance: 5.9 mV predicted, 6.0 mV measured.

**The cost.**  The capacitor is large for an on-chip part, because the zero
has to sit under a light-load crossover of a few kHz.  A larger ``K`` shrinks
it with the square, and
:class:`~circuitgenome.sizer.ldo.sizer.LdoIntent` holds both placements, so
the knob search can trade them (:ref:`knob-search-ldo`).

**A cascoded second stage.**  The error amplifier is the two-stage op-amp,
so its second stage may be the cascoded common-source stage
(:ref:`synthesizer-cascoded-stage`, in LDOs since issue #548).  Nothing in
the sizer is special to it.  The compensation rule reads the stage's
transconductance and the capacitances on either side of it, which the
cascode leaves as they were, so the example's network is unchanged: 1.67 MΩ
and 75.9 pF.  The loop model writes every device as node equations, so the
cascode's own node is in it without being named.

What changes is the loop gain and the current.  The cascode multiplies the
stage's output resistance, and the example's loop gain is predicted at
116.1 dB, 12.8 dB more, at the same 72.4° margin; ngspice measures 110.4 dB
and 71.2°.  The model reads a cascoded stage's gain high, as it does in the
op-amp (:ref:`gmid-cascoded-stage`).  The two cascode gates each need a
bias leg at the bias current, so the LDO draws 205 µA where its plain twin
draws 165 µA, and that is the cost that counts: this benchmark allows
200 µA, and a regulator with over 100 dB of loop gain has no use for 13 dB
more.  The stage's block is one more knob for the knob search
(``stage_cascode``).

----

.. _ldo-capless:

The capacitor-less LDO
----------------------

Every LDO above leans on a large output capacitor, 1 µF on the benchmark: a
part outside the chip.  ``ldo_one_stage_ea_capless`` is for an output that
has only what the chip itself offers, 100 pF or so.

**Why the plain LDO fails there.**  With 1 µF the output is the slow node,
and the loop is stable because everything else is faster.  With 100 pF the
output is fast, and worse, its speed follows the load: the pass device's
``gm`` changes a hundredfold between ``iload_min`` and ``iload_max``.  The
pass gate, driven from the error amplifier's high resistance, is then about
as slow as the output, and two poles close together leave no margin: the
plain mirror-load LDO measures under 15° on 100 pF.

In plumbing terms the 1 µF was a large tank after the valve, which kept the
pressure steady whatever the valve did.  Take the tank away and the pressure
follows the valve at once, so the valve itself has to be made to move
smoothly.

**The rule.**  A capacitor ``C`` from the pass gate to ``vout`` does that
(:func:`~circuitgenome.sizer.ldo.compensation.size_pass_compensation`).  It
makes the pass device a Miller integrator: the error amplifier's current
``gm_ea·β·Δvout`` charges ``C``, and the loop crosses 0 dB at

.. math::

   f_c = \frac{g_{m,ea} \, \beta}{2\pi \, C}

whatever the load.  The pole left over is the pass device driving the output
through that capacitor,

.. math::

   f_2 = \frac{g_{m,pass} \, C}{2\pi \, (C_{gate} \, c_l + C \, (C_{gate} + c_l))}

and it is lowest at ``iload_min``.  The sizer takes the ``C`` that puts the
crossover :data:`~circuitgenome.sizer.ldo.compensation.PASS_CROSSOVER_RATIO`
(three) times below it there, where that pole costs ``atan(1/3)``, 18° of
phase.  A resistor in series, where the network has one, is ``1/gm_pass`` at
``iload_min``; it cancels the zero the capacitor's feed-forward makes.

**When the output capacitor is not small.**  The rule works for any ``cl``,
but the capacitor it asks for grows with it.  Past
:data:`~circuitgenome.sizer.ldo.compensation.MAX_ON_CHIP_F` (200 pF) it no
longer counts as integrated, and the sizer turns the circuit away: at the
LDO benchmark's 1 µF this template would need hundreds of nF.

**The load step.**  This is the hard part of a capacitor-less LDO.  When the
load steps from ``iload_min`` to ``iload_max`` there is no large capacitor
to supply the difference, so ``vout`` falls within nanoseconds, far faster
than any error amplifier answers.  What saves it is the same capacitor: it
couples the output's fall onto the pass gate, less the share the gate's own
capacitance takes.  The output keeps falling until the gate has travelled
the whole way between its two levels
(:func:`~circuitgenome.sizer.ldo.load_step.coupled_droop`):

.. math::

   \Delta v_{out} = \Delta V_{gate} \left(1 + \frac{C_{gate}}{C}\right)

So the droop is about the gate's swing, a few hundred mV, whatever the
compensation.  The error amplifier then brings ``vout`` back.

**On the benchmark** (``examples/ldo_specs/spec_gf180_capless.yaml``: the LDO
benchmark with 100 pF, no series resistance and a 0.45 V droop bound), for
an NMOS pair into a PMOS mirror with a resistor in the network:

- **The loop.**  The error amplifier's ``gm`` is 59.9 µS, the pass gate
  holds 1.29 pF, and the pass device's ``gm`` is 0.356 mS at ``iload_min``
  and 37.5 mS at ``iload_max``.  The rule gives ``C = 35.3 pF``, and the
  resistor is ``1/0.356 mS = 2812 Ω``.
- **Poles.**  The crossover is at 180 kHz.  The second pole is at 539 kHz
  at ``iload_min``, three times above it, and at 56.9 MHz at ``iload_max``.
- **Margin.**  73.5° predicted at ``iload_min`` and 96.0° at ``iload_max``,
  with 64.9 dB of loop gain.  ngspice measures 74.9° and 64.1 dB.
- **Droop.**  The gate travels 0.362 V; the gate's own capacitance adds
  13 mV, so 376 mV predicted.  ngspice measures 404 mV, 1.08 times.  The
  prediction has the capacitor pull the gate as fast as the output falls,
  and the output falls at 50 V/µs; the resistor in series with the
  capacitor slows that pull.  With the capacitor alone in the network
  ngspice measures 365 mV, 0.97 times.  The bench's load steps in 0.18 ns
  here, a thousandth of its 180 ns window: a 100 ns edge, as against a large
  capacitor, would still be rising for over half the window and read
  323 mV.

----

.. _ldo-nmos-pass:

The NMOS pass device
--------------------

``ldo_one_stage_ea_nmos_pass`` (#399) replaces the PMOS valve with an NMOS
**source follower**: its drain on the input supply, its source on ``vout``.
The output follows the gate, one ``Vgs`` below it.  Two things follow from
that.

- **A second rail.**  The gate must sit one ``Vgs`` above ``vout``, and the
  error amplifier must be able to lift it there.  So the pass device draws
  from its own input supply, ``vin``, while the error amplifier and the bias
  run from ``vdd!``, which may be higher.  In the spec, ``vdd`` is the input
  supply and the optional ``vaux`` the error amplifier's rail
  (:attr:`~circuitgenome.sizer.ldo.models.LdoSpec.ea_vdd`).  Think of a water
  tower: the valve's handle must be turned from above the water line.  A
  PMOS-pass LDO has no ``vin``: its pass device draws from ``vdd!`` itself,
  so the whole LDO runs from ``vdd``, and the sizer and the bench both leave
  ``vaux`` out for it
  (:meth:`~circuitgenome.sizer.ldo.models.LdoSpec.without_unused_vaux`).
- **The other input.**  A follower does not invert: a higher gate means a
  higher output.  So ``fb`` drives the error amplifier's inverting input,
  where the PMOS templates use the non-inverting one.

The sizer treats the pass device by its type
(:func:`~circuitgenome.sizer.ldo.pass_device.pass_device`):

- it is sized to the same dropout budget, as an NMOS;
- its gate sits at ``vout + Vgs``, the threshold raised by the body effect
  of its source at ``vout`` over a grounded bulk
  (:func:`~circuitgenome.sizer.ldo.error_amp.gate_level`).  The gate is
  lowest at light load and highest at heavy load, the other way round from
  a PMOS pass device;
- its gain from gate to output is ``gm / (gm + gmb + g_out)``, a little
  under one, where a PMOS pass device's is tens.  So the error amplifier
  must bring nearly all the loop gain itself
  (:func:`~circuitgenome.sizer.ldo.error_amp.error_amp_spec`);
- line regulation and PSRR are read on ``vin``, the supply the load current
  comes from, and the quiescent current counts both supplies.

The loop model needs nothing new: the follower enters the same nodal network
as any other transistor.

**The benchmark**, ``examples/ldo_specs/spec_gf180_nmos.yaml``: 1.8 V in,
1.5 V out, the error amplifier on a 3.3 V rail, and GF180's loads, capacitor
and bounds.  24 of the 54 NMOS-pass LDOs pass the sizer's checks, and none
meets the spec in ngspice as sized.  With the error amplifier's NMOS pair:

.. list-table::
   :header-rows: 1
   :widths: 22 26 26 26

   * - Load
     - Loop gain
     - Phase margin
     - Quiescent current
   * - PMOS mirror
     - 38.2 dB / 37.7 dB
     - 69.8° / 70.0°
     - 105 µA / 106 µA
   * - resistor
     - 13.6 dB / 12.4 dB
     - 101.3° / 103.6°
     - 105 µA / 107 µA
   * - folded cascode
     - 75.8 dB / 72.9 dB
     - 6.8° / 6.6°
     - 165 µA / 168 µA

(predicted / ngspice).  The model follows the measurement closely.  What
stops these LDOs is the circuit: a one-stage error amplifier behind a
follower does not reach the 40 dB loop-gain floor, and the cascode loads
that would have the gain put their second pole near the crossover, as they
do in front of a PMOS pass device.  The designer's knob search
(:ref:`knob-search-ldo`) brings two mirror-load LDOs over the floor, at
40.4 and 40.6 dB with a 50° and a 48° margin.

**A two-stage error amplifier** brings the gain the follower cannot, as
NMOS-pass LDOs usually have.  ``ldo_two_stage_ea_nmos_pass`` (#478) is
``ldo_two_stage_ea`` in front of the follower.  Its second stage inverts and
the follower does not, so ``fb`` drives the non-inverting input again.  The
compensation rule of :ref:`ldo-two-stage-error-amp` holds as it is: above
the zero the error amplifier's flat gain ``K`` meets the follower's output
pole, ``gm_pass / (2π·cl)``, so the loop still crosses at
``K·β·gm_pass / (2π·cl)``.  On the benchmark 144 of the 162 with a plain
second stage pass the
sizer's checks, and **40 meet the spec**; the 25 more with a resistor-load
first stage hold the output too far off its target (#482).  With a resistor in series with
the compensation capacitor the model reads the phase margin within 0.2° at
the median (1.3° under to 0.6° over), the loop gain 2.5 dB high, the droop
10 % low and the quiescent current within 2 %.  The NMOS pair into a PMOS mirror, with a
PMOS second stage and a nulling resistor, is predicted at 73.1°, 72.2 dB,
4.8 mV and 165 µA; ngspice measures 72.9°, 69.5 dB, 5.3 mV and 168 µA.

----

.. _ldo-sky130:

On sky130
---------

The LDO sizer reads the gm/Id and I–V tables sky130 ships, so it runs on
SkyWater's 130 nm process as it is (``load_tech("sky130")``).  The benchmark,
``examples/ldo_specs/spec_sky130.yaml``, is GF180's scaled to the 1.8 V core
devices: 1.8 V in, 1.2 V out, a 0.9 V reference, the same loads, capacitor
and bounds.

- **What reaches ngspice.**  158 of the 432 LDOs with a PMOS pass device
  and an output capacitor pass the sizer's checks: 16 one-stage and 142
  two-stage, 72 of those with the cascoded second stage.  At
  1.8 V most of the rest cannot bias a cascode tail, or their error
  amplifier cannot swing the pass gate far enough.  The capacitor-less
  template is turned away by the 1 µF capacitor, as on GF180.
- **40 more would put a net past a rail.**  A sky130 PMOS input pair needs
  up to 1.3 V between gate and source at the gm/Id its rules pick, so with
  its gates at the 0.9 V reference its tail would sit above the 1.8 V supply;
  a folded cascode's fold node would sit below ground.  The sizer's own
  quiescent levels show it, and it turns away any LDO with a net more than
  :data:`~circuitgenome.sizer.ldo.sizer.RAIL_SLACK_V` past a rail (#472).
  In ngspice those LDOs run far from their design point: their phase margin
  was read 30° high at the median.  No GF180 LDO comes near a rail.
- **2 more leave a resistor tail no room.**  An NMOS input pair at the 0.9 V
  reference needs 0.90 V between gate and source, which puts its source on
  the ground rail.  A resistor tail to ground then has no voltage to drop,
  so no resistance sets the tail current, and the error amplifier's own bias
  check turns the LDO away
  (:func:`~circuitgenome.sizer.opamp.gmid.size.headroom.check_dc_operating_point`).
- **The pass gate's light-load level is read from the I–V table** (#476).
  At ``iload_min`` the pass device runs below threshold, at 37 nA/µm.
  sky130's PMOS gm/Id table jumps there, between two neighbouring points,
  from 748 nA/µm to 1.4 nA/µm across a subthreshold hump (the extraction
  keeps only the branch continuous with strong inversion), and the
  light-load current falls in that gap: read across it, the gate of the
  example below sat at 1.52 V, where ngspice puts it at 1.27 V.  Below threshold :func:`~circuitgenome.sizer.ldo.error_amp.gate_level`
  reads the I–V table instead, at the device's own ``Vds``: 1.28 V.  18 LDOs
  whose error amplifier reaches 1.45–1.51 V had been turned away for falling
  short of 1.52 V; all 18 hold their output within 1 mV of 1.2 V in ngspice
  at both loads.  On GF180 the light-load gate moves by 4 mV.
- **10 more cannot lift the pass gate to its light-load level**, all with a
  resistor-load error amplifier (#476).  A resistor load turns current into
  voltage, and the current its pair can steer into it is short of the
  tail's.  On the one examined, the sizer leaves the tail current source
  9 mV above its saturation voltage at balance; steered to one side, the
  pair needs more ``Vgs``, the tail node rides higher, and the source goes
  into triode.  The load then lifts the pass gate only to 1.05 V of the
  1.28 V that turns it down, and in ngspice the output rises to 1.79 V.
  The sizer now settles each resistor-loaded error amplifier on the I–V
  table, sweeping its feedback input, and takes the highest level its
  output reaches (:func:`~circuitgenome.sizer.ldo.reach.resistor_load_reach`):
  1.05 V here, as ngspice.  An LDO whose output falls short of the
  light-load gate level is turned away.  Nine of the ten read no phase
  margin in ngspice; the tenth keeps a loop but holds its output at 1.31 V,
  9 % high, which no bench metric reads.  No GF180 LDO is affected.
- **The two-stage LDOs' first stage is read too strong** (#481).  With a
  plain second stage their
  phase margin is read 5.5° low to 10.7° high, 5.3° high at the median,
  where GF180's are within 3°, and their droop 1.36 times low at the median.
  On the one-stage LDOs the margin is within 4.2°.  Both come from the
  first stage's ``gm``: it sets where the loop crosses, and with a resistor
  in series with the compensation capacitor the droop goes as one over it
  (step 6).  On the example below, part of it is the same starved tail: the
  error amplifier's tail source has 53 mV across it, 1.1 times its
  saturation voltage, and in ngspice delivers 72 % of its current.  Read at
  that current the model gives 70.0°, not 72.3°, against ngspice's 66.7°.
  At that current the model still reads the input pair's ``gm`` 14 % high.
  The pair is 0.46 µm wide, near sky130's minimum, and sky130's models give
  a device that narrow less ``gm/Id`` than the 10 µm one the tables are
  measured on.  Neither is modelled (see below).  A realistic gate-drain
  capacitance for the PMOS pass device moves the prediction by under 2°.
- **Accepted: 28 of the 432**, in
  ``design --all --type ldo --tech sky130 --spec examples/ldo_specs/spec_sky130.yaml``,
  all two-stage, every one with a series resistor in its compensation: 20
  with a plain second stage and 8 with the cascoded one, whose two bias
  legs put half of its 72 LDOs over the 200 µA bound.  The
  two one-stage LDOs that meet every other bound (an NMOS pair into a PMOS
  mirror) hold the output further off its target than the 12 mV (1 %) bound:
  one stage has too little gain on sky130 (#482).

The two-stage LDO with an NMOS pair into a PMOS mirror, a PMOS second stage
and a nulling resistor is predicted at 72.3° and 67.7 dB of loop gain, a
6.4 mV droop and 165 µA; ngspice measures 66.7°, 68.3 dB, 9.7 mV and
156 µA.  Its dropout is 172 mV against the predicted 200 mV: on the
falling 1.8 V supply its error amplifier runs short of headroom first, and
the output rises out of its band.

----

What it does not model yet
--------------------------

- **A device narrower than the tables' own** (#481).  The gm/Id and I–V
  tables are measured on a 10 µm-wide device, and every device is read
  from them per µm of width.  The PDKs' models change with width: near its
  minimum width a sky130 NMOS has several percent less ``gm/Id`` at the
  same current per µm, and a GF180 device a few percent more or less,
  depending on its width and length.  On sky130's two-stage LDOs, whose
  input pairs are that narrow, it reads the first stage too strong, and
  the phase margin high and the droop low ("On sky130").  Correcting it
  means tables at several widths, for every circuit type.
- **A current source starved of headroom.**  Every device carries the
  current the sizer gave it.  A tail source left near its saturation
  voltage delivers less (72 % on sky130's two-stage example), and the
  first stage's ``gm`` with it.
- **The reach of an NMOS pass device's error amplifier.**  The settled
  reach (:func:`~circuitgenome.sizer.ldo.reach.resistor_load_reach`) holds
  the feedback input, which a PMOS pass device allows: its output cannot
  rise above the input supply.  An NMOS follower's output follows its gate,
  so the feedback moves with it.  On GF180 one resistor-loaded NMOS-pass LDO
  holds its output at 1.96 V at light load, 9 % high, and the sizer does not
  see it.
- **The error amplifier's bias between loads.**  Only the pass device is read
  at each load.  The error amplifier keeps the currents the op-amp sizer gave
  it, and its output sits where the pass gate needs it.
- **The load step beyond its first dip.**  The droop model is a pair of
  estimates joined at the ends, not a simulation of the step: it gives no
  settling time, and it does not see the ringing of a loop with little phase
  margin.
