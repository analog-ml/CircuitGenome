The Open-Loop Model
===================

*Given each gain stage and the compensation caps between them, where does the
gain cross 0 dB, how much phase is left there, and do any poles ring?*

That is the one question
:mod:`circuitgenome.sizer.opamp.physics.loop.open_loop_response` answers.  The sizer asks
it for the two-stage and three-stage op-amps it sizes, and reports the
answers as the design's GBW and phase margin.

The closed forms in :mod:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms` answer the
same question with a formula per compensation scheme.  Each formula treats
every extra pole as separate and real, and that leaves out what decides a
multi-stage amplifier's stability:

.. list-table::
   :header-rows: 1
   :widths: 24 38 38

   * - Scheme
     - Closed form
     - What it misses
   * - Two-stage Miller
     - :math:`g_{m1}/(2\pi C_c)` and
       :func:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.phase_margin_two_stage_deg`
       (:doc:`two_stage_phase_margin`)
     - The output pole pulls the crossing down (~14 % at 55°); a series
       resistor's zero cancels that pole; an output follower adds its own
       gain and pole.
   * - Nested Miller (NMC)
     - :func:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.phase_margin_three_stage_deg`
       (:doc:`three_stage_phase_margin`)
     - Ran 15–35° pessimistic against SPICE: behind a buffer the third stage
       drives only the follower's gate, and the series resistors' zeros move
       both extra poles.
   * - Reversed nested Miller (RNMC)
     - none that applies to its phase margin
     - The two extra poles couple into a pair that can ring or go unstable
       (:doc:`rnmc_stability`); the pair and a buffer pull the GBW ~20 %
       under :math:`g_{m1}/(2\pi C_{c1})`.

So the module drops the formulas and solves the circuit.  It writes the
amplifier's small-signal half circuit as one matrix equation and reads all
three numbers off its solution:

.. math::

   \begin{aligned}
   (G + sC)\,v &= b
     \quad\text{(one current equation per node, } V_{in} = 1\text{)}\\
   A(j\omega) &= v_{out}\big|_{s = j\omega}
     \quad\text{(the open-loop gain)}\\
   \text{GBW} &= \omega_1 / 2\pi
     \quad\text{(}\omega_1\text{: the first frequency where } |A| = 1\text{)}\\
   \text{PM} &= \min_k \bigl(180° + \angle A(j\omega_k)\bigr)
     \quad\text{(over every crossing } \omega_k \text{ where } |A| = 1\text{)}\\
   \zeta &= \min_{p \ne p_{dom}} \frac{-\mathrm{Re}(p)}{|p|}
     \quad\text{(over the poles } p \text{, the roots of } \det(G + sC) = 0\text{)}
   \end{aligned}

Poles, phase margin and the damping ratio :math:`\zeta` themselves are
explained from scratch in :doc:`rnmc_stability`.  This page explains the
module: how an amplifier is described, how the matrices are built, and how
each number is read.

No circuit-analysis background is assumed along the way.  Each step starts
with the idea it relies on: what :math:`g_m`, :math:`g` and a decibel are
(Step 1), how a current equation is written at a node (Step 2), and what a
pole's position says (Step 3).

----

The picture
-----------

The module works in three steps, and the rest of the page follows them:

.. code-block:: text

       1. DESCRIBE                 2. BUILD                3. READ
       ───────────                 ────────                ───────

   SmallSignalStage × 2 or 3 ──┐
     gm, g, c of each stage    │                       ┌─▶ poles ──────────────────┬─▶ damping
   CompensationScheme row ─────┤   one current         │        right half plane?  │
     who inverts, where the    │   equation per node   │                           ▼
     caps go                   ├─▶                  ──▶┤                       ┌─▶ phase_margin_deg
   caps, CL ───────────────────┤   (G + s·C)·v = b     │                       │   (worst crossing)
   optional: series resistors, │                       └─▶ sweep ─▶ crossings ─┤
     mirror pole, Buffer,      │                           A(jω)    at 0 dB    └─▶ gbw_hz
     second half, CMFB ────────┘                                                   (first crossing)

The caller only sees the two ends.  It builds one
:class:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response.OpenLoopResponse` and
reads three attributes:

.. code-block:: python

   from circuitgenome.sizer.opamp.physics.loop import open_loop_response as olr

   loop = olr.OpenLoopResponse(
       olr.TWO_STAGE_MILLER,
       stages=(olr.SmallSignalStage(gm=51.96e-6, g=0.5e-6),
               olr.SmallSignalStage(gm=630e-6, g=10e-6)),
       caps_f=(2.857e-12,), cl_f=20e-12)

   loop.gbw_hz             # 2.543e6
   loop.phase_margin_deg   # 59.47
   loop.damping            # 1.0

This two-stage amplifier is the running example of the next two sections.

----

Step 1 — Describe the amplifier
-------------------------------

*This step answers: what is the smallest description of an amplifier that
still fixes its gain and phase?*

For small signals a gain stage is a current source :math:`g_m v_{in}` into
its own output node, where an output conductance :math:`g` and a capacitance
:math:`c` hang to ground.  Three records carry that description:

.. list-table::
   :header-rows: 1
   :widths: 28 72

   * - Record
     - What it describes
   * - :class:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response.SmallSignalStage`
     - One gain stage: its ``gm``, the conductance ``g`` and the parasitic
       capacitance ``c`` on its output.
   * - :class:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response.Buffer`
     - An optional source follower between the last gain stage and
       :math:`C_L`.
   * - :class:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response.CompensationScheme`
     - The wiring: which stages invert, and which two stage outputs each
       compensation cap joins.

What gm, g and c mean
~~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 10 46 44

   * - Symbol
     - What it is
     - In a real stage
   * - :math:`g_m`
     - Transconductance: the output current per volt at the stage's
       *input*.  630 µA/V (the same unit as 630 µS) means 1 mV in gives
       0.63 µA out.
     - The :math:`g_m` of the stage's signal transistor.
   * - :math:`g`
     - Output conductance: the current that leaks away from the output node
       per volt on *that node*.  It is :math:`1/R_{out}`.
     - For a plain common-source stage, the sum of the :math:`g_{ds}` of the
       transistors on the node (the driver and its load).
   * - :math:`c`
     - The capacitance from the output node to ground.
     - The gates and drains attached to the node.

At DC the stage's current :math:`g_m v_{in}` has nowhere to go but the leak,
so the output settles where :math:`g\,v_{out} = g_m v_{in}`.  The stage's DC
gain is therefore :math:`g_m/g`: a stage wants a large :math:`g_m` and a small
:math:`g`.  In the running example the two stages give 51.96/0.5 = 103.9 and
630/10 = 63, together a gain of 6547.

Gains are quoted in decibels, :math:`20\log_{10}` of the ratio: a gain of 1 is
0 dB, 10 is 20 dB, and 6547 is 76.3 dB.  0 dB is where the output is exactly
as large as the input, which is why Step 3 looks for the frequency where the
gain crosses it.

A compensation scheme is one row
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The module has no circuit written out per scheme.  A scheme is one
``CompensationScheme`` row, and three rows are defined:

.. list-table::
   :header-rows: 1
   :widths: 30 26 22 22

   * - Row
     - Later stages
     - Outer cap
     - Inner cap
   * - :data:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response.TWO_STAGE_MILLER`
     - 2nd inverts
     - n1 → n2, ``(0, 1)``
     - —
   * - :data:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response.NESTED_MILLER`
     - 2nd does not, 3rd inverts
     - n1 → n3, ``(0, 2)``
     - n2 → n3, ``(1, 2)``
   * - :data:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response.REVERSED_NESTED_MILLER`
     - 2nd inverts, 3rd does not
     - n1 → n3, ``(0, 2)``
     - n1 → n2, ``(0, 1)``

A row counts stages from ``0``, the input pair, while this page (like the
other theory pages) calls the stages 1, 2, 3 and their outputs ``n1``, ``n2``,
``n3``.  So the pair ``(0, 2)`` reads "from the first stage's output to the
third's", ``n1`` → ``n3``.  The input pair always inverts and is not listed.

Drawn out, the three rows are:

.. code-block:: text

   TWO_STAGE_MILLER

                 ┌──────────── Cc ─────────────┐
                 │                             │
   vin ──▷ gm1 ──┴── n1 ──▷ gm2 ───────────────┴── n2 ──┬──
                         (inverting)                    ═╧═ CL

   NESTED_MILLER — both caps end on the last output

                 ┌───────────────── Cc1 ─────────────────┐
                 │               ┌─────── Cc2 ───────────┤
                 │               │                       │
   vin ──▷ gm1 ──┴── n1 ──▷ gm2 ─┴── n2 ──▷ gm3 ─────────┴── n3 ──┬──
                          (non-inverting)  (inverting)            ═╧═ CL

   REVERSED_NESTED_MILLER — both caps start at the first output

                 ┌───────────────── Cc1 ─────────────────┐
                 ├─────── Cc2 ───┐                       │
                 │               │                       │
   vin ──▷ gm1 ──┴── n1 ──▷ gm2 ─┴── n2 ──▷ gm3 ─────────┴── n3 ──┬──
                            (inverting)  (non-inverting)          ═╧═ CL

In all three rows every cap spans a path that inverts once: :math:`C_c` and
RNMC's :math:`C_{c2}` span one inverting stage, and each :math:`C_{c1}` spans
one inverting and one non-inverting stage.  That is what makes each of them a
Miller cap, feeding back with the sign that stabilizes.  The builder does not
check this; it wires whatever the row says.

A row also carries a flag, ``near_crossings_count``.  It does not change the
circuit, only how the phase margin is read; see
:ref:`open-loop-phase-margin-rules`.

----

Step 2 — Build the equations
----------------------------

*The previous step said what the amplifier is made of.  This step answers:
what are the numbers in* :math:`G`, :math:`C` *and* :math:`b`\ *?*

The equation :math:`(G + sC)\,v = b` is Kirchhoff's current law, written once
per node.  The first subsection writes it by hand for the smallest circuit
that shows every rule.  The second does the same for the two-stage example.

.. _open-loop-kcl-by-hand:

One current equation per node, by hand
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Take two conductances and a source that pushes 1 mA into the first node:

.. code-block:: text

   1 mA pushed in
         │
         ▼
      node 0 ───[ g1 = 1 mS ]─── node 1 ───[ g2 = 1 mS ]─── ground (0 V)

A conductance is a resistor described by how easily it passes current,
:math:`g = 1/R`, so 1 mS is a 1 kΩ resistor.  ``g1`` and ``g2`` are only
labels for the two parts.  The unknowns are the two node voltages,
:math:`V_0` and :math:`V_1`.  Ground is fixed at 0 V, so it is not an unknown
and gets no equation.  Nodes, rows and columns are counted from 0 in this
subsection, the way ``Network.node()`` numbers them.

Two rules are enough:

1. **The current through one part.**  For a conductance :math:`g` between
   points A and B, the current flowing from A to B is :math:`g\,(V_A - V_B)`.
   With 2 V on A and 1 V on B, a 1 mS part carries 1 mS × (2 − 1) V = 1 mA.
2. **Kirchhoff's current law at one node.**  Current cannot pile up on a
   node: the currents leaving it, through every part that touches it, add up
   to the current pushed in from outside.

Rule 2 is written once per node, using Rule 1 for each part on that node:

.. math::

   \begin{aligned}
   \text{node 0}&:\; g_1(V_0 - V_1) = 1\ \text{mA}\\
   \text{node 1}&:\; g_1(V_1 - V_0) + g_2V_1 = 0
   \end{aligned}

``g1`` is in both equations.  It has two ends: one is on node 0, so its
current is a term of node 0's equation, and the other is on node 1, so the
same current is a term of node 1's equation, with the sign flipped (what
leaves node 0 through ``g1`` arrives at node 1).  ``g2`` has only one end on
a node with an equation, so it appears once.

**Every current is written as leaving.**  Nobody knows which way each current
really flows when the equations are written, because the voltages are still
unknown.  That does not matter.  "Leaving" is a bookkeeping convention: for
every part on a node, the term is always

.. math::

   g \times (V_{\text{this node}} - V_{\text{other end}})

If the current really leaves, this number comes out positive; if it really
enters, it comes out negative.  A leaving current of −1 mA is 1 mA entering.
Writing every current as *entering* instead would flip every sign, which is
the same equation times −1 and has the same solution.  The one requirement is
to use one convention for every part on every node.  The module uses
"leaving", which is why the cells on a table's diagonal are positive and the
others negative.

Now multiply out the brackets and sort the terms by the voltage they
multiply.  The numbers in front of the voltages form the table :math:`G`, and
the right-hand sides form :math:`b`:

.. code-block:: text

        G (mS)          v         b (mA)
     [  1   −1 ]     [ V0 ]      [ 1 ]      ← node 0's equation
     [ −1    2 ]  ·  [ V1 ]  =   [ 0 ]      ← node 1's equation
       V0   V1

A **row** is one node's equation, and a **column** is one node's voltage.
The cell in row 1, column 0 says: in node 1's equation, −1 mA leaves per volt
on node 0.  Each cell traces back to one part:

.. list-table::
   :header-rows: 1
   :widths: 22 14 64

   * - Cell (row, column)
     - Value
     - Where it comes from
   * - (0, 0)
     - +1 mS
     - ``g1``, in node 0's equation, times :math:`V_0`
   * - (0, 1)
     - −1 mS
     - ``g1``, in node 0's equation, times :math:`V_1`
   * - (1, 0)
     - −1 mS
     - ``g1``, in node 1's equation, times :math:`V_0`
   * - (1, 1)
     - +1 mS
     - ``g1``, in node 1's equation, times :math:`V_1`
   * - (1, 1) again
     - +1 mS more
     - ``g2``, in node 1's equation, times :math:`V_1`

A part between two nodes is in two equations and multiplies two voltages in
each: four cells.  A part to ground is in one equation and multiplies one
unknown voltage: one cell.  Cell (1, 1) reads 2 mS because two parts hang on
node 1 and each carries away 1 mS per volt on it.  No single part writes
2 mS; the two contributions are added.

Solving the two equations gives :math:`V_0 = 2` V and :math:`V_1 = 1` V.
Putting those back into node 1's two terms shows the convention at work:

.. list-table::
   :header-rows: 1
   :widths: 10 40 14 36

   * - Part
     - Written as leaving node 1
     - Value
     - What really happens
   * - ``g1``
     - 1 mS × (:math:`V_1 - V_0`) = 1 mS × (1 − 2) V
     - −1 mA
     - 1 mA enters node 1 from node 0
   * - ``g2``
     - 1 mS × (:math:`V_1 - 0`) = 1 mS × 1 V
     - +1 mA
     - 1 mA leaves node 1 to ground

The two add up to zero.  Both were written as leaving, and the solution shows
that one of them enters.

The two −1 cells are not optional.  Without them the equations give
:math:`V_0 = 1` V and :math:`V_1 = 0` V: each node would see ``g1`` as if its
far end were grounded.

**A capacitor is stamped the same way.**  Its current is its capacitance times
how fast the voltage across it changes.  For a signal that varies as
:math:`e^{st}` that rate is :math:`s` times the voltage, so Rule 1 becomes
:math:`s\,c\,(V_A - V_B)`: a capacitor acts as a conductance of value
:math:`s\,c`.  It produces the same four terms, and they are kept in a second
table, :math:`C`, because they are multiplied by :math:`s` later and the
terms in :math:`G` are not.

So :math:`G` and :math:`C` are not two sets of equations.  Row :math:`k` of
both belongs to the same node, and that node's one equation is

.. math::

   (\text{row } k \text{ of } G)\cdot v \;+\; s\,(\text{row } k \text{ of } C)\cdot v \;=\; b_k

At DC, :math:`s = 0` and :math:`G\,v = b` is the whole equation.

The two-stage example
~~~~~~~~~~~~~~~~~~~~~

The amplifier's equations are written the same way.  The one new part is a
transistor: its current :math:`g_m V_{ctrl}` leaves its output node, but it
depends on the voltage of a *different* node, its input.  With
:math:`V_{in} = 1`:

.. math::

   \begin{aligned}
   n_1&:\; g_{m1}V_{in} + g_1V_1 + sC_c(V_1 - V_2) = 0\\
   n_2&:\; g_{m2}V_1 + g_2V_2 + sC_LV_2 + sC_c(V_2 - V_1) = 0
   \end{aligned}

Sort every term by the voltage it multiplies and by whether it carries
:math:`s`, and move the input term to the right-hand side:

.. code-block:: text

           G (µS)                C (pF)                 v         b (µS)
   ⎛ [  0.5     0 ]        [  2.857  −2.857 ] ⎞     [ V1 ]     [ −51.96 ]
   ⎝ [ 630     10 ]  + s · [ −2.857  22.857 ] ⎠  ·  [ V2 ]  =  [    0   ]
        V1     V2              V1       V2

``b`` is the current pushed in from outside.  The input pair draws
:math:`g_{m1}V_{in}` *out* of ``n1``, so it pushes :math:`-g_{m1}` in.

The 630 in row 2, column 1 is the second stage's transistor: in ``n2``'s
equation, 630 µA leave per volt on ``n1``.  Its mirror cell, row 1 column 2,
is 0: no conductance or transistor makes ``n1``'s current depend on
:math:`V_2`, because a transistor works in one direction.  Reading row 2
across both tables gives back ``n2``'s equation,
:math:`(630 - 2.857s)V_1 + (10 + 22.857s)V_2 = 0`.

A quick check at :math:`s = 0`, where only :math:`G` is left: row 1 gives
:math:`V_1 = -51.96/0.5 = -103.9`, and row 2 gives
:math:`V_2 = -630 \cdot V_1/10 = +6547`, a DC gain of 76.3 dB.

One element, one stamp
~~~~~~~~~~~~~~~~~~~~~~

Nobody types these matrices.
:class:`~circuitgenome.sizer.network.nodal.Network` holds them,
and each circuit element is one call that writes ("stamps") its value into
the right cells:

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Call
     - What it writes
   * - ``conductance(i, j, g)``
     - :math:`+g` at ``G[i, i]`` and ``G[j, j]``, :math:`-g` at ``G[i, j]``
       and ``G[j, i]``.  To ground (``j=None``): only ``G[i, i]``.
   * - ``cap(i, j, c)``
     - The same four cells, in ``C``.
   * - ``vccs(i, ctrl, gm)``
     - :math:`+g_m` at ``G[i, ctrl]``: a current :math:`g_m v_{ctrl}` drawn
       out of node ``i``.  This is a transistor.

The four cells of ``conductance`` and ``cap`` are the four terms found by hand
in :ref:`open-loop-kcl-by-hand`.  A transistor is one cell, and it is not
mirrored: its current is in one equation (its output node's) and depends on
one voltage (its control node's).

**Entries are collected first and added at the end.**  While the circuit is
being described nobody knows how many nodes it will have, so ``Network``
cannot fill a table yet.  It keeps two lists of ``(row, column, value)``
entries instead, ``_g`` and ``_c``, and each call appends to one of them.
They are separate lists because the entries of ``_c`` are multiplied by
:math:`s` later.  For the hand-worked circuit:

.. code-block:: python

   net = Network()
   node0, node1 = net.node(), net.node()
   net.conductance(node0, node1, 1e-3)   # g1: four entries
   net.conductance(node1, None, 1e-3)    # g2: one entry (None is ground)

   net._g
   # [(0, 0, 0.001), (1, 1, 0.001), (0, 1, -0.001), (1, 0, -0.001),   ← g1
   #  (1, 1, 0.001)]                                                   ← g2

``matrices()`` then makes the tables at their final size and adds every entry
to its cell with ``+=``.  Cell (1, 1) is in the list twice, so it ends at
1 mS + 1 mS = 2 mS: that ``+=`` is the "add up every current leaving the
node" of Kirchhoff's current law.

The same happens in the two-stage example.  The four cells in the :math:`C`
table above are the stamp of :math:`C_c` between ``n1`` and ``n2``;
:math:`C_L` adds only to ``C[n2, n2]``, which is why that cell reads
2.857 + 20 = 22.857.

On top of those three, one method adds each *part* of an amplifier.  For the
two-stage example the builder's calls amount to:

.. code-block:: python

   net = Network()
   n1 = net.input_stage(gm1, g1, c1)   # b[n1] = −gm1; g1 and c1 to ground
   n2 = net.stage(n1, gm2, g2, c2)     # G[n2, n1] = +gm2; g2 and c2 to ground
   net.branch(n1, n2, cc_f, 0.0)       # Cc between n1 and n2
   net.load(n2, cl_f, None)            # CL to ground on n2
   G, C, b = net.matrices()

The sign of a stage is the sign of its ``vccs``: drawing :math:`g_m v_{ctrl}`
*out* of the output node pulls it down when the input goes up, so ``+gm``
inverts and a non-inverting stage stamps ``−gm``.

:func:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response._half_circuit` makes
these calls for any row.  It adds the input stage, then one ``stage`` per
entry of ``scheme.inverting``, keeping each output node in a list; then one
``branch`` per entry of ``scheme.cap_nodes``, between the two listed nodes;
then the load on the last node.  A new scheme made of gain stages and caps
between their outputs needs one more row and no new code.

What the optional parts add
~~~~~~~~~~~~~~~~~~~~~~~~~~~

Each optional argument adds one unknown (one more row and column) per half:

.. list-table::
   :header-rows: 1
   :widths: 24 30 46

   * - Argument
     - Extra node
     - What is stamped
   * - a non-zero entry in ``comp_r``
     - the junction between a cap and its series resistor
     - The cap from the branch's start to the junction, and a conductance
       :math:`1/R` from the junction to its end.
   * - ``mirror_pole_hz``
     - a copy :math:`V_m` of the input of each non-inverting stage
     - :math:`V_m(1 + s/\omega_m) = V_{ctrl}`, and the stage is driven by
       :math:`V_m`: the stage's current passes through a current mirror
       first, which delays it by one pole.
   * - a stage's ``pole_hz``
     - a copy :math:`V_m` of the input of that inverting stage
     - The same stamp, at the pole of the cascode on the stage's signal
       device (:ref:`gmid-cascoded-stage`): the stage's current passes
       through the cascode first.
   * - ``buffer``
     - the follower's output
     - :math:`C_L` moves onto it, :math:`C_{gs}` links it to the follower's
       gate (the last stage's output), a current
       :math:`g_{m,f}(V_{gate} - V_{out})` drives it, and the buffer's ``g``
       hangs from it to ground.

So a buffered RNMC half with a resistor in both branches and a mirror has
3 + 2 + 1 + 1 = 7 unknowns.  Nothing in Step 3 changes with the size.

In the two-stage example, a 12.7 kΩ resistor in series with :math:`C_c`
(the value
:func:`~circuitgenome.sizer.opamp.physics.loop.compensation.nulling_resistor_ohm` gives)
makes the system 3×3, and moves the result from 2.54 MHz / 59.5° to
2.84 MHz / 90.4°: the resistor's zero lands on the output pole and cancels
it.

Two more arguments, the second half of a fully-differential amplifier and its
common-mode feedback, are covered in :ref:`open-loop-fully-differential`.

----

Step 3 — Read the loop
----------------------

*The previous step produced three arrays.  This step answers: what do they
say about stability?*

Two things are computed from :math:`G`, :math:`C` and :math:`b`: the
**poles**, once, when the object is built; and a **frequency sweep**, only
when ``gbw_hz`` or ``phase_margin_deg`` is first read.  A search that only
reads ``damping``, or the phase margin of a loop with a right-half-plane
pole, never pays for the sweep.

Poles and damping
~~~~~~~~~~~~~~~~~

The poles are the values of :math:`s` at which :math:`(G + sC)` cannot be
solved, :math:`\det(G + sC) = 0`.  Numerically they are the eigenvalues of
:math:`-C^{-1}G`
(:func:`~circuitgenome.sizer.network.nodal.circuit_poles`).  A
:math:`C` that cannot be inverted first has the directions in which it is
zero solved out (:ref:`open-loop-singular-c`).  For the two-stage example
the poles are −432.5 Hz and −5.12 MHz, both real.

A pole :math:`p = \sigma + j\omega` is a rate.  Left alone after a
disturbance, the circuit's voltages move as a sum of :math:`e^{pt}` terms, one
per pole, and the pole's position says what its term does:

.. list-table::
   :header-rows: 1
   :widths: 26 30 44

   * - The pole
     - Where it is drawn
     - What its term does
   * - real part :math:`\sigma < 0`
     - the **left half plane**
     - Dies away, faster the further left the pole is.  Stable.
   * - real part :math:`\sigma > 0`
     - the **right half plane**
     - Grows without limit.  The amplifier is unstable by itself.
   * - imaginary part :math:`\omega \ne 0` (always as a pair
       :math:`\sigma \pm j\omega`)
     - off the horizontal axis
     - Rings at :math:`\omega` while it dies away or grows.

The "plane" is the plot of all poles, with the real part on the horizontal
axis and the imaginary part on the vertical one.  "Left half plane" and
"right half plane" are only names for the sign of the real part.  The
example's pole at −432.5 Hz is a term that dies away with a time constant of
:math:`1/(2\pi \cdot 432.5) = 0.37` ms.  The third row of the worked examples
below has a pair at +0.92 ± j128 MHz, in the right half plane.

These are the poles of the amplifier itself, before any external feedback is
closed around it.  The compensation caps already close loops *inside* it,
which is how a pole pair, or a right-half-plane pole, can appear.  So the
poles and the phase margin answer two different questions.  The poles say
whether the amplifier is already unstable on its own.  The phase margin says
how much room is left once feedback is closed around it.

:attr:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response.OpenLoopResponse.damping`
drops the slowest (dominant) pole and returns the lowest
:math:`\zeta = -\mathrm{Re}(p)/|p|` among the rest: 1 for a real pole, between
0 and 1 for a pair that rings, below 0 for a pole in the right half plane.
The two-stage example has one real pole left, so it reads 1.0.

The sweep and the 0 dB crossings
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**One frequency, one solve.**  To ask what the amplifier does to a sine wave
at the frequency :math:`\omega`, put :math:`s = j\omega`.  The table
:math:`G + j\omega C` is then plain (complex) numbers, and solving for
:math:`v` is ordinary linear algebra.  Because :math:`V_{in} = 1`, the output
entry of :math:`v` *is* the gain, and that one complex number holds both
readings: its size is how much the signal grows, and its angle is how far it
is delayed.  At 1 kHz the example gives :math:`A = 1031 - j2386`: a size of
2599, which is 68.3 dB, at an angle of −66.6°.

:func:`~circuitgenome.sizer.network.frequency_response.loop_gain` does
this for every frequency in one call.  It stacks one copy of the system per
frequency (4000 systems of 2×2 for the example), solves them together, and
keeps the output entry of each solution: one node's voltage, or the
difference of two for a fully-differential amplifier.  It then multiplies by
the sign of the DC gain so that :math:`A(0) > 0`, so the phase starts at 0°
and falls from there.

:func:`~circuitgenome.sizer.network.frequency_response.gain_sweep` picks the
frequencies: 4000 log-spaced points from two decades below the lowest corner
to two decades above the highest.  The corners are the poles and the nominal
crossover :math:`g_{m1}/C_c` (the outer cap).  For the example that is
4.3 Hz to 512 MHz, each point 0.47 % above the one before.

:func:`~circuitgenome.sizer.network.frequency_response.zero_db_crossings` then finds
every place the gain changes sign in dB between two neighbouring points, and
pins each one down by re-solving between them (three false-position steps),
so the answer does not depend on the sweep's spacing.  For the two-stage
example there is one crossing:

.. code-block:: text

     1 kHz     68.3 dB    −66.6°
   100 kHz     29.0 dB    −91.0°
     2.543 MHz  0.0 dB   −120.5°   ← 0 dB crossing: PM = 180° − 120.5° = 59.5°

:attr:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response.OpenLoopResponse.gbw_hz`
is the **first** crossing, the one an AC bench reports.

The closed forms say 2.895 MHz and 60.0° for this amplifier.  The model's
crossing is 12 % lower, because the output pole at 5.12 MHz is already
bending the gain down there.  The phase adds up as 90° from the dominant
pole, 26.4° from the output pole and 4.1° from :math:`C_c`'s
right-half-plane zero at 35.1 MHz.  Here the lower crossing and the zero
nearly cancel in the phase margin; in general they do not.

.. _open-loop-phase-margin-rules:

The phase margin, and its edge cases
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

:attr:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response.OpenLoopResponse.phase_margin_deg`
is the **worst** margin over every crossing, not the margin at the first one.
A lightly damped pole pair can lift the gain back above 0 dB after the phase
has passed −180°, and that later crossing has a negative margin.

Two questions decide what comes back, the same for every row:

.. list-table::
   :header-rows: 1
   :widths: 34 33 33

   * - Right-half-plane pole?
     - Gain reaches 0 dB?
     - Phase margin
   * - no
     - yes
     - worst margin
   * - no
     - no
     - ``None``
   * - yes
     - yes
     - ``0.0``
   * - yes
     - no
     - ``0.0``

The ``near_crossings_count`` flag is set on the two Miller rows.
Past the first crossing, once the gain has dropped more than 0.5 dB under
0 dB, any stretch where it climbs back to within 0.5 dB counts as a crossing
too, and its sweep points join the "worst margin"
(:func:`~circuitgenome.sizer.network.frequency_response.near_crossing_margins`).
The reason is the model's accuracy: it and SPICE agree on the height of such
a peak only to 0.07–0.45 dB, so a peak at −0.3 dB in the model can be a real
second crossing in the circuit.

A ten-point example shows the three conditions the function applies.  The
first crossing is at :math:`\omega = 9` (any unit):

.. code-block:: text

     ω    gain (dB)   phase    past   dipped   near    margin
     5      4.0        −95°     no      no      no
     8      1.0       −100°     no      no      no
    10     −0.2       −104°    yes      no      no
    12     −1.5       −110°    yes     yes      no
    15     −2.5       −125°    yes     yes      no
    20     −1.2       −150°    yes     yes      no
    28     −0.45      −168°    yes     yes     yes      12°
    31     −0.40      −171°    yes     yes     yes       9°
    34     −0.48      −176°    yes     yes     yes       4°
    40     −3.0       −185°    yes     yes      no

- **past**: the point is after the first crossing.
- **dipped**: the gain has been more than 0.5 dB under 0 dB at least once
  since then.  This switches on at :math:`\omega = 12` and stays on.
- **near**: dipped, and the gain is now back within 0.5 dB under 0 dB.

The point at :math:`\omega = 10` is also within 0.5 dB of 0 dB, but it is the
gain still on its way down from the first crossing, not a peak coming back.
``dipped`` is what leaves it out.  The function returns the margins
:math:`180° + \text{phase}` of the three near points, 12°, 9° and 4°, and the
phase margin takes the lowest of those and the real crossings.

Numerical guards
~~~~~~~~~~~~~~~~

Four small rules keep the numerics from inventing or hiding a result:

.. list-table::
   :header-rows: 1
   :widths: 34 66

   * - Rule
     - Why
   * - A stage's output conductance is floored at :math:`10^{-9} g_m`
       (:func:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response._floored`).
     - A zero conductance would make the DC gain infinite.  The floor keeps
       it finite without moving anything near the crossing.
   * - Each direction in which :math:`C` is zero is solved out before the
       eigenvalues are taken
       (:func:`~circuitgenome.sizer.network.nodal.circuit_poles`).
     - A node with no capacitance is a pole at infinity.  Solving it out
       removes that pole exactly and leaves the others as they are
       (:ref:`open-loop-singular-c`).
   * - The right-half-plane test ignores a pole below :math:`10^{-12}` of the
       fastest one
       (:func:`~circuitgenome.sizer.network.nodal.has_rhp_pole`).
     - With floored conductances the dominant pole is so slow that its sign
       is round-off.  It would otherwise read as an unstable loop.  The next
       subsection works this through.
   * - The phase is unwrapped along the sweep.
     - The phase can then pass −180° without jumping by 360°, so a late
       crossing reads as the negative margin it is.

Why the right-half-plane test ignores the slowest poles
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

:func:`~circuitgenome.sizer.network.nodal.has_rhp_pole` counts a
pole as unstable only if it passes two tests:

.. list-table::
   :header-rows: 1
   :widths: 8 40 52

   * - Test
     - Code
     - What it asks
   * - A
     - ``p.real > 1e-9 * abs(p)``
     - Is the real part positive by more than rounding?  A pole meant to sit
       exactly on the vertical axis computes with a real part of plus or
       minus almost nothing.
   * - B
     - ``abs(p) > 1e-12 * abs(fastest pole)``
     - Is the pole large enough, next to the fastest one, for its sign to be
       trusted at all?

Test B is there because a computer keeps about 16 significant digits of a
number.  A calculator that keeps 4 digits stores 5,124,000 as
5.124 × 10⁶ and cannot tell it from 5,124,300: next to that number, anything
smaller than about 1000 is lost.  The eigenvalue routine computes all the
poles together, so every pole can come back with an error sized for the
*largest* one.  A pole far smaller than that error has no reliable sign.

The two-stage example with both output conductances left at zero shows it.
The floor sets them to :math:`10^{-9}` of each :math:`g_m`, a DC gain of
:math:`10^{18}`, and the poles are:

.. list-table::
   :header-rows: 1
   :widths: 46 54

   * - Quantity
     - Value
   * - Fastest pole
     - −5.01 MHz
   * - Dominant pole, :math:`g_1g_2/(g_{m2}C_c)`
     - −2.9 × 10⁻¹² Hz
   * - Where 16 digits of the fastest pole end
     - about 10⁻⁹ Hz, several hundred times the dominant pole
   * - Cut-off of test B, :math:`10^{-12}` of the fastest pole
     - 5 × 10⁻⁶ Hz

The dominant pole is far below the cut-off, so test B drops it and the loop
is not called unstable on the strength of a rounding error.  Nothing else is
affected: the pole is 18 decades below the crossing, and the loop reads
2.581 MHz and 58.6°.

.. _open-loop-singular-c:

When :math:`C` cannot be inverted
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The two-stage example with its 12.7 kΩ resistor, as Step 2 built it, has no
capacitance on ``n1``.  The only capacitor touching ``n1`` is then
:math:`C_c`, whose other end is the junction.  So the rows of ``n1`` and the
junction in :math:`C` are exact negatives of each other, :math:`C` cannot be
inverted, and :math:`-C^{-1}G` does not exist.

The circuit reason is simple.  Move ``n1`` and the junction up together by
the same voltage: nothing changes across :math:`C_c`, so no capacitor current
flows anywhere.  In that direction the circuit has no capacitance at all, and
the sum of the two nodes' current equations has no :math:`s` in it.  It holds
at every instant, like an equation of a resistor network.

:func:`~circuitgenome.sizer.network.nodal.circuit_poles` finds such
directions without knowing the circuit.  It splits :math:`C` by its singular
values, :math:`C = U \Sigma V^T` (:math:`U` and :math:`V` turn the
coordinates, :math:`\Sigma` is diagonal), and counts a singular value as zero
when it is below numpy's rank tolerance: the matrix size times
:math:`\epsilon` times the largest one.  In the turned coordinates the
equations split in two, the second block row being the zero directions:

.. math::

   \begin{bmatrix} G_{11} + s\Sigma_1 & G_{12} \\ G_{21} & G_{22} \end{bmatrix}
   \begin{bmatrix} w_1 \\ w_2 \end{bmatrix} = 0

The second block row has no :math:`s`, so :math:`w_2 = -G_{22}^{-1}G_{21}w_1`.
Putting that into the first row leaves
:math:`(G_{11} - G_{12}G_{22}^{-1}G_{21} + s\Sigma_1)\,w_1 = 0`, and the poles
are the eigenvalues of :math:`-\Sigma_1^{-1}(G_{11} - G_{12}G_{22}^{-1}G_{21})`.
For the example that is a 2×2 system with poles −432.5 Hz and −5.09 MHz.

The pole at infinity is real, just out of reach.  With 5 fF on ``n1`` the
poles are −432.5 Hz, −5.09 MHz and −2.52 GHz.  The third is the 5 fF charging
through the resistor, near :math:`1/(2\pi R \cdot 5\,\text{fF})` = 2.5 GHz,
and it moves out without limit as the 5 fF shrinks, while the other two stay
put.  Solving the direction out loses nothing the amplifier's response can
show.

Two other ways in would go wrong:

- **Padding** :math:`C` with a tiny capacitance on every node makes it
  invertible, but turns the pole at infinity into a real pole at about
  :math:`1/(R \times \text{the tiny cap})`, many decades above the rest.
  Test B's arithmetic then applies to it: next to that pole the slow ones
  come back as round-off, with either sign, and a positive one reads as a
  right-half-plane pole and a 0.0 margin.  The model did this before
  issue #308.
- **Waiting for the inverse to fail** misses some cases.  With resistors on
  both caps of an RNMC loop and no capacitance on ``n1``, the zero direction
  spans ``n1`` and both junctions, their entries do not cancel exactly, and
  :math:`C` can come out invertible by round-off, with a condition number
  above 10¹⁵ instead of infinity.  The singular values still show the zero.

One corner is left.  Solving out the junction subtracts terms of size
:math:`1/R` that cancel, which leaves an error of about
:math:`\epsilon/(R\,C_c)` on the poles.  With both output conductances
floored, as in the previous subsection, that error passes test B's cut-off
for a resistor under about 2.5 Ω, and the dominant pole's sign is round-off
again.  A compensation resistor is sized near :math:`1/g_m`, hundreds of ohms
or more.

----

Worked examples
---------------

One RNMC amplifier, four outcomes.  The circuit is the fixture
:doc:`rnmc_stability` works through: :math:`g_{m1}` = 169 µA/V,
:math:`g_{m3}` = 1730 µA/V, output conductances 0.5, 15 and 37 µA/V, 1 fF on
``n1`` and 160 fF on ``n2``, :math:`C_{c1}` = 500 fF, :math:`C_{c2}` = 125 fF
and :math:`C_L` = 2 pF, with bare caps and no mirror or buffer.  Only
:math:`g_{m2}` changes between the first three rows:

.. list-table::
   :header-rows: 1
   :widths: 12 18 22 10 10 8 20

   * - :math:`g_{m2}`
     - Pole pair
     - 0 dB crossings (margin there)
     - ``gbw_hz``
     - ``phase_margin_deg``
     - ``damping``
     - Reading
   * - 1500 µA/V
     - −91.7 ± j300 MHz
     - 55.3 MHz (82.2°)
     - 55.3 MHz
     - **82.2°**
     - 0.29
     - One crossing and a wide margin.  Only :math:`\zeta` shows the pair
       still rings.
   * - 600 µA/V
     - −25.0 ± j197 MHz
     - 60.0 MHz (80.7°), 163.8 MHz (46.0°), 214.5 MHz (−44.7°)
     - 60.0 MHz
     - **−44.7°**
     - 0.13
     - The pair's peak lifts the gain back above 0 dB.  The first crossing
       alone would have read 80.7°.
   * - 250 µA/V
     - +0.92 ± j128 MHz
     - 156.1 MHz
     - 156.1 MHz
     - **0.0**
     - −0.007
     - The pair is in the right half plane.  No margin is read off the
       crossing.
   * - 1500 µA/V, every output conductance raised to 1 mA/V
     - none (three real poles)
     - none
     - ``None``
     - ``None``
     - 1.0
     - The DC gain is −7.2 dB, so the gain never reaches 0 dB.

A weaker second stage damps the pair less: :math:`\zeta` falls from 0.29
through 0.13 to below zero.  The phase margin does not fall smoothly with
it.  It stays near 80° until the peak reaches 0 dB, and then drops to a
negative value at once.  That is why the sizer's RNMC search
(:func:`~circuitgenome.sizer.opamp.physics.loop.rnmc.stabilize_rnmc`) asks for
a damping target as well as a phase margin.

These numbers, and the two-stage ones above, are not from a sizing run.  They
are what ``OpenLoopResponse`` returns for the inputs stated, and
``tests/test_rnmc.py::test_docs_open_loop_model`` checks every one of them.

----

.. _open-loop-fully-differential:

Fully-differential amplifiers
-----------------------------

*This section answers: what changes when the amplifier has two halves?*

``comp_r`` has one entry per half.  One entry builds a single-ended
amplifier.  Two entries build both halves into the **same** network
(:func:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response._amplifier_network`):
the ``p`` half is driven by :math:`+g_{m1}/2`, the ``n`` half by
:math:`-g_{m1}/2`, and the gain is read as the difference of the two outputs.

Without a ``cmfb`` argument the two halves share no node, and the result is
the average of the two halves' gains.  ``cmfb=(gm_c, pole_hz)`` adds the
common-mode feedback as one more node: it follows the average of the two
outputs behind one pole, and injects a current :math:`g_{m,c}` times that
average into *both* first-stage nodes.

With the two-stage example as each half:

.. list-table::
   :header-rows: 1
   :widths: 46 18 18 18

   * - Halves
     - ``gbw_hz``
     - ``phase_margin_deg``
     - ``damping``
   * - one half, single-ended
     - 2.543 MHz
     - 59.5°
     - 1.0
   * - two matched halves, no CMFB
     - 2.543 MHz
     - 59.5°
     - 1.0
   * - two matched halves, CMFB (50 µA/V, pole at 20 MHz)
     - 2.543 MHz
     - 59.5°
     - 0.53
   * - ``p`` bare, ``n`` with the 12.7 kΩ resistor, no CMFB
     - 2.588 MHz
     - 75.6°
     - 1.0
   * - ``p`` bare, ``n`` with the 12.7 kΩ resistor, same CMFB
     - 2.612 MHz
     - 71.4°
     - 0.76

Three things to read from it:

- **Matched halves give exactly the single half's gain.**  The difference of
  the outputs contains no common mode, so the CMFB does not move the GBW or
  the margin at the crossing.
- **Mismatched halves are coupled by the CMFB.**  A differential input now
  moves the output common mode, the CMFB feeds that back into both halves,
  and the mismatch turns part of it into a differential signal again.  Here
  that costs 4.2° of the mismatched pair's margin.
- **The pole list is the whole network's.**  The CMFB loop's own poles are in
  it even when the halves match, so ``damping`` falls from 1.0 to 0.53 in the
  third row.  A CMFB loop with a right-half-plane pole also makes
  ``phase_margin_deg`` read ``0.0``: with a CMFB of 500 µA/V and a pole at
  0.5 MHz, the matched pair reads 2.543 MHz and ``0.0``.

The CMFB values in this table are illustrative.  In the sizer they come from
the CMFB devices, as ``cmfb_coupling`` on
:class:`~circuitgenome.sizer.opamp.physics.extract.stage_chain.StageChain`, read
off a network of those devices (:ref:`open-loop-named-nets`).

----

.. _open-loop-named-nets:

Whole transistors on named nets
-------------------------------

*This section answers: how does the same* ``Network`` *solve a piece of the
real circuit?*

The open-loop model draws each gain stage as one ``vccs``.  Two readings of
the sized circuit write every transistor of the netlist instead: the
single-ended CMRR and PSRR\ :sup:`+`, from the whole circuit
(:func:`~circuitgenome.sizer.opamp.physics.extract.rejection._se_rejection_db`),
and the CMFB coupling above, from the ``cmfb`` slot's devices
(:func:`~circuitgenome.sizer.opamp.physics.extract.cmfb_coupling.cmfb_coupling`).
They build the same
:class:`~circuitgenome.sizer.network.nodal.Network`, with four more
things:

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Call
     - What it does
   * - ``node(name)``
     - Adds a node that later calls address by its net name, as the netlist
       does.  ``named`` maps each name to its index.
   * - a name no node was given
     - A net *held* at a known voltage: a rail, a driven input.  It has no
       equation, and a current that depends on its voltage moves to ``b``:
       :math:`x\,V` leaving a node is :math:`-x\,V` pushed in.  It is ground
       unless a stimulus drives it.
   * - ``solve(stimuli)``
     - One ``{net: volts}`` per drive of the held nets.  ``b`` gets one
       column per stimulus, and one solve gives the node voltages for all of
       them.
   * - ``mosfet(d, g, s, gm, gds, b=, gmb=)``
     - A transistor's small-signal drain current,
       :math:`g_m v_{gs} + g_{ds} v_{ds} + g_{mb} v_{bs}`, which leaves the
       drain and enters the source.

**The transistor stamp.**  A gain stage's source sits on a rail, so its
current is one ``vccs`` cell (`One element, one stamp`_).  A transistor
whose source is a node of its own, such as a differential pair's tail, also
changes its source's equation.  Each of the three terms is a current
:math:`x\,(V_{ctrl} - V_s)`, controlled by one terminal's voltage against
the source's.  It leaves the drain, :math:`+x` at ``(d, ctrl)`` and
:math:`-x` at ``(d, s)``, and enters the source, the same two cells of the
source's row with their signs flipped.  The :math:`g_{ds}` term's control
is the drain itself, so it writes the four cells of a conductance between
drain and source.  The sign convention lives in this one method.

**One drain, two stimuli.**  A common-source stage: the gate on ``in``, the
source on ``gnd!``, and a 10 kΩ resistor from ``vdd!`` to the drain,
``out``.  Only ``out`` is a node:

.. code-block:: python

   net = Network()
   net.node("out")
   net.mosfet("out", "in", "gnd!", 1e-3, 10e-6)   # gm = 1 mS, gds = 10 µS
   net.conductance("vdd!", "out", 1 / 10e3)       # the resistor, 100 µS
   stimuli = ({"in": 1.0}, {"vdd!": 1.0})
   G, _, b = net.matrices(stimuli)
   # G = [[110 µS]]            gds + 1/R
   # b = [[-1000, 100]] µA     the gate pulls gm·1 V out; the rail pushes 1 V/R in
   net.solve(stimuli)
   # [[-9.091, 0.9091]]        out per volt on in, and per volt on vdd!

The gain from ``in`` is :math:`-g_m/(g_{ds} + 1/R)`, and the supply reaches
``out`` through the divider of :math:`1/R` and :math:`g_{ds}`.  ``gnd!`` is
in neither stimulus, so it stays at 0 V.

The rejection solve has three stimuli: the first input alone (:math:`A_{dm}`),
both inputs together (:math:`A_{cm}`) and ``vdd!`` (:math:`A_{vdd}`), each
at 1 V, read off one solve.  The CMFB coupling drives both outputs at 1 V in
one stimulus, and takes its pole from the same ``G`` and ``C``
(:func:`~circuitgenome.sizer.network.nodal.circuit_poles`).

----

Where the sizer uses it
-----------------------

.. list-table::
   :header-rows: 1
   :widths: 34 26 40

   * - Caller
     - Row
     - What it does
   * - :meth:`~circuitgenome.sizer.opamp.physics.loop.compensation.CompensationRules.solve`
     - all three
     - Builds the model the way each scheme is read, for the metrics and the
       RNMC search.  Every row solves both halves in one network, coupled by
       the CMFB.
   * - :func:`~circuitgenome.sizer.opamp.physics.evaluate.metrics.evaluate_metrics`
     - all three
     - Reports the sized design's GBW and phase margin, through
       ``CompensationRules.solve``.
   * - :func:`~circuitgenome.sizer.opamp.physics.refine.two_stage.two_stage_replan`
     - ``TWO_STAGE_MILLER``
     - Raises :math:`g_{m1}`, then :math:`g_{m2}`, until the model meets the
       GBW and phase-margin specs the closed forms were sized for.
   * - :func:`~circuitgenome.sizer.opamp.physics.loop.rnmc.stabilize_rnmc`
     - ``REVERSED_NESTED_MILLER``
     - Raises :math:`g_{m2}` until ``damping`` reaches its target and the
       phase margin meets the spec.

Where the numbers in a ``SmallSignalStage`` come from — each stage's ``gm``,
output conductance and node capacitance on the sized circuit — is the job of
:mod:`~circuitgenome.sizer.opamp.physics.extract.stage_chain`, not of this module.

How the pieces call each other
------------------------------

.. code-block:: text

   OpenLoopResponse(scheme, stages, caps_f, cl_f, ...)
   │
   ├─ at construction
   │    ├─ _floored                   floor each output conductance
   │    ├─ _amplifier_network         one half, or two halves plus the CMFB node
   │    │    └─ _half_circuit         wire one half as the row says
   │    │         └─ Network          input_stage, stage, branch, load
   │    │              └─ cap, conductance, vccs  →  matrices()  →  G, C, b
   │    └─ circuit_poles              eigenvalues of −C⁻¹G, C's zero directions solved out
   │
   ├─ .damping                        poles only
   │
   ├─ .gbw_hz                         first crossing
   │    └─ zero_db_crossings          every 0 dB crossing, refined   (run once)
   │         └─ gain_sweep            4000-point gain and phase      (run once)
   │              └─ loop_gain        solve (G + jω·C)·v = b
   │
   └─ .phase_margin_deg               worst crossing
        ├─ has_rhp_pole               unstable → 0.0
        ├─ zero_db_crossings          (shared with .gbw_hz)
        └─ near_crossing_margins      only when the row's near_crossings_count is set

Reference
---------

Describing the amplifier
~~~~~~~~~~~~~~~~~~~~~~~~

.. autoclass:: circuitgenome.sizer.opamp.physics.loop.open_loop_response.SmallSignalStage
   :no-index:

.. autoclass:: circuitgenome.sizer.opamp.physics.loop.open_loop_response.Buffer
   :no-index:

.. autoclass:: circuitgenome.sizer.opamp.physics.loop.open_loop_response.CompensationScheme
   :no-index:

.. autodata:: circuitgenome.sizer.opamp.physics.loop.open_loop_response.TWO_STAGE_MILLER
   :no-index:

.. autodata:: circuitgenome.sizer.opamp.physics.loop.open_loop_response.NESTED_MILLER
   :no-index:

.. autodata:: circuitgenome.sizer.opamp.physics.loop.open_loop_response.REVERSED_NESTED_MILLER
   :no-index:

The response
~~~~~~~~~~~~

.. autoclass:: circuitgenome.sizer.opamp.physics.loop.open_loop_response.OpenLoopResponse
   :members: gbw_hz, phase_margin_deg, damping
   :no-index:

Internals: building the circuit
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. autoclass:: circuitgenome.sizer.network.nodal.Network
   :members:
   :private-members: _stamp
   :no-index:

.. autofunction:: circuitgenome.sizer.opamp.physics.loop.open_loop_response._floored

.. autofunction:: circuitgenome.sizer.opamp.physics.loop.open_loop_response._half_circuit

.. autofunction:: circuitgenome.sizer.opamp.physics.loop.open_loop_response._amplifier_network

Internals: reading the loop
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. autofunction:: circuitgenome.sizer.network.nodal.circuit_poles
   :no-index:

.. autofunction:: circuitgenome.sizer.network.nodal.has_rhp_pole
   :no-index:

.. autofunction:: circuitgenome.sizer.network.frequency_response.loop_gain
   :no-index:

.. autofunction:: circuitgenome.sizer.network.frequency_response.gain_sweep
   :no-index:

.. autofunction:: circuitgenome.sizer.network.frequency_response.zero_db_crossings
   :no-index:

.. autodata:: circuitgenome.sizer.network.frequency_response.NEAR_CROSSING_DB
   :no-index:

.. autofunction:: circuitgenome.sizer.network.frequency_response.near_crossing_margins
   :no-index:

Scope
-----

- **Small signals at one bias point.**  The model is linear.  Slewing, swing
  limits and anything else large-signal are outside it.
- **One gm, one conductance and one capacitance per stage.**  A stage has no
  poles of its own, such as a cascode's internal node; the only extra pole a
  stage can carry is the current mirror's, and one ``mirror_pole_hz`` serves
  every non-inverting stage.
- **Caps between stage outputs.**  A row covers gain stages with caps, and
  optional series resistors, between their outputs.  A feedforward path, or a
  cap that lands on a cascode node, needs the row format extended.
- **Not the DC gain.**  The reported gain comes from
  :func:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.open_loop_gain_db`; this
  module reports GBW, phase margin and damping.
- **Not the verdict.**  SPICE verifies the final design.  The model is what
  the sizer can afford inside its search; :doc:`../prediction_error` shows
  how far its predictions land from the simulator.
- **Background.**  Poles, pole pairs and :math:`\zeta` from scratch, and the
  RNMC example in full: :doc:`rnmc_stability`.  The closed forms and what
  each leaves out: :doc:`two_stage_phase_margin` and
  :doc:`three_stage_phase_margin`.
