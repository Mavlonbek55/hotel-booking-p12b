-- P11: safe, repeatable migration for an existing P10 database.
CREATE TABLE IF NOT EXISTS idempotency_keys (
    key            text PRIMARY KEY,
    request_hash   text NOT NULL,
    reservation_id text,
    created_at     timestamptz NOT NULL DEFAULT now()
);
