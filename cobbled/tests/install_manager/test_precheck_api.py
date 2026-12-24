"""HTTP contracts for the precheck and installation request boundary."""

import unittest
from unittest.mock import patch

from flask import Flask
from flask_restful import Api

from cobbled.conf.constant import InstallCons, RouteCons
from cobbled.install_manager import view
from cobbled.install_manager.workflow import InstallationResult


PRECHECK = "/cobbler/precheckInstall"
INSTALL = "/cobbler/autoInstall"
HOST_ID = "550e8400-e29b-41d4-a716-446655440000"
INVALID_GATEWAYS = (False, 0, [], "999.1.1.1")


class TestPrecheckAPI(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        api = Api(app)
        api.add_resource(view.PrecheckInstall, RouteCons.PRECHECK_INSTALL)
        api.add_resource(view.AutoInstall, RouteCons.AUTO_INSTALL)
        self.client = app.test_client()
        self.payload = {
            "host_list": [{"bmc_ip": "192.0.2.1"}],
            "iso_name": "test", "arch": "x86_64", "ks_name": "test",
        }

    @patch.object(view, "PrecheckInstallWorkflow")
    def test_invalid_requests_stop_before_workflow_construction(self, factory):
        first = {"bmc_ip": "192.0.2.1"}
        second = {"bmc_ip": "192.0.2.2"}
        invalid = [
            {"iso_name": "../test"}, {"arch": "invalid"}, {"ks_name": "../test"},
            {"script_name": False}, {"script_name": "../test"}, {"install_rpm": ["vim"]},
            {"reuse_host_ip": 0}, {"unknown": None}, {"host_list": []}, {"host_list": [None]},
            {"host_list": [{}]}, {"host_list": [{"bmc_ip": "invalid"}]},
            {"host_list": [dict(first, extra=True)]}, {"host_list": [dict(first, host_id=False)]},
            {"host_list": [first, first]},
            {"host_list": [dict(first, host_ip="192.0.2.10"), dict(second, host_ip="192.0.2.10")]},
        ]
        invalid.extend({"gateway": value} for value in INVALID_GATEWAYS)
        for duplicate in (HOST_ID, HOST_ID.upper(), f" {HOST_ID} "):
            invalid.append({"host_list": [dict(first, host_id=HOST_ID), dict(second, host_id=duplicate)]})
        requests = [{**self.payload, **fields} for fields in invalid]
        requests.extend({k: v for k, v in self.payload.items() if k != missing} for missing in self.payload)
        for payload in requests:
            with self.subTest(payload=payload):
                response = self.client.post(PRECHECK, json=payload)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json["code"], 400)
                factory.assert_not_called()

    def test_normalization_does_not_modify_input(self):
        host = {"bmc_ip": "192.0.2.1", "host_id": HOST_ID.upper()}
        payload = dict(self.payload, host_list=[host])
        params, error = view._parse_install_request(payload, strict_fields=True)
        self.assertIsNone(error)
        self.assertIsNot(params["host_list"], payload["host_list"])
        self.assertEqual(params["host_list"][0]["host_id"], HOST_ID)
        self.assertEqual(host["host_id"], HOST_ID.upper())

    @patch.object(view, "PrecheckInstallWorkflow")
    def test_structured_result_and_settings(self, factory):
        data = {
            "ready": False, "shared_ok": False, "shared_checks": [], "ip_pool": None,
            "summary": {"total": 1, "passed": 0, "failed": 0, "skipped": 1},
            "hosts": [{"bmc_ip": "192.0.2.1", "result": "skipped"}],
        }
        factory.return_value.run.return_value = data
        payload = dict(self.payload, gateway="192.0.2.254", reuse_host_ip=False)
        with patch.dict(view.configuration.host, CHECK_BMC_CONNECTION=0, ENABLE_INSTALL_LOG_CHECK=1):
            response = self.client.post(PRECHECK, json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"code": 200, "msg": InstallCons.PRECHECK_SUCCESS_TIPS, "data": data})
        factory.return_value.run.assert_called_once_with(**payload, script_name=None, install_rpm=None)
        settings = factory.call_args.args[0]
        self.assertEqual(settings.check_bmc_connection, 0)
        self.assertIs(settings.enable_install_log_check, True)
        self.assertIs(factory.call_args.kwargs["host_store"], view.HostProxy)
        with patch.object(view, "RemoteServer") as remote:
            connect = factory.call_args.kwargs["connect_cobbler"]
            connect()
            remote.assert_called_once_with(timeout=InstallCons.PRECHECK_COBBLER_TIMEOUT)
            connect(timeout=2)
            remote.assert_called_with(timeout=2)

    @patch.object(view, "PrecheckInstallWorkflow")
    def test_errors_are_sanitized(self, factory):
        for error, status, message in (
            (view.PrecheckConcurrencyLimitError(), 503, InstallCons.PRECHECK_BUSY_TIPS),
            (view.PrecheckDatabaseError(), 500, InstallCons.PRECHECK_DATABASE_ERROR_TIPS),
            (RuntimeError("secret-password"), 500, "预检执行失败"),
        ):
            with self.subTest(status=status), patch.object(view, "LOGGER") as logger:
                factory.return_value.run.side_effect = error
                response = self.client.post(PRECHECK, json=self.payload)
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json, {"code": status, "msg": message})
                self.assertNotIn("secret-password", str(logger.mock_calls))

    @patch.object(view, "InstallationWorkflow")
    def test_auto_install_preserves_host_keys_and_accepts_extra_fields(self, factory):
        factory.return_value.run.return_value = InstallationResult(200, "ok")
        hosts = [{"bmc_ip": "192.0.2.1", "extra": True}, {"bmc_ip": "192.0.2.2"}]
        for gateway in (None, ""):
            payload = dict(self.payload, host_list=hosts, extra=True, gateway=gateway)
            response = self.client.post(INSTALL, json=payload)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(factory.return_value.run.call_args.kwargs["host_list"], hosts)
        with patch.object(view, "RemoteServer") as remote:
            connect = factory.call_args.kwargs["connect_cobbler"]
            connect()
            remote.assert_called_once_with(timeout=30)
            connect(timeout=2)
            remote.assert_called_with(timeout=2)

    @patch.object(view, "InstallationWorkflow")
    def test_auto_install_rejects_invalid_gateways(self, factory):
        for gateway in INVALID_GATEWAYS:
            with self.subTest(gateway=gateway):
                response = self.client.post(INSTALL, json=dict(self.payload, gateway=gateway))
                self.assertEqual(response.status_code, 400)
                factory.assert_not_called()
