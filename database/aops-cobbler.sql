CREATE DATABASE IF NOT EXISTS aops DEFAULT CHARACTER SET utf8mb4 DEFAULT COLLATE utf8mb4_unicode_ci;
use aops;

CREATE TABLE IF NOT EXISTS `raw_host`  (
  `host_id` varchar(36) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL ,
  `host_name` varchar(63) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `bmc_ip` varchar(16) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `bmc_user_name` varchar(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `bmc_passwd` varchar(512) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `host_ip` varchar(16) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NULL DEFAULT NULL,
  `host_mac` varchar(18) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `created_time` DATETIME DEFAULT CURRENT_TIMESTAMP,
  `update_time` DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  `installation_round` varchar(36) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NULL,
  `installation_started_at` DATETIME NULL,
  `installation_log_basename` varchar(128) NULL,
  `installation_log_start_offset` BIGINT NULL,
  `installation_log_file_id` varchar(64) NULL,
  `installation_system` varchar(160) NULL,
  `status` int(11) Not NULL DEFAULT 0,
  PRIMARY KEY (`host_id`) USING BTREE,
  UNIQUE KEY `uk_raw_host_bmc_ip` (`bmc_ip`) USING BTREE,
  UNIQUE KEY `uk_raw_host_host_mac` (`host_mac`) USING BTREE
) ENGINE = InnoDB CHARACTER SET = utf8mb4 COLLATE = utf8mb4_unicode_ci ROW_FORMAT = Dynamic;

CREATE TABLE IF NOT EXISTS installation_cleanup (
  host_id varchar(36) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  round_id varchar(36) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  system_name varchar(160) NOT NULL,
  state varchar(16) NOT NULL DEFAULT 'pending',
  failures int NOT NULL DEFAULT 0,
  next_attempt_at DATETIME NULL,
  last_error varchar(512) NULL,
  PRIMARY KEY (host_id),
  KEY cleanup_due (state, next_attempt_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `installation_event` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `host_id` varchar(36) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  `round_id` varchar(36) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  `stage` varchar(32) NOT NULL,
  `status` varchar(16) NOT NULL,
  `message` varchar(512) NULL DEFAULT NULL,
  `created_at` DATETIME NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_install_event_stage` (`host_id`, `round_id`, `stage`),
  KEY `idx_install_event_host_round` (`host_id`, `round_id`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
