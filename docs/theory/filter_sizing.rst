Sizing an active filter
=======================

*How does the sizer turn a filter spec into an op-amp, resistors and
capacitors, and how does it predict the response without a simulator?*

This page explains :mod:`circuitgenome.sizer.filter`, planned in issue #492.
Its entry point, :func:`~circuitgenome.sizer.filter.sizer.size_filter`, sizes
a filter that ``synthesize(circuit_type="filter")`` built
(:ref:`synthesizer-filter`) to a
:class:`~circuitgenome.sizer.filter.models.FilterSpec`.

----

What the filter does
--------------------

A **low-pass filter** lets slow signals through and holds fast ones back.
Below its **cutoff frequency** the output follows the input; above it the
output shrinks, and for the second-order filters built here it shrinks a
hundredfold (40 dB) for every tenfold rise in frequency.

In plumbing terms: a tank fed through a narrow pipe.  A slow change of the
inlet pressure has time to fill or drain the tank, so the tank's level
follows it.  A fast ripple is over before the tank has moved.  The pipe is a
resistor, the tank a capacitor, and a second-order filter is two such tanks
in a row.

Two numbers fix such a filter:

- the **natural frequency** ``f0``, the spec's ``f_cutoff_hz``;
- the **quality factor** ``q``, the shape of the corner.  At ``1/√2``, the
  **Butterworth** shape and the default, the response is flat up to the
  corner and 3 dB down exactly at ``f0``.  A higher ``q`` makes a bump before
  the fall; a lower one starts falling early.

With a perfect op-amp the gain at frequency ``f`` is the passband gain times
``1 / (1 − (f/f0)² + j·(f/f0)/q)``.  Everything the metrics compare against
is read off that formula (:func:`~circuitgenome.sizer.filter.network.ideal_cutoff_hz`,
:func:`~circuitgenome.sizer.filter.network.ideal_peaking_db`,
:func:`~circuitgenome.sizer.filter.network.ideal_attenuation_db`).

A **high-pass filter** does the opposite: it holds slow signals back and
lets fast ones through.  It is the same network with every resistor and
capacitor swapped, and the same formula with ``f/f0`` turned over into
``f0/f``: what the low-pass does a decade above ``f0``, the high-pass does a
decade below it.  The spec's ``response`` says which one is wanted, and a
template is one or the other (:ref:`filter-sizing-highpass`).

----

The network's values
--------------------

The op-amp isolates the network from whatever the filter drives; the
network's resistors and capacitors set ``f0`` and ``q``.  The formulas fix
products and ratios only, so one free number remains: the resistance ``R``.
Ten times the resistance with a tenth of the capacitance is the same ideal
filter.

.. literalinclude:: ../../circuitgenome/sizer/filter/network.py
   :pyobject: network_values

For a 100 kHz Butterworth filter at ``R`` = 178 kΩ, a Sallen-Key network has
capacitors of 12.7 pF and 6.3 pF.  A multiple-feedback network of gain 1 at
316 kΩ has resistors of 316 kΩ, 316 kΩ and 158 kΩ and capacitors of 14.2 pF
and 3.6 pF.

----

Why the op-amp matters
----------------------

A real op-amp moves the response away from the ideal one in three ways.

**It is only so fast.**  An op-amp's gain falls with frequency.  One that is
not much faster than the cutoff has little gain left there, which shifts the
cutoff and changes the corner.

**Its output is not stiff.**  A one-stage op-amp (an OTA) has a high output
resistance.  In a Sallen-Key filter the capacitor ``c1`` runs from the
network to the op-amp's output; above the cutoff the signal leaks through it
and past an output that cannot hold it down, so the attenuation stops
improving.  In a multiple-feedback filter the resistor ``r2`` hangs on the
output and takes part of the op-amp's gain.

**Its inputs have capacitance.**  The input pair's gates sit on a network
node and add to the capacitor there.

All three ease as the network's resistance rises (a gentler load, a smaller
share for the leak), and the first two also ease as the op-amp's bias
current rises: in the op-amp sizer both the speed and the output
conductance follow the bias current almost in proportion.

The table shows it for a Sallen-Key filter around a one-stage, mirror-loaded
op-amp, asked for 100 kHz.  At 20 µA the op-amp's gain reaches unity at
1.9 MHz, only 19 times the cutoff.  The margin is the worst normalised
margin against a spec of 5 % cutoff error and 35 dB of stopband attenuation
a decade above the cutoff:

.. list-table::
   :header-rows: 1
   :widths: 16 14 22 22 14

   * - Bias current
     - ``R``
     - Cutoff error
     - Stopband attenuation
     - Meets the spec
   * - 20 µA
     - 178 kΩ
     - 15.8 %
     - 24.2 dB
     - no
   * - 20 µA
     - 562 kΩ
     - 6.9 %
     - 35.9 dB
     - no
   * - 20 µA
     - 1 MΩ
     - 4.7 %
     - 44.7 dB
     - yes
   * - 30 µA
     - 562 kΩ
     - 5.0 %
     - 41.0 dB
     - no, by 0.3 % of the bound
   * - 30 µA
     - 1 MΩ
     - 3.5 %
     - 55.3 dB
     - yes

The same network around the two-stage form of that op-amp, whose output is
stiff and whose gain is 83 dB, is within 0.2 % of the cutoff and within
0.4 dB of the ideal 40 dB at every resistance.

----

How the sizer chooses
---------------------

:func:`~circuitgenome.sizer.filter.sizer.size_filter` has one lever for each
of the op-amp's effects.

1. **The gain** is asked of the op-amp sizer.  In feedback an op-amp of gain
   ``A`` leaves a gain error of about ``n/A``, with ``n`` = 1 for a follower
   and ``1 + gain`` for a multiple-feedback filter.  A gain-error bound of
   0.5 dB is 5.9 %, so a follower's op-amp must reach 24.5 dB;
   :func:`~circuitgenome.sizer.filter.sizer.opamp_spec` asks for 6 dB more.
   The op-amp is then sized by the op-amp sizer as the op-amp it is
   (:mod:`~circuitgenome.sizer.opamp.embedded`), with its inputs and output
   resting at the spec's ``vcm``.

2. **The resistance** is searched.  The sizer tries a fixed set of
   resistances, keeps those whose capacitors a chip can hold, and takes the
   smallest whose predicted response meets the spec.  The smallest, because
   small resistors keep the capacitors large beside the transistors' own
   capacitance.  If none meets it, the one that comes closest is kept.

   .. literalinclude:: ../../circuitgenome/sizer/filter/sizer.py
      :start-at: #: The resistances tried
      :end-before: #: The bias current is multiplied

   At 100 kHz a Sallen-Key's larger capacitor passes GF180's 20 pF below
   113 kΩ and its smaller one falls under the floor above 2.25 MΩ, which
   leaves five resistances, 178 kΩ to 1.78 MΩ.

3. **The bias current** is raised when no resistance meets the spec.  The
   sizer starts at the spec's ``ibias``, multiplies it at each round, sizes
   the op-amp again and searches the resistance again.  It stops as soon as
   the spec is met, when a raise brings the response no closer, or when a
   raise would take the predicted power past its bound.  That last raise is
   not kept: the result is the highest current tried that stays inside the
   bound, even where the response still misses.  Only the spec's own
   ``ibias`` is kept whatever it draws, since there is nothing below it to
   fall back on.  The current that was kept is the result's ``ibias_a``.

   .. literalinclude:: ../../circuitgenome/sizer/filter/sizer.py
      :start-at: #: The bias current is multiplied
      :end-before: #: What the op-amp is asked for

Where the spec leaves a response metric unbounded the sizer steers by an aim
of its own, so a spec without bounds still gets a sensible network
(:func:`~circuitgenome.sizer.filter.sizer.response_aims`):

.. literalinclude:: ../../circuitgenome/sizer/filter/sizer.py
   :start-at: #: What the sizer aims at
   :end-before: #: The metrics read off the response

A Sallen-Key filter here is a follower, so its gain is 1 whatever the spec
asks; a spec for another gain shows as a gain error on those circuits.

----

The predicted response
----------------------

Every choice above is judged on a prediction, so the search runs without a
simulator.  :func:`~circuitgenome.sizer.filter.response.predicted_response`
writes the whole sized circuit as node equations
(:mod:`~circuitgenome.sizer.network.small_signal`, the model the LDO's loop
uses): each transistor of the op-amp and its bias generator at its own bias
point, with its capacitances, and each resistor and capacitor at its value.
The input is driven and the output solved at each frequency of the sweep.
Nothing about the op-amp is summarised first: its finite gain and speed, its
output resistance and its input capacitance are all in the equations.

:func:`~circuitgenome.sizer.filter.response.read_response` reads the metrics
off the gain over frequency.  The bench reads its ngspice sweep with the
same function on the same frequencies, so a prediction and its measurement
differ only in how the gain was obtained.

.. list-table::
   :header-rows: 1
   :widths: 26 74

   * - Metric
     - How it is read
   * - Passband gain error
     - The gain at the lowest frequency of the sweep, two decades below the
       cutoff, against the spec's ``gain``.  For a high-pass, the gain at
       the passband frequency.
   * - Cutoff error
     - The first frequency where the gain is 3 dB below the passband (going
       up for a low-pass, going down from the passband frequency for a
       high-pass), against the ideal response's, as a fraction of it.
       Missing when the gain never falls that far.
   * - Peaking
     - The highest gain above the passband, beyond the bump the ideal
       response has for the spec's ``q``.  The sweep runs four decades above
       the cutoff, so an op-amp close to ringing in feedback shows here too.
   * - Stopband attenuation
     - How far below the passband the gain is at the spec's stopband
       frequency: a decade from the cutoff, above it for a low-pass and
       below it for a high-pass, unless the spec names another.
   * - Power
     - The op-amp sizer's predicted power at the bias current kept.

----

.. _filter-sizing-highpass:

High-pass filters
-----------------

A high-pass template (issue #546) is sized by the same steps, to a spec
whose ``response`` is ``highpass``.  Three things differ.

**The network.**  ``R`` is now the resistance every capacitor is sized
against, ``C = 1/(2π·f0·R)``: all the capacitors are equal (a
multiple-feedback filter's input capacitor is ``gain`` times that), and the
two resistors are spread about ``R``.  For a 100 kHz Butterworth high-pass
at ``R`` = 100 kΩ every capacitor is 15.9 pF; a Sallen-Key network's
resistors are 71 kΩ and 141 kΩ, and a multiple-feedback network's of gain 1
are 47 kΩ and 212 kΩ.

**Where the op-amp's input rests.**  A capacitor is the only thing on the
input, and it blocks DC.  The network sets the level of the op-amp's input
itself: a Sallen-Key's ``r2`` ties it to the ``vcm`` port, and a
multiple-feedback's ``r2`` ties it to the output, which the feedback holds at
``vcm``.

**How the response is read.**  A low-pass filter's passband starts at DC, so
its level is the gain at the bottom of the sweep.  A high-pass filter's
passband has an upper end: above the cutoff it passes everything, until its
op-amp stops amplifying.  Its level is therefore read at one frequency, the
spec's ``passband_freq_hz``, a decade above the cutoff by default, and the
cutoff is looked for below that frequency.  The stopband attenuation is read
a decade below the cutoff.

So the op-amp of a high-pass filter must be fast beside the *passband*
frequency, ten times the cutoff, not only beside the cutoff.  Its own
behaviour near its bandwidth is also in plain view: the bump an op-amp makes
in feedback when its phase margin is short counts as the filter's peaking.
The buffered two-stage op-amp that gives a low-pass Sallen-Key filter under
0.1 dB of peaking at 100 kHz gives the high-pass one 1.1 dB.

The prediction drives the network through that input capacitor.  A
capacitor from a driven net pushes a current that grows with frequency, a
term the node equations keep apart from the DC stimulus
(:meth:`~circuitgenome.sizer.network.nodal.Network.capacitive_stimulus`).

----

The bench
---------

:func:`~circuitgenome.sizer.filter.verify.simulate_filter` measures a sized
filter in ngspice with two runs.  One AC sweep, with the input resting at the
spec's ``vcm`` and the load capacitor on the output, gives the four response
metrics through the reader above.  One operating point gives the supply
current, and with it the power.  The bench supplies the bias current the
sizer kept (``ibias_a``), not the spec's.

A network around an ideal amplifier measures as the filter it was computed
for, which is the bench's own check.  On six mirror-loaded circuits sized
for 100 kHz, the prediction and the bench agree to within half a point of
cutoff error, 1.5 dB of stopband attenuation and 5 % of power
(``tests/test_filter_verify.py``).

----

The benchmark
-------------

``examples/filter_specs/spec_gf180.yaml`` asks for a 1 MHz Butterworth
low-pass on GF180MCU within 2 mW.  The cutoff is high on purpose: the op-amp
has to be fast beside it, which costs bias current, so the op-amp and the
filter's shape decide which circuits pass.  A design run accepts 1,103 of
the 2,052 low-pass filters; :doc:`../prediction_error` says which, and how
far each prediction lands from its measurement.

``examples/filter_specs/spec_gf180_highpass.yaml`` is the high-pass
benchmark: a 300 kHz Butterworth high-pass within 2 mW, its passband gain
read at 3 MHz.  A design run accepts 1,002 of the 2,052 high-pass filters.
At 100 kHz about four in five would pass; 300 kHz is where the op-amp and
the shape decide.

----

What it does not model yet
--------------------------

- **Ideal resistors and capacitors.**  Their values do not drift or spread,
  and a capacitor is not snapped to the technology's capacitor grid.
- **Small signals only.**  A Sallen-Key's op-amp input moves with the signal,
  so the op-amp's input range bounds the largest signal the filter takes;
  nothing here checks it.
- **No noise and no distortion.**
- **No correction from a measurement.**  The retarget loop and the knob
  search, which re-size a circuit whose ngspice measurement missed the spec,
  are not run on filters.
