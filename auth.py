"""Server-side OAuth with one-use state, PKCE and encrypted credential storage."""

import json
import os
import time

from cryptography.fernet import Fernet
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow

from database import rows, transaction

CAL = "https://www.googleapis.com/auth/calendar.events"
MAIL = "https://www.googleapis.com/auth/gmail.send"


def configured():
    return all(
        os.getenv(k)
        for k in (
            "GOOGLE_CLIENT_ID",
            "GOOGLE_CLIENT_SECRET",
            "GOOGLE_REDIRECT_URI",
            "TOKEN_ENCRYPTION_KEY",
        )
    )


def flow(verifier=None):
    config = {
        "web": {
            "client_id": os.environ["GOOGLE_CLIENT_ID"],
            "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    }
    scopes = ["openid", CAL] + ([MAIL] if os.getenv("ENABLE_GMAIL") == "1" else [])
    return Flow.from_client_config(
        config,
        scopes=scopes,
        redirect_uri=os.environ["GOOGLE_REDIRECT_URI"],
        code_verifier=verifier,
        autogenerate_code_verifier=verifier is None,
    )


def begin(uid):
    f = flow()
    url, state = f.authorization_url(access_type="offline", prompt="consent")
    with transaction() as db:
        db.execute("DELETE FROM oauth_requests WHERE expires<?", (int(time.time()),))
        db.execute(
            "INSERT INTO oauth_requests VALUES(?,?,?,?)",
            (state, uid, f.code_verifier, int(time.time()) + 600),
        )
    return url


def store_credentials(uid, creds):
    # Client secret stays in environment, never in SQLite.
    data = json.loads(creds.to_json())
    data.pop("client_secret", None)
    cipher = (
        Fernet(os.environ["TOKEN_ENCRYPTION_KEY"])
        .encrypt(json.dumps(data).encode())
        .decode()
    )
    with transaction() as db:
        db.execute(
            "INSERT OR REPLACE INTO google_calendar_tokens(user_id,ciphertext) VALUES(?,?)",
            (uid, cipher),
        )


def finish(uid, state, code):
    with transaction() as db:
        row = db.execute(
            "SELECT verifier FROM oauth_requests WHERE state=? AND user_id=? AND expires>=?",
            (state, uid, int(time.time())),
        ).fetchone()
        if not row:
            raise ValueError(
                "Open the original workspace and start a new Google connection."
            )
        db.execute("DELETE FROM oauth_requests WHERE state=?", (state,))
    f = flow(row[0])
    f.fetch_token(code=code)
    from google.oauth2.id_token import verify_oauth2_token

    identity = verify_oauth2_token(
        f.credentials.id_token, Request(), os.environ["GOOGLE_CLIENT_ID"]
    )["sub"]
    with transaction() as db:
        current = db.execute(
            "SELECT subject FROM google_accounts WHERE user_id=?", (uid,)
        ).fetchone()
        if current and current[0] != identity:
            raise ValueError(
                "Use the original Google account or create a new workspace."
            )
        db.execute("INSERT OR IGNORE INTO google_accounts VALUES(?,?)", (uid, identity))
    store_credentials(uid, f.credentials)


def credentials(uid):
    result = rows(
        "SELECT ciphertext FROM google_calendar_tokens WHERE user_id=?", (uid,)
    )
    if not result:
        return None
    data = json.loads(
        Fernet(os.environ["TOKEN_ENCRYPTION_KEY"]).decrypt(result[0]["ciphertext"])
    )
    data["client_secret"] = os.environ["GOOGLE_CLIENT_SECRET"]
    creds = Credentials.from_authorized_user_info(data)
    if not creds.valid:
        creds.refresh(Request())
        store_credentials(uid, creds)
    return creds
