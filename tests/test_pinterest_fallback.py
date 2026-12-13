import unittest

import stubs

stubs.install()

from downloaders import platform_fallbacks as pf  # noqa: E402


class PinterestImagePins(unittest.TestCase):
    def test_original_image_wins(self):
        data = {
            "images": {
                "236x": {"url": "https://i.pinimg.com/236x/a.jpg"},
                "orig": {"url": "https://i.pinimg.com/originals/a.jpg"},
            }
        }
        self.assertEqual(pf._pin_image_from_data(data), "https://i.pinimg.com/originals/a.jpg")

    def test_nested_images_are_found(self):
        data = [{"node": {"images": {"736x": {"url": "https://i.pinimg.com/736x/b.jpg"}}}}]
        self.assertEqual(pf._pin_image_from_data(data), "https://i.pinimg.com/736x/b.jpg")

    def test_plain_string_image(self):
        data = {"images": {"orig": "https://i.pinimg.com/originals/c.jpg"}}
        self.assertEqual(pf._pin_image_from_data(data), "https://i.pinimg.com/originals/c.jpg")

    def test_broken_data_returns_none(self):
        for data in (None, {}, [], {"images": {"orig": {}}}, {"images": {"orig": {"url": "ftp://x"}}}):
            with self.subTest(data=data):
                self.assertIsNone(pf._pin_image_from_data(data))

    def test_og_image_meta_tag(self):
        html = '<meta property="og:image" content="https://i.pinimg.com/originals/d.jpg">'
        self.assertEqual(pf._pin_image_from_html(html), "https://i.pinimg.com/originals/d.jpg")
        reversed_attrs = '<meta content="https://i.pinimg.com/736x/e.jpg" name="og:image">'
        self.assertEqual(pf._pin_image_from_html(reversed_attrs), "https://i.pinimg.com/736x/e.jpg")

    def test_protocol_relative_and_escaped_urls(self):
        rel = '<meta property="og:image" content="//i.pinimg.com/originals/f.jpg">'
        self.assertEqual(pf._pin_image_from_html(rel), "https://i.pinimg.com/originals/f.jpg")
        escaped = '<meta property="og:image" content="https:\\u002F\\u002Fi.pinimg.com\\u002Foriginals\\u002Fg.jpg">'
        self.assertEqual(pf._pin_image_from_html(escaped), "https://i.pinimg.com/originals/g.jpg")
        amp = '<meta property="og:image" content="https://i.pinimg.com/originals/h.jpg?a=1&amp;b=2">'
        self.assertEqual(pf._pin_image_from_html(amp), "https://i.pinimg.com/originals/h.jpg?a=1&b=2")

    def test_page_without_image(self):
        self.assertIsNone(pf._pin_image_from_html("<html><body>no preview</body></html>"))

    def test_image_info_shape(self):
        info = pf._make_image_info(
            vid="123", url="https://pin.it/x", image_url="https://i/1.jpg", title="Pin"
        )
        self.assertEqual(info["_image_url"], "https://i/1.jpg")
        self.assertEqual(info["_direct_url"], "https://i/1.jpg")
        self.assertEqual(info["duration"], 0)
        self.assertEqual(info["ext"], "jpg")
        self.assertEqual(info["title"], "Pin")


if __name__ == "__main__":
    unittest.main()
