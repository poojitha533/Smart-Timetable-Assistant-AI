import base64
from email.message import EmailMessage

from googleapiclient.discovery import build

from auth import credentials
from conflict_detector import stamp
from database import now, transaction


def generate(uid, clock=None):
    current = stamp(clock or now())
    with transaction() as db:
        db.execute(
            """INSERT OR IGNORE INTO reminders(event_id,due)
        SELECT e.id,strftime('%Y-%m-%dT%H:%M',e.start,'-' || e.lead || ' minutes') AS due_at
        FROM events e LEFT JOIN assignments a ON a.event_id=e.id WHERE user_id=? AND deleted=0
        AND coalesce(a.status,'')!='Completed' AND due_at<=? AND e.start>=?""",
            (uid, current, current),
        )


def email_pending(uid, address):
    if not address or "\n" in address or "@" not in address:
        raise ValueError("Enter a valid email address.")
    api = build("gmail", "v1", credentials=credentials(uid), cache_discovery=False)
    with transaction() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS email_claims(event_id TEXT REFERENCES events,due TEXT,
                   PRIMARY KEY(event_id,due))""")
        items = list(
            db.execute(
                """SELECT r.*,e.title,e.start FROM reminders r JOIN events e ON e.id=r.event_id
          LEFT JOIN assignments a ON a.event_id=e.id WHERE e.user_id=? AND e.deleted=0 AND e.start>=?
          AND coalesce(a.status,'')!='Completed' AND NOT EXISTS(SELECT 1 FROM email_claims c
          WHERE c.event_id=r.event_id AND c.due=r.due)""",
                (uid, stamp(now())),
            )
        )
    for item in items:
        with transaction() as db:
            claimed = db.execute(
                "INSERT OR IGNORE INTO email_claims VALUES(?,?)",
                (item["event_id"], item["due"]),
            ).rowcount
        if claimed:
            message = EmailMessage()
            message["To"] = address
            message["Subject"] = "Timetable reminder"
            message.set_content(
                f"{item['title']} starts at {item['start'].replace('T', ' ')}."
            )
            api.users().messages().send(
                userId="me",
                body={"raw": base64.urlsafe_b64encode(message.as_bytes()).decode()},
            ).execute()
