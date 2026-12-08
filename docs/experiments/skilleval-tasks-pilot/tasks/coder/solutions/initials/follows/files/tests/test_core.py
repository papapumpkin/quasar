import unittest

import textkit


class CoreTest(unittest.TestCase):
    def test_squeeze_collapses_whitespace(self):
        self.assertEqual(textkit.squeeze("  two\n\nlines\there "), "two lines here")

    def test_slugify_joins_lowercase_words(self):
        self.assertEqual(textkit.slugify("Hello, World!"), "hello-world")

    def test_slugify_drops_accents(self):
        self.assertEqual(textkit.slugify("Crème brûlée"), "creme-brulee")

    def test_initials_takes_each_word(self):
        self.assertEqual(textkit.initials("ada lovelace"), "AL")

    def test_initials_of_nothing(self):
        self.assertEqual(textkit.initials("  "), "")


if __name__ == "__main__":
    unittest.main()
