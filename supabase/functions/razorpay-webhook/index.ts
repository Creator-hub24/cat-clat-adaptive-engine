// Razorpay webhook -> Supabase: unlocks Pro automatically after a Razorpay Payment Page payment.
//
// Flow: the student pays on a Razorpay Payment Page (same Gmail as the app sign-in) -> Razorpay sends a
// "payment.captured" webhook here -> we verify the signature, hash the payer email exactly like the app does
// (HMAC-SHA256(lowercased email, pepper), see store.user_id_hash), record the payment once in
// consumed_payments, and extend pro_until in pro_entitlements (+ profiles for the default mgmt_law app).
// No email address is ever stored. Zero dependencies: only Deno/Web APIs and the Supabase REST API (PostgREST).
//
// Secrets: RAZORPAY_WEBHOOK_SECRET, USER_ID_PEPPER (= the app's PEPPER), optional EXAM_FAMILY (default "mgmt_law").
// SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are provided automatically by Supabase Edge Functions.
// Deploy with: supabase functions deploy razorpay-webhook --no-verify-jwt   (Razorpay sends no Supabase JWT)

const DEFAULT_FAMILY = "mgmt_law";
const IST_OFFSET_MS = 5.5 * 60 * 60 * 1000; // Asia/Kolkata is UTC+5:30 all year (no daylight saving)

// Exact paise amounts of the two active Pro plans (keep in sync with payments.PLANS in the app).
const PLANS: Record<number, { plan: string; days: number }> = {
  24900: { plan: "monthly", days: 30 },
  59900: { plan: "quarterly", days: 90 },
};

const enc = new TextEncoder();

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

function toHex(buf: ArrayBuffer): string {
  return Array.from(new Uint8Array(buf), (b) => b.toString(16).padStart(2, "0")).join("");
}

async function hmacSha256Hex(key: string, message: string): Promise<string> {
  const k = await crypto.subtle.importKey("raw", enc.encode(key), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return toHex(await crypto.subtle.sign("HMAC", k, enc.encode(message)));
}

// Constant-time string comparison (always walks the longer length).
function timingSafeEqual(a: string, b: string): boolean {
  const x = enc.encode(a), y = enc.encode(b);
  let diff = x.length ^ y.length;
  for (let i = 0; i < Math.max(x.length, y.length); i++) diff |= (x[i] ?? 0) ^ (y[i] ?? 0);
  return diff === 0;
}

// Today's date in India as YYYY-MM-DD (same IST day as the app).
function istToday(now: Date = new Date()): string {
  return new Date(now.getTime() + IST_OFFSET_MS).toISOString().slice(0, 10);
}

function addDays(isoDate: string, days: number): string {
  const d = new Date(isoDate.slice(0, 10) + "T00:00:00Z");
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

// Latest of two YYYY-MM-DD dates; either may be missing.
function laterDate(a?: string | null, b?: string | null): string | null {
  const x = a ? String(a).slice(0, 10) : null;
  const y = b ? String(b).slice(0, 10) : null;
  if (!x || !y) return x || y;
  return x >= y ? x : y;
}

class RestError extends Error {
  constructor(public status: number, public body: string) {
    super("Supabase REST " + status + ": " + body);
  }
  get isConflict(): boolean {
    return this.status === 409 || this.body.includes("23505");
  }
}

function rest(url: string, key: string) {
  const headers = { apikey: key, authorization: "Bearer " + key, "content-type": "application/json" };
  async function call(method: string, path: string, body?: unknown, prefer?: string): Promise<unknown> {
    const res = await fetch(url.replace(/\/+$/, "") + "/rest/v1/" + path, {
      method,
      headers: prefer ? { ...headers, prefer } : headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const text = await res.text();
    if (!res.ok) throw new RestError(res.status, text);
    return text ? JSON.parse(text) : null;
  }
  return {
    select: (path: string) => call("GET", path) as Promise<Record<string, unknown>[]>,
    insert: (table: string, row: unknown) => call("POST", table, row, "return=minimal"),
    upsert: (table: string, row: unknown, onConflict: string) =>
      call("POST", table + "?on_conflict=" + onConflict, row, "resolution=merge-duplicates,return=minimal"),
    insertIgnore: (table: string, row: unknown, onConflict: string) =>
      call("POST", table + "?on_conflict=" + onConflict, row, "resolution=ignore-duplicates,return=minimal"),
    remove: (path: string) => call("DELETE", path),
  };
}

export async function handler(req: Request): Promise<Response> {
  if (req.method !== "POST") return json({ ok: false, error: "method_not_allowed" }, 405);

  const webhookSecret = Deno.env.get("RAZORPAY_WEBHOOK_SECRET");
  const pepper = Deno.env.get("USER_ID_PEPPER");
  const supabaseUrl = Deno.env.get("SUPABASE_URL");
  const serviceKey = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
  const family = Deno.env.get("EXAM_FAMILY") || DEFAULT_FAMILY;
  if (!webhookSecret || !pepper || !supabaseUrl || !serviceKey) {
    return json({ ok: false, error: "server_not_configured" }, 500);
  }

  // 1) Authenticate: HMAC-SHA256 of the raw body, keyed with the webhook secret, must equal x-razorpay-signature.
  const raw = await req.text();
  const signature = req.headers.get("x-razorpay-signature");
  if (!signature) return json({ ok: false, error: "missing_signature" }, 401);
  if (!timingSafeEqual(await hmacSha256Hex(webhookSecret, raw), signature.trim().toLowerCase())) {
    return json({ ok: false, error: "invalid_signature" }, 401);
  }

  let event: Record<string, any>;
  try {
    event = JSON.parse(raw);
  } catch {
    return json({ ok: false, error: "invalid_json" }, 400);
  }

  // 2) Only a captured INR payment of a known plan amount unlocks Pro.
  if (event.event !== "payment.captured") return json({ ok: true, ignored: event.event ?? null });
  const payment = event.payload?.payment?.entity;
  if (!payment || payment.status !== "captured" || payment.currency !== "INR" || !payment.id) {
    return json({ ok: true, ignored: "not_a_captured_inr_payment" });
  }
  // Payments from app-created Payment Links carry notes.user_id and are verified by the app itself
  // ("I've paid, verify"); skipping them here prevents extending Pro twice for the same payment.
  if (payment.notes?.user_id) return json({ ok: true, ignored: "app_managed_payment_link" });

  const amount = Number(payment.amount);
  const planInfo = PLANS[amount];
  if (!planInfo) return json({ ok: true, ignored: "unrecognized_amount", amount });

  const email = String(payment.email || payment.notes?.email || "").trim().toLowerCase();
  if (!email) return json({ ok: true, ignored: "missing_email" });

  // 3) Same pseudonymous ID the app computes (store.user_id_hash). The email is not stored anywhere.
  const uid = await hmacSha256Hex(pepper, email);
  const db = rest(supabaseUrl, serviceKey);
  const q = (v: string) => encodeURIComponent(v);

  // 4) Insert-before-extend: consumed_payments.payment_ref is the primary key, so a replayed webhook
  //    (Razorpay retries) or a second delivery can never extend Pro twice.
  const consumed = { payment_ref: payment.id, user_id: uid, exam_family: family, plan: planInfo.plan };
  try {
    try {
      await db.insert("consumed_payments", consumed);
    } catch (e) {
      // Older database without consumed_payments.plan: record the ref without it (same fallback as store.py).
      if (e instanceof RestError && !e.isConflict && /plan/.test(e.body)) {
        const { plan: _plan, ...withoutPlan } = consumed;
        await db.insert("consumed_payments", withoutPlan);
      } else {
        throw e;
      }
    }
  } catch (e) {
    if (e instanceof RestError && e.isConflict) return json({ ok: true, duplicate: true });
    console.error("consumed_payments insert failed", e instanceof Error ? e.message : e);
    return json({ ok: false, error: "storage_error" }, 500); // nothing was recorded: Razorpay will retry
  }

  try {
    // 5) Current Pro state. mgmt_law keeps Pro on both pro_entitlements and profiles (store.apply_entitlement
    //    merges them: latest pro_until, highest purchase count); other apps use pro_entitlements only.
    const ents = await db.select(
      "pro_entitlements?select=pro_until,pro_purchases&user_id=eq." + q(uid) + "&exam_family=eq." + q(family),
    );
    const profs = await db.select("profiles?select=pro_until,pro_purchases&user_id=eq." + q(uid));
    const ent = ents[0] ?? {};
    const prof = profs[0] ?? {};
    const shared = family === DEFAULT_FAMILY;
    const existingUntil = shared
      ? laterDate(prof.pro_until as string | null, ent.pro_until as string | null)
      : ((ent.pro_until as string | null) ?? null);
    const existingPurchases = Math.max(
      Number(ent.pro_purchases || 0),
      shared ? Number(prof.pro_purchases || 0) : 0,
    );

    // 6) new pro_until = max(today in IST, current pro_until) + plan days (payments.extend_pro).
    const today = istToday();
    const base = existingUntil && existingUntil > today ? existingUntil : today;
    const proUntil = addDays(base, planInfo.days);
    const purchases = existingPurchases + 1;
    const now = new Date().toISOString();

    // 7) profiles first (pro_entitlements.user_id references it); creates the row if the student has not
    //    opened the app yet. Only the default app writes Pro columns on the shared profiles row.
    if (shared) {
      await db.upsert(
        "profiles",
        { user_id: uid, plan: "pro", pro_until: proUntil, pro_purchases: purchases, updated_at: now },
        "user_id",
      );
    } else {
      await db.insertIgnore("profiles", { user_id: uid }, "user_id");
    }
    await db.upsert(
      "pro_entitlements",
      { user_id: uid, exam_family: family, pro_until: proUntil, pro_purchases: purchases, updated_at: now },
      "user_id,exam_family",
    );
    return json({ ok: true, plan: planInfo.plan, days: planInfo.days, pro_until: proUntil });
  } catch (e) {
    console.error("pro update failed", e instanceof Error ? e.message : e);
    // Release the payment ref so Razorpay's retry can apply it (otherwise it would look like a duplicate).
    try {
      await db.remove("consumed_payments?payment_ref=eq." + q(payment.id));
    } catch (_) { /* best effort */ }
    return json({ ok: false, error: "storage_error" }, 500);
  }
}

Deno.serve(handler);
