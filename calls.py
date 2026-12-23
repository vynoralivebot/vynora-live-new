--- a/calls.py
+++ b/calls.py
@@
-import os, math, time, uuid, threading, base64, requests
+import os, math, time, uuid, threading, base64, requests, hmac
@@
-    SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "")
+    # Explicit secret is preferred; otherwise derive a stable secret from BOT_TOKEN.
+    SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
+    if not SECRET and m["BOT_TOKEN"]:
+        SECRET = __import__("hashlib").sha256(
+            ("vynora-webhook:" + m["BOT_TOKEN"]).encode()
+        ).hexdigest()
@@
     @app.on_event("startup")
     def boot():
-        if m["db"] is None: return
+        # Automatically register Telegram webhook on Render startup.
+        base = (os.getenv("TELEGRAM_WEBHOOK_URL") or
+                os.getenv("RENDER_EXTERNAL_URL") or
+                os.getenv("WEB_APP_URL", "")).strip().rstrip("/")
+        if base and m["BOT_TOKEN"] and SECRET:
+            webhook_url = (base if base.endswith("/api/telegram/webhook")
+                           else base + "/api/telegram/webhook")
+            try:
+                rr = requests.post(
+                    f"https://api.telegram.org/bot{m['BOT_TOKEN']}/setWebhook",
+                    json={
+                        "url": webhook_url,
+                        "secret_token": SECRET,
+                        "allowed_updates": ["message", "callback_query"]
+                    },
+                    timeout=15
+                )
+                if rr.ok:
+                    log.info("Telegram webhook configured: %s", webhook_url)
+                else:
+                    log.error("Telegram setWebhook failed: %s", rr.text[:500])
+            except Exception as e:
+                log.error("Telegram setWebhook error: %s", type(e).__name__)
+        else:
+            log.error("Telegram webhook not configured: missing BOT_TOKEN or public app URL")
+
+        if m["db"] is None:
+            log.error("MongoDB unavailable; call background jobs not started")
+            return
@@
     @app.post("/api/telegram/webhook")
     async def webhook(request: Request):
-        if not SECRET or request.headers.get("X-Telegram-Bot-Api-Secret-Token") != SECRET:
+        supplied = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
+        if not SECRET or not hmac.compare_digest(supplied, SECRET):
+            log.warning("Rejected Telegram webhook: missing or invalid secret header")
             raise HTTPException(403, "Forbidden")
