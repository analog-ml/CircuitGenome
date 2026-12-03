"""From the small-signal model to numbers: predicted metrics and spec margins.

:mod:`.metrics` turns a :class:`~.stage_chain.StageChain` and three readings
of the sized circuit into the metrics a sizing reports and the margin each
leaves against its spec.
:mod:`.closed_forms` holds the textbook formulas it uses where the numerical
open-loop model is not needed.
"""
