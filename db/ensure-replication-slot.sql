-- Safe to run against an existing P11 volume. It never drops or replaces a slot.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_replication_slots WHERE slot_name = 'replica') THEN
        PERFORM pg_create_physical_replication_slot('replica');
    END IF;
END
$$;
