"""Command line and interactive menu."""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from blindjury import __version__
from blindjury.activity import FOLLOWED, Activity
from blindjury.agents import (
    BUILTIN,
    SUGGESTED_MODELS,
    AgentError,
    Custom,
    Spec,
    build_launch,
    child_env,
    find_program,
    load_config,
    read_answer,
)
from blindjury.console import no_quick_edit
from blindjury.process import Process
from blindjury.prompts import DEFAULT_JUDGE_PROMPT
from blindjury.run import DONE, PENDING, RUNNING, Run, Step
from blindjury.workspace import new_private_dir, remove_tree

INCOMPLETE = 3
WATCH_HISTORY = 25  # lines of history `watch` shows before following, without --all
WATCH_SECONDS = 1.0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace", line_buffering=True)
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        custom = load_config(args.config)
        if args.command is None:
            return _wizard(custom)
        return int(args.action(args, custom))
    except AgentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nInterrupted.", file=sys.stderr)
        return 130


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="blindjury",
        description="Give the same prompt to two AI agents, blind to each other, and let a third one judge. "
        "Without arguments it asks everything interactively.",
        epilog="An agent is written CLI, CLI:MODEL or CLI:MODEL@EFFORT, for example claude:opus@high. "
        f"Built-in CLIs: {', '.join(BUILTIN)}.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--config", type=Path, help="JSON file with custom CLIs (default: ~/.blindjury.json)")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")

    run = commands.add_parser("run", help="start a new run")
    run.add_argument("-r", "--reviewer", action="append", required=True, metavar="AGENT",
                     help="an agent that receives the prompt; give it at least twice")
    run.add_argument("-p", "--prompt", metavar="FILE", required=True, help="file with the prompt, or - for stdin")
    run.add_argument("-j", "--judge", metavar="AGENT", help="the agent that writes the final synthesis")
    run.add_argument("--judge-prompt", metavar="FILE", help="your own instructions for the judge")
    run.add_argument("-w", "--workspace", type=Path, metavar="DIR", help="folder the agents need; each gets a copy")
    run.add_argument("-a", "--access", choices=("read", "full"), default="read",
                     help="read: no shell and no edits (default). full: agents run commands without asking")
    run.add_argument("-t", "--timeout", type=float, default=120, metavar="MIN", help="minutes per agent (default: 120)")
    run.add_argument("-o", "--out", type=Path, metavar="DIR", help="run folder (default: blindjury-runs/<date>)")
    run.add_argument("--only", type=int, action="append", metavar="N", help="start only reviewer N; resume later")
    run.set_defaults(action=_run)

    resume = commands.add_parser("resume", help="do what is still missing in a run")
    resume.add_argument("folder", type=Path)
    resume.add_argument("--only", type=int, action="append", metavar="N", help="start only reviewer N")
    resume.set_defaults(action=_resume)

    judge = commands.add_parser("judge", help="judge the reports of a run, again or for the first time")
    judge.add_argument("folder", type=Path)
    judge.add_argument("-j", "--judge", metavar="AGENT", required=True)
    judge.add_argument("--judge-prompt", metavar="FILE", help="new instructions (default: those of the run)")
    judge.set_defaults(action=_rejudge)

    watch = commands.add_parser("watch", help="follow what an agent of a run is doing, one line per action")
    watch.add_argument("folder", type=Path)
    watch.add_argument("step", nargs="?", metavar="STEP",
                       help="judge, reviewer-N or N (default: the agent that wrote last)")
    watch.add_argument("--all", action="store_true", help="show the whole history, not only the end")
    watch.set_defaults(action=_watch)

    show = commands.add_parser("judge-prompt",help="print the default instructions for the judge, to edit them")
    show.set_defaults(action=lambda _args, _custom: print(DEFAULT_JUDGE_PROMPT, end="") or 0)

    doctor = commands.add_parser("doctor", help="check which CLIs are installed and which agents answer")
    doctor.add_argument("agents", nargs="*", metavar="AGENT", help="send a tiny prompt to these agents")
    doctor.set_defaults(action=_doctor)
    return parser


# -------------------------------------------------------------------- commands


def _read_text(source: str) -> str:
    try:
        raw = sys.stdin.buffer.read() if source == "-" else Path(source).expanduser().read_bytes()
        text = raw.decode("utf-8-sig").replace("\r\n", "\n")
    except OSError as exc:
        raise AgentError(f"cannot read {source}: {exc.strerror}") from exc
    except UnicodeDecodeError as exc:
        raise AgentError(f"{source} is not UTF-8 text") from exc
    if not text.strip():
        raise AgentError(f"{source} is empty")
    return text


def _workspace(path: Path | None) -> Path | None:
    if path is None:
        return None
    path = path.expanduser().resolve()
    if not path.is_dir():
        raise AgentError(f"workspace not found: {path}")
    return path


def _new_folder() -> Path:
    base = Path.cwd() / "blindjury-runs" / datetime.now().strftime("%Y%m%d-%H%M%S")
    folder, number = base, 2
    while folder.exists():
        folder, number = base.with_name(f"{base.name}-{number}"), number + 1
    return folder


def _run(args: argparse.Namespace, custom: Custom) -> int:
    reviewers = [Spec.parse(text) for text in args.reviewer]
    if not 2 <= len(reviewers) <= 26:
        raise AgentError("give at least two reviewers, for example: -r claude:opus -r agy:gemini-4-neon-high")
    if args.timeout <= 0:
        raise AgentError("--timeout must be positive")
    if args.judge_prompt and not args.judge:
        raise AgentError("--judge-prompt needs --judge")
    only = _only(args.only, len(reviewers))
    folder = args.out.expanduser().resolve() if args.out else _new_folder()
    if folder.exists():
        raise AgentError(f"the run folder already exists: {folder}")
    run = Run.create(
        folder,
        task=_read_text(args.prompt),
        reviewers=reviewers,
        judge=Spec.parse(args.judge) if args.judge else None,
        judge_instructions=_read_text(args.judge_prompt) if args.judge_prompt else DEFAULT_JUDGE_PROMPT,
        workspace=_workspace(args.workspace),
        access=args.access,
        timeout_minutes=args.timeout,
        custom=custom,
    )
    return _execute(run, only)


def _resume(args: argparse.Namespace, custom: Custom) -> int:
    run = Run.load(args.folder.expanduser().resolve(), custom)
    return _execute(run, _only(args.only, len(run.state.reviewers)))


def _rejudge(args: argparse.Namespace, custom: Custom) -> int:
    run = Run.load(args.folder.expanduser().resolve(), custom)
    if any(step.status != DONE for step in run.state.reviewers):
        raise AgentError("some reviewers have not finished: use 'blindjury resume' first")
    run.set_judge(Spec.parse(args.judge), _read_text(args.judge_prompt) if args.judge_prompt else None)
    return _execute(run, None)


def _only(numbers: list[int] | None, count: int) -> set[int] | None:
    if numbers and not all(1 <= n <= count for n in numbers):
        raise AgentError(f"--only takes reviewer numbers from 1 to {count}")
    return set(numbers) if numbers else None


def _execute(run: Run, only: set[int] | None) -> int:
    print(f"Run folder: {run.folder}")
    if run.state.access == "full":
        print("! Full access: the agents run commands on this computer without asking. They work on copies, "
              "but a copy is not a sandbox.")
    try:
        with no_quick_edit():
            complete = run.execute(only)
    except KeyboardInterrupt:
        print(f'\nInterrupted. Continue with: blindjury resume "{run.folder}"', file=sys.stderr)
        return 130
    print()
    for step in run.state.reviewers:
        if step.status == DONE:
            print(f"{step.name} ({step.spec}): {run.report_path(step)}")
    if not complete:
        print(f'Not finished. Continue with: blindjury resume "{run.folder}"')
        return INCOMPLETE
    if run.state.judge:
        print(f"Final answer: {run.final_path}")
        if run.issues_path.exists():
            print(f"Issue index:  {run.issues_path}")
    else:
        print(f'No judge. To add one: blindjury judge "{run.folder}" -j AGENT')
    return 0


def _followable(step: Step, custom: Custom) -> bool:
    cli_name = Spec.parse(step.spec).cli
    return cli_name in FOLLOWED and cli_name not in custom


def _pick_step(run: Run, wanted: str | None, custom: Custom) -> Step:
    steps = [*run.state.reviewers, *([run.state.judge] if run.state.judge else [])]
    if wanted:
        name = f"reviewer-{wanted}" if wanted.isdigit() else wanted
        for step in steps:
            if step.name == name:
                if not _followable(step, custom):
                    raise AgentError(f"{step.name} ({step.spec}) writes its output only at the end: "
                                     "there is nothing to follow")
                return step
        raise AgentError(f"no step '{wanted}' in this run. Steps: {', '.join(s.name for s in steps)}")

    def written(step: Step) -> float:
        try:
            return (run.folder / step.name / "stdout.log").stat().st_mtime
        except OSError:
            return 0

    candidates = [s for s in steps if _followable(s, custom)]
    if not candidates:
        raise AgentError("no agent of this run writes what it does as it works (only claude and codex do)")
    running = [s for s in candidates if s.status == RUNNING]
    return max(running or candidates, key=written)


def _watch(args: argparse.Namespace, custom: Custom) -> int:
    folder = args.folder.expanduser().resolve()
    run = Run.load(folder, custom)
    step = _pick_step(run, args.step, custom)
    activity = Activity(Spec.parse(step.spec).cli, folder / step.name / "stdout.log", step.workdir)
    print(f"Following {step.name} ({step.spec}). Ctrl+C stops following; the run goes on.\n")
    history = activity.update()
    shown = history if args.all else history[-WATCH_HISTORY:]
    if len(shown) < len(history):
        print("  ...")
    for line in shown:
        print(f"  {line}")
    if run.in_progress():
        print(f"\n--- live from {datetime.now():%H:%M} ---")
    waiting_said = False
    try:
        with no_quick_edit():
            while True:
                for line in activity.update():
                    print(f"{datetime.now():%H:%M} {line}")
                try:
                    status = Run.load(folder, custom).state
                except (AgentError, OSError):  # Windows: run.json is being replaced right now
                    time.sleep(WATCH_SECONDS)
                    continue
                current = next((s for s in [*status.reviewers, status.judge] if s and s.name == step.name), step)
                alive = run.in_progress()
                if current.status == RUNNING and alive:
                    pass
                elif current.status == PENDING and alive:
                    if not waiting_said:
                        print(f"  {step.name} has not started yet: waiting for it.")
                        waiting_said = True
                else:
                    for line in activity.update():
                        print(f"{datetime.now():%H:%M} {line}")
                    if current.status in (RUNNING, PENDING):
                        print(f'The run is not in progress. Continue it with: blindjury resume "{folder}"')
                    else:
                        print(f"{step.name}: {current.status}" + (f" ({current.error})" if current.error else ""))
                    return 0
                time.sleep(WATCH_SECONDS)
    except KeyboardInterrupt:
        return 0


def _doctor(args: argparse.Namespace, custom: Custom) -> int:
    if not args.agents:
        for name in [*BUILTIN, *custom]:
            try:
                print(f"+ {name}: {find_program(Spec(name), custom)}")
            except AgentError as exc:
                print(f"- {name}: {exc}")
        print("\nInstalled does not mean logged in. To check that an agent answers (it uses a little of your "
              "quota): blindjury doctor claude:haiku")
        return 0
    failures = 0
    for text in args.agents:
        spec = Spec.parse(text)
        launch = build_launch(spec, "read", custom)
        folder = new_private_dir()
        prompt = folder / "BLINDJURY_PROMPT.md"
        prompt.write_text("Connection test. Do not use any other tool. Reply with exactly: OK\n", encoding="utf-8")
        process = Process(launch.argv, folder, child_env(), prompt if launch.stdin else None, folder)
        try:
            while (code := process.poll()) is None and process.seconds < 180:
                time.sleep(0.2)
        finally:
            if process.poll() is None:
                process.stop()
        if code is None:
            error = "no answer after 3 minutes"
        else:
            answer = read_answer(spec, custom, *process.output(), code)
            error = answer.error
        remove_tree(folder)
        failures += bool(error)
        print(f"x {spec}: {error}" if error else f"+ {spec}: answers ({process.seconds:.0f}s)")
    return 1 if failures else 0


# -------------------------------------------------------------------- interactive menu


def _available_agents(custom: Custom) -> list[str]:
    agents: list[str] = []
    for name in [*BUILTIN, *custom]:
        try:
            program = find_program(Spec(name), custom)
        except AgentError:
            continue
        models = SUGGESTED_MODELS.get(name, [])
        if name == "agy":
            try:
                output = subprocess.run(
                    [program, "models"], stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False
                ).stdout.decode("utf-8", "replace")
                models = [line.split("\t")[0].strip() for line in output.splitlines() if "\t" in line]
            except (OSError, subprocess.TimeoutExpired):
                models = []
        agents += [f"{name}:{model}" for model in models] or [name]
    return agents


def _ask_agent(question: str, agents: list[str], custom: Custom, optional: bool = False) -> Spec | None:
    while True:
        typed = input(f"{question}: ").strip()
        if not typed and optional:
            return None
        if typed.isdigit() and 1 <= int(typed) <= len(agents):
            typed = agents[int(typed) - 1]
        try:
            spec = Spec.parse(typed)
            find_program(spec, custom)
            return spec
        except AgentError as exc:
            print(f"  {exc}")


def _ask_text(question: str, optional: bool = False) -> str | None:
    while True:
        typed = input(f"{question}: ").strip().strip('"')
        if not typed:
            if optional:
                return None
            continue
        try:
            is_file = Path(typed).expanduser().is_file()
        except OSError:  # a long sentence is not a valid path
            is_file = False
        if not is_file:
            if " " not in typed:
                print("  File not found. Give the path of a text file, or write the prompt on one line.")
                continue
            return typed
        try:
            return _read_text(typed)
        except AgentError as exc:
            print(f"  {exc}")


def _wizard(custom: Custom) -> int:
    print("blindjury: one prompt, two independent agents, one judge.\n")
    agents = _available_agents(custom)
    if not agents:
        raise AgentError(f"no AI command-line tool found. Install at least one of: {', '.join(BUILTIN)}")
    for number, agent in enumerate(agents, 1):
        print(f"  {number:2}. {agent}")
    print("\nChoose by number, or type an agent such as claude:opus@high.")
    first = _ask_agent("First agent", agents, custom)
    second = _ask_agent("Second agent", agents, custom)
    task = _ask_text("Prompt (path of a text file, or one line of text)")
    judge = _ask_agent("Judge (Enter for none)", agents, custom, optional=True)
    instructions = None
    if judge:
        instructions = _ask_text("Instructions for the judge (file or one line, Enter for the default)", optional=True)
    while True:
        typed = input("Folder the agents need (Enter for none): ").strip().strip('"')
        try:
            workspace = _workspace(Path(typed)) if typed else None
            break
        except AgentError as exc:
            print(f"  {exc}")
    full = input("Let the agents run commands without asking? [y/N]: ").strip().lower() in ("y", "yes")

    print(f"\n  Agents:    {first}  |  {second}\n  Judge:     {judge or 'none'}\n"
          f"  Folder:    {workspace or 'none'}\n  Commands:  {'yes' if full else 'no'}")
    if input("Start? [Y/n]: ").strip().lower() not in ("", "y", "yes"):
        return 0
    assert first and second and task
    run = Run.create(
        _new_folder(), task=task, reviewers=[first, second], judge=judge,
        judge_instructions=instructions or DEFAULT_JUDGE_PROMPT, workspace=workspace,
        access="full" if full else "read", timeout_minutes=120, custom=custom,
    )
    return _execute(run, None)
