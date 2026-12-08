# `gate.yaml` v1 配置契约

用 Python 加载仓库中的合成配置。配置检查在本地完成，读取的是文件中的端点声明和环境变量名称。

```python
from promptcanon.config import ConfigError, load_config

try:
    config = load_config("examples/gate.yaml")
    print(len(config.endpoints), len(config.cases))  # 1 2
except ConfigError as error:
    print(error)
```

`load_config()` 默认读取当前目录的 `gate.yaml`，支持 UTF-8 文件及可选的 BOM。字段错误使用 `cases[0].assert.value` 这样的路径，列表索引从 0 开始。YAML 格式错误和重复键报告行、列。[合成配置](../examples/gate.yaml)

## 顶层字段

| 字段 | 约束与默认值 |
| --- | --- |
| `version` | 必填，整数 `1` |
| `defaults` | 可省略。默认 `timeout_s: 30`、`temperature: 0`、`max_tokens: 1024`、`concurrency: 8` |
| `endpoints` | 至少一个端点，`name` 唯一 |
| `cases` | 至少一个用例，`id` 唯一 |
| `thresholds` | 可省略，各数值门槛默认未设置，`fail_on_critical_tag` 默认 `false` |
| `baseline` | 可省略。填写基线路径时，加载配置会保留路径文本 |

超时单位为秒，必须为正数。`temperature` 范围为 `[0, 2]`，`max_tokens` 和 `concurrency` 必须为正整数。配置字段按 YAML 类型检查，字符串形式的数值和布尔值会报错。

## 端点与用例

- 端点填写 `name`、`provider: openai-compatible`、`base_url` 和 `model`。基础地址使用 HTTP 或 HTTPS，凭据由 `api_key_env` 声明的环境变量提供。无需认证的端点可省略 `api_key_env`，也可填 `null` 或 `""`。
- `price_per_1k_input` 和 `price_per_1k_output` 可各自省略，填写时使用非负数，单位为 USD / 千 token。
- 每条用例填写 `id`、非空的 `input.messages` 列表，以及一个 `assert`。消息包含角色与文本，支持 `system`、`user`、`assistant`，文本保留原有空白和换行。
- `description` 和 `tags` 可省略。`weight` 为正整数，默认 `1`。`expect` 默认为 `pass`，设为 `fail` 表示断言预期判为失败。

### OpenAI 兼容文本请求

适配器在 `base_url` 的现有路径后追加 `/chat/completions`，发送 `stream: false` 的文本请求。请求使用端点的 `model`、用例的 `messages`，以及 `defaults` 中的 `temperature`、`max_tokens` 和 `timeout_s`。端点声明 `api_key_env` 时，从该环境变量读取 Bearer 凭据。

适配器返回首条 `choices[0].message.content` 的原始文本，并解析 `usage.prompt_tokens` 和 `usage.completion_tokens`。缺少用量数据时，对应计数为 `None`。HTTP 错误提供状态码和服务端返回的 `Retry-After`，网络故障、超时和响应格式错误分别报告。[模拟 HTTP 测试](../tests/test_providers.py)

### 异步执行

Python 调用方将已打开的 `httpx.AsyncClient` 和加载后的配置传给 `promptcanon.runner.executor.execute(client, config)`。执行器向每个端点发送每条用例，结果按端点与用例在配置中的顺序返回。

- `defaults.concurrency` 限制同一次执行的在途请求数，由所有端点共享。`defaults.timeout_s` 约束每次请求，退避等待期间释放并发名额。
- 超时、传输失败、HTTP 408、429 和 5xx 最多重试两次，默认依次等待 0.5 秒和 1 秒。有效的 `Retry-After` 可延长等待，支持秒数和 HTTP 日期。服务端要求等待超过 30 秒时，当前组合返回 HTTP 错误。
- 每个组合返回 `ok` 或 `error`，附尝试次数和 `latency_ms`。每次取得并发名额后开始计时，结果累计各次请求的耗时。成功结果含回复和可用的 token 用量，失败结果区分配置、HTTP、传输、超时和响应格式错误。[执行器测试](../tests/test_executor.py)

## 断言

| `assert.type` | 参数 |
| --- | --- |
| `exact` | `value` 为字符串，回复全文与其完全一致时通过 |
| `contains` | `value` 为字符串，回复包含该字面子串时通过 |
| `not_contains` | `value` 为字符串，在回复中找不到该字面子串时通过 |
| `regex` | `value` 为可编译的 Python 正则表达式，`re.search` 在回复中找到匹配时通过 |
| `json_schema` | `json_schema` 取对象或布尔值。默认草案为 2020-12，也可用 `$schema` 声明 `jsonschema` 支持的草案 |
| `llm_judge` | `endpoint` 引用已声明的端点名，`rubric` 为评审标准，`min_score` 为 `[0, 1]` 范围内的数值 |

文本断言使用回复原文。默认区分大小写，空格、换行与 Unicode 字符的具体写法均参与匹配。`value` 为空字符串时，`exact` 仅匹配空回复，`contains` 总是通过，`not_contains` 总是失败，`regex` 匹配零宽位置。

Python 调用方可将已校验的 `TextAssertion` 和 `completion.text` 传给 `promptcanon.assertions.evaluate_text(assertion, output)`。`result.passed` 表示规则是否满足，失败时 `result.reason` 提供原因。`expect` 声明用例预期的断言结果。[断言测试](../tests/test_assertions.py)

## 门槛

| 字段 | 范围与单位 |
| --- | --- |
| `min_pass_rate` | `[0, 1]` 比例 |
| `max_case_cost_usd` | 非负数，美元 |
| `max_total_cost_increase_pct` | 非负数，百分数。`20` 表示 20% |
| `max_p95_latency_ms` | 正数，毫秒 |
| `fail_on_critical_tag` | 布尔值。启用时，带 `critical` 标签的用例失败将直接阻断 |

门禁执行阶段约定退出码 `0` 表示通过，`1` 表示门禁失败，`2` 表示配置错误，`3` 表示执行错误。
