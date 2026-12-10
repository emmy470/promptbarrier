# 从已有提示词到首次 CI 检查

示例目录包含两份合成提示词。`invoice.txt` 使用 `invoice_id`，`support/refund.md` 使用 `order_id` 和 `window_days`。

在已有 `prompts/` 的仓库根目录执行以下命令。

```shell
promptbarrier init --prompt-dir prompts --output gate.yaml
```

1. 在 `gate.yaml` 的 `endpoints` 填写可用的 OpenAI 兼容模型和基础地址。需要鉴权时，用 `api_key_env` 声明环境变量名。
2. 根据各条用例 `description` 中列出的变量，编辑 `input.messages`，例如用 `ORDER-DEMO-101` 和 `7` 替换退款提示词中的两个占位符。
3. 为每条用例填写 `assert`，例如用 `contains` 检查回复是否包含 `7 天`。提交前先用 `run` 检查用例，再建立基线并将两份文件纳入 CI。[GitHub Action 接入](../../docs/github-action.md)

```shell
promptbarrier run --config gate.yaml
promptbarrier baseline update --config gate.yaml --reason "建立首次 CI 基线"
```

## 本机复跑

在 PromptBarrier 源码仓库根目录运行以下命令。脚本在临时目录复制两份提示词，运行 `init`，补齐合成测试值和断言，再用本机 mock 端点生成基线、运行 CLI，并验证 Action 的 Job Summary 和退出码。

```shell
uv run --locked --python 3.11 python examples/init-from-prompts/run_mock.py
```

```text
已生成 2 条用例，基线已写入，CLI 通过 2/2 项，退出码 0。
首次 CI 检查通过，Action 退出码 0。
```

加上 `--executable PATH` 可用已下载的独立程序验证从生成用例到运行门禁的流程。[初始化规则](../../docs/gate-config.md#从已有提示词生成配置)
