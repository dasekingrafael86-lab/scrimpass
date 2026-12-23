"""
Test-Setup: jeder Test bekommt eine frische Kopie des Projekts in einem
Temp-Ordner (wie die manuellen Isolations-Tests in diesem Projekt bisher
schon liefen) mit einer leeren, frisch initialisierten Datenbank — nichts
davon fasst je scrimpass.db oder die echte .env an.
"""
import shutil
import sys
from pathlib import Path

import pytest

PROJECT_DIR = Path(__file__).resolve().parent.parent
IGNORE = shutil.ignore_patterns(
    ".git", "__pycache__", "*.pyc", "uploads", "tests", ".env",
    "scrimpass.db", "dist",
    # Video-Projekte und Medien gehören nicht zur App -- ohne das wären es ~2 GB pro Test.
    "tiktok", "design", "node_modules", "*.MP4", "*.mp4", "*.wav", "*.mp3",
    # Der gebaute Replay-Leser (~40 MB) -- je Test kopiert wären das ~18 GB pro Testlauf.
    "replay_reader", "*.exe", "*.replay",
)


@pytest.fixture()
def app_module(tmp_path, monkeypatch):
    work_dir = tmp_path / "app_copy"
    shutil.copytree(PROJECT_DIR, work_dir, ignore=IGNORE)
    monkeypatch.chdir(work_dir)
    monkeypatch.syspath_prepend(str(work_dir))
    # Admin-Testkonto, damit @admin_required-Endpunkte testbar sind.
    monkeypatch.setenv("ADMIN_USER_IDS", "admin_test_user")
    # Die meisten Tests schicken keine Client-Version mit -- Versionssperre aus;
    # die Tests dafür schalten sie gezielt ein (MIN_CLIENT_VERSION).
    monkeypatch.setenv("MIN_CLIENT_VERSION", "")
    # Dropmaps-Pause (neue Season) gilt in den Tests nicht -- ihr eigener Test schaltet sie ein.
    monkeypatch.setenv("DROPMAPS_PAUSED", "0")

    sys.modules.pop("app", None)
    import app as appmod  # frisch importiert: BASE_DIR zeigt auf work_dir, init_db() läuft neu

    appmod.app.config["TESTING"] = True
    appmod.app.config["RATELIMIT_ENABLED"] = False  # außer im eigenen Rate-Limit-Test
    # Die älteren Tests rechnen mit den bisherigen Standard-Preistabellen; die neuen Gratisrunden-
    # Tabellen (seit 20.12.) prüft ein eigener Test, der diesen Stichtag zurücksetzt.
    appmod.NEW_PRIZE_DEFAULTS_FROM = "9999-12-31 00:00:00"
    yield appmod
    sys.modules.pop("app", None)


@pytest.fixture()
def client(app_module):
    return app_module.app.test_client()


def login_as(client, user_id):
    """Setzt die Session wie nach echtem Login — ohne Discord/Google zu brauchen."""
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["_permanent"] = True
