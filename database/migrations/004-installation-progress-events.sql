ALTER TABLE `raw_host`
  ADD COLUMN `installation_log_basename` varchar(128) NULL DEFAULT NULL AFTER `installation_started_at`,
  ADD COLUMN `installation_log_start_offset` BIGINT NULL DEFAULT NULL AFTER `installation_log_basename`,
  ADD COLUMN `installation_log_file_id` varchar(64) NULL DEFAULT NULL AFTER `installation_log_start_offset`;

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
