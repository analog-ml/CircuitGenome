Analytical Sizing Flow
======================

*Square-law equations and their step-by-step derivation.*

This page documents the complete analytical flow used by
:func:`~circuitgenome.sizer.opamp.sizer.size_circuit` to size a two-stage
Miller-compensated single-ended op-amp.  It covers the device model,
the five-step constraint derivation order, the CP-SAT integer
linearisation, and the post-sizing performance metric evaluation —
with a concrete numerical walkthrough using the values from
``examples/two_stage_se_specs/spec_generic.yaml``.

----

Scope and circuit topology
--------------------------

The sizer targets every op-amp topology template the synthesizer produces.

This page documents the **square-law (Shichman-Hodges)** analytical flow — quadratic
drain current in saturation, constant channel-length modulation coefficient λ, no
short-channel or velocity-saturation effects.  This flow is selected for the
card-less ``generic`` technology.  Deep-submicron **PTM nodes and foundry PDKs
(e.g. GF180MCU) use the gm/Id pipeline instead** (LUT-driven, deterministic
geometry — see `gm/Id model (PTM nodes)`_ below); a PTM/SPICE-model node without a
gm/Id LUT raises ``UnsupportedTechError``.  For those technologies the reported
performance numbers are **measured in ngspice** rather than computed from the
square-law equations below (see `Post-sizing performance metrics`_).

.. code-block:: text

   ibias ──► [Tail] ──► [Input pair + Load] ──► Rout1 ──┬──► [2nd stage] ──► out
                                                         │          ▲
                                                        Cc ─────────┘
                          Stage 1 dominant pole: ωp1 = 1/(Rout1·Cc)
                          Non-dominant pole (neglected): ωp2 ≈ gm2/CL

The five-step sizing flow in :func:`~circuitgenome.sizer.opamp.physics.plan.requirements.compute_requirements`
derives performance requirements in this order:

.. list-table::
   :header-rows: 1
   :widths: 5 25 70

   * - Step
     - From spec
     - Derives
   * - 1
     - ``cmrr_min_db``
     - :math:`g_{m1}` lower bound — only constraint independent of :math:`C_c`
       (fully-differential and telescopic-cascode chains; other single-ended
       chains find it on the sized circuit, see `CMRR re-size (single-ended)`_)
   * - 2
     - ``cl``, ``slew_rate_min_vps``
     - :math:`C_c`: the smallest stable value, :math:`C_L/4`, no higher than
       the slew-rate ceiling
   * - 3
     - ``gbw_min_hz``
     - :math:`g_{m1}` from :math:`C_c`; refines :math:`C_c` if CMRR pushed :math:`g_{m1}` up
   * - 4
     - ``gain_min_db``
     - :math:`g_{m2}` from the remaining gain budget after :math:`g_{m1}` is fixed
   * - 5
     - ``phase_margin_min_deg``
     - :math:`g_{m2}` from worst-case (grid-rounded) :math:`g_{m1}` — often the binding constraint

----

Device model
------------

Three square-law equations underpin the constraints below.  The first two are
implemented in :mod:`circuitgenome.sizer.devices.square_law_model`, the
third in :mod:`circuitgenome.sizer.opamp.physics.plan.requirements`, beside the one
function that uses it.

Transconductance
~~~~~~~~~~~~~~~~

.. math::

   g_m = \sqrt{2\,\mu C_{ox}\,\frac{W}{L}\,|I_{DS}|}

:func:`~circuitgenome.sizer.devices.square_law_model.gm` — ``mu_cox`` in A/V², ``w_um``
and ``l_um`` in µm, ``ids_a`` in A.

:math:`g_m` grows as the square root of gate area at a fixed :math:`I_{DS}`:
doubling :math:`W` (at fixed :math:`L`) gives :math:`\sqrt{2}\,\times\,g_m`,
not :math:`2\times`.  The :math:`g_m / I_{DS} = \sqrt{2\,\mu C_{ox} / (I_{DS}\,W/L)}`
ratio falls as current density increases — a key efficiency trade-off in
low-power design.

Output conductance
~~~~~~~~~~~~~~~~~~

.. math::

   g_d = \lambda\,|I_{DS}|

:func:`~circuitgenome.sizer.devices.square_law_model.gd` — λ (``lam``) in V\ :sup:`-1`.

λ is treated as a **constant**, independent of :math:`V_{DS}`.  In real
silicon λ falls with channel length and rises with :math:`|V_{DS}|`, so
the :math:`R_{out}` computed here is a first-order estimate.  Use cascode
stages or SPICE simulation when accurate :math:`R_{out}` is critical.

Stage output resistance
~~~~~~~~~~~~~~~~~~~~~~~

.. math::

   R_{out} = \frac{1}{g_{d,\text{top}} + g_{d,\text{bot}}}

:func:`~circuitgenome.sizer.opamp.physics.plan.requirements.rout` — parallel combination of the
upper (load) and lower (drive) transistors' output conductances.

For a PMOS input pair with NMOS active load (generic tech, λ\ :sub:`p`\ =0.05, λ\ :sub:`n`\ =0.04)
biased at :math:`I_{DS}` = 5 µA each:

.. math::

   R_{out,1} = \frac{1}{0.05 \times 5\,\mu\text{A} + 0.04 \times 5\,\mu\text{A}}
             = \frac{1}{0.45\,\mu\text{A/V}} = 2.22\,\text{M}\Omega

gm/Id model (PTM nodes)
~~~~~~~~~~~~~~~~~~~~~~~~

The single fitted :math:`(\mu C_{ox}, V_{th}, \lambda)` triple above cannot
capture moderate/weak inversion, velocity saturation, or
:math:`\lambda \propto 1/L` — so on deep-submicron PTM nodes the square-law
predictions diverge sharply from SPICE.  A technology that carries a
**gm/Id lookup table** (the ``gmid_lut`` field of
:class:`~circuitgenome.sizer.models.TechParams`, e.g. ``ptm45``) instead drives
sizing from a SPICE-characterized table indexed by :math:`(g_m/I_{DS}, L)`.

In this path the small-signal primitives :math:`g_m`, :math:`g_{ds}`,
:math:`V_{DS,sat}` and :math:`V_{GS}` are read from the table — most importantly
:math:`g_{ds} = g_m / (g_m/g_{ds})`, with the intrinsic-gain ratio
:math:`g_m/g_{ds}` a genuine function of :math:`L` rather than a constant
:math:`\lambda`.  Because :math:`I_{DS}` is fixed by KCL, a target :math:`g_m`
fixes :math:`g_m/I_{DS}` and the table yields :math:`I_{DS}/W \rightarrow W`
directly, so geometry is **computed, not searched** (no CP-SAT): a deterministic
forward pass with grid snapping, matched-pair symmetry, and exact current-mirror
ratios.

The model is selected per-tech by
:func:`~circuitgenome.sizer.opamp.sizer.size_circuit`, which routes a LUT-bearing tech to
the gm/Id pipeline (:class:`~circuitgenome.sizer.devices.gmid_model.GmIdModel`) and
the card-less ``generic`` tech to square-law
(:class:`~circuitgenome.sizer.devices.square_law_model.SquareLawModel`); the table interface is
:class:`~circuitgenome.sizer.devices.gmid_lut.GmIdLut` and the geometry pass is
:func:`~circuitgenome.sizer.opamp.gmid.size.geometry.assign_geometry_gmid`.  The square-law
flow described below is unchanged for the card-less generic tech.

----

Operating-point assignment
--------------------------

Reference: :func:`~circuitgenome.sizer.opamp.physics.plan.currents.assign_ids`, which
:func:`~circuitgenome.sizer.opamp.physics.plan.currents.assign_currents` runs for both
sizers before it sizes the first-stage load resistors; the two come back as a
:class:`~circuitgenome.sizer.opamp.physics.plan.currents.CurrentPlan`.

:math:`I_{DS}` for every transistor is determined by **KCL and the external
bias current** before any W/L is chosen.  This is the critical insight that
keeps the sizing problem tractable: because :math:`I_{DS}` is a known constant
for each device, the nonlinear :math:`g_m \geq g_{m,req}` constraint
linearises in W and L (see `CP-SAT integer linearisation`_).

.. list-table::
   :header-rows: 1
   :widths: 30 35 35

   * - Slot
     - :math:`I_{DS}` per transistor
     - Rationale
   * - ``input_pair``
     - :math:`I_{bias} / n` (n = number of same-type devices)
     - Tail current splits equally across the two input transistors
   * - ``load``
     - :math:`I_{bias} / n`
     - Mirror-image current from the input pair
   * - ``tail_current``
     - :math:`I_{bias}`
     - Carries the full tail current
   * - ``bias_gen``
     - :math:`I_{bias}`
     - Conservative estimate (one bias leg)
   * - ``second_stage``
     - :math:`I_{bias} \times \text{ratio}`
     - Set by ``second_stage_current_ratio`` in the spec (default 2.0)
   * - ``cmfb``
     - tail :math:`I_{bias}`; pair :math:`I_{bias}/n`; diodes and mirrors by
       KCL at their drain
     - The output diode mirrors into the load, so it must be planned at the
       current it really carries (issue #208)

----

Five-step constraint derivation
--------------------------------

Reference: :func:`~circuitgenome.sizer.opamp.physics.plan.requirements.compute_requirements`,
which returns the gm targets, the saturation-voltage limits and the caps as one
:class:`~circuitgenome.sizer.opamp.physics.plan.requirements.Requirements`.

Each step below follows the same structure: **equation → derivation →
intuition → why this position in the ordering → numerical example** using
``ibias`` = 10 µA, ``cl`` = 20 pF (``examples/two_stage_se_specs/spec_generic.yaml``).

Step 1 — CMRR sets the gm\ :sub:`1` floor
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. math::

   \text{CMRR} \approx \frac{g_{m1}}{2\,g_{d,\text{tail}}}
   = \frac{g_{m1}}{2\,\lambda_{\text{tail}}\,I_{bias}}

Inverting for the minimum :math:`g_{m1}`:

.. math::

   g_{m1} \;\geq\; \text{CMRR}_{\text{lin}} \cdot 2\,\lambda_{\text{tail}}\,I_{bias}

where :math:`\text{CMRR}_{\text{lin}} = 10^{\,\text{CMRR}_{\text{dB}}/20}`.

This is the CMRR a fully-differential chain, or a single-ended one with a
telescopic cascode load, reports, so those are sized against it.  Every
other single-ended chain reports CMRR from a DC nodal solve of the sized
circuit (issue #290), where the tail barely matters on a mirror load.  For
those the step takes no closed-form floor; the floor is found on the sized
circuit instead (`CMRR re-size (single-ended)`_, issue #296).

**Intuition:** The tail current source has finite output resistance
:math:`1/g_{d,\text{tail}}`.  A common-mode input shift modulates the tail
node, injecting a differential-mode error current :math:`g_{d,\text{tail}}\,v_{cm}`
into the input pair.  The CMRR measures how well :math:`g_{m1}` suppresses
this error.  Higher :math:`I_{bias}` or higher λ degrades :math:`g_{d,\text{tail}}`
and demands a larger :math:`g_{m1}` floor.

**Why first:** CMRR is the only performance spec that is independent of
:math:`C_c`.  Setting it first lets Step 3 use the correct :math:`g_{m1}`
floor when refining :math:`C_c` from the GBW constraint.  If CMRR were
evaluated after :math:`C_c`, the GBW step might fix :math:`g_{m1}` too low
to satisfy CMRR, forcing a retroactive change to :math:`C_c` that could
violate SR.

Implementing function: :func:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.cmrr_db`

**Numerical example** (CMRR = 50 dB, not specified in the example spec
but shown here for illustration):
λ\ :sub:`tail`\ = 0.05 V\ :sup:`-1`, :math:`I_{bias}` = 10 µA:

.. math::

   g_{m1} \;\geq\; 316.2 \times 2 \times 0.05 \times 10\,\mu\text{A}
          = 316\;\mu\text{A/V}

.. note::

   ``examples/two_stage_se_specs/spec_generic.yaml`` does *not* specify
   ``cmrr_min_db``; the bound above is shown purely to illustrate the formula.
   It is more than the 125 µA/V the pair reaches at 5 µA (its weak-inversion
   ceiling), so a chain sized against this closed form cannot meet 50 dB at
   :math:`I_{bias}` = 10 µA (see `Spec compatibility`_).  The example's
   mirror-loaded single-ended circuit is not sized against it: its CMRR comes
   from the nodal solve (`CMRR re-size (single-ended)`_).

Step 2 — SR sets the C\ :sub:`c` ceiling
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. math::

   SR = \frac{k\,I_{bias}}{C_c}
   \;\implies\;
   C_c \;\leq\; \frac{k\,I_{bias}}{SR_{\min}}

The slew rate only bounds :math:`C_c` from above.  Under that ceiling the
sizer takes the smallest :math:`C_c` that keeps the amplifier stable, a
quarter of the load:

.. math::

   C_c = \min\!\left(\frac{C_L}{4},\; \frac{k\,I_{bias}}{SR_{\min}}\right)

kept within ``[cap.min, cap.max]`` from the technology config.

**Intuition:** During large-signal slewing, the input stage saturates and
the tail current is the only drive available to charge or discharge
:math:`C_c`.  A larger :math:`C_c` slows SR linearly.

A smaller :math:`C_c` slews faster and asks less of the input pair: the
:math:`g_{m1}` that GBW needs in Step 3 grows with every pF.  What stops it
shrinking is stability.  :math:`C_c \geq C_L/4` keeps the output pole far
enough above GBW for a phase margin near 60° (the textbook
:math:`C_c > 0.22\,C_L`, rounded up).  When the slew-rate ceiling is below
:math:`C_L/4`, the ceiling wins, and Step 5 asks the second stage for the
:math:`g_{m2}` that restores the phase margin.

:math:`k` is the share of the tail current the first stage steers into
:math:`C_c`
(:func:`~circuitgenome.sizer.opamp.physics.structure.recognition.first_stage_tail_share`).
A large step sends the whole tail current down one side of the pair.  A
current-mirror load copies it to the output, which gets all of it
(:math:`k = 1`).  Without a mirror the output's own load keeps carrying its
half, so the node is left with half the tail current (:math:`k = ½`): at the
single-ended tap of a resistor or current-source load, and at each output of a
fully-differential stage.  It is the same :math:`k` the slew-rate metric charges
:math:`C_c` with (`Post-sizing performance metrics`_), so a :math:`C_c` on this
bound puts the first stage's slew rate on the spec.

**Why second:** SR provides the **upper bound** on :math:`C_c`.  Step 3 can
only grow :math:`C_c`, and never past this ceiling, so no later step gives up
the first stage's slew rate.

Implementing function: :func:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.slew_rate_vps`

**Numerical example** — :math:`I_{bias}` = 10 µA, SR\ :sub:`min` = 3.5 V/µs,
:math:`C_L` = 20 pF, a current-mirror load (:math:`k = 1`):

.. math::

   C_c = \min\!\left(\frac{20\;\text{pF}}{4},\;
         \frac{10\;\mu\text{A}}{3.5\;\text{V/µs}}\right)
       = \min(5\;\text{pF},\; 2.857\;\text{pF}) = 2.857\;\text{pF}

The slew-rate ceiling is the lower of the two here.

Step 3 — GBW fixes g\ :sub:`m1`, refines C\ :sub:`c`
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. math::

   GBW = \frac{g_{m1}}{2\pi C_c}
   \;\implies\;
   g_{m1} \;\geq\; 2\pi \cdot GBW_{\min} \cdot C_c

If Step 1 (CMRR) already set a higher :math:`g_{m1}` floor, :math:`C_c`
grows to hold GBW on its target, as far as Step 2's ceiling allows:

.. math::

   C_c \;\gets\; \max\!\left(C_c,\; \min\!\left(\frac{g_{m1}}{2\pi \cdot GBW_{\min}},\;
   \frac{k\,I_{bias}}{SR_{\min}}\right)\right)

with :math:`g_{m1}` no more than the pair reaches at its current (its
weak-inversion ceiling).  Past the ceiling the plan would give up the slew
rate, and at a :math:`g_{m1}` beyond the pair's reach GBW itself.  Held at the
ceiling, :math:`C_c` leaves GBW above its target, and Step 5 asks the second
stage for the :math:`g_{m2}` that keeps the phase margin there.

On a one-stage amplifier the load is the compensation, so the same target
reads :math:`GBW = g_{m1}/(2\pi C_L)` and sets
:math:`g_{m1} \geq 2\pi \cdot GBW_{\min} \cdot C_L`.

The equations on this page are written for a current-mirror load.  A
single-ended output taken from a resistor or current-source load uses only one
side of the pair, so the pair's :math:`g_{m1}` counts half in GBW, gain and
phase margin
(:func:`~circuitgenome.sizer.opamp.physics.structure.recognition.first_stage_gain_factor`),
and Step 3 asks the devices for twice the :math:`g_{m1}`.

**Intuition:** In a two-stage Miller amplifier the dominant pole sits at
:math:`1/(R_{out1}\,C_c)` and the unity-gain frequency (where the gain
magnitude first crosses 0 dB) is :math:`g_{m1}/(2\pi C_c)`.  GBW is
essentially proportional to :math:`g_{m1}` at a fixed :math:`C_c`.

The predicted GBW metric (`Post-sizing performance metrics`_) reads the
crossing off the open-loop model, where the output pole pulls it
~10–15 % under :math:`g_{m1}/(2\pi C_c)` and a source-follower output stage
by its gain below 1 (issue #274).  This step sizes against the plain formula;
once the circuit is sized, a two-stage re-plan raises :math:`g_{m1}` to the
least the open-loop model needs (see `Open-loop-model re-plan (two-stage)`_).

**Why after SR:** The GBW equation can be satisfied by any
(:math:`g_{m1}`, :math:`C_c`) pair on the line :math:`g_{m1} = 2\pi \cdot
GBW \cdot C_c`.  Without the SR constraint the sizer would pick the smallest
:math:`C_c` (cheapest in power), but that would violate SR.  Step 2 pins
:math:`C_c` from above; Step 3 reads that value to derive :math:`g_{m1}`.

Implementing function: :func:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.unity_gain_bw`

**Numerical example** — GBW\ :sub:`min` = 2.5 MHz, :math:`C_c` = 2.857 pF from Step 2:

.. math::

   g_{m1} = 2\pi \times 2.5\;\text{MHz} \times 2.857\;\text{pF}
           = 44.88\;\mu\text{A/V}

Step 4 — Gain fixes g\ :sub:`m2`
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The two-stage open-loop DC gain is:

.. math::

   A_0 = g_{m1}\,R_{out1} \cdot g_{m2}\,R_{out2}

With :math:`g_{m1}` now known, solve for the minimum :math:`g_{m2}`:

.. math::

   g_{m2} \;\geq\; \frac{A_0}{g_{m1}\,R_{out1}\,R_{out2}}

where :math:`R_{out1} = 1/(g_{d,ip} + g_{d,ld})` and
:math:`R_{out2} = 1/(g_{d,n2} + g_{d,p2})` are computed from
:math:`g_d = \lambda\,|I_{DS}|` at the bias point
(see :func:`~circuitgenome.sizer.opamp.physics.plan.requirements.rout`).

**Intuition:** The total gain is the product of two stage gains.  Stage 1's
gain is :math:`g_{m1}\,R_{out1}` — fixed once :math:`g_{m1}` is known and
the operating point is set.  Stage 2's gain budget fills the remainder.

**Why gm2 and not gm1:** :math:`g_{m1}` is already locked by GBW + SR.
If the gain spec were met by inflating :math:`g_{m1}` instead, the GBW
equation would require a proportionally larger :math:`C_c` (since
:math:`C_c = g_{m1}/(2\pi\,GBW)`), which violates the SR ceiling from
Step 2.  Assigning the gain responsibility to :math:`g_{m2}` decouples gain
from the SR-limited :math:`C_c`.

Implementing function: :func:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.open_loop_gain_db`

**Numerical example** — gain\ :sub:`min` = 80 dB, :math:`g_{m1}` = 44.88 µA/V:

With the generic tech and ``second_stage_current_ratio`` = 10 → :math:`I_{DS,2}` = 100 µA:

.. math::

   g_{d,ip} = 0.05 \times 5\;\mu\text{A} = 0.25\;\mu\text{A/V}, \quad
   g_{d,ld} = 0.04 \times 5\;\mu\text{A} = 0.20\;\mu\text{A/V}

.. math::

   R_{out1} = \frac{1}{0.45\;\mu\text{A/V}} = 2.22\;\text{M}\Omega

.. math::

   g_{d,n2} = 0.04 \times 100\;\mu\text{A} = 4.00\;\mu\text{A/V}, \quad
   g_{d,p2} = 0.05 \times 100\;\mu\text{A} = 5.00\;\mu\text{A/V}

.. math::

   R_{out2} = \frac{1}{9.00\;\mu\text{A/V}} = 111\;\text{k}\Omega

.. math::

   g_{m2,\text{gain}} = \frac{10{,}000}{44.88\;\mu\text{A/V}
                         \times 2.22\;\text{M}\Omega \times 111\;\text{k}\Omega}
                      = 902\;\mu\text{A/V}

Step 5 — PM (worst-case g\ :sub:`m1`) fixes g\ :sub:`m2`
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The dominant-pole phase margin approximation (non-dominant mirror pole neglected):

.. math::

   PM \approx 90° - \arctan\!\left(\frac{g_{m1}\,C_L}{g_{m2}\,C_c}\right)

Solving for the minimum :math:`g_{m2}`:

.. math::

   g_{m2} \;\geq\; \frac{g_{m1,\text{worst}}\,C_L}{C_c\;\tan(90° - PM_{\min})}

The solver minimises gate area (width), so it will pick the smallest integer
:math:`W` that satisfies the :math:`g_{m1}` constraint — exactly
:math:`W_{\text{ceil}}`:

.. math::

   W_{\text{ceil}} = \left\lceil\frac{g_{m1,\text{req}}^2 \cdot L_{\min,\text{int}}}{
                    2\,\mu C_{ox}\,I_{DS}}\right\rceil

.. math::

   g_{m1,\text{worst}} = \sqrt{2\,\mu C_{ox}\,I_{DS} \cdot
                          \frac{W_{\text{ceil}}}{L_{\min,\text{int}}}}

where :math:`W_{\text{ceil}}` and :math:`L_{\min,\text{int}}` are in
integer grid-step units.

**Intuition:** The CP-SAT solver picks the *minimum* :math:`W` satisfying
the :math:`g_{m1} \geq g_{m1,\text{req}}` constraint, which is :math:`W_{\text{ceil}}`.
Because of the square-root relationship between :math:`g_m` and :math:`W`,
ceiling-rounding :math:`W` raises the *actual* :math:`g_{m1}` above the
required value.  A larger :math:`g_{m1}` shifts the non-dominant pole
frequency upward relative to :math:`g_{m2}`, degrading PM.  Sizing
:math:`g_{m2}` against :math:`g_{m1,\text{worst}}` — the actual
post-rounding value — ensures PM is satisfied on the integer grid.

Implementing function: :func:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.phase_margin_two_stage_deg`
(derived step by step in :doc:`two_stage_phase_margin`)

The closed form leaves out the bare Miller cap's right-half-plane zero at
:math:`g_{m2}/C_c` and the first-stage node's capacitance, which cost a
design sized to it 2–5°; the post-sizing re-plan below raises :math:`g_{m2}`
by that much (issue #274).

**Numerical example** — PM\ :sub:`min` = 60°, :math:`C_L` = 20 pF:

Input pair is PMOS (µ\ :sub:`p`\ C\ :sub:`ox` = 90 µA/V²), :math:`I_{DS,ip}` = 5 µA,
:math:`L_{\min,\text{int}}` = 1 step (1 µm):

.. math::

   \text{lhs} = 2 \times 90\;\mu\text{A/V}^2 \times 5\;\mu\text{A}
               = 900 \times 10^{-12}\;\text{A}^2/\text{V}^2

.. math::

   W_{\text{ceil}} = \left\lceil\frac{(44.88\;\mu\text{A/V})^2 \times 1}{
                    900 \times 10^{-12}}\right\rceil
                  = \lceil 2.24 \rceil = 3\;\text{steps}
                  \;\to\; W = 3\;\mu\text{m}

.. math::

   g_{m1,\text{worst}} = \sqrt{900 \times 10^{-12} \times 3}
                       = 51.96\;\mu\text{A/V}

.. math::

   g_{m2,\text{PM}} = \frac{51.96\;\mu\text{A/V} \times 20\;\text{pF}}{
                      2.857\;\text{pF} \times \tan(30°)}
                    = \frac{1039.2\;\text{fA·F/V}}{1.650\;\text{pF}}
                    = 630\;\mu\text{A/V}

Final :math:`g_{m2}` = max(902, 630) = **902 µA/V** ← gain is the binding
constraint here.  At 100 µA the second stage reaches up to 2,500 µA/V (its
weak-inversion ceiling, :math:`g_m/I_{DS}` = 25 V\ :sup:`-1`), so the plan
keeps the value.

.. note::

   The non-dominant mirror pole at :math:`\approx g_{m,\text{load}}/C_{gs,\text{load}}`
   is ignored by this formula.  The actual PM is lower than the formula
   predicts when :math:`C_c` is small relative to :math:`C_{gs,\text{load}}`.
   Verify with SPICE AC simulation before tape-out.

----

CP-SAT integer linearisation
-----------------------------

Reference: :func:`~circuitgenome.sizer.opamp.square_law.constraints.build_model`

W and L for each transistor are **integer decision variables** in units of
the technology grid step.  The key observation is that once :math:`I_{DS}` is
fixed (Step 3 of the pipeline, before the solver runs), every constraint
becomes **linear** in the integer W and L variables.

g\ :sub:`m` lower-bound constraint
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Starting from :math:`g_m \geq g_{m,\text{req}}`:

.. math::

   \sqrt{2\,\mu C_{ox}\,\frac{W}{L}\,I_{DS}} \;\geq\; g_{m,\text{req}}

Squaring both sides (both positive):

.. math::

   2\,\mu C_{ox}\,I_{DS} \cdot W \;\geq\; g_{m,\text{req}}^2 \cdot L
   \quad \text{[linear in integer } W, L \text{]}

In code (``constraints.py``):

.. code-block:: python

   lhs = round(2.0 * params.mu_cox * abs(ids_a) * _SCALE)   # coefficient of W
   rhs = round(gm_req ** 2 * _SCALE)                         # coefficient of L
   model.add(lhs * W[ref] >= rhs * L[ref])

V\ :sub:`DS,sat` upper-bound constraint
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The overdrive constraint :math:`V_{DS,sat} \leq V_{DS,sat,\max}` likewise
linearises:

.. math::

   \sqrt{\frac{2\,I_{DS}\,L}{\mu C_{ox}\,W}} \;\leq\; V_{DS,sat,\max}
   \;\implies\;
   2\,I_{DS} \cdot L \;\leq\; \mu C_{ox}\,V_{DS,sat,\max}^2 \cdot W
   \quad \text{[linear]}

Integer coefficient scaling
~~~~~~~~~~~~~~~~~~~~~~~~~~~

Raw floating-point coefficients (e.g. :math:`\mu C_{ox} \approx 90\;\mu\text{A/V}^2`,
:math:`I_{DS} \approx 5\;\mu\text{A}`) would give CP-SAT coefficients of order
:math:`10^{-9}`, which must be integers.  All coefficients are multiplied by
``_SCALE = 10``\ :sup:`12` before rounding:

.. math::

   2 \times 90\;\mu\text{A/V}^2 \times 5\;\mu\text{A} \times 10^{12}
   = 900 \quad\text{(a small integer ✓)}

Objective and symmetry
~~~~~~~~~~~~~~~~~~~~~~

- **Objective:** minimise :math:`\sum W_i` across all transistors — a proxy
  for total gate area and quiescent power.
- **Symmetry:** matched pairs within the ``input_pair``, ``load``, and
  ``tail_current`` slots are constrained to equal :math:`W` and equal
  :math:`L` (``model.add(W[i] == W[j])``).
- **Branching heuristic:** ``bias_gen`` transistors are prioritised first,
  then all others, using ``SELECT_MIN_VALUE`` to bias towards small W/L
  solutions early in the search tree.

----

Open-loop-model re-plan (two-stage)
-----------------------------------

The requirements above come from closed forms.  Once the circuit is sized, a
two-stage amplifier is re-planned against the open-loop model the metrics read
(:func:`~circuitgenome.sizer.opamp.physics.refine.two_stage.two_stage_replan`, issue #274):

1. :math:`g_{m1}` rises to the least that meets the GBW spec at the 0 dB
   crossing, which the output pole pulls ~10–15 % under
   :math:`g_{m1}/(2\pi C_c)`;
2. :math:`g_{m2}` then rises to the least that meets the phase margin,
   which the bare Miller cap's right-half-plane zero and the first-stage
   node's capacitance hold 2–5° under the closed form.  Its own gate on the
   first-stage node grows with it, which the search accounts for.

Each targets its spec plus a small allowance for the re-sized geometry's
rounding (0.5 % GBW, 0.5°), and is searched up to the device's weak-inversion
:math:`g_m` ceiling; a spec no value below it meets is left alone, and the
metric reports the shortfall.  Both sizers write the raised values into the
input pair's and second stage's requirements the same way
(:func:`~circuitgenome.sizer.opamp.physics.refine.two_stage.raise_two_stage_gm`).  The
square-law sizer then re-solves CP-SAT, the gm/Id sizer re-sizes
(:mod:`~circuitgenome.sizer.opamp.gmid.refine.two_stage`); a second pass re-plans
against what the first delivered.

CMRR re-size (single-ended)
---------------------------

A single-ended chain that reports the nodal CMRR
(:func:`~circuitgenome.sizer.opamp.physics.extract.rejection.reports_nodal_rejection`:
any pair whose load is not a telescopic cascode) is sized for
``cmrr_min_db`` against that same CMRR
(:func:`~circuitgenome.sizer.opamp.physics.refine.cmrr.lift_nodal_cmrr`,
issue #296).  On a mirror load the tail's common-mode current is cancelled,
and the pair's drain imbalance sets the rejection,

.. math::

   \text{CMRR} \approx \frac{g_{m1}}{|g_{ds2} - g_{ds1}|},

so the Step 1 floor :math:`\text{CMRR}\cdot 2\,g_{d,\text{tail}}` follows the
wrong path.  On GF180 it can even lower the reported CMRR: it ran one
buffered two-stage design's input pair to the widest device and took its
CMRR from 121 to 82 dB.

1. The circuit is sized with no CMRR floor, exactly as without a target.
2. If the CMRR it reports is short by :math:`\Delta` dB, :math:`g_{m1}` is
   raised by :math:`10^{\Delta/20}` (to first order the nodal CMRR is
   proportional to :math:`g_{m1}`), up to the widest single device or the
   weak-inversion ceiling, and the whole circuit is re-sized.  The raised
   value joins :math:`g_{m1}` after :math:`C_c` is planned, so :math:`C_c`
   stays where GBW and stability put it, and the phase-margin and gain rules
   for :math:`g_{m2}`/:math:`g_{m3}` follow the raised value.  Re-planning
   :math:`C_c` for it, as Step 3 does for the closed form, would pin GBW onto
   the spec's closed form, which the open-loop model reads under: on GF180 that
   took designs from 6.5 MHz to just under a 1 MHz spec.
3. The re-size is kept only if it reports a higher CMRR without losing its
   bias, losing another spec it met, or pushing one it already missed
   further short.  A wider pair moves the levels that set
   the drain imbalance, so the CMRR is not monotone in :math:`g_{m1}`, and a
   larger :math:`g_{m1}` at the same :math:`C_c` lifts GBW and costs phase
   margin.  At most two re-sizes are tried.

A target that is still short is reported by its negative ``cmrr_db`` margin.
Without a CMRR target, sizing is unchanged.

Post-sizing performance metrics
--------------------------------

After the solver returns W/L values,
:func:`~circuitgenome.sizer.opamp.physics.evaluate.metrics.evaluate_sizing` reads the
supply current, the output swing and the rejection off the sized circuit, and
:func:`~circuitgenome.sizer.opamp.physics.evaluate.metrics.evaluate_metrics`
computes all performance metrics and their margins against spec.  The
implementing function for each is in
:mod:`circuitgenome.sizer.opamp.physics.evaluate.closed_forms`
(closed forms) or :mod:`circuitgenome.sizer.opamp.physics.loop.open_loop_response` (the
open-loop model).
These are **analytical (model-based) estimates**; the gm/Id pipeline computes the
same table from LUT-accurate small-signal parameters.  For PTM / foundry-PDK techs
the CLI does not display these numbers — it reports **ngspice-measured** metrics
instead (see `Feasibility verdict and SPICE metrics (PTM / foundry PDKs)`_).

.. list-table::
   :header-rows: 1
   :widths: 22 38 22 18

   * - Metric
     - Equation
     - Function
     - Margin sign
   * - Open-loop gain
     - :math:`A_0 = \prod_j g_{m,j}\,R_{out,j}`, converted to dB
     - :func:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.open_loop_gain_db`
     - actual − spec
   * - GBW
     - The first 0 dB crossing of the amplifier's open-loop model:
       the half circuit's nodal equations, with the node parasitics, the
       compensation branch's series resistor, a non-inverting stage's mirror
       and an output follower (its gain
       :math:`g_{m,f}/(g_{m,f}+g_{mb,f}+g_{out})` and pole).  A
       fully-differential amplifier is modelled with both halves, whose
       compensation can differ, coupled through its CMFB: the slot's devices
       give the current it feeds back into each first-stage node per volt of
       output common mode, and its pole.  :math:`g_{m1}/(2\pi C_c)` without
       a model
     - :attr:`OpenLoopResponse.gbw_hz <circuitgenome.sizer.opamp.physics.loop.open_loop_response.OpenLoopResponse.gbw_hz>`
     - actual − spec
   * - Phase margin
     - The worst margin over every 0 dB crossing of the same open-loop model,
       and over every return of the gain to within 0.5 dB of 0 dB after the
       first crossing -- a resonance the model cannot tell from a crossing
       (the closed form :math:`90° - \arctan(g_{m1}\,C_L\,/\,(g_{m2}\,C_c))`
       sizes the circuit, not the metric)
     - :attr:`OpenLoopResponse.phase_margin_deg <circuitgenome.sizer.opamp.physics.loop.open_loop_response.OpenLoopResponse.phase_margin_deg>`
     - actual − spec
   * - Slew rate
     - :math:`SR = \min\big(k\,I_{tail}/C_c,\; I_2/(C_L + C_c)\big)` --
       the slowest current-limited node (``k`` = 1 with a mirror load, ½
       without); three-stage and buffered chains add their own nodes
     - :func:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.slew_rate_vps`
     - actual − spec
   * - CMRR
     - Single-ended: :math:`A_{dm}/A_{cm}` from a DC nodal solve of the whole
       sized circuit, every device at its own bias with the output at
       :math:`V_{cm}` -- on a mirror load the pair's drain imbalance, not the
       tail, sets it.  Each transistor is stamped whole, the rails and inputs
       are held, and one solve gives :math:`A_{dm}`, :math:`A_{cm}` and
       :math:`A_{vdd}` (:ref:`open-loop-named-nets`).  Fully differential,
       and single-ended telescopic cascode loads (kept on the closed form,
       see the follow-up in issue #290):
       :math:`g_{m1}\,/\,(2\,g_{d,\text{tail}})`, dB
     - :func:`~circuitgenome.sizer.opamp.physics.extract.rejection._se_rejection_db`,
       :func:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.cmrr_db`
     - actual − spec
   * - PSRR\ :sup:`+`
     - Single-ended: :math:`A_{dm}/A_{vdd}` from the same nodal solve.
       Fully differential and telescopic cascode loads (approx):
       :math:`g_{m2}\,/\,g_{d,\text{bias}}`, dB, with :math:`g_{d,\text{bias}}`
       read looking into the output stage's load branch on the output: a plain
       current source's :math:`g_{ds}`, a cascoded one's
       :math:`1/(r_o\,(1 + g_m r_o))`
     - :func:`~circuitgenome.sizer.opamp.physics.extract.rejection._se_rejection_db`,
       :func:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.psrr_db_approx`
     - actual − spec
   * - Quiescent power
     - :math:`P = (V_{DD} - V_{SS})\sum|I_{supply}|`
     - :func:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.quiescent_power`
     - spec − actual
   * - Output swing max
     - :math:`V_{out,\max} = V_{DD} - V_{DS,sat}(\text{PMOS}_{out})`
     - :func:`~circuitgenome.sizer.opamp.physics.extract.swing.output_swing_headroom`
     - actual − spec
   * - Output swing min
     - :math:`V_{out,\min} = V_{SS} + V_{DS,sat}(\text{NMOS}_{out})`
     - :func:`~circuitgenome.sizer.opamp.physics.extract.swing.output_swing_headroom`
     - spec − actual

A positive margin value means the spec is met with headroom; a negative
margin means the spec is missed.  The solver's status does not tell the two
apart.  CP-SAT looks for the smallest W/L that deliver the planned
:math:`g_m` values, so it returns ``OPTIMAL`` whenever those have a solution
on the grid, whatever the metrics then come to.  A spec is missed when the
plan could not ask for enough:

* a :math:`g_m` requirement was clamped at the device's weak-inversion
  ceiling (the result carries a warning);
* the slew rate is limited by a later stage's current, which no step sizes;
* no step plans for the quantity at all (PSRR, power).

``circuitgenome size`` reads the margins for its verdict: ``MARGINAL`` when
any is negative (:doc:`../usage/cli`).

The swing rows above are for an unbuffered output: :math:`\text{PMOS}_{out}`
and :math:`\text{NMOS}_{out}` are the rail-side devices of the last gain
stage's output branch -- the second stage's on a two-stage amplifier, the
third's on a three-stage one.  A ``*_buffered_*``
template's source-follower ``output_stage`` level-shifts the output one
:math:`|V_{GS,f}|` away from the node that drives it, which moves one edge of
the swing a whole threshold voltage away from its rail:

* PMOS follower (:math:`V_{out} = V_{in} + |V_{GS,f}|`):
  :math:`V_{out,\min} = V_{SS} + V_{DS,sat}(\text{NMOS}_{drv}) + |V_{GS,f}|`,
  :math:`V_{out,\max} = V_{DD} - V_{DS,sat}(\text{follower current source})`;
* NMOS follower (:math:`V_{out} = V_{in} - V_{GS,f}`):
  :math:`V_{out,\max} = V_{DD} - V_{DS,sat}(\text{PMOS}_{drv}) - V_{GS,f}`,
  :math:`V_{out,\min} = V_{SS} + V_{DS,sat}(\text{follower current sink})`.

:math:`\text{drv}` is the last gain stage, the device pulling the follower's
gate toward that rail.  When the follower's bulk is not tied to its source
(the NMOS follower's bulk sits on :math:`V_{SS}`),
:math:`V_{GS,f}` also carries the body-effect rise
:math:`\gamma(\sqrt{2\phi_F + V_{SB}} - \sqrt{2\phi_F})` evaluated at the
swing edge itself (the tech's ``gamma``/``phi``).  The gm/Id sizer rejects a
buffered sizing whose level-shifted edge misses the swing spec by more than
0.2 V (``bias_feasible = False``,
:func:`~circuitgenome.sizer.opamp.physics.extract.swing.check_follower_swing`): a
follower's :math:`|V_{GS}|` cannot drop much below :math:`V_{th}` even in weak
inversion, so no other sizing choice recovers it.

A **fully-differential** design's two edges are not independent (issue #281).
The CMFB holds the output common mode at :math:`V_{ocm}`, so the outputs move
as mirror images, :math:`V_{outn} = 2V_{ocm} - V_{outp}`: when one output
reaches its high edge the other is at its low edge, and whichever side runs out
of room first stops both.  Each edge is therefore

.. math::

   V_{out} \in V_{ocm} \pm \min\bigl(V_{ocm} - V_{out,\min},\;
   V_{out,\max} - V_{ocm}\bigr),

with :math:`V_{out,\min}`, :math:`V_{out,\max}` the per-side limits above and
:math:`V_{ocm}` at mid-rail, i.e. the larger of the two headroom values on both
sides.  The model applies this behind a follower, where it matters: on gf180
an NMOS-follower FD design's low edge is the mirror of its ≈ 2.3 V high edge,
≈ 0.96 V in SPICE, not the current sink's ≈ 0.17 V; a PMOS-follower one's high
edge is ≈ 2.46 V, not ≈ 3.15 V.  On such a design the follower gate above
checks the mirrored edge too.  An unbuffered FD design keeps its two
:math:`V_{DS,sat}` limits: they are soft (SPICE tracks to within ~0.05 V of
both rails), so mirroring the larger one would only make the other edge more
pessimistic.

A fully-differential design with a **difference-difference (DDA) CMFB** has a
second limit on both edges (issue #272).  The DDA senses each output with its
own differential pair against ``vcm_ref``.  As the outputs split, each pair
steers its tail current to one side, and once a pair carries its whole tail on
one device, the CMFB no longer responds to the output common mode.  A
square-law pair gets there at a differential input of :math:`\sqrt{2}\,V_{ov}`,
so each output stays CM-regulated only within

.. math::

   V_{out} \in V_{ocm} \pm \sqrt{2}\,V_{DS,sat}(\text{sense device}),
   \qquad V_{ocm} = \tfrac{1}{2}(V_{DD} + V_{SS}),

with :math:`V_{DS,sat}` at the sense device's quiescent half-tail current
(:func:`~circuitgenome.sizer.opamp.physics.extract.swing.cmfb_sense_range`).  Each
swing edge is the tighter of this and the output-stage limit above.  On gf180
the default sizing gives ±0.24 V, i.e. 1.41–1.89 V; over 24 sampled DDA
designs SPICE puts the low edge at 1.32–1.52 V and the high edge at
1.76–2.00 V.  Past the edge one output sticks while the other keeps moving, so
the output CM drifts by up to ~0.7 V.  A
resistive-sense CMFB averages the outputs through resistors before its pair
and has no such limit.  The gm/Id sizer rejects a DDA sizing whose edge misses
the swing spec by more than 0.15 V (``bias_feasible = False``,
:func:`~circuitgenome.sizer.opamp.physics.extract.swing.check_cmfb_sense_swing`).
A larger sense-pair overdrive would widen the range, but only to about
:math:`V_{ocm} - V_{th} - V_{DS,sat}(\text{tail})` (≈ ±0.75 V on gf180), and
the sizer does not trade it against the CM loop's gain.

----

.. _sizing-flow-example-sized:

The example, sized
------------------

The steps above follow one circuit: a PMOS pair into an NMOS current-mirror
load, a PMOS mirror tail, a Miller capacitor and an NMOS common-source second
stage.  Sized against ``examples/two_stage_se_specs/spec_generic.yaml``, it
comes back ``OPTIMAL`` with no warning and meets every target:

.. list-table::
   :header-rows: 1
   :widths: 34 22 22 22

   * - Metric
     - Sized
     - Spec
     - Margin
   * - Open-loop gain
     - 81.53 dB
     - ≥ 80 dB
     - +1.53 dB
   * - GBW
     - 2.68 MHz
     - ≥ 2.5 MHz
     - +0.18 MHz
   * - Phase margin
     - 66.88°
     - ≥ 60°
     - +6.88°
   * - Slew rate
     - 3.50 V/µs
     - ≥ 3.5 V/µs
     - +0.00 V/µs
   * - Quiescent power
     - 0.65 mW
     - ≤ 1 mW
     - +0.35 mW
   * - Output swing max
     - 4.67 V
     - ≥ 4.6 V
     - +0.07 V
   * - Output swing min
     - 0.22 V
     - ≤ 0.4 V
     - +0.18 V

The plan is in the result: :math:`C_c` = 2.86 pF, the input pair at
W/L = 3 µm / 1 µm (Step 5's :math:`W_{\text{ceil}}`), and the second stage's
NMOS at 16 µm / 1 µm, the narrowest that delivers 902 µA/V at 100 µA.

The slew rate sits on its target because :math:`C_c` sits on Step 2's ceiling.
That is only the first stage's share.  The metric is the slowest node, and the
second stage has to move the load too:

.. math::

   \frac{I_{DS,2}}{C_L + C_c} = \frac{100\;\mu\text{A}}{22.86\;\text{pF}}
   = 4.37\;\text{V/µs}

No step sizes that current: it is the spec's ``second_stage_current_ratio``.
At a ratio of 2.5 the same circuit slews at
25 µA / 22.86 pF = 1.09 V/µs, 69 % short of the target, and the sizer still
returns ``OPTIMAL``: the slew rate's miss shows only as its negative margin.

----

Feasibility verdict and SPICE metrics (PTM / foundry PDKs)
----------------------------------------------------------

For a technology with a real device model (a PTM BSIM4 card, or a foundry PDK such
as GF180MCU), the analytical estimate above would mismatch the device, so the CLI
grounds its report in ngspice instead:

* **Feasibility verdict.**  A SPICE DC operating-point check
  (:func:`~circuitgenome.sizer.opamp.verify.check_bias_soundness`) classifies
  the design as:

  * **INFEASIBLE** — the bias point cannot be established (the feedback operating
    point rails, or a device is starved / pushed into triode); performance is not
    reported.
  * **MARGINAL** — biases correctly but misses one or more specs.
  * **FEASIBLE** — biases correctly and meets every measured spec.

* **Measured metrics.**  When feasible, the CLI measures performance in ngspice
  (:func:`~circuitgenome.sizer.opamp.verify.simulate_metrics`): open-loop gain,
  GBW, phase margin, slew rate (min of the rising and falling edges), quiescent
  power, CMRR, PSRR+, and output swing.  A metric ngspice cannot extract is shown
  as ``n/a`` (no analytical fallback), and ngspice is **required** — the command
  errors if it is not installed.  Fully-differential CMRR/PSRR+ are the worst
  case over seeded PDK mismatch draws (GF180MCU, sky130), and ``n/a`` on a tech
  without mismatch models.

* **Corner sweep (foundry PDKs).**  A PDK tech (``spice_lib``, e.g. GF180MCU) is
  sized at its nominal corner, then the sized design is re-measured across the
  configured process corners (``{typical, ss, ff, sf, fs}``) and printed as a
  corner-verification table for worst-case visibility.  The PTM nodes carry a
  single model card and report the nominal corner only.

----

Assumptions and where they break down
--------------------------------------

.. warning::

   **Square-law model.**  The :math:`g_m = \sqrt{2\,\mu C_{ox}\,(W/L)\,I_{DS}}`
   formula is accurate for transistors well into saturation with :math:`L \geq`
   approximately 0.18–0.25 µm (as in the generic tech config).  For deep-submicron
   nodes (28 nm, 7 nm), velocity saturation and other short-channel effects
   dominate; the square-law model will significantly over-estimate :math:`g_m`
   at a given :math:`W/L` and :math:`I_{DS}`.

.. warning::

   **Dominant-pole phase margin.**  The formula
   :math:`PM \approx 90° - \arctan(g_{m1}\,C_L / (g_{m2}\,C_c))`
   ignores the non-dominant mirror pole at :math:`\approx g_{m,\text{load}}/C_{gs,\text{load}}`.
   When :math:`C_c` is small (aggressive SR spec) the mirror pole can push
   the actual PM several degrees below the formula's prediction.
   Always verify PM with a SPICE AC sweep before committing to a topology.

.. note::

   **Constant λ.**  :math:`g_d = \lambda\,|I_{DS}|` treats λ as
   VDS-independent.  In practice λ ∝ 1/L and increases with :math:`|V_{DS}|`,
   so :math:`R_{out}` computed here is an approximation.  For designs where
   DC gain is critical, consider cascode stages and use simulation to
   characterise :math:`R_{out}` accurately.

.. note::

   **PSRR approximation.**  :func:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.psrr_db_approx`
   (fully differential and telescopic cascode loads) returns a first-order
   estimate of PSRR\ :sup:`+`.  The other single-ended CMRR and PSRR\ :sup:`+`
   come from a DC nodal solve of the whole circuit, so every DC path is in
   them, but nothing that depends on frequency, such as the path through the
   compensation capacitor.  A telescopic cascode load is kept on the closed
   form, see the follow-up in issue #290.  The solve places the pair's two
   drains at exactly the same level; in the real circuit they differ by
   ~1 mV, and that difference limits the rejection.  So the solve would
   over-predict it (CMRR +47 dB median on GF180), where the closed form
   under-predicts.

.. note::

   **No device mismatch.**  The solver assumes perfectly matched differential
   pairs.  Offset voltage and CMRR degradation from mismatch must be estimated
   separately (e.g. Pelgrom's model).  The SPICE check measures it only for
   fully-differential CMRR/PSRR+, which mismatch alone sets, using the PDK's
   own mismatch models.

----

Spec compatibility
------------------

CMRR, GBW, and SR all depend on the same three variables (:math:`I_{bias}`,
:math:`C_c`, :math:`g_{m1}`) and **compete** when the bias current is small.

The conflict chain:

.. math::

   \text{CMRR}_{\min} \;\to\; g_{m1,\min}
   \;\xrightarrow{GBW}\; C_c \geq \frac{g_{m1,\min}}{2\pi\,GBW_{\min}}
   \;\xrightarrow{SR}\; C_c \leq \frac{k\,I_{bias}}{SR_{\min}}

If the :math:`C_c` that holds GBW on its target exceeds the SR-limited
:math:`C_c`:

.. math::

   \frac{g_{m1,\min}}{2\pi\,GBW_{\min}} > \frac{k\,I_{bias}}{SR_{\min}}

the sizer keeps :math:`C_c` at the SR ceiling (Step 3).  GBW then sits above
its target, which costs phase margin: Step 5 asks the second stage for a
proportionally larger :math:`g_{m2}`.  When that, or the CMRR-driven
:math:`g_{m1}`, is more than the device reaches at its current, the
weak-inversion-ceiling warning says so and the spec that falls short shows a
negative margin; the solver still returns a sizing.

**Resolution strategies:**

1. Remove one of the three conflicting specs (CMRR, GBW, or SR).
2. Increase :math:`I_{bias}` — this relaxes the SR ceiling on :math:`C_c`
   without affecting the CMRR-derived :math:`g_{m1}` floor.
3. Relax the CMRR target — this lowers :math:`g_{m1,\min}`, reducing the
   :math:`C_c` required to maintain GBW.

----

Three-Stage NMC / RNMC
-----------------------

The sizer also supports the three-stage topologies
(``three_stage_opamp_nmc_single_ended``, ``three_stage_opamp_rnmc_single_ended``,
``three_stage_opamp_nmc_fully_differential``,
``three_stage_opamp_rnmc_fully_differential``, and the ``*_buffered_*`` form
of each).  NMC uses the conservative
two-separate-poles equations below; RNMC starts from them and then re-plans
its inner loop (see `RNMC: the inner pole pair`_).

Circuit topology
~~~~~~~~~~~~~~~~

.. code-block:: text

   ibias ──► [Tail] ──► [Input pair + Load] ──► Rout1 ──► [2nd stage] ──► Rout2 ──► [3rd stage] ──► out
                                          ▲                          ▲
                                          │◄─────────── Cc1 ─────────┼──────────────────────────────┘
                                          │                          │◄──── Cc2 ──────────────────┘

*NMC:* :math:`C_{c1}` closes the outer loop (stage-3 output → stage-1 output);
:math:`C_{c2}` closes the inner loop (stage-3 output → stage-2 output).

*RNMC:* :math:`C_{c1}` closes the same outer loop (stage-3 output → stage-1
output); :math:`C_{c2}` closes the inner loop reversed onto the second stage
(stage-2 output → stage-1 output), so it never loads the output.  The second
stage inverts and the third does not.  Both schemes put the dominant pole at
:math:`C_{c1}`, but only NMC's non-dominant poles are two separate real poles;
RNMC's are a complex pair with its own stability condition, so it gets its own
sizing rules and phase-margin model.

Design variables
~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Variable
     - Source
   * - :math:`C_{c1}` (outer)
     - As :math:`C_c` in the two-stage flow (Steps 2 and 3):
       :math:`\min(C_L/4,\; k\,I_{bias}/SR)`
   * - :math:`C_{c2}` (inner)
     - NMC: inner-pair damping :math:`\zeta \geq 0.3` (see below);
       RNMC: :math:`C_{c1}/4` (Eschauzier–Huijsing heuristic), which RNMC
       sizing may raise up to :math:`C_{c1}`
   * - :math:`g_{m1}`
     - CMRR + GBW (same as two-stage)
   * - :math:`g_{m2}`
     - Inner-pole PM condition (see below)
   * - :math:`g_{m3}`
     - Gain + outer-pole PM condition (see below); NMC also
       :math:`g_{m3} \geq 3.5\,g_{m2}`

Phase margin derivation
~~~~~~~~~~~~~~~~~~~~~~~

With two non-dominant poles, the phase margin is:

.. math::

   \text{PM} \approx 90^{\circ}
       - \arctan\!\left(\frac{\omega_t \cdot C_{c2}}{g_{m2}}\right)
       - \arctan\!\left(\frac{\omega_t \cdot C_L}{g_{m3}}\right)

where :math:`\omega_t = g_{m1}/C_{c1}` is the unity-gain frequency
(implemented in :func:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.phase_margin_three_stage_deg`,
derived step by step in :doc:`three_stage_phase_margin`).
It sizes the circuit; the reported margin comes off the full nested-Miller
model (:data:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response.NESTED_MILLER`),
where this estimate ran 15–35° pessimistic in SPICE (issue #274).

For a target :math:`\text{PM}_{\min}`, the sizer **splits the phase budget
equally** between the two poles — each is allowed to contribute at most
:math:`(90^{\circ} - \text{PM}_{\min})/2` of lag:

.. math::

   \theta = \frac{90^{\circ} - \text{PM}_{\min}}{2}

This leads to two independent lower bounds:

.. math::

   g_{m2} \;\geq\; \frac{g_{m1} \cdot C_{c2}}{C_{c1} \cdot \tan\theta}
   \qquad \text{(inner pole)}

.. math::

   g_{m3} \;\geq\; \frac{g_{m1} \cdot C_L}{C_{c1} \cdot \tan\theta}
   \qquad \text{(output pole)}

For :math:`\text{PM}_{\min} = 60^{\circ}`: :math:`\theta = 15^{\circ}`,
:math:`\tan\theta \approx 0.268`, so each non-dominant pole must be placed
at :math:`\approx 3.73 \times \omega_t`.  A target of 90° or more leaves
:math:`\theta \le 0`: no pole position meets it, so both stages are asked
for their weak-inversion gm ceiling and the shortfall is reported as a
warning.

.. note::

   These are **sufficient conditions** — both poles are individually bounded,
   so the actual PM will be ≥ :math:`\text{PM}_{\min}` even if one pole is
   at its minimum.

NMC inner-loop damping (gm3 ≫ gm2)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The two non-dominant poles are not really separate: for NMC they form the
pair :math:`1 + s\,C_{c2}(g_{m3}-g_{m2})/(g_{m2}g_{m3}) + s^2 C_L C_{c2}/(g_{m2}g_{m3})`
(Leung & Mok), whose damping

.. math::

   \zeta = \frac{r-1}{2}\sqrt{\frac{C_{c2}}{r\,C_L}}, \qquad r = g_{m3}/g_{m2}

depends only on the ratio :math:`r` and on :math:`C_{c2}/C_L`.  The
separate-pole formula above cannot see it, and neither can the open-loop AC
bench, which only measures the global loop.  With :math:`r \approx 2`
(equal gm/Id, :math:`I_3 = 2 I_2`) and :math:`C_{c2} = C_{c1}/4`,
:math:`\zeta \approx 0.09`: gf180 NMC FD designs ring at ~25 MHz after a
kick while the AC bench reads PM ≈ 88° (issue #208).  For NMC templates
(``compensation_scheme: nested_miller``) the sizer therefore follows the
nested-Miller rules row
(:data:`~circuitgenome.sizer.opamp.physics.loop.compensation.NESTED_MILLER`): it

* floors :math:`g_{m3} \geq 3.5\,g_{m2}`, with :math:`g_{m2}` the gm the
  second stage will really deliver (``DeviceModel.realized_gm`` — on the
  gm/Id path a request below the table's strongest-inversion gm/Id is built
  at that floor, e.g. gf180 at 50 µA: 300 µS for a ~50 µS ask);
* sizes :math:`C_{c2}` for :math:`\zeta = 0.3` at that ratio,
  :math:`C_{c2} = \min\bigl(C_{c1},\; 4\zeta^2 r\,C_L/(r-1)^2\bigr)
  \approx 0.2\,C_L` (a larger realized :math:`r` only damps it more);
* keeps the output-swing :math:`V_{dsat}` budget on the third stage only —
  the second stage never drives the output, and a swing floor there only
  raises :math:`g_{m2}` and shrinks :math:`r`.

Both levers are needed: in SPICE, :math:`r \approx 2` rings for every
:math:`C_{c2}` tried (0.3–5.5 pF), and :math:`r \approx 3.8` still rings at
:math:`\zeta \approx 0.18` when one side carries a nulling resistor in its
outer loop.  A much larger :math:`C_{c2}` (Butterworth, :math:`\zeta \approx 0.7`)
pulls the pair down onto the crossover and wrecks the measured PM.  RNMC
keeps :math:`C_{c2} = C_{c1}/4`: its inner capacitor wraps the second stage,
not the output stage, so this pair does not apply.

Gain requirement
~~~~~~~~~~~~~~~~

Once :math:`g_{m2}` is determined from the inner-pole condition, the
three-stage gain formula is used to derive :math:`g_{m3}`:

.. math::

   A_0 = g_{m1} \cdot R_{out1} \cdot g_{m2} \cdot R_{out2} \cdot g_{m3} \cdot R_{out3}

   \Rightarrow\quad g_{m3} \;\geq\; \frac{A_0}{g_{m1} \cdot R_{out1} \cdot g_{m2} \cdot R_{out2} \cdot R_{out3}}

The sizer takes :math:`g_{m3,\text{req}} = \max(g_{m3,\text{gain}},\; g_{m3,\text{PM}})`.

Only a phase-margin target sets :math:`g_{m2}`.  Without one the gain target
still counts: the two later stages share what the first leaves evenly,
:math:`g_{m2} = g_{m3} = \sqrt{A_0 / (g_{m1} R_{out1} R_{out2} R_{out3})}`, and
with no :math:`g_{m1}` either (no GBW or CMRR target) all three stages take
:math:`\sqrt[3]{A_0 / (R_{out1} R_{out2} R_{out3})}`.

Numerical example
~~~~~~~~~~~~~~~~~

The steps below are the NMC rules; an RNMC template then re-plans
:math:`g_{m2}`, :math:`C_{c2}` and :math:`g_{m3}` as described in
`RNMC: the inner pole pair`_.

Specification: :math:`I_{bias}=10\,\mu\text{A}`,
:math:`C_L=20\,\text{pF}`, :math:`SR=3.5\,\text{V/µs}`,
:math:`GBW=2.5\,\text{MHz}`, :math:`\text{PM}\geq 60^{\circ}`,
:math:`A_0 \geq 100\,\text{dB}`, :math:`I_{D2}/I_{bias}=2.5`,
:math:`I_{D3}/I_{bias}=10`
(``examples/three_stage_se_specs/spec_generic.yaml``), a current-mirror load.

1. **Cc1:** :math:`C_{c1} = \min(20\,\text{pF}/4,\; 10\,\mu\text{A} / 3.5\,\text{V/µs}) = 2.857\,\text{pF}`
2. **Cc2 (damping, ζ = 0.3 at r = 3.5):**
   :math:`C_{c2} = \min(2.857,\; 4 \times 0.3^2 \times 3.5 \times 20/2.5^2) = \min(2.857,\; 4.03) = 2.857\,\text{pF}`
3. **gm1 from GBW:** :math:`g_{m1} = 2\pi \times 2.5\,\text{MHz} \times 2.857\,\text{pF} = 44.88\,\mu\text{A/V}`
4. **θ for PM=60°:** :math:`\theta = 15^{\circ}`, :math:`\tan\theta = 0.2679`
5. **gm2 (inner pole):** :math:`g_{m2} \geq 44.88 \times 2.857/(2.857 \times 0.2679) = 167.5\,\mu\text{A/V}`
6. **gm3 (output pole, PM):** :math:`g_{m3} \geq 44.88 \times 20/(2.857 \times 0.2679) = 1172\,\mu\text{A/V}`
7. **gm3 (gain, 100 dB → 10⁵):** Using typical :math:`R_{out}\sim100\,\text{k}\Omega` per stage:
   :math:`g_{m3,\text{gain}} = 10^5/(44.88 \times 10^5 \times 167.5 \times 10^5 \times 10^5) \ll g_{m3,\text{PM}}`
   → PM dominates.
8. **gm3 (damping floor):** :math:`g_{m3} \geq 3.5 \times 167.5 = 586\,\mu\text{A/V}`, below step 6.
9. **Binding constraint:** :math:`g_{m3,\text{req}} = 1172\,\mu\text{A/V}` (output pole PM)

.. note::

   The output-stage :math:`g_{m3}` requirement for three-stage is much larger
   than the two-stage :math:`g_{m2}` at the same spec because the phase budget
   is split — each non-dominant pole must be ~3.7× farther than the single
   pole in the two-stage case.

.. _rnmc-inner-pair:

RNMC: the inner pole pair
~~~~~~~~~~~~~~~~~~~~~~~~~

With both caps on the first-stage output, the half-circuit nodal equations
(second stage inverting, third non-inverting, :math:`C_2` the parasitic on the
second-stage output — in practice the third stage's input gate) give, for high
stage gains, the denominator

.. math::

   s\,C_{c1} g_{m2} g_{m3}\,\bigl(1 + a_1 s + a_2 s^2\bigr),\qquad
   a_1 = \frac{C_{c2}\,\bigl((C_L + C_{c1})\,g_{m2} - C_{c1}\,g_{m3}\bigr)}{C_{c1}\,g_{m2}\,g_{m3}},\qquad
   a_2 = \frac{C_L\,C_{c2}\,K}{g_{m2}\,g_{m3}}

with :math:`K = 1 + C_2\,(1/C_{c2} + 1/C_{c1} + 1/C_L)`.  The two non-dominant
poles are the roots of :math:`1 + a_1 s + a_2 s^2`: a pair, damped by
:math:`\zeta = a_1 / (2\sqrt{a_2})`.  (:doc:`compensation_design_rules` derives these step by step.)  They sit in the
left half plane only while :math:`a_1 > 0`:

.. math::

   g_{m3} \;<\; g_{m2}\,\bigl(1 + C_L/C_{c1}\bigr)
   \qquad (g_{m3} < 5\,g_{m2}\ \text{at}\ C_{c1} = C_L/4)

The NMC rules above violate this routinely: they push :math:`g_{m3}` to its
ceiling for gain and leave :math:`g_{m2}` small, and the two-separate-poles PM
formula cannot see the problem.  For RNMC the sizer instead
(:func:`~circuitgenome.sizer.opamp.physics.loop.rnmc.stabilize_rnmc`):

1. **raises** :math:`g_{m2}` from the damping floor :math:`\zeta \ge 0.7`
   (closed form, :func:`~circuitgenome.sizer.opamp.physics.loop.compensation.rnmc_min_gm2_for_damping`)
   until the open-loop model's poles are damped to 0.7
   (:attr:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response.OpenLoopResponse.damping`) and the
   phase-margin spec holds, up to the second stage's weak-inversion ceiling
   (behind an output buffer the gm/Id pipeline builds a raised second stage
   wider than one PDK device from parallel fingers, so the gm it plans with is
   the gm it gets — issue #266);
2. then **raises** :math:`C_{c2}` in steps up to :math:`C_{c1}`;
3. and only as a last resort **caps** :math:`g_{m3}` (on the third stage's
   input device, so a non-inverting stage's mirror keeps its sizing).

When no choice meets both :math:`\zeta \ge 0.7` and the PM spec, the PM spec
(which SPICE verifies) comes first, keeping :math:`\zeta \ge 0.5`: the
best-damped choice that meets it, else the highest-PM one; an advisory is
emitted either way.  The phase
margin itself comes from the full transfer function evaluated on a frequency
sweep (:attr:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response.OpenLoopResponse.phase_margin_deg`),
including the stage-output parasitics, the third stage's mirror pole, each
compensation branch's series resistor and — on the ``*_buffered_*`` templates
— the source-follower output buffer and the drains on the third stage's output
(on both halves of a fully-differential amplifier, coupled by the CMFB, issues
#266, #269 and #315),
and is the
**worst over every 0 dB crossing** — a lightly damped pair that lifts
the gain back above 0 dB after the phase has passed :math:`-180^{\circ}` is a
negative gain margin and reports a negative PM; an open loop with
right-half-plane poles reports 0°.  :doc:`rnmc_stability` walks through that
model step by step, with the background on pole pairs and damping.

The buffer matters: :math:`C_{c1}` returns to the third stage's output, which
then drives only the follower's gate, not :math:`C_L`.  With so little
capacitance there the stability condition tightens to roughly
:math:`g_{m3} < g_{m2}`, and a follower driving :math:`C_L` presents a
negative input resistance above :math:`g_{m,f}/C_L` inside that loop.  Buffered
designs that cannot be damped with :math:`g_{m2}`, :math:`C_{c2}` and
:math:`g_{m3}` are reported with the RHP margin (0°) and an advisory; the
follower itself is not re-sized.

The square-law sizer applies these rules to its requirement estimates.  The gm/Id
pipeline applies them after geometry
(:mod:`~circuitgenome.sizer.opamp.gmid.refine.rnmc`): its DC-bias repair can move the
input pair's :math:`g_{m1}` far above the GBW requirement (a ptm45 FD fixture
lands at 27×), and only the sized circuit shows the third stage's real gate
capacitance.  A :math:`g_{m2}` raise that breaks the stage-interface bias window
is undone, leaving :math:`C_{c2}` and :math:`g_{m3}` as the knobs.

Fully-differential three-stage
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

For FD topologies, the sizer applies the same equations to each output path
independently (using ``second_stage_p``/``third_stage_p`` as the representative
path).  Power needs no special case: like every topology's, it is the
current the planned devices draw from ``vdd!``, by KCL at the rail
(:func:`~circuitgenome.sizer.opamp.physics.extract.supply.vdd_supply_currents`), so
both output paths, both branches of a non-inverting stage, the CMFB and each
bias leg count once (issue #285):

.. math::

   P = (V_{DD} - V_{SS}) \sum_{\text{devices on } V_{DD}} |I_{DS}|

Cross-slot symmetry constraints (``second_stage_p`` ↔ ``second_stage_n``
and ``third_stage_p`` ↔ ``third_stage_n``) force identical W/L on both
output paths, ensuring balanced differential swing.

Operating-point mapping for three-stage
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Slot
     - :math:`I_{DS}` assignment
   * - ``input_pair``
     - :math:`I_{bias}/2` per transistor
   * - ``load``
     - :math:`I_{bias}/2` per transistor
   * - ``tail_current``
     - :math:`I_{bias}`
   * - ``second_stage``
     - :math:`I_{D2} = \text{ratio}_2 \times I_{bias}`
   * - ``third_stage``
     - :math:`I_{D3} = \text{ratio}_3 \times I_{bias}`
   * - ``comp1`` / ``comp2``
     - capacitors — no :math:`I_{DS}`
   * - ``bias_gen``
     - :math:`I_{bias}` (conservative)
