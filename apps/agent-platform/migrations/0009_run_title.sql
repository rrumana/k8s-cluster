-- A presentation label is independent of the immutable request and run state.
ALTER TABLE runs ADD COLUMN title text;
