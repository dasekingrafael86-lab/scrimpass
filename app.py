import base64
import hashlib
import ipaddress
import itertools
import json
import math
import os
import queue
import re
import secrets
import shutil
import sqlite3
import struct
import subprocess
import threading
import time
import unicodedata
import urllib.parse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

import requests
import stripe
from cryptography.fernet import Fernet
from dotenv import load_dotenv
from flask import (Flask, abort, g, has_request_context, jsonify, redirect, request, send_file,
                   send_from_directory, session)
from flask_limiter import Limiter

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
# Alle veränderlichen Daten (Datenbank, Uploads) liegen unter DATA_DIR. Lokal ist das
# der Projektordner; auf Render wird DATA_DIR auf den Mount-Pfad der Persistent Disk
# gesetzt (z. B. /var/data), damit Konten und Runden Deployments überleben.
DATA_DIR = Path(os.environ.get("DATA_DIR") or BASE_DIR)
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "scrimpass.db"
STATIC_DIR = BASE_DIR / "static"
CLIENT_DIR = BASE_DIR / "client"
# Die fertig gebaute Windows-.exe (siehe client/README.md, "Als .exe bauen") —
# PyInstaller legt sie standardmäßig genau hier ab.
CLIENT_EXE_PATH = CLIENT_DIR / "dist" / "ScrimPassClient.exe"
# Version der bereitgestellten .exe. Sie steht in client/dist/version.txt -- die
# Datei schreibt build_exe.bat beim Bauen aus CLIENT_VERSION in
# client/scrimpass_client.py, es muss also nichts mehr von Hand angeglichen
# werden. Der laufende Client vergleicht das beim Sync gegen seine eigene Version
# und weist sonst über sein Tray-Icon auf das Update hin (kein automatisches
# Update). CLIENT_LATEST_VERSION ist nur der Rückfall, falls die Datei fehlt.
CLIENT_LATEST_VERSION = "1.0.3"
CLIENT_VERSION_PATH = CLIENT_DIR / "dist" / "version.txt"


def client_latest_version():
    try:
        version = CLIENT_VERSION_PATH.read_text(encoding="utf-8").strip()
        if re.fullmatch(r"\d+(\.\d+){1,3}", version):
            return version
    except OSError:
        pass
    return CLIENT_LATEST_VERSION


# Meldungen und Replays werden nur von SP-Clients ab dieser Version angenommen --
# ältere Versionen haben bekannte Erkennungsfehler (Turnier-Folgespiel verloren,
# Duo/Trio-Platzierung als Spielerzahl), ihre Daten sollen sich nicht mit denen
# der neuen mischen. Clients bis 1.0.4 schicken keine Versionsnummer mit und
# gelten damit als veraltet. Leer = keine Sperre. Ab 1.0.6 schickt der Client die
# Fortnite-Session-ID jedes Matches mit (Mehrheitsabgleich, siehe
# resolve_event_sessions) und erkennt auch Matches, in die man spät einlädt.
MIN_CLIENT_VERSION = os.environ.get("MIN_CLIENT_VERSION", "1.0.6").strip()
CLIENT_ACTIVE_MINUTES = 3     # so lange gilt ein SP-Client nach seiner letzten Meldung als "aktiv"
CLIENT_VERSION_HEADER = "X-ScrimPass-Client-Version"


def parse_client_version(text):
    if not text or not re.fullmatch(r"\d+(\.\d+){0,3}", str(text).strip()):
        return None
    return tuple(int(p) for p in str(text).strip().split("."))


def client_version_outdated(version):
    """True, wenn ein Client mit dieser Version (None = schickt keine mit, also
    1.0.4 oder älter) unter der Mindestversion liegt."""
    minimum = parse_client_version(MIN_CLIENT_VERSION)
    if not minimum:
        return False
    current = parse_client_version(version)
    return current is None or current < minimum
# Öffentliche Adresse dieses Servers (z. B. https://scrimpass.com).
# Wird beim Client-Download in den Dateinamen eingebettet, damit der Client
# ohne Einstellungen weiß, wohin er sich verbinden soll. Leer = Adresse aus
# der aktuellen Anfrage (reicht lokal, hinter einem Proxy bitte setzen).
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")

# Beweisfotos zu Cheat-Meldungen. WICHTIG: liegt wie scrimpass.db auf dem lokalen
# Dateisystem — auf Render-Free-Tier ohne Persistent Disk gehen diese beim
# Neustart verloren, siehe README.
UPLOADS_DIR = DATA_DIR / "uploads" / "reports"
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif"}

# Nur temporäre Ablage für hochgeladene Fortnite-Replay-Dateien — werden nach
# der Auswertung wieder gelöscht (siehe process_replay_async), es sammelt sich
# also nichts dauerhaft Großes an.
REPLAYS_DIR = DATA_DIR / "uploads" / "replays"
REPLAYS_DIR.mkdir(parents=True, exist_ok=True)

# Bestätigungsvideos für selbst eingetragene Epic-Konten (vor der ersten
# Auszahlung). Liegen nur bis zur Prüfung durch den Admin hier und werden bei
# der Entscheidung gelöscht.
EPIC_VERIFY_DIR = DATA_DIR / "uploads" / "epic_verifications"
EPIC_VERIFY_DIR.mkdir(parents=True, exist_ok=True)
ALLOWED_VIDEO_EXTENSIONS = {"mp4", "mov", "webm", "mkv"}
EPIC_VERIFY_MAX_BYTES = 95 * 1024 * 1024   # Cloudflare nimmt höchstens 100 MB pro Anfrage an
# Alle noch ungeprüften Videos zusammen dürfen höchstens so viel Platz belegen --
# sonst könnten ein paar Konten mit großen Videos die Festplatte füllen, auf der
# auch Datenbank und Replays liegen. Ist das Kontingent voll, bleibt der Link.
EPIC_VERIFY_TOTAL_BYTES = 300 * 1024 * 1024
SUPPORT_EMAIL = "scrimpass.spprt@gmail.com"
# Epic-Konto-IDs sind 32 Hex-Zeichen.
EPIC_ACCOUNT_ID_RE = re.compile(r"^[0-9a-f]{32}$")
# Wer sein Epic-Konto nur mit dem Anzeigenamen einträgt, bekommt bis zur
# Zuordnung einen Platzhalter statt der Konto-ID ("pending-" + Zufall). Er passt
# nie zu einer echten ID (kein 32-stelliges Hex), zählt also in keiner
# Auswertung -- bis der SP-Client das in Fortnite angemeldete Konto meldet und
# der Name passt (siehe reconcile_epic_identity) oder der Admin die ID bei der
# Video-Prüfung einträgt.
EPIC_PENDING_PREFIX = "pending-"


def epic_id_known(value):
    """True, wenn eine Epic-Konto-ID hinterlegt ist (kein Platzhalter)."""
    value = str(value or "").strip()
    return bool(value) and not value.startswith(EPIC_PENDING_PREFIX)


def new_pending_epic_id():
    return EPIC_PENDING_PREFIX + secrets.token_hex(16)


def public_epic_id(value):
    """Konto-ID für Ausgaben -- None, solange nur der Platzhalter da ist."""
    return str(value).lower() if epic_id_known(value) else None


# Zusammenhängende Hex-Folgen in einer Eingabe; Leerzeichen und Bindestriche
# dazwischen zählen mit ("e7d1 c2b3-..."), alles andere trennt.
_HEX_RUN_RE = re.compile(r"[0-9a-f](?:[\s-]*[0-9a-f])*")


def _epic_id_candidates(text):
    """Alle 32-stelligen IDs in einem Text. Eine Hex-Folge am Stück hat Vorrang;
    sonst zählen aufeinanderfolgende, durch Leerzeichen/Bindestriche getrennte
    Stücke ("0123 4567-..."), ohne ein angehängtes Wortende wie das "d" aus
    "Konto-ID 0123..." mitzunehmen."""
    whole = set()
    joined = set()
    for run in _HEX_RUN_RE.findall(text):
        pieces = [x for x in re.split(r"[\s-]+", run) if x]
        whole.update(x for x in pieces if len(x) == 32)
        for i in range(len(pieces)):
            total = ""
            for piece in pieces[i:]:
                total += piece
                if len(total) >= 32:
                    break
            if len(total) == 32:
                joined.add(total)
    return whole or joined


def parse_epic_account_id(raw, display_name=None):
    """Epic-Konto-ID aus dem, was jemand ins Feld kopiert hat. Gibt (id, None)
    oder (None, Fehlertext) zurück. Nimmt die ID auch aus "ID: ...", einem Link
    oder einer Zeile mit Text drumherum, solange genau eine 32-stellige Folge
    drinsteht -- und sagt sonst genau, was nicht passt."""
    text = str(raw or "").strip().lower()
    if not text:
        return None, "Trag deine Epic-Konto-ID ein (32 Zeichen aus 0–9 und a–f)."
    found = _epic_id_candidates(text)
    if len(found) == 1:
        return found.pop(), None
    if len(found) > 1:
        return None, "Da stehen mehrere Konto-IDs drin – trag bitte nur deine eigene ein."
    compact = re.sub(r"[\s-]+", "", text)
    if display_name and compact == re.sub(r"[\s-]+", "", str(display_name).lower()):
        return None, ("Das ist dein Anzeigename. Ins Feld „Epic-Konto-ID“ gehört die 32-stellige Konto-ID "
                      "aus deinen Kontoeinstellungen auf epicgames.com – die Anleitung unten zeigt, wo.")
    if compact.isdigit():
        return None, ("Das ist eine reine Zahl – die Epic-Konto-ID besteht aus 32 Zeichen mit Ziffern und Buchstaben a–f. "
                      "Discord- oder andere Spieler-Nummern funktionieren nicht.")
    if re.fullmatch(r"[0-9a-f]+", compact):
        n = len(compact)
        if n < 32:
            return None, f"Es fehlen {32 - n} Zeichen – die Epic-Konto-ID hat genau 32. Kopier sie am besten direkt von epicgames.com."
        return None, f"Das sind {n - 32} Zeichen zu viel – die Epic-Konto-ID hat genau 32. Kopier sie am besten direkt von epicgames.com."
    return None, ("Das ist keine Epic-Konto-ID. Sie besteht aus genau 32 Zeichen, nur Ziffern 0–9 und Buchstaben a–f "
                  "(kein Name). Du findest sie auf epicgames.com in deinen Kontoeinstellungen – die Anleitung unten zeigt, wo.")
# Der Epic-Login funktioniert für alle erst, wenn Epic die Markenprüfung
# genehmigt hat -- vorher nur für Mitglieder der eigenen Epic-Organisation.
# Danach EPIC_LOGIN_PUBLIC=1 setzen, dann bietet die Seite ihn wieder an.
EPIC_LOGIN_PUBLIC = os.environ.get("EPIC_LOGIN_PUBLIC", "").strip() == "1"
# Manuelle Web-Uploads (Fallback-Feature) bleiben dagegen dauerhaft liegen,
# damit Admins sie im Admin-Bereich nachträglich einsehen/herunterladen können.
MANUAL_REPLAYS_DIR = DATA_DIR / "uploads" / "manual_replays"
MANUAL_REPLAYS_DIR.mkdir(parents=True, exist_ok=True)
REPLAY_PARSER_SCRIPT = BASE_DIR / "replay_parser" / "parse_replay.js"
# Auf Render installiert der Build-Befehl Node lokal unter ./node-runtime
# (der Render-eigene Node-Buildpack auf dem PATH zur Laufzeit ist nicht
# garantiert verfügbar) -- lokal in der Entwicklung reicht das system-eigene
# "node" auf dem PATH.
_NODE_LOCAL = BASE_DIR / "node-runtime" / "bin" / "node"
NODE_BIN = str(_NODE_LOCAL) if _NODE_LOCAL.exists() else "node"

DISCORD_CLIENT_ID = os.environ.get("DISCORD_CLIENT_ID", "")
DISCORD_CLIENT_SECRET = os.environ.get("DISCORD_CLIENT_SECRET", "")
DISCORD_REDIRECT_URI = os.environ.get(
    "DISCORD_REDIRECT_URI", "http://localhost:8000/auth/discord/callback"
)

EPIC_CLIENT_ID = os.environ.get("EPIC_CLIENT_ID", "")
EPIC_CLIENT_SECRET = os.environ.get("EPIC_CLIENT_SECRET", "")
EPIC_REDIRECT_URI = os.environ.get(
    "EPIC_REDIRECT_URI", "http://localhost:8000/auth/epic/callback"
)
EPIC_DEPLOYMENT_ID = os.environ.get("EPIC_DEPLOYMENT_ID", "")

GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "")
GOOGLE_REDIRECT_URI = os.environ.get(
    "GOOGLE_REDIRECT_URI", "http://localhost:8000/auth/google/callback"
)

ADMIN_USER_IDS = {
    uid.strip() for uid in os.environ.get("ADMIN_USER_IDS", "").split(",") if uid.strip()
}

STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
STRIPE_PUBLISHABLE_KEY = os.environ.get("STRIPE_PUBLISHABLE_KEY", "")
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
stripe.api_key = STRIPE_SECRET_KEY

app = Flask(__name__, static_folder=None)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.permanent_session_lifetime = timedelta(days=30)

# Globales Limit für die Request-Größe. Flask 3.x macht request.max_content_length
# schreibgeschützt (immer die App-Config, kein Pro-Route-Override möglich), daher
# hier hoch genug für die größte tatsächlich vorkommende Upload-Art gesetzt:
# Fortnite-Replay-Dateien für die Ergebnis-Auswertung (oft 50-200+ MB), Cheat-
# Melde-Fotos brauchen selbst nur wenige MB und bleiben durch
# ALLOWED_IMAGE_EXTENSIONS ohnehin auf Bilddateien beschränkt.
app.config["MAX_CONTENT_LENGTH"] = 350 * 1024 * 1024
# Session-Cookie absichern: JS darf nicht drauf zugreifen (ohnehin Flask-Default,
# hier explizit) und nicht bei plattformübergreifenden Requests mitschicken. Secure
# (nur über HTTPS senden) standardmäßig AUS, weil sonst der lokale Dev-Server über
# http://localhost keine Login-Cookies mehr setzen könnte — im Produktivbetrieb
# (Render, echte Domain mit HTTPS) SESSION_COOKIE_SECURE=1 in der Umgebung setzen.
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("SESSION_COOKIE_SECURE", "0") == "1"

# Schutz gegen Missbrauch/Spam: ein Grundlimit pro IP für alles, plus engere Grenzen
# für einzelne, besonders empfindliche Endpunkte (siehe jeweils @limiter.limit dort).
# Zählt im Speicher des einzelnen Prozesses — für mehrere Worker/Dynos bräuchte es
# einen gemeinsamen Speicher (storage_uri="redis://...", siehe Flask-Limiter-Doku).
# Grundlimit großzügig: eine einzige Seitenladung löst ~25 Anfragen aus (API + Bilder),
# und jede offene Seite fragt laufend nach (Rundenliste alle 8 s, Glocke alle 15 s:
# rund 15 Anfragen pro Minute und Tab). Die engen Limits für Login/Pairing/Meldungen
# unten bleiben davon unberührt.
#
# WICHTIG -- wer ist "ein Besucher"? Die Seite läuft hinter vorgeschalteten Servern
# (Render liefert sie über Cloudflare aus). Der direkte Absender jeder Anfrage ist
# deshalb immer ein interner Vorschalt-Server; würde danach gezählt (so war es bis
# zum 15.11.2026), teilten sich ALLE Besucher ein einziges Limit -- auch die 10
# Login-Starts pro Minute. Gezählt wird deshalb pro angemeldetem Konto, pro
# verbundenem SP-Client und sonst pro echter Besucher-Adresse (client_ip).
#
# So kommt eine Anfrage hier an (auf der Live-Seite nachgesehen am 15.11.2026 über
# /api/admin/request-info):
#     CF-Connecting-IP: <Besucher>          True-Client-IP: <Besucher>
#     X-Forwarded-For:  <Besucher>, <Cloudflare-Knoten>
#     Absender der Verbindung: interne Adresse (10.x)
# 1. "CF-Connecting-IP" setzt Cloudflare selbst; schickt ein Absender die Kopfzeile
#    von sich aus mit, weist Cloudflare die Anfrage ab (403) -- sie lässt sich also
#    nicht fälschen.
# 2. Rückfall, falls sie fehlt oder nur Cloudflares eigene Technik nennt: die Kette
#    "X-Forwarded-For", von RECHTS gelesen -- interne Adressen überspringen, den
#    Cloudflare-Knoten überspringen, die nächste Adresse ist der Besucher. Was links
#    davon steht, kann der Absender frei erfinden und zählt deshalb nie.
# Cloudflares Adressbereiche: https://www.cloudflare.com/ips/ (Stand 15.11.2026).
_CLOUDFLARE_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22", "141.101.64.0/18",
    "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22", "198.41.128.0/17",
    "162.158.0.0/15", "104.16.0.0/13", "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
    "2400:cb00::/32", "2606:4700::/32", "2803:f800::/32", "2405:b500::/32", "2405:8100::/32",
    "2a06:98c0::/29", "2c0f:f248::/32",
))
# Von hier aus spricht Cloudflares eigene Technik andere Server an -- nie ein Besucher.
_CLOUDFLARE_INTERNAL = ipaddress.ip_network("2a06:98c0::/29")


def _parse_ip(value):
    value = (value or "").strip()
    if value.startswith("[") and "]" in value:          # "[2001:db8::1]:443"
        value = value[1:value.index("]")]
    elif value.count(":") == 1:                          # "84.150.10.20:51234"
        value = value.split(":")[0]
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return None
    return getattr(ip, "ipv4_mapped", None) or ip


def _is_cloudflare(ip):
    return any(ip in net for net in _CLOUDFLARE_NETWORKS)


def _can_be_visitor(ip):
    """Öffentliche Adresse (kein internes Netz) und nicht Cloudflares eigene Technik."""
    return ip.is_global and ip not in _CLOUDFLARE_INTERNAL


def client_ip():
    """Die echte Adresse des Besuchers (Erklärung siehe oben)."""
    ip = _parse_ip(request.headers.get("CF-Connecting-IP"))
    if ip is not None and _can_be_visitor(ip):
        return str(ip)
    chain = [_parse_ip(part) for part in request.headers.get("X-Forwarded-For", "").split(",")]
    public = [ip for ip in chain if ip is not None and _can_be_visitor(ip)]
    if public:
        # Ganz rechts steht der Cloudflare-Knoten, der Render angesprochen hat -- der
        # Eintrag davor ist der Besucher (auch wenn dieser selbst über Cloudflare ins
        # Netz geht, z. B. mit iCloud Privat-Relay).
        if _is_cloudflare(public[-1]) and len(public) >= 2:
            return str(public[-2])
        return str(public[-1])
    ip = _parse_ip(request.headers.get("True-Client-IP"))
    if ip is not None and _can_be_visitor(ip):
        return str(ip)
    return request.remote_addr or "unknown"


def _known_client_token(token):
    try:
        conn = get_db()
        try:
            return conn.execute("SELECT 1 FROM client_tokens WHERE token = ?", (token,)).fetchone() is not None
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def rate_limit_key():
    user_id = session.get("user_id")
    if user_id:
        return f"user:{user_id}"
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        # Ein eigenes Limit bekommt nur ein wirklich verbundener SP-Client -- sonst
        # ließe sich jedes Limit mit immer neuen, erfundenen Tokens umgehen.
        token = auth[len("Bearer "):].strip()
        if len(token) >= 16 and _known_client_token(token):
            return "client:" + hashlib.sha256(token.encode()).hexdigest()[:24]
    return "ip:" + client_ip()


limiter = Limiter(rate_limit_key, app=app, default_limits=["12000 per hour", "600 per minute"])

# Der Server bedient viele Anfragen gleichzeitig (Threads, siehe gunicorn.conf.py) --
# sonst blockiert ein einziger langsamer Replay-Upload die ganze Seite. Die
# eigentliche Arbeit läuft aber weiterhin strikt nacheinander, genau wie früher
# mit einem einzigen Arbeiter: jede Anfrage an /api/, /auth/ und /webhook/ (und
# jede ändernde Anfrage), das automatische Abrechnen/Stornieren/Verschieben von
# Runden und das Eintragen von Replay-Ergebnissen teilen sich diese eine Sperre.
# So kann nichts doppelt passieren (doppelte Auszahlung, doppelte Erstattung,
# doppelt vergebener Bonus, überbuchte Runde), wenn zwei Anfragen im selben
# Moment eintreffen. Gilt für EINEN Serverprozess.
# NICHT unter der Sperre: das Ausliefern von Seiten und Dateien, das Empfangen
# großer Uploads (_UPLOAD_ENDPOINTS) und das Warten auf fremde Dienste
# (outside_lock) -- nur das darf dauern, ohne andere aufzuhalten.
_write_lock = threading.RLock()
# Diese Endpunkte empfangen große Dateien. Sie halten die Sperre nicht für die
# ganze Anfrage; ihre wenigen Datenbank-Schritte sind einzelne Einfügungen.
_UPLOAD_ENDPOINTS = frozenset({"api_client_upload_replay", "api_manual_upload_replay", "api_reports_create",
                               "api_admin_upload_replay",
                               "api_epic_verification_submit"})
SMALL_BODY_LIMIT = 2 * 1024 * 1024
LOCK_STUCK_AFTER_S = 60
# Reine Lese-Abfragen, die sehr viele gleichzeitig stellen (Code-Karte alle 3 s, Turnierwertung):
# ohne die Sperre -- sonst warten sie z. B. hinter einer Replay-Auswertung. Was sie ggf. lazy
# schreiben, holt sich die (wiedereintrittsfähige) Sperre selbst.
_LOCK_FREE_ENDPOINTS = frozenset({"api_match_code_state", "api_tournament", "api_my_code"})

# Wer gerade auf der Seite ist (nur im Speicher, kein Datenbankzugriff): Konto bzw. Besucher -> Zeit
_last_seen_users, _last_seen_guests = {}, {}


@app.before_request
def _track_presence():
    if not request.path.startswith("/api/"):
        return None
    now = time.time()
    uid = session.get("user_id")
    if uid:
        _last_seen_users[uid] = now
    else:
        _last_seen_guests[hashlib.sha256((request.remote_addr or "").encode()).hexdigest()[:16]] = now
    if len(_last_seen_guests) > 20000:          # alte Einträge gelegentlich aufräumen
        for k in [k for k, t in _last_seen_guests.items() if now - t > 3600]:
            _last_seen_guests.pop(k, None)
    return None


ONLINE_WINDOW_SECONDS = 180      # "gerade online" = in den letzten 3 Min. auf der Seite aktiv
# Ab 15 Min. vor Rundenstart "live": nur wer in den letzten 75 s da war (die Seite fragt alle
# 15 s nach, ein Tab im Hintergrund etwa jede Minute) -- wer geht, fällt nach gut 1 Min. raus.
ONLINE_LIVE_BEFORE = timedelta(minutes=15)
ONLINE_LIVE_WINDOW_SECONDS = 75


def round_online_live(round_row, now_dt=None):
    """Läuft für diese offene Runde gerade die Live-Zählung (ab 15 Min. vor Start, bis sie abgeschlossen ist)?"""
    now_dt = now_dt or datetime.now(timezone.utc)
    return round_row["status"] == "open" and parse_iso(round_row["starts_at"]) - now_dt <= ONLINE_LIVE_BEFORE


def round_online_counts(conn):
    """({runden_id: anzahl}, {live-runden_ids}) -- wie viele Angemeldete offener Runden gerade
    auf der Seite sind (Admin: abschätzen, wie viele Spieler beim Code-Hochladen wirklich da sind)."""
    now, now_dt = time.time(), datetime.now(timezone.utc)
    seen = dict(_last_seen_users)
    live = {r["id"] for r in conn.execute("SELECT id, status, starts_at FROM scrim_rounds WHERE status = 'open'").fetchall()
            if round_online_live(r, now_dt)}
    out = {}
    for r in conn.execute("SELECT p.round_id, p.user_id FROM scrim_participants p JOIN scrim_rounds r ON r.id = p.round_id "
                          "WHERE r.status = 'open' AND p.status = 'accepted'").fetchall():
        t = seen.get(r["user_id"])
        window = ONLINE_LIVE_WINDOW_SECONDS if r["round_id"] in live else ONLINE_WINDOW_SECONDS
        if t is not None and now - t <= window:
            out[r["round_id"]] = out.get(r["round_id"], 0) + 1
    return out, live


def presence_counts():
    now = time.time()
    count = lambda d, sec: sum(1 for t in list(d.values()) if now - t <= sec)
    return {"live3m": count(_last_seen_users, 180), "live15m": count(_last_seen_users, 900),
            "guests3m": count(_last_seen_guests, 180)}


def _is_page_or_file_request():
    return request.method in ("GET", "HEAD", "OPTIONS") and not request.path.startswith(("/api/", "/auth/", "/webhook/"))


@app.before_request
def _serialize_requests():
    if _is_page_or_file_request() or request.endpoint in _UPLOAD_ENDPOINTS:
        return None
    if request.method == "GET" and request.endpoint in _LOCK_FREE_ENDPOINTS:
        return None
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        # Erst den (kleinen) Inhalt der Anfrage vollständig empfangen, DANN die
        # Sperre nehmen -- sonst hielte ein langsamer Absender alle anderen auf.
        if (request.content_length or 0) > SMALL_BODY_LIMIT:
            return jsonify({"error": "Anfrage zu groß."}), 413
        request.get_data(cache=True)
    if not _write_lock.acquire(timeout=LOCK_STUCK_AFTER_S):
        # Eine Anfrage hängt seit über einer Minute fest und hält alle anderen auf.
        # Wie früher beim Zeitlimit des einzelnen Arbeiters: Prozess beenden -- der
        # Server startet ihn sofort neu, wartende Replays werden wieder eingereiht.
        app.logger.error("Anfrage-Sperre seit %s s blockiert -- Prozess wird neu gestartet.", LOCK_STUCK_AFTER_S)
        os._exit(1)
    g.holds_write_lock = True
    return None


@app.teardown_request
def _release_request_lock(_exc):
    if g.pop("holds_write_lock", False):
        _write_lock.release()


@contextmanager
def lock_released():
    """Gibt die Anfrage-Sperre vorübergehend frei (falls diese Anfrage sie hält).
    Davor darf keine Datenbank-Transaktion offen sein, und was vorher gelesen
    wurde, muss danach neu geprüft werden."""
    held = has_request_context() and g.pop("holds_write_lock", False)
    if held:
        _write_lock.release()
    try:
        yield
    finally:
        if held:
            _write_lock.acquire()
            g.holds_write_lock = True


def outside_lock(fn, *args, **kwargs):
    """Ruft einen fremden Dienst auf (Discord, Google, Epic, Stripe), ohne
    währenddessen die Anfrage-Sperre zu halten -- eine langsame Antwort von dort
    hält dann nicht die ganze Seite auf."""
    with lock_released():
        return fn(*args, **kwargs)


@limiter.request_filter
def skip_static_assets_for_rate_limit():
    """Statische Dateien (Medien, Seiten, Skripte) zählen nicht gegen das
    API-Grundlimit -- sonst würden Vorschaubilder & Co. es sofort aufbrauchen."""
    path = request.path
    return request.method == "GET" and not path.startswith(("/api/", "/auth/", "/webhook/"))

# Symmetric key for encrypting bank details at rest, derived from SECRET_KEY so no
# extra env var is needed. Never used for anything session/auth related.
_fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(app.secret_key.encode()).digest()))


def encrypt_secret(value):
    return _fernet.encrypt(value.encode()).decode()


def decrypt_secret(value):
    return _fernet.decrypt(value.encode()).decode()


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def parse_iso(value):
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def format_euro_cents(cents):
    return f"{cents / 100:.2f}".replace(".", ",") + "€"


# Masterclass-Pläne: einmaliger Kauf über Stripe Checkout, zeitlich begrenzter
# Zugriff (siehe README). Die Auszahlung von Guthaben an Spieler ist weiterhin nur
# als Datenbank-Eintrag mit manueller Admin-Freigabe vorbereitet, es wird kein Geld
# automatisch überwiesen.
PLANS = {
    "Schnell-Angebot": {"price_cents": 299, "days": 2, "dropmaps": 3, "snipes": 0, "grant_credits": 2},
    "Kleines Angebot": {"price_cents": 649, "days": 7, "dropmaps": 5, "snipes": 0, "grant_credits": 6},
    "Großes Angebot": {"price_cents": 999, "days": 10, "dropmaps": 7, "snipes": 0, "grant_credits": 10},
}
# Anzeigenamen auf Englisch (die deutschen Namen bleiben die internen Schlüssel).
PLAN_NAMES_EN = {
    "Schnell-Angebot": "Quick Deal",
    "Kleines Angebot": "Small Deal",
    "Großes Angebot": "Big Deal",
}

# Kauf mit Guthaben statt Karte: derselbe Plan, aber diesen Betrag günstiger als
# der Einmalkauf über Stripe — einmalig, keine automatische Abbuchung.
GUTHABEN_DISCOUNT_CENTS = 50

PRIZE_BREAKDOWN = {
    1: 11, 2: 7, 3: 5, 4: 4, 5: 3,
    **{p: 2 for p in range(6, 11)},   # 6.-10. je 2
    **{p: 1 for p in range(11, 21)},  # 11.-20. je 1
}  # Summe 50 (Gratis-Runden)
PRIZE_POOL = sum(PRIZE_BREAKDOWN.values())
# Team-Runden: Beträge gelten pro TEAM (werden auf die Mitglieder aufgeteilt)
# und sind durch die Teamgröße teilbar -- jeder bekommt ganze Tokens, mind. 1.
PRIZE_BREAKDOWN_DUO = {1: 16, 2: 10, 3: 8, 4: 4, **{p: 2 for p in range(5, 11)}}   # Summe 50 (je Spieler 8/5/4/2/1)
# Trio: 50 ist nicht durch 3 teilbar -> 48, damit jeder ganze Tokens bekommt.
PRIZE_BREAKDOWN_TRIO = {1: 18, 2: 12, 3: 9, 4: 3, 5: 3, 6: 3}                       # Summe 48 (je Spieler 6/4/3/1)
PRIZE_TABLES = {1: PRIZE_BREAKDOWN, 2: PRIZE_BREAKDOWN_DUO, 3: PRIZE_BREAKDOWN_TRIO}
# Standard ab 20.12.: Gratis-Runde (0 Tokens Einsatz) 25 Tokens, breit verteilt --
# Runde mit Einsatz (2 Tokens) 75 Tokens, die vorderen Plätze bekommen spürbar mehr.
FREE_PRIZE_TABLES = {
    1: {1: 5, 2: 4, 3: 3, 4: 3, **{p: 2 for p in range(5, 10)}},          # 25, Top 9 (min. 2, max. 5)
    2: {1: 6, 2: 4, 3: 4, **{p: 2 for p in range(4, 9)}},                   # 24 je Team (3/2/2/1)
    3: {1: 6, 2: 6, 3: 3, 4: 3, 5: 3, 6: 3},                                # 24 je Team (2/2/1)
}
NEW_PRIZE_DEFAULTS_FROM = "2026-12-20 17:25:00"   # ältere Runden behalten ihre bisherige Standardtabelle
PAID_PRIZE_TABLES = {
    1: {1: 7, 2: 6, 3: 5, 4: 4, **{p: 3 for p in range(5, 11)}, **{p: 2 for p in range(11, 26)},
        **{p: 1 for p in range(26, 31)}},                                                           # 75, Top 30
    2: PRIZE_BREAKDOWN_DUO,
    3: PRIZE_BREAKDOWN_TRIO,
}


FORTNITE_LOBBY_MAX = 100


# Fortnite Reload: kleinere Lobby (40 Spieler), Respawns bis spät ins Match.
RELOAD_LOBBY_MAX = 40


def lobby_max(reload=False):
    return RELOAD_LOBBY_MAX if reload else FORTNITE_LOBBY_MAX


def normalize_max_players(max_players, team_size, reload=False):
    """Max. Spieler passend zur Team-Größe: höchstens eine volle Fortnite-Lobby
    (100, bei Reload 40) und immer ein Vielfaches der Team-Größe -- Duo 100 = 50
    Teams, Trio 99 = 33 Teams, Reload-Trio 39 = 13 Teams."""
    team_size = team_size or 1
    capped = max(team_size * 2, min(int(max_players), lobby_max(reload)))
    return capped // team_size * team_size


def is_reload(row):
    """Läuft diese Runde im Reload-Modus?"""
    try:
        return bool(row is not None and row["reload"])
    except (IndexError, KeyError):
        return False


def prize_table(team_size):
    return PRIZE_TABLES.get(team_size or 1, PRIZE_BREAKDOWN)


def parse_prize_input(value):
    """Preisverteilung aus dem Admin-Formular: "50, 35, 25" (Platz 1, 2, 3 ...)
    oder ein Dict {"1": 50, ...}. Liefert {platz: tokens} ohne Nullen, None für
    leer (= Standardtabelle). ValueError bei ungültigen Werten."""
    if value in (None, "", {}, []):
        return None
    if isinstance(value, dict):
        table = {int(k): int(v) for k, v in value.items()}
    else:
        parts = [x.strip() for x in str(value).replace(";", ",").split(",")]
        table = {i + 1: int(x) for i, x in enumerate(parts) if x != ""}
    if any(p < 1 for p in table) or any(v < 0 for v in table.values()):
        raise ValueError("prize")
    table = {p: v for p, v in sorted(table.items()) if v > 0}
    return table or None


def round_prize_table(row):
    """Preisverteilung einer Runde: eigene Tabelle (Turnier) oder Standard."""
    raw = row["prize_json"] if row is not None and "prize_json" in row.keys() else None
    if raw:
        try:
            return {int(k): int(v) for k, v in json.loads(raw).items()}
        except (ValueError, TypeError):
            pass
    if row is not None and "entry_fee" in row.keys() and not row["tournament_id"] \
            and (row["created_at"] or "") >= NEW_PRIZE_DEFAULTS_FROM:
        size = row["team_size"] or 1
        tables = PAID_PRIZE_TABLES if (row["entry_fee"] or 0) > 0 else FREE_PRIZE_TABLES
        if size in tables:
            return dict(tables[size])
    return prize_table(row["team_size"] if row is not None else 1)


# Punkte wie im Fortnite Solo Cash Cup (Epic-Regeln Kapitel 6 Saison 2, Anhang A):
# 1. 60, 2. 53, 3. 49, 4. 47, ab Platz 5 je ein Punkt weniger (5. = 46 ... 50. = 1).
CASH_CUP_PLACEMENT_POINTS = {1: 60, 2: 53, 3: 49, 4: 47, **{p: 51 - p for p in range(5, 51)}}
# Reload Victory Cups (Stand Herbst 2026, laut Turnier-Übersichten; Epics eigene
# Regelseite war nicht abrufbar): dieselbe Kurve, bei 40 Spielern also Platz 1 = 60
# bis Platz 40 = 11. Kill-Punkte legt das Turnier selbst fest. Im Admin-Bereich
# jederzeit anpassbar.
RELOAD_PLACEMENT_POINTS = {p: v for p, v in CASH_CUP_PLACEMENT_POINTS.items() if p <= RELOAD_LOBBY_MAX}


def default_placement_points(reload=False):
    return RELOAD_PLACEMENT_POINTS if reload else CASH_CUP_PLACEMENT_POINTS


def tournament_row(conn, round_row):
    tid = round_row["tournament_id"] if round_row is not None and "tournament_id" in round_row.keys() else None
    return conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone() if tid else None


def tournament_open_lobby(trow):
    """Offener Qualifier: unbegrenzt viele Anmeldungen; gewertet wird pro Spiel nur
    die Hauptlobby (die ersten 100 Spieler im Code), Überlauf-Lobbys verfallen."""
    return bool(trow is not None and "open_lobby" in trow.keys() and trow["open_lobby"]) \
        and tournament_format(trow) == "qualifier"


def round_open_lobby(conn, round_row):
    return tournament_open_lobby(tournament_row(conn, round_row))


# So viele Spieler passen in eine Fortnite-Lobby (benutzerdefiniertes Matchmaking).
LOBBY_CAPACITY = 100


def code_holders_count(conn, round_row):
    """Wie viele Angemeldete dieses Turniers bekommen den Code (Spiel 1, bestätigt,
    noch nicht fürs Finale qualifiziert)?"""
    games = tournament_games(conn, round_row["tournament_id"]) if round_row["tournament_id"] else [round_row]
    if not games:
        return 0
    users = {r["user_id"] for r in conn.execute(
        "SELECT user_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted'", (games[0]["id"],))}
    users -= set(incomplete_team_users(conn, games[0]))      # ohne vollständiges Team kein Code
    if round_row["tournament_id"]:
        users -= qualified_users(conn, round_row["tournament_id"])
    return len(users)


def overflow_possible(conn, round_row):
    """Offener Qualifier MIT mehr Code-Inhabern, als in eine Lobby passen: nur dann kann
    es Überlauf-Lobbys geben, und nur dann muss die Hauptlobby (Lobby 1) bestimmt werden.
    Passen alle in eine Lobby, läuft die Auswertung wie bei jedem Turnier (Mehrheit,
    manuelle Replays ohne Lobby-Kennung, Client-Meldungen ohne Kennung)."""
    if not round_row or not round_row["tournament_id"] or not round_open_lobby(conn, round_row):
        return False
    return code_holders_count(conn, round_row) > LOBBY_CAPACITY


def tournament_prizes(trow):
    try:
        return {int(k): int(v) for k, v in json.loads(trow["prize_json"] or "{}").items()}
    except (ValueError, TypeError):
        return {}


def qualify_overrides(trow):
    """{spiel_nr: anzahl} -- Spiele eines Qualifiers mit abweichender Zahl Qualifizierter."""
    raw = trow["qualify_overrides"] if trow is not None and "qualify_overrides" in trow.keys() else None
    try:
        return {int(k): int(v) for k, v in json.loads(raw or "{}").items() if 1 <= int(v) <= 20}
    except (ValueError, TypeError):
        return {}


def qualify_skip(trow):
    """{spiel_nr: [user_ids]} -- in diesem Spiel gestrichen (zählt dort nicht, der Nächste rückt nach)."""
    raw = trow["qualify_skip"] if trow is not None and "qualify_skip" in trow.keys() else None
    try:
        return {int(k): list(v) for k, v in json.loads(raw or "{}").items()}
    except (ValueError, TypeError, AttributeError):
        return {}


def qualify_count(trow, game_no):
    """Wie viele Teams (Solo: Spieler) sich in diesem Spiel qualifizieren."""
    return qualify_overrides(trow).get(game_no or 1, max(1, trow["qualify_per_game"] or 2))


def parse_qualify_overrides(value):
    """Admin-Eingabe "1:3, 4:1" oder {"1": 3} -> {1: 3, 4: 1}. ValueError bei Unsinn."""
    if value in (None, "", {}):
        return {}
    if isinstance(value, dict):
        items = value.items()
    else:
        items = [part.split(":") for part in str(value).replace(";", ",").split(",") if part.strip()]
    out = {}
    for item in items:
        k, v = item if not isinstance(item, list) or len(item) == 2 else (None, None)
        if k is None:
            raise ValueError("overrides")
        k, v = int(str(k).strip()), int(str(v).strip())
        if not (1 <= k <= 10 and 1 <= v <= 20):
            raise ValueError("overrides")
        out[k] = v
    return out


def game_win_prize(trow):
    """Preisgeld für den Sieger jedes einzelnen Spiels (0 = keins; nie im Qualifier)."""
    if trow is None or "game_win_prize" not in trow.keys() or tournament_format(trow) == "qualifier":
        return 0
    return max(0, trow["game_win_prize"] or 0)


def tournament_prize_pool(conn, trow):
    """Gesamtpreisgeld: Gesamtwertung plus Spielsieg-Preise aller nicht abgesagten Spiele."""
    played = sum(1 for g in tournament_games(conn, trow["id"]) if g["status"] != "cancelled")
    return sum(tournament_prizes(trow).values()) + game_win_prize(trow) * played


def tournament_games(conn, tid):
    return conn.execute(
        "SELECT * FROM scrim_rounds WHERE tournament_id = ? ORDER BY game_no ASC", (tid,)
    ).fetchall()


def tournament_standings(conn, trow):
    """Gesamtwertung: je Spiel Platzierungspunkte + kill_points pro Eliminierung
    (Kills aus den Replay-Eliminierungen), aufsummiert über alle Spiele.
    Solo: eine Zeile pro Spieler. Duo/Trio: eine Zeile pro Team -- Platzierungs-
    punkte für die Team-Platzierung, Kills aller Mitglieder zusammen.
    Sortierung: Punkte, dann Siege, dann Kills, dann beste Platzierung."""
    placement_pts = {int(k): int(v) for k, v in json.loads(trow["placement_json"]).items()}
    kill_pts = trow["kill_points"] or 0
    # Faktor je Spiel für die Platzierungspunkte (z. B. Finaltag 2 doppelt): {"4": 2, ...}
    try:
        factors = {int(k): int(v) for k, v in json.loads(
            (trow["point_factors"] if "point_factors" in trow.keys() else None) or "{}").items()}
    except (ValueError, TypeError):
        factors = {}
    games = tournament_games(conn, trow["id"])
    is_team = bool(games) and (games[0]["team_size"] or 1) > 1
    owners = {}
    entries = {}
    for g in games:
        if g["status"] == "cancelled":
            continue
        participants, resolve = resolve_round_placements(conn, g)
        kills = {}
        for r in conn.execute(
            "SELECT eliminator_epic_id, COUNT(*) AS c FROM round_eliminations "
            "WHERE round_id = ? AND eliminator_epic_id IS NOT NULL GROUP BY eliminator_epic_id",
            (g["id"],),
        ).fetchall():
            kills[r["eliminator_epic_id"].lower()] = r["c"]
        epic = {r["user_id"]: r["epic_account_id"].lower() for r in conn.execute(
            "SELECT ec.user_id, ec.epic_account_id FROM epic_connections ec "
            "JOIN scrim_participants sp ON sp.user_id = ec.user_id WHERE sp.round_id = ?",
            (g["id"],),
        ).fetchall()}
        per_game = {}
        for p in participants:
            if p["status"] != "accepted" or (is_team and p["team_id"] is None):
                continue
            key = ("t", p["team_id"]) if is_team else ("u", p["user_id"])
            entry = entries.setdefault(key, {
                "userId": None if is_team else p["user_id"],
                "username": p["team_name"] if is_team else p["username"],
                "teamId": p["team_id"] if is_team else None,
                "members": {}, "banned": False,
                "total": 0, "kills": 0, "wins": 0, "best": None, "games": {},
            })
            entry["members"][p["user_id"]] = p["username"]
            entry["banned"] = entry["banned"] or bool(p["banned"])
            placement, _src = resolve(p)
            slot = per_game.setdefault(key, {"placement": None, "kills": 0, "dq": None})
            if placement is not None and (slot["placement"] is None or placement < slot["placement"]):
                slot["placement"] = placement
            dq = "dq_reason" in p.keys() and p["dq_reason"]
            if dq:
                slot["dq"] = dq
            if not p["epic_mismatch"] and not dq:      # Kills hängen an der verknüpften Epic-ID
                slot["kills"] += kills.get(epic.get(p["user_id"], ""), 0)
        for key, slot in per_game.items():
            entry = entries[key]
            placement, k = slot["placement"], slot["kills"]
            pts = (placement_pts.get(placement, 0) * factors.get(g["game_no"] or 1, 1) if placement else 0) + kill_pts * k
            entry["games"][g["game_no"]] = {"placement": placement, "kills": k, "points": pts}
            if slot.get("dq"):
                entry["games"][g["game_no"]]["dq"] = slot["dq"]
            entry["total"] += pts
            entry["kills"] += k
            if placement == 1:
                entry["wins"] += 1
            if placement and (entry["best"] is None or placement < entry["best"]):
                entry["best"] = placement
    if is_team:
        for key in entries:
            row = conn.execute("SELECT owner_id FROM teams WHERE id = ?", (key[1],)).fetchone()
            owners[key[1]] = row["owner_id"] if row else None
    # Gesperrte Spieler (bzw. Teams mit einem gesperrten Mitglied) fallen aus der Wertung
    rows = [r for r in entries.values() if not r["banned"]]
    # Gleichstand wie bei Epic: mehr Siege, mehr Eliminierungen, bessere Durchschnittsplatzierung
    def avg_place(r):
        places = [g["placement"] for g in r["games"].values() if g["placement"]]
        return sum(places) / len(places) if places else 999
    rows.sort(key=lambda r: (-r["total"], -r["wins"], -r["kills"], avg_place(r), r["best"] or 999, r["username"] or ""))
    prizes = tournament_prizes(trow)
    win_prize = game_win_prize(trow)
    # Storm Split: mehrere Sieger in einem Spiel -> der Spielsieg-Preis wird auf sie aufgeteilt
    winners_per_game = {}
    for r in rows:
        for gno, g in r["games"].items():
            if g["placement"] == 1:
                winners_per_game[gno] = winners_per_game.get(gno, 0) + 1
    for i, r in enumerate(rows, start=1):
        r["rank"] = i
        r["placePrize"] = prizes.get(i, 0)
        owner_id = owners.get(r["teamId"])
        ids = sorted(r["members"], key=lambda uid: (uid != owner_id, uid))
        n = len(ids) or 1
        # Spielsieg je Mitglied, abgerundet: 10 für ein Duo -> je 5; bei zwei Siegern 5 pro Duo -> je 2
        won = [gno for gno, g in r["games"].items() if g["placement"] == 1]
        win_each = sum((win_prize // max(1, winners_per_game.get(gno, 1))) // n for gno in won)
        r["winPrize"] = win_each * n
        r["prize"] = r["placePrize"] + r["winPrize"]
        # Platz-Preisgeld gleichmäßig auf die Mitglieder, ein Rest der Reihe nach ab dem Owner
        base, rest = divmod(r["placePrize"], len(ids)) if ids else (0, 0)
        r["shares"] = {uid: base + (1 if k < rest else 0) + win_each for k, uid in enumerate(ids)}
        r["winShares"] = {uid: win_each for uid in ids}
        r["members"] = [{"userId": uid, "username": r["members"][uid]} for uid in ids]
    # Epic-Namen für die Team-Ansicht (Tageswertung/Combined antippen)
    epic_names = {}
    all_ids = [m["userId"] for r in rows for m in r["members"]]
    for i in range(0, len(all_ids), 500):
        chunk = all_ids[i:i + 500]
        for e in conn.execute(f"SELECT user_id, display_name FROM epic_connections WHERE user_id IN ({','.join('?' * len(chunk))})",
                              chunk).fetchall():
            epic_names[e["user_id"]] = e["display_name"]
    for r in rows:
        for m in r["members"]:
            m["epicName"] = epic_names.get(m["userId"])
    return games, rows


TOURNAMENT_FORMATS = ("points", "qualifier", "final")
TOURNAMENT_FORMAT_LABEL = {"points": "Gesamtwertung", "qualifier": "Qualifier", "final": "Finale"}


def tournament_format(trow):
    f = trow["format"] if trow is not None and "format" in trow.keys() else None
    return f if f in TOURNAMENT_FORMATS else "points"


def tournament_started(conn, tid):
    games = tournament_games(conn, tid)
    return bool(games) and (any(g["status"] != "open" for g in games)
                            or parse_iso(games[0]["starts_at"]) <= datetime.now(timezone.utc))


def _game_entrants(conn, game):
    """Rangfolge eines abgeschlossenen Spiels: [(platz, entrant, team_id, [user_ids], name, gesperrt)],
    bester zuerst. Team-Spiele: ein Eintrag pro Team (beste Platzierung der Mitglieder).
    Gesperrte bleiben in der Liste (ihr Platz ist bekannt), qualifizieren sich aber nie."""
    rows = conn.execute(
        "SELECT sp.user_id, sp.team_id, sp.placement, u.username, u.banned, t.name AS team_name "
        "FROM scrim_participants sp JOIN users u ON u.id = sp.user_id LEFT JOIN teams t ON t.id = sp.team_id "
        "WHERE sp.round_id = ? AND sp.status = 'accepted'", (game["id"],)).fetchall()
    team = (game["team_size"] or 1) > 1
    groups = {}
    for r in rows:
        if team and r["team_id"] is None:
            continue
        key = f"t:{r['team_id']}" if team else f"u:{r['user_id']}"
        g = groups.setdefault(key, {"place": None, "team_id": r["team_id"] if team else None, "users": [],
                                    "name": r["team_name"] if team else r["username"], "banned": False})
        g["users"].append(r["user_id"])
        g["banned"] = g["banned"] or bool(r["banned"])
        if r["placement"] and (g["place"] is None or r["placement"] < g["place"]):
            g["place"] = r["placement"]
    ranked = [(g["place"], k, g["team_id"], sorted(g["users"]), g["name"], g["banned"])
              for k, g in groups.items() if g["place"]]
    return sorted(ranked)


def qualifier_entrants_elsewhere(conn, trow):
    """Schon über einen ANDEREN Qualifier desselben Finales qualifiziert (Team bzw.
    Spieler und jedes einzelne Mitglied)."""
    entrants, users = set(), set()
    if not trow["final_id"]:
        return entrants, users
    for q in conn.execute(
        "SELECT q.entrant, q.user_ids FROM tournament_qualifications q JOIN tournaments t ON t.id = q.qualifier_id "
        "WHERE t.final_id = ? AND q.qualifier_id != ?", (trow["final_id"], trow["id"])).fetchall():
        entrants.add(q["entrant"])
        users.update(json.loads(q["user_ids"]))
    return entrants, users


def process_qualifier(conn, trow):
    """Qualifier: nach jedem abgeschlossenen Spiel kommen die besten
    qualify_per_game Teams (Solo: Spieler) ins Finale -- wer schon qualifiziert ist
    (in diesem oder einem anderen Qualifier desselben Finales), zählt nicht mehr,
    der Nächste rückt nach. Idempotent: rechnet alles neu und gleicht nur die
    Unterschiede ab (z. B. nach einer Admin-Korrektur), solange das Finale noch
    nicht begonnen hat. Committet nicht."""
    tid = trow["id"]
    taken, taken_users = qualifier_entrants_elsewhere(conn, trow)
    elsewhere, elsewhere_users = set(taken), set(taken_users)
    keep_double = "keep_double_qualified" in trow.keys() and bool(trow["keep_double_qualified"])
    doubles = []
    target = {}
    for g in tournament_games(conn, tid):
        if g["status"] != "completed":
            continue
        per_game = qualify_count(trow, g["game_no"])
        skip_users = set(qualify_skip(trow).get(g["game_no"] or 1, []))
        n = 0
        known_above = 0
        pending = {r["user_id"] for r in conn.execute(
            "SELECT user_id FROM epic_claims WHERE round_id = ? AND status = 'open'", (g["id"],)).fetchall()}
        for place, entrant, team_id, users, name, banned in _game_entrants(conn, g):
            if n >= per_game:
                break
            if pending & set(users):
                # Epic-Zuordnung noch offen: der Platz ist reserviert -- weder vergeben
                # noch an den Nächsten weitergereicht (zählt wie eine Lücke davor).
                title_wait = f"Epic-Zuordnung offen: {trow['title'] or 'Qualifier'} · Spiel {g['game_no']}"
                if place - known_above <= per_game and not conn.execute(
                        "SELECT 1 FROM notifications WHERE title = ? AND link = ?", (title_wait, f"round:{g['id']}")).fetchone():
                    notify_admins(conn, "epic_claim_wait", title_wait,
                                  f"Platz {place} in Spiel {g['game_no']} gehört einem Epic-Konto, dessen Zuordnung noch "
                                  f"offen ist („{name}“). Der Finalplatz wird erst vergeben, wenn du sie im Admin-Bereich "
                                  f"(Übersicht → Turnier → Offene Epic-Zuordnungen) bestätigst oder ablehnst.",
                                  link=f"round:{g['id']}")
                continue

            # Plätze davor, die keinem Team zugeordnet sind (z. B. fehlt das Replay des
            # Siegers), könnten noch nicht qualifizierte Teams sein -- sie zählen als
            # belegt. Rein kommt nur, wer auch dann sicher unter den Besten ist.
            unknown_above = max(0, place - 1 - known_above)
            known_above += 1
            if skip_users & set(users):
                continue                  # vom Admin in diesem Spiel gestrichen -> der Nächste rückt nach
            if keep_double and not banned and (entrant in taken or taken_users & set(users)):
                # Schon qualifiziert (an einem anderen Tag oder in einem früheren Spiel dieses Tages):
                # belegt hier trotzdem einen der Plätze (angezeigt als „schon qualifiziert“) --
                # niemand rückt dafür nach.
                if n + unknown_above >= per_game:
                    break
                doubles.append((g["id"], g["game_no"], entrant, team_id, users, name, place))
                n += 1
                continue
            if banned or entrant in taken or taken_users & set(users):
                continue
            if n + unknown_above >= per_game:
                title_gap = f"Aktion nötig: {trow['title'] or 'Qualifier'} · Spiel {g['game_no']}"
                if not conn.execute("SELECT 1 FROM notifications WHERE title = ? AND link = ?",
                                    (title_gap, f"round:{g['id']}")).fetchone():
                    notify_admins(conn, "qualifier_gap", title_gap,
                                  f"In Spiel {g['game_no']} fehlen Platzierungen vor Platz {place} – solange vergibt "
                                  f"ScrimPass dort keine weiteren Finalplätze. Trag die fehlenden Platzierungen im "
                                  f"Admin-Bereich nach (Ergebnisse des Spiels). Waren die Plätze davor nicht angemeldete "
                                  f"Spieler (z. B. Code weitergegeben)? Dann im Admin-Bereich beim Spiel auf "
                                  f"„Lücken = Fremde“ klicken – die Angemeldeten rücken auf.", link=f"round:{g['id']}")
                break
            target[entrant] = {"round_id": g["id"], "game_no": g["game_no"], "team_id": team_id,
                               "users": users, "name": name, "place": place}
            taken.add(entrant)
            taken_users.update(users)
            n += 1
    conn.execute("DELETE FROM qualifier_doubles WHERE qualifier_id = ?", (tid,))
    conn.executemany("INSERT INTO qualifier_doubles (qualifier_id, round_id, game_no, entrant, team_id, user_ids, name, place) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     [(tid, rid, gno, ent, team, json.dumps(us), nm, pl) for rid, gno, ent, team, us, nm, pl in doubles])
    current = {q["entrant"]: q for q in conn.execute(
        "SELECT * FROM tournament_qualifications WHERE qualifier_id = ?", (tid,)).fetchall()}
    final = conn.execute("SELECT * FROM tournaments WHERE id = ?", (trow["final_id"],)).fetchone() \
        if trow["final_id"] else None
    final_locked = bool(final) and tournament_started(conn, final["id"])
    title = trow["title"] or "Qualifier"
    for entrant, t in target.items():
        q = current.get(entrant)
        if q:
            if q["round_id"] != t["round_id"] or q["place"] != t["place"]:
                conn.execute("UPDATE tournament_qualifications SET round_id = ?, game_no = ?, place = ? WHERE id = ?",
                             (t["round_id"], t["game_no"], t["place"], q["id"]))
            continue
        if final_locked:
            # Das Finale läuft schon -- nachträglich niemanden mehr hineinsetzen.
            notify_admins(conn, "qualifier_late", f"Aktion nötig: {title}",
                          f"„{t['name']}“ hätte sich nach einer Korrektur in Spiel {t['game_no']} qualifiziert, "
                          f"das Finale hat aber schon begonnen. Bitte von Hand entscheiden.")
            continue
        qid = conn.execute(
            "INSERT INTO tournament_qualifications (qualifier_id, round_id, game_no, entrant, team_id, user_ids, name, "
            "place, final_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (tid, t["round_id"], t["game_no"], entrant, t["team_id"], json.dumps(t["users"]), t["name"], t["place"],
             trow["final_id"], now_iso())).lastrowid
        for uid in t["users"]:
            create_notification(
                conn, uid, "qualified", "🏆 Fürs Finale qualifiziert!",
                f"Platz {t['place']} in Spiel {t['game_no']} – du bist automatisch fürs Finale angemeldet.",
                link=f"round:{t['round_id']}")
        if final:
            register_qualification(conn, conn.execute(
                "SELECT * FROM tournament_qualifications WHERE id = ?", (qid,)).fetchone())
        # Platz in den übrigen Quali-Tagen desselben Finales wieder freigeben
        drop_from_other_qualifiers(conn, trow, t["users"])
    for entrant, q in current.items():
        if entrant in target:
            continue
        if final_locked:
            notify_admins(conn, "qualifier_late", f"Aktion nötig: {title}",
                          f"„{q['name']}“ wäre nach einer Korrektur nicht mehr qualifiziert, das Finale hat aber "
                          f"schon begonnen. Bitte von Hand entscheiden.")
            continue
        unregister_qualification(conn, q)
        conn.execute("DELETE FROM tournament_qualifications WHERE id = ?", (q["id"],))
        for uid in json.loads(q["user_ids"]):
            create_notification(conn, uid, "qualified_revoked", "Qualifikation korrigiert",
                                "Nach einer Korrektur bist du leider nicht mehr fürs Finale qualifiziert.")
    # Qualifizierte spielen die übrigen, noch nicht begonnenen Qualifier-Spiele nicht mehr.
    drop_qualified_from_later_games(conn, tid)


def drop_from_other_qualifiers(conn, trow, user_ids):
    """Wer sich qualifiziert hat, braucht die übrigen Quali-Tage desselben Finales
    nicht mehr: seine Anmeldungen dort (bei Teams das ganze Team) werden entfernt,
    Gebühren erstattet, der Platz wird frei. Nur Qualifier, die noch nicht begonnen
    haben. Committet nicht."""
    if not trow["final_id"] or not user_ids:
        return
    now = datetime.now(timezone.utc)
    for q in conn.execute("SELECT * FROM tournaments WHERE final_id = ? AND id != ?",
                          (trow["final_id"], trow["id"])).fetchall():
        games = tournament_games(conn, q["id"])
        if not games:
            continue
        first = games[0]
        if first["status"] != "open" or parse_iso(first["starts_at"]) <= now:
            continue
        marks = ",".join("?" * len(user_ids))
        rows = conn.execute(f"SELECT user_id, team_id FROM scrim_participants WHERE round_id = ? AND user_id IN ({marks})",
                            (first["id"], *user_ids)).fetchall()
        if not rows:
            continue
        users = {r["user_id"] for r in rows}
        # ganzes Team austragen (auch ein Mitglied, das nicht im qualifizierten Team stand)
        for team_id in {r["team_id"] for r in rows if r["team_id"]}:
            users.update(r["user_id"] for r in conn.execute(
                "SELECT user_id FROM scrim_participants WHERE round_id = ? AND team_id = ?", (first["id"], team_id)).fetchall())
        users = sorted(users)
        refunded = refund_round_entries(conn, first["id"], users)
        for uid in users:
            refund_welcome_entry(conn, first["id"], uid)
        conn.execute(f"DELETE FROM scrim_participants WHERE round_id = ? AND user_id IN ({','.join('?' * len(users))})",
                     (first["id"], *users))
        mirror_tournament_entry(conn, first)
        qualified = set(user_ids)
        mate = conn.execute(f"SELECT username FROM users WHERE id IN ({','.join('?' * len(qualified))}) LIMIT 1",
                            tuple(qualified)).fetchone()
        for uid in users:
            if uid in qualified:
                text = "Du bist schon im Finale – für diesen Quali-Tag bist du abgemeldet."
            else:
                text = "Dein Mate ist schon im Finale – melde dich gern mit einem anderen Mate neu an."
            create_notification(
                conn, uid, "qualified", f"{q['title'] or 'Qualifier'}: Anmeldung entfernt",
                text + (" Deine Teilnahmegebühr wurde erstattet." if uid in refunded else ""), link=f"round:{first['id']}")


def already_qualified_for_final(conn, trow, user_ids):
    """Ist einer dieser Spieler über einen Qualifier desselben Finales schon qualifiziert?"""
    if tournament_format(trow) != "qualifier" or not trow["final_id"]:
        return False
    wanted = set(user_ids)
    for q in conn.execute(
            "SELECT q.user_ids FROM tournament_qualifications q JOIN tournaments t ON t.id = q.qualifier_id "
            "WHERE t.final_id = ?", (trow["final_id"],)).fetchall():
        if wanted & set(json.loads(q["user_ids"])):
            return True
    return False


def drop_qualified_from_later_games(conn, tid):
    users = qualified_users(conn, tid)
    if not users:
        return
    now = datetime.now(timezone.utc)
    marks = ",".join("?" * len(users))
    for g in tournament_games(conn, tid):
        if g["status"] == "open" and parse_iso(g["starts_at"]) > now and (g["game_no"] or 1) > 1:
            conn.execute(f"DELETE FROM scrim_participants WHERE round_id = ? AND user_id IN ({marks})",
                         (g["id"], *users))


def qualified_users(conn, tid):
    users = set()
    for q in conn.execute("SELECT user_ids FROM tournament_qualifications WHERE qualifier_id = ?", (tid,)).fetchall():
        users.update(json.loads(q["user_ids"]))
    return users


def register_qualification(conn, q):
    """Trägt ein qualifiziertes Team (bzw. einen Spieler) ins Finale ein: alle
    Mitglieder, bestätigt, ohne Teilnahmegebühr, für alle Finalspiele."""
    if not q or not q["final_id"] or q["registered_at"]:
        return
    games = tournament_games(conn, q["final_id"])
    if not games:
        return
    g1 = games[0]
    for uid in json.loads(q["user_ids"]):
        if conn.execute("SELECT 1 FROM scrim_participants WHERE round_id = ? AND user_id = ?", (g1["id"], uid)).fetchone():
            conn.execute("UPDATE scrim_participants SET status = 'accepted', team_id = ? WHERE round_id = ? AND user_id = ?",
                         (q["team_id"], g1["id"], uid))
            continue
        conn.execute(
            "INSERT INTO scrim_participants (round_id, user_id, entry_paid, team_id, status, entry_source, via_invite) "
            "VALUES (?, ?, 1, ?, 'accepted', 'qualified', 0)", (g1["id"], uid, q["team_id"]))
    conn.execute("UPDATE tournament_qualifications SET registered_at = ? WHERE id = ?", (now_iso(), q["id"]))
    sync_tournament_entries(conn, q["final_id"])


def unregister_qualification(conn, q):
    if not q["final_id"] or not q["registered_at"]:
        return
    games = tournament_games(conn, q["final_id"])
    if not games:
        return
    users = json.loads(q["user_ids"])
    marks = ",".join("?" * len(users))
    conn.execute(f"DELETE FROM scrim_participants WHERE round_id = ? AND entry_source = 'qualified' AND user_id IN ({marks})",
                 (games[0]["id"], *users))
    sync_tournament_entries(conn, q["final_id"])


def link_qualifier_final(conn, trow, final_id):
    """Verknüpft einen Qualifier mit einem Finale (oder löst die Verknüpfung, solange
    niemand eingetragen ist). Schon Qualifizierte werden sofort ins Finale eingetragen."""
    if final_id == trow["final_id"]:
        return None
    if trow["final_id"] and conn.execute(
            "SELECT 1 FROM tournament_qualifications WHERE qualifier_id = ? AND registered_at IS NOT NULL",
            (trow["id"],)).fetchone():
        return "Aus diesem Qualifier sind schon Teams im Finale eingetragen – das Finale lässt sich nicht mehr wechseln."
    if final_id:
        final = conn.execute("SELECT * FROM tournaments WHERE id = ?", (final_id,)).fetchone()
        if not final or tournament_format(final) != "final":
            return "Bitte ein Turnier der Art „Finale“ auswählen."
        fg, qg = tournament_games(conn, final_id), tournament_games(conn, trow["id"])
        if fg and qg and (fg[0]["team_size"] or 1) != (qg[0]["team_size"] or 1):
            return "Finale und Qualifier brauchen dieselbe Team-Größe."
        if tournament_started(conn, final_id):
            return "Dieses Finale hat schon begonnen."
    conn.execute("UPDATE tournaments SET final_id = ? WHERE id = ?", (final_id, trow["id"]))
    conn.execute("UPDATE tournament_qualifications SET final_id = ? WHERE qualifier_id = ?", (final_id, trow["id"]))
    if final_id:
        for q in conn.execute("SELECT * FROM tournament_qualifications WHERE qualifier_id = ?", (trow["id"],)).fetchall():
            register_qualification(conn, q)
    return None


def qualifications_out(conn, where, args):
    return [{
        "qualifierId": q["qualifier_id"], "qualifierTitle": q["qtitle"] or "Qualifier",
        "gameNo": q["game_no"], "roundId": q["round_id"], "place": q["place"], "name": q["name"],
        "teamId": q["team_id"], "registered": bool(q["registered_at"]),
        "members": [{"userId": u, "username": (conn.execute("SELECT username FROM users WHERE id = ?", (u,)).fetchone()
                                               or {"username": None})["username"]} for u in json.loads(q["user_ids"])],
    } for q in conn.execute(
        "SELECT q.*, t.title AS qtitle FROM tournament_qualifications q JOIN tournaments t ON t.id = q.qualifier_id "
        f"WHERE {where} ORDER BY q.qualifier_id, q.game_no, q.place", args).fetchall()]


def earlier_final_qualifiers(conn, trow):
    """Wer ist über irgendeinen Qualifier desselben Finales schon qualifiziert -- mit Zeitpunkt des
    Spiels, damit das Leaderboard späterer Spiele "Schon qualifiziert" anzeigen kann."""
    if not trow["final_id"]:
        return {}
    out = {}
    for q in conn.execute(
            "SELECT q.user_ids, q.game_no, r.starts_at, t.title FROM tournament_qualifications q "
            "JOIN tournaments t ON t.id = q.qualifier_id JOIN scrim_rounds r ON r.id = q.round_id "
            "WHERE t.final_id = ? ORDER BY r.starts_at", (trow["final_id"],)).fetchall():
        for u in json.loads(q["user_ids"]):
            out.setdefault(u, {"startsAt": q["starts_at"], "gameNo": q["game_no"], "title": q["title"]})
    return out


def qualifier_double_spots(conn, tid):
    """{spiel_nr: anzahl} Plätze, die an schon Qualifizierte gingen (keep_double) -- zählen nicht
    als neue Finalplätze."""
    return {r["game_no"]: r["n"] for r in conn.execute(
        "SELECT game_no, COUNT(*) AS n FROM qualifier_doubles WHERE qualifier_id = ? GROUP BY game_no", (tid,))}


def qualifier_doubles_out(conn, trow):
    """Teams, die hier einen Finalplatz belegt haben, aber schon an einem anderen Tag
    qualifiziert waren (keep_double_qualified) -- Anzeige wie Qualifizierte."""
    return [{
        "qualifierId": d["qualifier_id"], "qualifierTitle": trow["title"] or "Qualifier",
        "gameNo": d["game_no"], "roundId": d["round_id"], "place": d["place"], "name": d["name"],
        "teamId": d["team_id"], "registered": True, "alreadyQualified": True,
        "members": [{"userId": u, "username": (conn.execute("SELECT username FROM users WHERE id = ?", (u,)).fetchone()
                                               or {"username": None})["username"]} for u in json.loads(d["user_ids"])],
    } for d in conn.execute("SELECT * FROM qualifier_doubles WHERE qualifier_id = ? ORDER BY game_no, place",
                            (trow["id"],)).fetchall()]


def notify_admins(conn, kind, title, text, link=None):
    for admin_id in ADMIN_USER_IDS:
        create_notification(conn, admin_id, kind, title, text, link=link)


def pay_game_wins(conn, trow, games, rows):
    """Spielsieg-Prämie je abgeschlossenem Spiel sofort gutschreiben (idempotent, Korrekturen als Differenz).
    Storm Split: mehrere Sieger teilen sich die Prämie (10 -> 5 pro Duo -> je 2, abgerundet)."""
    win_prize = game_win_prize(trow)
    if not win_prize:
        return
    for g in games:
        if g["status"] != "completed":
            continue
        gno = g["game_no"] or 1
        winners = [r for r in rows if (r["games"].get(gno) or {}).get("placement") == 1]
        target = {}
        for r in winners:
            ids = list(r["shares"])
            each = (win_prize // len(winners)) // (len(ids) or 1)
            for uid in ids:
                if each:
                    target[uid] = each
        existing = {x["user_id"]: x["amount"] for x in conn.execute(
            "SELECT user_id, amount FROM game_win_awards WHERE round_id = ?", (g["id"],)).fetchall()}
        for uid in set(target) | set(existing):
            delta = target.get(uid, 0) - existing.get(uid, 0)
            if not delta:
                continue
            add_round_winnings(conn, uid, delta, 1, "tournament_reward", f"tg{g['id']}")
            conn.execute("INSERT INTO game_win_awards (round_id, user_id, amount) VALUES (?, ?, ?) "
                         "ON CONFLICT(round_id, user_id) DO UPDATE SET amount = excluded.amount",
                         (g["id"], uid, target.get(uid, 0)))
            if delta > 0 and not existing.get(uid):
                create_notification(conn, uid, "match_result", f"🏆 Spiel {gno} gewonnen!",
                                    f"Du hast Spiel {gno} im {trow['title'] or 'Turnier'} gewonnen – "
                                    f"+{target[uid]} Tokens (auszahlbar).", link=f"round:{g['id']}")


def trow_force_settle(trow):
    return "force_settle" in trow.keys() and bool(trow["force_settle"])


def settle_tournament_if_done(conn, tid):
    """Sind alle Spiele abgeschlossen, bekommt die Gesamtwertung ihr Preisgeld
    (Tokens = Euro, auszahlbar; bei Teams aufgeteilt auf die Mitglieder).
    Idempotent: bei späteren Korrekturen einzelner Spiele wird nur die Differenz gebucht."""
    trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone()
    if not trow:
        return
    if tournament_format(trow) == "qualifier":
        # Kein Gesamtpreisgeld: jedes Spiel vergibt Finalplätze.
        process_qualifier(conn, trow)
        games = [g for g in tournament_games(conn, tid) if g["status"] != "cancelled"]
        if games and all(g["status"] == "completed" for g in games):
            conn.execute("UPDATE tournaments SET settled_at = COALESCE(settled_at, ?) WHERE id = ?", (now_iso(), tid))
        return
    games, rows = tournament_standings(conn, trow)
    games = [g for g in games if g["status"] != "cancelled"]
    # Spielsieg-Prämie gleich nach jedem Spiel (nicht erst am Ende)
    pay_game_wins(conn, trow, games, rows)
    if not games or any(g["status"] != "completed" for g in games):
        return
    if not trow["settled_at"] and tournament_format(trow) == "final" \
            and any(not g["replay_complete"] for g in games) and not trow_force_settle(trow):
        # Finale: Preisgeld erst, wenn jedes Spiel vollständig ausgewertet ist (alle Plätze da)
        return
    target, rank_of = {}, {}
    for r in rows:
        for uid, amount in r["shares"].items():
            rank_of[uid] = r["rank"]
            amount -= r.get("winShares", {}).get(uid, 0)     # Spielsiege sind schon ausgezahlt
            if amount:
                target[uid] = amount
    existing = {r["user_id"]: r["amount"] for r in conn.execute(
        "SELECT user_id, amount FROM tournament_awards WHERE tournament_id = ?", (tid,)).fetchall()}
    for uid in set(target) | set(existing):
        delta = target.get(uid, 0) - existing.get(uid, 0)
        if not delta:
            continue
        add_round_winnings(conn, uid, delta, 1, "tournament_reward", f"t{tid}")
        conn.execute(
            "INSERT INTO tournament_awards (tournament_id, user_id, amount) VALUES (?, ?, ?) "
            "ON CONFLICT(tournament_id, user_id) DO UPDATE SET amount = excluded.amount",
            (tid, uid, target.get(uid, 0)),
        )
        if target.get(uid, 0) > 0 and not existing.get(uid):
            create_notification(conn, uid, "match_result", f"{trow['title'] or 'Turnier'} ausgewertet",
                                f"Gesamtplatz {rank_of.get(uid)} – du hast {target[uid]} Tokens gewonnen.")
    if not trow["settled_at"]:
        # Beim ersten Abrechnen erfahren auch alle ohne Preisgeld ihren Gesamtplatz.
        for uid, rank in rank_of.items():
            if not target.get(uid) and not existing.get(uid):
                create_notification(conn, uid, "match_result", f"{trow['title'] or 'Turnier'} ausgewertet",
                                    f"Gesamtplatz {rank} – diesmal ohne Preisgeld.")
    conn.execute("UPDATE tournaments SET settled_at = COALESCE(settled_at, ?) WHERE id = ?", (now_iso(), tid))


def tournament_format_fields(conn, trow):
    fmt = tournament_format(trow)
    out = {"format": fmt, "formatLabel": TOURNAMENT_FORMAT_LABEL[fmt]}
    if fmt == "qualifier":
        final = conn.execute("SELECT id, title FROM tournaments WHERE id = ?", (trow["final_id"],)).fetchone() \
            if trow["final_id"] else None
        fg = tournament_games(conn, final["id"]) if final else []
        out.update({
            "qualifyPerGame": trow["qualify_per_game"] or 2,
            "qualifyOverrides": qualify_overrides(trow), "doubleSpots": qualifier_double_spots(conn, trow["id"]),
            "earlierQualified": earlier_final_qualifiers(conn, trow),
            "openLobby": tournament_open_lobby(trow),
            "finalId": final["id"] if final else None, "finalTitle": final["title"] if final else None,
            "finalRoundId": fg[0]["id"] if fg else None,
            "finalStartsAt": fg[0]["starts_at"] if fg else None,
            "qualified": sorted(qualifications_out(conn, "q.qualifier_id = ?", (trow["id"],)) + qualifier_doubles_out(conn, trow),
                                key=lambda q: (q["gameNo"] or 0, q["place"] or 0)),
        })
    elif fmt == "final":
        out.update({
            "qualified": qualifications_out(conn, "q.final_id = ?", (trow["id"],)),
            "qualifiers": [{"id": q["id"], "title": q["title"], "qualifyPerGame": q["qualify_per_game"], "games": q["games"]}
                           for q in conn.execute("SELECT * FROM tournaments WHERE final_id = ? ORDER BY id", (trow["id"],))],
        })
    return out


def tournament_public(conn, trow, include_standings=False):
    games = tournament_games(conn, trow["id"])
    out = {
        "id": trow["id"], "title": trow["title"], "games": trow["games"], "killPoints": trow["kill_points"],
        "placementPoints": {int(k): v for k, v in json.loads(trow["placement_json"]).items()},
        "pointFactors": json.loads((trow["point_factors"] if "point_factors" in trow.keys() else None) or "{}"),
        "prizes": tournament_prizes(trow), "prizePool": tournament_prize_pool(conn, trow),
        "gameWinPrize": game_win_prize(trow),
        "settled": bool(trow["settled_at"]),
        "rounds": [{"id": g["id"], "gameNo": g["game_no"], "startsAt": g["starts_at"], "status": g["status"],
                    "hasCode": bool(g["match_code"]), "postponed": bool(g["postponed_count"]),
                    "resultsPending": results_pending(conn, g)} for g in games],
        "teamSize": (games[0]["team_size"] or 1) if games else 1,
        "reload": is_reload(games[0]) if games else False,
        **tournament_format_fields(conn, trow),
    }
    if include_standings:
        _g, rows = tournament_standings(conn, trow)
        out["standings"] = [{k: v for k, v in r.items() if k not in ("banned", "shares")} for r in rows]
    return out


def berlin_time(dt_utc):
    """UTC -> deutsche Zeit (für Texte an Spieler)."""
    try:
        from zoneinfo import ZoneInfo
        return dt_utc.astimezone(ZoneInfo("Europe/Berlin"))
    except Exception:
        return dt_utc + timedelta(hours=1)


def registration_opens_at(row):
    return row["registration_opens_at"] if "registration_opens_at" in row.keys() else None


def registration_not_open_yet(row, now=None):
    opens = registration_opens_at(row)
    return bool(opens) and parse_iso(opens) > (now or datetime.now(timezone.utc))


def registration_closed(row, now=None):
    closes = row["registration_closes_at"] if "registration_closes_at" in row.keys() else None
    if not closes:
        return False
    return parse_iso(closes) <= (now or datetime.now(timezone.utc))


def round_slot_counts(conn, round_row):
    """(Spieler auf Einladungsplätzen, Spieler auf öffentlichen Plätzen)."""
    rows = conn.execute(
        "SELECT via_invite, COUNT(*) AS c FROM scrim_participants WHERE round_id = ? GROUP BY via_invite",
        (round_row["id"],),
    ).fetchall()
    counts = {r["via_invite"]: r["c"] for r in rows}
    return counts.get(1, 0), counts.get(0, 0)


# Beendete Turniere bleiben so lange in der Turnier-Übersicht stehen.
TOURNAMENT_LIST_KEEP = timedelta(days=10)
# Beendete Finals (z. B. Let's Max) bleiben länger im Turniere-Tab stehen -- ihre Quali-Tage genauso lange wie das Finale.
TOURNAMENT_FINAL_LIST_KEEP = timedelta(days=90)
# Beendete Runden/Turniere bleiben so lange in "Offene Runden" stehen.
OPEN_LIST_KEEP_FINISHED = timedelta(hours=24)
# Filter "Beendete Runden": so lange bleibt eine beendete Scrim-Runde dort sichtbar (die neuesten 100)
# -- auch alte Runden mit Auszahlungen sollen dort nachzulesen sein.
COMPLETED_LIST_KEEP = timedelta(days=365)


def _neg_ts(value):
    """Sortierschlüssel: neueste Zeit zuerst (für aufsteigende Sortierung)."""
    return "".join(chr(0x10FFFF - ord(c)) for c in (value or ""))


def single_round_begun(r):
    """Beginn einer Einzelrunde: der spätere von Startzeit und Code."""
    st = parse_iso(r["starts_at"])
    if r["match_code_set_at"]:
        st = max(st, parse_iso(r["match_code_set_at"]))
    return st


def awaiting_replay(row):
    """Gespielte Runde ohne Aufzeichnung, die auf ein Replay wartet (Replay-Anfrage des Admins)."""
    return bool(row is not None and "held_reason" in row.keys() and row["held_reason"] == "replay")


def public_round_status(row):
    """Für die Seite: eine Runde, die nur noch auf ein Replay wartet, gilt als beendet."""
    return "completed" if awaiting_replay(row) else row["status"]


def round_phase(conn, row, now=None):
    """('upcoming' | 'live' | 'finished' | 'cancelled', Endzeit oder None) einer
    Runde -- bei Mehrspiel-Turnieren für das ganze Turnier: live ab Start von
    Spiel 1, beendet erst, wenn alle Spiele abgeschlossen sind."""
    now = now or datetime.now(timezone.utc)
    games = tournament_games(conn, row["tournament_id"]) if row["tournament_id"] else [row]
    if all(g["status"] == "cancelled" for g in games):
        ends = [parse_iso(g["cancelled_at"]) for g in games if g["cancelled_at"]]
        return "cancelled", (max(ends) if ends else None)
    if all(g["status"] in ("completed", "cancelled") for g in games):
        ends = [parse_iso(g["completed_at"]) for g in games if g["completed_at"]]
        return "finished", (max(ends) if ends else None)
    if any(awaiting_replay(g) for g in games):
        return "finished", (parse_iso(games[0]["held_at"]) if games[0]["held_at"] else None)
    if any(g["status"] == "open" and g["held_reason"] for g in games):
        return "held", None            # Beginn aufgeschoben -- der Veranstalter entscheidet
    if now >= parse_iso(games[0]["starts_at"]):
        return "live", None
    return "upcoming", None


def match_code_view(conn, row, accepted, now=None, user_id=None):
    """Was die Schlüssel-Karte zeigt. Nur für bestätigte Teilnehmer. Der Schlüssel
    erscheint frühestens MATCH_CODE_REVEAL_BEFORE vor dem Start und verschwindet
    MATCH_CODE_SHOW_FOR nach seinem Erscheinen. Bei Turnieren geht es immer um
    das aktuelle Spiel: ist dessen Schlüssel abgelaufen, zeigt die Karte schon
    das nächste Spiel (erst wartend, dann mit neuem Schlüssel)."""
    now = now or datetime.now(timezone.utc)
    out = {"matchCode": None, "matchCodePending": False, "matchCodeWaiting": False, "matchCodeExpired": False,
           "matchCodeAt": None, "matchCodeGame": None, "matchCodeStart": None, "matchCodePostponed": False}
    if user_id:
        # Vom Support eingestellt: Code immer offen zeigen (zum Abtippen), nie als Punkte
        u = conn.execute("SELECT code_plain FROM users WHERE id = ?", (user_id,)).fetchone()
        out["codePlain"] = bool(u and u["code_plain"])
    if not accepted:
        return out
    if user_id and row["tournament_id"] and round_open_lobby(conn, row) \
            and user_id in qualified_users(conn, row["tournament_id"]):
        # Offener Qualifier: Wer schon im Finale ist, bekommt keinen Code mehr --
        # sonst nähme er einem anderen einen der Plätze in der Hauptlobby weg.
        out["matchCodeQualified"] = True
        return out

    if user_id and (row["team_size"] or 1) > 1 and team_incomplete_for(conn, row, user_id):
        # Allein in einer Duo-Runde: kein Code, bis der Mate dabei ist (beim Start Abmeldung).
        out["matchCodeTeamIncomplete"] = True
        return out

    def window(g):
        reveal = parse_iso(g["starts_at"]) - MATCH_CODE_REVEAL_BEFORE
        set_at = parse_iso(g["match_code_set_at"]) if g["match_code_set_at"] else reveal
        shown_from = max(reveal, set_at)
        return reveal, shown_from + MATCH_CODE_SHOW_FOR

    target = row
    if row["tournament_id"]:
        # Turnier: allein der eingetragene Code steuert die Karte. Sie erscheint, sobald der
        # Admin einen Code einträgt, bleibt MATCH_CODE_SHOW_FOR lang und verschwindet dann
        # wieder -- bis zum nächsten Code (keine Uhrzeiten, kein "kommt noch"-Dauerzustand).
        live = []
        for g in tournament_games(conn, row["tournament_id"]):
            if g["status"] != "open" or not g["match_code"]:
                continue
            # frühestens kurz vor dem (geplanten) Start -- ein lange vorher eingetragener Code
            # bleibt bis dahin verborgen
            set_at = window(g)[1] - MATCH_CODE_SHOW_FOR
            if set_at <= now <= set_at + TOURNAMENT_CODE_SHOW_FOR:
                live.append((set_at, g))
        if not live:
            out["matchCodeIdle"] = True
            return out
        set_at, target = max(live, key=lambda x: x[0])
        out["matchCodeGame"] = target["game_no"]
        out["matchCode"] = target["match_code"]
        out["matchCodeAt"] = set_at.strftime("%Y-%m-%d %H:%M:%S")
        out["matchCodeUntil"] = (set_at + TOURNAMENT_CODE_SHOW_FOR).strftime("%Y-%m-%d %H:%M:%S")
        out["matchCodeStart"] = target["starts_at"]
        return out
    if target["status"] != "open":
        return out
    reveal, until = window(target)
    out["matchCodeAt"] = reveal.strftime("%Y-%m-%d %H:%M:%S")
    out["matchCodeStart"] = target["starts_at"]
    out["matchCodePostponed"] = bool(target["postponed_count"])
    if not target["match_code"]:
        out["matchCodeWaiting"] = True
    elif now < reveal:
        out["matchCodePending"] = True
    elif now <= until:
        out["matchCode"] = target["match_code"]
    else:
        out["matchCodeExpired"] = True
    return out


def qualifier_final_card(conn, trow):
    """Qualifier: worum es geht -- das verknüpfte Finale mit seinem Preisgeld."""
    if tournament_format(trow) != "qualifier" or not trow["final_id"]:
        return {}
    final = conn.execute("SELECT * FROM tournaments WHERE id = ?", (trow["final_id"],)).fetchone()
    if not final:
        return {}
    fg = tournament_games(conn, final["id"])
    return {"finalId": final["id"], "finalTitle": final["title"], "finalRoundId": fg[0]["id"] if fg else None,
            "finalPrizePool": tournament_prize_pool(conn, final), "finalGameWinPrize": game_win_prize(final),
            "finalPrizes": tournament_prizes(final), "finalGames": len([g for g in fg if g["status"] != "cancelled"]),
            "finalGameTimes": [g["starts_at"] for g in fg if g["status"] != "cancelled"]}


def tournament_series(conn, trow):
    """Turnierserie (Qualifier-Tage + Finale) für die Turnier-Übersicht:
    {id, title, role, dayNo, days, finalId}. Einzelturniere: role 'single'.
    Der Serienname ist der Titel des Finales vor " · " (z. B. "Let's Max Turnier")."""
    fmt = tournament_format(trow)
    final_id = trow["id"] if fmt == "final" else (trow["final_id"] if fmt == "qualifier" else None)
    final = conn.execute("SELECT * FROM tournaments WHERE id = ?", (final_id,)).fetchone() if final_id else None
    if not final:
        return {"id": f"t{trow['id']}", "title": trow["title"], "role": "single", "dayNo": None, "days": 0,
                "finalId": None}
    quals = conn.execute(
        "SELECT t.id FROM tournaments t JOIN scrim_rounds r ON r.tournament_id = t.id AND COALESCE(r.game_no, 1) = 1 "
        "WHERE t.final_id = ? ORDER BY r.starts_at, t.id", (final["id"],)).fetchall()
    ids = [q["id"] for q in quals]
    title = (final["title"] or "Turnier").split(" · ")[0].strip()
    return {"id": f"s{final['id']}", "title": title, "role": fmt,
            "dayNo": ids.index(trow["id"]) + 1 if trow["id"] in ids else None, "days": len(ids),
            "finalId": final["id"]}


def tournament_card_fields(conn, row):
    """Für Runden eines Mehrspiel-Turniers: Turnier-Infos und als Preispool
    den des ganzen Turniers."""
    trow = tournament_row(conn, row)
    if not trow:
        return {"tournament": None}
    prizes = tournament_prizes(trow)
    games = tournament_games(conn, trow["id"])
    playable = [g for g in games if g["status"] != "cancelled"]
    # Das Spiel, um das es gerade geht: das erste noch nicht ausgewertete --
    # ist alles vorbei, das letzte.
    current = next((g for g in playable if g["status"] == "open"), playable[-1] if playable else games[0])
    return {
        "tournament": {"id": trow["id"], "title": trow["title"], "games": trow["games"], "gameNo": row["game_no"],
                       "killPoints": trow["kill_points"], "format": tournament_format(trow),
                       "qualifyPerGame": trow["qualify_per_game"] or 2,
                       "qualifyThisGame": qualify_count(trow, row["game_no"]),
                       "qualifyOverrides": qualify_overrides(trow), "doubleSpots": qualifier_double_spots(conn, trow["id"]),
                       "earlierQualified": earlier_final_qualifiers(conn, trow) if tournament_format(trow) == "qualifier" else {},
                       "openLobby": tournament_open_lobby(trow),
                       "gameWinPrize": game_win_prize(trow),
                       "series": tournament_series(conn, trow),
                       "gameTimes": [g["starts_at"] for g in games if g["status"] != "cancelled"],
                       "gameIds": [g["id"] for g in games if g["status"] != "cancelled"],
                       **qualifier_final_card(conn, trow),
                       "firstRoundId": games[0]["id"],
                       "currentRoundId": current["id"], "currentGameNo": current["game_no"],
                       "gamesDone": sum(1 for g in games if g["status"] == "completed"),
                       "settled": bool(trow["settled_at"]),
                       # ab dem Start von Spiel 1 kann niemand mehr dazukommen -- außer im
                       # offenen Qualifier (lateEntry): dort bis zum Start des letzten Spiels
                       "started": parse_iso(games[0]["starts_at"]) <= datetime.now(timezone.utc),
                       "lateEntry": late_entry_open(conn, row)},
        "prizePool": tournament_prize_pool(conn, trow), "breakdown": prizes,
    }


def has_round_invite(round_row):
    token = round_row["invite_token"] if "invite_token" in round_row.keys() else None
    return bool(token) and session.get("round_invites", {}).get(str(round_row["id"])) == token


def shown_player_count(conn, round_row):
    """Angezeigte Spielerzahl: bei Duo/Trio nur Spieler in vollständigen Teams -- wer noch ohne
    Mate dasteht, belegt keinen Platz und spielt so auch nicht mit."""
    if round_row["status"] == "cancelled":
        # abgesagt: die Anmeldungen stehen nur noch in cancelled_entries
        return conn.execute("SELECT COUNT(*) AS c FROM cancelled_entries WHERE round_id = ?",
                            (round_row["id"],)).fetchone()["c"]
    if (round_row["team_size"] or 1) > 1 and round_row["tournament_id"] and is_final_round(conn, round_row):
        # Finale: jedes Team zählt voll (auch ein nachgerücktes, das seinen Mate noch einlädt)
        teams = conn.execute("SELECT COUNT(DISTINCT team_id) AS c FROM scrim_participants WHERE round_id = ? "
                             "AND team_id IS NOT NULL", (round_row["id"],)).fetchone()["c"]
        return teams * round_row["team_size"]
    if (round_row["team_size"] or 1) > 1:
        return team_completeness(conn, round_row["id"], round_row["team_size"])[1]
    return conn.execute("SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ?",
                        (round_row["id"],)).fetchone()["c"]


def team_round_capacity_error(conn, round_row, completes=0):
    """Duo/Trio (ohne offene Lobby): Plätze zählen nur vollständige Teams. completes = Spieler,
    die ein Team gerade vollständig machen (0 = Anmeldung allein, belegt noch keinen Platz)."""
    if (round_row["team_size"] or 1) <= 1 or round_open_lobby(conn, round_row):
        return None
    full = team_completeness(conn, round_row["id"], round_row["team_size"])[1]
    if full >= round_row["max_players"] or full + completes > round_row["max_players"]:
        return "Die Runde ist voll – alle Plätze sind mit vollständigen Teams belegt."
    return None


def close_full_team_round(conn, round_row):
    """Sind alle Plätze mit vollständigen Teams belegt, schließt die Anmeldung: wer noch ohne Mate
    angemeldet ist, wird abgemeldet (Gebühr zurück). Nur Einzelrunden (Turniere haben ihre eigene
    Regel). Committet nicht."""
    if (round_row["team_size"] or 1) <= 1 or round_row["tournament_id"]:
        return False
    full = team_completeness(conn, round_row["id"], round_row["team_size"])[1]
    if full < round_row["max_players"]:
        return False
    lock_round_teams(conn, round_row, reason="full")
    conn.execute("UPDATE scrim_rounds SET registration_closes_at = ? WHERE id = ? AND "
                 "(registration_closes_at IS NULL OR registration_closes_at > ?)", (now_iso(), round_row["id"], now_iso()))
    return True


def round_unlimited(round_row):
    return bool(round_row is not None and "unlimited_entry" in round_row.keys() and round_row["unlimited_entry"])


def claim_round_slot(conn, round_row, n=1):
    """Entscheidet, ob n Spieler noch in die Runde passen und auf welchen
    Platz-Typ: 1 = reservierter Einladungsplatz (nur mit Link), 0 = öffentlich.
    Mit Link wird zuerst ein reservierter Platz genommen, sind die voll, ein
    öffentlicher. Rückgabe (via_invite, None) oder (None, fehlertext)."""
    if round_open_lobby(conn, round_row) or round_unlimited(round_row):
        # Offener Qualifier / unbegrenzte Einzelrunde: keine Platzgrenze -- wer in der Lobby landet, zählt.
        return 0, None
    if (round_row["team_size"] or 1) > 1:
        # Duo/Trio: es zählen nur vollständige Teams (n == Teamgröße: ganzes Team auf einmal).
        err = team_round_capacity_error(conn, round_row, n if n >= (round_row["team_size"] or 1) else 0)
        return (None, err) if err else (0, None)
    reserved = round_row["reserved_slots"] if "reserved_slots" in round_row.keys() else 0
    invite_count, public_count = round_slot_counts(conn, round_row)
    if invite_count + public_count + n > round_row["max_players"]:
        return None, "Runde ist bereits voll." if n == 1 else "In der Runde ist nicht genug Platz für dein Team."
    if not reserved:
        return 0, None
    if has_round_invite(round_row) and invite_count + n <= reserved:
        return 1, None
    if public_count + n <= round_row["max_players"] - reserved:
        return 0, None
    return None, "Alle freien Plätze sind vergeben – die übrigen Plätze sind für eingeladene Spieler reserviert."


def infer_missing_placement(participant_rows, team_size):
    """Wenn in einer Runde für alle bis auf ein Team/eine Person schon eine
    Platzierung bekannt ist (z.B. vom SP-Client gemeldet) und diese bekannten
    Platzierungen lückenlos 1..T minus genau einer Zahl abdecken (T = Anzahl
    Teams/Spieler in der Runde), dann ist die fehlende Platzierung mathematisch
    eindeutig — z.B. wenn 7 von 8 Spielern eine Platzierung zwischen 1 und 8
    gemeldet haben, muss der 8. Spieler zwangsläufig die übrige Zahl haben,
    selbst wenn er vergessen hat, den Client zu aktivieren. Das greift bewusst
    NUR, wenn genau eine Lücke übrig ist — bei mehreren fehlenden Platzierungen
    wäre nicht eindeutig, wem welcher Wert zusteht, also raten wir dann nicht.
    Gibt {user_id: platzierung} nur für die derart herleitbaren Spieler zurück."""
    accepted = [p for p in participant_rows if p["status"] == "accepted"]
    groups = {}
    if team_size > 1:
        for p in accepted:
            if p["team_id"] is None:
                continue
            groups.setdefault(p["team_id"], []).append(p)
    else:
        for p in accepted:
            groups.setdefault(p["user_id"], []).append(p)

    total = len(groups)
    if total < 2:
        return {}

    known_values = []
    missing_group = None
    for members in groups.values():
        placement = members[0]["placement"]
        if placement is None:
            if missing_group is not None:
                return {}
            missing_group = members
        else:
            known_values.append(placement)

    if missing_group is None or len(set(known_values)) != len(known_values):
        return {}

    missing_values = set(range(1, total + 1)) - set(known_values)
    if len(missing_values) != 1:
        return {}

    inferred_placement = missing_values.pop()
    return {member["user_id"]: inferred_placement for member in missing_group}

# Dropmap-Katalog: Vorschaubilder (öffentlich, static/media/dropmaps/) sieht jeder
# vor dem Kauf; die vollständige Map liegt NICHT unter static/, sondern unter
# dropmap_maps/<id>.(png|jpg|webp) und wird nur über /api/dropmaps/<id>/map an
# Besitzer ausgeliefert.
DROPMAPS = [
    {"id": "dine-n-docks", "name": "Dine 'n Docks", "preview": "dine-n-docks.webp", "neu": True},
    {"id": "collider-corridor", "name": "Collider Corridor", "preview": "collider-corridor.webp"},
    {"id": "collider-corridor-2", "name": "Collider Corridor 2", "preview": "collider-corridor-2.webp"},
    {"id": "heatwave-harbour", "name": "Heatwave Harbour", "preview": "heatwave-harbour.webp"},
    {"id": "heatwave-harbour-2", "name": "Heatwave Harbour 2", "preview": "heatwave-harbour-2.webp"},
    {"id": "realitys-reign", "name": "Reality's Reign", "preview": "realitys-reign.webp"},
    {"id": "cluster-coast", "name": "Cluster Coast", "preview": "cluster-coast.jpg"},
]
DROPMAPS_BY_ID = {d["id"]: d for d in DROPMAPS}
# Empfehlungsprogramm: Ein Freund zählt, sobald er ein Epic-Konto verknüpft hat
# (Spielkonto = echter Spieler, kein Wegwerf-Account). Belohnungen werden
# automatisch und einmalig gutgeschrieben (Tokens als Gratis-Tokens).
REFERRAL_COOKIE = "sp_ref"
REFERRAL_MILESTONES = [
    {"target": 5, "kind": "tokens", "amount": 2, "label": "2 Tokens"},
    {"target": 10, "kind": "tokens", "amount": 5, "label": "5 Tokens"},
]
# Willkommensangebot: Wer 2 Freunde über seinen Link wirbt (die sich nur per
# Google/Discord registrieren müssen) und selbst Epic verknüpft hat, bekommt
# EINMALIG 2 Willkommens-Tokens. Die sind nur für Runden-Teilnahmen nutzbar;
# Gewinne aus damit bezahlten Runden bleiben eingefroren, bis man 3 Runden mit
# Tokens aus einem Masterclass-Plan gespielt hat -- danach wandert alles
# (Rest-Willkommens-Tokens + eingefrorene Gewinne) in die auszahlbaren Tokens.
WELCOME_FRIENDS_NEEDED = 2
WELCOME_BONUS = 2
WELCOME_PLAN_ROUNDS_NEEDED = 3
DROPMAP_COST = 5
RANDOM_DROPMAP_COST = 2
DROPMAP_FULL_DIR = BASE_DIR / "dropmap_maps"
DROPMAP_FULL_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")

# Snipes gibt es seit 31.12.2026 nicht mehr (Rafael): alles, was nur mit Snipes ging, ist jetzt kostenlos.
SHOP_ITEMS = {}

# Dropmap alternativ mit Snipes freischalten -- dann nur befristet.
DROPMAP_SNIPE_COST = 2
DROPMAP_SNIPE_HOURS = 24

WAIVER_CONSENT_ERROR = {
    "error": "Bitte bestätige vor dem Kauf die Zustimmung zur sofortigen Ausführung und zum Erlöschen des Widerrufsrechts.",
    "code": "waiver_consent_required",
}

MIN_CONVERT_TOKENS = 10  # Tokens -> Guthaben erst ab 10 Tokens (dann reicht es auch für eine Auszahlung)
MIN_PAYOUT_CENTS = 1000  # 10 Euro (= 10 Tokens, 1 Token = 1 Euro) Mindestbetrag pro Auszahlung
# Auszahlung als Guthabenkarte (digitaler Code, vom Admin gekauft). values: feste
# Kartenwerte in Euro (Stand Dez. 2026, deutsche Stores -- bei Bedarf hier anpassen);
# free: beliebiger Betrag ab dem Mindestbetrag (z. B. Amazon-Gutschein).
GIFT_CARDS = {
    # 10 € gibt es (Dez. 2026) für PlayStation, Xbox, Steam, Google Play und Apple;
    # den Nintendo eShop in Deutschland erst ab 15 €.
    "playstation": {"label": "PlayStation Store", "values": [10, 20, 25, 50, 100]},
    "xbox": {"label": "Xbox", "values": [10, 15, 25, 50, 75, 100]},
    "nintendo": {"label": "Nintendo eShop", "values": [15, 25, 50]},
    "steam": {"label": "Steam", "values": [10, 25, 50, 100]},
    "amazon": {"label": "Amazon.de", "free": True},
    "googleplay": {"label": "Google Play", "values": [10, 15, 25, 50, 100]},
    "apple": {"label": "Apple / App Store", "values": [10, 15, 25, 50, 100]},
}
GIFT_REGIONS = {"DE": "Deutschland", "AT": "Österreich", "CH": "Schweiz"}


def get_db():
    # Mehrere Anfragen laufen gleichzeitig (siehe gunicorn.conf.py): auf die
    # Datenbank-Schreibsperre wird bis zu 30 s gewartet statt nach 5 s abzubrechen.
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    try:
        # Lesen parallel zum Schreiben (viele gleichzeitige Abfragen, z. B. beim Code)
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError:
        pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    try:
        conn.execute("ALTER TABLE users ADD COLUMN username TEXT")
    except sqlite3.OperationalError:
        pass
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username ON users(username)"
    )
    try:
        conn.execute("ALTER TABLE users ADD COLUMN banned INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE users ADD COLUMN ban_reason TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE users ADD COLUMN banned_at TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE users ADD COLUMN avatar_id TEXT")
    except sqlite3.OperationalError:
        pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS teams (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            icon TEXT NOT NULL DEFAULT '🛡️',
            size INTEGER NOT NULL,
            owner_id TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(owner_id) REFERENCES users(id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS team_members (
            team_id INTEGER NOT NULL,
            user_id TEXT NOT NULL,
            joined_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(team_id, user_id),
            FOREIGN KEY(team_id) REFERENCES teams(id),
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS team_invites (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            team_id INTEGER NOT NULL,
            invited_user_id TEXT NOT NULL,
            invited_by TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(team_id) REFERENCES teams(id),
            FOREIGN KEY(invited_user_id) REFERENCES users(id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS discord_connections (
            user_id TEXT PRIMARY KEY,
            discord_id TEXT NOT NULL,
            username TEXT NOT NULL,
            avatar TEXT,
            connected_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS epic_connections (
            user_id TEXT PRIMARY KEY,
            epic_account_id TEXT NOT NULL,
            display_name TEXT NOT NULL,
            connected_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS google_connections (
            user_id TEXT PRIMARY KEY,
            google_sub TEXT NOT NULL,
            email TEXT,
            name TEXT,
            picture TEXT,
            connected_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    try:
        conn.execute("ALTER TABLE users ADD COLUMN credits INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:
        # Getrennt von "credits": Gratis-Kredite aus Runden, die OHNE
        # Bezahlung der Teilnahmegebühr gespielt wurden (Free-Join, weil zu
        # diesem Zeitpunkt nicht genug auszahlungsfähige "credits" vorhanden
        # waren). Nie gegen Guthaben/Echtgeld eintauschbar, wohl aber im Shop
        # gegen alles andere -- siehe apply_round_credits/api_shop_redeem.
        conn.execute("ALTER TABLE users ADD COLUMN free_credits INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE users ADD COLUMN snipes INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE users ADD COLUMN guthaben_cents INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS credit_transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            amount INTEGER NOT NULL,
            reason TEXT NOT NULL,
            meta TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    try:
        # 'paid' = auszahlungsfähige credits, 'free' = Gratis-Kredite
        # (free_credits) -- siehe add_credits/add_free_credits.
        conn.execute("ALTER TABLE credit_transactions ADD COLUMN credit_type TEXT NOT NULL DEFAULT 'paid'")
    except sqlite3.OperationalError:
        pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS guthaben_transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            amount_cents INTEGER NOT NULL,
            reason TEXT NOT NULL,
            meta TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS user_plans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            plan_key TEXT NOT NULL,
            purchased_at TEXT DEFAULT CURRENT_TIMESTAMP,
            expires_at TEXT NOT NULL,
            credits_converted INTEGER NOT NULL DEFAULT 0,
            stripe_session_id TEXT,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    try:
        conn.execute("ALTER TABLE user_plans ADD COLUMN credits_converted INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE user_plans ADD COLUMN stripe_session_id TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE user_plans ADD COLUMN waiver_consent_at TEXT")
    except sqlite3.OperationalError:
        pass
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_user_plans_stripe_session "
        "ON user_plans(stripe_session_id) WHERE stripe_session_id IS NOT NULL"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS scrim_rounds (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mode TEXT NOT NULL DEFAULT 'Solo Battle Royale',
            region TEXT NOT NULL DEFAULT 'EU',
            starts_at TEXT NOT NULL,
            max_players INTEGER NOT NULL DEFAULT 100,
            min_players INTEGER NOT NULL DEFAULT 65,
            entry_fee INTEGER NOT NULL DEFAULT 2,
            team_size INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            completed_at TEXT,
            cancelled_at TEXT
        )
        """
    )
    try:
        conn.execute("ALTER TABLE scrim_rounds ADD COLUMN min_players INTEGER NOT NULL DEFAULT 65")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE scrim_rounds ADD COLUMN match_code TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE scrim_rounds ADD COLUMN cancelled_at TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE scrim_rounds ADD COLUMN team_size INTEGER NOT NULL DEFAULT 1")
    except sqlite3.OperationalError:
        pass
    # Turniere (z. B. für Creator): eigener Titel, eigene Preisverteilung (JSON
    # {"1": 50, ...}, in Tokens = Euro), reservierte Plätze, die nur über einen
    # Einladungslink (invite_token) belegt werden können, und ein Anmeldeschluss.
    for ddl in (
        "ALTER TABLE scrim_rounds ADD COLUMN title TEXT",
        "ALTER TABLE scrim_rounds ADD COLUMN prize_json TEXT",
        "ALTER TABLE scrim_rounds ADD COLUMN invite_token TEXT",
        "ALTER TABLE scrim_rounds ADD COLUMN reserved_slots INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE scrim_rounds ADD COLUMN registration_closes_at TEXT",
        # Turnier aus mehreren Spielen (z. B. 4 Runden mit Gesamtwertung)
        "ALTER TABLE scrim_rounds ADD COLUMN tournament_id INTEGER",
        "ALTER TABLE scrim_rounds ADD COLUMN game_no INTEGER",
        # wann der Schlüssel eingetragen wurde (für die 15-Minuten-Anzeige)
        "ALTER TABLE scrim_rounds ADD COLUMN match_code_set_at TEXT",
        # wie oft die Runde mangels Schlüssel automatisch verschoben wurde
        "ALTER TABLE scrim_rounds ADD COLUMN postponed_count INTEGER NOT NULL DEFAULT 0",
        # Stand der maßgeblichen (längsten) Replay dieser Runde
        "ALTER TABLE scrim_rounds ADD COLUMN replay_total_players INTEGER",
        "ALTER TABLE scrim_rounds ADD COLUMN replay_complete INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE scrim_rounds ADD COLUMN replay_length_ms INTEGER",
        # Fortnite Reload statt Battle Royale (40er-Lobby, Respawns, eigene Wertung)
        "ALTER TABLE scrim_rounds ADD COLUMN reload INTEGER NOT NULL DEFAULT 0",
        # Beginn aufgeschoben (statt automatisch zu stornieren): Grund + seit wann
        "ALTER TABLE scrim_rounds ADD COLUMN held_reason TEXT",
        "ALTER TABLE scrim_rounds ADD COLUMN held_at TEXT",
        # Gewinn-Fenster: bis zu welcher Buchung der Spieler seine Gewinne schon gesehen hat
        "ALTER TABLE users ADD COLUMN win_seen_id INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE users ADD COLUMN qual_seen_id INTEGER NOT NULL DEFAULT 0",
        # Einzelrunde: für welchen Code die Angemeldeten schon benachrichtigt wurden
        "ALTER TABLE scrim_rounds ADD COLUMN code_notified TEXT",
        # Hinweis über der Code-Karte (z. B. "Im Modus Ranked Duo eingeben")
        "ALTER TABLE scrim_rounds ADD COLUMN code_hint TEXT",
        # Admin: Platzierungen dieses Turnierspiels sind endgültig (auch ohne vollständiges Replay)
        "ALTER TABLE scrim_rounds ADD COLUMN results_final_at TEXT",
    ):
        try:
            conn.execute(ddl)
        except sqlite3.OperationalError:
            pass
    try:
        # Duo/Trio: wann beim Start unvollständige Teams abgemeldet wurden. Schon
        # laufende Runden gelten als erledigt (niemand fliegt mitten im Spiel raus).
        conn.execute("ALTER TABLE scrim_rounds ADD COLUMN teams_locked_at TEXT")
        conn.execute("UPDATE scrim_rounds SET teams_locked_at = ? WHERE starts_at <= ?", (now_iso(), now_iso()))
    except sqlite3.OperationalError:
        pass
    try:
        # Gesetzt, sobald für die Runde nachweislich jemand Platz 1 erreicht
        # hat (Client-Meldung oder Replay-Auswertung) -- das zuverlässigste
        # Signal, dass das Match wirklich vorbei ist. Löst den automatischen
        # Rundenabschluss ROUND_AUTO_COMPLETE_DELAY später aus.
        conn.execute("ALTER TABLE scrim_rounds ADD COLUMN finished_at TEXT")
    except sqlite3.OperationalError:
        pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tournaments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT,
            games INTEGER NOT NULL,
            kill_points INTEGER NOT NULL DEFAULT 0,
            placement_json TEXT NOT NULL,
            prize_json TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            settled_at TEXT
        )
        """
    )
    try:
        conn.execute("ALTER TABLE tournaments ADD COLUMN interval_minutes INTEGER NOT NULL DEFAULT 35")
    except sqlite3.OperationalError:
        pass
    # Turnierart: 'points' (Gesamtwertung, Standard), 'qualifier' (je Spiel kommen die
    # besten qualify_per_game Teams/Spieler ins verknüpfte Finale final_id) oder
    # 'final' (nur Qualifizierte, Gesamtwertung mit Preisgeld).
    for ddl in ("ALTER TABLE tournaments ADD COLUMN format TEXT NOT NULL DEFAULT 'points'",
                "ALTER TABLE tournaments ADD COLUMN qualify_per_game INTEGER NOT NULL DEFAULT 2",
                "ALTER TABLE tournaments ADD COLUMN final_id INTEGER",
                # Zusätzliches Preisgeld für den Sieger jedes einzelnen Spiels (Tokens = €),
                # damit im Finale auch ohne Chance auf die Top 3 jedes Spiel zählt.
                "ALTER TABLE tournaments ADD COLUMN game_win_prize INTEGER NOT NULL DEFAULT 0",
                # Qualifier: abweichende Zahl Qualifizierter für einzelne Spiele, JSON {"1": 3}
                "ALTER TABLE tournaments ADD COLUMN qualify_overrides TEXT",
                # Qualifier: Teams, die schon an einem anderen Tag qualifiziert sind, belegen hier
                # trotzdem ihren Platz (angezeigt als „schon qualifiziert“) statt nachrücken zu lassen
                "ALTER TABLE tournaments ADD COLUMN keep_double_qualified INTEGER NOT NULL DEFAULT 0",
                # Admin: in Spiel X gestrichene Spieler/Teams ({"1": ["user_id", ...]}) -- z. B. wer sich
                # doppelt qualifiziert hätte und nur in einem anderen Spiel zählen soll; der Nächste rückt nach
                "ALTER TABLE tournaments ADD COLUMN qualify_skip TEXT"):
        try:
            conn.execute(ddl)
        except sqlite3.OperationalError:
            pass
    conn.execute("CREATE TABLE IF NOT EXISTS qualifier_doubles (qualifier_id INTEGER NOT NULL, round_id INTEGER, "
                 "game_no INTEGER, entrant TEXT NOT NULL, team_id INTEGER, user_ids TEXT NOT NULL, name TEXT, place INTEGER)")
    # Qualifier-Serie: wer für einen Quali-Tag angemeldet war, wird für die übrigen
    # automatisch angemeldet -- je Spieler und Tag nur einmal (wer sich danach abmeldet,
    # bleibt abgemeldet).
    conn.execute("CREATE TABLE IF NOT EXISTS series_carry (user_id TEXT NOT NULL, tournament_id INTEGER NOT NULL, "
                 "PRIMARY KEY (user_id, tournament_id))")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tournament_qualifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            qualifier_id INTEGER NOT NULL,
            round_id INTEGER NOT NULL,
            game_no INTEGER,
            entrant TEXT NOT NULL,
            team_id INTEGER,
            user_ids TEXT NOT NULL,
            name TEXT,
            place INTEGER NOT NULL,
            final_id INTEGER,
            registered_at TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(qualifier_id, entrant)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cancelled_entries (
            round_id INTEGER NOT NULL,
            user_id TEXT NOT NULL,
            PRIMARY KEY(round_id, user_id)
        )
        """
    )
    # Papierkorb: gelöschte Runden/Turniere mit allen Einstellungen und Anmeldungen,
    # damit sich ein versehentliches Löschen rückgängig machen lässt.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS deleted_rounds_archive (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            archive_key TEXT UNIQUE,
            title TEXT,
            deleted_at TEXT DEFAULT CURRENT_TIMESTAMP,
            data_json TEXT NOT NULL,
            restored_at TEXT
        )
        """
    )
    # Stornierte Anmeldungen: genug Angaben, um ein versehentlich storniertes
    # Turnier samt Anmeldungen wiederherzustellen
    for ddl in ("ALTER TABLE cancelled_entries ADD COLUMN team_id INTEGER",
                "ALTER TABLE cancelled_entries ADD COLUMN via_invite INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE cancelled_entries ADD COLUMN status TEXT"):
        try:
            conn.execute(ddl)
        except sqlite3.OperationalError:
            pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS game_win_awards (
            round_id INTEGER NOT NULL,
            user_id TEXT NOT NULL,
            amount INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(round_id, user_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tournament_awards (
            tournament_id INTEGER NOT NULL,
            user_id TEXT NOT NULL,
            amount INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(tournament_id, user_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS scrim_participants (
            round_id INTEGER NOT NULL,
            user_id TEXT NOT NULL,
            joined_at TEXT DEFAULT CURRENT_TIMESTAMP,
            entry_paid INTEGER NOT NULL DEFAULT 0,
            placement INTEGER,
            credits_won INTEGER,
            team_id INTEGER,
            status TEXT NOT NULL DEFAULT 'accepted',
            PRIMARY KEY(round_id, user_id),
            FOREIGN KEY(round_id) REFERENCES scrim_rounds(id),
            FOREIGN KEY(user_id) REFERENCES users(id),
            FOREIGN KEY(team_id) REFERENCES teams(id)
        )
        """
    )
    try:
        conn.execute("ALTER TABLE scrim_participants ADD COLUMN team_id INTEGER")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE scrim_participants ADD COLUMN status TEXT NOT NULL DEFAULT 'accepted'")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE scrim_participants ADD COLUMN checked_in_at TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE scrim_participants ADD COLUMN auto_reported INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE scrim_participants ADD COLUMN replay_placement INTEGER")
    except sqlite3.OperationalError:
        pass
    try:
        # Regelverstoß (z. B. Fahrzeug benutzt): dieses Spiel zählt für den Spieler nicht
        conn.execute("ALTER TABLE scrim_participants ADD COLUMN dq_reason TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        # 1 = über den Einladungslink auf einem reservierten Platz angemeldet
        conn.execute("ALTER TABLE scrim_participants ADD COLUMN via_invite INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS client_tokens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            token TEXT NOT NULL UNIQUE,
            label TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            last_used_at TEXT,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    try:
        # Version, mit der sich der Client zuletzt gemeldet hat (NULL = bis 1.0.4,
        # die schicken keine mit) -- siehe MIN_CLIENT_VERSION.
        conn.execute("ALTER TABLE client_tokens ADD COLUMN client_version TEXT")
    except sqlite3.OperationalError:
        pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS client_pair_codes (
            code TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            expires_at TEXT NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS payout_bank_details (
            user_id TEXT PRIMARY KEY,
            first_name TEXT NOT NULL,
            last_name TEXT NOT NULL,
            address_line1 TEXT NOT NULL,
            address_line2 TEXT,
            city TEXT NOT NULL,
            postal_code TEXT NOT NULL,
            country TEXT NOT NULL,
            iban_encrypted TEXT NOT NULL,
            bic_encrypted TEXT NOT NULL,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS payout_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            amount_cents INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    try:
        # Bearbeitungsgebühr (zusätzlich zum ausgezahlten Betrag abgebucht, bei Ablehnung erstattet)
        conn.execute("ALTER TABLE payout_requests ADD COLUMN fee_cents INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE payout_requests ADD COLUMN paid_by TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE payout_requests ADD COLUMN paid_at TEXT")
    except sqlite3.OperationalError:
        pass
    # Auszahlungsart: 'bank' (Überweisung) oder 'giftcard' (Guthabenkarte, z. B.
    # PlayStation/Xbox/Nintendo). Bei Karten trägt der Admin den gekauften Code ein --
    # verschlüsselt gespeichert, sichtbar nur für den Spieler selbst.
    for ddl in ("ALTER TABLE payout_requests ADD COLUMN method TEXT NOT NULL DEFAULT 'bank'",
                "ALTER TABLE payout_requests ADD COLUMN gift_brand TEXT",
                "ALTER TABLE payout_requests ADD COLUMN gift_region TEXT",
                "ALTER TABLE payout_requests ADD COLUMN gift_code_encrypted TEXT"):
        try:
            conn.execute(ddl)
        except sqlite3.OperationalError:
            pass
    # Großes "Auszahlung ist da"-Fenster beim Spieler: einmal zeigen, bis er es wegklickt.
    # Beim Einführen gelten alle schon erledigten Auszahlungen als gesehen.
    try:
        conn.execute("ALTER TABLE payout_requests ADD COLUMN paid_seen_at TEXT")
        conn.execute("UPDATE payout_requests SET paid_seen_at = COALESCE(paid_at, created_at) WHERE status = 'paid'")
    except sqlite3.OperationalError:
        pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cheat_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reporter_user_id TEXT NOT NULL,
            reported_name TEXT NOT NULL,
            description TEXT,
            clip_link TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(reporter_user_id) REFERENCES users(id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cheat_report_photos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            report_id INTEGER NOT NULL,
            file_path TEXT NOT NULL,
            FOREIGN KEY(report_id) REFERENCES cheat_reports(id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS payout_bank_detail_views (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            payout_request_id INTEGER NOT NULL,
            admin_user_id TEXT NOT NULL,
            viewed_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(payout_request_id) REFERENCES payout_requests(id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS manual_replay_uploads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            round_id INTEGER NOT NULL,
            user_id TEXT NOT NULL,
            original_filename TEXT,
            stored_path TEXT NOT NULL,
            uploaded_at TEXT DEFAULT CURRENT_TIMESTAMP,
            status TEXT NOT NULL DEFAULT 'pending',
            detail TEXT,
            FOREIGN KEY(round_id) REFERENCES scrim_rounds(id),
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS round_problem_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            round_id INTEGER NOT NULL,
            user_id TEXT NOT NULL,
            description TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(round_id) REFERENCES scrim_rounds(id),
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS round_eliminations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            round_id INTEGER NOT NULL,
            eliminated_epic_id TEXT NOT NULL,
            eliminator_epic_id TEXT,
            time_ms INTEGER,
            FOREIGN KEY(round_id) REFERENCES scrim_rounds(id)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_round_eliminations_round ON round_eliminations(round_id)")
    # Wer war in der Lobby eines Spiels (Epic-ID + Fortnite-Name)? Aus den Replays
    # (Spielerliste) und den SP-Client-Meldungen -- damit lassen sich Spieler, die
    # nur ihren Namen eingetragen haben, auch ohne eigenen Client zuordnen.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS round_lobby_players (
            round_id INTEGER NOT NULL,
            epic_id TEXT NOT NULL,
            name TEXT NOT NULL,
            source TEXT NOT NULL,
            seen_at TEXT NOT NULL,
            PRIMARY KEY (round_id, epic_id)
        )
        """
    )
    for stmt in ("ALTER TABLE user_plans ADD COLUMN refunded_at TEXT",
                 "ALTER TABLE epic_connections ADD COLUMN platform TEXT",
                 "ALTER TABLE epic_connections ADD COLUMN console_name TEXT",
                 "ALTER TABLE users ADD COLUMN is_streamer INTEGER NOT NULL DEFAULT 0"):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    try:
        conn.execute("ALTER TABLE round_lobby_players ADD COLUMN platform TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE users ADD COLUMN qualifier_bonus_at TEXT")
    except sqlite3.OperationalError:
        pass
    # Platzierung (Team-Platz) laut Spielzustand im Replay -- ab dem C#-Leser (Fortnite 44+)
    try:
        conn.execute("ALTER TABLE round_lobby_players ADD COLUMN place INTEGER")
    except sqlite3.OperationalError:
        pass
    # "Ähnlicher Name in der Lobby -- ist das dein Account?" (siehe match_lobby_names)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS epic_name_suggestions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            round_id INTEGER NOT NULL,
            epic_id TEXT NOT NULL,
            name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL,
            decided_at TEXT,
            UNIQUE(user_id, epic_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            type TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            read_at TEXT,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id, created_at DESC)")
    # Bereits verschickte Start-Erinnerungen (30/15/5 Min. vorher), damit jede
    # nur einmal kommt -- auch bei mehreren Server-Workern.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS round_reminders_sent (
            round_id INTEGER NOT NULL,
            user_id TEXT NOT NULL,
            minutes INTEGER NOT NULL,
            PRIMARY KEY (round_id, user_id, minutes)
        )
        """
    )
    # Mit Snipes freigeschaltete Inhalte: kind = "round_players" (target =
    # Runden-ID) oder "player_stats" (target = User-ID des anderen Spielers).
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS snipe_unlocks (
            user_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            target TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_id, kind, target)
        )
        """
    )
    # Offene Team-Runden: max. Spieler auf volle Teams bringen (Trio 100 -> 99).
    conn.execute(
        "UPDATE scrim_rounds SET max_players = (MIN(max_players, 100) / team_size) * team_size "
        "WHERE status = 'open' AND team_size > 1 AND max_players % team_size != 0"
    )
    for ddl in (
        "ALTER TABLE users ADD COLUMN ref_code TEXT",
        "ALTER TABLE users ADD COLUMN referred_by TEXT",
        # Willkommensangebot (siehe WELCOME_* weiter oben).
        "ALTER TABLE users ADD COLUMN welcome_credits INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE users ADD COLUMN welcome_frozen INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE users ADD COLUMN welcome_granted_at TEXT",
        "ALTER TABLE users ADD COLUMN welcome_unlocked_at TEXT",
        "ALTER TABLE users ADD COLUMN welcome_seen_at TEXT",
        # Anteil der auszahlungsfähigen credits, der aus einem Masterclass-Plan-
        # Kauf stammt und noch nicht ausgegeben wurde (immer <= credits).
        "ALTER TABLE users ADD COLUMN plan_credits INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE users ADD COLUMN code_plain INTEGER NOT NULL DEFAULT 0",
        # Einzelrunde ohne Platzgrenze (z. B. Streamer-Runden): wer in die Lobby kommt, spielt
        "ALTER TABLE scrim_rounds ADD COLUMN unlimited_entry INTEGER NOT NULL DEFAULT 0",
        # Replay-Anfrage: woran das richtige Replay zu erkennen ist ({"players": 8, "epicIds": [...]})
        "ALTER TABLE scrim_rounds ADD COLUMN replay_expect TEXT",
        "ALTER TABLE tournaments ADD COLUMN point_factors TEXT",
        "ALTER TABLE tournaments ADD COLUMN force_settle INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE scrim_rounds ADD COLUMN cancel_reason TEXT",
        # Kurzes Stichwort für die rote Pille auf der Karte ("Zu wenig Spieler"); der
        # ausführliche Grund steht in cancel_reason und kommt als stehendes Pop-up.
        "ALTER TABLE scrim_rounds ADD COLUMN cancel_label TEXT",
        "ALTER TABLE scrim_participants ADD COLUMN dq_public INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE cheat_reports ADD COLUMN video_file TEXT",
        # Duo Money Round 19.12. wurde vor Einführung der Spalte abgesagt
        "UPDATE scrim_rounds SET cancel_reason = 'Beendet aufgrund zu wenig Spieler.' "
        "WHERE id = 61 AND status = 'cancelled' AND cancel_reason IS NULL",
        "UPDATE scrim_rounds SET cancel_reason = 'aufgrund zu wenig Spieler' "
        "WHERE id = 61 AND cancel_reason = 'Beendet aufgrund zu wenig Spieler.'",
        # Ausnahme: nur bis 20.12. 14:30 Uhr (MEZ) in der Liste -- 24 h nach diesem Zeitpunkt
        "UPDATE scrim_rounds SET cancelled_at = '2026-12-19 13:30:00' "
        "WHERE id = 61 AND status = 'cancelled' AND cancelled_at > '2026-12-19 16:00:00'",
        # Womit die Teilnahmegebühr bezahlt wurde: 'plan' | 'credits' | 'welcome'
        # (NULL = Free-Join bzw. Altbestand).
        "ALTER TABLE scrim_participants ADD COLUMN entry_source TEXT",
    ):
        try:
            conn.execute(ddl)
        except sqlite3.OperationalError:
            pass
    # Wann eine Benachrichtigung als Pop-up gezeigt wurde -- jede nur einmal,
    # geräteübergreifend. Beim Anlegen der Spalte gelten alle bestehenden als
    # schon gezeigt, damit nach dem Update keine alten Pop-ups auftauchen.
    try:
        conn.execute("ALTER TABLE notifications ADD COLUMN popped_at TEXT")
        conn.execute("UPDATE notifications SET popped_at = created_at")
    except sqlite3.OperationalError:
        pass
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_ref_code ON users(ref_code) WHERE ref_code IS NOT NULL")
    # Ein Discord-/Google-Konto (und eine Google-E-Mail) gehört zu genau einem
    # ScrimPass-Konto. Bestehen in einer alten Datenbank schon Dubletten, lässt
    # sich der Index nicht anlegen -- dann greift weiterhin die Prüfung im Code.
    for _idx_sql in (
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_discord_conn_discord_id ON discord_connections(discord_id)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_google_conn_sub ON google_connections(google_sub)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_google_conn_email ON google_connections(lower(email)) WHERE email IS NOT NULL",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_epic_conn_account ON epic_connections(lower(epic_account_id))",
    ):
        try:
            conn.execute(_idx_sql)
        except sqlite3.IntegrityError:
            print(f"Hinweis: Eindeutigkeits-Index übersprungen (Dubletten vorhanden): {_idx_sql}")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS referral_rewards (
            user_id TEXT NOT NULL,
            milestone INTEGER NOT NULL,
            granted_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_id, milestone)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS user_dropmaps (
            user_id TEXT NOT NULL,
            dropmap_id TEXT NOT NULL,
            unlocked_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_id, dropmap_id),
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    # Mit Snipes befristet (DROPMAP_SNIPE_HOURS) freigeschaltete Dropmaps.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS dropmap_rentals (
            user_id TEXT NOT NULL,
            dropmap_id TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            PRIMARY KEY (user_id, dropmap_id)
        )
        """
    )
    # Epic-Konto: über den Epic-Login verknüpft (source 'oauth', sofort bestätigt)
    # oder selbst eingetragen (source 'manual', unbestätigt bis zur Video-Prüfung).
    try:
        conn.execute("ALTER TABLE epic_connections ADD COLUMN source TEXT NOT NULL DEFAULT 'oauth'")
    except sqlite3.OperationalError:
        pass
    # Zuletzt vom SP-Client gemeldetes Fortnite-Konto, wenn es NICHT zum
    # eingetragenen Namen passte -- der Spieler kann es mit einem Klick übernehmen.
    for col in ("seen_epic_id", "seen_name", "seen_at"):
        try:
            conn.execute(f"ALTER TABLE epic_connections ADD COLUMN {col} TEXT")
        except sqlite3.OperationalError:
            pass
    try:
        conn.execute("ALTER TABLE epic_connections ADD COLUMN verified_at TEXT")
        # Alle bis dahin bestehenden Verknüpfungen kamen über den Epic-Login.
        conn.execute("UPDATE epic_connections SET verified_at = connected_at WHERE verified_at IS NULL")
    except sqlite3.OperationalError:
        pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS epic_verifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            epic_account_id TEXT NOT NULL,
            code TEXT NOT NULL,
            -- pending: Video eingereicht | approved | rejected | closed (code: früher genutzt, leer)
            status TEXT NOT NULL DEFAULT 'open',
            video_file TEXT,
            video_link TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            submitted_at TEXT,
            reviewed_at TEXT,
            reviewed_by TEXT,
            note TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_epic_verif_user ON epic_verifications(user_id, status)")
    # Änderungsanfragen zum Epic-Konto (Spieler können es nicht selbst ändern).
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS epic_change_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            kind TEXT NOT NULL,              -- name | id | both | remove
            current_epic_id TEXT,
            current_name TEXT,
            new_epic_id TEXT,
            new_name TEXT,
            message TEXT,
            status TEXT NOT NULL DEFAULT 'open',   -- open | done | rejected | closed
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            decided_at TEXT,
            decided_by TEXT,
            note TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_epic_change_user ON epic_change_requests(user_id, status)")
    # Support-Nachrichten aus der Seite (statt einer E-Mail, die der Spieler selbst schreiben müsste).
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS support_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            round_id INTEGER,
            topic TEXT,                    -- z. B. Ursache einer fehlenden Platzierung
            subject TEXT NOT NULL,
            message TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',   -- open | answered | done
            reply TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            replied_at TEXT,
            replied_by TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_support_status ON support_messages(status, created_at)")
    try:
        conn.execute("ALTER TABLE notifications ADD COLUMN link TEXT")
    except sqlite3.OperationalError:
        pass
    # Gespielt wurde nachweislich mit einem anderen Epic-Konto als dem verknüpften:
    # Teilnehmer bleibt in der Runde, bekommt aber keine gewertete Platzierung.
    try:
        conn.execute("ALTER TABLE scrim_participants ADD COLUMN epic_mismatch INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    # Nur Name eingetragen, und der Name kommt in der (vollständigen) Lobby-Liste
    # nicht vor -- auch nicht ähnlich: "Noch keine Platzierung zuordenbar".
    try:
        conn.execute("ALTER TABLE scrim_participants ADD COLUMN epic_unmatched INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    # Nur Name eingetragen, und in der Lobby passen mehrere Konten (bzw. ein Konto passt
    # zu mehreren Teilnehmern) ähnlich gut: nicht automatisch zuordnen -- "?" im
    # Leaderboard, der Support bestätigt, welches Konto wirklich seins ist.
    try:
        conn.execute("ALTER TABLE scrim_participants ADD COLUMN epic_ambiguous INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    # Aus welcher Fortnite-Session (Lobby) stammt das gespeicherte Replay eines Spiels?
    # Stellt sich eine andere Session als die Turnier-Lobby heraus (z. B. Überlauf-Lobby
    # bei mehr als 100 Spielern im Code), wird das Replay verworfen und ersetzt.
    try:
        conn.execute("ALTER TABLE scrim_rounds ADD COLUMN replay_session_id TEXT")
    except sqlite3.OperationalError:
        pass
    # Platzierung aus einer Aufnahme, die endete, bevor das eigene Team ausgeschieden
    # war (Verbindung weg, vorzeitig in die Lobby, Absturz): nur eine Zwischenstand --
    # wird von jeder verlässlichen Aufnahme ersetzt, der Admin bekommt einen Hinweis.
    try:
        conn.execute("ALTER TABLE scrim_participants ADD COLUMN replay_provisional INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    # Aus wie vielen Replays die Lobby-Liste dieses Spiels stammt (ab 1 gilt sie als vollständig).
    try:
        conn.execute("ALTER TABLE scrim_rounds ADD COLUMN lobby_roster_replays INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    # Der SP-Client hat gemeldet, war aber zu alt, um das Epic-Konto mitzuschicken
    # (Meldung zählte nicht) -- für den passenden Hinweis an den Spieler.
    try:
        conn.execute("ALTER TABLE scrim_participants ADD COLUMN client_outdated INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    # Aus welcher Fortnite-Session (Lobby) die Client-Platzierung stammt -- gesetzt
    # nur vom Mehrheitsabgleich (apply_event_sessions), der sie auch wieder zurücknimmt.
    try:
        conn.execute("ALTER TABLE scrim_participants ADD COLUMN client_session_id TEXT")
    except sqlite3.OperationalError:
        pass
    # Welche Spieler laut SP-Client in welcher Fortnite-Session (Lobby) waren.
    # event_key: "t<turnier-id>" bzw. "r<runden-id>" für Einzelrunden.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS client_match_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_key TEXT NOT NULL,
            user_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            playlist TEXT,
            placement INTEGER,
            started_at TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(event_key, user_id, session_id)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_client_match_sessions_event ON client_match_sessions(event_key)")
    # Offene Qualifier: unbegrenzt viele Anmeldungen, gewertet wird nur die Hauptlobby
    # (die ersten 100 im Code). lobby_session_id = vom Admin bestätigte Hauptlobby.
    try:
        conn.execute("ALTER TABLE tournaments ADD COLUMN open_lobby INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE scrim_rounds ADD COLUMN lobby_session_id TEXT")
    except sqlite3.OperationalError:
        pass
    # Ab wann man beitreten kann (NULL = sofort) -- z. B. Gratis-Runden erst 48 Std. vorher,
    # damit sich niemand gleich für alle Runden der Woche einträgt.
    try:
        conn.execute("ALTER TABLE scrim_rounds ADD COLUMN registration_opens_at TEXT")
    except sqlite3.OperationalError:
        pass
    # Runden mit Einsatz (Tokens) sind immer sofort offen -- nur Gratis-Runden öffnen erst 48 Std. vorher.
    conn.execute("UPDATE scrim_rounds SET registration_opens_at = NULL WHERE status = 'open' AND entry_fee > 0 "
                 "AND registration_opens_at IS NOT NULL")
    # Ausgewertete Replays mit bekannter Session werden (klein, als JSON) aufgehoben:
    # stellt sich später eine andere Lobby als die Hauptlobby heraus, werden ihre
    # Replays nachträglich angewendet, statt verloren zu sein.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS parked_replays (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_key TEXT NOT NULL,
            session_id TEXT NOT NULL,
            round_id INTEGER NOT NULL,
            uploader_user_id TEXT,
            parsed_json TEXT NOT NULL,
            received_at TEXT,
            started_at TEXT,
            epic_hint TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_parked_replays_session ON parked_replays(event_key, session_id)")
    # Offene Qualifier: Epic-Konto aus der Hauptlobby, dessen Name einem angemeldeten
    # (nur mit Namen eingetragenen) Spieler ähnelt. Der Platz wird für das Konto
    # reserviert, bis der Support bestätigt, wem es gehört (oder dass es ein Fremder war).
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS epic_claims (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            round_id INTEGER NOT NULL,
            epic_id TEXT NOT NULL,
            epic_name TEXT,
            user_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            placement INTEGER,
            created_at TEXT NOT NULL,
            decided_at TEXT,
            UNIQUE(round_id, epic_id, user_id)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_epic_claims_round ON epic_claims(round_id, status)")
    # Duo/Trio-Anmeldung ohne vorher angelegtes Team: man meldet sich allein an (ein
    # "Runden-Team" entsteht automatisch, teams.round_id = Spiel 1) und lädt seinen Mate
    # direkt in der Runde ein. Runden-Teams (teams.round_scope = Spiel 1) erscheinen nicht unter Profil -> Teams.
    try:
        conn.execute("ALTER TABLE teams ADD COLUMN round_scope INTEGER")
    except sqlite3.OperationalError:
        pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS round_team_invites (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            round_id INTEGER NOT NULL,
            team_id INTEGER NOT NULL,
            inviter_id TEXT NOT NULL,
            invitee_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            decided_at TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_round_team_invites ON round_team_invites(round_id, status)")
    # Willkommens-Tokens sind seit 14.12.2026 normale Tokens: Reste und eingefrorene Gewinne
    # einmalig umbuchen (idempotent -- danach stehen beide Töpfe auf 0).
    for u in conn.execute("SELECT id, welcome_credits, welcome_frozen FROM users "
                          "WHERE COALESCE(welcome_credits, 0) > 0 OR COALESCE(welcome_frozen, 0) > 0").fetchall():
        amount = (u["welcome_credits"] or 0) + (u["welcome_frozen"] or 0)
        conn.execute("UPDATE users SET welcome_credits = 0, welcome_frozen = 0, "
                     "welcome_unlocked_at = COALESCE(welcome_unlocked_at, ?) WHERE id = ?", (now_iso(), u["id"]))
        conn.execute("UPDATE users SET credits = credits + ? WHERE id = ?", (amount, u["id"]))
        conn.execute("INSERT INTO credit_transactions (user_id, amount, reason, meta, credit_type) "
                     "VALUES (?, ?, 'welcome_unlocked', NULL, 'paid')", (u["id"], amount))
    conn.execute("UPDATE users SET welcome_unlocked_at = COALESCE(welcome_unlocked_at, welcome_granted_at) "
                 "WHERE welcome_granted_at IS NOT NULL")
    # Ein separates Guthaben (€) gibt es nicht mehr: ausgezahlt wird direkt aus Tokens (1 Token = 1 €).
    # Vorhandenes Guthaben einmalig als Tokens zurückbuchen -- angefangene Euro aufgerundet, damit
    # niemand etwas verliert. Idempotent: danach steht das Guthaben auf 0.
    for u in conn.execute("SELECT id, guthaben_cents FROM users WHERE guthaben_cents > 0").fetchall():
        tokens = -(-u["guthaben_cents"] // 100)
        conn.execute("UPDATE users SET guthaben_cents = 0, credits = credits + ? WHERE id = ?", (tokens, u["id"]))
        conn.execute("INSERT INTO guthaben_transactions (user_id, amount_cents, reason, meta) VALUES (?, ?, 'guthaben_back', 'tokens_only')",
                     (u["id"], -u["guthaben_cents"]))
        conn.execute("INSERT INTO credit_transactions (user_id, amount, reason, meta, credit_type) "
                     "VALUES (?, ?, 'guthaben_back', 'tokens_only', 'paid')", (u["id"], tokens))
        create_notification(conn, u["id"], "sticky_notice", "💶 Dein Guthaben ist jetzt in Tokens",
                            f"Ein separates Guthaben gibt es nicht mehr – du zahlst ab sofort direkt aus deinen Tokens aus "
                            f"(1 Token = 1 €). Wir haben dir dafür {tokens} {'Token' if tokens == 1 else 'Tokens'} gutgeschrieben.")
    conn.commit()
    conn.close()


def ensure_user_row(conn, user_id):
    """Guards against a stale session cookie outliving the database. Liest zuerst
    und schreibt nur, wenn die Zeile wirklich fehlt -- sonst nähme jede einzelne
    Anfrage kurz die Schreibsperre der Datenbank."""
    if conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone() is None:
        conn.execute("INSERT OR IGNORE INTO users (id) VALUES (?)", (user_id,))
        conn.commit()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user_id = session.get("user_id")
        if not user_id:
            return jsonify({"error": "Nicht angemeldet."}), 401
        # Guards against a stale session cookie outliving the database (e.g. a
        # free-tier host resetting its ephemeral disk while sessions persist).
        conn = get_db()
        ensure_user_row(conn, user_id)
        row = conn.execute("SELECT banned, ban_reason FROM users WHERE id = ?", (user_id,)).fetchone()
        if row and row["banned"]:
            conn.close()
            return jsonify({"error": "Dein Konto wurde gesperrt.", "banReason": row["ban_reason"]}), 403
        settle_expired_rounds_if_needed(conn)
        send_round_reminders_if_needed(conn)
        settle_finished_rounds_if_needed(conn)
        conn.close()
        return view(*args, **kwargs)
    return wrapped


def optional_login(view):
    """Wie login_required, aber lässt Gäste (ohne Session) durch — für
    Endpunkte, die man auch ohne Anmeldung ansehen können soll (z. B. die
    Scrim-Runden-Liste). Der View bekommt session.get("user_id") == None."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        user_id = session.get("user_id")
        conn = get_db()
        if user_id:
            ensure_user_row(conn, user_id)
            row = conn.execute("SELECT banned, ban_reason FROM users WHERE id = ?", (user_id,)).fetchone()
            if row and row["banned"]:
                conn.close()
                return jsonify({"error": "Dein Konto wurde gesperrt.", "banReason": row["ban_reason"]}), 403
        settle_expired_rounds_if_needed(conn)
        send_round_reminders_if_needed(conn)
        settle_finished_rounds_if_needed(conn)
        conn.close()
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user_id = session.get("user_id")
        if not user_id:
            return jsonify({"error": "Nicht angemeldet."}), 401
        if user_id not in ADMIN_USER_IDS:
            return jsonify({"error": "Kein Zugriff."}), 403
        conn = get_db()
        ensure_user_row(conn, user_id)
        settle_expired_rounds_if_needed(conn)
        send_round_reminders_if_needed(conn)
        settle_finished_rounds_if_needed(conn)
        conn.close()
        return view(*args, **kwargs)
    return wrapped


USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,20}$")


def username_taken(conn, candidate):
    return conn.execute(
        "SELECT 1 FROM users WHERE username = ? COLLATE NOCASE", (candidate,)
    ).fetchone() is not None


def generate_username(conn):
    """Zufälliger Anzeigename für neue Konten ohne Discord (z. B. Google)."""
    for _ in range(50):
        candidate = f"Player{secrets.randbelow(9000) + 1000}"
        if not username_taken(conn, candidate):
            return candidate
    return f"Player{secrets.token_hex(4)}"


def username_from_discord(conn, discord_user):
    """Discord-Benutzername als Anzeigename übernehmen -- auf die erlaubten
    Zeichen (USERNAME_RE) gekürzt; ist er schon vergeben, wird eine Zahl
    angehängt. Nicht verwendbar -> None (dann zufälliger Name)."""
    base = re.sub(r"[^A-Za-z0-9_]", "", discord_user.get("username") or "")[:20]
    if len(base) < 3:
        base = re.sub(r"[^A-Za-z0-9_]", "", discord_user.get("global_name") or "")[:20]
    if len(base) < 3:
        return None
    if reserved_username(base):
        base = (base + "_sp")[:20]
    if not username_taken(conn, base):
        return base
    for _ in range(50):
        suffix = str(secrets.randbelow(900) + 100)
        candidate = base[:20 - len(suffix)] + suffix
        if not username_taken(conn, candidate):
            return candidate
    return None


def get_or_create_username(conn, user_id):
    row = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
    if row and row["username"]:
        return row["username"]
    username = generate_username(conn)
    conn.execute("UPDATE users SET username = ? WHERE id = ?", (username, user_id))
    conn.commit()
    return username


def get_credits(conn, user_id):
    """Auszahlungsfähige Kredite (gegen Guthaben/Echtgeld eintauschbar) --
    aus Platzierungen in Runden, deren Teilnahmegebühr bezahlt wurde, oder
    aus dem Bonus eines Plan-Kaufs. Siehe auch get_free_credits."""
    row = conn.execute("SELECT credits FROM users WHERE id = ?", (user_id,)).fetchone()
    return row["credits"] if row else 0


def get_free_credits(conn, user_id):
    """Gratis-Kredite (NICHT gegen Guthaben/Echtgeld eintauschbar, wohl aber
    im Shop gegen alles andere) -- aus Platzierungen in Free-Join-Runden
    (Teilnahmegebühr nicht bezahlt, z.B. weil nicht genug auszahlungsfähige
    Kredite vorhanden waren)."""
    row = conn.execute("SELECT free_credits FROM users WHERE id = ?", (user_id,)).fetchone()
    return row["free_credits"] if row else 0


def has_epic_linked(conn, user_id):
    """Voraussetzung fürs Mitspielen: ohne verknüpften Epic-Account lässt sich
    diese Person später auch nicht über eine Replay-Auswertung erkennen (siehe
    apply_replay_placements) -- deshalb blockt das schon beim Beitritt."""
    return conn.execute(
        "SELECT 1 FROM epic_connections WHERE user_id = ?", (user_id,)
    ).fetchone() is not None


def add_credits(conn, user_id, amount, reason, meta=None):
    """Adjusts a user's PAID (auszahlungsfähigen) credit balance and logs the
    change. amount may be negative."""
    conn.execute("UPDATE users SET credits = credits + ? WHERE id = ?", (amount, user_id))
    if amount < 0:
        # Plan-Tokens sind eine Teilmenge der credits: wird anderweitig
        # ausgegeben (Shop, Eintausch ...), zuerst den Nicht-Plan-Anteil nehmen.
        conn.execute("UPDATE users SET plan_credits = MIN(plan_credits, MAX(credits, 0)) WHERE id = ?", (user_id,))
    conn.execute(
        "INSERT INTO credit_transactions (user_id, amount, reason, meta, credit_type) VALUES (?, ?, ?, ?, 'paid')",
        (user_id, amount, reason, meta),
    )


def add_free_credits(conn, user_id, amount, reason, meta=None):
    """Adjusts a user's FREE (nicht auszahlungsfähigen) credit balance und
    loggt die Änderung. amount darf negativ sein."""
    conn.execute("UPDATE users SET free_credits = free_credits + ? WHERE id = ?", (amount, user_id))
    conn.execute(
        "INSERT INTO credit_transactions (user_id, amount, reason, meta, credit_type) VALUES (?, ?, ?, ?, 'free')",
        (user_id, amount, reason, meta),
    )


def add_round_winnings(conn, user_id, amount, entry_paid, reason, meta=None, entry_source=None):
    """Schreibt eine Platzierungs-Gutschrift in den richtigen Topf: bezahlte
    Teilnahme -> auszahlungsfähige credits, Free-Join -> free_credits,
    mit Willkommens-Tokens bezahlt -> eingefroren (welcome_frozen), solange das
    Willkommensangebot noch nicht freigeschaltet ist. Zentrale Stelle für diese
    Entscheidung, damit sie überall (Auto-Abschluss, manuelle Admin-Eingabe,
    Bann-Neuzuordnung) gleich getroffen wird."""
    if amount == 0:
        return
    if entry_source == "free":
        # Mit Gratis-Tokens beigetreten -> Gewinn nur als Gratis-Tokens (nicht auszahlbar)
        add_free_credits(conn, user_id, amount, reason, meta)
        return
    if entry_source == "welcome" and not welcome_unlocked(conn, user_id):
        conn.execute(
            "UPDATE users SET welcome_frozen = MAX(welcome_frozen + ?, 0) WHERE id = ?", (amount, user_id)
        )
        conn.execute(
            "INSERT INTO credit_transactions (user_id, amount, reason, meta, credit_type) VALUES (?, ?, ?, ?, 'welcome_frozen')",
            (user_id, amount, reason, meta),
        )
        return
    if entry_paid:
        if amount < 0:
            clawback_paid(conn, user_id, -amount, reason, meta)
        else:
            add_credits(conn, user_id, amount, reason, meta)
    else:
        add_free_credits(conn, user_id, amount, reason, meta)


def clawback_paid(conn, user_id, amount, reason, meta=None):
    """Gewinn zurückbuchen, ohne dass Tokens ins Minus gehen: zuerst aus den Tokens, was fehlt aus
    schon umgetauschtem Guthaben (1 Token = 1 €); was dann noch fehlt, entfällt."""
    u = conn.execute("SELECT credits, guthaben_cents FROM users WHERE id = ?", (user_id,)).fetchone()
    if not u:
        return
    from_tokens = min(amount, max(u["credits"] or 0, 0))
    if from_tokens:
        add_credits(conn, user_id, -from_tokens, reason, meta)
    rest_cents = min((amount - from_tokens) * 100, max(u["guthaben_cents"] or 0, 0))
    if rest_cents:
        add_guthaben_cents(conn, user_id, -rest_cents, reason, meta)


def welcome_unlocked(conn, user_id):
    row = conn.execute("SELECT welcome_unlocked_at FROM users WHERE id = ?", (user_id,)).fetchone()
    return bool(row and row["welcome_unlocked_at"])


def get_welcome_credits(conn, user_id):
    row = conn.execute("SELECT welcome_credits FROM users WHERE id = ?", (user_id,)).fetchone()
    return row["welcome_credits"] if row else 0


def add_welcome_credits(conn, user_id, amount, reason, meta=None):
    conn.execute("UPDATE users SET welcome_credits = welcome_credits + ? WHERE id = ?", (amount, user_id))
    conn.execute(
        "INSERT INTO credit_transactions (user_id, amount, reason, meta, credit_type) VALUES (?, ?, ?, ?, 'welcome')",
        (user_id, amount, reason, meta),
    )


def pay_entry(conn, user_id, fee, round_id, reason="match_entry", allow_welcome=True):
    """Bezahlt eine Teilnahmegebühr und liefert die Quelle: 'plan' (Tokens aus
    einem Plan-Kauf), 'credits' (übrige auszahlbare Tokens), 'welcome'
    (Willkommens-Tokens) -- oder None, wenn nichts reicht (Free-Join).
    Reihenfolge: Plan-Tokens zuerst (die zählen fürs Freischalten des
    Willkommensangebots), dann übrige Tokens, Willkommens-Tokens zuletzt."""
    row = conn.execute(
        "SELECT credits, plan_credits, welcome_credits, free_credits FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    if not row:
        return None
    if fee <= 0:
        return "credits"
    if row["credits"] >= fee:
        source = "plan" if row["plan_credits"] >= fee else "credits"
        if source == "plan":
            conn.execute("UPDATE users SET plan_credits = plan_credits - ? WHERE id = ?", (fee, user_id))
        add_credits(conn, user_id, -fee, reason, str(round_id))
        return source
    if allow_welcome and row["welcome_credits"] >= fee:
        add_welcome_credits(conn, user_id, -fee, reason, str(round_id))
        return "welcome"
    return None


def count_welcome_plan_rounds(conn, user_id):
    """Abgeschlossene Runden seit dem Willkommens-Bonus, deren Teilnahme mit
    Plan-Tokens bezahlt war -- nur diese zählen fürs Freischalten."""
    row = conn.execute("SELECT welcome_granted_at FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row or not row["welcome_granted_at"]:
        return 0
    return conn.execute(
        "SELECT COUNT(*) AS c FROM scrim_participants sp JOIN scrim_rounds r ON r.id = sp.round_id "
        "WHERE sp.user_id = ? AND sp.status = 'accepted' AND sp.entry_source = 'plan' "
        "AND r.status = 'completed' AND r.completed_at >= ?",
        (user_id, row["welcome_granted_at"]),
    ).fetchone()["c"]


def maybe_unlock_welcome(conn, user_id):
    """Nach der 3. Plan-Runde: eingefrorene Gewinne + übrige Willkommens-Tokens
    werden auszahlbare Tokens. Committet nicht selbst."""
    row = conn.execute(
        "SELECT welcome_granted_at, welcome_unlocked_at, welcome_frozen, welcome_credits FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    if not row or not row["welcome_granted_at"] or row["welcome_unlocked_at"]:
        return False
    if count_welcome_plan_rounds(conn, user_id) < WELCOME_PLAN_ROUNDS_NEEDED:
        return False
    released = (row["welcome_frozen"] or 0) + (row["welcome_credits"] or 0)
    conn.execute(
        "UPDATE users SET welcome_unlocked_at = ?, welcome_frozen = 0, welcome_credits = 0 WHERE id = ?",
        (now_iso(), user_id),
    )
    if released:
        add_credits(conn, user_id, released, "welcome_unlocked", None)
    create_notification(
        conn, user_id, "welcome", "Willkommensbonus freigeschaltet",
        f"{released} Tokens sind jetzt auszahlbar." if released else "Dein Willkommensbonus ist vollständig freigeschaltet.",
    )
    return True


def welcome_friend_count(conn, user_id):
    return conn.execute("SELECT COUNT(*) AS c FROM users WHERE referred_by = ?", (user_id,)).fetchone()["c"]


def maybe_grant_welcome(conn, user_id):
    """Schreibt den Willkommens-Bonus EINMALIG gut, sobald 2 geworbene Freunde
    registriert sind und das eigene Epic-Konto verknüpft ist. Atomar über
    welcome_granted_at IS NULL, damit parallele Requests nicht doppelt zahlen.
    Committet nicht selbst."""
    if not user_id or not has_epic_linked(conn, user_id):
        return False
    if welcome_friend_count(conn, user_id) < WELCOME_FRIENDS_NEEDED:
        return False
    cur = conn.execute(
        "UPDATE users SET welcome_granted_at = ? WHERE id = ? AND welcome_granted_at IS NULL", (now_iso(), user_id)
    )
    if cur.rowcount == 0:
        return False
    # Ab 14.12.2026: normale Tokens ohne Bedingungen (kein Einfrieren, keine Plan-Runden).
    conn.execute("UPDATE users SET welcome_unlocked_at = ? WHERE id = ?", (now_iso(), user_id))
    add_credits(conn, user_id, WELCOME_BONUS, "welcome_bonus", None)
    create_notification(
        conn, user_id, "welcome", "Willkommensbonus erhalten 🎁",
        f"{WELCOME_BONUS} Tokens sind gutgeschrieben – viel Erfolg!",
    )
    return True


QUALIFIER_BONUS = 2
# Die Teilnahme-Prämie gilt ab Quali-Tag 3. Für frühere Spiele bekommen sie nur die Finalisten.
QUALIFIER_BONUS_FROM = "2026-12-15 00:00:00"


def grant_qualifier_bonus(conn, game):
    """Einmalig QUALIFIER_BONUS normale Tokens für jeden, der in einem Qualifier-Spiel
    mitgespielt hat (in der Spielerliste des Replays oder mit Platzierung) -- auch wer sich
    dabei fürs Finale qualifiziert hat. Atomar über users.qualifier_bonus_at. Committet nicht."""
    if not game or not game["tournament_id"]:
        return 0
    trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (game["tournament_id"],)).fetchone()
    if not trow or tournament_format(trow) != "qualifier":
        return 0
    roster = {(r["epic_id"] or "").lower() for r in conn.execute(
        "SELECT epic_id FROM round_lobby_players WHERE round_id = ? AND source = 'replay'", (game["id"],))}
    only = None
    if game["starts_at"] < QUALIFIER_BONUS_FROM:
        only = set()
        for q in conn.execute("SELECT user_ids FROM tournament_qualifications"):
            only.update(json.loads(q["user_ids"]))
    given = 0
    for p in conn.execute(
            "SELECT sp.user_id, sp.placement, ec.epic_account_id FROM scrim_participants sp "
            "LEFT JOIN epic_connections ec ON ec.user_id = sp.user_id "
            "WHERE sp.round_id = ? AND sp.status = 'accepted'", (game["id"],)).fetchall():
        played = p["placement"] is not None or (p["epic_account_id"] or "").lower() in roster
        if not played or p["user_id"] in ADMIN_USER_IDS or (only is not None and p["user_id"] not in only):
            continue
        cur = conn.execute("UPDATE users SET qualifier_bonus_at = ? WHERE id = ? AND qualifier_bonus_at IS NULL",
                           (now_iso(), p["user_id"]))
        if not cur.rowcount:
            continue
        add_credits(conn, p["user_id"], QUALIFIER_BONUS, "qualifier_bonus", str(game["id"]))
        create_notification(conn, p["user_id"], "welcome", f"🎁 {QUALIFIER_BONUS} Tokens für deine Quali-Teilnahme",
                            "Danke fürs Mitspielen – frei verwendbar.", link=f"round:{game['id']}")
        given += 1
    return given


def get_snipes(conn, user_id):
    row = conn.execute("SELECT snipes FROM users WHERE id = ?", (user_id,)).fetchone()
    return row["snipes"] if row else 0


def add_snipes(conn, user_id, amount):
    conn.execute("UPDATE users SET snipes = snipes + ? WHERE id = ?", (amount, user_id))


# Snipe-Preise (je 1): Spielerliste einer Runde sehen / Statistiken eines
# anderen Spielers sehen. Beides bleibt danach dauerhaft freigeschaltet.
SNIPE_COST_ROUND_PLAYERS = 1
SNIPE_COST_PLAYER_STATS = 1


def has_snipe_unlock(conn, user_id, kind, target):
    if not user_id:
        return False
    return conn.execute(
        "SELECT 1 FROM snipe_unlocks WHERE user_id = ? AND kind = ? AND target = ?",
        (user_id, kind, str(target)),
    ).fetchone() is not None


def spend_snipes_for_unlock(conn, user_id, kind, target, cost):
    """Zieht `cost` Snipes ab und merkt sich die Freischaltung. Bereits
    freigeschaltet -> kostenlos True. Zu wenig Snipes -> False."""
    if has_snipe_unlock(conn, user_id, kind, target):
        return True
    cur = conn.execute(
        "UPDATE users SET snipes = snipes - ? WHERE id = ? AND snipes >= ?", (cost, user_id, cost)
    )
    if cur.rowcount == 0:
        return False
    conn.execute(
        "INSERT INTO snipe_unlocks (user_id, kind, target) VALUES (?, ?, ?)", (user_id, kind, str(target))
    )
    return True


def round_players_revealed(round_row, player_count):
    """Solange eine Runde offen ist, bleibt die Spielerliste immer verdeckt --
    sichtbar nur mit Snipe. Danach zeigt das Leaderboard die Namen ohnehin."""
    return round_row["status"] != "open"


def spend_tokens(conn, user_id, cost, reason, meta):
    """Zieht `cost` Tokens ab (Gratis-Tokens zuerst, damit die wertvolleren
    auszahlungsfähigen möglichst lange erhalten bleiben). False, wenn das
    Guthaben nicht reicht. Committet nicht selbst."""
    free_balance = get_free_credits(conn, user_id)
    paid_balance = get_credits(conn, user_id)
    if free_balance + paid_balance < cost:
        return False
    from_free = min(free_balance, cost)
    from_paid = cost - from_free
    if from_free:
        add_free_credits(conn, user_id, -from_free, reason, meta)
    if from_paid:
        add_credits(conn, user_id, -from_paid, reason, meta)
    return True


def create_notification(conn, user_id, ntype, title, body=None, link=None):
    """Zentrale Stelle, um einem Nutzer eine Glocken-Benachrichtigung
    anzulegen (team_invite, payout_paid, announcement, ...). Committet
    NICHT selbst -- der Aufrufer entscheidet, ob/wann committet wird.
    link: wohin ein Klick führt -- "round:<id>", "profile:connections",
    "profile:payout", "spclient" oder "admin"."""
    conn.execute(
        "INSERT INTO notifications (user_id, type, title, body, link) VALUES (?, ?, ?, ?, ?)",
        (user_id, ntype, title, body, link),
    )


def get_guthaben_cents(conn, user_id):
    row = conn.execute("SELECT guthaben_cents FROM users WHERE id = ?", (user_id,)).fetchone()
    return row["guthaben_cents"] if row else 0


def add_guthaben_cents(conn, user_id, amount_cents, reason, meta=None):
    """Adjusts a user's real-money-equivalent balance (in cents) and logs it."""
    conn.execute(
        "UPDATE users SET guthaben_cents = guthaben_cents + ? WHERE id = ?", (amount_cents, user_id)
    )
    conn.execute(
        "INSERT INTO guthaben_transactions (user_id, amount_cents, reason, meta) VALUES (?, ?, ?, ?)",
        (user_id, amount_cents, reason, meta),
    )


# Erinnerungen vor Rundenstart: "Regeln nochmal durchlesen".
ROUND_REMINDER_MINUTES = (1440, 360, 180, 60, 30, 15, 5)
DAY_BEFORE = 1440                    # Stufe "morgen um ..." (nur am Vortag, nur für Angemeldete)
JOIN_KEY = 100000                    # round_reminders_sent.minutes für "Jetzt anmelden" (eigener Schlüssel)
REMINDER_TYPES = ("round_reminder", "round_tomorrow", "round_join")
# Pop-ups, die oben rechts stehen bleiben, bis sie per X geschlossen werden (oder die Runde vorbei ist).
STICKY_NOTIF_TYPES = ("sticky_notice", "round_reminder", "round_tomorrow", "support_reply", "replay_request",
                      "payout_paid", "payout_rejected", "round_cancelled")
# Diese stehenden Pop-ups verschwinden von selbst, sobald ihre Runde nicht mehr offen ist.
# Absagen (round_cancelled) gerade NICHT -- die muss man selbst wegdrücken, sonst
# verpasst man den Grund.
STICKY_AUTOCLEAR_TYPES = tuple(t for t in STICKY_NOTIF_TYPES if t != "round_cancelled")

# Absage-Stichworte: kurz genug für die rote Pille auf der Rundenkarte.
CANCEL_LABELS = ("Zu wenig Spieler", "Technische Probleme", "Fortnite-Störung", "Terminänderung",
                 "Vom Veranstalter")
CANCEL_LABEL_MAX = 22


def cancel_label_for(reason=None, label=None):
    """Kurzes Stichwort zu einer Absage. Ein gewähltes Stichwort gewinnt; sonst wird
    es aus dem ausführlichen Grund abgeleitet (auch für alte Absagen ohne Stichwort)."""
    label = " ".join((label or "").split())
    if label:
        return label[:CANCEL_LABEL_MAX]
    text = " ".join((reason or "").split())
    low = text.lower()
    if not text:
        return None
    if re.search(r"wenig(e)? (spieler|teilnehmer|anmeldungen)|nicht genug (spieler|teilnehmer)|not enough players", low):
        return "Zu wenig Spieler"
    if re.search(r"fortnite.*(down|wartung|störung|offline|update)|epic.*(down|störung|wartung)", low):
        return "Fortnite-Störung"
    if re.search(r"technisch|server|störung|fehler|bug", low):
        return "Technische Probleme"
    if re.search(r"verschoben|neuer termin|terminänderung", low):
        return "Terminänderung"
    if len(text) <= CANCEL_LABEL_MAX:
        return text.rstrip(".")
    return "Vom Veranstalter"


def replace_reminder(conn, user_id, round_id, ntype, title, body):
    """Erinnerung zu einer Runde anlegen und ältere Erinnerungen derselben Runde entfernen --
    wer länger nicht online war, sieht nur die aktuelle statt aller Stufen auf einmal."""
    conn.execute(f"DELETE FROM notifications WHERE user_id = ? AND link = ? AND type IN ({','.join('?' * len(REMINDER_TYPES))})",
                 (user_id, f"round:{round_id}", *REMINDER_TYPES))
    create_notification(conn, user_id, ntype, title, body, link=f"round:{round_id}")


def berlin_date(dt):
    return berlin_time(dt).date()


def reminder_left_text(left_min):
    """Restzeit für Erinnerungen: "6 Std.", "1 Std.", "15 Min." """
    if left_min > 50:
        return f"{max(1, round(left_min / 60))} Std."
    return f"{max(1, math.ceil(left_min))} Min."


def join_reminder_targets(conn, r):
    """Wer eine "Jetzt anmelden"-Erinnerung für Runde r bekommt: alle mit verknüpftem Epic-Konto,
    die (noch) nicht dabei sind -- nur solange die Anmeldung offen ist und Plätze frei sind.
    Turnier: nur Spiel 1 (der Tag), kein Finale; schon fürs Finale Qualifizierte nicht."""
    if r["status"] != "open" or (r["game_no"] or 1) > 1 or registration_closed(r) or registration_not_open_yet(r):
        return []
    trow = tournament_row(conn, r) if r["tournament_id"] else None
    if trow is not None and tournament_format(trow) == "final":
        return []
    if not (trow is not None and tournament_open_lobby(trow)) and not round_unlimited(r):
        taken = conn.execute("SELECT COUNT(*) FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
                             (r["id"],)).fetchone()[0]
        if taken >= (r["max_players"] or 100):
            return []
    skip = set()
    if trow is not None and trow["final_id"]:
        for q in conn.execute("SELECT q.user_ids FROM tournament_qualifications q JOIN tournaments t ON t.id = q.qualifier_id "
                              "WHERE t.final_id = ?", (trow["final_id"],)):
            skip.update(json.loads(q["user_ids"]))
    rows = conn.execute(
        "SELECT ec.user_id FROM epic_connections ec JOIN users u ON u.id = ec.user_id "
        "WHERE COALESCE(u.banned, 0) = 0 AND ec.user_id NOT IN (SELECT user_id FROM scrim_participants WHERE round_id = ?)",
        (r["id"],)).fetchall()
    return [x["user_id"] for x in rows if x["user_id"] not in skip]
ROUND_REMINDER_CHECK_INTERVAL_S = 15
_last_reminder_check = None  # None = noch nie geprüft


def send_round_reminders_if_needed(conn):
    """Legt für alle bestätigten Teilnehmer offener Runden je eine Glocken-
    Benachrichtigung 30, 15 und 5 Minuten vor Start an. Wie die übrigen
    Rundenprüfungen lazy bei Requests (das Frontend fragt die Glocke alle 15 s
    ab), gedrosselt auf einmal pro ROUND_REMINDER_CHECK_INTERVAL_S. Eine
    verpasste Stufe wird nicht nachgeholt; wer sich z. B. 10 Min. vorher
    anmeldet, bekommt nur noch die 15- (mit echter Restzeit) und 5-Min.-Erinnerung."""
    global _last_reminder_check
    mono = time.monotonic()
    if _last_reminder_check is not None and mono - _last_reminder_check < ROUND_REMINDER_CHECK_INTERVAL_S:
        return
    _last_reminder_check = mono
    if conn.in_transaction:
        conn.commit()
    with _write_lock:                       # auch aus Abfragen ohne Anfrage-Sperre aufgerufen
        _send_round_reminders(conn)


NEXT_GAME_KEY = 200000               # round_reminders_sent.minutes für "Spiel N startet gleich"
NEXT_GAME_TITLE = "startet gleich"


def _announce_next_tournament_games(conn):
    """Turnier-Folgespiele: Sobald das Spiel davor vorbei ist (Spielende erkannt oder
    abgeschlossen) und noch kein Code da ist, bekommen die Angemeldeten einmal
    "Spiel N startet gleich". Kommt der Code, verschwindet diese Meldung wieder
    (dann gilt die Code-Meldung). Liefert True, wenn sich etwas geändert hat."""
    changed = False
    for r in conn.execute(
            "SELECT g.* FROM scrim_rounds g JOIN scrim_rounds prev ON prev.tournament_id = g.tournament_id "
            "AND prev.game_no = g.game_no - 1 WHERE g.tournament_id IS NOT NULL AND g.status = 'open' "
            "AND g.game_no > 1 AND COALESCE(g.match_code, '') = '' "
            "AND (prev.status = 'completed' OR prev.finished_at IS NOT NULL)").fetchall():
        for p in conn.execute("SELECT user_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
                              (r["id"],)).fetchall():
            cur = conn.execute("INSERT OR IGNORE INTO round_reminders_sent (round_id, user_id, minutes) VALUES (?, ?, ?)",
                               (r["id"], p["user_id"], NEXT_GAME_KEY))
            if cur.rowcount:
                replace_reminder(conn, p["user_id"], r["id"], "round_reminder",
                                 f"🎮 {round_display_name(r)} {NEXT_GAME_TITLE}",
                                 "Das Spiel davor ist vorbei – der Code erscheint in Kürze auf der Rundenseite.")
                changed = True
    # Alte Uhrzeit-Erinnerungen ("startet in 2 Min.") von Folgespielen stimmen nie -- weg damit
    conn.execute(
        "DELETE FROM notifications WHERE type = 'round_reminder' AND title LIKE '%startet in%' AND link IN "
        "(SELECT 'round:' || id FROM scrim_rounds WHERE tournament_id IS NOT NULL AND game_no > 1)")
    # Code ist da: "startet gleich" ist erledigt
    cur = conn.execute(
        "DELETE FROM notifications WHERE type = 'round_reminder' AND title LIKE ? AND link IN "
        "(SELECT 'round:' || id FROM scrim_rounds WHERE tournament_id IS NOT NULL AND COALESCE(match_code, '') != '')",
        (f"%{NEXT_GAME_TITLE}",))
    return changed or bool(cur.rowcount)


def _send_round_reminders(conn):
    now = datetime.now(timezone.utc)
    horizon = (now + timedelta(minutes=max(ROUND_REMINDER_MINUTES))).strftime("%Y-%m-%d %H:%M:%S")
    rounds = conn.execute(
        "SELECT * FROM scrim_rounds WHERE status = 'open' AND starts_at <= ? AND starts_at > ?",
        (horizon, now.strftime("%Y-%m-%d %H:%M:%S")),
    ).fetchall()
    thresholds = sorted(ROUND_REMINDER_MINUTES, reverse=True)
    changed = _announce_next_tournament_games(conn)
    # "Morgen um ..." gilt nur am Vortag: am Spieltag (deutsche Zeit) verschwindet sie
    for r in rounds:
        if berlin_date(parse_iso(r["starts_at"])) == berlin_date(now):
            cur = conn.execute("DELETE FROM notifications WHERE type = 'round_tomorrow' AND link = ?", (f"round:{r['id']}",))
            changed = changed or bool(cur.rowcount)
    for r in rounds:
        left_min = (parse_iso(r["starts_at"]) - now).total_seconds() / 60
        # Aktuelle Stufe: die kleinste Schwelle, die noch >= Restzeit ist.
        stage = None
        for i, t in enumerate(thresholds):
            lower = thresholds[i + 1] if i + 1 < len(thresholds) else 0
            if lower < left_min <= t:
                stage = t
                break
        if stage is None:
            continue
        start_dt = parse_iso(r["starts_at"])
        if stage == DAY_BEFORE:
            # "Morgen um ..." nur am Vortag -- am Spieltag selbst wäre sie falsch
            if (r["game_no"] or 1) > 1 or berlin_date(start_dt) != berlin_date(now) + timedelta(days=1):
                continue
            for p in conn.execute("SELECT user_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
                                  (r["id"],)).fetchall():
                cur = conn.execute("INSERT OR IGNORE INTO round_reminders_sent (round_id, user_id, minutes) VALUES (?, ?, ?)",
                                   (r["id"], p["user_id"], DAY_BEFORE))
                if cur.rowcount:
                    replace_reminder(conn, p["user_id"], r["id"], "round_tomorrow",
                                     f"📅 Morgen um {berlin_time(start_dt).strftime('%H:%M')} Uhr: {round_display_name(r, with_game=False)}",
                                     "Du bist angemeldet – wir erinnern dich nochmal kurz vorher.")
                    changed = True
            continue
        # Folgespiele eines Turniers: keine Uhrzeit-Erinnerungen -- wann sie wirklich
        # beginnen, hängt vom Spiel davor ab (siehe _announce_next_tournament_games).
        if r["tournament_id"] and (r["game_no"] or 1) > 1:
            continue
        shown = max(1, math.ceil(left_min))
        # Team-Runden: wer seine Teilnahme noch nicht bestätigt hat, wird daran erinnert
        # (zählt sonst nicht mit); der Owner erfährt, auf wen das Team noch wartet.
        for p in conn.execute(
            "SELECT sp.user_id, sp.team_id, t.owner_id, t.name AS team_name, u.username FROM scrim_participants sp "
            "JOIN teams t ON t.id = sp.team_id JOIN users u ON u.id = sp.user_id "
            "WHERE sp.round_id = ? AND sp.status = 'pending'", (r["id"],)).fetchall():
            if (r["game_no"] or 1) > 1:
                break
            cur = conn.execute(
                "INSERT OR IGNORE INTO round_reminders_sent (round_id, user_id, minutes) VALUES (?, ?, ?)",
                (r["id"], p["user_id"], stage),
            )
            if cur.rowcount:
                create_notification(
                    conn, p["user_id"], "match_request", f"{round_display_name(r, with_game=False)} startet in {reminder_left_text(left_min)}",
                    f"Bestätige deine Teilnahme für „{p['team_name']}“, sonst spielst du nicht mit.", link=f"round:{r['id']}")
                if stage in (30, 5) and p["owner_id"]:
                    create_notification(
                        conn, p["owner_id"], "match_request", f"{round_display_name(r, with_game=False)}: Teammate fehlt noch",
                        f"{p['username'] or 'Dein Teammate'} hat die Teilnahme für „{p['team_name']}“ noch nicht bestätigt.",
                        link=f"round:{r['id']}")
                changed = True
        # Duo/Trio allein angemeldet: rechtzeitig an den Mate erinnern (einmal je Stufe).
        if (r["team_size"] or 1) > 1 and (r["game_no"] or 1) == 1 and stage in (30, 5):
            for p in conn.execute(
                "SELECT sp.user_id FROM scrim_participants sp WHERE sp.round_id = ? AND sp.status = 'accepted' "
                "AND sp.team_id IS NOT NULL AND (SELECT COUNT(*) FROM scrim_participants x WHERE x.round_id = sp.round_id "
                "AND x.team_id = sp.team_id AND x.status = 'accepted') < ?", (r["id"], r["team_size"])).fetchall():
                cur = conn.execute("INSERT OR IGNORE INTO round_reminders_sent (round_id, user_id, minutes) VALUES (?, ?, ?)",
                                   (r["id"], p["user_id"], -stage))
                if cur.rowcount:
                    create_notification(
                        conn, p["user_id"], "match_request", f"{round_display_name(r, with_game=False)}: Mate fehlt noch",
                        "Lade deinen Mate über ＋ ein – " + ("sonst bekommst du keinen Code." if r["tournament_id"] else "sonst wirst du abgemeldet."), link=f"round:{r['id']}")
                    changed = True
        participants = conn.execute(
            "SELECT user_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted'", (r["id"],)
        ).fetchall()
        for p in participants:
            cur = conn.execute(
                "INSERT OR IGNORE INTO round_reminders_sent (round_id, user_id, minutes) VALUES (?, ?, ?)",
                (r["id"], p["user_id"], stage),
            )
            if cur.rowcount:
                replace_reminder(conn, p["user_id"], r["id"], "round_reminder",
                                 f"⏰ Deine Runde {round_display_name(r)} startet in {reminder_left_text(left_min)}",
                                 "Du bist angemeldet – viel Erfolg!")
                changed = True
        # Alle anderen: "Jetzt noch anmelden" zu denselben Zeiten
        for uid in join_reminder_targets(conn, r):
            cur = conn.execute("INSERT OR IGNORE INTO round_reminders_sent (round_id, user_id, minutes) VALUES (?, ?, ?)",
                               (r["id"], uid, JOIN_KEY + stage))
            if cur.rowcount:
                replace_reminder(conn, uid, r["id"], "round_join",
                                 f"📣 {round_display_name(r, with_game=False)} startet in {reminder_left_text(left_min)}",
                                 "Noch Plätze frei – melde dich jetzt noch an!" if not (r["entry_fee"] or 0)
                                 else f"Noch Plätze frei – jetzt anmelden ({r['entry_fee']} Tokens).")
                changed = True
    # Immer abschließen -- auch ein ignoriertes INSERT öffnet eine Transaktion, und
    # mit offener Transaktion darf nie auf die Anfrage-Sperre gewartet werden.
    if changed or conn.in_transaction:
        conn.commit()


HOLD_REASONS = {
    "few": "Es haben sich noch nicht genug Spieler angemeldet.",
    "nokey": "Der Match-Schlüssel ist noch nicht da.",
    # Runde gespielt, aber keine Aufzeichnung: bleibt offen, bis ein Replay da ist (Admin)
    "replay": "Die Auswertung wartet auf ein Replay eines Mitspielers.",
}


def held_reason_of(conn, row):
    """Grund, warum der Beginn einer Runde (bzw. eines Turniers) aufgeschoben ist, oder None."""
    games = tournament_games(conn, row["tournament_id"]) if row["tournament_id"] else [row]
    for g in games:
        if g["status"] == "open" and g["held_reason"] and g["held_reason"] != "replay":
            return HOLD_REASONS.get(g["held_reason"], g["held_reason"])
    return None


def _next_expired_round_action(conn, now):
    """Die nächste fällige Aktion für eine offene Runde, deren Startzeit erreicht
    ist: ("hold_few" | "postpone" | "hold_nokey" | "unhold", round_row) oder None.
    Es wird NIE automatisch storniert: Fehlen Spieler oder (nach den automatischen
    Verschiebungen) der Schlüssel, wird der Beginn aufgeschoben -- die Runde bleibt
    mit allen Anmeldungen stehen, die Spieler bekommen einmal Bescheid, und der
    Veranstalter verschiebt oder storniert selbst."""
    rows = conn.execute("SELECT * FROM scrim_rounds WHERE status = 'open' ORDER BY starts_at ASC, id ASC").fetchall()
    held_tournaments = {r["tournament_id"] for r in rows if r["held_reason"] and r["tournament_id"]}
    for round_row in rows:
        if parse_iso(round_row["starts_at"]) > now:
            continue
        player_count = conn.execute(
            "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ?", (round_row["id"],)
        ).fetchone()["c"]
        # Die Mindestteilnehmerzahl gilt für den Start eines Turniers (Spiel 1). Läuft es,
        # werden die Folgespiele gespielt -- auch wenn im Qualifier schon Qualifizierte
        # ausgetragen sind oder jemand abgesprungen ist.
        later_game = bool(round_row["tournament_id"]) and (round_row["game_no"] or 1) > 1
        enough = player_count >= round_row["min_players"] or (later_game and player_count > 0)
        key_ok = bool(round_row["match_code"]) or now < parse_iso(round_row["starts_at"]) + CODE_MISSING_GRACE
        if round_row["held_reason"] == "replay":
            continue                  # wartet auf ein Replay -- nur der Admin beendet das
        if round_row["held_reason"]:
            # Aufgeschoben -- erledigt sich von selbst, sobald der Grund weg ist
            # (Mindestteilnehmer gesenkt, Schlüssel eingetragen).
            if enough and key_ok:
                return "unhold", round_row
            continue
        if round_row["tournament_id"] in held_tournaments:
            continue                  # ein früheres Spiel wartet schon auf den Veranstalter
        if not enough:
            return "hold_few", round_row
        # Genug Spieler, aber noch kein Schlüssel: 10 Minuten nach Start um 30
        # Minuten verschieben (Folgespiele mit), höchstens MAX_AUTO_POSTPONES-mal.
        if not key_ok:
            if (round_row["postponed_count"] or 0) < MAX_AUTO_POSTPONES:
                return "postpone", round_row
            return "hold_nokey", round_row
    return None


def hold_round(conn, round_row, reason):
    """Beginn aufschieben statt stornieren: einmal Bescheid an die Spieler und die Admins."""
    conn.execute("UPDATE scrim_rounds SET held_reason = ?, held_at = ? WHERE id = ?", (reason, now_iso(), round_row["id"]))
    name = round_display_name(round_row, with_game=not (round_row["tournament_id"] and reason == "few"))
    text = HOLD_REASONS[reason] + " Der Beginn ist aufgeschoben – du bleibst angemeldet und bekommst Bescheid, sobald es weitergeht."
    for p in conn.execute("SELECT user_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
                          (round_row["id"],)).fetchall():
        create_notification(conn, p["user_id"], "match_postponed", f"{name}: Beginn aufgeschoben", text,
                            link=f"round:{round_row['id']}")
    for admin_id in ADMIN_USER_IDS:
        if conn.execute("SELECT 1 FROM users WHERE id = ?", (admin_id,)).fetchone():
            create_notification(conn, admin_id, "announcement", f"Aktion nötig: {name}",
                                HOLD_REASONS[reason] + " Bitte im Admin-Center verschieben oder stornieren.",
                                link=f"round:{round_row['id']}")


def team_completeness(conn, round_id, team_size):
    """Duo/Trio: (vollständige Teams, Spieler in vollständigen Teams, Spieler ohne
    vollständiges Team) -- nur vollständige Teams bekommen den Code und spielen."""
    if (team_size or 1) <= 1:
        n = conn.execute("SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
                         (round_id,)).fetchone()["c"]
        return n, n, 0
    complete_teams = complete_players = incomplete = 0
    for r in conn.execute("SELECT team_id, COUNT(*) AS c FROM scrim_participants WHERE round_id = ? AND status = 'accepted' "
                          "GROUP BY team_id", (round_id,)).fetchall():
        if r["team_id"] is not None and r["c"] >= team_size:
            complete_teams += 1
            complete_players += r["c"]
        else:
            incomplete += r["c"]
    return complete_teams, complete_players, incomplete


def incomplete_team_users(conn, first):
    """Duo/Trio: Spieler (Spiel 1), deren Team nicht vollständig ist -- {user_id: team_id}.
    Ohne vollständiges Team spielt niemand allein mit."""
    size = first["team_size"] or 1
    if size <= 1:
        return {}
    rows = conn.execute(
        "SELECT user_id, team_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
        (first["id"],)).fetchall()
    count = {}
    for r in rows:
        if r["team_id"] is not None:
            count[r["team_id"]] = count.get(r["team_id"], 0) + 1
    return {r["user_id"]: r["team_id"] for r in rows
            if r["team_id"] is None or count[r["team_id"]] < size}


def team_incomplete_for(conn, round_row, user_id):
    first = first_game(conn, round_row)
    return user_id in incomplete_team_users(conn, first)


def _rounds_with_teams_to_lock(conn, now):
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    return conn.execute(
        "SELECT * FROM scrim_rounds WHERE status = 'open' AND team_size > 1 AND starts_at <= ? "
        "AND (tournament_id IS NULL OR COALESCE(game_no, 1) = 1) "
        "AND (teams_locked_at IS NULL OR teams_locked_at < starts_at)", (stamp,)).fetchall()


def lock_round_teams(conn, first, reason="start"):
    """Start eines Duo/Trio (bei Turnieren: Spiel 1): Wer noch ohne vollständiges Team
    dasteht, wird abgemeldet (Gebühr zurück) -- allein in einer Duo-Runde zu spielen
    gibt es nicht. Ab jetzt lässt sich am Team nichts mehr ändern. Committet nicht."""
    # Turniere: niemand wird abgemeldet -- ohne vollständiges Team gibt es nur keinen
    # Code; den Mate kann man (offener Qualifier) noch bis zum letzten Spiel hinzufügen.
    dropped = {} if first["tournament_id"] else incomplete_team_users(conn, first)
    if dropped:
        name = round_display_name(first, with_game=False)
        for uid in dropped:
            refunded = refund_round_entries(conn, first["id"], [uid])
            refund_welcome_entry(conn, first["id"], uid)
            create_notification(
                conn, uid, "round_cancelled", f"{name}: nicht dabei – Team unvollständig",
                ("Die Runde ist voll und du hattest noch keinen Mate." if reason == "full"
                 else "Ohne Mate kannst du nicht mitspielen.")
                + (" Gebühr erstattet." if uid in refunded else ""),
                link=f"round:{first['id']}")
            conn.execute("DELETE FROM scrim_participants WHERE round_id = ? AND user_id = ?", (first["id"], uid))
        for tid in {t for t in dropped.values() if t is not None}:
            # unbestätigte Mitglieder (alte Profil-Team-Anmeldung) fallen mit weg
            conn.execute("DELETE FROM scrim_participants WHERE round_id = ? AND team_id = ? AND status = 'pending'",
                         (first["id"], tid))
            team = conn.execute("SELECT round_scope FROM teams WHERE id = ?", (tid,)).fetchone()
            cancel_team_invites(conn, tid)
            if team and team["round_scope"] is not None:
                conn.execute("DELETE FROM team_members WHERE team_id = ?", (tid,))
                conn.execute("DELETE FROM teams WHERE id = ?", (tid,))
        mirror_tournament_entry(conn, first)
        app.logger.info("%s: %s Spieler ohne vollständiges Team abgemeldet.", name, len(dropped))
    conn.execute("UPDATE scrim_rounds SET teams_locked_at = ? WHERE id = ?", (now_iso(), first["id"]))


SERIES_CARRY_EVERY = 60          # Sekunden zwischen zwei Abgleichen
_series_carry_at = [0.0]


def carry_series_registrations(conn, force=False):
    """Qualifier-Serie (gleiches Finale): Wer sich für einen Quali-Tag angemeldet hat, ist
    automatisch auch für alle anderen noch offenen Quali-Tage angemeldet -- mit demselben
    Mate (sofern der noch nicht im Finale bzw. schon anders angemeldet ist, sonst allein,
    dann kann er einen neuen Mate einladen). Nur kostenlose offene Qualifier, deren
    Spiel 1 noch nicht begonnen hat. Jeder Spieler wird je Tag nur einmal übernommen;
    wer sich danach abmeldet, bleibt abgemeldet. Committet nicht. Gibt die Anzahl
    neu angemeldeter Spieler zurück."""
    now = datetime.now(timezone.utc)
    if not force and time.time() - _series_carry_at[0] < SERIES_CARRY_EVERY:
        return 0
    _series_carry_at[0] = time.time()
    added = 0
    quals = [t for t in conn.execute("SELECT * FROM tournaments WHERE final_id IS NOT NULL").fetchall()
             if tournament_format(t) == "qualifier"]
    firsts = {}
    for t in quals:
        games = tournament_games(conn, t["id"])
        if games:
            firsts[t["id"]] = games[0]
    banned = {r["id"] for r in conn.execute("SELECT id FROM users WHERE banned = 1")}
    for trow in quals:
        first = firsts.get(trow["id"])
        if not first or not tournament_open_lobby(trow) or first["status"] != "open" or (first["entry_fee"] or 0) > 0:
            continue
        if parse_iso(first["starts_at"]) <= now or registration_closed(first) or registration_not_open_yet(first):
            continue
        siblings = sorted([firsts[q["id"]] for q in quals if q["id"] != trow["id"] and q["final_id"] == trow["final_id"]
                           and q["id"] in firsts], key=lambda g: g["starts_at"], reverse=True)
        if not siblings:
            continue
        registered = {r["user_id"] for r in conn.execute(
            "SELECT user_id FROM scrim_participants WHERE round_id = ?", (first["id"],))}
        # Wer hier schon angemeldet ist (selbst oder übernommen), gilt als übernommen.
        conn.executemany("INSERT OR IGNORE INTO series_carry (user_id, tournament_id) VALUES (?, ?)",
                         [(u, trow["id"]) for u in registered])
        carried = {r["user_id"] for r in conn.execute(
            "SELECT user_id FROM series_carry WHERE tournament_id = ?", (trow["id"],))}
        qualified = set()
        for q in conn.execute("SELECT q.user_ids FROM tournament_qualifications q JOIN tournaments t ON t.id = q.qualifier_id "
                              "WHERE t.final_id = ?", (trow["final_id"],)):
            qualified.update(json.loads(q["user_ids"]))
        blocked = lambda u: u in registered or u in carried or u in qualified or u in banned
        # jüngste Anmeldung je Spieler (Team von dort)
        latest = {}
        for sib in siblings:
            for r in conn.execute("SELECT user_id, team_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
                                  (sib["id"],)):
                latest.setdefault(r["user_id"], (r["team_id"], sib["id"]))
        owners = {}
        for uid, (team_id, _src) in latest.items():
            if team_id is not None and team_id not in owners:
                row = conn.execute("SELECT owner_id FROM teams WHERE id = ?", (team_id,)).fetchone()
                owners[team_id] = row["owner_id"] if row else None
        team_size = first["team_size"] or 1
        changed = False
        for uid in sorted(latest, key=lambda u: (owners.get(latest[u][0]) != u, str(u))):
            if blocked(uid):
                continue
            team_id, src = latest[uid]
            source = pay_entry(conn, uid, 0, first["id"])
            if team_size <= 1:
                conn.execute("INSERT INTO scrim_participants (round_id, user_id, entry_paid, status, entry_source, via_invite) "
                             "VALUES (?, ?, 1, 'accepted', ?, 0)", (first["id"], uid, source))
            else:
                mates = []
                if team_id is not None:
                    mates = [r["user_id"] for r in conn.execute(
                        "SELECT user_id FROM scrim_participants WHERE round_id = ? AND team_id = ? AND status = 'accepted' "
                        "AND user_id != ?", (src, team_id, uid))]
                mates = [m for m in mates if not blocked(m) and latest.get(m, (None, None))[1] == src][:team_size - 1]
                new_team = create_round_team(conn, first, uid)
                conn.execute("INSERT INTO scrim_participants (round_id, user_id, entry_paid, team_id, status, entry_source, via_invite) "
                             "VALUES (?, ?, 1, ?, 'accepted', ?, 0)", (first["id"], uid, new_team, source))
                for m in mates:
                    conn.execute("INSERT INTO team_members (team_id, user_id) VALUES (?, ?)", (new_team, m))
                    conn.execute("INSERT INTO scrim_participants (round_id, user_id, entry_paid, team_id, status, entry_source, via_invite) "
                                 "VALUES (?, ?, 1, ?, 'accepted', ?, 0)", (first["id"], m, new_team, pay_entry(conn, m, 0, first["id"])))
                    conn.execute("INSERT OR IGNORE INTO series_carry (user_id, tournament_id) VALUES (?, ?)", (m, trow["id"]))
                    registered.add(m)
                    added += 1
                rename_round_team(conn, new_team)
            conn.execute("INSERT OR IGNORE INTO series_carry (user_id, tournament_id) VALUES (?, ?)", (uid, trow["id"]))
            registered.add(uid)
            added += 1
            changed = True
        if changed:
            sync_tournament_entries(conn, trow["id"])
    return added


def _rounds_with_code_to_announce(conn, now):
    """Einzelrunden (kein Turnier), deren Code gerade für die Spieler sichtbar geworden ist,
    die dazu aber noch nicht benachrichtigt wurden (bzw. deren Code sich geändert hat)."""
    out = []
    for r in conn.execute(
            "SELECT * FROM scrim_rounds WHERE tournament_id IS NULL AND status = 'open' AND match_code IS NOT NULL "
            "AND match_code != '' AND COALESCE(code_notified, '') != match_code").fetchall():
        reveal = parse_iso(r["starts_at"]) - MATCH_CODE_REVEAL_BEFORE
        shown_from = max(reveal, parse_iso(r["match_code_set_at"])) if r["match_code_set_at"] else reveal
        if shown_from <= now <= shown_from + MATCH_CODE_SHOW_FOR:
            out.append(r)
    return out


def announce_round_codes(conn, now):
    """Einzelrunde: Sobald der Code sichtbar ist, bekommen alle Angemeldeten (mit vollständigem
    Team) eine Benachrichtigung mit Ton -- wie bei Turnieren. Committet nicht."""
    for r in _rounds_with_code_to_announce(conn, now):
        conn.execute("UPDATE scrim_rounds SET code_notified = ? WHERE id = ?", (r["match_code"], r["id"]))
        skip = incomplete_team_users(conn, r) if (r["team_size"] or 1) > 1 else {}
        name = round_display_name(r)
        for p in conn.execute("SELECT user_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
                              (r["id"],)).fetchall():
            if p["user_id"] in skip:
                continue
            create_notification(conn, p["user_id"], "match_code", f"🔑 {name}: Der Code ist da!",
                                f"Jetzt kopieren – {int(MATCH_CODE_SHOW_FOR.total_seconds() // 60)} Minuten sichtbar.",
                                link=f"round:{r['id']}")


def settle_expired_rounds_if_needed(conn):
    """
    Läuft die Startzeit einer offenen Runde ab, ohne dass die Mindestteilnehmerzahl
    erreicht wurde (oder fehlt nach den automatischen Verschiebungen noch immer der
    Schlüssel), wird der Beginn aufgeschoben -- NIE automatisch storniert. Fehlt
    nur der Match-Schlüssel, wird sie zunächst verschoben (siehe CODE_MISSING_GRACE).
    Kein Cronjob nötig — wird bei jedem authentifizierten Request lazy geprüft:
    erst billig ohne Sperre; gibt es etwas zu tun, unter der Schreibsperre mit
    frischem Stand und Schritt für Schritt (jede Aktion ändert, was als Nächstes
    fällig ist -- z. B. rücken beim Verschieben die Folgespiele mit).
    """
    now = datetime.now(timezone.utc)
    if time.time() - _claim_auto_at[0] >= CLAIM_AUTO_EVERY and conn.execute(
            "SELECT 1 FROM epic_claims WHERE status = 'open' LIMIT 1").fetchone():
        if conn.in_transaction:
            conn.commit()
        with _write_lock:
            try:
                auto_confirm_typo_claims(conn)
                conn.commit()
            except Exception:
                conn.rollback()
                app.logger.exception("auto_confirm_typo_claims")
    if _rounds_with_code_to_announce(conn, now):
        if conn.in_transaction:
            conn.commit()
        with _write_lock:
            announce_round_codes(conn, now)
            conn.commit()
    if time.time() - _series_carry_at[0] >= SERIES_CARRY_EVERY:
        if conn.in_transaction:
            conn.commit()
        with _write_lock:
            try:
                carry_series_registrations(conn)
                conn.commit()
            except Exception:
                conn.rollback()
                app.logger.exception("carry_series_registrations")
    if _rounds_with_teams_to_lock(conn, now):
        if conn.in_transaction:
            conn.commit()
        with _write_lock:
            for first in _rounds_with_teams_to_lock(conn, now):
                lock_round_teams(conn, first)
            conn.commit()
    if _next_expired_round_action(conn, now) is None:
        return
    if conn.in_transaction:
        conn.commit()
    with _write_lock:
        for _ in range(200):
            pending = _next_expired_round_action(conn, now)
            if pending is None:
                break
            action, round_row = pending
            if action == "postpone":
                postpone_round_for_missing_code(conn, round_row)
            elif action == "unhold":
                conn.execute("UPDATE scrim_rounds SET held_reason = NULL, held_at = NULL WHERE id = ?", (round_row["id"],))
            else:
                hold_round(conn, round_row, "few" if action == "hold_few" else "nokey")
            conn.commit()


def cancel_round(conn, round_row, reason=None, notify=True, whole_tournament=False, label=None):
    """Storniert eine offene Runde: erstattet Teilnahmegebühren, sagt den
    Angemeldeten Bescheid, merkt sie sich (für 'Meine Runden') und entfernt sie
    aus der Runde. whole_tournament: die Nachricht nennt das ganze Turnier."""
    round_id = round_row["id"]
    refunded = refund_round_entries(conn, round_id)
    label = cancel_label_for(reason, label)
    if notify:
        name = round_display_name(round_row, with_game=not whole_tournament)
        for p in conn.execute("SELECT user_id FROM scrim_participants WHERE round_id = ?", (round_id,)).fetchall():
            parts = [reason] if reason else []
            if p["user_id"] in refunded:
                parts.append("Deine Teilnahmegebühr wurde dir zurückerstattet.")
            # Stehendes Pop-up: Überschrift mit Stichwort, darunter der ganze Grund.
            title = f"{name} abgesagt – {label}" if label else f"{name} wurde abgesagt"
            create_notification(conn, p["user_id"], "round_cancelled", title, " ".join(parts) or None,
                                link=f"round:{round_id}")
    conn.execute(
        "INSERT OR IGNORE INTO cancelled_entries (round_id, user_id, team_id, via_invite, status) "
        "SELECT round_id, user_id, team_id, via_invite, status FROM scrim_participants WHERE round_id = ?", (round_id,))
    conn.execute("DELETE FROM scrim_participants WHERE round_id = ?", (round_id,))
    conn.execute(
        "UPDATE scrim_rounds SET status = 'cancelled', cancelled_at = ?, cancel_reason = ?, cancel_label = ? WHERE id = ?",
        (now_iso(), reason, label, round_id),
    )


PAST_START_ERROR = ("Die neue Startzeit liegt in der Vergangenheit ({when}). Bitte Datum und vor allem das "
                    "JAHR prüfen – sonst wird die Runde sofort storniert.")


def past_start_error(start):
    """Fehlertext, wenn eine neue Startzeit nicht in der Zukunft liegt, sonst None."""
    if start > datetime.now(timezone.utc):
        return None
    return PAST_START_ERROR.format(when=start.strftime("%d.%m.%Y %H:%M") + " UTC")


def shifted_closes(old_closes, old_start, new_start, sent_closes, closes_sent):
    """Anmeldeschluss beim Verschieben: Wurde er nicht selbst geändert, wandert er um
    genau dieselbe Zeit mit wie der Start (eine Stunde vorher bleibt eine Stunde vorher)."""
    if closes_sent and sent_closes != old_closes:
        return sent_closes
    if not old_closes:
        return old_closes
    return (parse_iso(old_closes) + (new_start - old_start)).strftime("%Y-%m-%d %H:%M:%S")


def reset_after_reschedule(conn, round_id):
    """Neu angesetzte Runde: automatische Verschiebungen zählen von vorn, und die
    Erinnerungen (30/15/5 Min.) kommen vor dem neuen Start wieder."""
    conn.execute("UPDATE scrim_rounds SET postponed_count = 0, held_reason = NULL, held_at = NULL WHERE id = ?", (round_id,))
    conn.execute("DELETE FROM round_reminders_sent WHERE round_id = ?", (round_id,))


# Liegen zwischen zwei aufeinanderfolgenden Spielen mehr als so viele Stunden, beginnt
# ein neuer Spieltag (z. B. Finale 19.12. Spiel 1-3, 20.12. Spiel 4-6).
PLAY_DAY_GAP = timedelta(hours=6)


def play_day_blocks(games):
    """{spiel_id: Blocknummer} -- Spiele eines Turniers, gruppiert nach Spieltag."""
    out, block, prev = {}, 0, None
    for g in sorted(games, key=lambda g: g["game_no"] or 1):
        start = parse_iso(g["starts_at"])
        if prev is not None and start - prev > PLAY_DAY_GAP:
            block += 1
        out[g["id"]] = block
        prev = start
    return out


def tournament_schedule(games, new_start, interval):
    """{spiel_id: neue Startzeit}: Spiel 1 beginnt bei new_start, die übrigen im Abstand
    `interval` -- je Spieltag als eigener Block. Ein Finale über zwei Tage (19.12.
    Spiel 1-3, 20.12. Spiel 4-6) bleibt so auf zwei Tage verteilt; der zweite Tag
    behält seinen Abstand zu Spiel 1."""
    games = sorted(games, key=lambda g: g["game_no"] or 1)
    if not games:
        return {}
    g1_old = parse_iso(games[0]["starts_at"])
    blocks = play_day_blocks(games)
    out, day_first, pos = {}, {}, {}
    for g in games:
        d = blocks[g["id"]]
        if d not in day_first:
            day_first[d] = parse_iso(g["starts_at"])
            pos[d] = 0
        else:
            pos[d] += 1
        out[g["id"]] = new_start + (day_first[d] - g1_old) + timedelta(minutes=interval * pos[d])
    return out


def postpone_round_for_missing_code(conn, round_row):
    """Verschiebt eine Runde ohne Schlüssel um AUTO_POSTPONE; bei einem Turnier
    rücken alle späteren offenen Spiele mit. Angemeldete bekommen Bescheid."""
    shift = AUTO_POSTPONE
    affected = [round_row]
    if round_row["tournament_id"]:
        # nur die Spiele desselben Spieltags rücken mit (ein Finale-Tag 2 bleibt, wo er ist)
        all_games = tournament_games(conn, round_row["tournament_id"])
        blocks = play_day_blocks(all_games)
        affected = [g for g in all_games
                    if g["status"] == "open" and (g["game_no"] or 1) >= (round_row["game_no"] or 1)
                    and blocks[g["id"]] == blocks[round_row["id"]]]
    for g in affected:
        conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?",
                     ((parse_iso(g["starts_at"]) + shift).strftime("%Y-%m-%d %H:%M:%S"), g["id"]))
    conn.execute("UPDATE scrim_rounds SET postponed_count = postponed_count + 1 WHERE id = ?", (round_row["id"],))
    # Vor dem neuen Start wieder erinnern (15 und 5 Minuten vorher; die
    # 30-Minuten-Stufe entspricht dieser Verschiebe-Nachricht).
    for g in affected:
        conn.execute("DELETE FROM round_reminders_sent WHERE round_id = ? AND minutes < ?",
                     (g["id"], max(ROUND_REMINDER_MINUTES)))
        conn.execute(
            "INSERT OR IGNORE INTO round_reminders_sent (round_id, user_id, minutes) "
            "SELECT round_id, user_id, ? FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
            (max(ROUND_REMINDER_MINUTES), g["id"]))
    if round_row["tournament_id"]:
        return      # Turniere: keine Uhrzeiten mehr -- die Karte erscheint einfach, sobald der Code da ist
    name = round_display_name(round_row)
    for p in conn.execute("SELECT user_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
                          (round_row["id"],)).fetchall():
        later_game = bool(round_row["tournament_id"]) and (round_row["game_no"] or 1) > 1
        create_notification(conn, p["user_id"], "match_postponed", f"{name}: kleine Verzögerung" if later_game else f"{name} verschoben",
                            ("Das Spiel davor dauert länger – der Code kommt spätestens in 30 Min."
                             if later_game else
                             "Der Code ist noch nicht da – Start bis zu 30 Min. später."), link=f"round:{round_row['id']}")


def refund_round_entries(conn, round_id, user_ids=None):
    """Erstattet alle für eine Runde bezahlten Teilnahmegebühren (netto pro
    Person: bezahlt minus bereits erstattete Plätze, z. B. eine abgelehnte
    Team-Anfrage, die der Owner mitbezahlt hatte -- sonst doppelt erstattet).
    Liefert die Nutzer-IDs, die etwas zurückbekommen haben. Committet nicht."""
    payments = conn.execute(
        "SELECT user_id, credit_type, SUM(amount) AS net FROM credit_transactions "
        "WHERE reason IN ('match_entry', 'match_entry_team', 'match_entry_refund') AND meta = ? "
        "GROUP BY user_id, credit_type",
        (str(round_id),),
    ).fetchall()
    if user_ids is not None:
        # Nur bestimmte Spieler (z. B. ein zurückgezogenes Team) -- als Erstattung
        # gebucht, damit eine spätere Stornierung der Runde nichts doppelt erstattet.
        payments = [p for p in payments if p["user_id"] in set(user_ids)]
    plan_payers = {r["user_id"] for r in conn.execute(
        "SELECT user_id FROM scrim_participants WHERE round_id = ? AND entry_source = 'plan'", (round_id,)
    ).fetchall()}
    refunded = set()
    for p in payments:
        refund = -(p["net"] or 0)
        if refund <= 0:
            continue
        refunded.add(p["user_id"])
        reason = "match_entry_refund" if user_ids is not None else "match_cancelled_refund"
        if p["credit_type"] == "welcome":
            add_welcome_credits(conn, p["user_id"], refund, reason, str(round_id))
        elif p["credit_type"] == "free":
            add_free_credits(conn, p["user_id"], refund, reason, str(round_id))
        else:
            add_credits(conn, p["user_id"], refund, reason, str(round_id))
            if p["user_id"] in plan_payers:
                conn.execute("UPDATE users SET plan_credits = MIN(plan_credits + ?, credits) WHERE id = ?",
                             (refund, p["user_id"]))
    return refunded


def _mark_round_finished_if_winner_known(conn, round_id):
    """Setzt scrim_rounds.finished_at (einmalig), sobald für diese Runde
    irgendein Teilnehmer nachweislich Platz 1 erreicht hat (eigene
    Client-Meldung ODER Replay-Auswertung) -- ein Fortnite-BR-Match ist per
    Definition erst vorbei, wenn jemand gewinnt, das ist also das
    zuverlässigste automatische "Runde zu Ende"-Signal. Löst darüber den
    Auto-Abschluss-Countdown aus (siehe settle_finished_rounds_if_needed).
    Muss vor dem conn.commit() der aufrufenden Funktion laufen, committet
    selbst nicht."""
    round_row = conn.execute(
        "SELECT finished_at, team_size, replay_complete FROM scrim_rounds WHERE id = ? AND status = 'open'", (round_id,)
    ).fetchone()
    if not round_row or round_row["finished_at"]:
        return
    if round_row["replay_complete"]:
        # Ein Replay deckt das ganze Match ab -> vorbei, auch wenn der Sieger
        # gar nicht angemeldet war (sonst bliebe die Runde ewig offen).
        conn.execute("UPDATE scrim_rounds SET finished_at = ? WHERE id = ?", (now_iso(), round_id))
        return
    winner = conn.execute(
        "SELECT 1 FROM scrim_participants WHERE round_id = ? AND status = 'accepted' "
        "AND (placement = 1 OR replay_placement = 1) LIMIT 1",
        (round_id,),
    ).fetchone()
    has_replay = conn.execute(
        "SELECT 1 FROM round_eliminations WHERE round_id = ? LIMIT 1", (round_id,)).fetchone() is not None
    if not winner and not has_replay:
        # Nur für Runden GANZ OHNE Replay (reine Client-Meldungen): Liegt ein Replay
        # vor, zählt allein, wer darin nachweisbar ist -- ein angemeldeter Spieler,
        # der gar nicht mitgespielt hat, darf nicht per Ausschlussverfahren zum
        # Sieger werden, nur weil ein nicht Angemeldeter gewonnen hat.
        # Kein direkt gemeldeter Sieger -- aber eine Replay-Datei deckt aus
        # Sicht des Gewinners/der Gewinner-Teams NIE eine eigene Eliminierung
        # auf (die gibt es ja per Definition nicht), weshalb apply_replay_placements
        # dessen/deren Platzierung nie direkt setzen kann, wenn der Gewinner
        # nicht selbst der Uploader war. Steht aber für ALLE ANDEREN
        # Teilnehmer/Teams schon eine Platzierung fest (egal ob per Client
        # oder Replay), dann ist die verbleibende Lücke zwangsläufig Platz 1 --
        # dieselbe "genau eine Lücke"-Logik wie infer_missing_placement, hier
        # nur mit Replay-Platzierungen als zusätzlich bekannte Werte.
        participant_rows = conn.execute(
            "SELECT user_id, team_id, status, COALESCE(placement, replay_placement) AS placement "
            "FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
            (round_id,),
        ).fetchall()
        inferred = infer_missing_placement(participant_rows, round_row["team_size"])
        winner_user_ids = [uid for uid, placement in inferred.items() if placement == 1]
        for uid in winner_user_ids:
            conn.execute(
                "UPDATE scrim_participants SET replay_placement = 1 "
                "WHERE round_id = ? AND user_id = ? AND placement IS NULL AND replay_placement IS NULL",
                (round_id, uid),
            )
        winner = bool(winner_user_ids)
    if winner:
        conn.execute("UPDATE scrim_rounds SET finished_at = ? WHERE id = ?", (now_iso(), round_id))


def resolve_round_placements(conn, round_row):
    """Liefert (participants, resolve) für eine Runde: participants sind die
    rohen Teilnehmer-Zeilen (inkl. users/teams-Join), resolve(p) liefert je
    Teilnehmer (placement, source) nach Priorität eigene Meldung (Client) >
    Replay-Auswertung > rein rechnerische Lücken-Herleitung. Gemeinsam
    verwendet von der Admin-Detailansicht und dem automatischen
    Rundenabschluss, damit beide exakt dieselben Platzierungen sehen."""
    participants = conn.execute(
        """
        SELECT scrim_participants.*, users.username AS username, users.banned AS banned,
               teams.name AS team_name
        FROM scrim_participants
        JOIN users ON users.id = scrim_participants.user_id
        LEFT JOIN teams ON teams.id = scrim_participants.team_id
        WHERE round_id = ?
        ORDER BY teams.name ASC, users.username ASC
        """,
        (round_row["id"],),
    ).fetchall()

    inferred = {}
    if round_row["status"] == "open":
        inferred = infer_missing_placement(participants, round_row["team_size"])

    # Duo/Trio und Reload: die Platzierung aus dem Replay geht der Client-Meldung vor
    # (der Client zählt dort Spieler statt Teams bzw. kennt keine Respawns).
    team_round = round_row["team_size"] > 1 or is_reload(round_row)

    def resolve(p):
        # Priorität, wenn mehrere Quellen vorliegen: Client-Meldung (kann nur
        # gesetzt sein, solange die Runde offen ist) > Replay-Auswertung >
        # rein rechnerische Lücken-Herleitung. Ausnahme Duo/Trio: dort liest
        # der Client "X übrig" (zählt SPIELER, nicht Teams), das Replay liefert
        # dagegen die echte Team-Platzierung -- deshalb hat es dort Vorrang.
        if team_round and p["replay_placement"] is not None:
            return p["replay_placement"], "replay"
        if p["placement"] is not None:
            return p["placement"], "client"
        if p["replay_placement"] is not None:
            return p["replay_placement"], "replay"
        if p["user_id"] in inferred:
            return inferred[p["user_id"]], "inferred"
        return None, None

    # Abgeschlossene Runden: die gespeicherte Platzierung ist final (auch nach
    # einer Admin-Korrektur) -- nichts neu berechnen.
    if round_row["status"] != "open":
        return participants, resolve

    # Duo/Trio nicht in der angemeldeten Besetzung gespielt (allein oder mit jemand anderem):
    # das Team zählt nicht -- egal, woher eine Platzierung käme (Client, eigenes Replay).
    wrong_lineup, incomplete = set(), {}
    if (round_row["team_size"] or 1) > 1:
        wrong_lineup = split_lineup_teams(conn, round_row) | lineup_excluded_teams(conn, round_row)
        # Ohne vollständiges Team gibt es keinen Code und keine Wertung -- auch nicht über ein
        # eigenes Replay (z. B. jemand spielt allein mit einem weitergegebenen Code).
        incomplete = incomplete_team_users(conn, first_game(conn, round_row))

    def guarded(fn):
        # Spieler-ID passt nicht zum verknüpften Epic-Konto: keine Platzierung.
        def check(p):
            if "dq_reason" in p.keys() and p["dq_reason"]:
                return None, "disqualified"
            if p["epic_mismatch"]:
                return None, "epic_mismatch"
            if p["user_id"] in incomplete:
                return None, "team_incomplete"
            if wrong_lineup and p["team_id"] in wrong_lineup:
                return None, "mate_missing"
            return fn(p)
        return check

    # Runde mit ausgewertetem Replay (Solo, Duo, Trio): das Replay ist maßgeblich. Gewertet
    # wird nur, wer mit seinem verknüpften Epic-Konto nachweislich in der Lobby
    # war; die Reihenfolge kommt aus der Eliminierungs-Reihenfolge EINES Replays
    # (nicht aus den Selbstmeldungen der Clients, die um ein paar Plätze daneben
    # liegen können). Nicht angemeldete Spieler fallen dadurch heraus, alle
    # Angemeldeten rücken lückenlos auf. Wer angemeldet ist, aber gar nicht in
    # der Lobby war (oder zeitgleich ein anderes Match gespielt hat), bekommt
    # keine Platzierung -- egal, was sein Client gemeldet hat.
    ranks = replay_ranking(conn, round_row, participants)
    if ranks is None:
        return participants, guarded(resolve)

    def resolve_from_replay(p):
        rank = ranks.get(p["user_id"])
        return (rank, "replay") if rank else (None, None)

    return participants, guarded(resolve_from_replay)


# Ein Kill so lange NACH der eigenen (scheinbar letzten) Eliminierung beweist, dass
# der Spieler wiederbelebt wurde und noch lebt (Team-Modi). Der Abstand schließt
# "Kills aus dem Grab" (Granate, Falle kurz nach dem eigenen Tod) aus.
REBOOT_KILL_MARGIN_MS = 20_000


def replay_ranking(conn, round_row, participants):
    """Wie _replay_ranking_registered -- bei Gratisrunden (kein Turnier) mit Replay bis zum
    Matchende aber mit dem ECHTEN Platz im Spiel statt des Rangs unter den Angemeldeten:
    Plätze von Nicht-Angemeldeten oder nicht Zugeordneten bleiben frei (im Leaderboard "❔")."""
    ranks = _replay_ranking_registered(conn, round_row, participants)
    if not ranks or not uses_ingame_places(conn, round_row):
        return ranks
    return ingame_places(conn, round_row, ranks) or ranks


def uses_ingame_places(conn, round_row):
    """Echter Platz im Spiel statt Rang unter den Angemeldeten: überall außer in Qualifiern --
    dort rücken Angemeldete nach, damit sich in jedem Spiel wirklich jemand qualifiziert."""
    if not round_row["tournament_id"]:
        return True
    trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (round_row["tournament_id"],)).fetchone()
    return trow is not None and tournament_format(trow) != "qualifier"


def ingame_place_by_epic(conn, round_row):
    """{epic_id: echter Platz im Spiel} aus dem Replay (Solo: Eliminierungs-Reihenfolge bei
    vollständigem Replay, Team/Reload: Lobby-Liste mit Plätzen), sonst {}."""
    rid = round_row["id"]
    if (round_row["team_size"] or 1) > 1 or is_reload(round_row):
        if conn.execute("SELECT 1 FROM round_lobby_players WHERE round_id = ? AND source = 'replay' AND place IS NULL "
                        "LIMIT 1", (rid,)).fetchone():
            return {}
        return lobby_places(conn, rid)
    if not round_row["replay_complete"]:
        return {}
    last = {}
    for i, r in enumerate(conn.execute("SELECT eliminated_epic_id, eliminator_epic_id, time_ms FROM round_eliminations "
                                       "WHERE round_id = ? ORDER BY id", (rid,)).fetchall()):
        e, t = (r["eliminated_epic_id"] or "").lower(), (r["time_ms"] if r["time_ms"] is not None else i)
        if e and (e not in last or t > last[e]):
            last[e] = t
    if not last:
        return {}
    total = max(round_row["replay_total_players"] or 0, len(last) + 1)
    out = {e: total - i for i, e in enumerate(sorted(last, key=lambda e: last[e]))}
    killers = {(r["eliminator_epic_id"] or "").lower() for r in conn.execute(
        "SELECT eliminator_epic_id FROM round_eliminations WHERE round_id = ? AND eliminator_epic_id IS NOT NULL",
        (rid,)).fetchall()} - set(last)
    if len(killers) == 1:
        out[killers.pop()] = 1
    return out


def excluded_places(conn, round_row):
    """Abgeschlossene Runde mit echten Plätzen: Plätze von Angemeldeten, die im Spiel waren,
    aber aussortiert wurden (falscher Mate, falsches Epic-Konto, Team unvollständig ...) --
    im Leaderboard als "❌ aussortiert" statt "❔ offen"."""
    if round_row["status"] != "completed" or not uses_ingame_places(conn, round_row):
        return []
    places = ingame_place_by_epic(conn, round_row)
    if not places:
        return []
    out = set()
    for r in conn.execute(
            "SELECT ec.epic_account_id FROM scrim_participants sp JOIN epic_connections ec ON ec.user_id = sp.user_id "
            "WHERE sp.round_id = ? AND sp.status = 'accepted' AND sp.placement IS NULL AND ec.epic_account_id IS NOT NULL "
            "AND sp.dq_reason IS NULL",
            (round_row["id"],)).fetchall():
        pl = places.get((r["epic_account_id"] or "").lower())
        if pl:
            out.add(pl)
    taken = {r["placement"] for r in conn.execute(
        "SELECT placement FROM scrim_participants WHERE round_id = ? AND placement IS NOT NULL", (round_row["id"],))}
    return sorted(out - taken)


def dq_places(conn, round_row):
    """Öffentlich disqualifizierte Teams (z. B. verbotenes Item): [{place, reason}] mit dem Platz,
    den sie im Spiel erreicht hätten -- im Leaderboard "❌ Runde ungültig: Grund"."""
    if round_row["status"] != "completed" or not uses_ingame_places(conn, round_row):
        return []
    places = ingame_place_by_epic(conn, round_row)
    if not places:
        return []
    out = {}
    for r in conn.execute(
            "SELECT sp.dq_reason, ec.epic_account_id FROM scrim_participants sp JOIN epic_connections ec ON ec.user_id = sp.user_id "
            "WHERE sp.round_id = ? AND sp.dq_reason IS NOT NULL AND sp.dq_public = 1", (round_row["id"],)).fetchall():
        pl = places.get((r["epic_account_id"] or "").lower())
        if pl:
            out[pl] = r["dq_reason"]
    return [{"place": k, "reason": v} for k, v in sorted(out.items())]


def ingame_places(conn, round_row, ranks):
    """{user_id: echter Platz im Spiel} für die schon gerankten Spieler, oder None, wenn das
    Replay das Matchende nicht abdeckt bzw. keine Plätze daraus folgen."""
    rid = round_row["id"]
    epic = {r["user_id"]: (r["epic_account_id"] or "").lower() for r in conn.execute(
        "SELECT ec.user_id, ec.epic_account_id FROM epic_connections ec JOIN scrim_participants sp "
        "ON sp.user_id = ec.user_id WHERE sp.round_id = ? AND ec.epic_account_id IS NOT NULL", (rid,)).fetchall()}
    if (round_row["team_size"] or 1) > 1 or is_reload(round_row):
        places = lobby_places(conn, rid)
        unplaced = conn.execute("SELECT 1 FROM round_lobby_players WHERE round_id = ? AND source = 'replay' "
                                "AND place IS NULL LIMIT 1", (rid,)).fetchone()
        if not places or unplaced:
            return None
        out = {uid: places.get(epic.get(uid)) or rank for uid, rank in ranks.items()}
        return out
    if not round_row["replay_complete"]:
        return None
    rows = conn.execute("SELECT eliminated_epic_id, time_ms FROM round_eliminations WHERE round_id = ? ORDER BY id",
                        (rid,)).fetchall()
    last = {}
    for i, r in enumerate(rows):
        e, t = (r["eliminated_epic_id"] or "").lower(), (r["time_ms"] if r["time_ms"] is not None else i)
        if e and (e not in last or t > last[e]):
            last[e] = t
    if not last:
        return None
    total = max(round_row["replay_total_players"] or 0, len(last) + 1)
    order = sorted(last, key=lambda e: last[e])                    # zuerst ausgeschieden = letzter Platz
    place_of = {e: total - i for i, e in enumerate(order)}
    out = {}
    for uid, rank in ranks.items():
        e = epic.get(uid)
        out[uid] = place_of[e] if e in place_of else (1 if rank == 1 else rank)
    return out


def _replay_ranking_registered(conn, round_row, participants):
    """{user_id: Rang} für eine offene Runde anhand der gespeicherten
    Replay-Eliminierungen, oder None, wenn daraus (noch) keine Rangfolge folgt.

    Ränge zählen nur die Angemeldeten: nicht angemeldete Spieler und Teams fallen
    heraus, die Angemeldeten rücken auf. Wichtigster Grundsatz dabei: NIE zu gut
    einstufen. Deckt das Replay das Matchende nicht ab, ist unbekannt, wer von
    den noch Lebenden angemeldet ist -- dann wird so gerechnet, als lägen sie
    alle vor einem (schlimmstenfalls ein zu schlechter Rang, den ein späteres,
    längeres Replay korrigiert; niemals zu viel Preisgeld).

    Solo: Reihenfolge des Ausscheidens. Duo/Trio: ein Team ist raus, wenn sein
    letztes Mitglied ausscheidet (späteste letzte Eliminierung der Mitglieder);
    wegen Wiederbelebungen steht das erst fest, wenn das Replay das Matchende
    zeigt -- vorher gibt es für Teams keine Rangfolge aus fremden Replays."""
    rows = conn.execute(
        "SELECT eliminated_epic_id, eliminator_epic_id, time_ms FROM round_eliminations WHERE round_id = ? ORDER BY id ASC",
        (round_row["id"],),
    ).fetchall()
    if not rows:
        return None
    last_elim, kill_times = {}, {}
    final_time, final_killer = None, None
    for i, r in enumerate(rows):
        t = r["time_ms"] if r["time_ms"] is not None else i
        e = (r["eliminated_epic_id"] or "").lower()
        killer = (r["eliminator_epic_id"] or "").lower() or None
        if e not in last_elim or t > last_elim[e]:
            last_elim[e] = t
        if killer:
            kill_times.setdefault(killer, []).append(t)
        if final_time is None or t >= final_time:
            # Selbst-Eliminierung (Sturm, Fall, eigene Granate) zum Schluss: der Ausgeschiedene ist
            # NICHT der Sieger -- dann entscheidet die Lobby-Liste (wer nie ausschied).
            final_time, final_killer = t, (killer if killer and killer != e else None)
    total = round_row["replay_total_players"]
    team_size = round_row["team_size"] or 1
    reload = is_reload(round_row)
    complete = bool(round_row["replay_complete"]) or bool(
        team_size <= 1 and not reload and total and len(last_elim) >= total - 1)
    epic = {r["user_id"]: r["epic_account_id"].lower() for r in conn.execute(
        "SELECT ec.user_id, ec.epic_account_id FROM epic_connections ec "
        "JOIN scrim_participants sp ON sp.user_id = ec.user_id WHERE sp.round_id = ?",
        (round_row["id"],),
    ).fetchall()}
    accepted = [p for p in participants if p["status"] == "accepted" and not p["epic_mismatch"]]
    claim_entities(conn, round_row, accepted, epic)
    if not complete and team_size > 1 and team_match_over(round_row, accepted, epic, rows, total):
        complete = True
    # Wer laut Lobby-Liste im Match war (auch ohne Kill und ohne je auszuscheiden) --
    # damit wird ein Sieger erkannt, dessen letzter Gegner am Sturm oder Fallschaden starb.
    present = {(r["epic_id"] or "").lower() for r in conn.execute(
        "SELECT epic_id FROM round_lobby_players WHERE round_id = ?", (round_row["id"],)).fetchall()}
    if team_size > 1:
        if not complete:
            # Noch kein Replay bis zum Matchende: wer schon raus ist, steht mit seinem Platz aus dem
            # Spielzustand (z. B. 40, 50) im Leaderboard -- spätere Replays füllen die übrigen Plätze.
            # Endgültig (Angemeldete rücken auf) wird erst mit einem vollständigen Replay gerechnet.
            return _team_partial_place_ranks(conn, round_row, accepted, epic)
        counts, unverifiable = lineup_context(conn, round_row["id"])
        excluded = teams_without_registered_lineup(round_row, accepted, epic, last_elim, kill_times, total, present,
                                                   counts, unverifiable, lobby_places(conn, round_row["id"]))
        excluded |= split_lineup_teams(conn, round_row) | name_only_members_absent(conn, round_row, epic)
        if excluded:
            accepted = [p for p in accepted if p["team_id"] not in excluded]
        places = {(r["epic_id"] or "").lower(): r["place"] for r in conn.execute(
            "SELECT epic_id, place FROM round_lobby_players WHERE round_id = ? AND place IS NOT NULL",
            (round_row["id"],)).fetchall()}
        # nur, wenn die Liste des Replays vollständig ist (jeder Spieler mit Platz, also bis zum Matchende)
        unplaced = conn.execute("SELECT 1 FROM round_lobby_players WHERE round_id = ? AND source = 'replay' "
                                "AND place IS NULL LIMIT 1", (round_row["id"],)).fetchone()
        if places and not unplaced:
            return _team_place_ranks(accepted, epic, places, last_elim)
        return _team_replay_ranks(accepted, epic, last_elim, kill_times, final_killer, present)
    if reload:
        # Ohne Matchende keine Rangfolge (jedes Ausscheiden könnte ein Respawn sein);
        # bis dahin zählen die eigenen Platzierungen aus den Replays der Spieler.
        if not complete:
            return None
        return _solo_reload_ranks(accepted, epic, last_elim, kill_times, final_killer)
    return _solo_replay_ranks(accepted, epic, last_elim, kill_times, total, complete, present)


def lobby_places(conn, round_id):
    """{epic_id: Platz} aus der Lobby-Liste des Replays -- Mitspieler im selben Ingame-Team
    haben denselben Platz."""
    return {(r["epic_id"] or "").lower(): r["place"] for r in conn.execute(
        "SELECT epic_id, place FROM round_lobby_players WHERE round_id = ? AND source = 'replay' AND place IS NOT NULL",
        (round_id,))}


def played_with_stranger(member_epics, lobby_place):
    """Hatten die anwesenden Mitglieder eines Teams laut Lobby-Liste einen Mitspieler, der
    NICHT zu ihrem angemeldeten Team gehört? Allein gespielt (Mate kam nicht rein) ist erlaubt --
    nur mit jemand anderem zu spielen nicht. Ohne Lobby-Liste: nicht feststellbar -> nein."""
    if not lobby_place:
        return False
    mine = {e for e in member_epics if e}
    places = {lobby_place[e] for e in mine if e in lobby_place}
    return any(pl in places and e not in mine for e, pl in lobby_place.items())


def teams_without_registered_lineup(round_row, accepted, epic, last_elim, kill_times, total, present=frozenset(),
                                    team_counts=None, unverifiable=frozenset(), lobby_place=None):
    """Duo/Trio, nur bei einem Replay bis zum Matchende: Teams, die NICHT mit ihrer
    angemeldeten Besetzung gespielt haben -> werden nicht gewertet (die anderen rücken auf).
    In einer vollständigen Aufzeichnung scheidet jeder aus, der nicht im Siegerteam ist.
    Ein angemeldetes Mitglied, das darin nie vorkommt (weder ausgeschieden noch mit Kill,
    nicht per Lobby-Liste oder SP-Client in dieser Lobby), war also nicht dabei -- der
    andere hat allein oder mit jemand anderem gespielt. Beim Team, das am Ende noch lebt,
    gilt das nur, wenn für das fehlende Mitglied kein Platz unter den Überlebenden bleibt.
    Teams ohne vollständige Anmeldung, die trotzdem in der Lobby waren, zählen auch nicht.
    Fehlt ein Mitglied, zählt das Team trotzdem, wenn der Rest allein gespielt hat (der Mate kam
    nicht rein) -- ausgeschlossen wird es nur, wenn laut Lobby-Liste (lobby_place) jemand
    anderes mit im Team war.
    team_counts: {team_id: angemeldete Mitglieder} inkl. solcher ohne prüfbares Epic-Konto;
    unverifiable: Teams mit einem Mitglied, dessen Epic-Konto (noch) nicht feststeht --
    nur Name eingetragen, falsche ID --, werden nie wegen "nicht dabei" ausgeschlossen."""
    team_size = round_row["team_size"] or 1
    if team_size <= 1:
        return set()
    team_counts = team_counts or {}
    sid = round_row["replay_session_id"] if "replay_session_id" in round_row.keys() else None
    revived = {e for e, t in last_elim.items()
               if any(k > t + REBOOT_KILL_MARGIN_MS for k in kill_times.get(e, []))}
    alive_total = (total - len(last_elim) + len(revived)) if total else None
    groups = {}
    for p in accepted:
        if p["team_id"] is None or str(p["user_id"]).startswith("claim:"):
            continue
        groups.setdefault(p["team_id"], []).append(p)

    def seen(p):
        e = epic.get(p["user_id"])
        client = sid and "client_session_id" in p.keys() and p["client_session_id"] == sid
        return bool(client or (e and (e in last_elim or e in kill_times or e in present)))

    def alive(p):
        e = epic.get(p["user_id"])
        return bool(e and (e not in last_elim or e in revived))

    out = set()
    for tid, members in groups.items():
        there = [m for m in members if seen(m)]
        if not there:
            continue                      # Team gar nicht in dieser Lobby
        if team_counts.get(tid, len(members)) < team_size:
            out.add(tid)                  # ohne vollständige Anmeldung gespielt
            continue
        if tid in unverifiable or any(not EPIC_ID_RE.match(epic.get(m["user_id"]) or "") for m in members):
            continue                      # ein Konto steht nicht fest -> nicht beurteilbar
        if len(there) == len(members):
            continue                      # alle Angemeldeten waren dabei
        if not played_with_stranger([epic.get(m["user_id"]) for m in members], lobby_place):
            continue                      # allein gespielt (Mate kam nicht rein) -> zählt
        alive_there = [m for m in there if alive(m)]
        if not alive_there:
            out.add(tid)                  # Team ist raus, ein Mitglied kam nie vor
        elif alive_total is not None and alive_total <= len(alive_there):
            out.add(tid)                  # Überlebende sind schon alle belegt -> Mate fehlte
    return out


def lineup_context(conn, round_id):
    """(team_counts, unverifiable_teams) aus allen bestätigten Teilnehmern einer Runde."""
    counts, unverifiable = {}, set()
    for r in conn.execute(
            "SELECT sp.team_id, sp.epic_mismatch, ec.epic_account_id FROM scrim_participants sp "
            "LEFT JOIN epic_connections ec ON ec.user_id = sp.user_id "
            "WHERE sp.round_id = ? AND sp.status = 'accepted' AND sp.team_id IS NOT NULL", (round_id,)).fetchall():
        counts[r["team_id"]] = counts.get(r["team_id"], 0) + 1
        if r["epic_mismatch"] or not EPIC_ID_RE.match((r["epic_account_id"] or "").lower()):
            unverifiable.add(r["team_id"])
    return counts, unverifiable


def split_lineup_teams(conn, round_row):
    """Duo/Trio: Teams, deren Mitglieder laut SP-Client in VERSCHIEDENEN Matches waren --
    einer in der gewerteten Lobby, ein anderer (mit eigenem Client) in einem anderen Match
    im selben Zeitraum. Dann hat der eine nicht mit seinem angemeldeten Mate gespielt
    (z. B. mit einem nicht angemeldeten Freund). Greift auch ohne vollständiges Replay."""
    if (round_row["team_size"] or 1) <= 1:
        return set()
    _games, sessions, _need, windows = _event_session_data(conn, round_row)
    if round_row["id"] not in windows or not sessions:
        return set()
    chosen = resolve_event_sessions(conn, round_row).get(round_row["id"])
    if not chosen:
        return set()
    lo, hi = windows[round_row["id"]]
    seen = {}
    for sid, sess in sessions.items():
        if sid == chosen or lo <= sess["start"] < hi:
            for u in sess["users"]:
                seen.setdefault(u, set()).add(sid)
    teams = {}
    for r in conn.execute("SELECT user_id, team_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted' "
                          "AND team_id IS NOT NULL", (round_row["id"],)).fetchall():
        teams.setdefault(r["team_id"], []).append(r["user_id"])
    lp = lobby_places(conn, round_row["id"])
    epic = {r["user_id"]: (r["epic_account_id"] or "").lower() for r in conn.execute(
        "SELECT ec.user_id, ec.epic_account_id FROM epic_connections ec "
        "JOIN scrim_participants sp ON sp.user_id = ec.user_id WHERE sp.round_id = ?", (round_row["id"],))}
    out = set()
    for tid, users in teams.items():
        in_main = [u for u in users if chosen in seen.get(u, ())]
        elsewhere = [u for u in users if seen.get(u) and chosen not in seen[u]]
        # Der Mate war in einem anderen Match (z. B. nicht reingekommen): zählt, solange der
        # andere allein gespielt hat -- nur mit einem Fremden im Team nicht.
        if in_main and elsewhere and played_with_stranger([epic.get(u) for u in users], lp):
            out.add(tid)
    return out


def lineup_excluded_teams(conn, round_row):
    """teams_without_registered_lineup für die gespeicherte Aufzeichnung einer Runde
    (leer, solange kein Replay das Matchende zeigt)."""
    if (round_row["team_size"] or 1) <= 1 or is_reload(round_row):
        return set()
    rows = conn.execute(
        "SELECT eliminated_epic_id, eliminator_epic_id, time_ms FROM round_eliminations WHERE round_id = ? ORDER BY id ASC",
        (round_row["id"],)).fetchall()
    if not rows:
        return set()
    epic = {r["user_id"]: r["epic_account_id"].lower() for r in conn.execute(
        "SELECT ec.user_id, ec.epic_account_id FROM epic_connections ec "
        "JOIN scrim_participants sp ON sp.user_id = ec.user_id WHERE sp.round_id = ?", (round_row["id"],))}
    accepted = list(conn.execute(
        "SELECT * FROM scrim_participants WHERE round_id = ? AND status = 'accepted' AND epic_mismatch = 0",
        (round_row["id"],)).fetchall())
    claim_entities(conn, round_row, accepted, epic)
    complete = bool(round_row["replay_complete"]) or team_match_over(
        round_row, accepted, epic, rows, round_row["replay_total_players"])
    if not complete:
        return set()
    last_elim, kill_times = {}, {}
    for i, r in enumerate(rows):
        t = r["time_ms"] if r["time_ms"] is not None else i
        e = (r["eliminated_epic_id"] or "").lower()
        k = (r["eliminator_epic_id"] or "").lower() or None
        if e not in last_elim or t > last_elim[e]:
            last_elim[e] = t
        if k:
            kill_times.setdefault(k, []).append(t)
    present = {(r["epic_id"] or "").lower() for r in conn.execute(
        "SELECT epic_id FROM round_lobby_players WHERE round_id = ?", (round_row["id"],)).fetchall()}
    counts, unverifiable = lineup_context(conn, round_row["id"])
    out = teams_without_registered_lineup(round_row, accepted, epic, last_elim, kill_times,
                                          round_row["replay_total_players"], present, counts, unverifiable,
                                          lobby_places(conn, round_row["id"]))
    return out | name_only_members_absent(conn, round_row, epic)


def name_only_members_absent(conn, round_row, epic):
    """Team-IDs aus absent_name_only_members (siehe dort)."""
    return set(absent_name_only_members(conn, round_row, epic))


def absent_name_only_members(conn, round_row, epic, similar=None):
    """{team_id: [(user_id, eingetragener Name, [(epic_id, Name) mögliche echte Namen])]} --
    Teams, von denen ein Mitglied nur seinen Epic-Namen eingetragen hat (keine feste ID) und
    dieser Name in der VOLLSTÄNDIGEN Spielerliste des Replays (jeder mit Platz) nicht vorkommt
    -- auch nicht als offene, ähnliche Zuordnung. Dann hat der Mitspieler mit jemand anderem
    gespielt. Nur Teams, die selbst in der Lobby waren."""
    rows = conn.execute("SELECT epic_id, name, place, platform FROM round_lobby_players WHERE round_id = ? AND source = 'replay'",
                        (round_row["id"],)).fetchall()
    if not rows or any(r["place"] is None for r in rows):
        return {}
    console = {(r["epic_id"] or "").lower() for r in rows if (r["platform"] or "") in CONSOLE_PLATFORMS}
    names = {epic_name_key(r["name"]) for r in rows}
    ids = {(r["epic_id"] or "").lower() for r in rows}
    pending = {r["user_id"] for r in conn.execute(
        "SELECT user_id FROM epic_claims WHERE round_id = ? AND status = 'open'", (round_row["id"],))} | {
        r["user_id"] for r in conn.execute(
        "SELECT user_id FROM epic_name_suggestions WHERE round_id = ? AND status = 'open'", (round_row["id"],))}
    teams = {}
    for r in conn.execute(
            "SELECT sp.user_id, sp.team_id, ec.epic_account_id, ec.display_name, ec.console_name, u.username FROM scrim_participants sp "
            "LEFT JOIN epic_connections ec ON ec.user_id = sp.user_id JOIN users u ON u.id = sp.user_id "
            "WHERE sp.round_id = ? AND sp.status = 'accepted' AND sp.team_id IS NOT NULL", (round_row["id"],)):
        teams.setdefault(r["team_id"], []).append(r)
    place_of = {(r["epic_id"] or "").lower(): r["place"] for r in rows}
    name_of = {(r["epic_id"] or "").lower(): r["name"] for r in rows}
    # Lobby-Spieler, die schon einem Angemeldeten gehören (per ID oder genauem Namen)
    registered_ids = {e for e in epic.values() if e in ids}
    registered_names = {epic_name_key(m["display_name"]) for ms in teams.values() for m in ms if m["display_name"]}
    out = {}
    for tid, members in teams.items():
        present = [(epic.get(m["user_id"]) or "") for m in members if (epic.get(m["user_id"]) or "") in ids]
        if not present:
            continue                                   # Team gar nicht in dieser Lobby
        team_places = {place_of[e] for e in present}
        # Wer laut Spielzustand mit den gefundenen Mitgliedern im Team war und sonst niemandem gehört
        mate_ids = [i for i in ids if place_of.get(i) in team_places and i not in present
                    and i not in registered_ids and epic_name_key(name_of[i]) not in registered_names]
        unclaimed_mates = [name_of[i] for i in mate_ids]
        if not any(place_of.get(i) in team_places for i in ids if i not in present):
            continue                                   # allein gespielt (Mate kam nicht rein) -> zählt
        for m in members:
            eid = (m["epic_account_id"] or "").lower()
            if EPIC_ID_RE.match(eid) and eid in ids:
                continue
            if m["user_id"] in pending or (m["display_name"] and epic_name_key(m["display_name"]) in names) \
                    or (m["console_name"] and epic_name_key(m["console_name"]) in names):
                continue
            # Name nur anders/veraltet eingetragen ("LLethal7" vs. "sunny_LLethal7"): der tatsächliche
            # Mitspieler hat einen deutlich ähnlichen Namen und gehört keinem anderen Angemeldeten.
            # Ebenso, wenn der ScrimPass-Benutzername zum Namen im Spiel passt ("newxx11" -> "Newxx11").
            alike = [(i, name_of[i]) for i in mate_ids
                     if names_look_alike(m["display_name"] or "", name_of[i]) or names_look_alike(m["username"] or "", name_of[i])]
            if alike:
                if similar is not None and len(alike) == 1:
                    similar.append((m["user_id"], alike[0][0], alike[0][1]))
                continue
            # Konsole: Spieler tragen oft ihren PlayStation-/Xbox-Namen ein, im Replay steht aber der
            # Epic-Name (oft automatisch vergeben, z. B. "messbar-Wisent"). Hat der Mate genau mit
            # EINEM sonst nirgends angemeldeten Konsolenspieler gespielt, ist das sein Konto.
            if len(mate_ids) == 1 and mate_ids[0] in console:
                if similar is not None:
                    similar.append((m["user_id"], mate_ids[0], name_of[mate_ids[0]]))
                continue
            out.setdefault(tid, []).append((m["user_id"], m["display_name"], [(i, name_of[i]) for i in mate_ids]))
    return out


def adopt_similar_names(conn, round_row):
    """Mitspieler mit nur leicht abweichend eingetragenem Epic-Namen ("LLethal7" -> "sunny_LLethal7"):
    Hat der Mate mit genau einem ähnlich heißenden, sonst nirgends angemeldeten Spieler im selben
    Team gespielt, ist das sein Konto -- Name und ID werden still übernommen, damit es beim
    nächsten Spiel gleich passt. Nur bei vollständiger Lobby-Liste. Committet nicht."""
    if (round_row["team_size"] or 1) <= 1:
        return 0
    epic = {x["user_id"]: (x["epic_account_id"] or "").lower() for x in conn.execute(
        "SELECT ec.user_id, ec.epic_account_id FROM epic_connections ec "
        "JOIN scrim_participants sp ON sp.user_id = ec.user_id WHERE sp.round_id = ?", (round_row["id"],))}
    found = []
    absent_name_only_members(conn, round_row, epic, similar=found)
    taken = {}
    for uid, eid, _n in found:
        taken.setdefault(eid, []).append(uid)
    done = 0
    for uid, eid, name in found:
        if len(taken[eid]) != 1:
            continue                      # dasselbe Konto passt zu zwei Spielern -> nichts raten
        before = conn.execute("SELECT display_name FROM epic_connections WHERE user_id = ?", (uid,)).fetchone()
        if fill_epic_account_id(conn, uid, eid, name, "lobby"):
            app.logger.info("Epic-Name von %s automatisch auf „%s“ korrigiert (Runde #%s).", uid, name, round_row["id"])
            done += 1
            if before and not names_look_alike(before["display_name"] or "", name):
                who = conn.execute("SELECT username FROM users WHERE id = ?", (uid,)).fetchone()
                notify_admins(conn, "console_mate", f"Konsolen-Mate zugeordnet ({round_display_name(round_row)})",
                              f"{(who['username'] if who else None) or uid} hatte „{before['display_name']}“ eingetragen; "
                              f"gespielt hat der Konsolen-Account „{name}“ mit seinem Mate. Automatisch zugeordnet – "
                              f"bei Zweifeln unter „Epic-Verknüpfungen“ prüfen.", link=f"round:{round_row['id']}")
    return done


def client_spectates(conn, user_id, round_row):
    """Darf der SP-Client dieses Kontos eine Runde ohne Anmeldung verfolgen und ihr Replay
    hochladen? Streamer: jedes Turnierspiel. Admin: jede Runde (spielt/schaut mit, sein
    Replay bis zum Matchende wertet die ganze Lobby)."""
    if user_id in ADMIN_USER_IDS:
        return True
    return bool(round_row["tournament_id"]) and is_streamer(conn, user_id)


def is_streamer(conn, user_id):
    if not user_id:
        return False
    r = conn.execute("SELECT is_streamer FROM users WHERE id = ?", (user_id,)).fetchone()
    return bool(r and r["is_streamer"])


def platform_group(code):
    """Replay-Plattformcode -> 'pc' | 'playstation' | 'xbox' | 'switch' | 'mobile' | None."""
    c = (code or "").upper()
    if c in ("WIN", "MAC", "PC"):
        return "pc"
    if c in ("PS4", "PS5", "PSN", "PLAYSTATION"):
        return "playstation"
    if c in ("XBL", "XB1", "XSX", "XBOXONE", "XBOX"):
        return "xbox"
    if c in ("SWT", "SWITCH", "SW2"):
        return "switch"
    if c in ("IOS", "AND", "ANDROID", "MOBILE"):
        return "mobile"
    return None


CONSOLE_PLATFORMS = {"PS4", "PS5", "PSN", "XBL", "XB1", "XSX", "XBOXONE", "SWT", "SWITCH", "SW2"}


def names_look_alike(a, b, min_len=5):
    """Zwei Epic-Namen sind "fast gleich": ein gemeinsames zusammenhängendes Stück (nur Buchstaben/
    Ziffern, Groß-/Kleinschreibung egal) aus mind. min_len Zeichen und mind. der Hälfte des kürzeren
    Namens, mit mind. 2 Buchstaben ("LLethal7" ~ "sunny_LLethal7", "DXR Noah" ~ "DXR_Noah24").
    Clan-Kürzel allein ("AUR Slaxy" vs. "AUR shxrk") oder reine Zahlen reichen nicht."""
    def norm(x):
        return "".join(ch for ch in epic_name_key(x) if ch.isalnum())
    a, b = norm(a), norm(b)
    if len(a) < min_len or len(b) < min_len:
        return a == b and len(a) >= 3
    best = ""
    for i in range(len(a)):
        for j in range(i + len(best) + 1, len(a) + 1):
            if a[i:j] in b:
                best = a[i:j]
            else:
                break
    return (len(best) >= min_len and len(best) * 2 > min(len(a), len(b))
            and sum(ch.isalpha() for ch in best) >= 2)


def finished_out_users(conn, round_row, participants):
    """Laufendes Spiel: Wessen Platzierung steht schon endgültig fest (ausgeschieden)?
    Solo: in der Aufzeichnung eliminiert (ohne späteres Lebenszeichen), eigenes Replay bis
    zum Ausscheiden (nicht nur Zwischenstand) oder Client-Meldung (kommt erst nach dem
    Ausscheiden). Duo/Trio: das ganze Team ist raus -- eigenes Replay bis zum Team-Aus,
    oder alle Mitglieder in der Aufzeichnung eliminiert und keins danach mit Kill wieder da.
    Ist das Match vorbei (Sieger bekannt / Aufzeichnung bis zum Ende), zählen alle."""
    accepted = [p for p in participants if p["status"] == "accepted"]
    if round_row["finished_at"] or round_row["replay_complete"]:
        return {p["user_id"] for p in accepted}
    rows = conn.execute("SELECT eliminated_epic_id, eliminator_epic_id, time_ms FROM round_eliminations WHERE round_id = ?",
                        (round_row["id"],)).fetchall()
    last_elim, kill_times = {}, {}
    for i, r in enumerate(rows):
        t = r["time_ms"] if r["time_ms"] is not None else i
        e = (r["eliminated_epic_id"] or "").lower()
        k = (r["eliminator_epic_id"] or "").lower()
        if e and (e not in last_elim or t > last_elim[e]):
            last_elim[e] = t
        if k:
            kill_times.setdefault(k, []).append(t)
    revived = {e for e, t in last_elim.items() if any(k > t + REBOOT_KILL_MARGIN_MS for k in kill_times.get(e, []))}
    epic = {r["user_id"]: (r["epic_account_id"] or "").lower() for r in conn.execute(
        "SELECT ec.user_id, ec.epic_account_id FROM epic_connections ec JOIN scrim_participants sp "
        "ON sp.user_id = ec.user_id WHERE sp.round_id = ?", (round_row["id"],))}

    def eliminated(p):
        e = epic.get(p["user_id"])
        return bool(e and e in last_elim and e not in revived)

    def own_final(p):
        return p["replay_placement"] is not None and not p["replay_provisional"]

    team_size = round_row["team_size"] or 1
    if team_size <= 1:
        return {p["user_id"] for p in accepted
                if eliminated(p) or own_final(p) or (p["placement"] is not None and p["auto_reported"])}
    groups = {}
    for p in accepted:
        groups.setdefault(p["team_id"] if p["team_id"] is not None else "u" + p["user_id"], []).append(p)
    out = set()
    for members in groups.values():
        if any(own_final(m) for m in members) or all(eliminated(m) for m in members):
            out.update(m["user_id"] for m in members)
    return out


def team_match_over(round_row, accepted, epic, rows, total):
    """Duo/Trio: Zeigt ein Replay das Matchende, auch wenn der Hochlader selbst nicht
    Platz 1 oder 2 war (er hat nach dem eigenen Ausscheiden bis zum Schluss
    zugeschaut)? Die Eliminierungen enthalten keine Teams -- deshalb nur mit Beleg
    aus unseren eigenen Daten, und lieber einmal zu wenig als zu viel:
      * die letzte Eliminierung des Replays macht ein Spieler eines angemeldeten Teams,
      * niemand außerhalb dieses Teams zeigt nach seinem Ausscheiden noch ein
        Lebenszeichen (Kill = wiederbelebt) oder lebt mit Kill ohne auszuscheiden,
      * und die Zahl der Noch-Lebenden (Spieler laut Replay minus Ausgeschiedene)
        passt GENAU zu den nachweislich lebenden Mitgliedern dieses Teams (Kill ohne
        späteres Ausscheiden oder vom SP-Client in genau dieser Lobby gemeldet).
    Sonst bleibt es dabei: Platzierungen nur aus den eigenen Replays der Teams."""
    team_size = round_row["team_size"] or 1
    if team_size <= 1 or is_reload(round_row) or not total or not rows:
        return False
    last_elim, kill_times, events = {}, {}, []
    for i, r in enumerate(rows):
        t = r["time_ms"] if r["time_ms"] is not None else i
        e = (r["eliminated_epic_id"] or "").lower()
        k = (r["eliminator_epic_id"] or "").lower() or None
        if e not in last_elim or t > last_elim[e]:
            last_elim[e] = t
        if k:
            kill_times.setdefault(k, []).append(t)
        events.append((t, k))
    final_time = max(t for t, _ in events)
    # Sieger-Kill: die letzte Eliminierung -- bzw. bei einem Team-Wipe, bei dem der
    # niedergeschlagene Mate ohne eigenen Eliminierer ausscheidet, der Kill direkt davor.
    closing = [k for t, k in events if k and t >= final_time - 5_000]
    if not closing:
        return False
    killer = closing[-1]
    team_of = {epic[p["user_id"]]: p["team_id"] for p in accepted
               if p["team_id"] is not None and p["user_id"] in epic}
    winner = team_of.get(killer)
    if winner is None:
        return False
    revived = {e for e, t in last_elim.items()
               if any(k > t + REBOOT_KILL_MARGIN_MS for k in kill_times.get(e, []))}
    alive_killers = {k for k in kill_times if k not in last_elim}
    if any(team_of.get(e) != winner for e in revived | alive_killers):
        return False
    alive_total = total - len(last_elim) + len(revived)
    if not (1 <= alive_total <= team_size):
        return False
    sid = round_row["replay_session_id"]
    in_lobby = set(last_elim) | set(kill_times)

    def seen_by_client(p):
        return bool(sid and "client_session_id" in p.keys() and p["client_session_id"] == sid)

    members = {}
    for p in accepted:
        if p["team_id"] is not None and p["user_id"] in epic:
            members.setdefault(p["team_id"], []).append(p)
    alive_known, maybe_alive, other_maybe = set(), set(), 0
    for tid, team in members.items():
        ids = [epic[p["user_id"]] for p in team]
        team_seen = any(i in in_lobby for i in ids) or any(seen_by_client(p) for p in team)
        for p in team:
            e = epic[p["user_id"]]
            if e in last_elim and e not in revived:
                continue
            proven = e in revived or e in kill_times or seen_by_client(p)
            if tid == winner:
                (alive_known if proven else maybe_alive).add(e)
            elif proven:
                return False              # ein anderes Team lebt nachweislich noch
            elif team_seen:
                # Sein Mate war in der Lobby, er selbst schied nie aus: entweder allein
                # gespielt (Mate nicht erschienen) oder er lebt noch.
                other_maybe += 1
    if not alive_known:
        return False
    open_slots = alive_total - len(alive_known)
    if open_slots == 0:
        return True                       # alle Lebenden sind nachweislich Sieger-Mitglieder
    # Übrige Lebende ohne Beleg: nur eindeutig, wenn dafür allein Mates des Siegerteams
    # in Frage kommen (ein Nicht-Angemeldeter ändert die Rangfolge der Angemeldeten nicht).
    return other_maybe == 0 and open_slots <= len(maybe_alive)


def team_replay_complete(conn, round_id):
    """team_match_over für die gespeicherten Eliminierungen einer Runde."""
    round_row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not round_row:
        return False
    rows = conn.execute(
        "SELECT eliminated_epic_id, eliminator_epic_id, time_ms FROM round_eliminations "
        "WHERE round_id = ? ORDER BY id ASC", (round_id,)).fetchall()
    epic = {r["user_id"]: r["epic_account_id"].lower() for r in conn.execute(
        "SELECT ec.user_id, ec.epic_account_id FROM epic_connections ec "
        "JOIN scrim_participants sp ON sp.user_id = ec.user_id WHERE sp.round_id = ?", (round_id,))}
    accepted = conn.execute(
        "SELECT * FROM scrim_participants WHERE round_id = ? AND status = 'accepted' AND epic_mismatch = 0",
        (round_id,)).fetchall()
    claim_entities(conn, round_row, accepted, epic)
    return team_match_over(round_row, accepted, epic, rows, round_row["replay_total_players"])


def _solo_reload_ranks(accepted, epic, last_elim, kill_times, final_killer):
    """Solo Reload, nur für Replays mit Matchende. Mit Respawns ist die LETZTE
    Eliminierung jedes Spielers sein endgültiges Ausscheiden -- außer beim Sieger:
    der kann früher schon einmal ausgeschieden und zurückgekommen sein. Sieger ist,
    wessen eigenes Replay Platz 1 zeigt, sonst wer die letzte Eliminierung macht,
    sonst wer nach seinem letzten Ausscheiden noch einen Kill hatte."""
    by_epic = {epic[p["user_id"]]: p for p in accepted if p["user_id"] in epic}
    winner = next((p["user_id"] for p in accepted if p["replay_placement"] == 1), None)
    winner_unknown = False
    if winner is None and final_killer:
        hit = by_epic.get(final_killer)
        winner = hit["user_id"] if hit else None          # Sieger nicht angemeldet -> gestrichen
    elif winner is None:
        alive = {}
        for e, p in by_epic.items():
            later = [t for t in kill_times.get(e, []) if e not in last_elim or t > last_elim[e] + REBOOT_KILL_MARGIN_MS]
            if later:
                alive[p["user_id"]] = max(later)
        if alive:
            winner = max(alive, key=alive.get)
        else:
            winner_unknown = True                          # Platz 1 bleibt vorsichtshalber frei
    out = {p["user_id"]: last_elim[epic[p["user_id"]]] for p in accepted
           if p["user_id"] != winner and epic.get(p["user_id"]) in last_elim}
    offset = 1 if (winner is not None or winner_unknown) else 0
    ranks = {winner: 1} if winner is not None else {}
    for uid, t in out.items():
        ranks[uid] = offset + 1 + sum(1 for other in out.values() if other > t)
    return ranks


def _solo_replay_ranks(accepted, epic, last_elim, kill_times, total, complete, present=frozenset()):
    # Wer nie ausschied und einen Kill hat, lebt am Ende des Replays sicher noch.
    alive_killers = {e for e in kill_times if e not in last_elim}
    alive_total = 1 if complete else (max(1, total - len(last_elim)) if total else None)
    fits = lambda v: v is not None and (alive_total is None or v <= alive_total)
    out, survivors, unverified = {}, {}, 0
    for p in accepted:
        uid, e = p["user_id"], epic.get(p["user_id"])
        if e and e in last_elim:
            out[uid] = last_elim[e]
            continue
        # Nicht ausgeschieden -> Überlebender (z. B. der Sieger). Dafür braucht es einen
        # Beleg vom Server: die Auswertung des eigenen Replays oder ein Kill im Replay.
        trusted, claimed = p["replay_placement"], p["placement"]
        lenient = claimed if (not complete and fits(claimed)) else None
        if fits(trusted):
            survivors[uid] = trusted
        elif complete and e and e in present:
            # Matchende im Replay, laut Lobby-Liste dabei und nie ausgeschieden -> Sieger
            # (z. B. ohne Kill, der letzte Gegner starb am Sturm oder an Fallschaden).
            survivors[uid] = 1
        elif e and e in alive_killers:
            survivors[uid] = lenient
        elif lenient is not None:
            # Replay deckt das Matchende nicht ab: Selbstmeldung vorläufig gelten lassen
            survivors[uid] = lenient
        else:
            unverified += 1          # nicht in der Lobby nachweisbar (oder ohne Lebenszeichen)
    identified = len(alive_killers | {epic[u] for u in survivors if u in epic}) + sum(1 for u in survivors if u not in epic)
    unknown_alive = unverified if alive_total is None else max(0, alive_total - identified)
    # so viele Angemeldete könnten unerkannt noch leben und damit vor allen liegen
    hidden = min(unknown_alive, unverified)
    without_place = sum(1 for v in survivors.values() if v is None)
    ranks = {}
    for uid, place in survivors.items():
        if place is None:
            ranks[uid] = len(survivors) + hidden
        else:
            ahead = sum(1 for v in survivors.values() if v is not None and v < place)
            ranks[uid] = min(place, 1 + ahead + without_place + hidden)
    for uid, t in out.items():
        ranks[uid] = len(survivors) + hidden + 1 + sum(1 for other in out.values() if other > t)
    return ranks


def _team_partial_place_ranks(conn, round_row, accepted, epic):
    """Vorläufige Plätze aus einem unvollständigen Replay: Teams, für die der Spielzustand schon
    einen Platz kennt (= ausgeschieden), bekommen genau diesen Platz. None, wenn noch keiner bekannt ist."""
    places = {(r["epic_id"] or "").lower(): r["place"] for r in conn.execute(
        "SELECT epic_id, place FROM round_lobby_players WHERE round_id = ? AND source = 'replay' AND place IS NOT NULL",
        (round_row["id"],)).fetchall()}
    if not places:
        return None
    groups = {}
    for p in accepted:
        if p["team_id"] is not None:
            groups.setdefault(p["team_id"], []).append(p)
    ranks = {}
    for members in groups.values():
        known = [places[epic[m["user_id"]]] for m in members if epic.get(m["user_id"]) in places]
        if known:
            for m in members:
                ranks[m["user_id"]] = min(known)
    return ranks or None


def _team_place_ranks(accepted, epic, places, last_elim):
    """Ränge aus den Platzierungen des Spielzustands (Lobby-Liste des Replays): maßgeblich
    ist der Team-Platz in Fortnite. Bei gleichem Platz (der Platz des zuletzt ausgeschiedenen
    Teams wird im Replay manchmal nicht mehr aktualisiert) gewinnt das Team, das nie ausschied,
    sonst das später ausgeschiedene. Gezählt werden nur angemeldete Teams (die übrigen rücken auf)."""
    groups = {}
    for p in accepted:
        if p["team_id"] is not None:
            groups.setdefault(p["team_id"], []).append(p)
    keys = {}
    for tid, members in groups.items():
        ids = [epic[m["user_id"]] for m in members if epic.get(m["user_id"]) in places]
        if not ids:
            continue                    # kein Mitglied nachweislich in dieser Lobby
        out_times = [last_elim[i] for i in ids if i in last_elim]
        never_out = len(out_times) < len(ids)
        keys[tid] = (min(places[i] for i in ids), 0 if never_out else 1, -(max(out_times) if out_times else 0))
    ranks = {}
    for tid, key in keys.items():
        rank = 1 + sum(1 for k in keys.values() if k < key)
        for m in groups[tid]:
            ranks[m["user_id"]] = rank
    return ranks


def _team_replay_ranks(accepted, epic, last_elim, kill_times, final_killer, present=frozenset()):
    """Nur für Replays, die das Matchende zeigen: dann lebt genau EIN Team noch
    (der Sieger), alle anderen sind raus -- und zwar ab der spätesten letzten
    Eliminierung ihrer Mitglieder."""
    groups = {}
    for p in accepted:
        if p["team_id"] is not None:
            groups.setdefault(p["team_id"], []).append(p)
    team_of = {epic[m["user_id"]]: tid for tid, members in groups.items() for m in members if m["user_id"] in epic}

    def latest_sign_of_life(tid):
        # jüngster Kill eines Mitglieds, das danach nicht mehr ausschied
        best = None
        for m in groups[tid]:
            e = epic.get(m["user_id"])
            for t in kill_times.get(e, []) if e else []:
                if (e not in last_elim or t > last_elim[e] + REBOOT_KILL_MARGIN_MS) and (best is None or t > best):
                    best = t
        return best

    winner = next((tid for tid, members in groups.items()
                   if any(m["replay_placement"] == 1 for m in members)), None)   # eigenes Replay zeigt Platz 1
    if winner is None and final_killer:
        winner = team_of.get(final_killer)        # wer die letzte Eliminierung macht, gewinnt
    if winner is None and not final_killer and present:
        # Letzte Eliminierung ohne Gegner (Sturm, Fallschaden, selbst): Sieger ist das
        # einzige Team mit einem Mitglied, das laut Lobby-Liste dabei war und nie ausschied.
        alive = [tid for tid, members in groups.items()
                 if any(epic.get(m["user_id"]) in present and epic.get(m["user_id"]) not in last_elim
                        for m in members)]
        if len(alive) == 1:
            winner = alive[0]
    winner_unknown = winner is None and not final_killer
    if winner_unknown:
        signs = {tid: latest_sign_of_life(tid) for tid in groups}
        signs = {tid: t for tid, t in signs.items() if t is not None}
        if signs:
            winner = max(signs, key=signs.get)
            winner_unknown = False
    out = {}
    for tid, members in groups.items():
        if tid == winner:
            continue
        times = [last_elim[epic[m["user_id"]]] for m in members if epic.get(m["user_id"]) in last_elim]
        if times:
            out[tid] = max(times)
        # sonst: kein Mitglied nachweislich in der Lobby -> keine Platzierung
    # Sieger nicht feststellbar (letzte Eliminierung ohne Gegner, kein Lebenszeichen):
    # er könnte ein angemeldetes Team sein -> Platz 1 bleibt vorsichtshalber frei.
    offset = 1 if (winner is not None or winner_unknown) else 0
    ranks = {}
    for tid, members in groups.items():
        if tid == winner:
            rank = 1
        elif tid in out:
            rank = offset + 1 + sum(1 for t in out.values() if t > out[tid])
        else:
            continue
        for m in members:
            ranks[m["user_id"]] = rank
    return ranks


def notify_match_request(conn, member_id, owner_id, team_name, round_id):
    """Glocken-Hinweis für Team-Mitglieder, die der Owner für eine Runde
    angemeldet hat und die noch zusagen müssen."""
    owner = conn.execute("SELECT username FROM users WHERE id = ?", (owner_id,)).fetchone()
    owner_name = (owner["username"] if owner else None) or "Dein Team-Owner"
    row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    create_notification(
        conn, member_id, "match_request", "Match-Anfrage",
        f"{owner_name} hat \"{team_name}\" für {round_display_name(row, with_game=False)} angemeldet – bitte bestätigen.",
        link=f"round:{round_id}",
    )


def team_entry_view(conn, round_row, user_id):
    """Stand der eigenen Team-Anmeldung für die Rundenseite: wer ist dabei, wer
    muss noch bestätigen. None ohne Team-Anmeldung."""
    if not user_id or (round_row["team_size"] or 1) <= 1:
        return None
    first = first_game(conn, round_row)
    me = conn.execute("SELECT team_id FROM scrim_participants WHERE round_id = ? AND user_id = ?",
                      (first["id"], user_id)).fetchone()
    if (not me or me["team_id"] is None) and round_row["status"] == "open" and first["id"] != round_row["id"]:
        # Laufendes Finale mit Ersatzspieler: das Team steht nur in den offenen Spielen
        first = round_row
        me = conn.execute("SELECT team_id FROM scrim_participants WHERE round_id = ? AND user_id = ?",
                          (first["id"], user_id)).fetchone()
    elif me and first["status"] != "open" and round_row["status"] == "open" and first["id"] != round_row["id"]:
        # Aktuelle Aufstellung aus dem offenen Spiel (nicht aus dem schon gespielten Spiel 1)
        cur = conn.execute("SELECT team_id FROM scrim_participants WHERE round_id = ? AND user_id = ?",
                           (round_row["id"], user_id)).fetchone()
        if cur and cur["team_id"] is not None:
            first, me = round_row, cur
    if not me or me["team_id"] is None:
        return None
    team = conn.execute("SELECT id, name, owner_id FROM teams WHERE id = ?", (me["team_id"],)).fetchone()
    rows = conn.execute(
        "SELECT sp.user_id, sp.status, u.username FROM scrim_participants sp JOIN users u ON u.id = sp.user_id "
        "WHERE sp.round_id = ? AND sp.team_id = ? ORDER BY sp.status ASC, u.username ASC", (first["id"], me["team_id"])).fetchall()
    members = [{"userId": r["user_id"], "username": r["username"], "status": r["status"],
                "owner": bool(team and r["user_id"] == team["owner_id"])} for r in rows]
    return {
        "teamId": me["team_id"], "name": team["name"] if team else None,
        "isOwner": bool(team and team["owner_id"] == user_id), "firstRoundId": first["id"],
        "members": members, "pending": [m["username"] or "Teammate" for m in members if m["status"] == "pending"],
        "complete": all(m["status"] == "accepted" for m in members) and len(members) >= (round_row["team_size"] or 1),
    }


def first_game(conn, round_row):
    """Spiel 1 eines Turniers (dort liegt die Anmeldung), sonst die Runde selbst."""
    if round_row["tournament_id"]:
        games = tournament_games(conn, round_row["tournament_id"])
        if games:
            return games[0]
    return round_row


def withdraw_team_entry(conn, round_row, team_id, actor_id, declined=False):
    """Zieht die Anmeldung eines Teams zurück (alle Mitglieder, bei einem Turnier für
    alle Spiele) und erstattet bezahlte Teilnahmegebühren. Die übrigen Mitglieder
    erfahren, warum. Committet nicht. Gibt die erstatteten Nutzer-IDs zurück."""
    first = first_game(conn, round_row)
    rows = conn.execute("SELECT user_id FROM scrim_participants WHERE round_id = ? AND team_id = ?",
                        (first["id"], team_id)).fetchall()
    users = [r["user_id"] for r in rows]
    if not users:
        return set()
    refunded = refund_round_entries(conn, first["id"], users)
    for uid in users:
        refund_welcome_entry(conn, first["id"], uid)
    marks = ",".join("?" * len(users))
    conn.execute(f"DELETE FROM scrim_participants WHERE round_id = ? AND user_id IN ({marks})", (first["id"], *users))
    mirror_tournament_entry(conn, first)
    actor = conn.execute("SELECT username FROM users WHERE id = ?", (actor_id,)).fetchone()
    actor_name = (actor["username"] if actor else None) or "Ein Teammitglied"
    team = conn.execute("SELECT name FROM teams WHERE id = ?", (team_id,)).fetchone()
    name = round_display_name(first, with_game=False)
    for uid in users:
        if uid == actor_id:
            continue
        text = (f"{actor_name} hat die Teilnahme abgelehnt – die Anmeldung von „{team['name'] if team else 'deinem Team'}“ "
                f"wurde deshalb zurückgezogen." if declined else
                f"{actor_name} hat die Anmeldung von „{team['name'] if team else 'deinem Team'}“ zurückgezogen.")
        if uid in refunded:
            text += " Deine Teilnahmegebühr wurde erstattet."
        if declined:
            text += " Ihr könnt euch jederzeit neu anmelden."
        create_notification(conn, uid, "team_withdrawn", f"{name}: Team-Anmeldung zurückgezogen", text,
                            link=f"round:{first['id']}")
    return refunded


def uneven_team_prizes(prize_json, team_size):
    """Duo/Trio: Jeder Platz-Betrag muss sich glatt auf die Mitglieder aufteilen lassen
    (Duo: gerade Zahlen) -- sonst Fehlertext."""
    if (team_size or 1) <= 1 or not prize_json:
        return None
    try:
        table = {int(k): int(v) for k, v in json.loads(prize_json).items()}
    except (ValueError, TypeError, AttributeError):
        return None
    bad = [f"Platz {k}: {v}" for k, v in sorted(table.items()) if v % team_size]
    if not bad:
        return None
    unit = "gerade Zahlen" if team_size == 2 else f"durch {team_size} teilbare Zahlen"
    return (f"Bei {'Duos' if team_size == 2 else 'Trios'} wird jeder Preis auf die Spieler aufgeteilt – bitte nur {unit} "
            f"eintragen ({', '.join(bad[:5])}{' …' if len(bad) > 5 else ''}).")


def shared_place_count(conn, round_row, placement):
    """Wie viele Teams teilen sich diese Platzierung? Aus den Teilnehmern der Runde und -- wenn ein Replay mit
    Spielplätzen da ist -- aus der Lobby (dort stehen auch nicht angemeldete Mitsieger)."""
    if not placement or round_row is None:
        return 1
    size = round_row["team_size"] or 1
    teams = {r["k"] for r in conn.execute(
        "SELECT COALESCE(CAST(team_id AS TEXT), user_id) AS k FROM scrim_participants "
        "WHERE round_id = ? AND status = 'accepted' AND placement = ?", (round_row["id"], placement)).fetchall()}
    lobby = conn.execute("SELECT COUNT(*) AS c FROM round_lobby_players WHERE round_id = ? AND place = ?",
                         (round_row["id"], placement)).fetchone()["c"]
    return max(1, len(teams), math.ceil(lobby / size) if lobby else 0)


def prize_share(conn, round_id, user_id, placement):
    """Preisgeld für einen Teilnehmer. Solo: der volle Betrag der Platzierung.
    Team-Runde: der Betrag der Platzierung wird gleichmäßig auf die bestätigten
    Mitglieder dieses Teams in der Runde aufgeteilt -- unabhängig davon, wer die
    Teilnahmegebühr bezahlt hat. Ein Rest (z. B. 5 Tokens für ein Duo) geht der
    Reihe nach an Owner, dann die übrigen Mitglieder."""
    row = conn.execute(
        "SELECT sp.team_id, r.team_size, r.prize_json FROM scrim_participants sp JOIN scrim_rounds r ON r.id = sp.round_id "
        "WHERE sp.round_id = ? AND sp.user_id = ?",
        (round_id, user_id),
    ).fetchone()
    # Preistabelle aus der vollständigen Runde (Standardtabelle hängt an Einsatz/Erstellungsdatum)
    rrow = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    table = round_prize_table(rrow) if placement and rrow is not None else {}
    total = table.get(placement, 0)
    shared = shared_place_count(conn, rrow, placement) if placement and rrow is not None else 1
    if shared > 1:
        # Geteilter Platz (z. B. geteilte Zone mit zwei Siegern): das Preisgeld aller belegten Plätze
        # wird gleich geteilt und aufgerundet -- 2 Sieger: (Platz 1 + Platz 2) / 2.
        total = math.ceil(sum(table.get(placement + i, 0) for i in range(shared)) / shared)
    if not total:
        return 0
    if not row or row["team_size"] <= 1 or row["team_id"] is None:
        return total
    owner = conn.execute("SELECT owner_id FROM teams WHERE id = ?", (row["team_id"],)).fetchone()
    owner_id = owner["owner_id"] if owner else None
    members = [r["user_id"] for r in conn.execute(
        "SELECT user_id FROM scrim_participants WHERE round_id = ? AND team_id = ? AND status = 'accepted'",
        (round_id, row["team_id"]),
    ).fetchall()]
    if user_id not in members:
        return 0
    members.sort(key=lambda uid: (uid != owner_id, uid))
    base, rest = divmod(total, len(members))
    return base + (1 if members.index(user_id) < rest else 0)


TEAM_SIZE_NAMES = {1: "Solo", 2: "Duo", 3: "Trio"}


def round_display_name(row, with_game=True):
    """Name einer Runde für Benachrichtigungen -- wie auf der Seite, ohne
    Rundennummer: 'Nosam Turnier · Spiel 2', 'Nosam Turnier' oder 'Duo Money Round'.
    with_game=False: bei Turnieren nur der Turniername (es geht ums Ganze)."""
    if row is None:
        return "Deine Runde"
    title = row["title"] or f"{TEAM_SIZE_NAMES.get(row['team_size'] or 1, 'Solo')} Money Round"
    if row["tournament_id"] and with_game:
        return f"{title} · Spiel {row['game_no'] or 1}"
    return title


def notify_round_result(conn, user_id, round_id, placement, credits_won):
    """Glocken-Hinweis nach der Auswertung ('Platz X, +Y Tokens'). Bei einem Spiel
    eines Mehrspiel-Turniers stattdessen Platz und Punkte dieses Spiels -- Preisgeld
    gibt es dort erst auf die Gesamtwertung."""
    if not placement:
        return
    row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    name = round_display_name(row)
    trow = tournament_row(conn, row)
    if trow and tournament_format(trow) == "qualifier":
        # Qualifier: keine Punkte -- jedes Spiel zählt einzeln, ob es fürs Finale reicht,
        # sagt die eigene Benachrichtigung "Fürs Finale qualifiziert".
        return      # Qualifier: kein Hinweis pro Spiel (das Leaderboard steht auf der Seite)
    if trow:
        placement_pts = {int(k): int(v) for k, v in json.loads(trow["placement_json"]).items()}
        mine = conn.execute("SELECT team_id FROM scrim_participants WHERE round_id = ? AND user_id = ?",
                            (round_id, user_id)).fetchone()
        if mine and mine["team_id"] is not None and (row["team_size"] or 1) > 1:
            who = "sp.team_id = ?"
            arg = mine["team_id"]
        else:
            who = "sp.user_id = ?"
            arg = user_id
        kills = conn.execute(
            "SELECT COUNT(*) AS c FROM round_eliminations e JOIN epic_connections ec "
            "ON LOWER(ec.epic_account_id) = e.eliminator_epic_id "
            f"JOIN scrim_participants sp ON sp.user_id = ec.user_id AND sp.round_id = e.round_id "
            f"WHERE e.round_id = ? AND {who}", (round_id, arg)).fetchone()["c"]
        points = placement_pts.get(placement, 0) + (trow["kill_points"] or 0) * kills
        body = f"Platz {placement} · {points} Punkte"
        create_notification(conn, user_id, "match_result", f"{name} ausgewertet", body, link=f"round:{round_id}")
        return
    body = f"Du hast Platz {placement} erreicht" + (
        f" und {credits_won} Tokens gewonnen." if credits_won else " – diesmal ohne Preisgeld."
    )
    create_notification(conn, user_id, "match_result", f"{name} ausgewertet", body, link=f"round:{round_id}")


def _finalize_round_automatically(conn, round_row, notify_missing=True):
    """Schließt eine Runde ohne Admin-Bestätigung ab: übernimmt für jeden
    Teilnehmer die per resolve_round_placements aufgelöste Platzierung,
    vergibt Credits und markiert die Runde als abgeschlossen. Wird sowohl
    von settle_finished_rounds_if_needed (Auto-Abschluss) verwendet."""
    round_id = round_row["id"]
    participants, resolve = resolve_round_placements(conn, round_row)
    for p in participants:
        if p["status"] != "accepted":
            continue
        placement, _source = resolve(p)
        if placement is None:
            # Keine gewertete Platzierung (laut Replay nicht in der Lobby, oder die
            # Spieler-ID passt nicht): eine frühere Selbstmeldung des Clients darf
            # dann nicht als Platzierung stehen bleiben -- sie stünde sonst nach dem
            # Abschluss im Leaderboard und zählte in der Turnierwertung.
            if p["placement"] is not None:
                conn.execute(
                    "UPDATE scrim_participants SET placement = NULL WHERE round_id = ? AND user_id = ?",
                    (round_id, p["user_id"]),
                )
            continue
        credits_won = prize_share(conn, round_id, p["user_id"], placement)
        delta = credits_won - (p["credits_won"] or 0)
        conn.execute(
            "UPDATE scrim_participants SET placement = ?, credits_won = ? WHERE round_id = ? AND user_id = ?",
            (placement, credits_won, round_id, p["user_id"]),
        )
        if delta != 0:
            add_round_winnings(conn, p["user_id"], delta, p["entry_paid"], "match_reward", str(round_id),
                               entry_source=p["entry_source"])
        if p["placement"] != placement and not open_claim_of(conn, round_id, p["user_id"]):
            # (offene Epic-Zuordnung: der Spieler hat schon die Nachfrage bekommen)
            notify_round_result(conn, p["user_id"], round_id, placement, credits_won)
    if notify_missing:
        notify_missing_placements(conn, round_row, participants, resolve)
    # Nur ein Zwischenstand bekannt (Aufnahme endete, bevor das Team ausschied):
    # gewertet wird er trotzdem, der Admin soll aber kurz drüberschauen.
    shaky = conn.execute(
        "SELECT u.username, sp.replay_placement FROM scrim_participants sp JOIN users u ON u.id = sp.user_id "
        "WHERE sp.round_id = ? AND sp.status = 'accepted' AND sp.replay_provisional = 1 "
        "AND sp.placement = sp.replay_placement", (round_id,)).fetchall()
    if shaky:
        notify_admins(conn, "placement_provisional", f"Bitte prüfen: {round_display_name(round_row)}",
                      "Für " + ", ".join(f"{r['username'] or '?'} (Platz {r['replay_placement']})" for r in shaky)
                      + " gab es nur eine Aufnahme, die vor dem Ausscheiden des Teams endete (Verbindung weg, "
                        "vorzeitig in die Lobby oder Absturz). Die echte Platzierung kann besser sein.",
                      link=f"round:{round_id}")
    store_claim_placements(conn, round_row)
    conn.execute(
        "UPDATE scrim_rounds SET status = 'completed', completed_at = COALESCE(completed_at, ?) WHERE id = ?",
        (now_iso(), round_id),
    )
    unlock_welcome_for_round(conn, round_id)
    if round_row["tournament_id"]:
        grant_qualifier_bonus(conn, round_row)
        settle_tournament_if_done(conn, round_row["tournament_id"])


def store_claim_placements(conn, game):
    """Hält den reservierten Platz jeder offenen Epic-Zuordnung fest (für Leaderboard,
    Admin und die spätere Zuordnung). Committet nicht."""
    if not game["tournament_id"] or not conn.execute(
            "SELECT 1 FROM epic_claims WHERE round_id = ? AND status = 'open' LIMIT 1", (game["id"],)).fetchone():
        return
    parts = conn.execute("SELECT * FROM scrim_participants WHERE round_id = ?", (game["id"],)).fetchall()
    ranks = replay_ranking(conn, game, parts) or {}
    for x, c in open_claims_by_epic(conn, game["id"]).items():
        place = ranks.get(f"claim:{x}")
        if place is None and len(c["users"]) == 1:
            place = ranks.get(c["users"][0])
        conn.execute("UPDATE epic_claims SET placement = ? WHERE round_id = ? AND epic_id = ? AND status = 'open'",
                     (place, game["id"], x))


def rerank_completed_game(conn, game):
    """Offener Qualifier, abgeschlossenes Spiel: Rangfolge nach einer geklärten
    Epic-Zuordnung neu aus dem Replay berechnen (bestätigt -> Platz bleibt und gehört
    dem Spieler; Fremder -> die Angemeldeten dahinter rücken auf). Committet nicht."""
    parts = conn.execute("SELECT * FROM scrim_participants WHERE round_id = ?", (game["id"],)).fetchall()
    ranks = replay_ranking(conn, game, parts)
    if ranks is None:
        return
    dropped = {r["user_id"] for r in conn.execute(
        "SELECT user_id FROM epic_claims WHERE round_id = ? AND status IN ('rejected', 'declined')", (game["id"],))}
    confirmed = {r["user_id"]: r["placement"] for r in conn.execute(
        "SELECT user_id, placement FROM epic_claims WHERE round_id = ? AND status = 'confirmed'", (game["id"],))}
    for p in parts:
        if p["status"] != "accepted":
            continue
        new = ranks.get(p["user_id"])
        if new is None and p["user_id"] in confirmed:
            new = confirmed[p["user_id"]]
        if new is None and p["user_id"] not in dropped:
            continue
        if new != p["placement"]:
            conn.execute("UPDATE scrim_participants SET placement = ? WHERE round_id = ? AND user_id = ?",
                         (new, game["id"], p["user_id"]))
    store_claim_placements(conn, game)


def drop_claims_on_epic(conn, epic_id, owner_id):
    """Ein Epic-Konto gehört jetzt nachweislich owner_id: offene Zuordnungen anderer
    Spieler für dieses Konto fallen weg (gehört ihnen nicht). Committet nicht."""
    for c in conn.execute("SELECT id FROM epic_claims WHERE epic_id = ? AND user_id != ? AND status = 'open'",
                          (str(epic_id).lower(), owner_id)).fetchall():
        decide_epic_claim(conn, c["id"], "reject")


def decide_epic_claim(conn, claim_id, decision):
    """decision: 'confirm' (Support hat geprüft: das Konto gehört dem Spieler),
    'reject' (gehört ihm nicht) oder 'decline' (Spieler sagt selbst: war ich nicht).
    Gibt (ok, fehlertext) zurück. Committet nicht."""
    c = conn.execute("SELECT * FROM epic_claims WHERE id = ?", (claim_id,)).fetchone()
    if not c or c["status"] != "open":
        return False, "Diese Zuordnung ist schon erledigt."
    now = now_iso()
    rounds = {c["round_id"]}
    if decision == "confirm":
        other = conn.execute("SELECT user_id FROM epic_connections WHERE lower(epic_account_id) = ? AND user_id != ?",
                             (c["epic_id"], c["user_id"])).fetchone()
        if other:
            return False, "Dieses Epic-Konto ist schon mit einem anderen ScrimPass-Konto verknüpft."
        link = conn.execute("SELECT epic_account_id FROM epic_connections WHERE user_id = ?", (c["user_id"],)).fetchone()
        if not link:
            return False, "Der Spieler hat kein Epic-Konto eingetragen."
        if not fill_epic_account_id(conn, c["user_id"], c["epic_id"], c["epic_name"], "support"):
            conn.execute("UPDATE epic_connections SET epic_account_id = ?, display_name = COALESCE(?, display_name) "
                         "WHERE user_id = ?", (c["epic_id"], c["epic_name"], c["user_id"]))
        conn.execute("UPDATE epic_connections SET verified_at = COALESCE(verified_at, ?) WHERE user_id = ?",
                     (now, c["user_id"]))
        # Dasselbe Konto in anderen Spielen: gehört ebenfalls ihm; andere Kandidaten fallen weg.
        for r in conn.execute("SELECT round_id FROM epic_claims WHERE status = 'open' AND (epic_id = ? OR user_id = ?)",
                              (c["epic_id"], c["user_id"])).fetchall():
            rounds.add(r["round_id"])
        conn.execute("UPDATE epic_claims SET status = 'confirmed', decided_at = ? WHERE status = 'open' "
                     "AND epic_id = ? AND user_id = ?", (now, c["epic_id"], c["user_id"]))
        conn.execute("UPDATE epic_claims SET status = 'rejected', decided_at = ? WHERE status = 'open' "
                     "AND (epic_id = ? OR user_id = ?)", (now, c["epic_id"], c["user_id"]))
        create_notification(conn, c["user_id"], "epic_claim_done", "Epic-Konto bestätigt",
                            "Deine Platzierung wurde zugeordnet.", link=f"round:{c['round_id']}")
    else:
        conn.execute("UPDATE epic_claims SET status = ?, decided_at = ? WHERE id = ?",
                     ("declined" if decision == "decline" else "rejected", now, claim_id))
    tids = set()
    for rid in rounds:
        g = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone()
        if not g:
            continue
        if g["status"] == "completed":
            rerank_completed_game(conn, g)
        if g["tournament_id"]:
            tids.add(g["tournament_id"])
    for tid in tids:
        settle_tournament_if_done(conn, tid)
    return True, None


CLAIM_AUTO_EVERY = 60
_claim_auto_at = [0.0]


def auto_confirm_typo_claims(conn, force=False):
    """Offene Epic-Zuordnungen, die eindeutig nur ein Tippfehler sind, selbst bestätigen:
    eingetragener Name und Name im Spiel unterscheiden sich um höchstens 2 Zeichen
    (epic_name_distance), für dieses Epic-Konto gibt es im Spiel genau einen Kandidaten, der
    Spieler hat dort keinen weiteren ähnlichen Treffer und das Konto gehört keinem anderen
    ScrimPass-Nutzer. Alles Mehrdeutige bleibt für den Admin. Committet nicht."""
    if not force and time.time() - _claim_auto_at[0] < CLAIM_AUTO_EVERY:
        return 0
    _claim_auto_at[0] = time.time()
    done = 0
    rows = conn.execute("SELECT c.*, ec.display_name FROM epic_claims c "
                        "LEFT JOIN epic_connections ec ON ec.user_id = c.user_id WHERE c.status = 'open'").fetchall()
    per_epic, per_user = {}, {}
    for r in rows:
        per_epic.setdefault((r["round_id"], r["epic_id"]), []).append(r)
        per_user.setdefault((r["round_id"], r["user_id"]), []).append(r)
    for r in rows:
        if len(per_epic[(r["round_id"], r["epic_id"])]) != 1 or len(per_user[(r["round_id"], r["user_id"])]) != 1:
            continue
        d = epic_name_distance(r["display_name"] or "", r["epic_name"] or "")
        if d is None or d > 2:
            continue
        still = conn.execute("SELECT status FROM epic_claims WHERE id = ?", (r["id"],)).fetchone()
        if not still or still["status"] != "open":
            continue                      # schon mit einer anderen Zuordnung desselben Kontos erledigt
        ok, _err = decide_epic_claim(conn, r["id"], "confirm")
        if ok:
            done += 1
            app.logger.info("Epic-Zuordnung automatisch bestätigt (Tippfehler): %s -> %s", r["display_name"], r["epic_name"])
    return done


def notify_missing_placements(conn, round_row, participants, resolve):
    """Beim Abschluss: wer angemeldet war, aber keine Platzierung bekommt, erfährt
    warum und was er tun kann. Spieler-ID-Fälle wurden schon beim Erkennen
    benachrichtigt (flag_epic_mismatch)."""
    missing = {p["user_id"] for p in participants if p["status"] == "accepted" and resolve(p)[0] is None}
    if not missing:
        return
    for uid, issue in placement_issues(conn, round_row, missing).items():
        # Nur, wenn der Spieler selbst etwas tun kann (sein Replay hochladen). Alles andere
        # (Mate fehlte, Überlauf-Lobby, Epic-Fragen ...) steht auf der Spielseite -- keine Glocke.
        if issue not in PLACEMENT_ISSUE_REPLAY_HELPS or not issue_visible(conn, round_row, issue):
            continue
        create_notification(
            conn, uid, "placement_missing", f"{round_display_name(round_row)}: Platz fehlt noch",
            "Lade dein Replay hoch, dann wird dein Platz angezeigt.", link=f"round:{round_row['id']}",
        )


def unlock_welcome_for_round(conn, round_id):
    """Nach Rundenabschluss: prüfen, ob jemand damit seine 3. Plan-Runde voll hat."""
    for r in conn.execute(
        "SELECT user_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted' AND entry_source = 'plan'",
        (round_id,),
    ).fetchall():
        maybe_unlock_welcome(conn, r["user_id"])


def _finish_work(conn, now):
    """(Runden, die mangels Sieger-Signal als beendet gelten sollen; Runden, deren
    Wartezeit nach dem Ende abgelaufen ist und die jetzt abgerechnet werden)."""
    stale = []
    # Sicherheitsnetz: liegen Ergebnisse vor, aber niemand hat nachweislich
    # gewonnen (Sieger ohne Client, unvollständiges Replay), gilt die Runde
    # ROUND_STALE_FINISH nach ihrem Start als beendet -- sonst bliebe sie (und
    # ein ganzes Turnier) für immer offen.
    for row in conn.execute(
        "SELECT id, starts_at FROM scrim_rounds WHERE status = 'open' AND finished_at IS NULL AND starts_at <= ? "
        "AND COALESCE(held_reason, '') != 'replay'",
        ((now - ROUND_STALE_FINISH).strftime("%Y-%m-%d %H:%M:%S"),),
    ).fetchall():
        has_data = conn.execute(
            "SELECT 1 FROM scrim_participants WHERE round_id = ? AND (placement IS NOT NULL OR replay_placement IS NOT NULL) "
            "UNION SELECT 1 FROM round_eliminations WHERE round_id = ? LIMIT 1", (row["id"], row["id"])).fetchone()
        if has_data:
            stale.append(row["id"])
    waiting = {r["round_id"] for r in conn.execute(
        "SELECT DISTINCT round_id FROM epic_name_suggestions WHERE status = 'open'").fetchall()}
    due = [r for r in conn.execute(
        "SELECT * FROM scrim_rounds WHERE status = 'open' AND finished_at IS NOT NULL "
        "AND COALESCE(held_reason, '') != 'replay' ORDER BY starts_at ASC, id ASC"
    ).fetchall() if parse_iso(r["finished_at"]) + (
        # Offener Namensvorschlag ("Ist das dein Account?"): etwas länger warten.
        EPIC_NAME_CONFIRM_GRACE if r["id"] in waiting
        # Alle Plätze schon da (Replay bis zum Matchende): gleich abschließen und auszahlen
        else timedelta(0) if r["replay_complete"] and not r["tournament_id"]
        # Hauptlobby vom Admin bestätigt: kurz nach dem Matchende veröffentlichen
        else LOBBY_CONFIRM_PUBLISH_AFTER if r["lobby_session_id"]
        else ROUND_AUTO_COMPLETE_DELAY) <= now]
    # Offener Qualifier mit mehreren Lobbys: erst abschließen, wenn der Admin die
    # Hauptlobby bestätigt hat -- eine falsch gewählte Lobby wäre nicht mehr gutzumachen.
    due = [r for r in due if not lobby_confirm_needed(conn, r)]
    # Einzelrunde: Credits erst ROUND_LIVE_LIMIT nach Beginn (Code) -- dann sind alle Matches sicher vorbei
    due = [r for r in due if r["tournament_id"] or single_round_begun(r) <= now - ROUND_LIVE_LIMIT]
    # Spätestens ROUND_LIVE_LIMIT nach dem Start (bzw. nach dem Code) gilt ein Spiel als beendet --
    # fehlende Plätze kommen mit späteren Replays nach (das Leaderboard sagt das dazu).
    have = {r["id"] for r in due}
    for r in conn.execute(
            "SELECT * FROM scrim_rounds WHERE status = 'open' AND tournament_id IS NULL AND held_reason IS NULL "
            "AND match_code IS NOT NULL AND match_code != '' AND starts_at <= ? ORDER BY starts_at ASC, id ASC",
            ((now - ROUND_LIVE_LIMIT).strftime("%Y-%m-%d %H:%M:%S"),)).fetchall():
        begun = max(parse_iso(r["starts_at"]), parse_iso(r["match_code_set_at"]) if r["match_code_set_at"] else parse_iso(r["starts_at"]))
        if r["id"] not in have and begun <= now - ROUND_LIVE_LIMIT and not lobby_confirm_needed(conn, r):
            due.append(r)
            have.add(r["id"])
    # Hartes Limit: ein begonnenes Spiel (Code eingetragen, nicht aufgeschoben) ist
    # ROUND_MAX_DURATION nach dem Start in jedem Fall vorbei.
    due += [r for r in conn.execute(
        "SELECT * FROM scrim_rounds WHERE status = 'open' AND starts_at <= ? AND held_reason IS NULL "
        "AND match_code IS NOT NULL AND match_code != '' ORDER BY starts_at ASC, id ASC",
        ((now - ROUND_MAX_DURATION).strftime("%Y-%m-%d %H:%M:%S"),)).fetchall() if r["id"] not in have]
    return stale, due


def settle_finished_rounds_if_needed(conn):
    """Schließt Runden automatisch ab (ohne Admin-Bestätigung), sobald
    ROUND_AUTO_COMPLETE_DELAY seit finished_at vergangen ist. Kein Cronjob
    nötig -- wird wie settle_expired_rounds_if_needed bei jedem
    authentifizierten Request lazy geprüft: erst billig ohne Sperre, dann unter
    der Schreibsperre mit frischem Stand, damit keine Runde zweimal abgerechnet
    (und kein Preisgeld doppelt gebucht) wird, wenn zwei Anfragen gleichzeitig kommen."""
    now = datetime.now(timezone.utc)
    stale, due = _finish_work(conn, now)
    if not stale and not due:
        return
    if conn.in_transaction:
        conn.commit()
    with _write_lock:
        stale, due = _finish_work(conn, now)
        for round_id in stale:
            conn.execute("UPDATE scrim_rounds SET finished_at = ? WHERE id = ? AND finished_at IS NULL", (now_iso(), round_id))
        for round_row in due:
            overdue = parse_iso(round_row["starts_at"]) <= now - (ROUND_MAX_DURATION if round_row["tournament_id"] else ROUND_LIVE_LIMIT)
            if overdue and not round_row["finished_at"]:
                conn.execute("UPDATE scrim_rounds SET finished_at = ? WHERE id = ?", (now_iso(), round_row["id"]))
            # nach dem Zeitlimit ohne "Platz fehlt"-Glocke: die Replays kommen oft erst noch
            _finalize_round_automatically(conn, round_row, notify_missing=not overdue)
            _live_lb_cache.pop(round_row["id"], None)
        conn.commit()


def get_active_plan(conn, user_id):
    row = conn.execute(
        "SELECT * FROM user_plans WHERE user_id = ? ORDER BY id DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    if not row:
        return None
    if parse_iso(row["expires_at"]) <= datetime.now(timezone.utc):
        return None
    plan_info = PLANS.get(row["plan_key"], {})
    return {
        "name": row["plan_key"],
        "purchasedAt": row["purchased_at"],
        "expiresAt": row["expires_at"],
        "dropmaps": plan_info.get("dropmaps", 0),
        "snipes": plan_info.get("snipes", 0),
    }


def serialize_team(conn, team_row, current_user_id):
    members = conn.execute(
        """
        SELECT users.id AS id, users.username AS username, team_members.joined_at AS joined_at
        FROM team_members
        JOIN users ON users.id = team_members.user_id
        WHERE team_members.team_id = ?
        ORDER BY team_members.joined_at ASC
        """,
        (team_row["id"],),
    ).fetchall()
    return {
        "id": team_row["id"],
        "name": team_row["name"],
        "icon": team_row["icon"],
        "size": team_row["size"],
        "ownerId": team_row["owner_id"],
        "isOwner": team_row["owner_id"] == current_user_id,
        "members": [{"id": m["id"], "username": m["username"]} for m in members],
    }


def format_discord_username(discord_user):
    username = discord_user.get("username", "unbekannt")
    discriminator = discord_user.get("discriminator")
    if discriminator and discriminator != "0":
        return f"{username}#{discriminator}"
    return username


@app.route("/")
def index():
    if session.get("user_id"):
        conn = get_db()
        row = conn.execute("SELECT banned FROM users WHERE id = ?", (session["user_id"],)).fetchone()
        conn.close()
        if row and row["banned"]:
            return redirect("/gesperrt")
    # Kein Login-Zwang mehr: Gäste dürfen sich frei umschauen (Scrim-Runden,
    # Regeln, Preise ansehen). Erst Aktionen, die eine Anmeldung brauchen
    # (z. B. einer Runde beitreten), sind hinter login_required und schicken
    # den Nutzer bei Bedarf zu /login.
    return send_from_directory(STATIC_DIR, "index.html")


@app.route("/gesperrt")
def banned_page():
    if not session.get("user_id"):
        return redirect("/login")
    conn = get_db()
    row = conn.execute("SELECT banned, ban_reason FROM users WHERE id = ?", (session["user_id"],)).fetchone()
    conn.close()
    if not row or not row["banned"]:
        return redirect("/")
    return send_from_directory(STATIC_DIR, "gesperrt.html")


@app.route("/login")
def login_page():
    if session.get("user_id"):
        return redirect("/")
    return send_from_directory(STATIC_DIR, "login.html")


@app.route("/admin")
def admin_page():
    if not session.get("user_id"):
        return redirect("/login")
    if session["user_id"] not in ADMIN_USER_IDS:
        return redirect("/")
    return send_from_directory(STATIC_DIR, "admin.html")


@app.route("/impressum")
def impressum_page():
    return send_from_directory(STATIC_DIR, "impressum.html")


@app.route("/datenschutz")
def datenschutz_page():
    return send_from_directory(STATIC_DIR, "datenschutz.html")


@app.route("/agb")
def agb_page():
    return send_from_directory(STATIC_DIR, "agb.html")


@app.route("/widerruf")
def widerruf_page():
    return send_from_directory(STATIC_DIR, "widerruf.html")


@app.route("/anleitung")
def howto_page():
    return send_from_directory(STATIC_DIR, "howto.html")


@app.route("/sw.js")
def service_worker():
    """Service Worker: zeigt bei einem frischen Seitenaufruf während eines Updates
    die Wartungskarte statt Renders "Bad Gateway" (siehe static/sw.js)."""
    resp = send_from_directory(STATIC_DIR, "sw.js", max_age=0)
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["Service-Worker-Allowed"] = "/"
    return resp


@app.route("/wartung")
def maintenance_page():
    resp = send_from_directory(STATIC_DIR, "wartung.html", max_age=0)
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/footer.js")
def footer_script():
    return send_from_directory(STATIC_DIR, "footer.js")


# Sprachumschaltung (Englisch = Standard): Modul + englisches Wörterbuch.
@app.route("/i18n.js")
def i18n_script():
    return send_from_directory(STATIC_DIR, "i18n.js")


@app.route("/i18n-en.js")
def i18n_en_dictionary():
    return send_from_directory(STATIC_DIR, "i18n-en.js")


@app.route("/media/og-image.png")
def og_image():
    return send_from_directory(STATIC_DIR / "media", "og-image.png")


@app.route("/media/logo.svg")
def logo_svg():
    return send_from_directory(STATIC_DIR / "media", "logo.svg", mimetype="image/svg+xml")


@app.route("/apple-touch-icon.png")
@app.route("/media/logo-512.png")
def logo_png():
    return send_from_directory(STATIC_DIR / "media", "logo-512.png", mimetype="image/png")


@app.route("/media/sp-client-tutorial.mp4")
def sp_client_tutorial_video():
    return send_from_directory(STATIC_DIR / "media", "sp-client-tutorial.mp4")


@app.route("/media/sp-client-tutorial-poster.svg")
def sp_client_tutorial_poster():
    return send_from_directory(STATIC_DIR / "media", "sp-client-tutorial-poster.svg")


@app.route("/auth/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/ban-status")
def api_ban_status():
    # Bewusst ohne login_required: genau dieser Endpunkt muss auch für gebannte
    # Nutzer funktionieren, damit die Sperr-Seite den Grund anzeigen kann.
    user_id = session.get("user_id")
    if not user_id:
        return jsonify({"error": "Nicht angemeldet."}), 401
    conn = get_db()
    row = conn.execute("SELECT banned, ban_reason, banned_at FROM users WHERE id = ?", (user_id,)).fetchone()
    conn.close()
    if not row:
        return jsonify({"banned": False})
    return jsonify({"banned": bool(row["banned"]), "reason": row["ban_reason"], "bannedAt": row["banned_at"]})


def oauth_new_state():
    """Neuer OAuth-state. Die letzten 5 bleiben gültig -- wer den Login doppelt startet
    (zweiter Tab, erst Discord dann Google, Browser schickt den Aufruf zweimal), wird
    nicht abgewiesen, nur weil ein späterer Start den state überschrieben hat."""
    state = secrets.token_urlsafe(24)
    session["oauth_states"] = (session.get("oauth_states") or [])[-4:] + [state]
    session["oauth_state"] = state
    return state


def oauth_state_ok(state):
    states = session.get("oauth_states") or []
    ok = bool(state) and (state in states or state == session.get("oauth_state"))
    if ok:
        session["oauth_states"] = [s for s in states if s != state]
        session.pop("oauth_state", None)
    return ok


# Ein Login-Code (Discord/Google) gilt nur einmal. Kommt derselbe Rücksprung doppelt an
# (Browser-Vorladen, Doppelklick), meldet der zweite den schon angemeldeten Nutzer an,
# statt am verbrauchten Code zu scheitern und die Sitzung wieder abzumelden.
_oauth_used_codes = {}


def oauth_remember_code(code, state, user_id, target):
    now = time.time()
    for k in [k for k, v in _oauth_used_codes.items() if now - v[2] > 120]:
        _oauth_used_codes.pop(k, None)
    _oauth_used_codes[hashlib.sha256(code.encode()).hexdigest()] = (user_id, target, now, state)


def oauth_recent_code(code, state):
    """Nur derselbe Rücksprung (gleicher Code UND gleicher state, binnen 2 Min.)."""
    hit = _oauth_used_codes.get(hashlib.sha256((code or "").encode()).hexdigest())
    return hit if hit and state and hit[3] == state and time.time() - hit[2] <= 120 else None


def oauth_redirect_uri(configured):
    """Im lokalen Test zeigt die konfigurierte Rückkehr-Adresse auf localhost.
    Wird die Seite aber von einem zweiten Gerät über die Netzwerk-Adresse dieses
    Rechners geöffnet, wäre "localhost" dort das falsche Gerät — dann gilt die
    tatsächlich aufgerufene Adresse. Produktiv (konfigurierte Adresse ist nicht
    localhost) bleibt alles unverändert. Der Anbieter akzeptiert ohnehin nur
    vorher bei ihm eingetragene Adressen."""
    parsed = urllib.parse.urlparse(configured)
    loopback = ("localhost", "127.0.0.1")
    if parsed.hostname in loopback and request.host.split(":")[0] not in loopback:
        return f"{request.scheme}://{request.host}{parsed.path}"
    return configured


def resolve_discord_account(conn, discord_id, logged_in_user_id):
    """Entscheidet nach dem Discord-OAuth, welches ScrimPass-Konto gemeint ist.

    Ein Discord-Konto gehört immer zu genau EINEM ScrimPass-Konto. Rückgabe
    (outcome, user_id):
      "login" -- Discord ist schon verknüpft: in dieses Konto einloggen.
      "link"  -- eingeloggt (Google-Konto ohne Discord): Discord damit verknüpfen.
      "taken" -- eingeloggt, aber dieses Discord gehört schon einem anderen Konto.
      "new"   -- unbekanntes Discord, nicht eingeloggt: neues Konto (id = discord_id).
    """
    row = conn.execute(
        "SELECT user_id FROM discord_connections WHERE discord_id = ?", (discord_id,)
    ).fetchone()
    owner = row["user_id"] if row else None
    if owner is None and conn.execute("SELECT 1 FROM users WHERE id = ?", (discord_id,)).fetchone():
        owner = discord_id  # Altbestand: Konto existiert, Verbindungszeile fehlt
    if logged_in_user_id:
        own = conn.execute(
            "SELECT discord_id FROM discord_connections WHERE user_id = ?", (logged_in_user_id,)
        ).fetchone()
        if owner and owner != logged_in_user_id:
            if own is None:
                return "taken", None
            # Eingeloggt mit einem anderen Discord-Konto: normaler Kontowechsel.
            return "login", owner
        if owner == logged_in_user_id:
            return "login", owner
        if own is None:
            return "link", logged_in_user_id
        # Eingeloggt mit Discord A, jetzt neues Discord B: eigenes, neues Konto.
        return "new", discord_id
    if owner:
        return "login", owner
    return "new", discord_id


def resolve_google_account(conn, google_sub, email, logged_in_user_id):
    """Wie resolve_discord_account, für Google. Eine Google-Kennung -- und auch
    dieselbe E-Mail-Adresse -- darf nur mit EINEM ScrimPass-Konto verbunden sein.
    Rückgabe (outcome, user_id) mit "login" / "link" / "taken" / "new"."""
    row = conn.execute(
        "SELECT user_id FROM google_connections WHERE google_sub = ?", (google_sub,)
    ).fetchone()
    owner = row["user_id"] if row else None
    email_owner = None
    if email:
        erow = conn.execute(
            "SELECT user_id FROM google_connections WHERE lower(email) = lower(?) AND google_sub != ?",
            (email, google_sub),
        ).fetchone()
        email_owner = erow["user_id"] if erow else None
    if logged_in_user_id:
        if owner and owner != logged_in_user_id:
            return "taken", None
        if email_owner and email_owner != logged_in_user_id:
            return "taken", None
        return "link", logged_in_user_id
    if owner:
        return "login", owner
    if email_owner:
        # Dieselbe E-Mail hängt schon an einem anderen Konto: kein zweites anlegen.
        return "taken", None
    return "new", f"google_{google_sub}"


@app.route("/auth/discord/login")
@limiter.limit("10 per minute")  # Login-Start, nicht der OAuth-Rücksprung
def discord_login():
    if not DISCORD_CLIENT_ID or not DISCORD_CLIENT_SECRET:
        return (
            "Discord-App ist noch nicht konfiguriert. Trage DISCORD_CLIENT_ID und "
            "DISCORD_CLIENT_SECRET in der .env-Datei ein (siehe README.md).",
            500,
        )
    state = oauth_new_state()
    params = {
        "client_id": DISCORD_CLIENT_ID,
        "redirect_uri": oauth_redirect_uri(DISCORD_REDIRECT_URI),
        "response_type": "code",
        "scope": "identify",
        "state": state,
    }
    return redirect(f"https://discord.com/oauth2/authorize?{urllib.parse.urlencode(params)}")


@app.route("/auth/discord/callback")
def discord_callback():
    if request.args.get("error"):
        return redirect("/login?error=discord")

    code = request.args.get("code")
    state = request.args.get("state")
    again = oauth_recent_code(code, state)
    if again:
        session.permanent = True
        session["user_id"] = again[0]
        return redirect(again[1])
    if not code or not oauth_state_ok(state):
        app.logger.warning("Discord-Login: state passt nicht (%s)", request.headers.get("User-Agent", "")[:120])
        return redirect("/login?error=discord")

    token_res = outside_lock(
        requests.post,
        "https://discord.com/api/oauth2/token",
        data={
            "client_id": DISCORD_CLIENT_ID,
            "client_secret": DISCORD_CLIENT_SECRET,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": oauth_redirect_uri(DISCORD_REDIRECT_URI),
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=10,
    )
    if token_res.status_code != 200:
        return redirect("/login?error=discord")
    access_token = token_res.json().get("access_token")

    user_res = outside_lock(
        requests.get,
        "https://discord.com/api/users/@me",
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=10,
    )
    if user_res.status_code != 200:
        return redirect("/login?error=discord")
    discord_user = user_res.json()
    discord_id = discord_user["id"]

    conn = get_db()
    outcome, user_id = resolve_discord_account(conn, discord_id, session.get("user_id"))
    if outcome == "taken":
        conn.close()
        return redirect("/?discord=already_linked")
    if outcome == "new":
        # Neues Konto über Discord: users.id == discord_id.
        conn.execute("INSERT OR IGNORE INTO users (id) VALUES (?)", (user_id,))
        assign_random_avatar(conn, user_id)
        discord_name = username_from_discord(conn, discord_user)
        if discord_name:
            conn.execute(
                "UPDATE users SET username = ? WHERE id = ? AND username IS NULL", (discord_name, user_id)
            )
        attach_referral_if_new(conn, user_id, True)
    conn.execute(
        """
        INSERT INTO discord_connections (user_id, discord_id, username, avatar)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            discord_id = excluded.discord_id,
            username = excluded.username,
            avatar = excluded.avatar,
            connected_at = CURRENT_TIMESTAMP
        """,
        (
            user_id,
            discord_id,
            format_discord_username(discord_user),
            discord_user.get("avatar"),
        ),
    )
    conn.commit()
    conn.close()

    session.permanent = True
    session["user_id"] = user_id
    target = "/?discord=connected" if outcome == "link" else "/?login=success"
    oauth_remember_code(code, state, user_id, target)
    response = redirect(target)
    response.delete_cookie(REFERRAL_COOKIE)
    return response


@app.route("/auth/google/login")
@limiter.limit("10 per minute")  # Login-Start, nicht der OAuth-Rücksprung
def google_login():
    if not GOOGLE_CLIENT_ID or not GOOGLE_CLIENT_SECRET:
        return (
            "Google-App ist noch nicht konfiguriert. Trage GOOGLE_CLIENT_ID und "
            "GOOGLE_CLIENT_SECRET in der .env-Datei ein (siehe README.md).",
            500,
        )
    state = oauth_new_state()
    params = {
        "client_id": GOOGLE_CLIENT_ID,
        "redirect_uri": oauth_redirect_uri(GOOGLE_REDIRECT_URI),
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "prompt": "select_account",
    }
    return redirect(f"https://accounts.google.com/o/oauth2/v2/auth?{urllib.parse.urlencode(params)}")


@app.route("/auth/google/callback")
def google_callback():
    if request.args.get("error"):
        return redirect("/login?error=google")

    code = request.args.get("code")
    state = request.args.get("state")
    again = oauth_recent_code(code, state)
    if again:
        session.permanent = True
        session["user_id"] = again[0]
        return redirect(again[1])
    if not code or not oauth_state_ok(state):
        app.logger.warning("Google-Login: state passt nicht (%s)", request.headers.get("User-Agent", "")[:120])
        return redirect("/login?error=google")

    token_res = outside_lock(
        requests.post,
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": GOOGLE_CLIENT_ID,
            "client_secret": GOOGLE_CLIENT_SECRET,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": oauth_redirect_uri(GOOGLE_REDIRECT_URI),
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=10,
    )
    if token_res.status_code != 200:
        return redirect("/login?error=google")
    access_token = token_res.json().get("access_token")

    user_res = outside_lock(
        requests.get,
        "https://www.googleapis.com/oauth2/v3/userinfo",
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=10,
    )
    if user_res.status_code != 200:
        return redirect("/login?error=google")
    google_user = user_res.json()
    google_sub = google_user.get("sub")
    if not google_sub:
        return redirect("/login?error=google")

    conn = get_db()
    already_logged_in_as = session.get("user_id")
    outcome, user_id = resolve_google_account(
        conn, google_sub, google_user.get("email"), already_logged_in_as
    )
    if outcome == "taken":
        conn.close()
        return redirect("/?google=already_linked")
    linking_to_existing_session = outcome == "link"
    if outcome == "new":
        # Weder eingeloggt noch verknüpft: Google wird selbst zur
        # Anmeldemethode, users.id == "google_<sub>", damit keine Kollision
        # mit numerischen Discord-Snowflake-IDs entstehen kann.
        is_new_user = conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone() is None
        conn.execute("INSERT OR IGNORE INTO users (id) VALUES (?)", (user_id,))
        assign_random_avatar(conn, user_id)
        attach_referral_if_new(conn, user_id, is_new_user)

    conn.execute(
        """
        INSERT INTO google_connections (user_id, google_sub, email, name, picture)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            google_sub = excluded.google_sub,
            email = excluded.email,
            name = excluded.name,
            picture = excluded.picture,
            connected_at = CURRENT_TIMESTAMP
        """,
        (
            user_id,
            google_sub,
            google_user.get("email"),
            google_user.get("name"),
            google_user.get("picture"),
        ),
    )
    conn.commit()
    conn.close()

    session.permanent = True
    session["user_id"] = user_id
    target = "/?google=connected" if linking_to_existing_session else "/?login=success"
    oauth_remember_code(code, state, user_id, target)
    response = redirect(target)
    response.delete_cookie(REFERRAL_COOKIE)
    return response


@app.route("/auth/epic/login")
def epic_login():
    if not session.get("user_id"):
        return redirect("/login")
    if not EPIC_CLIENT_ID or not EPIC_CLIENT_SECRET:
        return (
            "Epic-Games-App ist noch nicht konfiguriert. Trage EPIC_CLIENT_ID und "
            "EPIC_CLIENT_SECRET in der .env-Datei ein (siehe README.md).",
            500,
        )
    state = secrets.token_urlsafe(24)
    session["epic_oauth_state"] = state
    params = {
        "client_id": EPIC_CLIENT_ID,
        "redirect_uri": EPIC_REDIRECT_URI,
        "response_type": "code",
        "scope": "basic_profile",
        "state": state,
    }
    return redirect(f"https://www.epicgames.com/id/authorize?{urllib.parse.urlencode(params)}")


@app.route("/auth/epic/callback")
def epic_callback():
    user_id = session.get("user_id")
    if not user_id:
        return redirect("/login")

    if request.args.get("error"):
        return redirect("/?epic=error")

    code = request.args.get("code")
    state = request.args.get("state")
    if not code or not state or state != session.get("epic_oauth_state"):
        return redirect("/?epic=error")
    session.pop("epic_oauth_state", None)

    token_data = {
        "grant_type": "authorization_code",
        "code": code,
    }
    if EPIC_DEPLOYMENT_ID:
        token_data["deployment_id"] = EPIC_DEPLOYMENT_ID

    token_res = outside_lock(
        requests.post,
        "https://api.epicgames.dev/epic/oauth/v2/token",
        data=token_data,
        auth=(EPIC_CLIENT_ID, EPIC_CLIENT_SECRET),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=10,
    )
    if token_res.status_code != 200:
        return redirect("/?epic=error")
    token_json = token_res.json()
    access_token = token_json.get("access_token")
    account_id = token_json.get("account_id")

    display_name = account_id
    account_res = outside_lock(
        requests.get,
        "https://api.epicgames.dev/epic/id/v2/accounts",
        params={"accountId": account_id},
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=10,
    )
    if account_res.status_code == 200:
        accounts = account_res.json()
        if accounts:
            display_name = accounts[0].get("displayName", account_id)

    if not account_id:
        return redirect("/?epic=error")

    conn = get_db()
    outcome = link_epic_account(conn, user_id, account_id, display_name)
    conn.close()
    if outcome in ("taken", "locked"):
        return redirect(f"/?epic={outcome}")
    return redirect("/?epic=connected")


def close_epic_verifications(conn, user_id, status, note=None, reviewer=None):
    """Schließt offene/eingereichte Bestätigungen eines Nutzers und löscht die
    zugehörigen Videos (sie werden nur bis zur Entscheidung aufbewahrt)."""
    rows = conn.execute(
        "SELECT id, video_file FROM epic_verifications WHERE user_id = ? AND status IN ('open', 'pending')",
        (user_id,),
    ).fetchall()
    for r in rows:
        delete_epic_verification_video(r["video_file"])
        conn.execute(
            "UPDATE epic_verifications SET status = ?, video_file = NULL, note = COALESCE(?, note), "
            "reviewed_at = ?, reviewed_by = ? WHERE id = ?",
            (status, note, now_iso(), reviewer, r["id"]),
        )


def delete_epic_verification_video(file_name):
    if not file_name:
        return
    try:
        (EPIC_VERIFY_DIR / file_name).unlink()
    except OSError:
        pass


def link_epic_account(conn, user_id, account_id, display_name, verified=True):
    """Verknüpft ein Epic-Konto mit genau EINEM ScrimPass-Konto.

    verified=True: über den Epic-Login (der Besitz ist damit bewiesen).
    verified=False: vom Spieler selbst eingetragen -- unbestätigt, bis er es vor
    der ersten Auszahlung per Video bestätigt (bzw. später per Login).

    Rückgabe:
      "linked" -- verknüpft (bzw. ein bestehender Eintrag bestätigt),
      "taken"  -- hängt schon an einem anderen Konto (beim Login nur, wenn es
                  dort BESTÄTIGT ist: ein Login schlägt einen eingetippten Eintrag),
      "locked" -- an diesem Konto hängt schon ein anderes Epic-Konto; ändern
                  oder entfernen geht nur über den Support,
      "name_taken" -- (nur beim Eintragen) derselbe Anzeigename hängt schon an
                  einem anderen Konto.
    Wurde der Nutzer geworben, bekommt der Werbende eine dadurch erreichte
    Empfehlungs-Stufe sofort gutgeschrieben (nicht erst beim nächsten Besuch
    seiner Referrals-Seite)."""
    other = conn.execute(
        "SELECT user_id, display_name, verified_at FROM epic_connections "
        "WHERE lower(epic_account_id) = lower(?) AND user_id != ?",
        (account_id, user_id),
    ).fetchone()
    if other and (not verified or other["verified_at"]):
        return "taken"
    current = conn.execute(
        "SELECT epic_account_id FROM epic_connections WHERE user_id = ?", (user_id,)
    ).fetchone()
    current_pending = current is not None and not epic_id_known(current["epic_account_id"])
    if (current is not None and not current_pending
            and current["epic_account_id"].lower() != account_id.lower()):
        return "locked"
    if not verified:
        # Auch derselbe Anzeigename (Groß-/Kleinschreibung egal) darf nur an EINEM
        # Konto hängen, dessen ID schon feststeht. Ein Epic-Login ist davon
        # ausgenommen: er beweist das Konto. Zwei nur mit Namen eingetragene
        # Konten dürfen denselben Namen haben -- zugeordnet wird er dem, dessen
        # SP-Client das Konto in Fortnite nachweist (siehe fill_epic_account_id).
        key = epic_name_key(display_name)
        for row in conn.execute(
            "SELECT epic_account_id, display_name FROM epic_connections WHERE user_id != ?", (user_id,)
        ).fetchall():
            if epic_name_key(row["display_name"]) == key and epic_id_known(row["epic_account_id"]):
                return "name_taken"
    if current_pending:
        # Nur Name eingetragen, noch nichts zugeordnet: einfach ersetzen.
        conn.execute("DELETE FROM epic_connections WHERE user_id = ?", (user_id,))
        close_epic_verifications(conn, user_id, "closed", "Epic-Konto neu eingetragen")
    if other:
        # Der echte Besitzer hat sich per Epic-Login ausgewiesen -- der nur
        # eingetippte Eintrag am fremden Konto weicht.
        conn.execute("DELETE FROM epic_connections WHERE user_id = ?", (other["user_id"],))
        close_epic_verifications(conn, other["user_id"], "closed", "Epic-Konto vom Besitzer per Login übernommen")
        create_notification(
            conn, other["user_id"], "epic_removed", "Epic-Konto entfernt",
            f"„{other['display_name']}“ gehört einem anderen Spieler – bitte trag deinen eigenen Epic-Namen ein.",
            link="profile:connections",
        )
    verified_at = now_iso() if verified else None
    try:
        conn.execute(
            """
            INSERT INTO epic_connections (user_id, epic_account_id, display_name, source, verified_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                -- der Name einer bestätigten Verknüpfung ändert sich nur per Epic-Login
                display_name = CASE WHEN excluded.verified_at IS NOT NULL OR epic_connections.verified_at IS NULL
                                    THEN excluded.display_name ELSE epic_connections.display_name END,
                source = CASE WHEN excluded.verified_at IS NOT NULL THEN excluded.source
                              ELSE epic_connections.source END,
                verified_at = COALESCE(epic_connections.verified_at, excluded.verified_at)
            """,
            (user_id, account_id, display_name, "oauth" if verified else "manual", verified_at),
        )
    except sqlite3.IntegrityError:
        # Gleichzeitiger zweiter Versuch mit demselben Epic-Konto (Unique-Index).
        return "taken"
    if verified:
        # Per Login bestätigt -- ein angefangenes Video-Verfahren ist erledigt.
        close_epic_verifications(conn, user_id, "closed", "Per Epic-Login bestätigt")
    if epic_id_known(account_id):
        drop_pending_name_duplicates(conn, user_id, display_name)
    conn.commit()
    row = conn.execute("SELECT referred_by FROM users WHERE id = ?", (user_id,)).fetchone()
    if row and row["referred_by"]:
        _, qualified = referral_counts(conn, row["referred_by"])
        grant_referral_rewards(conn, row["referred_by"], qualified)
    # Eigenes Epic jetzt verknüpft -> evtl. Willkommensbonus fällig.
    if maybe_grant_welcome(conn, user_id):
        conn.commit()
    return "linked"


@app.route("/api/connections")
@login_required
def api_connections():
    user_id = session.get("user_id")
    discord_data = None
    epic_data = None
    google_data = None
    if user_id:
        conn = get_db()
        row = conn.execute(
            "SELECT discord_id, username FROM discord_connections WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if row:
            discord_data = {
                "connected": True,
                "username": row["username"],
                "discordId": row["discord_id"],
            }
        row = conn.execute(
            "SELECT epic_account_id, display_name, source, verified_at, seen_name FROM epic_connections WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if row:
            epic_data = {
                "connected": True,
                "username": row["display_name"],
                "epicAccountId": public_epic_id(row["epic_account_id"]),
                "idKnown": epic_id_known(row["epic_account_id"]),
                "seenName": (row["seen_name"] if not epic_id_known(row["epic_account_id"]) else None),
                "nameSuggestions": [
                    {"id": s["id"], "name": s["name"], "roundId": s["round_id"]}
                    for s in open_name_suggestions(conn, user_id)
                ] if not epic_id_known(row["epic_account_id"]) else [],
                "source": row["source"],
                "verified": bool(row["verified_at"]),
                "verificationStatus": epic_verification_state(conn, user_id)["status"],
                "changeRequestOpen": epic_change_request_row(conn, user_id) is not None,
            }
        row = conn.execute(
            "SELECT google_sub, COALESCE(name, email, google_sub) AS display FROM google_connections WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if row:
            google_data = {
                "connected": True,
                "username": row["display"],
                # Nur bei einem Konto, das ÜBER Google entstanden ist (kein
                # vorher verknüpftes Discord-Konto), ist Google die einzige
                # Anmeldemethode und darf nicht getrennt werden.
                "isLoginMethod": user_id.startswith("google_"),
            }
        conn.close()
    return jsonify({
        "discord": discord_data, "epic": epic_data, "google": google_data,
        "epicLoginAvailable": EPIC_LOGIN_PUBLIC, "supportEmail": SUPPORT_EMAIL,
    })


@app.route("/api/discord/disconnect", methods=["POST"])
@login_required
def api_discord_disconnect():
    return jsonify({"error": "Discord ist deine Anmeldemethode und kann nicht getrennt werden."}), 400


@app.route("/api/epic/disconnect", methods=["POST"])
@login_required
def api_epic_disconnect():
    # Platzierungen, Gewinne und Auszahlungen hängen am Epic-Konto -- entfernen
    # oder tauschen prüft der Support (Admin: /api/admin/users/<id>/epic/unlink).
    return jsonify({
        "error": "Dein Epic-Konto kann nur über eine Änderungsanfrage geändert oder entfernt werden (Profil → Verbindungen → Änderung anfragen).",
        "code": "epic_support",
    }), 400


@app.route("/api/epic/manual-link", methods=["POST"])
@limiter.limit("20 per hour")
@login_required
def api_epic_manual_link():
    """Epic-Konto selbst eintragen (Konto-ID + Anzeigename), solange der
    Epic-Login nicht für alle freigeschaltet ist. Unbestätigt -- vor der ersten
    Auszahlung per Video zu bestätigen.

    Bewusst OHNE Abfrage bei Epic: Epics Konten-Schnittstelle gibt nur Konten
    heraus, die sich schon einmal per Epic-Login bei ScrimPass angemeldet haben
    (gemessen am 16.11.2026: elf bekannte fremde Konten kamen alle als "nicht
    gefunden" zurück, nur das eigene, per Login verknüpfte Konto wurde gefunden).
    Für neue Spieler lässt sich darüber nichts prüfen -- ein solcher Versuch hat
    vorübergehend jedes neue Konto abgewiesen. Geprüft wird deshalb im Spiel
    (Client/Replay, siehe flag_epic_mismatch) und vor der Auszahlung (Video)."""
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    display_name = " ".join(str(data.get("displayName") or "").split())
    platform = str(data.get("platform") or "").strip().lower()
    platform = platform if platform in ("pc", "playstation", "xbox", "switch", "mobile") else None
    console_name = " ".join(str(data.get("consoleName") or "").split())[:32] or None
    if not 3 <= len(display_name) <= 32:
        return jsonify({"error": "Bitte gib deinen Epic-Anzeigenamen an – so, wie er in Fortnite angezeigt wird (3 bis 32 Zeichen).",
                        "code": "epic_name_invalid"}), 400
    # Die Konto-ID ist freiwillig: ohne sie wird sie beim ersten Match mit dem
    # SP-Client anhand des Namens zugeordnet (siehe fill_epic_account_id).
    if str(data.get("accountId") or "").strip():
        account_id, id_error = parse_epic_account_id(data.get("accountId"), display_name)
        if id_error:
            return jsonify({"error": id_error, "code": "epic_id_invalid"}), 400
    else:
        account_id = new_pending_epic_id()
    conn = get_db()
    outcome = link_epic_account(conn, user_id, account_id, display_name, verified=False)
    if outcome in ("linked", "unchanged") and (platform or "consoleName" in data):
        conn.execute("UPDATE epic_connections SET platform = COALESCE(?, platform), console_name = ? WHERE user_id = ?",
                     (platform, console_name if platform != "pc" else None, user_id))
        conn.commit()
    if outcome == "linked":
        # Neuer bzw. korrigierter Name: offene Spiele neu abgleichen und schon gewertete Turnierspiele
        # der letzten Tage neu werten (Leaderboard, Finalplätze) -- auch Tage später.
        try:
            with _write_lock:
                rescore_after_name_change(conn, user_id, user_recent_tournament_games(conn, user_id))
                conn.commit()
        except Exception:
            app.logger.exception("Neuwertung nach Epic-Änderung von %s fehlgeschlagen", user_id)
            conn.rollback()
    conn.close()
    if outcome == "taken":
        return jsonify({
            "error": "Diese Epic-Konto-ID ist bereits mit einem anderen ScrimPass-Konto verknüpft. Prüf, ob du sie richtig kopiert hast – wenn es wirklich deine ist, schreib uns über den Support.",
            "code": "epic_taken", "accountId": account_id,
        }), 409
    if outcome == "name_taken":
        return jsonify({
            "error": "Dieser Epic-Anzeigename ist bereits mit einem anderen ScrimPass-Konto verknüpft. Prüf die Schreibweise – wenn es wirklich dein Epic-Konto ist, schreib uns über den Support.",
            "code": "epic_name_taken", "accountId": account_id,
        }), 409
    if outcome == "locked":
        return jsonify({
            "error": "Mit deinem Konto ist bereits ein anderes Epic-Konto verknüpft. Ändern geht über eine Änderungsanfrage (Profil → Verbindungen → Änderung anfragen).",
            "code": "epic_support",
        }), 400
    return jsonify({"ok": True, "idKnown": epic_id_known(account_id)})


def epic_name_key(name):
    """Vergleichsschlüssel für Epic-Anzeigenamen: Groß-/Kleinschreibung und
    mehrfache Leerzeichen spielen keine Rolle ("KungFu  RAFI" == "kungfu rafi").
    Leerzeichen selbst bleiben erhalten -- "Pro Gamer" und "ProGamer" können bei
    Epic zwei verschiedene Konten sein.
    Fortnite zeigt ein "!" im Namen als "ǃ" (U+01C3) an, Vollbreite-Zeichen ("ｙｏｑ")
    tippt niemand ab -- beides wird vereinheitlicht (NFKC + ǃ -> !)."""
    text = unicodedata.normalize("NFKC", str(name or "")).replace("\u01c3", "!")
    return " ".join(text.split()).casefold()


EPIC_CHANGE_KINDS = ("name", "id", "both", "remove")


def epic_change_request_row(conn, user_id):
    return conn.execute(
        "SELECT * FROM epic_change_requests WHERE user_id = ? AND status = 'open' ORDER BY id DESC LIMIT 1",
        (user_id,),
    ).fetchone()


@app.route("/api/epic/change-request")
@login_required
def api_epic_change_request_get():
    conn = get_db()
    row = epic_change_request_row(conn, session["user_id"])
    conn.close()
    if not row:
        return jsonify({"request": None})
    return jsonify({"request": {"id": row["id"], "kind": row["kind"], "newEpicId": row["new_epic_id"],
                                "newName": row["new_name"], "createdAt": row["created_at"]}})


@app.route("/api/epic/change-request", methods=["POST"])
@limiter.limit("10 per hour")
@login_required
def api_epic_change_request_create():
    """Spieler bittet um Änderung (oder Entfernen) seines Epic-Kontos -- der
    Admin entscheidet im Admin-Bereich."""
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    kind = data.get("kind")
    if kind not in EPIC_CHANGE_KINDS:
        return jsonify({"error": "Bitte wähle aus, was geändert werden soll."}), 400
    new_name = " ".join(str(data.get("newDisplayName") or "").split()) or None
    message = str(data.get("message") or "").strip()[:500] or None
    new_id = None
    if kind in ("id", "both"):
        new_id, id_error = parse_epic_account_id(data.get("newAccountId"), new_name)
        if id_error:
            return jsonify({"error": id_error, "code": "epic_id_invalid"}), 400
    if kind in ("name", "both") and not (new_name and 3 <= len(new_name) <= 32):
        return jsonify({"error": "Bitte gib den neuen Epic-Anzeigenamen an."}), 400
    if kind == "name":
        new_id = None
    if kind == "id":
        new_name = None
    if kind == "remove":
        new_id = new_name = None
    conn = get_db()
    link = conn.execute(
        "SELECT epic_account_id, display_name FROM epic_connections WHERE user_id = ?", (user_id,)).fetchone()
    if not link:
        conn.close()
        return jsonify({"error": "Du hast noch kein Epic-Konto verknüpft – trag es einfach selbst ein.", "code": "epic_not_linked"}), 400
    if epic_change_request_row(conn, user_id):
        conn.close()
        return jsonify({"error": "Du hast schon eine offene Änderungsanfrage.", "code": "request_open"}), 400
    if new_id and new_id == link["epic_account_id"].lower() and kind == "id":
        conn.close()
        return jsonify({"error": "Das ist bereits deine verknüpfte Epic-Konto-ID."}), 400
    conn.execute(
        "INSERT INTO epic_change_requests (user_id, kind, current_epic_id, current_name, new_epic_id, new_name, message, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (user_id, kind, link["epic_account_id"], link["display_name"], new_id, new_name, message, now_iso()),
    )
    who = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
    for admin_id in ADMIN_USER_IDS:
        create_notification(
            conn, admin_id, "epic_change", "Neue Epic-Änderungsanfrage",
            f"{(who['username'] if who and who['username'] else 'Ein Spieler')} möchte sein Epic-Konto ändern. "
            "Prüfen im Admin-Bereich unter „Epic-Änderungsanfragen“.", link="admin:epic",
        )
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


def epic_verification_state(conn, user_id):
    """Stand der Epic-Bestätigung: none | pending (Video eingereicht) |
    rejected (zuletzt abgelehnt) | approved. Bezieht sich immer auf das
    aktuell verknüpfte Epic-Konto."""
    link = conn.execute(
        "SELECT epic_account_id, display_name, verified_at FROM epic_connections WHERE user_id = ?", (user_id,)
    ).fetchone()
    state = {"linked": bool(link), "verified": bool(link and link["verified_at"]), "status": "none",
             "note": None, "displayName": link["display_name"] if link else None}
    if not link:
        return state
    if link["verified_at"]:
        state["status"] = "approved"
        return state
    row = conn.execute(
        "SELECT status, note FROM epic_verifications WHERE user_id = ? AND lower(epic_account_id) = lower(?) "
        "AND status IN ('pending', 'rejected') ORDER BY id DESC LIMIT 1",
        (user_id, link["epic_account_id"]),
    ).fetchone()
    if row:
        state["status"] = row["status"]
        if row["status"] == "rejected":
            state["note"] = row["note"]
    return state


@app.route("/api/epic/verification")
@login_required
def api_epic_verification():
    conn = get_db()
    state = epic_verification_state(conn, session["user_id"])
    conn.close()
    return jsonify(state)


def _epic_verification_block(state):
    """Warum gerade kein Bestätigungsvideo eingereicht werden kann: (Antwort,
    Statuscode) -- oder None, wenn es geht."""
    if not state["linked"]:
        return {"error": "Trage zuerst dein Epic-Konto ein.", "code": "epic_not_linked"}, 400
    if state["verified"]:
        return {"error": "Dein Epic-Konto ist bereits bestätigt."}, 400
    if state["status"] == "pending":
        return {"error": "Dein Video wird gerade geprüft."}, 400
    return None


def _epic_verification_storage_used():
    total = 0
    try:
        for f in EPIC_VERIFY_DIR.iterdir():
            if f.is_file():
                total += f.stat().st_size
    except OSError:
        pass
    return total


def _epic_video_storage_full():
    return jsonify({
        "error": "Der Speicher für Videos ist gerade voll. Gib bitte stattdessen einen Link zu deinem Video an.",
        "code": "storage_full",
    }), 507


def cleanup_orphan_verification_videos():
    """Nach einem Neustart: Videodateien ohne Eintrag entfernen (Reste eines
    Abbruchs mitten im Hochladen). Nur ältere Dateien -- ein Upload, der gerade
    läuft, hat seinen Eintrag noch nicht."""
    try:
        conn = get_db()
        known = {r["video_file"] for r in conn.execute(
            "SELECT video_file FROM epic_verifications WHERE video_file IS NOT NULL").fetchall()}
        conn.close()
        cutoff = time.time() - 15 * 60
        for f in EPIC_VERIFY_DIR.iterdir():
            if f.is_file() and f.name not in known and f.stat().st_mtime < cutoff:
                f.unlink()
    except (OSError, sqlite3.Error):
        pass


@app.route("/api/epic/verification", methods=["POST"])
@limiter.limit("10 per hour")
@login_required
def api_epic_verification_submit():
    """Bestätigungsvideo hochladen (oder einen Link dazu angeben). Läuft als
    Upload-Endpunkt ohne Anfrage-Sperre; die Datenbank-Schritte nehmen sie selbst."""
    user_id = session["user_id"]
    # Erst prüfen, ob überhaupt eingereicht werden darf und ob Platz ist -- BEVOR
    # die (große) Datei angenommen wird.
    conn = get_db()
    try:
        blocked = _epic_verification_block(epic_verification_state(conn, user_id))
    finally:
        conn.close()
    if blocked:
        return jsonify(blocked[0]), blocked[1]
    size = request.content_length or 0
    if size > EPIC_VERIFY_MAX_BYTES + 1024 * 1024:
        return jsonify({"error": f"Das Video ist zu groß (höchstens {EPIC_VERIFY_MAX_BYTES // (1024 * 1024)} MB). Kürze es oder gib stattdessen einen Link an."}), 413
    # Ab dieser Größe steckt eine Datei in der Anfrage (ein Link allein ist winzig).
    if size > 64 * 1024 and (
            _epic_verification_storage_used() + size > EPIC_VERIFY_TOTAL_BYTES or not make_room_for_upload(size)):
        return _epic_video_storage_full()
    video = request.files.get("video")
    link = (request.form.get("link") or "").strip()
    has_file = bool(video and video.filename)
    if not has_file and not link:
        return jsonify({"error": "Lade dein Video hoch oder gib einen Link dazu an."}), 400
    if link and (not link.lower().startswith("https://") or len(link) > 500 or any(c.isspace() for c in link)):
        return jsonify({"error": "Bitte gib einen gültigen https-Link zu deinem Video an."}), 400
    ext = ""
    if has_file:
        ext = video.filename.rsplit(".", 1)[-1].lower() if "." in video.filename else ""
        if ext not in ALLOWED_VIDEO_EXTENSIONS:
            return jsonify({"error": "Erlaubt sind Videos als MP4, MOV, WEBM oder MKV."}), 400

    # Datei zuerst (ohne Sperre) ablegen -- das Kopieren großer Videos soll
    # niemanden aufhalten.
    file_name = None
    if has_file:
        file_name = f"{secrets.token_hex(16)}.{ext}"
        try:
            video.save(EPIC_VERIFY_DIR / file_name)
            too_big = (EPIC_VERIFY_DIR / file_name).stat().st_size > EPIC_VERIFY_MAX_BYTES
        except OSError:
            delete_epic_verification_video(file_name)
            return _epic_video_storage_full()
        if too_big:
            delete_epic_verification_video(file_name)
            return jsonify({"error": f"Das Video ist zu groß (höchstens {EPIC_VERIFY_MAX_BYTES // (1024 * 1024)} MB)."}), 413

    with _write_lock:
        conn = get_db()
        state = epic_verification_state(conn, user_id)
        blocked = _epic_verification_block(state)     # hat sich inzwischen etwas geändert?
        if blocked:
            conn.close()
            delete_epic_verification_video(file_name)
            return jsonify(blocked[0]), blocked[1]
        epic_id = conn.execute(
            "SELECT epic_account_id FROM epic_connections WHERE user_id = ?", (user_id,)).fetchone()["epic_account_id"]
        conn.execute(
            "INSERT INTO epic_verifications (user_id, epic_account_id, code, status, video_file, video_link, created_at, submitted_at) "
            "VALUES (?, ?, '', 'pending', ?, ?, ?, ?)",
            (user_id, epic_id, file_name, link or None, now_iso(), now_iso()),
        )
        # Die Admins erfahren es über die Glocke -- sonst wartet eine Auszahlung unbemerkt.
        who = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
        for admin_id in ADMIN_USER_IDS:
            create_notification(
                conn, admin_id, "epic_review", "Neues Bestätigungsvideo",
                f"{(who['username'] if who and who['username'] else 'Ein Spieler')} hat ein Video zur "
                "Epic-Bestätigung eingereicht. Prüfen im Admin-Bereich unter „Epic-Bestätigungen“.", link="admin:epic",
        )
        conn.commit()
        state = epic_verification_state(conn, user_id)
        conn.close()
    return jsonify(state)


@app.route("/api/google/disconnect", methods=["POST"])
@login_required
def api_google_disconnect():
    user_id = session["user_id"]
    if user_id.startswith("google_"):
        return jsonify({"error": "Google ist deine Anmeldemethode und kann nicht getrennt werden."}), 400
    conn = get_db()
    conn.execute("DELETE FROM google_connections WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


AVATAR_IDS = {
    "phantom", "ninja", "soldier", "gamer", "cyber", "scout", "pilot", "reaper",
    "assassin", "knight", "berserker", "alien", "wizard", "streamer",
    "samurai", "detective", "astronaut", "viking", "robot", "skeleton",
    "demon", "medic", "sniper", "king",
}


def assign_random_avatar(conn, user_id):
    """Gibt einem Konto ohne Profilbild ein zufälliges aus der Auswahl."""
    avatar_id = secrets.choice(sorted(AVATAR_IDS))
    conn.execute(
        "UPDATE users SET avatar_id = ? WHERE id = ? AND avatar_id IS NULL", (avatar_id, user_id)
    )
    row = conn.execute("SELECT avatar_id FROM users WHERE id = ?", (user_id,)).fetchone()
    return row["avatar_id"] if row else None


@app.route("/api/profile")
@login_required
def api_profile():
    user_id = session["user_id"]
    conn = get_db()
    username = get_or_create_username(conn, user_id)
    credits = get_credits(conn, user_id)
    free_credits = get_free_credits(conn, user_id)
    snipes = get_snipes(conn, user_id)
    guthaben_cents = get_guthaben_cents(conn, user_id)
    avatar_id = assign_random_avatar(conn, user_id)  # Altkonten ohne Bild bekommen eins
    welcome_row = conn.execute("SELECT welcome_credits, welcome_frozen FROM users WHERE id = ?", (user_id,)).fetchone()
    welcome_plan_rounds = min(count_welcome_plan_rounds(conn, user_id), WELCOME_PLAN_ROUNDS_NEEDED)
    google_row = conn.execute("SELECT email FROM google_connections WHERE user_id = ?", (user_id,)).fetchone()
    epic_row = conn.execute("SELECT platform, console_name FROM epic_connections WHERE user_id = ?", (user_id,)).fetchone()
    streamer = is_streamer(conn, user_id)
    conn.commit()
    conn.close()
    return jsonify({
        "isStreamer": streamer,
        "platform": epic_row["platform"] if epic_row else None,
        "consoleName": epic_row["console_name"] if epic_row else None,
        "userId": user_id,
        "username": username,
        "credits": credits,
        "freeCredits": free_credits,
        "snipes": snipes,
        "guthabenCents": guthaben_cents,
        "isAdmin": user_id in ADMIN_USER_IDS,
        "avatarId": avatar_id,
        # Nur die E-Mail aus der Google-Anmeldung; reine Discord-Konten haben keine.
        "email": google_row["email"] if google_row else None,
        "welcomeCredits": welcome_row["welcome_credits"] if welcome_row else 0,
        "welcomeFrozen": welcome_row["welcome_frozen"] if welcome_row else 0,
        "welcomePlanRounds": welcome_plan_rounds,
        "welcomePlanRoundsNeeded": WELCOME_PLAN_ROUNDS_NEEDED,
    })


@app.route("/api/match-history")
@login_required
def api_match_history():
    """Nur wirklich gespielte Runden: bereits ABGESCHLOSSENE Runden, in denen
    der Nutzer als Teilnehmer akzeptiert war. Offene/stornierte Runden zählen
    nicht als "gespielt". Sieg/Niederlage ist bewusst simpel definiert: Sieg,
    wenn irgendein Preisgeld gewonnen wurde (credits_won > 0), sonst
    Niederlage -- unabhängig von der genauen Platzierung. Filterung/Sortierung
    passiert komplett im Frontend, hier kommt die volle Historie."""
    user_id = session["user_id"]
    conn = get_db()
    rows = conn.execute(
        """
        SELECT scrim_rounds.*, scrim_rounds.id AS round_id,
               scrim_participants.placement, scrim_participants.credits_won,
               scrim_participants.entry_paid
        FROM scrim_participants
        JOIN scrim_rounds ON scrim_rounds.id = scrim_participants.round_id
        WHERE scrim_participants.user_id = ? AND scrim_participants.status = 'accepted'
          AND scrim_rounds.status = 'completed'
        ORDER BY scrim_rounds.starts_at DESC
        """,
        (user_id,),
    ).fetchall()
    # Nur Spiele, in denen man wirklich mitgespielt hat: mit Platzierung oder laut Replay in der Lobby
    epic = conn.execute("SELECT epic_account_id FROM epic_connections WHERE user_id = ?", (user_id,)).fetchone()
    eid = (epic["epic_account_id"] or "").lower() if epic else ""
    in_lobby = {r["round_id"] for r in conn.execute(
        "SELECT round_id FROM round_lobby_players WHERE lower(epic_id) = ?", (eid,))} if eid else set()
    finalist_games = {r["round_id"] for r in conn.execute(
        "SELECT round_id, user_ids FROM tournament_qualifications").fetchall() if user_id in json.loads(r["user_ids"])}
    matches = []
    for r in rows:
        if r["placement"] is None and r["round_id"] not in in_lobby:
            continue
        credits_won = r["credits_won"] or 0
        matches.append({
            "roundId": r["round_id"], "mode": r["mode"], "teamSize": r["team_size"], "title": round_display_name(r),
            "qualified": r["round_id"] in finalist_games,
            "region": r["region"], "startsAt": r["starts_at"], "completedAt": r["completed_at"],
            "placement": r["placement"], "creditsWon": credits_won,
            "entryFee": r["entry_fee"], "entryPaid": bool(r["entry_paid"]),
            "win": credits_won > 0 or r["round_id"] in finalist_games,
        })
    conn.close()
    return jsonify({"matches": matches})


def compute_player_stats(conn, user_id):
    """Spielerstatistiken -- ausschließlich aus tatsächlich abgeschlossenen
    Runden berechnet, gleiche Sieg/Niederlage-Definition wie
    /api/match-history (Preisgeld > 0 = Sieg)."""
    rows = conn.execute(
        """
        SELECT scrim_rounds.completed_at, scrim_participants.placement,
               scrim_participants.credits_won, scrim_participants.entry_paid,
               scrim_rounds.entry_fee
        FROM scrim_participants
        JOIN scrim_rounds ON scrim_rounds.id = scrim_participants.round_id
        WHERE scrim_participants.user_id = ? AND scrim_participants.status = 'accepted'
          AND scrim_rounds.status = 'completed'
        ORDER BY scrim_rounds.completed_at ASC
        """,
        (user_id,),
    ).fetchall()

    matches_total = len(rows)
    wins = 0
    total_won = 0
    total_staked = 0
    round_wins = 0
    paid_winnings = 0
    best_streak = 0
    running_streak = 0
    for r in rows:
        credits_won = r["credits_won"] or 0
        if credits_won > 0:
            wins += 1
            running_streak += 1
            best_streak = max(best_streak, running_streak)
        else:
            running_streak = 0
        total_won += credits_won
        if r["entry_paid"]:
            total_staked += r["entry_fee"] or 0
            paid_winnings += credits_won
        if r["placement"] == 1:
            round_wins += 1
    current_streak = running_streak
    losses = matches_total - wins
    win_rate = round(wins / matches_total * 100, 1) if matches_total else 0.0
    net_profit = total_won - total_staked
    avg_won = round(total_won / matches_total, 1) if matches_total else 0.0
    avg_profit = round(net_profit / matches_total, 1) if matches_total else 0.0

    # Rang: Netto-Gewinn (Preisgeld minus Einsatz) über alle Nutzer mit
    # mindestens einer abgeschlossenen Runde, absteigend sortiert. Bei
    # Gleichstand teilen sich Spieler denselben Platz.
    all_rows = conn.execute(
        """
        SELECT scrim_participants.user_id, scrim_participants.credits_won,
               scrim_participants.entry_paid, scrim_rounds.entry_fee
        FROM scrim_participants
        JOIN scrim_rounds ON scrim_rounds.id = scrim_participants.round_id
        WHERE scrim_participants.status = 'accepted' AND scrim_rounds.status = 'completed'
        """
    ).fetchall()
    profit_by_user = {}
    for r in all_rows:
        uid = r["user_id"]
        credits_won = r["credits_won"] or 0
        staked = (r["entry_fee"] or 0) if r["entry_paid"] else 0
        profit_by_user[uid] = profit_by_user.get(uid, 0) + credits_won - staked
    rank = None
    if user_id in profit_by_user:
        my_profit = profit_by_user[user_id]
        rank = sum(1 for v in profit_by_user.values() if v > my_profit) + 1

    user_row = conn.execute("SELECT created_at FROM users WHERE id = ?", (user_id,)).fetchone()

    return {
        "matchesTotal": matches_total,
        "wins": wins,
        "losses": losses,
        "winRatePct": win_rate,
        "bestStreak": best_streak,
        "currentStreak": current_streak,
        "totalWon": total_won,
        "totalStaked": total_staked,
        "netProfit": net_profit,
        "avgWonPerMatch": avg_won,
        "avgProfitPerMatch": avg_profit,
        "roundWins": round_wins,
        "paidWinnings": paid_winnings,
        "rank": rank,
        "totalRankedPlayers": len(profit_by_user),
        "memberSince": user_row["created_at"] if user_row else None,
    }


@app.route("/api/stats")
@login_required
def api_stats():
    """Eigene Statistiken fürs Statistik-Fenster (Avatar-Menü)."""
    conn = get_db()
    stats = compute_player_stats(conn, session["user_id"])
    conn.close()
    return jsonify(stats)


@app.route("/api/players/<player_id>/stats")
@login_required
def api_player_stats(player_id):
    """Statistiken eines anderen Spielers -- nur nach Freischaltung mit
    SNIPE_COST_PLAYER_STATS Snipes (eigene sind immer sichtbar). Ohne
    Freischaltung kommen nur Name und Profilbild zurück."""
    user_id = session["user_id"]
    conn = get_db()
    target = conn.execute("SELECT id, username, avatar_id FROM users WHERE id = ?", (player_id,)).fetchone()
    if not target:
        conn.close()
        return jsonify({"error": "Spieler nicht gefunden."}), 404
    unlocked = True          # früher nur mit Snipe -- jetzt für alle frei
    result = {
        "userId": target["id"], "username": target["username"] or "Unbekannter Spieler",
        "avatarId": target["avatar_id"], "unlocked": unlocked, "cost": SNIPE_COST_PLAYER_STATS,
        "snipes": get_snipes(conn, user_id),
        "stats": compute_player_stats(conn, player_id) if unlocked else None,
    }
    conn.close()
    return jsonify(result)


@app.route("/api/players/<player_id>/unlock-stats", methods=["POST"])
@login_required
def api_player_unlock_stats(player_id):
    user_id = session["user_id"]
    conn = get_db()
    if not conn.execute("SELECT 1 FROM users WHERE id = ?", (player_id,)).fetchone():
        conn.close()
        return jsonify({"error": "Spieler nicht gefunden."}), 404
    conn.commit()            # nichts mehr zu bezahlen -- Statistiken sind frei
    snipes = get_snipes(conn, user_id)
    conn.close()
    return jsonify({"ok": True, "snipes": snipes})


@app.route("/api/matches/<int:round_id>/unlock-players", methods=["POST"])
@login_required
def api_matches_unlock_players(round_id):
    user_id = session["user_id"]
    conn = get_db()
    round_row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not round_row:
        conn.close()
        return jsonify({"error": "Runde nicht gefunden."}), 404
    player_count = conn.execute(
        "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ?", (round_id,)
    ).fetchone()["c"]
    conn.commit()            # nichts mehr zu bezahlen -- die Spielerliste ist frei
    snipes = get_snipes(conn, user_id)
    conn.close()
    return jsonify({"ok": True, "snipes": snipes})


@app.route("/api/profile/avatar", methods=["POST"])
@login_required
def api_profile_avatar():
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    avatar_id = data.get("avatarId")
    if avatar_id not in AVATAR_IDS:
        return jsonify({"error": "Ungültiges Profilbild."}), 400
    conn = get_db()
    conn.execute("UPDATE users SET avatar_id = ? WHERE id = ?", (avatar_id, user_id))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "avatarId": avatar_id})


@app.route("/api/profile", methods=["POST"])
@login_required
def api_profile_update():
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    if not USERNAME_RE.match(username):
        return jsonify({"error": "Anzeigename muss 3-20 Zeichen sein (Buchstaben, Zahlen, _)."}), 400
    if reserved_username(username):
        return jsonify({"error": "Dieser Anzeigename ist reserviert."}), 400

    conn = get_db()
    existing = conn.execute(
        "SELECT id FROM users WHERE username = ? COLLATE NOCASE AND id != ?",
        (username, user_id),
    ).fetchone()
    if existing:
        conn.close()
        return jsonify({"error": "Dieser Anzeigename ist bereits vergeben."}), 409

    conn.execute("UPDATE users SET username = ? WHERE id = ?", (username, user_id))
    conn.commit()
    conn.close()
    return jsonify({"username": username})


@app.route("/api/players/search")
@limiter.limit("30 per minute")  # Autocomplete, kein Grund für hohe Frequenz
@login_required
def api_players_search():
    user_id = session["user_id"]
    query = (request.args.get("q") or "").strip()
    if len(query) < 2:
        return jsonify({"players": []})

    conn = get_db()
    # Auch über den Epic-Namen findbar -- den kennt man von seinem Mate meist eher.
    rows = conn.execute(
        """
        SELECT users.id, users.username, ec.display_name AS epic_name FROM users
        LEFT JOIN epic_connections ec ON ec.user_id = users.id
        WHERE (users.username LIKE ? OR ec.display_name LIKE ?) AND users.id != ? AND users.username IS NOT NULL
          AND users.id NOT LIKE 'deleted\\_%' ESCAPE '\\'
        ORDER BY (LOWER(users.username) = LOWER(?) OR LOWER(COALESCE(ec.display_name, '')) = LOWER(?)) DESC,
                 users.username ASC
        LIMIT 20
        """,
        (f"%{query}%", f"%{query}%", user_id, query, query),
    ).fetchall()
    conn.close()
    return jsonify({"players": [{"id": r["id"], "username": r["username"],
                                 "epicName": r["epic_name"] if r["epic_name"] and not str(r["epic_name"]).startswith("pending-") else None}
                                for r in rows]})


@app.route("/api/players/mates")
@login_required
def api_players_mates():
    """Vorschläge zum Einladen: Spieler, mit denen man schon im Team war (neueste zuerst)."""
    user_id = session["user_id"]
    conn = get_db()
    rows = conn.execute(
        """
        SELECT u.id, u.username, ec.display_name AS epic_name, MAX(other.joined_at) AS last
        FROM team_members mine
        JOIN team_members other ON other.team_id = mine.team_id AND other.user_id != mine.user_id
        JOIN users u ON u.id = other.user_id
        LEFT JOIN epic_connections ec ON ec.user_id = u.id
        WHERE mine.user_id = ? AND u.username IS NOT NULL
        GROUP BY u.id ORDER BY last DESC LIMIT 8
        """, (user_id,)).fetchall()
    conn.close()
    return jsonify({"players": [{"id": r["id"], "username": r["username"],
                                 "epicName": r["epic_name"] if r["epic_name"] and not str(r["epic_name"]).startswith("pending-") else None}
                                for r in rows]})


@app.route("/api/teams")
@login_required
def api_teams_list():
    user_id = session["user_id"]
    conn = get_db()
    rows = conn.execute(
        """
        SELECT teams.* FROM teams
        JOIN team_members ON team_members.team_id = teams.id
        WHERE team_members.user_id = ? AND teams.round_scope IS NULL
        ORDER BY teams.created_at ASC
        """,
        (user_id,),
    ).fetchall()
    teams = [serialize_team(conn, row, user_id) for row in rows]
    conn.close()
    return jsonify({"teams": teams})


@app.route("/api/teams", methods=["POST"])
@login_required
def api_teams_create():
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    icon = (data.get("icon") or "🛡️").strip() or "🛡️"
    size = data.get("size")

    if not name or len(name) > 25:
        return jsonify({"error": "Bitte gib einen gültigen Teamnamen ein (max. 25 Zeichen)."}), 400
    if size not in (2, 3, 4):
        return jsonify({"error": "Ungültige Teamgröße."}), 400

    conn = get_db()
    inviter_username = get_or_create_username(conn, user_id)
    cur = conn.execute(
        "INSERT INTO teams (name, icon, size, owner_id) VALUES (?, ?, ?, ?)",
        (name, icon, size, user_id),
    )
    team_id = cur.lastrowid
    conn.execute(
        "INSERT INTO team_members (team_id, user_id) VALUES (?, ?)",
        (team_id, user_id),
    )
    conn.commit()

    invite_usernames = data.get("inviteUsernames") or []
    invited = []
    failed = []
    for raw_username in invite_usernames:
        target_username = (raw_username or "").strip()
        target = conn.execute(
            "SELECT id FROM users WHERE username = ? COLLATE NOCASE",
            (target_username,),
        ).fetchone()
        if not target or target["id"] == user_id:
            failed.append(target_username)
            continue
        conn.execute(
            "INSERT INTO team_invites (team_id, invited_user_id, invited_by) VALUES (?, ?, ?)",
            (team_id, target["id"], user_id),
        )
        create_notification(
            conn, target["id"], "team_invite", "Team-Einladung",
            f"{inviter_username} hat dich zu \"{name}\" eingeladen.",
        )
        invited.append(target_username)
    conn.commit()

    team_row = conn.execute("SELECT * FROM teams WHERE id = ?", (team_id,)).fetchone()
    team = serialize_team(conn, team_row, user_id)
    conn.close()
    return jsonify({"team": team, "invited": invited, "failed": failed})


@app.route("/api/teams/<int:team_id>/invite", methods=["POST"])
@login_required
def api_teams_invite(team_id):
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    target_username = (data.get("username") or "").strip()

    conn = get_db()
    team_row = conn.execute("SELECT * FROM teams WHERE id = ?", (team_id,)).fetchone()
    if not team_row:
        conn.close()
        return jsonify({"error": "Team nicht gefunden."}), 404
    if team_row["owner_id"] != user_id:
        conn.close()
        return jsonify({"error": "Nur der Team-Owner kann Spieler einladen."}), 403

    member_count = conn.execute(
        "SELECT COUNT(*) AS c FROM team_members WHERE team_id = ?", (team_id,)
    ).fetchone()["c"]
    if member_count >= team_row["size"]:
        conn.close()
        return jsonify({"error": "Team ist bereits voll."}), 400

    target = conn.execute(
        "SELECT id FROM users WHERE username = ? COLLATE NOCASE", (target_username,)
    ).fetchone()
    if not target:
        conn.close()
        return jsonify({"error": "Spieler nicht gefunden."}), 404
    if target["id"] == user_id:
        conn.close()
        return jsonify({"error": "Du kannst dich nicht selbst einladen."}), 400

    already_member = conn.execute(
        "SELECT 1 FROM team_members WHERE team_id = ? AND user_id = ?",
        (team_id, target["id"]),
    ).fetchone()
    if already_member:
        conn.close()
        return jsonify({"error": "Spieler ist bereits im Team."}), 400

    already_invited = conn.execute(
        "SELECT 1 FROM team_invites WHERE team_id = ? AND invited_user_id = ?",
        (team_id, target["id"]),
    ).fetchone()
    if already_invited:
        conn.close()
        return jsonify({"error": "Einladung wurde bereits gesendet."}), 400

    conn.execute(
        "INSERT INTO team_invites (team_id, invited_user_id, invited_by) VALUES (?, ?, ?)",
        (team_id, target["id"], user_id),
    )
    inviter_username = get_or_create_username(conn, user_id)
    create_notification(
        conn, target["id"], "team_invite", "Team-Einladung",
        f"{inviter_username} hat dich zu \"{team_row['name']}\" eingeladen.",
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


TEAM_LOCKED_ERROR = (
    "Dein Team ist für eine offene Runde angemeldet. Änderungen sind erst möglich, "
    "wenn die Runde vorbei ist."
)


def team_in_open_round(conn, team_id):
    """Ist das Team für eine noch offene Runde gemeldet? Dann darf sich die
    Besetzung nicht ändern -- sonst stünden Ex-Mitglieder weiter in der Runde."""
    return conn.execute(
        "SELECT 1 FROM scrim_participants sp JOIN scrim_rounds r ON r.id = sp.round_id "
        "WHERE sp.team_id = ? AND r.status = 'open' LIMIT 1",
        (team_id,),
    ).fetchone() is not None


@app.route("/api/teams/<int:team_id>/leave", methods=["POST"])
@login_required
def api_teams_leave(team_id):
    user_id = session["user_id"]
    conn = get_db()
    team_row = conn.execute("SELECT * FROM teams WHERE id = ?", (team_id,)).fetchone()
    if not team_row:
        conn.close()
        return jsonify({"error": "Team nicht gefunden."}), 404

    if team_row["owner_id"] == user_id:
        conn.close()
        return jsonify({"error": "Als Team-Owner kannst du das Team nur auflösen."}), 400
    if team_in_open_round(conn, team_id):
        conn.close()
        return jsonify({"error": TEAM_LOCKED_ERROR, "code": "team_in_open_round"}), 400

    conn.execute(
        "DELETE FROM team_members WHERE team_id = ? AND user_id = ?", (team_id, user_id)
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/teams/<int:team_id>/members/<member_id>", methods=["DELETE"])
@login_required
def api_teams_remove_member(team_id, member_id):
    """Der Owner entfernt ein Mitglied (nicht sich selbst — dafür gibt es
    /leave bzw. /delete, um das Team komplett aufzulösen)."""
    user_id = session["user_id"]
    conn = get_db()
    team_row = conn.execute("SELECT * FROM teams WHERE id = ?", (team_id,)).fetchone()
    if not team_row:
        conn.close()
        return jsonify({"error": "Team nicht gefunden."}), 404
    if team_row["owner_id"] != user_id:
        conn.close()
        return jsonify({"error": "Nur der Team-Owner kann Mitglieder entfernen."}), 403
    if member_id == user_id:
        conn.close()
        return jsonify({"error": "Als Owner kannst du dich nicht selbst entfernen — löse das Team stattdessen auf."}), 400

    member_row = conn.execute(
        "SELECT 1 FROM team_members WHERE team_id = ? AND user_id = ?", (team_id, member_id)
    ).fetchone()
    if not member_row:
        conn.close()
        return jsonify({"error": "Mitglied nicht gefunden."}), 404
    if team_in_open_round(conn, team_id):
        conn.close()
        return jsonify({"error": TEAM_LOCKED_ERROR, "code": "team_in_open_round"}), 400

    conn.execute("DELETE FROM team_members WHERE team_id = ? AND user_id = ?", (team_id, member_id))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/teams/<int:team_id>", methods=["DELETE"])
@login_required
def api_teams_delete(team_id):
    user_id = session["user_id"]
    conn = get_db()
    team_row = conn.execute("SELECT * FROM teams WHERE id = ?", (team_id,)).fetchone()
    if not team_row:
        conn.close()
        return jsonify({"error": "Team nicht gefunden."}), 404
    if team_row["owner_id"] != user_id:
        conn.close()
        return jsonify({"error": "Nur der Team-Owner kann das Team auflösen."}), 403
    if team_in_open_round(conn, team_id):
        conn.close()
        return jsonify({"error": TEAM_LOCKED_ERROR, "code": "team_in_open_round"}), 400

    conn.execute("DELETE FROM team_invites WHERE team_id = ?", (team_id,))
    conn.execute("DELETE FROM team_members WHERE team_id = ?", (team_id,))
    conn.execute("DELETE FROM teams WHERE id = ?", (team_id,))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/invites")
@login_required
def api_invites_list():
    user_id = session["user_id"]
    conn = get_db()
    rows = conn.execute(
        """
        SELECT team_invites.id AS invite_id, teams.id AS team_id, teams.name AS team_name,
               teams.icon AS team_icon, users.username AS invited_by_username
        FROM team_invites
        JOIN teams ON teams.id = team_invites.team_id
        JOIN users ON users.id = team_invites.invited_by
        WHERE team_invites.invited_user_id = ?
        ORDER BY team_invites.created_at ASC
        """,
        (user_id,),
    ).fetchall()
    conn.close()
    return jsonify(
        {
            "invites": [
                {
                    "id": r["invite_id"],
                    "teamId": r["team_id"],
                    "teamName": r["team_name"],
                    "teamIcon": r["team_icon"],
                    "invitedBy": r["invited_by_username"],
                }
                for r in rows
            ]
        }
    )


@app.route("/api/invites/<int:invite_id>/accept", methods=["POST"])
@login_required
def api_invites_accept(invite_id):
    user_id = session["user_id"]
    conn = get_db()
    invite = conn.execute(
        "SELECT * FROM team_invites WHERE id = ? AND invited_user_id = ?",
        (invite_id, user_id),
    ).fetchone()
    if not invite:
        conn.close()
        return jsonify({"error": "Einladung nicht gefunden."}), 404

    team_row = conn.execute("SELECT * FROM teams WHERE id = ?", (invite["team_id"],)).fetchone()
    if not team_row:
        conn.execute("DELETE FROM team_invites WHERE id = ?", (invite_id,))
        conn.commit()
        conn.close()
        return jsonify({"error": "Team existiert nicht mehr."}), 404

    member_count = conn.execute(
        "SELECT COUNT(*) AS c FROM team_members WHERE team_id = ?", (team_row["id"],)
    ).fetchone()["c"]
    if member_count >= team_row["size"]:
        conn.close()
        return jsonify({"error": "Team ist bereits voll."}), 400

    conn.execute(
        "INSERT OR IGNORE INTO team_members (team_id, user_id) VALUES (?, ?)",
        (team_row["id"], user_id),
    )
    conn.execute("DELETE FROM team_invites WHERE id = ?", (invite_id,))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/invites/<int:invite_id>/decline", methods=["POST"])
@login_required
def api_invites_decline(invite_id):
    user_id = session["user_id"]
    conn = get_db()
    invite = conn.execute(
        "SELECT * FROM team_invites WHERE id = ? AND invited_user_id = ?",
        (invite_id, user_id),
    ).fetchone()
    if not invite:
        conn.close()
        return jsonify({"error": "Einladung nicht gefunden."}), 404
    conn.execute("DELETE FROM team_invites WHERE id = ?", (invite_id,))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# Glocke oben rechts: Benachrichtigungen (Team-Einladungen, Auszahlungen,
# Admin-Ankündigungen). Das Web-Frontend fragt /api/notifications alle paar
# Sekunden ab (kein Websocket/SSE-Server vorhanden) und zeigt neue Einträge
# zusätzlich als Toast an -- siehe pollNotifications() in index.html.
# ---------------------------------------------------------------------------

ACCOUNT_DELETE_CONFIRM_WORD = "LÖSCHEN"
# Bestätigungswörter (die Seite gibt es auf Deutsch und Englisch).
ACCOUNT_DELETE_CONFIRM_WORDS = {"LÖSCHEN", "DELETE"}


@app.route("/api/account/delete", methods=["POST"])
@login_required
def api_account_delete():
    """Selbst-Löschung des Kontos (DSGVO Art. 17). Persönliche Daten (Verbindungen,
    Bankdaten, Tokens, Benachrichtigungen, Teams ...) werden entfernt; Buchungen,
    Käufe und Rundenergebnisse bleiben aus buchhalterischen Gründen und weil sie
    andere Spieler betreffen, werden aber auf ein anonymes Platzhalter-Konto
    umgehängt -- so lässt sich dieselbe Discord-/Google-Anmeldung später ganz neu
    registrieren, ohne alte Guthaben oder Käufe wieder zu erben."""
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    if str(data.get("confirm") or "").strip().upper() not in ACCOUNT_DELETE_CONFIRM_WORDS:
        return jsonify({"error": f"Bitte gib zur Bestätigung „{ACCOUNT_DELETE_CONFIRM_WORD}“ ein."}), 400
    if user_id in ADMIN_USER_IDS:
        return jsonify({"error": "Admin-Konten können hier nicht gelöscht werden."}), 400

    conn = get_db()
    open_round = conn.execute(
        "SELECT 1 FROM scrim_participants sp JOIN scrim_rounds r ON r.id = sp.round_id "
        "WHERE sp.user_id = ? AND r.status = 'open' AND sp.status IN ('accepted', 'pending')",
        (user_id,),
    ).fetchone()
    if open_round:
        conn.close()
        return jsonify({"error": "Du bist noch für eine offene Runde angemeldet. Warte, bis sie beendet ist, und versuche es dann erneut."}), 400
    pending_payout = conn.execute(
        "SELECT 1 FROM payout_requests WHERE user_id = ? AND status = 'pending'", (user_id,)
    ).fetchone()
    if pending_payout:
        conn.close()
        return jsonify({"error": "Es läuft noch eine Auszahlungsanfrage. Bitte warte, bis sie bearbeitet wurde."}), 400

    tombstone = f"deleted_{secrets.token_hex(6)}"
    conn.execute("INSERT INTO users (id, username) VALUES (?, ?)", (tombstone, f"Gelöscht-{secrets.token_hex(3)}"))

    # Eigene Teams auflösen, aus fremden austreten.
    owned = [r["id"] for r in conn.execute("SELECT id FROM teams WHERE owner_id = ?", (user_id,)).fetchall()]
    for team_id in owned:
        conn.execute("DELETE FROM team_members WHERE team_id = ?", (team_id,))
        conn.execute("DELETE FROM team_invites WHERE team_id = ?", (team_id,))
        conn.execute("DELETE FROM teams WHERE id = ?", (team_id,))
    conn.execute("DELETE FROM team_members WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM team_invites WHERE invited_user_id = ? OR invited_by = ?", (user_id, user_id))

    # Rein persönliche Daten löschen (inkl. noch nicht geprüfter Bestätigungsvideos).
    for r in conn.execute("SELECT video_file FROM epic_verifications WHERE user_id = ?", (user_id,)).fetchall():
        delete_epic_verification_video(r["video_file"])
    conn.execute("DELETE FROM epic_verifications WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM epic_change_requests WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM support_messages WHERE user_id = ?", (user_id,))
    for table in (
        "discord_connections", "epic_connections", "google_connections", "payout_bank_details",
        "client_tokens", "client_pair_codes", "notifications", "user_dropmaps", "referral_rewards",
        "snipe_unlocks", "round_reminders_sent", "dropmap_rentals", "epic_name_suggestions",
    ):
        conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM snipe_unlocks WHERE kind = 'player_stats' AND target = ?", (user_id,))

    # Buchhaltungs-/Ergebnisdaten bleiben, aber ohne Personenbezug.
    for table in (
        "credit_transactions", "guthaben_transactions", "user_plans", "scrim_participants",
        "payout_requests", "manual_replay_uploads", "round_problem_reports",
    ):
        conn.execute(f"UPDATE {table} SET user_id = ? WHERE user_id = ?", (tombstone, user_id))
    conn.execute("UPDATE cheat_reports SET reporter_user_id = ? WHERE reporter_user_id = ?", (tombstone, user_id))
    conn.execute("UPDATE users SET referred_by = NULL WHERE referred_by = ?", (user_id,))
    conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()

    session.clear()
    return jsonify({"ok": True})


@app.route("/api/notifications")
@login_required
def api_notifications():
    user_id = session["user_id"]
    conn = get_db()
    # Stehende Pop-ups (wichtige Meldungen, Start-Erinnerungen) verschwinden von
    # selbst, sobald ihre Runde vorbei ist (abgeschlossen, abgesagt, gelöscht).
    conn.execute(
        f"UPDATE notifications SET popped_at = ? WHERE user_id = ? AND popped_at IS NULL "
        f"AND type IN ({','.join('?' * len(STICKY_AUTOCLEAR_TYPES))}) AND link LIKE 'round:%' "
        f"AND NOT EXISTS (SELECT 1 FROM scrim_rounds r WHERE 'round:' || r.id = notifications.link AND r.status = 'open')",
        (now_iso(), user_id, *STICKY_AUTOCLEAR_TYPES))
    conn.commit()
    rows = conn.execute(
        "SELECT id, type, title, body, link, created_at, read_at, popped_at FROM notifications "
        "WHERE user_id = ? ORDER BY created_at DESC LIMIT 50",
        (user_id,),
    ).fetchall()
    unread_count = conn.execute(
        "SELECT COUNT(*) AS c FROM notifications WHERE user_id = ? AND read_at IS NULL",
        (user_id,),
    ).fetchone()["c"]
    conn.close()
    return jsonify({
        "notifications": [
            {
                "id": r["id"], "type": r["type"], "title": r["title"], "body": r["body"], "link": r["link"],
                "createdAt": r["created_at"], "read": r["read_at"] is not None,
                "popped": r["popped_at"] is not None,
            }
            for r in rows
        ],
        "unreadCount": unread_count,
    })


@app.route("/api/notifications/popped", methods=["POST"])
@login_required
def api_notifications_popped():
    """Merkt sich, dass diese Benachrichtigungen schon als Pop-up kamen."""
    ids = [int(i) for i in (request.get_json(silent=True) or {}).get("ids", []) if str(i).isdigit()][:50]
    if ids:
        conn = get_db()
        conn.execute(
            f"UPDATE notifications SET popped_at = COALESCE(popped_at, ?) "
            f"WHERE user_id = ? AND id IN ({','.join('?' * len(ids))})",
            (now_iso(), session["user_id"], *ids),
        )
        conn.commit()
        conn.close()
    return jsonify({"ok": True})


@app.route("/api/notifications/read-all", methods=["POST"])
@login_required
def api_notifications_read_all():
    user_id = session["user_id"]
    conn = get_db()
    conn.execute(
        "UPDATE notifications SET read_at = ? WHERE user_id = ? AND read_at IS NULL",
        (now_iso(), user_id),
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/plan")
@login_required
def api_plan():
    user_id = session["user_id"]
    conn = get_db()
    plan = get_active_plan(conn, user_id)
    conn.close()
    return jsonify({"plan": plan})


def grant_plan(conn, user_id, offer, stripe_session_id, keep_credits=False, consent_at=None):
    """Schreibt einen bezahlten Plan-Kauf in die DB. Wird ausschließlich nach
    verifizierter Stripe-Zahlung aufgerufen (Webhook oder Checkout-Session-
    Abfrage) — nie direkt vom Client. Über stripe_session_id idempotent:
    derselbe Checkout kann nicht zweimal gutgeschrieben werden (z.B. wenn
    sowohl der Webhook als auch die Rückkehr-Bestätigung greifen).
    Vorhandene Tokens bleiben immer erhalten (keep_credits ist nur noch aus
    Kompatibilität da)."""
    plan = PLANS.get(offer)
    if not plan:
        return None

    already = conn.execute(
        "SELECT 1 FROM user_plans WHERE stripe_session_id = ?", (stripe_session_id,)
    ).fetchone()
    if already:
        return get_active_plan(conn, user_id)

    # Läuft der aktuelle Plan noch, wird die neue Laufzeit auf die verbleibende
    # Zeit draufgerechnet (Stacking), statt sie zu überschreiben.
    existing_plan = get_active_plan(conn, user_id)
    base_time = datetime.now(timezone.utc)
    stacking = False
    if existing_plan:
        existing_expires_at = parse_iso(existing_plan["expiresAt"])
        if existing_expires_at > base_time:
            base_time = existing_expires_at
            stacking = True
    expires_at = (base_time + timedelta(days=plan["days"])).strftime("%Y-%m-%d %H:%M:%S")

    # Vorhandene Tokens bleiben beim Plan-Kauf immer erhalten (seit es kein separates Guthaben mehr
    # gibt, sind Tokens das einzige auszahlbare Konto) -- der Plan-Bonus kommt einfach obendrauf.

    try:
        conn.execute(
            "INSERT INTO user_plans (user_id, plan_key, expires_at, stripe_session_id, waiver_consent_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, offer, expires_at, stripe_session_id, consent_at),
        )
    except sqlite3.IntegrityError:
        # Dieselbe Stripe-Session wurde gerade parallel schon gutgeschrieben (eindeutiger Index)
        conn.rollback()
        return get_active_plan(conn, user_id)
    add_credits(conn, user_id, plan["grant_credits"], "plan_purchase", offer)
    conn.execute("UPDATE users SET plan_credits = plan_credits + ? WHERE id = ?", (plan["grant_credits"], user_id))
    add_snipes(conn, user_id, plan["snipes"])
    conn.commit()
    return get_active_plan(conn, user_id)


@app.route("/api/plans/checkout", methods=["POST"])
@login_required
def api_plans_checkout():
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    offer = data.get("offer")
    plan = PLANS.get(offer)
    if not plan:
        return jsonify({"error": "Unbekanntes Angebot."}), 400
    if data.get("waiverConsent") is not True:
        return jsonify(WAIVER_CONSENT_ERROR), 400
    if not STRIPE_SECRET_KEY:
        return jsonify({"error": "Zahlungsanbieter ist noch nicht konfiguriert."}), 503

    conn = get_db()
    username = get_or_create_username(conn, user_id)
    conn.close()

    base_url = request.url_root.rstrip("/")
    # Sprache der Seite (Cookie aus /i18n.js, Standard Englisch) auch auf der
    # Stripe-Bezahlseite und im Produktnamen verwenden.
    ui_lang = "de" if request.cookies.get("sp_lang") == "de" else "en"
    offer_label = offer if ui_lang == "de" else PLAN_NAMES_EN.get(offer, offer)
    try:
        checkout_session = outside_lock(
            stripe.checkout.Session.create,
            mode="payment",
            locale=ui_lang,
            # Keine payment_method_types fest verdrahten: Stripe zeigt dann automatisch
            # alle Zahlungsarten an, die im Dashboard (Einstellungen -> Zahlungsmethoden)
            # für den Account aktiviert sind (Karte, PayPal, Klarna, SEPA, ...). Neue
            # Zahlungsarten lassen sich so im Dashboard dazuschalten, ohne Code-Änderung
            # — und ein fest eingetragener, aber noch nicht aktivierter Typ würde sonst
            # den kompletten Checkout mit einem Fehler blockieren.
            customer_email=None,
            line_items=[{
                "price_data": {
                    "currency": "eur",
                    "product_data": {"name": f"ScrimPass Masterclass – {offer_label}"},
                    "unit_amount": plan["price_cents"],
                },
                "quantity": 1,
            }],
            client_reference_id=user_id,
            metadata={"user_id": user_id, "offer": offer, "username": username, "waiver_consent_at": now_iso()},
            success_url=f"{base_url}/?checkout=success&session_id={{CHECKOUT_SESSION_ID}}",
            cancel_url=f"{base_url}/?checkout=cancel",
        )
    except Exception:
        return jsonify({"error": "Checkout konnte nicht gestartet werden."}), 502

    return jsonify({"url": checkout_session.url})


# ==================== Mit Guthaben kaufen (einmalig, keine Abbuchung) ====================
# Derselbe Masterclass-Plan wie der Einmalkauf oben, aber bezahlt aus dem Guthaben
# (💶-Anzeige neben den Snipes — dem Betrag, den man sich zuvor im Shop aus Credits
# umgewandelt hat) statt mit Karte über Stripe, und dafür etwas günstiger. Rein
# einmalig: es wird nie automatisch erneut abgebucht, dafür gibt es hier bewusst
# keinen Cronjob/keine Verlängerungs-Logik wie bei den anderen settle_*-Funktionen.

def guthaben_price_cents(plan):
    return plan["price_cents"] - GUTHABEN_DISCOUNT_CENTS


@app.route("/api/guthaben/plans")
def api_guthaben_plans():
    return jsonify({
        "discountCents": GUTHABEN_DISCOUNT_CENTS,
        "plans": [
            {
                "name": name, "days": p["days"], "regularCents": p["price_cents"],
                "guthabenCents": guthaben_price_cents(p),
                "dropmaps": p["dropmaps"], "snipes": p["snipes"], "credits": p["grant_credits"],
            }
            for name, p in PLANS.items()
        ],
    })


@app.route("/api/guthaben/buy", methods=["POST"])
@login_required
def api_guthaben_buy():
    return jsonify({"error": "Pläne gibt es nur noch per Kartenzahlung."}), 410
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    offer = data.get("offer")
    plan = PLANS.get(offer)
    if not plan:
        return jsonify({"error": "Unbekanntes Angebot."}), 400
    if data.get("waiverConsent") is not True:
        return jsonify(WAIVER_CONSENT_ERROR), 400

    conn = get_db()
    price = guthaben_price_cents(plan)
    if get_guthaben_cents(conn, user_id) < price:
        conn.close()
        return jsonify({"error": f"Nicht genug Guthaben — {format_euro_cents(price)} nötig. "
                                  f"Wandle im Shop weitere Tokens in Guthaben um."}), 402

    add_guthaben_cents(conn, user_id, -price, "plan_purchase_guthaben", offer)
    active_plan = grant_plan(conn, user_id, offer, f"guthaben_{user_id}_{secrets.token_hex(8)}", consent_at=now_iso())
    credits = get_credits(conn, user_id)
    free_credits = get_free_credits(conn, user_id)
    snipes = get_snipes(conn, user_id)
    guthaben_cents = get_guthaben_cents(conn, user_id)
    conn.close()
    return jsonify({
        "ok": True, "plan": active_plan, "credits": credits, "freeCredits": free_credits,
        "snipes": snipes, "guthabenCents": guthaben_cents,
    })


@app.route("/api/plans/checkout/confirm", methods=["POST"])
@login_required
def api_plans_checkout_confirm():
    """Wird vom Frontend aufgerufen, wenn der Nutzer von Stripe zur success_url
    zurückkehrt. Fragt den tatsächlichen Zahlungsstatus direkt bei Stripe ab
    (server-seitig, nicht vertrauenswürdig ist nur der Redirect selbst) und
    schaltet den Plan erst nach bestätigter Zahlung frei. Ergänzt den Webhook
    unten — beide Wege sind über stripe_session_id idempotent."""
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    stripe_session_id = data.get("sessionId")
    if not stripe_session_id:
        return jsonify({"error": "session_id fehlt."}), 400
    if not STRIPE_SECRET_KEY:
        return jsonify({"error": "Zahlungsanbieter ist noch nicht konfiguriert."}), 503

    try:
        checkout_session = outside_lock(stripe.checkout.Session.retrieve, stripe_session_id)
    except Exception:
        return jsonify({"error": "Checkout-Session nicht gefunden."}), 404

    if checkout_session.client_reference_id != user_id:
        return jsonify({"error": "Ungültige Session."}), 403
    if checkout_session.payment_status != "paid":
        return jsonify({"ok": False, "pending": True})

    offer = getattr(checkout_session.metadata, "offer", None) if checkout_session.metadata else None
    conn = get_db()
    consent_at = getattr(checkout_session.metadata, "waiver_consent_at", None) if checkout_session.metadata else None
    active_plan = grant_plan(conn, user_id, offer, stripe_session_id, consent_at=consent_at)
    credits = get_credits(conn, user_id)
    free_credits = get_free_credits(conn, user_id)
    snipes = get_snipes(conn, user_id)
    guthaben_cents = get_guthaben_cents(conn, user_id)
    conn.close()
    return jsonify({
        "ok": True, "plan": active_plan, "credits": credits, "freeCredits": free_credits,
        "snipes": snipes, "guthabenCents": guthaben_cents,
    })


@app.route("/webhook/stripe", methods=["POST"])
@limiter.exempt  # Server-zu-Server von Stripe, nicht durch das IP-Grundlimit deckeln
def stripe_webhook():
    """Server-zu-Server-Bestätigung von Stripe (unabhängig davon, ob der Nutzer
    je zur success_url zurückkehrt — z.B. wenn er den Tab vorher schließt).
    Erfordert STRIPE_WEBHOOK_SECRET; ohne gültige Signatur wird nichts
    verarbeitet."""
    payload = request.get_data()
    sig_header = request.headers.get("Stripe-Signature", "")
    if not STRIPE_WEBHOOK_SECRET:
        return "", 200
    try:
        event = stripe.Webhook.construct_event(payload, sig_header, STRIPE_WEBHOOK_SECRET)
    except (ValueError, stripe.error.SignatureVerificationError):
        return "", 400

    # Sofort-Zahlungen (Karte, PayPal, ...) kommen als "completed" mit
    # payment_status "paid". Verzögerte Zahlungsarten (z.B. SEPA-Lastschrift)
    # kommen zuerst als "completed" mit "unpaid" und erst Tage später als
    # "async_payment_succeeded" — erst dann wird der Plan freigeschaltet.
    if event["type"] in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        session_obj = event["data"]["object"]
        user_id = session_obj.client_reference_id
        offer = getattr(session_obj.metadata, "offer", None) if session_obj.metadata else None
        if user_id and offer and session_obj.payment_status == "paid":
            conn = get_db()
            consent_at = getattr(session_obj.metadata, "waiver_consent_at", None)
            already = conn.execute(
                "SELECT 1 FROM user_plans WHERE stripe_session_id = ?", (session_obj["id"],)
            ).fetchone()
            grant_plan(conn, user_id, offer, session_obj["id"], consent_at=consent_at)
            if not already and event["type"] == "checkout.session.async_payment_succeeded":
                # Der Nutzer ist bei verzögerter Zahlung längst nicht mehr auf der
                # Rückkehr-Seite — daher Bescheid über die Glocke.
                create_notification(conn, user_id, "plan_activated", "Zahlung eingegangen",
                                    f"Dein {offer} ist jetzt freigeschaltet.")
                conn.commit()
            conn.close()

    return "", 200


@app.route("/api/matches")
@optional_login
def api_matches():
    user_id = session.get("user_id")
    status_filter = request.args.get("status", "open")
    if status_filter not in ("open", "completed", "mine", "tournaments"):
        status_filter = "open"
    if status_filter == "mine" and not user_id:
        return jsonify({"error": "Bitte melde dich an.", "matches": []}), 401
    conn = get_db()
    now = datetime.now(timezone.utc)
    phases = {}
    ended_at = {}
    if status_filter == "completed":
        # Beendete Scrim-Runden (keine Turniere) der letzten COMPLETED_LIST_KEEP, neueste zuerst
        # Die ersten OPEN_LIST_KEEP_FINISHED stehen sie noch bei den offenen Runden (mit "Beendet"),
        # erst danach wandern sie hierher und bleiben COMPLETED_LIST_KEEP.
        rows = conn.execute(
            "SELECT * FROM scrim_rounds WHERE tournament_id IS NULL AND ("
            "(status = 'completed' AND completed_at >= ? AND completed_at < ?) OR "
            "(status = 'cancelled' AND cancelled_at >= ? AND cancelled_at < ? "
            " AND id IN (SELECT round_id FROM cancelled_entries))) "
            "ORDER BY COALESCE(completed_at, cancelled_at) DESC LIMIT 100",
            ((now - OPEN_LIST_KEEP_FINISHED - COMPLETED_LIST_KEEP).strftime("%Y-%m-%d %H:%M:%S"),
             (now - OPEN_LIST_KEEP_FINISHED).strftime("%Y-%m-%d %H:%M:%S")) * 2).fetchall()
        for row in rows:
            phases[row["id"]], ended_at[row["id"]] = round_phase(conn, row, now)
    elif status_filter == "mine":
        # Meine Runden: angemeldete (kommend/live) und gespielte Runden; bei
        # Mehrspiel-Turnieren eine Karte für das ganze Turnier (Spiel 1).
        # Nur Free Scrims (Einzelrunden) -- Turniere stehen im Matchverlauf.
        rows = conn.execute(
            "SELECT * FROM scrim_rounds WHERE tournament_id IS NULL AND ("
            "id IN (SELECT round_id FROM scrim_participants WHERE user_id = ?) OR "
            "id IN (SELECT round_id FROM cancelled_entries WHERE user_id = ?))",
            (user_id, user_id),
        ).fetchall()
        for row in rows:
            phases[row["id"]], ended_at[row["id"]] = round_phase(conn, row, now)
        past = ("finished", "cancelled")
        rows.sort(key=lambda r: (phases[r["id"]] in past,
                                 r["starts_at"] if phases[r["id"]] not in past else "",
                                 "" if phases[r["id"]] not in past else
                                 _neg_ts(r["completed_at"] or r["cancelled_at"] or r["starts_at"])))
    elif status_filter == "tournaments":
        # Turnier-Übersicht: alle Turniere (eine Karte je Turnier bzw. Qualifier-Tag),
        # beendete noch TOURNAMENT_LIST_KEEP lang -- so sieht man in einer Serie auch
        # die schon gespielten Qualifier-Tage.
        rows = []
        final_end = {}                                   # Finale -> Ende (für die Quali-Tage seiner Serie)

        def final_ended(fid):
            if fid not in final_end:
                fr = conn.execute("SELECT * FROM scrim_rounds WHERE tournament_id = ? AND COALESCE(game_no, 1) = 1 "
                                  "ORDER BY starts_at LIMIT 1", (fid,)).fetchone()
                final_end[fid] = round_phase(conn, fr, now) if fr else (None, None)
            return final_end[fid]
        for row in conn.execute(
                "SELECT * FROM scrim_rounds WHERE COALESCE(game_no, 1) = 1 AND tournament_id IS NOT NULL "
                "ORDER BY starts_at ASC").fetchall():
            phase, ended = round_phase(conn, row, now)
            trow = conn.execute("SELECT format, final_id FROM tournaments WHERE id = ?", (row["tournament_id"],)).fetchone()
            keep = TOURNAMENT_FINAL_LIST_KEEP if trow and trow["format"] == "final" else TOURNAMENT_LIST_KEEP
            if phase == "finished" and trow and trow["format"] == "qualifier" and trow["final_id"]:
                # Quali-Tag einer Serie: bleibt stehen, solange ihr Finale in der Liste steht
                f_phase, f_ended = final_ended(trow["final_id"])
                if f_phase and f_phase != "cancelled" and (f_phase != "finished" or (f_ended and now - f_ended <= TOURNAMENT_FINAL_LIST_KEEP)):
                    ended, keep = now, TOURNAMENT_FINAL_LIST_KEEP
            if phase == "cancelled" or (phase == "finished" and (not ended or now - ended > keep)):
                continue
            phases[row["id"]], ended_at[row["id"]] = phase, ended
            rows.append(row)
    else:
        # Offene Runden + laufende/eben beendete: eine Runde (bzw. ein Turnier)
        # bleibt sichtbar, bis OPEN_LIST_KEEP_FINISHED nach ihrem Ende vergangen ist.
        candidates = conn.execute(
            "SELECT * FROM scrim_rounds WHERE COALESCE(game_no, 1) = 1 AND ("
            "tournament_id IS NOT NULL OR status = 'open' OR (status = 'completed' AND completed_at >= ?) "
            "OR (status = 'cancelled' AND tournament_id IS NULL AND cancelled_at >= ? "
            "    AND id IN (SELECT round_id FROM cancelled_entries))) "
            "ORDER BY starts_at ASC",
            ((now - OPEN_LIST_KEEP_FINISHED).strftime("%Y-%m-%d %H:%M:%S"),) * 2,
        ).fetchall()
        rows = []
        for row in candidates:
            phase, ended = round_phase(conn, row, now)
            if phase == "cancelled" and (row["tournament_id"] or not ended or now - ended > OPEN_LIST_KEEP_FINISHED):
                continue
            if phase == "finished" and (not ended or now - ended > OPEN_LIST_KEEP_FINISHED):
                continue
            phases[row["id"]] = phase
            ended_at[row["id"]] = ended
            rows.append(row)
        # Reihenfolge: rein nach Startzeit -- eine beendete Runde bleibt an ihrem Platz
        rows.sort(key=lambda r: r["starts_at"])
    matches = []
    for row in rows:
        player_count = shown_player_count(conn, row)
        participant = conn.execute(
            "SELECT status, entry_paid, entry_source, team_id FROM scrim_participants WHERE round_id = ? AND user_id = ?",
            (row["id"], user_id),
        ).fetchone()
        matches.append({
            "id": row["id"],
            "mode": row["mode"],
            "region": row["region"],
            "startsAt": row["starts_at"],
            "createdAt": row["created_at"],
            "completedAt": row["completed_at"],
            "cancelledAt": row["cancelled_at"],
            "cancelReason": row["cancel_reason"] if "cancel_reason" in row.keys() else None,
            "cancelLabel": (cancel_label_for(row["cancel_reason"], row["cancel_label"] if "cancel_label" in row.keys() else None)
                            if row["status"] == "cancelled" else None),
            "status": public_round_status(row),
            "awaitingReplay": awaiting_replay(row),
            "maxPlayers": row["max_players"],
            "unlimited": round_unlimited(row),
            "maxTeams": row["max_players"] // row["team_size"] if row["team_size"] > 1 else None,
            "playerCount": player_count,
            "entryFee": row["entry_fee"],
            "teamSize": row["team_size"],
            "reload": is_reload(row),
            "minPlayers": row["min_players"],
            "prizePool": sum(round_prize_table(row).values()),
            "breakdown": round_prize_table(row),
            "title": row["title"],
            "reservedSlots": row["reserved_slots"],
            "registrationClosesAt": row["registration_closes_at"],
            "registrationClosed": registration_closed(row),
            "registrationOpensAt": registration_opens_at(row),
            "registrationNotOpen": registration_not_open_yet(row),
            "hasInvite": has_round_invite(row),
            **tournament_card_fields(conn, row),
            "phase": phases.get(row["id"]) or round_phase(conn, row, now)[0],
            "heldReason": held_reason_of(conn, row),
            # Ende der Runde bzw. des ganzen Turniers (letztes Spiel)
            "endedAt": ended_at[row["id"]].strftime("%Y-%m-%d %H:%M:%S") if ended_at.get(row["id"]) else None,
            "myEntryPaid": bool(participant["entry_paid"]) if participant else None,
            "myEntrySource": participant["entry_source"] if participant else None,
            "joined": bool(participant),
            "myStatus": participant["status"] if participant else None,
            # Team-Runde: wartet die Anmeldung noch auf die Bestätigung eines Teammates?
            # (oder ist man im Duo/Trio noch allein -- Mate noch nicht eingeladen/angenommen)
            "myTeamPending": bool(participant and participant["team_id"] and (conn.execute(
                "SELECT 1 FROM scrim_participants WHERE round_id = ? AND team_id = ? AND status = 'pending'",
                (row["id"], participant["team_id"])).fetchone() or conn.execute(
                "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ? AND team_id = ? AND status = 'accepted'",
                (row["id"], participant["team_id"])).fetchone()["c"] < (row["team_size"] or 1))),
        })
    conn.close()
    return jsonify({"matches": matches})


WIN_POPUP_DAYS = 7
# Gutschriften, die das Fenster zeigt (Grund -> Anzeige); Gewinne sind match_/tournament_reward
GAIN_REASONS = {"match_reward": "Gewinn", "tournament_reward": "Turnier-Preisgeld",
                "qualifier_bonus": "Quali-Teilnahme", "referral_reward": "Freunde eingeladen",
                "welcome_bonus": "Willkommensbonus", "welcome_unlocked": "Willkommensbonus freigeschaltet",
                "qualification_revoked_comp": "Entschädigung", "admin_compensation": "Entschädigung"}


@app.route("/api/wins/unseen")
@login_required
def api_wins_unseen():
    """Gewinne (Tokens aus Runden/Turnieren), die der Spieler noch nicht im Gewinn-Fenster
    gesehen hat -- je Runde zusammengefasst, nur die der letzten WIN_POPUP_DAYS Tage."""
    uid = session["user_id"]
    conn = get_db()
    try:
        seen = conn.execute("SELECT win_seen_id, qual_seen_id FROM users WHERE id = ?", (uid,)).fetchone()
        since = (datetime.now(timezone.utc) - timedelta(days=WIN_POPUP_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
        rows = conn.execute(
            "SELECT id, amount, reason, meta FROM credit_transactions WHERE user_id = ? AND id > ? AND amount > 0 "
            f"AND reason IN ({','.join('?' * len(GAIN_REASONS))}) AND created_at >= ? ORDER BY id",
            (uid, seen["win_seen_id"] if seen else 0, *GAIN_REASONS, since)).fetchall()
        wins, last, gifts = {}, 0, []
        for r in rows:
            last = max(last, r["id"])
            if r["reason"] in ("match_reward", "tournament_reward"):
                w = wins.setdefault(r["meta"], {"amount": 0, "meta": r["meta"]})
                w["amount"] += r["amount"]
                continue
            # Gutschrift ohne Sieg: Quali-Teilnahme, Einladung, Willkommensbonus, Entschädigung
            if r["reason"] == "qualifier_bonus" and conn.execute(
                    "SELECT 1 FROM credit_transactions WHERE user_id = ? AND reason = 'qualifier_bonus_undo' AND id > ?",
                    (uid, r["id"])).fetchone():
                continue                          # Prämie wurde wieder abgezogen -> nicht zeigen
            title = GAIN_REASONS[r["reason"]]
            if r["reason"] == "qualifier_bonus" and (r["meta"] or "").isdigit():
                g = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (int(r["meta"]),)).fetchone()
                if g:
                    title = round_display_name(g, with_game=False)
            gifts.append({"kind": r["reason"], "title": title, "amount": r["amount"]})
        quals, qual_last = [], 0
        for q in conn.execute(
                "SELECT q.*, t.title AS qtitle FROM tournament_qualifications q JOIN tournaments t ON t.id = q.qualifier_id "
                "WHERE q.id > ? AND q.created_at >= ? AND q.user_ids LIKE ? ORDER BY q.id",
                (seen["qual_seen_id"] if seen else 0, since, f'%"{uid}"%')).fetchall():
            if uid in json.loads(q["user_ids"]):
                qual_last = max(qual_last, q["id"])
                quals.append({"title": q["qtitle"] or "Qualifier", "gameNo": q["game_no"], "place": q["place"]})
        out = []
        for meta, w in wins.items():
            if (meta or "").startswith("tg") and meta[2:].isdigit():
                g = conn.execute("SELECT r.game_no, t.title FROM scrim_rounds r LEFT JOIN tournaments t "
                                 "ON t.id = r.tournament_id WHERE r.id = ?", (int(meta[2:]),)).fetchone()
                out.append({"title": f"{(g['title'] if g else None) or 'Turnier'} · Spiel {(g['game_no'] if g else None) or 1}",
                            "place": 1, "amount": w["amount"], "roundId": int(meta[2:])})
            elif (meta or "").startswith("t") and meta[1:].isdigit():
                t = conn.execute("SELECT title FROM tournaments WHERE id = ?", (int(meta[1:]),)).fetchone()
                out.append({"title": (t["title"] if t else None) or "Turnier", "place": None, "amount": w["amount"],
                            "roundId": None})
            elif (meta or "").isdigit():
                r = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (int(meta),)).fetchone()
                p = conn.execute("SELECT placement FROM scrim_participants WHERE round_id = ? AND user_id = ?",
                                 (int(meta), uid)).fetchone()
                place = p["placement"] if p else None
                team_prize, members = None, 1
                if r and (r["team_size"] or 1) > 1 and place:
                    # Team-Preis dieses Platzes und auf wie viele er geteilt wurde
                    team_prize = round_prize_table(r).get(place)
                    tp = conn.execute("SELECT team_id FROM scrim_participants WHERE round_id = ? AND user_id = ?",
                                      (int(meta), uid)).fetchone()
                    mates = []
                    if tp and tp["team_id"] is not None:
                        rows_m = conn.execute("SELECT sp.user_id, u.username, sp.credits_won FROM scrim_participants sp "
                                              "JOIN users u ON u.id = sp.user_id WHERE sp.round_id = ? AND sp.team_id = ? "
                                              "AND sp.status = 'accepted'", (int(meta), tp["team_id"])).fetchall()
                        members = len(rows_m) or 1
                        mates = [{"name": m["username"] or "Mate", "amount": m["credits_won"] or 0}
                                 for m in rows_m if m["user_id"] != uid]
                out.append({"title": round_display_name(r) if r else "Runde", "place": place,
                            "amount": w["amount"], "roundId": int(meta), "teamSize": (r["team_size"] if r else 1),
                            "teamPrize": team_prize, "teamMembers": members,
                            "mates": mates if team_prize else []})
        return jsonify({"wins": out, "gifts": gifts, "quals": quals, "upto": last, "qualUpto": qual_last})
    finally:
        conn.close()


@app.route("/api/wins/seen", methods=["POST"])
@login_required
def api_wins_seen():
    data = request.get_json(silent=True) or {}
    upto, qual_upto = data.get("upto") or 0, data.get("qualUpto") or 0
    if not isinstance(upto, int) or not isinstance(qual_upto, int):
        return jsonify({"error": "upto fehlt"}), 400
    conn = get_db()
    conn.execute("UPDATE users SET win_seen_id = MAX(win_seen_id, ?), qual_seen_id = MAX(qual_seen_id, ?) WHERE id = ?",
                 (upto, qual_upto, session["user_id"]))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/my-code")
def api_my_code():
    """Sehr leicht (alle paar Sekunden von jeder offenen Seite): die neueste Code-Benachrichtigung
    der letzten Minuten -- der Code ist für eine Runde da, in der man angemeldet ist. Die Seite
    spielt dann den Klang und springt zur Runde."""
    uid = session.get("user_id")
    if not uid:
        return jsonify({"id": None})
    conn = get_db()
    try:
        since = (datetime.now(timezone.utc) - TOURNAMENT_CODE_SHOW_FOR).strftime("%Y-%m-%d %H:%M:%S")
        r = conn.execute("SELECT id, link FROM notifications WHERE user_id = ? AND type = 'match_code' AND created_at >= ? "
                         "ORDER BY id DESC LIMIT 1", (uid, since)).fetchone()
    finally:
        conn.close()
    resp = jsonify({"id": r["id"] if r else None,
                    "roundId": int(r["link"].split(":")[1]) if r and (r["link"] or "").startswith("round:") else None})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/matches/<int:round_id>/code")
@optional_login
def api_match_code_state(round_id):
    """Nur der Stand der Code-Karte (für die schnelle Abfrage alle paar Sekunden, wenn ein
    Code fällig ist) -- ohne Leaderboard & Co., damit viele gleichzeitige Spieler den Code
    praktisch gleichzeitig sehen, ohne den Server zu belasten."""
    user_id = session.get("user_id")
    conn = get_db()
    try:
        row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
        if not row:
            return jsonify({"error": "Runde nicht gefunden."}), 404
        part = conn.execute("SELECT status FROM scrim_participants WHERE round_id = ? AND user_id = ?",
                            (round_id, user_id)).fetchone() \
            if user_id else None
        out = match_code_view(conn, row, bool(part) and part["status"] == "accepted", user_id=user_id)
    finally:
        conn.close()
    resp = jsonify(out)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/matches/<int:round_id>")
@optional_login
def api_match_detail_player(round_id):
    """Einzelne Runde für die Detailseite — anders als /api/matches (nur offene
    Runden) funktioniert das hier auch für bereits abgeschlossene/stornierte
    Runden, damit z.B. das Leaderboard nach Rundenende noch aufrufbar ist.
    Auch ohne Login abrufbar, damit Gäste sich Runden ansehen können."""
    user_id = session.get("user_id")
    conn = get_db()
    row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Runde nicht gefunden."}), 404

    player_count = shown_player_count(conn, row)
    participant = conn.execute(
        "SELECT status, entry_paid, entry_source, team_id FROM scrim_participants WHERE round_id = ? AND user_id = ?",
        (round_id, user_id),
    ).fetchone()

    match = {
        "id": row["id"], "mode": row["mode"], "region": row["region"], "startsAt": row["starts_at"],
        "maxPlayers": row["max_players"], "minPlayers": row["min_players"], "playerCount": player_count,
        "unlimited": round_unlimited(row),
        "maxTeams": row["max_players"] // row["team_size"] if row["team_size"] > 1 else None,
        "entryFee": row["entry_fee"], "teamSize": row["team_size"], "reload": is_reload(row), "status": public_round_status(row),
        "awaitingReplay": awaiting_replay(row),
        "prizePool": sum(round_prize_table(row).values()), "breakdown": round_prize_table(row),
        "title": row["title"], "reservedSlots": row["reserved_slots"],
        "registrationClosesAt": row["registration_closes_at"], "registrationClosed": registration_closed(row),
        "registrationOpensAt": registration_opens_at(row), "registrationNotOpen": registration_not_open_yet(row),
        "hasInvite": has_round_invite(row),
        **tournament_card_fields(conn, row),
        "joined": bool(participant), "myStatus": participant["status"] if participant else None,
        "myEntryPaid": bool(participant["entry_paid"]) if participant else None,
        "myEntrySource": participant["entry_source"] if participant else None,
        "myTeamId": participant["team_id"] if participant else None,
        "myTeam": team_entry_view(conn, row, user_id) if participant else None,
        "teamInvites": round_team_view(conn, row, user_id),
        "hasStarted": parse_iso(row["starts_at"]) <= datetime.now(timezone.utc),
        # Schon gewertetes Turnierspiel, das noch Replays annimmt (verbessert das Leaderboard)
        "lateUpload": bool(late_upload_round(conn, round_id)) or (
            row["status"] == "completed"
            and parse_iso(row["starts_at"]) >= datetime.now(timezone.utc) - timedelta(days=REPLAY_HOLD_DAYS)),
        "codeHint": row["code_hint"] if "code_hint" in row.keys() else None,
        "resultsPending": results_pending(conn, row),
        "replayComplete": bool(row["replay_complete"]),
        "replayTotalPlayers": row["replay_total_players"],
        "heldReason": held_reason_of(conn, row) if row["status"] == "open" else None,
        "cancelReason": row["cancel_reason"] if row["status"] == "cancelled" else None,
        "cancelLabel": cancel_label_for(row["cancel_reason"], row["cancel_label"]) if row["status"] == "cancelled" else None,
        # Der Match-Code wird bewusst nur an bestätigte Teilnehmer ausgeliefert,
        # nie an Gäste oder nur angefragte/wartende Spieler.
        # ... und frühestens MATCH_CODE_REVEAL_BEFORE vor dem Start, auch wenn der
        # Admin ihn schon früher eingetragen hat (damit er nicht weitergegeben wird).
        **match_code_view(conn, row, bool(participant) and participant["status"] == "accepted", user_id=user_id),
        "autoCompleteAt": (
            (parse_iso(row["finished_at"]) + (LOBBY_CONFIRM_PUBLISH_AFTER if row["lobby_session_id"]
                                              else ROUND_AUTO_COMPLETE_DELAY)).strftime("%Y-%m-%d %H:%M:%S")
            if row["status"] == "open" and row["finished_at"] else None
        ),
    }

    entries = conn.execute(
        """
        SELECT scrim_participants.user_id, scrim_participants.team_id, scrim_participants.placement,
               scrim_participants.credits_won, scrim_participants.epic_mismatch, users.username, users.avatar_id,
               teams.name AS team_name, teams.icon AS team_icon
        FROM scrim_participants
        JOIN users ON users.id = scrim_participants.user_id
        LEFT JOIN teams ON teams.id = scrim_participants.team_id
        WHERE scrim_participants.round_id = ? AND scrim_participants.status = 'accepted'
        ORDER BY teams.name ASC, users.username ASC
        """,
        (round_id,),
    ).fetchall()
    # Bei offenen Runden bleibt die Liste verdeckt -- außer man hat sie mit
    # einem Snipe freigeschaltet. Bewusst serverseitig, damit
    # sie sich nicht einfach aus der API-Antwort auslesen lässt.
    players_visible = True   # früher bis 30 Anmeldungen nur mit Snipe -- jetzt für alle frei
    match["playersVisible"] = players_visible
    match["playersUnlockCost"] = SNIPE_COST_ROUND_PLAYERS
    participants = [
        {
            "userId": e["user_id"], "username": e["username"], "teamId": e["team_id"],
            "teamName": e["team_name"], "teamIcon": e["team_icon"], "avatarId": e["avatar_id"],
        }
        for e in entries
    ] if players_visible else []

    # Läuft die Auswertung noch (Runde begonnen, nicht abgeschlossen): eigener Stand,
    # damit der Spieler rechtzeitig sein Replay nachreichen kann.
    my_result = None
    if (row["status"] == "open" and participant and participant["status"] == "accepted"
            and parse_iso(row["starts_at"]) <= datetime.now(timezone.utc)):
        parts, resolve = resolve_round_placements(conn, row)
        mine = next((p for p in parts if p["user_id"] == user_id), None)
        placement = resolve(mine)[0] if mine else None
        if placement:
            my_result = {"placement": placement, "issue": None, **claim_issue_fields(conn, row["id"], user_id)}
        else:
            issue = placement_issues(conn, row, {user_id}).get(user_id)
            if issue_visible(conn, row, issue) and (row["finished_at"] or row["replay_complete"]
                    or issue in ("name_suggestion", "name_unmatched", "name_ambiguous", "overflow_lobby", "mate_missing",
                                  "team_incomplete")):
                my_result = {"placement": None, "issue": issue, "issueText": PLACEMENT_ISSUE_TEXT.get(issue),
                             "replayHelps": issue in PLACEMENT_ISSUE_REPLAY_HELPS}
                if issue == "epic_claim":
                    my_result.update(claim_issue_fields(conn, row["id"], user_id))
                    my_result["issueText"] = my_result.get("claimText")
                if issue == "name_suggestion":
                    my_result["suggestions"] = [{"id": s["id"], "name": s["name"]}
                                                for s in open_name_suggestions(conn, user_id, row["id"])]
                if issue in ("name_suggestion", "name_unmatched"):
                    link = conn.execute("SELECT display_name FROM epic_connections WHERE user_id = ?",
                                        (user_id,)).fetchone()
                    my_result["enteredName"] = link["display_name"] if link else None
    match["myResult"] = my_result

    leaderboard = []
    my_leaderboard_entry = None
    # Turnierspiel läuft noch: vorläufiges Leaderboard aus dem aktuellen Stand (Client-Meldungen,
    # Replays) -- nicht, solange bei mehreren möglichen Lobbys die Hauptlobby unbestätigt ist.
    live = False
    # Gilt auch für Einzelrunden (Gratisrunden): Plätze erscheinen, sobald das erste Replay da ist.
    if (row["status"] == "open" and parse_iso(row["starts_at"]) <= datetime.now(timezone.utc)
            and not (row["tournament_id"] and lobby_confirm_needed(conn, row))):
        cached = _live_lb_cache.get(round_id)
        if cached and time.monotonic() - cached[0] < LIVE_LB_CACHE_SECONDS:
            resolved = cached[1]
        else:
            live_parts, live_resolve = resolve_round_placements(conn, row)
            done = finished_out_users(conn, row, live_parts)
            # Nur wer schon ausgeschieden ist (Platz steht fest) -- Lebende erscheinen nicht.
            resolved = {p["user_id"]: live_resolve(p)[0] for p in live_parts if p["user_id"] in done}
            _live_lb_cache[round_id] = (time.monotonic(), resolved)
        if any(resolved.values()):
            live = True
            entries = [dict(e, placement=resolved[e["user_id"]], credits_won=None)
                       for e in entries if resolved.get(e["user_id"])]
    match["leaderboardLive"] = live
    if row["status"] == "completed" or live:
        # Alle Teilnehmer landen im Leaderboard, nicht nur die mit Preisgeld --
        # eine Platzierung ohne Gewinn (z.B. 45. von 50) zählt genauso als
        # "mitgespielt". Nur wenn für jemanden GAR KEINE Platzierung ermittelt
        # werden konnte (kein Client-Report, keine Replay-Daten, keine
        # eindeutige Lücken-Herleitung möglich), gibt es keinen Rang für diese
        # Person -- die erscheint dann trotzdem, aber ans Ende sortiert und
        # ohne Platzierungsnummer.
        placed = [e for e in entries if e["placement"]]
        placed.sort(key=lambda e: e["placement"])
        unresolved = [e for e in entries if not e["placement"]]
        # Ursache nur für den eigenen Eintrag (anderen zeigen wir nur "keine Platzierung").
        own_issue = placement_issues(conn, row, {user_id}).get(user_id) if user_id else None
        if row["tournament_id"] and round_open_lobby(conn, row):
            # Offener Qualifier: im Leaderboard steht nur die Hauptlobby. Wer nicht drin war,
            # taucht gar nicht auf -- auch nicht für sich selbst (außer bei einem Konto-Problem).
            unresolved = [e for e in unresolved if e["user_id"] == user_id and issue_visible(conn, row, own_issue)]
        unresolved.sort(key=lambda e: e["username"] or "")

        # Eliminierungs-Details gibt's nur, wenn für diese Runde mind. eine
        # Replay-Datei erfolgreich ausgewertet wurde (siehe apply_replay_placements) --
        # bei Runden, die nur per Client-Selbstmeldung abgeschlossen wurden,
        # bleiben eliminated_by/kills schlicht leer.
        elimination_rows = conn.execute(
            "SELECT eliminated_epic_id, eliminator_epic_id FROM round_eliminations "
            "WHERE round_id = ? ORDER BY time_ms ASC",
            (round_id,),
        ).fetchall()
        eliminated_by_epic = {}
        kills_by_epic = {}
        epic_to_username = {}
        lobby_names = {}
        epic_by_participant = {}
        if elimination_rows:
            epic_link_rows = conn.execute(
                "SELECT epic_connections.user_id, epic_connections.epic_account_id, users.username "
                "FROM epic_connections "
                "JOIN scrim_participants ON scrim_participants.user_id = epic_connections.user_id "
                "JOIN users ON users.id = epic_connections.user_id "
                "WHERE scrim_participants.round_id = ? AND scrim_participants.status = 'accepted'",
                (round_id,),
            ).fetchall()
            epic_to_username = {r["epic_account_id"].lower(): r["username"] for r in epic_link_rows}
            # Nicht bei ScrimPass verknüpfte Gegner: ihr Fortnite-Name aus der Lobby-Liste.
            lobby_names = {r["epic_id"]: r["name"] for r in conn.execute(
                "SELECT epic_id, name FROM round_lobby_players WHERE round_id = ?", (round_id,))}
            epic_by_participant = {r["user_id"]: r["epic_account_id"].lower() for r in epic_link_rows}
            # Offene Epic-Zuordnung mit genau einem Kandidaten: Kills vorläufig mit diesem Konto zeigen.
            for x, c in open_claims_by_epic(conn, round_id).items():
                if len(c["users"]) == 1 and not epic_id_known(epic_by_participant.get(c["users"][0])):
                    epic_by_participant[c["users"][0]] = x
            for e in elimination_rows:
                eliminated_by_epic[e["eliminated_epic_id"]] = e["eliminator_epic_id"]
                if e["eliminator_epic_id"]:
                    kills_by_epic.setdefault(e["eliminator_epic_id"], []).append(e["eliminated_epic_id"])

        def epic_display_name(epic_id):
            if not epic_id:
                return None
            return epic_to_username.get(epic_id) or lobby_names.get(epic_id) or "Unbekannter Spieler"

        # Fortnite-Name je Teilnehmer (aus der Lobby-Liste, sonst der eingetragene) -- ScrimPass-
        # Benutzernamen wie "Player1659" sagen im Leaderboard sonst niemandem etwas.
        entered_names = {r["user_id"]: r["display_name"] for r in conn.execute(
            "SELECT ec.user_id, ec.display_name, ec.epic_account_id FROM epic_connections ec "
            "JOIN scrim_participants sp ON sp.user_id = ec.user_id WHERE sp.round_id = ?", (round_id,))}
        lobby_name_by_epic = {r["epic_id"]: r["name"] for r in conn.execute(
            "SELECT epic_id, name FROM round_lobby_players WHERE round_id = ?", (round_id,))}
        for e in placed + unresolved:
            unassigned = bool(e["epic_mismatch"]) and not e["placement"]
            my_epic = None if unassigned else epic_by_participant.get(e["user_id"])
            eliminator_epic = eliminated_by_epic.get(my_epic) if my_epic else None
            kill_epics = kills_by_epic.get(my_epic, []) if my_epic else []
            leaderboard.append({
                "placement": e["placement"],
                "userId": e["user_id"],
                "username": e["username"],
                "epicName": (lobby_name_by_epic.get(my_epic) if my_epic else None) or entered_names.get(e["user_id"]),
                "teamId": e["team_id"], "teamName": e["team_name"],
                "creditsWon": e["credits_won"],
                "sharedPlace": (shared_place_count(conn, row, e["placement"]) if e["placement"] else 1),
                "epicMismatch": unassigned,
                "issue": own_issue if (e["user_id"] == user_id and not e["placement"]) else None,
                "issueText": (dq_text(conn, row["id"], user_id) if own_issue == "disqualified" else PLACEMENT_ISSUE_TEXT.get(own_issue))
                             if (e["user_id"] == user_id and not e["placement"]) else None,
                "eliminatedBy": epic_display_name(eliminator_epic),
                # ausgeschieden, aber ohne Gegner: Sturm, Fallschaden oder selbst
                "eliminatedByEnvironment": bool(my_epic and my_epic in eliminated_by_epic and not eliminator_epic),
                "kills": [epic_display_name(k) for k in kill_epics],
                # Aufzeichnung endet, bevor dieser Spieler ausschied (und er hat nicht gewonnen):
                # spätere Kills fehlen -- die Zahl ist "mindestens".
                "killsPartial": bool(elimination_rows and not row["replay_complete"] and my_epic
                                     and my_epic not in eliminated_by_epic and e["placement"] != 1),
            })

        if row["tournament_id"] and round_open_lobby(conn, row):
            # Offene Epic-Zuordnungen: der eigene Eintrag zeigt "ausstehend"; Konten mit
            # mehreren möglichen Besitzern stehen mit ihrem Epic-Namen auf ihrem Platz.
            for e in leaderboard:
                if e["userId"] == user_id:
                    claim = claim_issue_fields(conn, row["id"], user_id)
                    if claim:
                        e.update(claim)
                        if not e["placement"]:
                            e["issueText"] = claim["claimText"]
            owners = {e["userId"] for e in leaderboard if e["placement"]}
            for x, c in open_claims_by_epic(conn, row["id"]).items():
                if any(u in owners for u in c["users"]):
                    continue
                place = conn.execute("SELECT placement FROM epic_claims WHERE round_id = ? AND epic_id = ? "
                                     "AND placement IS NOT NULL LIMIT 1", (row["id"], x)).fetchone()
                if not place:
                    continue
                leaderboard.append({
                    "placement": place["placement"], "userId": f"claim:{x}", "username": c["name"],
                    "teamId": None, "teamName": None, "creditsWon": 0, "epicMismatch": False,
                    "issue": None, "issueText": None, "pendingClaim": True,
                    "eliminatedBy": epic_display_name(eliminated_by_epic.get(x)),
                    "kills": [epic_display_name(k) for k in kills_by_epic.get(x, [])],
                })
            leaderboard.sort(key=lambda e: (e["placement"] is None, e["placement"] or 0))
        if user_id:
            my_leaderboard_entry = next((e for e in leaderboard if e["userId"] == user_id), None)

    real_places = uses_ingame_places(conn, row)
    # Wer laut Replay in der Lobby war, aber nicht über ScrimPass angemeldet ist: im Turnier eingeklappt,
    # in Gratisrunden als graue Zeile auf seinem echten Platz (keine Lücken im Leaderboard, kein Preis)
    unranked = unranked_lobby_teams(conn, row, leaderboard) if (row["tournament_id"] or real_places) else []
    excluded = excluded_places(conn, row) if real_places else []
    dq_list = dq_places(conn, row) if real_places else []
    conn.close()
    return jsonify({
        "match": match, "participants": participants, "leaderboard": leaderboard,
        "myLeaderboardEntry": my_leaderboard_entry, "unranked": unranked,
        "realPlaces": real_places, "excludedPlaces": excluded,
        "dqPlaces": dq_list,
    })


def unranked_lobby_teams(conn, row, leaderboard):
    """Teams, die laut vollständiger Spielerliste des Replays in der Lobby waren, aber nicht
    gewertet sind (nicht angemeldet, Mate fehlte ...) -- mit Platz im Spiel und Kills, damit das
    Leaderboard das ganze Match zeigt. Leer, solange die Liste nicht vollständig ist."""
    lobby = conn.execute("SELECT epic_id, name, place FROM round_lobby_players WHERE round_id = ? AND source = 'replay'",
                         (row["id"],)).fetchall()
    if not lobby or any(x["place"] is None for x in lobby):
        return []
    placed_users = {e["userId"] for e in leaderboard if e.get("placement") is not None}
    ranked_ids = {(r["epic_account_id"] or "").lower() for r in conn.execute(
        "SELECT ec.user_id, ec.epic_account_id FROM scrim_participants sp JOIN epic_connections ec ON ec.user_id = sp.user_id "
        "WHERE sp.round_id = ?", (row["id"],)) if r["user_id"] in placed_users}
    registered = {(r["epic_account_id"] or "").lower(): r["team_id"] for r in conn.execute(
        "SELECT ec.epic_account_id, sp.team_id FROM scrim_participants sp JOIN epic_connections ec ON ec.user_id = sp.user_id "
        "WHERE sp.round_id = ? AND sp.status = 'accepted'", (row["id"],))}
    kills = {}
    for e in conn.execute("SELECT eliminator_epic_id, eliminated_epic_id FROM round_eliminations WHERE round_id = ?", (row["id"],)):
        k = (e["eliminator_epic_id"] or "").lower()
        if k and k != (e["eliminated_epic_id"] or "").lower():
            kills[k] = kills.get(k, 0) + 1
    teams = {}
    for x in lobby:
        teams.setdefault(x["place"], []).append(x)
    out = []
    for place, members in sorted(teams.items()):
        ids = [(m["epic_id"] or "").lower() for m in members]
        if any(i in ranked_ids for i in ids):
            continue
        out.append({"place": place, "names": [m["name"] for m in members],
                    "kills": sum(kills.get(i, 0) for i in ids),
                    "reason": "excluded" if any(i in registered for i in ids) else "unregistered"})
    return out


@app.route("/api/matches/<int:round_id>/join", methods=["POST"])
@login_required
def api_matches_join(round_id):
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    conn = get_db()
    round_row = conn.execute(
        "SELECT * FROM scrim_rounds WHERE id = ? AND status = 'open'", (round_id,)
    ).fetchone()
    any_row = round_row or conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    late = late_entry_open(conn, any_row)
    if late:
        # Offener Qualifier läuft schon: die Anmeldung gehört (wie immer) zu Spiel 1 und gilt
        # für alle Spiele, die noch kommen -- auch wenn Spiel 1 schon gewertet ist.
        round_row = first_game(conn, any_row)
        round_id = round_row["id"]
    if not round_row:
        conn.close()
        return jsonify({"error": "Runde nicht gefunden."}), 404

    team_size = round_row["team_size"]
    entry_fee = round_row["entry_fee"]

    if registration_closed(round_row):
        conn.close()
        return jsonify({"error": "Die Anmeldung für diese Runde ist geschlossen."}), 400
    if registration_not_open_yet(round_row):
        conn.close()
        opens = berlin_time(parse_iso(registration_opens_at(round_row)))
        return jsonify({"error": f"Die Anmeldung öffnet am {opens.strftime('%d.%m. um %H:%M')} Uhr.",
                        "code": "registration_not_open"}), 400
    if not late and parse_iso(round_row["starts_at"]) <= datetime.now(timezone.utc):
        conn.close()
        return jsonify({"error": "Diese Runde hat bereits begonnen – ein Beitritt ist nicht mehr möglich."}), 400
    final_trow = tournament_row(conn, round_row) if round_row["tournament_id"] else None
    if final_trow is not None and tournament_format(final_trow) == "final":
        conn.close()
        return jsonify({"error": "Ins Finale kommst du nur über die Qualifier – Qualifizierte werden automatisch angemeldet.",
                        "code": "final_qualified_only"}), 400
    if round_row["tournament_id"] and (round_row["game_no"] or 1) > 1:
        conn.close()
        return jsonify({"error": "Melde dich für Spiel 1 an – damit bist du automatisch für alle Spiele des Turniers angemeldet."}), 400

    already_joined = conn.execute(
        "SELECT 1 FROM scrim_participants WHERE round_id = ? AND user_id = ?",
        (round_id, user_id),
    ).fetchone()
    if already_joined:
        conn.close()
        return jsonify({"error": "Du bist bereits in dieser Runde."}), 400

    if not has_epic_linked(conn, user_id):
        conn.close()
        return jsonify({
            "error": "Bitte verknüpfe zuerst deinen Epic Games Account, bevor du einer "
                     "Scrim-Runde beitreten kannst.",
            "code": "epic_not_linked",
        }), 400

    if team_size <= 1 and final_trow is not None and already_qualified_for_final(conn, final_trow, [user_id]):
        conn.close()
        return jsonify({"error": "Du bist schon fürs Finale qualifiziert – weitere Qualifier brauchst du nicht mehr.",
                        "code": "already_qualified"}), 400

    if team_size <= 1:
        via_invite, slot_error = claim_round_slot(conn, round_row)
        if slot_error:
            conn.close()
            return jsonify({"error": slot_error}), 400

        entry_source = pay_entry(conn, user_id, entry_fee, round_id)
        entry_paid = entry_source is not None

        conn.execute(
            "INSERT INTO scrim_participants (round_id, user_id, entry_paid, status, entry_source, via_invite) VALUES (?, ?, ?, 'accepted', ?, ?)",
            (round_id, user_id, 1 if entry_paid else 0, entry_source, via_invite),
        )
        mirror_tournament_entry(conn, round_row, user_id)
        conn.commit()
        credits = get_credits(conn, user_id)
        free_credits = get_free_credits(conn, user_id)
        guthaben_cents = get_guthaben_cents(conn, user_id)
        welcome_credits = get_welcome_credits(conn, user_id)
        conn.close()
        return jsonify({
            "ok": True, "entryPaid": entry_paid, "credits": credits, "freeCredits": free_credits,
            "guthabenCents": guthaben_cents, "entrySource": entry_source, "welcomeCredits": welcome_credits,
        })

    # Team-Runde (Duo/Trio): erfordert ein volles, einsatzbereites Team passender Größe.
    team_id = data.get("teamId")
    pay_for_teammates = bool(data.get("payForTeammates"))
    if not team_id:
        # Neue Anmeldung ohne Team: allein anmelden, Runden-Team entsteht automatisch,
        # den Mate lädt man danach direkt in der Runde ein.
        if final_trow is not None and already_qualified_for_final(conn, final_trow, [user_id]):
            conn.close()
            return jsonify({"error": "Du bist schon fürs Finale qualifiziert – weitere Qualifier brauchst du nicht mehr.",
                            "code": "already_qualified"}), 400
        via_invite, slot_error = claim_round_slot(conn, round_row, 1)
        if slot_error:
            conn.close()
            return jsonify({"error": slot_error}), 400
        entry_source = pay_entry(conn, user_id, entry_fee, round_id)
        if entry_fee > 0 and entry_source is None:
            conn.close()
            return jsonify({"error": f"Nicht genug Tokens ({entry_fee} benötigt).", "code": "not_enough_tokens"}), 400
        new_team = create_round_team(conn, round_row, user_id)
        conn.execute(
            "INSERT INTO scrim_participants (round_id, user_id, entry_paid, team_id, status, entry_source, via_invite) "
            "VALUES (?, ?, 1, ?, 'accepted', ?, ?)", (round_id, user_id, new_team, entry_source, via_invite))
        mirror_tournament_entry(conn, round_row)
        conn.commit()
        out = {"ok": True, "teamId": new_team, "credits": get_credits(conn, user_id),
               "freeCredits": get_free_credits(conn, user_id), "guthabenCents": get_guthaben_cents(conn, user_id),
               "welcomeCredits": get_welcome_credits(conn, user_id)}
        conn.close()
        return jsonify(out)

    team_row = conn.execute("SELECT * FROM teams WHERE id = ?", (team_id,)).fetchone()
    if not team_row:
        conn.close()
        return jsonify({"error": "Team nicht gefunden."}), 404
    if team_row["owner_id"] != user_id:
        conn.close()
        return jsonify({"error": "Nur der Team-Owner kann das Team für eine Runde anmelden."}), 403
    if team_row["size"] != team_size:
        conn.close()
        return jsonify({"error": f"Für diese Runde wird ein Team mit {team_size} Spielern benötigt."}), 400

    members = conn.execute(
        "SELECT user_id FROM team_members WHERE team_id = ?", (team_id,)
    ).fetchall()
    member_ids = [m["user_id"] for m in members]
    if len(member_ids) != team_size:
        conn.close()
        return jsonify({"error": "Dein Team ist nicht voll und einsatzbereit."}), 400
    if final_trow is not None and already_qualified_for_final(conn, final_trow, member_ids):
        conn.close()
        return jsonify({"error": "Ihr seid schon fürs Finale qualifiziert – weitere Qualifier-Tage braucht ihr nicht mehr.",
                        "code": "already_qualified"}), 400

    via_invite, slot_error = claim_round_slot(conn, round_row, team_size)
    if slot_error:
        conn.close()
        return jsonify({"error": slot_error}), 400

    existing = conn.execute(
        f"SELECT user_id FROM scrim_participants WHERE round_id = ? AND user_id IN ({','.join('?' * len(member_ids))})",
        (round_id, *member_ids),
    ).fetchall()
    if existing:
        conn.close()
        return jsonify({"error": "Ein Team-Mitglied ist bereits in dieser Runde."}), 400

    if pay_for_teammates:
        total_cost = entry_fee * team_size
        credits = get_credits(conn, user_id)
        if credits < total_cost:
            conn.close()
            return jsonify({"error": f"Nicht genug Tokens, um für das ganze Team ({total_cost} Tokens) zu bezahlen."}), 400
        owner_plan = conn.execute("SELECT plan_credits FROM users WHERE id = ?", (user_id,)).fetchone()["plan_credits"]
        owner_source = "plan" if owner_plan >= total_cost else "credits"
        if owner_source == "plan":
            conn.execute("UPDATE users SET plan_credits = plan_credits - ? WHERE id = ?", (total_cost, user_id))
        add_credits(conn, user_id, -total_cost, "match_entry_team", str(round_id))
        for member_id in member_ids:
            status = "accepted" if member_id == user_id else "pending"
            conn.execute(
                "INSERT INTO scrim_participants (round_id, user_id, entry_paid, team_id, status, entry_source, via_invite) VALUES (?, ?, 1, ?, ?, ?, ?)",
                (round_id, member_id, team_id, status, owner_source if member_id == user_id else "credits", via_invite),
            )
            if status == "pending":
                notify_match_request(conn, member_id, user_id, team_row["name"], round_id)
    else:
        owner_source = pay_entry(conn, user_id, entry_fee, round_id)
        owner_entry_paid = owner_source is not None
        conn.execute(
            "INSERT INTO scrim_participants (round_id, user_id, entry_paid, team_id, status, entry_source, via_invite) VALUES (?, ?, ?, ?, 'accepted', ?, ?)",
            (round_id, user_id, 1 if owner_entry_paid else 0, team_id, owner_source, via_invite),
        )
        for member_id in member_ids:
            if member_id == user_id:
                continue
            if entry_fee <= 0 and has_epic_linked(conn, member_id):
                # Gratis-Runde: nichts zu bezahlen -- der Teammate ist sofort mit dabei
                # (sonst ginge ein Duo leer aus, nur weil einer vergisst zu bestätigen).
                # Er erfährt es und kann die Anmeldung selbst wieder zurückziehen.
                conn.execute(
                    "INSERT INTO scrim_participants (round_id, user_id, entry_paid, team_id, status, entry_source, via_invite) "
                    "VALUES (?, ?, 1, ?, 'accepted', 'credits', ?)",
                    (round_id, member_id, team_id, via_invite),
                )
                owner = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
                create_notification(
                    conn, member_id, "match_joined",
                    f"Angemeldet: {round_display_name(round_row, with_game=False)}",
                    f"{(owner['username'] if owner else None) or 'Dein Mate'} hat euch angemeldet – du bist dabei.",
                    link=f"round:{round_id}")
                continue
            conn.execute(
                "INSERT INTO scrim_participants (round_id, user_id, entry_paid, team_id, status, via_invite) VALUES (?, ?, 0, ?, 'pending', ?)",
                (round_id, member_id, team_id, via_invite),
            )
            notify_match_request(conn, member_id, user_id, team_row["name"], round_id)

    mirror_tournament_entry(conn, round_row)
    close_full_team_round(conn, conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone())
    conn.commit()
    credits = get_credits(conn, user_id)
    free_credits = get_free_credits(conn, user_id)
    guthaben_cents = get_guthaben_cents(conn, user_id)
    welcome_credits = get_welcome_credits(conn, user_id)
    conn.close()
    return jsonify({
        "ok": True, "credits": credits, "freeCredits": free_credits, "guthabenCents": guthaben_cents,
        "welcomeCredits": welcome_credits,
    })


# ---------------------------------------------------------------------------
# Runden-Teams: Duo/Trio-Anmeldung allein + Mate direkt in der Runde einladen
# ---------------------------------------------------------------------------
def create_round_team(conn, round_row, user_id):
    first = first_game(conn, round_row)
    name = get_or_create_username(conn, user_id) or "Team"
    team_id = conn.execute("INSERT INTO teams (name, icon, size, owner_id, round_scope) VALUES (?, '👥', ?, ?, ?)",
                           (name[:25], first["team_size"] or 2, user_id, first["id"])).lastrowid
    conn.execute("INSERT INTO team_members (team_id, user_id) VALUES (?, ?)", (team_id, user_id))
    return team_id


def rename_round_team(conn, team_id):
    """Runden-Team heißt wie seine Spieler ("anna & ben") -- so steht es im Leaderboard."""
    team = conn.execute("SELECT owner_id, round_scope FROM teams WHERE id = ?", (team_id,)).fetchone()
    if not team or team["round_scope"] is None:
        return
    rows = conn.execute("SELECT u.id, u.username FROM team_members tm JOIN users u ON u.id = tm.user_id "
                        "WHERE tm.team_id = ? ORDER BY tm.joined_at, u.username", (team_id,)).fetchall()
    names = [r["username"] or "?" for r in sorted(rows, key=lambda r: r["id"] != team["owner_id"])]
    name = " & ".join(names) if names else "Team"
    conn.execute("UPDATE teams SET name = ? WHERE id = ?", (name[:60], team_id))


def round_team_of(conn, first_id, user_id):
    """(team_row, members) des Teams, mit dem user_id in Spiel 1 angemeldet ist."""
    row = conn.execute("SELECT team_id FROM scrim_participants WHERE round_id = ? AND user_id = ?",
                       (first_id, user_id)).fetchone()
    if not row or row["team_id"] is None:
        return None, []
    team = conn.execute("SELECT * FROM teams WHERE id = ?", (row["team_id"],)).fetchone()
    members = [r["user_id"] for r in conn.execute(
        "SELECT user_id FROM scrim_participants WHERE round_id = ? AND team_id = ?", (first_id, row["team_id"])).fetchall()]
    return team, members


def cancel_team_invites(conn, team_id, status="cancelled"):
    conn.execute("UPDATE round_team_invites SET status = ?, decided_at = ? WHERE team_id = ? AND status = 'pending'",
                 (status, now_iso(), team_id))


def remove_from_round_team(conn, first, user_id, notify=True, actor_id=None):
    """Nimmt user_id aus seinem Team in dieser Runde (Turnier: allen Spielen) und
    erstattet seine Gebühr. Bleibt niemand übrig, verschwindet das Runden-Team samt
    offener Einladungen; geht der Captain, wird der nächste Spieler Captain. Committet nicht."""
    team, members = round_team_of(conn, first["id"], user_id)
    refund_round_entries(conn, first["id"], [user_id])
    refund_welcome_entry(conn, first["id"], user_id)
    conn.execute("DELETE FROM scrim_participants WHERE round_id = ? AND user_id = ?", (first["id"], user_id))
    if team is None:
        mirror_tournament_entry(conn, first)
        return
    rest = [m for m in members if m != user_id]
    if team["round_scope"] is not None:
        conn.execute("DELETE FROM team_members WHERE team_id = ? AND user_id = ?", (team["id"], user_id))
        if not rest:
            cancel_team_invites(conn, team["id"])
            conn.execute("DELETE FROM team_members WHERE team_id = ?", (team["id"],))
            conn.execute("DELETE FROM teams WHERE id = ?", (team["id"],))
        else:
            if team["owner_id"] == user_id:
                conn.execute("UPDATE teams SET owner_id = ? WHERE id = ?", (rest[0], team["id"]))
            rename_round_team(conn, team["id"])
    if notify and rest:
        name = get_or_create_username(conn, user_id) or "Ein Spieler"
        for uid in rest:
            create_notification(
                conn, uid, "team_withdrawn", f"{round_display_name(first, with_game=False)}: Team geändert",
                (f"{name} wurde aus eurem Team entfernt." if actor_id and actor_id != user_id else
                 f"{name} hat euer Team verlassen.") + " Du bleibst angemeldet und kannst jemand Neues einladen.",
                link=f"round:{first['id']}")
    mirror_tournament_entry(conn, first)


def split_from_round_team(conn, first, user_id, actor_id=None):
    """Team wechseln: user_id verlässt sein Team, BLEIBT aber angemeldet (allein, mit eigenem
    Runden-Team) und kann gleich einen neuen Mate einladen. Gebühren bleiben, wie sie sind.
    Der Rest des alten Teams bleibt ebenfalls angemeldet. Committet nicht."""
    team, members = round_team_of(conn, first["id"], user_id)
    if team is None or len(members) <= 1:
        return False
    rest = [m for m in members if m != user_id]
    conn.execute("DELETE FROM team_members WHERE team_id = ? AND user_id = ?", (team["id"], user_id))
    if team["owner_id"] == user_id:
        conn.execute("UPDATE teams SET owner_id = ? WHERE id = ?", (rest[0], team["id"]))
    new_team = create_round_team(conn, first, user_id)
    conn.execute("UPDATE scrim_participants SET team_id = ?, status = 'accepted' WHERE round_id = ? AND user_id = ?",
                 (new_team, first["id"], user_id))
    rename_round_team(conn, team["id"])
    name = get_or_create_username(conn, user_id) or "Ein Spieler"
    title = f"{round_display_name(first, with_game=False)}: Team geändert"
    for uid in rest:
        create_notification(conn, uid, "team_withdrawn", title,
                            (f"{name} wurde aus eurem Team entfernt." if actor_id and actor_id != user_id
                             else f"{name} hat euer Team verlassen.") + " Lade jemand Neues ein.",
                            link=f"round:{first['id']}")
    if actor_id and actor_id != user_id:
        create_notification(conn, user_id, "team_withdrawn", title,
                            "Du wurdest aus dem Team entfernt, bist aber weiter angemeldet – lade einen neuen Mate ein.",
                            link=f"round:{first['id']}")
    mirror_tournament_entry(conn, first)
    return True


def round_team_view(conn, round_row, user_id):
    """Für die Rundenseite: eigenes Team (Plätze, Einladungen) und eingehende Einladungen."""
    if not user_id or (round_row["team_size"] or 1) <= 1:
        return None
    first = first_game(conn, round_row)
    incoming = [{"id": r["id"], "from": r["username"] or "?", "teamName": r["team_name"]}
                for r in conn.execute(
                    "SELECT i.id, u.username, t.name AS team_name FROM round_team_invites i "
                    "JOIN users u ON u.id = i.inviter_id JOIN teams t ON t.id = i.team_id "
                    "WHERE i.round_id = ? AND i.invitee_id = ? AND i.status = 'pending' ORDER BY i.id",
                    (first["id"], user_id)).fetchall()]
    team, members = round_team_of(conn, first["id"], user_id)
    out = {"size": first["team_size"] or 2, "incoming": incoming, "firstRoundId": first["id"]}
    if team is not None:
        out["sent"] = [{"id": r["id"], "userId": r["invitee_id"], "username": r["username"] or "?"}
                       for r in conn.execute(
                           "SELECT i.id, i.invitee_id, u.username FROM round_team_invites i JOIN users u ON u.id = i.invitee_id "
                           "WHERE i.team_id = ? AND i.status = 'pending' ORDER BY i.id", (team["id"],)).fetchall()]
        out["roundTeam"] = team["round_scope"] is not None
    return out


def late_entry_open(conn, round_row):
    """Offener Qualifier: Anmelden und den Mate hinzufügen geht auch noch, während das
    Turnier läuft -- bis das letzte Spiel beginnt. Wer erst dann vollständig ist,
    bekommt den Code ab dem nächsten Spiel. (Abmelden/Team verlassen bleibt ab dem
    Start gesperrt, sonst ließe sich ein gutes Ergebnis "mitnehmen".)"""
    if not round_row or not round_row["tournament_id"]:
        return False
    trow = tournament_row(conn, round_row)
    if trow is None or not tournament_open_lobby(trow) or tournament_format(trow) != "qualifier" or trow["settled_at"]:
        return False
    # Nicht nach Uhrzeit (Turnierspiele verschieben sich ständig), sondern nach dem echten
    # Start: offen, solange ein Spiel noch keinen Code hat -- und noch kurz nach dem Code
    # (Lobby-Beitritt), damit ein Nachzügler-Duo das letzte Spiel noch mitspielen kann.
    now = datetime.now(timezone.utc)
    for g in tournament_games(conn, trow["id"]):
        if g["status"] != "open":
            continue
        if not g["match_code"]:
            return True
        set_at = g["match_code_set_at"]
        if set_at and now - parse_iso(set_at) <= LATE_ENTRY_AFTER_CODE:
            return True
    return False


LATE_ENTRY_AFTER_CODE = timedelta(minutes=5)


FINAL_TEAM_LOCKED = ("Im Finale bleiben die Teams so, wie sie sich qualifiziert haben – kein Wechsel, kein "
                     "Verlassen. Kann jemand nicht spielen, bleibt sein Platz einfach frei.")


def is_final_round(conn, round_row):
    """Gehört die Runde zu einem Finale (Teilnehmer kommen nur über die Qualifier)?"""
    if not round_row or not round_row["tournament_id"]:
        return False
    trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (round_row["tournament_id"],)).fetchone()
    return trow is not None and tournament_format(trow) == "final"


def round_team_change_error(conn, round_row, adding=False, team_id=None):
    """Fehlertext, wenn sich an Team-Anmeldungen dieser Runde nichts mehr ändern darf.
    adding: jemand kommt dazu (einladen, annehmen) -- im offenen Qualifier auch noch
    während des Turniers erlaubt. Finale: nie (Teams stehen durch die Qualifikation fest)."""
    if is_final_round(conn, round_row):
        # Ausnahme: ein vom Admin nachgetragenes Team mit freiem Platz darf seinen Mate noch dazuholen
        if adding and team_id is not None and round_row:
            first = first_game(conn, round_row)
            n = conn.execute("SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ? AND team_id = ?",
                             (first["id"], team_id)).fetchone()["c"]
            if 0 < n < (first["team_size"] or 2):
                return None
        return FINAL_TEAM_LOCKED
    if adding and late_entry_open(conn, round_row):
        return None
    if not round_row or round_row["status"] != "open":
        return "Runde nicht gefunden oder nicht mehr offen."
    if entry_has_started(conn, round_row):
        return "Die Runde hat bereits begonnen – am Team lässt sich nichts mehr ändern."
    if registration_closed(round_row):
        return "Die Anmeldung für diese Runde ist geschlossen."
    return None


@app.route("/api/matches/<int:round_id>/team-invite", methods=["POST"])
@login_required
def api_round_team_invite(round_id):
    """Spieler in das eigene Team dieser Runde einladen (Suche per Spielername)."""
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    with _write_lock:
        conn = get_db()
        try:
            round_row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
            own = conn.execute("SELECT team_id FROM scrim_participants WHERE round_id = ? AND user_id = ?",
                               (first_game(conn, round_row)["id"], user_id)).fetchone() if round_row else None
            err = round_team_change_error(conn, round_row, adding=True, team_id=own["team_id"] if own else None)
            if err:
                return jsonify({"error": err}), 400
            first = first_game(conn, round_row)
            team, members = round_team_of(conn, first["id"], user_id)
            if team is None:
                return jsonify({"error": "Melde dich zuerst selbst für die Runde an."}), 400
            target_id = (data.get("userId") or "").strip()
            if not target_id and data.get("username"):
                t = conn.execute("SELECT id FROM users WHERE username = ? COLLATE NOCASE",
                                 ((data.get("username") or "").strip(),)).fetchone()
                target_id = t["id"] if t else ""
            target = conn.execute("SELECT id, username FROM users WHERE id = ?", (target_id,)).fetchone() if target_id else None
            if not target:
                return jsonify({"error": "Spieler nicht gefunden."}), 404
            if target["id"] == user_id:
                return jsonify({"error": "Du kannst dich nicht selbst einladen."}), 400
            if target["id"] in members:
                return jsonify({"error": "Der Spieler ist schon in deinem Team."}), 400
            pending = conn.execute("SELECT invitee_id FROM round_team_invites WHERE team_id = ? AND status = 'pending'",
                                   (team["id"],)).fetchall()
            if any(r["invitee_id"] == target["id"] for r in pending):
                return jsonify({"error": "Der Spieler ist schon eingeladen."}), 400
            size = first["team_size"] or 2
            if len(members) + len(pending) >= size:
                return jsonify({"error": "Euer Team ist schon voll (oder alle freien Plätze sind eingeladen)."}), 400
            other_team, other_members = round_team_of(conn, first["id"], target["id"])
            if other_team is not None and len(other_members) > 1:
                return jsonify({"error": f"{target['username']} ist schon mit einem anderen Team angemeldet."}), 400
            final_trow = tournament_row(conn, first)
            if final_trow is not None and already_qualified_for_final(conn, final_trow, [target["id"]]):
                return jsonify({"error": f"{target['username']} ist schon fürs Finale qualifiziert."}), 400
            inv_id = conn.execute("INSERT INTO round_team_invites (round_id, team_id, inviter_id, invitee_id, created_at) "
                                  "VALUES (?, ?, ?, ?, ?)", (first["id"], team["id"], user_id, target["id"], now_iso())).lastrowid
            if other_team is not None and len(other_members) == 1:
                # Schon allein (ohne Mate) für diese Runde angemeldet: gleich ins Team holen --
                # er wollte ja ohnehin mitspielen, eine extra Bestätigung würde nur hängen bleiben.
                inv = conn.execute("SELECT * FROM round_team_invites WHERE id = ?", (inv_id,)).fetchone()
                payload, status = accept_round_invite(conn, inv, target["id"], auto=True)
                if status == 200:
                    return jsonify({"ok": True, "autoJoined": True,
                                    "message": f"{target['username']} war schon angemeldet und ist jetzt in deinem Team."})
                conn.rollback()
                conn.execute("INSERT INTO round_team_invites (round_id, team_id, inviter_id, invitee_id, created_at) "
                             "VALUES (?, ?, ?, ?, ?)", (first["id"], team["id"], user_id, target["id"], now_iso()))
            inviter = get_or_create_username(conn, user_id) or "Ein Spieler"
            create_notification(
                conn, target["id"], "round_invite", f"Einladung: {round_display_name(first, with_game=False)}",
                f"{inviter} will mit dir spielen – nimm die Einladung in der Runde an.", link=f"round:{first['id']}")
            conn.commit()
            return jsonify({"ok": True})
        finally:
            conn.close()


def accept_round_invite(conn, inv, user_id, auto=False):
    """Einladung inv für user_id annehmen (auch automatisch, wenn er allein angemeldet ist).
    Liefert (antwort_dict, http_status). Committet bei Erfolg, rollt bei Fehler nicht zurück
    (der Aufrufer entscheidet)."""
    first = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (inv["round_id"],)).fetchone()
    err = round_team_change_error(conn, first, adding=True, team_id=inv["team_id"])
    if err:
        return {"error": err, "code": "round_started"}, 400
    if not has_epic_linked(conn, user_id):
        return {"error": "Verknüpfe zuerst deinen Epic Games Account (Profil → Verbindungen) – dann "
                                 "kannst du die Einladung annehmen.", "code": "epic_not_linked"}, 400
    final_trow = tournament_row(conn, first)
    if final_trow is not None and already_qualified_for_final(conn, final_trow, [user_id]):
        return {"error": "Du bist schon fürs Finale qualifiziert.", "code": "already_qualified"}, 400
    team = conn.execute("SELECT * FROM teams WHERE id = ?", (inv["team_id"],)).fetchone()
    members = [r["user_id"] for r in conn.execute(
        "SELECT user_id FROM scrim_participants WHERE round_id = ? AND team_id = ?",
        (first["id"], inv["team_id"])).fetchall()]
    if not team or not members:
        conn.execute("UPDATE round_team_invites SET status = 'cancelled', decided_at = ? WHERE id = ?",
                     (now_iso(), inv["id"]))
        conn.commit()
        return {"error": "Dieses Team ist nicht mehr angemeldet."}, 400
    if len(members) >= (first["team_size"] or 2):
        return {"error": "Das Team ist inzwischen voll."}, 400
    completing = len(members) + 1 >= (first["team_size"] or 2)
    cap_err = team_round_capacity_error(conn, first, (first["team_size"] or 2) if completing else 0)
    if cap_err:
        return {"error": cap_err, "code": "round_full"}, 400
    own_team, own_members = round_team_of(conn, first["id"], user_id)
    switched = False
    if own_team is not None or conn.execute(
            "SELECT 1 FROM scrim_participants WHERE round_id = ? AND user_id = ?", (first["id"], user_id)).fetchone():
        if len(own_members) > 1:
            return {"error": "Du bist schon mit einem Team angemeldet – verlasse es zuerst, um zu wechseln.",
                            "code": "in_other_team"}, 400
        # Allein angemeldet: wechselt ins neue Team (eigene Anmeldung + Einladungen fallen weg)
        remove_from_round_team(conn, first, user_id, notify=False)
        switched = True
    entry_source = pay_entry(conn, user_id, first["entry_fee"], first["id"])
    if (first["entry_fee"] or 0) > 0 and entry_source is None:
        conn.rollback()
        return {"error": f"Nicht genug Tokens ({first['entry_fee']} benötigt).",
                        "code": "not_enough_tokens"}, 400
    conn.execute(
        "INSERT INTO scrim_participants (round_id, user_id, entry_paid, team_id, status, entry_source, via_invite) "
        "VALUES (?, ?, 1, ?, 'accepted', ?, 0)", (first["id"], user_id, inv["team_id"], entry_source))
    if is_final_round(conn, first) and first["status"] != "open":
        # Laufendes Finale: der Mate kommt direkt in alle noch offenen Spiele
        for g in tournament_games(conn, first["tournament_id"]):
            if g["status"] == "open" and not conn.execute(
                    "SELECT 1 FROM scrim_participants WHERE round_id = ? AND user_id = ?", (g["id"], user_id)).fetchone():
                conn.execute("INSERT INTO scrim_participants (round_id, user_id, entry_paid, team_id, status, entry_source, "
                             "via_invite) VALUES (?, ?, 1, ?, 'accepted', 'qualified', 0)", (g["id"], user_id, inv["team_id"]))
    conn.execute("INSERT OR IGNORE INTO team_members (team_id, user_id) VALUES (?, ?)", (inv["team_id"], user_id))
    conn.execute("UPDATE round_team_invites SET status = 'accepted', decided_at = ? WHERE id = ?",
                 (now_iso(), inv["id"]))
    # Andere offene Einladungen an mich in dieser Runde erledigen sich.
    conn.execute("UPDATE round_team_invites SET status = 'cancelled', decided_at = ? WHERE round_id = ? "
                 "AND invitee_id = ? AND status = 'pending'", (now_iso(), first["id"], user_id))
    if len(members) + 1 >= (first["team_size"] or 2):
        cancel_team_invites(conn, inv["team_id"])
    rename_round_team(conn, inv["team_id"])
    mirror_tournament_entry(conn, first)
    close_full_team_round(conn, conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (first["id"],)).fetchone())
    name = get_or_create_username(conn, user_id) or "Dein Mate"
    rname = round_display_name(first, with_game=False)
    if auto:
        # Er war schon allein angemeldet: direkt ins Team geholt, ohne extra Bestätigung.
        inviter = get_or_create_username(conn, inv["inviter_id"]) or "Dein Mate"
        create_notification(conn, user_id, "match_joined", f"{rname}: du spielst jetzt mit {inviter}",
                            f"{inviter} hat dich in sein Team geholt – ihr seid zusammen angemeldet.",
                            link=f"round:{first['id']}")
    for uid in members:
        if auto and uid == inv["inviter_id"]:
            continue
        create_notification(conn, uid, "match_joined", f"{rname}: {name} ist dabei",
                            f"{name} ist jetzt in eurem Team – ihr seid zusammen angemeldet." if auto
                            else f"{name} hat deine Einladung angenommen – ihr seid zusammen angemeldet.",
                            link=f"round:{first['id']}")
    conn.commit()
    return {"ok": True, "switched": switched}, 200


def stuck_round_invites(conn):
    """Offene Einladungen in offenen Runden, bei denen der Eingeladene schon ALLEIN angemeldet
    ist und im Team des Einladenden noch Platz ist -- solche Paare hängen sonst getrennt fest."""
    out = []
    for inv in conn.execute(
            "SELECT i.*, r.team_size FROM round_team_invites i JOIN scrim_rounds r ON r.id = i.round_id "
            "WHERE i.status = 'pending' AND r.status = 'open' ORDER BY i.created_at").fetchall():
        own_team, own_members = round_team_of(conn, inv["round_id"], inv["invitee_id"])
        if own_team is None or len(own_members) != 1:
            continue
        members = conn.execute("SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ? AND team_id = ?",
                               (inv["round_id"], inv["team_id"])).fetchone()["c"]
        if not members or members >= (inv["team_size"] or 2):
            continue
        out.append(inv)
    return out


@app.route("/api/admin/stuck-invites", methods=["GET", "POST"])
@admin_required
def api_admin_stuck_invites():
    """GET: hängende Einladungen auflisten. POST: alle zusammenführen (wie ein Annehmen)."""
    with _write_lock:
        conn = get_db()
        try:
            rows = stuck_round_invites(conn)
            name = lambda uid: get_or_create_username(conn, uid) or uid
            listed = [{"inviteId": i["id"], "roundId": i["round_id"], "from": name(i["inviter_id"]),
                       "to": name(i["invitee_id"]), "at": i["created_at"]} for i in rows]
            if request.method == "GET":
                return jsonify({"invites": listed})
            done, failed = [], []
            for inv, info in zip(rows, listed):
                fresh = conn.execute("SELECT * FROM round_team_invites WHERE id = ?", (inv["id"],)).fetchone()
                if not fresh or fresh["status"] != "pending":
                    continue
                payload, status = accept_round_invite(conn, fresh, fresh["invitee_id"], auto=True)
                if status == 200:
                    done.append(info)
                else:
                    conn.rollback()
                    failed.append({**info, "error": payload.get("error")})
            return jsonify({"joined": done, "failed": failed})
        finally:
            conn.close()


@app.route("/api/matches/<int:round_id>/team-invites/<int:invite_id>/<action>", methods=["POST"])
@login_required
def api_round_team_invite_answer(round_id, invite_id, action):
    """Einladung annehmen/ablehnen (Eingeladener) oder zurückziehen (Team)."""
    user_id = session["user_id"]
    if action not in ("accept", "decline", "cancel"):
        return jsonify({"error": "Unbekannte Aktion."}), 404
    with _write_lock:
        conn = get_db()
        try:
            inv = conn.execute("SELECT * FROM round_team_invites WHERE id = ?", (invite_id,)).fetchone()
            if not inv or inv["status"] != "pending":
                return jsonify({"error": "Diese Einladung ist nicht mehr offen."}), 404
            first = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (inv["round_id"],)).fetchone()
            if action == "cancel":
                team, members = round_team_of(conn, inv["round_id"], user_id)
                if not team or team["id"] != inv["team_id"]:
                    return jsonify({"error": "Nur dein Team kann diese Einladung zurückziehen."}), 403
                conn.execute("UPDATE round_team_invites SET status = 'cancelled', decided_at = ? WHERE id = ?",
                             (now_iso(), invite_id))
                conn.commit()
                return jsonify({"ok": True})
            if inv["invitee_id"] != user_id:
                return jsonify({"error": "Diese Einladung ist nicht für dich."}), 403
            if action == "decline":
                conn.execute("UPDATE round_team_invites SET status = 'declined', decided_at = ? WHERE id = ?",
                             (now_iso(), invite_id))
                name = get_or_create_username(conn, user_id) or "Der Spieler"
                create_notification(conn, inv["inviter_id"], "team_withdrawn",
                                    f"{round_display_name(first, with_game=False)}: Einladung abgelehnt",
                                    f"{name} hat deine Einladung abgelehnt – du kannst jemand anderen einladen.",
                                    link=f"round:{first['id']}")
                conn.commit()
                return jsonify({"ok": True})
            payload, status = accept_round_invite(conn, inv, user_id)
            if status != 200:
                conn.rollback()
            return jsonify(payload), status
        finally:
            conn.close()


@app.route("/api/matches/<int:round_id>/team-leave", methods=["POST"])
@login_required
def api_round_team_leave(round_id):
    """Selbst aus dem Team dieser Runde austreten (abmelden) -- oder als Captain einen
    Mitspieler entfernen ({"userId": ...}). Vor dem Start."""
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    with _write_lock:
        conn = get_db()
        try:
            round_row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
            # "keep": Team wechseln -- man bleibt angemeldet und lädt einen neuen Mate ein
            # (im offenen Qualifier auch noch während des Turniers, wie das Einladen).
            keep = bool(data.get("keep"))
            err = round_team_change_error(conn, round_row, adding=keep)
            if err:
                return jsonify({"error": err}), 400
            first = first_game(conn, round_row)
            team, members = round_team_of(conn, first["id"], user_id)
            if team is None:
                return jsonify({"error": "Du bist mit keinem Team für diese Runde angemeldet."}), 400
            target = (data.get("userId") or user_id)
            if keep:
                if target != user_id and team["owner_id"] != user_id:
                    return jsonify({"error": "Nur der Captain kann Mitspieler entfernen."}), 403
                if target not in members or len(members) <= 1:
                    return jsonify({"error": "Du hast gerade keinen Mate im Team."}), 400
                split_from_round_team(conn, first, target, actor_id=user_id)
                conn.commit()
                return jsonify({"ok": True})
            if target != user_id:
                if team["owner_id"] != user_id:
                    return jsonify({"error": "Nur der Captain kann Mitspieler entfernen."}), 403
                if target not in members:
                    return jsonify({"error": "Der Spieler ist nicht in deinem Team."}), 400
                create_notification(conn, target, "team_withdrawn",
                                    f"{round_display_name(first, with_game=False)}: aus dem Team entfernt",
                                    "Du wurdest aus dem Team entfernt und bist für diese Runde nicht mehr angemeldet.",
                                    link=f"round:{first['id']}")
            remove_from_round_team(conn, first, target, actor_id=user_id)
            conn.commit()
            return jsonify({"ok": True})
        finally:
            conn.close()


def sync_tournament_entries(conn, tournament_id):
    """Mehrspiel-Turnier: die Anmeldung für Spiel 1 gilt für alle Spiele. Gleicht
    die Teilnehmerliste aller übrigen offenen Spiele an Spiel 1 an (Spieler, Team,
    Status) -- nach jedem Beitritt, jeder Team-Zusage/-Absage und jedem Abmelden.
    Ergebnisse (Platzierungen) in den anderen Spielen bleiben unberührt."""
    games = tournament_games(conn, tournament_id)
    if not games:
        return
    first = games[0]
    trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (tournament_id,)).fetchone()
    if trow is not None and tournament_format(trow) == "final" and first["status"] != "open":
        # Laufendes Finale: Wechsel (Ersatzspieler, nachgerückte Teams) stehen nur in den offenen
        # Spielen -- die gespielten Spiele sind keine Vorlage mehr.
        first = next((g for g in games if g["status"] == "open"), None)
        if first is None:
            return
        games = [g for g in games if g["id"] != first["id"] and (g["game_no"] or 1) > (first["game_no"] or 1)]
        games = [first] + games
    source = {r["user_id"]: r for r in conn.execute(
        "SELECT * FROM scrim_participants WHERE round_id = ?", (first["id"],)).fetchall()}
    # Qualifier: wer schon fürs Finale qualifiziert ist, spielt die übrigen Spiele nicht mehr.
    done = qualified_users(conn, tournament_id)
    for g in games[1:]:
        if g["status"] != "open":
            continue
        if done and parse_iso(g["starts_at"]) > datetime.now(timezone.utc):
            source_g = {u: r for u, r in source.items() if u not in done}
        else:
            source_g = source
        existing = {r["user_id"] for r in conn.execute(
            "SELECT user_id FROM scrim_participants WHERE round_id = ?", (g["id"],)).fetchall()}
        for uid, r in source_g.items():
            if uid in existing:
                conn.execute(
                    "UPDATE scrim_participants SET status = ?, team_id = ?, entry_paid = ?, entry_source = ?, via_invite = ? "
                    "WHERE round_id = ? AND user_id = ?",
                    (r["status"], r["team_id"], r["entry_paid"], r["entry_source"], r["via_invite"], g["id"], uid))
            else:
                conn.execute(
                    "INSERT INTO scrim_participants (round_id, user_id, entry_paid, team_id, status, entry_source, via_invite) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (g["id"], uid, r["entry_paid"], r["team_id"], r["status"], r["entry_source"], r["via_invite"]))
        for uid in existing - set(source_g):
            conn.execute("DELETE FROM scrim_participants WHERE round_id = ? AND user_id = ?", (g["id"], uid))


def mirror_tournament_entry(conn, round_row, user_id=None, remove=False):
    if round_row is not None and round_row["tournament_id"]:
        sync_tournament_entries(conn, round_row["tournament_id"])


def free_solo_entry_for_change(conn, round_id, user_id, allow_zero_fee=False, allow_paid=False):
    """Gemeinsame Prüfung für Upgrade/Abmelden: offene Solo-Runde, die noch nicht
    begonnen hat, und ein bestätigter Gratis-Beitritt (Free-Join) dieses Spielers.
    Mit allow_zero_fee zählt auch ein Beitritt zu einer Runde ohne Gebühr (0 Tokens).
    Rückgabe (round_row, None) oder (None, (fehlertext, http_status))."""
    round_row = conn.execute(
        "SELECT * FROM scrim_rounds WHERE id = ? AND status = 'open'", (round_id,)
    ).fetchone()
    if not round_row:
        return None, ("Runde nicht gefunden.", 404)
    if is_final_round(conn, round_row):
        return None, (FINAL_TEAM_LOCKED, 400)
    if round_row["tournament_id"]:
        # Mehrspiel-Turnier: die Anmeldung gehört zu Spiel 1 und gilt für alle Spiele --
        # ändern oder zurückziehen lässt sie sich nur, bevor das Turnier beginnt
        # (egal, auf der Seite welches Spiels man gerade ist).
        first = tournament_games(conn, round_row["tournament_id"])[0]
        if first["status"] != "open" or parse_iso(first["starts_at"]) <= datetime.now(timezone.utc):
            return None, ("Das Turnier hat bereits begonnen.", 400)
        round_row, round_id = first, first["id"]
    if parse_iso(round_row["starts_at"]) <= datetime.now(timezone.utc):
        return None, ("Die Runde hat bereits begonnen.", 400)
    part = conn.execute(
        "SELECT entry_paid, entry_source, team_id, status FROM scrim_participants WHERE round_id = ? AND user_id = ?",
        (round_id, user_id),
    ).fetchone()
    if not part or part["status"] != "accepted":
        return None, ("Du bist in dieser Runde nicht angemeldet.", 400)
    if part["team_id"] is not None or round_row["team_size"] > 1:
        return None, ("Bei Team-Runden ist das leider nicht möglich.", 400)
    # Änderbar: Gratis-Beitritt oder Beitritt mit Willkommens-Tokens.
    zero_fee = allow_zero_fee and round_row["entry_fee"] <= 0
    if part["entry_paid"] and part["entry_source"] != "welcome" and not zero_fee and not allow_paid:
        return None, ("Du spielst bereits mit Tokens.", 400)
    return round_row, None


def refund_welcome_entry(conn, round_id, user_id):
    """Gibt die für diese Runde gezahlten Willkommens-Tokens in den
    Willkommens-Topf zurück (Netto aus dem Transaktionslog)."""
    paid = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) AS net FROM credit_transactions WHERE user_id = ? AND meta = ? "
        "AND credit_type = 'welcome' AND reason IN ('match_entry', 'match_entry_refund')",
        (user_id, str(round_id)),
    ).fetchone()["net"]
    if paid < 0:
        add_welcome_credits(conn, user_id, -paid, "match_entry_refund", str(round_id))


@app.route("/api/matches/<int:round_id>/upgrade-entry", methods=["POST"])
@login_required
def api_matches_upgrade_entry(round_id):
    """Gratis-Beitritt nachträglich in einen Beitritt mit Tokens umwandeln, damit
    Gewinne aus dieser Runde auszahlungsfähig sind."""
    user_id = session["user_id"]
    conn = get_db()
    round_row, err = free_solo_entry_for_change(conn, round_id, user_id)
    if err:
        conn.close()
        return jsonify({"error": err[0]}), err[1]
    round_id = round_row["id"]          # bei Turnieren: Spiel 1 (dort liegt die Anmeldung)
    fee = round_row["entry_fee"]
    was_welcome = conn.execute(
        "SELECT entry_source FROM scrim_participants WHERE round_id = ? AND user_id = ?", (round_id, user_id)
    ).fetchone()["entry_source"] == "welcome"
    # Wechsel von Willkommens-Tokens auf eigene Tokens: nur mit eigenen zahlen.
    source = pay_entry(conn, user_id, fee, round_id, allow_welcome=not was_welcome)
    if source is None:
        conn.close()
        return jsonify({"error": f"Nicht genug Tokens — du brauchst {fee} Tokens.", "code": "not_enough_credits"}), 400
    if was_welcome:
        refund_welcome_entry(conn, round_id, user_id)
    conn.execute(
        "UPDATE scrim_participants SET entry_paid = 1, entry_source = ? WHERE round_id = ? AND user_id = ?",
        (source, round_id, user_id),
    )
    mirror_tournament_entry(conn, round_row)
    conn.commit()
    result = {
        "ok": True, "credits": get_credits(conn, user_id), "freeCredits": get_free_credits(conn, user_id),
        "guthabenCents": get_guthaben_cents(conn, user_id), "welcomeCredits": get_welcome_credits(conn, user_id),
    }
    conn.close()
    return jsonify(result)


@app.route("/api/matches/<int:round_id>/leave", methods=["POST"])
@login_required
def api_matches_leave(round_id):
    """Gratis-Beitritt oder Beitritt zu einer 0-Token-Runde zurückziehen (vor
    Rundenstart). Es wurde nichts bezahlt, also gibt es auch nichts zu erstatten."""
    user_id = session["user_id"]
    conn = get_db()
    round_row, err = free_solo_entry_for_change(conn, round_id, user_id, allow_zero_fee=True, allow_paid=True)
    if err:
        conn.close()
        return jsonify({"error": err[0]}), err[1]
    round_id = round_row["id"]          # bei Turnieren: Spiel 1 (dort liegt die Anmeldung)
    part = conn.execute("SELECT entry_paid, entry_source FROM scrim_participants WHERE round_id = ? AND user_id = ?",
                        (round_id, user_id)).fetchone()
    refunded = 0
    if part and part["entry_source"] == "welcome":
        refund_welcome_entry(conn, round_id, user_id)
    elif part and part["entry_paid"]:
        # Mit Tokens beigetreten: Teilnahmegebühr komplett zurück (vor dem Start)
        before = get_credits(conn, user_id)
        refund_round_entries(conn, round_id, [user_id])
        refunded = get_credits(conn, user_id) - before
    conn.execute("DELETE FROM scrim_participants WHERE round_id = ? AND user_id = ?", (round_id, user_id))
    mirror_tournament_entry(conn, round_row, user_id, remove=True)
    conn.commit()
    welcome_credits = get_welcome_credits(conn, user_id)
    credits = get_credits(conn, user_id)
    conn.close()
    return jsonify({"ok": True, "welcomeCredits": welcome_credits, "credits": credits, "refunded": refunded})


@app.route("/api/matches/requests")
@login_required
def api_matches_requests():
    user_id = session["user_id"]
    conn = get_db()
    rows = conn.execute(
        """
        SELECT scrim_participants.*, scrim_rounds.mode AS mode, scrim_rounds.region AS region,
               scrim_rounds.starts_at AS starts_at, scrim_rounds.entry_fee AS entry_fee,
               teams.name AS team_name, teams.icon AS team_icon, users.username AS owner_username
        FROM scrim_participants
        JOIN scrim_rounds ON scrim_rounds.id = scrim_participants.round_id
        LEFT JOIN teams ON teams.id = scrim_participants.team_id
        LEFT JOIN users ON users.id = teams.owner_id
        WHERE scrim_participants.user_id = ? AND scrim_participants.status = 'pending'
          AND COALESCE(scrim_rounds.game_no, 1) = 1
          AND scrim_rounds.status = 'open' AND scrim_rounds.starts_at > ?
        ORDER BY scrim_participants.joined_at ASC
        """,
        (user_id, now_iso()),
    ).fetchall()
    conn.close()
    return jsonify({
        "requests": [
            {
                "roundId": r["round_id"],
                "mode": r["mode"],
                "region": r["region"],
                "startsAt": r["starts_at"],
                "entryFee": r["entry_fee"],
                "entryPaid": bool(r["entry_paid"]),
                "teamName": r["team_name"],
                "teamIcon": r["team_icon"],
                "invitedBy": r["owner_username"],
            }
            for r in rows
        ]
    })


def entry_has_started(conn, round_row):
    """Hat die Runde begonnen (bei einem Turnier: Spiel 1)? Ab dann lässt sich an
    einer Anmeldung nichts mehr ändern -- kein Beitritt, kein Abmelden, und auch
    eine Team-Anfrage kann nicht mehr angenommen oder abgelehnt werden. Sonst
    könnte ein Mitspieler das Ergebnis abwarten und erst dann zusagen (und
    zahlen) oder absagen (und dem Owner die Gebühr zurückholen)."""
    starts = parse_iso(round_row["starts_at"])
    if round_row["tournament_id"]:
        games = tournament_games(conn, round_row["tournament_id"])
        if games:
            starts = parse_iso(games[0]["starts_at"])
    return starts <= datetime.now(timezone.utc)


REQUEST_EXPIRED_ERROR = "Die Runde hat bereits begonnen – die Anfrage ist abgelaufen."


@app.route("/api/matches/requests/<int:round_id>/accept", methods=["POST"])
@login_required
def api_matches_requests_accept(round_id):
    user_id = session["user_id"]
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM scrim_participants WHERE round_id = ? AND user_id = ? AND status = 'pending'",
        (round_id, user_id),
    ).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Anfrage nicht gefunden."}), 404

    round_row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not round_row or round_row["status"] != "open":
        conn.execute("DELETE FROM scrim_participants WHERE round_id = ? AND user_id = ?", (round_id, user_id))
        conn.commit()
        conn.close()
        return jsonify({"error": "Runde ist nicht mehr offen."}), 400
    if entry_has_started(conn, round_row):
        conn.close()
        return jsonify({"error": REQUEST_EXPIRED_ERROR, "code": "round_started"}), 400

    if not has_epic_linked(conn, user_id):
        conn.close()
        return jsonify({
            "error": "Bitte verknüpfe zuerst deinen Epic Games Account, bevor du eine "
                     "Team-Anfrage annehmen kannst.",
            "code": "epic_not_linked",
        }), 400

    entry_paid = bool(row["entry_paid"])
    entry_source = row["entry_source"]
    if not entry_paid:
        entry_source = pay_entry(conn, user_id, round_row["entry_fee"], round_id)
        entry_paid = entry_source is not None

    conn.execute(
        "UPDATE scrim_participants SET status = 'accepted', entry_paid = ?, entry_source = ? WHERE round_id = ? AND user_id = ?",
        (1 if entry_paid else 0, entry_source, round_id, user_id),
    )
    mirror_tournament_entry(conn, round_row)
    conn.commit()
    credits = get_credits(conn, user_id)
    free_credits = get_free_credits(conn, user_id)
    guthaben_cents = get_guthaben_cents(conn, user_id)
    welcome_credits = get_welcome_credits(conn, user_id)
    conn.close()
    return jsonify({
        "ok": True, "credits": credits, "freeCredits": free_credits, "guthabenCents": guthaben_cents,
        "welcomeCredits": welcome_credits,
    })


@app.route("/api/matches/requests/<int:round_id>/decline", methods=["POST"])
@login_required
def api_matches_requests_decline(round_id):
    user_id = session["user_id"]
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM scrim_participants WHERE round_id = ? AND user_id = ? AND status = 'pending'",
        (round_id, user_id),
    ).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Anfrage nicht gefunden."}), 404

    round_row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not round_row or round_row["status"] != "open":
        # Runde schon abgerechnet oder storniert (dann wurde bereits erstattet):
        # die liegengebliebene Anfrage nur noch entfernen, nichts zurückzahlen.
        conn.execute("DELETE FROM scrim_participants WHERE round_id = ? AND user_id = ?", (round_id, user_id))
        conn.commit()
        conn.close()
        return jsonify({"ok": True})
    if entry_has_started(conn, round_row):
        conn.close()
        return jsonify({"error": REQUEST_EXPIRED_ERROR, "code": "round_started"}), 400

    if row["team_id"]:
        # Ohne dieses Mitglied ist das Team nicht vollständig: die ganze Team-Anmeldung
        # wird zurückgezogen (Gebühren zurück, auch eine vom Owner mitbezahlte), der
        # Owner und die übrigen Mitglieder erfahren es und können sich neu anmelden.
        withdraw_team_entry(conn, round_row, row["team_id"], user_id, declined=True)
    else:
        conn.execute("DELETE FROM scrim_participants WHERE round_id = ? AND user_id = ?", (round_id, user_id))
        mirror_tournament_entry(conn, round_row)
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/matches/<int:round_id>/team-withdraw", methods=["POST"])
@login_required
def api_matches_team_withdraw(round_id):
    """Der Team-Owner zieht die Anmeldung seines Teams vor dem Start zurück
    (z. B. weil der Teammate nicht bestätigt). Bezahlte Gebühren werden erstattet."""
    user_id = session["user_id"]
    conn = get_db()
    try:
        round_row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
        if not round_row or round_row["status"] != "open":
            return jsonify({"error": "Runde nicht gefunden oder nicht mehr offen."}), 404
        if is_final_round(conn, round_row):
            return jsonify({"error": FINAL_TEAM_LOCKED, "code": "final_locked"}), 400
        if entry_has_started(conn, round_row):
            return jsonify({"error": "Die Runde hat bereits begonnen – abmelden geht nicht mehr.", "code": "round_started"}), 400
        first = first_game(conn, round_row)
        me = conn.execute("SELECT team_id FROM scrim_participants WHERE round_id = ? AND user_id = ?",
                          (first["id"], user_id)).fetchone()
        if not me or me["team_id"] is None:
            return jsonify({"error": "Du bist mit keinem Team für diese Runde angemeldet."}), 400
        team = conn.execute("SELECT owner_id FROM teams WHERE id = ?", (me["team_id"],)).fetchone()
        # Gratis-Runden: jedes Mitglied darf zurückziehen (es wurde ja ohne Bestätigung mit angemeldet).
        if not team or (team["owner_id"] != user_id and (first["entry_fee"] or 0) > 0):
            return jsonify({"error": "Nur der Team-Owner kann die Team-Anmeldung zurückziehen."}), 403
        refunded = withdraw_team_entry(conn, round_row, me["team_id"], user_id)
        conn.commit()
        return jsonify({"ok": True, "refunded": user_id in refunded, "credits": get_credits(conn, user_id)})
    finally:
        conn.close()


# ==================== ScrimPass Companion Client ====================
# Der Companion-Client ist eine separate Windows-Anwendung (siehe /client),
# die vor Rundenstart aktiviert wird und Match-Ergebnisse automatisch aus
# Fortnites lokalem Log erkennt und meldet. Authentifizierung läuft NICHT
# über das Session-Cookie (Desktop-App, kein Browser), sondern über einen
# langlebigen Bearer-Token, den man einmalig per Pairing-Code verknüpft.

def client_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return jsonify({"error": "Kein gültiger Client-Token."}), 401
        token = auth[len("Bearer "):].strip()
        conn = get_db()
        row = conn.execute(
            "SELECT user_id FROM client_tokens WHERE token = ?", (token,)
        ).fetchone()
        if not row:
            conn.close()
            return jsonify({"error": "Kein gültiger Client-Token."}), 401
        user_row = conn.execute(
            "SELECT banned, ban_reason FROM users WHERE id = ?", (row["user_id"],)
        ).fetchone()
        if user_row and user_row["banned"]:
            conn.close()
            return jsonify({"error": "Dein Konto wurde gesperrt.", "banReason": user_row["ban_reason"]}), 403
        version = request.headers.get(CLIENT_VERSION_HEADER, "").strip()[:20]
        version = version if parse_client_version(version) else None
        conn.execute(
            "UPDATE client_tokens SET last_used_at = ?, client_version = ? WHERE token = ?",
            (now_iso(), version, token),
        )
        conn.commit()
        conn.close()
        request.client_user_id = row["user_id"]
        request.client_version = version
        request.client_outdated = client_version_outdated(version)
        return view(*args, **kwargs)
    return wrapped


# Höchstens so oft bekommt ein Spieler den Hinweis "SP-Client veraltet".
CLIENT_OUTDATED_NOTICE_EVERY = timedelta(hours=12)


def notify_client_outdated(conn, user_id):
    """Glocken-Hinweis (mit Pop-up) an einen Spieler, dessen SP-Client zu alt ist.
    Committet nicht selbst."""
    since = (datetime.now(timezone.utc) - CLIENT_OUTDATED_NOTICE_EVERY).strftime("%Y-%m-%d %H:%M:%S")
    recent = conn.execute(
        "SELECT 1 FROM notifications WHERE user_id = ? AND type = 'client_outdated' AND created_at >= ?",
        (user_id, since),
    ).fetchone()
    if not recent:
        create_notification(
            conn, user_id, "client_outdated", "SP-Client veraltet – bitte neu herunterladen",
            "Lade die neue Version herunter, sonst wird nichts gewertet.",
            link="spclient",
        )


def client_outdated_response(user_id):
    """Antwort auf Meldungen/Replays eines zu alten Clients: nichts davon wird
    verwertet, der Spieler bekommt einen Hinweis auf der Seite."""
    conn = get_db()
    notify_client_outdated(conn, user_id)
    conn.commit()
    conn.close()
    return jsonify({
        "error": "Dein SP-Client ist veraltet – bitte auf der SP-Client-Seite neu herunterladen.",
        "code": "client_outdated", "minVersion": MIN_CLIENT_VERSION,
    }), 426


@app.route("/api/client/pair/exchange", methods=["POST"])
@limiter.limit("10 per minute")  # Schutz gegen Erraten des Pairing-Codes
def api_client_pair_exchange():
    """Von der Desktop-App aufgerufen (kein Login nötig — der Pairing-Code
    IST die Authentifizierung): tauscht den Code gegen einen dauerhaften
    Client-Token."""
    data = request.get_json(silent=True) or {}
    code = (data.get("code") or "").strip().upper()
    label = (data.get("label") or "").strip()[:80] or None
    if not code:
        return jsonify({"error": "Code fehlt."}), 400

    conn = get_db()
    row = conn.execute(
        "SELECT * FROM client_pair_codes WHERE code = ?", (code,)
    ).fetchone()
    if not row or row["used"] or parse_iso(row["expires_at"]) <= datetime.now(timezone.utc):
        conn.close()
        return jsonify({"error": "Code ungültig oder abgelaufen. Bitte neuen Code generieren."}), 400

    token = secrets.token_urlsafe(32)
    # Pro Konto gibt es immer nur EINE Client-Verbindung: wer den Client neu
    # herunterlädt (z. B. für eine neue Version), ersetzt damit die alte. Ein noch
    # laufender alter Client bekommt bei seiner nächsten Anfrage "nicht mehr
    # verbunden" und beendet sich -- niemand muss die alte Verbindung von Hand trennen.
    replaced = conn.execute("DELETE FROM client_tokens WHERE user_id = ?", (row["user_id"],)).rowcount
    conn.execute(
        "INSERT INTO client_tokens (user_id, token, label) VALUES (?, ?, ?)",
        (row["user_id"], token, label),
    )
    if replaced:
        app.logger.info("Client-Verbindung für %s ersetzt (%s alte entfernt).", row["user_id"], replaced)
    conn.execute("UPDATE client_pair_codes SET used = 1 WHERE code = ?", (code,))
    conn.commit()
    username = get_or_create_username(conn, row["user_id"])
    conn.close()
    return jsonify({"token": token, "username": username})


@app.route("/api/client/tokens")
@login_required
def api_client_tokens():
    conn = get_db()
    rows = conn.execute(
        "SELECT id, label, created_at, last_used_at, client_version FROM client_tokens WHERE user_id = ? ORDER BY created_at DESC",
        (session["user_id"],),
    ).fetchall()
    conn.close()
    # Der laufende Client meldet sich mindestens jede Minute -- 3 Min. ohne Meldung = aus.
    active_since = (datetime.now(timezone.utc) - timedelta(minutes=CLIENT_ACTIVE_MINUTES)).strftime("%Y-%m-%d %H:%M:%S")
    return jsonify({"tokens": [
        {"id": r["id"], "label": r["label"] or "ScrimPass-Client", "createdAt": r["created_at"], "lastUsedAt": r["last_used_at"],
         "clientVersion": r["client_version"],
         "active": bool(r["last_used_at"]) and r["last_used_at"].replace("T", " ")[:19] >= active_since,
         # Noch nie gemeldet = unbekannt, nicht veraltet.
         "outdated": bool(r["last_used_at"]) and client_version_outdated(r["client_version"])}
        for r in rows
    ], "minVersion": MIN_CLIENT_VERSION or None})


@app.route("/api/client/tokens/<int:token_id>", methods=["DELETE"])
@login_required
def api_client_token_revoke(token_id):
    conn = get_db()
    conn.execute(
        "DELETE FROM client_tokens WHERE id = ? AND user_id = ?", (token_id, session["user_id"])
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/client/me")
@client_required
def api_client_me():
    conn = get_db()
    username = get_or_create_username(conn, request.client_user_id)
    conn.close()
    return jsonify({"userId": request.client_user_id, "username": username})


# Zeitfenster für automatisch gemeldete Ergebnisse: ein Match darf schon kurz
# vor der offiziellen Startzeit beginnen (Lobby/Bus) und höchstens ein paar
# Stunden danach gemeldet werden. Verhindert, dass ein beliebiges anderes
# Match als Scrim-Ergebnis durchgeht. Das ist die eigentliche Sicherheits-
# grenze (gilt für JEDEN Aufruf von /report bzw. /replay, auch bei einem
# manipulierten Client) — muss zum client-seitigen MATCH_WINDOW_BEFORE in
# scrimpass_client.py passen.
CLIENT_MATCH_EARLIEST = timedelta(minutes=5)
CLIENT_REPORT_LATEST = timedelta(hours=3)
CLIENT_DOWNLOAD_CODE_TTL = timedelta(hours=12)

# Wer den Client bis zu dieser Zeit NACH dem offiziellen Rundenstart aktiviert,
# zählt noch als rechtzeitig -- reine Kulanz für Ladebildschirm-/Bus-Verzögerung,
# ändert nichts an der eigentlichen Sicherheitsgrenze oben (CLIENT_MATCH_EARLIEST/
# CLIENT_REPORT_LATEST gelten unverändert für das tatsächlich gespielte Match).
# Muss zum client-seitigen CLIENT_LATE_ACTIVATION_GRACE in scrimpass_client.py passen.
CLIENT_LATE_ACTIVATION_GRACE = timedelta(minutes=5)

# Runden schließen sich selbst ab, sobald jemand nachweislich Platz 1 erreicht
# hat (scrim_rounds.finished_at, siehe _mark_round_finished_if_winner_known)
# und seitdem diese Zeit vergangen ist -- ohne Admin-Bestätigung. Der Puffer
# lässt Zeit für Nachzügler-Meldungen (Replay-Upload, langsamerer Client)
# einlaufen, bevor Platzierungen/Credits final vergeben werden. Der Admin
# kann die Platzierungen danach trotzdem jederzeit von Hand korrigieren
# (siehe api_admin_match_results).
ROUND_AUTO_COMPLETE_DELAY = timedelta(minutes=15)
# Live-Leaderboard laufender Turnierspiele: so lange wird der berechnete Stand wiederverwendet
# (viele Spieler fragen die Seite gleichzeitig alle paar Sekunden ab).
LIVE_LB_CACHE_SECONDS = 10
_live_lb_cache = {}
# Offener Qualifier: nach der Hauptlobby-Bestätigung so schnell wird das Spiel gewertet.
LOBBY_CONFIRM_PUBLISH_AFTER = timedelta(minutes=3)
ROUND_STALE_FINISH = timedelta(minutes=90)
# Alle Plätze da: so kurz nach dem Matchende wird abgeschlossen und ausgezahlt
ROUND_COMPLETE_WHEN_FULL = timedelta(minutes=1)
# Spätestens so lange nach Start/Code gilt ein Spiel als beendet (fehlende Plätze kommen nach)
ROUND_LIVE_LIMIT = timedelta(minutes=40)
# Spätestens so lange nach dem Start gilt ein begonnenes Spiel als beendet und wird mit dem
# aktuellen Stand gewertet -- fehlende Platzierungen kommen mit späteren Replays nach.
ROUND_MAX_DURATION = timedelta(hours=3)


@app.route("/api/client/matches")
@client_required
def api_client_matches():
    """Runden, denen der Client-Nutzer als Spieler oder Team-Mitglied
    zugesagt hat und die noch nicht vorbei sind. Der Client aktiviert sich
    für diese Runden automatisch (siehe /activate) und verfolgt dann das
    Match."""
    user_id = request.client_user_id
    if request.client_outdated:
        # Ein veralteter Client bekommt keine Runden: er aktiviert sich nirgends,
        # meldet nichts -- und weil keine Runde ansteht, spielt ein Client ab 1.0.4
        # sein Auto-Update sofort ein, statt bis nach dem Turnier zu warten.
        conn = get_db()
        notify_client_outdated(conn, user_id)
        conn.commit()
        conn.close()
        return jsonify({"matches": [], "clientOutdated": True, "minVersion": MIN_CLIENT_VERSION})
    conn = get_db()
    # Ab 1.0.7 schickt der Client bei jeder Abfrage das in Fortnite angemeldete
    # Konto mit -- ein nur mit Namen eingetragenes Epic-Konto ist damit schon
    # zugeordnet, sobald Fortnite einmal lief, nicht erst im ersten Turnierspiel.
    header_id = request.headers.get("X-SP-Epic-Id")
    if header_id:
        try:
            if reconcile_epic_identity(conn, user_id, header_id,
                                       urllib.parse.unquote(request.headers.get("X-SP-Epic-Name") or "")):
                conn.commit()
        except Exception:
            app.logger.exception("Epic-Abgleich über /api/client/matches fehlgeschlagen")
            conn.rollback()
    rows = conn.execute(
        """
        SELECT scrim_rounds.*, scrim_participants.checked_in_at AS checked_in_at,
               scrim_participants.placement AS placement,
               scrim_participants.auto_reported AS auto_reported
        FROM scrim_participants
        JOIN scrim_rounds ON scrim_rounds.id = scrim_participants.round_id
        WHERE scrim_participants.user_id = ? AND scrim_participants.status = 'accepted'
          AND scrim_rounds.status = 'open'
        ORDER BY scrim_rounds.starts_at ASC
        """,
        (user_id,),
    ).fetchall()
    if user_id in ADMIN_USER_IDS or is_streamer(conn, user_id):
        # Streamer: sein Client verfolgt jedes offene Turnierspiel der nächsten Stunden, auch ohne
        # Anmeldung -- sein Zuschauer-Replay bis zum Matchende wertet das ganze Spiel. Admin: jede Runde.
        have = {r["id"] for r in rows}
        soon = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")
        only_tournaments = "" if user_id in ADMIN_USER_IDS else "AND tournament_id IS NOT NULL "
        extra = conn.execute(
            "SELECT scrim_rounds.*, NULL AS checked_in_at, NULL AS placement, 0 AS auto_reported FROM scrim_rounds "
            f"WHERE status = 'open' {only_tournaments}AND starts_at <= ? ORDER BY starts_at", (soon,)).fetchall()
        rows = list(rows) + [r for r in extra if r["id"] not in have]
    conn.close()
    return jsonify({"matches": [
        {
            "id": r["id"], "mode": r["mode"], "region": r["region"], "startsAt": r["starts_at"],
            "teamSize": r["team_size"], "reload": is_reload(r), "checkedIn": bool(r["checked_in_at"]),
            "reported": bool(r["auto_reported"] and r["placement"]),
            "tournamentId": r["tournament_id"],
        }
        for r in rows
    ]})


@app.route("/api/client/matches/<int:round_id>/activate", methods=["POST"])
@client_required
def api_client_activate(round_id):
    """Der Client ruft das nach dem Start selbst für jede zugesagte Runde
    auf. Zählt bis CLIENT_LATE_ACTIVATION_GRACE nach der offiziellen Startzeit
    (Kulanz für Ladebildschirm-/Bus-Verzögerung) — wer noch später startet,
    wird für diese Runde nicht automatisch erfasst (der Admin kann das
    Ergebnis dann wie bisher von Hand eintragen)."""
    user_id = request.client_user_id
    if request.client_outdated:
        return client_outdated_response(user_id)
    conn = get_db()
    round_row = conn.execute(
        "SELECT * FROM scrim_rounds WHERE id = ? AND status = 'open'", (round_id,)
    ).fetchone()
    if not round_row:
        conn.close()
        return jsonify({"error": "Runde nicht gefunden oder nicht mehr offen."}), 404
    participant = conn.execute(
        "SELECT checked_in_at FROM scrim_participants WHERE round_id = ? AND user_id = ? AND status = 'accepted'",
        (round_id, user_id),
    ).fetchone()
    if not participant and client_spectates(conn, user_id, round_row):
        conn.close()
        return jsonify({"ok": True, "streamer": True})          # Streamer: nur zuschauen + Replay
    if not participant:
        conn.close()
        return jsonify({"error": "Du bist für diese Runde nicht angemeldet."}), 403
    if participant["checked_in_at"]:
        conn.close()
        return jsonify({"ok": True})
    if datetime.now(timezone.utc) >= parse_iso(round_row["starts_at"]) + CLIENT_LATE_ACTIVATION_GRACE:
        conn.close()
        return jsonify({"error": "Die Runde hat bereits begonnen — Aktivierung nur bis kurz nach Rundenstart möglich."}), 400
    conn.execute(
        "UPDATE scrim_participants SET checked_in_at = ? WHERE round_id = ? AND user_id = ?",
        (now_iso(), round_id, user_id),
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


# Fortnite schreibt die Epic-ID des angemeldeten Kontos gekürzt ins Log
# ("LocalUserId=[e7d...71f]": die ersten und letzten 3 Zeichen).
EPIC_HINT_RE = re.compile(r"^([0-9a-f]{3})\.\.\.([0-9a-f]{3})$")


def placement_issues(conn, round_row, user_ids):
    """Warum hat ein Spieler (noch) keine Platzierung? {user_id: Ursache}:
      epic_mismatch     -- Spieler-ID passt nicht zum verknüpften Epic-Konto
      not_in_recording  -- vollständige Aufzeichnung liegt vor, sein Epic-Konto kommt
                           darin nicht vor (falsche ID oder nicht mitgespielt);
                           ein eigenes Replay hilft hier nicht
      partial_recording -- Aufzeichnung endet, bevor er ausschied -> eigenes Replay hilft
      client_outdated   -- SP-Client zu alt, Meldung zählte nicht -> Replay hilft
      no_recording_client -- Client war aktiv, aber kein Replay kam an -> Replay hilft
      no_recording      -- weder Client noch Replay -> Replay hilft"""
    dq = {r["user_id"] for r in conn.execute(
        "SELECT user_id FROM scrim_participants WHERE round_id = ? AND dq_reason IS NOT NULL", (round_row["id"],))}
    rows = conn.execute(
        "SELECT sp.user_id, sp.epic_mismatch, sp.epic_unmatched, sp.epic_ambiguous, sp.client_outdated, sp.checked_in_at, "
        "ec.epic_account_id "
        "FROM scrim_participants sp LEFT JOIN epic_connections ec ON ec.user_id = sp.user_id "
        "WHERE sp.round_id = ?", (round_row["id"],)).fetchall()
    suggested = {r["user_id"] for r in conn.execute(
        "SELECT DISTINCT user_id FROM epic_name_suggestions WHERE round_id = ? AND status = 'open'",
        (round_row["id"],))}
    ids_in_recording = {(r["eliminated_epic_id"] or "").lower() for r in conn.execute(
        "SELECT eliminated_epic_id FROM round_eliminations WHERE round_id = ?", (round_row["id"],))} | {
        (r["eliminator_epic_id"] or "").lower() for r in conn.execute(
            "SELECT eliminator_epic_id FROM round_eliminations WHERE round_id = ? AND eliminator_epic_id IS NOT NULL",
            (round_row["id"],))}
    has_recording = bool(ids_in_recording)
    complete = bool(round_row["replay_complete"])
    overflow = overflow_lobby_users(conn, round_row)
    open_lobby = bool(round_row["tournament_id"]) and round_open_lobby(conn, round_row)
    claimants = {r["user_id"] for r in conn.execute(
        "SELECT user_id FROM epic_claims WHERE round_id = ? AND status = 'open'", (round_row["id"],)).fetchall()}
    incomplete = (incomplete_team_users(conn, first_game(conn, round_row))
                  if (round_row["team_size"] or 1) > 1 else {})
    lineup_out = (lineup_excluded_teams(conn, round_row) if has_recording else set())
    if (round_row["team_size"] or 1) > 1:
        lineup_out = lineup_out | split_lineup_teams(conn, round_row)
    team_of = {r["user_id"]: r["team_id"] for r in conn.execute(
        "SELECT user_id, team_id FROM scrim_participants WHERE round_id = ?", (round_row["id"],)).fetchall()}
    out = {}
    for r in rows:
        if r["user_id"] not in user_ids:
            continue
        if r["user_id"] in dq:
            out[r["user_id"]] = "disqualified"
            continue
        if r["user_id"] in claimants:
            out[r["user_id"]] = "epic_claim"
            continue
        if r["user_id"] in incomplete:
            out[r["user_id"]] = "team_incomplete"
            continue
        if lineup_out and team_of.get(r["user_id"]) in lineup_out:
            out[r["user_id"]] = "mate_missing"
            continue
        if r["user_id"] in overflow:
            out[r["user_id"]] = "overflow_lobby"
            continue
        epic = (r["epic_account_id"] or "").lower()
        if r["epic_account_id"] and not epic_id_known(epic) and not r["epic_mismatch"]:
            # Nur der Name ist eingetragen, die ID steht noch nicht fest.
            if r["epic_ambiguous"]:
                out[r["user_id"]] = "name_ambiguous"
            elif r["user_id"] in suggested:
                out[r["user_id"]] = "name_suggestion"
            elif r["epic_unmatched"]:
                out[r["user_id"]] = "name_unmatched"
            else:
                out[r["user_id"]] = "name_pending"
        elif r["epic_mismatch"]:
            out[r["user_id"]] = "epic_mismatch"
        elif has_recording and epic not in ids_in_recording:
            if complete and open_lobby:
                out[r["user_id"]] = "not_in_main_lobby"
            else:
                out[r["user_id"]] = "not_in_recording" if complete else "partial_recording"
        elif r["client_outdated"]:
            out[r["user_id"]] = "client_outdated"
        elif not has_recording:
            out[r["user_id"]] = "no_recording_client" if r["checked_in_at"] else "no_recording"
        else:
            out[r["user_id"]] = "partial_recording"
    if has_recording and not complete:
        # Nur ein unvollständiges Replay: wer noch keinen Platz hat, bekommt ihn mit dem eigenen Replay
        for uid, issue in out.items():
            if issue in ("name_pending", "no_recording", "no_recording_client", "not_in_recording", "not_in_main_lobby"):
                out[uid] = "partial_recording"
    return out


# Offener Qualifier: Wer keine Platzierung hat, war fast immer in einer Überlauf-Lobby --
# dem zeigen wir gar nichts (kein Hinweis, keine Benachrichtigung). Nur echte
# Konto-Probleme, die der Spieler selbst lösen muss, werden weiter angezeigt.
OPEN_LOBBY_VISIBLE_ISSUES = {"epic_mismatch", "name_ambiguous", "client_outdated", "epic_claim", "mate_missing",
                             "team_incomplete", "partial_recording"}


def open_claim_of(conn, round_id, user_id):
    if not user_id:
        return None
    return conn.execute("SELECT * FROM epic_claims WHERE round_id = ? AND user_id = ? AND status = 'open' "
                        "ORDER BY id LIMIT 1", (round_id, user_id)).fetchone()


def claim_issue_fields(conn, round_id, user_id):
    """Felder für die eigene Ansicht bei offener Epic-Zuordnung (oder {})."""
    c = open_claim_of(conn, round_id, user_id)
    if not c:
        return {}
    return {"claimId": c["id"], "claimName": c["epic_name"],
            "claimText": f"Ausstehend: Hier hat das Epic-Konto „{c['epic_name']}“ gespielt – ähnlich wie dein Name. "
                         f"Warst du das? Bestätige beim Support (gern nach dem Turnier), dass es dir gehört. "
                         f"Bis dahin ist der Platz reserviert."}


def issue_visible(conn, round_row, issue):
    if issue is None:
        return False
    if round_row["tournament_id"] and round_open_lobby(conn, round_row):
        return issue in OPEN_LOBBY_VISIBLE_ISSUES
    return True


def overflow_lobby_users(conn, round_row):
    """Offener Qualifier: Spieler, die laut SP-Client in diesem Spiel in einer
    Überlauf-Lobby waren (und nicht in der Hauptlobby)."""
    if not overflow_possible(conn, round_row):
        return set()
    chosen = resolve_event_sessions(conn, round_row).get(round_row["id"])
    if not chosen:
        return set()
    _games, sessions, _need, windows = _event_session_data(conn, round_row)
    lo, hi = windows.get(round_row["id"], (None, None))
    if lo is None:
        return set()
    in_main = sessions.get(chosen, {}).get("users", set())
    out = set()
    for sid, s in sessions.items():
        if sid != chosen and lo <= s["start"] < hi:
            out |= s["users"] - in_main
    # Duo: ist das Teammitglied in der Hauptlobby, war das Team dort.
    if out:
        teams_in_main = {r["team_id"] for r in conn.execute(
            "SELECT user_id, team_id FROM scrim_participants WHERE round_id = ? AND team_id IS NOT NULL",
            (round_row["id"],)).fetchall() if r["user_id"] in in_main}
        out = {r["user_id"] for r in conn.execute(
            "SELECT user_id, team_id FROM scrim_participants WHERE round_id = ?", (round_row["id"],)).fetchall()
            if r["user_id"] in out and r["team_id"] not in teams_in_main}
    return out


def dq_text(conn, round_id, user_id):
    r = conn.execute("SELECT dq_reason FROM scrim_participants WHERE round_id = ? AND user_id = ?", (round_id, user_id)).fetchone()
    reason = (r["dq_reason"] if r else None) or "Regelverstoß"
    return (f"❌ Runde ungültig: {reason} – dieses Spiel wird für euch nicht gewertet (keine Platzierung, keine Punkte). "
            "Alle anderen Spiele zählen normal.")


PLACEMENT_ISSUE_TEXT = {
    "disqualified": "❌ Runde ungültig: Regelverstoß – dieses Spiel wird für euch nicht gewertet (keine Platzierung, keine Punkte). "
                    "Alle anderen Spiele zählen normal.",
    "not_in_main_lobby": "In der Hauptlobby wurdest du nicht gefunden – vermutlich warst du in einer Überlauf-Lobby "
                         "(gewertet werden nur die ersten 100 Spieler im Code). Warst du sicher in der Hauptlobby, "
                         "prüf die Epic-Konto-ID in deinem Profil.",
    "overflow_lobby": "Du warst in einer Überlauf-Lobby – der Code war schon voll. Gewertet wird nur die Hauptlobby "
                      "(die ersten 100 Spieler im Code). Tipp fürs nächste Spiel: Code direkt beim Freischalten eingeben.",
    "name_ambiguous": "Deine Platzierung konnte wegen deines Epic-Namens nicht eindeutig zugeordnet werden – in der "
                      "Lobby passen mehrere Konten bzw. mehrere Spieler zu diesem Namen. Melde dich beim Support, "
                      "damit wir bestätigen, dass das Konto in der Runde deins ist.",
    "name_suggestion": "In dieser Runde hat ein Spieler mit einem ähnlichen Namen gespielt. Ist das dein Account?",
    "name_unmatched": "Noch keine Platzierung zuordenbar: Dein eingetragener Epic-Name kommt in der Lobby nicht vor. "
                      "Prüf, ob du den richtigen Fortnite-Namen hinterlegt hast (Profil → Verbindungen).",
    "name_pending": "Dein Epic-Konto wird zugeordnet, sobald ein Replay dieser Runde ausgewertet ist – am schnellsten "
                    "mit dem SP-Client oder indem du dein Replay hochlädst.",
    "not_in_recording": "Dein Epic-Konto kommt in der Aufzeichnung der Runde nicht vor. Prüf die Epic-Konto-ID in deinem Profil (Knopf „Ändern“).",
    "partial_recording": "Für dieses Spiel gibt es noch kein vollständiges Replay – deine Platzierung fehlt noch. "
                         "Lade dein Replay hoch (unten „Replay manuell hochladen“), dann wird sie angezeigt.",
    "client_outdated": "Dein SP-Client ist veraltet – seine Meldung konnte nicht gewertet werden. Lade ihn neu herunter.",
    "no_recording_client": "Dein SP-Client lief, aber es kam kein Replay an. Ist in Fortnite „Wiederholungen aufzeichnen“ eingeschaltet?",
    "no_recording": "Für dich gab es weder eine Meldung vom SP-Client noch ein Replay.",
    "team_incomplete": "Dein Team war nicht vollständig – ohne Mate gibt es keinen Code und keine Wertung. Lade deinen "
                       "Mate über ＋ ein: Sobald er annimmt, seid ihr ab dem nächsten Spiel dabei.",
    "mate_missing": "Euer Team wurde in diesem Spiel nicht gewertet: Laut Aufzeichnung war nicht eure angemeldete "
                    "Besetzung in der Lobby (allein oder mit jemand anderem gespielt). Duos zählen nur, wenn beide "
                    "angemeldeten Spieler zusammen spielen. Habt ihr zusammen gespielt? Dann ist meist ein Epic-Name "
                    "falsch eingetragen – korrigiert ihn, danach wird das Spiel automatisch neu gewertet.",
}
# Bei diesen Ursachen hilft das eigene Replay weiter.
PLACEMENT_ISSUE_REPLAY_HELPS = {"name_pending", "partial_recording", "client_outdated", "no_recording_client", "no_recording"}


def flag_epic_mismatch(conn, round_row, user_id):
    """Markiert einen Teilnehmer, dessen Spieler-ID nicht zum verknüpften
    Epic-Konto passt: er bleibt angemeldet, seine Platzierung zählt aber nicht
    (Anzeige "?" mit Hinweis auf den Support). Benachrichtigt einmal pro Runde."""
    cur = conn.execute(
        "UPDATE scrim_participants SET epic_mismatch = 1 WHERE round_id = ? AND user_id = ? AND epic_mismatch = 0",
        (round_row["id"], user_id),
    )
    if cur.rowcount:
        create_notification(
            conn, user_id, "epic_mismatch", "Spieler-ID nicht zugeordnet",
            "Dein Epic-Konto passt nicht zu dem, mit dem gespielt wurde. Bitte im Profil prüfen.",
            link=f"round:{round_row['id']}",
        )


def normalize_epic_hint(value):
    hint = str(value or "").strip().lower()
    return hint if (EPIC_HINT_RE.match(hint) or EPIC_ACCOUNT_ID_RE.match(hint)) else None


def epic_hint_matches(account_id, hint):
    account_id = (account_id or "").lower()
    if EPIC_ACCOUNT_ID_RE.match(hint):
        return account_id == hint
    m = EPIC_HINT_RE.match(hint)
    return bool(m) and account_id.startswith(m.group(1)) and account_id.endswith(m.group(2))


def reconcile_epic_identity(conn, user_id, account_id, display_name):
    """Gleicht das in Fortnite angemeldete Konto (volle Epic-ID und aktueller
    Anzeigename aus Fortnites Login-Zeile, vom SP-Client gelesen) mit der
    Verknüpfung im Profil ab -- damit Spieler ihre Daten nicht ständig selbst
    nachpflegen müssen:
      - ID passt: "ok". Hat sich der Anzeigename geändert, wird er übernommen.
      - ID passt nicht, aber der Anzeigename: "corrected". Epic-Anzeigenamen sind
        eindeutig -- die eingetippte ID war also falsch. Sie wird durch die echte
        ersetzt (nur bei unbestätigten, selbst eingetragenen Verknüpfungen und nur,
        wenn die echte ID an keinem anderen ScrimPass-Konto hängt). Platzierungen
        und Kills offener Runden zählen dann rückwirkend, weil die Auswertung immer
        mit der aktuellen ID rechnet.
      - Beides passt nicht: "mismatch" (anderes Konto; der Spieler bekommt den
        Hinweis, seine Daten zu prüfen).
    None, wenn nichts Verwertbares übermittelt wurde oder kein Epic-Konto verknüpft ist.
    Committet nicht selbst."""
    account_id = str(account_id or "").strip().lower()
    if not EPIC_ACCOUNT_ID_RE.match(account_id):
        return None
    name = str(display_name or "").strip()[:64] or None
    link = conn.execute(
        "SELECT epic_account_id, display_name, verified_at FROM epic_connections WHERE user_id = ?",
        (user_id,)).fetchone()
    if not link:
        return None
    # Offene Epic-Zuordnungen (offener Qualifier) klären sich mit dem Konto, das der
    # SP-Client in Fortnite angemeldet sieht: dasselbe Konto -> bestätigt, sonst -> nicht seins.
    claims = conn.execute("SELECT id, epic_id FROM epic_claims WHERE user_id = ? AND status = 'open'",
                          (user_id,)).fetchall()
    if claims:
        hit = next((c for c in claims if c["epic_id"] == account_id), None)
        if hit:
            ok, _err = decide_epic_claim(conn, hit["id"], "confirm")
            if ok:
                return "filled"
        else:
            for c in claims:
                decide_epic_claim(conn, c["id"], "reject")
    if not epic_id_known(link["epic_account_id"]):
        # Nur der Name ist eingetragen: passt er zum angemeldeten Konto, steht die
        # ID damit fest. Sonst merken, was angemeldet war -- der Spieler kann es
        # im Profil mit einem Klick übernehmen (z. B. bei einem Tippfehler).
        if name and epic_name_key(name) == epic_name_key(link["display_name"] or ""):
            return "filled" if fill_epic_account_id(conn, user_id, account_id, name, "client") else "mismatch"
        note_seen_epic_account(conn, user_id, account_id, name, link["display_name"])
        return "mismatch"
    if link["epic_account_id"].lower() == account_id:
        if name and name != link["display_name"]:
            conn.execute("UPDATE epic_connections SET display_name = ? WHERE user_id = ?", (name, user_id))
            app.logger.info("Epic-Anzeigename von %s aktualisiert: %r -> %r", user_id, link["display_name"], name)
        return "ok"
    if (name and not link["verified_at"]
            and epic_name_key(name) == epic_name_key(link["display_name"] or "")):
        taken = conn.execute(
            "SELECT 1 FROM epic_connections WHERE lower(epic_account_id) = ? AND user_id != ?",
            (account_id, user_id)).fetchone()
        if taken:
            return "mismatch"
        try:
            conn.execute("UPDATE epic_connections SET epic_account_id = ?, display_name = ? WHERE user_id = ?",
                         (account_id, name, user_id))
        except sqlite3.IntegrityError:
            return "mismatch"
        drop_claims_on_epic(conn, account_id, user_id)
        # Ein angefangenes Video-Verfahren lief auf die falsche ID.
        close_epic_verifications(conn, user_id, "closed", "Epic-ID automatisch korrigiert (SP-Client)")
        conn.execute(
            "UPDATE scrim_participants SET epic_mismatch = 0 WHERE user_id = ? AND round_id IN "
            "(SELECT id FROM scrim_rounds WHERE status = 'open')", (user_id,))
        # still korrigiert -- keine Benachrichtigung nötig
        app.logger.warning("Epic-ID von %s automatisch korrigiert (%s -> %s, Name %r).",
                           user_id, link["epic_account_id"], account_id, name)
        return "corrected"
    return "mismatch"


def drop_pending_name_duplicates(conn, user_id, display_name):
    """Ein Name gehört jetzt nachweislich zu user_id: andere Konten, die denselben
    Namen nur eingetippt haben (noch ohne ID), verlieren ihren Eintrag."""
    key = epic_name_key(display_name)
    for row in conn.execute(
        "SELECT user_id, epic_account_id, display_name FROM epic_connections WHERE user_id != ?", (user_id,)
    ).fetchall():
        if epic_id_known(row["epic_account_id"]) or epic_name_key(row["display_name"]) != key:
            continue
        conn.execute("DELETE FROM epic_connections WHERE user_id = ?", (row["user_id"],))
        close_epic_verifications(conn, row["user_id"], "closed", "Epic-Name gehört einem anderen Konto")
        create_notification(
            conn, row["user_id"], "epic_removed", "Epic-Name gehört einem anderen Spieler",
            f"„{row['display_name']}“ gehört einem anderen Spieler – bitte trag deinen eigenen Epic-Namen ein.",
            link="profile:connections")


def fill_epic_account_id(conn, user_id, account_id, name, source):
    """Setzt die echte Konto-ID bei einer nur mit Namen eingetragenen Verknüpfung.
    False, wenn die ID schon an einem anderen ScrimPass-Konto hängt. Committet
    nicht selbst."""
    account_id = account_id.lower()
    link = conn.execute(
        "SELECT epic_account_id, display_name FROM epic_connections WHERE user_id = ?", (user_id,)).fetchone()
    if not link or epic_id_known(link["epic_account_id"]):
        return False
    other = conn.execute(
        "SELECT user_id FROM epic_connections WHERE lower(epic_account_id) = ? AND user_id != ?",
        (account_id, user_id)).fetchone()
    if other:
        note_seen_epic_account(conn, user_id, account_id, name, link["display_name"], taken=True)
        return False
    try:
        conn.execute(
            "UPDATE epic_connections SET epic_account_id = ?, display_name = ?, "
            "seen_epic_id = NULL, seen_name = NULL, seen_at = NULL WHERE user_id = ?",
            (account_id, name or link["display_name"], user_id))
    except sqlite3.IntegrityError:
        return False
    # Ein schon eingereichtes Bestätigungsvideo gilt weiter -- jetzt für die echte ID.
    conn.execute(
        "UPDATE epic_verifications SET epic_account_id = ? WHERE user_id = ? AND lower(epic_account_id) = lower(?)",
        (account_id, user_id, link["epic_account_id"]))
    conn.execute(
        "UPDATE scrim_participants SET epic_mismatch = 0, epic_unmatched = 0, epic_ambiguous = 0 WHERE user_id = ? "
        "AND round_id IN (SELECT id FROM scrim_rounds WHERE status = 'open')", (user_id,))
    drop_claims_on_epic(conn, account_id, user_id)
    # Offene Namensvorschläge erledigen sich: die eigenen und fremde für dieses Konto.
    conn.execute("UPDATE epic_name_suggestions SET status = 'superseded', decided_at = ? "
                 "WHERE status = 'open' AND (user_id = ? OR epic_id = ?)", (now_iso(), user_id, account_id))
    drop_pending_name_duplicates(conn, user_id, name or link["display_name"])
    # still zugeordnet -- keine Benachrichtigung nötig
    app.logger.info("Epic-ID von %s zugeordnet (%s, Name %r, Quelle %s).", user_id, account_id, name, source)
    return True


def note_seen_epic_account(conn, user_id, account_id, name, linked_name, taken=False):
    """Der SP-Client meldet ein Fortnite-Konto, das nicht zum eingetragenen Namen
    passt. Gemerkt wird es zum Übernehmen per Klick; benachrichtigt wird einmal
    pro gemeldetem Konto."""
    row = conn.execute("SELECT seen_epic_id FROM epic_connections WHERE user_id = ?", (user_id,)).fetchone()
    if not row:
        return
    first = (row["seen_epic_id"] or "").lower() != account_id.lower()
    conn.execute("UPDATE epic_connections SET seen_epic_id = ?, seen_name = ?, seen_at = ? WHERE user_id = ?",
                 (None if taken else account_id.lower(), None if taken else name, now_iso(), user_id))
    if not first:
        return
    if taken:
        text = (f"Das in Fortnite angemeldete Konto „{name or '?'}“ ist bereits mit einem anderen ScrimPass-Konto "
                f"verknüpft. Wenn es wirklich deins ist, melde dich über den Support.")
    else:
        text = (f"Eingetragen ist „{linked_name}“, in Fortnite bist du aber als „{name or '?'}“ angemeldet – "
                f"so können wir dein Konto nicht zuordnen. Wenn „{name or '?'}“ dein Konto ist, übernimm es mit "
                f"einem Klick unter Profil → Verbindungen.")
    create_notification(conn, user_id, "epic_name_mismatch", "Epic-Name passt nicht", text,
                        link="profile:connections")


# Ähnliche Namen: so viele Tippfehler (eingefügt, ausgelassen, vertauscht oder
# falsch) dürfen es sein, damit wir fragen "Ist das dein Account?". Kurze Namen
# nur einer. Leicht verwechselbare Zeichen (0/o, 1/l/i) zählen nicht als Fehler.
EPIC_NAME_FUZZY_SHORT = 5
EPIC_NAME_SUGGESTION_MAX = 3
# Solange in einem Spiel noch jemand einen Namensvorschlag offen hat, wartet die
# Abrechnung länger als sonst (höchstens so lange nach Spielende).
EPIC_NAME_CONFIRM_GRACE = timedelta(minutes=60)
_EPIC_LOOKALIKE = str.maketrans({"0": "o", "1": "l", "i": "l", "|": "l"})


def _osa_distance(a, b, limit):
    """Tippfehler-Abstand (Einfügen, Löschen, Ersetzen, zwei Zeichen vertauscht);
    None, sobald er limit übersteigt."""
    if abs(len(a) - len(b)) > limit:
        return None
    prev2, prev = None, list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        if min(cur) > limit:
            return None
        prev2, prev = prev, cur
    return prev[-1] if prev[-1] <= limit else None


def epic_name_distance(entered, actual):
    """0 = gleicher Name (Groß-/Kleinschreibung egal), 1-2 = ähnlich, None = anders."""
    a, b = epic_name_key(entered), epic_name_key(actual)
    if not a or not b:
        return None
    if a == b:
        return 0
    a2 = a.replace(" ", "").translate(_EPIC_LOOKALIKE)
    b2 = b.replace(" ", "").translate(_EPIC_LOOKALIKE)
    limit = 1 if min(len(a2), len(b2)) <= EPIC_NAME_FUZZY_SHORT else 2
    d = _osa_distance(a2, b2, limit)
    return None if d is None else max(d, 1)


def record_lobby_players(conn, round_row, players, source):
    """Merkt sich, wer in der Lobby dieses Spiels war ({"id", "name"} je Spieler)
    und gleicht danach die Teilnehmer ab. source: 'replay' (vollständige Liste
    aus einem Replay) oder 'client' (nur der meldende Spieler). Committet nicht."""
    rows = []
    for p in players or []:
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "").strip().lower()
        name = " ".join(str(p.get("name") or "").split())[:64]
        place = p.get("place") if source == "replay" else None
        place = place if isinstance(place, int) and not isinstance(place, bool) and place >= 1 else None
        platform = str(p.get("platform") or "").strip().upper()[:8] or None
        if EPIC_ACCOUNT_ID_RE.match(pid) and name:
            rows.append((round_row["id"], pid, name, source, now_iso(), place, platform))
    if not rows:
        return False
    conn.executemany(
        "INSERT INTO round_lobby_players (round_id, epic_id, name, source, seen_at, place, platform) VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(round_id, epic_id) DO UPDATE SET name = excluded.name, seen_at = excluded.seen_at, "
        "place = COALESCE(excluded.place, round_lobby_players.place), "
        "platform = COALESCE(excluded.platform, round_lobby_players.platform), "
        "source = CASE WHEN round_lobby_players.source = 'replay' THEN 'replay' ELSE excluded.source END",
        rows)
    if source == "replay":
        conn.execute("UPDATE scrim_rounds SET lobby_roster_replays = lobby_roster_replays + 1 WHERE id = ?",
                     (round_row["id"],))
        # Plattform laut Replay ins Profil übernehmen (z. B. für den Code im Klartext auf Konsole)
        for r in rows:
            grp = platform_group(r[6])
            if grp:
                conn.execute("UPDATE epic_connections SET platform = ? WHERE lower(epic_account_id) = ?", (grp, r[1]))
    match_lobby_names(conn, round_row["id"])
    return True


def lobby_roster_wanted(conn, round_id):
    """Lohnt es, aus einem Replay dieses Spiels die Spielerliste zu lesen? Ja,
    solange noch keine vollständige Liste da ist und ein Teilnehmer nur seinen
    Namen eingetragen hat (oder eine unbestätigte, evtl. falsch getippte ID)."""
    row = conn.execute("SELECT lobby_roster_replays, tournament_id FROM scrim_rounds WHERE id = ?",
                       (round_id,)).fetchone()
    if not row:
        return False
    round_ids = [round_id]
    if row["tournament_id"]:
        # Welches Spiel des Turniers das Replay zeigt, steht erst nach der Auswertung fest.
        round_ids = [r["id"] for r in conn.execute(
            "SELECT id FROM scrim_rounds WHERE tournament_id = ? AND status = 'open'", (row["tournament_id"],))]
    marks = ",".join("?" * len(round_ids))
    # Eine Liste mit Platzierungen gilt erst als fertig, wenn JEDER Spieler darin eine hat (Replay
    # bis zum Matchende). Das erste Replay stammt oft von jemandem, der früh ausschied -- dann wird
    # beim nächsten weitergelesen.
    partial = {rid for rid in round_ids if conn.execute(
        "SELECT 1 FROM round_lobby_players WHERE round_id = ? AND source = 'replay' AND place IS NOT NULL LIMIT 1",
        (rid,)).fetchone() and conn.execute(
        "SELECT 1 FROM round_lobby_players WHERE round_id = ? AND source = 'replay' AND place IS NULL LIMIT 1",
        (rid,)).fetchone()}
    for r in conn.execute(
        f"SELECT sr.id, sr.lobby_roster_replays, ec.epic_account_id, ec.verified_at FROM scrim_participants sp "
        f"JOIN scrim_rounds sr ON sr.id = sp.round_id LEFT JOIN epic_connections ec ON ec.user_id = sp.user_id "
        f"WHERE sp.round_id IN ({marks}) AND sp.status = 'accepted'", round_ids):
        if r["lobby_roster_replays"] and r["id"] not in partial:
            continue
        if r["epic_account_id"] and (not epic_id_known(r["epic_account_id"]) or not r["verified_at"]):
            return True
    return False


def match_lobby_names(conn, round_id):
    """Ordnet Teilnehmer dieses Spiels über die Lobby-Liste zu:
      - bekannte ID mit neuem Namen: Name wird übernommen (umbenannt);
      - selbst getippte, unbestätigte ID, die nicht in der Lobby ist, aber der Name
        genau: die ID war falsch und wird ersetzt (wie beim SP-Client);
      - nur Name eingetragen und genau dieser Name ist in der Lobby (und keinem
        anderen Konto zugeordnet, von keinem anderen Teilnehmer genauso eingetragen):
        ID wird zugeordnet;
      - sonst ähnliche Namen (Tippfehler): Vorschlag "Ist das dein Account?";
      - gar nichts Passendes in einer vollständigen Lobby-Liste: Teilnehmer wird als
        "nicht zuordenbar" markiert und einmal benachrichtigt.
    Committet nicht."""
    rnd = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not rnd or rnd["status"] != "open":
        return
    roster = {r["epic_id"]: r["name"] for r in conn.execute(
        "SELECT epic_id, name FROM round_lobby_players WHERE round_id = ?", (round_id,))}
    if not roster:
        return
    full = bool(rnd["lobby_roster_replays"])
    links = conn.execute(
        "SELECT sp.user_id, sp.epic_unmatched, ec.epic_account_id, ec.display_name, ec.verified_at, ec.console_name "
        "FROM scrim_participants sp JOIN epic_connections ec ON ec.user_id = sp.user_id "
        "WHERE sp.round_id = ? AND sp.status = 'accepted'", (round_id,)).fetchall()

    def linked_ids():
        return {r["epic_account_id"].lower() for r in conn.execute(
            "SELECT epic_account_id FROM epic_connections").fetchall() if epic_id_known(r["epic_account_id"])}

    taken = linked_ids()
    pending = []
    for l in links:
        lid = (l["epic_account_id"] or "").lower()
        if not epic_id_known(lid):
            pending.append(l)
            continue
        if lid in roster:
            if roster[lid] != l["display_name"]:
                conn.execute("UPDATE epic_connections SET display_name = ? WHERE user_id = ?",
                             (roster[lid], l["user_id"]))
            continue
        if full and not l["verified_at"]:
            key = epic_name_key(l["display_name"])
            exact = [i for i, n in roster.items() if epic_name_key(n) == key and i not in taken]
            if len(exact) == 1 and reconcile_epic_identity(conn, l["user_id"], exact[0], roster[exact[0]]) == "corrected":
                taken = linked_ids()

    # Wer hat welchen Namen genau so eingetragen (nur Name, noch ohne ID)?
    fuzzy = []
    claims = {}
    for l in pending:
        claims.setdefault(epic_name_key(l["display_name"]), []).append(l["user_id"])
    for l in pending:
        uid, entered = l["user_id"], l["display_name"]
        free = {i: n for i, n in roster.items() if i not in taken}
        key = epic_name_key(entered)
        exact = [i for i, n in free.items() if epic_name_key(n) == key]
        if not exact and l["console_name"]:
            # zweiter Name (PlayStation/Xbox): genau dieser Name in der Lobby -> dieses Konto
            ckey = epic_name_key(l["console_name"])
            cexact = [i for i, n in free.items() if epic_name_key(n) == ckey]
            if len(cexact) == 1 and fill_epic_account_id(conn, uid, cexact[0], free[cexact[0]], "lobby"):
                taken.add(cexact[0])
                continue
        if exact:
            if len(exact) == 1 and len(claims.get(key, [])) == 1:
                if fill_epic_account_id(conn, uid, exact[0], free[exact[0]], "lobby"):
                    taken.add(exact[0])
            elif len(claims.get(key, [])) > 1:
                # Mehrere Teilnehmer haben genau diesen Namen eingetragen: der Admin entscheidet
                # (einmal pro Spiel und Name melden); bis dahin "?" im Leaderboard.
                flag_epic_ambiguous(conn, rnd, uid, entered)
                title = f"Aktion nötig: Epic-Name „{free[exact[0]]}“ doppelt"
                for admin_id in ADMIN_USER_IDS:
                    if not conn.execute("SELECT 1 FROM notifications WHERE user_id = ? AND title = ? AND link = ?",
                                        (admin_id, title, f"round:{round_id}")).fetchone():
                        names = ", ".join(sorted(
                            (conn.execute("SELECT username FROM users WHERE id = ?", (u,)).fetchone() or {"username": u})["username"] or u
                            for u in claims[key]))
                        create_notification(
                            conn, admin_id, "epic_name_duplicate", title,
                            f"In {round_display_name(rnd)} haben mehrere Spieler den Epic-Namen „{free[exact[0]]}“ "
                            f"eingetragen ({names}). Er wird keinem automatisch zugeordnet – entferne den falschen "
                            f"Eintrag unter „Epic-Verknüpfungen“, dann ordnet ScrimPass den richtigen zu.",
                            link=f"round:{round_id}")
            continue
        fuzzy.append(l)
        continue

    if rnd["tournament_id"] and round_open_lobby(conn, rnd):
        # Offener Qualifier: Hunderte Angemeldete, viele davon in Überlauf-Lobbys -- ein
        # ähnlicher Name in der Hauptlobby kann ein ANDERER Spieler sein. Automatisch
        # zugeordnet wird nur sicher (genaue Epic-ID, genauer Name, ID aus dem Fortnite-Log
        # des SP-Clients). Ähnliche Namen werden zur offenen Zuordnung: der Platz bleibt
        # für das Epic-Konto reserviert, der Support klärt, wem es gehört.
        create_epic_claims(conn, rnd, fuzzy, {i: n for i, n in roster.items() if i not in taken}, claims)
        return

    # Ähnliche Namen (Tippfehler) -- erst alle Kandidaten sammeln, dann entscheiden:
    # eindeutig (ein bestes Konto, das zu niemand anderem passt) -> "Ist das dein
    # Account?"; mehrdeutig -> "?" im Leaderboard und Support (siehe flag_epic_ambiguous).
    # So kann niemand mit einem Klick die Platzierung eines fremden, ähnlich heißenden
    # Spielers übernehmen (z. B. wenn der Code an Nicht-Angemeldete weitergegeben wurde).
    free = {i: n for i, n in roster.items() if i not in taken}
    best = {}
    for l in fuzzy:
        cands = sorted((d, i, n) for i, n in free.items()
                       if epic_name_key(n) not in claims                  # genau eingetragene Namen gehen vor
                       for d in [epic_name_distance(l["display_name"], n)] if d)
        if cands:
            best[l["user_id"]] = [(i, n) for d, i, n in cands if d == cands[0][0]]
    wanted_by = {}
    for uid, lst in best.items():
        for i, _n in lst:
            wanted_by.setdefault(i, set()).add(uid)
    for l in fuzzy:
        uid, entered = l["user_id"], l["display_name"]
        lst = best.get(uid)
        if lst:
            conn.execute("UPDATE scrim_participants SET epic_unmatched = 0 WHERE round_id = ? AND user_id = ?",
                         (round_id, uid))
            if len(lst) > 1 or len(wanted_by.get(lst[0][0], ())) > 1:
                flag_epic_ambiguous(conn, rnd, uid, entered, [n for _i, n in lst])
                continue
            i, n = lst[0]
            cur = conn.execute(
                "INSERT OR IGNORE INTO epic_name_suggestions (user_id, round_id, epic_id, name, created_at) "
                "VALUES (?, ?, ?, ?, ?)", (uid, round_id, i, n, now_iso()))
            if cur.rowcount:
                create_notification(
                    conn, uid, "epic_name_suggestion", "Ist das dein Account?",
                    f"„{n}“ hat gespielt – bist du das? Ein Klick in der Runde genügt.", link=f"round:{round_id}")
            continue
        if full and not l["epic_unmatched"]:
            conn.execute("UPDATE scrim_participants SET epic_unmatched = 1 WHERE round_id = ? AND user_id = ?",
                         (round_id, uid))
            recent = conn.execute(
                "SELECT 1 FROM notifications WHERE user_id = ? AND type = 'epic_unmatched' AND created_at >= ?",
                (uid, (datetime.now(timezone.utc) - timedelta(hours=12)).strftime("%Y-%m-%d %H:%M:%S"))).fetchone()
            if not recent:
                create_notification(
                    conn, uid, "epic_unmatched", "Platzierung noch nicht zuordenbar",
                    f"„{entered}“ war nicht in der Lobby – stimmt dein Epic-Name?", link=f"round:{round_id}")


def create_epic_claims(conn, rnd, fuzzy, free, claims):
    """Offener Qualifier: offene Zuordnungen für ähnliche Namen anlegen (siehe
    match_lobby_names). Nur Spieler, die bloß ihren Namen eingetragen haben und laut
    SP-Client nicht in einer Überlauf-Lobby waren. Committet nicht."""
    overflow = overflow_lobby_users(conn, rnd)
    for l in fuzzy:
        uid, entered = l["user_id"], l["display_name"]
        if uid in overflow or epic_id_known(l["epic_account_id"]):
            continue
        cands = sorted((d, i, n) for i, n in free.items()
                       if epic_name_key(n) not in claims
                       for d in [epic_name_distance(entered, n)] if d)
        if not cands:
            continue
        for d, i, n in cands:
            if d != cands[0][0]:
                break
            cur = conn.execute(
                "INSERT OR IGNORE INTO epic_claims (round_id, epic_id, epic_name, user_id, created_at) VALUES (?, ?, ?, ?, ?)",
                (rnd["id"], i.lower(), n, uid, now_iso()))
            if cur.rowcount:
                create_notification(
                    conn, uid, "epic_claim", f"Hast du in {round_display_name(rnd)} gespielt?",
                    f"„{n}“ ähnelt deinem Epic-Namen – warst du das? Dann kurz beim Support melden.",
                    link=f"round:{rnd['id']}")


def open_claims_by_epic(conn, round_id):
    """{epic_id: {"name", "users": [user_id, ...], "ids": [claim_id, ...]}} -- offene Zuordnungen eines Spiels."""
    out = {}
    for r in conn.execute("SELECT * FROM epic_claims WHERE round_id = ? AND status = 'open' ORDER BY id",
                          (round_id,)).fetchall():
        c = out.setdefault(r["epic_id"], {"name": r["epic_name"], "users": [], "ids": []})
        c["users"].append(r["user_id"])
        c["ids"].append(r["id"])
    return out


def claim_entities(conn, round_row, accepted, epic):
    """Baut offene Zuordnungen in die Replay-Rangfolge ein, damit der reservierte Platz
    belegt ist (niemand rückt fälschlich auf): Ein einziger Kandidat zählt vorläufig mit
    diesem Konto (sein Team wird richtig eingestuft), mehrere Kandidaten -> eigener
    Platzhalter "claim:<epic>". Ändert accepted/epic in place."""
    if not round_row["tournament_id"] or not round_open_lobby(conn, round_row):
        return
    team = (round_row["team_size"] or 1) > 1
    linked = set(epic.values())
    ids = {p["user_id"] for p in accepted}
    for x, c in open_claims_by_epic(conn, round_row["id"]).items():
        if x in linked:
            continue
        users = [u for u in c["users"] if u in ids]
        if len(users) == 1:
            epic[users[0]] = x
        else:
            pid = f"claim:{x}"
            accepted.append({"user_id": pid, "team_id": pid if team else None, "status": "accepted",
                             "epic_mismatch": 0, "replay_placement": None, "placement": None})
            epic[pid] = x
        linked.add(x)


def flag_epic_ambiguous(conn, rnd, user_id, entered, candidates=None):
    """Mehrdeutiger Epic-Name in diesem Spiel: Platzierung wird nicht zugeordnet
    ("?" im Leaderboard), offene Vorschläge verfallen, Spieler und Admins werden
    je einmal pro Spiel benachrichtigt. Committet nicht."""
    round_id = rnd["id"]
    conn.execute("UPDATE epic_name_suggestions SET status = 'superseded', decided_at = ? "
                 "WHERE round_id = ? AND user_id = ? AND status = 'open'", (now_iso(), round_id, user_id))
    cur = conn.execute("UPDATE scrim_participants SET epic_ambiguous = 1, epic_unmatched = 0 "
                       "WHERE round_id = ? AND user_id = ? AND epic_ambiguous = 0", (round_id, user_id))
    if not cur.rowcount:
        return
    create_notification(
        conn, user_id, "epic_ambiguous", "Platzierung braucht eine Bestätigung",
        f"Zu „{entered}“ passen mehrere Spieler – bitte kurz beim Support melden.", link=f"round:{round_id}")
    user = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
    notify_admins(
        conn, "epic_ambiguous", f"Aktion nötig: Epic-Name mehrdeutig ({round_display_name(rnd)})",
        f"{(user['username'] if user else None) or user_id} hat „{entered}“ eingetragen; in der Lobby passen "
        + (", ".join(f"„{c}“" for c in candidates) if candidates else "mehrere Einträge")
        + ". Bitte prüfen (z. B. per Bestätigungsvideo) und das richtige Konto unter „Epic-Verknüpfungen“ zuordnen.",
        link=f"round:{round_id}")


def rematch_user_lobbies(conn, user_id):
    """Nach einer Namensänderung: alle offenen Spiele des Spielers mit Lobby-Liste neu abgleichen."""
    conn.execute("UPDATE scrim_participants SET epic_unmatched = 0, epic_ambiguous = 0 WHERE user_id = ? AND round_id IN "
                 "(SELECT id FROM scrim_rounds WHERE status = 'open')", (user_id,))
    conn.execute("UPDATE epic_name_suggestions SET status = 'superseded', decided_at = ? "
                 "WHERE user_id = ? AND status = 'open'", (now_iso(), user_id))
    conn.execute("DELETE FROM epic_name_suggestions WHERE user_id = ? AND status = 'superseded'", (user_id,))
    for r in conn.execute(
        "SELECT DISTINCT sp.round_id FROM scrim_participants sp JOIN scrim_rounds sr ON sr.id = sp.round_id "
        "WHERE sp.user_id = ? AND sp.status = 'accepted' AND sr.status = 'open' "
        "AND EXISTS (SELECT 1 FROM round_lobby_players l WHERE l.round_id = sp.round_id)", (user_id,)).fetchall():
        match_lobby_names(conn, r["round_id"])


def open_name_suggestions(conn, user_id, round_id=None):
    sql = ("SELECT s.id, s.round_id, s.epic_id, s.name FROM epic_name_suggestions s "
           "JOIN scrim_rounds r ON r.id = s.round_id WHERE s.user_id = ? AND s.status = 'open' AND r.status = 'open'")
    args = [user_id]
    if round_id is not None:
        sql += " AND s.round_id = ?"
        args.append(round_id)
    return conn.execute(sql + " ORDER BY s.id ASC", args).fetchall()


# Wie lange nach einem Turnierspiel eine Namenskorrektur noch nachträglich gewertet wird
# (Finalplätze nur, solange das Finale nicht begonnen hat -- sonst bekommt der Admin Bescheid).
EPIC_NAME_CHECK_DAYS = 30


def user_recent_tournament_games(conn, user_id):
    """Gewertete Turnierspiele (Replay bis Matchende) der letzten EPIC_NAME_CHECK_DAYS Tage des Spielers."""
    since = (datetime.now(timezone.utc) - timedelta(days=EPIC_NAME_CHECK_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    return conn.execute(
        "SELECT sr.* FROM scrim_rounds sr JOIN scrim_participants sp ON sp.round_id = sr.id "
        "WHERE sp.user_id = ? AND sp.status = 'accepted' AND sr.tournament_id IS NOT NULL "
        "AND sr.status != 'cancelled' AND sr.starts_at >= ? AND sr.replay_complete = 1 ORDER BY sr.starts_at",
        (user_id, since)).fetchall()


def epic_name_check_rounds(conn, user_id):
    """Turnierspiele der letzten Tage, in denen der Spieler mit seinem eingetragenen Epic-Namen
    nicht in der (vollständigen) Lobby-Liste vorkam, sein Mate aber schon -- vermutlich ist der
    Name falsch. [(round_row, eingetragener Name, [(epic_id, Name)])]"""
    link = conn.execute("SELECT epic_account_id FROM epic_connections WHERE user_id = ?", (user_id,)).fetchone()
    if link and epic_id_known(link["epic_account_id"]) and EPIC_ID_RE.match(link["epic_account_id"].lower()):
        # feste ID: ob er dabei war, steht fest -- hier hilft keine Namensänderung
        known = conn.execute("SELECT verified_at FROM epic_connections WHERE user_id = ?", (user_id,)).fetchone()
        if known and known["verified_at"]:
            return []
    since = (datetime.now(timezone.utc) - timedelta(days=EPIC_NAME_CHECK_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    out = []
    for r in conn.execute(
            "SELECT sr.* FROM scrim_rounds sr JOIN scrim_participants sp ON sp.round_id = sr.id "
            "WHERE sp.user_id = ? AND sp.status = 'accepted' AND sr.tournament_id IS NOT NULL AND sr.team_size > 1 "
            "AND sr.status != 'cancelled' AND sr.starts_at >= ? AND sr.replay_complete = 1 ORDER BY sr.starts_at",
            (user_id, since)).fetchall():
        epic = {x["user_id"]: (x["epic_account_id"] or "").lower() for x in conn.execute(
            "SELECT ec.user_id, ec.epic_account_id FROM epic_connections ec "
            "JOIN scrim_participants sp ON sp.user_id = ec.user_id WHERE sp.round_id = ?", (r["id"],))}
        for members in absent_name_only_members(conn, r, epic).values():
            for uid, entered, cands in members:
                # Nur wenn der Mate mit jemandem gespielt hat, der nirgends angemeldet ist -- dann kann es
                # ein falsch eingetragener Name sein. Spielte er mit einem anderweitig Angemeldeten,
                # waren es nachweislich nicht die beiden -- das Team bleibt draußen, kein Hinweis.
                if uid == user_id and cands:
                    out.append((r, entered, cands))
    return out


def rescore_after_name_change(conn, user_id, rounds):
    """Nach einer Namenskorrektur: Lobby-Listen neu abgleichen, abgeschlossene Spiele neu werten,
    Finalplätze nachziehen. Committet nicht."""
    rematch_user_lobbies(conn, user_id)
    tids = set()
    for r in rounds:
        match_lobby_names(conn, r["id"])
        fresh = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (r["id"],)).fetchone()
        if fresh["status"] == "completed":
            _finalize_round_automatically(conn, dict(fresh, status="open"))
        _live_lb_cache.pop(r["id"], None)
        tids.add(fresh["tournament_id"])
    for tid in tids:
        trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone()
        if trow and trow["format"] == "qualifier":
            process_qualifier(conn, trow)


@app.route("/api/epic/name-check")
@login_required
def api_epic_name_check():
    """Hinweis-Popup: "Ist dein Epic-Name falsch eingetragen?" mit Vorschlägen aus dem Replay."""
    conn = get_db()
    try:
        found = epic_name_check_rounds(conn, session["user_id"])
        link = conn.execute("SELECT display_name FROM epic_connections WHERE user_id = ?",
                            (session["user_id"],)).fetchone()
        # Bewusst OHNE Namensvorschlag: sonst könnte jemand, der gar nicht mitgespielt hat, einfach
        # den Namen des Fremden übernehmen. Er muss seinen Epic-Namen selbst richtig angeben.
        return jsonify({
            "entered": link["display_name"] if link else None,
            "games": [{"roundId": r["id"], "label": round_display_name(r)} for r, _e, _c in found],
        })
    finally:
        conn.close()


@app.route("/api/epic/name-check", methods=["POST"])
@limiter.limit("20 per hour")
@login_required
def api_epic_name_check_fix():
    """Spieler korrigiert seinen Epic-Namen: einen Vorschlag aus dem Replay bestätigen
    ({"epicId"}) oder einen Namen eintragen ({"name"}). Danach werden die Spiele neu gewertet."""
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    with _write_lock:
        conn = get_db()
        try:
            found = epic_name_check_rounds(conn, user_id)
            rounds = [r for r, _e, _c in found]
            cands = {i: n for _r, _e, c in found for i, n in c}
            name = " ".join(str(data.get("name") or "").split())
            # Stimmt der angegebene Name genau mit dem Spieler überein, der mit dem Mate gespielt hat,
            # gehört dieses Lobby-Konto ihm (ID wird zugeordnet).
            match = next((i for i, n in cands.items() if epic_name_key(n) == epic_name_key(name)), None)
            if match:
                if not fill_epic_account_id(conn, user_id, match, cands[match], "lobby"):
                    return jsonify({"error": "Dieses Epic-Konto ist bereits mit einem anderen ScrimPass-Konto "
                                             "verknüpft. Bitte melde dich beim Support.", "code": "epic_taken"}), 409
            else:
                if not 3 <= len(name) <= 32:
                    return jsonify({"error": "Bitte gib deinen Epic-Namen so ein, wie er in Fortnite angezeigt wird "
                                             "(3 bis 32 Zeichen).", "code": "epic_name_invalid"}), 400
                link = conn.execute("SELECT epic_account_id FROM epic_connections WHERE user_id = ?", (user_id,)).fetchone()
                if link and epic_id_known(link["epic_account_id"]) and \
                        conn.execute("SELECT verified_at FROM epic_connections WHERE user_id = ?", (user_id,)).fetchone()["verified_at"]:
                    return jsonify({"error": "Dein Epic-Konto ist bestätigt – Änderungen gehen über den Support.",
                                    "code": "epic_support"}), 400
                conn.execute("UPDATE epic_connections SET epic_account_id = ?, verified_at = NULL WHERE user_id = ?",
                             (new_pending_epic_id(), user_id))
                outcome = link_epic_account(conn, user_id, new_pending_epic_id(), name, verified=False)
                if outcome == "name_taken":
                    conn.rollback()
                    return jsonify({"error": "Dieser Epic-Name ist bereits mit einem anderen ScrimPass-Konto verknüpft. "
                                             "Prüf die Schreibweise – sonst melde dich beim Support.",
                                    "code": "epic_name_taken"}), 409
                if outcome not in ("linked", "unchanged"):
                    conn.rollback()
                    return jsonify({"error": "Das hat nicht geklappt – bitte melde dich beim Support.",
                                    "code": "epic_support"}), 400
            rescore_after_name_change(conn, user_id, user_recent_tournament_games(conn, user_id) or rounds)
            conn.commit()
            still = epic_name_check_rounds(conn, user_id)
            return jsonify({"ok": True, "resolved": len(rounds) - len(still), "stillMissing": len(still)})
        finally:
            conn.close()


@app.route("/api/epic/name-suggestions/<int:suggestion_id>", methods=["POST"])
@limiter.limit("30 per hour")
@login_required
def api_epic_name_suggestion_decide(suggestion_id):
    """Spieler bestätigt (oder verneint) einen ähnlichen Namen aus der Lobby."""
    user_id = session["user_id"]
    accept = bool((request.get_json(silent=True) or {}).get("accept"))
    with _write_lock:
        conn = get_db()
        try:
            s = conn.execute("SELECT * FROM epic_name_suggestions WHERE id = ? AND user_id = ?",
                             (suggestion_id, user_id)).fetchone()
            if not s or s["status"] != "open":
                return jsonify({"error": "Dieser Vorschlag ist nicht mehr offen.", "code": "not_open"}), 400
            if not accept:
                conn.execute("UPDATE epic_name_suggestions SET status = 'rejected', decided_at = ? WHERE id = ?",
                             (now_iso(), suggestion_id))
                conn.commit()
                return jsonify({"ok": True})
            link = conn.execute("SELECT epic_account_id FROM epic_connections WHERE user_id = ?", (user_id,)).fetchone()
            if not link or epic_id_known(link["epic_account_id"]):
                return jsonify({"error": "Dein Epic-Konto ist bereits zugeordnet.", "code": "epic_support"}), 400
            # Passt dasselbe Lobby-Konto auch zu einem anderen Teilnehmer, entscheidet der Support.
            other = conn.execute(
                "SELECT 1 FROM epic_name_suggestions WHERE epic_id = ? AND user_id != ? AND status = 'open'",
                (s["epic_id"], user_id)).fetchone()
            ambiguous = conn.execute("SELECT 1 FROM scrim_participants WHERE round_id = ? AND user_id = ? AND epic_ambiguous = 1",
                                     (s["round_id"], user_id)).fetchone()
            if other or ambiguous:
                rnd = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (s["round_id"],)).fetchone()
                flag_epic_ambiguous(conn, rnd, user_id, s["name"])
                conn.commit()
                return jsonify({"error": "Zu diesem Namen passen mehrere Spieler – bitte melde dich beim Support, "
                                         "damit wir bestätigen, dass das Konto deins ist.", "code": "name_ambiguous"}), 409
            # Hat ein anderer Teilnehmer genau diesen Namen eingetragen, gehört er ihm.
            key = epic_name_key(s["name"])
            for o in conn.execute(
                "SELECT ec.epic_account_id, ec.display_name FROM scrim_participants sp "
                "JOIN epic_connections ec ON ec.user_id = sp.user_id "
                "WHERE sp.round_id = ? AND sp.status = 'accepted' AND sp.user_id != ?", (s["round_id"], user_id)):
                if epic_name_key(o["display_name"]) == key:
                    conn.execute("UPDATE epic_name_suggestions SET status = 'superseded', decided_at = ? WHERE id = ?",
                                 (now_iso(), suggestion_id))
                    conn.commit()
                    return jsonify({"error": f"„{s['name']}“ hat ein anderer Spieler genau so eingetragen – "
                                             "es kann dir nicht zugeordnet werden.", "code": "name_claimed"}), 409
            if not fill_epic_account_id(conn, user_id, s["epic_id"], s["name"], "lobby"):
                conn.commit()
                return jsonify({"error": "Dieses Epic-Konto ist bereits mit einem anderen ScrimPass-Konto verknüpft.",
                                "code": "epic_taken"}), 409
            conn.execute("UPDATE epic_name_suggestions SET status = 'accepted', decided_at = ? WHERE id = ?",
                         (now_iso(), suggestion_id))
            conn.commit()
            return jsonify({"ok": True})
        finally:
            conn.close()


@app.route("/api/epic/adopt-seen", methods=["POST"])
@limiter.limit("20 per hour")
@login_required
def api_epic_adopt_seen():
    """Übernimmt das vom SP-Client zuletzt gemeldete Fortnite-Konto (ID + Name),
    solange noch keine ID zugeordnet ist."""
    user_id = session["user_id"]
    conn = get_db()
    try:
        link = conn.execute(
            "SELECT epic_account_id, seen_epic_id, seen_name, seen_at FROM epic_connections WHERE user_id = ?",
            (user_id,)).fetchone()
        if not link:
            return jsonify({"error": "Trag zuerst dein Epic-Konto ein.", "code": "epic_not_linked"}), 400
        if epic_id_known(link["epic_account_id"]):
            return jsonify({"error": "Dein Epic-Konto ist bereits zugeordnet. Ändern geht über eine Änderungsanfrage.",
                            "code": "epic_support"}), 400
        seen_at = parse_iso(link["seen_at"]) if link["seen_at"] else None
        if (not EPIC_ACCOUNT_ID_RE.match(link["seen_epic_id"] or "") or not seen_at
                or datetime.now(timezone.utc) - seen_at > timedelta(days=14)):
            return jsonify({"error": "Es liegt kein aktuelles Konto vom SP-Client vor. Starte Fortnite mit laufendem SP-Client.",
                            "code": "nothing_seen"}), 400
        if not fill_epic_account_id(conn, user_id, link["seen_epic_id"], link["seen_name"], "adopted"):
            conn.commit()
            return jsonify({"error": "Dieses Epic-Konto ist bereits mit einem anderen ScrimPass-Konto verknüpft.",
                            "code": "epic_taken"}), 409
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Mehrheitsabgleich über die Fortnite-Session (Lobby)
#
# Fortnite gibt jedem Match eine eigene Server-Session-ID, die bei allen Spielern
# derselben Lobby gleich ist (im Log: "LogNet: Browse: <server>/...?EncryptionToken=
# <konto>:<session>"). Der SP-Client meldet sie bei Matchbeginn, mit der Platzierung
# und mit dem Replay. Für jedes Spiel eines Turniers (bzw. die Einzelrunde) gilt
# dann nur die Session, in der die MEISTEN angemeldeten Spieler gleichzeitig waren
# -- ein Pub- oder Privat-Match zwischen zwei Turnierspielen hat höchstens eine
# Handvoll Turnierspieler und fällt damit heraus, egal was dort gemeldet wird.
# Zusätzlich passt der Modus: in einem Solo-Turnier zählt keine Duo-Playlist.
# ---------------------------------------------------------------------------
SESSION_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def normalize_session_id(value):
    sid = str(value or "").strip().lower()
    return sid if SESSION_ID_RE.match(sid) else None


def normalize_playlist(value):
    p = str(value or "").strip()
    return p[:80] if re.match(r"^[A-Za-z0-9_\-]{1,80}$", p) else None


def playlist_team_size(playlist):
    """Teamgröße laut Playlist-Name (Playlist_DefaultSolo, ..._Duos, ..._Trio,
    ..._Squad) -- None, wenn der Name nichts darüber sagt (dann kein Filter)."""
    p = (playlist or "").lower()
    for word, size in (("solo", 1), ("duo", 2), ("trio", 3), ("squad", 4), ("quad", 4)):
        if word in p:
            return size
    return None


def event_key_of(round_row):
    return f"t{round_row['tournament_id']}" if round_row["tournament_id"] else f"r{round_row['id']}"


def event_games(conn, round_row):
    if round_row["tournament_id"]:
        return [g for g in tournament_games(conn, round_row["tournament_id"]) if g["status"] != "cancelled"]
    return [round_row]


def record_client_session(conn, round_row, user_id, session_id, playlist=None, placement=None, started_at=None):
    """Merkt sich: dieser Spieler war in dieser Session. Eine Platzierung wird
    ergänzt, eine schon bekannte nie durch "unbekannt" überschrieben; als
    Beginn gilt die früheste Angabe."""
    started = (started_at or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """
        INSERT INTO client_match_sessions (event_key, user_id, session_id, playlist, placement, started_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(event_key, user_id, session_id) DO UPDATE SET
            playlist = COALESCE(excluded.playlist, client_match_sessions.playlist),
            placement = COALESCE(excluded.placement, client_match_sessions.placement),
            started_at = MIN(client_match_sessions.started_at, excluded.started_at)
        """,
        (event_key_of(round_row), user_id, session_id, playlist, placement, started),
    )


def session_min_players(active_clients):
    """So viele Spieler mit SP-Client müssen mindestens in einer Session gewesen
    sein, damit sie überhaupt als Turnier-Lobby in Frage kommt: 30 % aller Spieler,
    deren Client in diesem Turnier irgendeine Session gemeldet hat, mindestens 2,
    höchstens REPLAY_MATCH_MIN_PLAYERS. Bei Mini-Tests mit 1-2 Clients reicht einer."""
    if active_clients <= 2:
        return 1
    return max(2, min(REPLAY_MATCH_MIN_PLAYERS, -(-active_clients * 3 // 10)))


def _event_session_data(conn, round_row):
    """Gemeinsame Grundlage für die Lobby-Wahl: (spiele, sessions, mindestzahl, fenster).
    sessions: {session_id: {"users", "starts" (Liste), "start" (frühester), "mode_ok"}};
    fenster: {spiel_id: (von, bis)} -- Sessions, die darin begannen, kommen für das Spiel in Frage."""
    games = event_games(conn, round_row)
    if not games:
        return [], {}, 1, {}
    team_size = games[0]["team_size"] or 1
    participants = {r["user_id"] for r in conn.execute(
        "SELECT user_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
        (games[0]["id"],)).fetchall()}
    sessions = {}
    for r in conn.execute(
        "SELECT user_id, session_id, playlist, started_at FROM client_match_sessions WHERE event_key = ?",
        (event_key_of(round_row),)).fetchall():
        if r["user_id"] not in participants:
            continue
        s = sessions.setdefault(r["session_id"], {"users": set(), "starts": [], "start": None, "mode_ok": True})
        s["users"].add(r["user_id"])
        start = parse_iso(r["started_at"])
        s["starts"].append(start)
        if s["start"] is None or start < s["start"]:
            s["start"] = start
        size = playlist_team_size(r["playlist"])
        if size is not None and size != team_size:
            s["mode_ok"] = False
    for s in sessions.values():
        # Typischer Matchbeginn (Median): eine einzelne falsch gehende PC-Uhr verschiebt ihn nicht.
        st = sorted(s["starts"])
        s["median"] = st[len(st) // 2]
    active = len(set().union(*(s["users"] for s in sessions.values()))) if sessions else 0
    need = session_min_players(active)
    lives = [game_live_at(g) for g in games]
    windows = {}
    for i, g in enumerate(games):
        lo = lives[i] - REPLAY_START_SLACK
        hi = lives[i + 1] - REPLAY_START_SLACK if i + 1 < len(games) else lives[i] + CLIENT_REPORT_LATEST
        windows[g["id"]] = (lo, hi)
    return games, sessions, need, windows


def game_lobby_candidates(sessions, need, window, mode_check=True):
    lo, hi = window
    return [(sid, s) for sid, s in sessions.items()
            if (s["mode_ok"] or not mode_check) and len(s["users"]) >= need and lo <= s["start"] < hi]


def single_game_lobby(sessions, window):
    """Session-ID, wenn im Zeitfenster eines Spiels genau EINE Lobby mit Angemeldeten
    erkannt wurde -- dann ist sie die Hauptlobby, etwas anderes kann es nicht sein.
    Kommt eine zweite dazu, gilt wieder die normale Wahl (offener Qualifier: Admin)."""
    lobbies = game_lobby_candidates(sessions, 1, window, mode_check=False)
    return lobbies[0][0] if len(lobbies) == 1 else None


def resolve_event_sessions(conn, round_row):
    """{runden_id: session_id} -- welche Fortnite-Session für welches Spiel zählt.

    Jedes Spiel hat ein Zeitfenster: ab dem Zeitpunkt, an dem sein Schlüssel
    sichtbar wurde (früher kann niemand in die Turnier-Lobby), bis das nächste
    Spiel dran ist. Unter den Sessions, die in diesem Fenster begannen, im
    richtigen Modus gespielt wurden und genug Turnierspieler hatten, gewinnt die
    mit den MEISTEN Turnierspielern (bei Gleichstand die frühere). Wird bei jeder
    neuen Meldung neu berechnet -- eine früh gemeldete Privat-Lobby verliert also
    automatisch, sobald die echte Lobby mehr Spieler hat.

    Offene Qualifier (unbegrenzte Anmeldung): Dort sitzen auch in den Überlauf-
    Lobbys viele Angemeldete -- die Mehrheit sagt nichts. Es zählt die vom Admin
    bestätigte Hauptlobby (lobby_session_id), bis dahin vorläufig die Lobby, die
    zuerst begann (sie hat sich als erste gefüllt)."""
    games, sessions, need, windows = _event_session_data(conn, round_row)
    if not games:
        return {}
    open_lobby = overflow_possible(conn, games[0])
    chosen = {}
    for g in games:
        locked = g["lobby_session_id"] if "lobby_session_id" in g.keys() else None
        if locked:
            chosen[g["id"]] = locked
            continue
        if not sessions:
            continue
        if open_lobby and single_game_lobby(sessions, windows[g["id"]]):
            # Nur eine Lobby im Code -> sie ist die Hauptlobby (auch bei wenigen Angemeldeten).
            chosen[g["id"]] = single_game_lobby(sessions, windows[g["id"]])
            continue
        candidates = game_lobby_candidates(sessions, need, windows[g["id"]])
        if not candidates:
            # Der Playlist-Name passt nicht zur Teamgröße (z. B. heißt die Turnier-Insel
            # intern anders als erwartet): Entscheidend ist trotzdem, wo die meisten
            # Angemeldeten waren -- lieber werten als ein ganzes Spiel verwerfen.
            candidates = game_lobby_candidates(sessions, need, windows[g["id"]], mode_check=False)
            if candidates:
                app.logger.warning("Spiel #%s: Playlist passt nicht zur Teamgröße -- Mehrheits-Session trotzdem gewertet.",
                                   g["id"])
                title = f"Aktion nötig: Spielmodus prüfen ({round_display_name(g)})"
                if not conn.execute("SELECT 1 FROM notifications WHERE title = ? LIMIT 1", (title,)).fetchone():
                    notify_admins(conn, "mode_mismatch", title,
                                  f"Die Lobby von {round_display_name(g)} lief laut Fortnite in einem Modus, der nicht zur "
                                  f"Teamgröße der Runde passt. Gewertet wird trotzdem (die meisten Angemeldeten waren dort) – "
                                  f"prüf kurz, ob die Lobby richtig eingestellt war.", link=f"round:{g['id']}")
        if candidates:
            if open_lobby:
                chosen[g["id"]] = min(candidates, key=lambda c: (c[1]["median"], -len(c[1]["users"]), c[0]))[0]
            else:
                chosen[g["id"]] = max((len(s["users"]), -s["start"].timestamp(), sid) for sid, s in candidates)[2]
    return chosen


def lobby_confirm_needed(conn, game):
    """Offener Qualifier, Hauptlobby noch nicht bestätigt, aber mehrere Lobbys mit
    Turnierspielern erkannt -> das Spiel wird erst nach der Bestätigung abgeschlossen."""
    if game["status"] != "open" or ("lobby_session_id" in game.keys() and game["lobby_session_id"]):
        return False
    if not overflow_possible(conn, game):
        return False                      # alle passen in eine Lobby -> es gibt nur die eine
    _games, sessions, need, windows = _event_session_data(conn, game)
    if game["id"] not in windows:
        return False
    # Gibt es im Code nur EINE Lobby, ist sie die Hauptlobby -- nichts zu bestätigen.
    # Erst ab zwei Lobbys mit Angemeldeten wählt der Admin. Wird dynamisch berechnet:
    # taucht eine zweite Lobby auf, ist die Bestätigung wieder nötig.
    return len(game_lobby_candidates(sessions, 1, windows[game["id"]], mode_check=False)) >= 2


def event_lobbies(conn, game):
    """Für den Admin: alle erkannten Lobbys (Sessions) im Zeitfenster eines Spiels,
    mit Spielerzahl, Beginn und den gemeldeten besten Platzierungen."""
    _games, sessions, need, windows = _event_session_data(conn, game)
    if game["id"] not in windows:
        return []
    lo, hi = windows[game["id"]]
    chosen = resolve_event_sessions(conn, game).get(game["id"])
    only = single_game_lobby(sessions, windows[game["id"]])
    key = event_key_of(game)
    names = {r["user_id"]: r for r in conn.execute(
        "SELECT sp.user_id, u.username, t.name AS team_name, ec.display_name AS epic_display_name FROM scrim_participants sp "
        "JOIN users u ON u.id = sp.user_id LEFT JOIN teams t ON t.id = sp.team_id "
        "LEFT JOIN epic_connections ec ON ec.user_id = sp.user_id WHERE sp.round_id = ?", (game["id"],)).fetchall()}
    out = []
    for sid, s in sessions.items():
        if not (lo <= s["start"] < hi) and sid != chosen:
            continue
        reports = conn.execute(
            "SELECT user_id, placement FROM client_match_sessions WHERE event_key = ? AND session_id = ? "
            "AND placement IS NOT NULL ORDER BY placement ASC", (key, sid)).fetchall()
        top, seen = [], set()
        for r in reports:
            n = names.get(r["user_id"])
            label = (n["team_name"] or n["username"]) if n else r["user_id"]
            if label in seen:
                continue
            seen.add(label)
            top.append({"placement": r["placement"], "name": label})
            if len(top) >= 5:
                break
        players = []
        for uid in s["users"]:
            n = names.get(uid)
            if n:
                players.append({"username": n["username"], "epicName": n["epic_display_name"], "team": n["team_name"]})
        players.sort(key=lambda x: (x["team"] or "", x["username"] or ""))
        out.append({"sessionId": sid, "players": len(s["users"]), "startedAt": s["median"].strftime("%Y-%m-%d %H:%M:%S"),
                    "modeOk": s["mode_ok"], "eligible": len(s["users"]) >= need, "chosen": sid == chosen,
                    "locked": sid == (game["lobby_session_id"] if "lobby_session_id" in game.keys() else None),
                    "onlyLobby": sid == only,
                    "parkedReplays": conn.execute("SELECT COUNT(*) AS c FROM parked_replays WHERE event_key = ? "
                                                  "AND session_id = ?", (key, sid)).fetchone()["c"],
                    "top": top, "playerList": players})
    out.sort(key=lambda x: x["startedAt"])
    return out


def session_verdict(conn, round_row, session_id):
    """Zu welchem Spiel gehört ein Match dieser Session? (game_row, None), oder
    (None, Grund), wenn die Session sicher NICHT die Turnier-Lobby war (in ihrem
    Zeitfenster zählt eine andere, oder falscher Modus), oder (None, None), wenn
    sich (noch) nichts sagen lässt."""
    if not session_id:
        return None, None
    chosen = resolve_event_sessions(conn, round_row)
    games = event_games(conn, round_row)
    for g in games:
        if chosen.get(g["id"]) == session_id:
            return g, None
    rows = conn.execute(
        "SELECT playlist, started_at FROM client_match_sessions WHERE event_key = ? AND session_id = ?",
        (event_key_of(round_row), session_id)).fetchall()
    if not rows:
        return None, None
    # Kein hartes Aus mehr allein wegen des Playlist-Namens (siehe resolve_event_sessions):
    # verworfen wird nur, wenn im selben Zeitraum eine andere Session die Mehrheit hat.
    start = min(parse_iso(r["started_at"]) for r in rows)
    lives = [game_live_at(g) for g in games]
    for i, g in enumerate(games):
        lo = lives[i] - REPLAY_START_SLACK
        hi = lives[i + 1] - REPLAY_START_SLACK if i + 1 < len(games) else lives[i] + CLIENT_REPORT_LATEST
        if lo <= start < hi and chosen.get(g["id"]):
            if overflow_possible(conn, round_row):
                return None, ("Dieses Match lief in einer Überlauf-Lobby -- gewertet wird nur die Hauptlobby "
                              "(die ersten 100 Spieler im Code).")
            return None, ("In diesem Zeitraum waren die meisten Turnierspieler in einer anderen Lobby -- "
                          "dieses Match war ein anderes (z. B. ein Pub- oder Privat-Match).")
    return None, None


def clear_round_replay(conn, round_id):
    """Verwirft die Replay-Auswertung eines offenen Spiels (Eliminierungen,
    Replay-Platzierungen, Lobby-Liste), z. B. weil sie aus der falschen Lobby
    stammt. Client-Meldungen und Admin-Einträge bleiben. Committet nicht."""
    app.logger.warning("Replay-Auswertung von Runde #%s verworfen (falsche Lobby).", round_id)
    conn.execute("DELETE FROM round_eliminations WHERE round_id = ?", (round_id,))
    conn.execute("DELETE FROM round_lobby_players WHERE round_id = ?", (round_id,))
    conn.execute("UPDATE scrim_participants SET replay_placement = NULL, replay_provisional = 0 WHERE round_id = ?",
                 (round_id,))
    conn.execute("UPDATE scrim_rounds SET replay_complete = 0, replay_total_players = NULL, replay_length_ms = NULL, "
                 "replay_session_id = NULL, lobby_roster_replays = 0 WHERE id = ?", (round_id,))


def apply_event_sessions(conn, round_row):
    """Schreibt die Client-Platzierungen aller offenen Spiele aus dem
    Mehrheitsabgleich: wer in der gewählten Session war und eine Platzierung
    gemeldet hat, bekommt sie; eine Platzierung aus einer anderen Session (Pub,
    Privat-Match) wird zurückgenommen. Platzierungen ohne Session-Bezug (z. B. vom
    Admin eingetragen) bleiben unangetastet. Committet nicht selbst."""
    chosen = resolve_event_sessions(conn, round_row)
    key = event_key_of(round_row)
    reapply = []
    for g in event_games(conn, round_row):
        if g["status"] != "open":
            continue
        sid = chosen.get(g["id"])
        if sid and g["replay_session_id"] != sid:
            if g["replay_session_id"]:
                # Das gespeicherte Replay stammt aus einer anderen Lobby als der, in der die
                # meisten Angemeldeten waren -> verwerfen; das Replay der Turnier-Lobby ersetzt es.
                clear_round_replay(conn, g["id"])
            # Schon früher eingetroffene (damals abgelehnte) Replays der jetzt gewählten Lobby anwenden
            # -- einmal je Lobby-Wahl, nicht bei jeder weiteren Client-Meldung.
            if g["replay_session_id"] or _parked_applied.get(g["id"]) != sid:
                reapply.append((g["id"], sid))
        reported = {}
        if sid:
            reported = {r["user_id"]: r["placement"] for r in conn.execute(
                "SELECT user_id, placement FROM client_match_sessions "
                "WHERE event_key = ? AND session_id = ? AND placement IS NOT NULL", (key, sid)).fetchall()}
        rows = conn.execute(
            "SELECT user_id, team_id, placement, client_session_id FROM scrim_participants "
            "WHERE round_id = ? AND status = 'accepted'", (g["id"],)).fetchall()
        team_place = {}
        if (g["team_size"] or 1) > 1:
            for p in rows:
                if p["team_id"] and p["user_id"] in reported:
                    team_place[p["team_id"]] = min(team_place.get(p["team_id"], 999), reported[p["user_id"]])
        for p in rows:
            place = reported.get(p["user_id"])
            if place is None and p["team_id"] in team_place:
                place = team_place[p["team_id"]]
            if place is not None:
                if p["client_session_id"] == sid and p["placement"] == place:
                    continue
                conn.execute(
                    "UPDATE scrim_participants SET placement = ?, auto_reported = 1, client_session_id = ? "
                    "WHERE round_id = ? AND user_id = ? AND (placement IS NULL OR client_session_id IS NOT NULL)",
                    (place, sid, g["id"], p["user_id"]))
            elif p["client_session_id"] is not None:
                conn.execute(
                    "UPDATE scrim_participants SET placement = NULL, auto_reported = 0, client_session_id = NULL "
                    "WHERE round_id = ? AND user_id = ?", (g["id"], p["user_id"]))
        _mark_round_finished_if_winner_known(conn, g["id"])
        if lobby_confirm_needed(conn, g):
            notify_lobby_confirm(conn, g)
    for game_id, sid in reapply:
        _parked_applied[game_id] = sid
        apply_parked_replays(conn, key, game_id, sid)
    return chosen


_parked_applied = {}


def notify_lobby_confirm(conn, game):
    title = f"Hauptlobby bestätigen: {round_display_name(game)}"
    if conn.execute("SELECT 1 FROM notifications WHERE title = ? LIMIT 1", (title,)).fetchone():
        return
    notify_admins(conn, "lobby_confirm", title,
                  "Mehr Angemeldete als Plätze in einer Lobby – im Code kann es Überlauf-Lobbys geben. Gewertet wird "
                  "nur die Hauptlobby (die ersten 100) – vorläufig die, die zuerst begann. Bitte im Admin-Bereich beim Spiel unter "
                  "„Lobbys“ bestätigen (z. B. anhand des Siegers im Stream). Bis dahin wird das Spiel nicht abgeschlossen.",
                  link=f"round:{game['id']}")


PARKED_REPLAYS_PER_SESSION = 3
PARKED_REPLAY_MAX_BYTES = 400_000


def park_replay(conn, round_row, session_id, parsed, uploader_user_id, received_at, started_at, epic_hint):
    """Hebt ein ausgewertetes Turnier-Replay (als JSON) für seine Session auf --
    höchstens die PARKED_REPLAYS_PER_SESSION längsten je Lobby. Committet nicht."""
    if not session_id or not round_row or not round_row["tournament_id"] or not isinstance(parsed, dict):
        return
    try:
        blob = json.dumps(parsed)
    except (TypeError, ValueError):
        return
    if len(blob) > PARKED_REPLAY_MAX_BYTES:
        return
    key = event_key_of(round_row)
    conn.execute(
        "INSERT INTO parked_replays (event_key, session_id, round_id, uploader_user_id, parsed_json, received_at, "
        "started_at, epic_hint) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (key, session_id, round_row["id"], uploader_user_id, blob,
         received_at.isoformat() if received_at else None, started_at.isoformat() if started_at else None, epic_hint))
    rows = conn.execute("SELECT id, LENGTH(parsed_json) AS n FROM parked_replays WHERE event_key = ? AND session_id = ? "
                        "ORDER BY n DESC, id ASC", (key, session_id)).fetchall()
    for r in rows[PARKED_REPLAYS_PER_SESSION:]:
        conn.execute("DELETE FROM parked_replays WHERE id = ?", (r["id"],))


def overflow_replay_unneeded(conn, round_row, session_id, length_ms=None):
    """Offener Qualifier: Replays aus Lobbys, die (noch) nicht gewertet werden, braucht
    der Server nur, um sie aufzuheben (falls der Admin diese Lobby doch zur Hauptlobby
    macht) -- und dafür reichen die PARKED_REPLAYS_PER_SESSION längsten. Ein weiteres,
    nicht längeres Replay dieser Lobby muss weder hochgeladen noch ausgewertet werden.
    Hält bei Hunderten Spielern in Überlauf-Lobbys die Auswertung für Lobby 1 frei."""
    if not session_id or not overflow_possible(conn, round_row):
        return False
    if session_id in set(resolve_event_sessions(conn, round_row).values()):
        return False
    rows = conn.execute("SELECT parsed_json FROM parked_replays WHERE event_key = ? AND session_id = ?",
                        (event_key_of(round_row), session_id)).fetchall()
    if len(rows) < PARKED_REPLAYS_PER_SESSION:
        return False
    if not isinstance(length_ms, (int, float)) or isinstance(length_ms, bool) or length_ms <= 0:
        return True
    lengths = []
    for r in rows:
        try:
            lengths.append(float(json.loads(r["parsed_json"]).get("lengthMs") or 0))
        except (ValueError, AttributeError, TypeError):
            lengths.append(0)
    return length_ms <= min(lengths) + 5000


def latest_client_session(conn, round_row, user_id):
    """Die zuletzt vom SP-Client dieses Spielers gemeldete Fortnite-Session im Turnier."""
    row = conn.execute("SELECT session_id FROM client_match_sessions WHERE event_key = ? AND user_id = ? "
                       "ORDER BY started_at DESC, id DESC LIMIT 1", (event_key_of(round_row), user_id)).fetchone()
    return row["session_id"] if row else None


def apply_parked_replays(conn, event_key, round_id, session_id):
    """Wendet die aufgehobenen Replays einer (jetzt gewerteten) Lobby auf ihr Spiel an."""
    rows = conn.execute("SELECT * FROM parked_replays WHERE event_key = ? AND session_id = ? ORDER BY id",
                        (event_key, session_id)).fetchall()
    for r in rows:
        try:
            parsed = json.loads(r["parsed_json"])
        except ValueError:
            continue
        parsed["sessionId"] = session_id
        try:
            _apply_replay_placements(conn, round_id, r["uploader_user_id"], parsed,
                                     received_at=parse_client_time(r["received_at"]),
                                     started_at=parse_client_time(r["started_at"]),
                                     epic_hint=r["epic_hint"], from_park=True)
        except Exception:
            app.logger.exception("Aufgehobenes Replay #%s für Runde #%s nicht anwendbar", r["id"], round_id)


def client_session_payload(data):
    """(session_id, playlist, matchbeginn) aus einer Client-Anfrage (JSON oder Formular)."""
    sid = normalize_session_id(data.get("sessionId"))
    playlist = normalize_playlist(data.get("playlist"))
    started = replay_start_hint(parse_client_time(data.get("matchStartedAt")),
                                parse_client_time(data.get("sentAt")), datetime.now(timezone.utc))
    return sid, playlist, started


@app.route("/api/client/matches/<int:round_id>/session", methods=["POST"])
@client_required
def api_client_session(round_id):
    """Der Client meldet bei Matchbeginn, in welcher Fortnite-Session (Lobby) er
    ist -- Grundlage des Mehrheitsabgleichs, auch für Spieler, deren Platzierung
    später nicht aus dem Log kommt."""
    user_id = request.client_user_id
    if request.client_outdated:
        return client_outdated_response(user_id)
    data = request.get_json(silent=True) or {}
    sid, playlist, started = client_session_payload(data)
    if not sid:
        return jsonify({"error": "Ungültige Session."}), 400
    conn = get_db()
    try:
        round_row = open_entry_round(conn, round_id)
        if not round_row:
            return jsonify({"error": "Runde nicht gefunden oder bereits abgeschlossen."}), 404
        if not conn.execute("SELECT 1 FROM scrim_participants WHERE round_id = ? AND user_id = ? AND status = 'accepted'",
                            (round_row["id"], user_id)).fetchone() \
                and not client_spectates(conn, user_id, round_row):
            return jsonify({"error": "Du bist für diese Runde nicht angemeldet."}), 403
        lo, hi = replay_upload_window(conn, round_row)
        now = datetime.now(timezone.utc)
        if now < lo or now > hi:
            return jsonify({"error": "Außerhalb des Zeitfensters dieser Runde."}), 400
        identity = reconcile_epic_identity(conn, user_id, data.get("epicAccountId"), data.get("epicDisplayName"))
        if identity == "mismatch":
            flag_epic_mismatch(conn, round_row, user_id)
            conn.commit()
            return jsonify({"error": "Das in Fortnite angemeldete Epic-Konto passt nicht zu deinem verknüpften Epic-Konto.",
                            "code": "epic_mismatch"}), 409
        record_client_session(conn, round_row, user_id, sid, playlist, None, started or now)
        apply_event_sessions(conn, round_row)
        game, _reason = session_verdict(conn, round_row, sid)
        conn.commit()
        return jsonify({"ok": True, "gameNo": game["game_no"] if game is not None else None,
                        "identity": identity})
    finally:
        conn.close()


@app.route("/api/client/matches/<int:round_id>/report", methods=["POST"])
@client_required
def api_client_report(round_id):
    """Automatische Ergebnis-Meldung vom Companion-Client. Speichert nur die
    Platzierung — Credits gibt es erst, wenn der Admin die Runde abschließt
    und die gemeldeten Platzierungen prüft (der Client läuft auf dem Rechner
    des Spielers und kann grundsätzlich manipuliert werden, Credits sind
    auszahlbar)."""
    user_id = request.client_user_id
    if request.client_outdated:
        return client_outdated_response(user_id)
    data = request.get_json(silent=True) or {}
    placement = data.get("placement")
    if not isinstance(placement, int) or isinstance(placement, bool) or placement < 1:
        return jsonify({"error": "Ungültige Platzierung."}), 400

    # Ab Client 1.0.6: aus welcher Fortnite-Session (Lobby) die Platzierung stammt.
    # Welches Spiel sie betrifft -- oder ob sie aus einem Pub-/Privat-Match stammt
    # und gar nicht zählt --, entscheidet dann der Mehrheitsabgleich.
    session_id, playlist, match_started = client_session_payload(data)

    conn = get_db()
    round_row = open_entry_round(conn, round_id)
    if not round_row:
        conn.close()
        return jsonify({"error": "Runde nicht gefunden oder bereits abgeschlossen."}), 404
    round_id = round_row["id"]
    if round_row["tournament_id"] and not session_id:
        # Mehrspiel-Turnier: der Client rät das Spiel anhand des Zeitplans. Bei
        # Verspätungen läge er daneben -- deshalb zählt die Meldung für das
        # früheste Spiel, das schon dran ist, noch läuft und für das dieser
        # Spieler noch nichts gemeldet hat (Matches laufen nacheinander).
        now_r = datetime.now(timezone.utc)
        for g in tournament_games(conn, round_row["tournament_id"]):
            if g["status"] != "open" or g["finished_at"] or game_live_at(g) > now_r + timedelta(minutes=3):
                continue
            mine = conn.execute(
                "SELECT placement, auto_reported FROM scrim_participants WHERE round_id = ? AND user_id = ? AND status = 'accepted'",
                (g["id"], user_id)).fetchone()
            if mine and not (mine["auto_reported"] and mine["placement"]):
                round_row, round_id = g, g["id"]
                break
    participant = conn.execute(
        "SELECT * FROM scrim_participants WHERE round_id = ? AND user_id = ? AND status = 'accepted'",
        (round_id, user_id),
    ).fetchone()
    if not participant:
        conn.close()
        return jsonify({"error": "Du bist für diese Runde nicht angemeldet."}), 403

    starts_at = parse_iso(round_row["starts_at"])
    if not participant["checked_in_at"] or parse_iso(participant["checked_in_at"]) > starts_at + CLIENT_LATE_ACTIVATION_GRACE:
        conn.close()
        return jsonify({"error": "Der Client war vor Rundenstart nicht aktiv."}), 400
    now = datetime.now(timezone.utc)
    if now < starts_at - CLIENT_MATCH_EARLIEST or now > starts_at + CLIENT_REPORT_LATEST:
        conn.close()
        return jsonify({"error": "Ergebnis außerhalb des Zeitfensters dieser Runde."}), 400
    if not session_id and participant["auto_reported"] and participant["placement"]:
        conn.close()
        return jsonify({"error": "Für diese Runde wurde bereits ein Ergebnis gemeldet."}), 409
    # Mit welchem Epic-Konto wurde gespielt? Der Client liest es aus Fortnites
    # Log: ab 1.0.6 volle ID + Anzeigename aus der Login-Zeile (passt eins von
    # beiden, zählt die Meldung und das andere wird im Profil nachgezogen, siehe
    # reconcile_epic_identity), sonst gekürzt ("e7d...71f"). Ohne Angabe (alter
    # Client) nur für bestätigte Verknüpfungen (Epic-Login bzw. geprüftes Video).
    hint = normalize_epic_hint(data.get("epicIdHint"))
    link = conn.execute(
        "SELECT epic_account_id, verified_at FROM epic_connections WHERE user_id = ?", (user_id,)).fetchone()
    if not link:
        conn.close()
        return jsonify({"error": "Verknüpfe zuerst dein Epic-Konto.", "code": "epic_not_linked"}), 400
    identity = reconcile_epic_identity(conn, user_id, data.get("epicAccountId"), data.get("epicDisplayName"))
    if identity == "mismatch":
        flag_epic_mismatch(conn, round_row, user_id)
        conn.commit()
        conn.close()
        app.logger.warning("Client-Meldung Runde #%s von %s: weder Epic-ID noch Anzeigename passen.", round_id, user_id)
        return jsonify({
            "error": "Das in Fortnite angemeldete Epic-Konto passt nicht zu deinem verknüpften Epic-Konto.",
            "code": "epic_mismatch",
        }), 409
    if identity:
        pass                              # Konto belegt (ggf. eben korrigiert)
    elif hint and epic_id_known(link["epic_account_id"]):
        if not epic_hint_matches(link["epic_account_id"], hint):
            flag_epic_mismatch(conn, round_row, user_id)
            conn.commit()
            conn.close()
            app.logger.warning("Client-Meldung Runde #%s von %s: Epic-Konto passt nicht (%s).", round_id, user_id, hint)
            return jsonify({
                "error": "Das in Fortnite angemeldete Epic-Konto passt nicht zu deinem verknüpften Epic-Konto.",
                "code": "epic_mismatch",
            }), 409
    elif not link["verified_at"]:
        conn.execute("UPDATE scrim_participants SET client_outdated = 1 WHERE round_id = ? AND user_id = ?",
                     (round_id, user_id))
        conn.commit()
        conn.close()
        return jsonify({
            "error": "Bitte aktualisiere den SP-Client – diese Version kann dein Epic-Konto nicht prüfen.",
            "code": "client_update_required",
        }), 400

    wrong = foreign_match_reason(round_row, match_started, playlist)
    if wrong:
        # Einzelrunde: Match vor dem Code / anderer Modus -- zählt nicht
        conn.close()
        return jsonify({"ok": True, "placement": placement, "counted": False, "gameNo": None, "reason": wrong})
    if session_id:
        record_client_session(conn, round_row, user_id, session_id, playlist, placement,
                              match_started or datetime.now(timezone.utc))
        apply_event_sessions(conn, round_row)
        game, reason = session_verdict(conn, round_row, session_id)
        conn.commit()
        conn.close()
        if reason:
            app.logger.info("Client-Meldung Runde #%s von %s nicht gewertet: %s", round_id, user_id, reason)
        return jsonify({"ok": True, "placement": placement, "counted": game is not None,
                        "gameNo": game["game_no"] if game is not None else None, "reason": reason})

    if overflow_possible(conn, round_row):
        # Offener Qualifier: Ohne Lobby-Kennung ließe sich nicht sagen, ob die Platzierung
        # aus der Hauptlobby oder einer Überlauf-Lobby stammt -- dann zählt nur das Replay.
        conn.close()
        return jsonify({"ok": True, "placement": placement, "counted": False, "gameNo": None,
                        "reason": "Offener Qualifier: Meldung ohne Lobby-Kennung – gewertet wird über das Replay der Hauptlobby."})

    conn.execute(
        "UPDATE scrim_participants SET placement = ?, auto_reported = 1 WHERE round_id = ? AND user_id = ?",
        (placement, round_id, user_id),
    )
    # Bei Duo/Trio gilt für die ganze Lobby dieselbe Team-Platzierung -- ein
    # Team wird immer gemeinsam eliminiert. Reicht also, wenn EIN Mitglied
    # den Client aktiviert hat: die Meldung gilt automatisch fürs ganze Team.
    # "AND placement IS NULL" schützt eine bereits gesetzte Platzierung eines
    # Teamkollegen (eigene Meldung oder manueller Admin-Eintrag) davor,
    # nachträglich überschrieben zu werden.
    if round_row["team_size"] > 1 and participant["team_id"]:
        conn.execute(
            "UPDATE scrim_participants SET placement = ?, auto_reported = 1 "
            "WHERE round_id = ? AND team_id = ? AND user_id != ? AND status = 'accepted' AND placement IS NULL",
            (placement, round_id, participant["team_id"], user_id),
        )
    _mark_round_finished_if_winner_known(conn, round_id)
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "placement": placement})


EPIC_ID_RE = re.compile(r"^[0-9a-f]{32}$", re.IGNORECASE)
# So viele angemeldete Mitspieler müssen mindestens in einer Replay vorkommen,
# damit sie dieser Runde zugeordnet wird (bei kleinen Runden die Hälfte).
REPLAY_MATCH_MIN_PLAYERS = 10
# Der benutzerdefinierte Schlüssel wird angemeldeten Spielern frühestens so lange
# vor Rundenstart angezeigt -- egal, wann der Admin ihn einträgt.
MATCH_CODE_REVEAL_BEFORE = timedelta(minutes=2)
# ... und nach so langer Anzeige wieder ausgeblendet (dann läuft das Spiel längst)
MATCH_CODE_SHOW_FOR = timedelta(minutes=12)
# Turnier: der Code eines Spiels ist 12 Minuten sichtbar, dann verschwindet die Karte bis zum nächsten Code
TOURNAMENT_CODE_SHOW_FOR = timedelta(minutes=12)
# Ist so lange nach dem Start noch kein Schlüssel eingetragen, wird die Runde
# (statt storniert) um AUTO_POSTPONE verschoben -- beim Turnier samt Folgespielen.
CODE_MISSING_GRACE = timedelta(minutes=10)
AUTO_POSTPONE = timedelta(minutes=30)
MAX_AUTO_POSTPONES = 4


@app.route("/api/client/matches/<int:round_id>/replay", methods=["POST"])
@client_required
def api_client_upload_replay(round_id):
    """Nimmt eine hochgeladene Fortnite-Replay-Datei entgegen. Anders als
    /report (nur die eigene Platzierung) steckt in einer Replay-Datei die
    Eliminierungs-Reihenfolge der GANZEN Lobby — daraus lassen sich
    Platzierungen für alle per Epic-Account verknüpften Teilnehmer dieser
    Runde ableiten, auch für die, deren eigener Client nicht aktiv war.
    Wird im Hintergrund ausgewertet (process_replay_async), damit der Upload
    selbst nicht durch das oft mehrere zehn Sekunden dauernde Parsen
    blockiert."""
    user_id = request.client_user_id
    if request.client_outdated:
        return client_outdated_response(user_id)
    arrived_at = datetime.now(timezone.utc)      # bevor die Datei empfangen wird

    conn = get_db()
    round_row = open_entry_round(conn, round_id)
    # Schon abgeschlossene Gratisrunde: ein später eintreffendes Replay verbessert das Ergebnis noch
    late_single = None
    if not round_row:
        late_single = late_upload_round(conn, round_id)
        late_single = late_single if late_single is not None and not late_single["tournament_id"] else None
        round_row = late_single
    if not round_row:
        conn.close()
        return jsonify({"error": "Runde nicht gefunden oder bereits abgeschlossen."}), 404
    round_id = round_row["id"]
    participant = conn.execute(
        "SELECT * FROM scrim_participants WHERE round_id = ? AND user_id = ? AND status = 'accepted'",
        (round_id, user_id),
    ).fetchone()
    if not participant and not client_spectates(conn, user_id, round_row):
        conn.close()
        return jsonify({"error": "Du bist für diese Runde nicht angemeldet."}), 403

    lo, hi = replay_upload_window(conn, round_row)
    if not late_single and (arrived_at < lo or arrived_at > hi):
        conn.close()
        return jsonify({"error": "Außerhalb des Zeitfensters dieser Runde."}), 400
    conn.close()
    if not make_room_for_upload(request.content_length):
        return storage_full_response()

    replay_file = request.files.get("replay")
    if not replay_file or not replay_file.filename:
        return jsonify({"error": "Keine Replay-Datei übermittelt."}), 400

    round_dir = REPLAYS_DIR / str(round_id)
    round_dir.mkdir(parents=True, exist_ok=True)
    dest_path = round_dir / f"{secrets.token_hex(8)}.replay"
    try:
        replay_file.save(dest_path)
    except OSError:
        _cleanup_replay(dest_path)
        return storage_full_response()

    # Der Client schickt Matchbeginn und seine aktuelle Uhrzeit mit (siehe replay_start_hint).
    hint = replay_start_hint(parse_client_time(request.form.get("startedAt")),
                             parse_client_time(request.form.get("sentAt")), arrived_at)
    # Einzelrunde: ein Match, das vor dem Code begann oder einen anderen Modus hatte (z. B. ein
    # Duo-Pub-Match zweier Angemeldeter), gehört nicht zu dieser Runde -- nicht werten.
    playlist_in = normalize_playlist(request.form.get("playlist"))
    sid_in = normalize_session_id(request.form.get("sessionId"))
    if not playlist_in and sid_in:
        # Replay-Uploads schicken den Modus nicht mit -- aus der Client-Meldung derselben Session nehmen
        c2 = get_db()
        try:
            prow = c2.execute("SELECT playlist, MIN(started_at) AS st FROM client_match_sessions WHERE session_id = ? "
                              "AND playlist IS NOT NULL", (sid_in,)).fetchone()
        finally:
            c2.close()
        if prow and prow["playlist"]:
            playlist_in = prow["playlist"]
            if prow["st"] and (not hint or parse_iso(prow["st"]) < hint):
                hint = parse_iso(prow["st"])
    wrong = foreign_match_reason(round_row, hint, playlist_in)
    if wrong:
        _cleanup_replay(dest_path)
        return jsonify({"error": wrong, "code": "foreign_match"}), 409
    # Ab 1.0.6: Fortnite-Session des aufgezeichneten Matches (Mehrheitsabgleich) und
    # das angemeldete Konto (ID + Anzeigename, siehe reconcile_epic_identity).
    session_id = normalize_session_id(request.form.get("sessionId"))
    epic_hint = normalize_epic_hint(request.form.get("epicIdHint"))
    conn = get_db()
    try:
        identity = reconcile_epic_identity(conn, user_id, request.form.get("epicAccountId"),
                                           request.form.get("epicDisplayName"))
        if identity in ("ok", "corrected", "filled"):
            epic_hint = normalize_epic_hint(request.form.get("epicAccountId")) or epic_hint
        if session_id and identity != "mismatch":
            record_client_session(conn, round_row, user_id, session_id,
                                  normalize_playlist(request.form.get("playlist")), None, hint or arrived_at)
            apply_event_sessions(conn, round_row)
        conn.commit()
    finally:
        conn.close()
    enqueue_replay(round_id, dest_path, user_id, started_at=hint, epic_hint=epic_hint, session_id=session_id)
    return jsonify({"ok": True})


# So lange vor dem eingetragenen Code darf ein Match einer Einzelrunde frühestens begonnen haben
FOREIGN_MATCH_SLACK = timedelta(seconds=0)   # ein Match mit Code beginnt immer erst nach dem Code


def foreign_match_reason(round_row, started, playlist):
    """Grund, warum ein gemeldetes Match sicher NICHT das Match dieser Einzelrunde ist, sonst None."""
    if round_row["tournament_id"]:
        return None
    size = playlist_team_size(playlist) if playlist else None
    if size is not None and size != (round_row["team_size"] or 1):
        return "Dieses Match hatte einen anderen Modus (z. B. Duo statt Solo) – es gehört nicht zu dieser Runde."
    code_at = parse_iso(round_row["match_code_set_at"]) if round_row["match_code_set_at"] else None
    if started and code_at and started < code_at - FOREIGN_MATCH_SLACK:
        return "Dieses Match begann, bevor der Code für die Runde da war – es gehört nicht zu dieser Runde."
    return None


@app.route("/api/client/replay-recording", methods=["POST"])
@client_required
def api_client_replay_recording():
    """Der SP-Client hat ein Match ohne Replay-Aufnahme bemerkt ("Wiederholungen
    aufzeichnen" aus): Hinweis in der Glocke, höchstens alle 12 Stunden."""
    data = request.get_json(silent=True) or {}
    if data.get("recording") is not False:
        return jsonify({"ok": True})
    user_id = request.client_user_id
    conn = get_db()
    try:
        recent = conn.execute(
            "SELECT 1 FROM notifications WHERE user_id = ? AND type = 'replays_off' AND created_at >= ?",
            (user_id, (datetime.now(timezone.utc) - timedelta(hours=12)).strftime("%Y-%m-%d %H:%M:%S"))).fetchone()
        if not recent:
            create_notification(
                conn, user_id, "replays_off", "Wiederholungen sind aus!",
                "Schalte in Fortnite „Wiederholungen aufzeichnen“ ein, sonst können wir dich nicht werten.")
            conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/client/matches/<int:round_id>/replay-needed", methods=["POST"])
@client_required
def api_client_replay_needed(round_id):
    """Vorab-Frage des Clients vor einem Upload: Bringt dieses Replay noch etwas?
    Nach einem Match wollen Dutzende Clients fast dieselbe Aufnahme hochladen --
    ist das Match schon vollständig ausgewertet, spart die Antwort "nein" das
    Hochladen und Zwischenspeichern. Im Zweifel lautet die Antwort "ja"."""
    user_id = request.client_user_id
    if request.client_outdated:
        # "Nein" erspart den Upload, der ohnehin abgelehnt würde.
        conn = get_db()
        notify_client_outdated(conn, user_id)
        conn.commit()
        conn.close()
        return jsonify({"needed": False})
    data = request.get_json(silent=True) or {}
    length_ms = data.get("lengthMs")
    if isinstance(length_ms, bool) or not isinstance(length_ms, (int, float)):
        length_ms = None
    conn = get_db()
    try:
        round_row = open_entry_round(conn, round_id)
        if not round_row:
            return jsonify({"needed": False})
        # spätestmöglicher Matchbeginn nach der Uhr des Servers (siehe process_replay_async)
        latest_start, _known = replay_match_start(length_ms, datetime.now(timezone.utc))
        needed = replay_still_needed(conn, round_row["id"], latest_start, user_id, length_ms)
        if needed and overflow_replay_unneeded(conn, round_row, latest_client_session(conn, round_row, user_id),
                                               length_ms):
            needed = False
    finally:
        conn.close()
    return jsonify({"needed": bool(needed)})


@app.route("/api/matches/<int:round_id>/replay", methods=["POST"])
@login_required
def api_manual_upload_replay(round_id):
    """Fallback für Spieler, falls der SP-Client aus irgendeinem Grund nicht
    lief oder der automatische Upload fehlschlug: manuelles Hochladen der
    .replay-Datei über die Website. Läuft danach durch dieselbe Auswertung
    (apply_replay_placements) wie ein Client-Upload, bleibt aber — anders als
    dort — dauerhaft gespeichert und in manual_replay_uploads nachvollziehbar,
    damit ein Admin sich das Ergebnis im Admin-Bereich ansehen kann."""
    user_id = session["user_id"]
    arrived_at = datetime.now(timezone.utc)      # bevor die Datei empfangen wird

    conn = get_db()
    # Turnierspiel schon ausgewertet: ein Replay kann das Leaderboard trotzdem noch verbessern
    late = late_upload_round(conn, round_id)
    round_row = late or open_entry_round(conn, round_id)
    if not round_row:
        # Schon abgeschlossene Runde (bis REPLAY_HOLD_DAYS danach): Replay annehmen und für den
        # Admin aufheben -- er prüft es und trägt das Ergebnis nach.
        held = conn.execute("SELECT * FROM scrim_rounds WHERE id = ? AND status = 'completed'", (round_id,)).fetchone()
        if held and parse_iso(held["starts_at"]) >= arrived_at - timedelta(days=REPLAY_HOLD_DAYS):
            conn.close()
            return hold_replay_for_admin(held, user_id)
        conn.close()
        return jsonify({"error": "Runde nicht gefunden oder bereits abgeschlossen."}), 404
    round_id = round_row["id"]
    participant = conn.execute(
        "SELECT * FROM scrim_participants WHERE round_id = ? AND user_id = ? AND status = 'accepted'",
        (round_id, user_id),
    ).fetchone()
    # Admins dürfen ein Replay auch ohne eigene Anmeldung hochladen (z. B. das Replay des
    # Streamers, der bis zum Ende zugeschaut hat) -- gewertet wird es wie jedes andere.
    # Streamer: sein Client verfolgt jedes Turnierspiel (siehe api_client_matches) -- sein
    # Zuschauer-Replay bis zum Matchende muss dann auch angenommen werden.
    if not participant and user_id not in ADMIN_USER_IDS \
            and not (round_row["tournament_id"] and is_streamer(conn, user_id)):
        conn.close()
        return jsonify({"error": "Du bist für diese Runde nicht angemeldet."}), 403

    lo, hi = replay_upload_window(conn, round_row)
    if not late and (arrived_at < lo or arrived_at > hi):
        conn.close()
        return jsonify({"error": "Außerhalb des Zeitfensters dieser Runde."}), 400
    if not make_room_for_upload(request.content_length):
        conn.close()
        return storage_full_response()

    replay_file = request.files.get("replay")
    if not replay_file or not replay_file.filename:
        conn.close()
        return jsonify({"error": "Keine Replay-Datei übermittelt."}), 400

    round_dir = MANUAL_REPLAYS_DIR / str(round_id)
    round_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{secrets.token_hex(8)}.replay"
    dest_path = round_dir / stored_name
    try:
        replay_file.save(dest_path)
    except OSError:
        _cleanup_replay(dest_path)
        conn.close()
        return storage_full_response()
    live = replay_is_live(dest_path)
    if live is not False:
        dest_path.unlink(missing_ok=True)
        conn.close()
        if live is None:
            return jsonify({"error": "Das ist keine gültige Fortnite-Replay-Datei."}), 400
        return jsonify({
            "error": "Diese Aufnahme ist nicht abgeschlossen — Fortnite speichert die Replay erst fertig, "
                     "wenn du nach dem Match zurück in der Lobby bist.",
            "code": "replay_not_finished",
        }), 400
    # Relativ zu MANUAL_REPLAYS_DIR gespeichert (analog zu cheat_report_photos),
    # damit send_from_directory beim Download nicht außerhalb des Ordners lesen kann.
    relative_path = f"{round_id}/{stored_name}"

    original_filename = Path(replay_file.filename).name
    cur = conn.execute(
        "INSERT INTO manual_replay_uploads (round_id, user_id, original_filename, stored_path, status) "
        "VALUES (?, ?, ?, ?, 'pending')",
        (round_id, user_id, original_filename, relative_path),
    )
    manual_upload_id = cur.lastrowid
    conn.commit()
    conn.close()

    hint = replay_start_from_browser(
        original_filename, request.form.get("tzOffset"), request.form.get("clientNow"),
        request.form.get("fileModified"), replay_header_length_ms(dest_path), arrived_at)
    enqueue_replay(round_id, dest_path, user_id, manual_upload_id=manual_upload_id, started_at=hint)
    return jsonify({"ok": True, "uploadId": manual_upload_id})


REPLAY_HOLD_DAYS = 7
LATE_SINGLE_DAYS = 2


def hold_replay_for_admin(round_row, user_id):
    """Replay zu einer schon abgeschlossenen Runde: speichern (Status 'held'), Admins Bescheid geben.
    Ausgewertet wird es, sobald der Admin die Runde per Replay-Anfrage wieder öffnet."""
    conn = get_db()
    try:
        if not conn.execute("SELECT 1 FROM scrim_participants WHERE round_id = ? AND user_id = ? AND status = 'accepted'",
                            (round_row["id"], user_id)).fetchone() and user_id not in ADMIN_USER_IDS:
            return jsonify({"error": "Du bist für diese Runde nicht angemeldet."}), 403
        if not make_room_for_upload(request.content_length):
            return storage_full_response()
        replay_file = request.files.get("replay")
        if not replay_file or not replay_file.filename:
            return jsonify({"error": "Keine Replay-Datei übermittelt."}), 400
        round_dir = MANUAL_REPLAYS_DIR / str(round_row["id"])
        round_dir.mkdir(parents=True, exist_ok=True)
        stored_name = f"{secrets.token_hex(8)}.replay"
        dest = round_dir / stored_name
        try:
            replay_file.save(dest)
        except OSError:
            _cleanup_replay(dest)
            return storage_full_response()
        if replay_is_live(dest) is not False:
            dest.unlink(missing_ok=True)
            return jsonify({"error": "Das ist keine gültige, fertige Fortnite-Replay-Datei."}), 400
        conn.execute("INSERT INTO manual_replay_uploads (round_id, user_id, original_filename, stored_path, status) "
                     "VALUES (?, ?, ?, ?, 'held')",
                     (round_row["id"], user_id, Path(replay_file.filename).name, f"{round_row['id']}/{stored_name}"))
        who = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
        notify_admins(conn, "announcement", f"🎞️ Replay nachgereicht: {round_display_name(round_row)} (#{round_row['id']})",
                      f"{(who['username'] if who else None) or 'Ein Spieler'} hat ein Replay für die schon abgeschlossene "
                      f"Runde hochgeladen ({Path(replay_file.filename).name}).")
        conn.commit()
        return jsonify({"ok": True, "held": True,
                        "message": "Danke! Dein Replay ist eingegangen – wir prüfen es und tragen das Ergebnis nach."})
    finally:
        conn.close()


# Was der Spieler nach seinem Upload sieht (Status der Auswertung -> kurzer Text).
MANUAL_UPLOAD_RESULT_TEXT = {
    "pending": "Wird ausgewertet …",
    "held": "Eingegangen – wird vom Team geprüft und nachgetragen.",
    "applied": "Ausgewertet – deine Platzierung wurde übernommen.",
    "nothing_written": "Ausgewertet – das Replay brachte nichts Neues (die Platzierungen standen schon fest).",
    "round_not_open": "Nicht übernommen: Das Spiel ist schon abgeschlossen.",
    "invalid_data": "Nicht übernommen: Die Datei enthält keine auswertbaren Platzierungsdaten.",
    "parse_failed": "Nicht übernommen: Die Datei konnte nicht ausgewertet werden (beschädigt oder anderes Format).",
}


@app.route("/api/matches/<int:round_id>/replay-uploads/<int:upload_id>")
@login_required
def api_manual_upload_result(round_id, upload_id):
    """Stand der Auswertung eines eigenen Web-Uploads (für die Rückmeldung im Upload-Feld)."""
    conn = get_db()
    row = conn.execute("SELECT status, detail FROM manual_replay_uploads WHERE id = ? AND user_id = ?",
                       (upload_id, session["user_id"])).fetchone()
    conn.close()
    if not row:
        return jsonify({"error": "Upload nicht gefunden."}), 404
    status = row["status"] or "pending"
    ok = status in ("applied", "nothing_written")
    text = MANUAL_UPLOAD_RESULT_TEXT.get(status)
    if status in ("no_match_found", "better_round_found") or (text is None and row["detail"]):
        text = "Nicht übernommen: " + (row["detail"] or "Das Replay passt zu keinem Spiel dieser Runde.")
    return jsonify({"status": status, "done": status != "pending", "ok": ok,
                    "text": text or "Nicht übernommen.", "detail": row["detail"]})


@app.route("/api/matches/<int:round_id>/problem-report", methods=["POST"])
@login_required
def api_round_problem_report(round_id):
    """Kleine Zusatzoption neben dem manuellen Replay-Upload: ein Teilnehmer
    kann unabhängig von einem Datei-Upload kurz beschreiben, dass bei dieser
    Runde etwas nicht gestimmt hat (z.B. Platzierung wirkt falsch), damit der
    Admin es sich ansehen kann -- seit Runden sich jetzt automatisch
    abschließen, gibt es sonst keinen Moment mehr, an dem das zwangsläufig
    auffallen würde."""
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    description = (data.get("description") or "").strip()
    if not description:
        return jsonify({"error": "Bitte kurz beschreiben, was los war."}), 400
    if len(description) > 2000:
        return jsonify({"error": "Bitte kürzer fassen (max. 2000 Zeichen)."}), 400

    conn = get_db()
    participant = conn.execute(
        "SELECT 1 FROM scrim_participants WHERE round_id = ? AND user_id = ? AND status = 'accepted'",
        (round_id, user_id),
    ).fetchone()
    if not participant:
        conn.close()
        return jsonify({"error": "Du bist für diese Runde nicht angemeldet."}), 403

    conn.execute(
        "INSERT INTO round_problem_reports (round_id, user_id, description) VALUES (?, ?, ?)",
        (round_id, user_id, description),
    )
    # Zusätzlich ins Support-Postfach -- dort kann der Admin antworten.
    rrow = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    subject = f"Problem bei {round_display_name(rrow)}"[:120]
    conn.execute(
        "INSERT INTO support_messages (user_id, round_id, topic, subject, message, created_at) VALUES (?, ?, 'general', ?, ?, ?)",
        (user_id, round_id, subject, description, now_iso()),
    )
    who = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
    for admin_id in ADMIN_USER_IDS:
        create_notification(conn, admin_id, "support_new", "Neue Support-Nachricht",
                            f"{(who['username'] if who and who['username'] else 'Ein Spieler')}: {subject}", link="admin:support")
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


def _cleanup_replay(path):
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


def replay_is_live(path):
    """True, solange Fortnite die Replay noch aufnimmt bzw. nie abgeschlossen
    hat (IsLive-Flag im Datei-Kopf) -- solche Dateien sind verschlüsselt und
    nicht auswertbar. False = fertig, None = Kopf nicht lesbar."""
    try:
        with open(path, "rb") as f:
            data = f.read(8192)
        off = 0

        def u32():
            nonlocal off
            v = struct.unpack_from("<I", data, off)[0]
            off += 4
            return v

        def i32():
            nonlocal off
            v = struct.unpack_from("<i", data, off)[0]
            off += 4
            return v

        if u32() != 0x1CA2E27F:
            return None
        if u32() >= 7:
            count = i32()
            off += count * 20
        u32(); u32(); u32()          # LengthInMs, NetworkVersion, Changelist
        name_len = i32()             # FriendlyName (FString, negativ = UTF-16)
        off += name_len if name_len >= 0 else -name_len * 2
        return u32() != 0
    except (OSError, struct.error):
        return None


def _set_manual_upload_status(manual_upload_id, status, detail):
    if manual_upload_id is None:
        return
    conn = get_db()
    try:
        conn.execute(
            "UPDATE manual_replay_uploads SET status = ?, detail = ? WHERE id = ?",
            (status, detail, manual_upload_id),
        )
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Warteschlange für hochgeladene Replays. Nach einem Match laden viele Clients
# fast gleichzeitig hoch -- würde jeder Upload sofort seinen eigenen Parser
# starten (früher: ein Thread + ein Node-Prozess pro Upload), liefen bei 100
# Spielern 100 Parser auf einmal und der Server (512 MB Arbeitsspeicher) ginge
# in die Knie. Deshalb: einreihen und nacheinander auswerten, die größte Datei
# zuerst (die längste Aufnahme zeigt am meisten vom Match). Was nichts Neues
# mehr bringen kann, wird gar nicht erst ausgewertet (replay_still_needed).
# Jeder Auftrag liegt zusätzlich als kleine Datei neben dem Replay, damit nach
# einem Neustart nichts verloren ist.
# ---------------------------------------------------------------------------
REPLAY_PARSE_WORKERS = 1
# So oft wird die Auswertung einer Datei begonnen. Bricht der Server dabei zweimal
# ab (z. B. weil die Datei den Arbeitsspeicher sprengt), wird sie aufgegeben --
# sonst startete er nach jedem Neustart wieder mit derselben Datei und fiele erneut um.
REPLAY_MAX_ATTEMPTS = 2
REPLAY_START_SLACK = timedelta(minutes=3)
REPLAY_HINT_TOLERANCE = timedelta(minutes=5)
# Nicht alle Spieler laden im selben Moment ins Match: Ein Replay gilt erst als
# "kürzer" (und damit überflüssig), wenn es um mehr als diese Spanne kürzer ist.
REPLAY_SHORTER_MARGIN_MS = 3 * 60 * 1000
# Datenbank und Uploads teilen sich eine Festplatte. Diese Reserve bleibt immer
# frei -- eine volle Platte würde sonst jede Anmeldung und Abrechnung blockieren.
DISK_RESERVE_BYTES = 150 * 1024 * 1024
_replay_jobs = queue.PriorityQueue()
_replay_job_seq = itertools.count()
_replay_workers_lock = threading.Lock()
_replay_workers_started = False
REPLAY_NAME_RE = re.compile(r"(\d{4})\.(\d{2})\.(\d{2})-(\d{2})\.(\d{2})\.(\d{2})")


def _disk_free_bytes():
    try:
        return shutil.disk_usage(DATA_DIR).free
    except OSError:
        return None


def make_room_for_upload(size):
    """True, wenn eine Datei dieser Größe noch auf die Festplatte passt, ohne die
    Reserve für die Datenbank anzutasten. Wird es eng, werden zuerst die ältesten
    bereits ausgewerteten manuellen Replay-Dateien gelöscht -- der Eintrag im
    Admin-Bereich bleibt, nur die Datei selbst ist dann nicht mehr abrufbar."""
    need = max(int(size or 0), 0) + DISK_RESERVE_BYTES
    free = _disk_free_bytes()
    if free is None or free >= need:
        return True
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT stored_path FROM manual_replay_uploads WHERE status != 'pending' AND stored_path IS NOT NULL "
            "ORDER BY uploaded_at ASC, id ASC").fetchall()
    finally:
        conn.close()
    for r in rows:
        path = MANUAL_REPLAYS_DIR / r["stored_path"]
        if not path.is_file():
            continue
        _cleanup_replay(path)
        free = _disk_free_bytes()
        if free is None or free >= need:
            return True
    return False


def storage_full_response():
    # 507 ("zu wenig Speicher"): der SP-Client versucht es später von selbst noch einmal.
    return jsonify({
        "error": "Der Server-Speicher ist gerade voll. Bitte in ein paar Minuten noch einmal versuchen.",
        "code": "storage_full",
    }), 507


def parse_client_time(value):
    """ISO-Zeit vom Client (UTC) -> datetime, oder None."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def replay_start_hint(started_at, sent_at, arrived_at):
    """Matchbeginn laut Absender, umgerechnet auf die Uhr des Servers. Der
    Absender schickt zwei Zeiten SEINER Uhr mit: den Matchbeginn und "jetzt".
    Verwendet wird nur der Abstand dazwischen (wie lange der Matchbeginn her
    ist) -- eine falsch gehende Uhr des Absenders fällt damit heraus."""
    if not started_at or not sent_at:
        return None
    age = sent_at - started_at
    if not timedelta(0) <= age <= timedelta(hours=12):
        return None
    return arrived_at - age


def replay_start_from_browser(filename, tz_offset_minutes, client_now_ms, file_modified_ms, length_ms, arrived_at):
    """Matchbeginn eines über die Website hochgeladenen Replays -- aber nur, wenn
    zwei voneinander unabhängige Angaben übereinstimmen: die Uhrzeit im
    Dateinamen (UnsavedReplay-2026.11.18-17.31.05.replay, Ortszeit des
    Spieler-PCs) und "zuletzt geändert" der Datei abzüglich der Aufnahmelänge.
    Eine umbenannte, kopierte oder heruntergeladene Datei besteht den Abgleich
    nicht; dann gibt es keinen Hinweis (None) und der Server rechnet mit seiner
    eigenen Uhr (siehe replay_match_start)."""
    match = REPLAY_NAME_RE.search(filename or "")
    try:
        offset = int(tz_offset_minutes)
        now_ms = float(client_now_ms)
        modified_ms = float(file_modified_ms)
    except (TypeError, ValueError):
        return None
    if not match or not -900 <= offset <= 900:
        return None
    if isinstance(length_ms, bool) or not isinstance(length_ms, (int, float)) or not 0 < length_ms < 4 * 3600 * 1000:
        return None
    try:
        name_time = datetime(*(int(x) for x in match.groups()), tzinfo=timezone.utc)
        sent_at = datetime.fromtimestamp(now_ms / 1000, timezone.utc)
        file_start = datetime.fromtimestamp((modified_ms - length_ms) / 1000, timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None
    # Dateiname in Ortszeit (üblich) -- oder, falls Fortnite ihn doch in Weltzeit schreibt, direkt.
    for candidate in (name_time + timedelta(minutes=offset), name_time):
        if abs(candidate - file_start) <= REPLAY_HINT_TOLERANCE:
            return replay_start_hint(candidate, sent_at, arrived_at)
    return None


def replay_match_start(length_ms, received_at, hint=None):
    """(Matchbeginn, bekannt?) eines Replays. Am genauesten ist ein bestätigter
    Hinweis des Absenders (replay_start_hint); sonst Eingangszeit minus
    Aufnahmelänge -- das ist nie früher als der echte Beginn, weil erst nach der
    Aufnahme hochgeladen wird. Ohne beides bleibt nur die Eingangszeit, dann gilt
    der Beginn als unbekannt."""
    known = (not isinstance(length_ms, bool) and isinstance(length_ms, (int, float))
             and 0 < length_ms < 4 * 3600 * 1000)
    by_arrival = received_at - timedelta(milliseconds=length_ms) if known else received_at
    if hint and received_at - timedelta(hours=6) <= hint <= by_arrival + timedelta(minutes=5):
        return hint, True
    return by_arrival, known


def replay_header_length_ms(path):
    """Aufnahmelänge aus dem Kopf einer Replay-Datei (billig, ohne Parser)."""
    try:
        with open(path, "rb") as f:
            data = f.read(64)
        if struct.unpack_from("<I", data, 0)[0] != 0x1CA2E27F:
            return None
        off = 8
        if struct.unpack_from("<I", data, 4)[0] >= 7:
            off += 4 + struct.unpack_from("<i", data, 8)[0] * 20
        if off + 4 > len(data):
            with open(path, "rb") as f:
                data = f.read(off + 4)
        return struct.unpack_from("<I", data, off)[0]
    except (OSError, struct.error):
        return None


def _replay_adds_nothing(conn, game, uploader_user_id, length_ms):
    """Kann ein (weiteres) Replay dieses Uploaders dem Spiel nichts mehr hinzufügen?"""
    solo = (game["team_size"] or 1) <= 1
    if game["replay_complete"]:
        # Das Matchende ist ausgewertet: Reihenfolge und Kills stehen fest. Offen
        # sein kann nur noch der Beleg für Platz 1 -- den liefert allein das eigene
        # Replay des Siegers (bzw. eines Mitglieds des Sieger-Teams).
        if conn.execute(
            "SELECT 1 FROM scrim_participants WHERE round_id = ? AND status = 'accepted' AND replay_placement = 1 LIMIT 1",
            (game["id"],),
        ).fetchone():
            return True
        if solo and uploader_user_id is not None and not is_reload(game):
            # (nicht bei Reload: dort kann auch der Sieger früher schon ausgeschieden sein)
            epic = conn.execute(
                "SELECT epic_account_id FROM epic_connections WHERE user_id = ?", (uploader_user_id,)).fetchone()
            if epic and conn.execute(
                "SELECT 1 FROM round_eliminations WHERE round_id = ? AND eliminated_epic_id = ? LIMIT 1",
                (game["id"], (epic["epic_account_id"] or "").lower()),
            ).fetchone():
                return True          # im ausgewerteten Replay ausgeschieden -> sicher nicht der Sieger
        return False
    # Solo, Matchende noch offen: Ein deutlich kürzeres Replay als das schon
    # ausgewertete zeigt nur einen Teil davon -- alle Eliminierungen stehen im längeren.
    # (Nicht bei Duo/Trio: dort liefert jedes Team mit seinem Replay die eigene Platzierung.)
    stored = game["replay_length_ms"]
    if is_reload(game):
        return False      # Reload ohne Matchende: jedes Replay liefert die eigene, exakte Platzierung
    if (solo and stored and not isinstance(length_ms, bool) and isinstance(length_ms, (int, float))
            and 0 < length_ms and length_ms + REPLAY_SHORTER_MARGIN_MS <= stored):
        return True
    return False


def replay_still_needed(conn, round_id, started, uploader_user_id=None, length_ms=None):
    """Lohnt es sich, dieses Replay überhaupt auszuwerten (oder hochzuladen)?
    Nicht, wenn die Runde nicht mehr offen ist oder das Replay ihr nichts Neues
    mehr bringen kann (_replay_adds_nothing). Bei einem Turnier wird jedes offene
    Spiel betrachtet, das zum Matchbeginn schon dran war -- bringt es auch nur
    einem davon noch etwas, wird ausgewertet."""
    row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if row is None:
        return False
    if not row["tournament_id"]:
        if row["status"] == "completed" and late_upload_round(conn, row["id"]):
            return not _replay_adds_nothing(conn, row, uploader_user_id, length_ms)
        return row["status"] == "open" and not _replay_adds_nothing(conn, row, uploader_user_id, length_ms)
    live = [g for g in tournament_games(conn, row["tournament_id"])
            if g["status"] == "open" and game_live_at(g) <= started + REPLAY_START_SLACK]
    if any(not _replay_adds_nothing(conn, g, uploader_user_id, length_ms) for g in live):
        return True
    # Schon beendetes Spiel (z. B. per Code fürs nächste Spiel geschlossen), dem noch
    # Platzierungen fehlen: ein Replay kann es noch vervollständigen.
    return any(g["status"] == "completed" and results_pending(conn, g) and late_upload_round(conn, g["id"])
               and game_live_at(g) <= started + REPLAY_START_SLACK
               for g in tournament_games(conn, row["tournament_id"]))


def _write_replay_job(job):
    try:
        Path(job["path"] + ".job.json").write_text(json.dumps(job), encoding="utf-8")
    except OSError:
        pass


def enqueue_replay(round_id, replay_path, uploader_user_id, manual_upload_id=None, started_at=None, received_at=None,
                   epic_hint=None, session_id=None, fixed_round=False):
    """Reiht ein hochgeladenes Replay zur Auswertung ein (siehe oben). fixed_round: der Admin
    hat das Spiel ausgewählt -- keine automatische Zuordnung innerhalb des Turniers."""
    job = {
        "round_id": round_id, "path": str(replay_path), "uploader": uploader_user_id, "fixed_round": bool(fixed_round),
        "manual_upload_id": manual_upload_id, "epic_hint": epic_hint, "session_id": session_id,
        "received_at": (received_at or datetime.now(timezone.utc)).isoformat(),
        "started_at": started_at.isoformat() if started_at else None,
        "attempts": 0,
    }
    _write_replay_job(job)
    _put_replay_job(job)


def _put_replay_job(job):
    try:
        size = os.path.getsize(job["path"])
    except OSError:
        size = 0
    _replay_jobs.put((-size, next(_replay_job_seq), job))
    _start_replay_workers()


def _start_replay_workers():
    global _replay_workers_started
    with _replay_workers_lock:
        if _replay_workers_started:
            return
        _replay_workers_started = True
        for _ in range(REPLAY_PARSE_WORKERS):
            threading.Thread(target=_replay_worker, daemon=True).start()


def _replay_worker():
    while True:
        _priority, _seq, job = _replay_jobs.get()
        try:
            # Vor dem Start vermerken, dass diese Datei begonnen wurde (siehe REPLAY_MAX_ATTEMPTS).
            job["attempts"] = int(job.get("attempts") or 0) + 1
            _write_replay_job(job)
            process_replay_async(
                job["round_id"], Path(job["path"]), job["uploader"],
                manual_upload_id=job.get("manual_upload_id"),
                received_at=parse_client_time(job.get("received_at")),
                started_at=parse_client_time(job.get("started_at")),
                epic_hint=normalize_epic_hint(job.get("epic_hint")),
                session_id=normalize_session_id(job.get("session_id")),
                fixed_round=bool(job.get("fixed_round")),
            )
        except Exception:
            app.logger.exception("Replay-Auswertung für Runde #%s fehlgeschlagen", job.get("round_id"))
        finally:
            try:
                Path(job["path"] + ".job.json").unlink(missing_ok=True)
            except OSError:
                pass
            _replay_jobs.task_done()


def recover_pending_replays():
    """Nach einem Neustart: Aufträge, die noch nicht ausgewertet waren, wieder
    einreihen. Eine Datei, bei deren Auswertung der Server schon
    REPLAY_MAX_ATTEMPTS-mal abgebrochen ist, wird aufgegeben. Client-Uploads ohne
    Auftrag (Reste eines Abbruchs mitten im Hochladen) werden entfernt."""
    for base in (REPLAYS_DIR, MANUAL_REPLAYS_DIR):
        for sidecar in sorted(base.glob("*/*.job.json")):
            try:
                job = json.loads(sidecar.read_text(encoding="utf-8"))
                if not os.path.exists(job["path"]):
                    sidecar.unlink(missing_ok=True)
                    continue
                if int(job.get("attempts") or 0) >= REPLAY_MAX_ATTEMPTS:
                    app.logger.error("Replay %s: Auswertung %s-mal abgebrochen -- aufgegeben.", job["path"], job["attempts"])
                    sidecar.unlink(missing_ok=True)
                    if job.get("manual_upload_id") is None:
                        _cleanup_replay(job["path"])
                    _set_manual_upload_status(
                        job.get("manual_upload_id"), "parse_failed",
                        "Die Auswertung dieser Datei hat den Server zweimal zum Neustart gebracht (vermutlich zu groß) "
                        "-- sie wurde nicht ausgewertet.")
                    continue
                _put_replay_job(job)
            except (OSError, ValueError, KeyError, TypeError):
                continue
    try:
        for leftover in REPLAYS_DIR.glob("*/*.replay"):
            if not Path(str(leftover) + ".job.json").exists():
                _cleanup_replay(leftover)
    except OSError:
        pass


def process_replay_async(round_id, replay_path, uploader_user_id, manual_upload_id=None, received_at=None, started_at=None,
                         epic_hint=None, session_id=None, fixed_round=False):
    """Wertet EIN hochgeladenes Replay aus (aufgerufen aus der Warteschlange,
    nicht blockierend für den Upload-Request). Jeder Fehler hier bleibt
    folgenlos für den Rest der App — bei Problemen (kein Node installiert,
    Parser stürzt ab, unbekanntes Format) bleibt einfach alles beim
    bisherigen Stand (🖥️ Client-Meldung, 🧮 Herleitung, manuelle
    Admin-Eingabe). manual_upload_id ist gesetzt, wenn diese Replay über den
    Web-Upload (nicht den SP-Client) kam — dann bleibt die Datei für den
    Admin-Bereich liegen (solange sie etwas zur Runde beiträgt und der Platz
    reicht) und Status/Detail-Text stehen in manual_replay_uploads."""
    received_at = received_at or datetime.now(timezone.utc)
    # Billige Vorprüfung ohne Parser: bringt dieses Replay noch etwas? Gerechnet wird
    # hier bewusst nur mit der Uhr des Servers (spätestmöglicher Matchbeginn, also
    # eher zu viele als zu wenige Spiele eines Turniers im Blick) -- der Hinweis des
    # Absenders zählt erst bei der Zuordnung nach dem Auswerten.
    length_ms = replay_header_length_ms(replay_path)
    latest_start, _known = replay_match_start(length_ms, received_at)
    conn = get_db()
    try:
        needed = replay_still_needed(conn, round_id, latest_start, uploader_user_id, length_ms)
        if not needed and manual_upload_id is not None and late_upload_round(conn, round_id):
            needed = True                 # nachträglicher Upload für ein schon gewertetes Turnierspiel
        if fixed_round:
            needed = True                 # Admin hat das Spiel ausgewählt: immer auswerten
        if needed and manual_upload_id is None:
            rr = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
            if overflow_replay_unneeded(conn, rr, session_id, length_ms):
                needed = False
    finally:
        conn.close()
    if not needed:
        _cleanup_replay(replay_path)      # auch bei manuellen Uploads: die Datei bringt nichts Neues
        _set_manual_upload_status(
            manual_upload_id, "nothing_written",
            "Nicht ausgewertet (Datei nicht gespeichert): Dieses Replay kann zu keinem offenen Spiel mehr etwas "
            "beitragen -- das Match ist bereits vollständig ausgewertet oder die Runde ist nicht mehr offen.")
        return
    try:
        result = subprocess.run(
            NICE + [NODE_BIN, str(REPLAY_PARSER_SCRIPT), str(replay_path)],
            capture_output=True, text=True, timeout=180,
        )
    except (subprocess.TimeoutExpired, OSError) as e:
        app.logger.warning("Replay-Parser für Runde #%s nicht ausführbar: %s", round_id, e)
        if manual_upload_id is None:
            _cleanup_replay(replay_path)
        _set_manual_upload_status(manual_upload_id, "parse_failed", f"Replay-Parser nicht ausführbar: {e}")
        return
    lobby_players = None
    if result.returncode == 0:
        lobby_players = read_replay_lobby_players(round_id, replay_path)
    if manual_upload_id is None:
        _cleanup_replay(replay_path)
    if result.returncode != 0:
        detail = (result.stderr or "").strip()[:500]
        if "not completed" in detail:
            detail = "Aufnahme nicht abgeschlossen (Fortnite wurde vor der Rückkehr in die Lobby beendet)."
        app.logger.warning("Replay-Parsing für Runde #%s fehlgeschlagen: %s", round_id, detail)
        _set_manual_upload_status(manual_upload_id, "parse_failed", detail or "Replay konnte nicht ausgewertet werden.")
        return
    try:
        parsed = json.loads(result.stdout)
    except ValueError:
        # Zur Sicherheit: falls doch etwas vor dem JSON auf stdout landet, die letzte
        # Zeile nehmen (der Parser schreibt sein Ergebnis als letzte Ausgabe).
        try:
            parsed = json.loads((result.stdout or "").strip().splitlines()[-1])
        except (ValueError, IndexError):
            parsed = None
    try:
        if parsed is None:
            raise ValueError("kein JSON")
    except ValueError:
        app.logger.warning("Replay-Parser für Runde #%s lieferte kein gültiges JSON.", round_id)
        _set_manual_upload_status(manual_upload_id, "parse_failed", "Replay-Parser lieferte kein gültiges JSON.")
        return
    if session_id and isinstance(parsed, dict):
        parsed["sessionId"] = session_id
    if lobby_players and isinstance(parsed, dict):
        parsed["lobbyPlayers"] = lobby_players

    conn = get_db()
    try:
        status, detail = apply_replay_placements(conn, round_id, uploader_user_id, parsed,
                                                 manual=manual_upload_id is not None,
                                                 received_at=received_at, started_at=started_at,
                                                 epic_hint=epic_hint, fixed_round=fixed_round)
    finally:
        conn.close()
    _set_manual_upload_status(manual_upload_id, status, detail)


REPLAY_PLAYERS_TIMEOUT = 60
# Replays mit niedriger Priorität auslesen: Seitenaufrufe (z. B. alle holen gerade den Code)
# haben immer Vorrang vor der Auswertung im Hintergrund.
NICE = ["nice", "-n", "15"] if shutil.which("nice") else []
# Speichergrenze für den Node-Prozess (MB): lieber bricht das Auslesen ab, als dass
# es dem Server den Arbeitsspeicher nimmt.
REPLAY_PLAYERS_MAX_HEAP_MB = 256
# Klappt das Auslesen nicht (z. B. neue Fortnite-Version), nicht bei jedem weiteren
# Replay wieder bis zu einer Minute verlieren: nach REPLAY_PLAYERS_MAX_FAILS
# Fehlschlägen in Folge ruht es REPLAY_PLAYERS_COOLDOWN lang.
REPLAY_PLAYERS_MAX_FAILS = 3
REPLAY_PLAYERS_COOLDOWN = timedelta(hours=6)
_replay_players_state = {"fails": 0, "paused_until": None}


def _replay_players_failed(round_id, reason):
    st = _replay_players_state
    st["fails"] += 1
    app.logger.warning("Spielerliste aus Replay für Runde #%s nicht lesbar (%s. Fehlschlag in Folge): %s",
                       round_id, st["fails"], reason)
    if st["fails"] >= REPLAY_PLAYERS_MAX_FAILS:
        st["paused_until"] = datetime.now(timezone.utc) + REPLAY_PLAYERS_COOLDOWN
        st["fails"] = 0
        app.logger.warning("Spielerliste aus Replays pausiert bis %s.", st["paused_until"])
    return None


def lobby_list_matches_eliminations(players, eliminations, round_id):
    """Sicherheitsprüfung: Die IDs der Lobby-Liste müssen dieselben sein wie in den
    Eliminierungen des Replays -- sonst (anderes ID-Format, falsch gelesen) würde
    eine Zuordnung Spielern dauerhaft falsche IDs geben. Mindestens die Hälfte der
    echten Spieler-IDs aus den Eliminierungen muss in der Liste stehen."""
    roster = {str(p.get("id") or "").lower() for p in players if isinstance(p, dict)}
    elim_ids = set()
    for e in eliminations or []:
        for key in ("eliminated", "eliminator"):
            v = str(e.get(key) or "").lower()
            if EPIC_ACCOUNT_ID_RE.match(v):
                elim_ids.add(v)
    if not elim_ids:
        return False
    hits = len(elim_ids & roster)
    if hits * 2 < len(elim_ids):
        _replay_players_failed(round_id, f"Lobby-Liste passt nicht zu den Eliminierungen ({hits} von {len(elim_ids)} IDs)")
        return False
    return True


# Spielerliste mit Namen: eigener Leser auf Basis von FortniteReplayReader (C#, gepflegt, liest auch
# Fortnite 44+). Wird beim Deploy aus replay_reader/ gebaut (siehe README); fehlt er, bleibt
# der alte Node-Weg.
REPLAY_READER_BIN = Path(__file__).resolve().parent / "replay_reader" / "out" / "ScrimpassReplayReader"


def read_replay_lobby_players(round_id, replay_path):
    """Spielerliste (Epic-ID + Name) aus dem Replay -- nur, wenn sie gebraucht wird
    (siehe lobby_roster_wanted). Eigener Parser-Lauf; jeder Fehler hier ändert
    nichts an der eigentlichen Auswertung."""
    st = _replay_players_state
    if st["paused_until"] and datetime.now(timezone.utc) < st["paused_until"]:
        return None
    conn = get_db()
    try:
        wanted = lobby_roster_wanted(conn, round_id)
    finally:
        conn.close()
    if not wanted:
        return None
    cmd = ([str(REPLAY_READER_BIN), str(replay_path)] if REPLAY_READER_BIN.exists() else
           [NODE_BIN, f"--max-old-space-size={REPLAY_PLAYERS_MAX_HEAP_MB}", str(REPLAY_PARSER_SCRIPT),
            str(replay_path), "--players"])
    try:
        result = subprocess.run(NICE + cmd, capture_output=True, text=True, timeout=REPLAY_PLAYERS_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError) as e:
        return _replay_players_failed(round_id, e)
    if result.returncode != 0:
        return _replay_players_failed(round_id, (result.stderr or "").strip()[:300])
    try:
        players = json.loads(result.stdout).get("players") or []
    except (ValueError, AttributeError):
        return _replay_players_failed(round_id, "kein gültiges JSON")
    if not players:
        return _replay_players_failed(round_id, "keine Spieler mit Epic-ID und Namen gefunden")
    st["fails"] = 0
    app.logger.info("Replay für Runde #%s: %s Spieler mit Namen in der Lobby-Liste.", round_id, len(players))
    return players


def _other_participants_epic_ids(conn, round_id, uploader_user_id):
    """Menge der Epic-Account-IDs aller Teilnehmer dieser Runde, die NICHT
    zum Team/Account des Uploaders gehören (nur die per Epic verknüpften)."""
    round_row = conn.execute("SELECT team_size FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not round_row:
        return set()
    team_size = round_row["team_size"]
    participants = conn.execute(
        "SELECT user_id, team_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
        (round_id,),
    ).fetchall()
    epic_by_user = dict(
        conn.execute(
            "SELECT epic_connections.user_id, epic_connections.epic_account_id "
            "FROM epic_connections JOIN scrim_participants "
            "ON scrim_participants.user_id = epic_connections.user_id "
            "WHERE scrim_participants.round_id = ? AND scrim_participants.status = 'accepted'",
            (round_id,),
        ).fetchall()
    )
    uploader_group_key = next(
        (
            (p["team_id"] if team_size > 1 and p["team_id"] else p["user_id"])
            for p in participants if p["user_id"] == uploader_user_id
        ),
        uploader_user_id,
    )
    return {
        epic_id
        for p in participants
        if (p["team_id"] if team_size > 1 and p["team_id"] else p["user_id"]) != uploader_group_key
        for epic_id in [(epic_by_user.get(p["user_id"]) or "").lower()]
        if EPIC_ID_RE.match(epic_id)
    }


def _elim_signature(eliminations):
    """{epic_id: (zeit_ms, eliminator)} der jeweils ERSTEN Eliminierung jedes echten
    Spielers -- der Fingerabdruck eines Matches."""
    sig = {}
    for n, e in enumerate(eliminations):
        i = (e.get("eliminated") or "").lower()
        if not EPIC_ID_RE.match(i):
            continue
        t = e.get("timeMs")
        t = t if isinstance(t, (int, float)) else None
        killer = (e.get("eliminator") or "").lower() or None
        if i not in sig or (t is not None and sig[i][0] is not None and t < sig[i][0]):
            sig[i] = (t, killer)
    return sig


def _stored_elim_signature(conn, round_id):
    return _elim_signature([
        {"eliminated": r["eliminated_epic_id"], "eliminator": r["eliminator_epic_id"], "timeMs": r["time_ms"]}
        for r in conn.execute(
            "SELECT eliminated_epic_id, eliminator_epic_id, time_ms FROM round_eliminations WHERE round_id = ? ORDER BY id ASC",
            (round_id,)).fetchall()])


def _same_match(stored, new):
    """Stammen zwei Eliminierungs-Listen aus demselben Match? Gibt die Zahl der
    übereinstimmenden Eliminierungen zurück (>= 1 = dasselbe Match), 0 = anderes
    Match, None = nicht vergleichbar (eine Liste ist leer).

    Zwei Replays desselben Matches zeigen dieselben Ereignisse -- das kürzere nur
    den Anfang. Also muss (fast) jeder Ausgeschiedene der kürzeren Liste auch in
    der längeren stehen, mit demselben Eliminierer, und die Zeiten beider Listen
    liegen in beiden Listen gleich weit auseinander (jedes Replay zählt nur ab
    seinem eigenen Aufnahmebeginn). Ein anderes Match -- auch mit denselben
    Spielern -- erfüllt das praktisch nie."""
    if not stored or not new:
        return None
    common = set(stored) & set(new)
    smaller = min(len(stored), len(new))
    if len(common) < max(1, int(smaller * 0.9)):
        return 0
    same_killer = sum(1 for i in common if stored[i][1] == new[i][1] or stored[i][1] is None or new[i][1] is None)
    if same_killer < len(common) * 0.8:
        return 0
    # Abstände zwischen aufeinanderfolgenden Eliminierungen müssen in beiden Listen
    # gleich sein (unabhängig vom Aufnahmebeginn und von einer langsam auseinander
    # laufenden Uhr); eine vertauschte Reihenfolge fällt dabei ebenfalls auf.
    timed = sorted((stored[i][0], new[i][0]) for i in common if new[i][0] is not None and stored[i][0] is not None)
    pairs = list(zip(timed, timed[1:]))
    if pairs:
        ok = sum(1 for (s1, n1), (s2, n2) in pairs if abs((n2 - n1) - (s2 - s1)) <= 3000)
        if ok < len(pairs) * 0.7:
            return 0
    return len(common)


def route_tournament_replay(conn, round_row, parsed, started=None):
    """Welchem Spiel eines Mehrspiel-Turniers gehört dieses Replay? Alle Spiele
    haben dieselben Teilnehmer, die Runden-ID des Uploads (vom Client anhand
    des Zeitplans geraten, oder die gerade geöffnete Seite) ist deshalb nur
    ein Hinweis. Reihenfolge:
    1. Inhalt: stimmen die Eliminierungen mit dem schon gespeicherten Replay
       eines Spiels überein, gehört es dorthin (zweites Replay desselben Matches).
    2. Sonst ist es ein neues Match: das früheste Spiel ohne Replay, das zum
       Matchbeginn ('started') schon dran war (Schlüssel sichtbar) und noch nicht
       beendet war -- Matches werden nacheinander gespielt, Verspätungen schieben
       also nichts ins falsche Spiel.
    Gibt (round_row, None) oder (None, Grund) zurück."""
    started = started or datetime.now(timezone.utc)
    games = [g for g in tournament_games(conn, round_row["tournament_id"]) if g["status"] != "cancelled"]
    new_sig = _elim_signature(parsed.get("eliminations") or [])
    best = None
    for g in games:
        score = _same_match(_stored_elim_signature(conn, g["id"]), new_sig)
        # bei gleich guter Übereinstimmung das spätere Spiel (Uploads kommen direkt nach dem Match)
        if score and (best is None or score >= best[0]):
            best = (score, g)
    if best:
        return best[1], None
    for g in games:
        # offen -- oder schon beendet (Code fürs nächste Spiel kam), aber noch nachträglich auswertbar
        if g["status"] != "open" and not (g["status"] == "completed" and late_upload_round(conn, g["id"])):
            continue
        if conn.execute("SELECT 1 FROM round_eliminations WHERE round_id = ? LIMIT 1", (g["id"],)).fetchone():
            continue                      # hat schon das Replay eines anderen Matches
        if game_live_at(g) > started + REPLAY_START_SLACK:
            continue                      # war zum Matchbeginn noch nicht dran
        if g["finished_at"] and parse_iso(g["finished_at"]) < started:
            continue                      # war da schon vorbei
        return g, None
    return None, "Dieses Replay passt zu keinem offenen Spiel des Turniers (alle Spiele haben schon ein anderes Replay oder das Spiel war noch nicht dran)."


def results_pending(conn, g):
    """Turnierspiel abgeschlossen, aber die Platzierungen sind noch nicht vollständig
    (kein Replay bis zum Matchende) -- im Leaderboard steht dann ein Hinweis, dass sie
    nachgetragen werden. Der Admin kann ein Spiel trotzdem als endgültig markieren."""
    if g["status"] != "completed":
        return False
    if not g["tournament_id"]:
        return not g["replay_complete"]
    if "results_final_at" in g.keys() and g["results_final_at"]:
        return False
    return replay_state(conn, g) != "complete"


def replay_state(conn, round_row):
    """Für den Admin: 'complete' = ein Replay zeigt das Matchende (Platzierungen und
    Kills stehen fest), 'partial' = nur ein Teil des Matches ist abgedeckt,
    'none' = noch kein Replay ausgewertet."""
    count = conn.execute(
        "SELECT COUNT(*) AS c FROM round_eliminations WHERE round_id = ?", (round_row["id"],)).fetchone()["c"]
    if not count:
        return "none"
    total = round_row["replay_total_players"]
    solo_all_out = (round_row["team_size"] or 1) <= 1 and total and conn.execute(
        "SELECT COUNT(DISTINCT eliminated_epic_id) AS c FROM round_eliminations WHERE round_id = ?",
        (round_row["id"],)).fetchone()["c"] >= total - 1
    return "complete" if round_row["replay_complete"] or solo_all_out else "partial"


def replay_belongs_elsewhere(conn, round_row, parsed):
    """Schutz vor dem falschen Replay (z. B. ein normales Pub-Match): Ein Replay für ein
    Turnierspiel muss erkennbar dasselbe Match bzw. dieselbe Lobby zeigen.
    - Liegt schon eine Spielerliste dieses Spiels vor: mind. die Hälfte der Spieler muss
      übereinstimmen (Epic-IDs).
    - Sonst: genug angemeldete Spieler müssen darin vorkommen (per Epic-ID oder Namen).
    - Ohne Spielerliste: die Eliminierungen müssen sich mit den schon gespeicherten überschneiden.
    Gibt einen Grund zurück, wenn es NICHT passt, sonst None."""
    if not round_row["tournament_id"] or not isinstance(parsed, dict):
        return None
    rid = round_row["id"]
    roster = [p for p in (parsed.get("lobbyPlayers") or []) if isinstance(p, dict)]
    new_ids = {str(p.get("id") or "").lower() for p in roster if EPIC_ID_RE.match(str(p.get("id") or "").lower())}
    if new_ids:
        stored = {(r["epic_id"] or "").lower() for r in conn.execute(
            "SELECT epic_id FROM round_lobby_players WHERE round_id = ? AND source = 'replay'", (rid,))}
        if len(stored) >= 10:
            if len(stored & new_ids) * 2 < min(len(stored), len(new_ids)):
                return ("Dieses Replay zeigt ein anderes Match (die Spieler stimmen nicht mit der Lobby dieses Spiels "
                        "überein) – nicht übernommen.")
            return None
        reg = conn.execute(
            "SELECT ec.epic_account_id, ec.display_name FROM scrim_participants sp "
            "JOIN epic_connections ec ON ec.user_id = sp.user_id WHERE sp.round_id = ? AND sp.status = 'accepted'",
            (rid,)).fetchall()
        reg_ids = {(r["epic_account_id"] or "").lower() for r in reg}
        reg_names = {epic_name_key(r["display_name"]) for r in reg if r["display_name"]}
        hits = sum(1 for p in roster if str(p.get("id") or "").lower() in reg_ids
                   or epic_name_key(p.get("name")) in reg_names)
        need = min(10, max(2, len(reg) // 5))
        if hits < need:
            return (f"In diesem Replay sind nur {hits} angemeldete Spieler – es gehört nicht zu diesem Turnierspiel "
                    f"(normales Match?). Nicht übernommen.")
        return None
    elims = parsed.get("eliminations") or []
    stored_e = {(r["eliminated_epic_id"] or "").lower() for r in conn.execute(
        "SELECT eliminated_epic_id FROM round_eliminations WHERE round_id = ?", (rid,))}
    if len(stored_e) >= 5 and elims:
        new_e = {str(e.get("eliminated") or "").lower() for e in elims if isinstance(e, dict)}
        if not stored_e & new_e:
            return "Dieses Replay zeigt ein anderes Match als die Aufzeichnung dieses Spiels – nicht übernommen."
    return None


def late_upload_round(conn, round_id):
    """Abgeschlossenes Turnierspiel, das noch nachträglich ein Replay annimmt (das Leaderboard
    soll mit jedem besseren Replay besser werden): bis EPIC_NAME_CHECK_DAYS nach dem Spiel, ohne
    ausgezahltes Preisgeld und solange das zugehörige Finale nicht begonnen hat. Sonst None."""
    row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not row or row["status"] != "completed":
        return None
    if not row["tournament_id"]:
        # Gratisrunde: bis LATE_SINGLE_DAYS nach dem Spiel verbessert jedes Replay das Ergebnis
        # automatisch; die Credits werden dabei als Differenz nachgebucht bzw. zurückgeholt.
        return row if parse_iso(row["starts_at"]) >= datetime.now(timezone.utc) - timedelta(days=LATE_SINGLE_DAYS) else None
    if parse_iso(row["starts_at"]) < datetime.now(timezone.utc) - timedelta(days=EPIC_NAME_CHECK_DAYS):
        return None
    if conn.execute("SELECT 1 FROM scrim_participants WHERE round_id = ? AND COALESCE(credits_won, 0) > 0 LIMIT 1",
                    (round_id,)).fetchone():
        return None
    trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (row["tournament_id"],)).fetchone()
    if trow and trow["final_id"] and tournament_started(conn, trow["final_id"]):
        return None
    return row


def open_entry_round(conn, round_id):
    """Die offene Runde, über die eine Client-Meldung oder ein Replay angenommen
    wird. Bei Mehrspiel-Turnieren darf die angegebene Runde schon ausgewertet
    sein (z. B. hat jemand noch die Seite von Spiel 1 offen) -- dann zählt ein
    noch offenes Spiel des Turniers; welches es wirklich ist, entscheidet der
    Server danach selbst."""
    row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if row is None:
        return None
    if row["status"] == "open":
        return row
    if row["tournament_id"]:
        return next((g for g in tournament_games(conn, row["tournament_id"]) if g["status"] == "open"), None)
    return None


def replay_upload_window(conn, round_row):
    """Zeitraum, in dem Replays für eine Runde angenommen werden. Bei einem
    Mehrspiel-Turnier gilt die Spanne aller Spiele -- welchem Spiel ein Replay
    gehört, entscheidet ohnehin der Server (route_tournament_replay)."""
    starts = [parse_iso(round_row["starts_at"])]
    if round_row["tournament_id"]:
        starts = [parse_iso(g["starts_at"]) for g in tournament_games(conn, round_row["tournament_id"])
                  if g["status"] != "cancelled"] or starts
    hi = max(starts) + CLIENT_REPORT_LATEST
    if "held_reason" in round_row.keys() and round_row["held_reason"] == "replay":
        hi = datetime.now(timezone.utc) + timedelta(days=1)     # Admin wartet auf ein Replay
    return min(starts) - CLIENT_MATCH_EARLIEST, hi


def game_live_at(g):
    """Ab wann ein Spiel 'dran' ist: sobald sein Schlüssel für die Spieler
    sichtbar ist, ohne Schlüssel kurz vor der Startzeit."""
    start = parse_iso(g["starts_at"])
    if g["match_code"]:
        reveal = start - MATCH_CODE_REVEAL_BEFORE
        set_at = parse_iso(g["match_code_set_at"]) if g["match_code_set_at"] else reveal
        return max(reveal, set_at)
    return start - CLIENT_MATCH_EARLIEST


def apply_replay_placements(conn, round_id, uploader_user_id, parsed, manual=False, received_at=None, started_at=None,
                            epic_hint=None, fixed_round=False):
    """Trägt die Ergebnisse eines ausgewerteten Replays ein (Einzelheiten siehe
    _apply_replay_placements) -- unter der Schreibsperre, damit das nie mitten
    in eine automatische Abrechnung derselben Runde fällt."""
    with _write_lock:
        row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
        expect = None
        if row is not None and row["held_reason"] == "replay" and row["replay_expect"]:
            try:
                expect = json.loads(row["replay_expect"])
            except ValueError:
                expect = None
        if expect:
            ok, why = replay_matches_expectation(parsed, expect)
            if not ok:
                app.logger.info("Replay-Anfrage Runde #%s: Replay passt nicht (%s)", round_id, why)
                return "no_match_found", f"Das ist nicht das gesuchte Match ({why})."
        result = _apply_replay_placements(conn, round_id, uploader_user_id, parsed, manual, received_at, started_at,
                                          epic_hint, fixed_round=fixed_round)
        if expect:
            # Das richtige Replay ist da: Anfrage beenden -- die Runde wird jetzt normal abgeschlossen und
            # ausgezahlt, die Fenster verschwinden bei allen von selbst.
            conn.execute("UPDATE scrim_rounds SET held_reason = NULL, held_at = NULL WHERE id = ?", (round_id,))
            notify_admins(conn, "announcement", f"✅ Richtiges Replay eingegangen: {round_display_name(row)} (#{round_id})",
                          "Das Replay passt (Spielerzahl und gesuchte Spieler) – die Runde wird jetzt ausgewertet und ausgezahlt.")
            conn.commit()
        return result


def replay_matches_expectation(parsed, expect):
    """(True, None) wenn das Replay das gesuchte Match ist: genau so viele Spieler und alle genannten
    Epic-Konten darin -- sonst (False, Grund)."""
    ids = set()
    for e in (parsed.get("eliminations") or []):
        for k in ("eliminated", "eliminator"):
            if e.get(k):
                ids.add(str(e[k]).lower())
    for lp in (parsed.get("lobbyPlayers") or []):
        if isinstance(lp, dict):
            v = lp.get("epicId") or lp.get("id")
            if v:
                ids.add(str(v).lower())
    want = {str(x).lower() for x in (expect.get("epicIds") or [])}
    missing = want - ids
    if missing:
        return False, "gesuchte Spieler fehlen"
    n = expect.get("players")
    total = parsed.get("totalPlayers")
    count = total if isinstance(total, int) and total > 0 else len(ids)
    if n and count != n:
        return False, f"{count} statt {n} Spieler"
    return True, None


def _apply_replay_placements(conn, round_id, uploader_user_id, parsed, manual=False, received_at=None, started_at=None,
                             epic_hint=None, from_park=False, fixed_round=False):
    """Rekonstruiert Platzierungen aus einer ausgewerteten Replay-Datei für
    alle Teilnehmer dieser Runde mit verknüpftem Epic-Account — nicht nur für
    den Uploader. Schreibt NICHT direkt in `placement` (das bleibt der
    Admin-Bestätigung beim Rundenabschluss vorbehalten), sondern in
    `replay_placement`, genau wie `auto_reported` für Client-Meldungen.

    Gibt (status, detail) zurück — detail ist ein kurzer, für Admins
    lesbarer Text (z.B. für die Detailansicht manuell hochgeladener
    Replays). status ist einer von:
    "applied", "round_not_open", "invalid_data", "no_match_found",
    "better_round_found", "nothing_written"."""
    round_row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    started, start_known = replay_match_start(
        parsed.get("lengthMs"), received_at or datetime.now(timezone.utc), started_at)
    # Mehrheitsabgleich: Kennt der Server die Fortnite-Session dieses Replays, steht
    # damit fest, zu welchem Spiel es gehört -- oder dass es ein Pub-/Privat-Match war.
    by_session = None
    parsed_sid = normalize_session_id(parsed.get("sessionId")) if isinstance(parsed, dict) else None
    if round_row and parsed_sid and not from_park and isinstance(parsed.get("eliminations"), list):
        # Aufheben, egal wie es ausgeht: wird diese Lobby später doch gewertet
        # (Admin bestätigt eine andere Hauptlobby), ist ihr Replay noch da.
        park_replay(conn, round_row, parsed_sid, parsed, uploader_user_id, received_at, started_at, epic_hint)
        conn.commit()
    if round_row:
        by_session, foreign = session_verdict(conn, round_row, parsed_sid)
        if foreign:
            app.logger.warning("Replay für Runde #%s nicht übernommen: %s", round_id, foreign)
            return "no_match_found", foreign
    # Admin oder Streamer (schaut jedes Spiel bis zum Ende zu): Replay zählt immer
    trusted = uploader_user_id in ADMIN_USER_IDS or is_streamer(conn, uploader_user_id)
    if by_session is None and round_row and not trusted and overflow_possible(conn, round_row) \
            and isinstance(parsed.get("eliminations"), list):
        # Offener Qualifier: Ein Replay ohne Lobby-Kennung kann genauso gut aus einer
        # Überlauf-Lobby stammen. Es zählt nur, wenn es dasselbe Match zeigt wie das
        # schon gespeicherte Replay der Hauptlobby (ergänzt dann z. B. Kills).
        new_sig = _elim_signature(parsed.get("eliminations") or [])
        match = next((g for g in tournament_games(conn, round_row["tournament_id"])
                      if g["status"] == "open" and g["replay_session_id"]
                      and _same_match(_stored_elim_signature(conn, g["id"]), new_sig)), None)
        if not match:
            msg = ("Offener Qualifier: Dieses Replay lässt sich keiner Lobby sicher zuordnen (keine Lobby-Kennung) "
                   "-- gewertet wird nur die Hauptlobby. Keine Platzierungen übernommen.")
            app.logger.warning("Replay für Runde #%s: %s", round_id, msg)
            return "no_match_found", msg
        by_session = match
    if by_session is not None:
        if by_session["id"] != round_id:
            app.logger.info("Replay für Runde #%s gehört laut Session zu Runde #%s.", round_id, by_session["id"])
        round_row, round_id = by_session, by_session["id"]
    elif round_row and round_row["tournament_id"] and isinstance(parsed.get("eliminations"), list) \
            and not fixed_round:
        target, reason = route_tournament_replay(conn, round_row, parsed, started)
        if not target and late_upload_round(conn, round_id) and not conn.execute(
                "SELECT 1 FROM round_eliminations WHERE round_id = ? LIMIT 1", (round_id,)).fetchone():
            # Nachträglich auf der Seite eines gewerteten Spiels ohne eigenes Replay hochgeladen
            target, reason = round_row, None
        if not target:
            app.logger.warning("Replay für Turnier-Runde #%s nicht zuordenbar: %s", round_id, reason)
            return "no_match_found", reason
        if target["id"] != round_id:
            app.logger.info("Replay für Runde #%s gehört zu Spiel %s (Runde #%s).", round_id, target["game_no"], target["id"])
        round_row, round_id = target, target["id"]
    late_game = round_row is not None and round_row["status"] == "completed" and bool(late_upload_round(conn, round_id))
    if not round_row or (round_row["status"] != "open" and not late_game):
        return "round_not_open", "Runde nicht gefunden oder bereits abgeschlossen."
    wrong = replay_belongs_elsewhere(conn, round_row, parsed)
    if wrong:
        app.logger.warning("Replay für Runde #%s abgelehnt: %s", round_id, wrong)
        return "no_match_found", wrong
    replay_sid = normalize_session_id(parsed.get("sessionId"))
    if by_session is not None and replay_sid and round_row["replay_session_id"] \
            and round_row["replay_session_id"] != replay_sid:
        # Gespeichert ist das Replay einer anderen Lobby (z. B. Überlauf-Lobby bei mehr als
        # 100 Spielern im Code) -- dieses hier stammt aus der Turnier-Lobby und ersetzt es.
        clear_round_replay(conn, round_id)
        round_row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not round_row["tournament_id"] and start_known and started + REPLAY_START_SLACK < game_live_at(round_row):
        # Ein Match, das begann, bevor die Runde dran war (Schlüssel noch nicht sichtbar),
        # kann nicht die Runde sein -- z. B. ein Aufwärm-Match mit denselben Spielern.
        app.logger.warning("Replay für Runde #%s: Match begann vor der Runde -- nicht übernommen.", round_id)
        return "no_match_found", (
            "Dieses Match begann, bevor die Runde dran war (vermutlich ein Match davor). "
            "Keine Platzierungen übernommen."
        )
    team_size = round_row["team_size"]
    total_players = parsed.get("totalPlayers")
    own_placement = parsed.get("ownPlacement")
    eliminations = parsed.get("eliminations") or []
    # Ab Fortnite 44.00 fehlen eigene Platzierung und Spielerzahl im Replay. Dann zählt die
    # Spielerzahl aus den Eliminierungen (jeder, der ausschied oder eliminierte) -- eine
    # Untergrenze -- und die Rangfolge kommt allein aus der Reihenfolge des Ausscheidens.
    total_estimated = False
    if not isinstance(own_placement, int) or isinstance(own_placement, bool):
        own_placement = None
    if not isinstance(total_players, int) or isinstance(total_players, bool) or total_players < 1:
        seen = {str(e.get("eliminated") or "").lower() for e in eliminations if e.get("eliminated")}
        seen |= {str(e.get("eliminator") or "").lower() for e in eliminations
                 if e.get("eliminator") and str(e.get("eliminator")).lower() != "bot"}
        total_players = len(seen)
        total_estimated = True
    if total_players < 1 or (own_placement is None and not eliminations):
        return "invalid_data", "Replay-Datei enthielt keine auswertbaren Platzierungsdaten."

    # Rang JEDER im Replay eliminierten Entität (auch fremde Spieler/Bots
    # außerhalb unseres Rosters) — nur so bleibt die zeitliche Reihenfolge
    # korrekt, selbst wenn wir später nur einen Teil davon zuordnen können.
    last_elim_time = {}
    for e in eliminations:
        eid = e.get("eliminated")
        t = e.get("timeMs")
        if not eid or not isinstance(t, (int, float)):
            continue
        if eid not in last_elim_time or t > last_elim_time[eid]:
            last_elim_time[eid] = t
    ordered = sorted(last_elim_time.items(), key=lambda kv: kv[1])  # früheste Eliminierung zuerst
    placement_by_identifier = {}
    for k, (eid, _t) in enumerate(ordered):
        placement = total_players - k
        if 1 <= placement <= total_players:
            placement_by_identifier[eid] = placement

    roster_complete = False
    # Lobby-Liste (Epic-ID + Name je Spieler) VOR dem Abgleich übernehmen: Wer nur seinen
    # Epic-Namen eingetragen hat, bekommt so seine ID -- sonst wäre er in diesem Replay
    # unsichtbar (Replays enthalten nur IDs). Nur wenn die Liste zu den Eliminierungen passt
    # und genug Angemeldete darin mit Namen vorkommen (also wirklich diese Lobby).
    if parsed.get("lobbyPlayers") and lobby_list_matches_eliminations(parsed["lobbyPlayers"], eliminations, round_id):
        roster_keys = {epic_name_key(p.get("name") or "") for p in parsed["lobbyPlayers"] if isinstance(p, dict)}
        roster_ids = {str(p.get("id") or "").lower() for p in parsed["lobbyPlayers"] if isinstance(p, dict)}
        reg = conn.execute(
            "SELECT ec.display_name, ec.epic_account_id FROM scrim_participants sp "
            "JOIN epic_connections ec ON ec.user_id = sp.user_id WHERE sp.round_id = ? AND sp.status = 'accepted'",
            (round_id,)).fetchall()
        known = sum(1 for r in reg if (r["display_name"] and epic_name_key(r["display_name"]) in roster_keys)
                    or str(r["epic_account_id"] or "").lower() in roster_ids)
        # Platzierung jedes Spielers (aus dem Spielzustand): stehen alle fest und gibt es einen
        # Sieger, zeigt das Replay das Matchende -- dann ist auch die Spielerzahl genau bekannt.
        places = [p.get("place") for p in parsed["lobbyPlayers"] if isinstance(p, dict)]
        if len(places) >= 2:
            # Die Lobby-Liste kennt jeden Spieler -- genauer als die Schätzung aus den Eliminierungen.
            total_players = max(total_players if not total_estimated else 0, len(places))
            total_estimated = False
        if len(places) >= 2 and all(isinstance(x, int) and not isinstance(x, bool) and x >= 1 for x in places) \
                and 1 in places:
            roster_complete = True
            total_players = max(total_players if not total_estimated else 0, len(places))
            total_estimated = False
        if known >= min(REPLAY_MATCH_MIN_PLAYERS, max(1, len(reg) // 2)):
            try:
                record_lobby_players(conn, round_row, parsed["lobbyPlayers"], "replay")
                adopt_similar_names(conn, round_row)
                conn.commit()
            except Exception:
                app.logger.exception("Lobby-Liste für Runde #%s nicht übernommen", round_id)
                conn.rollback()
        else:
            app.logger.warning("Lobby-Liste für Runde #%s: nur %s Angemeldete darin -- nicht übernommen.", round_id, known)
        # Echter Spielplatz je Spieler (aus dem Spielzustand) geht vor der Reihenfolge der Eliminierungen:
        # Wer das Spiel verlässt, taucht dort nie als "eliminiert" auf -- ohne das rutschen alle hinter ihm
        # um so viele Plätze nach hinten (30.12.2026: Let's Max Runde 1, vier Abgänge = alle 4 Plätze zu tief).
        # Geteilte Zone: zwei Sieger haben beide Platz 1, der Nächste Platz 3.
        for lp in parsed["lobbyPlayers"]:
            if not isinstance(lp, dict):
                continue
            pid = str(lp.get("id") or "").lower()
            pl = lp.get("place")
            if EPIC_ID_RE.match(pid) and isinstance(pl, int) and not isinstance(pl, bool) and 1 <= pl <= max(total_players, len(places)):
                placement_by_identifier[pid] = pl
                last_elim_time.setdefault(pid, 0)

    # Alle Teilnehmer der Runde (nicht nur die mit verknüpftem Epic-Account) —
    # den Uploader kennen wir per Definition schon direkt über seinen eigenen
    # Upload, unabhängig davon, ob er selbst Epic verknüpft hat.
    all_participants = conn.execute(
        "SELECT user_id, team_id, placement FROM scrim_participants "
        "WHERE round_id = ? AND status = 'accepted'",
        (round_id,),
    ).fetchall()
    epic_by_user = dict(
        conn.execute(
            "SELECT epic_connections.user_id, epic_connections.epic_account_id "
            "FROM epic_connections JOIN scrim_participants "
            "ON scrim_participants.user_id = epic_connections.user_id "
            "WHERE scrim_participants.round_id = ? AND scrim_participants.status = 'accepted'",
            (round_id,),
        ).fetchall()
    )

    # Team-Gruppierung: bei Duo/Trio zählt fürs ganze Team entweder die
    # bekannte eigene Platzierung (falls der Uploader dabei ist) oder die
    # späteste bekannte Eliminierung unter den per Epic-Account verknüpften
    # Teammitgliedern — Team-Zugehörigkeit kommt aus unserer eigenen
    # Datenbank, nicht aus der Replay-Datei.
    groups = {}
    for p in all_participants:
        key = p["team_id"] if team_size > 1 and p["team_id"] else p["user_id"]
        groups.setdefault(key, []).append(p)

    # Sicherheits-Check: Der Client erkennt eine Runde nur über das
    # Zeitfenster, nicht darüber, ob wirklich die richtige Lobby (mit dem
    # ausgegebenen Match-Code) gespielt wurde — wer stattdessen ein
    # beliebiges anderes Match im selben Zeitfenster hochlädt, könnte sich
    # sonst eine falsche Platzierung erschleichen (auch die eigene). Zwei
    # Komplizen könnten sich sogar gegenseitig "bestätigen", indem sie
    # zusammen eine ANDERE Runde spielen, für die sie beide ebenfalls
    # angemeldet sind. Deshalb reicht ein einfacher "kommt mind. einer vor"-
    # Check nicht: Wir vergleichen die Übereinstimmung mit ALLEN offenen
    # Runden, für die der Uploader angemeldet ist, und akzeptieren die
    # angegebene Runde nur, wenn sie darunter die beste (oder gleichauf
    # beste) Übereinstimmung hat. Gibt es für die angegebene Runde gar
    # keine anderen per Epic verknüpften Teilnehmer, lässt sich nichts
    # vergleichen — dann bleibt es beim bisherigen Best-Effort.
    other_epic_ids = _other_participants_epic_ids(conn, round_id, uploader_user_id)
    if other_epic_ids:
        # In der Lobby war, wer im Replay ausscheidet ODER jemanden eliminiert
        # (wer zuerst ausscheidet, sieht sonst niemanden außer seinem Gegner).
        elim_ids = {str(i).lower() for i in last_elim_time} | {
            (e.get("eliminator") or "").lower() for e in eliminations if e.get("eliminator")}
        own_overlap = len(other_epic_ids & elim_ids)
        # Ein Replay gehört nur dann zu dieser Runde, wenn genug angemeldete
        # Mitspieler darin vorkommen: mindestens 10, bei kleinen Runden die
        # Hälfte der übrigen Angemeldeten (mind. 1). Schützt vor falschen
        # Replays, z. B. wenn jemand zur selben Zeit eine andere Runde spielt.
        required = min(REPLAY_MATCH_MIN_PLAYERS, max(1, len(other_epic_ids) // 2))
        # Kurze Aufnahme (früh ausgeschieden, sofort raus): darin kommen nur wenige Spieler
        # vor. Sie gehört trotzdem sicher zur Runde, wenn der SP-Client genau diese Lobby
        # gemeldet hat -- oder wenn mindestens die Hälfte der Spieler darin angemeldet ist.
        own_group = {(epic_by_user.get(m["user_id"]) or "").lower()
                     for members in groups.values() if any(m["user_id"] == uploader_user_id for m in members)
                     for m in members}
        real_ids = {i for i in elim_ids if EPIC_ID_RE.match(i)} - own_group
        dense = own_overlap > 0 and own_overlap * 2 >= len(real_ids)
        if 0 < own_overlap < required and (by_session is not None or dense):
            required = own_overlap
        if 0 < own_overlap < required:
            app.logger.warning(
                "Replay für Runde #%s: nur %s angemeldete Mitspieler gefunden (nötig: %s) -- nicht übernommen.",
                round_id, own_overlap, required,
            )
            return "no_match_found", (
                f"Nur {own_overlap} angemeldete Mitspieler dieser Runde tauchen in dieser Replay auf "
                f"(nötig: mindestens {required}) — vermutlich ein anderes Match. Keine Platzierungen übernommen."
            )
        if own_overlap == 0:
            app.logger.warning(
                "Replay für Runde #%s: keiner der anderen bekannten Teilnehmer taucht darin auf "
                "(evtl. falsches Match hochgeladen) -- Platzierungen werden nicht übernommen.",
                round_id,
            )
            return "no_match_found", (
                "Keiner der anderen angemeldeten Teilnehmer dieser Runde taucht in dieser Replay auf — "
                "vermutlich nicht das richtige Match. Keine Platzierungen übernommen."
            )

        # Vom Admin ausgewähltes Spiel (fixed_round): keine Vermutung "passt besser zu Runde X" --
        # z. B. haben die Quali-Tage fast dieselben Angemeldeten.
        candidate_round_ids = [] if fixed_round else [
            r["round_id"] for r in conn.execute(
                "SELECT scrim_participants.round_id FROM scrim_participants "
                "JOIN scrim_rounds ON scrim_rounds.id = scrim_participants.round_id "
                "WHERE scrim_participants.user_id = ? AND scrim_participants.status = 'accepted' "
                "AND scrim_rounds.status = 'open' AND scrim_participants.round_id != ?",
                (uploader_user_id, round_id),
            ).fetchall()
        ]
        for other_round_id in candidate_round_ids:
            other_overlap = len(_other_participants_epic_ids(conn, other_round_id, uploader_user_id) & elim_ids)
            if other_overlap > own_overlap:
                app.logger.warning(
                    "Replay für Runde #%s: Runde #%s passt besser (Übereinstimmung %s vs. %s) "
                    "-- Platzierungen werden nicht übernommen.",
                    round_id, other_round_id, other_overlap, own_overlap,
                )
                return "better_round_found", (
                    f"Runde #{other_round_id} passt besser zu dieser Replay als die angegebene Runde "
                    f"#{round_id} (Übereinstimmung {other_overlap} vs. {own_overlap}) — vermutlich falsche "
                    "Runde ausgewählt. Keine Platzierungen übernommen."
                )

    # Eine Replay-Datei zeichnet den GANZEN Match auf, nicht nur die
    # Perspektive des Uploaders -- deshalb lohnt es sich, die komplette
    # Eliminierungs-Historie zu speichern (für die "Eliminierungen"-Ansicht
    # im Leaderboard), unabhängig davon, für welche Teams sich daraus oben
    # eine Platzierung ableiten ließ. Ersetzt einen evtl. vorher aus einer
    # anderen Replay derselben Runde gespeicherten Stand komplett, statt
    # Duplikate anzuhäufen.
    # Maßgeblich ist das LÄNGSTE Replay: wer früh ausscheidet und die Runde
    # verlässt, hat nur den Anfang aufgezeichnet -- ein später eintreffendes
    # kurzes Replay darf den vollständigeren Stand (und damit Kills) nie
    # überschreiben. Bots/Spieler ohne Epic-ID bekommen eine eigene Kennung,
    # damit Kills auf sie mitzählen; Selbst-Eliminierungen sind kein Kill.
    new_rows = []
    for i, e in enumerate(eliminations):
        eliminated_epic = (e.get("eliminated") or "").lower()
        if not eliminated_epic:
            continue
        if not EPIC_ID_RE.match(eliminated_epic):
            eliminated_epic = f"x-{i}"
        eliminator_epic = (e.get("eliminator") or "").lower()
        if not EPIC_ID_RE.match(eliminator_epic) or eliminator_epic == eliminated_epic:
            eliminator_epic = None
        t = e.get("timeMs")
        new_rows.append((round_id, eliminated_epic, eliminator_epic, t if isinstance(t, (int, float)) else None))
    stored_count = conn.execute(
        "SELECT COUNT(*) AS c FROM round_eliminations WHERE round_id = ?", (round_id,)).fetchone()["c"]
    if stored_count and _same_match(_stored_elim_signature(conn, round_id), _elim_signature(eliminations)) == 0:
        # Für diese Runde ist schon ein Replay ausgewertet, und dieses hier zeigt
        # ein ANDERES Match -- nichts übernehmen (weder Kills noch Platzierungen).
        app.logger.warning("Replay für Runde #%s zeigt ein anderes Match als das bereits ausgewertete.", round_id)
        return "no_match_found", (
            "Diese Replay zeigt ein anderes Match als das für diese Runde bereits ausgewertete Replay. "
            "Keine Platzierungen übernommen."
        )
    distinct_out = len({r[1] for r in new_rows})
    # Zeigt das Replay das Matchende? Ja beim Sieger -- und beim Zweiten, denn mit
    # dessen Eliminierung ist das Match vorbei. Solo zusätzlich: (fast) alle sind raus.
    # Reload: wer ausscheidet, kann zurückkommen -- "fast alle sind raus" beweist dort
    # nichts, nur die eigene Platzierung 1 oder 2 zeigt das Matchende.
    # Platz 2 beweist das Matchende nur, wenn das Team des Hochladenden auch wirklich raus ist --
    # verlässt einer als Zweiter, während sein Mate noch lebt, ist "2" nur ein Zwischenstand.
    up_team = [u for members in groups.values() if any(m["user_id"] == uploader_user_id for m in members)
               for u in (m["user_id"] for m in members)] or [uploader_user_id]
    up_epics = [(epic_by_user.get(u) or "").lower() for u in up_team]
    out_now = {(r[1] or "").lower() for r in new_rows}
    up_team_out = all(e in out_now for e in up_epics if EPIC_ID_RE.match(e))
    if roster_complete and not is_reload(round_row):
        complete = True         # Lobby-Liste mit allen Platzierungen inkl. Sieger
    elif total_estimated:
        # Spielerzahl nur geschätzt: "fast alle raus" beweist hier nichts (wer nie eliminierte
        # und noch lebt, fehlt in der Zählung). Vollständig nur ein Admin-Upload, in dem am
        # Ende höchstens ein Team übrig ist (z. B. das Replay des Hosts, der bis zum Schluss zusah).
        alive_ids = {str(e.get("eliminator") or "").lower() for e in eliminations if e.get("eliminator")}
        alive_ids -= {str(e.get("eliminated") or "").lower() for e in eliminations}
        alive_ids = {i for i in alive_ids if EPIC_ID_RE.match(i)}
        complete = trusted and not is_reload(round_row) and distinct_out >= 10 and len(alive_ids) <= (team_size or 1)
    else:
        complete = own_placement == 1 or (own_placement == 2 and (team_size <= 1 or up_team_out)) or (
            team_size <= 1 and not is_reload(round_row) and distinct_out >= total_players - 1)
    if len(new_rows) >= stored_count:
        conn.execute("DELETE FROM round_eliminations WHERE round_id = ?", (round_id,))
        conn.executemany(
            "INSERT INTO round_eliminations (round_id, eliminated_epic_id, eliminator_epic_id, time_ms) VALUES (?, ?, ?, ?)",
            new_rows,
        )
        length_ms = parsed.get("lengthMs")
        if isinstance(length_ms, bool) or not isinstance(length_ms, (int, float)) or length_ms <= 0:
            length_ms = 0
        conn.execute(
            "UPDATE scrim_rounds SET replay_total_players = ?, replay_complete = MAX(replay_complete, ?), "
            "replay_length_ms = MAX(COALESCE(replay_length_ms, 0), ?), "
            "replay_session_id = COALESCE(?, replay_session_id) WHERE id = ?",
            # Geschätzte Spielerzahl (Fortnite 44+) nur von einem Admin-Upload übernehmen -- aus einem
            # kurzen Spieler-Replay ist sie zu niedrig und würde ein Matchende vortäuschen.
            (None if total_estimated and not trusted else total_players, 1 if complete else 0, int(length_ms),
             replay_sid, round_id))
        if complete and trusted and not round_row["lobby_session_id"] and overflow_possible(conn, round_row):
            # Admin-Replay bis zum Matchende (z. B. vom Host): das IST die Hauptlobby.
            conn.execute("UPDATE scrim_rounds SET lobby_session_id = ? WHERE id = ?", ("admin-replay", round_id))
        if not complete and team_size > 1 and team_replay_complete(conn, round_id):
            # Duo/Trio: Hochlader hat bis zum Matchende zugeschaut -> deckt alle Teams ab.
            conn.execute("UPDATE scrim_rounds SET replay_complete = 1 WHERE id = ?", (round_id,))

    # Alle Epic-IDs, die im Replay vorkommen (ausgeschieden oder als Eliminierer).
    ids_in_replay = {(e.get("eliminated") or "").lower() for e in eliminations if e.get("eliminated")} | {
        (e.get("eliminator") or "").lower() for e in eliminations if e.get("eliminator")}

    applied_count = 0
    for members in groups.values():
        member_user_ids = [m["user_id"] for m in members]
        own = uploader_user_id in member_user_ids and own_placement is not None
        provisional = False
        if own:
            # Die eigene Platzierung zählt nur, wenn das mit ScrimPass verknüpfte
            # Epic-Konto (bei Duo/Trio: das eines Teammitglieds) im Replay
            # vorkommt -- eine eingetippte fremde oder ausgedachte Epic-ID bringt
            # sonst über das eigene Replay eine Platzierung. Ausnahme ohne Beleg:
            # ein Sieger ohne Kill (wird dann vom Admin eingetragen).
            check_ids = [uploader_user_id] if team_size <= 1 else member_user_ids
            in_replay = any((epic_by_user.get(u) or "").lower() in ids_in_replay for u in check_ids)
            own_link = conn.execute(
                "SELECT epic_account_id, verified_at FROM epic_connections WHERE user_id = ?",
                (uploader_user_id,)).fetchone()
            hint_ok = None
            if epic_hint:
                hint_ok = bool(own_link and epic_hint_matches(own_link["epic_account_id"], epic_hint))
            # Belegt ist das Epic-Konto, wenn es im Replay vorkommt, der Client
            # dasselbe Konto aus Fortnites Log meldet, oder (alter Client, z. B.
            # Sieger ohne Kill) die Verknüpfung per Epic-Login/Video bestätigt ist.
            if hint_ok is False or not (in_replay or hint_ok or (own_link and own_link["verified_at"])):
                app.logger.warning(
                    "Replay für Runde #%s: Epic-Konto von %s nicht belegt (im Replay: %s, Log: %s) -- "
                    "eigene Platzierung nicht übernommen.", round_id, uploader_user_id, in_replay, hint_ok)
                flag_epic_mismatch(conn, round_row, uploader_user_id)
                continue
            placement = own_placement
            # Verlässlich ist die eigene Platzierung nur, wenn die Aufnahme bis zum
            # Ausscheiden des ganzen Teams reicht (bzw. bis zum Sieg). Fortnite schreibt
            # beim vorzeitigen Verlassen (Verbindung weg, sofort zurück in die Lobby,
            # während der Teammate noch lebt) einen Zwischenstand -- gemessen am
            # 05.12.2026: Platz 39 bzw. 31, obwohl das Team noch im Spiel war.
            known = [(epic_by_user.get(m["user_id"]) or "").lower() for m in members]
            known = [i for i in known if EPIC_ID_RE.match(i)]
            out_ids = {str(i).lower() for i in last_elim_time}
            provisional = own_placement != 1 and bool(known) and not all(i in out_ids for i in known)
            if provisional:
                app.logger.warning("Replay für Runde #%s von %s endet vor dem Ausscheiden des Teams -- Platz %s nur vorläufig.",
                                   round_id, uploader_user_id, own_placement)
        elif is_reload(round_row):
            # Reload: aus fremden Eliminierungen lässt sich keine Platzierung ablesen
            # (ein Ausscheiden kann ein Respawn gewesen sein). Gewertet werden nur die
            # eigene Platzierung des Uploaders und -- bei vollständigem Replay -- die
            # Rangfolge aus replay_ranking.
            continue
        elif team_size > 1:
            # Bei Duo/Trio lässt sich die Platzierung ANDERER Teams aus einer
            # einzelnen Replay-Datei NICHT zuverlässig herleiten: totalPlayers
            # zählt einzelne Spieler (z.B. 100 bei einer 50-Team-Duo-Lobby),
            # aber die eigene Platzierung (own_placement) ist eine TEAM-Zahl
            # (z.B. 21 von ~50) -- die playerElim-Events enthalten keine
            # Team-Zuordnung für fremde Spieler, es gibt also keine
            # verlässliche Möglichkeit, individuelle Eliminierungs-Ränge auf
            # korrekte Team-Platzierungen umzurechnen. Ein naiver "Rang unter
            # allen Spielern"-Wert (wie im Solo-Zweig unten) wäre schlicht
            # falsch und würde das Leaderboard verfälschen. Andere Teams
            # brauchen daher ihre eigene Client-Meldung oder eine eigene
            # Replay-Datei von einem ihrer Mitglieder.
            continue
        else:
            best_placement = None
            best_time = None
            for m in members:
                epic_id = (epic_by_user.get(m["user_id"]) or "").lower()
                if not EPIC_ID_RE.match(epic_id):
                    continue
                pl = placement_by_identifier.get(epic_id)
                t = last_elim_time.get(epic_id)
                if pl is None or t is None:
                    continue
                if best_time is None or t > best_time:
                    best_time = t
                    best_placement = pl
            if best_placement is None:
                continue
            placement = best_placement

        if not (1 <= placement <= total_players):
            continue
        for m in members:
            # AND replay_placement IS NULL: mehrere Teilnehmer laden
            # unabhängig voneinander Replays für dieselbe Runde hoch (das ist
            # gewollt, erhöht die Zuverlässigkeit) — aber eine bereits
            # gesetzte Platzierung wird dadurch nie nachträglich durch eine
            # andere (z.B. aus einem später versehentlich verarbeiteten,
            # falschen Replay) überschrieben. Wer sie korrigieren will, muss
            # es im Admin-Bereich von Hand tun.
            # Team-Runden: die Replay-Platzierung wird auch neben einer
            # (dort unzuverlässigen) Client-Meldung gespeichert und hat dann
            # Vorrang (siehe resolve_round_placements).
            # Solo: die EIGENE Platzierung aus dem eigenen Replay wird immer
            # festgehalten, auch wenn der Client schon gemeldet hat -- sie ist der
            # Beleg des Servers für einen Überlebenden (z. B. einen Sieger ohne
            # einzigen Kill, den sonst nichts im Replay als "war dabei" ausweist).
            # Duo/Trio, eigenes Replay: zwei Teammitglieder können verschiedene Team-
            # Platzierungen melden, wenn eines das Match vorzeitig verlassen hat
            # (Absturz, rausgeflogen, zurück in die Lobby) -- dessen Aufnahme kann nur
            # eine gleiche oder schlechtere Platzierung zeigen. Deshalb gilt dort die
            # bessere; das Replay gehört nachweislich zu diesem Match (siehe oben).
            better = team_size > 1 and own
            if provisional:
                # Zwischenstand: nur eintragen, wo noch nichts steht (oder ein schlechterer Zwischenstand).
                cur = conn.execute(
                    "UPDATE scrim_participants SET replay_placement = ?, replay_provisional = 1 "
                    "WHERE round_id = ? AND user_id = ? AND (replay_placement IS NULL OR "
                    "(replay_provisional = 1 AND replay_placement > ?))",
                    (placement, round_id, m["user_id"], placement))
            else:
                # Ein verlässliches Ergebnis ersetzt immer einen Zwischenstand.
                cur = conn.execute(
                    "UPDATE scrim_participants SET replay_placement = ?, replay_provisional = 0 "
                    "WHERE round_id = ? AND user_id = ? AND (replay_provisional = 1 OR "
                    + ("replay_placement IS NULL OR replay_placement > ?)" if better else "replay_placement IS NULL)")
                    + ("" if team_size > 1 or own else " AND placement IS NULL"),
                    (placement, round_id, m["user_id"], *((placement,) if better else ())),
                )
            applied_count += cur.rowcount
    _mark_round_finished_if_winner_known(conn, round_id)
    conn.commit()
    if late_game:
        # Schon gewertetes Turnierspiel: mit dem neuen Replay neu werten, Finalplätze nachziehen.
        adopt_similar_names(conn, conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone())
        fresh = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
        _finalize_round_automatically(conn, dict(fresh, status="open"))
        trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (fresh["tournament_id"],)).fetchone() \
            if fresh["tournament_id"] else None
        if trow and trow["format"] == "qualifier":
            process_qualifier(conn, trow)
        _live_lb_cache.pop(round_id, None)
        conn.commit()
        return "applied", "Nachträglich ausgewertet – Leaderboard und Finalplätze wurden neu berechnet."

    if applied_count:
        return "applied", f"Platzierungen für {applied_count} Teilnehmer übernommen."
    return "nothing_written", (
        "Replay ausgewertet, aber keine neuen Platzierungen übernommen "
        "(waren evtl. schon vorher gesetzt)."
    )


_client_exe_digest_cache = {}


def client_exe_digest():
    """SHA-256 und Größe der bereitgestellten .exe (für das Auto-Update: der
    Client prüft damit die heruntergeladene Datei). Zwischengespeichert, bis
    sich die Datei ändert."""
    try:
        st = CLIENT_EXE_PATH.stat()
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size)
    if _client_exe_digest_cache.get("key") != key:
        h = hashlib.sha256()
        with open(CLIENT_EXE_PATH, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        _client_exe_digest_cache.update(key=key, sha256=h.hexdigest(), size=st.st_size)
    return {"sha256": _client_exe_digest_cache["sha256"], "size": _client_exe_digest_cache["size"]}


@app.route("/api/client/info")
def api_client_info():
    digest = client_exe_digest()
    return jsonify({
        "available": CLIENT_EXE_PATH.exists(), "latestVersion": client_latest_version(),
        # Für das Auto-Update (ab Client 1.0.4): Prüfsumme der Datei und wo ein
        # schon verknüpfter Client sie mit seinem Token laden kann.
        "sha256": digest["sha256"] if digest else None, "size": digest["size"] if digest else None,
        "updateUrl": "/api/client/update/download" if digest else None,
    })


@app.route("/api/client/update/download")
@limiter.limit("6 per hour")
@client_required
def api_client_update_download():
    """Neue Client-Version für einen schon verknüpften Client (Auto-Update).
    Kein Pairing-Code nötig -- der Client authentifiziert sich mit seinem Token
    und behält seinen Dateinamen und seine Verknüpfung."""
    if not CLIENT_EXE_PATH.exists():
        return jsonify({"error": "Keine Client-Datei bereitgestellt."}), 404
    return send_file(CLIENT_EXE_PATH, mimetype="application/vnd.microsoft.portable-executable",
                     as_attachment=True, download_name="ScrimPassClient.exe", max_age=0)


@app.route("/client/download")
def client_download():
    """Liefert die fertig gebaute Windows-.exe — aber personalisiert: im
    Dateinamen stecken ein einmaliger Verbindungs-Code für das eingeloggte
    Konto und die Adresse dieses Servers. Beim ersten Start liest der Client
    beides aus seinem eigenen Dateinamen und verbindet sich damit still im
    Hintergrund (kein Fenster, keine Code-Eingabe)."""
    user_id = session.get("user_id")
    if not user_id:
        return redirect("/login")
    if not CLIENT_EXE_PATH.exists():
        return (
            "Die Client-Datei ist noch nicht bereitgestellt (client/dist/ScrimPassClient.exe fehlt, "
            "siehe client/README.md).",
            404,
        )

    conn = get_db()
    row = conn.execute("SELECT banned FROM users WHERE id = ?", (user_id,)).fetchone()
    if row and row["banned"]:
        conn.close()
        return redirect("/gesperrt")
    conn.execute("DELETE FROM client_pair_codes WHERE expires_at <= ? OR used = 1", (now_iso(),))
    code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(16))
    expires_at = (datetime.now(timezone.utc) + CLIENT_DOWNLOAD_CODE_TTL).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        "INSERT INTO client_pair_codes (code, user_id, expires_at) VALUES (?, ?, ?)",
        (code, user_id, expires_at),
    )
    conn.commit()
    conn.close()

    base_url = PUBLIC_BASE_URL or request.host_url.rstrip("/")
    host_b32 = base64.b32encode(base_url.encode()).decode().rstrip("=")
    return send_file(
        CLIENT_EXE_PATH,
        mimetype="application/octet-stream",
        as_attachment=True,
        download_name=f"ScrimPassClient_{code}_{host_b32}.exe",
    )


@app.route("/api/shop")
@login_required
def api_shop():
    return jsonify({"items": [{"name": name, "cost": cost} for name, cost in SHOP_ITEMS.items()]})


@app.route("/api/shop/redeem", methods=["POST"])
@login_required
def api_shop_redeem():
    """Kauft einen Shop-Artikel (z.B. einen Snipe) -- beide Kredit-Arten sind
    dafür gültig, da es kein Echtgeld ist. Gratis-Kredite werden zuerst
    verbraucht, damit die wertvolleren auszahlungsfähigen Kredite möglichst
    lange erhalten bleiben."""
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    item = data.get("item")
    cost = SHOP_ITEMS.get(item)
    if cost is None:
        return jsonify({"error": "Unbekannter Artikel."}), 400

    conn = get_db()
    if not spend_tokens(conn, user_id, cost, "shop_redeem", item):
        conn.close()
        return jsonify({"error": f"Nicht genug Tokens für {item}."}), 400
    if item == "Snipe":
        add_snipes(conn, user_id, 1)
    conn.commit()
    credits = get_credits(conn, user_id)
    free_credits = get_free_credits(conn, user_id)
    snipes = get_snipes(conn, user_id)
    guthaben_cents = get_guthaben_cents(conn, user_id)
    conn.close()
    return jsonify({
        "ok": True, "credits": credits, "freeCredits": free_credits,
        "snipes": snipes, "guthabenCents": guthaben_cents,
    })


def get_or_create_ref_code(conn, user_id):
    row = conn.execute("SELECT ref_code FROM users WHERE id = ?", (user_id,)).fetchone()
    if row and row["ref_code"]:
        return row["ref_code"]
    for _ in range(10):
        code = secrets.token_urlsafe(6).replace("-", "x").replace("_", "y")[:8]
        try:
            conn.execute("UPDATE users SET ref_code = ? WHERE id = ?", (code, user_id))
            conn.commit()
            return code
        except sqlite3.IntegrityError:
            continue
    raise RuntimeError("Konnte keinen Referral-Code erzeugen.")


# Namen, die als Seitenadresse vergeben sind oder es werden könnten -- solche
# Benutzernamen wären als Empfehlungslink scrimpass.com/<name> nicht erreichbar.
_EXTRA_RESERVED_NAMES = {
    "r", "api", "auth", "static", "media", "fonts", "www", "scrimpass", "support", "help", "hilfe",
    "shop", "dropmaps", "profil", "profile", "settings", "einstellungen", "rounds", "runden", "team", "teams",
}


def reserved_username(name):
    first_segments = {
        rule.rule.strip("/").split("/")[0].lower()
        for rule in app.url_map.iter_rules() if "<" not in rule.rule.strip("/").split("/")[0]
    }
    n = (name or "").lower()
    return n in first_segments or n in _EXTRA_RESERVED_NAMES or n.split(".")[0] in first_segments


def public_share_base():
    """Basis für Teil-Links: www.<domain> wie man es von anderen Seiten kennt
    (www leitet auf die Hauptdomain weiter). Lokal/IP bleibt unverändert."""
    base = (PUBLIC_BASE_URL or request.url_root).rstrip("/")
    parsed = urllib.parse.urlparse(base)
    host = parsed.hostname or ""
    if host and "." in host and not host.replace(".", "").isdigit() and not host.startswith("www.") \
            and host not in ("localhost", "127.0.0.1"):
        return f"{parsed.scheme}://www.{host}" + (f":{parsed.port}" if parsed.port else "")
    return base


def referral_link(conn, user_id):
    """Persönlicher Empfehlungslink: www.scrimpass.com/<Benutzername>. Fällt auf
    /r/<code> zurück, wenn der Name als Adresse nicht taugt. Der alte
    /r/<code>-Link bleibt ebenfalls gültig."""
    code = get_or_create_ref_code(conn, user_id)
    row = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
    username = row["username"] if row else None
    base = public_share_base()
    if username and USERNAME_RE.match(username) and not reserved_username(username):
        return f"{base}/{username}"
    return f"{base}/r/{code}"


def referral_counts(conn, user_id):
    """(wartend, qualifiziert): qualifiziert = geworbener Nutzer hat ein Epic-Konto
    verknüpft; dasselbe Epic-Konto zählt nur einmal."""
    rows = conn.execute(
        """
        SELECT users.id AS uid, epic_connections.epic_account_id AS epic
        FROM users LEFT JOIN epic_connections ON epic_connections.user_id = users.id
        WHERE users.referred_by = ? AND users.id != ?
        """,
        (user_id, user_id),
    ).fetchall()
    qualified_epics = {r["epic"].lower() for r in rows if r["epic"]}
    pending = sum(1 for r in rows if not r["epic"])
    return pending, len(qualified_epics)


def grant_referral_rewards(conn, user_id, qualified):
    """Schreibt jede erreichte Stufe genau einmal gut (PRIMARY KEY verhindert Doppelungen)."""
    for m in REFERRAL_MILESTONES:
        if qualified < m["target"]:
            continue
        cur = conn.execute(
            "INSERT OR IGNORE INTO referral_rewards (user_id, milestone) VALUES (?, ?)",
            (user_id, m["target"]),
        )
        if cur.rowcount == 0:
            continue
        if m["kind"] == "snipes":
            add_snipes(conn, user_id, m["amount"])
        else:
            add_free_credits(conn, user_id, m["amount"], "referral_reward", f"{m['target']} Freunde")
        create_notification(
            conn, user_id, "referral", "Empfehlungs-Belohnung",
            f"{m['target']} Freunde geworben – du erhältst {m['label']}.",
        )
    conn.commit()


def attach_referral_if_new(conn, user_id, is_new_user):
    """Ordnet ein soeben erstmals angelegtes Konto dem werbenden Nutzer zu (Cookie
    aus /r/<code>). Bestehende Konten werden nie nachträglich zugeordnet."""
    ref_code = request.cookies.get(REFERRAL_COOKIE)
    if not (is_new_user and ref_code):
        return
    referrer = conn.execute("SELECT id FROM users WHERE ref_code = ?", (ref_code,)).fetchone()
    if referrer and referrer["id"] != user_id:
        conn.execute("UPDATE users SET referred_by = ? WHERE id = ?", (referrer["id"], user_id))
        maybe_grant_welcome(conn, referrer["id"])


def _referral_response(code):
    """Merkt sich den Code 30 Tage im Cookie und leitet zur Anmeldung. Wer schon
    eingeloggt ist, landet auf der Startseite mit einem Hinweis (Empfehlungen
    gelten nur für neue Konten). Zugeordnet wird erst beim allerersten Login."""
    if session.get("user_id"):
        return redirect("/?ref=logged_in")
    response = redirect("/login?invite=1" if code else "/login")
    if code:
        response.set_cookie(
            REFERRAL_COOKIE, code, max_age=30 * 24 * 3600, httponly=True, samesite="Lax",
            secure=app.config["SESSION_COOKIE_SECURE"],
        )
    return response


@app.route("/r/<code>")
def referral_landing(code):
    """Alter Kurzlink /r/<code> -- bleibt gültig, damit geteilte Links nicht brechen."""
    conn = get_db()
    exists = conn.execute("SELECT 1 FROM users WHERE ref_code = ?", (code,)).fetchone()
    conn.close()
    return _referral_response(code if exists else None)


@app.route("/einladung/<token>")
def round_invite_landing(token):
    """Einladungslink für reservierte Turnierplätze: merkt sich die Einladung in
    der Session (überlebt den Login) und öffnet die Runde."""
    conn = get_db()
    row = conn.execute(
        "SELECT id, invite_token FROM scrim_rounds WHERE invite_token = ? AND reserved_slots > 0", (token,)
    ).fetchone()
    conn.close()
    if not row:
        return redirect("/?invite=invalid")
    user_id = session.get("user_id")
    if user_id:
        conn = get_db()
        already = conn.execute(
            "SELECT 1 FROM scrim_participants WHERE round_id = ? AND user_id = ?", (row["id"], user_id)
        ).fetchone()
        conn.close()
        if already:
            # schon angemeldet (öffentlich oder per Einladung): nichts ändern, kein zweiter Platz
            return redirect(f"/?round={row['id']}&invite=already")
    invites = dict(session.get("round_invites") or {})
    invites[str(row["id"])] = row["invite_token"]
    session["round_invites"] = invites
    return redirect(f"/?round={row['id']}&invite=1")


@app.route("/<name>")
def referral_by_username(name):
    """Empfehlungslink scrimpass.com/<Benutzername>. Feste Seiten (login, agb ...)
    haben Vorrang, weil Flask statische Routen vor Platzhaltern prüft."""
    if not USERNAME_RE.match(name or "") or reserved_username(name):
        abort(404)
    conn = get_db()
    row = conn.execute("SELECT id FROM users WHERE username = ? COLLATE NOCASE", (name,)).fetchone()
    code = get_or_create_ref_code(conn, row["id"]) if row else None
    conn.close()
    if not code:
        abort(404)
    return _referral_response(code)


@app.route("/api/welcome")
@login_required
def api_welcome():
    """Stand des Willkommensangebots fürs Pop-up und die Empfehlungsseite."""
    user_id = session["user_id"]
    conn = get_db()
    if maybe_grant_welcome(conn, user_id):
        conn.commit()
    maybe_unlock_welcome(conn, user_id)
    conn.commit()
    row = conn.execute(
        "SELECT welcome_credits, welcome_frozen, welcome_granted_at, welcome_unlocked_at, welcome_seen_at "
        "FROM users WHERE id = ?", (user_id,),
    ).fetchone()
    # Einmalig ein Glocken-Eintrag, über den sich das Angebot wieder öffnen lässt.
    if not row["welcome_granted_at"] and not conn.execute(
        "SELECT 1 FROM notifications WHERE user_id = ? AND type = 'welcome_offer'", (user_id,)
    ).fetchone():
        create_notification(
            conn, user_id, "welcome_offer", "Willkommensangebot",
            f"{WELCOME_FRIENDS_NEEDED} Freunde einladen = {WELCOME_BONUS} Gratis-Tokens. Hier tippen zum Öffnen.",
        )
        conn.commit()
    link = referral_link(conn, user_id)
    result = {
        "bonus": WELCOME_BONUS,
        "friendsNeeded": WELCOME_FRIENDS_NEEDED,
        "friends": min(welcome_friend_count(conn, user_id), WELCOME_FRIENDS_NEEDED),
        "epicLinked": has_epic_linked(conn, user_id),
        "granted": bool(row["welcome_granted_at"]),
        "unlocked": bool(row["welcome_unlocked_at"]),
        "seen": bool(row["welcome_seen_at"]),
        "welcomeCredits": row["welcome_credits"],
        "frozen": row["welcome_frozen"],
        "planRounds": min(count_welcome_plan_rounds(conn, user_id), WELCOME_PLAN_ROUNDS_NEEDED),
        "planRoundsNeeded": WELCOME_PLAN_ROUNDS_NEEDED,
        "refLink": link,
    }
    conn.close()
    return jsonify(result)


@app.route("/api/welcome/seen", methods=["POST"])
@login_required
def api_welcome_seen():
    conn = get_db()
    conn.execute(
        "UPDATE users SET welcome_seen_at = COALESCE(welcome_seen_at, ?) WHERE id = ?", (now_iso(), session["user_id"])
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/referrals")
@login_required
def api_referrals():
    user_id = session["user_id"]
    conn = get_db()
    code = get_or_create_ref_code(conn, user_id)
    pending, qualified = referral_counts(conn, user_id)
    grant_referral_rewards(conn, user_id, qualified)
    link = referral_link(conn, user_id)
    claimed = {r["milestone"] for r in conn.execute(
        "SELECT milestone FROM referral_rewards WHERE user_id = ?", (user_id,)).fetchall()}
    conn.close()
    return jsonify({
        "link": link, "pending": pending, "qualified": qualified,
        "milestones": [
            {"target": m["target"], "reward": m["label"], "kind": m["kind"], "reached": m["target"] in claimed}
            for m in REFERRAL_MILESTONES
        ],
    })


def dropmap_full_file(dropmap_id):
    for ext in DROPMAP_FULL_EXTENSIONS:
        candidate = DROPMAP_FULL_DIR / f"{dropmap_id}{ext}"
        if candidate.is_file():
            return candidate
    return None


def owned_dropmap_ids(conn, user_id):
    """Alle freigeschalteten Dropmaps: mit aktivem Masterclass-Plan automatisch
    alle (für die Laufzeit des Plans), sonst die einzeln gekauften (dauerhaft)
    plus die mit Snipes befristet freigeschalteten, solange sie laufen."""
    if not user_id:
        return set(), False
    if get_active_plan(conn, user_id):
        return set(DROPMAPS_BY_ID), True
    rows = conn.execute("SELECT dropmap_id FROM user_dropmaps WHERE user_id = ?", (user_id,)).fetchall()
    return {r["dropmap_id"] for r in rows} | set(active_dropmap_rentals(conn, user_id)), False


def active_dropmap_rentals(conn, user_id):
    """{dropmap_id: expires_at} der noch laufenden Snipe-Freischaltungen."""
    if not user_id:
        return {}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    rows = conn.execute(
        "SELECT dropmap_id, expires_at FROM dropmap_rentals WHERE user_id = ? AND expires_at > ?", (user_id, now)
    ).fetchall()
    return {r["dropmap_id"]: r["expires_at"] for r in rows}


def dropmap_balances_payload(conn, user_id):
    return {
        "credits": get_credits(conn, user_id), "freeCredits": get_free_credits(conn, user_id),
        "snipes": get_snipes(conn, user_id), "guthabenCents": get_guthaben_cents(conn, user_id),
    }


@app.route("/favicon.svg")
def favicon_svg():
    return send_from_directory(STATIC_DIR, "favicon.svg", mimetype="image/svg+xml")


@app.route("/favicon.ico")
def favicon_ico():
    return redirect("/favicon.svg", code=301)


@app.route("/robots.txt")
def robots_txt():
    base = PUBLIC_BASE_URL or request.url_root.rstrip("/")
    body = (
        "User-agent: *\n"
        "Disallow: /api/\nDisallow: /auth/\nDisallow: /admin\nDisallow: /gesperrt\nDisallow: /r/\n"
        f"Sitemap: {base}/sitemap.xml\n"
    )
    return app.response_class(body, mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap_xml():
    base = PUBLIC_BASE_URL or request.url_root.rstrip("/")
    paths = ["/", "/anleitung", "/agb", "/datenschutz", "/impressum", "/widerruf"]
    urls = "".join(f"<url><loc>{base}{p}</loc></url>" for p in paths)
    body = f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'
    return app.response_class(body, mimetype="application/xml")


# Inline-Skripte/-Styles sind im Frontend durchgängig im Einsatz, daher 'unsafe-inline';
# alles andere ist auf die eigene Herkunft beschränkt (Bilder zusätzlich https: für
# Discord-/Google-Profilbilder, blob: für die Dropmap-Ansicht).
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https:; media-src 'self' blob:; font-src 'self'; connect-src 'self'; "
    "frame-ancestors 'self'; base-uri 'self'; object-src 'none'"
)


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
    response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
    if app.config["SESSION_COOKIE_SECURE"]:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    if request.path.startswith(("/admin", "/gesperrt", "/api/", "/auth/", "/r/")):
        response.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
    return response


@app.route("/fonts/<path:filename>")
def self_hosted_font(filename):
    """Schriften liegen lokal statt bei Google (DSGVO: keine IP-Übermittlung
    beim Laden der Seite). Langes Caching, die Dateien ändern sich nie."""
    response = send_from_directory(STATIC_DIR / "fonts", filename)
    response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return response


@app.route("/media/dropmaps/<path:filename>")
def dropmap_preview_image(filename):
    return send_from_directory(STATIC_DIR / "media" / "dropmaps", filename)


# Neue Fortnite-Season: Dropmaps werden überarbeitet -- solange kann niemand
# welche freischalten (die Seite zeigt einen Hinweis). Wieder freigeben: Standard
# hier auf "0" setzen oder auf Render die Umgebungsvariable DROPMAPS_PAUSED=0.
DROPMAPS_PAUSED = os.environ.get("DROPMAPS_PAUSED", "1") != "0"
DROPMAPS_PAUSED_MSG = "Wegen der neuen Season werden gerade neue Dropmaps erstellt – sie sind bald wieder verfügbar."


@app.before_request
def _dropmaps_paused_guard():
    if DROPMAPS_PAUSED and request.method == "POST" and request.path.startswith("/api/dropmaps/"):
        return jsonify({"error": DROPMAPS_PAUSED_MSG, "code": "dropmaps_paused"}), 503


@app.route("/api/dropmaps")
@optional_login
def api_dropmaps():
    user_id = session.get("user_id")
    conn = get_db()
    owned, via_plan = owned_dropmap_ids(conn, user_id)
    permanent = set() if via_plan else {
        r["dropmap_id"] for r in conn.execute(
            "SELECT dropmap_id FROM user_dropmaps WHERE user_id = ?", (user_id,)
        ).fetchall()
    } if user_id else set()
    rentals = {} if via_plan else active_dropmap_rentals(conn, user_id)
    conn.close()
    return jsonify({
        "cost": DROPMAP_COST, "randomCost": RANDOM_DROPMAP_COST, "viaPlan": via_plan, "paused": DROPMAPS_PAUSED,
        "snipeCost": DROPMAP_SNIPE_COST, "snipeHours": DROPMAP_SNIPE_HOURS,
        "dropmaps": [
            {
                "id": d["id"], "name": d["name"], "neu": bool(d.get("neu")),
                "previewUrl": f"/media/dropmaps/{d['preview']}",
                "owned": d["id"] in owned, "hasFullMap": dropmap_full_file(d["id"]) is not None,
                # Nur befristet (Snipes) freigeschaltet -> Ablaufzeit, sonst None.
                "rentedUntil": rentals.get(d["id"]) if d["id"] not in permanent else None,
            }
            for d in DROPMAPS
        ],
    })


@app.route("/api/dropmaps/<dropmap_id>/unlock", methods=["POST"])
@login_required
def api_dropmaps_unlock(dropmap_id):
    user_id = session["user_id"]
    dropmap = DROPMAPS_BY_ID.get(dropmap_id)
    if not dropmap:
        return jsonify({"error": "Unbekannte Dropmap."}), 404
    conn = get_db()
    owned, _ = owned_dropmap_ids(conn, user_id)
    # Nur befristet (Snipes) freigeschaltet? Dann darf man sie dauerhaft kaufen.
    if dropmap_id in owned and dropmap_id not in active_dropmap_rentals(conn, user_id):
        conn.close()
        return jsonify({"error": "Diese Dropmap hast du bereits freigeschaltet."}), 400
    if not spend_tokens(conn, user_id, DROPMAP_COST, "dropmap_unlock", dropmap["name"]):
        conn.close()
        return jsonify({"error": f"Nicht genug Tokens für {dropmap['name']}."}), 400
    conn.execute("INSERT INTO user_dropmaps (user_id, dropmap_id) VALUES (?, ?)", (user_id, dropmap_id))
    conn.commit()
    payload = dropmap_balances_payload(conn, user_id)
    conn.close()
    return jsonify({"ok": True, "name": dropmap["name"], **payload})


@app.route("/api/dropmaps/<dropmap_id>/rent", methods=["POST"])
@login_required
def api_dropmaps_rent(dropmap_id):
    """Früher: Dropmap für Snipes befristet freischalten. Snipes gibt es nicht mehr -- Dropmaps nur noch mit Tokens."""
    return jsonify({"error": "Dropmaps gibt es jetzt nur noch für Tokens.", "code": "no_snipes"}), 410
    user_id = session["user_id"]
    dropmap = DROPMAPS_BY_ID.get(dropmap_id)
    if not dropmap:
        return jsonify({"error": "Unbekannte Dropmap."}), 404
    conn = get_db()
    owned, _ = owned_dropmap_ids(conn, user_id)
    if dropmap_id in owned:
        conn.close()
        return jsonify({"error": "Diese Dropmap hast du bereits freigeschaltet."}), 400
    cur = conn.execute(
        "UPDATE users SET snipes = snipes - ? WHERE id = ? AND snipes >= ?",
        (DROPMAP_SNIPE_COST, user_id, DROPMAP_SNIPE_COST),
    )
    if cur.rowcount == 0:
        conn.close()
        return jsonify({"error": "Nicht genug Snipes.", "code": "not_enough_snipes"}), 400
    expires = (datetime.now(timezone.utc) + timedelta(hours=DROPMAP_SNIPE_HOURS)).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        "INSERT INTO dropmap_rentals (user_id, dropmap_id, expires_at) VALUES (?, ?, ?) "
        "ON CONFLICT(user_id, dropmap_id) DO UPDATE SET expires_at = excluded.expires_at",
        (user_id, dropmap_id, expires),
    )
    conn.commit()
    payload = dropmap_balances_payload(conn, user_id)
    conn.close()
    return jsonify({"ok": True, "name": dropmap["name"], "expiresAt": expires, **payload})


@app.route("/api/dropmaps/random", methods=["POST"])
@login_required
def api_dropmaps_random():
    user_id = session["user_id"]
    conn = get_db()
    owned, via_plan = owned_dropmap_ids(conn, user_id)
    if via_plan:
        conn.close()
        return jsonify({"error": "Mit deinem Plan hast du bereits Zugriff auf alle Dropmaps."}), 400
    remaining = [d for d in DROPMAPS if d["id"] not in owned]
    if not remaining:
        conn.close()
        return jsonify({"error": "Du hast bereits alle Dropmaps freigeschaltet."}), 400
    if not spend_tokens(conn, user_id, RANDOM_DROPMAP_COST, "dropmap_random", None):
        conn.close()
        return jsonify({"error": "Nicht genug Tokens für Zufällige Dropmap."}), 400
    pick = secrets.choice(remaining)
    conn.execute("INSERT INTO user_dropmaps (user_id, dropmap_id) VALUES (?, ?)", (user_id, pick["id"]))
    conn.commit()
    payload = dropmap_balances_payload(conn, user_id)
    conn.close()
    return jsonify({"ok": True, "dropmapId": pick["id"], "name": pick["name"], **payload})


@app.route("/api/dropmaps/<dropmap_id>/map")
@login_required
def api_dropmaps_full_map(dropmap_id):
    """Vollständige Map -- nur für Besitzer (Einzelkauf oder aktiver Plan)."""
    if dropmap_id not in DROPMAPS_BY_ID:
        return jsonify({"error": "Unbekannte Dropmap."}), 404
    conn = get_db()
    owned, _ = owned_dropmap_ids(conn, session["user_id"])
    conn.close()
    if dropmap_id not in owned:
        return jsonify({"error": "Diese Dropmap ist noch nicht freigeschaltet."}), 403
    full = dropmap_full_file(dropmap_id)
    if not full:
        return jsonify({"error": "Die vollständige Map wird in Kürze bereitgestellt."}), 404
    response = send_from_directory(DROPMAP_FULL_DIR, full.name)
    response.headers["Cache-Control"] = "private, no-store"
    return response


FREE_EXCHANGE_IN = 10    # 10 Gratis-Tokens ...
FREE_EXCHANGE_OUT = 2    # ... -> 2 auszahlbare Tokens


@app.route("/api/shop/free-exchange", methods=["POST"])
@login_required
def api_shop_free_exchange():
    """Shop: Gratis-Tokens gegen auszahlbare Tokens tauschen (je FREE_EXCHANGE_IN -> FREE_EXCHANGE_OUT)."""
    user_id = session["user_id"]
    packs = (request.get_json(silent=True) or {}).get("packs")
    if not isinstance(packs, int) or packs < 1 or packs > 1000:
        return jsonify({"error": "Ungültige Anzahl."}), 400
    cost = packs * FREE_EXCHANGE_IN
    conn = get_db()
    try:
        if get_free_credits(conn, user_id) < cost:
            return jsonify({"error": f"Nicht genug Gratis-Tokens ({cost} nötig)."}), 400
        add_free_credits(conn, user_id, -cost, "free_exchange", str(packs))
        add_credits(conn, user_id, packs * FREE_EXCHANGE_OUT, "free_exchange", str(packs))
        conn.commit()
        return jsonify({"ok": True, "credits": get_credits(conn, user_id), "freeCredits": get_free_credits(conn, user_id)})
    finally:
        conn.close()


@app.route("/api/shop/guthaben-to-tokens", methods=["POST"])
@login_required
def api_guthaben_to_tokens():
    """Guthaben zurück in auszahlbare Tokens tauschen (1 € = 1 Token, nur ganze Euro)."""
    user_id = session["user_id"]
    amount = (request.get_json(silent=True) or {}).get("amount")
    if not isinstance(amount, int) or amount <= 0:
        return jsonify({"error": "Bitte eine gültige Anzahl Euro wählen."}), 400
    with _write_lock:
        conn = get_db()
        try:
            cents = get_guthaben_cents(conn, user_id)
            if amount * 100 > cents:
                return jsonify({"error": "So viel Guthaben hast du nicht."}), 400
            add_guthaben_cents(conn, user_id, -amount * 100, "guthaben_back", None)
            add_credits(conn, user_id, amount, "guthaben_back", None)
            conn.commit()
            return jsonify({"ok": True, "credits": get_credits(conn, user_id),
                            "guthabenCents": get_guthaben_cents(conn, user_id)})
        finally:
            conn.close()


@app.route("/api/shop/convert", methods=["POST"])
@login_required
def api_shop_convert():
    """Wandelt auszahlungsfähige Credits manuell 1:1 in Guthaben um. Nur der
    "paid"-Topf ist dafür zulässig -- Gratis-Kredite sind nie gegen Guthaben
    eintauschbar (siehe get_free_credits)."""
    return jsonify({"error": "Ein Guthaben gibt es nicht mehr – du zahlst direkt aus deinen Tokens aus.",
                    "code": "tokens_only"}), 410
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    amount = data.get("amount")
    if not isinstance(amount, int) or amount <= 0:
        return jsonify({"error": "Ungültiger Betrag."}), 400
    if amount < MIN_CONVERT_TOKENS:
        return jsonify({"error": f"Umtauschen geht ab {MIN_CONVERT_TOKENS} Tokens.", "code": "min_convert"}), 400

    conn = get_db()
    credits = get_credits(conn, user_id)
    if amount > credits:
        conn.close()
        return jsonify({"error": "Nicht genug auszahlungsfähige Tokens."}), 400

    add_credits(conn, user_id, -amount, "manual_conversion", None)
    add_guthaben_cents(conn, user_id, amount * 100, "manual_conversion", None)
    who = get_or_create_username(conn, user_id) or "Ein Spieler"
    notify_admins(conn, "guthaben_exchange", f"💶 {who} hat {amount} Tokens in Guthaben umgetauscht",
                  f"Neues Guthaben: {format_euro_cents(get_guthaben_cents(conn, user_id))} – noch nicht ausgezahlt.",
                  link="admin:balance")
    conn.commit()
    credits = get_credits(conn, user_id)
    free_credits = get_free_credits(conn, user_id)
    guthaben_cents = get_guthaben_cents(conn, user_id)
    welcome_credits = get_welcome_credits(conn, user_id)
    conn.close()
    return jsonify({
        "ok": True, "credits": credits, "freeCredits": free_credits, "guthabenCents": guthaben_cents,
        "welcomeCredits": welcome_credits,
    })


@app.route("/api/transactions")
@login_required
def api_transactions():
    user_id = session["user_id"]
    conn = get_db()
    credit_rows = conn.execute(
        "SELECT amount, reason, meta, created_at FROM credit_transactions "
        "WHERE user_id = ? ORDER BY created_at DESC LIMIT 100",
        (user_id,),
    ).fetchall()
    guthaben_rows = conn.execute(
        "SELECT amount_cents, reason, meta, created_at FROM guthaben_transactions "
        "WHERE user_id = ? ORDER BY created_at DESC LIMIT 100",
        (user_id,),
    ).fetchall()
    conn.close()
    transactions = [
        {"currency": "credits", "amount": r["amount"], "reason": r["reason"], "meta": r["meta"], "createdAt": r["created_at"]}
        for r in credit_rows
    ] + [
        {"currency": "eur", "amountCents": r["amount_cents"], "reason": r["reason"], "meta": r["meta"], "createdAt": r["created_at"]}
        for r in guthaben_rows
    ]
    transactions.sort(key=lambda t: t["createdAt"], reverse=True)
    return jsonify({"transactions": transactions})


def iban_valid(iban):
    """Formal gültige IBAN (Länderkürzel, Prüfziffern, Mod-97-Prüfsumme)."""
    if not re.fullmatch(r"[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}", iban or ""):
        return False
    digits = "".join(str(int(c, 36)) for c in iban[4:] + iban[:4])
    return int(digits) % 97 == 1


@app.route("/api/payout/bank-details")
@login_required
def api_payout_bank_details_get():
    user_id = session["user_id"]
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM payout_bank_details WHERE user_id = ?", (user_id,)
    ).fetchone()
    conn.close()
    if not row:
        return jsonify({"bankDetails": None})
    return jsonify({
        "bankDetails": {
            "accountHolder": " ".join(x for x in (row["first_name"], row["last_name"]) if x).strip(),
            "ibanLast4": decrypt_secret(row["iban_encrypted"])[-4:],
            "updatedAt": row["updated_at"],
        }
    })


@app.route("/api/payout/bank-details", methods=["POST"])
@login_required
def api_payout_bank_details_post():
    """Für eine SEPA-Überweisung reichen Kontoinhaber und IBAN -- kein BIC, keine Adresse.
    Ältere Clients schicken Vor- und Nachname getrennt (wird zusammengesetzt)."""
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    holder = " ".join(str(data.get("accountHolder") or "").split()) or " ".join(
        f"{data.get('firstName') or ''} {data.get('lastName') or ''}".split())
    if len(holder) < 3:
        return jsonify({"error": "Bitte den Kontoinhaber (Vor- und Nachname) ausfüllen.", "field": "accountHolder"}), 400
    holder = holder[:120]
    iban = re.sub(r"\s+", "", str(data.get("iban") or "")).upper()
    if not iban:
        return jsonify({"error": "Bitte IBAN ausfüllen.", "field": "iban"}), 400
    if not iban_valid(iban):
        return jsonify({"error": "Diese IBAN ist ungültig – bitte genau prüfen (Tippfehler?).", "field": "iban"}), 400

    conn = get_db()
    conn.execute(
        """
        INSERT INTO payout_bank_details
            (user_id, first_name, last_name, address_line1, address_line2, city, postal_code, country, iban_encrypted, bic_encrypted)
        VALUES (?, ?, '', '', NULL, '', '', '', ?, '')
        ON CONFLICT(user_id) DO UPDATE SET
            first_name = excluded.first_name, last_name = '', address_line1 = '', address_line2 = NULL,
            city = '', postal_code = '', country = '', iban_encrypted = excluded.iban_encrypted,
            bic_encrypted = '', updated_at = CURRENT_TIMESTAMP
        """,
        (user_id, holder, encrypt_secret(iban)),
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/payout/options")
def api_payout_options():
    return jsonify({
        "minCents": MIN_PAYOUT_CENTS, "minTokens": MIN_PAYOUT_CENTS // 100, "tokensOnly": True,
        "feePctBank": PAYOUT_FEE_PCT_BANK, "feeGiftcardCents": PAYOUT_FEE_GIFTCARD_CENTS,
        "giftCards": [{"key": k, "label": v["label"], "values": v.get("values"), "free": bool(v.get("free"))}
                      for k, v in GIFT_CARDS.items()],
        "regions": [{"key": k, "label": v} for k, v in GIFT_REGIONS.items()],
    })


PAYOUT_FEE_PCT_BANK = 7          # Überweisung: 7 % der ausgezahlten Tokens (geht vom Auszahlbetrag ab, aufgerundet auf volle Cent)
PAYOUT_FEE_GIFTCARD_CENTS = 100  # Guthabenkarte: 1 € (= 1 Token) mehr als der Kartenwert


def payout_fee_cents(method, amount_cents):
    if method == "giftcard":
        return PAYOUT_FEE_GIFTCARD_CENTS
    return -(-amount_cents * PAYOUT_FEE_PCT_BANK // 100)


@app.route("/api/payout/request", methods=["POST"])
@login_required
def api_payout_request():
    """Auszahlung direkt aus auszahlbaren Tokens (1 Token = 1 €).
    Überweisung: {"method": "bank", "tokens": N} -- N Tokens werden abgebucht, die Gebühr (7 %) geht vom
    Auszahlbetrag ab (10 Tokens -> 9,30 €). Guthabenkarte: {"method": "giftcard", "amountCents": Kartenwert}
    -- abgebucht werden Kartenwert + 1 Token Gebühr."""
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    method = data.get("method") or "bank"
    if method not in ("bank", "giftcard"):
        return jsonify({"error": "Unbekannte Auszahlungsart."}), 400
    min_tokens = MIN_PAYOUT_CENTS // 100
    brand = region = None
    if method == "bank":
        tokens = data.get("tokens")
        if tokens is None and isinstance(data.get("amountCents"), int) and data["amountCents"] % 100 == 0:
            tokens = data["amountCents"] // 100          # ältere Clients schicken noch Cent-Beträge
        if not isinstance(tokens, int) or isinstance(tokens, bool) or tokens <= 0:
            return jsonify({"error": "Bitte eine ganze Anzahl Tokens wählen."}), 400
        if tokens < min_tokens:
            return jsonify({"error": f"Auszahlen geht ab {min_tokens} Tokens."}), 400
        fee_cents = payout_fee_cents("bank", tokens * 100)
        amount_cents = tokens * 100 - fee_cents
    else:
        amount_cents = data.get("amountCents")
        if not isinstance(amount_cents, int) or isinstance(amount_cents, bool) or amount_cents <= 0 or amount_cents % 100:
            return jsonify({"error": "Bitte einen ganzen Euro-Betrag wählen."}), 400
        if amount_cents < MIN_PAYOUT_CENTS:
            return jsonify({"error": f"Mindestbetrag für eine Auszahlung sind {MIN_PAYOUT_CENTS // 100} Euro."}), 400
        brand = data.get("giftBrand")
        region = data.get("giftRegion") or "DE"
        card = GIFT_CARDS.get(brand)
        if not card:
            return jsonify({"error": "Bitte wähle eine Guthabenkarte aus."}), 400
        if region not in GIFT_REGIONS:
            return jsonify({"error": "Bitte wähle das Land deines Store-Kontos."}), 400
        if not card.get("free") and amount_cents not in [v * 100 for v in card["values"]]:
            return jsonify({"error": f"{card['label']}-Karten gibt es mit "
                                     + ", ".join(f"{v} €" for v in card["values"]) + "."}), 400
        fee_cents = payout_fee_cents("giftcard", amount_cents)
        tokens = (amount_cents + fee_cents) // 100

    with _write_lock:
        conn = get_db()
        try:
            if method == "bank" and not conn.execute("SELECT 1 FROM payout_bank_details WHERE user_id = ?", (user_id,)).fetchone():
                return jsonify({"error": "Bitte hinterlege zuerst deine Bankdaten – oder wähle eine Guthabenkarte."}), 400
            # Ausgezahlt wird nur an Spieler, deren Epic-Konto bestätigt ist (per Epic-Login
            # oder per geprüftem Video) -- bzw. deren Video gerade geprüft wird.
            epic_state = epic_verification_state(conn, user_id)
            if not epic_state["linked"]:
                return jsonify({"error": "Verknüpfe zuerst dein Epic-Konto.", "code": "epic_not_linked"}), 400
            if not epic_state["verified"] and epic_state["status"] != "pending":
                return jsonify({"error": "Bestätige vor deiner ersten Auszahlung, dass das Epic-Konto dir gehört.",
                                "code": "epic_unverified"}), 400
            if tokens > get_credits(conn, user_id):
                return jsonify({"error": f"Dafür brauchst du {tokens} auszahlbare Tokens."
                                         + (" (Kartenwert + 1 Token Gebühr)" if method == "giftcard" else ""),
                                "code": "not_enough_tokens"}), 400
            cur = conn.execute(
                "INSERT INTO payout_requests (user_id, amount_cents, method, gift_brand, gift_region, fee_cents) VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, amount_cents, method, brand, region, fee_cents),
            )
            add_credits(conn, user_id, -tokens, "payout_request", str(cur.lastrowid))
            conn.commit()
            return jsonify({"ok": True, "credits": get_credits(conn, user_id), "guthabenCents": 0,
                            "tokens": tokens, "amountCents": amount_cents, "feeCents": fee_cents})
        finally:
            conn.close()


@app.route("/api/payout/requests")
@login_required
def api_payout_requests_mine():
    user_id = session["user_id"]
    conn = get_db()
    rows = conn.execute(
        "SELECT id, amount_cents, status, created_at, method, gift_brand, gift_region, gift_code_encrypted "
        "FROM payout_requests WHERE user_id = ? ORDER BY created_at DESC",
        (user_id,),
    ).fetchall()
    conn.close()
    return jsonify({
        "requests": [
            {"id": r["id"], "amountCents": r["amount_cents"], "status": r["status"], "createdAt": r["created_at"],
             "method": r["method"] or "bank", "giftBrand": r["gift_brand"],
             "giftLabel": GIFT_CARDS.get(r["gift_brand"] or "", {}).get("label"), "giftRegion": r["gift_region"],
             # Der Code nur für den Spieler selbst, erst wenn er eingetragen ist.
             "giftCode": decrypt_secret(r["gift_code_encrypted"]) if r["gift_code_encrypted"] and r["status"] == "paid" else None}
            for r in rows
        ]
    })


@app.route("/api/payout/unseen")
@login_required
def api_payout_unseen():
    """Erledigte Auszahlungen, die der Spieler noch nicht im großen Fenster bestätigt hat
    (bei Guthabenkarten mit Code -- nur für ihn selbst)."""
    user_id = session["user_id"]
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM payout_requests WHERE user_id = ? AND status = 'paid' AND paid_seen_at IS NULL ORDER BY paid_at",
        (user_id,)).fetchall()
    bank = conn.execute("SELECT iban_encrypted FROM payout_bank_details WHERE user_id = ?", (user_id,)).fetchone() \
        if any((r["method"] or "bank") == "bank" for r in rows) else None
    conn.close()
    last4 = None
    if bank and bank["iban_encrypted"]:
        try:
            last4 = decrypt_secret(bank["iban_encrypted"])[-4:]
        except Exception:
            last4 = None
    return jsonify({"payouts": [
        {"id": r["id"], "method": r["method"] or "bank", "amountCents": r["amount_cents"], "paidAt": r["paid_at"],
         "giftBrand": r["gift_brand"], "giftLabel": GIFT_CARDS.get(r["gift_brand"] or "", {}).get("label"),
         "giftRegion": r["gift_region"],
         "giftCode": decrypt_secret(r["gift_code_encrypted"]) if r["gift_code_encrypted"] else None,
         "ibanLast4": last4 if (r["method"] or "bank") == "bank" else None}
        for r in rows]})


@app.route("/api/payout/seen", methods=["POST"])
@login_required
def api_payout_seen():
    """Großes Fenster weggeklickt: nicht mehr zeigen, und die stehende Meldung oben rechts gleich mit schließen."""
    user_id = session["user_id"]
    ids = [int(x) for x in ((request.get_json(silent=True) or {}).get("ids") or []) if str(x).isdigit()][:50]
    if not ids:
        return jsonify({"ok": True})
    conn = get_db()
    now = now_iso()
    conn.execute(f"UPDATE payout_requests SET paid_seen_at = ? WHERE user_id = ? AND status = 'paid' AND id IN ({','.join('?' * len(ids))})",
                 (now, user_id, *ids))
    conn.execute("UPDATE notifications SET popped_at = ?, read_at = COALESCE(read_at, ?) WHERE user_id = ? AND type = 'payout_paid' AND popped_at IS NULL",
                 (now, now, user_id))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# Admin (Match-Rounds erstellen, Ergebnisse eintragen, Auszahlungen verwalten).
# Zugriff nur für User-IDs in ADMIN_USER_IDS (.env). Ergebnis-Erfassung ist hier
# manuell gehalten, bis eine Yunite/Warlegend-Anbindung das automatisiert.
# ---------------------------------------------------------------------------


TEAM_SIZE_MODE_LABELS = {1: "Solo Battle Royale", 2: "Duo Battle Royale", 3: "Trio Battle Royale"}
RELOAD_MODE_LABELS = {1: "Solo Reload", 2: "Duo Reload", 3: "Trio Reload"}


def mode_label(team_size, reload=False):
    return (RELOAD_MODE_LABELS if reload else TEAM_SIZE_MODE_LABELS)[team_size or 1]


def parse_game_mode(value, default=False):
    """'reload' / 'br' aus dem Admin-Formular -> True/False (None/leer = default)."""
    v = str(value or "").strip().lower()
    if not v:
        return default
    if v in ("reload", "1", "true"):
        return True
    if v in ("br", "battle royale", "battleroyale", "0", "false"):
        return False
    raise ValueError("gameMode")


@app.route("/api/admin/request-info")
@admin_required
def api_admin_request_info():
    """Diagnose für den Betrieb: Wie kommt eine Anfrage beim Server an, und als
    welchen Besucher zählt er sie fürs Anfrage-Limit (siehe client_ip)? Damit lässt
    sich auf der Live-Seite nachprüfen, dass Besucher einzeln gezählt werden."""
    names = ("X-Forwarded-For", "CF-Connecting-IP", "True-Client-IP", "X-Real-IP", "Forwarded",
             "CF-Worker", "CDN-Loop", "X-Forwarded-Proto", "X-Forwarded-Host", "Host")
    return jsonify({
        "remoteAddr": request.remote_addr,
        "headers": {name: request.headers.get(name) for name in names if request.headers.get(name) is not None},
        "visitorAddress": client_ip(),
        "rateLimitKey": rate_limit_key(),
    })


@app.route("/api/admin/stats")
@admin_required
def api_admin_stats():
    """Kennzahlen für die Statistik-Karte im Admin-Bereich (ohne gelöschte
    Platzhalter-Konten)."""
    conn = get_db()
    now = datetime.now(timezone.utc)
    fmt = "%Y-%m-%d %H:%M:%S"
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0).strftime(fmt)
    h24 = (now - timedelta(hours=24)).strftime(fmt)
    d7 = (now - timedelta(days=7)).strftime(fmt)
    real = "users.id NOT LIKE 'deleted\\_%' ESCAPE '\\'"

    def one(sql, *args):
        return conn.execute(sql, args).fetchone()[0] or 0

    stats = {
        **presence_counts(),
        "usersTotal": one(f"SELECT COUNT(*) FROM users WHERE {real}"),
        "usersToday": one(f"SELECT COUNT(*) FROM users WHERE {real} AND created_at >= ?", day_start),
        "users24h": one(f"SELECT COUNT(*) FROM users WHERE {real} AND created_at >= ?", h24),
        "users7d": one(f"SELECT COUNT(*) FROM users WHERE {real} AND created_at >= ?", d7),
        "viaGoogle": one(f"SELECT COUNT(*) FROM users WHERE {real} AND id LIKE 'google\\_%' ESCAPE '\\'"),
        "viaDiscord": one(f"SELECT COUNT(*) FROM users WHERE {real} AND id NOT LIKE 'google\\_%' ESCAPE '\\'"),
        "epicLinked": one("SELECT COUNT(*) FROM epic_connections"),
        "referred": one(f"SELECT COUNT(*) FROM users WHERE {real} AND referred_by IS NOT NULL"),
        "openRounds": one("SELECT COUNT(*) FROM scrim_rounds WHERE status = 'open'"),
        "openRoundSignups": one(
            "SELECT COUNT(*) FROM scrim_participants sp JOIN scrim_rounds r ON r.id = sp.round_id WHERE r.status = 'open'"),
        "completedRounds": one("SELECT COUNT(*) FROM scrim_rounds WHERE status = 'completed'"),
        "plansSold": one("SELECT COUNT(*) FROM user_plans"),
        "welcomeGranted": one("SELECT COUNT(*) FROM users WHERE welcome_granted_at IS NOT NULL"),
    }
    stats["recent"] = recent_users(conn, 0, 10)
    stats["recentHasMore"] = stats["usersTotal"] > 10
    conn.close()
    return jsonify(stats)


def recent_users(conn, offset, limit):
    """Neueste Konten (ohne gelöschte Platzhalter), neueste zuerst."""
    real = "users.id NOT LIKE 'deleted\\_%' ESCAPE '\\'"
    rows = conn.execute(
        f"""SELECT users.id, users.username, users.created_at, users.referred_by IS NOT NULL AS referred,
                   EXISTS(SELECT 1 FROM epic_connections e WHERE e.user_id = users.id) AS epic
            FROM users WHERE {real} ORDER BY users.created_at DESC, users.rowid DESC LIMIT ? OFFSET ?""",
        (limit, offset)).fetchall()
    return [
        {
            "username": r["username"] or "–", "createdAt": r["created_at"],
            "provider": "Google" if r["id"].startswith("google_") else "Discord",
            "epic": bool(r["epic"]), "referred": bool(r["referred"]),
        }
        for r in rows
    ]


@app.route("/api/admin/tournaments/<int:tid>/actual-times", methods=["POST"])
@admin_required
def api_admin_tournament_actual_times(tid):
    """Korrektur während/nach dem Turnier: tatsächliche Startzeiten (auch in der
    Vergangenheit) und Codes je Spiel eintragen, z. B. nach Neustarts und
    Verzögerungen. Setzt automatische Verschiebungen zurück, benachrichtigt niemanden.
    {"games": {"1": {"startsAt": "YYYY-MM-DD HH:MM:SS" (UTC), "code": "..."}, ...}}"""
    data = request.get_json(silent=True) or {}
    games_in = data.get("games") or {}
    with _write_lock:
        conn = get_db()
        games = {g["game_no"]: g for g in tournament_games(conn, tid)}
        if not games:
            conn.close()
            return jsonify({"error": "Turnier nicht gefunden."}), 404
        try:
            for no, spec in games_in.items():
                g = games.get(int(no))
                if not g or g["status"] != "open":
                    continue
                start = parse_iso(spec["startsAt"]) if spec.get("startsAt") else parse_iso(g["starts_at"])
                sets = ["starts_at = ?", "postponed_count = 0", "held_reason = NULL", "held_at = NULL"]
                args = [start.strftime("%Y-%m-%d %H:%M:%S")]
                if "code" in spec:
                    code = (spec.get("code") or "").strip() or None
                    sets += ["match_code = ?", "match_code_set_at = ?"]
                    args += [code, (start - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S") if code else None]
                conn.execute(f"UPDATE scrim_rounds SET {', '.join(sets)} WHERE id = ?", (*args, g["id"]))
                _live_lb_cache.pop(g["id"], None)
        except (ValueError, TypeError, KeyError):
            conn.close()
            return jsonify({"error": "Ungültige Zeit."}), 400
        g1 = tournament_games(conn, tid)[0]
        apply_event_sessions(conn, g1)
        conn.commit()
        out = [{"gameNo": g["game_no"], "startsAt": g["starts_at"], "code": g["match_code"]} for g in tournament_games(conn, tid)]
        conn.close()
    return jsonify({"ok": True, "games": out})


@app.route("/api/admin/matches/<int:round_id>/parsed-replay", methods=["POST"])
@admin_required
def api_admin_parsed_replay(round_id):
    """Admin: ein lokal ausgelesenes Replay (Ausgabe von parse_replay.js) direkt einem Spiel
    zuordnen und auswerten -- für große Dateien bzw. wenn die Startzeit im Replay nicht stimmt.
    {"parsed": {...}, "startedAt": "YYYY-MM-DD HH:MM:SS" (UTC, optional)}"""
    data = request.get_json(silent=True) or {}
    parsed = data.get("parsed")
    if not isinstance(parsed, dict) or not isinstance(parsed.get("eliminations"), list):
        return jsonify({"error": "parsed fehlt"}), 400
    parsed = dict(parsed, startedAt=None)
    started = parse_iso(data["startedAt"]) if data.get("startedAt") else None
    with _write_lock:
        conn = get_db()
        try:
            # Optional: falsch zugeordnete Replay-Auswertungen anderer Spiele erst verwerfen.
            for rid in data.get("clear") or []:
                if isinstance(rid, int):
                    clear_round_replay(conn, rid)
                    conn.execute("UPDATE scrim_rounds SET lobby_session_id = NULL WHERE id = ? AND lobby_session_id = 'admin-replay'",
                                 (rid,))
                    _live_lb_cache.pop(rid, None)
            conn.commit()
            # Der Admin gibt das Spiel an -- keine automatische Zuordnung innerhalb des Turniers.
            status, detail = _apply_replay_placements(conn, round_id, session["user_id"], parsed, manual=True,
                                                      received_at=datetime.now(timezone.utc), started_at=started,
                                                      fixed_round=True)
            _live_lb_cache.pop(round_id, None)
            row = conn.execute("SELECT replay_complete, replay_total_players FROM scrim_rounds WHERE id = ?",
                               (round_id,)).fetchone()
        finally:
            conn.close()
    return jsonify({"status": status, "detail": detail, "complete": bool(row and row["replay_complete"]),
                    "totalPlayers": row["replay_total_players"] if row else None})


def _upload_token_serializer():
    from itsdangerous import URLSafeTimedSerializer
    return URLSafeTimedSerializer(app.secret_key, salt="admin-replay-upload")


@app.route("/api/admin/upload-token", methods=["POST"])
@admin_required
def api_admin_upload_token():
    """Kurzlebiger Schlüssel (30 Min.), mit dem ein Admin Replays ohne Browser
    hochladen kann (Header X-Admin-Upload-Token) -- gilt NUR für admin-replay."""
    return jsonify({"token": _upload_token_serializer().dumps(session["user_id"]), "validMinutes": 30})


def admin_or_upload_token(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        token = request.headers.get("X-Admin-Upload-Token", "").strip()
        if token:
            try:
                uid = _upload_token_serializer().loads(token, max_age=1800)
            except Exception:
                return jsonify({"error": "Upload-Schlüssel ungültig oder abgelaufen."}), 401
            if uid not in ADMIN_USER_IDS:
                return jsonify({"error": "Kein Zugriff."}), 403
            request.admin_uploader_id = uid
            return view(*args, **kwargs)
        # Läuft ohne die Schreibsperre (großer Upload, siehe _UPLOAD_ENDPOINTS) --
        # deshalb hier nur die Admin-Prüfung, ohne die Aufräum-Schritte von admin_required.
        user_id = session.get("user_id")
        if not user_id:
            return jsonify({"error": "Nicht angemeldet."}), 401
        if user_id not in ADMIN_USER_IDS:
            return jsonify({"error": "Kein Zugriff."}), 403
        return view(*args, **kwargs)
    return wrapped


@app.route("/api/admin/matches/<int:round_id>/admin-replay", methods=["POST"])
@admin_or_upload_token
def api_admin_upload_replay(round_id):
    """Admin-Bereich „Replays auswerten“: .replay-Datei für ein ausgewähltes Spiel hochladen.
    Wird genau diesem Spiel zugeordnet (keine automatische Zuordnung) und zählt wie ein
    Admin-Replay; bei einem schon gewerteten Turnierspiel werden Leaderboard und
    Finalplätze neu berechnet. Status über /api/admin/replay-uploads/<id>."""
    uploader = getattr(request, "admin_uploader_id", None) or session["user_id"]
    conn = get_db()
    row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Spiel nicht gefunden."}), 404
    if row["status"] == "cancelled":
        conn.close()
        return jsonify({"error": "Das Spiel ist storniert."}), 400
    if row["status"] == "completed" and not late_upload_round(conn, round_id):
        conn.close()
        return jsonify({"error": "Dieses Spiel nimmt keine Replays mehr an (Preisgeld ausgezahlt oder Finale läuft schon)."}), 400
    if not make_room_for_upload(request.content_length):
        conn.close()
        return storage_full_response()
    replay_file = request.files.get("replay")
    if not replay_file or not replay_file.filename:
        conn.close()
        return jsonify({"error": "Keine Replay-Datei übermittelt."}), 400
    round_dir = MANUAL_REPLAYS_DIR / str(round_id)
    round_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{secrets.token_hex(8)}.replay"
    dest_path = round_dir / stored_name
    try:
        replay_file.save(dest_path)
    except OSError:
        _cleanup_replay(dest_path)
        conn.close()
        return storage_full_response()
    live = replay_is_live(dest_path)
    if live is not False:
        dest_path.unlink(missing_ok=True)
        conn.close()
        return jsonify({"error": "Keine gültige Fortnite-Replay-Datei." if live is None
                        else "Die Aufnahme ist nicht abgeschlossen (Fortnite wurde vor der Rückkehr in die Lobby beendet)."}), 400
    upload_id = conn.execute(
        "INSERT INTO manual_replay_uploads (round_id, user_id, original_filename, stored_path, status) "
        "VALUES (?, ?, ?, ?, 'pending')",
        (round_id, uploader, Path(replay_file.filename).name, f"{round_id}/{stored_name}")).lastrowid
    conn.commit()
    conn.close()
    enqueue_replay(round_id, dest_path, uploader, manual_upload_id=upload_id, fixed_round=True)
    return jsonify({"ok": True, "uploadId": upload_id})


@app.route("/api/admin/replay-uploads/<int:upload_id>/reprocess", methods=["POST"])
@admin_required
def api_admin_reprocess_upload(upload_id):
    """Gespeicherten Web-Upload erneut auswerten (z. B. nach einem Parser-Update)."""
    conn = get_db()
    row = conn.execute("SELECT * FROM manual_replay_uploads WHERE id = ?", (upload_id,)).fetchone()
    conn.close()
    if not row:
        return jsonify({"error": "Upload nicht gefunden."}), 404
    path = MANUAL_REPLAYS_DIR / row["stored_path"]
    if not path.exists():
        return jsonify({"error": "Datei nicht mehr vorhanden."}), 404
    _set_manual_upload_status(upload_id, "pending", None)
    enqueue_replay(row["round_id"], path, row["user_id"], manual_upload_id=upload_id,
                   received_at=parse_iso(row["uploaded_at"]) if row["uploaded_at"] else None)
    return jsonify({"ok": True})


@app.route("/api/admin/tournaments/<int:tid>/confirm-same-name-claims", methods=["POST"])
@admin_required
def api_admin_confirm_same_name_claims(tid):
    """Offene Epic-Zuordnungen, bei denen eingetragener Name und Name in der Lobby nach der
    Vereinheitlichung (z. B. "!" vs. "ǃ") identisch sind, bestätigen; Finalplätze neu rechnen."""
    with _write_lock:
        conn = get_db()
        try:
            game_ids = [g["id"] for g in tournament_games(conn, tid)]
            if not game_ids:
                return jsonify({"error": "Turnier nicht gefunden."}), 404
            marks = ",".join("?" * len(game_ids))
            rows = conn.execute(
                f"SELECT c.id, c.epic_name, ec.display_name FROM epic_claims c "
                f"JOIN epic_connections ec ON ec.user_id = c.user_id "
                f"WHERE c.status = 'open' AND c.round_id IN ({marks})", game_ids).fetchall()
            confirmed = 0
            for r in rows:
                if r["display_name"] and epic_name_key(r["display_name"]) == epic_name_key(r["epic_name"]):
                    ok, _err = decide_epic_claim(conn, r["id"], "confirm")
                    confirmed += bool(ok)
            trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone()
            if trow and trow["format"] == "qualifier":
                process_qualifier(conn, trow)
            conn.commit()
            return jsonify({"ok": True, "confirmed": confirmed, "open": len(rows)})
        finally:
            conn.close()


@app.route("/api/admin/matches/<int:round_id>/rescore", methods=["POST"])
@admin_required
def api_admin_match_rescore(round_id):
    """Abgeschlossenes Turnierspiel neu werten -- ohne es wieder zu öffnen: optional die
    Spielerliste des Replays (mit Platzierungen) nachtragen, dann Platzierungen nach den
    aktuellen Regeln neu berechnen; Finalplätze ändern sich nur, wo sich etwas ändert.
    {"players": [{"id", "name", "place"}, ...]} (optional)"""
    players = (request.get_json(silent=True) or {}).get("players") or []
    with _write_lock:
        conn = get_db()
        try:
            r = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
            if not r or not r["tournament_id"] or r["status"] != "completed":
                return jsonify({"error": "Nur abgeschlossene Turnierspiele."}), 400
            if players:
                record_lobby_players(conn, r, players, "replay")
            # Kurzform: [[Epic-ID-Anfang, Platz], ...] für schon gespeicherte Lobby-Listen
            for pref, place in (request.get_json(silent=True) or {}).get("places") or []:
                if isinstance(pref, str) and len(pref) >= 10 and isinstance(place, int) and place >= 1:
                    conn.execute("UPDATE round_lobby_players SET place = ? WHERE round_id = ? AND source = 'replay' "
                                 "AND epic_id LIKE ?", (place, round_id, pref.lower() + "%"))
            if players or (request.get_json(silent=True) or {}).get("places"):
                match_lobby_names(conn, round_id)
            adopt_similar_names(conn, conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone())
            r = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
            # Wie ein offenes Spiel neu berechnen (abgeschlossene gelten sonst als endgültig).
            _finalize_round_automatically(conn, dict(r, status="open"))
            trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (r["tournament_id"],)).fetchone()
            if trow and trow["format"] == "qualifier":
                process_qualifier(conn, trow)
            _live_lb_cache.pop(round_id, None)
            conn.commit()
            return jsonify({"ok": True})
        finally:
            conn.close()


@app.route("/api/admin/matches/<int:round_id>/lineup-debug")
@admin_required
def api_admin_lineup_debug(round_id):
    """Diagnose der Besetzungsprüfung eines Spiels (welche Teams warum ausgeschlossen werden)."""
    conn = get_db()
    try:
        r = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
        rows = conn.execute("SELECT COUNT(*) AS n, SUM(place IS NULL) AS unplaced FROM round_lobby_players "
                            "WHERE round_id = ? AND source = 'replay'", (round_id,)).fetchone()
        epic = {x["user_id"]: (x["epic_account_id"] or "").lower() for x in conn.execute(
            "SELECT ec.user_id, ec.epic_account_id FROM epic_connections ec "
            "JOIN scrim_participants sp ON sp.user_id = ec.user_id WHERE sp.round_id = ?", (round_id,))}
        q = request.args.get("user") or ""
        who = conn.execute("SELECT sp.user_id, sp.team_id, ec.display_name, ec.epic_account_id FROM scrim_participants sp "
                           "JOIN users u ON u.id = sp.user_id LEFT JOIN epic_connections ec ON ec.user_id = sp.user_id "
                           "WHERE sp.round_id = ? AND u.username = ?", (round_id, q)).fetchone()
        info = None
        if who:
            info = {"team": who["team_id"], "name": who["display_name"], "id": who["epic_account_id"],
                    "claim": bool(conn.execute("SELECT 1 FROM epic_claims WHERE round_id = ? AND user_id = ? AND status = 'open'",
                                               (round_id, who["user_id"])).fetchone()),
                    "suggestion": bool(conn.execute("SELECT 1 FROM epic_name_suggestions WHERE round_id = ? AND user_id = ? "
                                                    "AND status = 'open'", (round_id, who["user_id"])).fetchone())}
        # Ausführliche Liste: je ausgeschlossenem Team die Mitglieder (eingetragener Epic-Name,
        # in der Lobby gefunden?) und mit wem der gefundene Spieler laut Replay gespielt hat.
        lobby = {x["epic_id"]: x for x in conn.execute(
            "SELECT epic_id, name, place FROM round_lobby_players WHERE round_id = ? AND source = 'replay'", (round_id,))}
        excluded = name_only_members_absent(conn, r, epic) | lineup_excluded_teams(conn, r)
        detail = []
        for tid in sorted(excluded):
            members = conn.execute(
                "SELECT u.username, ec.display_name, ec.epic_account_id FROM scrim_participants sp "
                "JOIN users u ON u.id = sp.user_id LEFT JOIN epic_connections ec ON ec.user_id = sp.user_id "
                "WHERE sp.round_id = ? AND sp.team_id = ? AND sp.status = 'accepted'", (round_id, tid)).fetchall()
            ms, places = [], set()
            for m in members:
                eid = (m["epic_account_id"] or "").lower()
                hit = lobby.get(eid)
                if hit:
                    places.add(hit["place"])
                ms.append({"user": m["username"], "entered": m["display_name"], "inLobby": bool(hit),
                           "lobbyName": hit["name"] if hit else None})
            found = {m["lobbyName"] for m in ms if m["lobbyName"]}
            mates = [x["name"] for x in lobby.values() if x["place"] in places and x["name"] not in found]
            detail.append({"team": tid, "members": ms, "playedWith": mates,
                           "place": min(places) if places else None})
        # Gewertete Teams: unser Platz neben dem Platz im Spiel (zum Nachprüfen von Beschwerden)
        ranked = []
        for tid_row in conn.execute(
                "SELECT team_id, MIN(placement) AS pl FROM scrim_participants WHERE round_id = ? AND status = 'accepted' "
                "AND placement IS NOT NULL AND team_id IS NOT NULL GROUP BY team_id ORDER BY pl LIMIT 15", (round_id,)):
            ms = conn.execute(
                "SELECT u.username, ec.epic_account_id FROM scrim_participants sp JOIN users u ON u.id = sp.user_id "
                "LEFT JOIN epic_connections ec ON ec.user_id = sp.user_id WHERE sp.round_id = ? AND sp.team_id = ?",
                (round_id, tid_row["team_id"])).fetchall()
            def _lp(m, key):
                row = lobby.get((m["epic_account_id"] or "").lower())
                return row[key] if row else None
            ranked.append({"place": tid_row["pl"], "members": [
                [m["username"], _lp(m, "name"), _lp(m, "place")] for m in ms]})
        top_ingame = sorted(({"name": x["name"], "place": x["place"]} for x in lobby.values() if x["place"] and x["place"] <= 8),
                            key=lambda x: x["place"])
        return jsonify({"lobby": dict(rows), "complete": r["replay_complete"], "excludedDetail": detail,
                        "ranked": ranked, "topInGame": top_ingame,
                        "nameOnlyAbsent": sorted(name_only_members_absent(conn, r, epic)),
                        "lineupExcluded": sorted(lineup_excluded_teams(conn, r)), "user": info})
    finally:
        conn.close()


@app.route("/api/admin/tournaments/<int:tid>/finalists-in-lobby")
@admin_required
def api_admin_finalists_in_lobby(tid):
    """Qualifier: Haben schon Qualifizierte (andere Tage desselben Finales) in diesem Tag mitgespielt?
    Je Spiel die Lobby-Spieler (laut Replay), deren Epic-Konto einem Finalisten gehört, mit Platz."""
    conn = get_db()
    try:
        trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone()
        if not trow or not trow["final_id"]:
            return jsonify({"error": "Qualifier nicht gefunden."}), 404
        fin = {}
        for q in conn.execute("SELECT q.user_ids, q.name, t.title FROM tournament_qualifications q "
                              "JOIN tournaments t ON t.id = q.qualifier_id WHERE t.final_id = ? AND q.qualifier_id != ?",
                              (trow["final_id"], tid)):
            for uid in json.loads(q["user_ids"]):
                e = conn.execute("SELECT epic_account_id, display_name FROM epic_connections WHERE user_id = ?", (uid,)).fetchone()
                if e and e["epic_account_id"]:
                    fin[e["epic_account_id"].lower()] = {"team": q["name"], "day": q["title"], "epicName": e["display_name"]}
        out = []
        for g in tournament_games(conn, tid):
            rows = conn.execute("SELECT epic_id, name, place FROM round_lobby_players WHERE round_id = ? AND source = 'replay'",
                                (g["id"],)).fetchall()
            for r in rows:
                f = fin.get((r["epic_id"] or "").lower())
                if f:
                    out.append({"gameNo": g["game_no"], "place": r["place"], "inGame": r["name"], **f})
        out.sort(key=lambda x: (x["gameNo"], x["place"] or 999))
        return jsonify({"finalistsInLobby": out})
    finally:
        conn.close()


@app.route("/api/admin/tournaments/<int:tid>/qualifier-adjust", methods=["POST"])
@admin_required
def api_admin_qualifier_adjust(tid):
    """Laufenden Qualifier kürzen/anpassen: {"games": N} streicht alle noch nicht begonnenen
    Spiele nach Spiel N (ohne Code, offen), {"qualifyPerGame": n} ändert die Zahl der
    Qualifizierten für die NOCH NICHT gewerteten Spiele -- schon gewertete Spiele behalten
    ihre Zahl (wird als Ausnahme festgeschrieben), Qualifikationen bleiben unangetastet."""
    data = request.get_json(silent=True) or {}
    conn = get_db()
    trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone()
    if not trow or tournament_format(trow) != "qualifier":
        conn.close()
        return jsonify({"error": "Kein Qualifier."}), 400
    games = tournament_games(conn, tid)
    out = {"dropped": []}
    try:
        keep = int(data["games"]) if data.get("games") not in (None, "") else None
        per_game = int(data["qualifyPerGame"]) if data.get("qualifyPerGame") not in (None, "") else None
    except (TypeError, ValueError):
        conn.close()
        return jsonify({"error": "Ungültige Zahl."}), 400
    if keep is not None:
        drop = [g for g in games if (g["game_no"] or 1) > keep]
        if keep < 1 or any(g["status"] != "open" or g["match_code"] for g in drop):
            conn.close()
            return jsonify({"error": "Nur Spiele ohne Code, die noch nicht begonnen haben, lassen sich streichen."}), 400
        for g in drop:
            gid = g["id"]
            for table in ("scrim_participants", "manual_replay_uploads", "round_problem_reports",
                          "round_eliminations", "round_reminders_sent", "cancelled_entries"):
                conn.execute(f"DELETE FROM {table} WHERE round_id = ?", (gid,))
            conn.execute("DELETE FROM notifications WHERE link = ?", (f"round:{gid}",))
            conn.execute("DELETE FROM scrim_rounds WHERE id = ?", (gid,))
            out["dropped"].append(gid)
        conn.execute("UPDATE tournaments SET games = ? WHERE id = ?", (keep, tid))
    if per_game is not None:
        if not (1 <= per_game <= 20):
            conn.close()
            return jsonify({"error": "Qualifizierte pro Spiel: 1–20."}), 400
        overrides = qualify_overrides(trow)
        for g in games:
            if g["status"] == "completed":
                overrides.setdefault(g["game_no"] or 1, qualify_count(trow, g["game_no"]))
        overrides = {k: v for k, v in overrides.items() if v != per_game}
        conn.execute("UPDATE tournaments SET qualify_per_game = ?, qualify_overrides = ? WHERE id = ?",
                     (per_game, json.dumps({str(k): v for k, v in overrides.items()}) if overrides else None, tid))
        out["qualifyPerGame"] = per_game
        out["overrides"] = overrides
    conn.commit()
    conn.close()
    return jsonify({"ok": True, **out})


@app.route("/api/admin/tournaments/<int:tid>/drop-empty-game", methods=["POST"])
@admin_required
def api_admin_drop_empty_game(tid):
    """Ein Spiel wurde übersprungen (z. B. der erste Code landete versehentlich beim
    zweiten Spiel): {"gameNo": n} entfernt das leere Spiel n (nie gespielt: kein Code,
    keine Platzierung), alle späteren Spiele rücken eine Nummer nach vorne, und hinten
    wird ein neues Spiel mit allen Angemeldeten des letzten Spiels angehängt -- die Zahl
    der Spiele bleibt gleich."""
    data = request.get_json(silent=True) or {}
    conn = get_db()
    trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone()
    games = tournament_games(conn, tid) if trow else []
    try:
        no = int(data.get("gameNo"))
    except (TypeError, ValueError):
        no = None
    target = next((g for g in games if (g["game_no"] or 1) == no), None)
    if not target or target["match_code"] or target["replay_session_id"] or conn.execute(
            "SELECT 1 FROM scrim_participants WHERE round_id = ? AND placement IS NOT NULL", (target["id"],)).fetchone() \
            or conn.execute("SELECT 1 FROM tournament_qualifications WHERE round_id = ?", (target["id"],)).fetchone():
        conn.close()
        return jsonify({"error": "Nur ein Spiel ohne Code, ohne Platzierungen und ohne Qualifizierte lässt sich entfernen."}), 400
    gid = target["id"]
    for table in ("scrim_participants", "manual_replay_uploads", "round_problem_reports",
                  "round_eliminations", "round_reminders_sent", "cancelled_entries"):
        conn.execute(f"DELETE FROM {table} WHERE round_id = ?", (gid,))
    conn.execute("DELETE FROM notifications WHERE link = ?", (f"round:{gid}",))
    conn.execute("DELETE FROM scrim_rounds WHERE id = ?", (gid,))
    # Spätere Spiele eine Nummer nach vorne (auch schon vergebene Qualifikationen und Ausnahmen)
    later = [g for g in games if (g["game_no"] or 1) > no]
    for g in later:
        conn.execute("UPDATE scrim_rounds SET game_no = ? WHERE id = ?", ((g["game_no"] or 1) - 1, g["id"]))
        conn.execute("UPDATE tournament_qualifications SET game_no = ? WHERE round_id = ?", ((g["game_no"] or 1) - 1, g["id"]))
        conn.execute("UPDATE qualifier_doubles SET game_no = ? WHERE round_id = ?", ((g["game_no"] or 1) - 1, g["id"]))
    shift = lambda d: {(k - 1 if k > no else k): v for k, v in d.items() if k != no}
    ov, sk = shift(qualify_overrides(trow)), shift(qualify_skip(trow))
    conn.execute("UPDATE tournaments SET qualify_overrides = ?, qualify_skip = ? WHERE id = ?",
                 (json.dumps({str(k): v for k, v in ov.items()}) if ov else None,
                  json.dumps({str(k): v for k, v in sk.items()}) if sk else None, tid))
    # Neues letztes Spiel mit denselben Einstellungen und Anmeldungen wie das bisher letzte
    last = conn.execute("SELECT * FROM scrim_rounds WHERE tournament_id = ? ORDER BY game_no DESC LIMIT 1", (tid,)).fetchone()
    new_no = (last["game_no"] or 1) + 1
    start = (max(parse_iso(last["starts_at"]), datetime.now(timezone.utc))
             + timedelta(minutes=trow["interval_minutes"] or 35)).strftime("%Y-%m-%d %H:%M:%S")
    new_id = conn.execute(
        "INSERT INTO scrim_rounds (mode, region, starts_at, max_players, entry_fee, status, team_size, min_players, "
        "title, prize_json, reserved_slots, registration_closes_at, tournament_id, game_no, reload, teams_locked_at) "
        "VALUES (?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (last["mode"], last["region"], start, last["max_players"], last["entry_fee"], last["team_size"],
         last["min_players"], last["title"], last["prize_json"], last["reserved_slots"],
         last["registration_closes_at"], tid, new_no, last["reload"], last["teams_locked_at"])).lastrowid
    conn.execute(
        "INSERT INTO scrim_participants (round_id, user_id, joined_at, entry_paid, team_id, status, entry_source, via_invite) "
        "SELECT ?, user_id, joined_at, entry_paid, team_id, status, entry_source, via_invite "
        "FROM scrim_participants WHERE round_id = ?", (new_id, last["id"]))
    players = conn.execute("SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ?", (new_id,)).fetchone()["c"]
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "removed": gid, "renumbered": [g["id"] for g in later],
                    "added": {"id": new_id, "gameNo": new_no, "startsAt": start, "players": players}})


@app.route("/api/admin/tournaments/<int:tid>/platforms")
@admin_required
def api_admin_tournament_platforms(tid):
    """Plattformen der Angemeldeten (Spiel 1): bevorzugt die echte Plattform aus den
    Replays (round_lobby_players, letzte Sichtung), sonst die selbst angegebene im Profil."""
    conn = get_db()
    games = tournament_games(conn, tid)
    if not games:
        conn.close()
        return jsonify({"error": "Turnier nicht gefunden."}), 404
    rows = conn.execute(
        "SELECT sp.user_id, u.username, ec.epic_account_id, ec.platform AS own FROM scrim_participants sp "
        "JOIN users u ON u.id = sp.user_id LEFT JOIN epic_connections ec ON ec.user_id = sp.user_id "
        "WHERE sp.round_id = ? AND sp.status = 'accepted'", (games[0]["id"],)).fetchall()
    group = {"PC": "pc", "WIN": "pc", "MAC": "pc", "PS4": "playstation", "PS5": "playstation", "PSN": "playstation",
             "XBL": "xbox", "XB1": "xbox", "XSX": "xbox", "XBOXONE": "xbox", "SWT": "switch", "SWITCH": "switch",
             "SW2": "switch", "AND": "mobile", "IOS": "mobile"}
    out, counts = [], {}
    for r in rows:
        seen = conn.execute("SELECT platform FROM round_lobby_players WHERE epic_id = ? AND platform IS NOT NULL "
                            "ORDER BY seen_at DESC LIMIT 1", ((r["epic_account_id"] or "").lower(),)).fetchone() \
            if r["epic_account_id"] else None
        plat = group.get((seen["platform"] or "").upper()) if seen else None
        source = "replay" if plat else ("profil" if r["own"] else None)
        plat = plat or r["own"] or "unbekannt"
        counts[plat] = counts.get(plat, 0) + 1
        out.append({"username": r["username"], "platform": plat, "source": source})
    conn.close()
    return jsonify({"counts": counts, "players": out})


@app.route("/api/admin/tournaments/<int:tid>/fill-epic-ids", methods=["GET", "POST"])
@admin_required
def api_admin_fill_epic_ids(tid):
    """Angemeldete ohne echte Epic-ID (nur Name): die ID aus früheren Replays nachschlagen
    (round_lobby_players: Name + ID). Eindeutig = genau eine ID zu diesem Namen, die noch
    keinem anderen Konto gehört. GET: Vorschau, POST: eintragen. Damit werden sie auch in
    Replays ohne Namen (Turnier-Modus) erkannt."""
    with _write_lock:
        conn = get_db()
        try:
            games = tournament_games(conn, tid)
            if not games:
                return jsonify({"error": "Turnier nicht gefunden."}), 404
            rows = conn.execute(
                "SELECT sp.user_id, u.username, ec.display_name, ec.epic_account_id FROM scrim_participants sp "
                "JOIN users u ON u.id = sp.user_id JOIN epic_connections ec ON ec.user_id = sp.user_id "
                "WHERE sp.round_id = ? AND sp.status = 'accepted'", (games[0]["id"],)).fetchall()
            linked = {(r["epic_account_id"] or "").lower() for r in conn.execute(
                "SELECT epic_account_id FROM epic_connections WHERE epic_account_id IS NOT NULL").fetchall()}
            seen = {}
            for r in conn.execute("SELECT DISTINCT lower(epic_id) AS e, name FROM round_lobby_players").fetchall():
                seen.setdefault(epic_name_key(r["name"]), set()).add(r["e"])
            found, unclear, missing = [], [], []
            for r in rows:
                if epic_id_known(r["epic_account_id"]):
                    continue
                ids = {e for e in seen.get(epic_name_key(r["display_name"]), set()) if EPIC_ID_RE.match(e or "")}
                free = ids - linked
                if len(ids) == 1 and free:
                    found.append({"user": r["username"], "name": r["display_name"], "epicId": next(iter(free))})
                elif ids:
                    unclear.append({"user": r["username"], "name": r["display_name"], "ids": sorted(ids)})
                else:
                    missing.append({"user": r["username"], "name": r["display_name"]})
            done = 0
            if request.method == "POST":
                ids_by_user = {f["user"]: f for f in found}
                for r in rows:
                    f = ids_by_user.get(r["username"])
                    if f and fill_epic_account_id(conn, r["user_id"], f["epicId"], r["display_name"], "replay_history"):
                        done += 1
                conn.commit()
            return jsonify({"found": found, "unclear": unclear, "missing": missing, "filled": done})
        finally:
            conn.close()


@app.route("/api/admin/tournaments/<int:tid>/team-activity")
@admin_required
def api_admin_team_activity(tid):
    """Je Team (Spiel 1): Lebenszeichen der Mitglieder seit heute 00:00 deutscher Zeit --
    Seite offen (Pop-ups abgeholt), SP-Client aktiv, gerade online, in einer Lobby dieses
    Turniers (Replay) gesehen. Teams ganz ohne Lebenszeichen stehen oben."""
    conn = get_db()
    try:
        games = tournament_games(conn, tid)
        if not games:
            return jsonify({"error": "Turnier nicht gefunden."}), 404
        now = datetime.now(timezone.utc)
        local = berlin_time(now)
        day_start = (now - timedelta(hours=local.hour, minutes=local.minute, seconds=local.second)) \
            .strftime("%Y-%m-%d %H:%M:%S")
        gids = [g["id"] for g in games]
        marks = ",".join("?" * len(gids))
        lobby = {r["e"] for r in conn.execute(
            f"SELECT lower(epic_id) AS e FROM round_lobby_players WHERE round_id IN ({marks}) UNION "
            f"SELECT lower(eliminated_epic_id) FROM round_eliminations WHERE round_id IN ({marks}) UNION "
            f"SELECT lower(eliminator_epic_id) FROM round_eliminations WHERE round_id IN ({marks})",
            (*gids, *gids, *gids)).fetchall() if r["e"]}
        live = {u for u, t in list(_last_seen_users.items()) if time.time() - t <= 6 * 3600}
        teams = {}
        for r in conn.execute(
                "SELECT sp.user_id, sp.team_id, u.username, t.name AS team_name, ec.epic_account_id FROM scrim_participants sp "
                "JOIN users u ON u.id = sp.user_id LEFT JOIN teams t ON t.id = sp.team_id "
                "LEFT JOIN epic_connections ec ON ec.user_id = sp.user_id WHERE sp.round_id = ? AND sp.status = 'accepted'",
                (gids[0],)).fetchall():
            seen_page = conn.execute("SELECT MAX(COALESCE(popped_at, read_at)) AS t FROM notifications WHERE user_id = ? "
                                     "AND COALESCE(popped_at, read_at) >= ?", (r["user_id"], day_start)).fetchone()["t"]
            client = conn.execute("SELECT MAX(last_used_at) AS t FROM client_tokens WHERE user_id = ? AND last_used_at >= ?",
                                  (r["user_id"], day_start)).fetchone()["t"]
            m = {"user": r["username"], "page": seen_page, "client": client, "online": r["user_id"] in live,
                 "inLobby": (r["epic_account_id"] or "").lower() in lobby}
            m["active"] = bool(m["page"] or m["client"] or m["online"] or m["inLobby"])
            t = teams.setdefault(r["team_id"], {"teamId": r["team_id"], "name": r["team_name"], "members": []})
            t["members"].append(m)
        out = sorted(teams.values(), key=lambda t: sum(1 for m in t["members"] if m["active"]))
        return jsonify({"since": day_start, "teams": out})
    finally:
        conn.close()


@app.route("/api/admin/tournaments/<int:tid>/swap-team", methods=["POST"])
@admin_required
def api_admin_swap_team(tid):
    """Finale: ein Team ersetzen ({"removeTeamId", "addUsernames": [..], "addTeamId"}): das alte
    Team fliegt aus allen noch offenen Spielen, das neue wird bestätigt und ohne Gebühr für alle
    eingetragen und bekommt eine Meldung, die es wegklicken muss."""
    data = request.get_json(silent=True) or {}
    with _write_lock:
        conn = get_db()
        try:
            games = tournament_games(conn, tid)
            if not games:
                return jsonify({"error": "Turnier nicht gefunden."}), 404
            g1 = games[0]
            add = []
            for name in data.get("addUsernames") or []:
                u = conn.execute("SELECT id, username FROM users WHERE username = ? COLLATE NOCASE", (name,)).fetchone()
                if not u:
                    return jsonify({"error": f"Spieler {name} nicht gefunden."}), 404
                add.append(u)
            rem = data.get("removeTeamId")
            removed = [r["username"] for r in conn.execute(
                "SELECT u.username FROM scrim_participants sp JOIN users u ON u.id = sp.user_id "
                "WHERE sp.round_id = ? AND sp.team_id = ?", (g1["id"], rem)).fetchall()]
            if not removed or not add:
                return jsonify({"error": "Altes Team oder neue Spieler fehlen."}), 400
            for g in games:
                if g["status"] == "open":
                    conn.execute("DELETE FROM scrim_participants WHERE round_id = ? AND team_id = ? AND placement IS NULL",
                                 (g["id"], rem))
            team_id = data.get("addTeamId")
            if not team_id and data.get("createTeam"):
                # Neues Team (z. B. ein Spieler, der seinen Mate selbst noch einlädt)
                team_id = conn.execute("INSERT INTO teams (name, size, owner_id) VALUES (?, ?, ?)",
                                       (" & ".join(u["username"] for u in add), g1["team_size"] or 2, add[0]["id"])).lastrowid
            for u in add:
                conn.execute("DELETE FROM scrim_participants WHERE round_id = ? AND user_id = ?", (g1["id"], u["id"]))
                conn.execute(
                    "INSERT INTO scrim_participants (round_id, user_id, entry_paid, team_id, status, entry_source, via_invite) "
                    "VALUES (?, ?, 1, ?, 'accepted', 'qualified', 0)", (g1["id"], u["id"], team_id))
                if team_id:
                    conn.execute("INSERT OR IGNORE INTO team_members (team_id, user_id) VALUES (?, ?)", (team_id, u["id"]))
            sync_tournament_entries(conn, tid)
            for g in games[1:]:
                if g["status"] != "open":
                    continue
                for u in add:
                    if not conn.execute("SELECT 1 FROM scrim_participants WHERE round_id = ? AND user_id = ?",
                                        (g["id"], u["id"])).fetchone():
                        conn.execute(
                            "INSERT INTO scrim_participants (round_id, user_id, entry_paid, team_id, status, entry_source, "
                            "via_invite) VALUES (?, ?, 1, ?, 'accepted', 'qualified', 0)", (g["id"], u["id"], team_id))
            title = data.get("noticeTitle") or "🏆 Du bist im Finale!"
            body = data.get("noticeBody") or "Ihr wurdet nachträglich ins Finale aufgenommen und spielt ab dem nächsten Spiel mit."
            nxt = next((g for g in games if g["status"] == "open" and not g["match_code"]), g1)
            for u in add:
                create_notification(conn, u["id"], "sticky_notice", title, body, link=f"round:{nxt['id']}")
            conn.commit()
            return jsonify({"ok": True, "removed": removed, "added": [u["username"] for u in add]})
        finally:
            conn.close()


@app.route("/api/admin/tournaments/<int:tid>/replace-member", methods=["POST"])
@admin_required
def api_admin_replace_member(tid):
    """Ersatzspieler: in allen noch offenen Spielen ersetzt {"newUsername"} den Spieler {"oldUsername"}
    im selben Team. Gespielte Spiele bleiben unverändert (dort zählt weiter der alte Spieler)."""
    data = request.get_json(silent=True) or {}
    with _write_lock:
        conn = get_db()
        try:
            old = conn.execute("SELECT id, username FROM users WHERE username = ? COLLATE NOCASE OR id = ?",
                               (data.get("oldUsername") or "", data.get("oldUsername") or "")).fetchone()
            new = conn.execute("SELECT id, username FROM users WHERE username = ? COLLATE NOCASE OR id = ?",
                               (data.get("newUsername") or "", data.get("newUsername") or "")).fetchone()
            if not old or not new:
                return jsonify({"error": "Spieler nicht gefunden."}), 404
            moved, team_id = [], None
            for g in tournament_games(conn, tid):
                if g["status"] != "open":
                    continue
                p = conn.execute("SELECT * FROM scrim_participants WHERE round_id = ? AND user_id = ?",
                                 (g["id"], old["id"])).fetchone()
                if not p:
                    continue
                team_id = p["team_id"]
                conn.execute("DELETE FROM scrim_participants WHERE round_id = ? AND user_id = ?", (g["id"], new["id"]))
                conn.execute("UPDATE scrim_participants SET user_id = ?, placement = NULL, replay_placement = NULL "
                             "WHERE round_id = ? AND user_id = ?", (new["id"], g["id"], old["id"]))
                moved.append(g["game_no"])
            if not moved:
                return jsonify({"error": f"{old['username']} ist in keinem offenen Spiel."}), 400
            if team_id:
                conn.execute("DELETE FROM team_members WHERE team_id = ? AND user_id = ?", (team_id, old["id"]))
                conn.execute("INSERT OR IGNORE INTO team_members (team_id, user_id) VALUES (?, ?)", (team_id, new["id"]))
                names = [r["username"] for r in conn.execute(
                    "SELECT u.username FROM team_members tm JOIN users u ON u.id = tm.user_id WHERE tm.team_id = ? "
                    "ORDER BY u.username", (team_id,)).fetchall()]
                if data.get("rename", True) and names:
                    conn.execute("UPDATE teams SET name = ? WHERE id = ?", (" & ".join(names), team_id))
            conn.commit()
            return jsonify({"ok": True, "games": moved, "teamId": team_id})
        finally:
            conn.close()


@app.route("/api/admin/tournaments/<int:tid>/force-settle", methods=["POST"])
@admin_required
def api_admin_force_settle(tid):
    """Finale trotz fehlender Replay-Plätze jetzt abrechnen."""
    with _write_lock:
        conn = get_db()
        try:
            conn.execute("UPDATE tournaments SET force_settle = 1 WHERE id = ?", (tid,))
            settle_tournament_if_done(conn, tid)
            conn.commit()
            return jsonify({"ok": True})
        finally:
            conn.close()


@app.route("/api/admin/tournaments/<int:tid>/point-factors", methods=["POST"])
@admin_required
def api_admin_point_factors(tid):
    """Platzierungspunkte einzelner Spiele vervielfachen ({"factors": {"4": 2, "5": 2, "6": 2}})."""
    raw = (request.get_json(silent=True) or {}).get("factors") or {}
    try:
        factors = {str(int(k)): int(v) for k, v in raw.items() if 1 <= int(v) <= 10}
    except (ValueError, TypeError):
        return jsonify({"error": "Ungültige Faktoren."}), 400
    conn = get_db()
    conn.execute("UPDATE tournaments SET point_factors = ? WHERE id = ?", (json.dumps(factors) if factors else None, tid))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "factors": factors})


@app.route("/api/admin/tournaments/<int:tid>/keep-double", methods=["POST"])
@admin_required
def api_admin_keep_double(tid):
    """Qualifier: schon anderswo Qualifizierte belegen hier ihren Platz ({"on": true}) und
    optional abweichende Plätze je Spiel ({"overrides": {"2": 3}}). Rechnet die Finalplätze neu."""
    data = request.get_json(silent=True) or {}
    with _write_lock:
        conn = get_db()
        try:
            trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone()
            if not trow or tournament_format(trow) != "qualifier":
                return jsonify({"error": "Qualifier nicht gefunden."}), 404
            conn.execute("UPDATE tournaments SET keep_double_qualified = ? WHERE id = ?", (1 if data.get("on", True) else 0, tid))
            if "overrides" in data:
                conn.execute("UPDATE tournaments SET qualify_overrides = ? WHERE id = ?",
                             (json.dumps(parse_qualify_overrides(data["overrides"])), tid))
            if "skip" in data:
                # {"1": ["user_id", ...]}: in Spiel 1 gestrichen
                skip = {str(int(k)): [str(u) for u in v] for k, v in (data["skip"] or {}).items() if v}
                conn.execute("UPDATE tournaments SET qualify_skip = ? WHERE id = ?", (json.dumps(skip), tid))
            process_qualifier(conn, conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone())
            conn.commit()
            trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone()
            return jsonify({"ok": True, "keepDouble": bool(trow["keep_double_qualified"]),
                            "overrides": qualify_overrides(trow)})
        finally:
            conn.close()


@app.route("/api/admin/tournaments/<int:tid>/replay-sources")
@admin_required
def api_admin_replay_sources(tid):
    """Auswertung: Woher kamen die Replays eines Turniers? Je Spiel die aufgehobenen Client-
    Replays (Uploader, sein Platz im Spiel, wie viel das Replay abdeckt) und Web-Uploads."""
    conn = get_db()
    try:
        out = []
        for g in tournament_games(conn, tid):
            lobby = {(r["epic_id"] or "").lower(): r["place"] for r in conn.execute(
                "SELECT epic_id, place FROM round_lobby_players WHERE round_id = ? AND source = 'replay'", (g["id"],))}
            reps = []
            for r in conn.execute("SELECT p.uploader_user_id, p.parsed_json, p.received_at, u.username, ec.epic_account_id "
                                  "FROM parked_replays p LEFT JOIN users u ON u.id = p.uploader_user_id "
                                  "LEFT JOIN epic_connections ec ON ec.user_id = p.uploader_user_id "
                                  "WHERE p.round_id = ? ORDER BY p.id", (g["id"],)):
                try:
                    d = json.loads(r["parsed_json"])
                except ValueError:
                    d = {}
                lp = d.get("lobbyPlayers") or []
                reps.append({"by": r["username"], "admin": r["uploader_user_id"] in ADMIN_USER_IDS,
                             "uploaderPlace": lobby.get((r["epic_account_id"] or "").lower()),
                             "elims": len(d.get("eliminations") or []), "players": len(lp),
                             "withPlace": sum(1 for x in lp if isinstance(x, dict) and x.get("place")),
                             "at": r["received_at"]})
            web = [{"by": r["username"], "status": r["status"], "at": r["uploaded_at"]} for r in conn.execute(
                "SELECT m.status, m.uploaded_at, u.username FROM manual_replay_uploads m "
                "LEFT JOIN users u ON u.id = m.user_id WHERE m.round_id = ? ORDER BY m.id", (g["id"],))]
            clients = conn.execute("SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ? "
                                   "AND client_session_id IS NOT NULL", (g["id"],)).fetchone()["c"]
            out.append({"game": g["game_no"], "status": g["status"], "complete": bool(g["replay_complete"]),
                        "clientReplays": reps, "webUploads": web, "clientPlayers": clients})
        return jsonify({"games": out})
    finally:
        conn.close()


@app.route("/api/admin/qualifier-bonus/backfill", methods=["POST"])
@admin_required
def api_admin_qualifier_bonus_backfill():
    """Quali-Prämie nachträglich für alle schon gespielten Qualifier-Spiele (idempotent)."""
    with _write_lock:
        conn = get_db()
        try:
            n = 0
            for g in conn.execute("SELECT * FROM scrim_rounds WHERE tournament_id IS NOT NULL AND status = 'completed' "
                                  "ORDER BY starts_at").fetchall():
                n += grant_qualifier_bonus(conn, g)
            conn.commit()
            return jsonify({"ok": True, "granted": n})
        finally:
            conn.close()


def replay_accounts(conn, round_id, el, reg_by_epic):
    ids = []
    for e in el:
        for x in (e["eliminated_epic_id"], e["eliminator_epic_id"]):
            x = (x or "").lower()
            if x and x not in ids:
                ids.append(x)
    out = []
    for x in ids:
        reg = reg_by_epic.get(x)
        acc = conn.execute("SELECT u.username, ec.display_name FROM epic_connections ec JOIN users u ON u.id = ec.user_id "
                           "WHERE LOWER(ec.epic_account_id) = ?", (x,)).fetchone()
        out.append({"epicId": x, "user": acc["username"] if acc else None, "epicName": acc["display_name"] if acc else None,
                    "registered": bool(reg), "placement": reg["placement"] if reg else None,
                    "eliminated": sum(1 for e in el if (e["eliminated_epic_id"] or "").lower() == x),
                    "kills": sum(1 for e in el if (e["eliminator_epic_id"] or "").lower() == x
                                 and (e["eliminated_epic_id"] or "").lower() != x)})
    return out


@app.route("/api/admin/matches/<int:round_id>/unknown-accounts")
@admin_required
def api_admin_unknown_accounts(round_id):
    """Epic-IDs aus dem Replay dieser Runde, die keinem ScrimPass-Konto gehören: welche
    Spielnamen kennen wir aus anderen Replays (z. B. Quali-Tage), und welcher Angemeldete
    ohne Platzierung hat genau diesen Namen eingetragen? -- Zuordnen dann per epic-assign."""
    conn = get_db()
    try:
        ids = {r["e"] for r in conn.execute(
            "SELECT eliminated_epic_id AS e FROM round_eliminations WHERE round_id = ? UNION "
            "SELECT eliminator_epic_id FROM round_eliminations WHERE round_id = ? UNION "
            "SELECT epic_id FROM round_lobby_players WHERE round_id = ?", (round_id, round_id, round_id)).fetchall()
               if r["e"]}
        linked = {(r["epic_account_id"] or "").lower() for r in conn.execute(
            "SELECT epic_account_id FROM epic_connections WHERE epic_account_id IS NOT NULL").fetchall()}
        waiting = conn.execute(
            "SELECT sp.user_id, u.username, ec.display_name, ec.epic_account_id FROM scrim_participants sp "
            "JOIN users u ON u.id = sp.user_id LEFT JOIN epic_connections ec ON ec.user_id = sp.user_id "
            "WHERE sp.round_id = ? AND sp.status = 'accepted' AND sp.placement IS NULL", (round_id,)).fetchall()
        by_key = {}
        for w in waiting:
            if w["display_name"] and not w["epic_account_id"]:
                by_key.setdefault(epic_name_key(w["display_name"]), []).append(w["username"])
        out = []
        for eid in sorted(i.lower() for i in ids if i and i.lower() not in linked):
            names = [r["name"] for r in conn.execute(
                "SELECT name, MAX(seen_at) AS at FROM round_lobby_players WHERE lower(epic_id) = ? GROUP BY name "
                "ORDER BY at DESC", (eid,)).fetchall()]
            cands = sorted({u for n in names for u in by_key.get(epic_name_key(n), [])})
            out.append({"epicId": eid, "knownNames": names, "candidates": cands})
        return jsonify({"unknown": out})
    finally:
        conn.close()


@app.route("/api/admin/matches/<int:round_id>/elimination-places")
@admin_required
def api_admin_elimination_places(round_id):
    """Platzierung im Spiel aus der Reihenfolge der Eliminierungen (wer zuerst rausfliegt, wird
    Letzter; wer nie eliminiert wird, gewinnt) -- mit dem ScrimPass-Konto, falls bekannt."""
    conn = get_db()
    try:
        r = conn.execute("SELECT replay_total_players FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
        els = conn.execute("SELECT eliminated_epic_id AS v, eliminator_epic_id AS k, time_ms FROM round_eliminations "
                           "WHERE round_id = ? ORDER BY time_ms, id", (round_id,)).fetchall()
        total = max((r["replay_total_players"] or 0) if r else 0, len({e["v"].lower() for e in els}) + 1)
        users = {(x["epic_account_id"] or "").lower(): x["username"] for x in conn.execute(
            "SELECT ec.epic_account_id, u.username FROM epic_connections ec JOIN users u ON u.id = ec.user_id "
            "WHERE ec.epic_account_id IS NOT NULL").fetchall()}
        out, seen = [], set()
        for i, e in enumerate(els):
            v = e["v"].lower()
            if v in seen:
                continue
            seen.add(v)
            out.append({"epicId": v, "place": total - len(seen) + 1, "timeMs": e["time_ms"], "user": users.get(v)})
        alive = {e["k"].lower() for e in els if e["k"]} - seen
        for a in alive:
            out.append({"epicId": a, "place": 1, "timeMs": None, "user": users.get(a)})
        out.sort(key=lambda x: x["place"])
        return jsonify({"total": total, "places": out})
    finally:
        conn.close()


@app.route("/api/admin/matches/<int:round_id>/add-player", methods=["POST"])
@admin_required
def api_admin_add_player(round_id):
    """Nachträglich eintragen (hat mitgespielt, aber die Anmeldung vergessen): wie die übrigen
    Teilnehmer dieser Runde (gleiche Art der Teilnahme), danach neu werten."""
    name = ((request.get_json(silent=True) or {}).get("username") or "").strip()
    with _write_lock:
        conn = get_db()
        try:
            r = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
            u = conn.execute("SELECT id, username FROM users WHERE username = ? COLLATE NOCASE OR id = ?", (name, name)).fetchone()
            if not r or not u:
                return jsonify({"error": "Runde oder Spieler nicht gefunden."}), 404
            if conn.execute("SELECT 1 FROM scrim_participants WHERE round_id = ? AND user_id = ?", (round_id, u["id"])).fetchone():
                return jsonify({"error": f"{u['username']} ist schon angemeldet."}), 400
            like = conn.execute("SELECT entry_paid, entry_source, COUNT(*) AS c FROM scrim_participants WHERE round_id = ? "
                                "AND status = 'accepted' GROUP BY entry_paid, entry_source ORDER BY c DESC LIMIT 1",
                                (round_id,)).fetchone()
            conn.execute("INSERT INTO scrim_participants (round_id, user_id, entry_paid, status, entry_source, via_invite) "
                         "VALUES (?, ?, ?, 'accepted', ?, 0)",
                         (round_id, u["id"], like["entry_paid"] if like else 1, like["entry_source"] if like else None))
            _live_lb_cache.pop(round_id, None)
            if r["status"] == "completed":
                rerank_completed_game(conn, r)
            conn.commit()
            return jsonify({"ok": True, "player": u["username"], "entrySource": like["entry_source"] if like else None})
        finally:
            conn.close()


@app.route("/api/admin/matches/<int:round_id>/unlimited", methods=["POST"])
@admin_required
def api_admin_round_unlimited(round_id):
    """Unbegrenzte Anmeldungen an/aus ({"on": true})."""
    on = 1 if (request.get_json(silent=True) or {}).get("on", True) else 0
    conn = get_db()
    conn.execute("UPDATE scrim_rounds SET unlimited_entry = ? WHERE id = ?", (on, round_id))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "unlimited": bool(on)})


@app.route("/api/admin/matches/<int:round_id>/drop-session", methods=["POST"])
@admin_required
def api_admin_drop_session(round_id):
    """Ein falsch zugeordnetes Match (z. B. ein Duo-Pub-Match zweier Spieler) aus der Runde entfernen:
    Client-Meldungen und Replays dieser Session weg, die Replay-Auswertung der Runde verwerfen
    ({"sessionPrefix": "270109f2af", "clearReplay": true}). Danach die Ergebnisse neu eintragen."""
    data = request.get_json(silent=True) or {}
    prefix = (data.get("sessionPrefix") or "").strip()
    with _write_lock:
        conn = get_db()
        try:
            r = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
            if not r or len(prefix) < 6:
                return jsonify({"error": "Runde oder Session fehlt."}), 400
            key = event_key_of(r)
            sids = [x["session_id"] for x in conn.execute(
                "SELECT DISTINCT session_id FROM client_match_sessions WHERE event_key = ? AND session_id LIKE ?",
                (key, prefix + "%")).fetchall()]
            for sid in sids:
                users = [x["user_id"] for x in conn.execute(
                    "SELECT user_id FROM client_match_sessions WHERE event_key = ? AND session_id = ?", (key, sid))]
                conn.execute("DELETE FROM client_match_sessions WHERE event_key = ? AND session_id = ?", (key, sid))
                conn.execute("DELETE FROM parked_replays WHERE event_key = ? AND session_id = ?", (key, sid))
                for uid in users:
                    conn.execute("UPDATE scrim_participants SET client_session_id = NULL, auto_reported = 0 "
                                 "WHERE round_id = ? AND user_id = ? AND client_session_id = ?", (round_id, uid, sid))
            if data.get("clearReplay"):
                clear_round_replay(conn, round_id)
            _live_lb_cache.pop(round_id, None)
            conn.commit()
            return jsonify({"ok": True, "dropped": sids})
        finally:
            conn.close()


@app.route("/api/admin/matches/<int:round_id>/replay-request", methods=["POST"])
@admin_required
def api_admin_replay_request(round_id):
    """Keine Aufzeichnung: die Runde wieder öffnen und offen halten, bis ein Replay da ist, und alle
    Angemeldeten per Fenster (Anleitung + Upload) darum bitten. {"on": false}: beenden -- die Runde
    wird dann normal abgeschlossen, die Fenster verschwinden von selbst."""
    data = request.get_json(silent=True) or {}
    on = data.get("on", True)
    with _write_lock:
        conn = get_db()
        try:
            r = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
            if not r or r["tournament_id"]:
                return jsonify({"error": "Nur für Einzelrunden."}), 400
            if "expect" in data:
                # Woran das richtige Replay zu erkennen ist: {"players": 8, "usernames": [...]} (deren Epic-Konten)
                ex = data.get("expect") or {}
                ids = []
                for name in ex.get("usernames") or []:
                    e = conn.execute("SELECT ec.epic_account_id FROM epic_connections ec JOIN users u ON u.id = ec.user_id "
                                     "WHERE u.username = ? COLLATE NOCASE", (name,)).fetchone()
                    if not e or not e["epic_account_id"] or e["epic_account_id"].startswith("pending"):
                        return jsonify({"error": f"{name} hat keine Epic-Konto-ID."}), 400
                    ids.append(e["epic_account_id"].lower())
                conn.execute("UPDATE scrim_rounds SET replay_expect = ? WHERE id = ?",
                             (json.dumps({"players": int(ex.get("players") or 0) or None, "epicIds": ids}), round_id))
                conn.commit()
                return jsonify({"ok": True, "epicIds": ids})
            if data.get("reshow"):
                # Fenster bei allen, die es geschlossen haben, nochmal zeigen -- außer bei denen, die schon
                # ein Replay hochgeladen haben
                n = conn.execute(
                    "UPDATE notifications SET popped_at = NULL, read_at = NULL WHERE type = 'replay_request' AND link = ? "
                    "AND user_id NOT IN (SELECT user_id FROM manual_replay_uploads WHERE round_id = ?)",
                    (f"round:{round_id}", round_id)).rowcount
                conn.commit()
                return jsonify({"ok": True, "reshown": n})
            if data.get("title") or data.get("body"):
                # Text der schon verschickten Fenster ändern (wer es schon geschlossen hat, bekommt es nicht neu)
                n = conn.execute("UPDATE notifications SET title = COALESCE(?, title), body = COALESCE(?, body) "
                                 "WHERE type = 'replay_request' AND link = ?",
                                 ((data.get("title") or None), (data.get("body") or None), f"round:{round_id}")).rowcount
                conn.commit()
                return jsonify({"ok": True, "updated": n})
            if on:
                conn.execute("UPDATE scrim_rounds SET status = 'open', completed_at = NULL, finished_at = NULL, "
                             "held_reason = 'replay', held_at = ? WHERE id = ?", (now_iso(), round_id))
                # Schon nachgereichte (aufgehobene) Replays: nach dem Speichern auswerten
                held_uploads = conn.execute("SELECT * FROM manual_replay_uploads WHERE round_id = ? AND status = 'held'",
                                            (round_id,)).fetchall()
                for u in held_uploads:
                    conn.execute("UPDATE manual_replay_uploads SET status = 'pending' WHERE id = ?", (u["id"],))
                n = 0
                for p in conn.execute("SELECT user_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
                                      (round_id,)).fetchall():
                    create_notification(conn, p["user_id"], "replay_request",
                                        "⚠️ Problem bei der Runde – bitte Replay hochladen",
                                        "Bei dieser Runde gab es keine Aufzeichnung, deshalb können wir gerade kein "
                                        "Leaderboard erstellen. Bitte ladet euer Replay hoch.", link=f"round:{round_id}")
                    n += 1
                conn.commit()
                for u in held_uploads:
                    enqueue_replay(round_id, MANUAL_REPLAYS_DIR / u["stored_path"], u["user_id"], manual_upload_id=u["id"])
                return jsonify({"ok": True, "notified": n, "heldReplays": len(held_uploads)})
            conn.execute("UPDATE scrim_rounds SET held_reason = NULL, held_at = NULL WHERE id = ?", (round_id,))
            conn.execute("UPDATE notifications SET popped_at = COALESCE(popped_at, ?), read_at = COALESCE(read_at, ?) "
                         "WHERE type = 'replay_request' AND link = ?", (now_iso(), now_iso(), f"round:{round_id}"))
            conn.commit()
            return jsonify({"ok": True})
        finally:
            conn.close()


@app.route("/api/admin/matches/<int:round_id>/client-sessions")
@admin_required
def api_admin_client_sessions(round_id):
    """Fehlersuche: welche Matches (Sessions) haben die SP-Clients für diese Runde gemeldet, wer war in
    welchem, und welche Replays liegen je Session vor (Spieler, Plätze, Eliminierungen)."""
    conn = get_db()
    try:
        r = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
        if not r:
            return jsonify({"error": "Runde nicht gefunden."}), 404
        key = event_key_of(r)
        sessions = {}
        for s in conn.execute("SELECT c.*, u.username FROM client_match_sessions c LEFT JOIN users u ON u.id = c.user_id "
                              "WHERE c.event_key = ? ORDER BY c.started_at", (key,)).fetchall():
            d = sessions.setdefault(s["session_id"], {"sessionId": s["session_id"], "players": [], "replays": []})
            d["players"].append({"user": s["username"], "place": s["placement"], "playlist": s["playlist"],
                                 "startedAt": s["started_at"]})
        for p in conn.execute("SELECT p.*, u.username FROM parked_replays p LEFT JOIN users u ON u.id = p.uploader_user_id "
                              "WHERE p.event_key = ? ORDER BY p.id", (key,)).fetchall():
            try:
                d = json.loads(p["parsed_json"])
            except ValueError:
                d = {}
            lp = d.get("lobbyPlayers") or []
            el = d.get("eliminations") or []
            sessions.setdefault(p["session_id"], {"sessionId": p["session_id"], "players": [], "replays": []})["replays"].append({
                "by": p["username"], "at": p["received_at"], "startedAt": p["started_at"], "lobbyPlayers": len(lp),
                "eliminations": len(el), "lengthMs": d.get("lengthMs"),
                "places": sorted([{"name": x.get("name") or x.get("displayName"), "epicId": x.get("epicId") or x.get("id"),
                                   "place": x.get("place")} for x in lp if isinstance(x, dict)],
                                 key=lambda x: (x["place"] is None, x["place"] or 0))[:60]})
        return jsonify({"eventKey": key, "matchCode": r["match_code"], "lockedSession": r["lobby_session_id"]
                        if "lobby_session_id" in r.keys() else None, "sessions": list(sessions.values())})
    finally:
        conn.close()


@app.route("/api/admin/matches/<int:round_id>/remove-player", methods=["POST"])
@admin_required
def api_admin_remove_player(round_id):
    """Spieler auf Wunsch abmelden (vor dem Start) und die Teilnahmegebühr erstatten."""
    name = ((request.get_json(silent=True) or {}).get("username") or "").strip()
    with _write_lock:
        conn = get_db()
        try:
            r = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
            u = conn.execute("SELECT id, username FROM users WHERE username = ? COLLATE NOCASE OR id = ?", (name, name)).fetchone()
            if not r or not u:
                return jsonify({"error": "Runde oder Spieler nicht gefunden."}), 404
            if r["status"] != "open":
                return jsonify({"error": "Die Runde ist nicht mehr offen."}), 400
            p = conn.execute("SELECT * FROM scrim_participants WHERE round_id = ? AND user_id = ?", (round_id, u["id"])).fetchone()
            if not p:
                return jsonify({"error": f"{u['username']} ist nicht angemeldet."}), 400
            before = get_credits(conn, u["id"])
            if p["entry_source"] == "welcome":
                refund_welcome_entry(conn, round_id, u["id"])
            else:
                refund_round_entries(conn, round_id, [u["id"]])
            conn.execute("DELETE FROM scrim_participants WHERE round_id = ? AND user_id = ?", (round_id, u["id"]))
            mirror_tournament_entry(conn, r, u["id"], remove=True)
            refunded = get_credits(conn, u["id"]) - before
            create_notification(conn, u["id"], "match_left", f"{round_display_name(r)}: abgemeldet",
                                f"Du wurdest wie gewünscht abgemeldet." + (f" Deine {refunded} Tokens sind zurück." if refunded else ""),
                                link=f"round:{round_id}")
            conn.commit()
            return jsonify({"ok": True, "refunded": refunded})
        finally:
            conn.close()


@app.route("/api/admin/matches/<int:round_id>/disqualify", methods=["POST"])
@admin_required
def api_admin_disqualify(round_id):
    """Regelverstoß (z. B. Fahrzeug benutzt): dieses eine Spiel zählt für die genannten Spieler
    und ihr ganzes Team nicht -- keine Platzierung, keine Punkte, keine Kills; niemand rückt auf
    (der Platz bleibt für andere "❔"). {"usernames": [...], "reason": "...", "undo": false}"""
    data = request.get_json(silent=True) or {}
    reason = (data.get("reason") or "Regelverstoß").strip()[:200]
    undo = bool(data.get("undo"))
    public = 1 if data.get("public") else 0      # ❌ mit Grund auch für alle anderen im Leaderboard
    with _write_lock:
        conn = get_db()
        try:
            r = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
            if not r:
                return jsonify({"error": "Spiel nicht gefunden."}), 404
            hit = []
            for name in data.get("usernames") or []:
                p = conn.execute("SELECT sp.user_id, sp.team_id FROM scrim_participants sp JOIN users u ON u.id = sp.user_id "
                                 "WHERE sp.round_id = ? AND (u.username = ? COLLATE NOCASE OR u.id = ?)", (round_id, name, name)).fetchone()
                if not p:
                    return jsonify({"error": f"{name} ist in diesem Spiel nicht angemeldet."}), 404
                members = [p["user_id"]] if p["team_id"] is None else [x["user_id"] for x in conn.execute(
                    "SELECT user_id FROM scrim_participants WHERE round_id = ? AND team_id = ?", (round_id, p["team_id"]))]
                for uid in members:
                    if undo:
                        conn.execute("UPDATE scrim_participants SET dq_reason = NULL, dq_public = 0 WHERE round_id = ? AND user_id = ?",
                                     (round_id, uid))
                    else:
                        conn.execute("UPDATE scrim_participants SET dq_reason = ?, dq_public = ?, placement = NULL, replay_placement = NULL "
                                     "WHERE round_id = ? AND user_id = ?", (reason, public, round_id, uid))
                    hit.append(uid)
            _live_lb_cache.pop(round_id, None)
            if undo and r["status"] == "completed":
                rerank_completed_game(conn, r)
            if r["tournament_id"]:
                settle_tournament_if_done(conn, r["tournament_id"])   # z. B. Spielsieg-Prämie zurückbuchen
            conn.commit()
            names = [x["username"] for x in conn.execute(
                f"SELECT username FROM users WHERE id IN ({','.join('?' * len(hit))})", hit)] if hit else []
            return jsonify({"ok": True, "players": names, "undo": undo})
        finally:
            conn.close()


@app.route("/api/admin/matches/<int:round_id>/coverage")
@admin_required
def api_admin_match_coverage(round_id):
    """Wie vollständig ist das Leaderboard? Teams in der Lobby (laut Replay) gegen gewertete
    Teams, Gründe für die Lücken, und ob die Eliminierungen aufgehen."""
    conn = get_db()
    try:
        r = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
        lobby = conn.execute("SELECT epic_id, name, place FROM round_lobby_players WHERE round_id = ? AND source = 'replay'",
                             (round_id,)).fetchall()
        by_place = {}
        for x in lobby:
            by_place.setdefault(x["place"], []).append(x)
        reg = conn.execute(
            "SELECT sp.user_id, sp.team_id, sp.placement, u.username, ec.epic_account_id, ec.display_name "
            "FROM scrim_participants sp JOIN users u ON u.id = sp.user_id "
            "LEFT JOIN epic_connections ec ON ec.user_id = sp.user_id "
            "WHERE sp.round_id = ? AND sp.status = 'accepted'", (round_id,)).fetchall()
        reg_by_epic = {(x["epic_account_id"] or "").lower(): x for x in reg}
        reg_by_name = {epic_name_key(x["display_name"]): x for x in reg if x["display_name"]}
        epic = {x["user_id"]: (x["epic_account_id"] or "").lower() for x in reg}
        excluded = name_only_members_absent(conn, r, epic) | lineup_excluded_teams(conn, r) if lobby else set()
        cats = {"ranked": [], "unregistered": [], "excluded_lineup": [], "registered_unmatched": []}
        for place, members in sorted(by_place.items(), key=lambda kv: (kv[0] is None, kv[0] or 0)):
            hits = [reg_by_epic.get((m["epic_id"] or "").lower()) or reg_by_name.get(epic_name_key(m["name"])) for m in members]
            names = " & ".join(m["name"] for m in members)
            found = [h for h in hits if h]
            if not found:
                cats["unregistered"].append(f"{place}: {names}")
            elif any(h["placement"] is not None for h in found):
                cats["ranked"].append(place)
            elif any(h["team_id"] in excluded for h in found):
                cats["excluded_lineup"].append(f"{place}: {names} ({', '.join(h['username'] for h in found)})")
            else:
                cats["registered_unmatched"].append(f"{place}: {names} ({', '.join(h['username'] for h in found)})")
        el = conn.execute("SELECT eliminated_epic_id, eliminator_epic_id FROM round_eliminations WHERE round_id = ?",
                          (round_id,)).fetchall()
        lobby_ids = {(x["epic_id"] or "").lower() for x in lobby}
        winners = len(by_place.get(1, []))
        return jsonify({
            "lobbyPlayers": len(lobby), "lobbyTeams": len(by_place),
            "rankedTeams": len(cats["ranked"]), "unregisteredTeams": len(cats["unregistered"]),
            "excludedLineup": cats["excluded_lineup"], "registeredUnmatched": cats["registered_unmatched"],
            "unregisteredSample": cats["unregistered"][:60],
            "eliminations": {"stored": len(el), "expectedAtLeast": max(0, len(lobby) - winners),
                             "noKiller": sum(1 for e in el if not e["eliminator_epic_id"]),
                             "self": sum(1 for e in el if e["eliminator_epic_id"] and e["eliminator_epic_id"] == e["eliminated_epic_id"]),
                             "outsideLobby": sum(1 for e in el if (e["eliminated_epic_id"] or "").lower() not in lobby_ids),
                             "distinctEliminated": len({e["eliminated_epic_id"] for e in el})},
            # Jede Epic-ID aus den Eliminierungen: zu welchem ScrimPass-Konto gehört sie, angemeldet?
            "replayAccounts": replay_accounts(conn, round_id, el, reg_by_epic),
        })
    finally:
        conn.close()


@app.route("/api/admin/tournaments/<int:tid>/epic-readiness")
@admin_required
def api_admin_epic_readiness(tid):
    """Vor dem Finale: Haben alle Angemeldeten eine feste Epic-ID (dann werden sie im Replay
    sicher erkannt, egal wie der Name eingetragen ist)? Listet die, bei denen nur der Name feststeht."""
    conn = get_db()
    try:
        games = tournament_games(conn, tid)
        if not games:
            return jsonify({"error": "Turnier nicht gefunden."}), 404
        rows = conn.execute(
            "SELECT u.username, ec.display_name, ec.epic_account_id, t.name AS team FROM scrim_participants sp "
            "JOIN users u ON u.id = sp.user_id LEFT JOIN epic_connections ec ON ec.user_id = sp.user_id "
            "LEFT JOIN teams t ON t.id = sp.team_id WHERE sp.round_id = ? AND sp.status = 'accepted' ORDER BY t.name",
            (games[0]["id"],)).fetchall()
        missing = [{"user": r["username"], "team": r["team"], "epicName": r["display_name"]} for r in rows
                   if not (r["epic_account_id"] and EPIC_ID_RE.match(r["epic_account_id"].lower()))]
        return jsonify({"players": len(rows), "withId": len(rows) - len(missing), "missing": missing})
    finally:
        conn.close()


@app.route("/api/admin/epic-assign", methods=["POST"])
@admin_required
def api_admin_epic_assign():
    """Support: einem nur mit Namen eingetragenen Spieler das Epic-Konto aus einem Replay fest
    zuordnen ({"username", "epicId", "name"}). Wertet seine Turnierspiele danach neu."""
    data = request.get_json(silent=True) or {}
    eid = str(data.get("epicId") or "").strip().lower()
    if not EPIC_ID_RE.match(eid):
        return jsonify({"error": "Ungültige Epic-ID."}), 400
    with _write_lock:
        conn = get_db()
        try:
            u = conn.execute("SELECT id FROM users WHERE username = ? COLLATE NOCASE", ((data.get("username") or "").strip(),)).fetchone()
            if not u:
                return jsonify({"error": "Spieler nicht gefunden."}), 404
            if not fill_epic_account_id(conn, u["id"], eid, (data.get("name") or "").strip() or None, "admin"):
                return jsonify({"error": "Nicht möglich (Konto schon zugeordnet oder bei einem anderen Spieler)."}), 409
            rescore_after_name_change(conn, u["id"], user_recent_tournament_games(conn, u["id"]))
            conn.commit()
            return jsonify({"ok": True})
        finally:
            conn.close()


@app.route("/api/admin/users/streamer", methods=["POST"])
@admin_required
def api_admin_set_streamer():
    """Streamer markieren ({"username", "on"}): kein Werbe-Popup, sein Client verfolgt jedes
    Turnierspiel, sein Zuschauer-Replay zählt wie ein Admin-Upload."""
    data = request.get_json(silent=True) or {}
    conn = get_db()
    try:
        cur = conn.execute("UPDATE users SET is_streamer = ? WHERE username = ? COLLATE NOCASE",
                           (1 if data.get("on", True) else 0, (data.get("username") or "").strip()))
        conn.commit()
        return jsonify({"ok": bool(cur.rowcount)})
    finally:
        conn.close()


@app.route("/api/admin/qualification-history")
@admin_required
def api_admin_qualification_history():
    """Wer bekam "Qualifikation korrigiert" und ist jetzt nicht (mehr) im Finale? Mit Hinweis,
    ob er aus anderen Quali-Tagen abgemeldet worden war und ob er schon entschädigt wurde.
    POST-Variante (?pay=1) zahlt einmalig 2 Tokens Entschädigung."""
    conn = get_db()
    try:
        out = []
        qualified = set()
        for q in conn.execute("SELECT user_ids FROM tournament_qualifications"):
            qualified.update(json.loads(q["user_ids"]))
        for r in conn.execute(
                "SELECT n.user_id, MAX(n.created_at) AS at, u.username FROM notifications n JOIN users u ON u.id = n.user_id "
                "WHERE n.type = 'qualified_revoked' GROUP BY n.user_id").fetchall():
            removed = [x["title"] for x in conn.execute(
                "SELECT title FROM notifications WHERE user_id = ? AND type = 'qualified' AND title LIKE '%Anmeldung entfernt%'",
                (r["user_id"],))]
            paid = conn.execute("SELECT 1 FROM credit_transactions WHERE user_id = ? AND reason = 'qualification_revoked_comp'",
                                (r["user_id"],)).fetchone() is not None
            out.append({"userId": r["user_id"], "user": r["username"], "revokedAt": r["at"],
                        "nowQualified": r["user_id"] in qualified, "removedFrom": removed, "compensated": paid})
        return jsonify({"users": out})
    finally:
        conn.close()


@app.route("/api/admin/qualification-history/compensate", methods=["POST"])
@admin_required
def api_admin_qualification_compensate():
    """Einmalig 2 Tokens für jeden, dessen Finalplatz durch eine Korrektur wegfiel (und der jetzt
    nicht qualifiziert ist) -- mit kurzer Nachricht, dass er wieder Quali-Tage spielen kann."""
    with _write_lock:
        conn = get_db()
        try:
            qualified = set()
            for q in conn.execute("SELECT user_ids FROM tournament_qualifications"):
                qualified.update(json.loads(q["user_ids"]))
            only = {u.strip().lower() for u in ((request.get_json(silent=True) or {}).get("usernames") or []) if u}
            if not only:
                return jsonify({"error": "Bitte die Spieler angeben (usernames)."}), 400
            paid = []
            for r in conn.execute("SELECT DISTINCT n.user_id, u.username FROM notifications n JOIN users u ON u.id = n.user_id "
                                  "WHERE n.type = 'qualified_revoked'").fetchall():
                uid = r["user_id"]
                if (r["username"] or "").lower() not in only:
                    continue
                if uid in qualified or conn.execute(
                        "SELECT 1 FROM credit_transactions WHERE user_id = ? AND reason = 'qualification_revoked_comp'",
                        (uid,)).fetchone():
                    continue
                add_credits(conn, uid, 2, "qualification_revoked_comp", None)
                create_notification(conn, uid, "welcome", "🎁 2 Tokens als Entschädigung",
                                    "Sorry für den Hin-und-Her beim Finalplatz – du kannst dich wieder für Quali-Tage anmelden.")
                paid.append(uid)
            conn.commit()
            return jsonify({"ok": True, "paid": len(paid)})
        finally:
            conn.close()


@app.route("/api/admin/balance")
@admin_required
def api_admin_balance():
    """Bilanz: Tokens im Umlauf (je Topf), Guthaben, Auszahlungen, Einnahmen aus Plänen und
    woher Tokens kamen bzw. wohin sie gingen (gesamt und letzte 7 Tage). 1 Token = 1 Euro."""
    conn = get_db()
    try:
        u = conn.execute(
            "SELECT COALESCE(SUM(credits),0) AS paid, COALESCE(SUM(free_credits),0) AS free, "
            "COALESCE(SUM(welcome_credits),0) AS welcome, COALESCE(SUM(welcome_frozen),0) AS frozen, "
            "COALESCE(SUM(guthaben_cents),0) AS guthaben, COUNT(*) AS users, "
            "SUM(CASE WHEN credits > 0 THEN 1 ELSE 0 END) AS holders FROM users").fetchone()
        payouts = {r["status"]: {"count": r["c"], "cents": r["s"]} for r in conn.execute(
            "SELECT status, COUNT(*) AS c, COALESCE(SUM(amount_cents),0) AS s FROM payout_requests GROUP BY status")}
        plans = []
        revenue = 0
        admins = tuple(ADMIN_USER_IDS) or ("",)
        for r in conn.execute(f"SELECT plan_key, COUNT(*) AS c FROM user_plans WHERE stripe_session_id IS NOT NULL "
                              f"AND stripe_session_id NOT LIKE 'guthaben\\_%' ESCAPE '\\' AND refunded_at IS NULL "
                              f"AND user_id NOT IN ({','.join('?' * len(admins))}) GROUP BY plan_key", admins):
            price = (PLANS.get(r["plan_key"]) or {}).get("price_cents", 0)
            revenue += price * r["c"]
            plans.append({"plan": r["plan_key"], "count": r["c"], "cents": price * r["c"]})
        week = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
        flows = [{"reason": r["reason"], "type": r["credit_type"], "in": r["pin"], "out": r["pout"], "in7": r["in7"], "out7": r["out7"]}
                 for r in conn.execute(
                     "SELECT reason, credit_type, SUM(CASE WHEN amount > 0 THEN amount ELSE 0 END) AS pin, "
                     "SUM(CASE WHEN amount < 0 THEN -amount ELSE 0 END) AS pout, "
                     "SUM(CASE WHEN amount > 0 AND created_at >= ? THEN amount ELSE 0 END) AS in7, "
                     "SUM(CASE WHEN amount < 0 AND created_at >= ? THEN -amount ELSE 0 END) AS out7 "
                     "FROM credit_transactions GROUP BY reason, credit_type ORDER BY pin + pout DESC", (week, week))]
        # Wer hat wie viele auszahlbare Tokens? Genaue Anzahl (nicht gerundet), über 20 zusammengefasst.
        # Nur Tokens -- umgetauschtes Guthaben steht extra (guthabenCents).
        exact, over = {}, 0
        for r in conn.execute("SELECT credits AS v, COUNT(*) AS n FROM users WHERE credits > 0 GROUP BY credits"):
            if r["v"] > 20:
                over += r["n"]
            else:
                exact[r["v"]] = r["n"]
        holders = [{"label": f"{v}", "count": n} for v, n in sorted(exact.items())] + \
            ([{"label": "> 20", "count": over}] if over else [])
        return jsonify({
            "holders": holders,
            "tokens": {"paid": u["paid"], "free": u["free"], "welcome": u["welcome"], "frozen": u["frozen"],
                       "holders": u["holders"], "users": u["users"]},
            "guthabenCents": u["guthaben"], "payouts": payouts, "plans": plans, "revenueCents": revenue,
            "flows": flows,
        })
    finally:
        conn.close()


@app.route("/api/admin/balance/holders")
@admin_required
def api_admin_balance_holders():
    """Bilanz: wer hat genau N auszahlbare Tokens (?credits=N, "> 20" = over) und woher kommen sie."""
    raw = (request.args.get("credits") or "").strip()
    conn = get_db()
    try:
        if raw.startswith(">"):
            users = conn.execute("SELECT id, username, credits FROM users WHERE credits > 20 ORDER BY credits DESC").fetchall()
        else:
            users = conn.execute("SELECT id, username, credits FROM users WHERE credits = ? ORDER BY username",
                                 (int(raw or 0),)).fetchall()
        out = []
        for u in users[:200]:
            srcs = []
            for t in conn.execute("SELECT amount, reason, meta, created_at FROM credit_transactions "
                                  "WHERE user_id = ? AND credit_type = 'paid' AND amount != 0 ORDER BY id DESC LIMIT 30",
                                  (u["id"],)).fetchall():
                meta = t["meta"] or ""
                title = GAIN_REASONS.get(t["reason"]) or BALANCE_REASON_LABEL.get(t["reason"], t["reason"])
                try:
                    if meta.startswith("tg") and meta[2:].isdigit():
                        g = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (int(meta[2:]),)).fetchone()
                        title = (round_display_name(g) + " · Spielsieg") if g else title
                    elif meta.startswith("t") and meta[1:].isdigit():
                        tr = conn.execute("SELECT title FROM tournaments WHERE id = ?", (int(meta[1:]),)).fetchone()
                        title = (tr["title"] if tr else None) or title
                    elif meta.isdigit() and t["reason"] in ("match_reward", "entry_fee", "entry_refund", "qualifier_bonus"):
                        g = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (int(meta),)).fetchone()
                        if g:
                            title = f"{title}: {round_display_name(g)} (#{g['id']})"
                except Exception:
                    pass
                srcs.append({"amount": t["amount"], "title": title, "at": t["created_at"]})
            out.append({"userId": u["id"], "username": u["username"], "credits": u["credits"], "sources": srcs})
        return jsonify({"players": out})
    finally:
        conn.close()


BALANCE_REASON_LABEL = {"entry_fee": "Startgebühr", "entry_refund": "Startgebühr erstattet", "convert": "In Guthaben umgewandelt",
                        "manual_conversion": "In Guthaben umgewandelt", "guthaben_back": "Guthaben zurück in Tokens",
                        "qualifier_bonus_undo": "Quali-Prämie zurückgezogen", "plan_purchase": "Angebot gekauft",
                        "admin_cleanup": "Admin-Korrektur", "admin_adjust": "Admin-Korrektur"}


@app.route("/api/admin/guthaben", methods=["GET", "POST"])
@admin_required
def api_admin_guthaben():
    """GET: wer hat umgetauschtes, noch nicht ausgezahltes Guthaben. POST {"userIds": [...]}:
    dieses Guthaben still auf 0 setzen (gebucht als 'admin_cleanup', keine Benachrichtigung)."""
    conn = get_db()
    try:
        rows = conn.execute("SELECT id, username, guthaben_cents, credits FROM users WHERE guthaben_cents != 0 OR credits < 0 "
                            "ORDER BY guthaben_cents DESC").fetchall()
        if request.method == "POST":
            body = request.get_json(silent=True) or {}
            ids = set(body.get("userIds") or [])
            to_tokens = bool(body.get("toTokens"))
            for r in rows:
                if r["id"] in ids and r["guthaben_cents"] > 0:
                    if to_tokens:
                        # Zurück in auszahlbare Tokens (1 € = 1 Token, Cent-Rest entfällt)
                        add_credits(conn, r["id"], r["guthaben_cents"] // 100, "guthaben_back", None)
                    add_guthaben_cents(conn, r["id"], -r["guthaben_cents"],
                                       "guthaben_back" if to_tokens else "admin_cleanup", None)
            conn.commit()
            rows = conn.execute("SELECT id, username, guthaben_cents, credits FROM users WHERE guthaben_cents != 0 "
                                "OR credits < 0").fetchall()
        return jsonify({"holders": [{"userId": r["id"], "username": r["username"], "cents": r["guthaben_cents"],
                                     "credits": r["credits"]} for r in rows]})
    finally:
        conn.close()


@app.route("/api/admin/money-audit", methods=["GET", "POST"])
@admin_required
def api_admin_money_audit():
    """Geld-Prüfung: Stimmen Tokens/Guthaben jedes Spielers mit seinen Buchungen überein? Wer steht im
    Minus? Wie viel ist insgesamt auszahlbar? POST {"fixNegatives": true}: negative Tokens mit Guthaben
    verrechnen, ein danach verbleibendes Minus auf 0 setzen (gebucht als 'admin_cleanup')."""
    conn = get_db()
    try:
        if request.method == "POST" and (request.get_json(silent=True) or {}).get("fixNegatives"):
            with _write_lock:
                for u in conn.execute("SELECT id, credits, guthaben_cents FROM users WHERE credits < 0").fetchall():
                    need = -u["credits"]
                    take = min(need * 100, max(u["guthaben_cents"], 0)) // 100
                    if take:
                        add_guthaben_cents(conn, u["id"], -take * 100, "guthaben_back", "minus")
                        add_credits(conn, u["id"], take, "guthaben_back", "minus")
                    left = need - take
                    if left:
                        add_credits(conn, u["id"], left, "admin_cleanup", "minus")
                conn.commit()
        tok_mis = [dict(r) for r in conn.execute(
            "SELECT u.id, u.username, u.credits, COALESCE(SUM(t.amount),0) AS ledger FROM users u "
            "LEFT JOIN credit_transactions t ON t.user_id = u.id AND t.credit_type = 'paid' "
            "GROUP BY u.id HAVING u.credits != COALESCE(SUM(t.amount),0)").fetchall()]
        gut_mis = [dict(r) for r in conn.execute(
            "SELECT u.id, u.username, u.guthaben_cents, COALESCE(SUM(g.amount_cents),0) AS ledger FROM users u "
            "LEFT JOIN guthaben_transactions g ON g.user_id = u.id "
            "GROUP BY u.id HAVING u.guthaben_cents != COALESCE(SUM(g.amount_cents),0)").fetchall()]
        neg = [dict(r) for r in conn.execute(
            "SELECT id, username, credits, guthaben_cents FROM users WHERE credits < 0 OR guthaben_cents < 0").fetchall()]
        tot = conn.execute("SELECT COALESCE(SUM(CASE WHEN credits > 0 THEN credits ELSE 0 END),0) AS tokens, "
                           "COALESCE(SUM(guthaben_cents),0) AS guthaben FROM users").fetchone()
        pay = {r["status"]: {"count": r["c"], "cents": r["s"], "fees": r["f"]} for r in conn.execute(
            "SELECT status, COUNT(*) AS c, COALESCE(SUM(amount_cents),0) AS s, COALESCE(SUM(fee_cents),0) AS f "
            "FROM payout_requests GROUP BY status")}
        small_conv = [dict(r) for r in conn.execute(
            "SELECT u.username, t.amount, t.created_at FROM credit_transactions t JOIN users u ON u.id = t.user_id "
            "WHERE t.reason = 'manual_conversion' AND t.amount > -10 ORDER BY t.id").fetchall()]
        return jsonify({"tokenMismatch": tok_mis, "guthabenMismatch": gut_mis, "negative": neg,
                        "tokensPositive": tot["tokens"], "guthabenCents": tot["guthaben"], "payouts": pay,
                        "smallConversions": small_conv})
    finally:
        conn.close()


@app.route("/api/admin/balance/transactions")
@admin_required
def api_admin_balance_transactions():
    """Einzelbuchungen zu einem Grund (Bilanz-Detail): ?reason=...&type=... -- mit Runde und Status."""
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT t.user_id, t.amount, t.reason, t.meta, t.credit_type, t.created_at, u.username, "
            "r.title, r.status AS round_status, r.starts_at FROM credit_transactions t LEFT JOIN users u ON u.id = t.user_id "
            "LEFT JOIN scrim_rounds r ON CAST(r.id AS TEXT) = t.meta "
            "WHERE t.reason LIKE ? AND (? = '' OR t.credit_type = ?) ORDER BY t.id DESC LIMIT 200",
            (request.args.get("reason") or "%", request.args.get("type") or "", request.args.get("type") or "")).fetchall()
        plans = conn.execute("SELECT p.id, p.plan_key, p.purchased_at, p.refunded_at, u.username FROM user_plans p "
                             "LEFT JOIN users u ON u.id = p.user_id WHERE p.stripe_session_id IS NOT NULL ORDER BY p.id").fetchall()
        return jsonify({"rows": [dict(r) for r in rows], "plans": [dict(r) for r in plans]})
    finally:
        conn.close()


@app.route("/api/admin/qualifier-bonus/audit", methods=["GET", "POST"])
@admin_required
def api_admin_qualifier_bonus_audit():
    """Prüft über ALLE Buchungen, dass niemand netto mehr als einmal QUALIFIER_BONUS bekommen
    hat (Prämie minus Rückbuchungen). POST: zu viel Gezahltes zurückbuchen (höchstens so viel,
    wie noch da ist)."""
    with _write_lock:
        conn = get_db()
        try:
            rows = conn.execute(
                "SELECT t.user_id, u.username, SUM(t.amount) AS net, SUM(t.reason = 'qualifier_bonus') AS grants "
                "FROM credit_transactions t JOIN users u ON u.id = t.user_id "
                "WHERE t.reason IN ('qualifier_bonus', 'qualifier_bonus_undo') GROUP BY t.user_id").fetchall()
            over = [{"userId": r["user_id"], "username": r["username"], "net": r["net"], "grants": r["grants"]}
                    for r in rows if (r["net"] or 0) > QUALIFIER_BONUS]
            fixed = 0
            if request.method == "POST":
                for o in over:
                    take = min(o["net"] - QUALIFIER_BONUS, max(get_credits(conn, o["userId"]), 0))
                    if take:
                        add_credits(conn, o["userId"], -take, "qualifier_bonus_undo", "audit")
                        fixed += 1
                conn.commit()
            return jsonify({"users": len(rows), "netTotal": sum(r["net"] or 0 for r in rows),
                            "overpaid": over, "fixed": fixed})
        finally:
            conn.close()


@app.route("/api/admin/qualifier-bonus/revoke-early", methods=["POST"])
@admin_required
def api_admin_qualifier_bonus_revoke_early():
    """Korrektur: Die Quali-Prämie für Spiele vor QUALIFIER_BONUS_FROM war nur für Finalisten gedacht.
    Allen anderen werden die 2 Tokens wieder abgezogen (höchstens so viel, wie noch da ist); sie
    bekommen sie beim nächsten Quali-Spiel. Die ursprüngliche Benachrichtigung wird entfernt; wer
    sie schon gelesen hatte, bekommt eine kurze Korrektur."""
    with _write_lock:
        conn = get_db()
        try:
            finalists = set()
            for q in conn.execute("SELECT user_ids FROM tournament_qualifications"):
                finalists.update(json.loads(q["user_ids"]))
            rows = conn.execute(
                "SELECT t.user_id, t.amount FROM credit_transactions t JOIN scrim_rounds r ON CAST(r.id AS TEXT) = t.meta "
                "WHERE t.reason = 'qualifier_bonus' AND r.starts_at < ?", (QUALIFIER_BONUS_FROM,)).fetchall()
            undone = 0
            for r in rows:
                uid = r["user_id"]
                if uid in finalists or conn.execute(
                        "SELECT 1 FROM credit_transactions WHERE user_id = ? AND reason = 'qualifier_bonus_undo'", (uid,)).fetchone():
                    continue
                have = get_credits(conn, uid)
                take = min(r["amount"], max(have, 0))
                if take:
                    add_credits(conn, uid, -take, "qualifier_bonus_undo", None)
                else:
                    conn.execute("INSERT INTO credit_transactions (user_id, amount, reason, meta, credit_type) "
                                 "VALUES (?, 0, 'qualifier_bonus_undo', NULL, 'paid')", (uid,))
                conn.execute("UPDATE users SET qualifier_bonus_at = NULL WHERE id = ?", (uid,))
                seen = conn.execute("SELECT 1 FROM notifications WHERE user_id = ? AND title LIKE '%für deine Quali-Teilnahme' "
                                    "AND read_at IS NOT NULL", (uid,)).fetchone()
                conn.execute("DELETE FROM notifications WHERE user_id = ? AND title LIKE '%für deine Quali-Teilnahme'", (uid,))
                if seen:
                    create_notification(conn, uid, "welcome", "Korrektur: Quali-Prämie",
                                        "Die 2 Tokens gibt es ab deinem nächsten Quali-Spiel – sorry für das Versehen.")
                undone += 1
            conn.commit()
            return jsonify({"ok": True, "undone": undone})
        finally:
            conn.close()


@app.route("/api/admin/plans/<int:plan_id>/refunded", methods=["POST"])
@admin_required
def api_admin_plan_refunded(plan_id):
    """Plan-Kauf als storniert/erstattet markieren (zählt nicht mehr zu den Einnahmen)."""
    conn = get_db()
    try:
        cur = conn.execute("UPDATE user_plans SET refunded_at = COALESCE(refunded_at, ?) WHERE id = ?", (now_iso(), plan_id))
        conn.commit()
        return jsonify({"ok": bool(cur.rowcount)})
    finally:
        conn.close()


@app.route("/api/admin/replay-reader-check")
@admin_required
def api_admin_replay_reader_check():
    """Läuft der Replay-Leser auf diesem Server? (ohne Datei aufgerufen: Fehlermeldung + Code 1)"""
    if not REPLAY_READER_BIN.exists():
        return jsonify({"ok": False, "error": "nicht vorhanden", "path": str(REPLAY_READER_BIN)})
    upload_id = request.args.get("upload", type=int)
    if upload_id:
        # Echter Test mit einem gespeicherten Web-Upload: Laufzeit, Speicher, gelesene Spieler.
        conn = get_db()
        row = conn.execute("SELECT stored_path FROM manual_replay_uploads WHERE id = ?", (upload_id,)).fetchone()
        conn.close()
        path = MANUAL_REPLAYS_DIR / row["stored_path"] if row else None
        if not path or not path.exists():
            return jsonify({"ok": False, "error": "Upload-Datei nicht vorhanden"})
        import resource
        t0 = time.monotonic()
        try:
            r = subprocess.run([str(REPLAY_READER_BIN), str(path)], capture_output=True, text=True,
                               timeout=REPLAY_PLAYERS_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired) as e:
            return jsonify({"ok": False, "error": str(e), "seconds": round(time.monotonic() - t0, 1)})
        peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss  # KB (Linux)
        try:
            players = json.loads(r.stdout).get("players") or []
        except ValueError:
            players = []
        return jsonify({"ok": r.returncode == 0 and bool(players), "code": r.returncode,
                        "seconds": round(time.monotonic() - t0, 1), "peakMB": round(peak / 1024),
                        "players": len(players), "withPlace": sum(1 for p in players if p.get("place")),
                        "fileMB": round(path.stat().st_size / 2**20, 1), "stderr": (r.stderr or "")[:300]})
    try:
        r = subprocess.run([str(REPLAY_READER_BIN)], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return jsonify({"ok": False, "error": str(e)})
    return jsonify({"ok": r.returncode == 1 and "Dateipfad" in (r.stderr or ""), "code": r.returncode,
                    "stderr": (r.stderr or "")[:300]})


@app.route("/api/admin/matches/<int:round_id>/reopen", methods=["POST"])
@admin_required
def api_admin_match_reopen(round_id):
    """Ein (z. B. mit einem falsch zugeordneten Replay) abgeschlossenes Turnierspiel wieder
    öffnen: Ergebnisse und Replay-Auswertung verwerfen, Finalplätze neu berechnen. Nur für
    Spiele ohne Preisgeld und solange das Finale noch nicht begonnen hat."""
    with _write_lock:
        conn = get_db()
        try:
            r = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
            if not r or not r["tournament_id"] or r["status"] != "completed":
                return jsonify({"error": "Nur ein abgeschlossenes Turnierspiel kann wieder geöffnet werden."}), 400
            if conn.execute("SELECT 1 FROM scrim_participants WHERE round_id = ? AND COALESCE(credits_won, 0) > 0",
                            (round_id,)).fetchone():
                return jsonify({"error": "In diesem Spiel wurde Preisgeld ausgezahlt -- bitte über die Ergebnisse korrigieren."}), 400
            clear_round_replay(conn, round_id)
            conn.execute("UPDATE scrim_participants SET placement = NULL, auto_reported = 0 WHERE round_id = ?", (round_id,))
            conn.execute("UPDATE scrim_rounds SET status = 'open', completed_at = NULL, finished_at = NULL, "
                         "lobby_session_id = CASE WHEN lobby_session_id = 'admin-replay' THEN NULL ELSE lobby_session_id END "
                         "WHERE id = ?", (round_id,))
            trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (r["tournament_id"],)).fetchone()
            if trow and trow["format"] == "qualifier":
                process_qualifier(conn, trow)
            _live_lb_cache.pop(round_id, None)
            conn.commit()
            return jsonify({"ok": True})
        finally:
            conn.close()


@app.route("/api/admin/matches/<int:round_id>/epic-overlap", methods=["POST"])
@admin_required
def api_admin_epic_overlap(round_id):
    """Diagnose: welche angemeldeten Spieler kommen mit ihrer hinterlegten Epic-ID in einer
    Liste von Replay-IDs vor? {"ids": [...]}"""
    ids = {str(i).lower() for i in ((request.get_json(silent=True) or {}).get("ids") or [])}
    conn = get_db()
    rows = conn.execute(
        "SELECT sp.user_id, sp.team_id, u.username, ec.epic_account_id, ec.display_name, ec.source, ec.verified_at "
        "FROM scrim_participants sp LEFT JOIN users u ON u.id = sp.user_id "
        "LEFT JOIN epic_connections ec ON ec.user_id = sp.user_id "
        "WHERE sp.round_id = ? AND sp.status = 'accepted'", (round_id,)).fetchall()
    conn.close()
    out = {"participants": len(rows), "withId": 0, "validFormat": 0, "matched": [], "bySource": {}}
    for r in rows:
        eid = (r["epic_account_id"] or "").lower()
        if not eid:
            continue
        out["withId"] += 1
        ok = bool(EPIC_ID_RE.match(eid))
        out["validFormat"] += ok
        src = r["source"] or "?"
        b = out["bySource"].setdefault(src, {"n": 0, "matched": 0, "verified": 0})
        b["n"] += 1
        b["verified"] += bool(r["verified_at"])
        if eid in ids:
            b["matched"] += 1
            out["matched"].append({"user": r["username"], "epic": r["display_name"], "source": src})
    return jsonify(out)


@app.route("/api/admin/client-stats")
@admin_required
def api_admin_client_stats():
    """SP-Client-Nutzung: wie viele Clients verbunden sind, wie viele gerade laufen
    (der Client meldet sich jede Minute), Versionen -- und je offener Runde, wie viele
    Angemeldete den Client für die Runde aktiviert haben bzw. eine Lobby gemeldet haben."""
    conn = get_db()
    now = datetime.now(timezone.utc)
    ts = lambda d: (now - d).strftime("%Y-%m-%d %H:%M:%S")
    count = lambda q, *a: conn.execute(q, a).fetchone()["c"]
    out = {
        "connected": count("SELECT COUNT(*) AS c FROM client_tokens"),
        "runningNow": count("SELECT COUNT(*) AS c FROM client_tokens WHERE last_used_at >= ?", ts(timedelta(minutes=5))),
        "activeToday": count("SELECT COUNT(*) AS c FROM client_tokens WHERE last_used_at >= ?", ts(timedelta(hours=24))),
        "active7Days": count("SELECT COUNT(*) AS c FROM client_tokens WHERE last_used_at >= ?", ts(timedelta(days=7))),
        "versions": {r["v"] or "?": r["c"] for r in conn.execute(
            "SELECT client_version AS v, COUNT(*) AS c FROM client_tokens WHERE last_used_at >= ? GROUP BY client_version",
            (ts(timedelta(days=7)),)).fetchall()},
        "rounds": [],
    }
    for r in conn.execute("SELECT * FROM scrim_rounds WHERE status = 'open' AND starts_at <= ? ORDER BY starts_at",
                          ((now + timedelta(hours=3)).strftime("%Y-%m-%d %H:%M:%S"),)).fetchall():
        out["rounds"].append({
            "id": r["id"], "title": round_display_name(r), "startsAt": r["starts_at"],
            "players": count("SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ? AND status = 'accepted'", r["id"]),
            "clientActivated": count("SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ? AND status = 'accepted' "
                                     "AND checked_in_at IS NOT NULL", r["id"]),
            "clientRunningNow": count("SELECT COUNT(DISTINCT sp.user_id) AS c FROM scrim_participants sp JOIN client_tokens ct "
                                      "ON ct.user_id = sp.user_id WHERE sp.round_id = ? AND sp.status = 'accepted' "
                                      "AND ct.last_used_at >= ?", r["id"], ts(timedelta(minutes=5))),
            "lobbyReports": count("SELECT COUNT(DISTINCT user_id) AS c FROM client_match_sessions WHERE event_key = ? "
                                  "AND session_id = COALESCE(?, session_id)", event_key_of(r), r["lobby_session_id"]),
            "replays": count("SELECT COUNT(*) AS c FROM round_eliminations WHERE round_id = ?", r["id"]),
        })
    conn.close()
    return jsonify(out)


@app.route("/api/admin/recent-users")
@admin_required
def api_admin_recent_users():
    """Weitere Konten für die Liste "Neueste Konten" (blättern)."""
    try:
        offset = max(0, int(request.args.get("offset", 0)))
        limit = min(100, max(1, int(request.args.get("limit", 25))))
    except ValueError:
        return jsonify({"error": "Ungültige Angabe."}), 400
    conn = get_db()
    users = recent_users(conn, offset, limit + 1)
    conn.close()
    return jsonify({"users": users[:limit], "hasMore": len(users) > limit})


@app.route("/api/admin/welcome-offers")
@admin_required
def api_admin_welcome_offers():
    """Wer hat das Willkommensangebot bekommen (2 Freunde eingeladen + Epic
    verknüpft -> WELCOME_BONUS Tokens)? Je Spieler: wann, über welche Freunde, wie
    viele Willkommens-Tokens noch übrig bzw. eingefroren sind und wie weit die
    Freischaltung ist (WELCOME_PLAN_ROUNDS_NEEDED Runden mit Plan-Tokens)."""
    conn = get_db()
    rows = conn.execute(
        "SELECT id, username, welcome_granted_at, welcome_unlocked_at, welcome_credits, welcome_frozen "
        "FROM users WHERE welcome_granted_at IS NOT NULL ORDER BY welcome_granted_at DESC"
    ).fetchall()
    players = []
    for r in rows:
        friends = [f["username"] or "–" for f in conn.execute(
            "SELECT username FROM users WHERE referred_by = ? ORDER BY created_at ASC", (r["id"],)).fetchall()]
        released = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM credit_transactions WHERE user_id = ? AND reason = 'welcome_unlocked'",
            (r["id"],)).fetchone()[0]
        players.append({
            "userId": r["id"],
            "username": r["username"] or "–",
            "grantedAt": r["welcome_granted_at"],
            "unlockedAt": r["welcome_unlocked_at"],
            "friends": friends,
            "tokensLeft": r["welcome_credits"] or 0,
            "frozenWinnings": r["welcome_frozen"] or 0,
            "released": released,
            "planRounds": min(count_welcome_plan_rounds(conn, r["id"]), WELCOME_PLAN_ROUNDS_NEEDED),
        })
    # fast geschafft: genug Freunde, aber noch kein Epic-Konto (dann gibt es den Bonus noch nicht)
    waiting = conn.execute(
        "SELECT COUNT(*) FROM users u WHERE u.welcome_granted_at IS NULL "
        "AND (SELECT COUNT(*) FROM users f WHERE f.referred_by = u.id) >= ? "
        "AND NOT EXISTS (SELECT 1 FROM epic_connections e WHERE e.user_id = u.id)",
        (WELCOME_FRIENDS_NEEDED,)).fetchone()[0]
    conn.close()
    return jsonify({
        "bonus": WELCOME_BONUS,
        "friendsNeeded": WELCOME_FRIENDS_NEEDED,
        "planRoundsNeeded": WELCOME_PLAN_ROUNDS_NEEDED,
        "granted": len(players),
        "unlocked": sum(1 for p in players if p["unlockedAt"]),
        "tokensGranted": len(players) * WELCOME_BONUS,
        "tokensLeft": sum(p["tokensLeft"] for p in players),
        "frozenWinnings": sum(p["frozenWinnings"] for p in players),
        "released": sum(p["released"] for p in players),
        "waitingForEpic": waiting,
        "players": players,
    })


def tournament_fields(data, current=None):
    """Turnier-Felder aus dem Admin-Formular. Fehlt ein Feld beim Bearbeiten,
    bleibt der bisherige Wert. ValueError bei ungültigen Angaben."""
    def keep(key, col):
        return key not in data and current is not None, (current[col] if current is not None else None)

    unchanged, old = keep("title", "title")
    title = old if unchanged else ((data.get("title") or "").strip()[:80] or None)
    unchanged, old = keep("prizeBreakdown", "prize_json")
    if unchanged:
        prize_json = old
    else:
        table = parse_prize_input(data.get("prizeBreakdown"))
        prize_json = json.dumps({str(k): v for k, v in table.items()}) if table else None
    unchanged, old = keep("reservedSlots", "reserved_slots")
    reserved = (old or 0) if unchanged else int(data.get("reservedSlots") or 0)
    if reserved < 0:
        raise ValueError("reserved")
    unchanged, old = keep("registrationClosesAt", "registration_closes_at")
    if unchanged:
        closes = old
    else:
        closes = (data.get("registrationClosesAt") or "").strip() or None
        if closes:
            parse_iso(closes)
    unchanged, old = keep("registrationOpensAt", "registration_opens_at")
    if unchanged:
        opens = old
    else:
        opens = (data.get("registrationOpensAt") or "").strip() or None
        if opens:
            parse_iso(opens)
    return {"title": title, "prize_json": prize_json, "reserved_slots": reserved, "registration_closes_at": closes,
            "registration_opens_at": opens}


def admin_tournament_info(row):
    token = row["invite_token"]
    base = PUBLIC_BASE_URL or request.host_url.rstrip("/")
    return {
        "title": row["title"],
        "prizeBreakdown": round_prize_table(row) if row["prize_json"] else None,
        "reservedSlots": row["reserved_slots"],
        "registrationClosesAt": row["registration_closes_at"],
        "registrationOpensAt": registration_opens_at(row),
        "inviteLink": f"{base}/einladung/{token}" if token and row["reserved_slots"] else None,
        "publicLink": f"{base}/?round={row['id']}",
        "tournamentId": row["tournament_id"], "gameNo": row["game_no"],
        "replayComplete": bool(row["replay_complete"]), "replayTotalPlayers": row["replay_total_players"],
    }


@app.route("/api/admin/matches", methods=["POST"])
@admin_required
def api_admin_matches_create():
    data = request.get_json(silent=True) or {}

    def number(key, default):
        # Nur ein fehlendes/leeres Feld bekommt den Standardwert -- eine
        # eingegebene 0 (z. B. 0 Tokens Teilnahme) bleibt 0.
        value = data.get(key)
        return default if value in (None, "") else int(value)

    try:
        starts_at = (data.get("startsAt") or "").strip()
        parse_iso(starts_at)
        team_size = number("teamSize", 1)
        reload = parse_game_mode(data.get("gameMode"))
        max_input = number("maxPlayers", lobby_max(reload))
        min_players = number("minPlayers", 65)
        entry_fee = number("entryFee", 2)
        tour = tournament_fields(data)
    except (ValueError, TypeError):
        return jsonify({"error": "Ungültige Eingabe (Startzeit, Zahlen, Preisverteilung oder Anmeldeschluss)."}), 400
    if team_size not in (1, 2, 3):
        return jsonify({"error": "Ungültige Team-Größe."}), 400
    mode = (data.get("mode") or "").strip() or mode_label(team_size, reload)
    region = (data.get("region") or "").strip() or "EU"
    max_players = normalize_max_players(max_input, team_size, reload)
    if entry_fee < 0 or max_players < 2 or not (1 <= min_players <= max_players):
        return jsonify({"error": "Werte prüfen: Gebühr ≥ 0, max. Spieler ≥ 2, Mindestteilnehmer zwischen 1 und max. Spieler."}), 400

    if tour["reserved_slots"] >= max_players:
        return jsonify({"error": "Reservierte Plätze müssen weniger als max. Spieler sein."}), 400
    if parse_iso(starts_at) <= datetime.now(timezone.utc):
        return jsonify({"error": "Die Startzeit liegt in der Vergangenheit – bitte eine Zeit in der Zukunft wählen."}), 400

    if entry_fee > 0:
        tour["registration_opens_at"] = None     # Runden mit Einsatz: Anmeldung immer sofort offen
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO scrim_rounds (mode, region, starts_at, max_players, min_players, entry_fee, team_size, "
        "title, prize_json, reserved_slots, invite_token, registration_closes_at, reload, registration_opens_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (mode, region, starts_at, max_players, min_players, entry_fee, team_size,
         tour["title"], tour["prize_json"], tour["reserved_slots"],
         secrets.token_urlsafe(9) if tour["reserved_slots"] else None, tour["registration_closes_at"],
         1 if reload else 0, tour["registration_opens_at"]),
    )
    conn.commit()
    round_id = cur.lastrowid
    row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    conn.close()
    return jsonify({"ok": True, "id": round_id, "mode": mode, "region": region, "startsAt": starts_at,
                    "teamSize": team_size, "reload": reload, "maxPlayers": max_players, "minPlayers": min_players,
                    "entryFee": entry_fee, **admin_tournament_info(row)})


@app.route("/api/admin/matches/<int:round_id>/delete", methods=["POST"])
@admin_required
def api_admin_matches_delete(round_id):
    """Runde endgültig löschen. Offene Runde: alle bezahlten Teilnahmegebühren
    werden erstattet und die Angemeldeten benachrichtigt. Abgeschlossene Runde:
    bereits ausgezahlte Preise bleiben bei den Spielern, nur die Runde selbst
    (Teilnehmer, Ergebnisse, Uploads) verschwindet."""
    conn = get_db()
    r = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not r:
        conn.close()
        return jsonify({"error": "Runde nicht gefunden."}), 404
    # Ein Mehrspiel-Turnier wird als Ganzes gelöscht (eine Anmeldung gilt für alle
    # Spiele) -- einzelne Spiele herauszulöschen ließe verwaiste Reste zurück.
    rounds = tournament_games(conn, r["tournament_id"]) if r["tournament_id"] else [r]
    # Vorher in den Papierkorb: alle Einstellungen und Anmeldungen, damit sich das
    # Löschen im Admin-Center rückgängig machen lässt.
    archive_rounds(conn, rounds)
    participants, refunded, files = set(), set(), []
    for g in rounds:
        gid = g["id"]
        members = {row["user_id"] for row in conn.execute(
            "SELECT user_id FROM scrim_participants WHERE round_id = ?", (gid,)).fetchall()}
        participants |= members
        if g["status"] == "open":
            back = refund_round_entries(conn, gid)
            refunded |= back
        files += [row["stored_path"] for row in conn.execute(
            "SELECT stored_path FROM manual_replay_uploads WHERE round_id = ?", (gid,)).fetchall()]
    if any(g["status"] == "open" for g in rounds):
        name = round_display_name(r, with_game=False)
        open_members = set()
        for g in rounds:
            if g["status"] == "open":
                open_members |= {row["user_id"] for row in conn.execute(
                    "SELECT user_id FROM scrim_participants WHERE round_id = ?", (g["id"],)).fetchall()}
        postponed = bool((request.get_json(silent=True) or {}).get("postponed"))
        for uid in open_members | refunded:
            if postponed:
                # Nur ausgeblendet (Papierkorb), neuer Termin folgt: beim Wiederherstellen
                # sind alle automatisch wieder angemeldet und bekommen den neuen Termin.
                create_notification(
                    conn, uid, "round_cancelled", f"{name} wird verschoben",
                    "Neuer Termin folgt – du wirst automatisch wieder angemeldet."
                    + (" Gebühr erstattet." if uid in refunded else ""),
                )
                continue
            create_notification(
                conn, uid, "round_cancelled", f"{name} wurde abgesagt",
                "Deine Teilnahmegebühr wurde dir zurückerstattet." if uid in refunded else None,
            )
    for g in rounds:
        gid = g["id"]
        for table in ("scrim_participants", "manual_replay_uploads", "round_problem_reports",
                      "round_eliminations", "round_reminders_sent", "cancelled_entries"):
            conn.execute(f"DELETE FROM {table} WHERE round_id = ?", (gid,))
        conn.execute("DELETE FROM snipe_unlocks WHERE kind = 'round_players' AND target = ?", (str(gid),))
        conn.execute("DELETE FROM scrim_rounds WHERE id = ?", (gid,))
    if r["tournament_id"]:
        conn.execute("DELETE FROM tournament_awards WHERE tournament_id = ?", (r["tournament_id"],))
        conn.execute("DELETE FROM tournaments WHERE id = ?", (r["tournament_id"],))
        # Verknüpfungen zu Qualifiern/Finale lösen (die Qualifikationen selbst bleiben beim Qualifier).
        conn.execute("UPDATE tournaments SET final_id = NULL WHERE final_id = ?", (r["tournament_id"],))
        conn.execute("UPDATE tournament_qualifications SET final_id = NULL, registered_at = NULL WHERE final_id = ?",
                     (r["tournament_id"],))
    conn.commit()
    conn.close()
    for path in files:
        try:
            if path and os.path.abspath(path).startswith(os.path.abspath(DATA_DIR)):
                os.remove(path)
        except OSError:
            pass
    return jsonify({"ok": True, "refunded": len(refunded), "participants": len(participants),
                    "deletedRounds": [g["id"] for g in rounds]})


@app.route("/api/admin/users/grant-tokens", methods=["POST"])
@admin_required
def api_admin_grant_tokens():
    """Schreibt einem Spieler (per Nutzername) Tokens gut, z. B. als Entschädigung --
    mit Benachrichtigung; das Gewinn-Fenster zeigt die Gutschrift beim nächsten Besuch."""
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    try:
        amount = int(data.get("amount"))
    except (TypeError, ValueError):
        return jsonify({"error": "Ungültige Anzahl."}), 400
    if not username or not 1 <= amount <= 20:
        return jsonify({"error": "Nutzername und 1–20 Tokens angeben."}), 400
    note = (data.get("note") or "").strip()[:300]
    with _write_lock:
        conn = get_db()
        try:
            u = conn.execute("SELECT id, username FROM users WHERE LOWER(username) = LOWER(?)", (username,)).fetchone()
            if not u:
                return jsonify({"error": "Spieler nicht gefunden."}), 404
            add_credits(conn, u["id"], amount, "admin_compensation", note or None)
            create_notification(conn, u["id"], "welcome", f"🎁 {amount} {'Token' if amount == 1 else 'Tokens'} als Entschädigung",
                                note or "Danke für deine Geduld!")
            conn.commit()
            return jsonify({"ok": True, "username": u["username"], "amount": amount})
        finally:
            conn.close()


@app.route("/api/admin/matches/<int:round_id>/postpone", methods=["POST"])
@admin_required
def api_admin_matches_postpone(round_id):
    data = request.get_json(silent=True) or {}
    starts_at = data.get("startsAt")
    if not starts_at:
        return jsonify({"error": "startsAt fehlt."}), 400

    conn = get_db()
    round_row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not round_row:
        conn.close()
        return jsonify({"error": "Runde nicht gefunden."}), 404
    if round_row["status"] != "open":
        conn.close()
        return jsonify({"error": "Nur offene Runden können verschoben werden."}), 400
    try:
        new_start = parse_iso(starts_at)
    except (ValueError, TypeError):
        conn.close()
        return jsonify({"error": "Ungültige Startzeit."}), 400
    error = past_start_error(new_start)
    if error:
        conn.close()
        return jsonify({"error": error, "code": "start_in_past"}), 400
    moved = reschedule_from(conn, round_row, new_start)
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "moved": moved})


def reschedule_from(conn, round_row, new_start, notify=True):
    """Verschiebt eine Runde -- bei einem Turnier dieses und alle späteren offenen
    Spiele um genau dieselbe Zeit (die Abstände bleiben), bei Spiel 1 bzw. einer
    Einzelrunde wandert der Anmeldeschluss mit. Aufgeschobener Beginn, Zähler und
    Erinnerungen fangen neu an; die Angemeldeten bekommen den neuen Termin."""
    delta = new_start - parse_iso(round_row["starts_at"])
    games = [round_row]
    if round_row["tournament_id"]:
        games = [g for g in tournament_games(conn, round_row["tournament_id"])
                 if g["status"] == "open" and (g["game_no"] or 1) >= (round_row["game_no"] or 1)]
    first = (round_row["game_no"] or 1) == 1
    for g in games:
        sets, args = ["starts_at = ?"], [(parse_iso(g["starts_at"]) + delta).strftime("%Y-%m-%d %H:%M:%S")]
        if first and g["registration_closes_at"]:
            sets.append("registration_closes_at = ?")
            args.append((parse_iso(g["registration_closes_at"]) + delta).strftime("%Y-%m-%d %H:%M:%S"))
        conn.execute(f"UPDATE scrim_rounds SET {', '.join(sets)} WHERE id = ?", (*args, g["id"]))
        reset_after_reschedule(conn, g["id"])
    if notify and delta:
        name = round_display_name(round_row, with_game=not first)
        when = new_start.strftime("%d.%m.%Y %H:%M") + " UTC"
        for p in conn.execute("SELECT user_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
                              (round_row["id"],)).fetchall():
            create_notification(conn, p["user_id"], "match_postponed", f"{name}: neuer Termin",
                                "Neue Uhrzeit auf der Rundenseite – du bleibst angemeldet.",
                                link=f"round:{round_row['id']}")
    return [g["id"] for g in games]


@app.route("/api/admin/matches/<int:round_id>/lobbies")
@admin_required
def api_admin_match_lobbies(round_id):
    """Offene Qualifier: erkannte Lobbys eines Spiels (Hauptlobby + Überlauf)."""
    conn = get_db()
    game = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not game:
        conn.close()
        return jsonify({"error": "Runde nicht gefunden."}), 404
    out = {"openLobby": bool(game["tournament_id"]) and round_open_lobby(conn, game),
           "lockedSessionId": game["lobby_session_id"], "status": game["status"],
           "confirmNeeded": lobby_confirm_needed(conn, game),
           "lobbies": event_lobbies(conn, game) if game["tournament_id"] else []}
    conn.close()
    return jsonify(out)


@app.route("/api/admin/matches/<int:round_id>/main-lobby", methods=["POST"])
@admin_required
def api_admin_match_main_lobby(round_id):
    """Legt die Hauptlobby eines Turnierspiels fest (sessionId) oder hebt die
    Festlegung auf (sessionId leer). Wertet danach alle Client-Meldungen und
    aufgehobenen Replays dieser Lobby neu aus."""
    data = request.get_json(silent=True) or {}
    sid = normalize_session_id(data.get("sessionId")) if data.get("sessionId") else None
    if data.get("sessionId") and not sid:
        return jsonify({"error": "Ungültige Lobby."}), 400
    with _write_lock:
        conn = get_db()
        game = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
        if not game or not game["tournament_id"]:
            conn.close()
            return jsonify({"error": "Turnierspiel nicht gefunden."}), 404
        if game["status"] != "open":
            conn.close()
            return jsonify({"error": "Das Spiel ist schon abgeschlossen – die Lobby lässt sich nur bei offenen Spielen festlegen."}), 400
        if sid and not conn.execute("SELECT 1 FROM client_match_sessions WHERE event_key = ? AND session_id = ? LIMIT 1",
                                    (event_key_of(game), sid)).fetchone():
            conn.close()
            return jsonify({"error": "Diese Lobby ist für das Turnier nicht bekannt."}), 400
        if sid and conn.execute("SELECT 1 FROM scrim_rounds WHERE tournament_id = ? AND id != ? AND lobby_session_id = ?",
                                (game["tournament_id"], round_id, sid)).fetchone():
            conn.close()
            return jsonify({"error": "Diese Lobby ist schon einem anderen Spiel zugeordnet."}), 400
        conn.execute("UPDATE scrim_rounds SET lobby_session_id = ? WHERE id = ?", (sid, round_id))
        _parked_applied.pop(round_id, None)
        game = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
        apply_event_sessions(conn, game)
        conn.commit()
        conn.close()
    return jsonify({"ok": True, "publishInMinutes": int(LOBBY_CONFIRM_PUBLISH_AFTER.total_seconds() // 60) if sid else None})


@app.route("/api/epic/claims/<int:claim_id>/decline", methods=["POST"])
@login_required
def api_epic_claim_decline(claim_id):
    """Spieler: "Das war ich nicht" -- gibt die offene Zuordnung auf."""
    with _write_lock:
        conn = get_db()
        c = conn.execute("SELECT * FROM epic_claims WHERE id = ?", (claim_id,)).fetchone()
        if not c or c["user_id"] != session["user_id"]:
            conn.close()
            return jsonify({"error": "Nicht gefunden."}), 404
        ok, err = decide_epic_claim(conn, claim_id, "decline")
        conn.commit()
        conn.close()
    return (jsonify({"ok": True}), 200) if ok else (jsonify({"error": err}), 400)


@app.route("/api/admin/epic-claims/<int:claim_id>", methods=["POST"])
@admin_required
def api_admin_epic_claim(claim_id):
    """Support/Admin: offene Epic-Zuordnung bestätigen (Konto gehört dem Spieler) oder ablehnen."""
    decision = (request.get_json(silent=True) or {}).get("decision")
    if decision not in ("confirm", "reject"):
        return jsonify({"error": "Ungültige Entscheidung."}), 400
    with _write_lock:
        conn = get_db()
        ok, err = decide_epic_claim(conn, claim_id, decision)
        if ok:
            conn.commit()
        else:
            conn.rollback()
        conn.close()
    return (jsonify({"ok": True}), 200) if ok else (jsonify({"error": err}), 400)


def admin_epic_claims(conn, tid):
    """Offene Epic-Zuordnungen eines Turniers (für die Admin-Übersicht)."""
    out = {}
    for r in conn.execute(
            "SELECT c.*, r.game_no, r.status AS round_status, u.username, ec.display_name AS entered, sp.placement AS user_place "
            "FROM epic_claims c JOIN scrim_rounds r ON r.id = c.round_id JOIN users u ON u.id = c.user_id "
            "LEFT JOIN epic_connections ec ON ec.user_id = c.user_id "
            "LEFT JOIN scrim_participants sp ON sp.round_id = c.round_id AND sp.user_id = c.user_id "
            "WHERE r.tournament_id = ? AND c.status = 'open' ORDER BY r.game_no, c.epic_id, c.id", (tid,)).fetchall():
        key = (r["round_id"], r["epic_id"])
        e = out.setdefault(key, {"roundId": r["round_id"], "gameNo": r["game_no"], "epicName": r["epic_name"],
                                 "placement": r["placement"] or r["user_place"], "gameDone": r["round_status"] == "completed",
                                 "candidates": []})
        e["candidates"].append({"claimId": r["id"], "userId": r["user_id"], "username": r["username"],
                                "enteredName": r["entered"]})
    return list(out.values())


@app.route("/api/admin/matches/<int:round_id>/code-hint", methods=["POST"])
@admin_required
def api_admin_code_hint(round_id):
    """Kurzer Hinweis über der Code-Karte, z. B. in welchem Modus der Code einzugeben ist ({"hint": "..."})."""
    hint = ((request.get_json(silent=True) or {}).get("hint") or "").strip()[:200] or None
    conn = get_db()
    conn.execute("UPDATE scrim_rounds SET code_hint = ? WHERE id = ?", (hint, round_id))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "hint": hint})


@app.route("/api/admin/matches/<int:round_id>/results-final", methods=["POST"])
@admin_required
def api_admin_results_final(round_id):
    """Turnierspiel als endgültig markieren ({"final": true}) -- der Hinweis
    'Platzierungen werden nachgetragen' verschwindet, auch ohne vollständiges Replay."""
    final = bool((request.get_json(silent=True) or {}).get("final", True))
    conn = get_db()
    try:
        r = conn.execute("SELECT id FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
        if not r:
            return jsonify({"error": "Runde nicht gefunden."}), 404
        conn.execute("UPDATE scrim_rounds SET results_final_at = ? WHERE id = ?", (now_iso() if final else None, round_id))
        conn.commit()
        return jsonify({"ok": True, "final": final})
    finally:
        conn.close()


@app.route("/api/admin/matches/<int:round_id>/close-gaps", methods=["POST"])
@admin_required
def api_admin_close_gaps(round_id):
    """Abgeschlossenes Turnierspiel: Plätze, die keinem Angemeldeten gehören, waren
    Nicht-Angemeldete (z. B. Code weitergegeben) -- die Angemeldeten rücken lückenlos
    auf (Team-Spiele: je Team). Danach werden Gesamtwertung bzw. Finalplätze neu
    berechnet. Bewusst nur auf Admin-Klick: ob eine Lücke ein Fremder oder ein
    Angemeldeter ohne Client/Replay war, weiß nur, wer nachgesehen hat."""
    with _write_lock:
        conn = get_db()
        try:
            r = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
            if not r or r["status"] != "completed" or not r["tournament_id"]:
                return jsonify({"error": "Geht nur bei einem abgeschlossenen Turnierspiel."}), 400
            team = (r["team_size"] or 1) > 1
            rows = conn.execute("SELECT user_id, team_id, placement FROM scrim_participants "
                                "WHERE round_id = ? AND status = 'accepted' AND placement IS NOT NULL", (round_id,)).fetchall()
            groups = {}
            for row in rows:
                key = row["team_id"] if team and row["team_id"] is not None else row["user_id"]
                g = groups.setdefault(key, {"place": row["placement"], "users": []})
                g["place"] = min(g["place"], row["placement"])
                g["users"].append(row["user_id"])
            changed = 0
            for rank, g in enumerate(sorted(groups.values(), key=lambda g: g["place"]), start=1):
                if g["place"] != rank:
                    changed += 1
                for uid in g["users"]:
                    conn.execute("UPDATE scrim_participants SET placement = ? WHERE round_id = ? AND user_id = ?",
                                 (rank, round_id, uid))
            settle_tournament_if_done(conn, r["tournament_id"])
            conn.commit()
            return jsonify({"ok": True, "changed": changed})
        finally:
            conn.close()


@app.route("/api/admin/matches/<int:round_id>/restart-game", methods=["POST"])
@admin_required
def api_admin_match_restart_game(round_id):
    """Ein Spiel musste neu gestartet werden (Lobby abgestürzt, falsch besetzt ...):
    alle Ergebnisse dieses Spiels verwerfen und nur noch Matches annehmen, die ab
    jetzt beginnen. Replays und Client-Meldungen des abgebrochenen Matches gelten
    damit als "zu früh" und werden aussortiert -- im Turnier rutscht das neue Match
    auch nicht ins nächste Spiel. Optional ein neuer Schlüssel."""
    data = request.get_json(silent=True) or {}
    code = (data.get("code") or "").strip() or None
    conn = get_db()
    try:
        r = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
        if not r or r["status"] != "open":
            return jsonify({"error": "Nur ein offenes (noch nicht abgerechnetes) Spiel kann neu gestartet werden."}), 400
        if not r["tournament_id"] and parse_iso(r["starts_at"]) > datetime.now(timezone.utc):
            return jsonify({"error": "Das Spiel hat noch nicht begonnen."}), 400
        conn.execute("DELETE FROM round_eliminations WHERE round_id = ?", (round_id,))
        conn.execute("DELETE FROM round_lobby_players WHERE round_id = ?", (round_id,))
        conn.execute("DELETE FROM epic_name_suggestions WHERE round_id = ? AND status = 'open'", (round_id,))
        conn.execute(
            "UPDATE scrim_participants SET placement = NULL, replay_placement = NULL, auto_reported = 0, "
            "epic_mismatch = 0, epic_unmatched = 0, epic_ambiguous = 0, client_outdated = 0, client_session_id = NULL "
            "WHERE round_id = ?",
            (round_id,))
        conn.execute(
            "UPDATE scrim_rounds SET finished_at = NULL, replay_complete = 0, replay_total_players = NULL, "
            "replay_session_id = NULL, lobby_roster_replays = 0, lobby_session_id = NULL, "
            "match_code = ?, match_code_set_at = ? WHERE id = ?",
            # Turnier ohne neuen Code: Code weg, die Karte verschwindet bis zum neuen Code.
            (code if (code or r["tournament_id"]) else r["match_code"],
             now_iso() if (code or not r["tournament_id"]) else None, round_id))
        if code and r["tournament_id"]:
            tournament_code_entered(conn, [round_id], notify=False)
        name = round_display_name(r)
        for p in conn.execute("SELECT user_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
                              (round_id,)).fetchall():
            create_notification(conn, p["user_id"], "round_restart", f"{name} wird neu gestartet",
                                ("Neuer Schlüssel auf der Rundenseite. " if code else "")
                                + "Das abgebrochene Match zählt nicht – nur das neue wird gewertet.",
                                link=f"round:{round_id}")
        conn.commit()
        return jsonify({"ok": True})
    finally:
        conn.close()


@app.route("/api/admin/matches/<int:round_id>/cancel", methods=["POST"])
@admin_required
def api_admin_matches_cancel(round_id):
    """Runde (bei einem Turnier: das ganze Turnier) von Hand absagen: Gebühren
    zurück, Spieler bekommen Bescheid, die Runde bleibt als 'storniert' sichtbar
    und lässt sich im Turnier wiederherstellen."""
    data = request.get_json(silent=True) or {}
    reason = (data.get("reason") or "").strip()[:300] or "Die Runde wurde vom Veranstalter abgesagt."
    label = (data.get("label") or "").strip()[:CANCEL_LABEL_MAX] or None
    conn = get_db()
    r = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not r or r["status"] != "open":
        conn.close()
        return jsonify({"error": "Nur offene Runden können abgesagt werden."}), 400
    games = [g for g in tournament_games(conn, r["tournament_id"]) if g["status"] == "open"] if r["tournament_id"] else [r]
    for i, g in enumerate(games):
        cancel_round(conn, g, reason=reason, notify=(i == 0), whole_tournament=bool(r["tournament_id"]), label=label)
    if r["tournament_id"]:
        settle_tournament_if_done(conn, r["tournament_id"])
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "cancelled": [g["id"] for g in games]})


@app.route("/api/admin/matches/<int:round_id>/edit", methods=["POST"])
@admin_required
def api_admin_matches_edit(round_id):
    """Offene Runde bearbeiten. Team-Größe und Teilnahmegebühr nur, solange sich
    noch niemand angemeldet hat (sonst passen Teams/bezahlte Gebühren nicht mehr);
    max. Spieler nie unter die aktuelle Anmeldezahl."""
    data = request.get_json(silent=True) or {}
    conn = get_db()
    r = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not r:
        conn.close()
        return jsonify({"error": "Runde nicht gefunden."}), 404
    if r["status"] != "open":
        conn.close()
        return jsonify({"error": "Nur offene Runden können bearbeitet werden."}), 400
    players = conn.execute("SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ?", (round_id,)).fetchone()["c"]

    try:
        starts_at = (data.get("startsAt") or r["starts_at"]).strip()
        parse_iso(starts_at)
        team_size = int(data.get("teamSize") or r["team_size"])
        reload = parse_game_mode(data.get("gameMode"), is_reload(r))
        max_players = int(data.get("maxPlayers") or r["max_players"])
        min_players = int(data.get("minPlayers") or r["min_players"])
        entry_fee = int(data["entryFee"]) if data.get("entryFee") not in (None, "") else r["entry_fee"]
        tour = tournament_fields(data, r)
    except (ValueError, TypeError):
        conn.close()
        return jsonify({"error": "Ungültige Eingabe (Startzeit, Zahlen, Preisverteilung oder Anmeldeschluss)."}), 400
    region = (data.get("region") or r["region"]).strip() or "EU"
    if team_size not in (1, 2, 3):
        conn.close()
        return jsonify({"error": "Ungültige Team-Größe."}), 400
    mode = (data.get("mode") or "").strip()
    if not mode or ((team_size != r["team_size"] or reload != is_reload(r)) and mode == r["mode"]):
        mode = mode_label(team_size, reload)
    if r["tournament_id"] and reload != is_reload(r):
        conn.close()
        return jsonify({"error": "Bei Turnieren den Modus in den Turnier-Einstellungen ändern (gilt dann für alle Spiele)."}), 400
    if players and team_size != r["team_size"]:
        conn.close()
        return jsonify({"error": "Team-Größe lässt sich nicht mehr ändern – es sind schon Spieler angemeldet."}), 400
    max_players = normalize_max_players(max_players, team_size, reload)
    make_free = bool(players) and entry_fee == 0 and r["entry_fee"] > 0
    if players and entry_fee != r["entry_fee"] and not make_free:
        conn.close()
        return jsonify({"error": "Teilnahmegebühr lässt sich nicht mehr ändern – es sind schon Spieler angemeldet "
                                 "(nur auf 0 = gratis senken geht, dann gibt es die Gebühr zurück)."}), 400
    if entry_fee < 0 or max_players < 2 or not (1 <= min_players <= max_players):
        conn.close()
        return jsonify({"error": "Werte prüfen: Gebühr ≥ 0, max. Spieler ≥ 2, Mindestteilnehmer zwischen 1 und max. Spieler."}), 400
    if max_players < players:
        conn.close()
        return jsonify({"error": f"Max. Spieler darf nicht unter {players} (bereits angemeldet) liegen."}), 400

    if tour["reserved_slots"] >= max_players:
        conn.close()
        return jsonify({"error": "Reservierte Plätze müssen weniger als max. Spieler sein."}), 400
    start_moved = parse_iso(starts_at) != parse_iso(r["starts_at"])
    if start_moved:
        error = past_start_error(parse_iso(starts_at))
        if error:
            conn.close()
            return jsonify({"error": error, "code": "start_in_past"}), 400
        # Ein nicht selbst geänderter Anmeldeschluss wandert mit dem Start mit.
        tour["registration_closes_at"] = shifted_closes(
            r["registration_closes_at"], parse_iso(r["starts_at"]), parse_iso(starts_at),
            tour["registration_closes_at"], "registrationClosesAt" in data)
        tour["registration_opens_at"] = shifted_closes(
            registration_opens_at(r), parse_iso(r["starts_at"]), parse_iso(starts_at),
            tour["registration_opens_at"], "registrationOpensAt" in data)
    if entry_fee > 0:
        tour["registration_opens_at"] = None     # Runden mit Einsatz: Anmeldung immer sofort offen
    invite_token = r["invite_token"] or (secrets.token_urlsafe(9) if tour["reserved_slots"] else None)
    conn.execute(
        "UPDATE scrim_rounds SET starts_at = ?, mode = ?, region = ?, team_size = ?, max_players = ?, "
        "min_players = ?, entry_fee = ?, title = ?, prize_json = ?, reserved_slots = ?, invite_token = ?, "
        "registration_closes_at = ?, reload = ?, registration_opens_at = ? WHERE id = ?",
        (starts_at, mode, region, team_size, max_players, min_players, entry_fee, tour["title"],
         tour["prize_json"], tour["reserved_slots"], invite_token, tour["registration_closes_at"],
         1 if reload else 0, tour["registration_opens_at"], round_id),
    )
    if start_moved:
        reset_after_reschedule(conn, round_id)
    if make_free:
        # Runde wird gratis: bezahlte Gebühren zurück, alle Anmeldungen gelten als normale
        # Gratis-Teilnahme (auch ein früherer Free-Join ohne Tokens).
        name = round_display_name(r)
        for p in conn.execute("SELECT user_id FROM scrim_participants WHERE round_id = ?", (round_id,)).fetchall():
            refunded = refund_round_entries(conn, round_id, [p["user_id"]])
            refund_welcome_entry(conn, round_id, p["user_id"])
            create_notification(
                conn, p["user_id"], "announcement", f"{name} ist jetzt gratis",
                "Die Teilnahme kostet jetzt nichts mehr – du bleibst angemeldet."
                + (" Deine Teilnahmegebühr wurde dir zurückerstattet." if refunded else ""),
                link=f"round:{round_id}")
        conn.execute("UPDATE scrim_participants SET entry_paid = 1, entry_source = 'credits' WHERE round_id = ?",
                     (round_id,))
        mirror_tournament_entry(conn, r)
    if r["tournament_id"]:
        # Mehrspiel-Turnier: Anmeldeschluss und Mindestteilnehmer gelten für alle
        # Spiele; eine neue Startzeit für Spiel 1 zieht die übrigen Spiele im
        # Turnier-Abstand mit (Spiel n = Start + (n-1) * Abstand).
        trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (r["tournament_id"],)).fetchone()
        conn.execute(
            "UPDATE scrim_rounds SET registration_closes_at = ?, min_players = ? WHERE tournament_id = ? AND status = 'open'",
            (tour["registration_closes_at"], min_players, r["tournament_id"]),
        )
        # Die übrigen Spiele ziehen nur mit, wenn die Startzeit von Spiel 1 wirklich
        # geändert wurde (sonst gingen automatische Verschiebungen verloren).
        if (r["game_no"] or 1) == 1 and parse_iso(starts_at) != parse_iso(r["starts_at"]):
            start = parse_iso(starts_at)
            interval = trow["interval_minutes"] or 35
            all_games = tournament_games(conn, r["tournament_id"])
            # Plan aus den Zeiten VOR der Änderung (Spiel 1 ist schon neu gespeichert)
            plan = tournament_schedule([dict(g, starts_at=r["starts_at"]) if g["id"] == round_id else g
                                        for g in all_games], start, interval)
            for g in all_games:
                if g["id"] != round_id and g["status"] == "open":
                    conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?",
                                 (plan[g["id"]].strftime("%Y-%m-%d %H:%M:%S"), g["id"]))
                    reset_after_reschedule(conn, g["id"])
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/admin/matches/<int:round_id>/make-tournament", methods=["POST"])
@admin_required
def api_admin_make_tournament(round_id):
    """Macht aus einer offenen Solo-Runde ein Turnier mit mehreren Spielen und
    Gesamtwertung (Solo-Cash-Cup-Punkte + Punkte pro Kill). Die Runde wird Spiel 1
    (Anmeldung, Einladungsplätze, Anmeldeschluss bleiben dort), die Folgespiele
    werden im Abstand von intervalMinutes angelegt, bereits Angemeldete übernommen.
    Das Preisgeld der Runde wird zum Preisgeld der Gesamtwertung."""
    data = request.get_json(silent=True) or {}
    fmt = data.get("format") or "points"
    if fmt not in TOURNAMENT_FORMATS:
        return jsonify({"error": "Unbekannte Turnierart."}), 400
    try:
        games = int(data.get("games") or 4)
        interval = int(data.get("intervalMinutes") or 35)
        kill_points = int(data.get("killPoints") if data.get("killPoints") not in (None, "") else 4)
        per_game = int(data.get("qualifyPerGame") or 2)
        final_id = int(data["finalId"]) if data.get("finalId") not in (None, "", 0, "0") else None
    except (ValueError, TypeError):
        return jsonify({"error": "Ungültige Eingabe."}), 400
    # Gesamtwertung braucht mindestens 2 Spiele; ein Qualifier oder Finale geht auch mit einem.
    min_games = 2 if fmt == "points" else 1
    if not (min_games <= games <= 10) or not (15 <= interval <= 180) or not (0 <= kill_points <= 20) \
            or not (1 <= per_game <= 20):
        return jsonify({"error": f"Werte prüfen: {min_games}–10 Spiele, 15–180 Minuten Abstand, 0–20 Punkte pro Kill, "
                                 f"1–20 Qualifizierte pro Spiel."}), 400
    conn = get_db()
    r = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not r or r["status"] != "open":
        conn.close()
        return jsonify({"error": "Nur offene Runden können zum Turnier werden."}), 400
    if r["tournament_id"]:
        conn.close()
        return jsonify({"error": "Die Runde gehört schon zu einem Turnier."}), 400
    # Qualifier vergeben Finalplätze statt Preisgeld.
    prizes = {} if fmt == "qualifier" else round_prize_table(r)
    cur = conn.execute(
        "INSERT INTO tournaments (title, games, kill_points, placement_json, prize_json, interval_minutes, format, "
        "qualify_per_game) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (r["title"] or f"{TOURNAMENT_FORMAT_LABEL[fmt] if fmt != 'points' else 'Turnier'} (Runde {round_id})", games,
         kill_points, json.dumps({str(k): v for k, v in default_placement_points(is_reload(r)).items()}),
         json.dumps({str(k): v for k, v in prizes.items()}), interval, fmt, per_game),
    )
    tid = cur.lastrowid
    if fmt == "final" and conn.execute(
            "SELECT 1 FROM scrim_participants WHERE round_id = ? AND COALESCE(entry_source, '') != 'qualified'",
            (round_id,)).fetchone():
        conn.rollback()
        conn.close()
        return jsonify({"error": "Für ein Finale bitte eine neue Runde ohne Anmeldungen nehmen – ins Finale kommen nur Qualifizierte."}), 400
    conn.execute("UPDATE scrim_rounds SET tournament_id = ?, game_no = 1, prize_json = '{}' WHERE id = ?", (tid, round_id))
    start = parse_iso(r["starts_at"])
    for n in range(2, games + 1):
        g = conn.execute(
            "INSERT INTO scrim_rounds (mode, region, starts_at, max_players, min_players, entry_fee, team_size, "
            "title, prize_json, reserved_slots, registration_closes_at, match_code, tournament_id, game_no, reload) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{}', 0, ?, NULL, ?, ?, ?)",
            (r["mode"], r["region"], (start + timedelta(minutes=interval * (n - 1))).strftime("%Y-%m-%d %H:%M:%S"),
             r["max_players"], r["min_players"], r["entry_fee"], r["team_size"], r["title"], r["registration_closes_at"],
             tid, n, 1 if is_reload(r) else 0),
        ).lastrowid
    if fmt == "final":
        # Ins Finale kommt man ohne Gebühr über die Qualifier -- und es findet statt,
        # egal wie viele sich qualifiziert haben.
        conn.execute("UPDATE scrim_rounds SET entry_fee = 0, min_players = 1, reserved_slots = 0 WHERE tournament_id = ?",
                     (tid,))
    sync_tournament_entries(conn, tid)
    if fmt == "qualifier" and final_id:
        error = link_qualifier_final(conn, conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone(), final_id)
        if error:
            conn.rollback()
            conn.close()
            return jsonify({"error": error}), 400
    conn.commit()
    out = tournament_public(conn, conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone())
    conn.close()
    return jsonify({"ok": True, "tournament": out})


ARCHIVE_ROUND_FIELDS = ("mode", "region", "starts_at", "max_players", "min_players", "entry_fee", "team_size",
                        "title", "prize_json", "reserved_slots", "invite_token", "registration_closes_at",
                        "game_no", "reload", "status")


def archive_rounds(conn, rounds, key=None):
    """Legt gelöschte Runden (ein Turnier: alle Spiele) samt Turnier-Einstellungen
    und Anmeldungen in den Papierkorb (deleted_rounds_archive)."""
    rounds = sorted(rounds, key=lambda g: g["game_no"] or 1)
    first = rounds[0]
    trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (first["tournament_id"],)).fetchone() \
        if first["tournament_id"] else None
    source = next((g for g in rounds if g["status"] == "open"), first)
    participants = [{k: p[k] for k in ("user_id", "team_id", "status", "entry_paid", "entry_source", "via_invite")}
                    for p in conn.execute("SELECT * FROM scrim_participants WHERE round_id = ?", (source["id"],)).fetchall()]
    if not participants:   # schon storniert: die gemerkten Anmeldungen
        participants = [{"user_id": e["user_id"], "team_id": e["team_id"], "status": e["status"] or "accepted",
                         "entry_paid": 1, "entry_source": None, "via_invite": e["via_invite"] or 0}
                        for e in conn.execute("SELECT * FROM cancelled_entries WHERE round_id = ?", (first["id"],)).fetchall()]
    data = {
        "rounds": [{k: g[k] for k in ARCHIVE_ROUND_FIELDS} for g in rounds],
        "tournament": {k: trow[k] for k in ("title", "games", "kill_points", "placement_json", "prize_json",
                                            "interval_minutes", "format", "qualify_per_game", "final_id",
                                            "game_win_prize", "qualify_overrides")} if trow else None,
        "participants": participants,
    }
    title = (trow["title"] if trow else None) or first["title"] or first["mode"]
    conn.execute("INSERT OR IGNORE INTO deleted_rounds_archive (archive_key, title, data_json) VALUES (?, ?, ?)",
                 (key, title, json.dumps(data)))


def restore_from_archive(conn, data, start):
    """Legt Runde/Turnier aus dem Papierkorb neu an: Spiel 1 zur Zeit 'start', die
    übrigen im alten Abstand, Anmeldeschluss im alten Abstand zum Start, Anmeldungen
    wieder eingetragen (Gebühr wird erneut abgebucht; wer sie nicht hat, bekommt
    Bescheid statt einer Anmeldung). Liefert (erste Runden-ID, übernommen, übersprungen)."""
    rounds = sorted(data["rounds"], key=lambda g: g.get("game_no") or 1)
    g1 = rounds[0]
    old_start = parse_iso(g1["starts_at"])
    closes = None
    if g1.get("registration_closes_at"):
        lead = old_start - parse_iso(g1["registration_closes_at"])
        if not timedelta(0) <= lead <= timedelta(days=14):
            lead = timedelta(hours=1)
        closes = (start - lead).strftime("%Y-%m-%d %H:%M:%S")
    t = data.get("tournament")
    tid = None
    if t:
        tid = conn.execute(
            "INSERT INTO tournaments (title, games, kill_points, placement_json, prize_json, interval_minutes, format, "
            "qualify_per_game, game_win_prize, qualify_overrides, final_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (t["title"], t["games"], t["kill_points"], t["placement_json"], t["prize_json"], t["interval_minutes"] or 35,
             t.get("format") or "points", t.get("qualify_per_game") or 2, t.get("game_win_prize") or 0,
             t.get("qualify_overrides"),
             t.get("final_id") if t.get("final_id") and conn.execute(
                 "SELECT 1 FROM tournaments WHERE id = ? AND format = 'final'", (t.get("final_id"),)).fetchone() else None),
        ).lastrowid
    token = g1.get("invite_token")
    if token and conn.execute("SELECT 1 FROM scrim_rounds WHERE invite_token = ?", (token,)).fetchone():
        token = secrets.token_urlsafe(9)
    ids = []
    for g in rounds:
        n = g.get("game_no") or 1
        starts = start + (parse_iso(g["starts_at"]) - old_start)
        ids.append(conn.execute(
            "INSERT INTO scrim_rounds (mode, region, starts_at, max_players, min_players, entry_fee, team_size, title, "
            "prize_json, reserved_slots, invite_token, registration_closes_at, tournament_id, game_no, reload) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (g["mode"], g["region"], starts.strftime("%Y-%m-%d %H:%M:%S"), g["max_players"], g["min_players"],
             g["entry_fee"], g["team_size"], g["title"], g["prize_json"], g["reserved_slots"] if n == 1 else 0,
             token if n == 1 else None, closes, tid, n if tid else None, g.get("reload") or 0),
        ).lastrowid)
    first = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (ids[0],)).fetchone()
    name = round_display_name(first, with_game=False)
    restored, skipped = 0, 0
    for p in data.get("participants") or []:
        if not conn.execute("SELECT 1 FROM users WHERE id = ?", (p["user_id"],)).fetchone():
            continue
        if restored >= first["max_players"]:
            skipped += 1
            continue
        entry_paid, source = p.get("entry_paid", 1), p.get("entry_source")
        if first["entry_fee"] > 0 and entry_paid:
            source = pay_entry(conn, p["user_id"], first["entry_fee"], first["id"])
            if source is None:
                skipped += 1
                create_notification(conn, p["user_id"], "round_reminder", f"{name} findet doch statt",
                                    "Neu angesetzt – dir fehlen Tokens. Melde dich einfach neu an.", link=f"round:{first['id']}")
                continue
        conn.execute(
            "INSERT OR IGNORE INTO scrim_participants (round_id, user_id, entry_paid, team_id, status, entry_source, via_invite) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (first["id"], p["user_id"], 1 if entry_paid else 0, p.get("team_id"), p.get("status") or "accepted",
             source, p.get("via_invite") or 0))
        restored += 1
        create_notification(conn, p["user_id"], "round_reminder", f"{name} findet doch statt",
                            "Neu angesetzt – du bist wieder angemeldet. Uhrzeit auf der Rundenseite.", link=f"round:{first['id']}")
    if tid:
        sync_tournament_entries(conn, tid)
    return ids[0], restored, skipped


@app.route("/api/admin/deleted")
@admin_required
def api_admin_deleted_list():
    conn = get_db()
    rows = conn.execute("SELECT * FROM deleted_rounds_archive ORDER BY deleted_at DESC, id DESC LIMIT 30").fetchall()
    conn.close()
    out = []
    for r in rows:
        data = json.loads(r["data_json"])
        g1 = sorted(data["rounds"], key=lambda g: g.get("game_no") or 1)[0]
        out.append({"id": r["id"], "title": r["title"], "deletedAt": r["deleted_at"], "restoredAt": r["restored_at"],
                    "games": len(data["rounds"]), "players": len(data.get("participants") or []),
                    "startsAt": g1["starts_at"], "tournament": bool(data.get("tournament"))})
    return jsonify({"deleted": out})


@app.route("/api/admin/deleted/<int:archive_id>/restore", methods=["POST"])
@admin_required
def api_admin_deleted_restore(archive_id):
    data = request.get_json(silent=True) or {}
    try:
        start = parse_iso((data.get("startsAt") or "").strip())
    except (ValueError, TypeError):
        return jsonify({"error": "Bitte eine gültige Startzeit angeben."}), 400
    error = past_start_error(start)
    if error:
        return jsonify({"error": error, "code": "start_in_past"}), 400
    conn = get_db()
    row = conn.execute("SELECT * FROM deleted_rounds_archive WHERE id = ?", (archive_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Nicht im Papierkorb gefunden."}), 404
    if row["restored_at"]:
        conn.close()
        return jsonify({"error": "Das wurde schon wiederhergestellt."}), 400
    round_id, restored, skipped = restore_from_archive(conn, json.loads(row["data_json"]), start)
    conn.execute("UPDATE deleted_rounds_archive SET restored_at = ? WHERE id = ?", (now_iso(), archive_id))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "roundId": round_id, "restored": restored, "skipped": skipped})


def recover_deleted_nosam_tournament():
    """Einmalig: Das Nosam-Turnier (Runden 11-14, Turnier 2) wurde am 25.11.2026
    versehentlich erst storniert und dann gelöscht -- bevor es den Papierkorb gab.
    Die Einstellungen sind bekannt, die angemeldeten Spieler stehen noch in ihren
    Benachrichtigungen ("verschoben"/"abgesagt" mit Link auf die Spiele). Daraus
    wird ein Papierkorb-Eintrag, der sich im Admin-Center wiederherstellen lässt."""
    conn = get_db()
    try:
        if conn.execute("SELECT 1 FROM deleted_rounds_archive WHERE archive_key = 'nosam-2026-11'").fetchone():
            return
        if conn.execute("SELECT 1 FROM scrim_rounds WHERE id IN (11, 12, 13, 14)").fetchone():
            return
        users = [r["user_id"] for r in conn.execute(
            "SELECT user_id, MIN(id) AS first FROM notifications "
            "WHERE link IN ('round:11', 'round:12', 'round:13', 'round:14') "
            "AND type IN ('round_cancelled', 'match_postponed') "
            "AND user_id IN (SELECT id FROM users) GROUP BY user_id ORDER BY first").fetchall()]
        if not users:
            return
        fee = conn.execute(
            "SELECT MAX(-amount) FROM credit_transactions WHERE reason = 'match_entry' AND meta = '11'").fetchone()[0] or 0
        start = datetime(2026, 11, 25, 16, 30, tzinfo=timezone.utc)
        base = {"mode": "Battle Royale", "region": "EU", "max_players": 100, "min_players": 2, "entry_fee": fee,
                "team_size": 1, "title": "Nosam Turnier", "prize_json": "{}", "reload": 0, "status": "open",
                "registration_closes_at": (start - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")}
        data = {
            "rounds": [dict(base, game_no=n, reserved_slots=25 if n == 1 else 0,
                            invite_token="7g-aG9p5qgR2" if n == 1 else None,
                            starts_at=(start + timedelta(minutes=35 * (n - 1))).strftime("%Y-%m-%d %H:%M:%S"))
                       for n in range(1, 5)],
            "tournament": {"title": "Nosam Turnier", "games": 4, "kill_points": 4,
                           "placement_json": json.dumps({str(k): v for k, v in CASH_CUP_PLACEMENT_POINTS.items()}),
                           "prize_json": json.dumps({"1": 50, "2": 35, "3": 25, "4": 10, "5": 10,
                                                     "6": 5, "7": 5, "8": 5, "9": 5}),
                           "interval_minutes": 35},
            "participants": [{"user_id": u, "team_id": None, "status": "accepted", "entry_paid": 1,
                              "entry_source": None, "via_invite": 0} for u in users],
        }
        conn.execute("INSERT OR IGNORE INTO deleted_rounds_archive (archive_key, title, deleted_at, data_json) "
                     "VALUES ('nosam-2026-11', 'Nosam Turnier', '2026-11-25 12:00:00', ?)", (json.dumps(data),))
        conn.commit()
    finally:
        conn.close()


@app.route("/api/admin/tournaments/<int:tid>/restore", methods=["POST"])
@admin_required
def api_admin_tournament_restore(tid):
    """Ein (z. B. versehentlich, durch ein falsches Datum) storniertes Turnier wieder
    öffnen: alle Spiele neu ansetzen (Spiel 1 zur angegebenen Zeit, die übrigen im
    Turnier-Abstand), Anmeldeschluss im alten Abstand zum Start, und die stornierten
    Anmeldungen wieder eintragen -- bei Gebühr wird sie erneut abgebucht (wer sie
    nicht mehr hat, wird benachrichtigt statt angemeldet). Nur solange noch kein
    Spiel des Turniers gespielt wurde."""
    data = request.get_json(silent=True) or {}
    try:
        start = parse_iso((data.get("startsAt") or "").strip())
    except (ValueError, TypeError):
        return jsonify({"error": "Bitte eine gültige Startzeit angeben."}), 400
    error = past_start_error(start)
    if error:
        return jsonify({"error": error, "code": "start_in_past"}), 400
    conn = get_db()
    trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone()
    games = tournament_games(conn, tid) if trow else []
    if not games:
        conn.close()
        return jsonify({"error": "Turnier nicht gefunden."}), 404
    if any(g["status"] != "cancelled" for g in games):
        conn.close()
        return jsonify({"error": "Wiederherstellen geht nur, wenn alle Spiele storniert sind und keins gespielt wurde."}), 400
    g1 = games[0]
    interval = trow["interval_minutes"] or 35
    lead = None
    if g1["registration_closes_at"]:
        lead = parse_iso(g1["starts_at"]) - parse_iso(g1["registration_closes_at"])
        if not timedelta(0) <= lead <= timedelta(days=14):
            lead = timedelta(hours=1)
    closes = (start - lead).strftime("%Y-%m-%d %H:%M:%S") if lead is not None else None
    plan = tournament_schedule(games, start, interval)
    for g in games:
        conn.execute(
            "UPDATE scrim_rounds SET status = 'open', cancelled_at = NULL, finished_at = NULL, completed_at = NULL, "
            "starts_at = ?, registration_closes_at = ?, match_code = NULL, match_code_set_at = NULL, "
            "replay_complete = 0, replay_total_players = NULL, replay_length_ms = NULL WHERE id = ?",
            (plan[g["id"]].strftime("%Y-%m-%d %H:%M:%S"), closes, g["id"]))
        reset_after_reschedule(conn, g["id"])
    conn.execute("UPDATE tournaments SET settled_at = NULL WHERE id = ?", (tid,))
    g1 = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (g1["id"],)).fetchone()
    name = round_display_name(g1, with_game=False)
    when = start.strftime("%d.%m.%Y %H:%M") + " UTC"
    entries = conn.execute(
        "SELECT * FROM cancelled_entries WHERE round_id = ? ORDER BY rowid", (g1["id"],)).fetchall()
    restored, skipped = 0, []
    for e in entries:
        if restored >= g1["max_players"]:
            skipped.append(e["user_id"])
            continue
        source = "credits"
        if g1["entry_fee"] > 0:
            source = pay_entry(conn, e["user_id"], g1["entry_fee"], g1["id"])
            if source is None:
                skipped.append(e["user_id"])
                create_notification(
                    conn, e["user_id"], "round_reminder", f"{name} findet doch statt",
                    "Neu angesetzt – dir fehlen Tokens. Melde dich einfach neu an.", link=f"round:{g1['id']}")
                continue
        conn.execute(
            "INSERT OR IGNORE INTO scrim_participants (round_id, user_id, entry_paid, team_id, status, entry_source, via_invite) "
            "VALUES (?, ?, 1, ?, ?, ?, ?)",
            (g1["id"], e["user_id"], e["team_id"], e["status"] or "accepted", source, e["via_invite"] or 0))
        restored += 1
        create_notification(
            conn, e["user_id"], "round_reminder", f"{name} findet doch statt",
            "Neu angesetzt – du bist wieder angemeldet. Uhrzeit auf der Turnierseite.", link=f"round:{g1['id']}")
    conn.execute("DELETE FROM cancelled_entries WHERE round_id IN (%s)" % ",".join("?" * len(games)),
                 [g["id"] for g in games])
    sync_tournament_entries(conn, tid)
    conn.commit()
    out = admin_tournament_out(conn, conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone())
    conn.close()
    return jsonify({"ok": True, "restored": restored, "skipped": len(skipped), "startsAt": when, "tournament": out})


def admin_tournament_out(conn, trow):
    games = tournament_games(conn, trow["id"])
    g1 = games[0] if games else None
    return {
        **tournament_public(conn, trow),
        "intervalMinutes": trow["interval_minutes"] or 35,
        "registrationClosesAt": g1["registration_closes_at"] if g1 else None,
        "minPlayers": g1["min_players"] if g1 else None,
        "maxPlayers": g1["max_players"] if g1 else None,
        "reservedSlots": g1["reserved_slots"] if g1 else 0,
        "inviteLink": admin_tournament_info(g1)["inviteLink"] if g1 else None,
        "inviteJoined": round_slot_counts(conn, g1)[0] if g1 else 0,
        "publicJoined": round_slot_counts(conn, g1)[1] if g1 else 0,
        "publicLink": admin_tournament_info(g1)["publicLink"] if g1 else None,
        "series": tournament_series(conn, trow),
        "epicClaims": admin_epic_claims(conn, trow["id"]),
        "playerCount": conn.execute("SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
                                    (g1["id"],)).fetchone()["c"] if g1 else 0,
        "teamCount": conn.execute("SELECT COUNT(DISTINCT team_id) AS c FROM scrim_participants WHERE round_id = ? "
                                  "AND status = 'accepted' AND team_id IS NOT NULL", (g1["id"],)).fetchone()["c"] if g1 else 0,
        **(dict(zip(("completeTeams", "completePlayers", "incompletePlayers"),
                    team_completeness(conn, g1["id"], g1["team_size"]))) if g1 else
           {"completeTeams": 0, "completePlayers": 0, "incompletePlayers": 0}),
        "qualifiedSpots": sum(qualify_count(trow, g["game_no"]) for g in games if g["status"] != "cancelled")
        if tournament_format(trow) == "qualifier" else None,
        "games_detail": [{
            "id": g["id"], "gameNo": g["game_no"], "startsAt": g["starts_at"], "status": g["status"],
            "matchCode": g["match_code"], "matchCodeSetAt": g["match_code_set_at"], "replayState": replay_state(conn, g),
            "resultsFinal": bool(g["results_final_at"]), "resultsPending": results_pending(conn, g),
            "playerCount": conn.execute("SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ?", (g["id"],)).fetchone()["c"],
            "lobbyLocked": bool(g["lobby_session_id"]),
            "lobbyConfirmNeeded": lobby_confirm_needed(conn, g),
        } for g in games],
    }


@app.route("/api/admin/tournaments")
@admin_required
def api_admin_tournaments():
    conn = get_db()
    rows = conn.execute("SELECT * FROM tournaments ORDER BY id DESC LIMIT 20").fetchall()
    out = [admin_tournament_out(conn, t) for t in rows if tournament_games(conn, t["id"])]
    conn.close()
    return jsonify({"tournaments": out})


@app.route("/api/admin/tournaments/<int:tid>", methods=["POST"])
@admin_required
def api_admin_tournament_update(tid):
    """Allgemeine Turnier-Einstellungen an einer Stelle: Name, Preisgeld,
    Punkte pro Kill, Platzierungspunkte, Start von Spiel 1 + Abstand (verschiebt
    alle offenen Spiele), Anmeldeschluss, Mindestteilnehmer, reservierte Plätze
    und der Schlüssel je Spiel. Felder, die fehlen, bleiben unverändert."""
    data = request.get_json(silent=True) or {}
    conn = get_db()
    trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone()
    if not trow:
        conn.close()
        return jsonify({"error": "Turnier nicht gefunden."}), 404
    games = tournament_games(conn, tid)
    g1 = games[0]
    try:
        title = (data["title"] or "").strip()[:80] if "title" in data else trow["title"]
        prizes = parse_prize_input(data["prizeBreakdown"]) if "prizeBreakdown" in data else tournament_prizes(trow)
        kill_points = int(data["killPoints"]) if data.get("killPoints") not in (None, "") else trow["kill_points"]
        if data.get("placementPoints") not in (None, ""):
            placement = parse_prize_input(data["placementPoints"]) or {}
        else:
            placement = {int(k): v for k, v in json.loads(trow["placement_json"]).items()}
        interval = int(data["intervalMinutes"]) if data.get("intervalMinutes") not in (None, "") else (trow["interval_minutes"] or 35)
        start = parse_iso(data["startsAt"]) if data.get("startsAt") else parse_iso(g1["starts_at"])
        closes = g1["registration_closes_at"]
        if "registrationClosesAt" in data:
            closes = (data["registrationClosesAt"] or "").strip() or None
            if closes:
                parse_iso(closes)
        # Verschiebt sich Spiel 1, wandert ein nicht selbst geänderter Anmeldeschluss mit.
        closes = shifted_closes(g1["registration_closes_at"], parse_iso(g1["starts_at"]), start,
                                closes, "registrationClosesAt" in data)
        min_players = int(data["minPlayers"]) if data.get("minPlayers") not in (None, "") else g1["min_players"]
        reserved = int(data["reservedSlots"]) if data.get("reservedSlots") not in (None, "") else g1["reserved_slots"]
        codes = {int(k): (v or "").strip() or None for k, v in (data.get("codes") or {}).items()}
        reload = parse_game_mode(data.get("gameMode"), is_reload(g1))
        fmt = data.get("format") or tournament_format(trow)
        per_game = int(data["qualifyPerGame"]) if data.get("qualifyPerGame") not in (None, "") else (trow["qualify_per_game"] or 2)
        overrides = parse_qualify_overrides(data["qualifyOverrides"]) if "qualifyOverrides" in data \
            else qualify_overrides(trow)
        win_prize = int(data["gameWinPrize"]) if data.get("gameWinPrize") not in (None, "") \
            else (trow["game_win_prize"] or 0)
        open_lobby = (1 if data["openLobby"] in (True, 1, "1", "true", "on") else 0) if "openLobby" in data \
            else (trow["open_lobby"] or 0)
        final_id = trow["final_id"]
        if "finalId" in data:
            final_id = int(data["finalId"]) if data["finalId"] not in (None, "", 0, "0") else None
    except (ValueError, TypeError, KeyError):
        conn.close()
        return jsonify({"error": "Ungültige Eingabe (Zahlen, Preise, Punkte oder Zeiten prüfen)."}), 400
    # Moduswechsel (Battle Royale <-> Reload): Lobbygröße und -- wenn nicht selbst
    # angegeben -- die Platzierungspunkte wechseln mit.
    mode_changed = reload != is_reload(g1)
    max_players = g1["max_players"]
    if mode_changed:
        if any(g["status"] != "open" for g in games):
            conn.close()
            return jsonify({"error": "Der Modus lässt sich nur ändern, solange noch kein Spiel gespielt ist."}), 400
        max_players = normalize_max_players(lobby_max(reload), g1["team_size"], reload)
        players = conn.execute("SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ?", (g1["id"],)).fetchone()["c"]
        if players > max_players:
            conn.close()
            return jsonify({"error": f"Es sind schon {players} Spieler angemeldet – mehr als in eine Reload-Lobby passen ({max_players})."}), 400
        if data.get("placementPoints") in (None, ""):
            placement = dict(default_placement_points(reload))
        min_players = min(min_players, max_players)
    if not (0 <= kill_points <= 50) or not (15 <= interval <= 180) or not (1 <= min_players <= max_players) \
            or not (0 <= reserved < max_players) or not placement:
        conn.close()
        return jsonify({"error": "Werte prüfen: Kill-Punkte 0–50, Abstand 15–180 Min., Mindestteilnehmer 1–max., reservierte Plätze unter max., Platzierungspunkte nicht leer."}), 400

    # Turnierart: wechseln geht nur vor dem Start und solange sich niemand qualifiziert hat.
    if fmt not in TOURNAMENT_FORMATS or not (1 <= per_game <= 20):
        conn.close()
        return jsonify({"error": "Turnierart oder Qualifizierte pro Spiel (1–20) prüfen."}), 400
    if fmt != tournament_format(trow):
        has_quals = conn.execute(
            "SELECT 1 FROM tournament_qualifications WHERE qualifier_id = ? OR final_id = ?", (tid, tid)).fetchone()
        if tournament_started(conn, tid) or has_quals or (
                tournament_format(trow) == "final" and conn.execute(
                    "SELECT 1 FROM tournaments WHERE final_id = ?", (tid,)).fetchone()):
            conn.close()
            return jsonify({"error": "Die Turnierart lässt sich nur vor dem Start ändern – und nicht mehr, sobald "
                                     "Qualifier verknüpft oder Teams qualifiziert sind."}), 400
        if fmt == "points" and len(games) < 2:
            conn.close()
            return jsonify({"error": "Eine Gesamtwertung braucht mindestens 2 Spiele."}), 400
    if (per_game != (trow["qualify_per_game"] or 2) or overrides != qualify_overrides(trow)) and conn.execute(
            "SELECT 1 FROM tournament_qualifications WHERE qualifier_id = ?", (tid,)).fetchone():
        conn.close()
        return jsonify({"error": "Die Zahl der Qualifizierten pro Spiel lässt sich nicht mehr ändern – es sind schon Teams qualifiziert."}), 400
    if not (0 <= win_prize <= 1000):
        conn.close()
        return jsonify({"error": "Preis pro Spielsieg: 0–1000 Tokens."}), 400
    if fmt == "qualifier":
        prizes = {}
        win_prize = 0
    else:
        open_lobby = 0
    if not open_lobby and (trow["open_lobby"] or 0):
        registered = conn.execute("SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
                                  (g1["id"],)).fetchone()["c"]
        if registered > g1["max_players"]:
            conn.close()
            return jsonify({"error": f"Es sind schon {registered} Spieler angemeldet – mehr als in eine Lobby passen "
                                     f"({g1['max_players']}). „Unbegrenzte Anmeldung“ lässt sich nicht mehr ausschalten."}), 400
    conn.execute("UPDATE tournaments SET open_lobby = ? WHERE id = ?", (open_lobby, tid))
    conn.execute(
        "UPDATE tournaments SET title = ?, prize_json = ?, kill_points = ?, placement_json = ?, interval_minutes = ?, "
        "format = ?, qualify_per_game = ?, game_win_prize = ?, qualify_overrides = ? WHERE id = ?",
        (title or None, json.dumps({str(k): v for k, v in (prizes or {}).items()}), kill_points,
         json.dumps({str(k): v for k, v in placement.items()}), interval, fmt, per_game, win_prize,
         json.dumps({str(k): v for k, v in overrides.items()}) if overrides else None, tid),
    )
    if fmt == "qualifier":
        link_error = link_qualifier_final(conn, conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone(),
                                          final_id)
        if link_error:
            conn.rollback()
            conn.close()
            return jsonify({"error": link_error}), 400
    elif trow["final_id"]:
        conn.execute("UPDATE tournaments SET final_id = NULL WHERE id = ?", (tid,))
    if fmt == "final" and tournament_format(trow) != "final":
        if conn.execute("SELECT 1 FROM scrim_participants WHERE round_id = ? AND COALESCE(entry_source, '') != 'qualified'",
                        (g1["id"],)).fetchone():
            conn.rollback()
            conn.close()
            return jsonify({"error": "Es gibt schon normale Anmeldungen – ein Finale nimmt nur Qualifizierte auf. "
                                     "Leg dafür eine neue Runde an."}), 400
        conn.execute("UPDATE scrim_rounds SET entry_fee = 0, min_players = 1 WHERE tournament_id = ?", (tid,))
        min_players = 1
    # Neu terminiert wird nur, wenn Start oder Abstand wirklich geändert wurden --
    # sonst sprängen automatisch verschobene Spiele beim Speichern (z. B. nur
    # eines Schlüssels) auf ihre alte Uhrzeit zurück.
    # Minutengenau vergleichen (das Formular kennt keine Sekunden). Sobald das Turnier läuft
    # (ein Code ist eingetragen oder ein Spiel ist vorbei), bestimmen die Codes den Ablauf --
    # Speichern (z. B. eines neuen Codes) plant dann nie etwas neu.
    started_by_code = any(g["match_code"] or g["status"] != "open" for g in games)
    reschedule = not started_by_code and (
        start.replace(second=0, microsecond=0) != parse_iso(g1["starts_at"]).replace(second=0, microsecond=0)
        or interval != (trow["interval_minutes"] or 35))
    if reschedule and any(g["status"] == "open" for g in games):
        first_open = min((g for g in games if g["status"] == "open"), key=lambda g: g["game_no"] or 1)
        error = past_start_error(tournament_schedule(games, start, interval)[first_open["id"]])
        if error:
            conn.rollback()
            conn.close()
            return jsonify({"error": error, "code": "start_in_past"}), 400
    new_codes = []
    for g in games:
        sets = ["title = ?"]
        args = [title or None]
        if g["status"] == "open":
            sets += ["registration_closes_at = ?", "min_players = ?"]
            args += [closes, min_players]
            if mode_changed:
                sets += ["reload = ?", "mode = ?", "max_players = ?"]
                args += [1 if reload else 0, mode_label(g["team_size"], reload), max_players]
            if reschedule:
                # Alle Spiele stehen danach wieder im festen Abstand zu Spiel 1 --
                # frühere automatische Verschiebungen sind damit aufgehoben.
                sets.append("starts_at = ?")
                args.append(tournament_schedule(games, start, interval)[g["id"]].strftime("%Y-%m-%d %H:%M:%S"))
                reset_after_reschedule(conn, g["id"])
        if g["id"] == g1["id"]:
            sets.append("reserved_slots = ?")
            args.append(reserved)
            if reserved and not g["invite_token"]:
                sets.append("invite_token = ?")
                args.append(secrets.token_urlsafe(9))
        if (g["game_no"] or 1) in codes and codes[g["game_no"] or 1] != g["match_code"]:
            sets += ["match_code = ?", "match_code_set_at = ?"]
            args += [codes[g["game_no"] or 1], now_iso() if codes[g["game_no"] or 1] else None]
            if codes[g["game_no"] or 1]:
                new_codes.append(g["id"])
        conn.execute(f"UPDATE scrim_rounds SET {', '.join(sets)} WHERE id = ?", (*args, g["id"]))
    tournament_code_entered(conn, new_codes)
    # schon ausgewertet? dann Preisgeld-Differenzen nachbuchen
    settle_tournament_if_done(conn, tid)
    conn.commit()
    out = admin_tournament_out(conn, conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone())
    conn.close()
    return jsonify({"ok": True, "tournament": out})


TOURNAMENT_CACHE_SECONDS = 5
_tournament_cache = {}


@app.after_request
def _warn_uneven_team_prizes(resp):
    """Admin speichert eine Duo/Trio-Runde mit Preisen, die sich nicht glatt aufteilen lassen:
    Warnung in der Antwort (der Rest ginge an den Captain)."""
    try:
        if request.method == "POST" and resp.status_code == 200 and request.path.startswith("/api/admin/matches") \
                and (request.path.endswith("/edit") or request.path == "/api/admin/matches"):
            data = request.get_json(silent=True) or {}
            if data.get("prizeBreakdown") not in (None, ""):
                body = resp.get_json(silent=True) or {}
                rid = body.get("id") or (request.view_args or {}).get("round_id")
                if rid:
                    conn = get_db()
                    row = conn.execute("SELECT team_size, prize_json FROM scrim_rounds WHERE id = ?", (rid,)).fetchone()
                    conn.close()
                    msg = row and uneven_team_prizes(row["prize_json"], row["team_size"])
                    if msg:
                        body["warning"] = msg.replace("bitte nur", "besser nur") + " Sonst bekommt der Captain den Rest."
                        resp.set_data(json.dumps(body))
    except Exception:
        pass
    return resp


@app.after_request
def _drop_tournament_cache_after_writes(resp):
    # Jede Änderung (Admin-Eingabe, Anmeldung, Upload ...) zeigt sich sofort.
    if request.method != "GET":
        _tournament_cache.clear()
    return resp


@app.route("/api/tournaments/<int:tid>")
@optional_login
def api_tournament(tid):
    # Für alle gleich (nur "me" ist persönlich): kurz zwischenspeichern -- sonst rechnet der
    # Server die Wertung für jeden der vielen gleichzeitig Zuschauenden einzeln neu.
    hit = None if app.config.get("TESTING") else _tournament_cache.get(tid)
    if hit and time.time() - hit[0] < TOURNAMENT_CACHE_SECONDS:
        return jsonify({"tournament": hit[1], "me": session.get("user_id")})
    conn = get_db()
    trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone()
    if not trow:
        conn.close()
        return jsonify({"error": "Turnier nicht gefunden."}), 404
    out = tournament_public(conn, trow, include_standings=True)
    conn.close()
    _tournament_cache[tid] = (time.time(), out)
    return jsonify({"tournament": out, "me": session.get("user_id")})


TOURNAMENT_NEXT_GAME_GAP = timedelta(minutes=40)


def close_previous_games(conn, prev, now):
    """Der Code fürs nächste Spiel ist da -> die Spiele davor sind vorbei: sofort mit dem
    aktuellen Stand werten und als beendet führen. Fehlende Platzierungen zeigt das
    Leaderboard als „wird ergänzt“; nachkommende Replays (SP-Client, Upload, Admin)
    werten das Spiel nachträglich neu. Keine „Platz fehlt“-Glocke -- die Replays
    kommen ja oft erst noch. Committet nicht."""
    for x in prev:
        x = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (x["id"],)).fetchone()
        if not x or x["status"] != "open" or parse_iso(x["starts_at"]) > now:
            continue
        if not x["finished_at"]:
            conn.execute("UPDATE scrim_rounds SET finished_at = ? WHERE id = ?", (now.strftime("%Y-%m-%d %H:%M:%S"), x["id"]))
        _finalize_round_automatically(conn, x, notify_missing=False)
        _live_lb_cache.pop(x["id"], None)


def tournament_code_entered(conn, round_ids, notify=True):
    """Turnier: Ein Code wurde eingetragen -- das Spiel beginnt JETZT. Seine Startzeit wird
    auf jetzt gesetzt (die Zeitfenster für Replays/Client richten sich danach), spätere
    Spiele ohne Code rücken still nach hinten, damit sie diesem Spiel nicht die Lobby
    wegnehmen. Die Teilnehmer bekommen eine Benachrichtigung (mit Ton). Committet nicht."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    for rid in round_ids:
        g = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone()
        if not g or not g["tournament_id"] or g["status"] != "open" or not g["match_code"]:
            continue
        prev = [x for x in tournament_games(conn, g["tournament_id"]) if (x["game_no"] or 1) < (g["game_no"] or 1)
                and x["status"] != "cancelled"]
        if prev:
            under_way = parse_iso(prev[-1]["starts_at"]) <= now      # Spiel davor hat schon begonnen
        else:
            under_way = parse_iso(g["starts_at"]) - now <= timedelta(hours=1)
        if not under_way:
            continue        # im Voraus eingetragen: der Plan bleibt, der Code erscheint kurz vor dem Start
        close_previous_games(conn, prev, now)
        start = now + MATCH_CODE_REVEAL_BEFORE
        conn.execute("UPDATE scrim_rounds SET starts_at = ?, match_code_set_at = ?, postponed_count = 0, "
                     "held_reason = NULL, held_at = NULL WHERE id = ?",
                     (start.strftime("%Y-%m-%d %H:%M:%S"), now.strftime("%Y-%m-%d %H:%M:%S"), rid))
        earliest = start + TOURNAMENT_NEXT_GAME_GAP
        for later in tournament_games(conn, g["tournament_id"]):
            if later["status"] != "open" or (later["game_no"] or 1) <= (g["game_no"] or 1) or later["match_code"]:
                continue
            if parse_iso(later["starts_at"]) < earliest:
                conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?",
                             (earliest.strftime("%Y-%m-%d %H:%M:%S"), later["id"]))
                reset_after_reschedule(conn, later["id"])
            earliest = max(earliest, parse_iso(later["starts_at"])) + timedelta(minutes=5)
        if notify:
            full = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone()
            skip = incomplete_team_users(conn, first_game(conn, full)) if (full["team_size"] or 1) > 1 else {}
            quals = qualified_users(conn, full["tournament_id"]) if round_open_lobby(conn, full) else set()
            name = round_display_name(full)
            g1_link = f"round:{first_game(conn, full)['id']}"
            for p in conn.execute("SELECT user_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
                                  (rid,)).fetchall():
                if p["user_id"] in skip and p["user_id"] not in quals and not conn.execute(
                        "SELECT 1 FROM notifications WHERE user_id = ? AND type = 'match_code_nomate' AND link = ?",
                        (p["user_id"], g1_link)).fetchone():
                    # Einmal pro Turnier: der Code läuft, aber ohne Mate gibt es keinen
                    create_notification(conn, p["user_id"], "match_code_nomate", f"🔑 {name}: Code ist raus – dein Mate fehlt",
                                        "Lade ihn ein, dann bekommst du den Code fürs nächste Spiel.", link=g1_link)
                if p["user_id"] in skip or p["user_id"] in quals:
                    continue
                create_notification(conn, p["user_id"], "match_code", f"🔑 {name}: Der Code ist da!",
                                    f"Jetzt kopieren – {int(TOURNAMENT_CODE_SHOW_FOR.total_seconds() // 60)} Minuten sichtbar.",
                                    link=f"round:{rid}")


def start_postponed_games_now(conn, round_ids):
    """Für ein Spiel, das mangels Code automatisch verschoben wurde, ist der Code jetzt
    da: sofort los statt bis zum verschobenen Termin zu warten (Folgespiele rücken mit
    wieder nach vorn, die Abstände bleiben). Committet nicht."""
    go = (datetime.now(timezone.utc) + MATCH_CODE_REVEAL_BEFORE).replace(microsecond=0)
    for rid in round_ids:
        full = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone()
        if full and full["match_code"] and full["status"] == "open" and (full["postponed_count"] or 0) > 0 \
                and parse_iso(full["starts_at"]) > go:
            reschedule_from(conn, full, go, notify=False)
            conn.execute("UPDATE scrim_rounds SET match_code_set_at = ? WHERE id = ?", (now_iso(), rid))


@app.route("/api/admin/matches/<int:round_id>/code", methods=["POST"])
@admin_required
def api_admin_matches_set_code(round_id):
    """Der Admin legt in Fortnite eine benutzerdefinierte (Custom-)Runde mit
    einem selbst gewählten Schlüssel an und trägt diesen Schlüssel hier ein --
    kein Map-Code. Angezeigt wird er nur angemeldeten Teilnehmern dieser Runde
    (s. api_match_detail_player), damit nur Turnier-Teilnehmer beitreten können."""
    data = request.get_json(silent=True) or {}
    code = (data.get("code") or "").strip()
    conn = get_db()
    round_row = conn.execute("SELECT id, tournament_id, match_code FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not round_row:
        conn.close()
        return jsonify({"error": "Runde nicht gefunden."}), 404
    # Nur bei einem wirklich anderen Schlüssel: Der Zeitpunkt bestimmt, ab wann das
    # Spiel "dran" ist. Ein erneutes Speichern desselben Schlüssels mitten im Match
    # würde sonst alle Replays dieses Matches als "zu früh" aussortieren.
    if (code or None) != round_row["match_code"]:
        conn.execute("UPDATE scrim_rounds SET match_code = ?, match_code_set_at = ? WHERE id = ?",
                     (code or None, now_iso() if code else None, round_id))
        if code and round_row["tournament_id"]:
            tournament_code_entered(conn, [round_id])
        elif code:
            start_postponed_games_now(conn, [round_id])
    # Jedes Spiel eines Turniers hat seinen eigenen Schlüssel (wird pro Spiel
    # neu eingetragen) -- nichts wird auf andere Spiele übertragen.
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/admin/matches")
@admin_required
def api_admin_matches_list():
    conn = get_db()
    # Alle offenen Runden (auch wenn Turniere viele Spiele anlegen) + die letzten 150 übrigen.
    rows = conn.execute("SELECT * FROM scrim_rounds WHERE status = 'open' ORDER BY starts_at").fetchall() + \
        conn.execute("SELECT * FROM scrim_rounds WHERE status != 'open' ORDER BY starts_at DESC LIMIT 150").fetchall()
    counts = {r["round_id"]: r["c"] for r in conn.execute(
        "SELECT round_id, COUNT(*) AS c FROM scrim_participants GROUP BY round_id").fetchall()}
    tours = {t["id"]: t for t in conn.execute("SELECT id, title, format FROM tournaments").fetchall()}
    open_tours = {t["id"] for t in conn.execute("SELECT * FROM tournaments").fetchall() if tournament_open_lobby(t)}
    online, online_live = round_online_counts(conn)
    out = {
        "matches": [
            {
                "id": r["id"], "mode": r["mode"], "region": r["region"], "startsAt": r["starts_at"],
                "playerCount": counts.get(r["id"], 0),
                "onlineNow": online.get(r["id"], 0) if r["status"] == "open" else None,
                "onlineLive": r["id"] in online_live,
                **(dict(zip(("completeTeams", "completePlayers", "incompletePlayers"),
                            team_completeness(conn, r["id"], r["team_size"])))
                   if (r["team_size"] or 1) > 1 and r["status"] == "open" else {}),
                "openLobby": bool(r["tournament_id"]) and r["tournament_id"] in open_tours,
                "maxPlayers": r["max_players"], "minPlayers": r["min_players"], "entryFee": r["entry_fee"],
                "teamSize": r["team_size"], "reload": is_reload(r), "status": r["status"], "createdAt": r["created_at"],
                "completedAt": r["completed_at"], "cancelledAt": r["cancelled_at"], "matchCode": r["match_code"],
                "matchCodeSetAt": r["match_code_set_at"],
                "heldReason": HOLD_REASONS.get(r["held_reason"]) if r["status"] == "open" and r["held_reason"] else None,
                **admin_tournament_info(r),
                "prizePool": sum(round_prize_table(r).values()),
                "tournamentFormat": tours[r["tournament_id"]]["format"] if r["tournament_id"] in tours else None,
                "tournamentTitle": tours[r["tournament_id"]]["title"] if r["tournament_id"] in tours else None,
                "autoCompleteAt": (
                    (parse_iso(r["finished_at"]) + ROUND_AUTO_COMPLETE_DELAY).strftime("%Y-%m-%d %H:%M:%S")
                    if r["status"] == "open" and r["finished_at"] else None
                ),
            }
            for r in rows
        ]
    }
    conn.close()
    return jsonify(out)


@app.route("/api/admin/matches/online")
@admin_required
def api_admin_matches_online():
    conn = get_db()
    out, live = round_online_counts(conn)
    conn.close()
    return jsonify({"online": {str(k): v for k, v in out.items()}, "live": sorted(live)})


@app.route("/api/admin/matches/<int:round_id>")
@admin_required
def api_admin_match_detail(round_id):
    conn = get_db()
    round_row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not round_row:
        conn.close()
        return jsonify({"error": "Runde nicht gefunden."}), 404
    participants, resolve_placement = resolve_round_placements(conn, round_row)
    conn.close()

    auto_complete_at = None
    if round_row["status"] == "open" and round_row["finished_at"]:
        auto_complete_at = (parse_iso(round_row["finished_at"]) + ROUND_AUTO_COMPLETE_DELAY).strftime("%Y-%m-%d %H:%M:%S")

    participants_out = []
    for p in participants:
        placement, source = resolve_placement(p)
        participants_out.append({
            "userId": p["user_id"], "username": p["username"], "entryPaid": bool(p["entry_paid"]),
            "placement": placement, "placementSource": source,
            "epicMismatch": bool(p["epic_mismatch"]) and placement is None,
            "creditsWon": p["credits_won"],
            "status": p["status"], "teamId": p["team_id"], "teamName": p["team_name"],
            "banned": bool(p["banned"]), "checkedIn": bool(p["checked_in_at"]),
            "viaInvite": bool(p["via_invite"]) if "via_invite" in p.keys() else False,
        })

    return jsonify({
        "match": {
            "id": round_row["id"], "mode": round_row["mode"], "status": round_row["status"],
            "startsAt": round_row["starts_at"], "teamSize": round_row["team_size"],
            "minPlayers": round_row["min_players"], "maxPlayers": round_row["max_players"],
            "matchCode": round_row["match_code"], "autoCompleteAt": auto_complete_at,
            **admin_tournament_info(round_row),
        },
        "participants": participants_out,
    })


@app.route("/api/admin/matches/<int:round_id>/prize-table", methods=["POST"])
@admin_required
def api_admin_prize_table(round_id):
    """Preisverteilung einer Runde ändern -- auch nach dem Abschluss (danach die Ergebnisse neu
    speichern, dann wird die Differenz gebucht). Optional {"noticeTitle", "noticeBody"}: Meldung an
    alle Teilnehmer, die man wegklicken muss (ohne Rundenbezug, damit sie stehen bleibt)."""
    data = request.get_json(silent=True) or {}
    table = parse_prize_input(data.get("prizeBreakdown"))
    if not table:
        return jsonify({"error": "Ungültige Preisverteilung."}), 400
    conn = get_db()
    try:
        conn.execute("UPDATE scrim_rounds SET prize_json = ? WHERE id = ?",
                     (json.dumps({str(k): v for k, v in table.items()}), round_id))
        sent = 0
        if data.get("noticeTitle"):
            for p in conn.execute("SELECT user_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted'",
                                  (round_id,)).fetchall():
                create_notification(conn, p["user_id"], "sticky_notice", data["noticeTitle"][:120],
                                    (data.get("noticeBody") or "")[:600] or None)
                sent += 1
        conn.commit()
        return jsonify({"ok": True, "pool": sum(table.values()), "notified": sent})
    finally:
        conn.close()


@app.route("/api/admin/matches/<int:round_id>/results", methods=["POST"])
@admin_required
def api_admin_match_results(round_id):
    """Speichert Platzierungen für eine Runde -- funktioniert sowohl beim
    (mittlerweile optionalen) manuellen Erstabschluss als auch für spätere
    Korrekturen an einer bereits (automatisch oder manuell) abgeschlossenen
    Runde. Credits werden als Differenz zum bisherigen credits_won verbucht
    (nicht einfach addiert), damit ein wiederholter Aufruf mit denselben oder
    korrigierten Platzierungen niemals doppelt auszahlt."""
    data = request.get_json(silent=True) or {}
    placements = data.get("placements") or []

    conn = get_db()
    round_row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    if not round_row:
        conn.close()
        return jsonify({"error": "Runde nicht gefunden."}), 404
    if round_row["status"] == "cancelled":
        conn.close()
        return jsonify({"error": "Runde wurde storniert — Teilnahmegebühren wurden bereits erstattet."}), 400

    for entry in placements:
        user_id = entry.get("userId")
        placement = entry.get("placement")
        member = conn.execute(
            "SELECT credits_won, entry_paid, placement, entry_source FROM scrim_participants WHERE round_id = ? AND user_id = ? AND status = 'accepted'",
            (round_id, user_id),
        ).fetchone()
        if not member:
            continue
        credits_won = prize_share(conn, round_id, user_id, placement)
        if data.get("keepCredits"):
            # Nachträgliche Korrektur: niemandem etwas wegnehmen, nur nachzahlen
            credits_won = max(credits_won, member["credits_won"] or 0)
        delta = credits_won - (member["credits_won"] or 0)
        # Trägt der Admin (nach Prüfung durch den Support) eine Platzierung ein,
        # ist ein Epic-ID-Hinweis für diese Runde damit erledigt.
        conn.execute(
            "UPDATE scrim_participants SET placement = ?, credits_won = ?, "
            "epic_mismatch = CASE WHEN ? IS NOT NULL THEN 0 ELSE epic_mismatch END "
            "WHERE round_id = ? AND user_id = ?",
            (placement, credits_won, placement, round_id, user_id),
        )
        if delta != 0:
            add_round_winnings(conn, user_id, delta, member["entry_paid"], "match_reward", str(round_id),
                               entry_source=member["entry_source"])
        if placement and member["placement"] != placement:
            notify_round_result(conn, user_id, round_id, placement, credits_won)

    if round_row["status"] == "open" and not data.get("silent"):
        # Erstabschluss von Hand: wer danach keine Platzierung hat, erfährt warum.
        # ("silent": Ergebnisse kommen später per Replay nach -- keine Glocke.)
        parts = conn.execute("SELECT * FROM scrim_participants WHERE round_id = ?", (round_id,)).fetchall()
        notify_missing_placements(conn, round_row, parts, lambda part: (part["placement"], None))
    conn.execute(
        "UPDATE scrim_rounds SET status = 'completed', completed_at = COALESCE(completed_at, ?) WHERE id = ?",
        (now_iso(), round_id),
    )
    unlock_welcome_for_round(conn, round_id)
    tid = conn.execute("SELECT tournament_id FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()["tournament_id"]
    if tid:
        settle_tournament_if_done(conn, tid)
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/admin/payout-requests")
@admin_required
def api_admin_payout_requests():
    conn = get_db()
    rows = conn.execute(
        """
        SELECT payout_requests.*, users.username AS username,
               CASE WHEN payout_bank_details.user_id IS NULL THEN 0 ELSE 1 END AS has_bank_details,
               ec.display_name AS epic_name, ec.verified_at AS epic_verified_at
        FROM payout_requests
        JOIN users ON users.id = payout_requests.user_id
        LEFT JOIN payout_bank_details ON payout_bank_details.user_id = payout_requests.user_id
        LEFT JOIN epic_connections ec ON ec.user_id = payout_requests.user_id
        ORDER BY payout_requests.created_at ASC
        """
    ).fetchall()
    conn.close()
    return jsonify({
        "requests": [
            {
                "id": r["id"], "userId": r["user_id"], "username": r["username"],
                "amountCents": r["amount_cents"], "status": r["status"], "createdAt": r["created_at"],
                "hasBankDetails": bool(r["has_bank_details"]),
                "method": r["method"] or "bank", "giftBrand": r["gift_brand"],
                "giftLabel": GIFT_CARDS.get(r["gift_brand"] or "", {}).get("label"),
                "giftRegion": r["gift_region"], "giftCodeSet": bool(r["gift_code_encrypted"]),
                "paidBy": r["paid_by"], "paidAt": r["paid_at"], "seenAt": r["paid_seen_at"],
                "epicName": r["epic_name"], "epicVerified": bool(r["epic_verified_at"]),
            }
            for r in rows
        ]
    })


@app.route("/api/admin/payout-requests/<int:request_id>/bank-details")
@admin_required
def api_admin_payout_bank_details(request_id):
    """Entschlüsselte Bankdaten für EINE Auszahlungsanfrage — bewusst nicht Teil
    der normalen Listenansicht, sondern ein eigener Abruf, den man explizit
    auslöst. Jeder Abruf wird protokolliert (wer, wann, welche Anfrage), weil
    hier echte personenbezogene Zahlungsdaten offengelegt werden."""
    conn = get_db()
    request_row = conn.execute("SELECT user_id FROM payout_requests WHERE id = ?", (request_id,)).fetchone()
    if not request_row:
        conn.close()
        return jsonify({"error": "Anfrage nicht gefunden."}), 404
    bank_row = conn.execute(
        "SELECT * FROM payout_bank_details WHERE user_id = ?", (request_row["user_id"],)
    ).fetchone()
    if not bank_row:
        conn.close()
        return jsonify({"error": "Keine Bankdaten hinterlegt."}), 404

    conn.execute(
        "INSERT INTO payout_bank_detail_views (payout_request_id, admin_user_id) VALUES (?, ?)",
        (request_id, session["user_id"]),
    )
    conn.commit()
    conn.close()
    return jsonify({
        "bankDetails": {
            "accountHolder": " ".join(x for x in (bank_row["first_name"], bank_row["last_name"]) if x).strip(),
            "firstName": bank_row["first_name"],
            "lastName": bank_row["last_name"],
            "addressLine1": bank_row["address_line1"],
            "addressLine2": bank_row["address_line2"],
            "city": bank_row["city"],
            "postalCode": bank_row["postal_code"],
            "country": bank_row["country"],
            "iban": decrypt_secret(bank_row["iban_encrypted"]),
            "bic": decrypt_secret(bank_row["bic_encrypted"]) if bank_row["bic_encrypted"] else "",
        },
        "reference": f"ScrimPass Auszahlung #{request_id}",
    })


@app.route("/api/admin/payout-requests/<int:request_id>", methods=["POST"])
@admin_required
def api_admin_payout_requests_update(request_id):
    data = request.get_json(silent=True) or {}
    status = data.get("status")
    if status not in ("approved", "rejected", "paid"):
        return jsonify({"error": "Ungültiger Status."}), 400

    conn = get_db()
    row = conn.execute("SELECT * FROM payout_requests WHERE id = ?", (request_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Anfrage nicht gefunden."}), 404

    # "Ausgezahlt" ist der Schritt, der bestätigt, dass die echte Überweisung
    # bereits gemacht wurde — deshalb erst nach "Genehmigt" möglich (kein
    # Direktsprung von "Ausstehend"), und wer es markiert hat wird festgehalten.
    # Guthabenkarte: Code eintragen ist die Auszahlung selbst -- geht auch direkt aus "Ausstehend".
    # Überweisung: weiter erst genehmigen, dann (nach der echten Überweisung) als ausgezahlt markieren.
    if status == "paid" and row["status"] != "approved" and not (row["status"] == "pending" and (row["method"] or "bank") == "giftcard"):
        conn.close()
        return jsonify({"error": "Erst genehmigen, bevor sie als ausgezahlt markiert werden kann."}), 400
    # Abgelehnt = Tokens gehen zurück -- das darf nur vor der Auszahlung passieren, und eine
    # abgelehnte (schon erstattete) Anfrage darf nicht wieder genehmigt werden (sonst doppelt).
    if status == "rejected" and row["status"] not in ("pending", "approved", "rejected"):
        conn.close()
        return jsonify({"error": "Diese Auszahlung ist schon erledigt und kann nicht mehr abgelehnt werden."}), 400
    if status == "approved" and row["status"] not in ("pending", "approved"):
        conn.close()
        return jsonify({"error": "Nur offene Anfragen können genehmigt werden."}), 400
    if status in ("approved", "paid") and row["status"] == "pending" and not conn.execute(
        "SELECT 1 FROM epic_connections WHERE user_id = ? AND verified_at IS NOT NULL", (row["user_id"],)
    ).fetchone():
        conn.close()
        return jsonify({"error": "Das Epic-Konto dieses Spielers ist noch nicht bestätigt – prüfe zuerst sein Bestätigungsvideo (Bereich „Epic-Bestätigungen“)."}), 400
    gift = (row["method"] or "bank") == "giftcard"
    if status == "paid" and gift:
        code = " ".join(str(data.get("giftCode") or "").split())[:200]
        if len(code) < 6:
            conn.close()
            return jsonify({"error": "Trag den vollständigen Code der Guthabenkarte ein."}), 400
        conn.execute("UPDATE payout_requests SET gift_code_encrypted = ? WHERE id = ?", (encrypt_secret(code), request_id))
    if status == "paid":
        conn.execute(
            "UPDATE payout_requests SET paid_by = ?, paid_at = ?, paid_seen_at = NULL WHERE id = ?",
            (session["user_id"], now_iso(), request_id),
        )
        # Bleibt oben rechts stehen, bis man sie wegdrückt -- dazu kommt beim Spieler das große Fenster
        if gift:
            label = GIFT_CARDS.get(row["gift_brand"] or "", {}).get("label", "Guthabenkarte")
            create_notification(
                conn, row["user_id"], "payout_paid", "Dein Gutscheincode ist da",
                f"Deine {label}-Karte über {format_euro_cents(row['amount_cents'])} ist bereit. "
                f"Den Code findest du auch unter Profil → Auszahlung.", link="profile:payout",
            )
        else:
            create_notification(
                conn, row["user_id"], "payout_paid", "Auszahlung überwiesen",
                f"Deine Auszahlung über {format_euro_cents(row['amount_cents'])} ist überwiesen – "
                f"je nach Bank ist das Geld in 1–2 Werktagen auf deinem Konto.", link="profile:payout",
            )
    if status == "rejected" and row["status"] != "rejected":
        # Zurück aufs Token-Konto (angefangene Euro aufgerundet -- ältere Anfragen kamen aus dem Guthaben)
        add_credits(conn, row["user_id"], -(-(row["amount_cents"] + (row["fee_cents"] or 0)) // 100), "payout_rejected", str(request_id))
        reason = (data.get("reason") or "").strip()[:300]
        create_notification(
            conn, row["user_id"], "payout_rejected", "Auszahlung abgelehnt",
            f"Deine Auszahlung über {format_euro_cents(row['amount_cents'])} wurde abgelehnt"
            + (f": {reason.rstrip('.!? ')}." if reason else ".")
            + " Die Tokens sind wieder auf deinem Konto.", link="profile:payout",
        )
    if status == "approved" and row["status"] == "pending":
        create_notification(
            conn, row["user_id"], "payout_approved", "Auszahlung genehmigt",
            f"Deine Auszahlung über {format_euro_cents(row['amount_cents'])} ist genehmigt – "
            + ("dein Gutscheincode folgt." if gift else "die Überweisung folgt."),
            link="profile:payout",
        )

    conn.execute("UPDATE payout_requests SET status = ? WHERE id = ?", (status, request_id))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/admin/epic-verifications")
@admin_required
def api_admin_epic_verifications():
    """Eingereichte Bestätigungsvideos (zuerst die offenen) plus die letzten Entscheidungen."""
    conn = get_db()
    rows = conn.execute(
        """
        SELECT v.*, u.username, ec.epic_account_id AS linked_epic_id, ec.display_name AS epic_name,
               ec.verified_at AS epic_verified_at
        FROM epic_verifications v
        LEFT JOIN users u ON u.id = v.user_id
        LEFT JOIN epic_connections ec ON ec.user_id = v.user_id
        WHERE v.status = 'pending' OR (v.status IN ('approved', 'rejected') AND v.reviewed_at IS NOT NULL)
        ORDER BY CASE WHEN v.status = 'pending' THEN 0 ELSE 1 END, COALESCE(v.reviewed_at, v.submitted_at) DESC
        LIMIT 60
        """
    ).fetchall()
    conn.close()
    return jsonify({"verifications": [
        {
            "id": r["id"], "userId": r["user_id"], "username": r["username"],
            "epicAccountId": public_epic_id(r["epic_account_id"]), "epicName": r["epic_name"],
            "stillLinked": bool(r["linked_epic_id"] and r["linked_epic_id"].lower() == r["epic_account_id"].lower()),
            "status": r["status"], "submittedAt": r["submitted_at"],
            "reviewedAt": r["reviewed_at"], "note": r["note"],
            "videoUrl": f"/api/admin/epic-verifications/{r['id']}/video" if r["video_file"] else None,
            "videoLink": r["video_link"],
        }
        for r in rows
    ]})


@app.route("/api/admin/epic-verifications/<int:verification_id>/video")
@admin_required
def api_admin_epic_verification_video(verification_id):
    conn = get_db()
    row = conn.execute("SELECT video_file FROM epic_verifications WHERE id = ?", (verification_id,)).fetchone()
    conn.close()
    if not row or not row["video_file"]:
        return jsonify({"error": "Video nicht gefunden."}), 404
    return send_from_directory(EPIC_VERIFY_DIR, row["video_file"], conditional=True)


@app.route("/api/admin/epic-verifications/<int:verification_id>", methods=["POST"])
@admin_required
def api_admin_epic_verification_decide(verification_id):
    data = request.get_json(silent=True) or {}
    decision = data.get("decision")
    note = (data.get("note") or "").strip()[:500] or None
    if decision not in ("approve", "reject"):
        return jsonify({"error": "Ungültige Entscheidung."}), 400
    conn = get_db()
    row = conn.execute("SELECT * FROM epic_verifications WHERE id = ?", (verification_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Nicht gefunden."}), 404
    if row["status"] != "pending":
        conn.close()
        return jsonify({"error": "Darüber wurde schon entschieden."}), 400
    if decision == "approve":
        if not epic_id_known(row["epic_account_id"]):
            # Nur der Name war eingetragen: der Admin übernimmt die Konto-ID aus dem Video.
            account_id, id_error = parse_epic_account_id(data.get("epicAccountId"))
            if id_error:
                conn.close()
                return jsonify({"error": "Trag die Epic-Konto-ID aus dem Video ein: " + id_error,
                                "code": "epic_id_required"}), 400
            if not fill_epic_account_id(conn, row["user_id"], account_id, None, "video"):
                conn.rollback()
                conn.close()
                return jsonify({"error": "Diese Konto-ID ist bereits mit einem anderen ScrimPass-Konto verknüpft "
                                         "oder dem Spieler ist inzwischen schon eine ID zugeordnet."}), 400
            row = conn.execute("SELECT * FROM epic_verifications WHERE id = ?", (verification_id,)).fetchone()
        cur = conn.execute(
            "UPDATE epic_connections SET verified_at = ? WHERE user_id = ? AND lower(epic_account_id) = lower(?)",
            (now_iso(), row["user_id"], row["epic_account_id"]),
        )
        if cur.rowcount == 0:
            conn.close()
            return jsonify({"error": "Dieses Epic-Konto ist nicht mehr mit dem Spieler verknüpft."}), 400
        create_notification(
            conn, row["user_id"], "epic_verified", "Epic-Konto bestätigt",
            "Dein Epic-Konto ist bestätigt. Deine Auszahlungen können jetzt bearbeitet werden.", link="profile:payout",
        )
    else:
        create_notification(
            conn, row["user_id"], "epic_rejected", "Epic-Bestätigung abgelehnt",
            "Dein Bestätigungsvideo reicht leider nicht aus"
            + (f": {note.rstrip('.!? ')}." if note else ".")
            + " Lade bitte ein neues Video hoch.", link="profile:payout",
        )
    delete_epic_verification_video(row["video_file"])
    conn.execute(
        "UPDATE epic_verifications SET status = ?, video_file = NULL, note = ?, reviewed_at = ?, reviewed_by = ? WHERE id = ?",
        ("approved" if decision == "approve" else "rejected", note, now_iso(), session["user_id"], verification_id),
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


# Spielerliste im Admin-Bereich: wer ist mit welchem Epic-Konto verknüpft und
# wofür angemeldet. Gezeigt werden Runden/Turniere, die offen sind oder in den
# letzten ADMIN_PLAYER_RECENT_DAYS stattgefunden haben.
ADMIN_PLAYER_RECENT_DAYS = 14


def _admin_recent_rounds(conn):
    since = (datetime.now(timezone.utc) - timedelta(days=ADMIN_PLAYER_RECENT_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    return conn.execute(
        "SELECT * FROM scrim_rounds WHERE status = 'open' OR starts_at >= ? ORDER BY starts_at DESC, id DESC",
        (since,),
    ).fetchall()


def _admin_event_of(row, trows):
    """Eintrag für die Filterliste bzw. die Spalte "Angemeldet für": ein Turnier
    zählt als EIN Ereignis (alle Spiele zusammen), eine einzelne Runde als eins."""
    if row["tournament_id"]:
        trow = trows.get(row["tournament_id"])
        title = (trow["title"] if trow and trow["title"] else None) or row["title"] or f"Turnier #{row['tournament_id']}"
        return f"t{row['tournament_id']}", "tournament", title
    return f"r{row['id']}", "round", f"{round_display_name(row)} (#{row['id']})"


@app.route("/api/admin/player-filters")
@admin_required
def api_admin_player_filters():
    """Auswahl für den Filter der Spielerliste: Turniere und einzelne Runden,
    die offen sind oder kürzlich stattgefunden haben (neueste zuerst)."""
    conn = get_db()
    rounds = _admin_recent_rounds(conn)
    trows = {r["id"]: r for r in conn.execute("SELECT * FROM tournaments").fetchall()}
    events = {}
    for r in rounds:
        key, kind, name = _admin_event_of(r, trows)
        ev = events.setdefault(key, {"key": key, "kind": kind, "name": name, "startsAt": r["starts_at"],
                                     "open": False, "teamSize": r["team_size"] or 1})
        ev["open"] = ev["open"] or r["status"] == "open"
        if r["starts_at"] and (not ev["startsAt"] or r["starts_at"] < ev["startsAt"]):
            ev["startsAt"] = r["starts_at"]     # beim Turnier: Start des ersten Spiels
    conn.close()
    ordered = sorted(events.values(), key=lambda e: (not e["open"], e["startsAt"] or ""), reverse=False)
    # offene zuerst (früheste zuerst), danach vergangene (neueste zuerst)
    open_ev = sorted([e for e in ordered if e["open"]], key=lambda e: e["startsAt"] or "")
    past_ev = sorted([e for e in ordered if not e["open"]], key=lambda e: e["startsAt"] or "", reverse=True)
    return jsonify({"events": open_ev + past_ev, "recentDays": ADMIN_PLAYER_RECENT_DAYS})


@app.route("/api/admin/players")
@admin_required
def api_admin_players():
    """Spielerliste: ScrimPass-Name, Epic-Name (Fortnite), Epic-Konto-ID, Status
    der Verknüpfung und wofür der Spieler angemeldet ist.
    filter: "" (alle mit Epic-Konto oder aktueller Anmeldung) | "t<Turnier-ID>" | "r<Runden-ID>"
    q: Suche in ScrimPass-Name, Epic-Name und Epic-Konto-ID."""
    flt = (request.args.get("filter") or "").strip()
    q = (request.args.get("q") or "").strip().lower()
    conn = get_db()
    rounds = _admin_recent_rounds(conn)
    trows = {r["id"]: r for r in conn.execute("SELECT * FROM tournaments").fetchall()}
    round_by_id = {r["id"]: r for r in rounds}
    if flt.startswith("t") and flt[1:].isdigit():
        scope_ids = [r["id"] for r in conn.execute(
            "SELECT id FROM scrim_rounds WHERE tournament_id = ?", (int(flt[1:]),)).fetchall()]
    elif flt.startswith("r") and flt[1:].isdigit():
        scope_ids = [int(flt[1:])]
    else:
        flt, scope_ids = "", None
    for rid in scope_ids or []:
        if rid not in round_by_id:
            row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone()
            if row:
                round_by_id[rid] = row

    reg_round_ids = scope_ids if scope_ids is not None else list(round_by_id)
    regs = {}
    if reg_round_ids:
        marks = ",".join("?" * len(reg_round_ids))
        for p in conn.execute(
            f"""SELECT sp.user_id, sp.round_id, sp.status, sp.placement, sp.epic_mismatch, sp.checked_in_at,
                       teams.name AS team_name
                FROM scrim_participants sp LEFT JOIN teams ON teams.id = sp.team_id
                WHERE sp.round_id IN ({marks}) AND sp.status IN ('accepted', 'pending')""",
            reg_round_ids,
        ).fetchall():
            row = round_by_id.get(p["round_id"])
            if not row:
                continue
            key, kind, name = _admin_event_of(row, trows)
            ev = regs.setdefault(p["user_id"], {}).setdefault(key, {
                "key": key, "kind": kind, "name": name, "open": False, "startsAt": row["starts_at"],
                "pending": False, "teamName": p["team_name"], "epicMismatch": False, "clientActive": False,
            })
            ev["open"] = ev["open"] or row["status"] == "open"
            ev["pending"] = ev["pending"] or p["status"] == "pending"
            ev["epicMismatch"] = ev["epicMismatch"] or bool(p["epic_mismatch"])
            ev["clientActive"] = ev["clientActive"] or bool(p["checked_in_at"])
            if row["starts_at"] and (not ev["startsAt"] or row["starts_at"] < ev["startsAt"]):
                ev["startsAt"] = row["starts_at"]

    if scope_ids is not None:
        user_ids = list(regs)
    else:
        # alle mit Epic-Konto + alle mit einer Anmeldung für eine offene Runde
        user_ids = {r["user_id"] for r in conn.execute("SELECT user_id FROM epic_connections").fetchall()}
        user_ids |= {uid for uid, evs in regs.items() if any(e["open"] for e in evs.values())}
        user_ids = list(user_ids)
    players = []
    if user_ids:
        marks = ",".join("?" * len(user_ids))
        rows = conn.execute(
            f"""SELECT u.id, u.username, u.banned, ec.epic_account_id, ec.display_name, ec.source, ec.verified_at
                FROM users u LEFT JOIN epic_connections ec ON ec.user_id = u.id
                WHERE u.id IN ({marks})""",
            user_ids,
        ).fetchall()
        for r in rows:
            hay = " ".join(str(x or "") for x in (r["username"], r["display_name"], r["epic_account_id"])).lower()
            if q and q not in hay:
                continue
            evs = sorted(regs.get(r["id"], {}).values(), key=lambda e: (not e["open"], e["startsAt"] or ""))
            if scope_ids is None:
                evs = [e for e in evs if e["open"]]      # ohne Filter nur aktuelle Anmeldungen
            players.append({
                "userId": r["id"], "username": r["username"], "banned": bool(r["banned"]),
                "epicName": r["display_name"], "epicAccountId": public_epic_id(r["epic_account_id"]),
                "epicSource": r["source"], "epicVerified": bool(r["verified_at"]),
                "registrations": evs,
            })
    conn.close()
    players.sort(key=lambda x: ((x["username"] or "").casefold()))
    return jsonify({"filter": flt, "players": players, "count": len(players)})


SUPPORT_TOPICS = {
    # Kategorien aus dem Support-Menü
    "placement", "epic", "client", "tournament", "payout", "account", "general",
    # Ursachen einer fehlenden Platzierung (Knopf direkt in der Runde)
    "epic_mismatch", "not_in_recording", "partial_recording", "client_outdated", "no_recording_client", "no_recording",
}


@app.route("/api/support", methods=["POST"])
@limiter.limit("10 per hour")
@login_required
def api_support_create():
    """Nachricht an den Support aus der Seite heraus. Landet im Admin-Bereich
    ("Support-Nachrichten"); die Antwort bekommt der Spieler als Benachrichtigung."""
    user_id = session["user_id"]
    data = request.get_json(silent=True) or {}
    subject = " ".join(str(data.get("subject") or "").split())[:120]
    message = str(data.get("message") or "").strip()
    topic = data.get("topic") if data.get("topic") in SUPPORT_TOPICS else "general"
    round_id = data.get("roundId")
    if not subject:
        return jsonify({"error": "Bitte gib einen Betreff an."}), 400
    if len(message) < 5:
        return jsonify({"error": "Bitte beschreib kurz dein Anliegen."}), 400
    if len(message) > 2000:
        return jsonify({"error": "Bitte kürzer fassen (höchstens 2000 Zeichen)."}), 400
    conn = get_db()
    if not (isinstance(round_id, int) and not isinstance(round_id, bool) and conn.execute(
            "SELECT 1 FROM scrim_participants WHERE round_id = ? AND user_id = ?", (round_id, user_id)).fetchone()):
        round_id = None
    conn.execute(
        "INSERT INTO support_messages (user_id, round_id, topic, subject, message, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (user_id, round_id, topic, subject, message, now_iso()),
    )
    who = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
    for admin_id in ADMIN_USER_IDS:
        create_notification(
            conn, admin_id, "support_new", "Neue Support-Nachricht",
            f"{(who['username'] if who and who['username'] else 'Ein Spieler')}: {subject}", link="admin:support",
        )
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/admin/support")
@admin_required
def api_admin_support_list():
    conn = get_db()
    rows = conn.execute(
        """
        SELECT s.*, u.username, ec.epic_account_id, ec.display_name AS epic_name, r.title AS title,
               r.team_size, r.tournament_id, r.game_no
        FROM support_messages s
        LEFT JOIN users u ON u.id = s.user_id
        LEFT JOIN epic_connections ec ON ec.user_id = s.user_id
        LEFT JOIN scrim_rounds r ON r.id = s.round_id
        ORDER BY CASE WHEN s.status = 'open' THEN 0 ELSE 1 END, s.created_at DESC
        LIMIT 400
        """
    ).fetchall()
    conn.close()
    out = []
    for r in rows:
        round_name = None
        if r["round_id"]:
            round_name = round_display_name(r) + f" (#{r['round_id']})"
        out.append({
            "id": r["id"], "userId": r["user_id"], "username": r["username"],
            "epicName": r["epic_name"], "epicAccountId": public_epic_id(r["epic_account_id"]),
            "roundId": r["round_id"], "roundName": round_name, "topic": r["topic"],
            "subject": r["subject"], "message": r["message"], "status": r["status"],
            "reply": r["reply"], "createdAt": r["created_at"], "repliedAt": r["replied_at"],
        })
    return jsonify({"messages": out})


@app.route("/api/admin/support/<int:message_id>/repop", methods=["POST"])
@admin_required
def api_admin_support_repop(message_id):
    """Die Glocken-Meldung zur Support-Antwort nochmal oben rechts stehen lassen
    (bis der Spieler sie wegklickt), auch wenn sie schon einmal aufgeploppt war."""
    conn = get_db()
    msg = conn.execute("SELECT user_id FROM support_messages WHERE id = ?", (message_id,)).fetchone()
    if not msg:
        conn.close()
        return jsonify({"error": "Nachricht nicht gefunden."}), 404
    n = conn.execute("SELECT id FROM notifications WHERE user_id = ? AND type = 'support_reply' ORDER BY id DESC LIMIT 1",
                     (msg["user_id"],)).fetchone()
    if not n:
        conn.close()
        return jsonify({"error": "Keine Antwort-Benachrichtigung gefunden."}), 404
    conn.execute("UPDATE notifications SET popped_at = NULL, read_at = NULL WHERE id = ?", (n["id"],))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "notificationId": n["id"]})


@app.route("/api/admin/support/<int:message_id>", methods=["POST"])
@admin_required
def api_admin_support_update(message_id):
    """Antworten (geht als Benachrichtigung an den Spieler) oder als erledigt markieren."""
    data = request.get_json(silent=True) or {}
    reply = str(data.get("reply") or "").strip()[:2000]
    done = bool(data.get("done"))
    conn = get_db()
    row = conn.execute("SELECT * FROM support_messages WHERE id = ?", (message_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Nachricht nicht gefunden."}), 404
    if "editReply" in data:
        # Schon gesendete Antwort bearbeiten: Text ersetzen, auch in der Benachrichtigung des Spielers
        new = str(data.get("editReply") or "").strip()[:6000]
        if not new:
            conn.close()
            return jsonify({"error": "Die Antwort darf nicht leer sein."}), 400
        conn.execute("UPDATE support_messages SET reply = ? WHERE id = ?", (new, message_id))
        n = conn.execute(
            "SELECT id FROM notifications WHERE user_id = ? AND type = 'support_reply' AND title LIKE ? ORDER BY id DESC LIMIT 1",
            (row["user_id"], f"%{row['subject']}")).fetchone()
        if n:
            conn.execute("UPDATE notifications SET body = ? WHERE id = ?", (new[:2000], n["id"]))
        conn.commit()
        conn.close()
        return jsonify({"ok": True, "notificationUpdated": bool(n)})
    if reply:
        # Beantwortet = erledigt (archiviert). Schreibt der Spieler zurück, kommt das als neue Nachricht.
        # Eine spätere Antwort auf dieselbe Nachricht wird als Ergänzung angehängt.
        addendum = bool(row["reply"])
        full = (row["reply"] + f"\n\n— Ergänzung ({datetime.now(timezone.utc).strftime('%d.%m. %H:%M')} UTC):\n" + reply) if addendum else reply
        conn.execute(
            "UPDATE support_messages SET reply = ?, status = 'answered', replied_at = ?, replied_by = ? WHERE id = ?",
            (full[:6000], now_iso(), session["user_id"], message_id),
        )
        create_notification(conn, row["user_id"], "support_reply",
                            f"{'Ergänzung' if addendum else 'Antwort'} vom Support: {row['subject']}", reply,
                            link=f"round:{row['round_id']}" if row["round_id"] else None)
    elif done:
        conn.execute("UPDATE support_messages SET status = 'done' WHERE id = ?", (message_id,))
    else:
        conn.close()
        return jsonify({"error": "Bitte eine Antwort schreiben oder als erledigt markieren."}), 400
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/admin/epic-change-requests")
@admin_required
def api_admin_epic_change_requests():
    conn = get_db()
    rows = conn.execute(
        """
        SELECT r.*, u.username, ec.epic_account_id AS linked_id, ec.display_name AS linked_name,
               ec.verified_at AS linked_verified
        FROM epic_change_requests r
        LEFT JOIN users u ON u.id = r.user_id
        LEFT JOIN epic_connections ec ON ec.user_id = r.user_id
        WHERE r.status = 'open' OR r.decided_at >= ?
        ORDER BY CASE WHEN r.status = 'open' THEN 0 ELSE 1 END, COALESCE(r.decided_at, r.created_at) DESC
        LIMIT 60
        """,
        ((datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S"),),
    ).fetchall()
    out = []
    for r in rows:
        taken_by = None
        if r["status"] == "open" and r["new_epic_id"]:
            other = conn.execute(
                "SELECT u.username FROM epic_connections ec LEFT JOIN users u ON u.id = ec.user_id "
                "WHERE lower(ec.epic_account_id) = lower(?) AND ec.user_id != ?",
                (r["new_epic_id"], r["user_id"]),
            ).fetchone()
            taken_by = (other["username"] or "ein anderes Konto") if other else None
        out.append({
            "id": r["id"], "userId": r["user_id"], "username": r["username"], "kind": r["kind"],
            "currentEpicId": public_epic_id(r["linked_id"] or r["current_epic_id"]), "currentName": r["linked_name"] or r["current_name"],
            "currentVerified": bool(r["linked_verified"]),
            "newEpicId": r["new_epic_id"], "newName": r["new_name"], "message": r["message"],
            "status": r["status"], "createdAt": r["created_at"], "decidedAt": r["decided_at"], "note": r["note"],
            "newIdTakenBy": taken_by,
        })
    conn.close()
    return jsonify({"requests": out})


@app.route("/api/admin/epic-change-requests/<int:request_id>", methods=["POST"])
@admin_required
def api_admin_epic_change_decide(request_id):
    """Änderungsanfrage übernehmen oder ablehnen. Eine neue Konto-ID gilt danach
    als unbestätigt (vor der nächsten Auszahlung neues Video bzw. Epic-Login)."""
    data = request.get_json(silent=True) or {}
    decision = data.get("decision")
    note = (data.get("note") or "").strip()[:300] or None
    if decision not in ("apply", "reject"):
        return jsonify({"error": "Ungültige Entscheidung."}), 400
    conn = get_db()
    req = conn.execute("SELECT * FROM epic_change_requests WHERE id = ?", (request_id,)).fetchone()
    if not req:
        conn.close()
        return jsonify({"error": "Anfrage nicht gefunden."}), 404
    if req["status"] != "open":
        conn.close()
        return jsonify({"error": "Darüber wurde schon entschieden."}), 400
    user_id = req["user_id"]
    link = conn.execute("SELECT * FROM epic_connections WHERE user_id = ?", (user_id,)).fetchone()
    if decision == "apply":
        if req["kind"] == "remove":
            if link:
                conn.execute("DELETE FROM epic_connections WHERE user_id = ?", (user_id,))
                close_epic_verifications(conn, user_id, "closed", "Verknüpfung auf Wunsch entfernt", session["user_id"])
            body = "Deine Epic-Verknüpfung wurde wie gewünscht entfernt. Du kannst jetzt ein anderes Epic-Konto eintragen."
        else:
            if not link:
                conn.close()
                return jsonify({"error": "Der Spieler hat kein Epic-Konto mehr verknüpft."}), 400
            new_id = (req["new_epic_id"] or link["epic_account_id"]).lower()
            new_name = req["new_name"] or link["display_name"]
            id_changes = new_id != link["epic_account_id"].lower()
            if id_changes and conn.execute(
                    "SELECT 1 FROM epic_connections WHERE lower(epic_account_id) = ? AND user_id != ?",
                    (new_id, user_id)).fetchone():
                conn.close()
                return jsonify({"error": "Diese Epic-Konto-ID ist schon mit einem anderen ScrimPass-Konto verknüpft."}), 400
            key = epic_name_key(new_name)
            for row in conn.execute(
                    "SELECT display_name FROM epic_connections WHERE user_id != ?", (user_id,)).fetchall():
                if epic_name_key(row["display_name"]) == key:
                    conn.close()
                    return jsonify({"error": "Dieser Epic-Anzeigename ist schon mit einem anderen ScrimPass-Konto verknüpft."}), 400
            if id_changes:
                # Neues Konto: unbestätigt, alte Bestätigungsvideos gelten nicht mehr.
                conn.execute(
                    "UPDATE epic_connections SET epic_account_id = ?, display_name = ?, source = 'manual', "
                    "verified_at = NULL, connected_at = ? WHERE user_id = ?",
                    (new_id, new_name, now_iso(), user_id),
                )
                close_epic_verifications(conn, user_id, "closed", "Epic-Konto geändert", session["user_id"])
            else:
                conn.execute("UPDATE epic_connections SET display_name = ? WHERE user_id = ?", (new_name, user_id))
            body = "Deine Änderung am Epic-Konto wurde übernommen."
            if id_changes:
                body += " Die neue Konto-ID ist noch unbestätigt – vor deiner nächsten Auszahlung bestätigst du sie per Video."
        conn.execute(
            "UPDATE epic_change_requests SET status = 'done', decided_at = ?, decided_by = ?, note = ? WHERE id = ?",
            (now_iso(), session["user_id"], note, request_id),
        )
        create_notification(conn, user_id, "epic_change_done", "Epic-Änderung übernommen", body, link="profile:connections")
        if req["kind"] != "remove":
            rescore_after_name_change(conn, user_id, user_recent_tournament_games(conn, user_id))
    else:
        conn.execute(
            "UPDATE epic_change_requests SET status = 'rejected', decided_at = ?, decided_by = ?, note = ? WHERE id = ?",
            (now_iso(), session["user_id"], note, request_id),
        )
        create_notification(
            conn, user_id, "epic_change_rejected", "Epic-Änderung abgelehnt",
            "Deine Änderungsanfrage zum Epic-Konto wurde abgelehnt" + (f": {note.rstrip('.!? ')}." if note else "."), link="profile:connections",
        )
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/admin/epic-links")
@admin_required
def api_admin_epic_links():
    """Epic-Verknüpfungen suchen (Benutzername, Epic-Name oder Epic-Konto-ID) --
    für Support-Fälle wie „mein Epic-Konto hängt an einem fremden Konto“."""
    q = (request.args.get("q") or "").strip().lower()
    if len(q) < 2:
        return jsonify({"links": []})
    like = f"%{q}%"
    conn = get_db()
    rows = conn.execute(
        """
        SELECT ec.*, u.username FROM epic_connections ec LEFT JOIN users u ON u.id = ec.user_id
        WHERE lower(u.username) LIKE ? OR lower(ec.display_name) LIKE ? OR lower(ec.epic_account_id) LIKE ?
        ORDER BY ec.connected_at DESC LIMIT 20
        """,
        (like, like, like),
    ).fetchall()
    conn.close()
    return jsonify({"links": [
        {
            "userId": r["user_id"], "username": r["username"], "epicAccountId": public_epic_id(r["epic_account_id"]),
            "epicName": r["display_name"], "source": r["source"], "verified": bool(r["verified_at"]),
            "connectedAt": r["connected_at"],
        }
        for r in rows
    ]})


@app.route("/api/admin/client-status")
@admin_required
def api_admin_client_status():
    """SP-Client eines Spielers ({"username"}): verbunden, Version, zuletzt aktiv, Streamer?"""
    name = (request.args.get("username") or "").strip()
    conn = get_db()
    try:
        u = conn.execute("SELECT id, username, is_streamer FROM users WHERE username = ? COLLATE NOCASE", (name,)).fetchone()
        if not u:
            return jsonify({"error": "Spieler nicht gefunden."}), 404
        tokens = [{"version": r["client_version"], "lastUsed": r["last_used_at"], "created": r["created_at"]}
                  for r in conn.execute("SELECT client_version, last_used_at, created_at FROM client_tokens WHERE user_id = ?",
                                        (u["id"],)).fetchall()]
        return jsonify({"username": u["username"], "streamer": bool(u["is_streamer"]), "tokens": tokens,
                        "now": now_iso()})
    finally:
        conn.close()


@app.route("/api/admin/users/<user_id>/code-plain", methods=["POST"])
@admin_required
def api_admin_code_plain(user_id):
    """Support: diesem Spieler den Match-Code immer im Klartext zeigen ({"on": true/false})."""
    on = bool((request.get_json(silent=True) or {}).get("on", True))
    conn = get_db()
    n = conn.execute("UPDATE users SET code_plain = ? WHERE id = ?", (1 if on else 0, user_id)).rowcount
    conn.commit()
    conn.close()
    return jsonify({"ok": bool(n), "on": on})


@app.route("/api/admin/users/<user_id>/epic/unlink", methods=["POST"])
@admin_required
def api_admin_epic_unlink(user_id):
    """Epic-Verknüpfung über den Support entfernen (Spieler können das nicht selbst)."""
    conn = get_db()
    row = conn.execute("SELECT display_name FROM epic_connections WHERE user_id = ?", (user_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Dieser Spieler hat kein Epic-Konto verknüpft."}), 404
    open_rounds = conn.execute(
        "SELECT COUNT(*) AS c FROM scrim_participants sp JOIN scrim_rounds r ON r.id = sp.round_id "
        "WHERE sp.user_id = ? AND sp.status = 'accepted' AND r.status = 'open'", (user_id,)
    ).fetchone()["c"]
    conn.execute("DELETE FROM epic_connections WHERE user_id = ?", (user_id,))
    close_epic_verifications(conn, user_id, "closed", "Verknüpfung vom Support entfernt", session["user_id"])
    conn.execute("UPDATE epic_change_requests SET status = 'closed', decided_at = ?, decided_by = ? "
                 "WHERE user_id = ? AND status = 'open'", (now_iso(), session["user_id"], user_id))
    create_notification(
        conn, user_id, "epic_removed", "Epic-Konto entfernt",
        f"„{row['display_name']}“ wurde entfernt – trag dein richtiges Epic-Konto ein.", link="profile:connections",
        )
    conn.commit()
    conn.close()
    # openRounds: der Spieler ist noch für so viele offene Runden angemeldet -- ohne
    # neu eingetragenes Epic-Konto lassen sich seine Ergebnisse dort nicht zuordnen.
    return jsonify({"ok": True, "openRounds": open_rounds})


@app.route("/api/reports", methods=["POST"])
@limiter.limit("5 per hour")  # Spam-Schutz für Cheat-Meldungen
@login_required
def api_reports_create():
    user_id = session["user_id"]
    reported_name = (request.form.get("reportedName") or "").strip()
    description = (request.form.get("description") or "").strip()
    clip_link = (request.form.get("clipLink") or "").strip()
    if not reported_name:
        return jsonify({"error": "Bitte gib den Fortnite-/Benutzernamen des gemeldeten Spielers an."}), 400
    if not description:
        return jsonify({"error": "Bitte beschreibe kurz, was vorgefallen ist."}), 400

    photos = request.files.getlist("photos")
    saved_paths = []
    for photo in photos[:5]:
        if not photo or not photo.filename:
            continue
        ext = photo.filename.rsplit(".", 1)[-1].lower() if "." in photo.filename else ""
        if ext not in ALLOWED_IMAGE_EXTENSIONS:
            continue
        safe_name = f"{secrets.token_hex(16)}.{ext}"
        photo.save(UPLOADS_DIR / safe_name)
        saved_paths.append(safe_name)
    # Video direkt hochladen (wie bei der Epic-Bestätigung) -- im Admin-Center abspielbar
    video_name = None
    video = request.files.get("video")
    if video and video.filename:
        vext = video.filename.rsplit(".", 1)[-1].lower() if "." in video.filename else ""
        if vext not in ALLOWED_VIDEO_EXTENSIONS:
            return jsonify({"error": "Erlaubt sind Videos als MP4, MOV, WEBM oder MKV."}), 400
        video_name = f"{secrets.token_hex(16)}.{vext}"
        video.save(UPLOADS_DIR / video_name)
    if clip_link and not clip_link.lower().startswith(("http://", "https://")):
        clip_link = "https://" + clip_link if "." in clip_link and " " not in clip_link else ""

    conn = get_db()
    cur = conn.execute(
        "INSERT INTO cheat_reports (reporter_user_id, reported_name, description, clip_link, video_file) VALUES (?, ?, ?, ?, ?)",
        (user_id, reported_name, description, clip_link or None, video_name),
    )
    report_id = cur.lastrowid
    for path in saved_paths:
        conn.execute(
            "INSERT INTO cheat_report_photos (report_id, file_path) VALUES (?, ?)",
            (report_id, path),
        )
    reporter = conn.execute("SELECT username FROM users WHERE id = ?", (session["user_id"],)).fetchone()
    notify_admins(conn, "announcement", "🚩 Neue Cheater/Teamer-Meldung",
                  f"{(reporter['username'] if reporter else None) or 'Ein Spieler'} meldet {reported_name}: {description[:120]}")
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "id": report_id})


@app.route("/api/admin/reports")
@admin_required
def api_admin_reports_list():
    conn = get_db()
    rows = conn.execute(
        """
        SELECT cheat_reports.*, users.username AS reporter_username
        FROM cheat_reports
        JOIN users ON users.id = cheat_reports.reporter_user_id
        ORDER BY cheat_reports.created_at DESC
        """
    ).fetchall()
    reports = []
    for r in rows:
        photos = conn.execute(
            "SELECT id, file_path FROM cheat_report_photos WHERE report_id = ?", (r["id"],)
        ).fetchall()
        reports.append({
            "id": r["id"],
            "reporterUsername": r["reporter_username"],
            "reportedName": r["reported_name"],
            "description": r["description"],
            "clipLink": r["clip_link"],
            "status": r["status"],
            "createdAt": r["created_at"],
            "photos": [{"id": p["id"], "url": f"/api/admin/reports/photo/{p['id']}"} for p in photos],
            "videoUrl": f"/api/admin/reports/{r['id']}/video" if ("video_file" in r.keys() and r["video_file"]) else None,
        })
    conn.close()
    return jsonify({"reports": reports})


@app.route("/api/admin/reports/<int:report_id>/video")
@admin_required
def api_admin_report_video(report_id):
    conn = get_db()
    row = conn.execute("SELECT video_file FROM cheat_reports WHERE id = ?", (report_id,)).fetchone()
    conn.close()
    if not row or not row["video_file"]:
        return jsonify({"error": "Video nicht gefunden."}), 404
    return send_from_directory(UPLOADS_DIR, row["video_file"], conditional=True)


@app.route("/api/admin/reports/photo/<int:photo_id>")
@admin_required
def api_admin_report_photo(photo_id):
    conn = get_db()
    row = conn.execute("SELECT file_path FROM cheat_report_photos WHERE id = ?", (photo_id,)).fetchone()
    conn.close()
    if not row:
        return jsonify({"error": "Foto nicht gefunden."}), 404
    return send_from_directory(UPLOADS_DIR, row["file_path"])


@app.route("/api/admin/reports/<int:report_id>", methods=["POST"])
@admin_required
def api_admin_reports_update(report_id):
    data = request.get_json(silent=True) or {}
    status = data.get("status")
    if status not in ("open", "reviewed", "dismissed"):
        return jsonify({"error": "Ungültiger Status."}), 400
    conn = get_db()
    rep_row = conn.execute("SELECT reporter_user_id, reported_name, status FROM cheat_reports WHERE id = ?",
                           (report_id,)).fetchone()
    conn.execute("UPDATE cheat_reports SET status = ? WHERE id = ?", (status, report_id))
    if rep_row and rep_row["status"] != status and status in ("reviewed", "dismissed"):
        create_notification(
            conn, rep_row["reporter_user_id"], "report_done", "Deine Meldung wurde bearbeitet",
            (f"Danke! Wir kümmern uns um „{rep_row['reported_name']}“." if status == "reviewed"
             else f"Danke! Bei „{rep_row['reported_name']}“ haben wir keinen Verstoß gefunden."),
        )
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


REPLAY_STATUS_LABEL = {
    "pending": "Wird ausgewertet …",
    "applied": "Übernommen",
    "nothing_written": "Ausgewertet, nichts Neues übernommen",
    "no_match_found": "Passt zu keiner Runde",
    "better_round_found": "Falsche Runde vermutet",
    "invalid_data": "Keine auswertbaren Daten",
    "round_not_open": "Runde nicht mehr offen",
    "parse_failed": "Konnte nicht gelesen werden",
}


@app.route("/api/admin/replay-uploads")
@admin_required
def api_admin_replay_uploads_list():
    """Manuelle Web-Uploads (Fallback-Feature, siehe api_manual_upload_replay) —
    Übersicht für den Admin-Bereich."""
    conn = get_db()
    rows = conn.execute(
        """
        SELECT manual_replay_uploads.*, users.username, scrim_rounds.mode, scrim_rounds.starts_at
        FROM manual_replay_uploads
        JOIN users ON users.id = manual_replay_uploads.user_id
        JOIN scrim_rounds ON scrim_rounds.id = manual_replay_uploads.round_id
        ORDER BY manual_replay_uploads.uploaded_at DESC
        """
    ).fetchall()
    conn.close()
    uploads = [
        {
            "id": r["id"],
            "roundId": r["round_id"],
            "roundMode": r["mode"],
            "roundStartsAt": r["starts_at"],
            "username": r["username"],
            "originalFilename": r["original_filename"],
            "uploadedAt": r["uploaded_at"],
            "status": r["status"],
            "statusLabel": REPLAY_STATUS_LABEL.get(r["status"], r["status"]),
        }
        for r in rows
    ]
    return jsonify({"uploads": uploads})


@app.route("/api/admin/replay-uploads/<int:upload_id>")
@admin_required
def api_admin_replay_upload_detail(upload_id):
    conn = get_db()
    r = conn.execute(
        """
        SELECT manual_replay_uploads.*, users.username, scrim_rounds.mode, scrim_rounds.starts_at
        FROM manual_replay_uploads
        JOIN users ON users.id = manual_replay_uploads.user_id
        JOIN scrim_rounds ON scrim_rounds.id = manual_replay_uploads.round_id
        WHERE manual_replay_uploads.id = ?
        """,
        (upload_id,),
    ).fetchone()
    conn.close()
    if not r:
        return jsonify({"error": "Upload nicht gefunden."}), 404
    return jsonify({
        "id": r["id"],
        "roundId": r["round_id"],
        "roundMode": r["mode"],
        "roundStartsAt": r["starts_at"],
        "username": r["username"],
        "originalFilename": r["original_filename"],
        "uploadedAt": r["uploaded_at"],
        "status": r["status"],
        "statusLabel": REPLAY_STATUS_LABEL.get(r["status"], r["status"]),
        "detail": r["detail"],
        # Die Datei selbst kann fehlen: überflüssige Uploads werden nicht gespeichert,
        # und wird die Festplatte knapp, weichen die ältesten ausgewerteten Dateien.
        "fileAvailable": bool(r["stored_path"]) and (MANUAL_REPLAYS_DIR / r["stored_path"]).is_file(),
        "downloadUrl": f"/api/admin/replay-uploads/{r['id']}/download",
    })


@app.route("/api/admin/replay-uploads/<int:upload_id>/download")
@admin_required
def api_admin_replay_upload_download(upload_id):
    conn = get_db()
    row = conn.execute(
        "SELECT stored_path, original_filename FROM manual_replay_uploads WHERE id = ?", (upload_id,)
    ).fetchone()
    conn.close()
    if not row:
        return jsonify({"error": "Upload nicht gefunden."}), 404
    return send_from_directory(
        MANUAL_REPLAYS_DIR, row["stored_path"], as_attachment=True,
        download_name=row["original_filename"] or "replay.replay",
    )


@app.route("/api/admin/problem-reports")
@admin_required
def api_admin_problem_reports_list():
    conn = get_db()
    rows = conn.execute(
        """
        SELECT round_problem_reports.*, users.username, scrim_rounds.mode, scrim_rounds.starts_at
        FROM round_problem_reports
        JOIN users ON users.id = round_problem_reports.user_id
        JOIN scrim_rounds ON scrim_rounds.id = round_problem_reports.round_id
        ORDER BY round_problem_reports.created_at DESC
        """
    ).fetchall()
    conn.close()
    return jsonify({
        "reports": [
            {
                "id": r["id"], "roundId": r["round_id"], "roundMode": r["mode"], "roundStartsAt": r["starts_at"],
                "username": r["username"], "description": r["description"], "status": r["status"],
                "createdAt": r["created_at"],
            }
            for r in rows
        ]
    })


@app.route("/api/admin/problem-reports/<int:report_id>", methods=["POST"])
@admin_required
def api_admin_problem_reports_update(report_id):
    data = request.get_json(silent=True) or {}
    status = data.get("status")
    if status not in ("open", "resolved"):
        return jsonify({"error": "Ungültiger Status."}), 400
    conn = get_db()
    conn.execute("UPDATE round_problem_reports SET status = ? WHERE id = ?", (status, report_id))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/admin/users/<user_id>/ban", methods=["POST"])
@admin_required
def api_admin_ban_user(user_id):
    data = request.get_json(silent=True) or {}
    reason = (data.get("reason") or "").strip() or None
    round_id = data.get("roundId")

    conn = get_db()
    user_row = conn.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user_row:
        conn.close()
        return jsonify({"error": "Nutzer nicht gefunden."}), 404

    conn.execute(
        "UPDATE users SET banned = 1, ban_reason = ?, banned_at = ? WHERE id = ?",
        (reason, now_iso(), user_id),
    )

    # War der gebannte Spieler in der angegebenen Runde platziert, rücken alle
    # dahinter Platzierten eine Position nach vorne (2. wird 1., 3. wird 2., ...)
    # und ihr Preisgeld wird entsprechend ihrer neuen Platzierung neu berechnet.
    if round_id:
        banned_participant = conn.execute(
            "SELECT * FROM scrim_participants WHERE round_id = ? AND user_id = ?",
            (round_id, user_id),
        ).fetchone()
        if banned_participant and banned_participant["placement"]:
            banned_placement = banned_participant["placement"]

            # Preisgeld beim gebannten Spieler zurückbuchen (nicht unter 0) und
            # aus der Platzierung nehmen (disqualifiziert, kein Platz mehr).
            # Aus demselben Topf, in den es ursprünglich eingezahlt wurde
            # (bezahlte Teilnahme -> credits, Free-Join -> free_credits).
            if banned_participant["credits_won"]:
                current_balance = (
                    get_credits(conn, user_id) if banned_participant["entry_paid"]
                    else get_free_credits(conn, user_id)
                )
                revoke_amount = min(banned_participant["credits_won"], current_balance)
                if revoke_amount > 0:
                    add_round_winnings(
                        conn, user_id, -revoke_amount, banned_participant["entry_paid"],
                        "cheat_ban_prize_revoked", str(round_id),
                        entry_source=banned_participant["entry_source"],
                    )
            conn.execute(
                "UPDATE scrim_participants SET credits_won = 0, placement = NULL WHERE round_id = ? AND user_id = ?",
                (round_id, user_id),
            )

            # Alle nachfolgenden Platzierungen um eins nach vorne rücken.
            behind = conn.execute(
                "SELECT * FROM scrim_participants WHERE round_id = ? AND placement > ? ORDER BY placement ASC",
                (round_id, banned_placement),
            ).fetchall()
            for participant in behind:
                new_placement = participant["placement"] - 1
                new_credits = prize_share(conn, round_id, participant["user_id"], new_placement)
                delta = new_credits - (participant["credits_won"] or 0)
                if delta != 0:
                    add_round_winnings(
                        conn, participant["user_id"], delta, participant["entry_paid"],
                        "cheat_ban_prize_reassigned", str(round_id),
                        entry_source=participant["entry_source"],
                    )
                conn.execute(
                    "UPDATE scrim_participants SET placement = ?, credits_won = ? WHERE round_id = ? AND user_id = ?",
                    (new_placement, new_credits, round_id, participant["user_id"]),
                )

    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/admin/users/<user_id>/unban", methods=["POST"])
@admin_required
def api_admin_unban_user(user_id):
    conn = get_db()
    conn.execute(
        "UPDATE users SET banned = 0, ban_reason = NULL, banned_at = NULL WHERE id = ?",
        (user_id,),
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/admin/matches/<int:round_id>/notice", methods=["POST"])
@admin_required
def api_admin_matches_notice(round_id):
    """Wichtige Meldung an alle Angemeldeten einer Runde. Als 'sticky_notice'
    bleibt das Pop-up oben rechts stehen (auch nach Neuladen), bis der Spieler
    es über das X schließt."""
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()[:200]
    body = (data.get("body") or "").strip()[:2000] or None
    if not title:
        return jsonify({"error": "Titel fehlt."}), 400
    ntype = "sticky_notice" if data.get("sticky", True) else "announcement"
    conn = get_db()
    if not conn.execute("SELECT 1 FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone():
        conn.close()
        return jsonify({"error": "Runde nicht gefunden."}), 404
    if data.get("update"):
        # Text der schon verschickten Meldung dieser Runde ändern (statt eine zweite zu schicken) --
        # wer sie schon weggeklickt hat, bekommt sie nicht noch einmal.
        n = conn.execute("UPDATE notifications SET title = ?, body = ? WHERE type = ? AND link = ?",
                         (title, body, ntype, f"round:{round_id}")).rowcount
        conn.commit()
        conn.close()
        return jsonify({"ok": True, "updated": n})
    if data.get("replace"):
        # Ältere Meldungen dieser Runde verschwinden (gelten als weggeklickt) -- die neue ersetzt sie.
        conn.execute("UPDATE notifications SET popped_at = COALESCE(popped_at, ?), read_at = COALESCE(read_at, ?) "
                     "WHERE type = ? AND link = ?", (now_iso(), now_iso(), ntype, f"round:{round_id}"))
    # Optional mehrere Runden auf einmal ({"alsoRounds": [..]}): jeder bekommt die Meldung nur einmal
    rids = [round_id] + [int(x) for x in (data.get("alsoRounds") or []) if str(x).isdigit()]
    uids = [r["user_id"] for r in conn.execute(
        f"SELECT DISTINCT user_id FROM scrim_participants WHERE round_id IN ({','.join('?' * len(rids))}) AND status = 'accepted'",
        rids).fetchall()]
    for uid in uids:
        create_notification(conn, uid, ntype, title, body, link=f"round:{round_id}")
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "recipients": len(uids)})


@app.route("/api/admin/announcements", methods=["POST"])
@admin_required
def api_admin_announcements_create():
    """Verschickt eine Glocken-Benachrichtigung an ALLE bekannten Nutzer
    (jede Zeile in users -- entsteht schon beim ersten eingeloggten Request,
    siehe login_required). Kein Broadcast-Mechanismus, sondern schlicht eine
    Notification-Zeile pro Empfänger, genau wie bei Team-Einladungen/
    Auszahlungen -- bei der aktuellen Nutzerzahl unproblematisch."""
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()
    body = (data.get("body") or "").strip()
    if not title:
        return jsonify({"error": "Titel fehlt."}), 400
    if len(title) > 200:
        return jsonify({"error": "Titel zu lang (max. 200 Zeichen)."}), 400
    if len(body) > 2000:
        return jsonify({"error": "Text zu lang (max. 2000 Zeichen)."}), 400

    # {"sticky": true}: Meldung oben rechts mit Ton, bleibt stehen, bis man sie wegklickt
    ntype = "sticky_notice" if data.get("sticky") else "announcement"
    conn = get_db()
    # {"audience": "payout_pending"}: nur an Nutzer mit offener Auszahlungsanfrage
    if data.get("audience") == "payout_pending":
        user_ids = [r["user_id"] for r in conn.execute(
            "SELECT DISTINCT user_id FROM payout_requests WHERE status = 'pending'").fetchall()]
    else:
        user_ids = [r["id"] for r in conn.execute("SELECT id FROM users").fetchall()]
    conn.executemany(
        "INSERT INTO notifications (user_id, type, title, body) VALUES (?, ?, ?, ?)",
        [(uid, ntype, title, body or None) for uid in user_ids],
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "recipients": len(user_ids)})


init_db()
recover_deleted_nosam_tournament()
recover_pending_replays()
cleanup_orphan_verification_videos()

try:
    import sys as _sys
    import scrimtokens_backend
    scrimtokens_backend.init(app, _sys.modules[__name__])
except ImportError:
    pass
except Exception:  # ein Fehler bei Scrim Tokens darf nie ScrimPass selbst lahmlegen
    app.logger.exception("Scrim Tokens konnte nicht geladen werden")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    app.run(host="0.0.0.0", port=port, debug=True)
