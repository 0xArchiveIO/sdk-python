"""REST client identification. Never send raw agent environment values."""

from __future__ import annotations

import os
import platform
import re
import sys

_AGENT_IDS = {
    "claude-code", "cursor", "codex", "gemini-cli", "opencode", "augment",
    "replit", "devin", "windsurf", "copilot",
}
_ALIASES = {
    "claude": "claude-code",
    "cursor-cli": "cursor",
    "gemini": "gemini-cli",
    "augment-cli": "augment",
    "github-copilot": "copilot",
    "github-copilot-cli": "copilot",
}


def _detect_agent() -> str | None:
    # Environment signals from @vercel/detect-agent; no filesystem probing.
    get = os.getenv
    if get("DO_NOT_TRACK") == "1" or get("OXARCHIVE_NO_AGENT_DETECT") == "1":
        return None
    name = get("AI_AGENT", "").strip().lower()
    if name:
        return name if name in _AGENT_IDS else _ALIASES.get(name, "other")
    if (
        get("CURSOR_TRACE_ID")
        or get("CURSOR_AGENT")
        or get("CURSOR_EXTENSION_HOST_ROLE") == "agent-exec"
    ):
        return "cursor"
    if get("GEMINI_CLI"):
        return "gemini-cli"
    if get("CODEX_SANDBOX") or get("CODEX_CI") or get("CODEX_THREAD_ID"):
        return "codex"
    if get("AUGMENT_AGENT"):
        return "augment"
    if get("OPENCODE") == "1" or get("OPENCODE_CLIENT"):
        return "opencode"
    if (get("CLAUDECODE") or get("CLAUDE_CODE")) and not get("CLAUDE_CODE_IS_COWORK"):
        return "claude-code"
    if get("COPILOT_CLI") or get("COPILOT_AGENT_SESSION_ID"):
        return "copilot"
    return None


def build_user_agent(integration: str | None) -> str:
    from . import __version__

    arch = re.sub(r"[^a-z0-9._-]", "", platform.machine().lower()) or "unknown"
    ua = (
        f"0xarchive-sdk-python/{__version__} "
        f"(python/{platform.python_version()}; {sys.platform}/{arch})"
    )
    agent = _detect_agent()
    if agent:
        ua += f" agent/{agent}"
    if integration is None:
        integration = os.getenv("OXARCHIVE_INTEGRATION", "")
    tag = re.sub(r"[^a-zA-Z0-9._-]", "", integration)[:40].lower()
    return f"{ua} integration/{tag}" if tag else ua
