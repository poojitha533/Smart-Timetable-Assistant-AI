# Smart Timetable Assistant

A Streamlit and SQLite workspace for college classes, assignments, exams, and study time. On first launch, the dashboard opens with a sample timetable relative to today. The demo uses local scheduling rules. Adding an OpenAI key enables LangChain interpretation and study prioritization. Google Calendar and Gmail are optional and require separate authorization.

![Student dashboard](screenshots/dashboard.png)

## Run locally

Use Python 3.12. Extract the project, open a terminal inside the folder containing `app.py`, and use one of the following sequences.

**Windows PowerShell**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run app.py
```

**macOS or Linux**

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

Open http://localhost:8501. The first launch creates the database. In **Settings → Show my workspace key**, copy the access key to a private location. Anyone with the key can open that workspace. After a browser reload or a new visit, choose **Settings → Open or create a workspace** and enter the saved key. Choose **Create empty workspace** to start your own schedule.

## Try the student workflow

1. Open **Class timetable** and expand **Add class**. Choose the first and last dates of the term, meeting days, times, room, and faculty. A series is saved only if every meeting fits.
2. Add an assignment with a deadline and priority. Update its status when submitted. In **Examinations**, record the exam time, location, and preparation progress.
3. In **AI assistant**, enter `Schedule Python class tomorrow at 10 AM`. Inspect the proposed time and reminder, then confirm. For `Add DBMS assignment due Friday`, supply the missing deadline time when asked. Clear the request to start a different conversation.
4. Schedule another event over the first one. The warning names the conflicting item. Accept one of the free slots or dismiss the suggestion. Adjacent meetings can share a boundary.
5. In **Study planner**, choose today or seven days, a session length, and a subject that needs extra practice. Change each proposal as needed and confirm the sessions you want. Each save checks the current timetable again.
6. Open **Notifications** to review due reminders. To try one immediately, schedule an event within the next available hour and choose a lead time greater than the time remaining.

### Scheduling conventions

- Default timezone is Asia/Kolkata. The app uses local wall-clock times to minute precision. Set the deployment timezone before adding data. Changing it later reinterprets existing times.
- Weekly classes repeat through the selected term, up to one year. Editing a whole series replaces its meetings, including individually edited occurrences. To change one meeting, leave **Apply to entire class series** unchecked.
- Assignment deadlines occupy one minute. Completing an assignment frees that minute. Pending tasks count unfinished assignments, including overdue work.
- The dashboard shows planned study hours for the Monday–Sunday week. The planner offers at most one session per day and schedules deadline-based work before its due time.
- The local assistant supports common English requests, weekday names, ISO dates, today/tomorrow, explicit times, and simple edits. Weekdays mean the next occurrence. An unspecified class or study duration defaults to one hour and appears in the proposal.
- Default reminders are 10 minutes before class, 30 minutes before study, an hour before other events, a day before assignments, and two days before exams. Each item accepts custom lead times in minutes.

## Configuration

For local integrations, copy `.env.example` to `.env` beside `app.py`. Set only the variables you use. Restart Streamlit after changing them.

| Variable | Purpose |
| --- | --- |
| `DATABASE_PATH` | Writable SQLite file, default `data/timetable.sqlite3` |
| `TIMEZONE` | IANA timezone, default `Asia/Kolkata` |
| `OPENAI_API_KEY` | Enables connected natural-language requests and planner ranking |
| `OPENAI_MODEL` | Structured-output-capable chat model accessible to the key, default `gpt-4o-mini` |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | OAuth web application credentials |
| `GOOGLE_REDIRECT_URI` | Exact registered callback, including trailing slash |
| `TOKEN_ENCRYPTION_KEY` | Stable Fernet key for encrypted OAuth credentials |
| `ENABLE_GMAIL` | Set to `1` to request Gmail send permission |

Connected AI sends the request and relevant schedule context to OpenAI. The assistant receives up to 100 upcoming item identifiers, titles, types and start times. The study planner sends pending academic tasks, priorities and the subject needing practice. The app checks the model’s proposals against SQLite before saving. Credentials remain on the server.

## Connect Google Calendar

1. In Google Cloud Console, create or select a project. Enable **Google Calendar API**. Enable **Gmail API** as well if you want email reminders.
2. In Google Auth Platform, configure branding, audience and data access. For a testing app, add the Google account you will use as a test user. The app requests `openid` and `https://www.googleapis.com/auth/calendar.events`. Optional email adds `https://www.googleapis.com/auth/gmail.send`.
3. Create an OAuth client of type **Web application**. Add exactly `http://localhost:8501/` as an authorized redirect URI for local use. For deployment, register the full HTTPS app URL with its trailing slash.
4. Set the client ID, secret and redirect URI. Generate the encryption key with the command below and save its output privately in `TOKEN_ENCRYPTION_KEY`. Preserve this key with your backups.
5. Save your workspace access key. In **Settings**, select **Prepare Google connection → Authorize with Google**. Google redirects to the app. If a new browser session opens, enter the original workspace key and then select **Finish Google connection**.
6. **Synchronize now** runs an immediate sync. Connecting exports the current workspace, including sample items. Start with an empty workspace if you want to keep the demo off your calendar.

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

The app uses one-use OAuth state, PKCE, and a verified Google account identifier. SQLite holds encrypted access and refresh credentials. The client secret and encryption key come from the environment.

**Sync behavior.** The primary calendar is synchronized on local save and approximately once per minute while the app is active. All local changes are queued in SQLite. The rolling import window covers the previous seven days and the next 120 days. Local class meetings are sent as individual events. Existing Google recurring series are imported as occurrences within the window. The app synchronizes titles, locations, and start/end times. Faculty, assignment details, preparation status and local reminders belong to the academic workspace.

If offline, continue working locally. Sync retries on the next cycle. Google version checks protect concurrent edits. A conflict appears in Settings, where you can explicitly accept Google’s version for one item. You can also keep the local draft while reviewing the differences in Google. Disconnecting removes locally stored credentials. To revoke the grant itself, use the Google account’s third-party app settings.

[Google OAuth web application guide](https://developers.google.com/identity/protocols/oauth2/web-server) · [Google Calendar recurring events](https://developers.google.com/workspace/calendar/api/guides/recurringevents)

## Email and background reminders

Set `ENABLE_GMAIL=1`, enable Gmail API, and authorize again if an earlier grant omitted Gmail. In Settings, save a recipient address. Clear it to disable delivery. The in-app inbox works independently of Gmail.

For a self-hosted installation that needs reminders while the browser is closed, run a second process with the same environment and persistent database:

```bash
python worker.py
```

Both the worker and the open app use Python Schedule. In-app reminders are unique per event and due time. Email uses an at-most-once delivery claim. An uncertain Gmail response can leave an email undelivered, so check the in-app inbox. A stopped or sleeping host cannot deliver at the scheduled minute. On restart, due reminders are generated for events that have not started.

## Deploy on Streamlit Community Cloud

1. Push the extracted source files to a GitHub repository you control. Keep `.env`, your database, and `.streamlit/secrets.toml` private. The project’s `.gitignore` excludes them.
2. In Community Cloud, select **Create app**, choose the repository and branch, and point the main file to `app.py`. If you committed the enclosing folder, use `smart-timetable-assistant/app.py`.
3. In advanced settings, select Python 3.12. The demo can deploy without secrets. For connected mode, enter configuration as top-level TOML in the app’s Secrets settings, for example:
   
   ```toml
   TIMEZONE = "Asia/Kolkata"
   OPENAI_API_KEY = "your-private-key"
   GOOGLE_CLIENT_ID = "your-client-id"
   GOOGLE_CLIENT_SECRET = "your-private-client-secret"
   GOOGLE_REDIRECT_URI = "https://your-app.streamlit.app/"
   TOKEN_ENCRYPTION_KEY = "your-generated-fernet-key"
   ENABLE_GMAIL = "0"
   ```

4. Deploy and open the assigned URL. Register that exact redirect URI in Google Cloud before connecting. Check the dashboard first, then test a single event in an empty workspace.

Community Cloud local files can disappear across restarts or redeployments. Use this deployment for demonstrations. For lasting student records, run the same app with `DATABASE_PATH` on a persistent volume, retain the encryption key, and back up SQLite. Run the worker on an always-on host for unattended notifications.

[Community Cloud deployment](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy) · [Cloud secrets](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/secrets-management) · [Streamlit data connections and storage](https://docs.streamlit.io/develop/concepts/connections/connecting-to-data)

## Tests

From the source folder with the environment active:

```bash
python -m unittest discover -s tests -v
```

The suite uses temporary SQLite files. It covers workspace isolation, CRUD, concurrent writes, timed and all-day conflicts, recurring-series rollback and alternatives, reminders, Gmail duplicate suppression, planner deadlines, offline requests, connected AI structured output, OAuth state rejection, token encryption, two-way Google sync, retries, conflicting remote edits, navigation, and assistant confirmation through the Streamlit UI. Provider tests use simulated services. A live integration check requires your own credentials.

For a live check, connect an empty workspace to a test Google account, create a short event locally, verify it on Google, edit the title in Google, and synchronize. Confirm the change locally before deleting the test event. For OpenAI, submit a scheduling request and inspect the proposed details before confirming. For Gmail, schedule a test reminder and check both the inbox and the Notifications page.

## Source map

| File | Responsibility |
| --- | --- |
| `app.py` | Dashboard, calendar, trackers, assistant, study planner, notifications and settings |
| `database.py` | SQLite schema, workspace keys and scoped reads |
| `scheduler.py`, `conflict_detector.py` | Atomic writes, term schedules, overlaps and alternative slots |
| `ai_assistant.py`, `study_planner.py` | Structured AI requests, demo parsing and study allocation |
| `auth.py`, `calendar_manager.py` | OAuth, encryption, synchronization and concurrent edits |
| `reminder.py`, `worker.py` | In-app reminders, optional Gmail and background processing |
| `demo_data.py` | Relative-date sample schedule |
| `assets/`, `screenshots/`, `tests/` | UI styling, desktop/mobile captures and automated tests |

The eight academic and integration tables are `users`, `classes`, `events`, `assignments`, `examinations`, `study_sessions`, `reminders`, and `google_calendar_tokens`. Supporting tables store OAuth state, account bindings, email preferences, delivery claims and calendar edit conflicts.

## Project team

| Role | Name |
| --- | --- |
| Project Lead | poojithagopishetty |
| Team Member | hasini.j |
| Team Member | g.karthik |

