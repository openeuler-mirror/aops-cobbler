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
"""串行处理一批主机，控制命令下发期间与装机流程互斥。"""

import ipaddress
import threading
import time

from sqlalchemy.exc import SQLAlchemyError

from cobbled.conf.constant import PowerCons
from cobbled.database.host import HostProxy
from cobbled.database.table import InstallationCleanup, RawHost
from cobbled.log.log import LOGGER
from cobbled.power_manager.ipmi import IpmiClient
from cobbled.util.aes_util import AesUtil


_SEMAPHORE = threading.Semaphore(PowerCons.MAX_CONCURRENCY)
_PRECONDITIONS = {
    ("power_on", "on"): "ALREADY_ON",
    ("power_soft", "off"): "ALREADY_OFF",
    ("power_off", "off"): "ALREADY_OFF",
    ("power_reset", "off"): "RESET_REQUIRES_ON",
}
_REASONS = {
    "HOST_NOT_FOUND": "主机不存在",
    "CREDENTIAL_ERROR": "BMC 凭据无效或无法解密",
    "DB_ERROR": "数据库访问失败",
    "BUSY": "主机正被其他操作占用",
    "INSTALLING": "主机正在装机",
    "CLEANUP_PENDING": "装机配置尚未清理完成",
    "ALREADY_ON": "主机已开机",
    "ALREADY_OFF": "主机已关机",
    "RESET_REQUIRES_ON": "只有开机状态才能重启",
    "BATCH_DEADLINE": "批次剩余时间不足",
}


class PowerConcurrencyLimitError(Exception):
    """进程内并发名额已满。"""


def _result(result, code=None, state="unknown", reason=None):
    return {"result": result, "power_state": state, "reason_code": code,
            "reason": reason or _REASONS.get(code)}


def _snapshot(host):
    return host.bmc_ip, host.bmc_user_name, host.bmc_passwd


class PowerService:
    def __init__(self, host_store=HostProxy, ipmi_client=None, semaphore=None,
                 monotonic_func=time.monotonic, decrypt_func=AesUtil.decrypt_stored):
        self.host_store = host_store
        self.ipmi = ipmi_client if ipmi_client is not None else IpmiClient()
        self.semaphore = semaphore if semaphore is not None else _SEMAPHORE
        self.monotonic = monotonic_func
        self.decrypt = decrypt_func

    def query_power_status(self, host_ids, *, client_ip="-"):
        return self._batch(host_ids, None, client_ip)

    def control_power(self, host_ids, action, *, client_ip="-"):
        if action not in PowerCons.VALID_ACTIONS:
            raise ValueError("Invalid power action")
        return self._batch(host_ids, action, client_ip)

    def _batch(self, host_ids, action, client_ip):
        if not self.semaphore.acquire(blocking=False):
            raise PowerConcurrencyLimitError()
        try:
            deadline = self.monotonic() + PowerCons.BATCH_BUDGET_SECONDS
            results = []
            for host_id in host_ids:
                start = self.monotonic()
                try:
                    if action is None:
                        item = self._query(host_id, deadline)
                    else:
                        item = self._control(host_id, action, deadline)
                except SQLAlchemyError as error:
                    orig = getattr(error, "orig", None)
                    if action and getattr(orig, "args", ())[:1] == (3572,):
                        item = _result("skipped", "BUSY")
                    else:
                        LOGGER.error("Power database error host_id=%s type=%s", host_id, type(error).__name__)
                        item = _result("failed", "DB_ERROR")
                if action is None:
                    item.setdefault("bmc_check", "unknown")
                item["host_id"] = host_id
                results.append(item)
                LOGGER.info("power_audit client_ip=%s host_id=%s action=%s result=%s reason_code=%s duration_ms=%d",
                            client_ip, host_id, action or "query_status", item["result"],
                            item["reason_code"] or "-", int((self.monotonic() - start) * 1000))
            return results
        finally:
            self.semaphore.release()

    def _credentials(self, ip, user, stored):
        try:
            password = self.decrypt(stored)
        except Exception:
            return None
        if any(not isinstance(value, str) or not value or len(value) > 128 or "\0" in value
               for value in (ip, user, password)):
            return None
        try:
            ipaddress.IPv4Address(ip)
        except ValueError:
            return None
        return ip, user, password

    def _query(self, host_id, deadline):
        if self.monotonic() >= deadline:
            return _result("skipped", "BATCH_DEADLINE")
        with self.host_store() as store:
            host = store.session.query(RawHost).filter_by(host_id=host_id).one_or_none()
            if host is None:
                return _result("failed", "HOST_NOT_FOUND")
            snapshot = _snapshot(host)
        credentials = self._credentials(*snapshot)
        if credentials is None:
            return _result("failed", "CREDENTIAL_ERROR")
        remaining = deadline - self.monotonic()
        if remaining <= 0:
            return _result("skipped", "BATCH_DEADLINE")
        outcome = self.ipmi.query_status(*credentials, timeout=min(PowerCons.SINGLE_CALL_TIMEOUT, remaining))
        item = _result("succeed" if outcome.ok else "failed", outcome.reason_code,
                       outcome.power_state, outcome.reason)
        item["bmc_check"] = outcome.bmc_check
        return item

    def _control(self, host_id, action, deadline):
        if deadline - self.monotonic() < PowerCons.MIN_WRITE_BUDGET_SECONDS:
            return _result("skipped", "BATCH_DEADLINE")
        with self.host_store() as store:
            session = store.session
            try:
                host = (session.query(RawHost).filter_by(host_id=host_id)
                        .with_for_update(nowait=True).one_or_none())
                task = (session.query(InstallationCleanup).filter_by(host_id=host_id)
                        .with_for_update(nowait=True).one_or_none())
                if host is None:
                    return _result("failed", "HOST_NOT_FOUND")
                if host.status == 3:
                    return _result("skipped", "INSTALLING")
                if task is not None and task.state != "done":
                    return _result("skipped", "CLEANUP_PENDING")
                return self._control_locked(host, action, deadline)
            finally:
                session.rollback()

    def _control_locked(self, host, action, deadline):
        if deadline - self.monotonic() < PowerCons.MIN_WRITE_BUDGET_SECONDS:
            return _result("skipped", "BATCH_DEADLINE")
        credentials = self._credentials(*_snapshot(host))
        if credentials is None:
            return _result("failed", "CREDENTIAL_ERROR")
        if deadline - self.monotonic() < PowerCons.MIN_WRITE_BUDGET_SECONDS:
            return _result("skipped", "BATCH_DEADLINE")
        query = self.ipmi.query_status(*credentials, timeout=PowerCons.SINGLE_CALL_TIMEOUT)
        state = query.power_state
        if not query.ok:
            return _result("failed", query.reason_code, state, query.reason)
        skip = _PRECONDITIONS.get((action, state))
        if skip:
            return _result("skipped", skip, state)
        if deadline - self.monotonic() < PowerCons.MIN_WRITE_BUDGET_SECONDS:
            return _result("skipped", "BATCH_DEADLINE", state)
        outcome = self.ipmi.control(*credentials, action, timeout=PowerCons.SINGLE_CALL_TIMEOUT)
        return _result(outcome.result, outcome.reason_code, state, outcome.reason)
