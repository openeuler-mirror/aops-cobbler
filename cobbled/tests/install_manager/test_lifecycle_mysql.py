"""可选 MySQL 验证：创建独立随机数据库，验证迁移和真实行锁竞争。"""

import os
import re
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import sessionmaker

from cobbled.database.table import RawHost, InstallationCleanup
from cobbled.install_manager.lifecycle import InstallationLifecycle, InstallationConflict


_PROJECT_ROOT = Path(__file__).parents[3]


def _legacy_raw_host_ddl():
    """返回 002 之前的 raw_host 建表语句（无 installation_* 列与唯一索引）。"""
    schema = (_PROJECT_ROOT / 'database/aops-cobbler.sql').read_text(encoding='utf-8')
    table = 'CREATE TABLE IF NOT EXISTS `raw_host`' + schema.split(
        'CREATE TABLE IF NOT EXISTS `raw_host`', 1)[1].split(';', 1)[0]
    table = '\n'.join(
        line for line in table.splitlines() if '`installation_' not in line)
    table = '\n'.join(
        line for line in table.splitlines() if 'uk_raw_host_' not in line)
    return re.sub(r',\s*\)', '\n)', table)


def _execute_sql_file(connection, path):
    text = '\n'.join(
        line for line in path.read_text(encoding='utf-8').splitlines()
        if not line.startswith('--') and not line.startswith('USE '))
    for statement in text.split(';'):
        if statement.strip():
            connection.exec_driver_sql(statement).close()


@unittest.skipUnless(os.environ.get('AOPS_TEST_MYSQL_URL'), '需要独立 MySQL 测试实例')
class TestLifecycleMySQL(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.database = 'aops_cleanup_test_' + uuid4().hex
        url = make_url(os.environ['AOPS_TEST_MYSQL_URL'])
        cls.admin = create_engine(url.set(database=None), isolation_level='AUTOCOMMIT')
        cls.addClassCleanup(cls.admin.dispose)
        with cls.admin.connect() as connection:
            connection.exec_driver_sql(f'CREATE DATABASE `{cls.database}` CHARACTER SET utf8mb4')
        def drop_database():
            with cls.admin.connect() as connection:
                connection.exec_driver_sql(f'DROP DATABASE `{cls.database}`')
        cls.addClassCleanup(drop_database)
        cls.engine = create_engine(url.set(database=cls.database))
        cls.addClassCleanup(cls.engine.dispose)
        cls.sessions = sessionmaker(bind=cls.engine)
        # 以旧表结构启动，再执行仓库提供的真实升级脚本。
        with cls.engine.begin() as connection:
            connection.exec_driver_sql(_legacy_raw_host_ddl())
            _execute_sql_file(
                connection, _PROJECT_ROOT / 'database/migrations/001-installation-cleanup.sql')
            connection.exec_driver_sql("""
                INSERT INTO raw_host
                    (host_id, host_name, bmc_ip, bmc_user_name, bmc_passwd, host_mac, status)
                VALUES
                    ('dup-a', 'dup-a', '192.0.2.101', 'user', 'secret', 'aa:bb:cc:dd:ee:01', 0),
                    ('dup-b', 'dup-b', '192.0.2.101', 'user', 'secret', 'aa:bb:cc:dd:ee:02', 0),
                    ('dup-c', 'dup-c', '192.0.2.102', 'user', 'secret', 'aa:bb:cc:dd:ee:01', 0)
            """)
            connection.exec_driver_sql("""
                INSERT INTO installation_cleanup
                    (host_id, round_id, system_name, state)
                VALUES ('dup-b', 'round-b', 'cobbler-system', 'pending')
            """)
            _execute_sql_file(
                connection, _PROJECT_ROOT / 'database/migrations/002-host-unique-identities.sql')
            cls.deduped_rows = [
                tuple(row) for row in connection.exec_driver_sql(
                    'SELECT host_id, bmc_ip, host_mac FROM raw_host')]
            cls.backup_rows = [
                row[0] for row in connection.exec_driver_sql(
                    'SELECT host_id FROM raw_host_002_backup')]
            cls.cleanup_host_ids = [
                row[0] for row in connection.exec_driver_sql(
                    'SELECT host_id FROM installation_cleanup')]

    def setUp(self):
        with self.sessions() as session:
            session.query(InstallationCleanup).delete()
            session.query(RawHost).delete()
            session.add(RawHost(host_id='test', host_name='test', bmc_ip='192.0.2.1',
                                bmc_user_name='user', bmc_passwd='secret',
                                host_mac='aa:bb:cc:dd:ee:ff', status=0))
            session.commit()

    def _fresh_legacy_database(self):
        """创建独立空库并执行 001，供需要单独运行 002 的用例使用。"""
        database = 'aops_cleanup_case_' + uuid4().hex
        with self.admin.connect() as connection:
            connection.exec_driver_sql(
                f'CREATE DATABASE `{database}` CHARACTER SET utf8mb4')
        self.addCleanup(self._drop_database, database)
        engine = create_engine(
            make_url(os.environ['AOPS_TEST_MYSQL_URL']).set(database=database))
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.exec_driver_sql(_legacy_raw_host_ddl())
            _execute_sql_file(
                connection,
                _PROJECT_ROOT / 'database/migrations/001-installation-cleanup.sql')
        return engine

    def _drop_database(self, database):
        with self.admin.connect() as connection:
            connection.exec_driver_sql(f'DROP DATABASE `{database}`')

    def test_migration_adds_unique_identity_constraints(self):
        """The real 002 migration has run and added both unique indexes."""
        unique_names = {
            constraint['name']
            for constraint in inspect(self.engine).get_unique_constraints('raw_host')
        }
        self.assertTrue(
            {'uk_raw_host_bmc_ip', 'uk_raw_host_host_mac'}.issubset(unique_names))

    def test_cross_duplicate_identities_are_safely_deduplicated(self):
        """002 keeps one row per identity value and preserves cleanup handles."""
        self.assertCountEqual(
            [row[0] for row in self.deduped_rows], ['dup-b', 'dup-c'])
        self.assertEqual(
            {row[1] for row in self.deduped_rows},
            {'192.0.2.101', '192.0.2.102'})
        self.assertEqual(
            {row[2] for row in self.deduped_rows},
            {'aa:bb:cc:dd:ee:01', 'aa:bb:cc:dd:ee:02'})
        self.assertIn('dup-a', self.backup_rows)
        self.assertIn('dup-b', self.cleanup_host_ids)

    def test_migration_keeps_in_progress_host_when_deduplicating(self):
        """status=3 且 installation_round 缺失的在装主机也不会被去重删除。"""
        engine = self._fresh_legacy_database()
        with engine.begin() as connection:
            connection.exec_driver_sql("""
                INSERT INTO raw_host
                    (host_id, host_name, bmc_ip, bmc_user_name, bmc_passwd, host_mac,
                     status, installation_round)
                VALUES
                    ('running', 'running', '192.0.2.201', 'user', 'secret',
                     'aa:bb:cc:dd:ee:11', 3, NULL),
                    ('old-a', 'old-a', '192.0.2.201', 'user', 'secret',
                     'aa:bb:cc:dd:ee:11', 0, NULL),
                    ('old-b', 'old-b', '192.0.2.201', 'user', 'secret',
                     'aa:bb:cc:dd:ee:11', 0, NULL)
            """)
        # 先提交种子数据，迁移事务的成功/失败不应影响其可见性。
        with engine.begin() as connection:
            _execute_sql_file(
                connection,
                _PROJECT_ROOT / 'database/migrations/002-host-unique-identities.sql')
            remaining = [row[0] for row in connection.exec_driver_sql(
                'SELECT host_id FROM raw_host')]
            backup = [row[0] for row in connection.exec_driver_sql(
                'SELECT host_id FROM raw_host_002_backup')]
        self.assertEqual(remaining, ['running'])
        self.assertCountEqual(backup, ['old-a', 'old-b'])

    def test_migration_aborts_before_deleting_when_a_deletion_erases_an_identity(self):
        """删除唯一持有某个 BMC IP 的重复行会让该身份值消失，必须在备份/删除前中止。"""
        engine = self._fresh_legacy_database()
        with engine.begin() as connection:
            # 两行共享 MAC，但各自独占一个 BMC IP；按排序会删除 z-row，
            # 从而让 192.0.2.202 整组消失，guard 必须中止。
            connection.exec_driver_sql("""
                INSERT INTO raw_host
                    (host_id, host_name, bmc_ip, bmc_user_name, bmc_passwd, host_mac, status)
                VALUES
                    ('a-row', 'a-row', '192.0.2.201', 'user', 'secret',
                     'aa:bb:cc:dd:ee:51', 0),
                    ('z-row', 'z-row', '192.0.2.202', 'user', 'secret',
                     'aa:bb:cc:dd:ee:51', 0)
            """)
        # 独立提交种子数据，避免依赖迁移脚本中的 DDL 隐式提交。
        with self.assertRaises((IntegrityError, OperationalError)) as raised:
            with engine.begin() as connection:
                _execute_sql_file(
                    connection,
                    _PROJECT_ROOT / 'database/migrations/002-host-unique-identities.sql')
        guard_error = str(raised.exception)
        # 语法错误会抛 ProgrammingError，不匹配上面两种类型，也不会含 guard 标记。
        # guard 表与 CHECK 约束都带同一标记，兼容 CHECK 被强制执行与主键兜底两种版本。
        self.assertIn('duplicate_identity_requires_manual_resolution', guard_error)
        with engine.connect() as connection:
            remaining = [row[0] for row in connection.exec_driver_sql(
                'SELECT host_id FROM raw_host')]
        self.assertCountEqual(remaining, ['a-row', 'z-row'])
        # guard 在备份/删除之前中止；若 guard 失效，脚本会继续创建备份表。
        self.assertFalse(inspect(engine).has_table('raw_host_002_backup'))

    def test_installed_host_with_stale_round_is_protected(self):
        """在役已安装主机（status=1）必须与重复登记行去重时保留。"""
        engine = self._fresh_legacy_database()
        with engine.begin() as connection:
            # z-installed 的 host_id 字典序在 a-plain 之后：若没有 is_installed
            # 排序优先，普通行会胜出并删掉在役主机，用例会失败。
            connection.exec_driver_sql("""
                INSERT INTO raw_host
                    (host_id, host_name, bmc_ip, bmc_user_name, bmc_passwd, host_mac,
                     status, installation_round)
                VALUES
                    ('z-installed', 'z-installed', '192.0.2.101', 'user', 'secret',
                     'aa:bb:cc:dd:ee:61', 1, 'round-old'),
                    ('a-plain', 'a-plain', '192.0.2.101', 'user', 'secret',
                     'aa:bb:cc:dd:ee:61', 0, NULL),
                    ('plain-b', 'plain-b', '192.0.2.102', 'user', 'secret',
                     'aa:bb:cc:dd:ee:62', 0, NULL)
            """)
        with engine.begin() as connection:
            _execute_sql_file(
                connection,
                _PROJECT_ROOT / 'database/migrations/002-host-unique-identities.sql')
            remaining = [row[0] for row in connection.exec_driver_sql(
                'SELECT host_id FROM raw_host')]
            backup = [row[0] for row in connection.exec_driver_sql(
                'SELECT host_id FROM raw_host_002_backup')]
        self.assertCountEqual(remaining, ['z-installed', 'plain-b'])
        self.assertCountEqual(backup, ['a-plain'])

    def test_managed_host_is_protected_from_dedup(self):
        """已纳管主机（status=2）持有运行数据，不能被普通重复行替换掉。"""
        engine = self._fresh_legacy_database()
        with engine.begin() as connection:
            # z-managed 的 host_id 字典序在 a-plain 之后，确保保护来自 is_managed。
            connection.exec_driver_sql("""
                INSERT INTO raw_host
                    (host_id, host_name, bmc_ip, bmc_user_name, bmc_passwd, host_mac,
                     status)
                VALUES
                    ('z-managed', 'z-managed', '192.0.2.111', 'user', 'secret',
                     'aa:bb:cc:dd:ee:71', 2),
                    ('a-plain', 'a-plain', '192.0.2.111', 'user', 'secret',
                     'aa:bb:cc:dd:ee:71', 0),
                    ('plain-b', 'plain-b', '192.0.2.112', 'user', 'secret',
                     'aa:bb:cc:dd:ee:72', 0)
            """)
        with engine.begin() as connection:
            _execute_sql_file(
                connection,
                _PROJECT_ROOT / 'database/migrations/002-host-unique-identities.sql')
            remaining = [row[0] for row in connection.exec_driver_sql(
                'SELECT host_id FROM raw_host')]
            backup = [row[0] for row in connection.exec_driver_sql(
                'SELECT host_id FROM raw_host_002_backup')]
        self.assertCountEqual(remaining, ['z-managed', 'plain-b'])
        self.assertCountEqual(backup, ['a-plain'])

    def test_failed_install_host_is_protected_from_dedup(self):
        """安装失败主机（status=4）不能被普通重复行替换，避免静默释放 host_ip。"""
        engine = self._fresh_legacy_database()
        with engine.begin() as connection:
            # z-failed 的 host_id 字典序在 a-plain 之后，确保保护来自 is_failed。
            connection.exec_driver_sql("""
                INSERT INTO raw_host
                    (host_id, host_name, bmc_ip, bmc_user_name, bmc_passwd, host_mac,
                     status, host_ip)
                VALUES
                    ('z-failed', 'z-failed', '192.0.2.121', 'user', 'secret',
                     'aa:bb:cc:dd:ee:81', 4, '192.0.2.200'),
                    ('a-plain', 'a-plain', '192.0.2.121', 'user', 'secret',
                     'aa:bb:cc:dd:ee:81', 0, NULL),
                    ('plain-b', 'plain-b', '192.0.2.122', 'user', 'secret',
                     'aa:bb:cc:dd:ee:82', 0, NULL)
            """)
        with engine.begin() as connection:
            _execute_sql_file(
                connection,
                _PROJECT_ROOT / 'database/migrations/002-host-unique-identities.sql')
            remaining = [row[0] for row in connection.exec_driver_sql(
                'SELECT host_id FROM raw_host')]
            backup = [row[0] for row in connection.exec_driver_sql(
                'SELECT host_id FROM raw_host_002_backup')]
            host_ip = connection.exec_driver_sql(
                "SELECT host_ip FROM raw_host WHERE host_id = 'z-failed'").scalar()
        self.assertCountEqual(remaining, ['z-failed', 'plain-b'])
        self.assertCountEqual(backup, ['a-plain'])
        self.assertEqual(host_ip, '192.0.2.200')

    def test_two_connections_cannot_start_same_host(self):
        barrier = threading.Barrier(2)
        def start():
            with self.sessions() as session:
                barrier.wait(timeout=5)
                try:
                    InstallationLifecycle(session).begin('test')
                    return 'started'
                except InstallationConflict:
                    return 'blocked'
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: start(), range(2)))
        self.assertCountEqual(results, ['started', 'blocked'])

    def test_host_edit_uses_current_cleanup_state_after_older_snapshot(self):
        from cobbled.database.host import HostProxy
        with self.sessions() as writer:
            round_id, _ = InstallationLifecycle(writer).begin('test')
        with self.sessions() as stale:
            stale.query(RawHost).all()  # 建立 REPEATABLE READ 旧快照。
            with self.sessions() as writer:
                InstallationLifecycle(writer).finish('test', round_id, succeeded=True)
            proxy = HostProxy.__new__(HostProxy)
            proxy.session = stale
            try:
                self.assertFalse(proxy.update_host_info({'host_id': 'test', 'host_name': 'renamed'}))
            finally:
                proxy.session = None

    def test_cleanup_holds_lock_until_remote_operation_and_commit_complete(self):
        with self.sessions() as session:
            lifecycle = InstallationLifecycle(session)
            round_id, old_name = lifecycle.begin('test')
            lifecycle.finish('test', round_id, succeeded=True)
        entered, release, waiting = threading.Event(), threading.Event(), threading.Event()
        deleted = []
        class Remote:
            def get_system(self, name):
                return {'name': name}
            def remove_system(self, name, token):
                entered.set()
                if not release.wait(timeout=10):
                    raise TimeoutError()
                deleted.append(name)
                return True
            def sync_dhcp(self, token):
                return True
        remote = Remote()
        def clean():
            with self.sessions() as session:
                InstallationLifecycle(session)._clean_one('test', lambda: (remote, 'token'))
        def start():
            with self.sessions() as session:
                waiting.set()
                return InstallationLifecycle(session).begin('test')
        with ThreadPoolExecutor(max_workers=3) as executor:
            first = executor.submit(clean)
            if not entered.wait(timeout=5):
                first.result(timeout=1)
                self.fail("到期任务未进入远端清理")
            second = executor.submit(clean)
            restart = executor.submit(start)
            try:
                self.assertTrue(waiting.wait(timeout=5))
                self.assertFalse(restart.done())
            finally:
                release.set()
            first.result(timeout=10)
            second.result(timeout=10)
            new_round, new_name = restart.result(timeout=10)
        self.assertEqual(deleted, [old_name])
        self.assertNotEqual(new_round, round_id)
        self.assertNotEqual(old_name, new_name)

    def test_two_hosts_cannot_claim_same_host_ip_concurrently(self):
        with self.sessions() as session:
            session.add(RawHost(host_id='test-2', host_name='test-2', bmc_ip='192.0.2.2',
                                bmc_user_name='user', bmc_passwd='secret',
                                host_mac='aa:bb:cc:dd:ee:00', status=0))
            session.commit()
            round_1, _ = InstallationLifecycle(session).begin('test')
            round_2, _ = InstallationLifecycle(session).begin('test-2')

        barrier = threading.Barrier(2)

        def claim(host_id, round_id):
            with self.sessions() as session:
                barrier.wait(timeout=5)
                try:
                    InstallationLifecycle(session).prepare_start(host_id, round_id, '192.0.2.100')
                    return 'claimed'
                except InstallationConflict:
                    return 'blocked'

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(
                lambda pair: claim(*pair),
                [('test', round_1), ('test-2', round_2)],
            ))

        self.assertCountEqual(results, ['claimed', 'blocked'])
        with self.sessions() as session:
            holders = session.query(RawHost).filter(RawHost.host_ip == '192.0.2.100').all()
            self.assertEqual(len(holders), 1)


from cobbled.tests.install_manager import test_lifecycle as behavior


@unittest.skipUnless(os.environ.get('AOPS_TEST_MYSQL_URL'), '需要独立 MySQL 测试实例')
class TestLifecycleMySQLBehavior(behavior.TestInstallationLifecycle):
    """同一组行为契约同时在 SQLite 和迁移后的 MySQL 上执行。"""

    @classmethod
    def setUpClass(cls):
        TestLifecycleMySQL.setUpClass.__func__(cls)

    def make_engine(self):
        return type(self).engine

    def setUp(self):
        with type(self).sessions() as session:
            session.query(InstallationCleanup).delete()
            session.query(RawHost).delete()
            session.commit()
        super().setUp()
