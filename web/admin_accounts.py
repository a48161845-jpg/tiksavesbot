"""Provision web-panel accounts for Telegram administrators."""
import secrets
import time
from typing import Dict, Optional

from core.config import ADMINS
from core.storage import store
from web.auth import hash_password


def ensure_bot_admin_account(telegram_id: int) -> Optional[Dict]:
    uid = int(telegram_id)
    if uid not in ADMINS and uid not in store.get_extra_admins():
        return None

    profile = store.get_bot_admin_profile(uid)
    role = "super" if uid in ADMINS or profile.get("role") == "super" else "admin"
    perms = list(profile.get("perms") or [])
    admins = store.data.setdefault("web_admins", {})
    username = f"tg{uid}"
    for candidate, candidate_record in admins.items():
        try:
            if isinstance(candidate_record, dict) and int(candidate_record.get("telegram_id") or 0) == uid:
                username = candidate
                break
        except (TypeError, ValueError):
            continue
    existing = store.get_web_admin(username)
    record = dict(existing or {})
    record.update({
        "role": role,
        "perms": perms,
        "telegram_id": uid,
        "created": record.get("created") or int(time.time()),
        "created_by": record.get("created_by") or "telegram_admin_sync",
    })
    if not record.get("hash") or not record.get("salt"):
        record.update(hash_password(secrets.token_urlsafe(32)))
    store.set_web_admin(username, record)
    store.set_bot_admin_profile(uid, {
        **profile,
        "role": role,
        "perms": perms,
        "web_username": username,
    })
    return {"username": username, **record}


def issue_admin_password(telegram_id: int) -> Optional[tuple]:
    account = ensure_bot_admin_account(telegram_id)
    if account is None:
        return None
    username = str(account["username"])
    password = secrets.token_urlsafe(18)
    record = dict(account)
    record.update(hash_password(password))
    store.set_web_admin(username, record)
    from web.auth import sessions
    sessions.drop_user(username)
    store.web_audit_append(username, "password_issued_by_bot", "credentials sent in private chat")
    return username, password
