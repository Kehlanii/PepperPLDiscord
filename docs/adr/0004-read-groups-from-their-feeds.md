# Read groups from their own feeds, not from web pages

Pepper has a feed per group, `/rss/grupa/<slug>`: the 30 newest deals, same format as the main feed, allowed by robots.txt and readable from the host that gets 403 on every web page. Digests, previews and the group commands read it, and group web pages are not requested any more. This replaces the group page as an optional extra (0001) and words as the way to fill a digest (0003).

In the week of 28 December 2026 words found 30 of 30 deals of the components group and 22 of 25 of the flight group, but also 6 and 26 deals from outside. The flight digest keeps its words, because those extra deals are package holidays and wanted; the components digest has none.

## Considered Options

- **Words only.** Works for two groups with hand-made lists; every other digest stays empty while web pages are blocked.
- **Group feed first, web page for temperature.** One more blocked request a day and two code paths for a number nobody filters by.

## Consequences

- Digests show no temperature, and a minimum temperature cannot be set.
- A busy group passes 30 deals in about 14 hours, so the groups of active digests are also read every 3 hours and their deals kept.
- Only the hottest list (`p hot`) still needs a web page. No feed of the hottest deals was found.
- A deal Pepper files under another group does not reach a digest without words.
