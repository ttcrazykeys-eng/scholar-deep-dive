import json
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import parse_pdf_text as parser  # noqa: E402


LONG_GAP = "\n".join(f"Body sentence {i} with enough text to pass section thresholds." for i in range(120))


class SplitSectionsTests(unittest.TestCase):
    def test_methods_before_results_keeps_results_in_article(self):
        text = (
            "Abstract\nA short abstract.\n\n"
            "1. Introduction\nIntro text.\n\n"
            "2. Methods\nWe used PyTorch and MATLAB. " + LONG_GAP + "\n\n"
            "3. Results\nResults text with key finding 42.\n\n"
            "4. Discussion\nDiscussion text.\n\n"
            "References\n1. Author A. Paper. 2020.\n"
        )
        split = parser.split_sections(text)
        self.assertIn("Results text with key finding 42.", split["article"])
        self.assertNotIn("Results text with key finding 42.", split["methods"])
        self.assertIn("PyTorch", split["methods"])
        self.assertTrue(split["has_methods_section"])

    def test_methods_after_results(self):
        text = (
            "Abstract\nA short abstract.\n\n"
            "1. Introduction\nIntro text.\n\n"
            "2. Results\nResults text.\n\n"
            "3. Materials and Methods\nMethods text. " + LONG_GAP + "\n\n"
            "References\n1. Author A. Paper. 2020.\n"
        )
        split = parser.split_sections(text)
        self.assertIn("Results text.", split["article"])
        self.assertIn("Methods text.", split["methods"])
        self.assertTrue(split["has_methods_section"])

    def test_results_and_discussion_ends_methods(self):
        text = (
            "Abstract\nA short abstract.\n\n"
            "2. Materials and Methods\nMethods text. " + LONG_GAP + "\n\n"
            "3. Results and Discussion\nCombined results.\n"
        )
        split = parser.split_sections(text)
        self.assertIn("Combined results.", split["article"])
        self.assertNotIn("Combined results.", split["methods"])

    def test_references_do_not_swallow_appendix(self):
        text = (
            "Abstract\nA short abstract.\n\n"
            "1. Introduction\nIntro text.\n\n"
            "2. Methods\nMethods text. " + LONG_GAP + "\n\n"
            "References\n1. Author A. Paper. 2020.\n\n"
            "Appendix A\nAppendix hyperparameter table and details.\n"
        )
        split = parser.split_sections(text)
        self.assertIn("Appendix hyperparameter table and details.", split["article"])
        self.assertIn("Appendix A", split["appendix"])
        self.assertNotIn("Appendix hyperparameter", split["references"])

    def test_no_references_keeps_whole_text(self):
        text = "Abstract\nA.\n\n1. Methods\nMethods text. " + LONG_GAP
        split = parser.split_sections(text)
        self.assertIn("Methods text.", split["article"])
        self.assertEqual(split["references"], "")

    def test_missing_methods_sets_fallback_scope(self):
        text = "Abstract\nA.\n\n1. Introduction\nNo methods heading here.\n"
        split = parser.split_sections(text)
        self.assertFalse(split["has_methods_section"])
        self.assertEqual(split["methods_scope"], "fallback")

    def test_computational_detection_is_not_biology_only(self):
        text = "We trained the model in PyTorch and used MATLAB for signal processing."
        found, hits = parser.detect_computational_methods("", text)
        self.assertTrue(found)
        self.assertTrue(any("PyTorch" in h for h in hits))


class ManifestMergeTests(unittest.TestCase):
    def test_merge_preserves_figure_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "paper_manifest.json").write_text(
                json.dumps({"figures_extracted": True, "figure_files": ["fig1.png"]}),
                encoding="utf-8",
            )
            parser.write_manifest_merged(
                out, {"slug": "paper", "figures_extracted": False, "txt_path": "x.txt"}
            )
            merged = json.loads((out / "paper_manifest.json").read_text(encoding="utf-8"))
            self.assertTrue(merged["figures_extracted"])
            self.assertEqual(merged["figure_files"], ["fig1.png"])


if __name__ == "__main__":
    unittest.main()
