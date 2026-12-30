"""Developer-only offline signing tool. No Flask or production database access."""
import argparse
import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from getpass import getpass
from pathlib import Path
from uuid import UUID

from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

HOME = Path.home() / "DormLicenseManager"
TW = timezone(timedelta(hours=8))
PORTABLE = "portable"  # History and export directory only. Never included as a site ID.


def password():
    value = getpass("新密碼（至少 12 個字元）： / New password (at least 12 characters): ")
    if len(value) < 12 or value != getpass("再次輸入密碼： / Confirm password: "):
        raise ValueError("密碼太短或兩次輸入不一致 / Password too short or passwords do not match.")
    return value.encode()


def save_key(key, path, secret=None):
    data = key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8,
                             ser.BestAvailableEncryption(password() if secret is None else secret))
    temp = path.with_suffix(".tmp")
    temp.write_bytes(data)
    temp.replace(path)


def sign(key, installation, org, revision, expiry, contact=""):
    body = dict(product="DormStaffSystem", version=1,
                organization=org, revision=revision, valid_from=datetime.now(TW).date().isoformat(),
                expires_on=expiry, license_type="STANDARD" if expiry else "PERPETUAL")
    if installation == PORTABLE:
        if not expiry:
            raise ValueError("免綁定授權必須填寫到期日。 / A portable license requires an expiry date.")
        body.update(version=2, scope="PORTABLE")
    else:
        body["installation_id"] = installation
    if contact:
        if len(contact) > 300:
            raise ValueError("聯絡資訊請勿超過 300 字 / Limit contact details to 300 characters.")
        body["contact"] = contact
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return json.dumps({"data": raw.decode(), "signature": key.sign(raw).hex()}).encode()


def read_installation():
    print("請從目標站台「管理員 → 設定 → 系統授權」複製安裝識別碼。 / Copy the installation ID from Admin → Settings → System license.")
    while True:
        value = input("安裝識別碼（UUID，按 Enter 取消）： / Installation ID (UUID, Enter to cancel): ").strip()
        if not value:
            return None
        try:
            return str(UUID(value))
        except ValueError:
            print("格式錯誤。請貼上站台產生的 UUID（8-4-4-4-12 碼）。自訂代號可填在下一步的單位名稱。 / Invalid UUID. Paste the site ID (8-4-4-4-12). Enter custom codes in the organization name.")


def latest_revision(db, installation):
    # A portable file may be installed over any previously issued site license.
    if installation == PORTABLE:
        return db.execute("SELECT max(rev) FROM history").fetchone()[0] or 0
    return db.execute("SELECT max(rev) FROM history WHERE id IN (?,?)",
                      (installation, PORTABLE)).fetchone()[0] or 0


def issue(db, key, action):
    installation = read_installation()
    if not installation:
        print("已取消，未簽發授權。 / Canceled. No license issued.")
        return
    previous = db.execute("SELECT org, rev, expiry, token FROM history WHERE id=? ORDER BY rev DESC LIMIT 1",
                          (installation,)).fetchone()
    if action == "create" and previous or action == "renew" and not previous:
        raise ValueError("請確認識別碼及建立／續期選項 / Check the installation ID and whether to create or renew.")
    if previous:
        print("上次授權 / Previous license", *previous[:3])
    org = previous[0] if previous else input("單位名稱： / Organization: ").strip()
    if not 1 <= len(org) <= 100:
        raise ValueError("單位名稱須為 1–100 字 / Enter an organization name of 1–100 characters.")
    revision = latest_revision(db, installation) + 1
    expiry = None
    if action != "permanent":
        end = date.fromisoformat(input("新到期日 YYYY-MM-DD（含當日）： / Expiry date (inclusive, YYYY-MM-DD): ").strip())
        if end < datetime.now(TW).date():
            raise ValueError("日期不可早於今天 / The date cannot be earlier than today.")
        expiry = end.isoformat()
    print(org, installation, "版本 / Revision", revision, "有效至 / Valid through", expiry or "永久 / Perpetual")
    if input("確認簽發？ / Issue license? [y/N] ").strip().lower() != "y":
        return
    contact = json.loads(json.loads(previous[3])["data"]).get("contact", "") if previous else ""
    record(db, key, installation, org, revision, expiry, contact)
    print("授權檔已輸出 / License saved", HOME / installation / f"license-{revision}.lic")


def record(db, key, installation, org, revision, expiry, contact):
    token = sign(key, installation, org, revision, expiry, contact)
    with db:
        db.execute("INSERT INTO history VALUES(?,?,?,?,?,?)",
                   (installation, org, revision, expiry, datetime.now(TW).isoformat(), token))
    return export(installation, revision, token), token


def export(installation, revision, token):
    folder = PORTABLE if installation == PORTABLE else str(UUID(installation))
    path = HOME / folder / f"license-{int(revision)}.lic"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(token)
    return path


def history_db():
    db = sqlite3.connect(HOME / "history.db")
    db.execute("CREATE TABLE IF NOT EXISTS history(id TEXT, org TEXT, rev INTEGER, expiry TEXT, issued TEXT, token BLOB, PRIMARY KEY(id,rev))")
    return db


def main():
    parser = argparse.ArgumentParser()
    choices = ["create", "renew", "permanent", "status", "history", "password"]
    parser.add_argument("action", nargs="?", choices=["init", *choices])
    action = parser.parse_args().action
    path = HOME / "private_key.pem"
    if action == "init":
        HOME.mkdir(exist_ok=True)
        if path.exists() or (HOME / "history.db").exists():
            raise ValueError("已初始化，不可覆寫金鑰 / Already initialized. The key cannot be overwritten.")
        key = Ed25519PrivateKey.generate()
        save_key(key, path)
    else:
        if not path.exists():
            raise ValueError("請先用 init 初始化，已有金鑰請先還原備份 / Run init first, or restore your existing key from backup.")
        key = ser.load_pem_private_key(path.read_bytes(), getpass("開發者密碼： / Developer password: ").encode())
    public = HOME / "license_public.txt"
    public.write_text(key.public_key().public_bytes_raw().hex(), encoding="ascii")
    if action == "init":
        print("請備份整個開發者目錄，僅將此公鑰複製至交付版本的 app 目錄 / Back up the developer folder. Copy only this public key to the app folder.", public)
        return
    if not action:
        index = input("1 建立 Create  2 續期 Renew  3 永久 Perpetual  4 查詢 Status\n5 歷史及重新輸出 History and export  6 改密碼 Change password\n選擇 / Select: ")
        if index not in list("123456"):
            return
        action = choices[int(index)-1]
    if action == "password":
        save_key(key, path)
        print("密碼已變更，請更新備份 / Password changed. Update your backup.")
        return
    db = history_db()
    if action in ("history", "status"):
        query = "SELECT id,org,rev,expiry,issued,token FROM history"
        if action == "status":
            query += " WHERE (id,rev) IN (SELECT id,max(rev) FROM history GROUP BY id)"
        rows = db.execute(query + " ORDER BY issued DESC").fetchall()
        for n, (uid, org, rev, end, issued, _) in enumerate(rows, 1):
            print(n, uid, org, "版本 / Revision", rev, "期限 / Expiry", end or "永久 / Perpetual", "簽發 / Issued", issued)
        if action == "history":
            number = input("重新輸出序號（Enter 離開）： / Record number to export (Enter to exit): ")
            if number and 1 <= int(number) <= len(rows):
                uid, _, rev, _, _, token = rows[int(number)-1]
                print("授權檔已輸出 / License saved", export(uid, rev, token))
    else:
        issue(db, key, action)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TypeError, OSError, sqlite3.Error, EOFError, KeyboardInterrupt) as error:
        print("未完成，請確認密碼、輸入及檔案。 / Check the password, input and files.", error)
        raise SystemExit(1)
