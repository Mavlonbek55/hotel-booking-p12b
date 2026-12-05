-- Safe P12b migration for an existing P12 hotel-data volume.
-- Run once against the hotel database; it does not delete existing reservations.
CREATE TABLE IF NOT EXISTS decisions (
    reservation_id text PRIMARY KEY,
    decision text NOT NULL CHECK (decision IN ('commit', 'abort')),
    decided_at timestamptz NOT NULL DEFAULT now()
);
