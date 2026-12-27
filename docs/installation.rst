Installation
============

Requirements
------------

- Python 3.9 or later
- `PyYAML <https://pyyaml.org/>`_ ≥ 6.0, `NumPy <https://numpy.org/>`_ ≥ 1.21
  and `OR-Tools <https://developers.google.com/optimization>`_ ≥ 9.8
  (installed automatically)
- `ngspice <https://ngspice.sourceforge.io/>`_ on your ``PATH``, for every
  command that simulates (see `ngspice`_ below).  It is not a Python package,
  so ``pip`` does not install it.

Install from PyPI
------------------

.. code-block:: bash

   pip install circuitgenome

If the ``circuitgenome`` command is not found afterwards, ``pip`` put it in a
scripts folder that is not on your ``PATH`` (it prints a warning that names the
folder).  Add that folder to ``PATH``, or run the command as
``python -m circuitgenome.cli``.

The knob search (``design --knob-search-budget``) fits its models with
scikit-learn, and single-circuit mode (``circuitgenome optimize``) runs
pycma's CMA-ES; the ``optimize`` extra installs both:

.. code-block:: bash

   pip install 'circuitgenome[optimize]'

The visualizer (``circuitgenome visualize``) needs the ``viz`` extra, which
installs Streamlit and pyvis:

.. code-block:: bash

   pip install 'circuitgenome[viz]'

The example specs these pages use (``examples/...``) are in the
`repository <https://github.com/analog-ml/CircuitGenome/tree/main/examples>`_,
not in the PyPI package.  Clone the repository, or copy the files you need,
before running a command that names one.

ngspice
-------

``circuitgenome design`` and ``circuitgenome optimize`` measure every circuit
in ngspice, and so does ``circuitgenome size`` on a PTM node or a foundry PDK.
These commands stop with an error when ``ngspice`` is not on your ``PATH``.
``size --simulate`` on the ``generic`` technology uses it too, and only prints
a note when it is missing.  ``synthesize``, ``recognize``, ``visualize`` and
``size`` on the ``generic`` technology do not need it.

.. code-block:: bash

   sudo apt-get install ngspice     # Debian / Ubuntu
   brew install ngspice             # macOS, with Homebrew
   ngspice --version                # check that it is found

On Windows, install ngspice from its
`download page <https://ngspice.sourceforge.io/download.html>`_ and add its
``bin`` folder to ``PATH``, or run CircuitGenome in WSL.

Install from source
-------------------

.. code-block:: bash

   git clone https://github.com/analog-ml/CircuitGenome.git
   cd CircuitGenome
   pip install -e .

Running the tests
-----------------

The test runner, pytest, is declared in the ``dev`` dependency group.  With
`uv <https://docs.astral.sh/uv/>`_, which installs that group by default:

.. code-block:: bash

   uv run pytest tests/

With pip 25.1 or later:

.. code-block:: bash

   pip install -e . --group dev
   pytest tests/

Tests that simulate with ngspice are marked ``spice`` and are skipped when
``ngspice`` is not on your ``PATH``.

The full suite takes 35 to 50 minutes on GitHub's runners, with ngspice
installed.  While you work, run the test files for the code you changed, and
leave the full run to the pull request:

.. code-block:: bash

   uv run pytest tests/test_synthesizer.py   # one module's tests
   uv run pytest tests/ -m "not slow"        # leave out the longest tests
   uv run pytest tests/ -m "not spice"       # leave out the ngspice tests

Every pull request and every push to ``main`` runs the full suite on GitHub
Actions with ngspice and every dependency group installed
(``.github/workflows/ci.yml``); ``uv run --all-groups pytest tests/`` runs the
same set locally.  The workflow also builds the wheel, installs it into a
clean environment, and runs ``scripts/check_installed_tech_files.py``.  That check fails when the wheel
leaves out a file a built-in technology needs: its gm/Id table, its SPICE
models, or a file those models include.  The test suite cannot catch this,
because it imports the source tree, where every file is present.

Building the documentation
--------------------------

Install the documentation dependencies (Sphinx and the Furo theme), then
build:

.. code-block:: bash

   pip install -r docs/requirements.txt
   cd docs
   make html

The generated site appears in ``docs/_build/html/``.
