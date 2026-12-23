import os, math, time, uuid, threading, base64, requests
from fastapi import HTTPException, Request, UploadFile, File, Form

def register(m):
    app, col, now, log = m["app"], m["col"], m["now_ts"], m["log"]
    admins, After, Dup = m["ADMIN_IDS"], m["ReturnDocument"].AFTER, m["DuplicateKeyError"]
    SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "")

    def me():
        u = m["_verified_web_user"].get()
        if u is None: raise HTTPException(401, "Auth required")
        m["require_user"](u)
        return u

    def admin():
        u = me()
        if u not in admins: raise HTTPException(403, "Admin only")
        return u

    def tg(method, **kw):
        try:
            r = requests.post(f"https://api.telegram.org/bot{m['BOT_TOKEN']}/{method}", timeout=10, **kw)
            if not r.ok: log.error("Telegram %s failed: %s", method, r.text)
            return r.ok
        except Exception as e:
            log.error("Telegram %s error: %s", method, type(e).__name__)
            return False

    def bg(f, *a): threading.Thread(target=f, args=a, daemon=True).start()

    def group_notify(c, status):
        g = col("settings").find_one({"key": "notify_group"}) or {}
        if not g.get("enabled"): return
        url = os.getenv("HOST_DASHBOARD_URL") or os.getenv("WEB_APP_URL", "")
        m["notify_group"](g["group_id"], f"📞 <b>INCOMING CALL</b>\nHost ID: <code>{c['host_id']}</code>\nUser ID: <code>{c['user_id']}</code>\nRate: ₹{c['rate']}/min\nStatus: {status}",
                          [[{"text": "Host Dashboard", "url": url}]] if url else None)

    def settle(c):
        cid, total = c["_id"], c["charge"]
        host = total * 60          # paise: 60% of rupees
        col("users").update_one({"user_id": c["user_id"], "holds": cid},
                                {"$inc": {"tokens": c["hold"] - total}, "$pull": {"holds": cid}})
        if total:
            col("hosts").update_one({"user_id": c["host_id"], "paid_calls": {"$ne": cid}},
                                    {"$inc": {"earnings_paise": host}, "$push": {"paid_calls": cid}})
            col("ledger").update_one({"_id": cid}, {"$setOnInsert": {
                "type": "call", "user_id": c["user_id"], "host_id": c["host_id"], "minutes": c["minutes"],
                "rate": c["rate"], "duration": c["duration"], "total": total, "host_share": host / 100,
                "platform_fee": total - host / 100, "created_at": now()}}, upsert=True)
        col("calls").update_one({"_id": cid}, {"$set": {"settled": True}})

    def close(c, status, end=None):
        start = c.get("started_at")
        secs = max(0, (end or now()) - start) if start else 0
        mins = min(c["max_minutes"], max(1, math.ceil(secs / 60))) if start else 0
        d = col("calls").find_one_and_update(
            {"_id": c["_id"], "active": True, "status": c["status"]},
            {"$set": {"status": "completed" if start else status, "duration": secs, "minutes": mins,
                      "charge": mins * c["rate"], "settled": False, "ended_at": now()},
             "$unset": {"active": ""}}, return_document=After)
        if d: settle(d)
        return d

    def view(c):
        return {k: c.get(k) for k in ("_id", "user_id", "host_id", "status", "rate", "max_minutes", "started_at", "duration", "minutes", "charge")}

    def mine(cid, u):
        c = col("calls").find_one({"_id": cid, "$or": [{"user_id": u}, {"host_id": u}]})
        if not c: raise HTTPException(404, "Call not found")
        return c

    def answer(cid, u, accept):
        c = mine(cid, u)
        if c["host_id"] != u: raise HTTPException(403, "Host only")
        if c["status"] != "ringing" or now() - c["created_at"] > 45: raise HTTPException(409, "Call no longer ringing")
        if not accept: close(c, "rejected")
        elif not col("calls").update_one({"_id": cid, "status": "ringing", "held": True},
                {"$set": {"status": "accepted", "accepted_at": now()}}).modified_count:
            raise HTTPException(409, "Call no longer ringing")

    @app.post("/api/calls/start/{host_id}")
    def start(host_id: int):
        u = me(); h = m["host_or_404"](host_id)
        hid = int(h.get("user_id", host_id))
        if hid == u or not h.get("online"): raise HTTPException(409, "Host is offline")
        rate = int(h.get("rate") or 50)
        max_min = min(60, int(m["user_doc"](u).get("tokens", 0)) // rate)
        if max_min < 1: raise HTTPException(400, "Insufficient coins")
        c = {"_id": uuid.uuid4().hex, "user_id": u, "host_id": hid, "rate": rate, "max_minutes": max_min,
             "hold": max_min * rate, "status": "ringing", "active": True, "created_at": now()}
        try: col("calls").insert_one(c)
        except Dup: raise HTTPException(409, "Host is busy")
        if not col("users").update_one({"user_id": u, "tokens": {"$gte": c["hold"]}},
                {"$inc": {"tokens": -c["hold"]}, "$push": {"holds": c["_id"]}}).modified_count:
            col("calls").delete_one({"_id": c["_id"]})
            raise HTTPException(400, "Insufficient coins")
        col("calls").update_one({"_id": c["_id"]}, {"$set": {"held": True}})
        def ring():
            m["notify_user"](hid, f"📞 Incoming call from user {u} at ₹{rate}/min", [
                [{"text": "✅ Accept", "callback_data": "ca:" + c["_id"]}, {"text": "❌ Reject", "callback_data": "cr:" + c["_id"]}],
                [{"text": "Open App", "web_app": {"url": m["web_app_url"](hid)}}]])
            group_notify(c, "ringing")
        bg(ring)
        return view(c)

    @app.get("/api/calls/active")
    def active():
        u = me()
        c = col("calls").find_one({"active": True, "$or": [{"user_id": u}, {"host_id": u}]})
        return {"call": view(c) if c else None}

    @app.get("/api/calls/history")
    def history():
        u = me()
        q = {} if u in admins else {"$or": [{"user_id": u}, {"host_id": u}]}
        return [view(c) for c in col("calls").find(q).sort("created_at", -1).limit(100)]

    @app.post("/api/calls/{cid}/{action}")
    def act(cid: str, action: str, connected: bool = False):
        u = me()
        if action in ("accept", "reject"): answer(cid, u, action == "accept")
        c = mine(cid, u); side = "u" if c["user_id"] == u else "h"
        if action == "end" and c.get("active"):
            close(c, "cancelled" if side == "u" else "rejected")
        elif action == "beat" and c.get("active") and c["status"] != "ringing":
            s = {f"seen.{side}": now()}
            if connected:
                s[f"conn.{side}"] = True
                if c["status"] == "accepted": s["status"] = "connecting"
            c = col("calls").find_one_and_update({"_id": cid, "active": True}, {"$set": s}, return_document=After) or c
            if len(c.get("conn", {})) == 2:
                col("calls").update_one({"_id": cid, "active": True, "started_at": None},
                                        {"$set": {"started_at": now(), "status": "calling"}})
        c = mine(cid, u)
        out = view(c)
        if action == "token":
            if c["status"] not in ("accepted", "connecting", "calling"): raise HTTPException(409, "Call not accepted")
            app_id, cert = m["AGORA_APP_ID"], m["AGORA_APP_CERTIFICATE"]
            if not (app_id and cert and m["RtcTokenBuilder"]): raise HTTPException(500, "Agora not configured")
            n = 1 if side == "u" else 2
            out.update(appId=app_id, uid=n, channel=cid, token=m["RtcTokenBuilder"].buildTokenWithUid(
                app_id, cert, cid, n, 1, c["accepted_at"] + c["max_minutes"] * 60 + 90))
        return out

    def sweep():
        while True:
            try:
                t = now()
                for c in col("calls").find({"active": True}):
                    s = c["status"]
                    if s == "ringing" and t - c["created_at"] > 45: close(c, "missed")
                    elif s in ("accepted", "connecting") and t - c["accepted_at"] > 60: close(c, "cancelled")
                    elif s == "calling":
                        seen = min(c["seen"].values())
                        limit = c["started_at"] + c["max_minutes"] * 60
                        if t - seen > 30 or t >= limit: close(c, "completed", min(limit, seen if t - seen > 30 else t))
                for c in col("calls").find({"settled": False}): settle(c)
            except Exception as e: log.error("Call sweeper: %s", e)
            time.sleep(5)

    @app.on_event("startup")
    def boot():
        if m["db"] is None: return
        for name, key, opt in (("calls", "host_id", {"partialFilterExpression": {"active": True}}),
                               ("calls", "user_id", {"partialFilterExpression": {"active": True}}),
                               ("recharges", "utr", {})):
            try: col(name).create_index(key, unique=True, **opt)
            except Exception as e: log.error("INDEX FAILED %s.%s: %s", name, key, e)
        bg(sweep)

    def set_online(value):
        u = me(); m["host_or_404"](u)
        col("hosts").update_one({"user_id": u}, {"$set": {"online": value}})
        return {"status": "success"}

    @app.post("/api/host/online")
    def online(): return set_online(True)

    @app.post("/api/host/offline")
    def offline(): return set_online(False)

    @app.post("/api/admin/group")
    def group(group_id: str = "", enabled: bool = True, test: bool = False, remove: bool = False):
        admin()
        if remove: col("settings").delete_one({"key": "notify_group"})
        elif group_id: col("settings").update_one({"key": "notify_group"}, {"$set": {"group_id": group_id, "enabled": enabled}}, upsert=True)
        g = col("settings").find_one({"key": "notify_group"}, {"_id": 0})
        return {"group": g, "test_sent": bool(test and g and m["notify_group"](g["group_id"], "✅ Vynora test"))}

    @app.post("/api/recharge/submit")
    async def recharge(rupees: int = Form(...), utr: str = Form(...), screenshot: UploadFile = File(...)):
        u = me(); utr = utr.strip().upper()
        if rupees not in [p["rupees"] for p in m["RECHARGE_PLANS"]]: raise HTTPException(400, "Invalid plan")
        raw = await screenshot.read(4_000_001)
        if len(raw) > 4_000_000 or not str(screenshot.content_type).startswith("image/"):
            raise HTTPException(400, "Upload an image under 4 MB")
        if len(utr) < 8 or col("recharges").find_one({"utr": utr}): raise HTTPException(409, "Invalid or used UTR")
        rid, cfg = uuid.uuid4().hex, m["config"]()
        try: col("recharges").insert_one({"recharge_id": rid, "user_id": u, "rupees": rupees, "tokens": rupees, "utr": utr,
                "upi_id": cfg["upi_id"], "upi_name": cfg["upi_name"], "status": "pending", "created_at": now()})
        except Dup: raise HTTPException(409, "UTR already used")
        col("recharge_shots").insert_one({"_id": rid, "type": screenshot.content_type, "data": base64.b64encode(raw).decode()})
        kb = '{"inline_keyboard":[[{"text":"✅ Approve","callback_data":"ra:%s"},{"text":"❌ Reject","callback_data":"rr:%s"}]]}' % (rid, rid)
        for a in admins:
            bg(lambda a=a: tg("sendPhoto", data={"chat_id": a, "caption": f"Recharge ₹{rupees}\nUser: {u}\nUTR: {utr}", "reply_markup": kb},
                              files={"photo": ("payment", raw, screenshot.content_type)}))
        return {"status": "success"}

    @app.post("/api/withdraw")
    def withdraw(amount: float):
        u = me(); p = round(amount * 100) if math.isfinite(amount) else 0
        if p <= 0 or not col("hosts").update_one({"user_id": u, "earnings_paise": {"$gte": p}}, {"$inc": {"earnings_paise": -p}}).modified_count:
            raise HTTPException(400, "Insufficient earnings balance")
        col("withdrawals").insert_one({"user_id": u, "amount": p / 100, "status": "pending", "created_at": now()})
        for a in admins: bg(m["notify_user"], a, f"💸 Withdraw request: user {u}, ₹{p / 100}")
        return {"status": "success"}

    def review(rid, approve):
        r = col("recharges").find_one_and_update(
            {"recharge_id": rid, "status": {"$in": ["pending", "approving"] if approve else ["pending"]}},
            {"$set": {"status": "approving" if approve else "rejected"}})
        if not r: return "Already processed"
        if not approve: return "Rejected"
        col("users").update_one({"user_id": r["user_id"], "credited": {"$ne": rid}}, {"$inc": {"tokens": r["tokens"]}, "$push": {"credited": rid}})
        col("recharges").update_one({"recharge_id": rid}, {"$set": {"status": "approved"}})
        return "Approved, coins credited"

    @app.post("/api/telegram/webhook")
    async def webhook(request: Request):
        if not SECRET or request.headers.get("X-Telegram-Bot-Api-Secret-Token") != SECRET:
            raise HTTPException(403, "Forbidden")
        up = await request.json()
        q, msg = up.get("callback_query"), up.get("message") or {}
        if q:
            u = q["from"]["id"]; kind, _, key = q.get("data", "").partition(":")
            try:
                if kind in ("ca", "cr"):
                    answer(key, u, kind == "ca"); text = "Accepted. Open the app now." if kind == "ca" else "Rejected"
                elif kind in ("ra", "rr") and u in admins: text = review(key, kind == "ra")
                else: text = "Not allowed"
            except HTTPException as e: text = str(e.detail)
            tg("answerCallbackQuery", json={"callback_query_id": q["id"], "text": text, "show_alert": True})
        elif msg.get("text", "").startswith("/start"):
            m["tg_send_message"](msg["chat"]["id"], "💙 <b>VYNORA LIVE</b>\nPrivate 1-to-1 video calls, billed per started minute.",
                                 [[{"text": "🚀 Open Vynora Live App", "web_app": {"url": m["web_app_url"](msg["from"]["id"])}}]])
        return {"ok": True}

    @app.get("/calls.js")
    def js(): return m["FileResponse"](m["BASE"] / "calls.js", media_type="application/javascript")
