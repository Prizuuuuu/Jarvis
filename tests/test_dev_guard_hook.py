"""The Claude Code guard hook is part of the security posture, so it is tested like code."""

import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "guard", Path(__file__).resolve().parents[1] / ".claude" / "hooks" / "guard.py"
)
assert _spec and _spec.loader
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


def test_blocks_secret_in_source() -> None:
    payload = {"tool_name": "Write", "tool_input": {
        "file_path": "src/x.py", "content": 'KEY = "sk-ant-api03-AAAAAAAAAAAAAAAAAAAA"'}}
    assert guard.check(payload)


def test_allows_secret_in_dotenv_and_empty_example() -> None:
    assert guard.check({"tool_name": "Write", "tool_input": {
        "file_path": "D:/v/.env", "content": "FISH_API_KEY=abcdefghijklmnop"}}) is None
    assert guard.check({"tool_name": "Write", "tool_input": {
        "file_path": ".env.example", "content": "FISH_API_KEY=\nANTHROPIC_API_KEY="}}) is None


@pytest.mark.parametrize("cmd", [
    "rm -rf JARVIS", "Remove-Item -Recurse -Force notes", "git push --force", "git reset --hard",
    "git add .env", "rmdir /s Proyectos",
])
def test_blocks_dangerous_commands(cmd: str) -> None:
    assert guard.check({"tool_name": "Bash", "tool_input": {"command": cmd}})


@pytest.mark.parametrize("cmd", ["git status", "uv run pytest", "git add .env.example", "rm build.log"])
def test_allows_normal_commands(cmd: str) -> None:
    assert guard.check({"tool_name": "Bash", "tool_input": {"command": cmd}}) is None
