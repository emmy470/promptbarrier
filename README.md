<p align="center">
  <img src="./assets/logo.svg" width="112" alt="promptcanon Logo">
</p>

# promptcanon · 提示词与智能体回归门禁

**给提示词和智能体写回归测试。**

v0.1 的目标是用一份 YAML 定义用例，把输出质量、费用和延迟纳入 GitHub PR 门禁。当前开发版可通过 `run` 并发评测 OpenAI 兼容端点，支持文本、JSON Schema 和可选的模型评审断言，并按端点比较基线与检查阈值。

[![CI](https://github.com/emmy470/promptcanon/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/emmy470/promptcanon/actions/workflows/ci.yml?query=branch%3Amain)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![License MIT](https://img.shields.io/badge/License-MIT-20765C.svg)](LICENSE)

## 安装

### 下载独立程序

从 GitHub Releases 下载对应平台的归档。解压后在终端执行 `promptcanon`，运行环境已打包在可执行文件中。[下载 v0.1.0](https://github.com/emmy470/promptcanon/releases/tag/v0.1.0) · [平台与校验方法](docs/binaries.md)

### 从源码安装

准备 Python 3.11 和 uv，从源码安装开发版。[uv 安装文档](https://docs.astral.sh/uv/)

```shell
git clone https://github.com/emmy470/promptcanon.git
cd promptcanon
uv sync --locked --python 3.11 --extra dev
```

## 快速开始

安装 uv 后，在克隆的仓库根目录运行客服摘要示例。mock 模式使用合成工单和本机端点，无需模型密钥。[示例说明](examples/support-summary/README.md)

```shell
uv run --locked --python 3.11 python examples/support-summary/run_mock.py
```

```shell
uv run --locked promptcanon --help
uv run --locked promptcanon --version
```

在配置声明的本地 OpenAI 兼容端点启动后，执行示例中的用例。[合成配置](examples/gate.yaml) · [运行说明](docs/gate-config.md#运行)

```shell
uv run --locked promptcanon run --config examples/gate.yaml
```

`run` 返回 `0` 表示门禁通过，`1` 表示门禁失败，`2` 表示配置错误，`3` 表示执行错误。通过率、费用和延迟门槛由 `gate.yaml` 声明。[门禁规则](docs/gate-config.md#门槛)

默认使用 Rich 终端报告。`--format` 也支持 `markdown`、`json` 和 `junit`。[报告格式](docs/gate-config.md#报告格式)

```shell
uv run --locked promptcanon run --config examples/gate.yaml --format markdown
```

确认评测变化后，重新评测全量用例并记录更新原因。[更新基线](docs/gate-config.md#更新基线)

```shell
uv run --locked promptcanon baseline update --config examples/gate.yaml --reason "初始化演示基线"
```

两条合成用例均通过时，命令会显示基线文件路径和 `评测 2 项 | 通过 2 | 失败 0`。

## 适用场景

- 改动 Prompt 后，检查输出的文本或 JSON 结构是否仍满足约定。
- 切换模型前，用同一批用例比较通过率、费用和延迟。
- 在 PR 中定位回归用例，并为有意变更记录基线更新原因。

## 命令速查

| 命令 | 用途 |
| --- | --- |
| `promptcanon --help` | 查看 CLI 帮助 |
| `promptcanon --version` | 查看已安装版本 |
| `python -m promptcanon --help` | 在已安装的 Python 环境中查看帮助 |
| `promptcanon run --config FILE` | 执行用例、对比基线和检查门禁，支持 `--endpoint`、`--tag`、`--concurrency`、`--format` |
| `promptcanon baseline update --config FILE --reason TEXT` | 完整评测并写入基线，两个参数均可省略 |
| `promptcanon compare --base FILE --head FILE` | 离线对比两份基线，输出端点和用例差异 JSON |

## 配置契约

`gate.yaml` 声明评测用例、模型端点、断言、门禁阈值和基线路径。安装开发版后，在项目目录中可用 Python 加载合成配置。

```python
from promptcanon.config import load_config

config = load_config("examples/gate.yaml")
print(len(config.endpoints), len(config.cases))  # 1 2
```

配置错误会指出字段路径，例如 `cases[0].input.messages`。[合成配置](examples/gate.yaml) · [字段说明](docs/gate-config.md)

## CI 集成

在工作流中使用 `emmy470/promptcanon@v0.1.0`，将 `gate.yaml` 的评测报告写入 Job Summary 和同仓 PR 的评论。报告展示失败用例、端点基线差值、费用与延迟，检查结果由门禁退出码决定。[接入示例与权限](docs/github-action.md)

本仓库的 CI 在 Python 3.11 上执行 lint、格式检查、类型检查、测试覆盖率和 wheel 安装冒烟。[CI 配置](.github/workflows/ci.yml)

## 项目自测

```shell
uv run --locked --extra dev pytest --cov=promptcanon
```

## 与 Python 测试框架的分工

`pytest` 负责本项目的代码测试。`promptcanon` 的评测契约面向 Prompt 和模型行为，用端点基线记录通过率、费用和延迟。

## 常见问题

**查看帮助需要模型密钥吗？** 帮助、版本与自测命令均在本机运行。

**评测费用如何计算？** 按被测端点的输入与输出 token 单价估算，报告以美元显示。费用数据缺失时，已配置的费用门禁会给出告警。[计费与基线](docs/gate-config.md#基线文件)

## 路线图

- [x] Python 包、CLI 入口与 CI 骨架
- [x] `gate.yaml` v1 契约与配置校验
- [x] OpenAI 兼容端点适配及模拟 HTTP 测试
- [x] 异步并发执行、重试和超时分类
- [x] `exact`、`contains`、`not_contains` 和 `regex` 文本断言
- [x] JSON Schema 断言、可选模型评审和 `run` 命令
- [x] 基线指纹、读取和原子写入
- [x] 基线对比与质量、成本、延迟门禁
- [x] 基线更新命令与原因记录
- [x] Rich 终端、Markdown、JSON 和 JUnit 报告
- [x] GitHub Action 与 PR 摘要
- [x] GitHub Release 与多平台独立程序
- [x] 可运行的客服摘要示例与 mock 模式
- [ ] 发布文档

## 许可与贡献

项目采用 MIT。开发与验证命令见贡献指南，各版本的变更见 CHANGELOG。[许可证](LICENSE) · [贡献指南](CONTRIBUTING.md) · [CHANGELOG](CHANGELOG.md)

## 作者与致谢

GitHub：[https://github.com/emmy470](https://github.com/emmy470) ｜ Gitee：[https://gitee.com/KingSleyF](https://gitee.com/KingSleyF)
