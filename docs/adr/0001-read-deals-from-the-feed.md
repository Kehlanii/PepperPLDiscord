# Read deals from the feed, with group pages as an optional extra

_Group pages: replaced by 0004._

Since 15 December 2026 Pepper answers the production host with 403 on every HTML page, and its robots.txt disallows `/search`, which alerts depended on. The RSS feed is allowed and answered that host, so every deal is discovered there; a group page is read only when a digest is due or a command asks for it, and Pepper allows it, to add temperature and deals the words miss.

## Considered Options

- **Keep reading HTML pages.** The bot stays silent until the block is lifted, and alerts keep using a disallowed address.
- **Feed only.** Simplest, but temperature never comes back and digests rest on words alone.
- **Get around the block.** Rejected: a refusal is respected, asked again ever more rarely, and reported to the owner.

## Consequences

- Alerts have no temperature threshold. They go out as soon as a title matches.
- The feed holds 30 deals. In a 10.4 hour recording (25 December 2026) each covered at least 86 minutes, so polling every 15 minutes left no gap. A busy working day was not recorded.
- Deals usually appear a median 9.5 minutes after posting, but the slowest took 130 and some enter behind newer ones. New deals are found by thread id, never by "newer than the last one".
- Whether the feed omits deals that group pages show is unknown.
- The search command looks through the feed's deals the bot kept, 14 days back. It cannot find anything older or never seen in the feed.
