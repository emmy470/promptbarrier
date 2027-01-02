# `gate.yaml` v1 配置契约

用 Python 加载仓库中的合成配置。配置检查在本地完成，读取的是文件中的端点声明和环境变量名称。

```python
from promptbarrier.config import ConfigError, load_config

try:
    config = load_config("examples/gate.yaml")
    print(len(config.endpoints), len(config.cases))  # 1 2
except ConfigError as error:
    print(error)
```

`load_config()` 默认读取当前目录的 `gate.yaml`，支持 UTF-8 文件及可选的 BOM。字段错误使用 `cases[0].assert.value` 或 `cases[0].assert[1].value` 这样的路径，列表索引从 0 开始。YAML 格式错误和重复键报告行、列。[合成配置](../examples/gate.yaml)

## 从已有提示词生成配置

`promptbarrier init` 默认从 `prompts/` 生成 `gate.yaml`。使用 `--prompt-dir DIR` 和 `--output FILE` 可指定路径。命令保留已有的输出文件，输出路径的父目录须存在。

扫描递归进入子目录，读取非空的 UTF-8 `.md`、`.txt` 和 `.prompt` 文件，支持 BOM 及大写扩展名，并跳过扫描目录内的符号链接与 Windows 目录联接。每个文件按相对路径排序并生成一条用例，路径含扩展名并用 `/` 分隔，作为用例 ID。默认把原文复制到 `input.messages[0].content`，生成不依赖外部文件的内联快照。

追加 `--file-references` 后，消息改为引用源文件。输出配置目录必须是提示词目录本身或其祖先目录，使每条引用都能保持在配置目录内。路径使用 `/` 分隔并相对配置文件。

```shell
promptbarrier init --file-references --prompt-dir prompts --output gate.yaml
```

简单占位符 `{{ name }}` 的名称可以使用 ASCII 字母、数字和下划线，首字符为字母或下划线。变量去重后按首次出现的顺序写入 `description`。以 `\{{` 开头的文本及复杂模板表达式保留原文。请在生成的消息中填写测试值，并设置模型端点和每条 `assert`。骨架中的 `model` 和 `assert.value` 为 `null`，配置校验会在向端点发送请求前指出待填字段。[完整接入示例](../examples/init-from-prompts/README.md)

### 离线配置预检

运行 `promptbarrier validate --config gate.yaml` 可在不发起模型请求、不写入基线的情况下检查配置。追加 `--require-baseline` 可在缺少基线文件时按配置错误处理，追加 `--format json` 可取得结构化诊断。合法配置或仅告警返回退出码 `0`，配置错误、缺少必需环境变量或损坏基线返回 `2`。

校验覆盖 YAML 格式与重复键、字段和断言配置、`content_file` 引用与路径安全、环境变量状态（仅端点、变量名与 `configured` / `missing` / `invalid`，不回显值）、基线存在性/格式/用例指纹，以及启用 `max_case_cost_usd` 或 `max_total_cost_increase_pct` 但缺少单价时的告警。

### 桌面端新建评测项目

桌面界面点击「新建评测项目…」或按 `Ctrl+N`，读取单个 `.md`、`.txt` 或 `.prompt` 提示词并识别简单 `{{ variable }}` 变量。填写端点 `base_url`、`model`、可选的 `api_key_env`（仅环境变量名）、变量测试值与 `contains` 预期文本后，程序先通过 `GateConfig` 结构预检，再另存为 v1 配置。提示词以渲染后的内联快照保存，已有输出文件不会被覆盖。密钥环境变量尚未设置时仍可保存配置，创建完成后主窗口自动载入配置并刷新端点与标签选项。

## 顶层字段

| 字段 | 约束与默认值 |
| --- | --- |
| `version` | 必填，整数 `1` |
| `defaults` | 可省略。默认 `timeout_s: 30`、`temperature: 0`、`max_tokens: 1024`、`concurrency: 8`、`samples: 1` |
| `endpoints` | 至少一个端点，`name` 唯一 |
| `cases` | 至少一个用例，`id` 唯一 |
| `thresholds` | 可省略，各数值门槛默认未设置，`min_sample_pass_rate` 默认 `1.0`，`fail_on_critical_tag` 默认 `false` |
| `baseline` | 可省略，默认使用 YAML 同目录的 `gate.baseline.json`。`run` 和 `baseline update` 均以 YAML 所在目录解析相对路径，也支持绝对路径 |

超时单位为秒，必须为正数。`temperature` 范围为 `[0, 2]`，`max_tokens`、`concurrency` 和 `samples` 必须为正整数。配置字段按 YAML 类型检查，字符串形式的数值和布尔值会报错。

## 端点与用例

- 端点填写 `name`、`provider: openai-compatible`、`base_url` 和 `model`。基础地址使用 HTTP 或 HTTPS，凭据由 `api_key_env` 声明的环境变量提供。无需认证的端点可省略 `api_key_env`，也可填 `null` 或 `""`。
- `price_per_1k_input` 和 `price_per_1k_output` 可各自省略，填写时使用非负数，单位为 USD / 千 token。
- 每条用例填写 `id`、非空的 `input.messages` 列表，以及一个 `assert`。`assert` 可以是单个断言对象或非空断言列表，列表中的断言按配置顺序全部执行，全部通过才判定通过。消息包含角色和 `content` 或 `content_file` 之一，支持 `system`、`user`、`assistant`，文本保留原有空白和换行。
- `description`、`tags` 和 `samples` 可省略。`weight` 为正整数，默认 `1`。`samples` 为正整数，覆盖 `defaults.samples`。`expect` 默认为 `pass`，可设为 `fail` 来验证断言失败的情形。单次采样的断言结果与 `expect` 一致时该样本通过。

### 提示词源文件引用

`content` 与 `content_file` 在每条消息中必须且只能填写一个。文件路径相对 `gate.yaml` 所在目录解析，不依赖命令的当前工作目录。

```yaml
- role: system
  content_file: prompts/support-system.md
- role: user
  content: 合成工单 DEMO-2048：退款已到账。
```

- 只接受配置目录内的相对路径。绝对路径、使用反斜杠的路径、包含 `..` 的路径、符号链接、Windows 目录联接和非普通文件会被拒绝。
- 文件扩展名仅支持 `.md`、`.txt` 和 `.prompt`，大小写不敏感。文件须使用 UTF-8，可带 BOM。内容按原样进入消息，保留空格和换行。
- `load_config()` 在加载时读取文件并填入消息的 `content`。发送给 OpenAI 兼容端点的请求不包含 `content_file` 字段。
- 源文件的实际文本和 `content_file` 路径都参与 `cases_digest`。只改源文件而不改路径，也会使指纹变化并触发基线告警。
- 既有只使用 `content` 的配置保持原有 v1 摘要。新增字段的默认值不会改变已有基线指纹。[合成示例](../examples/file-references/README.md)

修改被引用文件后先运行 `promptbarrier run` 检查行为，再用 `promptbarrier baseline update` 接受新指纹和输出基线。基线告警本身不阻断门禁，是否阻断仍由断言和阈值决定。

### OpenAI 兼容文本请求

适配器在 `base_url` 的现有路径后追加 `/chat/completions`，发送 `stream: false` 的文本请求。请求使用端点的 `model`、用例的 `messages`，以及 `defaults` 中的 `temperature`、`max_tokens` 和 `timeout_s`。端点声明 `api_key_env` 时，从该环境变量读取 Bearer 凭据。

适配器返回首条 `choices[0].message.content` 的原始文本，并解析 `usage.prompt_tokens` 和 `usage.completion_tokens`。缺少用量数据时，对应计数为 `None`。HTTP 错误提供状态码和服务端返回的 `Retry-After`，网络故障、超时和响应格式错误分别报告。[模拟 HTTP 测试](../tests/test_providers.py)

### Agent 多步用例

在支持 Chat Completions 函数调用的端点上，为用例填写 `input.agent.tools`。工具名使用 1 至 64 个 ASCII 字母、数字、下划线或短横线。每个工具包含必填的 JSON 兼容值 `result`、可选的 `description` 和可选的对象参数 Schema `parameters`。默认参数 Schema 为 `{type: object}`。

每轮请求携带工具定义。模型返回 `tool_calls` 时，执行器按数组顺序记录调用，把对应的 `result` 编码为 JSON 文本，作为 `tool` 消息传回同一端点。工具结果固定在配置中，参数由 `tool_sequence` 断言检查。收到文本且本轮没有工具调用时，流程结束。

`max_rounds` 为正整数，默认为 `4`，限制可处理的工具调用轮数。同一轮可包含多个调用。到达上限后允许一次请求取得最终文本。未知工具、同轮重复调用 ID、无效 JSON 对象参数或超出轮数上限均记为执行错误。`max_tokens` 对每个模型请求生效。用量按成功尝试的各轮请求相加，某一轮缺少对应计数时，该项总量为未知。[完整合成示例](../examples/agent-tools/README.md)

### 异步执行

Python 调用方将已打开的 `httpx.AsyncClient` 和加载后的配置传给 `promptbarrier.runner.executor.execute(client, config)`。执行器向每个端点发送每条用例的全部样本，结果按端点、用例和样本在配置中的顺序返回。

- `defaults.concurrency` 限制同时运行的请求数，由所有端点、用例和采样共享。每条端点与用例组合按 `defaults.samples` 或 `cases[].samples` 展开为多个业务采样。`defaults.timeout_s` 约束每次尝试，Agent 用例的一次尝试涵盖整段多轮对话。退避等待期间释放并发名额。
- 超时、传输失败、HTTP 408、429 和 5xx 按每次业务采样独立重试，最多重试两次，默认依次等待 0.5 秒和 1 秒。重试从用例的初始消息开始。有效的 `Retry-After` 可延长等待，支持秒数和 HTTP 日期。服务端要求等待超过 30 秒时，该样本返回 HTTP 错误。
- 每次请求返回 `ok` 或 `error`，附样本编号、尝试次数和 `latency_ms`。每次取得并发名额后开始计时，结果累计各次尝试的耗时。成功结果含回复和可用的 token 用量，失败结果区分配置、HTTP、传输、超时和响应格式错误。评测层按端点与用例聚合样本状态、通过样本数及失败诊断。[执行器测试](../tests/test_executor.py)

### 重复采样与 flaky 门禁

在 `defaults.samples` 设置默认业务采样次数，默认 `1`。在用例上设置 `samples` 可覆盖全局值。每条 `(endpoint, case)` 组合独立采样，所有样本共用 `defaults.concurrency` 并发上限。

```yaml
defaults:
  samples: 3
cases:
  - id: summary
    samples: 5
    # 其余用例字段省略
thresholds:
  min_sample_pass_rate: 0.67
  fail_on_critical_tag: true
```

聚合状态按单个端点与用例组合的全部样本计算：

| 样本结果 | 聚合状态 | 说明 |
| --- | --- | --- |
| 全部通过 | `pass` | 所有样本的断言结果与 `expect` 一致 |
| 部分通过、部分断言失败 | `flaky` | 样本间断言结果不一致 |
| 全部断言失败 | `fail` | 每个样本的断言结果均与 `expect` 相反 |
| 任一样本最终执行失败 | `error` | 配置错误优先返回退出码 `2`，其他执行错误返回 `3` |

普通 `flaky` 用例由 `thresholds.min_sample_pass_rate`（默认 `1.0`）控制是否放行。该阈值范围为 `[0, 1]`。样本通过率先按精确比例比较。当阈值小于 `1` 且最多两位小数时，按两位小数四舍五入的通过率也视为达到阈值。因此 `2/3` 满足 `0.67`，但 `2/3` 不满足 `0.68`，`998/1000` 不满足 `0.999`。

带 `critical` 标签的用例不适用 `min_sample_pass_rate` 的比例容差，要求全部样本通过。启用 `thresholds.fail_on_critical_tag` 后，`critical` 用例出现 `flaky` 或 `fail` 时直接触发 `fail_on_critical_tag` 阻断。未启用时，该用例按未通过计入端点加权通过率。

终端、Markdown、HTML、JSON、JUnit 和 GitHub Action 报告均展示采样数、通过样本数、`flaky` 状态与失败样本诊断。token 用量和估算费用累计全部样本，端点 P95 使用全部样本延迟，单用例耗时取样本均值。多样本基线另存 `sample_count`、`passed_samples` 与逐样本摘要，聚合 `output_digest` 按样本顺序计算。

## 断言

### 单用例多断言

`cases[].assert` 兼容原有单个断言对象，也接受非空断言列表。列表中的断言按配置顺序执行，全部通过时该样本通过；某条断言失败或出错不会阻止后续断言继续执行。断言列表只支持 `expect: pass`，同一用例最多配置一个 `llm_judge`。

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

每个断言结果保留从 `1` 开始的编号、类型、`pass` / `fail` / `error` 状态、失败原因和评审得分。多条断言失败时，用例说明按配置顺序汇总为 `断言 N（类型）：原因`。部分断言出现配置或评审错误时，配置错误优先返回退出码 `2`，其他执行错误优先返回 `3`，其他已执行断言的结果仍保留。单个断言对象继续支持原有 `expect: fail`；列表即使只有一个元素也只支持 `expect: pass`。

| `assert.type` | 参数 |
| --- | --- |
| `exact` | `value` 为字符串，回复全文与其完全一致时通过 |
| `contains` | `value` 为字符串，回复包含该字面子串时通过 |
| `not_contains` | `value` 为字符串，在回复中找不到该字面子串时通过 |
| `regex` | `value` 为可编译的 Python 正则表达式，`re.search` 在回复中找到匹配时通过 |
| `not_regex` | `value` 为可编译的 Python 正则表达式，`re.search` 在回复中找不到匹配时通过 |
| `json_schema` | `json_schema` 取对象或布尔值。默认草案为 2020-12，也可用 `$schema` 声明 `jsonschema` 支持的草案 |
| `llm_judge` | `endpoint` 引用已声明的端点名，`rubric` 为评审标准，`min_score` 为 `[0, 1]` 范围内的数值 |
| `tool_sequence` | `value` 为按调用顺序排列的 `{name, arguments}` 列表，要求 `input.agent` 已声明 mock 工具 |

文本断言使用回复原文。默认区分大小写，空格、换行与 Unicode 字符的具体写法均参与匹配。`value` 为空字符串时，`exact` 仅匹配空回复，`contains` 总是通过，`not_contains` 总是失败，`regex` 匹配零宽位置。`not_regex` 与 `regex` 均使用 Python `re.search`，不要求整段回复匹配；`not_regex` 命中任意位置即失败，空表达式命中任意回复，因此总是失败。

Python 调用方可将已校验的 `TextAssertion` 和 `completion.text` 传给 `promptbarrier.assertions.evaluate_text(assertion, output)`。`result.passed` 表示规则是否满足，失败时 `result.reason` 提供原因。`expect` 声明用例预期的断言结果。[断言测试](../tests/test_assertions.py)

### JSON Schema

`json_schema` 先解析完整回复，再按配置的草案验证。回复可包含首尾空白，根值可以是对象、数组或标量。重复对象键、非有限数字和代码围栏会导致断言失败。结构校验失败时返回首个失败的 JSON 路径和约束关键字。`$ref` 在本地解析，无法解析时记为配置错误。[JSON Schema 测试](../tests/test_json_schema.py)

### 模型评审

用例显式声明 `type: llm_judge` 后，执行器会把用例消息、被测回复和 `rubric` 作为评审材料发送到 `assert.endpoint`。评审端点须返回形如 `{"score": 0.8}` 的 JSON 对象，得分在 `[0, 1]` 内且达到 `min_score` 时断言通过。评审请求沿用端点认证、并发、超时和重试规则，调用失败或评分格式有误时记为执行错误。[模型评审测试](../tests/test_llm_judge.py)

### 工具调用序列

`tool_sequence` 逐项核对工具名与完整 JSON 参数。对象键顺序无关，数组顺序、值类型和完整键集合参与比较。无参数填写 `arguments: {}`，预期没有工具调用时填写 `value: []`。失败报告指出首个分歧的调用位置、工具名及原因。报告中的参数变化以诊断文字表示。[正反例配置](../examples/agent-tools/gate.yaml)

## 桌面图形界面

运行 `promptbarrier gui --config gate.yaml` 可打开桌面评测工作台，也可从 Release 下载独立 GUI 程序。桌面界面读取与 CLI 相同的 `gate.yaml` 和 v1 基线，使用顶部标题与版本、左侧输入与筛选、右侧概览与结果、底部状态与操作栏的三区布局，支持选择配置文件、按端点和标签筛选、后台运行评测、查看门禁状态、加权通过率、P95 延迟、估算费用、状态分布、逐用例结果、逐断言明细、基线对比和门禁诊断。

- 点击「运行示例」可在本机回环端点体验正常 `4/4` → 合成邮箱泄露 `3/4` 阻断（`invoice-resend` 触发 `fail_on_critical_tag`）→ 恢复 `4/4`，示例不读写用户配置或基线。
- 点击「检查配置」复用 `validate` 的离线检查，结果显示在门禁诊断面板，不改变当前评测结果或基线。
- 点击「新建评测项目…」从单个提示词文件生成并载入 v1 配置，创建后可直接运行评测与更新基线。
- 端点与标签筛选只影响当前评测范围，规则与 CLI 的 `--endpoint`、`--tag` 一致。
- 更新基线时会要求填写非空原因，并全量评测所有端点和用例。存在配置错误或执行错误时保留原基线并拒绝写入。
- 最近一次评测可导出为 Markdown、HTML、JSON 或 JUnit，报告使用与 CLI 相同的结果和门禁判定。
- 界面和导出报告均不显示原始模型回复。密钥检查只提示端点声明的环境变量是否已设置，不读取或展示密钥值。
- 界面支持中文 / English 切换（快捷键入口与主要状态同步更新）；首次打开显示开始使用引导与空状态，首次评测或运行示例后收起。
- 运行评测、检查配置或更新基线时显示不确定进度、已用时间和「取消」按钮；取消后忽略后台任务结果并恢复空闲状态。快捷键：`F5` / `Ctrl+Enter` 运行，`Ctrl+O` 选择配置，`Ctrl+N` 新建项目，`Ctrl+E` 导出，运行中 `Esc` 取消。
- 门禁诊断表支持双击或回车跳转到对应用例与首个失败断言；关键操作按配置有效性、结果可用性、演示模式和忙碌状态启用或禁用，错误同时显示在底部提示条与对话框中。
- 颜色、间距、字体与 DPI 缩放由 `gui_theme.py` 统一提供（浅蓝背景 `#edf2f8`、白色面板 `#ffffff`、正文 `#172b44`、次要文字 `#475a71`、边框 `#c9d6e6`、强调 `#1558a7` 与 pass/fail/warn/error 语义色），样式契约由测试固定。
- 独立桌面入口支持 `--check-runtime` 和 `--self-test`；启动失败时写入诊断日志，路径见[桌面程序说明](binaries.md#桌面图形界面)。
- Linux 上需要带 Xft/fontconfig 的系统 Tk（`python3-tk`、`libtk8.6`）与中文字体；Tk 仅提供核心字体 `fixed` 时 `--check-runtime`、`--self-test` 与 GUI 启动会报出明确错误与修复指引。

## 运行

```shell
promptbarrier run --config gate.yaml --endpoint local-demo --tag critical --concurrency 4 --format json
```

在运行真实端点前，可先执行下方命令确认配置、密钥环境变量与基线状态。该命令不会向模型发送请求，也不会写入基线文件。

```shell
promptbarrier validate --config gate.yaml --require-baseline
```

无需任何模型密钥即可体验内置客服摘要演示，三个场景的门禁退出码依次为 `0 → 1 → 0`。

```shell
promptbarrier demo --format text
```

| 参数 | 行为 |
| --- | --- |
| `--config FILE` | 配置文件，默认为当前目录的 `gate.yaml` |
| `--endpoint NAME` | 选择被测端点，缺省时评测所有声明的端点。评审端点仍从完整配置解析 |
| `--tag TAG` | 只运行声明该标签的用例 |
| `--concurrency N` | 覆盖 `defaults.concurrency`，`N` 为正整数 |
| `--format` | `text`、`markdown`、`html`、`json` 或 `junit`，默认 `text` |
| `--save-last` | 额外保存当前评测的 JSON 到工作目录下的 `.promptbarrier/last.json`，默认关闭 |

退出码按优先级依次为配置错误 `2`、任一样本最终执行错误 `3`、门禁失败 `1`，其余为通过 `0`。运行未完成时，输出保留逐用例状态、样本与错误原因，并跳过汇总门禁。`--endpoint` 对比指定端点。`--tag` 只运行部分用例时，绝对阈值针对所选用例检查，基线对比保留逐用例差异并跳过汇总差值与总费用涨幅检查。用例指纹与删除告警仍以全量配置判定。

### 报告格式

| 格式 | 内容 |
| --- | --- |
| `text` | Rich 终端状态、逐用例诊断、多断言逐条明细、样本与 `flaky` 信息、端点汇总和门禁退出码 |
| `markdown` | 端点基线差值、逐用例结果（含通过样本数）；存在多断言时增加“逐断言结果”表格，列出样本、序号、类型、状态、得分和说明；另含门禁诊断表格 |
| `html` | 独立网页，内嵌样式与图标。展示门禁、端点汇总、基线变化、用例、样本与断言。未通过用例默认展开，可筛选并折叠详情 |
| `json` | `summary`、`results` 和 `gate`，包含用量、评审分数与结构化基线差异。单样本结果的 `assertions` 与多样本结果的 `samples[].assertions` 按顺序保存 `number`、`type`、`status`、`score`、`reason` 和 `error_kind`。多样本结果另含 `sample_count`、`passed_samples`、`sample_pass_rate` 和逐样本 `samples` |
| `junit` | 用例及阈值失败项，失败或错误的节点正文保留诊断；多断言用例在 `system-out` 中列出逐断言结果，运行时 `properties` 增加 `promptbarrier.assertions.total`、`promptbarrier.assertions.passed`、`promptbarrier.assertions.failed` 和 `promptbarrier.assertions.error` 计数；多样本用例另带样本计数属性和诊断，`properties` 记录逐用例统计、样本汇总和门禁退出码，`system-out` 提供汇总与告警 |

报告使用同一批评测结果和门禁判定。通过率差值按百分点显示，费用差值以美元显示。报告保留断言诊断和回复指纹等评测信息。已有 `evaluate()` 结果和 `evaluate_gate()` 判定时，可直接渲染五种格式。[报告一致性测试](../tests/test_report.py)

桌面图形界面复用同一批评测结果和门禁判定，可查看逐断言明细与基线对比，并导出 Markdown、HTML、JSON 或 JUnit。

```python
from promptbarrier.report import OutputFormat, render_results

reports = {
    output_format.value: render_results(results, output_format, gate=gate)
    for output_format in OutputFormat
}
```

### 离线报告

在执行 `run` 的目录中保存并查看评测结果。`run` 返回本次门禁退出码，即使阻断，也可以在下一条命令里查看诊断。

```shell
promptbarrier run --config gate.yaml --save-last
promptbarrier report --last --format md
promptbarrier report --last --format html --output report.html
```

`--save-last` 与 `run --format json` 使用同一份结果。生成评测结果后才替换缓存，包括门禁阻断和带逐用例执行错误的结果。若配置加载失败或缓存写入失败，命令返回 `2`，原缓存仍指向上一次成功保存的评测。多次运行共用工作目录时，最后完成保存的结果生效。需要保留多次评测时，可将各次 `run --format json` 重定向到不同的文件。

`report` 仅使用本地 JSON，可在没有配置、基线和模型密钥的机器上运行。它按已记录的门禁判定生成报告，模型请求和基线写入次数均为零。只想在本次评测中直接输出 HTML 时，可用 `promptbarrier run --format html > report.html`。

| 参数 | 行为 |
| --- | --- |
| `--last` | 默认读取当前工作目录下的 `.promptbarrier/last.json` |
| `--input FILE` | 读取指定的 UTF-8 JSON，与 `--last` 互斥。可用 `run --format json`、桌面导出的 JSON、Action 的 `json-path` 或 `demo --format json`。支持 v0.8.0 的普通评测和三场景演示文件 |
| `--format` | `md`（默认）或 `markdown` 输出 Markdown，`html` 输出可在浏览器中直接打开的独立网页 |
| `--output FILE`、`-o FILE` | 在已有目录中新建 UTF-8 文件。目标已存在时拒绝写入。省略时写入标准输出 |

转换成功返回 `0`，参数冲突、缺文件、JSON 解析或校验失败、输出失败均返回 `2`。CI 使用 `run` 或 Action 的 `exit-code` 判断门禁。演示报告按原顺序保留三个场景的 `0 → 1 → 0`。

缓存和导出的 JSON 包含端点名、用例 ID、断言诊断、耗时、用量以及可用的基线差值和回复指纹。promptbarrier 生成的报告省略密钥值与原始模型回复。将 `.promptbarrier/` 加入项目的 `.gitignore` 可让最近结果仅保存在本机。

## 基线文件

`build_baseline(config, results)` 将同一配置的完整评测结果生成 v1 基线。每个端点与用例组合需要一个非执行错误的聚合结果（`pass`、`fail` 或 `flaky`）。文件保存带时区的生成时间、用例指纹、端点汇总和逐用例结果。逐用例记录包含状态、耗时、token 数、费用估算及回复指纹。

- `cases_digest` 对规范化后的用例定义计算 SHA-256。用例按 ID 排序，标签去重排序，JSON 对象键统一排序。用例字段、消息顺序、文件引用路径、读取后的文本及文本中的空白和换行参与计算。显式填写 `cases[].samples` 会进入指纹。只使用内联 `content` 且未填写 `samples` 的既有配置保持原指纹。
- 单样本文本用例的 `output_digest` 对回复原文的 UTF-8 字节计算 SHA-256。Agent 用例将最终文本及按顺序记录的工具名、参数一并计算指纹。多样本用例先为每个样本计算指纹，再按样本顺序对有序摘要列表计算聚合 `output_digest`。指纹均使用 `sha256:` 加 64 位小写十六进制的格式。
- 端点通过率按用例权重计算。采样时，达到样本通过率规则的普通 `flaky` 用例按通过计入权重。`critical` 用例须全部样本通过。P95 取全部样本延迟升序排列后第 `ceil(0.95 × 样本数)` 的值，单样本时与按用例计算一致，单用例耗时取样本均值。费用按被测端点的累计输入和输出 token 与各自千 token 单价估算，单例和端点总额分别按原始估算四舍五入到 6 位小数。缺少任一用量或单价时，费用保留为 `null`。
- 默认单样本用例保留原有字段，不写入样本元数据。多样本用例额外保存 `sample_count`、`passed_samples` 和按样本顺序排列的 `samples` 列表，每项包含 `status`、`latency_ms` 和 `output_digest`。读取基线时会校验样本数量、通过样本数、聚合状态与聚合指纹的一致性。

`results` 可由 `promptbarrier.runner.evaluation.evaluate(client, config)` 取得。将基线写入指定路径后，可用同一模块读取并校验。

```python
from promptbarrier.baseline.store import build_baseline, load_baseline, write_baseline

baseline = build_baseline(config, results)
write_baseline("gate.baseline.json", baseline)
restored = load_baseline("gate.baseline.json")
```

写入使用目标目录中的独立临时文件，写完并同步后原子替换。`load_baseline()` 对缺失文件返回 `None`，文件读取失败、格式错误或字段不合法时抛出 `BaselineError`。[基线测试](../tests/test_baseline.py)

离线比较两份基线时，`compare` 按端点名和用例 ID 匹配，输出 JSON。结果包含增删与变更、端点汇总差值、逐用例状态与指标，以及回复指纹是否变化。`pass_rate_delta` 是比率的差值，`0.05` 表示上升 5 个百分点。成功生成差异返回 `0`，文件缺失或无效返回 `2`。

```shell
promptbarrier compare --base before.json --head after.json
```

## 更新基线

```shell
promptbarrier baseline update --config examples/gate.yaml --reason "调整订单摘要格式"
promptbarrier run --config examples/gate.yaml
```

`--config` 默认读取当前目录的 `gate.yaml`。提供 `--reason` 时，非空白文本会原样写入 v1 基线的 `reason` 字段。该字段可省略，既有 v1 基线可直接读取。

`baseline update` 评测所有端点和用例，写入完整结果中的通过、`flaky` 与失败状态。退出码 `0` 表示写入成功，之后的 `run` 会读取新基线并检查当前阈值。配置或文件错误返回 `2`，任一样本最终执行错误返回 `3`，原基线保留。目标文件已存在时，会在评测前校验其 v1 基线格式。[更新命令测试](../tests/test_baseline_update.py)

## 门槛

| 字段 | 范围与单位 |
| --- | --- |
| `min_pass_rate` | `[0, 1]` 比例，未填写时要求全部用例达到预期 |
| `min_sample_pass_rate` | `[0, 1]` 比例，默认 `1.0`，控制普通 `flaky` 用例是否放行 |
| `max_case_cost_usd` | 非负数，美元 |
| `max_total_cost_increase_pct` | 非负数，百分数。`20` 表示 20% |
| `max_p95_latency_ms` | 正数，毫秒 |
| `fail_on_critical_tag` | 布尔值，默认 `false`。启用时，带 `critical` 标签的用例失败或混合样本直接阻断 |

门禁按端点判定。普通用例失败计入加权通过率，达到通过率下限时允许部分普通用例失败。采样时，达到 `min_sample_pass_rate` 的普通 `flaky` 用例按通过计入加权通过率，未达到的按未通过处理。`critical` 用例不接受样本比例容差，启用 `fail_on_critical_tag` 时直接阻断。各数值恰好等于阈值时通过。

- 费用门槛使用基线格式的六位小数估算值。采样时先累计全部样本 token，再按端点单价估算单用例费用。总费用涨幅按 `(当前费用 − 基线费用) / 基线费用 × 100` 计算。费用从零到零的涨幅为 `0`。基线费用为零且当前费用为正时，触发任何已配置的涨幅上限。
- 缺少单价、用量或对应端点基线时，无法评估的费用门槛发出告警。初次运行缺少基线时仍检查绝对阈值。损坏的基线按配置错误处理。
- 删除用例时告警并提示在 PR 中说明。用例指纹改变时告警并提示通过 `baseline update` 更新基线。[门禁规则测试](../tests/test_diff.py)

[费用计算示例](faq.md#费用怎么估算) · [基线缺失时的 CLI 和 Action 行为](faq.md#基线缺失时会怎样)
