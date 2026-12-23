"""Load a bandgap spec from a YAML file."""
from __future__ import annotations
from pathlib import Path

import yaml

from ..models import read_spec_numbers
from .models import BandgapSpec


def load_bandgap_spec(path: Path | str) -> BandgapSpec:
    """Load a :class:`~.models.BandgapSpec` from a YAML file.

    :param path: the YAML file; its keys are :class:`~.models.BandgapSpec`
        fields.
    :returns: the spec.
    :raises ValueError: when a key is not a :class:`~.models.BandgapSpec`
        field (an op-amp spec given to a bandgap, say), a value is not a
        number, or the spec's ranges are empty (:class:`~.models.BandgapSpec`).
    """
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    unknown = sorted(set(data) - set(BandgapSpec.__dataclass_fields__))
    if unknown:
        raise ValueError(f"Not bandgap spec fields: {', '.join(unknown)}")
    return BandgapSpec(**read_spec_numbers(data, BandgapSpec))
