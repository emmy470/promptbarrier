# 退款流程多步回归

合成 Agent 先查 `DEMO-101` 的订单，再根据购买渠道查退款政策。`gate.yaml` 声明两个工具的参数结构、固定 mock 结果，以及两次调用的预期顺序与完整参数。示例用本机回环地址模拟模型端点，运行时无需模型密钥。

在仓库根目录执行以下命令。

```shell
uv run --locked --python 3.11 python examples/agent-tools/run_mock.py
```

| `--scenario` | 实际行为 | 退出码 | 报告 |
| --- | --- | ---: | --- |
| `correct`（默认） | 按顺序传入正确参数 | `0` | 通过 |
| `missing` | 查询订单后直接答复 | `1` | 缺少第 2 次 `lookup_policy` 调用 |
| `wrong-order` | 先查退款政策，再查订单 | `1` | 第 1 次调用期望 `lookup_order`，实际 `lookup_policy` |
| `changed-arguments` | 第二次查询选择门店渠道 | `1` | 第 2 次 `lookup_policy` 调用的参数与预期不同 |

用 JUnit 查看参数变化触发的失败节点。

```shell
uv run --locked --python 3.11 python examples/agent-tools/run_mock.py --scenario changed-arguments --format junit
```

加上 `--executable PATH` 可使用已下载的独立程序执行同一检查。接入自有模型时，把 `gate.yaml` 的端点替换成支持 Chat Completions 函数调用的模型，保留合成工具结果，并运行 `promptbarrier run --config gate.yaml`。[多步用例配置](../../docs/gate-config.md#agent-多步用例)
