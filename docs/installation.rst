Installation
============

Requirements
------------

- Python 3.9 or later
- `PyYAML <https://pyyaml.org/>`_ ≥ 6.0 (installed automatically)

Install from PyPI
------------------

.. code-block:: bash

   pip install circuitgenome

The knob search (``design --knob-search-budget``) fits its models with
scikit-learn, and single-circuit mode (``circuitgenome optimize``) runs
pycma's CMA-ES; the ``optimize`` extra installs both:

.. code-block:: bash

   pip install 'circuitgenome[optimize]'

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

The full suite takes about three minutes.  The six tests marked ``slow`` take
over a minute of that; leave them out for a quick check (under two minutes)
while you work, and run everything before opening a PR:

.. code-block:: bash

   uv run pytest tests/ -m "not slow"      # quick check
   uv run pytest tests/ -m "not spice"     # without ngspice tests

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
