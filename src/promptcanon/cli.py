from importlib.metadata import version as installed_version
from typing import Annotated

import typer

app = typer.Typer(
    help="Prompt 和 Agent 的行为回归测试。",
    no_args_is_help=True,
    add_completion=False,
)


@app.callback(invoke_without_command=True)
def cli(
    version: Annotated[bool, typer.Option("--version", help="显示已安装的版本号。")] = False,
) -> None:
    if version:
        typer.echo(f"promptcanon {installed_version('promptcanon')}")
        raise typer.Exit()


def main() -> None:
    app()
