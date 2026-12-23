-- Desk and desk request tracking for confirmed-booking changes
-- Section 4: Confirmed-booking change policy

ALTER TABLE ndr_incidents ADD COLUMN brand text, ADD COLUMN reason_code text;
ALTER TABLE conversation_tenants ADD COLUMN is_evaluation boolean NOT NULL DEFAULT true;
ALTER TABLE conversations
    ADD COLUMN owner_name text,
    ADD COLUMN owner_revision integer NOT NULL DEFAULT 0,
    ADD COLUMN is_evaluation boolean NOT NULL DEFAULT true;

ALTER TABLE conversation_messages DROP CONSTRAINT conversation_messages_role_check;
ALTER TABLE conversation_messages ADD CHECK (
    role IN ('opener', 'customer', 'agent', 'receipt', 'reminder', 'operator')
);
CREATE UNIQUE INDEX conversation_messages_one_reminder
    ON conversation_messages (conversation_id) WHERE role = 'reminder';

CREATE TABLE desk_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversation_id uuid NOT NULL REFERENCES conversations (id),
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    event text NOT NULL,
    operator_name text
);
CREATE INDEX desk_events_timeline ON desk_events (conversation_id, id);

CREATE TABLE desk_sessions (
    token_digest bytea PRIMARY KEY,
    tenant_id uuid NOT NULL,
    operator_name text NOT NULL,
    csrf_digest bytea NOT NULL,
    expires_at timestamptz NOT NULL
);