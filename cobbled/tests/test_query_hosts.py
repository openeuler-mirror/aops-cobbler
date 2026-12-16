# ******************************************************************************
# Copyright (c) iSoftStone Technologies Co., Ltd. 2023-2024. All rights reserved.
# licensed under the Mulan PSL v2.
# You can use this software according to the terms and conditions of the Mulan PSL v2.
# You may obtain a copy of Mulan PSL v2 at:
#     http://license.coscl.org.cn/MulanPSL2
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FIT FOR A PARTICULAR
# PURPOSE.
# See the Mulan PSL v2 for more details.
# ******************************************************************************/
"""
Description: unit tests for QueryHosts resource in host_manager/view.py
"""

import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch

from flask import Flask
from flask_restful import Api
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import QueuePool

from cobbled.conf.constant import HostCons, RouteCons
from cobbled.database.host import HostProxy
from cobbled.database.proxy import MysqlProxy
from cobbled.database.table import Base, InstallationCleanup, RawHost
from cobbled.host_manager import view
from cobbled.host_manager.view import QueryHosts
from cobbled.util.response_util import ResUtil
from cobbled.util.validate_util import HostChecker


class TestQueryHosts(unittest.TestCase):
    """Tests for QueryHosts.post interface."""

    def setUp(self):
        self.app = Flask(__name__)
        self.api = Api(self.app)
        self.api.add_resource(QueryHosts, RouteCons.QUERY_HOSTS)
        self.client = self.app.test_client()
        self.app_context = self.app.app_context()
        self.app_context.push()

    def tearDown(self):
        self.app_context.pop()

    @staticmethod
    def _valid_query_payload(**overrides):
        payload = {
            "page_no": 1,
            "page_size": 10,
        }
        payload.update(overrides)
        return payload

    # =========================================================================
    # 1. 请求体格式校验 (JsonObjectResource 拦截)
    # =========================================================================

    def test_post_via_client_rejects_non_dict_body(self):
        """测试非 JSON 对象请求体（如列表、字符串、数字）被 JsonObjectResource 拦截."""
        invalid_bodies = (
            [{"page_no": 1, "page_size": 10}],
            "plain string",
            123,
            True,
        )
        for body in invalid_bodies:
            with self.subTest(body=body):
                response = self.client.post(RouteCons.QUERY_HOSTS, json=body)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json["code"], 400)
                self.assertEqual(response.json["msg"], "Request body must be a JSON object.")

    def test_post_via_client_preserves_flask_errors_for_invalid_json_requests(self):
        """测试空请求体与非 JSON Content-Type 请求的错误处理."""
        empty_response = self.client.post(
            RouteCons.QUERY_HOSTS, data="", content_type="application/json")
        self.assertEqual(empty_response.status_code, 400)

        content_type_response = self.client.post(
            RouteCons.QUERY_HOSTS, data="{}", content_type="text/plain")
        self.assertEqual(content_type_response.status_code, 415)

    # =========================================================================
    # 2. 分页参数校验 (check_page_no_and_page_size)
    # =========================================================================

    def test_post_rejects_missing_page_no(self):
        """测试缺少 page_no 参数时被校验拦截."""
        payload = {"page_size": 10}
        with self.app.test_request_context(json=payload), \
                patch.object(view, "HostProxy") as mock_proxy_cls:
            response = QueryHosts().post()
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json["code"], 400)
            self.assertEqual(response.json["msg"], HostCons.CHECK_PAGE_NO_TIPS)
            mock_proxy_cls.assert_not_called()

    def test_post_rejects_invalid_page_no(self):
        """测试 page_no 为非法值（0, 负数, 字符串, 浮点数, None, 布尔值等）时被拦截."""
        invalid_page_nos = (0, -1, "0", "-1", "abc", 1.5, None, True, False, [], {})
        for page_no in invalid_page_nos:
            with self.subTest(page_no=page_no):
                payload = {"page_no": page_no, "page_size": 10}
                with self.app.test_request_context(json=payload), \
                        patch.object(view, "HostProxy") as mock_proxy_cls:
                    response = QueryHosts().post()
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json["code"], 400)
                    self.assertEqual(response.json["msg"], HostCons.CHECK_PAGE_NO_TIPS)
                    mock_proxy_cls.assert_not_called()

    def test_post_rejects_missing_page_size(self):
        """测试缺少 page_size 参数时被校验拦截."""
        payload = {"page_no": 1}
        with self.app.test_request_context(json=payload), \
                patch.object(view, "HostProxy") as mock_proxy_cls:
            response = QueryHosts().post()
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json["code"], 400)
            self.assertEqual(response.json["msg"], HostCons.CHECK_PAGE_SIZE_TIPS)
            mock_proxy_cls.assert_not_called()

    def test_post_rejects_invalid_page_size(self):
        """测试 page_size 为非法值（0, 负数, 超过100, 非数字, None 等）时被拦截."""
        invalid_page_sizes = (0, -1, "0", "-1", 101, 1000, "101", "abc", 1.5, None, True, False, [], {})
        for page_size in invalid_page_sizes:
            with self.subTest(page_size=page_size):
                payload = {"page_no": 1, "page_size": page_size}
                with self.app.test_request_context(json=payload), \
                        patch.object(view, "HostProxy") as mock_proxy_cls:
                    response = QueryHosts().post()
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json["code"], 400)
                    self.assertEqual(response.json["msg"], HostCons.CHECK_PAGE_SIZE_TIPS)
                    mock_proxy_cls.assert_not_called()

    def test_post_param_validation_failed_mocked(self):
        """测试通过 mock 校验函数返回自定义失败响应."""
        payload = self._valid_query_payload()
        custom_error = ResUtil.failed("Custom page parameter validation error")
        with self.app.test_request_context(json=payload), \
                patch.object(HostChecker, "check_page_no_and_page_size", return_value=custom_error), \
                patch.object(view, "HostProxy") as mock_proxy_cls:
            response = QueryHosts().post()
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json["code"], 400)
            self.assertEqual(response.json["msg"], "Custom page parameter validation error")
            mock_proxy_cls.assert_not_called()

    # =========================================================================
    # 3. HostProxy.query_hosts 查询失败分支 (query_result=False, L249-L250)
    # =========================================================================

    def test_post_query_hosts_failed_with_result_data(self):
        """测试 HostProxy.query_hosts 返回失败且包含结果数据分支."""
        payload = self._valid_query_payload()
        failed_result = {"host_infos": [], "total_count": 0, "total_page": 0}

        mock_proxy = MagicMock()
        mock_proxy.__enter__.return_value = mock_proxy
        mock_proxy.query_hosts.return_value = (False, failed_result)

        with self.app.test_request_context(json=payload), \
                patch.object(view, "HostProxy", return_value=mock_proxy):
            response = QueryHosts().post()
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json["code"], 400)
            self.assertEqual(response.json["msg"], HostCons.QUERY_HOST_FAILED_TIPS)
            self.assertEqual(response.json["data"], failed_result)
            mock_proxy.query_hosts.assert_called_once_with(payload)
            mock_proxy.__enter__.assert_called_once()
            mock_proxy.__exit__.assert_called_once()

    def test_post_query_hosts_failed_without_result_data(self):
        """测试 HostProxy.query_hosts 返回失败且未附带数据分支."""
        payload = self._valid_query_payload()

        mock_proxy = MagicMock()
        mock_proxy.__enter__.return_value = mock_proxy
        mock_proxy.query_hosts.return_value = (False, None)

        with self.app.test_request_context(json=payload), \
                patch.object(view, "HostProxy", return_value=mock_proxy):
            response = QueryHosts().post()
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json["code"], 400)
            self.assertEqual(response.json["msg"], HostCons.QUERY_HOST_FAILED_TIPS)
            self.assertNotIn("data", response.json)
            mock_proxy.query_hosts.assert_called_once_with(payload)
            mock_proxy.__enter__.assert_called_once()
            mock_proxy.__exit__.assert_called_once()

    def test_post_query_hosts_failed_with_error_message(self):
        """测试 HostProxy.query_hosts 返回失败且附带错误字符串分支."""
        payload = self._valid_query_payload()
        error_detail = "Database connection timed out."

        mock_proxy = MagicMock()
        mock_proxy.__enter__.return_value = mock_proxy
        mock_proxy.query_hosts.return_value = (False, error_detail)

        with self.app.test_request_context(json=payload), \
                patch.object(view, "HostProxy", return_value=mock_proxy):
            response = QueryHosts().post()
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json["code"], 400)
            self.assertEqual(response.json["msg"], HostCons.QUERY_HOST_FAILED_TIPS)
            self.assertEqual(response.json["data"], error_detail)
            mock_proxy.query_hosts.assert_called_once_with(payload)

    # =========================================================================
    # 4. HostProxy.query_hosts 查询成功分支 (query_result=True, L252-L253)
    # =========================================================================

    def test_post_query_hosts_success_empty_result(self):
        """测试 HostProxy.query_hosts 查询成功但无主机记录分支."""
        payload = self._valid_query_payload()
        empty_data = {"host_infos": [], "total_count": 0, "total_page": 0}

        mock_proxy = MagicMock()
        mock_proxy.__enter__.return_value = mock_proxy
        mock_proxy.query_hosts.return_value = (True, empty_data)

        with self.app.test_request_context(json=payload), \
                patch.object(view, "HostProxy", return_value=mock_proxy):
            response = QueryHosts().post()
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json["code"], 200)
            self.assertEqual(response.json["msg"], HostCons.QUERY_HOST_SUCCESS_TIPS)
            self.assertEqual(response.json["data"], empty_data)
            mock_proxy.query_hosts.assert_called_once_with(payload)
            mock_proxy.__enter__.assert_called_once()
            mock_proxy.__exit__.assert_called_once()

    def test_post_query_hosts_success_with_host_list(self):
        """测试 HostProxy.query_hosts 查询成功且包含主机列表分支."""
        payload = self._valid_query_payload(
            host_name="test-server",
            bmc_ip="192.0.2.1",
            status=1,
        )
        success_data = {
            "host_infos": [
                {
                    "host_id": "123e4567-e89b-12d3-a456-426614174000",
                    "host_name": "test-server",
                    "bmc_ip": "192.0.2.1",
                    "bmc_user_name": "admin",
                    "bmc_passwd": "encrypted_secret",
                    "host_ip": "192.168.1.10",
                    "host_mac": "00:11:22:33:44:55",
                    "status": 1,
                    "created_time": "2026-11-12T00:00:00",
                    "installation_round": None,
                    "cleanup": {
                        "state": "none",
                        "failures": 0,
                        "next_attempt_at": None,
                        "last_error": None,
                    },
                }
            ],
            "total_count": 1,
            "total_page": 1,
        }

        mock_proxy = MagicMock()
        mock_proxy.__enter__.return_value = mock_proxy
        mock_proxy.query_hosts.return_value = (True, success_data)

        with self.app.test_request_context(json=payload), \
                patch.object(view, "HostProxy", return_value=mock_proxy):
            response = QueryHosts().post()
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json["code"], 200)
            self.assertEqual(response.json["msg"], HostCons.QUERY_HOST_SUCCESS_TIPS)
            self.assertEqual(response.json["data"], success_data)
            mock_proxy.query_hosts.assert_called_once_with(payload)

    def test_post_query_hosts_success_without_result_data(self):
        """测试 HostProxy.query_hosts 查询成功且返回 None 数据分支."""
        payload = self._valid_query_payload()

        mock_proxy = MagicMock()
        mock_proxy.__enter__.return_value = mock_proxy
        mock_proxy.query_hosts.return_value = (True, None)

        with self.app.test_request_context(json=payload), \
                patch.object(view, "HostProxy", return_value=mock_proxy):
            response = QueryHosts().post()
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json["code"], 200)
            self.assertEqual(response.json["msg"], HostCons.QUERY_HOST_SUCCESS_TIPS)
            self.assertNotIn("data", response.json)
            mock_proxy.query_hosts.assert_called_once_with(payload)

    # =========================================================================
    # 5. 客户端路由端到端调用 (/cobbler/queryHosts)
    # =========================================================================

    def test_post_via_client_success(self):
        """测试通过客户端路由 /cobbler/queryHosts 成功查询."""
        payload = self._valid_query_payload()
        success_data = {"host_infos": [], "total_count": 0, "total_page": 0}

        mock_proxy = MagicMock()
        mock_proxy.__enter__.return_value = mock_proxy
        mock_proxy.query_hosts.return_value = (True, success_data)

        with patch.object(view, "HostProxy", return_value=mock_proxy):
            response = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json["code"], 200)
            self.assertEqual(response.json["msg"], HostCons.QUERY_HOST_SUCCESS_TIPS)
            self.assertEqual(response.json["data"], success_data)
            mock_proxy.query_hosts.assert_called_once_with(payload)

    def test_post_via_client_failed(self):
        """测试通过客户端路由 /cobbler/queryHosts 查询失败分支."""
        payload = self._valid_query_payload()
        failed_data = {"host_infos": [], "total_count": 0, "total_page": 0}

        mock_proxy = MagicMock()
        mock_proxy.__enter__.return_value = mock_proxy
        mock_proxy.query_hosts.return_value = (False, failed_data)

        with patch.object(view, "HostProxy", return_value=mock_proxy):
            response = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json["code"], 400)
            self.assertEqual(response.json["msg"], HostCons.QUERY_HOST_FAILED_TIPS)
            self.assertEqual(response.json["data"], failed_data)
            mock_proxy.query_hosts.assert_called_once_with(payload)

    def test_post_via_client_invalid_page_no(self):
        """测试通过客户端路由 /cobbler/queryHosts 传递非法 page_no."""
        payload = {"page_no": 0, "page_size": 10}
        with patch.object(view, "HostProxy") as mock_proxy_cls:
            response = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json["code"], 400)
            self.assertEqual(response.json["msg"], HostCons.CHECK_PAGE_NO_TIPS)
            mock_proxy_cls.assert_not_called()

    def test_post_via_client_invalid_page_size(self):
        """测试通过客户端路由 /cobbler/queryHosts 传递非法 page_size."""
        payload = {"page_no": 1, "page_size": 101}
        with patch.object(view, "HostProxy") as mock_proxy_cls:
            response = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json["code"], 400)
            self.assertEqual(response.json["msg"], HostCons.CHECK_PAGE_SIZE_TIPS)
            mock_proxy_cls.assert_not_called()

    # =========================================================================
    # 6. 过滤参数校验 (check_query_filters)
    # =========================================================================

    def test_post_accepts_empty_filter_values(self):
        """所有过滤字段传入 None、""、[] 以及纯空白 keyword 均视为未过滤."""
        filter_fields = (
            "host_id", "host_name", "bmc_ip", "host_ip",
            "host_mac", "status", "cleanup_state", "keyword",
        )
        for empty_val in (None, "", []):
            payload = self._valid_query_payload(**{field: empty_val for field in filter_fields})
            with self.subTest(empty_val=empty_val):
                mock_proxy = MagicMock()
                mock_proxy.__enter__.return_value = mock_proxy
                mock_proxy.query_hosts.return_value = (
                    True, {"host_infos": [], "total_count": 0, "total_page": 0})
                with patch.object(view, "HostProxy", return_value=mock_proxy):
                    response = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
                    self.assertEqual(response.status_code, 200)
                    mock_proxy.query_hosts.assert_called_once_with(payload)

        whitespace_payload = self._valid_query_payload(keyword="   \t\n  ")
        mock_proxy = MagicMock()
        mock_proxy.__enter__.return_value = mock_proxy
        mock_proxy.query_hosts.return_value = (
            True, {"host_infos": [], "total_count": 0, "total_page": 0})
        with patch.object(view, "HostProxy", return_value=mock_proxy):
            response = self.client.post(RouteCons.QUERY_HOSTS, json=whitespace_payload)
            self.assertEqual(response.status_code, 200)
            mock_proxy.query_hosts.assert_called_once_with(whitespace_payload)

    def test_post_accepts_status_zero_and_valid_lists(self):
        """status=0 及合法单值/列表均放行."""
        for status in (0, 4, [0], [0, 3, 4], [1] * HostCons.MAX_QUERY_FILTER_LIST_LENGTH):
            payload = self._valid_query_payload(status=status)
            with self.subTest(status=status if not isinstance(status, list) or len(status) <= 5 else "len=100"):
                mock_proxy = MagicMock()
                mock_proxy.__enter__.return_value = mock_proxy
                mock_proxy.query_hosts.return_value = (
                    True, {"host_infos": [], "total_count": 0, "total_page": 0})
                with patch.object(view, "HostProxy", return_value=mock_proxy):
                    response = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
                    self.assertEqual(response.status_code, 200)
                    mock_proxy.query_hosts.assert_called_once_with(payload)

    def test_post_rejects_invalid_status_filters(self):
        """非法 status 单值、列表元素或超长列表返回 400 且不创建 HostProxy."""
        invalid_statuses = (
            False,
            True,
            "0",
            1.0,
            -1,
            5,
            {},
            [0, False],
            [None],
            [""],
            [[]],
            [1, 5],
            [0] * (HostCons.MAX_QUERY_FILTER_LIST_LENGTH + 1),
        )
        for status in invalid_statuses:
            payload = self._valid_query_payload(status=status)
            with self.subTest(status=status if not isinstance(status, list) or len(status) <= 5 else "len=101"):
                with patch.object(view, "HostProxy") as mock_proxy_cls:
                    response = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json["code"], 400)
                    self.assertEqual(response.json["msg"], HostCons.CHECK_HOST_STATUS_TIPS)
                    mock_proxy_cls.assert_not_called()

    def test_post_accepts_valid_cleanup_state_filters(self):
        """cleanup_state 合法单值及列表均放行."""
        valid_states = (
            "none",
            "pending",
            "done",
            ["none", "pending"],
            ["none", "pending", "done"],
            ["pending"] * HostCons.MAX_QUERY_FILTER_LIST_LENGTH,
        )
        for cleanup_state in valid_states:
            payload = self._valid_query_payload(cleanup_state=cleanup_state)
            with self.subTest(cleanup_state=cleanup_state if not isinstance(cleanup_state, list) or len(cleanup_state) <= 5 else "len=100"):
                mock_proxy = MagicMock()
                mock_proxy.__enter__.return_value = mock_proxy
                mock_proxy.query_hosts.return_value = (
                    True, {"host_infos": [], "total_count": 0, "total_page": 0})
                with patch.object(view, "HostProxy", return_value=mock_proxy):
                    response = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
                    self.assertEqual(response.status_code, 200)
                    mock_proxy.query_hosts.assert_called_once_with(payload)

    def test_post_rejects_invalid_cleanup_state_filters(self):
        """非法 cleanup_state 返回 400 且不创建 HostProxy."""
        invalid_states = (
            "PENDING",
            " pending ",
            "retrying",
            0,
            False,
            {},
            ["done", ""],
            [None],
            [False],
            [[]],
            ["pending"] * (HostCons.MAX_QUERY_FILTER_LIST_LENGTH + 1),
        )
        for cleanup_state in invalid_states:
            payload = self._valid_query_payload(cleanup_state=cleanup_state)
            with self.subTest(cleanup_state=cleanup_state if not isinstance(cleanup_state, list) or len(cleanup_state) <= 5 else "len=101"):
                with patch.object(view, "HostProxy") as mock_proxy_cls:
                    response = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json["code"], 400)
                    self.assertEqual(response.json["msg"], HostCons.CHECK_CLEANUP_STATE_TIPS)
                    mock_proxy_cls.assert_not_called()

    def test_post_rejects_non_string_exact_filters(self):
        """精确字符串过滤字段传入非字符串类型返回 400 且不创建 HostProxy."""
        for field in ("host_id", "host_name", "bmc_ip", "host_ip", "host_mac"):
            for invalid_value in (False, 123, ["a"], {}):
                payload = self._valid_query_payload(**{field: invalid_value})
                with self.subTest(field=field, value=invalid_value):
                    with patch.object(view, "HostProxy") as mock_proxy_cls:
                        response = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
                        self.assertEqual(response.status_code, 400)
                        self.assertEqual(response.json["code"], 400)
                        self.assertEqual(response.json["msg"], HostCons.CHECK_QUERY_FILTER_STR_TIPS)
                        mock_proxy_cls.assert_not_called()

    def test_post_invalid_host_id_filter_returns_empty_result(self):
        """非法/纯空白 host_id 过滤值保留原样查询，返回 200 + 空结果而非 400。"""
        for host_id in ("not-a-uuid", "   ", "123e4567e89b12d3a456426614174000"):
            with self.subTest(host_id=host_id):
                payload = self._valid_query_payload(host_id=host_id)
                mock_proxy = MagicMock()
                mock_proxy.__enter__.return_value = mock_proxy
                mock_proxy.query_hosts.return_value = (
                    True, {"host_infos": [], "total_count": 0, "total_page": 0})
                with patch.object(view, "HostProxy", return_value=mock_proxy):
                    response = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json["code"], 200)
                mock_proxy.query_hosts.assert_called_once_with(payload)

    def test_post_normalizes_valid_host_id_filter(self):
        """合法的大写/带首尾空格 host_id 过滤值在写回查询参数前归一化为小写。"""
        canonical = "123e4567-e89b-12d3-a456-426614174000"
        for raw_value in (canonical.upper(), "  " + canonical + "  "):
            with self.subTest(host_id=raw_value):
                payload = self._valid_query_payload(host_id=raw_value)
                mock_proxy = MagicMock()
                mock_proxy.__enter__.return_value = mock_proxy
                mock_proxy.query_hosts.return_value = (
                    True, {"host_infos": [], "total_count": 0, "total_page": 0})
                with patch.object(view, "HostProxy", return_value=mock_proxy):
                    response = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
                self.assertEqual(response.status_code, 200)
                mock_proxy.query_hosts.assert_called_once_with(
                    dict(payload, host_id=canonical))

    def test_post_validates_keyword_type_and_length(self):
        """keyword 非字符串或去空白后超过 128 返回 400；128 及带首尾空白的 128 放行."""
        for valid_keyword in ("a" * 128, "  " + "a" * 128 + "  "):
            payload = self._valid_query_payload(keyword=valid_keyword)
            mock_proxy = MagicMock()
            mock_proxy.__enter__.return_value = mock_proxy
            mock_proxy.query_hosts.return_value = (
                True, {"host_infos": [], "total_count": 0, "total_page": 0})
            with patch.object(view, "HostProxy", return_value=mock_proxy):
                response = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
                self.assertEqual(response.status_code, 200)

        for invalid_keyword in (False, 123, ["node"], {}, "a" * 129):
            payload = self._valid_query_payload(keyword=invalid_keyword)
            with self.subTest(keyword=invalid_keyword if not isinstance(invalid_keyword, str) else "len=129"):
                with patch.object(view, "HostProxy") as mock_proxy_cls:
                    response = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json["code"], 400)
                    self.assertEqual(response.json["msg"], HostCons.CHECK_KEYWORD_TIPS)
                    mock_proxy_cls.assert_not_called()

    def test_post_page_validation_takes_precedence_over_filter_validation(self):
        """分页参数非法时优先返回分页校验错误."""
        payload = {"page_no": 0, "page_size": 10, "status": "invalid"}
        with patch.object(view, "HostProxy") as mock_proxy_cls:
            response = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json["msg"], HostCons.CHECK_PAGE_NO_TIPS)
            mock_proxy_cls.assert_not_called()


class TestQueryHostsIntegration(unittest.TestCase):
    """Integration tests for QueryHosts using an in-memory SQLite database."""

    def setUp(self):
        self.app = Flask(__name__)
        self.api = Api(self.app)
        self.api.add_resource(QueryHosts, RouteCons.QUERY_HOSTS)
        self.client = self.app.test_client()

        self.original_engine = MysqlProxy.engine
        self.engine = create_engine(
            "sqlite://",
            poolclass=QueuePool,
            pool_size=1,
            max_overflow=0)
        MysqlProxy.engine = self.engine
        Base.metadata.create_all(self.engine)

        self.proxy = HostProxy()
        self.addCleanup(self._teardown)

    def _teardown(self):
        self.proxy.close()
        MysqlProxy.engine = self.original_engine
        self.engine.dispose()

    @staticmethod
    def _make_host_data(index=1, **overrides):
        data = {
            "host_id": "123e4567-e89b-12d3-a456-%012d" % index,
            "host_name": "host-%d" % index,
            "bmc_ip": "192.0.2.%d" % index,
            "bmc_user_name": "admin",
            "bmc_passwd": "secret",
            "host_ip": "192.0.2.1%02d" % index,
            "host_mac": "aa:bb:cc:dd:ee:%02x" % index,
            "status": 0,
        }
        data.update(overrides)
        return data

    def test_integration_query_empty_database(self):
        """测试集成数据库：数据库为空时查询主机返回成功及空列表."""
        payload = {"page_no": 1, "page_size": 10}
        response = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["code"], 200)
        self.assertEqual(response.json["msg"], HostCons.QUERY_HOST_SUCCESS_TIPS)
        self.assertEqual(response.json["data"]["host_infos"], [])
        self.assertEqual(response.json["data"]["total_count"], 0)
        self.assertEqual(response.json["data"]["total_page"], 0)

    def test_integration_query_with_hosts_and_pagination(self):
        """测试集成数据库：存在主机数据时的分页查询."""
        for i in range(1, 4):
            self.proxy.insert(RawHost, self._make_host_data(index=i))

        # 第一页，每页 2 条
        response1 = self.client.post(
            RouteCons.QUERY_HOSTS, json={"page_no": 1, "page_size": 2})
        self.assertEqual(response1.status_code, 200)
        data1 = response1.json["data"]
        self.assertEqual(data1["total_count"], 3)
        self.assertEqual(data1["total_page"], 2)
        self.assertEqual(len(data1["host_infos"]), 2)

        # 第二页，每页 2 条
        response2 = self.client.post(
            RouteCons.QUERY_HOSTS, json={"page_no": 2, "page_size": 2})
        self.assertEqual(response2.status_code, 200)
        data2 = response2.json["data"]
        self.assertEqual(data2["total_count"], 3)
        self.assertEqual(data2["total_page"], 2)
        self.assertEqual(len(data2["host_infos"]), 1)

    def test_integration_query_with_filter(self):
        """测试集成数据库：按 bmc_ip 条件过滤查询."""
        self.proxy.insert(RawHost, self._make_host_data(index=1))
        self.proxy.insert(RawHost, self._make_host_data(index=2))

        payload = {"page_no": 1, "page_size": 10, "bmc_ip": "192.0.2.2"}
        response = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
        self.assertEqual(response.status_code, 200)
        data = response.json["data"]
        self.assertEqual(data["total_count"], 1)
        self.assertEqual(len(data["host_infos"]), 1)
        self.assertEqual(data["host_infos"][0]["bmc_ip"], "192.0.2.2")

    def test_integration_query_database_error(self):
        """测试集成数据库：数据库查询抛出异常时走入失败分支."""
        mock_result = {"host_infos": [], "total_count": 0, "total_page": 0}
        with patch.object(HostProxy, "query_hosts", return_value=(False, mock_result)):
            payload = {"page_no": 1, "page_size": 10}
            response = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json["code"], 400)
            self.assertEqual(response.json["msg"], HostCons.QUERY_HOST_FAILED_TIPS)

    def _add_cleanup(self, index, state):
        self.proxy.session.add(InstallationCleanup(
            host_id="123e4567-e89b-12d3-a456-%012d" % index,
            round_id="round-%d" % index,
            system_name="sys-%d" % index,
            state=state,
        ))
        self.proxy.session.commit()

    def test_integration_query_by_status(self):
        """按 status=0、status=4 及多值 status=[3, 4] 过滤."""
        for i, status in ((1, 0), (2, 1), (3, 3), (4, 4)):
            self.proxy.insert(RawHost, self._make_host_data(
                index=i, status=status, update_time=datetime(2026, 1, i, 0, 0, 0)))

        res0 = self.client.post(RouteCons.QUERY_HOSTS, json={"page_no": 1, "page_size": 10, "status": 0})
        self.assertEqual(res0.status_code, 200)
        self.assertEqual([h["host_name"] for h in res0.json["data"]["host_infos"]], ["host-1"])

        res4 = self.client.post(RouteCons.QUERY_HOSTS, json={"page_no": 1, "page_size": 10, "status": 4})
        self.assertEqual(res4.status_code, 200)
        self.assertEqual([h["host_name"] for h in res4.json["data"]["host_infos"]], ["host-4"])

        res34 = self.client.post(RouteCons.QUERY_HOSTS, json={"page_no": 1, "page_size": 10, "status": [4, 3, 4]})
        self.assertEqual(res34.status_code, 200)
        self.assertEqual([h["host_name"] for h in res34.json["data"]["host_infos"]], ["host-4", "host-3"])

    def test_integration_query_by_cleanup_state(self):
        """cleanup_state 覆盖无记录/pending/done/retrying 四台主机，全选 3 项仍排除 retrying."""
        for i in range(1, 5):
            self.proxy.insert(RawHost, self._make_host_data(
                index=i, update_time=datetime(2026, 1, i, 0, 0, 0)))
        self._add_cleanup(2, "pending")
        self._add_cleanup(3, "done")
        self._add_cleanup(4, "retrying")

        cases = (
            ({"cleanup_state": "none"}, ["host-1"]),
            ({"cleanup_state": "pending"}, ["host-2"]),
            ({"cleanup_state": "done"}, ["host-3"]),
            ({"cleanup_state": ["none", "pending"]}, ["host-2", "host-1"]),
            ({"cleanup_state": ["none", "pending", "done"]}, ["host-3", "host-2", "host-1"]),
            ({}, ["host-4", "host-3", "host-2", "host-1"]),
        )
        for extra, expected_names in cases:
            with self.subTest(extra=extra):
                payload = {"page_no": 1, "page_size": 10, **extra}
                res = self.client.post(RouteCons.QUERY_HOSTS, json=payload)
                self.assertEqual(res.status_code, 200)
                self.assertEqual(res.json["data"]["total_count"], len(expected_names))
                self.assertEqual([h["host_name"] for h in res.json["data"]["host_infos"]], expected_names)

    def test_integration_query_by_host_ip_and_host_mac(self):
        """按 host_ip 精确匹配及 host_mac 大小写不敏感匹配（不自动转换分隔符）."""
        self.proxy.insert(RawHost, self._make_host_data(
            index=1, host_ip="10.20.30.1", host_mac="aa:bb:cc:dd:ee:01"))
        self.proxy.insert(RawHost, self._make_host_data(
            index=2, host_ip="10.20.30.2", host_mac="AA:BB:CC:DD:EE:02"))

        res_ip = self.client.post(RouteCons.QUERY_HOSTS, json={
            "page_no": 1, "page_size": 10, "host_ip": "10.20.30.1"})
        self.assertEqual([h["host_name"] for h in res_ip.json["data"]["host_infos"]], ["host-1"])

        res_mac_upper_input = self.client.post(RouteCons.QUERY_HOSTS, json={
            "page_no": 1, "page_size": 10, "host_mac": "AA:BB:CC:DD:EE:01"})
        self.assertEqual([h["host_name"] for h in res_mac_upper_input.json["data"]["host_infos"]], ["host-1"])

        res_mac_upper_db = self.client.post(RouteCons.QUERY_HOSTS, json={
            "page_no": 1, "page_size": 10, "host_mac": "aa:bb:cc:dd:ee:02"})
        self.assertEqual([h["host_name"] for h in res_mac_upper_db.json["data"]["host_infos"]], ["host-2"])

        res_mac_hyphen = self.client.post(RouteCons.QUERY_HOSTS, json={
            "page_no": 1, "page_size": 10, "host_mac": "aa-bb-cc-dd-ee-01"})
        self.assertEqual(res_mac_hyphen.json["data"]["host_infos"], [])

        res_long_exact = self.client.post(RouteCons.QUERY_HOSTS, json={
            "page_no": 1, "page_size": 10, "host_name": "x" * 500})
        self.assertEqual(res_long_exact.status_code, 200)
        self.assertEqual(res_long_exact.json["data"], {"host_infos": [], "total_count": 0, "total_page": 0})

    def test_integration_query_by_keyword_and_wildcards(self):
        """keyword 覆盖 4 列命中、干扰行过滤、host_ip=None、以及 LIKE 通配符字面转义."""
        self.proxy.insert(RawHost, self._make_host_data(
            index=1, host_name="alpha-node", bmc_ip="10.0.0.1",
            host_ip="10.1.0.1", host_mac="11:22:33:44:55:01", status=1,
            update_time=datetime(2026, 1, 1, 0, 0, 0)))
        self.proxy.insert(RawHost, self._make_host_data(
            index=2, host_name="beta-box", bmc_ip="10.77.0.2",
            host_ip="10.1.0.2", host_mac="11:22:33:44:55:02", status=1,
            update_time=datetime(2026, 1, 2, 0, 0, 0)))
        self.proxy.insert(RawHost, self._make_host_data(
            index=3, host_name="gamma-box", bmc_ip="10.0.0.3",
            host_ip="10.88.0.3", host_mac="11:22:33:44:55:03", status=1,
            update_time=datetime(2026, 1, 3, 0, 0, 0)))
        self.proxy.insert(RawHost, self._make_host_data(
            index=4, host_name="delta-box", bmc_ip="10.0.0.4",
            host_ip="10.1.0.4", host_mac="de:ad:be:ef:00:04", status=1,
            update_time=datetime(2026, 1, 4, 0, 0, 0)))
        self.proxy.insert(RawHost, self._make_host_data(
            index=5, host_name="alpha-other-status", bmc_ip="10.0.0.5",
            host_ip="10.1.0.5", host_mac="11:22:33:44:55:05", status=4,
            update_time=datetime(2026, 1, 5, 0, 0, 0)))
        self.proxy.insert(RawHost, self._make_host_data(
            index=6, host_name="null-ip-node", bmc_ip="10.0.0.6",
            host_ip=None, host_mac="11:22:33:44:55:06", status=0,
            update_time=datetime(2026, 1, 6, 0, 0, 0)))
        self.proxy.insert(RawHost, self._make_host_data(
            index=7, host_name="special-100%_!\\end", bmc_ip="10.0.0.7",
            host_ip="10.1.0.7", host_mac="11:22:33:44:55:07", status=1,
            update_time=datetime(2026, 1, 7, 0, 0, 0)))
        self.proxy.insert(RawHost, self._make_host_data(
            index=8, host_name="special-1000X!end", bmc_ip="10.0.0.8",
            host_ip="10.1.0.8", host_mac="11:22:33:44:55:08", status=1,
            update_time=datetime(2026, 1, 8, 0, 0, 0)))

        res_name = self.client.post(RouteCons.QUERY_HOSTS, json={
            "page_no": 1, "page_size": 10, "keyword": "  ALPHA  ", "status": 1})
        self.assertEqual([h["host_name"] for h in res_name.json["data"]["host_infos"]], ["alpha-node"])

        res_bmc = self.client.post(RouteCons.QUERY_HOSTS, json={
            "page_no": 1, "page_size": 10, "keyword": "10.77"})
        self.assertEqual([h["host_name"] for h in res_bmc.json["data"]["host_infos"]], ["beta-box"])

        res_host_ip = self.client.post(RouteCons.QUERY_HOSTS, json={
            "page_no": 1, "page_size": 10, "keyword": "10.88"})
        self.assertEqual([h["host_name"] for h in res_host_ip.json["data"]["host_infos"]], ["gamma-box"])

        res_mac = self.client.post(RouteCons.QUERY_HOSTS, json={
            "page_no": 1, "page_size": 10, "keyword": "AD:BE"})
        self.assertEqual([h["host_name"] for h in res_mac.json["data"]["host_infos"]], ["delta-box"])

        res_null_ip = self.client.post(RouteCons.QUERY_HOSTS, json={
            "page_no": 1, "page_size": 10, "keyword": "null-ip"})
        self.assertEqual([h["host_name"] for h in res_null_ip.json["data"]["host_infos"]], ["null-ip-node"])

        for wildcard_kw in ("100%", "100%_", "_!", "!\\", "\\end"):
            with self.subTest(wildcard_kw=wildcard_kw):
                res_wild = self.client.post(RouteCons.QUERY_HOSTS, json={
                    "page_no": 1, "page_size": 10, "keyword": wildcard_kw})
                self.assertEqual(
                    [h["host_name"] for h in res_wild.json["data"]["host_infos"]],
                    ["special-100%_!\\end"])

        res_no_wildcard_match = self.client.post(RouteCons.QUERY_HOSTS, json={
            "page_no": 1, "page_size": 10, "keyword": "%"})
        self.assertEqual(
            [h["host_name"] for h in res_no_wildcard_match.json["data"]["host_infos"]],
            ["special-100%_!\\end"])

        res_blank_kw = self.client.post(RouteCons.QUERY_HOSTS, json={
            "page_no": 1, "page_size": 10, "keyword": "   "})
        self.assertEqual(res_blank_kw.json["data"]["total_count"], 8)

    def test_integration_combined_filters_pagination_and_edge_pages(self):
        """组合条件下的排序分页、无命中以及越页返回过滤后统计."""
        for i in range(1, 5):
            self.proxy.insert(RawHost, self._make_host_data(
                index=i,
                host_name="web-node-%d" % i,
                status=4 if i <= 3 else 1,
                update_time=datetime(2026, 1, i, 0, 0, 0),
            ))
        self._add_cleanup(1, "pending")
        self._add_cleanup(2, "pending")
        self._add_cleanup(3, "done")
        self._add_cleanup(4, "pending")

        base_filter = {
            "status": [0, 4],
            "cleanup_state": ["pending", "done"],
            "keyword": "web-node",
        }
        p1 = self.client.post(RouteCons.QUERY_HOSTS, json={"page_no": 1, "page_size": 2, **base_filter})
        self.assertEqual(p1.status_code, 200)
        self.assertEqual(p1.json["data"]["total_count"], 3)
        self.assertEqual(p1.json["data"]["total_page"], 2)
        self.assertEqual(
            [h["host_id"] for h in p1.json["data"]["host_infos"]],
            ["123e4567-e89b-12d3-a456-%012d" % 3, "123e4567-e89b-12d3-a456-%012d" % 2])

        p2 = self.client.post(RouteCons.QUERY_HOSTS, json={"page_no": 2, "page_size": 2, **base_filter})
        self.assertEqual(p2.status_code, 200)
        self.assertEqual(
            [h["host_id"] for h in p2.json["data"]["host_infos"]],
            ["123e4567-e89b-12d3-a456-%012d" % 1])

        p_beyond = self.client.post(RouteCons.QUERY_HOSTS, json={"page_no": 5, "page_size": 2, **base_filter})
        self.assertEqual(p_beyond.status_code, 200)
        self.assertEqual(p_beyond.json["data"], {"host_infos": [], "total_count": 3, "total_page": 2})

        p_miss = self.client.post(RouteCons.QUERY_HOSTS, json={
            "page_no": 1, "page_size": 10, "status": 2, "keyword": "web-node"})
        self.assertEqual(p_miss.status_code, 200)
        self.assertEqual(p_miss.json["data"], {"host_infos": [], "total_count": 0, "total_page": 0})


if __name__ == "__main__":
    unittest.main()
