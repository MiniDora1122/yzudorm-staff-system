from datetime import datetime, timedelta
import secrets
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts import license_manager as manager
from scripts import license_wizard as wizard
from app.services.licensing import TW, verify, check_license
from .conftest import login


def test_local_wizard(tmp_path, monkeypatch):
    home = tmp_path / "developer"
    monkeypatch.setattr(manager, "HOME", home)
    password = secrets.token_hex(12)
    key = wizard.unlock(password, password)
    with pytest.raises(ValueError):
        wizard.unlock(password, password)
    with pytest.raises(ValueError):
        wizard.unlock("bad")
    assert wizard.unlock(password).public_key().public_bytes_raw() == key.public_key().public_bytes_raw()
    folder = tmp_path / "system"
    (folder / "app/services").mkdir(parents=True)
    (folder / "wsgi.py").touch()
    (folder / "app/services/licensing.py").touch()
    uid = wizard.local_site(folder, key).installation
    db = manager.history_db()
    try:
        path, token = manager.record(db, key, uid, "Demo", 1, None, "LINE: demo")
        assert path.read_bytes() == token
        assert wizard.local_site(folder, key, token).contact == "LINE: demo"
        with pytest.raises(ValueError):
            wizard.local_site(folder, key, token)
        with pytest.raises(ValueError):
            wizard.local_site(folder, Ed25519PrivateKey.generate())
        assert wizard.local_site(folder, key).revision == 1
    finally:
        db.close()


def test_contact_display_and_signature(app, client, tmp_path):
    key = Ed25519PrivateKey.generate()
    app.config["LICENSE_DIR"] = tmp_path
    (tmp_path / "license_public.txt").write_text(key.public_key().public_bytes_raw().hex())
    uid = check_license().installation
    today = datetime.now(TW).date()
    assert check_license(manager.sign(key, uid, "Demo", 1, None)).contact == ""
    contact = "demo@example.org\n<script>alert(1)</script>"
    token = manager.sign(key, uid, "Demo", 2, today.isoformat(), contact)
    assert check_license(token).active
    assert "demo@example.org" not in client.get("/auth/login").text
    login(client)
    page = client.get("/admin/license").text
    assert "demo@example.org" in page and "&lt;script&gt;" in page
    for label in ("系統授權", "System license", "有效 / Valid", "Licensing contact",
                  "Single-site", "Choose file", "Import license", "取消 / Cancel", "expires today"):
        assert label in page
    tomorrow = today + timedelta(days=1)
    expired = verify(token, key.public_key(), uid, tomorrow)
    assert not expired.active and expired.contact == contact
    forged = verify(token.replace(b"demo@", b"other@"), key.public_key(), uid, today)
    assert not forged.active and not forged.contact
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("app.license_routes.check_license", lambda: expired)
        anon = app.test_client()
        anon.post("/auth/logout")
        for url in ["/auth/login", "/student/"]:
            response = anon.get(url)
            assert "demo@example.org" in response.text
            assert "<script>alert" not in response.text
            assert "已到期" in response.text and "expired" in response.text


def test_bilingual_restricted_mode(app, client, tmp_path):
    app.config["LICENSE_DIR"] = tmp_path
    login(client)
    page = client.get("/admin/license").text
    for label in ("尚未配置有效的開發者公鑰", "A valid developer public key is required",
                  "受限模式 / Restricted mode", "Monthly hours", "Daily hours", "Create full backup"):
        assert label in page
    response = client.post("/admin/license", data={}, follow_redirects=True)
    assert "請選擇 16 KB" in response.text and "Select a license file" in response.text


def test_fields():
    uid = str(uuid4())
    assert wizard.fields(uid," YZU-001 ","",True," contact ") == (uid,"YZU-001",None,"contact")
    for args in [("YZU-001","demo","",True,""), (uid,"demo","2025-02-30",False,""),
                 (uid,"demo","2000-02-01",False,""), (uid,"demo","",True,"x"*301)]:
        with pytest.raises(ValueError):
            wizard.fields(*args)


def test_portable_license_shared_expiry_and_rollback(tmp_path, monkeypatch):
    import json
    from contextlib import closing

    monkeypatch.setattr(manager, "HOME", tmp_path)
    key = Ed25519PrivateKey.generate()
    today = datetime.now(TW).date()
    first, second = tmp_path / "first", tmp_path / "second"
    for folder in (first, second):
        (folder / "app/services").mkdir(parents=True)
        (folder / "app/services/licensing.py").touch()
        (folder / "wsgi.py").touch()
    a = wizard.local_site(first, key).installation
    b = wizard.local_site(second, key).installation
    assert a != b
    uid, org, end, contact = wizard.fields("", "", today.isoformat(), False, "Email", portable=True)
    with closing(manager.history_db()) as db:
        _, old = manager.record(db, key, a, "Demo", 5, None, "")
        assert wizard.local_site(first, key, old).active
        assert not verify(old, key.public_key(), b, today).active
        rev = manager.latest_revision(db, uid) + 1
        assert rev == 6
        path, token = manager.record(db, key, uid, org, rev, end, contact)
        assert "installation_id" not in json.loads(json.loads(token)["data"])
        for folder in (first, second):
            result = wizard.local_site(folder, key, path.read_bytes())
            assert result.active and result.portable and result.days == 0 and result.contact == "Email"
            assert verify(token, key.public_key(), result.installation, today + timedelta(days=1)).status == "已到期"
        assert not verify(token, Ed25519PrivateKey.generate().public_key(), a, today).active
        assert not verify(token.replace(b"PORTABLE", b"OTHER"), key.public_key(), a, today).active
        assert manager.latest_revision(db, a) == 6
        with pytest.raises(ValueError):
            wizard.local_site(first, key, old)
        with pytest.raises(ValueError):
            manager.sign(key, uid, org, 7, None)
        with pytest.raises(ValueError):
            wizard.fields("", "", "", True, "", portable=True)
        later = (today + timedelta(days=10)).isoformat()
        _, renewal = manager.record(db, key, uid, org, 7, later, contact)
        assert wizard.local_site(first, key, renewal).days == 10
        assert wizard.local_site(second, key).days == 0
