#!/usr/bin/env python3
"""Launch the FIELDLINK web bridge without opening a console window on Windows."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser(description="Start FIELDLINK in the background")
    parser.add_argument("--device", default="192.168.50.10")
    parser.add_argument("--http-port", type=int, default=8000)
    parser.add_argument("--modbus-port", type=int, default=8081)
    parser.add_argument("--unit", type=int, default=1)
    parser.add_argument("--poll-ms", type=int, default=2000, choices=(500, 1000, 2000, 5000, 10000))
    args = parser.parse_args()
    command = [
        sys.executable, str(ROOT / "tools" / "web_bridge.py"),
        "--bind", "127.0.0.1", "--http-port", str(args.http_port),
        "--device", args.device, "--modbus-port", str(args.modbus_port),
        "--unit", str(args.unit), "--poll-ms", str(args.poll_ms),
    ]
    log_dir = Path(tempfile.gettempdir())
    stdout = (log_dir / "fieldlink-webbridge.stdout.log").open("ab")
    stderr = (log_dir / "fieldlink-webbridge.stderr.log").open("ab")
    options = {"cwd": str(ROOT), "stdin": subprocess.DEVNULL, "stdout": stdout, "stderr": stderr}
    if os.name == "nt":
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0
        options["startupinfo"] = startup
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    process = subprocess.Popen(command, **options)
    stdout.close()
    stderr.close()
    print(f"FIELDLINK 后台进程已启动：PID {process.pid} · http://127.0.0.1:{args.http_port}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
