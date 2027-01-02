<p align="right">
  <a href="https://github.com/emmy470/promptbarrier/blob/main/README.md">简体中文</a> |
  <a href="https://github.com/emmy470/promptbarrier/blob/main/README.en.md">English</a>
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/emmy470/promptbarrier/main/assets/logo.svg" width="112" alt="promptbarrier Logo">
</p>

# promptbarrier · 提示词与智能体回归门禁

**用 YAML 定义提示词和智能体的回归用例，在 GitHub PR 中检查输出质量、费用和延迟。**

除 CLI 和 GitHub Action 外，还提供 Windows、Linux、macOS 桌面图形界面，可免密钥运行内置示例、离线检查配置、从单个提示词新建项目，在本地运行评测、查看逐断言明细与基线对比并导出报告。

[![CI](https://github.com/emmy470/promptbarrier/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/emmy470/promptbarrier/actions/workflows/ci.yml?query=branch%3Amain)
[![PyPI](https://img.shields.io/pypi/v/promptbarrier.svg)](https://pypi.org/project/promptbarrier/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![License MIT](https://img.shields.io/badge/License-MIT-20765C.svg)](https://github.com/emmy470/promptbarrier/blob/main/LICENSE)
[![docs](https://github.com/emmy470/promptbarrier/actions/workflows/docexec.yml/badge.svg?branch=main)](https://github.com/emmy470/promptbarrier/actions/workflows/docexec.yml?query=branch%3Amain)

[![合成客服工单中的邮箱处理指令变更后，PR 门禁从通过变为失败，恢复指令后再次通过。](https://raw.githubusercontent.com/emmy470/promptbarrier/main/assets/promptbarrier-demo.gif)](https://github.com/emmy470/promptbarrier/pull/20)

演示记录了项目更名前同一个测试 PR 的三次 GitHub Actions 检查。评测使用合成工单和本机 mock 端点。[查看测试 PR](https://github.com/emmy470/promptbarrier/pull/20)

## 安装

用 Python 3.11 或更新版本从 PyPI 安装 CLI。[PyPI 项目](https://pypi.org/project/promptbarrier/) · [pipx 安装说明](https://pipx.pypa.io/stable/installation/)

```shell
pipx install promptbarrier
promptbarrier --version
```

安装后可启动桌面图形界面：

```shell
promptbarrier gui --config gate.yaml
```

也可以用 uv 从 GitHub 发布标签安装。[uv 安装说明](https://docs.astral.sh/uv/getting-started/installation/)

```shell
uv tool install --python 3.11 "git+https://github.com/emmy470/promptbarrier.git@v0.9.2"
```

GitHub Release 提供 Windows x64、Linux x64、macOS Apple Silicon 和 macOS Intel 的独立命令行程序与桌面图形界面。[下载 v0.9.2](https://github.com/emmy470/promptbarrier/releases/tag/v0.9.2) · [平台与校验方法](https://github.com/emmy470/promptbarrier/blob/main/docs/binaries.md)

项目自 `v0.1.1` 起使用 `promptbarrier` 命令。升级 Action 时将 `uses:` 改为 `emmy470/promptbarrier@v0.9.2`，原有 `gate.yaml` 和 v1 基线可直接使用。[Action 接入](https://github.com/emmy470/promptbarrier/blob/main/docs/github-action.md)

## 桌面图形界面

在已安装 CLI 的环境中运行 `promptbarrier gui --config gate.yaml`，或从 GitHub Release 下载对应平台的 GUI 归档。Windows 解压后双击 `promptbarrier-gui.exe`，macOS 打开 `promptbarrier.app`，Linux 运行 `./promptbarrier-gui`。Linux 需要带 Xft/fontconfig 的系统 Tk（`python3-tk`、`libtk8.6`）与中文字体；v0.9.2 的 Linux GUI 归档已打包该运行时，若检测到 Tk 仅有核心字体 `fixed`，程序会给出明确错误与修复指引。

桌面界面采用顶部标题、左侧输入与筛选、右侧概览与结果、底部状态与操作栏的三区布局，统一主题 token 与 DPI 缩放。支持「运行示例」免密钥体验正常 `4/4` → 合成邮箱泄露 `3/4` 阻断（`invoice-resend` 触发 `fail_on_critical_tag`）→ 恢复 `4/4`，支持「检查配置」离线检查 YAML、断言、源文件、环境变量与基线，也支持「新建评测项目…」（`Ctrl+N`）从单个 `.md`、`.txt` 或 `.prompt` 提示词生成并载入 v1 配置。也可选择已有配置文件、按端点和标签筛选、后台运行评测，并展示门禁状态、加权通过率、P95 延迟、估算费用、状态分布、逐用例结果、逐断言明细、基线对比和门禁诊断；首次打开有开始引导与空状态，结果页可双击诊断跳转到用例和失败断言，长任务显示用时并可取消，界面支持中文 / English 切换。更新基线时必须填写原因，评测存在配置或执行错误时不会覆盖原基线。最近一次评测可导出为 Markdown、HTML、JSON 或 JUnit。

界面和导出报告均不显示原始模型回复。密钥检查只提示端点所需环境变量是否已设置，不读取或展示密钥值。启动失败时的诊断日志位置：Windows 为 `%LOCALAPPDATA%\promptbarrier\startup-error.log`，Linux 与 macOS 为 `$XDG_STATE_HOME/promptbarrier/startup-error.log`（未设置时为 `~/.local/state/promptbarrier/startup-error.log`）。[桌面程序下载、校验与运行说明](https://github.com/emmy470/promptbarrier/blob/main/docs/binaries.md#桌面图形界面)

## 快速开始

### 免密钥体验与离线检查

无需模型密钥或网络服务，运行内置客服摘要演示。三个场景复用真实配置加载、内存基线、门禁引擎和本机回环端点，依次展示正常、阻断与恢复，不写入用户配置或基线。

```shell
promptbarrier demo
promptbarrier demo --format json
```

文本模式最后输出 `演示完成：门禁退出码 0 → 1 → 0`；JSON 模式包含 `synthetic: true`、`summary.exit_codes` 与三个场景的逐用例和逐断言结果。中间场景 `invoice-resend` 触发 `fail_on_critical_tag`，报告不包含原始模型回复或合成邮箱。

在运行真实端点或接入 CI 前，可先离线检查配置。`validate` 不发起模型请求也不写入基线；合法配置或仅告警返回 `0`，配置错误、缺少必需环境变量或损坏基线返回 `2`。追加 `--require-baseline` 会在缺基线时阻断，`--format json` 输出结构化诊断。

```shell
promptbarrier validate --config gate.yaml
promptbarrier validate --config gate.yaml --require-baseline --format json
```

### 离线查看评测报告

保存一次演示，用浏览器打开 `demo.html`。切到第二个场景，勾选「仅看未通过用例」，展开 `invoice-resend` 即可查看失败断言、基线差值和门禁诊断。

```shell
promptbarrier demo --format json > demo.json
promptbarrier report --input demo.json --format html --output demo.html
```

运行自己的评测时，加 `--save-last` 将结果写入当前目录的 `.promptbarrier/last.json`。之后可在同一目录用 `promptbarrier report --last` 输出 Markdown，或用 `promptbarrier report --last --format html -o report.html` 新建独立网页。离线转换只读取已保存的结果，成功返回 `0`。门禁退出码以 `run` 和报告中的记录为准。[离线报告与数据范围](https://github.com/emmy470/promptbarrier/blob/main/docs/gate-config.md#离线报告)

### 从已有提示词生成配置

如果仓库已有提示词文件，可以从 `prompts/` 生成用例骨架。

```shell
promptbarrier init --prompt-dir prompts --output gate.yaml
```

补齐端点、变量测试值和断言后，首次运行 `promptbarrier run`。要复跑从已有文件到首次 CI 通过的全过程，可使用无需密钥的合成示例。[初始化与首次 CI 示例](examples/init-from-prompts/README.md)

如果希望每次修改提示词源文件时自动进入回归门禁，可让初始化结果使用 `content_file` 引用。[直接引用提示词源文件示例](examples/file-references/README.md)

```shell
promptbarrier init --file-references --prompt-dir prompts --output gate.yaml
```

文件路径相对 `gate.yaml` 解析。绝对路径、目录越界、符号链接、Windows 目录联接和非 UTF-8 文件会在评测前报配置错误。

克隆仓库后，用一条 uv 命令在本机运行客服摘要示例。四条工单覆盖物流回访、退款待审核、发票摘要隐私和缺少后续安排，mock 模式无需模型密钥。[客服摘要示例](https://github.com/emmy470/promptbarrier/tree/main/examples/support-summary)

```shell
git clone https://github.com/emmy470/promptbarrier.git
cd promptbarrier
uv run --locked --python 3.11 python examples/support-summary/run_mock.py
```

结果包含 `通过 4 | 失败 0 | 错误 0` 和 `门禁退出码 0`。追加 `--format json` 可查看结构化报告。

这条示例命令同时由 `docexec` 在 PR 中执行；参数或输出漂移会让文档检查失败。真实模型端点与基线写入命令使用显式豁免，不进入 CI。

试跑 Agent 的合成退款流程可以执行下方命令。默认先查订单，再查退款政策。加上 `--scenario wrong-order --format junit` 会触发门禁，并在报告中定位到第 1 次调用。[多步回归示例](examples/agent-tools/README.md)

```shell
uv run --locked --python 3.11 python examples/agent-tools/run_mock.py
```

## 它解决什么问题

| 变更 | 改动前的检查 | 接入后的检查 |
| --- | --- | --- |
| 修改客服摘要提示词 | 人工抽查 JSON 格式与联系方式 | 用 JSON Schema 检查字段和内容，失败时定位到具体工单 |
| 切换模型 | 从不同运行记录核对质量和费用 | 用同一批用例与端点基线对比加权通过率、P95 延迟和估算费用 |
| 审核提示词 PR | 从日志找失败用例和触发原因 | 在 Job Summary 和同仓 PR 评论查看报告，用必需检查执行门禁 |

## 核心命令

| 命令 | 用途 |
| --- | --- |
| `promptbarrier demo` | 免密钥运行内置客服摘要演示，依次展示正常、阻断与恢复（支持 `--format text\|json`） |
| `promptbarrier validate --config gate.yaml` | 离线检查配置、源文件、环境变量状态、基线、断言与费用单价（支持 `--require-baseline`、`--format text\|json`） |
| `promptbarrier init --prompt-dir prompts --output gate.yaml` | 扫描已有提示词文件，列出变量并生成快照用例骨架 |
| `promptbarrier init --file-references --prompt-dir prompts --output gate.yaml` | 生成直接引用提示词源文件的用例骨架 |
| `promptbarrier run --config gate.yaml` | 运行断言并检查门槛。支持 `--endpoint`、`--tag`、`--concurrency`、`--format` 和 `--save-last` |
| `promptbarrier report --last` | 将最近保存的结果或 `--input FILE` 指定的 JSON 转为 Markdown 或独立 HTML |
| `promptbarrier gui --config gate.yaml` | 打开桌面图形界面，运行评测、查看逐断言与基线对比并导出报告 |
| `promptbarrier baseline update --config gate.yaml --reason "说明"` | 全量评测并记录基线和更新原因 |
| `promptbarrier compare --base before.json --head after.json` | 离线输出两份基线的端点和用例差异 |
| `promptbarrier --help` | 查看命令与参数 |

报告支持终端文本、Markdown、HTML、JSON 和 JUnit；多断言用例会在这些输出和桌面界面中列出逐断言结果。[运行与报告格式](https://github.com/emmy470/promptbarrier/blob/main/docs/gate-config.md#运行)

## 配置示例

将下方配置保存为 `gate.yaml`。示例使用 DeepSeek 的 OpenAI 兼容端点，将自备密钥设为 `MODEL_API_KEY` 后运行 `promptbarrier run --config gate.yaml`。使用其他端点时可替换 `base_url` 和 `model`。[配置字段与断言](https://github.com/emmy470/promptbarrier/blob/main/docs/gate-config.md) · [完整客服摘要配置](https://github.com/emmy470/promptbarrier/blob/main/examples/support-summary/gate.yaml)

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
          content: 仅返回含 summary 字段的 JSON 对象。用中文概括已确认的进展，省略邮箱。
        - role: user
          content: 客户反馈未收到电子发票，客服已查到开票记录并安排当天补发。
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

需要跟踪仓库里的独立提示词文件时，把消息里的 `content` 换成 `content_file`。两者只能填写一个，路径相对配置目录。

```yaml
- role: system
  content_file: prompts/support-system.md
```

## 稳定性采样

模型输出存在波动时，可在 `defaults.samples` 设置默认采样次数，或用 `cases[].samples` 覆盖单条用例。`thresholds.min_sample_pass_rate` 控制普通 `flaky` 用例是否放行，默认要求全部样本通过。

```yaml
defaults:
  samples: 3
cases:
  - id: invoice-resend
    tags: [critical]  # 关键用例不适用比例容差，要求全部样本通过
    samples: 3
    # 其余用例字段省略
thresholds:
  min_sample_pass_rate: 0.67
  fail_on_critical_tag: true
```

每条端点与用例独立采样并共用并发上限。全部样本通过为 `pass`，部分通过为 `flaky`，全部断言失败为 `fail`，任一样本最终执行失败返回退出码 `3`。例如 3 次采样中 2 次通过时，`min_sample_pass_rate: 0.67` 放行普通 `flaky` 用例，但 `critical` 用例仍会阻断。token 与估算费用累计全部样本，端点 P95 使用全部样本延迟。终端、Markdown、HTML、JSON、JUnit 和 GitHub Action 报告均列出采样数、通过样本和失败样本诊断。默认单样本的 `gate.yaml` 与 v1 基线保持兼容。[重复采样与 flaky 门禁](https://github.com/emmy470/promptbarrier/blob/main/docs/gate-config.md#重复采样与-flaky-门禁)

## 单用例多断言

同一条用例可在 `assert` 中配置单个断言对象或非空断言列表。列表中的断言按配置顺序全部执行，全部通过才判定通过。列表只支持 `expect: pass`，且同一用例最多配置一个 `llm_judge`。新增 `not_regex` 文本断言，回复命中禁止的正则表达式时失败。

```yaml
cases:
  - id: invoice-resend
    input:
      messages:
        - role: user
          content: 客户反馈电子发票未收到。
    assert:
      - type: json_schema
        json_schema:
          type: object
          required: [summary]
      - type: not_regex
        value: "@"
```

每个断言保留从 `1` 开始的编号、类型、`pass` / `fail` / `error` 状态、失败原因与评审得分。终端、Markdown、HTML、JSON、JUnit 和 GitHub Action 报告均展示逐断言结果；单个断言对象继续兼容旧配置、JSON 字段和 v1 基线。[多断言与报告格式](https://github.com/emmy470/promptbarrier/blob/main/docs/gate-config.md#单用例多断言)

## CI 集成

用 `promptbarrier baseline update --config gate.yaml --reason "建立 CI 基线"` 生成基线，将配置和 `gate.baseline.json` 提交到仓库，再在 Actions secrets 中设置 `MODEL_API_KEY`。把下方工作流保存到 `.github/workflows/prompt-regression.yml`。[GitHub Marketplace](https://github.com/marketplace/actions/promptbarrier) · [Action 输入与权限](https://github.com/emmy470/promptbarrier/blob/main/docs/github-action.md)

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

Action 将同一份报告写入 Job Summary 和 PR 评论，并根据退出码标记检查结果。将 `prompt-gate` 设为目标分支的必需检查后，失败结果会阻止合并。

## 谁在用

本仓库用四条合成客服工单验证自己的 GitHub Action。实验中的 mock 端点按提示词里的邮箱要求模拟发票摘要，同一次实验沿用相同的断言和门槛。[测试 PR #20](https://github.com/emmy470/promptbarrier/pull/20)

| 提示词 | 加权通过率 | PR 检查 |
| --- | ---: | --- |
| 省略客户邮箱 | 100% | [通过，退出码 0](https://github.com/emmy470/promptbarrier/actions/runs/48207218841) |
| 改为保留客户邮箱 | 75% | [失败，`invoice-resend` 触发关键用例门禁](https://github.com/emmy470/promptbarrier/actions/runs/48207376505) |
| 恢复省略邮箱的指令 | 100% | [通过，退出码 0](https://github.com/emmy470/promptbarrier/actions/runs/48207493500) |

## 与其他方案的差异

| 工具 | 适用任务 |
| --- | --- |
| `promptbarrier` | 用 Python 工具和 YAML 在 PR 中执行提示词回归，对比端点基线并检查质量、费用和延迟 |
| `pytest` | 编写 Python 单元测试和集成测试，用 fixture 管理测试依赖与状态 |
| Promptfoo | 配置多种模型与断言，开展模型评测、对比和红队测试 |

[与 Promptfoo 的详细对比](https://github.com/emmy470/promptbarrier/blob/main/docs/faq.md#与-promptfoo-的差异) · [pytest 文档](https://docs.pytest.org/en/stable/) · [Promptfoo 文档](https://www.promptfoo.dev/docs/intro/)

## 常见问题

**一定需要模型密钥吗？** 本机 mock 和帮助命令可以直接运行。使用真实模型时，按端点的 `api_key_env` 提供密钥。

**费用怎样估算？** 用被测端点返回的输入与输出 token 数和各自的千 token 单价估算。[计算公式与示例](https://github.com/emmy470/promptbarrier/blob/main/docs/faq.md#费用怎么估算) · [模型单价参考](https://github.com/emmy470/promptbarrier/blob/main/docs/pricing.md)

**怎样判断 CI 结果？** 退出码 `0` 表示通过，`1` 表示门禁失败，`2` 表示配置错误，`3` 表示执行错误。报告会保留具体用例状态和诊断。[退出码与筛选](https://github.com/emmy470/promptbarrier/blob/main/docs/gate-config.md#运行)

## 路线图

- [x] `gate.yaml`、OpenAI 兼容端点、确定性断言和可选的模型评审
- [x] 基线对比、质量／费用／延迟门禁和五种报告格式
- [x] GitHub Action 与 PR 报告、四平台独立程序
- [x] 客服摘要示例和 GitHub 门禁演示
- [x] Agent 多步流程评测、mock 工具与工具调用序列断言
- [x] 从现有提示词文件生成用例骨架
- [x] 直接引用提示词源文件，并在源文件变化时更新用例指纹
- [x] 可选重复采样、`flaky` 诊断与样本通过率门禁
- [x] 单用例多断言、`not_regex` 与逐断言报告
- [x] 桌面图形界面与 Windows、Linux、macOS 独立 GUI 发行包
- [x] 内置免密钥演示、离线配置预检与桌面端从单个提示词新建评测项目
- [x] 从评测 JSON 离线生成 Markdown 和 HTML、桌面导出 HTML、Action 同时提供三种报告
- [x] 桌面端三区布局、统一主题 token、首次引导、诊断跳转、长任务取消与中文 / English 切换
- [x] Linux GUI 改用带 Xft/fontconfig 的系统 Tk 构建并检测无 Xft 字体环境

## 许可、贡献与中文文档

项目采用 MIT。[许可证](https://github.com/emmy470/promptbarrier/blob/main/LICENSE) · [贡献指南](https://github.com/emmy470/promptbarrier/blob/main/CONTRIBUTING.md) · [中文文档](https://github.com/emmy470/promptbarrier/blob/main/docs) · [常见问题](https://github.com/emmy470/promptbarrier/blob/main/docs/faq.md) · [CHANGELOG](https://github.com/emmy470/promptbarrier/blob/main/CHANGELOG.md)

### 作者与致谢

GitHub：[https://github.com/emmy470](https://github.com/emmy470) ｜ Gitee：[https://gitee.com/KingSleyF](https://gitee.com/KingSleyF)
