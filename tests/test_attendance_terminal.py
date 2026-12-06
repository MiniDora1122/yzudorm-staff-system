# Copyright (c) 2026 Tay Yang Long. All Rights Reserved. Designed & Developed by Tay Yang Long.
import importlib.util
import socket
import threading
import urllib.error
import urllib.request
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest


def load_terminal_module():
    path = Path(__file__).parents[1] / "attendance-terminal" / "attendance_terminal.py"
    spec = importlib.util.spec_from_file_location("attendance_terminal_control_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_queue_scrubs_old_credentials_and_continues_after_unreadable_row(monkeypatch, tmp_path):
    import sqlite3

    terminal = load_terminal_module()
    monkeypatch.setattr(terminal, "APP_DIR", tmp_path)
    monkeypatch.setattr(terminal, "DB_PATH", tmp_path / "queue.db")
    monkeypatch.setattr(terminal, "dpapi", lambda data, **kwargs: data)
    with sqlite3.connect(terminal.DB_PATH) as old:
        old.execute("CREATE TABLE queue (sequence INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT UNIQUE, payload BLOB NOT NULL, synced_at TEXT, response TEXT)")
        old.execute("INSERT INTO queue(event_id,payload,synced_at) VALUES(?,?,datetime('now'))",
                    ("legacy", b'{"password":"old-test-password"}'))
        old.execute("INSERT INTO queue(event_id,payload) VALUES(?,?)", ("corrupt", b"invalid json"))
    old.close()
    queue = terminal.Queue()
    try:
        online = queue.reserve_online({"event_id": "online", "password": "synthetic"})
        queue.synced(online["sequence"], {"status": "NORMAL"})
        assert queue.db.execute("SELECT payload FROM queue WHERE synced_at IS NOT NULL").fetchall() == [(b"",), (b"",)]
        card = queue.add_card("CARD0001")
        assert [event for _, _, event in queue.pending()] == [card]
        assert queue.counts() == {"pending": 1, "rejected": 0, "unreadable": 1}
        assert queue.db.execute("SELECT payload FROM queue WHERE event_id='corrupt'").fetchone()[0] == b"invalid json"
        queue.reject(card["sequence"], "CARD_NOT_REGISTERED")
        assert queue.counts() == {"pending": 0, "rejected": 1, "unreadable": 1}
    finally:
        queue.db.close()


@pytest.mark.parametrize(("reason", "message"), [
    (socket.gaierror(), "DNS"),
    (TimeoutError(), "連線逾時"),
    (ConnectionRefusedError(), "拒絕連線"),
])
def test_terminal_registration_reports_connection_error(monkeypatch, reason, message):
    terminal = load_terminal_module()

    def fail(*_args, **_kwargs):
        raise urllib.error.URLError(reason)

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    with pytest.raises(RuntimeError, match=message):
        terminal.unsigned_json("https://local.test", "/attendance-api/enroll", {})


def test_terminal_registration_keeps_server_error_code(monkeypatch):
    terminal = load_terminal_module()

    def denied(*_args, **_kwargs):
        body = b'{"error":{"code":"PACKAGE_REQUIRED","message":"Use the encrypted package"}}'
        raise urllib.error.HTTPError("https://local.test", 410, "Gone", {}, BytesIO(body))

    monkeypatch.setattr(urllib.request, "urlopen", denied)
    with pytest.raises(terminal.ApiError, match="encrypted package") as error:
        terminal.unsigned_json("https://local.test", "/attendance-api/enroll", {})
    assert error.value.code == "PACKAGE_REQUIRED"


def test_local_terminal_uses_direct_connection_and_reports_safe_origin(monkeypatch):
    terminal = load_terminal_module()

    def fail(*_args, **_kwargs):
        raise urllib.error.URLError(PermissionError(10013, "private diagnostic details"))

    handlers = []
    monkeypatch.setattr(urllib.request, "OpenerDirector", lambda: SimpleNamespace(open=fail, add_handler=handlers.append))
    with pytest.raises(RuntimeError, match=r"http://127\.0\.0\.1:5000，系統錯誤 10013") as error:
        terminal.unsigned_json("http://127.0.0.1:5000/internal", "/attendance-api/activate", {})
    assert "private diagnostic details" not in str(error.value)
    assert "/internal" not in str(error.value)
    assert [type(handler) for handler in handlers] == [
        urllib.request.HTTPHandler, urllib.request.HTTPDefaultErrorHandler, urllib.request.HTTPErrorProcessor,
    ]


def test_invalid_account_and_network_denial_preserve_terminal_registration(monkeypatch, tmp_path):
    terminal = load_terminal_module()
    config_file = tmp_path / "device.json"
    config_file.write_text("existing registration", encoding="utf-8")
    monkeypatch.setattr(terminal, "CONFIG_PATH", config_file)
    config = {"location": "Test office"}
    monkeypatch.setattr(terminal, "load_config", lambda: config)
    finished = []
    monkeypatch.setattr(terminal, "Queue", lambda: SimpleNamespace(
        add_card=lambda _uid: {"sequence": 2, "method": "CARD"},
        reserve_online=lambda payload: payload | {"sequence": 1},
        synced=lambda sequence, _response: finished.append(sequence),
    ))
    kiosk = terminal.Kiosk()

    def rejected(_config, _path, payload):
        if payload["method"] == "ACCOUNT":
            raise terminal.ApiError("帳號或密碼錯誤", 401, "INVALID_ACCOUNT")
        raise terminal.ApiError("網路不在允許範圍", 403, "DEVICE_NETWORK_DENIED")

    monkeypatch.setattr(terminal, "signed_json", rejected)
    with pytest.raises(terminal.ApiError, match="帳號或密碼錯誤"):
        kiosk.punch_account("student", "wrong-password")
    with pytest.raises(RuntimeError, match="刷卡已暫存"):
        kiosk.punch_card("CARD001")
    assert kiosk.config_data == config and config_file.exists()
    assert finished == [1]


def test_terminal_launcher_has_copyright_footer():
    source = (Path(__file__).parents[1] / "attendance-terminal" / "DormAttendanceTerminal.cs").read_text(encoding="utf-8")

    assert source.startswith("// Copyright (c) 2026 Tay Yang Long.")
    assert "Controls.Add(UiBranding.CreateCopyrightFooter())" in source


def test_terminal_build_rejects_overwriting_a_running_kiosk_with_clear_message():
    build = (Path(__file__).parents[1] / "attendance-terminal" / "build-terminal.ps1").read_text(encoding="utf-8")

    assert 'Get-Process -Name "DormAttendanceKiosk"' in build
    assert "Close the attendance kiosk before rebuilding it." in build


def test_kiosk_page_exposes_card_scanner_and_authenticated_shutdown():
    terminal = load_terminal_module()
    kiosk = SimpleNamespace(token="browser-token", control_token="manager-token")
    server = terminal.ThreadingHTTPServer(("127.0.0.1", 0), terminal.handler_for(kiosk))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    root = f"http://127.0.0.1:{server.server_port}"
    try:
        assert b"Student card scanner" in urllib.request.urlopen(root + "/", timeout=2).read()
        assert b'"running":true' in urllib.request.urlopen(root + "/health", timeout=2).read()
        denied = urllib.request.Request(root + "/__shutdown", method="POST")
        try:
            urllib.request.urlopen(denied, timeout=2)
            assert False, "shutdown without control token should fail"
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
        allowed = urllib.request.Request(
            root + "/__shutdown", method="POST", headers={"X-Control-Token": "manager-token"}
        )
        assert b'"stopping":true' in urllib.request.urlopen(allowed, timeout=2).read()
        thread.join(timeout=2)
        assert not thread.is_alive()
    finally:
        server.server_close()


def test_terminal_autostart_is_visible_single_instance_and_checked_every_five_minutes():
    root = Path(__file__).parents[1] / "attendance-terminal"
    launcher = (root / "DormAttendanceTerminal.cs").read_text(encoding="utf-8")
    task = (root / "configure-autostart.ps1").read_text(encoding="utf-8")

    assert '"--auto-start"' in launcher
    assert "AutoStartScript=True" in launcher
    assert '"Local\\\\DormAttendanceTerminal"' in launcher
    assert "Shown += delegate" in launcher
    assert "StartTerminal();" in launcher
    assert "啟用自啟動" in launcher
    assert "停用自啟動" in launcher
    assert "-AtLogOn" in task
    assert "-RepetitionInterval (New-TimeSpan -Minutes 5)" in task
    assert "-LogonType Interactive" in task
    assert "-MultipleInstances IgnoreNew" in task
    assert 'Unregister-ScheduledTask -TaskName $TaskName' in task
    assert "-AtStartup" not in task


def test_terminal_git_update_uses_saved_https_repository_url():
    root = Path(__file__).parents[1] / "attendance-terminal"
    launcher = (root / "DormAttendanceTerminal.cs").read_text(encoding="utf-8")
    updater = (root / "terminal-self-update.ps1").read_text(encoding="utf-8")

    assert "Git 更新來源 / Update source" in launcher
    assert "RepositoryUrl=" in launcher
    assert "Uri.UriSchemeHttps" in launcher
    assert 'uri.Host.Equals("github.com"' in launcher
    assert "UserInfo" in launcher
    assert 'Read-Setting "RepositoryUrl"' in updater
    assert 'Read-Setting "GitBranch" "main"' in updater
    assert "api.github.com/repos/$owner/$repository/commits/" in updater
    assert "zip/$onlineCommit" in updater
    assert "trustedCommitBox" not in launcher
    assert 'LoadSetting("TrustedCommit")' not in launcher
    assert "TrustedCommit" not in updater
    assert 'https://codeload.github.com/' in updater
    assert "Invoke-WebRequest" in updater
    assert "Expand-Archive" in updater
    assert 'Downloaded update is missing $name' in updater
    assert "Previous terminal files restored" in updater
    assert 'Join-Path $deviceData "update-in-progress"' in updater


def test_terminal_reserves_account_sequences_and_uses_accessible_reason_dialog():
    root = Path(__file__).parents[1] / "attendance-terminal"
    source = (root / "attendance_terminal.py").read_text(encoding="utf-8")

    assert "def reserve_online" in source
    assert "self.queue.reserve_online" in source
    assert "def next_sequence" not in source
    assert '<dialog id="reasonDialog">' in source
    assert "prompt(" not in source
    assert 'elif self.path == "/enroll"' in source


def test_terminal_runtime_has_no_parent_project_or_portable_runtime_dependency():
    root = Path(__file__).parents[1] / "attendance-terminal"
    launcher = (root / "DormAttendanceTerminal.cs").read_text(encoding="utf-8")
    updater = (root / "terminal-self-update.ps1").read_text(encoding="utf-8")
    defaults = (root / "terminal-defaults.ini").read_text(encoding="utf-8")

    assert "portable-windows-launcher" not in launcher
    assert "DormStaffLauncher" not in launcher
    assert "ProjectRoot" not in launcher
    assert "portable-windows-launcher" not in updater
    assert "git.exe" not in updater
    assert "TerminalRoot" in updater
    assert "RepositoryUrl=https://github.com/" in defaults
    assert "GitBranch=main" in defaults
    assert "TrustedCommit" not in defaults
