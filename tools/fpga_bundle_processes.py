# Licensed under the Apache-2.0 license
"""Owned-process lifecycle and bounded UART/USB waits for FPGA test tools."""

from pathlib import Path
import subprocess
import time


def stop_owned(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def wait_for_line(log: Path, marker: str, console: subprocess.Popen[bytes], timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if marker in log.read_text(encoding="utf-8", errors="replace"):
            return
        if console.poll() is not None:
            raise RuntimeError(f"UART console exited with {console.returncode}; see {log}")
        time.sleep(0.1)
    raise TimeoutError(f"Timed out waiting for {marker!r}; see {log}")


def wait_for_process(process: subprocess.Popen[bytes], console: subprocess.Popen[bytes], timeout: float) -> int:
    deadline = time.monotonic() + timeout
    status = process.poll()
    while status is None:
        if console.poll() is not None:
            raise RuntimeError("UART console exited during USB operation")
        if time.monotonic() >= deadline:
            raise TimeoutError(f"USB operation exceeded {timeout}s")
        time.sleep(0.1)
        status = process.poll()
    return status
