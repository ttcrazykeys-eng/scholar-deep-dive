"""Pure helpers for the scholar-deep-dive workflow.

These functions are intentionally free of workflow runtime globals so they can be
unit-tested without running Antigravity's `run_workflow` environment.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable


PARSER_VERSION = "2026-12-16-sectioned-v2"
DIGEST_PROMPT_VERSION = "digest-v2-general"
READER_PROMPT_VERSION = "reader-v2-methods-included"
CODER_PROMPT_VERSION = "coder-v2-methods-only"
SYNTH_PROMPT_VERSION = "synthesis-v2-digest-first"

DIGEST_REQUIRED = (
    "slug",
    "one_line_breakthrough",
    "key_methods_or_models",
    "study_system_or_dataset",
    "key_quantitative_results",
    "is_review",
    "has_computational_methods",
)

REPORT_SECTIONS = {
    "reader_standard": 3,
    "reader_deep": 5,
    "coder": 3,
}


def estimate_text_tokens(text: str) -> int:
    """Rough mixed English/Chinese token estimate used only for telemetry."""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return int(cjk / 1.5 + other / 4.0)


def estimate_file_tokens(path: Path | str | None) -> int:
    if not path:
        return 0
    p = Path(path)
    if not p.exists() or not p.is_file():
        return 0
    return estimate_text_tokens(p.read_text(encoding="utf-8", errors="ignore"))


def hash_files(paths: Iterable[Path | str | None]) -> str:
    """Hash the exact text inputs consumed by an agent."""
    h = hashlib.sha256()
    for item in paths:
        if not item:
            h.update(b"<none>\n")
            continue
        p = Path(item)
        h.update(str(p).encode("utf-8"))
        h.update(b"\n")
        if p.exists() and p.is_file():
            h.update(p.read_bytes())
        else:
            h.update(b"<missing>")
        h.update(b"\n<END>\n")
    return h.hexdigest()


def normalize_digest(data: dict[str, Any]) -> dict[str, Any]:
    """Accept the previous biology-specific digest schema as a migration path."""
    d = dict(data or {})
    if "key_methods_or_models" not in d and "key_genes_or_models" in d:
        d["key_methods_or_models"] = d.get("key_genes_or_models") or []
    if "study_system_or_dataset" not in d and "experimental_system" in d:
        d["study_system_or_dataset"] = d.get("experimental_system") or ""
    if "has_computational_methods" not in d and "has_code_or_omics" in d:
        d["has_computational_methods"] = d.get("has_code_or_omics")
    return d


def validate_digest(data: dict[str, Any]) -> list[str]:
    """Return human-readable problems; empty list means valid."""
    d = normalize_digest(data)
    errors: list[str] = []
    for key in DIGEST_REQUIRED:
        value = d.get(key)
        if value is None:
            errors.append(f"missing {key}")
        elif key == "key_methods_or_models":
            if not isinstance(value, list):
                errors.append("key_methods_or_models must be a list")
        elif key in {"is_review", "has_computational_methods"}:
            if not isinstance(value, bool):
                errors.append(f"{key} must be boolean")
        elif not isinstance(value, str) or not value.strip():
            errors.append(f"{key} must be a non-empty string")
    return errors


def validate_markdown_report(
    path: Path | str | None,
    *,
    required_sections: int,
    min_chars: int = 200,
    max_chars: int | None = None,
) -> list[str]:
    errors: list[str] = []
    p = Path(path) if path else None
    if not p or not p.exists() or not p.is_file():
        return ["report file does not exist"]
    text = p.read_text(encoding="utf-8", errors="ignore")
    if len(text.strip()) < min_chars:
        errors.append(f"report too short ({len(text)} chars < {min_chars})")
    for section_no in range(1, required_sections + 1):
        if not re.search(rf"^##\s+{section_no}\.", text, re.MULTILINE):
            errors.append(f"missing section heading ## {section_no}.")
    if max_chars is not None and len(text) > max_chars:
        errors.append(f"report too long ({len(text)} chars > {max_chars})")
    return errors


def migrate_artifact_state(item: dict[str, Any]) -> None:
    """Move old string status labels into an artifact dict without claiming freshness."""
    artifacts = item.setdefault("artifacts", {})
    old_status = item.get("status")
    if isinstance(old_status, dict):
        for name, value in old_status.items():
            if name in {"digest", "reading", "methods"} and name not in artifacts:
                artifacts[name] = {"status": "legacy", "legacy_value": value}


def artifact_is_fresh(
    item: dict[str, Any],
    name: str,
    *,
    input_hash: str,
    prompt_version: str,
    model: str,
    output_path: Path | str | None,
    extra_key: str | None = None,
    extra_value: str | None = None,
) -> bool:
    artifact = item.get("artifacts", {}).get(name, {})
    if artifact.get("status") != "done":
        return False
    if artifact.get("input_hash") != input_hash:
        return False
    if artifact.get("prompt_version") != prompt_version:
        return False
    if artifact.get("model") != model:
        return False
    if extra_key and artifact.get(extra_key) != extra_value:
        return False
    if output_path:
        p = Path(output_path)
        if not p.exists() or p.stat().st_size == 0:
            return False
    return True


def mark_artifact(
    item: dict[str, Any],
    name: str,
    *,
    status: str,
    input_hash: str,
    prompt_version: str,
    model: str,
    output_path: Path | str | None,
    extra: dict[str, Any] | None = None,
) -> None:
    payload: dict[str, Any] = {
        "status": status,
        "input_hash": input_hash,
        "prompt_version": prompt_version,
        "model": model,
        "path": str(output_path) if output_path else None,
    }
    if extra:
        payload.update(extra)
    item.setdefault("artifacts", {})[name] = payload


def merge_discovery(existing: list[dict[str, Any]], discovered: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Use discovered papers as the item list while preserving per-paper state."""
    old_by_slug = {it.get("slug"): it for it in existing if it.get("slug")}
    merged: list[dict[str, Any]] = []
    for new_item in discovered:
        slug = new_item.get("slug")
        item = dict(new_item)
        old = old_by_slug.get(slug, {})
        for key in ("artifacts", "status"):
            if key in old:
                item[key] = old[key]
        merged.append(item)
    return merged


def _year(item: dict[str, Any]) -> int:
    try:
        return int(item.get("year") or 0)
    except (TypeError, ValueError):
        return 0


def select_deep_slugs(
    items: list[dict[str, Any]],
    *,
    mode: str,
    top_k: int,
    deep_slugs: Iterable[str],
) -> set[str]:
    """Select deep-reading targets.

    Explicit slugs always win. Otherwise standard mode uses a deterministic
    year-diverse round-robin: newest paper of each year first, then remaining
    papers newest-first. This avoids silently spending the whole deep-read budget
    on recent high-impact journals.
    """
    available = {it.get("slug") for it in items if it.get("slug")}
    if mode == "deep":
        return set(available)

    selected = {str(s) for s in deep_slugs if str(s) in available}
    if top_k <= 0 or len(selected) >= top_k:
        return selected

    by_year: dict[int, list[dict[str, Any]]] = {}
    for it in items:
        if it.get("slug") in selected:
            continue
        by_year.setdefault(_year(it), []).append(it)

    for year in sorted(by_year, reverse=True):
        by_year[year].sort(key=lambda it: it.get("slug", ""))

    years = sorted(by_year, reverse=True)
    while len(selected) < top_k and any(by_year[y] for y in years):
        for year in years:
            if len(selected) >= top_k:
                break
            if by_year[year]:
                selected.add(by_year[year].pop(0).get("slug"))
    return selected


def group_for_synthesis(
    items: list[dict[str, Any]], group_size: int = 10
) -> list[list[dict[str, Any]]]:
    """Chronological grouping used only when synthesis input exceeds its budget."""
    ordered = sorted(
        list(items),
        key=lambda it: (_year(it), str(it.get("slug", ""))),
    )
    size = max(1, int(group_size))
    return [ordered[i : i + size] for i in range(0, len(ordered), size)]


def read_json_file(path: Path | str | None) -> dict[str, Any]:
    if not path:
        return {}
    p = Path(path)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def backup_existing_output(path: Path | str | None) -> Path | None:
    """Move a stale output aside so a failed retry cannot validate old content."""
    if not path:
        return None
    p = Path(path)
    if not p.exists() or not p.is_file():
        return None
    backup = p.with_name(p.name + ".bak")
    backup.unlink(missing_ok=True)
    p.replace(backup)
    return backup
