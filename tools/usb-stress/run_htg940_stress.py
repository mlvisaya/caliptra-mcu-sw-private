#!/usr/bin/env python3
# Licensed under the Apache-2.0 license
"""Run the Python stress CLI with one owned HTG UART console."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.fpga_bundle_processes import stop_owned, wait_for_line, wait_for_process


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--console-dir", type=Path, required=True)
    parser.add_argument("--log-prefix", type=Path, required=True)
    parser.add_argument("--port", default="COM8")
    parser.add_argument("--duration", type=float, default=10)
    parser.add_argument("--iterations", type=int, default=4)
    parser.add_argument("--sizes", default="1,63,64,65,511,512,513,4096,65536")
    parser.add_argument("--tests", default="control,bulk,loopback,halt,alternate,duplex,soak")
    parser.add_argument("--queue-depth", type=int, default=8)
    args = parser.parse_args()
    directory = args.console_dir.resolve()
    console_script = directory / "htg940_console_updated.py"
    if not console_script.is_file():
        parser.error(f"Console does not exist: {console_script}")
    if args.duration <= 0 or args.iterations < 1 or not 2 <= args.queue_depth <= 64:
        parser.error("duration/iterations must be positive and queue depth must be 2..64")
    uart = Path(str(args.log_prefix) + ".uart.log")
    host = Path(str(args.log_prefix) + ".host.log")
    report = Path(str(args.log_prefix) + ".results.json")
    uart.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    try:
        with uart.open("xb") as uart_out, host.open("xb") as host_out:
            console = subprocess.Popen(
                [sys.executable, "-u", str(console_script), "--port", args.port,
                 "--restart-local", "monitor"],
                cwd=directory, env=env, stdout=uart_out, stderr=subprocess.STDOUT,
            )
            tester = None
            try:
                wait_for_line(uart, "[HOST] Monitoring MCU/Caliptra logs.", console, 90)
                tester = subprocess.Popen(
                    [sys.executable, "-u", str(Path(__file__).with_name("usb_stress.py")),
                     "--duration", str(args.duration), "--iterations", str(args.iterations),
                     "--sizes", args.sizes, "--tests", args.tests,
                     "--queue-depth", str(args.queue_depth), "--report", str(report)],
                    cwd=directory, env=env, stdout=host_out, stderr=subprocess.STDOUT,
                )
                status = wait_for_process(tester, console, args.duration + 180)
                print(host.read_text(encoding="utf-8", errors="replace"), flush=True)
                if status != 0:
                    print(f"HTG USB stress failed with {status}; logs retained.", file=sys.stderr)
                    return status if status > 0 else 1
                result = json.loads(report.read_text())
                if result.get("overall") != "PASS" or not result.get("tests"):
                    raise RuntimeError("Stress CLI did not produce a nonempty passing report")
                print(f"HTG_USB_STRESS_PASS: {report}", flush=True)
                return 0
            finally:
                if tester is not None:
                    stop_owned(tester)
                stop_owned(console)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f"HTG_USB_STRESS_FAILED: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
