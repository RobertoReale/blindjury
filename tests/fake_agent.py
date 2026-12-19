"""A stand-in for an AI CLI. What it does is decided by its first argument."""

import json
import subprocess
import sys
import time
from pathlib import Path

REPORT = Path("BLINDJURY_REPORT.md")
END = "<!-- blindjury: end of report -->"

behaviour = sys.argv[1]
prompt = sys.stdin.buffer.read().decode("utf-8")

if behaviour == "reply":
    print("answer: perché → ok")
elif behaviour == "report":
    REPORT.write_text(f"finding from a file\n{END}\n", encoding="utf-8")
    print("ready")
elif behaviour == "look":
    # Report what is visible from here, for the isolation tests.
    print(json.dumps({"files": sorted(p.as_posix() for p in Path().rglob("*") if p.is_file()), "prompt": prompt}))
elif behaviour == "vandal":
    for path in Path().rglob("*.txt"):
        path.write_text("destroyed", encoding="utf-8")
    print("done")
elif behaviour == "flaky":
    # Fails half way the first time, then continues its own report.
    if REPORT.exists():
        REPORT.write_text(REPORT.read_text(encoding="utf-8") + f"second half\n{END}\n", encoding="utf-8")
        print("ready")
    else:
        REPORT.write_text("first half\n", encoding="utf-8")
        print("You've hit your usage limit", file=sys.stderr)
        sys.exit(1)
elif behaviour == "hang":
    # A child process that must die too: it would write the file named in the second argument.
    code = f"import time, pathlib; time.sleep(6); pathlib.Path({sys.argv[2]!r}).write_text('alive')"
    subprocess.Popen([sys.executable, "-c", code])
    time.sleep(60)
elif behaviour == "claude":
    print(json.dumps({"type": "system"}))
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "from claude"}))
elif behaviour == "claude-work":
    # Says what it does as it goes, like Claude Code with --output-format stream-json.
    target = str(Path("data.txt").resolve())
    print(json.dumps({"type": "system", "subtype": "init", "cwd": str(Path.cwd()), "model": "fake"}), flush=True)
    tool = {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": target}}
    print(json.dumps({"type": "assistant", "message": {"content": [tool]}}), flush=True)
    time.sleep(float(sys.argv[2]) if len(sys.argv) > 2 else 0)
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "from claude"}))
elif behaviour == "issues":
    print("Verdict.\n\n## Issue index\n\nISSUE | APP-1 | P1 | `app.py`\n- ISSUE | APP-2 | P3 | docs\nISSUE | APP-1 | P2 | x")
