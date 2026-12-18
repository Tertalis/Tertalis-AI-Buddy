# file: first-party/applications/aiBuddy/run.py ; version: 23
"""Launcher for AI Buddy: terminal plus browser UI (materialization Checkpoints A-H).

Starts a Tertalis RuntimeHost and creates or loads one AI Buddy Application.
The platform executor runs AI Buddy (its declared step and submitted Jobs);
the host adapter (host/buddyLoop.py) submits work and mirrors what happens.
The launcher reads terminal input: plain lines are messages to AI Buddy;
lines starting with "/" are developer commands (see /help).

Quit stops the executor first: with the managed server the running step may
finish (up to 30 s) before it is cancelled; then the final save, then the
host. An incomplete shutdown is reported and the exit code is 1.

Unless --no-ui is given, the browser UI (frontend.kit + frontend.host) is
activated too and its launch link is printed. The link carries a private
access token in its #fragment; open it in any local browser, in as many
tabs as you like. Python stays authoritative; the terminal keeps working.

Inference uses llama.cpp in one of two modes:
- managed (when llama.local.json5 exists next to this file, or --llama-config
  names a file): Tertalis starts llama-server itself and AI Buddy can switch
  between the configured models (/model, or the browser UI) without restarting;
- external (otherwise, or with --llama-url): start llama-server yourself and
  point --llama-url at it.
Copy llama.example.json5 to llama.local.json5 and fill it in for managed mode.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import webbrowser
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent
REPO_ROOT = APP_ROOT.parents[2]
sys.path.insert(0, str(REPO_ROOT))

from backend.packs.runtime import ManualActivationPlan, PackResolver  # noqa: E402
from backend.runtime import RuntimeHost  # noqa: E402
from backend.runtime.runtimeHost import RuntimeHostStopIncomplete  # noqa: E402

APP_PACK_ID = "aiBuddy"
PLAN = ManualActivationPlan(packIds=("llmDrivers.llamaCpp", APP_PACK_ID))
UI_PLAN = ManualActivationPlan(packIds=("llmDrivers.llamaCpp", APP_PACK_ID, "frontend.kit", "frontend.host"))

HELP = """\
Messages: type any line that does not start with "/".
Developer commands:
  /break on|off     breakpoint mode: pause before each inference (prompt) and
                    after each response, before anything in it is acted on
  /break rules on|off  rule breakpoints (on unless --no-rule-break): pause the
                    same way, but only for inferences that write a Minesweeper
                    rule or review a lost game
  /show             show the paused prompt, or the paused response
  /edit             edit the paused prompt or response in an editor, then /continue
  /continue  (/c)   continue from the breakpoint or a pause
  /retry            retry an invalid generated response (retains the rejected attempt)
  /ask <text>       at a response breakpoint: send a follow-up message to the model
                    with the whole conversation so far (e.g. why it did something);
                    the reply is shown, not acted on; never part of later prompts
  /use [n]          act on follow-up reply n (default: the latest) instead of the response
  /accept           act on an invalid response anyway, without the format check
  /pause            stop starting new work at the next boundary
  /interrupt        cancel the running inference (it stays prepared and paused);
                    with the managed server use /interrupt! (see the limitation in README)
  /model            list the configured models (managed server); /model <name> switches
  /prompt-config    show active prompt revision, digest and source layers
  /prompt-preview [workId]  inspect selected prompt or freshly render specified open work (read only)
  /prompt-watch [on|off]  optional automatic reload; no argument shows status
  /prompt-reload [on|off|reset]  reload files; on/off: saved editor layer; reset: discard applied composer edits
  /raw              raw output, interpretation and timing of the last inference
  /record <id>      show a stored record (e.g. i000001, w000001, e000001)
  /memories <text>  run memory retrieval for <text> and show what is found
  /trail <id> [target] [recall number]  trace a decision or explain a selection
  /stance <mId> [JSON]  inspect history with optional knownAt, knownThrough or effectiveAt
  /revise <JSON>    revise one memory using its expectedRevision and reason
  /review <wId> <JSON>  acknowledge exact reviewRequired revisions for pending work
  /why <id>         provenance of a memory or experience (e.g. m000001)
  /inject <text>    developer intervention: add a memory marked as developer-provided
  /schedule         eligibility and selection as decided now
  /task <purpose>   Queue: establish a task (/task! for Important)
  /later <s> <purpose>       task that becomes eligible after <s> seconds
  /after <wId> <purpose>     task that depends on <wId>
  /recheck <wId> [focus]     reconsider a completed thing to do as new work
  /choose <wId> <wId> ...    Choice: let AI Buddy choose what to do next
  /now <wId>        Interrupt directive: make it current at the next boundary
  /important <wId>  Important directive
  /suspend <wId>, /resume <wId>, /abandon <wId>, /amend <wId> <purpose>
                    (<wId> is an id such as w000003 from /status; "game" or a game id
                    such as g000001 means the undertaking playing that game)
  /info <text>      State information (/info! for Important State)
  /drop-info <sId>  deactivate state information
  /game [WxH] [mines] [seed] [rules|free]  start or resume Minesweeper (/game! for
                    Important); rules (default) plays only by applying rules
  /board            show the current game and recent moves (/board! also shows
                    mines and whether each applied rule's pattern really fitted)
  /activate, /deactivate      explicit AI Buddy activation and inactivity
  /rest, /wake      put AI Buddy to rest, or wake it
  /quiesce, /unquiesce        application quiescence (no processing at all)
  /rules            list rules in order (/rules! includes retired ones)
  /rule <scope> <text>        developer rule, protected (/rule+ for editable);
                    scopes: general, minesweeper, user-input, task. A minesweeper
                    rule with a pattern: line is a rule definition; write \n
                    between its lines, e.g. name: x\naction: flag\npattern:\n.1M
  /revise-rule <rId> <text>, /retire-rule <rId>, /order-rule <rId> <number>
  /protect <rId>, /unprotect <rId>   change whether AI Buddy may edit a rule
  /coverage         preview passive review and historical gaps
  /backfill         review one batch of gaps with all actions suppressed
  /reflect          passive memory processing now (may run while inactive)
  /salience         passive salient-subject generation now (spontaneous candidates)
  /status           AI Buddy state summary
  /personality      authoritative personality
  /budget           inspect disk reserve, activity, save rates and failures
  /save             save now
  /ui               print the browser UI link again
  /help             this help
  /quit             save and exit
Output prefixed with "[diag]" is diagnostics, never AI Buddy speech."""


def _loadHostModule(name: str, fileName: str):
    """Imports one host module from this application directory."""
    spec = importlib.util.spec_from_file_location(name, APP_ROOT / "host" / fileName)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _parseArgs(argv):
    parser = argparse.ArgumentParser(description="Run AI Buddy in a terminal.")
    parser.add_argument("--saves", type=Path, default=APP_ROOT / "local" / "saves",
                        help="SaveBundle root (default: local/saves in this application).")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--new", action="store_true", help="Create a new AI Buddy instance.")
    choice.add_argument("--load", metavar="APPLICATION_ID", help="Load a specific instance.")
    choice.add_argument("--list", action="store_true", help="List saved instances and exit.")
    parser.add_argument("--llama-config", type=Path, default=None, metavar="FILE",
                        help="Managed llama.cpp host file (default: llama.local.json5 here, if it exists).")
    parser.add_argument("--llama-url", default=None,
                        help="External mode: running llama-server base URL (default http://127.0.0.1:18761).")
    parser.add_argument("--context-window", type=int, default=None, help="Context window of the served model.")
    parser.add_argument("--model", default=None,
                        help="Managed: select this configured model. External: model name to request, if the server routes models.")
    parser.add_argument("--temperature", type=float, default=None)
    parser.add_argument("--max-tokens", type=int, default=None)
    parser.add_argument("--timeout", type=float, default=300.0, help="Per-inference timeout in seconds.")
    parser.add_argument("--native-reasoning", choices=("off", "preserve"), default=None,
                        help="Request native reasoning off (default), or preserve explicit provider settings.")
    parser.add_argument("--prompt-template", type=str, help="Prompt template JSON5; relative to pack/.")
    parser.add_argument("--prompt-parts", type=str, help="Prompt parts JSON5; relative to pack/.")
    parser.add_argument("--prompt-overrides", type=str, help="Optional prompt overrides JSON5; relative to pack/.")
    parser.add_argument("--no-prompt-editor", action="store_true", help="Ignore prompt-editor.local.json5 at startup.")
    parser.add_argument("--memory", type=json.loads, default=None, metavar="JSON",
                        help='Memory settings, e.g. \'{"recentLimit": 4, "automaticLimit": 5, '
                             '"recallLimit": 5, "maxContinuations": 4}\'.')
    parser.add_argument("--reserve-mib", type=int, default=None,
                        help="Hold optional work at this free space plus one observed bundle (0 disables).")
    parser.add_argument("--settings", type=json.loads, default=None, metavar="JSON",
                        help='Further aiBuddy settings, e.g. \'{"periodic": [{"name": "heartbeat", '
                             '"everySeconds": 10}], "intentionLifetimeSeconds": 86400}\'.')
    parser.add_argument("--interrupt-policy", choices=("finish", "cancel"), default="finish",
                        help="What new input does to a running inference (default: finish).")
    parser.add_argument("--break", dest="breakAtStart", action="store_true",
                        help="Start in breakpoint mode (pause before each inference and after each response).")
    parser.add_argument("--no-rule-break", dest="ruleBreakAtStart", action="store_false",
                        help="Start without rule breakpoints (by default AI Buddy pauses before and after each "
                             "inference that writes or reviews Minesweeper rules).")
    parser.add_argument("--no-ui", dest="ui", action="store_false", help="Terminal only; no browser UI.")
    parser.add_argument("--ui-port", type=int, default=0, help="Browser UI port on 127.0.0.1 (default: any free port).")
    parser.add_argument("--open", dest="openBrowser", action="store_true",
                        help="Open the browser UI link in the default browser.")
    return parser.parse_args(argv)


def _savedInstances(saves: Path) -> list[Path]:
    """Returns saved AI Buddy instance directories, most recently changed first."""
    root = saves / APP_PACK_ID
    if not root.is_dir():
        return []
    return sorted((path for path in root.iterdir() if path.is_dir()),
                  key=lambda path: path.stat().st_mtime, reverse=True)


def _llamaConfigPath(args) -> Path | None:
    """The managed llama.cpp host file to use, or None for external mode."""
    if args.llama_config is not None:
        if args.llama_url is not None:
            raise SystemExit("Use either --llama-config (managed) or --llama-url (external), not both.")
        return args.llama_config
    if args.llama_url is None and managedModule.DEFAULT_CONFIG.is_file():
        return managedModule.DEFAULT_CONFIG
    return None


def _config(args, managedLlama=None) -> dict:
    if managedLlama is not None:
        llama = managedLlama.config        # must be identical to the approved catalog
    else:
        llama = {"baseUrl": args.llama_url or "http://127.0.0.1:18761"}
        if args.context_window is not None:
            llama["contextWindowTokens"] = args.context_window
    options = {"timeoutSeconds": args.timeout}
    if args.temperature is not None:
        options["temperature"] = args.temperature
    if args.max_tokens is not None:
        options["maxTokens"] = args.max_tokens
    aiBuddy = {"providerName": "llama.cpp", "model": None if managedLlama is not None else args.model,
               "providerOptions": options, "breakpointsAtStart": bool(args.breakAtStart),
               "ruleBreakpointsAtStart": bool(getattr(args, "ruleBreakAtStart", True))}
    if args.settings is not None:
        aiBuddy.update(args.settings)
    if getattr(args, "reserve_mib", None) is not None:
        aiBuddy["reserveBytes"] = args.reserve_mib * 1024**2
    if hasattr(args, "saves"):
        aiBuddy["saveVolume"] = str(Path(args.saves).resolve())
    if args.memory is not None:
        aiBuddy["memory"] = args.memory
    if getattr(args, "native_reasoning", None) is not None:
        aiBuddy["nativeReasoning"] = args.native_reasoning
    for argument, key in (("prompt_template", "promptTemplate"), ("prompt_parts", "promptParts"),
                          ("prompt_overrides", "promptOverrides")):
        if getattr(args, argument, None) is not None:
            aiBuddy[key] = getattr(args, argument)
    if getattr(args, "no_prompt_editor", False):
        aiBuddy["promptEditorEnabled"] = False
    if managedLlama is not None and args.model is not None:
        aiBuddy["modelAtStart"] = args.model
    config = {"llamaCpp": llama, "aiBuddy": aiBuddy}
    if args.ui:
        config["frontendHost"] = {"title": "AI Buddy", "port": args.ui_port,
                                  "main": {"packId": APP_PACK_ID, "codeEntryId": "ui"}}
    return config


def _editText(text: str) -> str:
    """Opens text in an editor and returns the saved result."""
    handle, name = tempfile.mkstemp(prefix="aibuddy-prompt-", suffix=".txt")
    path = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
            file.write(text)
        editor = os.environ.get("EDITOR") or ("notepad.exe" if os.name == "nt" else None)
        if editor:
            subprocess.run([editor, str(path)], check=False)
            return path.read_text(encoding="utf-8")
        print("Enter the replacement prompt; finish with a line containing only '.':")
        lines = []
        while (line := input()) != ".":
            lines.append(line)
        return "\n".join(lines)
    finally:
        path.unlink(missing_ok=True)


class Console:
    """Terminal presentation of AI Buddy speech, diagnostics and debugger state."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.pausedInference: dict | None = None
        self.lastRecord: dict | None = None
        self._print = threading.Lock()

    def out(self, text: str) -> None:
        with self._print:
            print(text, flush=True)

    def speak(self, text: str) -> None:
        self.out(f"{self.name}> {text}")

    def diagnostic(self, text: str) -> None:
        self.out(f"  [diag] {text}")

    def paused(self, inference: dict) -> None:
        self.pausedInference = inference
        kind = "rule breakpoint" if inference.get("reason") == "rule" else "breakpoint"
        if inference.get("phase") == "follow-up":
            self.diagnostic(f"{kind}: sending a follow-up about {inference['inferenceId']}")
            return
        if inference.get("phase") == "output":
            replies = [turn for turn in inference.get("followUp") or [] if turn["role"] == "assistant"]
            commands = "/edit, /continue, /ask, /retry" + (", /accept" if inference.get("formatError") else "")
            if replies:
                self.diagnostic(f"{kind}: reply {len(replies)} to your follow-up about {inference['inferenceId']}. "
                                f"/use to act on it, /show for the response to act on; {commands}")
                self.out("----- reply -----\n" + replies[-1]["content"] + "\n-----------------")
                return
            self.diagnostic(f"{kind}: response of {inference['inferenceId']} received, not yet acted on. {commands}")
            self.out("----- response -----\n" + inference["rawOutput"] + "\n--------------------")
        else:
            self.diagnostic(f"{kind}: inference {inference['inferenceId']} is about to start. "
                            "/show, /edit, /continue")
            if inference.get("reason") == "rule":
                self.out("----- prompt -----\n" + (inference.get("prompt") or "") + "\n------------------")

    def finished(self, record: dict) -> None:
        self.pausedInference = None
        self.lastRecord = record
        timing = record.get("timing", {})
        if "durationNs" in timing:
            self.diagnostic(f"inference {record['id']} {record['state']} in {timing['durationNs'] / 1e9:.2f}s")

    def showRecord(self, record: dict | None) -> None:
        if record is None:
            self.diagnostic("no such record")
            return
        self.out(json.dumps(record, indent=2, ensure_ascii=False))


managedModule = _loadHostModule("aiBuddyLlamaManaged", "llamaManaged.py")


def main(argv=None) -> int:
    args = _parseArgs(argv)
    loopModule = _loadHostModule("aiBuddyHostLoop", "buddyLoop.py")
    bridgeModule = _loadHostModule("aiBuddyFrontendBridge", "frontendBridge.py") if args.ui else None
    args.saves.mkdir(parents=True, exist_ok=True)

    if args.list:
        for path in _savedInstances(args.saves):
            print(path.name)
        return 0

    llamaPath = _llamaConfigPath(args)
    managedLlama = None
    if llamaPath is not None:
        try:
            managedLlama = managedModule.ManagedLlama(managedModule.readConfig(llamaPath))
            if args.model is not None and args.model not in managedLlama.models:
                raise ValueError(f"Unknown model {args.model!r}; configured: {', '.join(managedLlama.models)}.")
        except Exception as error:  # noqa: BLE001 - shown to the user before anything starts.
            print(f"Cannot use {llamaPath}: {type(error).__name__}: {error}")
            return 2
    store = loopModule.ObservedStore(args.saves)
    host = RuntimeHost(
        applicationStore=store,
        packResolver=PackResolver(roots=(REPO_ROOT / "first-party" / "llmDrivers", APP_ROOT / "pack",
                                         REPO_ROOT / "first-party" / "frontendKit", REPO_ROOT / "first-party" / "frontendHost")),
        **({"providerComposers": (managedLlama.composer,)} if managedLlama is not None else {}),
    )
    host.start()
    try:
        config = _config(args, managedLlama)
        plan = UI_PLAN if args.ui else PLAN
        existing = _savedInstances(args.saves)
        if args.load or (existing and not args.new):
            applicationId = args.load or existing[0].name
            runtime = host.loadApplication(appPackId=APP_PACK_ID, applicationId=applicationId,
                                           plan=plan, config=config)
            print(f"Loaded AI Buddy instance {applicationId}")
            loaded = store.loadEvidence
            if loaded and loaded["loadedGeneration"] < loaded["occupiedThroughAtLoad"]:
                print(f"Loaded generation {loaded['loadedGeneration']}, occupied through "
                      f"{loaded['occupiedThroughAtLoad']}. See /budget for recovery evidence.")
        else:
            runtime = host.createApplication(appPackId=APP_PACK_ID, plan=plan, config=config)
            print(f"Created AI Buddy instance {runtime.applicationRun.application.applicationId}")
        if managedLlama is not None:
            selected = runtime.invokeInspection("aiBuddy.debug.llm.describe@1")["selected"]
            print(f"Inference: managed llama.cpp from {llamaPath.name}; models: {', '.join(managedLlama.models)}; "
                  f"selected: {args.model or selected} (loads on first use). Type /help for commands.")
            if args.interrupt_policy == "cancel":
                print("Note: --interrupt-policy cancel with the managed server can leave it unusable until restart "
                      "(known limitation, see README).")
        else:
            print(f"Inference: llama.cpp at {args.llama_url or 'http://127.0.0.1:18761'}. Type /help for commands.")

        personality = runtime.invokeInspection("aiBuddy.debug.personality.describe@1")
        console = Console(personality["name"])
        # Breakpoint mode at start comes from the configuration (aiBuddy.breakpointsAtStart),
        # so the first step of the run already honours it.
        driver = loopModule.BuddyLoop(runtime, events=loopModule.DriverEvents(
            speak=console.speak, diagnostic=console.diagnostic,
            paused=console.paused, inferenceFinished=console.finished), interruptPolicy=args.interrupt_policy,
            start=False, loadEvidence=store.loadEvidence, saveDirectory=store.applicationPath(
                appPackId=APP_PACK_ID, applicationId=runtime.applicationRun.application.applicationId))
        stop = threading.Event()
        uiLink = None
        if args.ui:
            # Obtained (and the browser sources sealed) by AI Buddy's onApplicationRun hook.
            channel = driver.link.service("channel")
            bridge = bridgeModule.FrontendBridge(driver, channel)
            driver.events = bridge.wrap(driver.events)
            uiLink = driver.link.service("connection")["url"]
            threading.Thread(target=bridge.run, args=(stop,), name="aiBuddyFrontend", daemon=True).start()
        driver.start()
        if args.ui:
            print(f"Browser UI: {uiLink}\n  (private link with an access token; do not share it)")
            if args.openBrowser:
                webbrowser.open(uiLink)

        def intervene(capabilityId, payload):
            future = driver.developerJob(capabilityId, payload)
            if driver.quiescent:
                console.diagnostic("the application is quiescent; this runs after /unquiesce")
                return
            if driver.executor.phase in ("faulted", "paused"):
                console.diagnostic(f"AI Buddy's executor is {driver.executor.phase}; this runs after /continue")
                return
            try:
                console.showRecord(future.result())
            except Exception as error:  # noqa: BLE001 - shown to the developer.
                console.diagnostic(f"{type(error).__name__}: {error}")

        def resolveWork(token, usage):
            """Resolves a thing-to-do argument; "game" means the open Minesweeper undertaking.

            Returns None (after telling the developer why) when it cannot.
            """
            if token.lower() == "game" or re.fullmatch(r"g(?:[0-9]{6}|[1-9][0-9]{6,})", token):
                payload = {} if token.lower() == "game" else {"gameId": token}
                try:
                    game = ask("aiBuddy.game.minesweeper.state@1", payload)
                except Exception as error:  # noqa: BLE001 - shown to the developer.
                    console.diagnostic(f"{type(error).__name__}: {error}")
                    return None
                if not game.get("id"):
                    console.diagnostic("there is no Minesweeper game in progress (/game starts one)")
                    return None
                openIds = {work["id"] for work in ask("aiBuddy.debug.status@1")["openWork"]}
                playing = [workId for workId in game["workIds"] if workId in openIds]
                if playing:
                    return playing[-1]
                if game["status"] != "in-progress":
                    console.diagnostic(f"game {game['id']} has ended ({game['status']}); nothing is playing it")
                    return None
                last = ask("aiBuddy.debug.record.describe@1", {"id": game["workIds"][-1]}) if game["workIds"] else None
                ended = f"; its last undertaking {last['id']} ended: {last.get('endedReason')}" if last else ""
                console.diagnostic(f"game {game['id']} is saved in progress but no undertaking is playing it"
                                   f"{ended}. /game resumes it.")
                return None
            if re.fullmatch(r"w(?:[0-9]{6}|[1-9][0-9]{6,})", token):
                return token
            console.diagnostic(f"usage: {usage}")
            openWork = ask("aiBuddy.debug.status@1")["openWork"]
            if openWork:
                console.out("Open things to do:\n" + "\n".join(
                    f"  {work['id']}  {work['kind']:<18} {work['state']:<11} {work.get('purpose') or ''}"
                    for work in openWork))
            else:
                console.out("There are no open things to do.")
            return None

        def ask(capabilityId, payload=None):
            if driver.busy:
                console.diagnostic("waiting for the current step to finish...")
            return driver.query(capabilityId, payload).result()

        try:
            while True:
                try:
                    line = input()
                except EOFError:
                    break
                if not line.strip():
                    continue
                if not line.startswith("/"):
                    driver.submitInput(line, source="terminal")
                    continue
                command, _, argument = line[1:].strip().partition(" ")
                argument = argument.strip()
                if command in ("quit", "exit", "q"):
                    break
                elif command == "help":
                    console.out(HELP)
                elif command == "ui":
                    console.out(f"Browser UI: {uiLink}" if uiLink else "The browser UI is off (--no-ui).")
                elif command == "break":
                    words = argument.lower().split()
                    if words[:1] == ["rules"]:
                        driver.setBreakOnRuleWork(words[1:2] in ([], ["on"], ["1"], ["yes"]))
                    else:
                        driver.setBreakBeforeInference(argument.lower() in ("on", "1", "yes", ""))
                elif command == "show":
                    paused = console.pausedInference
                    if paused is None:
                        console.diagnostic("no inference is paused at the breakpoint")
                    elif paused.get("phase") == "follow-up":
                        console.out("\n".join(f"--- {turn['role']} ---\n{turn['content']}"
                                              for turn in paused.get("conversation") or []))
                    else:
                        console.out(paused["rawOutput"] if paused.get("phase") == "output" else paused["prompt"])
                elif command == "edit":
                    paused = console.pausedInference
                    if paused is None:
                        console.diagnostic("no inference is paused at the breakpoint")
                    elif paused.get("phase") == "follow-up":
                        console.diagnostic("a follow-up is being sent; edit the response when it is back")
                    else:
                        field = "rawOutput" if paused.get("phase") == "output" else "prompt"
                        edited = _editText(paused[field])
                        if edited != paused[field] and (edited or field == "rawOutput"):
                            if field == "rawOutput":
                                driver.replaceOutput(edited)
                            else:
                                driver.replacePrompt(edited)
                            paused[field] = edited
                        else:
                            console.diagnostic(f"{'response' if field == 'rawOutput' else 'prompt'} unchanged")
                elif command in ("continue", "c"):
                    driver.continueExecution()
                elif command == "retry":
                    driver.retryOutput()
                elif command == "ask":
                    if not argument.strip():
                        console.diagnostic("usage: /ask <message to the model about its response>")
                    else:
                        driver.followUp(argument)
                elif command == "use":
                    driver.useReply(int(argument) - 1 if argument.strip().isdigit() else None)
                elif command == "accept":
                    driver.acceptAnyway()
                elif command == "pause":
                    driver.pause()
                elif command in ("interrupt", "interrupt!"):
                    if managedLlama is not None and command == "interrupt" and driver.busy:
                        console.diagnostic("with the managed server, cancelling mid-answer can leave it unusable until "
                                           "AI Buddy restarts (known limitation). Use /interrupt! to cancel anyway.")
                    elif not driver.interrupt():
                        console.diagnostic("nothing is running")
                elif command == "model":
                    if not argument:
                        info = ask("aiBuddy.debug.llm.describe@1")
                        if info["mode"] != "managed":
                            console.diagnostic("model selection needs the managed server (llama.local.json5)")
                        else:
                            for model in info["models"]:
                                mark = "*" if model["name"] == info["selected"] else " "
                                size = f" ({model['contextWindowTokens']} tokens)" if model.get("contextWindowTokens") else ""
                                console.out(f" {mark} {model['name']}{size}")
                    else:
                        console.diagnostic(f"switching to {argument} (loading can take a while)...")
                        intervene("aiBuddy.debug.llm.select@1", {"model": argument})
                elif command == "prompt-config":
                    console.showRecord(ask("aiBuddy.debug.prompt.describe@1"))
                elif command == "prompt-preview":
                    try:
                        result = ask("aiBuddy.debug.prompt.preview@1", {} if not argument else {"workId": argument})
                        if result.get("available"):
                            console.out("----- prompt preview -----\n" + result["prompt"] + "\n--------------------------")
                        console.showRecord({key: value for key, value in result.items() if key != "prompt"})
                    except Exception as error:  # noqa: BLE001 - shown to the developer.
                        console.diagnostic(f"{type(error).__name__}: {error}")
                elif command == "prompt-watch":
                    if argument not in ("", "on", "off"):
                        console.diagnostic("usage: /prompt-watch [on|off]")
                    else:
                        console.showRecord(driver.promptWatch(None if not argument else argument == "on"))
                elif command == "prompt-reload":
                    if argument not in ("", "on", "off", "reset"):
                        console.diagnostic("usage: /prompt-reload [on|off|reset]")
                    else:
                        console.diagnostic("prompt reload requested; applies to future preparations after acceptance")
                        if argument == "reset":
                            try:
                                active = ask("aiBuddy.debug.prompt.describe@1")
                                identity = {key: active[key] for key in
                                            ("applicationRunId", "configurationSha256", "revision", "activationToken")}
                                intervene("aiBuddy.debug.prompt.reload@1", {"discardComposer": True, "expected": identity})
                            except Exception as error:  # noqa: BLE001 - shown to the developer.
                                console.diagnostic(f"{type(error).__name__}: {error}")
                        else:
                            intervene("aiBuddy.debug.prompt.reload@1",
                                      {} if not argument else {"editorEnabled": argument == "on"})
                elif command == "raw":
                    console.showRecord(console.lastRecord)
                elif command == "record":
                    try:
                        console.showRecord(ask("aiBuddy.debug.record.describe@1", {"id": argument}))
                    except Exception as error:  # noqa: BLE001 - shown to the developer.
                        console.diagnostic(f"{type(error).__name__}: {error}")
                elif command == "memories":
                    console.showRecord(ask("aiBuddy.debug.memory.search@1", {"query": argument}))
                elif command == "trail":
                    try:
                        args = argument.split()
                        if not 1 <= len(args) <= 3:
                            raise ValueError("Usage /trail <id> [target] [recall number]")
                        console.showRecord(ask("aiBuddy.debug.trail@1", {
                            "id": args[0], "targetId": args[1] if len(args) > 1 else None,
                            "recall": int(args[2]) if len(args) == 3 else 0,
                        }))
                    except Exception as error:
                        console.diagnostic(f"{type(error).__name__}: {error}")
                elif command in ("stance", "revise", "review"):
                    try:
                        key, _, options = argument.partition(" ")
                        if command == "stance":
                            console.showRecord(ask("aiBuddy.debug.memory.stance@1",
                                                   {**json.loads(options or "{}"), "id": key}))
                        elif command == "review":
                            intervene("aiBuddy.debug.work.change@1", {
                                "workId": key, "action": "review", "revisions": json.loads(options)})
                        else:
                            intervene("aiBuddy.debug.memory.revise@1", json.loads(argument))
                    except Exception as error:
                        console.diagnostic(f"{type(error).__name__}: {error}")
                elif command == "why":
                    try:
                        console.showRecord(ask("aiBuddy.debug.memory.provenance@1", {"id": argument}))
                    except Exception as error:  # noqa: BLE001 - shown to the developer.
                        console.diagnostic(f"{type(error).__name__}: {error}")
                elif command == "inject":
                    if not argument:
                        console.diagnostic("usage: /inject <text>")
                    else:
                        try:
                            result = driver.developerJob("aiBuddy.debug.memory.inject@1", {"text": argument}).result()
                            console.diagnostic(f"memory {result['memoryId']} injected")
                        except Exception as error:  # noqa: BLE001 - shown to the developer.
                            console.diagnostic(f"{type(error).__name__}: {error}")
                elif command == "schedule":
                    console.showRecord(ask("aiBuddy.debug.schedule@1"))
                elif command in ("task", "task!"):
                    intervene("aiBuddy.debug.work.add@1",
                              {"kind": "task", "purpose": argument, "important": command == "task!"})
                elif command == "later":
                    seconds, _, purpose = argument.partition(" ")
                    try:
                        delay = float(seconds)
                    except ValueError:
                        console.diagnostic("usage: /later <seconds> <purpose>")
                    else:
                        intervene("aiBuddy.debug.work.add@1",
                                  {"kind": "task", "purpose": purpose, "notBeforeSeconds": delay})
                elif command == "after":
                    dependency, _, purpose = argument.partition(" ")
                    dependency = resolveWork(dependency, "/after <wId> <purpose>")
                    if dependency:
                        intervene("aiBuddy.debug.work.add@1",
                                  {"kind": "task", "purpose": purpose, "dependsOn": [dependency]})
                elif command == "recheck":
                    original, _, focus = argument.partition(" ")
                    original = resolveWork(original, "/recheck <wId of a completed thing to do> [focus]")
                    if original:
                        intervene("aiBuddy.debug.work.add@1",
                                  {"kind": "recheck", "recheckOf": original, "purpose": focus or None})
                elif command == "choose":
                    candidates = [resolveWork(token, "/choose <wId> <wId> ...") for token in argument.split()]
                    if len(candidates) < 2:
                        resolveWork("", "/choose <wId> <wId> ...")
                    elif all(candidates):
                        intervene("aiBuddy.debug.work.choose@1", {"candidateIds": candidates})
                elif command in ("now", "important", "suspend", "resume", "abandon"):
                    action = "interrupt" if command == "now" else command
                    workId = resolveWork(argument, f"/{command} <wId>")
                    if workId:
                        intervene("aiBuddy.debug.work.change@1", {"workId": workId, "action": action})
                elif command == "amend":
                    workId, _, purpose = argument.partition(" ")
                    workId = resolveWork(workId, "/amend <wId> <new purpose>")
                    if workId and not purpose.strip():
                        console.diagnostic("usage: /amend <wId> <new purpose>")
                    elif workId:
                        intervene("aiBuddy.debug.work.change@1", {"workId": workId, "action": "amend", "purpose": purpose})
                elif command in ("info", "info!"):
                    intervene("aiBuddy.debug.situation.change@1",
                              {"action": "add", "text": argument, "important": command == "info!"})
                elif command == "drop-info":
                    intervene("aiBuddy.debug.situation.change@1", {"action": "remove", "situationId": argument})
                elif command in ("game", "game!"):
                    payload = {"important": command == "game!"}
                    parts = argument.split()
                    for play in ("rules", "free"):
                        if play in (part.lower() for part in parts):
                            payload["play"] = play
                            parts = [part for part in parts if part.lower() != play]
                    try:
                        if parts and "x" in parts[0].lower():
                            width, height = parts.pop(0).lower().split("x")
                            payload.update(width=int(width), height=int(height))
                        if parts:
                            payload["mines"] = int(parts.pop(0))
                        if parts:
                            payload["seed"] = int(parts.pop(0))
                    except ValueError:
                        console.diagnostic("usage: /game [WxH] [mines] [seed]")
                    else:
                        intervene("aiBuddy.debug.game.start@1", payload)
                elif command in ("board", "board!"):
                    state = ask("aiBuddy.game.minesweeper.state@1", {"showMines": command == "board!"})
                    if state.get("board"):
                        console.out(state["summary"] + f" [{state['status']}, {state.get('play', 'free')} play]")
                        console.out("\n".join(state["board"]))
                        for move in state.get("moves", []):
                            rule = f" by rule '{move['ruleName']}'" if move.get("ruleName") else ""
                            if rule and command == "board!" and "ruleMatched" in move:
                                rule += " [pattern fits]" if move["ruleMatched"] else " [pattern does NOT fit]"
                            console.out(f"  {move['op']} {move['row']},{move['column']}{rule}: {move['outcome']}")
                    else:
                        console.diagnostic("no game in progress")
                elif command in ("activate", "deactivate", "rest", "wake"):
                    intervene("aiBuddy.debug.lifecycle.change@1", {"action": command})
                elif command == "quiesce":
                    driver.quiesce()
                elif command == "unquiesce":
                    driver.unquiesce()
                elif command in ("rules", "rules!"):
                    rules = ask("aiBuddy.debug.rule.list@1", {"includeRetired": command == "rules!"})
                    if not rules:
                        console.out("There are no rules.")
                    for rule in rules:
                        flags = ("" if rule["editable"] else " protected") + ("" if rule["active"] else " retired")
                        console.out(f"  {rule['id']}  [{rule['scope']}, order {rule['order']}{flags}, "
                                    f"by {rule['origin'].get('by')}] {rule['text']}")
                elif command in ("rule", "rule+"):
                    scope, _, text = argument.partition(" ")
                    if not text.strip():
                        console.diagnostic("usage: /rule <scope> <text>")
                    else:
                        intervene("aiBuddy.debug.rule.add@1",
                                  {"scope": scope, "text": text.replace("\\n", "\n"), "editable": command == "rule+"})
                elif command in ("revise-rule", "retire-rule", "order-rule", "protect", "unprotect"):
                    ruleId, _, rest = argument.partition(" ")
                    if not re.fullmatch(r"r(?:[0-9]{6}|[1-9][0-9]{6,})", ruleId):
                        console.diagnostic(f"usage: /{command} <rId> ...   (ids from /rules)")
                    elif command == "revise-rule":
                        intervene("aiBuddy.debug.rule.change@1",
                                  {"ruleId": ruleId, "action": "revise", "text": rest.replace("\\n", "\n")})
                    elif command == "retire-rule":
                        intervene("aiBuddy.debug.rule.change@1", {"ruleId": ruleId, "action": "retire"})
                    elif command == "order-rule":
                        try:
                            order = float(rest)
                        except ValueError:
                            console.diagnostic("usage: /order-rule <rId> <number>")
                        else:
                            intervene("aiBuddy.debug.rule.change@1", {"ruleId": ruleId, "action": "reorder", "order": order})
                    else:
                        intervene("aiBuddy.debug.rule.change@1",
                                  {"ruleId": ruleId, "action": "editable", "value": command == "unprotect"})
                elif command == "coverage":
                    console.showRecord(ask("aiBuddy.debug.passive.coverage@1"))
                elif command == "backfill":
                    intervene("aiBuddy.debug.passive.start@1", {"activity": "memory-processing", "backfill": True})
                elif command in ("reflect", "salience"):
                    activity = "memory-processing" if command == "reflect" else "salient-subjects"
                    intervene("aiBuddy.debug.passive.start@1", {"activity": activity})
                elif command == "status":
                    console.showRecord(ask("aiBuddy.debug.status@1"))
                elif command == "personality":
                    console.showRecord(ask("aiBuddy.debug.personality.describe@1"))
                elif command == "budget":
                    console.showRecord(ask("aiBuddy.debug.budget@1"))
                elif command == "save":
                    driver.requestSave()
                else:
                    console.diagnostic(f"unknown command /{command}; /help lists commands")
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            clean = _shutdown(driver, runtime, console, managed=managedLlama is not None)
    except BaseException:
        _stopHost(host)
        raise
    return 0 if _stopHost(host) and clean else 1


STOP_SECONDS = 30.0


def _shutdown(driver, runtime, console, *, managed: bool) -> bool:
    """Stops the executor, then saves. Returns False (after saying why) when incomplete.

    External server: the running step is cancelled at once. Managed server:
    cancelling mid-answer can leave it unusable (known limitation), so the
    running step may finish first and is cancelled only after STOP_SECONDS.
    """
    executor = runtime.executor
    if managed and driver.busy:
        console.diagnostic(f"waiting up to {STOP_SECONDS:.0f}s for the current step to finish...")
        outcome = executor.stop(STOP_SECONDS)
        if not outcome.complete:
            driver.cancelRunning()
            outcome = executor.stop(STOP_SECONDS)
    else:
        driver.cancelRunning()
        outcome = executor.stop(STOP_SECONDS)
    drained = driver.waitQuiet(STOP_SECONDS)
    driver.close()
    if not outcome.complete:
        console.diagnostic(f"AI Buddy did not stop within {STOP_SECONDS:.0f}s ({outcome.reason}; running Job "
                           f"{outcome.runningJobId}); exiting without final save")
        return False
    if not drained:
        console.diagnostic("AI Buddy's host adapter did not drain pending work; exiting without final save")
        return False
    try:
        bundle = runtime.saveApplication()
    except Exception as error:  # noqa: BLE001 - reported; the previous generation stays.
        console.diagnostic(f"final save failed: {type(error).__name__}: {error}")
        return False
    console.diagnostic(f"saved generation {bundle.generation}")
    return True


def _stopHost(host) -> bool:
    """Stops the host; reports an incomplete stop instead of exiting silently."""
    try:
        host.stop(timeout=STOP_SECONDS)
    except RuntimeHostStopIncomplete as error:
        print(f"  [diag] shutdown incomplete: {error}", flush=True)
        return False
    return True


if __name__ == "__main__":
    raise SystemExit(main())
