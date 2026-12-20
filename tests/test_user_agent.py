import platform
import sys
from unittest.mock import patch

import pytest

from oxarchive import Client, __version__


async def test_user_agent() -> None:
    env = {"CODEX_THREAD_ID": "private", "OXARCHIVE_INTEGRATION": "env"}
    with patch.dict("os.environ", env, clear=True):
        client = Client(api_key="test", integration="My._-App /\r\n!")
        expected = (
            f"0xarchive-sdk-python/{__version__} (python/{platform.python_version()}; "
            f"{sys.platform}/{platform.machine().lower()}) agent/codex integration/my._-app"
        )
        assert client._http.client.build_request("GET", "/").headers["user-agent"] == expected
        assert client._http.async_client.build_request("GET", "/").headers["user-agent"] == expected
        await client.aclose()
        with Client(api_key="test", user_agent="mine/2") as custom:
            assert custom._http.client.headers["user-agent"] == "mine/2"


@pytest.mark.parametrize("flag", ["DO_NOT_TRACK", "OXARCHIVE_NO_AGENT_DETECT"])
def test_detection_opt_out(flag: str) -> None:
    env = {flag: "1", "AI_AGENT": "cursor", "OXARCHIVE_INTEGRATION": "A" * 45}
    with patch.dict("os.environ", env, clear=True), Client(api_key="test") as client:
        assert client._http.client.headers["user-agent"].endswith(") integration/" + "a" * 40)


@pytest.mark.parametrize(
    ("env", "suffix"),
    [
        ({}, ""),
        ({"REPL_ID": "workspace"}, ""),
        ({"AI_AGENT": "replit"}, " agent/replit"),
        ({"CLAUDECODE": "1"}, " agent/claude-code"),
        ({"AI_AGENT": " github-copilot-cli "}, " agent/copilot"),
        ({"AI_AGENT": "private/secret"}, " agent/other"),
        ({"CURSOR_EXTENSION_HOST_ROLE": "editor", "OPENCODE": "0"}, ""),
        ({"AI_AGENT": "  ", "CURSOR_TRACE_ID": "private"}, " agent/cursor"),
    ],
)
def test_fixed_ids(env: dict[str, str], suffix: str) -> None:
    with patch.dict("os.environ", env, clear=True), Client(api_key="test", integration=" !/") as c:
        assert c._http.client.headers["user-agent"].endswith(")" + suffix)
