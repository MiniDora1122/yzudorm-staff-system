# Copyright (c) 2026 Tay Yang Long. All Rights Reserved. Designed & Developed by Tay Yang Long.
import os
from datetime import timedelta
from pathlib import Path

from cachelib.file import FileSystemCache
from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def env_flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


class Config:
    # Deliberately no production fallback: a predictable signing key compromises
    # every login session and CSRF token.
    SECRET_KEY = os.getenv("SECRET_KEY")
    SQLALCHEMY_DATABASE_URI = os.getenv(
        "DATABASE_URL", f"sqlite:///{(BASE_DIR / 'instance' / 'dorm_staff.db').as_posix()}"
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    PERMANENT_SESSION_LIFETIME = timedelta(
        minutes=int(os.getenv("SESSION_TIMEOUT_MINUTES", "30"))
    )
    SESSION_TYPE = os.getenv("SESSION_TYPE", "cachelib")
    SESSION_CACHELIB = FileSystemCache(
        cache_dir=str(BASE_DIR / "instance" / "sessions"), threshold=500
    )
    SESSION_PERMANENT = True
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = env_flag("SESSION_COOKIE_SECURE", False)
    TRUST_PROXY = env_flag("TRUST_PROXY", False)
    PROXY_FIX_X_FOR = int(os.getenv("PROXY_FIX_X_FOR", "1"))
    PROXY_FIX_X_PROTO = int(os.getenv("PROXY_FIX_X_PROTO", "1"))
    PROXY_FIX_X_HOST = int(os.getenv("PROXY_FIX_X_HOST", "1"))
    WTF_CSRF_TIME_LIMIT = None
    APP_TIMEZONE = "Asia/Taipei"
    MAX_DOCUMENT_FILE_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(8 * 1024 * 1024)))
    MAX_CONTENT_LENGTH = int(os.getenv("MAX_REQUEST_UPLOAD_BYTES", str(20 * 1024 * 1024)))
    DOCUMENT_STORAGE_DIR = os.getenv(
        "DOCUMENT_STORAGE_DIR", str(BASE_DIR / "instance" / "private_documents")
    )
    DOCUMENT_KEY_DIR = os.getenv(
        "DOCUMENT_KEY_DIR", str(BASE_DIR / "instance" / "private_keys")
    )
    DOCUMENT_KEY_BACKUP_DIR = os.getenv(
        "DOCUMENT_KEY_BACKUP_DIR", str(BASE_DIR / "instance" / "private_keys" / "backup")
    )
    DOCUMENT_MAX_PIXELS = int(os.getenv("DOCUMENT_MAX_PIXELS", "20000000"))
    DOCUMENT_DEFAULT_RETENTION_DAYS = int(os.getenv("DOCUMENT_DEFAULT_RETENTION_DAYS", "365"))
    DOCUMENT_CLEANUP_SCHEDULER_ENABLED = env_flag("DOCUMENT_CLEANUP_SCHEDULER_ENABLED", True)
    DOCUMENT_CLEANUP_CHECK_SECONDS = int(os.getenv("DOCUMENT_CLEANUP_CHECK_SECONDS", "300"))
    MAINTENANCE_SCHEDULER_ENABLED = env_flag("MAINTENANCE_SCHEDULER_ENABLED", True)
    MAINTENANCE_CHECK_SECONDS = int(os.getenv("MAINTENANCE_CHECK_SECONDS", "300"))
    WORK_LOG_MAIL_TENANT_ID = os.getenv("WORK_LOG_MAIL_TENANT_ID", "")
    WORK_LOG_MAIL_CLIENT_ID = os.getenv("WORK_LOG_MAIL_CLIENT_ID", "")
    WORK_LOG_MAIL_CLIENT_SECRET = os.getenv("WORK_LOG_MAIL_CLIENT_SECRET", "")
    WORK_LOG_MAIL_ALLOWED_SENDERS = os.getenv("WORK_LOG_MAIL_ALLOWED_SENDERS", "")
    WORK_LOG_MAIL_REDIRECT_URI = os.getenv("WORK_LOG_MAIL_REDIRECT_URI", "")
    AUTOMATIC_BACKUP_ENABLED = env_flag("AUTOMATIC_BACKUP_ENABLED", True)
    AUTOMATIC_BACKUP_HOUR = int(os.getenv("AUTOMATIC_BACKUP_HOUR", "2"))
    AUTOMATIC_BACKUP_MINUTE = int(os.getenv("AUTOMATIC_BACKUP_MINUTE", "0"))
    AUTOMATIC_BACKUP_RETENTION_DAYS = int(os.getenv("AUTOMATIC_BACKUP_RETENTION_DAYS", "30"))
    AUTOMATIC_BACKUP_RETRY_MINUTES = int(os.getenv("AUTOMATIC_BACKUP_RETRY_MINUTES", "30"))
    AUTOMATIC_BACKUP_DIR = os.getenv(
        "AUTOMATIC_BACKUP_DIR", str(BASE_DIR / "instance" / "automatic_backups")
    )
    AUTOMATIC_BACKUP_ALLOWED_DIRS = os.getenv("AUTOMATIC_BACKUP_ALLOWED_DIRS", "")
    DOCUMENT_ENCRYPTION_KEY = os.getenv("DOCUMENT_ENCRYPTION_KEY")
    EXPIRY_WARNING_DAYS = (60, 30)
    NOTIFICATION_SYNC_INTERVAL_SECONDS = int(os.getenv("NOTIFICATION_SYNC_INTERVAL_SECONDS", "120"))
    LOGIN_RATE_WINDOW_MINUTES = int(os.getenv("LOGIN_RATE_WINDOW_MINUTES", "15"))
    LOGIN_RATE_ACCOUNT_LIMIT = int(os.getenv("LOGIN_RATE_ACCOUNT_LIMIT", "5"))
    LOGIN_RATE_IP_LIMIT = int(os.getenv("LOGIN_RATE_IP_LIMIT", "12"))
    ATTENDANCE_ENABLED = env_flag("ATTENDANCE_ENABLED", True)
    ATTENDANCE_TRANSPORT_MODE = os.getenv("ATTENDANCE_TRANSPORT_MODE", "HTTPS").strip().upper()
    # Kept for older .env files; HTTPS mode remains the safe default.
    ATTENDANCE_REQUIRE_HTTPS = env_flag("ATTENDANCE_REQUIRE_HTTPS", True)
    WEB_TRANSPORT_MODE = os.getenv("WEB_TRANSPORT_MODE", "TRUSTED_HTTP").strip().upper()


class TestConfig(Config):
    TESTING = True
    SECRET_KEY = "test-secret-key"
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    WTF_CSRF_ENABLED = False
    TRUST_PROXY = False
    MAINTENANCE_SCHEDULER_ENABLED = False
    AUTOMATIC_BACKUP_ENABLED = False
    ATTENDANCE_REQUIRE_HTTPS = False
    ATTENDANCE_ENABLED = True
    ATTENDANCE_TRANSPORT_MODE = "HTTPS"
