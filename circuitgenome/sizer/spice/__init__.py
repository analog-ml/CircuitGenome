"""SPICE text and the simulator, for any circuit type.

:mod:`.netlist` writes a sized design as SPICE: the technology's model block,
the device-under-test ``.subckt`` with the sizes written in, and the
PDK-native export.  :mod:`.rig` writes the supply and bias sources every
testbench starts from.  :mod:`.ngspice` runs one deck under a CPU limit,
:mod:`.waveform` writes time-domain stimuli and reads the waveforms back,
:mod:`.noise` adds device noise to a transient, and :mod:`.temperature` runs
a deck at one temperature or sweeps it.  The
testbenches that wrap a sized op-amp are in
:mod:`circuitgenome.sizer.opamp.verify`.
"""
