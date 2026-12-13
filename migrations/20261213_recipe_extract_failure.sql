-- 20261213_recipe_extract_failure.sql
-- Remembers link-only recipes whose page could not be read, so the Recipes
-- review page can list them apart from the ones still waiting. Direct
-- INSERT/DELETE (not insert-only): a row is removed once extraction succeeds.
-- Safe to re-run: IF NOT EXISTS.

CREATE TABLE IF NOT EXISTS `recipe_extract_failure` (
  `id`       INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `recipeID` VARCHAR(36)  NOT NULL,
  `userID`   VARCHAR(36)  NOT NULL,
  `error`    VARCHAR(500) NOT NULL,
  `created`  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_extract_failure_recipe` (`recipeID`),
  KEY `idx_extract_failure_user` (`userID`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
