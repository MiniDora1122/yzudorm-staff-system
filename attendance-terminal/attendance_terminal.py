# Copyright (c) 2026 Tay Yang Long. All Rights Reserved. Designed & Developed by Tay Yang Long.
"""Dorm attendance kiosk: keyboard-emulating card reader + online account punch.

Device credentials and queued card payloads are protected with Windows DPAPI.
ENCRYPTED_HTTP additionally protects every API payload with AES-256-GCM.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import ssl
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ctypes import wintypes
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC


APP_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "DormAttendanceTerminal"
CONFIG_PATH = APP_DIR / "device.json"
DB_PATH = APP_DIR / "queue.db"
INSTALLATION_PATH = APP_DIR / "installation-id"
_IDENTITY_CACHE: tuple[float, dict] | None = None


class ApiError(RuntimeError):
    def __init__(self, message: str, status: int, code: str = ""):
        super().__init__(message)
        self.status = status
        self.code = code

    def rejects_card_event(self) -> bool:
        return self.code in {
            "INVALID_CARD_UID", "CARD_NOT_REGISTERED", "INVALID_TIME", "INVALID_TIMEZONE",
            "TIME_OUT_OF_RANGE", "INVALID_EVENT_ID", "INVALID_SEQUENCE", "INVALID_METHOD",
            "EVENT_ID_REUSED", "SEQUENCE_REUSED", "DUPLICATE_EVENT",
        }


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _blob(data: bytes):
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    return DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))), buffer


def dpapi(data: bytes, *, decrypt=False) -> bytes:
    if os.name != "nt":
        raise RuntimeError("打卡終端僅支援 Windows DPAPI。")
    source, keepalive = _blob(data)
    output = DATA_BLOB()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.POINTER(DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    function = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    if decrypt:
        ok = function(ctypes.byref(source), None, None, None, None, 0, ctypes.byref(output))
    else:
        ok = function(ctypes.byref(source), None, None, None, None, 0, ctypes.byref(output))
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(output.pbData, ctypes.c_void_p))


def load_config() -> dict | None:
    if not CONFIG_PATH.exists():
        return None
    data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    data["secret"] = dpapi(base64.b64decode(data.pop("secret_dpapi")), decrypt=True).decode()
    return data


def save_config(data: dict):
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        stored = dict(data)
        stored["secret_dpapi"] = base64.b64encode(dpapi(stored.pop("secret").encode())).decode()
        temporary = CONFIG_PATH.with_suffix(".tmp")
        temporary.write_text(json.dumps(stored, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, CONFIG_PATH)
    except OSError as exc:
        raise RuntimeError("中央主機已受理註冊，但終端無法保存設定。請檢查 Windows 帳號及裝置資料夾權限。") from exc


def device_identity() -> dict:
    global _IDENTITY_CACHE
    if _IDENTITY_CACHE and time.time() - _IDENTITY_CACHE[0] < 300:
        return _IDENTITY_CACHE[1]
    APP_DIR.mkdir(parents=True, exist_ok=True)
    if not INSTALLATION_PATH.exists():
        INSTALLATION_PATH.write_text(str(uuid.uuid4()), encoding="ascii")
    macs = []
    try:
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command",
             "Get-NetAdapter -Physical | Where-Object {$_.Status -eq 'Up'} | ForEach-Object {$_.MacAddress}"],
            capture_output=True, text=True,
            timeout=5, creationflags=0x08000000 if os.name == "nt" else 0,
        )
        for value in completed.stdout.splitlines():
            compact = "".join(re.findall(r"[0-9A-Fa-f]", value))
            if len(compact) == 12:
                mac = ":".join(compact[index:index + 2] for index in range(0, 12, 2)).upper()
                if mac not in macs:
                    macs.append(mac)
    except (OSError, subprocess.SubprocessError):
        pass
    if not macs:
        compact = f"{uuid.getnode():012X}"
        macs.append(":".join(compact[index:index + 2] for index in range(0, 12, 2)))
    result = {
        "installation_id": INSTALLATION_PATH.read_text(encoding="ascii").strip(),
        "computer_name": socket.gethostname(),
        "mac_addresses": sorted(macs),
    }
    _IDENTITY_CACHE = (time.time(), result)
    return result


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _transport_key(secret: bytes, direction: str) -> bytes:
    return hmac.new(secret, f"dorm-attendance/{direction}/v1".encode(), hashlib.sha256).digest()


def import_package(path: str, passphrase: str) -> dict:
    return import_package_data(Path(path).read_text(encoding="utf-8"), passphrase)


def import_package_data(package_text: str, passphrase: str) -> dict:
    envelope = json.loads(package_text)
    if not isinstance(envelope, dict) or envelope.get("format") != "dorm-attendance-provision-v1":
        raise ValueError("不是有效的打卡終端註冊包。")
    salt, nonce = _unb64(envelope["salt"]), _unb64(envelope["nonce"])
    key = PBKDF2HMAC(
        algorithm=hashes.SHA256(), length=32, salt=salt,
        iterations=int(envelope.get("iterations", 300000)),
    ).derive(passphrase.encode())
    try:
        plaintext = AESGCM(key).decrypt(
            nonce, _unb64(envelope["ciphertext"]), b"dorm-attendance-provision-v1"
        )
    except InvalidTag as exc:
        raise ValueError("無法解開註冊包。請確認註冊包密碼，或請管理員重新下載檔案。") from exc
    config = json.loads(plaintext)
    if config.get("format") != "dorm-attendance-device-v1":
        raise ValueError("註冊包內容格式不相容。")
    signed_json(config, "/attendance-api/activate", {
        "activation_token": config.get("activation_token", ""),
    })
    config.pop("activation_token", None)
    config.pop("activation_expires_at", None)
    save_config(config)
    return config


class Queue:
    def __init__(self):
        APP_DIR.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(DB_PATH, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.execute("CREATE TABLE IF NOT EXISTS queue (sequence INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT UNIQUE, payload BLOB NOT NULL, synced_at TEXT, response TEXT)")
        if "failure" not in {column[1] for column in self.db.execute("PRAGMA table_info(queue)")}:
            self.db.execute("ALTER TABLE queue ADD COLUMN failure TEXT")
        # Legacy online reservations were always marked synced, even before transmission.
        self.db.execute("UPDATE queue SET payload=X'' WHERE synced_at IS NOT NULL AND length(payload)>0")
        self.db.commit()
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.lock = threading.Lock()
        self.prune()

    def prune(self, retention_days: int = 90):
        """Keep every unsent punch and only the recent synchronized history."""
        cutoff = (datetime.now().astimezone() - timedelta(days=retention_days)).isoformat()
        with getattr(self, "lock", threading.Lock()):
            self.db.execute("DELETE FROM queue WHERE synced_at IS NOT NULL AND synced_at < ?", (cutoff,))
            self.db.commit()

    def add_card(self, uid: str) -> dict:
        event_id = str(uuid.uuid4())
        with self.lock:
            cursor = self.db.execute("INSERT INTO queue(event_id,payload) VALUES(?,?)", (event_id, b""))
            sequence = cursor.lastrowid
            payload = {
                "event_id": event_id, "sequence": sequence, "occurred_at": datetime.now().astimezone().isoformat(),
                "method": "CARD", "card_uid": uid, "offline": False,
            }
            self.db.execute("UPDATE queue SET payload=? WHERE sequence=?", (dpapi(json.dumps(payload).encode()), sequence))
            self.db.commit()
        return payload

    def pending(self):
        with self.lock:
            rows = self.db.execute("SELECT sequence,event_id,payload FROM queue WHERE synced_at IS NULL AND failure IS NULL ORDER BY sequence").fetchall()
        for sequence, event_id, protected in rows:
            try:
                payload = json.loads(dpapi(protected, decrypt=True))
                if not isinstance(payload, dict) or payload.get("method") != "CARD" or payload.get("event_id") != event_id or payload.get("sequence") != sequence:
                    raise ValueError("Invalid queued punch")
            except (OSError, RuntimeError, ValueError):
                self.reject(sequence, "UNREADABLE")
                continue
            yield sequence, event_id, payload

    def reject(self, sequence: int, code: str):
        with self.lock, self.db:
            self.db.execute("UPDATE queue SET failure=? WHERE sequence=? AND synced_at IS NULL", (code, sequence))

    def counts(self):
        with self.lock:
            pending, rejected, unreadable = self.db.execute(
                "SELECT count(*) FILTER (WHERE failure IS NULL), "
                "count(*) FILTER (WHERE failure IS NOT NULL AND failure!='UNREADABLE'), "
                "count(*) FILTER (WHERE failure='UNREADABLE') FROM queue WHERE synced_at IS NULL"
            ).fetchone()
        return dict(pending=pending, rejected=rejected, unreadable=unreadable)

    def synced(self, sequence: int, response: dict):
        with self.lock:
            history = {key: value for key, value in response.items() if key not in {"draft", "draft_version", "step_token"}}
            protected = base64.b64encode(dpapi(json.dumps(history, ensure_ascii=False).encode())).decode()
            self.db.execute("UPDATE queue SET synced_at=?,response=?,payload=X'',failure=NULL WHERE sequence=?", (datetime.now().astimezone().isoformat(), protected, sequence))
            cutoff = (datetime.now().astimezone() - timedelta(days=90)).isoformat()
            self.db.execute("DELETE FROM queue WHERE synced_at IS NOT NULL AND synced_at < ?", (cutoff,))
            self.db.commit()

    def reserve_online(self, payload: dict) -> dict:
        """Reserve a sequence in the same durable counter used by offline card punches."""
        with self.lock:
            cursor = self.db.execute(
                "INSERT INTO queue(event_id,payload,synced_at,response) VALUES(?,?,?,?)",
                (payload["event_id"], b"", datetime.now().astimezone().isoformat(), "ONLINE_PENDING"),
            )
            payload["sequence"] = cursor.lastrowid
            self.db.commit()
        return payload


def server_response(request: urllib.request.Request) -> tuple[int, bytes]:
    target = urlsplit(request.full_url)
    loopback = target.hostname in {"127.0.0.1", "localhost", "::1"}
    try:
        if loopback and target.scheme == "http":
            # HTTP on this port carries application-encrypted traffic and needs no TLS context or proxy.
            opener = urllib.request.OpenerDirector()
            opener.add_handler(urllib.request.HTTPHandler())
            opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
            opener.add_handler(urllib.request.HTTPErrorProcessor())
            open_request = opener.open
        elif loopback:
            open_request = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        else:
            open_request = urllib.request.urlopen
        with open_request(request, timeout=10) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, exc.read()
    except (urllib.error.URLError, OSError) as exc:
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        if isinstance(reason, ssl.SSLError):
            message = "中央主機 HTTPS 憑證或加密連線驗證失敗，請檢查網址與憑證。"
        elif isinstance(reason, socket.gaierror):
            message = "找不到中央主機，請檢查網址及 DNS。"
        elif isinstance(reason, TimeoutError):
            message = "中央主機連線逾時，請檢查網路、連接埠與防火牆。"
        elif isinstance(reason, ConnectionRefusedError):
            message = "中央主機拒絕連線，請確認打卡服務已啟動且連接埠正確。"
        else:
            message = "無法連到中央主機，請檢查網路與註冊使用的中央網址。"
        host = f"[{target.hostname}]" if target.hostname and ":" in target.hostname else target.hostname
        origin = f"{target.scheme}://{host}"
        if target.port is not None:
            origin += f":{target.port}"
        error_number = getattr(reason, "winerror", None) or getattr(reason, "errno", None)
        if isinstance(error_number, int):
            origin += f"，系統錯誤 {error_number}"
        raise RuntimeError(f"{message}（{origin}）") from exc


def json_response(status: int, body: bytes) -> dict:
    try:
        result = json.loads(body)
    except ValueError:
        result = None
    if status >= 400:
        problem = result.get("error") if isinstance(result, dict) else None
        if isinstance(problem, dict):
            raise ApiError(problem.get("message") or f"伺服器回應 HTTP {status}。", status, problem.get("code", ""))
        message = ("中央網址找不到打卡 API（HTTP 404），請檢查網址與反向代理設定。"
                   if status == 404 else f"中央主機回應 HTTP {status}，請檢查主機服務與反向代理。")
        raise ApiError(message, status)
    if not isinstance(result, dict):
        raise RuntimeError("中央網址未回傳打卡 API 資料，請確認網址、連接埠與反向代理。")
    return result


def unsigned_json(url: str, path: str, payload: dict) -> dict:
    body = json.dumps(payload, separators=(",", ":")).encode()
    request = urllib.request.Request(url.rstrip("/") + path, body, {"Content-Type": "application/json"})
    return json_response(*server_response(request))


def signed_json(config: dict, path: str, payload: dict) -> dict:
    payload = dict(payload)
    payload.setdefault("_device", device_identity())
    if config.get("transport_mode") == "ENCRYPTED_HTTP":
        return encrypted_json(config, path, payload)
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    timestamp = str(int(time.time()))
    nonce = secrets.token_hex(16)
    canonical = "\n".join(["POST", path, timestamp, nonce, hashlib.sha256(body).hexdigest()]).encode()
    signature = hmac.new(config["secret"].encode(), canonical, hashlib.sha256).hexdigest()
    headers = {
        "Content-Type": "application/json", "X-Attendance-Device": config["device_id"],
        "X-Attendance-Timestamp": timestamp, "X-Attendance-Nonce": nonce,
        "X-Attendance-Signature": signature,
    }
    request = urllib.request.Request(config["server"].rstrip("/") + path, body, headers)
    return json_response(*server_response(request))


def encrypted_json(config: dict, path: str, payload: dict) -> dict:
    request_id = secrets.token_hex(16)
    timestamp = str(int(time.time()))
    nonce = secrets.token_bytes(12)
    method = "POST"
    aad = "\n".join([
        method, path, config["device_id"], request_id, timestamp, "1"
    ]).encode()
    plaintext = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    secret = config["secret"].encode()
    envelope = {
        "device_id": config["device_id"], "request_id": request_id,
        "timestamp": timestamp, "key_version": 1, "nonce": _b64(nonce),
        "ciphertext": _b64(AESGCM(_transport_key(secret, "request")).encrypt(nonce, plaintext, aad)),
    }
    body = json.dumps(envelope, separators=(",", ":")).encode()
    request = urllib.request.Request(
        config["server"].rstrip("/") + path, body, {"Content-Type": "application/json"}
    )
    response_status, response_body = server_response(request)
    try:
        response_envelope = json.loads(response_body)
    except ValueError:
        response_envelope = None
    if not isinstance(response_envelope, dict) or "ciphertext" not in response_envelope:
        if response_status >= 400:
            json_response(response_status, response_body)
        raise RuntimeError(f"中央主機未回傳加密打卡 API 資料（HTTP {response_status}），請檢查中央網址與傳輸模式。")
    try:
        if response_envelope.get("request_id") != request_id or int(response_envelope["status"]) != response_status:
            raise ValueError
        response_nonce = _unb64(response_envelope["nonce"])
        response_aad = "\n".join([
            str(response_status), path, config["device_id"], request_id, "1"
        ]).encode()
        result = json.loads(AESGCM(_transport_key(secret, "response")).decrypt(
            response_nonce, _unb64(response_envelope["ciphertext"]), response_aad
        ))
    except Exception as exc:
        raise RuntimeError(f"伺服器回應無法驗證（HTTP {response_status}）。") from exc
    if response_status >= 400:
        problem = result.get("error", {})
        raise ApiError(problem.get("message", f"伺服器錯誤 HTTP {response_status}"), response_status, problem.get("code", ""))
    return result


KIOSK_HTML = """<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>宿舍工讀生上下班打卡</title><style>
*{box-sizing:border-box}body{margin:0;font-family:"Microsoft JhengHei UI",sans-serif;background:#f3f6fb;color:#102a43}.top{background:#0e3768;color:#fff;padding:18px 28px}.top small{color:#bdd7f2}.wrap{max-width:980px;margin:34px auto;padding:0 22px}.card{background:#fff;border-radius:18px;box-shadow:0 10px 30px #17324d18;padding:42px;text-align:center}.eyebrow{color:#1556a3;font-size:13px;font-weight:800;letter-spacing:.12em}.status{font-size:34px;font-weight:800;margin:18px 0 8px}.detail{color:#61758a;min-height:28px}.scan-box{max-width:520px;margin:26px auto 0;text-align:left}.scan-box label{font-weight:700}.scan{font-size:20px;letter-spacing:.08em;text-align:center;border:2px solid #8fb5df}.scan:focus{border-color:#1556a3;box-shadow:0 0 0 4px #1556a322;outline:0}.actions{display:flex;gap:12px;justify-content:center;margin-top:28px;flex-wrap:wrap}button{border:0;border-radius:10px;padding:13px 22px;font:600 16px inherit;cursor:pointer}.primary{background:#1556a3;color:#fff}.muted{background:#e8eef7;color:#12355b}.warning{color:#b54708}.error{color:#b42318}.success{color:#198754}dialog{border:0;border-radius:16px;padding:26px;box-shadow:0 20px 60px #0004;min-width:min(440px,90vw)}label{display:block;text-align:left;margin:12px 0 5px}input,select,textarea{width:100%;padding:11px;border:1px solid #cbd5e1;border-radius:8px;font:inherit}textarea{min-height:110px;resize:vertical}.hint{font-size:13px;color:#708090;margin-top:16px}@media(max-width:600px){.card{padding:28px 18px}.status{font-size:26px}}
[hidden]{display:none!important}
#punchDialog{max-width:calc(100% - 24px);max-height:90dvh;overflow:auto}
</style><body><header class="top"><b>宿舍工讀生上下班打卡</b><br><small>Dorm Attendance Terminal</small></header><main class="wrap"><section class="card"><div class="eyebrow" id="device">ATTENDANCE</div><div class="warning hint" id="connectionStatus" aria-live="polite"></div><div class="status" id="status" role="status" aria-live="polite" aria-atomic="true">請刷學生證或使用帳號打卡</div><div id="queueStatus" class="hint" aria-live="polite"></div><div class="detail" id="detail">Scan student card or use your account</div><div class="scan-box"><label for="card">學生證刷卡區 <small>Student card scanner</small></label><input class="scan" id="card" autocomplete="off" inputmode="none" placeholder="請刷學生證，讀卡機輸入 UID 後按 Enter" autofocus><div class="hint">請先點一下此欄位再刷卡；一般 USB 讀卡機會像鍵盤一樣輸入卡片 UID 並送出 Enter。</div></div><div class="actions"><button class="primary" onclick="account.showModal()">使用帳號打卡 <small>Account</small></button><button class="muted" onclick="setup.showModal()">裝置註冊 <small>Device setup</small></button></div><p class="hint">刷卡後請勿重複操作；離線刷卡會安全保存並自動同步。</p></section></main>
<dialog id="account"><form method="dialog" onsubmit="accountPunch(event)"><h2>帳號打卡 <small>Account punch</small></h2><label>帳號 Username</label><input id="username" required><label>密碼 Password</label><input id="password" type="password" required><div class="actions"><button class="muted" type="button" onclick="account.close()">取消</button><button class="primary">打卡</button></div></form></dialog>
<dialog id="setup"><h2>裝置註冊 <small>Device setup</small></h2><form method="dialog" onsubmit="enroll(event)"><label>HTTPS 中央系統網址 <small>Server URL</small></label><input id="serverUrl" type="url" placeholder="https://example.edu.tw" required><label>一次性註冊碼 <small>One-time token</small></label><input id="enrollToken" required><div class="actions"><button class="primary">HTTPS 註冊</button></div></form><hr><form method="dialog" onsubmit="register(event)"><h3>加密 HTTP 註冊包 <small>Encrypted package</small></h3><label>.dormclock 檔案</label><input id="package" type="file" accept=".dormclock" required><label>註冊包密碼 <small>Package password</small></label><input id="packagePassword" type="password" required><div class="actions"><button class="muted" type="button" onclick="setup.close()">取消 Cancel</button><button class="primary">匯入 Import</button></div></form></dialog>
<dialog id="reasonDialog"><form method="dialog" onsubmit="submitReason(event)"><h2>填寫異常事由 <small>Attendance reason</small></h2><label>原因分類 <small>Category</small></label><select id="reasonCategory"><option>交通延誤</option><option>忘記刷卡</option><option selected>其他</option></select><label>事由 <small>Reason</small></label><textarea id="reasonText" maxlength="1000" required></textarea><div id="arrivalWrap" hidden><label>實際到班時間 <small>Actual arrival</small></label><input id="arrivalTime" type="datetime-local"></div><div class="actions"><button class="muted" type="button" onclick="reasonDialog.close()">稍後填寫 Later</button><button class="primary">送出 Submit</button></div></form></dialog>
<dialog id="punchDialog" aria-labelledby="punchTitle">
  <form method="dialog" id="punchForm">
    <h2 id="punchTitle"></h2><p id="punchTime"></p>
    <div id="directionFields" class="actions">
      <button class="primary" name="direction" value="IN">上班卡</button>
      <button class="primary" name="direction" value="OUT">下班卡</button>
    </div>
    <div id="workLogFields" hidden>
      <label for="workLogContent">工作日誌 <small>Work log</small></label>
      <textarea id="workLogContent" maxlength="10000"></textarea>
      <div class="actions"><button class="primary">提交日誌並完成下班</button></div>
    </div>
    <p id="punchError" class="error" role="alert"></p>
    <div class="actions"><button class="muted" type="button" onclick="punchDialog.close()">稍後處理</button></div>
  </form>
</dialog>
<script>const token='__TOKEN__',card=document.querySelector('#card'),statusEl=document.querySelector('#status'),detail=document.querySelector('#detail');
async function api(path,data){let r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-Kiosk-Token':token},body:JSON.stringify(data)}),j=await r.json();if(!r.ok)throw Error(j.error||'操作失敗');return j}let resultTimer;
function show(t,d='',kind=''){clearTimeout(resultTimer);statusEl.textContent=t;statusEl.className='status '+kind;detail.textContent=d;resultTimer=setTimeout(()=>{statusEl.textContent='請刷學生證或使用帳號打卡';statusEl.className='status';detail.textContent='Scan student card or use your account'},6000)}
let pendingReason=null, pendingPunch=null, punchTimeout, busy=false;
function handle(r){
  if(r.status==='OFFLINE'){show('刷卡時間已保留','同步後請到「我的工作日誌」查看待辦。','warning');return}
  if(r.status==='DUPLICATE'){show('已收到打卡','請勿重複操作。','warning');return}
  if(r.step_token){openPunch(r);return}
  if(r.punch_step==='DIRECTION'||r.punch_step==='WORK_LOG'){show('打卡待完成','請到「我的工作日誌」繼續。','warning');return}
  const direction={IN:'上班',OUT:'下班',UNKNOWN:'待確認'}[r.direction]||r.direction;
  show(`${r.student}｜${direction}打卡完成`,`${r.location}｜${r.shift||'未對應排班'}`,r.status==='NORMAL'?'success':'warning');
  if(r.requires_reason)openReason(r);
}
function resetPunchTimeout(){clearTimeout(punchTimeout);punchTimeout=setTimeout(()=>punchDialog.close(),120000)}
function openPunch(r){
  pendingPunch=r;
  const choosing=r.punch_step==='DIRECTION';
  punchTitle.textContent=choosing?'請選擇卡別':'完成下班打卡';
  punchTime.textContent=new Date(r.occurred_at).toLocaleString('zh-TW',{timeZone:'Asia/Taipei'});
  directionFields.hidden=!choosing;
  workLogFields.hidden=choosing;
  workLogContent.required=!choosing;
  workLogContent.value=r.draft||'';
  punchError.textContent='';
  show(choosing?'等待確認卡別':'下班待完成','打卡時間已記錄。','warning');
  if(!punchDialog.open)punchDialog.showModal();
  (choosing?directionFields.querySelector('button'):workLogContent).focus();
  resetPunchTimeout();
}
punchDialog.addEventListener('input',resetPunchTimeout);
punchDialog.addEventListener('close',()=>{clearTimeout(punchTimeout);pendingPunch=null;workLogContent.value='';punchError.textContent=''});
punchForm.addEventListener('submit',async e=>{
  e.preventDefault();
  if(!pendingPunch||busy)return;
  const punch=pendingPunch;
  const body={event_id:punch.event_id,step_token:punch.step_token};
  if(punch.punch_step==='DIRECTION')body.direction=e.submitter?.value;
  else{body.content=workLogContent.value;body.draft_version=punch.draft_version}
  busy=true;
  try{
    const result=await api('/step',body);
    if(!punchDialog.open||pendingPunch!==punch)return;
    if(result.step_token)openPunch(result);
    else{punchDialog.close();handle(result)}
  }catch(x){if(punchDialog.open)punchError.textContent=x.message}
  finally{busy=false}
});
function openReason(r){pendingReason=r;reasonText.value='';arrivalTime.value='';arrivalWrap.hidden=!r.requires_arrival_time;arrivalTime.required=!!r.requires_arrival_time;reasonDialog.showModal()}async function submitReason(e){e.preventDefault();if(!pendingReason)return;try{await api('/reason',{event_id:pendingReason.event_id,category:reasonCategory.value,reason:reasonText.value,claimed_arrival_at:arrivalTime.value||null});reasonDialog.close();pendingReason=null;show('事由已送交管理員','打卡紀錄已保留。','success')}catch(x){show('事由尚未送出',x.message,'error')}}
card.addEventListener('keydown',async e=>{if(e.key!=='Enter')return;let uid=card.value.trim();card.value='';if(!uid||busy)return;busy=true;try{handle(await api('/card',{uid}))}catch(e){show('刷卡未受理',e.message,'error')}finally{busy=false}});async function accountPunch(e){e.preventDefault();if(busy)return;let u=username.value,p=password.value;username.value='';password.value='';account.close();busy=true;try{handle(await api('/account',{username:u,password:p}))}catch(x){show('帳號打卡失敗',x.message,'error')}finally{busy=false}}
async function enroll(e){e.preventDefault();setup.close();try{let r=await api('/enroll',{server_url:serverUrl.value,token:enrollToken.value});enrollToken.value='';show('裝置註冊成功',`${r.device_name}｜${r.location}`,'success');load()}catch(x){show('註冊失敗',x.message,'error')}}async function register(e){e.preventDefault();let f=document.querySelector('#package').files[0],p=packagePassword.value;if(!f)return;setup.close();try{let r=await api('/register',{package:await f.text(),password:p});show('裝置註冊成功',`${r.device_name}｜${r.location}`,'success');load()}catch(x){show('註冊失敗',x.message,'error')}}async function load(){try{let r=await api('/status',{});document.querySelector('#device').textContent=r.registered?`${r.device_name}｜${r.location}`:(r.error||'尚未註冊｜Not registered');document.querySelector('#connectionStatus').textContent=r.connection_error||'';const q=r.queue;const text=q?`待傳 ${q.pending} · 拒收 ${q.rejected} · 無法讀取 ${q.unreadable} / Pending · Rejected · Unreadable`:'';const queueStatus=document.querySelector('#queueStatus');if(queueStatus.textContent!==text)queueStatus.textContent=text}catch{}}for(const dialog of document.querySelectorAll('dialog'))dialog.addEventListener('close',()=>card.focus());setInterval(load,10000);load();card.focus();</script></body></html>"""


class Kiosk:
    def __init__(self, control_token: str = ""):
        self.queue = Queue()
        self.config_data = load_config()
        self.registration_error = ""
        self.connection_error = ""
        self.token = secrets.token_urlsafe(32)
        self.control_token = control_token
        self.lock = threading.Lock()

    def invalidate_registration(self, error: ApiError, config: dict):
        if error.code != "DEVICE_NOT_ALLOWED":
            return
        with self.lock:
            if self.config_data is config:
                self.registration_error = str(error)
                self.config_data = None
                CONFIG_PATH.unlink(missing_ok=True)

    def punch_card(self, uid: str) -> dict:
        config = self.config_data
        if not config:
            raise RuntimeError("裝置尚未完成註冊。")
        payload = self.queue.add_card(uid)
        try:
            result = signed_json(config, "/attendance-api/punch", payload)
            self.queue.synced(payload["sequence"], result)
            return result
        except ApiError as exc:
            self.invalidate_registration(exc, config)
            if exc.rejects_card_event():
                self.queue.reject(payload["sequence"], exc.code)
                raise
            raise RuntimeError(f"{exc} 刷卡已暫存。") from exc
        except Exception:
            return {"student": "刷卡已保存", "direction": "UNKNOWN", "location": config["location"], "shift": "中央離線，恢復後自動同步", "status": "OFFLINE", "requires_reason": False}

    def punch_account(self, username: str, password: str) -> dict:
        config = self.config_data
        if not config:
            raise RuntimeError("裝置尚未完成註冊。")
        payload = self.queue.reserve_online({"event_id": str(uuid.uuid4()), "occurred_at": datetime.now().astimezone().isoformat(), "method": "ACCOUNT", "username": username, "password": password, "offline": False})
        try:
            result = signed_json(config, "/attendance-api/punch", payload)
            self.queue.synced(payload["sequence"], result)
            return result
        except ApiError as exc:
            self.queue.synced(payload["sequence"], {"error": str(exc), "status": exc.status})
            self.invalidate_registration(exc, config)
            raise
        except Exception:
            self.queue.synced(payload["sequence"], {"error": "ACCOUNT_PUNCH_FAILED"})
            raise

    def enroll(self, server_url: str, token: str) -> dict:
        if not server_url.lower().startswith("https://"):
            raise ValueError("HTTPS 註冊只接受 https:// 中央系統網址。")
        result = unsigned_json(server_url, "/attendance-api/enroll", {"token": token.strip()})
        config = {
            "format": "dorm-attendance-device-v1",
            "server": server_url.rstrip("/"),
            "device_id": result["device_id"],
            "device_name": result["device_name"],
            "location": result["location"],
            "secret": result["secret"],
            "transport_mode": "HTTPS",
        }
        with self.lock:
            save_config(config)
            self.config_data = config
            self.registration_error = ""
            self.connection_error = ""
        return result

    def sync(self):
        next_health = 0.0
        while True:
            config = self.config_data
            if config:
                if time.time() >= next_health:
                    try:
                        health = signed_json(config, "/attendance-api/health", {"queue": self.queue.counts()})
                        with self.lock:
                            if self.config_data is config:
                                self.connection_error = ""
                                if health.get("device_name") and health["device_name"] != config.get("device_name"):
                                    config["device_name"] = health["device_name"]
                                    save_config(config)
                    except RuntimeError as exc:
                        if isinstance(exc, ApiError):
                            self.invalidate_registration(exc, config)
                        with self.lock:
                            if self.config_data is config:
                                self.connection_error = str(exc)
                    except Exception as exc:
                        with self.lock:
                            if self.config_data is config:
                                self.connection_error = f"打卡連線檢查失敗（{type(exc).__name__}）。"
                    next_health = time.time() + 300
                for sequence, _event_id, payload in self.queue.pending():
                    if self.config_data is not config:
                        break
                    payload["offline"] = True
                    try:
                        self.queue.synced(sequence, signed_json(config, "/attendance-api/punch", payload))
                    except ApiError as exc:
                        self.invalidate_registration(exc, config)
                        if exc.rejects_card_event():
                            self.queue.reject(sequence, exc.code)
                            continue
                        break
                    except Exception:
                        break
            time.sleep(30)


def handler_for(kiosk: Kiosk):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, payload: bytes, content_type="application/json; charset=utf-8"):
            self.send_response(status); self.send_header("Content-Type", content_type); self.send_header("Content-Length", str(len(payload))); self.send_header("Cache-Control", "no-store"); self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'"); self.send_header("X-Content-Type-Options", "nosniff"); self.send_header("X-Frame-Options", "DENY"); self.send_header("Referrer-Policy", "no-referrer"); self.end_headers(); self.wfile.write(payload)

        def do_GET(self):
            if self.path == "/health":
                self._send(200, b'{"running":true}')
            elif self.path == "/":
                self._send(200, KIOSK_HTML.replace("__TOKEN__", kiosk.token).encode(), "text/html; charset=utf-8")
            else:
                self._send(404, b"{}")

        def do_POST(self):
            try:
                if self.path == "/__shutdown":
                    if not kiosk.control_token or self.headers.get("X-Control-Token") != kiosk.control_token:
                        raise PermissionError("停止打卡驗證失敗。")
                    self._send(200, b'{"stopping":true}')
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                if self.headers.get("X-Kiosk-Token") != kiosk.token:
                    raise PermissionError("本機操作驗證失敗，請重新開啟打卡畫面。")
                length = int(self.headers.get("Content-Length", "0"))
                if length > 300_000: raise ValueError("資料過大。")
                data = json.loads(self.rfile.read(length) or b"{}")
                if self.path == "/card": result = kiosk.punch_card(str(data.get("uid", "")))
                elif self.path == "/account": result = kiosk.punch_account(str(data.get("username", "")), str(data.get("password", "")))
                elif self.path == "/register":
                    with kiosk.lock:
                        kiosk.config_data = import_package_data(str(data.get("package", "")), str(data.get("password", "")))
                        kiosk.registration_error = ""
                        kiosk.connection_error = ""
                    result = {"device_name": kiosk.config_data["device_name"], "location": kiosk.config_data["location"]}
                elif self.path == "/enroll":
                    result = kiosk.enroll(str(data.get("server_url", "")), str(data.get("token", "")))
                elif self.path == "/reason":
                    if not kiosk.config_data: raise RuntimeError("裝置尚未註冊。")
                    result = signed_json(kiosk.config_data, f"/attendance-api/events/{data.get('event_id', '')}/reason", {"category": data.get("category", "其他"), "reason": data.get("reason", ""), "claimed_arrival_at": data.get("claimed_arrival_at")})
                elif self.path == "/step":
                    if not kiosk.config_data: raise RuntimeError("裝置尚未註冊。")
                    event_id = str(uuid.UUID(str(data.pop("event_id", ""))))
                    result = signed_json(kiosk.config_data, f"/attendance-api/events/{event_id}/step", data)
                elif self.path == "/status":
                    result = {"registered": bool(kiosk.config_data), "device_name": kiosk.config_data.get("device_name") if kiosk.config_data else None, "location": kiosk.config_data.get("location") if kiosk.config_data else None, "error": kiosk.registration_error, "connection_error": kiosk.connection_error, "queue": kiosk.queue.counts()}
                else: self._send(404, b'{"error":"Not found"}'); return
                self._send(200, json.dumps(result, ensure_ascii=False).encode())
            except Exception as exc:
                if isinstance(exc, (ApiError, RuntimeError, PermissionError, ValueError)):
                    message = str(exc)
                else:
                    message = f"終端操作失敗（{type(exc).__name__}）。"
                self._send(400, json.dumps({"error": message}, ensure_ascii=False).encode())

        def log_message(self, _format, *_args):
            return
    return Handler


if __name__ == "__main__":
    control_token = next((arg.split("=", 1)[1] for arg in sys.argv[1:] if arg.startswith("--control-token=")), "")
    kiosk = Kiosk(control_token)
    threading.Thread(target=kiosk.sync, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", 47831), handler_for(kiosk)).serve_forever()
