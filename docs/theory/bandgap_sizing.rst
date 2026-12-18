Sizing a bandgap reference
==========================

*How does the sizer turn a bandgap spec into two resistors, three current
sources and an op-amp, and how does it predict the output without a
simulator?*

This page explains :mod:`circuitgenome.sizer.bandgap`, planned in issue #500.
Its entry point, :func:`~circuitgenome.sizer.bandgap.sizer.size_bandgap`,
sizes a bandgap that ``synthesize(circuit_type="bandgap")`` built
(:ref:`synthesizer-bandgap`) to a
:class:`~circuitgenome.sizer.bandgap.models.BandgapSpec`.

----

What the bandgap does
---------------------

A **voltage reference** is the ruler a chip measures its other voltages
against, so it must not move: not when the chip warms up, and not when its
supply sags.  Nothing on a chip holds a voltage still by itself.  A bandgap
reference builds one out of two voltages that both move with temperature,
in opposite directions.

Both come from a PNP transistor wired as a diode:

- **Its own voltage falls as it warms**, by about 2 mV per degree.  At
  10 µA the unit PNP here reads 0.809 V at −40 °C and 0.507 V at 125 °C.
- **The difference between two of them rises as they warm.**  Put the same
  current through one PNP and through a group of eight in parallel.  Each
  of the eight carries an eighth of the current, so its voltage is lower.
  The difference is close to ``(kT/q)·ln(8)``, 54 mV at 27 °C, and it grows
  in proportion to the absolute temperature: 42 mV at −40 °C, 72 mV at
  125 °C.

The first falls by 302 mV over that range and the second rises by only
30 mV, so the second is scaled up, by about ten, before the two are added.  The sum barely moves, and it lands near 1.2 V whatever the
details, which is the silicon bandgap the circuit is named after.

In plumbing terms: one pipe whose flow drops as the room warms and one whose
flow rises, joined through a valve set so the total stays the same.

The circuit (:ref:`synthesizer-bandgap`) has three equal PMOS current
sources feeding three branches.  An op-amp moves their common gate until
the first two branches' top nodes are at the same voltage.

----

The core resistor sets the current
----------------------------------

The first branch is one PNP.  The second is a resistor ``r1`` over the group
of eight.  With the two top nodes equal, the voltage difference between one
PNP and the group lies across ``r1``, so

.. math::

   I = \frac{\Delta V_{eb}}{r_1}

and the same current flows in every branch.  The spec's ``ibias`` is the
current wanted at 27 °C; the PNP's table
(:mod:`~circuitgenome.sizer.devices.bjt_table`) gives the difference there:

.. literalinclude:: ../../circuitgenome/sizer/bandgap/core.py
   :pyobject: core_resistor

For 10 µA and a group of eight on GF180 the difference is 53.96 mV, so
``r1`` is 5.40 kΩ.  The current is not constant: it follows the difference,
from 7.8 µA at −40 °C to 13.3 µA at 125 °C
(:func:`~circuitgenome.sizer.bandgap.core.branch_current`).

.. _bandgap-sizing-table:

**What the table covers.**  GF180's table spans 10 nA to 1 mA in each PNP
and −55 to 150 °C.  A spec that takes a PNP outside it is refused with a
``ValueError``, not sized from the table's edge: ``r1`` comes from a small
difference between two readings, and a reading held at the edge makes that
difference wrong without looking wrong.  With ``ibias`` at 50 nA each PNP of
a group of eight carries 6.25 nA, under the table's 10 nA.  Every reading is
checked, over the whole temperature range: at 100 nA the group's PNPs carry
12.5 nA at 27 °C, but the branch current is lower cold, and at −40 °C they
are under 10 nA.

----

The output resistor flattens the output
---------------------------------------

The third branch runs the same current through a resistor ``r2`` onto one
more PNP, and the output is taken at the top:

.. math::

   V_{ref} = V_{eb} + I \cdot r_2

The first term falls with temperature and the second rises.  ``r2`` decides
how much of the second is added.  The sizer takes the value that makes the
output's total movement over the spec's temperature range smallest
(:func:`~circuitgenome.sizer.bandgap.core.output_resistor`).  At each
temperature the output is a straight line in ``r2``, so the movement has a
single minimum and a narrowing search finds it.

For the example it is 52.1 kΩ, 9.66 times ``r1``:

.. list-table::
   :header-rows: 1
   :widths: 22 26 26 26

   * - Temperature
     - PNP voltage
     - ``I·r2``
     - Output
   * - −40 °C
     - 0.804 V
     - 0.405 V
     - 1.2087 V
   * - 27 °C
     - 0.689 V
     - 0.521 V
     - 1.2104 V
   * - 125 °C
     - 0.517 V
     - 0.692 V
     - 1.2087 V

The output bows: it is highest near 35 °C and equally low at both ends, and
moves 1.7 mV in all.  That is a **drift** of 8.7 ppm/°C, read by the box
method: the total movement, over the mean output and the width of the range
(:func:`~circuitgenome.sizer.bandgap.core.drift_ppm_per_c`).  The bow is
what is left after the straight-line parts cancel; no choice of ``r2``
removes it.

The drift is read at temperatures 5 °C apart, the table's own step
(:data:`~circuitgenome.sizer.bandgap.core.TEMP_STEP_C`).  A range narrower
than one step would leave a single temperature, with no movement to read
and nothing for ``r2`` to flatten, so
:class:`~circuitgenome.sizer.bandgap.models.BandgapSpec` refuses it.

The choice is sharp.  An ``r2`` 5 % too low or too high gives a drift above
70 ppm/°C and an output of 1.184 V or 1.236 V.  This is also why the output
is not freely settable: the flattest output is where the PNP puts it, and the
spec's ``vref`` is the level it is held against.  The example's output error
against 1.2 V is 10.4 mV.

**Ideal resistors.**  Both resistors are taken as ideal.  The output depends
on their ratio, so a drift they share cancels.

----

The current sources
-------------------

The three PMOS sources are equal, each carrying ``ibias``, at the channel
length and gm/Id the technology's design intent gives any current source
(:func:`~circuitgenome.sizer.bandgap.sizer.size_sources`).  Their
``|Vgs|`` says where their gate rests: 0.94 V below the supply in the
example, so at 2.36 V of 3.3 V.

----

The op-amp's spec
-----------------

The op-amp is sized by the op-amp sizer, as the one it is
(:mod:`~circuitgenome.sizer.opamp.embedded`), to a spec derived from the
blocks around it:

.. literalinclude:: ../../circuitgenome/sizer/bandgap/sizer.py
   :pyobject: opamp_spec

- **Its inputs** rest at one PNP's voltage, 0.69 V.
- **Its output** rests at the sources' gate, and the three gates'
  capacitance is its load.
- **Its gain.**  An op-amp of gain ``A`` whose output must sit ``ΔV`` from
  where it rests with equal inputs holds its inputs ``ΔV/A`` apart.  That
  input error lands across ``r1`` and reaches the output multiplied by
  ``r2/r1``.  Two bounds therefore ask for gain:

  - the **output error**: with ``ΔV`` taken as half a volt, a 20 mV bound
    asks for 47.7 dB;
  - the **line regulation**: the gate must follow the supply volt for volt,
    and in the worse case the op-amp's resting level does not follow at
    all.  A 5 mV/V bound then asks for 65.7 dB.

  The larger is asked of the op-amp sizer.  A plain mirror load cannot give
  66 dB, and does not need to: an NMOS pair into a PMOS mirror rests one
  ``|Vgs|`` below the supply, so its output follows the supply by itself.

----

The loop's readings
-------------------

Loop gain, phase margin and line regulation are read from the sized
circuit's node equations (:mod:`~circuitgenome.sizer.bandgap.loop`).  Every
transistor enters at its own bias point with its capacitances, every
resistor at its value, and each PNP as the resistance it shows to a small
change of current, close to ``kT/q`` over its current: 2.6 kΩ at 10 µA.

- **Phase margin.**  The loop is opened at the current sources' gate, the
  one place where it is a single path: from there it splits into the two
  core branches and returns through both op-amp inputs.  The gates'
  capacitance stays on the op-amp's output.
- **Line regulation.**  The loop closed and the supply moved by a volt: how
  far the output moves.  The **PSRR** is the same reading in decibels.

----

The predicted metrics
---------------------

.. list-table::
   :header-rows: 1
   :widths: 26 74

   * - Metric
     - Where the prediction comes from
   * - Output error
     - The PNP table at 27 °C, with an ideal op-amp and ideal sources.
   * - Temperature drift
     - The PNP table over the range, with an ideal op-amp and ideal sources.
   * - Line regulation, PSRR
     - The closed loop's node equations.
   * - Supply current
     - Three branches at ``ibias`` and the op-amp's own predicted current.
   * - Phase margin
     - The opened loop's node equations.

The measurement each is held against is
:func:`~circuitgenome.sizer.bandgap.verify.simulate_bandgap`: a supply sweep,
a temperature sweep, an AC run on the supply and a loop-gain reading by
double injection, after a start-up check.

**What the predictions leave out.**

- *The transistors' part of the drift.*  The transistor tables hold one
  temperature, so the drift is the PNP's alone.  A real op-amp's input
  error and the sources' currents move with temperature too, and add to it:
  a few ppm/°C with a cascode op-amp, tens with a plain mirror.
- *The PNP's capacitance.*  The loop crosses 0 dB at tens of megahertz,
  where the PNPs' own capacitance adds delay the model does not have.  It
  reads the phase margin about 10° high.
- *Device mismatch.*  The op-amp's input offset reaches the output
  multiplied by ``r2/r1``; no metric here sees it.
