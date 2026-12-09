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
(:func:`~circuitgenome.sizer.ldo.loop.dc_readings`):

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

``tests/test_ldo_sizer.py`` checks these against ngspice for a resistor-load
and a mirror-load error amplifier: the loop gain within 2 dB at the worse
load, and the line and load regulation within 30 % at ``iload_max``.  The
test measures the loop gain by stepping the opened input by ±0.1 mV, which
holds only while the output's swing stays small: a cascode error amplifier's
90 dB and more of loop gain turns that step into volts, clips the opened
loop, and reads low.  Its loop gain is measured in AC instead (#390).

----

What it does not model yet
--------------------------

- **Phase margin.**  The loop's capacitances (the pass device's Miller
  capacitance, ``cl`` and its ESR) and the phase margin at both loads come in
  the next step of #389, with a bounded loop that re-sizes the error
  amplifier when the margin falls short.
- **The error amplifier's bias between loads.**  Only the pass device is read
  at each load.  The error amplifier keeps the currents the op-amp sizer gave
  it, and its output sits where the pass gate needs it.
