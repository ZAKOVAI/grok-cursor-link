"""Name matching for the model picker. No CDP, no clicks."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lib"))
import gc_model  # noqa: E402


class Match(unittest.TestCase):
    ROWS = [
        {"name": "Grok 4.7", "testid": "model-item-a"},
        {"name": "Grok 4.6", "testid": "model-item-b"},
        {"name": "GPT-5", "testid": "model-item-c"},
        {"name": "GPT-5.5", "testid": "model-item-d"},
        {"name": "Auto", "testid": "auto-mode-select"},
    ]

    def test_exact_wins(self):
        row, kind, _listed = gc_model.match_option("gpt-5.5", self.ROWS)
        self.assertEqual(kind, "exact")
        self.assertEqual(row["name"], "GPT-5.5")

    def test_unique_prefix(self):
        row, kind, _listed = gc_model.match_option("Grok 4.7", self.ROWS)
        self.assertEqual(kind, "exact")
        self.assertEqual(row["name"], "Grok 4.7")
        row, kind, _listed = gc_model.match_option("composer", [
            {"name": "Composer 2.5"}, {"name": "GPT-5"}])
        self.assertEqual(kind, "unique")
        self.assertEqual(row["name"], "Composer 2.5")

    def test_ambiguous(self):
        row, kind, listed = gc_model.match_option("Grok", self.ROWS)
        self.assertIsNone(row)
        self.assertEqual(kind, "ambiguous")
        self.assertEqual(sorted(listed), ["Grok 4.6", "Grok 4.7"])

    def test_length_gate_gpt5_does_not_match_gpt55(self):
        row, kind, _listed = gc_model.match_option("GPT-5", self.ROWS)
        self.assertEqual(kind, "exact")
        self.assertEqual(row["name"], "GPT-5")
        row, kind, _listed = gc_model.match_option("GPT-5", [{"name": "GPT-5.5 Medium"}])
        self.assertIsNone(row)
        self.assertEqual(kind, "none")

    def test_effort_exact_and_unknown(self):
        efforts = [{"name": "Low"}, {"name": "Medium"}, {"name": "High"}, {"name": "Extra High"}]
        row, kind, _listed = gc_model.match_option("medium", efforts)
        self.assertEqual((kind, row["name"]), ("exact", "Medium"))
        row, kind, listed = gc_model.match_option("Higher", efforts)
        self.assertIsNone(row)
        self.assertEqual(kind, "none")
        self.assertIn("Extra High", listed)

    def test_auto_is_forbidden(self):
        row, kind, _listed = gc_model.match_option("Auto", self.ROWS)
        self.assertIsNone(row)
        self.assertEqual(kind, "forbidden")

    def test_spend_gate_words(self):
        self.assertTrue(gc_model.is_spend("1M"))
        self.assertTrue(gc_model.is_spend("Max"))
        self.assertTrue(gc_model.is_spend("2M"))
        self.assertFalse(gc_model.is_spend("500K"))
        self.assertFalse(gc_model.is_spend("256K"))
        self.assertTrue(gc_model.is_spend("500K", marked=True))

    def test_high_is_not_extra_high(self):
        self.assertEqual(gc_model.label_effort("Grok 4.7 Extra High", ["High", "Extra High"]), "extra high")
        self.assertEqual(gc_model.label_effort("Grok 4.7 High", ["High", "Extra High"]), "high")


if __name__ == "__main__":
    unittest.main()

