-- Publication status per detected plate: published, disabled, zone_filtered,
-- unmatched. Migrated rows default to NULL (displayed via mqtt_message_sent).
ALTER TABLE plate_events ADD COLUMN status TEXT;
