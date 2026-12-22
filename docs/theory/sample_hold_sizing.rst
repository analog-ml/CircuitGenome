Sizing a sample-and-hold
========================

*How does the sizer turn a sample-and-hold spec into a follower, a switch and
a hold capacitor, and how does it predict the circuit's behaviour without a
simulator?*

This page explains :mod:`circuitgenome.sizer.sample_hold`, planned in issue
#510.  Its entry point,
:func:`~circuitgenome.sizer.sample_hold.sizer.size_sample_hold`, sizes a
sample-and-hold that ``synthesize(circuit_type="sample_hold")`` built
(:ref:`synthesizer-sample-hold`) to a
:class:`~circuitgenome.sizer.sample_hold.models.SampleHoldSpec`.

----

What the sample-and-hold does
-----------------------------

Picture a bucket under a tap with a valve.  While the valve is open the
water in the bucket rises or falls to the level of the supply (**track**).
Close the valve and the bucket keeps its level, whatever the supply does next
(**hold**).  The valve is the sampling switch, the bucket is the hold
capacitor, and a follower beside it shows the level to the next circuit
without drawing any water.

Four things make one a good one:

- **It catches up fast.**  After the valve opens on a new level, the output
  should be there well before the valve closes again: the *acquisition
  time*.
- **Closing the valve does not disturb the level.**  A real switch splashes
  a little charge onto the capacitor as it opens, and the held voltage
  jumps: the *pedestal*.
- **The output shows the true level** while tracking: the *tracking error*.
- **It uses little power.**

The spec and the metrics
------------------------

.. autoclass:: circuitgenome.sizer.sample_hold.models.SampleHoldSpec
   :no-index:

Every metric is a ceiling: ``acquisition_time_s``, ``pedestal_v``,
``tracking_error_v`` and ``power_w``.  The pedestal and the tracking error
are the largest over the input range, without their sign.

Step 1: the follower
--------------------

The follower is the circuit's op-amp with its output tied to its inverting
input.  It is sized by the op-amp sizer, through the same path as a filter's
or a bandgap's op-amp (:mod:`~circuitgenome.sizer.opamp.embedded`):

.. literalinclude:: ../../circuitgenome/sizer/sample_hold/sizer.py
   :pyobject: opamp_spec

It is sized to rest with its input and its output at the middle of the input
range, driving the spec's load capacitor.  The load is not optional: a
one-stage op-amp's output settles against it, and without one the cascode
followers ring.

For a one-stage op-amp the derived spec asks for no gain and no speed.  Its
speed follows its bias current, not a target, and what the sized follower
reaches is read from the sized circuit in step 3.  A two-stage op-amp is
asked for a bandwidth and a phase margin (:ref:`sample-hold-sizing-two-stage`).

Step 2: the switch and the hold capacitor
-----------------------------------------

These two pull against each other.

**The switch must charge the capacitor in time.**  A closed switch is a
resistor, and with the capacitor it has a time constant.  The capacitor
closes on a step of the full input range in ``ln(step / settle_tol)`` time
constants, 6.6 of them for a 0.7 V step and a 1 mV tolerance.  The switch is
made as wide as it takes for that to fit in a share of the acquisition bound
(:data:`~circuitgenome.sizer.sample_hold.sizer.SWITCH_SHARE`); the follower's
own settling takes the rest.

.. literalinclude:: ../../circuitgenome/sizer/sample_hold/sizer.py
   :pyobject: switch_widths

**How well a switch conducts depends on the signal.**  A switch device's
source is the signal itself.  An NMOS's gate is at the supply while it
conducts, so a high signal leaves it little drive; a PMOS's gate is at
ground, so a low signal does.  The device's threshold also rises as its
source moves away from its bulk.  The switch is sized at the input voltage
where it conducts worst.

.. admonition:: Example

   A 0.5 pF capacitor must settle in a quarter of 300 ns, with the input
   between 1.3 V and 2.0 V on a 3.3 V supply.  An NMOS switch needs
   0.275 µm.  A PMOS switch needs 3.385 µm, twelve times as wide: at 1.3 V
   its gate drive barely clears its threshold.  A transmission gate has
   both, so one always conducts well, and its NMOS is built at the narrowest
   device the technology has, 0.22 µm.

**A wider switch leaves a larger pedestal.**  A conducting transistor holds
charge in its channel.  When it opens, about half of that charge goes to the
capacitor, and the gate's edge pushes a little more through the overlap
between gate and drain.  An NMOS's gate falls and takes charge away; a
PMOS's rises and adds it; a transmission gate's two partly cancel.

.. literalinclude:: ../../circuitgenome/sizer/sample_hold/sizer.py
   :pyobject: _Switch.charge_per_um

The pedestal is that charge over the hold capacitor.

**A larger capacitor does not always help.**  The switch's width was chosen
for the capacitor's size, so a capacitor twice as large gets a switch twice
as wide, with twice the charge: the pedestal stays where it was.  A larger
capacitor dilutes the charge only when the switch is already at the
narrowest device, and so wider than the acquisition needs.

.. literalinclude:: ../../circuitgenome/sizer/sample_hold/sizer.py
   :pyobject: size_switch_and_capacitor

So the capacitor starts at
:data:`~circuitgenome.sizer.sample_hold.sizer.HOLD_FLOOR_F` and is raised
only when that brings the pedestal inside its bound.  Otherwise the pedestal
is reported as it is, over its bound, and the choice of switch is what
decides: at the example's range a PMOS switch leaves 6.1 mV, an NMOS switch
0.72 mV and a transmission gate 0.30 mV.

Step 3: reading the track phase
-------------------------------

The tracking error, the acquisition time and the power are read from the
whole sized circuit, followed with its switch closed by the time-stepping
network (:class:`~circuitgenome.sizer.network.transient.Network`).  Every
transistor carries the current the I–V table gives it at its own gate and
drain voltages, so the reading needs no model of the follower: its gain, its
speed, its slewing and the range its devices work in are all in the table.

- **Tracking error.**  The input is held and the nodes settle
  (:meth:`~circuitgenome.sizer.network.transient.Network.settle`).  The error
  is how far the output rests from the input, at the bottom, the middle and
  the top of the range.
- **Acquisition time.**  The input steps across the whole range and the
  circuit is followed in time.  The acquisition time is when the output has
  come to stay within ``settle_tol`` of where it ends
  (:func:`~circuitgenome.sizer.sample_hold.tracking.acquired_at`, which the
  ngspice bench reads its own waveform with), the slower of the step up and
  the step down.  A follower still moving as the track phase ends has none.
  The time steps start at 0.1 ns and each is 0.25 % longer than the one
  before (:func:`~circuitgenome.sizer.sample_hold.tracking.step_times`), so
  they do not depend on how long the track phase is: the same circuit reads
  the same acquisition time in a 1 µs track phase and in a 50 µs one.
- **Power.**  What the supply delivers at rest, the input mid-range.

.. literalinclude:: ../../circuitgenome/sizer/sample_hold/tracking.py
   :pyobject: TrackingCircuit.acquisition_time

**Which followers suit an input range** is not a rule here: it shows in
these readings.  With an NMOS input pair, 20 µA, 1 pF and the example's
range:

.. list-table::
   :header-rows: 1
   :widths: 34 22 22

   * - Follower's load
     - Acquisition time
     - Tracking error
   * - Folded cascode
     - 78 ns
     - under 0.1 mV
   * - Current mirror
     - 79 ns
     - 8.0 mV
   * - Telescopic cascode
     - 318 ns
     - 2.8 mV
   * - Resistors
     - 314 ns
     - 51 mV

A folded cascode has gain and room: it settles fast and rests on its input.
A mirror load has less gain, and its output rests where its diode-connected
device puts it, so the follower is a few millivolts off away from that
level.  A telescopic cascode has gain only in a narrow window around the
level it was sized for; a 0.7 V range reaches past it at both ends, where it
is slow.  Resistor loads have very little gain.

.. _sample-hold-sizing-two-stage:

A two-stage follower
--------------------

The ``sample_hold_two_stage_buffer`` template (issue #547) uses a two-stage
op-amp as the follower.  A second stage multiplies the gain, and a
follower's tracking error is about its input step divided by its gain, so
the output rests much closer to the held value.

The cost is stability.  A follower feeds its whole output back, the hardest
case for an op-amp, and a two-stage op-amp is only stable in feedback with a
**compensation capacitor** that slows its first stage on purpose.  The
op-amp sizer plans that capacitor for a bandwidth and a phase margin, so the
two-stage follower is asked for both: a phase margin of
:data:`~circuitgenome.sizer.sample_hold.sizer.FOLLOWER_PHASE_MARGIN_DEG`, and
the bandwidth that lets it settle in its share of the acquisition time:

.. literalinclude:: ../../circuitgenome/sizer/sample_hold/sizer.py
   :pyobject: follower_bandwidth_hz

At the example's 300 ns bound the follower's share is 225 ns.  A 0.7 V step
settles to 1 mV in ``ln(700)`` = 6.55 time constants, so the time constant
is 34 ns and the bandwidth 4.6 MHz.

Nothing else changes.  The track phase is read from the same time-stepping
network, which now also carries the compensation capacitor between the two
nodes it joins.  With the same input pair and tail as in the table above, a
Miller capacitor and a PMOS common-source second stage:

.. list-table::
   :header-rows: 1
   :widths: 34 22 22

   * - Follower's first-stage load
     - Acquisition time
     - Tracking error
   * - Folded cascode
     - 107 ns
     - under 0.1 mV
   * - Current mirror
     - 86 ns
     - 0.1 mV
   * - Telescopic cascode
     - 90 ns
     - under 0.1 mV
   * - Resistors
     - 70 ns
     - 97 mV

The mirror load's 8 mV is gone, and the telescopic cascode no longer has to
swing its own output across the range, so it is fast again.  Each follower
draws 0.2 mW more: the second stage's branch.

The resistor load is worse than with one stage.  Its resistors drop a fixed
voltage, and the second stage's gate needs a voltage of its own.  The two
differ by about 0.2 V here, and the follower makes up for it by shifting
current between its two input devices, which shows as an offset between
input and output.  The op-amp sizer seeds the resistors before it settles
the second stage (:doc:`gmid_sizing_flow`), so it does not close this gap.

How well it predicts
--------------------

Against ngspice
(:func:`~circuitgenome.sizer.sample_hold.verify.simulate_sample_hold`) on six
circuits (each switch on a folded-cascode follower, and a transmission gate
on each of the four loads above):

- the acquisition time is predicted within 10 %;
- the tracking error within 1.5 mV;
- the power within 1 %;
- the pedestal within 1.6 mV.  On the folded-cascode follower an NMOS
  switch's is predicted 0.72 mV and measured 0.66 mV, and a PMOS switch's
  6.1 mV and 7.6 mV.  A transmission gate's two charges partly cancel, and
  what is left is read less well: 0.30 mV predicted, 0.45 to 0.66 mV
  measured.

On the four two-stage followers of the second table the acquisition time is
predicted within 12 %, and read low (107 ns against 119 ns for the folded
cascode, 86 ns against 89 ns for the mirror load); the tracking error
within 0.05 mV, or 6 mV for the resistor load's
0.1 V; and the power within 1 %.

The bench keeps the phases' lengths out of the reading too.  A clock edge is
a thousandth of the track phase and at most 1 ns
(:func:`~circuitgenome.sizer.sample_hold.verify.clock_edge`), and the solver
runs at tight tolerances
(:data:`~circuitgenome.sizer.spice.ngspice.PRECISE_OPTIONS`).  With an edge
that grew with the phase the switch would close later into a longer track
phase, and at ngspice's default tolerances its time steps grow with the
cycle, too coarse to see a ringing output's last swing.

What is left out
----------------

- **The clock's edge.**  Half the channel charge is what a fast edge
  leaves.  A slow edge lets more of it drain back to the input, and the
  split then depends on the input's impedance.
- **The hold phase.**  Droop from leakage, and the input feeding through the
  open switch's capacitance, are not predicted or measured.
- **The follower's own input capacitance**, which moves with the signal and
  shares the switch's charge with the hold capacitor.
  :data:`~circuitgenome.sizer.sample_hold.sizer.HOLD_FLOOR_F` keeps the hold
  capacitor large beside it.
- **Raising the bias current.**  A follower too slow for the acquisition
  bound at the spec's ``ibias`` is reported as such; the sizer does not try
  a larger current, as the filter sizer does.
