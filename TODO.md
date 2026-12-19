# To do

## A click in the console window freezes the run (Windows)

Seen on 2026-12-18: a click in the console started a selection ("QuickEdit" mode, the title turns
to "Select ..."). While a selection is open, Windows blocks every program that writes to that
console, until Esc. The heartbeat `self.echo(...)` in `Run._run_steps` blocked, so the loop stopped
polling: the judge finished its report at 11:38, but blindjury collected it only at 15:59, when Esc
was pressed. `run.lock` was not touched for four hours and the judge was recorded at 287 minutes
instead of 27.

Fix: at start, on Windows, turn QuickEdit off for the console blindjury runs in:

```python
kernel32 = ctypes.windll.kernel32
handle = kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
mode = ctypes.c_uint32()
if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
    kernel32.SetConsoleMode(handle, (mode.value & ~0x0040) | 0x0080)  # QUICK_EDIT off, EXTENDED_FLAGS on
```

Selecting with the mouse stops working in that window; the window menu (Edit > Mark) still does.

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

## Temporary folders left in %TEMP%

`remove_tree` gives up silently on files it cannot delete, and the step only gets the warning
"temporary folder not fully deleted". After two runs, seven `bj-*` folders were left in `%TEMP%`
(one of 7.8 MB). On 2026-12-18 the one left was the Gemini (`agy`) reviewer's: probably a process
it started was still holding a file. Ideas: retry the deletion for a few seconds; on the next `run` or `resume`,
delete the folders of earlier steps of the same run whose step is `done`.

## A machine-readable list of the verified issues

A program that acts on the judge's verdict (for example one that turns it into tasks and checks
that no issue gets lost) needs the list of verified issues with ID, severity and place. Today that
works only with custom judge instructions, which end the report with lines like
`ISSUE | <ID> | <P0..P3> | <repository>`. Idea: the default judge prompt asks for that index, and
blindjury writes it also as `issues.json` next to `FINAL.md`, or warns when the index is missing.
