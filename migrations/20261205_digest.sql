-- Daily digest written by the local agent (one markdown document per user per day).
-- Insert-only: the latest row per (userID, digest_date) is current; title NULL = deleted.
CREATE TABLE `digest` (
  `id` int NOT NULL AUTO_INCREMENT,
  `userID` varchar(36) NOT NULL,
  `digest_date` date NOT NULL,
  `title` varchar(255) DEFAULT NULL,
  `body` mediumtext,
  `created` datetime DEFAULT CURRENT_TIMESTAMP,
  `created_by` varchar(36) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_digest_user_date` (`userID`,`digest_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT INTO `user_permissionAccess` (access, name, resource, description, created, created_by)
VALUES (1048576, 'Digest', 'digest', 'Daily digest from the local agent', '2026-12-05 00:00:00', '58ec8c11-e060-4367-93cf-91a6cc28db8c');
