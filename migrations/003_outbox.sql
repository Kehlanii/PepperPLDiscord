-- Rows without a deal were carried over from the old tables and have no message id.
CREATE TABLE deliveries (
    recipient TEXT NOT NULL,
    thread_id INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('waiting', 'sending', 'sent', 'expired')),
    deal TEXT,
    offered_at REAL,
    nonce TEXT,
    attempt_at REAL,
    message_id INTEGER,
    finished_at REAL,
    reason TEXT,
    PRIMARY KEY(recipient, thread_id),
    CHECK(deal IS NOT NULL OR state = 'sent'),
    CHECK(state != 'sent' OR message_id IS NOT NULL OR deal IS NULL),
    CHECK(state != 'sending' OR (nonce IS NOT NULL AND attempt_at IS NOT NULL))
);

CREATE INDEX idx_deliveries_open ON deliveries(recipient) WHERE state IN ('waiting', 'sending');

INSERT INTO deliveries (recipient, thread_id, state, deal, offered_at, message_id, finished_at)
SELECT
    'flights',
    thread_id_of(deal_id),
    'sent',
    NULL,
    CAST(strftime('%s', sent_at) AS REAL),
    NULL,
    CAST(strftime('%s', sent_at) AS REAL)
FROM sent_deals
WHERE thread_id_of(deal_id) IS NOT NULL
ORDER BY sent_at
ON CONFLICT(recipient, thread_id) DO NOTHING;

INSERT INTO deliveries (recipient, thread_id, state, deal, offered_at, message_id, finished_at)
SELECT
    'user:' || alerts.user_id,
    thread_id_of(alert_history.deal_id),
    'sent',
    NULL,
    CAST(strftime('%s', alert_history.seen_at) AS REAL),
    NULL,
    CAST(strftime('%s', alert_history.seen_at) AS REAL)
FROM alert_history
JOIN alerts ON alerts.id = alert_history.alert_id
WHERE thread_id_of(alert_history.deal_id) IS NOT NULL
ORDER BY alert_history.seen_at
ON CONFLICT(recipient, thread_id) DO NOTHING;

INSERT INTO deliveries (recipient, thread_id, state, deal, offered_at, message_id, finished_at)
SELECT
    'category:' || category_configs.id,
    thread_id_of(category_sent_deals.deal_id),
    'sent',
    NULL,
    CAST(strftime('%s', category_sent_deals.sent_at) AS REAL),
    NULL,
    CAST(strftime('%s', category_sent_deals.sent_at) AS REAL)
FROM category_sent_deals
JOIN category_configs ON category_configs.id = category_sent_deals.category_id
WHERE thread_id_of(category_sent_deals.deal_id) IS NOT NULL
ORDER BY category_sent_deals.sent_at
ON CONFLICT(recipient, thread_id) DO NOTHING;
