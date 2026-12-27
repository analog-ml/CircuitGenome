"""Load a filter spec from a YAML file."""
from __future__ import annotations
from pathlib import Path

import yaml

from ..models import read_spec_numbers
from .models import FilterSpec


def load_filter_spec(path: Path | str) -> FilterSpec:
    """Load a :class:`~.models.FilterSpec` from a YAML file.

    :param path: the YAML file; its keys are :class:`~.models.FilterSpec`
        fields.
    :returns: the spec.
    :raises ValueError: when a key is not a :class:`~.models.FilterSpec`
        field (an op-amp spec given to a filter, say), a numeric field's
        value is not a number, or the spec asks for no filter
        (:class:`~.models.FilterSpec`).
    """
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    unknown = sorted(set(data) - set(FilterSpec.__dataclass_fields__))
    if unknown:
        raise ValueError(f"Not filter spec fields: {', '.join(unknown)}")
    return FilterSpec(**read_spec_numbers(data, FilterSpec))
