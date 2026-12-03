"""User settings stored in ~/.idea_to_3d/settings.json."""

import json
import os

from .dfm import default_profile

SETTINGS_DIR = os.path.join(os.path.expanduser("~"), ".idea_to_3d")
SETTINGS_FILE = os.path.join(SETTINGS_DIR, "settings.json")

DEFAULTS = {
    "api_key": "",
    "model": "claude-opus-5-5",
    "effort": "high",
    "replace_previous": True,
    "auto_fix": False,
    "check_updates": True,
    "engine": "claude_app",
    "mcp_enabled": True,
    "last_update_check": 0,
    "update_source": {"repo": "alexanderbarati/IdeaTo3D", "branch": "main", "token": ""},
    "profile": default_profile(),
}


def load():
    data = json.loads(json.dumps(DEFAULTS))
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as fh:
            saved = json.load(fh)
        for k, v in saved.items():
            if k in ("profile", "update_source") and isinstance(v, dict):
                data[k].update(v)
            else:
                data[k] = v
    except (OSError, ValueError):
        pass
    return data


def save(data):
    os.makedirs(SETTINGS_DIR, exist_ok=True)
    tmp = SETTINGS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, SETTINGS_FILE)
    try:
        os.chmod(SETTINGS_FILE, 0o600)
    except OSError:
        pass


def api_key(data):
    return (data.get("api_key") or os.environ.get("ANTHROPIC_API_KEY") or "").strip()


def public(data):
    """Settings safe to send to the UI (key masked)."""
    out = dict(data)
    key = api_key(data)
    out["api_key"] = ""
    out["has_key"] = bool(key)
    out["key_hint"] = ("…" + key[-4:]) if key else ""
    out["key_from_env"] = bool(not data.get("api_key") and os.environ.get("ANTHROPIC_API_KEY"))
    src = dict(data.get("update_source") or {})
    out["update_source"] = {"repo": src.get("repo", ""), "branch": src.get("branch", "main"),
                            "has_token": bool(src.get("token"))}
    return out
