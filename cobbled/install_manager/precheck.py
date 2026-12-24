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
"""Read-only installation checks and snapshot-based IP planning."""

import inspect
import ipaddress
import os
import queue
import re
import shlex
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, replace
from typing import Optional

from cobbled.conf.constant import HostCons, InstallCons, KsCons, ScriptCons
from cobbled.health_manager import checker
from cobbled.install_manager.configuration import (
    CobblerInstallationConfiguration, InstallationConfigurationError,
)
from cobbled.log.log import LOGGER
from cobbled.power_manager.ipmi import IpmiClient
from cobbled.util.aes_util import AesUtil
from cobbled.util.file_util import FileUtil
from cobbled.util.validate_util import parse_install_rpms

_PRECHECK_SLOTS = threading.Semaphore(InstallCons.PRECHECK_MAX_CONCURRENCY)


@dataclass(frozen=True)
class SharedCheckItem:
    key: str
    status: str
    message: str
    detail: Optional[dict] = None


@dataclass(frozen=True)
class IpPoolSummary:
    start_ip: str
    end_ip: str
    subnet_mask: str
    gateway: str
    total: int
    occupied: int
    reserved: int
    available: int


@dataclass(frozen=True)
class SharedValidationResult:
    checks: tuple[SharedCheckItem, ...]
    ok: bool
    ks_content: Optional[str]
    network: Optional[ipaddress.IPv4Network]
    prefix: Optional[int]
    pool_start: Optional[ipaddress.IPv4Address]
    pool_end: Optional[ipaddress.IPv4Address]
    selected_gateway: str
    normalized_client_ip: str
    reserved_network_ips: frozenset[str]
    installation_config: Optional[CobblerInstallationConfiguration]


@dataclass(frozen=True)
class HostPrecheckItem:
    host_id: str
    host_name: str
    bmc_ip: str
    host_mac: str
    result: str
    bmc_check: str
    planned_host_ip: Optional[str]
    ip_source: Optional[str]
    reason_code: Optional[str]
    reason: Optional[str]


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


@dataclass(frozen=True)
class PrecheckConcurrencyLimitError(Exception):
    """All process-local precheck slots are busy."""
    message: str = InstallCons.PRECHECK_BUSY_TIPS


@dataclass(frozen=True)
class PrecheckDatabaseError(Exception):
    """The read-only snapshot could not be loaded."""
    message: str = InstallCons.PRECHECK_DATABASE_ERROR_TIPS


def _check_rpms(settings, packages, run_cmd, logger, deadline, clock, fail_fast):
    if packages is None:
        return SharedCheckItem("install_rpm", "failed", InstallCons.CHECK_RPM_NAME_TIPS)
    if not packages:
        return SharedCheckItem("install_rpm", "skipped", "未指定额外软件包")

    checked, missing = [], []
    detail = {"checked": checked, "missing": missing}
    limit = None
    if deadline is not None:
        limit = min(deadline, clock() + InstallCons.PRECHECK_RPM_BUDGET_SECONDS)
    for index, package in enumerate(packages):
        timeout = settings.rpm_search_timeout
        if limit is not None:
            timeout = min(timeout, limit - clock())
        try:
            if timeout <= 0:
                detail["unchecked"] = list(packages[index:])
                return SharedCheckItem("install_rpm", "failed", "软件包检查超时", detail)
            result = run_cmd(["yum", "search", package], capture_output=True, text=True, timeout=timeout)
        except (subprocess.TimeoutExpired, OSError, UnicodeDecodeError) as error:
            timed_out = isinstance(error, subprocess.TimeoutExpired)
            tip = InstallCons.CHECK_RPM_TIMEOUT_TIPS if timed_out else InstallCons.CHECK_RPM_RUN_TIPS
            if fail_fast:
                logger.exception("RPM lookup failed for %s", package)
            else:
                logger.warning("RPM lookup failed: %s", type(error).__name__)
                tip = "软件包检查超时：" if timed_out else "软件包检查失败："
            detail["unchecked"] = list(packages[index:])
            return SharedCheckItem("install_rpm", "failed", tip + package, detail)
        checked.append(package)
        if result.returncode or "No matches found" in result.stderr:
            missing.append(package)
            if fail_fast:
                return SharedCheckItem("install_rpm", "failed", InstallCons.CHECK_RPM_EXITS_TIPS + package)
    if missing:
        return SharedCheckItem("install_rpm", "failed", "未找到额外软件包", detail)
    return SharedCheckItem("install_rpm", "passed", "额外软件包检查通过", detail)


def _network_settings(settings, gateway):
    start = ipaddress.IPv4Address(settings.os_start_ip)
    end = ipaddress.IPv4Address(settings.os_end_ip)
    network = ipaddress.IPv4Network(f"{start}/{settings.subnet_mask}", strict=False)
    if start > end or start not in network or end not in network:
        raise ValueError("装机 IP 范围无效或跨越子网")
    selected = settings.gateway if gateway is None else gateway
    if not isinstance(selected, str):
        raise ValueError("网关必须是 IPv4 地址字符串")
    reserved = set()
    if network.num_addresses > 2:
        reserved.update((str(network.network_address), str(network.broadcast_address)))
    if selected:
        address = ipaddress.IPv4Address(selected)
        selected = str(address)
        if address not in network or selected in reserved:
            raise ValueError("网关不在装机网段的可用地址范围内")
        if start <= address <= end:
            raise ValueError("网关与装机 IP 分配范围冲突")
        reserved.add(selected)
    if not isinstance(settings.client_ip, str) or not settings.client_ip.strip():
        raise ValueError("服务端 IP 配置无效")
    try:
        client = str(ipaddress.IPv4Address(settings.client_ip.strip()))
    except ValueError as error:
        raise ValueError("服务端 IP 必须是合法 IPv4 地址") from error
    reserved.add(client)
    return network, start, end, selected, client, frozenset(reserved)


def _load_profile(connect, distro, loader, deadline, clock, fail_fast, logger):
    detail = {"distro_name": distro}
    factory = connect
    if deadline is not None:
        timeout = min(InstallCons.PRECHECK_COBBLER_TIMEOUT, deadline - clock())
        if timeout <= 0:
            return None, SharedCheckItem("iso_profile", "failed", "检查镜像超时", detail)

        def factory():
            # Adapt existing zero-argument factories without retrying a failed login.
            try:
                inspect.signature(connect).bind(timeout=timeout)
            except TypeError:
                return connect()
            return connect(timeout=timeout)

    try:
        config = loader(factory, distro)
    except InstallationConfigurationError as error:
        if fail_fast:
            raise
        logger.warning("Cobbler lookup failed: %s", error.error_type)
        return None, SharedCheckItem("iso_profile", "failed", f"{error.stage}失败", detail)
    if config is None:
        message = InstallCons.CHECK_ISO_EXITS_TIPS if fail_fast else "镜像或 Cobbler Profile 不存在"
        return None, SharedCheckItem("iso_profile", "failed", message, detail)
    return config, SharedCheckItem("iso_profile", "passed", "ISO 镜像及 Cobbler Profile 存在", detail)


def validate_shared_prerequisites(settings, *, connect_cobbler, ks_name, iso_name, arch,
                                  script_name=None, install_rpm=None, gateway=None, fail_fast=False,
                                  deadline=None, run_cmd=None, load_image=None, logger=LOGGER,
                                  monotonic_func=time.monotonic):
    """Validate in installation order. Only precheck collects independent failures."""
    if not fail_fast and deadline is None:
        deadline = monotonic_func() + InstallCons.PRECHECK_BATCH_BUDGET_SECONDS
    checks = []
    config = network = start = end = None
    selected = client = ""
    reserved = frozenset()

    def finish(content=None):
        return SharedValidationResult(
            tuple(checks), all(item.status != "failed" for item in checks), content,
            network, network.prefixlen if network else None, start, end, selected, client, reserved, config)

    ks_path = os.path.join(settings.ks_dir, ks_name + ".ks")
    try:
        if not os.path.isfile(ks_path):
            raise FileNotFoundError
        with open(ks_path, encoding="utf-8") as stream:
            ks = stream.read()
        checks.append(SharedCheckItem("kickstart", "passed", "Kickstart 模板可读"))
    except (OSError, UnicodeDecodeError):
        message = KsCons.CHECK_KS_EXITS_TIPS if fail_fast else "Kickstart 模板不存在或不可读"
        checks.append(SharedCheckItem("kickstart", "failed", message))
        if fail_fast:
            return finish()

    script = None
    if not script_name:
        checks.append(SharedCheckItem("script", "skipped", "未指定安装后自定义脚本"))
    else:
        tip = ScriptCons.CHECK_SCRIPT_EXITS_TIPS
        try:
            root = os.path.realpath(settings.script_dir)
            path = os.path.realpath(os.path.join(root, script_name + ".sh"))
            if os.path.commonpath([root, path]) != root:
                tip = ScriptCons.CHECK_SCRIPT_NAME_TIPS
                raise PermissionError
            if not os.path.isfile(path):
                raise FileNotFoundError
            script = FileUtil.read_file_content(path)
            checks.append(SharedCheckItem("script", "passed", "自定义脚本可读"))
        except (OSError, UnicodeDecodeError):
            checks.append(SharedCheckItem("script", "failed", tip if fail_fast else "自定义脚本无效或不可读"))
            if fail_fast:
                return finish()

    packages = parse_install_rpms(install_rpm)
    checks.append(_check_rpms(settings, packages, run_cmd or subprocess.run, logger,
                              deadline, monotonic_func, fail_fast))
    if fail_fast and checks[-1].status == "failed":
        return finish()

    config, check = _load_profile(connect_cobbler, iso_name + "-" + arch,
                                  load_image or CobblerInstallationConfiguration.for_image,
                                  deadline, monotonic_func, fail_fast, logger)
    checks.append(check)
    if fail_fast and config is None:
        return finish()

    try:
        network, start, end, selected, client, reserved = _network_settings(settings, gateway)
        checks.append(SharedCheckItem("network", "passed", "装机网段与网关配置有效"))
    except ValueError as error:
        message = f"装机网络配置无效：{error}" if fail_fast else "装机网络配置无效"
        checks.append(SharedCheckItem("network", "failed", message))
        if fail_fast:
            return finish()

    try:
        path = settings.after_install_script
        # The legacy reader also supplies an empty template for absent files.
        if not os.path.isfile(path) and (not fail_fast or os.path.exists(path)):
            raise FileNotFoundError
        template = FileUtil.read_file_content(path)
        rendered = render_after_os_installed_script(
            template, settings.client_ip, settings.port, network.prefixlen if network else 24,
            install_rpm if packages else None, selected)
        checks.append(SharedCheckItem("after_install_script", "passed", "安装完成回调脚本模板有效"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        logger.error("After-install template validation failed: %s", type(error).__name__)
        message = "安装完成回调脚本不可读或模板无效"
        if fail_fast and isinstance(error, ValueError) and not isinstance(error, UnicodeDecodeError):
            message = str(error)
        checks.append(SharedCheckItem("after_install_script", "failed", message))
        if fail_fast:
            return finish()

    if not fail_fast:
        directory = checker._check_single_directory(settings.pxe_config_dir, required=True)
        writable = directory["status"] == "ok"
        checks.append(SharedCheckItem("pxe_dir", "passed" if writable else "failed",
                                      "PXE 配置目录可读写" if writable else "PXE 配置目录不存在或不可读写"))
        if not settings.enable_install_log_check:
            checks.append(SharedCheckItem("install_log_check", "warning", "服务端未启用安装日志活性检查"))
        if settings.check_bmc_connection == 0:
            checks.append(SharedCheckItem("bmc_check_policy", "warning", "服务端未启用 BMC 连通性检查"))
    if any(item.status == "failed" for item in checks):
        return finish()
    content = protect_literal_root_password_hashes(ks)
    content += InstallCons.INSTALL_LOG_FORWARD_CMD.replace("ip_addr", settings.client_ip)
    for body in (rendered, script):
        if body is not None:
            content += "\n%post\n" + escape_shell_for_cheetah(body) + "\n%end\n"
    return finish(content)


def check_host_identity_and_state(db_host, cleanup_task, *, requested_host_id=None, matched_by_id_host=None):
    if db_host is None and matched_by_id_host is None:
        return "HOST_NOT_FOUND", HostCons.CHECK_HOST_EXITS_TIPS
    if db_host is None or (requested_host_id and requested_host_id != db_host.host_id):
        return "HOST_IDENTIFIER_MISMATCH", InstallCons.CANCEL_HOST_IDENTIFIER_MISMATCH_TIPS
    if getattr(db_host, "status", 0) == 3:
        return "HOST_INSTALLING", "主机正在装机"
    if cleanup_task is not None and cleanup_task.state != "done":
        return "CLEANUP_PENDING", "主机清理尚未完成"
    return None, None


def validate_static_host_ip(ip_str, network, *, gateway="", client_ip="", current_host_id=None,
                            occupied_ip_to_host_ids=None, host_ip_list=()):
    try:
        if not isinstance(ip_str, str):
            raise ValueError
        address = ipaddress.IPv4Address(ip_str)
    except ValueError:
        return "HOST_IP_INVALID", HostCons.CHECK_HOST_IP_TIPS
    if address not in network or (network.num_addresses > 2 and address in (
            network.network_address, network.broadcast_address)):
        return "HOST_IP_OUT_OF_SUBNET", InstallCons.HOST_IP_OUT_OF_SUBNET_TIPS
    ip = str(address)
    if ip == gateway:
        return "HOST_IP_CONFLICT_NETWORK", InstallCons.HOST_IP_CONFLICTS_GATEWAY_TIPS
    if ip == client_ip:
        return "HOST_IP_CONFLICT_NETWORK", InstallCons.HOST_IP_CONFLICTS_SERVER_TIPS
    owners = (occupied_ip_to_host_ids or {}).get(ip, set())
    if ip in host_ip_list or owners - {current_host_id}:
        return "HOST_IP_OCCUPIED", InstallCons.HOST_IP_OCCUPIED_TIPS
    return None, None


def build_occupied_ip_map(rows) -> dict[str, set[str]]:
    owners = {}
    for host_id, ip in rows:
        try:
            normalized = str(ipaddress.IPv4Address(ip))
        except ValueError:
            continue
        owners.setdefault(normalized, set()).add(host_id)
    return owners


def compute_ip_pool_summary(pool_start, pool_end, prefix, gateway, reserved_network_ips,
                            occupied_ip_to_host_ids, explicit_ips=()) -> IpPoolSummary:
    total = int(pool_end) - int(pool_start) + 1
    reserved = {ip for ip in reserved_network_ips if pool_start <= ipaddress.IPv4Address(ip) <= pool_end}
    occupied = {ip for ip in occupied_ip_to_host_ids
                if ip not in reserved and pool_start <= ipaddress.IPv4Address(ip) <= pool_end}
    batch_reserved = set()
    for ip in explicit_ips:
        if not isinstance(ip, str):
            continue
        try:
            address = ipaddress.IPv4Address(ip)
        except ValueError:
            continue
        normalized = str(address)
        if normalized not in reserved and normalized not in occupied and pool_start <= address <= pool_end:
            batch_reserved.add(normalized)
    reserved_count = len(reserved) + len(batch_reserved)
    occupied_count = len(occupied)
    return IpPoolSummary(str(pool_start), str(pool_end), str(prefix), gateway, total, occupied_count,
                         reserved_count, max(0, total - reserved_count - occupied_count))


def _failure(item, code, reason, bmc_check=None):
    return replace(item, result="skipped" if code == "BATCH_DEADLINE" else "failed",
                   bmc_check=bmc_check or item.bmc_check, reason_code=code, reason=reason,
                   planned_host_ip=None, ip_source=None)


def _classify_hosts(requests, hosts, tasks, shared, owners, reuse):
    by_ip = {host.bmc_ip: host for host in hosts}
    by_id = {host.host_id: host for host in hosts}
    claimed = set()
    items, candidates = [], []
    for index, request in enumerate(requests):
        ip = request["bmc_ip"]
        requested_id = request.get("host_id")
        host = by_ip.get(ip)
        code, reason = check_host_identity_and_state(
            host, tasks.get(host.host_id) if host else None, requested_host_id=requested_id,
            matched_by_id_host=by_id.get(requested_id))
        if code in ("HOST_NOT_FOUND", "HOST_IDENTIFIER_MISMATCH"):
            items.append(HostPrecheckItem(requested_id or "", "", ip, "", "failed", "unknown",
                                          None, None, code, reason))
            continue

        address = source = None
        if not code and shared.network:
            address = request.get("host_ip")
            source = "explicit"
            if not address and reuse:
                address = host.host_ip
                source = "reused"
            if address:
                code, reason = validate_static_host_ip(
                    address, shared.network, gateway=shared.selected_gateway,
                    client_ip=shared.normalized_client_ip, current_host_id=host.host_id,
                    occupied_ip_to_host_ids=owners, host_ip_list=claimed)
                if not code:
                    claimed.add(address)
            else:
                address = source = None
        if code:
            address = source = None
        else:
            candidates.append((index, host))
        items.append(HostPrecheckItem(host.host_id, host.host_name, ip, host.host_mac,
                                      "failed" if code else "passed", "unknown",
                                      address, source, code, reason))
    return items, candidates


def resolve_host_ip_from_snapshot(items, shared, owners, explicit_ips):
    """Consume a single ascending cursor, preserving request order and earlier failures."""
    if shared.network is None:
        for index, item in enumerate(items):
            if item.result == "passed":
                items[index] = _failure(item, "NETWORK_CONFIG_INVALID", "装机网络配置无效")
        return None, SharedCheckItem("ip_pool", "skipped", "装机网络配置无效，跳过地址池检查")

    pool = compute_ip_pool_summary(shared.pool_start, shared.pool_end, shared.prefix,
                                   shared.selected_gateway, shared.reserved_network_ips, owners, explicit_ips)
    blocked = set(owners) | shared.reserved_network_ips | explicit_ips
    cursor, end = int(shared.pool_start), int(shared.pool_end)
    needed = 0
    for index, item in enumerate(items):
        if item.result != "passed":
            continue
        if item.planned_host_ip:
            blocked.add(item.planned_host_ip)
            continue
        needed += 1
        while cursor <= end:
            ip = str(ipaddress.IPv4Address(cursor))
            cursor += 1
            if ip not in blocked:
                items[index] = replace(item, planned_host_ip=ip, ip_source="pool")
                break
        else:
            items[index] = _failure(item, "NO_AVAILABLE_IP", InstallCons.NO_AVAILABLE_IP_LEFT_TIPS)
    status = "warning" if not pool.available or pool.available < needed else "passed"
    return pool, SharedCheckItem("ip_pool", status, f"地址池可用 {pool.available} 个 IP")


class PrecheckInstallWorkflow:
    """Read-only preview. The caller provides a timeout-aware Cobbler connection factory."""

    def __init__(self, settings, *, connect_cobbler, host_store, ipmi_client=None, semaphore=None,
                 monotonic_func=time.monotonic, decrypt_func=AesUtil.decrypt_stored):
        self.settings = settings
        self.connect_cobbler = connect_cobbler
        self.host_store = host_store
        self.ipmi_client = ipmi_client or IpmiClient()
        self.semaphore = semaphore or _PRECHECK_SLOTS
        self.monotonic = monotonic_func
        self.decrypt = decrypt_func

    def run(self, *, host_list, ks_name, iso_name, arch, script_name=None, install_rpm=None,
            gateway=None, reuse_host_ip=True):
        if not self.semaphore.acquire(blocking=False):
            raise PrecheckConcurrencyLimitError(InstallCons.PRECHECK_BUSY_TIPS)
        try:
            deadline = self.monotonic() + InstallCons.PRECHECK_BATCH_BUDGET_SECONDS
            shared = validate_shared_prerequisites(
                self.settings, connect_cobbler=self.connect_cobbler, ks_name=ks_name,
                iso_name=iso_name, arch=arch, script_name=script_name, install_rpm=install_rpm,
                gateway=gateway, fail_fast=False, deadline=deadline, monotonic_func=self.monotonic)
            hosts, tasks, rows = self._snapshot(host_list)
            owners = build_occupied_ip_map(rows)
            items, candidates = _classify_hosts(host_list, hosts, tasks, shared, owners, reuse_host_ip)
            self._probe_batch(items, candidates, deadline)
            explicit = {request["host_ip"] for request in host_list if request.get("host_ip")}
            pool, pool_check = resolve_host_ip_from_snapshot(items, shared, owners, explicit)
            checks = list(shared.checks)
            pxe_index = next(i for i, check in enumerate(checks) if check.key == "pxe_dir")
            checks.insert(pxe_index + 1, pool_check)
            summary = {"total": len(items), "passed": 0, "failed": 0, "skipped": 0}
            for item in items:
                summary[item.result] += 1
            return {
                "ready": shared.ok and summary["passed"] == len(items),
                "shared_ok": shared.ok, "summary": summary,
                "shared_checks": [asdict(check) for check in checks],
                "ip_pool": asdict(pool) if pool else None,
                "hosts": [asdict(item) for item in items],
            }
        finally:
            self.semaphore.release()

    def _snapshot(self, requests):
        ips = {request["bmc_ip"] for request in requests}
        ids = {request["host_id"] for request in requests if request.get("host_id")}
        with self.host_store() as store:
            ok, (hosts, tasks) = store.query_hosts_with_cleanup(ips, ids)
            if ok:
                ok, rows = store.query_occupied_host_ips()
        if not ok:
            raise PrecheckDatabaseError(InstallCons.PRECHECK_DATABASE_ERROR_TIPS)
        return hosts, tasks, rows

    def _probe_batch(self, items, candidates, deadline):
        if self.settings.check_bmc_connection == 0:
            for index, _ in candidates:
                items[index] = replace(items[index], bmc_check="skipped")
            return
        pending = queue.Queue()
        errors = queue.Queue()
        for candidate in candidates:
            pending.put(candidate)

        def worker():
            while True:
                try:
                    index, host = pending.get_nowait()
                except queue.Empty:
                    return
                try:
                    items[index] = self._probe(items[index], host, deadline)
                except Exception as error:
                    errors.put(error)
                    return

        threads = [threading.Thread(target=worker)
                   for _ in range(min(InstallCons.PRECHECK_BMC_WORKERS, len(candidates)))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        if not errors.empty():
            raise errors.get_nowait()

    def _probe(self, item, host, deadline):
        timeout = InstallCons.PRECHECK_BMC_SINGLE_TIMEOUT
        if deadline - self.monotonic() < timeout:
            return _failure(item, "BATCH_DEADLINE", InstallCons.PRECHECK_DEADLINE_TIPS)
        try:
            password = self.decrypt(host.bmc_passwd)
            credentials = (host.bmc_ip, host.bmc_user_name, password)
            if any(not isinstance(value, str) or not value or len(value) > 128 or "\0" in value
                   for value in credentials):
                raise ValueError
            ipaddress.IPv4Address(host.bmc_ip)
        except Exception:
            return _failure(item, "CREDENTIAL_ERROR", "BMC 凭据无效或无法解密")
        if deadline - self.monotonic() < timeout:
            return _failure(item, "BATCH_DEADLINE", InstallCons.PRECHECK_DEADLINE_TIPS)
        outcome = self.ipmi_client.query_status(*credentials, timeout=timeout)
        if outcome.ok:
            return replace(item, bmc_check="passed")
        if outcome.reason_code == "TOOL_UNAVAILABLE":
            return _failure(item, "TOOL_UNAVAILABLE", "未安装 ipmitool")
        if outcome.reason_code == "UNRECOGNIZED_OUTPUT":
            return _failure(item, "UNRECOGNIZED_OUTPUT", "无法识别电源状态")
        return _failure(item, "BMC_UNREACHABLE", InstallCons.PRECHECK_BMC_FAILED_TIPS, "failed")
