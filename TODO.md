# To do

## Say what each agent is doing, not only that it is working

While a run waits, the heartbeat prints only the names and the minutes
(`src/blindjury/run.py`, the `still working:` line):

```
  still working: reviewer-2 (12m 2s), judge (12m 2s)
```

There is no way to tell whether an agent is reading, running tests, writing its report or stuck.

The information is already on disk. Claude agents run with `--output-format stream-json --verbose`
and codex with `exec --json` (`agents.py`), so `<run>/<step>/stdout.log` gets one JSON line per
action, as it happens. Each of the two has its own event format.

Idea:

- Read the new lines of each active agent's `stdout.log` at every heartbeat and add its last action
  and a count, for example
  `still working: judge (12m) - writes BLINDJURY_REPORT.md, 63 commands`.
  Paths shown relative to the agent's working folder.
- Optional: a `blindjury watch <folder> [step]` command that follows one agent live, one line per
  action (file read or written, command run, the agent's short text between tools, rate-limit events).
- Agents that write their output only at the end (`agy` and `gemini`, with `--output-format json`)
  and custom CLIs keep the plain line.

A working example of the parsing of Claude's events exists outside this repository:
`autopilota/guarda.py` in the "Progetti studio" folder.

Do not reinstall blindjury while a run is in progress: Windows locks the files in use.
