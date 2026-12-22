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
"""固定的 IPMI 电源命令与无敏感信息的结果。"""

import os
import subprocess
from dataclasses import dataclass
from typing import Optional

from cobbled.conf.constant import PowerCons


_COMMANDS = {
    "power_on": ("power", "on"),
    "power_soft": ("power", "soft"),
    "power_off": ("power", "off"),
    "power_reset": ("power", "reset"),
}


def parse_bmc_power_mode(raw_value):
    if isinstance(raw_value, str):
        mode = raw_value.strip().lower()
        if mode in PowerCons.VALID_MODES:
            return mode, True
    return "off", False


@dataclass(frozen=True)
class IpmiQueryOutcome:
    ok: bool
    power_state: str
    bmc_check: str
    reason_code: Optional[str] = None
    reason: Optional[str] = None


@dataclass(frozen=True)
class IpmiControlOutcome:
    result: str
    reason_code: Optional[str] = None
    reason: Optional[str] = None


class IpmiClient:
    @staticmethod
    def _run(ip, user, password, retries, command, timeout):
        args = ["ipmitool", "-I", "lanplus", "-H", ip, "-U", user, "-E",
                "-R", retries, "-N", "2", *command]
        proc = subprocess.Popen(
            args, shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=dict(os.environ, IPMI_PASSWORD=password),
            text=True, errors="replace")
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        return proc.returncode, stdout.strip().lower(), stderr.lower()

    def query_status(self, bmc_ip, bmc_user_name, password, *, timeout=PowerCons.SINGLE_CALL_TIMEOUT):
        try:
            code, output, _ = self._run(bmc_ip, bmc_user_name, password, "2", ("power", "status"), timeout)
        except FileNotFoundError:
            return IpmiQueryOutcome(False, "unknown", "unknown", "TOOL_UNAVAILABLE", "未安装 ipmitool")
        except (OSError, subprocess.TimeoutExpired):
            code = 1
        if code:
            return IpmiQueryOutcome(False, "unknown", "failed", "QUERY_FAILED", "电源状态查询失败")
        for state in ("on", "off"):
            if output == "chassis power is " + state:
                return IpmiQueryOutcome(True, state, "passed")
        return IpmiQueryOutcome(False, "unknown", "unknown", "UNRECOGNIZED_OUTPUT", "无法识别电源状态")

    def control(self, bmc_ip, bmc_user_name, password, action, *, timeout=PowerCons.SINGLE_CALL_TIMEOUT):
        uncertain = IpmiControlOutcome("unknown", "CONTROL_UNCERTAIN", "无法确认电源命令是否生效")
        try:
            code, _, error = self._run(bmc_ip, bmc_user_name, password, "1", _COMMANDS[action], timeout)
        except FileNotFoundError:
            return IpmiControlOutcome("failed", "TOOL_UNAVAILABLE", "未安装 ipmitool")
        except (OSError, subprocess.TimeoutExpired):
            return uncertain
        if not code:
            return IpmiControlOutcome("accepted")
        if any(message in error for message in ("connection lost", "timed out after send", "no response from bmc")):
            return uncertain
        return IpmiControlOutcome("failed", "CONTROL_REJECTED", "电源命令执行失败")
