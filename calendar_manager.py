"""Two-way primary-calendar sync. Reuse UUIDs on retries and ETags on edits."""

from datetime import datetime, timedelta
from threading import RLock
from uuid import uuid4

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from auth import credentials
from conflict_detector import stamp
from database import now, rows, transaction, zone

LOCK = RLock()


def iso(value):
    return datetime.fromisoformat(value).replace(tzinfo=zone()).isoformat()


def local(value):
    raw = value.get("dateTime", value.get("date"))
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return stamp(dt.astimezone(zone()).replace(tzinfo=None) if dt.tzinfo else dt)


def payload(e):
    def boundary(value):
        return {"date": value[:10]} if e["all_day"] else {"dateTime": iso(value)}

    return {
        "summary": e["title"],
        "location": e["location"] or "",
        "start": boundary(e["start"]),
        "end": boundary(e["end"]),
    }


def accept_remote(db, uid, r):
    gid = r["id"]
    existing = db.execute(
        "SELECT * FROM events WHERE user_id=? AND google_id=?", (uid, gid)
    ).fetchone()
    if r.get("status") == "cancelled":
        if existing:
            db.execute(
                "UPDATE events SET deleted=1,dirty=0 WHERE id=?", (existing["id"],)
            )
        return
    values = (
        r.get("summary") or "Untitled event",
        r.get("location", ""),
        local(r["start"]),
        local(r["end"]),
        int("date" in r["start"]),
        r.get("etag"),
    )
    if existing:
        if existing["start"] != values[2]:
            db.execute("DELETE FROM reminders WHERE event_id=?", (existing["id"],))
        db.execute(
            """UPDATE events SET title=?,location=?,start=?,end=?,all_day=?,etag=?,dirty=0,deleted=0
                   WHERE id=?""",
            (*values, existing["id"]),
        )
    else:
        db.execute(
            """INSERT INTO events(title,location,start,end,all_day,etag,user_id,google_id,id,kind,dirty)
                   VALUES(?,?,?,?,?,?,?,?,?,'Event',0)""",
            (*values, uid, gid, uuid4().hex),
        )


def sync(uid, api=None):
    messages = []
    with LOCK:
        if api is None:
            creds = credentials(uid)
            if not creds:
                return []
            api = build(
                "calendar", "v3", credentials=creds, cache_discovery=False
            ).events()
        for entry in rows(
            "SELECT id FROM events WHERE user_id=? AND dirty=1 ORDER BY deleted DESC",
            (uid,),
        ):
            # Serialize each local write with its network acknowledgement.
            with transaction() as db:
                e = db.execute(
                    "SELECT * FROM events WHERE id=? AND dirty=1", (entry["id"],)
                ).fetchone()
                if not e:
                    continue
                gid = e["google_id"] or e["id"]
                args = {"calendarId": "primary", "eventId": gid}
                try:
                    if e["deleted"]:
                        req = api.delete(**args)
                    elif e["google_id"]:
                        req = api.patch(**args, body=payload(e))
                    else:
                        req = api.insert(
                            calendarId="primary", body=dict(payload(e), id=gid)
                        )
                    if e["etag"]:
                        req.headers["If-Match"] = e["etag"]
                    r = req.execute() or {}
                except HttpError as err:
                    status = err.resp.status
                    if status == 409 and not e["google_id"]:
                        r = api.get(**args).execute()
                        if any(
                            (r.get(k) or "") != v
                            for k, v in payload(e).items()
                            if k in ("summary", "location")
                        ) or any(local(r[k]) != e[k] for k in ("start", "end")):
                            db.execute(
                                "UPDATE events SET google_id=? WHERE id=?",
                                (gid, e["id"]),
                            )
                            db.execute(
                                "INSERT OR IGNORE INTO sync_conflicts VALUES(?)",
                                (e["id"],),
                            )
                            messages.append("Concurrent changes: " + e["title"])
                            continue
                    elif status in (404, 410) and e["deleted"]:
                        r = {}
                    elif status in (404, 410, 412):
                        db.execute(
                            "INSERT OR IGNORE INTO sync_conflicts VALUES(?)", (e["id"],)
                        )
                        messages.append("Concurrent changes: " + e["title"])
                        continue
                    else:
                        raise
                db.execute("DELETE FROM sync_conflicts WHERE event_id=?", (e["id"],))
                db.execute(
                    "UPDATE events SET google_id=?,etag=?,dirty=0 WHERE id=?",
                    (gid, r.get("etag"), e["id"]),
                )
        lo = stamp(now() - timedelta(days=7))
        hi = stamp(now() + timedelta(days=120))
        token = None
        seen = set()
        while True:
            page = api.list(
                calendarId="primary",
                singleEvents=True,
                timeMin=iso(lo),
                timeMax=iso(hi),
                pageToken=token,
                maxResults=2500,
            ).execute()
            with transaction() as db:
                for r in page.get("items", []):
                    seen.add(r["id"])
                    e = db.execute(
                        "SELECT dirty,etag FROM events WHERE user_id=? AND google_id=?",
                        (uid, r["id"]),
                    ).fetchone()
                    if not e or (not e["dirty"] and e["etag"] != r.get("etag")):
                        accept_remote(db, uid, r)
            token = page.get("nextPageToken")
            if not token:
                break
        for e in rows(
            """SELECT * FROM events WHERE user_id=? AND google_id IS NOT NULL AND dirty=0
                      AND deleted=0 AND end>? AND start<?""",
            (uid, lo, hi),
        ):
            if e["google_id"] in seen:
                continue
            try:
                remote = api.get(calendarId="primary", eventId=e["google_id"]).execute()
            except HttpError as err:
                if err.resp.status not in (404, 410):
                    raise
                remote = {"id": e["google_id"], "status": "cancelled"}
            with transaction() as db:
                if (
                    db.execute(
                        "SELECT dirty FROM events WHERE id=?", (e["id"],)
                    ).fetchone()[0]
                    == 0
                ):
                    accept_remote(db, uid, remote)
    return messages


def take_google(uid, ident):
    """Explicit user choice for conflicting edits, including remote deletion."""
    with LOCK:
        api = build(
            "calendar", "v3", credentials=credentials(uid), cache_discovery=False
        ).events()
        for e in rows(
            "SELECT * FROM events JOIN sync_conflicts ON event_id=id WHERE user_id=? AND id=? AND dirty=1",
            (uid, ident),
        ):
            try:
                r = api.get(calendarId="primary", eventId=e["google_id"]).execute()
            except HttpError as err:
                if err.resp.status not in (404, 410):
                    raise
                r = {"id": e["google_id"], "status": "cancelled"}
            with transaction() as db:
                accept_remote(db, uid, r)
                db.execute("DELETE FROM sync_conflicts WHERE event_id=?", (ident,))
