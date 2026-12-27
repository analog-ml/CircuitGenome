"""Load a sample-and-hold spec from a YAML file."""
from __future__ import annotations
from pathlib import Path

import yaml

from ..models import read_spec_numbers
from .models import SampleHoldSpec


def load_sample_hold_spec(path: Path | str) -> SampleHoldSpec:
    """Load a :class:`~.models.SampleHoldSpec` from a YAML file.

    :param path: the YAML file; its keys are :class:`~.models.SampleHoldSpec`
        fields.
    :returns: the spec.
    :raises ValueError: when a key is not a :class:`~.models.SampleHoldSpec`
        field (an op-amp spec given to a sample-and-hold, say), a value is
        not a number, or the spec's input range is empty
        (:class:`~.models.SampleHoldSpec`).
    """
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    unknown = sorted(set(data) - set(SampleHoldSpec.__dataclass_fields__))
    if unknown:
        raise ValueError(f"Not sample-and-hold spec fields: {', '.join(unknown)}")
    return SampleHoldSpec(**read_spec_numbers(data, SampleHoldSpec))
