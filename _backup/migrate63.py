"""Run with the project Python 3.12. Only A, B and C touch user settings."""
import argparse
import json
import os
from pathlib import Path
import tempfile
import tomllib

GLOBAL = """# Global Instructions

## 指令與偏好

- 在平台安全及權限限制內，使用者當前指令優先於 Skill、歷史任務書與一般個人偏好。遵守專案業務約束。
- 預設使用繁體中文（臺灣用語），依使用者要求切換語言。回覆直接、清楚，依任務複雜度決定篇幅。

## 工作方式

- 自主完成已授權、低風險且可逆的必要工作。依任務範圍取得足夠的上下文，避免無關的全量閱讀。
- 優先使用現有架構、工具及模型可直接處理的能力。遇到問題先調查、修正並驗證。
- 只有在缺少必要資訊、授權或重大決策時才詢問。

## 開發與驗證

- 保持正確性、安全性、可維護性及既有相容性。採用足以完整解決問題的簡潔方案。
- 依變更影響選擇測試，跨模組或高風險變更擴大驗證。
- 保留使用者既有修改，避免無關重構。如實說明成果、限制、假設及尚未驗證的部分。

## 安全與確認

- 保護密鑰、憑證、個資與敏感文件。
- 刪除重要資料、付款、對外發布、傳送敏感資訊或執行不可逆操作前，須取得明確授權。
- 正式環境變更遵守專案既有確認與備份要求。

## Skills

- 依使用者指定或明確匹配的任務使用 Skill，按需讀取相關子文件。
- Skill 的操作建議不得自行擴大任務範圍、降低安全要求或覆蓋使用者指定的輸出格式。
""".encode()
OFF = b'{\n  "defaultMode": "off"\n}\n'


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def target(step, old):
    if step == 'C':
        require(old == b'', 'Global instructions changed. Review before continuing.')
        return GLOBAL
    cfg = tomllib.loads(old.decode())
    require(cfg.get('model') == 'gpt-6.2-sol', 'Unexpected model. Review settings.')
    key = b'model = "gpt-6.2-sol"'
    require(old.count(key) == 1, 'Model line changed. Review settings.')
    new = old.replace(key, b'model = "gpt-6.3-astra"')
    cfg['model'] = 'gpt-6.3-astra'
    require(tomllib.loads(new.decode()) == cfg, 'Unexpected TOML change.')
    return new


def create(path, data):
    with path.open('xb') as stream:
        stream.write(data)
    require(path.read_bytes() == data, 'File verification failed.')


def migrate(step, path, undo):
    require(not path.is_symlink(), 'Refusing a linked file.')
    if step == 'B':
        marker = path.with_name('config.json.absent.bak-6.2')
        if undo:
            require(marker.read_bytes() == b'absent\n' and path.read_bytes() == OFF,
                    'Ponytail settings differ. No changes made.')
            path.unlink()
        else:
            require(not path.exists(), 'Ponytail config exists. Review it first.')
            path.parent.mkdir(parents=True, exist_ok=True)
            if not marker.exists():
                create(marker, b'absent\n')
            require(marker.read_bytes() == b'absent\n', 'Invalid backup marker.')
            create(path, OFF)
            require(json.loads(path.read_bytes()) == {'defaultMode': 'off'}, 'Invalid JSON.')
        return
    backup = path.with_name(path.name + '.bak-6.2')
    require(not backup.is_symlink(), 'Refusing a linked backup.')
    old = backup.read_bytes() if undo else path.read_bytes()
    new = target(step, old)
    if not undo and not backup.exists():
        create(backup, old)
    require(backup.read_bytes() == old, 'Existing backup differs. No changes made.')
    before, after = (new, old) if undo else (old, new)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        stream.write(after)
    try:
        require(tmp.read_bytes() == after and path.read_bytes() == before,
                'File changed. No replacement made.')
        os.replace(tmp, path)
        require(path.read_bytes() == after, 'Verify backup before proceeding.')
    finally:
        tmp.unlink(missing_ok=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('steps', nargs='+', choices=list('ABC'))
    parser.add_argument('--undo', action='store_true')
    args = parser.parse_args()
    codex = Path.home() / '.codex'
    paths = {'A': codex / 'config.toml', 'B': Path(os.environ['APPDATA']) / 'ponytail/config.json',
             'C': codex / 'AGENTS.md'}
    for step in args.steps:
        migrate(step, paths[step], args.undo)
        print(step, 'restored' if args.undo else 'verified', paths[step])
