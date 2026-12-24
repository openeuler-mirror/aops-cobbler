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
Description: unit tests for database/host.py
"""
import json
import unittest
from datetime import datetime
from unittest.mock import patch, MagicMock

from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import QueuePool

from cobbled.database.host import HostProxy
from cobbled.database.proxy import MysqlProxy
from cobbled.database.table import Base, InstallationCleanup, RawHost

HOST_ID = "123E4567-E89B-12D3-A456-426614174000"
HOST_NAME = "test-host"
BMC_IP = "10.0.0.1"
BMC_USER_NAME = "admin"
HOST_IP = "192.168.1.10"
BMC_PASSWD = "secret"


class TestHostProxyAddHost(unittest.TestCase):
    """Tests for HostProxy.add_host method."""

    @patch("cobbled.database.host.AesUtil")
    @patch("cobbled.database.host.MysqlProxy")
    def test_add_host_encrypts_password(self, mock_proxy, mock_aes):
        """Test add_host encrypts bmc_passwd."""
        mock_aes.encrypt.return_value = "encrypted"
        proxy = HostProxy.__new__(HostProxy)
        proxy.session = MagicMock()
        params = {
            "host_id": HOST_ID,
            "host_name": HOST_NAME,
            "bmc_ip": BMC_IP,
            "bmc_user_name": BMC_USER_NAME,
            "host_ip": HOST_IP,
            "bmc_passwd": BMC_PASSWD,
            "host_mac": "AA:BB:CC:DD:EE:FF",
        }
        with patch.object(proxy, "insert", return_value=True) as insert:
            result = proxy.add_host(params)
            self.assertTrue(result)
            self.assertEqual(params["bmc_passwd"], BMC_PASSWD)
            self.assertEqual(params["host_mac"], "AA:BB:CC:DD:EE:FF")
            inserted = insert.call_args.args[1]
            self.assertEqual(inserted["bmc_passwd"], "encrypted")
            self.assertEqual(inserted["host_mac"], "aa:bb:cc:dd:ee:ff")
            self.assertEqual(inserted["host_id"], HOST_ID.lower())

    @patch("cobbled.database.host.AesUtil")
    @patch("cobbled.database.host.MysqlProxy")
    def test_add_host_rejects_invalid_host_id(self, mock_proxy, mock_aes):
        """DB 层兜底拒绝非规范 host_id，避免下次启动被门禁拒绝。"""
        proxy = HostProxy.__new__(HostProxy)
        proxy.session = MagicMock()
        params = {
            "host_id": "not-a-uuid",
            "host_name": HOST_NAME,
            "bmc_ip": BMC_IP,
            "bmc_user_name": BMC_USER_NAME,
            "bmc_passwd": BMC_PASSWD,
            "host_mac": "AA:BB:CC:DD:EE:FF",
        }
        with patch.object(proxy, "insert", return_value=True) as insert:
            self.assertFalse(proxy.add_host(params))
        insert.assert_not_called()

    @patch("cobbled.database.host.AesUtil")
    @patch("cobbled.database.host.MysqlProxy")
    def test_add_host_rejects_missing_or_invalid_required_fields(self, mock_proxy, mock_aes):
        """Missing, None, empty and non-string required values are rejected."""
        proxy = HostProxy.__new__(HostProxy)
        proxy.session = MagicMock()
        base = {
            "host_name": HOST_NAME,
            "bmc_ip": BMC_IP,
            "bmc_user_name": BMC_USER_NAME,
            "bmc_passwd": BMC_PASSWD,
            "host_mac": "AA:BB:CC:DD:EE:FF",
        }
        for field, value in (("bmc_user_name", None),
                             ("host_mac", ""),
                             ("bmc_ip", 3232235521)):
            with self.subTest(field=field):
                with patch.object(proxy, "insert", return_value=True) as insert:
                    self.assertFalse(proxy.add_host(dict(base, **{field: value})))
                insert.assert_not_called()


class TestHostProxyQueryHosts(unittest.TestCase):
    """Tests for HostProxy.query_hosts method."""

    @patch("cobbled.database.host.RawHost")
    def test_query_hosts_empty(self, mock_host):
        """Test query_hosts returns empty result when no hosts exist."""
        proxy = HostProxy.__new__(HostProxy)
        proxy.session = MagicMock()
        params = {"host_id": None, "host_name": None, "bmc_ip": None, "page_no": 1, "page_size": 10}
        with patch.object(proxy, "count", return_value=(True, 0)):
            query_result, data = proxy.query_hosts(params)
        self.assertTrue(query_result)
        self.assertEqual(data, {"host_infos": [], "total_count": 0, "total_page": 0})


class TestHostProxyCRUD(unittest.TestCase):
    """HostProxy data operations against an in-memory sqlite database."""

    def setUp(self):
        cipher = patch("cobbled.util.aes_util._cipher_suite", Fernet(Fernet.generate_key()))
        cipher.start()
        self.addCleanup(cipher.stop)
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

    def make_host_data(self, index=0, **overrides):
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

    def host_id_of(self, index):
        return "123e4567-e89b-12d3-a456-%012d" % index

    def test_add_host_batch_assigns_missing_host_ids(self):
        """Test add_host_batch fills missing host_id and inserts all rows."""
        first_data = self.make_host_data(index=1)
        first_data.pop("host_id")
        first = RawHost(**first_data)
        second = RawHost(**self.make_host_data(index=2))
        self.assertTrue(self.proxy.add_host_batch([first, second]))
        self.assertIsNotNone(first.host_id)
        self.assertEqual(second.host_id, self.host_id_of(2))
        self.assertEqual(self.proxy.session.query(RawHost).count(), 2)

    def test_add_host_batch_rejects_invalid_host_id(self):
        """批量写入同样拒绝非规范 host_id，不留下触发门禁的脏数据。"""
        host = RawHost(**self.make_host_data(index=1, host_id="not-a-uuid"))
        self.assertFalse(self.proxy.add_host_batch([host]))
        self.assertEqual(self.proxy.session.query(RawHost).count(), 0)

    def test_query_hosts_returns_matching_hosts(self):
        """Test query_hosts maps rows into the host_infos payload."""
        t1 = datetime(2026, 1, 1, 0, 0, 0)
        t2 = datetime(2026, 1, 2, 0, 0, 0)
        self.proxy.insert(RawHost, self.make_host_data(index=1, status=1,
                                                       update_time=t1))
        self.proxy.insert(RawHost, self.make_host_data(index=2, status=2,
                                                       update_time=t2))
        params = {"host_id": None, "host_name": None, "bmc_ip": None,
                  "page_no": 1, "page_size": 10}
        ok, data = self.proxy.query_hosts(params)
        self.assertTrue(ok)
        self.assertEqual(data["total_count"], 2)
        self.assertEqual(data["total_page"], 1)
        self.assertEqual(len(data["host_infos"]), 2)
        # select() sorts by desc(update_time): newest first
        info = data["host_infos"][0]
        self.assertEqual(info["host_id"], self.host_id_of(2))
        self.assertEqual(info["host_name"], "host-2")
        self.assertEqual(info["bmc_ip"], "192.0.2.2")
        self.assertEqual(info["status"], 2)
        self.assertEqual(info["host_mac"], "aa:bb:cc:dd:ee:02")
        self.assertEqual(info["created_time"], None)

    def test_query_hosts_with_bmc_ip_filter(self):
        self.proxy.insert(RawHost, self.make_host_data(index=1))
        self.proxy.insert(RawHost, self.make_host_data(index=2))
        params = {"host_id": None, "host_name": None,
                  "bmc_ip": "192.0.2.2", "page_no": 1, "page_size": 10}
        ok, data = self.proxy.query_hosts(params)
        self.assertTrue(ok)
        self.assertEqual(data["total_count"], 1)
        self.assertEqual(data["host_infos"][0]["host_id"],
                         self.host_id_of(2))

    def test_query_hosts_with_host_id_filter(self):
        """Test query_hosts filters results by host_id."""
        self.proxy.insert(RawHost, self.make_host_data(index=1))
        self.proxy.insert(RawHost, self.make_host_data(index=2))
        params = {"host_id": self.host_id_of(1), "host_name": None,
                  "bmc_ip": None, "page_no": 1, "page_size": 10}
        ok, data = self.proxy.query_hosts(params)
        self.assertTrue(ok)
        self.assertEqual(data["total_count"], 1)
        self.assertEqual(len(data["host_infos"]), 1)
        self.assertEqual(data["host_infos"][0]["host_id"],
                         self.host_id_of(1))

    def test_query_hosts_with_host_name_filter(self):
        """Test query_hosts filters results by host_name."""
        self.proxy.insert(RawHost, self.make_host_data(index=1))
        self.proxy.insert(RawHost, self.make_host_data(index=2))
        params = {"host_id": None, "host_name": "host-2",
                  "bmc_ip": None, "page_no": 1, "page_size": 10}
        ok, data = self.proxy.query_hosts(params)
        self.assertTrue(ok)
        self.assertEqual(data["total_count"], 1)
        self.assertEqual(len(data["host_infos"]), 1)
        self.assertEqual(data["host_infos"][0]["host_id"],
                         self.host_id_of(2))
        self.assertEqual(data["host_infos"][0]["host_name"], "host-2")

    def test_query_hosts_with_enhanced_filters(self):
        """Test query_hosts filters by status, cleanup_state, host_ip, host_mac, and keyword."""
        self.proxy.insert(RawHost, self.make_host_data(
            index=1, host_name="db-node-1", host_ip="10.0.1.1",
            host_mac="AA:BB:CC:DD:EE:01", status=0,
            update_time=datetime(2026, 1, 1, 0, 0, 0)))
        self.proxy.insert(RawHost, self.make_host_data(
            index=2, host_name="app-node_2%", host_ip="10.0.1.2",
            host_mac="aa:bb:cc:dd:ee:02", status=4,
            update_time=datetime(2026, 1, 2, 0, 0, 0)))
        self.proxy.session.add(InstallationCleanup(
            host_id=self.host_id_of(2),
            round_id="round-2",
            system_name="sys-2",
            state="pending",
        ))
        self.proxy.session.commit()

        ok, data = self.proxy.query_hosts({"page_no": 1, "page_size": 10, "status": 0})
        self.assertTrue(ok)
        self.assertEqual([h["host_id"] for h in data["host_infos"]], [self.host_id_of(1)])

        ok, data = self.proxy.query_hosts({
            "page_no": 1, "page_size": 10, "host_mac": "aa:bb:cc:dd:ee:01"})
        self.assertTrue(ok)
        self.assertEqual([h["host_id"] for h in data["host_infos"]], [self.host_id_of(1)])

        ok, data = self.proxy.query_hosts({
            "page_no": 1, "page_size": 10, "host_ip": "10.0.1.2",
            "status": [3, 4], "cleanup_state": "pending", "keyword": "_2%"})
        self.assertTrue(ok)
        self.assertEqual([h["host_id"] for h in data["host_infos"]], [self.host_id_of(2)])

        ok, data = self.proxy.query_hosts({
            "page_no": 1, "page_size": 10, "cleanup_state": "none"})
        self.assertTrue(ok)
        self.assertEqual([h["host_id"] for h in data["host_infos"]], [self.host_id_of(1)])

    def test_query_hosts_serializes_created_time_and_next_attempt_at(self):
        """Test query_hosts serializes non-null timestamps with isoformat."""
        created_time = datetime(2026, 3, 1, 12, 30, 45)
        next_attempt_at = datetime(2026, 3, 1, 13, 0, 0)
        self.proxy.insert(RawHost, self.make_host_data(
            index=1,
            created_time=created_time,
            installation_round="round-1",
        ))
        self.proxy.session.add(InstallationCleanup(
            host_id=self.host_id_of(1),
            round_id="round-1",
            system_name="sys-1",
            state="retrying",
            failures=2,
            next_attempt_at=next_attempt_at,
            last_error="timeout",
        ))
        self.proxy.session.commit()

        params = {"host_id": None, "host_name": None, "bmc_ip": None,
                  "page_no": 1, "page_size": 10}
        ok, data = self.proxy.query_hosts(params)
        self.assertTrue(ok)
        self.assertEqual(len(data["host_infos"]), 1)
        info = data["host_infos"][0]
        self.assertEqual(info["created_time"], created_time.isoformat())
        self.assertEqual(info["installation_round"], "round-1")
        self.assertEqual(info["cleanup"], {
            "state": "retrying",
            "failures": 2,
            "next_attempt_at": next_attempt_at.isoformat(),
            "last_error": "timeout",
        })

    def test_query_hosts_returns_false_when_select_fails(self):
        """Test query_hosts returns early when select() fails."""
        self.proxy.insert(RawHost, self.make_host_data(index=1))
        params = {"host_id": None, "host_name": None, "bmc_ip": None,
                  "page_no": 1, "page_size": 10}
        with patch.object(self.proxy, "select", return_value=(False, [])) as mock_select:
            ok, data = self.proxy.query_hosts(params)
        self.assertFalse(ok)
        self.assertEqual(data, {"host_infos": [], "total_count": 0, "total_page": 0})
        mock_select.assert_called_once()

    def test_query_hosts_cleanup_query_db_error_rolls_back(self):
        """Test query_hosts rolls back and returns False on cleanup SQLAlchemyError."""
        host = RawHost(**self.make_host_data(index=1))
        self.proxy.session = MagicMock()
        self.proxy.session.query.side_effect = SQLAlchemyError("cleanup query failed")
        params = {"host_id": None, "host_name": None, "bmc_ip": None,
                  "page_no": 1, "page_size": 10}
        with patch.object(self.proxy, "count", return_value=(True, 1)), \
                patch.object(self.proxy, "select", return_value=(True, [host])):
            ok, data = self.proxy.query_hosts(params)
        self.assertFalse(ok)
        self.assertEqual(data, {"host_infos": [], "total_count": 0, "total_page": 0})
        self.proxy.session.rollback.assert_called_once()

    def test_query_hosts_page_beyond_last_page(self):
        """Test query_hosts returns an empty page with totals set."""
        self.proxy.insert(RawHost, self.make_host_data(index=1))
        params = {"host_id": None, "host_name": None, "bmc_ip": None,
                  "page_no": 5, "page_size": 10}
        ok, data = self.proxy.query_hosts(params)
        self.assertTrue(ok)
        self.assertEqual(data["host_infos"], [])
        self.assertEqual(data["total_count"], 1)
        self.assertEqual(data["total_page"], 1)

    def test_precheck_snapshot_matches_either_identifier_without_writes(self):
        self.proxy.session.add_all([RawHost(**self.make_host_data(i, host_ip=ip))
                                    for i, ip in enumerate((None, "", HOST_IP, HOST_IP))])
        self.proxy.session.add(InstallationCleanup(
            host_id=self.host_id_of(2), round_id="r", system_name="s", state="pending"))
        self.proxy.session.commit()
        session = self.proxy.session
        with patch.object(session, "commit") as commit, patch.object(
                session, "query", wraps=session.query) as query:
            self.assertEqual(self.proxy.query_hosts_with_cleanup([], []), (True, ([], {})))
            query.assert_not_called()
            ok, (hosts, tasks) = self.proxy.query_hosts_with_cleanup({"192.0.2.1"}, {self.host_id_of(2)})
            self.assertTrue(ok)
            self.assertCountEqual([host.host_id for host in hosts], [self.host_id_of(1), self.host_id_of(2)])
            self.assertEqual(tasks[self.host_id_of(2)].state, "pending")
            self.assertEqual(query.call_count, 2)
            ok, rows = self.proxy.query_occupied_host_ips()
            self.assertTrue(ok)
            self.assertCountEqual(rows, [(self.host_id_of(i), HOST_IP) for i in (2, 3)])
            self.assertEqual(query.call_count, 3)
            commit.assert_not_called()

    def test_precheck_snapshot_query_errors_roll_back(self):
        session = self.proxy.session
        with patch.object(session, "query", side_effect=SQLAlchemyError()), patch.object(
                session, "rollback") as rollback:
            self.assertEqual(self.proxy.query_hosts_with_cleanup({BMC_IP}, []), (False, ([], {})))
            self.assertEqual(self.proxy.query_occupied_host_ips(), (False, []))
            self.assertEqual(rollback.call_count, 2)

    def test_query_host_by_bmc_ip(self):
        self.proxy.insert(RawHost, self.make_host_data(index=1))
        ok, rows = self.proxy.query_host_by_bmc_ip("192.0.2.1")
        self.assertTrue(ok)
        self.assertEqual([row.host_id for row in rows],
                         [self.host_id_of(1)])

    def test_query_host_by_host_id(self):
        self.proxy.insert(RawHost, self.make_host_data(index=1))
        ok, rows = self.proxy.query_host_by_host_id(self.host_id_of(1))
        self.assertTrue(ok)
        self.assertEqual([row.host_name for row in rows], ["host-1"])

    def test_query_host_by_status(self):
        self.proxy.insert(RawHost, self.make_host_data(index=1, status=1))
        self.proxy.insert(RawHost, self.make_host_data(index=2, status=2))
        ok, rows = self.proxy.query_host_by_status(1)
        self.assertTrue(ok)
        self.assertEqual([row.host_id for row in rows],
                         [self.host_id_of(1)])

    def test_query_host_by_mac_normalizes_case(self):
        """Test query_host_by_mac lowercases the input."""
        self.proxy.insert(RawHost, self.make_host_data(index=1))
        ok, rows = self.proxy.query_host_by_mac("AA:BB:CC:DD:EE:01")
        self.assertTrue(ok)
        self.assertEqual([row.host_id for row in rows],
                         [self.host_id_of(1)])

    def test_query_host_by_host_ip(self):
        self.proxy.insert(RawHost, self.make_host_data(index=1))
        ok, rows = self.proxy.query_host_by_host_ip("192.0.2.101")
        self.assertTrue(ok)
        self.assertEqual([row.host_id for row in rows],
                         [self.host_id_of(1)])

    def test_delete_host(self):
        self.proxy.insert(RawHost, self.make_host_data(index=1))
        self.proxy.insert(RawHost, self.make_host_data(index=2))
        self.assertTrue(self.proxy.delete_host(
            [self.host_id_of(1), self.host_id_of(2)]))
        self.assertEqual(self.proxy.session.query(RawHost).count(), 0)

    def test_delete_host_tolerates_absent_ids(self):
        """确实已删除的 id 保持幂等，命中行仍正常删除。"""
        self.proxy.insert(RawHost, self.make_host_data(index=1))
        self.assertTrue(self.proxy.delete_host(
            [self.host_id_of(1), self.host_id_of(2)]))
        self.assertEqual(self.proxy.session.query(RawHost).count(), 0)

    def test_delete_host_rejects_legacy_cased_ids(self):
        """历史大写 host_id 按规范值查不到时必须失败，不能静默漏删。"""
        canonical = self.host_id_of(1)
        self.proxy.insert(RawHost, self.make_host_data(
            index=1, host_id=canonical.upper()))
        # 门禁用例可能已把全局标志置为 True，这里显式复位以免用例顺序影响结果。
        with patch("cobbled.database.host._canonical_host_ids_verified", False):
            self.assertFalse(self.proxy.delete_host([canonical]))
        self.assertEqual(self.proxy.session.query(RawHost).count(), 1)

    def test_ensure_canonical_host_ids_rejects_legacy_values(self):
        """启动门禁必须拦截历史大写 host_id，避免上线后静默查不到。"""
        from cobbled.database.host import ensure_canonical_host_ids
        self.proxy.insert(RawHost, self.make_host_data(
            index=1, host_id='123E4567-E89B-12D3-A456-426614174000'))
        with self.assertRaisesRegex(RuntimeError, '003-normalize-host-ids'):
            ensure_canonical_host_ids()

    def test_ensure_canonical_host_ids_accepts_canonical_values(self):
        """规范小写 host_id 应能通过启动门禁。"""
        from cobbled.database.host import ensure_canonical_host_ids
        self.proxy.insert(RawHost, self.make_host_data(index=1))
        self.assertIsNone(ensure_canonical_host_ids())

    def test_ensure_canonical_host_ids_checks_cleanup_table(self):
        """启动门禁同时检查 installation_cleanup 的非规范 host_id。"""
        from cobbled.database.host import ensure_canonical_host_ids
        self.proxy.session.add(InstallationCleanup(
            host_id=self.host_id_of(1).upper(),
            round_id='round-1',
            system_name='cobbler-system',
            state='pending'))
        self.proxy.session.commit()
        with self.assertRaisesRegex(RuntimeError, 'installation_cleanup'):
            ensure_canonical_host_ids()

    def test_update_host_info(self):
        self.proxy.insert(RawHost, self.make_host_data(index=1))
        self.assertTrue(self.proxy.update_host_info(
            {"host_id": self.host_id_of(1), "host_name": "renamed-host"}))
        row = self.proxy.session.query(RawHost).one()
        self.assertEqual(row.host_name, "renamed-host")

    def test_add_host_ignores_unknown_fields(self):
        """Unknown and non-writable fields must not reach the host record."""
        data = self.make_host_data(
            index=1, unexpected="ignored", result="succeed",
            installation_round="client-supplied-round")
        self.assertTrue(self.proxy.add_host(data))
        row = self.proxy.session.query(RawHost).one()
        self.assertEqual(row.host_name, "host-1")
        self.assertIsNone(row.installation_round)
        self.assertEqual(data["unexpected"], "ignored")

    def test_add_host_generates_uuid_for_empty_host_id(self):
        """An empty host_id is generated like add_host_batch does."""
        self.assertTrue(self.proxy.add_host(self.make_host_data(index=1, host_id="")))
        row = self.proxy.session.query(RawHost).one()
        self.assertNotEqual(row.host_id, "")
        self.assertEqual(len(row.host_id), 36)

    def test_add_host_rejects_missing_required_fields(self):
        data = self.make_host_data(index=1)
        data.pop("bmc_ip")
        self.assertFalse(self.proxy.add_host(data))
        self.assertEqual(self.proxy.session.query(RawHost).count(), 0)

    def test_update_host_info_filters_non_writable_fields(self):
        self.proxy.insert(RawHost, self.make_host_data(index=1))
        self.assertTrue(self.proxy.update_host_info({
            "host_id": self.host_id_of(1),
            "host_name": "renamed-host",
            "installation_round": "client-supplied-round",
            "unexpected": "ignored",
        }))
        row = self.proxy.session.query(RawHost).one()
        self.assertEqual(row.host_name, "renamed-host")
        self.assertIsNone(row.installation_round)

    def test_query_hosts_by_status_batch(self):
        t1 = datetime(2026, 2, 1, 0, 0, 0)
        t2 = datetime(2026, 2, 2, 0, 0, 0)
        t3 = datetime(2026, 2, 3, 0, 0, 0)
        self.proxy.insert(RawHost, self.make_host_data(
            index=1, status=3, update_time=t1))
        self.proxy.insert(RawHost, self.make_host_data(
            index=2, status=3, update_time=t2))
        self.proxy.insert(RawHost, self.make_host_data(
            index=3, status=4, update_time=t3))
        ok, hosts = self.proxy.query_hosts_by_status_batch(3, 2)
        self.assertTrue(ok)
        # asc(update_time): only status=3 rows returned
        self.assertEqual([host.host_id for host in hosts],
                         [self.host_id_of(1), self.host_id_of(2)])

    def test_query_hosts_by_status_batch_keyset_cursor(self):
        t1 = datetime(2026, 2, 1, 0, 0, 0)
        t2 = datetime(2026, 2, 2, 0, 0, 0)
        t3 = datetime(2026, 2, 3, 0, 0, 0)
        for index, t in enumerate((t1, t2, t3), start=1):
            self.proxy.insert(RawHost, self.make_host_data(
                index=index, status=3, update_time=t))
        ok, hosts = self.proxy.query_hosts_by_status_batch(
            3, 10, after_update_time=t2, after_host_id=self.host_id_of(2))
        self.assertTrue(ok)
        self.assertEqual([host.host_id for host in hosts],
                         [self.host_id_of(3)])

    def test_query_hosts_by_status_batch_db_error(self):
        self.proxy.session = MagicMock()
        self.proxy.session.query.side_effect = \
            SQLAlchemyError("connection lost")
        ok, hosts = self.proxy.query_hosts_by_status_batch(3, 10)
        self.assertFalse(ok)
        self.assertEqual(hosts, [])

    def test_query_existing_identities_empty_input(self):
        ok, rows = self.proxy.query_existing_identities(set(), set())
        self.assertTrue(ok)
        self.assertEqual(rows, [])

    def test_query_existing_identities(self):
        self.proxy.insert(RawHost, self.make_host_data(index=1))
        self.proxy.insert(RawHost, self.make_host_data(index=2))
        self.proxy.insert(RawHost, self.make_host_data(index=3))
        ok, rows = self.proxy.query_existing_identities(
            {"192.0.2.1"}, {"AA:BB:CC:DD:EE:02"})
        self.assertTrue(ok)
        self.assertEqual(len(rows), 2)

    def test_query_existing_identities_db_error(self):
        self.proxy.session = MagicMock()
        self.proxy.session.query.side_effect = \
            SQLAlchemyError("connection lost")
        ok, rows = self.proxy.query_existing_identities({"192.0.2.1"}, set())
        self.assertFalse(ok)
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
