"""Razorpay webhook (Supabase Edge Function) + the app changes that go with it."""
import hashlib
import hmac
import pathlib
import py_compile
import re
import shutil
import subprocess

import pytest

import store

ROOT = pathlib.Path(__file__).resolve().parents[1]
FN = ROOT / "supabase" / "functions" / "razorpay-webhook" / "index.ts"


@pytest.fixture(scope="module")
def src() -> str:
    assert FN.exists(), "supabase/functions/razorpay-webhook/index.ts is missing"
    return FN.read_text(encoding="utf-8")


def test_function_only_accepts_post_and_needs_all_env(src):
    assert 'req.method !== "POST"' in src and "405" in src
    for name in ("RAZORPAY_WEBHOOK_SECRET", "USER_ID_PEPPER", "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "EXAM_FAMILY"):
        assert f'Deno.env.get("{name}")' in src
    assert '|| "mgmt_law"' in src or 'DEFAULT_FAMILY = "mgmt_law"' in src
    assert "server_not_configured" in src and "500" in src


def test_function_verifies_razorpay_signature(src):
    assert "x-razorpay-signature" in src
    assert "crypto.subtle" in src and "SHA-256" in src and "timingSafeEqual" in src
    assert "401" in src and "invalid_signature" in src
    # the signature is checked before the body is parsed or any database call is made
    assert src.index("invalid_signature") < src.index("JSON.parse(raw)") < src.index('rest(supabaseUrl')


def test_function_maps_the_two_plan_amounts_to_days(src):
    assert re.search(r'24900:\s*\{\s*plan:\s*"monthly",\s*days:\s*30\s*\}', src)
    assert re.search(r'59900:\s*\{\s*plan:\s*"quarterly",\s*days:\s*90\s*\}', src)
    assert "19900" not in src                       # no Founding 500 amount
    assert 'payment.captured' in src and 'payment.status !== "captured"' in src and 'payment.currency !== "INR"' in src
    assert "unrecognized_amount" in src and "missing_email" in src


def test_function_hashes_email_like_the_app(src):
    assert 'payment.email || payment.notes?.email' in src and ".trim().toLowerCase()" in src
    assert "hmacSha256Hex(pepper, email)" in src and "USER_ID_PEPPER" in src
    # the same pseudonymous ID the Python store computes: HMAC-SHA256(pepper, lowercased email), hex
    assert store.user_id_hash(" Foo@Gmail.com ", "pep") == hmac.new(b"pep", b"foo@gmail.com", hashlib.sha256).hexdigest()


def test_function_deduplicates_through_consumed_payments(src):
    assert 'insert("consumed_payments"' in src
    assert "payment_ref: payment.id" in src and "user_id: uid" in src and "exam_family: family" in src
    assert "23505" in src and "409" in src and "duplicate: true" in src
    # consumed_payments is written before pro_entitlements/profiles are extended
    assert src.index('insert("consumed_payments"') < src.index('upsert(\n      "pro_entitlements"')


def test_function_uses_ist_date_and_extends_like_payments_extend_pro(src):
    assert "5.5 * 60 * 60 * 1000" in src and "istToday" in src
    assert "existingUntil > today ? existingUntil : today" in src       # max(today_ist, pro_until) + days
    assert "addDays(base, planInfo.days)" in src
    assert "existingPurchases + 1" in src


def test_function_writes_columns_that_exist_in_schema(src):
    schema = (ROOT / "supabase" / "schema.sql").read_text()
    for table, cols in {"profiles": ("user_id", "plan", "pro_until", "pro_purchases", "updated_at"),
                        "pro_entitlements": ("user_id", "exam_family", "pro_until", "pro_purchases", "updated_at"),
                        "consumed_payments": ("payment_ref", "user_id", "exam_family", "plan")}.items():
        block = re.search(r"create table if not exists public\.%s \((.*?)\n\);" % table, schema, re.S).group(1)
        for c in cols:
            assert re.search(r"^\s*%s\s" % c, block, re.M) or f"{table} add column if not exists {c}" in schema, (table, c)
    assert 'on_conflict=" + onConflict' in src and '"user_id,exam_family"' in src
    # profiles row is written before pro_entitlements (foreign key)
    assert src.index('"profiles",') < src.index('"pro_entitlements",')


@pytest.mark.skipif(shutil.which("deno") is None, reason="deno not installed")
def test_function_type_checks_with_deno():
    r = subprocess.run(["deno", "check", str(FN)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr


def test_app_py_compiles_and_has_no_founding_500():
    py_compile.compile(str(ROOT / "app.py"), doraise=True)
    app = (ROOT / "app.py").read_text(encoding="utf-8")
    for gone in ("Founding 500", "LAUNCH_SEATS", "LAUNCH_PRICE_PAISE", "launch_claims", "launch_open"):
        assert gone not in app
    # the stale-module guard also reloads an older payments module that still has the "launch" plan
    assert '"launch" in getattr(payments, "PLANS", {})' in app


def test_no_founding_500_left_in_code_or_docs():
    for name in ("payments.py", "store.py", "app.py", "README.md", "PRD.md", "TERMS.md", "PRIVACY.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "Founding 500" not in text and "LAUNCH_SEATS" not in text, name


def test_docs_describe_payment_page_webhook_setup():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    prd = (ROOT / "PRD.md").read_text(encoding="utf-8")
    for doc in (readme, prd):
        assert "razorpay-webhook" in doc and "RAZORPAY_PAYMENT_LINK" in doc and "₹249" in doc and "₹599" in doc
    for secret_name in ("RAZORPAY_WEBHOOK_SECRET", "USER_ID_PEPPER", "payment.captured"):
        assert secret_name in readme


# ---- the webhook can change Pro while a session is open: the app must not write the old value back
def test_load_pro_reads_only_pro_fields_and_merges_both_tables():
    m, uid = store.MemoryStore("mgmt_law"), "u" * 64
    assert m.load_pro(uid) == {"plan": "free", "pro_until": None, "pro_purchases": 0}
    m.profiles[uid] = store.clean_profile({"plan": "pro", "pro_until": "2027-01-01", "pro_purchases": 1})
    m.entitlements[(uid, "mgmt_law")] = {"pro_until": "2027-02-01", "pro_purchases": 2}
    assert m.load_pro(uid) == {"plan": "pro", "pro_until": "2027-02-01", "pro_purchases": 2}


def test_persist_does_not_wipe_a_payment_made_by_the_webhook(monkeypatch):
    from streamlit.testing.v1 import AppTest
    monkeypatch.delenv("EXAM_FAMILY", raising=False)
    monkeypatch.setenv("RAZORPAY_PAYMENT_LINK", "https://rzp.io/l/x")
    uid, db = "u" * 64, store.MemoryStore("mgmt_law")
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    at.session_state["uid"], at.session_state["db"] = uid, db
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    # webhook pays while this (stale, free) session is open
    db.profiles[uid] = store.clean_profile({"plan": "pro", "pro_until": "2999-01-01", "pro_purchases": 1})
    db.entitlements[(uid, "mgmt_law")] = {"user_id": uid, "exam_family": "mgmt_law", "pro_until": "2999-01-01",
                                          "pro_purchases": 1, "pending_payment_ref": None}
    next(b for b in at.button if b.label in ("Start", "Next question", "Daily micro-challenge")).click().run()
    assert not at.exception, [e.value for e in at.exception]
    q = at.session_state["current"]
    radio = next(r for r in at.radio if r.label == "Your answer")
    radio.set_value(next(o for o in radio.options if o.startswith(q["correct_answer"] + ")"))).run()
    next(b for b in at.button if b.label == "Submit").click().run()      # Submit calls persist()
    assert not at.exception, [e.value for e in at.exception]
    assert db.profiles[uid]["pro_until"] == "2999-01-01" and db.profiles[uid]["pro_purchases"] == 1
    assert db.entitlements[(uid, "mgmt_law")]["pro_until"] == "2999-01-01"
