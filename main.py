from __future__ import annotations

import os
import sys
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def _maybe_reexec_in_venv() -> None:
    if getattr(sys, "frozen", False):
        return
    venv_python = ROOT_DIR / ".venv" / "Scripts" / "python.exe"
    if not venv_python.exists():
        return
    current = Path(sys.executable).resolve()
    if current == venv_python.resolve():
        return
    os.execv(str(venv_python), [str(venv_python), str(ROOT_DIR / "main.py"), *sys.argv[1:]])


_maybe_reexec_in_venv()

from app.bootstrap import run


def main() -> int:
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
