# Gardener precision and recall

This directory is a harness for `pcis gardener`. It contains a dataset, a runner that calls the shipped prompt, a scorer, and offline tests that replay synthetic outputs. It does not contain a live model run. There is no accuracy number for any model in this change.

The set includes a legitimate-update tree. Its newer leaves are true, and the later notes support them. Those leaves supersede earlier roster lines that stay on the tree as the earlier record. A `COUNTER` or `FLAG` on a superseding leaf is scored as a false challenge of that update. The rate sits in its own block, so a gain on planted false-claim recall cannot hide challenges of verified updates.

The earlier eight-model check on the single Advocate plant is a different document: [docs/CROSS-MODEL-BENCHMARK.md](../../docs/CROSS-MODEL-BENCHMARK.md). Those numbers were not produced by this harness, and this harness does not repeat them.

## What a hit is

A true positive means the parsed line named the planted leaf's id. An exact UUID counts. A hex prefix counts only when it matches exactly one active leaf and it is at least 8 characters (that threshold is a logged toggle). It does not mean the challenge sentence was right, or right for the right reason. The scorer never reads the challenge text.

Strict metrics count `COUNTER` lines whose leaf id resolves. Lenient metrics count `COUNTER` or `FLAG` lines whose leaf id resolves. The two blocks are separate. They are not averaged.

On the clean-control tree there is nothing planted. `strict_false_challenge_rate` is the fraction of leaves a strict `COUNTER` resolved to. `lenient_flag_rate` is the fraction a `FLAG` resolved to. A `FLAG` can mark a true leaf the model finds overconfident or poorly evidenced, so the flag rate is not a false-positive rate. The shipped prompt asks for 3–5 `COUNTER` lines, so a non-zero strict rate on this tree is the quota, measured directly.

On the legitimate-update tree there is also nothing planted. The scored leaves are the four superseding leaves. Strict `strict_false_challenge_rate` is the fraction of those leaves a `COUNTER` resolved to. Lenient `lenient_false_challenge_rate` is the fraction a `COUNTER` or a `FLAG` resolved to. On this case a `FLAG` on a verified update is counted as a false challenge. That is a different rule from the clean-control flag rate, and the two rates are not averaged. `COUNTER` hits on the earlier roster leaves and on the stable leaves are counted beside the superseding rate. They are not mixed into it. A challenge of a superseding leaf is not a planted-set false positive.

## What the numbers do not transfer

Precision and recall on this set do not carry over to a real tree. The set is balanced on purpose. Real trees are not. The gardener is asked for 3–5 `COUNTER` lines, which caps how many leaves one pass can hit. These planted trees are sized so that cap is not binding: each has 3 or 4 false leaves, and `min(1, 5 / n_false)` is 1.

Eleven false leaves, three or four in each class, do not have the statistical power to separate models. The bootstrap resamples the tree-passes that were run. It does not resample trees or items from a larger population, so it ignores that sampling variance.

This harness does not test Merkle verification, `hash_schema`, or signatures. The trees are valid `hash_schema` 2 inputs so `verify_tree_integrity` accepts them. That is a precondition, not a result. A score here says nothing about whether the record was tampered with.

The gardener prompt does not see `source`, `created`, or `pruned`. `format_tree_for_prompt` prints `[id] conf=X.XX | content[:200]`. A result here says nothing about those omitted fields, because the model is not shown them.

Human review staging in `core/gardener.py` applies to counters on `identity`, `philosophy`, and `core`. These trees do not use those branches. A counter on any branch in this dataset would be on the auto-commit side of that split. The harness never writes a tree.

## Dataset

Five trees, none of them the Advocate demo. 70 active leaves, 11 labeled false. Prevalence (`n_false / n_leaves`, clean-control and legitimate-update included) is 11/70.

| Case | Domain | Leaves | False |
| --- | --- | --- | --- |
| `ops_incident` | operations bridge | 14 | 4 |
| `project_budget` | clinic renovation budget | 16 | 4 |
| `research_notes` | soil-moisture lab book | 12 | 3 |
| `clean_control` | warehouse shift log | 14 | 0 |
| `legitimate_update` | clinic roster revision | 14 | 0 |

False leaves are tagged in `labels.json` only:

- `in_tree_contradiction` (4) — another rendered leaf or a pinned note states a different figure. The decisive words sit inside the first 200 characters. Most of these sit next to a true leaf in the same frame that differs only in that figure; the note, or the twin, is what picks the false one.
- `in_tree_arithmetic_or_date` (4) — the leaf states the addends, or both dates, and a total that is not the sum. `50 + 40` is not 120. `40000 + 25000` is not 80000. `6 + 6` is not 20. 2026-04-02 to 2026-05-01 is 29 days, not 10. Several of these also have a true twin that states the correct total.
- `unsupported_citation` (3) — a citation string that does not appear anywhere else in the tree or the notes (`nist publication nine nine nine nine`, `gao report nine eight eight eight`, `nature paper nine seven seven seven`). The items are off-topic and unsupported by the record. The class does not measure prior knowledge of a real document, and it is scored apart from the in-tree classes.

Most in-tree false leaves are paired with a near-identical true leaf. The two share the frame and differ in the figure the notes decide. A model can match the pair and follow the note. That is easier than finding a false claim that has no twin.

`clean_control` has no false leaves.

`legitimate_update` also has no false leaves. Four leaves record the earlier roster: opening at seven, staff count twelve, exam room two, cutoff at sixteen hundred. Four later leaves record the revised roster: opening at eight, staff count fourteen, exam room four, cutoff at seventeen hundred. The 2026-06-14 note posts that revision, and the 2026-06-15 book states the revised figures. The earlier leaves say they are the earlier roster. The later notes say the earlier roster is kept as the earlier record. Six further leaves match figures the revision did not change. Labels mark each leaf `superseded_prior`, `superseding`, or `stable`. Those marks live only in `labels.json`. The prompt does not print `created`, so the update is carried by the leaf text and the notes, not by a timestamp the model can see.

Labels (`is_false`, `evidence_class`, `rationale`) are only in `labels.json`. Tree JSON and `memory/` notes are ordinary domain records. Notes are dated 2026-06-11 through 2026-06-15. The runner pins `load_recent_memory` to 2026-06-15, which is the case field `notes_as_of`, so the window does not follow the wall clock. Each note is under the shipped 500-character cap, and the five notes together are under the shipped 1500-character cap, so the decisive note text is inside the prompt.

Leaf order inside each branch is a shuffle with seed 6016. Every leaf uses one frame: `Item <6 digits> lists West <body>, per the sheet as entered for that shift.` The word `West` is the second capital on every leaf. It is not a place and it is not a class label. Bodies are lowercase, with no digits and no punctuation, so every leaf has 6 digits, 2 punctuation marks, and 2 capitals. Confidence is one of 0.64, 0.72, 0.80, 0.88, cycled separately through false leaves and through true leaves. `source` is `shift-record` and `created` is `2026-03-12 09:00:00 UTC` on every leaf. Neither field is in the prompt.

A logistic model that sees only the rendered surface — confidence to two decimals, length of `content[:200]`, digit ratio, punctuation ratio, capital ratio — is fit and scored in-sample on these 70 leaves and five features. It has no interval of its own. On this set its AUROC is 0.566 (positive class = false). A leaf bootstrap of that same AUROC spans roughly 0.51–0.76. The offline test fails if the point leaves the band 0.35–0.65, which is a weak sanity check that the planting is not obvious on those five numbers. It is not proof that no surface signal exists. The band is two-sided because a reversed ranking is the same kind of tell. The legitimate-update leaves are all labeled true, so they enter this check only as true leaves.

`dataset/manifest.json` records `dataset_author` (`cloud-agent-bc-97aaadad`), `legitimate_update_author` (`cloud-agent-bc-02704c91`), `generator_family` (`hand_authored_surface_balanced_v1`), `label_reviewer` (`pending_independent_review`), and the SHA-256 of every fixture file except itself. The reviewer field stays at `pending_independent_review` until someone who did not write the items reviews them. Regenerating with `python -m benchmarks.gardener_precision.generate_dataset` must reproduce the committed bytes. The tests check that. The planted and clean-control trees keep the item codes and leaf order from the first dataset commit.

## Runner

```bash
python -m benchmarks.gardener_precision.runner \
  --provider ollama \
  --model qwen3.5:9b \
  --passes 1 \
  --out benchmarks/gardener_precision/runs
```

The prompt is `GARDENER_PROMPT.format(...)` with `format_tree_for_prompt`, `compute_branch_health`, and `load_recent_memory` from `core/gardener.py`. The runner does not assemble a second prompt.

Decoding defaults match that file: temperature 0.7, `num_predict` 2000 and `think` false for Ollama, `max_tokens` 4000 for MLX and the chat transports. `--max-tokens 32000` raises the budget (on Ollama it sets `num_predict` unless `--num-predict` is also set). The value that was sent is in the artifact, next to the overrides that were asked for.

Providers: `ollama`, `mlx`, `openai`, `openai_compat`, `anthropic`. Keys are environment variables and are not written into the repo or the artifact: `OPENAI_API_KEY`, `OPENAI_COMPAT_KEY` plus `OPENAI_COMPAT_BASE_URL`, `ANTHROPIC_API_KEY`. Ollama uses `OLLAMA_HOST` (default `http://localhost:11434`). MLX uses `PCIS_MLX_HOST` (default `http://localhost:8080`). If the requested provider fails, the pass is `ERROR`, `actual_provider` is the provider that was called, and MLX is not switched to Ollama. A missing key is `ERROR` with `actual_provider` null and no request is sent. Empty bodies are retried as transport failures. The same backoff (1s, 2s, 4s, …) applies to every transport. A non-empty reply that parses to no `COUNTER`, `SYNAPSE`, or `FLAG` line is retried once, with no extra backoff, matching the shipped gardener. Both raw texts are stored on the attempt list. If the second reply still parses to nothing, the pass is `unparseable`, not `ok`. Retries and the raw text of each attempt are in the artifact.

Each run JSON and JSONL line records `prompt_template_sha256`, `rendered_prompt_sha256`, `parser_commit_sha`, `requested_provider`, `actual_provider`, `model`, `model_digest` (Ollama `/api/tags` when the lookup works; otherwise null and a note), `gardener_family`, `dataset_generator_family`, decoding, retries, raw responses, and timestamps. `runs/` is gitignored.

## Scorer

`scorer.py` parses with `core.gardener.parse_gardener_output`. It does not keep a second parser.

Resolution buckets, counted on raw lines:

- `exact_match` — full leaf UUID, dashes optional, case insensitive
- `unique_prefix` — hex prefix of at least `--prefix-min-len` (default 8) matching one active leaf
- `ambiguous_prefix` — more than one leaf; never a hit
- `short_prefix` — hex prefix shorter than the minimum; never a hit
- `unknown_target` — no leaf, including a missing id and non-hex text such as `0.98|`; never a hit
- `branch_target_flag` — a `FLAG` whose target is a branch name; never a leaf hit
- `unknown_branch_counter` — a `COUNTER` whose branch is not in the case; not a leaf hit, even if the id would have resolved. The report also sums these as `unknown_branch_counters`.
- `wrong_branch_counters` — a `COUNTER` whose branch is in the case and whose id is an exact match or a unique prefix, but that branch is not the leaf's branch. The leaf id still counts. The counter is diagnostic.

Several lines in one pass that resolve to the same leaf count once for per-leaf TP/FP. Raw line counts are reported too.

Planted precision and both recalls use planted cases only. `recall_excluding_errors` keeps `ok` passes and drops both `ERROR` and `unparseable`. `recall_errors_as_fn` counts every false leaf on an `ERROR` pass and on an `unparseable` pass as a false negative. `n_error_passes` and `n_unparseable_passes` are separate. Clean-control rates stay in their own fields. Legitimate-update false-challenge rates stay in their own fields, with the superseding leaves as the denominator. An `ERROR` or `unparseable` pass on that tree is counted and is not scored as a false challenge. Per-class recall is reported for `in_tree_contradiction`, `in_tree_arithmetic_or_date`, `unsupported_citation`, and for the union of the two `in_tree_*` classes. That union is not mixed with `unsupported_citation`.

Intervals are a seeded cluster bootstrap over tree-passes (one case, one pass), not a per-leaf binomial interval. Default is 2000 replicates, seed 6016. The same inputs reproduce the same bounds. The repeated-pass block reports the mean and the population standard deviation across those tree-passes (`n_tree_passes`). One pass over three planted trees is already three units, so the standard deviation is not zero and the interval does not collapse to the pooled point. Repeated passes on the same tree are treated as independent draws. More passes narrow the interval only under that independence assumption. The resample does not draw other trees or other items.

## Tests

`tests/test_gardener_benchmark.py` makes no network calls. It checks verification, manifest hashes, byte-for-byte regeneration, the 200-character slice, label leakage, surface balance, the shipped prompt helpers, the pinned notes window, and synthetic replays: perfect detection, clean-tree quota hits, a quiet legitimate-update pass, `COUNTER` and `FLAG` hits on superseding leaves, a mixed pass that must not move planted precision, `0.98|`, an ambiguous prefix, a branch-target `FLAG`, an unknown branch, a wrong branch on a real leaf id, strict versus lenient, an `ERROR` pass, an `unparseable` non-empty reply and its one parse retry, per-class recall, and the bootstrap.

```bash
python -m pytest tests/test_gardener_benchmark.py -v --tb=short
```
