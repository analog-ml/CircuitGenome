Sizing a StrongARM comparator
=============================

*How does the sizer turn a comparator spec into transistor sizes, and how does
it predict how fast the comparator decides, and how far off its decision can
be, without a simulator?*

This page explains :mod:`circuitgenome.sizer.comparator`, planned in issues
#415, #424, #426, #427 and #428.  Most of it describes the StrongARM;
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
the current the tail switch passes while the comparator decides.  A larger
current drains the nodes faster, but it needs wider devices, and wider devices
add capacitance that must be drained.  The sizer therefore fixes every device
by a rule from ``I_peak`` and bisects for the **smallest** ``I_peak`` whose
predicted delay meets ``delay_max_s``.  The smallest current that is fast
enough is also the lowest-energy design.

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
  is about seven times smaller there than at gm/Id 14.  With the latch at 14,
  no GF180 comparator reached a 1 ns delay at any current (#415, decision 5).
- **Degeneration.**  A degenerated pair's resistors are ``R = 0.5/gm₁``, the
  op-amp's degeneration factor.
- **Tail switch.**  Wide enough to pass ``I_peak`` with ``Vgs = vdd`` and the
  tail node's voltage across it.  The gm/Id table does not reach a switch
  driven fully on, so this reads the large-signal I–V table
  (:mod:`~circuitgenome.sizer.devices.iv_table`).
- **Output buffer.**  On-current enough to swing ``cl`` through half the
  supply in a quarter of ``delay_max_s``, and through 90 % of it in a quarter
  of the reset bound
  (:data:`~circuitgenome.sizer.comparator.sizer.BUFFER_SHARE`).
- **Reset switches.**  Just wide enough to meet the reset bound
  (``reset_max_s``, or a tenth of the clock's half-period without one).  A
  switch's own drain adds capacitance to the node it resets, so its width is
  settled by a short fixed point.

- **Offset bound.**  With ``offset_max_v``, the input pair and the latch are
  no narrower than their shares of the bound allow, whatever the rules above
  give them (:ref:`comparator-offset`).

Widths are rounded up to the grid, so a device sized for a bound still meets
it.

**Rejected before SPICE.**  When the pair's ``Vgs`` leaves the tail switch
less than :data:`~circuitgenome.sizer.comparator.sizer.TAIL_VDS_MIN` (an NMOS
pair whose ``vcm`` is too low, a PMOS pair whose ``vcm`` is too high), the
sizing comes back ``bias_feasible = False``.  When no current up to 10 mA
meets the delay, the sizer raises ``ValueError``.

----

How fast it decides
-------------------

:mod:`~circuitgenome.sizer.comparator.timing` follows one decision in four
steps (Razavi, "The StrongARM Latch", IEEE Solid-State Circuits Magazine,
2015).  The thresholds come from the I–V table
(:meth:`~circuitgenome.sizer.devices.iv_table.IvTable.vth`).

1. **P/Q fall.**  Each input device sinks about ``I/2`` from ``C_P`` until
   ``P`` is one threshold of the latch's stacked NMOS below ``vdd``, which
   turns that device on: ``t₁ = C_P·Vth,n / (I/2)``.  Without the
   internal-node reset ``P``/``Q`` start low and ``t₁ = 0``.
2. **X/Y fall.**  The current now drains the latch outputs until they are
   ``|Vth,p|`` below ``vdd``, which turns the latch's PMOS on:
   ``t₂ = C_X·|Vth,p| / (I/2)``.  Over steps 1–2 the input pair has amplified
   the input onto ``X − Y`` by ``A_v = (gm₁/(I/2))·|Vth,p|``.
3. **Regeneration.**  The cross-coupled pair amplifies ``ΔV₀ = A_v·ΔV_in``
   exponentially, with ``τ = C_X / (gm_n + gm_p)``, until it reaches
   ``vdd/2``: ``t₃ = τ·ln((vdd/2) / ΔV₀)``.
4. **Buffer.**  With an output buffer, its on-current swings ``cl`` through
   half the supply: ``t₄ = cl·(vdd/2) / I_on``.  The latch outputs then see
   the buffer's gates instead of ``cl``.

**Delay** is ``t₁ + t₂ + t₃ (+ t₄)``.  ``C_P`` is the input device's drain,
the stacked latch device's source side and, on the four-switch reset, a reset
switch's drain.  ``C_X`` is the two latch devices' drains, the reset switch's
drain, the other side's latch gates, and the load.

**Energy per decision** is what the reset puts back.  The losing side's
nodes fall the whole way (``C·vdd²`` each), and the winning side's only dip
by about a threshold (``C·vdd·Vth``).  Without the internal-node reset, the
losing ``P`` is recharged only through the stacked device, a threshold short
of ``vdd``.  A buffer swings ``cl`` once per decision (``cl·vdd²``).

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

**Which devices count**
(:func:`~circuitgenome.sizer.comparator.timing.offset_sigma`):

- **The input pair** counts in full.  A threshold difference between the two
  input devices is indistinguishable from an input of the same size.
- **The latch's two pairs**, the stacked devices and the top devices, act
  later, on ``X − Y``, once the input pair has amplified the input by
  ``A_v``.  Their mismatch therefore counts ``1/A_v`` as much.
- **The tail switch, the reset switches and the buffer** do not count: the
  tail is shared by both sides, the reset switches are off while the
  comparator decides, and the buffer acts after the decision.

The three mismatches are independent, so their variances add:

.. math::

   \sigma_{os}^2 = \sigma_{pair}^2
       + \frac{\sigma_{stack}^2 + \sigma_{top}^2}{A_v^2}

**Sizing to a bound.**  The rules size the input pair for speed, which leaves
it small: on the comparator benchmark the buffered StrongARMs' input devices
are 0.4–2 µm wide by the rules alone, and their predicted offset is
15–28 mV.  With
``offset_max_v`` the sizer gives the input pair three quarters of the bound's
variance and the latch's two pairs an eighth each
(:data:`~circuitgenome.sizer.comparator.sizer.LATCH_OFFSET_SHARE`), and makes
each device at least as wide as its share needs.  The latch's share is small
because its mismatch is divided by ``A_v``: a small share costs it little
width.  A wider input pair and latch add capacitance, so the bisection on
``I_peak`` then settles on a larger current, and the energy rises: an offset
bound is paid for in energy.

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
``t = t₁ + t₂``, an input ``ΔV`` leaves a charge difference ``Q_v·ΔV`` on
the two sides, with ``Q_v = gm₁·t`` the signal's **charge per volt**.  Noise
leaves charge on the same nodes:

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

**One decision**, for an NMOS-input one
(:mod:`~circuitgenome.sizer.comparator.double_tail`).  After a reset
``P``/``Q`` sit at ``vdd``; they turn the latch stage's input devices fully
on, and those hold the outputs ``X``/``Y`` at ground.  The clock then turns
both tails on.

1. **P/Q fall**, each on half the preamp's tail current ``I₁``, until they
   reach ``V_let``: the gate level at which a latch-stage input device passes
   only its half of the latch stage's tail current ``I₂``, and lets its
   output go.  ``t₁ = C_P·(vdd − V_let) / (I₁/2)``.  Meanwhile the input pair
   has put ``A₁ = (gm₁/(I₁/2))·(vdd − V_let)`` times the input onto
   ``P − Q``.
2. **X/Y rise** on ``I₂/2`` each until they are one threshold above ground
   and the latch's NMOS devices turn on.  ``t₂ = C_X·Vth / (I₂/2)``.  The two
   input devices let go at slightly different moments, which puts
   ``A₂ = (gm_in/(I₂/2))·Vth`` times ``P − Q`` onto ``X − Y``.
3. **Regeneration** amplifies ``ΔV₀ = A₁·A₂·ΔV_in`` as in the StrongARM:
   ``t₃ = τ·ln((vdd/2) / ΔV₀)`` with ``τ = C_X / gm_latch``.
4. **The output buffer**, when there is one, adds ``t₄`` as before.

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

**Offset.**  The input pair's mismatch counts in full.  The latch stage's
input devices act on ``P − Q``, so theirs counts ``1/A₁`` as much.  So does
that of the cross-coupled devices on the stage's tail, the PMOS ones here:
they feed the two outputs while those rise, so a threshold difference
between them unbalances the outputs as one between the input devices would.
The NMOS cross-coupled devices only turn on when regeneration starts, after
``A₁·A₂`` (:func:`~circuitgenome.sizer.comparator.double_tail.offset_sigma`).
With ``offset_max_v`` the input pair again gets three quarters of the bound's
variance; the latch stage's input devices get an eighth, and each of its two
cross-coupled pairs a sixteenth.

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
input at 1.65 V, 20 fF on each output, 1 ns bounds):

- **Current.**  The search settles on ``I₁ = 48.6 µA``, and ``I₂`` is the
  same.  The input devices, the latch stage's input devices and its NMOS
  cross-coupled devices are 1.29 µm wide, its PMOS ones 3.38 µm.  The
  preamp's tail switch and the precharge switches are at the minimum width
  (0.22 µm), the latch stage's tail switch 0.5 µm.
- **Preamp.**  The pair's ``Vgs`` is 0.86 V, which leaves 0.79 V across its
  tail switch.  ``C_P = 1.5 fF`` and ``V_let = 0.86 V``, so ``t₁ = 146 ps``
  and ``A₁ = 14.6``.
- **Latch stage.**  ``C_X = 26.3 fF``, most of it the 20 fF load, so
  ``t₂ = 525 ps`` and ``A₂ = 2.9``.  ``ΔV₀`` is 43 mV, and with
  ``τ = 90 ps`` regeneration takes ``t₃ = 329 ps``.  The delay is
  **1.00 ns**, at the bound.
- **Energy.**  32 fJ for ``P``/``Q``, 328 fJ for the outputs and 23 fJ
  through the shorted tail: **383 fJ** per decision.
- **Reset and kickback.**  The reset takes **84 ps**.  The small input
  devices take only **2.6 fC** from the source.
- **Offset.**  The input devices match to 16.82 mV.  Referred to the input,
  the latch stage's input devices add 1.15 mV, its PMOS cross-coupled devices
  0.68 mV and its NMOS ones 0.39 mV, so the offset is **16.87 mV**.
- **Noise.**  The preamp holds ``A₁·C_P = 21.3 fC/V``: its pair's noise is
  720 µV and its precharge's 163 µV, together 738 µV.  The latch stage's
  571 µV counts ``1/A₁`` as much, 39 µV, so the noise is **739 µV**.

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
on each output, and 1 ns bounds on the delay and the reset:

- **Thresholds and tail node.**  ``Vth,n = 0.485 V`` and
  ``|Vth,p| = 0.705 V``.  The pair's ``Vgs`` at gm/Id 14 is 0.652 V, so the
  tail switch has about 1.0 V across it.
- **Current.**  The bisection settles on ``I_peak = 72.9 µA``.  The input
  devices are 13.7 µm wide, the latch's NMOS 1.94 µm and PMOS 5.06 µm.  The
  tail switch and the internal-node reset switches are at the minimum width
  (0.22 µm), the output reset switches 0.30 µm.
- **Nodes.**  ``C_P = 8.1 fF`` and ``C_X = 28.7 fF``, most of it the 20 fF
  load.
- **Delay.**  ``t₁ = 108 ps``, ``t₂ = 556 ps``.  The pair's ``A_v = 9.9``
  puts ``ΔV₀`` at 9.9 mV, and with ``τ = 65.7 ps`` regeneration takes
  ``t₃ = 336 ps``.  The delay is **1.00 ns**, at the bound.
- **Energy and reset.**  **481 fJ** per decision; the reset takes **988 ps**.
- **Input common-mode range.**  With 1.0 V across the tail switch at
  ``vcm`` and 0.1 V needed, the input may fall 0.9 V, to **0.75 V**; upwards
  the range reaches 3.3 V.
- **Kickback.**  An input device's gate oxide is 16.6 fF.  Charged to the
  1.65 V input, it takes **27.3 fC** per decision.
- **Noise.**  The pair's ``gm`` is 510 µS and the discharge takes
  ``t₁ + t₂ = 664 ps``, so the signal's charge per volt is 339 fC/V.  The
  pair's noise is 181 µV and the reset's 46 µV, together **186 µV**.
  ngspice measures about 127 µV, 0.68 times the prediction.
- **Offset.**  The input devices match to 5.33 mV, the latch's NMOS to
  13.9 mV and its PMOS to 8.13 mV.  Divided by ``A_v``, the latch adds
  1.63 mV, so the offset is **5.58 mV**, nearly all of it the input pair's.

The same comparator with ``offset_max_v`` at 3 mV:

- **Shares.**  The input pair may mismatch by 2.60 mV and each of the latch's
  pairs by 10.5 mV.
- **Widths.**  The input devices grow to 58.1 µm and the latch's NMOS to
  3.49 µm; its PMOS is already wide enough at 6.78 µm.
- **Cost.**  The extra capacitance raises ``I_peak`` to 97.6 µA and the
  energy to **785 fJ**.  The wider input pair also raises ``A_v`` to 12.9, so
  the predicted offset is **2.78 mV**, inside the bound.  The kickback
  grows with the input devices, to 116 fC, and the noise falls to 130 µV.

----

What it does not model yet
--------------------------

- **Memory of the previous decision.**  The two-switch reset leaves ``P``/``Q``
  where the last decision put them, unbalanced.  At a millivolt input that
  imbalance can outweigh the input.  The plain NMOS-input StrongARM with that
  reset decides two of the bench's four decisions the wrong way at 1 mV: the
  two that follow a decision the same way.  The model assumes every decision
  starts balanced; the bench counts the wrong decisions.
- **Devices that change regime mid-decision.**  Each device is read at one
  operating point (gm/Id at ``I_peak/2``, or a switch's on-resistance), while
  in the circuit its current and voltages sweep from rail to rail.
- **Mismatch other than the threshold's.**  The GF180 library draws only a
  threshold shift per device, so neither the model nor the bench sees
  current-factor or capacitance mismatch.
- **How the latch's mismatch really divides.**  ``1/A_v`` is a first-order
  figure; the prediction-error page reports how far the whole offset is from
  ngspice.
- **Where it gets slow.**  The headroom stack says where the comparator
  stops working at all.  The delay bound bites earlier: as the input nears
  that level the tail current falls and the decision slows.  The models have
  no delay that depends on the input level, so the predicted range is too
  wide on the tail's side; the prediction-error page reports by how much.
- **The current a switch really passes.**  A tail switch is sized to pass the
  rules' current, but it cannot be narrower than the technology's minimum
  width, and at small currents a minimum-width switch passes several times
  more.  The input pair then runs in stronger inversion than its rule says,
  with less gain per unit of current.  The models read the rules' current.
- **How long a double-tail's latch stage listens.**  The model lets the
  latch stage's input devices steer the outputs for the whole of ``t₂``.  In
  the circuit they steer only while ``P``/``Q`` cross the narrow band of
  levels in which they let go.  When the preamp is fast against the latch
  stage that band is crossed quickly, ``A₂`` is far below the model's, and
  the cross-coupled devices on the stage's tail set the offset.  The
  prediction-error page reports by how much.
- **The rest of the kickback charge.**  The drain's swing also reaches the
  gate, through the gate-drain overlap, and after a reset the tail node
  floats somewhat past the input's level.  Both add charge the oxide term
  leaves out.
- **The kickback's height behind a resistance.**  The charge says how far a
  sampling capacitor steps.  Behind a resistance the disturbance is a pulse
  whose height follows how fast the clock's edges move the tail node, which
  the models do not follow.
- **The noise of the devices behind the input pair.**  A StrongARM's
  stacked devices and a double-tail's cross-coupled ones add little where
  the model's sequence holds, and are left out or counted roughly.  Where a
  switch passes far more than the rules' current the sequence does not hold:
  the NMOS-input StrongARMs with the two-switch reset measure up to 3 times
  the predicted noise and the NMOS-input double-tails 4 to 5 times; the
  prediction-error page has every comparator.
- **Noise that is not thermal.**  Neither the model nor the bench has
  flicker noise, or noise on the supply and the clock.
- **The clock's edge.**

The prediction-error page (#418) will measure how far these models are from
ngspice across every comparator.
