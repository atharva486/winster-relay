ALTER TABLE conversations
    ADD COLUMN proposal_kind text NOT NULL DEFAULT 'reattempt'
        CHECK (proposal_kind IN ('reattempt', 'address_update', 'prepaid', 'rto')),
    ADD COLUMN sealed_address_draft bytea;
