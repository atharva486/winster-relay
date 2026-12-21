CREATE TABLE tms_quota_keys (
    key_digest bytea PRIMARY KEY
);

CREATE TABLE tms_quota_requests (
    key_digest bytea NOT NULL REFERENCES tms_quota_keys (key_digest),
    reserved_at timestamptz NOT NULL,
    background boolean NOT NULL
);

CREATE INDEX tms_quota_requests_window ON tms_quota_requests (key_digest, reserved_at);
