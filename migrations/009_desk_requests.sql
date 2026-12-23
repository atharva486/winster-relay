-- Desk request tracking for confirmed-booking changes
-- Section 4: Confirmed-booking change policy

CREATE TABLE desk_requests (
    id uuid PRIMARY KEY DEFAULT uuid_generate_v4(),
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
