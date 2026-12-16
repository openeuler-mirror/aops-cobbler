# ******************************************************************************
# licensed under the Mulan PSL v2.
# You can use this software according to the terms and conditions of the Mulan PSL v2.
# You may obtain a copy of Mulan PSL v2 at:
#     http://license.coscl.org.cn/MulanPSL2
# THIS SOFTWARE IS PROVIDED ON AN 'AS IS' BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FIT FOR A PARTICULAR
# PURPOSE.
# See the Mulan PSL v2 for more details.
# ******************************************************************************/

import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from cobbled.install_manager.timeout import (
    InstallTimeoutPolicy,
    LogProbeResult,
    TimeoutDecision,
    check_install_log_dir,
    evaluate_installation_timeout,
    probe_install_log,
)


class TestInstallationTimeout(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 10, 20, 12)
        self.policy = InstallTimeoutPolicy(1800, enable_log_check=True)
        self.probe = Mock(return_value=LogProbeResult("missing"))

    def evaluate(self, elapsed, *, in_preparation=False):
        return evaluate_installation_timeout(
            reference_started_at=self.start,
            now=self.start + timedelta(seconds=elapsed),
            policy=self.policy,
            in_preparation=in_preparation,
            probe_log=self.probe,
        )

    def test_policy_rejects_invalid_types_and_ranges(self):
        for value in ("false", 0, 1, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                InstallTimeoutPolicy(60, enable_log_check=value)
        for field in ("total_timeout_seconds", "log_startup_timeout_seconds", "log_stall_timeout_seconds"):
            for value in (True, False, 0, -1, 1.5, "60", None):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    InstallTimeoutPolicy(**{"total_timeout_seconds": 60, field: value})

    def test_total_timeout_precedes_startup_grace(self):
        self.policy = InstallTimeoutPolicy(180, enable_log_check=True)
        self.assertEqual(self.evaluate(180), TimeoutDecision(False, elapsed_seconds=180))
        self.assertEqual(self.evaluate(181), TimeoutDecision(True, "total_timeout", 181))
        self.probe.assert_not_called()

    def test_preparation_only_enforces_total_timeout(self):
        self.assertFalse(self.evaluate(1800, in_preparation=True).timed_out)
        self.assertEqual(self.evaluate(1801, in_preparation=True), TimeoutDecision(True, "total_timeout", 1801))
        self.probe.assert_not_called()

    def test_disabled_check_skips_probe(self):
        self.policy = InstallTimeoutPolicy(1800)
        self.assertFalse(self.evaluate(600).timed_out)
        self.assertEqual(self.evaluate(1801).reason, "total_timeout")
        self.probe.assert_not_called()

    def test_clock_rollback_and_startup_grace_skip_probe(self):
        self.assertEqual(self.evaluate(-1), TimeoutDecision(False, elapsed_seconds=-1))
        self.assertFalse(self.evaluate(299).timed_out)
        self.probe.assert_not_called()

    def test_missing_log_at_startup_boundary(self):
        self.assertEqual(self.evaluate(300), TimeoutDecision(True, "log_startup_timeout", 300))
        self.probe.assert_called_once_with()

    def test_missing_callback_and_invalid_results_raise(self):
        self.probe = None
        with self.assertRaises(ValueError):
            self.evaluate(300)
        for status in ("unknown", "ok"):
            self.probe = Mock(return_value=LogProbeResult(status))
            with self.subTest(status=status), self.assertRaises(ValueError):
                self.evaluate(300)

    def test_stale_log_is_not_a_stalled_current_log(self):
        self.probe.return_value = LogProbeResult("ok", self.start - timedelta(seconds=1))
        self.assertEqual(self.evaluate(300), TimeoutDecision(
            True, "log_startup_timeout", 300, stale_log_ignored=True))

    def test_log_at_start_time_counts_and_stall_boundary_is_inclusive(self):
        self.policy = InstallTimeoutPolicy(1800, enable_log_check=True, log_startup_timeout_seconds=60)
        self.probe.return_value = LogProbeResult("ok", self.start)
        self.assertEqual(self.evaluate(120), TimeoutDecision(False, elapsed_seconds=120, idle_seconds=120))
        self.assertEqual(self.evaluate(121), TimeoutDecision(True, "log_stall_timeout", 121, 121))

    def test_future_mtime_does_not_time_out(self):
        self.probe.return_value = LogProbeResult("ok", self.start + timedelta(seconds=301))
        self.assertEqual(self.evaluate(300), TimeoutDecision(False, elapsed_seconds=300, idle_seconds=-1))


class TestInstallLogProbe(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "logs"
        self.root.mkdir()
        self.log = self.root / "node-1.log"

    def assert_probe_error(self, result):
        self.assertEqual(result.status, "error")
        self.assertTrue(result.error_type)
        now = datetime(2026, 10, 20, 12)
        decision = evaluate_installation_timeout(
            reference_started_at=now - timedelta(seconds=300),
            now=now,
            policy=InstallTimeoutPolicy(1800, enable_log_check=True),
            probe_log=lambda: result,
        )
        self.assertEqual(decision, TimeoutDecision(False, elapsed_seconds=300, probe_error=result.error_type))

    def test_missing_or_non_directory_root(self):
        self.assert_probe_error(check_install_log_dir(self.log))
        self.log.touch()
        self.assert_probe_error(check_install_log_dir(self.log))

    def test_non_path_root_returns_directory_error(self):
        for value in (None, 123):
            with self.subTest(value=value):
                result = check_install_log_dir(value)
                self.assert_probe_error(result)
                self.assertEqual(result.error_type, "directory.TypeError")
                self.assertTrue(result.is_directory_error)

    def test_root_requires_read_and_search_access(self):
        with patch("os.access", return_value=False) as access:
            self.assert_probe_error(check_install_log_dir(self.root))
        access.assert_called_once_with(self.root, os.R_OK | os.X_OK)

    def test_symlinked_directory_and_regular_log(self):
        link = self.root.parent / "link"
        link.symlink_to(self.root, target_is_directory=True)
        self.assertIsNone(check_install_log_dir(link))
        self.log.touch()
        result = probe_install_log(link, "node", "1")
        self.assertEqual(result, LogProbeResult("ok", datetime.fromtimestamp(self.log.stat().st_mtime)))

    def test_missing_child_rechecks_directory(self):
        self.assertEqual(probe_install_log(self.root, "node", "1"), LogProbeResult("missing"))
        self.root.rmdir()
        result = probe_install_log(self.root, "node", "1")
        self.assert_probe_error(result)
        self.assertTrue(result.is_directory_error)

    def test_child_symlink_is_not_followed(self):
        target = self.root / "real.log"
        target.touch()
        self.log.symlink_to(target)
        self.assert_probe_error(probe_install_log(self.root, "node", "1"))

    def test_child_directory_is_rejected(self):
        self.log.mkdir()
        self.assert_probe_error(probe_install_log(self.root, "node", "1"))

    def test_child_stat_error_is_not_missing(self):
        for error in (PermissionError, NotADirectoryError, OSError):
            with self.subTest(error=error), patch("os.stat", side_effect=error) as stat_file:
                result = probe_install_log(self.root, "node", "1")
                stat_file.assert_called_once_with(str(self.log), follow_symlinks=False)
                self.assert_probe_error(result)
                self.assertFalse(result.is_directory_error)
