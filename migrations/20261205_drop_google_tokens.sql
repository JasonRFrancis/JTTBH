-- Gmail/Calendar access moved to the local agent on the Mac; the site no longer
-- requests or stores Google API tokens. Clear the ones already stored.
-- (Columns are left in place; they are simply unused now.)
UPDATE `user` SET access_token = NULL, refresh_token = NULL, token_expires = NULL;
