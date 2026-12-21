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

CREATE VIEW desk_cases AS
SELECT c.id, c.tenant_id, c.shipment_id, c.incident_id, c.language, c.owner_name,
       i.brand, i.reason_code, i.attempt_no, i.attempted_at, i.ingested_at, i.historical, c.is_evaluation,
       a.kind AS action_kind, a.status AS action_status,
       CASE
           WHEN p.opted_out THEN 'suppressed'
           WHEN s.active_incident_id IS DISTINCT FROM c.incident_id THEN 'superseded'
           WHEN a.status = 'acknowledged' THEN 'resolved'
           WHEN a.status IN ('queued', 'dispatching', 'reconcile') THEN 'write_pending'
           WHEN c.owner_name IS NOT NULL THEN 'human'
           WHEN c.handoff THEN 'handoff'
           WHEN c.awaiting_confirmation THEN 'awaiting_confirmation'
           ELSE 'open'
       END AS status
FROM conversations c
JOIN ndr_incidents i ON i.id = c.incident_id
JOIN ndr_shipments s ON s.id = c.shipment_id
LEFT JOIN contact_preferences p ON p.tenant_id = c.tenant_id AND p.contact_digest = c.contact_digest
LEFT JOIN tms_actions a ON a.id = c.action_id;
