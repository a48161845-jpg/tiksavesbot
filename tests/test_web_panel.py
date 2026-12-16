import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import stubs

stubs.install()

from core import logging_channel  # noqa: E402
from core.helpers import has_bot_permission  # noqa: E402
from core.live_settings import get_premium_plans, validate_setting_updates  # noqa: E402
from web import admin_accounts  # noqa: E402
from web import auth  # noqa: E402
from web import pages  # noqa: E402
from web import templates as tpl  # noqa: E402
from web.permissions import PERMISSIONS, SUPER_PERMS, effective_perms, perm_label  # noqa: E402


class Passwords(unittest.TestCase):
    def test_hash_verify(self):
        rec = auth.hash_password("correct-horse-battery")
        self.assertTrue(auth.verify_password(rec, "correct-horse-battery"))
        self.assertFalse(auth.verify_password(rec, "wrong"))
        self.assertFalse(auth.verify_password(rec, ""))

    def test_salt_is_random_and_hash_is_not_plain(self):
        a = auth.hash_password("same-password")
        b = auth.hash_password("same-password")
        self.assertNotEqual(a["salt"], b["salt"])
        self.assertNotEqual(a["hash"], b["hash"])
        self.assertNotIn("same-password", repr(a))

    def test_broken_records_do_not_raise(self):
        for rec in (None, {}, {"salt": "zz"}, {"hash": "00"}, "not-a-dict"):
            with self.subTest(rec=rec):
                self.assertFalse(auth.verify_password(rec, "whatever"))

    def test_short_password_rejected(self):
        with self.assertRaises(ValueError):
            auth.hash_password("")


class Sessions(unittest.TestCase):
    def test_session_lifecycle(self):
        s = auth.SessionStore()
        token = s.create("bob", 60)
        self.assertEqual(s.get(token)["username"], "bob")
        s.drop_user("bob")
        self.assertIsNone(s.get(token))

    def test_expired_session_is_dropped(self):
        s = auth.SessionStore()
        token = s.create("bob", -1)
        self.assertIsNone(s.get(token))
        self.assertNotIn(token, s._data)

    def test_session_binding_rejects_ip_and_user_agent_change(self):
        s = auth.SessionStore()
        token = s.create("bob", 60, "192.0.2.1", "Test-Browser")
        self.assertIsNotNone(s.get(token, "192.0.2.1", "Test-Browser"))
        self.assertIsNone(s.get(token, "192.0.2.2", "Test-Browser"))

    def test_throttle_blocks_and_resets(self):
        th = auth.LoginThrottle()
        for _ in range(th.MAX_FAILS):
            th.fail("1.2.3.4")
        self.assertTrue(th.blocked("1.2.3.4"))
        self.assertFalse(th.blocked("5.6.7.8"))
        th.reset("1.2.3.4")
        self.assertFalse(th.blocked("1.2.3.4"))

    def test_account_sync_ignores_corrupt_telegram_ids(self):
        telegram_id = 87654321
        with patch.object(admin_accounts, "ADMINS", set()), \
                patch.object(admin_accounts.store, "data",
                             {"web_admins": {"legacy": {"telegram_id": "invalid"}}}), \
                patch.object(admin_accounts.store, "get_extra_admins", return_value=[telegram_id]), \
                patch.object(admin_accounts.store, "get_bot_admin_profile",
                             return_value={"role": "admin", "perms": []}), \
                patch.object(admin_accounts.store, "get_web_admin", return_value=None), \
                patch.object(admin_accounts.store, "set_web_admin") as save_admin, \
                patch.object(admin_accounts.store, "set_bot_admin_profile"), \
                patch.object(admin_accounts, "hash_password",
                             return_value={"hash": "hashed", "salt": "salt"}):
            account = admin_accounts.ensure_bot_admin_account(telegram_id)
        self.assertEqual(account["username"], f"tg{telegram_id}")
        save_admin.assert_called_once()


class Permissions(unittest.TestCase):
    def test_super_gets_everything(self):
        self.assertEqual(effective_perms({"role": "super", "perms": []}), set(SUPER_PERMS))

    def test_config_owner_telegram_id_gets_everything(self):
        from core.config import ADMINS
        owner = next(iter(ADMINS))
        self.assertEqual(
            effective_perms({"role": "admin", "perms": [], "telegram_id": owner}),
            set(SUPER_PERMS),
        )

    def test_admin_gets_only_granted(self):
        rec = {"role": "admin", "perms": ["dashboard", "users", "nonsense"]}
        self.assertEqual(effective_perms(rec), {"dashboard", "users"})

    def test_broken_record(self):
        self.assertEqual(effective_perms(None), set())
        self.assertEqual(effective_perms({"perms": "dashboard"}), set())

    def test_labels_cover_every_permission(self):
        for key in PERMISSIONS:
            self.assertTrue(perm_label(key))
            self.assertNotEqual(perm_label(key), key)

    def test_bot_permissions_fail_closed_without_profile(self):
        telegram_id = 87654321
        with patch("core.helpers.is_super_admin", return_value=False), \
                patch.object(pages.store, "data", {"admins_extra": [telegram_id]}), \
                patch.object(pages.store, "get_bot_admin_profile", return_value={}):
            self.assertFalse(has_bot_permission(telegram_id, "users"))

    def test_bot_permissions_follow_admin_profile(self):
        telegram_id = 87654321
        with patch("core.helpers.is_super_admin", return_value=False), \
                patch.object(pages.store, "data", {"admins_extra": [telegram_id]}), \
                patch.object(pages.store, "get_bot_admin_profile",
                             return_value={"role": "admin", "perms": ["users"]}):
            self.assertTrue(has_bot_permission(telegram_id, "users"))
            self.assertFalse(has_bot_permission(telegram_id, "settings"))


class Templates(unittest.TestCase):
    def test_escape(self):
        self.assertEqual(tpl.esc('<script>alert("x")</script>'),
                         "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;")
        self.assertEqual(tpl.esc(None), "")

    def test_public_pages_render(self):
        for page in (tpl.home_page(), tpl.privacy_page(), tpl.terms_page(), tpl.not_found_page()):
            self.assertIn("<!doctype html>", page)
            self.assertIn("TikSaves", page)
            self.assertIn("t.me/tiksavesbot", page)

    def test_canonical_uses_page_path(self):
        saved = tpl.WEB_PUBLIC_URL
        tpl.WEB_PUBLIC_URL = "https://example.org"
        try:
            privacy = tpl.privacy_page()
            self.assertIn('href="https://example.org/privacy"', privacy)
            self.assertIn('content="https://example.org/privacy"', privacy)
            self.assertNotIn('rel="canonical"', tpl.login_page())
            self.assertNotIn('rel="canonical"', tpl.not_found_page())
        finally:
            tpl.WEB_PUBLIC_URL = saved

    def test_login_page_has_form(self):
        page = tpl.login_page()
        self.assertIn('action="/admin/login"', page)
        self.assertIn('name="username"', page)
        self.assertIn('name="password"', page)

    def test_login_error_is_escaped(self):
        page = tpl.login_page('<img src=x onerror=alert(1)>')
        self.assertNotIn("<img src=x", page)
        self.assertIn("&lt;img", page)

    def test_login_notice_is_escaped(self):
        page = tpl.login_page(notice="<b>ok</b>")
        self.assertIn("&lt;b&gt;ok&lt;/b&gt;", page)
        self.assertIn('class="alert ok"', page)


class Logs(unittest.TestCase):
    def test_log_filters_match_source_category_and_case_insensitive_text(self):
        records = [
            {"source": "bot", "category": "download", "actor": "bot",
             "action": "failed", "detail": "Network timeout"},
            {"source": "web", "category": "admin", "actor": "root",
             "action": "ban", "detail": "uid=42"},
        ]
        result = pages._filter_log_records(records, "TIMEOUT", "bot", "")
        self.assertEqual([item["action"] for item in result], ["failed"])
        self.assertEqual(pages._filter_log_records(records, "", "", "admin"), [records[1]])

    def test_log_page_escapes_event_details(self):
        detail = pages._plain_log_text("<b>Readable</b> <script>alert('x')</script>")
        records = [{
            "ts": 1, "source": "bot", "category": "system", "actor": "bot",
            "action": "notice", "detail": detail,
        }]
        request = SimpleNamespace(query={})
        admin = {"username": "root", "role": "super", "perms": []}
        fake_response = lambda **kwargs: SimpleNamespace(**kwargs)
        with patch.object(pages, "_log_records", return_value=(records, None)), \
                patch.object(pages.aioweb, "Response", fake_response, create=True):
            response = pages._logs_response(request, admin, "csrf")
        self.assertNotIn("<script>alert", response.text)
        self.assertIn("Readable alert", response.text)
        self.assertNotIn("&lt;b&gt;", response.text)
        self.assertIn("Экспорт CSV", response.text)

    def test_csv_export_prevents_spreadsheet_formulas(self):
        records = [{
            "ts": 1, "source": "web", "category": "admin", "actor": "root",
            "action": "broadcast", "detail": "=HYPERLINK(\"https://example.org\")",
        }]
        request = SimpleNamespace(query={})
        admin = {"username": "root", "role": "super", "perms": []}
        fake_response = lambda **kwargs: SimpleNamespace(**kwargs)
        with patch.object(pages, "_log_records", return_value=(records, None)), \
                patch.object(pages.aioweb, "Response", fake_response, create=True):
            response = pages._logs_response(request, admin, "csrf", export=True)
        self.assertIn("'=HYPERLINK", response.text)
        self.assertEqual(response.content_type, "text/csv")

    def test_bot_logs_are_persisted_without_telegram_delivery(self):
        class NoTelegramBot:
            async def send_message(self, *args, **kwargs):
                raise AssertionError("event logs must not be sent to Telegram")

        with patch.object(logging_channel.store, "system_event_append") as append:
            asyncio.run(logging_channel.log_event(NoTelegramBot(), "runtime", ["event text"]))
        append.assert_called_once_with("runtime", "bot", "runtime", "event text")

    def test_runtime_notice_without_configured_channel_is_saved_only(self):
        class NoTelegramBot:
            async def send_message(self, *args, **kwargs):
                raise AssertionError("runtime notices must not be sent to Telegram")

        with patch.object(logging_channel.store, "system_event_append") as append:
            with patch.object(logging_channel, "LOG_CHANNEL_ID", 0):
                result = asyncio.run(logging_channel.send_channel_log_reliable(
                    NoTelegramBot(), "startup details"
                ))
        self.assertTrue(result)
        append.assert_called_once_with("runtime", "bot", "runtime_notice", "startup details")

    def test_only_primary_bot_events_are_forwarded_to_log_channel(self):
        """В канал идут: вход в бота, ошибки, донат (запуск/остановка — через send_channel_log_reliable)."""
        bot = SimpleNamespace()
        for category in ("user", "dlerr", "pyerror", "stars", "ownergift"):
            send = AsyncMock()
            with patch.object(logging_channel.store, "system_event_append"), \
                    patch.object(logging_channel.store, "next_seq", return_value=1), \
                    patch.object(logging_channel, "send_channel_log", send):
                asyncio.run(logging_channel.log_event(bot, category, ["<b>event</b>"]))
            send.assert_awaited_once()

    def test_everything_else_stays_on_the_site_only(self):
        bot = SimpleNamespace()
        for category in ("userban", "userunban", "autoban", "videodl", "audiodl", "photodl", "broadcast",
                         "admin", "adminadd", "admindel", "support", "help", "gate_spam", "download",
                         "donate_open", "providerfallback", "yt_dlp_outdated"):
            send = AsyncMock()
            with patch.object(logging_channel.store, "system_event_append") as append, \
                    patch.object(logging_channel, "send_channel_log", send):
                asyncio.run(logging_channel.log_event(bot, category, ["event"]))
            append.assert_called_once()
            send.assert_not_awaited()

    def test_runtime_prices_and_limits_validate_and_apply(self):
        with patch.object(pages.store, "get_runtime_settings", return_value={}):
            updates = validate_setting_updates({
                key: value for key, value in {
                    "premium_stars_30": 175,
                    "premium_stars_90": 450,
                    "premium_stars_365": 1250,
                    "donation_preset_1": 10,
                    "donation_preset_2": 50,
                    "donation_preset_3": 100,
                    "donation_preset_4": 250,
                    "donation_preset_5": 500,
                    "donation_preset_6": 1000,
                    "stars_min": 1,
                    "stars_max": 1000,
                    "max_video_mb": 49,
                    "download_hard_cap_mb": 600,
                    "global_concurrency": 12,
                    "premium_limit_mult": 3,
                    "spam_cooldown_sec": 15,
                    "dl_max_actions": 25,
                    "dl_window_sec": 60,
                    "photo_limit_per_min": 400,
                    "nudge_every": 2,
                }.items()
            })
        with patch.object(pages.store, "get_runtime_settings", return_value=updates):
            self.assertEqual(get_premium_plans(), [(30, 175), (90, 450), (365, 1250)])

    def test_runtime_settings_reject_invalid_relationships(self):
        with patch.object(pages.store, "get_runtime_settings", return_value={}):
            with self.assertRaisesRegex(ValueError, "не может быть выше"):
                validate_setting_updates({"stars_min": 1001, "stars_max": 1000})
            with self.assertRaisesRegex(ValueError, "должны отличаться"):
                validate_setting_updates({"donation_preset_1": 50, "donation_preset_2": 50})

    def test_admin_cannot_be_banned_through_user_action_post(self):
        telegram_id = 87654321
        request = SimpleNamespace(match_info={"uid": str(telegram_id)}, post=AsyncMock(
            return_value={"action": "ban", "days": "1", "reason": "test"}
        ))
        auth_context = ({"username": "root", "role": "super"}, "csrf")
        with patch.object(pages, "_guard", return_value=(auth_context, None)), \
                patch.object(pages, "_csrf_ok", return_value=True), \
                patch.object(pages, "is_admin", return_value=True), \
                patch.object(pages.aioweb, "HTTPFound", return_value=SimpleNamespace(), create=True), \
                patch.object(pages.store, "set_ban") as set_ban:
            asyncio.run(pages.user_action(request))
        set_ban.assert_not_called()

    def test_removed_bot_admin_session_is_invalidated(self):
        token = "session-token"
        request = SimpleNamespace(
            cookies={auth.COOKIE_NAME: token},
            headers={"User-Agent": "test"},
            remote="192.0.2.1",
        )
        record = {"telegram_id": 87654321}
        with patch.object(pages.sessions, "get", return_value={"username": "former"}), \
                patch.object(pages.store, "get_web_admin", return_value=record), \
                patch.object(pages.store, "get_extra_admins", return_value=[]), \
                patch.object(pages, "ADMINS", set()), \
                patch.object(pages.sessions, "drop") as drop:
            current, _ = pages._current(request)
        self.assertIsNone(current)
        drop.assert_called_once_with(token)

    def test_web_admin_add_and_remove_are_rejected(self):
        request = SimpleNamespace(post=AsyncMock(return_value={
            "action": "create", "username": "newadmin",
        }))
        auth_context = ({"username": "root", "role": "super"}, "csrf")
        with patch.object(pages, "_guard", return_value=(auth_context, None)), \
                patch.object(pages, "_csrf_ok", return_value=True), \
                patch.object(pages.aioweb, "HTTPFound", return_value=SimpleNamespace(), create=True), \
                patch.object(pages.store, "set_web_admin") as set_admin:
            asyncio.run(pages.admins_post(request))
        set_admin.assert_not_called()

    def test_admin_layout_hides_forbidden_sections(self):
        rec = {"username": "mod", "role": "admin", "perms": ["users"]}
        page = tpl.admin_layout("Пользователи", "тело", admin=rec, csrf="tok", active="users")
        self.assertIn('href="/admin/users"', page)
        self.assertNotIn('href="/admin/settings"', page)

    def test_admin_layout_super_sees_all(self):
        rec = {"username": "root", "role": "super", "perms": []}
        page = tpl.admin_layout("Дашборд", "тело", admin=rec, csrf="tok", active="dashboard")
        for href in ("/admin/users", "/admin/settings", "/admin/logs", "/admin/admins"):
            self.assertIn(f'href="{href}"', page)

    def test_flash_is_escaped(self):
        rec = {"username": "root", "role": "super", "perms": []}
        page = tpl.admin_layout("X", "y", admin=rec, csrf="t", flash="<b>ok</b>", flash_kind="ok")
        self.assertIn("&lt;b&gt;ok&lt;/b&gt;", page)


if __name__ == "__main__":
    unittest.main()
