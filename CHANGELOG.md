# Changelog

## 0.2.0 - 2026-12-19

- The heartbeat says what each agent did last and how many actions it took, for `claude` and `codex`:
  `still working: judge (12m 2s) - writes BLINDJURY_REPORT.md, 63 actions`.
- `blindjury watch RUN [STEP]` follows one agent live, one line per action.
- The default judge instructions end the verdict with an issue index (`ISSUE | ID | P0-P3 | where`), which
  blindjury also writes as `issues.json`. A missing index is reported when the instructions ask for one.
  `blindjury judge` keeps the previous index as `issues-N.json`, next to `FINAL-N.md`.
- Windows: a click in the console no longer freezes the run. QuickEdit is off while blindjury works, and
  comes back at the end.
- Temporary folders that a leftover process keeps locked are deleted again for a few seconds, then at the
  end of the run and at every `resume`, instead of being left in the temporary folder.
- macOS: an agent that ends just as its timeout stops it no longer stops the run with `PermissionError`.

## 0.1.1 - 2026-12-16

- Antigravity never draws on purchased AI credits: a spent quota stops the agent, and the run can be resumed.

## 0.1.0 - 2026-12-16

First version: two or more blind reviewers in parallel, an optional judge with editable instructions,
interactive menu, resume after interruptions and usage limits, custom CLIs.
