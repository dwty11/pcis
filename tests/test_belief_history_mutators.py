#!/usr/bin/env python3
"""Mutators, strict history loading, and fail-closed history schema checks."""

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
SCRIPTS_DIR = os.path.join(ROOT_DIR, "scripts")
sys.path.insert(0, CORE_DIR)
sys.path.insert(0, ROOT_DIR)
sys.path.insert(0, SCRIPTS_DIR)

from core.belief_decay import apply_decay_to_tree  # noqa: E402
from core.belief_history import (  # noqa: E402
    hash_record,
    record_change,
    verify_history,
)
from core.knowledge_tree import (  # noqa: E402
    compute_branch_hash,
    compute_root_hash,
    hash_leaf,
    hash_leaf_v2,
    prune_leaf,
    rehash_leaf,
)

CLI = [sys.executable, "-m", "pcis.cli"]


def _seal(tree):
    for name, branch in tree["branches"].items():
        branch["hash"] = compute_branch_hash(branch.get("leaves", []))
    tree["root_hash"] = compute_root_hash(tree)
    return tree


def _aged_created():
    return (datetime.now(timezone.utc) - timedelta(days=400)).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )


def _v1_leaf(leaf_id="leaf-1", confidence=0.9, content="legacy claim",
             created=None, branch="lessons"):
    created = created or _aged_created()
    return {
        "id": leaf_id,
        "content": content,
        "source": "test",
        "confidence": confidence,
        "created": created,
        "hash": hash_leaf(content, branch, created),
    }


def _v2_leaf(leaf_id="leaf-1", confidence=0.9, content="current claim",
             created=None, branch="lessons"):
    created = created or _aged_created()
    leaf = {
        "id": leaf_id,
        "content": content,
        "source": "test",
        "confidence": confidence,
        "created": created,
        "promoted_to": None,
        "hash_schema": 2,
    }
    leaf["hash"] = hash_leaf_v2(leaf, branch)
    return leaf


def _write_pcis_tree(base, leaf, branch="lessons"):
    data = base / "data"
    data.mkdir(parents=True, exist_ok=True)
    tree = _seal({
        "version": 1,
        "instance": "test",
        "root_hash": "",
        "branches": {branch: {"hash": "", "leaves": [leaf]}},
    })
    path = data / "tree.json"
    path.write_text(json.dumps(tree, indent=2), encoding="utf-8")
    return path, tree


def _run(args, base):
    result = subprocess.run(
        CLI + ["--dir", str(base)] + args,
        capture_output=True, text=True,
    )
    return result.returncode, result.stdout, result.stderr


def _history_path(base):
    return str(base / "data" / "belief-history.json")


def _decay(base):
    apply_decay_to_tree(
        str(base / "data" / "tree.json"),
        half_life_days=180,
        history_file=_history_path(base),
    )


class TestMutatorsStayClean:
    def test_migrate_hashes_after_decay_verifies_clean(self, tmp_path):
        _write_pcis_tree(tmp_path, _v1_leaf())
        _decay(tmp_path)
        rc, out, err = _run(["migrate-hashes"], tmp_path)
        assert rc == 0, out + err
        rc, out, err = _run(["verify"], tmp_path)
        assert rc == 0, out + err
        assert "CLEAN" in out

    def test_soft_prune_after_history_verifies_clean(self, tmp_path):
        path, tree = _write_pcis_tree(tmp_path, _v2_leaf())
        _decay(tmp_path)
        tree = json.loads(path.read_text(encoding="utf-8"))
        leaf_id = tree["branches"]["lessons"]["leaves"][0]["id"]
        rc, out, err = _run(["prune", "lessons", leaf_id], tmp_path)
        assert rc == 0, out + err
        rc, out, err = _run(["verify"], tmp_path)
        assert rc == 0, out + err
        assert "CLEAN" in out

    def test_action_log_after_decay_verifies_clean_v1_and_v2(self, tmp_path, monkeypatch):
        from action_log import emit_action, record_outcome

        for schema, leaf in (("v1", _v1_leaf(leaf_id="belief-1")),
                             ("v2", _v2_leaf(leaf_id="belief-1"))):
            base = tmp_path / schema
            _write_pcis_tree(base, leaf)
            monkeypatch.setenv("PCIS_BASE_DIR", str(base))
            _decay(base)
            started = emit_action(
                agent_id="gardener",
                tool_name="adversarial_pass",
                belief_id="belief-1",
                journal_path=str(base / "data" / "action_log.jsonl"),
            )
            record_outcome(
                action_id=started["event_id"],
                outcome_severity=0.1,
                agent_id="gardener",
                journal_path=str(base / "data" / "action_log.jsonl"),
            )
            rc, out, err = _run(["verify"], base)
            assert rc == 0, f"{schema}: {out}{err}"
            assert "CLEAN" in out

    def test_prune_refresh_then_decay_verifies_clean(self, tmp_path, monkeypatch):
        path, tree = _write_pcis_tree(tmp_path, _v2_leaf(confidence=0.4))
        monkeypatch.setenv("PCIS_BASE_DIR", str(tmp_path))
        _decay(tmp_path)
        tree = json.loads(path.read_text(encoding="utf-8"))
        leaf = tree["branches"]["lessons"]["leaves"][0]
        hash_before = leaf["hash"]
        old_conf = leaf["confidence"]
        leaf["confidence"] = 0.8
        leaf["last_refreshed"] = "2026-06-01 00:00:00 UTC"
        rehash_leaf(leaf, "lessons")
        _seal(tree)
        path.write_text(json.dumps(tree, indent=2), encoding="utf-8")
        from core.belief_history import record_leaf_mutation
        record_leaf_mutation(
            tree, leaf, "refreshed", old_conf, 0.8,
            "interactive review refresh", hash_before,
            history_file=_history_path(tmp_path),
        )
        _decay(tmp_path)
        rc, out, err = _run(["verify"], tmp_path)
        assert rc == 0, out + err
        assert "CLEAN" in out

    def test_knowledge_prune_execute_after_history_verifies_clean(self, tmp_path, monkeypatch):
        import knowledge_prune as kp
        import knowledge_tree as kt

        path, _tree = _write_pcis_tree(tmp_path, _v2_leaf(confidence=0.2))
        monkeypatch.setenv("PCIS_BASE_DIR", str(tmp_path))
        _decay(tmp_path)
        monkeypatch.setattr(kp, "TREE_FILE", str(path))
        monkeypatch.setattr(kt, "TREE_FILE", str(path))
        monkeypatch.setattr(kp, "PRUNE_LOG", str(tmp_path / "data" / "prune-log.json"))
        kp.cmd_execute(yes=True)
        rc, out, err = _run(["verify"], tmp_path)
        assert rc == 0, out + err
        assert "CLEAN" in out

    def test_back_sign_after_history_verifies_clean(self, tmp_path, monkeypatch):
        from back_sign_leaves import back_sign_tree

        monkeypatch.setenv("PCIS_BASE_DIR", str(tmp_path))
        path, _tree = _write_pcis_tree(tmp_path, _v2_leaf())
        _decay(tmp_path)
        back_sign_tree(str(path))
        rc, out, err = _run(["verify"], tmp_path)
        assert rc == 0, out + err
        assert "CLEAN" in out

    def test_recompute_after_history_verifies_clean(self, tmp_path, monkeypatch):
        from core.belief_updater import recompute_all, update_from_synapse

        monkeypatch.setenv("PCIS_BASE_DIR", str(tmp_path))
        path, tree = _write_pcis_tree(tmp_path, _v2_leaf(confidence=0.8, leaf_id="leaf-1"))
        history_file = _history_path(tmp_path)
        log_file = str(tmp_path / "data" / "belief-updates.json")
        synapse = {
            "id": "syn-1",
            "from_leaf": "other",
            "to_leaf": "leaf-1",
            "relation": "SUPPORTS",
            "created": "2026-02-01 00:00:00 UTC",
        }
        update_from_synapse(
            synapse, tree, log_file=log_file, history_file=history_file,
        )
        path.write_text(json.dumps(tree, indent=2), encoding="utf-8")
        recompute_all(
            tree, synapses={"synapses": [synapse]}, log_file=log_file,
            history_file=history_file,
        )
        path.write_text(json.dumps(tree, indent=2), encoding="utf-8")
        ok, errors = verify_history(history_file=history_file, tree=tree)
        assert ok, errors
        rc, out, err = _run(["verify"], tmp_path)
        assert rc == 0, out + err
        assert "CLEAN" in out


class TestStrictHistoryAndSchema:
    def test_duplicate_json_keys_fail_verify(self, tmp_path):
        _write_pcis_tree(tmp_path, _v2_leaf())
        _decay(tmp_path)
        history = tmp_path / "data" / "belief-history.json"
        text = history.read_text(encoding="utf-8")
        history.write_text(
            text.replace('"leaf_id":', '"leaf_id": "forged", "leaf_id":', 1),
            encoding="utf-8",
        )
        rc, out, err = _run(["verify"], tmp_path)
        assert rc == 1, out + err
        assert "TAMPERED" in out
        assert "duplicate JSON key" in out

    def test_min_history_schema_rejects_missing_empty_and_stripped(self, tmp_path):
        _write_pcis_tree(tmp_path, _v2_leaf())
        rc, out, err = _run(["verify", "--min-history-schema", "2"], tmp_path)
        assert rc == 1, out + err
        assert "min_history_schema" in out

        _decay(tmp_path)
        history = tmp_path / "data" / "belief-history.json"
        records = json.loads(history.read_text(encoding="utf-8"))
        rc, out, err = _run(["verify", "--min-history-schema", "2"], tmp_path)
        assert rc == 0, out + err

        history.write_text("[]\n", encoding="utf-8")
        rc, out, err = _run(["verify"], tmp_path)
        assert rc == 0, out + err
        rc, out, err = _run(["verify", "--min-history-schema", "2"], tmp_path)
        assert rc == 1, out + err

        stripped = []
        for record in records:
            stripped.append({
                key: value for key, value in record.items()
                if key not in ("history_schema", "prev_hash", "event_hash")
            })
        history.write_text(json.dumps(stripped, indent=2), encoding="utf-8")
        rc, out, err = _run(["verify"], tmp_path)
        assert rc == 0, out + err
        rc, out, err = _run(["verify", "--min-history-schema", "2"], tmp_path)
        assert rc == 1, out + err

        history.unlink()
        rc, out, err = _run(["verify"], tmp_path)
        assert rc == 0, out + err
        rc, out, err = _run(["verify", "--min-history-schema", "2"], tmp_path)
        assert rc == 1, out + err

    def test_anchor_output_states_history_is_not_witnessed(self, tmp_path):
        _path, tree = _write_pcis_tree(tmp_path, _v2_leaf())
        rc, out, err = _run(
            ["verify", "--expect-root", tree["root_hash"]], tmp_path,
        )
        assert rc == 0, out + err
        assert "external anchor" in out
        assert "does not independently witness" in out
        assert "belief-history.json" in out

    def _chained_record(self, tmp_path):
        _write_pcis_tree(tmp_path, _v2_leaf())
        _decay(tmp_path)
        history = tmp_path / "data" / "belief-history.json"
        records = json.loads(history.read_text(encoding="utf-8"))
        return history, records

    def test_malformed_records_fail_even_with_recomputed_chain(self, tmp_path):
        history, records = self._chained_record(tmp_path)
        cases = [
            ("new_value", True),
            ("change_type", "not_a_real_type"),
            ("leaf_id", ""),
            ("timestamp", "yesterday"),
            ("reason", 12),
        ]
        for field, value in cases:
            mutated = json.loads(json.dumps(records))
            mutated[0][field] = value
            mutated[0]["event_hash"] = hash_record(mutated[0])
            history.write_text(json.dumps(mutated, indent=2), encoding="utf-8")
            ok, errors = verify_history(history_file=str(history))
            assert not ok, field
            assert errors, field

        raw = json.dumps(records)
        history.write_text(raw.replace(
            json.dumps(records[0]["new_value"]), "NaN", 1,
        ), encoding="utf-8")
        ok, errors = verify_history(history_file=str(history))
        assert not ok
        assert any("unreadable" in err or "non-finite" in err for err in errors)

        history.write_text(raw.replace(
            json.dumps(records[0]["new_value"]), "Infinity", 1,
        ), encoding="utf-8")
        ok, errors = verify_history(history_file=str(history))
        assert not ok

    def test_min_history_schema_above_max_exits_2(self, tmp_path):
        _write_pcis_tree(tmp_path, _v2_leaf())
        rc, out, err = _run(["verify", "--min-history-schema", "3"], tmp_path)
        assert rc == 2, out + err
        assert "--min-history-schema must be 1 or 2" in out


class TestHistoryPathAndContinuity:
    def test_back_sign_without_base_dir_writes_beside_tree(self, tmp_path, monkeypatch):
        repo_history = os.path.join(ROOT_DIR, "data", "belief-history.json")
        repo_before = None
        if os.path.exists(repo_history):
            with open(repo_history, "rb") as handle:
                repo_before = handle.read()

        path, _tree = _write_pcis_tree(tmp_path, _v2_leaf())
        _decay(tmp_path)
        monkeypatch.delenv("PCIS_BASE_DIR", raising=False)
        result = subprocess.run(
            [
                sys.executable,
                os.path.join(SCRIPTS_DIR, "back_sign_leaves.py"),
                "--tree", str(path),
            ],
            capture_output=True, text=True,
            cwd=ROOT_DIR,
            env={key: value for key, value in os.environ.items() if key != "PCIS_BASE_DIR"},
        )
        assert result.returncode == 0, result.stdout + result.stderr
        beside = tmp_path / "data" / "belief-history.json"
        assert beside.exists()
        records = json.loads(beside.read_text(encoding="utf-8"))
        assert records[-1]["change_type"] == "signed"
        if repo_before is None:
            assert not os.path.exists(repo_history)
        else:
            with open(repo_history, "rb") as handle:
                assert handle.read() == repo_before
        rc, out, err = _run(["verify"], tmp_path)
        assert rc == 0, out + err
        assert "CLEAN" in out

    def test_v1_confidence_tamper_then_decay_stays_tampered(self, tmp_path):
        path, tree = _write_pcis_tree(tmp_path, _v1_leaf(confidence=0.9))
        _decay(tmp_path)
        tree = json.loads(path.read_text(encoding="utf-8"))
        leaf = tree["branches"]["lessons"]["leaves"][0]
        leaf["confidence"] = 0.11
        path.write_text(json.dumps(tree, indent=2), encoding="utf-8")
        rc, out, err = _run(["verify"], tmp_path)
        assert rc == 1, out + err
        assert "TAMPERED" in out

        _decay(tmp_path)
        rc, out, err = _run(["verify"], tmp_path)
        assert rc == 1, out + err
        assert "TAMPERED" in out
        assert "old_value does not continue" in out or "confidence" in out

    def test_v1_confidence_tamper_then_prune_stays_tampered(self, tmp_path):
        path, tree = _write_pcis_tree(tmp_path, _v1_leaf(confidence=0.9))
        _decay(tmp_path)
        tree = json.loads(path.read_text(encoding="utf-8"))
        leaf = tree["branches"]["lessons"]["leaves"][0]
        leaf_id = leaf["id"]
        leaf["confidence"] = 0.11
        path.write_text(json.dumps(tree, indent=2), encoding="utf-8")
        rc, out, err = _run(["prune", "lessons", leaf_id], tmp_path)
        assert rc == 0, out + err
        rc, out, err = _run(["verify"], tmp_path)
        assert rc == 1, out + err
        assert "TAMPERED" in out
        assert "confidence" in out
