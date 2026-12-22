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
"""安装进度事务、只读日志边界与查询接口。"""

import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from flask import Flask
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from cobbled.database.host import HostProxy
from cobbled.database.table import Base, InstallationCleanup, InstallationEvent, RawHost
from cobbled.install_manager import progress, view
from cobbled.install_manager.lifecycle import InstallationLifecycle
from cobbled.tests.install_manager import test_auto_install_boot_order as boot


class TestWorkflowEvents(unittest.TestCase):
    def setUp(self):
        self.case = boot.TestAutoInstallBootOrder()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()

    def events(self):
        return {row.stage: row for row in self.case.db.query(InstallationEvent)}

    def test_dhcp_rollback_retains_system_and_safe_failure(self):
        self.case.remote.sync_dhcp.side_effect = RuntimeError("password=secret")
        self.case.install()
        events = self.events()
        self.assertEqual(events["cobbler_system_created"].status, "done")
        self.assertEqual(events["dhcp_synced"].status, "failed")
        self.assertEqual(events["dhcp_synced"].message, "DHCP 同步失败")
        self.assertEqual(events["install_finished"].status, "failed")
        self.assertFalse(any("secret" in e.message for e in events.values()))
        self.assertEqual(self.case.db.query(InstallationCleanup).one().state, "pending")
        self.assertEqual(self.case.db.query(RawHost).filter_by(host_id="1").one().status, 4)

    def test_start_failures(self):
        for failure, message in (("pxe_update", "PXE 配置修改失败"), ("persist", "装机启动准备失败"),
                                 ("ipmi_exception", "IPMI 启动失败"), ("power reset", "IPMI 启动失败")):
            with self.subTest(failure=failure):
                self.case.failure = failure
                self.case.install()
                events = self.events()
                for stage in ("pxe_reboot_sent", "install_finished"):
                    self.assertEqual(events[stage].status, "failed")
                    self.assertEqual(events[stage].message, message)

    def test_successful_start_and_preflight_failure(self):
        with patch.dict(view.configuration.host, CHECK_BMC_CONNECTION=1):
            self.case.install()
        host = self.case.db.query(RawHost).filter_by(host_id="1").one()
        data = progress.build_install_progress(self.case.db, host, None, False)
        self.assertEqual([s["state"] for s in data["stages"]], ["done"] * 5 + ["active", "pending"])
        self.assertEqual(data["current_phase_hint"], "等待完成回调")
        ids = [event.id for event in self.events().values()]
        self.case.bmc_check.return_value = "failed"
        with patch.dict(view.configuration.host, CHECK_BMC_CONNECTION=1):
            self.case.install()
        self.assertEqual(ids, [event.id for event in self.events().values()])


class TestProgress(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine)()
        self.addCleanup(self.db.close)
        self.host_id = str(uuid4())
        self.host = RawHost(host_id=self.host_id, host_name="node", host_mac="00:11:22:33:44:55",
                            bmc_ip="192.0.2.1", bmc_user_name="test", bmc_passwd="secret")
        self.db.add(self.host)
        self.db.commit()
        self.now = datetime.now().replace(microsecond=0) - timedelta(minutes=1)
        self.lifecycle = InstallationLifecycle(self.db, lambda: self.now)
        self.path = self.root / f"node-{self.host_id}.log"

    def begin(self):
        self.round, _ = self.lifecycle.begin(self.host_id, check_bmc_connection=0)

    def start(self):
        self.begin()
        self.lifecycle.prepare_start(self.host_id, self.round, "192.0.2.2", log_dir=self.root)

    def read(self, **kwargs):
        return progress.read_install_log_chunk(self.host, self.root, True, **kwargs)

    def snapshot(self, enabled=True):
        return progress.build_install_progress(self.db, self.host, self.root, enabled)

    def test_no_round_preparing_and_failed_do_not_open_log(self):
        self.path.write_bytes(b"old")
        with patch.object(os, "open") as opened:
            self.assertEqual(self.snapshot()["stages"], [])
            self.assertIsNone(self.snapshot()["elapsed_seconds"])
            self.assertEqual(self.read()["log_state"], "not_started")
            self.begin()
            self.assertEqual(self.snapshot()["stages"][1]["state"], "skipped")
            self.assertEqual(self.snapshot()["stages"][1]["message"], "已关闭 BMC 连通性检查")
            for status in (3, 4):
                if status == 4:
                    self.lifecycle.finish(self.host_id, self.round, succeeded=False)
                self.assertEqual(self.snapshot()["log_meta"]["state"], "not_started")
                self.assertEqual(self.read()["log_state"], "not_started")
                self.assertEqual(self.read()["content"], "")
            opened.assert_not_called()

    def test_baseline_rename_rotation_and_truncation(self):
        self.path.write_bytes(b"previous")
        self.start()
        self.assertEqual(self.read()["log_state"], "waiting")
        self.path.write_bytes(b"previousnew")
        self.host.host_name = "renamed"
        self.host.status = 1
        for offset in (None, 0, 5, 999999999999999999999):
            data = self.read(offset=offset)
            self.assertEqual((data["offset"], data["content"]), (8, "new"))
        self.path.rename(self.root / "old")
        self.path.write_bytes(b"replacement-longer")
        rotated = self.read(offset=data["next_offset"], expected_file_token=data["file_token"])
        self.assertTrue(rotated["truncated"])
        self.assertEqual(rotated["content"], "replacement-longer")
        self.path.unlink()
        (self.root / "old").rename(self.path)
        self.path.write_bytes(b"abc")
        truncated = self.read(offset=11, expected_file_token=data["file_token"])
        self.assertTrue(truncated["truncated"])
        self.assertEqual(truncated["content"], "abc")

    def test_legacy_stale_and_missing(self):
        self.start()
        self.assertEqual(self.read()["log_state"], "waiting")
        self.host.installation_log_basename = self.host.installation_log_start_offset = None
        self.path.write_bytes(b"legacy")
        os.utime(self.path, (1, 1))
        self.assertEqual(self.read()["log_state"], "stale")
        self.assertEqual(self.read()["content"], "")
        self.host.status = 4
        self.assertEqual(self.read()["content"], "legacy")

    def test_unsafe_targets(self):
        self.start()
        for kind in ("fifo", "symlink", "directory"):
            with self.subTest(kind=kind):
                if kind == "fifo":
                    os.mkfifo(self.path)
                elif kind == "symlink":
                    self.path.symlink_to(__file__)
                else:
                    self.path.mkdir()
                self.assertEqual(self.read()["log_state"], "error")
                self.assertEqual(self.snapshot()["log_meta"]["state"], "error")
                self.assertEqual(progress.sample_install_log_baseline(self.root, self.path.stem), (0, None))
                if kind != "directory":
                    self.path.unlink()
        self.host.installation_log_basename = "../outside"
        self.assertEqual(self.read()["log_state"], "error")

    def test_utf8_every_split_and_tail_alignment(self):
        self.start()
        for char in "é中😀":
            raw = char.encode()
            for split in range(1, len(raw)):
                with self.subTest(char=char, split=split):
                    prefix = b"x" * (4 - split)
                    self.path.write_bytes(prefix + raw[:split])
                    data = self.read(limit=4)
                    self.assertEqual(data["content"], prefix.decode())
                    self.assertEqual(data["next_offset"], len(prefix))
                    self.assertFalse(data["has_more"])
                    self.path.write_bytes(prefix + raw + b"z")
                    data = self.read(limit=4, offset=0)
                    self.assertTrue(data["has_more"])
                    self.assertEqual(data["next_offset"], len(prefix))
                    self.assertEqual(self.read(offset=data["next_offset"])["content"], char + "z")
                    self.path.write_bytes(raw + b"x" * (4 - len(raw) + split))
                    self.assertEqual(self.read(limit=4)["offset"], len(raw))

    def test_long_line_and_newline_boundary(self):
        self.start()
        text = "a\nbc" + "长行😀" * 30
        self.path.write_bytes(text.encode())
        data = self.read(offset=0, limit=4)
        self.assertEqual(data["content"], "a\n")
        result = data["content"]
        while data["has_more"]:
            offset = data["next_offset"]
            data = self.read(offset=offset, limit=4)
            self.assertGreater(data["next_offset"], offset)
            result += data["content"]
        self.assertEqual(result, text)
        self.assertEqual(data["next_offset"], len(text.encode()))

    def test_disabled_cleanup_retry_and_new_round(self):
        self.start()
        self.lifecycle.cancel(self.host_id)
        remote = Mock()
        remote.sync_dhcp.side_effect = [RuntimeError("secret"), True]
        with patch.object(os, "open") as opened:
            self.lifecycle.clean_host(self.host_id, lambda: (remote, "token"))
            data = self.snapshot(False)
            self.assertEqual(data["cleanup"]["failures"], 1)
            self.assertEqual(data["stages"][-1]["state"], "active")
            self.assertEqual(data["log_meta"]["state"], "disabled")
            self.assertEqual(progress.read_install_log_chunk(self.host, self.root, False)["log_state"], "disabled")
            self.now += timedelta(minutes=10)
            self.lifecycle.clean_due(lambda: (remote, "token"))
            self.assertEqual(self.snapshot(False)["stages"][-1]["state"], "done")
            old = self.round
            self.begin()
            self.assertIsNone(self.host.installation_log_start_offset)
            self.assertIsNone(self.host.installation_log_file_id)
            self.assertEqual(self.db.query(InstallationEvent).filter_by(round_id=old).count(), 0)
            opened.assert_not_called()

    def test_duplicate_and_late_success_then_delete(self):
        self.start()
        self.lifecycle.cancel(self.host_id)
        self.assertEqual(self.snapshot()["stages"][-2]["message"], "已取消装机")
        for seconds in (10, 20):
            self.now += timedelta(seconds=seconds)
            self.lifecycle.notify(None, self.round, "192.0.2.2")
            self.assertEqual(self.snapshot()["elapsed_seconds"], 10)
            self.assertEqual(self.snapshot()["stages"][-2]["state"], "done")
            self.assertEqual(self.db.query(InstallationEvent).filter_by(stage="install_finished").count(), 1)
        self.lifecycle.clean_host(self.host_id, lambda: (Mock(), "token"))
        self.assertEqual(self.snapshot()["stages"][-1]["state"], "done")
        proxy = HostProxy.__new__(HostProxy)
        proxy.session = self.db
        self.assertTrue(proxy.delete_host([self.host_id]))
        self.assertEqual(self.db.query(InstallationEvent).count(), 0)

    def test_timeout_reasons(self):
        for reason in ("total_timeout", "log_startup_timeout", "log_stall_timeout"):
            self.start()
            self.lifecycle.finish(self.host_id, self.round, succeeded=False, reason=reason)
            self.assertEqual(self.snapshot()["stages"][-2]["message"], reason)
            self.lifecycle.clean_host(self.host_id, lambda: (Mock(), "token"))

    def test_api_validation_and_round_mismatch(self):
        self.start()
        app = Flask(__name__)
        client = app.test_client()
        app.add_url_rule("/log", view_func=view.QueryInstallLog.as_view("log"))
        app.add_url_rule("/progress", view_func=view.QueryInstallProgress.as_view("progress"))
        payload = {"host_id": self.host_id.upper()}
        with patch.object(view, "HostProxy") as proxy, patch.dict(
                view.configuration.host, ENABLE_INSTALL_LOG_VIEW=True, OS_INSTALL_LOG_DIR=self.root):
            proxy.return_value.__enter__.return_value.session = self.db
            self.assertEqual(client.post("/progress", json=payload).json["data"]["host_id"], self.host_id)
            for key, values in {"limit": [3, True, 262145, 4.5, None], "offset": [-1, True, "0"],
                                "expected_round_id": ["bad"], "expected_file_token": ["bad"],
                                "host_id": ["bad"], "filename": ["other"]}.items():
                for value in values:
                    self.assertEqual(client.post("/log", json={**payload, key: value}).status_code, 400)
            with patch.object(os, "open") as opened:
                data = client.post("/log", json=dict(payload, expected_round_id=str(uuid4()))).json["data"]
                self.assertTrue(data["round_mismatch"])
                self.assertEqual(data["installation_round"], self.round)
                self.assertEqual(data["content"], "")
                opened.assert_not_called()
