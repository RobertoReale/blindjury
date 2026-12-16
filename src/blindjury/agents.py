"""The AI command-line tools blindjury can drive, and how to read their answers."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

EFFORTS = ("low", "medium", "high", "xhigh", "max")
PROMPT_FILE = "BLINDJURY_PROMPT.md"
BUILTIN = ("claude", "agy", "codex", "gemini")
INSTALL_HINTS = {
    "claude": "https://code.claude.com/docs",
    "agy": "https://antigravity.google/docs/cli",
    "codex": "https://github.com/openai/codex",
    "gemini": "https://github.com/google-gemini/gemini-cli",
}
# Suggestions for the interactive menu; any other model name can be typed.
SUGGESTED_MODELS = {"claude": ["opus", "sonnet", "haiku"]}

Custom = dict[str, dict[str, Any]]

_SAFE_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._:/()\[\]-]*")
_QUOTA = re.compile(
    r"usage limit|rate.?limit|quota|limit reached|hit your .*limit|resource.?exhausted|too many requests",
    re.I,
)
_READ_TOOLS = "Read,Glob,Grep,WebFetch,WebSearch"
_FULL_TOOLS = "Bash,Read,Glob,Grep,Edit,Write,WebFetch,WebSearch"


class AgentError(Exception):
    """A problem the user can fix: bad model name, missing program, bad config."""


@dataclass(frozen=True)
class Spec:
    """One agent: a command-line tool, optionally a model and an effort level."""

    cli: str
    model: str = ""
    effort: str = ""

    @classmethod
    def parse(cls, text: str) -> Spec:
        cli, _, model = text.strip().partition(":")
        effort = ""
        head, at, tail = model.rpartition("@")
        if at:
            if tail not in EFFORTS:
                raise AgentError(f"unknown effort '{tail}' in '{text}': use one of {', '.join(EFFORTS)}")
            model, effort = head, tail
        if not cli:
            raise AgentError("empty agent: write it as CLI, CLI:MODEL or CLI:MODEL@EFFORT")
        # On Windows some CLIs are .cmd files, where cmd.exe would interpret characters such as & or %.
        if model and not _SAFE_MODEL.fullmatch(model):
            raise AgentError(f"unsupported characters in model name '{model}'")
        return cls(cli, model, effort)

    def __str__(self) -> str:
        return self.cli + (f":{self.model}" if self.model or self.effort else "") + (
            f"@{self.effort}" if self.effort else ""
        )


@dataclass
class Launch:
    """A command ready to start. The prompt goes on stdin unless `stdin` is False."""

    argv: list[str]
    stdin: bool = True


@dataclass
class Answer:
    text: str = ""
    error: str = ""
    warnings: list[str] = field(default_factory=list)


def load_config(path: Path | None) -> Custom:
    """Return the custom CLIs of a config file: {"clis": {"name": {"command": [...]}}}."""
    explicit = path is not None
    path = path or Path.home() / ".blindjury.json"
    if not path.is_file():
        if explicit:
            raise AgentError(f"config file not found: {path}")
        return {}
    try:
        clis: Custom = json.loads(path.read_text(encoding="utf-8-sig")).get("clis", {})
        for name, entry in clis.items():
            command = entry["command"]
            if not command or not all(isinstance(part, str) for part in command):
                raise TypeError(f"'{name}': \"command\" must be a non-empty list of strings")
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise AgentError(f"invalid config file {path}: {type(exc).__name__}: {exc}") from exc
    return clis


def find_program(spec: Spec, custom: Custom) -> str:
    if spec.cli in custom:
        name = str(custom[spec.cli]["command"][0])
    elif spec.cli in BUILTIN:
        name = spec.cli
    else:
        known = ", ".join([*BUILTIN, *custom])
        raise AgentError(f"unknown CLI '{spec.cli}'. Known: {known}. Others can be added in the config file.")
    found = shutil.which(name, path=child_env().get("PATH"))
    if not found:
        hint = INSTALL_HINTS.get(spec.cli)
        raise AgentError(f"'{name}' is not installed or not on PATH" + (f" ({hint})" if hint else ""))
    return found


def build_launch(spec: Spec, access: str, custom: Custom) -> Launch:
    """Build the command line. `access` is "read" (no shell, no edits) or "full"."""
    program = find_program(spec, custom)
    full = access == "full"

    if spec.cli in custom:
        entry = custom[spec.cli]
        args = [
            part.replace("{model}", spec.model).replace("{effort}", spec.effort).replace("{prompt_file}", PROMPT_FILE)
            for part in entry["command"][1:]
        ]
        return Launch([program, *args], stdin=entry.get("stdin", True))

    if spec.cli == "claude":
        argv = [program, "-p", "--output-format", "stream-json", "--verbose", "--no-session-persistence"]
        argv += ["--strict-mcp-config"]
        if full:
            argv += ["--permission-mode", "acceptEdits", "--allowedTools", _FULL_TOOLS]
        else:
            argv += ["--tools", _READ_TOOLS, "--allowedTools", _READ_TOOLS]
        argv += ["--model", spec.model] if spec.model else []
        argv += ["--effort", spec.effort] if spec.effort else []
        return Launch(argv)

    if spec.cli == "agy":
        # agy takes the prompt as an argument; a file avoids the length limit of Windows command lines.
        argv = [program, "-p", f"Read the file {PROMPT_FILE} in the current folder and do what it says."]
        argv += ["--output-format", "json", "--disable-slash-commands"]
        # A spent quota must stop the agent, not move on to the AI credits the user paid for.
        argv += ["--settings", '{"useG1Credits": false}']
        argv += ["--dangerously-skip-permissions"] if full else ["--mode", "plan", "--sandbox"]
        argv += ["--model", spec.model] if spec.model else []
        argv += ["--effort", spec.effort] if spec.effort else []
        return Launch(argv, stdin=False)

    if spec.cli == "codex":
        argv = [program, "exec", "--json", "--skip-git-repo-check", "--ephemeral"]
        argv += ["--sandbox", "workspace-write" if full else "read-only"]
        argv += ["--model", spec.model] if spec.model else []
        argv += ["-c", f"model_reasoning_effort={spec.effort}"] if spec.effort else []
        return Launch([*argv, "-"])

    if spec.effort:
        raise AgentError("the gemini CLI has no effort option: write gemini:MODEL")
    argv = [program, "--output-format", "json", "--approval-mode", "yolo" if full else "default"]
    argv += ["--model", spec.model] if spec.model else []
    return Launch(argv)


def child_env() -> dict[str, str]:
    """The environment for agents, without traces of the session blindjury itself runs in."""
    env = dict(os.environ)
    for name in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT"):
        env.pop(name, None)
    # uvx and pipx put their private Python first on PATH; agents must get the user's Python instead.
    prefix = Path(sys.prefix)
    if {"archive-v0", "environments-v2", "pipx"} & set(prefix.parts) or prefix.parent.name == "tools":
        own = {os.path.normcase(str(prefix / "bin")), os.path.normcase(str(prefix / "Scripts"))}
        parts = env.get("PATH", "").split(os.pathsep)
        env["PATH"] = os.pathsep.join(p for p in parts if os.path.normcase(p.rstrip("\\/")) not in own)
        env.pop("VIRTUAL_ENV", None)
    # Claude Code stops shell commands after two minutes by default: too little for a real test suite.
    env.setdefault("BASH_DEFAULT_TIMEOUT_MS", "600000")
    env.setdefault("BASH_MAX_TIMEOUT_MS", "1800000")
    env["NO_COLOR"] = "1"
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def _json_events(text: str) -> list[dict[str, Any]]:
    """Read a JSON document, a JSON array or one JSON object per line."""
    try:
        whole = json.loads(text)
        items = whole if isinstance(whole, list) else [whole]
    except ValueError:
        items = []
        for line in text.splitlines():
            try:
                items.append(json.loads(line))
            except ValueError:
                continue
    return [item for item in items if isinstance(item, dict)]


def _message(value: object) -> str:
    if isinstance(value, dict):
        value = value.get("message") or json.dumps(value, ensure_ascii=False)
    return str(value or "").strip()


def read_answer(spec: Spec, custom: Custom, stdout: str, stderr: str, exit_code: int) -> Answer:
    """Turn the raw output of a finished CLI into its final text, or into a readable error."""
    answer = Answer()
    if spec.cli in custom:
        answer.text = stdout.strip()
    else:
        events = _json_events(stdout)
        if spec.cli == "claude":
            results = [e for e in events if e.get("type") == "result"]
            if results:
                last = results[-1]
                answer.text = _message(last.get("result"))
                if last.get("is_error") or last.get("subtype", "success") != "success":
                    answer.error = answer.text or f"stopped: {last.get('subtype')}"
                    answer.text = ""
                denied = last.get("permission_denials") or []
                if denied:
                    names = sorted({str(d.get("tool_name")) for d in denied if isinstance(d, dict)})
                    answer.warnings.append(f"{len(denied)} tool calls were denied ({', '.join(names)})")
        elif spec.cli == "agy":
            if events:
                last = events[-1]
                answer.text = _message(last.get("response"))
                if last.get("status", "SUCCESS") != "SUCCESS":
                    answer.error = _message(last.get("error")) or f"status {last.get('status')}"
                    answer.text = ""
            if re.search(r"denied|not permitted|requires approval", stderr, re.I):
                answer.warnings.append("some tool calls were denied; see stderr.log")
        elif spec.cli == "codex":
            for event in events:
                item = event.get("item") or {}
                if event.get("type") == "item.completed" and item.get("type") == "agent_message":
                    answer.text = _message(item.get("text"))
                elif event.get("type") in ("turn.failed", "error"):
                    answer.error = _message(event.get("error") or event.get("message"))
                elif event.get("type") == "turn.completed":
                    answer.error = ""
        else:
            for event in events:
                answer.text = _message(event.get("response")) or answer.text
                answer.error = _message(event.get("error")) or answer.error

    if exit_code != 0 and not answer.error:
        tail = (stderr.strip() or stdout.strip())[-600:]
        answer.error = f"exit code {exit_code}" + (f": {tail}" if tail else "")
    if not answer.error and not answer.text:
        answer.error = "the program ended without an answer" + (f": {stderr.strip()[-600:]}" if stderr.strip() else "")
    return answer


def looks_like_quota(error: str) -> bool:
    return bool(_QUOTA.search(error))
