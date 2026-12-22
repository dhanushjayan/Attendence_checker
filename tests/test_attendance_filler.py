"""Unit, API, and Playwright end-to-end tests for the attendance filling system."""

from __future__ import annotations

import asyncio
import http.server
import socket
import socketserver
import threading
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright

from app.chrome_manager import (
    DEDICATED_PROFILE_DIR,
    EXTRA_PROFILES_DIR,
    get_profile_chrome_dir,
    read_devtools_active_port,
)
from app.config_store import ConfigStore, build_default_config
from app.form_filler import (
    AttendanceRunManager,
    cleanup_stale_form_tabs,
    extract_form_key,
    fill_single_form_page,
    resolve_latest_photo,
    run_sequential_in_context,
)
from app.main import create_app
from app.models import (
    AppConfig,
    FormFillResult,
    PersonProfile,
    RunResponse,
    RunStateSnapshot,
    build_prefilled_form_url,
    format_schedule_time_12h,
    normalize_schedule_time,
    parse_reporting_time,
    resolve_date_value,
    to_24h_time,
)
from app.notifier import (
    build_notification_email,
    load_smtp_credentials,
    poll_imap_for_approval,
    save_smtp_credentials,
    send_gmail_notification,
)
from app.scheduler import _parse_schtasks_list, write_scheduled_launcher_script


MOCK_FORM_PATH = "/forms/d/e/1FAIpQLSf-P8TxRmDkBCU9Vh7kT5Lel5vyQYOmPayra9huiLhHZXQu1g/viewform"

MOCK_GOOGLE_FORM_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Internship Attendance Mock</title></head>
<body>
  <form id="mock-form" action="#submitted">
    <input type="hidden" name="entry.1229001317" value="STALE_DRAFT_SHOULD_BE_REPLACED" />
    <input type="hidden" name="entry.1750006130" value="" />
    <input type="hidden" name="entry.1658021481" value="" />
    <input type="hidden" name="entry.906814969" value="" />
    <input type="hidden" name="entry.1218878544" value="" />
    <input type="hidden" name="entry.528179338" value="" />
    <input type="hidden" name="entry.1388574936" value="" />
    <input type="hidden" name="entry.453167029_hour" value="" />
    <input type="hidden" name="entry.453167029_minute" value="" />

    <div role="listitem">
      <div data-params="%.@.[458806497,&quot;Register Number&quot;,null,0,[[1229001317,null,true]]]">
        <div role="heading">Register Number *</div>
        <input type="text" jsname="YPqjbf" data-entry="entry.1229001317" value="STALE_DRAFT_SHOULD_BE_REPLACED" required />
      </div>
    </div>
    <div role="listitem">
      <div data-params="%.@.[105588894,&quot;Name&quot;,null,0,[[1750006130,null,true]]]">
        <div role="heading">Name *</div>
        <input type="text" jsname="YPqjbf" data-entry="entry.1750006130" required />
      </div>
    </div>
    <div role="listitem">
      <div data-params="%.@.[1559923592,&quot;Date&quot;,null,0,[[1658021481,null,true]]]">
        <div role="heading">Date *</div>
        <input type="text" jsname="YPqjbf" data-entry="entry.1658021481" required />
      </div>
    </div>
    <div role="listitem">
      <div data-params="%.@.[421639778,&quot;Company Name&quot;,null,0,[[906814969,null,true]]]">
        <div role="heading">Company Name *</div>
        <input type="text" jsname="YPqjbf" data-entry="entry.906814969" required />
      </div>
    </div>
    <div role="listitem">
      <div data-params="%.@.[1638315301,&quot;Reporting Time&quot;,null,10,[[453167029,null,true]]]">
        <div role="heading">Reporting Time *</div>
        <input type="text" role="combobox" aria-label="Hour" data-entry="entry.453167029_hour" min="1" max="12" maxlength="2" />
        <input type="text" role="combobox" aria-label="Minute" data-entry="entry.453167029_minute" min="0" max="59" maxlength="2" />
        <div role="listbox" aria-label="AM or PM">
          <div role="option" data-value="AM" aria-selected="true">AM</div>
          <div role="option" data-value="PM" aria-selected="false">PM</div>
        </div>
      </div>
    </div>
    <div role="listitem">
      <div data-params="%.@.[1976674689,&quot;Designation&quot;,null,0,[[1218878544,null,true]]]">
        <div role="heading">Designation *</div>
        <input type="text" jsname="YPqjbf" data-entry="entry.1218878544" required />
      </div>
    </div>
    <div role="listitem">
      <div data-params="%.@.[94595191,&quot;Internship Supervisor Name&quot;,null,0,[[528179338,null,true]]]">
        <div role="heading">Internship Supervisor Name *</div>
        <input type="text" jsname="YPqjbf" data-entry="entry.528179338" required />
      </div>
    </div>
    <div role="listitem">
      <div data-params="%.@.[711442752,&quot;Supervisor Contact No&quot;,null,0,[[1388574936,null,true]]]">
        <div role="heading">Supervisor Contact No *</div>
        <input type="text" jsname="YPqjbf" data-entry="entry.1388574936" required />
      </div>
    </div>
    <div role="listitem">
      <div data-params="%.@.[1355464336,&quot;Upload Geo Tag Photo&quot;,null,13,[[358397092,null,true]]]">
        <div role="heading">Upload Geo Tag Photo *</div>
        <div role="list" aria-label="Selected files"></div>
        <div role="button" aria-label="Add file">Add file</div>
      </div>
    </div>
    <button type="submit" id="submit-btn">Submit</button>
  </form>
  <script>
    window.__submitted = false;
    document.querySelectorAll('input[data-entry]').forEach(function (vis) {
      function sync() {
        var h = document.querySelector('input[type="hidden"][name="' + vis.dataset.entry + '"]');
        if (h) h.value = vis.value;
      }
      vis.addEventListener('input', sync);
      vis.addEventListener('change', sync);
      vis.addEventListener('blur', sync);
    });
    document.getElementById('mock-form').addEventListener('submit', function (e) {
      e.preventDefault();
      window.__submitted = true;
      document.body.innerHTML = '<div class="freebirdFormviewerViewResponseConfirmationMessage">Your response has been recorded.</div><a href="#">Submit another response</a>';
    });
    document.querySelectorAll('[role="listbox"] [role="option"]').forEach(function (opt) {
      opt.addEventListener('click', function () {
        var box = opt.closest('[role="listbox"]');
        box.querySelectorAll('[role="option"]').forEach(function (o) {
          o.setAttribute('aria-selected', o === opt ? 'true' : 'false');
        });
      });
    });
  </script>
</body>
</html>
"""


def test_parse_reporting_time_variants() -> None:
    assert parse_reporting_time("8:00 am") == ("08", "00", "AM")
    assert parse_reporting_time("08:00 AM") == ("08", "00", "AM")
    assert parse_reporting_time("12:05 pm") == ("12", "05", "PM")
    assert parse_reporting_time("14:30") == ("02", "30", "PM")
    assert parse_reporting_time("0:15") == ("12", "15", "AM")

    with pytest.raises(ValueError):
        parse_reporting_time("13:00 PM")
    with pytest.raises(ValueError):
        parse_reporting_time("8:75 AM")
    with pytest.raises(ValueError):
        parse_reporting_time("not-a-time")


def test_resolve_date_value_modes() -> None:
    sample = date(2026, 12, 4)
    assert resolve_date_value("DD/MM/YYYY", today=sample) == "04/12/2026"
    assert resolve_date_value("YYYY-MM-DD", today=sample) == "2026-12-04"
    assert resolve_date_value("DD-MM-YYYY", today=sample) == "04-12-2026"
    assert resolve_date_value("custom", " 04 Dec 2026 ", today=sample) == "04 Dec 2026"
    assert resolve_date_value("blank", "ignored", today=sample) == ""


def test_config_store_seeds_and_persists(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    store = ConfigStore(cfg_path)

    loaded = store.load()
    assert cfg_path.is_file()
    assert loaded.auto_submit is False
    assert loaded.workflow_mode == "sequential"
    assert [p.name for p in loaded.profiles] == ["Dhanush H", "Vishal R", "Abilash"]
    assert [p.register_number for p in loaded.profiles] == ["252410024", "252410007", "252410002"]
    assert loaded.profiles[0].designation == "AI/ML Intern"
    assert loaded.profiles[1].designation == "UI/UX Design Intern"
    assert loaded.profiles[2].designation == "QA"
    assert loaded.profiles[2].company_name == "Black Straw"

    loaded.profiles[0].reporting_time = "9:15 am"
    store.save(loaded)
    reloaded = store.load()
    assert reloaded.profiles[0].reporting_time == "9:15 am"

    reset_cfg = store.reset()
    assert reset_cfg.profiles[0].reporting_time == "8:00 AM"


def test_chrome_profile_dirs_and_devtools_port(tmp_path: Path) -> None:
    assert read_devtools_active_port(tmp_path) is None
    (tmp_path / "DevToolsActivePort").write_text("9222\n/devtools/browser/abc-123\n", encoding="utf-8")
    assert read_devtools_active_port(tmp_path) == (9222, "/devtools/browser/abc-123")

    assert get_profile_chrome_dir("person-1", 0) == DEDICATED_PROFILE_DIR
    assert get_profile_chrome_dir("person-2", 1) == EXTRA_PROFILES_DIR / "person-2"
    assert extract_form_key(f"https://docs.google.com{MOCK_FORM_PATH}") == "1FAIpQLSf-P8TxRmDkBCU9Vh7kT5Lel5vyQYOmPayra9huiLhHZXQu1g"


def test_find_available_port_skips_busy_port() -> None:
    from cli import find_available_port

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
        occupied.bind(("127.0.0.1", 0))
        busy_port = occupied.getsockname()[1]
        chosen = find_available_port("127.0.0.1", busy_port)
        assert chosen != busy_port
        assert chosen > busy_port


def test_fastapi_endpoints_and_static_assets(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "config.json")
    captured: list[tuple[list[str], str, str, str, str]] = []

    class FakeRunManager(AttendanceRunManager):
        async def start_sequential(
            self,
            config,
            profiles,
            date_value,
            browser_mode,
            layout,
            on_state_change=None,
            require_email_approval=False,
            base_url="",
        ):
            self._snapshot = RunStateSnapshot(
                run_id="test-run",
                state="waiting_for_submit",
                active_index=0,
                total_profiles=len(profiles),
                mode_used="Running Chrome (CDP)",
                layout_used=layout,
                workflow_used="sequential",
                date_used=date_value,
                summary="Form 1/2 filled & verified.",
                results=[
                    FormFillResult(
                        profile_id=profiles[0].id,
                        person_name=profiles[0].name,
                        register_number=profiles[0].register_number,
                        status="filled",
                        message="Ready to submit",
                        submitted=False,
                    ),
                    FormFillResult(
                        profile_id=profiles[1].id,
                        person_name=profiles[1].name,
                        register_number=profiles[1].register_number,
                        status="pending",
                        message="Queued",
                        submitted=False,
                    ),
                ],
            )
            return self.get_snapshot()

    async def fake_runner(
        config: AppConfig,
        profiles: list[PersonProfile],
        date_value: str,
        browser_mode: str,
        layout: str,
        workflow_mode: str,
    ) -> RunResponse:
        captured.append(([p.id for p in profiles], date_value, browser_mode, layout, workflow_mode))
        return RunResponse(
            ok=True,
            mode_used="fake",
            layout_used=layout,  # type: ignore[arg-type]
            workflow_used=workflow_mode,  # type: ignore[arg-type]
            date_used=date_value,
            summary="Fake filled both",
            results=[
                FormFillResult(
                    profile_id=p.id,
                    person_name=p.name,
                    register_number=p.register_number,
                    status="filled",
                    message="OK",
                    submitted=False,
                )
                for p in profiles
            ],
        )

    app = create_app(store=store, fill_runner=fake_runner, run_manager=FakeRunManager())
    client = TestClient(app)

    assert client.get("/api/health").json() == {"status": "ok"}
    assert client.get("/").status_code == 200
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 200

    cfg_resp = client.get("/api/config").json()
    assert len(cfg_resp["config"]["profiles"]) == 3
    assert cfg_resp["config"]["workflow_mode"] == "sequential"

    start_resp = client.post("/api/run/start", json={"date_format": "custom", "custom_date": "17/12/2026"})
    assert start_resp.status_code == 200
    snap = start_resp.json()
    assert snap["state"] == "waiting_for_submit"
    assert snap["results"][0]["status"] == "filled"
    assert snap["results"][1]["status"] == "pending"
    assert client.get("/api/run").json()["run_id"] == "test-run"

    fill_resp = client.post(
        "/api/fill",
        json={
            "date_format": "custom",
            "custom_date": "17/12/2026",
            "layout": "tabs",
            "workflow_mode": "simultaneous_shared",
        },
    )
    assert fill_resp.status_code == 200
    body = fill_resp.json()
    assert body["ok"] is True
    assert all(r["submitted"] is False for r in body["results"])
    assert captured == [(["person-1", "person-2", "person-3"], "17/12/2026", "auto", "tabs", "simultaneous_shared")]


def _start_mock_server(html_body: str = MOCK_GOOGLE_FORM_HTML) -> tuple[socketserver.TCPServer, str]:
    encoded = html_body.encode("utf-8")

    class MockFormHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, format: str, *args) -> None:  # pragma: no cover
            return

    class QuietTCPServer(socketserver.TCPServer):
        allow_reuse_address = True

    httpd = QuietTCPServer(("127.0.0.1", 0), MockFormHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, f"http://127.0.0.1:{port}{MOCK_FORM_PATH}"


def test_playwright_fills_hidden_inputs_and_never_submits() -> None:
    httpd, mock_url = _start_mock_server()

    async def _run() -> None:
        cfg = build_default_config()
        p1 = cfg.profiles[0].model_copy(update={"photo_folder": ""})
        p2 = cfg.profiles[1].model_copy(update={"reporting_time": "2:15 PM", "photo_folder": ""})

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                context = await browser.new_context()
                page1 = await context.new_page()
                page2 = await context.new_page()

                await asyncio.gather(
                    page1.goto(mock_url, wait_until="domcontentloaded"),
                    page2.goto(mock_url, wait_until="domcontentloaded"),
                )

                res1 = await fill_single_form_page(page1, p1, "17/12/2026", mock_url, already_navigated=True)
                res2 = await fill_single_form_page(page2, p2, "17/12/2026", mock_url, already_navigated=True)

                assert res1.status == "filled"
                assert res2.status == "filled"
                assert res1.submitted is False
                assert res2.submitted is False
                assert all(f.ok for f in res1.fields)
                assert all(f.ok for f in res2.fields)

                # Confirm hidden entry.* fields synced properly too.
                assert await page1.locator('input[name="entry.1229001317"]').input_value() == "252410024"
                assert await page1.locator('input[name="entry.1658021481"]').input_value() == "17/12/2026"
                assert await page2.locator('input[name="entry.1229001317"]').input_value() == "252410007"
                assert await page2.locator('input[name="entry.453167029_hour"]').input_value() == "02"
                assert await page2.locator('input[name="entry.453167029_minute"]').input_value() == "15"

                assert await page1.evaluate("() => window.__submitted") is False
                assert await page2.evaluate("() => window.__submitted") is False
            finally:
                await browser.close()

    try:
        asyncio.run(_run())
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_sequential_flow_cleans_stale_tabs_and_auto_advances_on_submit() -> None:
    httpd, mock_url = _start_mock_server()

    async def _run() -> None:
        cfg = build_default_config()
        p1 = cfg.profiles[0].model_copy(update={"photo_folder": ""})
        p2 = cfg.profiles[1].model_copy(update={"photo_folder": ""})

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                context = await browser.new_context()

                # Create duplicate tabs: stale duplicates should be cleaned up while photo_tab is preserved.
                stale_empty = await context.new_page()
                await stale_empty.goto(mock_url, wait_until="domcontentloaded")
                stale_duplicate = await context.new_page()
                await stale_duplicate.goto(mock_url, wait_until="domcontentloaded")

                photo_tab = await context.new_page()
                await photo_tab.goto(mock_url, wait_until="domcontentloaded")
                await photo_tab.evaluate(
                    """() => {
                        const list = document.querySelector('[role="list"][aria-label="Selected files"]');
                        const item = document.createElement('div');
                        item.textContent = 'photo.jpg';
                        list.appendChild(item);
                    }"""
                )

                snapshots: list[RunStateSnapshot] = []
                person1_ready = asyncio.Event()
                person2_ready = asyncio.Event()

                def _on_update(snap: RunStateSnapshot) -> None:
                    snapshots.append(snap)
                    if snap.state == "waiting_for_submit" and snap.active_index == 0:
                        person1_ready.set()
                    elif snap.state == "waiting_for_submit" and snap.active_index == 1:
                        person2_ready.set()

                seq_task = asyncio.create_task(
                    run_sequential_in_context(
                        context=context,
                        profiles=[p1, p2],
                        form_url=mock_url,
                        date_value="17/12/2026",
                        on_update=_on_update,
                        poll_interval_s=0.1,
                    )
                )

                await asyncio.wait_for(person1_ready.wait(), timeout=15.0)
                assert stale_duplicate.is_closed() is True
                assert photo_tab.is_closed() is False

                # Find the active Form 1 page and verify Dhanush H is filled without submitting.
                active_pages = [p for p in context.pages if p != photo_tab]
                assert len(active_pages) == 1
                form_page = active_pages[0]
                assert await form_page.locator('input[name="entry.1750006130"]').input_value() == "Dhanush H"
                assert await form_page.evaluate("() => window.__submitted") is False

                # Simulate user clicking Submit on Form 1; Form 2 should open & fill Vishal R automatically.
                await form_page.click("#submit-btn")
                await asyncio.wait_for(person2_ready.wait(), timeout=15.0)

                assert await form_page.locator('input[name="entry.1750006130"]').input_value() == "Vishal R"
                assert await form_page.locator('input[name="entry.1229001317"]').input_value() == "252410007"
                assert await form_page.locator('input[name="entry.1218878544"]').input_value() == "UI/UX Design Intern"
                assert await form_page.evaluate("() => window.__submitted") is False

                # Simulate user clicking Submit on Form 2 -> run completes cleanly.
                await form_page.click("#submit-btn")
                final_snap = await asyncio.wait_for(seq_task, timeout=10.0)
                assert final_snap.state == "completed"
                assert all(r.status == "submitted" and r.submitted for r in final_snap.results)
            finally:
                await browser.close()

    try:
        asyncio.run(_run())
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_dashboard_renders_without_js_errors_and_starts_sequential_run(tmp_path: Path) -> None:
    import uvicorn

    store = ConfigStore(tmp_path / "config.json")

    class FakeRunManager(AttendanceRunManager):
        async def start_sequential(
            self,
            config,
            profiles,
            date_value,
            browser_mode,
            layout,
            on_state_change=None,
            require_email_approval=False,
            base_url="",
        ):
            self._snapshot = RunStateSnapshot(
                run_id="ui-run",
                state="waiting_for_submit",
                active_index=0,
                total_profiles=len(profiles),
                mode_used="Dedicated App Chrome",
                layout_used=layout,
                workflow_used="sequential",
                date_used=date_value,
                summary="Form 1/2 (Dhanush H) filled & verified. Attach photo & click Submit.",
                results=[
                    FormFillResult(
                        profile_id=profiles[0].id,
                        person_name=profiles[0].name,
                        register_number=profiles[0].register_number,
                        status="filled",
                        message="All 8 fields filled & verified.",
                        submitted=False,
                    ),
                    FormFillResult(
                        profile_id=profiles[1].id,
                        person_name=profiles[1].name,
                        register_number=profiles[1].register_number,
                        status="pending",
                        message="Queued — opens automatically after previous submission.",
                        submitted=False,
                    ),
                ],
            )
            return self.get_snapshot()

    app = create_app(store=store, run_manager=FakeRunManager())

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    async def _run_ui() -> None:
        for _ in range(40):
            if server.started:
                break
            await asyncio.sleep(0.1)

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                errors: list[str] = []
                page.on("pageerror", lambda err: errors.append(str(err)))
                page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)

                await page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")
                await page.wait_for_selector(".person-card")
                assert await page.locator(".person-card").count() == 3
                assert await page.locator("#workflow-mode").input_value() == "sequential"

                await page.click("#fill-both-btn")
                await page.wait_for_selector("#results-panel:not(.hidden)")
                results_text = await page.locator("#results-panel").inner_text()
                assert "Dhanush H (252410024)" in results_text
                assert "Vishal R (252410007)" in results_text
                assert await page.locator("#advance-next-btn").is_visible()
                assert await page.locator("#cancel-run-btn").is_visible()
                assert errors == []
            finally:
                await browser.close()

    try:
        asyncio.run(_run_ui())
    finally:
        server.should_exit = True
        thread.join(timeout=3)


def test_prefill_url_and_schedule_time_helpers() -> None:
    assert normalize_schedule_time("11:00") == "11:00"
    assert normalize_schedule_time("9:05") == "09:05"
    assert format_schedule_time_12h("11:00") == "11:00 AM"
    assert format_schedule_time_12h("14:30") == "2:30 PM"
    with pytest.raises(ValueError):
        normalize_schedule_time("25:00")

    assert to_24h_time("8:00 AM") == "08:00"
    assert to_24h_time("2:15 PM") == "14:15"

    cfg = build_default_config()
    url = build_prefilled_form_url(cfg.form_url, cfg.profiles[0], "17/12/2026")
    assert "usp=pp_url" in url
    assert "entry.1229001317=252410024" in url
    assert "entry.1750006130=Dhanush+H" in url
    assert "entry.1658021481=17%2F12%2F2026" in url
    assert "entry.453167029=08%3A00" in url


def test_gmail_notifier_and_env_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SMTP_EMAIL", raising=False)
    monkeypatch.delenv("SMTP_APP_PASSWORD", raising=False)
    monkeypatch.delenv("NOTIFY_EMAILS", raising=False)

    env_file = tmp_path / ".env"
    save_smtp_credentials(
        sender_email="hemanath.r65@gmail.com",
        app_password="abcd efgh ijkl mnop",
        recipients=["252410024.sclas@saveetha.com", "252410007.sclas@saveetha.com"],
        env_path=env_file,
    )
    sender, pw, recips = load_smtp_credentials(env_path=env_file)
    assert sender == "hemanath.r65@gmail.com"
    assert pw == "abcdefghijklmnop"
    assert recips == ["252410024.sclas@saveetha.com", "252410007.sclas@saveetha.com"]

    cfg = build_default_config()
    sent_messages: list[tuple[str, str, str]] = []

    class FakeSMTP:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def login(self, user: str, password: str) -> None:
            sent_messages.append(("login", user, password))

        def send_message(self, msg) -> None:
            sent_messages.append(("send", msg["To"], msg["Subject"]))

    res = send_gmail_notification(
        config=cfg,
        profiles=cfg.profiles,
        date_value="17/12/2026",
        stage="cloud_reminder",
        env_path=env_file,
        smtp_factory=FakeSMTP,
    )
    assert res.ok is True
    assert sent_messages[0] == ("login", "hemanath.r65@gmail.com", "abcdefghijklmnop")
    assert "252410024.sclas@saveetha.com" in sent_messages[1][1]
    assert "252410007.sclas@saveetha.com" in sent_messages[1][1]

    subj, plain, html_body = build_notification_email(
        cfg.profiles, "17/12/2026", cfg.form_url, "ready", schedule_label="11:00 AM"
    )
    assert "11:00 AM" in subj
    assert "252410024" in plain
    assert "View / Manual Form" in html_body

    app_subj, app_plain, app_html = build_notification_email(
        cfg.profiles,
        "17/12/2026",
        cfg.form_url,
        "approval_request",
        approval_url="http://127.0.0.1:8765/approve?token=tok123",
        sender_email="hemanath.r65@gmail.com",
    )
    assert "Click Submit" in app_subj
    assert "http://127.0.0.1:8765/approve?token=tok123" in app_plain
    assert "Approve &amp; Submit (Tap Send from Phone)" in app_html
    assert "Submit from Laptop Browser" in app_html
    assert "mailto:hemanath.r65%40gmail.com" in app_html


def test_poll_imap_for_approval_matches_mobile_reply_and_blocks_spoof(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from email.message import EmailMessage

    monkeypatch.delenv("SMTP_EMAIL", raising=False)
    monkeypatch.delenv("SMTP_APP_PASSWORD", raising=False)
    monkeypatch.delenv("NOTIFY_EMAILS", raising=False)

    env_file = tmp_path / ".env"
    save_smtp_credentials("hemanath.r65@gmail.com", "abcdefghijklmnop", env_path=env_file)
    cfg = build_default_config()
    tok = "tok-xyz-123"

    def _make_raw(from_addr: str, subj: str, body: str) -> bytes:
        m = EmailMessage()
        m["From"] = from_addr
        m["To"] = "hemanath.r65@gmail.com"
        m["Subject"] = subj
        m.set_content(body)
        return m.as_bytes()

    # 1) Outgoing [Action Required] email + unauthorized sender must NOT approve.
    messages_case1 = {
        b"1": _make_raw("hemanath.r65@gmail.com", "[Action Required] Click Submit to Record Attendance (17/12/2026)", f"token={tok}"),
        b"2": _make_raw("attacker@evil.com", f"APPROVE ATTENDANCE {tok}", f"APPROVE {tok}"),
    }

    class FakeIMAP:
        def __init__(self, store_dict):
            self.store = store_dict

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, user, pw):
            return ("OK", [b"Logged in"])

        def select(self, mailbox, readonly=True):
            return ("OK", [b"2"])

        def search(self, charset, *criteria):
            ids = b" ".join(self.store.keys())
            return ("OK", [ids])

        def fetch(self, msg_id, spec):
            return ("OK", [(b"1 (RFC822)", self.store[msg_id])])

    assert poll_imap_for_approval(cfg, tok, env_path=env_file, imap_factory=lambda: FakeIMAP(messages_case1)) is None

    # 2) Mobile mailto reply from student's Saveetha account approves.
    messages_case2 = {
        **messages_case1,
        b"3": _make_raw("252410024.sclas@saveetha.com", f"APPROVE ATTENDANCE {tok}", f"APPROVE {tok}"),
    }
    assert (
        poll_imap_for_approval(cfg, tok, env_path=env_file, imap_factory=lambda: FakeIMAP(messages_case2))
        == "252410024.sclas@saveetha.com"
    )

    # 3) Plain Re: reply saying APPROVE also works.
    messages_case3 = {
        b"4": _make_raw(
            "252410007.sclas@saveetha.com",
            "Re: [Action Required] Click Submit to Record Attendance (17/12/2026)",
            f"APPROVE\n\nOn Thu wrote:\n> http://127.0.0.1:8769/approve?token={tok}",
        ),
    }
    assert (
        poll_imap_for_approval(cfg, tok, env_path=env_file, imap_factory=lambda: FakeIMAP(messages_case3))
        == "252410007.sclas@saveetha.com"
    )


def test_scheduler_launcher_and_schtasks_parser(tmp_path: Path) -> None:
    bat = write_scheduled_launcher_script(launcher_path=tmp_path / "run_1100.bat", python_exe="python.exe")
    text = bat.read_text(encoding="utf-8")
    assert "cli.py" in text
    assert "--email-approval" in text

    parsed = _parse_schtasks_list("TaskName: \\InternshipAttendanceDaily\nNext Run Time: 17-12-2026 11:00:00\nStart Time: 11:00:00\n")
    assert parsed["start time"] == "11:00:00"
    assert "11:00:00" in parsed["next run time"]


def test_cdp_connect_falls_back_to_dedicated_in_auto_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.form_filler as ff

    calls: list[str] = []

    class FakeChromium:
        async def connect_over_cdp(self, endpoint: str, timeout: float | None = None):
            calls.append(endpoint)
            if "9222" in endpoint:
                raise TimeoutError("Allow remote debugging prompt timed out")
            return f"browser:{endpoint}"

    class FakePW:
        chromium = FakeChromium()

    monkeypatch.setattr(
        ff,
        "resolve_cdp_endpoint",
        lambda user_dir, *args, **kwargs: (
            None
            if user_dir == ff.DEDICATED_PROFILE_DIR
            else "ws://127.0.0.1:9222/devtools/browser/test"
        ),
    )
    monkeypatch.setattr(ff, "find_chrome_executable", lambda *args, **kwargs: "chrome.exe")
    monkeypatch.setattr(ff, "launch_dedicated_chrome", lambda *args, **kwargs: "ws://127.0.0.1:54321/devtools/browser/dedicated")

    browser, label = asyncio.run(ff._connect_browser_with_fallback(FakePW(), "auto", ""))
    assert browser == "browser:ws://127.0.0.1:54321/devtools/browser/dedicated"
    assert label == "Dedicated App Chrome"
    assert len(calls) == 2

    with pytest.raises(RuntimeError, match="Allow remote debugging"):
        asyncio.run(ff._connect_browser_with_fallback(FakePW(), "running", ""))


def test_saved_cdp_port_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import app.chrome_manager as cm

    cm._write_saved_cdp_port(tmp_path, 61089)
    assert cm._read_saved_cdp_port(tmp_path) == 61089

    monkeypatch.setattr(cm, "_is_tcp_open", lambda host, port, timeout=0.4: port == 61089)
    monkeypatch.setattr(cm, "_probe_cdp_http", lambda port, timeout=0.6: f"ws://127.0.0.1:{port}/devtools/browser/xyz")
    assert cm.resolve_cdp_endpoint(tmp_path) == "ws://127.0.0.1:61089/devtools/browser/xyz"


def test_resolve_latest_photo_and_picker_iframe_upload(tmp_path: Path) -> None:
    photo_dir = tmp_path / "photos"
    photo_dir.mkdir()
    older = photo_dir / "old.jpg"
    newer = photo_dir / "latest.jpeg"
    older.write_bytes(b"old")
    newer.write_bytes(b"new")
    import os

    os.utime(older, (1000, 1000))
    os.utime(newer, (2000, 2000))
    assert resolve_latest_photo(str(photo_dir)) == newer
    assert resolve_latest_photo(str(older)) == older
    assert resolve_latest_photo(str(tmp_path / "missing")) is None

    picker_html = """<!doctype html><html><body>
      <input type="file" id="picker-file" />
      <script>
        document.getElementById('picker-file').addEventListener('change', function (e) {
          var name = e.target.files[0].name;
          window.parent.postMessage({ uploaded: name }, '*');
        });
      </script>
    </body></html>"""

    form_with_picker = MOCK_GOOGLE_FORM_HTML.replace(
        "</body>",
        """<script>
          document.querySelector('[aria-label="Add file"]').addEventListener('click', function () {
            if (document.getElementById('mock-picker')) return;
            var ifr = document.createElement('iframe');
            ifr.id = 'mock-picker';
            ifr.src = '/picker';
            document.body.appendChild(ifr);
          });
          window.addEventListener('message', function (ev) {
            if (ev.data && ev.data.uploaded) {
              var list = document.querySelector('[role="list"][aria-label="Selected files"]');
              var item = document.createElement('div');
              item.textContent = ev.data.uploaded;
              list.appendChild(item);
            }
          });
        </script></body>""",
    )

    class PickerHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = (picker_html if self.path.startswith("/picker") else form_with_picker).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:  # pragma: no cover
            return

    class QuietTCPServer(socketserver.TCPServer):
        allow_reuse_address = True

    httpd = QuietTCPServer(("127.0.0.1", 0), PickerHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    mock_url = f"http://127.0.0.1:{port}{MOCK_FORM_PATH}"

    async def _run() -> None:
        cfg = build_default_config()
        profile = cfg.profiles[0].model_copy(update={"photo_folder": str(photo_dir)})
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                res = await fill_single_form_page(page, profile, "17/12/2026", mock_url)
                assert res.status == "filled"
                assert res.submitted is False
                photo_check = next(f for f in res.fields if f.field_key == "geo_tag_photo")
                assert photo_check.ok is True
                assert photo_check.actual == "latest.jpeg"
                assert await page.evaluate("() => window.__submitted") is False
            finally:
                await browser.close()

    try:
        asyncio.run(_run())
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_github_pages_static_site_renders_without_errors() -> None:
    docs_dir = Path(__file__).resolve().parent.parent / "docs"
    assert (docs_dir / "index.html").is_file()

    import functools

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(docs_dir))

    class QuietTCPServer(socketserver.TCPServer):
        allow_reuse_address = True

    httpd = QuietTCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    async def _run_pages() -> None:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                errors: list[str] = []
                page.on("pageerror", lambda err: errors.append(str(err)))
                page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)

                await page.goto(f"http://127.0.0.1:{port}/index.html", wait_until="networkidle")
                await page.wait_for_selector(".card")
                assert await page.locator(".card").count() == 3
                href0 = await page.locator("#open-link-0").get_attribute("href")
                href1 = await page.locator("#open-link-1").get_attribute("href")
                href2 = await page.locator("#open-link-2").get_attribute("href")
                assert href0 and "252410024" in href0 and "Dhanush+H" in href0
                assert href1 and "252410007" in href1 and "Vishal+R" in href1
                assert href2 and "252410002" in href2 and "Abilash" in href2
                assert errors == []
            finally:
                await browser.close()

    try:
        asyncio.run(_run_pages())
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_email_approval_button_submits_both_forms_with_photos_sequentially(tmp_path: Path) -> None:
    import uvicorn

    d1 = tmp_path / "dhanush"
    d2 = tmp_path / "vishal"
    d3 = tmp_path / "abilash"
    d1.mkdir()
    d2.mkdir()
    d3.mkdir()
    (d1 / "dhanush.jpeg").write_bytes(b"img1")
    (d2 / "vishal.jpeg").write_bytes(b"img2")
    (d3 / "WhatsApp Image 2026-12-21 at 4.43.52 PM.jpeg").write_bytes(b"img3")

    picker_html = """<!doctype html><html><body>
      <input type="file" id="picker-file" />
      <script>
        document.getElementById('picker-file').addEventListener('change', function (e) {
          var name = e.target.files[0].name;
          window.parent.postMessage({ uploaded: name }, '*');
        });
      </script>
    </body></html>"""

    form_with_picker = MOCK_GOOGLE_FORM_HTML.replace(
        "</body>",
        """<script>
          document.querySelector('[aria-label="Add file"]').addEventListener('click', function () {
            if (document.getElementById('mock-picker')) return;
            var ifr = document.createElement('iframe');
            ifr.id = 'mock-picker';
            ifr.src = '/picker';
            document.body.appendChild(ifr);
          });
          window.addEventListener('message', function (ev) {
            if (ev.data && ev.data.uploaded) {
              var list = document.querySelector('[role="list"][aria-label="Selected files"]');
              var item = document.createElement('div');
              item.textContent = ev.data.uploaded;
              list.appendChild(item);
            }
          });
        </script></body>""",
    )

    submissions: list[str] = []

    class PickerSubmitHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = (picker_html if self.path.startswith("/picker") else form_with_picker).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:  # pragma: no cover
            return

    class QuietTCPServer(socketserver.TCPServer):
        allow_reuse_address = True

    httpd = QuietTCPServer(("127.0.0.1", 0), PickerSubmitHandler)
    form_port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    mock_url = f"http://127.0.0.1:{form_port}{MOCK_FORM_PATH}"

    store = ConfigStore(tmp_path / "config.json")
    cfg = build_default_config()
    cfg.form_url = mock_url
    cfg.profiles[0].photo_folder = str(d1)
    cfg.profiles[1].photo_folder = str(d2)
    cfg.profiles[2].photo_folder = str(d3)
    store.save(cfg)

    manager = AttendanceRunManager()
    app = create_app(store=store, run_manager=manager)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        app_port = s.getsockname()[1]

    uv_server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=app_port, log_level="error"))
    uv_thread = threading.Thread(target=uv_server.run, daemon=True)
    uv_thread.start()

    async def _run() -> None:
        for _ in range(40):
            if uv_server.started:
                break
            await asyncio.sleep(0.1)

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                context = await browser.new_context()
                approve_event = asyncio.Event()
                ready_for_email = asyncio.Event()
                snapshots: list[RunStateSnapshot] = []

                def _on_update(snap: RunStateSnapshot) -> None:
                    snapshots.append(snap)
                    if snap.state == "waiting_for_email_approval":
                        ready_for_email.set()

                # Also verify /api/run/approve rejects invalid tokens and /approve page triggers valid ones.
                manager._approve_event = approve_event
                manager._approval_token = "secret-test-token"
                approval_url = f"http://127.0.0.1:{app_port}/approve?token=secret-test-token"

                seq_task = asyncio.create_task(
                    run_sequential_in_context(
                        context=context,
                        profiles=cfg.profiles,
                        form_url=mock_url,
                        date_value="17/12/2026",
                        on_update=_on_update,
                        approve_event=approve_event,
                        approval_url=approval_url,
                        poll_interval_s=0.1,
                    )
                )
                manager._task = seq_task

                await asyncio.wait_for(ready_for_email.wait(), timeout=15.0)
                assert snapshots[-1].state == "waiting_for_email_approval"
                assert snapshots[-1].results[0].status == "filled"
                assert snapshots[-1].results[0].submitted is False
                assert snapshots[-1].results[0].fields[-1].actual == "dhanush.jpeg"

                # Invalid token must be rejected with 403.
                client = TestClient(app)
                assert client.post("/api/run/approve", json={"token": "wrong"}).status_code == 403

                # Simulate clicking the "Approve & Submit Both Forms" button from Gmail in a browser tab.
                approve_tab = await context.new_page()
                await approve_tab.goto(approval_url, wait_until="domcontentloaded")

                final_snap = await asyncio.wait_for(seq_task, timeout=20.0)
                assert final_snap.state == "completed"
                assert len(final_snap.results) == 3
                assert final_snap.results[0].submitted is True
                assert final_snap.results[1].submitted is True
                assert final_snap.results[2].submitted is True
                assert final_snap.results[1].fields[-1].actual == "vishal.jpeg"
                assert (
                    final_snap.results[2].fields[-1].actual
                    == "WhatsApp Image 2026-12-21 at 4.43.52 PM.jpeg"
                )
                submissions.append("done")
            finally:
                await browser.close()

    try:
        asyncio.run(_run())
        assert submissions == ["done"]
    finally:
        uv_server.should_exit = True
        uv_thread.join(timeout=3)
        httpd.shutdown()
        httpd.server_close()


def test_is_form_submitted_requires_confirmation_not_just_url() -> None:
    from app.form_filler import is_form_submitted

    async def _run() -> None:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                await page.route(
                    "https://example.test/formResponse",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="text/html",
                        body='<div role="listitem">Error</div>',
                    ),
                )
                await page.goto("https://example.test/formResponse", wait_until="domcontentloaded")
                assert await is_form_submitted(page) is False

                await page.set_content(
                    '<div class="freebirdFormviewerViewResponseConfirmationMessage">Your response has been recorded.</div>'
                )
                assert await is_form_submitted(page) is True
            finally:
                await browser.close()

    asyncio.run(_run())


def test_upload_geo_tag_photo_removes_mismatched_leftover_before_uploading(tmp_path: Path) -> None:
    from app.form_filler import _upload_geo_tag_photo

    target_photo = tmp_path / "dhanush.jpeg"
    target_photo.write_bytes(b"fake-jpeg")

    html = """
    <!doctype html>
    <html><body>
      <div role="list" aria-label="Selected files" id="sel">
        <div role="listitem" id="chip-old">
          <div role="button" tabindex="0" aria-label="Open file"
               onclick="window.__openClicked = true;">vishal.jpeg</div>
          <div role="button" tabindex="0" aria-label="Remove file"
               onclick="setTimeout(() => {
                 document.getElementById('sel').innerHTML = '';
                 document.getElementById('add-btn').style.display = 'inline-block';
               }, 150);">X</div>
        </div>
      </div>
      <div role="button" aria-label="Add file" id="add-btn" style="display: none;"
           onclick="document.getElementById('picker-wrap').style.display = 'block';">Add file</div>
      <div id="picker-wrap" style="display: none;">
        <input type="file" id="photo-input" onchange="
          const f = this.files && this.files[0] ? this.files[0].name : '';
          document.getElementById('sel').innerHTML = '<div role=listitem><span>Loading…</span></div>';
          setTimeout(() => {
            document.getElementById('sel').innerHTML = '<div role=listitem><span>' + f + '</span></div>';
          }, 350);
        " />
      </div>
    </body></html>
    """

    async def _run() -> None:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                await page.set_content(html)
                uploaded_name, ok = await _upload_geo_tag_photo(page, target_photo)
                assert ok is True
                assert uploaded_name == "dhanush.jpeg"
                assert await page.evaluate("() => Boolean(window.__openClicked)") is False
            finally:
                await browser.close()

    asyncio.run(_run())


def test_passcode_auth_protects_api_and_resolves_public_tunnel_url(tmp_path: Path) -> None:
    import json as _json
    import os as _os
    from app.live_host import resolve_public_base_url, save_dashboard_passcode

    store = ConfigStore(tmp_path / "config.json")
    env_file = tmp_path / ".env"
    tunnel_state = tmp_path / "tunnel_state.json"
    save_dashboard_passcode("secret-9482", env_path=env_file)

    class TokenRunManager(AttendanceRunManager):
        async def approve_with_token(self, token: str):
            self._approval_token = None
            return self.get_snapshot()

    manager = TokenRunManager()
    manager._approval_token = "run-approve-tok"
    manager._status_read_token = "run-approve-tok"
    app = create_app(
        store=store,
        run_manager=manager,
        env_path=env_file,
        tunnel_state_path=tunnel_state,
    )
    client = TestClient(app)

    # Unauthenticated requests must be blocked cleanly while health/auth-status stay available.
    assert client.get("/api/health").status_code == 200
    status_res = client.get("/api/auth/status")
    assert status_res.status_code == 200
    assert status_res.json() == {"passcode_enabled": True, "authenticated": False, "locked": True}

    assert client.get("/api/config").status_code == 401
    assert client.get("/api/live-host").status_code == 401
    assert client.get("/api/run").status_code == 401

    # Valid approval token can still poll /api/run without needing the dashboard passcode.
    assert client.get("/api/run?token=run-approve-tok").status_code == 200
    assert client.get("/approve?token=run-approve-tok").status_code == 200
    assert client.post("/api/run/approve", json={"token": "run-approve-tok"}).status_code == 200
    assert client.get("/api/run?token=run-approve-tok").status_code == 200

    # Wrong passcode rejected; right passcode sets cookie and unlocks endpoints.
    assert client.post("/api/auth/login", json={"passcode": "wrong"}).status_code == 401
    login_res = client.post("/api/auth/login", json={"passcode": "secret-9482"})
    assert login_res.status_code == 200
    assert login_res.json()["authenticated"] is True
    assert client.get("/api/config").status_code == 200
    assert client.get("/api/live-host").status_code == 200

    # Header auth works for internal CLI --email-approval requests too.
    anon_client = TestClient(app)
    assert anon_client.get("/api/config").status_code == 401
    assert (
        anon_client.get("/api/config", headers={"X-Dashboard-Passcode": "secret-9482"}).status_code
        == 200
    )

    # Public URL resolution honors active tunnel state for localhost requests and proxy headers.
    tunnel_state.write_text(
        _json.dumps({"url": "https://demo-attendance.trycloudflare.com", "port": 8765, "pid": _os.getpid()}),
        encoding="utf-8",
    )
    assert (
        resolve_public_base_url(
            "http://127.0.0.1:8765",
            local_port=8765,
            env_path=env_file,
            state_path=tunnel_state,
            check_process_env=False,
        )
        == "https://demo-attendance.trycloudflare.com"
    )
    assert (
        resolve_public_base_url(
            "http://demo-proxy.trycloudflare.com",
            local_port=8765,
            env_path=env_file,
            state_path=tunnel_state,
            forwarded_proto="https",
            check_process_env=False,
        )
        == "https://demo-proxy.trycloudflare.com"
    )
