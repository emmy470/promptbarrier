"""Tk dialog for creating a validated first-case project."""

from __future__ import annotations

import contextlib
import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from tkinter import filedialog, ttk

from promptbarrier.config import ConfigError
from promptbarrier.project import CreatedProject, ProjectRequest, create_project
from promptbarrier.scaffold import detect_variables, read_prompt_text

_STATUS_ERROR = "#b42318"
_STATUS_OK = "#1b6e3a"
_STATUS_MUTED = "#475a71"
_PROMPT_TYPES = (
    ("提示词文件", "*.md *.MD *.txt *.TXT *.prompt *.PROMPT"),
    ("所有文件", "*.*"),
)
_YAML_TYPES = (("YAML 配置", "*.yaml *.yml *.YAML *.YML"), ("所有文件", "*.*"))


class NewProjectDialog(tk.Toplevel):
    """Create a v1 gate configuration from one prompt file without overwriting files."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        base_dir: Path,
        initial_output: Path | None = None,
        on_created: Callable[[CreatedProject], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._base_dir = base_dir.resolve()
        self._on_created = on_created
        self._closed = False
        self._auto_output = initial_output is None
        self._setting_output = False
        self._loaded_prompt_path: Path | None = None
        self.prompt_text: str | None = None
        self.variables: tuple[str, ...] = ()
        self.created: CreatedProject | None = None

        default_output = (
            initial_output.resolve() if initial_output is not None else self._base_dir / "gate.yaml"
        )
        self.prompt_var = tk.StringVar(self)
        self.base_url_var = tk.StringVar(self, value="http://127.0.0.1:8080/v1")
        self.model_var = tk.StringVar(self)
        self.api_key_env_var = tk.StringVar(self)
        self.expected_var = tk.StringVar(self)
        self.output_var = tk.StringVar(self, value=str(default_output))
        self.variable_hint_var = tk.StringVar(
            self, value="选择提示词文件后自动识别 {{ variable }} 变量。"
        )
        self.status_var = tk.StringVar(self, value="填写提示词、端点与断言后创建配置。")
        self.variable_vars: dict[str, tk.StringVar] = {}
        self.variable_entries: dict[str, ttk.Entry] = {}

        self.title("新建评测项目")
        self.transient(parent.winfo_toplevel())
        self.geometry("700x650")
        self.minsize(620, 480)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self.output_var.trace_add("write", self._on_output_changed)
        self.bind("<Escape>", lambda _event: self.close())
        self.bind("<Control-Return>", lambda _event: self.submit())
        self._rebuild_variable_rows()

    def _build(self) -> None:
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill=tk.BOTH, expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(0, weight=1)

        content = ttk.Frame(outer)
        content.grid(row=0, column=0, sticky="nsew")
        content.columnconfigure(0, weight=1)

        ttk.Label(content, text="新建评测项目").grid(row=0, column=0, sticky="w")
        ttk.Label(
            content,
            text="读取一个提示词文件，填写端点与 contains 断言，生成可复用的 gate.yaml。",
            foreground=_STATUS_MUTED,
        ).grid(row=1, column=0, sticky="w", pady=(2, 10))

        prompt_box = ttk.LabelFrame(content, text="提示词与变量", padding=8)
        prompt_box.grid(row=2, column=0, sticky="ew")
        prompt_box.columnconfigure(0, weight=1)
        self.prompt_entry = ttk.Entry(prompt_box, textvariable=self.prompt_var)
        self.prompt_entry.grid(row=0, column=0, sticky="ew")
        self.browse_prompt_button = ttk.Button(
            prompt_box, text="选择文件…", command=self.choose_prompt
        )
        self.browse_prompt_button.grid(row=0, column=1, padx=(6, 0))
        self.detect_button = ttk.Button(prompt_box, text="识别变量", command=self.load_prompt)
        self.detect_button.grid(row=0, column=2, padx=(6, 0))
        ttk.Label(
            prompt_box,
            textvariable=self.variable_hint_var,
            foreground=_STATUS_MUTED,
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(6, 4))
        self.variables_frame = ttk.Frame(prompt_box)
        self.variables_frame.grid(row=2, column=0, columnspan=3, sticky="ew")
        self.variables_frame.columnconfigure(1, weight=1)
        self.prompt_entry.bind("<Return>", lambda _event: self.load_prompt())
        self.prompt_entry.bind("<FocusOut>", self._on_prompt_focus_out)

        endpoint_box = ttk.LabelFrame(content, text="模型端点", padding=8)
        endpoint_box.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        endpoint_box.columnconfigure(1, weight=1)
        ttk.Label(endpoint_box, text="base_url").grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.base_url_entry = ttk.Entry(endpoint_box, textvariable=self.base_url_var)
        self.base_url_entry.grid(row=0, column=1, sticky="ew", pady=2)
        ttk.Label(endpoint_box, text="model").grid(row=1, column=0, sticky="w", padx=(0, 8))
        self.model_entry = ttk.Entry(endpoint_box, textvariable=self.model_var)
        self.model_entry.grid(row=1, column=1, sticky="ew", pady=2)
        ttk.Label(endpoint_box, text="api_key_env（可选）").grid(
            row=2, column=0, sticky="w", padx=(0, 8)
        )
        self.api_key_env_entry = ttk.Entry(endpoint_box, textvariable=self.api_key_env_var)
        self.api_key_env_entry.grid(row=2, column=1, sticky="ew", pady=2)
        ttk.Label(
            endpoint_box,
            text="仅填写环境变量名，不填写密钥值；无需鉴权时留空。",
            foreground=_STATUS_MUTED,
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(4, 0))

        assertion_box = ttk.LabelFrame(content, text="contains 断言", padding=8)
        assertion_box.grid(row=4, column=0, sticky="ew", pady=(10, 0))
        assertion_box.columnconfigure(1, weight=1)
        ttk.Label(assertion_box, text="预期文本").grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.expected_entry = ttk.Entry(assertion_box, textvariable=self.expected_var)
        self.expected_entry.grid(row=0, column=1, sticky="ew")

        output_box = ttk.LabelFrame(content, text="输出配置", padding=8)
        output_box.grid(row=5, column=0, sticky="ew", pady=(10, 0))
        output_box.columnconfigure(0, weight=1)
        self.output_entry = ttk.Entry(output_box, textvariable=self.output_var)
        self.output_entry.grid(row=0, column=0, sticky="ew")
        self.browse_output_button = ttk.Button(
            output_box, text="另存为…", command=self.choose_output
        )
        self.browse_output_button.grid(row=0, column=1, padx=(6, 0))

        self.status_label = ttk.Label(
            content,
            textvariable=self.status_var,
            foreground=_STATUS_MUTED,
            wraplength=640,
            justify=tk.LEFT,
        )
        self.status_label.grid(row=6, column=0, sticky="ew", pady=(10, 8))
        self.status_label.bind(
            "<Configure>",
            lambda event: self.status_label.configure(wraplength=max(200, event.width)),
        )

        footer = ttk.Frame(outer)
        footer.grid(row=1, column=0, sticky="e", pady=(8, 0))
        self.cancel_button = ttk.Button(footer, text="取消", command=self.close)
        self.cancel_button.grid(row=0, column=0, padx=(0, 8))
        self.submit_button = ttk.Button(footer, text="创建项目", command=self.submit)
        self.submit_button.grid(row=0, column=1)

    def _resolve_path(self, value: str, *, empty_message: str) -> Path:
        cleaned = value.strip()
        if not cleaned:
            raise ConfigError(empty_message)
        candidate = Path(cleaned).expanduser()
        if not candidate.is_absolute():
            candidate = self._base_dir / candidate
        try:
            return candidate.resolve()
        except (OSError, RuntimeError, ValueError):
            raise ConfigError(f"无效路径：{cleaned}") from None

    def _set_output_value(self, path: Path) -> None:
        self._setting_output = True
        try:
            self.output_var.set(str(path))
        finally:
            self._setting_output = False

    def _on_output_changed(self, *_args: str) -> None:
        if not self._setting_output:
            self._auto_output = False

    def _on_prompt_focus_out(self, _event: object) -> None:
        text = self.prompt_var.get().strip()
        if not text:
            return
        try:
            path = self._resolve_path(text, empty_message="请选择提示词文件")
        except ConfigError:
            return
        if path != self._loaded_prompt_path:
            self.load_prompt(path)

    def choose_prompt(self) -> None:
        selected = filedialog.askopenfilename(
            parent=self,
            title="选择提示词文件",
            filetypes=_PROMPT_TYPES,
        )
        if selected:
            self.load_prompt(selected)

    def load_prompt(self, path: str | Path | None = None) -> bool:
        if path is not None:
            self.prompt_var.set(str(path))
        try:
            resolved = self._resolve_path(self.prompt_var.get(), empty_message="请选择提示词文件")
            text = read_prompt_text(resolved)
            if not text.strip():
                raise ConfigError(f"提示词文件 {resolved} 不能为空")
        except ConfigError as exc:
            self.prompt_text = None
            self._loaded_prompt_path = None
            self.variables = ()
            self.variable_vars = {}
            self._rebuild_variable_rows()
            self.variable_hint_var.set("尚未识别变量。")
            self._set_status(str(exc), error=True)
            return False

        previous_values = {name: var.get() for name, var in self.variable_vars.items()}
        variables = tuple(detect_variables(text))
        self.prompt_text = text
        self._loaded_prompt_path = resolved
        self.variables = variables
        self.variable_vars = {
            name: tk.StringVar(self, value=previous_values.get(name, "")) for name in variables
        }
        self._rebuild_variable_rows()
        if variables:
            self.variable_hint_var.set(f"已识别 {len(variables)} 个变量：{'、'.join(variables)}")
        else:
            self.variable_hint_var.set("未识别到 {{ variable }} 简单变量，可直接填写预期文本。")
        if self._auto_output:
            self._set_output_value(resolved.parent / "gate.yaml")
        if variables:
            self._set_status(f"已读取提示词并识别 {len(variables)} 个变量。", error=False)
        else:
            self._set_status("已读取提示词（无简单变量）。", error=False)
        return True

    def _rebuild_variable_rows(self) -> None:
        for child in self.variables_frame.winfo_children():
            child.destroy()
        self.variable_entries = {}
        if not self.variables:
            ttk.Label(
                self.variables_frame,
                text="无需填写变量测试值。",
                foreground=_STATUS_MUTED,
            ).grid(row=0, column=0, columnspan=2, sticky="w")
            return
        for row, name in enumerate(self.variables):
            ttk.Label(
                self.variables_frame,
                text=f"{{{{ {name} }}}}",
            ).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=2)
            entry = ttk.Entry(
                self.variables_frame,
                textvariable=self.variable_vars[name],
            )
            entry.grid(row=row, column=1, sticky="ew", pady=2)
            self.variable_entries[name] = entry

    def choose_output(self) -> None:
        raw = self.output_var.get().strip()
        candidate = Path(raw).expanduser() if raw else self._base_dir / "gate.yaml"
        if not candidate.is_absolute():
            candidate = self._base_dir / candidate
        selected = filedialog.asksaveasfilename(
            parent=self,
            title="选择新建配置路径",
            defaultextension=".yaml",
            initialdir=str(candidate.parent),
            initialfile=candidate.name,
            filetypes=_YAML_TYPES,
            confirmoverwrite=False,
        )
        if selected:
            self._auto_output = False
            self._set_output_value(Path(selected))

    def submit(self) -> None:
        if self._closed:
            return
        try:
            prompt_path = self._resolve_path(
                self.prompt_var.get(), empty_message="请选择提示词文件"
            )
            if not self.load_prompt(prompt_path):
                return
            output_path = self._resolve_path(
                self.output_var.get(), empty_message="请填写输出配置路径"
            )
            request = ProjectRequest(
                prompt_path=prompt_path,
                output_path=output_path,
                base_url=self.base_url_var.get(),
                model=self.model_var.get(),
                api_key_env=self.api_key_env_var.get(),
                variable_values={
                    name: variable.get() for name, variable in self.variable_vars.items()
                },
                expected_text=self.expected_var.get(),
            )
            created = create_project(request)
        except ConfigError as exc:
            self._set_status(str(exc), error=True)
            return

        self.created = created
        self._set_status(f"已创建配置：{created.config_path}", error=False)
        if self._on_created is not None:
            self._on_created(created)
        self.close()

    def _set_status(self, text: str, *, error: bool) -> None:
        self.status_var.set(text)
        self.status_label.configure(foreground=_STATUS_ERROR if error else _STATUS_OK)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with contextlib.suppress(tk.TclError):
            self.destroy()
