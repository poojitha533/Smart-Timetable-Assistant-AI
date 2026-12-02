import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from unittest.mock import patch

from cryptography.fernet import Fernet
from google.oauth2.credentials import Credentials
from googleapiclient.errors import HttpError
from httplib2 import Response

from ai_assistant import Intent, respond
from auth import begin, credentials, finish, store_credentials
from calendar_manager import sync
from conflict_detector import Conflict, series_alternatives, stamp
from database import agenda, init, login, rows, transaction, workspace
from reminder import generate
from scheduler import put, remove, series
from study_planner import plan

BASE = datetime(2027, 1, 4, 9)


def draft(title="Lab", kind="Event", start=BASE, minutes=60, **extra):
    return dict(
        kind=kind,
        title=title,
        start=stamp(start),
        end=stamp(start + timedelta(minutes=minutes)),
        **extra,
    )


class Request:
    def __init__(self, fn):
        self.fn = fn
        self.headers = {}

    def execute(self):
        return self.fn(self.headers)


class Calendar:
    def __init__(self):
        self.events = {}
        self.inserts = 0

    def insert(self, calendarId, body):
        def run(headers):
            if body["id"] in self.events:
                raise HttpError(Response({"status": "409"}), b"exists")
            self.inserts += 1
            self.events[body["id"]] = dict(body, etag="1")
            return self.events[body["id"]]

        return Request(run)

    def patch(self, calendarId, eventId, body):
        def run(headers):
            item = self.events[eventId]
            if headers["If-Match"] != item["etag"]:
                raise HttpError(Response({"status": "412"}), b"changed")
            item.update(body, etag=str(int(item["etag"]) + 1))
            return item

        return Request(run)

    def get(self, calendarId, eventId):
        def run(headers):
            if eventId not in self.events:
                raise HttpError(Response({"status": "410"}), b"gone")
            return self.events[eventId]

        return Request(run)

    def delete(self, calendarId, eventId):
        return Request(lambda headers: self.events.pop(eventId))

    def list(self, **kwargs):
        return Request(lambda headers: {"items": list(self.events.values())})


class Backend(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.dict(
            os.environ,
            DATABASE_PATH=self.tmp.name + "/test.sqlite",
            OPENAI_API_KEY="",
            TOKEN_ENCRYPTION_KEY=Fernet.generate_key().decode(),
            GOOGLE_CLIENT_ID="test",
            GOOGLE_CLIENT_SECRET="secret-012345",
            GOOGLE_REDIRECT_URI="http://localhost:8501/",
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        init()
        self.uid, self.key = workspace()
        self.cal = Calendar()

    def test_isolation_and_crud(self):
        self.assertEqual(self.uid, login(self.key))
        self.assertIsNone(login("wrong-key"))
        second, _ = workspace()
        for k in ("Class", "Event", "Study", "Exam", "Assignment"):
            d = draft(kind=k)
            eid = put(self.uid, d)
            self.assertEqual(agenda(second), [])
            with self.assertRaises(ValueError):
                put(second, d, eid)
            remove(second, eid)
            put(
                self.uid,
                dict(d, title="Edited", status="Completed", preparation="Ready"),
                eid,
            )
            item = agenda(self.uid)[0]
            self.assertEqual(item["title"], "Edited")
            if k == "Assignment":
                self.assertEqual(item["status"], "Completed")
            if k == "Exam":
                self.assertEqual(item["preparation"], "Ready")
            remove(self.uid, eid)
            self.assertEqual(agenda(self.uid), [])
        self.assertFalse(rows("PRAGMA foreign_key_check"))

    def test_concurrent_writes(self):
        def add(name):
            try:
                put(self.uid, draft(name))
                return True
            except Conflict:
                return False

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(add, ["A", "B"])), 1)

    def test_conflicts_and_adjacent(self):
        put(self.uid, draft())
        for k in ("Class", "Assignment", "Exam", "Study", "Event"):
            with self.assertRaisesRegex(Conflict, "Lab"):
                put(self.uid, draft(kind=k, start=BASE + timedelta(minutes=15)))
        put(self.uid, draft(start=BASE + timedelta(hours=1)))
        with self.assertRaisesRegex(Conflict, "available hours"):
            put(self.uid, draft(start=BASE.replace(hour=6)))

    def test_series_atomic_edit_and_suggestions(self):
        last = BASE.date() + timedelta(days=14)
        d = draft(kind="Class")
        ident = series(self.uid, d, BASE.date(), last, [0], "Professor Sen")
        self.assertEqual(len(agenda(self.uid)), 3)
        extra = draft("Exam", kind="Exam", start=(BASE + timedelta(days=7, hours=2)))
        put(self.uid, extra)
        changed = draft(kind="Class", start=BASE + timedelta(hours=2))
        with self.assertRaises(Conflict):
            series(self.uid, changed, BASE.date(), last, [0], "", ident)
        self.assertEqual(len(agenda(self.uid)), 4)
        choices = series_alternatives(self.uid, changed, BASE.date(), last, [0], ident)
        self.assertTrue(choices)
        series(
            self.uid,
            dict(
                d,
                start=str(BASE.date()) + "T" + choices[0][0],
                end=str(BASE.date()) + "T" + choices[0][1],
            ),
            BASE.date(),
            last,
            [0],
            "",
            ident,
        )
        remove(self.uid, ident, True)
        self.assertEqual(len(agenda(self.uid)), 1)

    def test_reminders(self):
        eid = put(self.uid, draft(lead=10))
        generate(self.uid, BASE - timedelta(minutes=11))
        self.assertEqual(rows("SELECT * FROM reminders"), [])
        for _ in range(2):
            generate(self.uid, BASE - timedelta(minutes=10))
        self.assertEqual(len(rows("SELECT * FROM reminders")), 1)
        put(self.uid, draft(start=BASE + timedelta(hours=1), lead=10), eid)
        self.assertEqual(rows("SELECT * FROM reminders"), [])

    def test_ai_requests_confirmation_and_followup(self):
        prompt = "Add DBMS assignment due Friday"
        self.assertIn("question", respond(self.uid, prompt, clock=BASE))
        d = respond(self.uid, "at 5 PM", prompt, BASE)["draft"]
        self.assertEqual(d["start"], "2027-01-08T17:00")
        self.assertEqual(agenda(self.uid), [])
        put(self.uid, d)
        self.assertEqual(
            respond(self.uid, "Schedule Python class tomorrow at 10 AM", clock=BASE)[
                "draft"
            ]["kind"],
            "Class",
        )
        self.assertTrue(
            respond(self.uid, "Show my free time this week", clock=BASE)["slots"]
        )
        slot = respond(
            self.uid,
            "Schedule a study session for two hours tomorrow evening",
            clock=BASE,
        )["draft"]
        self.assertEqual(slot["end"], "2027-01-05T19:00")
        self.assertEqual(
            respond(self.uid, "Find a free slot for studying Java", clock=BASE)[
                "draft"
            ]["kind"],
            "Study",
        )
        eid = put(self.uid, draft("DBMS midterm", "Exam", BASE + timedelta(days=2)))
        r = respond(self.uid, "Remind me about my exam two days before", clock=BASE)
        self.assertEqual((r["id"], r["draft"]["lead"]), (eid, 2880))
        moved = respond(self.uid, "Move DBMS midterm to tomorrow at 2 PM", clock=BASE)
        self.assertEqual(moved["id"], eid)

    def test_connected_ai_structured_response(self):
        with (
            patch.dict(os.environ, OPENAI_API_KEY="mock"),
            patch("ai_assistant.model") as model,
        ):
            model.return_value.with_structured_output.return_value.invoke.return_value = Intent(
                action="create",
                kind="Study",
                title="Review",
                day="2027-01-05",
                clock="14:00",
                minutes=40,
            )
            self.assertEqual(
                respond(self.uid, "review tomorrow", clock=BASE)["draft"]["end"],
                "2027-01-05T14:40",
            )
        self.assertFalse(agenda(self.uid))

    def test_study_plan(self):
        put(self.uid, draft("Lab", "Class", BASE))
        put(
            self.uid,
            draft("Report", "Assignment", BASE + timedelta(days=2), priority="High"),
        )
        sessions = plan(self.uid, 7, 60, "DBMS", BASE)
        self.assertTrue(sessions)
        self.assertEqual(sessions[0]["start"], stamp(BASE + timedelta(hours=1)))
        self.assertTrue(
            all(e["end"] <= stamp(BASE + timedelta(days=2)) for e in sessions)
        )
        for e in sessions:
            put(self.uid, e)

    def test_oauth_and_token_storage(self):
        self.assertIn("code_challenge=", begin(self.uid))
        with self.assertRaises(ValueError):
            finish(self.uid, "bad state", "code")
        creds = Credentials(
            "plain-access",
            expiry=datetime(2099, 1, 1),
            refresh_token="plain-refresh",
            token_uri="https://oauth2.googleapis.com/token",
            client_id="test",
            client_secret="secret-012345",
        )
        store_credentials(self.uid, creds)
        cipher = rows("SELECT ciphertext FROM google_calendar_tokens")[0]["ciphertext"]
        self.assertNotIn("plain-access", cipher)
        plain = (
            Fernet(os.environ["TOKEN_ENCRYPTION_KEY"]).decrypt(cipher.encode()).decode()
        )
        self.assertNotIn("secret-012345", plain)
        self.assertEqual(credentials(self.uid).token, "plain-access")

    @patch("calendar_manager.now", return_value=BASE)
    def test_google_push_pull_retry_delete(self, _):
        eid = put(self.uid, draft())
        sync(self.uid, self.cal)
        sync(self.uid, self.cal)
        self.assertEqual(self.cal.inserts, 1)
        self.cal.events[eid].update(summary="Online", etag="2")
        sync(self.uid, self.cal)
        self.assertEqual(agenda(self.uid)[0]["title"], "Online")
        put(self.uid, draft("Office hours"), eid)
        sync(self.uid, self.cal)
        self.assertEqual(self.cal.events[eid]["summary"], "Office hours")
        self.cal.events["remote"] = dict(
            id="remote",
            summary="Holiday",
            start={"date": "2027-01-05"},
            end={"date": "2027-01-06"},
            etag="1",
        )
        sync(self.uid, self.cal)
        self.assertEqual(agenda(self.uid)[1]["all_day"], 1)
        del self.cal.events["remote"]
        sync(self.uid, self.cal)
        self.assertEqual(len(agenda(self.uid)), 1)
        remove(self.uid, eid)
        sync(self.uid, self.cal)
        self.assertFalse(self.cal.events)

    @patch("calendar_manager.now", return_value=BASE)
    def test_google_concurrent_edit_retains_both(self, _):
        eid = put(self.uid, draft())
        sync(self.uid, self.cal)
        put(self.uid, draft("Local edit"), eid)
        self.cal.events[eid].update(summary="Remote edit", etag="2")
        self.assertTrue(sync(self.uid, self.cal))
        self.assertEqual(agenda(self.uid)[0]["title"], "Local edit")
        self.assertEqual(self.cal.events[eid]["summary"], "Remote edit")

    @patch("calendar_manager.now", return_value=BASE)
    def test_google_lost_acknowledgment(self, _):
        eid = put(self.uid, draft())
        sync(self.uid, self.cal)
        with transaction() as db:
            db.execute(
                "UPDATE events SET dirty=1,etag=NULL,google_id=NULL WHERE id=?", (eid,)
            )
        self.assertFalse(sync(self.uid, self.cal))
        self.assertEqual(self.cal.inserts, 1)

    @patch("reminder.now", return_value=BASE)
    @patch("reminder.credentials")
    @patch("reminder.build")
    def test_gmail_deduplication(self, build, creds, clock):
        from reminder import email_pending

        put(self.uid, draft(start=BASE + timedelta(minutes=10), lead=10))
        generate(self.uid, BASE)
        email_pending(self.uid, "student@example.org")
        email_pending(self.uid, "student@example.org")
        self.assertEqual(
            build.return_value.users.return_value.messages.return_value.send.call_count,
            1,
        )

    def test_all_day_and_timed_conflict(self):
        day = BASE.replace(hour=0)
        eid = put(self.uid, draft("Holiday", "Event", day, 1440, all_day=True))
        with self.assertRaises(Conflict):
            put(self.uid, draft())
        put(self.uid, draft("Reading day", "Event", day, 1440, all_day=True), eid)
        self.assertEqual(agenda(self.uid)[0]["all_day"], 1)
