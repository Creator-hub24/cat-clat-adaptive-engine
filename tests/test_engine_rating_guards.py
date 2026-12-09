"""Review fixes on the rating model: non-finite input guards (A1) and off-level inflation limits (A2)."""
import json
import math

import pytest

import engine


def _no_nan(obj):
    # json.dumps(allow_nan=False) raises on NaN/inf, which is what Postgres jsonb would reject too
    json.dumps(obj, allow_nan=False)


# ---------- A1: item_b / _upgrade_state guards
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), "nan", "inf", "abc", True, [], {}])
def test_item_b_rejects_non_finite_or_garbage_and_uses_band_default(bad):
    for band, default in engine.BAND_B.items():
        assert engine.item_b(band, bad) == default


def test_item_b_clamps_to_range():
    assert engine.item_b("Easy", 99) == 3.0
    assert engine.item_b("Easy", -99) == -3.0
    assert engine.item_b("Easy", 1.5) == 1.5
    assert engine.item_b("Moderate", None) == 0.0


@pytest.mark.parametrize("bad_b", [float("nan"), float("inf"), float("-inf")])
def test_update_level_with_bad_irt_b_stays_finite_and_serializable(bad_b):
    st = engine.update_level(engine.new_topic_state("Moderate"), True, False, "Moderate", bad_b)
    assert math.isfinite(st["theta"])
    assert isinstance(engine.rating(st), int)
    _no_nan(st)


@pytest.mark.parametrize("bad_theta", [float("nan"), float("inf"), float("-inf"), "x", None, True])
def test_bad_stored_theta_resets_to_level_default(bad_theta):
    st = engine.update_level({"level": "Moderate", "theta": bad_theta, "n": 3}, True, False)
    assert math.isfinite(st["theta"])
    assert abs(st["theta"] - engine._theta_for_level("Moderate")) < 1.0
    assert isinstance(engine.rating({"level": "CAT-Level", "theta": bad_theta, "n": 3}), int)
    _no_nan(st)


@pytest.mark.parametrize("bad_n,expected", [(-5, 0), (-0.5, 0), (2.7, 2), ("4", 4), ("zz", 0),
                                            (float("nan"), 0), (float("inf"), 0), (None, 0)])
def test_bad_stored_n_is_clamped_to_non_negative_int(bad_n, expected):
    st = engine._upgrade_state({"level": "Easy", "theta": -1.0, "n": bad_n})
    assert st["n"] == expected and isinstance(st["n"], int)
    after = engine.update_level({"level": "Easy", "theta": -1.0, "n": bad_n}, True, False)
    assert after["n"] == expected + 1
    _no_nan(after)


def test_rating_does_not_crash_on_all_bad_state():
    bad = {"level": "Moderate", "theta": float("nan"), "n": -3}
    assert isinstance(engine.rating(bad), int)
    st = engine.update_level(bad, False, False, "Easy", float("nan"))
    assert st["n"] == 1 and math.isfinite(st["theta"])
    _no_nan(st)


# ---------- A2: off-level / Manual answers cannot inflate the rating
def _run(seq, start="Easy"):
    st = engine.new_topic_state(start)
    for correct, slow, band in seq:
        st = engine.update_level(st, correct, slow, band)
    return st


def test_manual_easy_farming_cannot_reach_cat_level():
    st = _run([(True, False, "Easy")] * 60)
    assert st["level"] != "CAT-Level"
    assert st["theta"] < engine.LEVEL_UP_AT["CAT-Level"]


def test_slow_correct_cat_items_from_easy_cannot_promote_to_cat_level():
    st = _run([(True, True, "CAT-Level")] * 40)
    assert st["level"] != "CAT-Level"
    assert st["theta"] < engine.LEVEL_UP_AT["CAT-Level"]


def test_fast_correct_cat_items_from_easy_still_cannot_jump_into_cat_level():
    assert _run([(True, False, "CAT-Level")] * 40)["level"] != "CAT-Level"


@pytest.mark.parametrize("start", ["Easy", "Moderate"])
@pytest.mark.parametrize("slow", [False, True])
def test_accepted_tradeoff_manual_cat_answers_alone_stop_at_top_of_moderate(start, slow):
    # Accepted trade-off: in Manual mode, correct CAT-Level answers alone stop just below the CAT entry
    # threshold (the top of Moderate). Reaching CAT-Level needs on-level (Moderate) answers.
    st = _run([(True, slow, "CAT-Level")] * 80, start)
    assert st["level"] == "Moderate"
    top = engine.LEVEL_UP_AT["CAT-Level"] - engine.OFF_LEVEL_EPS
    assert abs(st["theta"] - top) < 1e-3
    for _ in range(3):
        st = engine.update_level(st, True, False, "Moderate")   # on-level answers then promote
    assert st["level"] == "CAT-Level"


def test_saved_theta_is_clamped_to_theta_range():
    st = engine._upgrade_state({"level": "CAT-Level", "theta": 1e308, "n": 3})
    assert st["theta"] == engine.THETA_MAX
    assert isinstance(engine.rating({"level": "Easy", "theta": -1e308, "n": 1}), int)


def test_new_state_keeps_legacy_streak_keys_for_rollback():
    for st in (engine.new_topic_state("Moderate"),
               engine.update_level(None, True, False),
               engine.update_level({"level": "Easy", "run_correct": 1, "run_wrong": 1}, False, False, "Easy")):
        assert st["run_correct"] == 0 and st["run_wrong"] == 0
        _no_nan(st)


def test_correct_on_easier_item_never_raises_theta_above_its_band_ceiling():
    st = {"level": "Moderate", "theta": 0.1, "n": 5}
    after = engine.update_level(st, True, False, "Easy")
    assert after["theta"] == st["theta"]          # already above Easy ceiling: no raise
    # a wrong answer on an easier item still lowers it
    assert engine.update_level(st, False, False, "Easy")["theta"] < st["theta"]


def test_wrong_on_harder_item_cannot_push_below_band_floor():
    low = {"level": "Easy", "theta": -2.0, "n": 5}
    assert engine.update_level(low, False, False, "CAT-Level")["theta"] == low["theta"]
    near = {"level": "Moderate", "theta": 0.7, "n": 5}
    floor = engine.LEVEL_UP_AT["CAT-Level"] - engine.HYSTERESIS
    assert engine.update_level(near, False, False, "CAT-Level")["theta"] >= min(near["theta"], floor)


def test_on_level_answers_are_unrestricted_and_adaptive_climb_unchanged():
    assert _run([(True, False, "Easy")] * 2)["level"] == "Moderate"   # Easy served -> on-level
    st = _run([(True, False, "Easy"), (True, False, "Easy")])
    st = engine.update_level(st, True, False, "Moderate")             # on-level at Moderate
    st = engine.update_level(st, True, False, "Moderate")
    st = engine.update_level(st, True, False, "Moderate")
    assert st["level"] == "CAT-Level"


def test_results_always_json_serializable_over_random_mixed_runs():
    import random
    rnd = random.Random(7)
    st = None
    for _ in range(500):
        st = engine.update_level(st, rnd.random() < 0.6, rnd.random() < 0.3,
                                 rnd.choice(engine.DIFFICULTIES + [None]),
                                 rnd.choice([None, float("nan"), float("inf"), 5, -5, 0.3]))
        _no_nan(st)
    assert isinstance(engine.rating(st), int)
