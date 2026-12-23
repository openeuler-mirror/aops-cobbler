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
"""安装启动编排：配置全部就绪后，逐主机持久化状态并启动。"""

import inspect
import ipaddress
import os
import re
import shlex
import subprocess
from dataclasses import dataclass
from typing import Optional, Union

from cobbled.conf.constant import HostCons, InstallCons, KsCons, PowerCons, ScriptCons
from cobbled.install_manager.configuration import CobblerInstallationConfiguration
from cobbled.install_manager.lifecycle import (
    InstallationConflict,
    InstallationLifecycle,
)
from cobbled.install_manager.progress import StageEvent, upsert_installation_event
from cobbled.log.log import LOGGER
from cobbled.util.file_util import FileUtil
from cobbled.util.validate_util import parse_install_rpms


@dataclass(frozen=True)
class InstallationSettings:
    ks_dir: str
    script_dir: str
    client_ip: str
    port: int
    subnet_mask: Union[str, int]
    os_start_ip: str
    os_end_ip: str
    rpm_search_timeout: int = 30
    gateway: str = ""
    pxe_config_dir: str = InstallCons.PXE_CONFIG_DIR
    after_install_script: str = "/opt/aops/script/after_os_installed.sh"


@dataclass
class InstallationResult:
    code: int
    msg: str
    data: Optional[list] = None

    @classmethod
    def failed(cls, msg, data=None):
        return cls(400, msg, data)


class InstallationWorkflow:
    """接收已完成字段校验的输入，返回与传输协议无关的安装启动结果。

    connect_cobbler 延迟建立连接并返回远端对象与 token；host_store 提供
    上下文管理的主机存储。power.check_connection 返回错误信息或 None，
    power.start 返回命令退出码（零表示成功）。
    本流程保留逐主机提交与部分成功语义，不承诺跨外部操作的回滚。
    """

    def __init__(self, settings, *, connect_cobbler, host_store, power,
                 lifecycle_factory=None):
        self.settings = settings
        self.connect_cobbler = connect_cobbler
        self.host_store = host_store
        self.power = power
        self.lifecycle_factory = lifecycle_factory or InstallationLifecycle

    def run(self, *, host_list, ks_name, iso_name, arch, script_name=None, install_rpm=None,
            gateway=None, reuse_host_ip=True):
        LOGGER.info("start to auto install")
        code = 200
        msg = InstallCons.AUTO_INSTALL_SUCCESS_TIPS
        result_list = []
        reserved = {}

        try:
            # 3，检查ks文件是否存在
            ks_full_path = os.path.join(self.settings.ks_dir, ks_name + ".ks")
            if not os.path.exists(ks_full_path):
                return InstallationResult.failed(KsCons.CHECK_KS_EXITS_TIPS)

            # 4，如果脚本名称不为空，则校验脚本文件是否存在
            if script_name:
                script_root = os.path.realpath(self.settings.script_dir)
                script_full_path = os.path.realpath(os.path.join(script_root, script_name + ".sh"))
                # 符号链接解析后的路径也必须位于脚本目录内。
                if os.path.commonpath([script_root, script_full_path]) != script_root:
                    return InstallationResult.failed(ScriptCons.CHECK_SCRIPT_NAME_TIPS)
                if not os.path.exists(script_full_path):
                    return InstallationResult.failed(ScriptCons.CHECK_SCRIPT_EXITS_TIPS)

            # 5，如果install_rpm不为空，则检查rpm包是否存在
            rpm_list = parse_install_rpms(install_rpm)
            if rpm_list is None:
                return InstallationResult.failed(InstallCons.CHECK_RPM_NAME_TIPS)
            if rpm_list:
                for rpm in rpm_list:
                    try:
                        check_rpm_result = subprocess.run(
                            ['yum', 'search', rpm], capture_output=True, text=True,
                            timeout=self.settings.rpm_search_timeout)
                    except subprocess.TimeoutExpired:
                        LOGGER.exception("RPM package search timed out for %s", rpm)
                        return InstallationResult.failed(InstallCons.CHECK_RPM_TIMEOUT_TIPS + rpm)
                    except OSError:
                        LOGGER.exception("Failed to run RPM package search for %s", rpm)
                        return InstallationResult.failed(InstallCons.CHECK_RPM_RUN_TIPS + rpm)
                    if check_rpm_result.returncode or 'No matches found' in check_rpm_result.stderr:
                        return InstallationResult.failed(InstallCons.CHECK_RPM_EXITS_TIPS + rpm)

            # 6，判断该镜像文件是否已经上传
            distro_name = iso_name + "-" + arch
            installation_config = CobblerInstallationConfiguration.for_image(
                self.connect_cobbler, distro_name)
            if installation_config is None:
                LOGGER.error("The iso file not exists in remote cobbler server.")
                return InstallationResult.failed(InstallCons.CHECK_ISO_EXITS_TIPS)

            ks_content = protect_literal_root_password_hashes(
                FileUtil.read_file_content(ks_full_path))

            # 8，在ks文件中添加系统安装日志转发配置
            client_ip = self.settings.client_ip
            port = self.settings.port
            ks_content += InstallCons.INSTALL_LOG_FORWARD_CMD.replace('ip_addr', client_ip)

            # 读取操作系统安装完成以后需要执行的脚本:ipmitool等自定义rpm包的安装
            # 在ks文件中添加调用通知接口内容，用于在操作系统安装完成后更新主机状态，否则aops-cobbler服务将无法知道操作系统是否已经安装完成
            after_os_installed = FileUtil.read_file_content(self.settings.after_install_script)
            selected_gateway = self.settings.gateway if gateway is None else gateway
            try:
                prefix = ipaddress.IPv4Network(
                    "0.0.0.0/" + str(self.settings.subnet_mask)).prefixlen
                network = ipaddress.IPv4Network(
                    f"{self.settings.os_start_ip}/{prefix}", strict=False)
                if not isinstance(selected_gateway, str):
                    raise ValueError("网关必须是 IPv4 地址字符串")
                if selected_gateway:
                    address = ipaddress.IPv4Address(selected_gateway)
                    selected_gateway = str(address)
                    if address not in network or (network.num_addresses > 2 and address in (
                            network.network_address, network.broadcast_address)):
                        raise ValueError("网关不在装机网段的可用地址范围内")
                    start = ipaddress.IPv4Address(self.settings.os_start_ip)
                    end = ipaddress.IPv4Address(self.settings.os_end_ip)
                    if start <= address <= end:
                        raise ValueError("网关与装机 IP 分配范围冲突")
            except ValueError as error:
                return InstallationResult.failed(f"装机网络配置无效：{error}")

            try:
                normalized_client_ip = (
                    str(ipaddress.IPv4Address(client_ip))
                    if isinstance(client_ip, str) and client_ip
                    else ""
                )
            except ValueError:
                normalized_client_ip = ""
            reserved_network_ips = {ip for ip in (selected_gateway, normalized_client_ip) if ip}

            try:
                after_os_installed = render_after_os_installed_script(
                    after_os_installed, client_ip, port, prefix, install_rpm, selected_gateway)
            except ValueError as error:
                LOGGER.error("Failed to render after-install script %s: %s",
                             self.settings.after_install_script, error)
                return InstallationResult.failed(str(error))
            ks_content = ks_content + "\n%post\n" + escape_shell_for_cheetah(after_os_installed) + "\n%end\n"

            # 11，将自定义脚本内容添加到ks文件中
            if script_name:
                script_content = FileUtil.read_file_content(script_full_path)
                ks_content = ks_content + "\n%post\n" + escape_shell_for_cheetah(script_content) + "\n%end\n"

            with self.host_store() as host_proxy:
                lifecycle = self.lifecycle_factory(host_proxy.session)
                reserved = {}
                host_ip_list = []  # 记录已经使用的IP地址
                occupied_ips = set()  # 仅缓存本次请求中数据库确认已占用的IP
                explicit_batch_ips = {
                    item["host_ip"] for item in host_list if item.get("host_ip")
                }
                pool_reserved_ips = reserved_network_ips | explicit_batch_ips
                prepared_hosts = []
                configuration_ready = False
                for host in host_list:
                    host["result"] = "failed"
                    result_list.append(host)

                    # 15，检查当前bmc_ip是否存在
                    query_result, hosts = host_proxy.query_host_by_bmc_ip(host.get("bmc_ip"))
                    if not query_result or not hosts:
                        host["reason"] = HostCons.CHECK_HOST_EXITS_TIPS
                        continue

                    db_host = hosts[0]
                    previous_host_ip = getattr(db_host, "host_ip", None) or None

                    # 16，分配或校验主机IP
                    host_ip, ip_error = _resolve_host_ip(
                        host_proxy=host_proxy,
                        host=host,
                        db_host=db_host,
                        reuse_host_ip=reuse_host_ip,
                        network=network,
                        selected_gateway=selected_gateway,
                        client_ip=normalized_client_ip,
                        host_ip_list=host_ip_list,
                        occupied_ips=occupied_ips,
                        pool_reserved_ips=pool_reserved_ips,
                        os_start_ip=self.settings.os_start_ip,
                        os_end_ip=self.settings.os_end_ip,
                    )
                    if not host_ip:
                        host["reason"] = ip_error
                        continue

                    # 17，校验bmc联通性
                    host["bmc_user_name"] = db_host.bmc_user_name
                    host["bmc_passwd"] = db_host.bmc_passwd
                    host["host_name"] = db_host.host_name
                    host["host_mac"] = db_host.host_mac
                    check_result = self.power.check_connection(host)
                    if check_result:
                        host["reason"] = check_result
                        continue

                    # 先预留轮次；准备与收尾通过同一主机数据库锁互斥。
                    try:
                        round_id, system_name = lifecycle.begin(db_host.host_id)
                    except InstallationConflict as error:
                        host["reason"] = str(error)
                        continue
                    reserved[db_host.host_id] = round_id
                    host["installation_round"] = round_id
                    if not configuration_ready:
                        installation_config.prepare_shared(ks_content)
                        configuration_ready = True
                    host_name = db_host.host_name + "-" + str(db_host.host_id)
                    events = []

                    def collect_stage(stage, status):
                        events.append(StageEvent(stage, status, lifecycle.clock()))

                    try:
                        with lifecycle.active(db_host.host_id, round_id):
                            installation_config.prepare_host(
                                system_name=system_name, host_name=host_name,
                                round_id=round_id, host_mac=db_host.host_mac,
                                host_ip=host_ip, bmc_ip=host["bmc_ip"], on_stage=collect_stage)
                            for event in events:
                                upsert_installation_event(host_proxy.session, db_host.host_id, round_id, event)
                    except Exception:
                        host["reason"] = InstallCons.COBBLER_SYSTEM_TIPS
                        failed_stage = "cobbler_system_created"
                        if events:
                            # 两个回调都成功时，失败发生在本地持久化阶段。
                            failed_stage = "dhcp_synced" if len(events) == 1 else None
                        lifecycle.finish(db_host.host_id, round_id, succeeded=False,
                                         recorded_events=events, failed_stage=failed_stage,
                                         reason=failed_stage or "prepare_start")
                        reserved.pop(db_host.host_id)
                        continue

                    host_ip_list.append(host_ip)
                    prepared_hosts.append((host, db_host.host_id, host_ip, previous_host_ip))

                if not prepared_hosts:
                    return InstallationResult(code, msg, result_list)

                # 19，所有Cobbler写入结束后修正PXE参数，避免后续同步覆盖修正结果
                try:
                    update_pxe_config_files(self.settings.pxe_config_dir)
                except (OSError, UnicodeError):
                    LOGGER.exception(InstallCons.MODIFY_PXE_LINUX_DEFAULT_TIPS)
                    for host, _, _, _ in prepared_hosts:
                        host["reason"] = InstallCons.MODIFY_PXE_LINUX_DEFAULT_TIPS
                    for host_id, round_id in reserved.items():
                        lifecycle.finish(host_id, round_id, succeeded=False,
                                         failed_stage="pxe_reboot_sent", reason="pxe_update")
                    reserved.clear()
                    return InstallationResult.failed(InstallCons.MODIFY_PXE_LINUX_DEFAULT_TIPS, result_list)

                for host, host_id, host_ip, previous_host_ip in prepared_hosts:
                    round_id = reserved[host_id]
                    try:
                        lifecycle.prepare_start(host_id, round_id, host_ip)
                    except InstallationConflict as error:
                        host["reason"] = str(error)
                        lifecycle.finish(host_id, round_id, succeeded=False,
                                         failed_stage="pxe_reboot_sent", reason="prepare_start")
                        reserved.pop(host_id)
                        continue
                    except Exception:
                        host["reason"] = HostCons.UPDATE_HOST_FAILED_TIPS
                        lifecycle.finish(host_id, round_id, succeeded=False,
                                         failed_stage="pxe_reboot_sent", reason="prepare_start")
                        reserved.pop(host_id)
                        continue

                    # 状态/IP 已提交后才允许重启；锁内复查，防止超时收尾抢先结束轮次。
                    power_started = False
                    start_failed = False
                    active_commit_failed = False
                    try:
                        with lifecycle.active(host_id, round_id):
                            start_failed = bool(self.power.start(host))
                            power_started = not start_failed
                            if power_started:
                                lifecycle.record(host_id, round_id, "pxe_reboot_sent")
                    except Exception:
                        LOGGER.exception("Failed to start installation for host %s", host_id)
                        if power_started:
                            active_commit_failed = True
                        else:
                            start_failed = True

                    if active_commit_failed:
                        # 重启指令已下发但退出锁提交异常；保留 host_ip 与装机中状态，
                        # 交由 /cobbler/notify 或超时扫描收敛，避免误释放 IP 或提前删 PXE 配置。
                        host["reason"] = HostCons.UPDATE_HOST_FAILED_TIPS
                        reserved.pop(host_id)
                        continue

                    if start_failed:
                        host["reason"] = InstallCons.IPMI_COMMAND_EXECUTE_TIPS
                        try:
                            lifecycle.finish(
                                host_id, round_id, succeeded=False,
                                failed_stage="pxe_reboot_sent", reason="ipmi_start",
                                restore_host_ip=previous_host_ip)
                        except Exception:
                            host["reason"] += "; " + HostCons.UPDATE_HOST_FAILED_TIPS
                        reserved.pop(host_id)
                        continue

                    reserved.pop(host_id)
                    host["host_ip"] = host_ip
                    host["result"] = "succeed"
                    host["reason"] = ""
        except Exception as e:
            LOGGER.error(f'fail to auto install:{str(e)}')
            code = 400
            msg = str(e)
            for host in result_list:
                if host.get("result") == "failed" and not host.get("reason"):
                    host["reason"] = msg
            # 连接中断/进程终止时未能入队的轮次仍保持装机中，由超时扫描恢复。
            if reserved:
                try:
                    with self.host_store() as recovery_store:
                        recovery = self.lifecycle_factory(recovery_store.session)
                        for host_id, round_id in reserved.items():
                            if configuration_ready:
                                recovery.finish(host_id, round_id, succeeded=False)
                            else:
                                recovery.finish(host_id, round_id, succeeded=False,
                                                failed_stage="cobbler_system_created",
                                                reason="cobbler_system_created")
                except Exception:
                    LOGGER.exception("Failed to enqueue installation cleanup; timeout scan will retry")

        LOGGER.info("end to auto install")
        return InstallationResult(code, msg, result_list)


_CANCEL_POWER_HANDLERS = {
    "boot_disk": ("set_boot_disk", InstallCons.CANCEL_IPMI_BOOT_DISK_FAILED_TIPS),
    "power_off": ("power_off", InstallCons.CANCEL_IPMI_POWER_OFF_FAILED_TIPS),
}


class CancelInstallationWorkflow:
    """取消装机编排：逐主机持久化收尾、按需执行 IPMI 止损后清理 Cobbler。"""

    def __init__(self, connect_cobbler, host_store, power, lifecycle_factory=None):
        self.connect_cobbler = connect_cobbler
        self.host_store = host_store
        self.power = power
        self.lifecycle_factory = lifecycle_factory or InstallationLifecycle

    def _locate_host(self, host_proxy, host_id, bmc_ip):
        if host_id:
            query_result, hosts = host_proxy.query_host_by_host_id(host_id)
        else:
            query_result, hosts = host_proxy.query_host_by_bmc_ip(bmc_ip)
        if not query_result:
            return None, HostCons.QUERY_HOST_FAILED_TIPS
        if not hosts:
            return None, HostCons.CHECK_HOST_EXITS_TIPS
        db_host = hosts[0]
        if host_id and bmc_ip and db_host.bmc_ip != bmc_ip:
            return None, InstallCons.CANCEL_HOST_IDENTIFIER_MISMATCH_TIPS
        return db_host, None

    def _run_power_action(self, lifecycle, snapshot, power_action):
        handler_spec = _CANCEL_POWER_HANDLERS.get(power_action)
        if handler_spec is None:
            return "skipped", None
        method_name, failure_tip = handler_spec
        try:
            with lifecycle.cancel_power_guard(snapshot["host_id"], snapshot["installation_round"]) as valid:
                if not valid:
                    return "skipped", "装机轮次或清理状态已变化，已跳过取消时的电源操作"
                handler = getattr(self.power, method_name)
                # 在调用前适配旧接口，避免捕获执行中的 TypeError 后重复下发。
                options = {"timeout": PowerCons.CANCEL_IPMI_TIMEOUT}
                try:
                    inspect.signature(handler).bind(snapshot, **options)
                except TypeError:
                    options = {}
                exit_code = handler(snapshot, **options)
        except Exception:
            LOGGER.exception("Failed to execute IPMI %s for host %s",
                             power_action, snapshot["host_id"])
            return "failed", failure_tip
        if exit_code:
            return "failed", failure_tip
        return "succeed", None

    def run(self, *, host_list, power_action="none"):
        LOGGER.info("start to cancel install")
        code = 200
        msg = InstallCons.CANCEL_INSTALL_SUCCESS_TIPS
        result_list = []
        cobbler_unavailable_error = None

        def connect_cobbler_for_batch():
            nonlocal cobbler_unavailable_error
            if cobbler_unavailable_error is not None:
                raise cobbler_unavailable_error.with_traceback(None)
            try:
                return self.connect_cobbler()
            except Exception as error:
                cobbler_unavailable_error = error
                raise

        try:
            with self.host_store() as host_proxy:
                lifecycle = self.lifecycle_factory(host_proxy.session)
                for item in host_list:
                    raw_host_id = item.get("host_id")
                    host_id = raw_host_id.strip() if isinstance(raw_host_id, str) and raw_host_id else None
                    bmc_ip = item.get("bmc_ip") or None
                    round_id = item.get("installation_round") or None

                    entry = {
                        "host_id": host_id or "",
                        "bmc_ip": bmc_ip or "",
                        "host_name": "",
                        "host_ip": None,
                        "installation_round": round_id or "",
                        "result": "failed",
                        "reason": "",
                        "cleanup_state": "",
                        "power_action": power_action,
                        "power_action_result": "skipped",
                        "warning": "",
                    }
                    result_list.append(entry)

                    db_host, locate_error = self._locate_host(host_proxy, host_id, bmc_ip)
                    if locate_error:
                        entry["reason"] = locate_error
                        continue

                    entry["host_id"] = db_host.host_id
                    entry["bmc_ip"] = db_host.bmc_ip
                    entry["host_name"] = db_host.host_name
                    entry["host_ip"] = db_host.host_ip
                    if db_host.installation_round:
                        entry["installation_round"] = db_host.installation_round

                    try:
                        snapshot = lifecycle.cancel(db_host.host_id, expected_round_id=round_id)
                    except InstallationConflict as error:
                        entry["reason"] = str(error)
                        continue
                    except Exception:
                        LOGGER.exception("Failed to cancel installation for host %s", db_host.host_id)
                        entry["reason"] = HostCons.UPDATE_HOST_FAILED_TIPS
                        continue

                    entry["host_id"] = snapshot["host_id"]
                    entry["bmc_ip"] = snapshot["bmc_ip"]
                    entry["host_name"] = snapshot["host_name"]
                    entry["host_ip"] = snapshot["host_ip"]
                    entry["installation_round"] = snapshot["installation_round"]
                    entry["result"] = "succeed"

                    warnings = []
                    power_result, power_warning = self._run_power_action(lifecycle, snapshot, power_action)
                    entry["power_action_result"] = power_result
                    if power_warning:
                        warnings.append(power_warning)

                    try:
                        cleanup_state, cleanup_error = lifecycle.clean_host(
                            snapshot["host_id"], connect_cobbler_for_batch)
                    except Exception:
                        LOGGER.exception("Immediate cleanup failed unexpectedly for host %s",
                                         snapshot["host_id"])
                        cleanup_state = "pending"
                        cleanup_error = InstallCons.COBBLER_SYSTEM_TIPS
                    entry["cleanup_state"] = cleanup_state
                    if cleanup_error:
                        warnings.append(cleanup_error)
                    entry["warning"] = "; ".join(warnings)
        except Exception as error:
            LOGGER.exception("Failed to cancel install: %s", error)
            code = 400
            msg = InstallCons.CANCEL_INSTALL_FAILED_TIPS
            for entry in result_list:
                if entry.get("result") == "failed" and not entry.get("reason"):
                    entry["reason"] = msg

        LOGGER.info("end to cancel install")
        return InstallationResult(code, msg, result_list)


_LEGACY_PXE_VALUE_ARGUMENT = re.compile(r"(?<!\S)(ks|repo)=")
_LEGACY_PXE_FLAG_ARGUMENT = re.compile(r"(?<!\S)kssendmac(?=\s|$)")
_ROOTPW_COMMAND = re.compile(r"^\s*rootpw(?=\s|$)")
_ISCRYPTED_OPTION = re.compile(r"(?<!\S)--iscrypted(?=\s|$)")
_LITERAL_CRYPT_PREFIX = re.compile(r"(?<!\\)\$[A-Za-z0-9][A-Za-z0-9-]*\$")
_KICKSTART_SECTION = re.compile(
    r"^%(?:pre|pre-install|post|packages|addon|anaconda|onerror|traceback)(?=\s|$)")
_KICKSTART_SECTION_END = re.compile(r"^%end(?=\s|$)")


def protect_literal_root_password_hashes(kickstart):
    """Keep literal crypt hashes in rootpw from becoming Cheetah variables.

    A Cobbler variable such as $default_password_crypted has no second dollar
    delimiter and remains available for rendering. Already escaped hashes and
    existing raw blocks are left as their authors wrote them.
    """
    output = []
    in_raw_block = False
    in_kickstart_section = False
    for line in kickstart.splitlines(keepends=True):
        stripped = line.lstrip()
        if stripped.strip() == "#raw":
            in_raw_block = True
        elif stripped.strip() == "#end raw":
            in_raw_block = False
        elif _KICKSTART_SECTION_END.match(stripped):
            in_kickstart_section = False
        elif _KICKSTART_SECTION.match(stripped):
            in_kickstart_section = True

        if (not in_raw_block and not in_kickstart_section
                and _ROOTPW_COMMAND.match(line)
                and _ISCRYPTED_OPTION.search(line)
                and _LITERAL_CRYPT_PREFIX.search(line.split("#", 1)[0])):
            ending = "\r\n" if line.endswith("\r\n") else "\n"
            output.extend(("#raw" + ending, line.rstrip("\r\n") + ending,
                           "#end raw" + ending))
        else:
            output.append(line)
    return "".join(output)


def escape_shell_for_cheetah(script):
    """Keep shell substitutions intact when Cobbler renders the Kickstart template."""
    return script.replace("$", r"\$")


def prefix_pxe_boot_arguments(content):
    """Add the Anaconda ``inst.`` prefix to legacy PXE boot arguments."""
    content = _LEGACY_PXE_VALUE_ARGUMENT.sub(
        lambda match: "inst." + match.group(0), content)
    return _LEGACY_PXE_FLAG_ARGUMENT.sub("inst.kssendmac", content)


_REQUIRED_AFTER_INSTALL_PLACEHOLDERS = (
    ("__AOPS_CLIENT_IP__", "'__AOPS_CLIENT_IP__'"),
    ("__AOPS_CLIENT_PORT__", "'__AOPS_CLIENT_PORT__'"),
    ("__AOPS_RPMS__", "(__AOPS_RPMS__)"),
    ("__AOPS_GATEWAY__", "'__AOPS_GATEWAY__'"),
    ("__AOPS_PREFIX__", "'__AOPS_PREFIX__'"),
)
_AFTER_INSTALL_PLACEHOLDER_PATTERN = re.compile(
    "|".join(re.escape(delimited) for _, delimited in _REQUIRED_AFTER_INSTALL_PLACEHOLDERS)
)


def _quote_single_quoted_shell(value):
    return "'" + str(value).replace("'", "'\"'\"'") + "'"


def _validate_after_install_render_args(template, client_ip, port, prefix, gateway):
    if not isinstance(template, str) or not template.strip():
        raise ValueError("After-install script template is empty or does not exist")
    if not isinstance(client_ip, str) or not client_ip.strip():
        raise ValueError("Invalid after-install client_ip")
    if (isinstance(port, bool)
            or not isinstance(port, (int, str))
            or (isinstance(port, int) and not 1 <= port <= 65535)
            or (isinstance(port, str) and not port.strip())):
        raise ValueError("Invalid after-install port")
    if (isinstance(prefix, bool)
            or not isinstance(prefix, (int, str))
            or (isinstance(prefix, int) and not 0 <= prefix <= 32)
            or (isinstance(prefix, str) and not prefix.strip())):
        raise ValueError("Invalid after-install prefix")
    if not isinstance(gateway, str):
        raise ValueError("Invalid after-install gateway")


def render_after_os_installed_script(template, client_ip, port, prefix, install_rpm=None,
                                     gateway=""):
    """Render values that are only known when an installation is started."""
    rpm_list = parse_install_rpms(install_rpm)
    if rpm_list is None:
        raise ValueError(InstallCons.CHECK_RPM_NAME_TIPS)

    _validate_after_install_render_args(template, client_ip, port, prefix, gateway)

    active_template = "\n".join(
        line.split("#", 1)[0]
        for line in template.splitlines()
        if not line.lstrip().startswith("#")
    )
    missing = [
        name
        for name, delimited in _REQUIRED_AFTER_INSTALL_PLACEHOLDERS
        if delimited not in active_template
    ]
    if missing:
        raise ValueError(f"Invalid after-install script template; missing placeholders: {', '.join(missing)}")

    replacements = {
        "'__AOPS_CLIENT_IP__'": _quote_single_quoted_shell(client_ip),
        "'__AOPS_CLIENT_PORT__'": _quote_single_quoted_shell(port),
        "(__AOPS_RPMS__)": "(" + " ".join(shlex.quote(package) for package in rpm_list) + ")",
        "'__AOPS_GATEWAY__'": _quote_single_quoted_shell(gateway),
        "'__AOPS_PREFIX__'": _quote_single_quoted_shell(prefix),
    }
    return "".join(
        line if line.lstrip().startswith("#")
        else _AFTER_INSTALL_PLACEHOLDER_PATTERN.sub(lambda match: replacements[match.group(0)], line)
        for line in template.splitlines(keepends=True)
    )


def update_pxe_config_files(config_dir=InstallCons.PXE_CONFIG_DIR):
    """Update regular PXE config files without invoking a shell."""
    updated_count = 0
    with os.scandir(config_dir) as entries:
        config_paths = [
            entry.path for entry in entries
            if not entry.name.startswith(".") and entry.is_file(follow_symlinks=False)
        ]

    for config_path in config_paths:
        with open(config_path, "r+", encoding="utf-8") as config_file:
            content = config_file.read()
            updated_content = prefix_pxe_boot_arguments(content)
            if updated_content == content:
                continue

            config_file.seek(0)
            config_file.write(updated_content)
            config_file.truncate()
            updated_count += 1

    return updated_count


def _validate_host_ip(ip_str, network, *, gateway="", client_ip=""):
    """Validate that a static or reused host IP is usable within the provisioning network."""
    if not isinstance(ip_str, str):
        return HostCons.CHECK_HOST_IP_TIPS
    try:
        address = ipaddress.IPv4Address(ip_str)
    except ValueError:
        return HostCons.CHECK_HOST_IP_TIPS

    if address not in network or (
        network.num_addresses > 2
        and address in (network.network_address, network.broadcast_address)
    ):
        return InstallCons.HOST_IP_OUT_OF_SUBNET_TIPS

    normalized = str(address)
    if gateway and normalized == gateway:
        return InstallCons.HOST_IP_CONFLICTS_GATEWAY_TIPS
    if client_ip and normalized == client_ip:
        return InstallCons.HOST_IP_CONFLICTS_SERVER_TIPS
    return None


def _check_host_ip_available_in_db(host_proxy, ip_str, current_host_id):
    """Ensure ip_str is not currently assigned to a different host in storage."""
    query_result, existing_hosts = host_proxy.query_host_by_host_ip(ip_str)
    if not query_result:
        return HostCons.QUERY_HOST_FAILED_TIPS
    if any(getattr(other, "host_id", None) != current_host_id for other in existing_hosts):
        return InstallCons.HOST_IP_OCCUPIED_TIPS
    return None


def _resolve_host_ip(
    *,
    host_proxy,
    host,
    db_host,
    reuse_host_ip,
    network,
    selected_gateway,
    client_ip,
    host_ip_list,
    occupied_ips,
    pool_reserved_ips,
    os_start_ip,
    os_end_ip,
):
    """Resolve the IP for a host by priority: explicit > reuse > dynamic pool."""
    current_host_id = db_host.host_id
    previous_host_ip = getattr(db_host, "host_ip", None) or None
    requested_host_ip = host.get("host_ip") or None

    if requested_host_ip:
        error = _validate_host_ip(
            requested_host_ip, network, gateway=selected_gateway, client_ip=client_ip)
        if error:
            return None, error
        if requested_host_ip in host_ip_list:
            return None, InstallCons.HOST_IP_OCCUPIED_TIPS
        db_error = _check_host_ip_available_in_db(
            host_proxy, requested_host_ip, current_host_id)
        if db_error:
            return None, db_error
        return requested_host_ip, None

    if reuse_host_ip and previous_host_ip:
        error = _validate_host_ip(
            previous_host_ip, network, gateway=selected_gateway, client_ip=client_ip)
        if error:
            return None, (
                f"{error} (existing host_ip: {previous_host_ip}; "
                "specify host_ip or set reuse_host_ip=false)"
            )
        if previous_host_ip in host_ip_list:
            return None, InstallCons.HOST_IP_OCCUPIED_TIPS
        db_error = _check_host_ip_available_in_db(
            host_proxy, previous_host_ip, current_host_id)
        if db_error:
            return None, db_error
        return previous_host_ip, None

    allocated = distribute_ip(
        host_proxy,
        host_ip_list,
        os_start_ip,
        os_end_ip,
        occupied_ips=occupied_ips,
        reserved_ips=pool_reserved_ips,
    )
    if not allocated:
        return None, InstallCons.NO_AVAILABLE_IP_LEFT_TIPS
    return allocated, None


def distribute_ip(host_proxy, host_ip_list, os_start_ip, os_end_ip, *,
                  occupied_ips=None, reserved_ips=None):
    """Allocate the next unused IPv4 address within [os_start_ip, os_end_ip].

    Args:
        occupied_ips: Mutable per-request cache of DB-occupied IPs populated in
            place and rechecked once if the range appears exhausted.
        reserved_ips: Read-only set of IPs (such as gateway, server IP, and
            batch-explicit host_ip values) that must always be skipped,
            including during exhaustion rechecks.
    """
    start_ip = ipaddress.IPv4Address(os_start_ip)
    end_ip = ipaddress.IPv4Address(os_end_ip)

    if start_ip > end_ip:
        LOGGER.error("Invalid IP range: %s - %s", start_ip, end_ip)
        return None

    allocated_ips = set(host_ip_list)
    if reserved_ips:
        allocated_ips.update(reserved_ips)
    if occupied_ips is None:
        occupied_ips = set()

    for ip_int in range(int(start_ip), int(end_ip) + 1):
        ip_str = str(ipaddress.IPv4Address(ip_int))

        if ip_str in allocated_ips or ip_str in occupied_ips:
            continue

        query_result, hosts = host_proxy.query_host_by_host_ip(ip_str)
        if not query_result:
            LOGGER.error("Failed to query host IP: %s", ip_str)
            return None

        if hosts:
            occupied_ips.add(ip_str)
            continue

        return ip_str

    # 缓存只代表先前的查询结果。地址耗尽时复查一次，允许复用期间被释放的IP。
    for ip_str in sorted(occupied_ips, key=ipaddress.IPv4Address):
        if ip_str in allocated_ips:
            continue
        query_result, hosts = host_proxy.query_host_by_host_ip(ip_str)
        if not query_result:
            LOGGER.error("Failed to query host IP: %s", ip_str)
            return None
        if not hosts:
            occupied_ips.remove(ip_str)
            return ip_str

    return None
