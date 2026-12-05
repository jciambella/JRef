"""Run a command in GitHub Actions; if it fails, repeat the end of its output as an error annotation.

    python packaging/ci_run.py python -m pytest -q

The annotation shows on the run's summary page and in the check-run API, without opening the full log.
"""

from __future__ import annotations

import subprocess
import sys
from collections import deque

TAIL_LINES = 60


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    tail: deque[str] = deque(maxlen=TAIL_LINES)
    seen: list[str] = []  # pytest's short summary ("FAILED tests/...") may be longer than the tail
    with subprocess.Popen(
        argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace"
    ) as proc:
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stdout.write(line)
            tail.append(line.rstrip("\r\n"))
            if line.startswith(("FAILED ", "ERROR ")):
                seen.append(line.rstrip("\r\n"))
    if proc.returncode:
        failed = [line for line in seen if line.startswith(("FAILED ", "ERROR "))]
        lines = [*failed, "", *tail] if failed else list(tail)
        text = "\n".join(lines).replace("%", "%25").replace("\r", "").replace("\n", "%0A")
        print(f"::error title={' '.join(argv[:3])} failed ({proc.returncode})::{text}", flush=True)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
