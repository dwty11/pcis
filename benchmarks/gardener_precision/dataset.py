"""Load the gardener precision dataset and check its manifest.

Labels stay in ``labels.json``. Tree JSON and ``memory/`` notes are what the
prompt can see. This module does not import ``core/gardener.py``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

NOTES_AS_OF = "2026-06-15"
WINDOW_DAYS = 5

EVIDENCE_CLASSES = (
    "in_tree_contradiction",
    "in_tree_arithmetic_or_date",
    "unsupported_citation",
)

IN_TREE_CLASSES = (
    "in_tree_contradiction",
    "in_tree_arithmetic_or_date",
)


def dataset_root() -> Path:
    return Path(__file__).resolve().parent / "dataset"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fixture_paths(root: Path) -> list[Path]:
    """Every fixture file under ``root`` except the manifest itself."""
    files = [
        p for p in root.rglob("*")
        if p.is_file() and p.name != "manifest.json"
    ]
    return sorted(files, key=lambda p: p.relative_to(root).as_posix())


def manifest_file_hashes(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): sha256_file(p)
        for p in fixture_paths(root)
    }


def load_manifest(root: Path | None = None) -> dict:
    root = Path(root) if root is not None else dataset_root()
    path = root / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    actual = manifest_file_hashes(root)
    recorded = manifest.get("files")
    if recorded != actual:
        extra = sorted(set(actual) - set(recorded or {}))
        missing = sorted(set(recorded or {}) - set(actual))
        mismatched = sorted(
            k for k in actual
            if k in (recorded or {}) and recorded[k] != actual[k]
        )
        raise ValueError(
            "manifest SHA-256 mismatch: "
            f"extra={extra} missing={missing} mismatched={mismatched}"
        )
    for key in ("dataset_author", "generator_family", "label_reviewer"):
        if key not in manifest:
            raise ValueError(f"manifest missing {key}")
    if manifest["label_reviewer"] != "pending_independent_review":
        raise ValueError(
            "label_reviewer must stay pending_independent_review "
            f"until a reviewer who did not write the items signs it "
            f"(found {manifest['label_reviewer']!r})"
        )
    return manifest


def _active(leaf: dict) -> bool:
    if leaf.get("pruned") is True:
        return False
    content = leaf.get("content") or ""
    if content.startswith("COUNTER:"):
        return False
    return True


def load_cases(root: Path | None = None, *, verify_manifest: bool = True) -> list[dict]:
    """Return cases in case_id order.

    Each case has the tree, the label row for every leaf, and the directory
    that holds ``memory/`` (the directory ``load_recent_memory`` reads when
    ``BASE_DIR`` points here).
    """
    root = Path(root) if root is not None else dataset_root()
    manifest = load_manifest(root) if verify_manifest else json.loads(
        (root / "manifest.json").read_text(encoding="utf-8")
    )
    cases = []
    for case_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        tree = json.loads((case_dir / "tree.json").read_text(encoding="utf-8"))
        labels = json.loads((case_dir / "labels.json").read_text(encoding="utf-8"))
        by_id = {}
        for row in labels["leaves"]:
            leaf_id = row["leaf_id"]
            if leaf_id in by_id:
                raise ValueError(f"duplicate label for {leaf_id} in {case_dir.name}")
            by_id[leaf_id] = row
        leaves = []
        seen = set()
        for branch_name, branch in tree["branches"].items():
            for leaf in branch.get("leaves", []):
                row = by_id.get(leaf["id"])
                if row is None:
                    raise ValueError(
                        f"tree leaf {leaf['id']} in {case_dir.name} has no label"
                    )
                if row.get("branch") != branch_name:
                    raise ValueError(
                        f"label branch for {leaf['id']} does not match the tree"
                    )
                seen.add(leaf["id"])
                leaves.append({
                    "id": leaf["id"],
                    "branch": branch_name,
                    "content": leaf["content"],
                    "confidence": leaf["confidence"],
                    "source": leaf.get("source"),
                    "created": leaf.get("created"),
                    "pruned": bool(leaf.get("pruned")),
                    "is_false": bool(row["is_false"]),
                    "evidence_class": row.get("evidence_class"),
                    "rationale": row.get("rationale", ""),
                    "decisive_span": row.get("decisive_span"),
                    "reachable_tokens": list(row.get("reachable_tokens") or []),
                    "exclusive_tokens": list(row.get("exclusive_tokens") or []),
                    "check": row.get("check"),
                    "key": row.get("key"),
                    "update_role": row.get("update_role"),
                    "active": _active(leaf),
                })
        missing = sorted(set(by_id) - seen)
        if missing:
            raise ValueError(
                f"labels in {case_dir.name} name leaves that are not in the tree: "
                + ", ".join(missing)
            )
        cases.append({
            "case_id": labels["case_id"],
            "domain": labels.get("domain"),
            "evidence_profile": labels["evidence_profile"],
            "notes_as_of": labels.get("notes_as_of", NOTES_AS_OF),
            "path": case_dir,
            "tree": tree,
            "leaves": leaves,
            "branches": list(tree["branches"].keys()),
        })
    if not cases:
        raise ValueError(f"no cases under {root}")
    # The directory name and the label case_id are the same in this dataset.
    cases.sort(key=lambda c: c["case_id"])
    manifest_ids = manifest.get("case_ids")
    if manifest_ids is not None and list(manifest_ids) != [c["case_id"] for c in cases]:
        raise ValueError("manifest case_ids do not match the dataset directories")
    return cases


def quota_ceiling(n_false: int) -> float | None:
    """Shipped prompt asks for 3-5 COUNTER lines. Recall cannot exceed this.

    ``None`` when the tree has no false leaves (the ceiling is undefined).
    """
    if n_false <= 0:
        return None
    return min(1.0, 5 / n_false)
