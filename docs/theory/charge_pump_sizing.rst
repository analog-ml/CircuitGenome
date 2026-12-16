Sizing a charge pump
====================

*How does the sizer turn a charge pump spec into two current sources and two
switches, and how does it predict the pump's currents without a simulator?*

This page explains :mod:`circuitgenome.sizer.charge_pump`, planned in issue
#505.  Its entry point,
:func:`~circuitgenome.sizer.charge_pump.sizer.size_charge_pump`, sizes a
charge pump that ``synthesize(circuit_type="charge_pump")`` built
(:ref:`synthesizer-charge-pump`) to a
:class:`~circuitgenome.sizer.charge_pump.models.ChargePumpSpec`.

----

What the charge pump does
-------------------------

Picture a tank with a fill valve and a drain valve, each letting through the
same steady flow.  Open the fill valve for a moment and the level rises by a
set amount; open the drain valve for the same moment and it falls back by
that amount.  The **charge pump** is that pair of valves for electric charge:
the tank is the capacitor on its output, the flow is the **pump current**
``icp``, and the two logic inputs UP and DOWN open the valves.  A
phase-locked loop steers its oscillator with the level of that tank.

Three things make a pump a good one:

- **The current is the one asked for**, whichever way it flows.
- **The up and the down current are equal** wherever the output sits.  When
  both valves are open at once the level should not move; any difference
  between the two flows moves it.
- **A short pulse delivers its share**: the pump current times the pulse's
  length, no more and no less.

The spec and the metrics
------------------------

.. autoclass:: circuitgenome.sizer.charge_pump.models.ChargePumpSpec
   :no-index:

Every metric is a ceiling:

.. list-table::
   :header-rows: 1
   :widths: 26 54 20

   * - Metric
     - What it is
     - Predicted
   * - ``current_error``
     - how far the up or the down current sits from ``icp`` with the output
       mid-range, as a fraction of ``icp``
     - yes
   * - ``current_mismatch``
     - the largest difference between the two currents anywhere in the
       output range, as a fraction of ``icp``
     - yes
   * - ``pulse_charge_error``
     - how far the charge of one UP or one DOWN pulse sits from
       ``icp · t_pulse``, as a fraction of it
     - no
   * - ``net_charge_c``
     - what the output is left with after UP and DOWN pulse together
     - no
   * - ``power_w``
     - the supply's power with both switches off
     - yes

The mismatch is read over the whole output range, so it is also the measure
of how flat each current stays and of how far the range can reach: a plain
mirror's current tilts with the output voltage, and a current source pushed
too near its rail sags.

The two pulse metrics are **measured only**.  The sizer does not predict
them, see `What is left out`_.

Step 1: the current sources
---------------------------

Each branch copies the reference current ``ibias`` with a current mirror.
Every mirror device of one type is a multiple of one **unit device**, which
carries ``ibias``: the devices on the reference side are one unit, and a
branch's output device, with its cascode when it has one, is ``icp / ibias``
units.  Devices built from the same unit run at the same current per width,
which is what makes a mirror copy.

The unit's length and its gm/Id are the ones the technology gives any
current source.  On GF180 that is a gm/Id of 10 per volt, where a device
needs 0.15 V (PMOS) or 0.17 V (NMOS) across it to stay saturated.

**The output range can ask for less.**  The up branch hangs from ``vdd``,
so when the output is at ``vout_max`` everything in that branch must fit in
``vdd − vout_max``; the down branch must fit in ``vout_min``.  What must fit
is the switch's drop, one saturation voltage per stacked device (one for a
mirror, two with a cascode), and a margin:

.. literalinclude:: ../../circuitgenome/sizer/charge_pump/sizer.py
   :pyobject: unit_geometry

When the saturation voltages do not fit, the unit moves to a higher gm/Id,
where a device saturates at a lower voltage and is wider for the same
current.

.. admonition:: Example

   A 3.3 V pump must work from 0.5 V to 2.8 V, so each branch has 0.5 V.
   Less 0.05 V for the switch and 0.05 V of margin leaves 0.4 V: 0.2 V for
   each of two stacked devices, which the technology's own gm/Id meets.
   Narrow the room to 0.3 V and two stacked devices get 0.1 V each: the unit
   moves to a gm/Id of 14.5 (PMOS) or 16 (NMOS).  At 0.15 V no gm/Id on the
   table fits a cascode, and the pump is not sized.

Step 2: the switches
--------------------

A switch is the shortest device the technology has, turned fully on.  It
behaves as a small resistor, and its width is chosen so that it drops
:data:`~circuitgenome.sizer.charge_pump.sizer.SWITCH_DROP_V` while it carries
``icp``, read from the I–V table:

.. literalinclude:: ../../circuitgenome/sizer/charge_pump/sizer.py
   :pyobject: switch_width

A narrower switch would drop more and eat into the headroom; a wider one
moves more charge each time it turns.  For a 50 µA pump on GF180 that is a
4.48 µm PMOS switch and a 1.6 µm NMOS switch.

**A source-switched branch has a copy of its switch** under the reference
device (:ref:`synthesizer-charge-pump`).  The copy carries ``ibias`` where
the switch carries ``icp``, so it is made that many times narrower and the
two drop the same.  The copy is never narrower than
:data:`~circuitgenome.sizer.charge_pump.sizer.COPY_MIN_W_UM`; the switch is
widened instead to keep the ratio.  The tables hold one current per µm of
width, which a much narrower device does not follow: with the copy at 0.32 µm
the down current read 5 % off in ngspice.  A 50 µA pump from a 10 µA
reference so gets a 1 µm copy and a 5 µm switch in each branch.

Step 3: the bias generator
--------------------------

The pump takes its two reference currents from the same constructed bias
generator an op-amp has (:ref:`synthesizer-charge-pump`).  Its mirror
devices are one unit each.  Its **level devices**, the ones that set a
cascode's gate voltage, are tuned by the op-amp sizer's own pass for that
generator
(:func:`~circuitgenome.sizer.opamp.gmid.size.bias_levels.tune_bias_levels`),
unchanged.

Step 4: reading the currents, and the trim
------------------------------------------

A mirror's copy is not exact.  The output device has more voltage across it
than the reference device, and passes a few percent more; the bias
generator's own mirrors add their share.  Sized by ratio alone, the eight
GF180 pumps are predicted 2 to 5 % off the pump current.

The sizer reads what the sized pump actually delivers.
:class:`~circuitgenome.sizer.charge_pump.held_pump.HeldPump` hands the whole
circuit to the time-stepping network
(:class:`~circuitgenome.sizer.network.transient.Network`), holds the supply,
the two logic inputs and the output, and lets every other node settle
(:meth:`~circuitgenome.sizer.network.transient.Network.settle`).  Each
transistor then carries the current the I–V table gives it at its own gate
and drain voltages.  The network knows only voltages, so the ``ibias`` net is
held at the gate voltage the reference device needs to carry ``ibias``, read
from the same table.

.. literalinclude:: ../../circuitgenome/sizer/charge_pump/held_pump.py
   :pyobject: HeldPump._at_rest

**The trim.**  Each branch's output device is then made narrower or wider
by the ratio its current missed ``icp`` by, and the pump is read again,
:data:`~circuitgenome.sizer.charge_pump.sizer.TRIM_ROUNDS` times.  After it
the predicted current error is under 1 %.

**The metrics** come from the last reading: the two currents at
:data:`~circuitgenome.sizer.charge_pump.held_pump.OUTPUT_LEVELS` output
voltages from ``vout_min`` to ``vout_max``, and the supply current with both
switches off.

.. literalinclude:: ../../circuitgenome/sizer/charge_pump/held_pump.py
   :pyobject: current_mismatch

The power is the bias generator's alone, since no current flows through a
branch whose switch is off: five paths of ``ibias`` each, and one more for
each cascode's gate level.

How well it predicts
--------------------

Against ngspice on the eight GF180 pumps, sized for 50 µA from 10 µA over
0.5 V to 2.8 V:

- every pump's two currents measure within 2.5 % of the pump current.  The
  prediction says under 1 %; the difference is how closely the table follows
  the simulator's device model;
- the up/down mismatch is predicted within 2 points of the measured one;
- the power is predicted within 1 %.

What is left out
----------------

- **The pulse charges.**  When a switch turns, charge that was parked on
  the pump's inner nodes moves: a drain-switched branch dumps the charge of
  the node between its source and its switch into the output, and a
  source-switched branch's output device is slow to come on while its gate
  recovers from the jolt.  At a 10 ns pulse these add or remove tens of
  percent of the pulse's charge.  The time-stepping network cannot read them
  yet: it has no capacitance between a gate and a drain, and it keeps a
  gate's whole capacitance on the source even when the device is off.  The
  two pulse metrics are therefore measured in ngspice
  (:func:`~circuitgenome.sizer.charge_pump.verify.simulate_charge_pump`) and
  never predicted.
- **Device mismatch.**  Two devices drawn alike differ a little, and so do
  the two currents.  The mismatch metric here is the systematic part only.
- **Narrow and very wide devices.**  A range that leaves a cascode 0.2 V
  sends the unit to the weak end of the table, where it is hundreds of µm
  wide.  The sizer builds it from fingers and does not question it.
