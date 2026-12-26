# blindjury

[![CI](https://github.com/RobertoReale/blindjury/actions/workflows/ci.yml/badge.svg)](https://github.com/RobertoReale/blindjury/actions/workflows/ci.yml)

Give the same prompt to two AI agents that cannot see each other's work, then let a third one check both
reports and write the final answer.

It drives the command-line tools you already use (Claude Code, Antigravity, Codex, Gemini CLI, or any other
you configure), so it needs no API keys of its own. It runs on Windows and Linux, and it is plain Python
with no dependencies.

[Italiano](README.it.md)

```text
                 ┌─> agent 1, in its own copy of your folder ─> report ─┐
your prompt ─────┤                                                      ├─> judge ─> FINAL.md
                 └─> agent 2, in its own copy of your folder ─> report ─┘
```

## Why

Two models make different mistakes. Asking both and comparing is useful, but by hand it is tedious, and
letting one of them run the show means it ends up judging its own work. blindjury keeps the roles apart:

- **Blind reviewers.** Each agent works in a private copy of your folder and is not shown the other's report.
- **Anonymous reports.** The judge sees "A" and "B" in random order. `FINAL.md` tells you who was who.
- **A judge that checks.** It also gets a copy of your folder, and is told to verify claims rather than count
  votes, and to list what it discarded and why.
- **Nothing shortened.** Long reports reach the judge as files, in full.
- **Interruptions are normal.** If an agent hits a usage limit, `blindjury resume` repeats only what is
  missing, and the agent continues its own unfinished report. Your folder is frozen when the run starts, so an
  agent that begins hours later still sees the same files.

## Install

You need Python 3.10 or later and at least one supported CLI, already logged in.

```bash
uv tool install git+https://github.com/RobertoReale/blindjury
# or
pipx install git+https://github.com/RobertoReale/blindjury
```

## Use

Run `blindjury` and answer the questions: the two agents, the prompt, the judge, the judge's instructions.

Or write everything on one line:

```bash
blindjury run -r claude:opus -r agy:gemini-4-neon-high -j claude:opus -p prompt.md
```

To review a project, pass its folder and let the agents run commands:

```bash
blindjury run -r claude:opus@high -r agy:gemini-4-neon-high -j claude:opus -p audit.md -w ./my-project -a full
```

| Option | Meaning |
|---|---|
| `-r`, `--reviewer AGENT` | An agent that receives the prompt. Give it twice, or more |
| `-p`, `--prompt FILE` | The prompt; `-` reads it from stdin |
| `-j`, `--judge AGENT` | Who writes the synthesis. Without it you get just the reports |
| `--judge-prompt FILE` | Your own instructions for the judge |
| `-w`, `--workspace DIR` | The folder the agents need. Each one gets a copy |
| `-a`, `--access read\|full` | `read` (default): no shell, no edits. `full`: see [Safety](#safety) |
| `-t`, `--timeout MIN` | Minutes allowed to each agent, 120 by default |
| `-o`, `--out DIR` | Where to save the run. Default: `blindjury-runs/<date>` |
| `--only N` | Start only reviewer N for now; `resume` does the rest |

An agent is written `CLI`, `CLI:MODEL` or `CLI:MODEL@EFFORT`, for example `claude`, `claude:opus`,
`claude:opus@high`.

### Other commands

```bash
blindjury doctor                      # which CLIs are installed
blindjury doctor claude:haiku         # does this agent really answer? (uses a little quota)
blindjury resume RUN                  # do what is missing
blindjury judge RUN -j codex          # a new verdict on the same reports; the old one is kept
blindjury judge-prompt > judge.md     # the default judge instructions, to edit and pass with --judge-prompt
blindjury watch RUN [judge|N]         # follow one agent live: files read and written, commands, limits
```

In your own judge instructions, `{count}` becomes the number of reports. The original prompt and the reports
are always added for you.

While a run waits, every minute it says what each agent did last, for example
`still working: judge (12m 2s) - writes BLINDJURY_REPORT.md, 63 actions`. `watch` shows the same, one line
per action; `--all` shows the history from the start. Both work for `claude` and `codex`, which report each
action as it happens; `agy`, `gemini` and custom CLIs write their output only at the end.

### Issue index

The default judge instructions end the verdict with an index of the verified issues, one line each:

```text
ISSUE | AUTH-1 | P1 | src/auth.py
```

blindjury writes it also as `issues.json` next to `FINAL.md`, for programs that act on the verdict, and warns
when the judge was asked for the index and did not write it. In your own judge instructions, ask for the same
lines if you want `issues.json`.

### From the audit to the fixes

blindjury finds the issues and changes nothing. [phasekit](https://github.com/RobertoReale/phasekit) can fix
them: it turns `issues.json` into a plan, then runs it one task and one commit at a time, with your tests green
before every merge. In a project that has its `phasekit.json` (`phasekit init`, the gates set) and a clean tree:

```bash
blindjury run -r claude:opus -r codex -j claude:opus -p audit.md -w . -a full -o ../audit
phasekit draft -File ../audit/issues.json
# read PLAN.md, then commit the files it names
phasekit auto -Detach
```

Keep the run folder outside the project, as here: `phasekit draft` wants a clean tree. Read the plan before
`auto`: a judge can be wrong, and this is the cheapest place to notice.

### What you get

```text
blindjury-runs/20261216-143000/
├── FINAL.md              the judge's answer
├── issues.json           the verified issues of FINAL.md: ID, severity, place
├── reviewer-1/report.md  the two reports, plus the raw logs and the exact prompt sent
├── reviewer-2/report.md
├── judge/
├── prompt.md
├── judge-prompt.md
└── run.json              state of the run, who was A and who was B
```

The exit code is 0 when everything is finished, 1 for a mistake in the command, 3 when something is still
missing and 130 after Ctrl+C.

## Supported CLIs

| Name | Tool | Tested |
|---|---|---|
| `claude` | [Claude Code](https://code.claude.com/docs) | Real runs, on Windows |
| `agy` | [Antigravity CLI](https://antigravity.google/docs/cli) | Only start-up and error handling |
| `codex` | [Codex CLI](https://github.com/openai/codex) | Not yet |
| `gemini` | [Gemini CLI](https://github.com/google-gemini/gemini-cli) | Not yet |

The rest (parallel runs, timeouts, interruption, resume, judging) is covered by automatic tests that use a
simulated agent on Windows, Linux and macOS. Reports about the other CLIs are welcome.

### Add another one

Any program that reads a prompt from stdin and prints an answer works. Describe it in `~/.blindjury.json`:

```json
{
  "clis": {
    "ollama": { "command": ["ollama", "run", "{model}"] }
  }
}
```

Then use `-r ollama:llama3:8b`. `{model}`, `{effort}` and `{prompt_file}` are replaced; add `"stdin": false`
if the program reads the prompt from `{prompt_file}` instead. A program without file tools can only use what
is in its prompt: it can judge reports up to 60,000 characters in total, which are included in the prompt.

## Safety

- With `--access full` the agents **run commands on your computer without asking**. They start in a copy and
  are told to stay there, but a copy is not a sandbox: a command can still reach the rest of the disk and the
  network. Use it with prompts and projects you trust, or inside a container.
- With `--access read`, agents get no shell and no editing tools, as far as each CLI can enforce it. Custom
  CLIs get whatever you configure.
- If files in your original folder change during a run, blindjury says which ones.
- Copies leave out links, `node_modules`, virtual environments and caches. They **include** everything else,
  such as `.env` files and the git history: the agents, and so their providers, can read them.
- Every run uses the quota of your accounts, two reviewers plus a judge. Check whether your plans charge for
  extra usage.

## Limits

- Blindness is practical, not cryptographic: the agents run under the same user, and a report's style may
  hint at its author.
- A judge can be wrong too. For decisions that matter, read the "Discarded" and "Not verified" sections.
- On Windows, selecting with the mouse is off in the window while blindjury works: an open selection blocks
  every program that writes to the window, and so the run. Edit > Mark in the window menu still works.

## Development

```bash
python -m pip install -e .
python -m unittest discover -s tests
```

## Related projects

[llm-council](https://github.com/0ri/llm-council) and [agent-council](https://github.com/yogirk/agent-council)
(anonymous peer review), [Council](https://github.com/seeARMS/council) (one question to several CLIs) and
[counselors](https://github.com/aarondfrancis/counselors) (parallel CLI reviews) inspired parts of the design.
No code was copied.

## License

[MIT](LICENSE)
