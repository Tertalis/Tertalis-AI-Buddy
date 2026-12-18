# AI Buddy • What Buddy can remember, and what it can reconsider

**Coordinator investigation and development proposal · 18 December 2026 · Investigation baseline at `63ce7b08`**

This report describes the pre-9a implementation. For subsequent changes through 12d, see [implementation design sections 22–30](../../ai-buddy-implementation-design.txt) and the [operating guide](../../README.md).

Buddy already has personal history, deliberate notes, fresh inference prompts, work that can continue across calls and a way to think in the background. What it lacks is a dependable way to distinguish **what happened to it, what it concluded, and what it now thinks after learning more**. Searching more effectively today can bring back a mistaken conclusion with greater consistency.

My recommendation is to start with a small, visible correction to ongoing behaviour. Make a new user message impossible to explain away as part of an older inference. Keep an abandoned answer from being sent. Show precisely which inputs each attempt could have considered. Then give Buddy the ability to change its mind in a way that survives restart.

## The difference a user would notice

You tell Buddy you're taking Miso to the vet. Buddy assumes Miso is your cat. On Wednesday you clarify that she belongs to your sister.

Today the original sentence, Buddy's assumption, a reply based on it, a later reflection and the correction can all compete for prompt space. A local model might resolve this perfectly. On another call the correction might be absent and the same assumption might return through several routes. Four mentions could all originate from one sentence. If the correction came during an output breakpoint, the old assumption could even list the correction as one of its sources.

The desired answer is “I assumed she was yours when you mentioned taking her to the vet. You later told me she's your sister's.” Buddy should still be able to wonder how the appointment went. It should know that a plan is insufficient evidence of an outcome. That combination of a changed belief, an intact episode and a still-open question is a useful first demonstration of continuity.

## Findings that change the order of work

| Finding from source | Consequence |
|---|---|
| An ordinary generated output can outlive a new message or an abandonment at a breakpoint. Some provenance reads use the work as it stands today. | A saved source can be chronologically impossible. Protect the point where a result becomes an action before trusting a richer inspector. |
| Passive review can advance the memory cursor past an unseen note when it writes a new conclusion. Older memories can also wait indefinitely behind experiences. | Track actual primary review separately from incidental exposure and exclusion of self-produced notes. Reconcile old gaps conservatively. |
| Retrieval scores word overlap with a rarity weight. Current input, recent context, previous results, rules, situation and work purpose reach prompts through different routes. | A fluent answer is weak evidence that long-term retrieval worked. Trace from each candidate to the actual submission. |
| Work supports continuations, intentions, rechecks, game investigations, reactions and proactive speech. No general persistent question tracks what has been ruled out. Passive timers default to empty. | Give questions evidence, alternatives, a reason to return and a reason to stop. More frequent generation could amplify existing mistakes. |
| Each full save competes with application Jobs. The pinned store retains generations. A successful ordinary call reads entire material collections multiple times. | Measure operating cost now. Growing unattended workloads without a limit could make an otherwise capable Buddy unresponsive or exhaust storage. |

These are static findings and constructed counterexamples. They establish risks in reachable branches, without measuring incidence. No tests, model calls, browser exercises or benchmarks were performed.

## Recommended sequence

1. **9a–c · Protect input and effects, repair passive coverage, then explain decisions.** Begin read-only save telemetry in parallel. The first demonstration should insert a correction at an output pause, then repeat with abandonment.
2. **10 · Bound operating cost.** Widen record IDs, reduce repeated evidence bytes without losing exact versions, measure save contention and establish workload limits.
3. **11 · Support changing interpretations.** Introduce attributed claims, temporal scope, contrary evidence and corrections together. Continue accepting unclassified, free-form memories.
4. **12 · Improve retrieval under comparison.** Start with Unicode lexical retrieval, work cues, explicit associations and correction-aware evidence packages. Trial embeddings or reranking on cases that remain unsolved.
5. **13–14 · Persist questions, then schedule bounded reconsideration.** Use existing work to revisit assumptions and pursue useful uncertainties. Consolidate for reading while preserving source access.
6. **15 · Experiment with forgetting and reconstruction.** Separate access, belief, accuracy, suppression and deletion. Keep experiments isolated until behaviour is understood.

This changes the preliminary order. Deliberate remembering already exists. Correction belongs with classification, before increasing recall or consolidation. Persistent questions give idle work a purpose. The initial hypothesis about stronger inspection remains worthwhile once the underlying evidence is dependable.

## Decisions for the owner

No decision is needed to understand the report or design the first repair. Implementation and publication remain separate authorizations.

- **Recovery versus storage.** Before reducing save frequency, accepting a loss window, removing diagnostic history or moving evidence outside self-contained saves, decide what loss is acceptable and which historical replays must remain possible. Until then keep existing durability behaviour and cap optional work.
- **Background failures.** The current debugger intentionally stops on invalid output. I recommend an optional mode that parks failed passive work for explicit repair while allowing foreground input. Keep the existing stop until you choose whether that change is desirable.
- **What “forget this” promises.** Suppressing future use, reducing spontaneous recall and physically deleting all copies are different commitments. I recommend separate controls. Do not promise erasure across saves or Laboratory exports without a retention and backup policy.
- **Live personality and fallibility.** Keep stable traits authoritative. Trial imperfect recollection and mood-dependent salience only in isolated comparisons. Decide later whether deliberately increased inaccuracy or self-modification is ever wanted in live use. Natural uncertainty and correction do not require either.

## Reading guide

| Document | Use it to answer |
|---|---|
| [01-Inventory.md](01-Inventory.md) | What did we agree, what changed and which code and tests support each claim? |
| [02-Lifecycles.md](02-Lifecycles.md) | What happens from a message through a mistake, correction, interruption and restart? |
| [03-Design.md](03-Design.md) | How can Buddy distinguish reports, beliefs, recollections and obligations? How should retrieval and reflection work? |
| [04-Roadmap.md](04-Roadmap.md) | What can we build in each increment, where and with which acceptance criteria? |
| [05-Developer.md](05-Developer.md) | How can I investigate an answer and compare alternatives today? |
| [06-Continuity.md](06-Continuity.md) | What survives a failure and what would months or years cost? |
| [07-Review.md](07-Review.md) | What did an independent reviewer challenge and how was it resolved? |

## Evidence boundary

| Source | Revision |
|---|---|
| [AI Buddy integration](https://github.com/Tertalis/Tertalis-AI-Buddy/tree/63ce7b08b262e3d89826dbb6cf23f4e50dbe9f87) | 63ce7b08b262e3d89826dbb6cf23f4e50dbe9f87 |
| [Canonical AI-Workflow integration](https://github.com/Tertalis/AI-Workflow/tree/3b84396fc41c147005fb939f4e6ef36f3ef5bf65) | 3b84396fc41c147005fb939f4e6ef36f3ef5bf65 |
| Tertalis source retained in AI Buddy, per repository README | 9cb9b39e431dcfbf6848e57ead820ba84aabc6ba |
| [Current Tertalis design, read only](https://github.com/Tertalis/Tertalis/tree/5e2734090738f366122cae55e51201b02b4a91dc/design) | 5e2734090738f366122cae55e51201b02b4a91dc |

Source references are relative to the AppPack directory unless qualified. C denotes pack/codeEntry.py. Tests live under tests/first_party/applications/aiBuddy. The source snapshot was assembled via GitHub at fixed commits and checked against blob IDs, without a full Git checkout. It includes the application, tests, relevant pinned platform sources and coordination records. The three original drafts were read separately. The revised combined-scope draft was not independently recovered. The canonical A–F decision record resolves that specific discrepancy.

Five focused reads covered formation, retrieval, autonomous work, inspection and storage. The coordinator checked cross-cutting paths and synthesized the recommendation. A separate reviewer challenged the proposal against source and test specifications. External research informs experimental design only. No live save, private model configuration, performance trace or target hardware was inspected. The documents describe no platform adoption, runtime change, formal acceptance or remote publication.
