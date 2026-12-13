"""UI polish after reviewer feedback: the internal LLM model name is not shown in the question
caption, and the top-right Fork / GitHub toolbar actions are hidden."""
import py_compile
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "app.py").read_text()


def test_config_sets_minimal_toolbar():
    cfg = ROOT / ".streamlit" / "config.toml"
    assert cfg.exists()
    assert tomllib.loads(cfg.read_text())["client"]["toolbarMode"] == "minimal"


def test_app_compiles():
    py_compile.compile(str(ROOT / "app.py"), doraise=True)


def test_toolbar_actions_hidden_by_css():
    assert "st.markdown(\"<style>[data-testid='stToolbarActions'] { display: none !important; }</style>\"" in APP
    # The header is not hidden, so the collapsed-sidebar toggle (>>) stays usable.
    assert "stHeader'] { display: none" not in APP and "stToolbar'] { display: none" not in APP


def test_question_caption_does_not_show_model_name():
    assert "model:" not in APP
    assert "q['model']}" not in APP
    assert 'st.caption(f"{badge} · Source: {src} · Target time: {lo}-{hi}s")' in APP


def test_rendered_app_has_toolbar_css(monkeypatch):
    sys.path.insert(0, str(ROOT))
    from streamlit.testing.v1 import AppTest
    for k in ("RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "RAZORPAY_PAYMENT_LINK"):
        monkeypatch.delenv(k, raising=False)
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()
    assert not at.exception
    assert any("stToolbarActions" in m.value for m in at.markdown)
    assert not any("model:" in c.value for c in at.caption)
