CREATE TABLE feed_deals (
    thread_id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    link TEXT NOT NULL,
    posted_at REAL NOT NULL,
    price REAL,
    merchant TEXT,
    description TEXT NOT NULL,
    picture TEXT,
    category TEXT,
    seen_at REAL NOT NULL
);

CREATE INDEX idx_feed_deals_posted_at ON feed_deals(posted_at);
CREATE INDEX idx_feed_deals_seen_at ON feed_deals(seen_at);

CREATE TABLE source_state (
    source TEXT PRIMARY KEY,
    state TEXT NOT NULL CHECK(state IN ('ok', 'blocked', 'unreadable', 'down')),
    since REAL NOT NULL,
    failures INTEGER NOT NULL,
    next_attempt REAL,
    last_attempt REAL NOT NULL,
    last_read REAL
);
