"""A run: its folder on disk, the reviewers working in parallel, then the judge."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import random
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from blindjury import prompts
from blindjury.activity import FOLLOWED, Activity
from blindjury.agents import (
    PROMPT_FILE,
    AgentError,
    Custom,
    Spec,
    build_launch,
    child_env,
    looks_like_quota,
    read_answer,
)
from blindjury.process import Process
from blindjury.workspace import changed_files, copy_tree, fingerprint, new_private_dir, remove_tree

PENDING, RUNNING, DONE, FAILED = "pending", "running", "done", "failed"
POLL_SECONDS = 0.5
HEARTBEAT_SECONDS = 60
LOCK_STALE_SECONDS = 60
# How long to keep trying to delete a step's private folder after its agent ended.
REMOVE_WAIT_SECONDS = 5


@dataclass
class Step:
    """One agent at work: a reviewer or the judge."""

    spec: str
    name: str
    status: str = PENDING
    error: str = ""
    warnings: list[str] = field(default_factory=list)
    seconds: float = 0
    workdir: str = ""


@dataclass
class State:
    created: str
    workspace: str | None
    access: str
    timeout_minutes: float
    reviewers: list[Step]
    judge: Step | None = None
    labels: dict[str, int] = field(default_factory=dict)
    workspace_digest: str = ""
    # Private folders of finished steps that could not be deleted yet: a program the agent started
    # still had a file open. Tried again at every run and resume.
    leftovers: list[str] = field(default_factory=list)
    version: int = 1


class Run:
    def __init__(self, folder: Path, state: State, custom: Custom, echo: Callable[[str], None] = print):
        self.folder, self.state, self.custom, self.echo = folder, state, custom, echo
        self._lock = folder / "run.lock"

    # ---------------------------------------------------------------- creation and storage

    @classmethod
    def create(
        cls,
        folder: Path,
        *,
        task: str,
        reviewers: list[Spec],
        judge: Spec | None,
        judge_instructions: str,
        workspace: Path | None,
        access: str,
        timeout_minutes: float,
        custom: Custom,
        echo: Callable[[str], None] = print,
    ) -> Run:
        for spec in [*reviewers, *([judge] if judge else [])]:
            build_launch(spec, access, custom)  # fail now, not after an hour of reviews
        folder.mkdir(parents=True)
        # Runs often land inside a repository: keep them out of its commits.
        (folder / ".gitignore").write_text("*\n", encoding="utf-8", newline="\n")
        (folder / "prompt.md").write_text(task, encoding="utf-8", newline="\n")
        (folder / "judge-prompt.md").write_text(judge_instructions, encoding="utf-8", newline="\n")
        state = State(
            created=datetime.now().astimezone().isoformat(timespec="seconds"),
            workspace=str(workspace) if workspace else None,
            access=access,
            timeout_minutes=timeout_minutes,
            reviewers=[Step(str(spec), f"reviewer-{n}") for n, spec in enumerate(reviewers, 1)],
            judge=Step(str(judge), "judge") if judge else None,
        )
        run = cls(folder, state, custom, echo)
        run.save()
        return run

    @classmethod
    def load(cls, folder: Path, custom: Custom, echo: Callable[[str], None] = print) -> Run:
        try:
            data = json.loads((folder / "run.json").read_text(encoding="utf-8"))
            data["reviewers"] = [Step(**step) for step in data["reviewers"]]
            data["judge"] = Step(**data["judge"]) if data["judge"] else None
            return cls(folder, State(**data), custom, echo)
        except FileNotFoundError:
            raise AgentError(f"not a blindjury run folder (no run.json): {folder}") from None
        except (ValueError, KeyError, TypeError) as exc:
            raise AgentError(f"unreadable run.json in {folder}: {exc}") from exc

    def save(self) -> None:
        target, temporary = self.folder / "run.json", self.folder / "run.json.tmp"
        text = json.dumps(asdict(self.state), indent=2, ensure_ascii=False)
        temporary.write_text(text, encoding="utf-8", newline="\n")
        for attempt in range(10):
            try:
                os.replace(temporary, target)
                return
            except PermissionError:  # Windows: an antivirus or an editor has the file open
                if attempt == 9:
                    raise
                time.sleep(0.2)

    # ---------------------------------------------------------------- execution

    def execute(self, only: set[int] | None = None) -> bool:
        """Do all the work still missing. Return True when nothing is left to do."""
        self._acquire_lock()
        try:
            return self._execute(only)
        finally:
            self._lock.unlink(missing_ok=True)

    def _execute(self, only: set[int] | None) -> bool:
        state = self.state
        self._clean_leftovers()
        workspace = Path(state.workspace) if state.workspace else None
        before = {}
        if workspace:
            if not workspace.is_dir():
                raise AgentError(f"workspace not found: {workspace}")
            before = fingerprint(workspace, (self.folder,))
            if not self._snapshot.is_dir():
                self._take_snapshot(workspace, before)

        task = (self.folder / "prompt.md").read_text(encoding="utf-8")
        todo = [
            step for n, step in enumerate(state.reviewers, 1)
            if step.status != DONE and (only is None or n in only)
        ]
        if todo:
            text = prompts.reviewer_prompt(task, has_workspace=bool(workspace), access=state.access)
            self._run_steps([(step, text, {}) for step in todo])

        ready = all(step.status == DONE for step in state.reviewers)
        if ready and state.judge and state.judge.status != DONE:
            self._judge(task, bool(workspace))

        if workspace:
            changed = changed_files(before, fingerprint(workspace, (self.folder,)))
            if changed:
                shown = ", ".join(changed[:5]) + (f" and {len(changed) - 5} more" if len(changed) > 5 else "")
                self.echo(f"! Files changed in the original workspace during the run (by you or by an agent): {shown}")
        complete = ready and (state.judge is None or state.judge.status == DONE)
        if complete and self._snapshot.is_dir():
            remove_tree(self._snapshot)
        self._clean_leftovers()  # the program that held them has had the whole run to end
        if state.leftovers:
            self.echo("! Temporary folders not deleted yet (a program still has a file open); "
                      "the next resume tries again: " + ", ".join(state.leftovers))
        return complete

    def _clean_leftovers(self) -> None:
        left = []
        for folder in self.state.leftovers:
            path = Path(folder)
            # Only private folders made by new_private_dir, whatever run.json says.
            if path.name.startswith("bj-") and path.is_dir() and not remove_tree(path):
                left.append(folder)
        if left != self.state.leftovers:
            self.state.leftovers = left
            self.save()

    def _forget_workdir(self, step: Step) -> None:
        """Delete a finished step's private folder, or remember it for later."""
        if (
            step.workdir
            and not remove_tree(Path(step.workdir), wait=REMOVE_WAIT_SECONDS)
            and step.workdir not in self.state.leftovers
        ):
            self.state.leftovers.append(step.workdir)
        step.workdir = ""

    def _take_snapshot(self, workspace: Path, files: dict[str, tuple[int, int]]) -> None:
        """Freeze the workspace: an agent started hours later must see the same files as the first one."""
        digest = hashlib.sha256(repr(sorted(files.items())).encode()).hexdigest()
        if self.state.workspace_digest and self.state.workspace_digest != digest:
            self.echo("! The workspace changed since the reports were written: the judge will see the new files.")
        partial = self.folder / "workspace.partial"
        if partial.exists():
            remove_tree(partial)
        for note in copy_tree(workspace, partial, (self.folder,)):
            self.echo(f"  {note}")
        partial.rename(self._snapshot)
        self.state.workspace_digest = digest
        self.save()

    def _judge(self, task: str, has_workspace: bool) -> None:
        state = self.state
        assert state.judge
        if not state.labels:
            order = list(range(len(state.reviewers)))
            random.SystemRandom().shuffle(order)
            state.labels = {chr(ord("A") + position): index for position, index in enumerate(order)}
        reports = {
            label: self.report_path(state.reviewers[index]).read_text(encoding="utf-8")
            for label, index in state.labels.items()
        }
        instructions = (self.folder / "judge-prompt.md").read_text(encoding="utf-8")
        text = prompts.judge_prompt(
            instructions, task, reports, has_workspace=has_workspace, access=state.access
        )
        files = {f"{prompts.REPORTS_DIR}/{label}.md": report for label, report in reports.items()}
        self._run_steps([(state.judge, text, files)])
        if state.judge.status == DONE:
            names = "; ".join(f"{label} = {state.reviewers[i].spec}" for label, i in state.labels.items())
            final = self.report_path(state.judge).read_text(encoding="utf-8").rstrip()
            self.final_path.write_text(
                f"{final}\n\n---\n\n*Reports: {names}. Judge: {state.judge.spec}.*\n", encoding="utf-8", newline="\n"
            )
            self._write_issues(final, asked=prompts.asks_for_index(instructions))

    def _write_issues(self, verdict: str, asked: bool) -> None:
        """The verdict's issue index as issues.json, for programs that act on it."""
        assert self.state.judge
        found = prompts.read_issues(verdict)
        if found is None:
            self.issues_path.unlink(missing_ok=True)
            if asked:
                warning = "the verdict has no issue index (lines 'ISSUE | ID | P0-P3 | where'): no issues.json"
                self.state.judge.warnings.append(warning)
                self.save()
                self.echo(f"  ! {warning}")
            return
        issues, problems = found
        data = {"verdict": self.final_path.name, "judge": self.state.judge.spec, "issues": issues}
        self.issues_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
        )
        if problems:
            self.state.judge.warnings += problems
            self.save()
            for problem in problems:
                self.echo(f"  ! {problem}")

    def _run_steps(self, work: list[tuple[Step, str, dict[str, str]]]) -> None:
        active: list[tuple[Step, Process]] = []
        followed: dict[str, Activity] = {}
        try:
            for step, text, files in work:
                try:
                    active.append((step, self._start(step, text, files)))
                except (OSError, AgentError) as exc:
                    self._fail(step, f"could not start: {exc}")
                    continue
                cli = Spec.parse(step.spec).cli
                if cli in FOLLOWED and cli not in self.custom:
                    followed[step.name] = Activity(cli, self.folder / step.name / "stdout.log", step.workdir)
            last_beat = time.monotonic()
            while active:
                time.sleep(POLL_SECONDS)
                self._touch_lock()
                for pair in list(active):
                    step, process = pair
                    code = process.poll()
                    if code is not None:
                        active.remove(pair)
                        self._finish(step, process, code)
                    elif process.seconds > self.state.timeout_minutes * 60:
                        active.remove(pair)
                        process.stop()
                        step.seconds = round(process.seconds, 1)
                        self._fail(step, f"stopped after {self.state.timeout_minutes:g} minutes (see --timeout)")
                if active and time.monotonic() - last_beat >= HEARTBEAT_SECONDS:
                    last_beat = time.monotonic()
                    self.echo("  still working: " + "; ".join(
                        self._beat(step, process, followed.get(step.name)) for step, process in active
                    ))
        finally:
            # Reached with active processes only on Ctrl+C or on an unexpected error.
            for step, process in active:
                process.stop()
                step.seconds = round(process.seconds, 1)
                self._fail(step, "interrupted")

    @staticmethod
    def _beat(step: Step, process: Process, activity: Activity | None) -> str:
        """`judge (12m 2s) - writes BLINDJURY_REPORT.md, 63 actions`."""
        line = f"{step.name} ({_duration(process.seconds)})"
        if activity:
            try:
                activity.update()
            except OSError:  # never stop the run for a log it could not read
                pass
            if activity.summary():
                line += f" - {activity.summary()}"
        return line

    def _start(self, step: Step, text: str, files: dict[str, str]) -> Process:
        launch = build_launch(Spec.parse(step.spec), self.state.access, self.custom)
        workdir = self._prepare_workdir(step)
        for name, content in {PROMPT_FILE: text, **files}.items():
            path = workdir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8", newline="\n")
        logs = self.folder / step.name
        logs.mkdir(exist_ok=True)
        (logs / "prompt-sent.md").write_text(text, encoding="utf-8", newline="\n")
        step.status, step.error, step.warnings = RUNNING, "", []
        self.save()
        process = Process(
            launch.argv, workdir, child_env(), logs / "prompt-sent.md" if launch.stdin else None, logs
        )
        self.echo(f"> {step.name} started: {step.spec}")
        return process

    def _prepare_workdir(self, step: Step) -> Path:
        # An interrupted step finds its folder, and its unfinished report, as it left them.
        if step.workdir and Path(step.workdir).is_dir():
            return Path(step.workdir)
        workdir = new_private_dir()
        try:
            if self.state.workspace:
                copy_tree(self._snapshot, workdir)
        except BaseException:
            remove_tree(workdir)  # never resume on half a copy
            raise
        step.workdir = str(workdir)
        if self.state.workspace:
            info = workdir / ".git" / "info"
            if info.parent.is_dir():
                info.mkdir(exist_ok=True)
                with open(info / "exclude", "a", encoding="utf-8") as exclude:
                    exclude.write(f"\n/BLINDJURY_*\n/{prompts.REPORTS_DIR}/\n")
        partial = self.folder / step.name / "report.partial.md"
        if partial.is_file():
            (workdir / prompts.REPORT_FILE).write_bytes(partial.read_bytes())
        return workdir

    def _finish(self, step: Step, process: Process, code: int) -> None:
        step.seconds = round(process.seconds, 1)
        answer = read_answer(Spec.parse(step.spec), self.custom, *process.output(), code)
        if answer.error:
            hint = " [usage limit: resume this run when it resets]" if looks_like_quota(answer.error) else ""
            self._fail(step, answer.error + hint)
            return
        step.warnings = answer.warnings
        report = self._written_report(step)
        if report:
            if prompts.END_MARK not in report:
                step.warnings.append("the report has no end mark: it may be incomplete")
            report = report.replace(prompts.END_MARK, "").rstrip()
        else:
            if self.state.access == "full":
                step.warnings.append("no report file was written: the last message was used instead")
            report = answer.text
        self.report_path(step).write_text(report + "\n", encoding="utf-8", newline="\n")
        (self.folder / step.name / "report.partial.md").unlink(missing_ok=True)
        workdir = step.workdir
        self._forget_workdir(step)
        if workdir in self.state.leftovers:
            step.warnings.append(f"temporary folder not fully deleted yet, tried again later: {workdir}")
        step.status = DONE
        self.save()
        self.echo(f"+ {step.name} done in {_duration(step.seconds)}")
        for warning in step.warnings:
            self.echo(f"  ! {warning}")

    def _fail(self, step: Step, error: str) -> None:
        report = self._written_report(step)
        if report:
            (self.folder / step.name / "report.partial.md").write_text(report + "\n", encoding="utf-8", newline="\n")
        step.status, step.error = FAILED, error
        self.save()
        self.echo(f"x {step.name} failed: {error}")

    def _written_report(self, step: Step) -> str:
        path = Path(step.workdir) / prompts.REPORT_FILE if step.workdir else None
        if not path or not path.is_file():
            return ""
        return path.read_text(encoding="utf-8-sig", errors="replace").strip()

    # ---------------------------------------------------------------- helpers

    @property
    def _snapshot(self) -> Path:
        return self.folder / "workspace"

    @property
    def final_path(self) -> Path:
        return self.folder / "FINAL.md"

    @property
    def issues_path(self) -> Path:
        return self.folder / "issues.json"

    def report_path(self, step: Step) -> Path:
        return self.folder / step.name / "report.md"

    def set_judge(self, judge: Spec, instructions: str | None) -> None:
        """Ask for a new verdict on the same reports, keeping the previous one."""
        build_launch(judge, self.state.access, self.custom)
        self._acquire_lock()
        try:
            old = self.state.judge
            if old:
                self._forget_workdir(old)
            (self.folder / "judge" / "report.partial.md").unlink(missing_ok=True)
            if self.final_path.exists():
                number = 1
                while (self.folder / f"FINAL-{number}.md").exists():
                    number += 1
                self.final_path.rename(self.folder / f"FINAL-{number}.md")
                if self.issues_path.exists():
                    self.issues_path.replace(self.folder / f"issues-{number}.json")
            self.issues_path.unlink(missing_ok=True)  # never next to a verdict it does not belong to
            if instructions is not None:
                (self.folder / "judge-prompt.md").write_text(instructions, encoding="utf-8", newline="\n")
            self.state.judge = Step(str(judge), "judge")
            self.save()
        finally:
            self._lock.unlink(missing_ok=True)

    def _acquire_lock(self) -> None:
        """Two processes on the same run would pay twice for the same work."""
        try:
            if time.time() - self._lock.stat().st_mtime > LOCK_STALE_SECONDS:
                self._lock.unlink(missing_ok=True)
        except FileNotFoundError:
            pass
        try:
            self._lock.open("x").close()
        except FileExistsError:
            raise AgentError(
                f"this run is already in progress. If it is not, try again in a minute: {self.folder}"
            ) from None

    def in_progress(self) -> bool:
        """Whether a blindjury process is working on this run right now."""
        try:
            return time.time() - self._lock.stat().st_mtime <= LOCK_STALE_SECONDS
        except OSError:
            return False

    def _touch_lock(self) -> None:
        with contextlib.suppress(OSError):
            os.utime(self._lock)


def _duration(seconds: float) -> str:
    minutes, rest = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m" if hours else f"{minutes}m {rest}s" if minutes else f"{rest}s"
