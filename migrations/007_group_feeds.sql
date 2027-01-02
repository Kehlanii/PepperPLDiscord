CREATE TABLE group_feeds (
    slug TEXT PRIMARY KEY,
    last_read REAL NOT NULL
);
CREATE TABLE group_deals (
    slug TEXT NOT NULL,
    thread_id INTEGER NOT NULL,
    PRIMARY KEY(slug, thread_id)
);
DELETE FROM notices WHERE source = 'pages';
-- without words this time never moved, and the first read would bring months of old deals
UPDATE digest_runs SET covered = NULL WHERE digest IN (
    SELECT 'category:' || id FROM category_configs
    WHERE words IS NULL AND slug NOT IN ('podzespoly-komputerowe', 'bilety-lotnicze')
);
