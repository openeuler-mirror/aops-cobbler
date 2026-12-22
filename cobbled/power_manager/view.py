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
"""电源查询与控制请求入口。"""

from flask import request

from cobbled.conf import configuration
from cobbled.conf.constant import PowerCons
from cobbled.log.log import LOGGER
from cobbled.power_manager.ipmi import parse_bmc_power_mode
from cobbled.power_manager.service import PowerConcurrencyLimitError, PowerService
from cobbled.util.request_util import JsonObjectResource
from cobbled.util.response_util import ResUtil
from cobbled.util.validate_util import HostChecker


def _host_ids(body, control):
    fields = {"host_list", "action"} if control else {"host_list"}
    if set(body) != fields or (control and body["action"] not in PowerCons.VALID_ACTIONS):
        return None
    hosts = body["host_list"]
    if not isinstance(hosts, list) or not 1 <= len(hosts) <= PowerCons.MAX_BATCH_SIZE:
        return None
    ids = []
    for host in hosts:
        if not isinstance(host, dict) or set(host) != {"host_id"}:
            return None
        host_id = HostChecker.normalize_host_id(host["host_id"])
        if not host_id or host_id in ids:
            return None
        ids.append(host_id)
    return ids


def _handle(control):
    mode, valid = parse_bmc_power_mode(configuration.host.get("BMC_POWER_MODE", "control"))
    if not valid:
        LOGGER.error("Invalid bmc_power_mode configuration")
    if mode == "off" or (control and mode != "control"):
        return ResUtil.success_or_failed(503, "未启用此电源操作")
    body = request.get_json()
    ids = _host_ids(body, control)
    if not ids:
        return ResUtil.failed("电源操作参数无效")
    try:
        service = PowerService()
        client_ip = request.remote_addr or "-"
        if control:
            data = service.control_power(ids, body["action"], client_ip=client_ip)
        else:
            data = service.query_power_status(ids, client_ip=client_ip)
        return ResUtil.success("处理完成", data)
    except PowerConcurrencyLimitError:
        return ResUtil.success_or_failed(503, "电源操作并发数已达上限")
    except Exception as error:
        LOGGER.error("Power request failed type=%s", type(error).__name__)
        return ResUtil.success_or_failed(500, "电源操作处理失败")


class QueryPowerStatus(JsonObjectResource):
    def post(self):
        return _handle(False)


class ControlPower(JsonObjectResource):
    def post(self):
        return _handle(True)
