-- Existing in-flight operations retain their original session for reconciliation.
ALTER TABLE discord_events ADD COLUMN context_revision text NOT NULL DEFAULT 'legacy';
