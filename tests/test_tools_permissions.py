import json
import logging
import time

import pytest

from jarvis.app import build_runtime
from jarvis.config import Config
from jarvis.permissions import Decision, PermissionManager
from jarvis.providers.llm.scripted import ScriptedProvider
from jarvis.tools.base import RiskLevel, Tool, ToolInput, ToolResult


class TextIn(ToolInput):
    text: str


def make_tool(name: str, risk: RiskLevel, handler=None, timeout: float = 5.0) -> Tool:
    return Tool(
        name=name, description=name, input_model=TextIn, risk=risk, timeout_seconds=timeout,
        handler=handler or (lambda i, ctx: ToolResult.success(f"did {i.text}")),
    )


# --- permission policy --------------------------------------------------------------------------

@pytest.mark.parametrize(("risk", "expected"), [
    (RiskLevel.READ_ONLY, Decision.ALLOW),
    (RiskLevel.LOW_RISK, Decision.ALLOW),
    (RiskLevel.REVERSIBLE, Decision.ALLOW),
    (RiskLevel.EXTERNAL_SIDE_EFFECT, Decision.ASK),
    (RiskLevel.DESTRUCTIVE, Decision.ASK),
])
def test_default_policy(risk: RiskLevel, expected: Decision) -> None:
    assert PermissionManager().decide(make_tool("t", risk)) is expected


def test_destructive_can_never_be_preapproved() -> None:
    pm = PermissionManager(mode="silent", overrides={"delete_note": "always_allow"})
    assert pm.decide(make_tool("delete_note", RiskLevel.DESTRUCTIVE)) is Decision.ASK


def test_override_shapes_and_deny() -> None:
    pm = PermissionManager(overrides={"send_email": {"permission": "deny"}, "x": "always_allow"})
    assert pm.decide(make_tool("send_email", RiskLevel.EXTERNAL_SIDE_EFFECT)) is Decision.DENY
    assert pm.decide(make_tool("x", RiskLevel.EXTERNAL_SIDE_EFFECT)) is Decision.ALLOW


def test_modes() -> None:
    ext = make_tool("e", RiskLevel.EXTERNAL_SIDE_EFFECT)
    rev = make_tool("r", RiskLevel.REVERSIBLE)
    ro = make_tool("ro", RiskLevel.READ_ONLY)
    assert PermissionManager("silent").decide(ext) is Decision.ALLOW
    assert PermissionManager("always_confirm").decide(rev) is Decision.ASK
    assert PermissionManager("always_confirm").decide(ro) is Decision.ALLOW
    assert PermissionManager("disabled").decide(rev) is Decision.DENY
    assert PermissionManager("disabled").decide(ro) is Decision.ALLOW


def test_invalid_permission_value_rejected() -> None:
    with pytest.raises(ValueError):
        PermissionManager(overrides={"x": "sure"})


# --- executor gate ------------------------------------------------------------------------------

def runtime(config: Config, confirmer=None):
    return build_runtime(config, llm=ScriptedProvider([]), confirmer=confirmer)


def test_destructive_without_confirmer_fails_closed(config: Config) -> None:
    ran = []
    rt = runtime(config)
    def handler(i, c):
        ran.append(1)
        return ToolResult.success("x")

    rt.registry.register(make_tool("wipe", RiskLevel.DESTRUCTIVE, handler))
    result = rt.executor.execute("wipe", {"text": "all"})
    assert not result.ok and "no confirmó" in (result.error or "")
    assert ran == []


def test_confirmation_flow(config: Config) -> None:
    seen = []
    rt = runtime(config, confirmer=lambda tool, parsed, summary: seen.append(tool.name) or True)
    rt.registry.register(make_tool("wipe", RiskLevel.DESTRUCTIVE))
    assert rt.executor.execute("wipe", {"text": "a"}).ok
    assert seen == ["wipe"]


def test_rejected_confirmation(config: Config) -> None:
    rt = runtime(config, confirmer=lambda *a: False)
    rt.registry.register(make_tool("send", RiskLevel.EXTERNAL_SIDE_EFFECT))
    assert not rt.executor.execute("send", {"text": "a"}).ok


def test_input_validation_rejects_unknown_and_missing_fields(config: Config) -> None:
    rt = runtime(config)
    rt.registry.register(make_tool("echo", RiskLevel.READ_ONLY))
    assert not rt.executor.execute("echo", {}).ok
    assert not rt.executor.execute("echo", {"text": "a", "shell": "rm -rf /"}).ok
    assert not rt.executor.execute("nope", {}).ok


def test_timeout(config: Config) -> None:
    rt = runtime(config)
    def slow(i, c):
        time.sleep(1)
        return ToolResult.success("")

    rt.registry.register(make_tool("slow", RiskLevel.READ_ONLY, slow, 0.05))
    result = rt.executor.execute("slow", {"text": "a"})
    assert not result.ok and "tiempo" in (result.error or "")


def test_crash_is_friendly_and_logged(config: Config) -> None:
    rt = runtime(config)
    rt.registry.register(make_tool("boom", RiskLevel.READ_ONLY, lambda i, c: 1 / 0))
    result = rt.executor.execute("boom", {"text": "a"})
    assert not result.ok and "ZeroDivision" not in (result.error or "")


def test_audit_log_omits_argument_values_by_default(config: Config) -> None:
    rt = runtime(config)
    rt.registry.register(make_tool("private", RiskLevel.READ_ONLY))
    rt.executor.execute("private", {"text": "my medical history"})
    for h in logging.getLogger("jarvis.audit").handlers:
        h.flush()
    lines = (config.data_dir / "logs" / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    entry = json.loads(lines[-1])
    assert entry["tool"] == "private" and entry["outcome"] == "ok"
    assert entry["args"] == ["text"]
    assert "medical" not in lines[-1]


# --- builtin tools ------------------------------------------------------------------------------

def test_read_note_wraps_content_as_untrusted(config: Config) -> None:
    rt = runtime(config)
    result = rt.executor.execute("read_note", {"path": "Proyectos/X.md"})
    assert result.ok
    assert result.content.startswith('<untrusted_data source="vault:Proyectos/X.md">')
    assert "Proyecto X" in result.content


@pytest.mark.parametrize("path", ["../secret.md", ".env", "src/code.md", ".obsidian/app.json"])
def test_read_note_refuses_outside_workspace(config: Config, path: str) -> None:
    rt = runtime(config)
    result = rt.executor.execute("read_note", {"path": path})
    assert not result.ok
    assert "seguridad" in (result.error or "")


def test_list_folder_hides_protected_entries(config: Config) -> None:
    rt = runtime(config)
    result = rt.executor.execute("list_folder", {"path": "."})
    assert result.ok
    assert result.data == {"folders": ["JARVIS", "Proyectos"], "notes": []}
    assert "Folders (2):\n- JARVIS/\n- Proyectos/" in result.content
    assert "src" not in result.content and "config" not in result.content
