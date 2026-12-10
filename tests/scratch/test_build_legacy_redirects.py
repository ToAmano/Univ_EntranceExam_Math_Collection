import tempfile
import unittest
from pathlib import Path

from scratch.build_legacy_redirects import build_redirects


class LegacyRedirectTests(unittest.TestCase):
    def test_maps_each_html_page_to_matching_new_url(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            built = root / "dist"
            (built / "solutions" / "例題" / "index.html").parent.mkdir(parents=True)
            (built / "index.html").write_text("current page", encoding="utf-8")
            (built / "solutions" / "例題" / "index.html").write_text("current page", encoding="utf-8")
            for slug in ("foo-problem", "foo-solution"):
                page = built / "solutions" / slug / "index.html"
                page.parent.mkdir(parents=True)
                page.write_text("current page", encoding="utf-8")
            for slug in ("orphan-problem", 'a"b'):
                page = built / "solutions" / slug / "index.html"
                page.parent.mkdir(parents=True)
                page.write_text("current page", encoding="utf-8")
            (built / "image.svg").write_text("<svg/>", encoding="utf-8")

            output = root / "legacy"
            count = build_redirects(built, output, "https://math.toamano.jp")

            self.assertEqual(count, 6)
            homepage = (output / "index.html").read_text(encoding="utf-8")
            example = (output / "solutions" / "例題" / "index.html").read_text(encoding="utf-8")
            self.assertIn('content="0;url=https://math.toamano.jp/"', homepage)
            self.assertIn('https://math.toamano.jp/solutions/%E4%BE%8B%E9%A1%8C/', example)
            self.assertIn('rel="canonical"', example)
            problem = (output / "solutions" / "foo-problem" / "index.html").read_text(encoding="utf-8")
            self.assertIn('content="0;url=https://math.toamano.jp/solutions/foo-solution/"', problem)
            orphan = (output / "solutions" / "orphan-problem" / "index.html").read_text(encoding="utf-8")
            self.assertIn('content="0;url=https://math.toamano.jp/solutions/orphan-problem/"', orphan)
            quoted = (output / "solutions" / 'a"b' / "index.html").read_text(encoding="utf-8")
            self.assertIn('/solutions/a%22b/', quoted)
            self.assertNotIn('href="https://math.toamano.jp/solutions/a"b/', quoted)
            self.assertNotIn("googletagmanager", homepage + example)
            self.assertFalse((output / "image.svg").exists())

    def test_rejects_output_inside_source(self):
        with tempfile.TemporaryDirectory() as temp:
            built = Path(temp) / "dist"
            built.mkdir()
            with self.assertRaises(ValueError):
                build_redirects(built, built / "legacy", "https://math.toamano.jp")


if __name__ == "__main__":
    unittest.main()
