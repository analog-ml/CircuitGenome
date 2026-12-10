Sizing a StrongARM comparator
=============================

*How does the sizer turn a comparator spec into transistor sizes, and how does
it predict how fast the comparator decides without a simulator?*

This page explains :mod:`circuitgenome.sizer.comparator`, planned in issue
#415.  Its entry point,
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

Widths are rounded up to the grid, so a switch sized for a bound still meets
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
- **The clock's edge**, kickback onto the inputs, offset and noise (#424–#426).

The prediction-error page (#418) will measure how far these models are from
ngspice across every comparator.
