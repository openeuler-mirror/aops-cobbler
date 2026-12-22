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
# ******************************************************************************
"""
Time:
Author:
Description: test install manager.
"""

import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call, patch

from flask import Flask
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from cobbled.conf import default_config
from cobbled.conf.constant import InstallCons
from cobbled.database.host import HostProxy
from cobbled.database.table import Base, InstallationCleanup, RawHost
from cobbled.install_manager import view
from cobbled.install_manager.lifecycle import InstallationConflict
from cobbled.install_manager.workflow import (
    InstallationSettings, InstallationWorkflow, distribute_ip,
    render_after_os_installed_script)
from cobbled.tests.install_manager import AFTER_INSTALL_TEMPLATE


class TestDistributeIpCache(unittest.TestCase):
    def test_rechecks_cached_occupied_ip_when_range_is_exhausted(self):
        occupied = {"192.0.2.100"}
        proxy = Mock()
        proxy.query_host_by_host_ip.side_effect = lambda ip: (
            True, [object()] if ip in occupied else [])
        cached_occupied = set()

        first = distribute_ip(proxy, [], "192.0.2.100", "192.0.2.101",
                              occupied_ips=cached_occupied)
        occupied.clear()  # 数据库中的旧 IP 在两次分配之间被释放
        second = distribute_ip(proxy, [first], "192.0.2.100", "192.0.2.101",
                               occupied_ips=cached_occupied)

        self.assertEqual(first, "192.0.2.101")
        self.assertEqual(second, "192.0.2.100")


class TestAfterInstallScriptRendering(unittest.TestCase):

    def test_after_install_script_uses_configured_subnet_mask(self):
        script_path = Path(__file__).parents[3] / "script" / "after_os_installed.sh"
        script = script_path.read_text(encoding="utf-8")

        rendered_script = render_after_os_installed_script(
            script, "10.10.192.1", 8888, prefix=16)

        self.assertIn("prefix='16'", rendered_script)
        self.assertNotIn("__AOPS_", rendered_script)
        self.assertIn("rpms=()", rendered_script)
        self.assertIn("configured_gateway=''", rendered_script)

    def test_only_explicit_placeholders_are_replaced(self):
        body = "# default 127.0.0.1:8888\necho 127.0.0.1 8888 18888\n"
        rendered = render_after_os_installed_script(
            AFTER_INSTALL_TEMPLATE + body, "192.0.2.10", 9999, prefix=24)

        self.assertIn("ip_addr='192.0.2.10'", rendered)
        self.assertIn("port='9999'", rendered)
        self.assertTrue(rendered.endswith(body))

    def test_replacement_values_are_not_rendered_again(self):
        for client_ip in ("cobbler-8888.local", "fd00::8888", "__AOPS_CLIENT_PORT__.__AOPS_PREFIX__"):
            with self.subTest(client_ip=client_ip):
                rendered = render_after_os_installed_script(
                    AFTER_INSTALL_TEMPLATE, client_ip, 9999, prefix=24)
                self.assertIn(f"ip_addr='{client_ip}'", rendered)

    def test_single_quotes_preserve_shell_values(self):
        client_ip, port, gateway, prefix = "client's $HOME", "port'1", "gateway'2", "prefix'3"
        rendered = render_after_os_installed_script(
            AFTER_INSTALL_TEMPLATE, client_ip, port, prefix, gateway=gateway)
        script = rendered + r'printf "%s\n" "$ip_addr" "$port" "$configured_gateway" "$prefix"'
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.splitlines(), [client_ip, port, gateway, prefix])

    def test_missing_placeholders_are_reported_in_order(self):
        cases = (
            ("ip_addr=127.0.0.1\nport=8888",
             "__AOPS_CLIENT_IP__, __AOPS_CLIENT_PORT__, __AOPS_RPMS__, __AOPS_GATEWAY__, __AOPS_PREFIX__"),
            (AFTER_INSTALL_TEMPLATE.replace("__AOPS_GATEWAY__", ""), "__AOPS_GATEWAY__"),
            (AFTER_INSTALL_TEMPLATE.replace("'__AOPS_CLIENT_IP__'", "__AOPS_CLIENT_IP__"), "__AOPS_CLIENT_IP__"),
            (AFTER_INSTALL_TEMPLATE.replace("'__AOPS_CLIENT_PORT__'", '"__AOPS_CLIENT_PORT__"'),
             "__AOPS_CLIENT_PORT__"),
            (AFTER_INSTALL_TEMPLATE.replace("(__AOPS_RPMS__)", "('__AOPS_RPMS__')"), "__AOPS_RPMS__"),
            ("# ip_addr='__AOPS_CLIENT_IP__'\n"
             + AFTER_INSTALL_TEMPLATE.replace("ip_addr='__AOPS_CLIENT_IP__'\n", ""),
             "__AOPS_CLIENT_IP__"),
            ("echo ok # '__AOPS_PREFIX__'\n"
             + AFTER_INSTALL_TEMPLATE.replace("prefix='__AOPS_PREFIX__'\n", ""),
             "__AOPS_PREFIX__"),
        )
        for template, missing in cases:
            with self.subTest(missing=missing, template=template):
                with self.assertRaises(ValueError) as ctx:
                    render_after_os_installed_script(template, "192.0.2.10", 9999, prefix=24)
                self.assertEqual(str(ctx.exception),
                                 f"Invalid after-install script template; missing placeholders: {missing}")

    def test_comment_lines_with_placeholders_are_preserved_verbatim(self):
        comment = "# Example: ip_addr='__AOPS_CLIENT_IP__' port='__AOPS_CLIENT_PORT__'\n"
        rendered = render_after_os_installed_script(
            comment + AFTER_INSTALL_TEMPLATE, "192.0.2.10", 9999, prefix=24)
        self.assertTrue(rendered.startswith(comment))
        self.assertIn("\nip_addr='192.0.2.10'\n", rendered)

    def test_empty_or_missing_template_reports_clear_error(self):
        for template in (None, "", "   \n\t  "):
            with self.subTest(template=template):
                with self.assertRaises(ValueError) as ctx:
                    render_after_os_installed_script(template, "192.0.2.10", 9999, prefix=24)
                self.assertEqual(str(ctx.exception),
                                 "After-install script template is empty or does not exist")

    def test_invalid_render_arguments_are_rejected_instead_of_coerced(self):
        cases = (
            {"client_ip": None},
            {"client_ip": ""},
            {"client_ip": "   "},
            {"client_ip": 123},
            {"port": None},
            {"port": True},
            {"port": ""},
            {"port": 0},
            {"port": 65536},
            {"prefix": None},
            {"prefix": False},
            {"prefix": ""},
            {"prefix": -1},
            {"prefix": 33},
            {"gateway": None},
            {"gateway": True},
            {"gateway": 123},
        )
        defaults = {
            "template": AFTER_INSTALL_TEMPLATE,
            "client_ip": "192.0.2.10",
            "port": 8888,
            "prefix": 24,
            "gateway": "",
        }
        for override in cases:
            with self.subTest(override=override):
                with self.assertRaises(ValueError):
                    render_after_os_installed_script(**{**defaults, **override})

    def test_missing_after_install_file_fails_with_clear_message(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "sample.ks").write_text("", encoding="utf-8")
            missing_script = Path(directory, "missing_after.sh")
            settings = InstallationSettings(
                ks_dir=directory, script_dir=directory, client_ip="192.0.2.10",
                port=9999, subnet_mask=24, os_start_ip="192.0.2.100",
                os_end_ip="192.0.2.110", after_install_script=str(missing_script))
            remote = Mock()
            remote.get_distro.return_value = {"name": "sample-x86_64"}
            remote.get_profile.return_value = {"autoinstall": "sample.ks"}
            workflow = InstallationWorkflow(
                settings, connect_cobbler=lambda: (remote, "token"), host_store=Mock(), power=Mock())
            with patch("cobbled.install_manager.workflow.LOGGER") as logger:
                result = workflow.run(host_list=[{"bmc_ip": "192.0.2.20"}], ks_name="sample",
                                      iso_name="sample", arch="x86_64")

        self.assertEqual(result.code, 400)
        self.assertIsNone(result.data)
        self.assertEqual(result.msg, "After-install script template is empty or does not exist")
        logger.error.assert_called_once()
        workflow.host_store.assert_not_called()
        self.assertEqual(workflow.power.mock_calls, [])

    def test_invalid_template_fails_before_cobbler_writes_or_ipmi(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "sample.ks").write_text("", encoding="utf-8")
            script = Path(directory, "after.sh")
            script.write_text("ip_addr=127.0.0.1\nport=8888", encoding="utf-8")
            settings = InstallationSettings(
                ks_dir=directory, script_dir=directory, client_ip="192.0.2.10",
                port=9999, subnet_mask=24, os_start_ip="192.0.2.100",
                os_end_ip="192.0.2.110", after_install_script=str(script))
            remote = Mock()
            remote.get_distro.return_value = {"name": "sample-x86_64"}
            remote.get_profile.return_value = {"autoinstall": "sample.ks"}
            workflow = InstallationWorkflow(
                settings, connect_cobbler=lambda: (remote, "token"), host_store=Mock(), power=Mock())
            with patch("cobbled.install_manager.workflow.LOGGER") as logger:
                result = workflow.run(host_list=[{"bmc_ip": "192.0.2.20"}], ks_name="sample",
                                      iso_name="sample", arch="x86_64")

        self.assertEqual(result.code, 400)
        self.assertIsNone(result.data)
        self.assertIn("missing placeholders: __AOPS_CLIENT_IP__", result.msg)
        logger.error.assert_called_once()
        self.assertEqual(remote.method_calls, [
            call.get_distro("sample-x86_64"), call.get_profile("sample-x86_64")])
        workflow.host_store.assert_not_called()
        self.assertEqual(workflow.power.mock_calls, [])

    def test_invalid_rpm_takes_precedence_over_missing_placeholders(self):
        with self.assertRaises(ValueError) as ctx:
            render_after_os_installed_script("", "192.0.2.10", 9999, prefix=24, install_rpm="-y")
        self.assertEqual(str(ctx.exception), InstallCons.CHECK_RPM_NAME_TIPS)

    def test_invalid_install_rpm_raises_value_error(self):
        invalid_rpms = [
            123,
            ["vim"],
            "a" * 257,
            ",".join(f"pkg{i}" for i in range(11)),
            "-vim",
            "vim;id",
            "vim git",
        ]
        for invalid_rpm in invalid_rpms:
            with self.subTest(install_rpm=invalid_rpm):
                with self.assertRaises(ValueError) as ctx:
                    render_after_os_installed_script(
                        AFTER_INSTALL_TEMPLATE, "10.10.192.1", 8888, prefix=24,
                        install_rpm=invalid_rpm)
                self.assertEqual(str(ctx.exception), InstallCons.CHECK_RPM_NAME_TIPS)

    def test_gateway_in_allocatable_pool_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "sample.ks").write_text("", encoding="utf-8")
            for gateway in ("192.0.2.100", "192.0.2.105", "192.0.2.110"):
                with self.subTest(gateway=gateway):
                    settings = InstallationSettings(
                        ks_dir=directory, script_dir=directory, client_ip="192.0.2.254",
                        port=8888, subnet_mask=24, os_start_ip="192.0.2.100",
                        os_end_ip="192.0.2.110", gateway=gateway)
                    workflow = InstallationWorkflow(
                        settings, connect_cobbler=Mock(),
                        host_store=MagicMock(), power=Mock())
                    with patch("cobbled.install_manager.workflow."
                               "CobblerInstallationConfiguration.for_image",
                               return_value=MagicMock()), \
                            patch("cobbled.install_manager.workflow."
                                  "FileUtil.read_file_content", side_effect=["", AFTER_INSTALL_TEMPLATE]):
                        result = workflow.run(host_list=[], ks_name="sample",
                                              iso_name="sample", arch="x86_64")
                    self.assertEqual(result.code, 400)
                    self.assertIn("网关", result.msg)


class TestRpmLookup(unittest.TestCase):

    def test_lookup_uses_the_same_normalized_names_as_rendering(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "sample.ks").write_text("", encoding="utf-8")
            settings = InstallationSettings(
                ks_dir=directory, script_dir=directory, client_ip="10.0.0.1",
                port=8888, subnet_mask=24, os_start_ip="10.0.0.2",
                os_end_ip="10.0.0.3")
            workflow = InstallationWorkflow(
                settings, connect_cobbler=Mock(), host_store=Mock(), power=Mock())
            with patch("cobbled.install_manager.workflow.subprocess.run",
                       return_value=subprocess.CompletedProcess([], 0, stderr="")) as run, \
                    patch("cobbled.install_manager.workflow."
                          "CobblerInstallationConfiguration.for_image", return_value=None):
                workflow.run(host_list=[], ks_name="sample", iso_name="sample",
                             arch="x86_64", install_rpm=" vim, ,git, ")
            self.assertEqual([call.args[0] for call in run.call_args_list],
                             [["yum", "search", "vim"], ["yum", "search", "git"]])

    def test_yum_lookup_is_bounded_and_timeout_returns_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "sample.ks").write_text("", encoding="utf-8")
            settings = InstallationSettings(
                ks_dir=directory, script_dir=directory, client_ip="10.0.0.1",
                port=8888, subnet_mask=24, os_start_ip="10.0.0.2",
                os_end_ip="10.0.0.3", rpm_search_timeout=45)
            workflow = InstallationWorkflow(
                settings, connect_cobbler=Mock(), host_store=Mock(), power=Mock())
            with patch("cobbled.install_manager.workflow.subprocess.run",
                       side_effect=subprocess.TimeoutExpired(["yum", "search", "vim"], 45)) as run:
                result = workflow.run(
                    host_list=[], ks_name="sample", iso_name="sample",
                    arch="x86_64", install_rpm="vim")
        self.assertEqual(result.code, 400)
        run.assert_called_once()
        self.assertEqual(run.call_args.kwargs["timeout"], 45)

    def test_lookup_errors_are_logged_and_distinguished(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "sample.ks").write_text("", encoding="utf-8")
            settings = InstallationSettings(
                ks_dir=directory, script_dir=directory, client_ip="10.0.0.1",
                port=8888, subnet_mask=24, os_start_ip="10.0.0.2",
                os_end_ip="10.0.0.3")
            workflow = InstallationWorkflow(
                settings, connect_cobbler=Mock(), host_store=Mock(), power=Mock())
            for error, message in (
                    (subprocess.TimeoutExpired(["yum", "search", "vim"], 30), "timed out"),
                    (OSError("yum missing"), "Failed to run")):
                with self.subTest(error=error), \
                        patch("cobbled.install_manager.workflow.subprocess.run", side_effect=error), \
                        patch("cobbled.install_manager.workflow.LOGGER") as logger:
                    result = workflow.run(
                        host_list=[], ks_name="sample", iso_name="sample",
                        arch="x86_64", install_rpm="vim")
                    self.assertIn(message, result.msg)
                    logger.exception.assert_called_once()

    def test_invalid_install_rpm_returns_check_rpm_name_tips(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "sample.ks").write_text("", encoding="utf-8")
            settings = InstallationSettings(
                ks_dir=directory, script_dir=directory, client_ip="10.0.0.1",
                port=8888, subnet_mask=24, os_start_ip="10.0.0.2",
                os_end_ip="10.0.0.3")
            workflow = InstallationWorkflow(
                settings, connect_cobbler=Mock(), host_store=Mock(), power=Mock())
            invalid_rpms = (
                ["vim"],
                "vim; echo injected",
                "-y",
                ",".join(["vim"] * 11),
                "v" * 257,
            )
            for install_rpm in invalid_rpms:
                with self.subTest(install_rpm=install_rpm), \
                        patch("cobbled.install_manager.workflow.subprocess.run") as run:
                    result = workflow.run(
                        host_list=[], ks_name="sample", iso_name="sample",
                        arch="x86_64", install_rpm=install_rpm)
                self.assertEqual(result.code, 400)
                self.assertEqual(result.msg, InstallCons.CHECK_RPM_NAME_TIPS)
                self.assertIsNone(result.data)
                run.assert_not_called()

    def test_yum_search_missing_package_returns_check_rpm_exits_tips(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "sample.ks").write_text("", encoding="utf-8")
            settings = InstallationSettings(
                ks_dir=directory, script_dir=directory, client_ip="10.0.0.1",
                port=8888, subnet_mask=24, os_start_ip="10.0.0.2",
                os_end_ip="10.0.0.3")
            connect_cobbler = Mock()
            workflow = InstallationWorkflow(
                settings, connect_cobbler=connect_cobbler,
                host_store=Mock(), power=Mock())
            cases = (
                ("non_zero_exit", subprocess.CompletedProcess(
                    ["yum", "search", "missing-pkg"], 1, stdout="", stderr="")),
                ("no_matches_stderr", subprocess.CompletedProcess(
                    ["yum", "search", "missing-pkg"], 0, stdout="",
                    stderr="Error: No matches found.")),
            )
            for label, completed in cases:
                with self.subTest(case=label), \
                        patch("cobbled.install_manager.workflow.subprocess.run",
                              return_value=completed) as run:
                    result = workflow.run(
                        host_list=[], ks_name="sample", iso_name="sample",
                        arch="x86_64", install_rpm="missing-pkg")
                self.assertEqual(result.code, 400)
                self.assertEqual(result.msg, InstallCons.CHECK_RPM_EXITS_TIPS + "missing-pkg")
                self.assertIsNone(result.data)
                run.assert_called_once()
            connect_cobbler.assert_not_called()


class TestHostScheduler(unittest.TestCase):

    def _installing_hosts(self, count):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        with engine.begin() as connection:
            connection.exec_driver_sql("""
                CREATE TRIGGER raw_host_update_time
                AFTER UPDATE ON raw_host
                FOR EACH ROW
                BEGIN
                    UPDATE raw_host
                       SET update_time = datetime(OLD.update_time, '+1 day')
                     WHERE host_id = NEW.host_id;
                END
            """)
        session = sessionmaker(bind=engine)()
        self.addCleanup(engine.dispose)
        self.addCleanup(session.close)

        update_time = datetime.now() - timedelta(minutes=10)
        for index in range(count):
            session.add(RawHost(
                host_id=str(index),
                host_name=f"host-{index}",
                bmc_ip=f"10.0.0.{index + 1}",
                bmc_user_name="user",
                bmc_passwd="password",
                host_mac=f"00:00:00:00:00:{index:02x}",
                status=3,
                installation_round=f"round-{index}",
                installation_system=f"system-{index}",
                installation_started_at=update_time,
                update_time=update_time,
            ))
        session.commit()

        host_proxy = HostProxy.__new__(HostProxy)
        host_proxy.session = session
        self.addCleanup(host_proxy.close)
        return host_proxy

    def test_checks_all_installing_hosts_across_batches(self):
        host_proxy = self._installing_hosts(11)
        session = host_proxy.session
        remote_server = Mock()
        remote_factory = Mock()
        remote_factory.get_remote_server.return_value = (remote_server, "token")

        with patch.object(view, "HostProxy", return_value=host_proxy), \
                patch.object(view, "RemoteServer", return_value=remote_factory), \
                patch.object(view, "HOST_SCHEDULER_BATCH_SIZE", 10, create=True), \
                patch.dict(view.configuration.host, OS_INSTALLED_TIME=5):
            view.host_scheduler()

        installing_count = session.query(RawHost).filter(RawHost.status == 3).count()
        failed_count = session.query(RawHost).filter(RawHost.status == 4).count()
        self.assertEqual(installing_count, 0)
        self.assertEqual(failed_count, 11)
        self.assertEqual(remote_server.remove_system.call_count, 11)
        self.assertEqual(remote_server.sync_dhcp.call_count, 11)

    def test_default_check_waits_for_total_timeout_without_logs(self):
        proxy = self._installing_hosts(1)
        host = proxy.session.get(RawHost, "0")
        with patch.object(view.configuration, "host", default_config.host.copy()), \
                patch.object(view, "check_install_log_dir") as check:
            view._check_installation_status(proxy)
            self.assertEqual(host.status, 3)
            self.assertEqual(proxy.session.query(InstallationCleanup).count(), 0)
            host.installation_started_at -= timedelta(minutes=21)
            proxy.session.commit()
            view._check_installation_status(proxy)
        check.assert_not_called()
        self.assertEqual(host.status, 4)
        self.assertEqual(proxy.session.query(InstallationCleanup).one().state, "pending")

    def test_missing_directory_warns_once_across_batches_and_preserves_total_timeout(self):
        proxy = self._installing_hosts(3)
        hosts = proxy.session.query(RawHost).order_by(RawHost.host_id).all()
        hosts[2].installation_started_at -= timedelta(minutes=21)
        proxy.session.commit()

        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(view.configuration.host, ENABLE_INSTALL_LOG_CHECK=True,
                           OS_INSTALL_LOG_DIR=os.path.join(directory, "missing"), OS_INSTALLED_TIME=30), \
                patch.object(view, "HOST_SCHEDULER_BATCH_SIZE", 1), \
                patch.object(view, "check_install_log_dir", wraps=view.check_install_log_dir) as check, \
                patch.object(view, "LOGGER") as logger:
            view._check_installation_status(proxy)

        check.assert_called_once()
        self.assertEqual([host.status for host in hosts], [3, 3, 4])
        self.assertEqual(logger.warning.call_count, 2)
        self.assertIn("directory unavailable", logger.warning.call_args_list[0].args[0])
        self.assertEqual(logger.warning.call_args_list[1].args[3], "total_timeout")


_UNSET = object()


class TestCheckInstallationStatus(unittest.TestCase):

    @staticmethod
    def _make_host(host_id="1", host_name="host-1", round_id="round-1",
                   started_at=_UNSET, update_time=_UNSET, installation_system="system-1"):
        if started_at is _UNSET:
            started_at = datetime.now() - timedelta(minutes=10)
        if update_time is _UNSET:
            update_time = started_at
        return SimpleNamespace(
            host_id=host_id,
            host_name=host_name,
            installation_round=round_id,
            installation_system=installation_system,
            installation_started_at=started_at,
            update_time=update_time,
        )

    @staticmethod
    def _write_log(directory, host_name, host_id, mtime_offset_seconds=0):
        log_path = Path(directory, f"{host_name}-{host_id}.log")
        log_path.write_text("installing...\n", encoding="utf-8")
        target_mtime = (datetime.now() - timedelta(seconds=mtime_offset_seconds)).timestamp()
        os.utime(log_path, (target_mtime, target_mtime))
        return log_path

    def test_query_failure_logs_error_and_stops(self):
        host_proxy = Mock()
        host_proxy.session = Mock()
        host_proxy.query_hosts_by_status_batch.return_value = (False, [])
        lifecycle = Mock()

        with patch.object(view, "InstallationLifecycle", return_value=lifecycle), \
                patch.object(view, "LOGGER") as logger:
            view._check_installation_status(host_proxy)

        host_proxy.query_hosts_by_status_batch.assert_called_once_with(
            3, view.HOST_SCHEDULER_BATCH_SIZE, None, None)
        logger.error.assert_called_once_with(
            "Query installing hosts failed during scheduled task.")
        lifecycle.finish.assert_not_called()

    def test_empty_hosts_exits_cleanly(self):
        host_proxy = Mock()
        host_proxy.session = Mock()
        host_proxy.query_hosts_by_status_batch.return_value = (True, [])
        lifecycle = Mock()

        with patch.object(view, "InstallationLifecycle", return_value=lifecycle), \
                patch.object(view, "LOGGER") as logger:
            view._check_installation_status(host_proxy)

        host_proxy.query_hosts_by_status_batch.assert_called_once_with(
            3, view.HOST_SCHEDULER_BATCH_SIZE, None, None)
        logger.error.assert_not_called()
        lifecycle.finish.assert_not_called()

    def _scan(self, hosts, *, finish_results=None, **settings):
        self.host_proxy = Mock()
        self.host_proxy.query_hosts_by_status_batch.return_value = (True, hosts)
        self.lifecycle = Mock()
        self.lifecycle.finish.return_value = True
        self.lifecycle.finish.side_effect = finish_results
        self.logger = Mock()
        options = dict(default_config.host, **settings)
        with patch.object(view.configuration, "host", options), \
                patch.object(view, "InstallationLifecycle", return_value=self.lifecycle), \
                patch.object(view, "LOGGER", self.logger):
            view._check_installation_status(self.host_proxy)

    def test_skips_host_installing_less_than_300_seconds(self):
        host = self._make_host(started_at=datetime.now() - timedelta(seconds=120))
        with patch.object(view, "check_install_log_dir") as check, \
                patch.object(view, "probe_install_log") as probe:
            self._scan([host], ENABLE_INSTALL_LOG_CHECK=True)
        check.assert_not_called()
        probe.assert_not_called()
        self.lifecycle.finish.assert_not_called()

    def test_keeps_installing_when_log_recently_updated_and_within_limit(self):
        host = self._make_host()
        with tempfile.TemporaryDirectory() as log_dir, \
                patch.object(view, "probe_install_log", wraps=view.probe_install_log) as probe:
            self._write_log(log_dir, host.host_name, host.host_id, mtime_offset_seconds=30)
            self._scan([host], ENABLE_INSTALL_LOG_CHECK=True, OS_INSTALL_LOG_DIR=log_dir)
        probe.assert_called_once_with(log_dir, host.host_name, host.host_id)
        self.lifecycle.finish.assert_not_called()

    def test_marks_failed_when_log_mtime_exceeds_120_seconds(self):
        host = self._make_host()
        with tempfile.TemporaryDirectory() as log_dir:
            self._write_log(log_dir, host.host_name, host.host_id, mtime_offset_seconds=180)
            self._scan([host], ENABLE_INSTALL_LOG_CHECK=True, OS_INSTALL_LOG_DIR=log_dir)

        self.lifecycle.finish.assert_called_once_with(
            "1", "round-1", succeeded=False, expected_started_at=host.installation_started_at, reason="log_stall_timeout")
        self.logger.warning.assert_called_once()
        self.assertEqual(self.logger.warning.call_args.args[3], "log_stall_timeout")

    def test_marks_failed_when_total_duration_exceeds_os_installed_time(self):
        started_at = datetime.now() - timedelta(minutes=31)
        host = self._make_host(started_at=started_at)
        with patch.object(view, "check_install_log_dir") as check:
            self._scan([host], ENABLE_INSTALL_LOG_CHECK=True)
        check.assert_not_called()
        self.lifecycle.finish.assert_called_once_with(
            "1", "round-1", succeeded=False, expected_started_at=started_at, reason="total_timeout")

    def test_logs_error_and_skips_legacy_host_without_installation_round(self):
        legacy_host = self._make_host(round_id=None)
        normal_host = self._make_host(host_id="2", round_id="round-2")
        self._scan([legacy_host, normal_host], OS_INSTALLED_TIME=5)
        self.logger.error.assert_called_once_with(
            "Legacy installation requires manual cleanup: %s", "1")
        self.lifecycle.finish.assert_called_once_with(
            "2", "round-2", succeeded=False, expected_started_at=normal_host.installation_started_at, reason="total_timeout")

    def test_ignores_installation_conflict_and_continues(self):
        host_1 = self._make_host()
        host_2 = self._make_host(host_id="2", round_id="round-2")
        self._scan([host_1, host_2], OS_INSTALLED_TIME=5,
                   finish_results=[InstallationConflict("new round started"), True])
        self.assertEqual(self.lifecycle.finish.call_args_list, [
            call("1", "round-1", succeeded=False, expected_started_at=host_1.installation_started_at, reason="total_timeout"),
            call("2", "round-2", succeeded=False, expected_started_at=host_2.installation_started_at, reason="total_timeout"),
        ])
        self.logger.warning.assert_called_once()

    def test_dirty_rows_do_not_block_following_host(self):
        missing_system = self._make_host(installation_system=None)
        missing_time = self._make_host(host_id="2", started_at=None, update_time=None)
        valid = self._make_host(host_id="3", round_id="round-3")
        self._scan([missing_system, missing_time, valid], OS_INSTALLED_TIME=5)
        self.assertEqual(self.logger.error.call_count, 2)
        self.lifecycle.finish.assert_called_once_with(
            "3", "round-3", succeeded=False, expected_started_at=valid.installation_started_at, reason="total_timeout")

    def test_database_failure_rolls_back_and_continues(self):
        valid = self._make_host(host_id="2", round_id="round-2")
        self._scan([self._make_host(), valid], OS_INSTALLED_TIME=5,
                   finish_results=[SQLAlchemyError("write failed"), True])
        self.host_proxy.session.rollback.assert_called_once()
        self.logger.exception.assert_called_once()
        self.lifecycle.finish.assert_called_with(
            "2", "round-2", succeeded=False, expected_started_at=valid.installation_started_at, reason="total_timeout")
        self.logger.warning.assert_called_once()
        self.assertEqual(self.logger.warning.call_args.args[1], "2")

    def test_completed_host_skips_timeout_warning(self):
        self._scan([self._make_host()], OS_INSTALLED_TIME=5, finish_results=[False])
        self.logger.warning.assert_not_called()
        self.logger.debug.assert_called_once_with(
            "Skipped timeout transition for host %s (round %s): host already finished", "1", "round-1")

    def test_preparation_uses_update_time_but_finishes_with_null_snapshot(self):
        now = datetime.now()
        preparing = self._make_host(started_at=None, update_time=now - timedelta(minutes=10))
        abandoned = self._make_host(host_id="2", round_id="round-2", started_at=None,
                                    update_time=now - timedelta(minutes=31))
        with patch.object(view, "check_install_log_dir") as check:
            self._scan([preparing, abandoned], ENABLE_INSTALL_LOG_CHECK=True)
        check.assert_not_called()
        self.lifecycle.finish.assert_called_once_with(
            "2", "round-2", succeeded=False, expected_started_at=None, reason="total_timeout")

    def test_reinstall_ignores_stale_log_until_startup_deadline(self):
        host = self._make_host()
        now = host.installation_started_at + timedelta(minutes=10)
        with tempfile.TemporaryDirectory() as log_dir, patch.object(view, "datetime") as clock:
            clock.now.return_value = now
            self._write_log(log_dir, host.host_name, host.host_id, mtime_offset_seconds=3600)
            self._scan([host], ENABLE_INSTALL_LOG_CHECK=True, OS_INSTALL_LOG_DIR=log_dir,
                       INSTALL_LOG_STARTUP_TIMEOUT=601)
            self.lifecycle.finish.assert_not_called()
            self._scan([host], ENABLE_INSTALL_LOG_CHECK=True, OS_INSTALL_LOG_DIR=log_dir,
                       INSTALL_LOG_STARTUP_TIMEOUT=600)
        self.assertEqual(clock.now.call_count, 2)
        self.logger.warning.assert_called_once_with(
            "Installation timed out for host %s (round %s): reason=%s elapsed=%.1fs idle=%s stale_log_ignored=%s",
            "1", "round-1", "log_startup_timeout", 600.0, "n/a", True)

    def test_file_probe_errors_are_local_to_one_host(self):
        first = self._make_host()
        second = self._make_host(host_id="2", round_id="round-2")
        with tempfile.TemporaryDirectory() as log_dir:
            Path(log_dir, "host-1-1.log").mkdir()
            self._write_log(log_dir, second.host_name, second.host_id, mtime_offset_seconds=60)
            self._scan([first, second], ENABLE_INSTALL_LOG_CHECK=True,
                       OS_INSTALL_LOG_DIR=log_dir, INSTALL_LOG_STALL_TIMEOUT=30)
        self.assertEqual(self.logger.warning.call_count, 2)
        self.assertIn("Cannot probe", self.logger.warning.call_args_list[0].args[0])
        self.assertEqual(self.logger.warning.call_args_list[1].args[3], "log_stall_timeout")
        self.lifecycle.finish.assert_called_once_with(
            "2", "round-2", succeeded=False, expected_started_at=second.installation_started_at, reason="log_stall_timeout")

    def test_directory_disappearing_during_scan_warns_once(self):
        with tempfile.TemporaryDirectory() as directory:
            log_dir = Path(directory) / "logs"
            log_dir.mkdir()

            def check_then_remove(path):
                result = view_check(path)
                log_dir.rmdir()
                return result

            view_check = view.check_install_log_dir
            with patch.object(view, "check_install_log_dir", side_effect=check_then_remove), \
                    patch.object(view, "probe_install_log", wraps=view.probe_install_log) as probe:
                self._scan([self._make_host(), self._make_host(host_id="2")],
                           ENABLE_INSTALL_LOG_CHECK=True, OS_INSTALL_LOG_DIR=str(log_dir))
        probe.assert_called_once()
        self.lifecycle.finish.assert_not_called()
        self.logger.warning.assert_called_once()
        self.assertIn("directory unavailable", self.logger.warning.call_args.args[0])

    def test_invalid_runtime_settings_are_rejected(self):
        for settings in ({"ENABLE_INSTALL_LOG_CHECK": "false"}, {"OS_INSTALLED_TIME": True}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                self._scan([self._make_host()], **settings)


class TestGetInstallLogFile(unittest.TestCase):

    def setUp(self):
        self.app = Flask(__name__)
        self.app_context = self.app.app_context()
        self.app_context.push()

    def tearDown(self):
        self.app_context.pop()

    def test_rejects_empty_json_body(self):
        with self.app.test_request_context(json={}):
            response = view.GetInstallLogFile().post()

        self.assertEqual(response.json["code"], 400)
        self.assertEqual(response.json["msg"], InstallCons.CHECK_LOG_FILE_NAME_TIPS)

    def test_rejects_non_string_log_file_name(self):
        for invalid_name in (123, [], ["host-1"], {"name": "host-1"}, True):
            with self.subTest(log_file_name=invalid_name), \
                    self.app.test_request_context(json={"log_file_name": invalid_name}):
                response = view.GetInstallLogFile().post()

            self.assertEqual(response.json["code"], 400)
            self.assertEqual(response.json["msg"], InstallCons.CHECK_LOG_FILE_NAME_TIPS)

    def test_rejects_missing_log_file(self):
        with tempfile.TemporaryDirectory() as log_dir:
            with self.app.test_request_context(json={"log_file_name": "missing-host"}), \
                    patch.object(view, "os_install_log_dir", log_dir):
                response = view.GetInstallLogFile().post()

        self.assertEqual(response.json["code"], 400)
        self.assertEqual(response.json["msg"], InstallCons.CHECK_LOG_FILE_EXITS_TIPS)

    def test_rejects_directory_matching_log_file_path(self):
        with tempfile.TemporaryDirectory() as log_dir:
            os.mkdir(os.path.join(log_dir, "host-dir.log"))
            with self.app.test_request_context(json={"log_file_name": "host-dir"}), \
                    patch.object(view, "os_install_log_dir", log_dir):
                response = view.GetInstallLogFile().post()

        self.assertEqual(response.json["code"], 400)
        self.assertEqual(response.json["msg"], InstallCons.CHECK_LOG_FILE_EXITS_TIPS)

    def test_rejects_when_commonpath_does_not_match_base_dir(self):
        with tempfile.TemporaryDirectory() as log_dir:
            Path(log_dir, "host-1.log").write_text("log content", encoding="utf-8")
            with self.app.test_request_context(json={"log_file_name": "host-1"}), \
                    patch.object(view, "os_install_log_dir", log_dir), \
                    patch.object(view.os.path, "commonpath", return_value="/unrelated"):
                response = view.GetInstallLogFile().post()

        self.assertEqual(response.json["code"], 400)
        self.assertEqual(response.json["msg"], InstallCons.CHECK_LOG_FILE_EXITS_TIPS)

    def test_rejects_when_resolved_path_equals_base_dir(self):
        with tempfile.TemporaryDirectory() as log_dir:
            expected_base_dir = os.path.abspath(log_dir)
            with self.app.test_request_context(json={"log_file_name": "host-1"}), \
                    patch.object(view, "os_install_log_dir", log_dir), \
                    patch.object(view.os.path, "abspath", return_value=expected_base_dir):
                response = view.GetInstallLogFile().post()

        self.assertEqual(response.json["code"], 400)
        self.assertEqual(response.json["msg"], InstallCons.CHECK_LOG_FILE_EXITS_TIPS)

    def test_rejects_when_commonpath_raises_value_error(self):
        with tempfile.TemporaryDirectory() as log_dir:
            Path(log_dir, "host-1.log").write_text("log content", encoding="utf-8")
            with self.app.test_request_context(json={"log_file_name": "host-1"}), \
                    patch.object(view, "os_install_log_dir", log_dir), \
                    patch.object(view.os.path, "commonpath",
                                 side_effect=ValueError("Paths don't have the same drive")):
                response = view.GetInstallLogFile().post()

        self.assertEqual(response.json["code"], 400)
        self.assertEqual(response.json["msg"], InstallCons.CHECK_LOG_FILE_EXITS_TIPS)


if __name__ == "__main__":
    unittest.main()
