import unittest

import textkit


class CoreTest(unittest.TestCase):
    def test_squeeze_collapses_whitespace(self):
        self.assertEqual(textkit.squeeze("  two\n\nlines\there "), "two lines here")

    def test_slugify_joins_lowercase_words(self):
        self.assertEqual(textkit.slugify("Hello, World!"), "hello-world")

    def test_slugify_drops_accents(self):
        self.assertEqual(textkit.slugify("Crème brûlée"), "creme-brulee")

    def test_dedupe_lines_drops_repeats(self):
        self.assertEqual(textkit.dedupe_lines(["a", "a", "b"]), ["a", "b"])

    def test_dedupe_lines_keeps_the_last_occurrence(self):
        self.assertEqual(textkit.dedupe_lines(["a", "b", "a"]), ["b", "a"])


if __name__ == "__main__":
    unittest.main()
