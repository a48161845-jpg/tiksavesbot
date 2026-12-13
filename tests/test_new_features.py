"""Тесты: разбор логов, аналитика ошибок, премиум-эмодзи, правки текстов, кэш провайдеров, безопасность панели."""
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
import stubs  # noqa: E402

stubs.install()

from core import premium_emoji  # noqa: E402
from core.log_events import CHANNEL_CATEGORIES, parse_event, summarize  # noqa: E402
from i18n import overrides  # noqa: E402
from web import analytics, charts  # noqa: E402
from web.auth import SessionStore  # noqa: E402

VIDEO = ('🎬 Категория: <b>Скачивание видео</b>\n'
         '👤 User/id: <b><a href="https://t.me/lechatbu">@lechatbu</a> (<code>608363644</code>)</b>\n'
         '🔗 Ссылка: <code>https://www.tiktok.com/@ooo_slop/video/7717570886345182516</code>')


class LogParsing(unittest.TestCase):
    def test_user_link_and_title_extracted(self):
        p = parse_event("videodl", VIDEO)
        self.assertEqual(p["title"], "Скачивание видео")
        self.assertEqual(p["user"]["id"], 608363644)
        self.assertEqual(p["user"]["username"], "lechatbu")
        self.assertTrue(p["url"].startswith("https://www.tiktok.com/@ooo_slop/video/"))
        self.assertNotIn("<", p["text"])

    def test_error_fields(self):
        raw = "❌ Категория: <b>Ошибка</b>\n🧩 Стадия: <b>video</b>\n🧬 Тип: <b>RuntimeError</b>\n🔗 Ссылка: -"
        p = parse_event("dlerr", raw)
        labels = {lbl: val for _i, lbl, val in p["fields"]}
        self.assertEqual(labels["Стадия"], "video")
        self.assertEqual(p["url"], "")
        self.assertIn("Ошибка", summarize("dlerr", raw))

    def test_channel_gets_only_entry_errors_donate(self):
        for cat in ("user", "dlerr", "pyerror", "stars", "ownergift"):
            self.assertIn(cat, CHANNEL_CATEGORIES)
        for cat in ("videodl", "audiodl", "userban", "broadcast", "admin", "donate_open", "providerfallback"):
            self.assertNotIn(cat, CHANNEL_CATEGORIES)


class Analytics(unittest.TestCase):
    def _stats(self):
        from datetime import datetime
        today = datetime.now().date()
        d = {"d": {}, "n": {}, "m": {}, "y": {}, "all": {}}
        key = today.strftime("%Y-%m-%d")
        bucket = {"errors": {"total": 5, "by_stage": {"video": 3, "api": 2}, "by_type": {"RuntimeError": 5}},
                  "downloads": {"video_ops": 50, "photo_ops": 0, "video_sent": 45}}
        d["d"][key] = bucket
        d["m"][today.strftime("%Y-%m")] = bucket
        d["y"][str(today.year)] = bucket
        d["all"] = bucket
        return d

    def test_every_period_builds(self):
        with patch.object(analytics.store, "data", {"stats": self._stats()}):
            for period in analytics.PERIOD_KEYS:
                s = analytics.series(period, "errors")
                self.assertTrue(s.buckets)
                self.assertEqual(len(s.values), len(s.buckets))
            self.assertEqual(analytics.series("day", "errors").current, 5)
            by_stage, by_type, total = analytics.error_distribution("all")
            self.assertEqual((by_stage["video"], total), (3, 5))
            self.assertAlmostEqual(analytics.error_rate(5, 50), 10.0)
            self.assertIsNone(analytics.error_rate(1, 0))

    def test_delta_view(self):
        self.assertEqual(analytics.delta_view(None, True)[1], "mute")
        self.assertEqual(analytics.delta_view(50.0, True)[1], "bad")   # ошибок стало больше — плохо
        self.assertEqual(analytics.delta_view(-50.0, True)[1], "ok")

    def test_charts_are_escaped_and_empty_safe(self):
        svg = charts.bar_chart(["<x>"], ["<b>"], [("s", [3])])
        self.assertNotIn("<b>", svg.replace("<br>", ""))
        self.assertIn("chart-empty", charts.bar_chart(["a"], ["a"], [("s", [0])]))


class PremiumEmoji(unittest.TestCase):
    def setUp(self):
        premium_emoji._MAP.clear()
        premium_emoji._MAP.update({"🎬": "111"})
        premium_emoji._LOADED, premium_emoji._BUTTONS = True, True

    def test_replaces_outside_code_only(self):
        out = premium_emoji.apply_html("🎬 <b>ok</b> <code>🎬</code>")
        self.assertIn('<tg-emoji emoji-id="111">🎬</tg-emoji> <b>ok</b>', out)
        self.assertIn("<code>🎬</code>", out)

    def test_file_parsing_and_button_icon(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "e.txt"
            f.write_text("buttons = on\n# c\n🎬 = 5368\n❌ = \n", encoding="utf-8")
            self.assertEqual(premium_emoji.load(f), 1)
            self.assertEqual(premium_emoji.button_icon("🎬 Видео"), ("5368", "Видео"))
            self.assertIsNone(premium_emoji.button_icon("❌ Нет"))


class TextOverrides(unittest.TestCase):
    def test_placeholders_must_match(self):
        index = {"0001": "Подожди {n} сек."}
        texts = {"0001": {"ru": "Жди {n} секунд", "en": "Wait {x}"}}
        res = {(lang): problem for lang, _k, _t, problem in overrides.iter_changes(texts, index, {"en": {}})}
        self.assertEqual(res["ru"], "")
        self.assertTrue(res["en"])

    def test_parse_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "t.txt"
            f.write_text("# c\n===== 0001 | a.py:1 =====\n--- ru ---\nстрока 1\nстрока 2\n--- en ---\nline\n", encoding="utf-8")
            self.assertEqual(overrides.parse_file(f), {"0001": {"ru": "строка 1\nстрока 2", "en": "line"}})


class Security(unittest.TestCase):
    def test_csrf_token_is_not_the_session_token(self):
        s = SessionStore(idle_ttl_sec=0)
        token = s.create("admin", 60, "1.1.1.1", "ua")
        csrf = s.csrf(token)
        self.assertNotEqual(csrf, token)
        self.assertEqual(csrf, s.csrf(token))
        self.assertNotEqual(csrf, s.csrf(s.create("admin", 60)))

    def test_idle_session_expires(self):
        s = SessionStore(idle_ttl_sec=10)
        token = s.create("admin", 3600, "1.1.1.1", "ua")
        s._data[token]["seen"] -= 60
        self.assertIsNone(s.get(token, "1.1.1.1", "ua"))


class ProviderCache(unittest.TestCase):
    def test_same_link_is_fetched_once(self):
        from downloaders.providers import ProviderSwitcher

        class P:
            name = "p"
            calls = 0

        sw = ProviderSwitcher.__new__(ProviderSwitcher)
        sw._cache, sw._inflight = {}, {}
        calls = []

        async def fake(url, raw_url=None):
            calls.append(url)
            await asyncio.sleep(0.01)
            return {"url": url}, "p"

        sw._get_media_uncached = fake

        async def run():
            return await asyncio.gather(*(sw.get_media("u1") for _ in range(5)), sw.get_media("u1"))

        res = asyncio.run(run())
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(res), 6)


class InstagramLinks(unittest.TestCase):
    def test_share_and_author_links_are_recognised(self):
        from core.config import INSTAGRAM_RE
        for u in ("https://www.instagram.com/share/BAcVkZw-je", "https://www.instagram.com/share/reel/BAcVkZw-je/",
                  "https://www.instagram.com/some.user/reel/DgnL1/", "https://instagr.am/p/abc123", "https://www.instagram.com/p/DX_6dbWj3z3/?x=1"):
            self.assertTrue(INSTAGRAM_RE.search(u), u)
        for u in ("https://www.instagram.com/someuser/", "https://www.instagram.com/stories/x/1"):
            self.assertFalse(INSTAGRAM_RE.search(u), u)

    def test_non_share_link_is_not_touched(self):
        from core.helpers import resolve_instagram_share
        url = "https://www.instagram.com/reel/abc/"
        self.assertEqual(asyncio.run(resolve_instagram_share(url)), url)


class ErrorCapture(unittest.TestCase):
    def test_exception_lands_in_journal_with_traceback(self):
        import logging
        from core import error_capture
        events = []
        h = error_capture.PanelErrorHandler()
        with patch("core.storage.store.system_event_append", lambda *a, **k: events.append(a)), \
                patch("core.storage.store.inc_error", lambda *a, **k: None):
            try:
                raise UnboundLocalError("cannot access local variable 'code'")
            except UnboundLocalError:
                import sys
                rec = logging.LogRecord("aiogram.event", logging.ERROR, "x.py", 1, "Cause exception", None, sys.exc_info())
            h.emit(rec)
            h.emit(rec)  # дубль подряд — не пишется второй раз
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][0], "pyerror")
        self.assertIn("[traceback]", events[0][3])
        self.assertIn("UnboundLocalError", events[0][3])
        parsed = parse_event("pyerror", events[0][3])
        self.assertIn("UnboundLocalError", parsed["traceback"])


class WebBroadcast(unittest.TestCase):
    def test_audiences_exclude_banned_and_respect_premium(self):
        from core import web_broadcast as wb
        fake = {"users": {}, "last_seen": {}}
        with patch.object(wb.store, "get_all_user_ids", return_value=[1, 2, 3]), \
                patch.object(wb.store, "premium_active_ids", return_value=[2]), \
                patch.object(wb.store, "get_ban", side_effect=lambda u: {"x": 1} if u == 3 else None), \
                patch.object(wb.store, "data", fake):
            self.assertEqual(wb.audience_ids("all"), [1, 2])
            self.assertEqual(wb.audience_ids("premium"), [2])
            self.assertEqual(wb.audience_ids("free"), [1])

    def test_job_runs_counts_and_stops(self):
        from core import web_broadcast as wb
        sent = []

        class Bot:
            async def send_message(self, uid, text, **kw):
                sent.append(uid)
                if uid == 2:
                    raise RuntimeError("Forbidden: bot was blocked by the user")

        async def run():
            job = wb.create_job("t", "Привет", "all", "", "", "", False)
            with patch.object(wb, "audience_ids", return_value=[1, 2, 3]), \
                    patch.object(wb, "BROADCAST_DELAY_SEC", 0), \
                    patch("core.broadcast.build_lang_variants", new=lambda users, raw, html: asyncio.sleep(0, {"ru": html})), \
                    patch("core.logging_channel.log_event", new=lambda *a, **k: asyncio.sleep(0)), \
                    patch.object(wb.store, "_mark_dirty", lambda: None), \
                    patch.object(wb.store, "data", {}):
                await wb._execute(Bot(), job)
            return job

        job = asyncio.run(run())
        self.assertEqual((job.status, job.ok, job.blocked, job.fail), ("done", 2, 1, 0))
        self.assertEqual(sent, [1, 2, 3])

    def test_button_url_validation(self):
        from core import web_broadcast as wb
        self.assertTrue(wb.validate_url("https://example.com/x"))
        self.assertFalse(wb.validate_url("javascript:alert(1)"))
        self.assertFalse(wb.validate_url("https://a b"))


class BrokenLinks(unittest.TestCase):
    def test_homepage_links(self):
        from core.helpers import is_homepage_link
        for u in ("https://www.tiktok.com/", "https://www.tiktok.com/?_r=1", "https://www.pinterest.com/", "pinterest.com"):
            self.assertTrue(is_homepage_link(u), u)
        for u in ("https://www.tiktok.com/t/ZP8tdtCws/", "https://www.pinterest.com/pin/123/", "https://vm.tiktok.com/abc/"):
            self.assertFalse(is_homepage_link(u), u)

    def test_short_tiktok_link_tries_vm_variant_and_never_returns_homepage(self):
        from core import helpers
        tried = []

        async def fake_follow(session, url, ua):
            tried.append(url)
            if url.startswith("https://vm.tiktok.com/"):
                return "https://www.tiktok.com/@u/video/7716621405499985160"
            return ""

        async def run(oembed):
            with patch.object(helpers, "_tiktok_follow", fake_follow), \
                    patch.object(helpers, "_tiktok_oembed_url", oembed):
                return await helpers.resolve_tiktok_redirect(None, "https://www.tiktok.com/t/ZP8tdtCws/")

        async def no_oembed(session, url):
            return None

        self.assertEqual(asyncio.run(run(no_oembed)), "https://www.tiktok.com/@u/video/7716621405499985160")
        self.assertIn("https://vm.tiktok.com/ZP8tdtCws/", tried)

        async def only_home(session, url):
            return "https://www.tiktok.com/"

        async def fail_follow(session, url, ua):
            return ""

        async def run2():
            with patch.object(helpers, "_tiktok_follow", fail_follow), patch.object(helpers, "_tiktok_oembed_url", only_home):
                return await helpers.resolve_tiktok_redirect(None, "https://www.tiktok.com/t/ZP8tdtCws/")

        # главную страницу как «результат» не отдаём — вернётся исходная ссылка
        self.assertEqual(asyncio.run(run2()), "https://www.tiktok.com/t/ZP8tdtCws/")


class YtDlpAssertion(unittest.TestCase):
    def test_assertion_is_retried_then_explained(self):
        from downloaders import youtube_provider as yp

        class Flaky:
            calls = 0

            def extract_info(self, *a, **k):
                Flaky.calls += 1
                assert False, "internal"

        wrapper = yp._YDL.__new__(yp._YDL)
        wrapper._opts = {"format_sort": ["res"], "http_chunk_size": 1}
        wrapper._ydl = Flaky()
        with patch.object(yp, "_reload_ytdlp", lambda: None), patch.object(yp, "_new_ydl", lambda opts: Flaky()):
            with self.assertRaises(RuntimeError) as cm:
                wrapper.extract_info("https://vk.com/x")
        self.assertIn("внутренняя ошибка", str(cm.exception))
        self.assertEqual(Flaky.calls, 3)            # исходный вызов + перезагрузка + упрощённые опции
        self.assertNotIn("format_sort", wrapper._opts)

    def test_vk_downloads_without_range_chunks(self):
        from downloaders import youtube_provider as yp
        opts = yp._base_opts({}, url="https://vkvideo.ru/clip-1_2")
        self.assertNotIn("http_chunk_size", opts)
        self.assertFalse(opts["continuedl"])


if __name__ == "__main__":
    unittest.main()
