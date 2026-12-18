CREATE TABLE authorities (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        text NOT NULL,
    cert_pem    text NOT NULL,
    key_enc     bytea NOT NULL,              -- encrypted with CERTMESH_MASTER_KEY
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE certificates (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    hostname        text NOT NULL UNIQUE,
    owner           text NOT NULL DEFAULT 'platform',
    environment     text NOT NULL DEFAULT 'production',
    pem             text NOT NULL,
    fingerprint     text NOT NULL,
    serial          text NOT NULL,
    issuer          text NOT NULL,
    key_algorithm   text NOT NULL,
    not_before      timestamptz NOT NULL,
    not_after       timestamptz NOT NULL,
    status          text NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','valid','expiring','critical','expired','invalid')),
    checks          jsonb NOT NULL DEFAULT '[]',
    auto_renew      boolean NOT NULL DEFAULT false,
    generation      integer NOT NULL DEFAULT 1,   -- bumped on every renewal
    last_checked_at timestamptz,
    next_check_at   timestamptz NOT NULL DEFAULT now(),
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX certificates_expiry ON certificates (not_after, id);
CREATE INDEX certificates_status ON certificates (status, not_after);
CREATE INDEX certificates_due ON certificates (next_check_at);

CREATE TABLE certificate_history (
    certificate_id  bigint NOT NULL REFERENCES certificates ON DELETE CASCADE,
    generation      integer NOT NULL,
    fingerprint     text NOT NULL,
    not_before      timestamptz NOT NULL,
    not_after       timestamptz NOT NULL,
    replaced_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (certificate_id, generation)
);

CREATE TABLE alerts (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    certificate_id  bigint NOT NULL REFERENCES certificates ON DELETE CASCADE,
    level           text NOT NULL,
    message         text NOT NULL,
    opened_at       timestamptz NOT NULL DEFAULT now(),
    acknowledged_at timestamptz,
    resolved_at     timestamptz
);
CREATE UNIQUE INDEX alerts_one_open ON alerts (certificate_id) WHERE resolved_at IS NULL;

CREATE TABLE configs (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name            text NOT NULL UNIQUE,
    description     text NOT NULL DEFAULT '',
    region          text,                     -- NULL targets every region
    current_version integer NOT NULL DEFAULT 0,
    updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE config_versions (
    config_id   bigint NOT NULL REFERENCES configs ON DELETE CASCADE,
    version     integer NOT NULL,
    content     jsonb NOT NULL,
    checksum    text NOT NULL,
    note        text NOT NULL DEFAULT '',
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (config_id, version)
);

CREATE TABLE nodes (
    id           text PRIMARY KEY,
    region       text NOT NULL,
    mode         text NOT NULL DEFAULT 'healthy' CHECK (mode IN ('healthy','flaky','offline')),
    health       text NOT NULL DEFAULT 'unknown' CHECK (health IN ('unknown','online','offline')),
    last_seen_at timestamptz,
    last_error   text
);

CREATE TABLE node_configs (
    node_id         text NOT NULL REFERENCES nodes ON DELETE CASCADE,
    config_id       bigint NOT NULL REFERENCES configs ON DELETE CASCADE,
    desired_version integer NOT NULL,
    applied_version integer NOT NULL DEFAULT 0,
    state           text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','synced','failed')),
    last_error      text,
    updated_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (node_id, config_id)
);
CREATE INDEX node_configs_unsynced ON node_configs (config_id) WHERE state <> 'synced';

-- Durable work queue. Postgres is the source of truth; Redis only wakes workers early.
CREATE TABLE jobs (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind         text NOT NULL,
    payload      jsonb NOT NULL,
    dedupe_key   text NOT NULL,
    subject      text NOT NULL DEFAULT '',
    state        text NOT NULL DEFAULT 'queued'
                 CHECK (state IN ('queued','running','succeeded','dead','superseded')),
    priority     smallint NOT NULL DEFAULT 5,
    attempts     integer NOT NULL DEFAULT 0,
    max_attempts integer NOT NULL,
    recoveries   integer NOT NULL DEFAULT 0,  -- times reclaimed from a lost worker
    run_at       timestamptz NOT NULL DEFAULT now(),
    leased_by    text,
    leased_until timestamptz,
    last_error   text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz
);
CREATE INDEX jobs_claim ON jobs (priority, run_at, id) WHERE state = 'queued';
CREATE INDEX jobs_leases ON jobs (leased_until) WHERE state = 'running';
CREATE INDEX jobs_finished ON jobs (finished_at) WHERE finished_at IS NOT NULL;
CREATE INDEX jobs_dead ON jobs (id) WHERE state = 'dead';
-- At most one *queued* job per subject. A running job does not block a new one, so a
-- change that lands mid-flight is never lost.
CREATE UNIQUE INDEX jobs_one_queued ON jobs (dedupe_key) WHERE state = 'queued';
CREATE INDEX jobs_by_key ON jobs (dedupe_key);

CREATE TABLE events (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind       text NOT NULL,
    subject    text NOT NULL,
    message    text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
