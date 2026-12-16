import unittest

import stubs

stubs.install()

from core.helpers import (  # noqa: E402
    canonical_tiktok_url,
    extract_tiktok_video_id,
    is_tiktok_post_url,
    is_tiktok_short_url,
    normalize_tiktok_url,
    tiktok_post_parts,
)

VID = "7300000000000000000"


class TikTokLinks(unittest.TestCase):
    def test_regular_video(self):
        url = f"https://www.tiktok.com/@creator/video/{VID}?is_from_webapp=1"
        self.assertEqual(canonical_tiktok_url(url), f"https://www.tiktok.com/@creator/video/{VID}")
        self.assertTrue(is_tiktok_post_url(url))
        self.assertEqual(extract_tiktok_video_id(url), VID)
        self.assertFalse(is_tiktok_short_url(url))

    def test_photo_post(self):
        url = f"https://www.tiktok.com/@creator/photo/{VID}"
        self.assertEqual(tiktok_post_parts(url), {"user": "creator", "kind": "photo", "id": VID})
        self.assertEqual(canonical_tiktok_url(url), url)

    def test_empty_nick_is_repaired(self):
        broken = f"https://www.tiktok.com/@/video/{VID}"
        self.assertEqual(normalize_tiktok_url(broken), f"https://www.tiktok.com/@i/video/{VID}")
        self.assertEqual(tiktok_post_parts(broken), {"user": "i", "kind": "video", "id": VID})
        self.assertEqual(canonical_tiktok_url(broken), f"https://www.tiktok.com/@i/video/{VID}")
        self.assertTrue(is_tiktok_post_url(broken))

    def test_mobile_html_form(self):
        url = f"https://m.tiktok.com/v/{VID}.html"
        self.assertEqual(tiktok_post_parts(url), {"user": "i", "kind": "video", "id": VID})

    def test_share_codes_are_posts(self):
        for url in (
            "https://www.tiktok.com/ZSsMMyKwP/",
            "https://www.tiktok.com/t/ZTabc123/",
            "https://vm.tiktok.com/ZMabc123/",
            "https://tt.site/t/abcdefg",
        ):
            with self.subTest(url=url):
                self.assertTrue(is_tiktok_short_url(url))
                self.assertTrue(is_tiktok_post_url(url))
                self.assertIsNotNone(canonical_tiktok_url(url))

    def test_non_posts_are_rejected(self):
        for url in (
            "https://www.tiktok.com/@creator",
            "https://www.tiktok.com/@creator/",
            "https://www.tiktok.com/in/about",
            "https://www.tiktok.com/about",
            "https://www.tiktok.com/404",
            "https://www.tiktok.com/search?q=cats",
            "https://www.tiktok.com/tag/cats",
            "https://www.tiktok.com/foryou",
        ):
            with self.subTest(url=url):
                self.assertFalse(is_tiktok_post_url(url))
                self.assertIsNone(canonical_tiktok_url(url))

    def test_non_tiktok_url(self):
        for url in ("https://youtu.be/dQw4w9WgXcQ", "", "просто текст"):
            with self.subTest(url=url):
                self.assertIsNone(canonical_tiktok_url(url))
                self.assertFalse(is_tiktok_post_url(url))


if __name__ == "__main__":
    unittest.main()
