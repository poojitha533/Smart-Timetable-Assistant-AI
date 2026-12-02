import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest


class Interface(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(
            os.environ, DATABASE_PATH=tmp.name + "/ui.sqlite", OPENAI_API_KEY=""
        )
        env.start()
        self.addCleanup(env.stop)
        self.app = AppTest.from_file(
            str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=30
        ).run()

    def test_navigate_all_pages(self):
        app = self.app
        for page in list(app.radio(key="page").options):
            app.radio(key="page").set_value(page).run()
            self.assertFalse(app.exception, page)

    def test_assistant_confirm(self):
        from database import agenda

        app = self.app
        app.radio(key="page").set_value("AI assistant").run()
        uid = app.session_state["uid"]
        count = len(agenda(uid))
        app.text_input[0].set_value("Schedule GIS class tomorrow at 8 AM")
        app.button[0].click().run()
        self.assertFalse(app.exception)
        self.assertEqual(len(agenda(uid)), count)
        next(b for b in app.button if b.label == "Confirm and save").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(len(agenda(uid)), count + 1)
