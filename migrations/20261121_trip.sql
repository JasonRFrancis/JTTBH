-- 20261121_trip.sql
-- Trip planner: admin sets up a trip, participants open a secret link (no login),
-- add events, mark attendance, and rate preferences 0-10. Safe to re-run.

CREATE TABLE IF NOT EXISTS `trip` (
  `id`            INT NOT NULL AUTO_INCREMENT,
  `tripID`        VARCHAR(36) NOT NULL,
  `userID`        VARCHAR(36) NOT NULL COMMENT 'Owner (admin of this trip)',
  `title`         VARCHAR(255) NULL COMMENT 'NULL sentinel = deleted; latest row per tripID is current',
  `description`   TEXT NULL,
  `start`         DATE NOT NULL,
  `end`           DATE NOT NULL,
  `location_name` VARCHAR(255) NOT NULL COMMENT 'Resolved place name, e.g. "Asheville, North Carolina, United States"',
  `latitude`      DECIMAL(9,6) NOT NULL,
  `longitude`     DECIMAL(9,6) NOT NULL,
  `timezone`      VARCHAR(64) NOT NULL COMMENT 'IANA tz of the location; event times are local to it',
  `created`       DATETIME DEFAULT CURRENT_TIMESTAMP,
  `created_by`    VARCHAR(36) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_trip_tripID` (`tripID`),
  KEY `idx_trip_user` (`userID`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Direct INSERT/DELETE (not insert-only): a row is a secret access link.
CREATE TABLE IF NOT EXISTS `trip_participant` (
  `id`            INT NOT NULL AUTO_INCREMENT,
  `participantID` VARCHAR(36) NOT NULL,
  `tripID`        VARCHAR(36) NOT NULL,
  `name`          VARCHAR(100) NOT NULL,
  `token`         VARCHAR(64) NOT NULL COMMENT 'secrets.token_urlsafe; the participant URL',
  `created`       DATETIME DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_trip_participant_id` (`participantID`),
  UNIQUE KEY `uq_trip_participant_token` (`token`),
  KEY `idx_trip_participant_trip` (`tripID`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `trip_event` (
  `id`            INT NOT NULL AUTO_INCREMENT,
  `eventID`       VARCHAR(36) NOT NULL,
  `tripID`        VARCHAR(36) NOT NULL,
  `participantID` VARCHAR(36) NOT NULL COMMENT 'Creator; carried forward on every row',
  `start`         DATETIME NOT NULL COMMENT 'Local to trip.timezone',
  `end`           DATETIME NOT NULL,
  `title`         VARCHAR(255) NULL COMMENT 'NULL sentinel = deleted; latest row per eventID is current',
  `description`   TEXT NULL,
  `location`      VARCHAR(255) NULL COMMENT 'Free text; linked to a Google Maps search',
  `created`       DATETIME DEFAULT CURRENT_TIMESTAMP,
  `created_by`    VARCHAR(36) NOT NULL COMMENT 'participantID, or owner userID for admin deletes',
  PRIMARY KEY (`id`),
  KEY `idx_trip_event_eventID` (`eventID`),
  KEY `idx_trip_event_trip` (`tripID`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `trip_response` (
  `id`            INT NOT NULL AUTO_INCREMENT,
  `eventID`       VARCHAR(36) NOT NULL,
  `participantID` VARCHAR(36) NOT NULL,
  `attending`     TINYINT(1) NULL COMMENT '1 yes, 0 no, NULL undecided',
  `strength`      TINYINT NOT NULL DEFAULT 0 COMMENT '0-10 preference strength',
  `preference`    TEXT NULL,
  `created`       DATETIME DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_trip_response_event` (`eventID`, `participantID`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT INTO `user_permissionAccess` (access, name, resource, description, created, created_by)
SELECT 524288, 'Trip', 'trip', 'Trip planner with shared preferences', '2026-11-21 00:00:00', '58ec8c11-e060-4367-93cf-91a6cc28db8c'
WHERE NOT EXISTS (SELECT 1 FROM `user_permissionAccess` WHERE access = 524288);
