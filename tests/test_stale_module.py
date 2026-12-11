"""Regression: after a redeploy Streamlit can keep an OLD `bank` module in memory while app.py is new, so
`qbank.verification_badge` raised AttributeError as soon as any question was shown (live app, Dec 2026)."""
import pathlib

import bank

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_practice_survives_a_stale_bank_module(monkeypatch):
    from streamlit.testing.v1 import AppTest
    monkeypatch.delenv("EXAM_FAMILY", raising=False)
    monkeypatch.delattr(bank, "verification_badge")      # what the pre-PR-25 bank module in memory looks like
    assert not hasattr(bank, "verification_badge")
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    at.run()
    next(b for b in at.button if b.label == "Daily micro-challenge").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert any(r.label == "Your answer" for r in at.radio)   # a question was shown
    assert any("Verified" in c.value for c in at.caption)    # with its badge
