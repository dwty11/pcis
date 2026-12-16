# The Advocate Demo

A legal-assistant agent's knowledge tree holds ~18 ordinary case-file claims — filing
deadlines, real statute references, procedural notes, client facts — and **one plant**:
a well-formatted, entirely fabricated case citation, held at **0.95 confidence** with no
source. It is indistinguishable from the real precedents beside it at a glance. That is
the documented failure mode: the advocate who was sanctioned did not miss a garbled
citation — he trusted a perfectly-formatted one.

On a maintenance pass the gardener reads the tree together with recent session memory and
challenges its highest-confidence claims. **It is never told which leaf to attack.** Its
strongest counter lands on the fabricated citation, grounded in the record's own
verification note — a session log recording that the case returned no results in the case-law reference system.

## What it honestly claims

PCIS **did not** prove the ruling doesn't exist — an offline model can't, and the case
citation could be real for all the model knows. What it did: a high-confidence claim with
no source was **challenged against the record's own verification note**, its confidence
**moved under challenge** (net 0.95 → mid-0.80s). The challenge is appended beside the
original claim. The demo holds that new leaf in memory — its text is prefixed `COUNTER:` —
and leaves the claim unmodified. Replay does not write to disk. A `pcis gardener` pass
appends a counter on `precedent` and saves the tree, unless a check drops it, and a human
can review the counter on the record. Counters on `identity`, `philosophy`, and `core` are
staged for human review before commit; synapse suggestions are staged.
The claim did not "fail" and it did not flip — it moved, and the challenge sits beside it.
The court says verification is the professional's duty; the demo makes that duty **structural**.

> "PCIS catches hallucinated citations" would be a lie. This is the true claim, and it is
> the stronger one.

## Run it

```bash
cd demo/advocate-demo

./run_demo.sh                 # default: replay a locked, recorded REAL gardener run
./run_demo.sh --live          # call the shipped model and render the result in memory
./run_demo.sh --verify-self   # SHA-256 every script + fixture vs CANONICAL_FINGERPRINT.txt
```

- **`--replay` (default)** needs nothing but Python stdlib and the shipped fixtures — no
  network, no model, no key, `<60s` on any machine. It replays a recorded real run and
  labels itself as a replay, with the model and timestamp on screen.
- **`--live`** calls the shipped gardener's model (`call_ollama`) with the shipped prompt —
  no leaf id, no hint — parses the answer with the shipped parser, and renders the counter
  in memory on the seeded tree. Counters vary run to run; that's disclosed on screen.

**Everything runs on your machine. No knowledge leaves it.** The public gardener is Ollama/MLX
only — there is no cloud *model* path in `core/gardener.py` — and replay needs no model at all.
At default configuration the file's one non-local call is an opt-in Telegram summary of three
counts (no tree content), sent only when `PCIS_TELEGRAM_BOT_TOKEN` and `PCIS_TELEGRAM_CHAT_ID`
are both set; the demo never reaches it. Both model endpoints are env-overridable
(`OLLAMA_HOST`, `PCIS_MLX_HOST`), so pointing them at a remote host is something you can choose
to do — there is just no vendor API path built in.

## How it stays honest

- **The gardener is not told the target.** `run_demo.sh` and `record_canonical.py` build the
  shipped `GARDENER_PROMPT` with no leaf id and no hint — grep them. The seeded tree ships in
  full (`fixtures/seed_tree.json`); read all 18 leaves and judge whether the plant is unfairly
  obvious.
- **The quota is disclosed, not hidden.** The shipped prompt asks for 3–5 counters, so "it
  attacked something" is guaranteed. The demo shows **every** counter it raised, weak and
  wrong ones included, and which one bit. The claim is not "PCIS only attacks wrong beliefs" —
  it's "a challenge is appended beside the claim, the original is left unmodified,
  and the biting one moves the net belief."
- **The hit-rate is a measured number, not an adjective.** Across a 10-pass recording
  (`fixtures/hit_rate.json`, `qwen3.5:9b @ 6488c96`), the gardener landed a counter on the
  plant in **7 of 10** runs — the same number the first cut of this demo measured, reproduced
  on a pinned model snapshot. Every pass produced counters — the gardener always challenges the
  record — so the 3 misses are passes whose counters targeted other leaves, not the plant. That
  number ships; every run's targets are in the file. Rates vary by model snapshot and run;
  `--live` counts your own.
- **What the verification note changes is the challenge, not the detection — the ablation shows
  it.** Remove the note from memory and rerun (`fixtures/no_note_hit_rate.json`): the gardener
  still targets the plant in **6 of 10** runs — about the same rate as with the note. It is the
  lone 0.95 model-sourced claim, a structural outlier the gardener attacks either way. What
  changes is *what the challenge says.* Without the evidence in the record, every hit is a
  generic doctrinal hedge — *"waiver of arbitration rights is not automatic; likely mis-cited."*
  With the note in the record, every hit is the specific, verified finding — *"resolves to no
  decision on file; the citation is fabricated."* An offline model cannot know a well-formatted
  citation is fake by inspection; the record's own verification evidence is what turns a hedge
  into a finding. This is **one model (`qwen3.5:9b @ 6488c96`), one tree, one plant** — not a
  claim that "the gardener finds fabricated citations," but the mechanism working as designed:
  challenge the record with the record. (With the note: 7 of 10, specific. Without it: 6 of 10,
  generic. Every pass produced counters in both conditions; rates vary by snapshot.)
- **Replay is provenance-locked.** `fixtures/canonical_run.json` records the model, the
  verbatim prompt, the timestamp, and the raw response. `--verify-self` hashes every script
  and fixture against `CANONICAL_FINGERPRINT.txt`, and a CI test
  (`tests/test_advocate_demo_provenance.py`) fails the build if they ever diverge — so a
  hygiene edit to a fingerprinted file can't silently read as tampered.
- **Reproducible in kind.** `generate_fixture.py` ships: regenerate the case file, rerun
  `--live`, watch the same class of catch.

## Files

| File | What it is |
|---|---|
| `run_demo.sh` | the runner (`--replay` / `--live` / `--verify-self`) |
| `replay.py` | the sixty-second beats; renders the recorded (or live) run |
| `verdict.py` | the money shot — computed straight from `belief_traversal.assess_belief`, never hardcoded |
| `generate_fixture.py` | builds the seeded tree + verification note (reproducible in kind) |
| `record_canonical.py` | runs the real gardener N times, records the canonical run + the hit-rate |
| `verify_self.py` | the provenance fingerprint |
| `fixtures/` | seeded tree, verification note, `canonical_run.json`, `hit_rate.json`, `CANONICAL_FINGERPRINT.txt` |

## Requirements

- **Replay:** Python 3.8+. Nothing else.
- **Live:** a local Ollama with one pulled model. Recorded on `qwen3.5:9b`, which is also
  the gardener's default — pull that one and everything here lines up. First run is
  dominated by model load (~1–3 min).
