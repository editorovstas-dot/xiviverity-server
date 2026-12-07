#!/usr/bin/env python3
"""XIVIVERITY - web messenger with real accounts and email verification."""
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import smtplib
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR", HERE)
os.makedirs(DATA_DIR, exist_ok=True)
DB_FILE = os.path.join(DATA_DIR, "db.json")
ACCOUNTS_FILE = os.path.join(DATA_DIR, "accounts.json")
SESSIONS_FILE = os.path.join(DATA_DIR, "sessions.json")
OUTBOX_FILE = os.path.join(DATA_DIR, "mail_outbox.txt")
SMTP_CONFIG = os.path.join(HERE, "smtp.json")
# Railway injects PORT, Bot-Hosting injects SERVER_PORT; keep argv as a fallback.
PORT = int(os.environ.get("PORT") or os.environ.get("SERVER_PORT") or (sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].isdigit() else 3000))
MAX_MESSAGES = 500
PBKDF2_ROUNDS = 180000
VERIFY_TTL = 24 * 3600
RESET_TTL = 3600

# ---------- mail settings: smtp.json, then XIV_-prefixed environment variables ----------
# Prefix avoids collisions with hoster-provided env vars (USER, PORT, HOST, ...).
_cfg = {}
try:
    with open(SMTP_CONFIG, encoding="utf-8") as _f:
        _cfg = json.load(_f)
except Exception:
    _cfg = {}

def cfg(key, default=""):
    return os.environ.get("XIV_" + key.upper(), _cfg.get(key, default))

SMTP_HOST = str(cfg("host", "")).strip()
SMTP_PORT = int(cfg("port", 587) or 587)
SMTP_SSL = bool(cfg("ssl", SMTP_PORT == 465))
SMTP_USER = str(cfg("user", "")).strip()
SMTP_PASS = str(cfg("password", "")).strip()
SMTP_FROM = str(cfg("from", SMTP_USER or ("noreply@xiviverity.local"))).strip()
BASE_URL = str(cfg("base_url", "http://localhost:3000")).rstrip("/")
# Some hosts block outbound SMTP entirely. Set EMAIL_API_URL to an HTTP relay
# (JSON POST: {to, subject, text, html}) or AUTO_VERIFY=1 to skip email checks.
EMAIL_API_URL = os.environ.get("EMAIL_API_URL", "").strip()
AUTO_VERIFY = os.environ.get("AUTO_VERIFY", "").strip().lower() in ("1", "true", "yes")

rooms = {}            # name -> {"messages": [...]}
connections = []      # SSE connections
accounts = {}         # account_id -> account dict
email_index = {}      # lowercase email -> account_id
name_index = {}       # lowercase username -> account_id
sessions = {}         # sid -> {"account_id", "nickname"}
attempts = {}         # ip -> [count, reset_at]
presence = {}         # user -> (last_seen, room)
calls = {}            # call_id -> call state
groups = {}           # group_id -> {"name","members","invite","messages"}
lock = threading.Lock()


# ---------- persistence ----------
def load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default
    return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def load_db():
    global rooms, groups
    data = load_json(DB_FILE, {"rooms": {}})
    for name, info in data.get("rooms", {}).items():
        rooms[name] = {"messages": info.get("messages", [])}
    groups = data.get("groups", {})


def save_db():
    save_json(DB_FILE, {
        "rooms": {n: {"messages": r["messages"]} for n, r in rooms.items()},
        "groups": groups,
    })


def log_call(c, answered):
    if c.get("logged"):
        return
    c["logged"] = True
    a, b = c["caller"], c["callee"]
    room = "dm:" + (a + "__" + b if a < b else b + "__" + a)
    entry = {"id": str(uuid.uuid4()), "room": room, "user": a,
             "text": "", "ts": now_iso(), "system": "call",
             "answered": bool(answered), "duration": max(0, int(time.time() - c["created"]))}
    lst = rooms.setdefault(room, {"messages": []})["messages"]
    lst.append(entry)
    if len(lst) > MAX_MESSAGES:
        del lst[:len(lst) - MAX_MESSAGES]
    save_db()
    broadcast(room, {"type": "message", "message": entry})


def load_accounts():
    global accounts, email_index, name_index
    data = load_json(ACCOUNTS_FILE, {})
    accounts = data.get("accounts", {})
    email_index = data.get("email_index", {})
    name_index = data.get("name_index", {})
    # rebuild indexes if missing/corrupt
    for aid, acc in list(accounts.items()):
        email_index[acc.get("email", "").lower()] = aid
        name_index[acc.get("username", "").lower()] = aid
        acc.setdefault("friends", [])
        acc.setdefault("friend_requests", [])


def save_accounts():
    save_json(ACCOUNTS_FILE, {
        "accounts": accounts,
        "email_index": email_index,
        "name_index": name_index,
    })


def load_sessions():
    global sessions
    raw = load_json(SESSIONS_FILE, {})
    # drop legacy/guest sessions - only real verified accounts remain
    sessions = {}
    for sid, s in raw.items():
        if not isinstance(s, dict):
            continue
        acc = accounts.get(s.get("account_id"))
        if not acc or not acc.get("verified"):
            continue
        sessions[sid] = {
            "account_id": s["account_id"],
            "nickname": acc.get("display_name") or acc["username"],
        }


def save_sessions():
    save_json(SESSIONS_FILE, sessions)


# ---------- crypto helpers ----------
def hash_password(password):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                 bytes.fromhex(salt), PBKDF2_ROUNDS)
    return "pbkdf2_sha256$%d$%s$%s" % (PBKDF2_ROUNDS, salt, digest.hex())


def check_password(password, stored):
    try:
        scheme, rounds, salt, digest = str(stored).split("$")
        if scheme != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                     bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(actual.hex(), digest)
    except Exception:
        return False


def token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token():
    return secrets.token_urlsafe(32)


def find_by_token(kind, token):
    """kind: 'verify' or 'reset'. Returns account_id, account."""
    h = token_hash(token)
    key = kind + "_hash"
    for aid, acc in accounts.items():
        if acc.get(key) == h:
            return aid, acc
    return None, None


def token_valid(acc, kind):
    exp = acc.get(kind + "_expires") or 0
    return exp > time.time()


# ---------- mail ----------
EMAIL_LOGO = os.path.join(HERE, "assets", "icon-email.png")
EMAIL_CID = "xiviverity-logo"


def email_html(title, intro, button, link, note):
    link_safe = html.escape(link, quote=True)
    return """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#1e1f22;">
<table role="presentation" width="100%%" cellpadding="0" cellspacing="0" style="background:#1e1f22;padding:36px 14px;">
<tr><td align="center">
  <table role="presentation" width="100%%" cellpadding="0" cellspacing="0" style="max-width:520px;background:#2b2d31;border:1px solid #3f4147;border-radius:14px;">
    <tr><td style="padding:34px 40px 0;"><img src="cid:%s" width="56" height="56" alt="XIVIVERITY" style="display:block;"></td></tr>
    <tr><td style="padding:22px 40px 0;font:700 25px/1.25 'Segoe UI',Arial,sans-serif;color:#f2f3f5;">%s</td></tr>
    <tr><td style="padding:14px 40px 0;font:15px/1.6 'Segoe UI',Arial,sans-serif;color:#b5bac1;">%s</td></tr>
    <tr><td style="padding:28px 40px 0;"><a href="%s" style="display:inline-block;background:#5865f2;color:#ffffff;text-decoration:none;padding:14px 28px;border-radius:6px;font:600 15px 'Segoe UI',Arial,sans-serif;">%s &nbsp;&rarr;</a></td></tr>
    <tr><td style="padding:18px 40px 0;font:13px/1.5 'Segoe UI',Arial,sans-serif;color:#7d818a;">%s</td></tr>
    <tr><td style="padding:24px 40px 32px;font:12px/1.5 'Segoe UI',Arial,sans-serif;color:#6d6f78;border-top:1px solid #3f4147;">Если кнопка не работает, скопируй эту ссылку в адресную строку:<br><span style="color:#949ba4;word-break:break-all;">%s</span></td></tr>
  </table>
  <p style="margin:22px 0 0;font:12px 'Segoe UI',Arial,sans-serif;color:#6d6f78;">XIVIVERITY &middot; место, где твоя компания всегда на связи</p>
</td></tr>
</table>
</body></html>""" % (EMAIL_CID, html.escape(title), html.escape(intro),
                     link_safe, html.escape(button), html.escape(note), link_safe)


def send_mail(to, subject, plain, html_body=None):
    """Returns a dev link when SMTP is not configured, otherwise None."""
    if EMAIL_API_URL:
        link = ""
        m = re.search(r"https?://\S+", plain)
        if m:
            link = m.group(0)
        try:
            payload = json.dumps({
                "to": to, "subject": subject, "text": plain, "html": html_body or ""
            }).encode("utf-8")
            req = urllib.request.Request(
                EMAIL_API_URL, data=payload,
                headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=15) as resp:
                resp.read()
            return link
        except Exception as exc:
            sys.stderr.write("MAIL API ERROR: %s\n" % exc)
            with open(OUTBOX_FILE, "a", encoding="utf-8") as f:
                f.write("TO: %s\nSUBJECT: %s\n\n%s\n" % (to, subject, plain))
            return link
    if SMTP_HOST:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = SMTP_FROM
        msg["To"] = to
        msg.set_content(plain)
        if html_body:
            msg.add_alternative(html_body, subtype="html")
            if os.path.isfile(EMAIL_LOGO):
                with open(EMAIL_LOGO, "rb") as f:
                    msg.get_payload()[1].add_related(
                        f.read(), maintype="image", subtype="png",
                        cid="<" + EMAIL_CID + ">"
                    )
        if SMTP_SSL:
            conn = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=12)
        else:
            conn = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=12)
            conn.starttls()
        with conn:
            if SMTP_USER:
                conn.login(SMTP_USER, SMTP_PASS)
            conn.send_message(msg)
        return None

    # local fallback: log the letter and hand the link to the UI
    link = ""
    m = re.search(r"https?://\S+", plain)
    if m:
        link = m.group(0)
    try:
        with open(OUTBOX_FILE, "a", encoding="utf-8") as f:
            f.write("=" * 64 + "\n")
            f.write("TO: %s\nSUBJECT: %s\n\n%s\n\nHTML:\n%s\n\n" %
                    (to, subject, plain, html_body or ""))
    except Exception:
        pass
    return link


def verification_mail(email, token):
    link = "%s/api/verify?token=%s" % (BASE_URL, quote(token))
    plain = (
        "XIVIVERITY — подтверждение почты\n\n"
        "Ты зарегистрировал аккаунт XIVIVERITY.\n"
        "Подтверди почту, перейдя по ссылке:\n\n%s\n\n"
        "Ссылка действует 24 часа. Если это был не ты — проигнорируй письмо.\n" % link
    )
    rich = email_html(
        "Подтверди почту",
        "Ты зарегистрировал аккаунт XIVIVERITY. Осталось один шаг — нажми кнопку ниже.",
        "Подтвердить почту",
        link,
        "Ссылка действует 24 часа. Если это был не ты — просто проигнорируй письмо.",
    )
    return send_mail(email, "XIVIVERITY — подтверждение почты", plain, rich)


def reset_mail(email, token):
    link = "%s/api/reset?token=%s" % (BASE_URL, quote(token))
    plain = (
        "XIVIVERITY — сброс пароля\n\n"
        "Мы получили запрос на сброс пароля XIVIVERITY.\n"
        "Задай новый пароль по ссылке:\n\n%s\n\n"
        "Ссылка действует 1 час. Если это был не ты — проигнорируй письмо.\n" % link
    )
    rich = email_html(
        "Сброс пароля",
        "Мы получили запрос на сброс пароля твоего аккаунта XIVIVERITY.",
        "Задать новый пароль",
        link,
        "Ссылка действует 1 час. Если это был не ты — просто проигнорируй письмо.",
    )
    return send_mail(email, "XIVIVERITY — сброс пароля", plain, rich)


def test_mail(email):
    link = "%s/login.html" % BASE_URL
    plain = ("XIVIVERITY — тестовое письмо\n\n"
             "Если ты это читаешь, SMTP настроен правильно.\n%s\n" % link)
    rich = email_html(
        "Почта работает",
        "Это тестовое письмо XIVIVERITY. Если ты его получил — SMTP настроен правильно.",
        "Открыть XIVIVERITY",
        link,
        "Письмо отправлено автоматически для проверки настроек.",
    )
    return send_mail(email, "XIVIVERITY — тестовое письмо", plain, rich)


# ---------- misc ----------
def broadcast(room, event):
    data = ("data: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode("utf-8")
    dead = []
    for c in list(connections):
        if room != "__all__" and room != c["room"]:
            continue
        try:
            c["res"]._stream_write(data)
        except Exception:
            dead.append(c["id"])
    for cid in dead:
        remove_connection(cid)


def broadcast_all(event):
    broadcast("__all__", event)


def remove_connection(cid):
    room = user = None
    with lock:
        for i, c in enumerate(connections):
            if c["id"] == cid:
                room, user = c["room"], c["user"]
                del connections[i]
                break
    if room is not None:
        broadcast(room, {"type": "leave", "user": user})


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def valid_email(value):
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]{2,}", value))


def valid_username(value):
    return bool(re.fullmatch(r"[\w.]{3,32}", value, re.UNICODE))


def get_session(handler):
    cookie = handler.headers.get("Cookie", "")
    sid = None
    for part in cookie.split(";"):
        part = part.strip()
        if part.startswith("session_id="):
            sid = part.split("=", 1)[1]
            break
    sess = sessions.get(sid)
    if sess:
        acc = accounts.get(sess.get("account_id"))
        if not acc or not acc.get("verified"):
            return sid, None
    return sid, sess


def rate_ok(handler):
    """Soft per-IP throttle for auth endpoints: 30 requests / 15 minutes."""
    ip = handler.client_address[0] if handler.client_address else "?"
    now = time.time()
    with lock:
        count, reset_at = attempts.get(ip, (0, now + 900))
        if now > reset_at:
            count, reset_at = 0, now + 900
        count += 1
        attempts[ip] = (count, reset_at)
        return count <= 30


class Handler(BaseHTTPRequestHandler):
    server_version = "XIVIVERITY/1.0"
    # HTTP/1.0 avoids keep-alive framing issues with the hosting provider's
    # reverse proxy, which otherwise truncates large HTML responses.
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s\n" % (fmt % args))

    def _send(self, body, code=200, content_type="text/html; charset=utf-8", extra_headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        # Tell reverse proxies not to gzip/rewrite the body: that would break
        # the Content-Length we advertise and truncate the page in browsers.
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate, no-transform")
        if not getattr(self, "_head", False):
            self.send_header("Connection", "close")
            self.close_connection = True
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if not getattr(self, "_head", False):
            self.wfile.write(body)

    def _send_json(self, obj, code=200, extra_headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(body, code, "application/json; charset=utf-8", extra_headers)

    def _send_file(self, path, content_type):
        with open(path, "rb") as f:
            body = f.read()
        self._send(body, 200, content_type)

    def _redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.end_headers()

    def _session_cookie(self, sid, remember=False):
        max_age = "; Max-Age=2592000" if remember else ""
        return "session_id=%s; Path=/; HttpOnly; SameSite=Lax%s" % (sid, max_age)

    def _stream_write(self, data):
        if isinstance(data, str):
            data = data.encode("utf-8")
        self.wfile.write(("%X\r\n" % len(data)).encode("ascii") + data + b"\r\n")
        self.wfile.flush()

    def _auth_page(self, ok, title, message):
        color = "#23a55a" if ok else "#fa777c"
        html = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" type="image/svg+xml" href="/icon.svg"><title>%s — XIVIVERITY</title>
<style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#1e1f22;color:#dbdee1;
font:15px/1.5 "Segoe UI",system-ui,sans-serif}
.box{max-width:440px;padding:48px 40px;background:#2b2d31;border:1px solid #3f4147;border-radius:12px;text-align:center}
.brand{font-size:18px;font-weight:700;color:#fff;margin-bottom:32px}
.dot{width:56px;height:56px;margin:0 auto 24px;border-radius:50%%;background:%s;display:grid;place-items:center;
font-size:28px;color:#fff}
h1{font-size:22px;color:#fff;margin:0 0 12px}
p{margin:0 0 28px;color:#949ba4}
a{display:inline-block;background:#5865f2;color:#fff;padding:12px 28px;border-radius:4px;text-decoration:none;font-weight:600}
a:hover{background:#4752c4}
</style></head><body><div class="box">
<div class="brand">XIVIVERITY</div>
<div class="dot">%s</div>
<h1>%s</h1><p>%s</p>
<a href="/login.html">Перейти ко входу</a>
</div></body></html>""" % (title, color, "✓" if ok else "!", title, message)
        self._send(html)

    # ---------------- GET ----------------
    def do_HEAD(self):
        # Health checks and reverse proxies use HEAD; serve headers without a body.
        self._head = True
        try:
            self.do_GET()
        finally:
            self._head = False

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        sid, sess = get_session(self)

        # public static
        if path.startswith("/assets/"):
            name = os.path.basename(path[len("/assets/"):])
            asset = os.path.join(HERE, "assets", name)
            if name and ".." not in name and os.path.isfile(asset):
                ctype = "image/jpeg"
                low = name.lower()
                if low.endswith(".png"): ctype = "image/png"
                elif low.endswith(".svg"): ctype = "image/svg+xml"
                elif low.endswith(".webp"): ctype = "image/webp"
                elif low.endswith(".gif"): ctype = "image/gif"
                elif low.endswith(".mp3"): ctype = "audio/mpeg"
                elif low.endswith(".ogg"): ctype = "audio/ogg"
                elif low.endswith(".wav"): ctype = "audio/wav"
                self._send_file(asset, ctype)
                return
            self._send_json({"error": "not found"}, 404)
            return

        if path in ("/icon.svg", "/favicon.ico"):
            self._send_file(os.path.join(HERE, "icon.svg"), "image/svg+xml")
            return

        if path == "/api/config":
            self._send_json({"smtp": bool(SMTP_HOST), "base_url": BASE_URL})
            return

        if path == "/api/verify":
            token = qs.get("token", [""])[0]
            aid, acc = find_by_token("verify", token) if token else (None, None)
            if not acc:
                self._auth_page(False, "Ссылка не найдена", "Проверь ссылку из письма или запроси новую.")
                return
            if not token_valid(acc, "verify"):
                self._auth_page(False, "Ссылка устарела", "Пройди регистрацию заново или напиши в поддержку.")
                return
            with lock:
                acc["verified"] = True
                acc["verify_hash"] = None
                acc["verify_expires"] = 0
                save_accounts()
            self._auth_page(True, "Почта подтверждена", "Теперь ты можешь войти в XIVIVERITY.")
            return

        if path == "/api/reset":
            token = qs.get("token", [""])[0]
            if token:
                self._redirect("/login.html?reset=" + quote(token))
            else:
                self._redirect("/login.html")
            return

        if path in ("/", "/login.html"):
            if sess:
                self._redirect("/index.html")
                return
            self._send_file(os.path.join(HERE, "login.html"), "text/html; charset=utf-8")
            return

        # protected
        if not sess:
            if path in ("/index.html", "/app"):
                self._redirect("/")
                return
            if path in ("/api/rooms", "/api/room_users", "/api/all_users", "/api/stream", "/api/me", "/api/poll"):
                self._send_json({"error": "unauthorized"}, 401)
                return

        if path in ("/", "/index.html", "/app"):
            self._send_file(os.path.join(HERE, "index.html"), "text/html; charset=utf-8")
        elif path == "/login.html":
            self._send_file(os.path.join(HERE, "login.html"), "text/html; charset=utf-8")
        elif path == "/api/rooms":
            with lock:
                names = sorted(rooms.keys())
            self._send_json({"rooms": names})
        elif path == "/api/room_users":
            room = qs.get("room", ["general"])[0]
            with lock:
                users = {u for u, (ts, r, idle) in presence.items()
                         if r == room and time.time() - ts < 4}
                users |= {c["user"] for c in connections if c["room"] == room}
            self._send_json({"users": sorted(users)})
        elif path == "/api/all_users":
            with lock:
                seen = {}
                for u, (ts, r, idle) in presence.items():
                    if time.time() - ts < 4:
                        seen[str(u).lower()] = "idle" if idle else "online"
                for c in connections:
                    seen[str(c["user"]).lower()] = "online"
                users = [{
                    "username": acc["username"],
                    "name": acc.get("display_name") or acc["username"],
                    "status": seen.get(acc["username"].lower())
                              or seen.get((acc.get("display_name") or acc["username"]).lower())
                              or "online",
                    "avatar": acc.get("avatar") or "",
                } for acc in accounts.values()
                    if acc["username"].lower() in seen
                    or (acc.get("display_name") or acc["username"]).lower() in seen]
            self._send_json({"users": users})
        elif path == "/api/friends":
            aid = sess["account_id"]
            with lock:
                me = accounts.get(aid, {})
                my_name = me.get("username", "")
                my_key = my_name.lower()
                friends = list(me.get("friends", []))
                incoming = list(me.get("friend_requests", []))
                outgoing = []
                for acc in accounts.values():
                    if my_key in acc.get("friend_requests", []):
                        outgoing.append(acc.get("username", ""))
                online = {}
                for u, (ts, r, idle) in presence.items():
                    if time.time() - ts < 4:
                        online[str(u).lower()] = "idle" if idle else "online"

            def resolve(key):
                acc = accounts.get(key) or accounts.get(name_index.get(str(key).lower(), ""))
                if acc:
                    return {"username": acc["username"],
                            "name": acc.get("display_name") or acc["username"],
                            "avatar": acc.get("avatar") or ""}
                return {"username": str(key), "name": str(key), "avatar": ""}

            self._send_json({
                "friends": [resolve(k) for k in friends],
                "incoming": [resolve(k) for k in incoming],
                "outgoing": [resolve(k) for k in outgoing],
                "online": sorted(
                    acc["username"] for acc in accounts.values()
                    if acc["username"].lower() in online
                    or (acc.get("display_name") or acc["username"]).lower() in online
                ),
                "statuses": {
                    acc["username"]: online.get(acc["username"].lower())
                    or online.get((acc.get("display_name") or acc["username"]).lower())
                    or "online"
                    for acc in accounts.values()
                },
            })
        elif path == "/api/poll":
            room = qs.get("room", ["general"])[0]
            after = qs.get("after", [""])[0]
            who = qs.get("user", [""])[0]
            idle = qs.get("idle", ["0"])[0] == "1"
            my_name = str(accounts.get(sess["account_id"], {}).get("username", "")).lower()
            if room.startswith("grp:"):
                g = groups.get(room[4:])
                if not g or my_name not in g.get("members", []):
                    self._send_json({"error": "unauthorized"}, 403)
                    return
            if who:
                with lock:
                    presence[who] = (time.time(), room, idle)
            with lock:
                msgs = list(rooms.get(room, {}).get("messages", []))
                users = sorted({c["user"] for c in connections if c["room"] == room})
                room_names = sorted(rooms.keys())
            if after:
                msgs = [m for m in msgs if str(m.get("ts", "")) > after]
            with lock:
                my_name = str(accounts.get(sess["account_id"], {}).get("username", "")).lower()
                dm_rooms = sorted(n[3:] for n in rooms if n.startswith("dm:")
                                  and my_name in n[3:].split("__"))
                active_call = None
                group_calls = []
                for cid, c in calls.items():
                    if c["status"] in ("ringing", "active") and my_name in (c["caller"], c["callee"]):
                        active_call = {"id": cid, "status": c["status"],
                                       "caller": c["caller"], "callee": c["callee"]}
                    if c.get("kind") == "group" and c["status"] == "active" and my_name in c.get("members", []):
                        group_calls.append({"id": cid, "group_id": c.get("group_id")})
            self._send_json({
                "messages": msgs[-100:],
                "users": users,
                "rooms": room_names,
                "dm_rooms": dm_rooms,
                "call": active_call,
                "group_calls": group_calls,
            })
        elif path == "/api/me":
            acc = accounts.get(sess["account_id"], {})
            self._send_json({
                "nickname": sess["nickname"],
                "username": acc.get("username", ""),
                "email": acc.get("email", ""),
                "avatar": acc.get("avatar") or "",
            })
        elif path == "/api/groups":
            my = str(accounts.get(sess["account_id"], {}).get("username", "")).lower()
            out = []
            for gid, g in groups.items():
                if my in g.get("members", []):
                    out.append({"id": gid, "name": g.get("name", ""),
                                "members": g.get("members", []), "invite": g.get("invite", "")})
            self._send_json({"groups": out})
        elif path == "/api/group_info":
            inv = qs.get("invite", [""])[0]
            found = None
            for gid, g in groups.items():
                if g.get("invite") == inv:
                    found = {"id": gid, "name": g.get("name", ""),
                             "members": len(g.get("members", []))}
                    break
            self._send_json({"ok": bool(found), "group": found})
        elif path == "/api/stream":
            room = qs.get("room", ["general"])[0]
            user = qs.get("user", ["friend"])[0]
            self._sse(room, user)
        else:
            self._send_json({"error": "not found"}, 404)

    def _sse(self, room, user):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        conn = {"id": str(uuid.uuid4()), "room": room, "user": user, "res": self}
        with lock:
            connections.append(conn)
            history = list(rooms.get(room, {}).get("messages", []))
        try:
            if history:
                payload = json.dumps({"type": "history", "messages": history}, ensure_ascii=False)
                self._stream_write("data: " + payload + "\n\n")
            else:
                self._stream_write(": connected\n\n")
        except Exception:
            pass
        broadcast(room, {"type": "join", "user": user})
        last_ping = time.time()
        try:
            while True:
                if time.time() - last_ping > 12:
                    self._stream_write(b": ping\n\n")
                    last_ping = time.time()
                time.sleep(0.25)
        except Exception:
            pass
        finally:
            remove_connection(conn["id"])

    # ---------------- POST ----------------
    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        sid, sess = get_session(self)
        length = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            data = {}

        # ---- test SMTP connection ----
        if path == "/api/test_mail":
            if not rate_ok(self):
                self._send_json({"ok": False, "error": "Слишком много попыток. Подожди 15 минут."}, 429)
                return
            to = str(data.get("email") or "").strip().lower()
            if not valid_email(to):
                self._send_json({"ok": False, "error": "Некорректный адрес почты"}, 400)
                return
            try:
                link = test_mail(to)
                self._send_json({"ok": True, "smtp": bool(SMTP_HOST), "dev_link": link})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 500)
            return

        # ---- registration ----
        if path == "/api/register":
            if not rate_ok(self):
                self._send_json({"ok": False, "error": "Слишком много попыток. Подожди 15 минут."}, 429)
                return
            email = str(data.get("email") or "").strip().lower()
            username = str(data.get("username") or "").strip()
            display = str(data.get("display_name") or "").strip()[:32]
            dob = str(data.get("dob") or "").strip()[:10]
            pwd = str(data.get("password") or "")
            if not email or not username or not pwd:
                self._send_json({"ok": False, "error": "Заполни все поля"}, 400)
                return
            if not valid_email(email):
                self._send_json({"ok": False, "error": "Некорректный адрес почты"}, 400)
                return
            if not valid_username(username):
                self._send_json({"ok": False, "error": "Имя пользователя: цифры, буквы, _ и точки (3-32)"}, 400)
                return
            if len(pwd) < 8:
                self._send_json({"ok": False, "error": "Пароль должен быть не короче 8 символов"}, 400)
                return
            with lock:
                if email in email_index:
                    self._send_json({"ok": False, "error": "Эта почта уже зарегистрирована"}, 409)
                    return
                if username.lower() in name_index:
                    self._send_json({"ok": False, "error": "Этот логин уже занят"}, 409)
                    return
                aid = str(uuid.uuid4())
                token = new_token()
                accounts[aid] = {
                    "id": aid,
                    "email": email,
                    "username": username,
                    "display_name": display or username,
                    "dob": dob,
                    "friends": [],
                    "friend_requests": [],
                    "password_hash": hash_password(pwd),
                    "verified": not AUTO_VERIFY,
                    "verify_hash": token_hash(token),
                    "verify_expires": time.time() + VERIFY_TTL,
                    "reset_hash": None,
                    "reset_expires": 0,
                    "created_at": now_iso(),
                }
                email_index[email] = aid
                name_index[username.lower()] = aid
                save_accounts()
            dev_link = None
            if not AUTO_VERIFY:
                try:
                    dev_link = verification_mail(email, token)
                except Exception as e:
                    sys.stderr.write("MAIL ERROR: %s\n" % e)
            self._send_json({
                "ok": True,
                "needs_verification": not AUTO_VERIFY,
                "email": email,
                "dev_link": dev_link,
                "error": None if SMTP_HOST else "Демо-режим: письмо сохранено в mail_outbox.txt",
            })
            return

        # ---- login ----
        if path == "/api/login":
            if not rate_ok(self):
                self._send_json({"ok": False, "error": "Слишком много попыток. Подожди 15 минут."}, 429)
                return
            login = str(data.get("login") or "").strip().lower()
            pwd = str(data.get("password") or "")
            remember = bool(data.get("remember"))
            if not login or not pwd:
                self._send_json({"ok": False, "error": "Заполни все поля"}, 400)
                return
            with lock:
                aid = email_index.get(login) or name_index.get(login)
                acc = accounts.get(aid) if aid else None
            if not acc or not check_password(pwd, acc.get("password_hash")):
                self._send_json({"ok": False, "error": "Неверный логин или пароль"}, 401)
                return
            if not acc.get("verified"):
                self._send_json({
                    "ok": False,
                    "error": "Сначала подтверди почту. Письмо отправлено при регистрации.",
                    "needs_verification": True,
                    "email": acc.get("email"),
                }, 403)
                return
            new_sid = str(uuid.uuid4())
            with lock:
                sessions[new_sid] = {"account_id": aid, "nickname": acc.get("display_name") or acc["username"]}
                save_sessions()
            self._send_json(
                {"ok": True, "nickname": sessions[new_sid]["nickname"], "needs_verification": False},
                extra_headers={"Set-Cookie": self._session_cookie(new_sid, remember)},
            )
            return

        # ---- resend verification ----
        if path == "/api/resend":
            email = str(data.get("email") or "").strip().lower()
            with lock:
                aid = email_index.get(email)
                acc = accounts.get(aid) if aid else None
                if not acc or acc.get("verified"):
                    self._send_json({"ok": True})
                    return
                token = new_token()
                acc["verify_hash"] = token_hash(token)
                acc["verify_expires"] = time.time() + VERIFY_TTL
                save_accounts()
            dev_link = None
            try:
                dev_link = verification_mail(email, token)
            except Exception as e:
                sys.stderr.write("MAIL ERROR: %s\n" % e)
            self._send_json({"ok": True, "dev_link": dev_link})
            return

        # ---- forgot password ----
        if path == "/api/forgot":
            if not rate_ok(self):
                self._send_json({"ok": False, "error": "Слишком много попыток. Подожди 15 минут."}, 429)
                return
            email = str(data.get("email") or "").strip().lower()
            with lock:
                aid = email_index.get(email)
                acc = accounts.get(aid) if aid else None
                if acc and acc.get("verified"):
                    token = new_token()
                    acc["reset_hash"] = token_hash(token)
                    acc["reset_expires"] = time.time() + RESET_TTL
                    save_accounts()
                else:
                    token = None
            dev_link = None
            if token:
                try:
                    dev_link = reset_mail(email, token)
                except Exception as e:
                    sys.stderr.write("MAIL ERROR: %s\n" % e)
            self._send_json({"ok": True, "dev_link": dev_link})
            return

        # ---- set new password ----
        if path == "/api/reset":
            token = str(data.get("token") or "").strip()
            pwd = str(data.get("password") or "")
            if len(pwd) < 8:
                self._send_json({"ok": False, "error": "Пароль должен быть не короче 8 символов"}, 400)
                return
            aid, acc = find_by_token("reset", token) if token else (None, None)
            if not acc or not token_valid(acc, "reset"):
                self._send_json({"ok": False, "error": "Ссылка недействительна или устарела"}, 400)
                return
            with lock:
                acc["password_hash"] = hash_password(pwd)
                acc["reset_hash"] = None
                acc["reset_expires"] = 0
                save_accounts()
            self._send_json({"ok": True})
            return

        # ---- voice calls ----
        if path.startswith("/api/call_"):
            if not sess:
                self._send_json({"error": "unauthorized"}, 401)
                return
            aid = sess["account_id"]
            me_low = str(accounts.get(aid, {}).get("username", "")).lower()

        if path == "/api/call_start":
            to = str(data.get("to") or "").strip().lower()
            with lock:
                target_id = name_index.get(to)
                target = accounts.get(target_id) if target_id else None
                if not target or target_id == aid:
                    self._send_json({"ok": False, "error": "Пользователь не найден"}, 404)
                    return
                for cid, c in calls.items():
                    if c["status"] in ("ringing", "active") and me_low in (c["caller"], c["callee"]):
                        self._send_json({"ok": False, "error": "У тебя уже есть звонок", "call_id": cid}, 409)
                        return
                cid = str(uuid.uuid4())
                calls[cid] = {"caller": me_low, "callee": to, "status": "ringing",
                              "signals": [], "created": time.time()}
            self._send_json({"ok": True, "call_id": cid})
            return

        if path == "/api/call_answer":
            cid = str(data.get("id") or "").strip()
            accept = bool(data.get("accept"))
            with lock:
                c = calls.get(cid)
                if not c or c["callee"] != me_low or c["status"] != "ringing":
                    self._send_json({"ok": False, "error": "Звонок не найден"}, 404)
                    return
                if accept:
                    c["status"] = "active"
                else:
                    log_call(c, False)
                    c["status"] = "ended"
            self._send_json({"ok": True})
            return

        if path == "/api/call_end":
            cid = str(data.get("id") or "").strip()
            with lock:
                c = calls.get(cid)
                if c and me_low in (c["caller"], c["callee"]):
                    log_call(c, c["status"] == "active")
                    c["status"] = "ended"
            self._send_json({"ok": True})
            return

        if path == "/api/call_signal":
            cid = str(data.get("id") or "").strip()
            sig = data.get("data")
            with lock:
                c = calls.get(cid)
                if not c or me_low not in (c["caller"], c["callee"]):
                    self._send_json({"ok": False, "error": "Звонок не найден"}, 404)
                    return
                c["signals"].append({"from": me_low, "data": sig})
            self._send_json({"ok": True})
            return

        if path == "/api/call_state":
            cid = str(data.get("id") or "").strip()
            after = int(data.get("after") or 0)
            with lock:
                c = calls.get(cid)
                if not c or me_low not in (c["caller"], c["callee"]):
                    self._send_json({"ok": False, "error": "Звонок не найден"}, 404)
                    return
                if c["status"] == "ringing" and time.time() - c["created"] > 60:
                    log_call(c, False)
                    c["status"] = "ended"
                result = {"status": c["status"], "caller": c["caller"], "callee": c["callee"],
                          "signals": c["signals"][after:]}
            self._send_json({"ok": True, **result})
            return

        # ---- group voice calls (full mesh, up to 6 participants) ----
        if path.startswith("/api/group_call_"):
            if not sess:
                self._send_json({"error": "unauthorized"}, 401)
                return
            aid = sess["account_id"]
            me_low = str(accounts.get(aid, {}).get("username", "")).lower()

        if path == "/api/group_call_start":
            gid = str(data.get("group") or "").strip()
            with lock:
                g = groups.get(gid)
                if not g or me_low not in g.get("members", []):
                    self._send_json({"ok": False, "error": "Нет доступа к группе"}, 403)
                    return
                existing = next((cid for cid, c in calls.items()
                                 if c.get("kind") == "group" and c.get("group_id") == gid
                                 and c["status"] == "active"), None)
                if existing:
                    c = calls[existing]
                    if me_low not in c["joined"]:
                        c["joined"].append(me_low)
                    self._send_json({"ok": True, "call_id": existing})
                    return
                cid = str(uuid.uuid4())
                calls[cid] = {"kind": "group", "group_id": gid, "owner": me_low,
                              "members": list(g.get("members", [])), "joined": [me_low],
                              "status": "active", "signals": [], "created": time.time()}
            self._send_json({"ok": True, "call_id": cid})
            return

        if path == "/api/group_call_state":
            cid = str(data.get("id") or "").strip()
            after = int(data.get("after") or 0)
            with lock:
                c = calls.get(cid)
                if not c or c.get("kind") != "group" or me_low not in c["members"]:
                    self._send_json({"ok": False, "error": "Звонок не найден"}, 404)
                    return
                my_sigs = [s for s in c["signals"] if s.get("to") == me_low]
                result = {"status": c["status"], "joined": list(c["joined"]),
                          "members": list(c["members"]), "signals": my_sigs[after:]}
            self._send_json({"ok": True, **result})
            return

        if path == "/api/group_call_signal":
            cid = str(data.get("id") or "").strip()
            to = str(data.get("to") or "").strip()
            sig = data.get("data")
            with lock:
                c = calls.get(cid)
                if not c or c.get("kind") != "group" or me_low not in c["joined"]:
                    self._send_json({"ok": False, "error": "Звонок не найден"}, 404)
                    return
                c["signals"].append({"from": me_low, "to": to, "data": sig})
                if len(c["signals"]) > 3000:
                    del c["signals"][:1000]
            self._send_json({"ok": True})
            return

        if path == "/api/group_call_leave":
            cid = str(data.get("id") or "").strip()
            with lock:
                c = calls.get(cid)
                if c and c.get("kind") == "group" and me_low in c["joined"]:
                    c["joined"].remove(me_low)
                    if not c["joined"]:
                        c["status"] = "ended"
            self._send_json({"ok": True})
            return

        if path == "/api/group_call_end":
            cid = str(data.get("id") or "").strip()
            with lock:
                c = calls.get(cid)
                if c and c.get("kind") == "group" and c.get("owner") == me_low:
                    c["status"] = "ended"
            self._send_json({"ok": True})
            return

        if path == "/api/friend_request":
            aid = sess["account_id"]
            target_name = str(data.get("username") or "").strip().lower()
            with lock:
                me = accounts.get(aid, {})
                target_id = name_index.get(target_name)
                target = accounts.get(target_id) if target_id else None
                if not target or target_id == aid:
                    self._send_json({"ok": False, "error": "Пользователь не найден"}, 404)
                    return
                my_key = me.get("username", "").lower()
                if my_key in target.get("friends", []):
                    self._send_json({"ok": False, "error": "Уже в друзьях"}, 400)
                    return
                if my_key in target.get("friend_requests", []):
                    self._send_json({"ok": True, "already": True})
                    return
                target.setdefault("friend_requests", []).append(my_key)
                save_accounts()
            self._send_json({"ok": True})
            return

        if path == "/api/friend_accept":
            aid = sess["account_id"]
            who = str(data.get("username") or "").strip().lower()
            with lock:
                me = accounts.get(aid, {})
                if who not in me.get("friend_requests", []):
                    self._send_json({"ok": False, "error": "Заявка не найдена"}, 404)
                    return
                me["friend_requests"].remove(who)
                other_id = name_index.get(who)
                other = accounts.get(other_id) if other_id else None
                my_key = me.get("username", "").lower()
                if other and my_key not in other.get("friends", []):
                    other.setdefault("friends", []).append(my_key)
                if my_key not in me.get("friends", []):
                    me.setdefault("friends", []).append(who)
                save_accounts()
            self._send_json({"ok": True})
            return

        if path == "/api/friend_decline":
            aid = sess["account_id"]
            who = str(data.get("username") or "").strip().lower()
            with lock:
                me = accounts.get(aid, {})
                if who in me.get("friend_requests", []):
                    me["friend_requests"].remove(who)
                    save_accounts()
            self._send_json({"ok": True})
            return

        if path == "/api/friend_remove":
            aid = sess["account_id"]
            who = str(data.get("username") or "").strip().lower()
            with lock:
                me = accounts.get(aid, {})
                if who in me.get("friends", []):
                    me["friends"].remove(who)
                other_id = name_index.get(who)
                other = accounts.get(other_id) if other_id else None
                my_key = me.get("username", "").lower()
                if other and my_key in other.get("friends", []):
                    other["friends"].remove(my_key)
                save_accounts()
            self._send_json({"ok": True})
            return

        if path == "/api/presence_off":
            if not sess:
                self._send_json({"ok": True})
                return
            nick = str(sess.get("nickname", "")).lower()
            with lock:
                for key in list(presence):
                    if str(key).lower() == nick:
                        del presence[key]
            self._send_json({"ok": True})
            return

        if path == "/api/logout":
            if sid:
                with lock:
                    gone = sessions.pop(sid, None)
                    if gone:
                        nick = str(gone.get("nickname", "")).lower()
                        still_online = any(
                            s.get("account_id") == gone.get("account_id")
                            for s in sessions.values()
                        )
                        if not still_online:
                            for key in list(presence):
                                if str(key).lower() == nick:
                                    del presence[key]
                    save_sessions()
            self._send_json({"ok": True},
                            extra_headers={"Set-Cookie": "session_id=; Path=/; Max-Age=0"})
            return

        # ---- protected API ----
        if not sess:
            self._send_json({"error": "unauthorized"}, 401)
            return
        current_user = sess["nickname"]
        aid = sess["account_id"]
        me_low = str(accounts.get(aid, {}).get("username", "")).lower()

        if path == "/api/rename":
            new_name = str(data.get("username") or "").strip()
            if not new_name or len(new_name) > 24:
                self._send_json({"ok": False, "error": "Введи имя до 24 символов"}, 400)
                return
            with lock:
                if aid in accounts:
                    accounts[aid]["display_name"] = new_name
                    save_accounts()
                for s in sessions.values():
                    if s.get("account_id") == aid:
                        s["nickname"] = new_name
                save_sessions()
            self._send_json({"ok": True, "nickname": new_name})

        elif path == "/api/avatar_set":
            # data URL image, small enough to store inline (max ~700KB)
            img = str(data.get("avatar") or "")
            if img == "data:image/png;base64," or not img:
                img = ""
            elif not img.startswith("data:image/") or len(img) > 2500000:
                self._send_json({"ok": False, "error": "Некорректное изображение"}, 400)
                return
            with lock:
                accounts[aid]["avatar"] = img
                save_accounts()
            self._send_json({"ok": True, "avatar": img})

        elif path == "/api/avatar_get":
            who = str(data.get("username") or "").strip().lower()
            target = accounts.get(name_index.get(who, ""), {})
            self._send_json({"ok": True, "avatar": target.get("avatar") or ""})

        elif path == "/api/group_create":
            name = str(data.get("name") or "").strip()[:40]
            members = data.get("members") or []
            if not name:
                self._send_json({"ok": False, "error": "Введи название группы"}, 400)
                return
            me = str(accounts.get(aid, {}).get("username", "")).lower()
            clean = []
            for m in members:
                key = str(m).strip().lower()
                if key and key != me and key in name_index:
                    clean.append(key)
            gid = str(uuid.uuid4())
            inv = secrets.token_urlsafe(10)
            with lock:
                groups[gid] = {"name": name, "members": [me] + clean,
                               "invite": inv, "messages": []}
                save_db()
            self._send_json({"ok": True, "id": gid, "invite": inv})

        elif path == "/api/group_join":
            inv = str(data.get("invite") or "").strip()
            me = str(accounts.get(aid, {}).get("username", "")).lower()
            with lock:
                target = next((g for g in groups.values() if g.get("invite") == inv), None)
                if not target:
                    self._send_json({"ok": False, "error": "Ссылка не найдена"}, 404)
                    return
                if me not in target["members"]:
                    target["members"].append(me)
                    save_db()
                gid = next(gid for gid, g in groups.items() if g is target)
            self._send_json({"ok": True, "id": gid, "name": target.get("name", "")})

        elif path == "/api/group_invite":
            gid = str(data.get("id") or "").strip()
            with lock:
                g = groups.get(gid)
                if not g:
                    self._send_json({"ok": False, "error": "Группа не найдена"}, 404)
                    return
                self._send_json({"ok": True, "invite": g.get("invite", "")})
            return

        elif path == "/api/message":
            room = str(data.get("room") or "general").strip() or "general"
            text = str(data.get("text") or "").strip()
            user = str(data.get("user") or current_user).strip() or current_user
            my_name = str(accounts.get(aid, {}).get("username", "")).lower()
            if room.startswith("grp:"):
                g = groups.get(room[4:])
                if not g or my_name not in g.get("members", []):
                    self._send_json({"error": "unauthorized"}, 403)
                    return
            reply = data.get("reply_to")
            if reply:
                reply = {
                    "id": str(reply.get("id") or ""),
                    "user": str(reply.get("user") or "")[:64],
                    "text": str(reply.get("text") or "")[:120],
                }
            if text:
                author_name = str(accounts.get(aid, {}).get("username", "")).lower()
                msg = {"id": str(uuid.uuid4()), "room": room, "user": user,
                       "text": text[:2000], "ts": now_iso(), "reply": reply,
                       "dev": author_name == "boss"}
                with lock:
                    rooms.setdefault(room, {"messages": []})["messages"].append(msg)
                    msgs = rooms[room]["messages"]
                    if len(msgs) > MAX_MESSAGES:
                        del msgs[:len(msgs) - MAX_MESSAGES]
                    save_db()
                broadcast(room, {"type": "message", "message": msg})
            self._send_json({"ok": True})

        elif path == "/api/react":
            msg_id = str(data.get("id") or "").strip()
            emoji = str(data.get("emoji") or "").strip()[:8]
            room = str(data.get("room") or "").strip()
            with lock:
                found = None
                for n, r in rooms.items():
                    for m in r.get("messages", []):
                        if m.get("id") == msg_id:
                            found = m; break
                    if found: break
                if found and emoji:
                    reacts = found.setdefault("reactions", {})
                    me = str(accounts.get(aid, {}).get("username", "")).lower()
                    arr = reacts.setdefault(emoji, [])
                    if me in arr: arr.remove(me)
                    else: arr.append(me)
                    if not arr: reacts.pop(emoji, None)
                    save_db()
                    broadcast(room, {"type": "message", "message": found})
            self._send_json({"ok": bool(found)})

        elif path == "/api/message_edit":
            msg_id = str(data.get("id") or "").strip()
            text = str(data.get("text") or "").strip()
            if not msg_id or not text:
                self._send_json({"ok": False, "error": "Пустое сообщение"}, 400)
                return
            with lock:
                found = False
                for room_data in rooms.values():
                    for m in room_data.get("messages", []):
                        if m.get("id") == msg_id and m.get("user") == current_user:
                            m["text"] = text[:2000]
                            m["edited"] = True
                            found = True
                            break
                    if found:
                        break
                if found:
                    save_db()
            self._send_json({"ok": found})
        elif path == "/api/create_room":
            name = str(data.get("room") or "").strip()
            created = False
            if name and len(name) <= 32:
                with lock:
                    created = name not in rooms
                    rooms.setdefault(name, {"messages": []})
                    save_db()
                broadcast_all({"type": "rooms_updated"})
            self._send_json({"ok": True, "created": created})

        elif path == "/api/rename_room":
            old = str(data.get("old") or "").strip()
            new = str(data.get("new") or "").strip()
            if old in rooms and new and len(new) <= 32 and new not in rooms:
                with lock:
                    rooms[new] = rooms.pop(old)
                    save_db()
                broadcast_all({"type": "rooms_updated"})
                self._send_json({"ok": True})
            else:
                self._send_json({"ok": False, "error": "Не удалось переименовать"}, 400)

        elif path == "/api/delete_room":
            name = str(data.get("room") or "").strip()
            if name in rooms and name != "general":
                with lock:
                    del rooms[name]
                    save_db()
                broadcast_all({"type": "rooms_updated"})
                self._send_json({"ok": True})
            else:
                self._send_json({"ok": False, "error": "Не удалось удалить"}, 400)

        elif path == "/api/group_rename":
            gid = str(data.get("id") or "").strip()
            name = str(data.get("name") or "").strip()
            my = str(accounts.get(aid, {}).get("username", "")).lower()
            with lock:
                g = groups.get(gid)
                if not g or my not in g.get("members", []):
                    self._send_json({"ok": False, "error": "Нет доступа"}, 403)
                    return
                g["name"] = name[:40] or g.get("name")
                save_db()
            self._send_json({"ok": True, "name": g["name"]})

        elif path == "/api/group_delete":
            gid = str(data.get("id") or "").strip()
            my = str(accounts.get(aid, {}).get("username", "")).lower()
            with lock:
                g = groups.get(gid)
                if not g or my not in g.get("members", []):
                    self._send_json({"ok": False, "error": "Нет доступа"}, 403)
                    return
                del groups[gid]
                rooms.pop("grp:" + gid, None)
                save_db()
            self._send_json({"ok": True})

        else:
            self._send_json({"error": "not found"}, 404)


def main():
    load_db()
    load_accounts()
    load_sessions()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    mode = "SMTP" if SMTP_HOST else "DEMO (mail_outbox.txt)"
    print("XIVIVERITY listening on http://localhost:%d [%s]" % (PORT, mode), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
