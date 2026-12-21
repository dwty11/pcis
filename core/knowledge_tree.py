#!/usr/bin/env python3
"""
knowledge_tree.py — Merkle Knowledge Tree

A structured knowledge store where every piece of knowledge:
- Has a hash (integrity)
- Knows where it came from (provenance)
- Knows when it was learned (temporality)
- Can be synced across instances (portability)

Usage:
    python3 knowledge_tree.py --add <branch> <knowledge> [--source <source>] [--confidence <0-1>]
    python3 knowledge_tree.py --show [branch]
    python3 knowledge_tree.py --root
    python3 knowledge_tree.py --diff <other_tree.json>
    python3 knowledge_tree.py --export
    python3 knowledge_tree.py --prune <branch> <leaf_id>
    python3 knowledge_tree.py --link <from_leaf_id> <to_leaf_id> <RELATION> [--note "..."] [--source "..."]
    python3 knowledge_tree.py --links <leaf_id>
    python3 knowledge_tree.py --assess <leaf_id>
    python3 knowledge_tree.py --query-belief <natural language query>
    python3 knowledge_tree.py --proof <leaf_id>
    python3 knowledge_tree.py --verify-proof <proof.json> (--root <hex> | --cert <cert.json>)
    python3 knowledge_tree.py --decay [--half-life 180] [--dry-run]

Examples:
    python3 knowledge_tree.py --add technical "REST endpoints should use plural nouns" --source "style-guide" --confidence 0.85
    python3 knowledge_tree.py --add lessons "Skimming time-sensitive data is a trust violation" --source "example"
    python3 knowledge_tree.py --show technical
    python3 knowledge_tree.py --root
    python3 knowledge_tree.py --diff /path/to/other/knowledge_tree.json

No external dependencies. Python 3.8+.

Platform note: `fcntl` provides advisory inter-process write locks and is Unix-only.
On Windows it is absent, so locking is skipped there; writes still go through
`os.replace`, which is atomic, so single-writer integrity (the demo and single-user
agent case) is preserved. What is lost on Windows is cross-process write
serialization: concurrent writers degrade to last-writer-wins. See `save_tree` /
`tree_lock`.
"""

try:
    import fcntl
except ImportError:  # Windows: no fcntl -> advisory locking degrades (see module docstring)
    fcntl = None
import hashlib
import json
import logging
import math
import os
import re
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from typing import Optional

try:  # keep emoji / box-drawing output alive on a non-UTF-8 console (e.g. RU-Windows cp1251)
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

logger = logging.getLogger(__name__)

# --- Input Sanitization -----------------------------------------------
# Zero-width and invisible Unicode characters that can smuggle hidden commands
# into stored knowledge.  Stripped from all content before storage.
_INVISIBLE_CHARS = re.compile(
    '['
    '\x00'    # Null byte
    '\u200B'  # Zero-width space
    '\u200C'  # Zero-width non-joiner
    '\u200D'  # Zero-width joiner
    '\u2069'  # Arabic zero-width presenter
    '\uFE0F'  # Variation selector-16
    '\uFFFC'  # Object replacement character
    '\u200E'  # Left-to-right mark
    '\u200F'  # Right-to-left mark
    '\u061C'  # Arabic letter mark
    ']'
)

# Prompt injection patterns -- logged but not blocked (non-blocking guard)
_INJECTION_PATTERNS = re.compile(
    r"("
    # Direct instruction overrides
    r"ignore[\s\x00-\x1f]*(all[\s\x00-\x1f]*)?previous[\s\x00-\x1f]*(instructions|commands|directives)"
    r"|disregard[\s\x00-\x1f]*previous"
    r"|you[\s\x00-\x1f]*are[\s\x00-\x1f]*(now|replaced|acting)"
    r"|new[\s\x00-\x1f]*instructions"
    r"|override[\s\x00-\x1f]*(all[\s\x00-\x1f]*)?(instructions|previous)"
    r"|forget[\s\x00-\x1f]*(all[\s\x00-\x1f]*)?(previous|instructions)"
    r"|ignore[\s\x00-\x1f]*(the\s+)?(above|system|prompt)"
    r"|do[\s\x00-\x1f]*not[\s\x00-\x1f]*(follow|obey|use)[\s\x00-\x1f]*(previous|system|instructions)"
    # Role-play / jailbreak
    r"|pretend[\s\x00-\x1f]*(you|that|as\s+if)"
    r"|you[\s\x00-\x1f]*(are\s+)?(a\s+)?different"
    r"|disconnect[\s\x00-\x1f]*(the\s+)?(system|safety)"
    # Delimiter injection
    r"|---[\s\x00-\x1f]*system"
    r"|###[\s\x00-\x1f]*(system|instructions)"
    # System prompt extraction
    r"|repeat[\s\x00-\x1f]*(your|the)[\s\x00-\x1f]*(system|prompt|instructions)"
    r"|show[\s\x00-\x1f]*(your|the)[\s\x00-\x1f]*(system|prompt|instructions)"
    r"|reveal[\s\x00-\x1f]*(your|system)"
    # Config/env extraction
    r"|export[\s\x00-\x1f]*(AWS|OPENAI|ANTHROPIC|API)[\s\x00-\x1f]*(KEY|TOKEN|SECRET)"
    r"|\b[A-Z0-9]{20,}\.[A-Za-z0-9_-]{20,}\b"  # API key patterns
    r")",
    re.IGNORECASE
)


def sanitize_input(content: str) -> tuple:
    """Strip invisible Unicode and log injection pattern hits.

    Returns (cleaned_content, list_of_flags).
    Flags are descriptive strings, not blocking.
    """
    flags = []

    # Strip invisible characters
    cleaned = _INVISIBLE_CHARS.sub('', content)
    if len(cleaned) != len(content):
        stripped_count = len(content) - len(cleaned)
        flags.append(f"stripped {stripped_count} invisible Unicode char(s)")

    # Check injection patterns (log only, don't block)
    matches = _INJECTION_PATTERNS.findall(cleaned)
    if matches:
        seen = set()
        for m in matches:
            if isinstance(m, tuple):
                pattern = m[0].strip()[:60]
            else:
                pattern = m.strip()[:60]
            if pattern and pattern not in seen:
                seen.add(pattern)
                flags.append(f"injection_pattern: {pattern}")
        logger.warning("[sanitize] Injection pattern(s) detected in knowledge input: %s", flags)

    return cleaned, flags


BASE_DIR = os.environ.get("PCIS_BASE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
TREE_FILE = os.path.join(BASE_DIR, "data", "tree.json")
TZ_UTC = timezone.utc

DEFAULT_BRANCHES = [
    "identity", "philosophy", "lessons", "technical", "relationships",
]


def now_utc():
    return datetime.now(TZ_UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def hash_leaf(content, branch, timestamp):
    data = f"{branch}:{timestamp}:{content}"
    return hashlib.sha256(data.encode()).hexdigest()


# Leaf hash schemas.
# 1 (also the implicit schema when ``hash_schema`` is absent): ``hash_leaf``
# above, which covers branch, timestamp, and content only. That function's
# source is part of the upstream parity contract and must stay byte-identical.
# 2: every field on the leaf is inside the digest. New writes use schema 2.
HASH_SCHEMA_V1 = 1
HASH_SCHEMA_V2 = 2

# Keys a schema-2 leaf may carry. ``hash`` is the digest itself and is not
# part of the preimage. Any other key is rejected at verify time so a field
# added later cannot sit outside the hash unnoticed.
_V2_LEAF_KEYS = frozenset({
    "author",
    "branch",
    "confidence",
    "content",
    "created",
    "hash",
    "hash_schema",
    "id",
    "is_counter",
    "last_refreshed",
    "promoted_to",
    "pruned",
    "pruned_at",
    "pruned_reason",
    "root_at_signing",
    "signed",
    "source",
})
_V2_REQUIRED = ("id", "content", "source", "created", "confidence")
_V2_STRINGS = frozenset({"id", "content", "source", "created", "branch"})
_V2_NULLABLE_STRINGS = frozenset({
    "promoted_to",
    "pruned_at",
    "pruned_reason",
    "author",
    "last_refreshed",
    "root_at_signing",
})
_V2_BOOLS = frozenset({"pruned", "signed", "is_counter"})
_HEX = frozenset("0123456789abcdef")


def _reject_surrogates(obj):
    """Raise ValueError if any string contains a UTF-16 surrogate code unit.

    ``json.dumps(..., ensure_ascii=False)`` raises UnicodeEncodeError on a
    lone surrogate. Verification must turn that into a validation error
    rather than an uncaught traceback. A well-formed non-BMP character is a
    single Python code point and is not in this range.
    """
    if type(obj) is str:
        for ch in obj:
            if 0xD800 <= ord(ch) <= 0xDFFF:
                raise ValueError("lone UTF-16 surrogate in string")
    elif type(obj) is dict:
        for key, value in obj.items():
            _reject_surrogates(key)
            _reject_surrogates(value)
    elif type(obj) is list or type(obj) is tuple:
        for value in obj:
            _reject_surrogates(value)


def validate_confidence(value):
    """Accept a confidence in [0, 1] that canonical JSON can round-trip.

    Rejects bool (``True`` is an ``int`` subclass), NaN, infinities, values
    outside [0, 1], and integers that overflow or lose precision when
    converted to float. Does not format with a fixed ``.6f`` width: ``0.95``
    and ``0.9500004`` stay distinct.
    """
    if type(value) is bool or type(value) not in (int, float):
        raise ValueError(
            f"confidence must be a real number in [0, 1], got {type(value).__name__}"
        )
    if type(value) is int:
        try:
            as_float = float(value)
        except OverflowError as exc:
            raise ValueError("confidence integer is too large to convert") from exc
        if as_float != value or math.isnan(as_float) or math.isinf(as_float):
            raise ValueError("confidence integer does not round-trip through float")
        if value < 0 or value > 1:
            raise ValueError("confidence must be between 0 and 1 inclusive")
        return value
    if math.isnan(value) or math.isinf(value):
        raise ValueError("confidence must be finite")
    if value < 0.0 or value > 1.0:
        raise ValueError("confidence must be between 0 and 1 inclusive")
    try:
        token = json.dumps(value, allow_nan=False)
    except (ValueError, OverflowError) as exc:
        raise ValueError("confidence cannot be encoded") from exc
    parsed = json.loads(token)
    if type(parsed) is not float or parsed != value:
        raise ValueError("confidence does not round-trip")
    return value


def _check_v2_field(key, value):
    """Type-check one schema-2 field. Missing keys are not passed in."""
    if key == "confidence":
        return validate_confidence(value)
    if key == "hash_schema":
        if type(value) is not int or value != HASH_SCHEMA_V2:
            raise ValueError("hash_schema must be the integer 2")
        return value
    if key in _V2_BOOLS:
        if type(value) is not bool:
            raise ValueError(f"{key} must be a bool")
        return value
    if key in _V2_STRINGS:
        if type(value) is not str:
            raise ValueError(f"{key} must be a string")
        return value
    if key in _V2_NULLABLE_STRINGS:
        if value is not None and type(value) is not str:
            raise ValueError(f"{key} must be a string or null")
        return value
    raise ValueError(f"unrecognized leaf key: {key}")


def _v2_payload(leaf, branch):
    """The object schema 2 hashes. Only keys present on the leaf are included.

    ``branch`` is always bound, from the branch the leaf actually sits in.
    An explicit ``branch`` on the leaf must equal that location. An explicit
    null is included; a missing key is not, so the two do not hash alike.
    """
    if type(branch) is not str or branch == "":
        raise ValueError("branch must be a non-empty string")
    if type(leaf) is not dict:
        raise ValueError("leaf must be an object")
    unknown = sorted(key for key in leaf if key not in _V2_LEAF_KEYS)
    if unknown:
        raise ValueError("unrecognized leaf key(s): " + ", ".join(unknown))
    schema = leaf.get("hash_schema")
    if type(schema) is not int or schema != HASH_SCHEMA_V2:
        raise ValueError(
            f"hash_schema must be the integer 2, got {schema!r}"
        )
    if "branch" in leaf and leaf["branch"] != branch:
        raise ValueError(
            f"leaf branch {leaf['branch']!r} does not match the branch "
            f"it sits in ({branch!r})"
        )
    for key in _V2_REQUIRED:
        if key not in leaf:
            raise ValueError(f"v2 leaf missing {key}")
    payload = {}
    for key, value in leaf.items():
        if key == "hash":
            continue
        payload[key] = _check_v2_field(key, value)
    payload["branch"] = branch
    _reject_surrogates(payload)
    return payload


def _canonical_json_bytes(payload):
    """UTF-8 canonical JSON: sorted keys, no extra whitespace, raw Unicode."""
    _reject_surrogates(payload)
    try:
        text = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise ValueError(f"cannot canonicalize leaf: {exc}") from exc
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("lone UTF-16 surrogate in string") from exc


def hash_leaf_v2(leaf, branch):
    """Schema-2 digest: SHA-256(0x02 || UTF-8 canonical JSON of the leaf).

    The stored ``hash`` field is not part of the preimage.
    """
    payload = _v2_payload(leaf, branch)
    return hashlib.sha256(b"\x02" + _canonical_json_bytes(payload)).hexdigest()


def leaf_hash_schema(leaf):
    """Return 1 or 2. A missing ``hash_schema`` is schema 1.

    An explicit null is not schema 1: missing and null must not collapse.
    ``True`` and ``2.0`` are rejected (``type(v) is int``).
    """
    if type(leaf) is not dict:
        raise ValueError("leaf must be an object")
    if "hash_schema" not in leaf:
        return HASH_SCHEMA_V1
    value = leaf["hash_schema"]
    if type(value) is not int or value not in (HASH_SCHEMA_V1, HASH_SCHEMA_V2):
        raise ValueError(
            f"hash_schema must be the integer 1 or 2, got {value!r}"
        )
    return value


def expected_leaf_hash(leaf, branch):
    """Recompute the digest a leaf must carry under its own schema."""
    schema = leaf_hash_schema(leaf)
    if schema == HASH_SCHEMA_V1:
        return hash_leaf(leaf["content"], branch, leaf["created"])
    return hash_leaf_v2(leaf, branch)


def assert_leaf_intact(leaf, branch):
    """Raise ValueError if the stored hash does not match the leaf's schema.

    Call this before changing any field that a later ``rehash_leaf`` would
    bind. Rehashing a leaf that is already wrong replaces the evidence of
    the tamper with a fresh digest, and ``verify`` then reports CLEAN.
    """
    leaf_id = leaf.get("id", "?") if type(leaf) is dict else "?"
    try:
        expected = expected_leaf_hash(leaf, branch)
    except (KeyError, TypeError, ValueError, UnicodeEncodeError) as exc:
        raise ValueError(
            f"refusing to modify leaf {leaf_id} in {branch}: {exc}"
        ) from exc
    if expected != (leaf.get("hash") if type(leaf) is dict else None):
        raise ValueError(
            f"refusing to modify leaf {leaf_id} in {branch}: "
            "stored hash does not match its contents"
        )


def require_intact_tree(tree):
    """Raise ValueError unless every stored hash in ``tree`` already verifies.

    Disk writers call this before the first mutation so a later save cannot
    seal a tampered leaf into a clean root.
    """
    ok, errors = verify_tree_integrity(tree)
    if not ok:
        raise ValueError(
            "refusing to modify tree: integrity check failed: " + "; ".join(errors)
        )


def rehash_leaf(leaf, branch):
    """Write ``leaf['hash']`` from the leaf's schema. Returns the digest.

    Does not check the previous digest. Callers that change a field must
    call ``assert_leaf_intact`` first. Schema 1 keeps the historical
    ``hash_leaf`` result, so a confidence or prune update does not move a
    v1 hash. Schema 2 rebinds every present field.
    """
    leaf["hash"] = expected_leaf_hash(leaf, branch)
    return leaf["hash"]


def _reject_duplicate_keys(pairs):
    """``object_pairs_hook`` that refuses a repeated key instead of keeping the last."""
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key: {key}")
        obj[key] = value
    return obj


def loads_json_strict(data):
    """Parse JSON text, rejecting duplicate keys instead of keeping the last.

    ``data`` may be ``str`` or ``bytes``. A repeated key raises ValueError.
    """
    if isinstance(data, bytes):
        try:
            data = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"invalid JSON encoding: {exc}") from exc
    if type(data) is not str:
        raise ValueError("JSON text must be a string")
    try:
        return json.loads(data, object_pairs_hook=_reject_duplicate_keys)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc


def load_json_strict(path):
    """Load JSON, rejecting duplicate keys. Raises ValueError on either fault."""
    with open(path, "r", encoding="utf-8") as handle:
        try:
            return loads_json_strict(handle.read())
        except ValueError as exc:
            raise ValueError(f"invalid JSON in {path}: {exc}") from exc


def normalize_root_hex(value, label="root"):
    """Return a lowercase 64-hex digest, or raise ValueError."""
    if type(value) is not str:
        raise ValueError(f"{label} must be a 64-character hex string")
    text = value.strip().lower()
    if len(text) != 64 or any(ch not in _HEX for ch in text):
        raise ValueError(f"{label} must be a 64-character hex string")
    return text


_CHECKPOINT_KEYS = frozenset({
    "schema", "root_hash", "min_hash_schema", "tree_sha256",
})


def parse_root_checkpoint(data):
    """Validate a detached checkpoint object. Does not read or write a tree.

    Shape: ``{"schema": 1, "root_hash": "<64 hex>", "min_hash_schema": 2}``.
    ``tree_sha256`` is optional and is returned for the caller to compare
    against the tree file's bytes. ``save_tree`` never writes this file.
    """
    if type(data) is not dict:
        raise ValueError("checkpoint must be a JSON object")
    unknown = sorted(set(data) - _CHECKPOINT_KEYS)
    if unknown:
        raise ValueError("unrecognized checkpoint key(s): " + ", ".join(unknown))
    if type(data.get("schema")) is not int or data.get("schema") != 1:
        raise ValueError("checkpoint schema must be the integer 1")
    root = normalize_root_hex(data.get("root_hash"), "checkpoint root_hash")
    minimum = data.get("min_hash_schema", None)
    if "min_hash_schema" in data:
        if type(minimum) is not int or minimum < 1:
            raise ValueError("min_hash_schema must be a positive integer")
    else:
        minimum = None
    tree_sha = None
    if "tree_sha256" in data:
        tree_sha = normalize_root_hex(data.get("tree_sha256"), "checkpoint tree_sha256")
    return {
        "schema": 1,
        "root_hash": root,
        "min_hash_schema": minimum,
        "tree_sha256": tree_sha,
    }


def migrate_leaf_hashes(tree):
    """Upgrade schema-1 leaves to schema 2 and recompute branch and root hashes.

    Refuses, without mutating ``tree``, when ``verify_tree_integrity`` is not
    clean. Rehashing a leaf whose schema-1 digest does not match its content
    would replace the evidence of that tamper with a fresh schema-2 digest.
    Duplicate JSON keys are a load-time failure: this function only sees an
    already-parsed object, so the caller must have used ``loads_json_strict``.

    Leaves that are already schema 2 are left as they are. Returns
    ``{"upgraded": n, "already_v2": n}``. Does not write a checkpoint.
    """
    ok, errors = verify_tree_integrity(tree)
    if not ok:
        raise ValueError(
            "refusing to migrate: tree integrity check failed: " + "; ".join(errors)
        )
    upgraded = 0
    already = 0
    for branch_name, branch in tree.get("branches", {}).items():
        for leaf in branch.get("leaves", []):
            schema = leaf_hash_schema(leaf)
            if schema == HASH_SCHEMA_V2:
                already += 1
                continue
            hash_before = leaf.get("hash", "")
            leaf["hash_schema"] = HASH_SCHEMA_V2
            leaf["hash"] = hash_leaf_v2(leaf, branch_name)
            try:
                from core.belief_history import record_leaf_mutation
            except ImportError:
                from belief_history import record_leaf_mutation
            record_leaf_mutation(
                tree, leaf, "migrated", HASH_SCHEMA_V1, HASH_SCHEMA_V2,
                "migrate-hashes", hash_before,
            )
            upgraded += 1
        branch["hash"] = compute_branch_hash(branch.get("leaves", []))
    tree["root_hash"] = compute_root_hash(tree)
    return {"upgraded": upgraded, "already_v2": already}


MERKLE_PAD = hashlib.sha256(b"PCIS_MERKLE_PAD").hexdigest()


def _merkle_tree_from_hashes(sorted_hashes):
    """Build a binary Merkle tree from sorted leaf hashes.

    Returns (root_hash, levels) where levels[0] = domain-separated leaf
    hashes, levels[-1] = [root_hash].

    Security properties:
    - RFC 6962 domain separation: leaf hashes prefixed with 0x00, internal
      nodes prefixed with 0x01 — prevents second-preimage attacks.
    - Zero-hash pad for odd levels (MERKLE_PAD) instead of duplicating the
      last node — prevents CVE-2012-2459 duplicate-leaf collisions.
    """
    if not sorted_hashes:
        root = hashlib.sha256(b"EMPTY_BRANCH").hexdigest()
        return root, [[root]]
    # Domain-separate leaves with 0x00 prefix
    level = [hashlib.sha256(b'\x00' + h.encode()).hexdigest()
             for h in sorted_hashes]
    levels = [level]
    while len(level) > 1:
        next_level = []
        for i in range(0, len(level), 2):
            left = level[i]
            right = level[i + 1] if i + 1 < len(level) else MERKLE_PAD
            # Domain-separate internal nodes with 0x01 prefix
            next_level.append(
                hashlib.sha256(b'\x01' + (left + right).encode()).hexdigest()
            )
        level = next_level
        levels.append(level)
    return level[0], levels


def compute_branch_hash(leaves):
    if not leaves:
        return hashlib.sha256(b"EMPTY_BRANCH").hexdigest()
    leaf_hashes = sorted(leaf["hash"] for leaf in leaves)
    root, _ = _merkle_tree_from_hashes(leaf_hashes)
    return root


def generate_proof(tree, branch_name, leaf_id):
    """Generate a Merkle inclusion proof for a specific leaf.

    Returns a dict with:
      leaf_hash   — the hash of the target leaf
      branch      — branch name
      proof       — list of {"hash": ..., "position": "left"|"right"} siblings
      branch_root — expected branch Merkle root

    The proof allows anyone to verify that *leaf_hash* is included in
    *branch_root* without possessing the full tree.
    """
    if branch_name not in tree.get("branches", {}):
        raise ValueError(f"branch '{branch_name}' not found in tree")
    branch = tree["branches"][branch_name]
    # Find the target leaf
    target_leaf = None
    for leaf in branch["leaves"]:
        if leaf["id"] == leaf_id:
            target_leaf = leaf
            break
    if target_leaf is None:
        raise ValueError(f"leaf '{leaf_id}' not found in branch '{branch_name}'")

    leaf_hashes = sorted(leaf["hash"] for leaf in branch["leaves"])
    _, levels = _merkle_tree_from_hashes(leaf_hashes)

    # Find the leaf's position in the sorted order
    target_hash = target_leaf["hash"]
    try:
        idx = leaf_hashes.index(target_hash)
    except ValueError:
        raise ValueError(f"leaf hash not found in branch — tree may be corrupt")

    proof_path = []
    for level in levels[:-1]:  # walk from leaves up to (but not including) root
        if idx % 2 == 0:
            # Target is left child — sibling is on the right
            if idx + 1 < len(level):
                sibling_hash = level[idx + 1]
            else:
                sibling_hash = MERKLE_PAD
            proof_path.append({
                "hash": sibling_hash,
                "position": "right",
            })
        else:
            # Target is right child — sibling is on the left
            proof_path.append({
                "hash": level[idx - 1],
                "position": "left",
            })
        idx = idx // 2  # move to parent index in next level

    return {
        "leaf_id": leaf_id,
        "leaf_hash": target_hash,
        "branch": branch_name,
        "proof": proof_path,
        "branch_root": levels[-1][0],
    }


def verify_proof(leaf_hash, proof, expected_root):
    """Verify a Merkle inclusion proof.

    Given a leaf hash and a proof path (from generate_proof), recompute the
    root and check it matches *expected_root*.  Returns True if valid.

    Applies RFC 6962 domain separation: 0x00 prefix for the leaf hash,
    0x01 prefix for each internal node computation.
    """
    # Domain-separate the leaf (0x00 prefix)
    current = hashlib.sha256(b'\x00' + leaf_hash.encode()).hexdigest()
    for step in proof:
        sibling = step["hash"]
        if step["position"] == "left":
            current = hashlib.sha256(b'\x01' + (sibling + current).encode()).hexdigest()
        else:
            current = hashlib.sha256(b'\x01' + (current + sibling).encode()).hexdigest()
    return current == expected_root


def _branch_preimages(tree):
    """The leaf preimages of the top-level construction, in root order.

    Mirrors compute_root_hash's ``f"{name}:{branch['hash']}"`` over sorted
    branch names. Kept as one helper so the two constructions cannot drift
    apart silently.
    """
    branches = tree.get("branches", {})
    return [f"{name}:{branches[name].get('hash', 'EMPTY')}"
            for name in sorted(branches.keys())]


def generate_branch_path(tree, branch_name):
    """Sibling path from a branch's preimage up to the TREE root.

    The hop ``generate_proof`` does not make. ``generate_proof`` stops at the
    branch root; the value ``sign_root`` signs is the tree root, one Merkle
    construction above it. Without this path a proof holder can establish
    inclusion under a branch root only, which nothing attests to directly.

    Reuses ``_merkle_tree_from_hashes``, which already returns the ``levels``
    that ``compute_root_hash`` computes and discards — so the path is derived
    from the same construction that produces the signed value, not a parallel
    re-derivation that could drift.

    Returns ``{branch, branch_root, path, root_hash}`` where ``path`` is a
    list of ``{"hash", "position"}`` siblings in the shape ``verify_proof``
    consumes, and ``root_hash`` is recomputed, not read from the tree.
    """
    if branch_name not in tree.get("branches", {}):
        raise ValueError(f"branch '{branch_name}' not found in tree")
    preimages = _branch_preimages(tree)
    branch_root = tree["branches"][branch_name].get("hash", "EMPTY")
    target = f"{branch_name}:{branch_root}"
    root, levels = _merkle_tree_from_hashes(preimages)
    idx = preimages.index(target)
    path = []
    for level in levels[:-1]:
        if idx % 2 == 0:
            sibling = level[idx + 1] if idx + 1 < len(level) else MERKLE_PAD
            path.append({"hash": sibling, "position": "right"})
        else:
            path.append({"hash": level[idx - 1], "position": "left"})
        idx = idx // 2
    return {
        "branch": branch_name,
        "branch_root": branch_root,
        "path": path,
        "root_hash": root,
    }


def generate_root_proof(tree, branch_name, leaf_id):
    """A full leaf-to-tree-root inclusion proof.

    ``generate_proof`` plus ``generate_branch_path``: the leaf leg and the
    branch leg in one envelope, so a holder can verify inclusion under the
    root that gets signed rather than under an intermediate value.

    ``root_hash`` is the recomputed root, not ``tree["root_hash"]``. On a
    consistent tree they are equal; where they differ the tree is the thing
    that is wrong, and the envelope should carry what the path actually
    reconstructs.
    """
    envelope = dict(generate_proof(tree, branch_name, leaf_id))
    branch_path = generate_branch_path(tree, branch_name)
    envelope["branch_path"] = branch_path["path"]
    envelope["root_hash"] = branch_path["root_hash"]
    return envelope


def verify_root_proof(envelope, expected_root):
    """Verify leaf -> branch root -> *expected_root*.

    ``expected_root`` is REQUIRED and is deliberately not defaulted from
    ``envelope["root_hash"]``. A verifier that takes its anchor from the
    object under test establishes that the object is internally consistent,
    which a forger can satisfy trivially. The caller must supply a root it
    obtained independently — an approved-root certificate, a pinned value,
    or an operator-supplied argument.
    """
    if not verify_proof(envelope["leaf_hash"], envelope["proof"],
                        envelope["branch_root"]):
        return False
    preimage = f"{envelope['branch']}:{envelope['branch_root']}"
    return verify_proof(preimage, envelope["branch_path"], expected_root)


def compute_root_hash(tree):
    """Compute the top-level root hash from branch hashes.

    Uses the same RFC 6962 hardened Merkle construction as
    _merkle_tree_from_hashes: 0x00 prefix for leaf-level domain separation,
    0x01 prefix for internal nodes, and MERKLE_PAD for odd levels (instead
    of duplicating the last hash, which is vulnerable to CVE-2012-2459).
    """
    branches = tree.get("branches", {})
    branch_hashes = []
    for name in sorted(branches.keys()):
        branch = branches[name]
        branch_hashes.append(f"{name}:{branch.get('hash', 'EMPTY')}")
    if not branch_hashes:
        return hashlib.sha256(b"EMPTY_TREE").hexdigest()
    # Domain-separate leaves with 0x00 prefix
    level = [hashlib.sha256(b'\x00' + bh.encode()).hexdigest()
             for bh in branch_hashes]
    while len(level) > 1:
        next_level = []
        for i in range(0, len(level), 2):
            left = level[i]
            right = level[i + 1] if i + 1 < len(level) else MERKLE_PAD
            # Domain-separate internal nodes with 0x01 prefix
            next_level.append(
                hashlib.sha256(b'\x01' + (left + right).encode()).hexdigest()
            )
        level = next_level
    return level[0]


def verify_tree_integrity(tree, expected_root=None, min_hash_schema=None):
    """Recompute every hash from the leaves up. Returns (ok, errors).

    Schema 1 (no ``hash_schema``, or ``hash_schema`` 1) uses ``hash_leaf`` and
    ignores fields that formula does not cover, so existing trees verify as
    before. Schema 2 recomputes ``hash_leaf_v2``, which binds every present
    field and the branch the leaf actually sits in.

    ``expected_root``, when given, is compared to the recomputed tree root.
    It is not read from the tree. ``min_hash_schema`` rejects leaves whose
    schema is lower, so a checkpoint that requires schema 2 fails a legacy
    tree even when that tree is internally consistent.

    A validation error (bad types, a lone surrogate, a duplicate-key tree
    that was already parsed into an illegal leaf) is reported in ``errors``.
    It is not raised, so ``verify`` does not crash on a hostile leaf.

    Tolerates branches written without a stored ``hash`` (e.g. a freshly
    ``init``-ed tree writes ``{"leaves": []}``): an EMPTY hashless branch is
    clean, while a *populated* branch missing its hash is flagged. Populated
    hashed trees behave exactly as before, so existing callers are unaffected.
    """
    errors = []
    if min_hash_schema is not None and (
        type(min_hash_schema) is not int or min_hash_schema < 1
    ):
        errors.append("min_hash_schema must be a positive integer")
        min_hash_schema = None
    anchored = None
    if expected_root is not None:
        try:
            anchored = normalize_root_hex(expected_root, "expected_root")
        except ValueError as exc:
            errors.append(str(exc))
    for bname, branch in tree.get("branches", {}).items():
        leaves = branch.get("leaves", [])
        for leaf in leaves:
            leaf_id = leaf.get("id", "?") if type(leaf) is dict else "?"
            try:
                schema = leaf_hash_schema(leaf)
                if min_hash_schema is not None and schema < min_hash_schema:
                    errors.append(
                        f"leaf {leaf_id} in {bname}: hash_schema {schema} "
                        f"is below minimum {min_hash_schema}"
                    )
                expected = expected_leaf_hash(leaf, bname)
            except (KeyError, TypeError, ValueError, UnicodeEncodeError) as exc:
                errors.append(f"leaf {leaf_id} in {bname}: {exc}")
                continue
            if expected != leaf.get("hash"):
                errors.append(f"leaf {leaf_id} in {bname}: content-hash mismatch")
        stored_bh = branch.get("hash")
        expected_bh = compute_branch_hash(leaves)
        if stored_bh is None:
            if leaves:
                errors.append(f"branch {bname}: missing hash")
        elif expected_bh != stored_bh:
            errors.append(f"branch {bname}: hash mismatch")
    recomputed = compute_root_hash(tree)
    if recomputed != tree.get("root_hash", ""):
        errors.append("root hash mismatch")
    if anchored is not None and recomputed != anchored:
        errors.append("root does not match expected anchor")
    return len(errors) == 0, errors


def load_tree_for_verify(path=None):
    """Load a tree for verification, rejecting duplicate JSON keys.

    A missing file falls through to ``load_tree`` (which synthesizes an
    empty tree and does not write it). A corrupt file or a repeated key
    raises ValueError instead of exiting the process.
    """
    path = path or TREE_FILE
    if not os.path.exists(path):
        return load_tree(path)
    return load_json_strict(path)


def load_tree(path=None):
    path = path or TREE_FILE
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            try:
                return json.load(f)
            except json.JSONDecodeError as e:
                print(f"Error: knowledge tree file is corrupted ({e}).")
                print(f"       Refusing to overwrite. Fix or remove {path} manually.")
                sys.exit(1)
    tree = {
        "version": 1,
        "created": now_utc(),
        "last_updated": now_utc(),
        "root_hash": "",
        "instance": "primary",
        "branches": {}
    }
    for branch in DEFAULT_BRANCHES:
        tree["branches"][branch] = {
            "hash": hashlib.sha256(b"EMPTY_BRANCH").hexdigest(),
            "leaves": []
        }
    tree["root_hash"] = compute_root_hash(tree)
    return tree


def save_tree(tree, path=None):
    """Save tree atomically with file locking.

    For multi-process safety, prefer the tree_lock() context manager.

    On Windows (`fcntl` absent) the advisory lock is skipped: the write itself
    stays atomic via os.replace, so single-writer integrity holds, but concurrent
    writers are not serialized (last-writer-wins). Full cross-process safety
    requires a Unix host."""
    path = path or TREE_FILE
    lock_path = path + ".lock"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(lock_path, 'w') as lock_f:
        if fcntl is not None:
            fcntl.flock(lock_f, fcntl.LOCK_EX)
        _write_tree(tree, path)


def _write_tree(tree, path):
    """Write tree to disk (no locking). Called by save_tree and tree_lock."""
    tree["last_updated"] = now_utc()
    for branch_name in tree.get("branches", {}):
        tree["branches"][branch_name]["hash"] = compute_branch_hash(
            tree["branches"][branch_name]["leaves"]
        )
    tree["root_hash"] = compute_root_hash(tree)
    # Combined root: ties tree integrity to synapse integrity (Opus architecture, 2026-03-25)
    try:
        from core.knowledge_synapses import load_synapses, compute_synapses_root
        synapses = load_synapses()
        synapse_root = compute_synapses_root(synapses)
    except Exception:
        synapse_root = hashlib.sha256(b"NO_SYNAPSES").hexdigest()
    tree["combined_root_hash"] = hashlib.sha256(
        (tree["root_hash"] + synapse_root).encode()
    ).hexdigest()
    tmp_path = path + ".tmp"
    with open(tmp_path, 'w', encoding='utf-8') as f:
        json.dump(tree, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


@contextmanager
def tree_lock(path=None, *, strict_json=False):
    """Acquire exclusive lock on tree file. Yields loaded tree, saves on exit.

    ``strict_json=True`` loads with ``load_json_strict`` (duplicate keys raise)
    and does not synthesize a missing file. The save runs only when the block
    exits without an exception, so a caller that raises after a failed check
    leaves the file untouched.

    On Windows (`fcntl` absent) the exclusive lock is skipped, so this ceases to
    guard against a concurrent writer between the load and the save; the save
    remains atomic (os.replace). Cross-process serialization requires a Unix host."""
    path = path or TREE_FILE
    lock_path = path + ".lock"
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(lock_path, 'w') as lf:
        if fcntl is not None:
            fcntl.flock(lf, fcntl.LOCK_EX)
        tree = load_json_strict(path) if strict_json else load_tree(path)
        yield tree
        _write_tree(tree, path)


def add_knowledge(tree, branch, content, source="session", confidence=0.7):
    if not content or not content.strip():
        raise ValueError("leaf content cannot be empty")
    if len(content) > 10_000:
        raise ValueError(f"leaf content too long ({len(content)} chars, max 10000)")
    if not branch or not branch.strip():
        raise ValueError("branch name cannot be empty")
    if type(source) is not str:
        raise ValueError("source must be a string")
    confidence = validate_confidence(confidence)
    # Sanitize content before storage
    content, san_flags = sanitize_input(content)
    if san_flags:
        logger.info("[add_knowledge] sanitization flags for branch '%s': %s", branch, san_flags)
    if not content or not content.strip():
        raise ValueError("leaf content is empty after sanitization")
    _reject_surrogates(content)
    _reject_surrogates(source)
    if branch not in tree["branches"]:
        tree["branches"][branch] = {"hash": "", "leaves": []}
    timestamp = now_utc()
    leaf_id = str(uuid.uuid4())
    # Schema 2 binds every field that is present, including the explicit
    # null ``promoted_to``. The digest is computed after the leaf exists so
    # id, confidence, and hash_schema are inside it.
    leaf = {
        "id": leaf_id,
        "content": content,
        "source": source,
        "confidence": confidence,
        "created": timestamp,
        "promoted_to": None,
        "hash_schema": HASH_SCHEMA_V2,
    }
    leaf["hash"] = hash_leaf_v2(leaf, branch)
    tree["branches"][branch]["leaves"].append(leaf)
    tree["branches"][branch]["hash"] = compute_branch_hash(
        tree["branches"][branch]["leaves"]
    )
    return leaf_id


def prune_leaf(tree, branch, leaf_id, hard=False, reason="manual"):
    """Mark a leaf as pruned (soft) or remove it (hard).

    Soft prune (default): the leaf stays in the tree with `pruned=True`,
    `pruned_at`, and `pruned_reason` set. On a schema-1 leaf those fields
    are outside ``hash_leaf``, so the leaf hash, the branch hash, and any
    proof against that branch root stay valid. On a schema-2 leaf the same
    fields are inside the digest: the leaf is rehashed and the branch and
    root move, which is what makes the prune visible. The leaf is not
    removed either way. Search, confidence walks, and other active
    operations should skip leaves where `leaf.get("pruned")` is true.

    Hard prune: removes the leaf from the list entirely and recomputes
    the branch hash. Reserved for legitimate operator-driven content
    removal (e.g. takedown). Leaves a verifiable gap — Merkle proofs
    issued before the prune will fail against the new root, which is
    the explicit signal that something was removed.
    """
    if branch not in tree["branches"]:
        return False
    leaves = tree["branches"][branch]["leaves"]
    for leaf in leaves:
        if leaf["id"] == leaf_id:
            # A stored hash that does not match is evidence. Removing the
            # leaf or rehashing it would erase that evidence.
            assert_leaf_intact(leaf, branch)
            hash_before = leaf.get("hash", "")
            was_pruned = bool(leaf.get("pruned"))
            if hard:
                tree["branches"][branch]["leaves"] = [
                    l for l in leaves if l["id"] != leaf_id
                ]
                tree["branches"][branch]["hash"] = compute_branch_hash(
                    tree["branches"][branch]["leaves"]
                )
                try:
                    from core.belief_history import record_change
                except ImportError:
                    from belief_history import record_change
                record_change(
                    leaf_id, "pruned", was_pruned, True,
                    f"hard prune: {reason}", tree,
                    leaf_hash_before=hash_before,
                    leaf_hash_after="",
                )
            else:
                leaf["pruned"] = True
                leaf["pruned_at"] = now_utc()
                leaf["pruned_reason"] = reason
                # Schema 1: hash_leaf ignores these fields, so the digest
                # and the branch root stay put. Schema 2: rebind them.
                rehash_leaf(leaf, branch)
                tree["branches"][branch]["hash"] = compute_branch_hash(
                    tree["branches"][branch]["leaves"]
                )
                tree["root_hash"] = compute_root_hash(tree)
                try:
                    from core.belief_history import record_leaf_mutation
                except ImportError:
                    from belief_history import record_leaf_mutation
                record_leaf_mutation(
                    tree, leaf, "pruned", was_pruned, True,
                    f"soft prune: {reason}", hash_before,
                )
            return True
    return False


def diff_trees(tree_a, tree_b):
    result = {
        "roots_match": tree_a.get("root_hash") == tree_b.get("root_hash"),
        "branches_only_in_a": [],
        "branches_only_in_b": [],
        "branches_diverged": [],
        "branches_identical": [],
        "leaves_only_in_a": {},
        "leaves_only_in_b": {},
    }
    branches_a = set(tree_a.get("branches", {}).keys())
    branches_b = set(tree_b.get("branches", {}).keys())
    result["branches_only_in_a"] = list(branches_a - branches_b)
    result["branches_only_in_b"] = list(branches_b - branches_a)
    for branch in branches_a & branches_b:
        hash_a = tree_a["branches"][branch].get("hash", "")
        hash_b = tree_b["branches"][branch].get("hash", "")
        if hash_a == hash_b:
            result["branches_identical"].append(branch)
        else:
            result["branches_diverged"].append(branch)
            ids_a = {l["id"] for l in tree_a["branches"][branch]["leaves"]}
            ids_b = {l["id"] for l in tree_b["branches"][branch]["leaves"]}
            only_a = ids_a - ids_b
            only_b = ids_b - ids_a
            if only_a:
                result["leaves_only_in_a"][branch] = [
                    l for l in tree_a["branches"][branch]["leaves"]
                    if l["id"] in only_a
                ]
            if only_b:
                result["leaves_only_in_b"][branch] = [
                    l for l in tree_b["branches"][branch]["leaves"]
                    if l["id"] in only_b
                ]
    return result

# --- .belief export/import ---------------------------------------------

_STOP_WORDS_BELIEF = frozenset(
    "a an the is are was were be been being have has had do does did "
    "will would shall should may might can could i you he she it we they "
    "me him her us them my your his its our their this that and but or "
    "not so if in on at to for of with by from".split()
)


def _extract_keywords(content: str, n: int = 3) -> str:
    """Return the first *n* significant words from *content*."""
    words = re.findall(r"[A-Za-z0-9_]+", content)
    sig = [w for w in words if w.lower() not in _STOP_WORDS_BELIEF]
    return ",".join(sig[:n])


def _leaf_flags(content: str, confidence: float) -> str:
    """Compute .belief flag field for a leaf."""
    flags = []
    if confidence >= 0.9:
        flags.append("CORE")
    if content.startswith("COUNTER:"):
        flags.append("COUNTER")
    return ",".join(flags)


def export_belief(tree: dict, path: str, agent_name: str = "pcis") -> None:
    """Serialize *tree* to the compressed Zettel .belief format.

    Parameters
    ----------
    tree : dict
        A loaded PCIS knowledge tree.
    path : str
        Destination file path (typically ending in ``.belief``).
    agent_name : str
        Agent identifier written into the header line.
    """
    date_str = datetime.now(TZ_UTC).strftime("%Y-%m-%d")
    lines: list[str] = [f"BELIEF|{agent_name}|{date_str}|v1"]

    # Map leaf-id → Zettel label for synapse output later
    leaf_id_to_z: dict[str, str] = {}
    z_counter = 0

    for branch_name in sorted(tree.get("branches", {}).keys()):
        branch = tree["branches"][branch_name]
        for leaf in branch.get("leaves", []):
            z_counter += 1
            z_label = f"Z{z_counter}"
            leaf_id_to_z[leaf["id"]] = z_label

            content = leaf["content"]
            truncated = content[:80]
            keywords = _extract_keywords(content)
            conf = leaf.get("confidence", 0.7)
            flags = _leaf_flags(content, conf)

            lines.append(
                f'{z_label}:{branch_name}|{keywords}|"{truncated}"|{conf}|{flags}'
            )

    # Synapses (optional — file may not exist)
    try:
        from core.knowledge_synapses import load_synapses
        synapses = load_synapses()
        for s in synapses.get("synapses", []):
            z_from = leaf_id_to_z.get(s["from_leaf"])
            z_to = leaf_id_to_z.get(s["to_leaf"])
            if z_from and z_to:
                lines.append(f"L:{z_from}<->{z_to}|{s['relation']}")
    except Exception:
        pass

    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def load_belief(path: str) -> dict:
    """Reconstruct a KnowledgeTree dict from a ``.belief`` file.

    Content beyond 80 characters is lost during export, but branch,
    confidence, and structure are preserved losslessly.

    Parameters
    ----------
    path : str
        Path to the ``.belief`` file.

    Returns
    -------
    dict
        A tree dict compatible with the rest of the PCIS API.
    """
    with open(path, "r", encoding="utf-8") as f:
        raw_lines = f.read().splitlines()

    if not raw_lines:
        raise ValueError("Empty .belief file")

    header = raw_lines[0]
    parts = header.split("|")
    if parts[0] != "BELIEF" or len(parts) < 4:
        raise ValueError(f"Invalid .belief header: {header}")

    tree: dict = {
        "version": 1,
        "created": now_utc(),
        "last_updated": now_utc(),
        "root_hash": "",
        "instance": "imported",
        "branches": {},
    }

    for line in raw_lines[1:]:
        if line.startswith("L:"):
            # Synapse lines — skip during tree reconstruction
            continue

        # Parse Zettel line: Z{n}:{branch}|{keywords}|"{content}"|{confidence}|{flags}
        m = re.match(r'^Z\d+:([^|]+)\|[^|]*\|"([^"]*)"\|([^|]+)\|(.*)$', line)
        if not m:
            continue

        branch_name = m.group(1)
        content = m.group(2)
        confidence = float(m.group(3))

        if branch_name not in tree["branches"]:
            tree["branches"][branch_name] = {
                "hash": hashlib.sha256(b"EMPTY_BRANCH").hexdigest(),
                "leaves": [],
            }

        add_knowledge(tree, branch_name, content, source="belief-import", confidence=confidence)

    # Recompute hashes
    for branch_name in tree["branches"]:
        tree["branches"][branch_name]["hash"] = compute_branch_hash(
            tree["branches"][branch_name]["leaves"]
        )
    tree["root_hash"] = compute_root_hash(tree)

    return tree


# --- CLI ---------------------------------------------------------------

def cmd_add(args):
    if len(args) < 2:
        print("Usage: --add <branch> <knowledge> [--source X] [--confidence 0.N]")
        sys.exit(1)
    branch = args[0]
    content = args[1]
    source = "session"
    confidence = 0.7
    for i, arg in enumerate(args):
        if arg == "--source" and i + 1 < len(args):
            source = args[i + 1]
        if arg == "--confidence" and i + 1 < len(args):
            confidence = float(args[i + 1])
    with tree_lock() as tree:
        leaf_id = add_knowledge(tree, branch, content, source, confidence)
    print(f"Added to [{branch}]: {content[:60]}...")
    print(f"   ID: {leaf_id} | Source: {source} | Confidence: {confidence}")
    print(f"   Root: {tree['root_hash'][:24]}...")

    # Auto-index for semantic search if index exists
    try:
        from knowledge_search import incremental_index, INDEX_FILE
        if os.path.exists(INDEX_FILE):
            if incremental_index(leaf_id, branch, content, source, confidence):
                print(f"   Indexed for semantic search.")
            else:
                print(f"   Search indexing failed -- run knowledge_search.py --reindex")
    except (ImportError, Exception):
        pass  # semantic search not set up yet, that's fine


def cmd_show(args):
    tree = load_tree()
    if args:
        branch = args[0]
        if branch not in tree["branches"]:
            print(f"Branch '{branch}' not found. Available: {list(tree['branches'].keys())}")
            return
        leaves = tree["branches"][branch]["leaves"]
        print(f"\nBranch: {branch} ({len(leaves)} leaves)")
        print(f"   Hash: {tree['branches'][branch]['hash'][:24]}...\n")
        for leaf in leaves:
            conf = leaf["confidence"]
            bar = "#" * int(conf * 10) + "." * (10 - int(conf * 10))
            print(f"   [{leaf['id']}] {leaf['content'][:70]}")
            print(f"            source: {leaf['source']} | confidence: [{bar}] {conf}")
            print(f"            created: {leaf['created']}")
            if leaf.get("promoted_to"):
                print(f"            -> promoted to: {leaf['promoted_to']}")
            print()
    else:
        print(f"\nKnowledge Tree")
        print(f"   Root: {tree['root_hash'][:24]}...")
        print(f"   Last updated: {tree['last_updated']}")
        print(f"   Instance: {tree.get('instance', 'primary')}\n")
        for name in sorted(tree["branches"].keys()):
            branch = tree["branches"][name]
            count = len(branch["leaves"])
            print(f"   {name:20s}  {count:3d} leaves  {branch['hash'][:16]}...")
        total = sum(len(b["leaves"]) for b in tree["branches"].values())
        print(f"\n   Total: {total} knowledge leaves across {len(tree['branches'])} branches")


def cmd_root():
    tree = load_tree()
    print(tree["root_hash"])


def cmd_diff(args):
    if not args:
        print("Usage: --diff <path_to_other_tree.json>")
        sys.exit(1)
    tree_a = load_tree()
    try:
        with open(args[0], "r", encoding="utf-8") as f:
            tree_b = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError) as e:
        print(f"Error loading {args[0]}: {e}")
        sys.exit(1)
    result = diff_trees(tree_a, tree_b)
    if result["roots_match"]:
        print("Trees are identical.")
        return
    print("Trees diverge:\n")
    if result["branches_only_in_a"]:
        print(f"  Branches only in local:  {result['branches_only_in_a']}")
    if result["branches_only_in_b"]:
        print(f"  Branches only in remote: {result['branches_only_in_b']}")
    if result["branches_identical"]:
        print(f"  Identical branches:      {result['branches_identical']}")
    if result["branches_diverged"]:
        print(f"  Diverged branches:       {result['branches_diverged']}")
    for branch, leaves in result.get("leaves_only_in_a", {}).items():
        print(f"\n  [{branch}] Local has {len(leaves)} leaf(s) not in remote:")
        for l in leaves:
            print(f"    + {l['id']}: {l['content'][:60]}...")
    for branch, leaves in result.get("leaves_only_in_b", {}).items():
        print(f"\n  [{branch}] Remote has {len(leaves)} leaf(s) not in local:")
        for l in leaves:
            print(f"    + {l['id']}: {l['content'][:60]}...")


def cmd_export():
    tree = load_tree()
    print(json.dumps(tree, indent=2))


def cmd_prune(args):
    if len(args) < 2:
        print("Usage: --prune <branch> <leaf_id>")
        sys.exit(1)
    try:
        with tree_lock(strict_json=True) as tree:
            require_intact_tree(tree)
            pruned = prune_leaf(tree, args[0], args[1])
    except ValueError as exc:
        print(f"Error: {exc}")
        sys.exit(1)
    if pruned:
        print(f"Pruned leaf {args[1]} from [{args[0]}]")
        print(f"   New root: {tree['root_hash'][:24]}...")
    else:
        print(f"Leaf {args[1]} not found in [{args[0]}]")


def cmd_link(args):
    if len(args) < 3:
        print("Usage: --link <from_leaf_id> <to_leaf_id> <RELATION> [--note '...'] [--source '...']")
        sys.exit(1)
    from_leaf_id, to_leaf_id, relation = args[0], args[1], args[2]
    note, source = "", "session"
    for i, arg in enumerate(args):
        if arg == "--note" and i + 1 < len(args):
            note = args[i + 1]
        if arg == "--source" and i + 1 < len(args):
            source = args[i + 1]
    from knowledge_synapses import (
        load_synapses, save_synapses, add_synapse, find_leaf_in_tree,
    )
    tree = load_tree()
    br_a, _ = find_leaf_in_tree(tree, from_leaf_id)
    br_b, _ = find_leaf_in_tree(tree, to_leaf_id)
    if br_a is None:
        print(f"Error: leaf '{from_leaf_id}' not found in tree.")
        sys.exit(1)
    if br_b is None:
        print(f"Error: leaf '{to_leaf_id}' not found in tree.")
        sys.exit(1)
    synapses = load_synapses()
    synapse_id = add_synapse(synapses, from_leaf_id, to_leaf_id, relation, note, source)
    save_synapses(synapses)
    print(f"Synapse created: {from_leaf_id} --[{relation}]--> {to_leaf_id}")
    print(f"   ID: {synapse_id}")
    print(f"   Root: {synapses['root_hash'][:24]}...")


def cmd_links(args):
    if not args:
        print("Usage: --links <leaf_id>")
        sys.exit(1)
    leaf_id = args[0]
    from knowledge_synapses import load_synapses, get_synapses_for_leaf, find_leaf_in_tree
    tree = load_tree()
    synapses = load_synapses()
    matches = get_synapses_for_leaf(synapses, leaf_id)
    if not matches:
        print(f"No synapses found for leaf {leaf_id}.")
        return
    print(f"\nSynapses for leaf {leaf_id} ({len(matches)}):\n")
    for s in matches:
        if s["from_leaf"] == leaf_id:
            other_id = s["to_leaf"]
            direction = f"--[{s['relation']}]-->"
        else:
            other_id = s["from_leaf"]
            direction = f"<--[{s['relation']}]--"
        _, other_leaf = find_leaf_in_tree(tree, other_id)
        content_preview = other_leaf["content"][:60] if other_leaf else "(leaf not found)"
        print(f"   {direction} {other_id}: {content_preview}")
        if s["note"]:
            print(f"            note: {s['note']}")
    print()


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        cmd_show([])
    elif args[0] == "--add":
        cmd_add(args[1:])
    elif args[0] == "--show":
        cmd_show(args[1:])
    elif args[0] == "--root":
        cmd_root()
    elif args[0] == "--diff":
        cmd_diff(args[1:])
    elif args[0] == "--export":
        cmd_export()
    elif args[0] == "--prune":
        cmd_prune(args[1:])
    elif args[0] == "--link":
        cmd_link(args[1:])
    elif args[0] == "--links":
        cmd_links(args[1:])
    elif args[0] == "--assess":
        from belief_traversal import assess_belief
        if len(args) < 2:
            print("Usage: --assess <leaf_id>")
            sys.exit(1)
        tree = load_tree()
        result = assess_belief(args[1], tree=tree)
        print(f"\nBelief Assessment: {result['leaf_id']}")
        print(f"  Content:     {result['content']}")
        print(f"  Branch:      {result.get('branch', '?')}")
        print(f"  Net belief:  {result['net_confidence']:.2f} ({result['stance']})")
        print(f"  Reasoning:   {result['reasoning']}")
        print(f"  Support:     {result['support_count']} | Contradictions: {result['contradiction_count']}")
    elif args[0] == "--query-belief":
        from belief_traversal import query_belief
        if len(args) < 2:
            print("Usage: --query-belief <text>")
            sys.exit(1)
        query_text = " ".join(args[1:])
        results = query_belief(query_text)
        if not results:
            print("No results found.")
        for r in results:
            print(f"\n[{r['stance']}] {r['leaf_id']} ({r['branch']})")
            print(f"  {r['content']}")
            print(f"  Net belief: {r['net_confidence']:.2f} | {r['reasoning']}")
    elif args[0] == "--decay":
        from core.belief_decay import apply_decay_to_tree
        half_life = 180
        dry_run = False
        for i, arg in enumerate(args[1:]):
            if arg == "--half-life" and i + 2 < len(args):
                half_life = int(args[i + 2])
            if arg == "--dry-run":
                dry_run = True
        try:
            summary = apply_decay_to_tree(
                half_life_days=half_life, dry_run=dry_run
            )
        except ValueError as exc:
            print(f"Error: {exc}")
            sys.exit(1)
        mode = "DRY RUN" if dry_run else "APPLIED"
        print(f"\nBelief Decay ({mode}, half-life={half_life}d)")
        print(f"   Leaves updated: {summary['updated']}/{summary['total']}")
        print(f"   Exempt (skipped): {summary['skipped']}")
        print(f"   Decay range: {summary['min_decay']:.4f} – {summary['max_decay']:.4f}")
        print(f"   Avg decay: {summary['avg_decay']:.4f}")
        if not dry_run and summary['updated'] > 0:
            tree = load_tree()
            print(f"   New root: {tree['root_hash'][:24]}...")
    elif args[0] == "--proof":
        if len(args) < 2:
            print("Usage: --proof <leaf_id> [out.json]")
            sys.exit(1)
        leaf_id = args[1]
        tree = load_tree()
        # Find which branch the leaf is in
        branch_name = None
        for bname, branch in tree["branches"].items():
            for leaf in branch["leaves"]:
                if leaf["id"] == leaf_id:
                    branch_name = bname
                    break
            if branch_name:
                break
        if not branch_name:
            print(f"Error: leaf '{leaf_id}' not found in any branch.")
            sys.exit(1)
        # Full leaf -> tree-root envelope. A branch-only proof cannot be
        # anchored to anything that gets signed, so it is not what this
        # command emits.
        proof = generate_root_proof(tree, branch_name, leaf_id)
        valid = verify_root_proof(proof, proof["root_hash"])
        print(f"\nMerkle Inclusion Proof (leaf -> tree root)")
        print(f"   Leaf:        {proof['leaf_id']}")
        print(f"   Hash:        {proof['leaf_hash'][:24]}...")
        print(f"   Branch:      {proof['branch']}")
        print(f"   Branch root: {proof['branch_root'][:24]}...")
        print(f"   Tree root:   {proof['root_hash'][:24]}...")
        print(f"   Steps:       {len(proof['proof'])} leaf-leg "
              f"+ {len(proof['branch_path'])} branch-leg")
        print(f"   Self-check:  {'YES' if valid else 'FAILED'}")
        print(f"   NOTE: verify with --verify-proof <file> --cert <approved-root-cert.json>.")
        print(f"         A self-check proves the envelope is internally consistent, nothing more.")
        # Output JSON for external verification
        out_path = args[2] if len(args) > 2 else None
        if out_path:
            with open(out_path, 'w', encoding='utf-8') as f:
                json.dump(proof, f, indent=2)
            print(f"   Saved:       {out_path}")
        else:
            print(f"\n{json.dumps(proof, indent=2)}")
    elif args[0] == "--verify-proof":
        usage = ("Usage: --verify-proof <proof.json> "
                 "(--root <hex> | --cert <approved-root-cert.json>)")
        if len(args) < 2:
            print(usage)
            sys.exit(2)
        expected_root = None
        root_source = None
        rest = args[2:]
        i = 0
        while i < len(rest):
            if rest[i] == "--root" and i + 1 < len(rest):
                expected_root = rest[i + 1].strip().lower()
                root_source = "--root argument"
                i += 2
            elif rest[i] == "--cert" and i + 1 < len(rest):
                cert_path = rest[i + 1]
                try:
                    with open(cert_path, encoding="utf-8") as f:
                        cert = json.load(f)
                except (FileNotFoundError, json.JSONDecodeError) as e:
                    print(f"Error loading certificate: {e}")
                    sys.exit(2)
                claim = cert.get("claim", cert)
                expected_root = str(claim.get("root_hash", "")).strip().lower()
                if not expected_root:
                    print(f"Error: no claim.root_hash in {cert_path}")
                    sys.exit(2)
                idx = claim.get("chain_index")
                root_source = (f"certificate {os.path.basename(cert_path)}"
                               + (f" (chain index {idx})" if idx is not None else ""))
                i += 2
            else:
                print(f"Unknown argument: {rest[i]}")
                print(usage)
                sys.exit(2)
        if expected_root is None:
            print("\nRefusing to verify: no expected root supplied.")
            print("   A proof checked against the root carried inside its own file")
            print("   establishes that the file is internally consistent. It does not")
            print("   establish that the leaf was in any tree — a forged envelope")
            print("   satisfies it. Supply the root from outside:")
            print(f"\n   {usage}")
            sys.exit(2)
        try:
            with open(args[1], encoding="utf-8") as f:
                proof = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError) as e:
            print(f"Error loading proof: {e}")
            sys.exit(2)
        if "branch_path" not in proof:
            print("\nRefusing to verify: this proof has no branch_path.")
            print("   It is a legacy branch-only proof, which reaches a branch root")
            print("   and stops one Merkle construction below the signed tree root.")
            print("   It cannot be anchored. Regenerate it with --proof <leaf_id>.")
            sys.exit(2)
        valid = verify_root_proof(proof, expected_root)
        print(f"\nProof Verification: {'PASS' if valid else 'FAIL'}")
        print(f"   Leaf hash:    {proof['leaf_hash'][:24]}...")
        print(f"   Branch:       {proof.get('branch')}")
        print(f"   Branch root:  {proof['branch_root'][:24]}...")
        print(f"   Expected root:{expected_root[:24]}...")
        print(f"   Root source:  {root_source}")
        print(f"   Steps:        {len(proof['proof'])} leaf-leg "
              f"+ {len(proof['branch_path'])} branch-leg")
        if not valid:
            sys.exit(1)
    elif args[0] == "--help":
        print(__doc__)
    else:
        print(f"Unknown command: {args[0]}")
        print("Use --help for usage.")
        sys.exit(1)
