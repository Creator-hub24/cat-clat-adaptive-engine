"""Pro pricing: Rs 249 / month and Rs 599 / 3 months (no Founding 500). The sidebar shows pricing only once Pro
payments are configured; before that it shows just "Go Pro" and "Pro coming soon."."""
import importlib
import pathlib

import pytest
import payments
import store
from streamlit.testing.v1 import AppTest

ROOT = pathlib.Path(__file__).resolve().parents[1]
UID = "u" * 64
PAY_ENV = ("RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "RAZORPAY_PAYMENT_LINK")


def _text(at):
    parts = [x.value for x in at.sidebar.markdown] + [x.value for x in at.sidebar.subheader]
    parts += [x.value for x in at.sidebar.caption]
    return "\n".join(parts) + "\n" + "\n".join(b.label for b in at.button)


def _app(monkeypatch, env=None, db=None, uid=None):
    monkeypatch.delenv("EXAM_FAMILY", raising=False)
    for k in PAY_ENV:
        monkeypatch.delenv(k, raising=False)
    for k, v in (env or {}).items():
        monkeypatch.setenv(k, v)
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    if uid:
        at.session_state["uid"], at.session_state["db"] = uid, db
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def _no_founding(text):
    low = text.lower()
    assert "founding" not in low and "₹199" not in text and "chhoot" not in low
    assert "₹499" not in text and "₹999" not in text


def test_plans_are_only_monthly_and_quarterly():
    assert payments.PLANS["monthly"][:2] == (24900, 30) and payments.PLANS["quarterly"][:2] == (59900, 90)
    assert list(payments.PLANS) == ["monthly", "quarterly"]


def test_pro_not_live_shows_only_coming_soon(monkeypatch):
    at = _app(monkeypatch)
    text = _text(at)
    assert [x.value for x in at.sidebar.subheader if "Go Pro" in x.value] == ["Go Pro"]
    assert "Pro coming soon." in text
    for hidden in ("₹249", "₹599", "Launch offer", "auto-debit", "30 days", "90 days"):
        assert hidden not in text
    _no_founding(text)


def test_pro_configured_with_api_keys_shows_pricing_and_two_plans(monkeypatch):
    db = store.MemoryStore()
    at = _app(monkeypatch, {"RAZORPAY_KEY_ID": "rzp_test_x", "RAZORPAY_KEY_SECRET": "s"}, db, UID)
    text = _text(at)
    assert "Go Pro · ₹249/month or ₹599 for 3 months" in text
    assert "₹249/month (under ₹9/day) or ₹599 for 3 months, save ₹148 (under ₹200/month)!" in text
    assert "Each payment unlocks Pro for its plan's period (30 days, or 90 days" in text
    assert [b.key for b in at.sidebar.button if str(b.key).startswith("buy_")] == ["buy_monthly", "buy_quarterly"]
    _no_founding(text)


def test_pro_configured_but_signed_out_asks_to_sign_in(monkeypatch):
    at = _app(monkeypatch, {"RAZORPAY_KEY_ID": "rzp_test_x", "RAZORPAY_KEY_SECRET": "s"})
    text = _text(at)
    assert "Go Pro · ₹249/month or ₹599 for 3 months" in text and "Sign in to upgrade" in text
    assert not [b for b in at.sidebar.button if str(b.key).startswith("buy_")]


def test_payment_page_webhook_mode_shows_link_and_same_gmail_note(monkeypatch):
    link = "https://rzp.io/l/aptisetu-pro"
    at = _app(monkeypatch, {"RAZORPAY_PAYMENT_LINK": link}, store.MemoryStore(), UID)
    text = _text(at)
    assert "Go Pro · ₹249/month or ₹599 for 3 months" in text
    assert "Use the **same Gmail address** you signed in with — Pro unlocks automatically right after payment." in text
    assert any(b.proto.url == link and "Upgrade to Pro · ₹249/mo or ₹599/3 mo" in b.label for b in at.sidebar.get("link_button"))
    assert [b.key for b in at.sidebar.button if b.key == "refresh_pro_status"] == ["refresh_pro_status"]
    assert not [b for b in at.sidebar.button if str(b.key).startswith("buy_")]
    _no_founding(text)


def test_refresh_pro_status_unlocks_after_webhook_payment(monkeypatch):
    db = store.MemoryStore()
    at = _app(monkeypatch, {"RAZORPAY_PAYMENT_LINK": "https://rzp.io/l/x"}, db, UID)
    at.sidebar.button(key="refresh_pro_status").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("No Pro payment found yet" in i.value for i in at.sidebar.info)   # nothing paid yet
    # what the Razorpay webhook writes: profiles + pro_entitlements
    db.profiles[UID] = store.clean_profile({"plan": "pro", "pro_until": "2999-01-01", "pro_purchases": 1})
    db.entitlements[(UID, "mgmt_law")] = {"user_id": UID, "exam_family": "mgmt_law", "pro_until": "2999-01-01",
                                          "pro_purchases": 1, "pending_payment_ref": None}
    at.sidebar.button(key="refresh_pro_status").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.session_state["pro_until"] == "2999-01-01" and at.session_state["pro_purchases"] == 1
    assert any("Pro until 2999-01-01" in x.value for x in at.sidebar.success)
    assert not [b for b in at.sidebar.button if b.key == "refresh_pro_status"]


def test_stale_payments_module_with_old_prices_is_reloaded(monkeypatch):
    monkeypatch.setattr(payments, "PRO_PRICE_PAISE", 49900)
    monkeypatch.setattr(payments, "QUARTERLY_PRICE_PAISE", 99900)
    at = _app(monkeypatch, {"RAZORPAY_KEY_ID": "rzp_test_x", "RAZORPAY_KEY_SECRET": "s"}, store.MemoryStore(), UID)
    assert "Go Pro · ₹249/month or ₹599 for 3 months" in _text(at)
    assert payments.PRO_PRICE_PAISE == 24900


def test_stale_payments_module_with_launch_plan_is_reloaded(monkeypatch):
    """A payments module still in memory from before this change has 'launch' in PLANS (right prices otherwise)."""
    monkeypatch.setitem(payments.PLANS, "launch", (19900, 30, "Founding 500 offer - first month"))
    assert "launch" in payments.PLANS
    reloads = []
    real_reload = importlib.reload
    monkeypatch.setattr(importlib, "reload", lambda m: (reloads.append(m.__name__), real_reload(m))[1])
    at = _app(monkeypatch, {"RAZORPAY_KEY_ID": "rzp_test_x", "RAZORPAY_KEY_SECRET": "s"}, store.MemoryStore(), UID)
    assert "payments" in reloads
    assert "launch" not in payments.PLANS and payments.plans_for() == ["monthly", "quarterly"]
    _no_founding(_text(at))
