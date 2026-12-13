-- 20261214_recipe_extract_reason.sql
-- Records why a link-only recipe couldn't be filled in, so the review page
-- can group them: not_recipe, dead, blocked, partial, error.
-- Run once, after 20261213_recipe_extract_failure.sql. Earlier rows become
-- 'error'; extracting again re-sorts them.

ALTER TABLE `recipe_extract_failure`
  ADD COLUMN `reason` VARCHAR(20) NOT NULL DEFAULT 'error' AFTER `userID`;
