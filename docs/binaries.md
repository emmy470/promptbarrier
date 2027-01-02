# 独立可执行文件与桌面程序

从 Release 下载对应归档及 `SHA256SUMS.txt`。每个归档包含可执行程序、`LICENSE` 和依赖许可证目录，解压即可使用。[v0.9.2 下载页](https://github.com/emmy470/promptbarrier/releases/tag/v0.9.2)

| 平台 | 命令行程序归档 | 桌面 GUI 归档 | 构建与验证环境 |
| --- | --- | --- | --- |
| Windows x64 | `promptbarrier-0.9.2-windows-x64.zip` | `promptbarrier-0.9.2-windows-x64-gui.zip` | Windows Server 2022 |
| Linux x64 | `promptbarrier-0.9.2-linux-x64.tar.gz` | `promptbarrier-0.9.2-linux-x64-gui.tar.gz` | Ubuntu 22.04，glibc 2.35 |
| macOS Apple Silicon | `promptbarrier-0.9.2-macos-arm64.tar.gz` | `promptbarrier-0.9.2-macos-arm64-gui.tar.gz` | macOS 15 arm64 |
| macOS Intel | `promptbarrier-0.9.2-macos-x64.tar.gz` | `promptbarrier-0.9.2-macos-x64-gui.tar.gz` | macOS 15 x64 |

Windows 用 PowerShell 核对 ZIP 的 SHA-256 与清单中对应一行，然后解压运行。

```powershell
Get-FileHash .\promptbarrier-0.9.2-windows-x64.zip -Algorithm SHA256
Expand-Archive .\promptbarrier-0.9.2-windows-x64.zip -DestinationPath .\promptbarrier-bin
.\promptbarrier-bin\promptbarrier.exe --version
```

Linux 和 macOS 用 `shasum -a 256 文件名` 或 `sha256sum 文件名` 与清单中对应值比对。以下为 Linux x64 示例，macOS 换成对应架构的归档名。

```sh
sha256sum promptbarrier-0.9.2-linux-x64.tar.gz
tar -xzf promptbarrier-0.9.2-linux-x64.tar.gz
./promptbarrier --version
```

Windows 程序未使用 Authenticode 签名。macOS 程序使用 ad hoc 签名，未作 Apple 公证。系统可能根据本机设置提示确认；macOS 上如被拦截，可在 Finder 中右键 `promptbarrier.app` 选择“打开”。

准备 `gate.yaml` 后，在命令行程序所在目录运行 `./promptbarrier run --config /path/to/gate.yaml`。Windows 对应命令为 `.\promptbarrier.exe run --config C:\path\to\gate.yaml`。[配置与门禁](gate-config.md)

<a name="desktop-gui"></a>

## 桌面图形界面

桌面 GUI 归档与命令行归档使用相同的 `gate.yaml` 和 v1 基线。启动后可点击「运行示例」免密钥体验正常、阻断与恢复三个场景，点击「检查配置」离线检查配置与密钥状态，或点击「新建评测项目…」从单个提示词文件生成并载入配置。也可选择已有配置文件、按端点和标签筛选并运行评测。界面展示门禁状态、加权通过率、P95 延迟、估算费用、状态分布、逐用例结果、逐断言明细、基线对比和门禁诊断；支持中文 / English 切换、首次引导与空状态、诊断跳转、运行用时提示和取消。

更新基线时会要求填写非空原因，并全量评测所有端点和用例。存在配置错误或执行错误时不会覆盖原基线。最近一次评测可导出为 Markdown、HTML、JSON 或 JUnit。界面与导出报告均不显示原始模型回复；密钥检查只显示端点所需环境变量是否已设置，不读取或展示密钥值。

### Windows

解压 `promptbarrier-0.9.2-windows-x64-gui.zip` 后双击 `promptbarrier-gui.exe`。也可以从命令行传入配置：

```powershell
.\promptbarrier-gui.exe --config C:\path\to\gate.yaml
```

该程序使用 Windows 窗口子系统，不显示控制台输出。默认读取程序启动目录下的 `gate.yaml`。

### Linux

解压 `promptbarrier-0.9.2-linux-x64-gui.tar.gz` 后，在有桌面会话和显示服务的环境中运行：

```sh
tar -xzf promptbarrier-0.9.2-linux-x64-gui.tar.gz
./promptbarrier-gui --config /path/to/gate.yaml
```

该归档已打包带 Xft/fontconfig 的系统 Tk 8.6，可直接显示中文；系统仍需安装中文字体（如 `fonts-noto-cjk` 或 `fonts-wqy-microhei`）。从源码或 PyPI 运行桌面端时，请使用链接系统 Tk 的 Python：Debian/Ubuntu 先安装 `python3-tk`、`libtk8.6` 与中文字体，再用 `/usr/bin/python3.11` 创建虚拟环境（例如 `uv venv --python /usr/bin/python3.11`）。如果 Tk 仅提供核心字体 `fixed`，`--check-runtime`、`--self-test` 与 GUI 启动会给出明确错误和修复提示。

### macOS

解压 `promptbarrier-0.9.2-macos-arm64-gui.tar.gz` 或 `promptbarrier-0.9.2-macos-x64-gui.tar.gz` 后打开 `promptbarrier.app`，或从终端传入配置：

```sh
open promptbarrier.app --args --config /path/to/gate.yaml
```

也可以直接运行包内入口：

```sh
./promptbarrier.app/Contents/MacOS/promptbarrier-gui --config /path/to/gate.yaml
```

### 运行时检查与启动日志

独立桌面入口支持 `--check-runtime` 检查 Tk 图形环境，以及 `--self-test` 使用本机回环端点执行完整桌面流程自检（首次引导与空状态、中英文切换、取消任务、内置示例、离线配置检查、新建评测项目禁用态与提交、首次评测、更新基线、失败场景、逐断言详情、基线复跑和 Markdown、HTML、JSON、JUnit 导出）。两个参数都以退出码 `0` 表示通过。Windows 窗口程序不显示控制台输出，可在 PowerShell 中检查 `$LASTEXITCODE`。

启动失败时，程序会写入诊断日志：

- Windows：`%LOCALAPPDATA%\promptbarrier\startup-error.log`
- Linux 与 macOS：`$XDG_STATE_HOME/promptbarrier/startup-error.log`；未设置 `XDG_STATE_HOME` 时使用 `~/.local/state/promptbarrier/startup-error.log`

## 构建

在对应平台使用 Python 3.11 构建。命令行程序构建命令会验证 `demo` 的三场景与退出码、`validate` 的合法/错误/缺基线/缺密钥状态、`init` 到首次评测、基线写入、门禁通过与阻断、重复采样与 `flaky` 门禁、多断言与 `not_regex` 的五种报告、`report --last` 离线生成 Markdown 和 HTML，以及四组 Agent 多步场景的 JUnit 报告。

```sh
uv run --locked --no-dev --group release python scripts/build_executable.py --target linux-x64
```

桌面 GUI 使用 `scripts/build_gui.py` 和 `packaging/promptbarrier.spec` 构建。Linux 上需要安装 `libtcl8.6`、`libtk8.6`、`python3-tk`、`xvfb`、`xauth` 和中文字体，并使用链接系统 Tk 的 CPython 3.11（uv 托管的独立 CPython 3.11 自带 no-xft Tk 9，中文无法显示）。脚本构建完成后会自动验证 `--version`、`--check-runtime` 与 `--self-test`，字体检查不通过时构建失败。

```sh
uv run --locked --no-dev --group release python scripts/build_gui.py --target linux-x64
```

Windows 对应 `windows-x64`，macOS 对应 `macos-arm64` 或 `macos-x64`。GUI 归档命名在命令行归档名后追加 `-gui`。GitHub Actions 的 `release` 工作流用四个原生 runner 同时构建两类归档。选择 `main` 并启用 `publish` 后，工作流在全部构建通过时发布项目版本对应的 Release 和 `SHA256SUMS.txt`。[工作流](../.github/workflows/release.yml)
