"""Offline license trust anchor and per-installation state."""
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

TW = timezone(timedelta(hours=8))
STATUS_EN = {
    "有效": "Valid",
    "已到期": "Expired",
    "尚未生效": "Not yet valid",
    "尚未授權": "No license installed",
    "授權無效": "Invalid license",
    "授權無效或安裝識別碼不符": "Invalid license or installation ID mismatch",
    "系統日期異常，請校正時間": "Check the system date and time",
    "尚未配置有效的開發者公鑰": "A valid developer public key is required",
    "請匯入較新的授權版本": "Import a newer license version",
    "授權儲存區無法存取": "License storage is unavailable",
}


@dataclass(frozen=True)
class License:
    status: str
    installation: str = ""
    organization: str = ""
    revision: int = 0
    start: date | None = None
    end: date | None = None
    days: int | None = None
    contact: str = ""
    portable: bool = False

    @property
    def status_label(self):
        return f"{self.status} / {STATUS_EN[self.status]}"

    @property
    def active(self):
        return self.status == "有效"

    def accepts_card(self, occurred):
        return self.status == "已到期" and self.start <= occurred.astimezone(TW).date() <= self.end


def verify(token, public_key, installation, today):
    try:
        envelope = json.loads(token)
        raw = envelope["data"].encode()
        public_key.verify(bytes.fromhex(envelope["signature"]), raw)
        data = json.loads(raw)
        contact = data.get("contact", "")
        if not isinstance(contact, str) or len(contact) > 300:
            raise ValueError
        portable = data["version"] == 2 and data.get("scope") == "PORTABLE"
        if portable:
            if "installation_id" in data or not data["expires_on"]:
                raise ValueError
        elif data["version"] != 1 or "scope" in data or data["installation_id"] != installation:
            raise ValueError
        if (data["product"] != "DormStaffSystem"
                or type(data["revision"]) is not int or data["revision"] < 1):
            raise ValueError
        start = date.fromisoformat(data["valid_from"])
        end = date.fromisoformat(data["expires_on"]) if data["expires_on"] else None
        if data["license_type"] != ("STANDARD" if end else "PERPETUAL") or (end and end < start):
            raise ValueError
        status = "尚未生效" if today < start else "已到期" if end and today > end else "有效"
        return License(status, installation, data["organization"], data["revision"], start, end,
                       (end - today).days if end else None, contact, portable)
    except (InvalidSignature, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return License("授權無效或安裝識別碼不符", installation)


def site_license(root, key_path, incoming=None, *, actor_id=None):
    today = datetime.now(TW).date()
    try:
        root.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(root / "state.sqlite3")) as conn, conn:
            conn.execute("CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY, uid TEXT, last_day TEXT, rev INTEGER, token BLOB)")
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT uid,last_day,rev,token FROM state WHERE id=1").fetchone()
            if not row:
                row = str(uuid4()), today.isoformat(), 0, None
                conn.execute("INSERT INTO state VALUES(1,?,?,?,?)", row)
            uid, last, rev, token = row
            if today.isoformat() < last:
                return License("系統日期異常，請校正時間", uid)
            if today.isoformat() > last:
                conn.execute("UPDATE state SET last_day=? WHERE id=1", (today.isoformat(),))
            try:
                key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(key_path.read_text("ascii").strip()))
            except (ValueError, OSError):
                return License("尚未配置有效的開發者公鑰", uid)
            if incoming is not None:
                candidate = verify(incoming, key, uid, today)
                if not candidate.active:
                    return candidate
                if candidate.revision <= rev:
                    return License("請匯入較新的授權版本", uid)
                conn.execute("""CREATE TABLE IF NOT EXISTS imports(
                    revision INTEGER PRIMARY KEY, actor_id INTEGER, imported_at TEXT, expires_on TEXT)""")
                conn.execute("INSERT INTO imports VALUES (?,?,?,?)", (
                    candidate.revision, actor_id, datetime.now(TW).isoformat(),
                    candidate.end.isoformat() if candidate.end else None))
                conn.execute("UPDATE state SET rev=?, token=? WHERE id=1", (candidate.revision, incoming))
                return candidate
            if not token:
                return License("尚未授權", uid)
            result = verify(token, key, uid, today)
            return result if result.revision == rev else License("授權無效", uid)
    except (OSError, sqlite3.Error):
        return License("授權儲存區無法存取")
