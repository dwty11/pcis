"""Schema-2 leaf hashes and external root anchors.

Schema 1 (no ``hash_schema``, or ``hash_schema`` 1) stays on ``hash_leaf``:
branch, timestamp, and content only. Schema 2 binds every field that is
actually present. Bare ``pcis verify`` stays a self-consistency check.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, os.path.join(_ROOT, "core"))
sys.path.insert(0, _ROOT)

import knowledge_tree as kt  # noqa: E402

CLI = [sys.executable, "-m", "pcis.cli"]


def _canonical(payload):
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")


def _v2_leaf(branch, content="a claim", confidence=0.8, created="2026-01-15 12:00:00 UTC",
             leaf_id="leaf-1", source="test", **extra):
    leaf = {
        "id": leaf_id,
        "content": content,
        "source": source,
        "confidence": confidence,
        "created": created,
        "promoted_to": None,
        "hash_schema": 2,
    }
    leaf.update(extra)
    leaf["hash"] = kt.hash_leaf_v2(leaf, branch)
    return leaf


def _seal(tree):
    for name, branch in tree["branches"].items():
        branch["hash"] = kt.compute_branch_hash(branch.get("leaves", []))
    tree["root_hash"] = kt.compute_root_hash(tree)
    return tree


def _tree_with(branch, leaf):
    tree = {
        "version": 1,
        "instance": "test",
        "root_hash": "",
        "branches": {branch: {"hash": "", "leaves": [leaf]}},
    }
    return _seal(tree)


def _run(args, base):
    result = subprocess.run(
        CLI + ["--dir", str(base)] + args,
        capture_output=True, text=True,
    )
    return result.returncode, result.stdout, result.stderr


def _write_tree(base, tree):
    data = base / "data"
    data.mkdir(parents=True, exist_ok=True)
    path = data / "tree.json"
    path.write_text(json.dumps(tree, indent=2), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Schema 1 is unchanged
# ---------------------------------------------------------------------------


def test_hash_leaf_v1_formula_is_unchanged():
    digest = kt.hash_leaf("content", "lessons", "2026-01-01 00:00:00 UTC")
    raw = "lessons:2026-01-01 00:00:00 UTC:content".encode()
    assert digest == hashlib.sha256(raw).hexdigest()


def test_v1_confidence_change_does_not_move_the_hash():
    created = "2026-01-15 12:00:00 UTC"
    leaf = {
        "id": "v1",
        "hash": kt.hash_leaf("claim", "lessons", created),
        "content": "claim",
        "source": "test",
        "confidence": 0.95,
        "created": created,
        "promoted_to": None,
    }
    tree = _tree_with("lessons", leaf)
    before = leaf["hash"]
    leaf["confidence"] = 0.1
    leaf["source"] = "forged"
    leaf["pruned"] = True
    kt.rehash_leaf(leaf, "lessons")
    _seal(tree)
    assert leaf["hash"] == before
    ok, errors = kt.verify_tree_integrity(tree)
    assert ok, errors


def test_shipped_v1_fixtures_still_verify():
    for rel in ("demo/demo_tree.json", "demo/advocate-demo/fixtures/seed_tree.json"):
        with open(os.path.join(_ROOT, rel), encoding="utf-8") as handle:
            tree = json.load(handle)
        ok, errors = kt.verify_tree_integrity(tree)
        assert ok, (rel, errors)
        for branch in tree["branches"].values():
            for leaf in branch["leaves"]:
                assert "hash_schema" not in leaf


def test_new_writes_are_schema_2_and_match_the_canonical_preimage():
    tree = {"version": 1, "root_hash": "", "branches": {}}
    kt.add_knowledge(tree, "lessons", "REST uses plural nouns", source="guide", confidence=0.85)
    leaf = tree["branches"]["lessons"]["leaves"][0]
    assert leaf["hash_schema"] == 2
    assert type(leaf["hash_schema"]) is int
    payload = {k: v for k, v in leaf.items() if k != "hash"}
    payload["branch"] = "lessons"
    expect = hashlib.sha256(b"\x02" + _canonical(payload)).hexdigest()
    assert leaf["hash"] == expect
    assert leaf["hash"] != kt.hash_leaf(leaf["content"], "lessons", leaf["created"])
    _seal(tree)
    ok, errors = kt.verify_tree_integrity(tree)
    assert ok, errors


# ---------------------------------------------------------------------------
# Field binding
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field,new", [
    ("confidence", 0.1),
    ("source", "forged"),
    ("id", "someone-else"),
    ("pruned", True),
    ("promoted_to", "canonical"),
])
def test_tampering_a_bound_field_fails_v2_verify(field, new):
    leaf = _v2_leaf("lessons")
    tree = _tree_with("lessons", leaf)
    assert kt.verify_tree_integrity(tree)[0]
    leaf[field] = new
    _seal(tree)
    ok, errors = kt.verify_tree_integrity(tree)
    assert not ok
    assert any("content-hash mismatch" in err for err in errors)


def test_extra_key_is_rejected():
    leaf = _v2_leaf("lessons")
    tree = _tree_with("lessons", leaf)
    leaf["note"] = "not a leaf field"
    _seal(tree)
    ok, errors = kt.verify_tree_integrity(tree)
    assert not ok
    assert any("unrecognized leaf key" in err for err in errors)


def test_moved_leaf_fails_because_branch_is_bound():
    leaf = _v2_leaf("lessons", content="belongs on lessons")
    tree = {
        "version": 1,
        "root_hash": "",
        "branches": {
            "lessons": {"hash": "", "leaves": []},
            "technical": {"hash": "", "leaves": [leaf]},
        },
    }
    _seal(tree)
    ok, errors = kt.verify_tree_integrity(tree)
    assert not ok
    assert any("content-hash mismatch" in err or "does not match" in err for err in errors)


def test_explicit_branch_field_must_match_location():
    leaf = {
        "id": "leaf-1",
        "content": "claim",
        "source": "test",
        "confidence": 0.8,
        "created": "2026-01-15 12:00:00 UTC",
        "hash_schema": 2,
        "branch": "technical",
    }
    with pytest.raises(ValueError, match="does not match"):
        kt.hash_leaf_v2(leaf, "lessons")


def test_missing_key_and_explicit_null_do_not_hash_alike():
    base = {
        "id": "leaf-1",
        "content": "claim",
        "source": "test",
        "confidence": 0.8,
        "created": "2026-01-15 12:00:00 UTC",
        "hash_schema": 2,
    }
    missing = dict(base)
    explicit = dict(base)
    explicit["promoted_to"] = None
    h_missing = kt.hash_leaf_v2(missing, "lessons")
    h_null = kt.hash_leaf_v2(explicit, "lessons")
    assert h_missing != h_null
    missing["hash"] = h_missing
    explicit["hash"] = h_null
    for leaf in (missing, explicit):
        ok, errors = kt.verify_tree_integrity(_tree_with("lessons", leaf))
        assert ok, errors


def test_hash_schema_rejects_bool_and_float():
    leaf = _v2_leaf("lessons")
    tree = _tree_with("lessons", leaf)
    leaf["hash_schema"] = True
    _seal(tree)
    ok, errors = kt.verify_tree_integrity(tree)
    assert not ok
    assert any("hash_schema" in err for err in errors)

    leaf["hash_schema"] = 2.0
    _seal(tree)
    ok, errors = kt.verify_tree_integrity(tree)
    assert not ok
    assert not any(isinstance(err, Exception) for err in errors)


def test_pruned_must_be_an_exact_bool():
    leaf = _v2_leaf("lessons")
    leaf["pruned"] = 1
    with pytest.raises(ValueError, match="bool"):
        kt.hash_leaf_v2(leaf, "lessons")
    leaf["pruned"] = True
    digest = kt.hash_leaf_v2(leaf, "lessons")
    bare = _v2_leaf("lessons")
    assert digest != bare["hash"]


def test_explicit_null_hash_schema_is_not_schema_1():
    leaf = _v2_leaf("lessons")
    leaf["hash_schema"] = None
    tree = _tree_with("lessons", leaf)
    ok, errors = kt.verify_tree_integrity(tree)
    assert not ok
    assert any("hash_schema" in err for err in errors)


# ---------------------------------------------------------------------------
# Confidence
# ---------------------------------------------------------------------------


def test_confidence_095_and_nearby_value_do_not_collide():
    a = _v2_leaf("lessons", confidence=0.95, leaf_id="a")
    b = _v2_leaf("lessons", confidence=0.9500004, leaf_id="b")
    assert a["hash"] != b["hash"]
    payload = {k: v for k, v in b.items() if k != "hash"}
    payload["branch"] = "lessons"
    encoded = _canonical(payload)
    assert b'"confidence":0.9500004' in encoded
    assert b'"confidence":0.950000,' not in encoded
    assert b'"confidence":0.950000}' not in encoded


@pytest.mark.parametrize("bad", [True, False, float("nan"), float("inf"), float("-inf"), 1.5, -0.1, "0.5"])
def test_confidence_rejects_non_real_and_out_of_range(bad):
    tree = {"version": 1, "root_hash": "", "branches": {}}
    with pytest.raises(ValueError):
        kt.add_knowledge(tree, "lessons", "claim", confidence=bad)


def test_huge_confidence_integer_is_value_error_not_overflow():
    with pytest.raises(ValueError) as raised:
        kt.validate_confidence(10 ** 1000)
    assert not isinstance(raised.value, OverflowError)
    assert isinstance(raised.value.__cause__, OverflowError)


def test_boundary_confidences_are_accepted():
    tree = {"version": 1, "root_hash": "", "branches": {}}
    kt.add_knowledge(tree, "lessons", "zero", confidence=0)
    kt.add_knowledge(tree, "lessons", "one", confidence=1)
    kt.add_knowledge(tree, "technical", "float-one", confidence=1.0)
    _seal(tree)
    ok, errors = kt.verify_tree_integrity(tree)
    assert ok, errors


# ---------------------------------------------------------------------------
# Surrogates and duplicate keys
# ---------------------------------------------------------------------------


def test_lone_surrogate_fails_verification_without_a_traceback():
    leaf = _v2_leaf("lessons")
    leaf["content"] = "bad \ud800 text"
    tree = _tree_with("lessons", leaf)
    ok, errors = kt.verify_tree_integrity(tree)
    assert not ok
    assert any("surrogate" in err.lower() or "canonical" in err.lower() for err in errors)


def test_add_knowledge_rejects_a_lone_surrogate():
    tree = {"version": 1, "root_hash": "", "branches": {}}
    with pytest.raises(ValueError, match="surrogate"):
        kt.add_knowledge(tree, "lessons", "bad \ud800 text")


def test_duplicate_json_keys_are_rejected(tmp_path):
    path = tmp_path / "tree.json"
    path.write_text(
        '{"version": 1, "version": 2, "branches": {}, "root_hash": ""}',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate JSON key"):
        kt.load_json_strict(path)
    base = tmp_path
    (base / "data").mkdir()
    (base / "data" / "tree.json").write_text(path.read_text(), encoding="utf-8")
    rc, out, err = _run(["verify"], base)
    assert rc == 1
    assert "duplicate JSON key" in out
    assert "Traceback" not in err


# ---------------------------------------------------------------------------
# External anchors
# ---------------------------------------------------------------------------


def _anchored_base(tmp_path, content="original"):
    tree = {"version": 1, "root_hash": "", "branches": {}}
    kt.add_knowledge(tree, "lessons", content, source="test", confidence=0.9)
    _seal(tree)
    path = _write_tree(tmp_path, tree)
    return tree, path


def test_bare_verify_is_self_consistency_only(tmp_path):
    _anchored_base(tmp_path)
    rc, out, _err = _run(["verify"], tmp_path)
    assert rc == 0
    assert "CLEAN" in out
    assert "self-consistency" in out


def test_require_anchor_exits_2_without_one(tmp_path):
    _anchored_base(tmp_path)
    rc, out, _err = _run(["verify", "--require-anchor"], tmp_path)
    assert rc == 2
    assert "--require-anchor" in out


def test_healed_rewrite_fails_expect_root_and_checkpoint(tmp_path):
    tree, path = _anchored_base(tmp_path)
    original_root = tree["root_hash"]
    original_bytes = path.read_bytes()
    leaf = tree["branches"]["lessons"]["leaves"][0]
    leaf["content"] = "healed rewrite"
    kt.rehash_leaf(leaf, "lessons")
    _seal(tree)
    path.write_text(json.dumps(tree, indent=2), encoding="utf-8")

    assert kt.verify_tree_integrity(tree)[0]
    ok, errors = kt.verify_tree_integrity(tree, expected_root=original_root)
    assert not ok
    assert any("expected anchor" in err for err in errors)

    rc, out, _err = _run(["verify", "--expect-root", original_root], tmp_path)
    assert rc == 1
    assert "TAMPERED" in out

    checkpoint = {
        "schema": 1,
        "root_hash": original_root,
        "min_hash_schema": 2,
        "tree_sha256": hashlib.sha256(original_bytes).hexdigest(),
    }
    cp = tmp_path / "checkpoint.json"
    cp.write_text(json.dumps(checkpoint), encoding="utf-8")
    rc, out, _err = _run(["verify", "--checkpoint", str(cp)], tmp_path)
    assert rc == 1
    assert "TAMPERED" in out

    # The frozen bytes still match the checkpoint. A same-host file is not
    # what this asserts; it asserts the checkpoint is not rewritten for us.
    path.write_bytes(original_bytes)
    rc, out, _err = _run(["verify", "--checkpoint", str(cp)], tmp_path)
    assert rc == 0, out
    assert "external anchor" in out


def test_save_tree_does_not_write_a_checkpoint(tmp_path):
    tree = {"version": 1, "root_hash": "", "branches": {}}
    kt.add_knowledge(tree, "lessons", "claim", source="test", confidence=0.5)
    dest = tmp_path / "tree.json"
    kt.save_tree(tree, str(dest))
    names = {p.name for p in tmp_path.iterdir()}
    assert "checkpoint.json" not in names
    assert not any("checkpoint" in name for name in names)
    text = open(os.path.join(_ROOT, "core", "knowledge_tree.py"), encoding="utf-8").read()
    # _write_tree must not grow a checkpoint writer. The parser lives elsewhere.
    start = text.index("def _write_tree")
    end = text.index("\n@", start)
    assert "checkpoint" not in text[start:end]


def test_min_hash_schema_rejects_v1_leaves():
    created = "2026-01-15 12:00:00 UTC"
    leaf = {
        "id": "v1",
        "content": "legacy",
        "source": "test",
        "confidence": 0.9,
        "created": created,
        "hash": kt.hash_leaf("legacy", "lessons", created),
    }
    tree = _tree_with("lessons", leaf)
    ok, errors = kt.verify_tree_integrity(tree)
    assert ok, errors
    ok, errors = kt.verify_tree_integrity(tree, min_hash_schema=2)
    assert not ok
    assert any("below minimum 2" in err for err in errors)

    v2 = _tree_with("lessons", _v2_leaf("lessons"))
    ok, errors = kt.verify_tree_integrity(
        v2, expected_root=v2["root_hash"], min_hash_schema=2,
    )
    assert ok, errors


def test_checkpoint_min_hash_schema_rejects_v1_on_the_cli(tmp_path):
    created = "2026-01-15 12:00:00 UTC"
    leaf = {
        "id": "v1",
        "content": "legacy",
        "source": "test",
        "confidence": 0.9,
        "created": created,
        "hash": kt.hash_leaf("legacy", "lessons", created),
    }
    tree = _tree_with("lessons", leaf)
    _write_tree(tmp_path, tree)
    cp = tmp_path / "checkpoint.json"
    cp.write_text(json.dumps({
        "schema": 1,
        "root_hash": tree["root_hash"],
        "min_hash_schema": 2,
    }), encoding="utf-8")
    rc, out, _err = _run(["verify", "--checkpoint", str(cp)], tmp_path)
    assert rc == 1
    assert "below minimum 2" in out


# ---------------------------------------------------------------------------
# Certificate anchor
# ---------------------------------------------------------------------------


def _sign_cert(tree_path, root, pub_dir):
    nacl = pytest.importorskip("nacl")
    import nacl.encoding
    import nacl.signing
    from signing import generate_keypair

    generate_keypair(key_dir=str(pub_dir))
    priv = (pub_dir / "pcis_signing.key").read_text(encoding="utf-8").strip()
    pub = (pub_dir / "pcis_signing.pub").read_text(encoding="utf-8").strip()
    sk = nacl.signing.SigningKey(priv, encoder=nacl.encoding.HexEncoder)
    body = tree_path.read_bytes()
    claim = {
        "schema": "pcis-approved-root/v1",
        "root_hash": root,
        "combined_root_hash": hashlib.sha256(b"combined").hexdigest(),
        "tree_snapshot_sha256": hashlib.sha256(body).hexdigest(),
        "leaf_count": 1,
        "branch_count": 1,
        "synapse_count": 0,
        "chain_index": 1,
        "prev_cert_sha256": None,
    }
    msg = json.dumps(claim, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    cert = {
        "claim": claim,
        "claim_hash": hashlib.sha256(msg).hexdigest(),
        "signature": sk.sign(msg).signature.hex(),
        "public_key": pub,
    }
    return cert


def test_cert_without_a_tree_does_not_pass_claim_only(tmp_path, monkeypatch):
    """No tree file: verify_claim would otherwise return claim-only success."""
    nacl = pytest.importorskip("nacl")
    import nacl.encoding
    import nacl.signing
    keys = tmp_path / "keys"
    keys.mkdir()
    monkeypatch.setenv("PCIS_KEY_DIR", str(keys))
    # A cert signed over nothing still must not verify when the tree is absent.
    from signing import generate_keypair
    generate_keypair(key_dir=str(keys))
    pub = (keys / "pcis_signing.pub").read_text(encoding="utf-8").strip()
    priv = (keys / "pcis_signing.key").read_text(encoding="utf-8").strip()
    sk = nacl.signing.SigningKey(priv, encoder=nacl.encoding.HexEncoder)
    claim = {
        "schema": "pcis-approved-root/v1",
        "root_hash": "ab" * 32,
        "combined_root_hash": "cd" * 32,
        "tree_snapshot_sha256": "ef" * 32,
        "leaf_count": 0,
        "branch_count": 0,
        "synapse_count": 0,
        "chain_index": 1,
        "prev_cert_sha256": None,
    }
    msg = json.dumps(claim, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    cert = {
        "claim": claim,
        "claim_hash": hashlib.sha256(msg).hexdigest(),
        "signature": sk.sign(msg).signature.hex(),
        "public_key": pub,
    }
    cert_path = tmp_path / "approved_root_cert.json"
    cert_path.write_text(json.dumps(cert), encoding="utf-8")

    from pcis.cli import _verify_cert_anchor
    root, errors = _verify_cert_anchor(str(cert_path), str(tmp_path / "missing-tree.json"))
    assert root is None
    assert errors
    assert "claim-only" in errors[0]

    base = tmp_path / "base"
    base.mkdir()
    env = {**os.environ, "PCIS_KEY_DIR": str(keys), "PCIS_BASE_DIR": str(base)}
    result = subprocess.run(
        CLI + ["--dir", str(base), "verify", "--cert", str(cert_path)],
        capture_output=True, text=True, env=env,
    )
    assert result.returncode == 1
    assert "claim-only" in result.stdout
    assert "CLEAN" not in result.stdout


def test_cert_claim_only_detail_is_rejected_even_if_verify_claim_says_ok(tmp_path, monkeypatch):
    keys = tmp_path / "keys"
    keys.mkdir()
    monkeypatch.setenv("PCIS_KEY_DIR", str(keys))
    (keys / "pcis_signing.pub").write_text("ab", encoding="utf-8")
    tree_path = tmp_path / "tree.json"
    tree_path.write_text("{}", encoding="utf-8")
    cert_path = tmp_path / "cert.json"
    cert_path.write_text('{"claim": {"root_hash": "%s"}}' % ("ab" * 32), encoding="utf-8")

    import signing
    monkeypatch.setattr(
        signing, "verify_claim",
        lambda *args, **kwargs: (True, "signature by the PINNED key over the full claim (claim-only; no snapshot given)"),
    )
    from pcis.cli import _verify_cert_anchor
    root, errors = _verify_cert_anchor(str(cert_path), str(tree_path))
    assert root is None
    assert any("claim-only" in err for err in errors)


def test_cert_with_matching_tree_passes_and_checks_the_tree(tmp_path, monkeypatch):
    keys = tmp_path / "keys"
    keys.mkdir()
    monkeypatch.setenv("PCIS_KEY_DIR", str(keys))
    tree, path = _anchored_base(tmp_path)
    cert = _sign_cert(path, tree["root_hash"], keys)
    cert_path = tmp_path / "cert.json"
    cert_path.write_text(json.dumps(cert), encoding="utf-8")
    env = {**os.environ, "PCIS_KEY_DIR": str(keys)}
    result = subprocess.run(
        CLI + ["--dir", str(tmp_path), "verify", "--cert", str(cert_path)],
        capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "external anchor" in result.stdout
    assert "self-consistency check only" not in result.stdout


# ---------------------------------------------------------------------------
# Mutation paths leave a schema-2 tree clean
# ---------------------------------------------------------------------------


def test_v2_soft_prune_rehashes_and_stays_clean():
    leaf = _v2_leaf("lessons")
    tree = _tree_with("lessons", leaf)
    before = leaf["hash"]
    assert kt.prune_leaf(tree, "lessons", leaf["id"])
    assert leaf["pruned"] is True
    assert leaf["hash"] != before
    ok, errors = kt.verify_tree_integrity(tree)
    assert ok, errors


def test_decay_leaves_a_v2_tree_clean(tmp_path):
    from core.belief_decay import apply_decay_to_tree

    created = (datetime.now(timezone.utc) - timedelta(days=400)).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )
    leaf = _v2_leaf("lessons", confidence=0.9, created=created)
    before = leaf["hash"]
    tree = _tree_with("lessons", leaf)
    path = tmp_path / "tree.json"
    path.write_text(json.dumps(tree), encoding="utf-8")
    summary = apply_decay_to_tree(str(path), half_life_days=180, dry_run=False)
    assert summary["updated"] == 1
    loaded = json.loads(path.read_text(encoding="utf-8"))
    changed = loaded["branches"]["lessons"]["leaves"][0]
    assert changed["confidence"] < 0.9
    assert changed["hash"] != before
    assert changed["hash_schema"] == 2
    ok, errors = kt.verify_tree_integrity(loaded)
    assert ok, errors


def test_belief_updater_leaves_a_v2_tree_clean(tmp_path):
    from core.belief_updater import update_from_synapse

    leaf = _v2_leaf("technical", confidence=0.8, leaf_id="leaf-1")
    before = leaf["hash"]
    tree = _tree_with("technical", leaf)
    synapse = {
        "id": "syn-1",
        "from_leaf": "other",
        "to_leaf": "leaf-1",
        "relation": "SUPPORTS",
        "created": "2026-02-01 00:00:00 UTC",
    }
    update_from_synapse(synapse, tree, log_file=str(tmp_path / "log.json"))
    assert tree["branches"]["technical"]["leaves"][0]["confidence"] != 0.8
    assert tree["branches"]["technical"]["leaves"][0]["hash"] != before
    ok, errors = kt.verify_tree_integrity(tree)
    assert ok, errors


def test_action_log_leaves_a_v2_tree_clean(tmp_path, monkeypatch):
    monkeypatch.setenv("PCIS_BASE_DIR", str(tmp_path))
    data = tmp_path / "data"
    data.mkdir()
    leaf = _v2_leaf("lessons", confidence=0.7, leaf_id="belief-1")
    before = leaf["hash"]
    tree = _tree_with("lessons", leaf)
    (data / "tree.json").write_text(json.dumps(tree), encoding="utf-8")

    from action_log import emit_action, record_outcome

    started = emit_action(
        agent_id="gardener",
        tool_name="adversarial_pass",
        belief_id="belief-1",
        journal_path=str(data / "action_log.jsonl"),
    )
    record_outcome(
        action_id=started["event_id"],
        outcome_severity=0.1,
        agent_id="gardener",
        journal_path=str(data / "action_log.jsonl"),
    )
    loaded = json.loads((data / "tree.json").read_text(encoding="utf-8"))
    changed = loaded["branches"]["lessons"]["leaves"][0]
    assert changed["confidence"] == pytest.approx(0.73, abs=1e-6)
    assert changed["hash"] != before
    ok, errors = kt.verify_tree_integrity(loaded)
    assert ok, errors


def test_knowledge_prune_execute_leaves_a_v2_tree_clean(tmp_path, monkeypatch):
    import knowledge_prune as kp

    data = tmp_path / "data"
    data.mkdir()
    path = data / "tree.json"
    leaf = _v2_leaf("lessons", confidence=0.2, leaf_id="stale-1")
    tree = _tree_with("lessons", leaf)
    path.write_text(json.dumps(tree), encoding="utf-8")
    monkeypatch.setattr(kp, "TREE_FILE", str(path))
    monkeypatch.setattr(kt, "TREE_FILE", str(path))
    monkeypatch.setattr(kp, "PRUNE_LOG", str(data / "prune-log.json"))
    kp.cmd_execute(yes=True)
    loaded = json.loads(path.read_text(encoding="utf-8"))
    changed = loaded["branches"]["lessons"]["leaves"][0]
    assert changed["pruned"] is True
    assert changed["hash_schema"] == 2
    ok, errors = kt.verify_tree_integrity(loaded)
    assert ok, errors


def test_author_is_bound_on_multi_agent_writes():
    from core.multi_agent import add_knowledge_as

    tree = {"version": 1, "root_hash": "", "branches": {}}
    add_knowledge_as(tree, "agent-a", "technical", "a fact", "docs", 0.9)
    leaf = tree["branches"]["technical"]["leaves"][0]
    assert leaf["author"] == "agent-a"
    ok, errors = kt.verify_tree_integrity(tree)
    assert ok, errors
    leaf["author"] = "agent-b"
    _seal(tree)
    ok, errors = kt.verify_tree_integrity(tree)
    assert not ok


# ---------------------------------------------------------------------------
# Migration
# ---------------------------------------------------------------------------


def test_migrate_hashes_upgrades_v1_and_is_idempotent(tmp_path):
    created = "2026-01-15 12:00:00 UTC"
    leaf = {
        "id": "v1",
        "content": "legacy claim",
        "source": "test",
        "confidence": 0.6,
        "created": created,
        "promoted_to": None,
        "is_counter": False,
        "hash": kt.hash_leaf("legacy claim", "lessons", created),
    }
    tree = _tree_with("lessons", leaf)
    old_root = tree["root_hash"]
    _write_tree(tmp_path, tree)
    rc, out, err = _run(["migrate-hashes"], tmp_path)
    assert rc == 0, out + err
    assert "Migrated 1" in out
    loaded = json.loads((tmp_path / "data" / "tree.json").read_text(encoding="utf-8"))
    migrated = loaded["branches"]["lessons"]["leaves"][0]
    assert migrated["hash_schema"] == 2
    assert migrated["is_counter"] is False
    assert "is_counter" in migrated
    ok, errors = kt.verify_tree_integrity(loaded, min_hash_schema=2)
    assert ok, errors
    assert loaded["root_hash"] != old_root

    rc, out, err = _run(["migrate-hashes"], tmp_path)
    assert rc == 0, out + err
    assert "Migrated 0" in out
    again = json.loads((tmp_path / "data" / "tree.json").read_text(encoding="utf-8"))
    assert again["root_hash"] == loaded["root_hash"]
    assert again["branches"]["lessons"]["leaves"][0]["hash"] == migrated["hash"]


def test_migrate_refuses_a_tampered_v1_tree_and_leaves_the_file(tmp_path):
    created = "2026-01-15 12:00:00 UTC"
    leaf = {
        "id": "v1",
        "content": "legacy claim",
        "source": "test",
        "confidence": 0.6,
        "created": created,
        "hash": kt.hash_leaf("legacy claim", "lessons", created),
    }
    tree = _tree_with("lessons", leaf)
    path = _write_tree(tmp_path, tree)
    tree["branches"]["lessons"]["leaves"][0]["content"] = "tampered claim"
    path.write_text(json.dumps(tree, indent=2), encoding="utf-8")
    before = path.read_bytes()
    rc, out, err = _run(["migrate-hashes"], tmp_path)
    assert rc != 0
    assert "refusing to migrate" in out
    assert "integrity" in out
    assert path.read_bytes() == before
    assert err == "" or "Traceback" not in err


def test_migrate_refuses_duplicate_json_keys_and_leaves_the_file(tmp_path):
    created = "2026-01-15 12:00:00 UTC"
    leaf = {
        "id": "v1",
        "content": "legacy claim",
        "source": "test",
        "confidence": 0.6,
        "created": created,
        "hash": kt.hash_leaf("legacy claim", "lessons", created),
    }
    tree = _tree_with("lessons", leaf)
    path = _write_tree(tmp_path, tree)
    dumped = path.read_text(encoding="utf-8")
    needle = '"content": "legacy claim"'
    assert needle in dumped
    path.write_text(
        dumped.replace(needle, '"content": "tampered claim", "content": "legacy claim"', 1),
        encoding="utf-8",
    )
    before = path.read_bytes()
    rc, out, err = _run(["migrate-hashes"], tmp_path)
    assert rc != 0
    assert "duplicate JSON key" in out
    assert path.read_bytes() == before
    assert "Traceback" not in err


def test_expect_root_with_min_hash_schema_rejects_a_mixed_tree(tmp_path):
    created = "2026-01-15 12:00:00 UTC"
    v1 = {
        "id": "legacy",
        "content": "old claim",
        "source": "test",
        "confidence": 0.4,
        "created": created,
        "hash": kt.hash_leaf("old claim", "lessons", created),
    }
    v2 = _v2_leaf("technical", content="new claim", leaf_id="fresh")
    tree = {
        "version": 1,
        "root_hash": "",
        "branches": {
            "lessons": {"hash": "", "leaves": [v1]},
            "technical": {"hash": "", "leaves": [v2]},
        },
    }
    _seal(tree)
    _write_tree(tmp_path, tree)
    rc, out, _err = _run(["verify", "--expect-root", tree["root_hash"]], tmp_path)
    assert rc == 0, out
    rc, out, _err = _run(
        ["verify", "--expect-root", tree["root_hash"], "--min-hash-schema", "2"],
        tmp_path,
    )
    assert rc == 1
    assert "below minimum 2" in out


def test_checkpoint_without_min_hash_schema_accepts_v1(tmp_path):
    created = "2026-01-15 12:00:00 UTC"
    leaf = {
        "id": "v1",
        "content": "legacy",
        "source": "test",
        "confidence": 0.9,
        "created": created,
        "hash": kt.hash_leaf("legacy", "lessons", created),
    }
    tree = _tree_with("lessons", leaf)
    _write_tree(tmp_path, tree)
    cp = tmp_path / "checkpoint.json"
    cp.write_text(json.dumps({
        "schema": 1,
        "root_hash": tree["root_hash"],
    }), encoding="utf-8")
    rc, out, _err = _run(["verify", "--checkpoint", str(cp)], tmp_path)
    assert rc == 0, out
    assert "external anchor" in out

    rc, out, _err = _run(
        ["verify", "--checkpoint", str(cp), "--min-hash-schema", "2"],
        tmp_path,
    )
    assert rc == 1
    assert "below minimum 2" in out

    # Checkpoint floor 1 and CLI floor 2: the stricter one is enforced.
    cp.write_text(json.dumps({
        "schema": 1,
        "root_hash": tree["root_hash"],
        "min_hash_schema": 1,
    }), encoding="utf-8")
    rc, out, _err = _run(
        ["verify", "--checkpoint", str(cp), "--min-hash-schema", "2"],
        tmp_path,
    )
    assert rc == 1
    assert "below minimum 2" in out


def _old_v1_tree():
    created = "2020-01-15 12:00:00 UTC"
    content = "legacy claim"
    leaf = {
        "id": "v1",
        "content": content,
        "source": "test",
        "confidence": 0.9,
        "created": created,
        "hash": kt.hash_leaf(content, "lessons", created),
    }
    return _tree_with("lessons", leaf)


def _old_v2_tree():
    created = "2020-01-15 12:00:00 UTC"
    leaf = _v2_leaf("lessons", content="current claim", confidence=0.9, created=created)
    return _tree_with("lessons", leaf)


def test_decay_back_sign_prune_and_updater_do_not_launder(tmp_path):
    """A tampered leaf must stay tampered through every mutation command.

    On a clean tree these commands rehash. On a tree that is already wrong
    that rehash would seal the tamper and make verify report CLEAN.
    """
    from core.belief_decay import apply_decay_to_tree
    from core.belief_updater import update_from_synapse
    sys.path.insert(0, os.path.join(_ROOT, "scripts"))
    from back_sign_leaves import back_sign_tree

    cases = {
        "v1-content": (_old_v1_tree(), "content", "tampered claim"),
        "v2-confidence": (_old_v2_tree(), "confidence", 0.11),
    }
    synapse = {
        "id": "syn-1",
        "from_leaf": "other",
        "to_leaf": "v1",
        "relation": "SUPPORTS",
        "created": "2026-02-01 00:00:00 UTC",
    }

    for name, (tree, field, value) in cases.items():
        leaf = tree["branches"]["lessons"]["leaves"][0]
        if name == "v2-confidence":
            synapse["to_leaf"] = leaf["id"]
        else:
            synapse["to_leaf"] = "v1"
        stored = leaf["hash"]
        leaf[field] = value
        assert kt.verify_tree_integrity(tree)[0] is False

        with pytest.raises(ValueError, match="refusing to modify"):
            kt.prune_leaf(tree, "lessons", leaf["id"])
        assert leaf["hash"] == stored
        assert leaf.get("pruned") is not True
        assert kt.verify_tree_integrity(tree)[0] is False

        with pytest.raises(ValueError, match="refusing to modify"):
            update_from_synapse(synapse, tree, log_file=str(tmp_path / f"{name}.json"))
        assert leaf[field] == value
        assert leaf["hash"] == stored
        assert kt.verify_tree_integrity(tree)[0] is False

        path = _write_tree(tmp_path, tree)
        before = path.read_bytes()
        with pytest.raises(ValueError, match="refusing to modify"):
            apply_decay_to_tree(str(path), half_life_days=180)
        assert path.read_bytes() == before
        rc, out, _err = _run(["decay"], tmp_path)
        assert rc != 0
        assert "refusing to modify" in out
        assert path.read_bytes() == before

        with pytest.raises(ValueError, match="refusing to modify"):
            back_sign_tree(str(path))
        assert path.read_bytes() == before
        assert kt.verify_tree_integrity(json.loads(before))[0] is False


def test_decay_refuses_a_mixed_tampered_tree(tmp_path):
    created = "2020-01-15 12:00:00 UTC"
    v1 = {
        "id": "old",
        "content": "legacy",
        "source": "test",
        "confidence": 0.9,
        "created": created,
        "hash": kt.hash_leaf("legacy", "lessons", created),
    }
    v2 = _v2_leaf("technical", content="fresh", confidence=0.9, created=created, leaf_id="fresh")
    v1["content"] = "tampered legacy"
    v2["confidence"] = 0.11
    tree = {
        "version": 1,
        "root_hash": "",
        "branches": {
            "lessons": {"hash": "", "leaves": [v1]},
            "technical": {"hash": "", "leaves": [v2]},
        },
    }
    _seal(tree)
    # Sealing recomputes branch hashes from the stored (still pre-tamper)
    # leaf hashes, so the leaf mismatches remain.
    path = _write_tree(tmp_path, tree)
    before = path.read_bytes()
    from core.belief_decay import apply_decay_to_tree
    with pytest.raises(ValueError, match="refusing to modify"):
        apply_decay_to_tree(str(path))
    assert path.read_bytes() == before
    assert kt.verify_tree_integrity(json.loads(before))[0] is False


def test_migrate_leaf_hashes_does_not_mutate_a_failed_tree():
    created = "2026-01-15 12:00:00 UTC"
    leaf = {
        "id": "v1",
        "content": "legacy claim",
        "source": "test",
        "confidence": 0.6,
        "created": created,
        "hash": kt.hash_leaf("legacy claim", "lessons", created),
    }
    tree = _tree_with("lessons", leaf)
    tree["branches"]["lessons"]["leaves"][0]["content"] = "tampered claim"
    before = json.dumps(tree, sort_keys=True)
    with pytest.raises(ValueError, match="refusing to migrate"):
        kt.migrate_leaf_hashes(tree)
    assert json.dumps(tree, sort_keys=True) == before


# ---------------------------------------------------------------------------
# Audit bundles
# ---------------------------------------------------------------------------


def test_audit_bundle_verifies_schema_2_and_catches_a_dropped_field(tmp_path, monkeypatch):
    pytest.importorskip("nacl")
    monkeypatch.setenv("PCIS_BASE_DIR", str(tmp_path))
    monkeypatch.setenv("PCIS_KEY_DIR", str(tmp_path / "keys"))
    data = tmp_path / "data"
    data.mkdir()
    tree = {"version": 1, "root_hash": "", "created": kt.now_utc(),
            "last_updated": kt.now_utc(), "branches": {}}
    for branch in kt.DEFAULT_BRANCHES:
        tree["branches"][branch] = {"hash": "", "leaves": []}
    kt.add_knowledge(tree, "technical", "schema two leaf", source="test", confidence=0.85)
    _seal(tree)
    tree_path = data / "tree.json"
    tree_path.write_text(json.dumps(tree), encoding="utf-8")

    from signing import generate_keypair, sign_root
    generate_keypair(key_dir=str(tmp_path / "keys"))
    sign_root()

    from audit import create_bundle, verify_bundle
    bundle = tmp_path / "out.belief.bundle"
    created = create_bundle(
        str(tree_path),
        str(data / "root_signature.json"),
        str(data / "missing-journal.jsonl"),
        str(tmp_path / "keys" / "pcis_signing.pub"),
        str(bundle),
    )
    assert created["ok"], created
    result = verify_bundle(str(bundle), public_key_path=str(tmp_path / "keys" / "pcis_signing.pub"))
    assert result["layers"]["snapshot"]["status"] == "ok", result["layers"]["snapshot"]

    import zipfile
    with zipfile.ZipFile(bundle) as zf:
        lines = zf.read("tree_snapshot.belief.jsonl").decode("utf-8").splitlines()
        other = {name: zf.read(name) for name in zf.namelist()}
    projected = json.loads(lines[0])
    assert projected["hash_schema"] == 2
    assert "created" in projected
    assert "promoted_to" in projected
    projected["confidence"] = 0.1
    lines[0] = json.dumps(projected, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    other["tree_snapshot.belief.jsonl"] = ("\n".join(lines) + "\n").encode("utf-8")
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, blob in other.items():
            zf.writestr(name, blob)
    tampered = verify_bundle(str(bundle), public_key_path=str(tmp_path / "keys" / "pcis_signing.pub"))
    assert tampered["layers"]["snapshot"]["status"] == "fail"


def test_audit_snapshot_duplicate_key_fails_verification(tmp_path, monkeypatch):
    """A repeated confidence key must not verify under last-key-wins."""
    pytest.importorskip("nacl")
    monkeypatch.setenv("PCIS_BASE_DIR", str(tmp_path))
    monkeypatch.setenv("PCIS_KEY_DIR", str(tmp_path / "keys"))
    data = tmp_path / "data"
    data.mkdir()
    tree = {"version": 1, "root_hash": "", "created": kt.now_utc(),
            "last_updated": kt.now_utc(), "branches": {}}
    for branch in kt.DEFAULT_BRANCHES:
        tree["branches"][branch] = {"hash": "", "leaves": []}
    kt.add_knowledge(tree, "technical", "schema two leaf", source="test", confidence=0.85)
    _seal(tree)
    (data / "tree.json").write_text(json.dumps(tree), encoding="utf-8")
    from signing import generate_keypair, sign_root
    generate_keypair(key_dir=str(tmp_path / "keys"))
    sign_root()
    from audit import create_bundle, verify_bundle
    import zipfile
    bundle = tmp_path / "dup.belief.bundle"
    created = create_bundle(
        str(data / "tree.json"),
        str(data / "root_signature.json"),
        str(data / "missing-journal.jsonl"),
        str(tmp_path / "keys" / "pcis_signing.pub"),
        str(bundle),
    )
    assert created["ok"], created
    pub = str(tmp_path / "keys" / "pcis_signing.pub")
    assert verify_bundle(str(bundle), public_key_path=pub)["layers"]["snapshot"]["status"] == "ok"

    with zipfile.ZipFile(bundle) as zf:
        lines = zf.read("tree_snapshot.belief.jsonl").decode("utf-8").splitlines()
        other = {name: zf.read(name) for name in zf.namelist()}
    assert '"confidence":' in lines[0]
    # The second confidence is the original value, so a last-key-wins parse
    # would still recompute the stored hash. Strict parsing must refuse.
    lines[0] = lines[0].replace('"confidence":', '"confidence":0.01,"confidence":', 1)
    other["tree_snapshot.belief.jsonl"] = ("\n".join(lines) + "\n").encode("utf-8")
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, blob in other.items():
            zf.writestr(name, blob)
    result = verify_bundle(str(bundle), public_key_path=pub)
    assert result["overall"] == "fail"
    assert result["layers"]["snapshot"]["status"] == "fail"
    assert "duplicate JSON key" in result["layers"]["snapshot"]["detail"]


def test_audit_signature_duplicate_key_fails_verification(tmp_path, monkeypatch):
    pytest.importorskip("nacl")
    monkeypatch.setenv("PCIS_BASE_DIR", str(tmp_path))
    monkeypatch.setenv("PCIS_KEY_DIR", str(tmp_path / "keys"))
    data = tmp_path / "data"
    data.mkdir()
    tree = {"version": 1, "root_hash": "", "created": kt.now_utc(),
            "last_updated": kt.now_utc(), "branches": {}}
    for branch in kt.DEFAULT_BRANCHES:
        tree["branches"][branch] = {"hash": "", "leaves": []}
    kt.add_knowledge(tree, "technical", "schema two leaf", source="test", confidence=0.85)
    _seal(tree)
    (data / "tree.json").write_text(json.dumps(tree), encoding="utf-8")
    from signing import generate_keypair, sign_root
    generate_keypair(key_dir=str(tmp_path / "keys"))
    sign_root()
    from audit import create_bundle, verify_bundle
    import zipfile
    bundle = tmp_path / "sig.belief.bundle"
    created = create_bundle(
        str(data / "tree.json"),
        str(data / "root_signature.json"),
        str(data / "missing-journal.jsonl"),
        str(tmp_path / "keys" / "pcis_signing.pub"),
        str(bundle),
    )
    assert created["ok"], created
    pub = str(tmp_path / "keys" / "pcis_signing.pub")
    with zipfile.ZipFile(bundle) as zf:
        other = {name: zf.read(name) for name in zf.namelist()}
    sig = other["root_signature.json"].decode("utf-8")
    assert '"root_hash":' in sig
    # Second root_hash is the original, so last-key-wins would still verify.
    other["root_signature.json"] = sig.replace(
        '"root_hash":', '"root_hash": "' + ("ab" * 32) + '", "root_hash":', 1,
    ).encode("utf-8")
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, blob in other.items():
            zf.writestr(name, blob)
    result = verify_bundle(str(bundle), public_key_path=pub)
    assert result["overall"] == "fail"
    assert result["layers"]["signature"]["status"] == "fail"
    assert "duplicate JSON key" in result["layers"]["signature"]["detail"]


def test_audit_still_verifies_a_schema_1_snapshot(tmp_path, monkeypatch):
    pytest.importorskip("nacl")
    monkeypatch.setenv("PCIS_BASE_DIR", str(tmp_path))
    monkeypatch.setenv("PCIS_KEY_DIR", str(tmp_path / "keys"))
    data = tmp_path / "data"
    data.mkdir()
    created = "2026-01-15 12:00:00 UTC"
    content = "legacy leaf"
    leaf = {
        "id": "v1-leaf",
        "content": content,
        "source": "test",
        "confidence": 0.5,
        "created": created,
        "promoted_to": None,
        "hash": kt.hash_leaf(content, "technical", created),
    }
    tree = {
        "version": 1,
        "root_hash": "",
        "branches": {name: {"hash": "", "leaves": []} for name in kt.DEFAULT_BRANCHES},
    }
    tree["branches"]["technical"]["leaves"].append(leaf)
    _seal(tree)
    (data / "tree.json").write_text(json.dumps(tree), encoding="utf-8")
    from signing import generate_keypair, sign_root
    generate_keypair(key_dir=str(tmp_path / "keys"))
    sign_root()
    from audit import create_bundle, verify_bundle
    bundle = tmp_path / "v1.belief.bundle"
    created_bundle = create_bundle(
        str(data / "tree.json"),
        str(data / "root_signature.json"),
        str(data / "no-journal.jsonl"),
        str(tmp_path / "keys" / "pcis_signing.pub"),
        str(bundle),
    )
    assert created_bundle["ok"], created_bundle
    result = verify_bundle(str(bundle), public_key_path=str(tmp_path / "keys" / "pcis_signing.pub"))
    assert result["layers"]["snapshot"]["status"] == "ok", result["layers"]["snapshot"]
