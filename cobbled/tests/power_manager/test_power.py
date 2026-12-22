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
"""电源请求校验、逐机调度、预算与审计。"""

import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from flask import Flask
from flask_restful import Api
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from cobbled.conf import configuration
from cobbled.conf.constant import RouteCons
from cobbled.database.table import Base, InstallationCleanup, RawHost
from cobbled.power_manager import view
from cobbled.power_manager.ipmi import IpmiClient, IpmiControlOutcome, IpmiQueryOutcome
from cobbled.power_manager.service import PowerService


HOST = "550e8400-e29b-41d4-a716-446655440000"
QUERY = RouteCons.QUERY_POWER_STATUS
CONTROL = RouteCons.CONTROL_POWER


class TestPower(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine)
        with self.sessions() as session:
            session.add(RawHost(host_id=HOST, host_name="node", bmc_ip="192.0.2.1",
                                bmc_user_name="user", bmc_passwd="encrypted", host_mac="aa:bb:cc:dd:ee:ff"))
            session.commit()
        self.ipmi = Mock()
        self.ipmi.query_status.return_value = IpmiQueryOutcome(True, "on", "passed")
        self.ipmi.control.return_value = IpmiControlOutcome("accepted")
        self.now = 0
        self.store_open = False
        self.service = PowerService(self.store, self.ipmi, monotonic_func=lambda: self.now,
                                    decrypt_func=Mock(return_value="private-password"))
        app = Flask(__name__)
        api = Api(app)
        api.add_resource(view.QueryPowerStatus, QUERY)
        api.add_resource(view.ControlPower, CONTROL)
        self.client = app.test_client()
        self.body = {"host_list": [{"host_id": " " + HOST.upper()}]}
        self.control = dict(self.body, action="power_soft")
        factory = patch.object(view, "PowerService", return_value=self.service)
        self.factory = factory.start()
        self.addCleanup(factory.stop)
        config = patch.object(configuration, "host", {"CHECK_BMC_CONNECTION": 0})
        config.start()
        self.addCleanup(config.stop)

    @contextmanager
    def store(self):
        with self.sessions() as session:
            self.store_open = True
            try:
                yield SimpleNamespace(session=session)
            finally:
                self.store_open = False

    def test_invalid_before_service(self):
        invalid = [None, {}, [], [1], [{}], [{"host_id": 1}], [{"host_id": "bad"}],
                   [{"host_id": HOST, "bmc_ip": "192.0.2.1"}], self.body["host_list"] + [{"host_id": HOST}],
                   [{"host_id": str(uuid4())} for _ in range(11)]]
        for hosts in invalid:
            for path, body in [(QUERY, self.body), (CONTROL, self.control)]:
                self.assertEqual(self.client.post(path, json=dict(body, host_list=hosts)).status_code, 400)
        for path, body in [(QUERY, []), (QUERY, self.control), (CONTROL, self.body),
                           (CONTROL, dict(self.control, bmc_passwd="extra")),
                           (CONTROL, dict(self.body, action=[])), (CONTROL, dict(self.body, action="power off"))]:
            self.assertEqual(self.client.post(path, json=body).status_code, 400)
        self.factory.assert_not_called()
        self.assertFalse(self.ipmi.mock_calls)

    def test_modes(self):
        for raw in ("off", "", "wrong", 1, " Query "):
            configuration.host["BMC_POWER_MODE"] = raw
            self.assertEqual(self.client.post(CONTROL, json=self.control).status_code, 503)
            if raw != " Query ":
                self.assertEqual(self.client.post(QUERY, json=self.body).status_code, 503)
        self.factory.assert_not_called()
        self.assertFalse(self.ipmi.mock_calls)
        self.assertEqual(self.client.post(QUERY, json=self.body).status_code, 200)
        configuration.host["BMC_POWER_MODE"] = "CONTROL"
        response = self.client.post(CONTROL, json=self.control)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["data"][0]["result"], "accepted")
        self.ipmi.control.assert_called_once_with("192.0.2.1", "user", "private-password", "power_soft", timeout=5)

    def test_query_snapshot_and_order_with_connection_check_disabled(self):
        def probe(*args, **kwargs):
            self.assertFalse(self.store_open)
            return IpmiQueryOutcome(True, "off", "passed")

        self.ipmi.query_status.side_effect = probe
        hosts = self.body["host_list"] + [{"host_id": str(uuid4())} for _ in range(9)]
        response = self.client.post(QUERY, json={"host_list": hosts})
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual((body["code"], body["msg"]), (200, "处理完成"))
        self.assertEqual(body["data"][0], dict(host_id=HOST, result="succeed", bmc_check="passed",
                                              power_state="off", reason_code=None, reason=None))
        for item, host in zip(body["data"][1:], hosts[1:]):
            self.assertEqual(item["host_id"], host["host_id"])
            self.assertEqual(item["reason_code"], "HOST_NOT_FOUND")
        self.ipmi.query_status.assert_called_once()

    def test_credentials_and_missing_host(self):
        for value in ("", "invalid\0password", RuntimeError("private-password")):
            self.service.decrypt.side_effect = [value, value]
            for item in (self.service.query_power_status([HOST])[0], self.write()):
                self.assertEqual(item["reason_code"], "CREDENTIAL_ERROR")
        self.assertEqual(self.service.control_power(["missing"], "power_on")[0]["reason_code"], "HOST_NOT_FOUND")
        self.assertFalse(self.ipmi.mock_calls)

    def write(self, action="power_soft"):
        return self.service.control_power([HOST], action)[0]

    def test_db_errors_and_busy(self):
        for errno, expected in [(3572, "BUSY"), (1205, "DB_ERROR")]:
            self.service.host_store = Mock(side_effect=OperationalError("", {}, Exception(errno, "private")))
            self.assertEqual(self.write()["reason_code"], expected)
            self.assertEqual(self.service.query_power_status([HOST])[0]["reason_code"], "DB_ERROR")

    def test_installation_exclusion(self):
        with self.sessions() as session:
            session.get(RawHost, HOST).status = 3
            session.commit()
            self.assertEqual(self.write()["reason_code"], "INSTALLING")
            session.get(RawHost, HOST).status = 4
            session.add(InstallationCleanup(host_id=HOST, round_id="id", system_name="node"))
            session.commit()
            self.assertEqual(self.write()["reason_code"], "CLEANUP_PENDING")
        self.assertFalse(self.ipmi.mock_calls)

    def test_preconditions_and_failed_probe(self):
        for action, state, reason in [("power_on", "on", "ALREADY_ON"), ("power_soft", "off", "ALREADY_OFF"),
                                      ("power_off", "off", "ALREADY_OFF"), ("power_reset", "off", "RESET_REQUIRES_ON")]:
            self.ipmi.query_status.return_value = IpmiQueryOutcome(True, state, "passed")
            item = self.write(action)
            self.assertEqual((item["result"], item["reason_code"], item["power_state"]), ("skipped", reason, state))
        for code in ("QUERY_FAILED", "TOOL_UNAVAILABLE", "UNRECOGNIZED_OUTPUT"):
            self.ipmi.query_status.return_value = IpmiQueryOutcome(False, "unknown", "unknown", code, "reason")
            self.assertEqual(self.write()["reason_code"], code)
        self.ipmi.control.assert_not_called()

    def test_query_budget(self):
        def decrypt(value):
            self.now = 29
            return "password"

        def probe(*args, **kwargs):
            self.now = 30
            return IpmiQueryOutcome(True, "on", "passed")

        self.service.decrypt = decrypt
        self.ipmi.query_status.side_effect = probe
        items = self.service.query_power_status([HOST, "other"])
        self.assertEqual(self.ipmi.query_status.call_args.kwargs["timeout"], 1)
        self.assertEqual(items[1]["reason_code"], "BATCH_DEADLINE")
        self.assertEqual(items[1]["bmc_check"], "unknown")

    def test_write_budget_before_and_after_query(self):
        def probe(*args, **kwargs):
            self.now = 25.01
            return IpmiQueryOutcome(True, "on", "passed")

        self.ipmi.query_status.side_effect = probe
        items = self.service.control_power([HOST, "other"], "power_reset")
        self.assertEqual([item["reason_code"] for item in items], ["BATCH_DEADLINE"] * 2)
        self.assertEqual([item["power_state"] for item in items], ["on", "unknown"])
        self.ipmi.control.assert_not_called()

    def test_write_budget_after_decryption(self):
        def decrypt(value):
            self.now = 26
            return "password"

        self.service.decrypt = decrypt
        self.assertEqual(self.write()["reason_code"], "BATCH_DEADLINE")
        self.assertFalse(self.ipmi.mock_calls)

    def test_control_at_exact_budget_preserves_state_and_does_not_retry(self):
        def probe(*args, **kwargs):
            self.now = 25
            return IpmiQueryOutcome(True, "on", "passed")

        self.ipmi.query_status.side_effect = probe
        self.ipmi.control.return_value = IpmiControlOutcome("unknown", "CONTROL_UNCERTAIN", "超时")
        item = self.write()
        self.assertEqual((item["power_state"], item["result"], item["reason_code"]),
                         ("on", "unknown", "CONTROL_UNCERTAIN"))
        self.assertNotIn("bmc_check", item)
        self.ipmi.control.assert_called_once_with("192.0.2.1", "user", "private-password", "power_soft", timeout=5)

    def test_shared_limit_and_exception_release(self):
        slots = PowerService().semaphore
        self.assertIs(slots, self.service.semaphore)
        self.ipmi.query_status.side_effect = RuntimeError("private-password")
        self.assertEqual(self.client.post(CONTROL, json=self.control).status_code, 500)
        self.assertFalse(self.store_open)
        for _ in range(2):
            self.assertTrue(slots.acquire(blocking=False))
            self.addCleanup(slots.release)
        self.assertEqual(self.client.post(QUERY, json=self.body).status_code, 503)
        self.assertEqual(self.client.post(CONTROL, json=self.control).status_code, 503)
        self.ipmi.query_status.assert_called_once()

    def test_safe_audit_and_response(self):
        self.service.ipmi = IpmiClient()
        with patch("subprocess.Popen") as spawn, self.assertLogs("cobbled.log.log", level="INFO") as logs:
            spawn.return_value.returncode = 0
            spawn.return_value.communicate.return_value = ("private-output", "private-output")
            response = self.client.post(CONTROL, json=self.control)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("power_audit client_ip=127.0.0.1 host_id=" + HOST +
                      " action=power_soft result=failed reason_code=UNRECOGNIZED_OUTPUT duration_ms=0", logs.output[0])
        for secret in ("private-password", "private-output", "IPMI_PASSWORD"):
            self.assertNotIn(secret, str(spawn.call_args.args) + str(logs.output) + response.get_data(as_text=True))
