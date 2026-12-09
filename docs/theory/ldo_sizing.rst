Sizing an LDO
=============

*How does the sizer turn an LDO spec into transistor sizes, and how does it
predict the regulator's metrics without a simulator?*

This page explains :mod:`circuitgenome.sizer.ldo`, planned in issue #389.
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
  valve whose gate sets how much current flows to the output;
- the **feedback divider**, two resistors that hand the error amplifier the
  fraction ``β = vref / vout`` of the output;
- the **error amplifier**, a one-stage op-amp that compares that fraction
  with the reference ``vref`` and drives the pass gate.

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

The predicted **dropout** is that ``Vdsat``: the gap below which the pass
device leaves saturation and the loop gain collapses.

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

The error amplifier *is* a one-stage op-amp: the LDO template copies
``one_stage_opamp``'s slots and wiring, so
:func:`~circuitgenome.sizer.ldo.error_amp.equivalent_opamp` can build that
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
     - The pass device's gate capacitance, **0.97 pF**.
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

Below the gm/Id table's weakest inversion (the pass device at 15 µA) the
table's edge is read, which overstates ``|Vgs|``; the true "off" level sits a
little higher still.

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

Step 6 below compares these with what ngspice measures.

----

Step 5: the phase margin, and the bias current that sets it
-----------------------------------------------------------

**The capacitances.**  For the phase margin the same network gets every
transistor's capacitances and the output capacitor, ``cl`` in series with
its ``esr``.  The device model has ``Cgs`` (⅔·W·L·Cox) and ``Cdb``, and the
gate capacitance the gm/Id table measured, ``Cgg = gm/(2π·fT)``, but no
``Cgd``.  The network takes ``Cgd = Cgg − Cgs``, what the table measured
beyond the channel's share.  For the pass device that is small, about
0.1 pF on 1,050 µm, but the pass device's own gain (48 at 5 mA) multiplies
it at the gate (the Miller effect), so it sets the pole there.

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
     - **90.6°**
     - low output resistance: ``p_g`` far above ``ω_u``
   * - PMOS mirror load
     - **40.7°**
     - ``p_g`` near ``ω_u``
   * - folded cascode
     - **7.6°**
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
  :data:`~circuitgenome.sizer.ldo.sizer.PM_MODEL_MARGIN_DEG` (5°).  The model
  reads the loop's margin about 4° above ngspice at heavy load (step 6 and the
  :doc:`prediction-error page <../prediction_error>`), so the sizer aims the
  *predicted* margin that much higher and the *measured* one meets the spec;
- each raise aims :data:`~circuitgenome.sizer.ldo.sizer.PM_AIM_DEG` past the
  target, because the two-pole estimate undershoots;
- each round raises at most
  :data:`~circuitgenome.sizer.ldo.sizer.PM_MAX_STEP` times;
- no raise goes past the ``iq_max_a`` budget.  The quiescent current above
  the divider's bleed grows with the bias, since it is the error amplifier's
  and the bias generator's.

The current it settles on is the result's ``ibias_a``, the current a
testbench must bias the circuit at.  On the benchmark with a 45° floor:

- the **mirror-load** error amplifier goes from 20 µA to **32.3 µA**, and its
  predicted margin from 40.7° to **50.1°**; ngspice measures **45.4°**, so it
  meets the 45° floor;
- a **cascode** error amplifier cannot be compensated this way.  A higher
  current also lowers its gain, and without an ``iq`` budget the loop
  stops at about 2.4 mA with the margin still under 40°.  It needs a buffer
  in front of the pass gate (#397).

A margin still short at the end is a warning, with the current it reached.

----

Step 6: measuring it in ngspice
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
       ``vin − vout`` where ``vout`` has fallen 1 % below its value at
       ``vdd``.
   * - Load regulation
     - A DC sweep of the load ±10 % around ``iload_max``.
   * - PSRR
     - The loop closed, 1 V AC on the supply, read at 1 mHz.
   * - Quiescent current
     - The supply current at no external load.

An earlier check stepped the opened loop's input by ±0.1 mV to read its DC
gain.  That only works while the output's swing stays small: a cascode error
amplifier's 90 dB and more turns the step into volts and clips the opened
loop.  The AC reading has no such limit.

**The predictions against the benches.**  ``tests/test_ldo_verify.py``
holds them, for the resistor-load and the mirror-load error amplifier:

- the loop gain and PSRR within 2 dB;
- the phase margin within 5°;
- line and load regulation within 30 %;
- the quiescent current within 5 %.

**Dropout is the exception.**  The predicted dropout is the pass device's
``Vdsat`` at the design point, 236 mV on the benchmark.  The benches show
that real dropout depends on the error amplifier instead:

- the **mirror-load** error amplifier pulls the pass gate far down as the
  supply falls.  The pass device goes into triode with a large overdrive, a
  switch of about 13 Ω at 5 mA, and the output holds within 1 % down to
  **66 mV** of dropout;
- the **resistor-load** error amplifier, with only 38 dB of loop gain, lets
  ``vout`` drift with the supply (0.017 V/V), so the output is already 1 %
  low at about **0.6 V**.

The ``Vdsat`` rule is still the right one for *sizing*: it keeps the loop's
gain at dropout.  As a *prediction*, the dropout should come from how far the
error amplifier can pull the gate, and from the loop gain that holds the
output there.  The prediction-error run (#392) will quantify the gap.

----

What it does not model yet
--------------------------

- **The error amplifier's bias between loads.**  Only the pass device is read
  at each load.  The error amplifier keeps the currents the op-amp sizer gave
  it, and its output sits where the pass gate needs it.
- **Cgd.**  ``Cgg − Cgs`` is an estimate.  On the mirror-load error amplifier
  the predicted margin at 5 mA runs about 4° above ngspice's, the side a
  too-small Miller capacitance errs on, and the sizer carries a 5° design
  margin for it.  A real ``Cgd`` in the gm/Id table, measured from the PDK's
  models, would close the gap and let the margin shrink (the
  :doc:`prediction-error page <../prediction_error>`, LDO section).
