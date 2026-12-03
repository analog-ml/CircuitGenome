Contributing
============

CircuitGenome is an open, evolving project, and contributions of every kind are
welcome — from a one-line typo fix to a new circuit class.  It is built by and
for practitioners, so **your experience using it is itself a contribution**: if a
result looks wrong, a topology does not bias the way theory says it should, or the
docs left you guessing, telling us is valuable.

Ways to contribute
------------------

- **Code.** New module variants, topology templates, sizer improvements, bug
  fixes, tests.  Many extensions need *no* Python at all — module variants and
  templates are plain YAML; see :doc:`extending`.
- **Documentation.** Fixes, clarifications, worked examples, or new theory pages.
  Docs are as important as code here — this project aims to be well-documented for
  practitioners, and that only holds if readers help keep it honest.
- **Ideas and insights.** Design-space suggestions, references, methodology
  feedback, or proposals for new circuit types on the :ref:`roadmap <roadmap>`.
- **"This is electrically wrong" reports.** The most valuable feedback of all.
  If a sized design does not physically work — a stage that cannot bias, an
  optimistic gain the silicon would never deliver, a compensation scheme that is
  unstable in practice, a metric that disagrees with SPICE or with your bench —
  please report it.  Analog correctness is hard, and these reports are how the
  models get better.  Include the topology, spec, technology, and what you
  observed versus what CircuitGenome reported.

How to contribute
-----------------

CircuitGenome is developed on GitHub:
`analog-ml/CircuitGenome <https://github.com/analog-ml/CircuitGenome>`_.

- **Report a bug or request a feature** — open an
  `issue <https://github.com/analog-ml/CircuitGenome/issues>`_.  For a bug,
  include a minimal reproduction (topology, spec YAML, tech, and the command or
  code you ran) and what you expected versus what happened.  For an
  electrical-correctness report, follow the guidance above.
- **Submit a change** — fork the repository, create a branch, and open a
  `pull request <https://github.com/analog-ml/CircuitGenome/pulls>`_.  Set up a
  development install and run the test suite (see :doc:`installation`) before
  opening the PR.  Small, focused PRs are easiest to review.

Not sure where something fits, or want to discuss a larger change before building
it?  Open an issue first — early discussion saves rework.

Releasing a version
-------------------

Maintainers publish a release by pushing a version tag; the CI workflow
(``.github/workflows/ci.yml``) does the rest.

1. Set the new version in ``pyproject.toml`` and run ``uv lock``: the lock file
   records the project's own version, and CI installs with ``--locked``.  Move
   the ``[Unreleased]`` entries of ``CHANGELOG.md`` under the new version.
2. Merge that to ``main``.
3. Tag the merge commit and push the tag:

   .. code-block:: bash

      git tag -a v0.4.0 -m "v0.4.0"
      git push origin v0.4.0

The tag runs the full test suite and the wheel check.  When both pass, the
``publish`` job uploads the sdist and the wheel to PyPI through `Trusted
Publishing <https://docs.pypi.org/trusted-publishers/>`_: PyPI hands that job a
short-lived token, and no PyPI token is stored anywhere.  The job refuses a tag
that does not match the version in ``pyproject.toml``.

This relies on a one-time setting on PyPI: the ``circuitgenome`` project lists
owner ``analog-ml``, repository ``CircuitGenome``, workflow ``ci.yml`` and
environment ``pypi`` as a trusted publisher.
