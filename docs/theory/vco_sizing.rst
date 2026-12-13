Sizing a current-starved ring VCO
=================================

*How does the sizer turn a VCO spec into transistor sizes, and how does it
predict the oscillation frequency without a simulator?*

This page explains :mod:`circuitgenome.sizer.vco`, planned in issues #420,
#430, #431, #432 and #459.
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

The sizer reads them in two steps: a closed form the sizing rules can be
turned around, and then the sized ring followed step by step.

**The closed form** (:mod:`~circuitgenome.sizer.vco.ring`) takes a stage to
switch once its output has moved half the supply.  Ring node ``k``, with
capacitance ``C_k``, charges through ``vdd/2`` at the pull-up current and
discharges through it at the pull-down current, and one period holds one
rising and one falling edge on every node:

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

**What the closed form misses.**  It has a stage switch the moment its input
crosses half the supply, on one constant current.  A current-starved stage
does not.  Its inverter and its starving device are in series, on both
sides.  While the stage's input is somewhere between the rails, the
inverter's NMOS and PMOS both conduct, so both branches pass current and the
output only moves on the difference between them.  The pull-down gets its
full starving current to itself only once the input has come within about a
threshold of the supply.  So every edge starts late and slowly, and the ring
runs at about two thirds of the closed form's frequency.  In plumbing terms:
the tank's drain valve is open, but for the first part of the edge the fill
valve has not shut yet.

**The followed ring** (:mod:`~circuitgenome.sizer.vco.oscillation`) reads
the frequency the ring really runs at.  It keeps the voltage of every node
and moves time forward in small steps
(:mod:`~circuitgenome.sizer.network.transient`), 200 to a period.  In each
step every transistor passes the current the I–V table gives it at its
present gate and drain voltages, and each node's voltage moves by the charge
it received over its capacitance.  The ring starts with its nodes
alternately at the two rails, and is followed until its output has crossed
half the supply six times; the last three periods are read.

- **Frequency**: three periods over the time they took.
- **Power**: the supply's current averaged over those three periods, times
  ``vdd``.  It includes the current that flows straight through a stage
  while both its branches conduct, which the closed form leaves out.
- **Swing**: the output must come within
  :data:`~circuitgenome.sizer.vco.oscillation.SWING_BAND` of both rails.  A
  ring that does not has no frequency.  The model reads a fast ring's swing
  up to 0.4 V short of ngspice's, so it asks for less than the bench's 10 %:
  it only has to tell a ring that stays far from a rail.

----

Sizing
------

The sizer targets the frequency at ``vctrl_max``,
``f_high_min_hz·(1 +`` :data:`~circuitgenome.sizer.vco.sizer.F_MARGIN` ``)``,
and reads the frequency at ``vctrl_min`` from the same devices.  The margin is
a design margin of 20 %: the followed ring reads the frequency 1–15 % above
ngspice on GF180 (the prediction-error page's "VCOs" section), because it
leaves out the capacitance between a gate and a drain.

The rules below size the devices from the closed form, which can be turned
around: it says what current a set of node capacitances needs for a
frequency.  The sized ring is then followed, and the frequency the rules aim
the closed form at is moved by as much as the followed frequency is off the
target, until it lands within 1 % of it
(:data:`~circuitgenome.sizer.vco.sizer.F_TOLERANCE`).  Two or three rounds
do.  Currents come from the I–V table
(:mod:`~circuitgenome.sizer.devices.iv_table`), at the device's gate voltage
with half the supply across it: the gm/Id table stops near 1 V of ``Vgs``,
and ``vctrl`` reaches 3 V.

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
  ``ValueError``.  A length at which the followed ring does not swing rail
  to rail somewhere in the control range is passed over, and a ring that
  swings at none of them is a ``ValueError`` too.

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

The sizer predicts all three from the followed ring, at each of those
control voltages and supplies with the devices it sized
(:func:`~circuitgenome.sizer.vco.sizer.size_vco`).  It does not size to
their bounds; they are judged like the power bound.

How the supply moves the frequency depends on the pull-up.  On a ring
starved on both rails every node has further to swing at a higher supply, on
currents that hardly change with it, so the ring slows by about ``f/vdd``
per volt.  On an NMOS-only ring the pull-up is the inverters' own PMOS,
which conducts harder as the supply rises and makes up most of that.

----

.. _vco-jitter:

Jitter and phase noise
----------------------

A clock should tick evenly.  A ring's ticks are not quite even: the electrons
in its transistors move at random, so every edge arrives a little early or
late.  **Period jitter** is how far one period's length wanders from the
next, as a standard deviation (``period_jitter_max_s``).  **Phase noise** is
the same wander seen on a spectrum analyser: the power beside the carrier,
in dBc/Hz at an offset from it (``phase_noise_max_dbc_hz`` at
``phase_noise_offset_hz``).  Both are read at ``vctrl_max``.

Think of filling a bucket from a tap and shouting when the water reaches a
line.  The tap sputters, so the level at any instant is a little off, and
the shout comes a little early or late.  A fuller flow reaches the line on a
steeper climb, so the same sputter costs less time.

The model follows one edge (:func:`~circuitgenome.sizer.vco.ring.edge_jitter_variance`).
A node of capacitance ``C`` moves at the slope ``I/C``, so a voltage error
``σ_v`` on it when it crosses ``vdd/2`` is a timing error ``σ_v·C/I``.  Two
things put noise on the node:

- **The rail it starts from** leaves ``kT/C`` of voltage variance on it.
- **The device that sets the current** adds a noise current of density
  ``4kT·g_n``, with ``g_n = γ·gm + gds`` its noise conductance, integrated
  for the edge's ``C·(vdd/2)/I``.

Together:

.. math::

   \sigma_t^2 = \frac{kT \, C}{I^2}
       \left(1 + \frac{g_n}{I} \, v_{dd}\right)

The second term is why a device biased for a lot of ``gm`` per ampere is a
noisy way to set a current.  The edges are independent, and a period holds
a rising and a falling one on every node, so the period jitter is the root
of their sum (:func:`~circuitgenome.sizer.vco.ring.period_jitter`).

That is the jitter of the closed form's ring, which runs faster than the
real one.  An edge that takes longer gathers noise for longer, so the sizer
keeps the closed form's jitter as a share of the closed form's own period,
and reports that share of the followed ring's period.

White noise on every period makes the phase wander as a random walk, which
reads as phase noise falling 20 dB per decade of offset ``Δf``
(:func:`~circuitgenome.sizer.vco.ring.phase_noise`):

.. math::

   L(\Delta f) = \frac{\sigma_T^2 \, f^3}{\Delta f^2}

The sizer does not size to either bound; they are judged like the power
bound.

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
- **Period jitter and phase noise** add four runs at ``vctrl_max``.  ngspice
  does not simulate device noise in a transient, so the bench adds it.  A
  noiseless run of :data:`~circuitgenome.sizer.vco.verify.JITTER_CYCLES`
  predicted periods reads every transistor's ``gm`` and ``gds`` at each
  instant.  Three more runs from the same start each have, across every
  transistor, a current source of white Gaussian noise of density
  ``4kT·(γ·gm + gds)``, a different realisation in each run.  The jitter is
  the standard deviation of the periods in the three read windows, about a
  hundred periods, less the small scatter the noiseless run's periods show,
  which is the solver's own.  The phase noise follows from that jitter and
  the measured frequency.  The bench and the model share ``γ`` and the
  ``4kT·g`` law, so the comparison checks how the model turns a device's
  noise into an edge's timing, not the law itself.

----

A worked example
----------------

The 3-stage ring starved on both rails, on GF180 at 3.3 V, ``vctrl`` from
1.0 V to 3.0 V, 10 fF of load, to reach 300 MHz at 3.0 V and stay under 50 MHz
at 1.0 V:

- **Target.**  300 MHz with the 20 % design margin: 360 MHz.
- **Current.**  A minimum-width (0.22 µm) starving NMOS at 0.28 µm passes
  92.5 µA at 3.0 V: more than a minimum-size ring needs.  So the starving
  devices stay at 0.22 µm and the inverters are widened to an NMOS of
  4.885 µm and a PMOS of 10.775 µm.  Each ring node is then about 19 fF
  (56.4 fF in all).
- **Frequencies.**  The closed form reads this ring at 497 MHz.  Followed, it
  runs at **359 MHz**, 0.72 times that and within 1 % of the target.  At
  1.0 V the same starving device passes 8.1 µA, and the followed ring runs at
  **27.1 MHz**, under the 50 MHz ceiling at the shortest length; the closed
  form reads 43.4 MHz there.
- **Power.**  **764 µW** at 3.0 V: 305 µW in the bias branch, which carries
  the full starving current, about 260 µW charging the nodes and the load
  359 million times a second, and the rest, about 200 µW, straight through
  the stages while both their branches conduct.
- **Tuning curve.**  The curve climbs 166 MHz per volt on average and
  **185 MHz/V** at its steepest, with a linearity of **0.64**: it is
  shallowest at the low end, where the starving device is only just on.
- **Supply.**  ``f/vdd`` is 109 MHz/V; the followed ring moves
  **134 MHz/V**.
- **Jitter.**  On an 18.7 fF node at 92.5 µA the rail's ``kT/C`` alone is
  95 fs.  The starving NMOS, at 3.0 V on its gate, has a noise conductance of
  35 µS, which multiplies the variance by 2.2: a falling edge jitters by
  142 fs.  The PMOS starving device mirrors the same current at a gm/Id of
  6, a noise conductance of 382 µS and a factor of 14.6: a rising edge
  jitters by 364 fs.  Three nodes' six edges add to 679 fs, 3.4 parts in ten
  thousand of the closed form's period.  That share of the followed period
  is **940 fs**, and **−103.9 dBc/Hz** at 1 MHz.

The 5-stage ring of the same cells is predicted at 359 MHz and 28.9 MHz,
754 µW, 180 MHz/V with a linearity of 0.71, and 101 MHz per volt of supply.
ngspice measures 350 MHz and 32.5 MHz, 962 µW, 172 MHz/V with a linearity of
0.73, and 96 MHz per volt of supply.  Under the bench's injected noise it
shows about 903 fs of period jitter against a predicted 971 fs, and
−104.6 dBc/Hz against −103.6.

----

.. _vco-differential:

The differential ring
---------------------

A current-starved ring's frequency moves with its supply: every node swings
the whole supply, so a higher supply means a longer swing and a slower ring.
A circuit that wants a steady clock from a noisy supply uses a
**differential ring** instead (``ring_vco_diff_3``, ``ring_vco_diff_4``).

Each stage is a differential pair on a tail current ``I``, and each of its
two outputs has a **symmetric load**: a diode-connected PMOS in parallel
with a PMOS gated by a bias level.  The two together behave much like a
resistor.  When the pair has steered the whole tail current to one side,
that side's load drops the swing ``V_sw`` and the other output rests at
``vdd``.  So the outputs swing over ``V_sw`` just under the supply, not over
the whole of it.

In plumbing terms: a single-ended stage fills and empties a tank between two
fixed marks, floor and ceiling, so raising the ceiling makes every fill
longer.  A differential stage only tops a tank up and down by a fixed depth
below the ceiling, whatever height the ceiling is at.

**The bias.**  ``vctrl`` gates every tail device, so it sets ``I``.  The
bottom of the swing is set by a **replica**: half a stage with its input
held on and its load diode-connected.  It carries the same ``I``, so its
output sits at exactly the level a stage's output falls to, and it hands
that level to every load as its gate bias.  More ``vctrl`` means more
current and a little more swing; the current wins, and the ring speeds up.

**The model** (:mod:`~circuitgenome.sizer.vco.differential`).  The load
looks like ``R = V_sw / I``, and a stage switches as a resistor charges a
capacitor: its output crosses half the swing ``ln 2·R·C`` after its input.
One period sends every stage through both directions:

.. math::

   T = 2 \sum_k \ln 2 \cdot C_k \, \frac{V_{sw}}{I}, \qquad f = \frac{1}{T}

The supply appears nowhere in it: ``I`` is set against ground and ``V_sw``
is counted down from ``vdd``.  The model's supply sensitivity is only what
the tail device's current gains from more voltage across it.

A differential stage does not invert (its ``outp`` follows its ``inp``), so
the last stage's outputs are crossed on their way back to the first.  That
crossing is the ring's one inversion, which is why a ring of four stages
oscillates too.

**The rules** (:func:`~circuitgenome.sizer.vco.sizer.size_vco`), under the
same search over the tail devices' length:

- the tail NMOS passes ``I`` at ``vctrl_max``;
- each of a load's two PMOS passes ``I/2`` at a gate-source voltage of
  :data:`~circuitgenome.sizer.vco.sizer.DIFF_SWING_V` (1 V), which is then
  the swing;
- the input devices carry ``I`` at half that swing above their threshold,
  so the swing steers the whole tail current.  When even the narrowest tail
  device passes more than the target needs, they are widened instead,
  loading the ring until it slows to the target;
- the replica copies a stage's tail, input and load devices;
- the output buffer turns the small swing into a rail-to-rail output.  Each
  ring output gates a PMOS from ``vdd``, which the bottom of the swing turns
  on and ``vdd`` turns off; one drives an internal node directly, the other
  through an NMOS mirror, and an inverter follows.  The input devices are
  sized to move that node through the supply in
  :data:`~circuitgenome.sizer.vco.sizer.BUFFER_INPUT_SHARE` (a tenth) of a
  half-period.

The model reads the frequency closely enough to size from as it is, without
following the ring, with a design margin of
:data:`~circuitgenome.sizer.vco.sizer.DIFF_F_MARGIN` (20 %).

**Jitter.**  A node's noise is a resistor-loaded capacitor's, and the
differential signal crosses zero at the slope ``I/C``, so one switching's
timing variance is twice the single-ended edge's with the swing in place of
the supply.  The noise current comes from the tail and, mostly, from the
input pair: while a stage switches, its two input devices share the tail
current and amplify, and being wide they have a lot of ``gm`` per ampere.
The output buffer adds jitter of its own on each edge it passes on, which
does not build up from period to period.

**On the benchmark**, the 3-stage differential ring:

- **Target.**  300 MHz with the 20 % margin: 360 MHz.
- **Stage.**  The minimum-width tail (0.22 µm at 0.28 µm) passes 92.5 µA at
  3.0 V.  Each load PMOS is 7.33 µm, for a 1.0 V swing: the load looks like
  10.8 kΩ.  The input devices are widened to 41.1 µm, which puts 61.4 fF on
  each node (62.5 fF on the one the buffer taps), 185 fF in all.
- **Frequencies.**  A stage's delay is 460 ps, so 360 MHz at 3.0 V.  At
  1.0 V the tail passes 8.1 µA and the swing falls to 0.77 V: 40.7 MHz.
- **Power.**  1.29 mW: 915 µW in the three tails, 333 µW in the replica and
  the buffer, and 39 µW switching the load.
- **Tuning curve and supply.**  170 MHz/V at its steepest with a linearity
  of 0.86, and 10 MHz per volt of supply.
- **Jitter.**  The stage's noise conductance is 1102 µS, which multiplies
  the load's own noise by 12.9.  The ring's jitter is 2.15 ps and the
  buffer's 1.51 ps, together **2.63 ps**, or −94.9 dBc/Hz at 1 MHz.

ngspice measures 370 MHz and 48 MHz at the two ends, 1.03 times the
predicted top, with 1.64 mW, 167 MHz/V and a linearity of 0.92.  The supply
moves it 30.5 MHz per volt: three times the prediction, and a third of the
current-starved ring's 96 MHz/V.

----

.. _vco-sky130:

On sky130
---------

The same sizer runs on SkyWater's 130 nm process, at its 1.8 V core devices
(``load_tech("sky130")``).  It needs two things the gm/Id table does not
hold:

- **The I–V table**, ``models/sky130_iv.npz``, from
  ``scripts/extract_tech.py --iv --node sky130``: the current of a device at
  every gate and drain voltage, which the followed ring steps through.
- **The drain junction capacitance**, ``cdb`` in the tech file: 0.140 fF per
  µm of width for the NMOS and 0.152 fF/µm for the PMOS, read from ngspice
  at half the supply.  Without it the followed ring sees no junction
  capacitance on the ring nodes and reads the top frequency 20–27 % high.

The benchmark, ``examples/vco_specs/spec_sky130.yaml``, is GF180's scaled to
1.8 V: ``vctrl`` from 0.8 V to 1.8 V, 10 fF of load, at least 500 MHz at
1.8 V and at most 100 MHz at 0.8 V, under 1 mW.  The control range starts
about 0.25 V above the starving device's threshold, as GF180's does.  Each
ring is sized to the followed ring's 600 MHz, the target plus the 20 %
design margin, and ngspice measures:

.. list-table::
   :header-rows: 1
   :widths: 34 16 16 34

   * - Ring
     - Top frequency
     - Measured ÷ predicted
     - Outcome
   * - 3-stage, both rails
     - 523 MHz
     - 0.87
     - phase noise −97.9 dBc/Hz, over the −100 bound
   * - 3-stage, NMOS only
     - —
     - —
     - does not swing rail to rail
   * - 5-stage, both rails
     - 521 MHz
     - 0.87
     - **meets the spec**
   * - 5-stage, NMOS only
     - 496 MHz
     - 0.83
     - top frequency 1 % short
   * - 3-stage differential
     - 509 MHz
     - 0.85
     - power, tuning gain, supply and phase noise
   * - 4-stage differential
     - 374 MHz
     - 0.62
     - top frequency, power, supply and phase noise

So the benchmark accepts 1 of the 6, as on GF180.  The 5-stage ring starved
on both rails draws 572 µW against a predicted 600 µW, tunes 572 MHz/V at
its steepest with a linearity of 0.58, moves 106 MHz per volt of supply, and
shows −100.4 dBc/Hz at 1 MHz.

The model reads the top frequency higher here than on GF180 (0.97–0.98 of
its prediction on the rings starved on both rails): the 20 % design margin
is nearly spent, and the NMOS-only ring falls just short.  Adding the gates'
overlap capacitances, from source and drain, to the followed ring does not
close the gap: it overshoots, and the re-sized rings then measure 13–17 %
above their prediction.  The power is read within 5 % on the single-ended
rings, where GF180's is read about a fifth low.  The differential rings'
supply sensitivity is read 5–11 times low, against about three times on
GF180.

----

What it does not model yet
--------------------------

- **The capacitance between a gate and a drain.**  The followed ring puts a
  gate's capacitance between gate and source.  It reads the frequency 1–15 %
  above ngspice and the power about a fifth low; the design margin covers
  the frequency.
- **The swing's exact size.**  On an NMOS-only ring the strong PMOS pull-ups
  can turn a node back up before the starved pull-down has brought it low,
  and the output inverter then swings short of a rail.  The followed ring
  shows this, but reads the swing up to 0.4 V off, so it only rules out a
  ring that stays far from a rail: the 3-stage NMOS-only ring, which does
  not size at any length.  The bench still reports a ring the model lets
  through and that swings short of its 10 % band.
- **The edges the jitter model counts.**  The jitter is still the closed
  form's, scaled to the followed period: one constant current per edge.
- **Noise the stages share.**  On a ring starved on both rails, the bias
  branch's noise reaches every PMOS starving device at once, so those edges
  do not jitter independently.  The model has none of the bias branch's
  noise.
- **Noise that is not thermal.**  Neither the model nor the bench has
  flicker noise, which sets the phase noise close to the carrier, or noise
  on the supply and the control voltage.
- **What else the supply reaches in a differential ring.**  The model lets
  the supply in only through the tail device.  In the circuit the loads and
  the replica follow it less than perfectly, and the frequency moves about
  three times as much as predicted.
- **A differential ring's rounded waveforms.**  The model has each stage
  steer its whole tail current.  A fast ring's outputs are closer to sine
  waves, which the output buffer's input devices follow only part of the
  time; its jitter is then well above the model's.

The prediction-error page (#423) will measure how far these models are from
ngspice across every VCO.
