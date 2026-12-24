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
Description:
"""


import math
import os

from sqlalchemy import and_, asc, exists, func, or_
from sqlalchemy.exc import SQLAlchemyError

from cobbled.database.proxy import MysqlProxy
from cobbled.database.table import RawHost, InstallationCleanup, InstallationEvent
from cobbled.log.log import LOGGER
from cobbled.util.aes_util import AesUtil
from cobbled.util.validate_util import HostChecker, is_empty_query_filter


# 门禁通过后，DB 层已确认所有 host_id 为规范形态，delete_host 可跳过兼容探测。
_canonical_host_ids_verified = False

# Client-writable columns for a host. created_time and update_time are excluded
# because the MySQL DDL supplies their defaults. installation_* columns are
# managed by InstallationLifecycle instead of the host API. The list is kept
# explicit so a new RawHost column does not become client-writable by accident.
# host_id is optional because the model generates it.
HOST_INSERT_FIELDS = frozenset({
    "host_id",
    "host_name",
    "bmc_ip",
    "bmc_user_name",
    "bmc_passwd",
    "host_ip",
    "status",
    "host_mac",
})

# host_id is the lookup key for updates, never a column to rewrite.
HOST_UPDATE_FIELDS = HOST_INSERT_FIELDS - {"host_id"}

# The API layer validates these before calling the proxy; checking again here
# keeps direct callers from turning a missing field into a KeyError.
HOST_REQUIRED_FIELDS = frozenset({
    "host_name",
    "bmc_ip",
    "bmc_user_name",
    "bmc_passwd",
    "host_mac",
})


def filter_host_fields(data: dict, allowed_fields: frozenset, *,
                       context: str = "host write", ignored_fields: frozenset = frozenset()) -> dict:
    """Return only the write fields accepted for a host operation."""
    dropped_fields = sorted(set(data) - allowed_fields - ignored_fields)
    if dropped_fields:
        LOGGER.debug("Ignoring non-writable fields for %s: %s", context, dropped_fields)
    return {key: value for key, value in data.items() if key in allowed_fields}


class NonCanonicalHostIdError(RuntimeError):
    """Deterministic startup failure: stored host_id values are not canonical."""


def ensure_canonical_host_ids():
    """Refuse to serve while legacy non-canonical host_id rows remain."""
    global _canonical_host_ids_verified
    if os.environ.get("AOPS_SKIP_HOST_ID_GATE") == "1":
        LOGGER.warning("AOPS_SKIP_HOST_ID_GATE=1: skipping host_id canonicalization check")
        return
    try:
        with HostProxy() as host_proxy:
            for model in (RawHost, InstallationCleanup):
                # 流式读取并在首个非法值处退出，避免每个 worker 把整列载入内存。
                for row in host_proxy.session.query(model.host_id).yield_per(1000):
                    normalized = HostChecker.normalize_host_id(row.host_id)
                    if normalized is not None and normalized == row.host_id:
                        continue
                    raise NonCanonicalHostIdError(
                        "aops-cobbler refuses to start: {table} has a non-canonical "
                        "host_id value {value!r}. Run "
                        "database/migrations/003-normalize-host-ids.sql before "
                        "starting the service.".format(
                            table=model.__tablename__, value=row.host_id))
        _canonical_host_ids_verified = True
    except RuntimeError:
        raise
    except SQLAlchemyError as error:
        raise RuntimeError(
            "aops-cobbler cannot verify host_id canonicalization because the "
            "database is unavailable ({error}). Check the [mysql] configuration "
            "and run database/migrations/003-normalize-host-ids.sql before "
            "starting the service.".format(error=error)) from error


class HostProxy(MysqlProxy):
    """
    Host related table operation
    """

    def add_host(self, params) -> bool:
        """
        add host to table

        Args:
            params(dict): parameter

        Returns:
            bool: True or False
        """
        host_data = filter_host_fields(params, HOST_INSERT_FIELDS, context="add_host")
        if not host_data.get("host_id"):
            host_data.pop("host_id", None)
        else:
            # 写入侧兜底：即使绕过 view 层，也不能把非规范 host_id 落库。
            host_data["host_id"] = HostChecker.normalize_host_id(host_data["host_id"])
            if host_data["host_id"] is None:
                LOGGER.error("Invalid host_id supplied to add_host")
                return False
        invalid_fields = sorted(
            field for field in HOST_REQUIRED_FIELDS
            if not isinstance(host_data.get(field), str) or not host_data[field]
        )
        if invalid_fields:
            LOGGER.error("Host data has missing or invalid required fields: %s", invalid_fields)
            return False

        host_data["bmc_passwd"] = AesUtil.encrypt(host_data["bmc_passwd"])
        # MAC转为小写，避免大小写差异导致重复校验失效
        host_data["host_mac"] = host_data["host_mac"].lower()
        return self.insert(RawHost, host_data)

    def add_host_batch(self, host_list) -> bool:
        """
        Add host to the table in batches

        Args:
            host_list: list of host object

        Returns:
            bool: True or False
        """
        for host in host_list:
            if not host.host_id:
                # 与 add_host 一致：空串按缺省处理，交给模型生成 UUID。
                host.host_id = None
                continue
            normalized = HostChecker.normalize_host_id(host.host_id)
            if normalized is None:
                LOGGER.error("Invalid host_id supplied to add_host_batch")
                return False
            host.host_id = normalized
        return self.add_batch(host_list)

    @staticmethod
    def _build_query_host_filters(params: dict) -> list:
        filters = []
        for field, column in (
            ("host_id", RawHost.host_id),
            ("host_name", RawHost.host_name),
            ("bmc_ip", RawHost.bmc_ip),
            ("host_ip", RawHost.host_ip),
        ):
            value = params.get(field)
            if not is_empty_query_filter(value):
                filters.append(column == value)

        host_mac = params.get("host_mac")
        if not is_empty_query_filter(host_mac):
            filters.append(func.lower(RawHost.host_mac) == host_mac.lower())

        status = params.get("status")
        if not is_empty_query_filter(status):
            items = status if isinstance(status, list) else [status]
            statuses = list(dict.fromkeys(items))
            filters.append(RawHost.status.in_(statuses))

        cleanup_state = params.get("cleanup_state")
        if not is_empty_query_filter(cleanup_state):
            items = cleanup_state if isinstance(cleanup_state, list) else [cleanup_state]
            states = list(dict.fromkeys(items))
            cleanup_conditions = []
            if "none" in states:
                cleanup_conditions.append(
                    ~exists().where(InstallationCleanup.host_id == RawHost.host_id)
                )
            row_states = [state for state in states if state != "none"]
            if row_states:
                cleanup_conditions.append(
                    exists().where(and_(
                        InstallationCleanup.host_id == RawHost.host_id,
                        InstallationCleanup.state.in_(row_states),
                    ))
                )
            if len(cleanup_conditions) == 1:
                filters.append(cleanup_conditions[0])
            elif cleanup_conditions:
                filters.append(or_(*cleanup_conditions))

        keyword = params.get("keyword")
        if isinstance(keyword, str):
            trimmed = keyword.strip()
            if trimmed:
                filters.append(or_(
                    RawHost.host_name.icontains(trimmed, autoescape=True, escape="!"),
                    RawHost.bmc_ip.icontains(trimmed, autoescape=True, escape="!"),
                    RawHost.host_ip.icontains(trimmed, autoescape=True, escape="!"),
                    RawHost.host_mac.icontains(trimmed, autoescape=True, escape="!"),
                ))

        return filters

    def query_hosts(self, params: dict):
        """
        Query hosts from table

        Args:
            params(dict): query condition

        Returns:
            bool: query succeed or fail
        """
        page_no = int(params.get("page_no"))
        page_size = int(params.get("page_size"))
        result = {"host_infos": [], "total_count": 0, "total_page": 0}

        filters = self._build_query_host_filters(params)

        query_result, total_count = self.count(RawHost.host_id, filters)
        if not query_result or total_count == 0:
            return query_result, result

        # 如果传递过来的页数大于实际页数，则返回空集合
        if page_no > math.ceil(total_count / page_size):
            result["total_count"] = total_count
            result["total_page"] = math.ceil(total_count / page_size)
            return True, result

        query_result, hosts = self.select(
            RawHost,
            filters,
            page_no,
            page_size,
            order_by=RawHost.update_time if hasattr(RawHost, "update_time") else RawHost.host_id)
        if not query_result:
            return query_result, result

        try:
            cleanup_by_host = {task.host_id: task for task in self.session.query(InstallationCleanup)
                               .filter(InstallationCleanup.host_id.in_([host.host_id for host in hosts])).all()}
        except SQLAlchemyError as error:
            LOGGER.error(error)
            self.session.rollback()
            return False, result
        for host in hosts:
            cleanup = cleanup_by_host.get(host.host_id)
            host_info = {
                "host_id": host.host_id,
                "installation_round": host.installation_round,
                "cleanup": {
                    "state": cleanup.state if cleanup else "none",
                    "failures": cleanup.failures if cleanup else 0,
                    "next_attempt_at": cleanup.next_attempt_at.isoformat() if cleanup and cleanup.next_attempt_at else None,
                    "last_error": cleanup.last_error if cleanup else None,
                },
                "host_name": host.host_name,
                "bmc_ip": host.bmc_ip,
                "bmc_user_name": host.bmc_user_name,
                "bmc_passwd": host.bmc_passwd,
                "host_ip": host.host_ip,
                "created_time": host.created_time.isoformat() if getattr(host, "created_time", None) else None,
                "status": host.status,
                "host_mac": host.host_mac
            }
            result['host_infos'].append(host_info)

        result["total_count"] = total_count
        result["total_page"] = math.ceil(total_count / page_size)

        LOGGER.info("query hosts info succeed")
        return True, result

    def query_hosts_with_cleanup(self, bmc_ips, host_ids):
        """Fetch both identifiers and their cleanup state without taking locks."""
        filters = []
        if bmc_ips:
            filters.append(RawHost.bmc_ip.in_(bmc_ips))
        if host_ids:
            filters.append(RawHost.host_id.in_(host_ids))
        if not filters:
            return True, ([], {})
        try:
            hosts = self.session.query(RawHost).filter(or_(*filters)).all()
            if not hosts:
                return True, ([], {})
            tasks = self.session.query(InstallationCleanup).filter(
                InstallationCleanup.host_id.in_([host.host_id for host in hosts])).all()
            return True, (hosts, {task.host_id: task for task in tasks})
        except SQLAlchemyError:
            self.session.rollback()
            return False, ([], {})

    def query_occupied_host_ips(self):
        """Keep every owner, including duplicate historical assignments."""
        try:
            rows = self.session.query(RawHost.host_id, RawHost.host_ip).filter(
                RawHost.host_ip.isnot(None), RawHost.host_ip != "").all()
            return True, [(host_id, ip) for host_id, ip in rows]
        except SQLAlchemyError:
            self.session.rollback()
            return False, []

    def query_host_by_bmc_ip(self, bmc_ip: str):
        """
        Get host info from table by bmc ip

        Args:
            bmc_ip(str): query condition

        Returns:
            bool: query succeed or fail
        """
        return self.select(RawHost, {RawHost.bmc_ip == bmc_ip})

    def query_host_by_host_id(self, host_id: str):
        """
        Get host info from table by host id

        Args:
            host_id(str): query condition

        Returns:
            bool: query succeed or fail
        """
        return self.select(RawHost, {RawHost.host_id == host_id})

    def query_host_by_status(self, status: int):
        """
        Get host info from table by status

        Args:
            status(int): query condition

        Returns:
            bool: query succeed or fail
        """
        return self.select(RawHost, {RawHost.status == status})

    def query_hosts_by_status_batch(self, status: int, batch_size: int,
                                    after_update_time=None, after_host_id=None):
        """Query a stable batch of hosts using a keyset cursor."""
        filters = [
            RawHost.status == status,
            RawHost.update_time.isnot(None),
        ]
        if after_update_time is not None and after_host_id is not None:
            filters.append(or_(
                RawHost.update_time > after_update_time,
                and_(RawHost.update_time == after_update_time,
                     RawHost.host_id > after_host_id),
            ))

        try:
            hosts = (self.session.query(RawHost)
                     .filter(*filters)
                     .order_by(asc(RawHost.update_time), asc(RawHost.host_id))
                     .limit(batch_size)
                     .all())
            return True, hosts
        except SQLAlchemyError as error:
            LOGGER.error(error)
            return False, []

    def query_host_by_mac(self, host_mac: str):
        """
        Get host info from table by host mac

        Args:
            host_mac(str): query condition

        Returns:
            bool: query succeed or fail
        """
        return self.select(RawHost, {RawHost.host_mac == host_mac.lower()})

    def query_host_by_host_ip(self, host_ip: str):
        """
        Get host info from table by host ip

        Args:
            host_ip(str): query condition

        Returns:
            bool: query succeed or fail
        """
        return self.select(RawHost, {RawHost.host_ip == host_ip})

    def query_existing_host_ids(self, host_ids: set):
        """Return the subset of host_ids that already exists in the table."""
        if not host_ids:
            return True, set()
        try:
            rows = self.session.query(RawHost.host_id).filter(
                RawHost.host_id.in_(host_ids)).all()
            return True, {row.host_id for row in rows}
        except SQLAlchemyError as error:
            LOGGER.error(error)
            self.session.rollback()
            return False, set()

    def query_existing_identities(self, bmc_ips: set, host_macs: set):
        """Query existing BMC IPs and host MACs in one database round trip."""
        if not bmc_ips and not host_macs:
            return True, []

        host_macs = {host_mac.lower() for host_mac in host_macs}
        try:
            hosts = (self.session.query(RawHost.bmc_ip, RawHost.host_mac)
                     .filter(or_(RawHost.bmc_ip.in_(bmc_ips),
                                 RawHost.host_mac.in_(host_macs)))
                     .all())
            return True, hosts
        except SQLAlchemyError as error:
            LOGGER.error(error)
            return False, []

    def delete_host(self, host_list: list):
        """
        Delete host from table

        Args:
            host_list(list): delete condition

        Returns:
            bool: delete succeed or fail
        """
        try:
            hosts = (self.session.query(RawHost).filter(RawHost.host_id.in_(host_list))
                     .order_by(RawHost.host_id).with_for_update().all())
            missing = {value for value in set(host_list) - {host.host_id for host in hosts}
                       if isinstance(value, str)}
            if missing and not _canonical_host_ids_verified:
                # 区分两种未命中：按规范 id 漏掉的历史非规范行必须失败；
                # 确实已删除的 id 保持 DELETE 幂等，不破坏重复删除语义。
                # 用 lower() 覆盖全大写/混合大小写历史值（列是 utf8mb4_bin，
                # 单纯 .upper() 会漏掉大小写混合的写法）；仅在未命中时补一次查询。
                legacy = (self.session.query(RawHost.host_id)
                          .filter(func.lower(RawHost.host_id).in_(missing))
                          .first())
                if legacy is not None:
                    LOGGER.warning(
                        "Delete missed legacy non-canonical host_id %r for %s; "
                        "run database/migrations/003-normalize-host-ids.sql",
                        legacy.host_id, sorted(missing))
                    self.session.rollback()
                    return False
            if any(self._installation_busy(host) for host in hosts):
                self.session.rollback()
                return False
            self.session.query(InstallationCleanup).filter(
                InstallationCleanup.host_id.in_(host_list)).delete(synchronize_session=False)
            self.session.query(InstallationEvent).filter(
                InstallationEvent.host_id.in_(host_list)).delete(synchronize_session=False)
            self.session.query(RawHost).filter(RawHost.host_id.in_(host_list)).delete(synchronize_session=False)
            self.session.commit()
            return True
        except SQLAlchemyError:
            self.session.rollback()
            return False

    def update_host_info(self, update_info: dict) -> bool:
        """
        update host info to host table

        Args:
            update_info(dict): e.g
                {
                    "host_id": host_id,
                    "host_name": "new_host_name",
                    ...
                }

        Returns:
            str: True or False
        """
        update_data = filter_host_fields(
            update_info, HOST_UPDATE_FIELDS,
            context="update_host_info", ignored_fields={"host_id"})
        try:
            host = (self.session.query(RawHost).filter_by(host_id=update_info.get("host_id"))
                    .populate_existing().with_for_update().one_or_none())
            if host is None or self._installation_busy(host):
                self.session.rollback()
                return False
            # 已管理的轮次只能由收尾模块修改安装状态。
            if host.installation_round and "status" in update_info and update_info["status"] != host.status:
                self.session.rollback()
                return False
            for key, value in update_data.items():
                setattr(host, key, value)
            self.session.commit()
            return True
        except SQLAlchemyError:
            self.session.rollback()
            return False

    def _installation_busy(self, host):
        task = (self.session.query(InstallationCleanup).filter_by(host_id=host.host_id)
                .populate_existing().with_for_update().one_or_none())
        return bool((host.installation_round and host.status == 3) or
                    (task is not None and task.state != "done"))
