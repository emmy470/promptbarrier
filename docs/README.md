# promptbarrier 中文文档

| 我想做什么 | 从哪里开始 |
| --- | --- |
| 安装 CLI 或下载独立程序 | [安装](../README.md#安装) · [独立程序及 SHA-256 校验](binaries.md) |
| 使用桌面图形界面运行评测、查看逐断言与导出报告 | [桌面图形界面](../README.md#桌面图形界面) · [桌面程序与启动说明](binaries.md#桌面图形界面) |
| 用已有 JSON 离线生成 Markdown 或独立网页 | [离线报告](gate-config.md#离线报告) · [从 Action 下载报告](github-action.md#报告和检查结果) |
| 免密钥体验内置演示或离线检查配置 | [内置演示与离线校验](faq.md#没有模型密钥可以试用吗) · [配置预检](faq.md#怎样在不调用模型的情况下检查配置) |
| 从单个提示词新建桌面评测项目 | [新建评测项目](gate-config.md#桌面端新建评测项目) |
| 从已有提示词接入 CI | [初始化与首次 CI 示例](../examples/init-from-prompts/README.md) |
| 让门禁直接读取提示词源文件 | [文件引用配置](gate-config.md#提示词源文件引用) · [合成示例](../examples/file-references/README.md) |
| 处理模型输出波动，区分 `flaky` 与失败 | [重复采样与 flaky 门禁](gate-config.md#重复采样与-flaky-门禁) · [常见问题](faq.md#采样与-flaky-怎么判定) |
| 同一条用例组合多个断言或禁止正则命中 | [单用例多断言](gate-config.md#单用例多断言) |
| 在没有模型密钥的情况下试跑 | [客服工单摘要示例](../examples/support-summary/README.md#本机-mock) |
| 检查 Agent 的工具调用顺序和参数 | [多步用例配置](gate-config.md#agent-多步用例) · [退款流程示例](../examples/agent-tools/README.md) |
| 定义端点、测试用例和断言 | [配置契约](gate-config.md#顶层字段) |
| 建立基线，检查质量、费用和延迟 | [更新基线](gate-config.md#更新基线) · [门槛](gate-config.md#门槛) |
| 换算或核对模型 token 单价 | [模型单价参考](pricing.md) |
| 让 GitHub PR 自动执行门禁 | [GitHub Action 接入](github-action.md) |
| 选工具、核对费用或排查 CI | [常见问题](faq.md) |
