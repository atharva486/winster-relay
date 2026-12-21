CREATE TABLE tms_actions (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    shipment_id uuid NOT NULL,
    incident_id uuid NOT NULL,
    proposal_revision integer NOT NULL CHECK (proposal_revision >= 0),
    owner_revision integer NOT NULL CHECK (owner_revision >= 0),
    kind text NOT NULL CHECK (kind IN ('reattempt', 'address_update', 'prepaid', 'rto', 'opt_out')),
    encrypted_body bytea NOT NULL,
    replay_window_seconds integer CHECK (replay_window_seconds > 0),
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'dispatching', 'acknowledged', 'rejected', 'reconcile')),
    available_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    first_dispatched_at timestamptz,
    lease_until timestamptz,
    claim_no integer NOT NULL DEFAULT 0,
    UNIQUE (tenant_id, incident_id, proposal_revision, kind),
    CHECK ((status = 'dispatching') = (lease_until IS NOT NULL))
);

CREATE UNIQUE INDEX tms_actions_one_open_shipment_write
    ON tms_actions (tenant_id, shipment_id)
    WHERE kind <> 'opt_out' AND status IN ('queued', 'dispatching', 'reconcile');

CREATE INDEX tms_actions_shipment ON tms_actions (tenant_id, shipment_id);
CREATE INDEX tms_actions_due ON tms_actions (available_at) WHERE status = 'queued';
CREATE INDEX tms_actions_expired ON tms_actions (lease_until) WHERE status = 'dispatching';

CREATE TABLE tms_action_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    action_id uuid NOT NULL REFERENCES tms_actions (id),
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    event text NOT NULL,
    claim_no integer NOT NULL
);

CREATE INDEX tms_action_events_timeline ON tms_action_events (action_id, id);
