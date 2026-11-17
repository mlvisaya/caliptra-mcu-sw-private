#!/usr/bin/env python3
# Licensed under the Apache-2.0 license
"""Own one UART console and two concurrent CST1 host processes on dual-MCU HTG."""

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
    parser.add_argument("--duration", type=int, default=30)
    parser.add_argument("--iterations", type=int, default=2)
    parser.add_argument("--sizes", default="1,63,64,65,511,512,513,4096")
    parser.add_argument("--queue-depth", type=int, default=8)
    parser.add_argument("--no-restart", action="store_true",
                        help="Monitor the already-running ROMs without asserting subsystem reset")
    parser.add_argument("--tests", default="control,bulk,loopback,halt,alternate,duplex,soak,"
                        "chapter9,queued_bulk,queued_control,cancel")
    args = parser.parse_args()
    if args.duration < 1 or args.iterations < 1 or not 2 <= args.queue_depth <= 64:
        parser.error("duration/iterations must be positive; queue depth must be 2..64")
    directory = args.console_dir.resolve()
    console_script = directory / "htg940_console_updated.py"
    if not console_script.is_file():
        parser.error(f"Missing console: {console_script}")
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    uart = Path(str(args.log_prefix) + ".uart.log")
    uart.parent.mkdir(parents=True, exist_ok=True)
    console = None
    children = []
    outputs = []
    try:
        with uart.open("xb") as uart_output:
            console_args = [sys.executable, "-u", str(console_script), "--port", args.port]
            if not args.no_restart:
                console_args.append("--restart-local")
            console = subprocess.Popen(
                [*console_args, "monitor"], cwd=directory, env=env,
                stdout=uart_output, stderr=subprocess.STDOUT,
            )
            wait_for_line(uart, "[HOST] Monitoring MCU/Caliptra logs.", console, 90)
            for index in (0, 1):
                host = Path(f"{args.log_prefix}.mcu{index}.host.log")
                report = Path(f"{args.log_prefix}.mcu{index}.results.json")
                if report.exists():
                    raise RuntimeError(f"Report exists: {report}")
                output = host.open("xb")
                outputs.append(output)
                child = subprocess.Popen(
                    [sys.executable, "-u", str(Path(__file__).with_name("usb_stress.py")),
                     "--product-id", hex(7 + index), "--duration", str(args.duration),
                     "--iterations", str(args.iterations), "--sizes", args.sizes,
                     "--tests", args.tests, "--queue-depth", str(args.queue_depth),
                     "--discovery-timeout", "60",
                     "--report", str(report)], cwd=directory, env=env,
                    stdout=output, stderr=subprocess.STDOUT,
                )
                children.append((child, host, report))
            for index, (child, host, report) in enumerate(children):
                status = wait_for_process(child, console, args.duration + 180)
                print(f"MCU{index} host output:\n{host.read_text(encoding='utf-8', errors='replace')}",
                      flush=True)
                if status:
                    raise RuntimeError(f"MCU{index} host failed with {status}; target not reset/retried")
                result = json.loads(report.read_text())
                if (result.get("overall") != "PASS" or not result.get("tests")
                        or any(case.get("status") != "PASS" for case in result["tests"])):
                    raise RuntimeError(f"MCU{index} did not produce all passing test results")
            print("HTG_DUAL_USB_STRESS_PASS", flush=True)
        return 0
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f"HTG_DUAL_USB_STRESS_FAILED: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        for child, _, _ in children:
            stop_owned(child)
        if console is not None:
            stop_owned(console)
        for output in outputs:
            output.close()


if __name__ == "__main__":
    raise SystemExit(main())
