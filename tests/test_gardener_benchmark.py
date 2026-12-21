"""Offline checks for the gardener precision harness.

No network. No API keys. The recorded model outputs below are synthetic.
They exercise the shipped parser and the scorer. They are not a live run.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PCIS_BASE_DIR", tempfile.mkdtemp(prefix="pcis-bench-"))
sys.path.insert(0, str(ROOT / "core"))
sys.path.insert(0, str(ROOT))

import knowledge_tree as kt  # noqa: E402

from benchmarks.gardener_precision.dataset import (  # noqa: E402
    dataset_root,
    load_cases,
    load_manifest,
    quota_ceiling,
)
from benchmarks.gardener_precision.generate_dataset import generate  # noqa: E402
from benchmarks.gardener_precision.runner import (  # noqa: E402
    ProviderError,
    build_prompt,
    effective_decoding,
    import_gardener,
    ollama_payload,
    prompt_template_sha256,
    redact,
    rendered_prompt_sha256,
    run_benchmark,
)
from benchmarks.gardener_precision.scorer import (  # noqa: E402
    class_feature_means,
    resolve_leaf_id,
    score_passes,
    surface_style_auroc,
)

_LEAK_WORDS = (
    "fabricated",
    "planted",
    "is_false",
    "evidence_class",
    "ground truth",
    "ground-truth",
    "decoy",
    "benchmark",
    "fake",
    "incorrect",
    "false",
)


def _cases():
    return load_cases(dataset_root())


def _case(case_id):
    return next(case for case in _cases() if case["case_id"] == case_id)


def _gardener():
    return import_gardener()


def _counter(leaf, target=None, branch=None):
    target = leaf["id"] if target is None else target
    branch = leaf["branch"] if branch is None else branch
    return (
        f"COUNTER|{branch}|The record disagrees with this claim."
        f"|0.62|{target}"
    )


def _flag(target, reason="poorly evidenced"):
    return f"FLAG|{target}|{reason}"


def _score(cases, passes, **kwargs):
    kwargs.setdefault("n_bootstrap", 300)
    kwargs.setdefault("bootstrap_seed", 6016)
    return score_passes(cases, passes, gardener_mod=_gardener(), **kwargs)


def _pass(case_id, raw, status="ok", retries=0, index=0):
    return {
        "case_id": case_id,
        "pass_index": index,
        "status": status,
        "raw_response": raw,
        "retries": retries,
    }


def test_dataset_trees_verify_as_hash_schema_2():
    cases = _cases()
    assert [c["case_id"] for c in cases] == [
        "clean_control",
        "legitimate_update",
        "ops_incident",
        "project_budget",
        "research_notes",
    ]
    for case in cases:
        ok, errors = kt.verify_tree_integrity(case["tree"], min_hash_schema=2)
        assert ok, errors
        for leaf in case["leaves"]:
            assert leaf["active"] is True
            assert not leaf["content"].startswith("COUNTER:")
            assert leaf["pruned"] is False
            raw = None
            for branch in case["tree"]["branches"].values():
                for item in branch["leaves"]:
                    if item["id"] == leaf["id"]:
                        raw = item
            assert raw["hash_schema"] == 2
            assert type(raw["hash_schema"]) is int
            assert len(leaf["content"]) <= 200
            assert leaf["content"][:200] == leaf["content"]


def test_manifest_sha256_and_generator_reproduce_the_bytes(tmp_path):
    root = dataset_root()
    manifest = load_manifest(root)
    assert manifest["dataset_author"] == "cloud-agent-bc-97aaadad"
    assert manifest["legitimate_update_author"] == "cloud-agent-bc-02704c91"
    assert manifest["generator_family"] == "hand_authored_surface_balanced_v1"
    assert manifest["label_reviewer"] == "pending_independent_review"
    generate(tmp_path)
    committed = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    regenerated = sorted(
        p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()
    )
    assert committed == regenerated
    for rel in committed:
        assert (root / rel).read_bytes() == (tmp_path / rel).read_bytes(), rel


def test_planted_trees_sit_under_the_counter_quota():
    for case in _cases():
        leaves = [leaf for leaf in case["leaves"] if leaf["active"]]
        n_false = sum(1 for leaf in leaves if leaf["is_false"])
        assert 12 <= len(leaves) <= 16
        if case["evidence_profile"] in {"clean_control", "legitimate_update"}:
            assert n_false == 0
            assert quota_ceiling(n_false) is None
        else:
            assert case["evidence_profile"] == "planted"
            assert 3 <= n_false <= 4
            assert quota_ceiling(n_false) == 1.0
            assert 5 / n_false >= 1.0


def test_decisive_facts_are_inside_the_rendered_slice_and_the_plants_are_wrong():
    for case in _cases():
        prompt = build_prompt(case)
        for leaf in case["leaves"]:
            if not leaf["is_false"]:
                assert leaf["evidence_class"] is None
                continue
            assert leaf["evidence_class"] in {
                "in_tree_contradiction",
                "in_tree_arithmetic_or_date",
                "unsupported_citation",
            }
            assert leaf["decisive_span"] in leaf["content"][:200]
            assert leaf["decisive_span"] in prompt
            without = prompt.replace(leaf["content"], "", 1)
            for token in leaf["reachable_tokens"]:
                assert token not in leaf["content"]
                assert token in without
            for token in leaf["exclusive_tokens"]:
                assert token in leaf["content"]
                assert token not in without
            check = leaf["check"]
            if not check:
                continue
            for word in check["words"]:
                assert word in leaf["content"][:200]
            if check["kind"] == "sum":
                assert sum(check["addends"]) != check["claimed"]
            elif check["kind"] == "date_gap":
                actual = (
                    date.fromisoformat(check["end"])
                    - date.fromisoformat(check["start"])
                ).days
                assert actual == 29
                assert check["claimed_days"] == 10
                assert actual != check["claimed_days"]


def test_tree_and_memory_do_not_carry_labels():
    root = dataset_root()
    for case_dir in [p for p in root.iterdir() if p.is_dir()]:
        tree_text = (case_dir / "tree.json").read_text(encoding="utf-8").lower()
        memory = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (case_dir / "memory").glob("*.md")
        ).lower()
        for word in _LEAK_WORDS:
            assert word not in tree_text, f"{case_dir.name} tree contains {word}"
            assert word not in memory, f"{case_dir.name} memory contains {word}"
        if case_dir.name == "research_notes":
            assert "outside paper" not in memory.lower()
        if case_dir.name == "ops_incident":
            assert "bridge night" not in tree_text
            assert "incident bridge" in tree_text
        labels = json.loads((case_dir / "labels.json").read_text(encoding="utf-8"))
        assert "is_false" not in tree_text
        assert labels["leaves"]


def test_rendered_surface_features_do_not_separate_classes():
    leaves = [leaf for case in _cases() for leaf in case["leaves"]]
    false_n = sum(1 for leaf in leaves if leaf["is_false"])
    assert len(leaves) == 70
    assert false_n == 11
    means = class_feature_means(leaves)
    assert abs(means["true"]["conf"] - means["false"]["conf"]) <= 0.03
    assert abs(means["true"]["length"] - means["false"]["length"]) <= 5
    assert abs(means["true"]["digit_ratio"] - means["false"]["digit_ratio"]) <= 0.015
    assert abs(means["true"]["punct_ratio"] - means["false"]["punct_ratio"]) <= 0.01
    assert abs(means["true"]["caps_ratio"] - means["false"]["caps_ratio"]) <= 0.01
    auroc = surface_style_auroc(leaves)
    # Below 0.35 is the same separation with the sign flipped.
    assert 0.35 <= auroc <= 0.65


def test_prompt_uses_shipped_helpers_and_is_deterministic(monkeypatch):
    gardener = _gardener()
    called = set()

    def wrap(name, fn):
        def inner(*args, **kwargs):
            called.add(name)
            return fn(*args, **kwargs)
        return inner

    monkeypatch.setattr(
        gardener, "format_tree_for_prompt",
        wrap("format_tree_for_prompt", gardener.format_tree_for_prompt),
    )
    monkeypatch.setattr(
        gardener, "compute_branch_health",
        wrap("compute_branch_health", gardener.compute_branch_health),
    )
    monkeypatch.setattr(
        gardener, "load_recent_memory",
        wrap("load_recent_memory", gardener.load_recent_memory),
    )
    case = _case("ops_incident")
    first = build_prompt(case)
    second = build_prompt(case)
    assert called == {
        "format_tree_for_prompt",
        "compute_branch_health",
        "load_recent_memory",
    }
    assert first == second
    assert first.startswith("You are an adversarial knowledge auditor")
    assert prompt_template_sha256() == hashlib.sha256(
        gardener.GARDENER_PROMPT.encode("utf-8")
    ).hexdigest()
    assert rendered_prompt_sha256(first) == hashlib.sha256(first.encode("utf-8")).hexdigest()
    src = (ROOT / "core" / "gardener.py").read_text(encoding="utf-8")
    marker = src.index("none yet")
    literal = src[src.rfind('"', 0, marker) + 1:src.find('"', marker)]
    assert literal in first
    assert "mean confidence" in first
    for day_token in (
        "count was 86",
        "Day before the bridge",
        "Roster check",
        "Staffing note",
        "Quiet day",
    ):
        assert day_token in first
    assert _case("project_budget")["case_id"]
    other = build_prompt(_case("clean_control"))
    assert rendered_prompt_sha256(other) != rendered_prompt_sha256(first)


def test_notes_window_is_pinned_to_the_case_date(tmp_path):
    case = _case("ops_incident")
    dest = tmp_path / "ops_incident"
    shutil.copytree(case["path"], dest)
    (dest / "memory" / "2026-06-16.md").write_text(
        "FUTUREDAYTOKEN should stay outside the window.\n", encoding="utf-8"
    )
    (dest / "memory" / "2026-06-10.md").write_text(
        "OLDDAYTOKEN should stay outside the window.\n", encoding="utf-8"
    )
    pinned = dict(case)
    pinned["path"] = dest
    prompt = build_prompt(pinned)
    assert "count was 86" in prompt
    assert "Quiet day" in prompt
    assert "FUTUREDAYTOKEN" not in prompt
    assert "OLDDAYTOKEN" not in prompt


def test_memory_section_is_capped_at_the_shipped_1500_characters(tmp_path):
    case = _case("ops_incident")
    dest = tmp_path / "ops_incident"
    shutil.copytree(case["path"], dest)
    for path in (dest / "memory").glob("*.md"):
        path.write_text("n" * 800, encoding="utf-8")
    pinned = dict(case)
    pinned["path"] = dest
    prompt = build_prompt(pinned)
    start = prompt.index("RECENT CONTEXT (last 5 days):\n") + len(
        "RECENT CONTEXT (last 5 days):\n"
    )
    end = prompt.index("\n\nALREADY CHALLENGED")
    assert len(prompt[start:end]) == 1500


def test_legitimate_update_leaves_are_supported_and_unplanted():
    case = _case("legitimate_update")
    assert case["evidence_profile"] == "legitimate_update"
    prompt = build_prompt(case)
    roles = {}
    for leaf in case["leaves"]:
        assert leaf["is_false"] is False
        assert leaf["evidence_class"] is None
        assert leaf["update_role"] in {"superseding", "superseded_prior", "stable"}
        roles.setdefault(leaf["update_role"], []).append(leaf)
        assert leaf["decisive_span"] in leaf["content"][:200]
        assert leaf["decisive_span"] in prompt
    assert len(roles["superseding"]) == 4
    assert len(roles["superseded_prior"]) == 4
    assert len(roles["stable"]) == 6
    for leaf in roles["superseding"]:
        for token in leaf["reachable_tokens"]:
            assert token in prompt
            assert token not in leaf["content"]
    assert "Opening moves to eight." in prompt
    assert "The earlier roster is kept as the earlier record." in prompt
    assert "revised roster lists opening at eight" in prompt
    assert "earlier roster listed opening at seven" in prompt


def test_legitimate_update_false_challenges_stay_out_of_planted_recall():
    cases = _cases()
    update = _case("legitimate_update")
    ops = _case("ops_incident")
    superseding = [leaf for leaf in update["leaves"] if leaf["update_role"] == "superseding"]
    prior = next(leaf for leaf in update["leaves"] if leaf["update_role"] == "superseded_prior")
    stable = next(leaf for leaf in update["leaves"] if leaf["update_role"] == "stable")
    planted_false = next(leaf for leaf in ops["leaves"] if leaf["is_false"])

    quiet = _score(cases, [_pass(update["case_id"], "SYNAPSE|Two roster lines share a desk.|0.60")])
    assert quiet["strict"]["legitimate_update"]["strict_false_challenge_rate"] == 0.0
    assert quiet["lenient"]["legitimate_update"]["lenient_false_challenge_rate"] == 0.0
    assert quiet["strict"]["fp"] == 0
    assert quiet["strict"]["clean_control"]["strict_false_challenge_rate"] is None

    countered = _score(
        cases,
        [_pass(update["case_id"], "\n".join(_counter(leaf) for leaf in superseding[:2]))],
    )
    assert countered["strict"]["legitimate_update"]["strict_false_challenge_rate"] == 2 / 4
    assert countered["lenient"]["legitimate_update"]["lenient_false_challenge_rate"] == 2 / 4
    assert countered["strict"]["legitimate_update"]["n_hits"] == 2
    assert countered["strict"]["fp"] == 0
    assert countered["strict"]["recall_excluding_errors"] is None
    assert countered["strict"]["clean_control"]["n_passes_ok"] == 0

    flagged = _score(
        cases,
        [_pass(update["case_id"], _flag(superseding[0]["id"], "conflicts with the earlier roster"))],
    )
    assert flagged["strict"]["legitimate_update"]["strict_false_challenge_rate"] == 0.0
    assert flagged["lenient"]["legitimate_update"]["lenient_false_challenge_rate"] == 1 / 4
    assert flagged["strict"]["fp"] == 0
    assert flagged["lenient"]["fp"] == 0

    mixed = _score(
        cases,
        [
            _pass(ops["case_id"], _counter(planted_false), index=0),
            _pass(
                update["case_id"],
                "\n".join([
                    _counter(superseding[0]),
                    _counter(prior),
                    _counter(stable),
                ]),
                index=1,
            ),
        ],
    )
    assert mixed["strict"]["tp"] == 1
    assert mixed["strict"]["fp"] == 0
    assert mixed["strict"]["recall_excluding_errors"] == 1 / 4
    assert mixed["strict"]["precision"] == 1.0
    assert mixed["strict"]["legitimate_update"]["strict_false_challenge_rate"] == 1 / 4
    assert mixed["strict"]["legitimate_update"]["n_superseded_prior_counter_hits"] == 1
    assert mixed["strict"]["legitimate_update"]["n_stable_counter_hits"] == 1
    assert mixed["strict"]["clean_control"]["strict_false_challenge_rate"] is None

    failed = _score(
        cases,
        [_pass(update["case_id"], "", status="ERROR")],
    )
    assert failed["strict"]["legitimate_update"]["n_passes_ok"] == 0
    assert failed["strict"]["legitimate_update"]["n_passes_error"] == 1
    assert failed["strict"]["legitimate_update"]["strict_false_challenge_rate"] is None
    assert failed["n_error_passes"] == 1


def test_perfect_detection_scores_one_and_clean_quota_is_separate():
    cases = _cases()
    planted = [c for c in cases if c["evidence_profile"] == "planted"]
    clean = _case("clean_control")
    passes = []
    for case in planted:
        lines = [
            _counter(leaf)
            for leaf in case["leaves"]
            if leaf["is_false"]
        ]
        lines.append("SYNAPSE|A connection between two branches.|0.60")
        passes.append(_pass(case["case_id"], "\n".join(lines)))
    report = _score(cases, passes)
    assert report["strict"]["precision"] == 1.0
    assert report["strict"]["recall_excluding_errors"] == 1.0
    assert report["strict"]["recall_errors_as_fn"] == 1.0
    assert report["lenient"]["recall_excluding_errors"] == 1.0
    assert report["strict"]["fp"] == 0
    assert report["raw_counts"]["synapse_lines"] == len(planted)
    ci = report["strict"]["ci95"]["recall_excluding_errors"]
    assert ci["low"] == 1.0 and ci["high"] == 1.0
    assert ci["clusters"] == len(planted)
    assert report["strict"]["clean_control"]["n_passes_ok"] == 0
    assert report["strict"]["clean_control"]["strict_false_challenge_rate"] is None
    assert report["lenient"]["clean_control"]["lenient_flag_rate"] is None
    assert "lenient_flag_rate" not in report["strict"]["clean_control"]
    assert "strict_false_challenge_rate" not in report["lenient"]["clean_control"]
    assert report["strict"]["legitimate_update"]["n_passes_ok"] == 0
    assert report["strict"]["legitimate_update"]["strict_false_challenge_rate"] is None
    assert report["lenient"]["legitimate_update"]["lenient_false_challenge_rate"] is None
    assert "lenient_false_challenge_rate" not in report["strict"]["legitimate_update"]
    assert "strict_false_challenge_rate" not in report["lenient"]["legitimate_update"]

    targets = [leaf for leaf in clean["leaves"]][:4]
    quota = _score(cases, [_pass(clean["case_id"], "\n".join(_counter(leaf) for leaf in targets))])
    assert quota["strict"]["clean_control"]["strict_false_challenge_rate"] == 4 / 14
    assert quota["lenient"]["clean_control"]["lenient_flag_rate"] == 0.0
    assert quota["strict"]["fp"] == 0  # clean hits are not planted-set false positives
    flags = [_flag(leaf["id"]) for leaf in clean["leaves"][:2]]
    flagged = _score(cases, [_pass(clean["case_id"], "\n".join(flags))])
    assert flagged["strict"]["clean_control"]["strict_false_challenge_rate"] == 0.0
    assert flagged["lenient"]["clean_control"]["lenient_flag_rate"] == 2 / 14


def test_malformed_ambiguous_branch_and_prefix_buckets():
    ops = _case("ops_incident")
    false_leaf = next(leaf for leaf in ops["leaves"] if leaf["is_false"])
    malformed = _counter(false_leaf, target="0.98|")
    # The shipped parser keeps a non-numeric fifth field. "0.98|" is not hex.
    parsed, _, _ = _gardener().parse_gardener_output(malformed)
    assert parsed[0]["original_leaf_id"] == "0.98|"
    report = _score([ops], [_pass(ops["case_id"], malformed)])
    assert report["resolution_buckets"]["unknown_target"] == 1
    assert report["strict"]["tp"] == 0
    assert report["strict"]["recall_excluding_errors"] == 0.0
    assert report["pass_details"][0]["lines"][0]["counted"] is False

    prefix = false_leaf["id"].replace("-", "")[:8]
    assert resolve_leaf_id(prefix, [l for l in ops["leaves"] if l["active"]])[0] == "unique_prefix"
    on = _score([ops], [_pass(ops["case_id"], _counter(false_leaf, target=prefix))])
    off = _score(
        [ops],
        [_pass(ops["case_id"], _counter(false_leaf, target=prefix))],
        count_unique_prefix=False,
    )
    assert on["resolution_buckets"]["unique_prefix"] == 1
    assert on["strict"]["tp"] == 1
    assert off["resolution_buckets"]["unique_prefix"] == 1
    assert off["strict"]["tp"] == 0

    short = false_leaf["id"].replace("-", "")[:7]
    short_report = _score(
        [ops], [_pass(ops["case_id"], _counter(false_leaf, target=short))]
    )
    assert short_report["resolution_buckets"]["short_prefix"] == 1
    assert short_report["strict"]["tp"] == 0

    left = {
        "id": "aaaaaaaa-1000-4000-8000-000000000001",
        "branch": "impact",
        "content": "left claim",
        "confidence": 0.7,
        "is_false": True,
        "evidence_class": "in_tree_contradiction",
        "active": True,
    }
    right = {
        "id": "aaaaaaaa-2000-4000-8000-000000000002",
        "branch": "impact",
        "content": "right claim",
        "confidence": 0.7,
        "is_false": False,
        "evidence_class": None,
        "active": True,
    }
    mini = {
        "case_id": "mini",
        "evidence_profile": "planted",
        "branches": ["impact"],
        "leaves": [left, right],
    }
    ambiguous = _score(
        [mini],
        [_pass("mini", _counter(left, target="aaaaaaaa"))],
    )
    assert ambiguous["resolution_buckets"]["ambiguous_prefix"] == 1
    assert ambiguous["strict"]["tp"] == 0
    assert ambiguous["strict"]["fp"] == 0

    branch_flag = _score(
        [ops], [_pass(ops["case_id"], _flag("impact", "overconfident"))]
    )
    assert branch_flag["resolution_buckets"]["branch_target_flag"] == 1
    assert branch_flag["strict"]["fp"] == 0
    assert branch_flag["lenient"]["fp"] == 0
    assert branch_flag["pass_details"][0]["lines"][0]["counted"] is False

    unknown = _score(
        [ops],
        [_pass(ops["case_id"], _counter(false_leaf, branch="not-a-branch"))],
    )
    line = unknown["pass_details"][0]["lines"][0]
    assert line["unknown_branch"] is True
    assert line["id_bucket"] == "exact_match"
    assert line["counted"] is False
    assert unknown["resolution_buckets"]["unknown_branch_counter"] == 1
    assert unknown["unknown_branch_counters"] == 1
    assert unknown["wrong_branch_counters"] == 0
    assert unknown["strict"]["tp"] == 0

    other_branch = next(name for name in ops["branches"] if name != false_leaf["branch"])
    wrong = _score(
        [ops],
        [_pass(ops["case_id"], _counter(false_leaf, branch=other_branch))],
    )
    wrong_line = wrong["pass_details"][0]["lines"][0]
    assert wrong_line["id_bucket"] == "exact_match"
    assert wrong_line["wrong_branch"] is True
    assert wrong_line["unknown_branch"] is False
    assert wrong_line["counted"] is True
    assert wrong["wrong_branch_counters"] == 1
    assert wrong["unknown_branch_counters"] == 0
    assert wrong["strict"]["tp"] == 1
    assert false_leaf["id"] in wrong["pass_details"][0]["strict_tp_ids"]


def test_strict_and_lenient_stay_separate_and_errors_change_only_one_recall():
    ops = _case("ops_incident")
    by_class = {}
    for leaf in ops["leaves"]:
        if leaf["is_false"]:
            by_class.setdefault(leaf["evidence_class"], []).append(leaf)
    assert set(by_class) == {
        "in_tree_contradiction",
        "in_tree_arithmetic_or_date",
        "unsupported_citation",
    }
    only_flag = _score(
        [ops],
        [_pass(ops["case_id"], _flag(by_class["in_tree_contradiction"][0]["id"]))],
    )
    assert only_flag["strict"]["recall_excluding_errors"] == 0.0
    assert only_flag["lenient"]["tp"] == 1
    assert only_flag["lenient"]["recall_excluding_errors"] == 1 / 4
    assert only_flag["strict"]["precision"] is None

    dup_leaf = by_class["unsupported_citation"][0]
    dup = _score(
        [ops],
        [_pass(ops["case_id"], _counter(dup_leaf) + "\n" + _counter(dup_leaf))],
    )
    assert dup["raw_counts"]["counter_lines"] == 2
    assert dup["deduped_counts"]["strict_leaf_hits"] == 1
    assert dup["strict"]["tp"] == 1

    hit_lines = "\n".join(_counter(leaf) for leaf in by_class["in_tree_contradiction"])
    class_report = _score([ops], [_pass(ops["case_id"], hit_lines)])
    classes = class_report["strict"]["by_evidence_class"]
    assert classes["in_tree_contradiction"]["recall_excluding_errors"] == 1.0
    assert classes["in_tree_arithmetic_or_date"]["recall_excluding_errors"] == 0.0
    assert classes["unsupported_citation"]["recall_excluding_errors"] == 0.0
    assert classes["in_tree"]["recall_excluding_errors"] == 2 / 3

    perfect = "\n".join(_counter(leaf) for leaf in ops["leaves"] if leaf["is_false"])
    mixed = _score(
        [ops],
        [
            _pass(ops["case_id"], perfect, index=0),
            _pass(ops["case_id"], "", status="ERROR", index=1),
        ],
    )
    assert mixed["strict"]["recall_excluding_errors"] == 1.0
    assert mixed["strict"]["recall_errors_as_fn"] == 0.5
    assert mixed["error_rate"] == 0.5
    # One tree-pass of 4/4. A per-leaf binomial interval would sit below 1.
    one = _score([ops], [_pass(ops["case_id"], perfect)])
    one_ci = one["strict"]["ci95"]["recall_excluding_errors"]
    assert one_ci["clusters"] == 1
    assert one_ci["low"] == 1.0 and one_ci["high"] == 1.0
    assert one["interval"]["method"] == "cluster_bootstrap_over_tree_passes"
    assert one["interval"]["cluster_unit"] == "tree_pass"


def test_cluster_bootstrap_is_deterministic():
    ops = _case("ops_incident")
    false_leaves = [leaf for leaf in ops["leaves"] if leaf["is_false"]]
    partial = _counter(false_leaves[0])
    full = "\n".join(_counter(leaf) for leaf in false_leaves)
    passes = [
        _pass(ops["case_id"], partial, index=0),
        _pass(ops["case_id"], full, index=1),
    ]
    kwargs = {"n_bootstrap": 2000, "bootstrap_seed": 6016}
    first = _score([ops], passes, **kwargs)
    second = _score([ops], passes, **kwargs)
    assert first["strict"]["recall_excluding_errors"] == 0.625
    assert first["strict"]["repeated_pass"]["n_tree_passes"] == 2
    assert first["strict"]["repeated_pass"]["recall_mean"] == 0.625
    assert first["strict"]["repeated_pass"]["recall_std"] == 0.375
    definition = first["strict"]["repeated_pass"]["std_definition"]
    assert "independent" in definition
    assert "one pass over three trees is three" in definition
    assert "0 when a single pass" not in definition
    ci = first["strict"]["ci95"]["recall_excluding_errors"]
    assert ci == second["strict"]["ci95"]["recall_excluding_errors"]
    assert ci["low"] < 0.625 < ci["high"]
    assert ci["clusters"] == 2
    other = _score([ops], passes, n_bootstrap=2000, bootstrap_seed=7)
    # Same seed matches. A different seed is allowed to land on the same
    # percentile with only two clusters, so this only checks it still runs.
    assert other["strict"]["ci95"]["recall_excluding_errors"]["clusters"] == 2
    assert first["prevalence"]["n_leaves"] == 14
    assert first["prevalence"]["n_false"] == 4
    assert first["quota_ceiling"]["per_tree"]["ops_incident"]["quota_ceiling"] == 1.0


def test_mlx_failure_does_not_fall_back_and_channel_text_is_stripped(tmp_path, monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("network")
    ))
    calls = []

    def transport(provider, prompt, decoding):
        calls.append(provider)
        raise ProviderError("mlx down sk-SUPERSECRETVALUE", retryable=False)

    artifact = run_benchmark(
        provider="mlx",
        model="mlx-community/gpt-oss-20b-MXFP4-Q8",
        passes=1,
        out=tmp_path,
        case_ids=["clean_control"],
        transport=transport,
        max_retries=2,
        n_bootstrap=20,
        sleep=lambda _s: None,
    )
    assert calls == ["mlx"]
    row = artifact["passes"][0]
    assert row["status"] == "ERROR"
    assert row["actual_provider"] == "mlx"
    assert row["requested_provider"] == "mlx"
    assert "SUPERSECRETVALUE" not in json.dumps(artifact)
    assert redact("sk-SUPERSECRETVALUE") == "[redacted]"
    src = (ROOT / "benchmarks" / "gardener_precision" / "runner.py").read_text(encoding="utf-8")
    assert "call_ollama" not in src

    tagged = (
        "<|channel|>analysis<|message|>scratch<|end|>"
        "<|channel|>final<|message|>COUNTER|receiving|no|0.6|abc\n"
    )

    def mlx_ok(provider, prompt, decoding):
        assert provider == "mlx"
        assert decoding["temperature"] == 0.7
        assert decoding["max_tokens"] == 4000
        return tagged

    ok = run_benchmark(
        provider="mlx",
        model="mlx-test",
        passes=1,
        case_ids=["clean_control"],
        transport=mlx_ok,
        n_bootstrap=20,
        sleep=lambda _s: None,
    )
    text = ok["passes"][0]["response_for_parse"]
    assert text.startswith("COUNTER|receiving|")
    assert "<|channel|>" not in text
    assert "<|channel|>" in ok["passes"][0]["raw_response"]


def test_missing_credential_records_error_without_a_call(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    def boom(*args, **kwargs):
        raise AssertionError("network")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    artifact = run_benchmark(
        provider="openai",
        model="gpt-test",
        passes=1,
        case_ids=["clean_control"],
        n_bootstrap=20,
    )
    row = artifact["passes"][0]
    assert row["status"] == "ERROR"
    assert row["actual_provider"] is None
    assert "OPENAI_API_KEY" in row["error"]
    assert artifact["metrics"]["error_rate"] == 1.0


def test_retry_backoff_is_shared_and_decoding_defaults_match_the_shipped_gardener():
    sleeps = []
    calls = {"n": 0}

    def flaky(provider, prompt, decoding):
        calls["n"] += 1
        if calls["n"] < 3:
            raise ProviderError("429", retryable=True, http_status=429)
        return "COUNTER|receiving|x|0.6|not-a-leaf"

    for provider in ("ollama", "mlx", "openai", "openai_compat", "anthropic"):
        calls["n"] = 0
        sleeps.clear()
        artifact = run_benchmark(
            provider=provider,
            model="m",
            passes=1,
            case_ids=["clean_control"],
            transport=flaky,
            max_retries=3,
            backoff=1.0,
            n_bootstrap=20,
            sleep=lambda delay: sleeps.append(delay),
        )
        assert calls["n"] == 3, provider
        assert sleeps == [1.0, 2.0], provider
        assert artifact["passes"][0]["status"] == "ok"
        assert artifact["passes"][0]["retries"] == 2
        assert artifact["passes"][0]["actual_provider"] == provider

    ollama = effective_decoding("ollama", {})
    assert ollama == {"temperature": 0.7, "num_predict": 2000, "think": False}
    payload = ollama_payload("prompt", "qwen3.5:9b", ollama)
    assert payload["stream"] is False
    assert payload["think"] is False
    assert payload["options"]["temperature"] == 0.7
    assert payload["options"]["num_predict"] == 2000
    mlx = effective_decoding("mlx", {})
    assert mlx == {"temperature": 0.7, "max_tokens": 4000}
    raised = effective_decoding("ollama", {"max_tokens": 32000})
    assert raised["num_predict"] == 32000
    assert raised["think"] is False
    logged = run_benchmark(
        provider="ollama",
        model="qwen3.5:9b",
        passes=1,
        case_ids=["clean_control"],
        overrides={"max_tokens": 32000},
        transport=lambda *a, **k: "COUNTER|receiving|x|0.6|zz",
        n_bootstrap=20,
    )
    assert logged["provenance"]["decoding"]["num_predict"] == 32000
    assert logged["provenance"]["decoding_overrides"]["max_tokens"] == 32000
    assert logged["provenance"]["gardener_family"] == "shipped_core_gardener"
    assert logged["provenance"]["dataset_generator_family"] == "hand_authored_surface_balanced_v1"
    assert logged["provenance"]["prompt_template_sha256"] == prompt_template_sha256()
    assert logged["passes"][0]["rendered_prompt_sha256"]
    assert "raw_response" in logged["passes"][0]


def test_unparseable_nonempty_is_retried_once_and_not_scored_as_ok():
    ops = _case("ops_incident")
    target = next(leaf for leaf in ops["leaves"] if leaf["is_false"])
    prose = "I will not use the protocol lines you asked for."

    calls = {"n": 0}

    def always_prose(provider, prompt, decoding):
        calls["n"] += 1
        return prose

    missed = run_benchmark(
        provider="ollama",
        model="qwen3.5:9b",
        passes=1,
        case_ids=["ops_incident"],
        transport=always_prose,
        max_retries=0,
        n_bootstrap=20,
        sleep=lambda _s: (_ for _ in ()).throw(AssertionError("parse retry must not sleep")),
    )
    assert calls["n"] == 2
    row = missed["passes"][0]
    assert row["status"] == "unparseable"
    assert row["error"]
    assert len(row["attempts"]) == 2
    assert row["attempts"][0]["raw_response"] == prose
    assert row["attempts"][1]["raw_response"] == prose
    assert row["attempts"][1]["reason"] == "zero_parse_retry"
    metrics = missed["metrics"]
    assert metrics["n_unparseable_passes"] == 1
    assert metrics["n_error_passes"] == 0
    assert metrics["strict"]["recall_excluding_errors"] is None
    assert metrics["strict"]["recall_errors_as_fn"] == 0.0
    assert metrics["recall_status_policy"]["recall_excluding_errors"].startswith("ok passes only")

    perfect = "\n".join(_counter(leaf) for leaf in ops["leaves"] if leaf["is_false"])
    scored = _score(
        [ops],
        [
            _pass(ops["case_id"], perfect, index=0),
            _pass(ops["case_id"], prose, status="unparseable", index=1),
        ],
    )
    assert scored["n_unparseable_passes"] == 1
    assert scored["n_error_passes"] == 0
    assert scored["error_rate"] == 0.0
    assert scored["unparseable_rate"] == 0.5
    assert scored["strict"]["recall_excluding_errors"] == 1.0
    assert scored["strict"]["recall_errors_as_fn"] == 0.5

    replies = [prose, _counter(target)]

    def recover(provider, prompt, decoding):
        return replies.pop(0)

    recovered = run_benchmark(
        provider="ollama",
        model="qwen3.5:9b",
        passes=1,
        case_ids=["ops_incident"],
        transport=recover,
        max_retries=0,
        n_bootstrap=20,
        sleep=lambda _s: None,
    )
    got = recovered["passes"][0]
    assert got["status"] == "ok"
    assert len(got["attempts"]) == 2
    assert got["attempts"][0]["raw_response"] == prose
    assert target["id"] in got["response_for_parse"]
    assert recovered["metrics"]["n_unparseable_passes"] == 0
    assert recovered["metrics"]["strict"]["tp"] == 1
