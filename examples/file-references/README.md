# 直接引用提示词源文件

`gate.yaml` 的系统消息用 `content_file: prompts/system.md` 引用同目录下的源提示词。用户消息仍使用内联 `content`，两类消息可在同一用例中混用。[配置](gate.yaml) · [源提示词](prompts/system.md)

文件路径相对 `gate.yaml` 解析，仅接受配置目录内的 UTF-8 `.md`、`.txt` 和 `.prompt` 普通文件。绝对路径、反斜杠路径、`..` 越界、符号链接和 Windows 目录联接会被拒绝。`content` 与 `content_file` 每条消息只能填写一个。

已有提示词目录可在初始化时生成引用，避免把全文复制进 YAML。输出配置目录必须是提示词目录本身或其祖先目录。

```shell
promptbarrier init --file-references --prompt-dir prompts --output gate.yaml
```

默认 `promptbarrier init` 仍生成内联快照，保持原有工作流不变。

## 本机复跑

在源码仓库根目录运行：

```shell
uv run --locked --python 3.11 python examples/file-references/run_mock.py
```

脚本先在临时目录建立基线并确认门禁通过，再修改复制的系统提示词。第二次运行会读取新文本并触发 `cases_digest_changed` 告警，提示通过 `baseline update` 接受这次提示词变更。固定 mock 回复保持不变，因此该演示只验证源文件接入和基线告警。

```text
源文件内容已进入请求；修改后用例指纹变化，基线告警通过。
```

加上 `--executable PATH` 可用下载的独立程序执行同一验收。[配置字段](../../docs/gate-config.md#提示词源文件引用)
