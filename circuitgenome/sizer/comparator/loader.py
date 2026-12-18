"""Load a comparator spec from a YAML file."""
from __future__ import annotations
from pathlib import Path

import yaml

from .models import ComparatorSpec


def load_comparator_spec(path: Path | str) -> ComparatorSpec:
    """Load a :class:`~.models.ComparatorSpec` from a YAML file.

    :param path: the YAML file; its keys are :class:`~.models.ComparatorSpec`
        fields.  Every value is read as a number, so ``f_clk: 1.0e8`` works
        although YAML 1.1 reads an unsigned exponent as text.
    :returns: the spec.
    :raises ValueError: when a key is not a :class:`~.models.ComparatorSpec`
        field (an op-amp spec given to a comparator, say), or the operating
        point cannot work.
    """
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    unknown = sorted(set(data) - set(ComparatorSpec.__dataclass_fields__))
    if unknown:
        raise ValueError(f"Not comparator spec fields: {', '.join(unknown)}")
    return ComparatorSpec(**{k: float(v) for k, v in data.items()})
