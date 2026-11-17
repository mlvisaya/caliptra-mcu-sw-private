# Licensed under the Apache-2.0 license

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_htg940_dual_stress as runner


class DualRunnerTests(unittest.TestCase):
    def run_case(self, failed=False, no_restart=False):
        processes = []
        commands = []
        waited = []
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "htg940_console_updated.py").write_text("# fixture\n")

            def start(command, **kwargs):
                process = Mock()
                processes.append(process)
                commands.append(command)
                if "--report" in command:
                    report = Path(command[command.index("--report") + 1])
                    outcome = "FAIL" if failed and len(processes) == 3 else "PASS"
                    report.write_text(json.dumps({
                        "overall": outcome, "tests": [{"name": "soak", "status": outcome}]}))
                    kwargs["stdout"].write(b"fixture host output\n")
                    kwargs["stdout"].flush()
                return process

            def wait(process, console, timeout):
                self.assertEqual(len(processes), 3, "Both testers must be started before waiting")
                self.assertIs(console, processes[0])
                waited.append(process)
                return 0

            arguments = ["runner", "--console-dir", directory, "--log-prefix", str(root / "test")]
            if no_restart:
                arguments.append("--no-restart")
            with patch.object(sys, "argv", arguments), patch.object(
                    runner.subprocess, "Popen", side_effect=start), patch.object(
                    runner, "wait_for_line"), patch.object(
                    runner, "wait_for_process", side_effect=wait), patch.object(
                    runner, "stop_owned") as stop, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                result = runner.main()
            self.assertEqual(result, int(failed))
            self.assertEqual(len(waited), 2)
            self.assertEqual({call.args[0] for call in stop.call_args_list}, set(processes))
            self.assertEqual("--restart-local" in commands[0], not no_restart)
            ids = [command[command.index("--product-id") + 1] for command in commands[1:]]
            self.assertEqual(ids, ["0x7", "0x8"])

    def test_launches_both_hosts_and_requires_both_reports(self):
        self.run_case()

    def test_failed_second_report_is_not_success(self):
        self.run_case(failed=True)

    def test_existing_roms_can_be_monitored_without_reset(self):
        self.run_case(no_restart=True)


if __name__ == "__main__":
    unittest.main()
