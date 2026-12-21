#!/usr/bin/env python3
"""Hash-chained belief-history transitions and tamper detection."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.join(TESTS_DIR, "..")
CORE_DIR = os.path.join(ROOT_DIR, "core")
sys.path.insert(0, CORE_DIR)
sys.path.insert(0, ROOT_DIR)

from core.belief_decay import apply_decay_to_tree  # noqa: E402
from core.belief_history import (  # noqa: E402
    VALID_CHANGE_TYPES,
    hash_record,
    record_change,
    verify_history,
)
from core.belief_updater import update_from_synapse  # noqa: E402
from core.knowledge_tree import (  # noqa: E402
    compute_branch_hash,
    compute_root_hash,
    hash_leaf,
    hash_leaf_v2,
    rehash_leaf,
)

CLI = [sys.executable, "-m", "pcis.cli"]


def _seal(tree):
    for name, branch in tree["branches"].items():
        branch["hash"] = compute_branch_hash(branch.get("leaves", []))
    tree["root_hash"] = compute_root_hash(tree)
    return tree


def _v1_tree(leaf_id="leaf-1", confidence=0.85, content="Test belief",
             branch="technical", source="test"):
    timestamp = "2026-01-01 00:00:00 UTC"
    leaf = {
        "id": leaf_id,
        "content": content,
        "confidence": confidence,
        "source": source,
        "created": timestamp,
        "hash": hash_leaf(content, branch, timestamp),
    }
    tree = {
        "version": 1,
        "instance": "test",
        "last_updated": timestamp,
        "root_hash": "",
        "branches": {branch: {"hash": "", "leaves": [leaf]}},
    }
    return _seal(tree)


def _v2_tree(leaf_id="leaf-1", confidence=0.85, content="Test belief",
             branch="technical", source="test", created=None):
    timestamp = created or "2026-01-01 00:00:00 UTC"
    leaf = {
        "id": leaf_id,
        "content": content,
        "confidence": confidence,
        "source": source,
        "created": timestamp,
        "promoted_to": None,
        "hash_schema": 2,
    }
    leaf["hash"] = hash_leaf_v2(leaf, branch)
    tree = {
        "version": 1,
        "instance": "test",
        "last_updated": timestamp,
        "root_hash": "",
        "branches": {branch: {"hash": "", "leaves": [leaf]}},
    }
    return _seal(tree)


def _leaf(tree, leaf_id="leaf-1"):
    for branch_name, branch in tree["branches"].items():
        for leaf in branch["leaves"]:
            if leaf["id"] == leaf_id:
                return branch_name, leaf
    raise AssertionError(f"missing leaf {leaf_id}")


def _apply_and_record(tree, history_file, change_type, new_value, reason="test",
                      leaf_id="leaf-1"):
    branch_name, leaf = _leaf(tree, leaf_id)
    field = {
        "confidence_update": "confidence",
        "decayed": "confidence",
        "content_edit": "content",
        "source_update": "source",
        "created": "confidence",
    }[change_type]
    old_value = None if change_type == "created" else leaf[field]
    hash_before = "" if change_type == "created" else leaf["hash"]
    if change_type != "created":
        leaf[field] = new_value
        rehash_leaf(leaf, branch_name)
        _seal(tree)
    return record_change(
        leaf_id, change_type, old_value, new_value, reason, tree,
        history_file=history_file,
        leaf_hash_before=hash_before,
        leaf_hash_after=leaf["hash"],
    )


def _write_history(path, records):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(records, handle, indent=2)


def _read_history(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _legacy_record(leaf_id="leaf-1", change_type="confidence_update",
                   old_value=0.8, new_value=0.85, leaf_hash=""):
    return {
        "leaf_id": leaf_id,
        "change_type": change_type,
        "old_value": old_value,
        "new_value": new_value,
        "reason": "legacy",
        "leaf_hash_before": leaf_hash,
        "leaf_hash_after": leaf_hash,
        "timestamp": "2026-01-01T00:00:00 UTC",
    }


@pytest.fixture
def history_file(tmp_path):
    return str(tmp_path / "history.json")


class TestChainWrite:
    def test_first_record_starts_the_chain(self, history_file):
        tree = _v1_tree()
        rec = _apply_and_record(
            tree, history_file, "confidence_update", 0.90, "first",
        )
        assert rec["history_schema"] == 2
        assert rec["prev_hash"] is None
        assert rec["event_hash"] == hash_record(rec)
        ok, errors = verify_history(history_file=history_file, tree=tree)
        assert ok, errors

    def test_second_record_links_to_the_first(self, history_file):
        tree = _v1_tree()
        first = _apply_and_record(
            tree, history_file, "confidence_update", 0.90, "first",
        )
        second = _apply_and_record(
            tree, history_file, "confidence_update", 0.92, "second",
        )
        assert second["prev_hash"] == first["event_hash"]
        assert second["event_hash"] == hash_record(second)
        ok, errors = verify_history(history_file=history_file, tree=tree)
        assert ok, errors

    def test_all_change_types_are_chained(self, history_file):
        tree = _v2_tree()
        previous = None
        values = {
            "created": 0.85,
            "confidence_update": 0.90,
            "decayed": 0.70,
            "content_edit": "Edited belief",
            "source_update": "review",
        }
        for change_type in (
            "created", "confidence_update", "decayed",
            "content_edit", "source_update",
        ):
            rec = _apply_and_record(
                tree, history_file, change_type, values[change_type], change_type,
            )
            assert rec["change_type"] == change_type
            assert rec["history_schema"] == 2
            assert rec["event_hash"] == hash_record(rec)
            assert rec["prev_hash"] == previous
            previous = rec["event_hash"]
            assert rec["leaf_hash_after"]
        assert set(values) <= VALID_CHANGE_TYPES
        ok, errors = verify_history(history_file=history_file, tree=tree)
        assert ok, errors

    def test_schema2_confidence_update_binds_distinct_leaf_hashes(self, history_file):
        tree = _v2_tree(confidence=0.85)
        rec = _apply_and_record(
            tree, history_file, "confidence_update", 0.90,
        )
        assert rec["leaf_hash_before"] != rec["leaf_hash_after"]
        _, leaf = _leaf(tree)
        assert rec["leaf_hash_after"] == leaf["hash"]
        ok, errors = verify_history(history_file=history_file, tree=tree)
        assert ok, errors

    def test_schema1_confidence_update_keeps_the_same_leaf_hash(self, history_file):
        tree = _v1_tree(confidence=0.85)
        rec = _apply_and_record(
            tree, history_file, "confidence_update", 0.90,
        )
        assert rec["leaf_hash_before"] == rec["leaf_hash_after"]
        ok, errors = verify_history(history_file=history_file, tree=tree)
        assert ok, errors

    def test_reconstructed_schema2_before_hash_without_caller_digest(self, history_file):
        tree = _v2_tree(confidence=0.85)
        branch_name, leaf = _leaf(tree)
        old_hash = leaf["hash"]
        leaf["confidence"] = 0.90
        rehash_leaf(leaf, branch_name)
        _seal(tree)
        rec = record_change(
            "leaf-1", "confidence_update", 0.85, 0.90, "reconstruct", tree,
            history_file=history_file,
        )
        assert rec["leaf_hash_before"] == old_hash
        assert rec["leaf_hash_after"] == leaf["hash"]


class TestDecayAndUpdater:
    def test_decayed_transitions_are_chained(self, tmp_path):
        created = (datetime.now(timezone.utc) - timedelta(days=365)).strftime(
            "%Y-%m-%d %H:%M:%S UTC"
        )
        tree = _v2_tree(confidence=0.9, created=created, branch="lessons")
        tree_path = tmp_path / "data" / "tree.json"
        history_file = str(tmp_path / "history.json")
        tree_path.parent.mkdir(parents=True)
        tree_path.write_text(json.dumps(tree), encoding="utf-8")

        summary = apply_decay_to_tree(
            str(tree_path), half_life_days=180, history_file=history_file,
        )
        assert summary["updated"] == 1
        records = _read_history(history_file)
        assert len(records) == 1
        rec = records[0]
        assert rec["change_type"] == "decayed"
        assert rec["history_schema"] == 2
        assert rec["prev_hash"] is None
        assert rec["event_hash"] == hash_record(rec)
        assert rec["leaf_hash_before"] != rec["leaf_hash_after"]

        on_disk = json.loads(tree_path.read_text(encoding="utf-8"))
        ok, errors = verify_history(history_file=history_file, tree=on_disk)
        assert ok, errors

    def test_synapse_update_writes_a_chained_record(self, tmp_path):
        tree = _v2_tree(confidence=0.80)
        history_file = str(tmp_path / "history.json")
        log_file = str(tmp_path / "log.json")
        synapse = {
            "id": "syn-test",
            "from_leaf": "other",
            "to_leaf": "leaf-1",
            "relation": "SUPPORTS",
            "note": "",
            "source": "test",
            "created": "2026-01-02 00:00:00 UTC",
            "hash": "ab" * 32,
        }
        update_from_synapse(
            synapse, tree, log_file=log_file, history_file=history_file,
        )
        records = _read_history(history_file)
        assert len(records) == 1
        rec = records[0]
        assert rec["change_type"] == "confidence_update"
        assert rec["prev_hash"] is None
        assert rec["event_hash"] == hash_record(rec)
        assert rec["leaf_hash_before"] != rec["leaf_hash_after"]
        ok, errors = verify_history(history_file=history_file, tree=tree)
        assert ok, errors


class TestLegacyCompatibility:
    def test_legacy_unchained_history_verifies(self, history_file):
        tree = _v1_tree()
        _, leaf = _leaf(tree)
        records = [
            _legacy_record(leaf_hash=leaf["hash"]),
            _legacy_record(
                change_type="decayed", old_value=0.85, new_value=0.80,
                leaf_hash=leaf["hash"],
            ),
        ]
        _write_history(history_file, records)
        ok, errors = verify_history(history_file=history_file, tree=tree)
        assert ok, errors

    def test_missing_history_file_is_clean(self, tmp_path):
        ok, errors = verify_history(
            history_file=str(tmp_path / "absent.json"), tree=_v1_tree(),
        )
        assert ok, errors

    def test_legacy_prefix_then_chained_suffix_verifies(self, history_file):
        tree = _v1_tree()
        _, leaf = _leaf(tree)
        _write_history(history_file, [_legacy_record(leaf_hash=leaf["hash"])])
        rec = _apply_and_record(
            tree, history_file, "confidence_update", 0.90, "after legacy",
        )
        assert rec["prev_hash"] is None
        records = _read_history(history_file)
        assert "event_hash" not in records[0]
        assert records[1]["event_hash"] == rec["event_hash"]
        ok, errors = verify_history(history_file=history_file, tree=tree)
        assert ok, errors

    def test_unchained_record_after_chain_is_rejected(self, history_file):
        tree = _v1_tree()
        _apply_and_record(tree, history_file, "confidence_update", 0.90)
        records = _read_history(history_file)
        records.append(_legacy_record(old_value=0.90, new_value=0.91))
        _write_history(history_file, records)
        ok, errors = verify_history(history_file=history_file, tree=tree)
        assert not ok
        assert any("unchained record after the hash chain started" in e for e in errors)


class TestTamperDetection:
    def _two_updates(self, history_file):
        tree = _v2_tree()
        _apply_and_record(tree, history_file, "confidence_update", 0.90, "first")
        _apply_and_record(tree, history_file, "confidence_update", 0.92, "second")
        return tree

    def test_modified_transition_value_fails(self, history_file):
        tree = self._two_updates(history_file)
        records = _read_history(history_file)
        records[1]["new_value"] = 0.11
        _write_history(history_file, records)
        ok, errors = verify_history(history_file=history_file, tree=tree)
        assert not ok
        assert any("event_hash mismatch" in e for e in errors)

    def test_modified_transition_weight_fails(self, history_file):
        tree = self._two_updates(history_file)
        records = _read_history(history_file)
        records[0]["old_value"] = 0.01
        _write_history(history_file, records)
        ok, errors = verify_history(history_file=history_file, tree=tree)
        assert not ok
        assert any("event_hash mismatch" in e for e in errors)

    def test_reordered_transitions_fail(self, history_file):
        tree = self._two_updates(history_file)
        records = _read_history(history_file)
        records[0], records[1] = records[1], records[0]
        _write_history(history_file, records)
        ok, errors = verify_history(history_file=history_file, tree=tree)
        assert not ok
        assert any("prev_hash mismatch" in e for e in errors)

    def test_deleted_transition_fails(self, history_file):
        tree = self._two_updates(history_file)
        records = _read_history(history_file)
        del records[0]
        _write_history(history_file, records)
        ok, errors = verify_history(history_file=history_file, tree=tree)
        assert not ok
        assert any("prev_hash mismatch" in e for e in errors)

    def test_broken_prev_hash_fails(self, history_file):
        tree = self._two_updates(history_file)
        records = _read_history(history_file)
        records[1]["prev_hash"] = "0" * 64
        records[1]["event_hash"] = hash_record(records[1])
        _write_history(history_file, records)
        ok, errors = verify_history(history_file=history_file, tree=tree)
        assert not ok
        assert any("prev_hash mismatch" in e for e in errors)

    def test_mismatched_leaf_hash_fails_against_the_tree(self, history_file):
        tree = _v2_tree()
        _apply_and_record(tree, history_file, "confidence_update", 0.90)
        records = _read_history(history_file)
        records[0]["leaf_hash_after"] = "ab" * 32
        records[0]["event_hash"] = hash_record(records[0])
        _write_history(history_file, records)
        ok, errors = verify_history(history_file=history_file, tree=tree)
        assert not ok
        assert any("leaf_hash_after does not match the current leaf hash" in e for e in errors)

    def test_decayed_record_tamper_fails(self, history_file):
        tree = _v2_tree()
        _apply_and_record(tree, history_file, "decayed", 0.40, "time decay")
        records = _read_history(history_file)
        records[0]["new_value"] = 0.99
        _write_history(history_file, records)
        ok, errors = verify_history(history_file=history_file, tree=tree)
        assert not ok
        assert any("event_hash mismatch" in e for e in errors)

    def test_continuity_break_between_leaf_hashes_fails(self, history_file):
        tree = self._two_updates(history_file)
        records = _read_history(history_file)
        records[1]["leaf_hash_before"] = "cd" * 32
        records[1]["event_hash"] = hash_record(records[1])
        _write_history(history_file, records)
        ok, errors = verify_history(history_file=history_file, tree=tree)
        assert not ok
        assert any("leaf_hash_before does not match the previous transition" in e for e in errors)


class TestCliVerify:
    def _init_with_history(self, tmp_path):
        subprocess.run(
            CLI + ["--dir", str(tmp_path), "init"],
            check=True, capture_output=True,
        )
        subprocess.run(
            CLI + ["--dir", str(tmp_path), "add", "lessons", "Chain claim"],
            check=True, capture_output=True,
        )
        tree_path = tmp_path / "data" / "tree.json"
        tree = json.loads(tree_path.read_text(encoding="utf-8"))
        leaf = tree["branches"]["lessons"]["leaves"][0]
        history_file = str(tmp_path / "data" / "belief-history.json")
        old = leaf["confidence"]
        before = leaf["hash"]
        leaf["confidence"] = 0.77
        rehash_leaf(leaf, "lessons")
        _seal(tree)
        tree_path.write_text(json.dumps(tree, indent=2), encoding="utf-8")
        record_change(
            leaf["id"], "confidence_update", old, 0.77, "cli", tree,
            history_file=history_file,
            leaf_hash_before=before,
            leaf_hash_after=leaf["hash"],
        )
        return history_file

    def _verify(self, tmp_path):
        result = subprocess.run(
            CLI + ["--dir", str(tmp_path), "verify"],
            capture_output=True, text=True,
        )
        return result.returncode, result.stdout

    def test_cli_verify_accepts_chained_history(self, tmp_path):
        self._init_with_history(tmp_path)
        rc, out = self._verify(tmp_path)
        assert rc == 0, out
        assert "CLEAN" in out

    def test_cli_verify_accepts_legacy_history(self, tmp_path):
        history_file = self._init_with_history(tmp_path)
        tree = json.loads((tmp_path / "data" / "tree.json").read_text(encoding="utf-8"))
        leaf = tree["branches"]["lessons"]["leaves"][0]
        _write_history(history_file, [_legacy_record(
            leaf_id=leaf["id"],
            old_value=leaf["confidence"],
            new_value=leaf["confidence"],
            leaf_hash=leaf["hash"],
        )])
        rc, out = self._verify(tmp_path)
        assert rc == 0, out
        assert "CLEAN" in out

    def test_cli_verify_rejects_tampered_chained_history(self, tmp_path):
        history_file = self._init_with_history(tmp_path)
        records = _read_history(history_file)
        records[0]["new_value"] = 0.12
        _write_history(history_file, records)
        rc, out = self._verify(tmp_path)
        assert rc == 1, out
        assert "TAMPERED" in out
        assert "event_hash mismatch" in out

    def test_cli_verify_without_history_file_still_clean(self, tmp_path):
        subprocess.run(
            CLI + ["--dir", str(tmp_path), "init"],
            check=True, capture_output=True,
        )
        rc, out = self._verify(tmp_path)
        assert rc == 0, out
        assert "CLEAN" in out
