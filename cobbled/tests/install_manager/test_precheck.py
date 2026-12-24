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
"""Installation preview and auto-install shared validation regressions."""

import copy
import subprocess
import tempfile
import threading
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from cobbled.conf.constant import HostCons, InstallCons
from cobbled.install_manager.configuration import InstallationConfigurationError
from cobbled.install_manager.precheck import (
    PrecheckConcurrencyLimitError, PrecheckDatabaseError, PrecheckInstallWorkflow,
    validate_shared_prerequisites,
)
from cobbled.install_manager.workflow import InstallationSettings, InstallationWorkflow
from cobbled.power_manager.ipmi import IpmiClient, IpmiQueryOutcome
from cobbled.tests.install_manager import AFTER_INSTALL_TEMPLATE


def host(number, ip=None):
    return SimpleNamespace(host_id=str(number), host_name=f"host-{number}", host_mac="mac",
                           bmc_ip=f"192.0.2.{number}", bmc_user_name="admin", bmc_passwd="secret",
                           host_ip=ip, status=0)


def checks(data):
    return {item["key"]: item for item in data["shared_checks"]}


class TestPrecheck(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "sample.ks").touch()
        self.after = self.root / "after.sh"
        self.after.write_text(AFTER_INSTALL_TEMPLATE)
        self.settings = InstallationSettings(
            temp.name, temp.name, "10.0.0.9", 8888, 24, "10.0.0.1", "10.0.0.3",
            pxe_config_dir=temp.name, after_install_script=str(self.after))
        self.remote = Mock()
        self.remote.get_profiles.return_value = []
        self.remote.get_profile.return_value = {"autoinstall": "sample.ks"}
        self.connect = Mock(return_value=(self.remote, "token"))
        self.db = Mock()
        self.active = False
        self.client = Mock(spec=IpmiClient)
        self.client.query_status.return_value = IpmiQueryOutcome(True, "on", "passed")
        self.args = dict(ks_name="sample", iso_name="image", arch="x86_64")
        self.targets = [host(1)]
        self.tasks = {}
        self.clock = Mock(return_value=0)

    @contextmanager
    def store(self):
        self.active = True
        try:
            yield self.db
        finally:
            self.active = False

    def workflow(self, **kwargs):
        return PrecheckInstallWorkflow(
            self.settings, connect_cobbler=self.connect, host_store=self.store,
            ipmi_client=self.client, monotonic_func=self.clock, **kwargs)

    def preview(self, requests=None, **kwargs):
        self.db.query_hosts_with_cleanup.return_value = True, (self.targets, self.tasks)
        self.db.query_occupied_host_ips.return_value = True, [
            (target.host_id, target.host_ip) for target in self.targets if target.host_ip]
        if requests is None:
            requests = [{"bmc_ip": target.bmc_ip} for target in self.targets]
        return self.workflow().run(host_list=requests, **self.args, **kwargs)

    def test_read_only_order_redaction_and_timeout(self):
        requests = [{"bmc_ip": "192.0.2.1", "bmc_user_name": "extra", "bmc_passwd": "extra"}]
        original = copy.deepcopy(requests)

        def probe(*args, **kwargs):
            self.assertFalse(self.active)
            return IpmiQueryOutcome(True, "off", "passed")

        self.client.query_status.side_effect = probe
        data = self.preview(requests)
        self.assertTrue(data["ready"])
        self.assertEqual(requests, original)
        for value in ("bmc_user_name", "bmc_passwd", "secret", "extra"):
            self.assertNotIn(value, str(data))
        self.assertEqual(list(checks(data)), [
            "kickstart", "script", "install_rpm", "iso_profile", "network",
            "after_install_script", "pxe_dir", "ip_pool", "install_log_check"])
        self.assertEqual(checks(data)["install_log_check"]["status"], "warning")
        self.connect.assert_called_once_with(timeout=10.0)
        self.client.query_status.assert_called_once_with("192.0.2.1", "admin", "secret", timeout=5.0)
        self.assertEqual([call[0] for call in self.remote.method_calls], ["get_distro", "get_profile"])
        self.assertEqual([call[0] for call in self.db.method_calls],
                         ["query_hosts_with_cleanup", "query_occupied_host_ips"])
        self.assertEqual(self.after.read_text(), AFTER_INSTALL_TEMPLATE)

    def test_file_and_policy_checks(self):
        (self.root / "sample.ks").write_bytes(b"\xff")
        (self.root / "custom.sh").mkdir()
        self.after.write_text("no placeholders")
        self.settings = replace(self.settings, pxe_config_dir="/missing/pxe", check_bmc_connection=0)
        data = self.preview(script_name="custom")
        for key in ("kickstart", "script", "after_install_script", "pxe_dir"):
            self.assertEqual(checks(data)[key]["status"], "failed")
        self.assertEqual(checks(data)["bmc_check_policy"]["status"], "warning")
        self.assertEqual(data["hosts"][0]["bmc_check"], "skipped")
        self.client.query_status.assert_not_called()
        self.settings = replace(self.settings, pxe_config_dir=str(self.root))
        with patch("cobbled.health_manager.checker.os.access", return_value=False):
            self.assertEqual(checks(self.preview())["pxe_dir"]["status"], "failed")

    def test_network_failure_is_independent(self):
        self.targets.append(host(2))
        self.targets[1].status = 3
        for end in ("10.0.1.1", "10.0.0.0", "invalid"):
            self.settings = replace(self.settings, os_end_ip=end)
            data = self.preview()
            self.assertIsNone(data["ip_pool"])
            self.assertEqual(checks(data)["ip_pool"]["status"], "skipped")
            self.assertEqual(checks(data)["after_install_script"]["status"], "passed")
            self.assertEqual([item["reason_code"] for item in data["hosts"]],
                             ["NETWORK_CONFIG_INVALID", "HOST_INSTALLING"])
        for bad_client_ip in ("", "invalid-ip", None):
            with self.subTest(client_ip=bad_client_ip):
                self.settings = replace(self.settings, os_end_ip="10.0.0.3", client_ip=bad_client_ip)
                data = self.preview()
                self.assertEqual(checks(data)["network"]["status"], "failed")
                self.assertIsNone(data["ip_pool"])
        self.settings = replace(self.settings, client_ip="10.0.0.9")
        self.after.write_bytes(b"\xff")
        self.assertEqual(checks(self.preview())["after_install_script"]["status"], "failed")

    def test_rpm_and_cobbler_share_deadline(self):
        def search(*args, **kwargs):
            self.clock.return_value = 16
            return subprocess.CompletedProcess([], 0, stderr="")

        with patch("cobbled.install_manager.precheck.subprocess.run", side_effect=search) as run:
            data = self.preview(install_rpm="vim,tar")
            self.assertEqual(run.call_args.kwargs["timeout"], 15)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(checks(data)["install_rpm"]["detail"]["unchecked"], ["tar"])
            self.assertFalse(data["shared_ok"])
            run.reset_mock()
            self.connect.reset_mock()
            result = validate_shared_prerequisites(
                self.settings, connect_cobbler=self.connect, deadline=16, monotonic_func=self.clock,
                install_rpm="vim", **self.args)
            self.assertEqual([c.key for c in result.checks if c.status == "failed"], ["install_rpm", "iso_profile"])
            run.assert_not_called()
            self.connect.assert_not_called()

    def test_cobbler_error_redaction_and_fail_fast(self):
        self.connect.side_effect = OSError("http://private")
        self.clock.side_effect = [0, 28, 28]
        data = self.preview()
        self.connect.assert_called_once_with(timeout=2)
        self.assertEqual(checks(data)["iso_profile"]["message"], "连接 Cobbler失败")
        self.assertNotIn("private", str(data))
        self.assertEqual(data["hosts"][0]["reason_code"], "BATCH_DEADLINE")
        self.assertEqual(data["summary"]["skipped"], 1)
        self.client.query_status.assert_not_called()
        with self.assertRaises(InstallationConfigurationError):
            validate_shared_prerequisites(self.settings, connect_cobbler=self.connect, fail_fast=True, **self.args)

    def test_identity_state_and_changed_bmc(self):
        self.targets = [host(i) for i in range(1, 5)]
        self.targets[2].status = 3
        self.tasks["4"] = SimpleNamespace(state="pending")
        data = self.preview([{"bmc_ip": f"192.0.2.{ip}", "host_id": str(num)}
                             for ip, num in [(9, 9), (8, 1), (2, 7), (3, 3), (4, 4)]])
        self.assertEqual([item["reason_code"] for item in data["hosts"]], [
            "HOST_NOT_FOUND", "HOST_IDENTIFIER_MISMATCH", "HOST_IDENTIFIER_MISMATCH",
            "HOST_INSTALLING", "CLEANUP_PENDING"])
        for item in data["hosts"][:3]:
            self.assertEqual((item["host_name"], item["host_mac"]), ("", ""))
        self.client.query_status.assert_not_called()

    def test_static_errors_precede_probes(self):
        self.targets = [host(i, ip) for i, ip in enumerate(
            ("bad", "10.0.1.1", "10.0.0.0", "10.0.0.255", "10.0.0.9", "10.0.0.2", "10.0.0.2", None), 1)]
        requests = [{"bmc_ip": row.bmc_ip} for row in self.targets]
        requests[-1]["host_ip"] = "10.0.0.8"
        data = self.preview(requests, gateway="10.0.0.8")
        self.assertEqual([item["reason_code"] for item in data["hosts"]], [
            "HOST_IP_INVALID", "HOST_IP_OUT_OF_SUBNET", "HOST_IP_OUT_OF_SUBNET",
            "HOST_IP_OUT_OF_SUBNET", "HOST_IP_CONFLICT_NETWORK", "HOST_IP_OCCUPIED",
            "HOST_IP_OCCUPIED", "HOST_IP_CONFLICT_NETWORK"])
        self.assertTrue(all(item["bmc_check"] == "unknown" for item in data["hosts"]))
        self.client.query_status.assert_not_called()

    def test_large_pool_and_priority(self):
        self.settings = replace(self.settings, subnet_mask=16, os_start_ip="10.0.0.0", os_end_ip="10.0.255.255")
        self.targets = [host(1), host(2, "10.0.0.2"), host(3, "10.0.0.9")]
        data = self.preview([{"bmc_ip": "192.0.2.1"}, {"bmc_ip": "192.0.2.2"},
                             {"bmc_ip": "192.0.2.3", "host_ip": "10.0.0.1"}])
        self.assertEqual([(item["planned_host_ip"], item["ip_source"]) for item in data["hosts"]],
                         [("10.0.0.3", "pool"), ("10.0.0.2", "reused"), ("10.0.0.1", "explicit")])
        self.assertEqual(data["ip_pool"]["available"], 65531)
        self.db.query_occupied_host_ips.assert_called_once_with()

    def test_explicit_in_pool_ip_reduces_available_and_triggers_warning(self):
        self.settings = replace(self.settings, os_start_ip="10.0.0.1", os_end_ip="10.0.0.2")
        self.targets = [host(1), host(2), host(3)]
        data = self.preview([
            {"bmc_ip": "192.0.2.1", "host_ip": "10.0.0.1"},
            {"bmc_ip": "192.0.2.2"},
            {"bmc_ip": "192.0.2.3"},
        ])
        self.assertEqual(data["ip_pool"]["total"], 2)
        self.assertEqual(data["ip_pool"]["occupied"], 0)
        self.assertEqual(data["ip_pool"]["reserved"], 1)
        self.assertEqual(data["ip_pool"]["available"], 1)
        self.assertEqual(checks(data)["ip_pool"]["status"], "warning")
        self.assertEqual(checks(data)["ip_pool"]["message"], "地址池可用 1 个 IP")
        self.assertEqual([(h["planned_host_ip"], h["ip_source"], h["reason_code"]) for h in data["hosts"]], [
            ("10.0.0.1", "explicit", None),
            ("10.0.0.2", "pool", None),
            (None, None, "NO_AVAILABLE_IP"),
        ])

    def test_explicit_occupied_out_of_pool_and_invalid_ips_not_double_counted(self):
        self.settings = replace(self.settings, os_start_ip="10.0.0.1", os_end_ip="10.0.0.3")
        self.targets = [host(1, "10.0.0.1"), host(2), host(3), host(4)]
        data = self.preview([
            {"bmc_ip": "192.0.2.1", "host_ip": "10.0.0.1"},
            {"bmc_ip": "192.0.2.2", "host_ip": "10.0.0.50"},
            {"bmc_ip": "192.0.2.3", "host_ip": "bad"},
            {"bmc_ip": "192.0.2.4"},
        ])
        self.assertEqual(data["ip_pool"]["occupied"], 1)
        self.assertEqual(data["ip_pool"]["reserved"], 0)
        self.assertEqual(data["ip_pool"]["available"], 2)
        self.assertEqual(checks(data)["ip_pool"]["status"], "passed")
        self.assertEqual(data["hosts"][3]["planned_host_ip"], "10.0.0.2")

    def test_exhaustion_and_reuse(self):
        self.settings = replace(self.settings, os_end_ip="10.0.0.1")
        self.targets = [host(1, "10.0.0.1")]
        data = self.preview()
        self.assertTrue(data["ready"])
        self.assertEqual(checks(data)["ip_pool"]["status"], "warning")
        self.assertEqual(self.preview(reuse_host_ip=False)["hosts"][0]["reason_code"], "NO_AVAILABLE_IP")

    def test_probe_mapping_and_failed_hosts_do_not_consume_ips(self):
        self.targets = [host(i) for i in range(1, 7)]
        self.targets[0].bmc_passwd = "bad\0value"
        self.settings = replace(self.settings, os_end_ip="10.0.0.1")

        def query(ip, *args, **kwargs):
            code = {"2": "TOOL_UNAVAILABLE", "3": "QUERY_FAILED",
                    "4": "UNRECOGNIZED_OUTPUT"}.get(ip.split(".")[-1])
            return IpmiQueryOutcome(not code, "unknown", "unknown", code, "private output")

        self.client.query_status.side_effect = query
        data = self.preview()
        self.assertEqual([item["reason_code"] for item in data["hosts"]], [
            "CREDENTIAL_ERROR", "TOOL_UNAVAILABLE", "BMC_UNREACHABLE", "UNRECOGNIZED_OUTPUT",
            None, "NO_AVAILABLE_IP"])
        self.assertEqual(data["hosts"][4]["planned_host_ip"], "10.0.0.1")
        self.assertEqual(checks(data)["ip_pool"]["status"], "warning")
        self.assertNotIn("private output", str(data))
        self.assertEqual(self.client.query_status.call_count, 5)

    def test_invalid_credentials_and_decryption_failures(self):
        for field, value in (("bmc_user_name", ""), ("bmc_passwd", "x" * 129), ("bmc_ip", "bad")):
            with self.subTest(field=field):
                self.targets = [host(1)]
                setattr(self.targets[0], field, value)
                self.assertEqual(self.preview()["hosts"][0]["reason_code"], "CREDENTIAL_ERROR")
        self.targets = [host(1)]
        self.db.query_hosts_with_cleanup.return_value = True, (self.targets, {})
        workflow = self.workflow(decrypt_func=Mock(side_effect=ValueError("private")))
        data = workflow.run(host_list=[{"bmc_ip": "192.0.2.1"}], **self.args)
        self.assertEqual(data["hosts"][0]["reason_code"], "CREDENTIAL_ERROR")
        self.assertNotIn("private", str(data))
        self.client.query_status.assert_not_called()

    def test_pool_never_assigns_broadcast(self):
        self.settings = replace(self.settings, os_start_ip="10.0.0.254", os_end_ip="10.0.0.255")
        self.targets = [host(1), host(2)]
        data = self.preview()
        self.assertEqual(data["ip_pool"]["available"], 1)
        self.assertEqual(data["hosts"][0]["planned_host_ip"], "10.0.0.254")
        self.assertEqual(data["hosts"][1]["reason_code"], "NO_AVAILABLE_IP")

    def test_missing_iso_and_rpm_timeout(self):
        self.remote.get_profile.return_value = "~"
        with patch("cobbled.install_manager.precheck.subprocess.run",
                   side_effect=subprocess.TimeoutExpired("yum", 1, stderr="private")):
            data = self.preview(install_rpm="vim")
        self.assertEqual(checks(data)["iso_profile"]["status"], "failed")
        self.assertEqual(checks(data)["install_rpm"]["status"], "failed")
        self.assertNotIn("private", str(data))

    def test_worker_count_and_slot_release(self):
        self.targets = [host(i) for i in range(1, 8)]
        with patch("cobbled.install_manager.precheck.threading.Thread", wraps=threading.Thread) as threads:
            self.preview()
            self.assertEqual(threads.call_count, 5)
        slots = threading.Semaphore(2)
        slots.acquire()
        slots.acquire()
        workflow = self.workflow(semaphore=slots)
        with self.assertRaises(PrecheckConcurrencyLimitError):
            workflow.run(host_list=[], **self.args)
        slots.release()
        self.db.query_occupied_host_ips.return_value = False, []
        with self.assertRaises(PrecheckDatabaseError):
            workflow.run(host_list=[], **self.args)
        self.assertTrue(slots.acquire(blocking=False))
        self.assertFalse(slots.acquire(blocking=False))

    def test_auto_install_identity_and_public_result(self):
        target = self.targets[0]
        self.db.query_host_by_bmc_ip.side_effect = [(True, []), (True, []), (True, [target])]
        self.db.query_host_by_host_id.side_effect = [(True, [target]), (True, [])]
        self.db.query_host_by_host_ip.return_value = True, []
        power = Mock()
        power.check_connection.return_value = None
        power.start.return_value = 0
        lifecycle = MagicMock()
        lifecycle.begin.return_value = "round", "system"
        workflow = InstallationWorkflow(self.settings, connect_cobbler=self.connect, host_store=self.store,
                                        power=power, lifecycle_factory=lambda session: lifecycle)
        requests = [{"bmc_ip": "192.0.2.8", "host_id": "1"}, {"bmc_ip": "192.0.2.9", "host_id": "9"},
                    {"bmc_ip": target.bmc_ip, "bmc_user_name": "client", "bmc_passwd": "client"}]
        original = copy.deepcopy(requests)
        with patch("cobbled.install_manager.workflow.update_pxe_config_files"), \
                patch("cobbled.install_manager.workflow.upsert_installation_event"):
            result = workflow.run(host_list=requests, **self.args)
        self.assertEqual(requests, original)
        self.assertEqual(result.data[0]["reason"], InstallCons.CANCEL_HOST_IDENTIFIER_MISMATCH_TIPS)
        self.assertEqual(result.data[1]["reason"], HostCons.CHECK_HOST_EXITS_TIPS)
        self.assertEqual(result.data[2]["result"], "succeed")
        for value in ("bmc_user_name", "bmc_passwd", "client", "secret"):
            self.assertNotIn(value, str(result.data))
        for call in (power.check_connection, power.start):
            self.assertEqual(call.call_args.args[0]["bmc_passwd"], "secret")
