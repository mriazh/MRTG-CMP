"""Tests for WhatsApp notification dispatch and intelligent root-cause diagnosis."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from mrtg_cmp import config
from mrtg_cmp.notifier import (
    SCENARIO_DEBIAN_NET_DOWN,
    SCENARIO_MIKROTIK_OFFLINE,
    SCENARIO_ROUTEROS_API_DOWN,
    SCENARIO_TUNNEL_PROVIDER_DOWN,
    SCENARIO_TUNNEL_SESSION_ERROR,
    format_autoheal_notice,
    format_down_alert,
    format_duration,
    format_network_restored_notice,
    format_power_restored_notice,
    format_resolved_alert,
    format_shutdown_notice,
    format_startup_notice,
    is_recent_reboot,
    send_whatsapp_message,
)


def test_is_recent_reboot_detection() -> None:
    """Correctly classify recent reboot vs long-running uptime."""
    # Long-running uptimes (ISP or tunnel outage)
    assert is_recent_reboot("11w3d1h48m12s") is False
    assert is_recent_reboot("80d 12:00:00") is False
    assert is_recent_reboot("2w5d") is False
    assert is_recent_reboot("3d04h12m") is False

    # Recent reboots (power outage or fresh restart)
    assert is_recent_reboot("00:04:12") is True
    assert is_recent_reboot("5m20s") is True
    assert is_recent_reboot("45s") is True
    assert is_recent_reboot("0h4m10s") is True

    # None / Empty
    assert is_recent_reboot(None) is False
    assert is_recent_reboot("") is False


def test_format_down_alert_scenarios() -> None:
    """format_down_alert generates tailored alert messages for each failure scenario."""
    # Scenario 1: Debian Network Down
    msg1 = format_down_alert(
        reason="No internet connection",
        scenario=SCENARIO_DEBIAN_NET_DOWN,
        timestamp="2026-09-21 10:00:00",
    )
    assert "[ALERT] DEBIAN MONITOR NETWORK DOWN" in msg1
    assert "OUTBOUND NETWORK UNREACHABLE" in msg1

    # Scenario 2: Tunnel Provider Down
    msg2 = format_down_alert(
        reason="Server 443 unreachable",
        scenario=SCENARIO_TUNNEL_PROVIDER_DOWN,
        timestamp="2026-09-21 10:00:00",
    )
    assert "[ALERT] TUNNEL PROVIDER SERVICE DOWN" in msg2
    assert "TUNNEL GATEWAY UNREACHABLE" in msg2

    # Scenario 3: Tunnel Session Suspended (Koneksi Error)
    msg3 = format_down_alert(
        reason="Ghost session detected",
        scenario=SCENARIO_TUNNEL_SESSION_ERROR,
        timestamp="2026-09-21 10:00:00",
    )
    assert "[ALERT] TUNNEL SESSION SUSPENDED" in msg3
    assert "SESSION ERROR (Koneksi Error)" in msg3
    assert "Auto-Healing" in msg3

    # Scenario 4: MikroTik Offline
    msg4 = format_down_alert(
        reason="Port 5336 closed",
        scenario=SCENARIO_MIKROTIK_OFFLINE,
        timestamp="2026-09-21 10:00:00",
    )
    assert "[ALERT] MIKROTIK GATEWAY OFFLINE" in msg4
    assert "DOWN (Unreachable)" in msg4
    assert "Facility power outage" in msg4

    # Scenario 5: RouterOS API Down
    msg5 = format_down_alert(
        reason="API connection timed out on id-04.tunnel.web.id:5336",
        scenario=SCENARIO_ROUTEROS_API_DOWN,
        timestamp="2026-09-21 10:00:00",
    )
    assert "[ALERT] MIKROTIK API SERVICE UNRESPONSIVE" in msg5
    assert "API SERVICE CLOSED (WAN Internet Online)" in msg5
    assert "RouterOS API service (/ip service api port 8728) is hung" in msg5
    assert "Verify RouterOS API service status via Winbox or console (/ip service print)." in msg5


def test_format_resolved_alert_adaptive_scenarios() -> None:
    """format_resolved_alert adapts recovery message to match the initial failure scenario."""
    # Recovering from Tunnel Provider Down
    msg_tunnel = format_resolved_alert(
        uptime="11w3d",
        rx_bps=1_000_000.0,
        tx_bps=500_000.0,
        scenario=SCENARIO_TUNNEL_PROVIDER_DOWN,
    )
    assert "[RESOLVED] TUNNEL PROVIDER SERVICE RESTORED" in msg_tunnel
    assert "TUNNEL GATEWAY RESTORED" in msg_tunnel

    # Recovering from Tunnel Session Error
    msg_session = format_resolved_alert(
        uptime="11w3d",
        rx_bps=1_000_000.0,
        tx_bps=500_000.0,
        scenario=SCENARIO_TUNNEL_SESSION_ERROR,
    )
    assert "[RESOLVED] TUNNEL SESSION RECOVERED" in msg_session
    assert "TUNNEL SESSION RESTORED" in msg_session

    # Recovering from Debian Network Down
    msg_deb = format_resolved_alert(
        uptime="11w3d",
        rx_bps=1_000_000.0,
        tx_bps=500_000.0,
        scenario=SCENARIO_DEBIAN_NET_DOWN,
    )
    assert "[RESOLVED] DEBIAN MONITOR NETWORK RESTORED" in msg_deb
    assert "LOCAL NETWORK RECOVERED" in msg_deb

    # Recovering from RouterOS API Down
    msg_api = format_resolved_alert(
        uptime="11w3d",
        rx_bps=1_000_000.0,
        tx_bps=500_000.0,
        scenario=SCENARIO_ROUTEROS_API_DOWN,
    )
    assert "[RESOLVED] MIKROTIK API SERVICE RESTORED" in msg_api
    assert "ROUTEROS API SERVICE RESTORED" in msg_api
    assert "RouterOS API service (/ip service api) resumed accepting connections." in msg_api


def test_format_resolved_alert_power_outage() -> None:
    """format_resolved_alert diagnoses recent reboot as power outage."""
    msg = format_resolved_alert(
        uptime="00:03:15",
        rx_bps=10_000_000.0,
        tx_bps=5_000_000.0,
    )
    assert "[RESOLVED]" in msg
    assert "UP" in msg
    assert "RECENT POWER OUTAGE" in msg


def test_format_resolved_alert_isp_outage() -> None:
    """format_resolved_alert diagnoses long uptime as ISP/tunnel network drop."""
    msg = format_resolved_alert(
        uptime="11w3d4h12m",
        rx_bps=10_000_000.0,
        tx_bps=5_000_000.0,
    )
    assert "[RESOLVED]" in msg
    assert "UP" in msg
    assert "TRANSIENT ISP" in msg


def test_send_whatsapp_message_disabled_by_default(monkeypatch) -> None:
    """send_whatsapp_message returns False when wa_alert_enabled is False and no override."""
    with patch("mrtg_cmp.config.settings.wa_alert_enabled", False):
        assert send_whatsapp_message("test", target_jid=None) is False


def test_send_whatsapp_message_success_mocked(monkeypatch) -> None:
    """send_whatsapp_message dispatches HTTP POST and handles 200 response."""
    mock_resp = MagicMock()
    mock_resp.status_code = 200

    with (
        patch("mrtg_cmp.config.settings.wa_alert_enabled", True),
        patch("mrtg_cmp.config.settings.wa_gateway_url", "http://localhost:3000"),
        patch("mrtg_cmp.config.settings.wa_target_jid", "123@g.us"),
        patch("mrtg_cmp.config.settings.wa_auth_username", "test_user"),
        patch("mrtg_cmp.config.settings.wa_auth_password", "test_password"),
        patch("httpx.Client.post", return_value=mock_resp),
    ):
        result = send_whatsapp_message("Test Alert Message")
        assert result is True


def _enable_auth(monkeypatch, *, credentials: tuple[str, str] | None):
    """Enable WhatsApp alerts with optional credentials, masked in assertions."""
    monkeypatch.setattr(config.settings, "wa_alert_enabled", True)
    monkeypatch.setattr(config.settings, "wa_gateway_url", "http://localhost:3000")
    monkeypatch.setattr(config.settings, "wa_device_id", "TEST-DEVICE")
    monkeypatch.setattr(config.settings, "wa_target_jid", "123@g.us")
    monkeypatch.setattr(config.settings, "wa_auth_username", None)
    monkeypatch.setattr(config.settings, "wa_auth_password", None)
    if credentials is not None:
        monkeypatch.setattr(config.settings, "wa_auth_username", credentials[0])
        monkeypatch.setattr(config.settings, "wa_auth_password", credentials[1])


def _captured(monkeypatch, *, credentials: tuple[str, str] | None):
    """Enable alerts and return a mock of the outgoing POST."""
    _enable_auth(monkeypatch, credentials=credentials)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    return patch("httpx.Client.post", return_value=mock_resp)


def test_send_whatsapp_message_without_credentials_fails_closed(monkeypatch) -> None:
    """Enabled notifications without either credential make no request."""
    with _captured(monkeypatch, credentials=None) as post_mock:
        assert send_whatsapp_message("Test Alert Message") is False
    post_mock.assert_not_called()


def test_send_whatsapp_message_with_username_only_fails_closed(monkeypatch) -> None:
    """A username alone is not enough; the request is skipped."""
    _enable_auth(monkeypatch, credentials=("test_user", None))
    with patch("httpx.Client.post") as post:
        assert send_whatsapp_message("Test Alert Message") is False
    post.assert_not_called()


def test_send_whatsapp_message_preserves_payload_and_headers(monkeypatch) -> None:
    """Basic Auth does not alter the JSON payload or existing headers."""
    with _captured(monkeypatch, credentials=("test_user", "test_password")) as post_mock:
        assert send_whatsapp_message("Test Alert Message") is True
    kwargs = post_mock.call_args.kwargs
    assert kwargs["json"] == {"phone": "123@g.us", "message": "Test Alert Message"}
    assert kwargs["headers"] == {
        "Content-Type": "application/json",
        "X-Device-Id": "TEST-DEVICE",
    }


def test_format_startup_and_shutdown_notices() -> None:
    """format_startup_notice and format_shutdown_notice generate structured lifecycle alerts."""
    start_msg = format_startup_notice(
        node_name="Test Node",
        target="10.0.0.1:8728",
        timestamp="2026-09-20 20:00:00",
    )
    assert "[SYSTEM ONLINE]" in start_msg
    assert "Test Node" in start_msg
    assert "10.0.0.1:8728" in start_msg

    stop_msg = format_shutdown_notice(
        node_name="Test Node",
        reason="Maintenance restart",
        timestamp="2026-09-20 20:01:00",
    )
    assert "[SYSTEM STOPPED]" in stop_msg
    assert "Maintenance restart" in stop_msg


def test_format_autoheal_notice() -> None:
    """format_autoheal_notice generates structured auto-heal action notice."""
    msg = format_autoheal_notice(
        service_id="46486",
        action_message="Restart sukses",
        timestamp="2026-09-20 20:02:00",
    )
    assert "[AUTO-HEAL]" in msg
    assert "#46486" in msg
    assert "Restart sukses" in msg


def test_format_power_and_network_restored_notices() -> None:
    """Test format_power_restored_notice and format_network_restored_notice."""
    assert format_duration(45) == "45s"
    assert format_duration(125) == "2m 5s"
    assert format_duration(3665) == "1h 1m 5s"
    assert format_duration(90000) == "1d 1h"

    power_msg = format_power_restored_notice(
        node_name="Debian Host",
        last_seen="2026-09-21 14:00:00",
        restored="2026-09-21 14:45:00",
        downtime_seconds=2700,
    )
    assert "[SYSTEM RESTORED]" in power_msg
    assert "DEBIAN HOST POWER RECOVERED" in power_msg
    assert "45m" in power_msg

    net_msg = format_network_restored_notice(
        node_name="Debian Host",
        disconnected="2026-09-21 14:00:00",
        reconnected="2026-09-21 14:15:00",
        outage_seconds=900,
    )
    assert "[NETWORK RESTORED]" in net_msg
    assert "OFFICE INTERNET RECOVERED" in net_msg
    assert "15m" in net_msg
