"""Pro pricing: Rs 249 / month and Rs 599 / 3 months, with the launch offer line in the sidebar."""
import importlib
import pathlib

import payments
from streamlit.testing.v1 import AppTest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _text(at):
    parts = [x.value for x in at.sidebar.markdown] + [x.value for x in at.sidebar.subheader]
    return "\n".join(parts) + "\n" + "\n".join(b.label for b in at.button)


def test_prices_and_sidebar_offer(monkeypatch):
    monkeypatch.delenv("EXAM_FAMILY", raising=False)
    assert payments.PLANS["monthly"][:2] == (24900, 30) and payments.PLANS["quarterly"][:2] == (59900, 90)
    assert payments.PLANS["launch"][0] == 19900
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    text = _text(at)
    assert "Go Pro · ₹249/month or ₹599 for 3 months" in text
    assert "₹249/month (under ₹9/day) or ₹599 for 3 months, save ₹148 (under ₹200/month)!" in text
    assert "₹499" not in text and "₹999" not in text and "chhoot" not in text.lower()


def test_stale_payments_module_with_old_prices_is_reloaded(monkeypatch):
    monkeypatch.delenv("EXAM_FAMILY", raising=False)
    monkeypatch.setattr(payments, "PRO_PRICE_PAISE", 49900)
    monkeypatch.setattr(payments, "QUARTERLY_PRICE_PAISE", 99900)
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert "Go Pro · ₹249/month or ₹599 for 3 months" in _text(at)
    assert payments.PRO_PRICE_PAISE == 24900
