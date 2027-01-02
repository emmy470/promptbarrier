# CHANGELOG

## v0.9.2 · 2027-01-02

- 修复 Linux GUI 中文字形缺失：Linux 源码运行与独立 GUI 归档改用带 Xft/fontconfig 的系统 Tk 8.6（CI 与发布使用安装 `python3-tk`/`libtk8.6` 的 CPython 3.11），中文界面正常显示。
- `--check-runtime`、`--self-test` 与 GUI 启动新增字体族检查：当 Tk 仅提供核心字体 `fixed`（no-xft 的 Tk 9 构建）时返回明确错误与修复指引，不再以空白中文界面运行。
- 新增 Linux 字体栈回归测试（Xft 字体族与中文测宽）和字体检查单元测试，并在[桌面程序说明](https://github.com/emmy470/promptbarrier/blob/v0.9.2/docs/binaries.md)与 [FAQ](https://github.com/emmy470/promptbarrier/blob/v0.9.2/docs/faq.md) 中补充 Linux 运行要求。
- `gate.yaml` v1、v1 基线、CLI 退出码与 GitHub Action 接口保持兼容。提供 Windows x64、Linux x64、macOS arm64 与 macOS x64 的 CLI、GUI 归档及校验清单。[下载与使用](https://github.com/emmy470/promptbarrier/blob/v0.9.2/docs/binaries.md)

## v0.9.1 · 2027-01-02

- 桌面端按 G0–G3 更新为三区布局：顶部标题与版本、左侧输入与筛选、右侧评测概览与结果、底部状态与操作栏；颜色、间距和 DPI 缩放统一到 `gui_theme.py` 的 token 契约。
- 新增首次运行引导、无结果空状态、中文/English 界面切换、运行中用时提示与取消按钮；门禁诊断支持双击或回车跳转到对应用例与失败断言；错误通过底部提示条和对话框反馈，操作按钮按配置、结果与忙碌状态启用或禁用。
- 「新建评测项目…」对话框增加实时禁用态、内联错误反馈、Tab 焦点与 DPI 适配。界面和报告仍不展示原始模型回复，密钥只提示环境变量状态。
- 新增[模型单价参考](https://github.com/emmy470/promptbarrier/blob/v0.9.1/docs/pricing.md)：按公开页面给出 USD/1M 标价快照、`price_per_1k_*` 换算和不同计价口径说明；费用仍按用户配置估算。
- `gate.yaml` v1、v1 基线、CLI 退出码与 GitHub Action 接口保持兼容。提供 Windows x64、Linux x64、macOS arm64 与 macOS x64 的 CLI、GUI 归档及校验清单。[下载与使用](https://github.com/emmy470/promptbarrier/blob/v0.9.1/docs/binaries.md)

## v0.9.0 · 2026-12-28

- 新增离线报告。`promptbarrier report --input demo.json --format html -o demo.html` 可把 `demo --format json` 的三个场景做成一份独立网页。支持读取 v0.8.0 和 v0.9.0 的评测 JSON、桌面导出和 Action 结果，也可用 `--format md` 输出 Markdown。
- `run --save-last` 可选保存最近一次评测，在同一目录运行 `promptbarrier report --last` 即可复查。转换成功返回 `0`，报告保留原门禁退出码。离线转换只读取本地结果。
- 新增 `run --format html` 和桌面 HTML 导出。报告内嵌样式与图标，可筛选未通过用例，查看门禁诊断、端点指标、基线变化、逐样本和逐断言明细。
- GitHub Action 一次评测生成完整 Markdown、JSON 和 HTML，通过 `report-path`、`json-path` 和 `html-path` 读取。使用 `emmy470/promptbarrier@v0.9.0` 接入，沿用 v1 配置与基线。
- 提供 Windows x64、Linux x64、macOS arm64 与 macOS x64 的 CLI、GUI 归档及校验清单。[下载与使用](https://github.com/emmy470/promptbarrier/blob/v0.9.0/docs/binaries.md) · [离线报告](https://github.com/emmy470/promptbarrier/blob/v0.9.0/docs/gate-config.md#离线报告)

## v0.8.0 · 2026-12-25

- 新增内置免密钥演示 `promptbarrier demo`（支持 `--format text|json`）与桌面端「运行示例」。演示使用包内合成客服摘要用例、固定模拟回复和本机回环端点，依次展示正常 `4/4`（退出码 `0`）、发票摘要误含合成邮箱 `3/4`（加权通过率 `75%`，达到 `min_pass_rate` 但 `invoice-resend` 触发 `fail_on_critical_tag`，退出码 `1`）与恢复 `4/4`（退出码 `0`）。演示不写入用户配置或基线，界面与报告不展示原始回复或合成邮箱。
- 新增离线配置预检 `promptbarrier validate --config gate.yaml [--require-baseline] [--format text|json]` 与桌面端「检查配置」。校验覆盖 YAML 与重复键、字段和断言配置、`content_file` 引用与路径安全、环境变量状态、基线存在性/格式/指纹，以及启用费用门槛但缺少单价时的告警。校验不发起模型请求也不写入基线；合法或仅告警退出 `0`，配置错误、缺少必需环境变量或损坏基线退出 `2`，缺基线仅在 `--require-baseline` 时阻断。环境变量只显示端点、变量名和状态，不回显值。
- 桌面端新增「新建评测项目…」（快捷键 `Ctrl+N`）。读取单个 `.md`、`.txt` 或 `.prompt` 提示词，识别并填写简单 `{{ variable }}` 变量测试值，配置端点、可选的密钥环境变量名与 `contains` 断言，经结构预检后另存为 v1 配置。提示词保存为内联快照，已有输出文件受到保护；密钥环境变量未设置时仍可保存配置，创建后主窗口自动载入并刷新端点与标签选项。
- 桌面自检扩展覆盖内置示例、离线配置检查、真实 Tk 新建项目、建立基线并复跑；CLI 独立程序冒烟同步覆盖 `demo` 与 `validate`，CLI 与 GUI 归档均收集包内演示资源。CI 与 PyPI 发布工作流增加对应 wheel 冒烟检查。
- 版本升级到 `0.8.0`，同步中英文 README、桌面程序、配置、Action 与 FAQ 文档及锁文件。既有 CLI 命令、退出码、`gate.yaml` v1 配置与 v1 基线保持兼容。[下载与使用](https://github.com/emmy470/promptbarrier/blob/v0.8.0/docs/binaries.md)

## v0.7.0 · 2026-12-22

- 新增 Tkinter 桌面图形界面：`promptbarrier gui --config gate.yaml`。支持选择配置、按端点和标签筛选、异步运行评测，并展示门禁状态、加权通过率、P95 延迟、估算费用、状态分布、逐用例结果、逐断言明细、基线对比和门禁诊断。界面不显示原始模型回复，密钥检查只提示环境变量是否已设置。
- 桌面端可填写必填原因后全量更新基线；存在配置或执行错误时保留原基线并拒绝写入。支持将最近一次评测导出为 Markdown、JSON 或 JUnit 报告。
- 新增独立桌面入口，支持 `--version`、`--config`、`--check-runtime` 和 `--self-test`。启动失败时写入诊断日志：Windows 为 `%LOCALAPPDATA%\promptbarrier\startup-error.log`，Linux 与 macOS 为 `$XDG_STATE_HOME/promptbarrier/startup-error.log`（未设置时使用 `~/.local/state`）。
- 新增 PyInstaller GUI 打包配置与 `scripts/build_gui.py`，在四个原生 runner 上构建并验证 Windows x64、Linux x64、macOS Apple Silicon 和 macOS Intel 的图形界面归档。构建后自动执行版本检查、Tk 运行时检查和基于本机回环端点的桌面流程自检。
- GitHub Release 同时发布四份 CLI 归档、四份 GUI 归档及 `SHA256SUMS.txt`。PyPI wheel 同步提供 `promptbarrier gui` 命令，CI 在 `xvfb` 下运行真实 Tk 控件测试与 wheel 桌面自检。[下载与使用](https://github.com/emmy470/promptbarrier/blob/v0.7.0/docs/binaries.md)

## v0.6.0 · 2026-12-20

- `cases[].assert` 兼容单个断言对象并支持非空断言列表。同一样本按配置顺序执行全部断言，全部通过才判定通过；新增 `not_regex` 文本断言，正则命中时失败。列表只支持 `expect: pass`，同一用例最多配置一个 `llm_judge`。[配置与断言](https://github.com/emmy470/promptbarrier/blob/v0.6.0/docs/gate-config.md#单用例多断言)
- 新增逐断言结果，保留从 `1` 开始的编号、类型、`pass` / `fail` / `error` 状态、失败原因与评审得分。终端、Markdown、JSON、JUnit 与 GitHub Action 报告均展示多断言明细；部分断言配置或评审错误优先返回退出码 `2` / `3`，同时保留其他已执行断言的结果。
- 单断言旧配置、JSON 兼容字段、v1 基线与 `cases_digest` 保持兼容。CI 的 wheel 冒烟与四平台独立程序冒烟同步覆盖多断言报告。

## v0.5.0 · 2026-12-17

- 新增可选重复采样。`defaults.samples` 默认为 `1`，`cases[].samples` 可按用例覆盖。每条端点与用例组合独立采样并共用并发上限，超时与重试按单次业务采样计算。
- 新增 `thresholds.min_sample_pass_rate`，默认 `1.0`。全部样本通过为 `pass`，部分通过为 `flaky`，全部断言失败为 `fail`，任一样本最终执行失败整体为 `error` 并返回退出码 `3`。普通 `flaky` 用例按样本通过率放行或阻断，`critical` 用例不接受样本比例豁免，启用 `fail_on_critical_tag` 时混合样本直接阻断。
- 终端、Markdown、JSON、JUnit 与 GitHub Action 报告展示采样数、通过样本数、`flaky` 状态及失败样本诊断。token 与估算费用累计全部样本，端点 P95 延迟覆盖全部样本。
- 多样本基线保存 `sample_count`、`passed_samples` 与按顺序排列的逐样本摘要，聚合 `output_digest` 由有序样本摘要计算。默认单样本的 v1 配置、基线字段、`output_digest` 与纯内联 `cases_digest` 保持兼容。[配置与门槛](https://github.com/emmy470/promptbarrier/blob/v0.5.0/docs/gate-config.md)

## v0.4.0 · 2026-12-13

- 新增 `input.messages[].content_file`。路径相对 `gate.yaml` 解析，只允许配置目录内的 UTF-8 `.md`、`.txt` 和 `.prompt` 普通文件，拒绝绝对路径、越界、反斜杠、符号链接与 Windows 目录联接。
- 文件文本在加载配置时进入消息并发送给模型端点，`content_file` 本身不会进入 API 请求。源文件内容和引用路径共同参与 `cases_digest`，源文件修改后触发基线指纹告警。
- 既有 `content` 配置和 v1 基线保持兼容，纯内联配置的原用例摘要不变。
- 新增 `promptbarrier init --file-references`，从已有提示词生成安全相对路径引用；默认初始化仍生成内联快照。新增合成示例覆盖源文件修改和基线告警。[接入示例](https://github.com/emmy470/promptbarrier/tree/v0.4.0/examples/file-references)

## v0.3.0 · 2026-12-10

- 新增 `promptbarrier init`。递归扫描已有 UTF-8 提示词文件，将 `{{ name }}` 变量列入用例描述，并为每个文件生成一条 v1 配置骨架。已有输出文件受到保护。
- 新增合成示例，覆盖目录扫描、填入测试值和断言、生成基线及首次 CI 门禁。主 CI 使用隔离安装的 wheel 验证该流程，四个平台用独立程序验收初始化及门禁运行。[接入示例](https://github.com/emmy470/promptbarrier/tree/v0.3.0/examples/init-from-prompts)

## v0.2.0 · 2026-12-10

- 支持 Agent 多步用例。用 `input.agent` 声明 mock 工具，通过 OpenAI 兼容的 Chat Completions 接续对话，记录每次工具调用。
- 新增 `tool_sequence` 断言，核对调用顺序与完整 JSON 参数，支持定位漏调、错序、多调及参数变化。JUnit 的失败和错误节点正文保留诊断。
- Agent 基线记录最终文本和工具调用的指纹，并累加模型各轮返回的用量。原有文本 YAML、v1 基线和 CLI 退出码兼容。
- 提供无需密钥的合成退款示例，并在四个原生 runner 上用独立程序验证四组回归场景。[运行示例](https://github.com/emmy470/promptbarrier/tree/v0.2.0/examples/agent-tools)

## v0.1.1 · 2026-12-09

- 项目更名为 `promptbarrier`。CLI、Python 导入名和独立程序使用新名称。GitHub Action 的引用更新为 `emmy470/promptbarrier@v0.1.1`，首次重跑可更新旧版生成的 PR 评论。
- 新版可读取原有的 `gate.yaml` 和 v1 基线。已使用客服示例密钥的用户可把环境变量更新为 `PROMPTBARRIER_SUPPORT_API_KEY`，或在配置中指定原变量名。
- JUnit 报告的套件、类名和自定义属性使用 `promptbarrier`。如有按名称筛选报告的下游脚本，请同步更新该前缀。
- 完善 README 的安装、客服摘要快速开始、配置和 Action 接入说明，加入提示词变更触发 PR 门禁并在修复后恢复通过的实跑 GIF。
- 增加中文文档导航与 FAQ，说明和 Promptfoo 的工作流差异、费用估算、基线及 CI 排查。[常见问题](https://github.com/emmy470/promptbarrier/blob/v0.1.1/docs/faq.md)

## v0.1.0 · 2026-12-08

首次 GitHub Release 提供 Windows x64、Linux x64、macOS Apple Silicon 和 macOS Intel 的独立命令行程序。解压即可运行。各平台归档可用 `SHA256SUMS.txt` 校验。[下载与使用](https://github.com/emmy470/promptbarrier/blob/v0.1.0/docs/binaries.md)

- 初始化 Python 包、`promptcanon` 与 `python -m promptcanon` 入口，提供帮助和版本查询。
- 添加依赖锁文件、测试及 GitHub Actions 构建与安装检查。
- 支持 `gate.yaml` v1 的本地加载与校验，附合成配置和字段路径报错。
- 添加 OpenAI 兼容文本适配器，解析回复与 token 用量，并区分 HTTP、传输、超时和响应格式错误。
- 添加多端点异步执行器，支持全局并发上限、指数退避重试、请求超时和逐用例执行结果。
- 添加 `exact`、`contains`、`not_contains` 和 `regex` 文本断言及匹配失败原因。
- 添加 JSON Schema 断言和可选的模型评审。`run` 支持端点与标签筛选、并发覆盖和逐用例报告。
- 添加 v1 基线生成、SHA-256 指纹、校验读取和原子写入。
- 为 `run` 接入基线差异与质量、费用、延迟门禁。添加离线 `compare` 命令。
- 添加 `baseline update`，支持全量评测、原子更新基线和记录 `--reason`。
- 添加 Rich 终端和 Markdown 报告，并对齐 JSON 与 JUnit 的逐用例统计和门禁结论。
- 添加 GitHub Action，复用同一次评测的 Markdown 报告写入 Job Summary 并更新 PR 评论。
- 在四个原生 runner 上构建并测试单文件程序，发布归档与 SHA-256 校验清单。

## 作者与致谢

- **作者**：emmy470（GitHub：https://github.com/emmy470）｜ KingSleyF（Gitee：https://gitee.com/KingSleyF）
