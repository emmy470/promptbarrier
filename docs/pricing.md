# 模型单价参考（估算用）

promptbarrier 不内置会过期的供应商价格表。每个端点的费用由 `gate.yaml` 里的
`price_per_1k_input` 和 `price_per_1k_output` 决定，单位固定为 **USD / 1,000 token**；
缺失任一单价时，相关费用保持 `null` 并给出告警。本页只提供公开参考快照，方便初次配置时换算，
实际扣费以服务商账单为准。

> 快照日期：2027-01-02。参考页面：[ModelDial 模型目录](https://modeldial.com/models)（官方 API
> 标价，USD / 1M token）与 [Coding Plan FYI](https://codingplan.fyi/models/)（订阅套餐与官方 API
> 单价对比，含人民币与峰谷档位）。价格和活动会变化，使用前请以供应商当前页面为准。

## 官方 API 标价快照（USD / 1M）

下表取 ModelDial 页面展示的**官方 API 标价**（输入 / 输出，USD / 百万 token）。不包含缓存读取、
“含思考实际价”、峰谷价或订阅套餐折算；这些口径不能直接与 `price_per_1k_*` 混用。

| 模型 | 输入（USD / 1M） | 输出（USD / 1M） | 换算为 `price_per_1k_input` / `price_per_1k_output` |
|---|---:|---:|---:|
| Claude Opus 5.6 | 4.00 | 20.00 | 0.004 / 0.020 |
| Claude Sonnet 5.6 | 2.00 | 10.00 | 0.002 / 0.010 |
| Claude Haiku 5.5 | 0.10 | 0.50 | 0.0001 / 0.0005 |
| GPT-6.3 Astra | 8.00 | 40.00 | 0.008 / 0.040 |
| Gemini 4 Neon | 3.00 | 15.00 | 0.003 / 0.015 |
| GLM-5.4 | 1.20 | 4.00 | 0.0012 / 0.004 |
| DeepSeek V4.1 Flash (1214) | 0.15 | 0.60 | 0.00015 / 0.0006 |
| Kimi K3.2 Flash | 0.30 | 1.20 | 0.0003 / 0.0012 |
| MiniMax M4 | 0.80 | 3.10 | 0.0008 / 0.0031 |
| Mistral 5 Flash | 0.21 | 0.60 | 0.00021 / 0.0006 |

换算公式：

```text
price_per_1k_input  = 输入单价（USD / 1M）÷ 1000
price_per_1k_output = 输出单价（USD / 1M）÷ 1000
```

配置示例（以 DeepSeek V4.1 Flash 1214 的官方标价为例）：

```yaml
version: 1
endpoints:
  - name: deepseek-flash
    provider: openai-compatible
    base_url: https://api.deepseek.com/v1
    model: deepseek-v4.1-flash-1214
    api_key_env: DEEPSEEK_API_KEY
    price_per_1k_input: 0.00015
    price_per_1k_output: 0.0006
```

## 不同计价口径要注意什么

- **人民币与峰谷价**：Coding Plan FYI 的模型页展示官方 API 人民币单价（例如 DeepSeek V4.1 Flash 1214
  页面标示峰时输入 ¥2、缓存读取 ¥0.04、输出 ¥8 / 百万 token），并比较各平台订阅套餐与 Credits
  抵扣。promptbarrier 的费用公式使用 USD，不要把人民币数值直接填入；如需使用人民币口径，先按
  自己的汇率折算，或在评测中只比较 token 与自定义估算。
- **缓存、思考与档位**：供应商的缓存命中价、思考/推理输出价、夜间或谷时折扣通常与标准输入/输出价
  不同。promptbarrier 只按回复 `usage` 的输入/输出 token 和两个固定单价估算，不自动拆分缓存或
  思考 token；需要更保守的门槛时为高成本档位单独配置端点或提高单价。
- **订阅套餐**：Coding Plan FYI 聚合的月付、额度包与平台限制不等同于按 token 计量；不能直接套用
  `max_case_cost_usd` 的按量费用公式。若团队使用订阅套餐，建议单独记录套餐月费，把 promptbarrier
  的费用只当作 API 口径参考。
- **估算不是账单**：多采样、模型评审、重试中的其他请求和分档计价都可能产生额外费用。对外报告和
  PR 评论中请继续标注为估算，并以服务商账单核对。

## 维护方式

1. 每次调整端点或供应商价格后，同步更新对应 `gate.yaml` 的 `price_per_1k_input`、
   `price_per_1k_output`，在提交信息或变更评审中记录价格来源和日期。
2. 定期核对 [ModelDial](https://modeldial.com/models) 与 [Coding Plan FYI](https://codingplan.fyi/models/)
   的公开标价；若页面口径改变，只更新本页快照与日期，不在产品代码里写死价格。
3. 使用 `promptbarrier validate --config gate.yaml` 检查启用费用门槛但缺少单价的情况；该命令只做
   离线校验，不访问价格站点。

## 作者与致谢

- **作者**：GitHub：https://github.com/emmy470 ｜ Gitee：https://gitee.com/KingSleyF
