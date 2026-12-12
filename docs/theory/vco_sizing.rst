Sizing a current-starved ring VCO
=================================

*How does the sizer turn a VCO spec into transistor sizes, and how does it
predict the oscillation frequency without a simulator?*

This page explains :mod:`circuitgenome.sizer.vco`, planned in issues #420,
#430, #431 and #432.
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
- **Jitter.**  On an 18.2 fF node at 92.5 µA the rail's ``kT/C`` alone is
  94 fs.  The starving NMOS, at 3.0 V on its gate, has a noise conductance of
  35 µS, which multiplies the variance by 2.2: a falling edge jitters by
  140 fs.  The PMOS starving device mirrors the same current at a gm/Id of
  6, a noise conductance of 382 µS and a factor of 14.6: a rising edge
  jitters by 359 fs.  Three nodes' six edges add to **670 fs**, 3.4 parts in
  ten thousand of the period, and to **−102.2 dBc/Hz** at 1 MHz.

The 5-stage ring of the same cells gets the same three predictions.  ngspice
measures it at 165 MHz/V, a linearity of 0.73 and 94 MHz per volt of supply.
Its predicted jitter and phase noise are the 3-stage ring's too, since its
five nodes hold the same capacitance between them.  Under the bench's
injected noise it shows about 885 fs of period jitter, 1.32 times the
prediction, at its measured 335 MHz: 3.0 parts in ten thousand of its
period, against the predicted 3.4.  Its phase noise is −105.3 dBc/Hz.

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

The model reads the frequency far closer than the current-starved ring's
does, so the design margin is
:data:`~circuitgenome.sizer.vco.sizer.DIFF_F_MARGIN` (20 %) rather than
70 %.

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
current-starved ring's 94 MHz/V.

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
- **The jitter in seconds**, which follows the frequency.  The model reads
  the frequency high, so the period, and with it the jitter in seconds, low.
  As a fraction of the period it is much closer; the prediction-error page
  reports both.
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
