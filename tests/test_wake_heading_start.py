"""Sign-in screen heading matches scripts/wake.py's APP_MARKER, and the first-time Practice button says Start."""
import pathlib
import re

import streamlit as st
from streamlit.testing.v1 import AppTest

import families
import store
from scripts import wake

ROOT = pathlib.Path(__file__).resolve().parents[1]
AUTH = {"redirect_uri": "http://localhost/oauth2callback", "cookie_secret": "x", "client_id": "id",
        "client_secret": "secret",
        "server_metadata_url": "https://accounts.google.com/.well-known/openid-configuration"}


def _run(monkeypatch, family=None, auth=False):
    st.cache_data.clear()
    if family:
        monkeypatch.setenv("EXAM_FAMILY", family)
    else:
        monkeypatch.delenv("EXAM_FAMILY", raising=False)
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    if auth:
        monkeypatch.setattr(store, "SupabaseStore", lambda url, key, family="mgmt_law": store.MemoryStore(family))
        at.secrets["SUPABASE_URL"] = "https://example.supabase.co"
        at.secrets["SUPABASE_SERVICE_KEY"] = "service-key"
        at.secrets["auth"] = AUTH
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def _labels(at):
    return [b.label for b in at.button]


# ---------------------------------------------------------------- wake marker
def test_signed_out_screen_heading_matches_wake_marker(monkeypatch):
    at = _run(monkeypatch, auth=True)
    assert _labels(at) == ["Sign in with Google"]
    titles = [t.value for t in at.title]
    assert families.FAMILIES["mgmt_law"]["title"] in titles
    # wake.py looks the marker up as a heading name; Playwright's name match is a case-insensitive substring
    marker = re.compile(wake.APP_MARKER.pattern, re.I)
    assert any(marker.search(t) for t in titles), titles


def test_wake_marker_is_in_the_default_family_title():
    assert re.search(wake.APP_MARKER.pattern, families.FAMILIES["mgmt_law"]["title"], re.I)


# ---------------------------------------------------------------- Start button
def test_first_time_practice_says_start(monkeypatch):
    at = _run(monkeypatch)
    labels = _labels(at)
    assert "Start" in labels and "Next question" not in labels
    infos = [i.value for i in at.info]
    assert any("hit **Start**" in i for i in infos)
    assert not any("Next question" in i for i in infos)


def test_after_start_the_button_says_next_question(monkeypatch):
    at = _run(monkeypatch)
    next(b for b in at.button if b.label == "Start").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.session_state["current"] is not None                     # Start loaded the first question
    at.run()   # the label is decided before the click is handled, so the next run shows the new label
    assert any(r.label == "Your answer" for r in at.radio)
    labels = _labels(at)
    assert "Next question" in labels and "Start" not in labels


def test_signed_in_user_first_sees_start(monkeypatch):
    monkeypatch.setattr(st.user.__class__, "is_logged_in", property(lambda self: True), raising=False)
    at = _run(monkeypatch, auth=True)
    labels = _labels(at)
    assert "Start" in labels and "Next question" not in labels
    next(b for b in at.button if b.label == "Start").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.session_state["current"] is not None
    at.run()
    assert "Next question" in _labels(at)
