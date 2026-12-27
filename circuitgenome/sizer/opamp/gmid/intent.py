"""Design intent for the gm/Id sizer, as an explicit three-level hierarchy.

In the gm/Id methodology the transconductance efficiency ``gm/Id`` of a device is
a **design choice** that selects its inversion region (strong ~5–8 /V, moderate
~10–16 /V, weak ~18–25 /V).  This module makes the *intent* behind those choices
explicit and layered, so the sizing flow reads top-down:

    Circuit intent (spec)            ── SizingSpec: gain, GBW, PM, swing, power …
            │                           (the *what*; lives in sizer.models)
            ▼
    Functional-block intent          ── BlockIntent: per building block, the role,
            │                           gm/Id region, L multiple and the *rationale*.
            ▼
    Transistor intent                ── TransistorIntent: the block intent resolved
                                        onto each device (role, gm/Id, L, block, why).

The middle layer is the tunable one and the extension point: each functional
building block carries its own gm/Id region and a human-readable reason, and a
caller (or a future optimizer) can override a single block's region while the
rest fall back to the defaults below.

A functional building block is *not* the same as an FBR slot: one slot can hold
devices of different roles (e.g. a gain stage's signal driver **and** its
current-source load both live in the ``second_stage`` slot).  So a block is keyed
by ``(slot, role)`` via :func:`functional_block`, matching the design-intent
taxonomy (input stage, gain stage, active load, tail source, …).

Design-intent table (defaults):

.. list-table::
   :header-rows: 1
   :widths: 22 18 60

   * - Building block
     - gm/Id (1/V)
     - Design intent
   * - Input stage
     - solved
     - Diff voltage → current: high gm, low noise, matching
   * - Gain stage
     - solved
     - Increase voltage gain while keeping stability
   * - Output stage (source-follower buffer)
     - 15 (moderate)
     - Isolate the last gain stage from the load: low output impedance, swing headroom
   * - Active / stage load
     - 10 (strong-ish)
     - Supply a stage's branch current from a bias net, with high output resistance
   * - Tail current source
     - 10 (strong-ish)
     - Set bias current with saturation headroom and high rout
   * - Bias generator
     - 10 (strong-ish)
     - Generate stable, low-sensitivity bias currents
   * - CMFB
     - 10 (strong-ish)
     - Regulate the output common-mode voltage
   * - Cascode
     - 8 (strong)
     - Increase output resistance with a small Vdsat
   * - Stage cascode
     - 8 (strong)
     - The cascode on a gain stage's signal device: short, so it stays fast

"solved" = gm/Id is not a free knob for signal devices; it is set to
``gm_required / Id`` to meet the spec (see :meth:`GmIdModel.geometry_for`).  Before
that requirement is known, the device model assumes the input stage's
``nominal_gm_id`` for every signal device (:meth:`GmIdIntent.role_policy`).  The
source-follower output stage is the exception: it is a signal device (its gate is
the signal) but carries a *fixed* gm/Id, because it never gets a gm requirement —
its job is buffering, not gain.

A current-mirror load is not an "Active / stage load".  The gates of its devices
sit on the mirror's own diode node, which is a signal net, so they are signal
devices and :func:`functional_block` gives them the gain-stage block and its
channel length.  No gm is required of them, so the geometry pass sizes them at
the ``current_source`` block's gm/Id, where :meth:`GmIdModel.geometry_for` puts
a device that has neither a gm target nor a gm/Id of its own.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

from ...devices.device_model import CASCODE, CURRENT_SOURCE, SIGNAL
from ...devices.gmid_model import GmIdPolicy
from ..physics.structure.conventions import STAGE_SLOTS, is_signal_device, stage_cascode

# --- gm/Id inversion regions used as the block defaults (1/V) ----------------
_MODERATE = 14.0        # signal nominal (pre-geometry estimate); real gm/Id is solved
_STRONG = 10.0          # current source: headroom + output resistance
_STRONG_CASCODE = 8.0   # cascode: small Vdsat to preserve stacked headroom
_FOLLOWER = 15.0        # follower buffer: low R_out (1/gm) + small V_ov to preserve output swing

# --- channel length as a multiple of L_min -----------------------------------
_L_SIGNAL = 2.0         # signal: balance gain and ft
_L_CS = 4.0             # current source: longer L → higher output resistance
_L_CASCODE = 3.0        # cascode
_L_FOLLOWER = 1.0       # follower: no gain to protect → short L for ft / output-pole speed
_L_STAGE_CASCODE = 1.0  # a gain stage's own cascode: short L keeps its pole above the Miller loop


@dataclass(frozen=True)
class BlockIntent:
    """Design intent for one functional building block (Level 2).

    :param role: the sizing role — ``SIGNAL`` (gm solved from the spec),
        ``CURRENT_SOURCE`` or ``CASCODE``.
    :param gm_id: target gm/Id in 1/V, or ``None`` when it is *solved* from the
        gm requirement (all signal blocks).  This is the one free knob a caller
        or optimizer overrides per block.
    :param l_mult: channel length as a multiple of ``length.min``.
    :param rationale: why this region/length — carried onto each device's
        :class:`TransistorIntent` so the choice is explainable, not implicit.
    :param nominal_gm_id: gm/Id in 1/V assumed for a block whose ``gm_id`` is
        solved, before the gm requirement that solves it is known; ``None`` on
        every block but ``input_stage``, the one :meth:`GmIdIntent.role_policy`
        reads it from.
    """
    role: str
    gm_id: float | None
    l_mult: float
    rationale: str
    nominal_gm_id: float | None = None


@dataclass(frozen=True)
class TransistorIntent:
    """A block intent resolved onto a single device (Level 3).

    The per-device design intent that drives :meth:`GmIdModel.geometry_for`:
    the resolved ``role``/``gm_id``/``l_mult`` plus the functional ``block`` it
    came from and the ``rationale`` for reporting.
    """
    ref: str
    block: str
    role: str
    gm_id: float | None
    l_mult: float
    rationale: str


# --- the default per-building-block intent registry --------------------------
DEFAULT_BLOCK_INTENTS: dict[str, BlockIntent] = {
    "input_stage": BlockIntent(
        SIGNAL, None, _L_SIGNAL,
        "Convert the differential input voltage to current with high gm, low "
        "noise and good matching. gm/Id is solved to meet GBW/gain (moderate "
        "inversion); a small L multiple balances gain and ft.",
        nominal_gm_id=_MODERATE),
    "gain_stage": BlockIntent(
        SIGNAL, None, _L_SIGNAL,
        "Increase voltage gain while maintaining stability. gm/Id is solved "
        "from the required gm; L favours a gain/ft balance. Also sizes a "
        "signal-gated device outside a gain stage, such as a current-mirror "
        "load: no gm is required of it, so it runs at the current-source gm/Id."),
    "output_stage": BlockIntent(
        SIGNAL, _FOLLOWER, _L_FOLLOWER,
        "Source-follower output buffer (gain ~ 1): isolate the last gain stage "
        "from the load. Moderate gm/Id for low output impedance (1/gm) and a "
        "small V_ov to preserve output swing; short L for ft / output-pole speed."),
    "active_load": BlockIntent(
        CURRENT_SOURCE, _STRONG, _L_CS,
        "First-stage load device gated from a bias net, such as a folded "
        "cascode's folding current source: supply the branch current with "
        "high output resistance. Strong-ish inversion (low gm/Id) for "
        "headroom and rout; a long L raises rout. A current-mirror load is "
        "gated from its own diode node and is a gain_stage device instead."),
    "stage_load": BlockIntent(
        CURRENT_SOURCE, _STRONG, _L_CS,
        "Current-source load of a gain/output stage: high output resistance "
        "for gain. Strong-ish inversion, long L."),
    "tail_current": BlockIntent(
        CURRENT_SOURCE, _STRONG, _L_CS,
        "Tail current source: set the input-pair bias current with adequate "
        "saturation headroom and high rout. A low gm/Id (strong inversion) "
        "maximises the headroom."),
    "bias_generator": BlockIntent(
        CURRENT_SOURCE, _STRONG, _L_CS,
        "Generate stable, low-sensitivity reference currents for the mirrors it "
        "drives. Strong inversion, long L to match those mirrors."),
    "cmfb": BlockIntent(
        CURRENT_SOURCE, _STRONG, _L_CS,
        "Common-mode feedback devices: regulate the output common-mode voltage. "
        "(Resistive-sense averaging is set separately by cmfb_sense_r.)"),
    "cascode": BlockIntent(
        CASCODE, _STRONG_CASCODE, _L_CASCODE,
        "Increase output resistance while preserving the stacked headroom. "
        "Strong inversion for a small Vdsat; a moderate L."),
    "stage_cascode": BlockIntent(
        CASCODE, _STRONG_CASCODE, _L_STAGE_CASCODE,
        "The cascode on a gain stage's signal device. The stage's signal "
        "current passes through it, inside the Miller loop around the stage, "
        "so the pole at its source must stay above that loop's bandwidth: the "
        "shortest L. Strong inversion for a small Vdsat."),
    "current_source": BlockIntent(
        CURRENT_SOURCE, _STRONG, _L_CS,
        "Generic current source: accurate current with high output resistance. "
        "Strong-ish inversion, long L."),
}

# (slot, role) → functional-block name.  Signal devices split by stage, and a
# signal device in any other slot (a mirror load, the CMFB amplifier) is a
# gain_stage device; every other non-cascode device is a current source of
# some kind.
_SIGNAL_BLOCK = {
    "input_pair": "input_stage",
    "second_stage": "gain_stage", "second_stage_p": "gain_stage",
    "second_stage_n": "gain_stage",
    "third_stage": "gain_stage", "third_stage_p": "gain_stage",
    "third_stage_n": "gain_stage",
    # Source-follower output-buffer slots (the *_buffered_* topologies) — the
    # only slots mapping to the output_stage (follower) block.
    "output_stage": "output_stage", "output_stage_p": "output_stage",
    "output_stage_n": "output_stage",
}
_CS_BLOCK = {
    "load": "active_load",
    "tail_current": "tail_current",
    "bias_gen": "bias_generator",
    "cmfb": "cmfb",
    "second_stage": "stage_load", "second_stage_p": "stage_load",
    "second_stage_n": "stage_load",
    "third_stage": "stage_load", "third_stage_p": "stage_load",
    "third_stage_n": "stage_load",
    "output_stage": "stage_load", "output_stage_p": "stage_load",
    "output_stage_n": "stage_load",
}


def functional_block(slot: str, is_signal: bool, is_cascode: bool,
                     on_signal_device: bool = False) -> str:
    """Functional-building-block name for a device in ``slot`` with its role.

    Signal takes precedence (a cascode is never a signal device), matching the
    role assignment the sizer used before this registry existed.

    A signal device in a slot that is neither the input pair's nor a stage's
    is a ``gain_stage`` device too.  That covers a current-mirror load, whose
    gates sit on its own diode node, a load the CMFB loop drives, and the CMFB
    amplifier's own signal devices.  So ``active_load`` names only the load
    devices gated from a bias net, such as a folded cascode's folding current
    sources.

    :param slot: the FBR slot the device is in.
    :param is_signal: the device's gate is driven by a signal net.
    :param is_cascode: the device is stacked on another of its slot.
    :param on_signal_device: the device is sized as the cascode on a gain
        stage's signal device (:func:`stage_cascode_refs`, issue #544), which
        passes the stage's signal current.
    :returns: the block's name, a key of :data:`DEFAULT_BLOCK_INTENTS`.
    """
    if is_signal:
        return _SIGNAL_BLOCK.get(slot, "gain_stage")
    if on_signal_device:
        return "stage_cascode"
    if is_cascode:
        return "cascode"
    return _CS_BLOCK.get(slot, "current_source")


def stage_cascode_refs(all_transistors: dict[str, tuple]) -> set[str]:
    """Refs of the devices sized as a gain stage's own cascode.

    They are the cascode stacked on a second or third stage's signal device
    (:func:`~circuitgenome.sizer.opamp.physics.structure.conventions.stage_cascode`),
    and every device of its type on its gate net: the bias generator's level
    diode for that rail, which the geometry pass sizes the cascode as a
    ratio copy of.

    :param all_transistors: ref -> ``(device, slot)``, each device once.
    :returns: the refs.
    """
    stages: dict[str, list] = {}
    for device, slot in all_transistors.values():
        if slot in STAGE_SLOTS:
            stages.setdefault(slot, []).append(device)
    gates = {(cascode.terminals.get("g"), cascode.type)
             for devs in stages.values() for device in devs
             if is_signal_device(device)
             and (cascode := stage_cascode(device, devs)) is not None}
    return {device.ref for device, _slot in all_transistors.values()
            if (device.terminals.get("g"), device.type) in gates}


def resolve_transistor_intents(
    all_transistors: dict[str, tuple],   # ref → (Device, slot_name)
    cascode_refs: set[str],
    block_intents: dict[str, BlockIntent] = DEFAULT_BLOCK_INTENTS,
) -> dict[str, TransistorIntent]:
    """Resolve the block registry onto every device (Level 2 → Level 3).

    :param all_transistors: ref -> ``(device, slot)``, each device once.
    :param cascode_refs: refs of the stacked (cascode) current-source devices.
    :param block_intents: block name -> the block's design intent; it must
        have every name :func:`functional_block` can return.
    :returns: ref -> the device's resolved intent.
    """
    out: dict[str, TransistorIntent] = {}
    on_signal_device = stage_cascode_refs(all_transistors)
    for ref, (device, slot) in all_transistors.items():
        block = functional_block(slot, is_signal_device(device), ref in cascode_refs,
                                 ref in on_signal_device)
        bi = block_intents[block]
        out[ref] = TransistorIntent(ref=ref, block=block, role=bi.role,
                                    gm_id=bi.gm_id, l_mult=bi.l_mult,
                                    rationale=bi.rationale)
    return out


@dataclass(frozen=True)
class GmIdIntent:
    """Circuit-wide gm/Id design intent: the block registry and two resistor knobs.

    Every L and gm/Id choice lives once, in ``block_intents`` (defaulting to
    :data:`DEFAULT_BLOCK_INTENTS`).  Where the device model needs one choice per
    *role* rather than per block, it reads three of those blocks
    (:meth:`role_policy`).  The two resistor knobs configure the resistor network
    the block registry does not cover.  To retune a single building block, pass a
    copy of ``block_intents`` with that entry replaced.

    :param block_intents: per-functional-block design intent (Level 2).
    :param degeneration_factor: ``gm1·R`` for a source-degenerated input pair —
        sets each degeneration resistor to ``factor/gm1`` and the effective input
        transconductance to ``gm1/(1+factor)`` (0 = no degeneration).
    :param cmfb_sense_r: resistance (Ω) of each resistive-sense CMFB averager
        resistor — large so it doesn't load the differential output.
    """
    block_intents: dict[str, BlockIntent] = field(
        default_factory=lambda: dict(DEFAULT_BLOCK_INTENTS))
    degeneration_factor: float = 0.5  # gm1·R for a degenerated input pair (0 = none)
    cmfb_sense_r: float = 1.0e6       # CMFB resistive-sense averager R (Ω, large)

    def role_policy(self) -> GmIdPolicy:
        """The L and gm/Id per role that the device model falls back on.

        The model uses them where it knows a device's role but not its block:
        the gds estimate made before any size exists, and a device sized
        without its own L or gm/Id.  A signal device reads the ``input_stage``
        block (its ``l_mult`` and ``nominal_gm_id``), a current source the
        ``current_source`` block and a cascode the ``cascode`` block.

        :returns: the policy that
            :class:`~circuitgenome.sizer.devices.gmid_model.GmIdModel`
            is built with.
        """
        signal = self.block_intents["input_stage"]
        current_source = self.block_intents["current_source"]
        cascode = self.block_intents["cascode"]
        return GmIdPolicy(
            signal_l_mult=signal.l_mult,
            cs_l_mult=current_source.l_mult,
            cascode_l_mult=cascode.l_mult,
            signal_nominal_gmid=signal.nominal_gm_id,
            cs_gmid=current_source.gm_id,
            cascode_gmid=cascode.gm_id,
        )


DEFAULT_INTENT = GmIdIntent()


def make_intent(
    *,
    signal_l_mult: float = _L_SIGNAL,
    cs_l_mult: float = _L_CS,
    cascode_l_mult: float = _L_CASCODE,
    follower_l_mult: float = _L_FOLLOWER,
    signal_gm_id: float = _MODERATE,
    cs_gm_id: float = _STRONG,
    cascode_gm_id: float = _STRONG_CASCODE,
    follower_gm_id: float = _FOLLOWER,
) -> GmIdIntent:
    """Build a :class:`GmIdIntent` with one L and gm/Id per role, applied to every
    block of that role in :data:`DEFAULT_BLOCK_INTENTS`.

    Signal-block gm/Id stays *solved* (``None``); the follower ``output_stage``
    keeps its own fixed gm/Id and (short) L, tunable via ``follower_*``.  The
    ``stage_cascode`` block takes the cascode gm/Id and keeps its own short L,
    which is a stability choice, not a role's.

    :param signal_l_mult: L multiple of the signal blocks.
    :param cs_l_mult: L multiple of the current-source blocks.
    :param cascode_l_mult: L multiple of the ``cascode`` block.
    :param follower_l_mult: L multiple of the ``output_stage`` follower.
    :param signal_gm_id: the ``input_stage`` block's ``nominal_gm_id``, assumed
        for every signal device before its gm/Id is solved.
    :param cs_gm_id: gm/Id of the current-source blocks.
    :param cascode_gm_id: gm/Id of the ``cascode`` block.
    :param follower_gm_id: gm/Id of the ``output_stage`` follower.
    :returns: the intent, its resistor knobs at their defaults.
    """
    def _tune(name: str, bi: BlockIntent) -> BlockIntent:
        """Apply this call's per-role L and gm/Id to one default block.

        :param name: the block's name, a key of :data:`DEFAULT_BLOCK_INTENTS`.
        :param bi: the block's default intent.
        :returns: a copy of ``bi`` with its role's L multiple and gm/Id.
        """
        if name == "output_stage":               # source-follower buffer
            return replace(bi, l_mult=follower_l_mult, gm_id=follower_gm_id)
        if name == "input_stage":                  # also the signal role's nominal gm/Id
            return replace(bi, l_mult=signal_l_mult, nominal_gm_id=signal_gm_id)
        if bi.role == SIGNAL:                        # gm/Id solved → leave None
            return replace(bi, l_mult=signal_l_mult)
        if name == "stage_cascode":                # keeps its own short L
            return replace(bi, gm_id=cascode_gm_id)
        if bi.role == CASCODE:
            return replace(bi, l_mult=cascode_l_mult, gm_id=cascode_gm_id)
        return replace(bi, l_mult=cs_l_mult, gm_id=cs_gm_id)   # current sources

    blocks = {n: _tune(n, bi) for n, bi in DEFAULT_BLOCK_INTENTS.items()}
    return GmIdIntent(block_intents=blocks)


# --- per-technology gm/Id intent registry (issue #77) ------------------------
# The DEFAULT_INTENT knobs were tuned for ptm45 (45 nm, low intrinsic gain at
# L_min); a tech with a larger L_min can register its own SPICE-tuned intent
# here (build it with make_intent to retune every block of a role at once).
# Any tech not listed falls back to DEFAULT_INTENT (ptm45 included).
#
# Intentionally empty for now: a SPICE sweep of the two-stage SE spec (#77)
# found gf180mcu already meets it under DEFAULT_INTENT (L-policy changes moved
# neither the acceptance rate nor the worst-case margin), and sky130's failures
# are non-policy (SPICE .op non-convergence + the second-stage weak-inversion gm
# ceiling), so no L-policy override recovers them.  See the issue for the data.
INTENT_BY_TECH: dict[str, GmIdIntent] = {}


def intent_for_tech(name: str) -> GmIdIntent:
    """Per-tech gm/Id intent from :data:`INTENT_BY_TECH` (``DEFAULT_INTENT`` if
    the tech is not registered).

    :param name: the technology's name, e.g. ``"ptm45"``.
    :returns: the tech's registered intent, or ``DEFAULT_INTENT``.
    """
    return INTENT_BY_TECH.get(name, DEFAULT_INTENT)
