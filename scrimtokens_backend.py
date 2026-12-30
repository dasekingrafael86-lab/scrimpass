"""Scrim Tokens – Backend der lokalen Vorschau (NICHT auf scrimpass.com, solange Rafael es nicht freigibt).

app.py lädt dieses Modul nur, wenn die Datei da ist (try/except ImportError) – auf dem Server fehlt sie,
dann passiert dort nichts. Enthält:

* Auslieferung der Scrim-Tokens-Dateien (JS, CSS, Logo, englisches Wörterbuch)
* Twitch-Verknüpfung per OAuth (TWITCH_CLIENT_ID / TWITCH_CLIENT_SECRET in .env) und Live-Prüfung
  über die Twitch-API (Helix /streams): live? Zuschauer? spielt er Fortnite?
* Stream-Bonus: Ab 5 Zuschauern gibt es ×1,5 pro Sieg (0,30 statt 0,20 Tokens). Jede Bonus-Gutschrift
  wird mit Zuschauerzahl, Spiel und Prüfzeitpunkt protokolliert, damit der Admin sie nachprüfen kann.
* Admin-Bereich /admin/scrimtokens (nur Admins) mit Übersicht, Twitch-Konten und Stream-Boni.
"""
import secrets
import time
import urllib.parse

import requests
from flask import jsonify, redirect, request, send_from_directory, session

TWITCH_MIN_VIEWERS = 5          # ab so vielen Zuschauern gibt's den Stream-Bonus
TWITCH_BONUS_FACTOR = 1.5       # 0,20 -> 0,30 Tokens pro Sieg
TWITCH_GAME = "Fortnite"        # Bonus nur, wenn der Stream auch Fortnite zeigt
TWITCH_CACHE_SECONDS = 60       # Live-Status so lange zwischenspeichern (Twitch-API schonen)

_app_token = {"value": None, "exp": 0}
_live_cache = {}
_seen = {}   # user_id -> letzte Anfrage (für „online“)


def init(app, A):
    """A = das app-Modul (get_db, login_required, admin_required, ADMIN_USER_IDS, outside_lock …)."""
    env = A.os.environ
    cid = lambda: env.get("TWITCH_CLIENT_ID", "")
    csec = lambda: env.get("TWITCH_CLIENT_SECRET", "")
    configured = lambda: bool(cid() and csec())

    # ---------- Tabellen ----------
    conn = A.get_db()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS twitch_connections (
            user_id TEXT PRIMARY KEY,
            twitch_id TEXT NOT NULL UNIQUE,
            login TEXT NOT NULL,
            display_name TEXT NOT NULL,
            connected_at TEXT DEFAULT CURRENT_TIMESTAMP,
            last_check_at TEXT,
            is_live INTEGER DEFAULT 0,
            viewers INTEGER DEFAULT 0,
            game TEXT,
            stream_started_at TEXT
        );
        CREATE TABLE IF NOT EXISTS st_stream_rewards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            match_ref TEXT,
            twitch_login TEXT NOT NULL,
            viewers INTEGER NOT NULL,
            game TEXT,
            stream_started_at TEXT,
            base_tokens REAL NOT NULL,
            bonus_tokens REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'auto',
            checked_by TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    conn.commit()
    conn.close()

    # ---------- Dateien ----------
    static = A.STATIC_DIR

    @app.route("/scrimtokens.js")
    def scrimtokens_js():
        return send_from_directory(static, "scrimtokens.js")

    @app.route("/scrimtokens.css")
    def scrimtokens_css():
        return send_from_directory(static, "scrimtokens.css")

    @app.route("/scrimtokens-en.js")
    def scrimtokens_en_js():
        return send_from_directory(static, "scrimtokens-en.js")

    @app.route("/media/logo-st.svg")
    def logo_st_svg():
        return send_from_directory(static / "media", "logo-st.svg", mimetype="image/svg+xml")

    # ---------- Twitch: OAuth ----------
    def redirect_uri():
        # Hinter Render kommt die Anfrage intern als http an – nach außen ist die Seite immer https (außer lokal)
        if env.get("TWITCH_REDIRECT_URI"):
            return env["TWITCH_REDIRECT_URI"]
        host = request.host.split(":")[0]
        scheme = "http" if host in ("localhost", "127.0.0.1") or host.startswith("192.168.") else "https"
        return f"{scheme}://{request.host}/auth/twitch/callback"

    @app.route("/auth/twitch/login")
    @A.login_required
    def twitch_login():
        if not configured():
            return redirect("/?st_twitch=not_configured")
        state = A.oauth_new_state()
        params = {"client_id": cid(), "redirect_uri": redirect_uri(), "response_type": "code",
                  "scope": "", "state": state, "force_verify": "true"}
        return redirect("https://id.twitch.tv/oauth2/authorize?" + urllib.parse.urlencode(params))

    @app.route("/auth/twitch/callback")
    def twitch_callback():
        user_id = session.get("user_id")
        if not user_id:
            return redirect("/login")
        if request.args.get("error"):
            return redirect("/?st_twitch=cancelled")
        code, state = request.args.get("code"), request.args.get("state")
        if not code or not A.oauth_state_ok(state):
            return redirect("/?st_twitch=error")
        tok = A.outside_lock(requests.post, "https://id.twitch.tv/oauth2/token", data={
            "client_id": cid(), "client_secret": csec(), "code": code,
            "grant_type": "authorization_code", "redirect_uri": redirect_uri()}, timeout=10)
        if tok.status_code != 200:
            return redirect("/?st_twitch=error")
        access = tok.json().get("access_token")
        me = A.outside_lock(requests.get, "https://api.twitch.tv/helix/users",
                            headers={"Client-Id": cid(), "Authorization": f"Bearer {access}"}, timeout=10)
        data = (me.json().get("data") or [None])[0] if me.status_code == 200 else None
        if not data:
            return redirect("/?st_twitch=error")
        result = save_connection(user_id, data["id"], data["login"], data.get("display_name") or data["login"])
        return redirect("/?st_twitch=" + result)

    def save_connection(user_id, twitch_id, login, display):
        """'ok' oder 'taken' (dieser Twitch-Kanal hängt schon an einem anderen ScrimPass-Konto)."""
        with A._write_lock:
            conn = A.get_db()
            try:
                other = conn.execute("SELECT user_id FROM twitch_connections WHERE twitch_id = ?", (twitch_id,)).fetchone()
                if other and other["user_id"] != user_id:
                    return "taken"
                conn.execute(
                    """INSERT INTO twitch_connections (user_id, twitch_id, login, display_name) VALUES (?, ?, ?, ?)
                       ON CONFLICT(user_id) DO UPDATE SET twitch_id = excluded.twitch_id, login = excluded.login,
                       display_name = excluded.display_name, connected_at = CURRENT_TIMESTAMP,
                       is_live = 0, viewers = 0, game = NULL, last_check_at = NULL""",
                    (user_id, twitch_id, login, display))
                conn.commit()
                return "ok"
            finally:
                conn.close()

    @app.route("/api/twitch")
    @A.login_required
    def api_twitch():
        conn = A.get_db()
        row = conn.execute("SELECT * FROM twitch_connections WHERE user_id = ?", (session["user_id"],)).fetchone()
        conn.close()
        out = {"configured": configured(), "connected": bool(row), "minViewers": TWITCH_MIN_VIEWERS, "factor": TWITCH_BONUS_FACTOR}
        if row:
            live = live_status(row["login"]) if configured() else None
            out.update({"login": row["login"], "displayName": row["display_name"], "url": f"https://www.twitch.tv/{row['login']}",
                        "live": bool(live and live["live"]), "viewers": live["viewers"] if live else 0,
                        "game": live["game"] if live else None, "bonusActive": bool(live and bonus_ok(live))})
        return jsonify(out)

    @app.route("/api/twitch/disconnect", methods=["POST"])
    @A.login_required
    def api_twitch_disconnect():
        with A._write_lock:
            conn = A.get_db()
            conn.execute("DELETE FROM twitch_connections WHERE user_id = ?", (session["user_id"],))
            conn.commit()
            conn.close()
        return jsonify({"ok": True})

    # ---------- Twitch: Live-Prüfung ----------
    def app_token():
        if _app_token["value"] and _app_token["exp"] > time.time() + 60:
            return _app_token["value"]
        r = A.outside_lock(requests.post, "https://id.twitch.tv/oauth2/token", data={
            "client_id": cid(), "client_secret": csec(), "grant_type": "client_credentials"}, timeout=10)
        if r.status_code != 200:
            return None
        j = r.json()
        _app_token.update(value=j.get("access_token"), exp=time.time() + int(j.get("expires_in", 3600)))
        return _app_token["value"]

    def live_status(login, fresh=False):
        """{'live', 'viewers', 'game', 'startedAt'} für einen Twitch-Login – max. 1 Anfrage pro Minute und Kanal."""
        login = (login or "").lower()
        hit = _live_cache.get(login)
        if hit and not fresh and hit["at"] > time.time() - TWITCH_CACHE_SECONDS:
            return hit
        tok = app_token()
        if not tok:
            return None
        r = A.outside_lock(requests.get, "https://api.twitch.tv/helix/streams", params={"user_login": login},
                           headers={"Client-Id": cid(), "Authorization": f"Bearer {tok}"}, timeout=10)
        if r.status_code != 200:
            return None
        s = (r.json().get("data") or [None])[0]
        res = {"live": bool(s), "viewers": int(s["viewer_count"]) if s else 0, "game": s.get("game_name") if s else None,
               "startedAt": s.get("started_at") if s else None, "at": time.time()}
        _live_cache[login] = res
        conn = A.get_db()
        conn.execute("UPDATE twitch_connections SET last_check_at = CURRENT_TIMESTAMP, is_live = ?, viewers = ?, game = ?, stream_started_at = ? WHERE lower(login) = ?",
                     (int(res["live"]), res["viewers"], res["game"], res["startedAt"], login))
        conn.commit()
        conn.close()
        return res

    def bonus_ok(live):
        return bool(live and live["live"] and live["viewers"] >= TWITCH_MIN_VIEWERS and (live["game"] or "").lower() == TWITCH_GAME.lower())

    def stream_bonus(user_id, base_tokens, match_ref=None):
        """Beim Gutschreiben eines Siegs aufrufen: prüft den Stream frisch bei Twitch und protokolliert den Bonus.
        Gibt die Bonus-Tokens zurück (0, wenn nicht live / zu wenige Zuschauer / kein Fortnite)."""
        if not configured():
            return 0.0
        conn = A.get_db()
        row = conn.execute("SELECT login FROM twitch_connections WHERE user_id = ?", (user_id,)).fetchone()
        conn.close()
        if not row:
            return 0.0
        live = live_status(row["login"], fresh=True)
        if not bonus_ok(live):
            return 0.0
        bonus = round(base_tokens * (TWITCH_BONUS_FACTOR - 1), 2)
        with A._write_lock:
            conn = A.get_db()
            conn.execute("""INSERT INTO st_stream_rewards (user_id, match_ref, twitch_login, viewers, game, stream_started_at, base_tokens, bonus_tokens)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                         (user_id, match_ref, row["login"], live["viewers"], live["game"], live["startedAt"], base_tokens, bonus))
            conn.commit()
            conn.close()
        return bonus

    def stream_bonus_conn(conn, user_id, base_tokens, match_ref=None):
        """Wie stream_bonus, aber auf der Verbindung des Match-Servers (der hält schon die Schreibsperre)."""
        if not configured():
            return 0.0
        row = conn.execute("SELECT login FROM twitch_connections WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            return 0.0
        live = live_status_conn(conn, row["login"])
        if not bonus_ok(live):
            return 0.0
        bonus = round(base_tokens * (TWITCH_BONUS_FACTOR - 1), 2)
        conn.execute("""INSERT INTO st_stream_rewards (user_id, match_ref, twitch_login, viewers, game, stream_started_at, base_tokens, bonus_tokens)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                     (user_id, match_ref, row["login"], live["viewers"], live["game"], live["startedAt"], base_tokens, bonus))
        return bonus

    def live_status_conn(conn, login):
        login = (login or "").lower()
        tok = app_token()
        if not tok:
            return None
        r = A.outside_lock(requests.get, "https://api.twitch.tv/helix/streams", params={"user_login": login},
                           headers={"Client-Id": cid(), "Authorization": f"Bearer {tok}"}, timeout=10)
        if r.status_code != 200:
            return None
        s = (r.json().get("data") or [None])[0]
        res = {"live": bool(s), "viewers": int(s["viewer_count"]) if s else 0, "game": s.get("game_name") if s else None,
               "startedAt": s.get("started_at") if s else None, "at": time.time()}
        _live_cache[login] = res
        conn.execute("UPDATE twitch_connections SET last_check_at = CURRENT_TIMESTAMP, is_live = ?, viewers = ?, game = ?, stream_started_at = ? WHERE lower(login) = ?",
                     (int(res["live"]), res["viewers"], res["game"], res["startedAt"], login))
        return res

    import sys as _sys
    me = _sys.modules[__name__]
    me.stream_bonus_conn = stream_bonus_conn
    A.st_stream_bonus = stream_bonus

    # ---------- Konto löschen: Scrim-Tokens-Personendaten gleich mit ----------
    orig_delete = app.view_functions.get("api_account_delete")
    if orig_delete:
        def account_delete_with_st(*args, **kwargs):
            user_id = session.get("user_id")
            resp = orig_delete(*args, **kwargs)
            status = resp[1] if isinstance(resp, tuple) else getattr(resp, "status_code", 200)
            if user_id and status == 200:
                conn = A.get_db()
                for sql in ("DELETE FROM twitch_connections WHERE user_id = ?", "DELETE FROM st_queue WHERE lead_id = ? OR members LIKE '%' || ? || '%'",
                            "DELETE FROM st_team_members WHERE user_id = ?", "DELETE FROM st_bans WHERE user_id = ?"):
                    try:
                        conn.execute(sql, (user_id,) * sql.count("?"))
                    except A.sqlite3.OperationalError:
                        pass
                conn.commit()
                conn.close()
                _seen.pop(user_id, None)
            return resp
        app.view_functions["api_account_delete"] = account_delete_with_st

    # ---------- Match-Server ----------
    import scrimtokens_matches
    scrimtokens_matches.init(app, A, me)

    # ---------- Admin ----------
    @app.route("/admin/scrimtokens")
    def st_admin_page():
        if not session.get("user_id"):
            return redirect("/login")
        if session["user_id"] not in A.ADMIN_USER_IDS:
            return redirect("/")
        return send_from_directory(static, "admin-scrimtokens.html")

    @app.route("/api/st/admin/twitch")
    @A.admin_required
    def st_admin_twitch():
        conn = A.get_db()
        acc = conn.execute("""SELECT t.*, u.username FROM twitch_connections t LEFT JOIN users u ON u.id = t.user_id
                              ORDER BY t.is_live DESC, t.connected_at DESC""").fetchall()
        rew = conn.execute("""SELECT r.*, u.username FROM st_stream_rewards r LEFT JOIN users u ON u.id = r.user_id
                              ORDER BY r.id DESC LIMIT 300""").fetchall()
        conn.close()
        return jsonify({
            "configured": configured(), "minViewers": TWITCH_MIN_VIEWERS, "factor": TWITCH_BONUS_FACTOR, "game": TWITCH_GAME,
            "accounts": [{"userId": a["user_id"], "username": a["username"], "login": a["login"], "displayName": a["display_name"],
                          "connectedAt": a["connected_at"], "live": bool(a["is_live"]), "viewers": a["viewers"], "game": a["game"],
                          "lastCheckAt": a["last_check_at"]} for a in acc],
            "rewards": [{"id": r["id"], "username": r["username"], "login": r["twitch_login"], "matchRef": r["match_ref"],
                         "viewers": r["viewers"], "game": r["game"], "streamStartedAt": r["stream_started_at"],
                         "base": r["base_tokens"], "bonus": r["bonus_tokens"], "status": r["status"], "checkedBy": r["checked_by"],
                         "createdAt": r["created_at"]} for r in rew],
        })

    @app.route("/api/st/admin/stream-reward/<int:rid>", methods=["POST"])
    @A.admin_required
    def st_admin_reward(rid):
        status = (request.get_json(silent=True) or {}).get("status")
        if status not in ("checked", "revoked", "auto"):
            return jsonify({"error": "Unbekannter Status"}), 400
        with A._write_lock:
            conn = A.get_db()
            try:
                r = conn.execute("SELECT * FROM st_stream_rewards WHERE id = ?", (rid,)).fetchone()
                if not r:
                    return jsonify({"error": "Nicht gefunden"}), 404
                if r["status"] == "revoked" and status != "revoked":
                    return jsonify({"error": "Ein zurückgezogener Bonus bleibt zurückgezogen."}), 400
                if status == "revoked" and hasattr(A, "st_revoke_stream_bonus"):
                    A.st_revoke_stream_bonus(conn, r)
                conn.execute("UPDATE st_stream_rewards SET status = ?, checked_by = ? WHERE id = ?", (status, session["user_id"], rid))
                conn.commit()
            finally:
                conn.close()
        return jsonify({"ok": True})

    @app.route("/api/st/admin/twitch/refresh", methods=["POST"])
    @A.admin_required
    def st_admin_twitch_refresh():
        """Live-Status aller verknüpften Kanäle jetzt bei Twitch abfragen."""
        if not configured():
            return jsonify({"error": "Twitch ist noch nicht eingerichtet (TWITCH_CLIENT_ID / TWITCH_CLIENT_SECRET fehlen)."}), 400
        conn = A.get_db()
        logins = [r["login"] for r in conn.execute("SELECT login FROM twitch_connections").fetchall()]
        conn.close()
        for l in logins:
            live_status(l, fresh=True)
        return jsonify({"ok": True, "checked": len(logins)})

    # für Tests
    A.st_save_twitch_connection = save_connection
    A.st_twitch_bonus_ok = bonus_ok
