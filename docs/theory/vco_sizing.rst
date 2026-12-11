Sizing a current-starved ring VCO
=================================

*How does the sizer turn a VCO spec into transistor sizes, and how does it
predict the oscillation frequency without a simulator?*

This page explains :mod:`circuitgenome.sizer.vco`, planned in issues #420
and #431.
Its entry point, :func:`~circuitgenome.sizer.vco.sizer.size_vco`, sizes a ring
that ``synthesize(circuit_type="vco")`` built (:ref:`synthesizer-vco`) to a
:class:`~circuitgenome.sizer.vco.models.VcoSpec`.

----

What a current-starved ring does
--------------------------------

A ring of an odd number of inverters has no resting state: each stage flips
the next, and the last flips the first.  Each ring node swings rail to rail,
and how fast it swings sets the frequency.  In a **current-starved** ring,
"starving" transistors between each inverter and the rails limit the current
it can draw, and the control voltage ``vctrl`` sets that limit.

In plumbing terms: a loop of tanks, each filled and emptied in turn, with a
valve on every drain that ``vctrl`` opens.  Open the valves further and the
tanks empty faster, so the loop cycles faster.

``vctrl`` gates every NMOS starving device directly.  On a ring starved on
both rails, a bias branch turns the same current into ``vbp``, the gate level
of the PMOS starving devices.  On a ring starved on the NMOS side only, the
inverters pull up through their own PMOS.

----

The frequency and the power
---------------------------

:mod:`~circuitgenome.sizer.vco.ring` takes a stage to switch once its output
has moved half the supply.  Ring node ``k``, with capacitance ``C_k``, charges
through ``vdd/2`` at the pull-up current and discharges through it at the
pull-down current, and one period holds one rising and one falling edge on
every node:

    ``T = Σ_k C_k·(vdd/2)·(1/I_fall + 1/I_rise)``,  ``f = 1/T``.

This is issue #393's ``f ≈ 1/(2·N·t_d)`` with ``t_d = C·vdd/(2·I)``, kept
per node and per edge.  The node that drives the output inverter carries its
gates too, and on an NMOS-only ring the pull-up is the inverter PMOS's
on-current rather than the starving current.

A node's capacitance is its two inverter devices' drains (``cdb``) and the
next stage's gates (``cgs``): the inverters switch rail to rail, so their
gate capacitance is read from the oxide, not the gm/Id table.

Each period charges every ring node and the load once from ``vdd``, and the
bias branch draws its current throughout:

    ``P = f·vdd²·(Σ_k C_k + cl) + vdd·I_bias``.

----

Sizing
------

The sizer targets the frequency at ``vctrl_max``,
``f_high_min_hz·(1 +`` :data:`~circuitgenome.sizer.vco.sizer.F_MARGIN` ``)``,
and reads the frequency at ``vctrl_min`` from the same devices.  The margin is
a design margin of 70 %: the model reads the frequency high, and on GF180
rings measure 0.6–0.8 times the prediction (the prediction-error page's
"VCOs" section, #423).  Sizing that far above the bound lands the measured
frequency on it; a better model would let the margin shrink.  Currents come
from the I–V table (:mod:`~circuitgenome.sizer.devices.iv_table`), at the
device's gate voltage with half the supply across it: the gm/Id table stops
near 1 V of ``Vgs``, and ``vctrl`` reaches 3 V.

- **Inverters.**  Minimum length; each carries
  :data:`~circuitgenome.sizer.vco.sizer.INVERTER_RATIO` times the starving
  current when fully on, so the starving device, not the inverter, sets the
  current.
- **Starving NMOS.**  At the starving length, as wide as passes the ring's
  current at ``Vgs = vctrl_max``.  The current and the inverters' sizes depend
  on each other, so they settle by a short fixed point.
- **A slow target at a high supply.**  When even the narrowest starving
  device passes more current than the target needs, it stays at the
  narrowest width and the inverters are widened instead.  Their gates load
  the ring until it slows to the target.  On GF180 at 3.3 V this is the usual
  case below a few hundred MHz: a 0.22 µm device passes about 92 µA at 3 V.
- **Bias mirror.**  On a ring starved on both rails, the bias branch's NMOS
  copies the starving NMOS, and its PMOS diode, at gm/Id
  :data:`~circuitgenome.sizer.vco.sizer.MIRROR_GM_ID`, sets ``vbp`` for PMOS
  starving devices of the same size: a 1:1 mirror.
- **Output inverter.**  Swings ``cl`` through half the supply in
  :data:`~circuitgenome.sizer.vco.sizer.BUFFER_SHARE` of a half-period.
- **Starving length.**  When the frequency at ``vctrl_min`` is above
  ``f_low_max_hz``, the sizer lengthens the starving devices: a longer channel
  has a higher threshold, so the current falls further between the two
  control voltages.  It takes the shortest length on the I–V table's axis
  that keeps ``f_low`` under its ceiling; if none does, it raises
  ``ValueError``.

**Rejected before SPICE.**  When ``vctrl_min`` is not at least
:data:`~circuitgenome.sizer.vco.sizer.VTH_MARGIN` above the starving device's
threshold, the ring would not oscillate there, and the sizing comes back
``bias_feasible = False``.

----

The tuning curve and the supply
-------------------------------

The two frequencies above are the ends of the **tuning curve**, the frequency
against ``vctrl``.  A circuit that steers the VCO, a phase-locked loop for
one, also needs to know the curve's shape, and how much the supply disturbs
it.  Three metrics say so (:mod:`~circuitgenome.sizer.vco.ring`), each with a
spec bound:

- **Tuning gain** ``K_VCO``: how many hertz the ring speeds up per volt of
  ``vctrl``.  The curve is read at
  :data:`~circuitgenome.sizer.vco.ring.TUNING_POINTS` control voltages, evenly
  spaced over the range, and ``K_VCO`` is its steepest slope between
  neighbouring points (``kvco_max_hz_per_v``).
- **Tuning linearity**: the shallowest of those slopes over the steepest, so
  1 is a straight line (``kvco_linearity_min``).  A loop designed for one
  ``K_VCO`` behaves differently wherever the curve bends.
- **Supply sensitivity**: how far the frequency at ``vctrl_max`` moves per
  volt of ``vdd``, read 5 % below and above the supply
  (``supply_pushing_max_hz_per_v``).  Ripple on the supply becomes wobble in
  the frequency in that proportion.

The sizer predicts all three from the frequency model, read at each of those
control voltages and supplies with the devices it sized
(:func:`~circuitgenome.sizer.vco.sizer.size_vco`).  It does not size to
their bounds; they are judged like the power bound.

The model has a simple reading of the supply.  Every node swings half the
supply on a current that hardly changes with it, so a period lasts in
proportion to ``vdd`` and the frequency falls by about ``f/vdd`` per volt.

----

Measuring it in ngspice
-----------------------

:func:`~circuitgenome.sizer.vco.verify.simulate_vco` runs one transient at
each end of the control range, with ``vctrl`` from an ideal source and ``cl``
on the output.  The ring is kicked: ring node ``net_n1`` starts at 0 V
(``.ic``, ``uic``), so it is off balance from the first instant.  A run lasts
:data:`~circuitgenome.sizer.vco.verify.PREDICTED_CYCLES` periods of the
predicted frequency and is read over its last two thirds, after start-up.

- **Frequency** is the number of whole periods between the output's first and
  last rising crossing of ``vdd/2`` in that window, over the time between them.
- **Power at vctrl_max** is the supply current averaged over those whole
  periods, times ``vdd``.
- **Oscillation.**  The output must cross ``vdd/2`` at least
  :data:`~circuitgenome.sizer.vco.verify.MIN_CYCLES` times and come within 10 %
  of both rails.  The control voltages where it does not, a stalled ring or a
  partial swing, are listed in ``not_oscillating``.

The tuning gain, the linearity and the supply sensitivity take more runs, so
the bench makes them only when the spec bounds what they measure:

- **Tuning gain and linearity** add one run at each of the seven control
  voltages between the ends.  Each run's length follows the frequency
  predicted there, taken on the straight line between the predicted ends.  A
  control voltage inside the range at which the ring does not oscillate rail
  to rail joins ``not_oscillating``.
- **Supply sensitivity** adds two runs at ``vctrl_max``, with the supply 5 %
  below and 5 % above ``vdd``.

----

A worked example
----------------

The 3-stage ring starved on both rails, on GF180 at 3.3 V, ``vctrl`` from
1.0 V to 3.0 V, 10 fF of load, to reach 300 MHz at 3.0 V and stay under 50 MHz
at 1.0 V:

- **Target.**  300 MHz with the 70 % design margin: 510 MHz.
- **Current.**  A minimum-width (0.22 µm) starving NMOS at 0.28 µm passes
  92.5 µA at 3.0 V: more than a minimum-size ring needs for 510 MHz.  So the
  starving devices stay at 0.22 µm and the inverters are widened to an NMOS
  of 4.76 µm and a PMOS of 10.49 µm.  Each ring node is then about 18 fF
  (54.9 fF in all).
- **Frequencies.**  510 MHz at 3.0 V, on target.  At 1.0 V the same starving
  device passes 8.1 µA, so 44.6 MHz, under the 50 MHz ceiling at the shortest
  length.
- **Power.**  666 µW at 3.0 V: 361 µW switching the nodes and the load, and
  305 µW in the bias branch, which carries the full starving current.
- **Tuning curve.**  The curve climbs 233 MHz per volt on average and
  **244 MHz/V** at its steepest, with a linearity of **0.80**: it is
  shallowest at the low end, where the starving device is only just on.
- **Supply.**  ``f/vdd`` is 155 MHz/V; the model, which also sees the
  starving current rise a little with the supply, predicts **138 MHz/V**.

The 5-stage ring of the same cells gets the same three predictions.  ngspice
measures it at 165 MHz/V, a linearity of 0.73 and 94 MHz per volt of supply.

----

What it does not model yet
--------------------------

- **The inverter in series.**  A falling edge's current flows through the
  inverter's NMOS and the starving NMOS in series; the model takes the
  starving device's current alone, at half the supply across it.
- **Partial swing.**  The model assumes every node swings rail to rail.  On
  an NMOS-only ring whose inverters were widened to slow it, the strong PMOS
  pull-ups can turn a node back up before the starved pull-down has brought it
  low, and the ring oscillates over part of the supply only.  Then the output
  inverter may never switch.  The bench reports it: the 3-stage NMOS-only ring
  sized to this page's example does not oscillate rail to rail at either end
  of the control range.
- **The frequency itself**, which it reads high (0.6–0.8 times the measured
  value on GF180).  The design margin covers it for now.
- **The supply's effect on the inverters.**  The supply sensitivity the
  model reads is the starving device's alone.  In the circuit the inverter in
  series conducts harder as the supply rises, which works against it; the
  prediction-error page reports how far apart they are.
- **Phase noise and jitter** (#430).

The prediction-error page (#423) will measure how far these models are from
ngspice across every VCO.
