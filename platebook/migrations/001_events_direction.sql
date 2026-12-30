-- Add travel direction to the event itself so the car-box size verdict is
-- stored independently of plate reads (direction can resolve before any plate
-- is detected, or after all plate reads have already happened).
ALTER TABLE events ADD COLUMN direction TEXT;
