"""IPMI adapter contracts can be exercised without a Flask context."""

import unittest
from unittest.mock import call, patch

from cobbled.conf.constant import HostCons
from cobbled.install_manager import power
from cobbled.util import validate_util
from cobbled.util.aes_util import AesDecryptionError


class TestIPMIPower(unittest.TestCase):
    def setUp(self):
        self.host = {"bmc_ip": "192.0.2.1", "bmc_user_name": "test", "bmc_passwd": "encrypted"}
        self.power = power.IPMIPower()

    def test_cancel_timeout_applies_to_each_command(self):
        with patch.object(power.AesUtil, "decrypt_stored", return_value="password"), patch.object(
                validate_util.subprocess, "run") as run:
            run.return_value.returncode = 0
            self.power.set_boot_disk(self.host, timeout=15)
            self.power.power_off(self.host, timeout=15)
            self.power.start(self.host)
            self.assertEqual([item.kwargs["timeout"] for item in run.call_args_list], [15, 15, 15, 30, 30])

    def test_connection_failure_returns_plain_message(self):
        with patch.object(validate_util.configuration, "host", {"CHECK_BMC_CONNECTION": 1}), \
                patch.object(power.AesUtil, "decrypt_stored", return_value="password"), \
                patch.object(validate_util, "run_ipmitool", return_value=1) as command:
            self.assertEqual(self.power.check_connection(self.host), HostCons.CHECK_BMC_CONNECTION_TIPS)
        command.assert_called_once_with("192.0.2.1", "test", "password", "power", "status")

    def test_disabled_connection_check_does_not_decrypt_or_execute(self):
        with patch.object(validate_util.configuration, "host", {"CHECK_BMC_CONNECTION": 0}), \
                patch.object(power.AesUtil, "decrypt_stored") as decrypt, \
                patch.object(validate_util, "run_ipmitool") as command:
            self.assertIsNone(self.power.check_connection(self.host))
        decrypt.assert_not_called()
        command.assert_not_called()

    def test_validate_util_reports_decryption_failure_with_new_constant(self):
        """Confirm validate_util itself returns the constant added in this change."""
        with patch.object(validate_util.configuration, "host", {"CHECK_BMC_CONNECTION": 1}), \
                patch.object(validate_util.AesUtil, "decrypt_stored",
                             side_effect=AesDecryptionError("rotated")), \
                self.assertLogs("cobbled.log.log", level="ERROR"):
            self.assertEqual(
                validate_util.HostChecker.bmc_connection_error(self.host),
                HostCons.CHECK_BMC_PASSWD_DECRYPT_TIPS)

    def test_decryption_failure_skips_ipmitool_and_returns_failure(self):
        """Any decryption failure blocks IPMI instead of sending a password."""
        for error in (AesDecryptionError("rotated"), RuntimeError("backend")):
            with self.subTest(error=type(error).__name__), \
                    patch.object(
                        validate_util.configuration, "host",
                        {"CHECK_BMC_CONNECTION": 1}), \
                    patch.object(power.AesUtil, "decrypt_stored",
                                 side_effect=error), \
                    patch.object(power, "run_ipmitool") as power_command, \
                    patch.object(validate_util, "run_ipmitool") as validation_command, \
                    self.assertLogs("cobbled.log.log", level="ERROR"):
                self.assertEqual(
                    self.power.check_connection(self.host),
                    HostCons.CHECK_BMC_PASSWD_DECRYPT_TIPS)
                for method in (self.power.start, self.power.set_boot_disk,
                               self.power.power_off):
                    with self.subTest(method=method.__name__):
                        self.assertEqual(method(self.host), 1)
            power_command.assert_not_called()
            validation_command.assert_not_called()

    def test_empty_password_still_reaches_ipmitool(self):
        """An empty stored password keeps the previous ipmitool behavior."""
        with patch.object(
                validate_util.configuration, "host", {"CHECK_BMC_CONNECTION": 1}), \
                patch.object(power.AesUtil, "decrypt_stored", return_value=""), \
                patch.object(power, "run_ipmitool", return_value=0) as power_command, \
                patch.object(validate_util, "run_ipmitool", return_value=1) as validation_command:
            self.assertEqual(
                self.power.check_connection(self.host),
                HostCons.CHECK_BMC_CONNECTION_TIPS)
            self.assertEqual(self.power.start(self.host), 0)
        validation_command.assert_called_once_with(
            "192.0.2.1", "test", "", "power", "status")
        self.assertEqual(power_command.call_args_list[0].args[2], "")

    def test_start_preserves_command_order_and_stops_after_bootdev_failure(self):
        for codes, expected in (([0, 0], 0), ([1], 1), ([0, 1], 1)):
            with self.subTest(codes=codes), \
                    patch.object(power.AesUtil, "decrypt_stored", return_value="password"), \
                    patch.object(power, "run_ipmitool", side_effect=codes) as command:
                self.assertEqual(self.power.start(self.host), expected)
                calls = [call("192.0.2.1", "test", "password", "chassis", "bootdev", "pxe")]
                if len(codes) == 2:
                    calls.append(call("192.0.2.1", "test", "password", "power", "reset"))
                self.assertEqual(command.call_args_list, calls)

    def test_set_boot_disk_invokes_bootdev_disk(self):
        for code in (0, 1):
            with self.subTest(code=code), \
                    patch.object(power.AesUtil, "decrypt_stored", return_value="password"), \
                    patch.object(power, "run_ipmitool", return_value=code) as command:
                self.assertEqual(self.power.set_boot_disk(self.host), code)
                command.assert_called_once_with(
                    "192.0.2.1", "test", "password", "chassis", "bootdev", "disk")

    def test_power_off_preserves_command_order_and_stops_after_bootdev_failure(self):
        for codes, expected in (([0, 0], 0), ([1], 1), ([0, 1], 1)):
            with self.subTest(codes=codes), \
                    patch.object(power.AesUtil, "decrypt_stored", return_value="password"), \
                    patch.object(power, "run_ipmitool", side_effect=codes) as command:
                self.assertEqual(self.power.power_off(self.host), expected)
                calls = [call("192.0.2.1", "test", "password", "chassis", "bootdev", "disk")]
                if len(codes) == 2:
                    calls.append(call("192.0.2.1", "test", "password", "power", "off"))
                self.assertEqual(command.call_args_list, calls)


if __name__ == "__main__":
    unittest.main()
