"""Load a charge pump spec from a YAML file."""
from __future__ import annotations
from pathlib import Path

import yaml

from ..models import read_spec_numbers
from .models import ChargePumpSpec


def load_charge_pump_spec(path: Path | str) -> ChargePumpSpec:
    """Load a :class:`~.models.ChargePumpSpec` from a YAML file.

    :param path: the YAML file; its keys are :class:`~.models.ChargePumpSpec`
        fields.
    :returns: the spec.
    :raises ValueError: when a key is not a :class:`~.models.ChargePumpSpec`
        field (an op-amp spec given to a charge pump, say), a value is not a
        number, or the spec's output range is empty
        (:class:`~.models.ChargePumpSpec`).
    """
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    unknown = sorted(set(data) - set(ChargePumpSpec.__dataclass_fields__))
    if unknown:
        raise ValueError(f"Not charge pump spec fields: {', '.join(unknown)}")
    return ChargePumpSpec(**read_spec_numbers(data, ChargePumpSpec))
