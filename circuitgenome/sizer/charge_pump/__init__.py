"""The charge pump sizer: a current source from each rail, each with a
switch.

:func:`~.sizer.size_charge_pump` sizes a charge pump circuit to a
:class:`~.models.ChargePumpSpec` and predicts the direct-current part of its
:data:`~.models.CHARGE_PUMP_METRICS`.  The current sources come from the
gm/Id table and the switches from the I–V table
(:mod:`~circuitgenome.sizer.charge_pump.sizer`); the currents are read from
the whole sized circuit with its switches held
(:mod:`~circuitgenome.sizer.charge_pump.held_pump`).
:func:`~.verify.simulate_charge_pump` measures a sized pump in ngspice,
including the two pulse-charge metrics the sizer does not predict.
"""
from .loader import load_charge_pump_spec
from .models import CHARGE_PUMP_BEST_CRITERIA, CHARGE_PUMP_METRICS, ChargePumpSpec
from .sizer import size_charge_pump
from .verify import simulate_charge_pump

__all__ = ["CHARGE_PUMP_BEST_CRITERIA", "CHARGE_PUMP_METRICS", "ChargePumpSpec",
           "load_charge_pump_spec", "simulate_charge_pump", "size_charge_pump"]
