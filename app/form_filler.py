"""Playwright-based Google Form attendance filler and DOM verifier.

Never clicks Submit: fills forms cleanly, verifies both visible & hidden DOM inputs,
and coordinates sequential auto-advance or isolated profiles to prevent Google Forms
cloud-draft ("Update progress") conflicts.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

if __package__ in (None, ""):
    _PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
    if _PROJECT_ROOT not in sys.path:
        sys.path.insert(0, _PROJECT_ROOT)

from playwright.async_api import Browser, BrowserContext, Dialog, Locator, Page, async_playwright

from app.chrome_manager import (
    DEDICATED_PROFILE_DIR,
    find_chrome_executable,
    get_profile_chrome_dir,
    get_running_chrome_user_data_dir,
    launch_dedicated_chrome,
    resolve_cdp_endpoint,
)
from app.config_store import BASE_DIR
from app.models import (
    AppConfig,
    BrowserMode,
    FieldVerification,
    FormFillResult,
    PersonProfile,
    RunResponse,
    RunStateSnapshot,
    WindowLayout,
    WorkflowMode,
    parse_reporting_time,
)
from app.notifier import poll_imap_for_approval


@dataclass(frozen=True)
class FormFieldSpec:
    """Metadata describing a question in the inspected Google Form."""

    key: str
    label: str
    entry_id: str
    kind: str  # "text" | "time"


FORM_FIELDS: tuple[FormFieldSpec, ...] = (
    FormFieldSpec("register_number", "Register Number", "1229001317", "text"),
    FormFieldSpec("name", "Name", "1750006130", "text"),
    FormFieldSpec("date", "Date", "1658021481", "text"),
    FormFieldSpec("company_name", "Company Name", "906814969", "text"),
    FormFieldSpec("reporting_time", "Reporting Time", "453167029", "time"),
    FormFieldSpec("designation", "Designation", "1218878544", "text"),
    FormFieldSpec("supervisor_name", "Internship Supervisor Name", "528179338", "text"),
    FormFieldSpec("supervisor_contact", "Supervisor Contact No", "1388574936", "text"),
)

_FORM_ID_RE = re.compile(r"/forms/(?:u/\d+/)?d/(?:e/)?([^/?#]+)")
_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}


def resolve_latest_photo(photo_folder: str) -> Path | None:
    """Resolve an image file path or pick the newest image inside a configured folder."""
    raw_text = (photo_folder or "").strip()
    if not raw_text:
        return None
    candidate = Path(raw_text).expanduser()
    if not candidate.is_absolute():
        candidate = BASE_DIR / candidate

    if candidate.is_file() and candidate.suffix.lower() in _IMAGE_EXTENSIONS:
        return candidate
    if candidate.is_dir():
        images = [
            item
            for item in candidate.iterdir()
            if item.is_file() and item.suffix.lower() in _IMAGE_EXTENSIONS
        ]
        if images:
            return max(images, key=lambda p: (p.stat().st_mtime, p.name))
    return None


async def _upload_geo_tag_photo(page: Page, photo_path: Path) -> tuple[str, bool]:
    """Attach a Geo Tag Photo through Google Forms' Picker modal without submitting."""
    selected_list = page.locator('div[role="list"][aria-label="Selected files"]').first
    if await selected_list.count() > 0 and await selected_list.locator("> *").count() > 0:
        existing_raw = (await selected_list.inner_text()).strip()
        existing_name = existing_raw.splitlines()[0].strip() if existing_raw else ""
        if existing_name and photo_path.name.lower() in existing_name.lower():
            return existing_name, True
        # Remove mismatched leftover draft file before attaching the expected photo.
        remove_selector = (
            '[role="button"][aria-label*="Remove" i], '
            'button[aria-label*="Remove" i], '
            '[data-tooltip*="Remove" i]'
        )
        for _ in range(5):
            prev_count = await selected_list.locator("> *").count()
            if prev_count == 0:
                break
            remove_btn = selected_list.locator(remove_selector).first
            if await remove_btn.count() == 0:
                break
            try:
                await remove_btn.click()
            except Exception:
                break
            for _ in range(25):
                if await selected_list.locator("> *").count() < prev_count:
                    break
                await page.wait_for_timeout(200)

    add_btn = page.locator('div[role="button"][aria-label="Add file"]').first
    if await add_btn.count() == 0:
        return "Add file button not found", False

    await add_btn.wait_for(state="visible", timeout=8000)
    await add_btn.click()

    file_input: Locator | None = None
    for _ in range(40):
        for frame in page.frames:
            frame_url = (frame.url or "").lower()
            if "picker" in frame_url:
                loc = frame.locator('input[type="file"]')
                if await loc.count() > 0:
                    file_input = loc.first
                    break
        if file_input is not None:
            break
        inline_input = page.locator('input[type="file"]')
        if await inline_input.count() > 0:
            file_input = inline_input.first
            break
        await page.wait_for_timeout(200)

    if file_input is None:
        return "Upload picker file input did not appear", False

    await file_input.wait_for(state="attached", timeout=10000)
    await file_input.set_input_files(str(photo_path))

    last_seen = ""
    for _ in range(80):
        if await selected_list.count() > 0 and await selected_list.locator("> *").count() > 0:
            raw = (await selected_list.inner_text()).strip()
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            if lines:
                last_seen = lines[0]
            for line in lines:
                if photo_path.name.lower() in line.lower():
                    return line, True
        await page.wait_for_timeout(250)

    return last_seen or "Timed out waiting for uploaded file confirmation", False


def extract_form_key(form_url: str) -> str:
    """Extract the unique Google Form identifier from a form URL."""
    match = _FORM_ID_RE.search(form_url or "")
    if match:
        return match.group(1)
    return form_url.split("?")[0].rstrip("/")


def _page_matches_form(page_url: str, form_key: str) -> bool:
    """Return True if a browser tab is displaying the target form (or its confirmation)."""
    if not page_url or not form_key:
        return False
    return form_key in page_url


def _is_google_login_url(url: str) -> bool:
    """Return True when Google redirected the form to an authentication wall."""
    lowered = (url or "").lower()
    return "accounts.google.com" in lowered or "servicelogin" in lowered


async def is_form_submitted(page: Page) -> bool:
    """Detect whether Google Forms actually rendered the submission confirmation screen."""
    try:
        return await page.evaluate(
            """() => {
                if (window.__submitted === true) return true;
                const text = (document.body && document.body.innerText) || '';
                const hasConfirmation =
                    /your response has been recorded/i.test(text) ||
                    /submit another response/i.test(text) ||
                    Boolean(document.querySelector('.freebirdFormviewerViewResponseConfirmationMessage'));
                const hasQuestions = document.querySelectorAll('div[role="listitem"]').length > 0;
                return hasConfirmation && !hasQuestions;
            }"""
        )
    except Exception:
        return False


async def _page_has_uploaded_file(page: Page) -> bool:
    """Return True if the page currently has an attached file in the upload list."""
    try:
        selected = page.locator('div[role="list"][aria-label="Selected files"] > *')
        return await selected.count() > 0
    except Exception:
        return False


async def _has_draft_error(page: Page) -> bool:
    """Return True if Google Forms is displaying a cloud-draft sync error."""
    try:
        return await page.evaluate(
            """() => {
                const text = (document.body && document.body.innerText) || '';
                return /unable to save your draft|draft not saved/i.test(text);
            }"""
        )
    except Exception:
        return False


async def cleanup_stale_form_tabs(
    context: BrowserContext,
    form_url: str,
    keep_page: Page | None = None,
) -> None:
    """Close duplicate tabs of the same Google Form that have no uploaded file attached.

    Keeping strictly one active tab for a given Google account prevents Google Forms'
    cloud-draft sync (`draftresponse`) from triggering 'Update progress' reload loops.
    """
    form_key = extract_form_key(form_url)
    for candidate in list(context.pages):
        if keep_page is not None and candidate == keep_page:
            continue
        try:
            url = candidate.url or ""
        except Exception:
            continue
        if not _page_matches_form(url, form_key):
            continue
        if await _page_has_uploaded_file(candidate) and not await is_form_submitted(candidate):
            continue
        try:
            await candidate.close(run_before_unload=False)
        except Exception:
            pass


async def _find_question_container(page: Page, spec: FormFieldSpec) -> Locator:
    """Locate a Google Form question listitem by data-params entry ID, with heading fallback."""
    by_entry = page.locator(f'div[role="listitem"]:has([data-params*="{spec.entry_id}"])')
    if await by_entry.count() > 0:
        return by_entry.first

    direct_attr = page.locator(f'div[role="listitem"][data-params*="{spec.entry_id}"]')
    if await direct_attr.count() > 0:
        return direct_attr.first

    by_heading = page.locator('div[role="listitem"]').filter(
        has=page.locator('[role="heading"]').get_by_text(spec.label, exact=False)
    )
    if await by_heading.count() > 0:
        return by_heading.first

    raise RuntimeError(
        f"Could not find form question '{spec.label}' (entry.{spec.entry_id}) on the page."
    )


async def _sync_and_read_hidden_entry(page: Page, entry_name: str) -> str | None:
    """Read Google Forms' hidden submission input value if present in the DOM."""
    hidden = page.locator(f'input[type="hidden"][name="{entry_name}"]')
    if await hidden.count() == 0:
        return None
    return (await hidden.first.input_value()).strip()


async def _fill_short_text(page: Page, container: Locator, spec: FormFieldSpec, value: str) -> str:
    """Fill a Google Forms short-answer text input and verify visible & hidden DOM sync."""
    text_input = container.locator('input[type="text"], input:not([type]), textarea').first
    await text_input.wait_for(state="visible", timeout=10000)
    await text_input.click()
    await text_input.fill("")
    if value:
        await text_input.fill(value)
    else:
        await text_input.evaluate(
            """el => {
                el.value = '';
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
            }"""
        )
    # Blur to allow Google Forms client state & hidden entry.<id> input to sync.
    await text_input.press("Tab")
    actual = (await text_input.input_value()).strip()

    hidden_name = f"entry.{spec.entry_id}"
    hidden_val = await _sync_and_read_hidden_entry(page, hidden_name)
    if hidden_val is not None and hidden_val != value:
        await text_input.evaluate(
            """el => {
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                el.dispatchEvent(new Event('blur', { bubbles: true }));
            }"""
        )
        await page.wait_for_timeout(120)
        hidden_val = await _sync_and_read_hidden_entry(page, hidden_name)
        if hidden_val is not None and hidden_val != value:
            return hidden_val

    return actual


async def _fill_reporting_time(
    page: Page,
    container: Locator,
    spec: FormFieldSpec,
    raw_time: str,
) -> tuple[str, str]:
    """Fill Google Forms 12h Time widget (Hour, Minute, AM/PM) and return (expected, actual)."""
    hour_2d, min_2d, period = parse_reporting_time(raw_time)

    hour_input = container.locator('input[aria-label="Hour"]').first
    minute_input = container.locator('input[aria-label="Minute"]').first
    await hour_input.wait_for(state="visible", timeout=10000)
    await minute_input.wait_for(state="visible", timeout=10000)

    await hour_input.click()
    await hour_input.fill("")
    await hour_input.fill(hour_2d)

    await minute_input.click()
    await minute_input.fill("")
    await minute_input.fill(min_2d)
    await minute_input.press("Tab")

    listbox = container.locator('div[role="listbox"][aria-label="AM or PM"]').first
    selected_opt = listbox.locator('[role="option"][aria-selected="true"]').first
    current_period = ""
    if await selected_opt.count() > 0:
        current_period = (await selected_opt.get_attribute("data-value") or "").strip().upper()

    if current_period != period:
        await listbox.click()
        await page.wait_for_timeout(120)
        option = listbox.locator(f'[role="option"][data-value="{period}"]')
        if await option.count() > 0 and await option.first.is_visible():
            await option.first.click()
        else:
            visible_opt = page.locator(f'[role="option"][data-value="{period}"]:visible').first
            await visible_opt.click()
        await page.wait_for_timeout(150)

    actual_hour = (await hour_input.input_value()).strip()
    actual_min = (await minute_input.input_value()).strip()
    actual_period_loc = listbox.locator('[role="option"][aria-selected="true"]').first
    actual_period = (
        (await actual_period_loc.get_attribute("data-value") or "").strip().upper()
        if await actual_period_loc.count() > 0
        else ""
    )

    hidden_hour = await _sync_and_read_hidden_entry(page, f"entry.{spec.entry_id}_hour")
    hidden_min = await _sync_and_read_hidden_entry(page, f"entry.{spec.entry_id}_minute")
    if hidden_hour is not None and hidden_hour != hour_2d:
        actual_hour = hidden_hour
    if hidden_min is not None and hidden_min != min_2d:
        actual_min = hidden_min

    expected_fmt = f"{int(hour_2d):02d}:{int(min_2d):02d} {period}"
    try:
        actual_fmt = f"{int(actual_hour):02d}:{int(actual_min):02d} {actual_period}"
    except ValueError:
        actual_fmt = f"{actual_hour}:{actual_min} {actual_period}"

    return expected_fmt, actual_fmt


def _attach_beforeunload_guard(page: Page, on_seen: Callable[[], None] | None = None) -> Callable[[Dialog], None]:
    """Attach a persistent dialog handler that dismisses unexpected reload/beforeunload prompts."""

    async def _on_dialog(dialog: Dialog) -> None:
        if dialog.type == "beforeunload" or "reload" in dialog.message.lower():
            if on_seen:
                on_seen()
        try:
            await dialog.dismiss()
        except Exception:
            pass

    page.on("dialog", _on_dialog)
    return _on_dialog  # type: ignore[return-value]


async def fill_single_form_page(
    page: Page,
    profile: PersonProfile,
    date_value: str,
    form_url: str,
    already_navigated: bool = False,
    settle_ms: int = 400,
    keep_dialog_guard: bool = False,
) -> FormFillResult:
    """Navigate (if needed) and fill all attendance fields on one Page without submitting."""
    draft_warning_seen = False

    def _mark_draft_warning() -> None:
        nonlocal draft_warning_seen
        draft_warning_seen = True

    dialog_handler = _attach_beforeunload_guard(page, _mark_draft_warning)

    try:
        if not already_navigated or page.url.startswith("about:blank"):
            await page.goto(form_url, wait_until="domcontentloaded", timeout=30000)

        await page.wait_for_load_state("domcontentloaded")
        try:
            await page.wait_for_load_state("load", timeout=10000)
        except Exception:
            pass

        try:
            await page.wait_for_selector(
                'div[role="listitem"], input[type="email"], #identifierId',
                timeout=15000,
            )
        except Exception:
            pass

        if _is_google_login_url(page.url) or await page.locator("#identifierId, input[type='email']").count() > 0:
            return FormFillResult(
                profile_id=profile.id,
                person_name=profile.name,
                register_number=profile.register_number,
                status="needs_login",
                message=(
                    "Google Sign-In is required in this Chrome profile before the form can load. "
                    "Sign in once inside the opened Chrome window, then start again."
                ),
                page_url=page.url,
                draft_warning_seen=draft_warning_seen,
                submitted=False,
            )

        # Wait briefly so Google Forms finishes hydrating any prior cloud draft before overwriting.
        if settle_ms > 0:
            await page.wait_for_timeout(settle_ms)

        values_by_key: dict[str, str] = {
            "register_number": profile.register_number.strip(),
            "name": profile.name.strip(),
            "date": date_value.strip(),
            "company_name": profile.company_name.strip(),
            "reporting_time": profile.reporting_time.strip(),
            "designation": profile.designation.strip(),
            "supervisor_name": profile.supervisor_name.strip(),
            "supervisor_contact": profile.supervisor_contact.strip(),
        }

        checks: list[FieldVerification] = []
        for spec in FORM_FIELDS:
            container = await _find_question_container(page, spec)
            if spec.kind == "time":
                expected, actual = await _fill_reporting_time(page, container, spec, values_by_key[spec.key])
            else:
                expected = values_by_key[spec.key]
                actual = await _fill_short_text(page, container, spec, expected)

            checks.append(
                FieldVerification(
                    field_key=spec.key,
                    label=spec.label,
                    expected=expected,
                    actual=actual,
                    ok=(actual == expected),
                )
            )

        # Scroll smoothly to the Geo Tag Photo upload section and auto-attach if configured; NEVER click Submit.
        upload_section = page.locator('div[role="listitem"]:has([aria-label="Add file"])')
        if await upload_section.count() > 0:
            await upload_section.first.scroll_into_view_if_needed()

        photo_path = resolve_latest_photo(profile.photo_folder)
        if photo_path is not None:
            uploaded_name, photo_ok = await _upload_geo_tag_photo(page, photo_path)
            checks.append(
                FieldVerification(
                    field_key="geo_tag_photo",
                    label="Upload Geo Tag Photo",
                    expected=photo_path.name,
                    actual=uploaded_name,
                    ok=photo_ok,
                )
            )
        elif profile.photo_folder.strip():
            checks.append(
                FieldVerification(
                    field_key="geo_tag_photo",
                    label="Upload Geo Tag Photo",
                    expected=f"image in {profile.photo_folder.strip()}",
                    actual="No image file found",
                    ok=False,
                )
            )

        await page.wait_for_timeout(600)
        if await _has_draft_error(page):
            draft_warning_seen = True

        all_ok = all(item.ok for item in checks)
        missing_date_note = " Date left blank." if not date_value.strip() else ""
        draft_note = (
            " Warning: Google Forms reported a draft-sync conflict; make sure no duplicate form tabs are open."
            if draft_warning_seen
            else ""
        )
        ready_suffix = (
            "All fields & Geo Tag Photo attached. Review and click Submit."
            if photo_path is not None
            else f"All {len(checks)} fields filled & verified. Attach Geo Tag Photo & click Submit."
        )
        msg = (
            f"{ready_suffix}{missing_date_note}{draft_note}"
            if all_ok
            else "Some fields failed verification — check highlighted values before submitting."
        )

        return FormFillResult(
            profile_id=profile.id,
            person_name=profile.name,
            register_number=profile.register_number,
            status="filled" if all_ok else "error",
            message=msg,
            page_url=page.url,
            draft_warning_seen=draft_warning_seen,
            submitted=False,
            fields=checks,
        )
    except Exception as exc:
        return FormFillResult(
            profile_id=profile.id,
            person_name=profile.name,
            register_number=profile.register_number,
            status="error",
            message=str(exc),
            page_url=page.url,
            draft_warning_seen=draft_warning_seen,
            submitted=False,
        )
    finally:
        if not keep_dialog_guard:
            try:
                page.remove_listener("dialog", dialog_handler)
            except Exception:
                pass


async def _position_window_for_page(browser: Browser, target_url_hint: str, bounds: dict[str, int]) -> None:
    """Best-effort CDP window positioning for a browser instance."""
    try:
        cdp = await browser.new_browser_cdp_session()
        try:
            targets = await cdp.send("Target.getTargets")
            for info in targets.get("targetInfos", []):
                if info.get("type") == "page" and target_url_hint in (info.get("url") or ""):
                    win_info = await cdp.send("Browser.getWindowForTarget", {"targetId": info["targetId"]})
                    await cdp.send(
                        "Browser.setWindowBounds",
                        {"windowId": win_info["windowId"], "bounds": {**bounds, "windowState": "normal"}},
                    )
                    return
        finally:
            await cdp.detach()
    except Exception:
        pass


async def _open_target_pages(
    browser: Browser,
    context: BrowserContext,
    form_url: str,
    count: int,
    layout: WindowLayout,
) -> list[Page]:
    """Open `count` pages either as side-by-side Chrome windows or tabs in the active window."""
    if layout == "tabs" or count < 2:
        pages: list[Page] = []
        for _ in range(count):
            pages.append(await context.new_page())
        await asyncio.gather(*(p.goto(form_url, wait_until="domcontentloaded", timeout=30000) for p in pages))
        return pages

    try:
        cdp = await browser.new_browser_cdp_session()
        try:
            created_pages: list[Page] = []
            target_ids: list[str] = []
            for idx in range(count):
                known = set(context.pages)
                marker_url = f"about:blank#attendance-slot-{idx}"
                res = await cdp.send(
                    "Target.createTarget",
                    {"url": marker_url, "newWindow": True},
                )
                target_ids.append(res["targetId"])

                matched_page: Page | None = None
                for _ in range(30):
                    for candidate in context.pages:
                        if candidate not in known and candidate not in created_pages:
                            matched_page = candidate
                            break
                    if matched_page is not None:
                        break
                    await asyncio.sleep(0.1)

                if matched_page is None:
                    raise RuntimeError("Could not attach Playwright handle to created Chrome window.")
                created_pages.append(matched_page)

            screen_rect = await created_pages[0].evaluate(
                """() => ({
                    left: window.screen.availLeft || 0,
                    top: window.screen.availTop || 0,
                    width: window.screen.availWidth || 1280,
                    height: window.screen.availHeight || 720
                })"""
            )
            half_w = max(520, int(screen_rect["width"] // count))
            height = max(600, int(screen_rect["height"]))
            base_left = int(screen_rect["left"])
            top = int(screen_rect["top"])

            for idx, target_id in enumerate(target_ids):
                try:
                    win_info = await cdp.send("Browser.getWindowForTarget", {"targetId": target_id})
                    bounds = {
                        "left": base_left + idx * half_w,
                        "top": top,
                        "width": half_w,
                        "height": height,
                        "windowState": "normal",
                    }
                    await cdp.send(
                        "Browser.setWindowBounds",
                        {"windowId": win_info["windowId"], "bounds": bounds},
                    )
                except Exception:
                    pass

            await asyncio.gather(
                *(p.goto(form_url, wait_until="domcontentloaded", timeout=30000) for p in created_pages)
            )
            return created_pages
        finally:
            await cdp.detach()
    except Exception:
        pages = [await context.new_page() for _ in range(count)]
        await asyncio.gather(*(p.goto(form_url, wait_until="domcontentloaded", timeout=30000) for p in pages))
        return pages


async def _connect_browser_with_fallback(
    pw,
    browser_mode: BrowserMode,
    chrome_path: str,
    cdp_timeout_ms: float = 4000,
) -> tuple[Browser, str]:
    """Connect to active Dedicated Chrome or Running Chrome, with automatic Dedicated fallback."""
    if browser_mode == "auto":
        active_dedicated = await asyncio.to_thread(resolve_cdp_endpoint, DEDICATED_PROFILE_DIR)
        if active_dedicated:
            try:
                browser = await pw.chromium.connect_over_cdp(active_dedicated, timeout=6000)
                return browser, "Dedicated App Chrome"
            except Exception:
                pass

    running_endpoint = (
        await asyncio.to_thread(
            resolve_cdp_endpoint, get_running_chrome_user_data_dir(), 9222
        )
        if browser_mode in ("auto", "running")
        else None
    )

    if running_endpoint:
        try:
            browser = await pw.chromium.connect_over_cdp(running_endpoint, timeout=cdp_timeout_ms)
            return browser, "Running Chrome (CDP)"
        except Exception as exc:
            if browser_mode == "running":
                raise RuntimeError(
                    "Running Chrome did not accept the remote debugging connection in time "
                    "(check for an 'Allow remote debugging?' prompt in Chrome, or switch Chrome Target to 'Dedicated App Chrome'). "
                    f"Details: {exc}"
                ) from exc

    if browser_mode == "running":
        raise RuntimeError(
            "Running Chrome remote debugging is not active. "
            "Open chrome://inspect/#remote-debugging in Chrome and enable remote debugging, "
            "or switch Chrome Target to 'Dedicated App Chrome' or 'Auto'."
        )

    chrome_exe = find_chrome_executable(chrome_path)
    if not chrome_exe:
        raise RuntimeError(
            "Google Chrome executable was not found. Please install Chrome or set Chrome Path in Settings."
        )

    endpoint = await asyncio.to_thread(launch_dedicated_chrome, chrome_exe, DEDICATED_PROFILE_DIR)
    browser = await pw.chromium.connect_over_cdp(endpoint, timeout=12000)
    return browser, "Dedicated App Chrome"


async def _run_simultaneous_isolated_profiles(
    config: AppConfig,
    profiles: list[PersonProfile],
    date_value: str,
    layout: WindowLayout,
) -> RunResponse:
    """Open each intern in a separate persistent Chrome profile so accounts never collide."""
    chrome_exe = find_chrome_executable(config.chrome_path)
    if not chrome_exe:
        return RunResponse(
            ok=False,
            mode_used="Separate Chrome Profiles",
            layout_used=layout,
            workflow_used="simultaneous_profiles",
            date_used=date_value,
            summary="Google Chrome executable was not found. Please install Chrome or set Chrome Path in Settings.",
            results=[],
        )

    endpoints: list[str] = []
    for idx, profile in enumerate(profiles):
        profile_dir = get_profile_chrome_dir(profile.id, idx)
        endpoint = await asyncio.to_thread(launch_dedicated_chrome, chrome_exe, profile_dir)
        endpoints.append(endpoint)

    results: list[FormFillResult] = []
    async with async_playwright() as pw:
        count = len(profiles)
        for idx, (profile, endpoint) in enumerate(zip(profiles, endpoints)):
            browser = await pw.chromium.connect_over_cdp(endpoint)
            try:
                context = browser.contexts[0] if browser.contexts else await browser.new_context()
                await cleanup_stale_form_tabs(context, config.form_url)
                page = await context.new_page()

                if layout == "side_by_side" and count >= 2:
                    screen = await page.evaluate(
                        """() => ({
                            left: window.screen.availLeft || 0,
                            top: window.screen.availTop || 0,
                            width: window.screen.availWidth || 1280,
                            height: window.screen.availHeight || 720
                        })"""
                    )
                    half_w = max(520, int(screen["width"] // count))
                    await _position_window_for_page(
                        browser,
                        page.url,
                        {
                            "left": int(screen["left"]) + idx * half_w,
                            "top": int(screen["top"]),
                            "width": half_w,
                            "height": max(600, int(screen["height"])),
                        },
                    )

                res = await fill_single_form_page(page, profile, date_value, config.form_url)
                results.append(res)
            finally:
                await browser.close()

    needs_login = any(r.status == "needs_login" for r in results)
    all_filled = all(r.status == "filled" for r in results)
    if needs_login:
        summary = (
            "Separate Chrome windows opened. Sign into a Google account in any window asking for login, "
            "then run again — each profile stays signed in separately with zero draft conflicts."
        )
    elif all_filled:
        summary = (
            f"Opened {len(results)} isolated Chrome profile(s) side-by-side. "
            "Attach each Geo Tag Photo and submit in any order."
        )
    else:
        summary = "Completed with errors on one or more forms. Check per-form details."

    return RunResponse(
        ok=all_filled,
        mode_used="Separate Chrome Profiles",
        layout_used=layout,
        workflow_used="simultaneous_profiles",
        date_used=date_value,
        summary=summary,
        results=results,
    )


def _find_reusable_form_page(context: BrowserContext, form_url: str) -> Page | None:
    """Find an already-open unsubmitted tab for this form so we can fill it in place."""
    form_key = extract_form_key(form_url)
    for page in context.pages:
        try:
            url = page.url or ""
        except Exception:
            continue
        if _page_matches_form(url, form_key) and "/formresponse" not in url.lower():
            return page
    return None


async def submit_form_page(page: Page, timeout_s: float = 20.0) -> bool:
    """Click the form Submit button and verify Google Forms records the submission."""
    candidates = (
        page.get_by_role("button", name="Submit", exact=True),
        page.locator('[role="button"][jsname="M2UYVd"]'),
        page.locator('button[type="submit"]'),
    )
    submit_btn: Locator | None = None
    for loc in candidates:
        if await loc.count() > 0 and await loc.first.is_visible():
            submit_btn = loc.first
            break

    if submit_btn is None:
        raise RuntimeError("Could not locate the Submit button on the Google Form.")

    await submit_btn.scroll_into_view_if_needed()
    await submit_btn.click()

    deadline = asyncio.get_event_loop().time() + timeout_s
    while asyncio.get_event_loop().time() < deadline:
        if await is_form_submitted(page):
            return True
        await asyncio.sleep(0.25)

    return False


async def run_sequential_in_context(
    context: BrowserContext,
    profiles: list[PersonProfile],
    form_url: str,
    date_value: str,
    on_update: Callable[[RunStateSnapshot], None] | None = None,
    advance_event: asyncio.Event | None = None,
    cancel_event: asyncio.Event | None = None,
    approve_event: asyncio.Event | None = None,
    approval_url: str = "",
    imap_check_fn: Callable[[], str | None] | None = None,
    poll_interval_s: float = 0.75,
    mode_label: str = "Running Chrome (CDP)",
    layout: WindowLayout = "side_by_side",
    initial_ready_event: asyncio.Event | None = None,
    cleanup_stale: bool = True,
) -> RunStateSnapshot:
    """Fill one form at a time in a single Google account, advancing right after Submit.

    Because strictly one tab of the form is open at a time, Google Forms' cloud draft
    ('Save progress') never conflicts, never asks to 'Update progress', and never clears inputs.
    """
    snapshot = RunStateSnapshot(
        run_id=uuid.uuid4().hex[:10],
        state="starting",
        active_index=0,
        total_profiles=len(profiles),
        mode_used=mode_label,
        layout_used=layout,
        workflow_used="sequential",
        date_used=date_value,
        summary=f"Opening Form 1 of {len(profiles)} ({profiles[0].name})...",
        results=[
            FormFillResult(
                profile_id=p.id,
                person_name=p.name,
                register_number=p.register_number,
                status="pending",
                message="Queued — opens automatically after previous submission.",
            )
            for p in profiles
        ],
    )

    def _emit() -> None:
        if on_update:
            on_update(snapshot.model_copy(deep=True))

    _emit()

    active_page: Page | None = _find_reusable_form_page(context, form_url) if cleanup_stale else None
    if cleanup_stale:
        await cleanup_stale_form_tabs(context, form_url, keep_page=active_page)

    dialog_guard = None

    for idx, profile in enumerate(profiles):
        if cancel_event and cancel_event.is_set():
            snapshot.state = "cancelled"
            snapshot.summary = "Sequential watch stopped by user."
            _emit()
            if initial_ready_event and not initial_ready_event.is_set():
                initial_ready_event.set()
            return snapshot

        snapshot.active_index = idx
        snapshot.state = "advancing" if idx > 0 else "starting"
        snapshot.summary = f"Opening & filling Form {idx + 1} of {len(profiles)}: {profile.name}..."
        _emit()

        # Reuse the same single tab (or the one already open on the form) so strictly one tab exists.
        need_nav = True
        if active_page is None or active_page.is_closed():
            active_page = await context.new_page()
        else:
            if dialog_guard is not None:
                try:
                    active_page.remove_listener("dialog", dialog_guard)
                except Exception:
                    pass
                dialog_guard = None
            # For Form 1 (idx == 0), if the user already signed in and opened the form, fill it directly without reloading!
            if idx == 0 and _page_matches_form(active_page.url or "", extract_form_key(form_url)):
                try:
                    if await active_page.locator('div[role="listitem"]').count() > 0:
                        need_nav = False
                except Exception:
                    need_nav = True

        if need_nav:
            await active_page.goto(form_url, wait_until="domcontentloaded", timeout=30000)
        try:
            await active_page.bring_to_front()
        except Exception:
            pass

        result = await fill_single_form_page(
            active_page,
            profile,
            date_value,
            form_url,
            already_navigated=True,
            settle_ms=500,
            keep_dialog_guard=True,
        )

        # If Google Sign-In appeared, wait cleanly for the user to finish signing in and auto-fill immediately!
        if result.status == "needs_login":
            snapshot.results[idx] = result
            snapshot.state = "needs_login"
            snapshot.summary = (
                "Sign into Google in the opened Chrome window — "
                "your form will auto-fill as soon as the form loads!"
            )
            _emit()
            if initial_ready_event and not initial_ready_event.is_set():
                initial_ready_event.set()

            login_deadline = asyncio.get_event_loop().time() + 300.0
            while asyncio.get_event_loop().time() < login_deadline:
                if cancel_event and cancel_event.is_set():
                    snapshot.state = "cancelled"
                    snapshot.summary = "Watch stopped while waiting for Google Sign-In."
                    _emit()
                    return snapshot
                if active_page.is_closed():
                    snapshot.state = "cancelled"
                    snapshot.summary = "Chrome window was closed before sign-in completed."
                    _emit()
                    return snapshot
                try:
                    current_url = active_page.url or ""
                    has_questions = await active_page.locator('div[role="listitem"]').count() > 0
                    if not _is_google_login_url(current_url) and has_questions:
                        result = await fill_single_form_page(
                            active_page,
                            profile,
                            date_value,
                            form_url,
                            already_navigated=True,
                            settle_ms=500,
                            keep_dialog_guard=True,
                        )
                        break
                except Exception:
                    pass
                await asyncio.sleep(poll_interval_s)

        # Re-bind a clean guard for the waiting window if needed.
        dialog_guard = _attach_beforeunload_guard(active_page)

        snapshot.results[idx] = result

        if result.status == "needs_login":
            snapshot.state = "needs_login"
            snapshot.summary = result.message
            _emit()
            if initial_ready_event and not initial_ready_event.is_set():
                initial_ready_event.set()
            return snapshot

        if result.status == "error":
            snapshot.state = "error"
            snapshot.summary = f"Error filling {profile.name}: {result.message}"
            _emit()
            if initial_ready_event and not initial_ready_event.is_set():
                initial_ready_event.set()
            return snapshot

        snapshot.approval_url = approval_url if approve_event is not None else ""

        if approve_event is not None and approve_event.is_set():
            snapshot.state = "submitting"
            snapshot.summary = f"Submitting Form {idx + 1}/{len(profiles)} ({profile.name})..."
            _emit()
            ok_sub = await submit_form_page(active_page)
            if not ok_sub:
                snapshot.state = "error"
                snapshot.summary = f"Clicked Submit on {profile.name}, but confirmation was not detected. Check Chrome."
                _emit()
                if initial_ready_event and not initial_ready_event.is_set():
                    initial_ready_event.set()
                return snapshot
            snapshot.results[idx].status = "submitted"
            snapshot.results[idx].submitted = True
            snapshot.results[idx].page_url = active_page.url
            snapshot.results[idx].message = "Submitted automatically after Gmail approval."
            _emit()
            continue

        remaining = len(profiles) - (idx + 1)
        if approve_event is not None:
            snapshot.state = "waiting_for_email_approval"
            snapshot.summary = (
                f"Form 1/{len(profiles)} ({profile.name}) filled & verified. "
                "Waiting for you to click 'Approve & Submit Both Forms' in Gmail (or Dashboard)."
            )
        else:
            if remaining > 0:
                next_name = profiles[idx + 1].name
                snapshot.summary = (
                    f"Form {idx + 1}/{len(profiles)} ({profile.name}) filled & verified. "
                    f"Attach Geo Tag Photo in Chrome and click Submit — {next_name} will open automatically right after."
                )
            else:
                snapshot.summary = (
                    f"Form {idx + 1}/{len(profiles)} ({profile.name}) filled & verified. "
                    "Attach Geo Tag Photo in Chrome and click Submit to finish."
                )
            snapshot.state = "waiting_for_submit"
        _emit()

        if initial_ready_event and not initial_ready_event.is_set():
            initial_ready_event.set()

        # Poll non-destructively until Gmail approval triggers submit, user submits in Chrome, or cancels.
        last_imap_poll = 0.0
        while True:
            if cancel_event and cancel_event.is_set():
                snapshot.state = "cancelled"
                snapshot.summary = "Watch stopped. Any filled form in Chrome remains open."
                _emit()
                return snapshot

            if approve_event is not None and not approve_event.is_set() and imap_check_fn is not None:
                now_mono = asyncio.get_event_loop().time()
                if now_mono - last_imap_poll >= 4.0:
                    last_imap_poll = now_mono
                    approver = await asyncio.to_thread(imap_check_fn)
                    if approver:
                        approve_event.set()
                        snapshot.summary = (
                            f"Mobile email approval received from {approver}! "
                            f"Submitting Form {idx + 1}/{len(profiles)} ({profile.name})..."
                        )
                        _emit()

            if approve_event is not None and approve_event.is_set():
                snapshot.state = "submitting"
                snapshot.summary = f"Gmail Submit clicked! Submitting Form {idx + 1}/{len(profiles)} ({profile.name})..."
                _emit()
                ok_sub = await submit_form_page(active_page)
                if not ok_sub:
                    snapshot.state = "error"
                    snapshot.summary = f"Clicked Submit on {profile.name}, but confirmation was not detected. Check Chrome."
                    _emit()
                    return snapshot
                snapshot.results[idx].status = "submitted"
                snapshot.results[idx].submitted = True
                snapshot.results[idx].page_url = active_page.url
                snapshot.results[idx].message = "Submitted automatically after Gmail approval."
                _emit()
                break

            if advance_event and advance_event.is_set():
                advance_event.clear()
                snapshot.results[idx].status = "submitted"
                snapshot.results[idx].submitted = True
                snapshot.results[idx].message = "Advanced manually to next intern."
                break

            if active_page.is_closed():
                snapshot.state = "cancelled"
                snapshot.summary = f"Form tab for {profile.name} was closed before submission."
                _emit()
                return snapshot

            if await is_form_submitted(active_page):
                snapshot.results[idx].status = "submitted"
                snapshot.results[idx].submitted = True
                snapshot.results[idx].page_url = active_page.url
                snapshot.results[idx].message = "Submitted in Chrome."
                _emit()
                break

            await asyncio.sleep(poll_interval_s)

    snapshot.state = "completed"
    snapshot.active_index = len(profiles) - 1
    snapshot.summary = f"All {len(profiles)} attendance forms submitted cleanly!"
    _emit()
    return snapshot


class AttendanceRunManager:
    """Manages an active sequential attendance run for the web dashboard and API."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[RunStateSnapshot] | None = None
        self._advance_event: asyncio.Event | None = None
        self._cancel_event: asyncio.Event | None = None
        self._approve_event: asyncio.Event | None = None
        self._approval_token: str | None = None
        self._status_read_token: str | None = None
        self._snapshot = RunStateSnapshot()

    def get_snapshot(self) -> RunStateSnapshot:
        """Return a deep copy of the current run state snapshot."""
        return self._snapshot.model_copy(deep=True)

    def is_valid_status_token(self, token: str) -> bool:
        """Return True if token belongs to the current approval run (pre- or post-redemption)."""
        cleaned = (token or "").strip()
        if not cleaned or not self._status_read_token:
            return False
        return secrets.compare_digest(cleaned, self._status_read_token)

    async def cancel(self) -> RunStateSnapshot:
        """Cancel any active background watch without closing the user's Chrome browser."""
        self._approval_token = None
        self._status_read_token = None
        if self._cancel_event:
            self._cancel_event.set()
        if self._task and not self._task.done():
            try:
                await asyncio.wait_for(self._task, timeout=5.0)
            except asyncio.TimeoutError:
                self._task.cancel()
            except Exception:
                pass
        return self.get_snapshot()

    async def advance_next(self) -> RunStateSnapshot:
        """Manually advance a waiting sequential run to the next intern."""
        if self._advance_event:
            self._advance_event.set()
        await asyncio.sleep(0.15)
        return self.get_snapshot()

    async def approve_with_token(self, token: str) -> RunStateSnapshot:
        """Verify the one-time approval token and trigger automated submission of queued forms."""
        if not self._approval_token or not token or not secrets.compare_digest(token, self._approval_token):
            raise ValueError("Invalid or expired approval token.")
        if self._task is None or self._task.done():
            raise ValueError("No active run is waiting for email approval.")
        self._approval_token = None
        if self._approve_event:
            self._approve_event.set()
        await asyncio.sleep(0.25)
        return self.get_snapshot()

    async def start_sequential(
        self,
        config: AppConfig,
        profiles: list[PersonProfile],
        date_value: str,
        browser_mode: BrowserMode,
        layout: WindowLayout,
        on_state_change: Callable[[RunStateSnapshot], None] | None = None,
        require_email_approval: bool = False,
        base_url: str = "http://127.0.0.1:8765",
    ) -> RunStateSnapshot:
        """Start sequential Form 1 -> Submit -> Form 2 automation and return once Form 1 is ready."""
        async with self._lock:
            await self.cancel()

            if not profiles:
                self._snapshot = RunStateSnapshot(
                    state="error",
                    summary="No intern profiles are enabled to fill.",
                )
                return self.get_snapshot()

            self._advance_event = asyncio.Event()
            self._cancel_event = asyncio.Event()
            self._approve_event = asyncio.Event() if require_email_approval else None
            self._approval_token = secrets.token_urlsafe(24) if require_email_approval else None
            self._status_read_token = self._approval_token
            approval_url = (
                f"{base_url.rstrip('/')}/approve?token={self._approval_token}"
                if self._approval_token
                else ""
            )
            initial_ready = asyncio.Event()
            self._snapshot = RunStateSnapshot(
                run_id=uuid.uuid4().hex[:10],
                state="starting",
                active_index=0,
                total_profiles=len(profiles),
                mode_used=browser_mode,
                layout_used=layout,
                workflow_used="sequential",
                date_used=date_value,
                approval_url=approval_url,
                summary="Connecting to Chrome (if prompted in Chrome, click 'Allow remote debugging')...",
            )

            token_for_run = self._approval_token

            def _poll_imap() -> str | None:
                if not token_for_run or self._approval_token != token_for_run:
                    return None
                approver = poll_imap_for_approval(config, token_for_run)
                if approver:
                    self._approval_token = None
                return approver

            def _update_snapshot(new_snap: RunStateSnapshot) -> None:
                self._snapshot = new_snap
                if on_state_change:
                    on_state_change(new_snap)

            async def _runner() -> RunStateSnapshot:
                mode_label = browser_mode
                async with async_playwright() as pw:
                    try:
                        browser, mode_label = await _connect_browser_with_fallback(
                            pw, browser_mode, config.chrome_path
                        )
                    except Exception as exc:
                        self._snapshot = RunStateSnapshot(
                            state="error",
                            mode_used=browser_mode,
                            layout_used=layout,
                            workflow_used="sequential",
                            date_used=date_value,
                            summary=str(exc),
                        )
                        if not initial_ready.is_set():
                            initial_ready.set()
                        return self._snapshot

                    try:
                        context = browser.contexts[0] if browser.contexts else await browser.new_context()
                        return await run_sequential_in_context(
                            context=context,
                            profiles=profiles,
                            form_url=config.form_url,
                            date_value=date_value,
                            on_update=_update_snapshot,
                            advance_event=self._advance_event,
                            cancel_event=self._cancel_event,
                            approve_event=self._approve_event,
                            approval_url=approval_url,
                            imap_check_fn=_poll_imap if token_for_run else None,
                            mode_label=mode_label,
                            layout=layout,
                            initial_ready_event=initial_ready,
                        )
                    except Exception as exc:
                        self._snapshot = RunStateSnapshot(
                            state="error",
                            mode_used=mode_label,
                            layout_used=layout,
                            workflow_used="sequential",
                            date_used=date_value,
                            summary=str(exc),
                        )
                        if not initial_ready.is_set():
                            initial_ready.set()
                        return self._snapshot
                    finally:
                        # Disconnects CDP cleanly without closing open Chrome windows/tabs.
                        await browser.close()

            self._task = asyncio.create_task(_runner())
            try:
                await asyncio.wait_for(initial_ready.wait(), timeout=45.0)
            except asyncio.TimeoutError:
                pass
            return self.get_snapshot()


async def run_attendance_fill(
    config: AppConfig,
    profiles: list[PersonProfile],
    date_value: str,
    browser_mode: BrowserMode,
    layout: WindowLayout,
    workflow_mode: WorkflowMode | None = None,
    wait_for_submissions: bool = False,
    on_state_change: Callable[[RunStateSnapshot], None] | None = None,
) -> RunResponse:
    """Open and fill attendance forms using the selected workflow mode, never clicking Submit."""
    if not profiles:
        return RunResponse(
            ok=False,
            mode_used="none",
            layout_used=layout,
            workflow_used=workflow_mode or config.workflow_mode,
            date_used=date_value,
            summary="No intern profiles are enabled to fill.",
            results=[],
        )

    effective_workflow = workflow_mode or config.workflow_mode

    if effective_workflow == "simultaneous_profiles":
        return await _run_simultaneous_isolated_profiles(config, profiles, date_value, layout)

    async with async_playwright() as pw:
        try:
            browser, mode_label = await _connect_browser_with_fallback(
                pw, browser_mode, config.chrome_path
            )
        except Exception as exc:
            return RunResponse(
                ok=False,
                mode_used=browser_mode,
                layout_used=layout,
                workflow_used=effective_workflow,
                date_used=date_value,
                summary=str(exc),
                results=[],
            )
        try:
            context = browser.contexts[0] if browser.contexts else await browser.new_context()

            if effective_workflow == "sequential":
                if wait_for_submissions:
                    def _cli_progress(snap: RunStateSnapshot) -> None:
                        if snap.state == "waiting_for_submit":
                            print(f"\n[{snap.active_index + 1}/{snap.total_profiles} READY] {snap.summary}", flush=True)
                        elif snap.state == "completed":
                            print(f"\n[DONE] {snap.summary}", flush=True)
                        if on_state_change:
                            on_state_change(snap)

                    snap = await run_sequential_in_context(
                        context=context,
                        profiles=profiles,
                        form_url=config.form_url,
                        date_value=date_value,
                        on_update=_cli_progress,
                        mode_label=mode_label,
                        layout=layout,
                    )
                    return RunResponse(
                        ok=snap.state == "completed",
                        mode_used=snap.mode_used,
                        layout_used=layout,
                        workflow_used="sequential",
                        date_used=date_value,
                        summary=snap.summary,
                        results=snap.results,
                    )

                # Non-blocking single step (fills only the first requested profile in clean tab).
                await cleanup_stale_form_tabs(context, config.form_url)
                page = await context.new_page()
                res = await fill_single_form_page(page, profiles[0], date_value, config.form_url)
                return RunResponse(
                    ok=res.status == "filled",
                    mode_used=mode_label,
                    layout_used=layout,
                    workflow_used="sequential",
                    date_used=date_value,
                    summary=res.message,
                    results=[res],
                )

            # Legacy simultaneous_shared mode
            pages = await _open_target_pages(browser, context, config.form_url, len(profiles), layout)
            results: list[FormFillResult] = []
            for idx, (page, profile) in enumerate(zip(pages, profiles)):
                res = await fill_single_form_page(
                    page,
                    profile,
                    date_value,
                    config.form_url,
                    already_navigated=True,
                    settle_ms=600 if idx > 0 else 400,
                )
                results.append(res)

            needs_login = any(r.status == "needs_login" for r in results)
            all_filled = all(r.status == "filled" for r in results)

            if needs_login:
                summary = (
                    "Chrome opened, but Google Sign-In is required in this profile. "
                    "Sign in once inside Chrome, then run again."
                )
            elif all_filled:
                summary = (
                    f"Opened and verified {len(results)} form(s) ({mode_label}). "
                    "Note: two simultaneous tabs on one Google account can trigger Google Forms draft conflicts; "
                    "use Sequential mode if Google asks to update progress."
                )
            else:
                summary = "Completed with warnings/errors on one or more forms. Check per-form details."

            return RunResponse(
                ok=all_filled,
                mode_used=mode_label,
                layout_used=layout,
                workflow_used="simultaneous_shared",
                date_used=date_value,
                summary=summary,
                results=results,
            )
        finally:
            await browser.close()


if __name__ == "__main__":
    from cli import main

    raise SystemExit(main())
