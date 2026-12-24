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
Description: Restful APIs for auto install os
"""


import os.path
import zipfile
from datetime import datetime
from functools import partial
from io import BytesIO
from uuid import UUID

from flask import request, send_file
from sqlalchemy.exc import SQLAlchemyError

from cobbled.conf import configuration
from cobbled.conf.constant import HostCons, InstallCons
from cobbled.database.host import HostProxy
from cobbled.database.table import RawHost
from cobbled.install_manager.progress import build_install_progress, read_install_log_chunk
from cobbled.install_manager.lifecycle import InstallationConflict, InstallationLifecycle
from cobbled.install_manager.power import IPMIPower
from cobbled.install_manager.precheck import (
    PrecheckConcurrencyLimitError,
    PrecheckDatabaseError,
    PrecheckInstallWorkflow,
)
from cobbled.install_manager.timeout import (
    InstallTimeoutPolicy,
    check_install_log_dir,
    evaluate_installation_timeout,
    probe_install_log,
)
from cobbled.install_manager.workflow import (
    CancelInstallationWorkflow,
    InstallationSettings,
    InstallationWorkflow,
)
from cobbled.log.log import LOGGER
from cobbled.server.remote import RemoteServer
from cobbled.util.request_util import JsonObjectResource
from cobbled.util.response_util import ResUtil
from cobbled.util.validate_util import (
    HostChecker,
    InstallChecker,
    ISOChecker,
    KsChecker,
    ScriptChecker,
    _is_valid_ipv4,
)

# 从配置文件里获取ks文件保存地址
ks_dir = os.path.join(configuration.ks.get("HTTP_DIR"), "ks")

# 从配置文件里获取脚本文件保存地址
script_dir = configuration.script.get("SCRIPT_DIR")

# 从配置文件里获取操作系统安装日志存放路径
os_install_log_dir = configuration.host.get("OS_INSTALL_LOG_DIR")

# 从配置文件里获取操作系统安装可使用的IP范围
os_start_ip = configuration.host.get("OS_START_IP")
os_end_ip = configuration.host.get("OS_END_IP")

# 从配置文件里获取装机网段掩码
subnet_mask = configuration.host.get("SUBNET_MASK")
gateway = configuration.host.get("GATEWAY", "")

HOST_SCHEDULER_BATCH_SIZE = 100


_INSTALL_FIELDS = {
    "host_list", "iso_name", "arch", "ks_name", "script_name", "install_rpm", "gateway", "reuse_host_ip",
}
_INSTALL_HOST_FIELDS = {"bmc_ip", "host_id", "host_ip"}


def _parse_install_request(payload, *, strict_fields=False):
    """Return workflow arguments and an optional HTTP validation error."""
    if strict_fields and payload.keys() - _INSTALL_FIELDS:
        return None, ResUtil.failed("请求包含未知字段")

    params = {key: payload.get(key) for key in _INSTALL_FIELDS}
    error = (
        ISOChecker.check_iso_name(params["iso_name"])
        or ISOChecker.check_iso_arch(params["arch"])
        or KsChecker.check_ks_name(params["ks_name"])
        or InstallChecker.check_host_list(params["host_list"])
        or InstallChecker.check_reuse_host_ip(params["reuse_host_ip"])
    )
    if not error and params["script_name"] not in (None, ""):
        error = ScriptChecker.check_script_name(params["script_name"])
    if not error:
        error = InstallChecker.check_install_rpm(params["install_rpm"])
    if error:
        return None, error

    requested_gateway = params["gateway"]
    if requested_gateway is not None and (
        not isinstance(requested_gateway, str)
        or (requested_gateway != "" and not _is_valid_ipv4(requested_gateway))
    ):
        return None, ResUtil.failed("gateway 必须为空或合法 IPv4 地址")

    hosts = []
    seen_bmc_ips = set()
    seen_host_ids = set()
    for item in params["host_list"]:
        host = item.copy()
        if strict_fields:
            if host.keys() - _INSTALL_HOST_FIELDS:
                return None, ResUtil.failed("主机包含未知字段")
            bmc_ip = host.get("bmc_ip")
            error = HostChecker.check_bmc_ip(bmc_ip)
            if error:
                return None, error
            if bmc_ip in seen_bmc_ips:
                return None, ResUtil.failed("请求中存在重复的 bmc_ip")
            seen_bmc_ips.add(bmc_ip)

        host_id = host.get("host_id")
        if host_id not in (None, ""):
            error = HostChecker.check_host_id(host_id)
            if error:
                return None, error
            host["host_id"] = HostChecker.normalize_host_id(host_id)
            if strict_fields:
                if host["host_id"] in seen_host_ids:
                    return None, ResUtil.failed("请求中存在重复的 host_id")
                seen_host_ids.add(host["host_id"])
        hosts.append(host)

    params["host_list"] = hosts
    if params["reuse_host_ip"] is None:
        params["reuse_host_ip"] = True
    return params, None


def _installation_settings():
    return InstallationSettings(
        ks_dir=ks_dir,
        script_dir=script_dir,
        client_ip=configuration.cobbler_client.get("IP"),
        port=configuration.cobbler_client.get("PORT"),
        subnet_mask=subnet_mask,
        os_start_ip=os_start_ip,
        os_end_ip=os_end_ip,
        rpm_search_timeout=configuration.host.get("RPM_SEARCH_TIMEOUT", 30),
        gateway=gateway,
        check_bmc_connection=configuration.host.get("CHECK_BMC_CONNECTION", 1),
        enable_install_log_check=bool(configuration.host.get("ENABLE_INSTALL_LOG_CHECK", False)),
    )


class AutoInstall(JsonObjectResource):
    """Start OS installation."""

    def post(self):
        params, error = _parse_install_request(request.json, strict_fields=False)
        if error:
            return error
        workflow = InstallationWorkflow(
            _installation_settings(),
            connect_cobbler=lambda timeout=30: RemoteServer(timeout=timeout).get_remote_server(),
            host_store=HostProxy,
            power=IPMIPower(),
        )
        result = workflow.run(**params)
        return ResUtil.success_or_failed(result.code, result.msg, result.data)


class PrecheckInstall(JsonObjectResource):
    """Preview installation prerequisites without starting installation."""

    def post(self):
        params, error = _parse_install_request(request.json, strict_fields=True)
        if error:
            return error
        try:
            workflow = PrecheckInstallWorkflow(
                _installation_settings(),
                connect_cobbler=lambda timeout=InstallCons.PRECHECK_COBBLER_TIMEOUT: (
                    RemoteServer(timeout=timeout).get_remote_server()
                ),
                host_store=HostProxy,
            )
            data = workflow.run(**params)
            return ResUtil.success(InstallCons.PRECHECK_SUCCESS_TIPS, data)
        except PrecheckConcurrencyLimitError as error:
            return ResUtil.success_or_failed(503, error.message)
        except PrecheckDatabaseError as error:
            return ResUtil.success_or_failed(500, error.message)
        except Exception as error:
            LOGGER.error("Installation precheck failed (%s)", type(error).__name__)
            return ResUtil.success_or_failed(500, "预检执行失败")


class CancelInstall(JsonObjectResource):
    """
    Interface for cancelling ongoing os installations.
    Restful API: POST
    """

    def post(self):
        host_list = request.json.get("host_list")
        power_action = request.json.get("power_action")

        check_result = (
            InstallChecker.check_cancel_host_list(host_list)
            or InstallChecker.check_power_action(power_action)
        )
        if check_result:
            return check_result

        for host in host_list:
            if host.get("host_id"):
                host["host_id"] = HostChecker.normalize_host_id(host["host_id"])

        workflow = CancelInstallationWorkflow(
            connect_cobbler=lambda: RemoteServer(timeout=30).get_remote_server(),
            host_store=HostProxy,
            power=IPMIPower(),
        )
        result = workflow.run(
            host_list=host_list,
            power_action="none" if power_action is None else power_action,
        )
        return ResUtil.success_or_failed(result.code, result.msg, result.data)


class Notify(JsonObjectResource):
    """
    Interface for notify.
    Restful API: POST
    """

    def post(self):
        LOGGER.info("start to notify aops-cobbler to update host info.")
        # 获取并校验请求参数
        bmc_ip = request.json.get("bmc_ip")
        service_ip = request.environ.get("REMOTE_ADDR")
        if bmc_ip is not None:
            check_result = HostChecker.check_bmc_ip(bmc_ip)
            if check_result:
                return check_result

        round_id = request.json.get("installation_round")
        try:
            if not isinstance(round_id, str) or str(UUID(round_id)) != round_id:
                raise ValueError()
        except ValueError:
            return ResUtil.failed("installation_round 缺失或格式错误")
        result = request.json.get("result", "success")
        if result not in ("success", "failed"):
            return ResUtil.failed("安装结果无效")
        try:
            with HostProxy() as host_proxy:
                InstallationLifecycle(host_proxy.session).notify(
                    bmc_ip, round_id, service_ip, succeeded=result == "success")
        except InstallationConflict as error:
            return ResUtil.failed(str(error))
        except Exception:
            LOGGER.exception("Failed to persist installation completion")
            return ResUtil.success_or_failed(500, "安装结果保存失败，请重试")
        return ResUtil.success(InstallCons.AUTO_INSTALL_NOTIFY_TIPS)


def host_scheduler():
    with HostProxy() as host_proxy:
        try:
            _check_installation_status(host_proxy)
        finally:
            InstallationLifecycle(host_proxy.session).clean_due(
                lambda: RemoteServer(timeout=30).get_remote_server())


class _InstallLogScan:
    def __init__(self, log_dir):
        self.log_dir = log_dir
        self.checked = False
        self.directory_error = None

    def probe(self, host_name, host_id):
        if self.directory_error is not None:
            return self.directory_error
        if not self.checked:
            self.directory_error = check_install_log_dir(self.log_dir)
            self.checked = True
        if self.directory_error is None:
            result = probe_install_log(self.log_dir, host_name, host_id)
            if not result.is_directory_error:
                if result.status == "error":
                    LOGGER.warning("Cannot probe installation log for host %s: %s", host_id, result.error_type)
                return result
            self.directory_error = result

        LOGGER.warning("Installation log directory unavailable: %s (%s)",
                       self.log_dir, self.directory_error.error_type)
        return self.directory_error


def _check_installation_status(host_proxy):
    LOGGER.info("start to execute scheduled tasks to check if the os has failed to install.")
    settings = configuration.host
    total_minutes = settings["OS_INSTALLED_TIME"]
    if type(total_minutes) is not int:
        raise ValueError("OS_INSTALLED_TIME must be an integer")
    policy = InstallTimeoutPolicy(
        total_timeout_seconds=total_minutes * 60,
        enable_log_check=settings["ENABLE_INSTALL_LOG_CHECK"],
        log_startup_timeout_seconds=settings["INSTALL_LOG_STARTUP_TIMEOUT"],
        log_stall_timeout_seconds=settings["INSTALL_LOG_STALL_TIMEOUT"],
    )
    logs = _InstallLogScan(settings["OS_INSTALL_LOG_DIR"])
    lifecycle = InstallationLifecycle(host_proxy.session)
    after_update_time = None
    after_host_id = None

    while True:
        query_result, hosts = host_proxy.query_hosts_by_status_batch(
            3,
            HOST_SCHEDULER_BATCH_SIZE,
            after_update_time,
            after_host_id,
        )
        if not query_result:
            LOGGER.error("Query installing hosts failed during scheduled task.")
            break
        if not hosts:
            break

        # Preserve the cursor before updates expire and refresh ORM objects.
        # MySQL advances update_time via ON UPDATE CURRENT_TIMESTAMP when a
        # host status changes, which would otherwise move this cursor past
        # unprocessed hosts from the next batch.
        after_update_time = hosts[-1].update_time
        after_host_id = hosts[-1].host_id

        snapshots = [
            (host.host_id, host.installation_round, host.installation_system,
             host.host_name, host.installation_started_at, host.update_time)
            for host in hosts
        ]
        for host_id, round_id, installation_system, host_name, raw_started_at, update_time in snapshots:
            if not round_id:
                LOGGER.error("Legacy installation requires manual cleanup: %s", host_id)
                continue
            if not installation_system:
                LOGGER.error("Missing installation system for host %s (round %s)", host_id, round_id)
                continue
            reference_started_at = raw_started_at or update_time
            if reference_started_at is None:
                LOGGER.error("Missing installation reference time for host %s (round %s)", host_id, round_id)
                continue

            now = datetime.now()
            decision = evaluate_installation_timeout(
                reference_started_at=reference_started_at,
                now=now,
                policy=policy,
                in_preparation=raw_started_at is None,
                probe_log=partial(logs.probe, host_name, host_id),
            )
            if not decision.timed_out:
                continue
            try:
                changed = lifecycle.finish(
                    host_id, round_id, succeeded=False, expected_started_at=raw_started_at,
                    reason=decision.reason)
            except InstallationConflict:
                continue
            except SQLAlchemyError:
                host_proxy.session.rollback()
                LOGGER.exception("Failed to persist installation timeout for host %s (round %s)", host_id, round_id)
                continue

            if changed:
                LOGGER.warning(
                    "Installation timed out for host %s (round %s): reason=%s elapsed=%.1fs idle=%s stale_log_ignored=%s",
                    host_id,
                    round_id,
                    decision.reason,
                    decision.elapsed_seconds,
                    f"{decision.idle_seconds:.1f}s" if decision.idle_seconds is not None else "n/a",
                    decision.stale_log_ignored,
                )
            else:
                LOGGER.debug(
                    "Skipped timeout transition for host %s (round %s): host already finished",
                    host_id,
                    round_id,
                )

        if len(hosts) < HOST_SCHEDULER_BATCH_SIZE:
            break

    LOGGER.info("end to execute scheduled tasks to check if the os has failed to install.")


class QueryInstallProgress(JsonObjectResource):
    allowed_params = set()
    success_message = "Query install progress successfully."

    def post(self):
        params = request.json.copy()
        host_id = params.pop("host_id", None)
        error = HostChecker.check_host_id(host_id)
        if error:
            return error
        if params.keys() - self.allowed_params:
            return ResUtil.failed("请求参数无效")
        host_id = HostChecker.normalize_host_id(host_id)
        try:
            with HostProxy() as proxy:
                host = proxy.session.query(RawHost).filter_by(host_id=host_id).one_or_none()
                if host is None:
                    return ResUtil.failed(HostCons.CHECK_HOST_EXITS_TIPS)
                settings = configuration.host
                data = self.query(proxy.session, host, settings.get("OS_INSTALL_LOG_DIR"),
                                  settings.get("ENABLE_INSTALL_LOG_VIEW", False), params)
                return ResUtil.success(self.success_message, data)
        except ValueError as error:
            return ResUtil.failed(str(error))
        except SQLAlchemyError:
            return ResUtil.success_or_failed(500, HostCons.QUERY_HOST_FAILED_TIPS)

    @staticmethod
    def query(session, host, log_dir, enabled, params):
        return build_install_progress(session, host, log_dir, enabled)


class QueryInstallLog(QueryInstallProgress):
    allowed_params = {"expected_round_id", "expected_file_token", "offset", "limit"}
    success_message = "Query install log successfully."

    @staticmethod
    def query(session, host, log_dir, enabled, params):
        return read_install_log_chunk(host, log_dir, enabled, **params)


class GetInstallLogFile(JsonObjectResource):
    """
    Interface for get os install log file.
    Restful API: POST
    """

    def post(self):
        # 获取请求参数
        if not request.json:
            return ResUtil.failed(InstallCons.CHECK_LOG_FILE_NAME_TIPS)

        log_file_name = request.json.get("log_file_name")
        if not log_file_name or not isinstance(log_file_name, str) or not log_file_name.strip():
            return ResUtil.failed(InstallCons.CHECK_LOG_FILE_NAME_TIPS)

        log_file_name = log_file_name.strip()
        # 防御路径遍历：禁止包含目录分隔符或路径穿越字符
        if os.path.basename(log_file_name) != log_file_name or ".." in log_file_name or "/" in log_file_name or "\\" in log_file_name:
            return ResUtil.failed(InstallCons.CHECK_LOG_FILE_EXITS_TIPS)

        expected_base_dir = os.path.abspath(os_install_log_dir)
        os_install_log_path = os.path.abspath(os.path.join(expected_base_dir, log_file_name + ".log"))

        # 校验解析后的路径是否严格在目标日志目录范围内
        try:
            common = os.path.commonpath([expected_base_dir, os_install_log_path])
            if common != expected_base_dir or os_install_log_path == expected_base_dir:
                return ResUtil.failed(InstallCons.CHECK_LOG_FILE_EXITS_TIPS)
        except ValueError:
            return ResUtil.failed(InstallCons.CHECK_LOG_FILE_EXITS_TIPS)

        # 检查日志文件是否存在
        if not os.path.exists(os_install_log_path) or not os.path.isfile(os_install_log_path):
            return ResUtil.failed(InstallCons.CHECK_LOG_FILE_EXITS_TIPS)

        # 对日志文件进行内存中压缩，避免在磁盘产生临时文件堆积
        zip_buffer = BytesIO()
        with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.write(os_install_log_path, arcname=log_file_name + ".log")
        zip_buffer.seek(0)

        response = send_file(zip_buffer, mimetype="application/octet-stream")
        response.headers['Content-Disposition'] = f'attachment; filename={log_file_name}.zip'
        return response
