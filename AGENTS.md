# AI Buddy

Work on `integration`. Keep changes local until the user explicitly requests publication. Never infer permission to work on `main`.

## Coordination

Use [Tertalis/AI-Workflow on integration](https://github.com/Tertalis/AI-Workflow/tree/integration/ai-workflow) for all operational coordination. At start or resume, follow [the index and its single-profile routing](https://github.com/Tertalis/AI-Workflow/blob/integration/ai-workflow/index.txt) and [the protocol](https://github.com/Tertalis/AI-Workflow/blob/integration/ai-workflow/coordination-protocol.txt), including the start and finish barriers.

Read the current assignment, `state/ai-buddy.txt`, `handoff/ai-buddy-thread.txt` and `mail/ai-buddy/inbox/` under that canonical directory. Check both integration heads and reconcile local unpublished changes. Use the registry for other workstreams. Keep operational mail and registry data out of this repository.

## Ownership

- Edit `first-party/applications/aiBuddy/` and `tests/first_party/applications/aiBuddy/` for application work. Keep application prototypes here.
- Preserve the pinned Tertalis source and shared facilities. Route reusable platform gaps through Integration. Only adopt a replacement verified by an authorized Integrator.
- Preserve history, branches and existing saves. Use disposable copies for recovery experiments.

## Read what the task needs

- Use [README.md](README.md) for the platform pin and [the application README](first-party/applications/aiBuddy/README.md) for Buddy behaviour. Verify claims against executable paths and relevant tests.
- For platform contracts, consult the current [Tertalis design index](https://github.com/Tertalis/Tertalis/blob/integration/design/index.txt), document status and relevant authoritative design or docs. Check actual availability against the pinned source.
- For Windows setup, use [SETUP.md](SETUP.md). Python 3.15 is required. Root setup prepares platform internals only. Application setup and launch stay application-local.

## Verification

The owner runs tests unless they explicitly delegate execution. Author regression cases and perform focused static checks. Report exact refs, checks performed and unverified conditions. Keep local continuation records current. Do not send routine patches or progress reports unless requested.
