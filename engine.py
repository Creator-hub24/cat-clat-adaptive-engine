"""Pure, testable engine logic: adaptive difficulty, timing targets, spaced repetition,
answer parsing, sandboxed answer-key verification, daily-challenge rotation."""
from __future__ import annotations

import ast
import datetime as dt
import json
import math
import random
import re
import subprocess
import sys
from fractions import Fraction

DIFFICULTIES = ["Easy", "Moderate", "CAT-Level"]
REVIEW_INTERVALS = [3, 7, 15]  # questions answered before a mistake comes back
RC_TOPICS = {"CAT VARC RC", "CLAT RC", "CLAT Legal Reasoning", "CLAT Current Affairs & GK",
             "CUET English Reading Comprehension"}
# Topics whose facts must be grounded in a cited source (source_url + as_of). The LLM generator has no
# web access, so these are never auto/live generated: served only from the hand-verified seed bank.
NO_AI_GENERATION_TOPICS = {"CLAT Current Affairs & GK", "Sarkari General Awareness", "CUET General Knowledge"}
GROUNDED_KEYS = ("source_url", "as_of")
COMPUTABLE_TOPICS = {"CAT Quant", "CAT DILR", "IPMAT Quant", "Sarkari Quantitative Aptitude",
                     "CUET Quantitative Reasoning", "CUET General Mental Ability", "CUET Logical & Analytical Reasoning",
                     "CUET Maths Section A", "CUET Maths Section B1"}  # verify_code checked when given
QUANT_TOPICS = {"CAT Quant", "IPMAT Quant", "Sarkari Quantitative Aptitude",
                "CUET Quantitative Reasoning"}
# New AI items in these topics must carry verify_code (no code -> rejected and regenerated)
CODE_REQUIRED_TOPICS = QUANT_TOPICS | {"CAT DILR"}
# New AI items in these topics must also meet the uniqueness contract: verify_code assigns `answers`, the
# answer to the question in EVERY arrangement consistent with the givens (brute force). Accepted only when
# exactly one distinct value results and it matches the key. Enforced at generation time only, so existing
# bank items without `answers` keep being served.
UNIQUE_ANSWER_TOPICS = {"CAT DILR"}
REQUIRED_KEYS = {"question_text", "options", "correct_answer", "pedagogical_explanation",
                 "trap_type", "concept_tag"}

# --------------------------------------------------------------- adaptive difficulty
# Rating-based adaptivity (an Elo / 1-parameter IRT approximation, see PRD §9):
#   * each topic keeps an ability estimate `theta` on a logit scale;
#   * each item has a difficulty `b`: its calibrated `irt_b` when the bank has one, else its band's default;
#   * P(correct) = 1 / (1 + e^-(theta - b)); after an answer, theta += K * (score - P);
#   * score is 1 for right & on time, SLOW_CREDIT for right but too slow, 0 for wrong;
#   * K starts large (fast placement) and shrinks as answers accumulate (stable estimate);
#   * the served level is the band whose threshold theta has crossed, with a hysteresis margin so one
#     lucky or unlucky answer does not flip the level back and forth.
# Unlike the old "2 right up / 2 wrong down" rule, every answer in the topic counts (any band, including a
# manual override), a hard item answered right moves the estimate more than an easy one, and the level
# reflects the whole history rather than the last two answers.
BAND_B = {"Easy": -1.0, "Moderate": 0.0, "CAT-Level": 1.0}
LEVEL_UP_AT = {"Moderate": -0.35, "CAT-Level": 0.65}   # theta needed to enter the band from below
HYSTERESIS = 0.25                                       # drop a band only when theta < threshold - this
SLOW_CREDIT = 0.6
B_MIN, B_MAX = -3.0, 3.0                                # calibrated irt_b is clamped to this range
THETA_MIN, THETA_MAX = -4.0, 4.0                        # ability can never run off to infinity
K_START, K_MIN, K_HALF_LIFE = 0.9, 0.2, 8               # K = max(K_MIN, K_START / (1 + n / K_HALF_LIFE))
OFF_LEVEL_EPS = 0.001                                   # off-level answers stop this far below a band's entry
# Legacy streak keys of the old 2-up/2-down engine. Always saved as 0 alongside {level, theta, n} so that a
# rollback to the old engine.py (which does st["run_correct"] += 1) can still read new profiles.
LEGACY_KEYS = ("run_correct", "run_wrong")


def _theta_for_level(level: str) -> float:
    """Starting ability for a level: the middle of its band, so placement is neutral."""
    return {"Easy": -1.0, "Moderate": 0.15, "CAT-Level": 1.15}.get(level, -1.0)


def new_topic_state(level: str = "Easy") -> dict:
    return {"level": level, "theta": _theta_for_level(level), "n": 0, "run_correct": 0, "run_wrong": 0}


def p_correct(theta: float, b: float) -> float:
    return 1.0 / (1.0 + math.exp(-(theta - b)))


def item_b(difficulty: str, irt_b: float | None = None) -> float:
    """Calibrated difficulty if the item has a usable one (finite, clamped to [B_MIN, B_MAX]), else the
    band default."""
    if irt_b is not None and not isinstance(irt_b, bool):
        try:
            b = float(irt_b)
        except (TypeError, ValueError, OverflowError):
            b = None
        if b is not None and math.isfinite(b):
            return min(B_MAX, max(B_MIN, b))
    return BAND_B.get(difficulty, 0.0)


def level_for_theta(theta: float, current: str = "Easy") -> str:
    """Band for an ability, sticky by HYSTERESIS around each threshold."""
    i = DIFFICULTIES.index(current) if current in DIFFICULTIES else 0
    # climb while theta clears the next band's entry threshold
    while i + 1 < len(DIFFICULTIES) and theta >= LEVEL_UP_AT[DIFFICULTIES[i + 1]]:
        i += 1
    # fall while theta is clearly below the current band's entry threshold
    while i > 0 and theta < LEVEL_UP_AT[DIFFICULTIES[i]] - HYSTERESIS:
        i -= 1
    return DIFFICULTIES[i]


def _upgrade_state(state: dict | None) -> dict:
    """Accept old {level, run_correct, run_wrong} profiles saved before the rating model, and repair a
    corrupt saved state (NaN/inf/non-numeric theta, negative or non-numeric n)."""
    st = dict(state or new_topic_state())
    level = st.get("level") if st.get("level") in DIFFICULTIES else "Easy"
    st["level"] = level
    theta = st.get("theta")
    if isinstance(theta, bool) or not isinstance(theta, (int, float)) or not math.isfinite(theta):
        theta = _theta_for_level(level)
    st["theta"] = min(THETA_MAX, max(THETA_MIN, float(theta)))
    try:
        n = int(st.get("n") or 0)
    except (TypeError, ValueError, OverflowError):
        n = 0
    st["n"] = max(0, n)
    for key in LEGACY_KEYS:   # kept (as 0) for rollback safety; the rating model does not use streaks
        st[key] = 0
    return st


def _limit_off_level(old: float, new: float, level: str, item_band: str) -> float:
    """Design choice (A2): off-level answers may only move theta TOWARD the item's band, never past it.

    Without a limit, Manual mode or a fallback to another band lets a student farm the rating, e.g. 60
    fast-correct Easy answers drifted theta to CAT-Level, and 40 slow-correct CAT answers from Easy
    promoted too (the CAT band has no upper bound, so a "stay inside the item's band" cap never applies).
    Promotion into a band therefore needs on-level evidence (answers at the served level). Each rule is
    easy to explain and on-level adaptivity is untouched:
      * item EASIER than the served level: a correct answer cannot raise theta above that item's band
        ceiling (the entry threshold of the next band); wrong answers still lower it freely;
      * item HARDER than the served level: a correct answer cannot lift theta into that band (it stops
        OFF_LEVEL_EPS below the band's entry threshold), and a wrong answer cannot push theta below that
        band's floor (entry threshold minus HYSTERESIS), since failing a too-hard item says little;
      * item AT the served level: unrestricted (normal adaptive behaviour).
    Accepted trade-off: in Manual mode, correct CAT-Level answers alone stop at the top of Moderate;
    reaching CAT-Level needs Moderate answers in Adaptive mode.
    A limit never moves theta against the direction of the update, i.e. it only caps the change."""
    if item_band not in DIFFICULTIES or level not in DIFFICULTIES or item_band == level:
        return new
    item_i, level_i = DIFFICULTIES.index(item_band), DIFFICULTIES.index(level)
    if item_i < level_i:
        if new > old:
            ceiling = LEVEL_UP_AT[DIFFICULTIES[item_i + 1]] - OFF_LEVEL_EPS
            return min(new, max(old, ceiling))
        return new
    entry = LEVEL_UP_AT[item_band]
    if new > old:
        return min(new, max(old, entry - OFF_LEVEL_EPS))
    floor = entry - HYSTERESIS
    return max(new, min(old, floor))


def update_level(state: dict | None, correct: bool, slow: bool, difficulty: str | None = None,
                 irt_b: float | None = None) -> dict:
    """Update a topic's ability after one answer and return the new state (level, theta, n).

    `difficulty` is the band of the item answered (defaults to the topic's current level); `irt_b` is the
    item's calibrated difficulty when known.

    Off-level answers (an item from a band other than the topic's current level, e.g. Manual mode) only move
    the rating toward that item's band, never past it (see _limit_off_level): 60 fast-correct Easy answers
    never make a student CAT-Level, correct CAT-Level answers alone stop at the top of Moderate, and missing
    a CAT-Level question while practising above your level never drags you below that band's floor."""
    st = _upgrade_state(state)
    band = difficulty if difficulty in DIFFICULTIES else st["level"]
    b = item_b(band, irt_b)
    score = (SLOW_CREDIT if slow else 1.0) if correct else 0.0
    k = max(K_MIN, K_START / (1 + st["n"] / K_HALF_LIFE))
    old = st["theta"]
    new = old + k * (score - p_correct(old, b))
    new = _limit_off_level(old, new, st["level"], band)
    st["theta"] = round(min(THETA_MAX, max(THETA_MIN, new)), 4)
    st["n"] += 1
    st["level"] = level_for_theta(st["theta"], st["level"])
    return st


def rating(state: dict | None) -> int:
    """Display rating for a topic (1200 = Moderate-level ability)."""
    return int(round(1200 + 300 * _upgrade_state(state)["theta"]))


# --------------------------------------------------------------- timing
BASE_TARGET = {"Easy": (45, 60), "Moderate": (90, 120), "CAT-Level": (120, 180)}
READING_WPM = 250


def passage_words(text: str) -> int:
    """Words before the question stem (RC passages)."""
    body = text.split("\n\n")[0] if "\n\n" in text else text
    return len(body.split())


def target_seconds(topic: str, difficulty: str, question_text: str = "") -> tuple[int, int]:
    lo, hi = BASE_TARGET[difficulty]
    if topic in RC_TOPICS and question_text:
        read = round(passage_words(question_text) / READING_WPM * 60)
        lo, hi = lo + read, hi + read
    return lo, hi


def classify(correct: bool, seconds: float, target: tuple[int, int]) -> str:
    if not correct:
        return "Wrong"
    return "Right but too slow" if seconds > target[1] else "Right & on time"


# --------------------------------------------------------------- spaced repetition
def schedule_mistake(error_log: dict, q: dict, choice: str, n_answered: int) -> None:
    error_log[q["id"]] = {"question": q, "stage": 0, "your_answer": choice,
                          "due_at": n_answered + REVIEW_INTERVALS[0]}


def advance_review(error_log: dict, qid: str, n_answered: int) -> None:
    e = error_log.get(qid)
    if not e:
        return
    e["stage"] += 1
    if e["stage"] >= len(REVIEW_INTERVALS):
        del error_log[qid]
    else:
        e["due_at"] = n_answered + REVIEW_INTERVALS[e["stage"]]


# --------------------------------------------------------------- daily challenge
def daily_pick(bank: list[dict], day: dt.date, salt: int = 2026) -> dict:
    """Fixed shuffled order; one item per day -> no repeat for len(bank) days."""
    order = sorted(bank, key=lambda q: q["id"])
    random.Random(salt).shuffle(order)
    return order[day.toordinal() % len(order)]


# --------------------------------------------------------------- parsing
def parse_json_blob(text: str) -> dict:
    if not text:
        raise ValueError("Empty model response")
    cleaned = re.sub(r"```(?:json)?", "", text).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("No JSON object found")
    blob = cleaned[start:end + 1]
    try:
        return json.loads(blob)
    except json.JSONDecodeError:
        return json.loads(re.sub(r",\s*([}\]])", r"\1", blob))


def parse_question_json(text: str) -> dict:
    data = parse_json_blob(text)
    missing = REQUIRED_KEYS - data.keys()
    if missing:
        raise ValueError(f"Missing keys: {missing}")
    opts = data["options"]
    if isinstance(opts, list):
        opts = {chr(65 + i): re.sub(r"^\s*[A-D][\).:\-]\s*", "", str(o)) for i, o in enumerate(opts[:4])}
    opts = {str(k).strip().upper()[:1]: str(v) for k, v in opts.items()}
    if set(opts) != {"A", "B", "C", "D"}:
        raise ValueError("Options must be exactly A-D")
    ans = str(data["correct_answer"]).strip().upper()[:1]
    if ans not in opts:
        raise ValueError("correct_answer not in options")
    data["options"], data["correct_answer"] = opts, ans
    return data


# --------------------------------------------------------------- sandboxed verification
ALLOWED_IMPORTS = {"math", "itertools", "fractions"}
BANNED_NAMES = {"open", "exec", "eval", "compile", "__import__", "input", "globals", "locals",
                "vars", "getattr", "setattr", "delattr", "breakpoint", "help", "exit", "quit",
                "memoryview", "type", "object", "super", "dir"}


BANNED_ATTRS = {"format", "format_map"}  # "{0.__class__}".format(x) style attribute escapes


class UnsafeCode(ValueError):
    pass


def check_code(code: str) -> None:
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        raise UnsafeCode(f"syntax error: {e}") from e
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] not in ALLOWED_IMPORTS:
                    raise UnsafeCode(f"import not allowed: {a.name}")
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] not in ALLOWED_IMPORTS or node.level:
                raise UnsafeCode(f"import not allowed: {node.module}")
        elif isinstance(node, ast.Name) and node.id in BANNED_NAMES:
            raise UnsafeCode(f"name not allowed: {node.id}")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise UnsafeCode("dunder/private attribute access not allowed")
        elif isinstance(node, ast.Attribute) and node.attr in BANNED_ATTRS:
            raise UnsafeCode(f"attribute not allowed: {node.attr}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)) and (
                "__" in (node.value if isinstance(node.value, str) else node.value.decode("latin-1"))):
            raise UnsafeCode("string containing '__' not allowed")  # covers f-string literal parts too
        elif isinstance(node, (ast.Global, ast.Nonlocal, ast.AsyncFunctionDef, ast.Await)):
            raise UnsafeCode("construct not allowed")


_RUNNER = r'''
import sys, json, resource, builtins
resource.setrlimit(resource.RLIMIT_AS, (256 * 1024 * 1024,) * 2)
resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
resource.setrlimit(resource.RLIMIT_NOFILE, (16, 16))
resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
import math, itertools, fractions
code = sys.stdin.read()
allowed = {"math": math, "itertools": itertools, "fractions": fractions}
real_import = builtins.__import__
def guarded_import(name, *a, **k):
    if name.split(".")[0] not in allowed:
        raise ImportError(name)
    return real_import(name, *a, **k)
safe = {n: getattr(builtins, n) for n in (
    "abs all any bool dict divmod enumerate filter float frozenset int isinstance len list map max "
    "min pow range reversed round set sorted str sum tuple zip print next iter chr ord ValueError ZeroDivisionError "
    "StopIteration Exception").split()}
safe["__import__"] = guarded_import
g = {"__builtins__": safe}
exec(compile(code, "<verify>", "exec"), g)
def norm(v):
    if isinstance(v, fractions.Fraction):
        v = float(v)
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, (list, tuple, set, frozenset)):
        return [norm(x) for x in (sorted(v, key=repr) if isinstance(v, (set, frozenset)) else v)]
    return v
ans = norm(g.get("answer"))
out = {"answer": ans}
if "answers" in g:
    raw = g["answers"]
    if isinstance(raw, (list, tuple, set, frozenset)):
        distinct = {}
        for a in raw:
            a = norm(a)
            distinct.setdefault(json.dumps(a, sort_keys=True, default=str), a)
        out["answers"] = list(distinct.values())
    else:
        out["answers"] = None  # present but not a collection: contract not met
print(json.dumps(out, default=str))
'''


def run_verify_code(code: str, timeout: float = 3.0):
    """Run model/seed verify_code in a locked-down subprocess. The code must set `answer`."""
    return run_verify_code_full(code, timeout)["answer"]


def run_verify_code_full(code: str, timeout: float = 3.0) -> dict:
    """Like run_verify_code, but returns {"answer": ..., "answers": [...]} ("answers" only when the code
    assigns it: the distinct answers over every consistent arrangement; None if it is not a collection)."""
    check_code(code)
    try:
        p = subprocess.run([sys.executable, "-I", "-S", "-c", _RUNNER], input=code, text=True,
                           capture_output=True, timeout=timeout, env={})
    except subprocess.TimeoutExpired as e:
        raise TimeoutError("verify_code timed out") from e
    if p.returncode != 0:
        raise RuntimeError((p.stderr or "verify failed").strip().splitlines()[-1][:200])
    return json.loads(p.stdout.strip().splitlines()[-1])


def check_unique_answers(result: dict, options: dict, key: str) -> str | None:
    """Uniqueness contract (UNIQUE_ANSWER_TOPICS). None if met, else the reason it is not."""
    if "answers" not in result:
        return "verify_code does not assign `answers` (all consistent answers)"
    answers = result["answers"]
    if answers is None:
        return "`answers` must be a list or set of the answer in every consistent arrangement"
    if not answers:
        return "no arrangement satisfies the conditions (`answers` is empty)"
    if len(answers) != 1:
        return f"setup is not unique: {len(answers)} different answers fit ({answers[:4]!r})"
    if not answer_matches_key(answers[0], options, key):
        return f"the only consistent answer {answers[0]!r} does not match key {key}"
    if result.get("answer") is not None and not answer_matches_key(result["answer"], options, key):
        return f"`answer` {result['answer']!r} does not match key {key}"
    return None


def uses_answers_contract(code: str | None) -> bool:
    """True if verify_code assigns a name `answers` (static check, no execution)."""
    try:
        tree = ast.parse(code or "")
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        targets = (node.targets if isinstance(node, ast.Assign) else
                   [node.target] if isinstance(node, (ast.AugAssign, ast.AnnAssign)) else [])
        for t in targets:
            for n in ast.walk(t):
                if isinstance(n, ast.Name) and n.id == "answers":
                    return True
    return False


_NUM = re.compile(r"-?\d[\d,]*(?:\.\d+)?(?:\s*/\s*\d+)?")


def option_value(text: str):
    """First number in an option ('Rs 6,000' -> 6000, '3/4' -> 0.75); else stripped lowercase text."""
    m = _NUM.search(str(text))
    if not m:
        return str(text).strip().lower()
    tok = m.group().replace(",", "").replace(" ", "")
    return float(Fraction(tok)) if "/" in tok else float(tok)


def answer_matches_key(answer, options: dict, key: str, tol: float = 1e-6) -> bool:
    """True iff the computed answer matches the keyed option and no other option."""
    def same(a, b):
        if isinstance(b, float):
            try:
                return abs(float(a) - b) <= tol * max(1.0, abs(b))
            except (TypeError, ValueError):
                return False
        return str(a).strip().lower() == b
    if isinstance(answer, str) and answer.strip().upper() in options and len(answer.strip()) == 1:
        return answer.strip().upper() == key
    hits = [k for k, v in options.items() if same(answer, option_value(v))]
    return hits == [key]
