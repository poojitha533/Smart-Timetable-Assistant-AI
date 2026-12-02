"""Optional always-on worker for self-hosted deployments."""

import logging
import os
import time

import schedule

from auth import configured
from calendar_manager import sync
from database import init, rows
from reminder import email_pending, generate


def tick():
    for user in rows("SELECT id FROM users"):
        uid = user["id"]
        try:
            generate(uid)
            if configured():
                warnings = sync(uid)
                if warnings:
                    logging.warning("Workspace %d has pending calendar conflicts", uid)
                if os.getenv("ENABLE_GMAIL") == "1":
                    for row in rows(
                        """SELECT address FROM email_settings JOIN google_calendar_tokens
                                      USING(user_id) WHERE user_id=?""",
                        (uid,),
                    ):
                        email_pending(uid, row["address"])
        except Exception as exc:
            logging.warning(
                "Workspace %d needs attention (%s)", uid, type(exc).__name__
            )


if __name__ == "__main__":
    init()
    tick()
    schedule.every(1).minutes.do(tick)
    while True:
        schedule.run_pending()
        time.sleep(1)
