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
from blindjury.agents import AgentError, Spec

FAKE = str(Path(__file__).with_name("fake_agent.py"))


def fake(behaviour: str, *more: str) -> dict:
    return {"command": [sys.executable, "-X", "utf8", FAKE, behaviour, *more]}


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

    def test_builtin_cli_found_on_path(self) -> None:
        folder = self.tmp / "bin dir"
        folder.mkdir()
        if sys.platform == "win32":
            (folder / "claude.cmd").write_text(f'@"{sys.executable}" "{FAKE}" claude\r\n', encoding="utf-8")
        else:
            script = folder / "claude"
            script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" claude\n', encoding="utf-8")
            script.chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{folder}{os.pathsep}{os.environ['PATH']}"}):
            code, screen = self.start("claude:opus@high", "reply")
        self.assertEqual(code, 0, screen)
        self.assertEqual(self.read("reviewer-1/report.md"), "from claude\n")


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

    def test_long_reports_are_never_shortened(self) -> None:
        reports = {"A": "x" * prompts.INLINE_LIMIT, "B": "y"}
        text = prompts.judge_prompt("{count}", "task", reports, has_workspace=False, access="read")
        self.assertNotIn("xxx", text)
        self.assertIn("blindjury-reports/A.md", text)


if __name__ == "__main__":
    unittest.main()
