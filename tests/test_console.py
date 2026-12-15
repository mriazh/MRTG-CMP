"""Tests for RouterOS Web Console bridge, session manager, and execution formatting."""

from __future__ import annotations

import time
from unittest.mock import MagicMock, patch

import pytest

from mrtg_cmp.console import (
    ConsoleSession,
    ConsoleSessionManager,
    execute_routeros_command,
    format_detail_output,
    format_key_value_output,
    format_tabular_output,
    resolve_command_tokens,
)


def test_session_manager_lifecycle() -> None:
    """ConsoleSessionManager manages in-memory sessions, validation, and termination."""
    mgr = ConsoleSessionManager()

    # Empty token
    assert mgr.get_session(None) is None
    assert mgr.get_session("nonexistent") is None

    # Manually inject a session
    now = time.time()
    session = ConsoleSession(
        token="test_token_123",
        username="admin",
        password="secret_password",
        host="192.168.88.1",
        port=8728,
        identity="MikroTik-Test",
        created_at=now,
        last_active=now,
    )
    mgr._sessions["test_token_123"] = session

    # Retrieve valid session
    s = mgr.get_session("test_token_123")
    assert s is not None
    assert s.username == "admin"
    assert s.identity == "MikroTik-Test"

    # Terminate session
    assert mgr.terminate("test_token_123") is True
    assert mgr.get_session("test_token_123") is None
    assert mgr.terminate("test_token_123") is False


def test_session_manager_timeout() -> None:
    """ConsoleSessionManager expires sessions idle for longer than timeout."""
    mgr = ConsoleSessionManager()
    old_time = time.time() - 350  # 350s ago (> 300s timeout)
    session = ConsoleSession(
        token="expired_token",
        username="admin",
        password="secret_password",
        host="192.168.88.1",
        port=8728,
        identity="MikroTik-Test",
        created_at=old_time,
        last_active=old_time,
    )
    mgr._sessions["expired_token"] = session

    assert mgr.get_session("expired_token") is None
    assert "expired_token" not in mgr._sessions


def test_format_tabular_output() -> None:
    """format_tabular_output creates aligned monospace text from dict records."""
    assert format_tabular_output([]) == "(no items found)"

    data = [
        {"name": "WAN", "type": "ether", "running": "true"},
        {"name": "bridge-LAN", "type": "bridge", "running": "true"},
    ]
    formatted = format_tabular_output(data)
    assert "NAME" in formatted
    assert "TYPE" in formatted
    assert "RUNNING" in formatted
    assert "WAN" in formatted
    assert "bridge-LAN" in formatted


def test_format_tabular_output_single_detail_row_stays_table() -> None:
    """A single interface detail row remains a column table, not key/value."""
    data = [
        {
            "name": "ether1",
            "type": "ether",
            "running": "true",
            "mtu": "1500",
            "mac-address": "AA:BB:CC:DD:EE:FF",
            "comment": "uplink",
            "status": "up",
        }
    ]
    formatted = format_tabular_output(data)
    assert "NAME" in formatted
    assert "TYPE" in formatted
    assert "STATUS" in formatted
    assert "ether1" in formatted
    # Table shape: header and separator lines present
    lines = formatted.splitlines()
    assert len(lines) >= 3
    assert set(lines[1].replace(" ", "")) <= {"-"}
    # Not key/value shape
    assert ":" not in lines[0]


def test_format_key_value_output() -> None:
    """format_key_value_output formats key value pairs cleanly."""
    data = {"cpu": "12%", "uptime": "79d", "board-name": "hEX PoE"}
    formatted = format_key_value_output(data)
    assert "cpu: 12%" in formatted
    assert "board-name: hEX PoE" in formatted


def test_execute_routeros_command_local_parsing() -> None:
    """execute_routeros_command handles comments, empty lines, and exits locally."""
    now = time.time()
    session = ConsoleSession(
        token="tok",
        username="admin",
        password="pwd",
        host="127.0.0.1",
        port=8728,
        identity="Test",
        created_at=now,
        last_active=now,
    )

    # Empty command
    ok, out = execute_routeros_command(session, "")
    assert ok is True
    assert out == ""

    # Comment
    ok, out = execute_routeros_command(session, "# this is a comment")
    assert ok is True
    assert out == ""

    # Quit
    ok, out = execute_routeros_command(session, "quit")
    assert ok is True
    assert "closed" in out


def test_execute_routeros_command_mocked_pool() -> None:
    """execute_routeros_command executes commands through routeros_api pool."""
    now = time.time()
    session = ConsoleSession(
        token="tok",
        username="admin",
        password="pwd",
        host="127.0.0.1",
        port=8728,
        identity="Test",
        created_at=now,
        last_active=now,
    )

    mock_resource = MagicMock()
    mock_resource.get.return_value = [{"address": "192.168.1.1/24", "interface": "WAN"}]

    mock_client = MagicMock()
    mock_client.get_resource.return_value = mock_resource

    with patch("routeros_api.RouterOsApiPool") as mock_pool_cls:
        mock_pool = MagicMock()
        mock_pool.get_api.return_value = mock_client
        mock_pool_cls.return_value = mock_pool

        ok, out = execute_routeros_command(session, "/ip address print")
        assert ok is True
        assert "192.168.1.1/24" in out
        assert "WAN" in out
        mock_client.get_resource.assert_called_with("/ip/address")


def test_resolve_command_tokens() -> None:
    """resolve_command_tokens expands CLI abbreviations and formats RouterOS paths correctly."""
    # 'ip add pr' -> /ip/address print
    path, verb, args = resolve_command_tokens(["ip", "add", "pr"])
    assert path == "/ip/address"
    assert verb == "print"
    assert args == {}

    # 'int eth pr' -> /interface/ethernet print
    path, verb, args = resolve_command_tokens(["int", "eth", "pr"])
    assert path == "/interface/ethernet"
    assert verb == "print"

    # 'sys res pr' -> /system/resource print
    path, verb, args = resolve_command_tokens(["sys", "res", "pr"])
    assert path == "/system/resource"
    assert verb == "print"

    # 'ip fi nat pr' -> /ip/firewall/nat print
    path, verb, args = resolve_command_tokens(["ip", "fi", "nat", "pr"])
    assert path == "/ip/firewall/nat"
    assert verb == "print"

    # 'user print' -> /user print
    path, verb, args = resolve_command_tokens(["user", "print"])
    assert path == "/user"
    assert verb == "print"

    # 'ip add add address=1.2.3.4/24 interface=WAN'
    path, verb, args = resolve_command_tokens(
        ["ip", "add", "add", "address=1.2.3.4/24", "interface=WAN"]
    )
    assert path == "/ip/address"
    assert verb == "add"
    assert args["address"] == "1.2.3.4/24"
    assert args["interface"] == "WAN"


def test_console_auth_sets_pool_timeout() -> None:
    """authenticate() sets 15s pool timeout on RouterOsApiPool."""
    mgr = ConsoleSessionManager()
    with patch("routeros_api.RouterOsApiPool") as mock_pool_cls:
        mock_pool = MagicMock()
        mock_pool_cls.return_value = mock_pool
        mock_client = MagicMock()
        mock_pool.get_api.return_value = mock_client
        mock_identity_res = MagicMock()
        mock_identity_res.get.return_value = [{"name": "MikroTik-Main"}]
        mock_client.get_resource.return_value = mock_identity_res

        success, token, identity = mgr.authenticate("127.0.0.1", 8728, "admin", "pass")
        assert success is True
        assert identity == "MikroTik-Main"
        mock_pool.set_timeout.assert_called_once_with(15)


def test_resolve_command_tokens_ipsec_monitor_paths() -> None:
    """Read-only RouterOS v6 IPsec monitor paths resolve to their own resources."""
    path, verb, args = resolve_command_tokens(["ip", "ipsec", "active-peers", "print", "detail"])
    assert path == "/ip/ipsec/active-peers"
    assert verb == "print"
    assert args == {}

    path, verb, args = resolve_command_tokens(["ip", "ipsec", "installed-sa", "print"])
    assert path == "/ip/ipsec/installed-sa"
    assert verb == "print"
    assert args == {}

    # Prefix/abbreviation-style access still resolves to the same concrete path.
    path, verb, args = resolve_command_tokens(["ip", "ipsec", "active", "print"])
    assert path == "/ip/ipsec/active-peers"
    assert verb == "print"
    assert args == {}


def test_resolve_command_tokens_rejects_unknown_bare_word() -> None:
    """Unknown bare RouterOS words are not converted into print selectors."""
    with pytest.raises(ValueError):
        resolve_command_tokens(["whoami"])


def test_execute_routeros_command_ipsec_monitor_paths_mocked_pool() -> None:
    """IPsec monitor commands dispatch to their dedicated read-only resource paths."""
    now = time.time()
    session = ConsoleSession(
        token="tok",
        username="admin",
        password="pwd",
        host="127.0.0.1",
        port=8728,
        identity="Test",
        created_at=now,
        last_active=now,
    )
    mock_resource = MagicMock()
    mock_resource.get.return_value = [{"peer": "A", "status": "established"}]
    mock_client = MagicMock()
    mock_client.get_resource.return_value = mock_resource
    with patch("routeros_api.RouterOsApiPool") as mock_pool_cls:
        mock_pool = MagicMock()
        mock_pool.get_api.return_value = mock_client
        mock_pool_cls.return_value = mock_pool
        ok, out = execute_routeros_command(session, "/ip ipsec active-peers print detail")
        assert ok is True
        assert "established" in out
        mock_client.get_resource.assert_called_with("/ip/ipsec/active-peers")
        mock_resource.get.assert_called()

    mock_resource2 = MagicMock()
    mock_resource2.get.return_value = [{"spi": "0x123", "state": "mature"}]
    mock_client2 = MagicMock()
    mock_client2.get_resource.return_value = mock_resource2
    with patch("routeros_api.RouterOsApiPool") as mock_pool_cls:
        mock_pool = MagicMock()
        mock_pool.get_api.return_value = mock_client2
        mock_pool_cls.return_value = mock_pool
        ok, out = execute_routeros_command(session, "/ip ipsec installed-sa print")
        assert ok is True
        assert "mature" in out
        mock_client2.get_resource.assert_called_with("/ip/ipsec/installed-sa")
        mock_resource2.get.assert_called()


def test_execute_routeros_command_whoami_rejected_locally() -> None:
    """Bare unsupported commands never create an API pool or dispatch a selector."""
    now = time.time()
    session = ConsoleSession(
        token="tok",
        username="admin",
        password="pwd",
        host="127.0.0.1",
        port=8728,
        identity="Test",
        created_at=now,
        last_active=now,
    )
    with patch("routeros_api.RouterOsApiPool") as mock_pool_cls:
        ok, out = execute_routeros_command(session, "whoami")
        assert ok is False
        assert "whoami" in out
        assert "unknown" in out.lower() or "unsupported" in out.lower()
        mock_pool_cls.assert_not_called()


def test_execute_routeros_command_sets_api_timeout() -> None:
    """execute_routeros_command sets 15s timeout and maps timeout errors clearly."""
    now = time.time()
    session = ConsoleSession(
        token="tok",
        username="admin",
        password="pwd",
        host="127.0.0.1",
        port=8728,
        identity="Test",
        created_at=now,
        last_active=now,
    )

    mock_resource = MagicMock()
    mock_resource.get.side_effect = TimeoutError("timed out")
    mock_client = MagicMock()
    mock_client.get_resource.return_value = mock_resource

    with patch("routeros_api.RouterOsApiPool") as mock_pool_cls:
        mock_pool = MagicMock()
        mock_pool.get_api.return_value = mock_client
        mock_pool_cls.return_value = mock_pool

        ok, out = execute_routeros_command(session, "/ip address print")
        assert ok is False
        assert out == "RouterOS API request timed out"
        mock_pool.set_timeout.assert_called_once_with(15)


def test_execute_routeros_command_preserves_other_api_errors() -> None:
    """Non-timeout API errors keep their original failure message."""
    from routeros_api.exceptions import RouterOsApiCommunicationError

    now = time.time()
    session = ConsoleSession(
        token="tok",
        username="admin",
        password="pwd",
        host="127.0.0.1",
        port=8728,
        identity="Test",
        created_at=now,
        last_active=now,
    )

    mock_resource = MagicMock()
    mock_resource.get.side_effect = RouterOsApiCommunicationError("boom", "boom")
    mock_client = MagicMock()
    mock_client.get_resource.return_value = mock_resource

    with patch("routeros_api.RouterOsApiPool") as mock_pool_cls:
        mock_pool = MagicMock()
        mock_pool.get_api.return_value = mock_client
        mock_pool_cls.return_value = mock_pool

        ok, out = execute_routeros_command(session, "/ip address print")
        assert ok is False
        assert "boom" in out


def test_execute_routeros_command_disconnects_when_timeout_setup_fails() -> None:
    """set_timeout failures still release the API pool through finally."""
    now = time.time()
    session = ConsoleSession(
        token="tok",
        username="admin",
        password="pwd",
        host="127.0.0.1",
        port=8728,
        identity="Test",
        created_at=now,
        last_active=now,
    )

    with patch("routeros_api.RouterOsApiPool") as mock_pool_cls:
        mock_pool = MagicMock()
        mock_pool.set_timeout.side_effect = RuntimeError("boom")
        mock_pool_cls.return_value = mock_pool

        ok, out = execute_routeros_command(session, "/ip address print")
        assert ok is False
        assert "boom" in out
        mock_pool.disconnect.assert_called_once()


def test_interface_print_detail_still_parses() -> None:
    """Existing interface print detail behavior remains intact."""
    path, verb, args = resolve_command_tokens(["interface", "print", "detail"])
    assert path == "/interface"
    assert verb == "print"
    assert args == {}


def _session() -> ConsoleSession:
    now = time.time()
    return ConsoleSession(
        token="tok",
        username="admin",
        password="pwd",
        host="127.0.0.1",
        port=8728,
        identity="Test",
        created_at=now,
        last_active=now,
    )


def _execute(cmd: str, payload: object) -> tuple[bool, str]:
    mock_resource = MagicMock()
    mock_resource.get.return_value = payload
    mock_client = MagicMock()
    mock_client.get_resource.return_value = mock_resource
    with patch("routeros_api.RouterOsApiPool") as mock_pool_cls:
        mock_pool = MagicMock()
        mock_pool.get_api.return_value = mock_client
        mock_pool_cls.return_value = mock_pool
        return execute_routeros_command(_session(), cmd)


def test_format_detail_output_empty() -> None:
    assert format_detail_output([]) == "(no items found)"


def test_format_detail_output_vertical_blocks() -> None:
    out = format_detail_output(
        [
            {".id": "*1", "invalid": "false", "name": "ether1", "mac-address": "AA:BB"},
            {"name": "ether2", "mtu": "1500"},
        ]
    )
    assert out.startswith("[0]")
    assert "\n\n[1]" in out
    assert "name: ether1" in out or "name:" in out and "ether1" in out
    assert "ether2" in out
    assert ".id" not in out.split("\n\n")[0]
    assert "invalid" not in out.split("\n\n")[0]


def test_format_detail_output_only_internal_keys_still_shown() -> None:
    out = format_detail_output([{".id": "*1", "invalid": "false"}])
    assert ".id" in out
    assert "*1" in out


def test_format_tabular_output_union_of_keys_across_rows() -> None:
    out = format_tabular_output([{"name": "ether1"}, {"name": "ether2", "comment": "uplink"}])
    assert "COMMENT" in out.splitlines()[0]
    assert "uplink" in out


def test_execute_print_detail_uses_vertical_blocks() -> None:
    ok, out = _execute(
        "/interface print detail",
        [
            {"name": "ether1", "mac-address": "AA:BB", "comment": "wan"},
            {"name": "ether2", "mac-address": "CC:DD", "comment": "lan"},
        ],
    )
    assert ok is True
    assert "[0]" in out
    assert "[1]" in out
    assert "ether1" in out
    assert "wan" in out


def test_execute_interface_print_wide_payload_uses_summary_columns() -> None:
    row = {
        ".id": "*1",
        "flags": "X",
        "name": "ether1",
        "type": "ether",
        "mtu": "1500",
        "actual-mtu": "1500",
        "l2mtu": "1580",
        "mac-address": "AA:BB:CC:DD:EE:FF",
        "running": "true",
        "disabled": "false",
        "comment": "uplink",
    }
    for i in range(13):
        row[f"noisy-{i}"] = f"noisy-value-{i}"
    assert len(row) == 24
    ok, out = _execute("/interface print", [row])
    assert ok is True
    assert "ACTUAL-MTU" in out.splitlines()[0]
    assert "MAC-ADDRESS" in out.splitlines()[0]
    assert "ether1" in out
    assert "noisy-value-0" not in out
    assert "NOISY-0" not in out.splitlines()[0]


def test_execute_interface_print_small_payload_untouched() -> None:
    ok, out = _execute("/interface print", [{"name": "ether1", "custom-field": "keepme"}])
    assert ok is True
    assert "CUSTOM-FIELD" in out.splitlines()[0]
    assert "keepme" in out


def test_execute_wide_payload_other_path_untouched() -> None:
    row = {f"field-{i}": f"value-{i}" for i in range(12)}
    row["name"] = "ether1"
    ok, out = _execute("/ip address print", [row])
    assert ok is True
    assert "FIELD-0" in out.splitlines()[0]


def test_console_template_wide_output_does_not_wrap() -> None:
    import re
    from pathlib import Path

    template = (
        Path(__file__).resolve().parents[1] / "src/mrtg_cmp/web/templates/console.html"
    ).read_text()

    def block(selector: str) -> str:
        m = re.search(rf"{re.escape(selector)}\s*\{{([^}}]*)\}}", template)
        assert m is not None, selector
        return m.group(1)

    screen = block(".terminal-screen")
    assert "overflow-x: auto" in screen
    assert "break-all" not in screen
    output = block(".terminal-output-text")
    assert "white-space: pre;" in output
    assert "overflow-x: auto" in output
    assert "break-all" not in output
    for selector in (".terminal-banner", ".terminal-cmd-echo", ".terminal-output-error"):
        rules = block(selector)
        assert "white-space: pre-wrap" in rules
        assert "word-break: break-word" in rules

def test_console_template_has_copy_all_button() -> None:
    """Copy All sits in the topbar next to Disconnect with an accessible label."""
    from pathlib import Path

    template = (
        Path(__file__).resolve().parents[1] / "src/mrtg_cmp/web/templates/console.html"
    ).read_text()

    actions_start = template.index('class="terminal-actions"')
    actions_end = template.index("</div>", actions_start)
    actions = template[actions_start:actions_end]

    assert 'class="btn btn-secondary"' in actions
    assert 'id="btn-copy-all"' in actions
    assert "Copy All" in actions
    assert "Disconnect" in actions
    assert actions.index("btn-copy-all") < actions.index("Disconnect")
    assert 'aria-label="Copy all terminal transcript"' in actions
    assert "cursor: pointer" in actions
    assert "outline: none" not in template


def test_console_copy_all_extraction_and_feedback() -> None:
    """The script copies every #terminal-screen child except the input row."""
    from pathlib import Path

    template = (
        Path(__file__).resolve().parents[1] / "src/mrtg_cmp/web/templates/console.html"
    ).read_text()

    assert "getTerminalTranscriptText" in template
    assert "Array.from(screen.children)" in template
    assert "el.textContent || ''" in template
    assert ".filter(Boolean)\n            .join('\\n')" in template
    assert "execCommand('copy')" in template
    assert "window.isSecureContext" in template
    assert "Nothing to copy" in template
    assert "Copied!" in template
    assert "Copy failed" in template
    assert "clearTimeout" in template
