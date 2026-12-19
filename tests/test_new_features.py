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


class QualityPolicy(unittest.TestCase):
    def test_short_content_is_auto_and_long_keeps_choice(self):
        from core.quality_policy import wants_quality_choice as w
        self.assertFalse(w("youtube", "https://www.youtube.com/shorts/abc", 40))
        self.assertFalse(w("vk", "https://vk.com/clip-1_2", 0))
        self.assertFalse(w("vk", "https://vkvideo.ru/clip-1_2", 0))
        self.assertFalse(w("pinterest", "https://pin.it/x", 600))
        self.assertFalse(w("instagram", "https://www.instagram.com/reel/x/", 600))
        self.assertFalse(w("twitter", "https://x.com/a/status/1", 30))
        self.assertTrue(w("youtube", "https://youtu.be/abc", 600))
        self.assertTrue(w("vk", "https://vk.com/video-1_2", 1200))
        self.assertTrue(w("rutube", "https://rutube.ru/video/abc/", 900))


class AllLinkFormats(unittest.TestCase):
    CASES = {
        "tiktok": ["https://www.tiktok.com/@u/video/7300000000000000000", "https://vm.tiktok.com/ZMabc12/", "https://vt.tiktok.com/ZSabc12/",
                   "https://www.tiktok.com/t/ZP8tdtCws/", "https://m.tiktok.com/v/7300000000000000000.html", "tiktok.com/@u/photo/7300000000000000000",
                   "https://www.tiktok.com/embed/v2/7300000000000000000", "https://www.tt.site/t/abc/"],
        "youtube": ["https://www.youtube.com/watch?v=dQw4w9WgXcQ", "https://youtu.be/dQw4w9WgXcQ", "https://m.youtube.com/watch?v=dQw4w9WgXcQ",
                    "https://www.youtube.com/shorts/abc123DEF45", "https://music.youtube.com/watch?v=dQw4w9WgXcQ", "https://www.youtube.com/live/abc123DEF45",
                    "https://www.youtube.com/embed/dQw4w9WgXcQ", "https://www.youtube.com/clip/UgkxABC", "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ"],
        "instagram": ["https://www.instagram.com/reel/DX_6dbWj3z3/", "https://www.instagram.com/reels/DX_6dbWj3z3/", "https://www.instagram.com/p/DX_6dbWj3z3/",
                      "https://www.instagram.com/tv/abc/", "https://www.instagram.com/share/BAcVkZw-je", "https://www.instagram.com/share/reel/BAcVkZw-je/",
                      "https://www.instagram.com/user.name/reel/DX_6/", "https://instagr.am/p/abc123", "https://m.instagram.com/reel/abc/"],
        "vk": ["https://vk.com/video-123_456", "https://vk.com/clip-123_456", "https://vkvideo.ru/video-123_456", "https://vkvideo.ru/clip-123_456",
               "https://m.vk.com/video123_456", "https://vk.ru/video-1_2", "https://vk.com/videos-77521?z=video-77521_162222515%2Fclub77521",
               "https://vk.com/clips-74006511?z=clip-74006511_456247211", "https://vk.com/wall-1_2?z=video-1_2", "https://vk.com/video_ext.php?oid=-1&id=2&hash=x",
               "https://vk.cc/abc123"],
        "pinterest": ["https://www.pinterest.com/pin/123456789/", "https://ru.pinterest.com/pin/123456789/", "https://pinterest.co.uk/pin/123/", "https://pin.it/4AbCdEf"],
        "twitter": ["https://x.com/user/status/1234567890", "https://twitter.com/user/status/1234567890", "https://mobile.twitter.com/u/status/1",
                    "https://x.com/i/status/1234567890", "https://fxtwitter.com/u/status/1", "https://vxtwitter.com/u/status/1"],
        "rutube": ["https://rutube.ru/video/0123456789abcdef0123456789abcdef/", "https://rutube.ru/shorts/0123456789abcdef0123456789abcdef/",
                   "https://rutube.ru/play/embed/0123456789abcdef0123456789abcdef", "https://rutube.ru/video/private/0123456789abcdef0123456789abcdef/?p=xyz"],
        "reddit": ["https://www.reddit.com/r/pics/comments/abc123/title/", "https://old.reddit.com/r/pics/comments/abc123/x/", "https://redd.it/abc123",
                   "https://v.redd.it/abc123", "https://www.reddit.com/r/pics/s/AbCdEf", "https://www.reddit.com/comments/abc123"],
    }

    def test_every_known_format_is_recognised(self):
        from core import helpers
        for platform, urls in self.CASES.items():
            for u in urls:
                if platform == "tiktok":
                    self.assertTrue(helpers.is_tiktok(u), u)
                elif platform == "youtube":
                    self.assertTrue(helpers.is_youtube(u), u)
                else:
                    self.assertEqual(helpers.detect_other_platform(u), platform, u)

    def test_plain_site_links_are_not_posts(self):
        from core import helpers
        for u in ("https://www.instagram.com/someuser/", "https://vk.com/id1", "https://www.pinterest.com/", "https://x.com/someone", "https://www.youtube.com/@channel"):
            self.assertIsNone(helpers.detect_other_platform(u), u)
            self.assertFalse(helpers.is_youtube(u), u)


class BroadcastMedia(unittest.TestCase):
    def test_button_rows_parse_and_validate(self):
        from core import web_broadcast as wb
        rows, err = wb.parse_buttons("Сайт | https://example.com\nКанал | https://t.me/c && Чат | https://t.me/chat")
        self.assertEqual(err, "")
        self.assertEqual([len(r) for r in rows], [1, 2])
        self.assertTrue(wb.parse_buttons("без ссылки")[1])
        self.assertTrue(wb.parse_buttons("x | javascript:alert(1)")[1])
        self.assertTrue(wb.parse_buttons("\n".join(f"b{i} | https://e.com/{i}" for i in range(9)))[1])
        self.assertTrue(wb.parse_buttons("a | https://a.com && b | https://b.com && c | https://c.com && d | https://d.com")[1])

    def test_image_sniffing_ignores_filename(self):
        from core import web_broadcast as wb
        self.assertEqual(wb.sniff_image(b"\xff\xd8\xff\xe0" + b"0" * 20), "jpg")
        self.assertEqual(wb.sniff_image(b"\x89PNG\r\n\x1a\n" + b"0" * 20), "png")
        self.assertEqual(wb.sniff_image(b"RIFF\x00\x00\x00\x00WEBPVP8 "), "webp")
        self.assertEqual(wb.sniff_image(b"<html><script>alert(1)</script>"), "")

    def test_photo_uploaded_once_then_file_id(self):
        from core import web_broadcast as wb
        sent = []

        class Msg:
            photo = [type("P", (), {"file_id": "FID1"})()]

        class Bot:
            async def send_photo(self, uid, photo, **kw):
                sent.append((uid, photo if isinstance(photo, str) else "FILE"))
                return Msg()

            async def send_message(self, *a, **k):
                sent.append(("msg", a[0]))

        async def run():
            b = Bot()
            r1 = await wb._send(b, 1, "hi", None, False, wb.BufferedInputFile(b"x", filename="a.jpg"))
            r2 = await wb._send(b, 2, "hi", None, False, r1[2])
            long = await wb._send(b, 3, "x" * 1500, None, False, "FID1")
            return r1, r2, long

        r1, r2, long = asyncio.run(run())
        self.assertEqual(r1[:2], ("ok", ""))
        self.assertEqual([x[1] for x in sent[:2]], ["FILE", "FID1"])
        self.assertIn(("msg", 3), sent)   # длинный текст не влез в подпись — ушёл отдельным сообщением


class BanPremiumPages(unittest.TestCase):
    def test_id_parsing_and_time_left(self):
        from web import pages
        self.assertEqual(pages._parse_ids("123456789, 987654321\n123456789 abc 12"), [123456789, 987654321])
        import time as _t
        self.assertEqual(pages._left(int(_t.time()) - 5), "истёк")
        self.assertIn("д", pages._left(int(_t.time()) + 3 * 86400 + 3600))


class StartStopLogs(unittest.TestCase):
    def test_start_and_stop_get_their_own_event_types(self):
        from core import logging_channel as lc
        seen = []
        with patch.object(lc.store, "system_event_append", lambda *a, **k: seen.append(a)):
            asyncio.run(lc.send_channel_log_reliable(None, "🚀 <b>Бот запущен</b>"))
            asyncio.run(lc.send_channel_log_reliable(None, "🛑 <b>Бот остановлен</b>"))
        self.assertEqual([x[0] for x in seen], ["botstart", "botstop"])
        from core.log_events import EVENT_META, CHANNEL_CATEGORIES
        self.assertIn("botstart", EVENT_META)
        self.assertNotIn("botstart", CHANNEL_CATEGORIES)  # уходит отдельным путём (send_channel_log_reliable)


class Onboarding(unittest.TestCase):
    def setUp(self):
        from core import onboarding as ob
        self.ob = ob
        ob._PENDING.clear(); ob._BLOCKED.clear()

    def test_challenges_are_solvable_in_every_language(self):
        for lang in self.ob.LANGS:
            for _ in range(60):
                ch = self.ob.new_challenge(lang)
                self.assertTrue(0 <= ch["correct"] < len(ch["options"]))
                if ch["kind"] == "count":
                    self.assertEqual(ch["text"].count(self.ob.ANIMALS[ch["target"]][0]) - 1, ch["correct"] + 1)
                else:
                    self.assertEqual(ch["options"][ch["correct"]], self.ob.ANIMALS[ch["target"]][0])

    def test_attempts_and_block(self):
        ob = self.ob
        with patch.object(ob.store, "_mark_dirty", lambda: None), patch.object(ob.store, "data", {}):
            st = ob.create_state(1, "ru", "tgc_promo", "ru")
            wrong = (st["ch"]["correct"] + 1) % 6
            res, _ = ob.check_answer(1, st["cid"], wrong)
            self.assertEqual(res, "wrong")
            ob.refresh(1, st)
            res, _ = ob.check_answer(1, st["cid"], (st["ch"]["correct"] + 1) % 6)
            self.assertEqual(res, "wrong")
            ob.refresh(1, st)
            res, _ = ob.check_answer(1, st["cid"], (st["ch"]["correct"] + 1) % 6)
            self.assertEqual(res, "blocked")
            self.assertGreater(ob.blocked_left(1), 0)

    def test_pass_records_attempt_time_and_accuracy(self):
        ob = self.ob
        with patch.object(ob.store, "_mark_dirty", lambda: None), patch.object(ob.store, "data", {}):
            st = ob.create_state(2, "en", "", "en")
            st["started"] -= 4.0
            ob.check_answer(2, st["cid"], (st["ch"]["correct"] + 1) % 6)
            ob.refresh(2, st)
            res, st2 = ob.check_answer(2, st["cid"], st["ch"]["correct"])
            self.assertEqual(res, "ok")
            rec = ob._remember_captcha(2, True, st2)
            self.assertEqual(rec["attempts"], 2)
            self.assertEqual(rec["accuracy"], 50)
            self.assertGreaterEqual(rec["secs"], 4.0)

    def test_start_payload_and_language_mapping(self):
        ob = self.ob
        self.assertEqual(ob.start_payload("/start tgc_promo"), "tgc_promo")
        self.assertEqual(ob.start_payload("/start@bot ref42"), "ref42")
        self.assertEqual(ob.start_payload("/start"), "")
        self.assertEqual(ob.lang_from_telegram("uk"), "uk")
        self.assertEqual(ob.lang_from_telegram("de"), "en")
        self.assertEqual(ob.lang_from_telegram(None), "ru")

    def test_empty_profile_is_suspicious_full_profile_is_not(self):
        from types import SimpleNamespace
        ob = self.ob

        class Bot:
            def __init__(self, photo, bio, gifts):
                self.photo, self.bio, self.gifts = photo, bio, gifts

            async def get_user_profile_photos(self, uid, limit=1):
                return SimpleNamespace(total_count=1 if self.photo else 0)

            async def get_chat(self, uid):
                return SimpleNamespace(bio="hi" if self.bio else None)

            async def get_user_gifts(self, uid, limit=1):
                return SimpleNamespace(total_count=1 if self.gifts else 0)

        empty = SimpleNamespace(id=8_100_000_000, username=None, is_premium=False, first_name="a", last_name=None, language_code=None)
        full = SimpleNamespace(id=500_000_000, username="real", is_premium=True, first_name="Ivan", last_name="P", language_code="ru")
        cap = {"attempts": 1, "secs": 6.0}
        bad = asyncio.run(ob.inspect_profile(Bot(False, False, False), empty, {}, cap))
        good = asyncio.run(ob.inspect_profile(Bot(True, True, True), full, {}, cap))
        self.assertTrue(bad["suspicious"])
        self.assertFalse(good["suspicious"])
        self.assertIn("нет фото", bad["reasons"])

    def test_survey_answer_is_saved_once(self):
        ob = self.ob
        with patch.object(ob.store, "_mark_dirty", lambda: None), patch.object(ob.store, "data", {}):
            self.assertTrue(ob.save_answer(5, "tgc"))
            self.assertFalse(ob.save_answer(5, "friend"))
            self.assertFalse(ob.save_answer(6, "no-such-option"))
            self.assertEqual(ob.survey_counts(), [("tgc", 1)])
        for lang in ob.LANGS:
            kb = ob.survey_kb(lang)
            self.assertEqual(sum(len(r) for r in kb.inline_keyboard), len(ob.SURVEY_OPTIONS))

    def test_new_user_event_is_written_once(self):
        ob = self.ob
        events = []

        async def fake_log(bot, cat, lines):
            events.append((cat, lines))

        prof = {"captcha": {"kind": "animal", "attempts": 2, "secs": 7.3, "accuracy": 50}, "flags": {"photo": False, "username": True, "bio": None, "gifts": False, "premium": False},
                "score": 5.5, "suspicious": True, "reasons": ["нет фото"], "year": 2025, "source": "tgc_x", "lang_tg": "ru", "logged": False}
        with patch.object(ob.store, "_mark_dirty", lambda: None), patch.object(ob.store, "data", {"profiles": {"7": prof}}), \
                patch.object(ob.store, "get_user_label", lambda u: "@x"), patch("core.logging_channel.log_event", fake_log):
            asyncio.run(ob.finalize_new_user(None, 7))
            asyncio.run(ob.finalize_new_user(None, 7))
        self.assertEqual(len(events), 1)
        text = "\n".join(events[0][1])
        for needle in ("Капча", "попытка 2", "Подозрительный аккаунт", "tgc_x", "Язык"):
            self.assertIn(needle, text)


class StatsDrilldown(unittest.TestCase):
    def test_bucket_ranges_and_heatmap(self):
        from web import activity, charts
        s, e, label = activity.bucket_range("day", "2026-12-10")
        self.assertEqual(e - s, 86400)
        self.assertIn("декабря", label)
        s, e, _ = activity.bucket_range("week", "2026-W50")
        self.assertEqual(e - s, 7 * 86400)
        s, e, _ = activity.bucket_range("month", "2026-12")
        self.assertEqual(round((e - s) / 86400), 31)
        self.assertIsNone(activity.bucket_range("day", "garbage"))
        svg = charts.heatmap([[0] * 24 for _ in range(6)] + [[1] + [0] * 23], ["a"] * 7)
        self.assertIn("class=\"cell h5\"", svg)
        self.assertEqual(activity.best_window([0] * 24), "—")
        self.assertEqual(activity.peak_text([0] * 18 + [9] + [0] * 5), "18:00–19:00 (МСК)")


class SurveyGate(unittest.TestCase):
    def _run(self, text, *, answered=False, support=False, admin=False, banned=False, payment=False, chat="private"):
        from types import SimpleNamespace
        import handlers.onboarding_handler as oh
        from core import onboarding as ob
        calls, sent = [], []

        async def handler(event, data):
            calls.append(1)

        class Bot:
            async def send_message(self, *a, **k):
                sent.append(a)

        class Ev(oh.Message):
            def __init__(self, **kw):
                self.__dict__.update(kw)

        ev = Ev(text=text, from_user=SimpleNamespace(id=42, is_bot=False), chat=SimpleNamespace(type=chat),
                successful_payment=object() if payment else None, bot=Bot())
        mw = oh.SurveyGateMiddleware()
        with patch.object(oh.store, "user_exists", lambda u: True), patch.object(oh, "is_admin", lambda u: admin), \
                patch.object(oh.store, "get_ban", lambda u: {"x": 1} if banned else None), \
                patch.object(ob, "has_answered", lambda u: answered), patch.object(oh, "get_lang", lambda u: "ru"), \
                patch("ui.support_state.waiting_support_message", {42: 1.0} if support else {}), \
                patch.object(oh, "_LAST_PROMPT", {}):
            asyncio.run(mw(handler, ev, {}))
        return len(calls), len(sent)

    def test_unanswered_user_is_locked_except_support(self):
        self.assertEqual(self._run("https://tiktok.com/@a/video/1"), (0, 1))     # заблокирован, получил вопрос
        self.assertEqual(self._run("/start"), (0, 1))
        self.assertEqual(self._run("/support")[0], 1)                              # /support проходит
        self.assertEqual(self._run("/support@tiksavesbot")[0], 1)
        self.assertEqual(self._run("моя жалоба", support=True)[0], 1)              # текст заявки проходит
        self.assertEqual(self._run("x", payment=True)[0], 1)                       # оплата проходит

    def test_answered_admin_banned_and_groups_are_not_locked(self):
        self.assertEqual(self._run("link", answered=True)[0], 1)
        self.assertEqual(self._run("link", admin=True)[0], 1)
        self.assertEqual(self._run("link", banned=True)[0], 1)
        self.assertEqual(self._run("link", chat="supergroup")[0], 1)


class BotButtonsInBroadcast(unittest.TestCase):
    def test_functional_buttons_with_custom_labels(self):
        from core import web_broadcast as wb
        rows, err = wb.parse_buttons("@donate | Поддержать нас\n@premium && @support\nСайт | https://example.com")
        self.assertEqual(err, "")
        self.assertEqual(rows[0], [("Поддержать нас", "cb:donate")])
        self.assertEqual(rows[1], [("", "cb:premium"), ("", "cb:support")])
        self.assertTrue(wb.parse_buttons("@nosuch")[1])
        self.assertTrue(wb.parse_buttons("@donate | " + "x" * 61)[1])
        kb = wb.build_markup("ru", "", rows)
        flat = [b for r in kb.inline_keyboard for b in r]
        self.assertEqual(flat[0].callback_data, "donate:open")
        self.assertEqual(flat[0].text, "Поддержать нас")           # своё название
        self.assertEqual(flat[1].callback_data, "premium:open")
        self.assertTrue(flat[1].text)                                 # название по умолчанию
        self.assertEqual(flat[3].url, "https://example.com")

    def test_every_catalog_callback_exists_in_the_bot(self):
        import re
        from core import web_broadcast as wb
        src = open(os.path.join(os.path.dirname(__file__), "..", "handlers", "donate_callbacks.py"), encoding="utf-8").read()
        for key, (cb, _label) in wb.BOT_BUTTONS.items():
            self.assertTrue(re.search(re.escape(cb.split(":")[0]) + r":", src) or cb in src, cb)

    def test_templates_save_overwrite_delete(self):
        from core import web_broadcast as wb
        with patch.object(wb.store, "_mark_dirty", lambda: None), patch.object(wb.store, "data", {}):
            self.assertTrue(wb.save_template("Акция", "Текст 1", "@donate"))
            self.assertTrue(wb.save_template("Акция", "Текст 2", "@premium"))
            self.assertEqual([(t["name"], t["text"]) for t in wb.list_templates()], [("Акция", "Текст 2")])
            self.assertFalse(wb.save_template("", "x", ""))
            self.assertTrue(wb.delete_template("Акция"))
            self.assertEqual(wb.list_templates(), [])


class DeleteUserAndConsole(unittest.TestCase):
    def test_delete_user_removes_everything_but_aggregates(self):
        from core.storage import store
        uid, other = 777000111, 777000222
        data = {
            "users": [uid, other], "lang": {str(uid): "en", str(other): "ru"}, "premium": {str(uid): 1900000000},
            "bans": {str(uid): {"until": 1}}, "first_seen": {str(uid): 1}, "last_seen": {str(uid): 2},
            "users_info": {str(uid): {"username": "x"}}, "users_map": {str(uid): "@x"},
            "history": {str(uid): [{"ts": 1}], str(other): [{"ts": 2}]},
            "user_stats": {"downloads": {str(uid): {"video_ops": 5}, str(other): {"video_ops": 1}}},
            "profiles": {str(uid): {"logged": True}}, "survey": {str(uid): {"a": "tgc"}},
            "captcha_log": [{"uid": uid, "ok": True}, {"uid": other, "ok": True}],
            "stats": {"d": {"2026-12-10": {"users_new": 3}}}, "system_events": [{"detail": f"user {uid}"}],
        }
        with patch.object(store, "data", data), patch.object(store, "_users_set", {uid, other}), patch.object(store, "_mark_dirty", lambda: None):
            report = store.delete_user(uid)
            self.assertEqual(store._users_set, {other})
        flat = str({k: v for k, v in data.items() if k not in ("stats", "system_events")})
        self.assertNotIn(str(uid), flat)                      # нигде не осталось
        self.assertIn(str(other), flat)                       # чужие данные целы
        self.assertEqual(data["stats"]["d"]["2026-12-10"]["users_new"], 3)   # агрегаты не тронуты
        self.assertGreater(sum(report.values()), 8)

    def test_console_buffer_filters_and_traceback(self):
        import logging
        from core.console_buffer import ConsoleBuffer
        buf = ConsoleBuffer()
        lg = logging.getLogger("t.console")
        lg.addHandler(buf)
        lg.setLevel(logging.DEBUG)
        lg.info("запущено %s", "ok")
        lg.warning("медленно")
        try:
            raise ValueError("boom")
        except ValueError:
            lg.exception("упало")
        self.assertEqual(len(buf.tail(10, "INFO")), 3)
        self.assertEqual(len(buf.tail(10, "ERROR")), 1)
        self.assertIn("ValueError: boom", buf.tail(10, "ERROR")[0]["msg"])
        self.assertEqual(len(buf.tail(10, "INFO", "запущено")), 1)
        lg.removeHandler(buf)


class SelectiveCaptcha(unittest.TestCase):
    def setUp(self):
        from core import onboarding as ob
        self.ob = ob
        ob._LINKS.clear(); ob._RATE.clear(); ob._CHALLENGE.clear(); ob._LAST_ALERT.clear()

    def _patched(self):
        ob = self.ob
        return patch.multiple(ob, _skip_checks=lambda u: False), patch.object(ob.store, "data", {}), patch.object(ob.store, "_mark_dirty", lambda: None)

    def test_same_link_from_several_accounts_triggers_challenge(self):
        ob = self.ob
        p1, p2, p3 = self._patched()
        with p1, p2, p3:
            link = "https://vm.tiktok.com/ZMabc/?utm=1"
            self.assertEqual(ob.note_activity(1, link)[0], "")
            self.assertEqual(ob.note_activity(2, link + "x")[0], "")      # другая ссылка — не считается
            self.assertEqual(ob.note_activity(2, "tiktok.com/ZMabc")[0], "")
            reason, group, key = ob.note_activity(3, "https://www.vm.tiktok.com/ZMabc")
            self.assertEqual(reason, "same_link")
            self.assertEqual(sorted(group), [1, 2, 3])
            self.assertTrue(all(ob.is_challenged(u) for u in (1, 2, 3)))

    def test_flood_triggers_challenge(self):
        ob = self.ob
        p1, p2, p3 = self._patched()
        with p1, p2, p3:
            reasons = [ob.note_activity(9, "hi")[0] for _ in range(ob.FLOOD_MESSAGES)]
            self.assertEqual(reasons[-1], "flood")
            self.assertEqual(set(reasons[:-1]), {""})

    def test_verified_premium_and_admin_are_never_challenged(self):
        ob = self.ob
        with patch.object(ob.store, "data", {"verified": {"5": int(__import__("time").time())}}), patch.object(ob.store, "_mark_dirty", lambda: None):
            for _ in range(ob.FLOOD_MESSAGES + 3):
                self.assertEqual(ob.note_activity(5, "https://tiktok.com/@a/video/1")[0], "")
            self.assertTrue(ob.verified_recently(5))

    def test_ordinary_profile_gets_no_captcha_and_event_says_so(self):
        from types import SimpleNamespace
        ob = self.ob

        class Bot:
            async def get_user_profile_photos(self, uid, limit=1):
                return SimpleNamespace(total_count=3)

            async def get_chat(self, uid):
                return SimpleNamespace(bio="hello")

            async def get_user_gifts(self, uid, limit=1):
                return SimpleNamespace(total_count=1)

        user = SimpleNamespace(id=500_000_001, username="ivan", is_premium=True, first_name="Ivan", last_name="P", language_code="ru")
        prof = asyncio.run(ob.screen_new_user(Bot(), user, "tgc_x"))
        self.assertFalse(prof["suspicious"])
        self.assertIsNone(prof["captcha"])
        events = []

        async def fake_log(bot, cat, lines):
            events.append("\n".join(lines))

        with patch.object(ob.store, "_mark_dirty", lambda: None), patch.object(ob.store, "data", {"profiles": {"500000001": prof}}), \
                patch.object(ob.store, "get_user_label", lambda u: "@ivan"), patch("core.logging_channel.log_event", fake_log):
            asyncio.run(ob.finalize_new_user(None, 500_000_001))
        self.assertIn("не требовалась", events[0])
        self.assertIn("tgc_x", events[0])


class PinterestAudio(unittest.TestCase):
    def test_hls_is_preferred_because_mp4_variants_can_be_silent(self):
        from downloaders.platform_fallbacks import _pin_pick_from_lists
        lists = [{"V_720P": {"url": "https://v.pinimg.com/videos/mc/720p/a.mp4", "width": 720, "height": 1280},
                  "V_HLSV4": {"url": "https://v.pinimg.com/videos/mc/hls/a.m3u8", "width": 540, "height": 960}}]
        pick = _pin_pick_from_lists(lists)
        self.assertTrue(pick["hls"])
        only_mp4 = _pin_pick_from_lists([{"V_720P": {"url": "https://v.pinimg.com/a.mp4", "width": 720, "height": 1280}}])
        self.assertFalse(only_mp4["hls"])

    def test_ytdlp_format_for_pinterest_goes_through_hls(self):
        from downloaders import youtube_provider as yp
        self.assertTrue(yp._format_for_height(None, "https://www.pinterest.com/pin/1/").startswith("best[protocol^=m3u8]"))
        self.assertTrue(yp._format_for_height(None, "https://pin.it/abc").startswith("best[protocol^=m3u8]"))
        self.assertNotIn("m3u8", yp._format_for_height(720, "https://youtu.be/x"))


class NoSongSearch(unittest.TestCase):
    def test_no_find_song_button_anywhere(self):
        from ui import keyboards
        self.assertFalse(hasattr(keyboards, "song_kb"))
        kb = keyboards.under_video_kb(has_music=True, has_description=True, req_id="r1", lang="ru", has_song=True)
        data = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertNotIn("dl:song:r1", data)
        self.assertIn("dl:audio:r1", data)            # «Музыка» осталась
        from downloaders import song_search
        self.assertFalse(hasattr(song_search, "search_links"))


class StorageFlush(unittest.TestCase):
    def test_db_flush_writes_only_changed_keys_and_isolates_failures(self):
        from core import storage as st
        written = []

        async def fake_set(key, value, blob=None):
            if key == "huge":
                raise TimeoutError()       # как таймаут записи тяжёлого ключа
            written.append(key)

        store = st.store
        data = {"lang": {"1": "ru"}, "huge": {"x": "y" * 10}, "users": []}
        errors = []
        with patch.object(st, "_USE_DB", True), patch.object(st, "_db_set", fake_set), patch.object(store, "data", data), \
                patch.object(store, "_db_digest", {}), patch.object(store, "_dirty", True), \
                patch.object(st.log, "error", lambda *a, **k: errors.append(a)):
            asyncio.run(store._flush())
            self.assertIn("lang", written)                       # нормальные ключи записаны, несмотря на сбой «huge»
            self.assertTrue(store._dirty)                        # будет повтор в следующем автосохранении
            self.assertTrue(errors)
            self.assertIn("huge", str(errors[0]))                # в журнале видно, какой ключ упал
            self.assertIn("TimeoutError", str(errors[0]))
            written.clear()
            asyncio.run(store._flush())
            self.assertNotIn("lang", written)                    # неизменившийся ключ повторно не пишется


if __name__ == "__main__":
    unittest.main()
