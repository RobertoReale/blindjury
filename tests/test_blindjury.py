from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from blindjury import agents, cli, prompts, run, workspace
from blindjury.activity import Activity
from blindjury.agents import AgentError, Spec

FAKE = str(Path(__file__).with_name("fake_agent.py"))


def fake(behaviour: str, *more: str) -> dict:
    return {"command": [sys.executable, "-X", "utf8", FAKE, behaviour, *more]}


def agents_activity(cli_name: str, root: str, events: list[dict]) -> tuple[list[str], Activity]:
    """The lines an Activity makes of these events, written to a log as an agent would."""
    folder = Path(tempfile.mkdtemp(prefix="bjtest "))
    try:
        log = folder / "stdout.log"
        log.write_text("".join(json.dumps(e) + "\n" for e in events) + '{"type": "unfinished', encoding="utf-8")
        activity = Activity(cli_name, log, root)
        return activity.update(), activity
    finally:
        shutil.rmtree(folder)


class TempCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bjtest ")).resolve()  # the space is on purpose
        self.addCleanup(workspace.remove_tree, self.tmp)
        self.project = self.tmp / "project"
        self.project.mkdir()
        (self.project / "data.txt").write_text("original", encoding="utf-8")
        self.out = self.tmp / "out"
        (self.tmp / "prompt.md").write_text("Compito: è tutto giusto?", encoding="utf-8")
        self.clis = {
            name: fake(name) for name in ("reply", "report", "look", "vandal", "flaky")
        } | {"hang": fake("hang", str(self.tmp / "orphan"))}
        patcher = mock.patch.object(run, "POLL_SECONDS", 0.05)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Failed steps keep their private folder for a later resume: here, inside the folder of the test.
        private = mock.patch.object(tempfile, "tempdir", str(self.tmp))
        private.start()
        self.addCleanup(private.stop)

    def call(self, *argv: str) -> tuple[int, str]:
        config = self.tmp / "config.json"
        config.write_text(json.dumps({"clis": self.clis}), encoding="utf-8")
        screen = io.StringIO()
        with contextlib.redirect_stdout(screen), contextlib.redirect_stderr(screen):
            code = cli.main(["--config", str(config), *argv])
        return code, screen.getvalue()

    def start(self, first: str, second: str, *more: str) -> tuple[int, str]:
        prompt = str(self.tmp / "prompt.md")
        return self.call("run", "-r", first, "-r", second, "-p", prompt, "-o", str(self.out), *more)

    def state(self) -> dict:
        return json.loads((self.out / "run.json").read_text(encoding="utf-8"))

    def read(self, name: str) -> str:
        return (self.out / name).read_text(encoding="utf-8")


class RunTests(TempCase):
    def test_two_reviewers_and_a_judge(self) -> None:
        code, screen = self.start("reply", "report", "-j", "look", "-a", "full", "-w", str(self.project))
        self.assertEqual(code, 0, screen)
        self.assertEqual(self.read("reviewer-1/report.md"), "answer: perché → ok\n")
        self.assertEqual(self.read("reviewer-2/report.md"), "finding from a file\n")
        seen = json.loads(self.read("judge/report.md"))
        self.assertIn("blindjury-reports/A.md", seen["files"])
        self.assertIn("blindjury-reports/B.md", seen["files"])
        self.assertIn("data.txt", seen["files"])
        for text in ("perché → ok", "finding from a file", "Compito: è tutto giusto?"):
            self.assertIn(text, seen["prompt"])
        self.assertIn("Judge: look.", self.read("FINAL.md"))
        self.assertEqual(sorted(self.state()["labels"]), ["A", "B"])

    def test_the_judge_is_not_told_who_wrote_what(self) -> None:
        self.start("reply:secret-one", "reply:secret-two", "-j", "look")
        self.assertNotIn("secret", self.read("judge/prompt-sent.md"))

    def test_reviewers_do_not_see_each_other_and_cannot_hurt_the_original(self) -> None:
        code, screen = self.start("vandal", "look", "-w", str(self.project))
        self.assertEqual(code, 0, screen)
        self.assertEqual((self.project / "data.txt").read_text(encoding="utf-8"), "original")
        self.assertNotIn("Files changed in the original", screen)
        seen = json.loads(self.read("reviewer-2/report.md"))
        self.assertEqual(seen["files"], ["BLINDJURY_PROMPT.md", "data.txt"])

    def test_changes_to_the_original_are_reported(self) -> None:
        target = str(self.project / "data.txt")
        self.clis["escape"] = {"command": [sys.executable, "-c", f"open({target!r}, 'w').write('x'); print('ok')"]}
        _, screen = self.start("escape", "reply", "-w", str(self.project))
        self.assertIn("Files changed in the original workspace", screen)
        self.assertIn("data.txt", screen)

    def test_resume_continues_the_partial_report_and_then_judges(self) -> None:
        code, screen = self.start("flaky", "reply", "-j", "reply", "-a", "full")
        self.assertEqual(code, cli.INCOMPLETE, screen)
        self.assertIn("usage limit: resume", screen)
        self.assertFalse((self.out / "FINAL.md").exists())
        self.assertEqual(self.read("reviewer-1/report.partial.md"), "first half\n")
        shutil.rmtree(self.state()["reviewers"][0]["workdir"])  # as after a cleanup of the temp folder
        code, screen = self.call("resume", str(self.out))
        self.assertEqual(code, 0, screen)
        self.assertNotIn("reviewer-2 started", screen)
        self.assertEqual(self.read("reviewer-1/report.md"), "first half\nsecond half\n")
        self.assertTrue((self.out / "FINAL.md").exists())

    def test_only_then_resume(self) -> None:
        code, screen = self.start("reply", "report", "-a", "full", "--only", "1")
        self.assertEqual(code, cli.INCOMPLETE)
        self.assertNotIn("reviewer-2 started", screen)
        self.assertEqual(self.call("resume", str(self.out))[0], 0)

    def test_agents_started_later_see_the_same_files(self) -> None:
        self.start("reply", "look", "-j", "look", "-w", str(self.project), "--only", "1")
        (self.project / "data.txt").unlink()
        (self.project / "late.txt").touch()
        code, screen = self.call("resume", str(self.out))
        self.assertEqual(code, 0, screen)
        for report in ("reviewer-2/report.md", "judge/report.md"):
            seen = json.loads(self.read(report))["files"]
            self.assertIn("data.txt", seen)
            self.assertNotIn("late.txt", seen)
        self.assertFalse((self.out / "workspace").exists())
        _, screen = self.call("judge", str(self.out), "-j", "look")
        self.assertIn("The workspace changed", screen)

    def test_timeout_stops_the_children_too(self) -> None:
        code, screen = self.start("hang", "reply", "-t", "0.03")
        self.assertEqual(code, cli.INCOMPLETE)
        self.assertIn("stopped after 0.03 minutes", screen)
        time.sleep(7)
        self.assertFalse((self.tmp / "orphan").exists(), "a child process survived")

    def test_interruption_stops_everything_and_can_be_resumed(self) -> None:
        with mock.patch.object(run.Run, "_touch_lock", side_effect=KeyboardInterrupt):
            code, screen = self.start("hang", "hang")
        self.assertEqual(code, 130)
        self.assertIn("blindjury resume", screen)
        self.assertEqual([s["status"] for s in self.state()["reviewers"]], ["failed", "failed"])
        self.assertFalse((self.out / "run.lock").exists())
        time.sleep(7)
        self.assertFalse((self.tmp / "orphan").exists(), "a child process survived")

    def test_judging_again_keeps_the_previous_verdict(self) -> None:
        self.start("reply", "reply", "-j", "reply")
        first = self.read("FINAL.md")
        (self.tmp / "mine.md").write_text("Solo {count} righe.", encoding="utf-8")
        code, screen = self.call("judge", str(self.out), "-j", "look", "--judge-prompt", str(self.tmp / "mine.md"))
        self.assertEqual(code, 0, screen)
        self.assertEqual(self.read("FINAL-1.md"), first)
        self.assertIn("Solo 2 righe.", self.read("judge/prompt-sent.md"))

    def test_a_run_in_progress_is_not_started_twice(self) -> None:
        self.start("reply", "flaky")
        (self.out / "run.lock").touch()
        code, screen = self.call("resume", str(self.out))
        self.assertEqual(code, 1)
        self.assertIn("already in progress", screen)
        old = time.time() - 1000
        os.utime(self.out / "run.lock", (old, old))
        self.assertNotIn("already in progress", self.call("resume", str(self.out))[1])

    def test_mistakes_are_found_before_anything_starts(self) -> None:
        for arguments, message in (
            (("reply", "nope"), "unknown CLI 'nope'"),
            (("reply", "reply", "-w", str(self.tmp / "missing")), "workspace not found"),
            (("reply", "reply", "-j", "nope"), "unknown CLI 'nope'"),
            (("reply", "reply", "--only", "3"), "--only"),
        ):
            code, screen = self.start(*arguments)
            self.assertEqual(code, 1)
            self.assertIn(message, screen)
            self.assertFalse(self.out.exists())

    def test_windows_line_endings_are_not_doubled(self) -> None:
        (self.tmp / "prompt.md").write_bytes(b"\xef\xbb\xbfone\r\ntwo\r\n")
        self.start("reply", "reply")
        self.assertEqual((self.out / "prompt.md").read_bytes(), b"one\ntwo\n")

    def test_interactive_menu(self) -> None:
        answers = iter(["reply", "wrong", "report", str(self.tmp / "prompt.md"), "reply", "", "", "n", "y"])
        with (
            mock.patch("builtins.input", lambda _question: next(answers)),
            mock.patch.object(cli, "_new_folder", return_value=self.out),
        ):
            code, screen = self.call()
        self.assertEqual(code, 0, screen)
        self.assertIn("unknown CLI 'wrong'", screen)
        self.assertTrue((self.out / "FINAL.md").exists())

    def test_doctor(self) -> None:
        code, screen = self.call("doctor", "reply", "flaky")
        self.assertEqual(code, 1)
        self.assertIn("+ reply: answers", screen)
        self.assertIn("x flaky:", screen)

    def install_claude(self, *behaviour: str) -> contextlib.AbstractContextManager:
        """Put a fake `claude` on PATH, as the built-in CLI and not as a custom one."""
        folder = self.tmp / "bin dir"
        folder.mkdir(exist_ok=True)
        words = " ".join(behaviour)
        if sys.platform == "win32":
            (folder / "claude.cmd").write_text(f'@"{sys.executable}" -X utf8 "{FAKE}" {words}\r\n', encoding="utf-8")
        else:
            script = folder / "claude"
            script.write_text(f'#!/bin/sh\nexec "{sys.executable}" -X utf8 "{FAKE}" {words}\n', encoding="utf-8")
            script.chmod(0o755)
        return mock.patch.dict(os.environ, {"PATH": f"{folder}{os.pathsep}{os.environ['PATH']}"})

    def test_builtin_cli_found_on_path(self) -> None:
        with self.install_claude("claude"):
            code, screen = self.start("claude:opus@high", "reply")
        self.assertEqual(code, 0, screen)
        self.assertEqual(self.read("reviewer-1/report.md"), "from claude\n")

    def test_the_heartbeat_says_what_each_agent_is_doing(self) -> None:
        with self.install_claude("claude-work", "2"), mock.patch.object(run, "HEARTBEAT_SECONDS", 0.5):
            code, screen = self.start("claude", "hang", "-w", str(self.project), "-t", "0.06")
        self.assertEqual(code, cli.INCOMPLETE, screen)
        beats = [line for line in screen.splitlines() if "reads data.txt" in line]
        self.assertTrue(beats, screen)
        # A path relative to the agent's private copy, and a count; the custom CLI keeps the plain line.
        self.assertRegex(beats[0], r"still working: reviewer-1 \(\d+s\) - reads data\.txt, 1 action; ")
        self.assertRegex(beats[0], r"; reviewer-2 \(\d+s\)$")

    def test_watch_shows_the_actions_of_a_finished_agent(self) -> None:
        with self.install_claude("claude-work"):
            self.start("claude", "reply", "-w", str(self.project))
        code, screen = self.call("watch", str(self.out))
        self.assertEqual(code, 0, screen)
        self.assertIn("Following reviewer-1 (claude)", screen)
        self.assertIn("reads data.txt", screen)
        self.assertIn("finished after", screen)
        self.assertIn("reviewer-1: done", screen)
        self.assertNotIn("live from", screen)
        code, screen = self.call("watch", str(self.out), "2")
        self.assertEqual(code, 1)
        self.assertIn("nothing to follow", screen)

    def test_watch_says_when_the_run_is_not_in_progress(self) -> None:
        with self.install_claude("claude-work"):
            self.start("claude", "reply", "--only", "2")
        code, screen = self.call("watch", str(self.out), "1")
        self.assertEqual(code, 0, screen)
        self.assertIn("The run is not in progress", screen)

    def test_leftover_folders_are_deleted_by_the_next_resume(self) -> None:
        real = workspace.remove_tree

        def locked(folder: Path, wait: float = 0) -> bool:
            return False if folder.name.startswith("bj-") else real(folder, wait)

        with mock.patch.object(run, "remove_tree", locked), mock.patch.object(run, "REMOVE_WAIT_SECONDS", 0):
            code, screen = self.start("reply", "reply", "--only", "1")
        self.assertEqual(code, cli.INCOMPLETE, screen)
        left = self.state()["leftovers"]
        self.assertEqual(len(left), 1)
        self.assertTrue(Path(left[0]).is_dir())
        self.assertIn("not fully deleted yet", screen)
        self.assertIn("Temporary folders not deleted yet", screen)
        code, screen = self.call("resume", str(self.out))
        self.assertEqual(code, 0, screen)
        self.assertEqual(self.state()["leftovers"], [])
        self.assertFalse(Path(left[0]).exists())
        self.assertEqual(list(self.tmp.glob("bj-*")), [])

    def test_the_issue_index_becomes_issues_json(self) -> None:
        self.clis["issues"] = fake("issues")
        code, screen = self.start("reply", "reply", "-j", "issues")
        self.assertEqual(code, 0, screen)
        data = json.loads(self.read("issues.json"))
        self.assertEqual(data["issues"], [
            {"id": "APP-1", "severity": "P1", "place": "app.py"},
            {"id": "APP-2", "severity": "P3", "place": "docs"},
        ])
        self.assertEqual((data["verdict"], data["judge"]), ("FINAL.md", "issues"))
        self.assertIn("APP-1 appears more than once", screen)
        self.assertIn("Issue index:", screen)
        # A new verdict without an index: the old index is kept with the old verdict, and none is left.
        code, screen = self.call("judge", str(self.out), "-j", "reply")
        self.assertEqual(code, 0, screen)
        self.assertTrue((self.out / "issues-1.json").exists())
        self.assertFalse((self.out / "issues.json").exists())
        self.assertIn("no issue index", screen)
        self.assertIn("no issue index", self.state()["judge"]["warnings"][0])
        # Own instructions that do not ask for an index: no warning.
        (self.tmp / "mine.md").write_text("Pick the best one.", encoding="utf-8")
        _, screen = self.call("judge", str(self.out), "-j", "reply", "--judge-prompt", str(self.tmp / "mine.md"))
        self.assertNotIn("no issue index", screen)


class WorkspaceTests(TempCase):
    def test_skips_rebuildable_folders_and_links(self) -> None:
        (self.project / "node_modules").mkdir()
        (self.project / "node_modules" / "x.js").touch()
        (self.project / "sub").mkdir()
        (self.project / "sub" / ".git").write_text("gitdir: /original/.git", encoding="utf-8")
        link = self.project / "link"
        if sys.platform == "win32":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(self.project)], check=True, capture_output=True)
        else:
            link.symlink_to(self.project)
        notes = workspace.copy_tree(self.project, self.tmp / "copy")
        copied = sorted(p.relative_to(self.tmp / "copy").as_posix() for p in (self.tmp / "copy").rglob("*"))
        self.assertEqual(copied, ["data.txt", "sub"])
        self.assertEqual(len(notes), 2)
        link.rmdir() if sys.platform == "win32" else link.unlink()

    def test_removes_read_only_files(self) -> None:
        target = self.tmp / "ro"
        target.mkdir()
        (target / "object").touch()
        (target / "object").chmod(0o444)
        self.assertTrue(workspace.remove_tree(target))

    def test_removal_is_tried_again_while_a_file_is_locked(self) -> None:
        target = self.tmp / "busy"
        target.mkdir()
        real, calls = shutil.rmtree, []

        def busy_once(path: object, **options: object) -> None:
            calls.append(path)
            if len(calls) > 2:  # the program holding the file has ended
                real(path, **options)

        with mock.patch.object(workspace.shutil, "rmtree", busy_once):
            self.assertFalse(workspace.remove_tree(target))
            self.assertTrue(workspace.remove_tree(target, wait=5))
        self.assertEqual(len(calls), 3)


class AgentTests(unittest.TestCase):
    def test_spec(self) -> None:
        self.assertEqual(Spec.parse("claude:opus@high"), Spec("claude", "opus", "high"))
        self.assertEqual(Spec.parse("ollama:llama3:8b"), Spec("ollama", "llama3:8b"))
        for text in ("claude", "claude:opus", "claude:opus@high", "ollama:llama3:8b"):
            self.assertEqual(str(Spec.parse(text)), text)
        for text in ("", ":opus", "claude:opus@huge", "claude:a&b", "claude:%PATH%", "claude:--flag"):
            with self.assertRaises(AgentError, msg=text):
                Spec.parse(text)

    def test_agents_do_not_get_the_private_python_of_uvx(self) -> None:
        private = Path(tempfile.gettempdir(), "uv", "archive-v0", "abc")
        scripts = str(private / ("Scripts" if sys.platform == "win32" else "bin"))
        path = os.pathsep.join([scripts, "elsewhere"])
        with mock.patch.object(sys, "prefix", str(private)), mock.patch.dict(os.environ, {"PATH": path}):
            self.assertEqual(agents.child_env()["PATH"], "elsewhere")
        with mock.patch.dict(os.environ, {"PATH": path}):
            self.assertEqual(agents.child_env()["PATH"], path)

    def test_read_access_never_grants_the_shell(self) -> None:
        with mock.patch.object(agents.shutil, "which", side_effect=lambda name, path: name):
            commands = {name: agents.build_launch(Spec(name), "read", {}).argv for name in agents.BUILTIN}
        self.assertNotIn("Bash", " ".join(commands["claude"]))
        self.assertNotIn("--dangerously-skip-permissions", commands["agy"])
        self.assertIn('{"useG1Credits": false}', commands["agy"])
        self.assertIn("read-only", commands["codex"])
        self.assertNotIn("yolo", commands["gemini"])

    def answer(self, cli_name: str, stdout: object, stderr: str = "", code: int = 0) -> agents.Answer:
        text = stdout if isinstance(stdout, str) else json.dumps(stdout)
        return agents.read_answer(Spec(cli_name), {}, text, stderr, code)

    def test_reading_answers(self) -> None:
        self.assertEqual(self.answer("agy", {"status": "SUCCESS", "response": "hi"}).text, "hi")
        self.assertEqual(self.answer("gemini", {"response": "hi"}).text, "hi")
        codex = '{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n{"type":"turn.completed"}'
        self.assertEqual(self.answer("codex", codex).text, "hi")

    def test_reading_errors(self) -> None:
        limit = {"type": "result", "subtype": "success", "is_error": True, "result": "You've hit your limit"}
        answer = self.answer("claude", limit, code=1)
        self.assertEqual((answer.text, answer.error), ("", "You've hit your limit"))
        self.assertTrue(agents.looks_like_quota(answer.error))
        self.assertEqual(self.answer("agy", {"status": "ERROR", "error": "bad model"}, code=1).error, "bad model")
        self.assertIn("without an answer", self.answer("claude", "").error)
        self.assertIn("boom", self.answer("gemini", "", "boom", 42).error)

    def test_denied_tools_are_reported(self) -> None:
        event = {"type": "result", "result": "x", "permission_denials": [{"tool_name": "Bash"}]}
        self.assertIn("Bash", self.answer("claude", event).warnings[0])

    def test_following_claude_and_codex(self) -> None:
        root = str(Path(tempfile.gettempdir(), "bj-x"))
        claude = agents_activity("claude", root, [
            {"type": "system", "subtype": "init", "cwd": root, "model": "opus"},
            {"type": "assistant", "message": {"content": [
                {"type": "text", "text": "Looking."},
                {"type": "tool_use", "id": "1", "name": "Write", "input": {"file_path": str(Path(root, "R.md"))}},
                {"type": "tool_use", "id": "2", "name": "Bash", "input": {"command": "pytest", "description": "tests"}},
            ]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "2", "is_error": True,
                                                       "content": [{"type": "text", "text": "boom"}]}]}},
            {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "rateLimitType": "five_hour"}},
        ])
        lines, activity = claude
        self.assertEqual(lines[:4], ["session started, model opus", 'says "Looking."', "writes R.md", "runs pytest (tests)"])
        self.assertEqual(lines[4], "! failed (runs pytest (tests)): boom")
        self.assertIn("usage limit: rejected", lines[5])
        self.assertEqual(activity.actions, 2)
        codex_lines, codex = agents_activity("codex", root, [
            {"type": "item.started", "item": {"id": "a", "type": "command_execution", "command": "ls"}},
            {"type": "item.completed", "item": {"id": "a", "type": "command_execution", "command": "ls", "exit_code": 2}},
            {"type": "item.completed", "item": {"id": "b", "type": "file_change",
                                                "changes": [{"path": str(Path(root, "x.py")), "kind": "add"}]}},
            {"type": "turn.completed"},
        ])
        self.assertEqual(codex_lines, ["runs ls", "! exit code 2: ls", "creates x.py", "finished"])
        self.assertEqual(codex.actions, 2)
        self.assertTrue(codex.finished)
        self.assertEqual(codex.summary(), "creates x.py, 2 actions")

    @unittest.skipUnless(sys.platform == "win32", "Windows consoles only")
    def test_quick_edit_is_turned_off_and_back_on(self) -> None:
        from blindjury import console

        calls = []

        class Kernel32:
            GetStdHandle = staticmethod(lambda which: 7)
            SetConsoleMode = staticmethod(lambda handle, mode: calls.append(mode) or True)

            @staticmethod
            def GetConsoleMode(handle: int, pointer: object) -> bool:
                pointer._obj.value = 0x01F7  # what a new console window has: QuickEdit on
                return True

        with mock.patch.object(console, "_kernel32", return_value=Kernel32), console.no_quick_edit():
            self.assertEqual(calls, [(0x01F7 & ~0x0040) | 0x0080])
        self.assertEqual(calls[1], 0x01F7 | 0x0080)

    def test_reading_the_issue_index(self) -> None:
        text = "x\n| ISSUE | `A-1` | P0 | `src/a b.py` |\n> ISSUE | A-2 | P9 | bad\n  * ISSUE |B-1|P2|both\n"
        issues, problems = prompts.read_issues(text)
        self.assertEqual([(i["id"], i["severity"], i["place"]) for i in issues],
                         [("A-1", "P0", "src/a b.py"), ("B-1", "P2", "both")])
        self.assertEqual(problems, [])
        self.assertEqual(prompts.read_issues("## Issue index\n\nISSUE | none\n"), ([], []))
        self.assertIsNone(prompts.read_issues("no index here; ISSUE | X | P1 | y is not at a line start"))
        self.assertTrue(prompts.asks_for_index(prompts.DEFAULT_JUDGE_PROMPT))
        # The instructions themselves are not an index.
        self.assertIsNone(prompts.read_issues(prompts.DEFAULT_JUDGE_PROMPT))

    def test_long_reports_are_never_shortened(self) -> None:
        reports = {"A": "x" * prompts.INLINE_LIMIT, "B": "y"}
        text = prompts.judge_prompt("{count}", "task", reports, has_workspace=False, access="read")
        self.assertNotIn("xxx", text)
        self.assertIn("blindjury-reports/A.md", text)


if __name__ == "__main__":
    unittest.main()
