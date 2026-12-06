import base64
import hashlib
import hmac
import json
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app

from ..extensions import db
from ..models import WorkLogMailAuthorization, WorkLogMailMicrosoftSettings, WorkLogMailOption


SCOPES = "https://graph.microsoft.com/User.Read https://graph.microsoft.com/Mail.Send offline_access"


class MailDeliveryError(Exception):
    def __init__(self, message, *, unknown=False):
        super().__init__(message)
        self.unknown = unknown


class MicrosoftReconnectRequired(MailDeliveryError):
    pass


def _settings_values(lock=False):
    saved = db.session.get(WorkLogMailMicrosoftSettings, 1, populate_existing=True, with_for_update=lock)
    if saved:
        try:
            secret = _cipher().decrypt(saved.encrypted_secret.encode()).decode()
        except InvalidToken:
            secret = ""
        return saved.tenant_id, saved.client_id, secret, saved.redirect_uri
    config = current_app.config
    return tuple(config[f"WORK_LOG_MAIL_{field}"] for field in ("TENANT_ID", "CLIENT_ID", "CLIENT_SECRET", "REDIRECT_URI"))


def _validate_settings(tenant_id, client_id, secret, redirect_uri):
    try:
        tenant_id, client_id = str(UUID(tenant_id)), str(UUID(client_id))
    except ValueError:
        raise ValueError("請輸入有效的 Microsoft 租戶 ID 與應用程式 ID。") from None
    if not secret:
        raise ValueError("請輸入 Microsoft Entra 的應用程式密鑰值。")
    try:
        url = urlsplit(redirect_uri)
    except ValueError:
        raise ValueError("回呼網址無效。") from None
    if not (len(redirect_uri) <= 512 and url.hostname and not url.username and not url.password and not url.query and not url.fragment
            and url.path.endswith("/admin/work-logs/mail/microsoft/callback")
            and (url.scheme == "https" or (url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1"}))):
        raise ValueError("請用此系統的 HTTPS 網址設定 Microsoft。只有本機測試可使用 localhost 的 HTTP。")
    return tenant_id, client_id, secret, redirect_uri


def _settings():
    tenant, client_id, secret, redirect_uri = _validate_settings(*_settings_values())
    return f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0", client_id, secret, redirect_uri


def settings_summary():
    tenant, client_id, secret, redirect_uri = _settings_values()
    return {"tenant_id": tenant, "client_id": client_id, "has_secret": bool(secret), "redirect_uri": redirect_uri}


def save_settings(tenant_id, client_id, secret, redirect_uri):
    old_tenant, old_client, old_secret, _ = _settings_values(lock=True)
    same_application = (tenant_id.lower(), client_id.lower()) == (old_tenant.lower(), old_client.lower())
    tenant_id, client_id, secret, redirect_uri = _validate_settings(
        tenant_id, client_id, secret or (old_secret if same_application else ""), redirect_uri,
    )
    settings = db.session.get(WorkLogMailMicrosoftSettings, 1)
    if settings is None:
        settings = WorkLogMailMicrosoftSettings(id=1)
        db.session.add(settings)
    settings.tenant_id, settings.client_id, settings.redirect_uri = tenant_id, client_id, redirect_uri
    settings.encrypted_secret = _cipher().encrypt(secret.encode()).decode()
    if not same_application:
        return bool(db.session.execute(db.delete(WorkLogMailAuthorization)).rowcount)
    return False


def configured():
    try:
        _settings()
    except ValueError:
        return False
    return True


def registration(lock=False):
    tenant, client, _, redirect = _settings_values(lock=lock)
    return [tenant.lower(), client.lower(), redirect]


def authorization_url(email, state, verifier):
    endpoint, client_id, _, redirect_uri = _settings()
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return f"{endpoint}/authorize?" + urlencode({
        "client_id": client_id, "response_type": "code", "redirect_uri": redirect_uri,
        "scope": SCOPES, "state": state, "code_challenge_method": "S256",
        "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii"),
        "login_hint": email, "prompt": "select_account",
    })


def _token(**grant):
    try:
        endpoint, client_id, secret, redirect_uri = _settings()
    except ValueError:
        raise MailDeliveryError("Microsoft 登入授權尚未設定完成。") from None
    if grant["grant_type"] == "authorization_code":
        grant["redirect_uri"] = redirect_uri
    request = Request(
        f"{endpoint}/token",
        data=urlencode(dict(client_id=client_id, client_secret=secret, scope=SCOPES, **grant)).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urlopen(request, timeout=15) as response:
            result = json.load(response)
        if not isinstance(result, dict) or not isinstance(result.get("access_token"), str) or not result["access_token"]:
            raise ValueError
        return result
    except HTTPError as error:
        try:
            payload = json.load(error)
        except (OSError, ValueError):
            payload = {}
        finally:
            error.close()
        if isinstance(payload, dict) and payload.get("error") in {"invalid_grant", "interaction_required", "consent_required"}:
            raise MicrosoftReconnectRequired("Microsoft 授權已失效，請到寄件信箱管理重新登入。") from None
        raise MailDeliveryError(f"Microsoft 授權失敗（HTTP {error.code}）。") from None
    except (OSError, ValueError):
        raise MailDeliveryError("無法取得 Microsoft 授權，請稍後重試。") from None


def _cipher():
    secret = current_app.secret_key
    key = secret.encode("utf-8") if isinstance(secret, str) else secret
    derived = hmac.digest(key, b"dorm-work-log-microsoft-refresh-token", "sha256")
    return Fernet(base64.urlsafe_b64encode(derived))


def connect_sender(sender, code, verifier):
    original_registration = registration()
    token = _token(grant_type="authorization_code", code=code, code_verifier=verifier)
    refresh = token.get("refresh_token")
    if not isinstance(refresh, str) or not refresh:
        raise MailDeliveryError("Microsoft 未提供背景寄送授權，請確認校方的應用程式權限。")
    request = Request(
        "https://graph.microsoft.com/v1.0/me?$select=mail,userPrincipalName",
        headers={"Authorization": f"Bearer {token['access_token']}"},
    )
    try:
        with urlopen(request, timeout=15) as response:
            identity = json.load(response)
        address = (identity.get("mail") or identity.get("userPrincipalName")) if isinstance(identity, dict) else None
    except (OSError, ValueError):
        raise MailDeliveryError("無法確認 Microsoft 信箱身分，請稍後重試。") from None
    expected = sender.data["email"]
    if not isinstance(address, str) or address.strip().lower() != expected:
        raise MailDeliveryError("登入的 Microsoft 信箱與目前設定不符，請選擇正確帳號。")
    if registration(lock=True) != original_registration:
        raise MailDeliveryError("Microsoft 應用程式設定已更新，請重新開始授權。")
    db.session.refresh(sender, with_for_update=True)
    if not sender.active or sender.data["email"] != expected:
        raise MailDeliveryError("寄件信箱已變更或停用，請重新開始授權。")
    encrypted = _cipher().encrypt(refresh.encode()).decode()
    authorization = db.session.get(WorkLogMailAuthorization, sender.id)
    if authorization is None:
        db.session.add(WorkLogMailAuthorization(sender_id=sender.id, email=expected, encrypted_token=encrypted))
    else:
        authorization.email, authorization.encrypted_token = expected, encrypted


def access_token(sender_id, email):
    sender = db.session.get(WorkLogMailOption, sender_id)
    authorization = db.session.get(WorkLogMailAuthorization, sender_id)
    if (not sender or sender.kind != "sender" or not sender.active or sender.data["email"] != email
            or not authorization or authorization.email != email):
        raise MicrosoftReconnectRequired("請先到寄件信箱管理使用 Microsoft 登入授權。")
    encrypted = authorization.encrypted_token
    match = (
        WorkLogMailAuthorization.sender_id == sender_id,
        WorkLogMailAuthorization.encrypted_token == encrypted,
    )
    try:
        refresh = _cipher().decrypt(encrypted.encode()).decode()
        token = _token(grant_type="refresh_token", refresh_token=refresh)
    except (MicrosoftReconnectRequired, InvalidToken):
        db.session.execute(db.delete(WorkLogMailAuthorization).where(*match))
        db.session.commit()
        raise MicrosoftReconnectRequired("Microsoft 授權已失效，請到寄件信箱管理重新登入。") from None
    next_refresh = token.get("refresh_token")
    renewed = _cipher().encrypt(next_refresh.encode()).decode() if isinstance(next_refresh, str) and next_refresh else encrypted
    changed = db.session.execute(db.update(WorkLogMailAuthorization).where(*match).values(encrypted_token=renewed))
    db.session.commit()
    if not changed.rowcount:
        raise MailDeliveryError("寄件信箱授權剛有變更，請確認連線狀態後重試。")
    return token["access_token"]
