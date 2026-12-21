CREATE TABLE ndr_shipments (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    awb_digest bytea NOT NULL,
    active_incident_id uuid,
    UNIQUE (tenant_id, awb_digest),
    UNIQUE (tenant_id, id)
);

CREATE TABLE ndr_incidents (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    shipment_id uuid NOT NULL,
    ndr_digest bytea NOT NULL,
    attempt_no integer NOT NULL CHECK (attempt_no > 0),
    attempted_at timestamptz NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    historical boolean NOT NULL,
    sealed_context bytea NOT NULL,
    UNIQUE (tenant_id, ndr_digest),
    UNIQUE (tenant_id, shipment_id, id),
    FOREIGN KEY (tenant_id, shipment_id) REFERENCES ndr_shipments (tenant_id, id)
);

ALTER TABLE ndr_shipments ADD FOREIGN KEY (tenant_id, id, active_incident_id)
    REFERENCES ndr_incidents (tenant_id, shipment_id, id);

CREATE INDEX ndr_incidents_order ON ndr_incidents (shipment_id, attempt_no DESC, attempted_at DESC);

CREATE TABLE ndr_poll_progress (
    tenant_id uuid NOT NULL,
    historical boolean NOT NULL,
    sealed_cursor bytea,
    PRIMARY KEY (tenant_id, historical)
);

ALTER TABLE tms_actions DROP CONSTRAINT tms_actions_status_check;
ALTER TABLE tms_actions ADD CHECK (
    status IN ('queued', 'dispatching', 'acknowledged', 'rejected', 'reconcile', 'cancelled')
);

-- Pre-intake rows have no verified shipment or incident. Keep them for review.
WITH held AS (
    UPDATE tms_actions
    SET status = 'reconcile', lease_until = NULL
    WHERE status IN ('queued', 'dispatching')
    RETURNING id, claim_no
)
INSERT INTO tms_action_events (action_id, event, claim_no)
SELECT id, 'intake_identity_unverified', claim_no FROM held;

ALTER TABLE tms_actions ADD FOREIGN KEY (tenant_id, shipment_id, incident_id)
    REFERENCES ndr_incidents (tenant_id, shipment_id, id) NOT VALID;
