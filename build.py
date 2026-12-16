#!/usr/bin/env python3
"""Build free, self-updating .ics calendar feeds.

Sources
  - arkansasrazorbacks.com schedule pages (schema.org JSON-LD in the page HTML)
  - ESPN's public site API (NFL, NWSL, US national teams; TV info for Razorbacks)
  - Launch Library 2 (rocket launches)
  - PyEphem (moon phases, equinoxes, solstices) plus a fixed meteor-shower table

Outputs (in docs/, served by GitHub Pages)
  - <slug>.ics    one feed per calendar
  - state.json    last known version of every event (used to detect changes)
  - changes.json  log of moved / added / removed / cancelled events
  - status.json   per-feed health from the latest run
  - index.html    human-readable list of feeds

Design rule: a failed or suspicious fetch never overwrites a good feed.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

UTC = timezone.utc
CENTRAL = ZoneInfo("America/Chicago")
UA = "Mozilla/5.0 (compatible; personal-sports-calendar/1.0)"
ESPN = "https://site.api.espn.com/apis/site/v2/sports/"
RAZORBACKS = "https://arkansasrazorbacks.com/sports/{code}/schedule"
PAGES_HOST = "jscottramsey.github.io/sports-calendars"
LL2 = "https://ll.thespacedevs.com/2.2.0/launch/upcoming/?limit=100&mode=list&format=json"

# slug, calendar name, kind, config
FEEDS = [
    ("arkansas-football", "Razorbacks Football", "razorbacks",
     dict(code="m-footbl", icon="🏈", hours=3.5, espn="football/college-football/teams/8")),
    ("arkansas-mbb", "Razorbacks Men's Basketball", "razorbacks",
     dict(code="m-baskbl", icon="🏀", hours=2, espn="basketball/mens-college-basketball/teams/8")),
    ("arkansas-wbb", "Razorbacks Women's Basketball", "razorbacks",
     dict(code="w-baskbl", icon="🏀", tag="(W) ", hours=2, espn="basketball/womens-college-basketball/teams/8")),
    ("arkansas-baseball", "Razorbacks Baseball", "razorbacks",
     dict(code="m-basebl", icon="⚾", hours=3, espn="baseball/college-baseball/teams/58")),
    ("arkansas-softball", "Razorbacks Softball", "razorbacks",
     dict(code="w-softbl", icon="🥎", hours=2, espn="baseball/college-softball/teams/470")),
    ("arkansas-soccer", "Razorbacks Soccer", "razorbacks",
     dict(code="w-soccer", icon="⚽", hours=2, espn="soccer/usa.ncaa.w.1/teams/20495")),
    ("arkansas-gymnastics", "Razorbacks Gymnastics", "razorbacks",
     dict(code="w-gym", icon="🤸", hours=2)),
    ("giants", "New York Giants", "espn", dict(path="football/nfl/teams/19", icon="🏈", hours=3.25)),
    ("chiefs", "Kansas City Chiefs", "espn", dict(path="football/nfl/teams/12", icon="🏈", hours=3.25)),
    ("kc-current", "Kansas City Current", "espn",
     dict(path="soccer/usa.nwsl/teams/20907", icon="⚽", hours=2, fixture=True)),
    ("usmnt", "USMNT", "espn", dict(path="soccer/all/teams/660", icon="⚽", hours=2, fixture=True)),
    ("uswnt", "USWNT", "espn", dict(path="soccer/all/teams/2765", icon="⚽", hours=2, fixture=True)),
    ("rocket-launches", "Rocket Launches", "launches", dict(days=60)),
    ("moon-astro", "Moon & Astro", "astro", {}),
]

FIXTURES: Path | None = None


def fetch(url: str) -> str:
    if FIXTURES is not None:
        name = re.sub(r"[^A-Za-z0-9]+", "_", url.split("://", 1)[1]).strip("_")
        p = FIXTURES / name
        if not p.exists():
            raise FileNotFoundError(f"no fixture for {url} ({name})")
        return p.read_text(encoding="utf-8")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code in (400, 404):
                raise  # a real "no such season", not a hiccup
            last = e
        except Exception as e:
            last = e
        time.sleep(4 * (attempt + 1))
    raise last


def parse_iso(s: str) -> datetime:
    s = s.strip().replace("Z", "+00:00")
    s = re.sub(r"\.(\d{6})\d*", r".\1", s)
    if re.search(r"T\d\d:\d\d[+-]", s):  # ESPN: 2026-12-20T18:00+00:00 (no seconds)
        s = re.sub(r"(T\d\d:\d\d)([+-])", r"\1:00\2", s)
    d = datetime.fromisoformat(s)
    return (d if d.tzinfo else d.replace(tzinfo=UTC)).astimezone(UTC)


def ev(uid, summary, start, *, allday=False, end=None, location="", desc="", status=""):
    """Normalised event. start/end are UTC datetimes, or dates when allday."""
    return dict(uid=uid, summary=summary, allday=allday,
                start=start.isoformat(), end=end.isoformat() if end else None,
                location=location or "", desc=desc or "", status=status or "")


# ------------------------------------------------------------------ sources

def espn_events(path: str, fixture: bool = False) -> list[dict]:
    """Raw ESPN events for a team, merged across the seasons ESPN will serve."""
    year = datetime.now(UTC).year
    seen: dict[str, dict] = {}
    ok = False
    errors = []
    for q in ("", f"season={year}", f"season={year + 1}"):
        params = "&".join(x for x in (q, "fixture=true" if fixture else "") if x)
        url = f"{ESPN}{path}/schedule" + (f"?{params}" if params else "")
        try:
            data = json.loads(fetch(url))
            ok = True
        except Exception as e:  # one season failing is normal
            errors.append(f"{url}: {e}")
            continue
        for e in data.get("events") or []:
            seen[str(e.get("id"))] = e
    if not ok:
        raise RuntimeError("; ".join(errors))
    return list(seen.values())


def espn_tv(comp: dict) -> str:
    names = []
    for b in comp.get("broadcasts") or []:
        n = (b.get("media") or {}).get("shortName") or ""
        if n and n not in names:
            names.append(n)
    return "/".join(names)


def build_espn(slug: str, cfg: dict) -> list[dict]:
    out = []
    for e in espn_events(cfg["path"], cfg.get("fixture", False)):
        comp = (e.get("competitions") or [{}])[0]
        start = parse_iso(e["date"])
        st = ((comp.get("status") or {}).get("type") or {})
        state = st.get("name", "")
        status = ""
        if "POSTPONED" in state:
            status = "POSTPONED"
        elif "CANCEL" in state:
            status = "CANCELLED"
        venue = comp.get("venue") or {}
        addr = venue.get("address") or {}
        loc = ", ".join(x for x in (venue.get("fullName"), addr.get("city"), addr.get("state") or addr.get("country")) if x)
        lines = []
        tv = espn_tv(comp)
        if tv:
            lines.append(f"TV: {tv}")
        if st.get("completed"):
            sc = []
            for c in comp.get("competitors") or []:
                s = c.get("score")
                s = s.get("displayValue") if isinstance(s, dict) else s
                sc.append(f"{(c.get('team') or {}).get('displayName', '?')} {s}")
            if sc:
                lines.append("Final: " + ", ".join(sc))
        league = (e.get("league") or {}).get("name") or (e.get("seasonType") or {}).get("name")
        if league:
            lines.append(str(league))
        summary = f"{cfg['icon']} {e.get('name') or e.get('shortName')}"
        if status:
            summary = f"{status}: {summary}"
        tba = comp.get("timeValid") is False
        if tba:
            # ESPN parks TBD games at midnight Eastern; use the Eastern date.
            d = start.astimezone(ZoneInfo("America/New_York")).date()
            lines.insert(0, "Time TBD")
            out.append(ev(f"espn-{e['id']}@{slug}", summary + " (time TBD)", d, allday=True,
                          location=loc, desc="\n".join(lines), status=status))
        else:
            out.append(ev(f"espn-{e['id']}@{slug}", summary, start,
                          end=start + timedelta(hours=cfg["hours"]),
                          location=loc, desc="\n".join(lines), status=status))
    return out


LD_RE = re.compile(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", re.S | re.I)


def jsonld_events(page: str) -> list[dict]:
    found = []
    for m in LD_RE.finditer(page):
        try:
            j = json.loads(html.unescape(m.group(1)) if "&quot;" in m.group(1) else m.group(1))
        except Exception:
            continue
        items = j if isinstance(j, list) else j.get("@graph", [j])
        found += [x for x in items if isinstance(x, dict) and "Event" in str(x.get("@type"))]
    return found


def build_razorbacks(slug: str, cfg: dict) -> list[dict]:
    for attempt in range(3):  # the site occasionally serves a page shell without the data block
        page = fetch(RAZORBACKS.format(code=cfg["code"]))
        raw = jsonld_events(page)
        if raw or FIXTURES is not None:
            break
        time.sleep(6 * (attempt + 1))
    if not raw and "ld+json" not in page:
        raise RuntimeError(f"schedule page had no JSON-LD block after 3 tries ({len(page)} bytes; site layout changed?)")

    # Optional TV info from ESPN, matched on the Central-time calendar date.
    tv_by_date: dict[str, list[tuple[datetime, str]]] = {}
    if cfg.get("espn"):
        try:
            for e in espn_events(cfg["espn"]):
                comp = (e.get("competitions") or [{}])[0]
                t = parse_iso(e["date"])
                tv_by_date.setdefault(t.astimezone(CENTRAL).date().isoformat(), []).append((t, espn_tv(comp)))
        except Exception as e:
            print(f"  [{slug}] ESPN TV lookup skipped: {e}", file=sys.stderr)

    rows = []
    for x in raw:
        sched = x.get("eventSchedule") or {}
        start = parse_iso(x["startDate"])
        day = sched.get("startDate") or start.astimezone(CENTRAL).date().isoformat()
        tba = (sched.get("startTime") or "") in ("", "00:00:00")
        rows.append((start, day, tba, x, sched))
    rows.sort(key=lambda r: (r[0], r[3].get("name", "")))

    out, seen = [], {}
    for start, day, tba, x, sched in rows:
        name = re.sub(r"\s+", " ", (x.get("name") or "").strip())
        # Poll rankings ("#20 Utah") change weekly; keep them out of the id so the event stays the same event.
        base = re.sub(r"#\d+\s*", "", name)
        n = seen[base] = seen.get(base, 0) + 1
        key = hashlib.sha1(f"{base}#{n}".encode()).hexdigest()[:12]
        est = (x.get("eventStatus") or "")
        status = "POSTPONED" if "Postponed" in est else "CANCELLED" if "Cancel" in est else ""
        loc = ((x.get("location") or {}).get("name") or "").strip()
        summary = f"{cfg['icon']} {cfg.get('tag', '')}{name}"
        if status:
            summary = f"{status}: {summary}"
        lines = []
        if tba:
            lines.append("Time TBA")
            d0 = date.fromisoformat(day)
            end_day = sched.get("endDate")
            d1 = date.fromisoformat(end_day) + timedelta(days=1) if end_day and end_day > day else None
            out.append(ev(f"{key}@{slug}", summary + " (time TBA)", d0, allday=True, end=d1,
                          location=loc, desc="\n".join(lines), status=status))
        else:
            cands = tv_by_date.get(start.astimezone(CENTRAL).date().isoformat(), [])
            if len(cands) == 1 and cands[0][1]:
                lines.append(f"TV: {cands[0][1]}")
            out.append(ev(f"{key}@{slug}", summary, start, end=start + timedelta(hours=cfg["hours"]),
                          location=loc, desc="\n".join(lines), status=status))
    return out


def build_launches(slug: str, cfg: dict) -> list[dict]:
    data = json.loads(fetch(LL2))
    horizon = datetime.now(UTC) + timedelta(days=cfg["days"])
    out = []
    for r in data.get("results") or []:
        net = parse_iso(r["net"])
        prec = (r.get("net_precision") or {}).get("id")
        if net > horizon or prec is None or prec > 3:
            continue  # too far out, or date only known to the week/month
        st = (r.get("status") or {})
        desc = "\n".join(x for x in (
            f"Status: {st.get('name')}" if st.get("name") else "",
            f"Provider: {r.get('lsp_name')}" if r.get("lsp_name") else "",
            f"Mission type: {r.get('mission_type')}" if r.get("mission_type") else "",
            f"Orbit: {r.get('orbit')}" if isinstance(r.get("orbit"), str) else "",
        ) if x)
        loc = ", ".join(x for x in (r.get("pad"), r.get("location")) if isinstance(x, str) and x)
        summary = f"🚀 {r['name']}"
        if prec == 3:
            out.append(ev(f"ll2-{r['id']}@{slug}", summary + " (time TBD)", net.date(), allday=True,
                          location=loc, desc=desc))
        else:
            out.append(ev(f"ll2-{r['id']}@{slug}", summary, net, end=net + timedelta(minutes=30),
                          location=loc, desc=desc))
    return out


# (name, month, day of peak night, note). Peaks drift by up to a day year to year.
SHOWERS = [
    ("Quadrantids", 1, 3, "Short, sharp peak before dawn. Up to ~100/hr in a dark sky."),
    ("Lyrids", 4, 22, "Modest shower, ~15-20/hr, best after midnight."),
    ("Eta Aquariids", 5, 5, "Debris from Halley's Comet. Best in the hour before dawn."),
    ("Southern Delta Aquariids", 7, 30, "Faint, steady shower. Best after midnight."),
    ("Perseids", 8, 12, "The summer classic, 50-100/hr at peak. Best after midnight."),
    ("Orionids", 10, 21, "Halley's Comet again, ~20/hr. Best after midnight."),
    ("Leonids", 11, 17, "Fast meteors, ~15/hr. Best after midnight."),
    ("Geminids", 12, 13, "Often the year's best, 100+/hr. Good from mid-evening on."),
    ("Ursids", 12, 22, "Minor shower around the solstice, ~10/hr."),
]


def build_astro(slug: str, cfg: dict) -> list[dict]:
    import ephem  # PyEphem

    now = datetime.now(UTC)
    lo, hi = now - timedelta(days=45), now + timedelta(days=400)
    out = []
    phases = [("🌑 New Moon", ephem.next_new_moon), ("🌓 First Quarter Moon", ephem.next_first_quarter_moon),
              ("🌕 Full Moon", ephem.next_full_moon), ("🌗 Third Quarter Moon", ephem.next_last_quarter_moon)]
    for label, fn in phases:
        t = lo
        while True:
            t = ephem.Date(fn(ephem.Date(t))).datetime().replace(tzinfo=UTC)
            if t > hi:
                break
            t = t.replace(second=0, microsecond=0)
            out.append(ev(f"{label.split(' ', 1)[1].replace(' ', '-').lower()}-{t:%Y%m%d}@{slug}", label, t, end=t))
            t += timedelta(days=1)
    seasons = [("🌱 March Equinox", ephem.next_vernal_equinox), ("☀️ June Solstice", ephem.next_summer_solstice),
               ("🍂 September Equinox", ephem.next_autumnal_equinox), ("❄️ December Solstice", ephem.next_winter_solstice)]
    for label, fn in seasons:
        t = lo
        while True:
            t = ephem.Date(fn(ephem.Date(t))).datetime().replace(tzinfo=UTC)
            if t > hi:
                break
            t = t.replace(second=0, microsecond=0)
            out.append(ev(f"season-{t:%Y%m}@{slug}", label, t, end=t))
            t += timedelta(days=5)
    for y in (now.year - 1, now.year, now.year + 1):
        for name, m, d, note in SHOWERS:
            d0 = date(y, m, d)
            if lo.date() <= d0 <= hi.date():
                out.append(ev(f"shower-{name.replace(' ', '-').lower()}-{y}@{slug}", f"☄️ {name} meteor shower peak",
                              d0, allday=True, end=d0 + timedelta(days=2),
                              desc=f"{note}\nPeak is the night of {d0:%b} {d0.day} into the next morning (approximate; "
                                   "the exact peak shifts by up to a day each year)."))
    return out


BUILDERS = dict(espn=build_espn, razorbacks=build_razorbacks, launches=build_launches, astro=build_astro)

# ---------------------------------------------------------------------- ICS

def esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def fold(line: str) -> str:
    b = line.encode("utf-8")
    if len(b) <= 75:
        return line
    parts, cur = [], b""
    for ch in line:
        c = ch.encode("utf-8")
        if len(cur) + len(c) > (75 if not parts else 74):
            parts.append(cur)
            cur = b""
        cur += c
    parts.append(cur)
    return "\r\n ".join(p.decode("utf-8") for p in parts)


def stamp(s: str) -> str:
    return datetime.fromisoformat(s).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def to_ics(name: str, events: list[dict], meta: dict) -> str:
    L = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//personal-sports-calendar//EN", "CALSCALE:GREGORIAN",
         "METHOD:PUBLISH", f"X-WR-CALNAME:{esc(name)}", "X-WR-TIMEZONE:America/Chicago",
         "REFRESH-INTERVAL;VALUE=DURATION:PT4H", "X-PUBLISHED-TTL:PT4H"]
    for e in sorted(events, key=lambda x: (x["start"], x["uid"])):
        m = meta.get(e["uid"], {})
        L += ["BEGIN:VEVENT", f"UID:{e['uid']}", f"DTSTAMP:{stamp(m.get('modified') or e['start'] + ('T00:00:00+00:00' if e['allday'] else ''))}",
              f"SEQUENCE:{m.get('seq', 0)}"]
        if e["allday"]:
            d0 = date.fromisoformat(e["start"])
            d1 = date.fromisoformat(e["end"]) if e["end"] else d0 + timedelta(days=1)
            L += [f"DTSTART;VALUE=DATE:{d0:%Y%m%d}", f"DTEND;VALUE=DATE:{d1:%Y%m%d}"]
        else:
            L += [f"DTSTART:{stamp(e['start'])}", f"DTEND:{stamp(e['end'] or e['start'])}"]
        L.append(f"SUMMARY:{esc(e['summary'])}")
        if e["location"]:
            L.append(f"LOCATION:{esc(e['location'])}")
        if e["desc"]:
            L.append(f"DESCRIPTION:{esc(e['desc'])}")
        if e["status"] == "CANCELLED":
            L.append("STATUS:CANCELLED")
        L += ["TRANSP:TRANSPARENT", "END:VEVENT"]
    L.append("END:VCALENDAR")
    return "\r\n".join(fold(x) for x in L) + "\r\n"


# ------------------------------------------------------------------ changes

def when(e: dict) -> str:
    if e["allday"]:
        d = date.fromisoformat(e["start"])
        return f"{d:%a %b} {d.day}, {d.year} (time TBD)"
    t = datetime.fromisoformat(e["start"]).astimezone(CENTRAL)
    return f"{t:%a %b} {t.day}, {t.year} {t:%I:%M %p}".replace(" 0", " ") + " CT"


def is_future(e: dict, now: datetime) -> bool:
    if e["allday"]:
        return date.fromisoformat(e["start"]) >= now.astimezone(CENTRAL).date()
    return datetime.fromisoformat(e["start"]) > now


def diff(slug: str, name: str, old: dict, new: list[dict], now: datetime, track: bool) -> list[dict]:
    """Compare stored events with fresh ones. Returns change records."""
    out = []
    newmap = {e["uid"]: e for e in new}

    def rec(kind, e, was="", now_=""):
        out.append(dict(detected=now.isoformat(timespec="seconds"), feed=slug, calendar=name, type=kind,
                        event=e["summary"], was=was, now=now_))

    for uid, e in newmap.items():
        o = old.get(uid)
        if o is None:
            if old and track and is_future(e, now):
                rec("added", e, "", when(e))
            continue
        if not (is_future(o, now) or is_future(e, now)):
            continue
        if e["status"] != o.get("status", "") and e["status"]:
            rec(e["status"].lower(), e, when(o), when(e))
        elif (e["start"], e["allday"]) != (o["start"], o["allday"]):
            kind = "time set" if o["allday"] and not e["allday"] and o["start"][:10] == \
                datetime.fromisoformat(e["start"]).astimezone(CENTRAL).date().isoformat() else "moved"
            rec(kind, e, when(o), when(e))
    if track:
        for uid, o in old.items():
            if uid not in newmap and is_future(o, now):
                rec("removed", o, when(o), "")
    return out


def main() -> int:
    global FIXTURES
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="docs")
    ap.add_argument("--fixtures", help="read saved responses from this folder instead of the network (tests)")
    ap.add_argument("--only", help="comma-separated feed slugs")
    a = ap.parse_args()
    if a.fixtures:
        FIXTURES = Path(a.fixtures)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    def load(p, default):
        try:
            return json.loads((out / p).read_text(encoding="utf-8"))
        except Exception:
            return default

    state = load("state.json", {})      # slug -> uid -> event (+ seq, modified)
    changes = load("changes.json", [])
    status = load("status.json", {}).get("feeds", {})
    now = datetime.now(UTC)
    only = set(a.only.split(",")) if a.only else None
    failures = 0

    for slug, name, kind, cfg in FEEDS:
        if only and slug not in only:
            continue
        old = state.get(slug, {})
        try:
            events = BUILDERS[kind](slug, cfg)
            uids = [e["uid"] for e in events]
            if len(set(uids)) != len(uids):
                raise RuntimeError("duplicate event ids")
            old_future = sum(1 for o in old.values() if is_future(o, now))
            if not events and old_future:
                raise RuntimeError(f"source returned 0 events but {old_future} upcoming were known; keeping previous feed")
            if old_future >= 6 and sum(1 for e in events if is_future(e, now)) < old_future / 2:
                raise RuntimeError("more than half of the upcoming events vanished at once; keeping previous feed")
        except Exception as e:
            failures += 1
            prev = status.get(slug, {})
            status[slug] = dict(name=name, ok=False, error=str(e)[:300], events=len(old),
                                last_good=prev.get("last_good"), checked=now.isoformat(timespec="seconds"))
            print(f"FAIL {slug}: {e}", file=sys.stderr)
            continue

        # Launch lists and astronomy churn by nature; only log moves/cancellations there, not adds/removes.
        track = kind in ("espn", "razorbacks")
        found = diff(slug, name, old, events, now, track)
        changes += found
        fresh = {}
        for e in events:
            o = old.get(e["uid"])
            core = {k: e[k] for k in ("summary", "allday", "start", "end", "location", "desc", "status")}
            if o and all(o.get(k) == v for k, v in core.items()):
                seq, mod = o.get("seq", 0), o.get("modified")
            else:
                seq, mod = (o.get("seq", 0) + 1 if o else 0), now.isoformat(timespec="seconds")
            fresh[e["uid"]] = dict(e, seq=seq, modified=mod)
        state[slug] = fresh
        (out / f"{slug}.ics").write_text(to_ics(name, events, fresh), encoding="utf-8", newline="")
        upcoming = sum(1 for e in events if is_future(e, now))
        status[slug] = dict(name=name, ok=True, events=len(events), upcoming=upcoming,
                            last_good=now.isoformat(timespec="seconds"), checked=now.isoformat(timespec="seconds"))
        print(f"ok   {slug}: {len(events)} events, {upcoming} upcoming, {len(found)} changes")

    changes = changes[-300:]
    (out / "state.json").write_text(json.dumps(state, ensure_ascii=False, sort_keys=True, indent=0), encoding="utf-8")
    (out / "changes.json").write_text(json.dumps(changes, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "status.json").write_text(json.dumps(dict(generated=now.isoformat(timespec="seconds"), feeds=status),
                                                ensure_ascii=False, indent=1), encoding="utf-8")
    rows = "".join(
        f"<tr><td>{html.escape(s.get('name', k))}</td><td><a href='{k}.ics'>{k}.ics</a> · "
        f"<a href='https://calendar.google.com/calendar/r?cid=webcal://{PAGES_HOST}/{k}.ics'>add to Google</a></td>"
        f"<td>{'ok' if s.get('ok') else 'ERROR: ' + html.escape(s.get('error', ''))}</td>"
        f"<td>{s.get('upcoming', '')}</td></tr>" for k, s in status.items())
    recent = "".join(
        f"<li>{html.escape(c['detected'][:10])} · {html.escape(c['calendar'])} · <b>{html.escape(c['type'])}</b> · "
        f"{html.escape(c['event'])} · {html.escape(c['was'])} → {html.escape(c['now'])}</li>" for c in reversed(changes[-40:]))
    (out / "index.html").write_text(
        "<!doctype html><meta charset='utf-8'><meta name='robots' content='noindex'><title>Calendar feeds</title>"
        "<style>body{font:15px system-ui;max-width:760px;margin:2rem auto;padding:0 1rem}td,th{padding:.3rem .6rem;"
        "text-align:left;border-bottom:1px solid #ddd}</style><h1>Calendar feeds</h1>"
        f"<p>Last build: {now:%Y-%m-%d %H:%M} UTC</p><table><tr><th>Calendar</th><th>Feed</th><th>Status</th>"
        f"<th>Upcoming</th></tr>{rows}</table><h2>Recent changes</h2><ul>{recent or '<li>None yet</li>'}</ul>",
        encoding="utf-8")
    # Exit non-zero only if everything failed, so one flaky source doesn't block publishing the rest.
    return 1 if failures and failures == len([f for f in FEEDS if not only or f[0] in only]) else 0


if __name__ == "__main__":
    sys.exit(main())
