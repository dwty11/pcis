# PCIS Roadmap

Honest about what v1.5.0 is and what comes next.

---

## Three positions

PCIS is one substrate that sells into three distinct audiences via three distinct framings.

- **Position A — Multi-agent coordination.** Between agents that exchange signed transcripts, a lie by one can be made detectable by the other with math — no trusted third party needed in that exchange. Shown in a prior release's demo; the current code stages cross-agent checks but does not enforce them (Later → Multi-agent enforcement); a multi-agent demo returns after the witness-layer redesign. (Narrower than equivocation-proofness: a dishonest operator can still maintain two trees — see Limitations.)
- **Position B — Single-agent compliance.** Every claim committed to the record carries an audit trail — hash-bound content and challenges, with the links between them recorded but not hash-checked — for discovery, replay and dispute. Shown in the Advocate Demo (Demo 1, below).
- **Position C — Identity continuity.** Your AI's identity survives the model swap. The pianist changes; the song does not ([amended](#amendment--model-agnosticism): the *score* does not — the performance is the pianist's). Future demo (Pianist Swap).

---

## Why most AI memory architectures fail

PCIS is designed around seven recurring failure modes of production AI memory systems — the seven in the table below.

| Failure mode | What happens | PCIS response |
|---|---|---|
| **Memory entropy** | Duplicates accumulate, outdated claims persist, retrieval returns noise | Gardener flags stale leaves for a human to read; `knowledge_prune.py` separately picks candidates by age and confidence and prunes them |
| **No claim revision** | Contradicting memories coexist; system reasons from both | COUNTER leaves and a CONTRADICTS synapse from the adversarial pass; belief traversal then reports a lower net-under-challenge confidence at read time and surfaces the contradiction for review — the stored value is left intact, not silently overwritten |
| **Summarization collapse** | Recursive compression destroys detail; memory becomes "various topics discussed" | Architecture avoids recursive summarization — one compression layer only |
| **Retrieval bias** | Vector search reinforces popular/recent claims regardless of truth | Adversarial pass specifically targets high-confidence echo chambers |
| **Identity fragmentation** | Memory clusters become disconnected; agent contradicts itself across sessions | Cross-branch synapses, single Merkle-verified tree root (links sit outside it) |
| **No epistemic hygiene** | Errors accumulate silently; no mechanism to challenge claims | Gardener is dedicated epistemic maintenance — this is the entire architecture |
| **Storage cost collapse** | Developers delete memories or hit hard limits; knowledge base destroyed | `knowledge_prune.py` — rule-based pruning by age and confidence, not size-based deletion |

> *"Memory is not the problem. Epistemology is."*

---

## v1.5.0 (current)

- [x] Persistent knowledge tree — JSON-based, branch/leaf structure
- [x] Merkle integrity verification — SHA-256 root hash, tamper-evident
- [x] Adversarial pass — the gardener challenges high-confidence leaves on a local model, generates COUNTER entries
- [x] Gap-scan — reads today's session note, finds knowledge not yet committed to tree
- [x] Pruning protocol — flags stale and low-confidence leaves for review
- [x] Cross-branch synapses — typed edges (SUPPORTS / CONTRADICTS / REFINES / DERIVES_FROM / SUPERSEDES), each with its own SHA-256; a combined root over tree and links is written, but nothing checks it (see Open defects)
- [x] Belief traversal — BFS confidence assessment, stance classification (CONFIDENT / UNCERTAIN / CONTESTED / SUPERSEDED), plain-English reasoning
- [x] Semantic search — embedding-based query via Ollama + nomic-embed-text, keyword fallback when unavailable
- [x] Model-agnostic design — swap LLM without touching memory layer ([amended](#amendment--model-agnosticism): the *memory* is model-agnostic; cognition is not)
- [x] Belief version history — append-only log (`belief_history.py`) of the confidence changes made by decay (`pcis decay`) and by adding a synapse through the Python API with `tree=`; new records are hash-chained (`prev_hash` + `event_hash`) and bound to the leaf digest; gardener counters, direct adds, `knowledge_prune.py --review` refreshes and the demo server's recompute are not in this log
- [x] Demo UI — nine-tab Flask app, runs locally in 60 seconds

---

## Demo 1 — The Advocate Demo

A CLI proof-of-concept for single-agent compliance and self-challenge (Position B). A legal-assistant agent holds a fabricated case citation at 0.95 confidence; the gardener — not told which leaf to attack — challenges it against the record's own verification note. The net confidence moves under challenge. The original claim is left unmodified. Replay does not write to disk. A `pcis gardener` pass appends the counter as a new leaf beside the claim and saves the tree, unless a check drops it, and a human can review the counter on the record. The claim is on `precedent`. Counters on `identity`, `philosophy`, and `core` are staged for human review before commit; synapse suggestions are staged. Runs in under 60 seconds.

```bash
cd demo/advocate-demo
./run_demo.sh                 # replay a locked, recorded real gardener run
./run_demo.sh --live          # call the shipped model and render the result in memory
./run_demo.sh --verify-self   # SHA-256 every script + fixture vs the canonical fingerprint
```

See: [`demo/advocate-demo/README.md`](demo/advocate-demo/README.md)

---

## Already shipped in 1.x

- [x] Docker image — `docker compose up` with no local Python setup
- [x] Proper Merkle tree — binary tree with inclusion proofs (`generate_proof` / `verify_proof`), `--proof` and `--verify-proof` CLI commands
- [x] Belief decay — exponential decay (half-life 180 days), constraints/state branches exempt, CLI `--decay [--dry-run]`
- [x] Ed25519 root signing — signs the Merkle root with an operator-controlled key (`pcis sign init/root/verify/pubkey`)

## Amendment — model-agnosticism

Previously stated without qualification. Corrected:

> **Model-agnostic memory. Model-inflected cognition.**

The substrate is portable. The Merkle root is a pure function of tree content — model configuration is not an input to the hash pipeline, enforced by test. The same cryptographic primitives are byte-identical in two independent codebases — verified by a committed test that compares the source of four primitives (`hash_leaf`, `_merkle_tree_from_hashes`, `compute_branch_hash`, `generate_proof`) and the `MERKLE_PAD` constant across both, and which runs only where both codebases are present and skips otherwise.

What does **not** hold is behavioural invariance. A different model over an identical tree retrieves differently, synthesises differently, and produces a differently-behaving agent. At small scale the difference is cosmetic. At retrieval scale it is load-bearing, because what the system *appears to know* becomes a function of what the model chose to fetch.

The pianist changes and the score does not — but the performance is the pianist's. What survives a model swap is the record. A bad pianist is reversible today; **detectable** once run provenance lands, since the current artifacts cannot distinguish a degraded run from a clean one.

---

## Planned: running an agent behind the record

These are plans. Nothing in this section is part of this repository.

- **One checkpoint.** Every tool call and model call an agent makes would pass through a single process that checks it before anything acts, and the agent would hold no files or secrets of its own.
- **A chained log.** That checkpoint's decisions would be appended to a hash-chained log that a verifier can re-derive.
- **A seal from outside.** The log's latest entry would be sealed with a key kept off the machine. That seal covers the log, not the tree's signed root; the two are different objects.
- **A confirmation record.** For each conclusion an agent reaches, an entry that a named expert confirms or rejects: fingerprints of the conclusion and of what it rested on, who decided, when, and the decision. Never the content.

---

## Roadmap and boundaries

Three buckets, so a reader can tell which gaps are on the path and which are architectural boundaries that belong to other layers.

**The floor these gaps sit on — shipped and proven today:** every leaf's content is tamper-evident (a SHA-256 Merkle root re-derived from leaf content on every verify, so a content edit that leaves the stored hashes alone shows; confidence, source, id and the pruned flag sit outside the leaf hash — see Known limitations), the gardener adversarially challenges the highest-confidence claims, and the Merkle root can be signed with an Ed25519 key whose signature is verified against a **pinned** public-key fingerprint (no embedded-key trust). Holding that key off the machine — so a compromised host cannot forge the root — is a supported deployment pattern via the API, **not the default** ([Signing](docs/SIGNING.md)). Everything below is what is *not* yet done; none of it subtracts from that floor.

### Next — named, shaped, intended

- **Timestamp attestation.** Today the root signature covers the root hash alone, so `signed_at` is
  contextual metadata recorded beside the signature — the verify paths surface it, they do not
  check it. A holder of the key can write any time it likes and every verifier still passes.
  The closable part is binding the recorded time into the signed message, so the timestamp
  cannot be altered after signing without breaking the signature.

  What that closes is bounded, and worth stating rather than blurring: it makes the time
  *tamper-evident*, not *true*. The clock is still the signer's own. Anchored, independently
  trusted time is a timestamping authority's job and stays under **Not ours → State commitment**.

- **Off-machine signing handoff.** The supported off-machine pattern narrows the exposure window
  — the key lives on external media and is read only for the duration of an explicit
  `pcis sign root --key-path …`. The stronger form is a handoff: the substrate submits a root and
  receives a signature back, never reading the key at all. That is not shipped here, and neither
  is its ceremony tooling. Until it is, the boundary is deployment discipline — `sign_root` reads
  whatever path it is given and signs with it. The only location check is a warning when key
  material is found at the legacy in-tree `data/` path; nothing refuses, and nothing
  verifies a key is off-box.

- **Run provenance.** An artifact describing a run records what happened, not what was attempted. A producer can write a report naming *configuration* rather than *outcome* — the model it was configured to call rather than the one that answered, a commit that was intended rather than one that landed, a status derived from a reason table rather than from a response. The report then reads as evidence of the run it describes, and nothing distinguishes it from one that is.

  The rule is derived, not narrated: **a field naming a state must be computed from an observation of that state.** `tree_written` is a digest of the tree file before and after the run, not a literal. A root naming a post-state is emitted only when a write occurred; otherwise the projection ships under a name that says it is one — `merkle_root_projected`, not `merkle_root_after`. A verdict distinguishes "the check ran and returned nothing" from "the check did not run," because a bare absence reads as the first and is often the second.

  This is adjacent to output grounding rather than inside it. Output grounding asks what a retrieval was *based on*. Run provenance asks what a producer actually *did*. The two share a discipline: the claim and the computation have to be the same object, not two objects that are supposed to agree.

  - *Sub-step, concrete.* The adversarial validator's run artifact already records per-call outcomes — `attempts[]` carries each call's outcome and its error, and aggregate counts are derived from that set, so a run where four calls answered and one failed is distinguishable from a clean one. What remains is provenance of the responder itself: provider and model are still taken from configuration rather than read back from the response, and the artifact records neither the resolved path of the tree it opened nor each call's finish reason.

  **Fields and their derivation sites.**

  *Shipped:* `tree_written`, `merkle_root_before`, `merkle_root_after` | `merkle_root_projected`, `attempts[].outcome`, `attempts[].error`, `counters[].produced_by`.

  *Outstanding:* `tree_path`; and three fields blocked on the same boundary — the provider functions return response *text* rather than the response, so nothing response-derived can be populated until that return type changes:

  | Field | Derived from |
  |---|---|
  | `provider` | the dispatch branch that answered — the endpoint actually called, not the response |
  | `model` | the response |
  | `attempts[].finish_reason` | the response's stop reason, normalised across providers |

  Aggregates — `entries_challenged`, `branches_visited`, counter counts — are computed at serialization time from `attempts[]`, not written alongside it.

  Exempt as configuration: `run_date`. Two further configuration fields — `branches_targeted` and `max_tokens` — are not yet emitted; when they are, they are exempt only once `branches_visited` and `attempts[].finish_reason` record what actually happened.

  **Shipped when:** the outstanding fields above each have a derivation site in code; aggregates are computed from `attempts[]` at serialization rather than written alongside it, so a clean-looking summary over a mixed run is unwriteable; and a producer that cannot derive a field emits a tagged absence — `{"observed": false}` or `{"observed": true, "value": X}` — rather than a plausible value.
- **Ingestion.** Claims enter through `pcis add` / the CLI; nothing reads an agent's output stream and commits what it asserted.
- **Third-party agent integration.** The plugin and skills interfaces are built and working — an agent runs on them today. What's missing is not code but *independent* evidence: no agent built by a third party has integrated against them yet. The interfaces are done; outside validation is the gap.

- **Verification time inside the signed object.** `verification_time_unix`, bound into the signed
  message rather than recorded beside it. This is the cheap half of the timestamp problem: with the
  time inside the signature, backdating a verification stops being a free edit and requires the
  attacker to move the system clock as well.

  What it does **not** do, stated plainly because the distinction is the whole value of the item:
  it does not make the timestamp third-party trusted. The clock remains the signer's own, and a
  signer who controls the machine controls both. Independently anchored time is a timestamping
  authority's job — RFC 3161 remains the roadmap answer, under **Not ours → State commitment**.
  This item raises the cost of backdating; it does not close the question.

- **Hash external evidence in the gardener's verification log.** A counter-leaf grounded in an
  external source is only as reproducible as that source. Today the log records the reference; if
  the page changes or disappears, the challenge cannot be re-derived and the record asserts a
  grounding nobody can check. Store the SHA-256 of the retrieved evidence — or the full copy where
  size permits — **at challenge time**, so a later reader can distinguish "the evidence moved" from
  "the evidence never said that."

  This is the same discipline as the retrieval trace, applied outward: that layer re-verifies
  content the tree already holds, and this one covers content the tree only points at.

- **Reference JSON fragments with expected SHA-256 in the spec.** An adapter author implementing
  against the canonicalization rules currently has to infer them from prose and guess at their
  formatter's defaults. The spec should carry worked fragments together with the exact SHA-256 of
  their canonical bytes, so an implementer checks bytes instead of reading a sentence and hoping.

  The worked example this needs is already measured. A claim containing non-ASCII text
  canonicalizes to **73 bytes** under the required settings and **131 bytes** if the serializer's
  `ensure_ascii` default is left in place — the non-ASCII characters become `\uXXXX` escapes, so a
  *different message* is signed. Both sides then report success: the signer signs, the verifier
  fails, and neither surfaces a reason, because the claim looks identical in every log. An
  ASCII-only test suite cannot detect it — for ASCII input the two settings agree byte-for-byte,
  so a green suite proves nothing about the contract. That is why the fragments must be non-ASCII
  and why the expected hash has to ship beside them.

- **Gate direct additions — fixtures first, then the gate.** `pcis add` writes into the record with
  no staging and no certification; the README states this in its opening section. The intended
  shape is that a direct add fails by default, with an explicit `--force-bypass-staging` escape for
  the cases that genuinely need it.

  The cost of that change has been measured rather than estimated, because it is not where a reader
  would expect. Refusing direct add by default takes the test suite from **754 passing to 748, with
  6 failures** — and **only 2 of those 6 test `add` itself**. The other four use it as the *seeding
  primitive*: they call it to build tree state which they then tamper with, attack, or inspect. So
  gating direct add is not a CLI flag, it is a test-fixture migration, and the suite has to grow a
  staging-aware way to construct state before the default can move.

  The README quickstart migrates with it — the getting-started example is a bare `pcis add`, and
  changing the default without changing that example would break a new adopter's first run at the
  exact point the documentation promises success.

  **Sequencing, therefore: fixtures first, then the gate, then the quickstart.** Moving a security
  default while its test fixtures are being rewritten underneath it is how a suite ends up migrated
  under pressure and certifying less than it appears to.

> **On the source of these three items, and what it says about the bounds section.**
> They came from an external model read of the public README. Worth recording precisely: the
> reviewer surfaced only bounds this repository already declares — it found the limitations
> section and restated it. That is a real result, and it is the argument *for* keeping that section
> load-bearing: a reader with no access to the source reached the same edges the source does.
>
> It is also the argument that the section is **incomplete**, because the reviewer missed one the
> README does not declare: **confidence sits outside `hash_leaf`.** Leaf hashing covers
> `branch:timestamp:content`, so a leaf's confidence can be rewritten with no hash movement
> anywhere. Verified by execution: changing a stored confidence from 0.95 to 0.10 leaves the leaf
> hash unmoved, the root unmoved, `verify_tree_integrity` returning clean, and the root signature
> still valid. Nothing in the integrity layer covers it.
>
> That matters because confidence is not decoration — it is the input to the belief-stance
> thresholds. So the number the system uses to describe its own certainty is, today, outside the
> tamper-evidence the rest of the record enjoys. A bounds section is only as good as the bounds
> nobody thought to write down, and an external reader confirming the written ones does not test
> for the unwritten ones.

### Shipped — previously in Next

- **Output grounding — verified retrieval trace.** Live on five retrieval paths: the demo server's `query`, `search`, and `run-validation` routes; `pcis search`; and the agent plugin's search. Injected leaf IDs are logged with content hashes and re-verified against the tree at read time: `resolves` / `drifted` / `gone` / `withdrawn`.

  The rule that made it honest: **a detected difference is always evidence; only a pass needs attestability.** A mismatch proves the comparison *could* fail — it just did. A pass proves nothing unless the check had the capacity to fail. So a trace whose content was drawn from the tree, re-verified against a tree that has not changed since, renders **no verdict at all**: that comparison compares a value to itself and is structurally incapable of failing. The record says so rather than showing green.

  Each leaf's current content is hashed and compared directly against the hash recorded at retrieval time. The per-leaf comparison never consults the Merkle root — the root is used only to decide whether a *passing* result can be attested, never to suppress a detected difference. A leaf whose content is edited and whose own hash field is recomputed leaves the Merkle root byte-identical, and an earlier trace still reports it as `drifted`.

  What this does not close is unchanged. It proves **retrieval provenance, not answer provenance** — that certain leaves were fed in and still match the tree, not that the answer used them. Answer provenance is not closable from this layer and remains under **Not ours**.

### Later — real, but further out

- **External witness layer.** Closes *equivocation* — a dishonest operator maintaining two trees and showing different versions to different parties, each verifying under the same key. A signing key held off the machine (a supported deployment pattern) covers a *compromised host*; an independent witness is the separate layer that catches a *two-faced operator*.
- **Multi-agent enforcement.** The documentation describes cross-agent checks the code stages but does not enforce.
- **Bayesian confidence.** Confidence updated by formula from evidence weight, in place of today's heuristic values.

### Not ours — architectural boundaries belonging to other layers

Named so the scope stays honest, not claimed:

- **Identity binding** — tying the record to a real-world or hardware identity is the domain of PKI, DIDs, and runtime attestation (TPM / TEE).
- **State commitment** — committing to current external state, rather than the history-shaped attestation log PCIS is, belongs to consensus and ledger systems (blockchains, state channels, timestamping authorities).
- **Forward secrecy** — protecting past records against a future key compromise is a key-agreement / transport property (ephemeral-key protocols like TLS 1.3 or the Signal ratchet), not something a signed at-rest log provides.
- **Answer provenance** — establishing that a model's output actually drew on the leaves it was given lives in model internals (attribution / interpretability), not in a memory substrate. PCIS records retrieval provenance only; nothing in it compares answer text to leaf content.

---

## Alternatives and differentiation

PCIS competes on two fronts, and the differentiator is different on each:

### vs. AI memory tools — wedge: a verifiable, challenged record

| Project | What it does well | What PCIS adds |
|---|---|---|
| **Memoria** (MatrixOne) | Git-level branching and rollback, hybrid semantic search, broad MCP agent support | A tamper-evident Merkle record plus an adversarial pass; runs as a local JSON file, not cloud-coupled by default. |
| **ByteRover** | Consumer-friendly, 30k+ downloads, agent memory plugin | Tamper evidence, adversarial claim-challenge, and a compliance audit trail. |
| **Letta / MemGPT** | Mature, multi-agent, OS-memory model | Contradiction detection and epistemic hygiene; a Merkle root re-derived from the record's content. |
| **Mem0** | Simple API, easy integration | Claim revision (the gardener) and a tamper-evident record of what the agent held, with the times it recorded. |
| **Traditional RAG** | Fast, scalable, well-understood | A challenged claim record with contradiction detection — retrieval alone maintains none. |

### vs. tamper-evident / audit ledgers — wedge: the self-challenge

These prove the log wasn't edited. Most of them don't test whether the claim still holds — an intact record and a stale belief coexist just fine. That gap is what PCIS is built for.

| Project | What it does well | What PCIS adds |
|---|---|---|
| **ChainProof** | Hash-chained, tamper-evident audit log | An adversarial process that attacks the record's own high-confidence claims. |
| **SignLedger** | Signed, append-only ledger | Contradiction detection and COUNTER entries — proof-of-intact is not proof-of-correct. |
| **Capsule Protocol** | Cryptographic commitment of records | Self-challenge over the committed claims, not just proof they're unchanged. |
| **Signatrust** | Signature-based integrity attestation | Epistemic maintenance: the gardener pressure-tests what was attested. |
| **VCP** | Verifiable claim / credential proofs | Ongoing adversarial re-challenge, not one-time verification. |

**The core distinction:** most AI memory tools solve *retrieval*; audit ledgers solve *tamper-evidence*. PCIS pairs a tamper-evident claim record with an adversarial process that challenges the agent's own high-confidence claims — and **the self-challenge, not the tamper-evidence, is the wedge**. Tamper-evident append-only records are well-established (Certificate Transparency, Sigstore/Rekor, hash-chained logs); a substrate that attacks its own record for contradictions and staleness is the novel part.

---

## Known limitations

### Open defects

Seven defects, found and not fixed in 1.5.0. External anchors and `hash_schema` 2 narrow the first two. What remains of each is stated in the bullet. The other five are unchanged.

- **Bare `verify` trusts its own file.** With no `--expect-root`, `--checkpoint`, or `--cert`, it compares the re-derived root with the root stored in the same file, so a rewrite that recomputes every hash and the root passes. Those flags compare the recomputed root to a value held outside the file. A same-host copy or signing key is not an independent witness, and an anchor does not prevent rollback to an older anchored tree. Synapse authentication is not part of the check. *A test in this repository shows the unanchored case: `tests/test_retrieval_trace.py`, `test_coherent_rewrite_is_caught_when_nothing_else_can_see_it`, rewrites a leaf, re-derives every hash, and asserts that `verify` reports clean. `tests/test_hash_schema_v2.py` shows the same rewrite failing `--expect-root` and `--checkpoint`.*
- **Schema-1 leaves leave confidence, source, leaf id, and the pruned flag outside the hash.** A leaf with no `hash_schema`, or `hash_schema` 1, still hashes only `branch:timestamp:content`. Changing any of those four passes `verify` with the root unmoved; the confidence part is set out in full below. New writes use `hash_schema` 2, which binds every field present on the leaf, and `pcis migrate-hashes` upgrades an existing tree. A checkpoint `"min_hash_schema": 2` rejects a tree that still contains a schema-1 leaf. Until a tree is migrated, the schema-1 gap remains.
- **Links between claims are not checked.** `verify` does not read them and the root signature does not cover them; the combined root over tree and links is written but nothing reads it. *Traced from the code; not yet reproduced end to end.*
- The near-duplicate check compares a new counter only with leaves whose content starts with COUNTER:. Counters written in the gardener's current format carry no such prefix, so they are not compared with each other. Traced from the code; not yet reproduced end to end.
- **The guard against challenging the same claim twice misses current-format counters.** It looks for a `COUNTER: [id]` prefix in leaf content, which counters in the gardener's current format do not carry. *Traced from the code; not yet reproduced end to end.*
- **The `data/` guard covers only `pcis init` and `pcis add`.** Only those two refuse to write into the source repository's own `data/`, and only when no `--dir` or `PCIS_BASE_DIR` is set; `gardener`, `prune`, `decay`, `link` and `sign root` write to the current directory unguarded. *Traced from the code; not yet reproduced end to end.*
- **Applying a staged synapse writes a text leaf, not a link.** `apply_staging` in `core/gardener.py` writes a staged synapse as a `SYNAPSE:` text leaf on the `philosophy` branch. *Traced from the code; not yet reproduced end to end.*

### Other limitations

- Confidence values are heuristic, not Bayesian — formal updating is a Later item (Bayesian confidence, above).
- **Belief-state ownership is unreconciled — a challenged claim carries two confidence numbers.** The *stored* value on the leaf and the *net-under-challenge* value that belief traversal computes at read time can differ, and nothing designates one as authoritative. On the paths a user actually drives — the gardener's commit and `pcis link` — the stored value is never mutated, so only the read-time net reflects a challenge (this is by design). The stored value is rewritten on other paths. Through the Python API: passing `tree=` to `add_synapse`, the batch `recompute_all` (exposed on the demo server's `/api/belief/recompute` endpoint), and `record_outcome` in the action log when the action names a belief. Through operator commands: `pcis decay`, and the refresh option of `knowledge_prune.py --review`. The `add_synapse` and `recompute_all` paths currently *double-count* — they scale the stored value down for a contradiction, and belief traversal then subtracts the same contradiction again at read time. Reconciling which number owns "the belief" is a Later item, tied to Bayesian confidence above.
- **On a schema-1 leaf, confidence is outside the hash, so it is outside the tamper-evidence.** This paragraph describes leaves with no `hash_schema`, or `hash_schema` 1. Schema 2 binds confidence as an exact canonical number (`0.95` and `0.9500004` do not collide) and `verify_tree_integrity` rejects a rewrite of it. For a schema-1 leaf, hashing
  covers `branch:timestamp:content` only. Confidence is not covered. The consequence is direct: a stored
  confidence value can be rewritten with no hash movement anywhere — the leaf hash does not change,
  the branch hash does not change, the root does not change, `verify_tree_integrity` returns clean,
  and the root signature still verifies. Measured, not inferred: changing a schema-1 leaf's confidence from
  0.95 to 0.10 produced no movement in any of those and no error from any check.

  This matters beyond bookkeeping, because confidence is the input to the belief-stance thresholds
  — it is what decides whether a claim reads as confident, uncertain, or contested. So the number
  describing the system's own certainty sits outside the tamper-evidence that the rest of the
  record has.

  The honest bound at the whole-record level: belief state is attested at **ceremony cadence, as a
  blob**. The approved-root claim carries `tree_snapshot_sha256`, a hash of the entire tree file,
  so a ceremony fixes the whole of it — confidence included — at that instant. It never attests a
  *transition*, and it attests nothing between ceremonies. A confidence rewritten and left in place
  is caught by the next ceremony only as "the snapshot differs," with no account of what changed or
  when.

- Semantic search requires Ollama + `nomic-embed-text`; keyword search is always available as fallback.
- Adversarial validator supports Anthropic, OpenAI, Ollama, and any OpenAI-compatible local adapter. Additional cloud providers can be added by extending the validator config.
- No authentication on the demo server — demo is intended for local use only.

These are real gaps. If any of them block you — open an issue.

---

*The still point of the turning model — just needs the turning mechanism to be fully functional.*
