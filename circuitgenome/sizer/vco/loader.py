"""Load a VCO spec from a YAML file."""
from __future__ import annotations
from pathlib import Path

import yaml

from .models import VcoSpec


def load_vco_spec(path: Path | str) -> VcoSpec:
    """Load a :class:`~.models.VcoSpec` from a YAML file.

    :param path: the YAML file; its keys are :class:`~.models.VcoSpec`
        fields.  Every value is read as a number, so ``f_high_min_hz: 3.0e8``
        works although YAML 1.1 reads an unsigned exponent as text.
    :returns: the spec.
    :raises ValueError: when a key is not a :class:`~.models.VcoSpec` field,
        or the operating point cannot work.
    """
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    unknown = sorted(set(data) - set(VcoSpec.__dataclass_fields__))
    if unknown:
        raise ValueError(f"Not VCO spec fields: {', '.join(unknown)}")
    return VcoSpec(**{k: float(v) for k, v in data.items()})
