-- 仅对旧版数据库执行一次：为 raw_host 增加 bmc_ip / host_mac 唯一索引。
-- 前置条件：已执行 001-installation-cleanup.sql，并按 001 的要求停止业务对
-- raw_host 的写入；否则并发写入可能在去重后、建索引前重新制造重复身份。
-- 执行前先备份 raw_host 与 installation_cleanup。
--
-- 版本要求：脚本使用窗口函数，需要 MySQL 8.0+（或 MariaDB 10.2+）。MySQL 8.0.0–8.0.15
-- 不强制执行 CHECK 约束，脚本通过主键冲突兜底中止。
--
-- 去重策略（确定性）：
--   1. 计算每行所属 bmc_ip / host_mac 分组的重复度（分组预聚合，避免逐行相关子查询）；
--   2. 优先保留有 installation_cleanup 记录、在装（status=3；与应用侧
--      installation_busy 一致，installation_round 只写不清，不能单独作为在装依据）、
--      已纳管（status=2）、在役已安装（status=1）、安装失败（status=4）、
--      冲突度更低、host_id 更小的行；
--   3. 仅删除既无 cleanup 记录、也不在装/已纳管/在役/安装失败的重复行；这些状态
--      持有运行数据，其主机绝不会被删除；
--   4. 若无法安全收敛（存在无法保留的身份冲突，或删除会使某个身份值整组消失），
--      则在删除前显式中止，由人工处理，不静默删数据；
--   5. 中止同时使用主键冲突兜底，不依赖服务器是否强制执行 CHECK 约束；
--   6. 删除前把原始行写入 raw_host_002_backup，不删除任何 installation_cleanup 行；
--   7. 去重辅助表使用 TEMPORARY TABLE，中止或会话结束时不在库中残留。
USE aops;

DROP TEMPORARY TABLE IF EXISTS host_identity_rank;
CREATE TEMPORARY TABLE host_identity_rank (
  host_id varchar(36) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL PRIMARY KEY,
  bmc_ip varchar(16) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  host_mac varchar(18) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  has_cleanup TINYINT NOT NULL DEFAULT 0,
  in_progress TINYINT NOT NULL DEFAULT 0,
  is_managed TINYINT NOT NULL DEFAULT 0,
  is_installed TINYINT NOT NULL DEFAULT 0,
  is_failed TINYINT NOT NULL DEFAULT 0,
  bmc_count INT NOT NULL,
  mac_count INT NOT NULL
);

-- 先分组预聚合再回连，避免在尚未建立索引的 raw_host 上逐行做相关 COUNT（O(N^2)）。
INSERT INTO host_identity_rank (
  host_id, bmc_ip, host_mac, has_cleanup, in_progress, is_managed, is_installed,
  is_failed, bmc_count, mac_count)
SELECT r.host_id, r.bmc_ip, r.host_mac,
       (c.host_id IS NOT NULL),
       (COALESCE(r.status, 0) = 3),
       (COALESCE(r.status, 0) = 2),
       (COALESCE(r.status, 0) = 1),
       (COALESCE(r.status, 0) = 4),
       b.bmc_count, m.mac_count
FROM raw_host AS r
JOIN (
  SELECT bmc_ip, COUNT(*) AS bmc_count FROM raw_host GROUP BY bmc_ip
) AS b ON b.bmc_ip = r.bmc_ip
JOIN (
  SELECT host_mac, COUNT(*) AS mac_count FROM raw_host GROUP BY host_mac
) AS m ON m.host_mac = r.host_mac
LEFT JOIN installation_cleanup AS c ON c.host_id = r.host_id;

DROP TEMPORARY TABLE IF EXISTS host_identity_duplicate_rows;
CREATE TEMPORARY TABLE host_identity_duplicate_rows (
  host_id varchar(36) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL PRIMARY KEY
);

INSERT INTO host_identity_duplicate_rows (host_id)
SELECT host_id FROM host_identity_rank
WHERE bmc_count > 1 OR mac_count > 1;

DROP TEMPORARY TABLE IF EXISTS host_identity_keep;
CREATE TEMPORARY TABLE host_identity_keep (
  host_id varchar(36) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL PRIMARY KEY
);

INSERT INTO host_identity_keep (host_id)
SELECT ranked.host_id FROM (
  SELECT host_id,
         ROW_NUMBER() OVER (
           PARTITION BY bmc_ip
           ORDER BY has_cleanup DESC, in_progress DESC, is_managed DESC, is_installed DESC,
                    is_failed DESC, (bmc_count + mac_count) ASC, host_id ASC
         ) AS rn_bmc,
         ROW_NUMBER() OVER (
           PARTITION BY host_mac
           ORDER BY has_cleanup DESC, in_progress DESC, is_managed DESC, is_installed DESC,
                    is_failed DESC, (bmc_count + mac_count) ASC, host_id ASC
         ) AS rn_mac
  FROM host_identity_rank
) AS ranked
WHERE ranked.rn_bmc = 1 AND ranked.rn_mac = 1;

DROP TEMPORARY TABLE IF EXISTS host_identity_delete;
CREATE TEMPORARY TABLE host_identity_delete (
  host_id varchar(36) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL PRIMARY KEY
);

-- 在装（status=3）、已纳管（status=2）、在役已安装（status=1）、安装失败（status=4）
-- 即使没有 cleanup 记录也不得删除：它们持有 host_ip / installation_* 等运行数据
-- 或处于被纳管/失败待处理状态。status=3 同时覆盖 installation_round 缺失、但
-- 仓库仍视为在装的历史/中断态主机。
INSERT INTO host_identity_delete (host_id)
SELECT d.host_id
FROM host_identity_duplicate_rows AS d
JOIN host_identity_rank AS r ON r.host_id = d.host_id
LEFT JOIN host_identity_keep AS k ON k.host_id = d.host_id
WHERE k.host_id IS NULL AND r.has_cleanup = 0
  AND r.in_progress = 0 AND r.is_managed = 0 AND r.is_installed = 0
  AND r.is_failed = 0;

DROP TEMPORARY TABLE IF EXISTS duplicate_identity_requires_manual_resolution_guard;
CREATE TEMPORARY TABLE duplicate_identity_requires_manual_resolution_guard (
  id INT NOT NULL PRIMARY KEY,
  resolved TINYINT NOT NULL,
  CONSTRAINT duplicate_identity_requires_manual_resolution CHECK (resolved = 1)
);

-- 判定删除后是否仍能让每个身份值恰好保留一行：
-- 既拒绝残留冲突（同一值多行），也拒绝整组消失（原值零行）。
-- 用 COUNT(DISTINCT) 与“收敛为 1 行的分组数”比较，复杂度 O(N log N)。
-- 辅助表是 TEMPORARY，同一查询不能重复引用同一临时表，因此拆成独立语句。
SET @orig_bmc = (SELECT COUNT(DISTINCT bmc_ip) FROM host_identity_rank);
SET @orig_mac = (SELECT COUNT(DISTINCT host_mac) FROM host_identity_rank);
SET @resolved_bmc = (
  SELECT COUNT(*) FROM (
    SELECT 1 AS present FROM host_identity_rank r
    LEFT JOIN host_identity_delete d ON d.host_id = r.host_id
    WHERE d.host_id IS NULL
    GROUP BY r.bmc_ip
    HAVING COUNT(*) = 1
  ) AS resolved_bmc
);
SET @resolved_mac = (
  SELECT COUNT(*) FROM (
    SELECT 1 AS present FROM host_identity_rank r
    LEFT JOIN host_identity_delete d ON d.host_id = r.host_id
    WHERE d.host_id IS NULL
    GROUP BY r.host_mac
    HAVING COUNT(*) = 1
  ) AS resolved_mac
);
SET @dedupe_safe = IF(@orig_bmc = @resolved_bmc AND @orig_mac = @resolved_mac, 1, 0);

-- 中止前输出待人工处理的主机快照。辅助表是 TEMPORARY，会话结束后无法再读取。
SELECT r.host_id, r.bmc_ip, r.host_mac, r.has_cleanup, r.in_progress,
       r.is_managed, r.is_installed, r.is_failed,
       (d.host_id IS NOT NULL) AS will_delete
FROM host_identity_rank AS r
LEFT JOIN host_identity_delete AS d ON d.host_id = r.host_id
WHERE @dedupe_safe = 0
ORDER BY r.host_id;

-- 当 @dedupe_safe = 0 时插入两行相同主键触发主键冲突，保证在不强制执行 CHECK
-- 的服务器（如 MySQL 8.0.0–8.0.15）上也会中止，而不是继续删数据。
-- CHECK 约束保留为额外防线。
INSERT INTO duplicate_identity_requires_manual_resolution_guard (id, resolved)
SELECT 1, 0 FROM dual WHERE @dedupe_safe = 0
UNION ALL
SELECT 1, 0 FROM dual WHERE @dedupe_safe = 0;

-- 备份表保留被删除行的完整副本（bmc_passwd 为密文）；人工核对迁移结果后
-- 应执行 DROP TABLE raw_host_002_backup; 清理，避免长期留存凭据。
CREATE TABLE IF NOT EXISTS raw_host_002_backup LIKE raw_host;
REPLACE INTO raw_host_002_backup
SELECT r.* FROM raw_host AS r
JOIN host_identity_delete AS d ON d.host_id = r.host_id
WHERE @dedupe_safe = 1;

-- 删除集的每一行都必须已写入备份，否则不执行 DELETE。
SET @delete_count = (SELECT COUNT(*) FROM host_identity_delete);
SET @backed_up_count = (
  SELECT COUNT(*) FROM raw_host_002_backup AS b
  JOIN host_identity_delete AS d ON d.host_id = b.host_id
);
SET @backup_ready = IF(@delete_count = @backed_up_count, 1, 0);

-- 即使脚本被以 --force 等方式继续执行，未收敛或备份不完整时也不删除任何行。
DELETE r FROM raw_host AS r
JOIN host_identity_delete AS d ON d.host_id = r.host_id
WHERE @dedupe_safe = 1 AND @backup_ready = 1;

-- 本次没有删除任何行时，清掉空的备份表，避免留下无意义的副本结构。
SET @drop_empty_backup = IF(
  @delete_count = 0 AND (SELECT COUNT(*) FROM raw_host_002_backup) = 0,
  'DROP TABLE IF EXISTS raw_host_002_backup',
  'SELECT 1'
);
PREPARE stmt FROM @drop_empty_backup;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

DROP TEMPORARY TABLE IF EXISTS host_identity_rank;
DROP TEMPORARY TABLE IF EXISTS host_identity_duplicate_rows;
DROP TEMPORARY TABLE IF EXISTS host_identity_keep;
DROP TEMPORARY TABLE IF EXISTS host_identity_delete;
DROP TEMPORARY TABLE IF EXISTS duplicate_identity_requires_manual_resolution_guard;

-- ALTER TABLE 会隐式提交，DELETE 与建索引无法放在同一事务。建索引前再复核一次
-- 重复度：若停写前置条件被破坏、去重后又出现重复身份，立即中止，避免留下
-- “已删数据、未建索引”的半迁移态；被删行仍可从 raw_host_002_backup 恢复。
SET @remaining_duplicates = (
  SELECT COUNT(*) FROM (
    SELECT bmc_ip AS identity_value FROM raw_host GROUP BY bmc_ip HAVING COUNT(*) > 1
    UNION ALL
    SELECT host_mac AS identity_value FROM raw_host GROUP BY host_mac HAVING COUNT(*) > 1
  ) AS remaining_duplicates
);
DROP TEMPORARY TABLE IF EXISTS host_identity_final_guard;
CREATE TEMPORARY TABLE host_identity_final_guard (id INT NOT NULL PRIMARY KEY);
INSERT INTO host_identity_final_guard (id)
SELECT 1 FROM dual WHERE @remaining_duplicates > 0
UNION ALL
SELECT 1 FROM dual WHERE @remaining_duplicates > 0;
DROP TEMPORARY TABLE IF EXISTS host_identity_final_guard;

SET @add_bmc_index = (
    SELECT IF(
        COUNT(*) = 0,
        'ALTER TABLE raw_host ADD UNIQUE KEY uk_raw_host_bmc_ip (bmc_ip)',
        'SELECT 1'
    )
    FROM information_schema.statistics
    WHERE table_schema = DATABASE()
      AND table_name = 'raw_host'
      AND index_name = 'uk_raw_host_bmc_ip'
);
PREPARE stmt FROM @add_bmc_index;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

SET @add_mac_index = (
    SELECT IF(
        COUNT(*) = 0,
        'ALTER TABLE raw_host ADD UNIQUE KEY uk_raw_host_host_mac (host_mac)',
        'SELECT 1'
    )
    FROM information_schema.statistics
    WHERE table_schema = DATABASE()
      AND table_name = 'raw_host'
      AND index_name = 'uk_raw_host_host_mac'
);
PREPARE stmt FROM @add_mac_index;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;
