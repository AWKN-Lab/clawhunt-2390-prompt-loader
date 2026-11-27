"""Mutation self-proof for the #2390 prompt template loader.

Each mutation disables one check in a throwaway temp copy of the repo and
runs the full pytest suite there; the suite MUST fail (exit != 0), which
proves the check is load-bearing rather than decorative.

M1: undeclared-variable check removed -> test_undeclared_variable_names_it
    must fail (a template using {{ ghost_var }} would load silently).
M2: required-variable check removed -> test_missing_required_variable_names_it
    must fail (rendering without a required variable would succeed).
M3: max_len truncation removed -> test_over_max_len_truncated_inside_delimiter_block
    must fail (an over-long value would render in full).
M4: safety_rules dropped from the system message ->
    test_system_contains_safety_rules_full_text must fail.
M5: version monotonicity check removed ->
    test_version_regression_raises must fail.
M6: feature_code registry check removed ->
    test_unknown_feature_code_raises must fail.
M7: delimiter escaping removed ->
    test_injected_end_marker_is_escaped must fail (an injected
    <<<END>>> would close the block early and add a 4th terminator).
M8: disk-max version check removed ->
    test_restart_new_loader_still_rejects_low_version must fail (a fresh
    Loader would load the low version from instance memory alone).
M9: partial path confinement (resolve check) removed ->
    test_partial_symlink_escape_rejected_at_render must fail (a symlink
    pointing outside prompts/partials/ would render).
M10: partial name whitelist removed ->
    test_partial_dotdot_name_rejected_at_load must fail (a ".." partial
    name would load silently).
M11: escape-then-truncate order restored ->
    test_m11_raw_within_max_len_not_truncated_after_escape must fail
    (a raw input within max_len would be truncated once escaping
    expanded it past max_len).
M12: version scan rebound to the caller-supplied path.parent ->
    test_m12_old_copy_in_other_dir_still_rejected must fail (an old
    template copied into another same-named directory would load).

Run: python3 scripts/mutation_check.py [python]
Exit 0 only if all 12 mutations are caught.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".venv", "__pycache__", ".pytest_cache", ".tmp-pip", "evidence"}

MUTATIONS = [
    (
        "M1",
        "undeclared-variable check removed",
        '''            raise TemplateLoadError(
                "模板正文使用了未声明变量："
                + "、".join(undeclared)
                + "，请在 YAML 头部 variables 中声明"
            )''',
        '''            pass  # MUTATED M1''',
    ),
    (
        "M2",
        "required-variable check removed",
        '''                    raise MissingVariableError(
                        f"缺少必填变量：{spec.name}，请提供该变量的值后再渲染"
                    )''',
        '''                    wrapped[spec.name] = ""  # MUTATED M2''',
    ),
    (
        "M3",
        "max_len truncation removed",
        '''                truncated = raw[: int(spec.max_len)]''',
        '''                truncated = raw  # MUTATED M3''',
    ),
    (
        "M4",
        "safety_rules dropped from system message",
        '''        segments = [safety_text]''',
        '''        segments = []  # MUTATED M4''',
    ),
    (
        "M5",
        "version monotonicity check removed",
        '''            raise VersionRegressionError(
                f"同一 template_id 版本号须单调递增：{template_id} 磁盘最高版本为 v{seen}，"
                f"当前 v{version} 不是更新版本"
            )''',
        '''            pass  # MUTATED M5''',
    ),
    (
        "M6",
        "feature_code registry check removed",
        '''            raise TemplateLoadError(
                f"feature_code 未登记：{feature_code}，已登记功能为 "
                + "、".join(sorted(REGISTERED_FEATURES))
            )''',
        '''            pass  # MUTATED M6''',
    ),
    (
        "M7",
        "delimiter escaping removed",
        '''            display = _escape_delimiters(truncated)''',
        '''            display = truncated  # MUTATED M7''',
    ),
    (
        "M8",
        "disk-max version check removed",
        '''        seen = self.disk_max_version(template_id)''',
        '''        seen = None  # MUTATED M8''',
    ),
    (
        "M9",
        "partial path confinement removed",
        '''    if not path.is_relative_to(base):
        raise TemplateLoadError(f"共享片段路径超出 partials 目录：{name}（{path}）")''',
        '''    pass  # MUTATED M9''',
    ),
    (
        "M10",
        "partial name whitelist removed",
        '''    if not PARTIAL_NAME_RE.match(name):
        raise TemplateLoadError(
            f"共享片段名称不合法：{name!r}，只允许字母、数字、下划线、连字符，"
            "不能含 ..、/、\\\\ 或以此开头的绝对路径"
        )''',
        '''    pass  # MUTATED M10''',
    ),
    (
        "M11",
        "escape-then-truncate order restored (M11)",
        '''            display = _escape_delimiters(truncated)''',
        '''            display = _escape_delimiters(raw)  # MUTATED M11
            if spec.max_len is not None and len(display) > int(spec.max_len):
                display = display[: int(spec.max_len)]''',
    ),
    (
        "M12",
        "version scan rebound to caller path.parent (M12)",
        '''        seen = self.disk_max_version(template_id)''',
        '''        seen = max(_scan_versions(path.parent), default=None)  # MUTATED M12''',
    ),
]


def copy_tree(dst: Path) -> None:
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)


def main() -> int:
    py = sys.argv[1] if len(sys.argv) > 1 else sys.executable
    if "/" in py:
        py = str(Path(py).resolve())  # temp-dir runs need an absolute path
    loader_path = ROOT / "src" / "loader.py"
    source = loader_path.read_text(encoding="utf-8")
    caught = 0
    for name, desc, old, new in MUTATIONS:
        assert source.count(old) == 1, f"{name}: anchor not unique/found: {old[:60]!r}"
        with tempfile.TemporaryDirectory(prefix="clawhunt-2390-mut-") as tmp:
            dst = Path(tmp) / "repo"
            copy_tree(dst)
            mutated = (dst / "src" / "loader.py").read_text(encoding="utf-8")
            (dst / "src" / "loader.py").write_text(
                mutated.replace(old, new), encoding="utf-8"
            )
            proc = subprocess.run(
                [py, "-m", "pytest", "-q", "tests/"],
                cwd=dst,
                capture_output=True,
                text=True,
                timeout=300,
            )
            if proc.returncode != 0:
                caught += 1
                print(f"{name} CAUGHT ({desc}): pytest exit {proc.returncode}")
            else:
                print(f"{name} NOT CAUGHT ({desc}): pytest passed on mutated code!")
    print(f"MUTATION CHECK: {'PASS' if caught == len(MUTATIONS) else 'FAIL'} "
          f"({caught}/{len(MUTATIONS)} mutations caught)")
    return 0 if caught == len(MUTATIONS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
