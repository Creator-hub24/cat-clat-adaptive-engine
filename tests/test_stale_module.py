"""Regression: after a redeploy Streamlit can keep an OLD `bank` module in memory while app.py is new, so
`qbank.verification_badge` raised AttributeError as soon as any question was shown (live app, Dec 2026)."""
import importlib
import inspect
import pathlib

import bank
import engine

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


def test_submit_survives_a_stale_engine_module(monkeypatch):
    """The second live error: the old engine.update_level(state, correct, slow) took no difficulty / irt_b, so
    pressing Submit raised TypeError. The guard in app.py must reload engine before it is used."""
    from streamlit.testing.v1 import AppTest
    monkeypatch.delenv("EXAM_FAMILY", raising=False)
    real = engine.update_level

    def old_update_level(state, correct, slow):                       # the pre-rating signature
        return real(state, correct, slow)

    monkeypatch.setattr(engine, "update_level", old_update_level)
    assert not {"difficulty", "irt_b"} <= set(inspect.signature(engine.update_level).parameters)
    reloads = []
    real_reload = importlib.reload
    monkeypatch.setattr(importlib, "reload", lambda m: (reloads.append(m.__name__), real_reload(m))[1])
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert "engine" in reloads                                       # the guard reloaded the stale module
    assert {"difficulty", "irt_b"} <= set(inspect.signature(engine.update_level).parameters)
    next(b for b in at.button if b.label == "Daily micro-challenge").click().run()
    q = at.session_state["current"]
    radio = next(r for r in at.radio if r.label == "Your answer")
    radio.set_value(next(o for o in radio.options if o.startswith(q["correct_answer"] + ")"))).run()
    next(b for b in at.button if b.label == "Submit").click().run()
    assert not at.exception, [e.value for e in at.exception]         # no TypeError on Submit
    assert at.session_state["answered"] and len(at.session_state["attempts"]) == 1


def test_fresh_modules_are_not_reloaded(monkeypatch):
    from streamlit.testing.v1 import AppTest
    monkeypatch.delenv("EXAM_FAMILY", raising=False)
    reloads = []
    real_reload = importlib.reload
    monkeypatch.setattr(importlib, "reload", lambda m: (reloads.append(m.__name__), real_reload(m))[1])
    AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()
    assert reloads == []
