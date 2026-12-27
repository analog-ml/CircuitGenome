"""Load the op-amp's performance spec from a YAML file.

A technology is loaded by :func:`~circuitgenome.sizer.loader.load_tech`.
"""
from __future__ import annotations
from pathlib import Path

import yaml

from ..models import read_spec_numbers
from .models import SizingSpec


def load_spec(path: Path | str) -> SizingSpec:
    """Load a :class:`~.models.SizingSpec` from a YAML file.

    Keys that are not ``SizingSpec`` fields are ignored, so a spec file may
    carry extra annotations (comments, provenance) without breaking loading.

    :param path: the YAML file.
    :returns: the spec.
    :raises ValueError: when a field's value is not a number.
    """
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    fields = {k: v for k, v in data.items() if k in SizingSpec.__dataclass_fields__}
    return SizingSpec(**read_spec_numbers(fields, SizingSpec))
