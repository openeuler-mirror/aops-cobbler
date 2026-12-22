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
"""Cancel installation API, workflow, and lifecycle behavior tests."""

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from flask import Flask
from flask_restful import Api
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from cobbled.conf.constant import HostCons, InstallCons, RouteCons
from cobbled.database.host import HostProxy
from cobbled.database.table import Base, InstallationCleanup, RawHost
from cobbled.install_manager import view
from cobbled.install_manager.lifecycle import InstallationConflict, InstallationLifecycle
from cobbled.install_manager.workflow import CancelInstallationWorkflow


class _SessionHostProxy(HostProxy):
    """HostProxy bound to an isolated SQLite sessionmaker for tests."""

    def __init__(self, session_factory):
        self._session_factory = session_factory
        self.session = None

    def __enter__(self):
        self.session = self._session_factory()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.session is not None:
            self.session.close()


class TestCancelInstall(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.engine = create_engine("sqlite:///" + str(Path(directory.name) / "test.db"))
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.now = datetime(2026, 12, 4, 12, 0, 0)

        self.remote = Mock()
        self.remote.get_system.side_effect = lambda name: {"name": name}
        self.remote.remove_system.return_value = True
        self.remote.sync_dhcp.return_value = True
        self.connect = Mock(return_value=(self.remote, "token"))

        self.power = Mock()
        self.power.set_boot_disk.return_value = 0
        self.power.power_off.return_value = 0

        self.app = Flask(__name__)
        api = Api(self.app)
        api.add_resource(view.CancelInstall, RouteCons.CANCEL_INSTALL)
        self.client = self.app.test_client()

    def _host_store(self):
        return _SessionHostProxy(self.sessions)

    def _lifecycle(self, session):
        return InstallationLifecycle(session, clock=lambda: self.now)

    def _add_host(self, *, host_id=None, host_name="node-01", bmc_ip="192.0.2.10",
                  host_ip="10.10.192.210", host_mac="52:54:00:ab:cd:10",
                  status=0, start_install=False, legacy_round_missing=False):
        host_id = host_id or str(uuid4())
        with self.sessions() as session:
            session.add(RawHost(
                host_id=host_id,
                host_name=host_name,
                bmc_ip=bmc_ip,
                bmc_user_name="admin",
                bmc_passwd="encrypted-secret-passwd",
                host_ip=host_ip,
                host_mac=host_mac,
                status=3 if legacy_round_missing else status,
                update_time=self.now,
            ))
            session.commit()
            if start_install:
                round_id, system_name = self._lifecycle(session).begin(host_id)
                return host_id, round_id, system_name
        return host_id, None, None

    def _post_cancel(self, payload):
        with patch.object(view, "HostProxy", side_effect=self._host_store), \
                patch.object(view, "IPMIPower", return_value=self.power), \
                patch.object(view, "RemoteServer") as remote_cls, \
                patch.object(
                    view, "CancelInstallationWorkflow",
                    side_effect=lambda connect_cobbler, host_store, power: CancelInstallationWorkflow(
                        connect_cobbler=connect_cobbler,
                        host_store=host_store,
                        power=power,
                        lifecycle_factory=self._lifecycle,
                    ),
                ):
            remote_cls.return_value.get_remote_server.side_effect = self.connect
            return self.client.post(RouteCons.CANCEL_INSTALL, json=payload)

    def test_validation_rejects_invalid_requests_with_400(self):
        valid_id = str(uuid4())
        valid_round = str(uuid4())
        invalid_payloads = [
            {"host_list": []},
            {"host_list": [{"host_id": str(uuid4())} for _ in range(101)]},
            {"host_list": ["not-a-dict"]},
            {"host_list": [{}]},
            {"host_list": [{"host_id": "", "bmc_ip": ""}]},
            {"host_list": [{"host_id": "not-a-uuid"}]},
            {"host_list": [{"host_id": 12345}]},
            {"host_list": [{"bmc_ip": "999.0.0.1"}]},
            {"host_list": [{"bmc_ip": 12345}]},
            {"host_list": [{"host_id": valid_id, "installation_round": "bad-round"}]},
            {"host_list": [{"host_id": valid_id, "installation_round": valid_round.upper()}]},
            {"host_list": [{"host_id": valid_id, "installation_round": 123}]},
            {"host_list": [{"host_id": valid_id}], "power_action": "reset"},
            {"host_list": [{"host_id": valid_id}], "power_action": 123},
            {"host_list": [{"host_id": valid_id}], "power_action": True},
        ]
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                resp = self._post_cancel(payload)
                self.assertEqual(resp.status_code, 400)
                self.assertEqual(resp.get_json()["code"], 400)

    def test_cancel_by_host_id_and_bmc_ip_cleans_immediately_and_allows_reinstall(self):
        host1_id, round1, sys1 = self._add_host(
            host_name="node-01", bmc_ip="192.0.2.11", host_ip="10.10.192.211",
            host_mac="52:54:00:ab:cd:11", start_install=True)
        host2_id, round2, sys2 = self._add_host(
            host_name="node-02", bmc_ip="192.0.2.12", host_ip="10.10.192.212",
            host_mac="52:54:00:ab:cd:12", start_install=True)

        resp = self._post_cancel({
            "host_list": [
                {"host_id": host1_id, "installation_round": round1},
                {"bmc_ip": "192.0.2.12"},
            ],
        })
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(body["code"], 200)
        self.assertEqual(len(body["data"]), 2)

        for item, expected_id, expected_ip, expected_round in (
            (body["data"][0], host1_id, "10.10.192.211", round1),
            (body["data"][1], host2_id, "10.10.192.212", round2),
        ):
            self.assertEqual(item["host_id"], expected_id)
            self.assertEqual(item["host_ip"], expected_ip)
            self.assertEqual(item["installation_round"], expected_round)
            self.assertEqual(item["result"], "succeed")
            self.assertEqual(item["reason"], "")
            self.assertEqual(item["cleanup_state"], "done")
            self.assertEqual(item["power_action"], "none")
            self.assertEqual(item["power_action_result"], "skipped")
            self.assertEqual(item["warning"], "")
            self.assertNotIn("bmc_passwd", item)
            self.assertNotIn("bmc_user_name", item)

        self.power.set_boot_disk.assert_not_called()
        self.power.power_off.assert_not_called()
        self.assertEqual(self.remote.remove_system.call_count, 2)
        self.remote.remove_system.assert_any_call(sys1, "token")
        self.remote.remove_system.assert_any_call(sys2, "token")

        with self.sessions() as session:
            host1 = session.get(RawHost, host1_id)
            self.assertEqual(host1.status, 4)
            self.assertEqual(host1.host_ip, "10.10.192.211")
            self.assertEqual(session.get(InstallationCleanup, host1_id).state, "done")
            new_round, _ = self._lifecycle(session).begin(host1_id)
            self.assertNotEqual(new_round, round1)

    def test_partial_success_and_conflict_reasons(self):
        ok_id, ok_round, _ = self._add_host(
            host_name="node-ok", bmc_ip="192.0.2.20", host_ip="10.10.192.220",
            host_mac="52:54:00:ab:cd:20", start_install=True)
        idle_id, _, _ = self._add_host(
            host_name="node-idle", bmc_ip="192.0.2.21", host_ip=None,
            host_mac="52:54:00:ab:cd:21", status=0)
        legacy_id, _, _ = self._add_host(
            host_name="node-legacy", bmc_ip="192.0.2.22", host_ip=None,
            host_mac="52:54:00:ab:cd:22", legacy_round_missing=True)
        mismatch_id, _, _ = self._add_host(
            host_name="node-round", bmc_ip="192.0.2.23", host_ip="10.10.192.223",
            host_mac="52:54:00:ab:cd:23", start_install=True)
        missing_id = str(uuid4())

        resp = self._post_cancel({
            "host_list": [
                {"host_id": ok_id, "bmc_ip": "192.0.2.20", "installation_round": ok_round},
                {"host_id": ok_id, "bmc_ip": "192.0.2.20"},
                {"host_id": mismatch_id, "bmc_ip": "192.0.2.99"},
                {"host_id": missing_id},
                {"host_id": idle_id},
                {"host_id": legacy_id},
                {"host_id": mismatch_id, "installation_round": str(uuid4())},
            ],
        })
        self.assertEqual(resp.status_code, 200)
        items = resp.get_json()["data"]
        self.assertEqual(len(items), 7)

        self.assertEqual(items[0]["result"], "succeed")
        self.assertEqual(items[1]["result"], "failed")
        self.assertEqual(items[1]["reason"], InstallCons.CANCEL_HOST_NOT_INSTALLING_TIPS)
        self.assertEqual(items[1]["cleanup_state"], "")

        self.assertEqual(items[2]["result"], "failed")
        self.assertEqual(items[2]["reason"], InstallCons.CANCEL_HOST_IDENTIFIER_MISMATCH_TIPS)

        self.assertEqual(items[3]["result"], "failed")
        self.assertEqual(items[3]["reason"], HostCons.CHECK_HOST_EXITS_TIPS)

        self.assertEqual(items[4]["result"], "failed")
        self.assertEqual(items[4]["reason"], InstallCons.CANCEL_HOST_NOT_INSTALLING_TIPS)

        self.assertEqual(items[5]["result"], "failed")
        self.assertEqual(items[5]["reason"], InstallCons.CANCEL_LEGACY_ROUND_MISSING_TIPS)

        self.assertEqual(items[6]["result"], "failed")
        self.assertEqual(items[6]["reason"], "安装轮次缺失或不匹配")

        with self.sessions() as session:
            self.assertEqual(session.get(RawHost, mismatch_id).status, 3)

    def test_cobbler_outage_falls_back_to_pending_and_recovers_via_clean_due(self):
        host_id, round_id, sys_name = self._add_host(
            host_name="node-cobbler", bmc_ip="192.0.2.30", host_ip="10.10.192.230",
            host_mac="52:54:00:ab:cd:30", start_install=True)
        self.connect.side_effect = RuntimeError("xmlrpc auth failed: secret-token-123")

        resp = self._post_cancel({"host_list": [{"host_id": host_id}]})
        self.assertEqual(resp.status_code, 200)
        item = resp.get_json()["data"][0]
        self.assertEqual(item["result"], "succeed")
        self.assertEqual(item["cleanup_state"], "pending")
        self.assertTrue(item["warning"])
        self.assertNotIn("secret-token-123", item["warning"])
        self.assertNotIn("bmc_passwd", item)
        self.assertNotIn("bmc_user_name", item)

        with self.sessions() as session:
            self.assertEqual(session.get(RawHost, host_id).status, 4)
            task = session.get(InstallationCleanup, host_id)
            self.assertEqual(task.state, "pending")
            self.assertEqual(task.failures, 1)
            with self.assertRaises(InstallationConflict):
                self._lifecycle(session).begin(host_id)

            self.connect.side_effect = None
            self.connect.return_value = (self.remote, "token")
            self.now += timedelta(seconds=301)
            self._lifecycle(session).clean_due(self.connect)
            self.assertEqual(session.get(InstallationCleanup, host_id).state, "done")
            self.remote.remove_system.assert_called_once_with(sys_name, "token")

            new_round, _ = self._lifecycle(session).begin(host_id)
            self.assertNotEqual(new_round, round_id)

    def test_cancel_guard_skips_stale_action_and_still_cleans(self):
        host_id, _, _ = self._add_host(start_install=True)
        with patch.object(InstallationLifecycle, "cancel_power_guard") as guard:
            guard.return_value.__enter__.return_value = False
            response = self._post_cancel({"host_list": [{"host_id": host_id}], "power_action": "power_off"})
        item = response.get_json()["data"][0]
        self.assertEqual(item["power_action_result"], "skipped")
        self.assertIn("跳过", item["warning"])
        self.assertEqual(item["cleanup_state"], "done")
        self.power.power_off.assert_not_called()

    def test_ipmi_actions_succeed_and_failures_do_not_rollback_cancel(self):
        host1_id, _, _ = self._add_host(
            host_name="node-boot", bmc_ip="192.0.2.41", host_ip="10.10.192.241",
            host_mac="52:54:00:ab:cd:41", start_install=True)
        host2_id, _, _ = self._add_host(
            host_name="node-off", bmc_ip="192.0.2.42", host_ip="10.10.192.242",
            host_mac="52:54:00:ab:cd:42", start_install=True)
        host3_id, _, _ = self._add_host(
            host_name="node-fail", bmc_ip="192.0.2.43", host_ip="10.10.192.243",
            host_mac="52:54:00:ab:cd:43", start_install=True)
        host4_id, _, _ = self._add_host(
            host_name="node-exc", bmc_ip="192.0.2.44", host_ip="10.10.192.244",
            host_mac="52:54:00:ab:cd:44", start_install=True)

        def boot_disk(snapshot, *, timeout):
            self.assertEqual(timeout, 15)
            self.connect.assert_not_called()
            with self.sessions() as observer:
                self.assertEqual(observer.get(RawHost, host1_id).status, 4)
                self.assertEqual(observer.get(InstallationCleanup, host1_id).state, "pending")
            return 0

        self.power.set_boot_disk.side_effect = boot_disk
        resp1 = self._post_cancel({
            "host_list": [{"host_id": host1_id}],
            "power_action": "boot_disk",
        })
        item1 = resp1.get_json()["data"][0]
        self.assertEqual(item1["result"], "succeed")
        self.assertEqual(item1["power_action"], "boot_disk")
        self.assertEqual(item1["power_action_result"], "succeed")
        self.assertEqual(item1["warning"], "")
        self.power.set_boot_disk.assert_called_once()

        resp2 = self._post_cancel({
            "host_list": [{"host_id": host2_id}],
            "power_action": "power_off",
        })
        item2 = resp2.get_json()["data"][0]
        self.assertEqual(item2["result"], "succeed")
        self.assertEqual(item2["power_action"], "power_off")
        self.assertEqual(item2["power_action_result"], "succeed")
        self.assertEqual(item2["warning"], "")
        self.power.power_off.assert_called_once()
        self.assertEqual(self.power.power_off.call_args.kwargs, {"timeout": 15})

        self.power.set_boot_disk.side_effect = None
        self.power.set_boot_disk.return_value = 1
        resp3 = self._post_cancel({
            "host_list": [{"host_id": host3_id}],
            "power_action": "boot_disk",
        })
        item3 = resp3.get_json()["data"][0]
        self.assertEqual(item3["result"], "succeed")
        self.assertEqual(item3["cleanup_state"], "done")
        self.assertEqual(item3["power_action_result"], "failed")
        self.assertEqual(item3["warning"], InstallCons.CANCEL_IPMI_BOOT_DISK_FAILED_TIPS)

        self.power.power_off.side_effect = RuntimeError("bmc unreachable")
        with self.assertLogs("cobbled.log.log", level="ERROR") as logs:
            resp4 = self._post_cancel({
                "host_list": [{"host_id": host4_id}],
                "power_action": "power_off",
            })
        item4 = resp4.get_json()["data"][0]
        self.assertEqual(item4["result"], "succeed")
        self.assertEqual(item4["cleanup_state"], "done")
        self.assertEqual(item4["power_action_result"], "failed")
        self.assertEqual(item4["warning"], InstallCons.CANCEL_IPMI_POWER_OFF_FAILED_TIPS)
        self.assertTrue(
            any("Traceback" in line and "RuntimeError: bmc unreachable" in line
                for line in logs.output),
            logs.output,
        )

        with self.sessions() as session:
            self.assertEqual(session.get(RawHost, host3_id).status, 4)
            self.assertEqual(session.get(RawHost, host4_id).status, 4)
            self.assertEqual(session.get(InstallationCleanup, host3_id).state, "done")
            self.assertEqual(session.get(InstallationCleanup, host4_id).state, "done")

    def test_late_notify_same_round_vs_new_round_and_host_ip_retained(self):
        host1_id, round1, _ = self._add_host(
            host_name="node-late1", bmc_ip="192.0.2.51", host_ip="10.10.192.251",
            host_mac="52:54:00:ab:cd:51", start_install=True)
        host2_id, round2, _ = self._add_host(
            host_name="node-late2", bmc_ip="192.0.2.52", host_ip="10.10.192.252",
            host_mac="52:54:00:ab:cd:52", start_install=True)

        resp = self._post_cancel({
            "host_list": [{"host_id": host1_id}, {"host_id": host2_id}],
        })
        self.assertEqual(resp.status_code, 200)

        with self.sessions() as session:
            lifecycle = self._lifecycle(session)
            self.assertEqual(session.get(RawHost, host1_id).host_ip, "10.10.192.251")
            lifecycle.notify("192.0.2.51", round1, "10.10.192.251", succeeded=True)
            self.assertEqual(session.get(RawHost, host1_id).status, 1)

            new_round2, _ = lifecycle.begin(host2_id)
            with self.assertRaises(InstallationConflict):
                lifecycle.notify("192.0.2.52", round2, "10.10.192.252", succeeded=True)
            host2 = session.get(RawHost, host2_id)
            self.assertEqual(host2.status, 3)
            self.assertEqual(host2.installation_round, new_round2)

    def test_clean_host_releases_transaction_during_remote_rpc_and_allows_concurrent_notify(self):
        host_id, round_id, _ = self._add_host(
            host_name="node-rpc", bmc_ip="192.0.2.61", host_ip="10.10.192.61",
            host_mac="52:54:00:ab:cd:61", start_install=True)
        with self.sessions() as session:
            lifecycle = self._lifecycle(session)
            lifecycle.cancel(host_id, expected_round_id=round_id)

            in_tx_during_rpc = []

            def remove_system(name, token):
                in_tx_during_rpc.append(session.in_transaction())
                with self.sessions() as concurrent_session:
                    self._lifecycle(concurrent_session).notify(
                        "192.0.2.61", round_id, "10.10.192.61", succeeded=True)
                return True

            self.remote.remove_system.side_effect = remove_system
            state, error = lifecycle.clean_host(host_id, self.connect)

            self.assertEqual(in_tx_during_rpc, [False])
            self.assertEqual(state, "done")
            self.assertIsNone(error)

        with self.sessions() as observer:
            self.assertEqual(observer.get(RawHost, host_id).status, 1)
            self.assertEqual(observer.get(InstallationCleanup, host_id).state, "done")

    def test_clean_host_preserves_concurrently_completed_cleanup(self):
        host_id, round_id, _ = self._add_host(
            host_name="node-race", bmc_ip="192.0.2.62", host_ip="10.10.192.62",
            host_mac="52:54:00:ab:cd:62", start_install=True)
        with self.sessions() as session:
            lifecycle = self._lifecycle(session)
            lifecycle.cancel(host_id, expected_round_id=round_id)

            def remove_system(name, token):
                with self.sessions() as other_session:
                    task = other_session.get(InstallationCleanup, host_id)
                    task.state = "done"
                    task.next_attempt_at = None
                    other_session.commit()
                raise RuntimeError("late rpc failure")

            self.remote.remove_system.side_effect = remove_system
            state, error = lifecycle.clean_host(host_id, self.connect)
            self.assertEqual(state, "done")
            self.assertIsNone(error)

    def test_batch_cancel_short_circuits_cobbler_cleanup_after_connection_failure(self):
        host1_id, _, _ = self._add_host(
            host_name="node-cb1", bmc_ip="192.0.2.71", host_ip="10.10.192.71",
            host_mac="52:54:00:ab:cd:71", start_install=True)
        host2_id, _, _ = self._add_host(
            host_name="node-cb2", bmc_ip="192.0.2.72", host_ip="10.10.192.72",
            host_mac="52:54:00:ab:cd:72", start_install=True)
        self.connect.side_effect = TimeoutError("cobbler unreachable")

        resp = self._post_cancel({
            "host_list": [{"host_id": host1_id}, {"host_id": host2_id}],
        })
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()["data"]
        self.assertEqual([item["result"] for item in data], ["succeed", "succeed"])
        self.assertEqual([item["cleanup_state"] for item in data], ["pending", "pending"])
        self.assertTrue(all("TimeoutError" in item["warning"] for item in data))
        self.connect.assert_called_once()

    def test_unexpected_exception_mid_batch_returns_400_and_preserves_partial_results(self):
        host1_id, _, _ = self._add_host(
            host_name="node-ex1", bmc_ip="192.0.2.81", host_ip="10.10.192.81",
            host_mac="52:54:00:ab:cd:81", start_install=True)
        host2_id, _, _ = self._add_host(
            host_name="node-ex2", bmc_ip="192.0.2.82", host_ip="10.10.192.82",
            host_mac="52:54:00:ab:cd:82", start_install=True)

        original_query = HostProxy.query_host_by_host_id
        calls = {"count": 0}

        def flaky_query(proxy_self, target_host_id):
            calls["count"] += 1
            if calls["count"] == 2:
                raise RuntimeError("db connection lost")
            return original_query(proxy_self, target_host_id)

        with patch.object(HostProxy, "query_host_by_host_id", flaky_query):
            resp = self._post_cancel({
                "host_list": [{"host_id": host1_id}, {"host_id": host2_id}],
            })

        self.assertEqual(resp.status_code, 400)
        body = resp.get_json()
        self.assertEqual(body["code"], 400)
        self.assertEqual(body["msg"], InstallCons.CANCEL_INSTALL_FAILED_TIPS)
        self.assertNotIn("db connection lost", body["msg"])
        self.assertEqual(len(body["data"]), 2)
        self.assertEqual(body["data"][0]["result"], "succeed")
        self.assertEqual(body["data"][0]["cleanup_state"], "done")
        self.assertEqual(body["data"][1]["result"], "failed")
        self.assertEqual(body["data"][1]["reason"], InstallCons.CANCEL_INSTALL_FAILED_TIPS)
        self.assertNotIn("db connection lost", body["data"][1]["reason"])


if __name__ == "__main__":
    unittest.main()
