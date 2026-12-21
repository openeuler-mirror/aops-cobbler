"""Tests for per-host static IP assignment, reinstall IP reuse, and failure handling."""

import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from cobbled.conf.constant import HostCons, InstallCons
from cobbled.database.host import HostProxy
from cobbled.database.table import Base, InstallationCleanup, RawHost
from cobbled.install_manager import power, workflow
from cobbled.install_manager.lifecycle import InstallationConflict, InstallationLifecycle
from cobbled.install_manager.power import IPMIPower
from cobbled.install_manager.workflow import (
    InstallationSettings,
    InstallationWorkflow,
    distribute_ip,
)
from cobbled.tests.install_manager import AFTER_INSTALL_TEMPLATE


class _InMemoryHostProxy(HostProxy):
    def close(self):
        pass


class TestHostIpAllocation(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        config_dir = self.stack.enter_context(tempfile.TemporaryDirectory())
        root = Path(config_dir)
        (root / "test.ks").write_text("test-template", encoding="utf-8")
        after_script = root / "after.sh"
        after_script.write_text(AFTER_INSTALL_TEMPLATE, encoding="utf-8")

        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine)
        self.db = self.sessions()
        self.addCleanup(engine.dispose)
        self.addCleanup(self.db.close)

        self.proxy = _InMemoryHostProxy.__new__(_InMemoryHostProxy)
        self.proxy.session = self.db

        self.remote = Mock()
        self.remote.get_distro.return_value = {"name": "test-x86_64"}
        self.remote.get_profile.return_value = {
            "name": "test-x86_64",
            "autoinstall": "test.ks",
        }
        self.remote.get_profiles.return_value = []
        self.remote.write_autoinstall_template.return_value = True
        self.remote.sync.return_value = True
        self.remote.new_system.side_effect = lambda token: str(self.remote.new_system.call_count)
        self.remote.modify_system.return_value = True
        self.remote.save_system.return_value = True
        self.remote.sync_dhcp.return_value = True

        self.bmc_error = None
        self.ipmi_failures = set()
        self.stack.enter_context(
            patch.object(
                power.HostChecker,
                "bmc_connection_error",
                side_effect=lambda host: self.bmc_error,
            )
        )
        self.stack.enter_context(
            patch.object(power.AesUtil, "decrypt_stored", return_value="test-password")
        )
        self.stack.enter_context(
            patch.object(power, "run_ipmitool", side_effect=self._run_ipmi)
        )
        self.stack.enter_context(
            patch.object(workflow, "update_pxe_config_files", return_value=0)
        )

        self.workflow = InstallationWorkflow(
            InstallationSettings(
                ks_dir=config_dir,
                script_dir=config_dir,
                client_ip="192.0.2.254",
                port=8888,
                subnet_mask="24",
                os_start_ip="192.0.2.100",
                os_end_ip="192.0.2.102",
                gateway="192.0.2.1",
                pxe_config_dir=config_dir,
                after_install_script=str(after_script),
            ),
            connect_cobbler=lambda: (self.remote, "token"),
            host_store=lambda: self.proxy,
            power=IPMIPower(),
        )

    def _run_ipmi(self, bmc_ip, user, password, *command):
        if bmc_ip in self.ipmi_failures:
            return 1
        return 0

    def _add_host(self, host_id, bmc_ip, *, host_ip=None, status=0):
        self.db.add(
            RawHost(
                host_id=host_id,
                host_name=f"node-{host_id}",
                bmc_ip=bmc_ip,
                bmc_user_name="admin",
                bmc_passwd="encrypted",
                host_ip=host_ip,
                host_mac=f"52:54:00:00:00:{int(host_id):02x}",
                status=status,
            )
        )
        self.db.commit()

    def _run_install(self, host_list, **kwargs):
        return self.workflow.run(
            host_list=host_list,
            ks_name="test",
            iso_name="test",
            arch="x86_64",
            **kwargs,
        )

    def _prepared_host_ips(self):
        return [
            call.args[2]["ipaddress-net0"]
            for call in self.remote.modify_system.call_args_list
            if call.args[1] == "modify_interface"
        ]

    def test_explicit_host_ip_supports_in_pool_out_of_pool_and_override(self):
        self._add_host("1", "10.0.0.1", host_ip=None, status=0)
        self._add_host("2", "10.0.0.2", host_ip="192.0.2.101", status=1)

        result = self._run_install([
            {"bmc_ip": "10.0.0.1", "host_ip": "192.0.2.50"},
            {"bmc_ip": "10.0.0.2", "host_ip": "192.0.2.102"},
        ])

        self.assertEqual(result.code, 200)
        self.assertEqual(result.data[0]["result"], "succeed")
        self.assertEqual(result.data[0]["host_ip"], "192.0.2.50")
        self.assertEqual(result.data[1]["result"], "succeed")
        self.assertEqual(result.data[1]["host_ip"], "192.0.2.102")
        self.assertEqual(self._prepared_host_ips(), ["192.0.2.50", "192.0.2.102"])
        self.assertEqual(self.db.get(RawHost, "1").host_ip, "192.0.2.50")
        self.assertEqual(self.db.get(RawHost, "2").host_ip, "192.0.2.102")

    def test_explicit_host_ip_allows_reinstalling_same_host_with_own_ip(self):
        self._add_host("1", "10.0.0.1", host_ip="192.0.2.100", status=1)

        result = self._run_install([
            {"bmc_ip": "10.0.0.1", "host_ip": "192.0.2.100"},
        ])

        self.assertEqual(result.data[0]["result"], "succeed")
        self.assertEqual(result.data[0]["host_ip"], "192.0.2.100")
        self.assertEqual(self.db.get(RawHost, "1").host_ip, "192.0.2.100")

    def test_reuse_host_ip_default_true_preserves_existing_ip_on_reinstall(self):
        self._add_host("1", "10.0.0.1", host_ip="192.0.2.100", status=1)
        self._add_host("2", "10.0.0.2", host_ip="192.0.2.101", status=4)

        result = self._run_install([
            {"bmc_ip": "10.0.0.1"},
            {"bmc_ip": "10.0.0.2"},
        ])

        self.assertEqual([item["result"] for item in result.data], ["succeed", "succeed"])
        self.assertEqual([item["host_ip"] for item in result.data], ["192.0.2.100", "192.0.2.101"])
        self.assertEqual(self._prepared_host_ips(), ["192.0.2.100", "192.0.2.101"])

    def test_reuse_host_ip_false_allocates_new_ip_from_pool(self):
        self._add_host("1", "10.0.0.1", host_ip="192.0.2.100", status=1)

        result = self._run_install([{"bmc_ip": "10.0.0.1"}], reuse_host_ip=False)

        self.assertEqual(result.data[0]["result"], "succeed")
        self.assertEqual(result.data[0]["host_ip"], "192.0.2.101")
        self.assertEqual(self.db.get(RawHost, "1").host_ip, "192.0.2.101")

    def test_dynamic_allocation_skips_later_explicit_host_ip_in_batch(self):
        self._add_host("1", "10.0.0.1", host_ip=None, status=0)
        self._add_host("2", "10.0.0.2", host_ip=None, status=0)

        result = self._run_install([
            {"bmc_ip": "10.0.0.1"},
            {"bmc_ip": "10.0.0.2", "host_ip": "192.0.2.100"},
        ])

        self.assertEqual([item["result"] for item in result.data], ["succeed", "succeed"])
        self.assertEqual(result.data[0]["host_ip"], "192.0.2.101")
        self.assertEqual(result.data[1]["host_ip"], "192.0.2.100")

    def test_explicit_host_ip_rejects_invalid_subnet_reserved_and_occupied_ips(self):
        self._add_host("1", "10.0.0.1", host_ip=None, status=0)
        self._add_host("2", "10.0.0.2", host_ip="192.0.2.100", status=1)

        invalid_cases = [
            ("198.51.100.10", InstallCons.HOST_IP_OUT_OF_SUBNET_TIPS),
            ("192.0.2.0", InstallCons.HOST_IP_OUT_OF_SUBNET_TIPS),
            ("192.0.2.255", InstallCons.HOST_IP_OUT_OF_SUBNET_TIPS),
            ("192.0.2.1", InstallCons.HOST_IP_CONFLICTS_GATEWAY_TIPS),
            ("192.0.2.254", InstallCons.HOST_IP_CONFLICTS_SERVER_TIPS),
            ("192.0.2.100", InstallCons.HOST_IP_OCCUPIED_TIPS),
        ]
        for candidate_ip, expected_reason in invalid_cases:
            with self.subTest(candidate_ip=candidate_ip):
                result = self._run_install([
                    {"bmc_ip": "10.0.0.1", "host_ip": candidate_ip},
                    {"bmc_ip": "10.0.0.2"},
                ])
                self.assertEqual(result.code, 200)
                self.assertEqual(result.data[0]["result"], "failed")
                self.assertEqual(result.data[0]["reason"], expected_reason)
                self.assertEqual(result.data[1]["result"], "succeed")
                self.assertEqual(result.data[1]["host_ip"], "192.0.2.100")
                self.assertIsNone(self.db.get(RawHost, "1").host_ip)
                # Reset host 2 for next subtest
                self.db.query(InstallationCleanup).delete()
                self.db.query(RawHost).filter_by(host_id="2").update({
                    RawHost.status: 1,
                    RawHost.installation_round: None,
                })
                self.db.commit()

    def test_reused_host_ip_fails_fast_when_invalid_or_conflicting(self):
        self._add_host("1", "10.0.0.1", host_ip="198.51.100.10", status=1)
        self._add_host("2", "10.0.0.2", host_ip="192.0.2.100", status=1)
        self._add_host("3", "10.0.0.3", host_ip="192.0.2.100", status=1)
        self._add_host("4", "10.0.0.4", host_ip="192.0.2.102", status=1)

        result = self._run_install([
            {"bmc_ip": "10.0.0.1"},
            {"bmc_ip": "10.0.0.2"},
            {"bmc_ip": "10.0.0.4", "host_ip": "192.0.2.102"},
        ])

        self.assertEqual(result.data[0]["result"], "failed")
        self.assertIn(InstallCons.HOST_IP_OUT_OF_SUBNET_TIPS, result.data[0]["reason"])
        self.assertNotIn("host_ip", result.data[0])
        self.assertEqual(result.data[1]["result"], "failed")
        self.assertEqual(result.data[1]["reason"], InstallCons.HOST_IP_OCCUPIED_TIPS)
        self.assertEqual(result.data[2]["result"], "succeed")
        self.assertEqual(result.data[2]["host_ip"], "192.0.2.102")

        # Owner host keeps reusing its IP while another host explicitly claiming it fails
        self.db.query(RawHost).filter_by(host_id="3").delete()
        self.db.commit()
        conflict_batch = self._run_install([
            {"bmc_ip": "10.0.0.2"},
            {"bmc_ip": "10.0.0.1", "host_ip": "192.0.2.100"},
        ])
        self.assertEqual(conflict_batch.data[0]["result"], "succeed")
        self.assertEqual(conflict_batch.data[0]["host_ip"], "192.0.2.100")
        self.assertEqual(conflict_batch.data[1]["result"], "failed")
        self.assertEqual(conflict_batch.data[1]["reason"], InstallCons.HOST_IP_OCCUPIED_TIPS)

    def test_pre_start_failure_keeps_previous_host_ip_and_omits_response_ip(self):
        self._add_host("1", "10.0.0.1", host_ip=None, status=0)
        self._add_host("2", "10.0.0.2", host_ip="192.0.2.100", status=1)
        self.bmc_error = HostCons.CHECK_BMC_CONNECTION_TIPS

        result = self._run_install([
            {"bmc_ip": "10.0.0.1"},
            {"bmc_ip": "10.0.0.2", "host_ip": "192.0.2.102"},
        ])

        self.assertEqual(result.data[0]["result"], "failed")
        self.assertNotIn("host_ip", result.data[0])
        self.assertEqual(result.data[1]["result"], "failed")
        self.assertEqual(result.data[1]["host_ip"], "192.0.2.102")
        self.assertIsNone(self.db.get(RawHost, "1").host_ip)
        self.assertEqual(self.db.get(RawHost, "2").host_ip, "192.0.2.100")

    def test_ipmi_start_failure_restores_previous_host_ip_and_frees_pool_ip(self):
        self._add_host("1", "10.0.0.1", host_ip=None, status=0)
        self._add_host("2", "10.0.0.2", host_ip="192.0.2.50", status=1)
        self._add_host("3", "10.0.0.3", host_ip=None, status=0)
        self.ipmi_failures.update({"10.0.0.1", "10.0.0.2"})

        result = self._run_install([
            {"bmc_ip": "10.0.0.1"},
            {"bmc_ip": "10.0.0.2", "host_ip": "192.0.2.101"},
            {"bmc_ip": "10.0.0.3"},
        ])

        self.assertEqual(result.data[0]["result"], "failed")
        self.assertNotIn("host_ip", result.data[0])
        self.assertEqual(result.data[1]["result"], "failed")
        self.assertEqual(result.data[2]["result"], "succeed")
        self.assertEqual(result.data[2]["host_ip"], "192.0.2.102")

        # Fresh host 1 rolled back to None; reinstall host 2 restored to 192.0.2.50
        self.assertIsNone(self.db.get(RawHost, "1").host_ip)
        self.assertEqual(self.db.get(RawHost, "1").status, 4)
        self.assertEqual(self.db.get(RawHost, "2").host_ip, "192.0.2.50")
        self.assertEqual(self.db.get(RawHost, "2").status, 4)

        # Because host 1 released 192.0.2.100, a new host can claim 192.0.2.100 immediately
        self._add_host("4", "10.0.0.4", host_ip=None, status=0)
        next_result = self._run_install([{"bmc_ip": "10.0.0.4"}])
        self.assertEqual(next_result.data[0]["result"], "succeed")
        self.assertEqual(next_result.data[0]["host_ip"], "192.0.2.100")

    def test_async_failure_retains_host_ip(self):
        self._add_host("1", "10.0.0.1", host_ip=None, status=0)
        result = self._run_install([{"bmc_ip": "10.0.0.1"}])
        round_id = result.data[0]["installation_round"]
        self.assertEqual(result.data[0]["host_ip"], "192.0.2.100")

        lifecycle = InstallationLifecycle(self.db)
        lifecycle.notify("10.0.0.1", round_id, "192.0.2.100", succeeded=False)

        host = self.db.get(RawHost, "1")
        self.assertEqual(host.status, 4)
        self.assertEqual(host.host_ip, "192.0.2.100")

    def test_prepare_start_rechecks_concurrent_host_ip_conflict(self):
        self._add_host("1", "10.0.0.1", host_ip=None, status=0)
        self._add_host("2", "10.0.0.2", host_ip=None, status=0)
        lifecycle = InstallationLifecycle(self.db)
        round_1, _ = lifecycle.begin("1")
        lifecycle.prepare_start("1", round_1, "192.0.2.100")

        round_2, _ = lifecycle.begin("2")
        with self.assertRaisesRegex(InstallationConflict, InstallCons.HOST_IP_OCCUPIED_TIPS):
            lifecycle.prepare_start("2", round_2, "192.0.2.100")
        self.assertIsNone(self.db.get(RawHost, "2").host_ip)

    def test_finish_restore_does_not_overwrite_already_succeeded_host(self):
        self._add_host("1", "10.0.0.1", host_ip=None, status=0)
        lifecycle = InstallationLifecycle(self.db)
        round_id, _ = lifecycle.begin("1")
        lifecycle.prepare_start("1", round_id, "192.0.2.100")
        lifecycle.finish("1", round_id, succeeded=True, host_ip="192.0.2.100")

        lifecycle.finish("1", round_id, succeeded=False, restore_host_ip=None)
        host = self.db.get(RawHost, "1")
        self.assertEqual(host.status, 1)
        self.assertEqual(host.host_ip, "192.0.2.100")

    def test_distribute_ip_skips_reserved_ips(self):
        proxy = Mock()
        proxy.query_host_by_host_ip.return_value = (True, [])
        occupied = {"192.0.2.100"}
        allocated = distribute_ip(
            proxy,
            [],
            "192.0.2.100",
            "192.0.2.102",
            occupied_ips=occupied,
            reserved_ips={"192.0.2.100", "192.0.2.101"},
        )
        self.assertEqual(allocated, "192.0.2.102")
        proxy.query_host_by_host_ip.assert_called_once_with("192.0.2.102")

        # Even during exhaustion recheck, reserved IPs present in occupied_ips remain skipped.
        proxy.query_host_by_host_ip.reset_mock()
        exhausted = distribute_ip(
            proxy,
            ["192.0.2.102"],
            "192.0.2.100",
            "192.0.2.102",
            occupied_ips=occupied,
            reserved_ips={"192.0.2.100", "192.0.2.101"},
        )
        self.assertIsNone(exhausted)
        proxy.query_host_by_host_ip.assert_not_called()

    def test_active_commit_failure_after_power_start_preserves_host_ip(self):
        self._add_host("1", "10.0.0.1", host_ip=None, status=0)
        self._add_host("2", "10.0.0.2", host_ip=None, status=0)
        original_commit = self.db.commit
        orig_start = self.workflow.power.start
        active_commits_after_start = {"armed": False, "triggered": False}

        def spy_start(host):
            rc = orig_start(host)
            if host["bmc_ip"] == "10.0.0.1" and rc == 0:
                active_commits_after_start["armed"] = True
            return rc

        def controlled_commit():
            if active_commits_after_start["armed"]:
                active_commits_after_start["armed"] = False
                active_commits_after_start["triggered"] = True
                raise RuntimeError("transient commit error")
            original_commit()

        with patch.object(self.workflow.power, "start", side_effect=spy_start), \
                patch.object(self.db, "commit", side_effect=controlled_commit):
            result = self._run_install([
                {"bmc_ip": "10.0.0.1"},
                {"bmc_ip": "10.0.0.2"},
            ])

        self.assertTrue(active_commits_after_start["triggered"])
        self.assertEqual(result.data[0]["result"], "failed")
        self.assertEqual(result.data[0]["reason"], HostCons.UPDATE_HOST_FAILED_TIPS)
        self.assertNotIn("host_ip", result.data[0])
        # Host 1 already received power.start; host_ip & status=3 are preserved, no cleanup row added.
        host_1 = self.db.get(RawHost, "1")
        self.assertEqual(host_1.status, 3)
        self.assertEqual(host_1.host_ip, "192.0.2.100")
        self.assertIsNone(self.db.get(InstallationCleanup, "1"))
        # Host 2 proceeds normally with the next free IP.
        self.assertEqual(result.data[1]["result"], "succeed")
        self.assertEqual(result.data[1]["host_ip"], "192.0.2.101")

    def test_mysql_host_ip_lock_serializes_prepare_start_and_releases_on_conflict(self):
        self._add_host("1", "10.0.0.1", host_ip=None, status=0)
        self._add_host("2", "10.0.0.2", host_ip=None, status=0)
        lifecycle = InstallationLifecycle(self.db)
        round_1, _ = lifecycle.begin("1")
        round_2, _ = lifecycle.begin("2")

        events = []
        lock_conn = Mock()
        lock_conn.__enter__ = Mock(return_value=lock_conn)
        lock_conn.__exit__ = Mock(return_value=False)

        def exec_lock(stmt, params):
            sql = str(stmt)
            res = Mock()
            if "GET_LOCK" in sql:
                events.append(("GET_LOCK", params["name"]))
                res.scalar.return_value = 1
            elif "RELEASE_LOCK" in sql:
                events.append(("RELEASE_LOCK", params["name"]))
                res.scalar.return_value = 1
            return res

        lock_conn.execute.side_effect = exec_lock
        real_engine = self.db.get_bind()
        fake_engine = Mock()
        fake_engine.dialect = Mock()
        fake_engine.dialect.name = "mysql"
        fake_engine.connect.return_value = lock_conn
        fake_engine.engine = fake_engine

        def get_bind_for_lock_then_sqlite(*args, **kwargs):
            if get_bind_calls["count"] == 0:
                get_bind_calls["count"] += 1
                return fake_engine
            return real_engine

        get_bind_calls = {"count": 0}
        with patch.object(self.db, "get_bind", side_effect=get_bind_for_lock_then_sqlite), \
                patch.object(self.db, "rollback", wraps=self.db.rollback) as rollback_spy:
            lifecycle.prepare_start("1", round_1, "192.0.2.100")
            self.assertEqual(self.db.get(RawHost, "1").host_ip, "192.0.2.100")
            self.assertEqual(
                events,
                [("GET_LOCK", "aops_host_ip:192.0.2.100"),
                 ("RELEASE_LOCK", "aops_host_ip:192.0.2.100")],
            )
            self.assertEqual(rollback_spy.call_count, 1)

            events.clear()
            get_bind_calls["count"] = 0
            with self.assertRaisesRegex(InstallationConflict, InstallCons.HOST_IP_OCCUPIED_TIPS):
                lifecycle.prepare_start("2", round_2, "192.0.2.100")
            self.assertEqual(
                events,
                [("GET_LOCK", "aops_host_ip:192.0.2.100"),
                 ("RELEASE_LOCK", "aops_host_ip:192.0.2.100")],
            )
            self.assertIsNone(self.db.get(RawHost, "2").host_ip)

    def test_mysql_host_ip_lock_timeout_raises_conflict_without_releasing(self):
        self._add_host("1", "10.0.0.1", host_ip=None, status=0)
        lifecycle = InstallationLifecycle(self.db)
        round_1, _ = lifecycle.begin("1")

        lock_conn = Mock()
        lock_conn.__enter__ = Mock(return_value=lock_conn)
        lock_conn.__exit__ = Mock(return_value=False)
        res = Mock()
        res.scalar.return_value = 0
        lock_conn.execute.return_value = res

        fake_engine = Mock()
        fake_engine.dialect = Mock()
        fake_engine.dialect.name = "mysql"
        fake_engine.connect.return_value = lock_conn
        fake_engine.engine = fake_engine

        with patch.object(self.db, "get_bind", return_value=fake_engine):
            with self.assertRaisesRegex(InstallationConflict, "锁定超时"):
                lifecycle.prepare_start("1", round_1, "192.0.2.100")

        self.assertIsNone(self.db.get(RawHost, "1").host_ip)
        self.assertEqual(lock_conn.execute.call_count, 1)

    def test_finish_restore_clears_host_ip_when_previous_ip_was_claimed_by_other_host(self):
        self._add_host("1", "10.0.0.1", host_ip="192.0.2.100", status=1)
        self._add_host("2", "10.0.0.2", host_ip=None, status=0)
        lifecycle = InstallationLifecycle(self.db)
        round_1, _ = lifecycle.begin("1")
        lifecycle.prepare_start("1", round_1, "192.0.2.101")

        # Concurrent host 2 claims 192.0.2.100 while host 1 is starting with 192.0.2.101.
        round_2, _ = lifecycle.begin("2")
        lifecycle.prepare_start("2", round_2, "192.0.2.100")

        lifecycle.finish("1", round_1, succeeded=False, restore_host_ip="192.0.2.100")
        host_1 = self.db.get(RawHost, "1")
        host_2 = self.db.get(RawHost, "2")
        self.assertEqual(host_1.status, 4)
        self.assertIsNone(host_1.host_ip)
        self.assertEqual(self.db.get(InstallationCleanup, "1").state, "pending")
        self.assertEqual(host_2.host_ip, "192.0.2.100")

    def test_finish_restore_mysql_lock_and_timeout_fallback(self):
        self._add_host("1", "10.0.0.1", host_ip="192.0.2.100", status=1)
        self._add_host("2", "10.0.0.2", host_ip="192.0.2.101", status=1)
        lifecycle = InstallationLifecycle(self.db)
        round_1, _ = lifecycle.begin("1")
        lifecycle.prepare_start("1", round_1, "192.0.2.102")
        round_2, _ = lifecycle.begin("2")
        lifecycle.prepare_start("2", round_2, "192.0.2.103")

        real_engine = self.db.get_bind()
        events = []
        lock_state = {"acquire_result": 1, "calls": 0}
        lock_conn = Mock()
        lock_conn.__enter__ = Mock(return_value=lock_conn)
        lock_conn.__exit__ = Mock(return_value=False)

        def exec_lock(stmt, params):
            sql = str(stmt)
            res = Mock()
            if "GET_LOCK" in sql:
                events.append(("GET_LOCK", params["name"]))
                res.scalar.return_value = lock_state["acquire_result"]
            elif "RELEASE_LOCK" in sql:
                events.append(("RELEASE_LOCK", params["name"]))
                res.scalar.return_value = 1
            return res

        lock_conn.execute.side_effect = exec_lock
        fake_engine = Mock()
        fake_engine.dialect = Mock()
        fake_engine.dialect.name = "mysql"
        fake_engine.connect.return_value = lock_conn
        fake_engine.engine = fake_engine

        def get_bind_for_lock_then_sqlite(*args, **kwargs):
            if lock_state["calls"] == 0:
                lock_state["calls"] += 1
                return fake_engine
            return real_engine

        with patch.object(self.db, "get_bind", side_effect=get_bind_for_lock_then_sqlite):
            lifecycle.finish("1", round_1, succeeded=False, restore_host_ip="192.0.2.100")
            self.assertEqual(self.db.get(RawHost, "1").status, 4)
            self.assertEqual(self.db.get(RawHost, "1").host_ip, "192.0.2.100")
            self.assertEqual(
                events,
                [("GET_LOCK", "aops_host_ip:192.0.2.100"),
                 ("RELEASE_LOCK", "aops_host_ip:192.0.2.100")],
            )

            events.clear()
            lock_state["acquire_result"] = 0
            lock_state["calls"] = 0
            lifecycle.finish("2", round_2, succeeded=False, restore_host_ip="192.0.2.101")
            self.assertEqual(self.db.get(RawHost, "2").status, 4)
            self.assertIsNone(self.db.get(RawHost, "2").host_ip)
            self.assertEqual(self.db.get(InstallationCleanup, "2").state, "pending")
            self.assertEqual(events, [("GET_LOCK", "aops_host_ip:192.0.2.101")])


if __name__ == "__main__":
    unittest.main()
