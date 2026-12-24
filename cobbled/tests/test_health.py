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
"""Unit tests for GET /cobbler/health and HealthChecker."""

import os
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from flask import Flask
from flask_apscheduler import APScheduler
from flask_restful import Api
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

from cobbled.conf.constant import HealthCons, RouteCons
from cobbled.health_manager import view as health_view
from cobbled.health_manager.checker import HealthChecker
from cobbled.health_manager.view import HealthCheck
from cobbled.util.apscheduler import SchedulerConfig


def _build_sqlite_engine(tables=("raw_host", "installation_cleanup")):
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    with engine.begin() as conn:
        for table_name in tables:
            conn.execute(text(f"CREATE TABLE {table_name} (id INTEGER PRIMARY KEY)"))
    return engine


def _build_scheduler(running=True, has_job=True, next_run_time=None):
    if next_run_time is None and has_job:
        next_run_time = datetime(2026, 11, 27, 10, 30, 0, tzinfo=timezone.utc)
    scheduler = MagicMock()
    scheduler.running = running
    if has_job:
        job = SimpleNamespace(id=HealthCons.SCHEDULER_JOB_ID, next_run_time=next_run_time)
        scheduler.get_job.return_value = job
    else:
        scheduler.get_job.return_value = None
    return scheduler


def _build_test_app(scheduler=None):
    app = Flask("health-test")
    api = Api()
    api.add_resource(HealthCheck, RouteCons.HEALTH)
    api.init_app(app)
    if scheduler is not None:
        app.apscheduler = scheduler
    return app


class TestHealthCheckEndpoint(unittest.TestCase):
    """Tests for GET /cobbler/health endpoint and HealthChecker."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        self.iso_dir = os.path.join(self.temp_dir.name, "iso_upload")
        self.http_dir = os.path.join(self.temp_dir.name, "http")
        self.ks_dir = os.path.join(self.http_dir, "ks")
        self.script_dir = os.path.join(self.temp_dir.name, "script_upload")
        self.log_dir = os.path.join(self.temp_dir.name, "osinstall")
        for path in (self.iso_dir, self.ks_dir, self.script_dir, self.log_dir):
            os.makedirs(path, exist_ok=True)

        self.config = SimpleNamespace(
            iso={"UPLOAD_DIR": self.iso_dir},
            ks={"HTTP_DIR": self.http_dir},
            script={"SCRIPT_DIR": self.script_dir},
            host={
                "OS_INSTALL_LOG_DIR": self.log_dir,
                "CHECK_BMC_CONNECTION": 1,
            },
            mysql={"ENGINE_FORMAT": "mysql+pymysql://dbuser:supersecret@10.0.0.1:3306/aops"},
            cobbler_server={
                "SERVER": "https://cobbler.secret.local/cobbler_api",
                "USER": "cobbler_admin",
                "PASSWD": "cobbler_secret_password",
            },
        )
        self.clock = [100.0]

    def _make_checker(
        self,
        *,
        engine=None,
        engine_provider=None,
        cobbler_factory=None,
        which_func=None,
        cache_ttl=5.0,
        wait_timeout=HealthCons.WAIT_TIMEOUT_SECONDS,
    ):
        if engine_provider is None:
            if engine is None:
                engine = _build_sqlite_engine()
            engine_provider = lambda: engine
        if cobbler_factory is None:
            cobbler_factory = lambda: (MagicMock(), "token-123")
        if which_func is None:
            which_func = lambda name: f"/usr/bin/{name}"

        return HealthChecker(
            config=self.config,
            engine_provider=engine_provider,
            cobbler_factory=cobbler_factory,
            which_func=which_func,
            cache_ttl=cache_ttl,
            wait_timeout=wait_timeout,
            monotonic_func=lambda: self.clock[0],
        )

    def test_power_mode_in_live_and_full(self):
        checker = self._make_checker(cache_ttl=0)
        for raw, expected in [(None, "control"), (" QUERY ", "query"), ("off", "off"), ("bad", "off")]:
            if raw is not None:
                self.config.host["BMC_POWER_MODE"] = raw
            self.assertEqual(checker.check_live()["bmc_power_mode"], expected)
            self.assertEqual(checker.check_full()["bmc_power_mode"], expected)

    def test_live_mode_returns_200_without_external_checks(self):
        mysql_provider = MagicMock(side_effect=AssertionError("MySQL should not be called in live mode"))
        cobbler_factory = MagicMock(side_effect=AssertionError("Cobbler should not be called in live mode"))
        checker = self._make_checker(engine_provider=mysql_provider, cobbler_factory=cobbler_factory)

        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker):
            client = _build_test_app().test_client()
            resp = client.get("/cobbler/health?mode=live")

        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(body["code"], 200)
        self.assertEqual(body["msg"], HealthCons.HEALTHY_TIPS)
        self.assertEqual(body["data"]["status"], "ok")
        self.assertEqual(body["data"]["mode"], "live")
        self.assertEqual(body["data"]["checks"], {})
        self.assertFalse(body["data"]["cached"])
        mysql_provider.assert_not_called()
        cobbler_factory.assert_not_called()

    def test_invalid_mode_and_refresh_return_400(self):
        checker = self._make_checker()
        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker):
            client = _build_test_app(_build_scheduler()).test_client()
            bad_mode = client.get("/cobbler/health?mode=invalid")
            bad_refresh = client.get("/cobbler/health?refresh=yes")

        self.assertEqual(bad_mode.status_code, 400)
        self.assertEqual(bad_mode.get_json(), {"code": 400, "msg": HealthCons.INVALID_MODE_TIPS})
        self.assertEqual(bad_refresh.status_code, 400)
        self.assertEqual(bad_refresh.get_json(), {"code": 400, "msg": HealthCons.INVALID_REFRESH_TIPS})

    def test_full_mode_all_healthy_returns_200(self):
        checker = self._make_checker()
        scheduler = _build_scheduler()

        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker):
            client = _build_test_app(scheduler).test_client()
            resp = client.get("/cobbler/health")

        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(body["code"], 200)
        self.assertEqual(body["msg"], HealthCons.HEALTHY_TIPS)
        data = body["data"]
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["mode"], "full")
        self.assertFalse(data["cached"])
        self.assertEqual(data["checks"]["mysql"]["status"], "ok")
        self.assertEqual(
            data["checks"]["mysql"]["tables"],
            {"raw_host": True, "installation_cleanup": True},
        )
        self.assertEqual(data["checks"]["cobbler"]["status"], "ok")
        self.assertEqual(data["checks"]["directories"]["status"], "ok")
        self.assertEqual(data["checks"]["tools"]["status"], "ok")
        self.assertEqual(data["checks"]["scheduler"]["status"], "ok")
        self.assertTrue(data["checks"]["scheduler"]["running"])
        self.assertTrue(data["checks"]["scheduler"]["job_present"])
        self.assertIsNotNone(data["checks"]["scheduler"]["next_run_time"])

    def test_mysql_missing_table_returns_503(self):
        engine = _build_sqlite_engine(tables=("raw_host",))
        checker = self._make_checker(engine=engine)
        scheduler = _build_scheduler()

        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker):
            resp = _build_test_app(scheduler).test_client().get("/cobbler/health")

        self.assertEqual(resp.status_code, 503)
        mysql_check = resp.get_json()["data"]["checks"]["mysql"]
        self.assertEqual(mysql_check["status"], "unhealthy")
        self.assertEqual(mysql_check["reason"], "missing_or_inaccessible_tables")
        self.assertEqual(mysql_check["tables"], {"raw_host": True, "installation_cleanup": False})

    def test_mysql_not_initialized_and_connection_failure_return_503(self):
        checker_none = self._make_checker(engine_provider=lambda: None)
        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker_none):
            resp_none = _build_test_app(_build_scheduler()).test_client().get("/cobbler/health")
        self.assertEqual(resp_none.status_code, 503)
        self.assertEqual(
            resp_none.get_json()["data"]["checks"]["mysql"]["reason"],
            "engine_not_initialized",
        )

        broken_engine = MagicMock()
        broken_engine.connect.side_effect = RuntimeError("mysql://root:secret@10.0.0.1/aops failed")
        checker_err = self._make_checker(engine=broken_engine)
        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker_err):
            resp_err = _build_test_app(_build_scheduler()).test_client().get("/cobbler/health")
        self.assertEqual(resp_err.status_code, 503)
        self.assertEqual(
            resp_err.get_json()["data"]["checks"]["mysql"]["reason"],
            "mysql_connection_failed",
        )
        self.assertNotIn("secret", resp_err.get_data(as_text=True))

    def test_cobbler_failures_and_response_sanitization(self):
        checker_cfg = self._make_checker(
            cobbler_factory=MagicMock(side_effect=ValueError("Cobbler server, user or password is empty"))
        )
        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker_cfg):
            resp_cfg = _build_test_app(_build_scheduler()).test_client().get("/cobbler/health")
        self.assertEqual(resp_cfg.status_code, 503)
        self.assertEqual(
            resp_cfg.get_json()["data"]["checks"]["cobbler"]["reason"],
            "cobbler_config_invalid",
        )

        checker_conn = self._make_checker(
            cobbler_factory=MagicMock(
                side_effect=ConnectionError("Cobbler server https://cobbler.secret.local/cobbler_api is unreachable")
            )
        )
        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker_conn):
            resp_conn = _build_test_app(_build_scheduler()).test_client().get("/cobbler/health")
        self.assertEqual(resp_conn.status_code, 503)
        raw_text = resp_conn.get_data(as_text=True)
        self.assertEqual(
            resp_conn.get_json()["data"]["checks"]["cobbler"]["reason"],
            "cobbler_unreachable_or_auth_failed",
        )
        for sensitive in (
            "cobbler.secret.local",
            "cobbler_api",
            "cobbler_secret_password",
            "supersecret",
            self.iso_dir,
            self.ks_dir,
            self.script_dir,
            self.log_dir,
        ):
            self.assertNotIn(sensitive, raw_text)

    def test_directory_checks_and_grading(self):
        # 1) Missing required ISO directory -> 503 unhealthy
        os.rmdir(self.iso_dir)
        checker = self._make_checker()
        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker):
            resp = _build_test_app(_build_scheduler()).test_client().get("/cobbler/health")
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(
            resp.get_json()["data"]["checks"]["directories"]["items"]["iso"],
            {"status": "unhealthy", "required": True, "reason": "directory_missing"},
        )

        # 2) KS path is a file instead of directory -> 503 unhealthy
        os.makedirs(self.iso_dir, exist_ok=True)
        os.rmdir(self.ks_dir)
        with open(self.ks_dir, "w", encoding="utf-8") as fp:
            fp.write("not a dir")
        checker.clear_cache()
        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker):
            resp = _build_test_app(_build_scheduler()).test_client().get("/cobbler/health")
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(
            resp.get_json()["data"]["checks"]["directories"]["items"]["ks"]["reason"],
            "not_a_directory",
        )

        # 3) Script directory not writable -> 503 unhealthy
        os.remove(self.ks_dir)
        os.makedirs(self.ks_dir, exist_ok=True)
        real_access = os.access

        def fake_access(path, mode):
            if path == self.script_dir:
                return False
            return real_access(path, mode)

        checker.clear_cache()
        with patch("cobbled.health_manager.checker.os.access", side_effect=fake_access):
            with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker):
                resp = _build_test_app(_build_scheduler()).test_client().get("/cobbler/health")
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(
            resp.get_json()["data"]["checks"]["directories"]["items"]["script"]["reason"],
            "directory_not_writable",
        )

        # 4) Read-only filesystem reported by statvfs -> 503 unhealthy
        checker.clear_cache()
        fake_stat = SimpleNamespace(f_flag=1)
        with patch("cobbled.health_manager.checker.os.ST_RDONLY", 1, create=True):
            with patch("cobbled.health_manager.checker.os.statvfs", return_value=fake_stat, create=True):
                with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker):
                    resp = _build_test_app(_build_scheduler()).test_client().get("/cobbler/health")
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(
            resp.get_json()["data"]["checks"]["directories"]["items"]["iso"]["reason"],
            "filesystem_read_only",
        )

        # 5) Optional install_log missing -> 200 degraded
        os.rmdir(self.log_dir)
        checker.clear_cache()
        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker):
            resp = _build_test_app(_build_scheduler()).test_client().get("/cobbler/health")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(body["msg"], HealthCons.DEGRADED_TIPS)
        self.assertEqual(body["data"]["status"], "degraded")
        self.assertEqual(
            body["data"]["checks"]["directories"]["items"]["install_log"],
            {"status": "degraded", "required": False, "reason": "directory_missing"},
        )

    def test_tool_checks_and_bmc_toggle(self):
        # Missing ipmitool with CHECK_BMC_CONNECTION=1 -> 503 unhealthy
        checker = self._make_checker(which_func=lambda name: None if name == "ipmitool" else "/usr/bin/ksvalidator")
        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker):
            resp = _build_test_app(_build_scheduler()).test_client().get("/cobbler/health")
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(
            resp.get_json()["data"]["checks"]["tools"]["items"]["ipmitool"],
            {"status": "unhealthy", "required": True, "available": False, "reason": "tool_not_found"},
        )

        # Missing ipmitool with CHECK_BMC_CONNECTION=0 -> 200 degraded
        self.config.host["CHECK_BMC_CONNECTION"] = 0
        checker.clear_cache()
        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker):
            resp = _build_test_app(_build_scheduler()).test_client().get("/cobbler/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["data"]["status"], "degraded")
        self.assertEqual(
            resp.get_json()["data"]["checks"]["tools"]["items"]["ipmitool"],
            {"status": "degraded", "required": False, "available": False, "reason": "tool_not_found"},
        )

        # Missing ksvalidator -> 200 degraded
        self.config.host["CHECK_BMC_CONNECTION"] = 1
        checker_ks = self._make_checker(
            which_func=lambda name: None if name == "ksvalidator" else "/usr/bin/ipmitool"
        )
        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker_ks):
            resp = _build_test_app(_build_scheduler()).test_client().get("/cobbler/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["data"]["status"], "degraded")
        self.assertEqual(
            resp.get_json()["data"]["checks"]["tools"]["items"]["ksvalidator"],
            {"status": "degraded", "required": False, "available": False, "reason": "tool_not_found"},
        )

    def test_bash_tool_check_reports_missing_bash(self):
        """A missing bash is reported as a degraded, optional tool check."""
        checker = self._make_checker(
            which_func=lambda name: None if name == "bash" else "/usr/bin/" + name
        )
        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker):
            resp = _build_test_app(_build_scheduler()).test_client().get("/cobbler/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["data"]["status"], "degraded")
        self.assertEqual(
            resp.get_json()["data"]["checks"]["tools"]["items"]["bash"],
            {"status": "degraded", "required": False, "available": False, "reason": "tool_not_found"},
        )

    def test_scheduler_checks(self):
        cases = (
            ("not_initialized", None, "scheduler_not_initialized"),
            ("not_running", _build_scheduler(running=False, has_job=True), "scheduler_not_running"),
            ("job_missing", _build_scheduler(running=True, has_job=False), "scheduler_job_missing"),
            (
                "job_paused",
                SimpleNamespace(running=True, get_job=lambda jid: SimpleNamespace(id=jid, next_run_time=None)),
                "scheduler_job_paused",
            ),
        )
        for name, scheduler, expected_reason in cases:
            with self.subTest(case=name):
                checker = self._make_checker()
                with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker):
                    resp = _build_test_app(scheduler).test_client().get("/cobbler/health")
                self.assertEqual(resp.status_code, 503)
                self.assertEqual(
                    resp.get_json()["data"]["checks"]["scheduler"]["reason"],
                    expected_reason,
                )

    def test_cache_ttl_and_refresh(self):
        cobbler_mock = MagicMock(return_value=(MagicMock(), "tok"))
        checker = self._make_checker(cobbler_factory=cobbler_mock, cache_ttl=5.0)
        scheduler = _build_scheduler()

        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker):
            client = _build_test_app(scheduler).test_client()

            first = client.get("/cobbler/health").get_json()["data"]
            self.assertFalse(first["cached"])
            self.assertEqual(cobbler_mock.call_count, 1)

            self.clock[0] += 2.0
            second = client.get("/cobbler/health").get_json()["data"]
            self.assertTrue(second["cached"])
            self.assertEqual(cobbler_mock.call_count, 1)

            forced = client.get("/cobbler/health?refresh=1").get_json()["data"]
            self.assertFalse(forced["cached"])
            self.assertEqual(cobbler_mock.call_count, 2)

            self.clock[0] += 6.0
            expired = client.get("/cobbler/health").get_json()["data"]
            self.assertFalse(expired["cached"])
            self.assertEqual(cobbler_mock.call_count, 3)

    def test_concurrent_full_checks_coalesce_via_singleflight(self):
        entered = threading.Event()
        release = threading.Event()
        call_count = 0
        count_lock = threading.Lock()

        def slow_cobbler():
            nonlocal call_count
            with count_lock:
                call_count += 1
            entered.set()
            release.wait(timeout=5)
            return MagicMock(), "tok"

        checker = self._make_checker(cobbler_factory=slow_cobbler, cache_ttl=5.0)
        scheduler = _build_scheduler()
        results = []

        def worker():
            results.append(checker.check_full(scheduler=scheduler))

        threads = [threading.Thread(target=worker) for _ in range(5)]
        threads[0].start()
        self.assertTrue(entered.wait(timeout=2))
        for thread in threads[1:]:
            thread.start()
        release.set()
        for thread in threads:
            thread.join(timeout=5)

        self.assertEqual(len(results), 5)
        self.assertEqual(call_count, 1)
        self.assertEqual(sum(1 for item in results if not item["cached"]), 1)
        self.assertEqual(sum(1 for item in results if item["cached"]), 4)

    def test_live_mode_ignores_invalid_refresh_param(self):
        checker = self._make_checker()
        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker):
            resp = _build_test_app().test_client().get("/cobbler/health?mode=live&refresh=bad")

        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(body["code"], 200)
        self.assertEqual(body["data"]["mode"], "live")
        self.assertEqual(body["data"]["status"], "ok")

    def test_singleflight_wait_timeout_returns_degraded_without_extra_probe(self):
        entered = threading.Event()
        release = threading.Event()
        call_count = 0
        count_lock = threading.Lock()

        def slow_cobbler():
            nonlocal call_count
            with count_lock:
                call_count += 1
            entered.set()
            release.wait(timeout=5)
            return MagicMock(), "tok"

        checker = self._make_checker(
            cobbler_factory=slow_cobbler,
            cache_ttl=5.0,
            wait_timeout=0.05,
        )
        scheduler = _build_scheduler()
        app = _build_test_app(scheduler)
        owner_result = []

        def run_owner():
            owner_result.append(checker.check_full(scheduler=scheduler))

        owner_thread = threading.Thread(target=run_owner)
        owner_thread.start()
        self.assertTrue(entered.wait(timeout=2))

        try:
            with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker):
                resp = app.test_client().get("/cobbler/health")
        finally:
            release.set()
            owner_thread.join(timeout=5)

        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(body["code"], 200)
        self.assertEqual(body["msg"], HealthCons.DEGRADED_TIPS)
        self.assertEqual(body["data"]["status"], "degraded")
        self.assertEqual(body["data"]["reason"], "health_check_timeout")
        self.assertEqual(body["data"]["bmc_power_mode"], "control")
        self.assertEqual(call_count, 1)
        self.assertEqual(owner_result[0]["status"], "ok")
        self.assertIsNone(checker._inflight_event)

    def test_singleflight_wait_timeout_prefers_valid_cache(self):
        entered = threading.Event()
        release = threading.Event()
        call_count = 0
        count_lock = threading.Lock()

        def controlled_cobbler():
            nonlocal call_count
            with count_lock:
                call_count += 1
                current = call_count
            if current == 2:
                entered.set()
                release.wait(timeout=5)
            return MagicMock(), "tok"

        checker = self._make_checker(
            cobbler_factory=controlled_cobbler,
            cache_ttl=5.0,
            wait_timeout=0.05,
        )
        scheduler = _build_scheduler()
        app = _build_test_app(scheduler)

        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker):
            client = app.test_client()
            initial = client.get("/cobbler/health")
            self.assertEqual(initial.status_code, 200)
            self.assertFalse(initial.get_json()["data"]["cached"])

            def run_refresh():
                checker.check_full(scheduler=scheduler, refresh=True)

            refresh_thread = threading.Thread(target=run_refresh)
            refresh_thread.start()
            self.assertTrue(entered.wait(timeout=2))
            try:
                resp = client.get("/cobbler/health")
            finally:
                release.set()
                refresh_thread.join(timeout=5)

        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(body["data"]["status"], "ok")
        self.assertTrue(body["data"]["cached"])
        self.assertEqual(call_count, 2)

    def test_mysql_probe_engine_applies_connect_and_pool_timeouts(self):
        import cobbled.database as database_module

        checker = HealthChecker(
            config=self.config,
            mysql_timeout=3,
        )
        fake_probe_engine = MagicMock()
        with patch("cobbled.health_manager.checker.create_engine", return_value=fake_probe_engine) as mock_create:
            engine_first = checker._get_engine()
            engine_second = checker._get_engine()

        self.assertIs(engine_first, fake_probe_engine)
        self.assertIs(engine_second, fake_probe_engine)
        mock_create.assert_called_once_with(
            database_module.ENGINE.url,
            pool_size=1,
            max_overflow=0,
            pool_timeout=3,
            pool_recycle=database_module.ENGINE.pool._recycle,
            pool_pre_ping=True,
            connect_args={"connect_timeout": 3, "read_timeout": 3, "write_timeout": 3},
        )

    def test_concurrent_refresh_requests_coalesce_via_singleflight(self):
        entered = threading.Event()
        release = threading.Event()
        call_count = 0
        count_lock = threading.Lock()

        def slow_cobbler():
            nonlocal call_count
            with count_lock:
                call_count += 1
            entered.set()
            release.wait(timeout=5)
            return MagicMock(), "tok"

        checker = self._make_checker(cobbler_factory=slow_cobbler, cache_ttl=5.0)
        scheduler = _build_scheduler()
        results = []

        def worker():
            results.append(checker.check_full(scheduler=scheduler, refresh=True))

        threads = [threading.Thread(target=worker) for _ in range(4)]
        threads[0].start()
        self.assertTrue(entered.wait(timeout=2))
        for thread in threads[1:]:
            thread.start()
        release.set()
        for thread in threads:
            thread.join(timeout=5)

        self.assertEqual(len(results), 4)
        self.assertEqual(call_count, 1)
        self.assertEqual(sum(1 for item in results if not item["cached"]), 1)
        self.assertEqual(sum(1 for item in results if item["cached"]), 3)

    def test_real_flask_apscheduler_init_app_wiring(self):
        app = _build_test_app()
        app.config.from_object(SchedulerConfig())
        scheduler = APScheduler()
        scheduler.init_app(app)
        scheduler.start()
        self.addCleanup(scheduler.shutdown, wait=False)

        checker = self._make_checker()
        with patch.object(health_view, "DEFAULT_HEALTH_CHECKER", checker):
            resp = app.test_client().get("/cobbler/health")

        self.assertEqual(resp.status_code, 200)
        sched_check = resp.get_json()["data"]["checks"]["scheduler"]
        self.assertEqual(sched_check["status"], "ok")
        self.assertTrue(sched_check["running"])
        self.assertEqual(sched_check["job_id"], HealthCons.SCHEDULER_JOB_ID)
        self.assertTrue(sched_check["job_present"])
        self.assertIsNotNone(sched_check["next_run_time"])


if __name__ == "__main__":
    unittest.main()
