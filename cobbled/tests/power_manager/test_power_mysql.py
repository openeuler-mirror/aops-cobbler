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
"""在独立 MySQL 8 测试库中验证电源控制与装机、编辑的锁交错。"""

import os
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from cobbled.database.host import HostProxy
from cobbled.database.table import Base, InstallationCleanup, RawHost
from cobbled.install_manager.lifecycle import InstallationLifecycle
from cobbled.power_manager.ipmi import IpmiControlOutcome, IpmiQueryOutcome
from cobbled.power_manager.service import PowerService


@unittest.skipUnless(os.environ.get("AOPS_TEST_MYSQL_URL"), "需要独立 MySQL 测试实例")
class TestPowerMySQL(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database = "aops_power_test_" + uuid4().hex
        url = make_url(os.environ["AOPS_TEST_MYSQL_URL"])
        admin = create_engine(url.set(database=None), isolation_level="AUTOCOMMIT")
        cls.addClassCleanup(admin.dispose)
        with admin.connect() as conn:
            conn.exec_driver_sql(f"CREATE DATABASE `{database}` CHARACTER SET utf8mb4")

        def drop_database():
            with admin.connect() as conn:
                conn.exec_driver_sql(f"DROP DATABASE `{database}`")

        cls.addClassCleanup(drop_database)
        engine = create_engine(url.set(database=database))
        cls.addClassCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        cls.sessions = sessionmaker(bind=engine)

    def setUp(self):
        self.session = self.sessions()
        self.addCleanup(self.session.close)
        self.session.query(InstallationCleanup).delete()
        self.session.query(RawHost).delete()
        self.session.add(RawHost(host_id="test", host_name="test", bmc_ip="192.0.2.1",
                                 bmc_user_name="user", bmc_passwd="password",
                                 host_mac="aa:bb:cc:dd:ee:ff", status=0))
        self.session.commit()
        self.ipmi = Mock()
        self.ipmi.query_status.return_value = IpmiQueryOutcome(True, "on", "passed")
        self.ipmi.control.return_value = IpmiControlOutcome("accepted")
        self.service = PowerService(self.store, self.ipmi)

    @contextmanager
    def store(self):
        with self.sessions() as session:
            yield SimpleNamespace(session=session)

    def control(self):
        return self.service.control_power(["test"], "power_reset")[0]

    def assert_busy(self):
        item = self.control()
        self.assertEqual((item["result"], item["reason_code"]), ("skipped", "BUSY"))

    def test_nowait_on_either_row(self):
        self.session.add(InstallationCleanup(host_id="test", round_id="round", system_name="test", state="done"))
        self.session.commit()
        for model in (RawHost, InstallationCleanup):
            self.session.query(model).filter_by(host_id="test").with_for_update().one()
            with self.sessions() as other, self.assertRaises(OperationalError) as caught:
                other.query(model).filter_by(host_id="test").with_for_update(nowait=True).one()
            self.assertEqual(caught.exception.orig.args[0], 3572)
            self.assert_busy()
            self.session.rollback()
        self.ipmi.query_status.assert_not_called()
        self.assertEqual(self.control()["result"], "accepted")

    def test_lifecycle_and_update_interleaving(self):
        # 每次提交前主连接仍持有写锁，第二连接必须立即返回 BUSY。
        conflicts = []

        @event.listens_for(self.session, "before_commit")
        def before_commit(session):
            self.assert_busy()
            conflicts.append(True)

        lifecycle = InstallationLifecycle(self.session)
        token, _ = lifecycle.begin("test")
        self.assertEqual(self.control()["reason_code"], "INSTALLING")
        lifecycle.cancel("test", token)
        with lifecycle.cancel_power_guard("test", token) as valid:
            self.assertTrue(valid)
            self.assert_busy()
        self.assertEqual(self.control()["reason_code"], "CLEANUP_PENDING")

        def connect():
            self.assertEqual(self.control()["reason_code"], "CLEANUP_PENDING")
            return Mock(), "token"

        self.assertEqual(lifecycle.clean_host("test", connect)[0], "done")
        proxy = HostProxy.__new__(HostProxy)
        proxy.session = self.session
        self.assertTrue(proxy.update_host_info({"host_id": "test", "bmc_user_name": "updated"}))
        self.assertEqual(len(conflicts), 4)
        self.ipmi.query_status.assert_not_called()
        self.assertEqual(self.control()["result"], "accepted")
        self.assertEqual(self.ipmi.control.call_args.args[1], "updated")

    def test_second_control_during_probe_and_dispatch(self):
        def probe(*args, **kwargs):
            self.assert_busy()
            return IpmiQueryOutcome(True, "on", "passed")

        def dispatch(*args, **kwargs):
            self.assert_busy()
            return IpmiControlOutcome("accepted")

        self.ipmi.query_status.side_effect = probe
        self.ipmi.control.side_effect = dispatch
        self.assertEqual(self.control()["result"], "accepted")
        self.ipmi.control.assert_called_once()
        self.session.query(RawHost).filter_by(host_id="test").with_for_update(nowait=True).one()
