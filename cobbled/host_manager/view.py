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
Description: Restful APIs for host manager
"""


from io import BytesIO

from flask_restful import Resource
from flask import request, send_file

from cobbled.conf.constant import HostCons
from cobbled.database.host import HOST_INSERT_FIELDS, HostProxy, filter_host_fields
from cobbled.database.table import RawHost
from cobbled.log.log import LOGGER
from cobbled.util.aes_util import AesUtil
from cobbled.util.request_util import JsonObjectResource
from cobbled.util.response_util import ResUtil
from cobbled.util.validate_util import HostChecker


class AddHost(JsonObjectResource):
    """
    Interface for add host.
    Restful API: POST
    """

    def post(self):
        LOGGER.info("start to add host.")
        # 校验请求参数及bmc连通性
        check_result = check_host_params(request.json)
        if check_result:
            return check_result

        if request.json.get("host_id"):
            request.json["host_id"] = HostChecker.normalize_host_id(request.json["host_id"])

        with HostProxy() as host_proxy:
            # 校验是否重复入库
            check_result = check_bmc_ip_duplicated(host_proxy, request.json) or check_host_mac_duplicated(
                host_proxy, request.json)
            if check_result:
                return check_result

            # 数据入库
            if not host_proxy.add_host(request.json):
                return ResUtil.failed(HostCons.ADD_HOST_FAILED_TIPS)

        LOGGER.info("end to add host.")
        return ResUtil.success(HostCons.ADD_HOST_SUCCESS_TIPS)


class BatchAddHost(JsonObjectResource):
    """
    Interface for batch add host.
    Restful API: POST
    """

    def post(self):
        LOGGER.info("start to batch add host.")

        # 获取请求参数
        host_list = request.json.get("host_list")
        check_result = HostChecker.check_host_list(host_list, dict)
        if check_result:
            return check_result

        # 校验通过的hosts
        check_ok_list = []

        # 校验失败或者bmc ip重复或者host_mac重复的hosts，保留原始顺序
        check_failed_list = []

        # 用于入库的host list
        data_list = []

        with HostProxy() as host_proxy:
            valid_hosts = []

            for index, host in enumerate(host_list):
                check_result = check_host_params(host)
                if check_result:
                    host["result"] = "failed"
                    host["reason"] = check_result.json["msg"]
                    check_failed_list.append((index, host))
                    continue
                if host.get("host_id"):
                    host["host_id"] = HostChecker.normalize_host_id(host["host_id"])
                else:
                    # 校验层把空串当缺省，和 HostProxy.add_host 一样移除，
                    # 让模型生成 UUID；否则会写入 host_id='' 并触发启动门禁。
                    host.pop("host_id", None)
                valid_hosts.append((index, host))

            host_ids = {host["host_id"] for _, host in valid_hosts if host.get("host_id")}
            query_result, existing_host_ids = host_proxy.query_existing_host_ids(host_ids)
            if not query_result:
                for index, host in valid_hosts:
                    host["result"] = "failed"
                    host["reason"] = HostCons.QUERY_HOST_FAILED_TIPS
                    check_failed_list.append((index, host))
                check_failed_list.sort(key=lambda item: item[0])
                return ResUtil.failed(
                    HostCons.BATCH_ADD_HOST_FAILED_TIPS,
                    {"result": [host for _, host in check_failed_list]})

            # 归一化后大小写变体会落到同一主键上：批内及库内重复都要单条标记，
            # 否则 add_batch 整体回滚且失败原因不可见。
            seen_host_ids = set()
            deduped_hosts = []
            for index, host in valid_hosts:
                host_id = host.get("host_id")
                if host_id:
                    if host_id in seen_host_ids or host_id in existing_host_ids:
                        host["result"] = "failed"
                        host["reason"] = HostCons.HOST_ID_DUPLICATED_TIPS
                        check_failed_list.append((index, host))
                        continue
                    seen_host_ids.add(host_id)
                deduped_hosts.append((index, host))
            valid_hosts = deduped_hosts

            query_result, existing_hosts = host_proxy.query_existing_identities(
                {host["bmc_ip"] for _, host in valid_hosts},
                {host["host_mac"] for _, host in valid_hosts})
            if not query_result:
                for index, host in valid_hosts:
                    host["result"] = "failed"
                    host["reason"] = HostCons.QUERY_HOST_FAILED_TIPS
                    check_failed_list.append((index, host))
                check_failed_list.sort(key=lambda item: item[0])
                return ResUtil.failed(
                    HostCons.BATCH_ADD_HOST_FAILED_TIPS,
                    {"result": [host for _, host in check_failed_list]})

            existing_bmc_ips = {host.bmc_ip for host in existing_hosts}
            existing_host_macs = {host.host_mac.lower() for host in existing_hosts}
            bmc_ips = set()
            host_macs = set()

            for index, host in valid_hosts:
                host_mac = host["host_mac"].lower()
                if host_mac in host_macs or host_mac in existing_host_macs:
                    host["result"] = "failed"
                    host["reason"] = HostCons.HOST_MAC_DUPLICATED_TIPS
                    check_failed_list.append((index, host))
                    continue

                if host["bmc_ip"] in bmc_ips or host["bmc_ip"] in existing_bmc_ips:
                    host["result"] = "failed"
                    host["reason"] = HostCons.BMC_IP_DUPLICATED_TIPS
                    check_failed_list.append((index, host))
                    continue

                bmc_passwd = host["bmc_passwd"]
                host["bmc_passwd"] = AesUtil.encrypt(bmc_passwd)
                host["host_mac"] = host_mac
                data_list.append(RawHost(**filter_host_fields(host, HOST_INSERT_FIELDS, context="add_host_batch")))

                host["result"] = "succeed"
                host["reason"] = ""
                host["bmc_passwd"] = bmc_passwd
                bmc_ips.add(host["bmc_ip"])
                host_macs.add(host_mac)
                check_ok_list.append(host)

            check_failed_list.sort(key=lambda item: item[0])
            check_failed_list = [host for _, host in check_failed_list]

            # 数据批量入库
            result = host_proxy.add_host_batch(data_list)
            if result:
                LOGGER.info(f"batch add host {[host['bmc_ip'] for host in check_ok_list]}succeed")
                return ResUtil.success(
                    HostCons.BATCH_ADD_HOST_SUCCESS_TIPS,
                    {"result": check_failed_list + check_ok_list})

            for host in check_ok_list:
                host["result"] = "failed"
                host["reason"] = HostCons.ADD_HOST_FAILED_TIPS
            return ResUtil.failed(
                HostCons.BATCH_ADD_HOST_FAILED_TIPS,
                {"result": check_failed_list + check_ok_list})


class UpdateHost(JsonObjectResource):
    """
    Interface for update host.
    Restful API: POST
    """

    def post(self):
        LOGGER.info("start to update host.")
        # 校验请求参数及bmc连通性
        check_result = HostChecker.check_host_id(request.json.get("host_id")) or HostChecker.check_host_status(
            request.json.get("status")) or check_host_params(request.json)
        if check_result:
            return check_result

        request.json["host_id"] = HostChecker.normalize_host_id(request.json.get("host_id"))

        with HostProxy() as host_proxy:
            # 校验host是否存在
            query_result, hosts = host_proxy.query_host_by_host_id(request.json.get("host_id"))
            if not query_result:
                return ResUtil.failed(HostCons.QUERY_HOST_FAILED_TIPS)

            if not hosts:
                return ResUtil.failed(HostCons.CHECK_HOST_EXITS_TIPS)

            # 校验是否重复入库
            check_result = check_bmc_ip_duplicated(host_proxy, request.json) or check_host_mac_duplicated(
                host_proxy, request.json)
            if check_result:
                return check_result

            if hosts[0].bmc_passwd != request.json.get("bmc_passwd"):
                request.json["bmc_passwd"] = AesUtil.encrypt(request.json["bmc_passwd"])

            # MAC转为小写，避免大小写差异导致重复校验失效
            if request.json.get("host_mac"):
                request.json["host_mac"] = request.json["host_mac"].lower()

            if not host_proxy.update_host_info(request.json):
                return ResUtil.failed(HostCons.UPDATE_HOST_FAILED_TIPS)

        LOGGER.info("end to update host.")
        return ResUtil.success(HostCons.UPDATE_HOST_SUCCESS_TIPS)


class DeleteHost(JsonObjectResource):
    """
    Interface for delete host.
    Restful API: POST
    """

    def post(self):
        LOGGER.info("start to delete host.")
        # 校验请求参数
        host_list = request.json.get("host_list")
        check_result = HostChecker.check_host_list(host_list)
        if check_result:
            return check_result

        for index, host_id in enumerate(host_list):
            check_result = HostChecker.check_host_id(host_id)
            if check_result:
                return check_result
            host_list[index] = HostChecker.normalize_host_id(host_id)

        with HostProxy() as host_proxy:
            if not host_proxy.delete_host(host_list):
                return ResUtil.failed(HostCons.DELETE_HOST_FAILED_TIPS)

        LOGGER.info("end to delete host.")
        return ResUtil.success(HostCons.DELETE_HOST_SUCCESS_TIPS)


class QueryHosts(JsonObjectResource):
    """
    Interface for query hosts.
    Restful API: POST
    """

    def post(self):
        LOGGER.info("start to query hosts.")
        # 校验请求参数
        page_no = request.json.get("page_no")
        page_size = request.json.get("page_size")
        check_result = (
            HostChecker.check_page_no_and_page_size(page_no, page_size)
            or HostChecker.check_query_filters(request.json)
        )
        if check_result:
            return check_result

        if request.json.get("host_id"):
            # 过滤字段只要求是字符串；非法值保留原样交给查询，返回空结果而非 400。
            normalized_host_id = HostChecker.normalize_host_id(request.json["host_id"])
            if normalized_host_id is not None:
                request.json["host_id"] = normalized_host_id

        with HostProxy() as host_proxy:
            query_result, result = host_proxy.query_hosts(request.json)
        if not query_result:
            return ResUtil.failed(HostCons.QUERY_HOST_FAILED_TIPS, result)

        LOGGER.info("end to query hosts.")
        return ResUtil.success(HostCons.QUERY_HOST_SUCCESS_TIPS, result)


class GetHostTemplateFile(Resource):
    """
    Interface for get host template file.
    Restful API: GET
    """

    def get(self):
        """
            download host template file
            Returns: BytesIO
            """
        file = BytesIO()
        file.write(HostCons.HOST_TEMPLATE_FILE_CONTENT.encode('utf-8'))
        file.seek(0)
        response = send_file(file, mimetype="application/octet-stream")
        response.headers['Content-Disposition'] = 'attachment; filename=template.csv'
        return response


def check_host_params(data):
    return (HostChecker.check_host_name(data.get("host_name"))
            or HostChecker.check_host_mac(data.get("host_mac"))
            or check_optional_host_fields(data)
            or HostChecker.check_bmc(data))


def check_optional_host_fields(data):
    """Validate host fields the add payload may set besides name, mac and bmc."""
    # status is numeric: only an absent key/None means "use the column default",
    # an empty string is not a valid value. The string fields treat "" as absent.
    checks = (
        ("host_id", HostChecker.check_host_id, True),
        ("status", HostChecker.check_host_status, False),
        ("host_ip", HostChecker.check_host_ip, True),
    )
    for field, check, empty_is_absent in checks:
        value = data.get(field)
        if value is None or (empty_is_absent and value == ""):
            continue
        check_result = check(value)
        if check_result:
            return check_result


def _is_same_host_id(stored_host_id, requested_host_id):
    """Compare IDs in canonical form so legacy uppercase/padded rows still match."""
    if requested_host_id is None:
        return False
    canonical_stored = HostChecker.normalize_host_id(str(stored_host_id))
    canonical_requested = HostChecker.normalize_host_id(str(requested_host_id))
    return canonical_stored is not None and canonical_stored == canonical_requested


def check_bmc_ip_duplicated(host_proxy, params):
    query_result, hosts = host_proxy.query_host_by_bmc_ip(params.get("bmc_ip"))
    if not query_result:
        return ResUtil.failed(HostCons.QUERY_HOST_FAILED_TIPS)

    if hosts and not _is_same_host_id(hosts[0].host_id, params.get("host_id")):
        return ResUtil.failed(HostCons.BMC_IP_DUPLICATED_TIPS)


def check_host_mac_duplicated(host_proxy, params):
    query_result, hosts = host_proxy.query_host_by_mac(params.get("host_mac"))
    if not query_result:
        return ResUtil.failed(HostCons.QUERY_HOST_FAILED_TIPS)

    if hosts and not _is_same_host_id(hosts[0].host_id, params.get("host_id")):
        return ResUtil.failed(HostCons.HOST_MAC_DUPLICATED_TIPS)
