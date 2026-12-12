"""The knob space of the knob search: which knobs a circuit has, how far each
may move, and how one knob setting becomes the sizer's input.

The gm/Id sizer makes a few design choices on its own, the same for every
circuit: the channel length of each kind of building block, the gm/Id of the
blocks where gm/Id is a fixed choice rather than solved from the spec, and
how much current each later stage draws compared with the input stage.  The
knob search (#373) turns those choices as knobs and lets the sizer work out
the rest.  A circuit's knobs are:

* ``<block>.l_mult`` for every block the circuit uses: the block's channel
  length, as a multiple of the technology's shortest one;
* ``<block>.gm_id`` for a block whose gm/Id is a fixed choice (current
  sources, cascodes, the output follower).  A signal block's gm/Id is solved
  by the sizer, so it is no knob;
* each stage current ratio the circuit has
  (:class:`~circuitgenome.sizer.opamp.models.SizingSpec` fields).

A knob's default is the technology's own choice
(:func:`~circuitgenome.sizer.opamp.gmid.intent_for_tech`), the intent
:func:`~circuitgenome.sizer.opamp.sizer.size_circuit` uses when it is given
none, so the default knob setting sizes the circuit exactly as the sizer does
on its own.  Each knob runs from half to twice its default on a log scale,
clipped to what the technology allows.  :func:`circuit_knobs` lists a
circuit's knobs, :func:`decode_knobs` turns one value per knob into the
:class:`~circuitgenome.sizer.opamp.gmid.GmIdIntent` and spec that
:func:`~circuitgenome.sizer.opamp.sizer.size_circuit` takes as
``intent=`` and ``spec``, and :func:`latin_hypercube` spreads sample points
over the knob box.

The knob-search benchmark (``scripts/gen_knob_search_benchmark.py``) drew its
samples from this space, and the knob search
(:mod:`~circuitgenome.sizer.opamp.knob_search`) draws its candidates from it.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, replace

from circuitgenome.recognizer.models import FunctionalBlockRecognitionResult
from circuitgenome.synthesizer.models import TopologyTemplate

from ..devices.gmid_lut import GmIdLut
from ..models import TechParams
from .gmid import BlockIntent, GmIdIntent, intent_for_tech, resolve_transistor_intents
from .gmid.structure import analyze_circuit
from .models import SizingSpec
from .physics.structure.conventions import SECOND_STAGE_SLOTS, THIRD_STAGE_SLOTS

#: How far a knob may move from its default, as a factor: from
#: ``default / RANGE_FACTOR`` to ``default × RANGE_FACTOR``.
RANGE_FACTOR = 2.0
#: Significant digits a knob value is rounded to, so that a value written to a
#: file sizes exactly as it did before it was written.
KNOB_DIGITS = 4

#: Each stage current ratio, and the slots whose presence makes it a knob.
_RATIO_SLOTS = {
    "second_stage_current_ratio": SECOND_STAGE_SLOTS,
    "third_stage_current_ratio": THIRD_STAGE_SLOTS,
}


@dataclass(frozen=True)
class Knob:
    """One knob of the knob search and the range it may move over.

    :param name: ``"<block>.<field>"`` for a block's design choice, such as
        ``"<block>.l_mult"`` or ``"<block>.gm_id"``, or the name of a spec
        field: a stage current ratio of
        :class:`~circuitgenome.sizer.opamp.models.SizingSpec`.
    :param default: the value the sizer uses when nobody overrides it.
    :param low: the smallest value.
    :param high: the largest value.
    """
    name: str
    default: float
    low: float
    high: float

    def value_at(self, u: float) -> float:
        """The knob value at position ``u`` of its log-uniform range.

        :param u: the position, 0 at ``low`` and 1 at ``high``.
        :returns: the value, rounded to :data:`KNOB_DIGITS` significant digits.
        """
        return round_sig(self.low * (self.high / self.low) ** u, KNOB_DIGITS)

    def unit_of(self, value: float) -> float:
        """Where ``value`` sits in the log-uniform range, 0 at ``low``, 1 at ``high``.

        :param value: a knob value.
        :returns: its normalised position.
        """
        return math.log(value / self.low) / math.log(self.high / self.low)


def round_sig(value: float, digits: int) -> float:
    """``value`` rounded to ``digits`` significant digits.

    :param value: the number.
    :param digits: how many significant digits to keep.
    :returns: the rounded number.
    """
    return float(f"{value:.{digits}g}")


def make_knobs(blocks: set[str], ratio_fields: list[str], spec: SizingSpec,
               block_intents: dict[str, BlockIntent], l_mult_max: float,
               gm_id_min: float, gm_id_max: float) -> list[Knob]:
    """The knobs of one circuit, with their ranges.

    Every block the circuit uses gets an ``l_mult`` knob; a block whose default
    gm/Id is fixed (current sources, cascodes, the follower) also gets a
    ``gm_id`` knob, while a signal block's gm/Id is solved by the sizer and is
    no knob.  Each stage current ratio the circuit has is a knob too.

    :param blocks: the functional-block names the circuit's devices resolve to.
    :param ratio_fields: the stage current ratio fields the circuit has.
    :param spec: the circuit's spec, whose ratios are the ratio defaults.
    :param block_intents: the design intent of every block, whose ``l_mult``
        and ``gm_id`` are the block knobs' defaults: the technology's own
        (:func:`~circuitgenome.sizer.opamp.gmid.intent_for_tech`).
    :param l_mult_max: the longest channel length the technology allows, as a
        multiple of its shortest one.
    :param gm_id_min: the gm/Id table's smallest gm/Id in 1/V.
    :param gm_id_max: the gm/Id table's largest gm/Id in 1/V.
    :returns: the knobs, blocks in the order of ``block_intents``, then the
        ratios.
    """
    knobs = []
    for block, intent in block_intents.items():
        if block not in blocks:
            continue
        knobs.append(knob_around(f"{block}.l_mult", intent.l_mult, 1.0, l_mult_max))
        if intent.gm_id is not None:
            knobs.append(knob_around(f"{block}.gm_id", intent.gm_id, gm_id_min, gm_id_max))
    for field in ratio_fields:
        knobs.append(knob_around(field, getattr(spec, field)))
    return knobs


def knob_around(name: str, default: float, floor: float = 0.0,
                ceiling: float = math.inf) -> Knob:
    """A knob that may move :data:`RANGE_FACTOR` either way from its default.

    :param name: the knob's name.
    :param default: its default value.
    :param floor: the smallest value allowed.
    :param ceiling: the largest value allowed.
    :returns: the knob, from ``default / RANGE_FACTOR`` to
        ``default × RANGE_FACTOR``, clipped to ``[floor, ceiling]``.
    """
    return Knob(name, default, max(default / RANGE_FACTOR, floor),
                min(default * RANGE_FACTOR, ceiling))


def circuit_knobs(fbr_result: FunctionalBlockRecognitionResult,
                  topology: TopologyTemplate, tech: TechParams,
                  spec: SizingSpec) -> list[Knob]:
    """The knobs of one circuit, read from its recognised structure.

    :param fbr_result: the circuit's functional-block recognition result, in
        topology mode (what :func:`~circuitgenome.sizer.opamp.sizer.size_circuit`
        takes).
    :param topology: the template ``fbr_result`` was assigned against.
    :param tech: the technology, for its own design intent and its length and
        gm/Id limits; it needs a gm/Id table.
    :param spec: the circuit's spec.
    :returns: :func:`make_knobs` for the blocks and stages it has.
    """
    view = analyze_circuit(fbr_result, topology)
    blocks = {ti.block for ti in resolve_transistor_intents(
        view.all_transistors, view.cascode_refs).values()}
    ratio_fields = [field for field, slots in _RATIO_SLOTS.items()
                    if any(view.slot_transistors.get(s) for s in slots)]
    axis = GmIdLut(tech.gmid_lut).gm_id_axis
    return make_knobs(blocks, ratio_fields, spec,
                      intent_for_tech(tech.name).block_intents,
                      tech.length.max / tech.length.min,
                      float(axis[0]), float(axis[-1]))


def decode_knobs(knobs: list[Knob], values: list[float], spec: SizingSpec,
                 tech: TechParams) -> tuple[GmIdIntent, SizingSpec]:
    """The intent and spec that size a circuit at one knob vector.

    :param knobs: the circuit's knobs.
    :param values: one value per knob.
    :param spec: the circuit's spec; a knob named after one of its fields
        replaces that field.
    :param tech: the technology, whose own intent
        (:func:`~circuitgenome.sizer.opamp.gmid.intent_for_tech`) is the
        starting point.
    :returns: ``(intent, spec)``: the technology's
        :class:`~circuitgenome.sizer.opamp.gmid.GmIdIntent` with the knobbed
        blocks replaced and everything else, its resistor settings included,
        kept, and the spec with the knobbed fields (the stage current ratios)
        replaced.
    """
    base = intent_for_tech(tech.name)
    blocks = dict(base.block_intents)
    ratios = {}
    for knob, value in zip(knobs, values):
        if "." in knob.name:
            block, field = knob.name.split(".")
            blocks[block] = replace(blocks[block], **{field: value})
        else:
            ratios[knob.name] = value
    return replace(base, block_intents=blocks), replace(spec, **ratios)


def latin_hypercube(n: int, dims: int, seed_text: str) -> list[list[float]]:
    """A Latin hypercube in the unit cube: each axis cut into ``n`` equal
    strata, one point in each, the strata paired at random across axes.

    :param n: the number of points.
    :param dims: the number of axes.
    :param seed_text: the seed; the same text gives the same points.
    :returns: ``n`` points, each a list of ``dims`` numbers in ``[0, 1)``.
    """
    rng = random.Random(seed_text)
    columns = []
    for _ in range(dims):
        strata = list(range(n))
        rng.shuffle(strata)
        columns.append([(s + rng.random()) / n for s in strata])
    return [list(point) for point in zip(*columns)]
