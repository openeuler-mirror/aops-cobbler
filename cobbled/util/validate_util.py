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
"""
Time:
Author:
Description: Validate Util
"""


import ipaddress
import os
import re
import subprocess
import uuid

from cobbled.conf import configuration
from cobbled.conf.constant import ISOCons, KsCons, HostCons, ScriptCons, InstallCons

from cobbled.util.aes_util import AesUtil
from cobbled.log.log import LOGGER
from cobbled.util.response_util import ResUtil


IPMITOOL_TIMEOUT = 30
MAX_INSTALL_RPM_LENGTH = 256
MAX_INSTALL_RPM_PACKAGES = 10
_RPM_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")


def parse_install_rpms(install_rpm):
    """Return normalized package names, or None for an invalid request."""
    if install_rpm is None or install_rpm == "":
        return ()
    if not isinstance(install_rpm, str) or len(install_rpm) > MAX_INSTALL_RPM_LENGTH:
        return None
    names = tuple(name.strip() for name in install_rpm.split(",") if name.strip())
    if len(names) > MAX_INSTALL_RPM_PACKAGES or any(not _RPM_NAME.fullmatch(name) for name in names):
        return None
    return names


def run_ipmitool(bmc_ip, bmc_user_name, bmc_passwd, *command, timeout=IPMITOOL_TIMEOUT):
    """Run ipmitool without passing untrusted BMC values through a shell."""
    try:
        result = subprocess.run([
            "ipmitool", "-H", bmc_ip, "-I", "lanplus",
            "-U", bmc_user_name, "-P", bmc_passwd,
            *command
        ], timeout=timeout)
    except subprocess.TimeoutExpired:
        return 1
    except OSError:
        return 1
    return result.returncode


_HOSTNAME_LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_MAC_ADDRESS = re.compile(r"^(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$")
_HOST_ID = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-'
                      r'[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')


def _is_valid_hostname(value):
    """Validate a hostname using the same rules as the raw_host column."""
    if not isinstance(value, str) or not value or len(value) > 63:
        return False
    return all(_HOSTNAME_LABEL.fullmatch(label) for label in value.split("."))


def _is_valid_ipv4(value):
    """Validate a plain dotted-quad IPv4 address without CIDR notation."""
    if not isinstance(value, str):
        return False
    try:
        ipaddress.IPv4Address(value)
    except ValueError:
        return False
    return True


def _is_valid_mac(value):
    """Validate a colon- or hyphen-separated 48-bit MAC address."""
    return isinstance(value, str) and _MAC_ADDRESS.fullmatch(value) is not None


def is_empty_query_filter(value):
    return value is None or value == "" or value == []


class ISOChecker:

    @staticmethod
    def check_iso_name(iso_name):
        # iso_name不能为空，且必须满足26个大小写字母、数字、下划线、中划线
        pattern = re.compile('^[A-Za-z0-9_-]+$')
        if not isinstance(iso_name, str) or not pattern.fullmatch(iso_name) or len(iso_name) > 128:
            return ResUtil.failed(ISOCons.CHECK_ISO_NAME_TIPS)
        arch_list = {"-x86", "_x86", "-aarch64", "_aarch64"}
        for arch in arch_list:
            if arch in iso_name:
                return ResUtil.failed(ISOCons.CHECK_ISO_NAME_TIPS)

    @staticmethod
    def check_iso_arch(arch):
        # 从配置文件里获取镜像架构的值，取值为x86_64、aarch64
        arch_list = configuration.iso.get("ARCH").split(",")
        if not arch or arch not in arch_list:
            return ResUtil.failed(ISOCons.CHECK_ISO_ARCH_TIPS)

    @staticmethod
    def check_iso_suffix(file_name):
        # 校验上传文件后缀是否是.iso文件
        base, ext = os.path.splitext(file_name)
        if ext != '.iso':
            return ResUtil.failed(ISOCons.CHECK_ISO_SUFFIX_TIPS)


class KsChecker:

    @staticmethod
    def check_ks_name(ks_name):
        # ks_name不能为空，且必须满足26个大小写字母、数字、下划线、中划线
        pattern = re.compile('^[A-Za-z0-9_-]+$')
        if not isinstance(ks_name, str) or not pattern.fullmatch(ks_name) or len(ks_name) > 128:
            return ResUtil.failed(KsCons.CHECK_KS_NAME_TIPS)

    @staticmethod
    def check_ks_content(ks_content):
        if not isinstance(ks_content, str) or not ks_content:
            return ResUtil.failed(KsCons.CHECK_KS_CONTENT_TIPS)


class InstallChecker:
    @staticmethod
    def check_install_rpm(install_rpm):
        if parse_install_rpms(install_rpm) is None:
            return ResUtil.failed(InstallCons.CHECK_RPM_NAME_TIPS)

    @staticmethod
    def check_reuse_host_ip(reuse_host_ip):
        if reuse_host_ip is not None and not isinstance(reuse_host_ip, bool):
            return ResUtil.failed(InstallCons.CHECK_REUSE_HOST_IP_TIPS)

    @staticmethod
    def check_power_action(power_action):
        if power_action is None:
            return None
        if not isinstance(power_action, str) or power_action not in InstallCons.CANCEL_POWER_ACTIONS:
            return ResUtil.failed(InstallCons.CHECK_POWER_ACTION_TIPS)

    @staticmethod
    def check_cancel_host_list(host_list):
        check_result = HostChecker.check_host_list(host_list, dict)
        if check_result:
            return check_result
        for host in host_list:
            host_id = host.get("host_id")
            bmc_ip = host.get("bmc_ip")
            round_id = host.get("installation_round")

            has_host_id = host_id not in (None, "")
            has_bmc_ip = bmc_ip not in (None, "")
            if not has_host_id and not has_bmc_ip:
                return ResUtil.failed(InstallCons.CHECK_CANCEL_HOST_IDENTIFIER_TIPS)

            if has_host_id:
                if not isinstance(host_id, str):
                    return ResUtil.failed(HostCons.CHECK_HOST_ID_TIPS)
                check_result = HostChecker.check_host_id(host_id)
                if check_result:
                    return check_result

            if has_bmc_ip:
                if not isinstance(bmc_ip, str):
                    return ResUtil.failed(HostCons.CHECK_BMC_IP_TIPS)
                check_result = HostChecker.check_bmc_ip(bmc_ip)
                if check_result:
                    return check_result

            if round_id not in (None, ""):
                if not isinstance(round_id, str):
                    return ResUtil.failed(InstallCons.CHECK_INSTALLATION_ROUND_TIPS)
                try:
                    if str(uuid.UUID(round_id)) != round_id:
                        return ResUtil.failed(InstallCons.CHECK_INSTALLATION_ROUND_TIPS)
                except (ValueError, TypeError):
                    return ResUtil.failed(InstallCons.CHECK_INSTALLATION_ROUND_TIPS)

    @staticmethod
    def check_host_list(host_list):
        check_result = HostChecker.check_host_list(host_list, dict)
        if check_result:
            return check_result
        seen_host_ips = set()
        for host in host_list:
            check_result = HostChecker.check_bmc_ip(host.get("bmc_ip"))
            if check_result:
                return check_result
            host_ip = host.get("host_ip")
            check_result = HostChecker.check_host_ip(host_ip)
            if check_result:
                return check_result
            if host_ip not in (None, ""):
                if host_ip in seen_host_ips:
                    return ResUtil.failed(InstallCons.HOST_IP_DUPLICATED_IN_REQUEST_TIPS)
                seen_host_ips.add(host_ip)


class HostChecker:

    @staticmethod
    def check_host_list(host_list, item_type=None):
        if not isinstance(host_list, list) or not host_list or len(host_list) > 100:
            return ResUtil.failed(HostCons.CHECK_HOST_LIST_TIPS)
        if item_type and any(not isinstance(host, item_type) for host in host_list):
            return ResUtil.failed(HostCons.CHECK_HOST_LIST_TIPS)

    @staticmethod
    def check_page_no_and_page_size(page_no, page_size):
        # page_no、page_size不能为空，且必须是大于1的整数
        pattern = re.compile('^[1-9][0-9]*$')
        if not pattern.match(str(page_no)):
            return ResUtil.failed(HostCons.CHECK_PAGE_NO_TIPS)

        if not pattern.match(str(page_size)) or int(page_size) > 100:
            return ResUtil.failed(HostCons.CHECK_PAGE_SIZE_TIPS)

    @staticmethod
    def check_query_filters(data):
        for field in ("host_id", "host_name", "bmc_ip", "host_ip", "host_mac"):
            value = data.get(field)
            if is_empty_query_filter(value):
                continue
            if not isinstance(value, str):
                return ResUtil.failed(HostCons.CHECK_QUERY_FILTER_STR_TIPS)

        keyword = data.get("keyword")
        if not is_empty_query_filter(keyword):
            if not isinstance(keyword, str) or len(keyword.strip()) > HostCons.MAX_QUERY_KEYWORD_LENGTH:
                return ResUtil.failed(HostCons.CHECK_KEYWORD_TIPS)

        status = data.get("status")
        if not is_empty_query_filter(status):
            if isinstance(status, list):
                if len(status) > HostCons.MAX_QUERY_FILTER_LIST_LENGTH:
                    return ResUtil.failed(HostCons.CHECK_HOST_STATUS_TIPS)
                for item in status:
                    check_result = HostChecker.check_host_status(item)
                    if check_result:
                        return check_result
            else:
                check_result = HostChecker.check_host_status(status)
                if check_result:
                    return check_result

        cleanup_state = data.get("cleanup_state")
        if not is_empty_query_filter(cleanup_state):
            if isinstance(cleanup_state, list):
                if len(cleanup_state) > HostCons.MAX_QUERY_FILTER_LIST_LENGTH:
                    return ResUtil.failed(HostCons.CHECK_CLEANUP_STATE_TIPS)
                for item in cleanup_state:
                    if not isinstance(item, str) or item not in HostCons.QUERY_CLEANUP_STATES:
                        return ResUtil.failed(HostCons.CHECK_CLEANUP_STATE_TIPS)
            elif not isinstance(cleanup_state, str) or cleanup_state not in HostCons.QUERY_CLEANUP_STATES:
                return ResUtil.failed(HostCons.CHECK_CLEANUP_STATE_TIPS)

    @staticmethod
    def normalize_host_id(host_id):
        """Return the canonical lowercase UUID, or None for an invalid value."""
        if not isinstance(host_id, str):
            return None
        normalized = host_id.strip()
        if not normalized or _HOST_ID.fullmatch(normalized) is None:
            return None
        try:
            return str(uuid.UUID(normalized))
        except (ValueError, TypeError):
            return None

    @staticmethod
    def check_host_id(host_id):
        if HostChecker.normalize_host_id(host_id) is None:
            return ResUtil.failed(HostCons.CHECK_HOST_ID_TIPS)

    @staticmethod
    def check_host_name(host_name):
        # host_name不能为空，且且必须满足相应规则
        # 1.主机名长度不超过63个字符；
        # 2.主机名中只能包含英文字母（A - Z）、数字（0 - 9）和连字符（-），不能包含其他字符；
        # 3.主机名的开头和结尾不得出现连字符（-）；
        if not _is_valid_hostname(host_name):
            return ResUtil.failed(HostCons.CHECK_HOST_NAME_TIPS)

    @staticmethod
    def check_bmc_ip(bmc_ip):
        # bmc_ip不能为空，且必须满足相应规则
        if not _is_valid_ipv4(bmc_ip):
            return ResUtil.failed(HostCons.CHECK_BMC_IP_TIPS)

    @staticmethod
    def check_host_ip(host_ip):
        # host_ip可以为空，不为空时必须满足相应规则
        if host_ip not in (None, "") and not _is_valid_ipv4(host_ip):
            return ResUtil.failed(HostCons.CHECK_HOST_IP_TIPS)

    @staticmethod
    def check_bmc_user_name(bmc_user_name):
        # bmc_user_name不能为空，且长度不超过128个字符
        if not isinstance(bmc_user_name, str) or not bmc_user_name or len(bmc_user_name) > 128:
            return ResUtil.failed(HostCons.CHECK_BMC_USER_NAME_TIPS)

    @staticmethod
    def check_bmc_passwd(bmc_passwd):
        # bmc_passwd不能为空，且长度不超过128个字符
        if (not isinstance(bmc_passwd, str) or not bmc_passwd or
                len(bmc_passwd) > 128):
            return ResUtil.failed(HostCons.CHECK_BMC_PASSWD_TIPS)

    @staticmethod
    def check_host_status(status):
        # status不能为空，且只能是 0，1，2，3，4
        # 0 表示裸机，1 表示已安装，2 表示已纳管，3 表示装机中，4 表示安装失败
        if (isinstance(status, bool) or not isinstance(status, int) or
                status not in {0, 1, 2, 3, 4}):
            return ResUtil.failed(HostCons.CHECK_HOST_STATUS_TIPS)

    @staticmethod
    def check_bmc_connection(host):
        error = HostChecker.bmc_connection_error(host)
        if error:
            return ResUtil.failed(error)

    @staticmethod
    def bmc_connection_error(host):
        """Return a plain error message so installation needs no Flask context."""
        if configuration.host.get("CHECK_BMC_CONNECTION") == 0:
            return
        bmc_ip = host.get("bmc_ip")
        bmc_user_name = host.get("bmc_user_name")
        try:
            bmc_passwd = AesUtil.decrypt_stored(host.get("bmc_passwd"))
        except Exception as error:
            LOGGER.error(
                "Failed to decrypt stored BMC password for %s: %s",
                bmc_ip, error)
            return HostCons.CHECK_BMC_PASSWD_DECRYPT_TIPS
        if run_ipmitool(bmc_ip, bmc_user_name, bmc_passwd, "power", "status"):
            return HostCons.CHECK_BMC_CONNECTION_TIPS

    @staticmethod
    def check_bmc(host):
        return HostChecker.check_bmc_ip(host.get("bmc_ip")) or \
                HostChecker.check_bmc_user_name(
            host.get("bmc_user_name")) or HostChecker.check_bmc_passwd(
            host.get("bmc_passwd")) or HostChecker.check_bmc_connection(host)

    @staticmethod
    def check_host_mac(host_mac):
        # Mac地址不能为空，且必须满足相应规则
        if not _is_valid_mac(host_mac):
            return ResUtil.failed(HostCons.CHECK_HOST_MAC_TIPS)


class ScriptChecker:

    @staticmethod
    def check_script_name(script_name):
        # script_name不能为空，且必须满足26个大小写字母、数字、下划线、中划线
        pattern = re.compile('^[A-Za-z0-9_-]+$')
        if not isinstance(script_name, str) or not pattern.fullmatch(script_name) or len(script_name) > 128:
            return ResUtil.failed(ScriptCons.CHECK_SCRIPT_NAME_TIPS)

    @staticmethod
    def check_script_file(script_file):
        # 校验上传脚本文件不能为空
        if script_file is None or script_file.filename == '':
            return ResUtil.failed(ScriptCons.CHECK_SCRIPT_FILE_TIPS)

        # 校验上传文件后缀是否是.sh文件
        base, ext = os.path.splitext(script_file.filename)
        if ext != '.sh':
            return ResUtil.failed(ScriptCons.CHECK_SCRIPT_SUFFIX_TIPS)
