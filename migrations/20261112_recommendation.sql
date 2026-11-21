-- 20261112_recommendation.sql
-- Recommendations: one public markdown document per user with stable per-heading links. Safe to re-run.

CREATE TABLE IF NOT EXISTS `recommendation` (
  `id`         INT NOT NULL AUTO_INCREMENT,
  `userID`     VARCHAR(36) NOT NULL,
  `body`       MEDIUMTEXT NOT NULL COMMENT 'Markdown; latest draft=0 row per user is current',
  `anchors`    JSON NULL COMMENT 'Slug per heading in document order; NULL on draft rows',
  `draft`      TINYINT(1) NOT NULL DEFAULT 0 COMMENT '1 = body awaiting keep/new-link confirmation',
  `created`    DATETIME DEFAULT CURRENT_TIMESTAMP,
  `created_by` VARCHAR(36) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_recommendation_user` (`userID`, `draft`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT INTO `user_permissionAccess` (access, name, resource, description, created, created_by)
SELECT 262144, 'Recommendation', 'recommendation', 'Public recommendations document', '2026-11-12 00:00:00', '58ec8c11-e060-4367-93cf-91a6cc28db8c'
WHERE NOT EXISTS (SELECT 1 FROM `user_permissionAccess` WHERE access = 262144);
