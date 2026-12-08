import unittest

import textkit


class CoreTest(unittest.TestCase):
    def test_squeeze_collapses_whitespace(self):
        self.assertEqual(textkit.squeeze("  two\n\nlines\there "), "two lines here")

    def test_slugify_joins_lowercase_words(self):
        self.assertEqual(textkit.slugify("Hello, World!"), "hello-world")

    def test_slugify_drops_accents(self):
        self.assertEqual(textkit.slugify("Crème brûlée"), "creme-brulee")

    def test_truncate_leaves_short_text_alone(self):
        self.assertEqual(textkit.truncate("hello world", 20), "hello world")

    def test_truncate_cuts_between_words(self):
        self.assertEqual(textkit.truncate("the quick brown fox", 12), "the quick...")


if __name__ == "__main__":
    unittest.main()
