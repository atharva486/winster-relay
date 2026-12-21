CREATE TABLE conversation_tenants (
    id uuid PRIMARY KEY,
    sealed_tms_key bytea NOT NULL
);

CREATE TABLE contact_preferences (
    tenant_id uuid NOT NULL REFERENCES conversation_tenants (id),
    contact_digest bytea NOT NULL,
    opted_out boolean NOT NULL DEFAULT false,
    opt_out_action_id uuid REFERENCES tms_actions (id),
    PRIMARY KEY (tenant_id, contact_digest)
);

CREATE TABLE conversations (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    shipment_id uuid NOT NULL,
    incident_id uuid NOT NULL,
    contact_digest bytea,
    language text NOT NULL CHECK (language IN ('en', 'hi', 'hinglish', 'ta')),
    proposal_date date,
    proposal_slot text CHECK (proposal_slot IN ('morning', 'afternoon', 'evening')),
    proposal_revision integer NOT NULL DEFAULT 0,
    clarification_count integer NOT NULL DEFAULT 0,
    awaiting_confirmation boolean NOT NULL DEFAULT false,
    action_id uuid REFERENCES tms_actions (id),
    handoff boolean NOT NULL DEFAULT false,
    UNIQUE (tenant_id, incident_id),
    FOREIGN KEY (tenant_id, shipment_id, incident_id)
        REFERENCES ndr_incidents (tenant_id, shipment_id, id),
    FOREIGN KEY (tenant_id, contact_digest) REFERENCES contact_preferences (tenant_id, contact_digest)
);

CREATE INDEX conversations_contact ON conversations (tenant_id, contact_digest);

CREATE TABLE conversation_messages (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversation_id uuid NOT NULL REFERENCES conversations (id),
    role text NOT NULL CHECK (role IN ('opener', 'customer', 'agent', 'receipt')),
    sealed_text bytea NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX conversation_messages_sequence ON conversation_messages (conversation_id, id);
CREATE UNIQUE INDEX conversation_messages_one_opener ON conversation_messages (conversation_id)
    WHERE role = 'opener';
CREATE UNIQUE INDEX conversation_messages_one_receipt ON conversation_messages (conversation_id)
    WHERE role = 'receipt';
