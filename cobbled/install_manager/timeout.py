# ******************************************************************************
# licensed under the Mulan PSL v2.
# You can use this software according to the terms and conditions of the Mulan PSL v2.
# You may obtain a copy of Mulan PSL v2 at:
#     http://license.coscl.org.cn/MulanPSL2
# THIS SOFTWARE IS PROVIDED ON AN 'AS IS' BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FIT FOR A PARTICULAR
# PURPOSE.
# See the Mulan PSL v2 for more details.
# ******************************************************************************/

import os
import stat
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional


@dataclass(frozen=True)
class InstallTimeoutPolicy:
    total_timeout_seconds: int
    enable_log_check: bool = False
    log_startup_timeout_seconds: int = 300
    log_stall_timeout_seconds: int = 120

    def __post_init__(self):
        if type(self.enable_log_check) is not bool:
            raise ValueError("enable_log_check must be a boolean")
        for field in ("total_timeout_seconds", "log_startup_timeout_seconds", "log_stall_timeout_seconds"):
            value = getattr(self, field)
            if type(value) is not int or value < 1:
                raise ValueError(f"{field} must be a positive integer")


@dataclass(frozen=True)
class LogProbeResult:
    status: str
    mtime: Optional[datetime] = None
    error_type: Optional[str] = None

    @property
    def is_directory_error(self):
        return self.status == "error" and (self.error_type or "").startswith("directory.")


@dataclass(frozen=True)
class TimeoutDecision:
    timed_out: bool
    reason: Optional[str] = None
    elapsed_seconds: float = 0.0
    idle_seconds: Optional[float] = None
    stale_log_ignored: bool = False
    probe_error: Optional[str] = None


def check_install_log_dir(log_dir: str) -> Optional[LogProbeResult]:
    if not isinstance(log_dir, (str, os.PathLike)):
        return LogProbeResult("error", error_type="directory.TypeError")
    try:
        if not stat.S_ISDIR(os.stat(log_dir).st_mode):
            return LogProbeResult("error", error_type="directory.NotADirectoryError")
        if not os.access(log_dir, os.R_OK | os.X_OK):
            return LogProbeResult("error", error_type="directory.PermissionError")
    except OSError as error:
        return LogProbeResult("error", error_type=f"directory.{type(error).__name__}")
    return None


def probe_install_log(log_dir: str, host_name: str, host_id: str) -> LogProbeResult:
    log_path = os.path.join(log_dir, f"{host_name}-{host_id}.log")
    try:
        info = os.stat(log_path, follow_symlinks=False)
    except FileNotFoundError:
        return check_install_log_dir(log_dir) or LogProbeResult("missing")
    except OSError as error:
        return LogProbeResult("error", error_type=type(error).__name__)
    if not stat.S_ISREG(info.st_mode):
        return LogProbeResult("error", error_type="NotRegularFile")
    return LogProbeResult("ok", mtime=datetime.fromtimestamp(info.st_mtime))


def evaluate_installation_timeout(
    *,
    reference_started_at: datetime,
    now: datetime,
    policy: InstallTimeoutPolicy,
    in_preparation: bool = False,
    probe_log: Optional[Callable[[], LogProbeResult]] = None,
) -> TimeoutDecision:
    elapsed = (now - reference_started_at).total_seconds()
    if elapsed > policy.total_timeout_seconds:
        return TimeoutDecision(True, "total_timeout", elapsed)
    if in_preparation or not policy.enable_log_check or elapsed < policy.log_startup_timeout_seconds:
        return TimeoutDecision(False, elapsed_seconds=elapsed)

    if probe_log is None:
        raise ValueError("probe_log is required for installation log checks")
    probe = probe_log()
    if probe.status == "error":
        return TimeoutDecision(False, elapsed_seconds=elapsed, probe_error=probe.error_type)
    if probe.status == "missing":
        return TimeoutDecision(True, "log_startup_timeout", elapsed)
    if probe.status != "ok" or probe.mtime is None:
        raise ValueError("Invalid installation log probe result")
    if probe.mtime < reference_started_at:
        return TimeoutDecision(True, "log_startup_timeout", elapsed, stale_log_ignored=True)

    idle = (now - probe.mtime).total_seconds()
    if idle > policy.log_stall_timeout_seconds:
        return TimeoutDecision(True, "log_stall_timeout", elapsed, idle)
    return TimeoutDecision(False, elapsed_seconds=elapsed, idle_seconds=idle)
