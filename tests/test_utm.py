"""?utm_source= tracking: sanitising, anonymous landing visits, first-touch attribution, old-database fallback."""
import importlib
import pathlib
from unittest.mock import MagicMock

import streamlit as st
from streamlit.testing.v1 import AppTest

import store

ROOT = pathlib.Path(__file__).resolve().parents[1]
AUTH = {"redirect_uri": "http://localhost/oauth2callback", "cookie_secret": "x", "client_id": "id",
        "client_secret": "secret",
        "server_metadata_url": "https://accounts.google.com/.well-known/openid-configuration"}


# ---------------------------------------------------------------- clean_utm
def test_clean_utm_sanitises_values():
    out = store.clean_utm({"utm_source": "  WhatsApp ", "utm_medium": "Social Share!", "utm_campaign": "Launch_9PM-IST"})
    assert out == {"utm_source": "whatsapp", "utm_medium": "social_share", "utm_campaign": "launch_9pm-ist"}
    assert store.clean_utm({"utm_source": "a<script>alert(1)</script>b"}) == {"utm_source": "a_script_alert_1_script_b"}
    assert store.clean_utm({"utm_source": "x" * 200})["utm_source"] == "x" * 60


def test_clean_utm_needs_a_source_and_ignores_other_params():
    assert store.clean_utm({}) == {} and store.clean_utm(None) == {}
    assert store.clean_utm({"utm_medium": "social", "utm_campaign": "c"}) == {}      # no source: nothing logged
    assert store.clean_utm({"ref": "abc", "page": "2"}) == {}
    assert store.clean_utm({"utm_source": "   "}) == {} and store.clean_utm({"utm_source": "!!!"}) == {}
    assert store.clean_utm({"utm_source": "yt", "utm_medium": "", "other": "x"}) == {"utm_source": "yt"}


def test_clean_utm_takes_the_first_of_list_values():
    assert store.clean_utm({"utm_source": ["Telegram", "x"], "utm_medium": ("A", "B"), "utm_campaign": []}) == {
        "utm_source": "telegram", "utm_medium": "a"}


# ---------------------------------------------------------------- stores
def test_memory_store_logs_visits_without_any_user_identifier():
    m = store.MemoryStore()
    assert m.log_utm_visit("mgmt_law", {"utm_source": "whatsapp"})
    assert m.utm_visits == [{"exam_family": "mgmt_law", "utm_source": "whatsapp", "utm_medium": None,
                             "utm_campaign": None}]


def test_supabase_log_utm_visit_row_and_failure():
    client = MagicMock()
    s = store.SupabaseStore(None, None, client=client)
    assert s.log_utm_visit("cuet", {"utm_source": "youtube", "utm_medium": "video", "utm_campaign": "d1"}) is True
    client.table.assert_called_with(store.UTM_TABLE)
    row = client.table.return_value.insert.call_args[0][0]
    assert row == {"exam_family": "cuet", "utm_source": "youtube", "utm_medium": "video", "utm_campaign": "d1"}
    assert not any("user" in k or "email" in k or "ip" == k for k in row)
    client.table.return_value.insert.return_value.execute.side_effect = Exception('relation "utm_visits" does not exist')
    assert s.log_utm_visit("cuet", {"utm_source": "youtube"}) is False              # table not created yet: no crash


def test_profile_save_falls_back_when_utm_columns_are_missing():
    assert set(store.UTM_FIELDS) <= set(store.OPTIONAL_COLUMNS) and set(store.UTM_FIELDS) <= set(store.PROFILE_DEFAULTS)
    rows = []

    def upsert(row, *a, **k):
        rows.append(row)
        res = MagicMock()
        if "utm_source" in row:
            res.execute.side_effect = Exception("Could not find the 'utm_source' column of 'profiles' in the schema cache")
        return res

    client = MagicMock()
    client.table.return_value.upsert.side_effect = upsert
    s = store.SupabaseStore(None, None, client=client)
    s.save_profile("u" * 64, {"streak": 2, "utm_source": "whatsapp"})                # must not raise
    profile_rows = [r for r in rows if r.get("user_id") == "u" * 64 and "streak" in r]
    assert "utm_source" in profile_rows[0] and "utm_source" not in profile_rows[-1]
    assert profile_rows[-1]["streak"] == 2


# ---------------------------------------------------------------- app
def _app(monkeypatch, mem, logged_in=False, params=None, with_db=True):
    st.cache_data.clear()
    st.cache_resource.clear()   # get_store() caches the store per secrets: each test brings its own
    monkeypatch.delenv("EXAM_FAMILY", raising=False)
    monkeypatch.setattr(store, "SupabaseStore", lambda url, key, family="mgmt_law": mem)
    if logged_in:
        monkeypatch.setattr(st.user.__class__, "is_logged_in", property(lambda self: True), raising=False)
        monkeypatch.setattr(st.user.__class__, "email", property(lambda self: "student@example.com"), raising=False)
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    if with_db:
        at.secrets["SUPABASE_URL"] = "https://example.supabase.co"
        at.secrets["SUPABASE_SERVICE_KEY"] = "service-key"
    at.secrets["PEPPER"] = "pepper"
    at.secrets["auth"] = AUTH
    for k, v in (params or {}).items():
        at.query_params[k] = v
    return at


def test_landing_visit_is_logged_once_on_the_sign_in_screen(monkeypatch):
    mem = store.MemoryStore()
    at = _app(monkeypatch, mem, params={"utm_source": "WhatsApp", "utm_campaign": "Launch"})
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert [b.label for b in at.button] == ["Sign in with Google"]                  # still the sign-in gate
    assert mem.utm_visits == [{"exam_family": "mgmt_law", "utm_source": "whatsapp", "utm_medium": None,
                               "utm_campaign": "launch"}]
    at.run()
    at.run()                                                                         # reruns never double-log
    assert len(mem.utm_visits) == 1
    assert at.session_state["_utm"]["utm_source"] == "whatsapp"


def test_no_visit_without_utm_source(monkeypatch):
    mem = store.MemoryStore()
    for params in ({}, {"utm_medium": "social"}, {"page": "2"}):
        at = _app(monkeypatch, mem, params=params)
        at.run()
        assert not at.exception
    assert mem.utm_visits == []


def test_a_failing_database_never_breaks_the_page(monkeypatch):
    mem = store.MemoryStore()

    def boom(*a, **k):
        raise RuntimeError("db down")

    mem.log_utm_visit = boom
    at = _app(monkeypatch, mem, params={"utm_source": "yt"})
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert [b.label for b in at.button] == ["Sign in with Google"]


def test_first_touch_is_saved_for_a_new_profile(monkeypatch):
    mem = store.MemoryStore()
    at = _app(monkeypatch, mem, logged_in=True, params={"utm_source": "Telegram", "utm_medium": "group"})
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.session_state["utm_source"] == "telegram"
    saved = next(iter(mem.profiles.values()))
    assert (saved["utm_source"], saved["utm_medium"], saved["utm_campaign"]) == ("telegram", "group", None)
    assert len(mem.utm_visits) == 1


def test_first_touch_never_overwrites_an_existing_source(monkeypatch):
    mem = store.MemoryStore()
    first = _app(monkeypatch, mem, logged_in=True, params={"utm_source": "youtube", "utm_campaign": "day1"})
    first.run()
    uid = next(iter(mem.profiles))
    assert mem.profiles[uid]["utm_source"] == "youtube"
    again = _app(monkeypatch, mem, logged_in=True, params={"utm_source": "whatsapp", "utm_campaign": "later"})
    again.run()
    assert not again.exception, [e.value for e in again.exception]
    assert again.session_state["utm_source"] == "youtube"
    assert mem.profiles[uid]["utm_source"] == "youtube" and mem.profiles[uid]["utm_campaign"] == "day1"


def test_signed_in_without_utm_leaves_the_profile_untouched(monkeypatch):
    mem = store.MemoryStore()
    at = _app(monkeypatch, mem, logged_in=True)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert next(iter(mem.profiles.values()))["utm_source"] is None and mem.utm_visits == []


def test_stale_store_module_is_reloaded(monkeypatch):
    """An old store module in memory (no clean_utm) must be reloaded by app.py instead of raising AttributeError."""
    mem = store.MemoryStore()
    monkeypatch.delattr(store, "clean_utm")
    monkeypatch.delattr(store, "UTM_FIELDS")
    reloads = []
    real = importlib.reload
    monkeypatch.setattr(importlib, "reload", lambda m: (reloads.append(m.__name__), real(m))[1])
    at = _app(monkeypatch, mem, params={"utm_source": "wa"}, with_db=False)   # a reload would undo the fake store
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert "store" in reloads and hasattr(store, "clean_utm") and hasattr(store, "UTM_FIELDS")
