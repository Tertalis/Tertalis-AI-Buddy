# Tertalis AI Buddy

**Status: experimental terminal and browser application; checkpoints A-H implemented.**

AI Buddy is a continuously running, locally oriented Tertalis AppPack with
personality, memory, work scheduling, developer breakpoints, Minesweeper,
rules and passive processing. See the
[application README](first-party/applications/aiBuddy/README.md) for behavior,
configuration, developer commands and experimental limits.

The AppPack and terminal launcher live under `first-party/applications/aiBuddy/`;
application tests live under `tests/first_party/applications/aiBuddy/`.
The browser UI includes recent inference history and on-demand record details,
with observed generation latency and provider generation throughput when available.
Prompt composition and wording are editable through Application JSON5 templates;
see the application README for overrides and saved-instance behavior.
Active, otherwise-idle Buddy can initiate conversation, with five unanswered
delivered initiations including a polite closing before rest. Timing and limits
are editable in `first-party/applications/aiBuddy/pack/conversation.json5`.
New responses require an explicit thinking block before actions; invalid output
pauses for repair or an explicit retry. Latest-experience snapshots and native
reasoning request controls are documented in the Application configuration guide.
Voice features remain future work.

## Adopted platform

This combined checkout adopts Tertalis/Tertalis `integration` commit
`9cb9b39e431dcfbf6848e57ead820ba84aabc6ba` (2026-11-29), replacing the
previous accepted platform `f26210af0d179dc29ecc0543cbbb035efa7ebc5d`.
All 291 shared platform paths match that target. Platform `docs/`, `design/`
and operational `ai-workflow/` files are excluded; the application routing
stub and application-owned orientation are preserved.

Independent Windows/Python 3.15 adoption check: 2,109 combined tests passed.
Native tool verification and launcher help/list checks passed. A Chromium
check using the real managed adapter with simulated process/readiness/HTTP
passed model selection A to B, inference and record details using B, refresh,
and Stop confirmation before model metadata arrives. No real model run is
claimed. The new platform supplies Job cleanup containment, completion
callbacks, clocks, and opt-in executor/lifecycle support. The later accepted
Application revision `9bfd07c4` uses executor-driven steps with ordered delivery
and interruption handling, retaining this exact platform dependency.

## Getting the development environment ready

On Windows, clone the repository and run the platform's root setup script:

```powershell
git clone https://github.com/Tertalis/Tertalis-AI-Buddy.git
cd Tertalis-AI-Buddy
.\setup.bat
```

This prepares the platform's repository-local Python runtime and developer
tools. It does **not** create an AI Buddy application or start a model server.
Start an external llama-server, then run
`first-party\applications\aiBuddy\run.bat`; see the application README for
`--llama-url`, `--break` and other options. AI Buddy requires Python 3.15. See
[SETUP.md](SETUP.md) for prerequisites, Python versions and the explicit
fallback to Python 3.14.

For the combined platform and AI Buddy tests, after setup:

```powershell
.\python-embedded\python.exe -X frozen_modules=off -m pytest tests
```

This is the repository's general test entry point; it is not evidence that
the test suite passed during migration. Individual test modules may require
their documented environment or external prerequisites.

## Development direction and boundaries

AI Buddy uses the first-party llama.cpp provider in managed or external mode,
with an application-owned loop driving Jobs and terminal and browser controls.
Managed mode reads the application-local `llama.local.json5` catalog (copy the
application's `llama.example.json5`) and supports model selection while running.
External mode remains available with `--llama-url`. See the application README
for setup and the retained managed-cancellation limitation. Voice capabilities
remain separate work.

The AI Buddy workstream owns application-specific behavior. Reusable
runtime, hosting, communication and service facilities belong to the
Tertalis platform and should be proposed to its integration workstream
when genuine gaps are encountered. AI Buddy should be able to coexist
with other Tertalis applications without setting up an independent,
uncoordinated model/resource authority.

## Shared AI development coordination

This repository participates in the shared Tertalis development coordination
system. The sole canonical protocol, inbox and workstream state reside in
[Tertalis/AI-Workflow@integration](https://github.com/Tertalis/AI-Workflow/tree/integration/ai-workflow).
Local `ai-workflow/` files are routing stubs, not operational records.
Consult the canonical AI Buddy handoff, workstream state, index and protocol
before claiming ownership or making coordinated changes.

The clone command above checks out the default `main` snapshot. For ordinary
authorized development, clone with `--branch integration` instead.
Modification of `main` requires explicit user authorization.

Read [AGENTS.md](AGENTS.md) for AI development orientation and protocol.
Platform and application revisions are adopted through explicit,
verified integration, not by automatically tracking new platform commits.

## Releases

No usable AI Buddy release exists yet. A future Tertalis PackageManager,
AppPack distribution model and `tertalis` CLI are architectural direction,
not currently available installation or run commands for AI Buddy.
