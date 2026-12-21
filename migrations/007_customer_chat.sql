CREATE TABLE customer_chat_links (
    conversation_id uuid PRIMARY KEY REFERENCES conversations (id),
    token_digest bytea NOT NULL UNIQUE,
    expires_at timestamptz NOT NULL
);

CREATE TABLE customer_chat_turns (
    conversation_id uuid NOT NULL REFERENCES conversations (id),
    client_message_id uuid NOT NULL,
    request_digest bytea NOT NULL,
    action_id uuid REFERENCES tms_actions (id),
    silent boolean NOT NULL,
    sealed_pin_check bytea,
    PRIMARY KEY (conversation_id, client_message_id)
);
