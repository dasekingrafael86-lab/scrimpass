"""Scrim Tokens – Match-Server (Teil der lokalen Vorschau, wird von scrimtokens_backend.init geladen).

Ablauf eines Matches:
  Suche (st_queue) -> Match gefunden (status 'accept', alle müssen in 60 s annehmen)
  -> 'live' (Adden, Host öffnet unsere Realistics-Map, First to 5; Melden erst nach 10 Min.)
  -> Meldung: "gewonnen" (der andere hat 5 Min. zum Bestätigen, ohne Antwort zählt sie) oder
     "verloren" (sofort entschieden) – beide "gewonnen" oder "Problem melden" -> 'support' (Admin entscheidet)
  -> 'done' (Tokens für die Sieger: die ersten 3 Siege je 0,50, danach 0,20; Stream-Bonus ×1,5 ab 5 Zuschauern)
     oder 'void' (annulliert / nicht angenommen).

Es gibt kein Tageslimit und keine Obergrenze pro Gegner. Die Suche nimmt bevorzugt Gegner, gegen die man zuletzt
nicht gespielt hat; nach über einer Minute Wartezeit darf ein bekannter wieder kommen, aber nie dreimal in Folge.
Fristen werden "nebenbei" bei jeder Anfrage aufgelöst (tick) – es braucht keinen eigenen Hintergrund-Prozess.
"""
import json
import random
import secrets
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import jsonify, request, send_file, session

BERLIN = ZoneInfo("Europe/Berlin")
MODES = {"1v1": 1, "2v2": 2, "3v3": 3}
# 0,50 Tokens pro Sieg in den ERSTEN 2 MATCHES eines Spielers (Sieg oder Niederlage zählt als Match), danach 0,20.
# Gilt je Spieler: wer gegen einen Neuen spielt, bekommt nur seinen eigenen Satz (Rafael, 31.12.2026).
PAY_WIN, PAY_BONUS, BONUS_WINS = 0.20, 0.50, 2
PAYOUT_MIN = 10
# Turniere (K.-o.-Baum auf unserer Map): wer gewinnt, kommt weiter; ungerade Zahl -> einer hat ein Freilos.
TOUR_CHECKIN_MIN = 30     # Check-in öffnet so viele Minuten vor dem Start (nur Eingecheckte kommen in den Baum)
TOUR_DRAW_MIN = 5         # so viele Minuten vor dem Start wird zufällig ausgelost, wer gegen wen spielt
TOUR_READY_SEC = 60       # "Bereit" pro Match -- wer nicht bestätigt, verliert kampflos
TOUR_VOTE_SEC = 60        # meldet einer "gewonnen", hat der andere so lange zum Bestätigen/Widersprechen
UNDO_SEC = 15          # so lange lässt sich eine Meldung (gewonnen/verloren) zurücknehmen – erst danach zählt sie
VOTE_MIN, REPORT_AFTER_MIN, FIRST_TO = 5, 7, 5
ACCEPT_SEC, DECLINE_BAN_SEC = 60, 120
# Gegen Win-Farming (Rafael, 30.12.2026): wer in deinen letzten RECENT_N Matches gegen dich (oder dein Team) gespielt hat,
# kommt nicht direkt wieder -- auch nicht nach Wartezeit, und Spieler für Spieler verglichen (Duo/Trio: jedes Mitglied).
# Dazu: gegen dieselbe Person höchstens PAIR_PAID_PER_DAY bezahlte Siege pro Tag.
REPEAT_AFTER_SEC, RECENT_N, PAIR_PAID_PER_DAY = 60, 2, 2
CONVERT_FEE_PCT, CONVERT_STEP = 20, 5
BANK_FEE_PCT, GIFT_FEE_TOKENS = 7, 1
CHAT_MAX = 200
REFERRAL_BONUS = 0.50
REFERRAL_LADDER = (3, 1.00)   # Steigerung: haben 3 geworbene Freunde gespielt, gibt es +1 Token extra (einmalig)
STREAK_DAYS, STREAK_BONUS = 7, 0.50
RANKS = [("Holz", 0), ("Bronze", 20), ("Silber", 30), ("Gold", 75), ("Platin", 150), ("Diamant", 300), ("Master", 500), ("Champion", 1000)]
REASONS = {"noshow": "Gegner ist nicht erschienen", "false": "Gegner meldet ein falsches Ergebnis",
           "cheat": "Regelverstoß oder Cheating", "tech": "Technisches Problem / Abbruch", "other": "Etwas anderes",
           "both": "Beide haben einen Sieg gemeldet"}
# Winter-Saison: vier Wochen, je 50 € in drei Kategorien (1 Token = 1 €)
# Saison: beginnt an dem Tag, an dem Scrim Tokens online geht (beim ersten Start gespeichert, oder ST_SEASON_START),
# jede Woche ist ein 7-Tage-Zyklus mit 50 € in drei Kategorien, eine Saison = 4 Wochen, danach startet die nächste.
SEASON_WEEKS = 4
# Rafael (2026-12-31): Map-Update -- Scrim Tokens (Suche + Turniere) erst ab Samstag 2.1.2027 15:00 Berlin spielbar.
# Admins dürfen vorher testen. Override: ST_LAUNCH_AT ("YYYY-MM-DD HH:MM:SS" UTC, leer/"0" = sofort).
LAUNCH_AT_DEFAULT = "2027-01-02 14:00:00"
# Das Let's Max Turnier (live id 1, war 31.12. 12:00 UTC) einmalig auf Sa 2.1. 18:00 Berlin verschieben.
TOUR_MOVE = (1, "2026-12-31 12:00:00", "2027-01-02 17:00:00")
# Rafael (2026-12-31): die erste Saison-Woche mit 50 € beginnt erst am Freitag, 8.1.2027 -- bis dahin können alle schon
# Ränge aufsteigen. Die erste Rang-Runde läuft deshalb ab dem Online-Gang (rank_start) bis zum Reset nach 8 Saison-Wochen.
SEASON_MOVE_FROM, SEASON_MOVE_TO = "2026-12-30", "2027-01-08"    # Online-Gang 30.12. -> erste Saison-Woche ab 8.1.
# Rang-Reset: alle 8 Wochen (56 Tage, am nächsten an 60 Tagen bei 7-Tage-Zyklen) – immer genau zum Ende jeder zweiten Saison.
# Gezählt werden die Siege seit dem letzten Reset. Für jeden erreichten Rang gibt es einmal pro Rang-Runde Tokens.
RANK_PERIOD_WEEKS = 8
# Master 50 / Champion 150 nach Rafaels Vorgabe (2026-12-28). Champion = 1000 Siege in 56 Tagen ≈ 18 Siege bzw. ≈ 36 Matches am Tag.
RANK_REWARDS = {"Bronze": 0.20, "Silber": 0.50, "Gold": 1.00, "Platin": 2.00, "Diamant": 4.00, "Master": 50.00, "Champion": 150.00}
SEASON_NAMES = ["Winter-Saison", "Frühlings-Saison", "Frühlings-Saison", "Sommer-Saison", "Sommer-Saison", "Sommer-Saison",
                "Herbst-Saison", "Herbst-Saison", "Herbst-Saison", "Winter-Saison", "Winter-Saison", "Winter-Saison"]
PRIZES = {"wins": [8, 4, 2.5, 1.5, 1, 1, 0.5, 0.5, 0.5, 0.5], "streak": [5, 3, 2, 1.5, 1, 1, 0.5, 0.5, 0.5],
          "matches": [5, 3, 2, 1.5, 1, 1, 0.5, 0.5, 0.5]}
CRIT_MIN_MATCHES, CRIT_MIN_OPPONENTS, CRIT_MIN_RANK = 20, 8, "Bronze"
# Aufgaben sind Stufen-Ketten: Stufe geschafft und abgeholt -> die nächste kommt, die Zählung beginnt wieder bei 0.
# Täglich höchstens 0,70 Tokens pro Kette (neu um Mitternacht), wöchentlich höchstens 0,80 (neu am Montag).
# „An 5 Tagen spielen“ hat nur eine Stufe (Tage lassen sich nicht neu zählen).
TASKS = {
    "d1": ("day", "play", [(3, 0.10), (5, 0.20), (10, 0.40)]),
    "d2": ("day", "win", [(2, 0.10), (5, 0.20), (10, 0.40)]),
    "d3": ("day", "team", [(1, 0.05), (3, 0.10), (5, 0.20)]),
    "w1": ("week", "win", [(15, 0.15), (25, 0.25), (40, 0.40)]),
    "w2": ("week", "upset", [(1, 0.10), (3, 0.20), (5, 0.40)]),
    "w3": ("week", "days", [(5, 0.30)]),
}

FMT = "%Y-%m-%d %H:%M:%S"


def now_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def ts(dt):
    return dt.strftime(FMT)


def parse(s):
    return datetime.strptime(s[:19], FMT) if s else None


def rank_for(wins):
    r = RANKS[0][0]
    for name, need in RANKS:
        if wins >= need:
            r = name
    return r


def rank_index(name):
    return [r[0] for r in RANKS].index(name) if name in [r[0] for r in RANKS] else 0


def round2(v):
    return round(v + 1e-9, 2)


def move_season(conn):
    """Rang-Runde 1 beginnt am Online-Gang; einmalig wird der Saisonstart vom Online-Gang (SEASON_MOVE_FROM)
    auf SEASON_MOVE_TO verschoben -- andere Startdaten bleiben unberührt. Committet nicht."""
    conn.execute("INSERT OR IGNORE INTO st_config (key, value) SELECT 'rank_start', value FROM st_config WHERE key = 'season_start'")
    flag = f"season_moved:{SEASON_MOVE_TO}"
    if conn.execute("SELECT 1 FROM st_config WHERE key = ?", (flag,)).fetchone():
        return
    cur = conn.execute("SELECT value FROM st_config WHERE key = 'season_start'").fetchone()
    if cur and cur[0] == SEASON_MOVE_FROM:
        conn.execute("UPDATE st_config SET value = ? WHERE key = 'season_start'", (SEASON_MOVE_TO,))
    conn.execute("INSERT INTO st_config (key, value) VALUES (?, ?)", (flag, datetime.now(BERLIN).strftime("%Y-%m-%d")))


def init(app, A, stb):
    """A = app-Modul, stb = scrimtokens_backend (für den Stream-Bonus)."""
    # Replay-Uploads sind groß: wie die anderen Upload-Endpunkte erst vollständig empfangen, nicht unter der Anfrage-Sperre
    A._UPLOAD_ENDPOINTS = frozenset(A._UPLOAD_ENDPOINTS | {"st_replay_upload", "st_clip_upload"})
    clip_dir = A.DATA_DIR / "uploads" / "st_clips"
    clip_dir.mkdir(parents=True, exist_ok=True)
    replay_dir = A.DATA_DIR / "uploads" / "st_replays"
    replay_dir.mkdir(parents=True, exist_ok=True)
    map_code = lambda: A.os.environ.get("ST_MAP_CODE", "7280-9361-9608")
    map_name = lambda: A.os.environ.get("ST_MAP_NAME", "Realistics")

    conn = A.get_db()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS st_wallets (
            user_id TEXT PRIMARY KEY, balance REAL NOT NULL DEFAULT 0, earned REAL NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS st_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, amount REAL NOT NULL, reason TEXT NOT NULL,
            ref TEXT, meta TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_st_ledger_user ON st_ledger(user_id, id);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_st_ledger_once ON st_ledger(user_id, reason, ref) WHERE ref IS NOT NULL AND reason IN ('win', 'stream_bonus', 'task', 'season_prize', 'referral', 'streak');
        CREATE TABLE IF NOT EXISTS st_queue (
            lead_id TEXT PRIMARY KEY, mode TEXT NOT NULL, team_id INTEGER, members TEXT NOT NULL,
            joined_at TEXT NOT NULL, wins INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS st_bans (user_id TEXT PRIMARY KEY, until TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS st_matches (
            id TEXT PRIMARY KEY, mode TEXT NOT NULL, status TEXT NOT NULL,
            created_at TEXT NOT NULL, accept_deadline TEXT, started_at TEXT, unlock_at TEXT,
            host_side TEXT, a_vote TEXT, b_vote TEXT, vote_deadline TEXT,
            winner TEXT, how TEXT, resolved_at TEXT, a_added INTEGER DEFAULT 0, b_added INTEGER DEFAULT 0,
            a_team_id INTEGER, b_team_id INTEGER, a_queued_at TEXT, b_queued_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_st_matches_status ON st_matches(status);
        CREATE TABLE IF NOT EXISTS st_match_players (
            match_id TEXT NOT NULL, user_id TEXT NOT NULL, side TEXT NOT NULL, accepted INTEGER DEFAULT 0,
            sp_name TEXT, epic_name TEXT, rank TEXT, wins_at_start INTEGER DEFAULT 0, paid REAL DEFAULT 0,
            PRIMARY KEY (match_id, user_id)
        );
        CREATE INDEX IF NOT EXISTS idx_st_mp_user ON st_match_players(user_id);
        CREATE TABLE IF NOT EXISTS st_chat (
            id INTEGER PRIMARY KEY AUTOINCREMENT, match_id TEXT NOT NULL, user_id TEXT, kind TEXT NOT NULL,
            text TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_st_chat_match ON st_chat(match_id, id);
        CREATE TABLE IF NOT EXISTS st_tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT, match_id TEXT NOT NULL, opened_by TEXT, reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open', decision TEXT, decided_by TEXT, note TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP, decided_at TEXT
        );
        CREATE TABLE IF NOT EXISTS st_replays (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER NOT NULL, user_id TEXT NOT NULL,
            filename TEXT NOT NULL, path TEXT NOT NULL, size INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS st_warnings (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, match_id TEXT, reason TEXT,
            created_by TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS st_teams (
            id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT NOT NULL, name TEXT NOT NULL, owner_id TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS st_team_members (
            team_id INTEGER NOT NULL, user_id TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'invited',
            invited_by TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (team_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS st_payouts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, kind TEXT NOT NULL, tokens REAL NOT NULL,
            amount_cents INTEGER NOT NULL DEFAULT 0, fee_cents INTEGER NOT NULL DEFAULT 0, sp_tokens INTEGER DEFAULT 0,
            gift_brand TEXT, gift_region TEXT, gift_code_encrypted TEXT, status TEXT NOT NULL DEFAULT 'pending',
            note TEXT, decided_by TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, decided_at TEXT
        );
        CREATE TABLE IF NOT EXISTS st_season_paid (week INTEGER PRIMARY KEY, paid_at TEXT, total REAL);
        CREATE TABLE IF NOT EXISTS st_config (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_st_ledger_rank ON st_ledger(user_id, reason, ref) WHERE ref IS NOT NULL AND reason = 'rank_reward';
        CREATE TABLE IF NOT EXISTS st_tournaments (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, host TEXT, mode TEXT NOT NULL DEFAULT '1v1',
            starts_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'signup', prizes TEXT NOT NULL DEFAULT '[]',
            currency TEXT NOT NULL DEFAULT 'sp', info TEXT, round_no INTEGER DEFAULT 0, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            started_at TEXT, finished_at TEXT, paid_at TEXT
        );
        CREATE TABLE IF NOT EXISTS st_tour_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT, tournament_id INTEGER NOT NULL, lead_id TEXT NOT NULL, team_id INTEGER,
            members TEXT NOT NULL, name TEXT, seed INTEGER, checked_in_at TEXT, status TEXT NOT NULL DEFAULT 'signed',
            out_round INTEGER, place INTEGER, prize REAL DEFAULT 0, byes INTEGER DEFAULT 0, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (tournament_id, lead_id)
        );
        CREATE TABLE IF NOT EXISTS st_tour_slots (
            id INTEGER PRIMARY KEY AUTOINCREMENT, tournament_id INTEGER NOT NULL, round_no INTEGER NOT NULL, slot_no INTEGER NOT NULL,
            a_entry INTEGER, b_entry INTEGER, match_id TEXT, winner_entry INTEGER, status TEXT NOT NULL DEFAULT 'live', how TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_st_tour_slots ON st_tour_slots(tournament_id, round_no);
        CREATE TABLE IF NOT EXISTS st_clips (
            id INTEGER PRIMARY KEY AUTOINCREMENT, match_id TEXT NOT NULL, user_id TEXT NOT NULL, filename TEXT,
            path TEXT NOT NULL, size INTEGER, mime TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS st_notified (user_id TEXT NOT NULL, key TEXT NOT NULL, at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (user_id, key));
        CREATE TABLE IF NOT EXISTS st_seen (user_id TEXT PRIMARY KEY, at REAL NOT NULL);
        """
    )
    # Vorläufige Meldungen: Zeitpunkt der Meldung, solange sie noch zurückgenommen werden kann (danach NULL = endgültig)
    have = {r[1] for r in conn.execute("PRAGMA table_info(st_matches)").fetchall()}
    for col in ("a_vote_at", "b_vote_at"):
        if col not in have:
            conn.execute(f"ALTER TABLE st_matches ADD COLUMN {col} TEXT")
    if "counted" not in have:                         # 0 = gedeckelter Sieg (Win-Farming) -> zählt für nichts
        conn.execute("ALTER TABLE st_matches ADD COLUMN counted INTEGER DEFAULT 1")
    if "drawn_at" not in {r[1] for r in conn.execute("PRAGMA table_info(st_tournaments)").fetchall()}:
        conn.execute("ALTER TABLE st_tournaments ADD COLUMN drawn_at TEXT")  # wann Runde 1 ausgelost wurde
    if "done_at" not in {r[1] for r in conn.execute("PRAGMA table_info(st_tour_slots)").fetchall()}:
        conn.execute("ALTER TABLE st_tour_slots ADD COLUMN done_at TEXT")   # wann das Turnier-Match entschieden war
    for col in ("tournament_id", "t_slot"):           # Turnier-Match: gehört zu Turnier/Baum-Feld
        if col not in have:
            conn.execute(f"ALTER TABLE st_matches ADD COLUMN {col} INTEGER")
    # Starttag der ersten Saison = Tag des ersten Starts (also der Online-Gang), außer ST_SEASON_START ist gesetzt
    conn.execute("INSERT OR IGNORE INTO st_config (key, value) VALUES ('season_start', ?)", (datetime.now(BERLIN).strftime("%Y-%m-%d"),))
    move_season(conn)
    conn.commit()
    conn.close()

    def rank_start_date():
        """Beginn der ersten Rang-Runde (Online-Gang). Nie später als der Saisonstart."""
        v = A.os.environ.get("ST_RANK_START")
        if not v:
            c = A.get_db()
            r = c.execute("SELECT value FROM st_config WHERE key = 'rank_start'").fetchone()
            c.close()
            v = r["value"] if r else None
        s0 = season_start_date()
        return min(datetime.strptime(v, "%Y-%m-%d"), s0) if v else s0

    def season_start_date():
        v = A.os.environ.get("ST_SEASON_START")
        if not v:
            c = A.get_db()
            r = c.execute("SELECT value FROM st_config WHERE key = 'season_start'").fetchone()
            c.close()
            v = r["value"] if r else datetime.now(BERLIN).strftime("%Y-%m-%d")
        return datetime.strptime(v, "%Y-%m-%d")

    # ---------------------------------------------------------------- Bausteine
    def uid():
        return session.get("user_id")

    def err(msg, status=400, **extra):
        return jsonify({"error": msg, **extra}), status

    def name_of(conn, user_id):
        r = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
        return (r["username"] if r and r["username"] else None) or "Spieler"

    def epic_of(conn, user_id):
        r = conn.execute("SELECT display_name FROM epic_connections WHERE user_id = ?", (user_id,)).fetchone()
        return r["display_name"] if r else None

    def wallet(conn, user_id):
        r = conn.execute("SELECT balance, earned FROM st_wallets WHERE user_id = ?", (user_id,)).fetchone()
        return (round2(r["balance"]), round2(r["earned"])) if r else (0.0, 0.0)

    def credit(conn, user_id, amount, reason, ref=None, meta=None):
        """Bucht Tokens (auch negativ). Einmal-Gutschriften (Sieg, Aufgabe …) sind per Index doppelt-sicher."""
        amount = round2(amount)
        try:
            conn.execute("INSERT INTO st_ledger (user_id, amount, reason, ref, meta) VALUES (?, ?, ?, ?, ?)",
                         (user_id, amount, reason, ref, meta))
        except A.sqlite3.IntegrityError:
            return False
        conn.execute("INSERT INTO st_wallets (user_id) VALUES (?) ON CONFLICT(user_id) DO NOTHING", (user_id,))
        before = conn.execute("SELECT balance FROM st_wallets WHERE user_id = ?", (user_id,)).fetchone()["balance"]
        if amount > 0 and before < PAYOUT_MIN <= before + amount:
            notify_once(conn, user_id, f"payout_ready:{datetime.now(BERLIN).strftime('%Y-%m-%d')}", "💶 Du kannst jetzt auszahlen",
                        f"Du hast {round2(before + amount):.2f} Tokens bei Scrim Tokens – aufs Konto, als Guthabenkarte oder in ScrimPass-Tokens.".replace(".", ",", 1))
        earn = amount if amount > 0 and reason not in ("payout_refund",) else 0
        conn.execute("UPDATE st_wallets SET balance = ROUND(balance + ?, 2), earned = ROUND(earned + ?, 2) WHERE user_id = ?",
                     (amount, earn, user_id))
        return True

    def notify_once(conn, user_id, key, title, body=None, link=None):
        """Glocke (wie bei ScrimPass) – pro Anlass genau einmal. Test-Gegner bekommen nichts."""
        if str(user_id).startswith("st_demo_"):
            return
        try:
            conn.execute("INSERT INTO st_notified (user_id, key) VALUES (?, ?)", (user_id, key))
        except A.sqlite3.IntegrityError:
            return
        A.create_notification(conn, user_id, "st_info", title, body, link=link)

    def stats_of(conn, user_id):
        """Siege/Niederlagen/Serien aus entschiedenen Matches (ohne annullierte)."""
        rows = conn.execute(
            """SELECT m.id, m.mode, m.winner, p.side, m.resolved_at FROM st_match_players p JOIN st_matches m ON m.id = p.match_id
               WHERE p.user_id = ? AND m.status = 'done' AND m.winner IN ('a','b') AND COALESCE(m.counted, 1) = 1 ORDER BY m.resolved_at""", (user_id,)).fetchall()
        res = ["w" if r["winner"] == r["side"] else "l" for r in rows]
        wins = res.count("w")
        best = cur = 0
        for x in res:
            cur = cur + 1 if x == "w" else 0
            best = max(best, cur)
        split = {m: [0, 0] for m in MODES}
        for r, x in zip(rows, res):
            split[r["mode"]][0 if x == "w" else 1] += 1
        ps, pe, _ = rank_period(now_utc())
        rank_wins = sum(1 for r, x in zip(rows, res) if x == "w" and ts(ps) <= r["resolved_at"] < ts(pe))
        return {"wins": wins, "losses": len(res) - wins, "streak": cur, "best": best, "form": res[-8:], "split": split,
                "rankWins": rank_wins, "rank": rank_for(rank_wins), "first": rows[0]["resolved_at"] if rows else None}

    def rank_period(now):
        """(Start, Ende, Nummer) der laufenden Rang-Runde – 8 Wochen ab dem Saisonstart, danach Reset."""
        w = current_week(now)
        k = 0 if w is None else w // RANK_PERIOD_WEEKS
        start = week_bounds(k * RANK_PERIOD_WEEKS)[0]
        if k == 0:                                     # erste Rang-Runde: schon ab dem Online-Gang, nicht erst ab Saisonstart
            start = rank_start_date().replace(tzinfo=BERLIN).astimezone(timezone.utc).replace(tzinfo=None)
        return start, week_bounds(k * RANK_PERIOD_WEEKS + RANK_PERIOD_WEEKS)[0], k

    def active_match_id(conn, user_id):
        r = conn.execute("""SELECT m.id FROM st_match_players p JOIN st_matches m ON m.id = p.match_id
                            WHERE p.user_id = ? AND m.status IN ('accept','live','support') ORDER BY m.created_at DESC LIMIT 1""",
                         (user_id,)).fetchone()
        return r["id"] if r else None

    def sys_msg(conn, match_id, text, kind="sys", user_id=None):
        conn.execute("INSERT INTO st_chat (match_id, user_id, kind, text) VALUES (?, ?, ?, ?)", (match_id, user_id, kind, text))

    def players(conn, match_id):
        return conn.execute("SELECT * FROM st_match_players WHERE match_id = ? ORDER BY side, rowid", (match_id,)).fetchall()

    def side_names(ps, side):
        return " · ".join(p["sp_name"] for p in ps if p["side"] == side)

    def team_members(conn, team_id):
        return [r["user_id"] for r in conn.execute(
            "SELECT user_id FROM st_team_members WHERE team_id = ? AND status = 'member' ORDER BY created_at", (team_id,)).fetchall()]

    # ---------------------------------------------------------------- Matchmaking
    def recent_opponents(conn, lead_id, n=10):
        """Gegner-Leads der letzten Matches (neueste zuerst)."""
        rows = conn.execute(
            """SELECT m.id, p.side FROM st_match_players p JOIN st_matches m ON m.id = p.match_id
               WHERE p.user_id = ? AND m.status IN ('live','support','done') ORDER BY m.created_at DESC, m.rowid DESC LIMIT ?""", (lead_id, n)).fetchall()
        out = []
        for r in rows:
            other = conn.execute("SELECT user_id FROM st_match_players WHERE match_id = ? AND side != ? ORDER BY rowid LIMIT 1",
                                 (r["id"], r["side"])).fetchone()
            if other:
                out.append(other["user_id"])
        return out

    def recent_opponent_players(conn, user_id, n=RECENT_N):
        """Alle Gegenspieler (jedes Mitglied) aus den letzten n echten Matches dieses Spielers."""
        rows = conn.execute("""SELECT m.id, p.side FROM st_match_players p JOIN st_matches m ON m.id = p.match_id
                               WHERE p.user_id = ? AND m.status IN ('live','support','done') AND m.tournament_id IS NULL
                               ORDER BY m.created_at DESC, m.rowid DESC LIMIT ?""", (user_id, n)).fetchall()
        out = set()
        for r in rows:
            out |= {x["user_id"] for x in conn.execute("SELECT user_id FROM st_match_players WHERE match_id = ? AND side != ?", (r["id"], r["side"]))}
        return out

    def pick_opponent(conn, e, others, now):
        """Bevorzugt ähnlich starke Gegner. Nie jemand, gegen den einer von uns in seinen letzten RECENT_N Matches
        gespielt hat (Spieler für Spieler, auch bei 2v2/3v3) -- auch nicht nach langer Wartezeit."""
        mine = set(json.loads(e["members"]))
        blocked = set()
        for u in mine:
            blocked |= recent_opponent_players(conn, u)
        cands = []
        for o in others:
            theirs = set(json.loads(o["members"]))
            if mine & theirs or blocked & theirs:
                continue
            if any(recent_opponent_players(conn, u) & mine for u in theirs):
                continue
            cands.append(o)
        cands.sort(key=lambda o: abs(o["wins"] - e["wins"]))
        return cands[0] if cands else None

    def run_matchmaking(conn, now):
        for mode in MODES:
            while True:
                q = conn.execute("SELECT * FROM st_queue WHERE mode = ? ORDER BY joined_at", (mode,)).fetchall()
                made = False
                for e in q:
                    o = pick_opponent(conn, e, [x for x in q if x["lead_id"] != e["lead_id"]], now)
                    if o:
                        create_match(conn, mode, e, o, now)
                        made = True
                        break
                if not made:
                    break

    def new_match_id(conn):
        while True:
            mid = "SC-" + str(random.randint(10000, 99999))
            if not conn.execute("SELECT 1 FROM st_matches WHERE id = ?", (mid,)).fetchone():
                return mid

    def create_match(conn, mode, a, b, now):
        mid = new_match_id(conn)
        conn.execute("""INSERT INTO st_matches (id, mode, status, created_at, accept_deadline, a_team_id, b_team_id, a_queued_at, b_queued_at)
                        VALUES (?, ?, 'accept', ?, ?, ?, ?, ?, ?)""",
                     (mid, mode, ts(now), ts(now + timedelta(seconds=ACCEPT_SEC)), a["team_id"], b["team_id"], a["joined_at"], b["joined_at"]))
        for side, e in (("a", a), ("b", b)):
            for u in json.loads(e["members"]):
                st = stats_of(conn, u)
                conn.execute("""INSERT INTO st_match_players (match_id, user_id, side, sp_name, epic_name, rank, wins_at_start)
                                VALUES (?, ?, ?, ?, ?, ?, ?)""", (mid, u, side, name_of(conn, u), epic_of(conn, u), st["rank"], st["rankWins"]))
            conn.execute("DELETE FROM st_queue WHERE lead_id = ?", (e["lead_id"],))
        return mid

    def start_match(conn, m, now):
        ps = players(conn, m["id"])
        host = random.choice(["a", "b"])
        conn.execute("UPDATE st_matches SET status = 'live', started_at = ?, unlock_at = ?, host_side = ? WHERE id = ?",
                     (ts(now), ts(now + timedelta(minutes=REPORT_AFTER_MIN)), host, m["id"]))
        hp = next(p for p in ps if p["side"] == host)
        other = next(p for p in ps if p["side"] != host)
        sys_msg(conn, m["id"], f"Match gefunden: {m['mode']} {side_names(ps, 'a')} gegen {side_names(ps, 'b')}. Viel Erfolg!")
        sys_msg(conn, m["id"], f"Host ist {hp['sp_name']}: öffnet die {map_name()}-Map ({map_code()}) und lädt {other['epic_name'] or other['sp_name']} ein. "
                               f"Tokens gibt's nur für Matches auf dieser Map.")

    # ---------------------------------------------------------------- Entscheiden & auszahlen
    def resolve(conn, m, winner, how, now):
        """winner: 'a' | 'b' | None (annulliert). Zahlt die Sieger aus (doppelt-sicher)."""
        if m["status"] in ("done", "void"):
            return
        if winner is None:
            conn.execute("UPDATE st_matches SET status = 'void', how = ?, resolved_at = ? WHERE id = ?", (how, ts(now), m["id"]))
            if m["tournament_id"]:
                sys_msg(conn, m["id"], "Das Match wurde annulliert – ihr spielt es neu.")
                tour_match_done(conn, m, None, how, now)
                return
            sys_msg(conn, m["id"], "Das Match wurde annulliert – es gibt keine Tokens.")
            return
        conn.execute("UPDATE st_matches SET status = 'done', winner = ?, how = ?, resolved_at = ? WHERE id = ?", (winner, how, ts(now), m["id"]))
        ps = players(conn, m["id"])
        farm_note = False
        if m["tournament_id"]:
            for p in ps:
                after_match_notes(conn, p["user_id"], p["side"] == winner)
            sys_msg(conn, m["id"], f"Sieg für {side_names(ps, winner)} – weiter in die nächste Runde. GG!")
            tour_match_done(conn, m, winner, how, now)
            return
        for p in ps:
            if p["side"] != winner:
                continue
            base = PAY_BONUS if matches_before(conn, p["user_id"], m["id"]) < BONUS_WINS else PAY_WIN
            if pair_paid_today(conn, p["user_id"], [x["user_id"] for x in ps if x["side"] != winner], m["id"]) >= PAY_LIMIT_PAIR():
                farm_note = True
                conn.execute("UPDATE st_matches SET counted = 0 WHERE id = ?", (m["id"],))
                conn.execute("UPDATE st_match_players SET paid = 0 WHERE match_id = ? AND user_id = ?", (m["id"], p["user_id"]))
                continue
            if credit(conn, p["user_id"], base, "win", m["id"], json.dumps({"bonus": base == PAY_BONUS})):
                bonus = 0.0
                try:
                    bonus = stb.stream_bonus_conn(conn, p["user_id"], base, m["id"])
                except Exception:
                    bonus = 0.0
                if bonus:
                    credit(conn, p["user_id"], bonus, "stream_bonus", m["id"])
                conn.execute("UPDATE st_match_players SET paid = ? WHERE match_id = ? AND user_id = ?", (round2(base + bonus), m["id"], p["user_id"]))
        for p in ps:
            referral_check(conn, p["user_id"])
            after_match_notes(conn, p["user_id"], p["side"] == winner)
        sys_msg(conn, m["id"], f"Sieg für {side_names(ps, winner)}. GG!")
        if farm_note:
            sys_msg(conn, m["id"], f"Gegen diesen Gegner gab es heute schon {PAY_LIMIT_PAIR()} bezahlte Siege – dieses Match bringt keine Tokens und zählt nicht für Rang, Aufgaben oder Saison. Spiel gegen andere, dann zählt wieder alles.")

    PAY_LIMIT_PAIR = lambda: PAIR_PAID_PER_DAY

    def pair_paid_today(conn, user_id, opponents, except_mid):
        """Wie viele bezahlte Siege hat user_id heute (Berliner Tag) schon gegen einen dieser Gegner geholt?"""
        if not opponents:
            return 0
        day_start = datetime.now(BERLIN).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).replace(tzinfo=None)
        marks = ",".join("?" * len(opponents))
        return conn.execute(f"""SELECT COUNT(DISTINCT m.id) c FROM st_matches m
                                JOIN st_match_players me ON me.match_id = m.id AND me.user_id = ? AND me.side = m.winner AND me.paid > 0
                                JOIN st_match_players op ON op.match_id = m.id AND op.side != m.winner AND op.user_id IN ({marks})
                                WHERE m.status = 'done' AND m.tournament_id IS NULL AND m.resolved_at >= ? AND m.id != ?""",
                            (user_id, *opponents, ts(day_start), except_mid)).fetchone()["c"]

    def matches_before(conn, user_id, except_mid=None):
        """Entschiedene normale Matches dieses Spielers (ohne Turniere, ohne annullierte) -- ohne das gerade entschiedene."""
        return conn.execute("""SELECT COUNT(*) c FROM st_match_players p JOIN st_matches m ON m.id = p.match_id
                               WHERE p.user_id = ? AND m.status = 'done' AND m.winner IN ('a','b') AND m.tournament_id IS NULL
                               AND m.id != COALESCE(?, '')""", (user_id, except_mid)).fetchone()["c"]

    def after_match_notes(conn, user_id, won):
        if str(user_id).startswith("st_demo_"):
            return
        if won:
            w = stats_of(conn, user_id)["rankWins"]
            r = rank_for(w)
            if r != rank_for(w - 1):
                _, _, k = rank_period(now_utc())
                reward = RANK_REWARDS.get(r, 0)
                if reward:
                    credit(conn, user_id, reward, "rank_reward", f"p{k}:{r}")
                notify_once(conn, user_id, f"rank:p{k}:{r}", f"🏅 Neuer Rang: {r}",
                            (f"+{reward:.2f} Tokens Rang-Belohnung · ".replace(".", ",", 1) if reward else "") + f"{w} Siege in dieser Rang-Runde.")

    def referral_check(conn, user_id):
        """Erstes entschiedenes Match eines geworbenen Spielers: der Werber bekommt +0,50 Tokens (einmalig)."""
        r = conn.execute("SELECT referred_by FROM users WHERE id = ?", (user_id,)).fetchone()
        if not r or not r["referred_by"]:
            return
        played = conn.execute("""SELECT COUNT(*) c FROM st_match_players p JOIN st_matches m ON m.id = p.match_id
                                 WHERE p.user_id = ? AND m.status = 'done'""", (user_id,)).fetchone()["c"]
        if played >= 1 and credit(conn, r["referred_by"], REFERRAL_BONUS, "referral", user_id):
            notify_once(conn, r["referred_by"], f"referral:{user_id}", "🤝 Dein Freund hat gespielt",
                        f"{name_of(conn, user_id)} hat sein erstes Match bei Scrim Tokens gespielt – +0,50 Tokens für dich.")
            need, extra = REFERRAL_LADDER
            if referral_count(conn, r["referred_by"]) >= need and credit(conn, r["referred_by"], extra, "referral", f"ladder{need}"):
                notify_once(conn, r["referred_by"], f"referral:ladder{need}", f"🎉 {need} Freunde geworben – +1 Token Bonus",
                            f"{need} deiner Freunde haben bei Scrim Tokens gespielt. Danke fürs Weitersagen!")

    def referral_count(conn, user_id):
        """Wie viele geworbene Freunde schon ein Match gespielt haben (= Werber-Gutschriften, ohne den Staffel-Bonus)."""
        return conn.execute("SELECT COUNT(*) c FROM st_ledger WHERE user_id = ? AND reason = 'referral' AND ref NOT LIKE 'ladder%'",
                            (user_id,)).fetchone()["c"]

    def open_ticket(conn, m, reason_key, opened_by, now):
        if conn.execute("SELECT 1 FROM st_tickets WHERE match_id = ? AND status = 'open'", (m["id"],)).fetchone():
            return
        conn.execute("INSERT INTO st_tickets (match_id, opened_by, reason) VALUES (?, ?, ?)", (m["id"], opened_by, reason_key))
        conn.execute("UPDATE st_matches SET status = 'support', vote_deadline = NULL WHERE id = ?", (m["id"],))
        sys_msg(conn, m["id"], f"Support-Fall eröffnet: {REASONS.get(reason_key, reason_key)}.")
        sys_msg(conn, m["id"], "Hi ihr, hier ist der ScrimPass-Support 👋 Ladet bitte beide euer Replay hoch – damit geht es am schnellsten. "
                               "Bis zur Entscheidung (meist innerhalb von 24 Std.) ist das Match eingefroren.", kind="support")
        A.notify_admins(conn, "st_ticket", "Scrim Tokens: neuer Support-Fall", f"Match #{m['id']}: {REASONS.get(reason_key, reason_key)}", link="admin")

    # ================================================================ Turniere (K.-o.-Baum)
    # Ablauf: Anmelden (unbegrenzt) -> Check-in ab TOUR_CHECKIN_MIN vor Start -> TOUR_DRAW_MIN vor Start wird Runde 1
    # zufällig unter den Eingecheckten ausgelost (Paarungen sichtbar) -> zum Start gehen die Matches los.
    # Jede Runde: Paare bilden, bei ungerader Zahl bekommt einer ein Freilos (wer noch keins hatte). Erst wenn alle
    # Matches einer Runde entschieden sind, wird die nächste ausgelost -- bis nur einer übrig ist.
    def tour_row(conn, tid):
        return conn.execute("SELECT * FROM st_tournaments WHERE id = ?", (tid,)).fetchone()

    def tour_prizes(t):
        try:
            return [float(x) for x in json.loads(t["prizes"] or "[]")]
        except (ValueError, TypeError):
            return []

    def tour_busy(conn, user_id):
        """Eingecheckt in ein Turnier, das gleich startet, oder noch im laufenden Turnier dabei."""
        soon = ts(now_utc() + timedelta(minutes=TOUR_CHECKIN_MIN))
        return conn.execute(
            """SELECT 1 FROM st_tour_entries e JOIN st_tournaments t ON t.id = e.tournament_id
               WHERE e.members LIKE ? AND ((t.status = 'running' AND e.status = 'in')
                    OR (t.status = 'signup' AND e.checked_in_at IS NOT NULL AND t.starts_at <= ?)) LIMIT 1""",
            (f'%"{user_id}"%', soon)).fetchone() is not None

    def tour_entry_of(conn, tid, user_id):
        return conn.execute("SELECT * FROM st_tour_entries WHERE tournament_id = ? AND members LIKE ?",
                            (tid, f'%"{user_id}"%')).fetchone()

    def tour_notify(conn, tid, user_ids, key, title, body):
        for u in user_ids:
            notify_once(conn, u, f"tour{tid}:{key}", title, body, link="st-tourney")

    def tour_create_match(conn, t, slot_id, ea, eb, now):
        """Turnier-Match zwischen zwei Einträgen -- wie ein normales Match, nur mit 1 Minute für "Bereit"."""
        mid = new_match_id(conn)
        conn.execute("""INSERT INTO st_matches (id, mode, status, created_at, accept_deadline, a_team_id, b_team_id, tournament_id, t_slot)
                        VALUES (?, ?, 'accept', ?, ?, ?, ?, ?, ?)""",
                     (mid, t["mode"], ts(now), ts(now + timedelta(seconds=TOUR_READY_SEC)), ea["team_id"], eb["team_id"], t["id"], slot_id))
        for side, e in (("a", ea), ("b", eb)):
            for u in json.loads(e["members"]):
                st = stats_of(conn, u)
                conn.execute("""INSERT INTO st_match_players (match_id, user_id, side, sp_name, epic_name, rank, wins_at_start)
                                VALUES (?, ?, ?, ?, ?, ?, ?)""", (mid, u, side, name_of(conn, u), epic_of(conn, u), st["rank"], st["rankWins"]))
                conn.execute("DELETE FROM st_queue WHERE lead_id = ? OR members LIKE ?", (u, f'%"{u}"%'))
        conn.execute("UPDATE st_tour_slots SET match_id = ?, status = 'live' WHERE id = ?", (mid, slot_id))
        sys_msg(conn, mid, f"🏆 {t['title']} · Runde {t['round_no']}: {ea['name']} gegen {eb['name']}. "
                           f"Drückt beide innerhalb von 1 Minute auf „Bereit“ – wer nicht bereit ist, verliert kampflos.")
        tour_notify(conn, t["id"], json.loads(ea["members"]) + json.loads(eb["members"]), f"r{t['round_no']}:{slot_id}",
                    f"🏆 Dein Turnier-Match ist da (Runde {t['round_no']})",
                    f"{ea['name']} gegen {eb['name']} – drück innerhalb von 1 Minute auf „Bereit“.")
        return mid

    def tour_draw_round(conn, t, entries, now):
        """Lost eine Runde aus: Paare in Reihenfolge, bei ungerader Zahl ein Freilos (wer am wenigsten hatte)."""
        rnd = (t["round_no"] or 0) + 1
        conn.execute("UPDATE st_tournaments SET round_no = ? WHERE id = ?", (rnd, t["id"]))
        t = tour_row(conn, t["id"])
        order = list(entries)
        bye = None
        if len(order) % 2 and rnd == 1:
            bye = order.pop()                          # Runde 1: so wie ausgelost und angezeigt
        elif len(order) % 2:
            fewest = min(e["byes"] or 0 for e in order)
            cands = [i for i, e in enumerate(order) if (e["byes"] or 0) == fewest]
            bye = order.pop(random.Random(f"{t['id']}:{rnd}").choice(cands))
        slot_no = 0
        for i in range(0, len(order), 2):
            slot_no += 1
            cur = conn.execute("INSERT INTO st_tour_slots (tournament_id, round_no, slot_no, a_entry, b_entry, status) VALUES (?, ?, ?, ?, ?, 'live')",
                               (t["id"], rnd, slot_no, order[i]["id"], order[i + 1]["id"]))
            tour_create_match(conn, t, cur.lastrowid, order[i], order[i + 1], now)
        if bye:
            slot_no += 1
            conn.execute("""INSERT INTO st_tour_slots (tournament_id, round_no, slot_no, a_entry, winner_entry, status, how)
                            VALUES (?, ?, ?, ?, ?, 'done', 'bye')""", (t["id"], rnd, slot_no, bye["id"], bye["id"]))
            conn.execute("UPDATE st_tour_entries SET byes = COALESCE(byes, 0) + 1 WHERE id = ?", (bye["id"],))
            tour_notify(conn, t["id"], json.loads(bye["members"]), f"bye{rnd}", f"🏆 Freilos in Runde {rnd}",
                        "Für dich war in dieser Runde kein Gegner übrig – du bist automatisch in der nächsten Runde.")

    def tour_draw(conn, t, now):
        """TOUR_DRAW_MIN vor dem Start: unter allen Eingecheckten wird echt zufällig ausgelost, wer gegen wen spielt
        (niemand kann sich mit einem Freund absprechen). Danach sind Anmeldung, Check-in und Abmelden zu."""
        if t["drawn_at"]:
            return
        conn.execute("UPDATE st_tour_entries SET status = 'no_checkin' WHERE tournament_id = ? AND status = 'signed' AND checked_in_at IS NULL",
                     (t["id"],))
        order = conn.execute("SELECT * FROM st_tour_entries WHERE tournament_id = ? AND status = 'signed' AND checked_in_at IS NOT NULL",
                             (t["id"],)).fetchall()
        order = list(order)
        secrets.SystemRandom().shuffle(order)
        for i, e in enumerate(order):
            conn.execute("UPDATE st_tour_entries SET seed = ? WHERE id = ?", (i + 1, e["id"]))
        conn.execute("UPDATE st_tournaments SET drawn_at = ? WHERE id = ?", (ts(now), t["id"]))
        if len(order) < 2:
            return
        at = datetime_local(t["starts_at"])
        for i in range(0, len(order) - 1, 2):
            for me, opp in ((order[i], order[i + 1]), (order[i + 1], order[i])):
                tour_notify(conn, t["id"], json.loads(me["members"]), "draw", f"🎲 Ausgelost: du spielst gegen {opp['name']}",
                            f"Start um {at} Uhr – bleib auf der Seite, dein Match erscheint automatisch.")
        if len(order) % 2:
            tour_notify(conn, t["id"], json.loads(order[-1]["members"]), "bye1", "🏆 Freilos in Runde 1",
                        "Für dich war in dieser Runde kein Gegner übrig – du bist automatisch in der nächsten Runde.")

    def tour_start(conn, t, now):
        tour_draw(conn, t, now)                        # falls noch nicht ausgelost (z. B. Admin startet früher)
        entries = conn.execute("SELECT * FROM st_tour_entries WHERE tournament_id = ? AND status = 'signed' AND checked_in_at IS NOT NULL "
                               "ORDER BY seed", (t["id"],)).fetchall()
        conn.execute("UPDATE st_tour_entries SET status = 'no_checkin' WHERE tournament_id = ? AND status = 'signed' AND checked_in_at IS NULL",
                     (t["id"],))
        if len(entries) < 2:
            conn.execute("UPDATE st_tournaments SET status = 'cancelled', finished_at = ? WHERE id = ?", (ts(now), t["id"]))
            for e in entries:
                tour_notify(conn, t["id"], json.loads(e["members"]), "cancel", f"Turnier abgesagt: {t['title']}",
                            "Es haben sich zu wenige Spieler eingecheckt.")
            return
        entries = list(entries)                        # Reihenfolge = Auslosung
        for e in entries:
            conn.execute("UPDATE st_tour_entries SET status = 'in' WHERE id = ?", (e["id"],))
        conn.execute("UPDATE st_tournaments SET status = 'running', started_at = ?, round_no = 0 WHERE id = ?", (ts(now), t["id"]))
        t = tour_row(conn, t["id"])
        entries = conn.execute("SELECT * FROM st_tour_entries WHERE tournament_id = ? AND status = 'in' ORDER BY seed", (t["id"],)).fetchall()
        tour_draw_round(conn, t, entries, now)

    def tour_match_done(conn, m, winner, how, now):
        """Ein Turnier-Match ist entschieden (winner 'a'/'b'), annulliert (None -> neu spielen)."""
        slot = conn.execute("SELECT * FROM st_tour_slots WHERE id = ?", (m["t_slot"],)).fetchone()
        t = tour_row(conn, m["tournament_id"])
        if not slot or not t or t["status"] != "running" or slot["status"] == "done":
            return
        ea = conn.execute("SELECT * FROM st_tour_entries WHERE id = ?", (slot["a_entry"],)).fetchone()
        eb = conn.execute("SELECT * FROM st_tour_entries WHERE id = ?", (slot["b_entry"],)).fetchone()
        if winner is None:
            tour_create_match(conn, t, slot["id"], ea, eb, now)          # annulliert: neu spielen
            return
        # Seite im Match -> Eintrag (a im Match ist a im Feld)
        win_e, lose_e = (ea, eb) if winner == "a" else (eb, ea)
        conn.execute("UPDATE st_tour_slots SET winner_entry = ?, status = 'done', how = ?, done_at = ? WHERE id = ?",
                     (win_e["id"], how, ts(now), slot["id"]))
        conn.execute("UPDATE st_tour_entries SET status = 'out', out_round = ? WHERE id = ?", (slot["round_no"], lose_e["id"]))
        tour_notify(conn, t["id"], json.loads(win_e["members"]), f"won{slot['round_no']}", f"🏆 Weiter! Runde {slot['round_no']} gewonnen",
                    "Sobald alle Matches dieser Runde fertig sind, wird deine nächste Runde ausgelost – bleib in der Nähe.")

    def tour_advance(conn, t, now):
        rnd = t["round_no"]
        slots = conn.execute("SELECT * FROM st_tour_slots WHERE tournament_id = ? AND round_no = ? ORDER BY slot_no", (t["id"], rnd)).fetchall()
        if not slots or any(s["status"] != "done" for s in slots):
            return
        winners = [s["winner_entry"] for s in slots if s["winner_entry"]]
        if len(winners) <= 1:
            tour_finish(conn, t, winners[0] if winners else None, now)
            return
        entries = [conn.execute("SELECT * FROM st_tour_entries WHERE id = ?", (w,)).fetchone() for w in winners]
        tour_draw_round(conn, t, entries, now)

    def tour_places(conn, t):
        """Platz je Eintrag: Sieger 1; wer in einer Runde mit R Teilnehmern als einer von L ausscheidet, teilt sich
        die Plätze R-L+1..R. Innerhalb davon gilt: wessen Match zuerst entschieden war, steht vorne."""
        slots = conn.execute("SELECT * FROM st_tour_slots WHERE tournament_id = ? ORDER BY round_no, slot_no", (t["id"],)).fetchall()
        by_round = {}
        for s in slots:
            by_round.setdefault(s["round_no"], []).append(s)
        entries = {e["id"]: e for e in conn.execute("SELECT * FROM st_tour_entries WHERE tournament_id = ? AND status IN ('in','out','winner')",
                                                    (t["id"],)).fetchall()}
        place = {}
        last = max(by_round) if by_round else 0
        champ = [e for e in entries.values() if e["status"] == "winner"]
        if champ:
            place[champ[0]["id"]] = 1
        for r in sorted(by_round, reverse=True):
            ss = by_round[r]
            count = sum(1 for s in ss for e in (s["a_entry"], s["b_entry"]) if e)
            # Wer in derselben Runde rausfliegt: wessen Match zuerst fertig war, steht vorne (schnell melden lohnt sich)
            losers = [(s["done_at"] or "9999", s["slot_no"], e) for s in ss if s["status"] == "done" and s["b_entry"]
                      for e in (s["a_entry"], s["b_entry"]) if e != s["winner_entry"]]
            losers = [e for _, _, e in sorted(losers, key=lambda x: (x[0], x[1], entries[x[2]]["seed"] or 0))]
            start = count - len(losers) + 1
            for i, e in enumerate(losers):
                place[e] = start + i
        return place, last

    def tour_finish(conn, t, champion, now):
        if champion:
            conn.execute("UPDATE st_tour_entries SET status = 'winner' WHERE id = ?", (champion,))
        place, _ = tour_places(conn, t)
        prizes = tour_prizes(t)
        for eid, pl in place.items():
            amount = prizes[pl - 1] if 0 < pl <= len(prizes) else 0
            conn.execute("UPDATE st_tour_entries SET place = ?, prize = ? WHERE id = ?", (pl, amount, eid))
        conn.execute("UPDATE st_tournaments SET status = 'done', finished_at = ? WHERE id = ?", (ts(now), t["id"]))
        tour_pay(conn, tour_row(conn, t["id"]))

    def tour_pay(conn, t):
        """Preisgeld genau einmal: in ScrimPass-Tokens ('sp', ganze Tokens) oder Scrim Tokens ('st'). Bei Teams wird geteilt."""
        if t["paid_at"]:
            return
        conn.execute("UPDATE st_tournaments SET paid_at = ? WHERE id = ? AND paid_at IS NULL", (ts(now_utc()), t["id"]))
        for e in conn.execute("SELECT * FROM st_tour_entries WHERE tournament_id = ? AND prize > 0", (t["id"],)).fetchall():
            members = json.loads(e["members"])
            if t["currency"] == "sp":
                each, rest = divmod(int(round(e["prize"])), len(members))
                for i, u in enumerate(members):
                    amt = each + (rest if i == 0 else 0)
                    if amt > 0:
                        A.add_credits(conn, u, amt, "st_tournament", json.dumps({"tournament": t["id"], "place": e["place"]}))
            else:
                for u in members:
                    credit(conn, u, round2(e["prize"] / len(members)), "tournament", f"{t['id']}:{u}")
            unit = "ScrimPass-Tokens" if t["currency"] == "sp" else "Tokens"
            tour_notify(conn, t["id"], members, "prize", f"🏆 {e['place']}. Platz: {t['title']}",
                        f"+{fmtn(e['prize'])} {unit} Preisgeld sind auf deinem Konto. Stark gespielt!")
        champ = conn.execute("SELECT name FROM st_tour_entries WHERE tournament_id = ? AND status = 'winner'", (t["id"],)).fetchone()
        A.notify_admins(conn, "announcement", f"Scrim Tokens: Turnier „{t['title']}“ beendet",
                        f"Sieger: {champ['name'] if champ else '–'} · Preisgeld wurde ausgezahlt.", link="admin")

    def fmtn(v):
        v = round2(v)
        return (str(int(v)) if v == int(v) else f"{v:.2f}".replace(".", ","))

    def tour_tick(conn, now):
        # Einmalig: Let's Max Turnier verschieben (nur wenn es noch genau so dasteht) und alle Angemeldeten benachrichtigen
        tid, old, new = TOUR_MOVE
        if not conn.execute("SELECT 1 FROM st_config WHERE key = ?", (f"tour_moved:{tid}:{new}",)).fetchone():
            conn.execute("INSERT INTO st_config (key, value) VALUES (?, ?)", (f"tour_moved:{tid}:{new}", ts(now)))
            t0 = conn.execute("SELECT * FROM st_tournaments WHERE id = ? AND status = 'signup' AND starts_at = ?", (tid, old)).fetchone()
            if t0:
                conn.execute("UPDATE st_tournaments SET starts_at = ?, drawn_at = NULL WHERE id = ?", (new, tid))
                conn.execute("UPDATE st_tour_entries SET checked_in_at = NULL, seed = NULL WHERE tournament_id = ? AND status = 'signed'", (tid,))
                conn.execute("DELETE FROM st_config WHERE key = ?", (f"tour{tid}:checkin_sent",))
                for e in conn.execute("SELECT * FROM st_tour_entries WHERE tournament_id = ? AND status = 'signed'", (tid,)).fetchall():
                    tour_notify(conn, tid, json.loads(e["members"]), "moved", f"📅 {t0['title']} verschoben",
                                f"Neuer Termin: Samstag, 2. Januar um {datetime_local(new)} Uhr – du bleibst angemeldet. Check-in ab 30 Minuten vorher.")
        if prelaunch():
            return                                     # vor dem Launch: keine Auslosung, kein Start
        for t in conn.execute("SELECT * FROM st_tournaments WHERE status = 'signup'").fetchall():
            st_at = parse(t["starts_at"])
            # Check-in-Erinnerung genau einmal pro Turnier (nicht bei jeder Anfrage alle Einträge durchgehen)
            flag = f"tour{t['id']}:checkin_sent"
            if now >= st_at - timedelta(minutes=TOUR_CHECKIN_MIN) and not conn.execute("SELECT 1 FROM st_config WHERE key = ?", (flag,)).fetchone():
                conn.execute("INSERT OR IGNORE INTO st_config (key, value) VALUES (?, ?)", (flag, ts(now)))
                for e in conn.execute("SELECT * FROM st_tour_entries WHERE tournament_id = ? AND status = 'signed' AND checked_in_at IS NULL",
                                      (t["id"],)).fetchall():
                    tour_notify(conn, t["id"], json.loads(e["members"]), "checkin", f"✅ Check-in offen: {t['title']}",
                                f"Check jetzt ein – nur wer eingecheckt ist, spielt mit. Start um {datetime_local(t['starts_at'])} Uhr.")
            if now >= st_at - timedelta(minutes=TOUR_DRAW_MIN) and not t["drawn_at"]:
                tour_draw(conn, t, now)
            if now >= st_at:
                tour_start(conn, tour_row(conn, t["id"]), now)
        for t in conn.execute("SELECT * FROM st_tournaments WHERE status = 'running'").fetchall():
            # "Bereit"-Frist abgelaufen: wer bereit war, kommt kampflos weiter; keiner bereit -> beide raus
            for m in conn.execute("SELECT * FROM st_matches WHERE tournament_id = ? AND status = 'accept' AND accept_deadline <= ?",
                                  (t["id"], ts(now))).fetchall():
                ps = players(conn, m["id"])
                ok = {side: all(p["accepted"] for p in ps if p["side"] == side) for side in ("a", "b")}
                if ok["a"] != ok["b"]:
                    w = "a" if ok["a"] else "b"
                    conn.execute("UPDATE st_matches SET status = 'live', started_at = ?, unlock_at = ? WHERE id = ?", (ts(now), ts(now), m["id"]))
                    sys_msg(conn, m["id"], f"{side_names(ps, 'b' if w == 'a' else 'a')} war nicht bereit – {side_names(ps, w)} kommt kampflos weiter.")
                    resolve(conn, conn.execute("SELECT * FROM st_matches WHERE id = ?", (m["id"],)).fetchone(), w, "no_show", now)
                else:
                    conn.execute("UPDATE st_matches SET status = 'void', how = 'no_show_both', resolved_at = ? WHERE id = ?", (ts(now), m["id"]))
                    sys_msg(conn, m["id"], "Keiner war bereit – beide scheiden aus.")
                    slot = conn.execute("SELECT * FROM st_tour_slots WHERE id = ?", (m["t_slot"],)).fetchone()
                    if slot and slot["status"] != "done":
                        conn.execute("UPDATE st_tour_slots SET status = 'done', how = 'no_show_both', winner_entry = NULL, done_at = ? WHERE id = ?",
                                     (ts(now), slot["id"]))
                        conn.execute("UPDATE st_tour_entries SET status = 'out', out_round = ? WHERE id IN (?, ?)",
                                     (slot["round_no"], slot["a_entry"], slot["b_entry"]))
            tour_advance(conn, tour_row(conn, t["id"]), now)

    def datetime_local(s):
        return parse(s).astimezone(BERLIN).strftime("%H:%M")

    def tour_entry_view(conn, e):
        if not e:
            return None
        return {"id": e["id"], "name": e["name"], "members": [name_of(conn, u) for u in json.loads(e["members"])],
                "status": e["status"], "place": e["place"], "prize": e["prize"] or 0, "seed": e["seed"]}

    def tour_view(conn, t, user_id=None, full=False):
        n = conn.execute("SELECT COUNT(*) c FROM st_tour_entries WHERE tournament_id = ? AND status != 'left'", (t["id"],)).fetchone()["c"]
        checked = conn.execute("SELECT COUNT(*) c FROM st_tour_entries WHERE tournament_id = ? AND checked_in_at IS NOT NULL", (t["id"],)).fetchone()["c"]
        mine = tour_entry_of(conn, t["id"], user_id) if user_id else None
        prizes = tour_prizes(t)
        out = {"id": t["id"], "title": t["title"], "host": t["host"], "mode": t["mode"], "startsAt": t["starts_at"], "status": t["status"],
               "currency": t["currency"], "prizes": prizes, "prizeTotal": round2(sum(prizes)), "info": t["info"], "round": t["round_no"] or 0,
               "entries": n, "checkedIn": checked, "checkinOpensAt": ts(parse(t["starts_at"]) - timedelta(minutes=TOUR_CHECKIN_MIN)),
               "drawAt": ts(parse(t["starts_at"]) - timedelta(minutes=TOUR_DRAW_MIN)), "drawn": bool(t["drawn_at"]),
               "readySec": TOUR_READY_SEC, "voteSec": TOUR_VOTE_SEC, "mapCode": map_code(), "mapName": map_name(), "firstTo": FIRST_TO,
               "me": ({"entryId": mine["id"], "status": mine["status"], "checkedIn": bool(mine["checked_in_at"]), "place": mine["place"],
                       "prize": mine["prize"] or 0, "lead": mine["lead_id"] == user_id} if mine and mine["status"] != "left" else None)}
        if full:
            ents = {e["id"]: e for e in conn.execute("SELECT * FROM st_tour_entries WHERE tournament_id = ?", (t["id"],)).fetchall()}
            rounds = {}
            for s in conn.execute("SELECT s.*, m.status AS m_status FROM st_tour_slots s LEFT JOIN st_matches m ON m.id = s.match_id "
                                  "WHERE s.tournament_id = ? ORDER BY round_no, slot_no", (t["id"],)).fetchall():
                rounds.setdefault(s["round_no"], []).append({
                    "id": s["id"], "slot": s["slot_no"], "status": s["status"], "how": s["how"], "matchId": s["match_id"],
                    "live": s["m_status"] in ("accept", "live", "support"), "support": s["m_status"] == "support",
                    "a": tour_entry_view(conn, ents.get(s["a_entry"])), "b": tour_entry_view(conn, ents.get(s["b_entry"])),
                    "winner": s["winner_entry"]})
            out["rounds"] = [{"no": r, "slots": rounds[r]} for r in sorted(rounds)]
            out["standings"] = [tour_entry_view(conn, e) for e in sorted(ents.values(), key=lambda e: (e["place"] or 10 ** 6, e["seed"] or 0))
                                if e["place"]]
            if t["drawn_at"]:                          # ausgelost: Reihenfolge = Paarungen der 1. Runde (1-2, 3-4, …)
                out["players"] = [tour_entry_view(conn, e) for e in sorted(ents.values(), key=lambda e: e["seed"] or 0)
                                  if e["seed"] and e["status"] not in ("left", "no_checkin")][:2000]
            else:
                out["players"] = [tour_entry_view(conn, e) for e in sorted(ents.values(), key=lambda e: e["created_at"] or "")
                                  if e["status"] not in ("left",)][:2000]
            if mine and mine["status"] == "in":
                live = conn.execute("SELECT match_id FROM st_tour_slots WHERE tournament_id = ? AND (a_entry = ? OR b_entry = ?) "
                                    "AND status = 'live' ORDER BY round_no DESC LIMIT 1", (t["id"], mine["id"], mine["id"])).fetchone()
                out["me"]["matchId"] = live["match_id"] if live else None
        return out

    @app.route("/api/st/tournaments")
    def st_tournaments():
        user_id = uid()
        with with_db() as conn:
            rows = conn.execute("""SELECT * FROM st_tournaments WHERE status IN ('signup','running')
                                      OR (status IN ('done','cancelled') AND COALESCE(finished_at, starts_at) >= ?)
                                   ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'signup' THEN 1 ELSE 2 END, starts_at""",
                                (ts(now_utc() - timedelta(days=30)),)).fetchall()
            return jsonify({"tournaments": [tour_view(conn, t, user_id) for t in rows]})

    @app.route("/api/st/tournaments/<int:tid>")
    def st_tournament(tid):
        user_id = uid()
        with with_db() as conn:
            t = tour_row(conn, tid)
            if not t:
                return err("Turnier nicht gefunden.", 404)
            return jsonify(tour_view(conn, t, user_id, full=True))

    @app.route("/api/st/tournaments/<int:tid>/<action>", methods=["POST"])
    @A.login_required
    def st_tournament_action(tid, action):
        user_id = uid()
        data = request.get_json(silent=True) or {}
        with with_db() as conn:
            t = tour_row(conn, tid)
            if not t:
                return err("Turnier nicht gefunden.", 404)
            now = now_utc()
            mine = tour_entry_of(conn, tid, user_id)
            if mine and mine["status"] == "left":
                conn.execute("DELETE FROM st_tour_entries WHERE id = ?", (mine["id"],))
                mine = None
            if action == "join":
                if t["status"] != "signup":
                    return err("Die Anmeldung ist geschlossen – das Turnier läuft schon.")
                if t["drawn_at"]:
                    return err("Die Anmeldung ist geschlossen – die Paarungen sind schon ausgelost.")
                if mine:
                    return err("Du bist schon angemeldet.")
                if not epic_of(conn, user_id):
                    return err("Verknüpfe zuerst dein Epic-Konto – sonst kann dein Gegner dich nicht adden.", code="epic")
                members, team_id, name = [user_id], None, name_of(conn, user_id)
                if MODES[t["mode"]] > 1:
                    team_id = data.get("teamId")
                    tm = conn.execute("SELECT * FROM st_teams WHERE id = ? AND mode = ?", (team_id, t["mode"])).fetchone() if team_id else None
                    if not tm:
                        return err(f"Wähle ein {t['mode']}-Team – oder lege eins unter „Teams“ an.")
                    members = team_members(conn, tm["id"])
                    if user_id not in members or len(members) != MODES[t["mode"]]:
                        return err(f"Für {t['mode']} braucht dein Team genau {MODES[t['mode']]} Spieler.")
                    for u in members:
                        if not epic_of(conn, u):
                            return err(f"{name_of(conn, u)} hat noch kein Epic-Konto verknüpft.")
                        if tour_entry_of(conn, tid, u):
                            return err(f"{name_of(conn, u)} ist schon in einem anderen Team angemeldet.")
                    name = tm["name"]
                conn.execute("INSERT INTO st_tour_entries (tournament_id, lead_id, team_id, members, name) VALUES (?, ?, ?, ?, ?)",
                             (tid, user_id, team_id, json.dumps(members), name))
                # Check-in läuft schon? Dann gleich mit eingecheckt -- wer sich jetzt anmeldet, ist ja da.
                if now >= parse(t["starts_at"]) - timedelta(minutes=TOUR_CHECKIN_MIN):
                    conn.execute("UPDATE st_tour_entries SET checked_in_at = ? WHERE tournament_id = ? AND lead_id = ?", (ts(now), tid, user_id))
            elif action == "leave":
                if not mine or t["status"] != "signup" or t["drawn_at"]:
                    return err("Abmelden geht nur bis zur Auslosung.")
                conn.execute("DELETE FROM st_tour_entries WHERE id = ?", (mine["id"],))
            elif action == "checkin":
                if not mine or t["status"] != "signup":
                    return err("Check-in geht nur vor dem Start, wenn du angemeldet bist.")
                if now < parse(t["starts_at"]) - timedelta(minutes=TOUR_CHECKIN_MIN):
                    return err(f"Der Check-in öffnet {TOUR_CHECKIN_MIN} Minuten vor dem Start.")
                if t["drawn_at"]:
                    return err("Der Check-in ist zu – die Paarungen sind schon ausgelost.")
                conn.execute("UPDATE st_tour_entries SET checked_in_at = ? WHERE id = ?", (ts(now), mine["id"]))
                for u in json.loads(mine["members"]):
                    conn.execute("DELETE FROM st_queue WHERE lead_id = ? OR members LIKE ?", (u, f'%"{u}"%'))
            else:
                return err("Unbekannte Aktion.", 404)
            conn.commit()
            return jsonify(tour_view(conn, tour_row(conn, tid), user_id, full=True))

    # ---- Admin
    @app.route("/api/st/admin/tournaments", methods=["GET", "POST"])
    @A.admin_required
    def st_admin_tournaments():
        with with_db() as conn:
            if request.method == "POST":
                d = request.get_json(silent=True) or {}
                title = str(d.get("title") or "").strip()[:80]
                mode = d.get("mode") if d.get("mode") in MODES else "1v1"
                try:
                    start = parse(str(d.get("startsAt")))
                    prizes = [round2(float(x)) for x in (d.get("prizes") or [])]
                except (ValueError, TypeError):
                    return err("Startzeit (UTC, JJJJ-MM-TT HH:MM:SS) oder Preise ungültig.")
                if not title or start <= now_utc():
                    return err("Titel fehlt oder Start liegt in der Vergangenheit.")
                cur = conn.execute("INSERT INTO st_tournaments (title, host, mode, starts_at, prizes, currency, info) VALUES (?, ?, ?, ?, ?, ?, ?)",
                                   (title, str(d.get("host") or "")[:60] or None, mode, ts(start), json.dumps(prizes),
                                    "st" if d.get("currency") == "st" else "sp", str(d.get("info") or "")[:500] or None))
                conn.commit()
                return jsonify(tour_view(conn, tour_row(conn, cur.lastrowid), full=True))
            rows = conn.execute("SELECT * FROM st_tournaments ORDER BY starts_at DESC LIMIT 50").fetchall()
            return jsonify({"tournaments": [tour_view(conn, t) for t in rows]})

    @app.route("/api/st/admin/tournaments/<int:tid>/<action>", methods=["POST"])
    @A.admin_required
    def st_admin_tournament_action(tid, action):
        d = request.get_json(silent=True) or {}
        with with_db() as conn:
            t = tour_row(conn, tid)
            if not t:
                return err("Turnier nicht gefunden.", 404)
            now = now_utc()
            if action == "start":
                if t["status"] != "signup":
                    return err("Läuft schon oder ist vorbei.")
                tour_start(conn, t, now)
            elif action == "cancel":
                if t["status"] in ("done", "cancelled"):
                    return err("Schon beendet.")
                for m in conn.execute("SELECT * FROM st_matches WHERE tournament_id = ? AND status IN ('accept','live','support')", (tid,)).fetchall():
                    conn.execute("UPDATE st_matches SET status = 'void', how = 'tournament_cancelled', resolved_at = ? WHERE id = ?", (ts(now), m["id"]))
                conn.execute("UPDATE st_tournaments SET status = 'cancelled', finished_at = ? WHERE id = ?", (ts(now), tid))
                for e in conn.execute("SELECT * FROM st_tour_entries WHERE tournament_id = ?", (tid,)).fetchall():
                    tour_notify(conn, tid, json.loads(e["members"]), "cancel", f"Turnier abgesagt: {t['title']}", "Das Turnier findet leider nicht statt.")
            elif action == "winner":
                # Hängendes Match von Hand entscheiden: {"slotId": .., "side": "a"|"b"}
                slot = conn.execute("SELECT * FROM st_tour_slots WHERE id = ? AND tournament_id = ?", (d.get("slotId"), tid)).fetchone()
                if not slot or slot["status"] == "done" or d.get("side") not in ("a", "b"):
                    return err("Feld nicht gefunden oder schon entschieden.")
                m = conn.execute("SELECT * FROM st_matches WHERE id = ?", (slot["match_id"],)).fetchone()
                if m and m["status"] in ("accept", "live", "support"):
                    conn.execute("UPDATE st_tickets SET status = 'decided' WHERE match_id = ? AND status = 'open'", (m["id"],))
                    sys_msg(conn, m["id"], "Der Support hat das Match entschieden.", kind="support")
                    resolve(conn, m, d["side"], "admin", now)
            else:
                return err("Unbekannte Aktion.", 404)
            conn.commit()
            return jsonify(tour_view(conn, tour_row(conn, tid), full=True))

    def tick(conn):
        """Fristen auflösen + Suche weiterführen. Läuft bei jeder Anfrage, ist günstig."""
        now = now_utc()
        for m in conn.execute("SELECT * FROM st_matches WHERE status = 'accept' AND accept_deadline <= ? AND tournament_id IS NULL", (ts(now),)).fetchall():
            ps = players(conn, m["id"])
            missing = [p for p in ps if not p["accepted"]]
            conn.execute("UPDATE st_matches SET status = 'void', how = 'not_accepted', resolved_at = ? WHERE id = ?", (ts(now), m["id"]))
            for p in missing:
                conn.execute("INSERT INTO st_bans (user_id, until) VALUES (?, ?) ON CONFLICT(user_id) DO UPDATE SET until = excluded.until",
                             (p["user_id"], ts(now + timedelta(seconds=DECLINE_BAN_SEC))))
            # Wer angenommen hat, kommt mit seiner alten Wartezeit zurück in die Suche
            for side in ("a", "b"):
                sp = [p for p in ps if p["side"] == side]
                if sp and all(p["accepted"] for p in sp):
                    conn.execute("INSERT OR IGNORE INTO st_queue (lead_id, mode, team_id, members, joined_at, wins) VALUES (?, ?, ?, ?, ?, ?)",
                                 (sp[0]["user_id"], m["mode"], m[f"{side}_team_id"], json.dumps([p["user_id"] for p in sp]),
                                  m[f"{side}_queued_at"] or ts(now), sp[0]["wins_at_start"]))
        settle_votes(conn, now)
        for m in conn.execute("SELECT * FROM st_matches WHERE status = 'live' AND vote_deadline IS NOT NULL AND vote_deadline <= ?", (ts(now),)).fetchall():
            side = "a" if m["a_vote"] == "w" and not m["b_vote"] else "b" if m["b_vote"] == "w" and not m["a_vote"] else None
            if side:
                sys_msg(conn, m["id"], "Keine Antwort innerhalb von 1 Minute – die Meldung zählt." if m["tournament_id"]
                        else f"Keine Antwort innerhalb von {VOTE_MIN} Minuten – die Meldung zählt.")
                resolve(conn, m, side, "auto", now)
        if demo_bots_on():
            demo_bots(conn, now)
        run_matchmaking(conn, now)
        season_autopay(conn, now)
        try:
            tour_tick(conn, now)
        except Exception:
            app.logger.exception("Scrim Tokens: Turnier-Takt fehlgeschlagen")
        conn.commit()

    # ---------------------------------------------------------------- Test-Gegner (NUR lokale Vorschau)
    # Mit ST_DEMO_BOTS=1 (steht nur im lokalen Start-Befehl, nie auf dem Server) spielen die Beispiel-Spieler (st_demo_…)
    # gegen dich: sie kommen in die Suche, nehmen an, adden, schreiben und bestätigen deinen Sieg. Melden schon nach 1 Minute.
    demo_bots_on = lambda: A.os.environ.get("ST_DEMO_BOTS") == "1"
    BOT_LINES = ["gl hf 🙌", "bin gleich in der lobby", "gg", "ok 👍", "nice", "lad mich ein"]

    def is_bot(u):
        return str(u).startswith("st_demo_")

    def demo_bots(conn, now):
        busy = {r["user_id"] for r in conn.execute("""SELECT p.user_id FROM st_match_players p JOIN st_matches m ON m.id = p.match_id
                                                     WHERE m.status IN ('accept','live','support')""").fetchall()}
        q = conn.execute("SELECT * FROM st_queue").fetchall()
        for r in q:
            busy.update(json.loads(r["members"]))
        # 1) Wer allein sucht (mind. 3 s), bekommt Test-Gegner in die Suche
        for e in q:
            members = json.loads(e["members"])
            if any(is_bot(u) for u in members) or (now - parse(e["joined_at"])).total_seconds() < 3:
                continue
            if any(x["mode"] == e["mode"] and x["lead_id"] != e["lead_id"] for x in q):
                continue
            free = [r["id"] for r in conn.execute("SELECT id FROM users WHERE id LIKE 'st_demo_%' ORDER BY RANDOM() LIMIT 30").fetchall() if r["id"] not in busy]
            n = MODES[e["mode"]]
            if len(free) < n:
                continue
            bots = free[:n]
            busy.update(bots)
            conn.execute("INSERT OR IGNORE INTO st_queue (lead_id, mode, team_id, members, joined_at, wins) VALUES (?, ?, NULL, ?, ?, ?)",
                         (bots[0], e["mode"], json.dumps(bots), ts(now - timedelta(minutes=3)), stats_of(conn, bots[0])["wins"]))
        # 2) Test-Gegner nehmen nach 2 s an
        for m in conn.execute("SELECT * FROM st_matches WHERE status = 'accept'").fetchall():
            if (now - parse(m["created_at"])).total_seconds() < 2:
                continue
            ps = players(conn, m["id"])
            if not any(is_bot(p["user_id"]) for p in ps):
                continue
            conn.execute("UPDATE st_match_players SET accepted = 1 WHERE match_id = ? AND user_id LIKE 'st_demo_%'", (m["id"],))
            if all(p["accepted"] or is_bot(p["user_id"]) for p in ps):
                start_match(conn, m, now)
        # 2b) Turnier: Bots unter sich spielen ihr Match nach ~25 s aus (nur Vorschau, damit der Baum weiterläuft)
        for m in conn.execute("SELECT * FROM st_matches WHERE status = 'live' AND tournament_id IS NOT NULL").fetchall():
            ps = players(conn, m["id"])
            if ps and all(is_bot(p["user_id"]) for p in ps) and (now - parse(m["started_at"])).total_seconds() >= 25:
                resolve(conn, m, random.choice(["a", "b"]), "confirmed", now)
                conn.execute("UPDATE st_matches SET unlock_at = ? WHERE id = ?", (ts(now + timedelta(minutes=1)), m["id"]))
        # 3) Im Match: adden, schreiben, antworten, Sieg bestätigen
        for m in conn.execute("SELECT * FROM st_matches WHERE status = 'live'").fetchall():
            ps = players(conn, m["id"])
            bots = [p for p in ps if is_bot(p["user_id"])]
            real = [p for p in ps if not is_bot(p["user_id"])]
            if not bots or not real:
                continue
            bside, rside = bots[0]["side"], real[0]["side"]
            age = (now - parse(m["started_at"])).total_seconds()
            chat = conn.execute("SELECT * FROM st_chat WHERE match_id = ? ORDER BY id", (m["id"],)).fetchall()
            said = [c for c in chat if c["user_id"] == bots[0]["user_id"]]
            if age >= 4 and not said:
                sys_msg(conn, m["id"], f"add mich: {bots[0]['epic_name']}", kind="user", user_id=bots[0]["user_id"])
            if age >= 9 and not m[f"{bside}_added"]:
                conn.execute(f"UPDATE st_matches SET {bside}_added = 1 WHERE id = ?", (m["id"],))
                sys_msg(conn, m["id"], f"{bots[0]['sp_name']} hat {side_names(ps, rside)} als Freund hinzugefügt.")
            last = chat[-1] if chat else None
            if last and last["kind"] == "user" and not is_bot(last["user_id"]) and (now - parse(last["created_at"])).total_seconds() >= 2:
                sys_msg(conn, m["id"], random.choice(BOT_LINES), kind="user", user_id=bots[0]["user_id"])
            if m[f"{rside}_vote"] == "w" and not m[f"{bside}_vote"] and m["vote_deadline"] and \
                    (now - (parse(m["vote_deadline"]) - timedelta(minutes=VOTE_MIN))).total_seconds() >= 5:
                conn.execute(f"UPDATE st_matches SET {bside}_vote = 'l' WHERE id = ?", (m["id"],))
                sys_msg(conn, m["id"], f"{bots[0]['sp_name']} hat die Niederlage gemeldet.")
                resolve(conn, m, rside, "confirmed", now)

    undo_sec = lambda: UNDO_SEC if A.os.environ.get("ST_UNDO_SEC") is None else int(A.os.environ["ST_UNDO_SEC"])

    def settle_votes(conn, now):
        """Meldungen, deren Rückgängig-Zeit vorbei ist, werden endgültig – erst jetzt wird entschieden und ausgezahlt."""
        cut = ts(now - timedelta(seconds=undo_sec()))
        rows = conn.execute("""SELECT id, a_vote_at, b_vote_at FROM st_matches WHERE status = 'live'
                               AND ((a_vote_at IS NOT NULL AND a_vote_at <= ?) OR (b_vote_at IS NOT NULL AND b_vote_at <= ?))""", (cut, cut)).fetchall()
        for r in rows:
            for side in sorted([x for x in ("a", "b") if r[f"{x}_vote_at"] and r[f"{x}_vote_at"] <= cut], key=lambda x: r[f"{x}_vote_at"]):
                m = conn.execute("SELECT * FROM st_matches WHERE id = ?", (r["id"],)).fetchone()
                if m["status"] != "live":
                    break
                conn.execute(f"UPDATE st_matches SET {side}_vote_at = NULL WHERE id = ?", (m["id"],))
                other = "b" if side == "a" else "a"
                ov = m[f"{other}_vote"] if not m[f"{other}_vote_at"] else None     # nur endgültige Meldungen des anderen Teams zählen
                if m[f"{side}_vote"] == "l":
                    resolve(conn, m, other, "confirmed" if ov == "w" else "loss_reported", now)
                elif ov == "w":
                    sys_msg(conn, m["id"], "Beide haben einen Sieg gemeldet.")
                    open_ticket(conn, m, "both", None, now)
                elif ov == "l":
                    resolve(conn, m, side, "confirmed", now)
                else:
                    if m["tournament_id"]:
                        conn.execute("UPDATE st_matches SET vote_deadline = ? WHERE id = ?", (ts(now + timedelta(seconds=TOUR_VOTE_SEC)), m["id"]))
                        sys_msg(conn, m["id"], "Der Sieg zählt jetzt. Das andere Team hat 1 Minute zum Bestätigen – sonst gewinnt die Meldung automatisch.")
                    else:
                        conn.execute("UPDATE st_matches SET vote_deadline = ? WHERE id = ?", (ts(now + timedelta(minutes=VOTE_MIN)), m["id"]))
                        sys_msg(conn, m["id"], f"Der Sieg zählt jetzt. Das andere Team hat {VOTE_MIN} Minuten zum Bestätigen.")

    def with_db(write=False):
        """Kontext: holt die DB, löst Fristen auf (unter der Schreibsperre)."""
        class Ctx:
            def __enter__(self):
                A._write_lock.acquire()
                self.conn = A.get_db()
                tick(self.conn)
                return self.conn

            def __exit__(self, *exc):
                try:
                    self.conn.close()
                finally:
                    A._write_lock.release()
        return Ctx()

    def seen(user_id):
        if user_id:
            stb._seen[user_id] = time.time()

    # ---------------------------------------------------------------- Ansicht eines Matches
    def match_view(conn, m, viewer=None, spectator=False):
        ps = players(conn, m["id"])
        me = next((p for p in ps if p["user_id"] == viewer), None)
        tw = {r["user_id"]: r for r in conn.execute(
            f"SELECT user_id, login, is_live, viewers FROM twitch_connections WHERE user_id IN ({','.join('?' * len(ps))})",
            [p["user_id"] for p in ps]).fetchall()} if ps else {}

        def pv(p):
            st = stats_of(conn, p["user_id"])
            t = tw.get(p["user_id"])
            return {"userId": p["user_id"] if not spectator else None, "sp": p["sp_name"], "epic": p["epic_name"] or "–", "rank": st["rank"],
                    "wins": st["rankWins"], "total": st["wins"], "accepted": bool(p["accepted"]), "me": p["user_id"] == viewer,
                    "twitch": {"login": t["login"], "live": bool(t["is_live"]), "viewers": t["viewers"]} if t else None}
        chat = conn.execute("""SELECT c.*, u.username FROM st_chat c LEFT JOIN users u ON u.id = c.user_id
                               WHERE match_id = ? ORDER BY c.id LIMIT 300""", (m["id"],)).fetchall()
        ticket = conn.execute("SELECT * FROM st_tickets WHERE match_id = ? ORDER BY id DESC LIMIT 1", (m["id"],)).fetchone()
        reps = conn.execute("SELECT user_id, filename FROM st_replays WHERE ticket_id = ?", (ticket["id"],)).fetchall() if ticket else []
        my_side = me["side"] if me else None
        out = {
            "id": m["id"], "mode": m["mode"], "status": m["status"], "createdAt": m["created_at"], "acceptDeadline": m["accept_deadline"],
            "startedAt": m["started_at"], "unlockAt": m["unlock_at"], "hostSide": m["host_side"], "voteDeadline": m["vote_deadline"],
            "winner": m["winner"], "how": m["how"], "resolvedAt": m["resolved_at"],
            "a": [pv(p) for p in ps if p["side"] == "a"], "b": [pv(p) for p in ps if p["side"] == "b"],
            "aVote": m["a_vote"] if (not m["a_vote_at"] or my_side == "a") else None,
            "bVote": m["b_vote"] if (not m["b_vote_at"] or my_side == "b") else None,
            "myVoteUntil": ts(parse(m[f"{my_side}_vote_at"]) + timedelta(seconds=undo_sec())) if my_side and m[f"{my_side}_vote_at"] else None,
            "undoSec": undo_sec(), "aAdded": bool(m["a_added"]), "bAdded": bool(m["b_added"]),
            "tournament": ({"id": m["tournament_id"], "title": (tour_row(conn, m["tournament_id"]) or {"title": ""})["title"],
                            "round": (conn.execute("SELECT round_no FROM st_tour_slots WHERE id = ?", (m["t_slot"],)).fetchone() or {"round_no": 0})["round_no"],
                            "voteSec": TOUR_VOTE_SEC, "readySec": TOUR_READY_SEC} if m["tournament_id"] else None),
            "mySide": my_side, "mapCode": map_code(), "mapName": map_name(), "firstTo": FIRST_TO, "voteMinutes": VOTE_MIN,
            "chat": [{"id": c["id"], "kind": c["kind"], "name": c["username"] if c["kind"] == "user" else None,
                      "mine": c["user_id"] == viewer and c["kind"] == "user", "text": c["text"], "at": c["created_at"]} for c in chat],
            "ticket": {"no": ticket["id"], "reason": REASONS.get(ticket["reason"], ticket["reason"]), "status": ticket["status"], "at": ticket["created_at"],
                       "replays": {"mine": next((r["filename"] for r in reps if r["user_id"] == viewer), None),
                                   "count": len(reps)}} if ticket else None,
        }
        if me:
            out["myPay"] = me["paid"]
        return out

    # ---------------------------------------------------------------- Status für den Client
    def my_state(conn, user_id):
        bal, earned = wallet(conn, user_id)
        st = stats_of(conn, user_id)
        today = datetime.now(BERLIN).strftime("%Y-%m-%d")
        today_earned = conn.execute(
            "SELECT COALESCE(SUM(amount),0) s FROM st_ledger WHERE user_id = ? AND amount > 0 AND reason NOT IN ('payout_refund') "
            "AND date(datetime(created_at, '+1 hour')) = ?", (user_id, today)).fetchone()["s"]
        bonus_used = min(BONUS_WINS, matches_before(conn, user_id))
        q = conn.execute("SELECT * FROM st_queue WHERE lead_id = ? OR members LIKE ?", (user_id, f'%"{user_id}"%')).fetchone()
        mid = active_match_id(conn, user_id)
        m = conn.execute("SELECT * FROM st_matches WHERE id = ?", (mid,)).fetchone() if mid else None
        ban = conn.execute("SELECT until FROM st_bans WHERE user_id = ? AND until > ?", (user_id, ts(now_utc()))).fetchone()
        last = conn.execute("""SELECT m.* FROM st_match_players p JOIN st_matches m ON m.id = p.match_id
                               WHERE p.user_id = ? AND m.status IN ('done','void') AND m.resolved_at >= ? ORDER BY m.resolved_at DESC LIMIT 1""",
                            (user_id, ts(now_utc() - timedelta(minutes=30)))).fetchone()
        return {
            "loggedIn": True, "userId": user_id, "name": name_of(conn, user_id), "epic": epic_of(conn, user_id),
            "wallet": bal, "earned": earned, "today": round2(today_earned), "bonusUsed": bonus_used, "isAdmin": user_id in A.ADMIN_USER_IDS, "inTournament": tour_busy(conn, user_id),
            "referrals": referral_count(conn, user_id),
            "wins": st["wins"], "losses": st["losses"], "streak": st["streak"], "best": st["best"], "rank": st["rank"], "split": st["split"],
            "rankWins": st["rankWins"], "rankResetAt": ts(rank_period(now_utc())[1]),
            "queue": {"mode": q["mode"], "since": q["joined_at"], "lead": q["lead_id"] == user_id, "members": json.loads(q["members"])} if q else None,
            "match": match_view(conn, m, user_id) if m else None,
            "lastMatch": match_view(conn, last, user_id) if last and not m else None,
            "banUntil": ban["until"] if ban else None,
        }

    def launch_at():
        v = A.os.environ.get("ST_LAUNCH_AT", LAUNCH_AT_DEFAULT)
        return parse(v) if v and v != "0" else None

    def prelaunch(user_id=None):
        """True, solange Scrim Tokens noch nicht freigeschaltet ist (Admins dürfen schon spielen)."""
        la = launch_at()
        return bool(la and now_utc() < la and not (user_id and user_id in A.ADMIN_USER_IDS))

    def public_info(conn):
        now = time.time()
        # online = in den letzten 3 Min. auf der Seite – plus alle, die gerade in einem Match oder in der Suche sind
        busy = {r["user_id"] for r in conn.execute("""SELECT p.user_id FROM st_match_players p JOIN st_matches m ON m.id = p.match_id
                                                        WHERE m.status IN ('accept','live','support')""").fetchall()}
        for r in conn.execute("SELECT members FROM st_queue").fetchall():
            busy.update(json.loads(r["members"]))
        online = len({u for u, t in stb._seen.items() if now - t < 180} | busy)
        inplay = conn.execute("SELECT COUNT(*) c FROM st_matches WHERE status IN ('live','support')").fetchone()["c"]
        queues = {m: conn.execute("SELECT COUNT(*) c FROM st_queue WHERE mode = ?", (m,)).fetchone()["c"] for m in MODES}
        la = launch_at()
        return {"online": online, "inplay": inplay, "queues": queues, "mapCode": map_code(), "mapName": map_name(),
                "launchAt": ts(la) if la and now_utc() < la else None,
                "rules": {"pay": PAY_WIN, "bonusPay": PAY_BONUS, "bonusWins": BONUS_WINS, "payoutAt": PAYOUT_MIN, "voteMinutes": VOTE_MIN,
                          "reportAfter": REPORT_AFTER_MIN, "firstTo": FIRST_TO, "acceptSec": ACCEPT_SEC, "convertFeePct": CONVERT_FEE_PCT,
                          "convertStep": CONVERT_STEP, "bankFeePct": BANK_FEE_PCT, "giftFeeTokens": GIFT_FEE_TOKENS,
                          "minViewers": stb.TWITCH_MIN_VIEWERS, "streamFactor": stb.TWITCH_BONUS_FACTOR}}

    @app.route("/api/st/state")
    def st_state():
        user_id = uid()
        seen(user_id)
        with with_db() as conn:
            out = {"info": public_info(conn)}
            if user_id and conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone():
                out["me"] = my_state(conn, user_id)
            else:
                out["me"] = {"loggedIn": False}
        return jsonify(out)

    # ---------------------------------------------------------------- Suche
    @app.route("/api/st/queue", methods=["POST"])
    @A.login_required
    def st_queue_join():
        user_id = uid()
        data = request.get_json(silent=True) or {}
        mode = data.get("mode")
        if mode not in MODES:
            return err("Unbekannter Modus.")
        if prelaunch(user_id):
            return err("Scrim Tokens startet am Samstag, 2. Januar um 15:00 Uhr – bis dahin machen wir die Map fertig.", code="prelaunch")
        with with_db() as conn:
            if not epic_of(conn, user_id):
                return err("Verknüpfe zuerst dein Epic-Konto – sonst kann dein Gegner dich nicht adden.", code="epic")
            ban = conn.execute("SELECT until FROM st_bans WHERE user_id = ? AND until > ?", (user_id, ts(now_utc()))).fetchone()
            if ban:
                return err("Du hast ein Match nicht angenommen – du kannst gleich wieder suchen.", banUntil=ban["until"])
            members = [user_id]
            team_id = None
            if MODES[mode] > 1:
                team_id = data.get("teamId")
                t = conn.execute("SELECT * FROM st_teams WHERE id = ? AND mode = ?", (team_id, mode)).fetchone() if team_id else None
                if not t:
                    return err(f"Wähle ein {mode}-Team – oder lege eins unter „Teams“ an.")
                members = team_members(conn, t["id"])
                if user_id not in members:
                    return err("Du bist nicht in diesem Team.")
                if len(members) != MODES[mode]:
                    return err(f"Für {mode} braucht dein Team genau {MODES[mode]} Spieler.")
                for u in members:
                    if u != user_id and not epic_of(conn, u):
                        return err(f"{name_of(conn, u)} hat noch kein Epic-Konto verknüpft.")
            for u in members:
                if active_match_id(conn, u):
                    return err("Du hast schon ein laufendes Match." if u == user_id else f"{name_of(conn, u)} spielt gerade ein Match.")
                if tour_busy(conn, u):
                    return err("Du spielst gerade ein Turnier – die normale Suche geht danach wieder." if u == user_id
                               else f"{name_of(conn, u)} spielt gerade ein Turnier.")
                if conn.execute("SELECT 1 FROM st_queue WHERE lead_id = ? OR members LIKE ?", (u, f'%"{u}"%')).fetchone():
                    return err("Du suchst schon." if u == user_id else f"{name_of(conn, u)} sucht gerade schon.")
            conn.execute("INSERT INTO st_queue (lead_id, mode, team_id, members, joined_at, wins) VALUES (?, ?, ?, ?, ?, ?)",
                         (user_id, mode, team_id, json.dumps(members), ts(now_utc()), stats_of(conn, user_id)["wins"]))
            run_matchmaking(conn, now_utc())
            conn.commit()
            return jsonify(my_state(conn, user_id))

    @app.route("/api/st/queue/leave", methods=["POST"])
    @A.login_required
    def st_queue_leave():
        user_id = uid()
        with with_db() as conn:
            conn.execute("DELETE FROM st_queue WHERE lead_id = ? OR members LIKE ?", (user_id, f'%"{user_id}"%'))
            conn.commit()
            return jsonify(my_state(conn, user_id))

    # ---------------------------------------------------------------- Match-Aktionen
    def load_my_match(conn, match_id, user_id):
        m = conn.execute("SELECT * FROM st_matches WHERE id = ?", (match_id,)).fetchone()
        if not m:
            return None, None
        p = conn.execute("SELECT * FROM st_match_players WHERE match_id = ? AND user_id = ?", (match_id, user_id)).fetchone()
        return m, p

    @app.route("/api/st/match/<mid>/<action>", methods=["POST"])
    @A.login_required
    def st_match_action(mid, action):
        user_id = uid()
        data = request.get_json(silent=True) or {}
        with with_db() as conn:
            m, p = load_my_match(conn, mid, user_id)
            if not m or not p:
                return err("Match nicht gefunden.", 404)
            now = now_utc()
            side, other = p["side"], ("b" if p["side"] == "a" else "a")
            if action == "accept":
                if m["status"] != "accept":
                    return err("Das Match ist schon gestartet oder abgelaufen.")
                conn.execute("UPDATE st_match_players SET accepted = 1 WHERE match_id = ? AND user_id = ?", (mid, user_id))
                if all(x["accepted"] for x in players(conn, mid)):
                    start_match(conn, m, now)
            elif action == "decline":
                if m["status"] != "accept":
                    return err("Das Match läuft schon.")
                conn.execute("UPDATE st_matches SET accept_deadline = ? WHERE id = ?", (ts(now - timedelta(seconds=1)), mid))
                conn.execute("UPDATE st_match_players SET accepted = 0 WHERE match_id = ? AND user_id = ?", (mid, user_id))
                conn.commit()
                tick(conn)
            elif action == "added":
                if m["status"] != "live":
                    return err("Das Match läuft nicht.")
                conn.execute(f"UPDATE st_matches SET {side}_added = 1 WHERE id = ?", (mid,))
                sys_msg(conn, mid, f"{p['sp_name']} hat {side_names(players(conn, mid), other)} als Freund hinzugefügt.")
            elif action == "report":
                result = data.get("result")
                if m["status"] != "live":
                    return err("Melden geht nur bei einem laufenden Match.")
                if parse(m["unlock_at"]) > now:
                    return err(f"Melden geht ab {REPORT_AFTER_MIN} Minuten nach dem Start.")
                if result not in ("win", "loss"):
                    return err("Bitte „gewonnen“ oder „verloren“ melden.")
                if m[f"{side}_vote"]:
                    return err("Du hast schon gemeldet." + (" Mit „Rückgängig“ kannst du es noch ändern." if m[f"{side}_vote_at"] else ""))
                # Ohne Rückfrage: die Meldung steht sofort, kann aber UNDO_SEC Sekunden lang zurückgenommen werden.
                conn.execute(f"UPDATE st_matches SET {side}_vote = ?, {side}_vote_at = ? WHERE id = ?", ("w" if result == "win" else "l", ts(now), mid))
                sys_msg(conn, mid, f"{p['sp_name']} hat {'einen Sieg' if result == 'win' else 'die Niederlage'} gemeldet – zählt in {undo_sec()} Sekunden.")
            elif action == "undo":
                if m["status"] != "live" or not m[f"{side}_vote_at"]:
                    return err("Zu spät – die Meldung zählt schon.")
                if (now - parse(m[f"{side}_vote_at"])).total_seconds() >= undo_sec():
                    settle_votes(conn, now)
                    return err("Zu spät – die Meldung zählt schon.")
                conn.execute(f"UPDATE st_matches SET {side}_vote = NULL, {side}_vote_at = NULL WHERE id = ?", (mid,))
                sys_msg(conn, mid, f"{p['sp_name']} hat die Meldung zurückgenommen.")
            elif action == "problem":
                reason = data.get("reason")
                if reason not in REASONS or reason == "both":
                    return err("Bitte wähle, was passiert ist.")
                if m["status"] not in ("live",):
                    return err("Für dieses Match geht das nicht mehr.")
                open_ticket(conn, m, reason, user_id, now)
            elif action == "chat":
                text = " ".join(str(data.get("text") or "").split())[:CHAT_MAX]
                if not text:
                    return err("Leere Nachricht.")
                if m["status"] not in ("accept", "live", "support"):
                    return err("Der Chat ist nach dem Match geschlossen.")
                last = conn.execute("SELECT created_at FROM st_chat WHERE match_id = ? AND user_id = ? ORDER BY id DESC LIMIT 1", (mid, user_id)).fetchone()
                if last and (now - parse(last["created_at"])).total_seconds() < 1:
                    return err("Nicht so schnell 🙂")
                sys_msg(conn, mid, text, kind="user", user_id=user_id)
            else:
                return err("Unbekannte Aktion.", 404)
            settle_votes(conn, now)
            conn.commit()
            return jsonify(my_state(conn, user_id))

    @app.route("/api/st/match/<mid>/replay", methods=["POST"])
    @A.login_required
    def st_replay_upload(mid):
        user_id = uid()
        f = request.files.get("file")
        if not f or not f.filename:
            return err("Keine Datei.")
        if not f.filename.lower().endswith(".replay"):
            return err("Bitte die .replay-Datei aus Fortnite hochladen.")
        with with_db() as conn:
            m, p = load_my_match(conn, mid, user_id)
            t = conn.execute("SELECT * FROM st_tickets WHERE match_id = ? AND status = 'open'", (mid,)).fetchone() if m else None
            if not p or not t:
                return err("Für dieses Match ist kein Support-Fall offen.")
            path = replay_dir / f"{mid}_{user_id}_{secrets.token_hex(4)}.replay"
            f.save(path)
            size = path.stat().st_size
            if size > 200 * 1024 * 1024:
                path.unlink()
                return err("Die Datei ist zu groß (max. 200 MB).")
            conn.execute("INSERT INTO st_replays (ticket_id, user_id, filename, path, size) VALUES (?, ?, ?, ?, ?)",
                         (t["id"], user_id, f.filename[:120], str(path), size))
            sys_msg(conn, mid, f"{p['sp_name']} hat sein Replay hochgeladen.")
            conn.commit()
            return jsonify(my_state(conn, user_id))

    # ---------------------------------------------------------------- Öffentlich: Live, Zuschauen, Spieler
    @app.route("/api/st/live")
    def st_live():
        seen(uid())
        with with_db() as conn:
            rows = conn.execute("SELECT * FROM st_matches WHERE status IN ('live','support') ORDER BY started_at DESC LIMIT 60").fetchall()
            done = conn.execute("SELECT * FROM st_matches WHERE status = 'done' ORDER BY resolved_at DESC LIMIT 8").fetchall()
            now = now_utc()

            def row(m):
                v = match_view(conn, m, spectator=True)
                phase = "support" if m["status"] == "support" else "wait" if m["vote_deadline"] else \
                    "report" if parse(m["unlock_at"]) <= now else "play"
                return {"id": m["id"], "mode": m["mode"], "phase": phase, "min": int((now - parse(m["started_at"])).total_seconds() // 60),
                        "a": v["a"], "b": v["b"]}
            live = [row(m) for m in rows]
            fin = []
            for m in done:
                ps = players(conn, m["id"])
                fin.append({"id": m["id"], "mode": m["mode"], "w": [p["sp_name"] for p in ps if p["side"] == m["winner"]],
                            "l": [p["sp_name"] for p in ps if p["side"] != m["winner"]], "how": m["how"],
                            "ago": int((now - parse(m["resolved_at"])).total_seconds() // 60),
                            "pay": max([p["paid"] for p in ps if p["side"] == m["winner"]] or [0])})
            return jsonify({"live": live, "done": fin, "info": public_info(conn)})

    @app.route("/api/st/watch/<mid>")
    def st_watch(mid):
        # Zuschauen bei fremden Matches gibt es für Spieler nicht mehr (Rafael, 31.12.2026) -- nur der Support tritt bei
        admin = uid() in A.ADMIN_USER_IDS
        with with_db() as conn:
            m = conn.execute("SELECT * FROM st_matches WHERE id = ? AND status IN ('accept','live','support','done')", (mid,)).fetchone()
            # Turnier-Matches darf jeder ansehen (Klick im Turnierbaum), normale Matches nur der Support
            if not m or (not admin and not m["tournament_id"]):
                return err("Match nicht gefunden.", 404)
            if admin and not conn.execute("SELECT 1 FROM st_chat WHERE match_id = ? AND kind = 'support' AND text = ?", (mid, ADMIN_JOIN)).fetchone() \
                    and m["status"] in ("live", "support") and request.args.get("join") == "1":
                sys_msg(conn, mid, ADMIN_JOIN, kind="support")
                conn.commit()
            v = match_view(conn, m, uid(), spectator=True)
            for c in v["chat"]:
                c["mine"] = False
            v["admin"] = admin
            return jsonify(v)

    ADMIN_JOIN = "🛡️ Ein Admin ist dem Match beigetreten und hilft euch weiter."

    @app.route("/api/st/admin/match/<mid>/<action>", methods=["POST"])
    @A.admin_required
    def st_admin_match(mid, action):
        """Support im Match-Raum: schreiben ('chat') oder entscheiden ('decide': winner a|b|void)."""
        d = request.get_json(silent=True) or {}
        with with_db() as conn:
            m = conn.execute("SELECT * FROM st_matches WHERE id = ?", (mid,)).fetchone()
            if not m:
                return err("Match nicht gefunden.", 404)
            now = now_utc()
            if action == "chat":
                text = str(d.get("text") or "").strip()[:CHAT_MAX]
                if not text:
                    return err("Leere Nachricht.")
                sys_msg(conn, mid, text, kind="support")
            elif action == "decide":
                w = d.get("winner")
                if w not in ("a", "b", "void"):
                    return err("Bitte Sieger wählen.")
                if m["status"] not in ("accept", "live", "support"):
                    return err("Das Match ist schon entschieden.")
                conn.execute("UPDATE st_tickets SET status = 'decided', decision = ?, decided_by = ?, decided_at = CURRENT_TIMESTAMP "
                             "WHERE match_id = ? AND status = 'open'", (w, uid(), mid))
                ps = players(conn, mid)
                note = str(d.get("note") or "").strip()[:300]
                sys_msg(conn, mid, ("Der Support hat entschieden: " + ("Match annulliert." if w == "void" else f"Sieg für {side_names(ps, w)}."))
                        + (f" {note}" if note else ""), kind="support")
                if m["status"] == "accept":
                    conn.execute("UPDATE st_matches SET status = 'live', started_at = COALESCE(started_at, ?), unlock_at = ? WHERE id = ?", (ts(now), ts(now), mid))
                    m = conn.execute("SELECT * FROM st_matches WHERE id = ?", (mid,)).fetchone()
                resolve(conn, m, None if w == "void" else w, "support", now)
            else:
                return err("Unbekannte Aktion.", 404)
            conn.commit()
            v = match_view(conn, conn.execute("SELECT * FROM st_matches WHERE id = ?", (mid,)).fetchone(), uid(), spectator=True)
            v["admin"] = True
            return jsonify(v)

    # ---- Videoclips als Beweis (im Chat oder beim Problem melden)
    CLIP_EXT = {".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm", ".m4v": "video/mp4", ".mkv": "video/x-matroska"}

    @app.route("/api/st/match/<mid>/clip", methods=["POST"])
    @A.login_required
    def st_clip_upload(mid):
        user_id = uid()
        f = request.files.get("file")
        if not f or not f.filename:
            return err("Keine Datei.")
        ext = A.os.path.splitext(f.filename.lower())[1]
        if ext not in CLIP_EXT:
            return err("Bitte ein Video hochladen (MP4, MOV oder WEBM).")
        with with_db() as conn:
            m = conn.execute("SELECT * FROM st_matches WHERE id = ?", (mid,)).fetchone()
            me = conn.execute("SELECT * FROM st_match_players WHERE match_id = ? AND user_id = ?", (mid, user_id)).fetchone()
            if not m or (not me and user_id not in A.ADMIN_USER_IDS):
                return err("Match nicht gefunden.", 404)
            if m["status"] == "void" or (m["resolved_at"] and parse(m["resolved_at"]) < now_utc() - timedelta(days=2)):
                return err("Für dieses Match kannst du nichts mehr hochladen.")
            path = clip_dir / f"{mid}_{secrets.token_hex(6)}{ext}"
            f.save(path)
            size = path.stat().st_size
            if size > 300 * 1024 * 1024:
                path.unlink()
                return err("Das Video ist zu groß (max. 300 MB) – kürz es bitte auf die wichtige Stelle.")
            cur = conn.execute("INSERT INTO st_clips (match_id, user_id, filename, path, size, mime) VALUES (?, ?, ?, ?, ?, ?)",
                               (mid, user_id, f.filename[:120], str(path), size, CLIP_EXT[ext]))
            who = me["sp_name"] if me else "Support"
            sys_msg(conn, mid, json.dumps({"clip": cur.lastrowid, "name": f.filename[:80], "size": size, "by": who}), kind="clip", user_id=user_id)
            if m["status"] == "support":
                A.notify_admins(conn, "st_ticket", "Scrim Tokens: neuer Clip im Support-Fall", f"Match #{mid}: {who} hat ein Video hochgeladen.", link="admin")
            conn.commit()
            return jsonify(my_state(conn, user_id)) if me else jsonify({"ok": True})

    @app.route("/api/st/clip/<int:cid>")
    @A.login_required
    def st_clip_get(cid):
        user_id = uid()
        with with_db() as conn:
            c = conn.execute("SELECT * FROM st_clips WHERE id = ?", (cid,)).fetchone()
            if not c:
                return err("Video nicht gefunden.", 404)
            allowed = user_id in A.ADMIN_USER_IDS or conn.execute(
                "SELECT 1 FROM st_match_players WHERE match_id = ? AND user_id = ?", (c["match_id"], user_id)).fetchone()
            if not allowed:
                return err("Kein Zugriff.", 403)
        return A.send_file(c["path"], mimetype=c["mime"] or "video/mp4", conditional=True, download_name=c["filename"] or "clip.mp4")

    @app.route("/api/st/player/<path:name>")
    def st_player(name):
        with with_db() as conn:
            u = conn.execute("SELECT id, username, created_at FROM users WHERE username = ? COLLATE NOCASE", (name,)).fetchone()
            if not u:
                return err("Spieler nicht gefunden.", 404)
            st = stats_of(conn, u["id"])
            left = conn.execute("""SELECT COUNT(*) c FROM st_match_players p JOIN st_matches m ON m.id = p.match_id
                                   WHERE p.user_id = ? AND m.status = 'void' AND m.how = 'not_accepted' AND p.accepted = 0""", (u["id"],)).fetchone()["c"]
            noshow = conn.execute("""SELECT COUNT(*) c FROM st_tickets t JOIN st_match_players p ON p.match_id = t.match_id
                                     JOIN st_matches m ON m.id = t.match_id WHERE p.user_id = ? AND t.reason = 'noshow'
                                     AND t.status = 'decided' AND m.winner IS NOT NULL AND m.winner != p.side""", (u["id"],)).fetchone()["c"]
            warns = conn.execute("SELECT COUNT(*) c FROM st_warnings WHERE user_id = ?", (u["id"],)).fetchone()["c"]
            tot = st["wins"] + st["losses"]
            t = conn.execute("SELECT login, is_live, viewers FROM twitch_connections WHERE user_id = ?", (u["id"],)).fetchone()
            return jsonify({"name": u["username"], "epic": epic_of(conn, u["id"]), "rank": st["rank"], "rankWins": st["rankWins"], "wins": st["wins"], "losses": st["losses"],
                            "matches": tot, "rate": round(st["wins"] / tot * 100) if tot else 0, "streak": st["streak"], "best": st["best"],
                            "form": st["form"], "split": st["split"], "left": left + noshow,
                            "reliability": round((1 - (left + noshow) / (tot + left)) * 1000) / 10 if (tot + left) else 100,
                            "warnings": warns, "since": st["first"] or u["created_at"],
                            "twitch": {"login": t["login"], "live": bool(t["is_live"]), "viewers": t["viewers"]} if t else None})

    @app.route("/api/st/history")
    @A.login_required
    def st_history():
        user_id = uid()
        with with_db() as conn:
            rows = conn.execute("""SELECT m.*, p.side, p.paid FROM st_match_players p JOIN st_matches m ON m.id = p.match_id
                                   WHERE p.user_id = ? AND m.status IN ('live','support','done') ORDER BY m.created_at DESC LIMIT 200""", (user_id,)).fetchall()
            out = []
            for m in rows:
                ps = players(conn, m["id"])
                res = "p" if m["status"] != "done" else ("w" if m["winner"] == m["side"] else "l")
                out.append({"id": m["id"], "mode": m["mode"], "at": m["resolved_at"] or m["started_at"], "res": res, "how": m["how"] or m["status"],
                            "vs": [[p["sp_name"], p["rank"]] for p in ps if p["side"] != m["side"]], "pay": m["paid"]})
            return jsonify({"matches": out})

    @app.route("/api/st/ledger")
    @A.login_required
    def st_ledger():
        with with_db() as conn:
            rows = conn.execute("SELECT * FROM st_ledger WHERE user_id = ? ORDER BY id DESC LIMIT 200", (uid(),)).fetchall()
            pays = conn.execute("SELECT * FROM st_payouts WHERE user_id = ? ORDER BY id DESC LIMIT 50", (uid(),)).fetchall()
            return jsonify({"entries": [{"amount": r["amount"], "reason": r["reason"], "ref": r["ref"], "at": r["created_at"]} for r in rows],
                            "payouts": [{"id": p["id"], "kind": p["kind"], "tokens": p["tokens"], "amountCents": p["amount_cents"], "spTokens": p["sp_tokens"],
                                         "status": p["status"], "at": p["created_at"], "giftBrand": p["gift_brand"],
                                         "giftCode": A.decrypt_secret(p["gift_code_encrypted"]) if p["gift_code_encrypted"] and p["status"] == "paid" else None}
                                        for p in pays]})

    # ---------------------------------------------------------------- Auszahlen / Umwandeln
    @app.route("/api/st/payout", methods=["POST"])
    @A.login_required
    def st_payout():
        user_id = uid()
        data = request.get_json(silent=True) or {}
        kind = data.get("kind")
        with with_db() as conn:
            bal, _ = wallet(conn, user_id)
            if kind == "convert":
                tokens = data.get("tokens")
                if not isinstance(tokens, int) or isinstance(tokens, bool) or tokens < PAYOUT_MIN or tokens % CONVERT_STEP:
                    return err(f"Umwandeln geht ab {PAYOUT_MIN} Tokens in {CONVERT_STEP}er-Schritten.")
                if tokens > bal + 1e-9:
                    return err("So viele Tokens hast du nicht.")
                sp = tokens * (100 - CONVERT_FEE_PCT) // 100
                cur = conn.execute("INSERT INTO st_payouts (user_id, kind, tokens, sp_tokens, status, decided_at) VALUES (?, 'convert', ?, ?, 'paid', CURRENT_TIMESTAMP)",
                                   (user_id, tokens, sp))
                credit(conn, user_id, -tokens, "convert", str(cur.lastrowid))
                A.add_credits(conn, user_id, sp, "st_convert", str(cur.lastrowid))
                conn.commit()
                return jsonify({"ok": True, "spTokens": sp, "me": my_state(conn, user_id)})
            epic_state = A.epic_verification_state(conn, user_id)
            if not epic_state["linked"]:
                return err("Verknüpfe zuerst dein Epic-Konto.", code="epic_not_linked")
            if not epic_state["verified"] and epic_state["status"] != "pending":
                return err("Bestätige vor deiner ersten Auszahlung, dass das Epic-Konto dir gehört.", code="epic_unverified")
            if kind == "bank":
                tokens = data.get("tokens")
                if not isinstance(tokens, int) or isinstance(tokens, bool) or tokens < PAYOUT_MIN:
                    return err(f"Auszahlen geht ab {PAYOUT_MIN} ganzen Tokens.")
                if not conn.execute("SELECT 1 FROM payout_bank_details WHERE user_id = ?", (user_id,)).fetchone():
                    return err("Bitte hinterlege zuerst deine Bankdaten (Profil → Auszahlung) – oder wähle eine Guthabenkarte.", code="no_bank")
                fee = -(-tokens * 100 * BANK_FEE_PCT // 100)
                amount, brand, region = tokens * 100 - fee, None, None
            elif kind == "giftcard":
                amount = data.get("amountCents")
                brand, region = data.get("giftBrand"), data.get("giftRegion") or "DE"
                card = A.GIFT_CARDS.get(brand)
                if not card or region not in A.GIFT_REGIONS:
                    return err("Bitte wähle eine Guthabenkarte und das Land deines Store-Kontos.")
                if not isinstance(amount, int) or amount % 100 or amount < PAYOUT_MIN * 100 or (not card.get("free") and amount not in [v * 100 for v in card["values"]]):
                    return err("Diesen Kartenwert gibt es nicht.")
                fee = GIFT_FEE_TOKENS * 100
                tokens = (amount + fee) // 100
            else:
                return err("Unbekannte Auszahlungsart.")
            if tokens > bal + 1e-9:
                return err(f"Dafür brauchst du {tokens} Tokens.", code="not_enough_tokens")
            cur = conn.execute("INSERT INTO st_payouts (user_id, kind, tokens, amount_cents, fee_cents, gift_brand, gift_region) VALUES (?, ?, ?, ?, ?, ?, ?)",
                               (user_id, kind, tokens, amount, fee, brand, region))
            credit(conn, user_id, -tokens, "payout", str(cur.lastrowid))
            A.notify_admins(conn, "st_payout", "Scrim Tokens: neue Auszahlung", f"{name_of(conn, user_id)}: {tokens} Tokens ({kind})", link="admin")
            conn.commit()
            return jsonify({"ok": True, "amountCents": amount, "feeCents": fee, "tokens": tokens, "me": my_state(conn, user_id)})

    # ---------------------------------------------------------------- Ränge, Aufgaben, Saison
    @app.route("/api/st/ranks")
    def st_ranks():
        user_id = uid()
        with with_db() as conn:
            ps, pe, k = rank_period(now_utc())
            rows = conn.execute("""SELECT p.user_id, SUM(CASE WHEN m.winner = p.side THEN 1 ELSE 0 END) w FROM st_match_players p
                                   JOIN st_matches m ON m.id = p.match_id WHERE m.status = 'done' AND m.resolved_at >= ? AND m.resolved_at < ? AND COALESCE(m.counted, 1) = 1
                                   GROUP BY p.user_id""", (ts(ps), ts(pe))).fetchall()
            n = len(rows) or 1
            got = {r["ref"].split(":", 1)[1] for r in conn.execute("SELECT ref FROM st_ledger WHERE user_id = ? AND reason = 'rank_reward' AND ref LIKE ?",
                                                                    (user_id, f"p{k}:%")).fetchall()} if user_id else set()
            dist = [{"rank": r, "min": need, "reward": RANK_REWARDS.get(r, 0), "got": r in got,
                     "pct": round(sum(1 for x in rows if (x["w"] or 0) >= need) / n * 100, 1) if rows else (100 if need == 0 else 0)}
                    for r, need in RANKS]
            return jsonify({"ranks": dist, "players": len(rows), "period": {"no": k + 1, "start": ts(ps), "end": ts(pe), "weeks": RANK_PERIOD_WEEKS},
                            "totalRewards": round2(sum(RANK_REWARDS.values()))})

    def period_keys(now_b):
        day = now_b.strftime("%Y-%m-%d")
        monday = (now_b - timedelta(days=now_b.weekday())).strftime("%Y-%m-%d")
        return day, monday

    def task_progress(conn, user_id):
        now_b = datetime.now(BERLIN)
        day, monday = period_keys(now_b)
        rows = conn.execute("""SELECT m.mode, m.winner, p.side, m.resolved_at, p.wins_at_start,
                               (SELECT MAX(q.wins_at_start) FROM st_match_players q WHERE q.match_id = m.id AND q.side != p.side) opp_wins
                               FROM st_match_players p JOIN st_matches m ON m.id = p.match_id
                               WHERE p.user_id = ? AND m.status = 'done' AND m.resolved_at >= ? AND COALESCE(m.counted, 1) = 1""",
                            (user_id, ts((now_b - timedelta(days=now_b.weekday() + 8)).astimezone(timezone.utc).replace(tzinfo=None)))).fetchall()

        def bday(r):
            return parse(r["resolved_at"]).replace(tzinfo=timezone.utc).astimezone(BERLIN).strftime("%Y-%m-%d")
        d_rows = [r for r in rows if bday(r) == day]
        w_rows = [r for r in rows if bday(r) >= monday]
        # wie weit ist jede Kette? Abgeholte Stufen stehen im Ledger als task / "<id>:<Zeitraum>:<Stufe>"
        claims = {}
        for r in conn.execute("SELECT ref, created_at FROM st_ledger WHERE user_id = ? AND reason = 'task' AND (ref LIKE ? OR ref LIKE ?)",
                              (user_id, f"%:{day}:%", f"%:{monday}:%")).fetchall():
            parts = (r["ref"] or "").split(":")
            if len(parts) >= 2:
                claims.setdefault(parts[0], []).append((int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0, r["created_at"]))

        def counts(kind, rws):
            if kind == "play":
                return len(rws)
            if kind == "win":
                return sum(1 for r in rws if r["winner"] == r["side"])
            if kind == "team":
                return sum(1 for r in rws if r["mode"] != "1v1")
            if kind == "upset":
                return sum(1 for r in rws if r["winner"] == r["side"] and rank_index(rank_for(r["opp_wins"] or 0)) > rank_index(rank_for(r["wins_at_start"] or 0)))
            return len({bday(r) for r in rws})          # days

        days = {r["d"] for r in conn.execute("""SELECT DISTINCT date(datetime(m.resolved_at, '+1 hour')) d FROM st_match_players p
                                                 JOIN st_matches m ON m.id = p.match_id WHERE p.user_id = ? AND m.status = 'done'""", (user_id,)).fetchall()}
        streak = 0
        d = now_b.date()
        while d.strftime("%Y-%m-%d") in days:
            streak += 1
            d -= timedelta(days=1)
        out = []
        for tid, (per, kind, steps) in TASKS.items():
            got = sorted(claims.get(tid, []))
            step = len(got)                                   # nächste Stufe (0-basiert)
            base = d_rows if per == "day" else w_rows
            if got and kind != "days":                        # nach dem Abholen zählt die nächste Stufe wieder ab 0
                since = max(c for _, c in got)
                base = [r for r in base if r["resolved_at"] > since]
            done_all = step >= len(steps)
            need, reward = steps[min(step, len(steps) - 1)]
            prog = counts(kind, base)
            out.append({"id": tid, "period": per, "kind": kind, "step": min(step, len(steps) - 1), "steps": [{"need": n, "reward": rw} for n, rw in steps],
                        "progress": need if done_all else min(prog, need), "need": need, "reward": reward, "claimed": done_all,
                        "next": None if step + 1 >= len(steps) else {"need": steps[step + 1][0], "reward": steps[step + 1][1]},
                        "total": round2(sum(rw for _, rw in steps))})
        return {"tasks": out, "streak": streak, "streakDays": STREAK_DAYS, "streakBonus": STREAK_BONUS, "playedDays": sorted(days)[-7:]}

    @app.route("/api/st/tasks")
    @A.login_required
    def st_tasks():
        with with_db() as conn:
            return jsonify(task_progress(conn, uid()))

    @app.route("/api/st/tasks/<tid>/claim", methods=["POST"])
    @A.login_required
    def st_task_claim(tid):
        user_id = uid()
        if tid not in TASKS:
            return err("Unbekannte Aufgabe.", 404)
        with with_db() as conn:
            tp = task_progress(conn, user_id)
            t = next(x for x in tp["tasks"] if x["id"] == tid)
            if t["progress"] < t["need"]:
                return err("Diese Aufgabe ist noch nicht geschafft.")
            if t["claimed"]:
                return err("Alle Stufen sind für heute geschafft." if t["period"] == "day" else "Alle Stufen sind für diese Woche geschafft.")
            day, monday = period_keys(datetime.now(BERLIN))
            if not credit(conn, user_id, t["reward"], "task", f"{tid}:{day if t['period'] == 'day' else monday}:{t['step']}"):
                return err("Schon abgeholt.")
            if tp["streak"] >= STREAK_DAYS:
                credit(conn, user_id, STREAK_BONUS, "streak", f"streak:{datetime.now(BERLIN).strftime('%Y-%m-%d')}")
            conn.commit()
            return jsonify({"ok": True, **task_progress(conn, user_id), "me": my_state(conn, user_id)})

    def week_day(i):
        """Erster Tag (Berlin) der Woche i – fortlaufend gezählt ab dem Saisonstart."""
        return season_start_date() + timedelta(days=7 * i)

    def week_bounds(i):
        d = week_day(i)
        start = d.replace(tzinfo=BERLIN).astimezone(timezone.utc).replace(tzinfo=None)
        end = (d + timedelta(days=7)).replace(tzinfo=BERLIN).astimezone(timezone.utc).replace(tzinfo=None)
        return start, end

    def current_week(now):
        s, _ = week_bounds(0)
        if now < s:
            return None
        return int((now - s).total_seconds() // (7 * 86400))

    def boards(conn, i):
        """Ranglisten einer Woche + wer Preisgeld bekommt (jeder höchstens einen Preis, seinen höchsten)."""
        s, e = week_bounds(i)
        rows = conn.execute("""SELECT p.user_id, p.side, m.id, m.winner, m.resolved_at FROM st_match_players p JOIN st_matches m ON m.id = p.match_id
                               WHERE m.status = 'done' AND m.resolved_at >= ? AND m.resolved_at < ? AND COALESCE(m.counted, 1) = 1 ORDER BY m.resolved_at""", (ts(s), ts(e))).fetchall()
        per = {}
        for r in rows:
            d = per.setdefault(r["user_id"], {"wins": 0, "matches": 0, "streak": 0, "cur": 0, "streak_at": None, "opp": set()})
            d["matches"] += 1
            if r["winner"] == r["side"]:
                d["wins"] += 1
                d["cur"] += 1
                if d["cur"] > d["streak"]:
                    d["streak"], d["streak_at"] = d["cur"], r["resolved_at"]
            else:
                d["cur"] = 0
            for o in conn.execute("SELECT user_id FROM st_match_players WHERE match_id = ? AND side != ?", (r["id"], r["side"])).fetchall():
                d["opp"].add(o["user_id"])
        warned = {r["user_id"] for r in conn.execute("SELECT DISTINCT user_id FROM st_warnings WHERE created_at >= ? AND created_at < ?", (ts(s), ts(e))).fetchall()}
        out = {}
        for cat in PRIZES:
            lst = []
            for u, d in per.items():
                st = stats_of(conn, u)
                miss = None
                if not epic_of(conn, u):
                    miss = "Epic-Konto fehlt"
                elif rank_index(st["rank"]) < rank_index(CRIT_MIN_RANK):
                    miss = f"Rang {CRIT_MIN_RANK} fehlt"
                elif d["matches"] < CRIT_MIN_MATCHES:
                    miss = f"nur {d['matches']} von {CRIT_MIN_MATCHES} Matches"
                elif len(d["opp"]) < CRIT_MIN_OPPONENTS:
                    miss = f"nur {len(d['opp'])} von {CRIT_MIN_OPPONENTS} Gegnern"
                elif u in warned:
                    miss = "Verwarnung"
                lst.append({"userId": u, "name": name_of(conn, u), "rank": st["rank"], "value": d[cat], "matches": d["matches"],
                            "wins": d["wins"], "streakAt": d["streak_at"] or "", "missing": miss, "opponents": len(d["opp"]), "warned": u in warned})
            if cat == "wins":
                lst.sort(key=lambda x: (-x["value"], x["matches"]))
            elif cat == "streak":
                lst.sort(key=lambda x: (-x["value"], x["streakAt"]))
            else:
                lst.sort(key=lambda x: (-x["value"], -x["wins"]))
            out[cat] = [x for x in lst if x["value"] > 0]
        # Preise verteilen: höchste Beträge zuerst, jeder Spieler nur einmal
        slots = sorted([(amt, cat, idx) for cat, ps in PRIZES.items() for idx, amt in enumerate(ps)], key=lambda x: (-x[0], x[2]))
        taken, alloc = set(), {}
        place = {cat: 0 for cat in PRIZES}
        eligible = {cat: [x for x in out[cat] if not x["missing"]] for cat in PRIZES}
        # Platz für Platz je Kategorie: der nächste noch freie, berechtigte Spieler bekommt den Platz-Preis
        pending = {cat: list(eligible[cat]) for cat in PRIZES}
        for amt, cat, idx in slots:
            while pending[cat] and pending[cat][0]["userId"] in taken:
                pending[cat].pop(0)
            if not pending[cat]:
                continue
            # nur zuteilen, wenn dieser Platz in der Reihenfolge der Kategorie dran ist
            if place[cat] != idx:
                continue
            x = pending[cat].pop(0)
            taken.add(x["userId"])
            alloc[x["userId"]] = {"cat": cat, "amount": amt, "place": idx + 1}
            place[cat] += 1
        return out, alloc

    def season_autopay(conn, now):
        """Nach Wochenende (1 Std. Puffer) das Preisgeld der Woche als Tokens gutschreiben – genau einmal."""
        cur = current_week(now)
        for i in range(0 if cur is None else cur + 1):
            _, e = week_bounds(i)
            if now < e + timedelta(hours=1):
                continue
            if conn.execute("SELECT 1 FROM st_season_paid WHERE week = ?", (i,)).fetchone():
                continue
            _, alloc = boards(conn, i)
            total = 0
            for u, a in alloc.items():
                if credit(conn, u, a["amount"], "season_prize", f"w{i + 1}", json.dumps(a)):
                    total += a["amount"]
                    A.create_notification(conn, u, "st_prize", f"🎄 {a['amount']:.2f} € Saison-Preisgeld".replace(".", ","),
                                          f"Woche {i + 1}, Platz {a['place']} – als Tokens auf deinem Scrim-Tokens-Konto.")
            conn.execute("INSERT INTO st_season_paid (week, paid_at, total) VALUES (?, ?, ?)", (i, ts(now), total))

    @app.route("/api/st/season")
    def st_season():
        user_id = uid()
        with with_db() as conn:
            now = now_utc()
            i = current_week(now)
            if i is None:                              # Saison startet noch: Vorschau mit Wochen, Preisen und Bedingungen
                pot = sum(sum(v) for v in PRIZES.values())
                weeks = [{"from": week_day(k).strftime("%Y-%m-%d"), "to": (week_day(k) + timedelta(days=6)).strftime("%Y-%m-%d"),
                          "tag": "Finale" if k == SEASON_WEEKS - 1 else None, "pot": pot} for k in range(SEASON_WEEKS)]
                return jsonify({"weeks": weeks, "current": None, "startsAt": ts(week_bounds(0)[0]), "season": SEASON_NAMES[week_day(0).month - 1],
                                "prizes": PRIZES, "criteria": {"minMatches": CRIT_MIN_MATCHES, "minOpponents": CRIT_MIN_OPPONENTS, "minRank": CRIT_MIN_RANK}})
            out, alloc = boards(conn, i)
            _, end = week_bounds(i)

            def view(lst, cat):
                res, placed = [], 0
                for x in lst[:60]:
                    a = alloc.get(x["userId"])
                    item = {"name": x["name"], "rank": x["rank"], "value": x["value"], "missing": x["missing"], "me": x["userId"] == user_id}
                    if a and a["cat"] == cat:
                        item["prize"], item["place"] = a["amount"], a["place"]
                    elif a:
                        item["prizeElsewhere"] = {"cat": a["cat"], "amount": a["amount"]}
                    res.append(item)
                return res
            me = None
            if user_id:
                mine = {cat: next((k + 1 for k, x in enumerate(out[cat]) if x["userId"] == user_id), None) for cat in PRIZES}
                vals = {cat: next((x["value"] for x in out[cat] if x["userId"] == user_id), 0) for cat in PRIZES}
                miss = next((x["missing"] for cat in PRIZES for x in out[cat] if x["userId"] == user_id), "noch keine Matches diese Woche")
                row = next((x for cat in PRIZES for x in out[cat] if x["userId"] == user_id), None)
                me = {"places": mine, "values": vals, "missing": miss if row else "noch keine Matches diese Woche", "prize": alloc.get(user_id),
                      "matches": row["matches"] if row else 0, "opponents": row["opponents"] if row else 0, "warned": bool(row and row["warned"])}
            first = i - i % SEASON_WEEKS     # erste Woche der laufenden Saison
            pot = sum(sum(v) for v in PRIZES.values())
            weeks = [{"from": week_day(k).strftime("%Y-%m-%d"), "to": (week_day(k) + timedelta(days=6)).strftime("%Y-%m-%d"),
                      "tag": "Finale" if k == first + SEASON_WEEKS - 1 else None, "pot": pot} for k in range(first, first + SEASON_WEEKS)]
            return jsonify({"weeks": weeks, "season": SEASON_NAMES[week_day(first).month - 1], "seasonNo": i // SEASON_WEEKS + 1, "weekNo": i + 1,
                            "current": i - first, "endsAt": ts(end), "boards": {c: view(out[c], c) for c in PRIZES}, "prizes": PRIZES, "me": me,
                            "criteria": {"minMatches": CRIT_MIN_MATCHES, "minOpponents": CRIT_MIN_OPPONENTS, "minRank": CRIT_MIN_RANK}})

    # ---------------------------------------------------------------- Hinweise zum Wegdrücken
    @app.route("/api/st/nudges")
    @A.login_required
    def st_nudges():
        """Passende Hinweise für dich, wichtigste zuerst. Wegdrücken merkt sich der Browser (je Hinweis eine Pause)."""
        user_id = uid()
        with with_db() as conn:
            out = []
            st = stats_of(conn, user_id)
            bal, _ = wallet(conn, user_id)
            now_b = datetime.now(BERLIN)
            day, monday = period_keys(now_b)
            # Team-Einladung
            for t in conn.execute("""SELECT t.id, t.name, t.mode, t.owner_id FROM st_team_members m JOIN st_teams t ON t.id = m.team_id
                                     WHERE m.user_id = ? AND m.status = 'invited'""", (user_id,)).fetchall():
                out.append({"key": f"invite:{t['id']}", "kind": "invite", "icon": "users", "prio": 95,
                            "title": f"{name_of(conn, t['owner_id'])} lädt dich ein", "text": f"Ins {t['mode']}-Team „{t['name']}“ – zusammen sucht ihr Matches.",
                            "cta": "Zum Team", "go": "st-teams"})
            # Aufgaben: fast geschafft
            tp = task_progress(conn, user_id)
            names = {"play": "Matches spielen", "win": "Matches gewinnen", "team": "2v2 oder 3v3 spielen", "upset": "Gegen höheren Rang gewinnen", "days": "An 5 Tagen spielen"}
            # Bewusst KEIN Hinweis, wenn eine Belohnung abholbereit ist (Rafael, 2026-12-28): wer nicht abholt, spielt weiter,
            # und für die nächste Stufe wird erst nach dem Abholen wieder gezählt.
            for t in tp["tasks"]:
                left = t["need"] - t["progress"]
                if not t["claimed"] and 0 < left <= (2 if t["kind"] in ("win", "play") else 1) and t["kind"] != "days":
                    unit = {"win": ("Sieg", "Siege"), "play": ("Match", "Matches"), "team": ("Team-Match", "Team-Matches"), "upset": ("Sieg gegen einen höheren Rang", "Siege gegen höhere Ränge")}[t["kind"]]
                    out.append({"key": f"near:{t['id']}:{t['step']}:{day if t['period'] == 'day' else monday}", "kind": "task", "icon": "target", "prio": 70,
                                "title": f"Noch {left} {unit[0] if left == 1 else unit[1]}", "text": f"Dann bekommst du +{t['reward']:.2f} Tokens („{names[t['kind']]}“, Stufe {t['step'] + 1}).".replace(".", ",", 1),
                                "cta": "Match finden", "go": "st-play"})
                    break
            # Rang: knapp dran
            idx = rank_index(st["rank"])
            if idx + 1 < len(RANKS):
                nxt, need_w = RANKS[idx + 1]
                left = need_w - st["rankWins"]
                gap = need_w - RANKS[idx][1]
                if 0 < left <= max(3, round(gap * 0.12)):
                    out.append({"key": f"rank:{nxt}", "kind": "rank", "icon": "trophy", "prio": 80, "rank": nxt,
                                "title": f"Fast {nxt}!", "text": f"Noch {left} {'Sieg' if left == 1 else 'Siege'} bis zum nächsten Rang – dafür gibt's +{RANK_REWARDS.get(nxt, 0):.2f} Tokens.".replace(".", ",", 1).replace("Rang – dafür", "Rang – dafür"), "cta": "Match finden", "go": "st-play"})
            # Saison: Bedingungen fast erfüllt / Woche endet bald
            i = current_week(now_utc())
            if i is not None:
                rows, alloc = boards(conn, i)
                me = next((x for cat in PRIZES for x in rows[cat] if x["userId"] == user_id), None)
                _, end = week_bounds(i)
                hours = (end - now_utc()).total_seconds() / 3600
                if me and me["matches"] < CRIT_MIN_MATCHES and CRIT_MIN_MATCHES - me["matches"] <= 10:
                    left = CRIT_MIN_MATCHES - me["matches"]
                    out.append({"key": f"season_matches:{i}:{left // 3}", "kind": "season", "icon": "flame", "prio": 75,
                                "title": f"Noch {left} Matches bis zum Preisgeld", "text": f"Mit {CRIT_MIN_MATCHES} Matches diese Woche spielst du um die 50 € der Woche mit.",
                                "cta": "Winter-Saison", "go": "st-season"})
                a = alloc.get(user_id)
                if a and hours <= 24:
                    out.append({"key": f"season_end:{i}", "kind": "season", "icon": "trophy", "prio": 85,
                                "title": f"Woche endet in {max(1, int(hours))} Std.", "text": f"Du stehst gerade auf Platz {a['place']} – {a['amount']:.2f} € sind drin. Bleib dran!".replace(".", ",", 1),
                                "cta": "Rangliste", "go": "st-season"})
            # Spiel-Serie halten (abends, wenn heute noch nicht gespielt)
            if tp["streak"] == 0 and now_b.hour >= 17:
                yday = (now_b - timedelta(days=1)).strftime("%Y-%m-%d")
                if yday in set(tp["playedDays"]):
                    out.append({"key": f"streak:{day}", "kind": "streak", "icon": "flame", "prio": 65,
                                "title": "Halte deine Spiel-Serie", "text": "Spiel heute noch ein Match – sonst beginnt deine Serie morgen wieder bei 0.",
                                "cta": "Match finden", "go": "st-play"})
            # Auszahlen möglich
            if bal >= PAYOUT_MIN:
                out.append({"key": f"payout:{int(bal // 5)}", "kind": "payout", "icon": "bank", "prio": 60,
                            "title": f"{bal:.2f} Tokens – du kannst auszahlen".replace(".", ",", 1), "text": "Aufs Konto, als Guthabenkarte oder in ScrimPass-Tokens.",
                            "cta": "Token-Konto", "go": "st-wallet"})
            # Twitch noch nicht verknüpft
            if stb.TWITCH_MIN_VIEWERS and A.os.environ.get("TWITCH_CLIENT_ID") and \
                    not conn.execute("SELECT 1 FROM twitch_connections WHERE user_id = ?", (user_id,)).fetchone() and st["wins"] + st["losses"] >= 3:
                out.append({"key": "twitch", "kind": "twitch", "icon": "twitch", "prio": 30,
                            "title": "Streamst du?", "text": "Verknüpf Twitch: ab 5 Zuschauern gibt's 0,30 statt 0,20 Tokens pro Sieg.",
                            "cta": "Verknüpfen", "go": "st-play"})
            # Noch nie gespielt
            if st["wins"] + st["losses"] == 0:
                out.append({"key": "first_match", "kind": "start", "icon": "swords", "prio": 50,
                            "title": "Dein erstes Match", "text": "Kostenlos, ohne Einsatz – 0,50 Tokens für jeden Sieg in deinen ersten 2 Matches.",
                            "cta": "Match finden", "go": "st-play"})
            out.sort(key=lambda x: -x["prio"])
            return jsonify({"nudges": out})

    # ---------------------------------------------------------------- Teams
    @app.route("/api/st/teams")
    @A.login_required
    def st_teams():
        user_id = uid()
        with with_db() as conn:
            rows = conn.execute("""SELECT t.*, tm.status my_status FROM st_team_members tm JOIN st_teams t ON t.id = tm.team_id
                                   WHERE tm.user_id = ? ORDER BY t.created_at""", (user_id,)).fetchall()
            out = []
            for t in rows:
                mem = conn.execute("SELECT tm.user_id, tm.status, u.username FROM st_team_members tm LEFT JOIN users u ON u.id = tm.user_id WHERE team_id = ?",
                                   (t["id"],)).fetchall()
                ids = [m["user_id"] for m in mem if m["status"] == "member"]
                wins = losses = 0
                if ids:
                    w = conn.execute("SELECT COUNT(*) c FROM st_matches WHERE status = 'done' AND ((a_team_id = ? AND winner = 'a') OR (b_team_id = ? AND winner = 'b'))", (t["id"], t["id"])).fetchone()["c"]
                    n = conn.execute("SELECT COUNT(*) c FROM st_matches WHERE status = 'done' AND (a_team_id = ? OR b_team_id = ?)", (t["id"], t["id"])).fetchone()["c"]
                    wins, losses = w, n - w
                out.append({"id": t["id"], "mode": t["mode"], "name": t["name"], "owner": t["owner_id"] == user_id, "myStatus": t["my_status"],
                            "invitedBy": name_of(conn, t["owner_id"]),
                            "members": [{"name": m["username"], "status": m["status"], "online": time.time() - stb._seen.get(m["user_id"], 0) < 180,
                                         "epic": epic_of(conn, m["user_id"]), "me": m["user_id"] == user_id} for m in mem],
                            "wins": wins, "losses": losses, "complete": len(ids) == MODES[t["mode"]]})
            return jsonify({"teams": out})

    @app.route("/api/st/teams", methods=["POST"])
    @A.login_required
    def st_team_create():
        user_id = uid()
        data = request.get_json(silent=True) or {}
        mode, name = data.get("mode"), " ".join(str(data.get("name") or "").split())[:32]
        if mode not in ("2v2", "3v3"):
            return err("Teams gibt es für 2v2 und 3v3.")
        if len(name) < 2:
            return err("Bitte gib deinem Team einen Namen.")
        with with_db() as conn:
            if conn.execute("SELECT COUNT(*) c FROM st_teams WHERE owner_id = ?", (user_id,)).fetchone()["c"] >= 10:
                return err("Du hast schon 10 Teams.")
            cur = conn.execute("INSERT INTO st_teams (mode, name, owner_id) VALUES (?, ?, ?)", (mode, name, user_id))
            conn.execute("INSERT INTO st_team_members (team_id, user_id, status) VALUES (?, ?, 'member')", (cur.lastrowid, user_id))
            for n in (data.get("invite") or [])[:MODES[mode] - 1]:
                invite(conn, cur.lastrowid, user_id, n)
            conn.commit()
            return jsonify({"ok": True, "id": cur.lastrowid})

    def invite(conn, team_id, by, username):
        u = conn.execute("SELECT id FROM users WHERE username = ? COLLATE NOCASE", (str(username).strip(),)).fetchone()
        if not u:
            return f"„{username}“ gibt es bei ScrimPass nicht."
        t = conn.execute("SELECT * FROM st_teams WHERE id = ?", (team_id,)).fetchone()
        n = conn.execute("SELECT COUNT(*) c FROM st_team_members WHERE team_id = ?", (team_id,)).fetchone()["c"]
        if n >= MODES[t["mode"]]:
            return "Das Team ist schon voll."
        conn.execute("INSERT OR IGNORE INTO st_team_members (team_id, user_id, status, invited_by) VALUES (?, ?, 'invited', ?)", (team_id, u["id"], by))
        A.create_notification(conn, u["id"], "st_team_invite", f"{name_of(conn, by)} lädt dich ins {t['mode']}-Team „{t['name']}“ ein",
                              "Annehmen unter Scrim Tokens → Teams.")
        return None

    @app.route("/api/st/teams/<int:tid>/<action>", methods=["POST"])
    @A.login_required
    def st_team_action(tid, action):
        user_id = uid()
        data = request.get_json(silent=True) or {}
        with with_db() as conn:
            t = conn.execute("SELECT * FROM st_teams WHERE id = ?", (tid,)).fetchone()
            mem = conn.execute("SELECT * FROM st_team_members WHERE team_id = ? AND user_id = ?", (tid, user_id)).fetchone()
            if not t or not mem:
                return err("Team nicht gefunden.", 404)
            if action == "invite":
                if mem["status"] != "member":
                    return err("Nur Mitglieder können einladen.")
                e = invite(conn, tid, user_id, data.get("username") or "")
                if e:
                    return err(e)
            elif action == "accept":
                conn.execute("UPDATE st_team_members SET status = 'member' WHERE team_id = ? AND user_id = ?", (tid, user_id))
            elif action in ("decline", "leave"):
                conn.execute("DELETE FROM st_team_members WHERE team_id = ? AND user_id = ?", (tid, user_id))
                conn.execute("DELETE FROM st_queue WHERE team_id = ?", (tid,))
                if t["owner_id"] == user_id or not conn.execute("SELECT 1 FROM st_team_members WHERE team_id = ? AND status = 'member'", (tid,)).fetchone():
                    conn.execute("DELETE FROM st_team_members WHERE team_id = ?", (tid,))
                    conn.execute("DELETE FROM st_teams WHERE id = ?", (tid,))
            else:
                return err("Unbekannte Aktion.", 404)
            conn.commit()
            return jsonify({"ok": True})

    # ---------------------------------------------------------------- Admin
    @app.route("/api/st/admin/overview")
    @A.admin_required
    def st_admin_overview():
        with with_db() as conn:
            now = now_utc()
            day = ts(now - timedelta(hours=24))
            q = lambda sql, *a: conn.execute(sql, a).fetchone()[0] or 0
            by_reason = {r["reason"]: {"count": r["c"], "sum": round2(r["s"])} for r in conn.execute(
                "SELECT reason, COUNT(*) c, SUM(amount) s FROM st_ledger GROUP BY reason").fetchall()}
            out = {
                "online": sum(1 for t in stb._seen.values() if time.time() - t < 180),
                "players24h": q("SELECT COUNT(DISTINCT p.user_id) FROM st_match_players p JOIN st_matches m ON m.id = p.match_id WHERE m.created_at >= ?", day),
                "matches24h": q("SELECT COUNT(*) FROM st_matches WHERE status = 'done' AND resolved_at >= ?", day),
                "live": q("SELECT COUNT(*) FROM st_matches WHERE status IN ('live','support')"),
                "queue": q("SELECT COUNT(*) FROM st_queue"),
                "openTickets": q("SELECT COUNT(*) FROM st_tickets WHERE status = 'open'"),
                "openPayouts": q("SELECT COUNT(*) FROM st_payouts WHERE status = 'pending'"),
                "openPayoutCents": q("SELECT SUM(amount_cents) FROM st_payouts WHERE status = 'pending'"),
                "byReason": by_reason,
                "balances": round2(q("SELECT SUM(balance) FROM st_wallets")),
                "paidOutCents": q("SELECT SUM(amount_cents) FROM st_payouts WHERE status = 'paid' AND kind != 'convert'"),
                "convertedTokens": q("SELECT SUM(tokens) FROM st_payouts WHERE kind = 'convert'"),
                "convertedSp": q("SELECT SUM(sp_tokens) FROM st_payouts WHERE kind = 'convert'"),
                "feesCents": q("SELECT SUM(fee_cents) FROM st_payouts WHERE status != 'rejected'"),
                "seasonPaid": [{"week": r["week"] + 1, "total": r["total"], "at": r["paid_at"]} for r in conn.execute("SELECT * FROM st_season_paid ORDER BY week").fetchall()],
            }
            return jsonify(out)

    # ---- Kontostände: wer hat wie viele Scrim Tokens (wie die Bilanz im ScrimPass-Admin)
    HOLDER_BUCKETS = [(0, 0.5), (0.5, 1), (1, 2), (2, 3), (3, 5), (5, 7.5), (7.5, 10), (10, 15), (15, 20), (20, 50), (50, None)]

    def bucket_label(lo, hi):
        f = lambda v: (str(int(v)) if v == int(v) else f"{v:.2f}".rstrip("0").replace(".", ","))
        return f"> {f(lo)}" if hi is None else f"{f(lo)}–{f(hi)}"

    @app.route("/api/st/admin/holders")
    @A.admin_required
    def st_admin_holders():
        """Verteilung der Kontostände (nur Konten mit Guthaben) + Summen; ?b=<index> listet die Spieler eines Balkens."""
        with with_db() as conn:
            rows = conn.execute("SELECT w.user_id, w.balance, w.earned, u.username FROM st_wallets w LEFT JOIN users u ON u.id = w.user_id "
                                "WHERE w.balance > 0.004 AND w.user_id NOT LIKE 'st_demo_%' ORDER BY w.balance DESC").fetchall()
            buckets = []
            for i, (lo, hi) in enumerate(HOLDER_BUCKETS):
                inb = [r for r in rows if r["balance"] > lo - 1e-9 and (hi is None or r["balance"] < hi)] if i else [r for r in rows if r["balance"] < hi]
                buckets.append({"i": i, "label": bucket_label(lo, hi), "count": len(inb), "sum": round2(sum(r["balance"] for r in inb))})
            out = {"buckets": buckets, "holders": len(rows), "total": round2(sum(r["balance"] for r in rows)),
                   "payable": sum(1 for r in rows if r["balance"] >= PAYOUT_MIN),
                   "payableSum": round2(sum(r["balance"] for r in rows if r["balance"] >= PAYOUT_MIN))}
            b = request.args.get("b")
            if b is not None and str(b).isdigit() and int(b) < len(HOLDER_BUCKETS):
                lo, hi = HOLDER_BUCKETS[int(b)]
                sel = [r for r in rows if (r["balance"] >= lo if int(b) else True) and (hi is None or r["balance"] < hi)][:200]
                people = []
                for r in sel:
                    src = {}
                    for l in conn.execute("SELECT reason, SUM(amount) s, COUNT(*) c FROM st_ledger WHERE user_id = ? GROUP BY reason ORDER BY s DESC",
                                          (r["user_id"],)).fetchall():
                        src[l["reason"]] = {"sum": round2(l["s"] or 0), "count": l["c"]}
                    people.append({"userId": r["user_id"], "name": r["username"] or r["user_id"], "balance": round2(r["balance"]),
                                   "earned": round2(r["earned"] or 0), "sources": src,
                                   "matches": conn.execute("SELECT COUNT(*) c FROM st_match_players p JOIN st_matches m ON m.id = p.match_id "
                                                           "WHERE p.user_id = ? AND m.status = 'done'", (r["user_id"],)).fetchone()["c"]})
                out["people"] = people
                out["bucket"] = bucket_label(lo, hi)
            return jsonify(out)

    @app.route("/api/st/admin/tickets")
    @A.admin_required
    def st_admin_tickets():
        with with_db() as conn:
            rows = conn.execute("SELECT * FROM st_tickets ORDER BY status = 'open' DESC, id DESC LIMIT 100").fetchall()
            out = []
            for t in rows:
                m = conn.execute("SELECT * FROM st_matches WHERE id = ?", (t["match_id"],)).fetchone()
                v = match_view(conn, m)
                reps = conn.execute("SELECT r.id, r.filename, r.size, u.username FROM st_replays r LEFT JOIN users u ON u.id = r.user_id WHERE ticket_id = ?", (t["id"],)).fetchall()
                out.append({"id": t["id"], "matchId": t["match_id"], "mode": m["mode"], "reason": REASONS.get(t["reason"], t["reason"]), "status": t["status"],
                            "decision": t["decision"], "at": t["created_at"], "decidedAt": t["decided_at"],
                            "a": [p["sp"] for p in v["a"]], "b": [p["sp"] for p in v["b"]], "aVote": m["a_vote"], "bVote": m["b_vote"],
                            "chat": v["chat"], "replays": [{"id": r["id"], "name": r["filename"], "size": r["size"], "by": r["username"]} for r in reps]})
            return jsonify({"tickets": out})

    @app.route("/api/st/admin/tickets/<int:tid>/decide", methods=["POST"])
    @A.admin_required
    def st_admin_decide(tid):
        data = request.get_json(silent=True) or {}
        winner = data.get("winner")
        if winner not in ("a", "b", "void"):
            return err("Bitte Sieger wählen.")
        with with_db() as conn:
            t = conn.execute("SELECT * FROM st_tickets WHERE id = ?", (tid,)).fetchone()
            if not t or t["status"] != "open":
                return err("Dieser Fall ist schon entschieden.")
            m = conn.execute("SELECT * FROM st_matches WHERE id = ?", (t["match_id"],)).fetchone()
            note = " ".join(str(data.get("note") or "").split())[:300] or None
            if note:
                sys_msg(conn, m["id"], note, kind="support")
            resolve(conn, m, None if winner == "void" else winner, "support", now_utc())
            conn.execute("UPDATE st_tickets SET status = 'decided', decision = ?, decided_by = ?, note = ?, decided_at = CURRENT_TIMESTAMP WHERE id = ?",
                         (winner, uid(), note, tid))
            warn = list(data.get("warn") or [])
            if data.get("warnSide") in ("a", "b"):
                warn += [p["user_id"] for p in players(conn, m["id"]) if p["side"] == data["warnSide"]]
            for u in warn:
                if conn.execute("SELECT 1 FROM st_match_players WHERE match_id = ? AND user_id = ?", (m["id"], u)).fetchone():
                    conn.execute("INSERT INTO st_warnings (user_id, match_id, reason, created_by) VALUES (?, ?, ?, ?)", (u, m["id"], t["reason"], uid()))
                    A.create_notification(conn, u, "st_warning", "Scrim Tokens: Verwarnung",
                                          "Der Support hat dich nach einem Streitfall verwarnt. Mit einer Verwarnung bist du diese Woche nicht im Saison-Preisgeld.")
            for p in players(conn, m["id"]):
                A.create_notification(conn, p["user_id"], "st_ticket", "Scrim Tokens: Support hat entschieden",
                                      "Match annulliert – keine Tokens." if winner == "void" else f"Sieg für {side_names(players(conn, m['id']), winner)}.")
            conn.commit()
            return jsonify({"ok": True})

    @app.route("/api/st/admin/replay/<int:rid>")
    @A.admin_required
    def st_admin_replay(rid):
        conn = A.get_db()
        r = conn.execute("SELECT * FROM st_replays WHERE id = ?", (rid,)).fetchone()
        conn.close()
        if not r:
            return err("Nicht gefunden.", 404)
        return send_file(r["path"], as_attachment=True, download_name=r["filename"])

    @app.route("/api/st/admin/payouts")
    @A.admin_required
    def st_admin_payouts():
        with with_db() as conn:
            rows = conn.execute("""SELECT p.*, u.username FROM st_payouts p LEFT JOIN users u ON u.id = p.user_id
                                   ORDER BY p.status = 'pending' DESC, p.id DESC LIMIT 200""").fetchall()
            return jsonify({"payouts": [{"id": p["id"], "user": p["username"], "userId": p["user_id"], "kind": p["kind"], "tokens": p["tokens"],
                                         "amountCents": p["amount_cents"], "feeCents": p["fee_cents"], "spTokens": p["sp_tokens"],
                                         "giftBrand": p["gift_brand"], "giftLabel": A.GIFT_CARDS.get(p["gift_brand"] or "", {}).get("label"),
                                         "giftRegion": p["gift_region"], "status": p["status"], "at": p["created_at"], "decidedAt": p["decided_at"],
                                         "note": p["note"]} for p in rows]})

    @app.route("/api/st/admin/payouts/<int:pid>/bank")
    @A.admin_required
    def st_admin_payout_bank(pid):
        with with_db() as conn:
            p = conn.execute("SELECT * FROM st_payouts WHERE id = ? AND kind = 'bank'", (pid,)).fetchone()
            b = conn.execute("SELECT * FROM payout_bank_details WHERE user_id = ?", (p["user_id"],)).fetchone() if p else None
            if not b:
                return err("Keine Bankdaten.", 404)
            A.app.logger.info("Scrim Tokens: Admin %s hat Bankdaten zu Auszahlung %s angesehen", uid(), pid)
            return jsonify({"name": f"{b['first_name']} {b['last_name']}", "iban": A.decrypt_secret(b["iban_encrypted"]), "bic": A.decrypt_secret(b["bic_encrypted"]),
                            "address": ", ".join(x for x in (b["address_line1"], b["address_line2"], f"{b['postal_code']} {b['city']}", b["country"]) if x),
                            "amountEur": p["amount_cents"] / 100, "reference": f"Scrim Tokens {pid}"})

    @app.route("/api/st/admin/payouts/<int:pid>", methods=["POST"])
    @A.admin_required
    def st_admin_payout_decide(pid):
        data = request.get_json(silent=True) or {}
        status = data.get("status")
        if status not in ("paid", "rejected"):
            return err("Unbekannter Status.")
        with with_db() as conn:
            p = conn.execute("SELECT * FROM st_payouts WHERE id = ?", (pid,)).fetchone()
            if not p or p["status"] != "pending":
                return err("Diese Auszahlung ist schon erledigt.")
            code = (data.get("giftCode") or "").strip()
            if status == "paid" and p["kind"] == "giftcard" and not code:
                return err("Bitte den Gutscheincode eintragen.")
            conn.execute("UPDATE st_payouts SET status = ?, note = ?, decided_by = ?, decided_at = CURRENT_TIMESTAMP, gift_code_encrypted = ? WHERE id = ?",
                         (status, (data.get("note") or "")[:300] or None, uid(), A.encrypt_secret(code) if code else None, pid))
            if status == "rejected":
                credit(conn, p["user_id"], p["tokens"], "payout_refund", str(pid))
                A.create_notification(conn, p["user_id"], "st_payout", "Scrim Tokens: Auszahlung abgelehnt",
                                      "Die Tokens sind wieder auf deinem Scrim-Tokens-Konto." + (f" Grund: {data.get('note')}" if data.get("note") else ""))
            else:
                A.create_notification(conn, p["user_id"], "st_payout", "Scrim Tokens: Auszahlung ist raus 💶",
                                      f"{p['amount_cents'] / 100:.2f} €".replace(".", ",") + (" – den Code findest du unter Token-Konto." if code else " sind unterwegs auf dein Konto."))
            conn.commit()
            return jsonify({"ok": True})

    @app.route("/api/st/admin/grant", methods=["POST"])
    @A.admin_required
    def st_admin_grant():
        data = request.get_json(silent=True) or {}
        amount = data.get("tokens")
        if not isinstance(amount, (int, float)) or not 0 < amount <= 20:
            return err("1 bis 20 Tokens.")
        with with_db() as conn:
            u = conn.execute("SELECT id FROM users WHERE username = ? COLLATE NOCASE", (str(data.get("username") or "").strip(),)).fetchone()
            if not u:
                return err("Spieler nicht gefunden.", 404)
            credit(conn, u["id"], amount, "admin", None, (data.get("note") or "")[:200])
            A.create_notification(conn, u["id"], "st_grant", f"+{amount:.2f} Tokens bei Scrim Tokens".replace(".", ","), data.get("note") or None)
            conn.commit()
            return jsonify({"ok": True})

    def revoke_stream_bonus(conn, reward):
        """Admin zieht einen Stream-Bonus zurück: die Bonus-Tokens gehen wieder vom Scrim-Tokens-Konto ab (genau einmal)."""
        if reward["status"] == "revoked":
            return
        credit(conn, reward["user_id"], -reward["bonus_tokens"], "stream_bonus_revoked", f"r{reward['id']}")
        A.create_notification(conn, reward["user_id"], "st_stream", "Scrim Tokens: Stream-Bonus zurückgezogen",
                              f"Der Bonus für Match #{reward['match_ref']} wurde nach Prüfung des Streams wieder abgezogen.")
    A.st_revoke_stream_bonus = revoke_stream_bonus

    # für Tests
    A.st_tick = lambda: _tick_now()

    def _tick_now():
        with with_db():
            pass
    A.st_credit = credit
    A.st_wallet = wallet
    A.st_stats = stats_of
    A.st_boards = boards
