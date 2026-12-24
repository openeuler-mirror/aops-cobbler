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
"""可选 MySQL 端到端验证：使用真实 DDL 在独立随机数据库中验证 预检快照读取。"""

import os
from pathlib import Path
import unittest
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from cobbled.database.host import HostProxy
from cobbled.database.proxy import MysqlProxy
from cobbled.database.table import InstallationCleanup, RawHost


@unittest.skipUnless(os.environ.get("AOPS_TEST_MYSQL_URL"), "需要独立 MySQL 测试实例")
class TestPrecheckMySQL(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.database = "aops_precheck_test_" + uuid4().hex
        url = make_url(os.environ["AOPS_TEST_MYSQL_URL"])
        cls.admin = create_engine(url.set(database=None), isolation_level="AUTOCOMMIT")
        cls.addClassCleanup(cls.admin.dispose)
        with cls.admin.connect() as connection:
            connection.exec_driver_sql(
                f"CREATE DATABASE `{cls.database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )

        def drop_database():
            with cls.admin.connect() as connection:
                connection.exec_driver_sql(f"DROP DATABASE IF EXISTS `{cls.database}`")

        cls.addClassCleanup(drop_database)
        cls.engine = create_engine(url.set(database=cls.database))
        cls.addClassCleanup(cls.engine.dispose)
        cls.sessions = sessionmaker(bind=cls.engine)

        root = Path(__file__).parents[3]
        schema = (root / "database/aops-cobbler.sql").read_text()
        with cls.engine.begin() as connection:
            for statement in schema.split(";"):
                sql = statement.strip()
                if not sql:
                    continue
                upper = sql.upper()
                if upper.startswith("CREATE DATABASE") or upper.startswith("USE "):
                    continue
                connection.exec_driver_sql(sql)

    def setUp(self):
        self.original_engine = MysqlProxy.engine
        MysqlProxy.engine = self.engine
        self.addCleanup(setattr, MysqlProxy, "engine", self.original_engine)

        with self.sessions() as session:
            session.query(InstallationCleanup).delete()
            session.query(RawHost).delete()
            for index, ip in enumerate(("192.0.2.10", "192.0.2.10", "", None), start=1):
                session.add(RawHost(
                    host_id=f"host-{index}", host_name=f"node-{index}", bmc_ip=f"10.0.0.{index}",
                    bmc_user_name="admin", bmc_passwd="encrypted", host_ip=ip,
                    host_mac=f"52:54:00:ab:cd:{index:02x}", status=3 if index == 1 else 0,
                ))
            for index in (2, 3):
                session.add(InstallationCleanup(
                    host_id=f"host-{index}", round_id=str(uuid4()), system_name=f"node-{index}",
                    state="pending",
                ))
            session.commit()

    def test_lookup_by_either_identifier_limits_cleanup_to_matches(self):
        with HostProxy() as proxy:
            self.assertEqual(proxy.query_hosts_with_cleanup([], []), (True, ([], {})))
            ok, (hosts, tasks) = proxy.query_hosts_with_cleanup(
                ["10.0.0.1", "10.0.0.2"], ["host-2", "host-4"])
            self.assertTrue(ok)
            self.assertCountEqual([host.host_id for host in hosts], ["host-1", "host-2", "host-4"])
            self.assertEqual(set(tasks), {"host-2"})
            self.assertEqual(tasks["host-2"].system_name, "node-2")

    def test_snapshot_reads_committed_values_while_writer_holds_locks(self):
        with self.sessions() as writer, HostProxy() as reader:
            host = writer.query(RawHost).filter_by(status=3).with_for_update().one()
            task = writer.query(InstallationCleanup).filter_by(
                host_id="host-2", state="pending").with_for_update().one()
            host.status = 1
            host.host_ip = "192.0.2.99"
            task.state = "done"
            writer.flush()

            # Keep the locks until both reads finish. A locking read would time out.
            reader.session.execute(text("SET SESSION innodb_lock_wait_timeout = 1"))
            ok, (hosts, tasks) = reader.query_hosts_with_cleanup(["10.0.0.1"], ["host-2"])
            self.assertTrue(ok)
            self.assertEqual({h.host_id: h.status for h in hosts}, {"host-1": 3, "host-2": 0})
            self.assertEqual(tasks["host-2"].state, "pending")
            ok, owners = reader.query_occupied_host_ips()
            self.assertTrue(ok)
            self.assertCountEqual(owners, [("host-1", "192.0.2.10"), ("host-2", "192.0.2.10")])
