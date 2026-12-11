import os, time, uuid, threading, logging, base64, mimetypes, hmac, hashlib, json, urllib.parse, contextvars, io
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import requests
try:
    import qrcode
except Exception:
    qrcode = None
from fastapi import FastAPI, HTTPException, Request, UploadFile, File, Form, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from pymongo import MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError
from bson import ObjectId

try:
    from agora_token_builder import RtcTokenBuilder
    Role_Publisher = 1
except Exception:
    RtcTokenBuilder = None
    Role_Publisher = 1

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("vynora")

BASE = Path(__file__).resolve().parent
ADMIN_IDS = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "7778606261,7001825467").split(",") if x.strip().isdigit()}
HOST_SHARE = 0.60
GROUP_1_ID = os.getenv("GROUP_1_ID", "-1004416497653")
GROUP_2_ID = os.getenv("GROUP_2_ID", "-1004308956522")
GROUP_3_ID = os.getenv("GROUP_3_ID", "-1004372884553")
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
MONGO_URI = os.getenv("MONGO_URI", os.getenv("MONGO_URL", ""))
MONGO_DB = os.getenv("MONGO_DB", "vynora_live")
AGORA_APP_ID = (os.getenv("AGORA_APP_ID") or os.getenv("AGORA_APPID") or "").strip()
AGORA_APP_CERTIFICATE = (os.getenv("AGORA_APP_CERTIFICATE") or os.getenv("AGORA_CERT") or "").strip()

# UPI Defaults
UPI_ID = os.getenv("UPI_ID", "vynoralive@slc")
UPI_NAME = os.getenv("UPI_NAME", "Rajnish Kumar")
SUPPORT_URL = os.getenv("SUPPORT_URL", "https://t.me/VynoraSupport")
TELEGRAM_USER_MESSAGE_AUTO_DELETE_SECONDS = int(os.getenv("TELEGRAM_USER_MESSAGE_AUTO_DELETE_SECONDS", "90"))

BOOKING_PLANS = [
    {"minutes": 1, "tokens": 50, "name": "1 Minute"},
    {"minutes": 2, "tokens": 150, "name": "2 Minutes"},
    {"minutes": 5, "tokens": 300, "name": "5 Minutes"},
    {"minutes": 10, "tokens": 600, "name": "10 Minutes"},
    {"minutes": 30, "tokens": 1500, "name": "30 Minutes"},
]

def get_booking_plans():
    return BOOKING_PLANS

RECHARGE_PLANS = [
    {"rupees": 50, "tokens": 50},
    {"rupees": 150, "tokens": 150},
    {"rupees": 300, "tokens": 300},
    {"rupees": 600, "tokens": 600},
    {"rupees": 1500, "tokens": 1500},
]

app = FastAPI(title="Vynora Live 1v1", version="3.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

_verified_web_user = contextvars.ContextVar("verified_web_user", default=None)

def clean_json(value):
    if isinstance(value, ObjectId): return str(value)
    if isinstance(value, datetime): return value.isoformat()
    if isinstance(value, dict): return {str(k): clean_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)): return [clean_json(v) for v in value]
    return value

def private_host_view(h):
    if not h: return None
    return clean_json(h)

def public_host_view(h, u=None):
    u = u or {}
    tid = int(h.get("user_id") or u.get("user_id"))
    raw_country = str(h.get("country") or u.get("country") or "IN").strip().upper()
    country = "IN" if raw_country in {"IN", "INDIA", "🇮🇳"} else raw_country
    return {
        "host_id": tid, "name": h.get("name") or u.get("name", "Host"),
        "username": "", "bio": h.get("bio", ""), "call_rate": "₹50/min starting",
        "available_slots": h.get("available_slots", []),
        "photo_url": public_photo_url(tid, h) or public_photo_url(tid, u) or h.get("photo_url", ""),
        "online": bool(h.get("online")), "country": country,
        "country_name": h.get("country_name") or ("India" if country == "IN" else country),
        "demo": False, "status": h.get("status"),
        "verified": str(h.get("status", "")).strip().lower() == "approved" or h.get("approved") is True,
        "verification_label": "Vynora Verified Host" if (str(h.get("status", "")).strip().lower() == "approved" or h.get("approved") is True) else ""
    }

def _launch_secret(): return hmac.new(b"VynoraMiniAppLaunch", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()

def make_launch_token(user_id: int, ttl_seconds: int = 86400):
    payload = {"uid": int(user_id), "exp": now_ts() + int(ttl_seconds), "nonce": uuid.uuid4().hex[:16]}
    raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(_launch_secret(), raw.encode("ascii"), hashlib.sha256).hexdigest()
    return raw + "." + sig

def verify_launch_token(token: str):
    if not BOT_TOKEN or not token: return None
    try:
        raw, sig = token.split(".", 1)
        expected = hmac.new(_launch_secret(), raw.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sig): return None
        padded = raw + "=" * (-len(raw) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        uid_value = int(payload.get("uid", 0))
        exp = int(payload.get("exp", 0))
        if uid_value <= 0 or exp <= now_ts(): return None
        return uid_value
    except Exception: return None

def web_app_url(user_id: int | None = None):
    base = os.getenv("WEB_APP_URL", "").rstrip("/")
    if user_id: return base + "?vynora_launch=" + urllib.parse.quote(make_launch_token(user_id), safe="")
    return base

def verify_telegram_init_data(init_data: str):
    if not BOT_TOKEN or not init_data: return None
    try:
        pairs=dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
        received=pairs.pop("hash", "")
        if not received: return None
        data_check="\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
        secret=hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        expected=hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, received): return None
        auth_date=int(pairs.get("auth_date", "0") or 0)
        if auth_date and now_ts()-auth_date > 86400: return None
        user=json.loads(pairs.get("user", "{}"))
        return int(user.get("id")) if user.get("id") else None
    except Exception: return None

@app.middleware("http")
async def telegram_webapp_auth(request: Request, call_next):
    path=request.url.path
    if path.startswith("/api/") and path not in ("/api/config","/api/health","/api/agora-status","/api/upi-qr","/api/telegram/webhook") and not path.startswith("/api/profile/photo/"):
        verified=verify_telegram_init_data(request.headers.get("X-Telegram-Init-Data", ""))
        if verified is None: verified=verify_launch_token(request.headers.get("X-Vynora-Launch-Token", ""))
        if verified is None: return Response(content=json.dumps({"detail":"Valid Telegram Mini App session is required"}), status_code=401, media_type="application/json")
        _verified_web_user.set(verified)
    return await call_next(request)

if MONGO_URI:
    mongo = MongoClient(MONGO_URI, serverSelectionTimeoutMS=2000, connectTimeoutMS=2000, socketTimeoutMS=3000, waitQueueTimeoutMS=2000, retryWrites=True)
    db = mongo[MONGO_DB]
else:
    mongo = None
    db = None

def col(name):
    if db is None: raise HTTPException(503, "MongoDB is not configured. Set MONGO_URI.")
    return db[name]

def now_ts(): return int(time.time())
def iso(ts): return datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat()
def uid(v):
    try: return int(v)
    except Exception: raise HTTPException(400, "Invalid user id")

def agora_uid(telegram_user_id: int) -> int:
    n = int(telegram_user_id)
    digest = hashlib.sha256(str(n).encode("ascii")).hexdigest()
    return (int(digest[:12], 16) % 9999) + 1

def user_doc(user_id): return col("users").find_one({"user_id": uid(user_id)})

def ensure_user(user_id, name="", username="", country="IN"):
    user_id = uid(user_id)
    now = now_ts()
    set_fields = {"updated_at": now, "name": name or "User", "username": username if username is not None else "", "country": (country or "IN").upper()[:2]}
    marker = uuid.uuid4().hex
    set_on_insert = {"user_id": user_id, "_created_marker": marker, "tokens": 0, "blocked": False, "created_at": now}
    doc = col("users").find_one_and_update(
        {"user_id": user_id}, {"$set": set_fields, "$setOnInsert": set_on_insert}, upsert=True, return_document=ReturnDocument.AFTER,
        projection={"_id": 0, "user_id": 1, "name": 1, "username": 1, "tokens": 1, "blocked": 1, "country": 1, "created_at": 1, "updated_at": 1, "photo_url": 1, "_created_marker": 1}
    )
    if doc is None: raise HTTPException(503, "User database read failed")
    created = doc.get("_created_marker") == marker
    return doc, created

def is_admin(user_id):
    target=uid(user_id)
    verified=_verified_web_user.get()
    if verified is not None and verified != target: return False
    return target in ADMIN_IDS

def host_doc(host_id):
    target = uid(host_id)
    return col("hosts").find_one({"$or": [{"user_id": target}, {"user_id": str(target)}, {"telegram_id": target}, {"telegram_id": str(target)}, {"host_id": target}, {"host_id": str(target)}, {"id": target}, {"id": str(target)}]})

def host_or_404(host_id):
    h = host_doc(host_id)
    if not h: raise HTTPException(404, "Host not available")
    status = str(h.get("status", "")).strip().lower()
    if status != "approved" and h.get("approved") is not True: raise HTTPException(404, "Host not available")
    return h

def tg_send_message(chat_id, text, buttons=None):
    if not BOT_TOKEN or not chat_id: return False
    payload = {"chat_id": str(chat_id), "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if buttons: payload["reply_markup"] = {"inline_keyboard": buttons}
    try:
        r = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage", json=payload, timeout=15)
        return r.ok
    except Exception: return False

def notify_group(chat_id, text, buttons=None):
    if not BOT_TOKEN or not chat_id: return False
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if buttons: payload["reply_markup"] = {"inline_keyboard": buttons}
    try:
        r = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage", json=payload, timeout=15)
        if not r.ok: log.error(f'Group {chat_id} notif failed: {r.text}')
        return r.ok
    except Exception: return False

def notify_request(text, buttons=None):
    """ACTION GROUP_1 (Accept/Reject buttons)"""
    return notify_group(GROUP_1_ID, text, buttons)

def notify_full(text, buttons=None):
    """AUDIT GROUP_3 (History logs)"""
    return notify_group(GROUP_3_ID, text, buttons)

def notify_new_user(u):
    """GROUP_2"""
    text = f"🆕 <b>NEW USER</b>\n\nName: {u.get('name','-')}\nUser ID: <code>{u['user_id']}</code>\nUsername: @{u.get('username','').lstrip('@') or '-'}"
    notify_group(GROUP_2_ID, text)

def notify_user(user_id, text, buttons=None):
    return tg_send_message(uid(user_id), text, buttons)

def public_photo_url(user_id, doc=None):
    d = doc or user_doc(user_id) or {}
    if d.get("photo_data"): return f"/api/profile/photo/{int(user_id)}?v={int(d.get('photo_updated_at', 0))}"
    return d.get("photo_url", "")

def require_user(user_id):
    verified=_verified_web_user.get()
    user_id = uid(user_id)
    if verified is not None and user_id != verified: raise HTTPException(403, "Telegram user identity mismatch")
    d = user_doc(user_id)
    if d and d.get("blocked"): raise HTTPException(403, "Your account is blocked")
    return d or ensure_user(user_id)[0]

def overlap(host_id, start_ts, end_ts):
    return col("bookings").find_one({"host_id": uid(host_id), "status": {"$in": ["accepted", "scheduled", "calling"]}, "scheduled_start": {"$lt": int(end_ts)}, "scheduled_end": {"$gt": int(start_ts)}}) is not None

# Models
class StartModel(BaseModel):
    user_id: int
    name: str = ""
    username: str = ""
    country: str = "IN"

class BookingModel(BaseModel):
    user_id: int
    host_id: int
    minutes: int
    requested_start: int
    request_key: str = ""

class BookingAction(BaseModel):
    host_id: int
    booking_id: str
    action: str
    scheduled_start: Optional[int] = None

class HostApplyModel(BaseModel):
    user_id: int
    name: str
    username: str = ""
    phone: str = ""
    age: Optional[int] = None
    bio: str = ""

class HostFilterModel(BaseModel):
    user_id: int
    filter_name: str = "natural"

class UPISettingsModel(BaseModel):
    admin_id: int
    upi_id: str
    upi_name: str

class LiveStartModel(BaseModel):
    host_id: int
    title: str = "Live Now"

class LiveStreamAction(BaseModel):
    user_id: int
    stream_id: str

# --- ENDPOINTS ---
@app.get("/")
def root(): return FileResponse(BASE / "index.html", headers={"Cache-Control":"no-store"})

@app.get("/api/health")
def health(): return {"ok": True}

@app.get("/api/config")
def config():
    upi = {"upi_id": UPI_ID, "upi_name": UPI_NAME}
    try:
        s = col("settings").find_one({"key": "upi"})
        if s: upi = {"upi_id": s.get("upi_id", UPI_ID), "upi_name": s.get("upi_name", UPI_NAME)}
    except: pass
    return {"booking_plans": get_booking_plans(), "recharge_plans": RECHARGE_PLANS, "upi_id": upi["upi_id"], "upi_name": upi["upi_name"], "support_url": SUPPORT_URL}

@app.get("/api/upi-settings")
def get_upi_settings(): 
    return config()["upi_id"] # Basic fallback

@app.post("/api/admin/upi-settings")
def set_upi_settings(data: UPISettingsModel):
    if not is_admin(data.admin_id): raise HTTPException(403, "Admin only")
    col("settings").update_one({"key": "upi"}, {"$set": {"upi_id": data.upi_id, "upi_name": data.upi_name}}, upsert=True)
    notify_full(f"💳 UPI CHANGED\nAdmin: {data.admin_id}\nNew UPI: {data.upi_id}")
    return {"status": "success"}

@app.post("/api/start")
def start(data: StartModel):
    verified=_verified_web_user.get()
    if verified is None or verified != uid(data.user_id): raise HTTPException(401,"Auth failed")
    u, created = ensure_user(data.user_id, data.name, data.username, data.country)
    if created: threading.Thread(target=notify_new_user, args=(u,)).start()
    h = host_doc(data.user_id)
    return {"user": {"user_id": u["user_id"], "name": u.get("name"), "tokens": u.get("tokens", 0), "host": private_host_view(h), "is_admin": int(data.user_id) in ADMIN_IDS}}

@app.get("/api/user/{user_id}")
def get_user(user_id: int):
    u = require_user(user_id); h = host_doc(user_id)
    return {"user": {"user_id": u["user_id"], "name": u.get("name"), "tokens": u.get("tokens", 0), "photo_url": public_photo_url(user_id, u)}, "host": private_host_view(h), "is_admin": is_admin(user_id)}

@app.post("/api/profile/photo-upload")
async def upload_profile_photo(user_id: int = Form(...), file: UploadFile = File(...)):
    require_user(user_id)
    raw = await file.read()
    encoded = base64.b64encode(raw).decode("ascii")
    data_uri = f"data:{file.content_type};base64,{encoded}"
    col("users").update_one({"user_id": uid(user_id)}, {"$set": {"photo_data": data_uri, "photo_updated_at": now_ts()}})
    col("hosts").update_one({"user_id": uid(user_id)}, {"$set": {"photo_data": data_uri, "photo_updated_at": now_ts()}})
    return {"status": "success", "photo_url": public_photo_url(user_id)}

@app.get("/api/profile/photo/{user_id}")
def get_profile_photo(user_id: int):
    d = user_doc(user_id) or {}
    data_uri = d.get("photo_data", "")
    if not data_uri.startswith("data:image/"):
        h = host_doc(user_id) or {}
        data_uri = h.get("photo_data", "")
    if not data_uri.startswith("data:image/"): raise HTTPException(404, "No photo")
    try:
        header, encoded = data_uri.split(",", 1)
        return Response(content=base64.b64decode(encoded), media_type=header.split(";")[0].replace("data:", ""))
    except: raise HTTPException(500, "Error")

@app.get("/api/hosts")
def hosts():
    docs = list(col("hosts").find({"$or":[{"status":"approved"},{"approved":True}]}))
    rows=[]
    for h in docs:
        u = user_doc(h.get("user_id")) or {}
        if str(h.get("country", "IN")).upper() in {"IN", "INDIA"}:
            rows.append(public_host_view(h,u))
    return rows

@app.get("/api/host/{host_id}")
def host_profile(host_id: int):
    return public_host_view(host_or_404(host_id), user_doc(host_id) or {})

@app.post("/api/host/apply")
def host_apply(data: HostApplyModel):
    require_user(data.user_id)
    d = {"user_id":uid(data.user_id),"name":data.name,"status":"pending","created_at":now_ts()}
    col("hosts").update_one({"user_id":uid(data.user_id)}, {"$set":d}, upsert=True)
    text = f"🎙️ <b>HOST APPLICATION</b>\n\nName: {data.name}\nID: <code>{data.user_id}</code>"
    notify_request(text, [[{"text":"✅ Approve","callback_data":f"approve_host:{data.user_id}"},{"text":"❌ Reject","callback_data":f"reject_host:{data.user_id}"}]])
    notify_full(f"🎙️ HOST APPLIED: {data.user_id}")
    return {"status":"success"}

@app.get("/api/bookings")
def bookings(user_id: int, role: str = "user"):
    q = {"user_id": uid(user_id)} if role == "user" else {"$or": [{"user_id": uid(user_id)}, {"host_id": uid(user_id)}]}
    return [clean_json(b) for b in col("bookings").find(q).sort("created_at", -1).limit(50)]

@app.post("/api/book-slot")
def book_slot(data: BookingModel):
    require_user(data.user_id); h=host_or_404(data.host_id)
    plan=next((p for p in get_booking_plans() if p["minutes"]==int(data.minutes)),None)
    if not plan: raise HTTPException(400,"Invalid duration")
    
    if int(user_doc(data.user_id).get("tokens",0)) < plan["tokens"]: raise HTTPException(400,"Insufficient tokens")
    
    reserved = col("users").update_one({"user_id":uid(data.user_id),"tokens":{"$gte":plan["tokens"]}}, {"$inc":{"tokens":-plan["tokens"]}})
    if reserved.modified_count != 1: raise HTTPException(400,"Insufficient tokens")
    
    bid=str(uuid.uuid4()); now=now_ts()
    doc={"booking_id":bid,"user_id":uid(data.user_id),"host_id":uid(data.host_id),"minutes":plan["minutes"],"tokens":plan["tokens"],"status":"pending","requested_start":data.requested_start,"created_at":now}
    col("bookings").insert_one(doc)
    
    def _notify():
        notify_user(data.user_id, f"✅ Booking submitted. Coins deducted: {plan['tokens']}")
        notify_user(data.host_id, f"📅 New Booking! User: {data.user_id}")
        notify_request(f"📅 <b>NEW BOOKING</b>\nUser: {data.user_id}\nHost: {data.host_id}\nCoins: {plan['tokens']}", [[{"text":"✅ Accept","callback_data":f"accept_booking:{bid}"}]])
        notify_full(f"📅 BOOKING LOG: {bid}")
    threading.Thread(target=_notify).start()
    
    return {"status":"success","booking_id":bid}

@app.post("/api/booking/action")
def booking_action(data: BookingAction):
    b = col("bookings").find_one({"booking_id": data.booking_id})
    if not b: raise HTTPException(404, "Not found")
    
    status = "accepted" if data.action == "accept" else "rejected"
    col("bookings").update_one({"booking_id": data.booking_id}, {"$set": {"status": status}})
    
    if status == "rejected":
        col("users").update_one({"user_id": b["user_id"]}, {"$inc": {"tokens": b["tokens"]}})
        notify_user(b["user_id"], f"❌ Booking rejected by Host. {b['tokens']} Coins refunded.")
    else:
        notify_user(b["user_id"], f"✅ Booking Accepted by Host!")
        
    return {"status": "success"}

@app.post("/api/booking/schedule")
def booking_schedule(data: BookingAction):
    col("bookings").update_one({"booking_id": data.booking_id}, {"$set": {"status": "scheduled", "scheduled_start": data.scheduled_start, "scheduled_end": data.scheduled_start + 3600}})
    notify_user(col("bookings").find_one({"booking_id": data.booking_id})["user_id"], "📅 Call Scheduled!")
    return {"status": "success"}

@app.get("/api/upi-qr")
def upi_qr(amount: int = 0):
    if not qrcode: raise HTTPException(500, "qrcode not installed")
    c = config()
    uri = f"upi://pay?pa={c['upi_id']}&pn={c['upi_name']}&cu=INR"
    if amount: uri += f"&am={amount}"
    img = qrcode.make(uri); buf = io.BytesIO(); img.save(buf, format="PNG")
    return Response(content=buf.getvalue(), media_type="image/png")

@app.post("/api/recharge/submit")
async def recharge_submit(user_id: int = Form(...), rupees: int = Form(...), tokens: int = Form(...), utr: str = Form(...), screenshot: UploadFile = File(None)):
    require_user(user_id)
    rid = str(uuid.uuid4())
    col("recharges").insert_one({"recharge_id": rid, "user_id": user_id, "rupees": rupees, "tokens": tokens, "utr": utr, "status": "pending", "created_at": now_ts()})
    notify_request(f"💳 <b>RECHARGE REQ</b>\nUser: {user_id}\nAmt: ₹{rupees}\nUTR: {utr}", [[{"text":"✅ Approve","callback_data":f"approve_recharge:{rid}"}]])
    return {"status": "success"}

@app.post("/api/withdraw")
def withdraw(user_id: int, amount: float):
    require_user(user_id)
    col("withdrawals").insert_one({"user_id": user_id, "amount": amount, "status": "pending", "created_at": now_ts()})
    notify_request(f"💸 <b>WITHDRAW REQ</b>\nUser: {user_id}\nAmt: ₹{amount}")
    return {"status": "success"}

# Dummy placeholders for remaining APIs to prevent front-end crash
@app.post("/api/host/online")
def host_online(user_id: int):
    col("hosts").update_one({"user_id": uid(user_id)}, {"$set": {"online": True}})
    return {"status": "success"}

@app.post("/api/host/offline")
def host_offline(user_id: int):
    col("hosts").update_one({"user_id": uid(user_id)}, {"$set": {"online": False}})
    return {"status": "success"}

@app.get("/api/live/active")
def live_active(): return []

@app.post("/api/live/start")
def live_start(data: LiveStartModel): return {"status": "success", "stream": {"stream_id": "dummy", "channel": "dummy"}}

@app.get("/api/agora-token")
def agora_token(channelName: str, uid: int, role: str):
    if not AGORA_APP_ID or not RtcTokenBuilder: raise HTTPException(500, "Agora not configured")
    token = RtcTokenBuilder.buildTokenWithUid(AGORA_APP_ID, AGORA_APP_CERTIFICATE, channelName, agora_uid(uid), 1, now_ts()+3600)
    return {"appId": AGORA_APP_ID, "channel": channelName, "token": token, "uid": agora_uid(uid)}

@app.post("/api/telegram/webhook")
async def telegram_webhook(request: Request):
    return {"ok": True}
@app.post("/api/telegram/webhook")
async def telegram_webhook(request: Request):
    try:
        update = await request.json()
        log.info(f"Webhook received: {update}") # यह लॉग्स में दिखेगा
        
        if "message" in update and "text" in update["message"]:
            text = update["message"]["text"]
            chat_id = update["message"]["chat"]["id"]
            user_id = update["message"]["from"]["id"]
            
            if text.startswith("/start"):
                log.info(f"Start command received from {user_id}. Sending reply...")
                app_url = web_app_url(user_id)
                
                text_msg = (
                    "💙 <b>VYNORA LIVE — PRIVATE 1-to-1 VIDEO CALL</b>\n\n"
                    "🎁 <b>FIRST-TIME USER? GET A FREE DEMO!</b>\n"
                    "Vynora Live पर पहली बार जॉइन करने वाले यूजर्स को 1 Free Demo Call मिलेगा।\n\n"
                    "🔥 <b>Paid Call Plans</b> 🪙\n"
                    "1 Minute — ₹50\n2 Minutes — ₹150\n5 Minutes — ₹300\n10 Minutes — ₹600\n30 Minutes — ₹1,500\n\n"
                    "👑 Available Hosts\n"
                    "🔒 Private 1-to-1 Video Call\n"
                    "📹 Camera + Mic\n\n"
                    "👇 नीचे दिए बटन से ऐप खोलें:"
                )
                
                payload = {
                    "chat_id": chat_id,
                    "text": text_msg,
                    "parse_mode": "HTML",
                    "reply_markup": {
                        "inline_keyboard": [[
                            {"text": "🚀 Open Vynora Live App", "web_app": {"url": app_url}}
                        ]]
                    }
                }
                
                # Telegram API को कॉल करें
                r = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage", json=payload, timeout=10)
                
                if not r.ok:
                    log.error(f"Telegram API Error: {r.text}") # अगर टोकन गलत हुआ तो यहाँ एरर दिखेगा
                else:
                    log.info("Reply sent successfully!")
                    
        return {"ok": True}
    except Exception as e:
        log.error(f"Webhook CRASHED: {e}")
        return {"ok": True}
