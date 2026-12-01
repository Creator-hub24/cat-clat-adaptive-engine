"""Tests for the Dec 2026 review fixes: free cap tied to the account, several pending payment links,
and payment records kept after "Delete my data" so the launch offer can't be claimed twice."""
import datetime as dt
import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import guard  # noqa: E402
import payments  # noqa: E402
import store  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


class FakeHttp:
    """Razorpay payment_links lookup by reference_id."""
    def __init__(self, links_by_ref):
        self.links_by_ref = links_by_ref

    def get(self, url, params=None, **kw):
        r = MagicMock()
        r.json.return_value = {"payment_links": self.links_by_ref.get(params["reference_id"], [])}
        return r


def paid(ref, plan, family="mgmt_law"):
    amt = payments.PLANS[plan][0]
    return [{"reference_id": ref, "status": "paid", "amount": amt, "amount_paid": amt, "currency": "INR",
             "notes": {"plan": plan, "exam_family": family}}]


# ---------------------------------------------------------------- pending refs
def test_pending_ref_list_helpers():
    v = None
    for r in ["r1", "r2", "r2", "r3"]:
        v = payments.add_pending_ref(v, r)
    assert payments.pending_refs(v) == ["r1", "r2", "r3"]
    assert payments.pending_refs("old-single-ref") == ["old-single-ref"]  # rows saved before this change
    for i in range(10):
        v = payments.add_pending_ref(v, f"x{i}")
    assert len(payments.pending_refs(v)) == payments.MAX_PENDING_REFS
    assert payments.drop_pending_ref("a,b", "a") == "b"
    assert payments.drop_pending_ref("a", "a") is None


def test_paying_an_older_link_is_still_found():
    # user clicked Buy twice (r1 then r2) and paid r1: verify must find r1
    http = FakeHttp({"r1": paid("r1", "monthly"), "r2": []})
    found = payments.paid_refs("k", "s", ["r1", "r2"], ["monthly", "quarterly"], http=http, exam_family="mgmt_law")
    assert found == [("r1", "monthly")]
    # the old single-ref check would only have looked at r2
    assert payments.paid_plan("k", "s", "r2", ["monthly", "quarterly"], http=http) is None


def test_extend_pro_drops_only_the_applied_ref():
    p = payments.extend_pro({"pending_payment_ref": "r1,r2"}, today=dt.date(2026, 12, 1), ref="r1")
    assert p["pending_payment_ref"] == "r2" and p["pro_until"] == "2026-12-31"
    p = payments.extend_pro({"pending_payment_ref": "r1"}, today=dt.date(2026, 12, 1))
    assert p["pending_payment_ref"] is None  # old behaviour without ref


# ---------------------------------------------------------------- launch offer after Delete my data
def test_delete_keeps_payment_record_and_blocks_second_launch():
    m, uid = store.MemoryStore("mgmt_law"), "u" * 64
    m.consume_payment("ref1", uid, "launch")
    m.save_profile(uid, payments.extend_pro({}, ref="ref1"))
    assert m.launch_claims() == 1
    m.delete_all(uid)
    prof, _ = m.load(uid)
    assert not prof.get("pro_until") and int(prof.get("pro_purchases") or 0) == 0  # progress/Pro are gone
    assert m.launch_claims() == 1          # seat count did not go back down
    assert m.paid_before(uid)              # ...and the user is no longer a first-time buyer
    assert payments.plans_for(prof, 0, paid_before=m.paid_before(uid)) == ["monthly", "quarterly"]
    assert "launch" not in payments.plans_payable(prof, paid_before=True)
    assert m.consume_payment("ref1", uid, "launch") is False  # the old ref can't be applied again


def test_paid_before_is_per_app():
    law, cuet = store.MemoryStore("mgmt_law"), store.MemoryStore("cuet")
    cuet.consumed = law.consumed
    law.consume_payment("p1", "u", "monthly")
    assert law.paid_before("u") and not cuet.paid_before("u")
    assert payments.plans_for({}, 0, paid_before=cuet.paid_before("u"))[0] == "launch"


def test_supabase_delete_skips_payments_and_paid_before_degrades():
    client = MagicMock()
    s = store.SupabaseStore(None, None, client=client)
    s.delete_all("u" * 64)
    tables = [c.args[0] for c in client.table.call_args_list]
    assert store.PAYMENTS_TABLE not in tables
    db = MagicMock()
    db.table.side_effect = Exception("relation consumed_payments does not exist")
    assert store.SupabaseStore("u", "k", client=db).paid_before("u") is False
    assert store.SupabaseStore("u", "k", client=db).load_free_usage("u") is None


# ---------------------------------------------------------------- free cap on the account
def test_free_usage_comes_from_the_stored_profile():
    m, uid = store.MemoryStore(), "u" * 64
    assert m.load_free_usage(uid) is None
    today = guard.ist_today()
    m.save_profile(uid, {"usage_day": today, "ai_used": 9})
    day, used = m.load_free_usage(uid)
    assert guard.free_used_today(day, used) == 9
    q, used, note = guard.serve_free(9, bank=lambda: {"id": "Q"}, fallback=lambda: None)
    assert q and used == 10
    q, used, note = guard.serve_free(used, bank=lambda: {"id": "Q2"}, fallback=lambda: None)
    assert q is None and note == guard.FREE_CAP_MESSAGE


def test_guest_cannot_practise_when_sign_in_and_storage_are_set_up(monkeypatch):
    from streamlit.testing.v1 import AppTest
    monkeypatch.delenv("EXAM_FAMILY", raising=False)
    monkeypatch.setattr(store, "SupabaseStore", lambda url, key, family="mgmt_law": store.MemoryStore(family))
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    at.secrets["SUPABASE_URL"] = "https://example.supabase.co"
    at.secrets["SUPABASE_SERVICE_KEY"] = "service-key"
    at.secrets["auth"] = {"redirect_uri": "http://localhost/oauth2callback", "cookie_secret": "x",
                          "client_id": "id", "client_secret": "secret",
                          "server_metadata_url": "https://accounts.google.com/.well-known/openid-configuration"}
    at.run()
    assert not at.exception
    next(b for b in at.button if b.label == "Next question").click().run()
    assert not at.exception
    assert any(guard.SIGN_IN_TO_PRACTISE_MESSAGE == w.value for w in at.warning)
    assert not any(r.label == "Your answer" for r in at.radio)  # no question was served
    next(b for b in at.button if b.label == "Daily micro-challenge").click().run()
    assert any(r.label == "Your answer" for r in at.radio)      # guests can still try the daily one
