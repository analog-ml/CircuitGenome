"""Load an LDO spec from a YAML file."""
from __future__ import annotations
from pathlib import Path

import yaml

from ..models import read_spec_numbers
from .models import LdoSpec


def load_ldo_spec(path: Path | str) -> LdoSpec:
    """Load an :class:`~.models.LdoSpec` from a YAML file.

    :param path: the YAML file; its keys are :class:`~.models.LdoSpec` fields.
    :returns: the spec.
    :raises ValueError: when a key is not an :class:`~.models.LdoSpec` field
        (an op-amp spec given to an LDO, say), a value is not a number, or
        the operating point cannot be regulated.
    """
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    unknown = sorted(set(data) - set(LdoSpec.__dataclass_fields__))
    if unknown:
        raise ValueError(f"Not LDO spec fields: {', '.join(unknown)}")
    return LdoSpec(**read_spec_numbers(data, LdoSpec))
