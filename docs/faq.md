# 常见问题

## 与 Promptfoo 的差异

两者均支持 YAML 配置、多模型评测和 GitHub CI。promptbarrier 的工作流从仓库里的 `gate.yaml` 和 `gate.baseline.json` 出发，适合已经选定一批回归用例、希望在 PR 中直接看到端点和用例变化的团队。Promptfoo 适合把多种提示词、模型和输入组合成评测矩阵，也覆盖 RAG、智能体等更广的评测场景。[Promptfoo 快速开始](https://www.promptfoo.dev/docs/getting-started/)

| 场景 | promptbarrier | Promptfoo |
| --- | --- | --- |
| 配置与执行 | Python CLI 用 `gate.yaml` 声明 OpenAI 兼容端点、消息、断言和门槛 | 用 `promptfooconfig.yaml` 编排提示词、模型供应商和用例，`promptfoo eval` 运行评测矩阵 |
| 费用与延迟 | 根据端点配置的单价估算单用例费用和端点总费用，可检查相对基线的总费用涨幅和本次 P95 延迟 | `cost` 断言依据供应商适配器返回的费用检查单次上限，`latency` 断言检查单次耗时 |
| GitHub PR | `baseline update` 生成可提交的 JSON 基线并记录更新原因，Action 将本次结果与基线比较，写入 Job Summary 和同仓 PR 评论 | 官方 Action 可评测变更前后的提示词，在 PR 评论中附上对比链接。CI 可在评测失败或低于自定义通过率时阻断 |

[promptbarrier 门槛](gate-config.md#门槛) · [Promptfoo 确定性断言](https://www.promptfoo.dev/docs/configuration/expected-outputs/deterministic/) · [Promptfoo GitHub Action](https://www.promptfoo.dev/docs/integrations/github-action/) · [Promptfoo CI](https://www.promptfoo.dev/docs/integrations/ci-cd/)

## 费用怎么估算

在 `gate.yaml` 对应的 `endpoints` 条目里填写 `price_per_1k_input` 和 `price_per_1k_output`，单位均为 USD／千 token。如果供应商标价以百万 token 为单位，将数值除以 1,000 再填写。用量取自被测端点在每个业务采样中最终成功回复的 `usage.prompt_tokens` 和 `usage.completion_tokens`。重复采样时累计全部样本。常见模型的公开标价快照与换算示例见[模型单价参考](pricing.md)。[端点配置](gate-config.md#端点与用例)

```text
单用例费用（USD）=（输入 token 数 × 输入千 token 单价 + 输出 token 数 × 输出千 token 单价）÷ 1,000
```

以输入 1,200 token、输出 300 token 为例，使用以下合成单价时，估算费用为 `(1200 × 0.00030 + 300 × 0.00120) ÷ 1000 = 0.000720 USD`。

```yaml
price_per_1k_input: 0.00030
price_per_1k_output: 0.00120
```

端点总费用先累加各用例的原始估算值，再四舍五入到小数点后六位。基线里的单用例金额也单独四舍五入到六位。评审请求的用量另列在 JSON 报告的 `results[].judge.tokens`（多样本结果在 `results[].samples[].judge.tokens`）。实际账单以服务商为准，模型评审、重试中的其他请求和分档计价需另行核对。[基线字段](gate-config.md#基线文件)

当 `thresholds.max_case_cost_usd` 为 `0.001` 时，单用例费用等于或低于 `0.001 USD` 即通过。`thresholds.max_total_cost_increase_pct` 按端点比较整批用例的总费用。若基线为 `0.000600 USD`，本次为 `0.000720 USD`，涨幅正好为 20%，上限设为 `20` 时通过。基线与本次费用均为零时涨幅为 0%，基线为零而本次为正时触发已配置的涨幅门槛。[门槛范围与单位](gate-config.md#门槛)

## 怎样让门禁跟踪提示词源文件

为消息填写 `content_file`，不要同时填写 `content`。路径相对 `gate.yaml`，例如 `prompts/support-system.md`。文件须为 UTF-8 的 `.md`、`.txt` 或 `.prompt`，且位于配置目录内。绝对路径、`..` 越界、反斜杠路径、符号链接和 Windows 目录联接会在加载配置时被拒绝。[字段与安全边界](gate-config.md#提示词源文件引用)

从已有目录生成引用时运行：

```shell
promptbarrier init --file-references --prompt-dir prompts --output gate.yaml
```

输出配置目录须是提示词目录或它的祖先目录。修改源文件后，用例指纹会自动变化。先运行一次确认输出，再用 `baseline update` 接受新基线。[端到端示例](../examples/file-references/README.md)

## 采样与 flaky 怎么判定

默认每条端点与用例只运行一次，保持 v1 配置和基线兼容。在 `defaults.samples` 或单条用例的 `samples` 设置大于 `1` 后，同一组合会重复采样。全部样本通过为 `pass`，部分通过为 `flaky`，全部断言失败为 `fail`。任一样本最终执行失败使整体返回退出码 `3`。

普通 `flaky` 用例是否放行由 `thresholds.min_sample_pass_rate` 控制，默认 `1.0`。设为 `0.67` 时，`2/3` 可以通过，`0.68` 仍会阻断。带 `critical` 标签的用例要求全部样本通过。启用 `fail_on_critical_tag` 时，关键用例出现 `flaky` 会直接阻断。token 与估算费用累计全部样本，P95 取全部样本延迟，报告会列出采样数、通过样本和失败样本诊断。[重复采样与 flaky 门禁](gate-config.md#重复采样与-flaky-门禁)

## 一个用例可以配置多个断言吗

可以。`cases[].assert` 接受单个断言对象或非空断言列表。列表中的断言按配置顺序全部执行，全部通过才判定通过；列表只支持 `expect: pass`，同一用例最多配置一个 `llm_judge`。新增 `not_regex` 文本断言，回复命中禁止的正则表达式时失败；空正则表达式命中任意位置，因此总是失败。[多断言配置](gate-config.md#单用例多断言)

多条断言失败时，用例说明按配置顺序汇总为 `断言 N（类型）：原因`。JSON 报告中，单样本逐断言结果位于 `results[].assertions`，多样本位于 `results[].samples[].assertions`，每项包含 `number`、`type`、`status`、`score`、`reason` 和 `error_kind`。终端、Markdown、HTML、JUnit 与 GitHub Action 报告同步展示逐断言结果。部分断言发生配置或评审错误时，配置错误优先返回退出码 `2`，其他执行错误返回 `3`，其他已执行断言的结果仍会保留。

## 为什么费用显示为未知

用例缺少任一 token 计数或单价时，该用例和对应端点总费用均为 `null`。此时已配置但无法评估的费用门槛会告警，其他可评估的门槛照常检查。[门槛规则](gate-config.md#门槛)

用下面的命令检查 JSON 报告。`results[].tokens` 显示被测回复的输入与输出用量，`gate.endpoints` 下对应端点的 `total_cost_usd` 显示总费用。本机客服摘要 mock 使用固定 token 用量和零单价，可用来确认报告字段。[本机 mock](../examples/support-summary/README.md#本机-mock)

```shell
promptbarrier run --config gate.yaml --format json
```

## 基线缺失时会怎样

CLI 的 `run` 可在缺少基线时检查绝对门槛。GitHub Action 默认 `require_baseline: "true"`，缺少基线时返回配置错误 `2`。首次接入时运行下方命令并提交生成的基线，或在明确只需要绝对门槛时将 Action 输入设为 `"false"`。基线文件损坏时按配置错误处理。默认路径为 `gate.yaml` 同目录的 `gate.baseline.json`。[基线更新](gate-config.md#更新基线) · [Action 输入](github-action.md#输入)

```shell
promptbarrier baseline update --config gate.yaml --reason "建立 CI 基线"
```

## 按标签运行时检查哪些门槛

`--tag` 选中部分用例时，通过率、样本通过率、P95 延迟、单用例费用和关键用例规则按本次选择检查。仍按用例 ID 对比各入选用例，端点的汇总差值和总费用涨幅留到全量运行时检查。[运行参数](gate-config.md#运行)

## 桌面图形界面怎么使用

安装 CLI 后运行 `promptbarrier gui --config gate.yaml`，或从 Release 下载对应平台的 GUI 归档。界面可点击「运行示例」免密钥体验正常、阻断与恢复三个场景，点击「检查配置」离线检查配置、环境变量与基线，点击「新建评测项目…」从单个提示词文件生成并载入 v1 配置，也可选择已有配置文件、按端点和标签筛选并后台运行评测。界面展示门禁状态、加权通过率、P95 延迟、费用、逐用例结果、逐断言明细、基线对比和门禁诊断；支持首次引导与空状态、诊断跳转、运行用时与取消，以及中文 / English 切换。更新基线时必须填写原因，评测存在配置或执行错误时不会覆盖原基线。最近一次评测可导出为 Markdown、HTML、JSON 或 JUnit。[桌面程序下载与运行](binaries.md#桌面图形界面) · [模型单价参考](pricing.md)

## 没有模型密钥可以试用吗

可以。运行 `promptbarrier demo`，或在桌面界面点击「运行示例」。演示使用包内合成客服摘要用例、固定模拟回复和本机回环端点，不依赖网络密钥，也不读写用户的 `gate.yaml` 或基线。三个场景依次为正常 `4/4`（退出码 `0`）、发票摘要误含合成邮箱 `3/4`（加权通过率 `75%`，达到 `min_pass_rate` 但 `invoice-resend` 触发 `fail_on_critical_tag`，退出码 `1`）与恢复 `4/4`（退出码 `0`）。界面与报告不显示原始回复或合成邮箱。

## 怎样在不调用模型的情况下检查配置

运行 `promptbarrier validate --config gate.yaml`，或在桌面界面点击「检查配置」。该命令不发起模型请求、不写入基线，检查 YAML 与重复键、字段和断言、`content_file` 引用与路径安全、环境变量状态、基线存在性/格式/指纹，以及启用费用门槛但缺单价时的告警。追加 `--require-baseline` 会在缺少基线时返回退出码 `2`，追加 `--format json` 可取得结构化诊断。环境变量只报告端点、变量名和 `configured` / `missing` / `invalid` 状态，不显示值。合法配置或仅告警返回 `0`，配置错误、缺少必需环境变量或损坏基线返回 `2`。

## 怎样从单个提示词新建评测项目

在桌面界面点击「新建评测项目…」或按 `Ctrl+N`，选择 `.md`、`.txt` 或 `.prompt` 提示词文件，程序会自动识别简单 `{{ variable }}` 变量。填写端点 `base_url`、`model`、可选的 `api_key_env`（仅环境变量名）、变量测试值和 `contains` 预期文本后，程序先做结构预检再另存为 v1 配置，提示词保存为内联快照。已有输出文件不会被覆盖；密钥环境变量尚未设置时仍可保存配置，创建完成后主窗口自动载入并刷新端点与标签选项。首次评测确认结果后，再点击「更新基线…」填写原因并写入基线。

## 怎样复查一次已阻断的评测

用 `promptbarrier run --save-last` 运行后，在相同工作目录执行 `promptbarrier report --last --format html -o blocked.html`。已有桌面导出的 JSON 或 Action 的 `report.json` 时，改用 `promptbarrier report --input report.json --format html -o blocked.html`。打开网页即可查看门禁诊断和失败断言。转换成功返回 `0`，原来的阻断退出码 `1` 显示在报告里。[离线报告](gate-config.md#离线报告)

## 图形界面会显示原始模型回复吗

不会。界面只展示状态、通过率、延迟、费用、断言类型与失败原因、评审得分、回复指纹是否变化和基线对比等评测信息，不展示原始模型回复；导出的 Markdown、HTML、JSON 和 JUnit 报告同样不包含原始回复。密钥检查只显示端点所需环境变量是否已设置，不读取或展示密钥值。

## Linux 桌面界面中文空白怎么办

这是 Tk 没有 Xft/fontconfig 支持导致的：部分 uv 托管的独立 CPython 3.11 自带 no-xft 的 Tk 9，只暴露核心字体 `fixed`，无法加载中文。`v0.9.2` 起 `--check-runtime`、`--self-test` 与 GUI 启动会直接报告该问题，而不是显示空白中文界面。解决办法：Debian/Ubuntu 安装 `sudo apt install python3-tk libtk8.6 fonts-noto-cjk`，然后用系统 Python 重建环境（`uv venv --python /usr/bin/python3.11` 后重新安装）；或直接使用 Release 中的 Linux GUI 归档，它已打包带 Xft 的系统 Tk 8.6。仅补装中文字体无法修复 no-xft 的 Tk。

## 图形界面启动失败怎么排查

先用 `--check-runtime` 检查 Tk 图形环境，再用 `--self-test` 执行本机回环端点自检。启动失败时会写入诊断日志：Windows 为 `%LOCALAPPDATA%\promptbarrier\startup-error.log`，Linux 与 macOS 为 `$XDG_STATE_HOME/promptbarrier/startup-error.log`（未设置时使用 `~/.local/state/promptbarrier/startup-error.log`）。在 Linux 上通过 PyPI 使用图形界面时，系统 Python 需安装 Tk 支持（例如 Debian/Ubuntu 的 `python3-tk`、`libtk8.6` 与中文字体）；GitHub Release 的 GUI 归档已包含带 Xft 的 Tk 运行时。[桌面程序说明](binaries.md#桌面图形界面)

## CI 失败怎么排查

查看 Actions 的 Job Summary，按门禁退出码定位问题。[Action 报告和检查结果](github-action.md#报告和检查结果)

| 退出码 | 结果 | 查看哪里 |
| --- | --- | --- |
| `0` | 门禁通过 | 有告警时查看门槛诊断 |
| `1` | 门槛触发 | 检查失败用例及触发的门槛 |
| `2` | 配置错误 | 检查配置路径、YAML 字段或基线文件 |
| `3` | 执行错误（含任一样本最终执行失败） | 检查出错样本的 HTTP 状态、超时或响应格式诊断 |

## 为什么看不到 PR 评论

Job Summary 随评测生成。同仓 PR 启用 `comment: "true"` 并提供 `pull-requests: write` 权限时，Action 会创建或更新报告评论。如果步骤日志提示评论发布失败，查看 Job Summary 并核对工作流令牌权限。fork PR 可用合成端点运行只读工作流，结果在 Job Summary 中查看。[Action 输入与权限](github-action.md#输入)
