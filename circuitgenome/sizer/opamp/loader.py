"""Load the op-amp's performance spec from a YAML file.

A technology is loaded by :func:`~circuitgenome.sizer.loader.load_tech`.
"""
from __future__ import annotations
from pathlib import Path

import yaml

from .models import SizingSpec


def load_spec(path: Path | str) -> SizingSpec:
    """Load a :class:`~.models.SizingSpec` from a YAML file.

    Keys that are not ``SizingSpec`` fields are ignored, so a spec file may
    carry extra annotations (comments, provenance) without breaking loading.
    """
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return SizingSpec(
        **{k: v for k, v in data.items() if k in SizingSpec.__dataclass_fields__})
