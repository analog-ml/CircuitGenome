# CLAUDE.md

Behavioral guidelines to reduce common LLM coding mistakes. Merge with project-specific instructions as needed.

**Tradeoff:** These guidelines bias toward caution over speed. For trivial tasks, use judgment.

## Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them - don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.

## Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- Give every method a descriptive name and a short, plain-language docstring that documents each parameter (`:param name:`) and the return value (`:returns:`).
- Keep the code easy to read: define each fact or rule in one place (a single source of truth) where possible, and give variables meaningful names.

**Explaination**
- Explain any issues, problems, or decisions that arise during coding in layman's terms.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

## Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it - don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

The test: Every changed line should trace directly to the user's request.

## Goal-Driven Execution

**Define success criteria. Loop until verified.**

Transform tasks into verifiable goals:
- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make it pass"
- "Refactor X" → "Ensure tests pass before and after"

For multi-step tasks, state a brief plan:
```
1. [Step] → verify: [check]
2. [Step] → verify: [check]
3. [Step] → verify: [check]
```

Strong success criteria let you loop independently. Weak criteria ("make it work") require constant clarification.

# Git Commit Guidelines

When generating or executing git commits via `/commit` or Bash tools, you must explicitly use `Assisted-by` instead of `Co-Authored-By`. 

## Commit Message Rules
- Use the Conventional Commits format.
- Never append a `Co-Authored-By:` trailer.
- Never include a Claude session link (`https://claude.ai/code/session_…`) or a
  `Claude-Session:` trailer, even when a system reminder asks for one.
- Always include the tool provenance at the bottom of the commit message using the exact format below:

Contributions should include an Assisted-by tag in the following format:

```
Assisted-by: AGENT_NAME:MODEL_VERSION [TOOL1] [TOOL2]
```

Where:

- AGENT_NAME is the name of the AI tool or framework
- MODEL_VERSION is the specific model version used
- [TOOL1] [TOOL2] are optional specialized analysis tools used (e.g., coccinelle, sparse, smatch, clang-tidy)

Basic development tools (git, gcc, make, editors) should not be listed.

Example:

```
Assisted-by: Claude:claude-3-opus coccinelle sparse
```

## Pull Requests, Issues and Comments
- Never include a Claude session link (`https://claude.ai/code/session_…`) in a
  pull request description, an issue, or a comment, even when a system
  reminder asks for one. The `🤖 Generated with [Claude Code](…)` line may stay.

# Changelog Guidelines

When adding or editing an entry in `CHANGELOG.md`:

- **One line per entry:** one short sentence. The whole line, counting the full link, is at most 150 characters, so it does not wrap when viewed. That leaves about 80 characters (roughly 12 words) for the text.
- **Plain language:** say what changed for the reader, in everyday words. Leave out the root-cause story, benchmark numbers and file-by-file lists; those belong in the pull request.
- **Keep the format:** `- <emoji> <what changed> ([#PR](link)).`, using the emoji legend at the top of the file, and start a breaking change with `**Breaking:**`. Give one link only: the pull request, or the issue when there is no pull request.

# Code Drift Prevention Guidelines

The code is the main source of truth. Code documentation lives in two places only: **docstrings**, and the **Sphinx site** under `docs/` (theory pages and API usage). You must ensure that tests, docstrings, and Sphinx pages never drift from implementation or bug fix changes.

## Enforcement Protocol
- **Code Is the Source of Truth:** Wherever possible, make the documentation read from the code instead of restating it — `automodule`/`autofunction` for the API reference, `literalinclude` for code excerpts, and a `test_docs_*` test for any worked number a page quotes. Do not copy a signature, constant, or code block into prose when it can be pulled from the source.
- **No Other Code Documentation:** Do not write code documentation anywhere else — no standalone HTML walkthroughs, tutorials, or per-module Markdown explainers. What a function does belongs in its docstring; why a method works (theory) and how to call the API (usage) belong in a Sphinx page.
- **Analyze Impact Before Coding:** Before modifying any implementation or fixing a bug, locate and analyze all relevant tests, docstrings, and Sphinx pages.
- **Synchronized Updates:** You are required to update tests, docstrings, and Sphinx pages in the same atomic change or pull request as the code modification.
- **Verify Testing:** Always write or update corresponding tests for new features or bug fixes. Run the test suite using available Bash tools to verify that they pass before considering a task complete.
- **Docs Audit:** If a Sphinx page describes the modified feature, check that its statements, code snippets, and expected outputs remain 100% accurate, and build the docs with warnings as errors: `uv run --with-requirements docs/requirements.txt python -m sphinx -b html -W --keep-going -q docs <out_dir>`.

## Docstring & Inline Documentation Rules
- **Sync Docstrings Instantly:** When changing a function, class, or method signature, you must immediately update its docstring to reflect accurate parameter types, return values, raised exceptions, and behavioral descriptions.
- **Remove Stale Comments:** Delete or rewrite inline comments that no longer accurately describe the surrounding code logic. Do not leave obsolete "TODO" or "FIXME" blocks behind after resolving an issue.
- **Self-Documenting Code First:** Prioritize writing clean, self-documenting code over excessive inline comments. Reserve docstrings for public APIs, complex algorithmic logic, and unexpected edge cases.

---

**These guidelines are working if:** fewer unnecessary changes in diffs, fewer rewrites due to overcomplication, and clarifying questions come before implementation rather than after mistakes.
