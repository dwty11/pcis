#!/usr/bin/env python3
"""
belief_history.py — Version History for Knowledge Leaves

Every change to a leaf's confidence, content, or source is recorded as an
append-only versioned record in data/belief-history.json.  Think git commits
for beliefs: who changed it, why, when, and what the hash was before and after.

New records are hash-chained. Each carries ``prev_hash`` (the previous
record's ``event_hash``, or null at the start of a chain) and ``event_hash``
(SHA-256 of the canonical payload with only ``event_hash`` excluded). The
canonical JSON form matches ``core/events.py``: sorted keys, no extra
whitespace, UTF-8. ``leaf_hash_before`` and ``leaf_hash_after`` bind the
transition to the leaf digest under that leaf's ``hash_schema``.

Records written before chaining have neither field. A history that contains
only those legacy records still loads and still verifies. Once a chained
record appears, every later record must stay on the chain.

Leaf mutators that change a field bound into the leaf digest, or that
change confidence, content, or source, append a chained record so
``pcis verify`` stays consistent after a normal operation.

No external dependencies. Python 3.8+.
"""

import hashlib
import json
import logging
import math
import os
import re
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

BASE_DIR = os.environ.get(
    "PCIS_BASE_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."),
)
HISTORY_FILE = os.path.join(BASE_DIR, "data", "belief-history.json")

TZ_UTC = timezone.utc

VALID_CHANGE_TYPES = {
    "confidence_update",
    "content_edit",
    "source_update",
    "created",
    "decayed",
    "pruned",
    "refreshed",
    "migrated",
    "signed",
}

# Chained records carry this explicit schema. A missing value is a legacy
# unchained record, matching the way a missing leaf ``hash_schema`` stays 1.
HISTORY_SCHEMA_CHAINED = 2
HISTORY_SCHEMA_LEGACY = 1

_CHAIN_FIELDS = ("history_schema", "prev_hash", "event_hash")
_HEX = frozenset("0123456789abcdef")
_CONFIDENCE_TYPES = frozenset({
    "confidence_update", "decayed", "created", "refreshed",
})
_TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2} UTC$")
_REQUIRED_CHAINED_KEYS = (
    "leaf_id",
    "change_type",
    "old_value",
    "new_value",
    "reason",
    "leaf_hash_before",
    "leaf_hash_after",
    "timestamp",
    "history_schema",
    "prev_hash",
    "event_hash",
)


# --- Path and persistence --------------------------------------------------

def default_history_file():
    """History path for this call.

    ``HISTORY_FILE`` is captured at import. The CLI sets ``PCIS_BASE_DIR``
    from ``--dir`` after some modules have already been imported, so a
    verify or append must read the environment again.
    """
    base = os.environ.get(
        "PCIS_BASE_DIR",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."),
    )
    return os.path.join(base, "data", "belief-history.json")


def history_file_beside_tree(tree_path):
    """History file in the same directory as ``tree_path``.

    ``back_sign_leaves.py --tree`` names the tree file directly and does not
    set ``PCIS_BASE_DIR``. The history for that tree lives beside it.
    """
    return os.path.join(
        os.path.dirname(os.path.abspath(tree_path)),
        "belief-history.json",
    )


def _history_path(history_file=None):
    if history_file is not None:
        return history_file
    return default_history_file()


def _reject_duplicate_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key: {key}")
        obj[key] = value
    return obj


def _reject_constant(value):
    raise ValueError(f"non-finite JSON number: {value}")


def loads_history_strict(data):
    """Parse history JSON, rejecting duplicate keys and non-finite numbers."""
    if isinstance(data, bytes):
        try:
            data = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"invalid JSON encoding: {exc}") from exc
    if type(data) is not str:
        raise ValueError("JSON text must be a string")
    try:
        return json.loads(
            data,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc


def _load_history(history_file=None, strict=False):
    history_file = _history_path(history_file)
    if os.path.exists(history_file):
        try:
            with open(history_file, "r", encoding="utf-8") as f:
                raw = f.read()
            data = loads_history_strict(raw) if strict else json.loads(raw)
        except (json.JSONDecodeError, IOError, UnicodeDecodeError, ValueError):
            if strict:
                raise
            return []
        if type(data) is not list:
            if strict:
                raise ValueError("belief history must be a JSON array")
            return []
        return data
    return []


def _save_history(records, history_file=None):
    history_file = _history_path(history_file)
    directory = os.path.dirname(history_file)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = history_file + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2)
    os.replace(tmp, history_file)


# --- Canonical hashing (same shape as core/events.py) ----------------------

def _canonical_json(payload):
    """Canonical JSON for hashing — keys sorted, no whitespace, UTF-8."""
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def hash_record(record):
    """SHA-256 of the canonicalised record, excluding the event_hash field."""
    payload = {k: v for k, v in record.items() if k != "event_hash"}
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _is_hex_digest(value):
    return type(value) is str and len(value) == 64 and all(c in _HEX for c in value)


def record_is_chained(record):
    """True when ``record`` carries any hash-chain field."""
    if type(record) is not dict:
        return False
    return any(field in record for field in _CHAIN_FIELDS)


def _last_chained_hash(records):
    """event_hash of the last chained record, or None if the chain has not started."""
    for record in reversed(records):
        if type(record) is dict and _is_hex_digest(record.get("event_hash")):
            return record["event_hash"]
        if record_is_chained(record):
            # A partial chain record cannot be a predecessor.
            return None
    return None


# --- Leaf lookup and digest binding ----------------------------------------

def _knowledge_tree():
    try:
        from core import knowledge_tree as kt
        return kt
    except ImportError:
        import knowledge_tree as kt
        return kt


def _find_leaf(tree, leaf_id):
    if type(tree) is not dict:
        return None, None
    branches = tree.get("branches", {})
    if type(branches) is not dict:
        return None, None
    for branch_name, branch in branches.items():
        if type(branch) is not dict:
            continue
        for leaf in branch.get("leaves", []):
            if type(leaf) is dict and leaf.get("id") == leaf_id:
                return branch_name, leaf
    return None, None


def _leaf_digest(leaf, branch_name):
    """Digest the leaf under its own hash_schema. Empty string if it cannot."""
    kt = _knowledge_tree()
    try:
        return kt.expected_leaf_hash(leaf, branch_name)
    except (KeyError, TypeError, ValueError, UnicodeEncodeError):
        stored = leaf.get("hash", "") if type(leaf) is dict else ""
        return stored if type(stored) is str else ""


def _prior_leaf(leaf, change_type, old_value):
    """Copy of ``leaf`` with the pre-transition field restored from old_value."""
    prior = dict(leaf)
    if change_type in ("confidence_update", "decayed", "refreshed") and old_value is not None:
        prior["confidence"] = old_value
    elif change_type == "content_edit" and old_value is not None:
        prior["content"] = old_value
    elif change_type == "source_update" and old_value is not None:
        prior["source"] = old_value
    elif change_type == "pruned":
        if old_value:
            prior["pruned"] = True
        else:
            prior.pop("pruned", None)
            prior.pop("pruned_at", None)
            prior.pop("pruned_reason", None)
    elif change_type == "migrated":
        prior.pop("hash_schema", None)
    elif change_type == "signed":
        prior.pop("signed", None)
        prior.pop("root_at_signing", None)
    return prior


def _transition_hashes(tree, leaf_id, change_type, old_value,
                       leaf_hash_before=None, leaf_hash_after=None):
    """Return (before, after) leaf digests for a transition record.

    Callers rehash before ``record_change``, so the stored leaf hash is the
    after digest. The before digest is the caller-supplied value when given;
    otherwise it is recomputed from ``old_value`` and the leaf's schema.
    Schema 1 ignores confidence and source, so a confidence or decay
    transition keeps the same digest. Schema 2 binds those fields, so the
    recomputed before digest moves.
    """
    branch_name, leaf = _find_leaf(tree, leaf_id)
    if leaf is None:
        after = leaf_hash_after if type(leaf_hash_after) is str else ""
        before = leaf_hash_before if type(leaf_hash_before) is str else ""
        return before, after

    if type(leaf_hash_after) is str:
        after = leaf_hash_after
    else:
        stored = leaf.get("hash", "")
        after = stored if type(stored) is str and stored else _leaf_digest(leaf, branch_name)

    if type(leaf_hash_before) is str:
        return leaf_hash_before, after

    if change_type == "created":
        return "", after

    prior = _prior_leaf(leaf, change_type, old_value)
    before = _leaf_digest(prior, branch_name)
    if not before:
        # Reconstruction failed. Schema 1 confidence hashes do not move, so
        # the after digest is also the before digest. Other types stay empty.
        kt = _knowledge_tree()
        try:
            schema = kt.leaf_hash_schema(leaf)
        except (TypeError, ValueError):
            schema = 1
        if schema == 1 and change_type in (
            "confidence_update", "decayed", "refreshed", "pruned", "signed",
        ):
            before = after
        else:
            before = ""
    return before, after


def _field_for_change(change_type):
    if change_type in _CONFIDENCE_TYPES:
        return "confidence"
    if change_type == "content_edit":
        return "content"
    if change_type == "source_update":
        return "source"
    if change_type == "pruned":
        return "pruned"
    if change_type == "migrated":
        return "hash_schema"
    if change_type == "signed":
        return "signed"
    return None


def _is_finite_number(value):
    if type(value) is bool or type(value) not in (int, float):
        return False
    if type(value) is float and (math.isnan(value) or math.isinf(value)):
        return False
    return True


# Decay records round(..., 6) and synapse updates record round(..., 10).
_CONFIDENCE_CONTINUITY_TOLERANCE = 1e-6


def _values_continue(previous, current):
    """True when ``current`` continues ``previous`` across a recorded transition."""
    if _is_finite_number(previous) and _is_finite_number(current):
        return abs(float(previous) - float(current)) <= _CONFIDENCE_CONTINUITY_TOLERANCE
    return previous == current


def _validate_chained_record(record, index):
    """Return schema errors for one chained record. Empty if the shape is valid."""
    errors = []
    prefix = f"belief history record {index}"
    for key in _REQUIRED_CHAINED_KEYS:
        if key not in record:
            errors.append(f"{prefix}: missing {key}")
    leaf_id = record.get("leaf_id")
    if type(leaf_id) is not str or leaf_id == "":
        errors.append(f"{prefix}: leaf_id must be a non-empty string")
    change_type = record.get("change_type")
    if change_type not in VALID_CHANGE_TYPES:
        errors.append(f"{prefix}: unknown change_type {change_type!r}")
    reason = record.get("reason")
    if type(reason) is not str:
        errors.append(f"{prefix}: reason must be a string")
    timestamp = record.get("timestamp")
    if type(timestamp) is not str or _TIMESTAMP_RE.match(timestamp) is None:
        errors.append(f"{prefix}: timestamp must be 'YYYY-MM-DDTHH:MM:SS UTC'")
    for field in ("old_value", "new_value"):
        value = record.get(field)
        if type(value) is bool:
            if change_type not in ("pruned", "signed"):
                errors.append(f"{prefix}: {field} must not be a bool")
        elif type(value) is float and (math.isnan(value) or math.isinf(value)):
            errors.append(f"{prefix}: {field} must be finite")
        elif change_type in _CONFIDENCE_TYPES and value is not None:
            if not _is_finite_number(value):
                errors.append(f"{prefix}: {field} must be a finite number")
        elif change_type in ("content_edit", "source_update") and value is not None:
            if type(value) is not str:
                errors.append(f"{prefix}: {field} must be a string")
    return errors


def record_leaf_mutation(tree, leaf, change_type, old_value, new_value, reason,
                         hash_before, history_file=None):
    """Append a chained transition for a leaf that has already been mutated."""
    return record_change(
        leaf["id"],
        change_type,
        old_value,
        new_value,
        reason,
        tree,
        history_file=history_file,
        leaf_hash_before=hash_before if type(hash_before) is str else "",
        leaf_hash_after=leaf.get("hash", "") if type(leaf.get("hash", "")) is str else "",
    )


# --- Public API ------------------------------------------------------------

def record_change(leaf_id, change_type, old_value, new_value, reason, tree,
                  history_file=None, leaf_hash_before=None, leaf_hash_after=None):
    """Append a versioned, hash-chained change record for a leaf.

    Parameters
    ----------
    leaf_id : str
    change_type : str
        One of: confidence_update, content_edit, source_update, created,
        decayed, pruned, refreshed, migrated, signed
    old_value : any
        The previous value (confidence float, content string, etc.)
    new_value : any
        The new value
    reason : str
        Human-readable reason (e.g. "SUPPORTS synapse abc123")
    tree : dict
        The current knowledge tree (used to look up leaf hash)
    history_file : str | None
        Override path for testing
    leaf_hash_before : str | None
        Pre-transition leaf digest, when the caller captured it
    leaf_hash_after : str | None
        Post-transition leaf digest, when the caller captured it

    Returns
    -------
    dict  — the record that was appended
    """
    if change_type not in VALID_CHANGE_TYPES:
        raise ValueError(
            f"Invalid change_type '{change_type}'. "
            f"Must be one of: {VALID_CHANGE_TYPES}"
        )

    before, after = _transition_hashes(
        tree, leaf_id, change_type, old_value,
        leaf_hash_before=leaf_hash_before,
        leaf_hash_after=leaf_hash_after,
    )

    timestamp = datetime.now(TZ_UTC).strftime("%Y-%m-%dT%H:%M:%S UTC")

    history_file = _history_path(history_file)
    try:
        history = _load_history(history_file, strict=True)
    except (json.JSONDecodeError, IOError, UnicodeDecodeError, ValueError) as exc:
        raise ValueError(
            f"refusing to append to belief history: {exc}"
        ) from exc

    record = {
        "leaf_id": leaf_id,
        "change_type": change_type,
        "old_value": old_value,
        "new_value": new_value,
        "reason": reason,
        "leaf_hash_before": before,
        "leaf_hash_after": after,
        "timestamp": timestamp,
        "history_schema": HISTORY_SCHEMA_CHAINED,
        "prev_hash": _last_chained_hash(history),
    }
    record["event_hash"] = hash_record(record)

    history.append(record)
    _save_history(history, history_file)

    return record


def get_leaf_history(leaf_id, history_file=None):
    """Return all version records for a leaf, in chronological order."""
    history = _load_history(history_file)
    return [r for r in history if r["leaf_id"] == leaf_id]


def get_recent_changes(n=20, history_file=None):
    """Return the N most recent changes across all leaves (newest first)."""
    history = _load_history(history_file)
    # History is append-only / chronological, so the last N are the most recent.
    return list(reversed(history[-n:]))


def diff_versions(leaf_id, v1_index, v2_index, history_file=None):
    """Return a diff between two version records of a leaf.

    v1_index and v2_index are 0-based indices into the leaf's history
    (as returned by get_leaf_history).

    Returns a dict showing what changed between the two versions.
    """
    leaf_records = get_leaf_history(leaf_id, history_file)

    if not leaf_records:
        return {"error": f"No history found for leaf {leaf_id}"}

    if v1_index < 0 or v1_index >= len(leaf_records):
        return {"error": f"v1 index {v1_index} out of range (0–{len(leaf_records) - 1})"}
    if v2_index < 0 or v2_index >= len(leaf_records):
        return {"error": f"v2 index {v2_index} out of range (0–{len(leaf_records) - 1})"}

    v1 = leaf_records[v1_index]
    v2 = leaf_records[v2_index]

    changes = {
        "change_type": [v1["change_type"], v2["change_type"]],
        "old_value": [v1["old_value"], v2["old_value"]],
        "new_value": [v1["new_value"], v2["new_value"]],
        "reason": [v1["reason"], v2["reason"]],
        "timestamp": [v1["timestamp"], v2["timestamp"]],
        "leaf_hash_before": [v1["leaf_hash_before"], v2["leaf_hash_before"]],
        "leaf_hash_after": [v1["leaf_hash_after"], v2["leaf_hash_after"]],
    }
    for field in _CHAIN_FIELDS:
        if field in v1 or field in v2:
            changes[field] = [v1.get(field), v2.get(field)]

    return {
        "leaf_id": leaf_id,
        "v1_index": v1_index,
        "v2_index": v2_index,
        "v1": v1,
        "v2": v2,
        "changes": changes,
    }


def verify_history(history_file=None, tree=None, records=None,
                   min_history_schema=None):
    """Verify hash-chained belief-history records.

    Returns ``(ok, errors)``, the same shape as
    ``knowledge_tree.verify_tree_integrity``.

    A missing history file is clean: no transitions have been recorded.
    A history whose records carry no chain fields is legacy and clean.
    Chained records (``history_schema`` 2, ``prev_hash``, ``event_hash``)
    must hash to their stored digest and link to the previous chained
    record. A legacy prefix may precede a chain; an unchained record after
    the chain has started is rejected.

    ``min_history_schema``, when set to 2 or higher, is fail-closed: a
    missing file, an empty array, or any unchained record is an error.
    Default verification leaves that floor unset, matching a missing leaf
    ``hash_schema``.

    When ``tree`` is given, each leaf's latest chained record is bound to
    that leaf's current digest and to the field the transition wrote.
    Leaves that are no longer in the tree are skipped.
    """
    errors = []
    if min_history_schema is not None and (
        type(min_history_schema) is not int or min_history_schema < 1
    ):
        return False, ["min_history_schema must be a positive integer"]

    missing = False
    if records is None:
        path = _history_path(history_file)
        if not os.path.exists(path):
            missing = True
            records = []
        else:
            try:
                records = _load_history(path, strict=True)
            except (json.JSONDecodeError, IOError, UnicodeDecodeError, ValueError) as exc:
                return False, [f"belief history unreadable: {exc}"]

    if type(records) is not list:
        return False, ["belief history must be a JSON array"]

    require_chained = (
        min_history_schema is not None
        and min_history_schema >= HISTORY_SCHEMA_CHAINED
    )
    if require_chained:
        if missing:
            errors.append(
                "belief history is missing and min_history_schema "
                f"{min_history_schema} requires a chained history"
            )
        elif not records:
            errors.append(
                "belief history is empty and min_history_schema "
                f"{min_history_schema} requires a chained history"
            )

    if not records:
        return len(errors) == 0, errors

    expected_prev = None
    chain_started = False
    last_chained_for_leaf = {}
    last_confidence_for_leaf = {}

    for i, record in enumerate(records):
        if type(record) is not dict:
            errors.append(f"belief history record {i}: must be an object")
            continue

        chained = record_is_chained(record)
        if not chained:
            if require_chained:
                errors.append(
                    f"belief history record {i}: unchained record is below "
                    f"min_history_schema {min_history_schema}"
                )
            if chain_started:
                errors.append(
                    f"belief history record {i}: unchained record after the "
                    "hash chain started"
                )
            continue

        chain_started = True
        errors.extend(_validate_chained_record(record, i))
        schema = record.get("history_schema")
        if schema != HISTORY_SCHEMA_CHAINED or type(schema) is not int:
            errors.append(
                f"belief history record {i}: history_schema must be the "
                f"integer {HISTORY_SCHEMA_CHAINED}, got {schema!r}"
            )

        stored = record.get("event_hash")
        if not _is_hex_digest(stored):
            errors.append(
                f"belief history record {i}: event_hash must be a 64-hex digest"
            )
        else:
            try:
                recomputed = hash_record(record)
            except (TypeError, ValueError, UnicodeEncodeError) as exc:
                errors.append(
                    f"belief history record {i}: cannot hash record ({exc})"
                )
                recomputed = None
            if recomputed is not None and recomputed != stored:
                errors.append(
                    f"belief history record {i}: event_hash mismatch"
                )

        prev = record.get("prev_hash")
        if prev is not None and not _is_hex_digest(prev):
            errors.append(
                f"belief history record {i}: prev_hash must be null or a "
                "64-hex digest"
            )
        elif prev != expected_prev:
            errors.append(
                f"belief history record {i}: prev_hash mismatch"
            )

        if _is_hex_digest(stored):
            expected_prev = stored

        leaf_id = record.get("leaf_id")
        if type(leaf_id) is str:
            previous = last_chained_for_leaf.get(leaf_id)
            if previous is not None:
                prev_after = previous.get("leaf_hash_after", "")
                this_before = record.get("leaf_hash_before", "")
                if (
                    type(prev_after) is str and prev_after
                    and type(this_before) is str and this_before
                    and prev_after != this_before
                ):
                    errors.append(
                        f"belief history record {i}: leaf_hash_before does "
                        f"not match the previous transition for leaf {leaf_id}"
                    )
                prev_field = _field_for_change(previous.get("change_type"))
                this_field = _field_for_change(record.get("change_type"))
                if (
                    prev_field is not None
                    and prev_field == this_field
                    and record.get("old_value") is not None
                    and not _values_continue(
                        previous.get("new_value"), record.get("old_value")
                    )
                ):
                    errors.append(
                        f"belief history record {i}: old_value does not "
                        f"continue the previous {this_field} for leaf {leaf_id}"
                    )
            this_field = _field_for_change(record.get("change_type"))
            if (
                this_field == "confidence"
                and leaf_id in last_confidence_for_leaf
                and record.get("old_value") is not None
                and not _values_continue(
                    last_confidence_for_leaf[leaf_id], record.get("old_value")
                )
            ):
                errors.append(
                    f"belief history record {i}: old_value does not "
                    f"continue the previous confidence for leaf {leaf_id}"
                )
            if this_field == "confidence" and record.get("new_value") is not None:
                last_confidence_for_leaf[leaf_id] = record.get("new_value")
            last_chained_for_leaf[leaf_id] = record

        for hash_field in ("leaf_hash_before", "leaf_hash_after"):
            value = record.get(hash_field, "")
            if value in ("", None):
                continue
            if not _is_hex_digest(value):
                errors.append(
                    f"belief history record {i}: {hash_field} must be empty "
                    "or a 64-hex digest"
                )

    if tree is not None and last_chained_for_leaf:
        kt = _knowledge_tree()
        for leaf_id, record in last_chained_for_leaf.items():
            branch_name, leaf = _find_leaf(tree, leaf_id)
            if leaf is None:
                continue
            try:
                current = kt.expected_leaf_hash(leaf, branch_name)
            except (KeyError, TypeError, ValueError, UnicodeEncodeError) as exc:
                errors.append(
                    f"leaf {leaf_id}: cannot recompute hash for history "
                    f"binding ({exc})"
                )
                continue
            recorded_after = record.get("leaf_hash_after", "")
            if recorded_after and recorded_after != current:
                errors.append(
                    f"leaf {leaf_id}: last transition leaf_hash_after does "
                    "not match the current leaf hash"
                )
            field = _field_for_change(record.get("change_type"))
            if field is not None and field in leaf:
                current_field = leaf.get(field)
                recorded_new = record.get("new_value")
                matched = (
                    _values_continue(recorded_new, current_field)
                    if field == "confidence"
                    else current_field == recorded_new
                )
                if not matched:
                    errors.append(
                        f"leaf {leaf_id}: last transition new_value does not "
                        f"match the current {field}"
                    )
            if (
                leaf_id in last_confidence_for_leaf
                and "confidence" in leaf
                and not _values_continue(
                    last_confidence_for_leaf[leaf_id], leaf.get("confidence")
                )
            ):
                errors.append(
                    f"leaf {leaf_id}: current confidence does not match the "
                    "last recorded confidence"
                )

    return len(errors) == 0, errors
