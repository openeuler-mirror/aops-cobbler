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
"""可选 MySQL 端到端验证：使用真实 DDL 在独立随机数据库中验证 POST /cobbler/queryHosts。"""

from datetime import datetime
import os
from pathlib import Path
import unittest
from uuid import uuid4

from flask import Flask
from flask_restful import Api
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from cobbled.conf.constant import RouteCons
from cobbled.database.proxy import MysqlProxy
from cobbled.database.table import InstallationCleanup, RawHost
from cobbled.host_manager.view import QueryHosts


@unittest.skipUnless(os.environ.get("AOPS_TEST_MYSQL_URL"), "需要独立 MySQL 测试实例")
class TestQueryHostsMySQL(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.database = "aops_query_test_" + uuid4().hex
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

        root = Path(__file__).parents[2]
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

        self.app = Flask(__name__)
        self.api = Api(self.app)
        self.api.add_resource(QueryHosts, RouteCons.QUERY_HOSTS)
        self.client = self.app.test_client()

        with self.sessions() as session:
            session.query(InstallationCleanup).delete()
            session.query(RawHost).delete()
            session.commit()

    @staticmethod
    def _host_id(index):
        return f"123e4567-e89b-12d3-a456-{index:012d}"

    def _seed_host(self, index, **overrides):
        data = {
            "host_id": self._host_id(index),
            "host_name": f"node-{index}",
            "bmc_ip": f"10.10.10.{index}",
            "bmc_user_name": "admin",
            "bmc_passwd": "encrypted",
            "host_ip": f"10.20.30.{index}",
            "host_mac": f"52:54:00:ab:cd:{index:02x}",
            "status": 0,
            "update_time": datetime(2026, 12, 1, 10, 0, index),
        }
        data.update(overrides)
        with self.sessions() as session:
            session.add(RawHost(**data))
            session.commit()

    def _seed_cleanup(self, index, state):
        with self.sessions() as session:
            session.add(InstallationCleanup(
                host_id=self._host_id(index),
                round_id=f"round-{index}",
                system_name=f"sys-{index}",
                state=state,
                failures=1 if state == "pending" else 0,
            ))
            session.commit()

    def test_status_and_cleanup_state_filtering_on_mysql(self):
        self._seed_host(1, status=0)
        self._seed_host(2, status=4)
        self._seed_cleanup(2, "pending")
        self._seed_host(3, status=1)
        self._seed_cleanup(3, "done")
        self._seed_host(4, status=4)
        self._seed_cleanup(4, "retrying")

        resp_zero = self.client.post(
            RouteCons.QUERY_HOSTS, json={"page_no": 1, "page_size": 10, "status": 0}
        )
        self.assertEqual(resp_zero.status_code, 200)
        self.assertEqual([h["host_id"] for h in resp_zero.json["data"]["host_infos"]], [self._host_id(1)])

        resp_multi_status = self.client.post(
            RouteCons.QUERY_HOSTS, json={"page_no": 1, "page_size": 10, "status": [0, 4]}
        )
        self.assertEqual(resp_multi_status.status_code, 200)
        self.assertEqual(
            [h["host_id"] for h in resp_multi_status.json["data"]["host_infos"]],
            [self._host_id(4), self._host_id(2), self._host_id(1)],
        )

        resp_none_pending = self.client.post(
            RouteCons.QUERY_HOSTS,
            json={"page_no": 1, "page_size": 10, "cleanup_state": ["none", "pending"]},
        )
        self.assertEqual(resp_none_pending.status_code, 200)
        self.assertEqual(
            {h["host_id"] for h in resp_none_pending.json["data"]["host_infos"]},
            {self._host_id(1), self._host_id(2)},
        )

        resp_all_three = self.client.post(
            RouteCons.QUERY_HOSTS,
            json={"page_no": 1, "page_size": 10, "cleanup_state": ["none", "pending", "done"]},
        )
        self.assertEqual(resp_all_three.status_code, 200)
        self.assertEqual(resp_all_three.json["data"]["total_count"], 3)
        self.assertEqual(
            {h["host_id"] for h in resp_all_three.json["data"]["host_infos"]},
            {self._host_id(1), self._host_id(2), self._host_id(3)},
        )

    def test_exact_mac_case_and_keyword_escaping_on_mysql(self):
        self._seed_host(1, host_name="Alpha_100%Node", host_ip=None, host_mac="AA:BB:CC:DD:EE:01")
        self._seed_host(2, host_name="AlphaX1000Node", bmc_ip="10.99.88.2", host_ip="172.16.5.2")
        self._seed_host(3, host_name="bang!slash\\", host_ip="172.16.5.3", host_mac="52:54:00:ab:cd:03")

        resp_mac = self.client.post(
            RouteCons.QUERY_HOSTS,
            json={"page_no": 1, "page_size": 10, "host_mac": "aa:bb:cc:dd:ee:01"},
        )
        self.assertEqual(resp_mac.status_code, 200)
        self.assertEqual([h["host_id"] for h in resp_mac.json["data"]["host_infos"]], [self._host_id(1)])

        resp_wild = self.client.post(
            RouteCons.QUERY_HOSTS,
            json={"page_no": 1, "page_size": 10, "keyword": "alpha_100%"},
        )
        self.assertEqual(resp_wild.status_code, 200)
        self.assertEqual([h["host_id"] for h in resp_wild.json["data"]["host_infos"]], [self._host_id(1)])

        resp_bang_slash = self.client.post(
            RouteCons.QUERY_HOSTS,
            json={"page_no": 1, "page_size": 10, "keyword": "bang!slash\\"},
        )
        self.assertEqual(resp_bang_slash.status_code, 200)
        self.assertEqual([h["host_id"] for h in resp_bang_slash.json["data"]["host_infos"]], [self._host_id(3)])

        resp_ip = self.client.post(
            RouteCons.QUERY_HOSTS,
            json={"page_no": 1, "page_size": 10, "keyword": "172.16.5.2"},
        )
        self.assertEqual(resp_ip.status_code, 200)
        self.assertEqual([h["host_id"] for h in resp_ip.json["data"]["host_infos"]], [self._host_id(2)])

    def test_keyword_escaping_under_no_backslash_escapes_sql_mode(self):
        self._seed_host(1, host_name="win\\path_100%!end")
        self._seed_host(2, host_name="winXpathA1000!end")

        url = make_url(os.environ["AOPS_TEST_MYSQL_URL"]).set(database=self.database)
        strict_engine = create_engine(
            url,
            connect_args={"init_command": "SET SESSION sql_mode = CONCAT(@@sql_mode, ',NO_BACKSLASH_ESCAPES')"},
        )
        self.addCleanup(strict_engine.dispose)
        MysqlProxy.engine = strict_engine

        with strict_engine.connect() as conn:
            mode = conn.execute(text("SELECT @@SESSION.sql_mode")).scalar()
            self.assertIn("NO_BACKSLASH_ESCAPES", mode)

        resp = self.client.post(
            RouteCons.QUERY_HOSTS,
            json={"page_no": 1, "page_size": 10, "keyword": "win\\path_100%!"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual([h["host_id"] for h in resp.json["data"]["host_infos"]], [self._host_id(1)])

    def test_combined_filters_and_pagination_on_mysql(self):
        for i in range(1, 5):
            self._seed_host(
                i,
                host_name=f"worker-node-{i}",
                status=4 if i <= 3 else 1,
                update_time=datetime(2026, 12, 1, 12, 0, i),
            )
            self._seed_cleanup(i, "pending" if i <= 3 else "done")

        page1 = self.client.post(
            RouteCons.QUERY_HOSTS,
            json={
                "page_no": 1,
                "page_size": 2,
                "status": 4,
                "cleanup_state": "pending",
                "keyword": "WORKER-NODE",
            },
        )
        self.assertEqual(page1.status_code, 200)
        self.assertEqual(page1.json["data"]["total_count"], 3)
        self.assertEqual(page1.json["data"]["total_page"], 2)
        self.assertEqual(
            [h["host_id"] for h in page1.json["data"]["host_infos"]],
            [self._host_id(3), self._host_id(2)],
        )

        page3 = self.client.post(
            RouteCons.QUERY_HOSTS,
            json={
                "page_no": 3,
                "page_size": 2,
                "status": 4,
                "cleanup_state": "pending",
                "keyword": "WORKER-NODE",
            },
        )
        self.assertEqual(page3.status_code, 200)
        self.assertEqual(page3.json["data"]["host_infos"], [])
        self.assertEqual(page3.json["data"]["total_count"], 3)
        self.assertEqual(page3.json["data"]["total_page"], 2)


if __name__ == "__main__":
    unittest.main()
