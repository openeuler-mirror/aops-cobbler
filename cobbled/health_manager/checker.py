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
"""Read-only runtime environment and dependency health checker."""

import copy
import os
import shutil
import threading
import time
from datetime import datetime, timezone

from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from cobbled.conf import configuration
from cobbled.conf.constant import HealthCons
from cobbled.log.log import LOGGER
from cobbled.power_manager.ipmi import parse_bmc_power_mode
from cobbled.server.remote import RemoteServer


def _aggregate_status(statuses) -> str:
    """Aggregate child statuses into ok, degraded, or unhealthy."""
    status_set = set(statuses)
    if "unhealthy" in status_set:
        return "unhealthy"
    if "degraded" in status_set:
        return "degraded"
    return "ok"


def _utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 Z format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_bool_flag(raw_value, default: bool = True) -> bool:
    """Parse boolean-like configuration values without raising on strings."""
    if raw_value is None:
        return default
    if isinstance(raw_value, (int, str)) and str(raw_value).strip().lstrip("-").isdigit():
        return bool(int(raw_value))
    return bool(raw_value)


def _check_single_directory(path, required: bool) -> dict:
    """Perform read-only metadata checks on a directory without leaking its path."""
    fail_status = "unhealthy" if required else "degraded"
    if not isinstance(path, str) or not path.strip():
        return {"status": fail_status, "required": required, "reason": "directory_not_configured"}
    if not os.path.exists(path):
        return {"status": fail_status, "required": required, "reason": "directory_missing"}
    if not os.path.isdir(path):
        return {"status": fail_status, "required": required, "reason": "not_a_directory"}
    if not os.access(path, os.R_OK | os.W_OK | os.X_OK):
        return {"status": fail_status, "required": required, "reason": "directory_not_writable"}
    if hasattr(os, "statvfs") and hasattr(os, "ST_RDONLY"):
        try:
            if os.statvfs(path).f_flag & os.ST_RDONLY:
                return {"status": fail_status, "required": required, "reason": "filesystem_read_only"}
        except OSError as err:
            LOGGER.warning("Health check statvfs failed: %s", type(err).__name__)
            return {"status": fail_status, "required": required, "reason": "directory_stat_failed"}
    return {"status": "ok", "required": required}


class HealthChecker:
    """Collect read-only liveness and dependency readiness checks."""

    def __init__(
        self,
        *,
        config=None,
        engine_provider=None,
        cobbler_factory=None,
        which_func=None,
        cobbler_timeout: int = HealthCons.COBBLER_TIMEOUT,
        mysql_timeout: int = HealthCons.MYSQL_TIMEOUT,
        cache_ttl: float = HealthCons.CACHE_TTL_SECONDS,
        wait_timeout: float = HealthCons.WAIT_TIMEOUT_SECONDS,
        monotonic_func=None,
    ):
        self._config = config
        self._engine_provider = engine_provider
        self._cobbler_factory = cobbler_factory
        self._which = which_func or shutil.which
        self._cobbler_timeout = cobbler_timeout
        self._mysql_timeout = mysql_timeout
        self._cache_ttl = cache_ttl
        self._wait_timeout = wait_timeout
        self._monotonic = monotonic_func or time.monotonic

        self._lock = threading.Lock()
        self._cache_result = None
        self._cache_expires_at = 0.0
        self._inflight_event = None
        self._probe_engine = None
        self._probe_engine_source = None

    def clear_cache(self):
        """Clear cached full check results."""
        with self._lock:
            self._cache_result = None
            self._cache_expires_at = 0.0

    def _get_config(self):
        return self._config if self._config is not None else configuration

    def _get_engine(self):
        if self._engine_provider is not None:
            return self._engine_provider()
        import cobbled.database as database_module

        base_engine = database_module.ENGINE
        if base_engine is None:
            return None

        url = getattr(base_engine, "url", None)
        if url is None or not hasattr(url, "get_backend_name") or url.get_backend_name() != "mysql":
            return base_engine

        with self._lock:
            if self._probe_engine is not None and self._probe_engine_source is base_engine:
                return self._probe_engine

            old_engine = self._probe_engine
            pool_recycle = (getattr(self._get_config(), "mysql", None) or {}).get("POOL_RECYCLE", 7200)
            connect_args = {"connect_timeout": self._mysql_timeout}
            if hasattr(url, "get_driver_name") and url.get_driver_name() == "pymysql":
                connect_args.update({
                    "read_timeout": self._mysql_timeout,
                    "write_timeout": self._mysql_timeout,
                })
            probe_engine = create_engine(
                url,
                pool_size=1,
                max_overflow=0,
                pool_timeout=self._mysql_timeout,
                pool_recycle=pool_recycle,
                pool_pre_ping=True,
                connect_args=connect_args,
            )
            self._probe_engine = probe_engine
            self._probe_engine_source = base_engine

        if old_engine is not None:
            old_engine.dispose()
        return probe_engine

    def _connect_cobbler(self):
        if self._cobbler_factory is not None:
            return self._cobbler_factory()
        return RemoteServer(timeout=self._cobbler_timeout).get_remote_server()

    def _power_mode(self):
        host = getattr(self._get_config(), "host", None) or {}
        mode, valid = parse_bmc_power_mode(host.get("BMC_POWER_MODE", "control"))
        if not valid:
            LOGGER.error("Invalid bmc_power_mode configuration")
        return mode

    def check_live(self) -> dict:
        """Return lightweight process liveness status without external I/O."""
        return {
            "status": "ok",
            "mode": "live",
            "bmc_power_mode": self._power_mode(),
            "timestamp": _utc_now_iso(),
            "cached": False,
            "checks": {},
        }

    def check_full(self, scheduler=None, refresh: bool = False) -> dict:
        """Run full dependency checks with TTL caching and singleflight coalescing."""
        if self._cache_ttl <= 0:
            result = self._run_full_checks(scheduler)
            result["cached"] = False
            return result

        skip_cache = refresh
        while True:
            event_to_wait = None
            with self._lock:
                now = self._monotonic()
                if not skip_cache and self._cache_result is not None and now < self._cache_expires_at:
                    cached_copy = copy.deepcopy(self._cache_result)
                    cached_copy["cached"] = True
                    return cached_copy
                if self._inflight_event is not None:
                    event_to_wait = self._inflight_event
                else:
                    owner_event = threading.Event()
                    self._inflight_event = owner_event
                    break
            # Coalesce concurrent requests onto the active probe to avoid thundering herds.
            if not event_to_wait.wait(timeout=self._wait_timeout):
                with self._lock:
                    if self._cache_result is not None and self._monotonic() < self._cache_expires_at:
                        cached_copy = copy.deepcopy(self._cache_result)
                        cached_copy["cached"] = True
                        return cached_copy
                LOGGER.warning("Health check timed out waiting for in-flight probe")
                return {
                    "status": "degraded",
                    "mode": "full",
                    "bmc_power_mode": self._power_mode(),
                    "timestamp": _utc_now_iso(),
                    "cached": False,
                    "reason": "health_check_timeout",
                    "checks": {},
                }
            skip_cache = False

        try:
            result = self._run_full_checks(scheduler)
            now = self._monotonic()
            with self._lock:
                self._cache_result = copy.deepcopy(result)
                self._cache_expires_at = now + self._cache_ttl
            result["cached"] = False
            return result
        finally:
            with self._lock:
                if self._inflight_event is owner_event:
                    self._inflight_event = None
            owner_event.set()

    def _run_full_checks(self, scheduler=None) -> dict:
        checks = {
            "mysql": self.check_mysql(),
            "cobbler": self.check_cobbler(),
            "directories": self.check_directories(),
            "tools": self.check_tools(),
            "scheduler": self.check_scheduler(scheduler),
        }
        overall_status = _aggregate_status(item["status"] for item in checks.values())
        return {
            "status": overall_status,
            "mode": "full",
            "bmc_power_mode": self._power_mode(),
            "timestamp": _utc_now_iso(),
            "checks": checks,
        }

    def check_mysql(self) -> dict:
        """Verify MySQL connectivity and required table accessibility."""
        start = self._monotonic()
        engine = self._get_engine()
        if engine is None:
            return {
                "status": "unhealthy",
                "required": True,
                "latency_ms": int((self._monotonic() - start) * 1000),
                "reason": "engine_not_initialized",
            }

        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1")).scalar()
                tables = {}
                for table_name in HealthCons.REQUIRED_TABLES:
                    try:
                        conn.execute(text(f"SELECT 1 FROM {table_name} LIMIT 0"))
                        tables[table_name] = True
                    except SQLAlchemyError as table_err:
                        LOGGER.warning(
                            "Health check mysql table check failed for %s: %s",
                            table_name,
                            type(table_err).__name__,
                        )
                        try:
                            conn.rollback()
                        except SQLAlchemyError:
                            pass
                        tables[table_name] = False
        except Exception as err:
            LOGGER.warning("Health check mysql connectivity failed: %s", type(err).__name__)
            return {
                "status": "unhealthy",
                "required": True,
                "latency_ms": int((self._monotonic() - start) * 1000),
                "reason": "mysql_connection_failed",
            }

        latency_ms = int((self._monotonic() - start) * 1000)
        if not all(tables.values()):
            return {
                "status": "unhealthy",
                "required": True,
                "latency_ms": latency_ms,
                "tables": tables,
                "reason": "missing_or_inaccessible_tables",
            }

        return {
            "status": "ok",
            "required": True,
            "latency_ms": latency_ms,
            "tables": tables,
        }

    def check_cobbler(self) -> dict:
        """Verify Cobbler XML-RPC connectivity and configured credentials."""
        start = self._monotonic()
        try:
            self._connect_cobbler()
        except ValueError:
            LOGGER.warning("Health check cobbler configuration invalid")
            return {
                "status": "unhealthy",
                "required": True,
                "latency_ms": int((self._monotonic() - start) * 1000),
                "reason": "cobbler_config_invalid",
            }
        except Exception as err:
            LOGGER.warning("Health check cobbler failed: %s", type(err).__name__)
            return {
                "status": "unhealthy",
                "required": True,
                "latency_ms": int((self._monotonic() - start) * 1000),
                "reason": "cobbler_unreachable_or_auth_failed",
            }

        return {
            "status": "ok",
            "required": True,
            "latency_ms": int((self._monotonic() - start) * 1000),
        }

    def check_directories(self) -> dict:
        """Verify configured ISO, KS, script, and install log directories."""
        config = self._get_config()
        http_dir = (getattr(config, "ks", None) or {}).get("HTTP_DIR")
        ks_dir = os.path.join(http_dir, "ks") if isinstance(http_dir, str) and http_dir.strip() else ""

        targets = (
            ("iso", (getattr(config, "iso", None) or {}).get("UPLOAD_DIR"), True),
            ("ks", ks_dir, True),
            ("script", (getattr(config, "script", None) or {}).get("SCRIPT_DIR"), True),
            ("install_log", (getattr(config, "host", None) or {}).get("OS_INSTALL_LOG_DIR"), False),
        )
        items = {name: _check_single_directory(path, required) for name, path, required in targets}
        return {
            "status": _aggregate_status(item["status"] for item in items.values()),
            "items": items,
        }

    def check_tools(self) -> dict:
        """Verify availability of external CLI dependencies on PATH."""
        config = self._get_config()
        raw_bmc = (getattr(config, "host", None) or {}).get("CHECK_BMC_CONNECTION", 1)
        bmc_required = _parse_bool_flag(raw_bmc, default=True)

        targets = (
            ("ipmitool", bmc_required),
            ("ksvalidator", False),
            ("bash", False),
        )
        items = {}
        for tool_name, required in targets:
            available = self._which(tool_name) is not None
            if available:
                items[tool_name] = {
                    "status": "ok",
                    "required": required,
                    "available": True,
                }
            else:
                items[tool_name] = {
                    "status": "unhealthy" if required else "degraded",
                    "required": required,
                    "available": False,
                    "reason": "tool_not_found",
                }
        return {
            "status": _aggregate_status(item["status"] for item in items.values()),
            "items": items,
        }

    def check_scheduler(self, scheduler=None) -> dict:
        """Verify APScheduler runtime state and periodic host check job."""
        job_id = HealthCons.SCHEDULER_JOB_ID
        if scheduler is None:
            return {
                "status": "unhealthy",
                "required": True,
                "running": False,
                "job_id": job_id,
                "job_present": False,
                "next_run_time": None,
                "reason": "scheduler_not_initialized",
            }

        running = bool(getattr(scheduler, "running", False))
        try:
            job = scheduler.get_job(job_id)
        except Exception as err:
            LOGGER.warning("Health check scheduler job lookup failed: %s", type(err).__name__)
            job = None

        job_present = job is not None
        next_run = getattr(job, "next_run_time", None) if job_present else None
        next_run_str = next_run.isoformat() if next_run is not None else None

        if not running:
            reason = "scheduler_not_running"
        elif not job_present:
            reason = "scheduler_job_missing"
        elif next_run is None:
            reason = "scheduler_job_paused"
        else:
            reason = None

        result = {
            "status": "ok" if reason is None else "unhealthy",
            "required": True,
            "running": running,
            "job_id": job_id,
            "job_present": job_present,
            "next_run_time": next_run_str,
        }
        if reason is not None:
            result["reason"] = reason
        return result
