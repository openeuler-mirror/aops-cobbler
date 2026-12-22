"""安装轮次与收尾：事务保存结果，串行处理同一主机的外部清理。"""

from contextlib import contextmanager
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import text

from cobbled.conf import configuration
from cobbled.conf.constant import HostCons, InstallCons
from cobbled.database.table import InstallationCleanup, InstallationEvent, RawHost
from cobbled.install_manager.configuration import (
    CobblerInstallationConfiguration,
    InstallationConfigurationError,
)
from cobbled.install_manager.progress import (
    FAILURE_MESSAGES, StageEvent, sample_install_log_baseline, upsert_installation_event,
)
from cobbled.log.log import LOGGER


_UNSET = object()
HOST_IP_LOCK_TIMEOUT = 10


class InstallationConflict(ValueError):
    """当前主机或安装轮次不允许执行该操作。"""


class InstallationLifecycle:
    def __init__(self, session, clock=None):
        self.session = session
        # MySQL DATETIME 使用秒精度，避免提交时四舍五入使新任务暂时落在未来。
        self.clock = clock or (lambda: datetime.now().replace(microsecond=0))

    def _host(self, host_id):
        # 所有写入按主机、清理记录的顺序加锁，避免完成通知和清理交叉死锁。
        return (self.session.query(RawHost).filter_by(host_id=host_id)
                .populate_existing().with_for_update().one_or_none())

    def _cleanup(self, host_id):
        return (self.session.query(InstallationCleanup).filter_by(host_id=host_id)
                .populate_existing().with_for_update().one_or_none())

    def record(self, host_id, round_id, stage, status="done", message=""):
        event = StageEvent(stage, status, self.clock(), message)
        upsert_installation_event(self.session, host_id, round_id, event)

    def begin(self, host_id, *, check_bmc_connection=None):
        """在产生该主机的远端副作用前，持久化并独占一个安装轮次。"""
        try:
            host = self._host(host_id)
            if host is None:
                raise InstallationConflict("主机不存在")
            task = self._cleanup(host_id)
            if task is not None and task.state != "done":
                raise InstallationConflict("上次安装配置尚未清理完成")
            if host.status == 3:
                raise InstallationConflict("主机正在安装")
            round_id = str(uuid4())
            host.installation_round = round_id
            host.installation_started_at = None
            host.installation_system = f"{host.host_name}-{host.host_id}-{round_id}"
            host.status = 3
            if task is not None:
                self.session.delete(task)
            host.installation_log_basename = f"{host.host_name}-{host.host_id}"
            host.installation_log_start_offset = None
            host.installation_log_file_id = None
            self.session.query(InstallationEvent).filter_by(host_id=host_id).delete()
            self.record(host_id, round_id, "params_validated")
            if check_bmc_connection is None:
                check_bmc_connection = configuration.host.get("CHECK_BMC_CONNECTION", 1)
            if check_bmc_connection:
                self.record(host_id, round_id, "bmc_connected")
            else:
                self.record(host_id, round_id, "bmc_connected", "skipped", "已关闭 BMC 连通性检查")
            system_name = host.installation_system
            self.session.commit()
            return round_id, system_name
        except Exception:
            self.session.rollback()
            raise

    @contextmanager
    def active(self, host_id, round_id):
        """远端准备/重启期间持有数据库锁，收尾不能同时删除该轮配置。

        不使用会过期的领取租约：旧执行者仍在操作远端时，不能让新执行者接管。
        进程退出会释放连接及锁，下一次调度即可恢复。
        """
        try:
            host = self._host(host_id)
            if host is None or host.installation_round != round_id or host.status != 3:
                raise InstallationConflict("安装轮次已结束或已被替换")
            yield host
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise

    def _host_ip_occupied(self, host_ip, host_id):
        """检查目标 host_ip 是否已被数据库中的其他主机占用。"""
        if not host_ip:
            return False
        conflict = (
            self.session.query(RawHost.host_id)
            .filter(RawHost.host_ip == host_ip, RawHost.host_id != host_id)
            .first()
        )
        return conflict is not None

    @contextmanager
    def _host_ip_lock(self, host_ip, *, fail_on_timeout=True):
        """在 MySQL 上对目标 host_ip 加会话级命名锁，串行化跨主机 IP 分配写入。"""
        if not host_ip:
            yield True
            return
        try:
            bind = self.session.get_bind()
        except Exception:
            bind = None
        if getattr(getattr(bind, "dialect", None), "name", None) != "mysql":
            yield True
            return

        engine = getattr(bind, "engine", bind)
        lock_name = f"aops_host_ip:{host_ip}"
        with engine.connect() as lock_conn:
            acquired = lock_conn.execute(
                text("SELECT GET_LOCK(:name, :timeout)"),
                {"name": lock_name, "timeout": HOST_IP_LOCK_TIMEOUT},
            ).scalar()
            if acquired != 1:
                if fail_on_timeout:
                    raise InstallationConflict("主机 IP 锁定超时，请重试")
                LOGGER.warning("Timed out acquiring MySQL lock for host_ip %s", host_ip)
                yield False
                return
            try:
                # 结束可能存在的 REPEATABLE READ 旧快照，确保复核看到已提交的并发写入。
                self.session.rollback()
                yield True
            finally:
                try:
                    lock_conn.execute(
                        text("SELECT RELEASE_LOCK(:name)"),
                        {"name": lock_name},
                    )
                except Exception:
                    LOGGER.warning("Failed to release MySQL lock for host_ip %s", host_ip)

    def prepare_start(self, host_id, round_id, host_ip, *, log_dir=None):
        # 必须在重启前提交；随后 active 再次检查状态并与收尾互斥。
        with self._host_ip_lock(host_ip):
            with self.active(host_id, round_id) as host:
                if self._host_ip_occupied(host_ip, host_id):
                    raise InstallationConflict(InstallCons.HOST_IP_OCCUPIED_TIPS)
                host.host_ip = host_ip
                if log_dir is None:
                    log_dir = configuration.host.get("OS_INSTALL_LOG_DIR")
                basename = host.installation_log_basename or f"{host.host_name}-{host.host_id}"
                offset, token = sample_install_log_baseline(log_dir, basename)
                host.installation_log_start_offset = offset
                host.installation_log_file_id = token
                host.installation_started_at = self.clock()

    def finish(self, host_id, round_id, *, succeeded, host_ip=None,
               expected_started_at=_UNSET, verify_source=False,
               restore_host_ip=_UNSET, reason=None, failed_stage=None, recorded_events=None):
        """同事务提交结果和清理任务，返回主机状态是否改变。"""
        lock_ip = (
            restore_host_ip
            if (not succeeded and restore_host_ip not in (_UNSET, None, ""))
            else None
        )
        with self._host_ip_lock(lock_ip, fail_on_timeout=False) as lock_acquired:
            try:
                host = self._host(host_id)
                if host is None or not round_id or host.installation_round != round_id:
                    raise InstallationConflict("安装轮次缺失或不匹配")
                if expected_started_at is not _UNSET and host.installation_started_at != expected_started_at:
                    raise InstallationConflict("安装启动时间已更新")
                task = self._cleanup(host_id)
                if task is not None and task.round_id != round_id:
                    raise InstallationConflict("清理任务与安装轮次不匹配")
                if verify_source and (not host_ip or host.host_ip != host_ip):
                    LOGGER.warning(
                        "Installation notification source %s does not match reserved IP %s for host %s, round %s",
                        host_ip, host.host_ip, host_id, round_id)
                previous_status = host.status
                if succeeded:
                    host.status = 1
                    if host_ip:
                        host.host_ip = host_ip
                elif host.status == 3:
                    host.status = 4
                    if restore_host_ip is not _UNSET:
                        if not restore_host_ip:
                            host.host_ip = restore_host_ip
                        elif not lock_acquired or self._host_ip_occupied(restore_host_ip, host_id):
                            LOGGER.warning(
                                "Cannot restore previous IP %s for host %s, round %s because it is occupied or lock timed out; clearing host_ip",
                                restore_host_ip, host_id, round_id)
                            host.host_ip = None
                        else:
                            host.host_ip = restore_host_ip
                if task is None:
                    self.session.add(InstallationCleanup(
                        host_id=host_id, round_id=round_id,
                        system_name=host.installation_system, state="pending",
                        failures=0, next_attempt_at=self.clock()))
                for event in recorded_events or ():
                    upsert_installation_event(self.session, host_id, round_id, event)
                status_changed = host.status != previous_status
                if succeeded:
                    self.record(host_id, round_id, "install_finished")
                elif status_changed:
                    message = FAILURE_MESSAGES.get(reason, "装机失败")
                    if failed_stage:
                        self.record(host_id, round_id, failed_stage, "failed", message)
                    self.record(host_id, round_id, "install_finished", "failed", message)
                self.session.commit()
                return status_changed
            except Exception:
                self.session.rollback()
                raise

    def notify(self, bmc_ip, round_id, host_ip, *, succeeded=True):
        if not round_id:
            raise InstallationConflict("安装轮次缺失或不匹配")
        if bmc_ip is None:
            host = self.session.query(RawHost).filter_by(installation_round=round_id).one_or_none()
        else:
            host = self.session.query(RawHost).filter_by(bmc_ip=bmc_ip).one_or_none()
        if host is None:
            raise InstallationConflict("主机不存在")
        self.finish(host.host_id, round_id, succeeded=succeeded, host_ip=host_ip,
                    verify_source=not succeeded or bmc_ip is None)

    def cancel(self, host_id, expected_round_id=None):
        """主动终止装机中主机：事务内置 status=4 并入队清理，返回主机快照。"""
        try:
            host = self._host(host_id)
            if host is None:
                raise InstallationConflict(HostCons.CHECK_HOST_EXITS_TIPS)
            task = self._cleanup(host_id)
            if host.status != 3:
                raise InstallationConflict(InstallCons.CANCEL_HOST_NOT_INSTALLING_TIPS)
            if not host.installation_round:
                raise InstallationConflict(InstallCons.CANCEL_LEGACY_ROUND_MISSING_TIPS)
            if expected_round_id and host.installation_round != expected_round_id:
                raise InstallationConflict("安装轮次缺失或不匹配")
            if task is not None and task.round_id != host.installation_round:
                raise InstallationConflict("清理任务与安装轮次不匹配")

            host.status = 4
            if task is None:
                self.session.add(InstallationCleanup(
                    host_id=host_id,
                    round_id=host.installation_round,
                    system_name=host.installation_system,
                    state="pending",
                    failures=0,
                    next_attempt_at=self.clock() + timedelta(seconds=60),
                ))
            self.record(host_id, host.installation_round, "install_finished", "failed",
                        FAILURE_MESSAGES["cancel"])
            snapshot = {
                "host_id": host.host_id,
                "host_name": host.host_name,
                "bmc_ip": host.bmc_ip,
                "bmc_user_name": host.bmc_user_name,
                "bmc_passwd": host.bmc_passwd,
                "host_ip": host.host_ip,
                "installation_round": host.installation_round,
            }
            self.session.commit()
            return snapshot
        except Exception:
            self.session.rollback()
            raise

    @contextmanager
    def cancel_power_guard(self, host_id, round_id):
        """仅在原轮次仍处于取消待清理状态时允许下发电源命令。"""
        try:
            host = self._host(host_id)
            task = self._cleanup(host_id)
            yield (host is not None and host.installation_round == round_id and host.status == 4
                   and task is not None and task.round_id == round_id and task.state == "pending")
        finally:
            self.session.rollback()

    def clean_host(self, host_id, connect_cobbler):
        """立即尝试清理单台主机的远端 Cobbler 配置，不在远端 RPC 期间持有数据库行锁。

        拆分为三阶段：短事务读取待清理任务快照 -> 锁外执行 Cobbler 清理 ->
        短事务按既定加锁顺序复核轮次与状态并回写结果。清理期间任务仍保持
        pending，因此 begin() 仍会阻止并发重装，同时不阻塞并发 /cobbler/notify。
        """
        task = (self.session.query(InstallationCleanup)
                .filter_by(host_id=host_id).populate_existing().one_or_none())
        if task is None:
            self.session.rollback()
            return "done", None
        if task.state != "pending":
            result = (task.state, task.last_error)
            self.session.rollback()
            return result
        round_id = task.round_id
        system_name = task.system_name
        self.session.rollback()

        config_error = None
        try:
            CobblerInstallationConfiguration.clean_system(connect_cobbler, system_name)
        except InstallationConfigurationError as error:
            config_error = error

        try:
            self._host(host_id)
            task = self._cleanup(host_id)
            if task is None:
                self.session.rollback()
                return "done", None
            if task.round_id != round_id or task.state != "pending":
                result = (task.state, task.last_error)
                self.session.rollback()
                return result
            if config_error is not None:
                task.failures += 1
                delay = min(300 * (2 ** min(task.failures - 1, 3)), 1800)
                task.next_attempt_at = self.clock() + timedelta(seconds=delay)
                task.last_error = config_error.cleanup_summary
                LOGGER.warning("Installation cleanup failed for host %s, round %s (%s)",
                               host_id, task.round_id, config_error.error_type)
                result = ("pending", task.last_error)
            else:
                task.state = "done"
                self.record(host_id, task.round_id, "cleanup_completed")
                task.next_attempt_at = None
                task.last_error = None
                result = ("done", None)
            self.session.commit()
            return result
        except Exception:
            self.session.rollback()
            raise

    def clean_due(self, connect_cobbler, limit=100):
        now = self.clock()
        ids = [row[0] for row in (
            self.session.query(InstallationCleanup.host_id)
            .filter(InstallationCleanup.state == "pending",
                    InstallationCleanup.next_attempt_at <= now)
            .order_by(InstallationCleanup.next_attempt_at, InstallationCleanup.host_id)
            .limit(limit).all())]
        self.session.rollback()  # 结束候选快照；锁定后重新检查是否仍到期。
        for host_id in ids:
            self._clean_one(host_id, connect_cobbler)

    def _clean_one(self, host_id, connect_cobbler):
        try:
            self._host(host_id)
            task = self._cleanup(host_id)
            if task is None or task.state != "pending" or task.next_attempt_at > self.clock():
                self.session.rollback()
                return
            try:
                CobblerInstallationConfiguration.clean_system(connect_cobbler, task.system_name)
            except InstallationConfigurationError as error:
                task.failures += 1
                delay = min(300 * (2 ** min(task.failures - 1, 3)), 1800)
                task.next_attempt_at = self.clock() + timedelta(seconds=delay)
                # 外部异常可能包含凭据；对外只保留固定摘要及异常类型。
                task.last_error = error.cleanup_summary
                LOGGER.warning("Installation cleanup failed for host %s, round %s (%s)",
                               host_id, task.round_id, error.error_type)
            else:
                task.state = "done"
                self.record(host_id, task.round_id, "cleanup_completed")
                task.next_attempt_at = None
                task.last_error = None
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
