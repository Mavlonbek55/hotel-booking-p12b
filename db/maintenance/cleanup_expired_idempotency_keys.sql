-- Run daily from a scheduler. The retention policy is 24 hours.
-- Do not shorten this window below the maximum client retry window.
DELETE FROM idempotency_keys
WHERE created_at < now() - interval '24 hours';
