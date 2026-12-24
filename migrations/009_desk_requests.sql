-- Desk request tracking for confirmed-booking changes (Section 4: Confirmed-booking change policy)

CREATE TABLE desk_requests (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    incident_id uuid NOT NULL,
    shipment_id uuid NOT NULL,
    request_revision integer NOT NULL DEFAULT 1 CHECK (request_revision > 0),

    -- The originally acknowledged slot and date stay visible throughout review
    original_slot text NOT NULL CHECK (original_slot IN ('morning', 'afternoon', 'evening')),
    original_date date NOT NULL,

    -- The requested replacement, captured only when the customer proposes one
    requested_slot text CHECK (requested_slot IN ('morning', 'afternoon', 'evening')),
    requested_date date,

    -- Server request timestamp in UTC; cutoff display and evaluation use IST
    request_timestamp timestamptz NOT NULL DEFAULT clock_timestamp(),
    review_kind text NOT NULL CHECK (review_kind IN ('standard', 'same_day', 'missed_window')),

    -- Queue ordering, ownership and review state
    priority integer NOT NULL DEFAULT 0 CHECK (priority >= 0),
    owner_name text,
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected', 'cancelled')),

    -- Eventual outcome and authoritative confirmation evidence
    outcome text,
    evidence text,
    updated_slot text CHECK (updated_slot IN ('morning', 'afternoon', 'evening')),
    updated_date date,

    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),

    FOREIGN KEY (tenant_id, shipment_id, incident_id)
        REFERENCES ndr_incidents (tenant_id, shipment_id, id),
    CHECK (
        status <> 'approved'
        OR (evidence IS NOT NULL AND updated_date IS NOT NULL AND updated_slot IS NOT NULL)
    )
);

-- At most one open request per tenant and incident; resolved requests keep their history
CREATE UNIQUE INDEX desk_requests_one_open_per_incident
    ON desk_requests (tenant_id, incident_id) WHERE status = 'pending';
CREATE INDEX desk_requests_tenant_idx ON desk_requests (tenant_id, status, priority DESC, created_at);
CREATE INDEX desk_requests_incident_idx ON desk_requests (incident_id, status);

CREATE OR REPLACE FUNCTION update_desk_requests_updated_at()
RETURNS trigger AS $$
BEGIN
    NEW.updated_at = clock_timestamp();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER update_desk_requests_updated_at_trigger
BEFORE UPDATE ON desk_requests
FOR EACH ROW
EXECUTE FUNCTION update_desk_requests_updated_at();

-- Extend the desk queue view with the open desk request. New columns are appended
-- after the original columns so CREATE OR REPLACE VIEW stays compatible with 006.
CREATE OR REPLACE VIEW desk_cases AS
SELECT c.id, c.tenant_id, c.shipment_id, c.incident_id, c.language, c.owner_name,
       i.brand, i.reason_code, i.attempt_no, i.attempted_at, i.ingested_at, i.historical, c.is_evaluation,
       a.kind AS action_kind, a.status AS action_status,
       CASE
           WHEN p.opted_out THEN 'suppressed'
           WHEN s.active_incident_id IS DISTINCT FROM c.incident_id THEN 'superseded'
           WHEN a.status = 'acknowledged' AND dr.status = 'pending' THEN 'resolved_with_desk_request'
           WHEN a.status = 'acknowledged' THEN 'resolved'
           WHEN a.status IN ('queued', 'dispatching', 'reconcile') THEN 'write_pending'
           WHEN c.owner_name IS NOT NULL THEN 'human'
           WHEN c.handoff THEN 'handoff'
           WHEN c.awaiting_confirmation THEN 'awaiting_confirmation'
           ELSE 'open'
       END AS status,
       dr.id AS desk_request_id,
       dr.request_revision,
       dr.original_slot,
       dr.original_date,
       dr.requested_slot,
       dr.requested_date,
       dr.request_timestamp,
       dr.review_kind,
       dr.priority AS request_priority,
       dr.owner_name AS request_owner,
       dr.status AS request_status,
       dr.outcome,
       dr.evidence,
       dr.updated_slot,
       dr.updated_date
FROM conversations c
JOIN ndr_incidents i ON i.id = c.incident_id
JOIN ndr_shipments s ON s.id = c.shipment_id
LEFT JOIN contact_preferences p ON p.tenant_id = c.tenant_id AND p.contact_digest = c.contact_digest
LEFT JOIN tms_actions a ON a.id = c.action_id
LEFT JOIN desk_requests dr ON dr.tenant_id = c.tenant_id
    AND dr.incident_id = c.incident_id AND dr.status = 'pending';
