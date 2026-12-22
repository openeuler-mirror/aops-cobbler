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
"""安装流程使用的 IPMI adapter。"""

from cobbled.log.log import LOGGER
from cobbled.util.aes_util import AesUtil
from cobbled.util.validate_util import HostChecker, run_ipmitool


class IPMIPower:
    @staticmethod
    def _password(host):
        try:
            password = AesUtil.decrypt_stored(host.get("bmc_passwd"))
        except Exception as error:
            LOGGER.error(
                "Stored BMC password cannot be decrypted for %s: %s",
                host.get("bmc_ip"), error)
            return None
        return password

    def check_connection(self, host):
        return HostChecker.bmc_connection_error(host)

    def start(self, host):
        """Configure PXE boot, then reset; return the first nonzero exit code."""
        password = self._password(host)
        if password is None:
            return 1
        return run_ipmitool(
            host.get("bmc_ip"), host.get("bmc_user_name"), password,
            "chassis", "bootdev", "pxe") or run_ipmitool(
                host.get("bmc_ip"), host.get("bmc_user_name"), password,
                "power", "reset")

    def set_boot_disk(self, host, *, timeout=None):
        """Configure next boot device back to local disk."""
        password = self._password(host)
        if password is None:
            return 1
        options = {} if timeout is None else {"timeout": timeout}
        return run_ipmitool(
            host.get("bmc_ip"), host.get("bmc_user_name"), password,
            "chassis", "bootdev", "disk", **options)

    def power_off(self, host, *, timeout=None):
        """Configure bootdev to disk, then power off; return the first nonzero exit code."""
        password = self._password(host)
        if password is None:
            return 1
        options = {} if timeout is None else {"timeout": timeout}
        return run_ipmitool(
            host.get("bmc_ip"), host.get("bmc_user_name"), password,
            "chassis", "bootdev", "disk", **options) or run_ipmitool(
                host.get("bmc_ip"), host.get("bmc_user_name"), password,
                "power", "off", **options)
