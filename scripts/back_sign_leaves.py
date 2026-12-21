#!/usr/bin/env python3
"""
back_sign_leaves.py — Mark every leaf in a tree as part of a signed batch.

For each leaf that is not already marked, sets:
    "signed":          True
    "root_at_signing": <Merkle root hash at the time this script ran,
                        computed before these fields were written>

We do NOT add per-leaf Ed25519 signatures (overkill, slow). The single
root_signature.json (produced by scripts/deploy_signing.py) cryptographically
covers the whole tree state at signing time. Each leaf's root_at_signing
field tells you which root this leaf was reaffirmed under.

On a schema-1 leaf those two fields are outside the digest, so the root
does not move. On a schema-2 leaf they are inside the digest: the leaf is
rehashed and the root moves. root_at_signing records the pre-rehash root,
the value that was current when the batch was affirmed. A second run skips
leaves that already carry both fields, so it does not walk the root again.

Usage:
    python3 scripts/back_sign_leaves.py --tree /path/to/tree.json
"""

import argparse
import os
import sys

# Make core/ importable regardless of how this script is invoked
_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, os.path.join(_ROOT, "core"))
sys.path.insert(0, _ROOT)


def back_sign_tree(tree_path, history_file=None):
    """Mark every leaf in the tree at tree_path with signed:True + root_at_signing.

    Uses tree_lock() for safe concurrent access. Returns the count of leaves marked.
    History is written beside ``tree_path`` unless ``history_file`` is given, so
    ``--tree`` does not depend on ``PCIS_BASE_DIR``.
    """
    from knowledge_tree import (
        assert_leaf_intact,
        compute_root_hash,
        rehash_leaf,
        require_intact_tree,
        tree_lock,
    )

    from belief_history import history_file_beside_tree, record_leaf_mutation

    if history_file is None:
        history_file = history_file_beside_tree(tree_path)

    count = 0
    with tree_lock(path=tree_path, strict_json=True) as tree:
        # A leaf whose stored hash is already wrong must not be re-signed.
        # Rehashing it would seal the tampered fields. The lock saves only
        # when this block returns, so a refusal leaves the file untouched.
        require_intact_tree(tree)
        # Captured before the fields are written. Schema 2 then rehashes,
        # so this value is the root being affirmed, not the post-rehash root.
        root_at_signing = compute_root_hash(tree)
        for branch_name, branch in tree.get("branches", {}).items():
            for leaf in branch.get("leaves", []):
                count += 1
                if leaf.get("signed") is True and "root_at_signing" in leaf:
                    continue
                assert_leaf_intact(leaf, branch_name)
                hash_before = leaf.get("hash", "")
                was_signed = bool(leaf.get("signed"))
                leaf["signed"] = True
                leaf["root_at_signing"] = root_at_signing
                rehash_leaf(leaf, branch_name)
                record_leaf_mutation(
                    tree, leaf, "signed", was_signed, True,
                    "back-sign leaves", hash_before,
                    history_file=history_file,
                )
    return count


def main():
    parser = argparse.ArgumentParser(
        description="Back-sign every leaf in a PCIS tree with the current root hash."
    )
    parser.add_argument("--tree", required=True, help="Path to tree.json")
    args = parser.parse_args()

    if not os.path.exists(args.tree):
        print(f"Error: tree file not found: {args.tree}", file=sys.stderr)
        sys.exit(1)

    try:
        count = back_sign_tree(args.tree)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    print(f"Back-signed {count} leaves in {args.tree}")


if __name__ == "__main__":
    main()
