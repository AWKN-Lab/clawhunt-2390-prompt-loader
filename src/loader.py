"""Prompt template loader for ClawHunt #2390 (S5-OPS-003).

Implements the task spec: versioned template files under
``prompts/ops/<template_id>/v<version>.md`` with a YAML header, Jinja2
``SandboxedEnvironment`` + ``StrictUndefined`` rendering, load-time
validation, ``<<<INPUT <name>>>>`` / ``<<<END>>>`` delimiter blocks with
``max_len`` truncation, and the two shared partials ``brand_voice`` and
``safety_rules``.  ``render()`` returns exactly ``[system, user]`` messages;
the system message always carries the full ``safety_rules`` text.

Security posture (GPT round 25, M7-M9):

- M7 delimiter injection: user values are escaped before wrapping, so a
  value containing ``<<<END>>>`` or ``<<<INPUT ...>>>`` cannot close or
  open a delimiter block (escape, not reject).
- M11 truncation-before-escape: length is measured on the RAW input.
  A value is truncated to max_len first, then the truncated piece is
  escaped; escape expansion (``<<<`` -> ``<< <``) never counts toward
  max_len, so a raw input within max_len is never truncated, and the
  truncation record keeps original_len (raw) and truncated_to (raw
  length after truncation).
- M8 disk version check: the highest version is read from the disk
  directory ``prompts/ops/<template_id>/`` on every load (numeric sort,
  so v10 > v2); loading a lower version fails even for a fresh Loader
  instance after a restart.  The check scope is one template_id's on-disk
  versions; no in-memory state is consulted.
- M12 canonical version directory: the version scan is bound to the
  canonical template directory under the Loader root
  (``<root>/prompts/ops/<template_id>/``), never to the directory of
  the path the caller passed to load(). Copying an old template into
  another same-named directory therefore cannot bypass the check.
- M9 partial path confinement: partial names must match a whitelist
  (letters, digits, underscore, hyphen); the resolved read path must stay
  inside ``prompts/partials/``.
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
# M9: partial names allow only letters, digits, underscore, hyphen, and
# must start with a letter or digit (no "..", "/", "\\" or absolute paths).
PARTIAL_NAME_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]*\Z")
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


def _escape_delimiters(value: str) -> str:
    """M7: escape delimiter markers inside a user value.

    口径：转义（非拒绝）。把值里的 ``<<<`` 写成 ``<< <``，使值中自带的
    ``<<<END>>>`` 与 ``<<<INPUT ...>>>`` 无法闭合或开启分隔块；渲染结果
    里只剩模板自身的 ``<<<INPUT 名称>>>`` 与结尾的 ``<<<END>>>``。
    """
    return value.replace("<<<", "<< <")


def _validate_partial_name(name: str) -> None:
    """M9: reject partial names outside the whitelist."""
    if not PARTIAL_NAME_RE.match(name):
        raise TemplateLoadError(
            f"共享片段名称不合法：{name!r}，只允许字母、数字、下划线、连字符，"
            "不能含 ..、/、\\ 或以此开头的绝对路径"
        )


def _scan_versions(directory: Path) -> list[int]:
    """M8: versions present in a template directory, numerically sorted.

    Numeric sort (not lexicographic), so v10 sorts after v2.
    """
    if not directory.is_dir():
        return []
    versions = []
    for path in directory.iterdir():
        match = VERSION_FILE_RE.match(path.name)
        if match and path.is_file():
            versions.append(int(match.group(1)))
    return sorted(versions)


def _load_partial(root: Path, name: str) -> str:
    _validate_partial_name(name)
    base = (root / "prompts" / "partials").resolve()
    path = (base / f"{name}.md").resolve()
    if not path.is_relative_to(base):
        raise TemplateLoadError(f"共享片段路径超出 partials 目录：{name}（{path}）")
    if not path.is_file():
        raise TemplateLoadError(f"共享片段不存在：{name}（{path}）")
    return path.read_text(encoding="utf-8")


class Loader:
    """Loads and renders versioned ops prompt templates."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self._env = SandboxedEnvironment(undefined=StrictUndefined)

    def disk_max_version(self, template_id: str) -> int | None:
        """M8/M12: highest on-disk version for a template_id (numeric max).

        M12: the scan is always bound to the canonical directory under
        this Loader's root (``<root>/prompts/ops/<template_id>/``). The
        caller cannot redirect it by passing a path in another
        directory; there is deliberately no directory parameter.
        Returns None when no ``v<digits>.md`` file exists there.
        """
        versions = _scan_versions(self.root / "prompts" / "ops" / template_id)
        return max(versions) if versions else None

    def list_versions(self, template_id: str) -> list[int]:
        """M8: on-disk versions for a template_id, numerically sorted."""
        return _scan_versions(self.root / "prompts" / "ops" / template_id)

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
        # M12: version check is bound to the canonical directory under
        # this Loader's root, never to path.parent: an old template
        # copied into another same-named directory cannot bypass it.
        seen = self.disk_max_version(template_id)
        if seen is not None and version < seen:
            raise VersionRegressionError(
                f"同一 template_id 版本号须单调递增：{template_id} 磁盘最高版本为 v{seen}，"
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
        for name in partials:
            _validate_partial_name(name)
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
        """Scan a templates dir; return errors if any version order breaks.

        Versions are collected with numeric sort (M8: v10 after v2), so the
        only failure this scan can report is a duplicated version number.
        """
        errors: list[str] = []
        templates_dir = Path(templates_dir)
        if not templates_dir.is_dir():
            return [f"模板目录不存在：{templates_dir}"]
        for sub in sorted(templates_dir.iterdir()):
            if not sub.is_dir():
                continue
            versions = _scan_versions(sub)
            if len(versions) != len(set(versions)):
                errors.append(f"{sub.name} 版本号重复：{versions}")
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
            # M11: length is measured on the RAW input. Truncate first,
            # then escape the truncated piece: escape expansion never
            # counts toward max_len, and the truncation record keeps
            # the raw lengths (original_len / truncated_to).
            raw = str(value)
            truncated = raw
            if spec.max_len is not None and len(raw) > int(spec.max_len):
                truncated = raw[: int(spec.max_len)]
                truncations.append(
                    {
                        "variable": spec.name,
                        "max_len": int(spec.max_len),
                        "original_len": len(raw),
                        "truncated_to": len(truncated),
                    }
                )
            display = _escape_delimiters(truncated)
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
