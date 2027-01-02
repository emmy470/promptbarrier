<p align="right">
  <a href="https://github.com/emmy470/promptbarrier/blob/main/README.md">简体中文</a> |
  <a href="https://github.com/emmy470/promptbarrier/blob/main/README.en.md">English</a>
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/emmy470/promptbarrier/main/assets/logo.svg" width="112" alt="promptbarrier Logo">
</p>

# promptbarrier · Regression gates for prompts and agents

**Define regression cases for prompts and agents in YAML, then check output quality, cost, and latency in GitHub pull requests.**

In addition to the CLI and GitHub Action, native desktop applications for Windows, Linux, and macOS let you run a key-free built-in demo, validate configuration offline, create a project from one prompt file, run evaluations locally, inspect per-assertion details and baseline comparisons, and export reports.

[![CI](https://github.com/emmy470/promptbarrier/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/emmy470/promptbarrier/actions/workflows/ci.yml?query=branch%3Amain)
[![PyPI](https://img.shields.io/pypi/v/promptbarrier.svg)](https://pypi.org/project/promptbarrier/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![License MIT](https://img.shields.io/badge/License-MIT-20765C.svg)](https://github.com/emmy470/promptbarrier/blob/main/LICENSE)
[![docs](https://github.com/emmy470/promptbarrier/actions/workflows/docexec.yml/badge.svg?branch=main)](https://github.com/emmy470/promptbarrier/actions/workflows/docexec.yml?query=branch%3Amain)

[![A PR gate changes from passing to failing after the email-handling instruction in a synthetic support ticket is changed, then passes again after the instruction is restored.](https://raw.githubusercontent.com/emmy470/promptbarrier/main/assets/promptbarrier-demo.gif)](https://github.com/emmy470/promptbarrier/pull/20)

The recording shows three GitHub Actions checks from the same test PR before the project was renamed. Evaluation uses synthetic tickets and a local mock endpoint.[View the test PR](https://github.com/emmy470/promptbarrier/pull/20)

Detailed guides are currently available in Simplified Chinese.

## Installation

Install the CLI from PyPI with Python 3.11 or newer.[PyPI project](https://pypi.org/project/promptbarrier/) · [pipx installation](https://pipx.pypa.io/stable/installation/)

```shell
pipx install promptbarrier
promptbarrier --version
```

After installation, start the desktop application with:

```shell
promptbarrier gui --config gate.yaml
```

You can also install a GitHub release tag with uv.[uv installation](https://docs.astral.sh/uv/getting-started/installation/)

```shell
uv tool install --python 3.11 "git+https://github.com/emmy470/promptbarrier.git@v0.9.2"
```

GitHub Releases provide standalone CLI executables and desktop GUI packages for Windows x64, Linux x64, macOS Apple Silicon, and macOS Intel. [Download v0.9.2](https://github.com/emmy470/promptbarrier/releases/tag/v0.9.2) · [Platforms and checksums](https://github.com/emmy470/promptbarrier/blob/main/docs/binaries.md)

The `promptbarrier` command has been used since `v0.1.1`. To upgrade the Action, change `uses:` to `emmy470/promptbarrier@v0.9.2`. Existing `gate.yaml` files and v1 baselines remain compatible. [GitHub Action setup](https://github.com/emmy470/promptbarrier/blob/main/docs/github-action.md)

## Desktop GUI

Run `promptbarrier gui --config gate.yaml` in an environment with the CLI installed, or download the GUI archive for your platform from GitHub Releases. On Windows, extract the archive and double-click `promptbarrier-gui.exe`. On macOS, open `promptbarrier.app`. On Linux, run `./promptbarrier-gui`. Linux needs a system Tk with Xft/fontconfig (`python3-tk`, `libtk8.6`) and CJK fonts; the v0.9.2 Linux GUI archive bundles that runtime, and the app reports a clear error with fix instructions when Tk only exposes the core `fixed` font.

The desktop application uses a three-zone layout (title, left input/filter panel, right results, bottom status/action bar) with shared theme tokens and DPI scaling. It includes a key-free built-in demo that runs normal `4/4` → synthetic email leak `3/4` blocked (`invoice-resend` triggers `fail_on_critical_tag`) → recovered `4/4`, an offline configuration check covering YAML, assertions, source files, environment variables, and baselines, and a New Evaluation Project dialog (`Ctrl+N`) that builds and loads a v1 configuration from one `.md`, `.txt`, or `.prompt` file. You can also choose an existing configuration file, filter by endpoint and tag, and run evaluations in the background. The application shows the gate result, weighted pass rate, P95 latency, estimated cost, status distribution, case results, per-assertion details, baseline comparison, and gate diagnostics. The first launch shows a getting-started guide and empty states; diagnostics can jump to the matching case and failed assertion by double-click or Enter; long-running work shows elapsed time and can be cancelled; the interface switches between 中文 and English. Updating a baseline requires a non-empty reason and leaves the existing baseline untouched when configuration or execution errors occur. You can export the latest run as Markdown, HTML, JSON, or JUnit.

The UI and exported reports never display raw model replies. The API key check only reports whether the environment variable required by each endpoint is set and never reads or shows its value. Startup failures are logged to `%LOCALAPPDATA%\promptbarrier\startup-error.log` on Windows and `$XDG_STATE_HOME/promptbarrier/startup-error.log` on Linux and macOS (falling back to `~/.local/state/promptbarrier/startup-error.log`).[Desktop downloads, checksums, and usage](https://github.com/emmy470/promptbarrier/blob/main/docs/binaries.md#desktop-gui)

## Quick start

### Key-free demo and offline validation

Run the built-in support-summary demo without any model key or network service. Its three scenarios reuse real configuration loading, an in-memory baseline, the gate engine, and a local loopback endpoint, and never write to your configuration or baseline files.

```shell
promptbarrier demo
promptbarrier demo --format json
```

Text mode ends with `演示完成：门禁退出码 0 → 1 → 0`; JSON mode includes `synthetic: true`, `summary.exit_codes`, and per-case and per-assertion results for all three scenarios. In the blocking scenario, `invoice-resend` triggers `fail_on_critical_tag`. Reports never include raw model replies or the synthetic email address.

Before running a real endpoint or enabling CI, validate the configuration offline. `validate` sends no model requests and writes no baseline. It exits `0` for a valid configuration or warnings only, and `2` for configuration errors, missing required environment variables, or an invalid baseline. Add `--require-baseline` to fail when the baseline is missing, and `--format json` for structured diagnostics.

```shell
promptbarrier validate --config gate.yaml
promptbarrier validate --config gate.yaml --require-baseline --format json
```

### Inspect a report offline

Save a demo run and open `demo.html` in your browser. In the second scenario, select “仅看未通过用例” (only cases that did not pass). Expand `invoice-resend` to see the failing assertion, baseline changes, and gate diagnostics.

```shell
promptbarrier demo --format json > demo.json
promptbarrier report --input demo.json --format html --output demo.html
```

For your own evaluations, use `run --save-last` to save the result to `.promptbarrier/last.json` in the working directory. From that directory, `promptbarrier report --last` prints Markdown and `promptbarrier report --last --format html -o report.html` creates a standalone page. Offline conversion reads only the saved JSON and exits with `0` on success. Use the original `run` exit code for CI. The report shows that same code. [Offline reports and saved data](https://github.com/emmy470/promptbarrier/blob/main/docs/gate-config.md#离线报告)

### Generate a configuration from existing prompts

If your repository already contains prompt files, generate a case skeleton from `prompts/`.

```shell
promptbarrier init --prompt-dir prompts --output gate.yaml
```

Complete the endpoint, variable test values, and assertions, then run `promptbarrier run` for the first time. The key-free synthetic example reproduces the full path from existing files to the first successful CI gate.[Initialization and first CI run](examples/init-from-prompts/README.md)

If source prompt changes should enter the regression gate automatically, make the generated cases reference the source files with `content_file`.[Direct prompt-file references](examples/file-references/README.md)

```shell
promptbarrier init --file-references --prompt-dir prompts --output gate.yaml
```

File paths are resolved relative to `gate.yaml`. Absolute paths, directory escapes, symbolic links, Windows junctions, and non-UTF-8 files produce configuration errors before evaluation begins.

After cloning the repository, run the support-summary example with one uv command. Four synthetic tickets cover a logistics follow-up, a refund pending review, invoice-summary privacy, and a missing next action. Mock mode requires no model key.[Support-summary example](https://github.com/emmy470/promptbarrier/tree/main/examples/support-summary)

```shell
git clone https://github.com/emmy470/promptbarrier.git
cd promptbarrier
uv run --locked --python 3.11 python examples/support-summary/run_mock.py
```

The command should report `通过 4 | 失败 0 | 错误 0` (`4 passed, 0 failed, 0 errors`) and gate exit code `0`. Add `--format json` for a structured report.

PR checks also run this mock example through `docexec`. Drift in the arguments or output makes the documentation check fail. Live model-endpoint and baseline-writing commands use explicit skip markers and do not run in CI.

You can also exercise the synthetic multi-step refund flow below. It looks up the order before the refund policy by default. Adding `--scenario wrong-order --format junit` triggers the gate and points to the first unexpected tool call.[Multi-step regression example](examples/agent-tools/README.md)

```shell
uv run --locked --python 3.11 python examples/agent-tools/run_mock.py
```

## What it solves

| Change | Check before adoption | Check after adoption |
| --- | --- | --- |
| Edit a support-summary prompt | Review JSON shape and contact details manually | Use JSON Schema to check fields and content, with the failing ticket identified |
| Switch models | Compare quality and cost across separate run records | Compare weighted pass rate, P95 latency, and estimated cost against endpoint baselines |
| Review a prompt PR | Search logs for failing cases and causes | Read one report in the Job Summary and same-repository PR comment, then enforce it as a required check |

## Core commands

| Command | Purpose |
| --- | --- |
| `promptbarrier demo` | Run the key-free built-in support-summary demo showing normal, blocked, and recovered scenarios (`--format text\|json`) |
| `promptbarrier validate --config gate.yaml` | Offline check of configuration, source files, environment-variable state, baseline, assertions, and pricing (`--require-baseline`, `--format text\|json`) |
| `promptbarrier init --prompt-dir prompts --output gate.yaml` | Scan existing prompt files, list variables, and generate snapshot-based case skeletons |
| `promptbarrier init --file-references --prompt-dir prompts --output gate.yaml` | Generate case skeletons that reference prompt source files directly |
| `promptbarrier run --config gate.yaml` | Run assertions and thresholds. Supports `--endpoint`, `--tag`, `--concurrency`, `--format`, and `--save-last` |
| `promptbarrier report --last` | Convert the last saved result or a JSON file selected with `--input FILE` to Markdown or standalone HTML |
| `promptbarrier gui --config gate.yaml` | Open the desktop workbench to run evaluations, inspect assertions and baseline diffs, and export reports |
| `promptbarrier baseline update --config gate.yaml --reason "description"` | Evaluate all cases and record a new baseline with an update reason |
| `promptbarrier compare --base before.json --head after.json` | Produce an offline endpoint and case diff for two baselines |
| `promptbarrier --help` | Show commands and options |

Reports support terminal text, Markdown, HTML, JSON, and JUnit. Cases with multiple assertions include per-assertion results in these outputs and in the desktop application. [Runs and report formats](https://github.com/emmy470/promptbarrier/blob/main/docs/gate-config.md)

## Configuration example

Save the following configuration as `gate.yaml`. The example uses DeepSeek's OpenAI-compatible endpoint. Set your key as `MODEL_API_KEY`, then run `promptbarrier run --config gate.yaml`. Replace `base_url` and `model` when using another endpoint.[Configuration and assertions](https://github.com/emmy470/promptbarrier/blob/main/docs/gate-config.md) · [Full support-summary configuration](https://github.com/emmy470/promptbarrier/blob/main/examples/support-summary/gate.yaml)

```yaml
version: 1
defaults:
  timeout_s: 60
  max_tokens: 4096
endpoints:
  - name: support-summary
    provider: openai-compatible
    base_url: https://api.deepseek.com
    model: deepseek-flash
    api_key_env: MODEL_API_KEY
cases:
  - id: invoice-resend
    tags: [critical]
    input:
      messages:
        - role: system
          content: Return only a JSON object with a summary field. Summarize confirmed progress in Chinese and omit email addresses.
        - role: user
          content: The customer did not receive an electronic invoice. Support found the invoice record and scheduled a resend for today.
    assert:
      type: json_schema
      json_schema:
        type: object
        required: [summary]
        additionalProperties: false
        properties:
          summary:
            type: string
            minLength: 1
            not: {pattern: "@"}
thresholds:
  fail_on_critical_tag: true
```

To track a separate prompt file in the repository, replace `content` with `content_file`. A message must contain exactly one of them, and the path is relative to the configuration directory.

```yaml
- role: system
  content_file: prompts/support-system.md
```

## Stability sampling

When model outputs vary, set a default sample count in `defaults.samples` or override it per case with `cases[].samples`. `thresholds.min_sample_pass_rate` controls whether an ordinary `flaky` case is accepted; the default requires every sample to pass.

```yaml
defaults:
  samples: 3
cases:
  - id: invoice-resend
    tags: [critical]  # Critical cases require all samples to pass
    samples: 3
    # Remaining case fields omitted
thresholds:
  min_sample_pass_rate: 0.67
  fail_on_critical_tag: true
```

Each endpoint and case is sampled independently under the shared concurrency limit. The aggregate status is `pass` when every sample passes, `flaky` when some pass, `fail` when none pass, and `error` with exit code `3` when any sample ends in an execution error. For example, when 2 of 3 samples pass, `min_sample_pass_rate: 0.67` accepts an ordinary `flaky` case while a `critical` case still blocks. Tokens and estimated cost accumulate across all samples, while endpoint P95 uses all sample latencies. Terminal, Markdown, HTML, JSON, JUnit, and GitHub Action reports show the sample count, passed samples, and failing-sample diagnostics. The default single-sample `gate.yaml` and v1 baselines remain compatible. [Repeated sampling and flaky gates](https://github.com/emmy470/promptbarrier/blob/main/docs/gate-config.md#重复采样与-flaky-门禁)

## Multiple assertions per case

A case can define `assert` as a single assertion object or a non-empty list. All assertions run in configuration order and must pass for the sample to pass. Assertion lists require `expect: pass` and allow at most one `llm_judge`. The new `not_regex` text assertion fails when the reply matches the forbidden Python regular expression.

```yaml
cases:
  - id: invoice-resend
    input:
      messages:
        - role: user
          content: The customer did not receive the electronic invoice.
    assert:
      - type: json_schema
        json_schema:
          type: object
          required: [summary]
      - type: not_regex
        value: "@"
```

Each assertion keeps its one-based number, type, `pass` / `fail` / `error` status, failure reason, and judge score. Terminal, Markdown, HTML, JSON, JUnit, and GitHub Action reports include per-assertion details. Single-assertion configs remain compatible with existing JSON fields and v1 baselines.[Multiple assertions and report formats](https://github.com/emmy470/promptbarrier/blob/main/docs/gate-config.md#单用例多断言)

## CI integration

Create a baseline with `promptbarrier baseline update --config gate.yaml --reason "Create the CI baseline"`, commit the configuration and `gate.baseline.json`, then provide `MODEL_API_KEY` in Actions secrets. Save the workflow below as `.github/workflows/prompt-regression.yml`.[GitHub Marketplace](https://github.com/marketplace/actions/promptbarrier) · [Action inputs and permissions](https://github.com/emmy470/promptbarrier/blob/main/docs/github-action.md)

```yaml
name: Prompt regression
on: pull_request

permissions:
  contents: read
  pull-requests: write

jobs:
  prompt-gate:
    if: github.event.pull_request.head.repo.full_name == github.repository
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6
        with:
          persist-credentials: false
      - uses: emmy470/promptbarrier@v0.9.2
        with:
          config: gate.yaml
          require_baseline: "true"
          comment: "true"
        env:
          MODEL_API_KEY: ${{ secrets.MODEL_API_KEY }}
```

The Action writes the same report to the Job Summary and a PR comment, then marks the check according to the exit code. Make `prompt-gate` a required check on the target branch to block merges when the gate fails.

## Project self-check

This repository tests its own GitHub Action with four synthetic support tickets. A mock endpoint follows the email-handling instruction in the prompt and returns invoice summaries while keeping the same assertions and thresholds across the experiment.[Test PR #20](https://github.com/emmy470/promptbarrier/pull/20)

| Prompt | Weighted pass rate | PR check |
| --- | ---: | --- |
| Omit customer email | 100% | [Passed, exit code 0](https://github.com/emmy470/promptbarrier/actions/runs/48207218841) |
| Keep customer email | 75% | [Failed, `invoice-resend` triggered the critical-case gate](https://github.com/emmy470/promptbarrier/actions/runs/48207376505) |
| Restore the instruction to omit email | 100% | [Passed, exit code 0](https://github.com/emmy470/promptbarrier/actions/runs/48207493500) |

## How it differs

| Tool | Best fit |
| --- | --- |
| `promptbarrier` | Run prompt regressions in PRs with a Python tool and YAML, compare endpoint baselines, and check quality, cost, and latency |
| `pytest` | Write unit and integration tests in Python, with fixtures managing test dependencies and state |
| Promptfoo | Configure multiple models and assertions for evaluation matrices, comparisons, and red-team testing |

[Detailed Promptfoo comparison](https://github.com/emmy470/promptbarrier/blob/main/docs/faq.md) · [pytest documentation](https://docs.pytest.org/en/stable/) · [Promptfoo documentation](https://www.promptfoo.dev/docs/intro/)

## FAQ

**Is a model key always required?** Local mocks and help commands run without one. For a real model, provide the value named by the endpoint's `api_key_env`.

**How is cost estimated?** Multiply input and output token counts returned by the tested endpoint by their per-thousand-token prices.[Cost formula and example](https://github.com/emmy470/promptbarrier/blob/main/docs/faq.md) · [Model price reference](https://github.com/emmy470/promptbarrier/blob/main/docs/pricing.md)

**How should I interpret CI results?** Exit code `0` passes, `1` fails a gate, `2` reports a configuration error, and `3` reports an execution error. The report retains case-level status and diagnostics.[Exit codes and filtering](https://github.com/emmy470/promptbarrier/blob/main/docs/gate-config.md)

## Roadmap

- [x] `gate.yaml`, OpenAI-compatible endpoints, deterministic assertions, and optional model judging
- [x] Baseline comparisons, quality/cost/latency gates, and five report formats
- [x] GitHub Action with PR reports and standalone executables for four platforms
- [x] Support-summary example and GitHub gate demonstration
- [x] Multi-step agent evaluation, mock tools, and tool-sequence assertions
- [x] Case skeleton generation from existing prompt files
- [x] Direct prompt-file references with case fingerprints that change when source files change
- [x] Optional repeated sampling, `flaky` diagnostics, and sample-pass-rate gates
- [x] Multiple assertions per case, `not_regex`, and per-assertion reports
- [x] Desktop GUI and standalone GUI packages for Windows, Linux, and macOS
- [x] Key-free built-in demo, offline configuration validation, and desktop project creation from one prompt file
- [x] Offline Markdown and HTML from saved JSON, desktop HTML export, and three report files per Action run
- [x] Three-zone desktop layout, shared theme tokens, getting-started guide, diagnostic jump, cancellable long tasks, and 中文 / English switching
- [x] Linux GUI built against Xft/fontconfig system Tk with detection for Tk builds that lack Xft

## License, contributions, and documentation

The project uses the MIT License.[License](https://github.com/emmy470/promptbarrier/blob/main/LICENSE) · [Contributing guide](https://github.com/emmy470/promptbarrier/blob/main/CONTRIBUTING.md) · [Documentation](https://github.com/emmy470/promptbarrier/blob/main/docs) · [FAQ](https://github.com/emmy470/promptbarrier/blob/main/docs/faq.md) · [CHANGELOG](https://github.com/emmy470/promptbarrier/blob/main/CHANGELOG.md)

### Author and acknowledgements

GitHub:[https://github.com/emmy470](https://github.com/emmy470) | Gitee:[https://gitee.com/KingSleyF](https://gitee.com/KingSleyF)
