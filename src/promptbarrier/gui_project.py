"""Tk dialog for creating a validated first-case project."""

from __future__ import annotations

import contextlib
import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from tkinter import filedialog, ttk

from promptbarrier.config import ConfigError
from promptbarrier.gui_theme import TOKENS
from promptbarrier.project import CreatedProject, ProjectRequest, create_project
from promptbarrier.scaffold import detect_variables, read_prompt_text

_STATUS_ERROR = TOKENS.fail_color
_STATUS_OK = TOKENS.pass_color
_STATUS_MUTED = TOKENS.muted


def _prompt_types(language: str) -> tuple[tuple[str, str], ...]:
    if language == "en":
        return (
            ("Prompt files", "*.md *.MD *.txt *.TXT *.prompt *.PROMPT"),
            ("All files", "*.*"),
        )
    return (
        ("提示词文件", "*.md *.MD *.txt *.TXT *.prompt *.PROMPT"),
        ("所有文件", "*.*"),
    )


def _yaml_types(language: str) -> tuple[tuple[str, str], ...]:
    if language == "en":
        return (("YAML config", "*.yaml *.yml *.YAML *.YML"), ("All files", "*.*"))
    return (("YAML 配置", "*.yaml *.yml *.YAML *.YML"), ("所有文件", "*.*"))


class NewProjectDialog(tk.Toplevel):
    """Create a v1 gate configuration from one prompt file without overwriting files."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        base_dir: Path,
        initial_output: Path | None = None,
        on_created: Callable[[CreatedProject], None] | None = None,
        scale: float | None = None,
        language: str = "zh",
    ) -> None:
        super().__init__(parent)
        self._language = "en" if language == "en" else "zh"
        self._base_dir = base_dir.resolve()
        self._on_created = on_created
        self._closed = False
        self._auto_output = initial_output is None
        self._setting_output = False
        self._loaded_prompt_path: Path | None = None
        self._scale = (
            max(1.0, scale) if scale is not None else max(1.0, float(self.winfo_fpixels("1i")) / 96)
        )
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
            self,
            value=self._t(
                "选择提示词文件后自动识别 {{ variable }} 变量。",
                "Choose a prompt file to detect {{ variable }} placeholders.",
            ),
        )
        self.status_var = tk.StringVar(
            self,
            value=self._t(
                "填写提示词、端点与断言后创建配置。",
                "Fill in the prompt, endpoint, and assertion to create a configuration.",
            ),
        )
        self.variable_vars: dict[str, tk.StringVar] = {}
        self.variable_entries: dict[str, ttk.Entry] = {}

        self.title(self._t("新建评测项目", "New evaluation project"))
        self.transient(parent.winfo_toplevel())
        self.geometry(f"{self._px(760)}x{self._px(680)}")
        self.minsize(self._px(620), self._px(480))
        self.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self.output_var.trace_add("write", self._on_output_changed)
        for variable in (
            self.prompt_var,
            self.base_url_var,
            self.model_var,
            self.api_key_env_var,
            self.expected_var,
            self.output_var,
        ):
            variable.trace_add("write", self._on_field_changed)
        self.bind("<Escape>", lambda _event: self.close())
        self.bind("<Control-Return>", lambda _event: self.submit())
        self._rebuild_variable_rows()
        self._update_submit_state()
        self.after_idle(self._focus_initial)

    def _t(self, zh: str, en: str) -> str:
        return en if self._language == "en" else zh

    def _px(self, value: int) -> int:
        return round(value * self._scale)

    def _focus_initial(self) -> None:
        with contextlib.suppress(tk.TclError):
            if not self._closed:
                self.prompt_entry.focus_set()

    def _build(self) -> None:
        outer = ttk.Frame(self, padding=self._px(12))
        outer.pack(fill=tk.BOTH, expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(0, weight=1)

        content = ttk.Frame(outer)
        content.grid(row=0, column=0, sticky="nsew")
        content.columnconfigure(0, weight=1)

        ttk.Label(content, text=self._t("新建评测项目", "New evaluation project")).grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(
            content,
            text=self._t(
                "读取一个提示词文件，填写端点与 contains 断言，生成可复用的 gate.yaml。",
                "Read one prompt file, set an endpoint and contains assertion, "
                "and create a reusable gate.yaml.",
            ),
            foreground=TOKENS.muted,
        ).grid(row=1, column=0, sticky="w", pady=(self._px(2), self._px(10)))

        prompt_box = ttk.LabelFrame(
            content,
            text=self._t("提示词与变量", "Prompt and variables"),
            padding=self._px(8),
        )
        prompt_box.grid(row=2, column=0, sticky="ew")
        prompt_box.columnconfigure(0, weight=1)
        self.prompt_entry = ttk.Entry(prompt_box, textvariable=self.prompt_var, takefocus=True)
        self.prompt_entry.grid(row=0, column=0, sticky="ew")
        self.browse_prompt_button = ttk.Button(
            prompt_box,
            text=self._t("选择文件…", "Choose file…"),
            command=self.choose_prompt,
            takefocus=True,
        )
        self.browse_prompt_button.grid(row=0, column=1, padx=(self._px(6), 0))
        self.detect_button = ttk.Button(
            prompt_box,
            text=self._t("识别变量", "Detect variables"),
            command=self.load_prompt,
            takefocus=True,
        )
        self.detect_button.grid(row=0, column=2, padx=(self._px(6), 0))
        ttk.Label(
            prompt_box,
            textvariable=self.variable_hint_var,
            foreground=TOKENS.muted,
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(self._px(6), self._px(4)))
        self.variables_frame = ttk.Frame(prompt_box)
        self.variables_frame.grid(row=2, column=0, columnspan=3, sticky="ew")
        self.variables_frame.columnconfigure(1, weight=1)
        self.prompt_entry.bind("<Return>", lambda _event: self.load_prompt())
        self.prompt_entry.bind("<FocusOut>", self._on_prompt_focus_out)

        endpoint_box = ttk.LabelFrame(
            content,
            text=self._t("模型端点", "Model endpoint"),
            padding=self._px(8),
        )
        endpoint_box.grid(row=3, column=0, sticky="ew", pady=(self._px(10), 0))
        endpoint_box.columnconfigure(1, weight=1)
        ttk.Label(endpoint_box, text="base_url").grid(
            row=0, column=0, sticky="w", padx=(0, self._px(8))
        )
        self.base_url_entry = ttk.Entry(
            endpoint_box, textvariable=self.base_url_var, takefocus=True
        )
        self.base_url_entry.grid(row=0, column=1, sticky="ew", pady=self._px(2))
        ttk.Label(endpoint_box, text="model").grid(
            row=1, column=0, sticky="w", padx=(0, self._px(8))
        )
        self.model_entry = ttk.Entry(endpoint_box, textvariable=self.model_var, takefocus=True)
        self.model_entry.grid(row=1, column=1, sticky="ew", pady=self._px(2))
        ttk.Label(
            endpoint_box,
            text=self._t("api_key_env（可选）", "api_key_env (optional)"),
        ).grid(row=2, column=0, sticky="w", padx=(0, self._px(8)))
        self.api_key_env_entry = ttk.Entry(
            endpoint_box, textvariable=self.api_key_env_var, takefocus=True
        )
        self.api_key_env_entry.grid(row=2, column=1, sticky="ew", pady=self._px(2))
        ttk.Label(
            endpoint_box,
            text=self._t(
                "仅填写环境变量名，不填写密钥值；无需鉴权时留空。",
                "Enter only the environment variable name; leave blank when no key is required.",
            ),
            foreground=TOKENS.muted,
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(self._px(4), 0))

        assertion_box = ttk.LabelFrame(
            content,
            text=self._t("contains 断言", "contains assertion"),
            padding=self._px(8),
        )
        assertion_box.grid(row=4, column=0, sticky="ew", pady=(self._px(10), 0))
        assertion_box.columnconfigure(1, weight=1)
        ttk.Label(assertion_box, text=self._t("预期文本", "Expected text")).grid(
            row=0, column=0, sticky="w", padx=(0, self._px(8))
        )
        self.expected_entry = ttk.Entry(
            assertion_box, textvariable=self.expected_var, takefocus=True
        )
        self.expected_entry.grid(row=0, column=1, sticky="ew")

        output_box = ttk.LabelFrame(
            content,
            text=self._t("输出配置", "Output configuration"),
            padding=self._px(8),
        )
        output_box.grid(row=5, column=0, sticky="ew", pady=(self._px(10), 0))
        output_box.columnconfigure(0, weight=1)
        self.output_entry = ttk.Entry(output_box, textvariable=self.output_var, takefocus=True)
        self.output_entry.grid(row=0, column=0, sticky="ew")
        self.browse_output_button = ttk.Button(
            output_box,
            text=self._t("另存为…", "Save as…"),
            command=self.choose_output,
            takefocus=True,
        )
        self.browse_output_button.grid(row=0, column=1, padx=(self._px(6), 0))

        self.status_label = ttk.Label(
            content,
            textvariable=self.status_var,
            foreground=_STATUS_MUTED,
            wraplength=self._px(660),
            justify=tk.LEFT,
        )
        self.status_label.grid(row=6, column=0, sticky="ew", pady=(self._px(10), self._px(8)))
        self.status_label.bind(
            "<Configure>",
            lambda event: self.status_label.configure(wraplength=max(self._px(200), event.width)),
        )

        footer = ttk.Frame(outer)
        footer.grid(row=1, column=0, sticky="e", pady=(self._px(8), 0))
        self.cancel_button = ttk.Button(
            footer, text=self._t("取消", "Cancel"), command=self.close, takefocus=True
        )
        self.cancel_button.grid(row=0, column=0, padx=(0, self._px(8)))
        self.submit_button = ttk.Button(
            footer,
            text=self._t("创建项目", "Create project"),
            command=self.submit,
            takefocus=True,
        )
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
            raise ConfigError(
                f"Invalid path: {cleaned}" if self._language == "en" else f"无效路径：{cleaned}"
            ) from None

    def _set_output_value(self, path: Path) -> None:
        self._setting_output = True
        try:
            self.output_var.set(str(path))
        finally:
            self._setting_output = False

    def _on_output_changed(self, *_args: str) -> None:
        if not self._setting_output:
            self._auto_output = False

    def _on_field_changed(self, *_args: str) -> None:
        self._update_submit_state()

    def _fields_ready(self) -> bool:
        if not self.prompt_text or not self.prompt_text.strip():
            return False
        if not self.base_url_var.get().strip() or not self.model_var.get().strip():
            return False
        if not self.expected_var.get().strip() or not self.output_var.get().strip():
            return False
        return all(var.get().strip() for var in self.variable_vars.values())

    def _update_submit_state(self) -> None:
        if not hasattr(self, "submit_button"):
            return
        self.submit_button.state(["!disabled" if self._fields_ready() else "disabled"])

    def _on_prompt_focus_out(self, _event: object) -> None:
        text = self.prompt_var.get().strip()
        if not text:
            return
        try:
            path = self._resolve_path(
                text,
                empty_message=self._t("请选择提示词文件", "Choose a prompt file"),
            )
        except ConfigError:
            return
        if path != self._loaded_prompt_path:
            self.load_prompt(path)

    def choose_prompt(self) -> None:
        selected = filedialog.askopenfilename(
            parent=self,
            title=self._t("选择提示词文件", "Choose a prompt file"),
            filetypes=_prompt_types(self._language),
        )
        if selected:
            self.load_prompt(selected)

    def load_prompt(self, path: str | Path | None = None) -> bool:
        if path is not None:
            self.prompt_var.set(str(path))
        try:
            resolved = self._resolve_path(
                self.prompt_var.get(),
                empty_message=self._t("请选择提示词文件", "Choose a prompt file"),
            )
            text = read_prompt_text(resolved)
            if not text.strip():
                raise ConfigError(
                    f"提示词文件 {resolved} 不能为空"
                    if self._language != "en"
                    else f"Prompt file {resolved} is empty"
                )
        except ConfigError as exc:
            self.prompt_text = None
            self._loaded_prompt_path = None
            self.variables = ()
            self.variable_vars = {}
            self._rebuild_variable_rows()
            self.variable_hint_var.set(self._t("尚未识别变量。", "No variables detected yet."))
            self._set_status(str(exc), error=True)
            self._update_submit_state()
            return False

        previous_values = {name: var.get() for name, var in self.variable_vars.items()}
        variables = tuple(detect_variables(text))
        self.prompt_text = text
        self._loaded_prompt_path = resolved
        self.variables = variables
        self.variable_vars = {
            name: tk.StringVar(self, value=previous_values.get(name, "")) for name in variables
        }
        for variable in self.variable_vars.values():
            variable.trace_add("write", self._on_field_changed)
        self._rebuild_variable_rows()
        if variables:
            names = "、".join(variables) if self._language != "en" else ", ".join(variables)
            self.variable_hint_var.set(
                f"已识别 {len(variables)} 个变量：{names}"
                if self._language != "en"
                else f"Detected {len(variables)} variables: {names}"
            )
        else:
            self.variable_hint_var.set(
                self._t(
                    "未识别到 {{ variable }} 简单变量，可直接填写预期文本。",
                    "No simple {{ variable }} placeholders found; "
                    "enter the expected text directly.",
                )
            )
        if self._auto_output:
            self._set_output_value(resolved.parent / "gate.yaml")
        if variables:
            self._set_status(
                f"已读取提示词并识别 {len(variables)} 个变量。"
                if self._language != "en"
                else f"Prompt loaded and {len(variables)} variables detected.",
                error=False,
            )
        else:
            self._set_status(
                self._t("已读取提示词（无简单变量）。", "Prompt loaded (no simple variables)."),
                error=False,
            )
        self._update_submit_state()
        return True

    def _rebuild_variable_rows(self) -> None:
        for child in self.variables_frame.winfo_children():
            child.destroy()
        self.variable_entries = {}
        if not self.variables:
            ttk.Label(
                self.variables_frame,
                text=self._t("无需填写变量测试值。", "No variable test values required."),
                foreground=TOKENS.muted,
            ).grid(row=0, column=0, columnspan=2, sticky="w")
            return
        for row, name in enumerate(self.variables):
            ttk.Label(
                self.variables_frame,
                text=f"{{{{ {name} }}}}",
            ).grid(row=row, column=0, sticky="w", padx=(0, self._px(8)), pady=self._px(2))
            entry = ttk.Entry(
                self.variables_frame,
                textvariable=self.variable_vars[name],
                takefocus=True,
            )
            entry.grid(row=row, column=1, sticky="ew", pady=self._px(2))
            self.variable_entries[name] = entry
        self._update_submit_state()

    def choose_output(self) -> None:
        raw = self.output_var.get().strip()
        candidate = Path(raw).expanduser() if raw else self._base_dir / "gate.yaml"
        if not candidate.is_absolute():
            candidate = self._base_dir / candidate
        selected = filedialog.asksaveasfilename(
            parent=self,
            title=self._t("选择新建配置路径", "Choose new configuration path"),
            defaultextension=".yaml",
            initialdir=str(candidate.parent),
            initialfile=candidate.name,
            filetypes=_yaml_types(self._language),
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
                self.prompt_var.get(),
                empty_message=self._t("请选择提示词文件", "Choose a prompt file"),
            )
            if not self.load_prompt(prompt_path):
                return
            output_path = self._resolve_path(
                self.output_var.get(),
                empty_message=self._t("请填写输出配置路径", "Enter an output configuration path"),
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
        self._set_status(
            f"已创建配置：{created.config_path}"
            if self._language != "en"
            else f"Created configuration: {created.config_path}",
            error=False,
        )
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
