"""Per-metric ngspice testbenches.

Each testbench builds an independent deck around the sized DUT block and is
best-effort: a measurement that fails to converge/parse returns ``None``
instead of raising.

There is one module per measurement: :mod:`.ac` (gain, GBW and phase margin),
:mod:`.power`, :mod:`.slew`, :mod:`.swing` and :mod:`.rejection` (CMRR and
PSRR).  The AC bench detects the input polarity — which of (in1, in2) is the
non-inverting input — via a DC-settle check, and reports it so the slew,
swing, CMRR and PSRR benches reuse it instead of re-detecting.  The rig every
bench wraps the DUT in, and the feedback networks they share, are in
:mod:`~circuitgenome.sizer.opamp.verify.rig`.
"""
