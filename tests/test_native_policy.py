"""Plan §5.5: what Prism does when the harness already implements a module."""

import pytest

from prism.adapters.base import CLAUDE_CODE, PI, native_overlaps, native_overrides
from prism.core.runtime import Runtime
from prism.core.types import Capability

ALL = set(Capability)


def test_claude_code_declares_the_native_features_the_matrix_measured():
    overlapped = {f.overlaps for f in CLAUDE_CODE.native}
    assert {"m1a_tool_router", "m2_masking", "m3_delegate", "m4_offload"} <= overlapped
    assert [f.name for f in native_overlaps("pi", "m4_offload")] == [PI.native[1].name]
    assert native_overlaps("proxy_only", "m4_offload") == []


def test_defer_skips_the_module_only_where_the_harness_overlaps(make_session):
    mods = {"m4_offload": {"variant": "dedupe", "native": "defer"},
            "m5_result_cache": {"native": "defer"}}  # no native result cache anywhere
    s = make_session(modules=mods)
    s.harness = "claude_code"
    rt = Runtime.build(s, ALL, layer="tool")
    assert [m.name for m in rt.modules] == ["m5_result_cache"]
    assert rt.deferred == [("m4_offload", [native_overlaps("claude_code", "m4_offload")[0].name])]
    rt.report_unavailable()
    ev = s.store.events(s.run_id, "module_deferred")
    assert ev[0]["module"] == "m4_offload" and ev[0]["data"]["harness"] == "claude_code"
    s2 = make_session(modules=mods, run_id="run2")  # a harness without the feature runs it
    s2.harness = "proxy_only"
    assert {m.name for m in Runtime.build(s2, ALL, layer="tool").modules} == {"m4_offload", "m5_result_cache"}


def test_combine_is_the_default_and_override_turns_the_native_feature_off(make_session):
    s = make_session(modules={"m4_offload": {"variant": "dedupe"}})
    s.harness = "claude_code"
    assert [m.name for m in Runtime.build(s, ALL, layer="tool").modules] == ["m4_offload"]
    env, manual = native_overrides({"m1a_tool_router": {"native": "override"},
                                    "m2_masking": {"native": "override"},
                                    "m4_offload": {"native": "override"},
                                    "m3_delegate": {"native": "combine"}}, "claude_code")
    assert env == {"ENABLE_TOOL_SEARCH": "false", "DISABLE_AUTO_COMPACT": "1"}
    assert len(manual) == 1 and manual[0].startswith("m4_offload")  # offload can't be switched off
    assert native_overrides({"m4_offload": {"native": "override", "enabled": False}}, "claude_code") == ({}, [])


def test_unknown_policy_is_rejected(make_session):
    s = make_session(modules={"m4_offload": {"native": "sometimes"}})
    s.harness = "claude_code"
    with pytest.raises(ValueError, match="native policy"):
        Runtime.build(s, ALL, layer="tool")
