#!/usr/bin/python3
# ******************************************************************************
# Copyright (c) iSoftStone Technologies Co., Ltd. 2023-2024. All rights reserved.
# licensed under the Mulan PSL v2.
# You can use this software according to the terms and conditions of the Mulan PSL v2.
# You may obtain a copy of Mulan PSL v2 at:
#     http://license.coscl.org.cn/MulanPSL2
# THIS SOFTWARE IS PROVIDED ON AN 'AS IS' BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FIT FOR A PARTICULAR
# PURPOSE.
# See the Mulan PSL v2 for more details.
# ******************************************************************************/
"""IPMI 子进程边界与结果分类。"""

import os
import subprocess
import unittest
from unittest.mock import call, patch

from cobbled.power_manager.ipmi import IpmiClient, parse_bmc_power_mode


class TestIpmi(unittest.TestCase):
    def setUp(self):
        self.client = IpmiClient()
        self.auth = ("192.0.2.1", "operator", "private-password")
        patcher = patch("cobbled.power_manager.ipmi.subprocess.Popen")
        self.spawn = patcher.start()
        self.addCleanup(patcher.stop)
        self.proc = self.spawn.return_value
        self.proc.communicate.return_value = ("Chassis Power is ON\n", "private-output")
        self.proc.returncode = 0

    def test_parse_mode(self):
        for raw in (True, 0, [], None, "", "enabled"):
            self.assertEqual(parse_bmc_power_mode(raw), ("off", False))
        for mode in ("off", "query", "control"):
            self.assertEqual(parse_bmc_power_mode(" " + mode.upper()), (mode, True))

    def test_commands_and_password_isolation(self):
        with patch.dict(os.environ, IPMI_PASSWORD="parent"):
            self.client.query_status(*self.auth)
            for cmd in ("on", "soft", "off", "reset"):
                result = self.client.control(*self.auth, "power_" + cmd)
                self.assertEqual(result.result, "accepted")
            self.assertEqual(os.environ["IPMI_PASSWORD"], "parent")
        self.assertEqual(self.spawn.call_count, 5)
        for invocation, cmd in zip(self.spawn.call_args_list, ("status", "on", "soft", "off", "reset")):
            self.assertEqual(invocation.args[0], [
                "ipmitool", "-I", "lanplus", "-H", self.auth[0], "-U", self.auth[1], "-E",
                "-R", "2" if cmd == "status" else "1", "-N", "2", "power", cmd])
            options = invocation.kwargs
            self.assertFalse(options["shell"])
            self.assertEqual(options["stdin"], subprocess.DEVNULL)
            self.assertIsNot(options["env"], os.environ)
            self.assertEqual(options["env"]["IPMI_PASSWORD"], self.auth[2])
        self.assertEqual(self.proc.communicate.call_args_list, [call(timeout=5.0)] * 5)

    def test_query_results(self):
        for code, output, state, check, reason in [
                (0, "CHASSIS POWER IS on", "on", "passed", None),
                (0, "Chassis Power is Off\n", "off", "passed", None),
                (0, "private-output", "unknown", "unknown", "UNRECOGNIZED_OUTPUT"),
                (1, "Chassis Power is on", "unknown", "failed", "QUERY_FAILED")]:
            self.proc.returncode = code
            self.proc.communicate.return_value = (output, "private-output")
            result = self.client.query_status(*self.auth)
            self.assertEqual((result.ok, result.power_state, result.bmc_check, result.reason_code),
                             (reason is None, state, check, reason))
            self.assertNotIn("private-output", repr(result))

    def test_control_nonzero(self):
        self.proc.returncode = 1
        for error, expected in [("rejected", "CONTROL_REJECTED"), ("connection lost", "CONTROL_UNCERTAIN"),
                                ("timed out after send", "CONTROL_UNCERTAIN")]:
            self.proc.communicate.return_value = ("", error)
            result = self.client.control(*self.auth, "power_reset")
            self.assertEqual(result.reason_code, expected)
            self.assertEqual(result.result, "failed" if error == "rejected" else "unknown")

    def test_os_errors(self):
        for error, query, control in [(FileNotFoundError(), "TOOL_UNAVAILABLE", "TOOL_UNAVAILABLE"),
                                      (OSError(), "QUERY_FAILED", "CONTROL_UNCERTAIN")]:
            self.spawn.side_effect = error
            self.assertEqual(self.client.query_status(*self.auth).reason_code, query)
            self.assertEqual(self.client.control(*self.auth, "power_on").reason_code, control)

    def test_timeout_reaps_without_retry_or_force_off(self):
        for action in (None, "power_soft"):
            self.spawn.reset_mock()
            self.proc.communicate.side_effect = [subprocess.TimeoutExpired("ipmitool", 5), ("", "")]
            if action:
                result = self.client.control(*self.auth, action)
                self.assertEqual((result.result, result.reason_code), ("unknown", "CONTROL_UNCERTAIN"))
            else:
                result = self.client.query_status(*self.auth)
                self.assertEqual((result.bmc_check, result.reason_code), ("failed", "QUERY_FAILED"))
            self.spawn.assert_called_once()
            self.assertEqual(self.proc.method_calls, [call.communicate(timeout=5), call.kill(), call.communicate()])
