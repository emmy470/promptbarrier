# 客服工单摘要示例

把客服对话转换成可交接的 JSON 工单，包含问题类别 `category`、已确认进展 `summary` 和下一步 `next_action`。四条对话均为合成数据。共用的系统提示词和 JSON Schema 定义在第一条用例中，其他用例通过 YAML 锚点引用。[提示词和用例](gate.yaml)

| 用例 | 检查内容 |
| --- | --- |
| `delivery-missing` | 已签收未收到的工单归为物流，并保留回访安排 |
| `refund-pending` | 识别退款场景并保留待审核状态 |
| `invoice-resend` | 识别发票场景，摘要与下一步均省略邮箱 |
| `missing-next-action` | 缺少处理安排时将下一步标为 `待确认` |

每条用例都校验三个字段的结构。示例门槛为通过率至少 75%，且带 `critical` 标签的退款和发票用例均须通过。

## 本机 mock

安装 uv 后，在克隆的仓库根目录运行一条命令。uv 会按锁文件准备 Python 3.11 环境和依赖。[uv 安装](https://docs.astral.sh/uv/getting-started/installation/)

<!-- docexec: timeout 180 -->
```shell
uv run --locked --python 3.11 python examples/support-summary/run_mock.py
```

预期结果为 `通过 4 | 失败 0 | 错误 0`，进程退出码为 `0`。脚本启动本机回环 HTTP 端点，用固定合成回复运行同一套 CLI 评测。mock 无需模型密钥，token 用量为固定示例值，单价设为零。可追加 `--format json` 查看结构化报告。[固定合成回复](mock-replies.json)

### 离线查看四条工单

在仓库根目录执行以下命令。第一条命令运行一次本机模拟评测，第二条命令从保存的 JSON 生成独立网页。打开 `support.html` 即可展开四条工单并查看断言和门禁结果。[离线报告](../../docs/gate-config.md#离线报告)

<!-- docexec: timeout 180 -->
```shell
uv run --locked --python 3.11 python examples/support-summary/run_mock.py --format json > support.json
uv run --locked --python 3.11 promptbarrier report --input support.json --format html --output support.html
```

## 真实模型

配置以 DeepSeek 的 `deepseek-flash` 为例。将自备 API 密钥设为环境变量 `PROMPTBARRIER_SUPPORT_API_KEY`，然后在仓库根目录运行。使用其他 OpenAI 兼容服务时，按服务商修改 `base_url` 和 `model`。[DeepSeek API 接入文档](https://api-docs.deepseek.com/zh-cn/)

<!-- docexec: skip; skip-reason "requires a paid model endpoint" -->
```shell
uv run --locked --python 3.11 promptbarrier run --config examples/support-summary/gate.yaml
```

报告反映端点当次的实际输出。确认结果后，可为该模型建立基线 `examples/support-summary/gate.baseline.json`。需要估算费用时，在端点中填写服务商的输入和输出千 token 单价。[门禁和费用字段](../../docs/gate-config.md#门槛)

<!-- docexec: skip; skip-reason "writes a live baseline after a paid model run" -->
```shell
uv run --locked --python 3.11 promptbarrier baseline update --config examples/support-summary/gate.yaml --reason "初始化客服摘要基线"
```
