# A circuit type is a record the designer reads, drawn from two working cases

The designer designs one **circuit type** per run: the op-amp or the LDO. What
a run needs to know of a type is one frozen record, `CircuitType` in
`designer/circuit_types.py`:

- the type's name;
- how its spec is loaded and checked;
- its metric table;
- the criteria its best designs are ranked by;
- the function that sizes, measures and judges one candidate.

`CIRCUIT_TYPES` lists the records by name, and `type_of(template)` finds a
template's type. The record holds **only what both the op-amp and the LDO
need**, and was written after both worked end to end (#349 step 4, #391), not
before.

## Considered Options

- **Design the interface up front, from the op-amp alone.** Rejected by #349:
  one case cannot tell which of the op-amp's steps are general.
  - The LDO showed several op-amp assumptions only once it ran: sizing from a
    netlist through the recognizer, a gain gate, the retarget loop and the
    knob search, an output at the input's level.
  - An interface guessed from the op-amp would have carried them all.
- **A base class or protocol with one subclass per type** (methods for
  `size`, `simulate`, `judge`, …). Rejected:
  - the two types share the *judging* of a measurement, not the steps before
    it;
  - an LDO is sized from its synthesized circuit, an op-amp from its netlist.

  A protocol would force one of them through the other's steps, or grow
  optional methods that one type leaves empty.
- **A record of data and one evaluate function (chosen).** Each type's
  `evaluate` runs its own steps. The rule both share lives in one place each:
  - judging a measurement against the spec by the type's metric table
    (`designer._judge`, `sizer.models.normalized_margins`);
  - the per-template accounting;
  - the best-point ranking;
  - the report.

## Consequences

- **Adding a circuit type** takes:
  - its YAML files in the synthesizer's `CIRCUIT_TYPE_FILES`;
  - its sizer and benches;
  - one `CircuitType` record with its spec class, metric table, best criteria
    and evaluate function.

  The designer's loop, the report and the CLI's `design` tables then serve it
  unchanged.
- **The record holds no op-amp-only option.** The retarget loop and the knob
  search stay parameters of `design()` that only an op-amp run accepts. They
  move into the record when a second type needs them.
- **Two layers name the types.** The synthesizer keeps its own table of
  files, because it is the lower layer and cannot import the designer. The
  designer's registry uses the same names, and a test keeps them equal.
- **The netlist commands stay op-amp-only.** `size`, `optimize` and
  `recognize` start from the recognizer, which knows no LDO yet; they refuse
  an LDO template and point to `design --topology`. An LDO recognizer (#394)
  would lift that.
- **A third and a fourth type fitted unchanged.** The comparator (#393, #417)
  and the VCO (#422) are records like the other two: their YAML files, their
  sizers and benches (`sizer/comparator/`, `sizer/vco/`), and an evaluate
  function each. Their one addition each, failing a comparator that decides
  the wrong way and a VCO that does not oscillate rail to rail, lives in that
  function, before the shared judging.
- **A fifth type fitted unchanged too.** The active filter (#488, #494) is a
  record like the others: its YAML files, its sizer and bench
  (`sizer/filter/`), and an evaluate function. It adds no must-work check: a
  circuit that does not filter misses its cutoff or stopband bound in the
  shared judging. Like the LDO, it passes on the bias current its sizer kept
  (`ibias_a`).
- **So did a sixth.** The bandgap reference (#488, #502) is a record like the
  others, with its sizer and benches in `sizer/bandgap/`. Its one addition,
  failing a bandgap that does not start up, lives in its evaluate function
  before the shared judging, like the comparator's and the VCO's. It skips
  the op-amp sizer's bias check, which is pessimistic at a PNP's voltage.
- **And a seventh.** The charge pump (#489, #507) is a record like the
  others, with its sizer and bench in `sizer/charge_pump/`. It adds no
  must-work check. It is the first type with metrics its sizer does not
  predict (the two pulse charges): the record needed nothing for that, since
  the shared judging reads the measurement and takes a metric table whose
  rows a sizing may leave out.
- **And an eighth.** The sample-and-hold (#489, #512) is a record like the
  others, with its sizer and bench in `sizer/sample_hold/`. Its one
  addition, failing a circuit whose output has not settled when the track
  phase ends, lives in its evaluate function before the shared judging, like
  the comparator's, the VCO's and the bandgap's must-work checks.
- **The number 0002 is not reused.** `0002-walkthroughs-as-raw-html.md` was
  added and later deleted (`6f5aefa`), and its number is in the history.
