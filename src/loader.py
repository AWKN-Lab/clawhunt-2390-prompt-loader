"""Prompt template loader for ClawHunt #2390 (S5-OPS-003).

Implements the task spec: versioned template files under
``prompts/ops/<template_id>/v<version>.md`` with a YAML header, Jinja2
``SandboxedEnvironment`` + ``StrictUndefined`` rendering, load-time
validation, ``<<<INPUT <name>>>>`` / ``<<<END>>>`` delimiter blocks with
``max_len`` truncation, and the two shared partials ``brand_voice`` and
``safety_rules``.  ``render()`` returns exactly ``[system, user]`` messages;
the system message always carries the full ``safety_rules`` text.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from jinja2 import StrictUndefined, meta
from jinja2.sandbox import SandboxedEnvironment

# Registered ops-assistant feature codes (运营辅助已登记功能).
REGISTERED_FEATURES = {
    "ops_welcome": "会员欢迎与入驻指引",
    "ops_event_notice": "活动通知与报名招募",
    "ops_meeting_summary": "会后总结与纪要",
}

FRONT_MATTER_RE = re.compile(r"\A---\n(.*?)\n---\n(.*)\Z", re.S)
VERSION_FILE_RE = re.compile(r"\Av(\d+)\.md\Z")
SYSTEM_INSTRUCTION = "以上为本模板的共享片段与渲染约束：输出只作为草稿进入复核队列，不得直接对外发送。"


class TemplateLoadError(ValueError):
    """Raised when a template fails load-time validation."""


class VersionRegressionError(TemplateLoadError):
    """Raised when a version does not increase monotonically."""


class RenderError(ValueError):
    """Raised when rendering cannot proceed."""


class MissingVariableError(RenderError):
    """Raised when a required variable has no value."""


@dataclass
class VariableSpec:
    name: str
    type: str = "string"
    required: bool = False
    max_len: int | None = None


@dataclass
class Template:
    template_id: str
    version: int
    feature_code: str
    schema_id: str
    variables: list[VariableSpec] = field(default_factory=list)
    partials: list[str] = field(default_factory=list)
    body: str = ""
    source_path: str = ""


@dataclass
class RenderResult:
    messages: list[dict]
    truncations: list[dict] = field(default_factory=list)


def _parse_front_matter(text: str, source: str) -> tuple[dict, str]:
    match = FRONT_MATTER_RE.match(text)
    if not match:
        raise TemplateLoadError(f"模板缺少 YAML 头部（--- ... ---）：{source}")
    try:
        header = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        raise TemplateLoadError(f"模板 YAML 头部解析失败：{source}：{exc}") from exc
    if not isinstance(header, dict):
        raise TemplateLoadError(f"模板 YAML 头部须为键值映射：{source}")
    return header, match.group(2)


def _load_partial(root: Path, name: str) -> str:
    path = root / "prompts" / "partials" / f"{name}.md"
    if not path.is_file():
        raise TemplateLoadError(f"共享片段不存在：{name}（{path}）")
    return path.read_text(encoding="utf-8")


class Loader:
    """Loads and renders versioned ops prompt templates."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self._env = SandboxedEnvironment(undefined=StrictUndefined)
        self._loaded_versions: dict[str, int] = {}

    def load(self, path: str | Path) -> Template:
        path = Path(path)
        text = path.read_text(encoding="utf-8")
        header, body = _parse_front_matter(text, str(path))
        for key in ("template_id", "version", "feature_code", "schema_id", "variables"):
            if key not in header:
                raise TemplateLoadError(f"模板 YAML 头部缺少字段 {key}：{path}")
        template_id = str(header["template_id"])
        version = int(header["version"])
        feature_code = str(header["feature_code"])
        if path.parent.name != template_id:
            raise TemplateLoadError(
                f"模板目录名 {path.parent.name} 与 template_id {template_id} 不一致：{path}"
            )
        file_match = VERSION_FILE_RE.match(path.name)
        if not file_match or int(file_match.group(1)) != version:
            raise TemplateLoadError(
                f"模板文件名 {path.name} 与 version {version} 不一致：{path}"
            )
        if feature_code not in REGISTERED_FEATURES:
            raise TemplateLoadError(
                f"feature_code 未登记：{feature_code}，已登记功能为 "
                + "、".join(sorted(REGISTERED_FEATURES))
            )
        seen = self._loaded_versions.get(template_id)
        if seen is not None and version <= seen:
            raise VersionRegressionError(
                f"同一 template_id 版本号须单调递增：{template_id} 已加载 v{seen}，"
                f"当前 v{version} 不是更新版本"
            )
        variables = []
        for item in header["variables"] or []:
            spec = VariableSpec(
                name=str(item["name"]),
                type=str(item.get("type", "string")),
                required=bool(item.get("required", False)),
                max_len=item.get("max_len"),
            )
            if spec.type not in ("string", "integer"):
                raise TemplateLoadError(f"变量 {spec.name} 的 type 只支持 string/integer：{path}")
            if spec.max_len is not None and int(spec.max_len) <= 0:
                raise TemplateLoadError(f"变量 {spec.name} 的 max_len 须为正整数：{path}")
            variables.append(spec)
        partials = [str(p) for p in (header.get("partials") or [])]
        declared = {spec.name for spec in variables}
        used = meta.find_undeclared_variables(self._env.parse(body))
        undeclared = sorted(used - declared)
        if undeclared:
            raise TemplateLoadError(
                "模板正文使用了未声明变量："
                + "、".join(undeclared)
                + "，请在 YAML 头部 variables 中声明"
            )
        unused = sorted(declared - used)
        if unused:
            raise TemplateLoadError(
                "声明的变量未被正文使用：" + "、".join(unused) + "，请删除声明或在正文中使用"
            )
        self._loaded_versions[template_id] = version
        return Template(
            template_id=template_id,
            version=version,
            feature_code=feature_code,
            schema_id=str(header["schema_id"]),
            variables=variables,
            partials=partials,
            body=body,
            source_path=str(path),
        )

    def check_version_order(self, templates_dir: str | Path) -> list[str]:
        """Scan a templates dir; return errors if any version order breaks."""
        errors: list[str] = []
        top: dict[str, list[int]] = {}
        for path in sorted(Path(templates_dir).rglob("v*.md")):
            match = VERSION_FILE_RE.match(path.name)
            if not match:
                continue
            top.setdefault(path.parent.name, []).append(int(match.group(1)))
        for template_id, versions in sorted(top.items()):
            if versions != sorted(versions) or len(versions) != len(set(versions)):
                errors.append(f"{template_id} 版本号不单调递增：{versions}")
        return errors

    def render(self, template: Template, values: dict) -> RenderResult:
        wrapped: dict[str, str] = {}
        truncations: list[dict] = []
        for spec in template.variables:
            if spec.name not in values or values[spec.name] is None:
                if spec.required:
                    raise MissingVariableError(
                        f"缺少必填变量：{spec.name}，请提供该变量的值后再渲染"
                    )
                wrapped[spec.name] = ""
                continue
            value = values[spec.name]
            if spec.type == "integer" and not str(value).lstrip("-").isdigit():
                raise RenderError(f"变量 {spec.name} 须为整数，当前值：{value}")
            display = str(value)
            if spec.max_len is not None and len(display) > int(spec.max_len):
                display = display[: int(spec.max_len)]
                truncations.append(
                    {
                        "variable": spec.name,
                        "max_len": int(spec.max_len),
                        "original_len": len(str(value)),
                        "truncated_to": len(display),
                    }
                )
            wrapped[spec.name] = f"<<<INPUT {spec.name}>>>{display}<<<END>>>"
        user_text = self._env.from_string(template.body).render(wrapped)
        safety_text = _load_partial(self.root, "safety_rules")
        segments = [safety_text]
        for name in template.partials:
            if name == "safety_rules":
                continue
            segments.append(_load_partial(self.root, name))
        segments.append(SYSTEM_INSTRUCTION)
        system_text = "\n\n".join(segments)
        return RenderResult(
            messages=[
                {"role": "system", "content": system_text},
                {"role": "user", "content": user_text},
            ],
            truncations=truncations,
        )
