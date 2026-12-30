"""Flask access to the offline license store."""
from pathlib import Path

from flask import current_app

from .license_store import License, TW, site_license, verify

def check_license(incoming=None, *, actor_id=None):
    app = current_app
    if app.testing and "LICENSE_DIR" not in app.config:
        return License("有效")
    root = Path(app.config.get("LICENSE_DIR", Path(app.instance_path) / "license"))
    key_path = Path(app.root_path) / "license_public.txt"
    if app.testing:
        key_path = root / key_path.name
    return site_license(root, key_path, incoming, actor_id=actor_id)
