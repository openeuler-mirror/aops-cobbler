-- 仅对旧版数据库执行一次：把存量 host_id 归一化为 API 当前使用的小写 UUID。
-- 前置条件：已执行 001-installation-cleanup.sql 和 002-host-unique-identities.sql，
-- 并已停止业务对 raw_host / installation_cleanup 的写入；执行前先备份这两张表。
--
-- 交付顺序约束：必须先执行本迁移，再上线包含 host_id 小写归一化的服务代码。
-- 若代码先上线而本迁移未执行，历史大写/带首尾空格的 host_id 行在更新、删除、
-- 取消装机时会明确失败且无法通过 API 修正，只能先执行本迁移恢复可操作性。
--
-- 背景：host_id 列为 utf8mb4_bin（大小写敏感），API 现在只写入、查询小写规范 UUID。
-- 历史数据中若存在大写或带首尾空格的 host_id，按小写 UUID 查询会失配，
-- 重复校验也会把同一台主机误判为 BMC IP / MAC 重复。
-- 使用 TRIM/LOWER 而非 REGEXP_REPLACE，避免依赖 MySQL 8.0.4+；TRIM 仅去除首尾空格。
-- 非 UUID 形状的历史值无法被 API 接受，本迁移会中止并列出这些行，必须先人工清理
-- （修正或删除）后重跑；否则迁移静默通过而启动门禁仍会拒绝服务。
USE aops;

-- 1. 检查非 UUID 形状的 host_id（按迁移将要应用的 LOWER/TRIM 规则判定）。
SELECT host_id AS invalid_host_id
FROM raw_host
WHERE LOWER(TRIM(host_id)) NOT REGEXP '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$';

SELECT host_id AS invalid_host_id
FROM installation_cleanup
WHERE LOWER(TRIM(host_id)) NOT REGEXP '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$';

SET @non_uuid_host_ids = (
  SELECT COUNT(*) FROM (
    SELECT host_id FROM raw_host
    WHERE LOWER(TRIM(host_id)) NOT REGEXP '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    UNION ALL
    SELECT host_id FROM installation_cleanup
    WHERE LOWER(TRIM(host_id)) NOT REGEXP '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
  ) AS invalid_host_ids
);
DROP TEMPORARY TABLE IF EXISTS non_uuid_host_id_requires_manual_cleanup_guard;
CREATE TEMPORARY TABLE non_uuid_host_id_requires_manual_cleanup_guard (
  id INT NOT NULL PRIMARY KEY,
  resolved TINYINT NOT NULL,
  CONSTRAINT non_uuid_host_id_requires_manual_cleanup CHECK (resolved = 1)
);
INSERT INTO non_uuid_host_id_requires_manual_cleanup_guard (id, resolved)
SELECT 1, 0 FROM dual WHERE @non_uuid_host_ids > 0
UNION ALL
SELECT 1, 0 FROM dual WHERE @non_uuid_host_ids > 0;
DROP TEMPORARY TABLE IF EXISTS non_uuid_host_id_requires_manual_cleanup_guard;

-- 2. 归一化后可能出现主键冲突，下面两条检查输出待人工处理的主机快照。
SELECT LOWER(TRIM(host_id)) AS canonical_host_id,
       COUNT(*) AS conflicts,
       GROUP_CONCAT(host_id ORDER BY host_id) AS existing_ids
FROM raw_host
GROUP BY LOWER(TRIM(host_id))
HAVING COUNT(*) > 1;

SELECT LOWER(TRIM(host_id)) AS canonical_host_id,
       COUNT(*) AS conflicts,
       GROUP_CONCAT(host_id ORDER BY host_id) AS existing_ids
FROM installation_cleanup
GROUP BY LOWER(TRIM(host_id))
HAVING COUNT(*) > 1;

-- 与 002 一致的 guard：存在归一化后的主键冲突时插入两行相同主键强制中止，
-- 不依赖服务器是否强制执行 CHECK 约束。
SET @canonical_conflicts = (
  SELECT COUNT(*) FROM (
    SELECT 1 AS present FROM raw_host
    GROUP BY LOWER(TRIM(host_id))
    HAVING COUNT(*) > 1
    UNION ALL
    SELECT 1 FROM installation_cleanup
    GROUP BY LOWER(TRIM(host_id))
    HAVING COUNT(*) > 1
  ) AS conflicting_ids
);

DROP TEMPORARY TABLE IF EXISTS canonical_host_id_conflict_requires_manual_resolution_guard;
CREATE TEMPORARY TABLE canonical_host_id_conflict_requires_manual_resolution_guard (
  id INT NOT NULL PRIMARY KEY,
  resolved TINYINT NOT NULL,
  CONSTRAINT canonical_host_id_conflict_requires_manual_resolution CHECK (resolved = 1)
);
INSERT INTO canonical_host_id_conflict_requires_manual_resolution_guard (id, resolved)
SELECT 1, 0 FROM dual WHERE @canonical_conflicts > 0
UNION ALL
SELECT 1, 0 FROM dual WHERE @canonical_conflicts > 0;
DROP TEMPORARY TABLE IF EXISTS canonical_host_id_conflict_requires_manual_resolution_guard;

-- 3. 先更新引用表，再更新主表；两条 UPDATE 位于同一事务，任一失败请立即 ROLLBACK。
START TRANSACTION;

UPDATE installation_cleanup
SET host_id = LOWER(TRIM(host_id))
WHERE BINARY host_id <> BINARY LOWER(TRIM(host_id));

UPDATE raw_host
SET host_id = LOWER(TRIM(host_id))
WHERE BINARY host_id <> BINARY LOWER(TRIM(host_id));

COMMIT;
