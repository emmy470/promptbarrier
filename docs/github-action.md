# GitHub Action

用 `promptbarrier baseline update --config gate.yaml --reason "建立 CI 基线"` 生成基线，将 `gate.yaml`、被引用的提示词文件和基线文件提交到仓库。以下工作流固定使用 `v0.9.2`。若端点配置了 `api_key_env: MODEL_API_KEY`，在仓库的 Actions secrets 中提供同名密钥。接入前可先运行 `promptbarrier validate --config gate.yaml --require-baseline` 离线检查配置、密钥状态与基线。[配置与基线](gate-config.md) · [单用例多断言](gate-config.md#单用例多断言) · [重复采样与 flaky 门禁](gate-config.md#重复采样与-flaky-门禁) · [GitHub Marketplace](https://github.com/marketplace/actions/promptbarrier)

```yaml
name: Prompt regression
on: pull_request

permissions:
  contents: read
  pull-requests: write

concurrency:
  group: promptbarrier-${{ github.event.pull_request.number }}
  cancel-in-progress: true

jobs:
  gate:
    if: github.event.pull_request.head.repo.full_name == github.repository
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6
        with:
          persist-credentials: false
      - id: gate
        uses: emmy470/promptbarrier@v0.9.2
        with:
          config: gate.yaml
          comment: "true"
          require_baseline: "true"
        env:
          MODEL_API_KEY: ${{ secrets.MODEL_API_KEY }}
```

## 输入

| 输入 | 默认值 | 用途 |
| --- | --- | --- |
| `config` | `gate.yaml` | 配置路径，相对被检出的仓库。基线路径相对配置所在目录解析 |
| `endpoints` | 空字符串 | 评测全部端点。可传入非空 JSON 字符串数组，如 `'["candidate", "reference"]'`，通过率、费用与延迟只比较所选端点。模型评审仍可引用配置中的评审端点 |
| `require_baseline` | `"true"` | 要求基线文件存在并能通过校验。`"false"` 允许在缺少基线时按绝对阈值运行 |
| `comment` | `"true"` | 用当前工作流的令牌创建或更新同仓 PR 的一条报告评论，需 `pull-requests: write` |

示例只给同仓 PR 的评测传入模型密钥。对于 fork PR，可用合成端点和只读权限运行并查看 Job Summary。只需摘要时设 `comment: "false"`。如果评论接口返回权限错误，Action 会记录告警并按评测结果退出。

## 报告和检查结果

Action 只运行一次评测。Job Summary 与 PR 评论展示同一份 Markdown，包含逐用例状态与诊断、多断言逐条明细、加权通过率、样本通过数与 `flaky` 诊断、P95 延迟、费用和基线差值。重跑同一 PR 时更新原评论。较长的报告在两个位置都显示同一份预览，完整内容通过 `report-path` 取得。重复采样与多断言由 `gate.yaml` 的 `assert`、`samples` 与 `min_sample_pass_rate` 配置控制，不需要额外 Action 输入。[报告内容](gate-config.md#报告格式)

Action 先写报告，再返回 `exit-code`。`0` 为通过，`1` 为门禁阻断，`2` 为配置错误，`3` 为执行错误（含任一样本最终执行失败）。同一作业中的后续步骤可读取三个文件的绝对路径。

| 输出 | 文件 | 用途 |
| --- | --- | --- |
| `report-path` | `report.md` | 完整 Markdown，包含超出摘要预览的行 |
| `json-path` | `report.json` | 本次评测的结构化结果，可用 `promptbarrier report --input report.json` 离线转换 |
| `html-path` | `report.html` | 可直接用浏览器打开的独立报告 |

在上文的 `id: gate` 步骤之后加上以下步骤，即可在门禁阻断时也保留报告供下载。

```yaml
      - name: Save evaluation reports
        if: always() && steps.gate.outputs.report-path != ''
        uses: actions/upload-artifact@v7
        with:
          name: promptbarrier-reports
          path: |
            ${{ steps.gate.outputs.report-path }}
            ${{ steps.gate.outputs.json-path }}
            ${{ steps.gate.outputs.html-path }}
```

[CI 失败排查](faq.md#ci-失败怎么排查) · [PR 评论排查](faq.md#为什么看不到-pr-评论)
