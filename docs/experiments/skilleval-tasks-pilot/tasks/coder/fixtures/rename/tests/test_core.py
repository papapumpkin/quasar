import unittest

import textkit


class CoreTest(unittest.TestCase):
    def test_squeeze_collapses_whitespace(self):
        self.assertEqual(textkit.squeeze("  two\n\nlines\there "), "two lines here")

    def test_make_slug_joins_lowercase_words(self):
        self.assertEqual(textkit.make_slug("Hello, World!"), "hello-world")

    def test_make_slug_drops_accents(self):
        self.assertEqual(textkit.make_slug("Crème brûlée"), "creme-brulee")


if __name__ == "__main__":
    unittest.main()
