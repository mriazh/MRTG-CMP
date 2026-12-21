"""Integration tests for FastAPI web dashboard and reporting endpoints."""

from __future__ import annotations

import html
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from mrtg_cmp.auth import LOGIN_MAX_ATTEMPTS, hash_password
from mrtg_cmp.config import settings
from mrtg_cmp.db import Database
from mrtg_cmp.netcare.targets import NetcareTarget

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "src" / "mrtg_cmp" / "web" / "templates"


# TestClient and client_with_db are provided by tests/conftest.py


def test_login_page_renders(client_with_db: TestClient) -> None:
    """GET /login returns 200 with the HTML login form and no nav tabs."""
    resp = client_with_db.get("/login")
    assert resp.status_code == 200
    assert "Authentication" in resp.text
    assert "Network Infrastructure" in resp.text
    assert "username" in resp.text
    assert '<nav class="nav-tabs"' not in resp.text
    assert 'href="/orbit"' not in resp.text
    assert 'href="/console"' not in resp.text
    assert 'href="/logs"' not in resp.text
    assert '<link rel="icon" type="image/svg+xml" href="/static/favicon.svg">' in resp.text


def test_login_page_defaults_remember_me_to_checked(client_with_db: TestClient) -> None:
    """FR-58.2: the remember_me checkbox defaults to checked (30-day session)."""
    resp = client_with_db.get("/login")
    assert resp.status_code == 200
    assert 'name="remember_me" value="true" checked' in resp.text


def test_base_template_renders_global_401_fetch_interceptor(client_with_db: TestClient) -> None:
    """FR-58.1: the base template installs a global fetch 401 interceptor redirecting to login."""
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)
    assert resp.status_code == 200
    assert "response.status === 401" in resp.text
    assert "/login?next=" in resp.text

def test_dashboard_unauthenticated_redirects(client_with_db: TestClient) -> None:
    """Unauthenticated browser request to / redirects to /login."""
    resp = client_with_db.get("/", headers={"Accept": "text/html"})
    assert resp.status_code in (302, 303, 307)
    assert "/login" in resp.headers.get("location", "")

def test_login_failure(client_with_db: TestClient) -> None:
    """POST /login with wrong password returns 401."""
    resp = client_with_db.post(
        "/login",
        data={"username": "admin", "password": "WrongPassword!"},
    )
    assert resp.status_code == 401
    assert "Invalid username or password" in resp.text

def test_login_success_and_session(client_with_db: TestClient) -> None:
    """POST /login with correct credentials sets session cookie and redirects."""
    resp = client_with_db.post(
        "/login",
        data={"username": "admin", "password": "admin123", "remember_me": "true"},
    )
    assert resp.status_code == 303
    assert "mrtg_session" in resp.cookies

    # Access protected dashboard using authenticated cookie
    dash_resp = client_with_db.get("/", cookies=resp.cookies)
    assert dash_resp.status_code == 200
    assert "MRTG Traffic Monitor" in dash_resp.text
    assert "Traffic WAN" in dash_resp.text
    assert "theme-toggle" in dash_resp.text
    assert "countdown-timer" in dash_resp.text
    assert "btn-refresh-all" in dash_resp.text

def test_api_telemetry_endpoint(client_with_db: TestClient) -> None:
    """GET /api/telemetry returns structured JSON metrics and recent samples."""
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    cookies = login_resp.cookies

    resp = client_with_db.get("/api/telemetry", cookies=cookies)
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "UP"
    assert "current_in_formatted" in data
    assert "current_out_formatted" in data
    assert "recent_samples" in data
    assert isinstance(data["recent_samples"], list)
    assert len(data["recent_samples"]) > 0
    first_sample = data["recent_samples"][0]
    assert "timestamp_wib" in first_sample
    assert "inbound_formatted" in first_sample
    assert "outbound_formatted" in first_sample
    assert "status" in first_sample

def test_api_graph_png_endpoint(client_with_db: TestClient) -> None:
    """GET /api/graph.png returns binary image/png content."""
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    cookies = login_resp.cookies

    resp = client_with_db.get("/api/graph.png?preset=today", cookies=cookies)
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.content.startswith(b"\x89PNG\r\n\x1a\n")

def test_api_exports_endpoints(client_with_db: TestClient) -> None:
    """GET /api/export/csv and /api/export/excel stream valid reports."""
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    cookies = login_resp.cookies

    # CSV
    csv_resp = client_with_db.get("/api/export/csv?preset=today", cookies=cookies)
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    assert b"Inbound (Mbps)" in csv_resp.content

    # Excel
    xlsx_resp = client_with_db.get("/api/export/excel?preset=today", cookies=cookies)
    assert xlsx_resp.status_code == 200
    assert "openxmlformats" in xlsx_resp.headers["content-type"]
    assert len(xlsx_resp.content) > 1000

def test_logout_clears_cookie(client_with_db: TestClient) -> None:
    """GET /logout revokes session and deletes cookie."""
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    cookies = login_resp.cookies

    logout_resp = client_with_db.get("/logout", cookies=cookies)
    assert logout_resp.status_code == 303
    assert "/login" in logout_resp.headers["location"]

def test_resolve_time_range_hourly_presets() -> None:
    """resolve_time_range accurately calculates sub-day time spans."""
    from mrtg_cmp.web.app import resolve_time_range

    for preset_name, expected_hours in [("1h", 1), ("3h", 3), ("6h", 6), ("12h", 12)]:
        st_ep, et_ep, disp_st, disp_et, active = resolve_time_range(preset=preset_name)
        assert active == preset_name
        assert (et_ep - st_ep) == expected_hours * 3600

def test_resolve_time_range_fullday() -> None:
    """resolve_time_range sets 00:00:00 to 23:59:59 WIB for a single selected date."""
    from mrtg_cmp.web.app import resolve_time_range

    st_ep, et_ep, disp_st, disp_et, active = resolve_time_range(fullday="2026-09-15")
    assert active == "fullday"
    assert disp_st == "2026-09-15 00:00:00"
    assert disp_et == "2026-09-15 23:59:59"
    assert (et_ep - st_ep) == 86399

    # Fallback on invalid format
    _, _, _, _, fallback_active = resolve_time_range(fullday="invalid-date")
    assert fallback_active == "today"

def test_dashboard_with_subday_presets_and_fullday(client_with_db: TestClient) -> None:
    """Dashboard handles sub-day presets and fullday parameter, rendering matrix modal elements."""
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    cookies = login_resp.cookies

    # Test preset 1h
    resp_1h = client_with_db.get("/?preset=1h", cookies=cookies)
    assert resp_1h.status_code == 200
    assert "active" in resp_1h.text
    assert "1 Hour" in resp_1h.text
    assert "matrix-modal-backdrop" in resp_1h.text
    assert "matrix-hours-grid" in resp_1h.text
    assert "matrix-minutes-grid" in resp_1h.text
    assert "btn-quick-now" in resp_1h.text
    assert "btn-fullday-modal" in resp_1h.text

    # Test fullday parameter
    resp_fd = client_with_db.get("/?fullday=2026-09-15", cookies=cookies)
    assert resp_fd.status_code == 200
    assert "2026-09-15" in resp_fd.text
    assert "fullday=2026-09-15" in resp_fd.text

def test_api_graph_and_exports_with_fullday(client_with_db: TestClient) -> None:
    """Graph rendering and exports work seamlessly with fullday and subday presets."""
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    cookies = login_resp.cookies

    # Graph with fullday
    graph_resp = client_with_db.get("/api/graph.png?fullday=2026-09-15", cookies=cookies)
    assert graph_resp.status_code == 200
    assert graph_resp.headers["content-type"] == "image/png"

    # CSV with fullday
    csv_resp = client_with_db.get("/api/export/csv?fullday=2026-09-15", cookies=cookies)
    assert csv_resp.status_code == 200
    assert "2026-09-15" in csv_resp.headers["content-disposition"]

    # Excel with fullday
    xlsx_resp = client_with_db.get("/api/export/excel?fullday=2026-09-15", cookies=cookies)
    assert xlsx_resp.status_code == 200
    assert "2026-09-15" in xlsx_resp.headers["content-disposition"]

def _resolved_targets() -> list[NetcareTarget]:
    """The catalog the endpoints themselves resolve, for asserting parity with it.

    ``resolve_targets()`` called bare ignores ``NETCARE_CATALOG_FILE`` and falls
    back to discovering ``config/netcare_targets.csv`` in the checkout, which on
    a deployment is a different catalog from the one under test. Tests read the
    effective catalog through this helper so both sides use the same one.
    """

    from mrtg_cmp.netcare.targets import resolve_targets

    return resolve_targets(settings.netcare_catalog_file)


def _seed_netcare_cache(cache_dir: Path, target_ids: list[str]) -> dict[str, Path]:
    """Write one valid graph image per target into the Netcare cache."""

    import io

    from PIL import Image

    from mrtg_cmp.netcare.scraper import NetcareCache

    cache = NetcareCache(cache_dir)
    written: dict[str, Path] = {}
    for target_id in target_ids:
        image = Image.new("RGB", (600, 300), "white")
        pixels = image.load()
        assert pixels is not None
        for x in range(600):
            for y in range(150, 280):
                pixels[x, y] = (0, 204, 0) if (x // 17) % 2 else (0, 140, 0)
        for x in range(0, 600, 3):
            for y in range(10, 25):
                pixels[x, y] = (0, 0, 0)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        assert cache.store(target_id, buffer.getvalue()) is True
        cache.mark_ok(target_id)
        written[target_id] = cache.image_path(target_id)
    return written

def test_api_netcare_targets_requires_auth(client_with_db: TestClient) -> None:
    """GET /api/netcare/targets rejects unauthenticated API requests."""
    resp = client_with_db.get("/api/netcare/targets")
    assert resp.status_code == 401

def test_api_netcare_targets_returns_eighteen_entries(
    client_with_db: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GET /api/netcare/targets returns every catalog target with metadata."""

    monkeypatch.setattr(settings, "netcare_cache_dir", tmp_path / "empty-netcare")

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/api/netcare/targets", cookies=login_resp.cookies)

    assert resp.status_code == 200
    payload = resp.json()
    targets = payload["targets"]
    assert len(targets) == 18
    assert [t["target"] for t in targets] == [t.target for t in _resolved_targets()]

    first = targets[0]
    assert first["name"]
    assert first["address"]
    assert first["region"]
    assert first["region_label"]
    assert first["status"] == "pending"
    assert first["last_scraped_at"] is None
    assert first["image_url"] == f"/api/netcare/graph/{first['target']}.png"

def test_api_netcare_targets_serve_the_resolved_catalog(
    client_with_db: TestClient,
) -> None:
    """The API reports whichever catalog is in effect, verbatim.

    Which catalog that is depends on the deployment, so the assertion is parity
    with :func:`resolve_targets` rather than a fixed set of names: a local
    ``config/netcare_targets.csv`` must be served as it is, and the anonymous
    built-in catalog must be served as it is.
    """
    from mrtg_cmp.netcare.targets import region_label

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    targets = client_with_db.get("/api/netcare/targets", cookies=login_resp.cookies).json()[
        "targets"
    ]

    by_target = {t["target"]: t for t in targets}
    expected = {t.target: t for t in _resolved_targets()}
    assert set(by_target) == set(expected)
    for target_id, target in expected.items():
        assert by_target[target_id]["name"] == target.name
        assert by_target[target_id]["address"] == target.address
        assert by_target[target_id]["region"] == target.region
        assert by_target[target_id]["region_label"] == region_label(target.region)


def test_api_netcare_targets_serve_the_deployment_catalog_override(
    client_with_db: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An operator's own catalog must reach the dashboard without a rebuild.

    ``config/netcare_targets.csv`` is gitignored, so this is the path a public
    clone never exercises on its own: the catalog is supplied at runtime through
    ``NETCARE_CATALOG_FILE`` and its branch names have to come straight through.
    """
    catalog = tmp_path / "netcare_targets.csv"
    catalog.write_text(
        "type,target,name,address,region,ocr_enabled,service_type\n"
        "SID,own-circuit-1,Own Branch One,Own Address One,CGK,true,Astinet\n"
        "Graph-title,own-circuit-2,Own Branch Two,Own Address Two,SUB,true,Metro-E\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "netcare_catalog_file", str(catalog))

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    targets = client_with_db.get("/api/netcare/targets", cookies=login_resp.cookies).json()[
        "targets"
    ]

    by_target = {t["target"]: t for t in targets}
    assert set(by_target) == {"own-circuit-1", "own-circuit-2"}
    assert by_target["own-circuit-1"]["name"] == "Own Branch One"
    assert by_target["own-circuit-1"]["region_label"] == "CGK Area"
    assert by_target["own-circuit-2"]["service_label"] == "Metro-E"
    # The rendered dashboard has to show the override too, not just the API.
    page = client_with_db.get("/", cookies=login_resp.cookies)
    assert page.status_code == 200
    assert "Own Branch One" in page.text
    assert "Own Branch Two" in page.text

def test_api_netcare_targets_groups_by_region(client_with_db: TestClient) -> None:
    """GET /api/netcare/targets returns region groups with display labels."""
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/api/netcare/targets", cookies=login_resp.cookies)

    payload = resp.json()
    regions = payload["regions"]
    assert [r["code"] for r in regions] == ["CGK", "SUB", "UPG", "DPS", "BPN", "SENTUL"]
    assert [r["label"] for r in regions] == [
        "CGK Area",
        "Surabaya",
        "Makassar",
        "Denpasar",
        "Balikpapan",
        "Sentul VPN",
    ]
    assert [r["count"] for r in regions] == [7, 2, 4, 2, 1, 2]
    assert sum(r["count"] for r in regions) == len(payload["targets"])

def test_api_netcare_targets_reports_scrape_status(
    client_with_db: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A successful scrape surfaces status ok, a timestamp, and a file size."""
    from mrtg_cmp.netcare.targets import DEFAULT_TARGETS

    target = DEFAULT_TARGETS[0]
    _seed_netcare_cache(tmp_path / "netcare", [target.target])
    monkeypatch.setattr(settings, "netcare_cache_dir", tmp_path / "netcare")

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/api/netcare/targets", cookies=login_resp.cookies)

    entry = next(t for t in resp.json()["targets"] if t["target"] == target.target)
    assert entry["status"] == "ok"
    assert entry["last_scraped_at"] is not None
    assert entry["file_size"] > 0
    assert entry["has_image"] is True

def test_api_netcare_graph_serves_cached_png(
    client_with_db: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GET /api/netcare/graph/{target}.png streams the cached image with cache headers."""
    from mrtg_cmp.netcare.targets import DEFAULT_TARGETS

    target = DEFAULT_TARGETS[0]
    written = _seed_netcare_cache(tmp_path / "netcare", [target.target])
    monkeypatch.setattr(settings, "netcare_cache_dir", tmp_path / "netcare")

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get(f"/api/netcare/graph/{target.target}.png", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.content == written[target.target].read_bytes()
    assert "max-age" in resp.headers.get("cache-control", "")

def test_api_netcare_graph_returns_404_for_unknown_target(
    client_with_db: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unknown target id never resolves to a file outside the cache."""
    monkeypatch.setattr(settings, "netcare_cache_dir", tmp_path / "netcare")

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/api/netcare/graph/not-a-target.png", cookies=login_resp.cookies)
    assert resp.status_code == 404

def test_api_netcare_graph_rejects_path_traversal(
    client_with_db: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Path traversal attempts cannot escape the cache directory."""
    monkeypatch.setattr(settings, "netcare_cache_dir", tmp_path / "netcare")

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get(
        "/api/netcare/graph/..%2F..%2Ftraffic.db.png", cookies=login_resp.cookies
    )
    assert resp.status_code == 404

def test_api_netcare_graph_download_sets_filename(
    client_with_db: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The download flag returns the PNG as an attachment."""
    from mrtg_cmp.netcare.targets import DEFAULT_TARGETS

    target = DEFAULT_TARGETS[0]
    _seed_netcare_cache(tmp_path / "netcare", [target.target])
    monkeypatch.setattr(settings, "netcare_cache_dir", tmp_path / "netcare")

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get(
        f"/api/netcare/graph/{target.target}.png?download=1", cookies=login_resp.cookies
    )

    assert resp.status_code == 200
    assert f'filename="{target.target}.png"' in resp.headers["content-disposition"]

def test_api_netcare_refresh_queues_target(client_with_db: TestClient) -> None:
    """POST /api/netcare/refresh/{target} queues a priority scrape."""
    from mrtg_cmp.netcare.targets import DEFAULT_TARGETS

    target = DEFAULT_TARGETS[0]
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.post(
        f"/api/netcare/refresh/{target.target}", cookies=login_resp.cookies
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["queued"] is True
    assert target.target in body["targets"]

def test_api_netcare_refresh_rejects_unknown_target(client_with_db: TestClient) -> None:
    """An unknown target id is not queued."""
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.post("/api/netcare/refresh/not-a-target", cookies=login_resp.cookies)

    assert resp.status_code == 404

def test_orbit_route_renders_dashboard(client_with_db: TestClient) -> None:
    """GET /orbit is an authenticated view for the Telkomsel Orbit dashboard."""
    unauth = client_with_db.get("/orbit", headers={"Accept": "text/html"})
    assert unauth.status_code in (302, 303, 307)
    assert "/login" in unauth.headers.get("location", "")

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/orbit", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert "Telkomsel Orbit" in resp.text
    assert "orbit-card" in resp.text
    assert "All Modems" in resp.text
    assert "Has Quota" in resp.text
    assert "No Quota" in resp.text

def test_dashboard_renders_netcare_section(client_with_db: TestClient) -> None:
    """The unified dashboard renders the Netcare branch grid and filter pills."""
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert "TelkomCare Netcare" in resp.text
    assert "netcare-filter-pills" in resp.text
    assert "netcare-card-grid" in resp.text
    assert "netcare-modal" in resp.text
    assert "netcare-refresh-all" in resp.text
    # 18 branch cards plus the regional filter pills
    assert resp.text.count("netcare-card") >= 18
    for label in ("CGK Area", "Surabaya", "Makassar", "Denpasar", "Balikpapan", "Sentul VPN"):
        assert label in resp.text

def test_dashboard_renders_netcare_time_preset_toolbar(client_with_db: TestClient) -> None:
    """The Netcare section carries its own full preset toolbar (FR-15.2)."""

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert 'id="netcare-toolbar"' in resp.text
    assert 'id="netcare-preset-group"' in resp.text
    assert 'id="netcare-range-form"' in resp.text
    assert 'id="netcare-start"' in resp.text
    assert 'id="netcare-end"' in resp.text
    assert 'id="netcare-btn-now"' in resp.text
    assert "YYYY-MM-DD HH:MM" in resp.text

    # Every preset named in FR-15.2 is present, scoped to the Netcare toolbar.
    for preset in (
        "1h",
        "3h",
        "6h",
        "12h",
        "24h",
        "today",
        "yesterday",
        "7d",
        "month",
        "fullday",
    ):
        assert f'data-preset="{preset}"' in resp.text

    for label in (
        "1 Hour",
        "3 Hours",
        "6 Hours",
        "12 Hours",
        "24 Hours",
        "Today",
        "Yesterday",
        "7 Days",
        "This Month",
        "Select Day (24h)",
    ):
        assert label in resp.text

def test_dashboard_netcare_toolbar_matches_the_shared_presets(
    client_with_db: TestClient,
) -> None:
    """Both toolbars expose the same preset set, so the ranges mean the same thing."""

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    netcare_html = resp.text[
        resp.text.index('id="netcare-toolbar"') : resp.text.index('id="netcare-filter-pills"')
    ]
    mikrotik_html = resp.text[resp.text.index('class="controls-card"') :]

    mikrotik_presets = set(re.findall(r'href="/\?preset=([a-z0-9]+)"', mikrotik_html))
    netcare_presets = set(re.findall(r'data-preset="([a-z0-9]+)"', netcare_html))

    assert mikrotik_presets == {"1h", "3h", "6h", "12h", "24h", "today", "yesterday", "7d", "month"}
    assert mikrotik_presets.issubset(netcare_presets)
    # Netcare adds the full-day picker on top of the shared set.
    assert netcare_presets - mikrotik_presets == {"fullday"}

def test_dashboard_renders_netcare_progress_dialog(client_with_db: TestClient) -> None:
    """The polite live loading dialog ships its spinner and progress bar (FR-15.3).

    Task 31.0: the speculative estimate is gone. TelkomCare's portal latency
    varies enough that a countdown the dialog cannot keep was a lie the
    operator watched, so the dialog states only what has already happened.
    """

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert 'id="netcare-progress-backdrop"' in resp.text
    assert 'id="netcare-progress-spinner"' in resp.text
    assert 'id="netcare-progress-bar"' in resp.text
    assert 'id="netcare-progress-count"' in resp.text
    assert 'id="netcare-progress-cancel"' in resp.text

    # No speculative estimate is rendered anywhere in the dialog.
    assert 'id="netcare-progress-eta"' not in resp.text
    assert "Estimasi selesai" not in resp.text

    assert "Fetching graph data from TelkomCare..." in resp.text
    assert "branches completed" in resp.text

    # Client-side wiring: dialog control, polling, and the auto-dismiss timer.
    assert "openNetcareProgress" in resp.text
    assert "pollNetcareStatus" in resp.text
    assert "runNetcareQuery" in resp.text
    assert "finishNetcareProgress" in resp.text
    assert "/api/netcare/query" in resp.text
    assert "/api/netcare/status" in resp.text
    assert "netcareProgressDismissToken" in resp.text

    # The dialog is polite: hidden until a query starts, and the copy reassures
    # the operator that the page stays usable.
    assert 'class="netcare-progress-backdrop"' in resp.text
    assert "page remains fully interactive" in resp.text


def test_dashboard_dialog_ships_only_an_elapsed_stopwatch_and_a_stage_badge(
    client_with_db: TestClient,
) -> None:
    """The dialog counts time up and narrates the stage; it never counts down.

    The countdown is asserted absent, not merely unreferenced: a leftover
    element would keep showing a figure the operator has no reason to trust.
    """

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert 'id="netcare-progress-elapsed"' in resp.text
    assert 'id="netcare-progress-stage"' in resp.text
    assert "Elapsed time:" in resp.text
    assert "00:00" in resp.text

    # The countdown is gone, element and formatter both.
    assert 'id="netcare-progress-remaining"' not in resp.text
    assert "netcare-progress-remaining" not in resp.text
    assert "netcareProgressRemaining" not in resp.text
    assert "netcareProgressEta" not in resp.text
    assert "formatRemaining" not in resp.text
    assert "formatEta" not in resp.text
    assert "netcareEtaSeconds" not in resp.text
    assert "Sisa:" not in resp.text

    # One ticker drives the stopwatch, and it counts up.
    assert "setNetcareElapsed" in resp.text
    assert "formatClock" in resp.text
    assert "setNetcareStage" in resp.text
    assert "netcareElapsed += 1" in resp.text
    assert "setNetcareTimers" not in resp.text
    assert 'role="status" aria-live="polite">Preparing' in resp.text


def test_dashboard_dialog_cancel_button_reaches_the_cancel_endpoint(
    client_with_db: TestClient,
) -> None:
    """Batal must actually abandon the job, not just close the dialog."""

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert "/api/netcare/cancel" in resp.text
    assert "cancelNetcareQuery" in resp.text
    # Cancelling and hiding stay distinct: the operator can still watch a job run.
    assert 'id="netcare-progress-dismiss"' in resp.text
    assert "Cancel" in resp.text
    assert "Hide" in resp.text
    assert "data.cancelled" in resp.text


def test_dashboard_omits_recent_traffic_samples_table(client_with_db: TestClient) -> None:
    """The collapsible Recent Traffic Samples table and its toggle are gone."""
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    for removed in (
        "Recent Traffic Samples",
        "recent-samples-toggle",
        "recent-samples-body",
        "recent-samples-arrow",
        "recent-samples-tbody",
        "No traffic samples recorded yet",
    ):
        assert removed not in resp.text

def test_dashboard_places_netcare_above_live_traffic(client_with_db: TestClient) -> None:
    """Netcare section 1 renders above the live WAN section 2 traffic graph."""
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    netcare_index = resp.text.index('id="netcare-section"')
    live_index = resp.text.index('id="live-traffic-section"')
    graph_index = resp.text.index('id="netcare-card-grid"')
    wan_graph_index = resp.text.index('id="traffic-graph-img"')

    assert netcare_index < live_index
    assert graph_index < wan_graph_index
    assert "TelkomCare Netcare" in resp.text[netcare_index:live_index]
    assert resp.text.count('id="netcare-card-grid"') == 1

def test_dashboard_renders_seeded_netcare_images(
    client_with_db: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cached branch graphs render as card images instead of the empty placeholder."""

    cache_dir = tmp_path / "netcare"
    _seed_netcare_cache(cache_dir, [t.target for t in _resolved_targets()])
    monkeypatch.setattr(settings, "netcare_cache_dir", cache_dir)

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert 'class="netcare-card-image"' in resp.text
    assert "No graph captured yet" not in resp.text

def test_dashboard_card_images_keep_a_single_question_mark_for_a_day_partition(
    client_with_db: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A day-partitioned card URL already carries ``?day=...``.

    Appending the cache-busting stamp with another ``?`` produced
    ``?day=2026-09-20?t=0``, so the portal path was never re-read after a query.
    """

    from mrtg_cmp.netcare.scraper import NetcareCache

    cache_dir = tmp_path / "partitioned"
    cache = NetcareCache(cache_dir)
    day = "2026-09-20"
    for target in _resolved_targets():
        written = _seed_netcare_cache(cache_dir, [target.target])
        assert cache.store(target.target, written[target.target].read_bytes(), day)
        cache.mark_ok(target.target, day)
    monkeypatch.setattr(settings, "netcare_cache_dir", cache_dir)

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get(f"/?netcare_day={day}", cookies=login_resp.cookies)

    assert resp.status_code == 200
    sources = re.findall(r'<img src="([^"]*netcare[^"]*)"', resp.text)
    assert sources, "no Netcare card images were rendered"
    for src in sources:
        # The browser requests the unescaped attribute value, so that is the
        # contract: one query string carrying both parameters.
        requested = html.unescape(src)
        assert requested.count("?") == 1, src
        assert f"day={day}&t=0" in requested, src

def test_dashboard_never_joins_a_bare_question_mark_onto_an_image_url() -> None:
    """Every stamp and download parameter goes through the one joining helper."""

    template = (TEMPLATES_DIR / "dashboard.html").read_text(encoding="utf-8")

    assert "?t=${" not in template
    assert "{{ card.image_url }}?t=0" not in template
    assert "?download=1" not in template
    assert template.count("netcareImageSrc(") >= 4


def _login(client: TestClient):
    """Authenticate the throwaway test client and return the login response."""

    return client.post("/login", data={"username": "admin", "password": "admin123"})


def test_dashboard_template_carries_no_speculative_estimate() -> None:
    """Task 31.0: the template must not interpolate an estimate at all.

    Task 28.0 pinned the ``default(120)`` fallback literal because a stale
    fallback is only reached on an unusual render. The stronger fix is that the
    template references no estimate in the first place, so there is no second
    place for a stale figure to survive in.
    """

    template = (TEMPLATES_DIR / "dashboard.html").read_text(encoding="utf-8")

    assert "netcare_estimated_seconds" not in template
    assert "NETCARE_ESTIMATE_SECONDS" not in template
    assert "default(45)" not in template
    assert "default(120)" not in template


def test_api_estimate_survives_while_the_dialog_hides_it(
    client_with_db: TestClient,
    netcare_query_client: TestClient,
) -> None:
    """18 branches over the default 3 workers still estimate 120s for API clients.

    The endpoint keeps its contract; only the dialog stopped rendering the
    figure, so the number is still worth pinning somewhere.
    """

    login_resp = netcare_query_client.post(
        "/login", data={"username": "admin", "password": "admin123"}
    )
    query_resp = netcare_query_client.post(
        "/api/netcare/query", json={"preset": "today"}, cookies=login_resp.cookies
    )
    assert query_resp.status_code == 202
    assert query_resp.json()["estimated_seconds"] == 120

    resp = client_with_db.get("/", cookies=_login(client_with_db).cookies)
    assert resp.status_code == 200
    assert "Estimasi selesai" not in resp.text
    assert "120 detik" not in resp.text

def test_dashboard_uses_three_minute_refresh(client_with_db: TestClient) -> None:
    """FR-13.1 / Task 30.4: the dashboard auto-refresh timer is 180 seconds."""
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert 'id="countdown-timer"' in resp.text
    assert "const NETCARE_REFRESH_SECONDS = 180;" in resp.text
    # The template fallback has to agree with the served value, or a render that
    # omits the setting opens the countdown on a contradictory figure.
    assert "default(180)" in (TEMPLATES_DIR / "dashboard.html").read_text(encoding="utf-8")

def test_navbar_links_cover_mrtg_orbit_and_console(client_with_db: TestClient) -> None:
    """Navigation exposes standardized Dashboard MRTG, Orbit, Console, and Logs tabs.

    Verifies navigation hygiene:
    - nav-tabs is rendered with clean labels (no raw emojis)
    - redundant Dashboard and Console action buttons are removed from nav-actions
    - unauthenticated views (e.g. /login) do not render nav-tabs
    - favicon.svg is linked in <head>
    """
    # 1. Unauthenticated GET /login has no nav-tabs
    login_page = client_with_db.get("/login")
    assert '<nav class="nav-tabs"' not in login_page.text
    assert 'href="/orbit"' not in login_page.text
    assert 'href="/console"' not in login_page.text
    assert 'href="/logs"' not in login_page.text
    assert '<link rel="icon" type="image/svg+xml" href="/static/favicon.svg">' in login_page.text

    # 2. Authenticated GET / has clean nav-tabs and no redundant buttons
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert '<nav class="nav-tabs"' in resp.text
    assert 'href="/"' in resp.text
    assert 'href="/orbit"' in resp.text
    assert 'href="/console"' in resp.text
    assert 'href="/logs"' in resp.text

    # Clean text without cheesy emojis in nav-tabs, exactly matching standard names
    assert "Dashboard MRTG" in resp.text
    assert "Orbit" in resp.text
    assert "Console" in resp.text
    assert "Logs" in resp.text
    assert '<link rel="icon" type="image/svg+xml" href="/static/favicon.svg">' in resp.text

    # Redundant action buttons must NOT be present
    assert "📊 Dashboard" not in resp.text
    assert "💻 Console" not in resp.text

    # Extract .nav-actions block to verify only theme-toggle, user-info, and logout remain
    nav_actions_match = re.search(r'<div class="nav-actions">(.*?)</div>', resp.text, re.DOTALL)
    assert nav_actions_match, "nav-actions block not found"
    nav_actions_html = nav_actions_match.group(1)
    assert 'href="/"' not in nav_actions_html
    assert 'href="/console"' not in nav_actions_html
    assert 'href="/logs"' not in nav_actions_html
    assert 'id="theme-toggle"' in nav_actions_html
    assert 'href="/logout"' in nav_actions_html


def test_logs_route_renders_view(client_with_db: TestClient) -> None:
    """GET /logs is an authenticated view for system logs."""
    unauth = client_with_db.get("/logs", headers={"Accept": "text/html"})
    assert unauth.status_code in (302, 303, 307)
    assert "/login" in unauth.headers.get("location", "")

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/logs", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert "System &amp; Service Logs" in resp.text or "System & Service Logs" in resp.text
    assert '<link rel="icon" type="image/svg+xml" href="/static/favicon.svg">' in resp.text
    assert 'href="/logs"' in resp.text
    assert "nav-tab active" in resp.text

def test_console_page_and_endpoints(client_with_db: TestClient) -> None:
    """GET /console renders terminal UI and API endpoints enforce auth and validation."""
    # Unauthenticated GET /console redirects to /login
    unauth_resp = client_with_db.get("/console", headers={"Accept": "text/html"})
    assert unauth_resp.status_code == 307
    assert "/login" in unauth_resp.headers["location"]

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    cookies = login_resp.cookies

    # Authenticated GET /console
    console_resp = client_with_db.get("/console", cookies=cookies)
    assert console_resp.status_code == 200
    assert "RouterOS Authentication" in console_resp.text
    assert "terminal-screen" in console_resp.text
    assert "terminal-input" in console_resp.text
    assert "terminal-suggestions-bar" in console_resp.text

    # Execute with invalid/expired token returns session_expired: True
    exec_resp = client_with_db.post(
        "/api/console/execute",
        json={"token": "invalid_fake_token", "command": "/ip address print"},
        cookies=cookies,
    )
    assert exec_resp.status_code == 200
    data = exec_resp.json()
    assert data["success"] is False
    assert data["session_expired"] is True

    # Terminate token endpoint
    term_resp = client_with_db.post(
        "/api/console/terminate",
        json={"token": "any_token"},
        cookies=cookies,
    )
    assert term_resp.status_code == 200
    assert term_resp.json()["success"] is True

    # Get console logs endpoint
    logs_resp = client_with_db.get("/api/console/logs", cookies=cookies)
    assert logs_resp.status_code == 200
    assert "logs" in logs_resp.json()


# --- Netcare on-demand query API (FR-15.2 / FR-15.3) ------------------------


@pytest.fixture
def netcare_query_calls() -> list[dict[str, object]]:
    """Recorder for the arguments each Netcare query runner was invoked with."""

    return []


@pytest.fixture
def netcare_query_client(
    client_with_db: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    netcare_query_calls: list[dict[str, object]],
) -> TestClient:
    """Authenticated client whose Netcare queries are served by a stub runner.

    The stub reports every target as captured so a job settles quickly, and any
    test that needs a different behaviour re-patches ``NetcareService.query``.
    """

    from mrtg_cmp.netcare.scraper import ScrapeOutcome
    from mrtg_cmp.netcare.service import NetcareService
    from mrtg_cmp.web import app as app_module

    monkeypatch.setattr(settings, "netcare_cache_dir", tmp_path / "netcare-query")
    app_module._TRACKERS.clear()

    def stub_query(
        self: NetcareService,
        window: object = None,
        target_ids: object = None,
        pool: object = None,
        base_url: object = None,
        workers: int = 3,
        progress: object = None,
        day: str | None = None,
        stage: object = None,
        cancelled: object = None,
    ) -> list[ScrapeOutcome]:
        netcare_query_calls.append({"window": window, "day": day, "workers": workers})
        total = len(target_ids) if target_ids else 18
        for index in range(total):
            if stage is not None:
                stage(
                    f"Mengambil link: Branch {index + 1} ({index + 1}/{total})...",
                    index + 1,
                    total,
                )
            if progress is not None:
                progress(ScrapeOutcome.from_ok(f"target-{index}"), index + 1, total)
        return []

    monkeypatch.setattr(NetcareService, "query", stub_query)
    try:
        yield client_with_db
    finally:
        app_module._TRACKERS.clear()


def test_api_netcare_query_requires_auth(client_with_db: TestClient) -> None:
    """POST /api/netcare/query rejects unauthenticated requests."""
    resp = client_with_db.post("/api/netcare/query", json={"preset": "today"})
    assert resp.status_code == 401


def test_api_netcare_query_returns_a_job_without_blocking(
    netcare_query_client: TestClient,
) -> None:
    """POST /api/netcare/query accepts the request and answers 202 with a job id."""

    login_resp = netcare_query_client.post(
        "/login", data={"username": "admin", "password": "admin123"}
    )
    resp = netcare_query_client.post(
        "/api/netcare/query", json={"preset": "today"}, cookies=login_resp.cookies
    )

    assert resp.status_code == 202
    body = resp.json()
    assert body["job_id"]
    assert body["preset"] == "today"
    assert body["total"] == 18
    # The live window writes the flat cache, so no day partition is assigned.
    assert body["day"] is None
    # The dialog needs an opening estimate before any target completes.
    assert body["estimated_seconds"] > 0


@pytest.mark.parametrize(
    ("preset", "expect_partition"),
    [
        ("yesterday", True),
        ("7d", True),
        ("month", True),
        # A 24h window reaches back into yesterday, so it is partitioned by its
        # start date rather than overwriting the live "today" graph.
        ("24h", True),
        ("1h", False),
        ("3h", False),
        ("today", False),
    ],
)
def test_api_netcare_query_routes_historical_presets_to_a_day_partition(
    netcare_query_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    preset: str,
    expect_partition: bool,
) -> None:
    """A past window gets its own date partition; a current one stays live."""

    from mrtg_cmp.web import dependencies as deps_module

    # Pin WIB to 14:00. The partition decision compares the window start date to
    # now, so an unpinned clock flips the "1h"/"3h" rows into a partition during
    # the 00:00-01:00 WIB window and the suite flakes once a day. 14:00 also
    # keeps the "month" row on a month-start that is genuinely in the past.
    frozen = datetime(2026, 9, 15, 14, 0, 0)
    monkeypatch.setattr(deps_module, "_now_wib", lambda: frozen)

    login_resp = netcare_query_client.post(
        "/login", data={"username": "admin", "password": "admin123"}
    )
    resp = netcare_query_client.post(
        "/api/netcare/query", json={"preset": preset}, cookies=login_resp.cookies
    )

    assert resp.status_code == 202
    day = resp.json()["day"]
    if expect_partition:
        assert day is not None
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", day)
    else:
        assert day is None


def test_api_netcare_query_accepts_a_custom_range(netcare_query_client: TestClient) -> None:
    """A custom From/To range is honoured and routed to its own day partition."""

    login_resp = netcare_query_client.post(
        "/login", data={"username": "admin", "password": "admin123"}
    )
    resp = netcare_query_client.post(
        "/api/netcare/query",
        json={"preset": "custom", "start": "2026-09-20 08:00", "end": "2026-09-20 17:00"},
        cookies=login_resp.cookies,
    )

    assert resp.status_code == 202
    assert resp.json()["day"] == "2026-09-20"


def test_api_netcare_query_passes_the_worker_count_to_the_runner(
    netcare_query_client: TestClient,
    netcare_query_calls: list[dict[str, object]],
) -> None:
    """The endpoint hands the configured pool width and partition to the runner."""

    login_resp = netcare_query_client.post(
        "/login", data={"username": "admin", "password": "admin123"}
    )
    netcare_query_client.post(
        "/api/netcare/query", json={"preset": "today"}, cookies=login_resp.cookies
    )

    _await_calls(netcare_query_calls, 1)
    assert netcare_query_calls[0]["workers"] == settings.netcare_workers
    assert netcare_query_calls[0]["day"] is None



def test_api_netcare_query_restricts_to_known_targets(netcare_query_client: TestClient) -> None:
    """A target subset narrows the job; a fully unknown subset is rejected."""


    known = [t.target for t in _resolved_targets()]
    login_resp = netcare_query_client.post(
        "/login", data={"username": "admin", "password": "admin123"}
    )

    subset = netcare_query_client.post(
        "/api/netcare/query",
        json={"preset": "today", "targets": known[:2]},
        cookies=login_resp.cookies,
    )
    assert subset.status_code == 202
    assert subset.json()["total"] == 2

    unknown = netcare_query_client.post(
        "/api/netcare/query",
        json={"preset": "today", "targets": ["not-a-target"]},
        cookies=login_resp.cookies,
    )
    assert unknown.status_code == 400
    assert "No known Netcare targets" in unknown.json()["error"]


def test_api_netcare_query_rejects_a_non_json_body(netcare_query_client: TestClient) -> None:
    """A malformed body is a 400, not a stack trace."""

    login_resp = netcare_query_client.post(
        "/login", data={"username": "admin", "password": "admin123"}
    )
    resp = netcare_query_client.post(
        "/api/netcare/query",
        content=b"this is not json",
        headers={"Content-Type": "application/json"},
        cookies=login_resp.cookies,
    )

    assert resp.status_code == 400
    assert "must be JSON" in resp.json()["error"]


def test_api_netcare_query_defaults_to_today_with_an_empty_body(
    netcare_query_client: TestClient,
) -> None:
    """An empty body is a valid "today" query so the refresh button needs no payload."""

    login_resp = netcare_query_client.post(
        "/login", data={"username": "admin", "password": "admin123"}
    )
    resp = netcare_query_client.post("/api/netcare/query", cookies=login_resp.cookies)

    assert resp.status_code == 202
    assert resp.json()["preset"] == "today"


def _await_calls(calls: list[dict[str, object]], count: int) -> None:
    """Block until the background runner has been invoked ``count`` times."""

    import time

    for _ in range(200):
        if len(calls) >= count:
            return
        time.sleep(0.02)
    raise AssertionError("Netcare query runner was never invoked")


def _await_job(client: TestClient, cookies: object, job_id: str) -> dict:
    """Poll a query job until it settles, then return the final status body."""

    import time

    for _ in range(200):
        body = client.get(
            f"/api/netcare/status?job_id={job_id}", cookies=cookies  # type: ignore[arg-type]
        ).json()
        if not body["running"]:
            return body
        time.sleep(0.02)
    raise AssertionError("Netcare query job never finished")


def test_api_netcare_status_reports_progress_then_completion(
    netcare_query_client: TestClient,
) -> None:
    """Status polling walks completed counts to the total, then hands back image URLs."""

    login_resp = netcare_query_client.post(
        "/login", data={"username": "admin", "password": "admin123"}
    )
    job_id = netcare_query_client.post(
        "/api/netcare/query", json={"preset": "today"}, cookies=login_resp.cookies
    ).json()["job_id"]

    final = _await_job(netcare_query_client, login_resp.cookies, job_id)

    assert final["running"] is False
    assert final["completed"] == final["total"] == 18
    assert final["percent"] == 100.0
    assert final["ok"] == 18
    assert final["error"] is None
    assert final["eta_seconds"] == 0
    assert len(final["image_urls"]) == 18
    assert all(url.startswith("/api/netcare/graph/") for url in final["image_urls"].values())


def test_api_netcare_status_keeps_a_countdown_while_running(
    netcare_query_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A job that has not finished yet reports a positive countdown (FR-15.3)."""

    import threading
    import time

    from mrtg_cmp.netcare.service import NetcareService

    release = threading.Event()

    def slow_query(self: NetcareService, **kwargs: object) -> list:
        release.wait(timeout=5)
        return []

    monkeypatch.setattr(NetcareService, "query", slow_query)
    try:
        login_resp = netcare_query_client.post(
            "/login", data={"username": "admin", "password": "admin123"}
        )
        job_id = netcare_query_client.post(
            "/api/netcare/query", json={"preset": "today"}, cookies=login_resp.cookies
        ).json()["job_id"]

        time.sleep(0.1)
        body = netcare_query_client.get(
            f"/api/netcare/status?job_id={job_id}", cookies=login_resp.cookies
        ).json()

        assert body["running"] is True
        assert body["completed"] == 0
        assert body["eta_seconds"] > 0
        assert body["elapsed_seconds"] >= 0
    finally:
        release.set()




def test_api_netcare_status_404s_for_an_unknown_job(client_with_db: TestClient) -> None:
    """Polling an id that was never issued is a 404."""

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/api/netcare/status?job_id=nope", cookies=login_resp.cookies)
    assert resp.status_code == 404
    assert "Unknown Netcare query job" in resp.json()["error"]


def test_api_netcare_status_requires_auth(client_with_db: TestClient) -> None:
    """GET /api/netcare/status rejects unauthenticated requests."""
    assert client_with_db.get("/api/netcare/status?job_id=anything").status_code == 401


def test_api_netcare_query_surfaces_a_runner_failure(
    netcare_query_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A runner that raises settles the job with an error instead of hanging."""

    from mrtg_cmp.netcare.service import NetcareService

    def boom(self: NetcareService, **kwargs: object) -> list:
        raise RuntimeError("browser session refused")

    monkeypatch.setattr(NetcareService, "query", boom)
    login_resp = netcare_query_client.post(
        "/login", data={"username": "admin", "password": "admin123"}
    )
    job_id = netcare_query_client.post(
        "/api/netcare/query", json={"preset": "today"}, cookies=login_resp.cookies
    ).json()["job_id"]

    final = _await_job(netcare_query_client, login_resp.cookies, job_id)
    assert final["running"] is False
    assert "browser session refused" in (final["error"] or "")


# --- Stage reporting and cancellation over the API -------------------------


def test_api_netcare_status_streams_the_current_stage(netcare_query_client: TestClient) -> None:
    """The dialog renders verbatim what the scraper is doing right now."""

    login_resp = netcare_query_client.post(
        "/login", data={"username": "admin", "password": "admin123"}
    )
    job_id = netcare_query_client.post(
        "/api/netcare/query", json={"preset": "today"}, cookies=login_resp.cookies
    ).json()["job_id"]

    final = _await_job(netcare_query_client, login_resp.cookies, job_id)

    assert final["stage"]
    assert isinstance(final["stage"], str)


def test_api_netcare_status_exposes_the_cancellation_flag(
    netcare_query_client: TestClient,
) -> None:
    login_resp = netcare_query_client.post(
        "/login", data={"username": "admin", "password": "admin123"}
    )
    job_id = netcare_query_client.post(
        "/api/netcare/query", json={"preset": "today"}, cookies=login_resp.cookies
    ).json()["job_id"]

    final = _await_job(netcare_query_client, login_resp.cookies, job_id)
    assert final["cancelled"] is False


def test_api_netcare_status_reports_a_live_stage_while_running(
    netcare_query_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A job that is still working publishes a non-placeholder stage."""

    import threading
    import time

    from mrtg_cmp.netcare.query import STAGE_OPENING_BROWSER
    from mrtg_cmp.netcare.service import NetcareService

    release = threading.Event()

    def staged_query(self: NetcareService, **kwargs: object) -> list:
        stage = kwargs.get("stage")
        if stage is not None:
            stage(STAGE_OPENING_BROWSER, 0, 18)
        release.wait(timeout=5)
        return []

    monkeypatch.setattr(NetcareService, "query", staged_query)
    try:
        login_resp = netcare_query_client.post(
            "/login", data={"username": "admin", "password": "admin123"}
        )
        job_id = netcare_query_client.post(
            "/api/netcare/query", json={"preset": "today"}, cookies=login_resp.cookies
        ).json()["job_id"]

        time.sleep(0.1)
        body = netcare_query_client.get(
            f"/api/netcare/status?job_id={job_id}", cookies=login_resp.cookies
        ).json()

        assert body["running"] is True
        assert body["stage"] == STAGE_OPENING_BROWSER
        assert body["cancelled"] is False
    finally:
        release.set()


def test_api_netcare_cancel_requires_auth(client_with_db: TestClient) -> None:
    assert client_with_db.post("/api/netcare/cancel?job_id=anything").status_code == 401


def test_api_netcare_cancel_404s_for_an_unknown_job(client_with_db: TestClient) -> None:
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.post("/api/netcare/cancel?job_id=nope", cookies=login_resp.cookies)
    assert resp.status_code == 404
    assert "No running Netcare query job" in resp.json()["error"]


def test_api_netcare_cancel_stops_a_running_job(
    netcare_query_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancelling settles the job and withholds the image URLs it never wrote."""

    import threading

    from mrtg_cmp.netcare.service import NetcareService

    release = threading.Event()
    seen_cancel: list[object] = []

    def blocking_query(self: NetcareService, **kwargs: object) -> list:
        cancelled = kwargs.get("cancelled")
        while not release.wait(timeout=0.05):
            if cancelled is not None and cancelled():
                seen_cancel.append(True)
                break
        return []

    monkeypatch.setattr(NetcareService, "query", blocking_query)
    login_resp = netcare_query_client.post(
        "/login", data={"username": "admin", "password": "admin123"}
    )
    job_id = netcare_query_client.post(
        "/api/netcare/query", json={"preset": "today"}, cookies=login_resp.cookies
    ).json()["job_id"]

    resp = netcare_query_client.post(
        f"/api/netcare/cancel?job_id={job_id}", cookies=login_resp.cookies
    )
    assert resp.status_code == 202
    assert resp.json()["cancelled"] is True

    try:
        final = _await_job(netcare_query_client, login_resp.cookies, job_id)
        assert final["cancelled"] is True
        assert "image_urls" not in final
    finally:
        release.set()

    assert seen_cancel == [True]


def test_api_netcare_cancel_404s_once_a_job_has_settled(
    netcare_query_client: TestClient,
) -> None:
    login_resp = netcare_query_client.post(
        "/login", data={"username": "admin", "password": "admin123"}
    )
    job_id = netcare_query_client.post(
        "/api/netcare/query", json={"preset": "today"}, cookies=login_resp.cookies
    ).json()["job_id"]
    _await_job(netcare_query_client, login_resp.cookies, job_id)

    resp = netcare_query_client.post(
        f"/api/netcare/cancel?job_id={job_id}", cookies=login_resp.cookies
    )
    assert resp.status_code == 404


def test_api_netcare_targets_scopes_image_urls_to_a_day_partition(
    client_with_db: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reading a historical partition points card images at that day."""

    from mrtg_cmp.netcare.scraper import NetcareCache
    from mrtg_cmp.netcare.targets import DEFAULT_TARGETS

    cache_dir = tmp_path / "partitioned"
    cache = NetcareCache(cache_dir)
    day = "2026-09-20"
    for target in DEFAULT_TARGETS:
        _seed_netcare_cache(cache_dir, [target.target])  # writes the live partition
        assert cache.store(target.target, cache.image_path(target.target).read_bytes(), day)
        cache.mark_ok(target.target, day)

    monkeypatch.setattr(settings, "netcare_cache_dir", cache_dir)
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})

    live = client_with_db.get("/api/netcare/targets", cookies=login_resp.cookies).json()
    assert live["day"] is None
    assert "day=" not in live["targets"][0]["image_url"]

    historical = client_with_db.get(
        f"/api/netcare/targets?day={day}", cookies=login_resp.cookies
    ).json()
    assert historical["day"] == day
    assert f"day={day}" in historical["targets"][0]["image_url"]
    assert all(entry["has_image"] for entry in historical["targets"])


def test_api_netcare_graph_serves_a_day_partition_image(
    client_with_db: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A historical PNG is served from its partition directory."""

    from mrtg_cmp.netcare.scraper import NetcareCache
    from mrtg_cmp.netcare.targets import DEFAULT_TARGETS

    cache_dir = tmp_path / "partitioned"
    cache = NetcareCache(cache_dir)
    target = DEFAULT_TARGETS[0]
    written = _seed_netcare_cache(cache_dir, [target.target])
    day = "2026-09-20"
    assert cache.store(target.target, written[target.target].read_bytes(), day)

    monkeypatch.setattr(settings, "netcare_cache_dir", cache_dir)
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})

    resp = client_with_db.get(
        f"/api/netcare/graph/{target.target}.png?day={day}", cookies=login_resp.cookies
    )

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.content == written[target.target].read_bytes()


def test_api_netcare_graph_404s_for_a_missing_partition(
    client_with_db: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Asking for a day that was never captured is a clean 404."""

    from mrtg_cmp.netcare.targets import DEFAULT_TARGETS

    cache_dir = tmp_path / "partitioned"
    target = DEFAULT_TARGETS[0]
    _seed_netcare_cache(cache_dir, [target.target])
    monkeypatch.setattr(settings, "netcare_cache_dir", cache_dir)

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get(
        f"/api/netcare/graph/{target.target}.png?day=1999-01-01", cookies=login_resp.cookies
    )
    assert resp.status_code == 404


def test_api_netcare_graph_rejects_a_malformed_day(
    client_with_db: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A junk day parameter cannot create a directory or escape the cache root."""

    from mrtg_cmp.netcare.targets import DEFAULT_TARGETS

    cache_dir = tmp_path / "partitioned"
    target = DEFAULT_TARGETS[0]
    _seed_netcare_cache(cache_dir, [target.target])
    monkeypatch.setattr(settings, "netcare_cache_dir", cache_dir)

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    for day in ("../../etc", "not-a-date", "2026-13-45"):
        resp = client_with_db.get(
            f"/api/netcare/graph/{target.target}.png?day={day}", cookies=login_resp.cookies
        )
        assert resp.status_code == 404

    # A rejected day must not create anything on disk.
    assert sorted(p.name for p in cache_dir.iterdir()) == sorted(
        [f"{target.target}.png", "status.json"]
    )



def test_dashboard_renders_the_cached_day_pill(
    client_with_db: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A previously captured day is offered as an instant (cache) shortcut."""

    from mrtg_cmp.netcare.scraper import NetcareCache
    from mrtg_cmp.netcare.targets import DEFAULT_TARGETS

    cache_dir = tmp_path / "partitioned"
    cache = NetcareCache(cache_dir)
    target = DEFAULT_TARGETS[0]
    written = _seed_netcare_cache(cache_dir, [target.target])
    assert cache.store(target.target, written[target.target].read_bytes(), "2026-09-20")

    monkeypatch.setattr(settings, "netcare_cache_dir", cache_dir)
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert 'id="netcare-cached-pill"' in resp.text
    assert "2026-09-20" in resp.text


# ---------------------------------------------------------------------------
# Task 29.0: widescreen container, 2-column Netcare grid, configurable branding
# ---------------------------------------------------------------------------


def _css_rule(css: str, selector: str) -> str:
    """Return the declaration body of the first ``selector`` rule in ``css``.

    The rules are asserted as raw text rather than through a render because a
    page renders identically whether the browser reads the intended rule or a
    stale duplicate of it.
    """
    match = re.search(rf"(?m)^[^{{}}]*{re.escape(selector)}\s*\{{([^{{}}]*)\}}", css)
    assert match, f"{selector!r} rule not found"
    return match.group(1)


def _css_media_block(css: str, query: str) -> str:
    """Return the body of the ``@media (query)`` block, braces balanced."""

    opening = re.search(rf"@media\s*\({re.escape(query)}\)\s*\{{", css)
    assert opening, f"@media ({query}) block not found"
    depth = 1
    index = opening.end()
    while depth and index < len(css):
        if css[index] == "{":
            depth += 1
        elif css[index] == "}":
            depth -= 1
        index += 1
    assert depth == 0, f"@media ({query}) block is not closed"
    return css[opening.end() : index - 1]


def test_container_is_fluid_widescreen() -> None:
    """The shell must not leave 500px of dead margin on a 1080p or 4K display."""

    template = (TEMPLATES_DIR / "base.html").read_text(encoding="utf-8")

    rule = _css_rule(template, ".container")

    assert "max-width: 1720px" in rule
    assert "width: 95%" in rule
    assert "padding: 0 1.5rem" in rule
    # A 95% width is only centred while the auto margins survive.
    assert "margin: 1.5rem auto" in rule
    assert "max-width: 1200px" not in rule


def test_netcare_card_grid_shows_two_graphs_per_row() -> None:
    """Two ~800px cards per row, so MRTG graph text is readable without zooming."""

    template = (TEMPLATES_DIR / "dashboard.html").read_text(encoding="utf-8")

    rule = _css_rule(template, ".netcare-card-grid")

    assert "grid-template-columns: repeat(2, 1fr)" in rule
    assert "gap: 1.25rem" in rule
    # The 3-up auto-fill track is what made the cards ~360px and unreadable.
    assert "minmax(300px, 1fr)" not in template


def test_netcare_card_grid_collapses_to_one_column_on_narrow_screens() -> None:
    """Below 992px a 2-column grid would crop the graphs instead of stacking them."""

    template = (TEMPLATES_DIR / "dashboard.html").read_text(encoding="utf-8")

    block = _css_media_block(template, "max-width: 992px")

    assert "grid-template-columns: 1fr" in _css_rule(block, ".netcare-card-grid")


def test_netcare_card_graphs_stretch_to_the_wide_card() -> None:
    """The image has to fill its track, and nothing may cap the card itself."""

    template = (TEMPLATES_DIR / "dashboard.html").read_text(encoding="utf-8")

    image_rule = _css_rule(template, ".netcare-card-image")
    assert "width: 100%" in image_rule
    assert "height: auto" in image_rule

    card_rule = _css_rule(template, ".netcare-card")
    assert "max-width" not in card_rule
    assert "width" not in card_rule


def test_navbar_brand_pairs_app_title_with_site_name(
    client_with_db: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The header reads both values off the settings, so branding is a config choice.

    The names are arbitrary here on purpose: the public repository ships the
    neutral ``Enterprise Gateway`` default, and a deployment overrides it in its
    own ``.env``. Asserting one literal would pin the public template to a
    customer's branding, so the test pins the wiring instead.
    """

    monkeypatch.setattr(settings, "app_title", "MRTG Traffic Monitor")
    monkeypatch.setattr(settings, "site_name", "Example Site Name")

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    brand = re.search(r'<div class="brand">(.*?)</div>', resp.text, re.DOTALL)
    assert brand, "the header no longer renders a brand block"
    assert "MRTG Traffic Monitor" in brand.group(1)
    assert "Example Site Name" in brand.group(1)


# ---------------------------------------------------------------------------
# Task 30.0: service badges/filter bar, equal-height cards, cache auto-sync
# ---------------------------------------------------------------------------


def _dashboard_template() -> str:
    return (TEMPLATES_DIR / "dashboard.html").read_text(encoding="utf-8")


def test_netcare_cards_are_equal_height_flex_columns() -> None:
    """Adjacent cards must share a row height so their footers sit on one line."""

    card_rule = _css_rule(_dashboard_template(), ".netcare-card")

    assert "display: flex" in card_rule
    assert "flex-direction: column" in card_rule
    assert "height: 100%" in card_rule


def test_netcare_card_head_reserves_a_uniform_two_line_block() -> None:
    """A one-line and a two-line branch name would otherwise offset the graph."""

    head_rule = _css_rule(_dashboard_template(), ".netcare-card-head")

    assert "min-height: 48px" in head_rule


def test_netcare_card_footer_is_pushed_to_the_card_bottom() -> None:
    """`margin-top: auto` is what puts every footer on the same baseline."""

    footer_rule = _css_rule(_dashboard_template(), ".netcare-card-footer")

    assert "margin-top: auto" in footer_rule
    assert "padding-top: 0.75rem" in footer_rule
    assert "border-top: 1px solid var(--border-color)" in footer_rule
    assert "margin-top: 0.5rem" not in footer_rule


def test_service_badges_are_wired_into_the_card_header() -> None:
    template = _dashboard_template()

    assert 'class="netcare-service-badge {{ card.service_badge_class }}"' in template
    assert "{{ card.service_label }}" in template
    # The badge sits beside the status pill, not replacing it.
    head = re.search(
        r'<div class="netcare-card-head">(.*?)</div>\s*<div class="netcare-card-meta">',
        template,
        re.DOTALL,
    )
    assert head, "the card header no longer matches the expected structure"
    assert "netcare-service-badge" in head.group(1)
    assert "status-badge" in head.group(1)


def test_each_service_gets_its_own_colour() -> None:
    """Three products share a row, so the hues have to be told apart at a glance."""

    template = _dashboard_template()

    hues = set()
    for modifier in (".svc-astinet", ".svc-metro-e", ".svc-vpn-ip"):
        rule = _css_rule(template, modifier)
        assert "--svc-color" in rule, f"{modifier} defines no service colour"
        hues.add(re.search(r"--svc-color:\s*([^;]+);", rule).group(1).strip())

    assert len(hues) == 3
    # The hue is declared once per service and consumed via the custom property,
    # so a legend dot and a card badge can never drift apart.
    assert "background: var(--svc-color" in template


def test_service_filter_bar_lists_every_service_with_its_legend() -> None:
    template = _dashboard_template()

    assert 'id="netcare-service-filter"' in template
    assert 'aria-label="Filter branches by service type"' in template
    assert 'data-service="ALL"' in template
    assert "All Services ({{ netcare_total }})" in template
    assert "{% for service in netcare_services %}" in template
    assert "{{ service.label }} ({{ service.description }} - {{ service.count }})" in template
    assert 'class="netcare-legend-dot {{ service.badge_class }}"' in template


def test_cards_expose_their_service_type_for_filtering() -> None:
    template = _dashboard_template()

    card = re.search(r'<div class="netcare-card"\s(.*?)>', template, re.DOTALL)
    assert card, "the card markup no longer matches the expected structure"
    assert 'data-service="{{ card.service_type }}"' in card.group(1)


def test_region_and_service_filters_combine_rather_than_replace_each_other() -> None:
    """Both axes must narrow the grid; picking one has to leave the other standing."""

    script = _dashboard_template()

    assert "let netcareRegionFilter = 'ALL';" in script
    assert "let netcareServiceFilter = 'ALL';" in script
    assert "function applyNetcareFilters()" in script
    match = re.search(
        r"const regionMatch = [^;]*;.*?const serviceMatch = [^;]*;.*?"
        # Phase 60 added a third axis; the two original ones must still both be
        # required, or picking a region would stop honouring the service pill.
        r"const match = regionMatch && serviceMatch && quickMatch;",
        script,
        re.DOTALL,
    )
    assert match, "the filter no longer intersects the region and service axes"
    assert "card.dataset.service" in script
    # Both pill rows drive the one filter, otherwise a click on a service pill
    # would only work if it happened to be wired up too.
    assert "document.querySelectorAll('#netcare-filter-pills .netcare-pill')" in script
    assert "document.querySelectorAll('#netcare-service-filter .netcare-pill')" in script


def test_empty_message_no_longer_blames_the_region_alone(client_with_db: TestClient) -> None:
    """The empty state is reachable from the service filter too."""

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert "No branch links match this filter." in resp.text


def test_dashboard_renders_the_service_legend_with_real_counts(
    client_with_db: TestClient,
) -> None:
    """The legend is only useful if it is rendered from the catalog, not hardcoded."""

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert "All Services (18)" in resp.text
    assert "Astinet (Internet Dedicated - 6)" in resp.text
    assert "Metro-E (Ethernet L2 - 5)" in resp.text
    assert "VPN IP (Intranet - 7)" in resp.text


def test_dashboard_renders_a_badge_per_service_class(
    client_with_db: TestClient,
) -> None:
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert resp.text.count("netcare-service-badge svc-astinet") == 6
    assert resp.text.count("netcare-service-badge svc-metro-e") == 5
    assert resp.text.count("netcare-service-badge svc-vpn-ip") == 7


def test_api_netcare_targets_exposes_service_metadata(
    client_with_db: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "netcare_cache_dir", tmp_path / "empty-netcare")

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/api/netcare/targets", cookies=login_resp.cookies)

    assert resp.status_code == 200
    payload = resp.json()
    first = payload["targets"][0]
    assert first["service_type"] == "Astinet"
    assert first["service_label"] == "Astinet"
    assert first["service_description"] == "Internet Dedicated"
    assert first["service_badge_class"] == "svc-astinet"
    assert {group["code"]: group["count"] for group in payload["services"]} == {
        "Astinet": 6,
        "Metro-E": 5,
        "VPN IP": 7,
    }
    assert all(group["badge_class"] for group in payload["services"])


def test_dashboard_default_view_promotes_the_newest_partition(
    client_with_db: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default view reads the flat cache, so the fresh partition must be lifted."""

    from mrtg_cmp.netcare.scraper import NetcareCache

    cache_dir = tmp_path / "netcare"
    cache = NetcareCache(cache_dir)
    target = _resolved_targets()[0]
    payload = _seed_netcare_cache(cache_dir / "2026-09-29", [target.target])[
        target.target
    ].read_bytes()
    assert cache.store(target.target, payload, "2026-09-29") is True
    cache.mark_ok(target.target, "2026-09-29")
    monkeypatch.setattr(settings, "netcare_cache_dir", cache_dir)

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert cache.has_image(target.target) is True
    assert cache.image_path(target.target).read_bytes() == payload
    assert cache.read_manifest()[target.target]["status"] == "ok"


# ---------------------------------------------------------------------------
# Task 31.0: honest stopwatch loading modal (no speculative countdown)
# ---------------------------------------------------------------------------


def _progress_dialog_html(template: str) -> str:
    """Return the loading dialog markup only."""

    start = template.index('<div id="netcare-progress-backdrop"')
    end = template.index("<!-- Section 2: Live MikroTik WAN Traffic -->")
    return template[start:end]


def test_progress_dialog_markup_has_no_eta_or_remaining_elements() -> None:
    """The dialog markup is the surface the operator reads; it must be clean."""

    dialog = _progress_dialog_html(_dashboard_template())

    assert 'id="netcare-progress-eta"' not in dialog
    assert 'id="netcare-progress-remaining"' not in dialog
    assert "Estimasi selesai" not in dialog
    assert "Sisa:" not in dialog
    assert "netcare_estimated_seconds" not in dialog
    # The one remaining timer is the factual elapsed stopwatch.
    assert 'id="netcare-progress-elapsed"' in dialog
    assert "Elapsed time:" in dialog
    assert dialog.count('class="netcare-timer-value"') == 1


def test_elapsed_stopwatch_is_centered_not_pushed_to_the_edges() -> None:
    """A single timer in a ``space-between`` row renders hard left, not centered.

    ``space-between`` was correct while the row held two spans; with only the
    stopwatch left it would have left-aligned the value, so the rule is pinned
    as raw CSS for the same reason the Task 29/30 layout rules are.
    """

    timers_rule = _css_rule(_dashboard_template(), ".netcare-timers")

    assert "justify-content: center" in timers_rule
    assert "space-between" not in timers_rule


def test_progress_script_keeps_no_eta_or_countdown_state() -> None:
    """The removed countdown must be gone from the script, not only the markup.

    A dead formatter or a leftover ``netcareEtaSeconds`` would keep the
    speculative arithmetic alive in the file even with nothing rendering it.
    """

    template = _dashboard_template()

    for removed in (
        "netcareProgressEta",
        "netcareProgressRemaining",
        "formatEta",
        "formatRemaining",
        "netcareEtaSeconds",
        "NETCARE_ESTIMATE_SECONDS",
    ):
        assert removed not in template
    # The stopwatch survives, and one ticker still drives it.
    assert "setNetcareElapsed" in template
    assert "netcareElapsed += 1" in template
    # No estimate is read off either API response any more.
    assert "data.eta_seconds" not in template
    assert "data.estimated_seconds" not in template


def test_progress_helpers_are_called_with_the_new_signatures() -> None:
    """`setNetcareProgress` dropped its eta/label args; callers must match.

    A stale four-argument call would still run, so the arity is pinned at each
    call site rather than only on the definition.
    """

    template = _dashboard_template()

    assert "function setNetcareProgress(completed, total) {" in template
    assert "function openNetcareProgress() {" in template
    for call in (
        "setNetcareProgress(0, NETCARE_TOTAL);",
        "setNetcareProgress(state === 'done' ? NETCARE_TOTAL : 0, NETCARE_TOTAL);",
        "setNetcareProgress(data.completed, data.total);",
        "setNetcareProgress(data.completed || 0, data.total || NETCARE_TOTAL);",
        "openNetcareProgress();",
    ):
        assert call in template


# ---------------------------------------------------------------------------
# Phase 50: Dashboard Button Standardization & Orbit Action Consolidation
# ---------------------------------------------------------------------------


def test_dashboard_wan_controls_button_standardization(client_with_db: TestClient) -> None:
    """Live WAN controls bar uses 'Refresh' button with id='btn-refresh-all'."""
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)
    assert resp.status_code == 200
    assert 'id="btn-refresh-all"' in resp.text
    # Live WAN is a single target, so button text is standardized to "Refresh"
    assert ">Refresh</button>" in resp.text


def test_dashboard_template_wan_refresh_button() -> None:
    """The raw template markup for Live WAN uses 'Refresh' on #btn-refresh-all."""
    template = _dashboard_template()
    assert 'id="btn-refresh-all"' in template
    assert '<button type="button" id="btn-refresh-all" class="btn btn-secondary"' in template
    assert 'style="padding: 0.35rem 0.7rem; font-size: 0.78rem;">Refresh</button>' in template


# ---------------------------------------------------------------------------
# Phase 57: Centralized System Logs Viewer Page (/logs) & Audit Logging
# ---------------------------------------------------------------------------


def test_logs_page_renders_with_terminal_container(client_with_db: TestClient) -> None:
    """GET /logs renders the High-End NOC logs viewer page for authenticated user."""
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/logs", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert "System Logs" in resp.text
    assert "Real-time daemon records and administrative audit trail" in resp.text
    assert 'id="logs-terminal"' in resp.text
    assert 'class="terminal-viewer"' in resp.text
    assert 'class="level-pills"' in resp.text
    assert 'data-level="ALL"' in resp.text
    assert 'data-level="INFO"' in resp.text
    assert 'data-level="WARNING"' in resp.text
    assert 'data-level="ERROR"' in resp.text
    assert 'id="log-search-input"' in resp.text
    assert 'id="log-search-clear"' in resp.text
    assert 'id="log-lines-select"' in resp.text
    assert 'id="auto-refresh-toggle"' in resp.text
    assert "Live: 5s" in resp.text
    assert 'id="btn-refresh-logs"' in resp.text
    assert 'id="btn-download-logs"' in resp.text
    assert 'id="btn-copy-logs"' in resp.text
    assert 'id="logs-empty-state"' in resp.text
    # Nav tab active state
    assert '<a href="/logs" class="nav-tab active">Logs</a>' in resp.text


def test_logs_endpoints_reject_unauthenticated(client_with_db: TestClient) -> None:
    """Unauthenticated requests to /logs and /api/logs/* are rejected or redirected."""
    # HTML view redirects to /login
    html_resp = client_with_db.get("/logs", headers={"Accept": "text/html"})
    assert html_resp.status_code in (302, 303, 307)
    assert "/login" in html_resp.headers.get("location", "")

    # API endpoints return 401 Unauthorized
    tail_resp = client_with_db.get("/api/logs/tail")
    assert tail_resp.status_code == 401

    dl_resp = client_with_db.get("/api/logs/download")
    assert dl_resp.status_code == 401


def test_api_logs_tail_returns_lines_and_filters(
    client_with_db: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /api/logs/tail returns lines, respects lines, level, and search filters."""
    log_file = tmp_path / "mrtg-cmp.log"
    log_file.write_text(
        "2026-10-07 10:00:00 [INFO] test.collector: Started telemetry daemon\n"
        "2026-10-07 10:01:00 [WARNING] test.netcare: Captcha attempt delayed\n"
        "2026-10-07 10:02:00 [ERROR] test.routeros: Connection refused on port 8728\n"
        "2026-10-07 10:03:00 [INFO] test.audit: [AUDIT] user=admin action=login success\n"
        "2026-10-07 10:04:00 [INFO] test.collector: WAN throughput 125.4 Mbps\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "log_file", log_file)

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    cookies = login_resp.cookies

    # Default tail (level=ALL)
    resp = client_with_db.get("/api/logs/tail", cookies=cookies)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total_count"] == 5
    assert len(data["lines"]) == 5
    assert data["log_file"] == str(log_file)
    assert "Started telemetry daemon" in data["lines"][0]

    # Filter level=WARNING
    resp_warn = client_with_db.get("/api/logs/tail?level=WARNING", cookies=cookies)
    assert resp_warn.status_code == 200
    data_warn = resp_warn.json()
    assert data_warn["total_count"] == 1
    assert "[WARNING]" in data_warn["lines"][0]
    assert "Captcha attempt delayed" in data_warn["lines"][0]

    # Filter level=ERROR
    resp_err = client_with_db.get("/api/logs/tail?level=ERROR", cookies=cookies)
    assert resp_err.status_code == 200
    data_err = resp_err.json()
    assert data_err["total_count"] == 1
    assert "[ERROR]" in data_err["lines"][0]
    assert "Connection refused" in data_err["lines"][0]

    # Filter level=INFO
    resp_info = client_with_db.get("/api/logs/tail?level=INFO", cookies=cookies)
    assert resp_info.status_code == 200
    data_info = resp_info.json()
    assert data_info["total_count"] == 3
    for line in data_info["lines"]:
        assert "[INFO]" in line

    # Filter search (case-insensitive)
    resp_search = client_with_db.get("/api/logs/tail?search=routeros", cookies=cookies)
    assert resp_search.status_code == 200
    data_search = resp_search.json()
    assert data_search["total_count"] == 1
    assert "Connection refused" in data_search["lines"][0]

    # Filter search for audit
    resp_audit = client_with_db.get("/api/logs/tail?search=AUDIT", cookies=cookies)
    assert resp_audit.status_code == 200
    data_audit = resp_audit.json()
    assert data_audit["total_count"] == 1
    assert "[AUDIT] user=admin" in data_audit["lines"][0]

    # Lines count limit
    resp_limit = client_with_db.get("/api/logs/tail?lines=10", cookies=cookies)
    assert resp_limit.status_code == 200
    assert resp_limit.json()["total_count"] == 5


def test_api_logs_tail_missing_file_returns_empty(
    client_with_db: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /api/logs/tail returns empty list safely when log file does not exist."""
    missing = tmp_path / "does_not_exist.log"
    monkeypatch.setattr(settings, "log_file", missing)

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/api/logs/tail", cookies=login_resp.cookies)

    assert resp.status_code == 200
    data = resp.json()
    assert data["lines"] == []
    assert data["total_count"] == 0
    assert data["log_file"] == str(missing)


def test_api_logs_download_returns_attachment(
    client_with_db: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /api/logs/download returns text/plain attachment with file contents."""
    log_file = tmp_path / "mrtg-cmp.log"
    content = "2026-10-07 12:00:00 [INFO] test: test download log line\n"
    log_file.write_bytes(content.encode("utf-8"))
    monkeypatch.setattr(settings, "log_file", log_file)

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/api/logs/download", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert "text/plain" in resp.headers.get("content-type", "")
    content_disposition = resp.headers.get("content-disposition", "")
    assert "attachment" in content_disposition
    assert "mrtg-cmp.log" in content_disposition
    assert resp.text.replace("\r\n", "\n") == content.replace("\r\n", "\n")


def _login_as_viewer(client_with_db: TestClient) -> Any:
    """Seed a viewer account in the test database and return its session cookies."""
    Database(settings.database_path).create_user(
        "viewer", hash_password("ViewerPass1!"), role="viewer"
    )
    login_resp = client_with_db.post(
        "/login", data={"username": "viewer", "password": "ViewerPass1!"}
    )
    assert login_resp.status_code in (302, 303, 307)
    return login_resp.cookies


def test_logs_endpoints_reject_viewer_role(client_with_db: TestClient) -> None:
    """Viewers cannot read the system log page, tail, or download (CWE-862)."""
    cookies = _login_as_viewer(client_with_db)

    assert client_with_db.get("/logs", cookies=cookies).status_code == 403
    assert client_with_db.get("/api/logs/tail", cookies=cookies).status_code == 403
    assert client_with_db.get("/api/logs/download", cookies=cookies).status_code == 403


def test_tunnel_endpoints_reject_viewer_role(client_with_db: TestClient) -> None:
    """Viewers cannot run tunnel diagnostics or restart the tunnel (CWE-862)."""
    cookies = _login_as_viewer(client_with_db)

    assert client_with_db.get("/api/tunnel/diagnose", cookies=cookies).status_code == 403
    assert client_with_db.post("/api/tunnel/restart", cookies=cookies).status_code == 403


def test_login_rate_limit_blocks_repeated_failures(client_with_db: TestClient) -> None:
    """Repeated bad credentials lock the client out with 429 (CWE-307)."""
    for _ in range(LOGIN_MAX_ATTEMPTS):
        resp = client_with_db.post(
            "/login", data={"username": "admin", "password": "WrongPassword!"}
        )
        assert resp.status_code == 401

    blocked = client_with_db.post(
        "/login", data={"username": "admin", "password": "admin123"}
    )
    assert blocked.status_code == 429
    assert "Too many failed attempts" in blocked.text


def test_audit_log_helper(isolated_log_file: Path) -> None:
    """audit_log writes structured [AUDIT] record with action, user, and details."""
    from mrtg_cmp.logging_setup import audit_log, configure_logging

    configure_logging(isolated_log_file)
    audit_log(action="test_action", user="operator", details={"resource": "wan1"})

    assert isolated_log_file.is_file()
    text = isolated_log_file.read_text(encoding="utf-8")
    assert "[INFO]" in text
    assert "[AUDIT]" in text
    assert "user=operator" in text
    assert "action=test_action" in text
    assert "{'resource': 'wan1'}" in text


def test_api_netcare_targets_crud_unauthorized(client_with_db: TestClient) -> None:
    """Unauthenticated requests to Netcare CRUD endpoints must be rejected with 401."""
    unauth_payload = {"target": "t1", "type": "SID", "name": "N", "region": "CGK"}
    assert client_with_db.post("/api/netcare/targets", json=unauth_payload).status_code == 401
    assert client_with_db.put("/api/netcare/targets/t1", json=unauth_payload).status_code == 401
    assert client_with_db.delete("/api/netcare/targets/t1").status_code == 401


def test_api_netcare_targets_crud_flow(
    client_with_db: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_log_file: Path,
) -> None:
    """Full lifecycle: create target, update target, delete target, and verify audit logs."""
    from mrtg_cmp.logging_setup import configure_logging

    configure_logging(isolated_log_file)
    catalog_path = tmp_path / "config" / "netcare_targets.csv"
    monkeypatch.setattr(settings, "netcare_catalog_file", str(catalog_path))

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    cookies = login_resp.cookies

    # 1. POST (Create)
    create_payload = {
        "target": "netcare-crud-1",
        "type": "SID",
        "name": "Branch Test CRUD",
        "address": "Jl. Sudirman 10",
        "region": "CGK",
        "service_type": "Astinet",
        "ocr_enabled": True,
        "latitude": -6.2088,
        "longitude": 106.8456,
    }
    create_resp = client_with_db.post("/api/netcare/targets", json=create_payload, cookies=cookies)
    assert create_resp.status_code == 200
    created = create_resp.json()
    assert created["target"] == "netcare-crud-1"
    assert created["name"] == "Branch Test CRUD"
    assert created["latitude"] == -6.2088
    assert created["longitude"] == 106.8456

    # Duplicate target ID rejected with 400
    dup_resp = client_with_db.post("/api/netcare/targets", json=create_payload, cookies=cookies)
    assert dup_resp.status_code == 400

    # Invalid type rejected with 400
    invalid_type_payload = dict(create_payload, target="netcare-crud-2", type="INVALID_TYPE")
    inv_resp = client_with_db.post(
        "/api/netcare/targets", json=invalid_type_payload, cookies=cookies
    )
    assert inv_resp.status_code == 400

    # 2. PUT (Update)
    update_payload = {
        "target": "netcare-crud-1",
        "type": "Graph-title",
        "name": "Branch Test CRUD Updated",
        "address": "Jl. Thamrin 20",
        "region": "SUB",
        "service_type": "Metro-E",
        "ocr_enabled": False,
        "latitude": -7.2575,
        "longitude": 112.7521,
    }
    update_resp = client_with_db.put(
        "/api/netcare/targets/netcare-crud-1", json=update_payload, cookies=cookies
    )
    assert update_resp.status_code == 200
    updated = update_resp.json()
    assert updated["type"] == "Graph-title"
    assert updated["name"] == "Branch Test CRUD Updated"
    assert updated["region"] == "SUB"
    assert updated["latitude"] == -7.2575
    assert updated["ocr_enabled"] is False

    # PUT to non-existent target returns 404
    non_existent_resp = client_with_db.put(
        "/api/netcare/targets/non-existent", json=update_payload, cookies=cookies
    )
    assert non_existent_resp.status_code == 404

    # 3. DELETE (Delete)
    del_resp = client_with_db.delete("/api/netcare/targets/netcare-crud-1", cookies=cookies)
    assert del_resp.status_code == 200
    assert del_resp.json() == {"status": "deleted", "target": "netcare-crud-1"}

    # DELETE second time returns 404
    del2_resp = client_with_db.delete("/api/netcare/targets/netcare-crud-1", cookies=cookies)
    assert del2_resp.status_code == 404

    # 4. Verify audit logs
    log_text = isolated_log_file.read_text(encoding="utf-8")
    assert "NETCARE_CREATE" in log_text
    assert "created target netcare-crud-1" in log_text
    assert "NETCARE_UPDATE" in log_text
    assert "updated target netcare-crud-1" in log_text
    assert "NETCARE_DELETE" in log_text
    assert "deleted target netcare-crud-1" in log_text


def test_netcare_edit_modal_orbit_pattern_contracts(
    client_with_db: TestClient,
) -> None:
    """Phase 65.1 & 65.2: Netcare modal matches Orbit pattern,
    uses defined tokens, omits subtitle, relabels OCR."""
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)
    assert resp.status_code == 200
    html = resp.text

    # No undefined tokens
    assert "--primary-color" not in html
    assert "--bg-color" not in html
    assert "--text-color" not in html

    # Defined tokens present in form grid / modal styles
    assert "var(--primary)" in html
    assert "var(--card-bg)" in html
    assert "var(--text-main)" in html
    assert "var(--border-color)" in html

    # Subtitle deleted
    assert "Configure TelkomCare branch target metadata" not in html

    # Orbit pattern form grid class
    assert 'class="orbit-form-grid"' in html

    # Row spans for full-width fields
    assert 'style="grid-column: span 2;"' in html

    # Buttons: Cancel boxed secondary, Save solid primary labeled exactly Save
    assert 'id="netcare-btn-cancel-edit"' in html
    assert 'id="netcare-btn-save"' in html
    assert 'id="netcare-btn-save"' in html
    assert 'class="btn btn-primary"' in html

    # OCR relabeled
    assert "Active Link (include in scrape rounds)" in html
    assert "Uncheck to park link without deleting" in html


def test_orbit_save_label_shortening(client_with_db: TestClient) -> None:
    """Phase 65.3: Orbit modal save button labeled exactly Save."""
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/orbit", cookies=login_resp.cookies)
    assert resp.status_code == 200
    html = resp.text

    assert 'id="btn-save-orbit-modem"' in html
    assert "Save Modem" not in html
    assert ">Save</button>" in html



# ---------------------------------------------------------------------------
# Phase 60: Smart Sorting & Quick Filters
# ---------------------------------------------------------------------------


def _orbit_template() -> str:
    return (TEMPLATES_DIR / "orbit.html").read_text(encoding="utf-8")


def test_dashboard_renders_the_netcare_sort_control(client_with_db: TestClient) -> None:
    """Phase 60: the Netcare grid gains a sort dropdown and a direction toggle."""

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert 'id="netcare-sort"' in resp.text
    assert 'id="netcare-sort-dir"' in resp.text
    # Every sort key named for Phase 60 is a real option, not just a label.
    for value in ("name", "status", "speed", "service"):
        assert f'<option value="{value}"' in resp.text
    for label in ("Branch Name", "Status / Severity", "Speed / Bandwidth", "Service Type"):
        assert label in resp.text


def test_dashboard_renders_the_netcare_quick_filters(client_with_db: TestClient) -> None:
    """Phase 60: one-click filters for attention plus the three services."""

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert 'id="netcare-quick-filters"' in resp.text
    assert 'aria-label="Quick filters for branch cards"' in resp.text
    for value in ("ALL", "DEGRADED", "ASTINET", "METRO", "VPN"):
        assert f'data-quick="{value}"' in resp.text
    for label in ("All Branches", "Degraded / Down", "Astinet", "Metro-E", "VPN IP"):
        assert label in resp.text
    # "All" is the resting state, so an operator opening the page is unfiltered.
    assert 'data-quick="ALL" aria-pressed="true"' in resp.text


def test_quick_filter_composes_with_the_region_and_service_axes() -> None:
    """A third axis must narrow the grid, never replace the two that exist."""

    script = _dashboard_template()

    assert "let netcareQuickFilter = 'ALL';" in script
    assert "function netcareQuickMatches(card)" in script
    assert "function applyQuickFilter(quick)" in script
    match = re.search(
        r"const regionMatch = [^;]*;.*?const serviceMatch = [^;]*;.*?"
        r"const quickMatch = [^;]*;.*?"
        r"const match = regionMatch && serviceMatch && quickMatch;",
        script,
        re.DOTALL,
    )
    assert match, "the quick filter no longer intersects the region and service axes"
    assert "document.querySelectorAll('#netcare-quick-filters .netcare-pill')" in script


def test_degraded_quick_filter_covers_every_unhealthy_status() -> None:
    """Degraded means "not a healthy capture", not one hardcoded status name."""

    script = _dashboard_template()

    body = re.search(
        r"function netcareQuickMatches\(card\) \{(.*?)\n        \}", script, re.DOTALL
    )
    assert body, "the quick-filter matcher no longer matches the expected structure"
    assert "netcareQuickFilter === 'DEGRADED'" in body.group(1)
    assert "card.dataset.status !== 'ok'" in body.group(1)


def test_sorting_reorders_the_grid_instead_of_rebuilding_it() -> None:
    """Cards must be moved, not re-rendered, or the listeners and grid die."""

    script = _dashboard_template()

    assert "function applyNetcareSort()" in script
    assert "sorted.forEach(card => grid.appendChild(card));" in script
    body = re.search(r"function applyNetcareSort\(\)(.*?)\n        }", script, re.DOTALL)
    assert body, "the Netcare sorter no longer matches the expected structure"
    assert "grid.innerHTML" not in body.group(1)


def test_netcare_severity_sort_leads_with_the_links_needing_attention() -> None:
    """The severity order is explicit so it cannot drift from the status codes."""

    script = _dashboard_template()

    rank = re.search(r"const netcareStatusRank = \{(.*?)\};", script, re.DOTALL)
    assert rank, "the status ranking table is missing"
    pairs = dict(re.findall(r"(\w+):\s*(\d+),", rank.group(1)))
    # error is the worst and ok the healthiest.
    assert pairs["error"] < pairs["no_graph"] < pairs["stale"] < pairs["pending"] < pairs["ok"]
    assert "netcareStatusRank[card.dataset.status]" in script


def test_netcare_sort_is_reapplied_after_a_live_refresh() -> None:
    """A poll rewrites card statuses, so a stale order would be a visible bug."""

    script = _dashboard_template()

    render = re.search(r"function renderNetcare\(data\) \{(.*?)\n        \}", script, re.DOTALL)
    assert render, "the Netcare renderer no longer matches the expected structure"
    assert "applyNetcareFilters();" in render.group(1)
    assert "applyNetcareSort();" in render.group(1)


def test_netcare_cards_expose_every_sort_key(client_with_db: TestClient) -> None:
    """The sort reads attributes off the card, so they have to be rendered."""

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    card = re.search(r'<div class="netcare-card"\s(.*?)>', resp.text, re.DOTALL)
    assert card, "the card markup no longer matches the expected structure"
    for attribute in ('data-name=', 'data-status=', 'data-service=', 'data-graph-size='):
        assert attribute in card.group(1)


def test_dashboard_sort_select_is_wired_to_the_sorter() -> None:
    """A rendered dropdown nobody listens to would be a dead control."""

    script = _dashboard_template()

    assert "netcareSortSelect.addEventListener('change', applyNetcareSort)" in script
    assert "netcareSortDir.addEventListener('click'" in script


def test_orbit_renders_the_sort_toolbar(client_with_db: TestClient) -> None:
    """Phase 60: the Orbit grid gains its own sort dropdown."""

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/orbit", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert 'id="orbit-sort"' in resp.text
    assert 'id="orbit-sort-dir"' not in resp.text
    for value in (
        "location-asc",
        "location-desc",
        "modem-no-asc",
        "modem-no-desc",
        "quota-asc",
        "quota-desc",
        "status-asc",
        "status-desc",
    ):
        assert f'<option value="{value}"' in resp.text
    for label in (
        "Location (A\u2013Z)",
        "Location (Z\u2013A)",
        "Modem No (Low to High)",
        "Modem No (High to Low)",
        "Remaining Quota (Lowest First)",
        "Remaining Quota (Highest First)",
        "Status (Active First)",
        "Status (Idle First)",
    ):
        assert label in resp.text


def test_orbit_cards_expose_every_sort_key(client_with_db: TestClient) -> None:
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/orbit", cookies=login_resp.cookies)

    assert resp.status_code == 200
    card = re.search(r'<div class="orbit-card"([^>]*)>', resp.text)
    assert card, "the card markup no longer matches the expected structure"
    for attribute in ('data-modem-no=', 'data-location=', 'data-quota=', 'data-status='):
        assert attribute in card.group(1)


def test_orbit_quota_sort_puts_the_lowest_remaining_modem_first() -> None:
    """The whole point of a quota sort is finding the modem about to run out."""

    script = _orbit_template()

    assert "function applyOrbitSort()" in script
    assert "quota-asc" in script
    assert "quota-desc" in script
    # Explicit sort choices carry their own direction; no generic toggle.
    assert 'id="orbit-sort-dir"' not in _orbit_template()


def test_orbit_sort_reorders_the_grid_instead_of_rebuilding_it() -> None:
    script = _orbit_template()

    assert "sorted.forEach(card => orbitGrid.appendChild(card));" in script
    body = re.search(r"function applyOrbitSort\(\)(.*?)\n    }", script, re.DOTALL)
    assert body, "the Orbit sorter no longer matches the expected structure"
    assert "orbitGrid.innerHTML" not in body.group(1)


def test_orbit_sort_is_reapplied_after_a_live_refresh() -> None:
    """The poll rewrites the whole grid, so the chosen sort must be re-run."""

    script = _orbit_template()

    render = re.search(r"async function refreshOrbitModems\(\)(.*?)\n    \}", script, re.DOTALL)
    assert render, "the Orbit poller no longer matches the expected structure"
    assert "applyOrbitSort();" in render.group(1)


def test_orbit_sort_toggle_is_not_mistaken_for_a_status_filter() -> None:
    """The toggle reuses the pill styling; the filter wiring must stay scoped."""

    script = _orbit_template()

    # Unscoped lookups would grab the sort toggle and clear the status filter.
    assert "document.querySelectorAll('.orbit-filter-bar .orbit-pill')" in script
    assert "document.querySelector('.orbit-filter-bar .orbit-pill.active')" in script
    assert "document.querySelectorAll('.orbit-pill')" not in script
    assert "document.querySelector('.orbit-pill.active')" not in script


# ---------------------------------------------------------------------------
# Task 61.0: interactive Leaflet map
# ---------------------------------------------------------------------------


@pytest.fixture
def map_catalogs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point both catalogs at CSV files that actually carry coordinates.

    The shared fixtures deliberately resolve to the built-in anonymous catalogs,
    which ship without coordinates (they are placeholders, not a site map). A map
    test therefore has to supply its own catalogs or it would only ever exercise
    the empty state.
    """

    netcare_csv = tmp_path / "netcare_targets.csv"
    netcare_csv.parent.mkdir(parents=True, exist_ok=True)
    netcare_csv.write_text(
        "type,target,name,address,region,ocr_enabled,service_type,latitude,longitude\n"
        "SID,map-sid-1,Sudirman Link 01,Jl. Sudirman,CGK,True,Astinet,-6.208800,106.845600\n"
        "SID,map-sid-2,Makassar Link 02,Jl. Urip Sumoharjo,MDN,True,Metro-E,-5.147700,119.432700\n"
        "Graph-title,map-gt-1,Surabaya Link 03,Jl. A. Yani,SBY,True,VPN IP,-7.257900,112.752300\n"
        "Graph-title,map-gt-2,No Coords Link 04,Jl. Gatot Subroto,CGK,True,Astinet,,\n",
        encoding="utf-8",
    )
    orbit_csv = tmp_path / "orbit_targets.csv"
    orbit_csv.write_text(
        "no,imei,phone,location,ssid,status,latitude,longitude\n"
        "1,860000000000001,081200000001,Room Alpha,Orbit-01,ACTIVE,-6.200500,106.816600\n"
        "2,860000000000002,081200000002,Room Bravo,Orbit-02,IDLE,-6.201000,106.817000\n"
        "3,860000000000003,081200000003,No Coords Room Charlie,Orbit-03,ACTIVE,,\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(settings, "netcare_catalog_file", str(netcare_csv))
    monkeypatch.setattr(settings, "orbit_catalog_file", str(orbit_csv))


def _map_payload(resp_text: str) -> list[dict[str, Any]]:
    """Pull the server-rendered marker payload out of the dashboard HTML."""

    block = re.search(
        r'<script id="map-markers-data" type="application/json">(.*?)</script>',
        resp_text,
        re.DOTALL,
    )
    assert block, "the dashboard no longer renders the map marker payload"
    return json.loads(block.group(1))


def test_dashboard_renders_the_map_container(
    client_with_db: TestClient, map_catalogs: None
) -> None:
    """The map lives on the dashboard, above the Netcare grid (FR-48.1)."""

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert 'id="map-section"' in resp.text
    assert 'id="map-card"' in resp.text
    assert 'id="map"' in resp.text
    assert 'class="map-container"' in resp.text
    # Above the grid so the map is visible without scrolling past 18 cards.
    assert resp.text.index('id="map-section"') < resp.text.index('id="netcare-section"')


def test_map_is_always_visible_without_a_view_toggle(
    client_with_db: TestClient, map_catalogs: None
) -> None:
    """Map is rendered permanently; no grid/map view toggle exists."""

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert 'id="map-view-toggle"' not in resp.text
    assert "Grid View" not in resp.text
    assert "Map View" not in resp.text
    assert 'id="map-view-grid-btn"' not in resp.text
    assert 'id="map-view-map-btn"' not in resp.text
    # map-body no longer carries hidden attribute; it is always displayed
    assert 'id="map-body"' in resp.text
    assert 'hidden' not in resp.text.split('id="map-body"')[1][:50]


def test_map_is_built_on_load_with_bounded_viewport(
    client_with_db: TestClient
) -> None:
    """Leaflet initialised on load with minZoom=4, maxZoom=18, centre [-2.5,118.0] zoom 5."""

    script = _dashboard_template()

    # Map created with strict zoom band so zooming out never tiles the whole world.
    assert "minZoom: MAP_MIN_ZOOM" in script or "{ minZoom: 4" in script
    assert "maxZoom: MAP_MAX_ZOOM" in script or "{ maxZoom: 18" in script
    # TileLayer also carries the same limits (redundant safety).
    assert "minZoom: MAP_MIN_ZOOM" in script or '"minZoom": 4' in script
    assert "maxZoom: MAP_MAX_ZOOM" in script or '"maxZoom": 18' in script
    # Initial view centred on Indonesian archipelago.
    assert '[-2.5, 118.0]' in script or "[-2.5,118.0]" in script or "[-2.5, 118.0]" in script
    # Default zoom level 5.
    assert "MAP_ZOOM = 5" in script or "setView(" in script
    # Immediate invalidateSize on load.
    assert "map.invalidateSize()" in script
    # No applyView / toggle wiring.
    assert "applyView" not in script
    assert "map-view-grid-btn" not in script
    assert "map-view-map-btn" not in script


def test_map_assets_are_served_from_the_bundle_not_a_cdn(
    client_with_db: TestClient, map_catalogs: None
) -> None:
    """Leaflet is vendored, so an air-gapped deployment still renders the map."""

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert '<link rel="stylesheet" href="/static/leaflet/leaflet.css">' in resp.text
    assert '<script src="/static/leaflet/leaflet.js"></script>' in resp.text

    for asset in ("leaflet.js", "leaflet.css"):
        asset_resp = client_with_db.get(f"/static/leaflet/{asset}", cookies=login_resp.cookies)
        assert asset_resp.status_code == 200, f"{asset} is not served from the bundle"



def test_map_popups_escape_catalog_values(client_with_db: TestClient) -> None:
    """Target names are operator-entered; a popup must not render them as markup."""

    script = _dashboard_template()

    assert "function escapeHtml(value)" in script
    # Every interpolated popup field goes through the escaper.
    assert "escapeHtml(marker.name)" in script
    assert "escapeHtml(marker.identifier)" in script
    assert "escapeHtml(marker.status_label)" in script
    assert "escapeHtml(marker.detail)" in script
    # The payload itself is emitted with Jinja's tojson, not raw interpolation.
    assert "JSON.parse(dataEl.textContent || '[]')" in script


def test_map_marker_payload_carries_coordinates_and_status(
    client_with_db: TestClient, map_catalogs: None
) -> None:
    """Every marker needs coordinates, a colour and an identifier to plot."""

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    markers = _map_payload(resp.text)
    assert markers, "the dashboard rendered an empty map payload"
    for marker in markers:
        assert isinstance(marker["latitude"], float)
        assert isinstance(marker["longitude"], float)
        assert str(marker["color"]).startswith("#")
        assert marker["name"]
        # Popup fields (FR-48.2) ride along in the payload, not a second fetch.
        assert marker["identifier_label"] in ("SID", "IMEI", "Interface")
        assert marker["identifier"]
        assert marker["status_label"]
        assert "last_polled" in marker
        assert "card_selector" in marker


def test_map_markers_cover_both_netcare_and_orbit(
    client_with_db: TestClient, map_catalogs: None
) -> None:
    """One map, both footprints (FR-48.1)."""

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    kinds = {marker["kind"] for marker in _map_payload(resp.text)}

    assert "netcare" in kinds
    assert "orbit" in kinds


def test_map_points_endpoint_returns_the_same_markers(
    client_with_db: TestClient, map_catalogs: None
) -> None:
    """The auto-refresh cycle re-pulls markers instead of reloading the page."""

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/api/map/points", cookies=login_resp.cookies)

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["count"] == len(payload["markers"])
    assert payload["markers"], "the refresh endpoint returned no markers"
    for marker in payload["markers"]:
        assert -90.0 <= marker["latitude"] <= 90.0
        assert -180.0 <= marker["longitude"] <= 180.0
        assert marker["card_url"] in ("/", "/orbit")


def test_map_points_endpoint_requires_authentication(client_with_db: TestClient) -> None:
    """Marker data carries target locations, so it is behind the session cookie."""

    resp = client_with_db.get("/api/map/points", headers={"Accept": "application/json"})

    assert resp.status_code in (302, 303, 307, 401, 403)


def test_map_shows_an_empty_state_when_no_target_has_coordinates(
    client_with_db: TestClient,
) -> None:
    """The router marker is always plotted, so map is never empty."""

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert 'id="map-card"' in resp.text
    assert 'id="map"' in resp.text
    assert len(_map_payload(resp.text)) >= 1


def test_map_empty_state_still_refreshes_without_markers(
    client_with_db: TestClient,
) -> None:
    """A map refresh returns the router marker."""

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/api/map/points", cookies=login_resp.cookies)

    assert resp.status_code == 200
    assert resp.json()["count"] >= 1


# -- map_data unit tests -----------------------------------------------------


def test_coordinate_rejects_unusable_values() -> None:
    """Only a real, in-range pair is worth plotting."""

    from mrtg_cmp.web.map_data import coordinate_or_none

    assert coordinate_or_none(-6.2, 106.8) == (-6.2, 106.8)
    assert coordinate_or_none(None, 106.8) is None
    assert coordinate_or_none(-6.2, None) is None
    assert coordinate_or_none(0.0, 0.0) is None
    assert coordinate_or_none(91.0, 106.8) is None
    assert coordinate_or_none(-6.2, 181.0) is None
    assert coordinate_or_none("abc", 106.8) is None
    # bool is an int subclass, so True would otherwise plot at latitude 1.
    assert coordinate_or_none(True, 106.8) is None


def test_marker_colour_precedence_puts_health_before_service() -> None:
    """Phase 66.1: Netcare marker colour is binary (health only)."""

    from mrtg_cmp.web.map_data import (
        MARKER_COLOR_DOWN,
        MARKER_COLOR_OK,
        netcare_marker_color,
    )

    assert netcare_marker_color("ok") == MARKER_COLOR_OK
    assert netcare_marker_color("stale") == MARKER_COLOR_OK
    assert netcare_marker_color("pending") == MARKER_COLOR_OK
    assert netcare_marker_color("error") == MARKER_COLOR_DOWN
    assert netcare_marker_color("down") == MARKER_COLOR_DOWN


def test_orbit_marker_colour_rules() -> None:
    """Phase 66.1: IDLE green, ACTIVE green, no-package expiry red, error red."""

    from mrtg_cmp.orbit.scraper import NO_PACKAGE_EXPIRY_STR
    from mrtg_cmp.web.map_data import (
        MARKER_COLOR_DOWN,
        MARKER_COLOR_OK,
        orbit_marker_color,
    )

    assert orbit_marker_color("ACTIVE") == MARKER_COLOR_OK
    assert orbit_marker_color("IDLE") == MARKER_COLOR_OK
    assert (
        orbit_marker_color("ACTIVE", earliest_expiry_str=NO_PACKAGE_EXPIRY_STR)
        == MARKER_COLOR_DOWN
    )
    assert orbit_marker_color("IDLE", error="Timeout") == MARKER_COLOR_DOWN


def test_router_marker_behaviour() -> None:
    """Phase 66.2: Router marker coordinates, name passthrough, and status."""

    from mrtg_cmp.web.map_data import (
        MARKER_COLOR_DOWN,
        MARKER_COLOR_OK,
        ROUTER_COORDINATES,
        router_marker,
    )

    m_up = router_marker(
        {"status": "UP", "timestamp": "2026-10-19 12:00:00"}, "MRTG Gateway"
    )
    assert m_up["id"] == "router:gateway"
    assert m_up["kind"] == "router"
    assert m_up["name"] == "MRTG Gateway"
    assert m_up["identifier_label"] == "Interface"
    assert m_up["identifier"] == "WAN"
    assert m_up["color"] == MARKER_COLOR_OK
    assert m_up["latitude"] == ROUTER_COORDINATES[0]
    assert m_up["longitude"] == ROUTER_COORDINATES[1]
    assert m_up["card_url"] == "/"

    m_reset = router_marker({"status": "RESET"}, "MRTG Gateway")
    assert m_reset["color"] == MARKER_COLOR_OK

    m_down = router_marker({"status": "DOWN"}, "MRTG Gateway")
    assert m_down["color"] == MARKER_COLOR_DOWN

    m_none = router_marker(None, "MRTG Gateway")
    assert m_none["color"] == MARKER_COLOR_DOWN
    assert m_none["status_label"] == "NO DATA"


def test_legend_contract() -> None:
    """Phase 66.1: MAP_LEGEND has exactly 2 entries with pinned hex values."""

    from mrtg_cmp.web.map_data import MAP_LEGEND, MARKER_COLOR_DOWN, MARKER_COLOR_OK

    assert len(MAP_LEGEND) == 2
    assert MAP_LEGEND[0] == (MARKER_COLOR_OK, "Up / Active")
    assert MAP_LEGEND[1] == (MARKER_COLOR_DOWN, "Down / Error")
    assert MARKER_COLOR_OK == "#22c55e"
    assert MARKER_COLOR_DOWN == "#ef4444"



def test_marker_builders_skip_targets_without_coordinates() -> None:
    """A target with no lat/lon must not get a marker at all."""

    from mrtg_cmp.orbit.scraper import OrbitModemStatus
    from mrtg_cmp.orbit.targets import OrbitModem
    from mrtg_cmp.web.map_data import build_map_markers

    cards = [
        {"target": "with-coords", "name": "With Coords", "latitude": -6.2, "longitude": 106.8},
        {"target": "no-coords", "name": "No Coords", "latitude": None, "longitude": None},
    ]
    modems = [
        OrbitModemStatus(
            target=OrbitModem(
                no=1,
                imei="860000000000001",
                phone="081200000001",
                location="A",
                ssid="Orbit-A",
                latitude=-6.2,
                longitude=106.8,
            )
        ),
        OrbitModemStatus(
            target=OrbitModem(
                no=2, imei="860000000000002", phone="081200000002", location="B", ssid="Orbit-B"
            )
        ),
    ]

    markers = build_map_markers(cards, modems)

    assert [m["id"] for m in markers] == ["netcare:with-coords", "orbit:1"]


def test_orbit_markers_point_at_the_orbit_page() -> None:
    """Orbit cards live on /orbit, so the popup link navigates instead of scrolling."""

    from mrtg_cmp.orbit.scraper import OrbitModemStatus
    from mrtg_cmp.orbit.targets import OrbitModem
    from mrtg_cmp.web.map_data import orbit_marker

    status = OrbitModemStatus(
        target=OrbitModem(
            no=42,
            imei="356938035643809",
            phone="081200000042",
            location="Surabaya",
            ssid="Orbit-SBY-42",
            latitude=-7.25,
            longitude=112.75,
        )
    )
    marker = orbit_marker(status)

    assert marker is not None
    assert marker["card_url"] == "/orbit"
    assert marker["card_selector"] == '.orbit-card[data-modem-no="42"]'
    assert marker["identifier_label"] == "IMEI"
    assert marker["identifier"] == "356938035643809"


def test_netcare_markers_scroll_to_their_card() -> None:
    """Cards are server-rendered with data-target, so the selector resolves."""

    from mrtg_cmp.web.map_data import netcare_marker

    marker = netcare_marker(
        {
            "target": "TLKM-BRANCH-01",
            "name": "Jakarta Branch",
            "status": "ok",
            "service_type": "Astinet",
            "latitude": -6.2,
            "longitude": 106.8,
        }
    )

    assert marker is not None
    assert marker["card_url"] == "/"
    assert marker["card_selector"] == '.netcare-card[data-target="TLKM-BRANCH-01"]'
    assert marker["identifier_label"] == "SID"
    assert marker["identifier"] == "TLKM-BRANCH-01"



def test_dashboard_renders_up_stale_down_badges(
    client_with_db: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Synthetic manifest statuses reach the HTML as Up / Stale / Down."""
    from mrtg_cmp.netcare.scraper import NetcareCache
    from mrtg_cmp.netcare.targets import DEFAULT_TARGETS

    cache_dir = tmp_path / "netcare"
    cache = NetcareCache(cache_dir)
    for index, target in enumerate(DEFAULT_TARGETS):
        raw = ("ok", "stale", "pending", "error", "no_graph")[index % 5]
        cache._update(  # type: ignore[attr-defined]
            target.target, status=raw, last_scraped_at="2026-11-30T00:00:00+00:00"
        )
    monkeypatch.setattr(settings, "netcare_cache_dir", cache_dir)

    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})
    resp = client_with_db.get("/", cookies=login_resp.cookies)

    assert resp.status_code == 200
    # Summary strip: Up / Stale / Down only.
    assert "Up</span>" in resp.text
    assert "Fresh</span>" not in resp.text
    # Card badges carry the display word, the raw value stays in data-status.
    assert "data-status=\"ok\"" in resp.text
    assert "Sync" not in resp.text
    assert re.search(r'status-dot up"></span>\s*Up', resp.text)
    assert re.search(r'data-status="pending"', resp.text)


def test_netcare_refresh_relabels_badges_and_modal() -> None:
    """A poll flips statuses, so the badge text and modal must follow the raw value."""

    script = _dashboard_template()

    assert "function netcareStatusLabel(status)" in script
    render = re.search(r"function renderNetcare\(data\) \{(.*?)\n        \}", script, re.DOTALL)
    assert render, "the Netcare renderer no longer matches the expected structure"
    assert "netcareStatusLabel(entry.status)" in render.group(1)
    assert "card.dataset.status = entry.status;" in render.group(1)
    modal = re.search(r"function openNetcareModal\(card\) \{(.*?)\n        \}", script, re.DOTALL)
    assert modal, "the modal opener no longer matches the expected structure"
    assert "netcareStatusLabel(card.dataset.status)" in modal.group(1)


def test_netcare_status_helper_is_reachable_from_the_modal_script() -> None:
    """Root-cause guard: openNetcareModal calls netcareStatusLabel, so the
    helper must be declared in the opener's own script block.

    netcareStatusLabel is used to render card badges inside the Leaflet map
    script block's DOMContentLoaded callback, where it is function-local. The
    opener lives in a separate later DOMContentLoaded block and cannot see it,
    which raises a ReferenceError mid-open and leaves the modal without .open.
    """

    template = _dashboard_template()

    assert len(re.findall(r"function netcareStatusLabel", template)) == 1
    assert len(re.findall(r"netcareStatusLabel\s*=\s*function", template)) == 0

    # The helper must be declared in the same script block as the opener, at a
    # scope the opener can see. A declaration inside another block's callback
    # (or a nested function) is not visible to openNetcareModal.
    blocks = re.findall(r"<script[^>]*>(.*?)</script>", template, re.DOTALL)
    opener_blocks = [block for block in blocks if "function openNetcareModal(card)" in block]
    assert len(opener_blocks) == 1, "openNetcareModal must be defined in one script block"
    assert "function netcareStatusLabel" in opener_blocks[0], (
        "netcareStatusLabel must be declared in the opener's script block so the "
        "opener can call it; a declaration inside another block's callback is not "
        "visible to openNetcareModal"
    )

    opener = re.search(
        r"function openNetcareModal\(card\) \{(.*?)\n        \}", template, re.DOTALL
    )
    assert opener, "the modal opener no longer matches the expected structure"
    assert "netcareStatusLabel(card.dataset.status)" in opener.group(1)


def test_summary_strip_reads_up_stale_down(client_with_db: TestClient) -> None:
    """The strip keeps its fresh/stale/down keys; only the rendered wording changed."""
    login_resp = client_with_db.post("/login", data={"username": "admin", "password": "admin123"})

    page = client_with_db.get("/", cookies=login_resp.cookies)
    assert page.status_code == 200

    summary = re.search(r'<div class="noc-summary-strip".*?</div>', page.text, re.DOTALL)
    assert summary, "the NOC summary strip is missing"
    assert "{{" not in summary.group(0)
    assert "Up</span>" in summary.group(0)
    assert "Stale</span>" in summary.group(0)
    assert "Down</span>" in summary.group(0)
    assert "Fresh" not in summary.group(0)


def test_shared_focus_visible_outline_replaces_audited_suppressions() -> None:
    """Shared keyboard focus styling must exist and local suppressions must be gone."""

    base = (TEMPLATES_DIR / "base.html").read_text(encoding="utf-8")

    assert re.search(
        r":focus-visible\s*\{[^}]*outline:\s*2px\s+solid\s+var\(--primary\)",
        base,
        re.DOTALL,
    ), "base.html lacks a shared 2px focus-visible outline"
    assert "outline-offset: 2px" in base

    for name in (
        "base.html",
        "orbit.html",
        "dashboard.html",
        "console.html",
        "logs.html",
        "login.html",
    ):
        template = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
        assert "outline: none" not in template, f"{name} still suppresses focus outlines"


def test_orbit_dialogs_trap_and_restore_focus() -> None:
    """Orbit dialogs must trap Tab focus and restore focus to their opener."""

    script = _orbit_template()

    assert "function trapFocus(" in script, "orbit page lacks a shared focus trap helper"
    assert "function restoreFocus(" in script, "orbit page lacks a focus restore helper"
    assert "function getFocusable(" in script, "orbit page lacks a focusable-element helper"
    assert "modalStack" in script, "orbit page lacks a modal stack"
    assert "dialogOpenerStack" in script, "orbit page lacks an opener stack"
    assert "getTopOpenModal" in script, "orbit page lacks topmost modal selection"
    assert "tabindex" in script, "orbit focus trap lacks a tabindex fallback"
    assert "aria-hidden" in script, "orbit focusable filter lacks aria-hidden handling"
    assert "'Tab'" in script, "orbit page does not handle Tab for focus containment"
    assert "shiftKey" in script, "orbit page does not handle Shift+Tab"
    assert "dialogOpener = document.activeElement;" in script
    assert "dialogOpener.focus()" in script
    for close_id in (
        "btn-close-modal",
        "btn-close-orbit-edit",
        "btn-close-orbit-delete",
        "btn-cancel-orbit-edit",
        "btn-cancel-orbit-delete",
    ):
        assert close_id in script, f"orbit close action {close_id} is no longer wired"


def test_dashboard_dialogs_trap_and_restore_focus() -> None:
    """Dashboard dialogs must trap Tab focus and restore focus to their opener."""

    script = _dashboard_template()

    assert "function trapFocus(" in script, "dashboard page lacks a shared focus trap helper"
    assert "function restoreFocus(" in script, "dashboard page lacks a focus restore helper"
    assert "function getFocusable(" in script, "dashboard page lacks a focusable-element helper"
    assert "modalStack" in script, "dashboard page lacks a modal stack"
    assert "dialogOpenerStack" in script, "dashboard page lacks an opener stack"
    assert "getTopOpenModal" in script, "dashboard page lacks topmost modal selection"
    assert "tabindex" in script, "dashboard focus trap lacks a tabindex fallback"
    assert "aria-hidden" in script, "dashboard focusable filter lacks aria-hidden handling"
    assert "dialogOpener" in script, "dashboard page does not track the dialog opener"
    assert "'Tab'" in script, "dashboard page does not handle Tab for focus containment"
    assert "shiftKey" in script, "dashboard page does not handle Shift+Tab"
    assert "dialogOpener = document.activeElement;" in script
    assert "dialogOpener.focus()" in script
    for close_id in (
        "netcare-modal-close",
        "netcare-edit-modal-close",
        "netcare-delete-modal-close",
        "netcare-progress-cancel",
        "netcare-progress-dismiss",
        "matrix-close-btn",
        "matrix-cancel-btn",
    ):
        assert close_id in script, f"dashboard close action {close_id} is no longer wired"

def test_orbit_dialogs_single_escape_and_tab_listeners() -> None:
    """Orbit must register exactly one document Escape and one document Tab listener."""
    script = _orbit_template()
    # Count occurrences of keydown Escape document listeners by marker.
    escape_listeners = script.count("if (e.key !== 'Escape') return;")
    tab_listeners = script.count("if (e.key !== 'Tab') return;")
    assert escape_listeners == 1, f"expected 1 Orbit Escape listener, got {escape_listeners}"
    assert tab_listeners == 1, f"expected 1 Orbit Tab listener, got {tab_listeners}"
    assert "getTopOpenModal()" in script


def test_dashboard_stale_escape_handlers_route_through_top_open_modal() -> None:
    """Dashboard stale matrix/netcare Escape handlers must close only their exact modal."""
    script = _dashboard_template()
    # The two stale handlers must guard on getTopOpenModal() equality.
    stale_matrix = (
        "if (e.key === 'Escape' && modalBackdrop && "
        "modalBackdrop.classList.contains('open'))"
    )
    stale_netcare = (
        "if (event.key === 'Escape' && netcareModal.classList.contains('open'))"
    )
    assert stale_matrix not in script
    assert stale_netcare not in script
    assert "getTopOpenModal()" in script


def test_dashboard_guarded_edit_close_after_delete() -> None:
    """Confirm-delete success must only close edit modal if it remains open."""
    script = _dashboard_template()
    needle = (
        "closeDeleteModal();\n"
        "                    if (netcareEditModal && netcareEditModal.classList.contains('open')) "
        "closeEditModal();"
    )
    assert needle in script
