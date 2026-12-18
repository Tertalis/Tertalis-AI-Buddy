# Proposed delivery order

Decision proposal only. No mechanisms implemented. Each row is an independently demonstrable change in AI Buddy. Numbers continue after Laboratory 8. Keep existing application records readable. Where a new contract is required, pin it on new requests only. Preserve old parsers and frozen offers on resumed work. Developer views should ship with each change.

## 9. Protect the record before explaining it

### 9a. Close amendment and activation gaps

**First development slice.** In pack/codeEntry.py receiveInput, preparation, step resumption, processInference and provenance, distinguish work input membership from an inference's frozen opportunity to consider it. Use the existing frozen IDs plus a work amendment sequence and a disposition per input. In host/buddyLoop.py, frontendBridge.py and run.py propagate channel metadata and guard expression.

When B arrives after generation for A, preserve A's generated text as superseded evidence. Default to rebuilding with A+B before any uncommitted actions. Guard against duplicate effects using attempt identity. If effects already committed, keep them and queue B against them. Do not silently repeat a committed action. If continuous input would perpetually invalidate preparation, coalesce an input burst and surface starvation. Explicit silence is a valid disposition. Clarify that disposition means processing opportunity, never proof the model attended to B.

Abandonment is terminal. A generated answer waiting at a breakpoint must never reopen abandoned work or emit an effect. Suspension parks the attempt. A purpose change requires fresh preparation. Apply the same checks to retry, follow-up, direct processing and final effect commitment. Preserve the existing format-error acknowledgement obligation even if the corresponding actions are obsolete.

On every resume check current work state, amendment, dependencies and lifecycle. Park ineligible work without spinning or blocking eligible passive work. Invalidate stale debugger controls explicitly. Hold unsent active expression while inactive. Preserve pending, suppressed and already dispatched distinctions. No automatic wake from explicit inactivity.

**Gate** with test_checkpointC, execution, breakpoint, explicit thinking and proactive fixtures. Insert B before preparation, before execute, during streaming under finish/cancel, at output pause, after action commit and after restore. If B precedes first preparation, the first prompt can legitimately cover A+B. If B arrives after preparation, that earlier attempt never cites B. Abandon at output pause then continue must preserve abandoned status with zero new effects. B retains an opportunity. Old communications never acquire later source IDs. Deactivate or suspend at both pauses and with pending delivery. Resume once. Preserve old contract and edits. When a prepared prompt is superseded before submission, reoffer its unsubmitted lifecycle notices once on the next eligible preparation. Record any deliberate removal separately. Missing legacy evidence displays unknown.

### 9b. Make passive coverage honest

Separate primary review, incidental association and self-output exemptions for each source and review purpose. In _renderPassiveStep and _processPassive alternate bounded experience and memory quotas, using a rotating first kind when batch size is one. Advance contiguous watermarks only through committed reviewed records or explicit exemptions. Include result and coverage in the same outer commit. Mark edited-away inputs unknown. Preserve incomplete attempt evidence.

**Gate** using test_checkpointF and test_explicitThinking. With e1, m1 waiting and new m2, m1 is eventually primary, m2 does not feed its own pass. Also inject a developer m1 between passive preparation and processing. Repeat under sustained inputs, empty batch, invalid output, cancellation, restore and delayed intervention. Reconstruct older coverage conservatively from processed attempts, material IDs and submission evidence. Preview gaps and backfill without automatically replaying old reactions.

### 9c. Show a trustworthy decision trail

Link the communication, work, frozen inputs, actual submission, generation, edits, citations if any, actions, acknowledgement and save evidence in terminal and browser records. Expand mixed passive source IDs. Add bounded selection receipts for preparation and result-time recall, including policy, corpus versions and reasons. Support looking up an excluded ID and recording when reconstruction is impossible. Keep diagnostics out of personal search.

**Gate** using test_checkpointB, test_promptTemplates and ui.test.mjs. Compare default and edited roots with Important State present and record omissions. Explain an auto hit, hidden selection, edited-away item, earlier shown result, a later amendment, an unavailable recall and a passive reaction. No omission claims from current-only state. Bound diagnostic bytes per call and report truncation. Preserve Lab replay of legacy records.

## 10. Establish an operating budget

Depends on 9 for unattended rollout. Start read-only telemetry in parallel with 9a, before retaining new receipts. ID widening can start independently. Work in host save reporting, launcher, record readers, UI ID handling and application schema. Measure logical reads, material bytes, inference bytes, total generations, save queue, lane wait, disk headroom and last durable point. Widen identifiers consistently without changing existing addresses. Add lossless references for equal strings within an inference, preserving effective, original, edited and submitted roles. Give old and new records one reader for preview, follow-up, provenance and Lab.

**Gate.** Round-trip 999999 and 1000000 for each sequence and links. Compare exact old prompts, results, digests and edits through restore. Exercise stale pointers, fallback and save errors on disposable instances. Show projected exhaustion and stop optional generation at a configured reserve. No automatic deletion or silent reduction of save frequency. Document actual rates before increasing workload. [Continuity](06-Continuity.md) defines the risk.

## 11. Make interpretations revisable

Depends on 9a, 9c and compatible record readers. Introduce application-owned contribution and stance records, as-of lookup, correction edges, developer correction by ID and immediate stale guards. Keep ordinary remember useful without requiring structured output. Classify source, interpretation and uncertainty separately. Add a versioned optional proposal for model citations, disambiguation and correction. Validate IDs against the frozen visible set and check stale revisions at commit. A valid identifier is insufficient evidence of entailment.

**Gate.** Preserve Ada the cat versus Ada the person. Distinguish “moved today” from “never lived there”. Answer as known then versus corrected now. Keep contradictory third-party testimony open. Reject future, cross-instance and hidden source references. An edited action retains attribution. A dependent plan becomes reviewable without erasing a delivered reply. One report echoed four times remains one basis. Correct affected old material before applying new ranking.

## 12. Retrieve and compare evidence

Depends on 9c, 10 and 11 for live corrected results. Begin with isolated comparison on 9c. Refactor gather and result-time loads together. Direct-load IDs and range tails, preserve current lexical scoring as an oracle, then compare Unicode postings, aliases, time, open questions, work cues and bounded relations. Enforce correction bundles, repetition control and model-specific prompt budgets. Add Laboratory comparison of candidate sets, exclusions, omissions and actual prompts with no live effects. Embeddings and rerankers remain separate opt-in challengers.

**Gate.** Replay fixed corpora and interventions, showing tie ordering and zero-limit semantics. Verify direct and indexed baseline agree where promised. Rebuild during concurrent changes, after rollback and after switching instance. No stale ID can cross histories. Record full-scan counts, latency and prompt tokens. No correction may be silently separated from a presented stale claim. Optional retrieval methods must improve held-out recall or reduce cost without unacceptable stale exposure or interactive delay.

## 13. Give Buddy persistent questions

Depends on 9a–c and 11. Start with developer-created questions and explicit triggers. Persist open alternatives, evidence versions, obligations and budgets. Map a due slice to ordinary work. Follow a changed assumption into recheck, and carry a question between otherwise completed tasks. Show why it reopened or stopped. Add model proposals for curiosity only after deterministic trigger review.

**Gate.** Stop midway, restore, receive disconfirming evidence and resume once with the relevant delta. Retain unanswered questions without polling. A cycle of child intentions shares one ceiling. Unchanged evidence parks repeat work. A failed dependency becomes visible. No new permission to speak, edit traits or execute tools follows from a question.

## 14. Enable bounded background reconsideration

Requires 9b, measured headroom from 10, 12 and 13. Start with a developer-triggered single slice. Revisit old conclusions when dependencies change, prioritize unresolved contradictions, form labelled associations and summarize episodes from originals. Add fair coverage, reaction deduplication, quiet deadlines, malformed-output isolation and foreground priority before enabling optional recurring operation. Preserve explicitly inactive, resting, quiescent and absent distinctions.

**Gate.** No new input leads to bounded work and eventual idle. Silence never creates its own evidence loop. Under a separately approved background isolation policy a passive parse failure leaves user processing available and preserves a repair case. Otherwise retain the current global pause and limit background trials to supervised sessions. Active input interrupts at the next safe boundary. Restore budget and cursor without duplicate effects. A summary invalidated by a correction cannot silently supply an old answer. Inspect repeated days and competing instances before raising caps.

## 15. Experiment with recollection and forgetting

After 11–14, vary spontaneous accessibility, rehearsal and reconstruction independently in the Lab. Compare exact, uncertain and distorted retellings. Keep deterministic explicit evidence access, action permissions and developer history independent. Treat a request to stop using information separately from cognitive decay. Require an explicit policy before any destructive deletion or intentionally inaccurate live behaviour.

**Gate.** Demonstrate one retained but inaccessible item, a later cue restoring access, an incorrect recollection corrected against its source and a protected item excluded through every declared path. The historical event and its audit trail remain unchanged during cognitive experiments.

## Evaluation contract

Begin with small, annotated histories and controlled outputs. Reserve different episodes for tuning and held-out comparisons. Include English and Czech, ambiguous names, topic shifts, dates, source disagreement, hypotheticals, silence, old save versions and multi-instance isolation. For each query label required sources, alternatives, superseded or forbidden evidence, expected time scope and whether abstention is correct. Capture a rationale for disputed labels.

| Layer | Compare on the same histories |
|---|---|
| Mechanics | Exact IDs, states, one effect per accepted attempt, coverage gaps, deterministic ordering, recovery and no Lab mutation. Any cross-instance leak, future citation or unacknowledged input loss blocks promotion. |
| Retrieval | Required-source recall at k, first relevant rank, unique evidence roots, correction coverage, stale-only exposures, and coverage with zero word overlap. Count queries with no answer separately. |
| Rendering | Required evidence surviving submission, token cost, truncation, placement and operator edits. Change order alone to test position. |
| Behaviour | Blind assessment of supported answers, justified silence, abstention, temporal accuracy and inappropriate certainty. Compare repeated runs per model, also injecting the correct passage to separate selection from reading errors. |
| Operation | Cold/warm 1k, 10k, 100k and feasible larger synthetic corpora. Report p50/p95 input-to-first-action, longest background delay, GPU occupancy where available, peak RAM, latest and cumulative disk, save/restore and rebuild time. Hold content lengths and call mix constant. |

Record Windows, Python 3.15 build, model and quantization, llama.cpp build, context, template and policy hashes, sampling settings, seeds where supported, instance identity and evidence horizon. Use a disposable save copy for future failure trials. Compare active alone, competing idle work, another instance and Lab switches. Report sample counts, uncertainty and regressions by scenario. Do not collapse all results into one relevance score. No tests were executed in this investigation.
