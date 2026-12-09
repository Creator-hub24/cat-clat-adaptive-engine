"""Retry/exit-code logic of scripts/wake.py (no browser needed)."""
from scripts import wake


def _attempts(*results):
    it = iter(results)

    def attempt():
        r = next(it)
        if isinstance(r, Exception):
            raise r
        return r
    return attempt


def test_awake_first_try_passes_without_warning(capsys):
    assert wake.run(_attempts("awake"), sleep=lambda s: None) == 0
    assert "::warning" not in capsys.readouterr().out


def test_woken_app_passes_with_warning(capsys):
    assert wake.run(_attempts("woken"), sleep=lambda s: None) == 0
    assert "::warning" in capsys.readouterr().out


def test_retries_then_succeeds_and_waits_between_tries(capsys):
    waits = []
    assert wake.run(_attempts("down", TimeoutError("slow"), "woken"), sleep=waits.append) == 0
    assert waits == [wake.RETRY_WAIT_S] * 2
    out = capsys.readouterr().out
    assert "::warning" in out and "::error" not in out


def test_fails_only_after_all_tries(capsys):
    waits = []
    assert wake.run(_attempts("down", RuntimeError("x"), "down"), sleep=waits.append) == 1
    assert len(waits) == wake.TRIES - 1
    assert "::error" in capsys.readouterr().out


def test_workflow_no_longer_swallows_failures():
    import pathlib
    wf = (pathlib.Path(__file__).resolve().parents[1] / ".github/workflows/keep-awake.yml").read_text()
    assert "ignoring" not in wf and "|| echo" not in wf and "python scripts/wake.py" in wf
    assert "networkidle" not in (pathlib.Path(wake.__file__)).read_text().split('"""', 2)[2]
