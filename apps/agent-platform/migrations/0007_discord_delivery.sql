-- Durable Discord ingress, upstream execution and at-most-once reply delivery.
ALTER TABLE discord_events DROP CONSTRAINT discord_events_status_check;
ALTER TABLE discord_events ADD CONSTRAINT discord_events_status_check CHECK
  (status IN ('accepted','dispatching','submitted','uncertain','completed','rejected'));
ALTER TABLE discord_events
  ADD COLUMN lease_owner uuid,
  ADD COLUMN lease_until timestamptz,
  ADD COLUMN reply_text text,
  ADD COLUMN delivery_status text NOT NULL DEFAULT 'none'
    CHECK (delivery_status IN ('none','ready','sending','sent','uncertain')),
  ADD COLUMN delivery_message_id text;
-- A submitted/uncertain upstream operation continues to occupy its channel
-- until termination is observed; no lease expiry causes a new upstream send.
CREATE UNIQUE INDEX discord_one_active_conversation ON discord_events(channel_id)
  WHERE kind='conversation' AND status IN ('dispatching','submitted','uncertain');
CREATE INDEX discord_reconcile ON discord_events(status, lease_until, created_at);
