"""Scrim Tokens (lokale Vorschau): Twitch-Verknüpfung, Live-Prüfung, Stream-Bonus und Admin-Ansicht.
Die echten Twitch-Aufrufe (OAuth, Helix) werden nicht getestet – nur die Logik drumherum."""
import sqlite3

import pytest

from conftest import login_as
import os as _os
_os.environ.setdefault("ST_LAUNCH_AT", "0")      # Tests: Scrim Tokens ist offen (eigener Test für die Sperre vor dem Launch)


def _user(app_module, uid, name):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO users (id, username) VALUES (?, ?)", (uid, name))
    conn.commit()
    conn.close()


@pytest.fixture()
def st(app_module, monkeypatch):
    import scrimtokens_backend as stb
    stb._live_cache.clear()
    stb._app_token.update(value=None, exp=0)
    _user(app_module, "u1", "Rafi")
    _user(app_module, "u2", "Phil")
    return app_module


def test_twitch_channel_belongs_to_one_account(st):
    assert st.st_save_twitch_connection("u1", "tw1", "rafi_tv", "Rafi_TV") == "ok"
    # derselbe Kanal an einem zweiten Konto -> abgelehnt
    assert st.st_save_twitch_connection("u2", "tw1", "rafi_tv", "Rafi_TV") == "taken"
    # neu verknüpfen am eigenen Konto geht
    assert st.st_save_twitch_connection("u1", "tw1", "rafi_tv", "Rafi_TV") == "ok"


def test_twitch_status_without_app_and_disconnect(st, client, monkeypatch):
    monkeypatch.delenv("TWITCH_CLIENT_ID", raising=False)
    login_as(client, "u1")
    d = client.get("/api/twitch").get_json()
    assert d["configured"] is False and d["connected"] is False
    st.st_save_twitch_connection("u1", "tw1", "rafi_tv", "Rafi_TV")
    d = client.get("/api/twitch").get_json()
    assert d["connected"] is True and d["login"] == "rafi_tv" and d["url"] == "https://www.twitch.tv/rafi_tv"
    assert client.post("/api/twitch/disconnect").get_json()["ok"] is True
    assert client.get("/api/twitch").get_json()["connected"] is False
    # Login ohne eingetragene Twitch-App führt freundlich zurück
    r = client.get("/auth/twitch/login")
    assert r.status_code == 302 and "st_twitch=not_configured" in r.headers["Location"]


def test_bonus_rules(st):
    ok = st.st_twitch_bonus_ok
    assert ok({"live": True, "viewers": 5, "game": "Fortnite"})
    assert not ok({"live": True, "viewers": 4, "game": "Fortnite"})       # zu wenige Zuschauer
    assert not ok({"live": True, "viewers": 50, "game": "Just Chatting"})  # kein Fortnite
    assert not ok({"live": False, "viewers": 0, "game": None})
    assert not ok(None)


def test_stream_bonus_is_logged_for_admin(st, client, monkeypatch):
    import scrimtokens_backend as stb
    monkeypatch.setenv("TWITCH_CLIENT_ID", "cid")
    monkeypatch.setenv("TWITCH_CLIENT_SECRET", "sec")
    st.st_save_twitch_connection("u1", "tw1", "rafi_tv", "Rafi_TV")

    class Resp:
        def __init__(self, code, data): self.status_code, self._d = code, data
        def json(self): return self._d

    def fake_post(url, **kw):
        return Resp(200, {"access_token": "app", "expires_in": 3600})

    viewers = {"n": 12}
    def fake_get(url, **kw):
        assert kw["params"]["user_login"] == "rafi_tv"
        return Resp(200, {"data": [{"viewer_count": viewers["n"], "game_name": "Fortnite", "started_at": "2026-12-28T17:00:00Z"}]})

    monkeypatch.setattr(stb.requests, "post", fake_post)
    monkeypatch.setattr(stb.requests, "get", fake_get)

    assert st.st_stream_bonus("u1", 0.20, "SC-1") == pytest.approx(0.10)  # 0,20 -> 0,30
    viewers["n"] = 3
    assert st.st_stream_bonus("u1", 0.20, "SC-2") == 0                    # unter 5 Zuschauern kein Bonus
    assert st.st_stream_bonus("u2", 0.20, "SC-3") == 0                    # kein Twitch verknüpft

    login_as(client, "admin_test_user")
    d = client.get("/api/st/admin/twitch").get_json()
    assert [r["matchRef"] for r in d["rewards"]] == ["SC-1"]
    r = d["rewards"][0]
    assert r["viewers"] == 12 and r["game"] == "Fortnite" and r["bonus"] == pytest.approx(0.10) and r["status"] == "auto"
    assert d["accounts"][0]["login"] == "rafi_tv"
    # Admin markiert den Bonus als geprüft
    assert client.post(f"/api/st/admin/stream-reward/{r['id']}", json={"status": "checked"}).get_json()["ok"]
    assert client.get("/api/st/admin/twitch").get_json()["rewards"][0]["status"] == "checked"
    assert client.post(f"/api/st/admin/stream-reward/{r['id']}", json={"status": "weg"}).status_code == 400


def test_admin_endpoints_need_admin(st, client):
    login_as(client, "u1")
    assert client.get("/api/st/admin/twitch").status_code in (302, 401, 403)
    r = client.get("/admin/scrimtokens")
    assert r.status_code == 302 and r.headers["Location"].endswith("/")


# ---------------------------------------------------------------- Match-Server
def _epic(app_module, uid, name):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO epic_connections (user_id, epic_account_id, display_name, verified_at) VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
                 (uid, "e_" + uid, name))
    conn.commit()
    conn.close()


def _sql(app_module, q, *a):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.row_factory = sqlite3.Row
    r = conn.execute(q, a).fetchall()
    conn.commit()
    conn.close()
    return r


def _as(app_module, uid):
    c = app_module.app.test_client()
    login_as(c, uid)
    return c


def _match_1v1(st, a="u1", b="u2"):
    ca, cb = _as(st, a), _as(st, b)
    assert "error" not in ca.post("/api/st/queue", json={"mode": "1v1"}).get_json()
    sb = cb.post("/api/st/queue", json={"mode": "1v1"}).get_json()
    m = sb["match"]
    assert m and m["status"] == "accept"
    ca.post(f"/api/st/match/{m['id']}/accept")
    s = cb.post(f"/api/st/match/{m['id']}/accept").get_json()
    assert s["match"]["status"] == "live"
    return ca, cb, m["id"]


@pytest.fixture()
def mm(st, monkeypatch):
    monkeypatch.setenv("ST_UNDO_SEC", "0")          # die meisten Tests: Meldungen zählen sofort (eigener Test für die 30 s)
    _epic(st, "u1", "RafiEpic")
    _epic(st, "u2", "PhilEpic")
    for i in range(3, 8):
        _user(st, f"u{i}", f"Gegner{i}")
        _epic(st, f"u{i}", f"Gegner{i}Epic")
    return st


def test_full_match_win_confirmed_pays_bonus(mm):
    ca, cb, mid = _match_1v1(mm)
    # Melden erst nach 10 Minuten
    assert "error" in ca.post(f"/api/st/match/{mid}/report", json={"result": "win"}).get_json()
    _sql(mm, "UPDATE st_matches SET unlock_at = '2000-01-01 00:00:00' WHERE id = ?", mid)
    ca.post(f"/api/st/match/{mid}/chat", json={"text": "gg"})
    ca.post(f"/api/st/match/{mid}/report", json={"result": "win"})
    s = cb.post(f"/api/st/match/{mid}/report", json={"result": "loss"}).get_json()
    assert s["match"] is None and s["lastMatch"]["status"] == "done"
    me = ca.get("/api/st/state").get_json()["me"]
    assert me["wallet"] == pytest.approx(0.50) and me["wins"] == 1 and me["bonusUsed"] == 1
    assert cb.get("/api/st/state").get_json()["me"]["losses"] == 1
    assert ca.get(f"/api/st/watch/{mid}").status_code == 404          # Zuschauen bei fremden Matches gibt es nicht mehr
    assert ca.get("/api/st/history").get_json()["matches"][0]["res"] == "w"


def test_bonus_then_normal_pay_and_no_daily_limit(mm):
    for i in range(5):
        ca, cb, mid = _match_1v1(mm, "u1", f"u{i + 2}")      # jedes Mal ein neuer Gegner
        _sql(mm, "UPDATE st_matches SET unlock_at = '2000-01-01 00:00:00' WHERE id = ?", mid)
        cb.post(f"/api/st/match/{mid}/report", json={"result": "loss"})
    me = _as(mm, "u1").get("/api/st/state").get_json()["me"]
    assert me["wins"] == 5 and me["wallet"] == pytest.approx(2 * 0.50 + 3 * 0.20)     # nur die ersten 2 Matches 0,50


def test_bonus_counts_matches_not_wins_and_is_per_player(mm):
    """0,50 gibt es für einen Sieg in den ersten 2 MATCHES (eine Niederlage verbraucht eins);
    der erfahrene Gegner eines Neuen bekommt nur seinen eigenen Satz."""
    def play(win, lose):
        cw, cl, mid = _match_1v1(mm, win, lose)
        _sql(mm, "UPDATE st_matches SET unlock_at = '2000-01-01 00:00:00' WHERE id = ?", mid)
        cl.post(f"/api/st/match/{mid}/report", json={"result": "loss"})
        return _sql(mm, "SELECT amount FROM st_ledger WHERE reason = 'win' AND ref = ?", mid)[0]["amount"]
    assert play("u2", "u1") == pytest.approx(0.50)        # u1: 1. Match verloren
    assert play("u1", "u3") == pytest.approx(0.50)        # u1: 2. Match gewonnen -> noch 0,50
    assert play("u1", "u4") == pytest.approx(0.20)        # u1: 3. Match -> 0,20, obwohl u4 neu ist
    assert play("u5", "u1") == pytest.approx(0.50)        # u5 ist neu -> 0,50, egal wie erfahren u1 ist
    assert _as(mm, "u1").get("/api/st/state").get_json()["me"]["bonusUsed"] == 2


def test_same_opponent_never_twice_in_a_row_even_after_waiting(mm):
    """Gegen Win-Farming: derselbe Gegner kommt nicht direkt wieder -- auch nicht nach langer Wartezeit."""
    ca, cb, mid = _match_1v1(mm)
    _sql(mm, "UPDATE st_matches SET unlock_at = '2000-01-01 00:00:00' WHERE id = ?", mid)
    cb.post(f"/api/st/match/{mid}/report", json={"result": "loss"})
    ca.post("/api/st/queue", json={"mode": "1v1"})
    s = cb.post("/api/st/queue", json={"mode": "1v1"}).get_json()
    assert s["match"] is None and s["queue"]
    _sql(mm, "UPDATE st_queue SET joined_at = datetime('now', '-30 minutes')")     # lange gewartet -> trotzdem nicht
    assert cb.get("/api/st/state").get_json()["me"]["match"] is None
    # ein dritter Spieler kommt -> u1 bekommt ihn sofort
    c3 = _as(mm, "u3")
    s3 = c3.post("/api/st/queue", json={"mode": "1v1"}).get_json()
    assert s3["match"] and s3["match"]["status"] == "accept"


def test_pair_pays_at_most_two_wins_per_day(mm):
    """Auch abwechselnd mit anderen Gegnern: gegen dieselbe Person höchstens 2 bezahlte Siege am Tag."""
    conn = sqlite3.connect(mm.DB_PATH)
    def past(mid, a, b, minutes, paid=0.2):
        conn.execute("INSERT INTO st_matches (id, mode, status, created_at, winner, resolved_at) VALUES (?, '1v1', 'done', datetime('now', ?), 'a', datetime('now', ?))",
                     (mid, f"-{minutes} minutes", f"-{minutes} minutes"))
        conn.execute("INSERT INTO st_match_players (match_id, user_id, side, accepted, sp_name, paid) VALUES (?, ?, 'a', 1, ?, ?)", (mid, a, a, paid))
        conn.execute("INSERT INTO st_match_players (match_id, user_id, side, accepted, sp_name) VALUES (?, ?, 'b', 1, ?)", (mid, b, b))
    past("SC-P1", "u1", "u2", 50); past("SC-P2", "u1", "u2", 40)          # heute schon 2 bezahlte Siege gegen u2
    past("SC-P3", "u1", "u3", 30); past("SC-P4", "u1", "u4", 20)          # danach andere Gegner -> u2 wieder erlaubt
    past("SC-P5", "u5", "u2", 30); past("SC-P6", "u6", "u2", 20)
    conn.commit(); conn.close()
    ca, cb, mid = _match_1v1(mm, "u1", "u2")
    _sql(mm, "UPDATE st_matches SET unlock_at = '2000-01-01 00:00:00' WHERE id = ?", mid)
    cb.post(f"/api/st/match/{mid}/report", json={"result": "loss"})
    assert _sql(mm, "SELECT status FROM st_matches WHERE id = ?", mid)[0]["status"] == "done"
    assert not _sql(mm, "SELECT 1 FROM st_ledger WHERE reason = 'win' AND ref = ?", mid)       # keine Tokens
    assert _sql(mm, "SELECT COUNT(*) c FROM st_chat WHERE match_id = ? AND text LIKE '%heute schon 2 bezahlte Siege%'", mid)[0]["c"] == 1
    assert _sql(mm, "SELECT counted FROM st_matches WHERE id = ?", mid)[0]["counted"] == 0      # zählt für nichts
    # gegen jemand anderen gibt es wieder ganz normal Tokens
    ca2, c7, mid2 = _match_1v1(mm, "u1", "u7")
    _sql(mm, "UPDATE st_matches SET unlock_at = '2000-01-01 00:00:00' WHERE id = ?", mid2)
    c7.post(f"/api/st/match/{mid2}/report", json={"result": "loss"})
    assert _sql(mm, "SELECT amount FROM st_ledger WHERE reason = 'win' AND ref = ?", mid2)[0]["amount"] > 0
def test_team_member_overlap_blocks_rematch(mm):
    """2v2: wer im letzten Match gegen einen aus unserem Team gespielt hat, kommt nicht direkt wieder -- egal wer Lead ist."""
    import json as _j
    conn = sqlite3.connect(mm.DB_PATH)
    conn.execute("INSERT INTO st_matches (id, mode, status, created_at, winner, resolved_at) VALUES ('SC-T1', '2v2', 'done', datetime('now','-1 hour'), 'a', datetime('now','-1 hour'))")
    for u, side in (("u1", "a"), ("u2", "a"), ("u3", "b"), ("u4", "b")):
        conn.execute("INSERT INTO st_match_players (match_id, user_id, side, accepted, sp_name) VALUES ('SC-T1', ?, ?, 1, ?)", (u, side, u))
    conn.commit(); conn.close()
    conn = mm.get_db()
    e = {"lead_id": "u1", "members": _j.dumps(["u1", "u5"]), "wins": 0, "joined_at": "2000-01-01 00:00:00"}
    same = {"lead_id": "u6", "members": _j.dumps(["u6", "u4"]), "wins": 0, "joined_at": "2000-01-01 00:00:00"}       # u4 war Gegner
    other = {"lead_id": "u7", "members": _j.dumps(["u7", "u8"]), "wins": 5, "joined_at": "2000-01-01 00:00:00"}
    import scrimtokens_matches as stm
    assert stm.RECENT_N == 2
    conn.close()
    # über die echte Suche: u1+u5 gegen u6+u4 darf nicht zustande kommen
    _sql(mm, "INSERT INTO st_queue (lead_id, mode, team_id, members, joined_at, wins) VALUES ('u1', '2v2', NULL, ?, datetime('now','-10 minutes'), 0)", _j.dumps(["u1", "u5"]))
    _sql(mm, "INSERT INTO st_queue (lead_id, mode, team_id, members, joined_at, wins) VALUES ('u6', '2v2', NULL, ?, datetime('now','-10 minutes'), 0)", _j.dumps(["u6", "u4"]))
    _as(mm, "u1").get("/api/st/state")
    assert not _sql(mm, "SELECT 1 FROM st_matches WHERE mode = '2v2' AND status = 'accept'")
def test_vote_timeout_counts_and_both_win_goes_to_support(mm):
    ca, cb, mid = _match_1v1(mm)
    _sql(mm, "UPDATE st_matches SET unlock_at = '2000-01-01 00:00:00' WHERE id = ?", mid)
    ca.post(f"/api/st/match/{mid}/report", json={"result": "win"})
    _sql(mm, "UPDATE st_matches SET vote_deadline = '2000-01-01 00:00:00' WHERE id = ?", mid)
    assert ca.get("/api/st/state").get_json()["me"]["wins"] == 1      # ohne Antwort zählt die Meldung
    ca, cb, mid = _match_1v1(mm, "u1", "u3")
    _sql(mm, "UPDATE st_matches SET unlock_at = '2000-01-01 00:00:00' WHERE id = ?", mid)
    ca.post(f"/api/st/match/{mid}/report", json={"result": "win"})
    s = cb.post(f"/api/st/match/{mid}/report", json={"result": "win"}).get_json()
    assert s["match"]["status"] == "support" and s["match"]["ticket"]["reason"] == "Beide haben einen Sieg gemeldet"
    admin = _as(mm, "admin_test_user")
    t = admin.get("/api/st/admin/tickets").get_json()["tickets"][0]
    assert t["matchId"] == mid and t["status"] == "open"
    assert admin.post(f"/api/st/admin/tickets/{t['id']}/decide", json={"winner": "b"}).get_json()["ok"]
    assert cb.get("/api/st/state").get_json()["me"]["wins"] == 1
    assert "error" in admin.post(f"/api/st/admin/tickets/{t['id']}/decide", json={"winner": "a"}).get_json()


def test_not_accepting_bans_and_requeues_the_other(mm):
    ca, cb = _as(mm, "u1"), _as(mm, "u2")
    ca.post("/api/st/queue", json={"mode": "1v1"})
    m = cb.post("/api/st/queue", json={"mode": "1v1"}).get_json()["match"]
    ca.post(f"/api/st/match/{m['id']}/accept")
    _sql(mm, "UPDATE st_matches SET accept_deadline = '2000-01-01 00:00:00'")
    sa = ca.get("/api/st/state").get_json()["me"]
    sb = cb.get("/api/st/state").get_json()["me"]
    assert sa["queue"] and not sa["match"]          # wer angenommen hat, sucht weiter
    assert sb["banUntil"] and "error" in cb.post("/api/st/queue", json={"mode": "1v1"}).get_json()


def test_payouts_convert_bank_and_reject_refund(mm, monkeypatch):
    mm.st_credit_direct = None
    conn = mm.get_db()
    mm.st_credit(conn, "u1", 30, "admin")
    conn.commit(); conn.close()
    c = _as(mm, "u1")
    assert "error" in c.post("/api/st/payout", json={"kind": "convert", "tokens": 12}).get_json()   # nur 5er-Schritte
    r = c.post("/api/st/payout", json={"kind": "convert", "tokens": 10}).get_json()
    assert r["spTokens"] == 8 and r["me"]["wallet"] == pytest.approx(20)
    assert _sql(mm, "SELECT credits FROM users WHERE id = 'u1'")[0]["credits"] == 8
    assert c.post("/api/st/payout", json={"kind": "bank", "tokens": 10}).get_json().get("code") == "no_bank"
    card = next(k for k, v in mm.GIFT_CARDS.items() if not v.get("free") and 10 in v["values"])
    r = c.post("/api/st/payout", json={"kind": "giftcard", "amountCents": 1000, "giftBrand": card, "giftRegion": "DE"}).get_json()
    assert r["tokens"] == 11 and r["me"]["wallet"] == pytest.approx(9)
    admin = _as(mm, "admin_test_user")
    p = admin.get("/api/st/admin/payouts").get_json()["payouts"][0]
    assert "error" in admin.post(f"/api/st/admin/payouts/{p['id']}", json={"status": "paid"}).get_json()  # Code fehlt
    assert admin.post(f"/api/st/admin/payouts/{p['id']}", json={"status": "rejected", "note": "Test"}).get_json()["ok"]
    assert c.get("/api/st/state").get_json()["me"]["wallet"] == pytest.approx(20)
    assert "error" in admin.post(f"/api/st/admin/payouts/{p['id']}", json={"status": "rejected"}).get_json()   # nicht doppelt


def test_tasks_claim_once_and_player_stats(mm):
    for opp in ("u2", "u3", "u4"):
        ca, cb, mid = _match_1v1(mm, "u1", opp)
        _sql(mm, "UPDATE st_matches SET unlock_at = '2000-01-01 00:00:00' WHERE id = ?", mid)
        cb.post(f"/api/st/match/{mid}/report", json={"result": "loss"})
    ca = _as(mm, "u1")
    t = {x["id"]: x for x in ca.get("/api/st/tasks").get_json()["tasks"]}
    assert t["d1"]["progress"] == 3 and t["d2"]["progress"] == 2
    assert ca.post("/api/st/tasks/d1/claim").get_json()["ok"]
    assert "error" in ca.post("/api/st/tasks/d1/claim").get_json()
    assert "error" in ca.post("/api/st/tasks/d3/claim").get_json()
    p = ca.get("/api/st/player/Rafi").get_json()
    assert p["wins"] == 3 and p["losses"] == 0 and p["epic"] == "RafiEpic" and p["form"] == ["w", "w", "w"] and p["streak"] == 3
    assert ca.get("/api/st/player/Phil").get_json()["losses"] == 1


def test_teams_2v2_match(mm):
    c1, c3 = _as(mm, "u1"), _as(mm, "u3")
    t1 = c1.post("/api/st/teams", json={"mode": "2v2", "name": "Rafi & Phil", "invite": ["Phil"]}).get_json()["id"]
    t2 = c3.post("/api/st/teams", json={"mode": "2v2", "name": "Night Owls", "invite": ["Gegner4"]}).get_json()["id"]
    assert "error" in c1.post("/api/st/queue", json={"mode": "2v2", "teamId": t1}).get_json()     # Phil hat noch nicht angenommen
    _as(mm, "u2").post(f"/api/st/teams/{t1}/accept"); _as(mm, "u4").post(f"/api/st/teams/{t2}/accept")
    c1.post("/api/st/queue", json={"mode": "2v2", "teamId": t1})
    m = c3.post("/api/st/queue", json={"mode": "2v2", "teamId": t2}).get_json()["match"]
    assert m and len(m["a"]) == 2 and len(m["b"]) == 2
    for u in ("u1", "u2", "u3", "u4"):
        _as(mm, u).post(f"/api/st/match/{m['id']}/accept")
    assert _as(mm, "u2").get("/api/st/state").get_json()["me"]["match"]["status"] == "live"


def test_season_starts_on_launch_day_in_7_day_cycles(st, client, monkeypatch):
    from datetime import datetime, timedelta
    start = (datetime.now() - timedelta(days=10)).strftime("%Y-%m-%d")
    monkeypatch.setenv("ST_SEASON_START", start)
    d = client.get("/api/st/season").get_json()
    assert d["weekNo"] == 2 and d["current"] == 1 and len(d["weeks"]) == 4
    assert d["weeks"][0]["from"] == start and d["weeks"][3]["tag"] == "Finale"
    # ohne Einstellung: der Tag des ersten Starts (also der Online-Gang) ist Tag 1
    monkeypatch.delenv("ST_SEASON_START")
    d = client.get("/api/st/season").get_json()
    assert d["weekNo"] == 1 and d["weeks"][0]["from"] == datetime.now(__import__("zoneinfo").ZoneInfo("Europe/Berlin")).strftime("%Y-%m-%d")


def test_replay_upload_in_support_case(mm):
    import io
    ca, cb, mid = _match_1v1(mm)
    _sql(mm, "UPDATE st_matches SET unlock_at = '2000-01-01 00:00:00' WHERE id = ?", mid)
    ca.post(f"/api/st/match/{mid}/problem", json={"reason": "noshow"})
    r = ca.post(f"/api/st/match/{mid}/replay", data={"file": (io.BytesIO(b"x" * 3 * 1024 * 1024), "match.replay")}, content_type="multipart/form-data")
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["match"]["ticket"]["replays"]["mine"] == "match.replay"
    bad = ca.post(f"/api/st/match/{mid}/replay", data={"file": (io.BytesIO(b"x"), "bild.png")}, content_type="multipart/form-data")
    assert bad.status_code == 400
    admin = _as(mm, "admin_test_user")
    t = admin.get("/api/st/admin/tickets").get_json()["tickets"][0]
    assert t["replays"][0]["name"] == "match.replay"
    assert admin.get(f"/api/st/admin/replay/{t['replays'][0]['id']}").status_code == 200


def test_account_delete_removes_scrim_tokens_personal_data(mm):
    mm.st_save_twitch_connection("u2", "tw2", "phil_tv", "Phil_TV")
    c = _as(mm, "u2")
    c.post("/api/st/queue", json={"mode": "1v1"})
    r = c.post("/api/account/delete", json={"confirm": mm.ACCOUNT_DELETE_CONFIRM_WORD})
    assert r.status_code == 200, r.get_json()
    assert not _sql(mm, "SELECT 1 FROM twitch_connections WHERE user_id = 'u2'")
    assert not _sql(mm, "SELECT 1 FROM st_queue WHERE lead_id = 'u2'")


def test_only_last_two_opponents_are_skipped(mm):
    def play(a, b):
        ca, cb, mid = _match_1v1(mm, a, b)
        _sql(mm, "UPDATE st_matches SET unlock_at = '2000-01-01 00:00:00' WHERE id = ?", mid)
        cb.post(f"/api/st/match/{mid}/report", json={"result": "loss"})
    play("u1", "u2"); play("u1", "u3")
    c1, c2 = _as(mm, "u1"), _as(mm, "u2")
    c1.post("/api/st/queue", json={"mode": "1v1"})
    assert c2.post("/api/st/queue", json={"mode": "1v1"}).get_json()["match"] is None   # u2 ist einer der letzten 2
    c1.post("/api/st/queue/leave", json={}); c2.post("/api/st/queue/leave", json={})
    play("u1", "u4"); play("u2", "u5"); play("u2", "u6")
    c1.post("/api/st/queue", json={"mode": "1v1"})
    assert c2.post("/api/st/queue", json={"mode": "1v1"}).get_json()["match"]           # vor 3 Matches -> darf direkt kommen


def test_task_chain_steps_restart_counting_after_claim(mm):
    def win_vs(opp):
        ca, cb, mid = _match_1v1(mm, "u1", opp)
        _sql(mm, "UPDATE st_matches SET unlock_at = '2000-01-01 00:00:00' WHERE id = ?", mid)
        cb.post(f"/api/st/match/{mid}/report", json={"result": "loss"})
    win_vs("u2"); win_vs("u3")
    c = _as(mm, "u1")
    t = {x["id"]: x for x in c.get("/api/st/tasks").get_json()["tasks"]}
    assert t["d2"]["step"] == 0 and t["d2"]["need"] == 2 and t["d2"]["progress"] == 2 and t["d2"]["reward"] == pytest.approx(0.10)
    r = c.post("/api/st/tasks/d2/claim").get_json()
    d2 = next(x for x in r["tasks"] if x["id"] == "d2")
    assert d2["step"] == 1 and d2["need"] == 5 and d2["progress"] == 0 and d2["reward"] == pytest.approx(0.20)   # Stufe 2 beginnt bei 0
    _sql(mm, "UPDATE st_ledger SET created_at = datetime(created_at, '-1 minute') WHERE reason = 'task'")
    _user(mm, "u8", "Gegner8"); _epic(mm, "u8", "Gegner8Epic")
    for o in ("u4", "u5", "u6", "u7", "u8"):
        win_vs(o)
    d2 = next(x for x in c.get("/api/st/tasks").get_json()["tasks"] if x["id"] == "d2")
    assert d2["progress"] == 5
    assert c.post("/api/st/tasks/d2/claim").get_json()["ok"]
    d2 = next(x for x in c.get("/api/st/tasks").get_json()["tasks"] if x["id"] == "d2")
    assert d2["step"] == 2 and d2["need"] == 10 and d2["reward"] == pytest.approx(0.40) and d2["total"] == pytest.approx(0.70)
    earned = _sql(mm, "SELECT SUM(amount) s FROM st_ledger WHERE user_id = 'u1' AND reason = 'task'")[0]["s"]
    assert earned == pytest.approx(0.30)


def test_notifications_and_nudges(mm):
    c = _as(mm, "u1")
    n = {x["kind"] for x in c.get("/api/st/nudges").get_json()["nudges"]}
    assert "start" in n                                   # noch nie gespielt -> "Dein erstes Match"
    # 19 Siege: knapp vor Bronze (20) -> Hinweis "Fast Bronze!"
    conn = sqlite3.connect(mm.DB_PATH)
    for k in range(19):
        conn.execute("INSERT INTO st_matches (id, mode, status, created_at, winner, resolved_at) VALUES (?, '1v1', 'done', datetime('now', '-1 hour'), 'a', datetime('now', '-1 hour'))", (f"SC-T{k}",))
        conn.execute("INSERT INTO st_match_players (match_id, user_id, side, accepted, sp_name) VALUES (?, 'u1', 'a', 1, 'Rafi')", (f"SC-T{k}",))
        conn.execute("INSERT INTO st_match_players (match_id, user_id, side, accepted, sp_name) VALUES (?, ?, 'b', 1, 'X')", (f"SC-T{k}", f"u{3 + k % 5}"))
    conn.commit(); conn.close()
    ns = c.get("/api/st/nudges").get_json()["nudges"]
    assert any(x["kind"] == "rank" and x["rank"] == "Bronze" for x in ns)
    # 20. Sieg -> Glocke "Neuer Rang: Bronze" (genau einmal)
    ca, cb, mid = _match_1v1(mm, "u1", "u2")
    _sql(mm, "UPDATE st_matches SET unlock_at = '2000-01-01 00:00:00' WHERE id = ?", mid)
    cb.post(f"/api/st/match/{mid}/report", json={"result": "loss"})
    titles = [r["title"] for r in _sql(mm, "SELECT title FROM notifications WHERE user_id = 'u1'")]
    assert titles.count("🏅 Neuer Rang: Bronze") == 1
    # Kontostand über 10 -> "Du kannst jetzt auszahlen"
    conn = mm.get_db(); mm.st_credit(conn, "u1", 10, "admin"); conn.commit(); conn.close()
    assert _sql(mm, "SELECT COUNT(*) c FROM notifications WHERE user_id = 'u1' AND title = '💶 Du kannst jetzt auszahlen'")[0]["c"] == 1
    assert any(x["kind"] == "payout" for x in c.get("/api/st/nudges").get_json()["nudges"])
    # Rang-Belohnung für Bronze gutgeschrieben (einmal pro Rang-Runde)
    assert _sql(mm, "SELECT COUNT(*) c FROM st_ledger WHERE user_id = 'u1' AND reason = 'rank_reward'")[0]["c"] == 1


def test_rank_reset_every_8_weeks_with_season(st, client, monkeypatch):
    from datetime import datetime, timedelta
    monkeypatch.setenv("ST_SEASON_START", (datetime.now() - timedelta(days=60)).strftime("%Y-%m-%d"))
    d = client.get("/api/st/ranks").get_json()
    assert d["period"]["no"] == 2 and d["period"]["weeks"] == 8           # Tag 60 -> zweite Rang-Runde (Reset nach 56 Tagen)
    assert [r["reward"] for r in d["ranks"]][1] == pytest.approx(0.20) and d["totalRewards"] == pytest.approx(207.7)
    s = client.get("/api/st/season").get_json()
    assert s["weekNo"] == 9 and s["current"] == 0                          # neue Saison startet zeitgleich mit dem Rang-Reset


def test_report_without_confirm_has_30s_undo_then_pays(mm, monkeypatch):
    monkeypatch.setenv("ST_UNDO_SEC", "30")
    ca, cb, mid = _match_1v1(mm, "u1", "u2")
    _sql(mm, "UPDATE st_matches SET unlock_at = '2000-01-01 00:00:00' WHERE id = ?", mid)
    bal = lambda u: (_sql(mm, "SELECT balance FROM st_wallets WHERE user_id = ?", u) or [{"balance": 0}])[0]["balance"]
    before = bal("u1")
    # Phil drückt aus Versehen "verloren": noch nichts entschieden, kein Geld, Rafi sieht die Meldung noch nicht
    s = cb.post(f"/api/st/match/{mid}/report", json={"result": "loss"}).get_json()
    assert s["match"]["status"] == "live" and s["match"]["myVoteUntil"]
    assert ca.get("/api/st/state").get_json()["me"]["match"]["aVote" if s["match"]["mySide"] == "b" else "bVote"] is None
    # ... und nimmt es zurück
    s = cb.post(f"/api/st/match/{mid}/undo").get_json()
    assert s["match"]["status"] == "live" and not s["match"]["myVoteUntil"]
    assert bal("u1") == before
    # jetzt ehrlich: Rafi meldet Sieg, Phil Niederlage -> erst nach 30 s entschieden und ausgezahlt
    ca.post(f"/api/st/match/{mid}/report", json={"result": "win"})
    cb.post(f"/api/st/match/{mid}/report", json={"result": "loss"})
    assert _sql(mm, "SELECT status FROM st_matches WHERE id = ?", mid)[0]["status"] == "live" and bal("u1") == before
    _sql(mm, "UPDATE st_matches SET a_vote_at = datetime('now', '-40 seconds'), b_vote_at = datetime('now', '-35 seconds') WHERE id = ?", mid)
    assert "error" in cb.post(f"/api/st/match/{mid}/undo").get_json()          # zu spät
    m = _sql(mm, "SELECT status, how FROM st_matches WHERE id = ?", mid)[0]
    assert m["status"] == "done" and m["how"] == "confirmed" and bal("u1") > before


# ---------------------------------------------------------------- Turniere (K.-o.-Baum)
def _tour(mm, n_players, prizes=None, admin="admin_test_user"):
    from datetime import datetime, timedelta, timezone
    ca = _as(mm, admin)
    start = (datetime.now(timezone.utc) + timedelta(minutes=20)).strftime("%Y-%m-%d %H:%M:%S")      # Check-in läuft schon
    t = ca.post("/api/st/admin/tournaments", json={"title": "Max Cup", "host": "Let's Max", "mode": "1v1", "startsAt": start,
                                                   "prizes": prizes or [5, 4, 3, 3, 2, 2, 2, 2]}).get_json()
    assert "error" not in t, t
    users = []
    for i in range(n_players):
        u = f"tp{i}"
        _user(mm, u, f"Spieler{i}")
        _epic(mm, u, f"Epic{i}")
        r = _as(mm, u).post(f"/api/st/tournaments/{t['id']}/join").get_json()
        assert "error" not in r, r
        assert r["me"]["checkedIn"]                     # Check-in offen -> beim Anmelden gleich eingecheckt
        users.append(u)
    return t["id"], users, ca


def _play_round(mm, tid, loser_of=lambda a, b: b):
    """Alle offenen Matches der laufenden Runde: beide bereit, Sieger meldet gewonnen, Verlierer verloren."""
    import json as _j
    for m in _sql(mm, "SELECT * FROM st_matches WHERE tournament_id = ? AND status = 'accept'", tid):
        ps = _sql(mm, "SELECT user_id, side FROM st_match_players WHERE match_id = ? ORDER BY side", m["id"])
        a = next(p["user_id"] for p in ps if p["side"] == "a"); b = next(p["user_id"] for p in ps if p["side"] == "b")
        _as(mm, a).post(f"/api/st/match/{m['id']}/accept"); _as(mm, b).post(f"/api/st/match/{m['id']}/accept")
        _sql(mm, "UPDATE st_matches SET unlock_at = '2000-01-01 00:00:00' WHERE id = ?", m["id"])
        lose = loser_of(a, b); win = a if lose == b else b
        _as(mm, win).post(f"/api/st/match/{m['id']}/report", json={"result": "win"})
        _as(mm, lose).post(f"/api/st/match/{m['id']}/report", json={"result": "loss"})
    _as(mm, "u1").get("/api/st/state")          # Takt


def test_tournament_bracket_with_byes_places_and_prizes(mm):
    tid, users, admin = _tour(mm, 5)
    assert "error" not in admin.post(f"/api/st/admin/tournaments/{tid}/start").get_json()
    d = _as(mm, "tp0").get(f"/api/st/tournaments/{tid}").get_json()
    assert d["status"] == "running" and d["round"] == 1
    r1 = d["rounds"][0]["slots"]
    assert len(r1) == 3 and sum(1 for s in r1 if s["how"] == "bye") == 1      # 5 Spieler: 2 Matches + 1 Freilos
    # Normale Suche ist im Turnier gesperrt
    bye = next(s for s in r1 if s["how"] == "bye")["a"]["members"][0]
    bye_u = _sql(mm, "SELECT id FROM users WHERE username = ?", bye)[0]["id"]
    assert "Turnier" in _as(mm, bye_u).post("/api/st/queue", json={"mode": "1v1"}).get_json()["error"]
    for _ in range(5):
        _play_round(mm, tid)
        d = _as(mm, "tp0").get(f"/api/st/tournaments/{tid}").get_json()
        if d["status"] == "done":
            break
    assert d["status"] == "done"
    places = sorted(e["place"] for e in d["standings"])
    assert places == [1, 2, 3, 4, 5]
    # Preisgeld in ScrimPass-Tokens, genau einmal
    won = {r["user_id"]: r["s"] for r in _sql(mm, "SELECT user_id, SUM(amount) s FROM credit_transactions WHERE reason = 'st_tournament' GROUP BY user_id")}
    assert sorted(won.values(), reverse=True) == [5, 4, 3, 3, 2]
    # keine Sieg-Tokens für Turnier-Matches
    assert not _sql(mm, "SELECT 1 FROM st_ledger WHERE reason = 'win'")


def test_tournament_not_ready_loses_and_win_claim_counts_after_one_minute(mm, monkeypatch):
    monkeypatch.setenv("ST_UNDO_SEC", "0")
    tid, users, admin = _tour(mm, 4)
    admin.post(f"/api/st/admin/tournaments/{tid}/start")
    ms = _sql(mm, "SELECT * FROM st_matches WHERE tournament_id = ? ORDER BY id", tid)
    assert len(ms) == 2
    # Match 1: nur A bereit -> nach 1 Minute kommt A kampflos weiter
    m1 = ms[0]
    a1 = _sql(mm, "SELECT user_id FROM st_match_players WHERE match_id = ? AND side = 'a'", m1["id"])[0]["user_id"]
    _as(mm, a1).post(f"/api/st/match/{m1['id']}/accept")
    _sql(mm, "UPDATE st_matches SET accept_deadline = '2000-01-01 00:00:00' WHERE id = ?", m1["id"])
    # Match 2: beide bereit, A meldet Sieg, B (AFK) antwortet nicht -> nach 1 Minute zählt der Sieg
    m2 = ms[1]
    ps = _sql(mm, "SELECT user_id, side FROM st_match_players WHERE match_id = ?", m2["id"])
    a2 = next(p["user_id"] for p in ps if p["side"] == "a"); b2 = next(p["user_id"] for p in ps if p["side"] == "b")
    _as(mm, a2).post(f"/api/st/match/{m2['id']}/accept"); _as(mm, b2).post(f"/api/st/match/{m2['id']}/accept")
    _sql(mm, "UPDATE st_matches SET unlock_at = '2000-01-01 00:00:00' WHERE id = ?", m2["id"])
    _as(mm, a2).post(f"/api/st/match/{m2['id']}/report", json={"result": "win"})
    dl = _sql(mm, "SELECT vote_deadline FROM st_matches WHERE id = ?", m2["id"])[0]["vote_deadline"]
    assert dl                                                   # Frist läuft (1 Minute)
    _sql(mm, "UPDATE st_matches SET vote_deadline = '2000-01-01 00:00:00' WHERE id = ?", m2["id"])
    _as(mm, "u1").get("/api/st/state")
    st = {r["id"]: (r["status"], r["how"]) for r in _sql(mm, "SELECT id, status, how FROM st_matches WHERE tournament_id = ?", tid)}
    assert st[m1["id"]] == ("done", "no_show") and st[m2["id"]] == ("done", "auto")
    d = _as(mm, "tp0").get(f"/api/st/tournaments/{tid}").get_json()
    assert d["round"] == 2 and len(d["rounds"][1]["slots"]) == 1       # Finale ausgelost


def test_tournament_needs_checkin_and_min_players(mm):
    from datetime import datetime, timedelta, timezone
    ca = _as(mm, "admin_test_user")
    start = (datetime.now(timezone.utc) + timedelta(hours=3)).strftime("%Y-%m-%d %H:%M:%S")
    t = ca.post("/api/st/admin/tournaments", json={"title": "Später", "mode": "1v1", "startsAt": start, "prizes": [5]}).get_json()
    r = _as(mm, "u1").post(f"/api/st/tournaments/{t['id']}/join").get_json()
    assert not r["me"]["checkedIn"]
    assert "öffnet" in _as(mm, "u1").post(f"/api/st/tournaments/{t['id']}/checkin").get_json()["error"]
    ca.post(f"/api/st/admin/tournaments/{t['id']}/start")          # nur 0 Eingecheckte -> abgesagt
    assert _sql(mm, "SELECT status FROM st_tournaments WHERE id = ?", t["id"])[0]["status"] == "cancelled"


def test_admin_joins_match_writes_and_decides_and_clips(mm):
    """Support-Ablauf: Problem gemeldet -> Admin tritt bei (Chat-Hinweis), schreibt, sieht Clips und entscheidet."""
    import io
    ca, cb, mid = _match_1v1(mm, "u1", "u2")
    ca.post(f"/api/st/match/{mid}/problem", json={"reason": "false"})
    # Clip als Beweis vom Spieler
    r = ca.post(f"/api/st/match/{mid}/clip", data={"file": (io.BytesIO(b"\x00\x00\x00\x18ftypmp42" + b"0" * 1000), "beweis.mp4")},
                content_type="multipart/form-data")
    assert r.status_code == 200, r.get_json()
    assert ca.post(f"/api/st/match/{mid}/clip", data={"file": (io.BytesIO(b"x"), "virus.exe")}, content_type="multipart/form-data").status_code == 400
    cid = _sql(mm, "SELECT id FROM st_clips WHERE match_id = ?", mid)[0]["id"]
    assert cb.get(f"/api/st/clip/{cid}").status_code == 200           # der Gegner sieht ihn
    _user(mm, "u9", "Fremd"); assert _as(mm, "u9").get(f"/api/st/clip/{cid}").status_code == 403
    # Spieler dürfen nicht zuschauen, der Admin schon -- mit Hinweis im Chat
    assert _as(mm, "u9").get(f"/api/st/watch/{mid}").status_code == 404
    adm = _as(mm, "admin_test_user")
    v = adm.get(f"/api/st/watch/{mid}?join=1").get_json()
    assert v["admin"] and any("Admin" in c["text"] for c in v["chat"] if c["kind"] == "support")
    adm.get(f"/api/st/watch/{mid}?join=1")                                # zweites Mal: kein doppelter Hinweis
    assert _sql(mm, "SELECT COUNT(*) c FROM st_chat WHERE match_id = ? AND kind = 'support' AND text LIKE '%beigetreten%'", mid)[0]["c"] == 1
    assert adm.post(f"/api/st/admin/match/{mid}/chat", json={"text": "Schickt mir bitte eure Clips"}).status_code == 200
    assert adm.post(f"/api/st/admin/match/{mid}/decide", json={"winner": "a", "note": "Clip zeigt den Sieg."}).status_code == 200
    m = _sql(mm, "SELECT status, how, winner FROM st_matches WHERE id = ?", mid)[0]
    assert m["status"] == "done" and m["how"] == "support"
    assert _sql(mm, "SELECT status FROM st_tickets WHERE match_id = ?", mid)[0]["status"] == "decided"
    # normale Spieler kommen an die Admin-Aktionen nicht ran
    assert ca.post(f"/api/st/admin/match/{mid}/decide", json={"winner": "a"}).status_code == 403


def test_admin_holders_distribution(mm):
    conn = mm.get_db()
    mm.st_credit(conn, "u1", 12.5, "admin"); mm.st_credit(conn, "u2", 0.7, "admin"); mm.st_credit(conn, "u3", 3.2, "admin")
    conn.commit(); conn.close()
    adm = _as(mm, "admin_test_user")
    d = adm.get("/api/st/admin/holders").get_json()
    assert d["holders"] == 3 and d["total"] == pytest.approx(16.4) and d["payable"] == 1
    assert sum(b["count"] for b in d["buckets"]) == 3
    i = next(b["i"] for b in d["buckets"] if b["count"] and b["label"].startswith("10"))
    p = adm.get(f"/api/st/admin/holders?b={i}").get_json()["people"]
    assert [x["name"] for x in p] == ["Rafi"] and p[0]["sources"]["admin"]["sum"] == pytest.approx(12.5)
    assert _as(mm, "u1").get("/api/st/admin/holders").status_code == 403


def test_tournament_same_round_losers_ranked_by_who_finished_first(mm):
    tid, users, admin = _tour(mm, 8)
    admin.post(f"/api/st/admin/tournaments/{tid}/start")
    _play_round(mm, tid)
    # Runde 1: das letzte Feld war zuerst fertig, das erste zuletzt
    slots = _sql(mm, "SELECT id, slot_no FROM st_tour_slots WHERE tournament_id = ? AND round_no = 1 ORDER BY slot_no", tid)
    for k, s in enumerate(reversed(slots)):
        _sql(mm, "UPDATE st_tour_slots SET done_at = ? WHERE id = ?", f"2026-12-31 12:0{k}:00", s["id"])
    for _ in range(4):
        _play_round(mm, tid)
    d = _as(mm, "tp0").get(f"/api/st/tournaments/{tid}").get_json()
    assert d["status"] == "done"
    losers = _sql(mm, "SELECT s.slot_no, e.place FROM st_tour_slots s JOIN st_tour_entries e ON e.tournament_id = s.tournament_id "
                      "AND e.id = CASE WHEN s.winner_entry = s.a_entry THEN s.b_entry ELSE s.a_entry END "
                      "WHERE s.tournament_id = ? AND s.round_no = 1 ORDER BY s.slot_no", tid)
    assert [x["place"] for x in losers] == [8, 7, 6, 5]


def test_tournament_draw_five_minutes_before_start(mm):
    from datetime import datetime, timedelta, timezone
    tid, users, admin = _tour(mm, 5)
    d = _as(mm, "tp0").get(f"/api/st/tournaments/{tid}").get_json()
    assert d["drawn"] is False and d["drawAt"]
    # 4 Minuten vor dem Start -> beim nächsten Takt wird ausgelost
    soon = (datetime.now(timezone.utc) + timedelta(minutes=4)).strftime("%Y-%m-%d %H:%M:%S")
    _sql(mm, "UPDATE st_tournaments SET starts_at = ? WHERE id = ?", soon, tid)
    d = _as(mm, "tp0").get(f"/api/st/tournaments/{tid}").get_json()
    assert d["drawn"] is True and d["status"] == "signup"
    seeds = [p["seed"] for p in d["players"]]
    assert seeds == [1, 2, 3, 4, 5]
    # jeder weiß, gegen wen er spielt; der Letzte hat Freilos
    titles = {r["user_id"]: r["title"] for r in _sql(mm, "SELECT user_id, title FROM notifications WHERE title LIKE '🎲 Ausgelost%' OR title LIKE '🏆 Freilos%'")}
    assert sum(1 for x in titles.values() if x.startswith("🎲")) == 4 and sum(1 for x in titles.values() if "Freilos" in x) == 1
    # nach der Auslosung: keine Anmeldung, kein Check-in, kein Abmelden mehr
    _user(mm, "late", "Spät"); _epic(mm, "late", "EpicLate")
    assert "ausgelost" in _as(mm, "late").post(f"/api/st/tournaments/{tid}/join").get_json()["error"]
    assert "Auslosung" in _as(mm, "tp0").post(f"/api/st/tournaments/{tid}/leave").get_json()["error"]
    # zum Start: Runde 1 genau wie ausgelost (1–2, 3–4, 5 Freilos)
    admin.post(f"/api/st/admin/tournaments/{tid}/start")
    d = _as(mm, "tp0").get(f"/api/st/tournaments/{tid}").get_json()
    r1 = d["rounds"][0]["slots"]
    pairs = [(s["a"]["seed"], s["b"]["seed"] if s["b"] else None) for s in r1]
    assert pairs == [(1, 2), (3, 4), (5, None)]


def test_referral_ladder_three_friends_extra_token(mm):
    for f in ("u3", "u4", "u5"):
        _sql(mm, "UPDATE users SET referred_by = 'u1' WHERE id = ?", f)
    for f, opp in (("u3", "u6"), ("u4", "u7"), ("u5", "u6")):
        ca, cb, mid = _match_1v1(mm, f, opp)
        _sql(mm, "UPDATE st_matches SET unlock_at = '2000-01-01 00:00:00' WHERE id = ?", mid)
        ca.post(f"/api/st/match/{mid}/report", json={"result": "win"})
        cb.post(f"/api/st/match/{mid}/report", json={"result": "loss"})
    rows = _sql(mm, "SELECT amount, ref FROM st_ledger WHERE user_id = 'u1' AND reason = 'referral' ORDER BY id")
    assert [r["amount"] for r in rows] == [0.5, 0.5, 0.5, 1.0] and rows[-1]["ref"] == "ladder3"
    assert _as(mm, "u1").get("/api/st/state").get_json()["me"]["referrals"] == 3


def test_season_moved_to_friday_and_first_rank_round_starts_at_launch(st, client, monkeypatch):
    import sqlite3 as _s
    import scrimtokens_matches as stm
    from datetime import datetime
    monkeypatch.delenv("ST_SEASON_START", raising=False)
    # Live-Stand: Online-Gang am 30.12. -> erste Saison-Woche erst ab Freitag 8.1.
    c = _s.connect(st.DB_PATH)
    c.execute("UPDATE st_config SET value = '2026-12-30' WHERE key = 'season_start'")
    c.execute("DELETE FROM st_config WHERE key = 'rank_start' OR key LIKE 'season_moved:%'")
    stm.move_season(c); stm.move_season(c)                      # zweimal: bleibt beim ersten Ergebnis
    c.commit()
    vals = dict(c.execute("SELECT key, value FROM st_config WHERE key IN ('season_start', 'rank_start')").fetchall())
    c.close()
    assert vals == {"season_start": "2027-01-08", "rank_start": "2026-12-30"}
    s = client.get("/api/st/season").get_json()
    if datetime.now() < datetime(2027, 1, 8):
        assert s["current"] is None and s["startsAt"].startswith("2027-01-07 23:00")
        assert len(s["weeks"]) == 4 and s["weeks"][0]["from"] == "2027-01-08" and s["weeks"][3]["to"] == "2027-02-04"
        assert s["criteria"]["minRank"] == "Bronze"
    r = client.get("/api/st/ranks").get_json()
    assert r["period"]["start"].startswith("2026-12-29 23:00")     # Rang-Runde 1 ab dem Online-Gang (Berlin 0 Uhr)
    assert r["period"]["end"].startswith("2027-03-04 23:00")       # Reset nach 8 Saison-Wochen: Fr 5.3.
    # ein anderes Startdatum wird nicht angefasst
    c = _s.connect(st.DB_PATH)
    c.execute("UPDATE st_config SET value = '2027-02-01' WHERE key = 'season_start'")
    c.execute("DELETE FROM st_config WHERE key LIKE 'season_moved:%'")
    stm.move_season(c); c.commit()
    assert c.execute("SELECT value FROM st_config WHERE key = 'season_start'").fetchone()[0] == "2027-02-01"
    c.close()



def test_prelaunch_blocks_search_for_players_but_not_admins(mm, monkeypatch):
    monkeypatch.setenv("ST_LAUNCH_AT", "2099-01-01 00:00:00")
    r = _as(mm, "u1").post("/api/st/queue", json={"mode": "1v1"}).get_json()
    assert r.get("code") == "prelaunch"
    assert _as(mm, "u1").get("/api/st/state").get_json()["info"]["launchAt"] == "2099-01-01 00:00:00"
    a = _as(mm, "admin_test_user").post("/api/st/queue", json={"mode": "1v1"}).get_json()
    assert a.get("code") != "prelaunch"
