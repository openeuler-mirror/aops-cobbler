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
"""装机阶段事件、进度快照与按字节增量读取的只读日志。"""

import codecs
import os
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from cobbled.database.table import InstallationCleanup, InstallationEvent


STAGE_SPECS = (
    ("params_validated", "装机参数校验完成"),
    ("bmc_connected", "BMC 连接成功"),
    ("cobbler_system_created", "Cobbler System 创建完成"),
    ("dhcp_synced", "DHCP 同步完成"),
    ("pxe_reboot_sent", "PXE 重启指令已下发"),
    ("install_finished", "装机结果回调"),
    ("cleanup_completed", "清理装机配置"),
)
FAILURE_MESSAGES = {
    "total_timeout": "total_timeout",
    "log_startup_timeout": "log_startup_timeout",
    "log_stall_timeout": "log_stall_timeout",
    "cobbler_system_created": "Cobbler System 创建失败",
    "dhcp_synced": "DHCP 同步失败",
    "pxe_update": "PXE 配置修改失败",
    "prepare_start": "装机启动准备失败",
    "ipmi_start": "IPMI 启动失败",
    "cancel": "已取消装机",
}


@dataclass(frozen=True)
class StageEvent:
    stage: str
    status: str
    created_at: datetime
    message: str = ""


def upsert_installation_event(session, host_id, round_id, event):
    """调用方持有主机行锁并负责提交；重复通知保留首次完成时间。"""
    key = dict(host_id=host_id, round_id=round_id, stage=event.stage)
    # 使用当前读，避免 MySQL 在主机加锁前建立的旧快照漏掉并发通知。
    row = (session.query(InstallationEvent).filter_by(**key)
           .populate_existing().with_for_update().one_or_none())
    if row is None:
        row = InstallationEvent(**key)
        session.add(row)
    elif row.status == event.status:
        return
    row.status = event.status
    row.created_at = event.created_at
    row.message = event.message


@contextmanager
def _open_log(log_dir, basename):
    if not log_dir or not basename or "/" in basename or "\x00" in basename:
        raise OSError("Invalid log path")
    try:
        directory = os.open(log_dir, os.O_RDONLY | os.O_DIRECTORY)
    except FileNotFoundError as error:
        raise OSError("Missing log directory") from error
    try:
        fd = os.open(f"{basename}.log", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=directory)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise OSError("Invalid log file")
            yield fd, info, f"{info.st_dev}:{info.st_ino}"
        finally:
            os.close(fd)
    finally:
        os.close(directory)


def sample_install_log_baseline(log_dir, log_basename):
    try:
        with _open_log(log_dir, log_basename) as (_, info, token):
            return info.st_size, token
    except (OSError, ValueError, TypeError):
        return 0, None


def _timestamp(value):
    return value.strftime("%Y-%m-%d %H:%M:%S") if value else None


def _read_chunk(fd, size, baseline, start, limit):
    if start > baseline and start > 0:
        for byte in os.pread(fd, min(3, size - start), start):
            if not 0x80 <= byte <= 0xBF:
                break
            start += 1
    chunk = os.pread(fd, min(limit, size - start), start)
    if start + len(chunk) < size and b"\n" in chunk:
        chunk = chunk[:chunk.rindex(b"\n") + 1]
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    content = decoder.decode(chunk, final=False)
    pending = len(decoder.getstate()[0])
    end = start + len(chunk)
    return dict(content=content, offset=start, next_offset=end - pending, has_more=end < size)


def _inspect_log(host, log_dir, enabled, *, limit=None, offset=None,
                 expected_round_id=None, expected_file_token=None):
    mismatch = expected_round_id is not None and expected_round_id != host.installation_round
    data = dict(installation_round=host.installation_round, round_mismatch=mismatch,
                log_view_enabled=enabled, log_state="disabled" if not enabled else "not_started",
                file_token=None, content="", offset=0, next_offset=0, file_size=0,
                has_more=False, truncated=False, last_modified=None, error_message="")
    if not enabled or mismatch or not host.installation_round or host.installation_started_at is None:
        return data
    basename = host.installation_log_basename or f"{host.host_name}-{host.host_id}"
    try:
        with _open_log(log_dir, basename) as (fd, info, token):
            size = info.st_size
            baseline = host.installation_log_start_offset or 0
            if size < baseline or (host.installation_log_file_id and host.installation_log_file_id != token):
                baseline = 0
            modified = datetime.fromtimestamp(info.st_mtime)
            truncated = bool(expected_file_token and expected_file_token != token) or (
                offset is not None and offset > size)
            data.update(file_token=token, file_size=size, last_modified=_timestamp(modified),
                        truncated=truncated, offset=baseline, next_offset=baseline)
            if host.status == 3 and modified < host.installation_started_at:
                data["log_state"] = "stale"
            elif size <= baseline:
                data["log_state"] = "waiting"
            else:
                data["log_state"] = "active"
                if limit is not None:
                    start = max(baseline, size - limit if offset is None or truncated else offset)
                    data.update(_read_chunk(fd, size, baseline, start, limit))
    except FileNotFoundError:
        data["log_state"] = "waiting"
    except (OSError, ValueError, OverflowError):
        data.update(log_state="error", error_message="无法读取装机日志")
    return data


def probe_install_log_meta(host, log_dir, enabled):
    data = _inspect_log(host, log_dir, enabled)
    return dict(state=data["log_state"], last_modified=data["last_modified"], file_size=data["file_size"])


def read_install_log_chunk(host, log_dir, enabled, *, offset=None, limit=65536,
                           expected_round_id=None, expected_file_token=None):
    if type(limit) is not int or not 4 <= limit <= 262144:
        raise ValueError("limit 必须是 4 到 262144 之间的整数")
    if offset is not None and (type(offset) is not int or offset < 0):
        raise ValueError("offset 必须是非负整数")
    if expected_round_id is not None:
        if not isinstance(expected_round_id, str) or str(UUID(expected_round_id)) != expected_round_id:
            raise ValueError("expected_round_id 格式错误")
    if expected_file_token is not None and (
            not isinstance(expected_file_token, str) or not re.fullmatch(r"[0-9]+:[0-9]+", expected_file_token)):
        raise ValueError("expected_file_token 格式错误")
    return _inspect_log(host, log_dir, enabled, limit=limit, offset=offset,
                        expected_round_id=expected_round_id, expected_file_token=expected_file_token)


def build_install_progress(session, host, log_dir, enabled):
    key = dict(host_id=host.host_id, round_id=host.installation_round)
    events = {}
    task = None
    if host.installation_round:
        events = {e.stage: e for e in session.query(InstallationEvent).filter_by(**key)}
        task = session.query(InstallationCleanup).filter_by(**key).one_or_none()
    cleanup = dict(state="none", failures=0, next_attempt_at=None, last_error=None)
    if task:
        cleanup.update(state=task.state, failures=task.failures,
                       next_attempt_at=_timestamp(task.next_attempt_at), last_error=task.last_error)
    stages = []
    hint = ""
    specs = STAGE_SPECS if host.installation_round else ()
    for stage, label in specs:
        event = events.get(stage)
        state = event.status if event else "pending"
        message = (event.message or "") if event else ""
        if stage == "cleanup_completed":
            if task:
                state = "done" if task.state == "done" else "active"
                if state == "active" and task.failures > 0 and not message:
                    message = f"清理失败 {task.failures} 次，等待重试"
        elif not event and host.status == 3 and not hint:
            state = "active"
            if stage == "install_finished":
                label = "等待完成回调"
        if state == "active":
            hint = label
        stages.append(dict(stage=stage, label=label, state=state,
                           timestamp=_timestamp(event.created_at) if event else None,
                           message=message))
    started = host.installation_started_at if host.installation_round else None
    finished = events.get("install_finished")
    elapsed = None
    if started and (finished or host.status == 3):
        end = finished.created_at if finished else datetime.now()
        elapsed = max(0, int((end - started).total_seconds()))
    return dict(host_id=host.host_id, host_name=host.host_name, status=host.status,
                installation_round=host.installation_round, installation_started_at=_timestamp(started),
                elapsed_seconds=elapsed, log_view_enabled=enabled, current_phase_hint=hint,
                stages=stages, cleanup=cleanup, log_meta=probe_install_log_meta(host, log_dir, enabled))
