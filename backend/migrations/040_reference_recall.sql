-- A reference batch pins, per isolated segment, the calibration traces that were
-- available when its first diagnosis was queued. Later supplemented references
-- never enter an existing batch; recalled references leave it as invalid members.
CREATE TABLE reference_batches (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    isolation_code text NOT NULL REFERENCES duct_isolations(code),
    reference_code text NOT NULL REFERENCES calibration_traces(code),
    queued_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (isolation_code, reference_code)
);
CREATE INDEX reference_batches_isolation ON reference_batches(isolation_code);

-- Mislabeled bench references are recalled, never physically deleted, so older
-- signed vouchers remain explainable.
ALTER TABLE calibration_traces
    ADD COLUMN recalled boolean NOT NULL DEFAULT false,
    ADD COLUMN recalled_at timestamptz,
    ADD COLUMN recall_reason text;

-- A finding stays on its single trace row (the repair/release foreign keys keep
-- pointing at it) but can be invalidated while a recompute is pending.
ALTER TABLE leakage_findings
    ADD COLUMN status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'invalid')),
    ADD COLUMN invalidated_at timestamptz,
    ADD COLUMN invalidated_reason text;
CREATE INDEX leakage_findings_status ON leakage_findings(trace_code) WHERE status = 'active';

-- Every replaced scoring is retained with the reference digest it was built on.
CREATE TABLE leakage_finding_versions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trace_code text NOT NULL REFERENCES pressure_traces(code),
    leakage boolean NOT NULL,
    leak_probability double precision NOT NULL CHECK (leak_probability BETWEEN 0 AND 1),
    hold_ratio double precision NOT NULL,
    reference_digest text NOT NULL CHECK (length(reference_digest) = 64),
    features jsonb NOT NULL,
    superseded_reason text NOT NULL,
    superseded_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX leakage_finding_versions_trace ON leakage_finding_versions(trace_code);
