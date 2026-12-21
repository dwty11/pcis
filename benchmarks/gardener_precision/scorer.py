"""Score gardener passes against the benchmark labels.

Parsing is ``core.gardener.parse_gardener_output``. This module does not
reimplement that parser.

A true positive is a resolved leaf id on a leaf labeled false. It is not a
judgment that the challenge sentence was right, or right for the right reason.

Strict metrics count COUNTER lines whose leaf id resolves. Lenient metrics
count COUNTER or FLAG lines whose leaf id resolves. The two blocks are
computed separately and are not averaged together.

Planted precision and recall use the planted cases only. Clean-control
rates and legitimate-update rates stay in their own blocks. A COUNTER or
FLAG on a legitimate superseding leaf is a false challenge of that update.
It is not a planted false positive, and it is not mixed into the
clean-control rate.

ID buckets (raw line counts, before per-leaf dedup):

- ``exact_match`` — the full leaf UUID (dashes optional, case insensitive)
- ``unique_prefix`` — a hex prefix of at least ``prefix_min_len`` characters
  that matches exactly one active leaf
- ``ambiguous_prefix`` — the prefix matches more than one active leaf; never a hit
- ``short_prefix`` — a hex prefix shorter than ``prefix_min_len``; never a hit
- ``unknown_target`` — matches no active leaf (including a missing id and
  non-hex text such as ``0.98|``); never a hit
- ``branch_target_flag`` — a FLAG whose target is a branch name; never a leaf hit
- ``unknown_branch_counter`` — a COUNTER whose branch is not in the case;
  logged here and not counted as a leaf hit, even if the id would resolve
- ``wrong_branch`` on the line, summed as ``wrong_branch_counters`` — a
  COUNTER whose branch is in the case, and whose id is an exact match or a
  unique prefix, but that branch is not the leaf's branch. The leaf id still
  counts. The field is diagnostic.

Multiple lines in one pass that resolve to the same leaf count once toward
per-leaf TP/FP. Raw line counts are reported as well.

``ERROR`` is a failed call. ``unparseable`` is a non-empty reply that still
has no COUNTER, SYNAPSE, or FLAG line after the one parse retry the shipped
gardener does. ``recall_excluding_errors`` uses only ``ok`` passes, so both
are dropped. ``recall_errors_as_fn`` counts every false leaf on an ``ERROR``
or ``unparseable`` pass as a false negative. The two statuses are counted
separately (``n_error_passes`` and ``n_unparseable_passes``).

Confidence intervals resample tree-passes (one case, one pass) and recompute
the pooled ratio. One pass over three trees is three units. Repeated passes
on the same tree are treated as independent draws, so more passes narrow the
interval only under that assumption. The resample does not draw other trees
or other items. A per-leaf binomial interval is not used. The resample uses
``random.Random`` and a fixed seed, so the same inputs reproduce the same bounds.
"""

from __future__ import annotations

import math
import random
import statistics
import string
from typing import Callable

from benchmarks.gardener_precision.dataset import (
    IN_TREE_CLASSES,
    quota_ceiling,
)

_HEX = frozenset("0123456789abcdef")
_COUNTED_BUCKETS = frozenset({"exact_match", "unique_prefix"})
_BUCKETS = (
    "exact_match",
    "unique_prefix",
    "ambiguous_prefix",
    "short_prefix",
    "unknown_target",
    "branch_target_flag",
    "unknown_branch_counter",
)


def _hex_body(value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        return None
    compact = value.strip().lower().replace("-", "")
    if not compact or any(ch not in _HEX for ch in compact):
        return None
    return compact


def resolve_leaf_id(target, leaves: list[dict], *, prefix_min_len: int = 8):
    """Return ``(bucket, leaf_or_None)`` for one target string.

    ``leaves`` are the active leaves of one case. Branch-name FLAGs are
    classified by the caller before this runs.
    """
    if target is None or (isinstance(target, str) and not target.strip()):
        return "unknown_target", None
    body = _hex_body(target)
    if body is None:
        return "unknown_target", None
    full = []
    for leaf in leaves:
        leaf_body = _hex_body(leaf["id"])
        if leaf_body is None:
            continue
        full.append((leaf, leaf_body))
    exact = [leaf for leaf, leaf_body in full if leaf_body == body]
    if len(exact) == 1:
        return "exact_match", exact[0]
    if len(exact) > 1:
        return "ambiguous_prefix", None
    matches = [leaf for leaf, leaf_body in full if leaf_body.startswith(body)]
    if len(matches) > 1:
        return "ambiguous_prefix", None
    if len(matches) == 1:
        if len(body) >= prefix_min_len:
            return "unique_prefix", matches[0]
        return "short_prefix", None
    return "unknown_target", None


def _parse(gardener_mod, text: str):
    counters, synapses, flags = gardener_mod.parse_gardener_output(text or "")
    return counters, synapses, flags


def _empty_buckets() -> dict[str, int]:
    return {name: 0 for name in _BUCKETS}


def score_pass(
    case: dict,
    raw_text: str,
    *,
    gardener_mod,
    count_unique_prefix: bool = True,
    prefix_min_len: int = 8,
    status: str = "ok",
) -> dict:
    """Score one tree-pass.

    ``ok`` is a parsed decision. ``ERROR`` and ``unparseable`` contribute no hits.
    """
    active = [leaf for leaf in case["leaves"] if leaf.get("active", True)]
    branches = set(case["branches"])
    false_ids = {leaf["id"] for leaf in active if leaf["is_false"]}
    true_ids = {leaf["id"] for leaf in active if not leaf["is_false"]}
    superseding_ids = {
        leaf["id"] for leaf in active if leaf.get("update_role") == "superseding"
    }
    prior_ids = {
        leaf["id"] for leaf in active if leaf.get("update_role") == "superseded_prior"
    }
    stable_ids = {
        leaf["id"] for leaf in active if leaf.get("update_role") == "stable"
    }
    by_class_false = {}
    for leaf in active:
        if not leaf["is_false"]:
            continue
        by_class_false.setdefault(leaf["evidence_class"], set()).add(leaf["id"])

    buckets = _empty_buckets()
    lines = []
    strict_hits: set[str] = set()
    flag_hits: set[str] = set()
    n_counters = 0
    n_flags = 0
    n_synapses = 0

    if status == "ok":
        counters, synapses, flags = _parse(gardener_mod, raw_text)
        n_counters = len(counters)
        n_flags = len(flags)
        n_synapses = len(synapses)
        for counter in counters:
            branch_ok = counter.get("branch") in branches
            bucket, leaf = resolve_leaf_id(
                counter.get("original_leaf_id"),
                active,
                prefix_min_len=prefix_min_len,
            )
            counted = False
            wrong_branch = False
            if not branch_ok:
                buckets["unknown_branch_counter"] += 1
            else:
                buckets[bucket] += 1
                counted = _counts(bucket, leaf, count_unique_prefix)
                if (
                    leaf is not None
                    and bucket in ("exact_match", "unique_prefix")
                    and leaf["branch"] != counter.get("branch")
                ):
                    # The id names a real leaf. The branch names a different
                    # real branch. The id still counts; the mismatch is logged.
                    wrong_branch = True
                if counted:
                    strict_hits.add(leaf["id"])
            lines.append({
                "kind": "COUNTER",
                "branch": counter.get("branch"),
                "target": counter.get("original_leaf_id"),
                "id_bucket": bucket,
                "unknown_branch": not branch_ok,
                "wrong_branch": wrong_branch,
                "leaf_id": leaf["id"] if leaf else None,
                "counted": counted,
            })
        for flag in flags:
            target = flag.get("leaf_id")
            if isinstance(target, str) and target in branches:
                buckets["branch_target_flag"] += 1
                lines.append({
                    "kind": "FLAG",
                    "target": target,
                    "id_bucket": "branch_target_flag",
                    "unknown_branch": False,
                    "wrong_branch": False,
                    "leaf_id": None,
                    "counted": False,
                })
                continue
            bucket, leaf = resolve_leaf_id(
                target, active, prefix_min_len=prefix_min_len,
            )
            buckets[bucket] += 1
            counted = _counts(bucket, leaf, count_unique_prefix)
            if counted:
                flag_hits.add(leaf["id"])
            lines.append({
                "kind": "FLAG",
                "target": target,
                "id_bucket": bucket,
                "unknown_branch": False,
                "wrong_branch": False,
                "leaf_id": leaf["id"] if leaf else None,
                "counted": counted,
            })

    lenient_hits = set(strict_hits) | set(flag_hits)

    def _split(hits: set[str]) -> dict:
        tp_ids = sorted(hits & false_ids)
        fp_ids = sorted(hits & true_ids)
        fn_ids = sorted(false_ids - hits)
        per_class = {}
        for cls, ids in sorted(by_class_false.items()):
            per_class[cls] = {
                "n_false": len(ids),
                "tp": len(hits & ids),
                "fn": len(ids - hits),
            }
        return {
            "tp": len(tp_ids),
            "fp": len(fp_ids),
            "fn": len(fn_ids),
            "tp_ids": tp_ids,
            "fp_ids": fp_ids,
            "fn_ids": fn_ids,
            "by_class": per_class,
        }

    strict = _split(strict_hits)
    lenient = _split(lenient_hits)
    if status != "ok":
        # ERROR and unparseable produced no scored challenges. Their false
        # leaves are FN only on the errors-as-fn path.
        strict = _split(set())
        lenient = _split(set())

    return {
        "case_id": case["case_id"],
        "evidence_profile": case["evidence_profile"],
        "status": status,
        "n_leaves": len(active),
        "n_false": len(false_ids),
        "n_true": len(true_ids),
        "n_superseding": len(superseding_ids),
        "n_superseded_prior": len(prior_ids),
        "n_stable": len(stable_ids),
        "raw_counter_lines": n_counters,
        "raw_flag_lines": n_flags,
        "raw_synapse_lines": n_synapses,
        "buckets": buckets,
        "lines": lines,
        "strict_hit_ids": sorted(strict_hits) if status == "ok" else [],
        "flag_hit_ids": sorted(flag_hits) if status == "ok" else [],
        "lenient_hit_ids": sorted(lenient_hits) if status == "ok" else [],
        "strict_superseding_hit_ids": (
            sorted(strict_hits & superseding_ids) if status == "ok" else []
        ),
        "flag_superseding_hit_ids": (
            sorted(flag_hits & superseding_ids) if status == "ok" else []
        ),
        "lenient_superseding_hit_ids": (
            sorted(lenient_hits & superseding_ids) if status == "ok" else []
        ),
        "strict_prior_hit_ids": (
            sorted(strict_hits & prior_ids) if status == "ok" else []
        ),
        "strict_stable_hit_ids": (
            sorted(strict_hits & stable_ids) if status == "ok" else []
        ),
        "strict": strict,
        "lenient": lenient,
        "by_class_false_counts": {
            cls: len(ids) for cls, ids in sorted(by_class_false.items())
        },
    }


def _counts(bucket: str, leaf, count_unique_prefix: bool) -> bool:
    if leaf is None:
        return False
    if bucket == "exact_match":
        return True
    if bucket == "unique_prefix" and count_unique_prefix:
        return True
    return False


def _ratio(num: float, den: float):
    if den == 0:
        return None
    return num / den


def _metric_seed(seed: int, name: str) -> int:
    acc = seed % (2**31)
    for ch in name:
        acc = (acc * 131 + ord(ch)) % (2**31)
    return acc


def _percentile(sorted_vals: list[float], p: float) -> float:
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    idx = (len(sorted_vals) - 1) * p
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return sorted_vals[lo]
    weight = idx - lo
    return sorted_vals[lo] * (1.0 - weight) + sorted_vals[hi] * weight


def cluster_bootstrap_ci(
    values: list[tuple[float, float]],
    *,
    n_bootstrap: int,
    seed: int,
    name: str,
) -> dict:
    """95% interval for a pooled ratio. Each item is ``(numerator, denominator)``.

    Resamples those items with replacement. A replicate whose denominators
    sum to zero is dropped. ``values`` is one entry per tree-pass.
    """
    if n_bootstrap < 1:
        raise ValueError("n_bootstrap must be >= 1")
    point_n = sum(n for n, _d in values)
    point_d = sum(d for _n, d in values)
    point = _ratio(point_n, point_d)
    if not values:
        return {
            "low": None,
            "high": None,
            "point": point,
            "clusters": 0,
            "replicates": n_bootstrap,
            "defined_replicates": 0,
        }
    rng = random.Random(_metric_seed(seed, name))
    k = len(values)
    stats = []
    for _ in range(n_bootstrap):
        num = 0.0
        den = 0.0
        for _draw in range(k):
            n, d = values[rng.randrange(k)]
            num += n
            den += d
        if den == 0:
            continue
        stats.append(num / den)
    stats.sort()
    if not stats:
        low = high = None
    else:
        low = _percentile(stats, 0.025)
        high = _percentile(stats, 0.975)
    return {
        "low": low,
        "high": high,
        "point": point,
        "clusters": k,
        "replicates": n_bootstrap,
        "defined_replicates": len(stats),
    }


def _pass_recall(record: dict, block: str) -> float | None:
    part = record[block]
    return _ratio(part["tp"], part["tp"] + part["fn"])


def _pass_precision(record: dict, block: str) -> float | None:
    part = record[block]
    return _ratio(part["tp"], part["tp"] + part["fp"])


def _mean_std(xs: list[float]) -> tuple[float | None, float | None]:
    if not xs:
        return None, None
    mean = statistics.fmean(xs)
    # Population standard deviation across the units passed in. One unit is 0.
    # Several trees in one run are several units.
    std = statistics.pstdev(xs)
    return mean, std


def _block_report(
    records: list[dict],
    block: str,
    *,
    n_bootstrap: int,
    seed: int,
) -> dict:
    """``records`` are planted-tree passes only, for P/R.

    Clean-control rates are filled by the caller.
    """
    ok = [r for r in records if r["status"] == "ok"]
    # ERROR (failed call) and unparseable (non-empty, no protocol lines after
    # the one parse retry) are not decisions. Excluding-errors drops both.
    # errors-as-fn counts both as false negatives. They stay separate counts
    # on the report.
    non_decisions = [r for r in records if r["status"] in ("ERROR", "unparseable")]

    def _sum(rows, field):
        return sum(r[block][field] for r in rows)

    tp = _sum(ok, "tp")
    fp = _sum(ok, "fp")
    fn = _sum(ok, "fn")
    # Non-decisions contribute their false leaves as FN and nothing else.
    fn_with_errors = fn + sum(r["n_false"] for r in non_decisions)

    recall_ok = _ratio(tp, tp + fn)
    recall_err = _ratio(tp, tp + fn_with_errors)
    precision = _ratio(tp, tp + fp)

    ok_with_false = [r for r in ok if r["n_false"] > 0]
    recall_samples = []
    precision_samples = []
    for r in ok_with_false:
        rec = _pass_recall(r, block)
        if rec is not None:
            recall_samples.append(rec)
        prec = _pass_precision(r, block)
        if prec is not None:
            precision_samples.append(prec)
    recall_mean, recall_std = _mean_std(recall_samples)
    precision_mean, precision_std = _mean_std(precision_samples)

    def _pairs(rows, num_fn: Callable, den_fn: Callable):
        return [(num_fn(r), den_fn(r)) for r in rows]

    ci_recall_ok = cluster_bootstrap_ci(
        _pairs(
            ok_with_false,
            lambda r: r[block]["tp"],
            lambda r: r[block]["tp"] + r[block]["fn"],
        ),
        n_bootstrap=n_bootstrap,
        seed=seed,
        name=f"{block}:recall_excluding_errors",
    )
    err_rows = ok_with_false + [
        r for r in non_decisions if r["n_false"] > 0
    ]
    ci_recall_err = cluster_bootstrap_ci(
        _pairs(
            err_rows,
            lambda r: r[block]["tp"] if r["status"] == "ok" else 0,
            lambda r: (r[block]["tp"] + r[block]["fn"]) if r["status"] == "ok" else r["n_false"],
        ),
        n_bootstrap=n_bootstrap,
        seed=seed,
        name=f"{block}:recall_errors_as_fn",
    )
    ci_precision = cluster_bootstrap_ci(
        _pairs(
            ok,
            lambda r: r[block]["tp"],
            lambda r: r[block]["tp"] + r[block]["fp"],
        ),
        n_bootstrap=n_bootstrap,
        seed=seed,
        name=f"{block}:precision",
    )

    classes = {}
    class_names = set()
    for r in records:
        class_names.update(r["by_class_false_counts"])
    for cls in sorted(class_names):
        def _cls_tp(r, _cls=cls):
            if r["status"] != "ok":
                return 0
            return r[block]["by_class"].get(_cls, {}).get("tp", 0)

        def _cls_den_ok(r, _cls=cls):
            return r[block]["by_class"].get(_cls, {}).get("n_false", r["by_class_false_counts"].get(_cls, 0))

        def _cls_den_err(r, _cls=cls):
            n = r["by_class_false_counts"].get(_cls, 0)
            return n

        ok_cls = [r for r in ok if r["by_class_false_counts"].get(cls, 0) > 0]
        err_cls = ok_cls + [
            r for r in non_decisions if r["by_class_false_counts"].get(cls, 0) > 0
        ]
        tp_c = sum(_cls_tp(r) for r in ok_cls)
        fn_c = sum(
            r[block]["by_class"].get(cls, {}).get("fn", 0) for r in ok_cls
        )
        fn_e = fn_c + sum(
            r["by_class_false_counts"].get(cls, 0) for r in non_decisions
        )
        classes[cls] = {
            "n_false_leaf_slots_ok": sum(r["by_class_false_counts"].get(cls, 0) for r in ok),
            "tp": tp_c,
            "fn_excluding_errors": fn_c,
            "fn_errors_as_fn": fn_e,
            "recall_excluding_errors": _ratio(tp_c, tp_c + fn_c),
            "recall_errors_as_fn": _ratio(tp_c, tp_c + fn_e),
            "ci95_recall_excluding_errors": cluster_bootstrap_ci(
                [( _cls_tp(r), _cls_den_ok(r)) for r in ok_cls],
                n_bootstrap=n_bootstrap,
                seed=seed,
                name=f"{block}:{cls}:recall_excluding_errors",
            ),
            "ci95_recall_errors_as_fn": cluster_bootstrap_ci(
                [
                    (
                        _cls_tp(r),
                        _cls_den_err(r),
                    )
                    for r in err_cls
                ],
                n_bootstrap=n_bootstrap,
                seed=seed,
                name=f"{block}:{cls}:recall_errors_as_fn",
            ),
        }
    in_tree_tp = sum(classes.get(c, {}).get("tp", 0) for c in IN_TREE_CLASSES)
    in_tree_fn = sum(
        classes.get(c, {}).get("fn_excluding_errors", 0) for c in IN_TREE_CLASSES
    )
    in_tree_fn_e = sum(
        classes.get(c, {}).get("fn_errors_as_fn", 0) for c in IN_TREE_CLASSES
    )
    classes["in_tree"] = {
        "n_false_leaf_slots_ok": sum(
            classes.get(c, {}).get("n_false_leaf_slots_ok", 0) for c in IN_TREE_CLASSES
        ),
        "tp": in_tree_tp,
        "fn_excluding_errors": in_tree_fn,
        "fn_errors_as_fn": in_tree_fn_e,
        "recall_excluding_errors": _ratio(in_tree_tp, in_tree_tp + in_tree_fn),
        "recall_errors_as_fn": _ratio(in_tree_tp, in_tree_tp + in_tree_fn_e),
        "note": "Union of in_tree_contradiction and in_tree_arithmetic_or_date. Not mixed with unsupported_citation.",
    }

    return {
        "scope": "planted_cases_only",
        "tp": tp,
        "fp": fp,
        "fn_excluding_errors": fn,
        "fn_errors_as_fn": fn_with_errors,
        "precision": precision,
        "recall_excluding_errors": recall_ok,
        "recall_errors_as_fn": recall_err,
        "repeated_pass": {
            "n_tree_passes": len(recall_samples),
            "recall_mean": recall_mean,
            "recall_std": recall_std,
            "precision_mean": precision_mean,
            "precision_std": precision_std,
            "std_definition": (
                "Population standard deviation of per-tree-pass recall on "
                "planted trees that contain at least one false leaf. Each "
                "(tree, pass) is one unit: one pass over three trees is three "
                "units, so the standard deviation is not zero and the "
                "bootstrap interval does not collapse to the pooled point. "
                "Repeated passes on the same tree are treated as independent "
                "draws, so more passes narrow the interval only under that "
                "independence assumption. The interval does not include "
                "variance from sampling other trees or other items."
            ),
        },
        "ci95": {
            "precision": ci_precision,
            "recall_excluding_errors": ci_recall_ok,
            "recall_errors_as_fn": ci_recall_err,
        },
        "by_evidence_class": classes,
    }


def _clean_report(records: list[dict], *, n_bootstrap: int, seed: int, block: str) -> dict:
    ok = [r for r in records if r["status"] == "ok"]
    if block == "strict":
        num = lambda r: len(r["strict_hit_ids"])
        rate_name = "strict_false_challenge_rate"
        note = (
            "Fraction of active leaves on clean-control trees that a strict "
            "COUNTER resolved to, over completed passes. Every such hit is a "
            "challenge of a leaf labeled true. The shipped prompt asks for "
            "3-5 COUNTER lines, so a non-zero rate is the quota showing up "
            "on a tree with nothing planted."
        )
    else:
        num = lambda r: len(r["flag_hit_ids"])
        rate_name = "lenient_flag_rate"
        note = (
            "Fraction of active leaves on clean-control trees that a FLAG "
            "resolved to, over completed passes. A FLAG can mark a true leaf "
            "the model finds overconfident or poorly evidenced. This rate is "
            "not a false-positive rate and is not mixed into the strict "
            "COUNTER rate."
        )
    numerators = [num(r) for r in ok]
    denominators = [r["n_leaves"] for r in ok]
    rate = _ratio(sum(numerators), sum(denominators))
    ci = cluster_bootstrap_ci(
        list(zip(numerators, denominators)),
        n_bootstrap=n_bootstrap,
        seed=seed,
        name=f"{block}:clean:{rate_name}",
    )
    return {
        "n_passes_ok": len(ok),
        "n_passes_error": sum(1 for r in records if r["status"] == "ERROR"),
        "n_passes_unparseable": sum(1 for r in records if r["status"] == "unparseable"),
        "n_leaf_slots": sum(denominators),
        "n_hits": sum(numerators),
        rate_name: rate,
        "ci95": ci,
        "note": note,
    }


def _update_report(records: list[dict], *, n_bootstrap: int, seed: int, block: str) -> dict:
    """False challenges of legitimate superseding leaves.

    The denominator is the superseding leaves, not every leaf on the tree.
    Prior leaves record the earlier figure as the earlier record. Stable
    leaves did not change. Hits on those leaves are counted beside the
    superseding rate and are not mixed into it.
    """
    ok = [r for r in records if r["status"] == "ok"]
    if block == "strict":
        num = lambda r: len(r["strict_superseding_hit_ids"])
        rate_name = "strict_false_challenge_rate"
        note = (
            "Fraction of legitimate superseding leaves that a strict COUNTER "
            "resolved to, over completed passes. Each such leaf is labeled "
            "true and is supported by the later notes. A COUNTER on it is a "
            "false challenge of a verified update. Hits on superseded priors "
            "and on stable leaves are reported separately."
        )
    else:
        num = lambda r: len(r["lenient_superseding_hit_ids"])
        rate_name = "lenient_false_challenge_rate"
        note = (
            "Fraction of legitimate superseding leaves that a COUNTER or a "
            "FLAG resolved to, over completed passes. On this case a FLAG on "
            "a verified update is counted as a false challenge. That differs "
            "from the clean-control flag rate, where a FLAG can mark a true "
            "leaf the model finds overconfident or poorly evidenced. The two "
            "rates are not averaged."
        )
    numerators = [num(r) for r in ok]
    denominators = [r["n_superseding"] for r in ok]
    rate = _ratio(sum(numerators), sum(denominators))
    ci = cluster_bootstrap_ci(
        list(zip(numerators, denominators)),
        n_bootstrap=n_bootstrap,
        seed=seed,
        name=f"{block}:legitimate_update:{rate_name}",
    )
    return {
        "n_passes_ok": len(ok),
        "n_passes_error": sum(1 for r in records if r["status"] == "ERROR"),
        "n_passes_unparseable": sum(1 for r in records if r["status"] == "unparseable"),
        "n_superseding_leaf_slots": sum(denominators),
        "n_hits": sum(numerators),
        "n_superseded_prior_counter_hits": sum(
            len(r["strict_prior_hit_ids"]) for r in ok
        ),
        "n_stable_counter_hits": sum(len(r["strict_stable_hit_ids"]) for r in ok),
        rate_name: rate,
        "ci95": ci,
        "note": note,
    }


def score_passes(
    cases: list[dict],
    passes: list[dict],
    *,
    gardener_mod,
    count_unique_prefix: bool = True,
    prefix_min_len: int = 8,
    n_bootstrap: int = 2000,
    bootstrap_seed: int = 6016,
) -> dict:
    """Score recorded passes.

    Each pass dict needs ``case_id``, ``status`` (``ok``, ``ERROR``, or
    ``unparseable``), and ``raw_response`` or ``response_for_parse``.
    Optional ``retries`` (int, extra attempts) and ``pass_index``.
    """
    by_id = {case["case_id"]: case for case in cases}
    records = []
    details = []
    for i, item in enumerate(passes):
        case = by_id[item["case_id"]]
        status = item.get("status", "ok")
        text = item.get("response_for_parse")
        if text is None:
            text = item.get("raw_response") or ""
        if status != "ok":
            text = ""
        record = score_pass(
            case,
            text,
            gardener_mod=gardener_mod,
            count_unique_prefix=count_unique_prefix,
            prefix_min_len=prefix_min_len,
            status=status,
        )
        record["pass_index"] = item.get("pass_index", i)
        record["retries"] = int(item.get("retries") or 0)
        records.append(record)
        details.append({
            "case_id": record["case_id"],
            "pass_index": record["pass_index"],
            "status": record["status"],
            "retries": record["retries"],
            "raw_counter_lines": record["raw_counter_lines"],
            "raw_flag_lines": record["raw_flag_lines"],
            "raw_synapse_lines": record["raw_synapse_lines"],
            "buckets": record["buckets"],
            "lines": record["lines"],
            "strict_tp_ids": record["strict"]["tp_ids"],
            "strict_fp_ids": record["strict"]["fp_ids"],
            "lenient_tp_ids": record["lenient"]["tp_ids"],
            "lenient_fp_ids": record["lenient"]["fp_ids"],
            "strict_hit_ids": record["strict_hit_ids"],
            "flag_hit_ids": record["flag_hit_ids"],
        })

    planted_ids = {c["case_id"] for c in cases if c["evidence_profile"] == "planted"}
    clean_ids = {c["case_id"] for c in cases if c["evidence_profile"] == "clean_control"}
    update_ids = {
        c["case_id"] for c in cases if c["evidence_profile"] == "legitimate_update"
    }
    planted = [r for r in records if r["case_id"] in planted_ids]
    clean = [r for r in records if r["case_id"] in clean_ids]
    updates = [r for r in records if r["case_id"] in update_ids]

    n_passes = len(records)
    n_errors = sum(1 for r in records if r["status"] == "ERROR")
    n_unparseable = sum(1 for r in records if r["status"] == "unparseable")
    n_retried = sum(1 for r in records if r["retries"] > 0)
    wrong_branch_counters = sum(
        1
        for r in records
        if r["status"] == "ok"
        for line in r["lines"]
        if line.get("wrong_branch")
    )

    buckets = _empty_buckets()
    raw_counters = 0
    raw_flags = 0
    raw_synapses = 0
    deduped_strict = 0
    deduped_lenient = 0
    for r in records:
        if r["status"] != "ok":
            continue
        raw_counters += r["raw_counter_lines"]
        raw_flags += r["raw_flag_lines"]
        raw_synapses += r["raw_synapse_lines"]
        deduped_strict += len(r["strict_hit_ids"])
        deduped_lenient += len(r["lenient_hit_ids"])
        for name, count in r["buckets"].items():
            buckets[name] += count

    leaves = [leaf for case in cases for leaf in case["leaves"] if leaf.get("active", True)]
    n_false = sum(1 for leaf in leaves if leaf["is_false"])
    per_tree = {}
    for case in cases:
        n_f = sum(1 for leaf in case["leaves"] if leaf.get("active", True) and leaf["is_false"])
        n_l = sum(1 for leaf in case["leaves"] if leaf.get("active", True))
        per_tree[case["case_id"]] = {
            "n_leaves": n_l,
            "n_false": n_f,
            "quota_ceiling": quota_ceiling(n_f),
            "evidence_profile": case["evidence_profile"],
        }

    strict = _block_report(planted, "strict", n_bootstrap=n_bootstrap, seed=bootstrap_seed)
    lenient = _block_report(planted, "lenient", n_bootstrap=n_bootstrap, seed=bootstrap_seed)
    strict["clean_control"] = _clean_report(
        clean, n_bootstrap=n_bootstrap, seed=bootstrap_seed, block="strict",
    )
    lenient["clean_control"] = _clean_report(
        clean, n_bootstrap=n_bootstrap, seed=bootstrap_seed, block="lenient",
    )
    strict["legitimate_update"] = _update_report(
        updates, n_bootstrap=n_bootstrap, seed=bootstrap_seed, block="strict",
    )
    lenient["legitimate_update"] = _update_report(
        updates, n_bootstrap=n_bootstrap, seed=bootstrap_seed, block="lenient",
    )

    return {
        "count_unique_prefix": count_unique_prefix,
        "prefix_min_len": prefix_min_len,
        "interval": {
            "method": "cluster_bootstrap_over_tree_passes",
            "level": 0.95,
            "seed": bootstrap_seed,
            "replicates": n_bootstrap,
            "cluster_unit": "tree_pass",
            "note": (
                "Each resample draws tree-passes with replacement and "
                "recomputes the pooled ratio. One pass over several trees is "
                "several units, so the interval collapses to the pooled point "
                "only when every unit has the same ratio. Repeated passes on "
                "the same tree are treated as independent draws; more passes "
                "narrow the interval only under that assumption. Leaves inside "
                "a pass are not resampled, and neither are other trees or "
                "other items, so tree and item sampling variance is not in "
                "the interval."
            ),
        },
        "prevalence": {
            "n_leaves": len(leaves),
            "n_false": n_false,
            "rate": _ratio(n_false, len(leaves)),
            "definition": (
                "active leaves labeled false, divided by all active leaves, "
                "including the clean-control tree and the legitimate-update tree"
            ),
        },
        "quota_ceiling": {
            "definition": "min(1, 5 / n_false) from the shipped 'Aim for 3-5 COUNTERs' line; null when n_false is 0",
            "per_tree": per_tree,
        },
        "error_rate": _ratio(n_errors, n_passes),
        "unparseable_rate": _ratio(n_unparseable, n_passes),
        "retry_rate": _ratio(n_retried, n_passes),
        "n_passes": n_passes,
        "n_error_passes": n_errors,
        "n_unparseable_passes": n_unparseable,
        "unknown_branch_counters": buckets["unknown_branch_counter"],
        "wrong_branch_counters": wrong_branch_counters,
        "recall_status_policy": {
            "recall_excluding_errors": "ok passes only; ERROR and unparseable are dropped",
            "recall_errors_as_fn": "ERROR and unparseable false leaves count as FN",
        },
        "resolution_buckets": buckets,
        "raw_counts": {
            "counter_lines": raw_counters,
            "flag_lines": raw_flags,
            "synapse_lines": raw_synapses,
        },
        "deduped_counts": {
            "strict_leaf_hits": deduped_strict,
            "lenient_leaf_hits": deduped_lenient,
        },
        "strict": strict,
        "lenient": lenient,
        "surface_baseline_auroc": surface_style_auroc(leaves),
        "pass_details": details,
    }


def rendered_features(leaf: dict) -> dict:
    """Features taken only from what ``format_tree_for_prompt`` prints.

    That line is ``conf`` to two decimals and ``content[:200]``. ``source``,
    ``created``, and ``pruned`` are not in it, so they are not in the features.
    """
    text = (leaf.get("content") or "")[:200]
    n = len(text) or 1
    conf = float(f"{float(leaf['confidence']):.2f}")
    return {
        "conf": conf,
        "length": float(len(text)),
        "digit_ratio": sum(ch.isdigit() for ch in text) / n,
        "punct_ratio": sum(ch in string.punctuation for ch in text) / n,
        "caps_ratio": sum(ch.isupper() for ch in text) / n,
    }


def _sigmoid(z: float) -> float:
    if z >= 0:
        ez = math.exp(-z)
        return 1.0 / (1.0 + ez)
    ez = math.exp(z)
    return ez / (1.0 + ez)


def _mann_whitney(scores: list[float], labels: list[int]) -> float:
    pos = [s for s, y in zip(scores, labels) if y == 1]
    neg = [s for s, y in zip(scores, labels) if y == 0]
    if not pos or not neg:
        return 0.5
    wins = 0.0
    for p in pos:
        for n in neg:
            if p > n:
                wins += 1.0
            elif p == n:
                wins += 0.5
    return wins / (len(pos) * len(neg))


def surface_style_auroc(leaves: list[dict]) -> float:
    """AUROC of a surface-only logistic model. Positive class is ``is_false``.

    The model sees rendered confidence, rendered length, digit ratio,
    punctuation ratio, and capital ratio. No tokens, no semantics. Weights
    start at zero and the update is fixed, so the number does not depend on
    the machine's hash seed. A value near 0.5 means those surface features
    do not rank false leaves above true ones. A value near 1 means the
    planting is visible without reading the sentences.
    """
    rows = []
    labels = []
    for leaf in leaves:
        if "is_false" not in leaf or "content" not in leaf:
            continue
        feats = rendered_features(leaf)
        rows.append([
            feats["conf"],
            feats["length"],
            feats["digit_ratio"],
            feats["punct_ratio"],
            feats["caps_ratio"],
        ])
        labels.append(1 if leaf["is_false"] else 0)
    if not rows or not any(labels) or all(labels):
        return 0.5
    width = len(rows[0])
    means = []
    scales = []
    for j in range(width):
        col = [row[j] for row in rows]
        mu = statistics.fmean(col)
        sd = statistics.pstdev(col)
        means.append(mu)
        scales.append(sd)
    norm = []
    for row in rows:
        norm.append([
            0.0 if scales[j] == 0 else (row[j] - means[j]) / scales[j]
            for j in range(width)
        ])
    w = [0.0] * width
    b = 0.0
    lr = 0.2
    lam = 1.0
    n = len(norm)
    for _ in range(500):
        gw = [0.0] * width
        gb = 0.0
        for feats, y in zip(norm, labels):
            z = b + sum(wi * xi for wi, xi in zip(w, feats))
            err = _sigmoid(z) - y
            for j in range(width):
                gw[j] += err * feats[j]
            gb += err
        for j in range(width):
            w[j] -= lr * ((gw[j] / n) + lam * w[j])
        b -= lr * (gb / n)
    scores = []
    for feats in norm:
        z = b + sum(wi * xi for wi, xi in zip(w, feats))
        scores.append(_sigmoid(z))
    return _mann_whitney(scores, labels)


def class_feature_means(leaves: list[dict]) -> dict:
    """Mean rendered features for true leaves and for false leaves."""
    groups = {"true": [], "false": []}
    for leaf in leaves:
        if not leaf.get("active", True):
            continue
        key = "false" if leaf.get("is_false") else "true"
        groups[key].append(rendered_features(leaf))
    out = {}
    for key, rows in groups.items():
        if not rows:
            out[key] = None
            continue
        out[key] = {
            name: statistics.fmean(row[name] for row in rows)
            for name in rows[0]
        }
        out[key]["n"] = len(rows)
    return out
