# sports-calendars

Free, self-updating calendar feeds, rebuilt every 4 hours by GitHub Actions and served by GitHub Pages.
Replaces a paid Stanza subscription.

| Calendar | Feed file | Source |
|---|---|---|
| Razorbacks Football / Men's Basketball / Women's Basketball / Baseball / Softball / Soccer / Gymnastics | `arkansas-*.ics` | arkansasrazorbacks.com schedule pages (official), TV from ESPN |
| New York Giants, Kansas City Chiefs | `giants.ics`, `chiefs.ics` | ESPN |
| Kansas City Current, USMNT, USWNT | `kc-current.ics`, `usmnt.ics`, `uswnt.ics` | ESPN |
| Rocket Launches (next 60 days) | `rocket-launches.ics` | Launch Library 2 |
| Moon & Astro | `moon-astro.ics` | Computed (PyEphem) + meteor shower table |

Feed URL pattern: `https://<user>.github.io/sports-calendars/<file>.ics`
Subscribe in Google Calendar: Other calendars → + → From URL.

## How it works

`build.py` fetches each source, writes one `.ics` per calendar into `docs/`, and compares against
`docs/state.json`. Any upcoming game that moved, was cancelled, added or removed is appended to
`docs/changes.json`. `docs/status.json` records per-feed health. A failed or suspicious fetch
(zero events, or half the schedule vanishing) keeps the previous feed instead of publishing a broken one.

## Add or remove a team

Edit the `FEEDS` list at the top of `build.py`. ESPN team paths look like
`football/nfl/teams/19`; Razorback sport codes are the ones in the official site's URLs (`m-basebl`, `w-gym`).

## Known limits

- Google Calendar refreshes subscribed feeds on its own schedule, usually every 12 to 24 hours.
- Razorback game ids are derived from the opponent name and order, so a renamed opponent shows up as removed + added.
- Meteor shower peak dates are approximate.
- GitHub pauses scheduled workflows after 60 days without repository activity; the bot's own commits normally prevent this.
