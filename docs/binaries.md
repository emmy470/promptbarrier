# 独立可执行文件

从 Release 下载对应归档及 `SHA256SUMS.txt`。每个归档包含一个命令行可执行文件和许可证，解压即可在终端运行。[v0.6.0 下载页](https://github.com/emmy470/promptbarrier/releases/tag/v0.6.0)

| 平台 | 归档 | 构建与验证环境 |
| --- | --- | --- |
| Windows x64 | `promptbarrier-0.6.0-windows-x64.zip` | Windows Server 2022 |
| Linux x64 | `promptbarrier-0.6.0-linux-x64.tar.gz` | Ubuntu 22.04，glibc 2.35 |
| macOS Apple Silicon | `promptbarrier-0.6.0-macos-arm64.tar.gz` | macOS 15 arm64 |
| macOS Intel | `promptbarrier-0.6.0-macos-x64.tar.gz` | macOS 15 x64 |

Windows 用 PowerShell 核对 ZIP 的 SHA-256 与清单中对应一行，然后解压运行。

```powershell
Get-FileHash .\promptbarrier-0.6.0-windows-x64.zip -Algorithm SHA256
Expand-Archive .\promptbarrier-0.6.0-windows-x64.zip -DestinationPath .\promptbarrier-bin
.\promptbarrier-bin\promptbarrier.exe --version
```

Linux 和 macOS 用 `shasum -a 256 文件名` 或 `sha256sum 文件名` 与同名校验值比对。以下为 Linux x64 示例，macOS 换成对应架构的归档名。

```sh
sha256sum promptbarrier-0.6.0-linux-x64.tar.gz
tar -xzf promptbarrier-0.6.0-linux-x64.tar.gz
./promptbarrier --version
```

Windows 程序未使用 Authenticode 签名。macOS 程序使用 ad hoc 签名，未作 Apple 公证。系统可能根据本机设置提示确认。

准备 `gate.yaml` 后，在程序所在目录运行 `./promptbarrier run --config /path/to/gate.yaml`。Windows 对应命令为 `.\promptbarrier.exe run --config C:\path\to\gate.yaml`。[配置与门禁](gate-config.md)

## 构建

在对应平台使用 Python 3.11 构建。该命令会用本机 mock 端点验证 `init` 到首次评测的流程、基线写入、门禁通过与阻断、重复采样与 `flaky` 门禁、多断言与 `not_regex` 的四种报告，以及四组 Agent 多步场景的 JUnit 报告。

```sh
uv run --locked --no-dev --group release python scripts/build_executable.py --target linux-x64
```

GitHub Actions 的 `release` 工作流用四个原生 runner 构建。选择 `main` 并启用 `publish` 后，工作流在全部构建通过时发布项目版本对应的 Release。[工作流](../.github/workflows/release.yml)
