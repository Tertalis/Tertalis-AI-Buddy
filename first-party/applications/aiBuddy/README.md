# AI Buddy

**Status: experimental. Checkpoints A to F verified by the user on Python 3.15; browser UI and managed llama.cpp implemented. A two-call Qwen3 4B check of explicit thinking and recent-experience use passed locally; broader model behavior remains experimental.**

AI Buddy is a continuously running AI companion built as a Tertalis AppPack.
Requirements and design: `ai-buddy-conceptual-design.txt`,
`ai-buddy-initial-materialization-requirements.txt` and `ai-buddy-handoff.txt`.
How it is implemented and why: `ai-buddy-implementation-design.txt`.

## Prompt configuration at runtime

Edit the JSON5 prompt files, then use terminal `/prompt-reload` or browser
Developer tools **Reload from disk**. **Inspect active** / `/prompt-config`
reports the accepted configuration revision, digest and source layers. Invalid
reloads do not replace the active composition; already prepared/generated
inferences keep their original prompt and permissions. See
[prompt configuration](prompt-configuration.md) for ignored local files,
editor overlay precedence and disabling it. Revision advances only for a
different effective content digest and survives saved-instance restarts.
Use **Preview** in Developer tools or `/prompt-preview [workId]` to inspect
the frozen current prompt or freshly render actual open work without preparing
an inference. The editor overlay can be supplied manually; visual editing is
a later increment.

## How it runs (application execution, step 6)

AI Buddy runs executor-driven: `pack/manifest.json` declares the step
`aiBuddy.step@1`, and the platform executor runs it (and the Jobs the host
submits) on its own worker. One step does one phase: process a generated
inference, execute a prepared one, or prepare the next one. It then asks to
run again now, to sleep until the next due time (a delayed task, a periodic
check, an expiry), or to stay idle until something happens. A breakpoint
and `/pause` are idle too, not a polling loop. The host adapter
(`host/buddyLoop.py`) has no loop of its own: it submits your messages,
interventions and debugger actions, reads through inspection, shows what
happened, delivers what AI Buddy says, and then acknowledges it.
A step that fails pauses AI Buddy ("driver paused"); `/continue` resumes.
Breakpoint mode and pauses belong to one run: after a restart breakpoints
are off (unless `--break`) and nothing is paused.

## What it does (Checkpoints A to F)

When active and otherwise idle, Buddy starts a conversational episode after
15 seconds. It gives runnable tasks/background work priority and waits at least
60 seconds after a delivered initiation before another. After five unanswered
initiations, the fifth politely closes and Buddy rests. It may rest earlier.
Internal thinking/recall steps and multiple speech fragments in one turn do not
count as extra initiations. A user reply ends the episode and suppresses unsent
proactive speech. Deliberate rest never wakes itself for conversation.

A nonempty browser message draft pauses proactive scheduling and unsent proactive
speech, including a generation already in progress. The browser sends presence
only (no draft text) immediately, then renews every 10 seconds. Clearing the draft
restores the initial quiet grace. Lost/closed browsers release their hold when
the 45-second lease expires; multiple windows have independent leases. Typing
does not record a message, reset the five-initiation budget, block ordinary work
or wake a resting Buddy. Sending the message still ends the unanswered episode.

Edit `pack/conversation.json5` to change `enabled`, `initialDelaySeconds`,
`intervalSeconds` or `maxInitiations`, then restart. Runtime `aiBuddy.proactive`
settings can override these defaults. Timing must be positive and at most one
day; the initiation limit is an integer from 1 to 20. Prompt guidance and closing
wording are the `conversation.*` phrases in `pack/prompt-parts.json5`.
Counts and deadlines survive saves/restarts. Failed/uncertain delivery holds
follow-ups; the existing transport remains at least once across restarts.
Silent completion or provider failure ends the episode and rests without retrying
automatically. Explicit wake/activation or actual user participation permits a
fresh episode; periodic work and debugger resume do not reset its budget.
The Situation panel and status inspection include the episode state/count.

- Creates an instance with an authoritative personality (`pack/personality.json5`,
  copied into Application state at creation) and empty personal memory.
- Records each user message almost literally and establishes a thing to do.
- Builds a fresh, situation-first prompt for every inference. No chat history.
- Requires one nonempty `<thinking>...</thinking>` block before commands in
  newly prepared inferences. Thinking first considers latest experiences and
  changes, then input and the possible action. Commands inside thoughts are data.
  Thought-only silence is valid. Invalid responses pause before any action;
  `/edit` and `/continue` repair/revalidate, or `/retry` explicitly regenerates
  with the same prompt and retains the rejected attempt. No automatic retry loop.
- Breakpoint mode (`/break on` or `--break`) pauses twice per inference:
  before it (`/show` and `/edit` the prompt) and after the model answers but
  before anything in the answer is acted on (the response is printed; `/edit`
  it if you like). `/continue` goes on from either pause. `/raw` shows the
  last inference record with raw output and timing.
- At a response pause, `/ask <text>` (browser: Follow up) sends a follow-up
  message to the model with the whole conversation so far: the prompt as
  sent, its response and earlier follow-ups. Use it to ask why it did
  something. The reply is shown, never acted on, and never part of later
  prompts; `/use` (Use this reply) makes it the response to act on instead.
  For an invalid response, `/accept` (Accept anyway) acts on it without the
  format check: closed known actions anywhere are used, the rest is thinking.
- Treats only text inside `<say>...</say>` as speech (provisional contract).
  Declining to speak is valid.
- Saves after changes and restores on the next start, including an inference
  that was prepared but not yet run.
- Memory (Checkpoint B): user messages and AI Buddy's own communication are
  kept as almost-literal experiences. AI Buddy can store deliberate memories
  with `<remember>`, each linked to the processing and messages it came from.
- Each prompt includes a few recent experiences and automatically selected
  memories that may be relevant, or says plainly that none were found.
- `<recall>` lets AI Buddy search its memory mid-thought; the undertaking
  continues with a fresh prompt containing its earlier steps and the results
  (or "no further memories"). Continuations are capped.

- Things to do (Checkpoint C): user input, tasks, rechecks, choices and
  deterministic periodic checks, with dependencies, scheduled times, expiry,
  suspend/resume/abandon/amend. Eligibility and selection are decided
  separately and the reasons are recorded (`/schedule`).
- Directives: State and Important State information (`/info`, `/info!`),
  Queue (`/task`), Important (`/task!`, `/important`), Interrupt (`/now`) and
  Choice (`/choose`). AI Buddy can set itself later work with `<intend>` and
  keep thinking with `<continue>`.
- New user input amends an open input undertaking. `--interrupt-policy cancel`
  stops a running inference for new input and keeps its partial output as an
  incomplete step; the default `finish` lets it complete first.
- Prompts show elapsed and active thinking time, with configurable pressure
  to conclude based on active time only (debugger pauses are not counted).

- Minesweeper (Checkpoint D): a deterministic game whose state lives in AI
  Buddy's state, independent of inference. It is an optional activity that
  uses spare time and always yields to input and other work. Start with
  `/game`, view with `/board`; AI Buddy can start one with
  `<activity>minesweeper</activity>` and stop with `<stop>`.
- Rule-based play (default for new games): every move applies one of AI
  Buddy's Minesweeper rules. Each step, the model sees its numbered rules
  (small pattern grids) and the board, and either writes
  `<apply>N: row,column</apply>` or `<norule>why</norule>`. Nothing checks
  that the rule's pattern really is there; the move is simply made.
  `<norule>` leads to a rule-writing step, in which the model writes a new
  rule in the pattern format (or revises/retires one of its own). Three
  protected base rules come from `pack/rules.json`: opening (every cell
  hidden: reveal a random cell), corner one, and edge 1-1-1. A loss is
  reviewed with the board as it was just before the fatal move, the
  board with every mine, the rule applied and the thinking behind it.
  A new game then starts (`aiBuddy.minesweeper.newGameAfterReview`).
  Rule breakpoints (on by default; `/break rules on|off`,
  `--no-rule-break`, the browser "Rule breaks" toggle) pause before and
  after every rule-writing or review inference, like breakpoint mode;
  the terminal prints the prompt and the response. `/board!` and the
  browser game panel show, for the developer only, whether each applied
  rule's pattern really fitted. Free play with `<reveal>`, `<flag>` and
  `<unflag>` remains available (`/game ... free` or
  `--settings '{"minesweeper": {"play": "free"}}'`) and applies to
  games saved before rule-based play; a related message can act on a
  free game. Details: implementation design section 21.
- Lifecycle: active; resting (`<rest>` or `/rest`: optional work waits, other
  work wakes it); explicitly inactive (`/deactivate`: input is recorded but
  not processed, only passive periodic checks run, nothing wakes it except
  `/activate`); application quiescence (`/quiesce`: no processing at all).
  The first prompt after activation or a restart says how long AI Buddy was
  inactive or the application was not running.

- Rules (Checkpoint E): ordered, scoped instructions shown in prompts where
  they apply (`general`, `minesweeper`, `user-input`, `task`). Initial rules
  come from `pack/rules.json` and are protected. AI Buddy can establish rules
  (`<rule>`), change its own editable ones (`<revise>`, `<reorder>`,
  `<retire>`) and skip one for an occasion (`<disregard>`); changes to
  protected rules are rejected and recorded. Losing a game establishes an
  investigation that shows the final board with all mines. Developer: `/rules`,
  `/rule`, `/rule+`, `/revise-rule`, `/retire-rule`, `/order-rule`, `/protect`,
  `/unprotect`. In the minesweeper scope, developer rule text with a
  `pattern:` (or `when:`) line is parsed as a rule definition.

- Passive processing (Checkpoint F): memory processing (reflections on
  memories not yet reviewed, and scheduled reactions) and salient-subject
  generation (up to N optional candidate tasks that expire unstarted). Both
  may run while AI Buddy is inactive or resting, never speak or wake it, and
  reach active processing only through ordinary retrieval and reactions.
  Start them with `/reflect` and `/salience`, or periodically, e.g.
  `--settings '{"periodic": [{"name": "reflect", "everySeconds": 1800, "establishes": "memory-processing"}, {"name": "ideas", "everySeconds": 86400, "establishes": "salient-subjects"}], "passive": {"maxCandidates": 3, "candidateLifetimeSeconds": 86400}}'`.
  Nothing passive runs by default.

- Browser UI (Checkpoint G): `run.bat` prints a `Browser UI:` link (add
  `--open` to open it). Open it in any local browser, in one or more tabs:
  conversation with an input box, live inference output with Stop, the
  breakpoint editor (Continue sends an edited prompt or response; Follow up,
  Use this reply, Accept anyway, Retry generation), things to do,
  situation, Minesweeper board, diagnostics, the last 200 inferences, and
  developer tools for every read and intervention the terminal offers.
  Clicking an inference (or any record id in diagnostics) shows what was sent
  to the model and what came back, loaded on demand. The link carries a
  private access token after `#`; it changes every start. F5 / Ctrl+F5 keep
  working in that tab; a new tab needs the link (`/ui` prints it again).
  `--no-ui` runs terminal only; `--ui-port` fixes the port.

## Layout

```
pack/          AppPack (manifest, codeEntry.py, personality.json5, rules.json,
               prompt-template.json5, prompt-parts.json5,
               ui/ browser UI CodeEntries)
host/buddyLoop.py       host adapter: submits Jobs to the executor, inspection reads,
                        mirrors steps into events, delivery and acknowledgement
host/frontendBridge.py  adapter <-> browser UI channel (tracks and Invocations)
host/llamaManaged.py    trusted composition for the platform-managed llama.cpp server
llama.example.json5     commented example; copy to llama.local.json5 (ignored by Git)
requirements.txt        application Python dependencies (json5)
run.py         launcher (terminal + browser UI)
run.bat        Windows launcher using the root python-embedded
local/         saves (ignored by Git)

Tests live with the repository's other tests, in
tests/first_party/applications/aiBuddy/ (runtime-contract tests with a
scripted stub provider; conftest.py holds the shared harness).
```

## Running

1. Run the root Tertalis `setup.bat` (it installs `json5`, which
   `requirements.txt` here also lists).
2. Choose how the model runs:
   - **Managed (recommended):** copy `llama.example.json5` to
     `llama.local.json5` (ignored by Git) and fill in your `llama-server`
     path and models; the comments explain each setting. Tertalis then starts
     and stops `llama-server` itself, and you can switch between the
     configured models while AI Buddy runs: `/model` lists them, `/model <name>`
     switches, or use the model selector in the browser UI. Switching to a
     different model restarts `llama-server` with the new weights (seconds to
     minutes, depending on the model); AI Buddy keeps running. `--model <name>`
     selects one before saved work resumes; without it, the saved selection
     is retained. `--llama-config <file>` uses another file.
   - **External:** without `llama.local.json5` (or with `--llama-url`), start
     a llama-server yourself, for example
     `llama-server -m C:\models\your-model.gguf --port 18761 -c 16384`.
3. Run `run.bat` (add `--break` to start with the inference breakpoint on).

**Known limitation (managed mode).** If Tertalis cannot confirm that a
request finished cleanly (for example after cancelling an answer midway, a
timeout, or a malformed reply), it refuses further requests and model
switches until AI Buddy restarts; AI Buddy pauses with "The model server
cannot provide ..." and the inference stays prepared. AI Buddy then lets the
server keep running on quit; end `llama-server` yourself (Task Manager)
before starting again. This is deliberate platform behaviour, pending a
reviewed recovery mechanism. To avoid it, let answers finish: the default
`--interrupt-policy finish` does, `/interrupt` asks for `/interrupt!` while
an answer is running, the browser Stop button asks for confirmation, and
quitting waits up to 30 s for the current step. If AI Buddy cannot stop
cleanly, quitting says so ("did not stop", "shutdown incomplete"), skips the
final save and exits with code 1.

Useful options: `--llama-url`, `--context-window`, `--temperature`,
`--max-tokens`, `--timeout`, `--new`, `--load <applicationId>`, `--list`,
`--memory '{"recentLimit": 4, "automaticLimit": 5, "recallLimit": 5, "maxContinuations": 4}'`
(the defaults shown), `--interrupt-policy finish|cancel`, and `--settings` for
further options, for example
`--settings '{"periodic": [{"name": "heartbeat", "everySeconds": 10}], "intentionLifetimeSeconds": 86400, "timePressure": [{"afterSeconds": 3, "text": "..."}]}'`.
By default the most recently used instance is loaded; `--new` creates another.

Plain lines are messages to AI Buddy. `/help` lists developer commands.
Lines prefixed with `[diag]` are diagnostics, never AI Buddy speech.

Inference failures include execution diagnostics: the failing stage (`ensure-model`
or `llm-run`), model/provider, prompt size and hash, prepared configuration revision
and hash, and safe execution conflict state/counts when available. Generation
failures also retain these fields as `errorDiagnostics` in the inference record
(`/record i000001` or browser record details). A `failed` conflict can follow a
server launch failure; inspect the llama-server console for the startup cause.
Provider-private launch arguments and payloads are not included.

## Prompt configuration and inference metrics

Prompt order, wording and command descriptions are editable in the JSON5 files
under `pack/`. See [Prompt configuration](prompt-configuration.md) for the format,
overrides, paths and saved-instance compatibility. Reload at runtime or restart to apply changes.
The browser developer **Prompt Composer** edits ordered roots and named
definitions, previews a draft against committed work, and applies validated
run-local changes. Apply never writes files; Save applied edits persists to
the separate ignored editor overlay after validation, with explicit clear
controls and stale-source checks. Save and active reconciliation are separate
developer Jobs; hand-authored local files are not changed. Optional hot reload
(default off) is controlled by /prompt-watch or browser Developer tools.

The browser's Inference section, recent history and record viewer show total
provider duration, observed time to generation and generation tokens/second.
Time to generation starts immediately before the LLM invocation and ends at the
first nonempty content or reasoning delta; it excludes queue time, model loading
and breakpoint pauses. Metadata-only events do not count. A provider that hides
reasoning can expose only the first observable content, not the server's exact
first-token time. Record details identify which kind was observed.

Speed uses valid llama.cpp `timings.predicted_n / timings.predicted_ms`, or its
reported `predicted_per_second`. It never uses chunk or word counts, or divides
tokens by the total request duration. Missing/invalid evidence and older records
show an unavailable marker. Failed/cancelled calls receive no successful metrics.
Only small numeric evidence is retained, without copying private reasoning
metadata. Metrics do not alter the managed-cancellation limitation.

## Verification

From the repository root, after setup:

```powershell
.\python-embedded\python.exe -X frozen_modules=off -m pytest tests\first_party\applications\aiBuddy
```

Instances saved by earlier checkpoints are migrated to the current state
schema when loaded.

These tests use a scripted provider: they check orchestration, state and
persistence, not model behaviour or retrieval quality.

## Inference Laboratory

Open a generated inference in the browser record viewer and choose **Replay
submitted prompt**. This sends the original submission, including developer
edits, through the selected provider and model. The replay shares the executor
and can delay other work. Its raw text (including explicit thinking) stays in
the viewer. Closing the record discards the display without cancelling the
request. The Laboratory parses the response without applying any actions.

New records capture supported request options. Older records and requests with
unrecognized options show a warning before using current settings. A different
provider or model selection blocks replay. An external server's default model,
server settings and sampling can change, so outputs may differ.

Choose **Edit experiment** to copy the submitted text and generation settings
into a temporary draft. Change temperature, maximum tokens, seed, top P, top K,
min P, repeat penalty or timeout, then choose **Run experiment**. Clearing a
populated field removes that option for the run, leaving the provider default.
The pinned llama.cpp driver does not accept stop sequences. Model selection
and native reasoning settings remain protected by the replay checks.

Each result shows the raw reply and a snapshot of the request. Unlisted
custom options stay hidden. Provider defaults may be resolved on the server.
Run again with the same draft, **Reset draft** to restore its starting values,
or replay the original submission independently. Closing or switching records
discards the draft and result. Experiments never save prompt overrides.

Both replay and edited runs show **Parsed response** using Buddy's normal
result parser and the source inference's result contract. Expand **Thinking**
to inspect the parsed thought. A format error leaves the raw response visible
without pausing Buddy. A past manual acceptance of malformed output does not
carry over to new generations.

Commands are grouped by tag. The preview checks the original prompt's
offered actions, work type and recorded availability, even if an edited
prompt asks for different actions. Older records without an offer list use
legacy restrictions with a warning. Passing these checks does not predict
state-dependent outcomes such as whether a game move is legal, a memory
exists, or a rule can be changed. No action handler is called.

### Comparing runs

After a successful run, **Compare runs** starts with the original generation
in A and the newest result in B. Choose either column to compare two replays
or experiments. A stays selected across runs. Expand the paired sections for
explicit thinking, raw responses, submitted prompts and settings. The original
column uses the model's generated text, even if a developer later replaced
the output. Its interpretation is a fresh preview under the recorded contract.

Token usage comes from provider-reported prompt, completion and total counts.
Generated tokens and speed use the same timing evidence as normal inferences.
These counts can differ. A dash means unavailable, including for historical
records without usage. First generation measures time from invocation to the
first observed content or reasoning fragment. The viewer receives no private
provider reasoning channel or live stream.

Successful runs stay in this viewer until **Clear runs**, Close or another
record is opened. Clear runs keeps the draft. A failed request leaves both
columns intact. No comparison history is saved to Buddy.

### Saved experiments and batches

1. Open a generated inference and choose **Edit experiment**. Edit the
   prompt and controls, then set **Runs** (1–50, initially 3).
2. **Save experiment** downloads a JSON draft with the source ID, submission
   digest, provider, model, prompt, editable settings and run count. Rename
   the file to organize variants. **Load experiment** restores a draft on
   the matching source record after validation. Loading never starts a run.
   Settings outside the editable controls still follow replay rules.
3. **Run batch** repeats one fixed draft sequentially. Every request goes
   through the normal Laboratory checks and shares the executor. A fixed
   seed can produce identical responses. **Stop batch** lets the outstanding
   request finish. Closing or switching records prevents further submissions.
   A request failure stops the batch without retrying. Completed runs remain
   available in the open viewer. A malformed model response is a completed
   generation with a format diagnostic.
4. **Export results** downloads the original and all completed viewer runs
   as a separate JSON report, including prompts, raw outputs, interpretation
   and available measurements. Reports are for analysis. Load a saved draft
   to repeat an experiment.

These are plaintext browser downloads that can contain sensitive prompts
and responses. The viewer does not automatically save files or write
experiments into Buddy's memory, prompt configuration or work queue.

### Starting from current state

The **Inference Laboratory** panel works without a historical inference.
Use **Preview work** for a fresh rendering of the current selection, or
**List open work** to choose a specific item. Deterministic work and work
with no material to process may have no prompt. Preview does not create
scheduled work, prepare an inference or consume a pause.

**Preview message** renders a hypothetical user message with the actual
retrieval and prompt builder. If user-input work is already open, the
message joins that work in a temporary view. Preview does not send the
message or simulate scheduling and lifecycle changes. Temporary identifiers
in the evidence do not refer to newly committed records.

To experiment with definitions, load and edit **Prompt Composer**, then
check **Use unapplied Prompt Composer draft** before previewing. Finish
parsing raw JSON5 edits first. The preview checks the draft against the
active configuration and does not apply or save it. Expand **Retrieval and
composition evidence** to inspect the inputs and configuration digest.

Preview never calls the model. The first generation becomes comparison A.
Edit and rerun against the same captured context, or close and capture again
to refresh it. **Open saved snapshot** loads a downloaded experiment without
requiring the original work to remain open. It restores the edited text,
controls and captured permission evidence, not the underlying memory or
Composer definitions. Evidence from a file describes that file only.

### Trying a different model

In either experiment editor, **List models** reads the managed llama.cpp
catalog. Choose a model before starting a run or batch. Ordinary historical
replay still uses the original selection. External servers retain their
configured model. The Laboratory never writes Buddy's model selection.

A different model can require two server reloads per run, including each
batch iteration. The shared executor can delay Buddy. The Laboratory tries
to restore the selected profile before returning, including on failure.
A restoration failure stops the batch and reports an error. An unknown
server state may require restarting the application. Generation latency
excludes these reloads.
