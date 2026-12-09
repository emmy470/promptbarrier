# 贡献指南

使用 Python 3.11，按 README 安装开发依赖。提交 YAML 示例和测试时请使用合成数据，模型密钥通过环境变量传入。[安装步骤](README.md#安装)

```shell
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy
uv run --no-sync pytest --cov=promptbarrier
uv build --no-sources
```

从 `main` 创建功能分支，提交信息遵循 Conventional Commits。PR 关联对应 Issue，并记录验证命令和可复现样例。

## 作者与致谢

- **作者**：emmy470（GitHub：https://github.com/emmy470）｜ KingSleyF（Gitee：https://gitee.com/KingSleyF）
