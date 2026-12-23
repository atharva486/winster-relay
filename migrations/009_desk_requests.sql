-- Desk request tracking for confirmed-booking changes
-- Section 4: Confirmed-booking change policy

CREATE TABLE desk_requests (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    incident_id uuid NOT NULL,
    shipment_id uuid NOT NULL,
    
    -- The originally acknowledged slot
    original_slot text NOT NULL CHECK (original_slot IN ('morning', 'afternoon', 'evening')),
    original_date date NOT NULL,
    
    -- The requested replacement slot
    requested_slot text NOT NULL CHECK (requested_slot IN ('morning', 'afternoon', 'evening')),
    requested_date date,
    
    -- Server request timestamp in UTC (display and evaluate cutoff in IST)
    request_timestamp timestamptz NOT NULL DEFAULT clock_timestamp(),
    
    -- Priority for queue ordering
    priority integer NOT NULL DEFAULT 0 CHECK (priority >= 0),
    
    -- Ownership and status
    owner_name text,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected', 'missed_window', 'cancelled')),
    
    -- eventual outcome
    outcome text,
    
    -- Timestamps
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    
    -- Constraints
    UNIQUE (tenant_id, incident_id),
    CHECK (
        (status = 'approved' AND requested_date IS NOT NULL AND requested_slot IS NOT NULL) OR
        (status IN ('pending', 'rejected', 'missed_window', 'cancelled') AND requested_date IS NULL)
    )
);

-- Index for querying pending requests by tenant
CREATE INDEX desk_requests_tenant_idx ON desk_requests (tenant_id, status, priority DESC, created_at);

-- Index for querying by incident
CREATE INDEX desk_requests_incident_idx ON desk_requests (incident_id, status);

-- Trigger to update updated_at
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

-- Updated desk_cases view including desk request information
CREATE VIEW desk_cases AS
SELECT c.id, c.tenant_id, c.shipment_id, c.incident_id, c.language, c.owner_name,
       i.brand, i.reason_code, i.attempt_no, i.attempted_at, i.ingested_at, i.historical, c.is_evaluation,
       a.kind AS action_kind, a.status AS action_status,
       dr.id AS desk_request_id, dr.original_slot, dr.original_date,
       dr.requested_slot, dr.requested_date, dr.priority, dr.status AS request_status,
       dr.outcome,
       CASE
           WHEN p.opted_out THEN 'suppressed'
           WHEN s.active_incident_id IS DISTINCT FROM c.incident_id THEN 'superseded'
           WHEN a.status = 'acknowledged' AND dr.status IS NULL THEN 'resolved'
           WHEN a.status = 'acknowledged' AND dr.status = 'pending' THEN 'resolved_with_desk_request'
           WHEN a.status = 'acknowledged' AND dr.status IN ('approved', 'rejected') THEN
               CASE WHEN dr.outcome IS NOT NULL THEN 'resolved' ELSE 'resolved_with_outcome' END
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
LEFT JOIN tms_actions a ON a.id = c.action_id
LEFT JOIN desk_requests dr ON dr.tenant_id = c.tenant_id AND dr.incident_id = c.incident_id;
