# AI Buddy prompt configuration

Proactive conversation uses the active template's required situation source.
Its `conversation.context`, `conversation.guidance`, `conversation.previous`
and `conversation.closing` phrases describe the current ordinal/limit, previous
unanswered turns and final closing. The engine allows only say, remember, recall,
continue and rest for this activity, regardless of template overrides. Speech
ends a turn; internal continuations before speech remain bounded by the existing
memory continuation limit. Timing/limit defaults live in `pack/conversation.json5`
and accept runtime `aiBuddy.proactive` overrides. All JSON5 property names and
strings stay double-quoted. Conversation timing still uses its existing startup settings.

Prompt order and wording live in `pack/prompt-template.json5` and
`pack/prompt-parts.json5`. Both use `"format": "aibuddy.prompt-template@2"`.
Property names and strings are double-quoted; JSON5 comments and trailing commas
are supported. The three template roots are `"active"`, `"memory-processing"`
and `"salient-subjects"`. Root arrays are joined with blank lines; arrays inside
a part are joined with newlines. Empty sections are omitted.

The template's `"templates"` object supplies ordered compositions. The parts
file's `"parts"` object defines named sections and command descriptions; its
`"phrases"` object contains wording used while describing material, undertakings,
previous steps, game state and lifecycle notices. Code supplies current facts,
data and eligible actions. Initial rules remain in `rules.json`; saved and
runtime-created rules remain Application state.

For example, this is a complete **override file**:

```json5
{
  "format": "aibuddy.prompt-template@2",
  "parts": {
    "introduction": [
      "You are {name}. Consider the current situation below.",
    ],
    "memories": {
      "items": "memories",
      "heading": "Your relevant recollections:",
      "format": "- {text}",
      "empty": "No relevant recollections are included.",
    },
  },
}
```

Launch with `run.bat --prompt-overrides <file>`. `--prompt-template` and
`--prompt-parts` select replacement base files. All relative paths are resolved
against `pack/`, including values supplied through `--settings` as
`promptTemplate`, `promptParts` and `promptOverrides`. Explicit CLI options win
over those settings. An override may contain `"parts"`, `"phrases"` and/or
`"templates"`; each named value replaces its entire definition, without deep
merging.

## Runtime reload and local files

The committed base files are defaults. If no explicit base path is selected,
`pack/prompt-template.local.json5` and `pack/prompt-parts.local.json5` replace
their respective full defaults when present. Without an explicit
`--prompt-overrides`/settings path, `pack/prompt-overrides.local.json5` supplies
an optional hand-edited partial override. Finally, the optional
`pack/prompt-editor.local.json5` supplies a separate partial overlay. All four
local names are ignored by Git. Explicit CLI/settings paths keep their previous
meaning. The editor overlay is the highest disk precedence; each named definition
replaces its predecessor entirely. An applied Prompt Composer replacement sits
above all disk layers for this run. Nothing writes these files during reload or Apply. The explicit Save and Clear
saved actions write only the fixed application-owned editor overlay.

Use the terminal `/prompt-config` command or the browser Developer tools
**Inspect active** action to see which files supplied the active configuration,
the content revision, SHA-256 digest, per-file text digests, per-definition
source roles, and definitions masked by the editor overlay. In particular, reloading a hand-edited definition
does not bypass an editor override. To reload without that layer, use
`/prompt-reload off` or **Reload without editor overlay**; `on` enables it again.
`--no-prompt-editor` (or `aiBuddy.promptEditorEnabled: false` in settings)
disables the saved editor overlay at startup. The run-local toggle is not a permanent
change to startup settings. Neither switch discards applied composer edits.

Edit a file in VS Code, save, then use `/prompt-reload` or **Reload from disk**.
The executor queues the developer Job without interrupting an inference.
The candidate is parsed, structurally validated and render-probed using
representative synthetic contexts. Only an accepted Job activates the
candidate; a parse or probe failure leaves the prior active snapshot intact.
Inspection reports the active run-local snapshot, not an unsaved file change.
The revision is a content revision, not a reload counter. Reloading unchanged
effective templates, parts and phrases leaves the revision and configuration
SHA-256 unchanged. Source-only changes (including a changed comment or
masked definition) update file text hashes and provenance without advancing
the content revision. A different effective content digest advances it once.
An entirely unchanged reload does not even write the prompt marker.
Real rendering retains its state-specific validation; probes do not guarantee
every possible future state.

The content revision and digest are recorded in the Application's committed
Value System at `aibuddy/host/prompt-committed`, persisted with ordinary
SaveBundle saves. A fresh run loads the selected disk files and compares the
digest with the restored marker: the same content keeps its revision, a
different digest advances it once. The marker also includes the current
ApplicationRun ID and a unique run-local transaction token; those identify
the activation attempt, not the content. The ApplicationRun ID changes on
restart. An older save without a marker starts at revision 1: past revision
history is not reconstructed. If an old marker exists, that last recorded
revision/digest is the migration baseline (previous erroneous increments and
unrecorded startup changes cannot be reconstructed). A reload does not save
the source files or persist the overlay enable/disable toggle itself. Applied
composer definitions are not persisted by a SaveBundle; only their active
revision/digest marker is. Restart discards applied composer edits and compares
the newly loaded disk configuration with that marker.
Prepared/generated inferences keep their original prompt, configuration
evidence and offered actions; processing-time diagnostic wording may use the
new snapshot and does not change those permissions. Only newly prepared
prompts use the new composition. Restart loads the current files anew.

## Read-only prompt preview

In browser Developer tools, click **Preview** with **Selected / frozen if
present** to inspect the prepared/generated inference that the current state
would reoffer, otherwise the eligible existing work. In the terminal, use
`/prompt-preview`. A frozen record displays the actual prompt (including any
developer edit) and original rendering evidence/permissions, which refer to
its built prompt, not developer replacement text. The current active
configuration is shown separately. Frozen records do not contain the new
detailed composition trace or omission evidence.

After the first preview, the browser work selector lists existing open work.
Select a specific work item and click **Preview** (terminal:
`/prompt-preview w000001`) to freshly render it using the active configuration
and current committed state, even if a different frozen prompt is pending.
This uses the same context-gathering and renderer as preparation, for active,
memory-processing and salient-subjects work. It returns the exact rendered
text, text digest and character count, ordered composition trace (part
references with source roles, chosen condition branches, data sources and
action omissions), observed material IDs, and eligible/offered actions.
The preview does not contact the provider or tokenizer: exact token count
is unavailable, not estimated.

Preview does not prepare a step or enact scheduling, lifecycle, game/rule
establishment, notices, cursors, inference allocation or delivery; it opens
no memory transaction. A newly unmaterialized game, deterministic work,
no eligible work, or an empty memory-processing batch is explicitly
unavailable. Explicit work selection may show work not currently eligible
to run, and rule-based preview uses only the already committed rules.
The preview describes the snapshot at observation time, not a promise that
a later preparation will produce the same prompt. While a Job is running,
inspection follows the existing runtime lane and may wait for it. Very
large previews can exceed the existing browser transport's 256 KiB result
limit (prompt plus evidence); use the terminal command for the full,
untruncated result in that case.

## Visual Prompt Composer

Find **Prompt Composer** in the browser developer area and click **Load active**.
Choose the templates group and one of the three roots to reorder, add or remove
nodes, wrap a node in a condition, select an Application fact, edit literal text
or follow a named reference to its definition. The parts and phrases groups
allow changing named definitions and adding parts; a whole selected definition
can also be edited as JSON5. Action tags, uncommon or deeper structures and
other unsupported visual constructs remain editable there. **Use JSON5 in
draft** parses the selected definition, but only Preview or Apply validates the
complete configuration. The underlying accepted disk definition is displayed
separately. **Reset draft definition to accepted disk** removes its draft replacement.

There are three distinct states:
- Accepted disk snapshot, including the saved editor overlay if enabled.
- Applied unsaved composer replacements (named values, not deep merges), shared
  by this running Buddy. These mask disk definitions and are tagged as
  `composer` in source evidence, never assigned a fictitious file path.
- Local draft in this browser page, based on the loaded active identity.
  Navigation within the Composer is safe; refreshing/closing the page loses
  local draft changes. Other pages cannot see a local draft.

**Preview draft** validates the whole candidate and freshly renders the selected
existing committed work using it, with the same renderer and omissions/actions
evidence as read-only preview. Even if selected work has a frozen prompt, this is
a hypothetical fresh rendering, not replacement of that prompt; the draft
digest is distinct from active identity and has no assigned revision or run ID.
No inference, new work or mutation occurs. If no suitable work exists,
validation is reported but no prompt is fabricated.

**Apply for this run** activates the validated replacement only when the
developer Job commits. Existing prepared/generated inferences remain frozen.
Apply rejects stale active identities (including source-only changes) and
changes found by re-observing the selected disk files before activation.
The comparison is an observation of files, not a filesystem lock: subsequent
file edits require reload. **Discard draft / load active** forgets only local
draft edits. **Rebase draft** merges locally edited named definitions onto the
latest active layer, requiring confirmation for conflicting definitions.
After a reload that changes the active identity, a dirty draft stays local and
requires explicit rebase or discard, never automatic overwrite.

**Reload disk (keep applied)** rereads and validates disk files, retaining
applied composer replacements above the new disk snapshot; mask evidence and
underlying definitions are updated. The terminal /prompt-reload and the existing
reload controls behave the same way, including when enabling/disabling the saved
editor layer. **Reset applied edits / reload** explicitly clears the run-local
composer overlay and loads the selected disk files, subject to validation
and a matching active identity. In the terminal use `/prompt-reload reset`.
A dirty browser draft stays local until discarded/rebased. If disk or the
resulting composition is invalid, activation fails and the previous active
configuration remains.

### Persisting applied edits

**Save applied edits** saves all active run-local composer replacements into
the fixed ignored `pack/prompt-editor.local.json5`, retaining unrelated saved
editor definitions. It is not Apply: save/clear controls require a clean local
draft (Apply or discard first); no unparsed or unapplied draft is saved.
The saved editor layer must already be enabled. Existing source masks and
file status are shown separately from the active run-local overlay. The
status includes the accepted and observed editor file identities; **Refresh
work list** also refreshes this observation. A missing file may be created
only by Save. Lower/base/hand-authored source files are never rewritten.

**Clear this saved definition** removes only that named saved replacement;
**Clear all saved definitions** writes an empty valid editor overlay (no
file deletion). Both preserve applied unsaved replacements; if such a
replacement masks the cleared definition, reset the applied replacement
separately to reveal the lower layer. These operations validate the resulting
disk-only configuration and effective active composition before writing.
No reset is an implicit Apply of local draft changes.

The Save or Clear action consists of two serialized developer Jobs:
1. Compare the loaded active identity and current disk observations, validate the
   candidate, and stage the editor file write through managed I/O. This Job
   does not stage an active prompt marker or activate anything.
2. After confirmed Job completion, re-observe the exact generated file and
   unchanged lower inputs, check active identity again, and stage activation.
   Save removes the applied replacements now supplied identically by the
   saved layer; Clear keeps applied replacements. Save of identical effective
   content changes provenance, not content revision. Existing prepared or
   generated prompts remain frozen.

There is no atomic cross-Job/Value-System/filesystem transaction or filesystem
compare-and-swap. In particular, the pinned platform commits a Job's Value
System before committing persistent I/O. A write failure may leave the
runtime authority unsafe and require restart, but it does not activate a
saved prompt marker. If the first Job is not confirmed, inspect the editor
file and reload or restart; the UI reports the write as unconfirmed, not
successful. If a completed write cannot be reconciled, retry reconciliation
without rewriting, or deliberately reload disk (which retains applied edits).
The saved file is not reverted by a failed second Job. The file is generated
JSON-compatible JSON5; comments in this application-owned file are replaced.
Hand-edited local files retain their contents and formatting. Writes refuse
observed path aliases, non-regular editor paths, stale active identity and
observed disk conflicts. External changes between the last observation and
managed I/O publication cannot be excluded: do not concurrently edit the
editor file from another process during Save.

Restart reads the saved editor overlay when enabled; applied unsaved
replacements and browser drafts still disappear. Browser transport limits are 64 KiB per invocation and
256 KiB per result; large configurations or previews may exceed those limits.
Use files for larger configuration edits and terminal active preview for large
rendered prompts.


## Optional automatic reload

Use terminal `/prompt-watch on`, `/prompt-watch off` or `/prompt-watch`
(status). In browser Developer tools, use **Enable hot reload**,
**Disable hot reload** and **Watch status**. Watch starts disabled each run;
it is an optional convenience, not a change to the startup configuration.
The host checks the bounded set of selected paths and optional discovery
candidates (including missing local files), using managed I/O observations.
A file change must be stable for at least 0.75 seconds across 0.35-second
samples before a single reload Job is queued. Unchanged accepted files do not
queue a Job merely by enabling watch. Changes to lower files masked by a
composer replacement preserve that replacement. File creation/deletion can
change discovery precedence just as with manual reload.

The Job verifies the watch generation, accepted active identity, file
observations, actual parsed file bytes and discovery decisions; it validates
the resulting candidate and checks the files again before staging through the
same commit gate as manual reload. If files change again before staging,
watch waits for another stable observation. No provider call or inference
interruption is requested by the watcher. Existing inference records remain
frozen. No filesystem-wide atomic or consistent multi-file snapshot is
promised; save related file edits together, and invalid candidates keep the
previous active configuration. A rejected stable invalid candidate is not
retried continuously; edit a file, toggle watch or manually reload to retry.
Status and errors are shown in terminal diagnostics and **Watch status**.

Disabling watch stops new requests and supersedes queued requests; a reload
already staging/committing follows the existing Job outcome. Shutdown stops the
host watcher. Watch is suppressed after an editor Save stages its file write,
until successful saved-file reconciliation or explicit manual reload; this
prevents an automatic reload from staling the two-Job Save transaction. A
failed/uncertain Save can therefore require explicit reload before watching
resumes. The browser's page-local draft is not silently rebased by hot reload:
stale Apply/Preview is rejected and the draft can be rebased or discarded.

Definitions can be literal strings, arrays or nodes:

| Node | Meaning |
|---|---|
| `{"ref": "memories"}` | Render a named part |
| `{"data": "situation"}` | Include an Application-formatted context block |
| `{"items": "memories", "format": "- {text}", "heading": "Memories:", "empty": "None."}` | Format a list or its empty branch |
| `{"if": "hasPersonalMemories", "then": "...", "else": "..."}` | Branch using an Application fact |
| `{"action": "say", "text": "<say>text</say> - speak to the user."}` | Offer an eligible action |

An action can also name an array of tags for a combined description. Its `text`
must be a string or an array of strings. Tags retain their existing meanings;
adding an unknown action name is an error. Mentioning a tag in literal prose
does not grant executable permission. Removing an action entry removes its
permission for newly prepared inferences, including developer-replaced outputs.
Passive roots cannot offer speech or other active-only actions.

Scalar placeholders: `name`, `summary`, `style`, `now`, `movesPerStep`,
`appliesPerStep`, `ruleScope`, `maxCandidates`. Item formats support `text`, `number`, `protection`;
numbered rule formats must retain all three. Helper phrases retain their declared
`p0`, `p1`, etc. placeholders. Use `{{` and `}}` for literal braces. Inserted
messages and memories are never interpreted again as templates.

Data sources: `thinkingProtocol`, `latestExperiences`, `personality`, `lifecycle`, `activity`, `importantState`,
`relevantState`, `recent`, `memories`, `rules`, `situation`, `previousSteps`,
`timePressure`, `material`, `associated`, `openPurposes`. Render `rules` with
`items`, and `situation` with `data`; their numbered mappings are preserved.
The Application controls order within these semantic lists. Facts:
`hasPersonalMemories`, `retrievalEnabled`, `isActivity`, `isChoice`, `canRecall`,
`hasSteps`, `hasRules`, `hasStyle`, `canStartActivity`, `minesweeperRules` (any
rule-based Minesweeper step), `playsByRules` (a play step) and `writesPatternRules`
(rule writing or the review of a lost rules game).

Rule-based Minesweeper adds the actions `apply` and `norule` (parts `action.apply`,
`action.norule`), and the pattern-format `rule`/`revise`/`retire` wording in
`action.patternRule` and `action.patternRuleEdits`. `apply` needs the numbered rules
and the situation. Its situation wording is in the `rulePlay.*` phrases. The
reasons shown to the model when a written rule cannot be used are the
`ruleDefinition.*` phrases, and the reasons a rule application is refused are the
`applyRefused.*` phrases. The rule format's keywords (`name:`, `why:`, `action:`,
`symmetry:`, `pattern:`, the pattern symbols) are syntax read by the parser and are
not phrases.

Configuration is structurally validated before the run starts. Each running
Buddy retains its own snapshot until a successful manual reload. `personality.json5` seeds
new instances; changing it does not replace an existing saved personality.
Prepared prompts and generated responses resume with their original text and
permissions. Older records without rendering evidence retain their legacy
interpretation behavior.

Templates must include `thinkingProtocol`, `latestExperiences`, the undertaking's `situation` (or passive `material`) and
at least one eligible action; choices must offer `choose`. Rule-editing actions
need a displayed numbered rule list, and game moves need the relevant board.
Omitted lifecycle notices remain pending. Only displayed memories count as
shown. Structural prerequisites are checked independently of template section
order; prose correctness remains the author's responsibility.

Unknown names, duplicate JSON5 keys, cyclic references, invalid placeholders and
mixed node properties are errors. Expansion is limited to 32 levels, 10,000
visited nodes and 1,000,000 characters, with errors rather than silent truncation.
These are composition limits, not a model token-budget guarantee. Record details
show the composition, effective configuration digest and rendered sections; the
stored exact prompt remains the evidence of what was sent. The digest does not
preserve the historical configuration files themselves.

## Explicit thinking and latest experience

New inferences declare `aibuddy.result.tags@7` before generation. Output must
start, after optional whitespace, with `<thinking>`. The final literal
`</thinking>` ends the nonempty thought. Use `&lt;/thinking&gt;` if you need to
mention the closing tag in action text. Preambles, plain trailing prose, and
unknown or unclosed actions are format errors. Commands mentioned inside thinking or inside another command's
text are inert data. Thinking alone is a valid decision to do nothing. Native
`<think>` output cannot replace the required block.

The protocol wording lives in `phrases.thinking.protocol`; the parts named
`thinkingProtocol` and `latestExperiences` include the required typed context.
They can be moved in the template but cannot be omitted for new inferences.
The latest snapshot uses recording order and `recentLimit` (default 4), records
its cutoff and previous cutoff, and reports what changed since the previous
preparation of this undertaking. Current input and prior own communication are
referenced where their text is already included elsewhere, with full-text
fallback if that source is omitted. With `recentLimit=0` the exclusion is explicit;
it does not claim that no experiences exist. Mid-inference input enters a later
snapshot through the existing interruption policy.

Invalid output stays generated and pauses before any actions, memory writes,
passive cursor advance or work completion. The browser breakpoint shows the
error and a Retry generation button. Replace response, then Continue to validate
an edit; Continue without an edit revalidates and pauses again. `/retry` or the
button makes a new model call with the original prompt/permissions and retains
the rejected output/timing/metrics in `rejectedAttempts`. There is no automatic
retry or live context rebuild. Interrupted thoughts remain explicitly incomplete.

Older prepared/generated records without `resultContract` keep the legacy
`aibuddy.result.tags@6` parser, including `aibuddy.prompt-render@1` evidence.
New rendering evidence is `aibuddy.prompt-render@2`. Base template/parts files
must be version 2. Version 1 **partial override files** are still accepted over
the new defaults, but replacing a root must retain the new required sources.
These are record/configuration format versions, not platform release versions.

`--native-reasoning off` (default) asks llama.cpp for `reasoningEffort=none` and
`chatTemplateKwargs.enable_thinking=false`. Existing conflicting request options
or a selected model with `serverReasoning=on` are reported as conflicts.
`--native-reasoning preserve` (or `nativeReasoning` in `--settings`) explicitly
retains provider settings. Your private catalog is never edited. Actual support
depends on the model/template/server; an off request is not proof of no internal
reasoning. Observable unexpected native output is diagnosed and remains separate
from application thinking. Existing generation metrics keep their boundaries;
they do not become time-to-action measurements.

Default accumulated-time pressure at 3 and 30 seconds now encourages consideration
and focus rather than immediate conclusion. The 120-second conclusion reminder,
output token limit and bounded continuation policy remain. Pressure wording is
editable through `phrases.thinking.pressure.*`; explicit `timePressure` settings
retain their supplied text. Length alone is not a measure of thinking quality.
