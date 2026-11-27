"""Tests for the S5-OPS-003 prompt template loader (AC 1-4)."""
from __future__ import annotations

from pathlib import Path

import pytest

from src.loader import (
    Loader,
    MissingVariableError,
    RenderError,
    TemplateLoadError,
    VersionRegressionError,
)

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "prompts" / "ops" / "ops_welcome"
SAFETY = (ROOT / "prompts" / "partials" / "safety_rules.md").read_text(encoding="utf-8")
VALUES = {"member_name": "虚构会员企业A", "event_name": "虚构春季交流会", "note": "虚构补充说明"}


def write_template(tmp_path, name, header, body):
    d = tmp_path / "prompts" / "ops" / "ops_welcome"
    (ROOT / "prompts" / "partials").mkdir(exist_ok=True)
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text(f"---\n{header}\n---\n{body}\n", encoding="utf-8")
    return p


BASE_HEADER = """template_id: ops_welcome
version: 1
feature_code: ops_welcome
schema_id: ops-welcome-v1
variables:
  - name: member_name
    type: string
    required: true
    max_len: 20
  - name: event_name
    type: string
    required: true
    max_len: 30
partials:
  - brand_voice
  - safety_rules"""


def test_load_v1_ok():
    loader = Loader(ROOT)
    tpl = loader.load(TEMPLATES / "v1.md")
    assert tpl.template_id == "ops_welcome"
    assert tpl.version == 1
    assert tpl.feature_code == "ops_welcome"
    assert tpl.schema_id == "ops-welcome-v1"
    assert [v.name for v in tpl.variables] == ["member_name", "event_name", "note"]
    assert tpl.partials == ["brand_voice", "safety_rules"]


def test_load_v2_after_v1_ok():
    loader = Loader(ROOT)
    loader.load(TEMPLATES / "v1.md")
    tpl = loader.load(TEMPLATES / "v2.md")
    assert tpl.version == 2


def test_version_regression_raises():
    loader = Loader(ROOT)
    loader.load(TEMPLATES / "v2.md")
    with pytest.raises(VersionRegressionError, match="单调递增"):
        loader.load(TEMPLATES / "v1.md")


def test_version_order_scan_clean():
    loader = Loader(ROOT)
    assert loader.check_version_order(ROOT / "prompts" / "ops") == []


def test_undeclared_variable_names_it(tmp_path):
    loader = Loader(tmp_path)
    p = write_template(tmp_path, "v1.md", BASE_HEADER, "活动 {{ ghost_var }} 请确认。")
    with pytest.raises(TemplateLoadError, match="ghost_var"):
        loader.load(p)


def test_declared_but_unused_variable_raises(tmp_path):
    loader = Loader(tmp_path)
    header = BASE_HEADER.replace("partials:", "  - name: unused_var\n    type: string\n    required: false\n    max_len: 10\npartials:")
    p = write_template(tmp_path, "v1.md", header, "活动 {{ event_name }} 请确认 {{ member_name }}。")
    with pytest.raises(TemplateLoadError, match="unused_var"):
        loader.load(p)


def test_unknown_feature_code_raises(tmp_path):
    loader = Loader(tmp_path)
    header = BASE_HEADER.replace("feature_code: ops_welcome", "feature_code: ops_unknown")
    p = write_template(tmp_path, "v1.md", header, "活动 {{ event_name }} 请确认 {{ member_name }}。")
    with pytest.raises(TemplateLoadError, match="ops_unknown"):
        loader.load(p)


def test_missing_header_field_raises(tmp_path):
    loader = Loader(tmp_path)
    header = BASE_HEADER.replace("schema_id: ops-welcome-v1\n", "")
    p = write_template(tmp_path, "v1.md", header, "活动 {{ event_name }} 请确认 {{ member_name }}。")
    with pytest.raises(TemplateLoadError, match="schema_id"):
        loader.load(p)


def test_filename_version_mismatch_raises(tmp_path):
    loader = Loader(tmp_path)
    p = write_template(tmp_path, "v2.md", BASE_HEADER, "活动 {{ event_name }} 请确认 {{ member_name }}。")
    with pytest.raises(TemplateLoadError, match="v2.md"):
        loader.load(p)


def test_render_returns_two_messages():
    loader = Loader(ROOT)
    tpl = loader.load(TEMPLATES / "v1.md")
    result = loader.render(tpl, VALUES)
    assert [m["role"] for m in result.messages] == ["system", "user"]
    assert "虚构会员企业A" in result.messages[1]["content"]
    assert "虚构春季交流会" in result.messages[1]["content"]


def test_missing_required_variable_names_it():
    loader = Loader(ROOT)
    tpl = loader.load(TEMPLATES / "v1.md")
    with pytest.raises(MissingVariableError, match="event_name"):
        loader.render(tpl, {"member_name": "虚构会员企业A"})


def test_optional_variable_may_be_missing():
    loader = Loader(ROOT)
    tpl = loader.load(TEMPLATES / "v1.md")
    result = loader.render(tpl, {"member_name": "虚构会员企业A", "event_name": "虚构春季交流会"})
    assert result.messages[1]["content"]


def test_over_max_len_truncated_inside_delimiter_block():
    loader = Loader(ROOT)
    tpl = loader.load(TEMPLATES / "v1.md")
    long_name = "虚构会员企业名称超过二十字上限的测试文本内容"
    assert len(long_name) > 20
    result = loader.render(tpl, {**VALUES, "member_name": long_name})
    user_text = result.messages[1]["content"]
    assert long_name not in user_text
    assert "<<<INPUT member_name>>>" + long_name[:20] + "<<<END>>>" in user_text
    assert result.truncations == [
        {"variable": "member_name", "max_len": 20, "original_len": len(long_name), "truncated_to": 20}
    ]


def test_exact_max_len_not_truncated():
    loader = Loader(ROOT)
    tpl = loader.load(TEMPLATES / "v1.md")
    name20 = "虚构会员企业A0123456789012"
    assert len(name20) == 20
    result = loader.render(tpl, {**VALUES, "member_name": name20})
    assert result.truncations == []
    assert "<<<INPUT member_name>>>" + name20 + "<<<END>>>" in result.messages[1]["content"]


def test_system_contains_safety_rules_full_text():
    loader = Loader(ROOT)
    tpl = loader.load(TEMPLATES / "v1.md")
    result = loader.render(tpl, VALUES)
    assert SAFETY in result.messages[0]["content"]
    assert "不编造数据" in result.messages[0]["content"]
    assert "不得直接对外发送" in result.messages[0]["content"]


def test_system_contains_brand_voice():
    loader = Loader(ROOT)
    tpl = loader.load(TEMPLATES / "v1.md")
    result = loader.render(tpl, VALUES)
    assert "会员企业" in result.messages[0]["content"]
    assert "不用极限词" in result.messages[0]["content"]


def test_user_values_wrapped_in_delimiter_blocks():
    loader = Loader(ROOT)
    tpl = loader.load(TEMPLATES / "v1.md")
    result = loader.render(tpl, VALUES)
    user_text = result.messages[1]["content"]
    assert "<<<INPUT member_name>>>虚构会员企业A<<<END>>>" in user_text
    assert "<<<INPUT event_name>>>虚构春季交流会<<<END>>>" in user_text


def test_integer_type_rejected_when_not_numeric(tmp_path):
    loader = Loader(tmp_path)
    header = """template_id: ops_welcome
version: 1
feature_code: ops_welcome
schema_id: ops-welcome-v1
variables:
  - name: headcount
    type: integer
    required: true
partials:
  - brand_voice
  - safety_rules"""
    p = write_template(tmp_path, "v1.md", header, "人数 {{ headcount }} 人。")
    tpl = loader.load(p)
    with pytest.raises(RenderError, match="须为整数"):
        loader.render(tpl, {"headcount": "很多"})


def test_sandbox_blocks_dunder_access():
    loader = Loader(ROOT)
    tpl = loader.load(TEMPLATES / "v1.md")
    evil = loader._env.from_string("{{ ''.__class__.__mro__ }}")
    with pytest.raises(Exception):
        evil.render({})


def test_render_v2_mentions_confirmation():
    loader = Loader(ROOT)
    tpl = loader.load(TEMPLATES / "v2.md")
    result = loader.render(tpl, VALUES)
    assert "待确认" in result.messages[1]["content"]
