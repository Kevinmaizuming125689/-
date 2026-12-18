"""Nota Account + Cloud Library Backend:
- Supports Email (real EmailJS OTP) & International Phone (+E.164) login/register + Guest mode
- Supports User Avatar (base64 data URL) & Nickname during registration and in Profile page
- Supports REAL cross-device cloud sync via Supabase REST API (when cloud_config.json is configured)
- Automatic local disk persistence in %APPDATA%\\Nota\\userdata (survives restarts & reinstalls)
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


def _data_dir():
    d = os.environ.get("NOTA_DATA_DIR")
    if not d:
        if os.name == "nt":
            d = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Nota", "userdata")
        elif sys.platform == "darwin":
            d = os.path.join(os.path.expanduser("~"), "Library", "Application Support", "Nota", "userdata")
        else:
            d = os.path.join(os.path.expanduser("~"), ".nota", "userdata")
    os.makedirs(os.path.join(d, "library"), exist_ok=True)
    return d


DATA_DIR = _data_dir()
USERS_PATH = os.path.join(DATA_DIR, "users.json")
LIB_DIR = os.path.join(DATA_DIR, "library")
CLOUD_CFG_PATH = os.path.join(DATA_DIR, "cloud_config.json")
_BUNDLE_ROOT = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
BUNDLED_CFG_PATH = os.path.join(_BUNDLE_ROOT, "cloud_config.json")

_LOCK = threading.RLock()
_CODES = {}          # ident -> {"h": hash, "exp": ts, "tries": n, "sent": ts}
_MX_CACHE = {}       # domain -> (has_mx: bool, ts: float)
_SECRET = secrets.token_bytes(32)
EMAIL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9._%+\-]{0,62}[a-z0-9])?@(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$")

_COMMON_DOMAINS = [
    "gmail.com", "qq.com", "163.com", "126.com", "outlook.com", "hotmail.com",
    "icloud.com", "yahoo.com", "live.com", "foxmail.com", "sina.com", "sohu.com",
    "yeah.net", "proton.me", "protonmail.com", "me.com", "msn.com", "139.com",
    "aliyun.com", "aol.com", "vip.qq.com", "vip.163.com",
]
_BAD_TLDS = {"con", "cmo", "cm", "om", "ocm", "comm", "cpm", "vom", "xom", "nett", "orgg", "ed", "coom"}
_EXACT_TYPOS = {
    "gmil.com": "gmail.com", "gmial.com": "gmail.com", "gmal.com": "gmail.com",
    "gamil.com": "gmail.com", "gnail.com": "gmail.com", "gimail.com": "gmail.com",
    "gmail.con": "gmail.com", "gmail.co": "gmail.com", "gmail.cm": "gmail.com",
    "gmail.cmo": "gmail.com", "gmail.om": "gmail.com", "gmail.ocm": "gmail.com",
    "gmai.com": "gmail.com", "gmaill.com": "gmail.com", "gmaul.com": "gmail.com",
    "qq.con": "qq.com", "qq.cm": "qq.com", "qq.co": "qq.com", "qqq.com": "qq.com",
    "163.con": "163.com", "163.cm": "163.com", "126.con": "126.com",
    "outlok.com": "outlook.com", "outllok.com": "outlook.com", "outlook.con": "outlook.com",
    "hotmal.com": "hotmail.com", "hotmial.com": "hotmail.com", "hotmail.con": "hotmail.com",
    "iclod.com": "icloud.com", "icoud.com": "icloud.com", "icloud.con": "icloud.com",
    "yaho.com": "yahoo.com", "yahooo.com": "yahoo.com", "yahoo.con": "yahoo.com",
    "foxmal.com": "foxmail.com", "foxmail.con": "foxmail.com",
}


def _levenshtein1(a, b):
    if a == b:
        return 0
    if abs(len(a) - len(b)) > 1:
        return 2
    if len(a) == len(b):
        return sum(1 for x, y in zip(a, b) if x != y)
    if len(a) > len(b):
        a, b = b, a
    i = j = diffs = 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
        else:
            diffs += 1
            if diffs > 1:
                return 2
            j += 1
    return 1


def _domain_has_mx(domain):
    now = time.time()
    cached = _MX_CACHE.get(domain)
    if cached and now - cached[1] < 600:
        return cached[0]
    has_mx = None
    try:
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        proc = subprocess.run(
            ["nslookup", "-type=mx", domain],
            capture_output=True,
            timeout=4,
            creationflags=flags,
        )
        raw_out = (proc.stdout or b"") + b"\n" + (proc.stderr or b"")
        out = raw_out.decode("utf-8", errors="ignore") + "\n" + raw_out.decode("gbk", errors="ignore")
        low = out.lower()
        if "mail exchanger" in low or "mx preference" in low:
            has_mx = True
        elif "non-existent domain" in low or "nxdomain" in low or "can't find" in low or "no internal type" in low or "找不到" in out or "不存在" in out:
            has_mx = False
        elif "timed out" in low or "no response" in low:
            has_mx = None  # DNS unreachable
        else:
            # Answered by DNS server, but zero MX records returned
            has_mx = False
    except Exception:
        has_mx = None

    if has_mx is None:
        # Fallback to socket lookup only if nslookup failed to run/timed out
        try:
            socket.getaddrinfo(domain, 25)
            has_mx = True
        except Exception:
            has_mx = domain in _COMMON_DOMAINS
    _MX_CACHE[domain] = (bool(has_mx), now)
    return bool(has_mx)


def validate_email(raw_email, check_mx=True):
    """Validate email syntax, detect common typos (e.g. gmil.com, gmail.con), and verify DNS MX record."""
    s = str(raw_email or "").strip().lower()
    if not s or "@" not in s or ".." in s or not EMAIL_RE.match(s):
        return {"valid": False, "email": s, "reason": "invalid_format", "suggestion": ""}
    local, domain = s.split("@", 1)
    if domain in _EXACT_TYPOS:
        return {"valid": False, "email": s, "reason": "typo", "suggestion": f"{local}@{_EXACT_TYPOS[domain]}"}
    tld = domain.rsplit(".", 1)[-1]
    if tld in _BAD_TLDS:
        # Try matching base with .com
        base = domain.rsplit(".", 1)[0] + ".com"
        sugg = f"{local}@{base}" if base in _COMMON_DOMAINS else ""
        return {"valid": False, "email": s, "reason": "typo" if sugg else "invalid_domain", "suggestion": sugg}
    if domain not in _COMMON_DOMAINS:
        for cand in _COMMON_DOMAINS:
            if len(domain) >= 5 and _levenshtein1(domain, cand) == 1:
                return {"valid": False, "email": s, "reason": "typo", "suggestion": f"{local}@{cand}"}
    if check_mx and domain not in _COMMON_DOMAINS:
        if not _domain_has_mx(domain):
            return {"valid": False, "email": s, "reason": "no_mx", "suggestion": ""}
    return {"valid": True, "email": s, "reason": "", "suggestion": ""}


def _hash_password(password):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120000)
    return f"pbkdf2${salt.hex()}${dk.hex()}"


def _verify_password(password, stored):
    if not stored or not str(stored).startswith("pbkdf2$"):
        return False
    try:
        _, salt_hex, dk_hex = str(stored).split("$", 2)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), 120000)
        return hmac.compare_digest(dk.hex(), dk_hex)
    except Exception:
        return False


def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def get_cloud_config():
    """Load Supabase + EmailJS config from bundled cloud_config.json or %APPDATA%\\Nota\\userdata\\cloud_config.json."""
    cfg = _read_json(BUNDLED_CFG_PATH, {})
    user_cfg = _read_json(CLOUD_CFG_PATH, {})
    if isinstance(user_cfg, dict):
        cfg.update({k: v for k, v in user_cfg.items() if v})
    return cfg


def _load_users():
    db = _read_json(USERS_PATH, {"users": {}, "sessions": {}})
    db.setdefault("users", {})
    db.setdefault("sessions", {})
    # If NotaSetup.exe just installed/reinstalled, invalidate all prior login sessions so user must sign in again
    relogin_flag = os.path.join(DATA_DIR, ".force_relogin")
    if os.path.isfile(relogin_flag):
        try:
            os.remove(relogin_flag)
        except Exception:
            pass
        if db["sessions"]:
            db["sessions"] = {}
            _write_json(USERS_PATH, db)
    return db


def _hash_code(ident, code):
    return hmac.new(_SECRET, (ident + ":" + code).encode(), hashlib.sha256).hexdigest()


def _hash_token(tok):
    return hashlib.sha256(tok.encode()).hexdigest()


E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")


def _sanitize_avatar(raw):
    av = str(raw or "").strip()
    if av and av.startswith("data:image/") and len(av) <= 220000:
        return av
    return ""


def normalize_ident(raw):
    """Accept either an email address or an E.164 international phone number. Returns (kind, normalized)."""
    s = str(raw or "").strip()
    if "@" in s:
        low = s.lower()
        return ("email", low) if EMAIL_RE.match(low) else ("", "")
    p = re.sub(r"[\s\-().]", "", s)
    if p.startswith("00"):
        p = "+" + p[2:]
    return ("phone", p) if E164_RE.match(p) else ("", "")


def mask_ident(ident):
    if "@" in ident:
        name, dom = ident.split("@", 1)
        if len(name) <= 2:
            return name[0] + "*@" + dom
        return name[:2] + "***@" + dom
    return ident[:4] + "****" + ident[-3:] if len(ident) > 8 else ident


# ==================== Supabase Cloud Sync Helpers ====================
def _sb_headers(cfg, prefer=None):
    key = cfg.get("supabase_anon_key", "").strip()
    h = {
        "apikey": key,
        "Content-Type": "application/json",
    }
    if key and not key.startswith("sb_"):
        h["Authorization"] = "Bearer " + key
    if prefer:
        h["Prefer"] = prefer
    return h


def _sb_enabled(cfg=None):
    c = cfg if cfg is not None else get_cloud_config()
    return bool(str(c.get("supabase_url") or "").strip().startswith("http") and str(c.get("supabase_anon_key") or "").strip())


def _sb_request(method, table_query, body=None, prefer=None, retries=3):
    cfg = get_cloud_config()
    if not _sb_enabled(cfg):
        return None, None
    base = cfg["supabase_url"].strip().rstrip("/")
    url = f"{base}/rest/v1/{table_query}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    last_err = None
    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for attempt in range(max(1, retries)):
        req = urllib.request.Request(url, data=data, method=method, headers=_sb_headers(cfg, prefer=prefer))
        try:
            # On final retry, bypass potentially broken Windows system proxy
            if attempt == retries - 1 and retries > 1:
                with direct_opener.open(req, timeout=20) as r:
                    raw = r.read().decode("utf-8")
                    return r.status, (json.loads(raw) if raw else None)
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read().decode("utf-8")
                return r.status, (json.loads(raw) if raw else None)
        except Exception as e:
            last_err = e
            if attempt < retries - 1:
                time.sleep(0.5 * (attempt + 1))
    print(f"[Nota Supabase] {method} {table_query} error after {retries} tries: {last_err}", flush=True)
    return None, None


def _sb_sync_user_up(u_rec):
    if not _sb_enabled():
        return False
    payload = {
        "id": u_rec["id"],
        "ident": u_rec.get("ident") or u_rec.get("phone", ""),
        "nickname": u_rec.get("nickname", ""),
        "avatar": u_rec.get("avatar", ""),
        "updated_at": int(time.time()),
    }
    st, _ = _sb_request(
        "POST",
        "nota_users?on_conflict=id",
        body=payload,
        prefer="resolution=merge-duplicates,return=minimal",
    )
    if st is not None and 200 <= st < 300:
        return True
    # Fallback: if a large base64 avatar caused payload rejection/timeout, still ensure account exists in cloud
    if payload.get("avatar"):
        payload["avatar"] = ""
        st2, _ = _sb_request(
            "POST",
            "nota_users?on_conflict=id",
            body=payload,
            prefer="resolution=merge-duplicates,return=minimal",
        )
        return st2 is not None and 200 <= st2 < 300
    return False


def _sb_fetch_user_status(uid, ident=None):
    """Return (user_row_or_None, cloud_ok: bool). Distinguishes 'not found' from 'network/cloud error'."""
    if not _sb_enabled():
        return None, True
    st, rows = _sb_request("GET", f"nota_users?id=eq.{urllib.parse.quote(uid)}&select=*")
    if st == 200 and isinstance(rows, list):
        if rows:
            return rows[0], True
        if ident:
            st2, rows2 = _sb_request("GET", f"nota_users?ident=eq.{urllib.parse.quote(ident)}&select=*")
            if st2 == 200 and isinstance(rows2, list) and rows2:
                return rows2[0], True
        return None, True
    return None, False


def _sb_fetch_user(uid, ident=None):
    row, _ = _sb_fetch_user_status(uid, ident=ident)
    return row


def _sb_sync_library_up(uid, lib_obj):
    if not _sb_enabled() or uid == "guest":
        return False
    st, _ = _sb_request(
        "POST",
        "nota_libraries?on_conflict=user_id",
        body={
            "user_id": uid,
            "data": lib_obj,
            "updated_at": int(time.time()),
        },
        prefer="resolution=merge-duplicates,return=minimal",
    )
    return st is not None and 200 <= st < 300


def _sb_fetch_library_status(uid):
    if not _sb_enabled() or uid == "guest":
        return None, True
    st, rows = _sb_request("GET", f"nota_libraries?user_id=eq.{urllib.parse.quote(uid)}&select=data,updated_at")
    if st == 200 and isinstance(rows, list):
        if rows and isinstance(rows[0].get("data"), dict):
            return rows[0]["data"], True
        return None, True
    return None, False


def _sb_fetch_library(uid):
    data, _ = _sb_fetch_library_status(uid)
    return data


def _bg_retry_pending_sync(ident, uid):
    """Heal any account whose initial cloud upload failed during registration."""
    def _worker():
        for delay in (2, 8, 25):
            time.sleep(delay)
            with _LOCK:
                db = _load_users()
                u_rec = db["users"].get(ident)
                if not u_rec or not u_rec.get("cloud_pending"):
                    return
                u_copy = dict(u_rec)
                acc_lib = _read_json(_lib_path(uid), {"tabs": [], "activeTabId": None, "tabSeq": 1})
            ok_u = _sb_sync_user_up(u_copy)
            ok_l = _sb_sync_library_up(uid, acc_lib)
            if ok_u and ok_l:
                with _LOCK:
                    db2 = _load_users()
                    if ident in db2["users"]:
                        db2["users"][ident].pop("cloud_pending", None)
                        _write_json(USERS_PATH, db2)
                return
    threading.Thread(target=_worker, daemon=True).start()


# ==================== EmailJS & Twilio Delivery ====================
def _send_emailjs(email, code):
    """Send a real 6-digit verification code email via EmailJS REST API."""
    cfg = get_cloud_config()
    sid = str(cfg.get("emailjs_service_id") or "").strip()
    tid = str(cfg.get("emailjs_template_id") or "").strip()
    pub = str(cfg.get("emailjs_public_key") or "").strip()
    priv = str(cfg.get("emailjs_private_key") or "").strip()
    if not (sid and tid and pub):
        return None, "no-emailjs"
    payload = {
        "service_id": sid,
        "template_id": tid,
        "user_id": pub,
        "template_params": {
            "to_email": email,
            "email": email,
            "code": code,
            "passcode": code,
            "otp": code,
            "app_name": "Nota",
        },
    }
    if priv:
        payload["accessToken"] = priv
    req = urllib.request.Request(
        "https://api.emailjs.com/api/v1.0/email/send",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "Origin": "http://localhost"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return (200 <= r.status < 300), ""
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", errors="ignore")[:120]
        except Exception:
            pass
        return False, f"emailjs-http-{e.code}: {detail}"
    except Exception as e:
        return False, f"emailjs-{e}"


def _send_sms(phone, text):
    cfg = _read_json(os.path.join(DATA_DIR, "sms_config.json"), {})
    sid = cfg.get("account_sid") or os.environ.get("NOTA_TWILIO_SID")
    tok = cfg.get("auth_token") or os.environ.get("NOTA_TWILIO_TOKEN")
    frm = cfg.get("from") or os.environ.get("NOTA_TWILIO_FROM")
    msid = cfg.get("messaging_service_sid") or os.environ.get("NOTA_TWILIO_MSID")
    if not (sid and tok and (frm or msid)):
        return None, "no-provider"
    data = {"To": phone, "Body": text}
    if msid:
        data["MessagingServiceSid"] = msid
    else:
        data["From"] = frm
    req = urllib.request.Request(
        f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
        data=urllib.parse.urlencode(data).encode(),
        method="POST",
    )
    req.add_header("Authorization", "Basic " + base64.b64encode(f"{sid}:{tok}".encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return (200 <= r.status < 300), ""
    except urllib.error.HTTPError as e:
        return False, f"sms-http-{e.code}"
    except Exception as e:
        return False, f"sms-{e}"


# ==================== Auth & Profile Public API ====================
def _public_user(u):
    if not u:
        return None
    ident = u.get("ident") or u.get("phone", "")
    return {
        "id": u["id"],
        "email": ident,
        "phone": mask_ident(ident),
        "ident": mask_ident(ident),
        "nickname": u.get("nickname", ""),
        "avatar": u.get("avatar", ""),
        "cloudSync": _sb_enabled(),
    }


def check_email(raw_email):
    res = validate_email(raw_email, check_mx=True)
    if not res["valid"]:
        return 200, {**res, "exists": False}
    email = res["email"]
    uid = hashlib.sha256(email.encode()).hexdigest()[:16]
    with _LOCK:
        db = _load_users()
        exists = email in db["users"]
    if not exists and _sb_enabled():
        exists = bool(_sb_fetch_user(uid))
    return 200, {**res, "exists": exists}


def send_code(raw_ident, mode="register"):
    v = validate_email(raw_ident, check_mx=True)
    if not v["valid"]:
        return 400, {"error": "invalid_email", "reason": v["reason"], "suggestion": v["suggestion"]}
    ident = v["email"]
    if mode in ("register", "reset"):
        uid = hashlib.sha256(ident.encode()).hexdigest()[:16]
        with _LOCK:
            db = _load_users()
            exists = ident in db["users"]
        if not exists and _sb_enabled():
            cloud_u, cloud_ok = _sb_fetch_user_status(uid, ident=ident)
            exists = bool(cloud_u)
            if mode == "reset" and not exists and not cloud_ok:
                return 503, {"error": "cloud_unreachable"}
        if mode == "register" and exists:
            return 409, {"error": "email_exists"}
        if mode == "reset" and not exists:
            return 404, {"error": "user_not_found"}

    now = time.time()
    with _LOCK:
        old = _CODES.get(ident)
        if old and now - old["sent"] < 55:
            return 429, {"error": "too_fast", "retryAfter": int(60 - (now - old["sent"]))}
        code = "%06d" % secrets.randbelow(1000000)
        _CODES[ident] = {"h": _hash_code(ident, code), "exp": now + 300, "tries": 0, "sent": now}

    ok, err = _send_emailjs(ident, code)
    if ok is None:
        print(f"[Nota demo OTP] {ident} -> {code}", flush=True)
        return 200, {"ok": True, "devMode": True, "devCode": code, "channel": "email"}
    if not ok:
        if "emailjs-http-403" in str(err):
            cfg = get_cloud_config()
            return 200, {
                "ok": True,
                "devMode": False,
                "channel": "email",
                "clientEmailJs": {
                    "service_id": str(cfg.get("emailjs_service_id") or "").strip(),
                    "template_id": str(cfg.get("emailjs_template_id") or "").strip(),
                    "user_id": str(cfg.get("emailjs_public_key") or "").strip(),
                    "to_email": ident,
                    "code": code,
                },
            }
        with _LOCK:
            _CODES.pop(ident, None)
        return 502, {"error": "sms_failed", "detail": err}
    return 200, {"ok": True, "devMode": False, "channel": "email"}


def register_account(raw_email, code, nickname, password, confirm_password, avatar="", migrate_guest=True):
    v = validate_email(raw_email, check_mx=True)
    if not v["valid"]:
        return 400, {"error": "invalid_email", "reason": v["reason"], "suggestion": v["suggestion"]}
    ident = v["email"]
    nick = str(nickname or "").strip()[:32]
    if not nick:
        return 400, {"error": "nickname_required"}
    pw = str(password or "")
    cpw = str(confirm_password or "")
    if len(pw) < 6:
        return 400, {"error": "password_short"}
    if pw != cpw:
        return 400, {"error": "password_mismatch"}
    code = re.sub(r"\D", "", str(code or ""))
    if len(code) != 6:
        return 400, {"error": "invalid_input"}

    with _LOCK:
        rec = _CODES.get(ident)
        if not rec or time.time() > rec["exp"]:
            return 400, {"error": "code_expired"}
        rec["tries"] += 1
        if rec["tries"] > 6:
            _CODES.pop(ident, None)
            return 429, {"error": "too_many_tries"}
        if not hmac.compare_digest(rec["h"], _hash_code(ident, code)):
            return 400, {"error": "code_wrong"}
        _CODES.pop(ident, None)

        db = _load_users()
        uid = hashlib.sha256(ident.encode()).hexdigest()[:16]
        if ident in db["users"]:
            return 409, {"error": "email_exists"}
        if _sb_enabled():
            cloud_u, _ = _sb_fetch_user_status(uid, ident=ident)
            if cloud_u:
                return 409, {"error": "email_exists"}

        pw_hash = _hash_password(pw)
        u_rec = {
            "id": uid,
            "ident": ident,
            "phone": ident,
            "nickname": nick,
            "avatar": _sanitize_avatar(avatar),
            "password_hash": pw_hash,
            "created": int(time.time()),
        }
        db["users"][ident] = u_rec
        token = secrets.token_urlsafe(32)
        db["sessions"][_hash_token(token)] = {"ident": ident, "phone": ident, "t": int(time.time())}
        _write_json(USERS_PATH, db)

        if migrate_guest:
            _merge_guest_into(uid)
        # Ensure _pw is persisted inside library record for cross-device password login via Supabase
        up = _lib_path(uid)
        acc_lib = _read_json(up, {"tabs": [], "activeTabId": None, "tabSeq": 1})
        acc_lib["_pw"] = pw_hash
        _write_json(up, acc_lib)
        ok_u = _sb_sync_user_up(u_rec)
        ok_l = _sb_sync_library_up(uid, acc_lib)
        if _sb_enabled() and not (ok_u and ok_l):
            u_rec["cloud_pending"] = True
            _write_json(USERS_PATH, db)
            _bg_retry_pending_sync(ident, uid)
    return 200, {"ok": True, "token": token, "isNew": True, "user": _public_user(u_rec)}


def login_password(raw_email, password, migrate_guest=True):
    v = validate_email(raw_email, check_mx=False)
    if not v["valid"]:
        return 400, {"error": "invalid_email", "reason": v["reason"], "suggestion": v["suggestion"]}
    ident = v["email"]
    pw = str(password or "")
    if not pw:
        return 400, {"error": "password_required"}
    uid = hashlib.sha256(ident.encode()).hexdigest()[:16]

    with _LOCK:
        db = _load_users()
        u_rec = db["users"].get(ident)
        if not u_rec and _sb_enabled():
            cloud_u, ok_u = _sb_fetch_user_status(uid, ident=ident)
            cloud_lib, ok_l = _sb_fetch_library_status(uid)
            if not ok_u and not ok_l:
                return 503, {"error": "cloud_unreachable"}
            if cloud_u or (isinstance(cloud_lib, dict) and cloud_lib.get("_pw")):
                u_rec = {
                    "id": (cloud_u.get("id") if cloud_u and cloud_u.get("id") else uid),
                    "ident": ident,
                    "phone": ident,
                    "nickname": str((cloud_u or {}).get("nickname") or ident.split("@")[0]).strip()[:32],
                    "avatar": _sanitize_avatar((cloud_u or {}).get("avatar") or ""),
                    "password_hash": (cloud_lib.get("_pw", "") if isinstance(cloud_lib, dict) else ""),
                    "created": int(time.time()),
                }
                db["users"][ident] = u_rec
                if isinstance(cloud_lib, dict):
                    _write_json(_lib_path(u_rec["id"]), cloud_lib)
                if not cloud_u:
                    # Heal missing nota_users row in Supabase when nota_libraries had the account
                    threading.Thread(target=_sb_sync_user_up, args=(dict(u_rec),), daemon=True).start()
        if not u_rec:
            return 404, {"error": "user_not_found"}
        pw_hash = u_rec.get("password_hash") or ""
        if not pw_hash:
            # Fallback check local/cloud library _pw
            lib_local = _read_json(_lib_path(u_rec["id"]), {})
            pw_hash = lib_local.get("_pw", "")
            if not pw_hash and _sb_enabled():
                cloud_lib2, _ = _sb_fetch_library_status(u_rec["id"])
                if isinstance(cloud_lib2, dict) and cloud_lib2.get("_pw"):
                    pw_hash = cloud_lib2["_pw"]
                    u_rec["password_hash"] = pw_hash
                    _write_json(_lib_path(u_rec["id"]), cloud_lib2)
        if not _verify_password(pw, pw_hash):
            return 401, {"error": "wrong_password"}

        token = secrets.token_urlsafe(32)
        db["sessions"][_hash_token(token)] = {"ident": ident, "phone": ident, "t": int(time.time())}
        _write_json(USERS_PATH, db)
        if migrate_guest:
            _merge_guest_into(u_rec["id"])
        if u_rec.get("cloud_pending") and _sb_enabled():
            _bg_retry_pending_sync(ident, u_rec["id"])
    return 200, {"ok": True, "token": token, "isNew": False, "user": _public_user(u_rec)}


def reset_password(raw_email, code, new_password, confirm_password):
    v = validate_email(raw_email, check_mx=False)
    if not v["valid"]:
        return 400, {"error": "invalid_email", "reason": v["reason"], "suggestion": v["suggestion"]}
    ident = v["email"]
    pw = str(new_password or "")
    cpw = str(confirm_password or "")
    if len(pw) < 6:
        return 400, {"error": "password_short"}
    if pw != cpw:
        return 400, {"error": "password_mismatch"}
    code = re.sub(r"\D", "", str(code or ""))
    if len(code) != 6:
        return 400, {"error": "invalid_input"}

    with _LOCK:
        rec = _CODES.get(ident)
        if not rec or time.time() > rec["exp"]:
            return 400, {"error": "code_expired"}
        rec["tries"] += 1
        if rec["tries"] > 6:
            _CODES.pop(ident, None)
            return 429, {"error": "too_many_tries"}
        if not hmac.compare_digest(rec["h"], _hash_code(ident, code)):
            return 400, {"error": "code_wrong"}
        _CODES.pop(ident, None)

        db = _load_users()
        uid = hashlib.sha256(ident.encode()).hexdigest()[:16]
        u_rec = db["users"].get(ident)
        if not u_rec and _sb_enabled():
            cloud_u, ok_u = _sb_fetch_user_status(uid, ident=ident)
            if not ok_u:
                return 503, {"error": "cloud_unreachable"}
            if cloud_u:
                u_rec = {
                    "id": cloud_u.get("id") or uid,
                    "ident": ident,
                    "phone": ident,
                    "nickname": str(cloud_u.get("nickname") or "").strip()[:32],
                    "avatar": _sanitize_avatar(cloud_u.get("avatar") or ""),
                    "created": int(time.time()),
                }
                db["users"][ident] = u_rec
        if not u_rec:
            return 404, {"error": "user_not_found"}

        pw_hash = _hash_password(pw)
        u_rec["password_hash"] = pw_hash
        _write_json(USERS_PATH, db)

        up = _lib_path(uid)
        acc_lib = _read_json(up, {"tabs": [], "activeTabId": None, "tabSeq": 1})
        if not acc_lib.get("tabs") and _sb_enabled():
            cloud_lib = _sb_fetch_library(uid)
            if isinstance(cloud_lib, dict) and cloud_lib.get("tabs"):
                acc_lib = cloud_lib
        acc_lib["_pw"] = pw_hash
        _write_json(up, acc_lib)
        _sb_sync_library_up(uid, acc_lib)
    return 200, {"ok": True}


def change_password(token, old_password, new_password, confirm_password):
    if not token:
        return 401, {"error": "unauthorized"}
    pw_old = str(old_password or "")
    pw_new = str(new_password or "")
    pw_cfm = str(confirm_password or "")
    if len(pw_new) < 6:
        return 400, {"error": "password_short"}
    if pw_new != pw_cfm:
        return 400, {"error": "password_mismatch"}
    with _LOCK:
        db = _load_users()
        s = db["sessions"].get(_hash_token(token))
        if not s:
            return 401, {"error": "unauthorized"}
        key = s.get("ident") or s.get("phone")
        u = db["users"].get(key)
        if not u:
            return 404, {"error": "not_found"}
        uid = u["id"]
        stored = u.get("password_hash") or _read_json(_lib_path(uid), {}).get("_pw", "")
        if not stored and _sb_enabled():
            cloud_lib = _sb_fetch_library(uid)
            if isinstance(cloud_lib, dict):
                stored = cloud_lib.get("_pw", "")
        if not stored or not _verify_password(pw_old, stored):
            return 401, {"error": "wrong_password"}
        pw_hash = _hash_password(pw_new)
        u["password_hash"] = pw_hash
        _write_json(USERS_PATH, db)
        up = _lib_path(uid)
        acc_lib = _read_json(up, {"tabs": [], "activeTabId": None, "tabSeq": 1})
        if not acc_lib.get("tabs") and _sb_enabled():
            cloud_lib = _sb_fetch_library(uid)
            if isinstance(cloud_lib, dict) and cloud_lib.get("tabs"):
                acc_lib = cloud_lib
        acc_lib["_pw"] = pw_hash
        _write_json(up, acc_lib)
        _sb_sync_library_up(uid, acc_lib)
    return 200, {"ok": True}


def verify_code(raw_ident, code, avatar="", nickname="", migrate_guest=True):
    kind, ident = normalize_ident(raw_ident)
    code = re.sub(r"\D", "", str(code or ""))
    if not ident or len(code) != 6:
        return 400, {"error": "invalid_input"}
    with _LOCK:
        rec = _CODES.get(ident)
        if not rec or time.time() > rec["exp"]:
            return 400, {"error": "code_expired"}
        rec["tries"] += 1
        if rec["tries"] > 6:
            _CODES.pop(ident, None)
            return 429, {"error": "too_many_tries"}
        if not hmac.compare_digest(rec["h"], _hash_code(ident, code)):
            return 400, {"error": "code_wrong"}
        _CODES.pop(ident, None)

        db = _load_users()
        uid = hashlib.sha256(ident.encode()).hexdigest()[:16]
        is_new = ident not in db["users"]
        if is_new:
            # Pull existing profile from Supabase cloud if logging in on a new device!
            cloud_u = _sb_fetch_user(uid)
            db["users"][ident] = {
                "id": uid,
                "ident": ident,
                "phone": ident,
                "nickname": (nickname or (cloud_u.get("nickname", "") if cloud_u else "")).strip()[:32],
                "avatar": (avatar or (cloud_u.get("avatar", "") if cloud_u else ""))[:220000],
                "created": int(time.time()),
            }
            if cloud_u:
                is_new = False
        else:
            if avatar:
                db["users"][ident]["avatar"] = str(avatar)[:220000]
            if nickname:
                db["users"][ident]["nickname"] = str(nickname).strip()[:32]

        token = secrets.token_urlsafe(32)
        db["sessions"][_hash_token(token)] = {"ident": ident, "phone": ident, "t": int(time.time())}
        _write_json(USERS_PATH, db)
        u_rec = db["users"][ident]
        if migrate_guest:
            _merge_guest_into(uid)
        _sb_sync_user_up(u_rec)
    return 200, {"ok": True, "token": token, "isNew": is_new, "user": _public_user(u_rec)}


def update_profile(token, avatar=None, nickname=None):
    if not token:
        return 401, {"error": "unauthorized"}
    with _LOCK:
        db = _load_users()
        s = db["sessions"].get(_hash_token(token))
        if not s:
            return 401, {"error": "unauthorized"}
        key = s.get("ident") or s.get("phone")
        u = db["users"].get(key)
        if not u:
            return 404, {"error": "not_found"}
        if avatar is not None:
            u["avatar"] = _sanitize_avatar(avatar)
        if nickname is not None:
            u["nickname"] = str(nickname).strip()[:32]
        _write_json(USERS_PATH, db)
        _sb_sync_user_up(u)
        return 200, {"ok": True, "user": _public_user(u)}


def user_from_token(token):
    if not token:
        return None
    with _LOCK:
        db = _load_users()
        s = db["sessions"].get(_hash_token(token))
        if not s:
            return None
        key = s.get("ident") or s.get("phone")
        u = db["users"].get(key)
        return _public_user(u) if u else None


def logout(token):
    if not token:
        return
    with _LOCK:
        db = _load_users()
        if db["sessions"].pop(_hash_token(token), None) is not None:
            _write_json(USERS_PATH, db)


def _lib_path(owner):
    owner = re.sub(r"[^a-zA-Z0-9_-]", "", owner or "guest") or "guest"
    return os.path.join(LIB_DIR, owner + ".json")


def _draft_path(owner):
    owner = re.sub(r"[^a-zA-Z0-9_-]", "", owner or "guest") or "guest"
    return os.path.join(LIB_DIR, owner + ".draft.json")


def _merge_guest_into(uid):
    gp = _lib_path("guest")
    guest = _read_json(gp, None)
    if not guest or not guest.get("tabs"):
        return
    up = _lib_path(uid)
    acc = _read_json(up, {"tabs": [], "activeTabId": None, "tabSeq": 1})
    tag = secrets.token_hex(3)
    for t in guest["tabs"]:
        t["id"] = f"m{tag}_{t.get('id', 'tab')}"
        acc["tabs"].append(t)
    _write_json(up, acc)
    _write_json(gp, {"tabs": [], "activeTabId": None, "tabSeq": 1})
    _sb_sync_library_up(uid, acc)


def get_library(token):
    u = user_from_token(token) if token else None
    owner = u["id"] if u else "guest"
    # Clean up any uncommitted pre-save draft from a previous session that closed without saving
    try:
        dp = _draft_path(owner)
        if os.path.isfile(dp):
            os.remove(dp)
    except Exception:
        pass
    local_lib = _read_json(_lib_path(owner), {"tabs": [], "activeTabId": None, "tabSeq": 1})
    if u and _sb_enabled():
        if not local_lib.get("tabs"):
            # New device / empty local library: fetch full library from Supabase cloud synchronously
            cloud_lib = _sb_fetch_library(owner)
            if cloud_lib and cloud_lib.get("tabs"):
                _write_json(_lib_path(owner), cloud_lib)
                local_lib = cloud_lib
        else:
            # Local library already has scores -> return IMMEDIATELY (<50ms) and check cloud freshness in background!
            def _bg_check_cloud(uid, local_saved):
                try:
                    st, rows = _sb_request("GET", f"nota_libraries?user_id=eq.{urllib.parse.quote(uid)}&select=updated_at")
                    if st == 200 and isinstance(rows, list) and rows:
                        cloud_ts = int(rows[0].get("updated_at") or 0)
                        if cloud_ts > int(local_saved or 0) + 5:
                            cloud_lib = _sb_fetch_library(uid)
                            if isinstance(cloud_lib, dict) and cloud_lib.get("saved", 0) > int(local_saved or 0):
                                with _LOCK:
                                    cur = _read_json(_lib_path(uid), {})
                                    if int(cloud_lib.get("saved") or 0) > int(cur.get("saved") or 0):
                                        _write_json(_lib_path(uid), cloud_lib)
                except Exception:
                    pass
            threading.Thread(target=_bg_check_cloud, args=(owner, local_lib.get("saved", 0)), daemon=True).start()
    safe_lib = {k: v for k, v in local_lib.items() if k != "_pw"}
    return 200, {"owner": owner, "loggedIn": bool(u), "cloudSync": bool(u and _sb_enabled()), **safe_lib}


def stage_library(token, payload):
    """Pre-save draft in background as soon as the user edits, so clicking Save is an instant atomic rename."""
    u = user_from_token(token) if token else None
    owner = u["id"] if u else "guest"
    tabs = payload.get("tabs")
    if not isinstance(tabs, list):
        return 400, {"error": "bad_payload"}
    lib_obj = {
        "tabs": tabs,
        "activeTabId": payload.get("activeTabId"),
        "tabSeq": int(payload.get("tabSeq") or 1),
        "saved": int(time.time()),
    }
    with _LOCK:
        prev = _read_json(_lib_path(owner), {})
        if isinstance(prev, dict) and prev.get("_pw"):
            lib_obj["_pw"] = prev["_pw"]
        _write_json(_draft_path(owner), lib_obj)
    return 200, {"ok": True, "staged": True}


def commit_library(token):
    """Instantly promote the pre-saved draft to the real library file (<2ms atomic rename) + async cloud sync."""
    u = user_from_token(token) if token else None
    owner = u["id"] if u else "guest"
    dp = _draft_path(owner)
    lp = _lib_path(owner)
    with _LOCK:
        if not os.path.isfile(dp):
            return 404, {"error": "no_draft"}
        os.replace(dp, lp)
    if u and _sb_enabled():
        def _bg_sync():
            lib_obj = _read_json(lp, None)
            if isinstance(lib_obj, dict):
                _sb_sync_library_up(owner, lib_obj)
        threading.Thread(target=_bg_sync, daemon=True).start()
    return 200, {"ok": True, "committed": True, "owner": owner, "cloudSync": bool(u and _sb_enabled())}


def discard_library(token):
    """Delete any uncommitted pre-save draft immediately."""
    u = user_from_token(token) if token else None
    owner = u["id"] if u else "guest"
    with _LOCK:
        dp = _draft_path(owner)
        try:
            if os.path.isfile(dp):
                os.remove(dp)
        except Exception:
            pass
    return 200, {"ok": True, "discarded": True}


def save_library(token, payload):
    u = user_from_token(token) if token else None
    owner = u["id"] if u else "guest"
    tabs = payload.get("tabs")
    if not isinstance(tabs, list):
        return 400, {"error": "bad_payload"}
    lib_obj = {
        "tabs": tabs,
        "activeTabId": payload.get("activeTabId"),
        "tabSeq": int(payload.get("tabSeq") or 1),
        "saved": int(time.time()),
    }
    with _LOCK:
        prev = _read_json(_lib_path(owner), {})
        if isinstance(prev, dict) and prev.get("_pw"):
            lib_obj["_pw"] = prev["_pw"]
        _write_json(_lib_path(owner), lib_obj)
        dp = _draft_path(owner)
        try:
            if os.path.isfile(dp):
                os.remove(dp)
        except Exception:
            pass
    if u and _sb_enabled():
        threading.Thread(target=_sb_sync_library_up, args=(owner, lib_obj), daemon=True).start()
    return 200, {"ok": True, "owner": owner, "count": len(tabs), "cloudSync": bool(u and _sb_enabled())}
