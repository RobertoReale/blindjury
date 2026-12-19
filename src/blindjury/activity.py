"""What a running agent is doing, read from the JSON events it writes to its stdout.log as it works.

Claude Code (`--output-format stream-json`) and codex (`exec --json`) write one event per line, as it
happens, each in its own format. agy and gemini write their answer only at the end, and custom CLIs
anything at all: for them there is nothing to follow.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

FOLLOWED = ("claude", "codex")
WIDTH = 100


def short(text: object, width: int = WIDTH) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= width else text[: width - 3] + "..."


class Activity:
    """Follows one agent's stdout.log and keeps its last action and how many it did."""

    def __init__(self, cli: str, log: Path, workdir: str = "") -> None:
        self.cli, self.log = cli, log
        self.roots = [workdir] if workdir else []
        self.actions = 0
        self.last = ""
        self.last_at = 0.0  # time.monotonic() of the last action, 0 before the first one
        self.finished = False  # the agent wrote its final event
        self._offset = 0
        self._partial = b""
        self._tools: dict[str, str] = {}  # Claude's tool_use id -> what it was, to name a failing one
        self._seen: set[str] = set()  # codex item ids already counted

    # ---------------------------------------------------------------- reading

    def update(self) -> list[str]:
        """Read what was added to the log since the last call, and return one line per new event."""
        try:
            size = self.log.stat().st_size
        except OSError:
            return []
        if size < self._offset:  # the step was started again and its log rewritten
            self._offset, self._partial = 0, b""
        if size == self._offset:
            return []
        with open(self.log, "rb") as file:
            file.seek(self._offset)
            data = self._partial + file.read(size - self._offset)
        self._offset = size
        *complete, self._partial = data.split(b"\n")
        lines: list[str] = []
        for raw in complete:
            try:
                event = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(event, dict):
                lines += self.describe(event)
        return lines

    def describe(self, event: dict[str, Any]) -> list[str]:
        lines = self._claude(event) if self.cli == "claude" else self._codex(event)
        return [line for line in lines if line]

    def summary(self) -> str:
        """`reads src/app.py, 12 actions`, or "" before the first action."""
        if not self.last:
            return ""
        quiet = time.monotonic() - self.last_at
        when = f" ({_minutes(quiet)} ago)" if quiet >= 120 else ""
        count = f", {self.actions} action{'s' if self.actions != 1 else ''}" if self.actions else ""
        return f"{short(self.last, 70)}{when}{count}"

    # ---------------------------------------------------------------- helpers

    def _action(self, text: str, counted: bool = True) -> str:
        self.last, self.last_at = text, time.monotonic()
        self.actions += counted
        return text

    def path(self, value: object) -> str:
        """A path relative to the agent's working folder when it is inside it."""
        text = str(value or "")
        folded = os.path.normcase(text.replace("/", os.sep))
        for root in self.roots:
            base = os.path.normcase(root.replace("/", os.sep)).rstrip("\\/")
            if base and (folded == base or folded.startswith(base + os.sep)):
                text = text[len(base):].lstrip("\\/") or "."
                break
        return text.replace("\\", "/")

    # ---------------------------------------------------------------- Claude Code

    def _claude(self, event: dict[str, Any]) -> list[str]:
        kind, sub = event.get("type"), event.get("subtype")
        if kind == "system" and sub == "init":
            if event.get("cwd"):
                self.roots.append(str(event["cwd"]))
            return [f"session started, model {event.get('model') or '?'}"]
        if kind == "system" and sub == "task_started":
            return [f"~ in the background: {short(event.get('description'))}"]
        if kind == "system" and sub == "task_notification":
            return [f"~ background task {event.get('status') or 'ended'}: {short(event.get('summary'))}"]
        if kind == "rate_limit_event":
            info = event.get("rate_limit_info") or {}
            if info.get("status") not in (None, "allowed", "allowed_warning"):
                return [self._action(f"! usage limit: {info.get('status')} ({info.get('rateLimitType')})", False)]
            return []
        if kind == "result":
            self.finished = True
            minutes = (event.get("duration_ms") or 0) / 60000
            state = "ended with an error" if event.get("is_error") else "finished"
            return [f"{state} after {minutes:.0f} min, {event.get('num_turns') or 0} turns: {short(event.get('result'))}"]
        if kind not in ("assistant", "user"):
            return []
        content = (event.get("message") or {}).get("content")
        if not isinstance(content, list):
            return []
        lines = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and str(block.get("text") or "").strip():
                lines.append(self._action(f'says "{short(block["text"], 90)}"', False))
            elif block.get("type") == "tool_use":
                text = self._claude_tool(str(block.get("name") or ""), block.get("input") or {})
                self._tools[str(block.get("id"))] = text
                lines.append(self._action(text))
            elif block.get("type") == "tool_result" and block.get("is_error"):
                body = block.get("content")
                if isinstance(body, list):
                    body = " ".join(str(part.get("text", "")) for part in body if isinstance(part, dict))
                what = self._tools.get(str(block.get("tool_use_id")), "a tool")
                lines.append(f"! failed ({short(what, 50)}): {short(body, 90)}")
        return lines

    def _claude_tool(self, name: str, args: dict[str, Any]) -> str:
        if name in ("Bash", "PowerShell"):
            what = args.get("description")
            return f"runs {short(args.get('command'), 80)}" + (f" ({short(what, 50)})" if what else "")
        verbs = {"Read": "reads", "Write": "writes", "Edit": "edits", "MultiEdit": "edits", "NotebookEdit": "edits"}
        if name in verbs:
            return f"{verbs[name]} {self.path(args.get('file_path') or args.get('notebook_path'))}"
        if name == "Grep":
            where = f" in {self.path(args['path'])}" if args.get("path") else ""
            return f"searches '{short(args.get('pattern'), 60)}'{where}"
        if name == "Glob":
            return f"lists {short(args.get('pattern'), 60)}"
        if name == "WebFetch":
            return f"fetches {short(args.get('url'), 80)}"
        if name == "WebSearch":
            return f"searches the web for '{short(args.get('query'), 60)}'"
        if name in ("Task", "Agent"):
            return f"starts a subagent: {short(args.get('description') or args.get('prompt'), 80)}"
        if name == "TodoWrite":
            return "updates its to-do list"
        return f"{name} {short(json.dumps(args, ensure_ascii=False), 80)}"

    # ---------------------------------------------------------------- codex

    def _codex(self, event: dict[str, Any]) -> list[str]:
        kind = event.get("type")
        if kind == "thread.started":
            return ["session started"]
        if kind == "turn.completed":
            self.finished = True
            return ["finished"]
        if kind in ("turn.failed", "error"):
            error = event.get("error") or event.get("message")
            if isinstance(error, dict):
                error = error.get("message") or json.dumps(error, ensure_ascii=False)
            if kind == "turn.failed":
                self.finished = True
            return [self._action(f"! error: {short(error)}", False)]
        if kind not in ("item.started", "item.completed"):
            return []
        item = event.get("item") or {}
        if not isinstance(item, dict):
            return []
        kind, ident, done = item.get("type"), str(item.get("id") or ""), event.get("type") == "item.completed"
        new = not ident or ident not in self._seen
        if ident:
            self._seen.add(ident)
        if kind == "command_execution":
            code = item.get("exit_code")
            lines = [self._action(f"runs {short(item.get('command'), 80)}")] if new else []
            if done and code not in (None, 0):
                lines.append(f"! exit code {code}: {short(item.get('command'), 80)}")
            return lines
        if kind == "file_change" and done:
            verbs = {"add": "creates", "delete": "deletes", "update": "edits"}
            changes = [c for c in item.get("changes") or [] if isinstance(c, dict)]
            return [self._action(f"{verbs.get(str(c.get('kind')), 'changes')} {self.path(c.get('path'))}") for c in changes]
        if kind == "agent_message" and done and str(item.get("text") or "").strip():
            return [self._action(f'says "{short(item.get("text"), 90)}"', False)]
        if kind == "web_search" and new:
            return [self._action(f"searches the web for '{short(item.get('query'), 60)}'")]
        if kind == "mcp_tool_call" and new:
            return [self._action(f"calls {item.get('server')}.{item.get('tool')}")]
        return []


def _minutes(seconds: float) -> str:
    minutes = int(seconds // 60)
    return f"{minutes // 60}h {minutes % 60}m" if minutes >= 60 else f"{minutes}m"
