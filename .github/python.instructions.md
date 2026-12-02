---
description: 'Python coding conventions and guidelines'
applyTo: '**/*.py,**/*.ipynb'
---

# Copilot Instructions (Python)

## Critical: Load Ruff Configuration First

**BEFORE making any changes to Python files**, always load the ruff configuration into context:

1. Use `read_file` to load `pyproject.toml` and review the `[tool.ruff]` and `[tool.ruff.lint]` sections
2. Review the ignored rules and per-file exceptions
3. Apply these rules when writing or modifying Python code

This ensures all code changes comply with the project's linting standards from the start.

## Ruff Expectations

- Use explicit imports (avoid `from module import *`), especially in notebooks, to prevent `F403/F405`.
- Read the line-length limit from `pyproject.toml` (currently **220 characters**) rather than assuming a fixed value. Wrap long strings or calls; move assignment comments above the assignment when they would exceed the limit.
- Avoid f-strings without placeholders (e.g., `F541`).
- **Ruff gap:** `PLC0415` (`import-outside-toplevel`) only flags imports inside functions and classes. It does **not** flag imports inside module-level `if` / `else` / `try` blocks. Ruff will not catch those, so the top-of-file import rule below must be enforced manually.
- **Notebook cells follow the same rules** as `.py` files except for `F821` and `F401` (suppressed via per-file-ignores because notebook cells share kernel state). Line-length, quote style, and import placement still apply. After editing notebook cells, run `get_errors` and resolve any ruff `compileError` entries; ignore only the `"X" is not defined` cross-cell false positives.

## Goals

- Before installing or syncing Python packages, preserve the eight-day release exclusion in `pyproject.toml`, run `python setup/verify_dependency_age.py --scope python`, and normally install with `uv sync --locked`. Upgrade packages with `python setup/sync_dependencies.py --upgrade` so lock generation is isolated to canonical public PyPI before the guarded sync.
- Generate `uv.lock` only against canonical public PyPI. Never commit organization-specific mirror URLs, proxy details, credentials, or internal endpoints to the lock. Do not manually remove uv's required registry source or artifact URL fields.
- If locked artifact URLs are inaccessible, export the frozen lock to a temporary requirements file without index settings, then install through the approved mirror with `uv pip sync --no-config --require-hashes --strict`. `--no-config` is also required for the helper's canonical lock update so user mirror configuration cannot change the committed lock. Never commit the temporary export.
- Never introduce a package-manager command that bypasses the lockfile, artifact hashes, or waiting period.
- Make changes that are easy to review, test, and maintain.
- Keep scripts cross-platform (Windows, Linux, macOS).
- Prefer minimal, working implementations (MVP), then iterate.

## Project Context

- Python code lives primarily under `shared/python/`, `setup/`, `infrastructure/`, and `tests/python/`.
- The repository uses Azure CLI from Python for many operations.
- Follow `shared/python/README.md` as the authoritative architecture guide for notebook boundaries, helper placement, functions versus classes, explicit state, resource lifecycles, promotion criteria, and helper testing.

## Notebook and Helper Architecture

- Compare notebook layout with `samples/_TEMPLATE/create.ipynb` and at least one active peer before editing. Preserve the sample's intentional workflow and dependencies; do not reorder staged deployments or probes solely for visual uniformity.
- Use `## What This Sample Does` below a notebook title, then the standard `### 🛠️ Initialize Notebook Variables` heading and `**Only modify entries under _USER CONFIGURATION_.**` reminder. Functional sections use descriptive `###` headings with the established deployment, verification, reporting, or cleanup emoji, followed by their code cells.
- Leave a blank line after configuration banners and between logical code sections. Align adjacent configuration assignments consistently and expand dense API declarations or parameter dictionaries when that improves scanability.
- For layout-only changes, preserve cell IDs, executable behavior, defaults, and resource/API contracts. Match peer cell metadata conventions; keep execution counts null and outputs empty. Update visible cell-number references if cells move.
- Introduce non-obvious notebook code blocks with short purpose comments so readers can follow setup, scenario matrices, evidence checks and reporting without tracing helper internals. Explain intent and important constraints, not each assignment or Python syntax.
- Keep user configuration, scenario intent, APIM concepts, expected outcomes, and assertions in notebooks.
- Extract incidental mechanics such as parsers, retries, polling, persistence, Azure command composition, response normalization, repeated request setup, and multi-step cleanup into Python modules.
- Start one-sample behavior in a descriptive `samples/<sample>/<domain>_helpers.py` module. Promote directly to a focused `shared/python/` module only after a second active consumer establishes the same stable contract.
- Do not create a sample-local forwarding wrapper around a shared helper. Compose the narrowest owning contract directly.
- Helpers must use explicit inputs and return values or typed dataclasses. They must not read or mutate notebook globals, IPython state, or variables owned by another cell.
- Constructors capture and validate state; explicit methods perform Azure, network, file, sleep, or other observable work.
- A helper that creates an HTTP session, temporary file, or closeable resource owns deterministic cleanup on success and exceptions. Use a context manager when ownership spans multiple calls.
- Inject command runners, session factories, sleeps, clocks, or other external boundaries when this avoids live Azure access, network calls, or real waits in unit tests.
- Initialize every notebook with `from notebook_autoreload import configure_notebook_autoreload` and `configure_notebook_autoreload()` immediately after the first cell's imports, before other executable statements. Use module-qualified sample-local helper calls. Do not use broad autoreload or unconditional `importlib.reload()`.
- Model-deploying samples must pass explicit `model_preflight.ModelDeployment` requirements to `NotebookHelper.deploy_sample(model_deployments = ...)` before infrastructure or sample mutations. Match actual model/version, account kind, template regions, SKU, and capacity; keep configuration cells local-only. Skip creation checks for mock-only paths and existing-resource references. Follow the policy and limitations in `shared/python/README.md`; never substitute a model/SKU automatically or treat a failed lookup as success.
- Every runtime module under `shared/python/`, sample folders, or infrastructure folders must declare `Autoreload: reload_safe`, `Autoreload: reload_conditional`, or `Autoreload: reload_unsafe` in its opening docstring, followed by the reason or limitation. Follow `shared/python/README.md` for classification and restart rules; preserve enum identity, synchronization locks, and process-wide logging state.
- Line count alone does not justify extraction. Extract when responsibility, lifecycle, repetition, or testability belongs outside the educational workflow.

### Experiment Reporting Visuals

Use the [Azure OpenAI v1 Routing reporting charts](../samples/aoai-v1-routing/routing_helpers.py) as the standard visual format when adding or revising sample experiment reports. Do not retrofit other samples unless requested.

- Render one self-contained figure per experiment with a clear scenario title, aligned measurement and behavior panels, a shared observation axis, and labeled phase boundaries. For routing/capacity experiments, show response time above account routing, with warm-up, pressure and recovery phases. Lightly shade warm-up in both panels, label the first and last load-test requests, and measure elapsed time from the first recorded load-test response rather than warm-up.
- Put a short experiment description at the bottom of every figure: identify the operation, model and pool family (when applicable), explain what traffic or conditions were applied, and state the intended demonstration. Separate this intent from the observed results.
- Put request counts and timing before observed outcomes in a compact evidence summary. Explain relevant limitations and any displayed stop conditions in plain language. Say `not demonstrated` for unobserved transitions; never invent timing, account attribution or causal ordering from concurrent responses.
- Plot time-based cooldown windows only with recorded observation timestamps and explicit durations. An equally spaced observation axis must say it is not a linear time scale; label actual elapsed window-expiry times, and mark and quantify any compressed recovery gap. Label reported retry windows separately from confirmed breaker state, use hatching/text as well as color, and omit intervals when older evidence lacks timestamps rather than deriving elapsed time from concurrent response latencies.
- Color-code role labels consistently: preferred green (`#107c10`), fallback amber (`#9a4a00`), standard-family headings blue (`#005a9e`), and priority-family headings purple (`#6b3f8d`). Keep the role/family words visible and distinguish response statuses with labeled markers or hatches, not color alone.
- Require WCAG 2.0 AA contrast, readable captions, and sufficient footer space to prevent clipping or overlap. Render from retained, sanitized evidence without sending new requests; keep rendering mechanics in the owning helper and scenario intent/assertions in the notebook.

## Style and Conventions

- Prefer Python 3.12+ features unless otherwise required.
- Keep **all** imports at the top of the file. Do not place `import` statements inside `if` / `else` / `try` blocks or inside functions. Hoist them even when only one branch uses the module. Ruff `PLC0415` will catch function-scope imports but will **not** catch imports inside module-level conditional blocks, so apply this rule manually.
- Use type hints and concise docstrings (PEP 257).
- Use 4-space indentation and PEP 8 conventions.
- Surround every equal sign with a space on each side. This deliberately extends beyond PEP 8 to keyword arguments and default parameter values (`API(name, policyXml = policy, tags = tags)`, `def run(self, retries: int = 2)`), not only assignment statements. Ruff `E251` is not enabled in this repository, so apply this rule manually.
- Use only straight quotes (U+0027 and U+0022), not typographic quotes.
- Use whitespace to separate logical sections and add a blank line before `return` statements.
- Use f-strings unless there is no interpolation.

## Import Style Guidelines

- Imports from this repo should be grouped, be imported last, and have a group header called `# APIM Samples imports`
- Only use multi-line imports when a single-line is too long
- Avoid mixing patterns: Don't use both `import module` and `from module import ...` for the same module
- Parentheses in imports: Only use parentheses for multi-line imports, not for single-line imports.
   - Good: `from console import print_error, print_val`
   - Bad: `from console import (print_error, print_val)`

Good multi-line example:

```python
from console import (
    print_error,
    print_info,
    print_ok,
)
```

- Order within APIM Samples imports section:
   1. Module imports with aliases (e.g., `import azure_resources as az`)
   1. Specific type/constant imports (e.g., `from apimtypes import INFRASTRUCTURE`)
   1. Specific function imports (e.g., `from console import print_error`)

## Code Quality Checklist

Before completing any Python code changes, verify:

- All ruff warnings and errors are resolved (`ruff check <file>`)
   - Follow `pyproject.toml` and pay particular attention to these common occurrences:
      - No trailing whitespace
      - No assertion of empty strings in tests (use `assert not`)
- Code follows PEP 8 and the style guidelines in this file
- Import statements for modules within this repo are placed last in the imports and are grouped with the `# APIM Samples imports` header
- Type hints are present where appropriate
- No unnecessary comments; docstrings are present for functions and classes
- Edge cases and error handling are implemented
- Prefer fixing root causes (e.g., import structure, error handling) over suppressions.

## Testing

- Aim for 95+% code coverage for each file.
- Slow tests (> 0.1s runtime) should be identified and fixed, if possible.
- Add or update pytest unit tests when changing behavior.
- Prefer focused tests for the code being changed.
- When testing cleanup after an exception, place `pytest.raises(...)` in an outer `with` block and the resource-owning context manager in a nested inner block. Do not combine them in one comma-separated `with` statement because static analysis may report the cleanup assertions as unreachable.
- If static analysis still treats assertions after `pytest.raises(...)` as unreachable because the test body contains a literal `raise`, trigger the expected exception through the exercised method or a mock `side_effect` instead. Keep the exception and post-block cleanup assertions unchanged.
- Avoid tests that require live Azure access; mock Azure CLI interactions and `azure_resources` helpers.
- Every extracted helper requires focused tests for its public success and failure contracts. Include malformed inputs and resource cleanup where applicable.
- Place sample-local helper tests in `tests/python/test_<sample>_helpers.py` and target at least 95% meaningful statement and branch coverage for changed helper modules.
- Abstract and consolidate common test overhead into the `test_helpers.py` file.

## Azure Helper Imports

- Prefer calling Azure resource helper functions via `import azure_resources as az`.
- Avoid calling Azure-resource helpers through `utils` re-exports in new code.
- When patching in tests, patch the symbol actually used by the module under test (e.g., `module.az.does_resource_group_exist`).
