Sizing a StrongARM comparator
=============================

*How does the sizer turn a comparator spec into transistor sizes, and how does
it predict how fast the comparator decides, and how far off its decision can
be, without a simulator?*

This page explains :mod:`circuitgenome.sizer.comparator`, planned in issues
#415, #424, #426, #427, #428 and #459.  Most of it describes the StrongARM;
:ref:`comparator-double-tail` covers the double-tail comparator.  Its entry point,
:func:`~circuitgenome.sizer.comparator.sizer.size_comparator`, sizes a
StrongARM that ``synthesize(circuit_type="comparator")`` built
(:ref:`synthesizer-comparator`) to a
:class:`~circuitgenome.sizer.comparator.models.ComparatorSpec`.

----

What a StrongARM does
---------------------

A clocked comparator answers one question per clock period: is ``inp`` above
``inn``?  A StrongARM answers it in two phases.

- **Reset.**  The clock turns the tail switch off and the reset switches on.
  They pull the latch outputs ``X``/``Y``, and on the four-switch reset the
  input pair's drains ``P``/``Q`` too, back to ``vdd``.
- **Evaluation.**  The clock turns the tail switch on.  The input pair now
  drains the nodes above it, each side at a rate set by its own input, so the
  side with the higher input falls faster.  Once the outputs have fallen far
  enough, the cross-coupled latch turns on and amplifies the small difference
  between them to the rails.

In plumbing terms: two tanks drain through two valves that the inputs hold
slightly differently open.  The latch is a seesaw that, once one tank is
noticeably lower, slams it empty and keeps the other full.

The description here is for an NMOS-input StrongARM.  A PMOS-input one is its
mirror image: the rails swap, and it evaluates while ``clk`` is low.

----

The one quantity to solve for
-----------------------------

A StrongARM has many devices but one quantity worth solving for: ``I_peak``,
the tail current its devices are sized for.  A larger current drains the
nodes faster, but it needs wider devices, and wider devices add capacitance
that must be drained.  The sizer therefore fixes every device by a rule from
``I_peak`` and looks for the **smallest** ``I_peak`` whose sizing is fast
enough.  The smallest one is also the lowest-energy design.

The rules (:mod:`~circuitgenome.sizer.comparator.sizer`):

- **Length.**  Every device sits at the technology's minimum length: a
  comparator has no DC gain to protect, only speed to gain.
- **Input pair.**  gm/Id :data:`~circuitgenome.sizer.comparator.sizer.PAIR_GM_ID`
  (moderate inversion, the op-amp's signal value) at ``I_peak/2`` each, for
  gain per unit of current.  Its ``Vgs`` from the gm/Id table puts the tail
  node at ``vcm − Vgs``.
- **Latch.**  gm/Id :data:`~circuitgenome.sizer.comparator.sizer.LATCH_GM_ID`,
  the table's strongest inversion, at ``I_peak/2``.  How fast the latch
  outputs fall is set by the latch's capacitance per unit of current, which
  is about seven times smaller there than at gm/Id 14.
- **Tail switch.**  Wide enough to pass ``I_peak`` with ``Vgs = vdd`` and the
  tail node's voltage across it.  The gm/Id table does not reach a switch
  driven fully on, so this reads the large-signal I–V table
  (:mod:`~circuitgenome.sizer.devices.iv_table`).
- **Degeneration.**  A degenerated pair's resistors are ``R = 0.5/gm₁``, the
  op-amp's degeneration factor.  ``gm₁`` is the input device's at the current
  the tail switch passes at the width it is built at (see below).
- **Output buffer.**  On-current enough to swing ``cl`` through half the
  supply in a quarter of ``delay_max_s``, and through 90 % of it in a quarter
  of the reset bound
  (:data:`~circuitgenome.sizer.comparator.sizer.BUFFER_SHARE`).
- **Reset switches.**  Just wide enough to meet the reset bound
  (``reset_max_s``, or a tenth of the clock's half-period without one).  A
  switch's own drain adds capacitance to the node it resets, so its width is
  settled by a short fixed point.
- **Offset bound.**  With ``offset_max_v``, the input pair is no narrower
  than its share of the bound allows, whatever the rules above give it
  (:ref:`comparator-offset`).

Widths are rounded up to the grid, so a device sized for a bound still meets
it.

**What the sized comparator really carries.**  A device cannot be narrower
than the technology's minimum width, 0.22 µm on GF180.  At small currents the
rules ask for a far narrower tail switch, so it is built at the minimum
width, and a minimum-width switch driven fully on passes several times the
current it was sized for: about 90 µA for an NMOS one on GF180, whatever
``I_peak`` is below that.  In plumbing terms: the rules size the drain valve
for a trickle, but the smallest valve in the catalogue lets through a stream.
The input pair then runs in stronger inversion than its rule says, and the
nodes drain faster than the rules' current would drain them.

So the sizer does not work the delay out from ``I_peak``.  It reads it from
the sized devices, by following one decision through the clock's edge
(:ref:`comparator-decision`).  ``I_peak`` is the dial that scales the sizing;
the decision says what a sizing does.

**The search**
(:func:`~circuitgenome.sizer.comparator.sizer.size_comparator`).  The delay
does not fall steadily as ``I_peak`` grows.  It stays flat while every device
sits at its minimum width, dips where one device leaves it, and stops falling
once the devices' own capacitance outweighs the load.  The search therefore
walks up the range, 1 µA to 10 mA, in steps of
:data:`~circuitgenome.sizer.comparator.sizer.I_PEAK_SCAN_RATIO`, until a
sizing meets the bounds it sizes to, and then bisects between that current
and the one before it.  The bounds are the delay and, when the spec has one,
the offset.

**Two design margins.**  The delay is sized to
:data:`~circuitgenome.sizer.comparator.sizer.DELAY_MARGIN` of
``delay_max_s``, not all of it: the decision model reads the delay 7–34 %
short of ngspice on the comparator benchmark, 14 % at the median
(:ref:`comparator-not-modelled`), and the margin covers a quarter.  The
offset is sized to
:data:`~circuitgenome.sizer.comparator.sizer.OFFSET_MARGIN` of
``offset_max_v``: the model reads it within 0.85–1.08 times ngspice's on the
benchmark, and ngspice's own figure, the spread of 32 mismatch draws, is
uncertain by about 13 %.

**Rejected before SPICE.**  When the pair's ``Vgs`` leaves the tail switch
less than :data:`~circuitgenome.sizer.comparator.sizer.TAIL_VDS_MIN` (an NMOS
pair whose ``vcm`` is too low, a PMOS pair whose ``vcm`` is too high), the
sizing comes back ``bias_feasible = False``.  When no current up to 10 mA
meets the delay and the offset, the sizer raises ``ValueError``.

----

.. _comparator-decision:

How fast it decides
-------------------

:mod:`~circuitgenome.sizer.comparator.decision` follows one decision of the
sized comparator, step by step.  It keeps the voltage of every node.  In
each 2 ps step it reads, for every transistor, the current the I–V table
gives at that transistor's present gate and drain voltages, adds up what
flows into each node, and moves the node's voltage by that charge over the
node's capacitance.  In plumbing terms: instead of a formula for how long two
tanks take to drain, it watches the water levels, opening each valve as far
as its handle is turned at that instant.

- **The devices.**  A transistor's current comes from the I–V table at its
  own width and length, so a switch at the minimum width passes what a
  minimum-width switch passes.  A transistor whose source is away from its
  bulk (the latch's stacked devices) has the body effect's threshold rise
  added, from the technology's ``gamma`` and ``phi``.
- **The capacitors.**  Each transistor adds three: its gate's ``W·L·Cox``
  between gate and source, and a junction's between the bulk and each of
  drain and source.  ``cl`` loads each output.  The clock's edge and a
  falling node push charge through them, as in the circuit.
- **The reset.**  Every node starts at the rail a finished decision leaves
  the internal nodes at, and the comparator is held in reset for half a
  clock period.  Where the nodes end up is where the decision starts.  The
  two sides are kept equal, so the model has no memory of the last decision.
- **The decision.**  The clock then ramps over the spec's ``t_rise``, with
  the inputs ``overdrive_v`` apart.

**Delay** is the time from the clock's edge at 50 % until the outputs are
``vdd/2`` apart: the bench's definition
(:meth:`~circuitgenome.sizer.comparator.decision.Decision.delay`).

**The current the switch really passes** is the most the tail switch carries
during that decision
(:meth:`~circuitgenome.sizer.comparator.decision.Decision.peak_current`).
The closed-form models below read it in place of ``I_peak``.

**The sequence the closed forms picture.**  The energy, the reset time and
the noise are still closed forms
(:mod:`~circuitgenome.sizer.comparator.timing`).  They picture the decision
as a sequence (Razavi, "The StrongARM Latch", IEEE Solid-State Circuits
Magazine, 2015), with ``I`` the current the switch really passes and the
thresholds from the I–V table
(:meth:`~circuitgenome.sizer.devices.iv_table.IvTable.vth`):

1. **P/Q fall.**  Each input device sinks about ``I/2`` from ``C_P`` until
   ``P`` is one threshold of the latch's stacked NMOS below ``vdd``, which
   turns that device on: ``t₁ = C_P·Vth,n / (I/2)``.  Without the
   internal-node reset ``P``/``Q`` start low and ``t₁ = 0``.
2. **X/Y fall.**  The current now drains the latch outputs until they are
   ``|Vth,p|`` below ``vdd``, which turns the latch's PMOS on:
   ``t₂ = C_X·|Vth,p| / (I/2)``.
3. **Regeneration.**  The cross-coupled pair then amplifies the difference
   between ``X`` and ``Y`` exponentially, and a buffer, when there is one,
   swings ``cl``.

``C_P`` is the input device's drain, the stacked latch device's source side
and, on the four-switch reset, a reset switch's drain.  ``C_X`` is the two
latch devices' drains, the reset switch's drain, the other side's latch
gates, and the load.

**Energy per decision** is what the reset puts back.  The losing side's
output falls the whole way (``C_X·vdd²``), and the winning side's only dips
by about a threshold (``C_X·vdd·Vth``).  ``P`` and ``Q`` both fall to
ground, whichever side wins: the input devices stay on and drain them
through the tail.  The four-switch reset brings each back to ``vdd``
(``C_P·vdd²`` each); without it they are recharged only through the stacked
devices, a threshold short of ``vdd``.  A buffer swings ``cl`` once per
decision (``cl·vdd²``).

**Reset time** is the slowest reset node to come within 10 % of the rail it
resets to: ``R_on·C·ln 10`` through its switch, with ``R_on`` from the I–V
table at ``Vgs = vdd``.  Behind a buffer the outputs are the buffer's: they
turn once the latch passes the buffer's threshold (``R_on·C_X·ln 2``), then
swing 90 % of the supply on the buffer's on-current.

----

.. _comparator-offset:

How far mismatch moves the decision
-----------------------------------

A comparator drawn perfectly symmetric flips exactly when ``inp`` passes
``inn``.  A manufactured one does not: no two transistors come out alike, so
one side is always a little stronger, and the decision flips at an input a few
millivolts away from zero.  That input is the comparator's **offset**.  It is
fixed for one chip and random from chip to chip, so the spec bounds its
standard deviation, ``offset_max_v``.  In the plumbing picture, the two valves
are never exactly the same size, so one tank drains faster even when the
inputs hold both valves equally open.

**How unalike two transistors are** follows Pelgrom's area rule: the
thresholds of two devices drawn the same differ by a random amount whose
standard deviation falls with the square root of the gate area,
``σ(ΔVth) = A_VT / √(W·L)``.  The technology file carries ``A_VT`` for each
device type, and the small corrections the PDK's own mismatch model applies
to the drawn width and length
(:class:`~circuitgenome.sizer.models.MismatchParams`).  On GF180 the length
correction matters: at the minimum length of 0.28 µm the matching length is
0.13 µm, so a minimum-length device matches about 1.5 times worse than its
drawn area suggests.

**Which devices count, and how much.**  A threshold error in an input device
is indistinguishable from an input of the same size.  A threshold error in
any other device moves the decision less, or more, depending on when that
device acts and how hard.  The sizer reads this from the decision too
(:meth:`~circuitgenome.sizer.comparator.decision.Decision.offset_weights`).
It follows a decision with no input at all, so the two sides stay balanced,
and carries along how far a small disturbance would have moved each node by
now: one disturbance for the input, and one for each transistor's
threshold.  At the decision time, how far a transistor's threshold has moved
the outputs apart, against how far the input has, is that transistor's
**weight**: the input that would move the decision as far as 1 V of its
threshold.

- **The input pair** has a weight of 1.
- **The latch's devices** act later, once the input pair has already put an
  amplified copy of the input on the outputs, so their weights are below 1:
  at most 0.16 on the comparator benchmark's StrongARMs.
- **The tail switch** has a weight of 0: both sides share it.  The reset
  switches and the buffer come out near 0.

The balanced decision starts from a real reset: the one that follows a
finished decision.  That matters on the two-switch reset.  There the input
pair's drains are recharged through the latch's stacked devices, each until
its own device turns off, so a stacked device's threshold error is already
in its node when the next decision starts, and counts for less.

The errors are independent, so their variances add
(:meth:`~circuitgenome.sizer.comparator.decision.Decision.offset_sigma`):

.. math::

   \sigma_{os}^2 = \sum_{\text{devices}} \left( w_k \, \sigma_k \right)^2

where ``w_k`` is a device's weight and ``σ_k`` its own threshold spread,
``1/√2`` of a pair's ``σ(ΔVth)``.

**Sizing to a bound.**  The rules size the input pair for speed, which leaves
it small: on the comparator benchmark the buffered StrongARMs' input devices
are 0.22–0.48 µm wide by the rules alone, and their predicted offset is
26–37 mV.  With ``offset_max_v`` two things happen:

- **The input pair is widened** until its own mismatch takes three quarters
  of the variance of the offset the sizer aims at
  (:data:`~circuitgenome.sizer.comparator.sizer.LATCH_OFFSET_SHARE`).  The
  rest is left for the devices behind it.
- **The search looks for the offset too.**  A larger ``I_peak`` grows the
  latch's devices, and wider devices match better.  The search takes the
  smallest current whose sizing meets both the delay and the offset, each
  with its margin.

A wider input pair and a larger latch add capacitance, so the energy rises:
an offset bound is paid for in energy.

----

.. _comparator-input-cm:

The input common-mode range
---------------------------

The spec gives one input level, ``vcm``, but a comparator is used over a
range of them.  The **input common-mode range** is the span of input levels
over which it still works: decides every decision the right way, within
``delay_max_s``.  The spec bounds its two ends with ``input_cm_min_v`` and
``input_cm_max_v``.

The prediction reads the headroom stack on the tail's side
(:func:`~circuitgenome.sizer.comparator.sizer.size_comparator`).  For an
NMOS-input StrongARM the input sits above ground by the tail switch's
voltage, the degeneration's drop and the pair's ``Vgs``.  The switch needs
:data:`~circuitgenome.sizer.comparator.sizer.TAIL_VDS_MIN` across it, so the
input may fall until that is all the switch has left.  Upwards nothing
stacks between the input and ``vdd``, so the range reaches the rail.  A
PMOS-input StrongARM is the mirror image: it reaches ground, and stops below
``vdd``.

The sizer does not size to these bounds; they are judged like the energy
bound.

----

.. _comparator-kickback:

Kickback
--------

A comparator disturbs the source that drives it.  Each input device's gate is
one plate of a capacitor whose other plate is the device's channel, and every
decision moves the channel.  The charge the gate takes from the source to
follow it is the **kickback charge**; the reset hands it back.  The spec
bounds it with ``kickback_max_c``.

In plumbing terms: the gate is a small side tank on the input pipe.  Every
decision fills it from the pipe, and every reset empties it back.

What the charge does depends on the source.  A sampling capacitor ``C_s``
holding the input steps by ``Q / C_s`` at every decision.  A source with a
resistance sees a short pulse instead, which has passed once the source has
supplied the charge.

The prediction compares the two states the input device rests in
(:func:`~circuitgenome.sizer.comparator.sizer.size_comparator`), here for an
NMOS-input StrongARM:

- **After a reset** the tail switch is off, the device's drain is at ``vdd``
  and its source floats up to about the input's level.  The device is off:
  it has no channel, and its gate holds almost no charge.
- **After a decision** its drain and its source are both at ground.  Its
  channel is fully formed, and the whole gate oxide, ``W·L·Cox``, is charged
  to the input's level.

So each decision takes

.. math::

   Q_{kick} = W \cdot L \cdot C_{ox} \cdot V_{in}

from the source, where ``V_in`` is the input's distance from the tail's rail:
``vcm`` for an NMOS pair and ``vdd − vcm`` for a PMOS pair.

The sizer does not size to the bound; it is judged like the energy bound.

----

.. _comparator-noise:

Noise
-----

Offset is fixed once a comparator is made.  **Noise** is not: the same
comparator, given the same input twice, flips at a slightly different input
each time, because the electrons in its transistors move at random.  The
metric is the standard deviation of that flip input from one decision to the
next, and the spec bounds it with ``noise_max_v``.  Unlike an offset, it
cannot be calibrated out.

In plumbing terms: the decision weighs how much water the two input devices
let through in a fixed time.  Each also drips at random.  A small input is a
small difference in flow, and it is lost when the drips amount to as much.

The model counts charge
(:func:`~circuitgenome.sizer.comparator.timing.noise_sigma`).  While the
tail current discharges ``P``/``Q`` and then ``X``/``Y``, for
``t = t₁ + t₂`` of the sequence above, an input ``ΔV`` leaves a charge
difference ``Q_v·ΔV`` on the two sides, with ``Q_v = gm₁·t`` the signal's
**charge per volt**.  ``gm₁`` is the input device's at the current the switch
really passes.  Noise leaves charge on the same nodes:

- **The input pair.**  A transistor's channel carries a noise current of
  spectral density ``4kT·γ·gm`` (``γ`` is 2/3).  Integrated for ``t``, the
  two input devices leave a charge variance of ``4kT·γ·gm₁·t``.
- **The reset.**  A switch that lets go of a capacitor ``C`` leaves ``kT·C``
  of charge variance on it, whatever its resistance: ``2kT·C_X`` between
  ``X`` and ``Y``.

Dividing by the signal's charge per volt:

.. math::

   \sigma_n^2 = \frac{4kT\gamma}{Q_v} + \frac{2kT \, C_X}{Q_v^2},
   \qquad Q_v = g_{m1} \, (t_1 + t_2)

More capacitance on the discharged nodes holds more signal charge per volt,
so a comparator that is slow or heavily loaded is quieter; this is the
familiar ``kT/C``.  The latch's stacked devices only pass the pair's current
on, and their own noise is left out.

The sizer does not size to the bound; it is judged like the energy bound.
It pulls against the offset bound: a wider input pair matches better and has
more gate to charge.

----

.. _comparator-double-tail:

The double-tail comparator
--------------------------

A StrongARM does everything in one stack, on one current: the input pair
amplifies, and the latch above it regenerates.  A **double-tail comparator**
(Schinkel, 2007) splits the two jobs into two stages, each with a clocked
tail of its own (:ref:`synthesizer-comparator`):

- **the preamp**: the input pair on its tail switch, with precharge switches
  on its drains ``P``/``Q``;
- **the latch stage**: a cross-coupled latch on a tail switch of the opposite
  type, clocked by ``clkb``, with two input devices whose gates are ``P`` and
  ``Q``.

In plumbing terms: the two tanks of the StrongARM now only hold two stoppers
shut on a second pair of tanks.  As the first tanks drain, the stoppers open,
one slightly before the other, and the second pair, which has its own
supply, does the slamming.

**One decision**, for an NMOS-input one.  After a reset ``P``/``Q`` sit at
``vdd``; they turn the latch stage's input devices fully on, and those hold
the outputs ``X``/``Y`` at ground.  The clock then turns both tails on.  The
delay and the offset are read from the decision itself, as a StrongARM's are
(:ref:`comparator-decision`).  The closed forms
(:mod:`~circuitgenome.sizer.comparator.double_tail`) picture it as a
sequence, with ``I₁`` and ``I₂`` the currents the two tail switches really
pass:

1. **P/Q fall**, each on half the preamp's tail current ``I₁``, until they
   reach ``V_let``: the gate level at which a latch-stage input device passes
   only its half of the latch stage's tail current ``I₂``, and lets its
   output go.  ``t₁ = C_P·(vdd − V_let) / (I₁/2)``.  Meanwhile the input pair
   has put ``A₁ = (gm₁/(I₁/2))·(vdd − V_let)`` times the input onto
   ``P − Q``.
2. **X/Y rise** on ``I₂/2`` each until they are one threshold above ground
   and the latch's NMOS devices turn on.  The two input devices let go at
   slightly different moments, which puts ``A₂ = (gm_in/(I₂/2))·Vth`` times
   ``P − Q`` onto ``X − Y``.
3. **Regeneration** then splits the outputs as in the StrongARM, and the
   output buffer, when there is one, swings ``cl``.

**The rules.**  The sizer searches for the preamp's tail current ``I₁``, as
it searches for a StrongARM's one current
(:func:`~circuitgenome.sizer.comparator.sizer.size_comparator`), and sizes
every device from it:

- **the input pair** at gm/Id
  :data:`~circuitgenome.sizer.comparator.sizer.PREAMP_GM_ID`, the gm/Id
  table's strongest inversion.  ``P``/``Q`` swing most of the supply before
  the latch stage reads them, so the preamp has gain to spare.  What sets
  ``t₁`` is the pair's current per unit of its own drain capacitance, which
  is highest in strong inversion;
- **the latch stage's tail current** ``I₂`` at
  :data:`~circuitgenome.sizer.comparator.sizer.LATCH_CURRENT_RATIO` times
  ``I₁``, and its tail switch wide enough to pass it with
  :data:`~circuitgenome.sizer.comparator.sizer.LATCH_TAIL_VDS` across it;
- **the latch stage's input and cross-coupled devices** at
  :data:`~circuitgenome.sizer.comparator.sizer.LATCH_GM_ID`, with ``I₂/2``
  each;
- **the precharge switches** just wide enough to bring ``P``/``Q`` back in
  :data:`~circuitgenome.sizer.comparator.sizer.PRECHARGE_SHARE` of the reset
  bound.  The rest of the bound is for the latch stage's input devices, which
  pull the outputs back to ground once ``P``/``Q`` are high again;
- the tail switch, the degeneration and the output buffer as in the
  StrongARM.

**Energy.**  Both ``P`` and ``Q`` fall the whole way and are precharged
again.  The winning output rises the whole way and the losing one by about a
threshold.  And while ``P``/``Q`` are still high, the latch stage's input
devices short its tail current to ground, for the time ``t₁``
(:func:`~circuitgenome.sizer.comparator.double_tail.energy`).

**Offset.**  The weights come from the decision, as a StrongARM's do.  The
ones that stand out are the cross-coupled devices on the latch stage's tail,
the PMOS ones here.  They feed the two outputs all the while those rise, so a
threshold difference between them unbalances the outputs for the whole rise.
The latch stage's input devices steer the outputs only while ``P``/``Q``
cross the narrow band of levels in which they let go.  When the preamp is
fast against the latch stage that band is crossed quickly, and the tail-side
devices then count for as much as the input pair, or more.  With
``offset_max_v`` the input pair again gets three quarters of the bound's
variance, and the search grows the latch stage until the offset fits.

**The input common-mode range and the kickback** are predicted as for the
StrongARM: the preamp is the same pair on the same tail switch.

**Noise.**  Each stage integrates, so each has its own charge per volt
(:func:`~circuitgenome.sizer.comparator.double_tail.noise_sigma`): a stage
of gain ``A`` onto nodes of capacitance ``C`` holds ``A·C``.  The preamp
holds ``A₁·C_P``, and ``C_P`` is small, so it sets nearly all of the noise.
The latch stage holds ``A₂·C_X``; its input device and the cross-coupled
device on its tail both carry the integrated current, so both add their
noise, and the stage's whole share counts ``1/A₁`` as much.

**A worked example.**  The NMOS-input double-tail comparator without a
buffer, at the operating point of the StrongARM example below (3.3 V, a 1 mV
input at 1.65 V, 20 fF on each output, a 2 ns delay bound and a 1 ns reset
bound):

- **Current.**  The search settles on ``I₁ = 29.5 µA``, and ``I₂`` is the
  same.  The input devices, the latch stage's input devices and its NMOS
  cross-coupled devices are 0.785 µm wide, its PMOS ones 2.045 µm.  The
  preamp's tail switch and the precharge switches are at the minimum width
  (0.22 µm), the latch stage's tail switch 0.305 µm.
- **What the switches really pass.**  The preamp's, at the minimum width,
  passes 65 µA, more than twice ``I₁``; the latch stage's passes 75 µA.
- **Delay.**  Followed through the decision, the outputs split after
  **1.58 ns**, inside the 1.6 ns the bound's margin allows.
- **Preamp.**  ``C_P = 0.9 fF`` and ``V_let = 0.86 V``, so ``t₁ = 69 ps``
  and ``A₁ = 14.6``.
- **Energy.**  20 fJ for ``P``/``Q``, 297 fJ for the outputs and 17 fJ
  through the shorted tail: **334 fJ** per decision.
- **Reset and kickback.**  The reset takes **117 ps**.  The small input
  devices take only **1.6 fC** from the source.
- **Offset.**  The input devices match to 21.1 mV, with a weight of 1.  The
  latch stage's PMOS cross-coupled devices match to 12.6 mV and have a
  weight of 6.3: they feed the 20 fF outputs for over a nanosecond, while
  the input devices steer them for a fraction of that.  They alone add
  79 mV.  The latch stage's input devices (weight 0.19) add 4.0 mV and its
  NMOS cross-coupled devices (0.26) 5.4 mV, so the offset is **82 mV**.  A
  double-tail comparator needs a buffer, or an offset bound, to be usable
  with this load.
- **Noise.**  The preamp holds ``A₁·C_P = 13.4 fC/V``: its pair's noise is
  908 µV and its precharge's 206 µV, together 931 µV.  The latch stage's
  600 µV counts ``1/A₁`` as much, 41 µV, so the noise is **932 µV**.

----

Measuring it in ngspice
-----------------------

:func:`~circuitgenome.sizer.comparator.verify.simulate_comparator` measures a
sized StrongARM in one clocked transient, with ideal sources for the clock and
the inputs and ``cl`` on each output.  It clocks the comparator through five
decisions and discards the first, which starts from the operating point rather
than from a previous decision.  The input's sign runs ``+ + − −``
(:data:`~circuitgenome.sizer.comparator.verify.SIGNS`), switching in the
middle of a reset, so each sign is decided once after a decision the same way
and once after one the other way.

- **Decision delay** is the worst of the four decisions, from the evaluation
  edge at 50 % until ``|outp − outn|`` reaches ``vdd/2``.
- **Wrong decisions** are counted: a decision is wrong when, at the end of
  the evaluation phase, ``outp − outn`` is not more than ``vdd/2`` the
  input's way.
- **Energy per decision** is the supply's energy over the four periods,
  divided by four.  The clock source's energy is not counted: the clock is
  another circuit's cost.
- **Reset time** is the worst of the four resets, from the reset edge at 50 %
  until the last reset node settles within 10 % of its rail.  The reset nodes
  are the two outputs and, on the four-switch reset, the input pair's drains.
  An NMOS-input StrongARM resets its latch to ``vdd`` and a PMOS-input one to
  ground; a buffer inverts the outputs' rail.
- **Kickback charge** is an input source's current, summed over an evaluation
  phase: from the start of the clock's evaluation edge to the start of its
  reset edge.  The larger of the two inputs' is reported, at the worst of the
  four decisions.

**A double-tail comparator** is measured the same way.  Its second clock,
``clkb``, is the first one inverted, on the same edges.  Its reset nodes are
the two outputs, which rest at the rail opposite the one a StrongARM's do,
and the input pair's drains.

**The offset** is measured separately, and only when the spec bounds it,
because it takes a Monte Carlo.  One deck holds
:data:`~circuitgenome.sizer.comparator.verify.OFFSET_DRAWS` copies of the
comparator.  The PDK's mismatch model gives every transistor of every copy its
own random threshold shift, so each copy is one manufactured comparator.  Each
copy gets a constant input of its own, and a bisection on that input finds
where the copy's decision flips: 12 runs narrow it from ±300 mV to about
0.15 mV.  The metric is the standard deviation of the 32 offsets.  A standard
deviation estimated from 32 draws is itself uncertain by about 13 %.

**The noise** is measured the same way, and only when the spec bounds it.
ngspice does not simulate device noise in a transient, so the bench adds it.
A noiseless run first reads every transistor's ``gm`` and ``gds`` through
one decision.  Then one deck holds
:data:`~circuitgenome.sizer.comparator.verify.NOISE_DRAWS` identical copies
of the comparator, with no mismatch, and across every transistor of every
copy a current source of white Gaussian noise of density
``4kT·(γ·gm + gds)``: ``γ·gm`` is the channel's noise while the transistor
amplifies, and ``gds`` a switch's while it conducts.  Each copy gets its own
noise, sampled every 5 ps, from 1 ns before the evaluation edge until twice
``delay_max_s`` after it, and the same in every run.  The offset's bisection
then finds where each copy's decision flips: 12 runs narrow it from ±20 mV
to about 10 µV.  The metric is the standard deviation of the 32 flip inputs.

The bench and the model share ``γ`` and the ``4kT·gm`` law, so the
comparison checks how the model *integrates* the noise through a decision,
not the law itself.

**The input common-mode range** is also measured only when the spec bounds
an end of it.  The bench tries both rails and ``vcm`` first, one copy of the
comparator per level in one deck, each clocked through the same four
decisions.  A side that works at its rail reaches the rail.  On the other
side a bisection between ``vcm`` and the rail finds where the comparator
stops working, in
:data:`~circuitgenome.sizer.comparator.verify.INPUT_CM_STEPS` runs; the last
level found working is reported.  A comparator that does not work at ``vcm``
itself has no range.

----

A worked example
----------------

The NMOS-input StrongARM with the four-switch reset and no buffer, on GF180
at minimum length (0.28 µm), at 3.3 V, ``vcm`` 1.65 V, a 1 mV input, 20 fF
on each output, a 2 ns bound on the delay and a 1 ns bound on the reset:

- **Thresholds and tail node.**  ``Vth,n = 0.485 V`` and
  ``|Vth,p| = 0.705 V``.  The pair's ``Vgs`` at gm/Id 14 is 0.652 V, so the
  tail switch has about 1.0 V across it.
- **The search.**  The delay has 1.6 ns to meet: 2 ns less the margin.  Sized
  for 4 µA the comparator takes 3.27 ns, for 8 µA 2.45 ns, for 16 µA
  1.61 ns.  The search settles on ``I_peak = 16.2 µA``, where it takes
  **1.60 ns**.  ngspice measures 1.57 ns.
- **Widths.**  The input devices are 3.045 µm wide, the latch's NMOS 0.43 µm
  and PMOS 1.125 µm.  The tail switch and the internal-node reset switches
  are at the minimum width (0.22 µm), the output reset switches 0.23 µm.
- **What the switch really passes.**  The rule asks for a tail switch
  0.04 µm wide.  At 0.22 µm it passes up to **90 µA**, 5.6 times
  ``I_peak``.  With 45 µA each, the input devices' ``gm`` is 310 µS: a gm/Id
  of 6.9, where their rule says 14.
- **Nodes.**  ``C_P = 1.9 fF`` and ``C_X = 22.0 fF``, most of it the 20 fF
  load.
- **Energy and reset.**  **331 fJ** per decision; the reset takes **986 ps**.
- **Input common-mode range.**  With 1.0 V across the tail switch at
  ``vcm`` and 0.1 V needed, the input may fall 0.9 V, to **0.75 V**; upwards
  the range reaches 3.3 V.
- **Kickback.**  An input device's gate oxide is 3.7 fF.  Charged to the
  1.65 V input, it takes **6.1 fC** per decision.
- **Noise.**  With 45 µA per side, ``t₁ = 20 ps`` and ``t₂ = 345 ps``, so
  the signal's charge per volt is 113 fC/V.  The pair's noise is 312 µV and
  the reset's 119 µV, together **334 µV**.  ngspice measures about 326 µV,
  0.98 times the prediction.
- **Offset.**  The input devices match to 11.18 mV.  The latch's NMOS match
  to 27.2 mV and have a weight of 0.13, so they add 3.54 mV; its PMOS match
  to 16.7 mV, with a weight of 0.08, and add 1.29 mV.  The offset is
  **11.80 mV**, nearly all of it the input pair's.

The same comparator with ``offset_max_v`` at 4 mV:

- **The target.**  The sizer aims at 3.6 mV: the bound less its margin.
- **The pair's share.**  The input pair may mismatch by 3.12 mV, so the
  input devices grow to 40.3 µm.
- **The search** settles on 32.1 µA: the wide input pair loads the tail
  node, so the delay needs a larger current than before.  The latch's NMOS
  are 0.85 µm wide and its PMOS 2.23 µm.
- **Cost.**  The energy rises to **703 fJ**.  The predicted offset is
  **3.38 mV**, inside the target.  The kickback grows with the input
  devices, to 80 fC, and the noise falls to 164 µV.

----

.. _comparator-sky130:

On sky130
---------

The same sizer runs on SkyWater's 130 nm process, at its 1.8 V core devices
(``load_tech("sky130")``), with the I–V table the ring VCOs read
(:ref:`vco-sky130`).  What it adds is the mismatch: two devices' ``Vgs``
differ by ``a_vt / √(W·L)`` with ``a_vt`` = 7.3 mV·µm for the NMOS and
10.2 mV·µm for the PMOS.  GF180's coefficients are read off its library's
mismatch rule, which shifts only the threshold.  sky130's library shifts
three parameters together: the threshold, the subthreshold offset and the
oxide thickness.  The threshold alone would give 4.7 mV·µm, so the
coefficients were measured instead: ngspice with the library's mismatch on,
420 diode-connected devices at each of five sizes at a fixed current, and
the spread of their ``Vgs``.

The benchmark, ``examples/comparator_specs/spec_sky130.yaml``, is GF180's
scaled to 1.8 V: ``vcm`` 0.9 V, a 1 mV input, 5 fF per output, a 1 ns delay
bound, 60 fJ per decision (GF180's 200 fJ scaled with the square of the
supply), the input common mode ±0.15 V about ``vcm``.  Over the 16 StrongARMs,
ngspice measures:

- **delay** 1.14–1.39 times the prediction (GF180: 1.07–1.35);
- **energy** 1.38–1.66 times (GF180: 1.57–1.81);
- **offset** 0.73–1.33 times (GF180: 0.85–1.06);
- **noise** 0.51–1.06 times.

The benchmark accepts **5 of the 24**: the two plain NMOS-input StrongARMs
and three of the four buffered NMOS-input ones (GF180's accepts 1).  The
PMOS-input ones draw too much energy or cannot take the input up to
1.05 V, and every double-tail comparator is turned away by the sizer: at
0.9 V the input pair leaves its tail switch too little headroom.

The NMOS-input buffered StrongARM with the two-switch reset decides in
294 ps against a predicted 218 ps, takes 46.1 fJ against 27.9 fJ, and has an
offset of 8.79 mV against 8.40 mV.

----

.. _comparator-not-modelled:

What it does not model yet
--------------------------

- **Memory of the previous decision.**  The two-switch reset leaves ``P``/``Q``
  where the last decision put them, unbalanced.  At a millivolt input that
  imbalance can outweigh the input.  The plain NMOS-input StrongARM with that
  reset decides two of the bench's four decisions the wrong way at 1 mV: the
  two that follow a decision the same way.  The model assumes every decision
  starts balanced; the bench counts the wrong decisions.
- **Mismatch other than the threshold's.**  The GF180 library draws only a
  threshold shift per device, so neither the model nor the bench sees
  current-factor or capacitance mismatch.
- **Where it gets slow.**  The headroom stack says where the comparator
  stops working at all.  The delay bound bites earlier: as the input nears
  that level the tail current falls and the decision slows.  The predicted
  range reads only the headroom stack, so it is too wide on the tail's side;
  the prediction-error page reports by how much.
- **The capacitance between a gate and a drain.**  The decision model puts
  a gate's capacitance between gate and source, and leaves out the part that
  couples a gate to its drain.  It reads the delay 7–34 % short of ngspice
  on the comparator benchmark; the sizer's delay margin covers a quarter.
- **Capacitances that change with voltage.**  A junction's capacitance falls
  as the voltage across it rises, and a gate's depends on whether the
  channel is formed.  The model uses one value for each.
- **Very large sizings.**  Where a comparator's own devices outweigh its
  load, the model reads the delay up to 35 % short, and the reset rule
  leaves a reset that takes several times its bound.  The search can end
  there when a spec is out of the family's reach.
- **The closed forms still picture one current.**  The energy, the reset time
  and the noise read the most the tail switch passes, and one operating
  point per device; the prediction-error page reports how far each is from
  ngspice.
- **The rest of the kickback charge.**  The drain's swing also reaches the
  gate, through the gate-drain overlap, and after a reset the tail node
  floats somewhat past the input's level.  Both add charge the oxide term
  leaves out.
- **The kickback's height behind a resistance.**  The charge says how far a
  sampling capacitor steps.  Behind a resistance the disturbance is a pulse
  whose height follows how fast the clock's edges move the tail node, which
  the models do not follow.
- **The noise of the devices behind the input pair.**  A StrongARM's
  stacked devices and a double-tail's cross-coupled ones are left out or
  counted roughly; the prediction-error page has every comparator.
- **Noise that is not thermal.**  Neither the model nor the bench has
  flicker noise, or noise on the supply and the clock.

The prediction-error page (#418) will measure how far these models are from
ngspice across every comparator.
