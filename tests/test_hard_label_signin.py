"""Display label 'Hard' for the default (mgmt_law) app, the mandatory sign-in gate, and guest mode without auth.
The stored value stays 'CAT-Level' everywhere (attempts, profiles.topic_levels, bank JSON, Supabase)."""
import json
import pathlib

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import engine
import families
import guard
import store

ROOT = pathlib.Path(__file__).resolve().parents[1]
AUTH = {"redirect_uri": "http://localhost/oauth2callback", "cookie_secret": "x", "client_id": "id",
        "client_secret": "secret",
        "server_metadata_url": "https://accounts.google.com/.well-known/openid-configuration"}


def _app(monkeypatch, family=None):
    st.cache_data.clear()      # the bank pool is cached per process; a previous family's pool must not leak in
    if family:
        monkeypatch.setenv("EXAM_FAMILY", family)
    else:
        monkeypatch.delenv("EXAM_FAMILY", raising=False)
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def _header(at):
    """The bold question header line (topic · difficulty · concept)."""
    return next(m.value for m in at.main.markdown if m.value.startswith("**") and " · " in m.value)


def _manual(at, label):
    next(r for r in at.radio if r.label == "Difficulty mode").set_value("Manual").run()
    at.select_slider[0].set_value(label).run()
    assert not at.exception, [e.value for e in at.exception]


def _answer(at, right: bool):
    next(b for b in at.button if b.label in ("Start", "Next question")).click().run()
    assert not at.exception, [e.value for e in at.exception]
    q = at.session_state["current"]
    keys = list(q["options"])
    pick = q["correct_answer"] if right else next(k for k in keys if k != q["correct_answer"])
    radio = next(r for r in at.radio if r.label == "Your answer")
    radio.set_value(next(o for o in radio.options if o.startswith(pick + ")"))).run()
    next(b for b in at.button if b.label == "Submit").click().run()
    assert not at.exception, [e.value for e in at.exception]
    return q


# ---------------------------------------------------------------- config
def test_label_config():
    assert families.FAMILIES["mgmt_law"]["level_labels"] == {"CAT-Level": "Hard"}
    for k, f in families.FAMILIES.items():
        if k != "mgmt_law":
            assert f["level_labels"] == {"CAT-Level": "Exam-Level"}, k


# ---------------------------------------------------------------- mgmt_law shows Hard everywhere
def test_mgmt_law_shows_hard_and_stores_cat_level(monkeypatch):
    at = _app(monkeypatch)
    _manual(at, "Hard")
    assert at.select_slider[0].options == ["Easy", "Moderate", "Hard"]
    assert at.select_slider[0].value == "CAT-Level"           # the widget value is the raw band
    q = _answer(at, right=False)
    assert q["difficulty"] == "CAT-Level"                      # the bank item keeps its raw band
    assert [a["difficulty"] for a in at.session_state["attempts"]] == ["CAT-Level"]   # stored raw
    assert at.session_state["error_log"][q["id"]]["question"]["difficulty"] == "CAT-Level"
    header = _header(at)
    assert "· Hard ·" in header and "CAT-Level" not in header   # question header
    # error log table
    rows = [df.value for df in at.dataframe]
    assert any("Difficulty" in d.columns and list(d["Difficulty"]) == ["Hard"] for d in rows)
    for d in rows:
        assert "CAT-Level" not in d.to_csv()
    # heatmap columns
    charts = at.get("plotly_chart")
    assert charts
    fig = json.loads(charts[0].proto.spec)
    assert "Hard" in fig["data"][0]["x"] and "CAT-Level" not in json.dumps(fig)


def test_mgmt_law_level_change_toast_and_sidebar_say_hard(monkeypatch):
    # force a level change on the next answer: the topic starts at Moderate and the update moves it to CAT-Level
    real = engine.update_level

    def bump(state, correct, slow, difficulty=None, irt_b=None):
        return dict(real(state, correct, slow, difficulty=difficulty, irt_b=irt_b), level="CAT-Level")

    at = _app(monkeypatch)
    monkeypatch.setattr(engine, "update_level", bump)
    _answer(at, right=True)
    at.run()
    assert at.session_state["level_change"].endswith("→ Hard")
    toasts = [t.value for t in at.toast]
    assert any("Adaptive level changed" in t and "Hard" in t and "CAT-Level" not in t for t in toasts)
    # the stored topic level is still the raw value, and the sidebar / level table show the label
    assert any(v["level"] == "CAT-Level" for v in at.session_state["topic_levels"].values())
    assert any("**Hard**" in i.value for i in at.sidebar.info)
    for d in (x.value for x in at.dataframe):
        if "Level" in d.columns:
            assert "Hard" in set(d["Level"]) and "CAT-Level" not in set(d["Level"])


# ---------------------------------------------------------------- other families keep Exam-Level
@pytest.mark.parametrize("family", ["cuet", "sarkari"])
def test_other_families_still_show_exam_level(monkeypatch, family):
    at = _app(monkeypatch, family)
    _manual(at, "Exam-Level")
    assert at.select_slider[0].options == ["Easy", "Moderate", "Exam-Level"]
    assert at.select_slider[0].value == "CAT-Level"
    q = _answer(at, right=False)
    expected = {"CAT-Level": "Exam-Level"}.get(q["difficulty"], q["difficulty"])
    header = _header(at)
    assert f"· {expected} ·" in header and "CAT-Level" not in header and "Hard" not in header
    assert [a["difficulty"] for a in at.session_state["attempts"]] == [q["difficulty"]]
    logs = [d.value for d in at.dataframe if "Difficulty" in d.value.columns]       # the error-log table
    if family == "cuet":
        assert logs and list(logs[0]["Difficulty"]) == ["Exam-Level"]
    for d in logs:
        assert "CAT-Level" not in d.to_csv() and "Hard" not in d.to_csv()


# ---------------------------------------------------------------- mandatory sign-in
def _signed_out(monkeypatch):
    monkeypatch.delenv("EXAM_FAMILY", raising=False)
    monkeypatch.setattr(store, "SupabaseStore", lambda url, key, family="mgmt_law": store.MemoryStore(family))
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    at.secrets["SUPABASE_URL"] = "https://example.supabase.co"
    at.secrets["SUPABASE_SERVICE_KEY"] = "service-key"
    at.secrets["auth"] = AUTH
    return at


def test_signed_out_users_only_see_the_sign_in_screen(monkeypatch):
    at = _signed_out(monkeypatch)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    fam = families.FAMILIES["mgmt_law"]
    assert [b.label for b in at.button] == ["Sign in with Google"]
    assert at.button[0].proto.type == "primary"
    assert fam["title"] in [t.value for t in at.title]
    md = [m.value for m in at.main.markdown]
    assert any("What it is:" in m and "CAT, CLAT, and IPMAT" in m for m in md)
    assert any("How it helps:" in m for m in md)
    assert any("How to use:" in m and "**Start**" in m for m in md)
    assert any("never your email" in c.value for c in at.caption)
    assert not at.sidebar.children or not list(at.sidebar.radio)
    assert not at.tabs and not at.radio and not at.select_slider and not at.selectbox
    assert not any(b.label in ("Next question", "Daily micro-challenge") for b in at.button)
    assert guard.SIGN_IN_TO_PRACTISE_MESSAGE not in [w.value for w in at.warning]
    assert "current" not in at.session_state and "attempts" not in at.session_state     # nothing after st.stop() ran


def test_signed_in_users_get_the_full_app(monkeypatch):
    at = _signed_out(monkeypatch)
    monkeypatch.setattr(st.user.__class__, "is_logged_in", property(lambda self: True), raising=False)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    labels = [b.label for b in at.button]
    assert "Start" in labels and "Daily micro-challenge" in labels and "Sign out" in labels
    assert "Sign in with Google" not in labels and at.tabs and at.sidebar.radio


def test_guest_mode_still_works_without_auth(monkeypatch):
    at = _app(monkeypatch)                                          # no secrets: auth not configured
    labels = [b.label for b in at.button]
    assert "Start" in labels and "Daily micro-challenge" in labels
    assert at.tabs and at.sidebar.radio
    assert any("Guest mode" in c.value for c in at.sidebar.caption)
    next(b for b in at.button if b.label == "Daily micro-challenge").click().run()
    assert any(r.label == "Your answer" for r in at.radio)
