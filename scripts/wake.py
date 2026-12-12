"""Keep the Streamlit Community Cloud app awake (run by .github/workflows/keep-awake.yml).

Opens APP_URL in headless Chromium. If Streamlit shows its sleep page, clicks the wake button (found by its
role and name), then waits for a stable app element: the app's title heading, searched in every frame because
Streamlit Cloud renders the app inside an iframe. It does not rely on "networkidle", which a Streamlit app
(always holding a websocket) may never reach.

Tries up to TRIES times with a wait in between. Exit codes / GitHub annotations:
  * app loads without a wake            -> exit 0
  * app loads only after a wake          -> exit 0 and a ::warning annotation
  * app still not loaded after all tries -> exit 1 and an ::error annotation (the job fails, GitHub emails)
"""
from __future__ import annotations

import os
import re
import sys
import time

TRIES = 3
RETRY_WAIT_S = 60
LOAD_TIMEOUT_MS = 90_000
WAKE_TIMEOUT_MS = 180_000
WAKE_BUTTON = re.compile(r"get this app back up", re.I)
APP_MARKER = re.compile(os.environ.get("APP_MARKER", r"AptiSetu Adapt|Adaptive Mock Test"), re.I)


def _app_loaded(page, timeout_ms: int) -> bool:
    """True once the app's title heading is visible in the page or any of its frames."""
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        for frame in page.frames:
            try:
                if frame.get_by_role("heading", name=APP_MARKER).first.is_visible():
                    return True
            except Exception:
                pass
        page.wait_for_timeout(2000)
    return False


def _wake_button(page):
    for frame in page.frames:
        try:
            btn = frame.get_by_role("button", name=WAKE_BUTTON)
            if btn.count() > 0:
                return btn.first
        except Exception:
            pass
    return None


def check_once(page, url: str) -> str:
    """One attempt. Returns "awake", "woken" or "down"."""
    page.goto(url, timeout=LOAD_TIMEOUT_MS)
    deadline = time.monotonic() + LOAD_TIMEOUT_MS / 1000
    while time.monotonic() < deadline:
        btn = _wake_button(page)
        if btn is not None:
            print("App was asleep: clicking the wake button")
            btn.click()
            return "woken" if _app_loaded(page, WAKE_TIMEOUT_MS) else "down"
        if _app_loaded(page, 5000):
            return "awake"
    return "down"


def run(attempt, tries: int = TRIES, wait_s: float = RETRY_WAIT_S, sleep=time.sleep) -> int:
    """Retry `attempt()` (returns "awake" | "woken" | "down", may raise) and return the exit code."""
    woke = False
    for i in range(1, tries + 1):
        try:
            result = attempt()
        except Exception as e:  # network error, timeout, browser crash: count as a failed try
            result = "down"
            print(f"Try {i}/{tries} failed: {type(e).__name__}: {str(e)[:200]}")
        if result == "woken":
            woke = True
        if result in ("awake", "woken"):
            if woke:
                print("::warning title=Streamlit app was asleep::The app loaded only after clicking the wake button.")
            else:
                print("App is awake")
            return 0
        print(f"Try {i}/{tries}: app did not load")
        if i < tries:
            sleep(wait_s)
    print(f"::error title=Streamlit app not loading::The app did not load after {tries} tries.")
    return 1


def main() -> int:
    from playwright.sync_api import sync_playwright

    url = os.environ["APP_URL"]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            def attempt():
                page = browser.new_page()
                try:
                    return check_once(page, url)
                finally:
                    page.close()
            return run(attempt)
        finally:
            browser.close()


if __name__ == "__main__":
    sys.exit(main())
