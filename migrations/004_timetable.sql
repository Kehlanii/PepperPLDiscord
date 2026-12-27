CREATE TABLE digest_runs (
    digest TEXT PRIMARY KEY,
    schedule TEXT NOT NULL,
    next_run REAL NOT NULL,
    progress TEXT,
    covered REAL
);
