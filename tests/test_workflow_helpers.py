import json
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import workflow_helpers as h  # noqa: E402


def item(slug, year, reading=None):
    data = {"slug": slug, "year": year, "title": slug, "journal": "J"}
    if reading:
        data["artifacts"] = {"reading": reading}
    return data


class SelectionTests(unittest.TestCase):
    def test_explicit_slugs_win(self):
        items = [item("a", 2020), item("b", 2021), item("c", 2022)]
        selected = h.select_deep_slugs(items, mode="standard", top_k=1, deep_slugs=["a"])
        self.assertEqual(selected, {"a"})

    def test_year_diverse_default(self):
        items = [item("a2020", 2020), item("b2020", 2020), item("a2021", 2021), item("a2022", 2022)]
        selected = h.select_deep_slugs(items, mode="standard", top_k=3, deep_slugs=[])
        self.assertEqual(selected, {"a2022", "a2021", "a2020"})

    def test_deep_mode_selects_all(self):
        items = [item("a", 2020), item("b", 2021)]
        self.assertEqual(
            h.select_deep_slugs(items, mode="deep", top_k=1, deep_slugs=[]),
            {"a", "b"},
        )

    def test_existing_reading_is_not_automatically_promoted(self):
        items = [item("old", 2020, {"status": "done"}), item("new", 2022)]
        selected = h.select_deep_slugs(items, mode="standard", top_k=1, deep_slugs=[])
        self.assertEqual(selected, {"new"})


class StateTests(unittest.TestCase):
    def test_merge_discovery_preserves_artifacts(self):
        existing = [{"slug": "a", "artifacts": {"digest": {"status": "done"}}, "status": {"x": "y"}}]
        discovered = [{"slug": "a", "title": "new title", "year": 2021}]
        merged = h.merge_discovery(existing, discovered)
        self.assertEqual(merged[0]["artifacts"], {"digest": {"status": "done"}})
        self.assertEqual(merged[0]["title"], "new title")

    def test_artifact_freshness_requires_hash_and_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.md"
            out.write_text("content", encoding="utf-8")
            it = {"slug": "a"}
            h.mark_artifact(
                it, "reading", status="done", input_hash="h1",
                prompt_version="p1", model="m1", output_path=out,
            )
            self.assertTrue(
                h.artifact_is_fresh(
                    it, "reading", input_hash="h1", prompt_version="p1",
                    model="m1", output_path=out,
                )
            )
            self.assertFalse(
                h.artifact_is_fresh(
                    it, "reading", input_hash="h2", prompt_version="p1",
                    model="m1", output_path=out,
                )
            )

    def test_digest_validation_and_legacy_mapping(self):
        old = {
            "slug": "a",
            "one_line_breakthrough": "x",
            "key_genes_or_models": ["G1"],
            "experimental_system": "plant",
            "key_quantitative_results": "42",
            "is_review": False,
            "has_code_or_omics": True,
        }
        self.assertEqual(h.validate_digest(old), [])
        new = h.normalize_digest(old)
        self.assertEqual(new["key_methods_or_models"], ["G1"])
        self.assertTrue(new["has_computational_methods"])

    def test_merge_hash_changes_with_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "a.txt"
            a.write_text("one", encoding="utf-8")
            h1 = h.hash_files([a])
            a.write_text("two", encoding="utf-8")
            self.assertNotEqual(h1, h.hash_files([a]))

    def test_report_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "r.md"
            p.write_text("# T\n\n## 1. A\n\n## 2. B\n\n## 3. C\n", encoding="utf-8")
            self.assertEqual(
                h.validate_markdown_report(p, required_sections=3, min_chars=10),
                [],
            )
            self.assertTrue(
                h.validate_markdown_report(p, required_sections=5, min_chars=10)
            )

    def test_groups_are_chronological(self):
        items = [item("c", 2022), item("a", 2020), item("b", 2021)]
        groups = h.group_for_synthesis(items, 2)
        self.assertEqual([[x["slug"] for x in g] for g in groups], [["a", "b"], ["c"]])

    def test_backup_stale_output_prevents_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "report.md"
            p.write_text("old", encoding="utf-8")
            backup = h.backup_existing_output(p)
            self.assertFalse(p.exists())
            self.assertEqual(backup.read_text(encoding="utf-8"), "old")


if __name__ == "__main__":
    unittest.main()
