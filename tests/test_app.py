"""
Automatisierte Tests für die wichtigsten Backend-Flows. Ergänzt (ersetzt nicht)
die manuellen Live-Prüfungen im Browser für alles, was echte OAuth-Logins,
Stripe-Zahlungen oder ein echtes Windows/Fortnite braucht.

Ausführen:
    cd /Users/rafi/scrimpass
    python3 -m pytest tests/ -v
"""
import hashlib
import io
import json
import re
import sqlite3
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

from conftest import login_as

FMT = "%Y-%m-%d %H:%M:%S"


def iso(offset: timedelta) -> str:
    return (datetime.now(timezone.utc) + offset).strftime(FMT)


def make_user(app_module, user_id, **fields):
    conn = sqlite3.connect(app_module.DB_PATH)
    if fields:
        cols = ", ".join(fields.keys())
        placeholders = ", ".join("?" for _ in fields)
        conn.execute(f"INSERT OR IGNORE INTO users (id, {cols}) VALUES (?, {placeholders})",
                     (user_id, *fields.values()))
    else:
        conn.execute("INSERT OR IGNORE INTO users (id) VALUES (?)", (user_id,))
    conn.commit()
    conn.close()


def make_round(app_module, **overrides):
    defaults = dict(
        mode="Solo Battle Royale", region="EU", starts_at=iso(timedelta(minutes=30)),
        max_players=100, entry_fee=2, status="open", team_size=1, min_players=1,
    )
    defaults.update(overrides)
    conn = sqlite3.connect(app_module.DB_PATH)
    cur = conn.execute(
        "INSERT INTO scrim_rounds (mode, region, starts_at, max_players, entry_fee, status, team_size, min_players) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (defaults["mode"], defaults["region"], defaults["starts_at"], defaults["max_players"],
         defaults["entry_fee"], defaults["status"], defaults["team_size"], defaults["min_players"]),
    )
    round_id = cur.lastrowid
    conn.commit()
    conn.close()
    return round_id


def db_one(app_module, query, *args):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute(query, args).fetchone()
    conn.close()
    return row


def _admin_cancel(app_module, rid, reason=None):
    admin = app_module.app.test_client()
    login_as(admin, "admin_test_user")
    res = admin.post(f"/api/admin/matches/{rid}/cancel", json={"reason": reason} if reason else {})
    assert res.status_code == 200, res.get_json()
    return res.get_json()



# ---------------------------------------------------------------------------
# Gast-Zugriff: Browsen ohne Login erlaubt, Aktionen verlangen Anmeldung.
# ---------------------------------------------------------------------------

def test_guest_can_browse_matches(app_module, client):
    make_round(app_module)
    res = client.get("/api/matches")
    assert res.status_code == 200
    assert res.get_json()["matches"][0]["joined"] is False


def test_guest_cannot_join_match(app_module, client):
    round_id = make_round(app_module)
    res = client.post(f"/api/matches/{round_id}/join")
    assert res.status_code == 401


def test_matches_default_only_lists_open_rounds(app_module, client):
    open_round = make_round(app_module, status="open")
    make_round(app_module, status="completed")
    make_round(app_module, status="cancelled")
    res = client.get("/api/matches")
    assert res.status_code == 200
    ids = [m["id"] for m in res.get_json()["matches"]]
    assert ids == [open_round]


def test_matches_status_completed_only_lists_completed_rounds(app_module, client):
    make_round(app_module, status="open")
    make_round(app_module, status="cancelled")
    completed_round = make_round(app_module, status="completed")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET completed_at = ? WHERE id = ?", (iso(timedelta(hours=-25)), completed_round))
    conn.commit()
    conn.close()
    res = client.get("/api/matches?status=completed")
    assert res.status_code == 200
    matches = res.get_json()["matches"]
    assert [m["id"] for m in matches] == [completed_round]
    assert matches[0]["status"] == "completed"
    assert matches[0]["completedAt"] is not None


def test_matches_status_completed_ordered_newest_first(app_module, client):
    older = make_round(app_module, status="completed")
    newer = make_round(app_module, status="completed")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET completed_at = ? WHERE id = ?", (iso(timedelta(hours=-25, minutes=-30)), older))
    conn.execute("UPDATE scrim_rounds SET completed_at = ? WHERE id = ?", (iso(timedelta(hours=-25)), newer))
    conn.commit()
    conn.close()
    res = client.get("/api/matches?status=completed")
    ids = [m["id"] for m in res.get_json()["matches"]]
    assert ids == [newer, older]


def test_matches_invalid_status_falls_back_to_open(app_module, client):
    open_round = make_round(app_module, status="open")
    make_round(app_module, status="completed")
    res = client.get("/api/matches?status=bogus")
    assert res.status_code == 200
    ids = [m["id"] for m in res.get_json()["matches"]]
    assert ids == [open_round]


def test_matches_my_entry_paid_reflects_free_join(app_module, client):
    make_user(app_module, "mep_free", credits=0)
    link_epic(app_module, "mep_free", "2" * 32)
    round_id = make_round(app_module, entry_fee=5)
    login_as(client, "mep_free")
    client.post(f"/api/matches/{round_id}/join")
    res = client.get("/api/matches")
    match = next(m for m in res.get_json()["matches"] if m["id"] == round_id)
    assert match["myEntryPaid"] is False


def test_matches_my_entry_paid_reflects_paid_join(app_module, client):
    make_user(app_module, "mep_paid", credits=10)
    link_epic(app_module, "mep_paid", "3" * 32)
    round_id = make_round(app_module, entry_fee=5)
    login_as(client, "mep_paid")
    client.post(f"/api/matches/{round_id}/join")
    res = client.get("/api/matches")
    match = next(m for m in res.get_json()["matches"] if m["id"] == round_id)
    assert match["myEntryPaid"] is True


def test_matches_my_entry_paid_null_when_not_joined(app_module, client):
    round_id = make_round(app_module, entry_fee=5)
    res = client.get("/api/matches")
    match = next(m for m in res.get_json()["matches"] if m["id"] == round_id)
    assert match["myEntryPaid"] is None


def test_root_serves_without_login(client):
    # / darf niemanden mehr zu /login zwingen (per früherer Aufgabe in dieser Session).
    res = client.get("/")
    assert res.status_code == 200


# ---------------------------------------------------------------------------
# Beitreten, Mindestteilnehmer, automatische Stornierung + Rückerstattung.
# ---------------------------------------------------------------------------

def test_join_match_deducts_credits(app_module, client):
    make_user(app_module, "u1", credits=10)
    link_epic(app_module, "u1", "1" * 32)
    round_id = make_round(app_module, entry_fee=3)
    login_as(client, "u1")
    res = client.post(f"/api/matches/{round_id}/join")
    assert res.status_code == 200
    assert db_one(app_module, "SELECT credits FROM users WHERE id='u1'")["credits"] == 7
    assert db_one(app_module, "SELECT status FROM scrim_participants WHERE round_id=? AND user_id='u1'", round_id)


def test_join_match_insufficient_credits_is_free_join(app_module, client):
    # Zu wenig Credits blockiert den Beitritt nicht — es wird ein "Free-Join"
    # ohne Teilnahmegebühr (entry_paid=0), die Credits bleiben unangetastet.
    make_user(app_module, "u1", credits=1)
    link_epic(app_module, "u1", "1" * 32)
    round_id = make_round(app_module, entry_fee=5)
    login_as(client, "u1")
    res = client.post(f"/api/matches/{round_id}/join")
    assert res.status_code == 200
    assert res.get_json()["entryPaid"] is False
    assert db_one(app_module, "SELECT credits FROM users WHERE id='u1'")["credits"] == 1


def test_free_join_can_upgrade_to_paid_entry(app_module, client):
    make_user(app_module, "up1", credits=0)
    link_epic(app_module, "up1", "4" * 32)
    round_id = make_round(app_module, entry_fee=3)
    login_as(client, "up1")
    client.post(f"/api/matches/{round_id}/join")
    # Noch zu wenig Tokens: Upgrade wird abgelehnt, nichts ändert sich.
    res = client.post(f"/api/matches/{round_id}/upgrade-entry")
    assert res.status_code == 400 and res.get_json()["code"] == "not_enough_credits"
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE users SET credits = 5 WHERE id = 'up1'")
    conn.commit(); conn.close()
    res = client.post(f"/api/matches/{round_id}/upgrade-entry")
    assert res.status_code == 200 and res.get_json()["credits"] == 2
    assert db_one(app_module, "SELECT entry_paid FROM scrim_participants WHERE round_id=? AND user_id='up1'", round_id)["entry_paid"] == 1
    assert client.get(f"/api/matches/{round_id}").get_json()["match"]["myEntryPaid"] is True
    # Doppelt bezahlen geht nicht.
    assert client.post(f"/api/matches/{round_id}/upgrade-entry").status_code == 400


def test_free_join_can_leave_before_start_but_paid_cannot(app_module, client):
    make_user(app_module, "lv1", credits=0)
    link_epic(app_module, "lv1", "5" * 32)
    round_id = make_round(app_module, entry_fee=3)
    login_as(client, "lv1")
    client.post(f"/api/matches/{round_id}/join")
    assert client.post(f"/api/matches/{round_id}/leave").status_code == 200
    assert db_one(app_module, "SELECT 1 AS x FROM scrim_participants WHERE round_id=? AND user_id='lv1'", round_id) is None

    make_user(app_module, "lv2", credits=10)
    link_epic(app_module, "lv2", "6" * 32)
    login_as(client, "lv2")
    client.post(f"/api/matches/{round_id}/join")
    # Mit Tokens beigetreten: Abmelden geht jetzt auch -- die Tokens kommen zurück
    assert client.post(f"/api/matches/{round_id}/leave").status_code == 200
    assert db_one(app_module, "SELECT credits FROM users WHERE id='lv2'")["credits"] == 10


def test_zero_fee_entry_can_leave_without_refund_but_not_upgrade(app_module, client):
    make_user(app_module, "zf1", credits=10)
    link_epic(app_module, "zf1", "8" * 32)
    round_id = make_round(app_module, entry_fee=0)
    login_as(client, "zf1")
    client.post(f"/api/matches/{round_id}/join")
    assert db_one(app_module, "SELECT entry_paid FROM scrim_participants WHERE round_id=? AND user_id='zf1'", round_id)["entry_paid"] == 1
    # Nichts aufzuwerten, aber abmelden geht — die Tokens bleiben, wie sie sind.
    assert client.post(f"/api/matches/{round_id}/upgrade-entry").status_code == 400
    assert client.post(f"/api/matches/{round_id}/leave").status_code == 200
    assert db_one(app_module, "SELECT 1 AS x FROM scrim_participants WHERE round_id=? AND user_id='zf1'", round_id) is None
    assert db_one(app_module, "SELECT credits FROM users WHERE id='zf1'")["credits"] == 10


def test_free_join_change_blocked_after_round_started(app_module, client):
    make_user(app_module, "st1", credits=10)
    link_epic(app_module, "st1", "7" * 32)
    round_id = make_round(app_module, entry_fee=20, starts_at=iso(timedelta(minutes=30)))
    login_as(client, "st1")
    client.post(f"/api/matches/{round_id}/join")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ?, entry_fee = 3 WHERE id = ?", (iso(timedelta(minutes=-1)), round_id))
    conn.commit(); conn.close()
    assert client.post(f"/api/matches/{round_id}/upgrade-entry").status_code == 400
    assert client.post(f"/api/matches/{round_id}/leave").status_code == 400


def test_join_match_requires_linked_epic_account(app_module, client):
    make_user(app_module, "u_noepic", credits=10)
    round_id = make_round(app_module, entry_fee=0)
    login_as(client, "u_noepic")
    res = client.post(f"/api/matches/{round_id}/join")
    assert res.status_code == 400
    data = res.get_json()
    assert "Epic" in data["error"]
    assert data["code"] == "epic_not_linked"
    assert not db_one(app_module, "SELECT 1 FROM scrim_participants WHERE round_id=? AND user_id='u_noepic'", round_id)


def test_join_match_free_join_ignores_free_credits_balance(app_module, client):
    """Gratis-Kredite zählen NICHT für die Teilnahmegebühr -- nur
    auszahlungsfähige "credits". Wer genug free_credits, aber nicht genug
    credits hat, bekommt trotzdem einen Free-Join."""
    make_user(app_module, "u_free", credits=0)
    link_epic(app_module, "u_free", "1" * 32)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE users SET free_credits = 100 WHERE id='u_free'")
    conn.commit()
    conn.close()
    round_id = make_round(app_module, entry_fee=5)
    login_as(client, "u_free")
    res = client.post(f"/api/matches/{round_id}/join")
    assert res.status_code == 200
    data = res.get_json()
    assert data["entryPaid"] is False
    assert data["freeCredits"] == 100  # unangetastet
    row = db_one(app_module, "SELECT entry_paid FROM scrim_participants WHERE round_id=? AND user_id='u_free'", round_id)
    assert row["entry_paid"] == 0


# ---------------------------------------------------------------------------
# Zwei Kredit-Arten: auszahlungsfähige "credits" (bezahlte Teilnahme) vs.
# nicht auszahlungsfähige "free_credits" (Free-Join-Gewinne).
# ---------------------------------------------------------------------------

def test_paid_round_win_credits_go_to_paid_pool(app_module, client):
    make_user(app_module, "wp1", credits=10)
    round_id = make_round(app_module, entry_fee=0, min_players=1)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'wp1', 'accepted', 1)", (round_id,))
    conn.commit()
    conn.close()

    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{round_id}/results", json={"placements": [{"userId": "wp1", "placement": 1}]})
    assert res.status_code == 200

    row = db_one(app_module, "SELECT credits, free_credits FROM users WHERE id='wp1'")
    assert row["credits"] == 10 + app_module.PRIZE_BREAKDOWN[1]
    assert row["free_credits"] == 0


def test_free_join_round_win_credits_go_to_free_pool(app_module, client):
    make_user(app_module, "wf1", credits=0)
    round_id = make_round(app_module, entry_fee=0, min_players=1)
    conn = sqlite3.connect(app_module.DB_PATH)
    # entry_paid=0: dieser Teilnehmer ist per Free-Join dabei (z.B. weil er
    # zum Beitrittszeitpunkt nicht genug auszahlungsfähige Credits hatte).
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'wf1', 'accepted', 0)", (round_id,))
    conn.commit()
    conn.close()

    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{round_id}/results", json={"placements": [{"userId": "wf1", "placement": 1}]})
    assert res.status_code == 200

    row = db_one(app_module, "SELECT credits, free_credits FROM users WHERE id='wf1'")
    assert row["credits"] == 0
    assert row["free_credits"] == app_module.PRIZE_BREAKDOWN[1]


def test_shop_redeem_spends_free_credits_before_paid_credits(app_module, client):
    """Snipes gibt es nicht mehr: der Shop verkauft keinen Snipe, die Tokens bleiben unberührt."""
    make_user(app_module, "sr1", credits=10)
    login_as(client, "sr1")
    res = client.post("/api/shop/redeem", json={"item": "Snipe"})
    assert res.status_code == 400
    assert db_one(app_module, "SELECT credits FROM users WHERE id='sr1'")["credits"] == 10


def test_shop_convert_is_gone_tokens_stay(app_module, client):
    """Ein separates Guthaben gibt es nicht mehr -- Tokens lassen sich nicht mehr in Guthaben tauschen."""
    make_user(app_module, "sc1", credits=15)
    login_as(client, "sc1")
    res = client.post("/api/shop/convert", json={"amount": 10})
    assert res.status_code == 410 and res.get_json()["code"] == "tokens_only"
    row = db_one(app_module, "SELECT credits, guthaben_cents FROM users WHERE id='sc1'")
    assert row["credits"] == 15 and row["guthaben_cents"] == 0


def test_guthaben_buy_is_gone(app_module, client):
    """Masterclass-Pläne gibt es nur noch per Kartenzahlung -- nicht mit Tokens/Guthaben."""
    make_user(app_module, "sc2", credits=50)
    login_as(client, "sc2")
    assert client.post("/api/guthaben/buy", json={"offer": "Kleines Angebot", "waiverConsent": True}).status_code == 410
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM user_plans WHERE user_id='sc2'")["c"] == 0
    assert db_one(app_module, "SELECT credits FROM users WHERE id='sc2'")["credits"] == 50


def test_plan_expiry_no_longer_auto_converts_credits(app_module, client):
    """settle_expired_plan_if_needed wurde entfernt -- ein abgelaufener Plan
    darf Credits nicht mehr automatisch in Guthaben umwandeln, das
    entscheidet jetzt allein die Kredit-Art."""
    make_user(app_module, "pe1", credits=20, guthaben_cents=0)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute(
        "INSERT INTO user_plans (user_id, plan_key, expires_at) VALUES ('pe1', 'Kleines Angebot', ?)",
        (iso(timedelta(minutes=-5)),),
    )
    conn.commit()
    conn.close()

    login_as(client, "pe1")
    client.get("/api/profile")  # jeder Request löste früher settle_expired_plan_if_needed aus
    row = db_one(app_module, "SELECT credits, guthaben_cents FROM users WHERE id='pe1'")
    assert row["credits"] == 20
    assert row["guthaben_cents"] == 0


# ---------------------------------------------------------------------------
# Match-Verlauf: nur wirklich gespielte (= abgeschlossene) Runden, Sieg/
# Niederlage anhand von tatsächlich gewonnenem Preisgeld.
# ---------------------------------------------------------------------------

def test_match_history_only_lists_completed_rounds(app_module, client):
    make_user(app_module, "mh1", credits=0)
    open_round = make_round(app_module, entry_fee=0, status="open")
    cancelled_round = make_round(app_module, entry_fee=0, status="cancelled")
    completed_round = make_round(app_module, entry_fee=0, status="completed")
    conn = sqlite3.connect(app_module.DB_PATH)
    for rid in (open_round, cancelled_round, completed_round):
        conn.execute(
            "INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement, credits_won) "
            "VALUES (?, 'mh1', 'accepted', 1, 1, 50)",
            (rid,),
        )
    conn.commit()
    conn.close()

    login_as(client, "mh1")
    res = client.get("/api/match-history")
    assert res.status_code == 200
    matches = res.get_json()["matches"]
    assert len(matches) == 1
    assert matches[0]["roundId"] == completed_round


def test_match_history_win_loss_and_fields(app_module, client):
    make_user(app_module, "mh2", credits=0)
    win_round = make_round(app_module, mode="Solo Battle Royale", team_size=1, entry_fee=2, status="completed")
    loss_round = make_round(app_module, mode="Duo Battle Royale", team_size=2, entry_fee=0, status="completed")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute(
        "INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement, credits_won) "
        "VALUES (?, 'mh2', 'accepted', 1, 1, 50)",
        (win_round,),
    )
    # Niederlage: Platz belegt, aber kein Preisgeld gewonnen (außerhalb Top 10).
    conn.execute(
        "INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement, credits_won) "
        "VALUES (?, 'mh2', 'accepted', 0, 45, 0)",
        (loss_round,),
    )
    conn.commit()
    conn.close()

    login_as(client, "mh2")
    matches = {m["roundId"]: m for m in client.get("/api/match-history").get_json()["matches"]}
    assert matches[win_round]["win"] is True
    assert matches[win_round]["creditsWon"] == 50
    assert matches[win_round]["mode"] == "Solo Battle Royale"
    assert matches[win_round]["teamSize"] == 1
    assert matches[loss_round]["win"] is False
    assert matches[loss_round]["creditsWon"] == 0
    assert matches[loss_round]["placement"] == 45


def test_match_history_requires_login(client):
    res = client.get("/api/match-history")
    assert res.status_code == 401


# ---------------------------------------------------------------------------
# /api/stats: echte Statistiken fürs Statistik-Fenster (Avatar-Menü), ersetzt
# die frühere hartcodierte Demo-Anzeige.
# ---------------------------------------------------------------------------

def make_completed_round_for(app_module, user_id, *, placement, credits_won, entry_paid, entry_fee, completed_at):
    round_id = make_round(app_module, entry_fee=entry_fee, status="completed")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute(
        "INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement, credits_won) "
        "VALUES (?, ?, 'accepted', ?, ?, ?)",
        (round_id, user_id, 1 if entry_paid else 0, placement, credits_won),
    )
    conn.execute("UPDATE scrim_rounds SET completed_at = ? WHERE id = ?", (completed_at, round_id))
    conn.commit()
    conn.close()
    return round_id


def test_stats_empty_when_no_matches(app_module, client):
    make_user(app_module, "stats_empty")
    login_as(client, "stats_empty")
    data = client.get("/api/stats").get_json()
    assert data["matchesTotal"] == 0
    assert data["wins"] == 0
    assert data["losses"] == 0
    assert data["winRatePct"] == 0.0
    assert data["bestStreak"] == 0
    assert data["currentStreak"] == 0
    assert data["netProfit"] == 0
    assert data["rank"] is None


def test_stats_computes_wins_losses_and_streak(app_module, client):
    make_user(app_module, "stats1")
    # Reihenfolge (älteste zuerst): Sieg, Sieg, Niederlage, Sieg -> beste Serie 2, aktuelle Serie 1.
    make_completed_round_for(app_module, "stats1", placement=1, credits_won=50, entry_paid=1, entry_fee=2, completed_at=iso(timedelta(days=-4)))
    make_completed_round_for(app_module, "stats1", placement=2, credits_won=30, entry_paid=1, entry_fee=2, completed_at=iso(timedelta(days=-3)))
    make_completed_round_for(app_module, "stats1", placement=45, credits_won=0, entry_paid=0, entry_fee=2, completed_at=iso(timedelta(days=-2)))
    make_completed_round_for(app_module, "stats1", placement=3, credits_won=20, entry_paid=1, entry_fee=2, completed_at=iso(timedelta(days=-1)))

    login_as(client, "stats1")
    data = client.get("/api/stats").get_json()
    assert data["matchesTotal"] == 4
    assert data["wins"] == 3
    assert data["losses"] == 1
    assert data["winRatePct"] == 75.0
    assert data["bestStreak"] == 2
    assert data["currentStreak"] == 1
    assert data["roundWins"] == 1
    # Gewonnen: 50+30+0+20=100, eingesetzt (nur bei entry_paid): 2+2+2=6.
    assert data["totalWon"] == 100
    assert data["totalStaked"] == 6
    assert data["netProfit"] == 94
    assert data["paidWinnings"] == 100  # alle Siege waren entry_paid=1 außer der Niederlage (0 Credits)


def test_stats_rank_relative_to_other_players(app_module, client):
    make_user(app_module, "stats_low")
    make_user(app_module, "stats_high")
    make_completed_round_for(app_module, "stats_low", placement=10, credits_won=5, entry_paid=1, entry_fee=2, completed_at=iso(timedelta(days=-1)))
    make_completed_round_for(app_module, "stats_high", placement=1, credits_won=50, entry_paid=1, entry_fee=2, completed_at=iso(timedelta(days=-1)))

    login_as(client, "stats_low")
    low_data = client.get("/api/stats").get_json()
    login_as(client, "stats_high")
    high_data = client.get("/api/stats").get_json()

    assert high_data["rank"] == 1
    assert low_data["rank"] == 2
    assert low_data["totalRankedPlayers"] == 2


def test_stats_requires_login(client):
    res = client.get("/api/stats")
    assert res.status_code == 401


def test_underfilled_round_is_held_not_cancelled_and_refunds_on_manual_cancel(app_module, client):
    make_user(app_module, "u1", credits=10)
    # Startzeit in der Vergangenheit + hoher min_players -> beim nächsten
    # authentifizierten Request greift settle_expired_rounds_if_needed.
    round_id = make_round(app_module, starts_at=iso(-timedelta(minutes=5)), min_players=65, status="open")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'u1', 'accepted', 1)", (round_id,))
    conn.execute("UPDATE users SET credits = credits - 2 WHERE id='u1'")
    conn.execute("INSERT INTO credit_transactions (user_id, amount, reason, meta) VALUES ('u1', -2, 'match_entry', ?)", (str(round_id),))
    conn.commit()
    conn.close()

    login_as(client, "u1")
    assert client.get("/api/profile").status_code == 200   # jeder eingeloggte Request löst die Prüfung aus
    row = db_one(app_module, "SELECT status, held_reason FROM scrim_rounds WHERE id=?", round_id)
    assert row["status"] == "open" and row["held_reason"] == "few"            # nicht storniert, nur aufgeschoben
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=?", round_id)["c"] == 1
    assert db_one(app_module, "SELECT credits FROM users WHERE id='u1'")["credits"] == 8
    m = next(m for m in client.get("/api/matches").get_json()["matches"] if m["id"] == round_id)
    assert m["phase"] == "held" and "nicht genug Spieler" in m["heldReason"]
    notes = db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='u1' AND title LIKE '%Beginn aufgeschoben%'")["c"]
    client.get("/api/profile")
    assert notes == 1 and db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='u1' AND title LIKE '%Beginn aufgeschoben%'")["c"] == 1
    _admin_cancel(app_module, round_id)                      # der Veranstalter entscheidet
    assert db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", round_id)["status"] == "cancelled"
    assert db_one(app_module, "SELECT credits FROM users WHERE id='u1'")["credits"] == 10  # zurückerstattet


# ---------------------------------------------------------------------------
# Bann-Kaskade: Platzierungen rücken nach, Preisgeld wird neu verteilt.
# ---------------------------------------------------------------------------

def test_ban_cascades_prize_reshuffle(app_module, client):
    round_id = make_round(app_module, status="completed")
    conn = sqlite3.connect(app_module.DB_PATH)
    for i, uid in enumerate(["p1", "p2", "p3", "p4"], start=1):
        conn.execute("INSERT OR IGNORE INTO users (id, credits) VALUES (?, 0)", (uid,))
        credits = app_module.PRIZE_BREAKDOWN.get(i, 0)
        conn.execute(
            "INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement, credits_won) "
            "VALUES (?, ?, 'accepted', 1, ?, ?)",
            (round_id, uid, i, credits),
        )
        if credits:
            conn.execute("UPDATE users SET credits = credits + ? WHERE id=?", (credits, uid))
    conn.commit()
    conn.close()

    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/users/p1/ban", json={"roundId": round_id, "reason": "Cheating"})
    assert res.status_code == 200

    assert db_one(app_module, "SELECT banned FROM users WHERE id='p1'")["banned"] == 1
    p1 = db_one(app_module, "SELECT placement, credits_won FROM scrim_participants WHERE round_id=? AND user_id='p1'", round_id)
    assert p1["placement"] is None
    for uid, expected_place in [("p2", 1), ("p3", 2), ("p4", 3)]:
        row = db_one(app_module, "SELECT placement, credits_won FROM scrim_participants WHERE round_id=? AND user_id=?", round_id, uid)
        assert row["placement"] == expected_place
        assert row["credits_won"] == app_module.PRIZE_BREAKDOWN.get(expected_place, 0)


# ---------------------------------------------------------------------------
# Teams: erstellen, einladen, annehmen, Mitglied entfernen.
# ---------------------------------------------------------------------------

def test_team_lifecycle(app_module, client):
    make_user(app_module, "owner1", username="OwnerOne")
    make_user(app_module, "member1", username="MemberOne")

    login_as(client, "owner1")
    res = client.post("/api/teams", json={"name": "Testteam", "icon": "🛡️", "size": 2})
    assert res.status_code == 200
    team_id = res.get_json()["team"]["id"]

    res = client.post(f"/api/teams/{team_id}/invite", json={"username": "MemberOne"})
    assert res.status_code == 200
    invite_id = db_one(app_module, "SELECT id FROM team_invites WHERE team_id=?", team_id)["id"]

    login_as(client, "member1")
    res = client.post(f"/api/invites/{invite_id}/accept")
    assert res.status_code == 200
    assert db_one(app_module, "SELECT 1 FROM team_members WHERE team_id=? AND user_id='member1'", team_id)

    # Nicht-Owner darf niemanden entfernen.
    res = client.delete(f"/api/teams/{team_id}/members/member1")
    assert res.status_code == 403

    login_as(client, "owner1")
    res = client.delete(f"/api/teams/{team_id}/members/owner1")  # sich selbst -> verboten
    assert res.status_code == 400
    res = client.delete(f"/api/teams/{team_id}/members/member1")
    assert res.status_code == 200
    assert not db_one(app_module, "SELECT 1 FROM team_members WHERE team_id=? AND user_id='member1'", team_id)


# ---------------------------------------------------------------------------
# SP-Client: Pairing, Aktivierungspflicht vor Rundenstart, Ergebnis-Meldung.
# ---------------------------------------------------------------------------

def test_client_info_reports_latest_version(app_module, client):
    """Der laufende Client prüft darüber (ohne Auth, siehe api_client_info),
    ob er veraltet ist, und benachrichtigt sich sonst selbst über sein
    Tray-Icon -- kein Login nötig, muss also auch für Gäste funktionieren."""
    res = client.get("/api/client/info")
    assert res.status_code == 200
    assert res.get_json()["latestVersion"] == app_module.CLIENT_LATEST_VERSION


def test_client_pairing_and_report_flow(app_module, client):
    # /client/download verlangt eine (irgendeine) Datei an CLIENT_EXE_PATH — der
    # Inhalt ist für den Pairing-Code im Dateinamen irrelevant, nur die Existenz zählt.
    app_module.CLIENT_EXE_PATH.parent.mkdir(parents=True, exist_ok=True)
    app_module.CLIENT_EXE_PATH.write_bytes(b"dummy")

    make_user(app_module, "cu1", credits=0)

    link_epic(app_module, "cu1", "c1" + "0" * 30)
    # Knapp innerhalb von CLIENT_MATCH_EARLIEST (2 Min.), damit die sofort
    # folgende Meldung nicht am Zeitfenster-Check scheitert.
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=1)), entry_fee=0)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'cu1', 'accepted', 1)", (round_id,))
    conn.commit()
    conn.close()

    login_as(client, "cu1")
    res = client.get("/client/download")
    assert res.status_code == 200
    disposition = res.headers["Content-Disposition"]
    match = re.search(r"_([A-HJ-NP-Z2-9]{16})_", disposition)
    assert match, disposition
    code = match.group(1)

    guest = app_module.app.test_client()  # der Client hat keine eigene Web-Session
    res = guest.post("/api/client/pair/exchange", json={"code": code, "label": "Test-PC"})
    assert res.status_code == 200
    token = res.get_json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Melden vor der Aktivierung ist nicht erlaubt.
    res = guest.post(f"/api/client/matches/{round_id}/report", json={"placement": 3}, headers=headers)
    assert res.status_code == 400

    res = guest.post(f"/api/client/matches/{round_id}/activate", headers=headers)
    assert res.status_code == 200

    res = guest.post(f"/api/client/matches/{round_id}/report", json={"placement": 3}, headers=headers)
    assert res.status_code == 200
    row = db_one(app_module, "SELECT placement, auto_reported, credits_won FROM scrim_participants WHERE round_id=? AND user_id='cu1'", round_id)
    assert row["placement"] == 3
    assert row["auto_reported"] == 1
    # Credits gibt's erst, wenn der Admin abschließt — nicht sofort bei der Meldung.
    assert row["credits_won"] in (None, 0)

    # Zweite Meldung für dieselbe Runde wird abgelehnt.
    res = guest.post(f"/api/client/matches/{round_id}/report", json={"placement": 1}, headers=headers)
    assert res.status_code == 409

    # Getrenntes Konto: Token danach ungültig.
    login_as(client, "cu1")
    token_id = db_one(app_module, "SELECT id FROM client_tokens WHERE user_id='cu1'")["id"]
    res = client.delete(f"/api/client/tokens/{token_id}")
    assert res.status_code == 200
    res = guest.get("/api/client/matches", headers=headers)
    assert res.status_code == 401


def test_client_report_propagates_placement_to_teammate(app_module, client):
    """Bei Duo/Trio wird ein Team immer gemeinsam eliminiert -- reicht also,
    wenn EIN Mitglied seinen Client aktiviert und meldet, gilt das
    automatisch fürs ganze Team, auch für einen Teamkollegen, der selbst nie
    aktiviert hat."""
    app_module.CLIENT_EXE_PATH.parent.mkdir(parents=True, exist_ok=True)
    app_module.CLIENT_EXE_PATH.write_bytes(b"dummy")
    make_user(app_module, "tm_reporter", credits=0)
    link_epic(app_module, "tm_reporter", "c2" + "0" * 30)
    make_user(app_module, "tm_mate", credits=0)
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=1)), entry_fee=0, team_size=2)
    conn = sqlite3.connect(app_module.DB_PATH)
    team_id = conn.execute("INSERT INTO teams (name, owner_id, size) VALUES ('Team TM', 'tm_reporter', 2)").lastrowid
    conn.execute(
        "INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, team_id) VALUES (?, 'tm_reporter', 'accepted', 1, ?)",
        (round_id, team_id),
    )
    conn.execute(
        "INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, team_id) VALUES (?, 'tm_mate', 'accepted', 1, ?)",
        (round_id, team_id),
    )
    conn.commit()
    conn.close()

    login_as(client, "tm_reporter")
    res = client.get("/client/download")
    code = re.search(r"_([A-HJ-NP-Z2-9]{16})_", res.headers["Content-Disposition"]).group(1)
    guest = app_module.app.test_client()
    token = guest.post("/api/client/pair/exchange", json={"code": code, "label": "Test-PC"}).get_json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    guest.post(f"/api/client/matches/{round_id}/activate", headers=headers)

    res = guest.post(f"/api/client/matches/{round_id}/report", json={"placement": 7}, headers=headers)
    assert res.status_code == 200

    reporter = db_one(app_module, "SELECT placement, auto_reported FROM scrim_participants WHERE round_id=? AND user_id='tm_reporter'", round_id)
    assert reporter["placement"] == 7
    assert reporter["auto_reported"] == 1
    mate = db_one(app_module, "SELECT placement, auto_reported FROM scrim_participants WHERE round_id=? AND user_id='tm_mate'", round_id)
    assert mate["placement"] == 7
    assert mate["auto_reported"] == 1


def test_client_report_does_not_overwrite_teammates_existing_placement(app_module, client):
    app_module.CLIENT_EXE_PATH.parent.mkdir(parents=True, exist_ok=True)
    app_module.CLIENT_EXE_PATH.write_bytes(b"dummy")
    make_user(app_module, "tm2_reporter", credits=0)
    make_user(app_module, "tm2_mate", credits=0)
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=1)), entry_fee=0, team_size=2)
    conn = sqlite3.connect(app_module.DB_PATH)
    team_id = conn.execute("INSERT INTO teams (name, owner_id, size) VALUES ('Team TM2', 'tm2_reporter', 2)").lastrowid
    conn.execute(
        "INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, team_id) VALUES (?, 'tm2_reporter', 'accepted', 1, ?)",
        (round_id, team_id),
    )
    # Teamkollege hat schon eine (z.B. vom Admin von Hand eingetragene) Platzierung.
    conn.execute(
        "INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, team_id, placement) VALUES (?, 'tm2_mate', 'accepted', 1, ?, 3)",
        (round_id, team_id),
    )
    conn.commit()
    conn.close()

    login_as(client, "tm2_reporter")
    res = client.get("/client/download")
    code = re.search(r"_([A-HJ-NP-Z2-9]{16})_", res.headers["Content-Disposition"]).group(1)
    guest = app_module.app.test_client()
    token = guest.post("/api/client/pair/exchange", json={"code": code, "label": "Test-PC"}).get_json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    guest.post(f"/api/client/matches/{round_id}/activate", headers=headers)
    guest.post(f"/api/client/matches/{round_id}/report", json={"placement": 9}, headers=headers)

    # Teamkollegen-Platzierung bleibt unverändert bei 3.
    mate = db_one(app_module, "SELECT placement FROM scrim_participants WHERE round_id=? AND user_id='tm2_mate'", round_id)
    assert mate["placement"] == 3


# ---------------------------------------------------------------------------
# Match-Code (manuelle Beitrittsart) & Herleitung fehlender Platzierungen.
# ---------------------------------------------------------------------------

def test_match_code_only_visible_to_accepted_participants(app_module, client):
    # Start in 1 Minute: der Schlüssel ist schon freigegeben (2 Minuten vorher)
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=1)), entry_fee=0)
    make_user(app_module, "mc_joined")
    make_user(app_module, "mc_pending")
    make_user(app_module, "mc_outsider")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'mc_joined', 'accepted', 1)", (round_id,))
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'mc_pending', 'pending', 0)", (round_id,))
    conn.commit()
    conn.close()

    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{round_id}/code", json={"code": "1234-5678-9876"})
    assert res.status_code == 200
    assert db_one(app_module, "SELECT match_code FROM scrim_rounds WHERE id=?", round_id)["match_code"] == "1234-5678-9876"

    login_as(client, "mc_joined")
    assert client.get(f"/api/matches/{round_id}").get_json()["match"]["matchCode"] == "1234-5678-9876"

    login_as(client, "mc_pending")
    assert client.get(f"/api/matches/{round_id}").get_json()["match"]["matchCode"] is None

    login_as(client, "mc_outsider")
    assert client.get(f"/api/matches/{round_id}").get_json()["match"]["matchCode"] is None

    guest = app_module.app.test_client()
    assert guest.get(f"/api/matches/{round_id}").get_json()["match"]["matchCode"] is None


def test_missing_placement_inferred_when_exactly_one_gap(app_module, client):
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0, max_players=4, min_players=1)
    for uid in ("ip1", "ip2", "ip3", "ip4"):
        make_user(app_module, uid)

    conn = sqlite3.connect(app_module.DB_PATH)
    for uid, placement in [("ip1", 1), ("ip2", 3), ("ip3", 4)]:
        conn.execute(
            "INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement, auto_reported) "
            "VALUES (?, ?, 'accepted', 1, ?, 1)",
            (round_id, uid, placement),
        )
    # ip4 hat den Client vergessen zu aktivieren -> keine Platzierung
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'ip4', 'accepted', 1)", (round_id,))
    conn.commit()
    conn.close()

    login_as(client, "admin_test_user")
    res = client.get(f"/api/admin/matches/{round_id}")
    assert res.status_code == 200
    participants = {p["userId"]: p for p in res.get_json()["participants"]}
    assert participants["ip4"]["placement"] == 2  # einzige noch freie Zahl von 1..4
    assert participants["ip4"]["placementSource"] == "inferred"
    assert participants["ip1"]["placementSource"] == "client"


def test_no_inference_with_multiple_gaps(app_module, client):
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0, max_players=4, min_players=1)
    for uid in ("mg1", "mg2", "mg3"):
        make_user(app_module, uid)

    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute(
        "INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement, auto_reported) "
        "VALUES (?, 'mg1', 'accepted', 1, 1, 1)",
        (round_id,),
    )
    for uid in ("mg2", "mg3"):
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, ?, 'accepted', 1)", (round_id, uid))
    conn.commit()
    conn.close()

    login_as(client, "admin_test_user")
    participants = {p["userId"]: p for p in client.get(f"/api/admin/matches/{round_id}").get_json()["participants"]}
    # Zwei Personen fehlen noch -> nicht eindeutig, wer welche Platzierung hat.
    assert participants["mg2"]["placementSource"] is None
    assert participants["mg3"]["placementSource"] is None


# ---------------------------------------------------------------------------
# Google als Absicherungs-Verknüpfung: der eigentliche OAuth-Hin-und-Her mit
# Google wird hier NICHT nachgebaut (siehe Modul-Docstring) -- getestet wird
# direkt die Datenbank-Logik, die google_callback dafür nutzt: verknüpfte
# Konten dürfen sich nicht gegenseitig überschreiben, und Trennen ist nur
# erlaubt, wenn Google nicht selbst die Anmeldemethode ist.
# ---------------------------------------------------------------------------

def link_google(app_module, user_id, google_sub):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute(
        "INSERT INTO google_connections (user_id, google_sub, email, name) VALUES (?, ?, ?, ?)",
        (user_id, google_sub, f"{user_id}@example.com", user_id),
    )
    conn.commit()
    conn.close()


def test_connections_includes_google_as_backup_link(app_module, client):
    make_user(app_module, "discord123")
    link_google(app_module, "discord123", "sub-abc")
    login_as(client, "discord123")
    data = client.get("/api/connections").get_json()
    assert data["google"]["connected"] is True
    assert data["google"]["isLoginMethod"] is False


def test_connections_google_is_login_method_for_google_only_account(app_module, client):
    make_user(app_module, "google_sub-abc")
    link_google(app_module, "google_sub-abc", "sub-abc")
    login_as(client, "google_sub-abc")
    data = client.get("/api/connections").get_json()
    assert data["google"]["isLoginMethod"] is True


def test_google_disconnect_allowed_when_linked_as_backup(app_module, client):
    make_user(app_module, "discord456")
    link_google(app_module, "discord456", "sub-def")
    login_as(client, "discord456")
    res = client.post("/api/google/disconnect")
    assert res.status_code == 200
    assert not db_one(app_module, "SELECT 1 FROM google_connections WHERE user_id='discord456'")


def test_google_disconnect_blocked_when_it_is_the_login_method(app_module, client):
    make_user(app_module, "google_sub-ghi")
    link_google(app_module, "google_sub-ghi", "sub-ghi")
    login_as(client, "google_sub-ghi")
    res = client.post("/api/google/disconnect")
    assert res.status_code == 400
    assert db_one(app_module, "SELECT 1 FROM google_connections WHERE user_id='google_sub-ghi'")


# ---------------------------------------------------------------------------
# Replay-Auswertung: Platzierungen aus einer hochgeladenen .replay-Datei
# rekonstruieren, auch für Teilnehmer ohne eigenen Client-Report. Die
# eigentliche Node-Subprozess-Ausführung wird hier NICHT vorausgesetzt (nicht
# jede Testumgebung hat node installiert) -- getestet wird die
# Platzierungs-Logik in apply_replay_placements() direkt, mit einer
# ausgedachten, aber realistisch geformten Parser-Ausgabe.
# ---------------------------------------------------------------------------

def link_epic(app_module, user_id, epic_account_id, verified=True):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute(
        "INSERT INTO epic_connections (user_id, epic_account_id, display_name, verified_at) VALUES (?, ?, ?, ?)",
        (user_id, epic_account_id, user_id, iso(timedelta(0)) if verified else None),
    )
    conn.commit()
    conn.close()


def test_apply_replay_placements_solo(app_module, client):
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0, max_players=10, min_players=1)
    for uid in ("rp_winner", "rp_second", "rp_third"):
        make_user(app_module, uid)
    link_epic(app_module, "rp_winner", "c7" + "0" * 30)   # Uploader: bestätigtes Epic-Konto
    conn = sqlite3.connect(app_module.DB_PATH)
    for uid in ("rp_winner", "rp_second", "rp_third"):
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, ?, 'accepted', 1)", (round_id, uid))
    conn.commit()
    conn.close()

    epic_second = "a" * 32
    epic_third = "b" * 32
    link_epic(app_module, "rp_second", epic_second)
    link_epic(app_module, "rp_third", epic_third)
    # rp_winner lädt selbst hoch -> kennt die eigene Platzierung direkt (1),
    # taucht deshalb gar nicht in den Eliminierungen auf.
    parsed = {
        "ownPlacement": 1,
        "totalPlayers": 3,
        "eliminations": [
            {"eliminated": epic_third, "timeMs": 1000},  # zuerst raus -> Platz 3
            {"eliminated": epic_second, "timeMs": 5000},  # danach -> Platz 2
        ],
    }
    conn = app_module.get_db()
    app_module.apply_replay_placements(conn, round_id, "rp_winner", parsed)
    conn.close()

    login_as(client, "admin_test_user")
    participants = {p["userId"]: p for p in client.get(f"/api/admin/matches/{round_id}").get_json()["participants"]}
    assert participants["rp_second"]["placement"] == 2
    assert participants["rp_second"]["placementSource"] == "replay"
    assert participants["rp_third"]["placement"] == 3
    assert participants["rp_third"]["placementSource"] == "replay"
    # Der Uploader kennt seine eigene Platzierung direkt (ownPlacement) --
    # unabhängig davon, ob er selbst einen Epic-Account verknüpft hat.
    assert participants["rp_winner"]["placement"] == 1
    assert participants["rp_winner"]["placementSource"] == "replay"

    # Mehrere Spieler laden unabhängig voneinander ein Replay für dieselbe
    # Runde hoch (gewollt, erhöht die Zuverlässigkeit) -- aber eine bereits
    # gesetzte Platzierung darf dadurch NIE nachträglich überschrieben werden,
    # selbst wenn (z.B. durch ein später verarbeitetes falsches Replay) ein
    # abweichender Wert reinkäme. Simuliert hier mit stark abweichenden
    # Platzierungen aus einem zweiten Aufruf.
    parsed_second = {
        "ownPlacement": 1,
        "totalPlayers": 3,
        "eliminations": [
            {"eliminated": epic_second, "timeMs": 500},  # würde Platz 3 statt 2 ergeben
            {"eliminated": epic_third, "timeMs": 999},   # würde Platz 2 statt 3 ergeben
        ],
    }
    conn = app_module.get_db()
    app_module.apply_replay_placements(conn, round_id, "rp_third", parsed_second)
    conn.close()

    participants = {p["userId"]: p for p in client.get(f"/api/admin/matches/{round_id}").get_json()["participants"]}
    assert participants["rp_second"]["placement"] == 2  # unverändert
    assert participants["rp_third"]["placement"] == 3  # unverändert
    assert participants["rp_winner"]["placement"] == 1  # unverändert


def test_apply_replay_placements_finds_winner_who_never_activated_client(app_module, client):
    """Der Sieger eines Solo-Matches wird in einer Replay-Datei NIE als
    "eliminiert" gelistet. Lädt jemand ANDERES (hier der Zweite) die Replay hoch,
    ist der Sieger trotzdem erkennbar: er hat die letzte Eliminierung gemacht und
    ist selbst nie ausgeschieden. Der Zweite scheidet als Letzter aus -- sein
    Replay zeigt also das Matchende, die Runde kann automatisch abschließen."""
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0, max_players=10, min_players=1)
    for uid in ("rp_uploader", "rp_last", "rp_true_winner"):
        make_user(app_module, uid)
    conn = sqlite3.connect(app_module.DB_PATH)
    for uid in ("rp_uploader", "rp_last", "rp_true_winner"):
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, ?, 'accepted', 1)", (round_id, uid))
    conn.commit()
    conn.close()

    epic_uploader, epic_last, epic_winner = "c" * 32, "d" * 32, "e" * 32
    link_epic(app_module, "rp_uploader", epic_uploader)
    link_epic(app_module, "rp_last", epic_last)
    link_epic(app_module, "rp_true_winner", epic_winner)

    parsed = {
        "ownPlacement": 2,
        "totalPlayers": 3,
        "eliminations": [
            {"eliminated": epic_last, "eliminator": epic_uploader, "timeMs": 1000},
            {"eliminated": epic_uploader, "eliminator": epic_winner, "timeMs": 2000},
        ],
    }
    conn = app_module.get_db()
    status, _detail = app_module.apply_replay_placements(conn, round_id, "rp_uploader", parsed)
    conn.close()
    assert status == "applied"

    login_as(client, "admin_test_user")
    participants = {p["userId"]: p for p in client.get(f"/api/admin/matches/{round_id}").get_json()["participants"]}
    assert participants["rp_uploader"]["placement"] == 2
    assert participants["rp_last"]["placement"] == 3
    assert participants["rp_true_winner"]["placement"] == 1
    assert participants["rp_true_winner"]["placementSource"] == "replay"

    # Damit die Runde auch ohne Admin-Bestätigung automatisch abgeschlossen
    # werden kann, muss finished_at jetzt gesetzt sein (siehe
    # _mark_round_finished_if_winner_known / settle_finished_rounds_if_needed).
    row = db_one(app_module, "SELECT finished_at FROM scrim_rounds WHERE id = ?", round_id)
    assert row["finished_at"] is not None


def test_unseen_winner_is_never_guessed_from_a_registered_no_show(app_module, client):
    """Der Sieger hinterlässt keine Spur (letzte Eliminierung ohne Gegner, z. B.
    Sturm) -- er kann ein nicht Angemeldeter sein. Ein angemeldeter Spieler, der
    im Replay gar nicht vorkommt, wird deshalb NICHT per Ausschlussverfahren zum
    Sieger erklärt; Platz 1 bleibt vorsichtshalber frei."""
    rid = _lobby_round(app_module, {"a": 1, "b": 2, "noshow": 3})
    parsed = {"ownPlacement": 2, "totalPlayers": 3, "eliminations": _elims([(2, 1), (1, None)])}
    assert _apply(app_module, rid, "a", parsed)[0] == "applied"
    assert _ranks(app_module, rid) == {"a": 2, "b": 3, "noshow": None}
    assert db_one(app_module, "SELECT replay_placement FROM scrim_participants WHERE round_id=? AND user_id='noshow'", rid)["replay_placement"] is None


# ---------------------------------------------------------------------------
# Eliminierungen aus einer Replay: werden roh gespeichert und im öffentlichen
# Leaderboard (/api/matches/<id>) pro Spieler aufgelöst ("eliminiert von" /
# "eliminierte Spieler") -- unabhängig davon, wie die Platzierung selbst
# zustande kam.
# ---------------------------------------------------------------------------

def test_replay_eliminations_are_persisted_and_shown_on_leaderboard(app_module, client):
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0, max_players=10, min_players=1)
    for uid in ("el_winner", "el_second", "el_third"):
        make_user(app_module, uid, username=uid)
    conn = sqlite3.connect(app_module.DB_PATH)
    for uid, placement in (("el_winner", 1), ("el_second", 2), ("el_third", 3)):
        conn.execute(
            "INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement) "
            "VALUES (?, ?, 'accepted', 1, ?)",
            (round_id, uid, placement),
        )
    conn.commit()
    conn.close()

    epic_winner = "c" * 32
    epic_second = "d" * 32
    epic_third = "e" * 32
    link_epic(app_module, "el_winner", epic_winner)
    link_epic(app_module, "el_second", epic_second)
    link_epic(app_module, "el_third", epic_third)

    parsed = {
        "ownPlacement": 1,
        "totalPlayers": 3,
        "eliminations": [
            {"eliminated": epic_third, "eliminator": epic_second, "timeMs": 1000},
            {"eliminated": epic_second, "eliminator": epic_winner, "timeMs": 5000},
        ],
    }
    conn = app_module.get_db()
    app_module.apply_replay_placements(conn, round_id, "el_winner", parsed)
    conn.close()

    row = db_one(app_module, "SELECT COUNT(*) AS c FROM round_eliminations WHERE round_id=?", round_id)
    assert row["c"] == 2

    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET status='completed', completed_at=? WHERE id=?", (iso(timedelta(minutes=-1)), round_id))
    conn.commit()
    conn.close()

    login_as(client, "el_second")
    res = client.get(f"/api/matches/{round_id}")
    data = res.get_json()
    lb = {e["username"]: e for e in data["leaderboard"]}
    assert lb["el_winner"]["eliminatedBy"] is None
    assert lb["el_winner"]["kills"] == ["el_second"]
    assert lb["el_second"]["eliminatedBy"] == "el_winner"
    assert lb["el_second"]["kills"] == ["el_third"]
    assert lb["el_third"]["eliminatedBy"] == "el_second"
    assert lb["el_third"]["kills"] == []

    assert data["myLeaderboardEntry"]["username"] == "el_second"
    assert data["myLeaderboardEntry"]["placement"] == 2


def test_leaderboard_eliminations_empty_when_no_replay_data(app_module, client):
    round_id = make_round(app_module, status="completed")
    make_user(app_module, "nr_winner", username="nr_winner")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute(
        "INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement, credits_won) "
        "VALUES (?, 'nr_winner', 'accepted', 1, 1, 50)", (round_id,),
    )
    conn.commit()
    conn.close()
    res = client.get(f"/api/matches/{round_id}")
    lb = res.get_json()["leaderboard"]
    assert lb[0]["eliminatedBy"] is None
    assert lb[0]["kills"] == []


def test_my_leaderboard_entry_null_when_not_a_participant(app_module, client):
    round_id = make_round(app_module, status="completed")
    make_user(app_module, "np_someone", username="np_someone")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute(
        "INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement, credits_won) "
        "VALUES (?, 'np_someone', 'accepted', 1, 1, 50)", (round_id,),
    )
    conn.commit()
    conn.close()
    res = client.get(f"/api/matches/{round_id}")
    assert res.get_json()["myLeaderboardEntry"] is None


def test_leaderboard_includes_non_winners_and_unresolved_participants(app_module, client):
    """Alle Teilnehmer sollen im Leaderboard auftauchen, nicht nur die mit
    Preisgeld -- und wer trotz Rundenabschluss gar keine Platzierung bekommen
    hat (kein Client-Report, keine Replay-Daten), erscheint trotzdem, nur ans
    Ende sortiert und ohne Platzierungsnummer."""
    round_id = make_round(app_module, status="completed")
    for uid in ("lb_winner", "lb_no_prize", "lb_unresolved"):
        make_user(app_module, uid, username=uid)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute(
        "INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement, credits_won) "
        "VALUES (?, 'lb_winner', 'accepted', 1, 1, 50)", (round_id,),
    )
    # Platziert, aber außerhalb der Preisränge -- kein Preisgeld, soll trotzdem auftauchen.
    conn.execute(
        "INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement, credits_won) "
        "VALUES (?, 'lb_no_prize', 'accepted', 1, 45, 0)", (round_id,),
    )
    # Nie eine Platzierung bekommen (placement bleibt NULL) -- soll trotzdem auftauchen.
    conn.execute(
        "INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) "
        "VALUES (?, 'lb_unresolved', 'accepted', 1)", (round_id,),
    )
    conn.commit()
    conn.close()

    res = client.get(f"/api/matches/{round_id}")
    leaderboard = res.get_json()["leaderboard"]
    assert [e["username"] for e in leaderboard] == ["lb_winner", "lb_no_prize", "lb_unresolved"]
    assert leaderboard[0]["placement"] == 1
    assert leaderboard[1]["placement"] == 45
    assert leaderboard[1]["creditsWon"] == 0
    assert leaderboard[2]["placement"] is None


def test_apply_replay_placements_team_mode_incomplete_replay_only_own_team(app_module, client):
    """Duo/Trio, Replay eines früh ausgeschiedenen Teams (Platz 21 von ~50 Teams):
    das Match lief danach weiter. Wegen möglicher Wiederbelebungen steht dann für
    FREMDE Teams nichts sicher fest -- gewertet wird nur das Uploader-Team mit der
    Platzierung, die das Spiel selbst nennt. Alle anderen warten auf ein Replay,
    das das Matchende zeigt (Sieger- oder Zweitplatzierten-Team)."""
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0, max_players=100, min_players=1, team_size=2)
    for uid in ("rp_uploader", "rp_a2", "rp_b1", "rp_b2"):
        make_user(app_module, uid)
    conn = sqlite3.connect(app_module.DB_PATH)
    team_a = conn.execute("INSERT INTO teams (name, owner_id, size) VALUES ('Team A', 'rp_uploader', 2)").lastrowid
    team_b = conn.execute("INSERT INTO teams (name, owner_id, size) VALUES ('Team B', 'rp_b1', 2)").lastrowid
    for uid, team_id in (("rp_uploader", team_a), ("rp_a2", team_a), ("rp_b1", team_b), ("rp_b2", team_b)):
        conn.execute(
            "INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, team_id) VALUES (?, ?, 'accepted', 1, ?)",
            (round_id, uid, team_id),
        )
    conn.commit()
    conn.close()

    epic = {"rp_uploader": "a" * 32, "rp_a2": "c" * 32, "rp_b1": "1" * 32, "rp_b2": "2" * 32}
    for uid, e in epic.items():
        link_epic(app_module, uid, e)

    parsed = {
        "ownPlacement": 21,
        "totalPlayers": 100,
        "eliminations": [
            {"eliminated": epic["rp_b1"], "timeMs": 108407},
            {"eliminated": epic["rp_b2"], "timeMs": 497050},
            {"eliminated": epic["rp_a2"], "timeMs": 500000},
            {"eliminated": epic["rp_uploader"], "timeMs": 600000},
        ],
    }
    conn = app_module.get_db()
    status, _detail = app_module.apply_replay_placements(conn, round_id, "rp_uploader", parsed)
    conn.close()

    assert status == "applied"
    login_as(client, "admin_test_user")
    participants = {p["userId"]: p for p in client.get(f"/api/admin/matches/{round_id}").get_json()["participants"]}
    assert participants["rp_uploader"]["placement"] == 21
    assert participants["rp_a2"]["placement"] == 21
    assert participants["rp_b1"]["placementSource"] is None
    assert participants["rp_b2"]["placementSource"] is None
    assert db_one(app_module, "SELECT finished_at FROM scrim_rounds WHERE id = ?", round_id)["finished_at"] is None


def test_apply_replay_placements_rejects_unrelated_match(app_module, client):
    """Der Client erkennt eine Runde nur über das Zeitfenster, nicht über die
    tatsächliche Lobby -- wer statt der echten Custom-Lobby ein beliebiges
    anderes Match hochlädt, darf sich damit KEINE Platzierung erschleichen
    können, auch nicht die eigene. Erkennungsmerkmal: keiner der anderen
    (per Epic verknüpften) Rundenteilnehmer taucht in der Replay auf."""
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0, max_players=10, min_players=1)
    for uid in ("cheater", "real_other_player"):
        make_user(app_module, uid)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'cheater', 'accepted', 1)", (round_id,))
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'real_other_player', 'accepted', 1)", (round_id,))
    conn.commit()
    conn.close()

    # real_other_player ist per Epic verknüpft, taucht in der (gefälschten)
    # Replay aber nirgends auf -- starkes Indiz, dass es nicht die richtige
    # Lobby war.
    link_epic(app_module, "real_other_player", "9" * 32)

    parsed = {
        "ownPlacement": 1,  # "cheater" behauptet, ein fremdes Match gewonnen zu haben
        "totalPlayers": 20,
        "eliminations": [
            {"eliminated": "a" * 32, "timeMs": 1000},
            {"eliminated": "b" * 32, "timeMs": 2000},
        ],
    }
    conn = app_module.get_db()
    app_module.apply_replay_placements(conn, round_id, "cheater", parsed)
    conn.close()

    login_as(client, "admin_test_user")
    participants = {p["userId"]: p for p in client.get(f"/api/admin/matches/{round_id}").get_json()["participants"]}
    # Keine Platzierung wird übernommen -- auch nicht die des Uploaders selbst.
    assert participants["cheater"]["placementSource"] is None
    assert participants["real_other_player"]["placementSource"] is None


def test_apply_replay_placements_rejects_collusion_with_better_matching_round(app_module, client):
    """Zwei Komplizen sind fuer die 'echte' Runde A angemeldet (zusammen mit
    echten Mitspielern), spielen aber stattdessen mit einem dritten Freund
    eine kleinere Nebenrunde B, fuer die sie ebenfalls angemeldet sind, und
    versuchen, das Replay davon fuer Runde A einzureichen. Ein einfacher
    "kommt mind. einer vor"-Check wuerde das faelschlich durchlassen (ihr
    Komplize aus Runde A taucht ja auch in Runde B auf) -- die
    Bestueberstimmungs-Pruefung gegen Runde B muss das trotzdem verhindern,
    weil Runde B klar besser passt (mehr bekannte Teilnehmer treffen zu)."""
    round_a = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0, max_players=10, min_players=1)
    round_b = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0, max_players=10, min_players=1)
    for uid in ("colluder1", "colluder2", "colluder3", "real_a_player"):
        make_user(app_module, uid)
    link_epic(app_module, "colluder1", "cb" + "0" * 30)

    conn = sqlite3.connect(app_module.DB_PATH)
    # Runde A ("echt"): beide Komplizen sind dort ganz normal mit angemeldet,
    # zusammen mit einem echten anderen Spieler.
    for uid in ("colluder1", "colluder2", "real_a_player"):
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, ?, 'accepted', 1)", (round_a, uid))
    # Runde B (Nebenrunde): dieselben zwei Komplizen plus ein dritter Freund.
    for uid in ("colluder1", "colluder2", "colluder3"):
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, ?, 'accepted', 1)", (round_b, uid))
    conn.commit()
    conn.close()

    epic_colluder2 = "7" * 32
    epic_colluder3 = "6" * 32
    epic_real_a = "8" * 32
    link_epic(app_module, "colluder2", epic_colluder2)
    link_epic(app_module, "colluder3", epic_colluder3)
    link_epic(app_module, "real_a_player", epic_real_a)

    # Tatsaechlich gespieltes Match (Runde B): colluder2 UND colluder3
    # tauchen auf, real_a_player (nur in Runde A) fehlt komplett.
    parsed = {
        "ownPlacement": 1,
        "totalPlayers": 3,
        "eliminations": [
            {"eliminated": epic_colluder2, "timeMs": 1000},
            {"eliminated": epic_colluder3, "timeMs": 2000},
        ],
    }

    # Versuch, das als Ergebnis fuer Runde A einzureichen: Ueberschneidung
    # mit Runde A ist 1 (colluder2), mit Runde B aber 2 (colluder2 +
    # colluder3) -- Runde B passt besser, Runde A darf NICHTS uebernehmen.
    conn = app_module.get_db()
    app_module.apply_replay_placements(conn, round_a, "colluder1", parsed)
    conn.close()

    login_as(client, "admin_test_user")
    a_participants = {p["userId"]: p for p in client.get(f"/api/admin/matches/{round_a}").get_json()["participants"]}
    assert a_participants["colluder1"]["placementSource"] is None
    assert a_participants["colluder2"]["placementSource"] is None
    assert a_participants["real_a_player"]["placementSource"] is None

    # Zur Kontrolle: für die tatsächlich gespielte Runde B klappt es normal.
    conn = app_module.get_db()
    app_module.apply_replay_placements(conn, round_b, "colluder1", parsed)
    conn.close()
    b_participants = {p["userId"]: p for p in client.get(f"/api/admin/matches/{round_b}").get_json()["participants"]}
    assert b_participants["colluder1"]["placement"] == 1  # Uploader, nie eliminiert -> Gewinner
    assert b_participants["colluder3"]["placement"] == 2  # später eliminiert
    assert b_participants["colluder2"]["placement"] == 3  # zuerst eliminiert


def test_replay_upload_requires_active_participant(app_module, client):
    app_module.CLIENT_EXE_PATH.parent.mkdir(parents=True, exist_ok=True)
    app_module.CLIENT_EXE_PATH.write_bytes(b"dummy")
    make_user(app_module, "ru1", credits=0)
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=10)), entry_fee=0)

    login_as(client, "ru1")
    res = client.get("/client/download")
    code = re.search(r"_([A-HJ-NP-Z2-9]{16})_", res.headers["Content-Disposition"]).group(1)
    guest = app_module.app.test_client()
    token = guest.post("/api/client/pair/exchange", json={"code": code, "label": "Test"}).get_json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Nicht für die Runde angemeldet -> 403, auch ohne echte Replay-Datei im Body.
    res = guest.post(f"/api/client/matches/{round_id}/replay", headers=headers, data={"replay": (io.BytesIO(b"x"), "test.replay")}, content_type="multipart/form-data")
    assert res.status_code == 403


# ---------------------------------------------------------------------------
# Kulanzfenster für späte Aktivierung (CLIENT_LATE_ACTIVATION_GRACE): wer den
# Client noch bis zu 5 Minuten nach dem offiziellen Rundenstart aktiviert,
# zählt trotzdem noch als rechtzeitig (Ladebildschirm-/Bus-Verzögerung).
# ---------------------------------------------------------------------------

def test_late_activation_within_grace_period_succeeds(app_module, client):
    app_module.CLIENT_EXE_PATH.parent.mkdir(parents=True, exist_ok=True)
    app_module.CLIENT_EXE_PATH.write_bytes(b"dummy")
    make_user(app_module, "la1", credits=0)
    link_epic(app_module, "la1", "c3" + "0" * 30)
    # Runde hat vor 2 Minuten begonnen -- innerhalb der 5-Minuten-Kulanz.
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=-2)), entry_fee=0)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'la1', 'accepted', 1)", (round_id,))
    conn.commit()
    conn.close()

    login_as(client, "la1")
    res = client.get("/client/download")
    code = re.search(r"_([A-HJ-NP-Z2-9]{16})_", res.headers["Content-Disposition"]).group(1)
    guest = app_module.app.test_client()
    token = guest.post("/api/client/pair/exchange", json={"code": code, "label": "Test"}).get_json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    res = guest.post(f"/api/client/matches/{round_id}/activate", headers=headers)
    assert res.status_code == 200
    assert db_one(app_module, "SELECT checked_in_at FROM scrim_participants WHERE round_id=? AND user_id='la1'", round_id)["checked_in_at"] is not None

    # Melden funktioniert danach ganz normal (checked_in_at liegt innerhalb der Kulanz).
    res = guest.post(f"/api/client/matches/{round_id}/report", json={"placement": 5}, headers=headers)
    assert res.status_code == 200


def test_late_activation_beyond_grace_period_rejected(app_module, client):
    app_module.CLIENT_EXE_PATH.parent.mkdir(parents=True, exist_ok=True)
    app_module.CLIENT_EXE_PATH.write_bytes(b"dummy")
    make_user(app_module, "la2", credits=0)
    link_epic(app_module, "la2", "c4" + "0" * 30)
    # Runde hat vor 10 Minuten begonnen -- außerhalb der 5-Minuten-Kulanz.
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=-10)), entry_fee=0)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'la2', 'accepted', 1)", (round_id,))
    conn.commit()
    conn.close()

    login_as(client, "la2")
    res = client.get("/client/download")
    code = re.search(r"_([A-HJ-NP-Z2-9]{16})_", res.headers["Content-Disposition"]).group(1)
    guest = app_module.app.test_client()
    token = guest.post("/api/client/pair/exchange", json={"code": code, "label": "Test"}).get_json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    res = guest.post(f"/api/client/matches/{round_id}/activate", headers=headers)
    assert res.status_code == 400


def test_apply_replay_placements_return_value_contract(app_module, client):
    """apply_replay_placements liefert seit dieser Session (status, detail)
    zurück, statt implizit None -- u.a. damit der Admin-Bereich bei einem
    manuellen Web-Upload sehen kann, WARUM eine Replay nicht übernommen
    wurde. Deckt die wichtigsten Statuswerte ab."""
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0, max_players=10, min_players=1)
    for uid in ("rv_winner", "rv_second"):
        make_user(app_module, uid)
    link_epic(app_module, "rv_winner", "c8" + "0" * 30)   # Uploader: bestätigtes Epic-Konto
    conn = sqlite3.connect(app_module.DB_PATH)
    for uid in ("rv_winner", "rv_second"):
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, ?, 'accepted', 1)", (round_id, uid))
    conn.commit()
    conn.close()

    epic_second = "3" * 32
    link_epic(app_module, "rv_second", epic_second)
    parsed = {
        "ownPlacement": 1,
        "totalPlayers": 2,
        "eliminations": [{"eliminated": epic_second, "timeMs": 1000}],
    }

    conn = app_module.get_db()
    status, detail = app_module.apply_replay_placements(conn, round_id, "rv_winner", parsed)
    conn.close()
    assert status == "applied"
    assert "2" in detail  # 2 Teilnehmer bekamen eine Platzierung

    # Erneuter Aufruf mit denselben Daten: Platzierungen sind schon gesetzt
    # (Idempotenz-Schutz), es wird also nichts Neues übernommen.
    conn = app_module.get_db()
    status, detail = app_module.apply_replay_placements(conn, round_id, "rv_winner", parsed)
    conn.close()
    assert status == "nothing_written"

    # Runde nicht (mehr) offen.
    # Abgeschlossen und älter als die Nachreich-Frist für Gratisrunden
    closed_round_id = make_round(app_module, starts_at=iso(timedelta(days=-5)), entry_fee=0, status="completed")
    conn = app_module.get_db()
    status, detail = app_module.apply_replay_placements(conn, closed_round_id, "rv_winner", parsed)
    conn.close()
    assert status == "round_not_open"

    # Unbrauchbare Parser-Ausgabe.
    other_round_id = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0)
    conn = app_module.get_db()
    status, detail = app_module.apply_replay_placements(conn, other_round_id, "rv_winner", {"totalPlayers": None})
    conn.close()
    assert status == "invalid_data"


# ---------------------------------------------------------------------------
# Manueller Web-Upload (Fallback, falls der SP-Client mal nicht funktioniert):
# Spieler laden die .replay-Datei direkt über die Website hoch, Auswertung
# läuft über denselben process_replay_async-Pfad wie beim Client-Upload.
# ---------------------------------------------------------------------------

def test_manual_replay_upload_requires_active_participant(app_module, client):
    make_user(app_module, "mru1", credits=0)
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=1)), entry_fee=0)
    login_as(client, "mru1")
    # Nicht für die Runde angemeldet -> 403, bevor überhaupt eine Datei geprüft wird.
    res = client.post(f"/api/matches/{round_id}/replay", data={"replay": (io.BytesIO(b"x"), "test.replay")}, content_type="multipart/form-data")
    assert res.status_code == 403


def test_manual_replay_upload_outside_window_rejected(app_module, client):
    make_user(app_module, "mru2", credits=0)
    # Weit außerhalb von CLIENT_MATCH_EARLIEST -- Startzeit liegt noch in weiter Ferne.
    round_id = make_round(app_module, starts_at=iso(timedelta(hours=5)), entry_fee=0)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'mru2', 'accepted', 1)", (round_id,))
    conn.commit()
    conn.close()

    login_as(client, "mru2")
    res = client.post(f"/api/matches/{round_id}/replay", data={"replay": (io.BytesIO(b"x"), "test.replay")}, content_type="multipart/form-data")
    assert res.status_code == 400


def test_manual_replay_upload_requires_login(app_module, client):
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=1)), entry_fee=0)
    res = client.post(f"/api/matches/{round_id}/replay", data={"replay": (io.BytesIO(b"x"), "test.replay")}, content_type="multipart/form-data")
    assert res.status_code == 401


def fake_replay_bytes(live):
    """Minimaler Fortnite-Replay-Kopf (Magic, FileVersion 7, keine Custom
    Versions, leerer FriendlyName, IsLive-Flag) plus etwas Füllmaterial."""
    import struct
    return (struct.pack("<IIiIII", 0x1CA2E27F, 7, 0, 1000, 1, 1) + struct.pack("<i", 0)
            + struct.pack("<I", 1 if live else 0) + b"\0" * 64)


def test_manual_replay_upload_rejects_unfinished_or_invalid(app_module, client):
    make_user(app_module, "mru4")
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=1)), entry_fee=0)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'mru4', 'accepted', 1)", (round_id,))
    conn.commit(); conn.close()
    login_as(client, "mru4")
    res = client.post(f"/api/matches/{round_id}/replay",
                      data={"replay": (io.BytesIO(fake_replay_bytes(live=True)), "a.replay")},
                      content_type="multipart/form-data")
    assert res.status_code == 400 and res.get_json()["code"] == "replay_not_finished"
    res = client.post(f"/api/matches/{round_id}/replay",
                      data={"replay": (io.BytesIO(b"kein replay"), "b.replay")},
                      content_type="multipart/form-data")
    assert res.status_code == 400
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM manual_replay_uploads WHERE user_id='mru4'")["c"] == 0


def test_replay_is_live_reads_header(app_module, tmp_path):
    done = tmp_path / "done.replay"; done.write_bytes(fake_replay_bytes(live=False))
    live = tmp_path / "live.replay"; live.write_bytes(fake_replay_bytes(live=True))
    junk = tmp_path / "junk.replay"; junk.write_bytes(b"xyz")
    assert app_module.replay_is_live(done) is False
    assert app_module.replay_is_live(live) is True
    assert app_module.replay_is_live(junk) is None


def test_manual_replay_upload_creates_pending_record(app_module, client):
    """Ein akzeptierter Teilnehmer innerhalb des Zeitfensters darf hochladen:
    die Datei landet dauerhaft (nicht im temporären Ordner) und es entsteht
    ein manual_replay_uploads-Eintrag, den der Admin-Bereich auflisten kann."""
    make_user(app_module, "mru3", credits=0, username="mru3")
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=1)), entry_fee=0)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'mru3', 'accepted', 1)", (round_id,))
    conn.commit()
    conn.close()

    login_as(client, "mru3")
    res = client.post(
        f"/api/matches/{round_id}/replay",
        data={"replay": (io.BytesIO(fake_replay_bytes(live=False)), "mymatch.replay")},
        content_type="multipart/form-data",
    )
    assert res.status_code == 200

    row = db_one(
        app_module,
        "SELECT round_id, user_id, original_filename, status, stored_path FROM manual_replay_uploads WHERE round_id = ? AND user_id = 'mru3'",
        round_id,
    )
    assert row is not None
    assert row["original_filename"] == "mymatch.replay"
    assert (app_module.MANUAL_REPLAYS_DIR / row["stored_path"]).exists()

    login_as(client, "admin_test_user")
    uploads = client.get("/api/admin/replay-uploads").get_json()["uploads"]
    assert any(u["roundId"] == round_id and u["username"] == "mru3" for u in uploads)

    upload_id = next(u["id"] for u in uploads if u["roundId"] == round_id)
    detail = client.get(f"/api/admin/replay-uploads/{upload_id}").get_json()
    assert detail["originalFilename"] == "mymatch.replay"
    assert detail["downloadUrl"] == f"/api/admin/replay-uploads/{upload_id}/download"

    dl = client.get(f"/api/admin/replay-uploads/{upload_id}/download")
    assert dl.status_code == 200
    assert dl.data == fake_replay_bytes(live=False)


# ---------------------------------------------------------------------------
# Mit Guthaben kaufen: einmalig, keine automatische Abbuchung.
# ---------------------------------------------------------------------------

def test_plan_purchase_keeps_existing_tokens(app_module, client):
    """Ein Plan-Kauf ohne laufenden Plan löscht vorhandene Tokens nicht mehr -- der Bonus kommt obendrauf."""
    make_user(app_module, "gu1", credits=7)
    conn = app_module.get_db()
    app_module.grant_plan(conn, "gu1", "Kleines Angebot", "sess_gu1")
    conn.commit(); conn.close()
    assert db_one(app_module, "SELECT credits FROM users WHERE id='gu1'")["credits"] == 13


def test_second_plan_purchase_while_active_stacks_credits(app_module, client):
    """Zweiter Plan während der erste läuft: Tokens werden addiert, nichts wird zurückgesetzt (keine Snipes mehr)."""
    make_user(app_module, "gu3", credits=0)
    conn = app_module.get_db()
    app_module.grant_plan(conn, "gu3", "Kleines Angebot", "sess_gu3a")
    conn.commit()
    assert db_one(app_module, "SELECT credits FROM users WHERE id='gu3'")["credits"] == 6
    app_module.grant_plan(conn, "gu3", "Kleines Angebot", "sess_gu3b")
    conn.commit(); conn.close()
    assert db_one(app_module, "SELECT credits FROM users WHERE id='gu3'")["credits"] == 12
    assert db_one(app_module, "SELECT snipes FROM users WHERE id='gu3'")["snipes"] == 0


def test_startup_moves_guthaben_back_to_tokens(app_module, client):
    """Beim Start wird vorhandenes Guthaben einmalig als Tokens gutgeschrieben (angefangene Euro aufgerundet)."""
    make_user(app_module, "gu2", credits=4, guthaben_cents=365)
    make_user(app_module, "gu2b", credits=0, guthaben_cents=1000)
    app_module.init_db()
    app_module.init_db()          # idempotent
    assert db_one(app_module, "SELECT credits, guthaben_cents FROM users WHERE id='gu2'")["credits"] == 8
    assert db_one(app_module, "SELECT credits, guthaben_cents FROM users WHERE id='gu2'")["guthaben_cents"] == 0
    assert db_one(app_module, "SELECT credits FROM users WHERE id='gu2b'")["credits"] == 10
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='gu2' AND type='sticky_notice'")["c"] == 1


def test_guthaben_buy_requires_login(client):
    res = client.post("/api/guthaben/buy", json={"offer": "Kleines Angebot", "waiverConsent": True})
    assert res.status_code == 401


# ---------------------------------------------------------------------------
# Cheat-Reports (mit Rate-Limit-Grenze eigens getestet, s. u.).
# ---------------------------------------------------------------------------

def test_cheat_report_create_and_admin_review(app_module, client):
    make_user(app_module, "reporter1")
    login_as(client, "reporter1")
    res = client.post("/api/reports", data={
        "reportedName": "VerdaechtigerSpieler",
        "description": "Aimbot im Endkreis gesehen.",
        "clipLink": "",
        "photos": (io.BytesIO(b"not a real image"), "beweis.png"),
    }, content_type="multipart/form-data")
    assert res.status_code == 200

    login_as(client, "admin_test_user")
    res = client.get("/api/admin/reports")
    assert res.status_code == 200
    reports = res.get_json()["reports"]
    assert any(r["reportedName"] == "VerdaechtigerSpieler" for r in reports)


def test_avatar_selection_validates_id(app_module, client):
    make_user(app_module, "au1")
    login_as(client, "au1")
    assert client.post("/api/profile/avatar", json={"avatarId": "nicht-echt"}).status_code == 400
    assert client.post("/api/profile/avatar", json={"avatarId": "ninja"}).status_code == 200
    assert db_one(app_module, "SELECT avatar_id FROM users WHERE id='au1'")["avatar_id"] == "ninja"


def test_new_account_gets_random_avatar_and_keeps_chosen_one(app_module, client):
    make_user(app_module, "au2")
    login_as(client, "au2")
    first = client.get("/api/profile").get_json()["avatarId"]
    assert first in app_module.AVATAR_IDS
    # Bleibt stabil und überschreibt kein selbst gewähltes Bild.
    assert client.get("/api/profile").get_json()["avatarId"] == first
    client.post("/api/profile/avatar", json={"avatarId": "king"})
    assert client.get("/api/profile").get_json()["avatarId"] == "king"


# ---------------------------------------------------------------------------
# Auszahlungen (manuelle SEPA-Überweisung durch den Admin).
# ---------------------------------------------------------------------------

BANK_DETAILS = {
    "firstName": "Erika", "lastName": "Musterfrau", "addressLine1": "Musterstr. 1",
    "city": "Berlin", "postalCode": "10115", "country": "DE",
    "iban": "DE89370400440532013000", "bic": "COBADEFFXXX",
}


def test_payout_request_below_minimum_rejected(app_module, client):
    make_user(app_module, "po_min", credits=50)
    link_epic(app_module, "po_min", "a1" + "0" * 30, verified=True)
    login_as(client, "po_min")
    assert client.post("/api/payout/bank-details", json=BANK_DETAILS).status_code == 200
    res = client.post("/api/payout/request", json={"tokens": 9, "method": "bank"})
    assert res.status_code == 400 and "10" in res.get_json()["error"]
    assert client.post("/api/payout/request", json={"tokens": 10.5, "method": "bank"}).status_code == 400
    # Tokens dürfen bei einer abgelehnten Anfrage nicht angetastet worden sein.
    assert db_one(app_module, "SELECT credits FROM users WHERE id='po_min'")["credits"] == 50
    res = client.post("/api/payout/request", json={"tokens": 10, "method": "bank"})
    assert res.status_code == 200
    d = res.get_json()
    assert d["credits"] == 40 and d["amountCents"] == 930 and d["feeCents"] == 70     # 10 Tokens -> 9,30 € (7 %)
    # Mehr als man hat -> abgelehnt
    assert client.post("/api/payout/request", json={"tokens": 41, "method": "bank"}).status_code == 400


def test_payout_admin_flow(app_module, client):
    make_user(app_module, "po1", credits=50)
    link_epic(app_module, "po1", "a2" + "0" * 30, verified=True)
    login_as(client, "po1")
    assert client.post("/api/payout/bank-details", json=BANK_DETAILS).status_code == 200
    res = client.post("/api/payout/request", json={"amountCents": 2000})
    assert res.status_code == 200
    request_id = db_one(app_module, "SELECT id FROM payout_requests WHERE user_id='po1'")["id"]

    login_as(client, "admin_test_user")
    res = client.get("/api/admin/payout-requests")
    assert res.status_code == 200
    row = next(r for r in res.get_json()["requests"] if r["id"] == request_id)
    assert row["amountCents"] == 1860            # 20 Tokens − 7 % Gebühr
    assert row["hasBankDetails"] is True
    assert row["status"] == "pending"

    # Vor "Genehmigt" darf nicht direkt auf "Ausgezahlt" gesprungen werden.
    res = client.post(f"/api/admin/payout-requests/{request_id}", json={"status": "paid"})
    assert res.status_code == 400

    res = client.get(f"/api/admin/payout-requests/{request_id}/bank-details")
    assert res.status_code == 200
    bd = res.get_json()["bankDetails"]
    assert bd["iban"] == BANK_DETAILS["iban"]
    assert bd["accountHolder"] == f'{BANK_DETAILS["firstName"]} {BANK_DETAILS["lastName"]}' and bd["bic"] == ""
    assert db_one(
        app_module, "SELECT COUNT(*) AS c FROM payout_bank_detail_views WHERE payout_request_id=?", request_id
    )["c"] == 1

    assert client.post(f"/api/admin/payout-requests/{request_id}", json={"status": "approved"}).status_code == 200
    res = client.post(f"/api/admin/payout-requests/{request_id}", json={"status": "paid"})
    assert res.status_code == 200

    final = db_one(app_module, "SELECT status, paid_by, paid_at FROM payout_requests WHERE id=?", request_id)
    assert final["status"] == "paid"
    assert final["paid_by"] == "admin_test_user"
    assert final["paid_at"] is not None


def test_payout_reject_refunds_tokens(app_module, client):
    make_user(app_module, "po2", credits=30)
    link_epic(app_module, "po2", "a3" + "0" * 30, verified=True)
    login_as(client, "po2")
    client.post("/api/payout/bank-details", json=BANK_DETAILS)
    assert client.post("/api/payout/request", json={"tokens": 15, "method": "bank"}).status_code == 200
    request_id = db_one(app_module, "SELECT id FROM payout_requests WHERE user_id='po2'")["id"]
    assert db_one(app_module, "SELECT credits FROM users WHERE id='po2'")["credits"] == 15

    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/payout-requests/{request_id}", json={"status": "rejected"})
    assert res.status_code == 200
    assert db_one(app_module, "SELECT credits FROM users WHERE id='po2'")["credits"] == 30
    # Zweimal ablehnen bucht nicht doppelt zurück
    client.post(f"/api/admin/payout-requests/{request_id}", json={"status": "rejected"})
    assert db_one(app_module, "SELECT credits FROM users WHERE id='po2'")["credits"] == 30


# ---------------------------------------------------------------------------
# Automatischer Rundenabschluss: keine Admin-Bestätigung mehr nötig. Sobald
# jemand nachweislich Platz 1 erreicht (Client oder Replay), startet ein
# 15-Minuten-Countdown (ROUND_AUTO_COMPLETE_DELAY), danach werden Ergebnisse
# + Credits automatisch vergeben. Der Admin kann Platzierungen jederzeit --
# auch nach dem automatischen Abschluss -- noch von Hand korrigieren.
# ---------------------------------------------------------------------------

def test_client_report_of_first_place_marks_round_finished(app_module, client):
    app_module.CLIENT_EXE_PATH.parent.mkdir(parents=True, exist_ok=True)
    app_module.CLIENT_EXE_PATH.write_bytes(b"dummy")
    make_user(app_module, "af1", credits=0)
    link_epic(app_module, "af1", "c5" + "0" * 30)
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=1)), entry_fee=0)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, checked_in_at) VALUES (?, 'af1', 'accepted', 1, ?)", (round_id, iso(timedelta(minutes=-5))))
    conn.commit()
    conn.close()

    login_as(client, "af1")
    res = client.get("/client/download")
    code = re.search(r"_([A-HJ-NP-Z2-9]{16})_", res.headers["Content-Disposition"]).group(1)
    guest = app_module.app.test_client()
    token = guest.post("/api/client/pair/exchange", json={"code": code, "label": "Test"}).get_json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    guest.post(f"/api/client/matches/{round_id}/activate", headers=headers)

    assert db_one(app_module, "SELECT finished_at FROM scrim_rounds WHERE id=?", round_id)["finished_at"] is None

    res = guest.post(f"/api/client/matches/{round_id}/report", json={"placement": 1}, headers=headers)
    assert res.status_code == 200
    assert db_one(app_module, "SELECT finished_at FROM scrim_rounds WHERE id=?", round_id)["finished_at"] is not None


def test_client_report_of_non_winning_placement_does_not_mark_finished(app_module, client):
    """Ein Match ist per Definition erst vorbei, wenn jemand gewinnt -- eine
    gemeldete Platzierung 3 allein darf den Auto-Abschluss-Countdown noch
    nicht auslösen."""
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0)
    make_user(app_module, "af2")
    link_epic(app_module, "af2", "c6" + "0" * 30)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement, auto_reported) VALUES (?, 'af2', 'accepted', 1, 3, 1)", (round_id,))
    conn.commit()
    conn.close()

    conn = app_module.get_db()
    app_module._mark_round_finished_if_winner_known(conn, round_id)
    conn.commit()
    conn.close()
    assert db_one(app_module, "SELECT finished_at FROM scrim_rounds WHERE id=?", round_id)["finished_at"] is None


def test_settle_finished_rounds_auto_completes_after_delay(app_module, client):
    """Simuliert den Ablauf der 15 Minuten, indem finished_at direkt in die
    Vergangenheit gesetzt wird (kein echtes Warten im Test nötig) -- prüft,
    dass ein einfacher authentifizierter Request (der die lazy-Prüfung
    auslöst) die Runde automatisch abschließt und Credits vergibt."""
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0, max_players=10, min_players=1)
    for uid in ("sf_winner", "sf_second"):
        make_user(app_module, uid, credits=0)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement, auto_reported) VALUES (?, 'sf_winner', 'accepted', 1, 1, 1)", (round_id,))
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement, auto_reported) VALUES (?, 'sf_second', 'accepted', 1, 2, 1)", (round_id,))
    # finished_at liegt schon lange genug in der Vergangenheit.
    long_ago = (datetime.now(timezone.utc) - app_module.ROUND_AUTO_COMPLETE_DELAY - timedelta(minutes=1)).strftime(FMT)
    conn.execute("UPDATE scrim_rounds SET finished_at = ?, starts_at = ?, match_code = 'K', match_code_set_at = ? WHERE id = ?",
                 (long_ago, iso(timedelta(hours=-1)), iso(timedelta(hours=-1)), round_id))   # Credits erst 40 Min. nach Beginn
    conn.commit()
    conn.close()

    # Noch nicht abgeschlossen, bevor irgendein Request die lazy-Prüfung anstößt.
    assert db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", round_id)["status"] == "open"

    login_as(client, "sf_winner")
    client.get("/api/matches")  # beliebiger @optional_login/@login_required-Request reicht

    row = db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", round_id)
    assert row["status"] == "completed"
    winner = db_one(app_module, "SELECT placement, credits_won FROM scrim_participants WHERE round_id=? AND user_id='sf_winner'", round_id)
    assert winner["placement"] == 1
    assert winner["credits_won"] == app_module.PRIZE_BREAKDOWN[1]
    assert db_one(app_module, "SELECT credits FROM users WHERE id='sf_winner'")["credits"] == app_module.PRIZE_BREAKDOWN[1]


def test_settle_finished_rounds_waits_out_the_delay(app_module, client):
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0)
    make_user(app_module, "sf3", credits=0)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement, auto_reported) VALUES (?, 'sf3', 'accepted', 1, 1, 1)", (round_id,))
    # finished_at ist gerade erst gesetzt worden -- die 15 Minuten sind noch nicht um.
    conn.execute("UPDATE scrim_rounds SET finished_at = ? WHERE id = ?", (app_module.now_iso(), round_id))
    conn.commit()
    conn.close()

    login_as(client, "sf3")
    client.get("/api/matches")
    assert db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", round_id)["status"] == "open"


def test_admin_can_edit_placements_after_auto_completion_without_double_crediting(app_module, client):
    """Der Admin darf eine bereits (automatisch) abgeschlossene Runde weiter
    bearbeiten. Zweimal dieselbe Platzierung speichern darf NICHT doppelt
    Credits auszahlen (Differenz-Buchung), und eine korrigierte Platzierung
    muss die Credits-Differenz korrekt verbuchen."""
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0)
    make_user(app_module, "ed1", credits=0)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'ed1', 'accepted', 1)", (round_id,))
    conn.commit()
    conn.close()

    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{round_id}/results", json={"placements": [{"userId": "ed1", "placement": 2}]})
    assert res.status_code == 200
    assert db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", round_id)["status"] == "completed"
    credits_after_first = db_one(app_module, "SELECT credits FROM users WHERE id='ed1'")["credits"]
    assert credits_after_first == app_module.PRIZE_BREAKDOWN[2]

    # Erneutes Speichern mit UNVERÄNDERTER Platzierung darf nichts doppelt auszahlen.
    res = client.post(f"/api/admin/matches/{round_id}/results", json={"placements": [{"userId": "ed1", "placement": 2}]})
    assert res.status_code == 200
    assert db_one(app_module, "SELECT credits FROM users WHERE id='ed1'")["credits"] == credits_after_first

    # Korrektur auf Platz 1: nur die Differenz wird gutgeschrieben.
    res = client.post(f"/api/admin/matches/{round_id}/results", json={"placements": [{"userId": "ed1", "placement": 1}]})
    assert res.status_code == 200
    assert db_one(app_module, "SELECT credits FROM users WHERE id='ed1'")["credits"] == app_module.PRIZE_BREAKDOWN[1]

    # Platzierung löschen (leeres Feld): Preisgeld wird vollständig zurückgebucht.
    res = client.post(f"/api/admin/matches/{round_id}/results", json={"placements": [{"userId": "ed1", "placement": None}]})
    assert res.status_code == 200
    assert db_one(app_module, "SELECT credits FROM users WHERE id='ed1'")["credits"] == 0
    assert db_one(app_module, "SELECT placement FROM scrim_participants WHERE round_id=? AND user_id='ed1'", round_id)["placement"] is None


def test_admin_cannot_edit_results_of_cancelled_round(app_module, client):
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=-1)), entry_fee=0, min_players=100)
    _admin_cancel(app_module, round_id)
    assert db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", round_id)["status"] == "cancelled"
    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{round_id}/results", json={"placements": []})
    assert res.status_code == 400


# ---------------------------------------------------------------------------
# Problem melden: kleine Zusatzoption neben dem manuellen Replay-Upload,
# unabhängig von einem Datei-Upload.
# ---------------------------------------------------------------------------

def test_problem_report_requires_active_participant(app_module, client):
    make_user(app_module, "pr1")
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0)
    login_as(client, "pr1")
    res = client.post(f"/api/matches/{round_id}/problem-report", json={"description": "Platzierung wirkt falsch"})
    assert res.status_code == 403


def test_problem_report_requires_description(app_module, client):
    make_user(app_module, "pr2")
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'pr2', 'accepted', 1)", (round_id,))
    conn.commit()
    conn.close()
    login_as(client, "pr2")
    res = client.post(f"/api/matches/{round_id}/problem-report", json={"description": "  "})
    assert res.status_code == 400


def test_problem_report_full_flow(app_module, client):
    make_user(app_module, "pr3", username="pr3")
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'pr3', 'accepted', 1)", (round_id,))
    conn.commit()
    conn.close()

    login_as(client, "pr3")
    res = client.post(f"/api/matches/{round_id}/problem-report", json={"description": "Meine Platzierung fehlt komplett."})
    assert res.status_code == 200

    login_as(client, "admin_test_user")
    reports = client.get("/api/admin/problem-reports").get_json()["reports"]
    assert len(reports) == 1
    assert reports[0]["roundId"] == round_id
    assert reports[0]["username"] == "pr3"
    assert reports[0]["status"] == "open"

    res = client.post(f"/api/admin/problem-reports/{reports[0]['id']}", json={"status": "resolved"})
    assert res.status_code == 200
    reports = client.get("/api/admin/problem-reports").get_json()["reports"]
    assert reports[0]["status"] == "resolved"


# ---------------------------------------------------------------------------
# Rate-Limiting: eigener Test, aktiviert es bewusst (sonst global ausgeschaltet).
# ---------------------------------------------------------------------------

def test_rate_limit_blocks_after_threshold(app_module, client):
    app_module.app.config["RATELIMIT_ENABLED"] = True
    make_user(app_module, "rl1")
    login_as(client, "rl1")
    statuses = [client.post("/api/client/pair/exchange", json={"code": "XXXXXX"}).status_code for _ in range(12)]
    assert statuses[:10] == [400] * 10
    assert 429 in statuses[10:]


# ---------------------------------------------------------------------------
# Glocke: Benachrichtigungen (Team-Einladungen, Auszahlungen, Admin-Ankündigungen).
# ---------------------------------------------------------------------------

def test_team_invite_creates_notification(app_module, client):
    make_user(app_module, "nowner", username="NOwner")
    make_user(app_module, "nmember", username="NMember")

    login_as(client, "nowner")
    res = client.post("/api/teams", json={"name": "Notify-Team", "icon": "🛡️", "size": 2})
    team_id = res.get_json()["team"]["id"]
    res = client.post(f"/api/teams/{team_id}/invite", json={"username": "NMember"})
    assert res.status_code == 200

    login_as(client, "nmember")
    res = client.get("/api/notifications")
    assert res.status_code == 200
    data = res.get_json()
    assert data["unreadCount"] == 1
    assert len(data["notifications"]) == 1
    notif = data["notifications"][0]
    assert notif["type"] == "team_invite"
    assert "Notify-Team" in notif["body"]
    assert "NOwner" in notif["body"]
    assert notif["read"] is False


def test_team_create_with_invite_usernames_creates_notification(app_module, client):
    make_user(app_module, "nowner2", username="NOwner2")
    make_user(app_module, "nmember2", username="NMember2")

    login_as(client, "nowner2")
    res = client.post("/api/teams", json={
        "name": "Bulk-Team", "icon": "🛡️", "size": 2, "inviteUsernames": ["NMember2"],
    })
    assert res.status_code == 200
    assert res.get_json()["invited"] == ["NMember2"]

    login_as(client, "nmember2")
    data = client.get("/api/notifications").get_json()
    assert data["unreadCount"] == 1
    assert data["notifications"][0]["type"] == "team_invite"


def test_payout_paid_creates_notification(app_module, client):
    make_user(app_module, "npayout", credits=50)
    link_epic(app_module, "npayout", "a4" + "0" * 30, verified=True)
    login_as(client, "npayout")
    client.post("/api/payout/bank-details", json=BANK_DETAILS)
    client.post("/api/payout/request", json={"amountCents": 2000})
    request_id = db_one(app_module, "SELECT id FROM payout_requests WHERE user_id='npayout'")["id"]

    login_as(client, "admin_test_user")
    client.post(f"/api/admin/payout-requests/{request_id}", json={"status": "approved"})
    res = client.post(f"/api/admin/payout-requests/{request_id}", json={"status": "paid"})
    assert res.status_code == 200

    login_as(client, "npayout")
    data = client.get("/api/notifications").get_json()
    assert data["unreadCount"] == 2                      # "genehmigt" und "überwiesen"
    notif = next(n for n in data["notifications"] if n["type"] == "payout_paid")
    assert "18,60€" in notif["body"] and notif["link"] == "profile:payout"
    assert any(n["type"] == "payout_approved" for n in data["notifications"])


def test_notifications_read_all(app_module, client):
    make_user(app_module, "nread")
    login_as(client, "nread")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute(
        "INSERT INTO notifications (user_id, type, title, body) VALUES ('nread', 'announcement', 'Hallo', 'Test')"
    )
    conn.commit()
    conn.close()

    data = client.get("/api/notifications").get_json()
    assert data["unreadCount"] == 1

    res = client.post("/api/notifications/read-all")
    assert res.status_code == 200
    data = client.get("/api/notifications").get_json()
    assert data["unreadCount"] == 0
    assert data["notifications"][0]["read"] is True


def test_admin_announcement_broadcasts_to_all_users(app_module, client):
    make_user(app_module, "nann1")
    make_user(app_module, "nann2")

    login_as(client, "admin_test_user")
    res = client.post("/api/admin/announcements", json={"title": "Wartungsarbeiten", "body": "Heute Nacht kurz offline."})
    assert res.status_code == 200
    assert res.get_json()["recipients"] >= 3  # nann1, nann2, admin_test_user selbst

    login_as(client, "nann1")
    data = client.get("/api/notifications").get_json()
    assert any(n["type"] == "announcement" and n["title"] == "Wartungsarbeiten" for n in data["notifications"])


def test_admin_announcement_only_to_pending_payouts(app_module, client):
    make_user(app_module, "pay_wait")
    make_user(app_module, "pay_done")
    make_user(app_module, "pay_none")
    conn = app_module.get_db()
    conn.execute("INSERT INTO payout_requests (user_id, amount_cents) VALUES ('pay_wait', 1500)")
    conn.execute("INSERT INTO payout_requests (user_id, amount_cents, status) VALUES ('pay_done', 1500, 'paid')")
    conn.commit()
    conn.close()

    login_as(client, "admin_test_user")
    res = client.post("/api/admin/announcements",
                      json={"title": "Auszahlung", "body": "Feiertage", "sticky": True, "audience": "payout_pending"})
    assert res.status_code == 200
    assert res.get_json()["recipients"] == 1

    login_as(client, "pay_wait")
    assert any(n["type"] == "sticky_notice" for n in client.get("/api/notifications").get_json()["notifications"])
    for other in ("pay_done", "pay_none"):
        login_as(client, other)
        assert not any(n["title"] == "Auszahlung" for n in client.get("/api/notifications").get_json()["notifications"])


def test_admin_announcement_requires_title(app_module, client):
    login_as(client, "admin_test_user")
    res = client.post("/api/admin/announcements", json={"title": "", "body": "leer"})
    assert res.status_code == 400


def test_admin_announcement_requires_admin(app_module, client):
    make_user(app_module, "notadmin")
    login_as(client, "notadmin")
    res = client.post("/api/admin/announcements", json={"title": "Hi", "body": "x"})
    assert res.status_code == 403


# ---------------------------------------------------------------------------
# Dropmaps: öffentliche Vorschau, Freischalten mit Tokens, Zugriff auf die
# vollständige Map nur für Besitzer.
# ---------------------------------------------------------------------------

def test_dropmaps_list_and_previews_are_public(app_module, client):
    data = client.get("/api/dropmaps").get_json()
    ids = [d["id"] for d in data["dropmaps"]]
    assert ids == [
        "dine-n-docks", "collider-corridor", "collider-corridor-2",
        "heatwave-harbour", "heatwave-harbour-2", "realitys-reign", "cluster-coast",
    ]
    assert all(not d["owned"] for d in data["dropmaps"])
    for d in data["dropmaps"]:
        assert client.get(d["previewUrl"]).status_code == 200


def test_dropmap_unlock_spends_tokens_and_persists(app_module, client):
    make_user(app_module, "dm1", credits=10, free_credits=3)
    login_as(client, "dm1")
    res = client.post("/api/dropmaps/dine-n-docks/unlock")
    assert res.status_code == 200
    body = res.get_json()
    assert body["freeCredits"] == 0 and body["credits"] == 8  # 5 Tokens: erst Gratis (3), dann 2 bezahlte

    owned = {d["id"] for d in client.get("/api/dropmaps").get_json()["dropmaps"] if d["owned"]}
    assert owned == {"dine-n-docks"}
    assert client.post("/api/dropmaps/dine-n-docks/unlock").status_code == 400  # nicht doppelt kaufen
    assert client.post("/api/dropmaps/nope/unlock").status_code == 404


def test_dropmap_unlock_requires_login_and_tokens(app_module, client):
    assert client.post("/api/dropmaps/dine-n-docks/unlock").status_code == 401
    make_user(app_module, "dm2", credits=4)
    login_as(client, "dm2")
    assert client.post("/api/dropmaps/dine-n-docks/unlock").status_code == 400
    assert db_one(app_module, "SELECT credits FROM users WHERE id='dm2'")["credits"] == 4


def test_active_plan_unlocks_all_dropmaps(app_module, client):
    make_user(app_module, "dm3", credits=0)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute(
        "INSERT INTO user_plans (user_id, plan_key, expires_at) VALUES ('dm3', 'Kleines Angebot', ?)",
        (iso(timedelta(days=3)),),
    )
    conn.commit()
    conn.close()
    login_as(client, "dm3")
    data = client.get("/api/dropmaps").get_json()
    assert data["viaPlan"] is True and all(d["owned"] for d in data["dropmaps"])
    assert client.post("/api/dropmaps/random").status_code == 400


def test_dropmap_full_map_only_for_owners(app_module, client):
    app_module.DROPMAP_FULL_DIR.mkdir(exist_ok=True)
    for stale in app_module.DROPMAP_FULL_DIR.glob("dine-n-docks.*"):
        stale.unlink()
    (app_module.DROPMAP_FULL_DIR / "dine-n-docks.png").write_bytes(b"\x89PNG-fake")
    make_user(app_module, "dm4", credits=10)
    make_user(app_module, "dm5", credits=10)

    assert client.get("/api/dropmaps/dine-n-docks/map").status_code == 401
    login_as(client, "dm4")
    assert client.get("/api/dropmaps/dine-n-docks/map").status_code == 403  # noch nicht freigeschaltet
    client.post("/api/dropmaps/dine-n-docks/unlock")
    res = client.get("/api/dropmaps/dine-n-docks/map")
    assert res.status_code == 200 and res.data == b"\x89PNG-fake"
    # Freigeschaltet, aber Datei noch nicht hinterlegt -> verständliche 404.
    (app_module.DROPMAP_FULL_DIR / "cluster-coast.webp").unlink()
    client.post("/api/dropmaps/cluster-coast/unlock")
    assert client.get("/api/dropmaps/cluster-coast/map").status_code == 404

    login_as(client, "dm5")  # anderer Nutzer ohne Kauf
    assert client.get("/api/dropmaps/dine-n-docks/map").status_code == 403


def test_random_dropmap_unlocks_one_unowned(app_module, client):
    make_user(app_module, "dm6", credits=30)
    login_as(client, "dm6")
    res = client.post("/api/dropmaps/random")
    assert res.status_code == 200
    body = res.get_json()
    assert body["credits"] == 28
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM user_dropmaps WHERE user_id='dm6'")["c"] == 1
    # Alle weiteren ziehen, bis nichts mehr übrig ist -> dann Fehler ohne Abbuchung.
    for _ in range(6):
        assert client.post("/api/dropmaps/random").status_code == 200
    credits_before = db_one(app_module, "SELECT credits FROM users WHERE id='dm6'")["credits"]
    assert client.post("/api/dropmaps/random").status_code == 400
    assert db_one(app_module, "SELECT credits FROM users WHERE id='dm6'")["credits"] == credits_before


def test_normal_browsing_never_hits_the_global_rate_limit(app_module, client):
    """Regression: das frühere Grundlimit (40/min) riss schon nach zwei
    Seitenladungen (~25 Anfragen je Ladung) 429-Fehler. Statische Dateien
    zählen nicht mehr, und das API-Limit liegt weit über realem Gebrauch."""
    app_module.app.config["RATELIMIT_ENABLED"] = True
    assert all(client.get("/media/dropmaps/dine-n-docks.webp").status_code == 200 for _ in range(150))
    assert all(client.get("/api/dropmaps").status_code == 200 for _ in range(120))


def test_plan_purchase_requires_waiver_consent(app_module, client):
    """Ohne ausdrückliche Zustimmung zur sofortigen Ausführung (§ 356 Abs. 4 BGB) darf kein Kauf zustande kommen."""
    make_user(app_module, "wc1", credits=50)
    login_as(client, "wc1")
    res = client.post("/api/plans/checkout", json={"offer": "Kleines Angebot"})
    assert res.status_code == 400 and res.get_json()["code"] == "waiver_consent_required"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM user_plans WHERE user_id='wc1'")["c"] == 0


def test_plan_grant_stores_consent_timestamp(app_module, client):
    make_user(app_module, "wc2")
    conn = app_module.get_db()
    app_module.grant_plan(conn, "wc2", "Kleines Angebot", "sess_wc2", consent_at=app_module.now_iso())
    conn.commit(); conn.close()
    assert db_one(app_module, "SELECT waiver_consent_at FROM user_plans WHERE user_id='wc2'")["waiver_consent_at"]


# ---------------------------------------------------------------------------
# Empfehlungsprogramm & Epic-Konto nur einmal verknüpfbar.
# ---------------------------------------------------------------------------

def make_referred_friend(app_module, referrer_id, friend_id, epic_id=None):
    make_user(app_module, friend_id)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE users SET referred_by = ? WHERE id = ?", (referrer_id, friend_id))
    if epic_id:
        conn.execute(
            "INSERT INTO epic_connections (user_id, epic_account_id, display_name, verified_at) VALUES (?, ?, 'x', CURRENT_TIMESTAMP)",
            (friend_id, epic_id),
        )
    conn.commit()
    conn.close()


def test_referral_link_sets_cookie_and_stats(app_module, client):
    make_user(app_module, "rf_owner")
    login_as(client, "rf_owner")
    data = client.get("/api/referrals").get_json()
    code = data["link"].rsplit("/", 1)[1]
    assert data["pending"] == 0 and data["qualified"] == 0

    visitor = app_module.app.test_client()
    res = visitor.get(f"/r/{code}")
    assert res.status_code == 302 and res.headers["Location"].endswith("/login?invite=1")
    assert "sp_ref=" + code in res.headers.get("Set-Cookie", "")
    bad = visitor.get("/r/doesnotexist")
    assert "sp_ref" not in bad.headers.get("Set-Cookie", "")


def test_referral_rewards_are_granted_once(app_module, client):
    """Erste Belohnung ab 5 Freunden (2 Tokens) -- die frühere Stufe "5 Snipes" bei 2 Freunden gibt es nicht mehr."""
    make_user(app_module, "rf_main", free_credits=0, snipes=0)
    for i in range(5):
        make_referred_friend(app_module, "rf_main", f"rf_f{i}", f"epic-{i}")
    make_referred_friend(app_module, "rf_main", "rf_fx")  # noch ohne Epic -> nur wartend
    login_as(client, "rf_main")
    data = client.get("/api/referrals").get_json()
    assert data["qualified"] == 5 and data["pending"] == 1
    assert db_one(app_module, "SELECT free_credits FROM users WHERE id='rf_main'")["free_credits"] == 2
    client.get("/api/referrals")  # erneuter Aufruf bucht nichts doppelt
    assert db_one(app_module, "SELECT free_credits FROM users WHERE id='rf_main'")["free_credits"] == 2
    assert db_one(app_module, "SELECT snipes FROM users WHERE id='rf_main'")["snipes"] == 0
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='rf_main' AND type='referral'")["c"] == 1


def test_same_epic_account_cannot_be_on_two_accounts(app_module, client):
    # Früher zählte ein doppelt verknüpftes Epic-Konto nur einmal -- jetzt kann es
    # gar nicht mehr an zwei ScrimPass-Konten hängen (auch nicht in anderer Schreibweise).
    make_user(app_module, "rf_dup")
    make_referred_friend(app_module, "rf_dup", "rf_d1", "SAME-EPIC")
    raised = False
    try:
        make_referred_friend(app_module, "rf_dup", "rf_d2", "same-epic")
    except sqlite3.IntegrityError:
        raised = True
    assert raised
    login_as(client, "rf_dup")
    assert client.get("/api/referrals").get_json()["qualified"] == 1


def test_link_epic_rejects_account_already_linked_elsewhere(app_module):
    make_user(app_module, "ep_a")
    make_user(app_module, "ep_b")
    conn = sqlite3.connect(app_module.DB_PATH); conn.row_factory = sqlite3.Row
    assert app_module.link_epic_account(conn, "ep_a", "EPIC-XYZ", "Alpha") == "linked"
    assert app_module.link_epic_account(conn, "ep_b", "epic-xyz", "Beta") == "taken"
    # Auf dem eigenen Konto neu verknüpfen geht weiterhin.
    assert app_module.link_epic_account(conn, "ep_a", "EPIC-XYZ", "Alpha2") == "linked"
    conn.close()
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM epic_connections WHERE lower(epic_account_id)='epic-xyz'")["c"] == 1


def test_epic_link_grants_referrer_reward_immediately(app_module):
    # Werbender bekommt die Stufe, sobald der fünfte Freund Epic verknüpft --
    # ohne dass er dafür erst seine Referrals-Seite öffnen muss (Snipes-Stufe bei 2 Freunden gibt es nicht mehr).
    make_user(app_module, "rf_boss", snipes=0, free_credits=0)
    for i in range(4):
        make_referred_friend(app_module, "rf_boss", f"rf_k{i}", f"epic-k{i}")
    make_referred_friend(app_module, "rf_boss", "rf_k4")  # noch ohne Epic
    conn = sqlite3.connect(app_module.DB_PATH); conn.row_factory = sqlite3.Row
    assert app_module.link_epic_account(conn, "rf_k4", "epic-k4", "K4") == "linked"
    conn.close()
    assert db_one(app_module, "SELECT free_credits FROM users WHERE id='rf_boss'")["free_credits"] == 2
    assert db_one(app_module, "SELECT snipes FROM users WHERE id='rf_boss'")["snipes"] == 0
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='rf_boss' AND type='referral'")["c"] == 1


# ---------------------------------------------------------------------------
# Konto selbst löschen (DSGVO Art. 17).
# ---------------------------------------------------------------------------

def test_account_delete_requires_confirmation_word(app_module, client):
    make_user(app_module, "del0", username="DelZero")
    login_as(client, "del0")
    assert client.post("/api/account/delete", json={}).status_code == 400
    assert client.post("/api/account/delete", json={"confirm": "nein"}).status_code == 400
    assert db_one(app_module, "SELECT id FROM users WHERE id='del0'")


def test_account_delete_removes_personal_data_and_anonymizes_history(app_module, client):
    make_user(app_module, "del1", username="DelOne", credits=7)
    round_id = make_round(app_module, status="completed")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO epic_connections (user_id, epic_account_id, display_name) VALUES ('del1','epic-del','X')")
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement) VALUES (?, 'del1', 'accepted', 1, 3)", (round_id,))
    conn.execute("INSERT INTO credit_transactions (user_id, amount, reason) VALUES ('del1', 5, 'match_reward')")
    conn.execute("INSERT INTO notifications (user_id, type, title) VALUES ('del1', 'announcement', 'Hi')")
    conn.commit()
    conn.close()

    login_as(client, "del1")
    res = client.post("/api/account/delete", json={"confirm": "LÖSCHEN"})
    assert res.status_code == 200
    assert db_one(app_module, "SELECT id FROM users WHERE id='del1'") is None
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM epic_connections WHERE user_id='del1'")["c"] == 0
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='del1'")["c"] == 0
    # Ergebnis & Buchung bleiben, aber ohne Bezug zur alten Konto-ID.
    part = db_one(app_module, "SELECT user_id, placement FROM scrim_participants WHERE round_id=?", round_id)
    assert part["placement"] == 3 and part["user_id"].startswith("deleted_")
    assert db_one(app_module, "SELECT user_id FROM credit_transactions WHERE reason='match_reward'")["user_id"].startswith("deleted_")
    # Session ist weg.
    assert client.get("/api/profile").status_code == 401


def test_account_delete_blocked_by_open_round_or_pending_payout(app_module, client):
    make_user(app_module, "del2", username="DelTwo")
    round_id = make_round(app_module)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'del2', 'accepted', 0)", (round_id,))
    conn.commit()
    conn.close()
    login_as(client, "del2")
    assert client.post("/api/account/delete", json={"confirm": "LÖSCHEN"}).status_code == 400

    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("DELETE FROM scrim_participants WHERE user_id='del2'")
    conn.execute("INSERT INTO payout_requests (user_id, amount_cents) VALUES ('del2', 1500)")
    conn.commit()
    conn.close()
    assert client.post("/api/account/delete", json={"confirm": "LÖSCHEN"}).status_code == 400
    assert db_one(app_module, "SELECT id FROM users WHERE id='del2'")


def test_admin_account_cannot_self_delete(app_module, client):
    login_as(client, "admin_test_user")
    assert client.post("/api/account/delete", json={"confirm": "LÖSCHEN"}).status_code == 400


def test_round_result_creates_notification_once(app_module, client):
    make_user(app_module, "rn1", credits=0)
    round_id = make_round(app_module, entry_fee=0, min_players=1)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'rn1', 'accepted', 1)", (round_id,))
    conn.commit()
    conn.close()
    login_as(client, "admin_test_user")
    payload = {"placements": [{"userId": "rn1", "placement": 2}]}
    assert client.post(f"/api/admin/matches/{round_id}/results", json=payload).status_code == 200
    assert client.post(f"/api/admin/matches/{round_id}/results", json=payload).status_code == 200  # erneutes Speichern
    conn = sqlite3.connect(app_module.DB_PATH)
    got = conn.execute("SELECT body FROM notifications WHERE user_id='rn1' AND type='match_result'").fetchall()
    conn.close()
    assert len(got) == 1 and "Platz 2" in got[0][0] and "7 Tokens" in got[0][0]


def test_security_headers_and_seo_routes(app_module, client):
    res = client.get("/")
    assert res.headers["X-Content-Type-Options"] == "nosniff"
    assert res.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in res.headers["Content-Security-Policy"]
    assert "noindex" in client.get("/api/dropmaps").headers["X-Robots-Tag"]
    robots = client.get("/robots.txt")
    assert robots.status_code == 200 and "Disallow: /api/" in robots.get_data(as_text=True)
    assert "<urlset" in client.get("/sitemap.xml").get_data(as_text=True)
    assert client.get("/favicon.svg").status_code == 200
    assert client.get("/favicon.ico").status_code == 301


def test_data_dir_env_moves_database(tmp_path, monkeypatch):
    import importlib, sys
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "disk"))
    sys.modules.pop("app", None)
    import app as appmod
    try:
        assert appmod.DB_PATH == tmp_path / "disk" / "scrimpass.db"
        assert (tmp_path / "disk" / "scrimpass.db").exists()
    finally:
        sys.modules.pop("app", None)


# ---------------------------------------------------------------------------
# Stripe-Webhook: Sofort- und verzögerte Zahlungen (z.B. SEPA-Lastschrift).
# Echte Signatur wie von Stripe (HMAC-SHA256 über "<t>.<payload>").
# ---------------------------------------------------------------------------

def _post_signed_webhook(app_module, client, event_type, session_id, payment_status, user_id="wh1"):
    import hashlib
    import hmac
    import json
    import time

    secret = "whsec_test_secret"
    app_module.STRIPE_WEBHOOK_SECRET = secret
    payload = json.dumps({
        "id": f"evt_{session_id}_{event_type}", "object": "event", "type": event_type,
        "data": {"object": {
            "id": session_id, "object": "checkout.session", "client_reference_id": user_id,
            "payment_status": payment_status,
            "metadata": {"offer": "Kleines Angebot", "user_id": user_id, "waiver_consent_at": "2026-10-10 12:00:00"},
        }},
    })
    ts = int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.{payload}".encode(), hashlib.sha256).hexdigest()
    return client.post("/webhook/stripe", data=payload, content_type="application/json",
                       headers={"Stripe-Signature": f"t={ts},v1={sig}"})


def test_webhook_card_payment_grants_plan(app_module, client):
    make_user(app_module, "wh1")
    res = _post_signed_webhook(app_module, client, "checkout.session.completed", "cs_card", "paid")
    assert res.status_code == 200
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM user_plans WHERE stripe_session_id='cs_card'")["c"] == 1


def test_webhook_delayed_payment_waits_then_grants_once_with_notification(app_module, client):
    make_user(app_module, "wh1")
    # SEPA: Checkout abgeschlossen, Geld aber noch nicht da -> noch kein Plan.
    _post_signed_webhook(app_module, client, "checkout.session.completed", "cs_sepa", "unpaid")
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM user_plans WHERE stripe_session_id='cs_sepa'")["c"] == 0

    # Tage später: Zahlung eingegangen -> Plan + Benachrichtigung.
    res = _post_signed_webhook(app_module, client, "checkout.session.async_payment_succeeded", "cs_sepa", "paid")
    assert res.status_code == 200
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM user_plans WHERE stripe_session_id='cs_sepa'")["c"] == 1
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='wh1' AND type='plan_activated'")["c"] == 1

    # Stripe stellt Ereignisse ggf. mehrfach zu -> weder doppelter Plan noch doppelte Glocke.
    _post_signed_webhook(app_module, client, "checkout.session.async_payment_succeeded", "cs_sepa", "paid")
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM user_plans WHERE stripe_session_id='cs_sepa'")["c"] == 1
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='wh1' AND type='plan_activated'")["c"] == 1


def test_webhook_rejects_bad_signature(app_module, client):
    app_module.STRIPE_WEBHOOK_SECRET = "whsec_test_secret"
    res = client.post("/webhook/stripe", data="{}", content_type="application/json",
                      headers={"Stripe-Signature": "t=1,v1=deadbeef"})
    assert res.status_code == 400


# ---------------------------------------------------------------------------
# Ein Discord-/Google-Konto (und eine Google-E-Mail) gehört zu genau einem
# ScrimPass-Konto. Getestet wird die Entscheidungslogik hinter den OAuth-
# Rücksprüngen direkt (echte OAuth-Logins werden hier bewusst nicht simuliert).
# ---------------------------------------------------------------------------

def _db(app_module):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _link_discord(app_module, user_id, discord_id):
    conn = _db(app_module)
    conn.execute("INSERT OR IGNORE INTO users (id) VALUES (?)", (user_id,))
    conn.execute("INSERT INTO discord_connections (user_id, discord_id, username) VALUES (?, ?, 'x')",
                 (user_id, discord_id))
    conn.commit(); conn.close()


def _link_google(app_module, user_id, sub, email):
    conn = _db(app_module)
    conn.execute("INSERT OR IGNORE INTO users (id) VALUES (?)", (user_id,))
    conn.execute("INSERT INTO google_connections (user_id, google_sub, email) VALUES (?, ?, ?)",
                 (user_id, sub, email))
    conn.commit(); conn.close()


def test_discord_new_and_login(app_module):
    conn = _db(app_module)
    assert app_module.resolve_discord_account(conn, "111", None) == ("new", "111")
    conn.close()
    _link_discord(app_module, "111", "111")
    conn = _db(app_module)
    assert app_module.resolve_discord_account(conn, "111", None) == ("login", "111")
    conn.close()


def test_discord_links_to_google_account_and_then_logs_into_it(app_module):
    _link_google(app_module, "google_g1", "g1", "a@example.com")
    conn = _db(app_module)
    assert app_module.resolve_discord_account(conn, "222", "google_g1") == ("link", "google_g1")
    conn.close()
    _link_discord(app_module, "google_g1", "222")
    conn = _db(app_module)
    # Später direkt mit Discord anmelden -> landet im verknüpften Google-Konto, kein zweites Konto.
    assert app_module.resolve_discord_account(conn, "222", None) == ("login", "google_g1")
    conn.close()


def test_discord_cannot_be_linked_to_second_account(app_module):
    _link_discord(app_module, "333", "333")               # eigenes Discord-Konto
    _link_google(app_module, "google_g2", "g2", "b@example.com")
    conn = _db(app_module)
    assert app_module.resolve_discord_account(conn, "333", "google_g2") == ("taken", None)
    conn.close()


def test_discord_id_unique_in_database(app_module):
    _link_discord(app_module, "444", "444")
    conn = _db(app_module)
    conn.execute("INSERT INTO users (id) VALUES ('google_x')")
    try:
        conn.execute("INSERT INTO discord_connections (user_id, discord_id, username) VALUES ('google_x', '444', 'x')")
        raised = False
    except sqlite3.IntegrityError:
        raised = True
    conn.close()
    assert raised


def test_google_cannot_be_linked_to_second_account(app_module):
    _link_google(app_module, "google_g3", "g3", "c@example.com")
    _link_discord(app_module, "555", "555")
    conn = _db(app_module)
    assert app_module.resolve_google_account(conn, "g3", "c@example.com", "555") == ("taken", None)
    assert app_module.resolve_google_account(conn, "g3", "c@example.com", None) == ("login", "google_g3")
    conn.close()


def test_same_google_email_not_on_two_accounts(app_module):
    _link_google(app_module, "666", "g6", "Same@Example.com")
    conn = _db(app_module)
    # Andere Google-Kennung, aber dieselbe E-Mail (Groß-/Kleinschreibung egal).
    assert app_module.resolve_google_account(conn, "g7", "same@example.com", "777") == ("taken", None)
    assert app_module.resolve_google_account(conn, "g7", "same@example.com", None) == ("taken", None)
    # Eine neue, freie Adresse geht.
    assert app_module.resolve_google_account(conn, "g8", "new@example.com", None) == ("new", "google_g8")
    conn.close()


def test_google_relink_on_own_account_is_fine(app_module):
    _link_google(app_module, "888", "g9", "d@example.com")
    conn = _db(app_module)
    assert app_module.resolve_google_account(conn, "g9", "d@example.com", "888") == ("link", "888")
    conn.close()


def test_account_delete_accepts_english_confirmation_word(app_module, client):
    # Die Seite gibt es auf Englisch: dort lautet das Wort "DELETE".
    make_user(app_module, "del_en", username="DelEnglish")
    login_as(client, "del_en")
    res = client.post("/api/account/delete", json={"confirm": "delete"})
    assert res.status_code == 200
    assert db_one(app_module, "SELECT id FROM users WHERE id='del_en'") is None


# ---------------------------------------------------------------------------
# Epic-Konto: 30 Tage nach dem Verknüpfen weder trennbar noch tauschbar.
# ---------------------------------------------------------------------------

def _set_epic_connected_at(app_module, user_id, when):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE epic_connections SET connected_at = ? WHERE user_id = ?", (when, user_id))
    conn.commit(); conn.close()


def test_epic_disconnect_only_via_support(app_module, client):
    make_user(app_module, "lk1")
    conn = sqlite3.connect(app_module.DB_PATH); conn.row_factory = sqlite3.Row
    app_module.link_epic_account(conn, "lk1", "EPIC-LK1", "LK")
    conn.close()
    login_as(client, "lk1")
    res = client.post("/api/epic/disconnect")
    assert res.status_code == 400 and res.get_json()["code"] == "epic_support"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM epic_connections WHERE user_id='lk1'")["c"] == 1

    # Der Support (Admin) kann die Verknüpfung entfernen; der Spieler wird benachrichtigt.
    login_as(client, "admin_test_user")
    found = client.get("/api/admin/epic-links?q=epic-lk").get_json()["links"]
    assert [l["userId"] for l in found] == ["lk1"]
    assert client.post("/api/admin/users/lk1/epic/unlink").status_code == 200
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM epic_connections WHERE user_id='lk1'")["c"] == 0
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='lk1' AND type='epic_removed'")["c"] == 1


def test_epic_switch_to_other_account_only_via_support(app_module):
    make_user(app_module, "lk2")
    conn = sqlite3.connect(app_module.DB_PATH); conn.row_factory = sqlite3.Row
    assert app_module.link_epic_account(conn, "lk2", "EPIC-ONE", "One") == "linked"
    # Ein anderes Epic-Konto geht nie selbst -- auch nicht nach Wochen.
    _set_epic_connected_at(app_module, "lk2", iso(-timedelta(days=90)))
    assert app_module.link_epic_account(conn, "lk2", "EPIC-TWO", "Two") == "locked"
    assert app_module.link_epic_account(conn, "lk2", "EPIC-TWO", "Two", verified=False) == "locked"
    # Dasselbe Konto erneut verbinden ist in Ordnung.
    assert app_module.link_epic_account(conn, "lk2", "epic-one", "One again") == "linked"
    conn.close()
    assert db_one(app_module, "SELECT epic_account_id FROM epic_connections WHERE user_id='lk2'")["epic_account_id"] == "EPIC-ONE"


EPIC_HEX = "0123456789abcdef0123456789abcdef"


def test_manual_epic_link_validates_and_is_unverified(app_module, client):
    make_user(app_module, "man1")
    make_user(app_module, "man2")
    login_as(client, "man1")
    assert client.post("/api/epic/manual-link", json={"accountId": "zu-kurz", "displayName": "Man One"}).status_code == 400
    assert client.post("/api/epic/manual-link", json={"accountId": EPIC_HEX, "displayName": "M"}).status_code == 400
    # Großbuchstaben, Leerzeichen und Bindestriche werden toleriert.
    res = client.post("/api/epic/manual-link", json={"accountId": " 0123-4567-89AB-CDEF-0123-4567-89ab-cdef ", "displayName": "Man One"})
    assert res.status_code == 200
    epic = client.get("/api/connections").get_json()["epic"]
    assert epic["epicAccountId"] == EPIC_HEX and epic["verified"] is False and epic["source"] == "manual"
    # Ein zweites, anderes Konto geht nur über den Support.
    res = client.post("/api/epic/manual-link", json={"accountId": "f" * 32, "displayName": "Other"})
    assert res.status_code == 400 and res.get_json()["code"] == "epic_support"
    # Dieselbe ID an einem anderen ScrimPass-Konto: vergeben, Hinweis auf den Support.
    login_as(client, "man2")
    res = client.post("/api/epic/manual-link", json={"accountId": EPIC_HEX, "displayName": "Copycat"})
    assert res.status_code == 409 and res.get_json()["code"] == "epic_taken"


def test_epic_id_parser_extracts_id_and_names_the_problem(app_module):
    parse = app_module.parse_epic_account_id
    # Aus kopiertem Text drumherum wird die ID herausgelöst.
    assert parse("ID: " + EPIC_HEX) == (EPIC_HEX, None)
    assert parse("Konto-ID " + EPIC_HEX.upper() + " kopiert") == (EPIC_HEX, None)
    assert parse("https://www.epicgames.com/id/" + EPIC_HEX + "?lang=de") == (EPIC_HEX, None)
    assert parse("0123 4567 89ab cdef 0123-4567-89ab-cdef") == (EPIC_HEX, None)
    # Fehler sagen genau, was nicht passt.
    assert "Anzeigename" in parse("KungFu Rafi", "KungFu Rafi")[1]
    assert "reine Zahl" in parse("705811268497309758")[1]
    assert "Es fehlen 2 Zeichen" in parse(EPIC_HEX[:30])[1]
    assert "3 Zeichen zu viel" in parse(EPIC_HEX + "abc")[1]
    assert "keine Epic-Konto-ID" in parse("SpielerXYZ")[1]
    assert "mehrere" in parse(EPIC_HEX + " / " + "f" * 32)[1]
    assert parse("   ")[0] is None


def test_manual_epic_link_accepts_pasted_text_and_explains_errors(app_module, client):
    make_user(app_module, "paste1")
    make_user(app_module, "paste2")
    login_as(client, "paste1")
    res = client.post("/api/epic/manual-link", json={"accountId": "SpielerOne", "displayName": "SpielerOne"})
    assert res.status_code == 400 and res.get_json()["code"] == "epic_id_invalid"
    assert "Anzeigename" in res.get_json()["error"]
    res = client.post("/api/epic/manual-link", json={"accountId": "ID: " + EPIC_HEX, "displayName": "Ab"})
    assert res.status_code == 400 and res.get_json()["code"] == "epic_name_invalid"
    res = client.post("/api/epic/manual-link", json={"accountId": "ID: " + EPIC_HEX, "displayName": "Spieler One"})
    assert res.status_code == 200
    assert client.get("/api/connections").get_json()["epic"]["epicAccountId"] == EPIC_HEX
    # Vergeben: kein E-Mail-Verweis mehr, die erkannte ID kommt für das Support-Formular zurück.
    login_as(client, "paste2")
    res = client.post("/api/epic/manual-link", json={"accountId": EPIC_HEX, "displayName": "Someone"})
    body = res.get_json()
    assert res.status_code == 409 and body["code"] == "epic_taken" and body["accountId"] == EPIC_HEX
    assert "@" not in body["error"]
    res = client.post("/api/epic/manual-link", json={"accountId": "e" * 32, "displayName": "SPIELER one"})
    body = res.get_json()
    assert res.status_code == 409 and body["code"] == "epic_name_taken" and "@" not in body["error"]
    # Änderungsanfrage nutzt dieselbe Prüfung.
    login_as(client, "paste1")
    res = client.post("/api/epic/change-request", json={"kind": "id", "newAccountId": "12345"})
    assert res.status_code == 400 and res.get_json()["code"] == "epic_id_invalid"
    res = client.post("/api/epic/change-request", json={"kind": "id", "newAccountId": "neue ID: " + "c" * 32})
    assert res.status_code == 200


def test_epic_login_takes_over_unverified_manual_link(app_module, client):
    make_user(app_module, "squat")
    make_user(app_module, "owner")
    login_as(client, "squat")
    assert client.post("/api/epic/manual-link", json={"accountId": EPIC_HEX, "displayName": "Pro"}).status_code == 200
    conn = sqlite3.connect(app_module.DB_PATH); conn.row_factory = sqlite3.Row
    # Der echte Besitzer meldet sich per Epic-Login an -> der Eintrag wechselt zu ihm, bestätigt.
    assert app_module.link_epic_account(conn, "owner", EPIC_HEX, "Pro") == "linked"
    conn.close()
    row = db_one(app_module, "SELECT user_id, verified_at FROM epic_connections WHERE epic_account_id=?", EPIC_HEX)
    assert row["user_id"] == "owner" and row["verified_at"]
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='squat' AND type='epic_removed'")["c"] == 1
    # Eine BESTÄTIGTE Verknüpfung lässt sich weder per Login noch per Eintragen übernehmen.
    make_user(app_module, "third")
    conn = sqlite3.connect(app_module.DB_PATH); conn.row_factory = sqlite3.Row
    assert app_module.link_epic_account(conn, "third", EPIC_HEX, "Pro") == "taken"
    conn.close()


def test_manual_link_still_counts_for_referral_and_welcome(app_module, client):
    make_user(app_module, "refer_m")
    make_user(app_module, "newbie_m", referred_by="refer_m")
    login_as(client, "newbie_m")
    assert client.post("/api/epic/manual-link", json={"accountId": EPIC_HEX, "displayName": "Newbie"}).status_code == 200
    assert client.get("/api/welcome").get_json()["epicLinked"] is True


def _payout_ready_user(app_module, client, uid, epic_hex):
    make_user(app_module, uid, credits=50)
    login_as(client, uid)
    assert client.post("/api/payout/bank-details", json=BANK_DETAILS).status_code == 200
    assert client.post("/api/epic/manual-link", json={"accountId": epic_hex, "displayName": uid + "_epic"}).status_code == 200


def test_payout_needs_epic_video_confirmation(app_module, client):
    _payout_ready_user(app_module, client, "vid1", EPIC_HEX)
    res = client.post("/api/payout/request", json={"amountCents": 1500})
    assert res.status_code == 400 and res.get_json()["code"] == "epic_unverified"
    assert client.get("/api/epic/verification").get_json()["status"] == "none"

    # Falsches Format wird abgelehnt.
    res = client.post("/api/epic/verification", data={"video": (io.BytesIO(b"x"), "clip.exe")},
                      content_type="multipart/form-data")
    assert res.status_code == 400
    # Video direkt hochladen -- ohne Code.
    res = client.post("/api/epic/verification", data={"video": (io.BytesIO(b"x" * 2048), "clip.mp4")},
                      content_type="multipart/form-data")
    assert res.status_code == 200 and res.get_json()["status"] == "pending"
    video_file = db_one(app_module, "SELECT video_file FROM epic_verifications WHERE user_id='vid1' AND status='pending'")["video_file"]
    assert (app_module.EPIC_VERIFY_DIR / video_file).exists()
    # Kein zweites Video, solange das erste geprüft wird.
    res = client.post("/api/epic/verification", data={"link": "https://example.com/x"}, content_type="multipart/form-data")
    assert res.status_code == 400

    # Während der Prüfung darf die Auszahlung schon beantragt werden ...
    assert client.post("/api/payout/request", json={"amountCents": 1500}).status_code == 200
    request_id = db_one(app_module, "SELECT id FROM payout_requests WHERE user_id='vid1'")["id"]

    # ... aber der Admin kann sie erst genehmigen, wenn das Konto bestätigt ist.
    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/payout-requests/{request_id}", json={"status": "approved"})
    assert res.status_code == 400
    items = client.get("/api/admin/epic-verifications").get_json()["verifications"]
    ver = next(v for v in items if v["userId"] == "vid1")
    assert ver["status"] == "pending" and ver["videoUrl"] and "code" not in ver
    assert client.get(ver["videoUrl"]).status_code == 200
    assert client.post(f"/api/admin/epic-verifications/{ver['id']}", json={"decision": "approve"}).status_code == 200
    assert not (app_module.EPIC_VERIFY_DIR / video_file).exists()   # Video nach der Entscheidung gelöscht
    assert client.post(f"/api/admin/payout-requests/{request_id}", json={"status": "approved"}).status_code == 200

    login_as(client, "vid1")
    assert client.get("/api/epic/verification").get_json()["verified"] is True
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='vid1' AND type='epic_verified'")["c"] == 1
    # Spätere Auszahlungen brauchen kein neues Video.
    assert client.post("/api/payout/request", json={"amountCents": 1200}).status_code == 200


def test_epic_video_rejected_then_new_video(app_module, client):
    _payout_ready_user(app_module, client, "vid2", "a" * 32)
    res = client.post("/api/epic/verification", data={"link": "https://example.com/clip"},
                      content_type="multipart/form-data")
    assert res.status_code == 200
    login_as(client, "admin_test_user")
    ver = next(v for v in client.get("/api/admin/epic-verifications").get_json()["verifications"] if v["userId"] == "vid2")
    assert ver["videoLink"] == "https://example.com/clip"
    res = client.post(f"/api/admin/epic-verifications/{ver['id']}", json={"decision": "reject", "note": "Konto-ID nicht lesbar"})
    assert res.status_code == 200
    login_as(client, "vid2")
    state = client.get("/api/epic/verification").get_json()
    assert state["status"] == "rejected" and state["note"] == "Konto-ID nicht lesbar"
    assert client.post("/api/payout/request", json={"amountCents": 1500}).status_code == 400
    res = client.post("/api/epic/verification", data={"link": "https://example.com/clip2"}, content_type="multipart/form-data")
    assert res.status_code == 200 and res.get_json()["status"] == "pending"


# ---------------------------------------------------------------------------
# Ergebnis-Zuordnung nur über die Epic-ID (nicht über Namen)
# ---------------------------------------------------------------------------

def test_epic_hint_matching(app_module):
    m, n = app_module.epic_hint_matches, app_module.normalize_epic_hint
    acc = "e7d0000000000000000000000000071f"
    assert n("E7D...71F") == "e7d...71f" and m(acc, "e7d...71f")
    assert not m(acc, "e7d...71e") and not m(acc, "abc...71f")
    assert m(acc, acc) and not m(acc, "f" * 32)
    assert n("e7d…71f") is None and n("") is None and n("nonsense") is None


def _client_round(app_module, client, uid, epic_id, verified):
    make_user(app_module, uid)
    link_epic(app_module, uid, epic_id, verified=verified)
    rid = make_round(app_module, starts_at=iso(timedelta(minutes=-5)), entry_fee=0, min_players=1)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, checked_in_at) "
                 "VALUES (?, ?, 'accepted', 1, ?)", (rid, uid, iso(timedelta(minutes=-10))))
    conn.commit(); conn.close()
    return rid


def _pair_client_token(app_module, client, uid):
    token = "test-token-" + uid
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO client_tokens (token, user_id, label) VALUES (?, ?, 'Test-PC')", (token, uid))
    conn.commit(); conn.close()
    return token


def test_client_report_checks_the_epic_account_from_the_log(app_module, client):
    epic = "e7d" + "0" * 26 + "71f"
    rid = _client_round(app_module, client, "cl1", epic, verified=False)
    headers = {"Authorization": f"Bearer {_pair_client_token(app_module, client, 'cl1')}"}
    # Anderes Epic-Konto im Fortnite-Log -> nicht gewertet, Spieler wird benachrichtigt.
    res = client.post(f"/api/client/matches/{rid}/report", json={"placement": 3, "epicIdHint": "abc...123"}, headers=headers)
    assert res.status_code == 409 and res.get_json()["code"] == "epic_mismatch"
    assert db_one(app_module, "SELECT placement FROM scrim_participants WHERE round_id=? AND user_id='cl1'", rid)["placement"] is None
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='cl1' AND type='epic_mismatch'")["c"] == 1
    # Alter Client ohne Angabe: bei nur eingetragener (unbestätigter) Epic-ID nicht gewertet.
    res = client.post(f"/api/client/matches/{rid}/report", json={"placement": 3}, headers=headers)
    assert res.status_code == 400 and res.get_json()["code"] == "client_update_required"
    # Passendes Konto -> gewertet.
    res = client.post(f"/api/client/matches/{rid}/report", json={"placement": 3, "epicIdHint": "E7D...71F"}, headers=headers)
    assert res.status_code == 200
    assert db_one(app_module, "SELECT placement FROM scrim_participants WHERE round_id=? AND user_id='cl1'", rid)["placement"] == 3


def test_old_client_still_reports_for_confirmed_epic_links(app_module, client):
    rid = _client_round(app_module, client, "cl2", "c" * 32, verified=True)
    headers = {"Authorization": f"Bearer {_pair_client_token(app_module, client, 'cl2')}"}
    res = client.post(f"/api/client/matches/{rid}/report", json={"placement": 5}, headers=headers)
    assert res.status_code == 200


def test_client_version_comparison(app_module, monkeypatch):
    monkeypatch.setattr(app_module, "MIN_CLIENT_VERSION", "1.0.5")
    old = app_module.client_version_outdated
    assert old(None) and old("1.0.4") and old("unsinn")
    assert not old("1.0.5") and not old("1.0.10") and not old("1.1")
    monkeypatch.setattr(app_module, "MIN_CLIENT_VERSION", "")
    assert not old(None)


def test_outdated_client_data_is_not_used_and_the_player_is_told(app_module, client, monkeypatch):
    monkeypatch.setattr(app_module, "MIN_CLIENT_VERSION", "1.0.5")
    rid = _client_round(app_module, client, "oldc", "c" * 32, verified=True)
    token = _pair_client_token(app_module, client, "oldc")
    old = {"Authorization": f"Bearer {token}"}                    # bis 1.0.4: keine Version
    # Keine Runden -> nichts wird aktiviert oder verfolgt (und ein 1.0.4 aktualisiert sich sofort).
    res = client.get("/api/client/matches", headers=old)
    assert res.status_code == 200 and res.get_json()["matches"] == [] and res.get_json()["clientOutdated"]
    assert client.post(f"/api/client/matches/{rid}/activate", headers=old).status_code == 426
    res = client.post(f"/api/client/matches/{rid}/report", json={"placement": 2, "epicIdHint": "ccc...ccc"}, headers=old)
    assert res.status_code == 426 and res.get_json()["code"] == "client_outdated"
    assert db_one(app_module, "SELECT placement FROM scrim_participants WHERE round_id=? AND user_id='oldc'", rid)["placement"] is None
    assert client.post(f"/api/client/matches/{rid}/replay-needed", json={}, headers=old).get_json() == {"needed": False}
    res = client.post(f"/api/client/matches/{rid}/replay", headers=old,
                      data={"replay": (io.BytesIO(b"x" * 100), "a.replay")}, content_type="multipart/form-data")
    assert res.status_code == 426
    assert not list((app_module.REPLAYS_DIR / str(rid)).glob("*.replay")) if (app_module.REPLAYS_DIR / str(rid)).exists() else True
    # Genau ein Hinweis auf der Seite, nicht bei jeder Anfrage einer.
    notes = db_one(app_module, "SELECT COUNT(*) AS c, MAX(link) AS link FROM notifications WHERE user_id='oldc' AND type='client_outdated'")
    assert notes["c"] == 1 and notes["link"] == "spclient"
    # Die Geräteliste zeigt den Client als veraltet.
    login_as(client, "oldc")
    assert client.get("/api/client/tokens").get_json()["tokens"][0]["outdated"] is True
    # Neue Version -> alles wird wieder angenommen.
    new = dict(old, **{"X-ScrimPass-Client-Version": "1.0.5"})
    assert len(client.get("/api/client/matches", headers=new).get_json()["matches"]) == 1
    res = client.post(f"/api/client/matches/{rid}/report", json={"placement": 2, "epicIdHint": "ccc...ccc"}, headers=new)
    assert res.status_code == 200
    tok = client.get("/api/client/tokens").get_json()["tokens"][0]
    assert tok["outdated"] is False and tok["clientVersion"] == "1.0.5"


# ---------------------------------------------------------------------------
# Snipes: Spielerliste einer Runde (1) und Statistiken anderer Spieler (2).
# ---------------------------------------------------------------------------

def test_player_list_always_visible_without_snipes(app_module, client):
    """Snipes gibt es nicht mehr: die Spielerliste einer Runde ist für alle sichtbar."""
    make_user(app_module, "sn_a")
    make_user(app_module, "sn_b", username="SnipeTarget")
    link_epic(app_module, "sn_b", "8" * 32)
    round_id = make_round(app_module, entry_fee=1)
    login_as(client, "sn_b")
    client.post(f"/api/matches/{round_id}/join")
    login_as(client, "sn_a")
    data = client.get(f"/api/matches/{round_id}").get_json()
    assert data["match"]["playersVisible"] is True
    assert [p["username"] for p in data["participants"]] == ["SnipeTarget"]
    # alter Knopf "freischalten" kostet nichts mehr
    assert client.post(f"/api/matches/{round_id}/unlock-players").status_code == 200


def test_player_list_unlock_costs_nothing(app_module, client):
    make_user(app_module, "sn_c", snipes=0)
    round_id = make_round(app_module)
    login_as(client, "sn_c")
    assert client.post(f"/api/matches/{round_id}/unlock-players").status_code == 200


def test_player_stats_are_free(app_module, client):
    """Statistiken anderer Spieler sind für alle frei (früher 1 Snipe)."""
    make_user(app_module, "st_a")
    make_user(app_module, "st_b", username="StatsTarget")
    login_as(client, "st_a")
    data = client.get("/api/players/st_b/stats").get_json()
    assert data["unlocked"] is True and data["stats"]["matchesTotal"] == 0
    assert client.post("/api/players/st_b/unlock-stats").status_code == 200


def test_team_match_request_creates_notification(app_module, client):
    make_user(app_module, "tm_owner", username="Owner1", credits=10)
    make_user(app_module, "tm_mate", username="Mate1")
    link_epic(app_module, "tm_owner", "9" * 32)
    conn = sqlite3.connect(app_module.DB_PATH)
    cur = conn.execute("INSERT INTO teams (name, owner_id, size) VALUES ('Duo1', 'tm_owner', 2)")
    team_id = cur.lastrowid
    conn.execute("INSERT INTO team_members (team_id, user_id) VALUES (?, 'tm_owner')", (team_id,))
    conn.execute("INSERT INTO team_members (team_id, user_id) VALUES (?, 'tm_mate')", (team_id,))
    conn.commit(); conn.close()
    round_id = make_round(app_module, team_size=2, entry_fee=1)
    login_as(client, "tm_owner")
    res = client.post(f"/api/matches/{round_id}/join", json={"teamId": team_id})
    assert res.status_code == 200, res.get_json()
    n = db_one(app_module, "SELECT type, body FROM notifications WHERE user_id='tm_mate'")
    assert n["type"] == "match_request" and "Duo1" in n["body"]


# ---------------------------------------------------------------------------
# Anzeigename bei Neuanmeldung & E-Mail im Profil.
# ---------------------------------------------------------------------------

def test_username_from_discord_sanitizes_and_dedupes(app_module):
    conn = app_module.get_db()
    assert app_module.username_from_discord(conn, {"username": "kungfu.rafi"}) == "kungfurafi"
    conn.execute("INSERT INTO users (id, username) VALUES ('dn1', 'KungfuRafi')")
    taken = app_module.username_from_discord(conn, {"username": "kungfurafi"})
    assert taken.startswith("kungfurafi") and taken != "kungfurafi" and len(taken) <= 20
    # Unbrauchbarer Handle -> Anzeigename versuchen, sonst None.
    assert app_module.username_from_discord(conn, {"username": "..", "global_name": "Neo Ghost"}) == "NeoGhost"
    assert app_module.username_from_discord(conn, {"username": "..", "global_name": "✨"}) is None
    conn.close()


def test_random_username_uses_player_prefix(app_module, client):
    make_user(app_module, "rn1")
    login_as(client, "rn1")
    name = client.get("/api/profile").get_json()["username"]
    assert name.startswith("Player") and app_module.USERNAME_RE.match(name)


def test_profile_email_only_from_google(app_module, client):
    make_user(app_module, "em1")
    login_as(client, "em1")
    assert client.get("/api/profile").get_json()["email"] is None
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO google_connections (user_id, google_sub, email, name) VALUES ('em1', 'sub-em1', 'em1@example.com', 'E')")
    conn.commit(); conn.close()
    assert client.get("/api/profile").get_json()["email"] == "em1@example.com"


# ---------------------------------------------------------------------------
# Erinnerungen 30/15/5 Minuten vor Rundenstart.
# ---------------------------------------------------------------------------

def _run_reminders(app_module):
    app_module._last_reminder_check = None
    conn = app_module.get_db()
    app_module.send_round_reminders_if_needed(conn)
    conn.close()


def _reminders(app_module, user_id):
    conn = sqlite3.connect(app_module.DB_PATH)
    rows = conn.execute(
        "SELECT title FROM notifications WHERE user_id = ? AND type = 'round_reminder' ORDER BY id", (user_id,)
    ).fetchall()
    conn.close()
    return [r[0] for r in rows]


def _join_accepted(app_module, round_id, user_id):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute(
        "INSERT INTO scrim_participants (round_id, user_id, entry_paid, status) VALUES (?, ?, 0, 'accepted')",
        (round_id, user_id),
    )
    conn.commit(); conn.close()


def _move_start(app_module, round_id, minutes):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?", (iso(timedelta(minutes=minutes)), round_id))
    conn.commit(); conn.close()


def test_round_reminders_at_30_15_5_minutes_once_each(app_module):
    make_user(app_module, "rm1")
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=400)))
    _join_accepted(app_module, round_id, "rm1")
    _run_reminders(app_module)
    assert _reminders(app_module, "rm1") == []          # noch zu früh (über 6 Std.)

    sent = lambda: [r[0] for r in all_rows(app_module, "SELECT minutes FROM round_reminders_sent WHERE user_id = 'rm1' "
                                           "AND minutes BETWEEN 1 AND 1000 ORDER BY minutes DESC")]
    for minutes, expected, title in ((359, 1, "6 Std."), (170, 2, "3 Std."), (59, 3, "1 Std."), (29, 4, "29 Min."),
                                     (28, 4, "29 Min."), (14, 5, "14 Min."), (4.5, 6, "5 Min."), (3, 6, "5 Min.")):
        _move_start(app_module, round_id, minutes)
        _run_reminders(app_module)
        assert len(sent()) == expected, minutes
        # immer nur die aktuelle Erinnerung sichtbar
        assert _reminders(app_module, "rm1") == [f"⏰ Deine Runde Solo Money Round startet in {title}"], minutes
    assert sent() == [360, 180, 60, 30, 15, 5]


def test_round_reminder_late_join_skips_missed_stage_and_shows_real_time(app_module):
    make_user(app_module, "rm2")
    make_user(app_module, "rm3")
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=10)))
    _join_accepted(app_module, round_id, "rm2")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute(
        "INSERT INTO scrim_participants (round_id, user_id, entry_paid, status) VALUES (?, 'rm3', 0, 'pending')",
        (round_id,),
    )
    conn.commit(); conn.close()
    _run_reminders(app_module)
    assert _reminders(app_module, "rm2") == ["⏰ Deine Runde Solo Money Round startet in 10 Min."]
    assert _reminders(app_module, "rm3") == []          # nur bestätigte Teilnehmer


def test_player_list_visible_with_many_players(app_module, client):
    round_id = make_round(app_module, max_players=40)
    conn = sqlite3.connect(app_module.DB_PATH)
    for i in range(35):
        conn.execute("INSERT INTO users (id, username) VALUES (?, ?)", (f"many{i}", f"Many{i}"))
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, entry_paid, status) VALUES (?, ?, 0, 'accepted')", (round_id, f"many{i}"))
    conn.commit(); conn.close()
    make_user(app_module, "many_view")
    login_as(client, "many_view")
    data = client.get(f"/api/matches/{round_id}").get_json()
    assert data["match"]["playersVisible"] is True and len(data["participants"]) == 35


def test_dropmap_rent_with_snipes_is_gone_tokens_still_work(app_module, client):
    make_user(app_module, "dr1", snipes=3, credits=10)
    login_as(client, "dr1")
    assert client.post("/api/dropmaps/dine-n-docks/rent").status_code == 410
    assert db_one(app_module, "SELECT snipes FROM users WHERE id='dr1'")["snipes"] == 3
    # Dauerhaft mit Tokens kaufen geht weiter
    assert client.post("/api/dropmaps/dine-n-docks/unlock").status_code == 200
    dm = next(d for d in client.get("/api/dropmaps").get_json()["dropmaps"] if d["id"] == "dine-n-docks")
    assert dm["owned"] is True and dm["rentedUntil"] is None


def test_dropmap_rental_expires(app_module, client):
    make_user(app_module, "dr2", snipes=2)
    login_as(client, "dr2")
    client.post("/api/dropmaps/dine-n-docks/rent")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE dropmap_rentals SET expires_at = ? WHERE user_id = 'dr2'", (iso(timedelta(minutes=-1)),))
    conn.commit(); conn.close()
    dm = next(d for d in client.get("/api/dropmaps").get_json()["dropmaps"] if d["id"] == "dine-n-docks")
    assert dm["owned"] is False
    assert client.get("/api/dropmaps/dine-n-docks/map").status_code == 403


def _make_duo(app_module, owner, mate, name="DuoX"):
    conn = sqlite3.connect(app_module.DB_PATH)
    team_id = conn.execute("INSERT INTO teams (name, owner_id, size) VALUES (?, ?, 2)", (name, owner)).lastrowid
    conn.execute("INSERT INTO team_members (team_id, user_id) VALUES (?, ?)", (team_id, owner))
    conn.execute("INSERT INTO team_members (team_id, user_id) VALUES (?, ?)", (team_id, mate))
    conn.commit(); conn.close()
    return team_id


def test_pay_for_team_charges_all_and_errors_when_short(app_module, client):
    make_user(app_module, "pt_owner", credits=3)
    make_user(app_module, "pt_mate")
    link_epic(app_module, "pt_owner", "a" * 32)
    team_id = _make_duo(app_module, "pt_owner", "pt_mate")
    round_id = make_round(app_module, team_size=2, entry_fee=2)
    login_as(client, "pt_owner")
    res = client.post(f"/api/matches/{round_id}/join", json={"teamId": team_id, "payForTeammates": True})
    assert res.status_code == 400 and "4 Tokens" in res.get_json()["error"]
    assert db_one(app_module, "SELECT credits FROM users WHERE id='pt_owner'")["credits"] == 3

    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE users SET credits = 10 WHERE id = 'pt_owner'")
    conn.commit(); conn.close()
    res = client.post(f"/api/matches/{round_id}/join", json={"teamId": team_id, "payForTeammates": True})
    assert res.status_code == 200 and res.get_json()["credits"] == 6
    mate = db_one(app_module, "SELECT entry_paid, status FROM scrim_participants WHERE round_id=? AND user_id='pt_mate'", round_id)
    assert mate["entry_paid"] == 1 and mate["status"] == "pending"


def test_declined_prepaid_slot_is_not_refunded_twice_on_cancel(app_module, client):
    make_user(app_module, "dr_owner", credits=10)
    make_user(app_module, "dr_mate")
    link_epic(app_module, "dr_owner", "b" * 32)
    team_id = _make_duo(app_module, "dr_owner", "dr_mate", "DuoY")
    round_id = make_round(app_module, team_size=2, entry_fee=2, min_players=50)
    login_as(client, "dr_owner")
    client.post(f"/api/matches/{round_id}/join", json={"teamId": team_id, "payForTeammates": True})
    login_as(client, "dr_mate")
    assert client.post(f"/api/matches/requests/{round_id}/decline").status_code == 200
    # Absage -> die ganze Team-Anmeldung wird zurückgezogen, der Owner bekommt beide Plätze zurück.
    assert db_one(app_module, "SELECT credits FROM users WHERE id='dr_owner'")["credits"] == 10
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=?", round_id)["c"] == 0
    # Eine spätere Stornierung erstattet nichts doppelt.
    _admin_cancel(app_module, round_id)
    assert db_one(app_module, "SELECT credits FROM users WHERE id='dr_owner'")["credits"] == 10


def test_accept_match_request_prepaid_vs_self_paid(app_module, client):
    make_user(app_module, "ac_owner", credits=10)
    make_user(app_module, "ac_mate", credits=5)
    link_epic(app_module, "ac_owner", "c" * 32)
    link_epic(app_module, "ac_mate", "d" * 32)
    team_id = _make_duo(app_module, "ac_owner", "ac_mate", "DuoZ")
    paid_round = make_round(app_module, team_size=2, entry_fee=2)
    self_round = make_round(app_module, team_size=2, entry_fee=2)
    login_as(client, "ac_owner")
    client.post(f"/api/matches/{paid_round}/join", json={"teamId": team_id, "payForTeammates": True})
    client.post(f"/api/matches/{self_round}/join", json={"teamId": team_id})
    login_as(client, "ac_mate")
    # Vom Owner bezahlt: Mitspieler zahlt nichts.
    assert client.post(f"/api/matches/requests/{paid_round}/accept").get_json()["credits"] == 5
    # Selbst zahlen: eigene Gebühr wird abgezogen.
    assert client.post(f"/api/matches/requests/{self_round}/accept").get_json()["credits"] == 3
    for rid in (paid_round, self_round):
        row = db_one(app_module, "SELECT status, entry_paid FROM scrim_participants WHERE round_id=? AND user_id='ac_mate'", rid)
        assert row["status"] == "accepted" and row["entry_paid"] == 1


def test_team_roster_locked_while_in_open_round(app_module, client):
    make_user(app_module, "tl_owner", credits=10)
    make_user(app_module, "tl_mate")
    link_epic(app_module, "tl_owner", "e" * 32)
    team_id = _make_duo(app_module, "tl_owner", "tl_mate", "DuoL")
    round_id = make_round(app_module, team_size=2, entry_fee=1)
    login_as(client, "tl_owner")
    client.post(f"/api/matches/{round_id}/join", json={"teamId": team_id})
    assert client.delete(f"/api/teams/{team_id}/members/tl_mate").get_json()["code"] == "team_in_open_round"
    assert client.delete(f"/api/teams/{team_id}").status_code == 400
    login_as(client, "tl_mate")
    assert client.post(f"/api/teams/{team_id}/leave").status_code == 400
    # Nach der Runde geht es wieder.
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET status = 'completed' WHERE id = ?", (round_id,))
    conn.commit(); conn.close()
    assert client.post(f"/api/teams/{team_id}/leave").status_code == 200


def test_invite_decline_search_and_transactions(app_module, client):
    make_user(app_module, "iv_owner", username="InviteOwner")
    make_user(app_module, "iv_target", username="InviteTarget", credits=10)
    conn = sqlite3.connect(app_module.DB_PATH)
    team_id = conn.execute("INSERT INTO teams (name, owner_id, size) VALUES ('Inv', 'iv_owner', 2)").lastrowid
    inv_id = conn.execute("INSERT INTO team_invites (team_id, invited_user_id, invited_by) VALUES (?, 'iv_target', 'iv_owner')", (team_id,)).lastrowid
    conn.commit(); conn.close()
    login_as(client, "iv_target")
    assert client.post(f"/api/invites/{inv_id}/decline").status_code == 200
    assert client.post(f"/api/invites/{inv_id}/decline").status_code == 404
    names = [p["username"] for p in client.get("/api/players/search?q=invite").get_json()["players"]]
    assert names == ["InviteOwner"]          # sich selbst findet man nicht
    assert client.post("/api/shop/redeem", json={"item": "Snipe"}).status_code == 400     # Snipes gibt es nicht mehr
    assert not [t for t in client.get("/api/transactions").get_json()["transactions"] if t["amount"] == -3]


def test_team_prize_is_split_even_when_owner_paid_for_mate(app_module, client):
    make_user(app_module, "admin_test_user")
    make_user(app_module, "sp_owner", credits=10)
    make_user(app_module, "sp_mate")
    link_epic(app_module, "sp_owner", "f" * 32)
    link_epic(app_module, "sp_mate", "9a" * 16)
    team_id = _make_duo(app_module, "sp_owner", "sp_mate", "DuoS")
    round_id = make_round(app_module, team_size=2, entry_fee=2)
    login_as(client, "sp_owner")
    client.post(f"/api/matches/{round_id}/join", json={"teamId": team_id, "payForTeammates": True})
    login_as(client, "sp_mate")
    client.post(f"/api/matches/requests/{round_id}/accept")

    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{round_id}/results", json={"placements": [
        {"userId": "sp_owner", "placement": 1}, {"userId": "sp_mate", "placement": 1},
    ]})
    assert res.status_code == 200
    won = {r["user_id"]: r["credits_won"] for r in [
        db_one(app_module, "SELECT user_id, credits_won FROM scrim_participants WHERE round_id=? AND user_id=?", round_id, u)
        for u in ("sp_owner", "sp_mate")
    ]}
    assert won == {"sp_owner": 8, "sp_mate": 8}             # Duo-Tabelle: 16 für Platz 1, geteilt
    # Mitspieler bekommt seinen Anteil, obwohl der Owner bezahlt hat (auszahlungsfähig).
    assert db_one(app_module, "SELECT credits FROM users WHERE id='sp_mate'")["credits"] == 8
    assert db_one(app_module, "SELECT credits FROM users WHERE id='sp_owner'")["credits"] == 10 - 4 + 8

    # Platz 10 im Duo = 2 Tokens -> je 1; Platz 11 gibt es im Duo nicht mehr.
    client.post(f"/api/admin/matches/{round_id}/results", json={"placements": [
        {"userId": "sp_owner", "placement": 10}, {"userId": "sp_mate", "placement": 10},
    ]})
    assert db_one(app_module, "SELECT credits_won FROM scrim_participants WHERE round_id=? AND user_id='sp_owner'", round_id)["credits_won"] == 1
    assert db_one(app_module, "SELECT credits_won FROM scrim_participants WHERE round_id=? AND user_id='sp_mate'", round_id)["credits_won"] == 1
    client.post(f"/api/admin/matches/{round_id}/results", json={"placements": [
        {"userId": "sp_owner", "placement": 11}, {"userId": "sp_mate", "placement": 11},
    ]})
    assert db_one(app_module, "SELECT credits_won FROM scrim_participants WHERE round_id=? AND user_id='sp_owner'", round_id)["credits_won"] == 0


def test_solo_prize_unchanged(app_module):
    make_user(app_module, "solo_p")
    round_id = make_round(app_module)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, entry_paid, status) VALUES (?, 'solo_p', 1, 'accepted')", (round_id,))
    conn.commit(); conn.close()
    conn = app_module.get_db()
    assert app_module.prize_share(conn, round_id, "solo_p", 1) == 11
    assert app_module.prize_share(conn, round_id, "solo_p", 15) == 1
    assert app_module.prize_share(conn, round_id, "solo_p", 21) == 0
    assert sum(app_module.PRIZE_BREAKDOWN.values()) == 50
    assert app_module.prize_share(conn, round_id, "solo_p", 6) == 2
    conn.close()


def test_team_round_replay_beats_client_player_count(app_module, client):
    """Duo: Der Client liest 'X übrig' (Spieler) und meldet z. B. 76, das Replay
    kennt die echte Team-Platzierung 39 -- die muss gewinnen."""
    make_user(app_module, "tr_owner")
    link_epic(app_module, "tr_owner", "c9" + "0" * 30)
    make_user(app_module, "tr_mate")
    link_epic(app_module, "tr_mate", "ca" + "0" * 30)
    team_id = _make_duo(app_module, "tr_owner", "tr_mate", "DuoR")
    round_id = make_round(app_module, team_size=2, entry_fee=0)
    conn = sqlite3.connect(app_module.DB_PATH)
    for uid in ("tr_owner", "tr_mate"):
        conn.execute(
            "INSERT INTO scrim_participants (round_id, user_id, team_id, entry_paid, status, placement, auto_reported) "
            "VALUES (?, ?, ?, 1, 'accepted', 76, 1)", (round_id, uid, team_id))
    conn.commit(); conn.close()
    conn = app_module.get_db()
    status, _ = app_module.apply_replay_placements(
        conn, round_id, "tr_owner", {"totalPlayers": 100, "ownPlacement": 39, "eliminations": []})
    assert status == "applied"
    round_row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (round_id,)).fetchone()
    participants, resolve = app_module.resolve_round_placements(conn, round_row)
    got = {p["user_id"]: resolve(p) for p in participants}
    conn.close()
    assert got == {"tr_owner": (39, "replay"), "tr_mate": (39, "replay")}


# ---------------------------------------------------------------------------
# Willkommensangebot: 2 Freunde + eigenes Epic -> einmalig 2 Tokens; Gewinne
# daraus eingefroren bis 3 Runden mit Plan-Tokens gespielt wurden.
# ---------------------------------------------------------------------------

def _refer(app_module, referrer, friend):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO users (id, referred_by) VALUES (?, ?)", (friend, referrer))
    conn.commit(); conn.close()


def _users_row(app_module, uid):
    return db_one(app_module, "SELECT credits, plan_credits, welcome_credits, welcome_frozen, welcome_granted_at, welcome_unlocked_at FROM users WHERE id = ?", uid)


def test_welcome_needs_two_friends_and_own_epic_and_is_one_time(app_module, client):
    make_user(app_module, "wl_a")
    login_as(client, "wl_a")
    _refer(app_module, "wl_a", "wl_f1")
    _refer(app_module, "wl_a", "wl_f2")
    d = client.get("/api/welcome").get_json()
    assert d["friends"] == 2 and d["epicLinked"] is False and d["granted"] is False   # ohne Epic kein Bonus
    link_epic(app_module, "wl_a", "aa" * 16)
    d = client.get("/api/welcome").get_json()
    assert d["granted"] is True and d["welcomeCredits"] == 0          # als normale Tokens gutgeschrieben
    _refer(app_module, "wl_a", "wl_f3")
    _refer(app_module, "wl_a", "wl_f4")
    client.get("/api/welcome")
    assert _users_row(app_module, "wl_a")["credits"] == 2                             # nur einmal, normale Tokens
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM credit_transactions WHERE user_id='wl_a' AND reason='welcome_bonus'")["c"] == 1


def test_welcome_popup_seen_flag(app_module, client):
    make_user(app_module, "wl_f")
    login_as(client, "wl_f")
    assert client.get("/api/welcome").get_json()["seen"] is False
    client.post("/api/welcome/seen")
    assert client.get("/api/welcome").get_json()["seen"] is True


def test_welcome_offer_bell_entry_created_once(app_module, client):
    make_user(app_module, "wl_g")
    login_as(client, "wl_g")
    client.get("/api/welcome"); client.get("/api/welcome")
    n = db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='wl_g' AND type='welcome_offer'")["c"]
    assert n == 1
    items = client.get("/api/notifications").get_json()["notifications"]
    assert any(i["type"] == "welcome_offer" and not i["read"] for i in items)


def test_username_referral_link_and_landing(app_module, client):
    make_user(app_module, "rl_a", username="KungfuRafi")
    login_as(client, "rl_a")
    link = client.get("/api/referrals").get_json()["link"]
    assert link.endswith("/KungfuRafi")
    assert client.get("/api/welcome").get_json()["refLink"] == link
    with client.session_transaction() as sess:
        sess.clear()
    res = client.get("/kungfurafi")                     # Groß-/Kleinschreibung egal
    assert res.status_code == 302 and res.headers["Location"].endswith("/login?invite=1")
    assert "sp_ref=" in res.headers.get("Set-Cookie", "")
    assert client.get("/gibtsnicht123").status_code == 404
    assert client.get("/login").status_code == 200       # feste Seiten haben Vorrang


def test_referral_link_when_logged_in_shows_hint(app_module, client):
    make_user(app_module, "rl_b", username="RefOwner")
    login_as(client, "rl_b")
    res = client.get("/refowner")
    assert res.status_code == 302 and res.headers["Location"].endswith("/?ref=logged_in")


def test_reserved_usernames_rejected(app_module, client):
    make_user(app_module, "rl_c", username="Normal1")
    login_as(client, "rl_c")
    for name in ("login", "Admin", "agb", "api"):
        assert client.post("/api/profile", json={"username": name}).status_code == 400
    conn = app_module.get_db()
    assert app_module.username_from_discord(conn, {"username": "login"}) == "login_sp"
    conn.close()


def test_share_base_uses_www(app_module):
    with app_module.app.test_request_context("/", base_url="https://scrimpass.com"):
        app_module.PUBLIC_BASE_URL = "https://scrimpass.com"
        assert app_module.public_share_base() == "https://www.scrimpass.com"
        app_module.PUBLIC_BASE_URL = "http://192.168.178.104:8000"
        assert app_module.public_share_base() == "http://192.168.178.104:8000"


def _welcome_user(app_module, client, uid, credits=0):
    make_user(app_module, uid, credits=credits)
    link_epic(app_module, uid, (uid.encode().hex() * 8)[:32])
    _refer(app_module, uid, uid + "_f1"); _refer(app_module, uid, uid + "_f2")
    login_as(client, uid)
    client.get("/api/welcome")


def test_prize_tables_are_50_tokens_in_whole_tokens_per_player(app_module):
    assert sum(app_module.PRIZE_BREAKDOWN.values()) == 50
    assert all(isinstance(v, int) and v >= 1 for v in app_module.PRIZE_BREAKDOWN.values())
    assert sum(app_module.PRIZE_BREAKDOWN_DUO.values()) == 50
    assert sum(app_module.PRIZE_BREAKDOWN_TRIO.values()) == 48          # 50 ist nicht durch 3 teilbar
    for size, table in ((2, app_module.PRIZE_BREAKDOWN_DUO), (3, app_module.PRIZE_BREAKDOWN_TRIO)):
        assert all(v % size == 0 and v // size >= 1 for v in table.values())
        assert list(table.values()) == sorted(table.values(), reverse=True)
    assert len(app_module.PRIZE_BREAKDOWN_DUO) == 10 and len(app_module.PRIZE_BREAKDOWN_TRIO) == 6
    assert app_module.prize_table(1) is app_module.PRIZE_BREAKDOWN


def test_admin_can_edit_open_round_with_guards(app_module, client):
    make_user(app_module, "admin_test_user")
    make_user(app_module, "ed_p", credits=10)
    link_epic(app_module, "ed_p", "ed" * 16)
    round_id = make_round(app_module, entry_fee=2)
    login_as(client, "admin_test_user")
    new_start = iso(timedelta(hours=5))
    res = client.post(f"/api/admin/matches/{round_id}/edit", json={
        "startsAt": new_start, "region": "NAE", "teamSize": 2, "maxPlayers": 60, "minPlayers": 20, "entryFee": 3})
    assert res.status_code == 200
    r = db_one(app_module, "SELECT * FROM scrim_rounds WHERE id = ?", round_id)
    assert (r["starts_at"], r["region"], r["team_size"], r["max_players"], r["min_players"], r["entry_fee"], r["mode"]) == \
        (new_start, "NAE", 2, 60, 20, 3, "Duo Battle Royale")

    # Mit Anmeldung: Team-Größe/Gebühr gesperrt, max. Spieler nicht darunter.
    client.post(f"/api/admin/matches/{round_id}/edit", json={"teamSize": 1})
    login_as(client, "ed_p")
    assert client.post(f"/api/matches/{round_id}/join").status_code == 200
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/matches/{round_id}/edit", json={"teamSize": 2}).status_code == 400
    assert client.post(f"/api/admin/matches/{round_id}/edit", json={"entryFee": 5}).status_code == 400
    assert client.post(f"/api/admin/matches/{round_id}/edit", json={"minPlayers": 100}).status_code == 400
    assert client.post(f"/api/admin/matches/{round_id}/edit", json={"region": "EU", "minPlayers": 1}).status_code == 200
    assert client.get("/api/admin/matches").get_json()["matches"][0]["playerCount"] == 1


def test_non_admin_cannot_edit_round(app_module, client):
    make_user(app_module, "ed_x")
    round_id = make_round(app_module)
    login_as(client, "ed_x")
    assert client.post(f"/api/admin/matches/{round_id}/edit", json={"region": "X"}).status_code == 403


def test_team_round_capacity_is_whole_teams(app_module, client):
    make_user(app_module, "admin_test_user")
    login_as(client, "admin_test_user")
    start = iso(timedelta(hours=3))
    trio = client.post("/api/admin/matches", json={"startsAt": start, "teamSize": 3, "maxPlayers": 100}).get_json()["id"]
    duo = client.post("/api/admin/matches", json={"startsAt": start, "teamSize": 2, "maxPlayers": 101}).get_json()["id"]
    assert db_one(app_module, "SELECT max_players FROM scrim_rounds WHERE id=?", trio)["max_players"] == 99
    assert db_one(app_module, "SELECT max_players FROM scrim_rounds WHERE id=?", duo)["max_players"] == 100
    m = client.get(f"/api/matches/{trio}").get_json()["match"]
    assert m["maxTeams"] == 33
    assert client.get(f"/api/matches/{duo}").get_json()["match"]["maxTeams"] == 50
    # Bearbeiten: Solo -> Trio rundet ab.
    solo = client.post("/api/admin/matches", json={"startsAt": start, "teamSize": 1, "maxPlayers": 100}).get_json()["id"]
    client.post(f"/api/admin/matches/{solo}/edit", json={"teamSize": 3, "minPlayers": 30})
    assert db_one(app_module, "SELECT max_players FROM scrim_rounds WHERE id=?", solo)["max_players"] == 99


def test_trio_round_rejects_34th_team(app_module, client):
    round_id = make_round(app_module, team_size=3, max_players=99, entry_fee=0)
    conn = sqlite3.connect(app_module.DB_PATH)
    for i in range(99):                                  # 33 vollständige Trios
        conn.execute("INSERT INTO users (id) VALUES (?)", (f"cap{i}",))
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, entry_paid, status, team_id) VALUES (?, ?, 0, 'accepted', ?)",
                     (round_id, f"cap{i}", 1000 + i // 3))
    conn.commit(); conn.close()
    make_user(app_module, "cap_o"); make_user(app_module, "cap_m1"); make_user(app_module, "cap_m2")
    link_epic(app_module, "cap_o", "ca" * 16)
    conn = sqlite3.connect(app_module.DB_PATH)
    tid = conn.execute("INSERT INTO teams (name, owner_id, size) VALUES ('Trio34', 'cap_o', 3)").lastrowid
    for u in ("cap_o", "cap_m1", "cap_m2"):
        conn.execute("INSERT INTO team_members (team_id, user_id) VALUES (?, ?)", (tid, u))
    conn.commit(); conn.close()
    login_as(client, "cap_o")
    res = client.post(f"/api/matches/{round_id}/join", json={"teamId": tid})
    assert res.status_code == 400 and "voll" in res.get_json()["error"]


def test_admin_stats(app_module, client):
    make_user(app_module, "admin_test_user")
    make_user(app_module, "google_st1", username="GUser")
    make_user(app_module, "st_disc", username="DUser")
    link_epic(app_module, "st_disc", "5d" * 16)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE users SET referred_by = 'st_disc' WHERE id = 'google_st1'")
    conn.execute("INSERT INTO users (id, username) VALUES ('deleted_abc', 'Gelöscht-1')")
    conn.commit(); conn.close()
    login_as(client, "admin_test_user")
    d = client.get("/api/admin/stats").get_json()
    assert d["usersTotal"] == 3 and d["users24h"] == 3          # gelöschte Konten zählen nicht
    assert d["viaGoogle"] == 1 and d["viaDiscord"] == 2 and d["epicLinked"] == 1 and d["referred"] == 1
    assert {r["username"] for r in d["recent"]} == {"GUser", "DUser", "admin_test_user"} or len(d["recent"]) == 3
    login_as(client, "st_disc")
    assert client.get("/api/admin/stats").status_code == 403



def test_admin_create_round_keeps_entered_values(app_module, client):
    # Eine eingegebene 0 darf nicht durch den Standardwert ersetzt werden.
    make_user(app_module, "admin_test_user")
    login_as(client, "admin_test_user")
    res = client.post("/api/admin/matches", json={
        "startsAt": iso(timedelta(days=1)), "mode": "Trio No Rules Cup", "region": "NAE",
        "teamSize": 3, "maxPlayers": 60, "minPlayers": 30, "entryFee": 0,
    })
    assert res.status_code == 200
    row = db_one(app_module, "SELECT * FROM scrim_rounds WHERE id=?", res.get_json()["id"])
    assert (row["mode"], row["region"], row["team_size"], row["max_players"], row["min_players"], row["entry_fee"]) == \
        ("Trio No Rules Cup", "NAE", 3, 60, 30, 0)

    # Ungültige Werte werden abgelehnt statt still angepasst.
    for bad in ({"minPlayers": 0}, {"minPlayers": 80, "maxPlayers": 50}, {"entryFee": -1}, {"startsAt": "morgen"}):
        payload = {"startsAt": iso(timedelta(days=1)), "teamSize": 1, "maxPlayers": 100, "minPlayers": 10, "entryFee": 2}
        payload.update(bad)
        assert client.post("/api/admin/matches", json=payload).status_code == 400


def test_admin_delete_open_round_refunds_and_cleans_up(app_module, client):
    make_user(app_module, "admin_test_user")
    make_user(app_module, "d1", credits=10)
    round_id = make_round(app_module, entry_fee=2)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'd1', 'accepted', 1)", (round_id,))
    conn.execute("UPDATE users SET credits = credits - 2 WHERE id='d1'")
    conn.execute("INSERT INTO credit_transactions (user_id, amount, reason, meta) VALUES ('d1', -2, 'match_entry', ?)", (str(round_id),))
    conn.execute("INSERT INTO snipe_unlocks (user_id, kind, target) VALUES ('d1', 'round_players', ?)", (str(round_id),))
    conn.commit()
    conn.close()

    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{round_id}/delete")
    assert res.status_code == 200 and res.get_json()["refunded"] == 1
    assert db_one(app_module, "SELECT credits FROM users WHERE id='d1'")["credits"] == 10
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_rounds WHERE id=?", round_id)["c"] == 0
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=?", round_id)["c"] == 0
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM snipe_unlocks WHERE target=?", str(round_id))["c"] == 0
    assert db_one(app_module, "SELECT title FROM notifications WHERE user_id='d1' ORDER BY id DESC")["title"] == \
        "Solo Money Round wurde abgesagt"
    assert client.post(f"/api/admin/matches/{round_id}/delete").status_code == 404

    # Nicht-Admins dürfen nicht löschen.
    other = make_round(app_module)
    login_as(client, "d1")
    assert client.post(f"/api/admin/matches/{other}/delete").status_code in (401, 403)


def test_notifications_pop_up_only_once(app_module, client):
    make_user(app_module, "n1")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO notifications (user_id, type, title) VALUES ('n1', 'announcement', 'Hallo')")
    conn.commit()
    conn.close()
    login_as(client, "n1")
    item = next(n for n in client.get("/api/notifications").get_json()["notifications"] if n["title"] == "Hallo")
    assert item["popped"] is False
    assert client.post("/api/notifications/popped", json={"ids": [item["id"]]}).status_code == 200
    item = next(n for n in client.get("/api/notifications").get_json()["notifications"] if n["title"] == "Hallo")
    assert item["popped"] is True and item["read"] is False  # bleibt ungelesen in der Glocke

    # Fremde Benachrichtigungen lassen sich nicht markieren.
    make_user(app_module, "n2")
    conn = sqlite3.connect(app_module.DB_PATH)
    other_id = conn.execute("INSERT INTO notifications (user_id, type, title) VALUES ('n2', 'announcement', 'X')").lastrowid
    conn.commit()
    conn.close()
    client.post("/api/notifications/popped", json={"ids": [other_id]})
    assert db_one(app_module, "SELECT popped_at FROM notifications WHERE id=?", other_id)["popped_at"] is None


# ---------------------------------------------------------------------------
# Creator-Turniere: eigener Titel/Preispool, reservierte Einladungsplätze,
# Anmeldeschluss (z. B. Nosam-Turnier).
# ---------------------------------------------------------------------------
def _create_tournament(client, **extra):
    login_as(client, "admin_test_user")
    body = dict(startsAt=iso(timedelta(days=2)), teamSize=1, maxPlayers=4, minPlayers=1, entryFee=0,
                title="Nosam Turnier", prizeBreakdown="50, 35, 25, 10, 10, 5, 5, 5, 5", reservedSlots=2)
    body.update(extra)
    res = client.post("/api/admin/matches", json=body)
    assert res.status_code == 200, res.get_json()
    return res.get_json()


def _join(app_module, client, uid, round_id, invite_link=None):
    make_user(app_module, uid)
    link_epic(app_module, uid, uid.ljust(32, "0"))
    client.post("/auth/logout")
    if invite_link:
        client.get("/" + invite_link.split("/", 3)[3])
    login_as(client, uid)
    return client.post(f"/api/matches/{round_id}/join")


def test_tournament_custom_prize_title_and_links(app_module, client):
    data = _create_tournament(client)
    assert data["title"] == "Nosam Turnier"
    assert data["prizeBreakdown"] == {"1": 50, "2": 35, "3": 25, "4": 10, "5": 10, "6": 5, "7": 5, "8": 5, "9": 5} or \
        data["prizeBreakdown"] == {1: 50, 2: 35, 3: 25, 4: 10, 5: 10, 6: 5, 7: 5, 8: 5, 9: 5}
    assert "/einladung/" in data["inviteLink"]
    m = client.get(f"/api/matches/{data['id']}").get_json()["match"]
    assert m["title"] == "Nosam Turnier"
    assert m["prizePool"] == 150
    assert m["breakdown"]["1"] == 50 and m["breakdown"]["9"] == 5 and "10" not in m["breakdown"]
    assert m["reservedSlots"] == 2


def test_tournament_reserved_slots_need_invite_link(app_module, client):
    data = _create_tournament(client)
    rid, link = data["id"], data["inviteLink"]
    # 4 Plätze, 2 reserviert: ohne Link nur 2 öffentliche Plätze
    assert _join(app_module, client, "pub1", rid).status_code == 200
    assert _join(app_module, client, "pub2", rid).status_code == 200
    res = _join(app_module, client, "pub3", rid)
    assert res.status_code == 400 and "reserviert" in res.get_json()["error"]
    # mit Link: reservierte Plätze
    assert _join(app_module, client, "inv1", rid, link).status_code == 200
    assert _join(app_module, client, "inv2", rid, link).status_code == 200
    assert _join(app_module, client, "inv3", rid, link).status_code == 400  # jetzt ganz voll
    assert db_one(app_module, "SELECT via_invite FROM scrim_participants WHERE user_id='inv1'")["via_invite"] == 1
    assert db_one(app_module, "SELECT via_invite FROM scrim_participants WHERE user_id='pub1'")["via_invite"] == 0


def test_tournament_invite_holder_falls_back_to_public_slot(app_module, client):
    data = _create_tournament(client, reservedSlots=1)
    rid, link = data["id"], data["inviteLink"]
    assert _join(app_module, client, "i1", rid, link).status_code == 200
    assert _join(app_module, client, "i2", rid, link).status_code == 200  # Reserve voll -> öffentlicher Platz
    assert db_one(app_module, "SELECT via_invite FROM scrim_participants WHERE user_id='i2'")["via_invite"] == 0


def test_tournament_invalid_invite_link_redirects(client):
    res = client.get("/einladung/falsch")
    assert res.status_code == 302 and "invite=invalid" in res.headers["Location"]


def test_tournament_registration_closes(app_module, client):
    data = _create_tournament(client, registrationClosesAt=iso(timedelta(minutes=-1)))
    res = _join(app_module, client, "late1", data["id"])
    assert res.status_code == 400 and "geschlossen" in res.get_json()["error"]
    m = client.get(f"/api/matches/{data['id']}").get_json()["match"]
    assert m["registrationClosed"] is True


def test_tournament_prize_paid_out_as_payable_tokens(app_module, client):
    data = _create_tournament(client)
    rid = data["id"]
    for uid in ("w1", "w2"):
        assert _join(app_module, client, uid, rid).status_code == 200
    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{rid}/results",
                      json={"placements": [{"userId": "w1", "placement": 1}, {"userId": "w2", "placement": 9}]})
    assert res.status_code == 200
    assert db_one(app_module, "SELECT credits FROM users WHERE id='w1'")["credits"] == 50
    assert db_one(app_module, "SELECT credits FROM users WHERE id='w2'")["credits"] == 5


def test_tournament_edit_keeps_fields_and_reserved_below_max(app_module, client):
    data = _create_tournament(client)
    rid = data["id"]
    res = client.post(f"/api/admin/matches/{rid}/edit", json={"minPlayers": 2})
    assert res.status_code == 200
    row = db_one(app_module, "SELECT title, reserved_slots, prize_json FROM scrim_rounds WHERE id=?", rid)
    assert row["title"] == "Nosam Turnier" and row["reserved_slots"] == 2 and row["prize_json"]
    res = client.post(f"/api/admin/matches/{rid}/edit", json={"reservedSlots": 4})
    assert res.status_code == 400


# ---------------------------------------------------------------------------
# Mehrspiel-Turnier: Solo-Cash-Cup-Punkte + Punkte pro Kill, Gesamtwertung
# ---------------------------------------------------------------------------
def _epic(uid):
    return (uid * 32)[:32].replace("_", "a").lower() if False else uid.encode().hex().ljust(32, "0")[:32]


def _make_tournament(app_module, client, players=("p1", "p2", "p3")):
    data = _create_tournament(client, maxPlayers=100, reservedSlots=0, prizeBreakdown="50, 35, 25")
    rid = data["id"]
    for uid in players:
        make_user(app_module, uid)
        link_epic(app_module, uid, _epic(uid))
        login_as(client, uid)
        assert client.post(f"/api/matches/{rid}/join").status_code == 200
    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{rid}/make-tournament", json={"games": 4, "intervalMinutes": 35, "killPoints": 4})
    assert res.status_code == 200, res.get_json()
    return rid, res.get_json()["tournament"]


def test_make_tournament_creates_games_and_copies_players(app_module, client):
    rid, t = _make_tournament(app_module, client)
    assert len(t["rounds"]) == 4 and t["killPoints"] == 4 and t["prizePool"] == 110
    ids = [r["id"] for r in t["rounds"]]
    assert ids[0] == rid
    for gid in ids[1:]:
        assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=?", gid)["c"] == 3
    # Folgespiele stehen nicht in der Liste, Spiel 1 zeigt den Turnier-Preispool
    listed = [m["id"] for m in client.get("/api/matches").get_json()["matches"]]
    assert rid in listed and not set(ids[1:]) & set(listed)
    m = client.get(f"/api/matches/{rid}").get_json()["match"]
    assert m["tournament"]["games"] == 4 and m["prizePool"] == 110


def test_tournament_join_mirrors_into_all_games_and_followups_blocked(app_module, client):
    rid, t = _make_tournament(app_module, client)
    ids = [r["id"] for r in t["rounds"]]
    make_user(app_module, "late")
    link_epic(app_module, "late", _epic("late"))
    login_as(client, "late")
    assert client.post(f"/api/matches/{ids[2]}/join").status_code == 400
    assert client.post(f"/api/matches/{rid}/join").status_code == 200
    for gid in ids:
        assert db_one(app_module, "SELECT 1 AS x FROM scrim_participants WHERE round_id=? AND user_id='late'", gid)
    assert client.post(f"/api/matches/{rid}/leave").status_code == 200
    for gid in ids:
        assert not db_one(app_module, "SELECT 1 AS x FROM scrim_participants WHERE round_id=? AND user_id='late'", gid)


def test_tournament_points_kills_and_prizes(app_module, client):
    rid, t = _make_tournament(app_module, client)
    ids = [r["id"] for r in t["rounds"]]
    conn = sqlite3.connect(app_module.DB_PATH)
    # Spiel 1: p1 gewinnt mit 3 Kills, p2 2. (1 Kill), p3 3.; danach p2 jedes Spiel Platz 1 ohne Kills
    for e in range(3):
        conn.execute("INSERT INTO round_eliminations (round_id, eliminated_epic_id, eliminator_epic_id) VALUES (?, ?, ?)",
                     (ids[0], f"{e:032x}", _epic("p1")))
    conn.execute("INSERT INTO round_eliminations (round_id, eliminated_epic_id, eliminator_epic_id) VALUES (?, ?, ?)",
                 (ids[0], "f" * 32, _epic("p2")))
    conn.commit()
    conn.close()
    login_as(client, "admin_test_user")
    order = [("p1", "p2", "p3"), ("p2", "p1", "p3"), ("p2", "p3", "p1"), ("p2", "p1", "p3")]
    for gid, places in zip(ids, order):
        res = client.post(f"/api/admin/matches/{gid}/results",
                          json={"placements": [{"userId": u, "placement": i + 1} for i, u in enumerate(places)]})
        assert res.status_code == 200
    st = client.get(f"/api/tournaments/{t['id']}").get_json()["tournament"]["standings"]
    pts = {r["userId"]: r["total"] for r in st}
    # p1: 60+12, 53, 49, 53 = 227 ; p2: 53+4, 60, 60, 60 = 237 ; p3: 49, 49, 53, 49 = 200
    assert pts == {"p1": 227, "p2": 237, "p3": 200}
    assert [r["userId"] for r in st] == ["p2", "p1", "p3"]
    # Preise nur auf die Gesamtwertung, Einzelspiele ohne Preisgeld
    assert db_one(app_module, "SELECT credits FROM users WHERE id='p2'")["credits"] == 50
    assert db_one(app_module, "SELECT credits FROM users WHERE id='p1'")["credits"] == 35
    assert db_one(app_module, "SELECT credits FROM users WHERE id='p3'")["credits"] == 25
    # Korrektur eines Spiels bucht nur die Differenz
    res = client.post(f"/api/admin/matches/{ids[3]}/results",
                      json={"placements": [{"userId": "p1", "placement": 1}, {"userId": "p2", "placement": 3}, {"userId": "p3", "placement": 2}]})
    assert res.status_code == 200
    st = client.get(f"/api/tournaments/{t['id']}").get_json()["tournament"]["standings"]
    assert [r["userId"] for r in st] == ["p1", "p2", "p3"]
    assert db_one(app_module, "SELECT credits FROM users WHERE id='p1'")["credits"] == 50
    assert db_one(app_module, "SELECT credits FROM users WHERE id='p2'")["credits"] == 35


def test_game_win_prize_on_top_of_overall_standings(app_module, client):
    rid, t = _make_tournament(app_module, client)
    ids = [r["id"] for r in t["rounds"]]
    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/tournaments/{t['id']}", json={"gameWinPrize": 10})
    assert res.status_code == 200, res.get_json()
    out = res.get_json()["tournament"]
    assert out["gameWinPrize"] == 10 and out["prizePool"] == 110 + 4 * 10
    card = client.get(f"/api/matches/{rid}").get_json()["match"]
    assert card["tournament"]["gameWinPrize"] == 10 and card["prizePool"] == 150
    order = [("p1", "p2", "p3"), ("p2", "p1", "p3"), ("p2", "p3", "p1"), ("p2", "p1", "p3")]
    for gid, places in zip(ids, order):
        assert client.post(f"/api/admin/matches/{gid}/results",
                           json={"placements": [{"userId": u, "placement": i + 1} for i, u in enumerate(places)]}).status_code == 200
    # p2: Gesamtplatz 1 (50) + 3 Spielsiege (30); p1: Platz 2 (35) + 1 Spielsieg (10); p3: Platz 3 (25)
    assert db_one(app_module, "SELECT credits FROM users WHERE id='p2'")["credits"] == 80
    assert db_one(app_module, "SELECT credits FROM users WHERE id='p1'")["credits"] == 45
    assert db_one(app_module, "SELECT credits FROM users WHERE id='p3'")["credits"] == 25
    # Unsinnige Beträge werden abgelehnt
    res = client.post(f"/api/admin/tournaments/{t['id']}", json={"gameWinPrize": 2000})
    assert res.status_code == 400


def test_cash_cup_points_table(app_module):
    pts = app_module.CASH_CUP_PLACEMENT_POINTS
    assert (pts[1], pts[2], pts[3], pts[4], pts[5], pts[10], pts[50]) == (60, 53, 49, 47, 46, 41, 1)
    assert 51 not in pts


def test_normal_rounds_unchanged_by_tournaments(app_module, client):
    _make_tournament(app_module, client)
    make_user(app_module, "solo", credits=0)
    link_epic(app_module, "solo", _epic("solo"))
    rid = make_round(app_module, entry_fee=0)
    login_as(client, "solo")
    assert client.post(f"/api/matches/{rid}/join").status_code == 200
    login_as(client, "admin_test_user")
    client.post(f"/api/admin/matches/{rid}/results", json={"placements": [{"userId": "solo", "placement": 1}]})
    assert db_one(app_module, "SELECT credits FROM users WHERE id='solo'")["credits"] == app_module.PRIZE_BREAKDOWN[1]


def test_editing_game_one_moves_all_games_and_shares_deadline(app_module, client):
    rid, t = _make_tournament(app_module, client)
    ids = [r["id"] for r in t["rounds"]]
    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{rid}/edit", json={
        "startsAt": "2027-12-18 16:30:00", "registrationClosesAt": "2027-12-18 15:30:00", "minPlayers": 2})
    assert res.status_code == 200, res.get_json()
    rows = [db_one(app_module, "SELECT starts_at, registration_closes_at, min_players FROM scrim_rounds WHERE id=?", i) for i in ids]
    assert [r["starts_at"] for r in rows] == ["2027-12-18 16:30:00", "2027-12-18 17:05:00", "2027-12-18 17:40:00", "2027-12-18 18:15:00"]
    assert all(r["registration_closes_at"] == "2027-12-18 15:30:00" and r["min_players"] == 2 for r in rows)


def test_unregistered_lobby_players_are_struck_and_registered_move_up(app_module, client):
    # Lobby-Platzierungen 1, 4, 7 (Plätze 2, 3, 5, 6 belegt von Nicht-Angemeldeten)
    rid = make_round(app_module, entry_fee=0, min_players=1)
    conn = sqlite3.connect(app_module.DB_PATH)
    for uid, pl in (("ra", 1), ("rb", 4), ("rc", 7)):
        conn.execute("INSERT INTO users (id) VALUES (?)", (uid,))
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement) VALUES (?, ?, 'accepted', 1, ?)", (rid, uid, pl))
    conn.execute("INSERT INTO round_eliminations (round_id, eliminated_epic_id, eliminator_epic_id) VALUES (?, ?, NULL)", (rid, "e" * 32))
    conn.commit()
    round_row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone()
    conn.close()
    c2 = app_module.get_db()
    parts, resolve = app_module.resolve_round_placements(c2, c2.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone())
    got = {p["user_id"]: resolve(p)[0] for p in parts}
    c2.close()
    assert got == {"ra": 1, "rb": 2, "rc": 3}


def test_without_replay_placements_stay_as_reported(app_module):
    rid = make_round(app_module, entry_fee=0, min_players=1)
    conn = sqlite3.connect(app_module.DB_PATH)
    for uid, pl in (("na", 1), ("nb", 4)):
        conn.execute("INSERT INTO users (id) VALUES (?)", (uid,))
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement) VALUES (?, ?, 'accepted', 1, ?)", (rid, uid, pl))
    conn.commit()
    conn.close()
    c2 = app_module.get_db()
    parts, resolve = app_module.resolve_round_placements(c2, c2.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone())
    got = {p["user_id"]: resolve(p)[0] for p in parts}
    c2.close()
    assert got == {"na": 1, "nb": 4}


def test_replay_needs_ten_registered_players_to_count(app_module):
    rid = make_round(app_module, entry_fee=0, min_players=1)
    conn = sqlite3.connect(app_module.DB_PATH)
    ids = []
    for i in range(30):
        uid = f"rp{i}"
        epic = f"{i + 1:032x}"
        ids.append(epic)
        conn.execute("INSERT INTO users (id) VALUES (?)", (uid,))
        conn.execute("INSERT INTO epic_connections (user_id, epic_account_id, display_name, verified_at) VALUES (?, ?, 'x', CURRENT_TIMESTAMP)", (uid, epic))
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, ?, 'accepted', 1)", (rid, uid))
    conn.commit()
    conn.close()

    def parsed(known):
        elims = [{"eliminated": ids[i], "eliminator": None, "timeMs": 1000 + i} for i in range(1, 1 + known)]
        elims += [{"eliminated": f"{0xabc000 + j:032x}", "eliminator": None, "timeMs": 5000 + j} for j in range(40)]
        return {"totalPlayers": 90, "ownPlacement": 3, "eliminations": elims}

    c2 = app_module.get_db()
    status, detail = app_module.apply_replay_placements(c2, rid, "rp0", parsed(4))
    assert status == "no_match_found" and "nötig: mindestens 10" in detail
    status, _ = app_module.apply_replay_placements(c2, rid, "rp0", parsed(12))
    assert status == "applied"
    c2.close()


def test_match_code_only_visible_two_minutes_before_start(app_module, client):
    make_user(app_module, "codeu")
    rid = make_round(app_module, starts_at=iso(timedelta(minutes=10)))
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET match_code = 'NOSAM-CUP' WHERE id = ?", (rid,))
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'codeu', 'accepted', 1)", (rid,))
    conn.commit()
    login_as(client, "codeu")
    m = client.get(f"/api/matches/{rid}").get_json()["match"]
    assert m["matchCode"] is None and m["matchCodePending"] is True
    conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?", (iso(timedelta(minutes=1)), rid))
    conn.commit()
    conn.close()
    m = client.get(f"/api/matches/{rid}").get_json()["match"]
    assert m["matchCode"] == "NOSAM-CUP" and m["matchCodePending"] is False


def test_match_code_is_per_game_in_tournaments(app_module, client):
    rid, t = _make_tournament(app_module, client)
    ids = [r["id"] for r in t["rounds"]]
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/matches/{rid}/code", json={"code": "SPIEL-1"}).status_code == 200
    assert db_one(app_module, "SELECT match_code FROM scrim_rounds WHERE id=?", rid)["match_code"] == "SPIEL-1"
    for gid in ids[1:]:
        assert db_one(app_module, "SELECT match_code FROM scrim_rounds WHERE id=?", gid)["match_code"] is None


def test_admin_tournament_settings_update(app_module, client):
    rid, t = _make_tournament(app_module, client)
    login_as(client, "admin_test_user")
    lst = client.get("/api/admin/tournaments").get_json()["tournaments"]
    assert lst[0]["id"] == t["id"] and len(lst[0]["games_detail"]) == 4
    res = client.post(f"/api/admin/tournaments/{t['id']}", json={
        "title": "Nosam Cup", "prizeBreakdown": "60, 40, 20", "killPoints": 5, "intervalMinutes": 40,
        "startsAt": "2027-12-18 16:30:00", "registrationClosesAt": "2027-12-18 15:30:00", "minPlayers": 2,
        "reservedSlots": 10, "codes": {"1": "CODE-A", "3": "CODE-C"}})
    assert res.status_code == 200, res.get_json()
    out = res.get_json()["tournament"]
    assert out["prizePool"] == 120 and out["killPoints"] == 5 and out["title"] == "Nosam Cup"
    starts = [g["startsAt"] for g in out["games_detail"]]
    assert starts == ["2027-12-18 16:30:00", "2027-12-18 17:10:00", "2027-12-18 17:50:00", "2027-12-18 18:30:00"]
    assert [g["matchCode"] for g in out["games_detail"]] == ["CODE-A", None, "CODE-C", None]
    m = client.get(f"/api/matches/{rid}").get_json()["match"]
    assert m["prizePool"] == 120 and m["reservedSlots"] == 10
    assert client.post(f"/api/admin/tournaments/{t['id']}", json={"killPoints": 99}).status_code == 400


def test_admin_cannot_create_round_in_the_past(client):
    login_as(client, "admin_test_user")
    res = client.post("/api/admin/matches", json={"startsAt": iso(timedelta(minutes=-5)), "teamSize": 1,
                                                  "maxPlayers": 100, "minPlayers": 1, "entryFee": 0})
    assert res.status_code == 400 and "Vergangenheit" in res.get_json()["error"]


def test_open_list_keeps_finished_rounds_for_30_minutes_with_phase(app_module, client):
    live = make_round(app_module, starts_at=iso(timedelta(minutes=-10)))
    upcoming = make_round(app_module, starts_at=iso(timedelta(minutes=30)))
    recent = make_round(app_module, starts_at=iso(timedelta(minutes=-50)), status="completed")
    old = make_round(app_module, starts_at=iso(timedelta(hours=-4)), status="completed")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET completed_at = ? WHERE id = ?", (iso(timedelta(minutes=-10)), recent))
    conn.execute("UPDATE scrim_rounds SET completed_at = ? WHERE id = ?", (iso(timedelta(hours=-25)), old))
    conn.execute("INSERT INTO users (id) VALUES ('liveplayer')")
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'liveplayer', 'accepted', 1)", (live,))
    conn.execute("UPDATE scrim_rounds SET match_code = 'X' WHERE id = ?", (live,))
    conn.commit()
    conn.close()
    got = {m["id"]: m["phase"] for m in client.get("/api/matches").get_json()["matches"]}
    assert got == {live: "live", upcoming: "upcoming", recent: "finished"}


def test_tournament_stays_listed_until_30_minutes_after_last_game(app_module, client):
    rid, t = _make_tournament(app_module, client)
    ids = [r["id"] for r in t["rounds"]]
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET status = 'completed', completed_at = ? WHERE id = ?", (iso(timedelta(minutes=-5)), ids[0]))
    conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?", (iso(timedelta(minutes=-40)), ids[0]))
    conn.commit()
    m = {x["id"]: x for x in client.get("/api/matches").get_json()["matches"]}
    assert m[rid]["phase"] == "live"           # Spiel 1 fertig, Spiele 2-4 offen
    conn.execute("UPDATE scrim_rounds SET status = 'completed', completed_at = ? WHERE tournament_id = ?",
                 (iso(timedelta(minutes=-20)), t["id"]))
    conn.commit()
    m = {x["id"]: x for x in client.get("/api/matches").get_json()["matches"]}
    assert m[rid]["phase"] == "finished"
    conn.execute("UPDATE scrim_rounds SET completed_at = ? WHERE tournament_id = ?", (iso(timedelta(hours=-25)), t["id"]))
    conn.commit()
    conn.close()
    assert rid not in [x["id"] for x in client.get("/api/matches").get_json()["matches"]]


def test_my_rounds_lists_upcoming_and_played(app_module, client):
    make_user(app_module, "me1")
    a = make_round(app_module, starts_at=iso(timedelta(minutes=30)))
    b = make_round(app_module, starts_at=iso(timedelta(days=-2)), status="completed")
    c = make_round(app_module, starts_at=iso(timedelta(minutes=40)))   # nicht angemeldet
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET completed_at = ? WHERE id = ?", (iso(timedelta(days=-2)), b))
    for rid in (a, b):
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'me1', 'accepted', 1)", (rid,))
    conn.commit()
    conn.close()
    assert client.get("/api/matches?status=mine").status_code == 401
    login_as(client, "me1")
    got = [(m["id"], m["phase"]) for m in client.get("/api/matches?status=mine").get_json()["matches"]]
    assert got == [(a, "upcoming"), (b, "finished")]


def test_registered_player_sees_waiting_state_before_code_is_set(app_module, client):
    make_user(app_module, "waitu")
    rid = make_round(app_module, starts_at=iso(timedelta(minutes=30)))
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'waitu', 'accepted', 1)", (rid,))
    conn.commit()
    conn.close()
    login_as(client, "waitu")
    m = client.get(f"/api/matches/{rid}").get_json()["match"]
    assert m["matchCodeWaiting"] is True and m["matchCode"] is None
    guest = app_module.app.test_client()
    assert guest.get(f"/api/matches/{rid}").get_json()["match"]["matchCodeWaiting"] is False


def _round_with_player(app_module, starts_at, code=None, uid="pp1", **kw):
    make_user(app_module, uid)
    rid = make_round(app_module, starts_at=starts_at, min_players=1, **kw)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, ?, 'accepted', 1)", (rid, uid))
    if code:
        conn.execute("UPDATE scrim_rounds SET match_code = ?, match_code_set_at = ? WHERE id = ?", (code, iso(timedelta(hours=-1)), rid))
    conn.commit()
    conn.close()
    return rid


def test_round_without_key_is_postponed_not_cancelled(app_module, client):
    rid = _round_with_player(app_module, iso(timedelta(minutes=-11)))
    before = db_one(app_module, "SELECT starts_at FROM scrim_rounds WHERE id=?", rid)["starts_at"]
    client.get("/api/matches")
    row = db_one(app_module, "SELECT status, starts_at, postponed_count FROM scrim_rounds WHERE id=?", rid)
    assert row["status"] == "open" and row["postponed_count"] == 1
    from datetime import datetime as _dt
    assert (_dt.strptime(row["starts_at"], FMT) - _dt.strptime(before, FMT)).total_seconds() == 1800
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='pp1' AND type='match_postponed'")["c"] == 1
    # innerhalb der 10 Minuten passiert nichts
    rid2 = _round_with_player(app_module, iso(timedelta(minutes=-5)), uid="pp2")
    client.get("/api/matches")
    assert db_one(app_module, "SELECT postponed_count FROM scrim_rounds WHERE id=?", rid2)["postponed_count"] == 0


def test_too_few_players_hold_the_round_and_a_manual_cancel_shows_in_my_rounds(app_module, client):
    make_user(app_module, "cx")
    rid = make_round(app_module, starts_at=iso(timedelta(minutes=-1)), min_players=5)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'cx', 'accepted', 1)", (rid,))
    conn.commit()
    conn.close()
    client.get("/api/matches")
    assert db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", rid)["status"] == "open"
    login_as(client, "cx")
    got = [(m["id"], m["phase"]) for m in client.get("/api/matches?status=mine").get_json()["matches"]]
    assert got == [(rid, "held")]
    # der Veranstalter senkt die Mindestteilnehmer -> der Aufschub erledigt sich von selbst
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET min_players = 1, match_code = 'K' WHERE id = ?", (rid,))
    conn.commit()
    conn.close()
    client.get("/api/matches")
    assert db_one(app_module, "SELECT held_reason FROM scrim_rounds WHERE id=?", rid)["held_reason"] is None
    _admin_cancel(app_module, rid)
    got = [(m["id"], m["phase"]) for m in client.get("/api/matches?status=mine").get_json()["matches"]]
    assert got == [(rid, "cancelled")]


def test_key_disappears_12_minutes_after_showing(app_module, client):
    rid = _round_with_player(app_module, iso(timedelta(minutes=-9)), code="KEY-1", uid="kv1")
    login_as(client, "kv1")
    m = client.get(f"/api/matches/{rid}").get_json()["match"]
    assert m["matchCode"] == "KEY-1"
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?", (iso(timedelta(minutes=-11)), rid))
    conn.commit()
    conn.close()
    m = client.get(f"/api/matches/{rid}").get_json()["match"]
    assert m["matchCode"] is None and m["matchCodeExpired"] is True


def test_tournament_key_card_moves_on_to_next_game(app_module, client):
    rid, t = _make_tournament(app_module, client)
    ids = [r["id"] for r in t["rounds"]]
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ?, match_code = 'G1', match_code_set_at = ? WHERE id = ?",
                 (iso(timedelta(minutes=-20)), iso(timedelta(hours=-1)), ids[0]))
    conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?", (iso(timedelta(minutes=15)), ids[1]))
    conn.commit()
    login_as(client, "p1")
    m = client.get(f"/api/matches/{rid}").get_json()["match"]
    assert m.get("matchCodeIdle") is True and m["matchCode"] is None
    conn.execute("UPDATE scrim_rounds SET starts_at = ?, match_code = 'G2', match_code_set_at = ? WHERE id = ?",
                 (iso(timedelta(minutes=1)), iso(timedelta(minutes=-1)), ids[1]))
    conn.commit()
    conn.close()
    m = client.get(f"/api/matches/{rid}").get_json()["match"]
    assert m["matchCodeGame"] == 2 and m["matchCode"] == "G2"


def test_postponing_a_tournament_game_moves_the_later_games(app_module, client):
    rid, t = _make_tournament(app_module, client)
    ids = [r["id"] for r in t["rounds"]]
    starts = [db_one(app_module, "SELECT starts_at FROM scrim_rounds WHERE id=?", i)["starts_at"] for i in ids]
    conn = sqlite3.connect(app_module.DB_PATH)
    for n, i in enumerate(ids):        # das Turnier läuft gerade: Spiel 1 vor 11 Minuten, die übrigen im 35-Minuten-Takt
        conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?", (iso(timedelta(minutes=-11 + 35 * n)), i))
    conn.commit()
    conn.close()
    starts = [db_one(app_module, "SELECT starts_at FROM scrim_rounds WHERE id=?", i)["starts_at"] for i in ids]
    client.get("/api/matches")
    from datetime import datetime as _dt
    after = [db_one(app_module, "SELECT starts_at FROM scrim_rounds WHERE id=?", i)["starts_at"] for i in ids]
    for a, b in zip(starts[1:], after[1:]):
        assert (_dt.strptime(b, FMT) - _dt.strptime(a, FMT)).total_seconds() == 1800


def test_admin_tournament_shows_invite_counts(app_module, client):
    data = _create_tournament(client, maxPlayers=10, reservedSlots=3)
    rid = data["id"]
    assert _join(app_module, client, "ic1", rid, data["inviteLink"]).status_code == 200
    assert _join(app_module, client, "ic2", rid).status_code == 200
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/matches/{rid}/make-tournament", json={"games": 2}).status_code == 200
    t = client.get("/api/admin/tournaments").get_json()["tournaments"][0]
    assert (t["inviteJoined"], t["publicJoined"], t["reservedSlots"]) == (1, 1, 3)


def test_invite_link_for_already_registered_player_changes_nothing(app_module, client):
    data = _create_tournament(client, maxPlayers=10, reservedSlots=3)
    rid = data["id"]
    assert _join(app_module, client, "already1", rid).status_code == 200      # öffentlich angemeldet
    res = client.get("/" + data["inviteLink"].split("/", 3)[3])
    assert res.status_code == 302 and "invite=already" in res.headers["Location"]
    with client.session_transaction() as sess:
        assert str(rid) not in (sess.get("round_invites") or {})
    assert client.post(f"/api/matches/{rid}/join").status_code == 400
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=? AND user_id='already1'", rid)["c"] == 1
    assert db_one(app_module, "SELECT via_invite FROM scrim_participants WHERE round_id=? AND user_id='already1'", rid)["via_invite"] == 0


# ---------------------------------------------------------------------------
# Betriebs-Szenarien: Replay ist maßgeblich (Fremde, Fälschungen, Reihenfolge)
# ---------------------------------------------------------------------------
def _ep(n):
    return f"{n:032x}"


def _lobby_round(app_module, users, **kw):
    """Offene Solo-Runde, users = {user_id: epic-nummer}; alle angemeldet + aktiviert."""
    rid = make_round(app_module, starts_at=iso(timedelta(minutes=-10)), entry_fee=0, min_players=1, **kw)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET match_code = 'K', match_code_set_at = ? WHERE id = ?", (iso(timedelta(minutes=-12)), rid))
    for uid, n in users.items():
        conn.execute("INSERT OR IGNORE INTO users (id) VALUES (?)", (uid,))
        conn.execute("INSERT OR IGNORE INTO epic_connections (user_id, epic_account_id, display_name, verified_at) VALUES (?, ?, 'x', CURRENT_TIMESTAMP)", (uid, _ep(n)))
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, checked_in_at) VALUES (?, ?, 'accepted', 1, ?)",
                     (rid, uid, iso(timedelta(minutes=-20))))
    conn.commit()
    conn.close()
    return rid


def _ranks(app_module, rid):
    c = app_module.get_db()
    parts, resolve = app_module.resolve_round_placements(c, c.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone())
    out = {p["user_id"]: resolve(p)[0] for p in parts}
    c.close()
    return out


def _apply(app_module, rid, uploader, parsed, **kw):
    c = app_module.get_db()
    res = app_module.apply_replay_placements(c, rid, uploader, parsed, **kw)
    c.close()
    return res


def _elims(seq, start=1000):
    """seq = [(eliminated, eliminator), ...] als Epic-Nummern."""
    return [{"eliminated": _ep(a), "eliminator": _ep(b) if b else None, "timeMs": start + i * 1000} for i, (a, b) in enumerate(seq)]


def test_unregistered_winner_is_struck_and_round_still_finishes(app_module, client):
    rid = _lobby_round(app_module, {"a": 1, "b": 2, "c": 3})
    # Lobby: a, b, c + Fremde 91, 92, 93. Reihenfolge raus: c, 91, b, 92, a -- Fremder 93 gewinnt.
    parsed = {"ownPlacement": 2, "totalPlayers": 6,
              "eliminations": _elims([(3, 91), (91, 1), (2, 93), (92, 1), (1, 93)])}
    assert _apply(app_module, rid, "a", parsed)[0] == "applied"
    # Gratisrunde: echter Platz im Spiel -- die Plätze der Fremden (1, 3, 5) bleiben frei ("❔")
    assert _ranks(app_module, rid) == {"a": 2, "b": 4, "c": 6}
    row = db_one(app_module, "SELECT finished_at, replay_complete FROM scrim_rounds WHERE id=?", rid)
    assert row["finished_at"] and row["replay_complete"] == 1


def test_fake_client_report_does_not_count_when_not_in_lobby(app_module, client):
    rid = _lobby_round(app_module, {"a": 1, "b": 2, "faker": 77})
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_participants SET placement = 1, auto_reported = 1 WHERE round_id = ? AND user_id = 'faker'", (rid,))
    conn.commit()
    conn.close()
    parsed = {"ownPlacement": 1, "totalPlayers": 2, "eliminations": _elims([(2, 1)])}
    assert _apply(app_module, rid, "a", parsed)[0] == "applied"
    assert _ranks(app_module, rid) == {"a": 1, "b": 2, "faker": None}


def test_replay_order_beats_inexact_client_reports(app_module, client):
    rid = _lobby_round(app_module, {"a": 1, "b": 2, "c": 3, "w": 4})
    conn = sqlite3.connect(app_module.DB_PATH)
    # Clients melden ungenau: c meldet 2 (zu gut), b meldet 4 (zu schlecht)
    conn.execute("UPDATE scrim_participants SET placement = 2, auto_reported = 1 WHERE round_id = ? AND user_id = 'c'", (rid,))
    conn.execute("UPDATE scrim_participants SET placement = 4, auto_reported = 1 WHERE round_id = ? AND user_id = 'b'", (rid,))
    conn.commit()
    conn.close()
    parsed = {"ownPlacement": 1, "totalPlayers": 4, "eliminations": _elims([(3, 4), (2, 4), (1, 4)])}
    _apply(app_module, rid, "w", parsed)
    assert _ranks(app_module, rid) == {"w": 1, "a": 2, "b": 3, "c": 4}


def test_short_replay_never_overwrites_the_long_one_and_kills_count(app_module, client):
    rid = _lobby_round(app_module, {"a": 1, "b": 2, "c": 3, "w": 4})
    full = {"ownPlacement": 1, "totalPlayers": 4, "eliminations": _elims([(3, 4), (2, 4), (1, 1)])}   # a: Selbst-Eliminierung
    short = {"ownPlacement": 4, "totalPlayers": 4, "eliminations": _elims([(3, 4)])}
    assert _apply(app_module, rid, "w", full)[0] == "applied"
    _apply(app_module, rid, "c", short)
    rows = db_one(app_module, "SELECT COUNT(*) AS c, SUM(eliminator_epic_id IS NOT NULL) AS k FROM round_eliminations WHERE round_id=?", rid)
    assert rows["c"] == 3 and rows["k"] == 2          # 2 Kills von w, Selbst-Eliminierung zählt nicht
    # umgekehrte Reihenfolge: erst kurz, dann lang -> das lange ersetzt
    rid2 = _lobby_round(app_module, {"a2": 11, "b2": 12, "c2": 13, "w2": 14})
    f2 = {"ownPlacement": 1, "totalPlayers": 4, "eliminations": _elims([(13, 14), (12, 14), (11, 14)])}
    s2 = {"ownPlacement": 4, "totalPlayers": 4, "eliminations": _elims([(13, 14)])}
    _apply(app_module, rid2, "c2", s2)
    _apply(app_module, rid2, "w2", f2)
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM round_eliminations WHERE round_id=?", rid2)["c"] == 3
    assert _ranks(app_module, rid2) == {"w2": 1, "a2": 2, "b2": 3, "c2": 4}


def test_replay_of_another_match_is_rejected_once_one_is_stored(app_module, client):
    rid = _lobby_round(app_module, {"a": 1, "b": 2, "c": 3, "w": 4})
    _apply(app_module, rid, "w", {"ownPlacement": 1, "totalPlayers": 4, "eliminations": _elims([(3, 4), (2, 4), (1, 4)])})
    status, _ = _apply(app_module, rid, "c", {"ownPlacement": 1, "totalPlayers": 4, "eliminations": _elims([(1, 3), (2, 3), (4, 3)])})
    assert status == "no_match_found"
    assert _ranks(app_module, rid) == {"w": 1, "a": 2, "b": 3, "c": 4}


def _live_tournament(app_module, client, players):
    data = _create_tournament(client, maxPlayers=100, reservedSlots=0, prizeBreakdown="50, 35, 25")
    rid = data["id"]
    for i, uid in enumerate(players):
        make_user(app_module, uid)
        link_epic(app_module, uid, _ep(i + 1))
        login_as(client, uid)
        assert client.post(f"/api/matches/{rid}/join").status_code == 200
    login_as(client, "admin_test_user")
    t = client.post(f"/api/admin/matches/{rid}/make-tournament", json={"games": 4, "intervalMinutes": 35, "killPoints": 4}).get_json()["tournament"]
    ids = [r["id"] for r in t["rounds"]]
    conn = sqlite3.connect(app_module.DB_PATH)
    # Spiel 1 läuft seit 40 Min, Spiel 2 ist seit 5 Min dran, 3 und 4 kommen noch
    for gid, off in zip(ids, (-40, -5, 30, 65)):
        conn.execute("UPDATE scrim_rounds SET starts_at = ?, match_code = 'K', match_code_set_at = ? WHERE id = ?",
                     (iso(timedelta(minutes=off)), iso(timedelta(minutes=off - 2)), gid))
    conn.execute("UPDATE scrim_participants SET checked_in_at = ? WHERE round_id IN (%s)" % ",".join("?" * 4),
                 (iso(timedelta(minutes=-60)), *ids))
    conn.commit()
    conn.close()
    return t, ids


def test_tournament_replays_are_routed_to_the_right_game(app_module, client):
    t, ids = _live_tournament(app_module, client, ["p1", "p2", "p3", "p4"])
    g1 = {"ownPlacement": 1, "totalPlayers": 4, "lengthMs": 35 * 60 * 1000, "eliminations": _elims([(4, 1), (3, 1), (2, 1)])}
    g2 = {"ownPlacement": 1, "totalPlayers": 4, "lengthMs": 2 * 60 * 1000, "eliminations": _elims([(1, 2), (3, 2), (4, 2)])}
    g1_short = {"ownPlacement": 4, "totalPlayers": 4, "lengthMs": 60 * 1000, "eliminations": _elims([(4, 1)])}
    # Client rät falsch (alles an Spiel 2 / Spiel 1) -- der Server sortiert selbst
    assert _apply(app_module, ids[1], "p1", g1)[0] == "applied"
    assert _apply(app_module, ids[0], "p2", g2)[0] == "applied"
    _apply(app_module, ids[3], "p4", g1_short)
    n = lambda gid: db_one(app_module, "SELECT COUNT(*) AS c FROM round_eliminations WHERE round_id=?", gid)["c"]
    assert [n(i) for i in ids] == [3, 3, 0, 0]
    assert _ranks(app_module, ids[0]) == {"p1": 1, "p2": 2, "p3": 3, "p4": 4}
    assert _ranks(app_module, ids[1]) == {"p2": 1, "p4": 2, "p3": 3, "p1": 4}
    st = {r["userId"]: r for r in client.get(f"/api/tournaments/{t['id']}").get_json()["tournament"]["standings"]}
    assert st["p1"]["kills"] == 3 and st["p2"]["kills"] == 3
    assert st["p1"]["total"] == 60 + 12 + 47 and st["p2"]["total"] == 53 + 60 + 12


def test_tournament_client_report_goes_to_the_running_game(app_module, client):
    t, ids = _live_tournament(app_module, client, ["p1", "p2"])
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET finished_at = ? WHERE id = ?", (iso(timedelta(minutes=-10)), ids[0]))
    conn.commit()
    conn.close()
    app_module.CLIENT_EXE_PATH.parent.mkdir(parents=True, exist_ok=True)
    app_module.CLIENT_EXE_PATH.write_bytes(b"dummy")
    login_as(client, "p1")
    code = re.search(r"_([A-HJ-NP-Z2-9]{16})_", client.get("/client/download").headers["Content-Disposition"]).group(1)
    guest = app_module.app.test_client()
    token = guest.post("/api/client/pair/exchange", json={"code": code, "label": "Test"}).get_json()["token"]
    # Client meint "Spiel 1" (z. B. wegen Verspätung) -- Spiel 1 ist aber vorbei, Spiel 2 läuft
    res = guest.post(f"/api/client/matches/{ids[0]}/report", headers={"Authorization": f"Bearer {token}"}, json={"placement": 2})
    assert res.status_code == 200, res.get_json()
    assert db_one(app_module, "SELECT placement FROM scrim_participants WHERE round_id=? AND user_id='p1'", ids[1])["placement"] == 2
    assert db_one(app_module, "SELECT placement FROM scrim_participants WHERE round_id=? AND user_id='p1'", ids[0])["placement"] is None


def test_cancelled_tournament_game_does_not_block_payout(app_module, client):
    rid, t = _make_tournament(app_module, client)
    ids = [r["id"] for r in t["rounds"]]
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET status = 'cancelled' WHERE id = ?", (ids[3],))
    conn.commit()
    conn.close()
    login_as(client, "admin_test_user")
    for gid in ids[:3]:
        assert client.post(f"/api/admin/matches/{gid}/results", json={"placements": [
            {"userId": "p1", "placement": 1}, {"userId": "p2", "placement": 2}, {"userId": "p3", "placement": 3}]}).status_code == 200
    assert db_one(app_module, "SELECT credits FROM users WHERE id='p1'")["credits"] == 50


def test_cannot_join_after_start_or_unlink_epic_while_registered(app_module, client):
    make_user(app_module, "late2")
    link_epic(app_module, "late2", _ep(500))
    rid = make_round(app_module, starts_at=iso(timedelta(minutes=-1)), entry_fee=0, min_players=1)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET match_code='K' WHERE id=?", (rid,))
    conn.execute("INSERT INTO users (id) VALUES ('holder')")
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'holder', 'accepted', 1)", (rid,))
    conn.commit()
    conn.close()
    login_as(client, "late2")
    res = client.post(f"/api/matches/{rid}/join")
    assert res.status_code == 400 and "begonnen" in res.get_json()["error"]
    rid2 = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=0, min_players=1)
    assert client.post(f"/api/matches/{rid2}/join").status_code == 200
    res = client.post("/api/epic/disconnect")
    assert res.status_code == 400


def test_round_without_key_is_held_after_max_postpones(app_module, client):
    rid = _round_with_player(app_module, iso(timedelta(minutes=-11)), uid="mp1")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET postponed_count = ? WHERE id = ?", (app_module.MAX_AUTO_POSTPONES, rid))
    conn.commit()
    conn.close()
    client.get("/api/matches")
    row = db_one(app_module, "SELECT status, held_reason FROM scrim_rounds WHERE id=?", rid)
    assert row["status"] == "open" and row["held_reason"] == "nokey"
    # Schlüssel kommt doch noch -> es geht weiter
    login_as(client, "admin_test_user")
    client.post(f"/api/admin/matches/{rid}/code", json={"code": "LATE"})
    client.get("/api/matches")
    assert db_one(app_module, "SELECT held_reason FROM scrim_rounds WHERE id=?", rid)["held_reason"] is None


# ---------------------------------------------------------------------------
# Duo/Trio: Team-Rang aus dem Replay (inkl. Wiederbelebungen) und Team-Turniere
# ---------------------------------------------------------------------------
def _duo_lobby(app_module, teams):
    """teams = {name: (owner_uid, epic_no, mate_uid, epic_no)} -> offene Duo-Runde."""
    rid = make_round(app_module, starts_at=iso(timedelta(minutes=-10)), entry_fee=0, min_players=1, team_size=2)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET match_code = 'K', match_code_set_at = ? WHERE id = ?", (iso(timedelta(minutes=-12)), rid))
    ids = {}
    for name, (o, eo, m, em) in teams.items():
        tid = conn.execute("INSERT INTO teams (name, owner_id, size) VALUES (?, ?, 2)", (name, o)).lastrowid
        ids[name] = tid
        for uid, e in ((o, eo), (m, em)):
            conn.execute("INSERT OR IGNORE INTO users (id, username) VALUES (?, ?)", (uid, uid))
            conn.execute("INSERT INTO team_members (team_id, user_id) VALUES (?, ?)", (tid, uid))
            conn.execute("INSERT OR IGNORE INTO epic_connections (user_id, epic_account_id, display_name, verified_at) VALUES (?, ?, 'x', CURRENT_TIMESTAMP)", (uid, _ep(e)))
            conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, team_id) VALUES (?, ?, 'accepted', 1, ?)", (rid, uid, tid))
    conn.commit()
    conn.close()
    return rid, ids


def _ev(eliminated, eliminator, sec):
    return {"eliminated": _ep(eliminated), "eliminator": _ep(eliminator) if eliminator else None, "timeMs": sec * 1000}


def test_duo_ranking_handles_reboots_survivors_and_intruders(app_module, client):
    rid, _ = _duo_lobby(app_module, {"T1": ("a", 1, "b", 2), "T2": ("c", 3, "d", 4), "T3": ("e", 5, "f", 6)})
    parsed = {"ownPlacement": 2, "totalPlayers": 8, "eliminations": [
        _ev(1, 91, 10),      # a stirbt früh ... wird wiederbelebt
        _ev(6, 91, 50),      # f (T3) stirbt, e spielt allein weiter
        _ev(3, 5, 100), _ev(4, 5, 200),     # T2 raus bei 200 s
        _ev(91, 1, 250),     # a lebt wieder und macht einen Kill
        _ev(92, 5, 260),     # Fremden-Duo 91/92 raus
        _ev(2, 5, 290), _ev(1, 5, 300),     # T1 raus bei 300 s (a zum zweiten Mal)
    ]}
    assert _apply(app_module, rid, "a", parsed)[0] == "applied"
    r = _ranks(app_module, rid)
    assert (r["e"], r["f"]) == (1, 1)      # T3: e nie ausgeschieden und mit Kills -> lebt, Sieger
    assert (r["a"], r["b"]) == (2, 2)      # T1 raus bei 300 s (nicht bei a's erstem Tod)
    assert (r["c"], r["d"]) == (3, 3)


def test_duo_team_with_rebooted_member_alive_after_last_death_is_survivor(app_module, client):
    rid, _ = _duo_lobby(app_module, {"T1": ("a", 1, "b", 2), "T2": ("c", 3, "d", 4)})
    # T1: beide sind je einmal gestorben und wurden wiederbelebt; a macht 60 s nach
    # seinem letzten Tod noch einen Kill -> T1 lebt am Ende noch (Sieger), T2 ist raus.
    parsed = {"ownPlacement": 2, "totalPlayers": 4, "eliminations": [
        _ev(1, 3, 20), _ev(2, 4, 40), _ev(3, 2, 90), _ev(4, 1, 100),
    ]}
    assert _apply(app_module, rid, "c", parsed)[0] == "applied"
    r = _ranks(app_module, rid)
    assert (r["a"], r["b"], r["c"], r["d"]) == (1, 1, 2, 2)


def _duo_users(app_module, client, n_teams):
    teams = []
    for i in range(n_teams):
        o, m = f"o{i}", f"m{i}"
        make_user(app_module, o, username=o)
        make_user(app_module, m, username=m)
        link_epic(app_module, o, _ep(10 + 2 * i))
        link_epic(app_module, m, _ep(11 + 2 * i))
        teams.append((o, m, _make_duo(app_module, o, m, name=f"Duo{i}")))
    return teams


def test_duo_tournament_registration_points_kills_and_prize_split(app_module, client):
    login_as(client, "admin_test_user")
    data = client.post("/api/admin/matches", json=dict(
        startsAt=iso(timedelta(days=2)), teamSize=2, maxPlayers=100, minPlayers=2, entryFee=0,
        title="Duo Cup", prizeBreakdown="51, 30")).get_json()
    rid = data["id"]
    teams = _duo_users(app_module, client, 3)
    # Team 0 meldet sich VOR der Umwandlung an, Team 1 und 2 danach
    login_as(client, "o0")
    assert client.post(f"/api/matches/{rid}/join", json={"teamId": teams[0][2]}).status_code == 200
    login_as(client, "admin_test_user")
    t = client.post(f"/api/admin/matches/{rid}/make-tournament", json={"games": 2, "intervalMinutes": 35, "killPoints": 4}).get_json()["tournament"]
    ids = [r["id"] for r in t["rounds"]]
    assert t["teamSize"] == 2
    for o, m, tid in teams[1:]:
        login_as(client, o)
        assert client.post(f"/api/matches/{rid}/join", json={"teamId": tid}).status_code == 200
    # Gratis-Turnier: Mitglieder (mit Epic) sind sofort dabei -- keine Anfrage, nur ein Hinweis
    for o, m, tid in teams:
        login_as(client, m)
        assert client.get("/api/matches/requests").get_json()["requests"] == []
        assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id=? AND type='match_joined'", m)["c"] == 1
    for gid in ids:
        rows = db_one(app_module, "SELECT COUNT(*) AS c, SUM(status='accepted') AS a, COUNT(DISTINCT team_id) AS t FROM scrim_participants WHERE round_id=?", gid)
        assert (rows["c"], rows["a"], rows["t"]) == (6, 6, 3)

    conn = sqlite3.connect(app_module.DB_PATH)
    for gid, off in zip(ids, (-40, -5)):
        conn.execute("UPDATE scrim_rounds SET starts_at = ?, match_code = 'K', match_code_set_at = ? WHERE id = ?",
                     (iso(timedelta(minutes=off)), iso(timedelta(minutes=off - 2)), gid))
    conn.commit()
    conn.close()
    E = lambda i, mate=False: 10 + 2 * i + (1 if mate else 0)
    # Spiel 1: Duo0 gewinnt (o0 mit 3 Kills, m0 mit 1), Duo1 Zweiter, Duo2 Dritter
    g1 = {"ownPlacement": 1, "totalPlayers": 6, "lengthMs": 35 * 60 * 1000, "eliminations": [
        _ev(E(2), E(0), 100), _ev(E(2, True), E(0), 110), _ev(E(1), E(0), 200), _ev(E(1, True), E(0, True), 210)]}
    # Spiel 2: Duo1 gewinnt (o1 mit 3 Kills), Duo2 Zweiter (m2 scheidet ohne Gegner aus), Duo0 Dritter
    g2 = {"ownPlacement": 1, "totalPlayers": 6, "lengthMs": 2 * 60 * 1000, "eliminations": [
        _ev(E(0), E(1), 50), _ev(E(0, True), E(1), 60), _ev(E(2), E(1), 300), _ev(E(2, True), None, 310)]}
    assert _apply(app_module, ids[0], "o0", g1)[0] == "applied"
    assert _apply(app_module, ids[0], "o1", g2)[0] == "applied"      # Client rät Spiel 1 -> Server: Spiel 2
    st = client.get(f"/api/tournaments/{t['id']}").get_json()["tournament"]["standings"]
    by = {r["username"]: r for r in st}
    assert by["Duo0"]["total"] == (60 + 16) + 49 and by["Duo0"]["kills"] == 4
    assert by["Duo1"]["total"] == 53 + (60 + 12) and by["Duo1"]["kills"] == 3   # punktgleich mit Duo0 -> mehr Kills entscheidet
    assert by["Duo2"]["total"] == 49 + 53
    assert [m["username"] for m in by["Duo0"]["members"]] == ["o0", "m0"]
    assert [r["username"] for r in st] == ["Duo0", "Duo1", "Duo2"]

    login_as(client, "admin_test_user")
    for gid in ids:                                   # beide Spiele abschließen
        conn = sqlite3.connect(app_module.DB_PATH)
        conn.execute("UPDATE scrim_rounds SET finished_at = ? WHERE id = ?", (iso(timedelta(minutes=-20)), gid))
        conn.commit()
        conn.close()
    client.get("/api/matches")                        # löst den Auto-Abschluss aus
    assert [db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", g)["status"] for g in ids] == ["completed", "completed"]
    credits = lambda u: db_one(app_module, "SELECT credits FROM users WHERE id=?", u)["credits"]
    # 51 Tokens für Duo0: 26 an den Owner (Rest), 25 an den Mate; 30 für Duo1: 15 / 15
    assert (credits("o0"), credits("m0"), credits("o1"), credits("m1"), credits("o2")) == (26, 25, 15, 15, 0)


def test_same_match_fingerprint(app_module):
    sig = lambda ev: app_module._elim_signature(ev)
    full = _elims([(3, 4), (2, 4), (1, 4)], start=60_000)
    # dasselbe Match aus einem anderen Replay: nur der Anfang, um 12 s versetzter Aufnahmebeginn
    prefix = _elims([(3, 4), (2, 4)], start=72_000)
    assert app_module._same_match(sig(full), sig(prefix)) == 2
    # nur EINE Eliminierung (der zuerst Ausgeschiedene lädt sofort hoch) -> passt weiter
    assert app_module._same_match(sig(_elims([(3, 4)])), sig(full)) == 1
    # anderes Match mit denselben Spielern: andere Eliminierer
    assert app_module._same_match(sig(full), sig(_elims([(3, 1), (2, 1), (4, 1)], start=60_000))) == 0
    # anderes Match, zufällig dieselbe Reihenfolge und dieselben Eliminierer, aber andere Abstände
    other = [{"eliminated": _ep(3), "eliminator": _ep(4), "timeMs": 10_000},
             {"eliminated": _ep(2), "eliminator": _ep(4), "timeMs": 400_000},
             {"eliminated": _ep(1), "eliminator": _ep(4), "timeMs": 900_000}]
    assert app_module._same_match(sig(full), sig(other)) == 0
    # kürzeres Replay mit Spielern, die im längeren gar nicht ausscheiden -> anderes Match
    assert app_module._same_match(sig(full), sig(_elims([(7, 8), (9, 8)]))) == 0
    assert app_module._same_match({}, sig(full)) is None


def test_first_short_replay_is_replaced_by_the_full_one_of_the_same_match(app_module, client):
    rid = _lobby_round(app_module, {"a": 1, "b": 2, "c": 3, "w": 4})
    # c scheidet als Erster aus und lädt sofort hoch (nur seine eigene Eliminierung)
    assert _apply(app_module, rid, "c", {"ownPlacement": 4, "totalPlayers": 4, "eliminations": _elims([(3, 4)], start=30_000)})[0] in ("applied", "nothing_written")
    assert db_one(app_module, "SELECT replay_complete FROM scrim_rounds WHERE id=?", rid)["replay_complete"] == 0
    full = {"ownPlacement": 1, "totalPlayers": 4, "eliminations": _elims([(3, 4), (2, 4), (1, 4)], start=41_000)}
    assert _apply(app_module, rid, "w", full)[0] == "applied"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM round_eliminations WHERE round_id=?", rid)["c"] == 3
    assert _ranks(app_module, rid) == {"w": 1, "a": 2, "b": 3, "c": 4}
    assert db_one(app_module, "SELECT finished_at FROM scrim_rounds WHERE id=?", rid)["finished_at"]


def test_client_latest_version_comes_from_the_built_exe(app_module, client):
    assert client.get("/api/client/info").get_json()["latestVersion"] == app_module.CLIENT_LATEST_VERSION
    app_module.CLIENT_VERSION_PATH.parent.mkdir(parents=True, exist_ok=True)
    app_module.CLIENT_VERSION_PATH.write_text("1.0.4\n", encoding="utf-8")
    assert client.get("/api/client/info").get_json()["latestVersion"] == "1.0.4"
    app_module.CLIENT_VERSION_PATH.write_text("kaputt", encoding="utf-8")      # unlesbar -> Rückfall
    assert client.get("/api/client/info").get_json()["latestVersion"] == app_module.CLIENT_LATEST_VERSION


def test_paired_client_downloads_the_update_with_checksum(app_module, client, tmp_path, monkeypatch):
    exe = tmp_path / "ScrimPassClient.exe"
    monkeypatch.setattr(app_module, "CLIENT_EXE_PATH", exe)
    info = client.get("/api/client/info").get_json()
    assert info["sha256"] is None and info["updateUrl"] is None          # noch keine Datei
    exe.write_bytes(b"MZ neue version")
    info = client.get("/api/client/info").get_json()
    assert info["sha256"] == hashlib.sha256(b"MZ neue version").hexdigest() and info["size"] == 15
    assert client.get(info["updateUrl"]).status_code == 401              # nur mit Client-Token
    make_user(app_module, "up1")
    headers = {"Authorization": f"Bearer {_pair_client_token(app_module, client, 'up1')}"}
    res = client.get(info["updateUrl"], headers=headers)
    assert res.status_code == 200 and res.data == b"MZ neue version"
    exe.write_bytes(b"MZ noch neuer")                                    # neue Datei -> neue Prüfsumme
    assert client.get("/api/client/info").get_json()["sha256"] == hashlib.sha256(b"MZ noch neuer").hexdigest()


def test_incomplete_replay_never_ranks_anyone_too_high(app_module, client):
    """Der Uploader scheidet als Sechster aus, fünf leben noch -- wer davon angemeldet
    ist, weiß der Server nicht. Die Ausgeschiedenen dürfen deshalb NICHT auf die
    Plätze 1-5 aufrücken (sonst bekäme der Sechste das Preisgeld des Ersten)."""
    users = {f"u{n}": n for n in range(1, 11)}
    rid = _lobby_round(app_module, users)
    part = {"ownPlacement": 6, "totalPlayers": 10,
            "eliminations": _elims([(10, 1), (9, 1), (8, None), (7, None), (6, 1)])}
    assert _apply(app_module, rid, "u6", part)[0] == "applied"
    r = _ranks(app_module, rid)
    assert (r["u6"], r["u7"], r["u8"], r["u9"], r["u10"]) == (6, 7, 8, 9, 10)
    assert r["u1"] == 5                      # lebt nachweislich (Kills), Platz unter den Lebenden offen -> schlechtester
    assert [r[f"u{n}"] for n in (2, 3, 4, 5)] == [None] * 4
    assert db_one(app_module, "SELECT finished_at, replay_complete FROM scrim_rounds WHERE id=?", rid)["finished_at"] is None
    # später kommt das Replay des Siegers: jetzt steht alles exakt fest
    full = {"ownPlacement": 1, "totalPlayers": 10, "eliminations": _elims(
        [(10, 1), (9, 1), (8, None), (7, None), (6, 1), (5, 2), (4, 2), (3, 1), (2, 1)])}
    assert _apply(app_module, rid, "u1", full)[0] == "applied"
    assert _ranks(app_module, rid) == {f"u{n}": n for n in range(1, 11)}


def test_incomplete_replay_with_intruders_stays_on_the_safe_side(app_module, client):
    rid = _lobby_round(app_module, {f"u{n}": n for n in range(1, 9)})          # 8 Angemeldete + 2 Fremde (91, 92)
    part = {"ownPlacement": 6, "totalPlayers": 10,
            "eliminations": _elims([(92, 1), (8, None), (91, None), (7, None), (6, 1)])}
    assert _apply(app_module, rid, "u6", part)[0] == "applied"
    r = _ranks(app_module, rid)
    assert (r["u6"], r["u7"], r["u8"], r["u1"]) == (6, 7, 8, 5)


# ---------------------------------------------------------------------------
# Kompletter Ablauf eines Turniers: von der Anmeldung bis es aus der Liste fällt
# ---------------------------------------------------------------------------
def _advance(app_module, minutes):
    """Lässt Zeit vergehen: alle gespeicherten Zeitpunkte der Runden rücken um
    'minutes' Minuten in die Vergangenheit."""
    conn = sqlite3.connect(app_module.DB_PATH)
    for col in ("starts_at", "registration_closes_at", "match_code_set_at", "finished_at", "completed_at", "cancelled_at"):
        for rid, value in conn.execute(f"SELECT id, {col} FROM scrim_rounds WHERE {col} IS NOT NULL").fetchall():
            moved = datetime.strptime(value, FMT) - timedelta(minutes=minutes)
            conn.execute(f"UPDATE scrim_rounds SET {col} = ? WHERE id = ?", (moved.strftime(FMT), rid))
    conn.commit()
    conn.close()
    app_module._last_reminder_check = None


def _titles(app_module, uid):
    conn = sqlite3.connect(app_module.DB_PATH)
    rows = [f"{t} | {b or ''}" for t, b in conn.execute(
        "SELECT title, body FROM notifications WHERE user_id = ? ORDER BY id", (uid,)).fetchall()]
    conn.close()
    return rows


def test_full_tournament_lifecycle(app_module, client):
    data = _create_tournament(client, maxPlayers=100, reservedSlots=0, prizeBreakdown="50, 35, 25",
                              registrationClosesAt=iso(timedelta(days=2, minutes=-60)))
    rid = data["id"]
    for n in (1, 2, 3, 4):
        make_user(app_module, f"p{n}", username=f"P{n}")
        link_epic(app_module, f"p{n}", _ep(n))
        login_as(client, f"p{n}")
        assert client.post(f"/api/matches/{rid}/join").status_code == 200
    make_user(app_module, "late", username="Late")
    link_epic(app_module, "late", _ep(50))
    login_as(client, "admin_test_user")
    t = client.post(f"/api/admin/matches/{rid}/make-tournament",
                    json={"games": 4, "intervalMinutes": 35, "killPoints": 4}).get_json()["tournament"]
    ids = [r["id"] for r in t["rounds"]]
    card = lambda status="open": next((m for m in client.get(f"/api/matches?status={status}").get_json()["matches"] if m["id"] == rid), None)
    detail = lambda gid: client.get(f"/api/matches/{gid}").get_json()["match"]
    set_code = lambda gid, code: client.post(f"/api/admin/matches/{gid}/code", json={"code": code})
    status = lambda gid: db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", gid)["status"]

    # --- 30 Minuten vor dem Start: Anmeldung ist zu, Erinnerung kommt -------------------
    _advance(app_module, 2 * 24 * 60 - 30)
    login_as(client, "late")
    res = client.post(f"/api/matches/{rid}/join")
    assert res.status_code == 400 and "geschlossen" in res.get_json()["error"]
    c = card()
    assert c["phase"] == "upcoming" and c["registrationClosed"] is True
    assert c["tournament"]["currentGameNo"] == 1 and c["tournament"]["started"] is False
    assert any(x.startswith("⏰ Deine Runde Nosam Turnier · Spiel 1 startet in 30 Min.") for x in _titles(app_module, "p1"))

    # --- Schlüssel 10 Minuten vorher eingetragen: Spieler sehen ihn erst ab 2 Minuten vorher
    _advance(app_module, 20)
    login_as(client, "admin_test_user")
    assert set_code(ids[0], "G1").status_code == 200
    login_as(client, "p1")
    d = detail(ids[0])
    assert d["matchCode"] == "G1" and d["matchCodeGame"] == 1     # Turnier: Code eintragen = Spiel geht los
    _advance(app_module, 9)
    assert detail(ids[0])["matchCode"] == "G1"

    # --- Start von Spiel 1: live, niemand kommt mehr dazu ------------------------------
    _advance(app_module, 2)
    c = card()
    assert c["phase"] == "live" and c["tournament"]["started"] is True and c["tournament"]["currentRoundId"] == ids[0]
    login_as(client, "late")
    assert client.post(f"/api/matches/{rid}/join").status_code == 400
    assert detail(ids[2])["tournament"]["started"] is True

    # --- Spiel 1 wird gespielt (ein Fremder, Epic 99, ist in der Lobby) ------------------
    g1 = {"ownPlacement": 1, "totalPlayers": 5, "lengthMs": 60_000,
          "eliminations": _elims([(4, 99), (99, 1), (3, 1), (2, 1)])}
    assert _apply(app_module, ids[0], "p1", g1)[0] == "applied"
    assert status(ids[0]) == "open"                              # 15 Minuten Puffer für Nachzügler
    st = {r["userId"]: r for r in client.get(f"/api/tournaments/{t['id']}").get_json()["tournament"]["standings"]}
    # Gesamtwertung (kein Qualifier): echter Platz im Spiel -- p4 wurde hinter dem Fremden 99 Fünfter
    assert (st["p1"]["total"], st["p2"]["total"], st["p3"]["total"], st["p4"]["total"]) == (72, 53, 49, 46)
    _advance(app_module, 14)
    client.get("/api/matches")
    assert status(ids[0]) == "open"
    _advance(app_module, 2)
    client.get("/api/matches")
    assert status(ids[0]) == "completed"                         # 16 Minuten nach Matchende: ausgewertet
    assert "Nosam Turnier · Spiel 1 ausgewertet | Platz 1 · 72 Punkte" in _titles(app_module, "p1")
    assert "Nosam Turnier · Spiel 1 ausgewertet | Platz 2 · 53 Punkte" in _titles(app_module, "p2")
    assert db_one(app_module, "SELECT credits FROM users WHERE id='p1'")["credits"] == 0    # Preisgeld erst am Ende
    c = card()
    assert c["phase"] == "live" and c["tournament"]["currentGameNo"] == 2 and c["tournament"]["currentRoundId"] == ids[1]
    login_as(client, "p1")
    d = detail(ids[0])                                           # auch auf der Seite von Spiel 1: jetzt geht es um Spiel 2
    assert d.get("matchCodeIdle") is True and d["matchCode"] is None   # keine Karte bis zum nächsten Code

    # --- Spiel 2: Schlüssel kurz vorher, das Replay wird an Spiel 1 (schon ausgewertet) geschickt
    _advance(app_module, 17)
    login_as(client, "admin_test_user")
    set_code(ids[1], "G2")
    login_as(client, "p1")
    assert detail(ids[1])["matchCode"] == "G2"
    _advance(app_module, 2)
    g2 = {"ownPlacement": 1, "totalPlayers": 4, "lengthMs": 60_000, "eliminations": _elims([(1, 2), (4, 3), (3, 2)])}
    assert _apply(app_module, ids[0], "p2", g2)[0] == "applied"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM round_eliminations WHERE round_id=?", ids[1])["c"] == 3
    _advance(app_module, 16)
    client.get("/api/matches")
    assert status(ids[1]) == "completed"

    # --- Spiel 3: kein Schlüssel -> 10 Minuten nach Start um 30 Minuten verschoben, Spiel 4 rückt mit
    before = [db_one(app_module, "SELECT starts_at FROM scrim_rounds WHERE id=?", g)["starts_at"] for g in ids[2:]]
    due = (datetime.strptime(before[0], FMT).replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)).total_seconds() // 60
    _advance(app_module, int(due) + 11)                          # Spiel 3 hätte vor ~11 Minuten begonnen
    client.get("/api/matches")
    after = [db_one(app_module, "SELECT starts_at FROM scrim_rounds WHERE id=?", g)["starts_at"] for g in ids[2:]]
    # beide Spiele wurden um 30 Minuten verschoben -- still (Turniere zeigen keine Uhrzeiten)
    shift = [(datetime.strptime(b, FMT) - datetime.strptime(a, FMT)).total_seconds() + (int(due) + 11) * 60
             for a, b in zip(before, after)]
    assert status(ids[2]) == "open" and shift == [1800, 1800]
    assert not any("Spiel 3: kleine Verzögerung" in x for x in _titles(app_module, "p1"))
    d = detail(ids[2])
    assert d.get("matchCodeIdle") is True and d["matchCode"] is None
    assert card()["phase"] == "live"
    # Schlüssel über "Turnier-Einstellungen speichern" eintragen: verschobene Zeiten bleiben
    login_as(client, "admin_test_user")
    _advance(app_module, 18)
    g1_start = db_one(app_module, "SELECT starts_at FROM scrim_rounds WHERE id=?", ids[0])["starts_at"]
    times = [db_one(app_module, "SELECT starts_at FROM scrim_rounds WHERE id=?", g)["starts_at"] for g in ids[2:]]
    res = client.post(f"/api/admin/tournaments/{t['id']}", json={
        "title": "Nosam Turnier", "prizeBreakdown": "50, 35, 25", "killPoints": 4, "startsAt": g1_start,
        "intervalMinutes": 35, "minPlayers": 1, "reservedSlots": 0, "codes": {"1": "G1", "2": "G2", "3": "G3", "4": ""}})
    assert res.status_code == 200, res.get_json()
    login_as(client, "p1")
    assert detail(ids[2])["matchCode"] == "G3"
    _advance(app_module, 2)
    g3 = {"ownPlacement": 1, "totalPlayers": 4, "lengthMs": 60_000, "eliminations": _elims([(2, 3), (1, 4), (4, 3)])}
    assert _apply(app_module, ids[2], "p3", g3)[0] == "applied"
    _advance(app_module, 16)
    client.get("/api/matches")
    assert status(ids[2]) == "completed" and status(ids[3]) == "open"

    # --- Spiel 4 und Abrechnung ---------------------------------------------------------
    _advance(app_module, 17)
    login_as(client, "admin_test_user")
    set_code(ids[3], "G4")
    _advance(app_module, 2)
    g4 = {"ownPlacement": 1, "totalPlayers": 4, "lengthMs": 60_000, "eliminations": _elims([(4, 1), (3, 1), (2, 1)])}
    assert _apply(app_module, ids[3], "p1", g4)[0] == "applied"
    assert db_one(app_module, "SELECT settled_at FROM tournaments WHERE id=?", t["id"])["settled_at"] is None
    _advance(app_module, 16)
    client.get("/api/matches")
    assert [status(g) for g in ids] == ["completed"] * 4
    out = client.get(f"/api/tournaments/{t['id']}").get_json()["tournament"]
    assert out["settled"] is True
    assert [(r["userId"], r["total"]) for r in out["standings"]] == [("p1", 240), ("p3", 223), ("p2", 221), ("p4", 199)]  # p4 im 1. Spiel echter 5. (hinter dem Fremden)
    credits = lambda u: db_one(app_module, "SELECT credits FROM users WHERE id=?", u)["credits"]
    assert (credits("p1"), credits("p3"), credits("p2"), credits("p4")) == (50, 35, 25, 0)
    assert "Nosam Turnier ausgewertet | Gesamtplatz 1 – du hast 50 Tokens gewonnen." in _titles(app_module, "p1")
    assert "Nosam Turnier ausgewertet | Gesamtplatz 4 – diesmal ohne Preisgeld." in _titles(app_module, "p4")

    # --- Danach: 24 Std. als "Beendet" in der Liste, dann nicht mehr bei den offenen Runden
    c = card()
    assert c["phase"] == "finished" and c["endedAt"] and c["tournament"]["currentRoundId"] == ids[3]
    _advance(app_module, 24 * 60 - 1)
    assert card() is not None
    _advance(app_module, 2)
    assert card() is None
    login_as(client, "p1")
    # "Meine Runden" zeigt nur Free Scrims -- Turniere stehen im Matchverlauf
    assert card("mine") is None


def test_tournament_with_too_few_players_is_held_as_a_whole_with_one_notice(app_module, client):
    data = _create_tournament(client, maxPlayers=100, reservedSlots=0, minPlayers=5)
    rid = data["id"]
    for n in (1, 2):
        make_user(app_module, f"c{n}")
        link_epic(app_module, f"c{n}", _ep(n))
        login_as(client, f"c{n}")
        assert client.post(f"/api/matches/{rid}/join").status_code == 200
    login_as(client, "admin_test_user")
    t = client.post(f"/api/admin/matches/{rid}/make-tournament", json={"games": 4}).get_json()["tournament"]
    ids = [r["id"] for r in t["rounds"]]
    _advance(app_module, 2 * 24 * 60 + 200)                     # alle Startzeiten vorbei, nur 2 von 5 Spielern
    for _ in range(3):
        client.get("/api/matches")
    assert [db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", g)["status"] for g in ids] == ["open"] * 4
    assert [db_one(app_module, "SELECT held_reason FROM scrim_rounds WHERE id=?", g)["held_reason"] for g in ids] == ["few", None, None, None]
    notes = [x for x in _titles(app_module, "c1") if "aufgeschoben" in x]
    assert len(notes) == 1 and notes[0].startswith("Nosam Turnier: Beginn aufgeschoben")
    assert any("Aktion nötig" in x for x in _titles(app_module, "admin_test_user"))
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=?", ids[0])["c"] == 2
    # Veranstalter verschiebt: alles rückt nach, Aufschub weg, Spieler bleiben angemeldet
    new_start = (datetime.now(timezone.utc) + timedelta(days=3)).replace(microsecond=0, tzinfo=None)
    assert client.post(f"/api/admin/matches/{ids[0]}/postpone", json={"startsAt": new_start.strftime(FMT)}).status_code == 200
    starts = [datetime.strptime(db_one(app_module, "SELECT starts_at FROM scrim_rounds WHERE id=?", g)["starts_at"], FMT) for g in ids]
    assert starts == [new_start + timedelta(minutes=35 * n) for n in range(4)]
    assert all(db_one(app_module, "SELECT held_reason FROM scrim_rounds WHERE id=?", g)["held_reason"] is None for g in ids)
    # oder sagt ab: das ganze Turnier, eine Nachricht
    _admin_cancel(app_module, ids[0], "Zu wenige Anmeldungen.")
    assert [db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", g)["status"] for g in ids] == ["cancelled"] * 4
    notes = [x for x in _titles(app_module, "c1") if "abgesagt" in x]
    assert notes == ["Nosam Turnier abgesagt – Zu wenig Spieler | Zu wenige Anmeldungen."]
    login_as(client, "c1")
    mine = [m for m in client.get("/api/matches?status=mine").get_json()["matches"] if m["id"] == rid]
    assert mine == []                      # Turniere nicht unter "Meine Runden"


def test_admin_delete_removes_the_whole_tournament(app_module, client):
    rid, t = _make_tournament(app_module, client)
    ids = [r["id"] for r in t["rounds"]]
    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{ids[2]}/delete")          # irgendein Spiel löschen -> alles weg
    assert res.status_code == 200 and sorted(res.get_json()["deletedRounds"]) == sorted(ids)
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_rounds WHERE tournament_id=?", t["id"])["c"] == 0
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM tournaments WHERE id=?", t["id"])["c"] == 0
    assert [x for x in _titles(app_module, "p1") if "abgesagt" in x] == ["Nosam Turnier wurde abgesagt | "]


def test_leaving_a_tournament_works_from_any_game_page_but_only_before_it_starts(app_module, client):
    rid, t = _make_tournament(app_module, client)
    ids = [r["id"] for r in t["rounds"]]
    login_as(client, "p3")
    # Abmelden auf der Seite von Spiel 3 -> gilt für das ganze Turnier
    assert client.post(f"/api/matches/{ids[2]}/leave").status_code == 200
    for gid in ids:
        assert not db_one(app_module, "SELECT 1 AS x FROM scrim_participants WHERE round_id=? AND user_id='p3'", gid)
    # nach dem Start von Spiel 1 geht nichts mehr, auch nicht über ein späteres Spiel
    _advance(app_module, 2 * 24 * 60 + 1)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET match_code = 'K' WHERE tournament_id = ?", (t["id"],))
    conn.commit()
    conn.close()
    login_as(client, "p2")
    res = client.post(f"/api/matches/{ids[3]}/leave")
    assert res.status_code == 400 and "bereits begonnen" in res.get_json()["error"]
    assert db_one(app_module, "SELECT 1 AS x FROM scrim_participants WHERE round_id=? AND user_id='p2'", ids[3])


# ---------------------------------------------------------------------------
# Anfrage-Begrenzung: pro Besucher, nicht für alle zusammen
# ---------------------------------------------------------------------------
def test_rate_limit_counts_per_visitor_behind_the_proxy(app_module):
    """Hinter Cloudflare/Render kommt jede Anfrage vom selben Vorschalt-Server. Gezählt
    werden muss die echte Besucher-Adresse aus den Kopfzeilen -- sonst teilen sich alle
    Besucher ein Limit."""
    app_module.app.config["RATELIMIT_ENABLED"] = True
    guest = app_module.app.test_client()
    post = lambda headers: guest.post("/api/client/pair/exchange", json={"code": "XXXXXX"}, headers=headers).status_code
    # So kommt eine Anfrage auf der Live-Seite an (nachgesehen am 15.11.2026):
    def visitor(address, node="172.70.10.20", chain_prefix=""):
        return {"CF-Connecting-IP": address, "True-Client-IP": address,
                "X-Forwarded-For": f"{chain_prefix}{address}, {node}"}

    a = visitor("84.150.10.20")
    assert [post(a) for _ in range(10)] == [400] * 10
    assert post(a) == 429                                             # Besucher A hat sein Limit erreicht
    assert post(visitor("91.12.33.44", node="172.71.99.1")) == 400    # Besucher B ist davon unberührt
    # A kann sein Limit nicht umgehen, indem er selbst eine erfundene Adresse voranstellt
    assert post(visitor("84.150.10.20", chain_prefix="8.8.8.8, ")) == 429
    # Rückfall: nennt "CF-Connecting-IP" nur Cloudflares eigene Technik (für alle gleich),
    # zählt die Kette -- weiterhin jeder Besucher für sich
    own = {"CF-Connecting-IP": "2a06:98c0:3600::103"}
    c = dict(own, **{"X-Forwarded-For": "93.200.1.2, 172.71.10.20"})
    assert [post(c) for _ in range(10)] == [400] * 10
    assert post(c) == 429
    assert post(dict(own, **{"X-Forwarded-For": "93.200.1.3, 172.71.10.20"})) == 400
    assert post(dict(own, **{"X-Forwarded-For": "8.8.8.8, 93.200.1.2, 172.71.10.20"})) == 429


def test_visitor_address_comes_from_cloudflare_or_the_right_end_of_the_chain(app_module):
    def ip(headers, remote="10.0.0.9"):
        with app_module.app.test_request_context(headers=headers, environ_base={"REMOTE_ADDR": remote}):
            return app_module.client_ip()

    cf_node, cf_own = "172.71.10.20", "2a06:98c0:3600::103"
    # Normalfall: Cloudflares eigene Kopfzeile nennt den Besucher -- eine gefälschte Kette ändert daran nichts
    assert ip({"CF-Connecting-IP": "84.150.10.20", "X-Forwarded-For": f"84.150.10.20, {cf_node}"}) == "84.150.10.20"
    assert ip({"CF-Connecting-IP": "84.150.10.20", "X-Forwarded-For": "1.2.3.4, 9.9.9.9"}) == "84.150.10.20"
    # Rückfall auf die Kette, wenn die Kopfzeile fehlt oder nur Cloudflares eigene Technik nennt
    assert ip({"X-Forwarded-For": f"84.150.10.20, {cf_node}", "CF-Connecting-IP": cf_own}) == "84.150.10.20"
    # vom Absender vorangestellte (erfundene) Einträge zählen nie
    assert ip({"X-Forwarded-For": f"1.2.3.4, 84.150.10.20, {cf_node}"}) == "84.150.10.20"
    assert ip({"X-Forwarded-For": "1.2.3.4, 84.150.10.20"}) == "84.150.10.20"
    # interne Zwischenstationen und Cloudflares eigene Technik werden übersprungen
    assert ip({"X-Forwarded-For": f"84.150.10.20, {cf_node}, 10.203.4.5"}) == "84.150.10.20"
    assert ip({"X-Forwarded-For": f"84.150.10.20, {cf_own}, {cf_node}"}) == "84.150.10.20"
    # ein Besucher, der selbst über Cloudflare ins Netz geht, bleibt ein eigener Besucher
    assert ip({"X-Forwarded-For": f"104.20.30.40, {cf_node}"}) == "104.20.30.40"
    assert ip({"X-Forwarded-For": "104.20.30.40"}) == "104.20.30.40"
    # IPv6 und Adressen mit Port
    assert ip({"X-Forwarded-For": f"2003:e5:1f00::1234, {cf_node}"}) == "2003:e5:1f00::1234"
    assert ip({"X-Forwarded-For": "84.150.10.20:51234"}) == "84.150.10.20"
    assert ip({"X-Forwarded-For": "[2003:e5:1f00::1234]:443"}) == "2003:e5:1f00::1234"
    # ohne brauchbare Kette: andere Kopfzeilen, zuletzt der Absender der Verbindung
    assert ip({"CF-Connecting-IP": cf_own, "True-Client-IP": "84.150.10.21"}) == "84.150.10.21"
    assert ip({"CF-Connecting-IP": "84.150.10.22"}) == "84.150.10.22"
    assert ip({"CF-Connecting-IP": cf_own}) == "10.0.0.9"
    assert ip({"X-Forwarded-For": "quatsch, 10.0.0.1"}, remote="127.0.0.1") == "127.0.0.1"


def test_admin_can_see_how_the_server_identifies_a_visitor(app_module, client):
    headers = {"X-Forwarded-For": "84.150.10.20, 172.71.10.20", "CF-Connecting-IP": "2a06:98c0:3600::103"}
    assert client.get("/api/admin/request-info", headers=headers).status_code == 401
    make_user(app_module, "kein_admin")
    login_as(client, "kein_admin")
    assert client.get("/api/admin/request-info", headers=headers).status_code == 403
    login_as(client, "admin_test_user")
    info = client.get("/api/admin/request-info", headers=headers).get_json()
    assert info["visitorAddress"] == "84.150.10.20"
    assert info["headers"]["X-Forwarded-For"] == "84.150.10.20, 172.71.10.20"
    assert info["rateLimitKey"] == "user:admin_test_user"


def test_rate_limit_counts_per_account_and_per_client_token(app_module, client):
    app_module.app.config["RATELIMIT_ENABLED"] = True
    make_user(app_module, "rk1")
    make_user(app_module, "rk2")
    login_as(client, "rk1")
    statuses = [client.post("/api/client/pair/exchange", json={"code": "XXXXXX"}).status_code for _ in range(11)]
    assert statuses[-1] == 429
    other = app_module.app.test_client()                    # anderes Konto, gleiche Adresse (z. B. gleiches WLAN)
    login_as(other, "rk2")
    assert other.post("/api/client/pair/exchange", json={"code": "XXXXXX"}).status_code == 400
    # ein verbundener SP-Client bekommt ein eigenes Limit ...
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO client_tokens (token, user_id, label) VALUES (?, 'rk1', 'Test')", ("t" * 40,))
    conn.commit()
    conn.close()
    with app_module.app.test_request_context(headers={"Authorization": "Bearer " + "t" * 40}):
        assert app_module.rate_limit_key().startswith("client:")
    # ... ein erfundener Token nicht -- sonst ließe sich jedes Limit mit immer neuen Tokens umgehen
    with app_module.app.test_request_context(headers={"Authorization": "Bearer " + "x" * 40},
                                             environ_base={"REMOTE_ADDR": "203.0.113.9"}):
        assert app_module.rate_limit_key() == "ip:203.0.113.9"
    guest = app_module.app.test_client()
    statuses = [guest.post("/api/client/pair/exchange", json={"code": "XXXXXX"},
                           headers={"Authorization": f"Bearer erfunden-{n:040d}", "X-Forwarded-For": "84.150.77.77"}).status_code
                for n in range(11)]
    assert statuses[-1] == 429


def test_hundred_players_polling_do_not_exhaust_a_shared_limit(app_module):
    """100 Spieler mit offener Seite: jeder fragt in einer Minute ~15-mal nach. Keiner
    darf deshalb Fehler 429 bekommen."""
    app_module.app.config["RATELIMIT_ENABLED"] = True
    statuses = set()
    for n in range(100):
        visitor = app_module.app.test_client()
        address = f"84.150.20.{n}"
        headers = {"CF-Connecting-IP": address, "True-Client-IP": address, "X-Forwarded-For": f"{address}, 172.70.10.20"}
        for _ in range(15):
            statuses.add(visitor.get("/api/matches", headers=headers).status_code)
    assert statuses == {200}


# ---------------------------------------------------------------------------
# Viele gleichzeitige Anfragen: nichts wird doppelt abgerechnet, Replays der Reihe nach
# ---------------------------------------------------------------------------
import threading as _threading


def _hit_in_parallel(app_module, path, n=12):
    barrier = _threading.Barrier(n)
    errors = []

    def worker():
        visitor = app_module.app.test_client()
        barrier.wait()
        try:
            visitor.get(path)
        except Exception as e:      # pragma: no cover - soll nie passieren
            errors.append(e)

    threads = [_threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors


def test_parallel_requests_pay_a_finished_round_exactly_once(app_module, client):
    make_user(app_module, "pw1", credits=0)
    rid = make_round(app_module, starts_at=iso(timedelta(minutes=-40)), entry_fee=0, min_players=1)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET match_code = 'K', finished_at = ? WHERE id = ?", (iso(timedelta(minutes=-20)), rid))
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement, auto_reported) VALUES (?, 'pw1', 'accepted', 1, 1, 1)", (rid,))
    conn.commit()
    conn.close()
    _hit_in_parallel(app_module, "/api/matches")
    assert db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", rid)["status"] == "completed"
    assert db_one(app_module, "SELECT credits FROM users WHERE id='pw1'")["credits"] == app_module.PRIZE_BREAKDOWN[1]
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM credit_transactions WHERE user_id='pw1' AND reason='match_reward'")["c"] == 1


def test_parallel_requests_hold_an_underfilled_round_exactly_once(app_module, client):
    make_user(app_module, "pr1", credits=10)
    link_epic(app_module, "pr1", _ep(900))
    rid = make_round(app_module, starts_at=iso(timedelta(minutes=30)), entry_fee=3, min_players=5)
    login_as(client, "pr1")
    assert client.post(f"/api/matches/{rid}/join").status_code == 200
    assert db_one(app_module, "SELECT credits FROM users WHERE id='pr1'")["credits"] == 7
    _advance(app_module, 31)                       # Start erreicht, nur 1 von 5 Spielern
    _hit_in_parallel(app_module, "/api/matches")
    assert db_one(app_module, "SELECT held_reason FROM scrim_rounds WHERE id=?", rid)["held_reason"] == "few"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='pr1' AND title LIKE '%aufgeschoben%'")["c"] == 1
    _admin_cancel(app_module, rid)
    assert db_one(app_module, "SELECT credits FROM users WHERE id='pr1'")["credits"] == 10
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='pr1' AND type='round_cancelled'")["c"] == 1


def test_parallel_requests_postpone_a_round_only_once(app_module, client):
    rid = _round_with_player(app_module, iso(timedelta(minutes=-11)), uid="pp9")
    before = db_one(app_module, "SELECT starts_at FROM scrim_rounds WHERE id=?", rid)["starts_at"]
    _hit_in_parallel(app_module, "/api/matches")
    row = db_one(app_module, "SELECT starts_at, postponed_count FROM scrim_rounds WHERE id=?", rid)
    assert row["postponed_count"] == 1
    assert (datetime.strptime(row["starts_at"], FMT) - datetime.strptime(before, FMT)).total_seconds() == 1800
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='pp9' AND type='match_postponed'")["c"] == 1


def test_replay_start_helpers(app_module):
    now = datetime(2026, 11, 18, 17, 0, tzinfo=timezone.utc)
    start, known = app_module.replay_match_start(25 * 60 * 1000, now)
    assert start == now - timedelta(minutes=25) and known is True
    assert app_module.replay_match_start(None, now) == (now, False)
    hint = now - timedelta(minutes=27)
    assert app_module.replay_match_start(25 * 60 * 1000, now, hint) == (hint, True)
    # unplausibler Hinweis (liegt nach dem Eingang) wird ignoriert
    assert app_module.replay_match_start(25 * 60 * 1000, now, now + timedelta(hours=1))[0] == now - timedelta(minutes=25)
    assert app_module.parse_client_time("2026-11-18T16:31:05+00:00") == datetime(2026, 11, 18, 16, 31, 5, tzinfo=timezone.utc)
    assert app_module.parse_client_time("quatsch") is None


def test_start_hint_ignores_a_wrong_clock_on_the_players_pc(app_module):
    arrived = datetime(2026, 11, 18, 17, 0, tzinfo=timezone.utc)
    # Die PC-Uhr geht 2 Stunden nach: Matchbeginn "14:33", jetzt "15:00" -> das Match begann vor 27 Minuten
    started = datetime(2026, 11, 18, 14, 33, tzinfo=timezone.utc)
    sent = datetime(2026, 11, 18, 15, 0, tzinfo=timezone.utc)
    assert app_module.replay_start_hint(started, sent, arrived) == arrived - timedelta(minutes=27)
    assert app_module.replay_start_hint(started, None, arrived) is None
    assert app_module.replay_start_hint(sent, started, arrived) is None                      # Beginn nach "jetzt"
    assert app_module.replay_start_hint(started - timedelta(days=2), sent, arrived) is None  # viel zu lange her


def test_browser_start_hint_needs_filename_and_file_time_to_agree(app_module):
    arrived = datetime(2026, 11, 18, 19, 0, tzinfo=timezone.utc)
    length = 25 * 60 * 1000
    # Match 17:31:05 deutscher Zeit (= 16:31:05 UTC), die Aufnahme endete 25 Minuten später
    start_utc = datetime(2026, 11, 18, 16, 31, 5, tzinfo=timezone.utc)
    modified = (start_utc.timestamp() + 25 * 60 + 4) * 1000
    client_now = arrived.timestamp() * 1000
    name = "UnsavedReplay-2026.11.18-17.31.05.replay"
    f = app_module.replay_start_from_browser
    assert f(name, "-60", client_now, modified, length, arrived) == start_utc
    # Die Uhr des PCs geht 10 Minuten vor: alles ist verschoben, der Abstand stimmt trotzdem
    assert f("UnsavedReplay-2026.11.18-17.41.05.replay", "-60", client_now + 600000, modified + 600000,
             length, arrived) == start_utc
    # stünde der Dateiname in Weltzeit, wird das ebenfalls erkannt
    assert f("UnsavedReplay-2026.11.18-16.31.05.replay", "-60", client_now, modified, length, arrived) == start_utc
    # heruntergeladene/kopierte Datei ("geändert" = viel später): kein Hinweis
    assert f(name, "-60", client_now, modified + 3 * 3600 * 1000, length, arrived) is None
    # umbenannt, Angaben fehlen, Länge unbekannt: kein Hinweis
    assert f("meine-runde.replay", "-60", client_now, modified, length, arrived) is None
    assert f(name, None, client_now, modified, length, arrived) is None
    assert f(name, "-60", None, modified, length, arrived) is None
    assert f(name, "-60", client_now, None, length, arrived) is None
    assert f(name, "-60", client_now, modified, None, arrived) is None


def test_match_before_the_round_is_not_accepted(app_module, client):
    """Ein Aufwärm-Match mit denselben Spielern kurz vor der Runde darf nicht als Runde zählen."""
    rid = _lobby_round(app_module, {"a": 1, "b": 2, "c": 3, "w": 4})       # Schlüssel sichtbar seit 12 Minuten
    warmup = {"ownPlacement": 1, "totalPlayers": 4, "lengthMs": 20 * 60 * 1000,
              "eliminations": _elims([(3, 4), (2, 4), (1, 4)])}
    # vor 30 Minuten begonnen (Dateiname) -> bevor der Schlüssel überhaupt sichtbar war
    status, detail = _apply(app_module, rid, "w", warmup,
                            started_at=datetime.now(timezone.utc) - timedelta(minutes=30))
    assert status == "no_match_found" and "bevor die Runde dran war" in detail
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM round_eliminations WHERE round_id=?", rid)["c"] == 0
    real = dict(warmup, lengthMs=8 * 60 * 1000)
    assert _apply(app_module, rid, "w", real)[0] == "applied"


def test_replays_that_can_add_nothing_are_not_parsed(app_module, client):
    rid = _lobby_round(app_module, {"a": 21, "b": 22, "c": 23, "w": 24})
    now = datetime.now(timezone.utc)
    minute = 60 * 1000
    c = app_module.get_db()
    assert app_module.replay_still_needed(c, rid, now, "c", 5 * minute) is True        # noch gar kein Replay
    c.close()
    # b schied nach 12 Minuten aus und hat hochgeladen
    assert _apply(app_module, rid, "b", {"ownPlacement": 3, "totalPlayers": 4, "lengthMs": 12 * minute,
                                         "eliminations": _elims([(23, 24), (22, 24)])})[0] == "applied"
    c = app_module.get_db()
    assert app_module.replay_still_needed(c, rid, now, "c", 5 * minute) is False       # deutlich kürzer: steckt im längeren
    assert app_module.replay_still_needed(c, rid, now, "c", 11 * minute) is True       # knapp kürzer: kann später geendet haben
    assert app_module.replay_still_needed(c, rid, now, "a", 20 * minute) is True       # länger: bringt Neues
    assert app_module.replay_still_needed(c, rid, now, "c", None) is True              # Länge unbekannt: im Zweifel ja
    assert app_module.replay_still_needed(c, 999999, now) is False
    c.close()
    # Turnier: Spiel 1 und 2 sind dran, 3 und 4 noch nicht
    t, ids = _live_tournament(app_module, client, ["p1", "p2", "p3", "p4"])
    c = app_module.get_db()
    assert app_module.replay_still_needed(c, ids[0], now, "p1") is True
    c.close()
    conn = sqlite3.connect(app_module.DB_PATH)
    for gid in ids[:2]:        # beide laufenden Spiele vollständig ausgewertet, Sieger belegt
        conn.execute("UPDATE scrim_rounds SET replay_complete = 1 WHERE id = ?", (gid,))
        conn.execute("UPDATE scrim_participants SET replay_placement = 1 WHERE round_id = ? AND user_id = 'p1'", (gid,))
    conn.commit()
    conn.close()
    c = app_module.get_db()
    assert app_module.replay_still_needed(c, ids[3], now, "p2") is False
    assert app_module.replay_still_needed(c, ids[0], now + timedelta(minutes=40), "p2") is True   # dann ist Spiel 3 dran
    c.close()
    # Duo: ein kürzeres Replay bleibt nötig -- es liefert die Platzierung des eigenen Teams
    duo = make_round(app_module, starts_at=iso(timedelta(minutes=-10)), entry_fee=0, team_size=2)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET replay_length_ms = ? WHERE id = ?", (12 * minute, duo))
    conn.commit()
    conn.close()
    c = app_module.get_db()
    assert app_module.replay_still_needed(c, duo, now, "p3", 5 * minute) is True
    c.close()


def test_winner_without_a_single_kill_is_ranked_first(app_module, client):
    """Der Sieger hat niemanden eliminiert und sein Client hat Platz 1 schon gemeldet,
    dann kommt sein eigenes Replay: Das ist sein Beleg -- er darf nicht leer ausgehen."""
    rid = _lobby_round(app_module, {"a": 1, "b": 2, "c": 3, "w": 4})
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_participants SET placement = 1, auto_reported = 1 WHERE round_id = ? AND user_id = 'w'", (rid,))
    conn.commit()
    conn.close()
    parsed = {"ownPlacement": 1, "totalPlayers": 4, "lengthMs": 8 * 60 * 1000,
              "eliminations": _elims([(3, 1), (2, 1), (1, None)])}        # a stirbt im Sturm, w ganz ohne Kill
    assert _apply(app_module, rid, "w", parsed)[0] == "applied"
    assert _ranks(app_module, rid) == {"w": 1, "a": 2, "b": 3, "c": 4}


def test_runner_up_uploads_first_and_the_winner_still_counts(app_module, client):
    rid = _lobby_round(app_module, {"a": 1, "b": 2, "c": 3, "w": 4})
    second = {"ownPlacement": 2, "totalPlayers": 4, "lengthMs": 8 * 60 * 1000,
              "eliminations": _elims([(3, 1), (2, 1), (1, None)])}
    assert _apply(app_module, rid, "a", second)[0] == "applied"          # der Zweite lädt zuerst hoch: Match vollständig
    assert db_one(app_module, "SELECT replay_complete FROM scrim_rounds WHERE id=?", rid)["replay_complete"] == 1
    assert _ranks(app_module, rid) == {"w": None, "a": 2, "b": 3, "c": 4}    # Platz 1 bleibt frei, bis der Sieger belegt ist
    now = datetime.now(timezone.utc)
    c = app_module.get_db()
    assert app_module.replay_still_needed(c, rid, now, "w") is True       # sein Replay wird noch gebraucht
    assert app_module.replay_still_needed(c, rid, now, "c") is False      # c ist im Replay ausgeschieden
    c.close()
    first = dict(second, ownPlacement=1, lengthMs=8 * 60 * 1000 + 15000)
    assert _apply(app_module, rid, "w", first)[0] == "applied"
    assert _ranks(app_module, rid) == {"w": 1, "a": 2, "b": 3, "c": 4}
    c = app_module.get_db()
    assert app_module.replay_still_needed(c, rid, now, "b") is False      # Sieger belegt: nichts mehr nötig
    assert app_module.replay_still_needed(c, rid, now) is False
    c.close()


def test_replay_queue_takes_the_biggest_file_first_and_survives_a_restart(app_module, tmp_path, monkeypatch):
    done, gate = [], _threading.Event()

    def fake_process(round_id, path, uploader, manual_upload_id=None, received_at=None, started_at=None, epic_hint=None,
                     session_id=None, fixed_round=False):
        if not done:
            gate.wait(5)                     # erster Auftrag blockiert, bis alle eingereiht sind
        done.append(Path(path).name)

    monkeypatch.setattr(app_module, "process_replay_async", fake_process)
    files = {}
    for name, size in (("erster.replay", 10), ("klein.replay", 100), ("gross.replay", 9000), ("mittel.replay", 2000)):
        f = tmp_path / name
        f.write_bytes(b"x" * size)
        files[name] = f
    app_module.enqueue_replay(1, files["erster.replay"], "u")
    for name in ("klein.replay", "gross.replay", "mittel.replay"):
        app_module.enqueue_replay(1, files[name], "u")
        assert Path(str(files[name]) + ".job.json").exists()
    gate.set()
    app_module._replay_jobs.join()
    assert done == ["erster.replay", "gross.replay", "mittel.replay", "klein.replay"]
    assert not any(Path(str(f) + ".job.json").exists() for f in files.values())
    # Neustart mitten in der Arbeit: der Auftrag liegt als Datei neben dem Replay und wird wieder aufgenommen
    monkeypatch.setattr(app_module, "REPLAYS_DIR", tmp_path / "replays")
    monkeypatch.setattr(app_module, "MANUAL_REPLAYS_DIR", tmp_path / "manual")
    pending = tmp_path / "replays" / "7" / "offen.replay"
    pending.parent.mkdir(parents=True)
    (tmp_path / "manual").mkdir()
    pending.write_bytes(b"y" * 50)
    Path(str(pending) + ".job.json").write_text(json.dumps({
        "round_id": 7, "path": str(pending), "uploader": "u", "manual_upload_id": None,
        "received_at": datetime.now(timezone.utc).isoformat(), "started_at": None}), encoding="utf-8")
    app_module.recover_pending_replays()
    app_module._replay_jobs.join()
    assert done[-1] == "offen.replay"


# ---------------------------------------------------------------------------
# Betrieb mit wenig Platz und wenig Speicher: Festplatte, Absturz-Schleifen, Sperre
# ---------------------------------------------------------------------------
import time as _time


def _client_headers(app_module, client, uid):
    """Verbindet einen SP-Client mit dem Konto 'uid' (wie beim echten Download)."""
    app_module.CLIENT_EXE_PATH.parent.mkdir(parents=True, exist_ok=True)
    app_module.CLIENT_EXE_PATH.write_bytes(b"dummy")
    login_as(client, uid)
    res = client.get("/client/download")
    code = re.search(r"_([A-HJ-NP-Z2-9]{16})_", res.headers["Content-Disposition"]).group(1)
    token = app_module.app.test_client().post(
        "/api/client/pair/exchange", json={"code": code, "label": "Test"}).get_json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_uploads_never_use_the_disk_space_reserved_for_the_database(app_module, client, monkeypatch):
    make_user(app_module, "dg1", username="dg1")
    rid = make_round(app_module, starts_at=iso(timedelta(minutes=1)), entry_fee=0)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'dg1', 'accepted', 1)", (rid,))
    conn.commit()
    conn.close()
    monkeypatch.setattr(app_module, "enqueue_replay", lambda *a, **k: None)      # hier geht es nur ums Annehmen
    headers = _client_headers(app_module, client, "dg1")
    login_as(client, "dg1")

    def upload():
        return client.post(f"/api/matches/{rid}/replay", content_type="multipart/form-data",
                           data={"replay": (io.BytesIO(fake_replay_bytes(live=False)), "x.replay")})

    assert upload().status_code == 200 and upload().status_code == 200
    conn = sqlite3.connect(app_module.DB_PATH)
    stored = [r[0] for r in conn.execute("SELECT stored_path FROM manual_replay_uploads ORDER BY id").fetchall()]
    conn.close()
    paths = [app_module.MANUAL_REPLAYS_DIR / sp for sp in stored]
    # Platte fast voll: Platz ist erst wieder, wenn die älteste Datei weg ist
    monkeypatch.setattr(app_module, "_disk_free_bytes",
                        lambda: app_module.DISK_RESERVE_BYTES + (10_000 if not paths[0].exists() else -1))
    res = upload()
    assert res.status_code == 507 and res.get_json()["code"] == "storage_full"
    assert paths[0].exists() and paths[1].exists()             # wartende Uploads werden nie gelöscht
    guest = app_module.app.test_client()
    res = guest.post(f"/api/client/matches/{rid}/replay", headers=headers, content_type="multipart/form-data",
                     data={"replay": (io.BytesIO(fake_replay_bytes(live=False)), "c.replay")})
    assert res.status_code == 507                               # der Client versucht es dann später noch einmal
    assert not list((app_module.REPLAYS_DIR / str(rid)).glob("*")) if (app_module.REPLAYS_DIR / str(rid)).exists() else True
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE manual_replay_uploads SET status = 'applied' WHERE stored_path = ?", (stored[0],))
    conn.commit()
    conn.close()
    assert upload().status_code == 200                          # älteste ausgewertete Datei macht Platz
    assert not paths[0].exists() and paths[1].exists()
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM manual_replay_uploads")["c"] == 3    # Einträge bleiben


def test_a_replay_that_crashed_the_server_twice_is_given_up(app_module, tmp_path, monkeypatch):
    seen = []

    def fake_process(round_id, path, uploader, **kw):
        # während der Auswertung steht im Auftrag, dass sie begonnen wurde
        seen.append((Path(path).name, json.loads(Path(str(path) + ".job.json").read_text(encoding="utf-8"))["attempts"]))

    monkeypatch.setattr(app_module, "process_replay_async", fake_process)
    monkeypatch.setattr(app_module, "REPLAYS_DIR", tmp_path / "replays")
    monkeypatch.setattr(app_module, "MANUAL_REPLAYS_DIR", tmp_path / "manual")
    (tmp_path / "manual").mkdir()
    folder = tmp_path / "replays" / "7"
    folder.mkdir(parents=True)

    def job(name, attempts):
        f = folder / name
        f.write_bytes(b"y" * 50)
        Path(str(f) + ".job.json").write_text(json.dumps({
            "round_id": 7, "path": str(f), "uploader": "u", "manual_upload_id": None,
            "received_at": datetime.now(timezone.utc).isoformat(), "started_at": None, "attempts": attempts}),
            encoding="utf-8")
        return f

    once, twice = job("einmal.replay", 1), job("zweimal.replay", 2)
    leftover = folder / "rest.replay"            # Upload ohne Auftrag (Abbruch mitten im Hochladen)
    leftover.write_bytes(b"z")
    app_module.recover_pending_replays()
    app_module._replay_jobs.join()
    assert seen == [("einmal.replay", 2)]        # zweiter und letzter Versuch
    assert not twice.exists() and not Path(str(twice) + ".job.json").exists()
    assert not leftover.exists()
    assert not Path(str(once) + ".job.json").exists()


def _lock_held_for(app_module, path, method="GET", **kw):
    app = app_module.app
    with app.test_request_context(path, method=method, **kw):
        early = app.preprocess_request()
        try:
            return early is None and bool(app_module.g.get("holds_write_lock"))
        finally:
            app.do_teardown_request()


def test_only_pages_and_uploads_run_outside_the_request_lock(app_module, client):
    def multipart():
        return dict(content_type="multipart/form-data", data={"replay": (io.BytesIO(b"x"), "a.replay")})

    assert _lock_held_for(app_module, "/api/matches") is True
    assert _lock_held_for(app_module, "/api/welcome") is True
    assert _lock_held_for(app_module, "/api/matches/1/join", "POST", json={}) is True
    # die Sperre lässt sich nicht umgehen, indem man eine normale Anfrage als "Upload" tarnt
    assert _lock_held_for(app_module, "/api/matches/1/join", "POST", **multipart()) is True
    assert _lock_held_for(app_module, "/", "GET") is False
    assert _lock_held_for(app_module, "/api/matches/1/replay", "POST", **multipart()) is False
    assert _lock_held_for(app_module, "/api/client/matches/1/replay", "POST", **multipart()) is False
    assert _lock_held_for(app_module, "/api/reports", "POST", **multipart()) is False
    # danach ist die Sperre wieder frei
    assert app_module._write_lock.acquire(timeout=1)
    app_module._write_lock.release()
    # übergroße Anfragen an normale Endpunkte werden gar nicht erst eingelesen
    make_user(app_module, "big1")
    login_as(client, "big1")
    res = client.post("/api/matches/1/join", data=b"x" * (app_module.SMALL_BODY_LIMIT + 1), content_type="application/json")
    assert res.status_code == 413


def test_api_requests_never_overlap(app_module):
    state = {"now": 0, "max": 0}

    def slow_view(**kw):
        state["now"] += 1
        state["max"] = max(state["max"], state["now"])
        _time.sleep(0.01)
        state["now"] -= 1
        return "ok"

    app_module.app.view_functions["api_matches"] = slow_view
    _hit_in_parallel(app_module, "/api/matches", n=8)
    assert state["max"] == 1


def test_waiting_for_other_services_does_not_hold_the_request_lock(app_module):
    app = app_module.app
    seen = {}

    def other_thread_gets_the_lock(timeout):
        def other():
            seen["free"] = app_module._write_lock.acquire(timeout=timeout)
            if seen["free"]:
                app_module._write_lock.release()
        t = _threading.Thread(target=other)
        t.start()
        t.join()
        return seen["free"]

    with app.test_request_context("/api/matches"):
        app.preprocess_request()
        try:
            assert app_module.g.get("holds_write_lock")
            assert other_thread_gets_the_lock(0.05) is False                        # normal: gesperrt
            assert app_module.outside_lock(other_thread_gets_the_lock, 1) is True   # beim Warten auf Discord & Co.: frei
            assert app_module.g.get("holds_write_lock")                             # danach wieder gehalten
            assert other_thread_gets_the_lock(0.05) is False
        finally:
            app.do_teardown_request()
    assert other_thread_gets_the_lock(1) is True


def test_saving_the_same_key_again_does_not_move_its_time(app_module, client):
    rid = _round_with_player(app_module, iso(timedelta(minutes=-5)), code="NOSAM1", uid="ks1")
    before = db_one(app_module, "SELECT match_code_set_at FROM scrim_rounds WHERE id=?", rid)["match_code_set_at"]
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/matches/{rid}/code", json={"code": "NOSAM1"}).status_code == 200
    assert db_one(app_module, "SELECT match_code_set_at FROM scrim_rounds WHERE id=?", rid)["match_code_set_at"] == before
    assert client.post(f"/api/admin/matches/{rid}/code", json={"code": "NOSAM2"}).status_code == 200
    row = db_one(app_module, "SELECT match_code, match_code_set_at FROM scrim_rounds WHERE id=?", rid)
    assert row["match_code"] == "NOSAM2" and row["match_code_set_at"] != before


def test_reminder_check_never_leaves_a_transaction_open(app_module, client):
    _round_with_player(app_module, iso(timedelta(minutes=4)), uid="rm1")
    c = app_module.get_db()
    app_module._last_reminder_check = None
    app_module.send_round_reminders_if_needed(c)        # legt die Erinnerung an
    assert not c.in_transaction
    app_module._last_reminder_check = None
    app_module.send_round_reminders_if_needed(c)        # schon gesendet: nichts Neues
    assert not c.in_transaction
    c.close()
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='rm1' AND type='round_reminder'")["c"] == 1


def test_client_asks_before_uploading_a_replay_nobody_needs(app_module, client):
    rid = _lobby_round(app_module, {"a": 31, "b": 32, "c": 33, "w": 34})
    headers = _client_headers(app_module, client, "c")
    guest = app_module.app.test_client()

    def needed(**body):
        res = guest.post(f"/api/client/matches/{rid}/replay-needed", json=body, headers=headers)
        assert res.status_code == 200
        return res.get_json()["needed"]

    assert needed(lengthMs=5 * 60000) is True
    assert needed() is True
    assert _apply(app_module, rid, "w", {"ownPlacement": 1, "totalPlayers": 4, "lengthMs": 8 * 60000,
                                         "eliminations": _elims([(33, 34), (32, 34), (31, 34)])})[0] == "applied"
    assert needed(lengthMs=5 * 60000) is False        # Match vollständig ausgewertet, Sieger belegt
    assert needed() is False
    assert guest.post(f"/api/client/matches/{rid}/replay-needed", json={}).status_code == 401     # ohne Client-Token
    assert guest.post("/api/client/matches/999999/replay-needed", json={}, headers=headers).get_json()["needed"] is False


def test_upload_endpoints_pass_a_clock_independent_match_start(app_module, client, monkeypatch):
    rid = _lobby_round(app_module, {"a": 41, "b": 42, "w": 44})
    captured = []
    monkeypatch.setattr(app_module, "enqueue_replay", lambda *a, **k: captured.append(k.get("started_at")))
    headers = _client_headers(app_module, client, "w")
    now = datetime.now(timezone.utc)
    # SP-Client, dessen PC-Uhr 2 Stunden nachgeht: Match begann vor 9 Minuten
    wrong_clock = now - timedelta(hours=2)
    res = app_module.app.test_client().post(
        f"/api/client/matches/{rid}/replay", headers=headers, content_type="multipart/form-data",
        data={"replay": (io.BytesIO(fake_replay_bytes(live=False)), "c.replay"),
              "startedAt": (wrong_clock - timedelta(minutes=9)).isoformat(), "sentAt": wrong_clock.isoformat()})
    assert res.status_code == 200
    assert abs((captured[-1] - (now - timedelta(minutes=9))).total_seconds()) < 5
    # ohne die zweite Zeit (oder ganz ohne Angaben) gibt es keinen Hinweis
    res = app_module.app.test_client().post(
        f"/api/client/matches/{rid}/replay", headers=headers, content_type="multipart/form-data",
        data={"replay": (io.BytesIO(fake_replay_bytes(live=False)), "c.replay"),
              "startedAt": (now - timedelta(minutes=9)).isoformat()})
    assert res.status_code == 200 and captured[-1] is None
    # Website: Dateiname (Ortszeit, UTC+1) und Dateizeit passen zusammen; die Test-Aufnahme ist 1 s lang
    login_as(client, "w")
    start = now - timedelta(minutes=9)
    local = start + timedelta(hours=1)
    name = local.strftime("UnsavedReplay-%Y.%m.%d-%H.%M.%S.replay")
    res = client.post(f"/api/matches/{rid}/replay", content_type="multipart/form-data",
                      data={"replay": (io.BytesIO(fake_replay_bytes(live=False)), name), "tzOffset": "-60",
                            "clientNow": str(int(now.timestamp() * 1000)),
                            "fileModified": str(int((start.timestamp() + 1) * 1000))})
    assert res.status_code == 200
    assert abs((captured[-1] - start).total_seconds()) < 5
    res = client.post(f"/api/matches/{rid}/replay", content_type="multipart/form-data",
                      data={"replay": (io.BytesIO(fake_replay_bytes(live=False)), "irgendwas.replay"), "tzOffset": "-60"})
    assert res.status_code == 200 and captured[-1] is None


def test_team_request_can_only_be_answered_before_the_round_starts(app_module, client):
    """Sonst könnte ein Mitspieler das Ergebnis abwarten: bei gutem Ausgang zusagen
    (und erst dann zahlen), bei schlechtem absagen (und dem Owner die Gebühr zurückholen)."""
    make_user(app_module, "tq_owner", credits=10)
    make_user(app_module, "tq_mate", credits=5)
    link_epic(app_module, "tq_owner", "1" * 32)
    link_epic(app_module, "tq_mate", "2" * 32)
    team_id = _make_duo(app_module, "tq_owner", "tq_mate", "DuoQ")
    prepaid = make_round(app_module, team_size=2, entry_fee=2)
    selfpay = make_round(app_module, team_size=2, entry_fee=2)
    login_as(client, "tq_owner")
    assert client.post(f"/api/matches/{prepaid}/join", json={"teamId": team_id, "payForTeammates": True}).status_code == 200
    assert client.post(f"/api/matches/{selfpay}/join", json={"teamId": team_id}).status_code == 200
    assert db_one(app_module, "SELECT credits FROM users WHERE id='tq_owner'")["credits"] == 4
    login_as(client, "tq_mate")
    assert {r["roundId"] for r in client.get("/api/matches/requests").get_json()["requests"]} == {prepaid, selfpay}

    # beide Runden haben begonnen (Schlüssel liegt vor, damit sie nicht verschoben werden)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ?, match_code = 'K', match_code_set_at = ? WHERE id IN (?, ?)",
                 (iso(timedelta(minutes=-3)), iso(timedelta(minutes=-5)), prepaid, selfpay))
    conn.commit()
    conn.close()
    assert client.get("/api/matches/requests").get_json()["requests"] == []
    for action in ("accept", "decline"):
        for rid in (prepaid, selfpay):
            res = client.post(f"/api/matches/requests/{rid}/{action}")
            # die unbestätigte Anfrage ist mit dem Start verfallen (Team unvollständig -> abgemeldet)
            assert res.status_code in (400, 404)
    assert db_one(app_module, "SELECT credits FROM users WHERE id='tq_mate'")["credits"] == 5      # nichts abgebucht
    # Der Mate hat nie zugesagt -> Team beim Start unvollständig: allein spielt der Owner
    # nicht, er wird abgemeldet und bekommt alles zurück (auch die für den Mate bezahlte Gebühr).
    assert db_one(app_module, "SELECT credits FROM users WHERE id='tq_owner'")["credits"] == 10
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE user_id IN ('tq_owner', 'tq_mate')")["c"] == 0



# ---------------------------------------------------------------------------
# Epic-Prüfung beim Eintragen, ein Name pro Konto, "?" bei falscher Spieler-ID
# ---------------------------------------------------------------------------

def test_same_display_name_only_on_one_account(app_module, client):
    for uid in ("nm1", "nm2", "nm3"):
        make_user(app_module, uid)
    login_as(client, "nm1")
    assert client.post("/api/epic/manual-link", json={"accountId": "a" * 32, "displayName": "ProGamer"}).status_code == 200
    # Gleicher Name, nur anders geschrieben (Groß-/Kleinschreibung, doppelte Leerzeichen am Rand): vergeben.
    login_as(client, "nm2")
    res = client.post("/api/epic/manual-link", json={"accountId": "b" * 32, "displayName": "  proGAMER "})
    assert res.status_code == 409 and res.get_json()["code"] == "epic_name_taken"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM epic_connections WHERE user_id='nm2'")["c"] == 0
    # "Pro Gamer" (mit Leerzeichen) kann bei Epic ein ANDERES Konto sein -> erlaubt.
    login_as(client, "nm3")
    assert client.post("/api/epic/manual-link", json={"accountId": "c" * 32, "displayName": "Pro  Gamer"}).status_code == 200
    assert client.get("/api/connections").get_json()["epic"]["username"] == "Pro Gamer"   # Leerzeichen bereinigt


def test_manual_reentry_cannot_rename_a_confirmed_link(app_module, client):
    make_user(app_module, "ren1")
    conn = sqlite3.connect(app_module.DB_PATH); conn.row_factory = sqlite3.Row
    assert app_module.link_epic_account(conn, "ren1", "d" * 32, "RealName") == "linked"      # per Epic-Login
    conn.close()
    login_as(client, "ren1")
    assert client.post("/api/epic/manual-link", json={"accountId": "d" * 32, "displayName": "FakeName"}).status_code == 200
    epic = client.get("/api/connections").get_json()["epic"]
    assert epic["username"] == "RealName" and epic["verified"] is True and epic["source"] == "oauth"
    # Eine noch unbestätigte Verknüpfung darf ihren Namen (Tippfehler) dagegen korrigieren.
    make_user(app_module, "ren2")
    login_as(client, "ren2")
    assert client.post("/api/epic/manual-link", json={"accountId": "e" * 32, "displayName": "Tipfehler"}).status_code == 200
    assert client.post("/api/epic/manual-link", json={"accountId": "e" * 32, "displayName": "Tippfehler"}).status_code == 200
    assert client.get("/api/connections").get_json()["epic"]["username"] == "Tippfehler"


def test_wrong_epic_account_keeps_player_in_round_but_without_placement(app_module, client):
    rid = _client_round(app_module, client, "mm1", "e7d" + "0" * 26 + "71f", verified=False)
    headers = {"Authorization": f"Bearer {_pair_client_token(app_module, client, 'mm1')}"}
    res = client.post(f"/api/client/matches/{rid}/report", json={"placement": 1, "epicIdHint": "abc...123"}, headers=headers)
    assert res.status_code == 409
    row = db_one(app_module, "SELECT status, placement, epic_mismatch FROM scrim_participants WHERE round_id=? AND user_id='mm1'", rid)
    assert row["status"] == "accepted" and row["placement"] is None and row["epic_mismatch"] == 1
    note = db_one(app_module, "SELECT body FROM notifications WHERE user_id='mm1' AND type='epic_mismatch'")["body"]
    assert "Epic-Konto" in note
    login_as(client, "admin_test_user")
    p = next(x for x in client.get(f"/api/admin/matches/{rid}").get_json()["participants"] if x["userId"] == "mm1")
    assert p["placement"] is None and p["placementSource"] == "epic_mismatch"
    # Nach Prüfung durch den Support trägt der Admin die Platzierung ein -> Hinweis erledigt.
    res = client.post(f"/api/admin/matches/{rid}/results", json={"placements": [{"userId": "mm1", "placement": 1}]})
    assert res.status_code == 200
    assert db_one(app_module, "SELECT epic_mismatch FROM scrim_participants WHERE round_id=? AND user_id='mm1'", rid)["epic_mismatch"] == 0


def test_completed_leaderboard_shows_mismatch_hint(app_module, client):
    rid = _client_round(app_module, client, "mm2", "d" * 32, verified=False)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_participants SET epic_mismatch = 1 WHERE round_id = ?", (rid,))
    conn.execute("UPDATE scrim_rounds SET status = 'completed' WHERE id = ?", (rid,))
    conn.commit(); conn.close()
    login_as(client, "mm2")
    data = client.get(f"/api/matches/{rid}").get_json()
    assert data["myLeaderboardEntry"]["epicMismatch"] is True and data["myLeaderboardEntry"]["placement"] is None


def test_own_replay_checks_the_epic_account_from_the_log(app_module, client):
    # Unbestätigt eingetragenes Konto, Sieger ohne Kill: taucht im Replay nicht auf.
    rid = _lobby_round(app_module, {"a": 1, "b": 2, "c": 3})
    make_user(app_module, "w2")
    w_epic = "e7d" + "1" * 26 + "71f"
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO epic_connections (user_id, epic_account_id, display_name) VALUES ('w2', ?, 'W')", (w_epic,))
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, checked_in_at) VALUES (?, 'w2', 'accepted', 1, ?)",
                 (rid, iso(timedelta(minutes=-20))))
    conn.commit(); conn.close()
    parsed = {"ownPlacement": 1, "totalPlayers": 4, "lengthMs": 8 * 60 * 1000,
              "eliminations": _elims([(3, 1), (2, 1), (1, None)])}
    # Falsches Konto laut Log -> keine Platzierung, Hinweis "?"
    conn = app_module.get_db()
    app_module.apply_replay_placements(conn, rid, "w2", parsed, epic_hint="abc...def")
    conn.close()
    assert db_one(app_module, "SELECT epic_mismatch FROM scrim_participants WHERE round_id=? AND user_id='w2'", rid)["epic_mismatch"] == 1
    assert db_one(app_module, "SELECT replay_placement FROM scrim_participants WHERE round_id=? AND user_id='w2'", rid)["replay_placement"] is None
    # Richtiges Konto laut Log -> der Sieg zählt, auch ohne Kill.
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_participants SET epic_mismatch = 0 WHERE round_id = ? AND user_id = 'w2'", (rid,))
    conn.commit(); conn.close()
    conn = app_module.get_db()
    app_module.apply_replay_placements(conn, rid, "w2", parsed, epic_hint="e7d...71f")
    conn.close()
    assert db_one(app_module, "SELECT replay_placement FROM scrim_participants WHERE round_id=? AND user_id='w2'", rid)["replay_placement"] == 1


def test_manual_link_never_asks_epic(app_module, client, monkeypatch):
    """Epics Konten-Schnittstelle kennt nur Konten, die sich per Epic-Login bei
    ScrimPass angemeldet haben -- jedes andere (echte) Konto käme als "nicht
    gefunden" zurück. Eine solche Abfrage hat einmal jedes neue Konto abgewiesen;
    beim Eintragen wird Epic deshalb gar nicht mehr gefragt."""
    def no_network(*a, **kw):
        raise AssertionError("beim Eintragen darf kein fremder Dienst aufgerufen werden")
    monkeypatch.setattr(app_module.requests, "get", no_network)
    monkeypatch.setattr(app_module.requests, "post", no_network)
    assert not hasattr(app_module, "epic_lookup_display_name")
    make_user(app_module, "newbie1")
    login_as(client, "newbie1")
    res = client.post("/api/epic/manual-link", json={"accountId": "f" * 32, "displayName": "NeuerSpieler"})
    assert res.status_code == 200
    epic = client.get("/api/connections").get_json()["epic"]
    assert epic["epicAccountId"] == "f" * 32 and epic["username"] == "NeuerSpieler" and epic["verified"] is False


# ---------------------------------------------------------------------------
# Prüfung vom 17.11.2026: Wertung, Auszahlung und Video-Upload
# ---------------------------------------------------------------------------

def _finalize(app_module, rid):
    c = app_module.get_db()
    app_module._finalize_round_automatically(c, c.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone())
    c.commit()
    c.close()


def test_refuted_client_report_is_gone_after_the_round_is_settled(app_module, client):
    """Der Client eines Angemeldeten meldet Platz 1, laut Replay war er gar nicht in
    der Lobby. Nach dem Abschluss darf diese Selbstmeldung nicht als Platzierung
    stehen bleiben (Leaderboard, Turnierwertung)."""
    rid = _lobby_round(app_module, {"a": 1, "b": 2, "faker": 77})
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_participants SET placement = 1, auto_reported = 1 WHERE round_id = ? AND user_id = 'faker'", (rid,))
    conn.commit(); conn.close()
    parsed = {"ownPlacement": 1, "totalPlayers": 2, "eliminations": _elims([(2, 1)])}
    assert _apply(app_module, rid, "a", parsed)[0] == "applied"
    _finalize(app_module, rid)
    rows = {r: db_one(app_module, "SELECT placement, credits_won FROM scrim_participants WHERE round_id=? AND user_id=?", rid, r)
            for r in ("a", "b", "faker")}
    assert rows["a"]["placement"] == 1 and rows["b"]["placement"] == 2
    assert rows["faker"]["placement"] is None and not rows["faker"]["credits_won"]
    login_as(client, "a")
    board = client.get(f"/api/matches/{rid}").get_json()["leaderboard"]
    assert [(e["userId"], e["placement"]) for e in board] == [("a", 1), ("b", 2), ("faker", None)]


def test_unmatched_player_id_gets_no_placement_no_kills_and_a_hint(app_module, client):
    """Jemand trägt die Epic-ID eines Mitspielers ein, der in der Lobby ist. Sein
    Client meldet ein anderes Konto -> keine Platzierung, keine Kills (auch nicht
    im Turnier), aber er bleibt angemeldet und sieht den Hinweis."""
    t, ids = _live_tournament(app_module, client, ["p1", "p2", "p3"])
    make_user(app_module, "thief")
    conn = sqlite3.connect(app_module.DB_PATH)
    # p1 ist (noch) nicht bei ScrimPass verknüpft; "thief" hat p1s Epic-ID eingetragen.
    conn.execute("DELETE FROM epic_connections WHERE user_id = 'p1'")
    conn.execute("INSERT INTO epic_connections (user_id, epic_account_id, display_name, source) VALUES ('thief', ?, 'P1', 'manual')", (_ep(1),))
    for gid in ids:
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, checked_in_at) VALUES (?, 'thief', 'accepted', 1, ?)",
                     (gid, iso(timedelta(minutes=-60))))
    conn.commit(); conn.close()
    headers = {"Authorization": f"Bearer {_pair_client_token(app_module, client, 'thief')}"}
    res = client.post(f"/api/client/matches/{ids[1]}/report", json={"placement": 1, "epicIdHint": "abc...def"}, headers=headers)
    assert res.status_code == 409 and res.get_json()["code"] == "epic_mismatch"
    # Meldung und Replay gehören zum frühesten Spiel, das dran und noch offen ist (Spiel 1).
    gid = db_one(app_module, "SELECT round_id FROM scrim_participants WHERE user_id='thief' AND epic_mismatch=1")["round_id"]
    assert gid == ids[0]
    # Replay dieses Spiels: Epic 1 (die eingetragene ID) gewinnt mit 2 Kills.
    replay = {"ownPlacement": 2, "totalPlayers": 3, "lengthMs": 2 * 60 * 1000, "eliminations": _elims([(3, 1), (2, 1)])}
    assert _apply(app_module, gid, "p2", replay)[0] == "applied"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM round_eliminations WHERE round_id=?", gid)["c"] == 2
    ranks = _ranks(app_module, gid)
    assert ranks["thief"] is None and ranks["p2"] is not None and ranks["p3"] is not None
    assert db_one(app_module, "SELECT status FROM scrim_participants WHERE round_id=? AND user_id='thief'", gid)["status"] == "accepted"
    login_as(client, "admin_test_user")
    st = {r["userId"]: r for r in client.get(f"/api/tournaments/{t['id']}").get_json()["tournament"]["standings"]}
    assert st["thief"]["kills"] == 0 and st["thief"]["total"] == 0
    # Nach dem Abschluss: "?" mit Hinweis, im Admin-Bereich als nicht zugeordnet markiert.
    _finalize(app_module, gid)
    login_as(client, "thief")
    mine = client.get(f"/api/matches/{gid}").get_json()["myLeaderboardEntry"]
    assert mine["placement"] is None and mine["epicMismatch"] is True and mine["kills"] == []
    login_as(client, "admin_test_user")
    p = next(x for x in client.get(f"/api/admin/matches/{gid}").get_json()["participants"] if x["userId"] == "thief")
    assert p["epicMismatch"] is True and p["placement"] is None


def test_client_report_without_any_epic_link_is_refused(app_module, client):
    rid = _client_round(app_module, client, "nolink", "9" * 32, verified=False)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("DELETE FROM epic_connections WHERE user_id = 'nolink'")
    conn.commit(); conn.close()
    headers = {"Authorization": f"Bearer {_pair_client_token(app_module, client, 'nolink')}"}
    res = client.post(f"/api/client/matches/{rid}/report", json={"placement": 2, "epicIdHint": "abc...def"}, headers=headers)
    assert res.status_code == 400 and res.get_json()["code"] == "epic_not_linked"
    assert db_one(app_module, "SELECT epic_mismatch FROM scrim_participants WHERE round_id=? AND user_id='nolink'", rid)["epic_mismatch"] == 0


def test_approved_payout_can_be_marked_paid_after_epic_link_was_removed(app_module, client):
    make_user(app_module, "pp1", credits=50)
    link_epic(app_module, "pp1", "1" * 32, verified=True)
    login_as(client, "pp1")
    assert client.post("/api/payout/bank-details", json=BANK_DETAILS).status_code == 200
    assert client.post("/api/payout/request", json={"amountCents": 2000}).status_code == 200
    request_id = db_one(app_module, "SELECT id FROM payout_requests WHERE user_id='pp1'")["id"]
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/payout-requests/{request_id}", json={"status": "approved"}).status_code == 200
    # Der Support entfernt danach die Verknüpfung -- die schon genehmigte (und
    # überwiesene) Auszahlung muss sich trotzdem als ausgezahlt vermerken lassen.
    res = client.post("/api/admin/users/pp1/epic/unlink")
    assert res.status_code == 200 and res.get_json()["openRounds"] == 0
    assert client.post(f"/api/admin/payout-requests/{request_id}", json={"status": "paid"}).status_code == 200


def test_admin_unlink_reports_open_rounds(app_module, client):
    rid = _client_round(app_module, client, "opn1", "2" * 32, verified=False)
    login_as(client, "admin_test_user")
    res = client.post("/api/admin/users/opn1/epic/unlink")
    assert res.status_code == 200 and res.get_json()["openRounds"] == 1


def test_video_upload_is_refused_before_the_file_is_read(app_module, client):
    make_user(app_module, "vu1")             # kein Epic-Konto eingetragen
    login_as(client, "vu1")
    res = client.post("/api/epic/verification", data={"video": (io.BytesIO(b"x" * 4096), "clip.mp4")},
                      content_type="multipart/form-data")
    assert res.status_code == 400 and res.get_json()["code"] == "epic_not_linked"
    assert list(app_module.EPIC_VERIFY_DIR.iterdir()) == []


def test_video_storage_budget_and_link_fallback(app_module, client, monkeypatch):
    _payout_ready_user(app_module, client, "vb1", "3" * 32)
    monkeypatch.setattr(app_module, "EPIC_VERIFY_TOTAL_BYTES", 100 * 1024)
    big = io.BytesIO(b"x" * (200 * 1024))
    res = client.post("/api/epic/verification", data={"video": (big, "clip.mp4")}, content_type="multipart/form-data")
    assert res.status_code == 507 and res.get_json()["code"] == "storage_full"
    assert list(app_module.EPIC_VERIFY_DIR.iterdir()) == []
    # Ein Link geht immer.
    res = client.post("/api/epic/verification", data={"link": "https://example.com/clip"}, content_type="multipart/form-data")
    assert res.status_code == 200 and res.get_json()["status"] == "pending"
    # Die Admins erfahren es über die Glocke.
    n = db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='admin_test_user' AND type='epic_review'")["c"]
    assert n == 1


def test_orphaned_verification_videos_are_removed_on_startup(app_module, client):
    import os
    _payout_ready_user(app_module, client, "vo1", "4" * 32)
    res = client.post("/api/epic/verification", data={"video": (io.BytesIO(b"x" * 2048), "clip.mp4")},
                      content_type="multipart/form-data")
    assert res.status_code == 200
    kept = db_one(app_module, "SELECT video_file FROM epic_verifications WHERE user_id='vo1'")["video_file"]
    old_orphan = app_module.EPIC_VERIFY_DIR / "abbruch.mp4"
    new_orphan = app_module.EPIC_VERIFY_DIR / "laeuft-gerade.mp4"
    old_orphan.write_bytes(b"x"); new_orphan.write_bytes(b"x")
    stale = datetime.now().timestamp() - 3600
    os.utime(old_orphan, (stale, stale))
    os.utime(app_module.EPIC_VERIFY_DIR / kept, (stale, stale))
    app_module.cleanup_orphan_verification_videos()
    assert not old_orphan.exists()                       # Rest eines abgebrochenen Uploads
    assert new_orphan.exists()                           # könnte ein Upload sein, der gerade läuft
    assert (app_module.EPIC_VERIFY_DIR / kept).exists()  # gehört zu einer offenen Bestätigung


def test_rejection_note_reads_as_a_sentence(app_module, client):
    _payout_ready_user(app_module, client, "vn1", "5" * 32)
    client.post("/api/epic/verification", data={"link": "https://example.com/clip"}, content_type="multipart/form-data")
    login_as(client, "admin_test_user")
    ver = next(v for v in client.get("/api/admin/epic-verifications").get_json()["verifications"] if v["userId"] == "vn1")
    client.post(f"/api/admin/epic-verifications/{ver['id']}", json={"decision": "reject", "note": "Konto-ID nicht lesbar"})
    body = db_one(app_module, "SELECT body FROM notifications WHERE user_id='vn1' AND type='epic_rejected'")["body"]
    assert body == "Dein Bestätigungsvideo reicht leider nicht aus: Konto-ID nicht lesbar. Lade bitte ein neues Video hoch."


# ---------------------------------------------------------------------------
# Admin: Spielerliste mit Epic-Konto und Filter nach Turnier / Runde
# ---------------------------------------------------------------------------

def test_admin_player_list_with_tournament_and_round_filter(app_module, client):
    t, ids = _live_tournament(app_module, client, ["pa", "pb"])
    rid = make_round(app_module, starts_at=iso(timedelta(hours=2)), entry_fee=0, min_players=1)
    make_user(app_module, "pc", username="Charlie")
    link_epic(app_module, "pc", "c" * 32, verified=False)
    make_user(app_module, "pd", username="NoEpic")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'pc', 'accepted', 1)", (rid,))
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'pd', 'accepted', 1)", (rid,))
    conn.execute("UPDATE scrim_participants SET epic_mismatch = 1 WHERE round_id = ? AND user_id = 'pa'", (ids[0],))
    conn.commit(); conn.close()
    login_as(client, "admin_test_user")

    events = client.get("/api/admin/player-filters").get_json()["events"]
    keys = {e["key"]: e for e in events}
    assert f"t{t['id']}" in keys and keys[f"t{t['id']}"]["kind"] == "tournament"
    assert f"r{rid}" in keys and keys[f"r{rid}"]["kind"] == "round"
    assert not any(k == f"r{g}" for g in ids for k in keys)      # Turnierspiele erscheinen nicht einzeln

    allp = {p["userId"]: p for p in client.get("/api/admin/players").get_json()["players"]}
    assert allp["pa"]["epicAccountId"] == _ep(1) and allp["pa"]["epicVerified"] is True
    assert allp["pc"]["epicName"] == "pc" and allp["pc"]["epicVerified"] is False
    assert allp["pd"]["epicAccountId"] is None                   # angemeldet, aber ohne Epic-Konto
    reg = allp["pa"]["registrations"]
    assert len(reg) == 1 and reg[0]["kind"] == "tournament" and reg[0]["epicMismatch"] is True

    only_t = client.get(f"/api/admin/players?filter=t{t['id']}").get_json()["players"]
    assert sorted(p["userId"] for p in only_t) == ["pa", "pb"]
    only_r = client.get(f"/api/admin/players?filter=r{rid}").get_json()["players"]
    assert sorted(p["userId"] for p in only_r) == ["pc", "pd"]
    found = client.get("/api/admin/players?q=" + "c" * 10).get_json()["players"]
    assert [p["userId"] for p in found] == ["pc"]
    login_as(client, "pa")
    assert client.get("/api/admin/players").status_code in (302, 401, 403)


# ---------------------------------------------------------------------------
# Epic-Konto: Änderungsanfrage statt E-Mail an den Support
# ---------------------------------------------------------------------------

def test_epic_change_request_name_is_applied_by_admin(app_module, client):
    make_user(app_module, "ch1", username="Changer")
    link_epic(app_module, "ch1", "1" * 32, verified=True)
    login_as(client, "ch1")
    assert client.post("/api/epic/change-request", json={"kind": "name", "newDisplayName": "x"}).status_code == 400
    res = client.post("/api/epic/change-request", json={"kind": "name", "newDisplayName": "NeuerName", "message": "Name geändert"})
    assert res.status_code == 200
    assert client.get("/api/connections").get_json()["epic"]["changeRequestOpen"] is True
    res = client.post("/api/epic/change-request", json={"kind": "name", "newDisplayName": "Nochmal"})
    assert res.status_code == 400 and res.get_json()["code"] == "request_open"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='admin_test_user' AND type='epic_change'")["c"] == 1

    login_as(client, "admin_test_user")
    req = client.get("/api/admin/epic-change-requests").get_json()["requests"][0]
    assert req["kind"] == "name" and req["newName"] == "NeuerName" and req["message"] == "Name geändert"
    assert client.post(f"/api/admin/epic-change-requests/{req['id']}", json={"decision": "apply"}).status_code == 200
    row = db_one(app_module, "SELECT display_name, epic_account_id, verified_at FROM epic_connections WHERE user_id='ch1'")
    assert row["display_name"] == "NeuerName" and row["epic_account_id"] == "1" * 32 and row["verified_at"]   # Name allein: bleibt bestätigt
    login_as(client, "ch1")
    assert client.get("/api/connections").get_json()["epic"]["changeRequestOpen"] is False
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='ch1' AND type='epic_change_done'")["c"] == 1


def test_epic_change_request_new_id_becomes_unconfirmed_and_is_checked(app_module, client):
    make_user(app_module, "ch2")
    link_epic(app_module, "ch2", "2" * 32, verified=True)
    make_user(app_module, "other2")
    link_epic(app_module, "other2", "3" * 32)
    login_as(client, "ch2")
    assert client.post("/api/epic/change-request", json={"kind": "id", "newAccountId": "kurz"}).status_code == 400
    assert client.post("/api/epic/change-request", json={"kind": "id", "newAccountId": "3" * 32}).status_code == 200
    login_as(client, "admin_test_user")
    req = client.get("/api/admin/epic-change-requests").get_json()["requests"][0]
    assert req["newIdTakenBy"]                                  # Admin sieht: ID hängt schon woanders
    res = client.post(f"/api/admin/epic-change-requests/{req['id']}", json={"decision": "apply"})
    assert res.status_code == 400                               # wird nicht übernommen
    res = client.post(f"/api/admin/epic-change-requests/{req['id']}", json={"decision": "reject", "note": "ID gehört jemand anderem"})
    assert res.status_code == 200
    body = db_one(app_module, "SELECT body FROM notifications WHERE user_id='ch2' AND type='epic_change_rejected'")["body"]
    assert body == "Deine Änderungsanfrage zum Epic-Konto wurde abgelehnt: ID gehört jemand anderem."
    # Zweiter Versuch mit freier ID: übernommen, danach unbestätigt.
    login_as(client, "ch2")
    assert client.post("/api/epic/change-request", json={"kind": "both", "newAccountId": "4" * 32, "newDisplayName": "Neu"}).status_code == 200
    login_as(client, "admin_test_user")
    req = next(r for r in client.get("/api/admin/epic-change-requests").get_json()["requests"] if r["status"] == "open")
    assert client.post(f"/api/admin/epic-change-requests/{req['id']}", json={"decision": "apply"}).status_code == 200
    row = db_one(app_module, "SELECT display_name, epic_account_id, source, verified_at FROM epic_connections WHERE user_id='ch2'")
    assert row["epic_account_id"] == "4" * 32 and row["display_name"] == "Neu"
    assert row["verified_at"] is None and row["source"] == "manual"


def test_epic_disconnect_points_to_the_change_request(app_module, client):
    make_user(app_module, "ch3")
    link_epic(app_module, "ch3", "5" * 32)
    login_as(client, "ch3")
    res = client.post("/api/epic/disconnect")
    assert res.status_code == 400 and "Änderungsanfrage" in res.get_json()["error"]
    make_user(app_module, "ch4")
    login_as(client, "ch4")
    res = client.post("/api/epic/change-request", json={"kind": "name", "newDisplayName": "Egal"})
    assert res.status_code == 400 and res.get_json()["code"] == "epic_not_linked"


# ---------------------------------------------------------------------------
# Support-Nachrichten aus der Seite (statt E-Mail)
# ---------------------------------------------------------------------------

def test_support_message_reaches_admin_and_reply_reaches_player(app_module, client):
    rid = _client_round(app_module, client, "sup1", "6" * 32, verified=False)
    login_as(client, "sup1")
    assert client.post("/api/support", json={"subject": "", "message": "Hallo zusammen"}).status_code == 400
    assert client.post("/api/support", json={"subject": "Hilfe", "message": "kurz"[:3]}).status_code == 400
    res = client.post("/api/support", json={"subject": "Keine Platzierung – Runde", "message": "Replays waren bei mir aus.",
                                             "roundId": rid, "topic": "no_recording"})
    assert res.status_code == 200
    # fremde Runde wird nicht übernommen, unbekanntes Thema wird "general"
    client.post("/api/support", json={"subject": "Frage", "message": "Allgemeine Frage", "roundId": 99999, "topic": "quatsch"})
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='admin_test_user' AND type='support_new'")["c"] == 2

    login_as(client, "admin_test_user")
    msgs = client.get("/api/admin/support").get_json()["messages"]
    first = next(m for m in msgs if m["subject"] == "Keine Platzierung – Runde")
    other = next(m for m in msgs if m["subject"] == "Frage")
    assert first["roundId"] == rid and first["roundName"] and first["topic"] == "no_recording" and first["epicAccountId"] == "6" * 32
    assert other["roundId"] is None and other["topic"] == "general"
    assert client.post(f"/api/admin/support/{first['id']}", json={}).status_code == 400
    assert client.post(f"/api/admin/support/{first['id']}", json={"reply": "Platz eingetragen.", "done": True}).status_code == 200
    n = db_one(app_module, "SELECT title, body FROM notifications WHERE user_id='sup1' AND type='support_reply'")
    assert n["title"] == "Antwort vom Support: Keine Platzierung – Runde" and n["body"] == "Platz eingetragen."
    assert client.post(f"/api/admin/support/{other['id']}", json={"done": True}).status_code == 200
    states = {m["id"]: m["status"] for m in client.get("/api/admin/support").get_json()["messages"]}
    assert states[first["id"]] == "answered" and states[other["id"]] == "done"     # beantwortet = archiviert


def test_missing_placement_causes_are_told_apart_and_players_notified(app_module, client):
    # Lobby mit vollständigem Replay: "kein" ist angemeldet, kommt aber nicht vor.
    rid = _lobby_round(app_module, {"a": 1, "b": 2, "kein": 9})
    parsed = {"ownPlacement": 1, "totalPlayers": 2, "eliminations": _elims([(2, 1)])}
    assert _apply(app_module, rid, "a", parsed)[0] == "applied"
    c = app_module.get_db()
    row = c.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone()
    assert app_module.placement_issues(c, row, {"kein"}) == {"kein": "not_in_recording"}
    c.close()
    # Runde ohne jede Aufzeichnung: mit/ohne Client, veralteter Client
    rid2 = _lobby_round(app_module, {"x1": 11, "x2": 12, "x3": 13})
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_participants SET checked_in_at = NULL WHERE round_id = ? AND user_id = 'x2'", (rid2,))
    conn.execute("UPDATE scrim_participants SET client_outdated = 1 WHERE round_id = ? AND user_id = 'x3'", (rid2,))
    conn.commit(); conn.close()
    c = app_module.get_db()
    row2 = c.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid2,)).fetchone()
    assert app_module.placement_issues(c, row2, {"x1", "x2", "x3"}) == {
        "x1": "no_recording_client", "x2": "no_recording", "x3": "client_outdated"}
    c.close()
    # Beim Abschluss bekommt jeder ohne Platzierung eine Benachrichtigung mit der Ursache.
    _finalize(app_module, rid)
    _finalize(app_module, rid2)
    body = lambda uid: db_one(app_module, "SELECT body FROM notifications WHERE user_id=? AND type='placement_missing'", uid)["body"]
    # Glocke nur, wenn ein eigenes Replay hilft -- kurz; "nicht in der Aufzeichnung" steht nur auf der Seite
    n = lambda uid: db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id=? AND type='placement_missing'", uid)["c"]
    assert n("kein") == 0
    assert body("x1") == "Lade dein Replay hoch, dann wird dein Platz angezeigt."
    assert body("x3") == "Lade dein Replay hoch, dann wird dein Platz angezeigt."
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='a' AND type='placement_missing'")["c"] == 0


def test_open_round_shows_own_issue_with_upload_hint(app_module, client):
    rid = _lobby_round(app_module, {"o1": 21, "o2": 22})
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET finished_at = ? WHERE id = ?", (iso(timedelta(minutes=-1)), rid))
    conn.commit(); conn.close()
    login_as(client, "o1")
    mine = client.get(f"/api/matches/{rid}").get_json()["match"]["myResult"]
    assert mine["placement"] is None and mine["issue"] == "no_recording_client" and mine["replayHelps"] is True


def test_outdated_client_report_is_remembered_for_the_hint(app_module, client):
    rid = _client_round(app_module, client, "old1", "7" * 32, verified=False)
    headers = {"Authorization": f"Bearer {_pair_client_token(app_module, client, 'old1')}"}
    res = client.post(f"/api/client/matches/{rid}/report", json={"placement": 4}, headers=headers)
    assert res.status_code == 400 and res.get_json()["code"] == "client_update_required"
    assert db_one(app_module, "SELECT client_outdated FROM scrim_participants WHERE round_id=? AND user_id='old1'", rid)["client_outdated"] == 1


# ---------------------------------------------------------------------------
# Jeder Fehlerfall erreicht den Spieler (Prüfung vom 17.11.2026)
# ---------------------------------------------------------------------------

def test_payout_rejection_and_approval_notify_the_player(app_module, client):
    make_user(app_module, "pn1", credits=50)
    link_epic(app_module, "pn1", "8" * 32, verified=True)
    login_as(client, "pn1")
    client.post("/api/payout/bank-details", json=BANK_DETAILS)
    client.post("/api/payout/request", json={"amountCents": 1500})
    client.post("/api/payout/request", json={"amountCents": 1200})
    ids = [r["id"] for r in client.get("/api/payout/requests").get_json()["requests"]]
    login_as(client, "admin_test_user")
    client.post(f"/api/admin/payout-requests/{ids[0]}", json={"status": "rejected", "reason": "IBAN ungültig"})
    client.post(f"/api/admin/payout-requests/{ids[1]}", json={"status": "approved"})
    rows = {r["type"]: r for r in sqlite3.connect(app_module.DB_PATH).execute(
        "SELECT type, title, body, link FROM notifications WHERE user_id='pn1'").fetchall() for r in [dict(zip(("type", "title", "body", "link"), r))]}
    assert rows["payout_rejected"]["body"].endswith("wurde abgelehnt: IBAN ungültig. Die Tokens sind wieder auf deinem Konto.")
    assert rows["payout_rejected"]["link"] == "profile:payout"
    assert "genehmigt" in rows["payout_approved"]["body"]


def test_manual_completion_notifies_players_without_placement(app_module, client):
    rid = _lobby_round(app_module, {"m1": 31, "m2": 32})
    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{rid}/results", json={"placements": [{"userId": "m1", "placement": 1}]})
    assert res.status_code == 200
    n = db_one(app_module, "SELECT title, link FROM notifications WHERE user_id='m2' AND type='placement_missing'")
    assert n["title"].endswith("Platz fehlt noch") and n["link"] == f"round:{rid}"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='m1' AND type='placement_missing'")["c"] == 0
    # Spätere Korrektur derselben Runde schickt keine zweite Meldung.
    client.post(f"/api/admin/matches/{rid}/results", json={"placements": [{"userId": "m1", "placement": 1}]})
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='m2' AND type='placement_missing'")["c"] == 1


def test_problem_report_lands_in_support_inbox(app_module, client):
    rid = _client_round(app_module, client, "pr1", "9" * 32, verified=False)
    login_as(client, "pr1")
    assert client.post(f"/api/matches/{rid}/problem-report", json={"description": "Platzierung falsch"}).status_code == 200
    login_as(client, "admin_test_user")
    msg = client.get("/api/admin/support").get_json()["messages"][0]
    assert msg["roundId"] == rid and msg["subject"].startswith("Problem bei") and msg["message"] == "Platzierung falsch"


def test_cheat_report_decision_notifies_reporter(app_module, client):
    make_user(app_module, "cr1")
    login_as(client, "cr1")
    client.post("/api/reports", data={"reportedName": "Cheater123", "description": "Aimbot"}, content_type="multipart/form-data")
    rid = db_one(app_module, "SELECT id FROM cheat_reports WHERE reporter_user_id='cr1'")["id"]
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/reports/{rid}", json={"status": "dismissed"}).status_code == 200
    body = db_one(app_module, "SELECT body FROM notifications WHERE user_id='cr1' AND type='report_done'")["body"]
    assert "Cheater123" in body and "keinen Verstoß" in body


def test_notifications_carry_a_click_target(app_module, client):
    rid = _client_round(app_module, client, "nl1", "e7d" + "0" * 26 + "71f", verified=False)
    headers = {"Authorization": f"Bearer {_pair_client_token(app_module, client, 'nl1')}"}
    client.post(f"/api/client/matches/{rid}/report", json={"placement": 2, "epicIdHint": "abc...123"}, headers=headers)
    login_as(client, "nl1")
    items = client.get("/api/notifications").get_json()["notifications"]
    mismatch = next(n for n in items if n["type"] == "epic_mismatch")
    assert mismatch["link"] == f"round:{rid}"


# ---------------------------------------------------------------------------
# Komplett-Szenario: Turnier mit 4 Spielen, Codes über den Admin-Bereich,
# mehrere Spieler auf verschiedenen Spielseiten, Client-Aktivierung
# ---------------------------------------------------------------------------

def test_four_game_tournament_codes_are_consistent_for_everyone(app_module, client):
    rid, t = _make_tournament(app_module, client)
    ids = [r["id"] for r in t["rounds"]]
    base = datetime.now(timezone.utc) + timedelta(hours=3)
    conn = sqlite3.connect(app_module.DB_PATH)
    for i, gid in enumerate(ids):                 # Spiel 1..4 alle 35 Minuten
        conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?", ((base + timedelta(minutes=35 * i)).strftime(FMT), gid))
    conn.commit(); conn.close()
    # Spieler meldet sich über Spiel 1 an -> ist in allen 4 Spielen
    for gid in ids:
        assert db_one(app_module, "SELECT status FROM scrim_participants WHERE round_id=? AND user_id='p1'", gid)["status"] == "accepted"

    # Admin trägt alle 4 Codes über den Admin-Bereich ein (schon vorab)
    login_as(client, "admin_test_user")
    for i, gid in enumerate(ids):
        assert client.post(f"/api/admin/matches/{gid}/code", json={"code": f"CODE{i + 1}"}).status_code == 200
    # Zeitpunkt des Eintragens = jetzt (vor allen Spielen)
    c = app_module.get_db()
    rows = {g: c.execute("SELECT * FROM scrim_rounds WHERE id = ?", (g,)).fetchone() for g in ids}

    def view(page_gid, minutes_after_base):
        now = base + timedelta(minutes=minutes_after_base)
        return app_module.match_code_view(c, rows[page_gid], True, now=now)

    expected = [
        (-5, None, None, "idle"),   # vor Spiel 1: noch keine Karte (erscheint 2 Min. vorher)
        (-1, 1, "CODE1", "code"),   # 1 Min. vor Spiel 1: Code 1
        (7, 1, "CODE1", "code"),    # Spiel 1 läuft (Code 10 Min. sichtbar)
        (10, None, None, "idle"),   # 12 Min. nach Erscheinen: Karte weg
        (20, None, None, "idle"),   # Code 1 abgelaufen -> Karte weg bis zum nächsten Code
        (34, 2, "CODE2", "code"),   # 1 Min. vor Spiel 2
        (69, 3, "CODE3", "code"),   # 1 Min. vor Spiel 3
        (104, 4, "CODE4", "code"),  # 1 Min. vor Spiel 4
    ]
    for minute, game, code, state in expected:
        # alle Spieler sehen dasselbe -- egal, auf welcher Spielseite sie sind
        views = [view(g, minute) for g in ids]
        for v in views:
            assert v["matchCodeGame"] == game, (minute, v)
            assert v["matchCode"] == code, (minute, v)
            assert (state == "idle") == bool(v.get("matchCodeIdle")), (minute, v)
    c.close()

    # Der Client aktiviert sich gleich für alle 4 Spiele (zugesagt, alle offen)
    headers = {"Authorization": f"Bearer {_pair_client_token(app_module, client, 'p1')}"}
    listed = [m["id"] for m in client.get("/api/client/matches", headers=headers).get_json()["matches"]]
    assert set(ids) <= set(listed)
    for gid in ids:
        assert client.post(f"/api/client/matches/{gid}/activate", headers=headers).status_code == 200
    for gid in ids:
        assert db_one(app_module, "SELECT checked_in_at FROM scrim_participants WHERE round_id=? AND user_id='p1'", gid)["checked_in_at"]

    # Nach dem Start kann niemand mehr dazukommen, angemeldete bleiben für alle Spiele angemeldet
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?", (iso(timedelta(minutes=-50)), ids[0]))
    conn.execute("UPDATE scrim_rounds SET status = 'completed', completed_at = ? WHERE id = ?", (iso(timedelta(minutes=-5)), ids[0]))
    conn.commit(); conn.close()
    make_user(app_module, "spaet")
    link_epic(app_module, "spaet", "5a" + "0" * 30)
    login_as(client, "spaet")
    assert client.post(f"/api/matches/{ids[0]}/join").status_code in (400, 404)
    assert client.post(f"/api/matches/{ids[1]}/join").status_code == 400
    login_as(client, "p1")
    for gid in ids[1:]:
        assert db_one(app_module, "SELECT status FROM scrim_participants WHERE round_id=? AND user_id='p1'", gid)["status"] == "accepted"
    # Wer Spiel 1 abgeschlossen sieht: keine Karte, bis der Code des nächsten Spiels erscheint
    m = client.get(f"/api/matches/{ids[0]}").get_json()["match"]
    assert m.get("matchCodeIdle") is True
    assert m["tournament"]["currentGameNo"] == 2


def test_late_admin_code_and_retyped_code_keep_players_in_sync(app_module, client):
    """Code für Spiel 2 kommt erst nach dem Start (Verspätung) und wird einmal
    korrigiert -- alle sehen sofort den neuen Code, niemand bleibt bei Spiel 1 hängen."""
    rid, t = _make_tournament(app_module, client)
    ids = [r["id"] for r in t["rounds"]]
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ?, match_code = 'G1', match_code_set_at = ? WHERE id = ?",
                 (iso(timedelta(minutes=-45)), iso(timedelta(minutes=-47)), ids[0]))
    conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?", (iso(timedelta(minutes=-3)), ids[1]))
    conn.commit(); conn.close()
    login_as(client, "p2")
    m = client.get(f"/api/matches/{ids[3]}").get_json()["match"]
    assert m.get("matchCodeIdle") is True and m["matchCode"] is None
    login_as(client, "admin_test_user")
    client.post(f"/api/admin/matches/{ids[1]}/code", json={"code": "TIPPFEHLER"})
    client.post(f"/api/admin/matches/{ids[1]}/code", json={"code": "RICHTIG"})
    for uid, page in (("p1", ids[0]), ("p2", ids[1]), ("p3", ids[3])):
        login_as(client, uid)
        m = client.get(f"/api/matches/{page}").get_json()["match"]
        assert m["matchCodeGame"] == 2 and m["matchCode"] == "RICHTIG", (uid, m)
    # Nicht angemeldete sehen keinen Code
    make_user(app_module, "fremd")
    login_as(client, "fremd")
    m = client.get(f"/api/matches/{ids[1]}").get_json()["match"]
    assert m["matchCode"] is None


def test_support_menu_categories_are_kept(app_module, client):
    make_user(app_module, "cat1")
    login_as(client, "cat1")
    for topic in ("payout", "tournament", "account", "general"):
        assert client.post("/api/support", json={"subject": f"Frage {topic}", "message": "Meine Frage dazu", "topic": topic}).status_code == 200
    login_as(client, "admin_test_user")
    topics = sorted(m["topic"] for m in client.get("/api/admin/support").get_json()["messages"])
    assert topics == ["account", "general", "payout", "tournament"]


def test_tournament_winnings_are_withdrawable_from_10_euros(app_module, client):
    """Turniergewinn -> auszahlbare Tokens -> direkt auszahlen ab 10 Tokens (1 Token = 1 €)."""
    make_user(app_module, "tw1")
    link_epic(app_module, "tw1", "ab" * 16, verified=True)
    conn = app_module.get_db()
    app_module.add_round_winnings(conn, "tw1", 12, 1, "tournament_reward", "t1")
    conn.commit(); conn.close()
    assert db_one(app_module, "SELECT credits FROM users WHERE id='tw1'")["credits"] == 12
    login_as(client, "tw1")
    assert client.post("/api/payout/bank-details", json=BANK_DETAILS).status_code == 200
    assert client.post("/api/payout/request", json={"tokens": 9, "method": "bank"}).status_code == 400
    assert client.post("/api/payout/request", json={"tokens": 13, "method": "bank"}).status_code == 400
    res = client.post("/api/payout/request", json={"tokens": 12, "method": "bank"})
    assert res.status_code == 200 and res.get_json()["amountCents"] == 1116 and res.get_json()["credits"] == 0
    # Gratis-Tokens (z. B. aus Gratis-Runden) sind nicht auszahlbar
    conn = app_module.get_db()
    app_module.add_round_winnings(conn, "tw1", 15, 0, "match_reward", "r1")
    conn.commit(); conn.close()
    assert client.post("/api/payout/request", json={"tokens": 10, "method": "bank"}).status_code == 400


# ---------------------------------------------------------------------------
# Mehrheitsabgleich über die Fortnite-Session (Lobby) und Epic-Konto-Abgleich
# ---------------------------------------------------------------------------
def _sid(n):
    return f"{n:032x}"


def _report(client, headers, rid, placement=None, session=None, started_min=0, playlist="Playlist_ShowdownAlt_Solo",
            account=None, name=None):
    now = datetime.now(timezone.utc)
    body = {"sessionId": _sid(session), "playlist": playlist,
            "matchStartedAt": (now + timedelta(minutes=started_min)).isoformat(), "sentAt": now.isoformat()}
    if account:
        body["epicAccountId"] = account
    if name:
        body["epicDisplayName"] = name
    if placement is None:
        return client.post(f"/api/client/matches/{rid}/session", headers=headers, json=body)
    body["placement"] = placement
    return client.post(f"/api/client/matches/{rid}/report", headers=headers, json=body)


def _placements(app_module, rid):
    conn = sqlite3.connect(app_module.DB_PATH)
    rows = dict(conn.execute("SELECT user_id, placement FROM scrim_participants WHERE round_id = ?", (rid,)).fetchall())
    conn.close()
    return rows


def test_pub_match_between_games_does_not_count_the_lobby_with_most_players_does(app_module, client):
    players = ["p1", "p2", "p3", "p4", "p5"]
    t, ids = _live_tournament(app_module, client, players)
    h = {u: _client_headers(app_module, client, u) for u in players}
    # p5 spielt während Spiel 2 ein Pub-Match (Session 99) und meldet als Erster Platz 1
    res = _report(client, h["p5"], ids[1], 1, session=99)
    assert res.status_code == 200
    # die anderen vier sind in der echten Lobby (Session 2) -- auch wenn der Client das Spiel falsch rät
    for u in ("p1", "p2", "p3", "p4"):
        assert _report(client, h[u], ids[3 if u == "p4" else 1], None, session=2).status_code == 200
    res = _report(client, h["p1"], ids[1], 3, session=2).get_json()
    assert res["counted"] is True and res["gameNo"] == 2
    p = _placements(app_module, ids[1])
    assert p["p1"] == 3 and p["p5"] is None          # Pub-Platzierung zurückgenommen
    res = _report(client, h["p5"], ids[1], 1, session=99).get_json()
    assert res["counted"] is False and res["reason"]
    # und ein Replay aus dem Pub-Match wird abgelehnt
    parsed = {"ownPlacement": 1, "totalPlayers": 4, "eliminations": _elims([(91, 5), (92, 5), (93, 5)]),
              "sessionId": _sid(99)}
    assert _apply(app_module, ids[1], "p5", parsed)[0] == "no_match_found"


def test_session_of_game_one_reported_late_still_counts_for_game_one(app_module, client):
    players = ["p1", "p2", "p3"]
    t, ids = _live_tournament(app_module, client, players)
    h = {u: _client_headers(app_module, client, u) for u in players}
    for u in players:
        _report(client, h[u], ids[0], None, session=1, started_min=-38)
    res = _report(client, h["p2"], ids[1], 2, session=1, started_min=-38).get_json()
    assert res["gameNo"] == 1
    assert _placements(app_module, ids[0])["p2"] == 2 and _placements(app_module, ids[1])["p2"] is None


def test_lobby_in_wrong_mode_still_counts_by_majority_and_admin_is_told(app_module, client):
    players = ["p1", "p2", "p3"]
    t, ids = _live_tournament(app_module, client, players)
    h = {u: _client_headers(app_module, client, u) for u in players}
    for u in players:
        _report(client, h[u], ids[1], None, session=7, playlist="Playlist_DefaultDuo")
    res = _report(client, h["p1"], ids[1], 1, session=7, playlist="Playlist_DefaultDuo").get_json()
    # Die Mehrheit der Angemeldeten war in dieser Lobby: gewertet wird trotzdem (ein
    # unerwarteter Playlist-Name darf kein ganzes Spiel verwerfen) -- der Admin prüft.
    assert res["counted"] is True
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='admin_test_user' AND type='mode_mismatch'")["c"] == 1


def test_replay_of_the_majority_lobby_is_routed_by_session(app_module, client):
    players = ["p1", "p2", "p3", "p4"]
    t, ids = _live_tournament(app_module, client, players)
    h = {u: _client_headers(app_module, client, u) for u in players}
    for u in players:
        _report(client, h[u], ids[0], None, session=5, started_min=-38)
    # Client lädt es für "Spiel 4" hoch -- die Session sagt: Spiel 1
    parsed = {"ownPlacement": 1, "totalPlayers": 4, "eliminations": _elims([(4, 1), (3, 1), (2, 1)]),
              "sessionId": _sid(5)}
    assert _apply(app_module, ids[3], "p1", parsed)[0] == "applied"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM round_eliminations WHERE round_id=?", ids[0])["c"] == 3


def test_wrong_epic_id_but_right_display_name_is_corrected_and_counts(app_module, client):
    players = ["p1", "p2"]
    t, ids = _live_tournament(app_module, client, players)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE epic_connections SET verified_at = NULL, epic_account_id = ? WHERE user_id = 'p1'", (_ep(777),))
    conn.commit()
    conn.close()
    h = _client_headers(app_module, client, "p1")
    real = _ep(1234)
    res = _report(client, h, ids[1], 4, session=3, account=real, name="P1")      # Name: Groß-/Kleinschreibung egal
    assert res.status_code == 200, res.get_json()
    assert db_one(app_module, "SELECT epic_account_id FROM epic_connections WHERE user_id='p1'")["epic_account_id"] == real
    assert _placements(app_module, ids[1])["p1"] == 4
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='p1' AND type='epic_corrected'")["c"] == 0


def test_right_epic_id_with_new_display_name_updates_the_name(app_module, client):
    t, ids = _live_tournament(app_module, client, ["p1", "p2"])
    h = _client_headers(app_module, client, "p1")
    res = _report(client, h, ids[1], 2, session=3, account=_ep(1), name="NeuerName")
    assert res.status_code == 200
    assert db_one(app_module, "SELECT display_name FROM epic_connections WHERE user_id='p1'")["display_name"] == "NeuerName"


def test_neither_epic_id_nor_name_match_is_flagged(app_module, client):
    t, ids = _live_tournament(app_module, client, ["p1", "p2"])
    h = _client_headers(app_module, client, "p1")
    res = _report(client, h, ids[1], 2, session=3, account=_ep(4444), name="jemandAnders")
    assert res.status_code == 409 and res.get_json()["code"] == "epic_mismatch"
    assert db_one(app_module, "SELECT epic_mismatch FROM scrim_participants WHERE round_id=? AND user_id='p1'", ids[1])["epic_mismatch"] == 1
    # Name passt, aber die echte ID gehört schon einem anderen Konto -> keine Übernahme
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE epic_connections SET verified_at = NULL WHERE user_id = 'p1'")
    conn.commit()
    conn.close()
    res = _report(client, h, ids[1], 2, session=3, account=_ep(2), name="p1")
    assert res.status_code == 409
    assert db_one(app_module, "SELECT epic_account_id FROM epic_connections WHERE user_id='p1'")["epic_account_id"] == _ep(1)

def test_new_client_download_replaces_the_old_connection(app_module, client):
    """Pro Konto nur eine Client-Verbindung: wer den Client neu herunterlädt (z. B.
    neue Version), ersetzt die alte -- der alte Client ist danach getrennt."""
    make_user(app_module, "one_conn")
    make_user(app_module, "other_acc")
    old = _client_headers(app_module, client, "one_conn")
    other = _client_headers(app_module, client, "other_acc")
    guest = app_module.app.test_client()
    assert guest.get("/api/client/matches", headers=old).status_code == 200
    new = _client_headers(app_module, client, "one_conn")
    assert guest.get("/api/client/matches", headers=old).status_code == 401      # alte Verbindung ist raus
    assert guest.get("/api/client/matches", headers=new).status_code == 200
    assert guest.get("/api/client/matches", headers=other).status_code == 200    # andere Konten unberührt
    login_as(client, "one_conn")
    assert len(client.get("/api/client/tokens").get_json()["tokens"]) == 1


def test_admin_sees_who_got_the_welcome_offer(app_module, client):
    make_user(app_module, "wo_owner", username="Werber")
    make_user(app_module, "wo_nearly", username="FastDa")
    for i, (friend, ref) in enumerate((("wo_f1", "wo_owner"), ("wo_f2", "wo_owner"), ("wo_f3", "wo_nearly"), ("wo_f4", "wo_nearly"))):
        make_user(app_module, friend, username=f"Freund{i + 1}", referred_by=ref)
    link_epic(app_module, "wo_owner", "e" * 32)
    login_as(client, "wo_owner")
    assert client.get("/api/welcome").get_json()["granted"] is True
    login_as(client, "admin_test_user")
    d = client.get("/api/admin/welcome-offers").get_json()
    assert d["granted"] == 1 and d["tokensGranted"] == app_module.WELCOME_BONUS and d["unlocked"] == 1
    assert d["tokensLeft"] == 0
    assert d["waitingForEpic"] == 1                       # FastDa: 2 Freunde, aber kein Epic
    p = d["players"][0]
    assert p["username"] == "Werber" and sorted(p["friends"]) == ["Freund1", "Freund2"]
    assert p["planRounds"] == 0 and p["grantedAt"]
    make_user(app_module, "wo_plain")
    login_as(client, "wo_plain")
    assert client.get("/api/admin/welcome-offers").status_code == 403


# ---------------------------------------------------------------------------
# Reload-Modus: 40er-Lobby, Respawns, eigene Platzierungspunkte
# ---------------------------------------------------------------------------
def _make_reload(app_module, rid):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET reload = 1, mode = 'Solo Reload', max_players = 40 WHERE id = ?", (rid,))
    conn.commit()
    conn.close()


def test_admin_creates_a_reload_round_with_a_40_player_lobby(app_module, client):
    login_as(client, "admin_test_user")
    res = client.post("/api/admin/matches", json={"startsAt": iso(timedelta(days=1)), "teamSize": 1, "gameMode": "reload",
                                                  "minPlayers": 2, "entryFee": 0})
    d = res.get_json()
    assert res.status_code == 200 and d["reload"] is True and d["mode"] == "Solo Reload" and d["maxPlayers"] == 40
    res = client.post("/api/admin/matches", json={"startsAt": iso(timedelta(days=1)), "teamSize": 3, "gameMode": "reload",
                                                  "maxPlayers": 100, "minPlayers": 2})
    assert res.get_json()["maxPlayers"] == 39                      # 13 Trios
    assert client.post("/api/admin/matches", json={"startsAt": iso(timedelta(days=1)), "gameMode": "quatsch"}).status_code == 400
    br = client.post("/api/admin/matches", json={"startsAt": iso(timedelta(days=1)), "minPlayers": 2}).get_json()
    assert br["reload"] is False and br["maxPlayers"] == 100
    t = client.post(f"/api/admin/matches/{d['id']}/make-tournament", json={"games": 3}).get_json()["tournament"]
    assert t["reload"] is True
    pts = {int(k): v for k, v in t["placementPoints"].items()}
    assert pts == app_module.RELOAD_PLACEMENT_POINTS and len(pts) == 40 and pts[1] == 60 and pts[40] == 11
    games = [db_one(app_module, "SELECT reload, mode, max_players FROM scrim_rounds WHERE id = ?", r["id"]) for r in t["rounds"]]
    assert all(g["reload"] == 1 and g["mode"] == "Solo Reload" and g["max_players"] == 40 for g in games)
    matches = client.get("/api/matches").get_json()["matches"]
    assert any(m["id"] == d["id"] and m["reload"] for m in matches)


def test_tournament_can_be_switched_to_reload_before_it_starts(app_module, client):
    data = _create_tournament(client, maxPlayers=100, reservedSlots=5, minPlayers=2)
    login_as(client, "admin_test_user")
    tid = client.post(f"/api/admin/matches/{data['id']}/make-tournament", json={"games": 4}).get_json()["tournament"]["id"]
    res = client.post(f"/api/admin/tournaments/{tid}", json={"gameMode": "reload"})
    assert res.status_code == 200, res.get_json()
    t = res.get_json()["tournament"]
    pts = {int(k): v for k, v in t["placementPoints"].items()}
    assert t["reload"] is True and t["maxPlayers"] == 40 and pts[40] == 11 and 41 not in pts
    assert all(g["mode"] == "Solo Reload" for g in [db_one(app_module, "SELECT mode FROM scrim_rounds WHERE id = ?", x["id"]) for x in t["rounds"]])
    # zurück auf Battle Royale, mit eigenen Punkten
    t = client.post(f"/api/admin/tournaments/{tid}", json={"gameMode": "br", "placementPoints": "10, 5, 1"}).get_json()["tournament"]
    assert t["reload"] is False and t["maxPlayers"] == 100 and {int(k): v for k, v in t["placementPoints"].items()} == {1: 10, 2: 5, 3: 1}
    # zu viele Angemeldete für eine Reload-Lobby
    conn = sqlite3.connect(app_module.DB_PATH)
    for i in range(41):
        conn.execute("INSERT INTO users (id) VALUES (?)", (f"many{i}",))
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, ?, 'accepted', 1)", (data["id"], f"many{i}"))
    conn.commit()
    conn.close()
    res = client.post(f"/api/admin/tournaments/{tid}", json={"gameMode": "reload"})
    assert res.status_code == 400 and "41" in res.get_json()["error"]


def test_reload_winner_who_respawned_earlier_still_wins(app_module, client):
    """w wird früh eliminiert, kommt per Respawn zurück und gewinnt. a wird zweimal
    eliminiert (das zweite Mal endgültig)."""
    rid = _lobby_round(app_module, {"a": 1, "b": 2, "c": 3, "w": 4})
    _make_reload(app_module, rid)
    parsed = {"ownPlacement": 2, "totalPlayers": 4, "lengthMs": 8 * 60 * 1000,
              "eliminations": _elims([(4, 1), (1, 3), (3, 4), (2, 4), (1, 4)])}
    assert _apply(app_module, rid, "a", parsed)[0] == "applied"
    assert db_one(app_module, "SELECT replay_complete FROM scrim_rounds WHERE id=?", rid)["replay_complete"] == 1
    assert _ranks(app_module, rid) == {"w": 1, "a": 2, "b": 3, "c": 4}
    kills = db_one(app_module, "SELECT COUNT(*) AS c FROM round_eliminations WHERE round_id=? AND eliminator_epic_id=?", rid, _ep(4))["c"]
    assert kills == 3                                   # jede Eliminierung zählt, auch die eines Respawnenden


def test_reload_unregistered_winner_is_struck(app_module, client):
    rid = _lobby_round(app_module, {"a": 1, "b": 2})
    _make_reload(app_module, rid)
    parsed = {"ownPlacement": 2, "totalPlayers": 3, "lengthMs": 8 * 60 * 1000,
              "eliminations": _elims([(1, 2), (2, 93), (1, 93)])}          # a respawnt, Fremder 93 gewinnt
    assert _apply(app_module, rid, "a", parsed)[0] == "applied"
    assert _ranks(app_module, rid) == {"a": 1, "b": 2}


def test_reload_without_match_end_uses_only_the_players_own_placements(app_module, client):
    """Ein früh endendes Replay sagt bei Reload nichts über die anderen -- ein frühes
    Ausscheiden kann ein Respawn gewesen sein. Jeder bekommt nur seine eigene Platzierung."""
    rid = _lobby_round(app_module, {"a": 1, "b": 2, "c": 3, "w": 4})
    _make_reload(app_module, rid)
    early = {"ownPlacement": 30, "totalPlayers": 40, "lengthMs": 6 * 60 * 1000,
             "eliminations": _elims([(2, 4), (3, 4), (3, 1)])}            # c "zweimal raus", b einmal
    assert _apply(app_module, rid, "c", early)[0] == "applied"
    assert db_one(app_module, "SELECT replay_complete FROM scrim_rounds WHERE id=?", rid)["replay_complete"] == 0
    assert _ranks(app_module, rid) == {"a": None, "b": None, "c": 30, "w": None}
    # ein Client meldet etwas anderes: das eigene Replay geht vor
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_participants SET placement = 5, auto_reported = 1 WHERE round_id = ? AND user_id = 'c'", (rid,))
    conn.commit()
    conn.close()
    assert _ranks(app_module, rid)["c"] == 30
    now = datetime.now(timezone.utc)
    c = app_module.get_db()
    assert app_module.replay_still_needed(c, rid, now, "b", 1000) is True    # auch kurze Replays bringen etwas
    c.close()


def test_reload_replay_of_an_earlier_eliminated_player_is_still_needed(app_module, client):
    rid = _lobby_round(app_module, {"a": 1, "b": 2, "c": 3, "w": 4})
    _make_reload(app_module, rid)
    second = {"ownPlacement": 2, "totalPlayers": 4, "lengthMs": 8 * 60 * 1000,
              "eliminations": _elims([(4, 1), (3, 4), (2, 4), (1, None)])}   # Sturm, Sieger unklar
    assert _apply(app_module, rid, "a", second)[0] == "applied"
    now = datetime.now(timezone.utc)
    c = app_module.get_db()
    # w ist im Replay schon einmal ausgeschieden -- bei Reload kann er trotzdem der Sieger sein
    assert app_module.replay_still_needed(c, rid, now, "w") is True
    c.close()
    assert _ranks(app_module, rid)["a"] == 2
    first = dict(second, ownPlacement=1, lengthMs=8 * 60 * 1000 + 5000)
    assert _apply(app_module, rid, "w", first)[0] == "applied"
    assert _ranks(app_module, rid) == {"w": 1, "a": 2, "b": 3, "c": 4}


# ---------------------------------------------------------------------------
# Turnier verschieben: alles bleibt im Verhältnis, nie in die Vergangenheit
# ---------------------------------------------------------------------------
def _starts(app_module, ids):
    return [datetime.strptime(db_one(app_module, "SELECT starts_at FROM scrim_rounds WHERE id=?", i)["starts_at"], FMT) for i in ids]


def _tournament_with_players(app_module, client, players=("tv1", "tv2", "tv3")):
    data = _create_tournament(client, maxPlayers=100, reservedSlots=0, minPlayers=2,
                              registrationClosesAt=iso(timedelta(days=2, hours=-1)))
    for i, uid in enumerate(players):
        make_user(app_module, uid)
        link_epic(app_module, uid, _ep(700 + i))
        login_as(client, uid)
        assert client.post(f"/api/matches/{data['id']}/join").status_code == 200
    login_as(client, "admin_test_user")
    t = client.post(f"/api/admin/matches/{data['id']}/make-tournament", json={"games": 4, "intervalMinutes": 35}).get_json()["tournament"]
    return t["id"], [r["id"] for r in t["rounds"]]


def test_moving_a_tournament_keeps_all_games_and_the_deadline_in_step(app_module, client):
    tid, ids = _tournament_with_players(app_module, client)
    # Spiel 2 wurde automatisch verschoben (kein Schlüssel) -- das Raster ist gestört
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = datetime(starts_at, '+30 minutes'), postponed_count = 2 WHERE id IN (?, ?, ?)", tuple(ids[1:]))
    conn.commit()
    conn.close()
    g1 = _starts(app_module, ids)[0]
    closes_before = datetime.strptime(db_one(app_module, "SELECT registration_closes_at FROM scrim_rounds WHERE id=?", ids[0])["registration_closes_at"], FMT)
    new_start = g1 + timedelta(days=41, hours=1)               # z. B. vom 25.11. auf den 05.01., eine Stunde später
    res = client.post(f"/api/admin/tournaments/{tid}", json={
        "startsAt": new_start.strftime(FMT),
        "registrationClosesAt": closes_before.strftime(FMT)})  # Formular schickt den alten Schluss unverändert mit
    assert res.status_code == 200, res.get_json()
    starts = _starts(app_module, ids)
    assert starts == [new_start + timedelta(minutes=35 * n) for n in range(4)]
    closes = [db_one(app_module, "SELECT registration_closes_at FROM scrim_rounds WHERE id=?", i)["registration_closes_at"] for i in ids]
    assert set(closes) == {(closes_before + timedelta(days=41, hours=1)).strftime(FMT)}
    assert all(db_one(app_module, "SELECT postponed_count FROM scrim_rounds WHERE id=?", i)["postponed_count"] == 0 for i in ids)
    # selbst geänderter Anmeldeschluss bleibt so, wie eingetragen
    own = (new_start - timedelta(hours=3)).strftime(FMT)
    client.post(f"/api/admin/tournaments/{tid}", json={"startsAt": (new_start + timedelta(hours=1)).strftime(FMT), "registrationClosesAt": own})
    assert db_one(app_module, "SELECT registration_closes_at FROM scrim_rounds WHERE id=?", ids[0])["registration_closes_at"] == own


def test_a_start_in_the_past_is_refused_and_nothing_is_cancelled(app_module, client):
    """Genau das ist passiert: 05.01. eingetragen, das Jahr blieb 2026 -> Vergangenheit -> alles storniert."""
    tid, ids = _tournament_with_players(app_module, client)
    before = _starts(app_module, ids)
    res = client.post(f"/api/admin/tournaments/{tid}", json={"startsAt": "2026-01-05 16:30:00", "title": "Neu"})
    assert res.status_code == 400 and res.get_json()["code"] == "start_in_past" and "JAHR" in res.get_json()["error"]
    assert _starts(app_module, ids) == before
    assert db_one(app_module, "SELECT title FROM tournaments WHERE id=?", tid)["title"] != "Neu"   # nichts halb gespeichert
    res = client.post(f"/api/admin/matches/{ids[0]}/edit", json={"startsAt": "2026-01-05 16:30:00"})
    assert res.status_code == 400 and res.get_json()["code"] == "start_in_past"
    client.get("/api/matches")
    assert all(db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", i)["status"] == "open" for i in ids)
    # Speichern anderer Einstellungen ohne Startänderung geht weiter
    assert client.post(f"/api/admin/tournaments/{tid}", json={"killPoints": 3}).status_code == 200


def test_editing_game_one_moves_everything_in_step(app_module, client):
    tid, ids = _tournament_with_players(app_module, client)
    g1 = _starts(app_module, ids)[0]
    closes = db_one(app_module, "SELECT registration_closes_at FROM scrim_rounds WHERE id=?", ids[0])["registration_closes_at"]
    res = client.post(f"/api/admin/matches/{ids[0]}/edit", json={"startsAt": (g1 + timedelta(days=3)).strftime(FMT),
                                                                  "registrationClosesAt": closes})
    assert res.status_code == 200, res.get_json()
    assert _starts(app_module, ids) == [g1 + timedelta(days=3, minutes=35 * n) for n in range(4)]
    assert db_one(app_module, "SELECT registration_closes_at FROM scrim_rounds WHERE id=?", ids[3])["registration_closes_at"] == \
        (datetime.strptime(closes, FMT) + timedelta(days=3)).strftime(FMT)


def test_a_cancelled_tournament_can_be_restored_with_its_players(app_module, client):
    tid, ids = _tournament_with_players(app_module, client)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_participants SET via_invite = 1 WHERE user_id = 'tv2'")
    conn.commit()
    conn.close()
    # Turnier versehentlich in die Vergangenheit gelegt -> verschoben und schließlich storniert
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = '2026-01-05 18:30:00' WHERE id IN (?, ?, ?, ?)", tuple(ids))
    conn.commit()
    conn.close()
    _admin_cancel(app_module, ids[0])
    assert all(db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", i)["status"] == "cancelled" for i in ids)
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=?", ids[0])["c"] == 0
    new_start = datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None) + timedelta(days=41)
    assert client.post(f"/api/admin/tournaments/{tid}/restore", json={"startsAt": "2026-01-05 16:30:00"}).status_code == 400
    res = client.post(f"/api/admin/tournaments/{tid}/restore", json={"startsAt": new_start.strftime(FMT)})
    assert res.status_code == 200, res.get_json()
    assert res.get_json()["restored"] == 3
    assert _starts(app_module, ids) == [new_start + timedelta(minutes=35 * n) for n in range(4)]
    for gid in ids:
        row = db_one(app_module, "SELECT status, postponed_count, match_code, cancelled_at FROM scrim_rounds WHERE id=?", gid)
        assert row["status"] == "open" and row["postponed_count"] == 0 and row["cancelled_at"] is None
        assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=?", gid)["c"] == 3
    assert db_one(app_module, "SELECT via_invite FROM scrim_participants WHERE round_id=? AND user_id='tv2'", ids[0])["via_invite"] == 1
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='tv1' AND title LIKE '%findet doch statt%'")["c"] == 1
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM cancelled_entries WHERE round_id IN (?, ?, ?, ?)", *ids)["c"] == 0
    closes = db_one(app_module, "SELECT registration_closes_at FROM scrim_rounds WHERE id=?", ids[0])["registration_closes_at"]
    assert datetime.strptime(closes, FMT) < new_start
    # zweites Mal geht nicht (nicht mehr storniert)
    assert client.post(f"/api/admin/tournaments/{tid}/restore", json={"startsAt": new_start.strftime(FMT)}).status_code == 400
    # und es bleibt offen
    client.get("/api/matches")
    assert db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", ids[0])["status"] == "open"


# ---------------------------------------------------------------------------
# Papierkorb: gelöschte Runden/Turniere lassen sich wiederherstellen
# ---------------------------------------------------------------------------
def test_deleted_tournament_goes_to_the_trash_and_comes_back_with_its_players(app_module, client):
    tid, ids = _tournament_with_players(app_module, client)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_participants SET via_invite = 1 WHERE user_id = 'tv3'")
    conn.commit()
    conn.close()
    token = db_one(app_module, "SELECT invite_token FROM scrim_rounds WHERE id=?", ids[0])["invite_token"]
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/matches/{ids[1]}/delete").status_code == 200
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_rounds WHERE id IN (?, ?, ?, ?)", *ids)["c"] == 0
    trash = client.get("/api/admin/deleted").get_json()["deleted"]
    assert len(trash) == 1 and trash[0]["games"] == 4 and trash[0]["players"] == 3 and trash[0]["tournament"]
    new_start = (datetime.now(timezone.utc) + timedelta(days=41)).replace(microsecond=0, tzinfo=None)
    assert client.post(f"/api/admin/deleted/{trash[0]['id']}/restore", json={"startsAt": "2026-01-05 16:30:00"}).status_code == 400
    res = client.post(f"/api/admin/deleted/{trash[0]['id']}/restore", json={"startsAt": new_start.strftime(FMT)})
    assert res.status_code == 200 and res.get_json()["restored"] == 3, res.get_json()
    t = client.get("/api/admin/tournaments").get_json()["tournaments"][0]
    starts = [datetime.strptime(g["startsAt"], FMT) for g in t["games_detail"]]
    assert starts == [new_start + timedelta(minutes=35 * n) for n in range(4)]
    assert all(g["playerCount"] == 3 and g["status"] == "open" for g in t["games_detail"])
    assert t["title"] == "Nosam Turnier" and t["killPoints"] == 4 and t["prizePool"] == 150
    new_g1 = t["games_detail"][0]["id"]
    assert db_one(app_module, "SELECT invite_token FROM scrim_rounds WHERE id=?", new_g1)["invite_token"] == token   # alter Link geht weiter
    assert db_one(app_module, "SELECT via_invite FROM scrim_participants WHERE round_id=? AND user_id='tv3'", new_g1)["via_invite"] == 1
    assert any("findet doch statt" in x for x in _titles(app_module, "tv1"))
    assert client.post(f"/api/admin/deleted/{trash[0]['id']}/restore", json={"startsAt": new_start.strftime(FMT)}).status_code == 400


def test_the_deleted_nosam_tournament_is_rebuilt_from_the_players_notifications(app_module, client):
    for uid in ("n1", "n2", "n3"):
        make_user(app_module, uid)
    conn = sqlite3.connect(app_module.DB_PATH)
    for uid, link in (("n1", "round:11"), ("n2", "round:11"), ("n2", "round:12"), ("n3", "round:14"), ("n1", "round:99")):
        conn.execute("INSERT INTO notifications (user_id, type, title, link) VALUES (?, 'round_cancelled', 'Nosam Turnier wurde abgesagt', ?)", (uid, link))
    conn.execute("INSERT INTO notifications (user_id, type, title, link) VALUES ('n9', 'match_result', 'x', 'round:11')")
    conn.commit()
    conn.close()
    app_module.recover_deleted_nosam_tournament()
    app_module.recover_deleted_nosam_tournament()          # nur einmal
    login_as(client, "admin_test_user")
    trash = client.get("/api/admin/deleted").get_json()["deleted"]
    assert len(trash) == 1 and trash[0]["title"] == "Nosam Turnier" and trash[0]["players"] == 3 and trash[0]["games"] == 4
    assert trash[0]["startsAt"] == "2026-11-25 16:30:00"
    start = datetime(2027, 1, 5, 16, 30)
    res = client.post(f"/api/admin/deleted/{trash[0]['id']}/restore", json={"startsAt": start.strftime(FMT)})
    assert res.status_code == 200 and res.get_json()["restored"] == 3
    t = client.get("/api/admin/tournaments").get_json()["tournaments"][0]
    assert [g["startsAt"] for g in t["games_detail"]] == ["2027-01-05 16:30:00", "2027-01-05 17:05:00", "2027-01-05 17:40:00", "2027-01-05 18:15:00"]
    assert t["registrationClosesAt"] == "2027-01-05 15:30:00" and t["reservedSlots"] == 25 and t["minPlayers"] == 2
    assert t["inviteLink"].endswith("/einladung/7g-aG9p5qgR2")
    assert {int(k): v for k, v in t["prizes"].items()} == {1: 50, 2: 35, 3: 25, 4: 10, 5: 10, 6: 5, 7: 5, 8: 5, 9: 5}
    # und wird danach nicht noch einmal angelegt
    app_module.recover_deleted_nosam_tournament()
    assert len(client.get("/api/admin/deleted").get_json()["deleted"]) == 1


# ---------------------------------------------------------------------------
# Epic-Konto nur mit dem Namen eintragen -- die ID ordnet der SP-Client zu
# ---------------------------------------------------------------------------

def _client_get_matches(client, token, epic_id, name, version="1.0.7"):
    from urllib.parse import quote
    return client.get("/api/client/matches", headers={
        "Authorization": f"Bearer {token}", "X-ScrimPass-Client-Version": version,
        "X-SP-Epic-Id": epic_id, "X-SP-Epic-Name": quote(name, safe="")})


def test_epic_name_only_link_is_filled_by_the_client(app_module, client):
    make_user(app_module, "n1")
    login_as(client, "n1")
    res = client.post("/api/epic/manual-link", json={"displayName": "Kungfu  RÄFI"})
    assert res.status_code == 200 and res.get_json()["idKnown"] is False
    epic = client.get("/api/connections").get_json()["epic"]
    assert epic["connected"] and epic["idKnown"] is False and epic["epicAccountId"] is None
    # Ohne ID zählt der Eintrag schon als verknüpft (Anmeldung zu Runden möglich).
    conn = sqlite3.connect(app_module.DB_PATH)
    assert app_module.has_epic_linked(conn, "n1")
    conn.close()
    token = _pair_client_token(app_module, client, "n1")
    real = _ep(4242)
    assert _client_get_matches(client, token, real, "kungfu räfi").status_code == 200
    row = db_one(app_module, "SELECT epic_account_id, display_name FROM epic_connections WHERE user_id='n1'")
    assert row["epic_account_id"] == real and row["display_name"] == "kungfu räfi"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='n1' AND type='epic_filled'")["c"] == 0
    epic = client.get("/api/connections").get_json()["epic"]
    assert epic["idKnown"] is True and epic["epicAccountId"] == real
    # Danach ändert sich nichts mehr per Namen-Eintrag -- nur noch per Änderungsanfrage.
    res = client.post("/api/epic/manual-link", json={"displayName": "Anderer"})
    assert res.status_code == 400 and res.get_json()["code"] == "epic_support"


def test_epic_wrong_name_is_reported_and_can_be_adopted(app_module, client):
    make_user(app_module, "n2")
    login_as(client, "n2")
    assert client.post("/api/epic/manual-link", json={"displayName": "Tippfehlr"}).status_code == 200
    token = _pair_client_token(app_module, client, "n2")
    real = _ep(555)
    _client_get_matches(client, token, real, "Tippfehler")
    _client_get_matches(client, token, real, "Tippfehler")
    row = db_one(app_module, "SELECT epic_account_id, seen_epic_id, seen_name FROM epic_connections WHERE user_id='n2'")
    assert row["epic_account_id"].startswith("pending-") and row["seen_epic_id"] == real
    # Genau eine Meldung, auch wenn der Client öfter fragt.
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='n2' AND type='epic_name_mismatch'")["c"] == 1
    epic = client.get("/api/connections").get_json()["epic"]
    assert epic["seenName"] == "Tippfehler"
    assert client.post("/api/epic/adopt-seen").status_code == 200
    row = db_one(app_module, "SELECT epic_account_id, display_name FROM epic_connections WHERE user_id='n2'")
    assert row["epic_account_id"] == real and row["display_name"] == "Tippfehler"
    assert client.post("/api/epic/adopt-seen").status_code == 400


def test_epic_pending_name_can_be_corrected_by_the_player(app_module, client):
    make_user(app_module, "n3")
    login_as(client, "n3")
    assert client.post("/api/epic/manual-link", json={"displayName": "Erster"}).status_code == 200
    assert client.post("/api/epic/manual-link", json={"displayName": "Zweiter"}).status_code == 200
    assert db_one(app_module, "SELECT display_name FROM epic_connections WHERE user_id='n3'")["display_name"] == "Zweiter"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM epic_connections WHERE user_id='n3'")["c"] == 1


def test_epic_copied_name_loses_to_the_real_owner(app_module, client):
    for uid in ("sq1", "own1", "late1"):
        make_user(app_module, uid)
    login_as(client, "sq1")
    assert client.post("/api/epic/manual-link", json={"displayName": "StarPlayer"}).status_code == 200
    # Der echte Besitzer kann denselben Namen trotzdem eintragen ...
    login_as(client, "own1")
    assert client.post("/api/epic/manual-link", json={"displayName": "starplayer"}).status_code == 200
    # ... und sein SP-Client weist das Konto nach: der kopierte Eintrag fällt weg.
    _client_get_matches(client, _pair_client_token(app_module, client, "own1"), _ep(9001), "StarPlayer")
    assert db_one(app_module, "SELECT epic_account_id FROM epic_connections WHERE user_id='own1'")["epic_account_id"] == _ep(9001)
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM epic_connections WHERE user_id='sq1'")["c"] == 0
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='sq1' AND type='epic_removed'")["c"] == 1
    # Jetzt ist der Name vergeben.
    login_as(client, "late1")
    res = client.post("/api/epic/manual-link", json={"displayName": "STARPLAYER"})
    assert res.status_code == 409 and res.get_json()["code"] == "epic_name_taken"
    # Und der Kopierer kann das Konto auch per Client nicht übernehmen, wenn er es nicht hat.
    login_as(client, "sq1")
    assert client.post("/api/epic/manual-link", json={"displayName": "Mein Name"}).status_code == 200
    _client_get_matches(client, _pair_client_token(app_module, client, "sq1"), _ep(9001), "StarPlayer")
    assert db_one(app_module, "SELECT epic_account_id FROM epic_connections WHERE user_id='sq1'")["epic_account_id"].startswith("pending-")


def test_epic_name_only_player_counts_in_the_tournament_once_the_client_reports(app_module, client):
    t, ids = _live_tournament(app_module, client, ["p1", "p2"])
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE epic_connections SET verified_at = NULL, epic_account_id = 'pending-abc', display_name = 'Proof' "
                 "WHERE user_id = 'p1'")
    conn.commit()
    conn.close()
    h = _client_headers(app_module, client, "p1")
    real = _ep(31337)
    res = _report(client, h, ids[1], 4, session=3, account=real, name="proof")
    assert res.status_code == 200, res.get_json()
    assert db_one(app_module, "SELECT epic_account_id FROM epic_connections WHERE user_id='p1'")["epic_account_id"] == real
    assert _placements(app_module, ids[1])["p1"] == 4


def test_admin_enters_the_epic_id_when_confirming_a_name_only_video(app_module, client):
    make_user(app_module, "nv1")
    login_as(client, "nv1")
    assert client.post("/api/epic/manual-link", json={"displayName": "VideoGuy"}).status_code == 200
    res = client.post("/api/epic/verification", data={"link": "https://example.com/v"}, content_type="multipart/form-data")
    assert res.status_code == 200 and res.get_json()["status"] == "pending"
    login_as(client, "admin_test_user")
    ver = next(v for v in client.get("/api/admin/epic-verifications").get_json()["verifications"] if v["userId"] == "nv1")
    assert ver["epicAccountId"] is None
    res = client.post(f"/api/admin/epic-verifications/{ver['id']}", json={"decision": "approve"})
    assert res.status_code == 400 and res.get_json()["code"] == "epic_id_required"
    real = _ep(777777)
    res = client.post(f"/api/admin/epic-verifications/{ver['id']}", json={"decision": "approve", "epicAccountId": real})
    assert res.status_code == 200, res.get_json()
    row = db_one(app_module, "SELECT epic_account_id, verified_at FROM epic_connections WHERE user_id='nv1'")
    assert row["epic_account_id"] == real and row["verified_at"]


# ---------------------------------------------------------------------------
# Lobby-Liste aus Replays: Spieler, die nur ihren Namen eingetragen haben
# ---------------------------------------------------------------------------

def _lobby_setup(app_module, players):
    """Offene, laufende Solo-Runde; players = {user_id: eingetragener Name oder ("id", epic)}."""
    rid = make_round(app_module, starts_at=iso(timedelta(minutes=-20)), entry_fee=0, min_players=1)
    for uid in players:
        make_user(app_module, uid)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET match_code = 'LOBBY', match_code_set_at = ? WHERE id = ?",
                 (iso(timedelta(hours=-1)), rid))
    for uid, entry in players.items():
        if isinstance(entry, tuple):
            epic, name = entry
        else:
            epic, name = "pending-" + uid, entry
        conn.execute("INSERT INTO epic_connections (user_id, epic_account_id, display_name, source) VALUES (?, ?, ?, 'manual')",
                     (uid, epic, name))
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, ?, 'accepted', 1)",
                     (rid, uid))
    conn.commit(); conn.close()
    return rid


def _roster(app_module, rid, players):
    conn = app_module.get_db()
    row = conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone()
    app_module.record_lobby_players(conn, row, [{"id": i, "name": n} for i, n in players], "replay")
    conn.commit(); conn.close()


def _epic_of(app_module, uid):
    return db_one(app_module, "SELECT epic_account_id FROM epic_connections WHERE user_id = ?", uid)["epic_account_id"]


def test_epic_name_distance(app_module):
    d = app_module.epic_name_distance
    assert d("KungFu Rafi", "kungfu rafi") == 0
    assert d("KungFuRafi", "KungFuRaffi") == 1          # ein Buchstabe zu viel
    assert d("KungFuRafi", "KungFuRf") == 2              # zwei zu wenig
    assert d("KungFuRafi", "KungFuRaif") == 1            # zwei Buchstaben vertauscht
    assert d("Sn0wman", "Snowman") == 1                  # 0/o zählt nicht als Fehler -> trotzdem ähnlich
    assert d("Max", "Mux") == 1 and d("Max", "Mix1") is None   # kurze Namen: nur ein Fehler
    assert d("KungFuRafi", "TotallyOther") is None


def test_lobby_list_assigns_an_exactly_entered_name(app_module, client):
    rid = _lobby_setup(app_module, {"ln1": "Exact Name", "ln2": ("e" * 32, "Known")})
    _roster(app_module, rid, [(_ep(11), "exact name"), ("e" * 32, "Known Renamed"), (_ep(12), "Stranger")])
    assert _epic_of(app_module, "ln1") == _ep(11)
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='ln1' AND type='epic_filled'")["c"] == 0
    # Bekannte ID mit neuem Namen: Name wird nachgezogen.
    assert db_one(app_module, "SELECT display_name FROM epic_connections WHERE user_id='ln2'")["display_name"] == "Known Renamed"
    # Eliminierungen mit seiner ID zählen jetzt für ihn.
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.executemany("INSERT INTO round_eliminations (round_id, eliminated_epic_id, eliminator_epic_id, time_ms) VALUES (?, ?, ?, ?)",
                     [(rid, _ep(12), _ep(11), 1000), (rid, "e" * 32, _ep(11), 2000)])
    conn.execute("UPDATE scrim_rounds SET replay_total_players = 3, replay_complete = 1 WHERE id = ?", (rid,))
    conn.commit(); conn.close()
    conn = app_module.get_db()
    parts, resolve = app_module.resolve_round_placements(conn, conn.execute("SELECT * FROM scrim_rounds WHERE id=?", (rid,)).fetchone())
    places = {p["user_id"]: resolve(p)[0] for p in parts}
    conn.close()
    assert places["ln1"] == 1 and places["ln2"] == 2


def test_lobby_similar_name_is_suggested_and_confirmed(app_module, client):
    rid = _lobby_setup(app_module, {"ls1": "KungFuRafi"})
    _roster(app_module, rid, [(_ep(21), "KungFuRaffi"), (_ep(22), "SomeoneElse")])
    assert _epic_of(app_module, "ls1").startswith("pending-")          # nicht automatisch
    sugg = db_one(app_module, "SELECT * FROM epic_name_suggestions WHERE user_id='ls1'")
    assert sugg["name"] == "KungFuRaffi" and sugg["status"] == "open"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='ls1' AND type='epic_name_suggestion'")["c"] == 1
    # Runde zeigt die Frage an.
    login_as(client, "ls1")
    my = client.get(f"/api/matches/{rid}").get_json()["match"]["myResult"]
    assert my["issue"] == "name_suggestion" and my["suggestions"][0]["name"] == "KungFuRaffi"
    assert client.get("/api/connections").get_json()["epic"]["nameSuggestions"][0]["id"] == sugg["id"]
    # Erneuter Abgleich: keine doppelte Frage.
    _roster(app_module, rid, [(_ep(21), "KungFuRaffi")])
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM epic_name_suggestions WHERE user_id='ls1'")["c"] == 1
    assert client.post(f"/api/epic/name-suggestions/{sugg['id']}", json={"accept": True}).status_code == 200
    assert _epic_of(app_module, "ls1") == _ep(21)
    assert db_one(app_module, "SELECT status FROM epic_name_suggestions WHERE id=?", sugg["id"])["status"] == "accepted"


def test_lobby_rejected_suggestion_is_not_asked_again(app_module, client):
    rid = _lobby_setup(app_module, {"lr1": "Shadow"})
    _roster(app_module, rid, [(_ep(31), "Shadw")])
    sid = db_one(app_module, "SELECT id FROM epic_name_suggestions WHERE user_id='lr1'")["id"]
    login_as(client, "lr1")
    assert client.post(f"/api/epic/name-suggestions/{sid}", json={"accept": False}).status_code == 200
    _roster(app_module, rid, [(_ep(31), "Shadw")])
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM epic_name_suggestions WHERE user_id='lr1' AND status='open'")["c"] == 0


def test_lobby_exact_entry_beats_a_similar_one(app_module, client):
    # "Rafi" hat ein anderer genau so eingetragen -> nur er bekommt ihn, kein Vorschlag an "Raffi".
    rid = _lobby_setup(app_module, {"lx1": "Raffi", "lx2": "Rafi"})
    _roster(app_module, rid, [(_ep(41), "Rafi")])
    assert _epic_of(app_module, "lx2") == _ep(41)
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM epic_name_suggestions WHERE user_id='lx1'")["c"] == 0
    # Ohne Treffer in einer vollständigen Liste: "nicht zuordenbar".
    assert db_one(app_module, "SELECT epic_unmatched FROM scrim_participants WHERE round_id=? AND user_id='lx1'", rid)["epic_unmatched"] == 1


def test_lobby_two_players_with_the_same_entered_name_get_nothing_automatically(app_module, client):
    rid = _lobby_setup(app_module, {"la1": "Twin", "la2": "twin"})
    _roster(app_module, rid, [(_ep(51), "Twin")])
    assert _epic_of(app_module, "la1").startswith("pending-") and _epic_of(app_module, "la2").startswith("pending-")
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='admin_test_user' AND type='epic_name_duplicate'")["c"] == 1
    _roster(app_module, rid, [(_ep(51), "Twin")])
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='admin_test_user' AND type='epic_name_duplicate'")["c"] == 1


def test_lobby_unmatched_name_is_reported_and_fixed_by_correcting_the_name(app_module, client):
    rid = _lobby_setup(app_module, {"lu1": "OldName"})
    _roster(app_module, rid, [(_ep(61), "BrandNewName"), (_ep(62), "Other")])
    assert db_one(app_module, "SELECT epic_unmatched FROM scrim_participants WHERE round_id=? AND user_id='lu1'", rid)["epic_unmatched"] == 1
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='lu1' AND type='epic_unmatched'")["c"] == 1
    _roster(app_module, rid, [(_ep(62), "Other")])                      # weiteres Replay: keine zweite Meldung
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='lu1' AND type='epic_unmatched'")["c"] == 1
    login_as(client, "lu1")
    my = client.get(f"/api/matches/{rid}").get_json()["match"]["myResult"]
    assert my["issue"] == "name_unmatched" and my["enteredName"] == "OldName"
    # Spieler korrigiert seinen Namen -> sofort zugeordnet.
    assert client.post("/api/epic/manual-link", json={"displayName": "BrandNewName"}).status_code == 200
    assert _epic_of(app_module, "lu1") == _ep(61)
    assert db_one(app_module, "SELECT epic_unmatched FROM scrim_participants WHERE round_id=? AND user_id='lu1'", rid)["epic_unmatched"] == 0


def test_lobby_wrongly_typed_id_is_corrected_by_the_name(app_module, client):
    rid = _lobby_setup(app_module, {"lw1": (_ep(71), "Typo Id")})
    _roster(app_module, rid, [(_ep(72), "Typo Id")])
    assert _epic_of(app_module, "lw1") == _ep(72)


def test_suggestion_already_linked_elsewhere_cannot_be_taken(app_module, client):
    rid = _lobby_setup(app_module, {"lt1": "Blaze"})
    _roster(app_module, rid, [(_ep(81), "Blaz")])
    sid = db_one(app_module, "SELECT id FROM epic_name_suggestions WHERE user_id='lt1'")["id"]
    make_user(app_module, "lt_owner")
    link_epic(app_module, "lt_owner", _ep(81))
    login_as(client, "lt1")
    assert client.post(f"/api/epic/name-suggestions/{sid}", json={"accept": True}).status_code == 409
    assert _epic_of(app_module, "lt1").startswith("pending-")


def test_open_name_suggestion_delays_the_automatic_completion(app_module, client):
    rid = _lobby_setup(app_module, {"lg1": "Nova"})
    _roster(app_module, rid, [(_ep(91), "Novaa")])
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET finished_at = ? WHERE id = ?", (iso(-timedelta(minutes=20)), rid))
    conn.commit(); conn.close()
    conn = app_module.get_db()
    _stale, due = app_module._finish_work(conn, datetime.now(timezone.utc))
    assert rid not in [r["id"] for r in due]                            # 20 Min.: wartet noch
    _stale, due = app_module._finish_work(conn, datetime.now(timezone.utc) + timedelta(minutes=45))
    assert rid in [r["id"] for r in due]                                # spätestens nach 60 Min.
    conn.close()


def test_roster_is_read_only_while_needed(app_module, client):
    rid = _lobby_setup(app_module, {"lq1": ("a" * 32, "Sure")})
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE epic_connections SET verified_at = ? WHERE user_id='lq1'", (iso(timedelta(0)),))
    conn.commit(); conn.close()
    conn = app_module.get_db()
    assert not app_module.lobby_roster_wanted(conn, rid)                # alle bestätigt
    conn.close()
    rid2 = _lobby_setup(app_module, {"lq2": "OnlyName"})
    conn = app_module.get_db()
    assert app_module.lobby_roster_wanted(conn, rid2)
    conn.close()
    _roster(app_module, rid2, [(_ep(99), "Somebody")])
    conn = app_module.get_db()
    assert not app_module.lobby_roster_wanted(conn, rid2)              # Liste liegt vor
    conn.close()


# ---------------------------------------------------------------------------
# Qualifier (Top X je Spiel -> Finale) und Finale (nur Qualifizierte)
# ---------------------------------------------------------------------------

def _make_format_tournament(app_module, client, fmt, games, team_size=2, **extra):
    data = _create_tournament(client, teamSize=team_size, maxPlayers=100, reservedSlots=0,
                              title=f"Let's Max {fmt}", startsAt=iso(timedelta(days=1 if fmt != "final" else 3)))
    body = {"games": games, "intervalMinutes": 35, "killPoints": 0, "format": fmt}
    body.update(extra)
    res = client.post(f"/api/admin/matches/{data['id']}/make-tournament", json=body)
    assert res.status_code == 200, res.get_json()
    return res.get_json()["tournament"]


def _duos(app_module, qualifier, names):
    """Legt Duos an und meldet sie für Spiel 1 des Qualifiers an. -> {name: (team_id, [users])}"""
    g1 = qualifier["rounds"][0]["id"]
    out = {}
    for name in names:
        users = [f"q_{name}_1", f"q_{name}_2"]
        for u in users:
            make_user(app_module, u)
        conn = sqlite3.connect(app_module.DB_PATH)
        team_id = conn.execute("INSERT INTO teams (name, owner_id, size) VALUES (?, ?, 2)", (name, users[0])).lastrowid
        for u in users:
            conn.execute("INSERT INTO team_members (team_id, user_id) VALUES (?, ?)", (team_id, u))
            conn.execute("INSERT INTO scrim_participants (round_id, user_id, entry_paid, team_id, status) "
                         "VALUES (?, ?, 1, ?, 'accepted')", (g1, u, team_id))
        conn.commit(); conn.close()
        out[name] = (team_id, users)
    conn = app_module.get_db()
    app_module.sync_tournament_entries(conn, qualifier["id"])
    conn.commit(); conn.close()
    return out


def _finish_game(app_module, tid, round_id, places, teams):
    """places = {teamname: platz}; schließt das Spiel ab und wertet den Qualifier aus."""
    conn = sqlite3.connect(app_module.DB_PATH)
    for name, place in places.items():
        team_id, users = teams[name]
        for u in users:
            if not conn.execute("SELECT 1 FROM scrim_participants WHERE round_id=? AND user_id=?", (round_id, u)).fetchone():
                conn.execute("INSERT INTO scrim_participants (round_id, user_id, entry_paid, team_id, status) "
                             "VALUES (?, ?, 1, ?, 'accepted')", (round_id, u, team_id))
            conn.execute("UPDATE scrim_participants SET placement = ? WHERE round_id = ? AND user_id = ?", (place, round_id, u))
    conn.execute("UPDATE scrim_rounds SET status = 'completed', completed_at = ? WHERE id = ?", (iso(timedelta(0)), round_id))
    conn.commit(); conn.close()
    conn = app_module.get_db()
    app_module.settle_tournament_if_done(conn, tid)
    conn.commit(); conn.close()


def _final_entrants(app_module, final):
    conn = sqlite3.connect(app_module.DB_PATH)
    rows = conn.execute("SELECT user_id FROM scrim_participants WHERE round_id = ?", (final["rounds"][0]["id"],)).fetchall()
    conn.close()
    return {r[0] for r in rows}


def test_qualifier_top2_per_game_go_to_the_final(app_module, client):
    final = _make_format_tournament(app_module, client, "final", 2)
    q = _make_format_tournament(app_module, client, "qualifier", 4, finalId=final["id"], qualifyPerGame=2)
    assert q["format"] == "qualifier" and q["finalId"] == final["id"] and q["prizePool"] == 0
    teams = _duos(app_module, q, ["A", "B", "C", "D", "E"])
    rounds = [r["id"] for r in q["rounds"]]
    _finish_game(app_module, q["id"], rounds[0], {"A": 1, "B": 2, "C": 3, "D": 4, "E": 5}, teams)
    entrants = _final_entrants(app_module, final)
    assert entrants == set(teams["A"][1]) | set(teams["B"][1])
    # In beiden Finalspielen, als Team, ohne Gebühr.
    row = db_one(app_module, "SELECT team_id, status, entry_source FROM scrim_participants WHERE round_id=? AND user_id='q_A_1'",
                 final["rounds"][1]["id"])
    assert row["team_id"] == teams["A"][0] and row["status"] == "accepted" and row["entry_source"] == "qualified"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='q_A_2' AND type='qualified'")["c"] == 1
    # A und B spielen die übrigen Qualifier-Spiele nicht mehr.
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=? AND user_id LIKE 'q_A_%'", rounds[1])["c"] == 0
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=? AND user_id LIKE 'q_C_%'", rounds[1])["c"] == 2
    # Spiel 2: A taucht trotzdem auf Platz 1 auf -> zählt nicht, C und D rücken nach.
    _finish_game(app_module, q["id"], rounds[1], {"A": 1, "C": 2, "D": 3, "E": 4}, teams)
    assert _final_entrants(app_module, final) == {u for n in "ABCD" for u in teams[n][1]}
    # Spielerseite: Liste der Qualifizierten mit Spiel und Platz.
    data = client.get(f"/api/tournaments/{q['id']}").get_json()["tournament"]
    assert [(x["gameNo"], x["name"], x["place"]) for x in data["qualified"]] == [(1, "A", 1), (1, "B", 2), (2, "C", 2), (2, "D", 3)]
    fdata = client.get(f"/api/tournaments/{final['id']}").get_json()["tournament"]
    assert fdata["format"] == "final" and len(fdata["qualified"]) == 4 and fdata["qualifiers"][0]["id"] == q["id"]
    # Die Qualifier-Wertung zahlt kein Gesamtpreisgeld aus.
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM tournament_awards WHERE tournament_id = ?", q["id"])["c"] == 0


def test_qualifier_correction_moves_the_final_spot(app_module, client):
    final = _make_format_tournament(app_module, client, "final", 1)
    q = _make_format_tournament(app_module, client, "qualifier", 2, finalId=final["id"])
    teams = _duos(app_module, q, ["A", "B", "C"])
    rounds = [r["id"] for r in q["rounds"]]
    _finish_game(app_module, q["id"], rounds[0], {"A": 1, "B": 2, "C": 3}, teams)
    # Admin korrigiert: C war eigentlich Zweiter, B Dritter.
    _finish_game(app_module, q["id"], rounds[0], {"A": 1, "C": 2, "B": 3}, teams)
    assert _final_entrants(app_module, final) == set(teams["A"][1]) | set(teams["C"][1])
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='q_B_1' AND type='qualified_revoked'")["c"] == 1


def test_final_only_takes_qualified_teams_and_links_later(app_module, client):
    q = _make_format_tournament(app_module, client, "qualifier", 1)
    teams = _duos(app_module, q, ["A", "B", "C"])
    _finish_game(app_module, q["id"], q["rounds"][0]["id"], {"B": 1, "A": 2, "C": 3}, teams)
    # Noch kein Finale verknüpft: Qualifikation wird gemerkt ...
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM tournament_qualifications WHERE qualifier_id=?", q["id"])["c"] == 2
    final = _make_format_tournament(app_module, client, "final", 1)
    # ... und beim Verknüpfen sofort eingetragen.
    res = client.post(f"/api/admin/tournaments/{q['id']}", json={"finalId": final["id"]})
    assert res.status_code == 200, res.get_json()
    assert _final_entrants(app_module, final) == set(teams["A"][1]) | set(teams["B"][1])
    # Freie Anmeldung zum Finale geht nicht.
    res = _join(app_module, client, "random_guy", final["rounds"][0]["id"])
    assert res.status_code == 400 and res.get_json()["code"] == "final_qualified_only"


def test_qualifier_link_checks(app_module, client):
    solo_final = _make_format_tournament(app_module, client, "final", 1, team_size=1)
    points = _make_format_tournament(app_module, client, "points", 2)
    q = _make_format_tournament(app_module, client, "qualifier", 2)
    assert client.post(f"/api/admin/tournaments/{q['id']}", json={"finalId": points["id"]}).status_code == 400
    assert client.post(f"/api/admin/tournaments/{q['id']}", json={"finalId": solo_final["id"]}).status_code == 400
    # Ein Finale braucht eine Runde ohne normale Anmeldungen.
    data = _create_tournament(client, teamSize=1, maxPlayers=100, reservedSlots=0)
    _join(app_module, client, "early_bird", data["id"])
    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{data['id']}/make-tournament", json={"games": 1, "format": "final"})
    assert res.status_code == 400


def test_two_qualifiers_feed_one_final_without_double_spots(app_module, client):
    final = _make_format_tournament(app_module, client, "final", 1)
    q1 = _make_format_tournament(app_module, client, "qualifier", 1, finalId=final["id"])
    q2 = _make_format_tournament(app_module, client, "qualifier", 1, finalId=final["id"])
    teams = _duos(app_module, q1, ["A", "B", "C"])
    _finish_game(app_module, q1["id"], q1["rounds"][0]["id"], {"A": 1, "B": 2, "C": 3}, teams)
    # Am zweiten Qualifier-Tag gewinnt A wieder -> schon qualifiziert, C rückt nach.
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, entry_paid, team_id, status) "
                 "SELECT ?, user_id, 1, team_id, 'accepted' FROM scrim_participants WHERE round_id = ?",
                 (q2["rounds"][0]["id"], q1["rounds"][0]["id"]))
    conn.execute("UPDATE scrim_participants SET placement = NULL WHERE round_id = ?", (q2["rounds"][0]["id"],))
    conn.commit(); conn.close()
    _finish_game(app_module, q2["id"], q2["rounds"][0]["id"], {"A": 1, "C": 2}, teams)
    names = [x["name"] for x in client.get(f"/api/tournaments/{final['id']}").get_json()["tournament"]["qualified"]]
    assert sorted(names) == ["A", "B", "C"]


def test_later_tournament_games_are_not_held_for_too_few_players(app_module, client):
    final = _make_format_tournament(app_module, client, "final", 1)
    q = _make_format_tournament(app_module, client, "qualifier", 3, finalId=final["id"])
    # Finale: ohne Gebühr, findet mit jeder Zahl Qualifizierter statt.
    row = db_one(app_module, "SELECT entry_fee, min_players FROM scrim_rounds WHERE id = ?", final["rounds"][0]["id"])
    assert row["entry_fee"] == 0 and row["min_players"] == 1
    teams = _duos(app_module, q, ["A", "B", "C"])
    rounds = [r["id"] for r in q["rounds"]]
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET min_players = 6, match_code = 'K', match_code_set_at = ? WHERE tournament_id = ?",
                 (iso(timedelta(hours=-1)), q["id"]))
    conn.commit(); conn.close()
    _finish_game(app_module, q["id"], rounds[0], {"A": 1, "B": 2, "C": 3}, teams)
    # Spiel 2 hat jetzt nur noch Team C (2 Spieler < 6) -- es beginnt trotzdem.
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?", (iso(timedelta(minutes=-1)), rounds[1]))
    conn.commit(); conn.close()
    conn = app_module.get_db()
    action = app_module._next_expired_round_action(conn, datetime.now(timezone.utc))
    conn.close()
    assert action is None or action[1]["id"] != rounds[1] or action[0] not in ("hold_few",)


def test_qualifier_card_shows_the_final(app_module, client):
    final = _make_format_tournament(app_module, client, "final", 1)
    q = _make_format_tournament(app_module, client, "qualifier", 2, finalId=final["id"])
    m = client.get(f"/api/matches/{q['rounds'][0]['id']}").get_json()["match"]
    assert m["tournament"]["format"] == "qualifier" and m["tournament"]["finalId"] == final["id"]
    assert m["tournament"]["finalPrizePool"] == final["prizePool"]


def test_lobby_list_must_match_the_replay_eliminations(app_module):
    ok = app_module.lobby_list_matches_eliminations
    elims = [{"eliminated": _ep(1), "eliminator": _ep(2)}, {"eliminated": "bot-1", "eliminator": _ep(2)}]
    assert ok([{"id": _ep(1), "name": "a"}, {"id": _ep(2), "name": "b"}, {"id": _ep(3), "name": "c"}], elims, 1)
    # Anderes ID-Format/falsch gelesen: wird nicht übernommen.
    assert not ok([{"id": _ep(7), "name": "a"}, {"id": _ep(8), "name": "b"}], elims, 1)
    assert not ok([{"id": _ep(1), "name": "a"}], [], 1)


def test_replay_player_list_pauses_after_repeated_failures(app_module, monkeypatch):
    rid = _lobby_setup(app_module, {"pp1": "OnlyName"})
    calls = []

    def fake_run(*a, **kw):
        calls.append(1)
        return types.SimpleNamespace(returncode=1, stdout="", stderr="Not a valid replay")
    monkeypatch.setattr(app_module.subprocess, "run", fake_run)
    for _ in range(5):
        assert app_module.read_replay_lobby_players(rid, "/dev/null") is None
    assert len(calls) == app_module.REPLAY_PLAYERS_MAX_FAILS       # danach pausiert


def test_qualifier_waits_when_a_top_place_is_unknown(app_module, client):
    final = _make_format_tournament(app_module, client, "final", 1)
    q = _make_format_tournament(app_module, client, "qualifier", 1, finalId=final["id"])
    teams = _duos(app_module, q, ["A", "B", "C"])
    # Platz 1 fehlt (Sieger-Replay kam nicht an): B (2.) ist sicher unter den Top 2,
    # C (3.) rückt NICHT ersatzweise nach.
    _finish_game(app_module, q["id"], q["rounds"][0]["id"], {"B": 2, "C": 3}, teams)
    assert _final_entrants(app_module, final) == set(teams["B"][1])
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='admin_test_user' AND type='qualifier_gap'")["c"] == 1
    # Admin trägt A als Sieger nach -> A und B sind drin.
    _finish_game(app_module, q["id"], q["rounds"][0]["id"], {"A": 1, "B": 2, "C": 3}, teams)
    assert _final_entrants(app_module, final) == set(teams["A"][1]) | set(teams["B"][1])


# ---------------------------------------------------------------------------
# Duo: Anmeldung, Bestätigung, Zurückziehen, Platzierung
# ---------------------------------------------------------------------------

def _duo_registered(app_module, client, owner, mate, rid, pay=False):
    make_user(app_module, owner, credits=10)
    make_user(app_module, mate, credits=10)
    link_epic(app_module, owner, owner.encode().hex().ljust(32, "0")[:32])
    link_epic(app_module, mate, mate.encode().hex().ljust(32, "0")[:32])
    team_id = _make_duo(app_module, owner, mate, "Duo-" + owner)
    login_as(client, owner)
    res = client.post(f"/api/matches/{rid}/join", json={"teamId": team_id, "payForTeammates": pay})
    assert res.status_code == 200, res.get_json()
    return team_id


def test_duo_owner_sees_waiting_until_teammate_confirms(app_module, client):
    rid = make_round(app_module, team_size=2, entry_fee=2)
    _duo_registered(app_module, client, "dw_owner", "dw_mate", rid)
    m = client.get(f"/api/matches/{rid}").get_json()["match"]
    assert m["myStatus"] == "accepted" and m["myTeam"]["complete"] is False and len(m["myTeam"]["pending"]) == 1
    assert m["myTeam"]["isOwner"] is True
    card = next(x for x in client.get("/api/matches").get_json()["matches"] if x["id"] == rid)
    assert card["myTeamPending"] is True
    # Der Teammate sieht seine offene Anfrage auf der Rundenseite und bestätigt dort.
    login_as(client, "dw_mate")
    m = client.get(f"/api/matches/{rid}").get_json()["match"]
    assert m["myStatus"] == "pending" and m["myTeam"]["firstRoundId"] == rid
    assert db_one(app_module, "SELECT link FROM notifications WHERE user_id='dw_mate' AND type='match_request'")["link"] == f"round:{rid}"
    assert client.post(f"/api/matches/requests/{rid}/accept").status_code == 200
    login_as(client, "dw_owner")
    m = client.get(f"/api/matches/{rid}").get_json()["match"]
    assert m["myTeam"]["complete"] is True and m["myTeam"]["pending"] == []
    card = next(x for x in client.get("/api/matches").get_json()["matches"] if x["id"] == rid)
    assert card["myTeamPending"] is False


def test_duo_decline_withdraws_the_whole_team_and_refunds(app_module, client):
    rid = make_round(app_module, team_size=2, entry_fee=2)
    _duo_registered(app_module, client, "dd_owner", "dd_mate", rid)
    assert db_one(app_module, "SELECT credits FROM users WHERE id='dd_owner'")["credits"] == 8
    login_as(client, "dd_mate")
    assert client.post(f"/api/matches/requests/{rid}/decline").status_code == 200
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=?", rid)["c"] == 0
    assert db_one(app_module, "SELECT credits FROM users WHERE id='dd_owner'")["credits"] == 10
    n = db_one(app_module, "SELECT title, body FROM notifications WHERE user_id='dd_owner' AND type='team_withdrawn'")
    assert "abgelehnt" in n["body"] and "erstattet" in n["body"]
    # Das Team kann sofort neu angemeldet werden.
    login_as(client, "dd_owner")
    team_id = db_one(app_module, "SELECT id FROM teams WHERE owner_id='dd_owner'")["id"]
    assert client.post(f"/api/matches/{rid}/join", json={"teamId": team_id}).status_code == 200


def test_duo_owner_can_withdraw_before_start_but_not_after(app_module, client):
    rid = make_round(app_module, team_size=2, entry_fee=2)
    _duo_registered(app_module, client, "dx_owner", "dx_mate", rid, pay=True)
    assert db_one(app_module, "SELECT credits FROM users WHERE id='dx_owner'")["credits"] == 6
    login_as(client, "dx_mate")
    assert client.post(f"/api/matches/{rid}/team-withdraw").status_code == 403       # nur der Owner
    login_as(client, "dx_owner")
    res = client.post(f"/api/matches/{rid}/team-withdraw")
    assert res.status_code == 200 and res.get_json()["refunded"] is True
    assert db_one(app_module, "SELECT credits FROM users WHERE id='dx_owner'")["credits"] == 10
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='dx_mate' AND type='team_withdrawn'")["c"] == 1
    # Nach dem Start geht es nicht mehr.
    rid2 = make_round(app_module, team_size=2, entry_fee=0, starts_at=iso(timedelta(minutes=30)))
    team_id = db_one(app_module, "SELECT id FROM teams WHERE owner_id='dx_owner'")["id"]
    assert client.post(f"/api/matches/{rid2}/join", json={"teamId": team_id}).status_code == 200
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?", (iso(-timedelta(minutes=1)), rid2))
    conn.commit(); conn.close()
    assert client.post(f"/api/matches/{rid2}/team-withdraw").status_code == 400


def test_duo_tournament_registration_and_withdraw_cover_all_games(app_module, client):
    data = _create_tournament(client, teamSize=2, maxPlayers=100, reservedSlots=0)
    t = client.post(f"/api/admin/matches/{data['id']}/make-tournament", json={"games": 3}).get_json()["tournament"]
    g = [r["id"] for r in t["rounds"]]
    _duo_registered(app_module, client, "dt_owner", "dt_mate", g[0])
    login_as(client, "dt_mate")
    # Anfrage auch von der Seite von Spiel 2 aus: gilt für Spiel 1 (und damit alle Spiele).
    m = client.get(f"/api/matches/{g[1]}").get_json()["match"]
    assert m["myTeam"]["firstRoundId"] == g[0] and m["myTeam"]["complete"] is True
    # Gratis-Turnier: der Teammate ist ohne Bestätigung dabei -- in allen Spielen
    assert db_one(app_module, "SELECT status FROM scrim_participants WHERE round_id=? AND user_id='dt_mate'", g[2])["status"] == "accepted"
    # ... und darf die Anmeldung selbst zurückziehen
    assert client.post(f"/api/matches/{g[2]}/team-withdraw").status_code == 200
    for rid in g:
        assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=?", rid)["c"] == 0


def test_pending_teammate_and_owner_get_reminders(app_module, client):
    rid = make_round(app_module, team_size=2, entry_fee=2, starts_at=iso(timedelta(minutes=29)))
    _duo_registered(app_module, client, "dr2_owner", "dr2_mate", rid)
    app_module._last_reminder_check = None
    conn = app_module.get_db()
    app_module.send_round_reminders_if_needed(conn)
    conn.close()
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='dr2_mate' AND body LIKE 'Bestätige deine Teilnahme%'")["c"] == 1
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='dr2_owner' AND title LIKE '%Teammate fehlt noch'")["c"] == 1


def test_duo_better_team_placement_wins_when_replays_disagree(app_module, client):
    rid = make_round(app_module, team_size=2, entry_fee=0, starts_at=iso(timedelta(minutes=20)), min_players=1)
    _duo_registered(app_module, client, "dp_owner", "dp_mate", rid)
    login_as(client, "dp_mate")
    client.post(f"/api/matches/requests/{rid}/accept")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ?, match_code = 'K', match_code_set_at = ? WHERE id = ?",
                 (iso(-timedelta(minutes=20)), iso(-timedelta(minutes=25)), rid))
    conn.commit(); conn.close()
    epic_mate = "dp_mate".encode().hex().ljust(32, "0")[:32]
    epic_owner = "dp_owner".encode().hex().ljust(32, "0")[:32]
    # Der Teammate ist früh rausgeflogen: sein Replay zeigt Platz 9 ...
    early = {"ownPlacement": 9, "totalPlayers": 20, "eliminations": [{"eliminated": epic_mate, "eliminator": None, "timeMs": 1000}]}
    conn = app_module.get_db()
    app_module.apply_replay_placements(conn, rid, "dp_mate", early)
    conn.close()
    assert db_one(app_module, "SELECT replay_placement FROM scrim_participants WHERE round_id=? AND user_id='dp_owner'", rid)["replay_placement"] == 9
    # ... der Owner spielte weiter und gewann: Platz 1 gilt fürs ganze Team.
    win = {"ownPlacement": 1, "totalPlayers": 20, "eliminations": [
        {"eliminated": epic_mate, "eliminator": None, "timeMs": 1000},
        {"eliminated": "f" * 32, "eliminator": epic_owner, "timeMs": 5000}]}
    conn = app_module.get_db()
    app_module.apply_replay_placements(conn, rid, "dp_owner", win)
    conn.close()
    for u in ("dp_owner", "dp_mate"):
        assert db_one(app_module, "SELECT replay_placement FROM scrim_participants WHERE round_id=? AND user_id=?", rid, u)["replay_placement"] == 1


def test_admin_restart_game_discards_results_of_the_aborted_match(app_module, client):
    rid = make_round(app_module, entry_fee=0, starts_at=iso(timedelta(minutes=-20)), min_players=1)
    make_user(app_module, "rs1")
    link_epic(app_module, "rs1", _ep(5))
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement, replay_placement, auto_reported) "
                 "VALUES (?, 'rs1', 'accepted', 1, 3, 3, 1)", (rid,))
    conn.execute("INSERT INTO round_eliminations (round_id, eliminated_epic_id, time_ms) VALUES (?, ?, 100)", (rid, _ep(9)))
    conn.execute("UPDATE scrim_rounds SET match_code = 'OLD', match_code_set_at = ?, finished_at = ?, replay_complete = 1 WHERE id = ?",
                 (iso(-timedelta(minutes=25)), iso(-timedelta(seconds=20)), rid))
    conn.commit(); conn.close()
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/matches/{rid}/restart-game", json={"code": "NEW"}).status_code == 200
    r = db_one(app_module, "SELECT * FROM scrim_rounds WHERE id=?", rid)
    assert r["match_code"] == "NEW" and r["finished_at"] is None and r["replay_complete"] == 0
    p = db_one(app_module, "SELECT placement, replay_placement, auto_reported FROM scrim_participants WHERE round_id=?", rid)
    assert p["placement"] is None and p["replay_placement"] is None and p["auto_reported"] == 0
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM round_eliminations WHERE round_id=?", rid)["c"] == 0
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='rs1' AND type='round_restart'")["c"] == 1
    # Ein Replay vom abgebrochenen Match (begann vor dem Neustart) wird nicht angenommen.
    conn = app_module.get_db()
    status, _ = app_module.apply_replay_placements(conn, rid, "rs1", {"ownPlacement": 2, "totalPlayers": 10, "eliminations": [],
                                                                       "lengthMs": 600000},
                                                   received_at=datetime.now(timezone.utc),
                                                   started_at=datetime.now(timezone.utc) - timedelta(minutes=15))
    conn.close()
    assert status != "applied"


def test_replay_that_ends_before_the_team_is_out_is_only_provisional(app_module, client):
    # Wie am 05.12.2026 gemessen: sofort zurück in die Lobby bzw. Verbindung weg,
    # während der Teammate noch lebt -> Fortnite schreibt einen Zwischenstand.
    rid = make_round(app_module, team_size=2, entry_fee=0, starts_at=iso(timedelta(minutes=20)), min_players=1)
    _duo_registered(app_module, client, "pv_owner", "pv_mate", rid)
    login_as(client, "pv_mate")
    client.post(f"/api/matches/requests/{rid}/accept")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ?, match_code = 'K', match_code_set_at = ? WHERE id = ?",
                 (iso(-timedelta(minutes=20)), iso(-timedelta(minutes=25)), rid))
    conn.commit(); conn.close()
    e_owner = "pv_owner".encode().hex().ljust(32, "0")[:32]
    e_mate = "pv_mate".encode().hex().ljust(32, "0")[:32]
    # Owner stirbt und verlässt das Match, der Mate lebt noch: Platz 31 ist nur ein Zwischenstand.
    early = {"ownPlacement": 31, "totalPlayers": 78, "eliminations": [{"eliminated": e_owner, "eliminator": "a" * 32, "timeMs": 1000}]}
    conn = app_module.get_db()
    app_module.apply_replay_placements(conn, rid, "pv_owner", early)
    conn.close()
    row = db_one(app_module, "SELECT replay_placement, replay_provisional FROM scrim_participants WHERE round_id=? AND user_id='pv_mate'", rid)
    assert row["replay_placement"] == 31 and row["replay_provisional"] == 1
    # Der Mate schaut bis zum Ende: beide sind raus -> verlässlich, ersetzt den Zwischenstand.
    full = {"ownPlacement": 3, "totalPlayers": 78, "eliminations": [
        {"eliminated": e_owner, "eliminator": "a" * 32, "timeMs": 1000},
        {"eliminated": e_mate, "eliminator": "b" * 32, "timeMs": 9000}]}
    conn = app_module.get_db()
    app_module.apply_replay_placements(conn, rid, "pv_mate", full)
    conn.close()
    for u in ("pv_owner", "pv_mate"):
        row = db_one(app_module, "SELECT replay_placement, replay_provisional FROM scrim_participants WHERE round_id=? AND user_id=?", rid, u)
        assert row["replay_placement"] == 3 and row["replay_provisional"] == 0


def test_provisional_placement_alone_is_scored_but_admin_is_told(app_module, client):
    rid = make_round(app_module, team_size=2, entry_fee=0, starts_at=iso(timedelta(minutes=20)), min_players=1)
    _duo_registered(app_module, client, "pa_owner", "pa_mate", rid)
    login_as(client, "pa_mate")
    client.post(f"/api/matches/requests/{rid}/accept")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ?, match_code = 'K', match_code_set_at = ? WHERE id = ?",
                 (iso(-timedelta(minutes=20)), iso(-timedelta(minutes=25)), rid))
    conn.commit(); conn.close()
    # Verbindung weg: der Owner ist in seiner Aufnahme gar nicht ausgeschieden (Platz 39).
    dc = {"ownPlacement": 39, "totalPlayers": 80, "eliminations": [{"eliminated": "c" * 32, "eliminator": "pa_owner".encode().hex().ljust(32, "0")[:32], "timeMs": 500}]}
    conn = app_module.get_db()
    app_module.apply_replay_placements(conn, rid, "pa_owner", dc)
    row = conn.execute("SELECT * FROM scrim_rounds WHERE id=?", (rid,)).fetchone()
    app_module._finalize_round_automatically(conn, row)
    conn.commit(); conn.close()
    assert db_one(app_module, "SELECT placement FROM scrim_participants WHERE round_id=? AND user_id='pa_owner'", rid)["placement"] == 39
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='admin_test_user' AND type='placement_provisional'")["c"] == 1


# ---------------------------------------------------------------------------
# Auszahlung als Guthabenkarte
# ---------------------------------------------------------------------------

def test_giftcard_payout_without_bank_details_and_code_delivery(app_module, client):
    make_user(app_module, "gc1", credits=50)
    link_epic(app_module, "gc1", "c1" + "0" * 30, verified=True)
    login_as(client, "gc1")
    opts = client.get("/api/payout/options").get_json()
    assert any(c["key"] == "playstation" for c in opts["giftCards"])
    # Kein Kartenwert, den es gibt -> abgelehnt, Tokens unberührt.
    res = client.post("/api/payout/request", json={"amountCents": 1300, "method": "giftcard", "giftBrand": "playstation"})
    assert res.status_code == 400
    assert db_one(app_module, "SELECT credits FROM users WHERE id='gc1'")["credits"] == 50
    # Gültig, ohne Bankdaten.
    res = client.post("/api/payout/request", json={"amountCents": 2500, "method": "giftcard", "giftBrand": "playstation", "giftRegion": "AT"})
    assert res.status_code == 200, res.get_json()
    assert res.get_json()["credits"] == 24 and res.get_json()["tokens"] == 26      # 25 € Karte + 1 Token Gebühr
    rid = db_one(app_module, "SELECT id FROM payout_requests WHERE user_id='gc1'")["id"]
    mine = client.get("/api/payout/requests").get_json()["requests"][0]
    assert mine["method"] == "giftcard" and mine["giftLabel"] == "PlayStation Store" and mine["giftCode"] is None

    login_as(client, "admin_test_user")
    row = next(r for r in client.get("/api/admin/payout-requests").get_json()["requests"] if r["id"] == rid)
    assert row["method"] == "giftcard" and row["giftRegion"] == "AT"
    assert client.post(f"/api/admin/payout-requests/{rid}", json={"status": "approved"}).status_code == 200
    # Ohne Code geht "erledigt" nicht.
    assert client.post(f"/api/admin/payout-requests/{rid}", json={"status": "paid"}).status_code == 400
    assert client.post(f"/api/admin/payout-requests/{rid}", json={"status": "paid", "giftCode": "ABCD-1234-EFGH"}).status_code == 200
    # Verschlüsselt gespeichert, nur der Spieler sieht ihn.
    assert "ABCD" not in db_one(app_module, "SELECT gift_code_encrypted FROM payout_requests WHERE id=?", rid)["gift_code_encrypted"]
    assert "Gutscheincode" in db_one(app_module, "SELECT title FROM notifications WHERE user_id='gc1' AND type='payout_paid'")["title"]
    login_as(client, "gc1")
    assert client.get("/api/payout/requests").get_json()["requests"][0]["giftCode"] == "ABCD-1234-EFGH"


def test_giftcard_free_amount_and_bank_still_needs_details(app_module, client):
    make_user(app_module, "gc2", credits=50)
    link_epic(app_module, "gc2", "c2" + "0" * 30, verified=True)
    login_as(client, "gc2")
    assert client.post("/api/payout/request", json={"amountCents": 1700, "method": "giftcard", "giftBrand": "amazon"}).status_code == 200
    assert client.post("/api/payout/request", json={"amountCents": 1750, "method": "giftcard", "giftBrand": "amazon"}).status_code == 400
    res = client.post("/api/payout/request", json={"amountCents": 1500})
    assert res.status_code == 400 and "Bankdaten" in res.get_json()["error"]


def test_giftcard_needs_card_value_plus_one_token(app_module, client):
    make_user(app_module, "gc3", credits=25)
    link_epic(app_module, "gc3", "c3" + "0" * 30, verified=True)
    login_as(client, "gc3")
    # 25 € Karte braucht 26 Tokens -> mit 25 nicht möglich, nichts wird abgebucht.
    res = client.post("/api/payout/request", json={"amountCents": 2500, "method": "giftcard", "giftBrand": "playstation"})
    assert res.status_code == 400 and res.get_json()["code"] == "not_enough_tokens"
    assert db_one(app_module, "SELECT credits FROM users WHERE id='gc3'")["credits"] == 25
    res = client.post("/api/payout/request", json={"amountCents": 2000, "method": "giftcard", "giftBrand": "playstation"})
    assert res.status_code == 200 and res.get_json()["credits"] == 4


def test_bank_details_validate_iban_and_bic(app_module, client):
    make_user(app_module, "ib1")
    login_as(client, "ib1")
    bad = dict(BANK_DETAILS, iban="DE89370400440532013001")
    res = client.post("/api/payout/bank-details", json=bad)
    assert res.status_code == 400 and res.get_json()["field"] == "iban"
    # Leerzeichen und Kleinbuchstaben sind in Ordnung.
    ok = dict(BANK_DETAILS, iban="de89 3704 0044 0532 0130 00")
    assert client.post("/api/payout/bank-details", json=ok).status_code == 200
    assert client.get("/api/payout/bank-details").get_json()["bankDetails"]["ibanLast4"] == "3000"
    # Neu: nur Kontoinhaber + IBAN -- kein BIC, keine Adresse nötig
    res = client.post("/api/payout/bank-details", json={"accountHolder": "  Lea   Muster ", "iban": "DE89370400440532013000"})
    assert res.status_code == 200
    assert client.get("/api/payout/bank-details").get_json()["bankDetails"]["accountHolder"] == "Lea Muster"
    res = client.post("/api/payout/bank-details", json={"accountHolder": "", "iban": "DE89370400440532013000"})
    assert res.status_code == 400 and res.get_json()["field"] == "accountHolder"
    res = client.post("/api/payout/bank-details", json={"accountHolder": "Lea Muster"})
    assert res.status_code == 400 and res.get_json()["field"] == "iban"


def test_bank_payout_accepts_legacy_cent_amounts(app_module, client):
    """Ältere Clients schicken noch amountCents (ganze Euro) -- wird als Token-Anzahl verstanden."""
    make_user(app_module, "ib2", credits=12)
    link_epic(app_module, "ib2", "d2" + "0" * 30, verified=True)
    login_as(client, "ib2")
    assert client.post("/api/payout/bank-details", json=BANK_DETAILS).status_code == 200
    assert client.post("/api/payout/request", json={"amountCents": 1250, "method": "bank"}).status_code == 400
    res = client.post("/api/payout/request", json={"amountCents": 1200, "method": "bank"})
    assert res.status_code == 200 and res.get_json()["credits"] == 0 and res.get_json()["amountCents"] == 1116


# ---------------------------------------------------------------------------
# Let's-Max-Format: Turnier-Übersicht, Sonderregel je Spiel, Dropmaps-Pause
# ---------------------------------------------------------------------------
def _series(app_module, client):
    """Finale + 2 Qualifier-Tage (Duo); Tag 2 mit Top 3 in Spiel 1."""
    login_as(client, "admin_test_user")
    f = client.post("/api/admin/matches", json={"startsAt": iso(timedelta(days=9)), "teamSize": 2, "maxPlayers": 100,
                                                "minPlayers": 1, "entryFee": 0, "title": "Serie · Finale",
                                                "prizeBreakdown": "70, 50, 20"}).get_json()
    ft = client.post(f"/api/admin/matches/{f['id']}/make-tournament",
                     json={"format": "final", "games": 6, "intervalMinutes": 35}).get_json()["tournament"]
    days = []
    for n in (1, 2):
        r = client.post("/api/admin/matches", json={"startsAt": iso(timedelta(days=n)), "teamSize": 2, "maxPlayers": 100,
                                                    "minPlayers": 2, "entryFee": 0, "title": f"Serie · Quali Tag {n}"}).get_json()
        qt = client.post(f"/api/admin/matches/{r['id']}/make-tournament",
                         json={"format": "qualifier", "games": 4, "qualifyPerGame": 2, "finalId": ft["id"]}).get_json()["tournament"]
        days.append((r["id"], qt))
    res = client.post(f"/api/admin/tournaments/{days[1][1]['id']}", json={"qualifyOverrides": "1:3"})
    assert res.status_code == 200, res.get_json()
    return ft, days


def test_tournament_list_groups_series(app_module, client):
    ft, days = _series(app_module, client)
    matches = client.get("/api/matches?status=tournaments").get_json()["matches"]
    series = {m["id"]: m["tournament"]["series"] for m in matches}
    assert series[days[0][0]] == {"id": f"s{ft['id']}", "title": "Serie", "role": "qualifier", "dayNo": 1, "days": 2,
                                  "finalId": ft["id"]}
    assert series[days[1][0]]["dayNo"] == 2
    day2 = next(m for m in matches if m["id"] == days[1][0])
    assert day2["tournament"]["qualifyOverrides"] == {"1": 3} and day2["tournament"]["qualifyThisGame"] == 3
    final = next(m for m in matches if m["tournament"]["format"] == "final")
    assert final["tournament"]["series"]["role"] == "final" and len(final["tournament"]["gameTimes"]) == 6


def test_qualify_override_lets_top3_through_in_game_one(app_module, client):
    final = _make_format_tournament(app_module, client, "final", 2)
    q = _make_format_tournament(app_module, client, "qualifier", 4, finalId=final["id"], qualifyPerGame=2)
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/tournaments/{q['id']}", json={"qualifyOverrides": "1:3"}).status_code == 200
    teams = _duos(app_module, q, ["A", "B", "C", "D", "E"])
    rounds = [r["id"] for r in q["rounds"]]
    _finish_game(app_module, q["id"], rounds[0], {"A": 1, "B": 2, "C": 3, "D": 4, "E": 5}, teams)
    assert _final_entrants(app_module, final) == set(teams["A"][1]) | set(teams["B"][1]) | set(teams["C"][1])
    # Wer qualifiziert ist, kann sich nicht für einen weiteren Qualifier desselben Finales anmelden
    q2 = _make_format_tournament(app_module, client, "qualifier", 4, finalId=final["id"], qualifyPerGame=2)
    owner = teams["A"][1][0]
    link_epic(app_module, owner, _epic(owner))
    login_as(client, owner)
    res = client.post(f"/api/matches/{q2['rounds'][0]['id']}/join", json={"teamId": teams["A"][0]})
    assert res.status_code == 400 and res.get_json()["code"] == "already_qualified"
    # Unsinnige Sonderregel wird abgelehnt
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/tournaments/{q2['id']}", json={"qualifyOverrides": "1:x"}).status_code == 400


def test_dropmaps_paused_blocks_unlocks(app_module, client):
    app_module.DROPMAPS_PAUSED = True
    make_user(app_module, "dm1", credits=50)
    login_as(client, "dm1")
    assert client.get("/api/dropmaps").get_json()["paused"] is True
    res = client.post("/api/dropmaps/random")
    assert res.status_code == 503 and res.get_json()["code"] == "dropmaps_paused"


def test_qualified_team_is_removed_from_other_qualifier_days(app_module, client):
    final = _make_format_tournament(app_module, client, "final", 2)
    q1 = _make_format_tournament(app_module, client, "qualifier", 4, finalId=final["id"], qualifyPerGame=2)
    q2 = _make_format_tournament(app_module, client, "qualifier", 4, finalId=final["id"], qualifyPerGame=2)
    teams = _duos(app_module, q1, ["A", "B", "C"])
    # Team A ist auch für Quali-Tag 2 angemeldet (alle Spiele)
    tid_a, users_a = teams["A"]
    conn = sqlite3.connect(app_module.DB_PATH)
    for u in users_a:
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, entry_paid, team_id, status) VALUES (?, ?, 1, ?, 'accepted')",
                     (q2["rounds"][0]["id"], u, tid_a))
    conn.commit(); conn.close()
    conn = app_module.get_db()
    app_module.sync_tournament_entries(conn, q2["id"])
    conn.commit(); conn.close()
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=?", q2["rounds"][3]["id"])["c"] == 2
    _finish_game(app_module, q1["id"], q1["rounds"][0]["id"], {"A": 1, "B": 2, "C": 3}, teams)
    assert set(users_a) <= _final_entrants(app_module, final)
    for r in q2["rounds"]:
        assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=?", r["id"])["c"] == 0


# ---------------------------------------------------------------------------
# Weitergegebener Code: mehrdeutige Epic-Namen und Überlauf-Lobbys
# ---------------------------------------------------------------------------
def test_one_lobby_account_similar_to_two_players_is_ambiguous(app_module, client):
    # "MaxPower" (nicht angemeldet, Code weitergegeben) ähnelt zwei Angemeldeten -> niemand bekommt ihn per Klick.
    rid = _lobby_setup(app_module, {"am1": "MaxPowr", "am2": "MaxPowe"})
    _roster(app_module, rid, [(_ep(61), "MaxPower"), (_ep(62), "Someone")])
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM epic_name_suggestions WHERE status='open'")["c"] == 0
    for u in ("am1", "am2"):
        assert db_one(app_module, "SELECT epic_ambiguous FROM scrim_participants WHERE round_id=? AND user_id=?", rid, u)["epic_ambiguous"] == 1
        assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id=? AND type='epic_ambiguous'", u)["c"] == 1
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='admin_test_user' AND type='epic_ambiguous'")["c"] == 2
    login_as(client, "am1")
    my = client.get(f"/api/matches/{rid}").get_json()["match"]["myResult"]
    assert my["placement"] is None and my["issue"] == "name_ambiguous" and "Support" in my["issueText"]
    # erneuter Abgleich: keine doppelten Hinweise
    _roster(app_module, rid, [(_ep(61), "MaxPower")])
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='am1' AND type='epic_ambiguous'")["c"] == 1


def test_two_equally_similar_lobby_accounts_are_ambiguous(app_module, client):
    rid = _lobby_setup(app_module, {"an1": "ShadowKing"})
    _roster(app_module, rid, [(_ep(71), "ShadowKng"), (_ep(72), "ShadowKin")])
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM epic_name_suggestions WHERE user_id='an1' AND status='open'")["c"] == 0
    assert db_one(app_module, "SELECT epic_ambiguous FROM scrim_participants WHERE round_id=? AND user_id='an1'", rid)["epic_ambiguous"] == 1
    assert _epic_of(app_module, "an1").startswith("pending-")


def test_same_entered_name_twice_is_shown_as_ambiguous(app_module, client):
    rid = _lobby_setup(app_module, {"ad1": "Twin", "ad2": "twin"})
    _roster(app_module, rid, [(_ep(81), "Twin")])
    for u in ("ad1", "ad2"):
        assert db_one(app_module, "SELECT epic_ambiguous FROM scrim_participants WHERE round_id=? AND user_id=?", rid, u)["epic_ambiguous"] == 1


def test_stale_suggestion_cannot_be_confirmed_when_another_player_wants_the_same_account(app_module, client):
    rid = _lobby_setup(app_module, {"sc1": "Ghosty", "sc2": "Ghostyy"})
    # Alt-Zustand: zwei offene Vorschläge für dasselbe Konto
    conn = sqlite3.connect(app_module.DB_PATH)
    for u in ("sc1", "sc2"):
        conn.execute("INSERT INTO epic_name_suggestions (user_id, round_id, epic_id, name, created_at) VALUES (?, ?, ?, 'Ghostie', ?)",
                     (u, rid, _ep(91), iso(timedelta(0))))
    conn.commit(); conn.close()
    sid = db_one(app_module, "SELECT id FROM epic_name_suggestions WHERE user_id='sc1'")["id"]
    login_as(client, "sc1")
    res = client.post(f"/api/epic/name-suggestions/{sid}", json={"accept": True})
    assert res.status_code == 409 and res.get_json()["code"] == "name_ambiguous"
    assert _epic_of(app_module, "sc1").startswith("pending-")


def test_replay_from_overflow_lobby_is_replaced_by_the_main_lobby(app_module, client):
    # Mehr als 100 im Code: p4 und p5 landen in einer Überlauf-Lobby (Session 8), p4 lädt zuerst hoch.
    app_module.REPLAY_MATCH_MIN_PLAYERS = 1      # kleine Testlobby: ein angemeldeter Mitspieler reicht als Beleg
    players = ["p1", "p2", "p3", "p4", "p5"]
    t, ids = _live_tournament(app_module, client, players)
    h = {u: _client_headers(app_module, client, u) for u in players}
    for u in ("p4", "p5"):
        _report(client, h[u], ids[0], None, session=8, started_min=-38)
    parsed = {"ownPlacement": 1, "totalPlayers": 3, "eliminations": _elims([(81, 4), (5, 4)]), "sessionId": _sid(8)}
    assert _apply(app_module, ids[0], "p4", parsed)[0] == "applied"
    assert db_one(app_module, "SELECT replay_session_id FROM scrim_rounds WHERE id=?", ids[0])["replay_session_id"] == _sid(8)
    # Danach melden p1-p3 die echte Turnier-Lobby (Session 5) -> sie hat die Mehrheit, das falsche Replay fliegt raus
    for u in ("p1", "p2", "p3"):
        _report(client, h[u], ids[0], None, session=5, started_min=-38)
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM round_eliminations WHERE round_id=?", ids[0])["c"] == 0
    # Das Replay der Turnier-Lobby wird übernommen, das der Überlauf-Lobby abgelehnt
    parsed = {"ownPlacement": 1, "totalPlayers": 3, "eliminations": _elims([(3, 1), (2, 1)]), "sessionId": _sid(5)}
    assert _apply(app_module, ids[0], "p1", parsed)[0] == "applied"
    assert db_one(app_module, "SELECT replay_session_id FROM scrim_rounds WHERE id=?", ids[0])["replay_session_id"] == _sid(5)
    parsed = {"ownPlacement": 1, "totalPlayers": 3, "eliminations": _elims([(81, 4), (5, 4)]), "sessionId": _sid(8)}
    assert _apply(app_module, ids[0], "p4", parsed)[0] == "no_match_found"


def test_outsiders_on_top_block_the_qualifier_until_admin_closes_the_gaps(app_module, client):
    # Code weitergegeben: fremde Duos auf Platz 1, 2 und 4 -> erst nichts vergeben, Admin bestätigt "Lücken = Fremde".
    final = _make_format_tournament(app_module, client, "final", 2)
    q = _make_format_tournament(app_module, client, "qualifier", 4, finalId=final["id"], qualifyPerGame=2)
    teams = _duos(app_module, q, ["A", "B"])
    g1 = q["rounds"][0]["id"]
    _finish_game(app_module, q["id"], g1, {"A": 3, "B": 5}, teams)
    assert _final_entrants(app_module, final) == set()
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='admin_test_user' AND type='qualifier_gap'")["c"] == 1
    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{g1}/close-gaps")
    assert res.status_code == 200 and res.get_json()["changed"] == 2
    assert _final_entrants(app_module, final) == set(teams["A"][1]) | set(teams["B"][1])
    # nur für abgeschlossene Turnierspiele
    assert client.post(f"/api/admin/matches/{q['rounds'][1]['id']}/close-gaps").status_code == 400


def test_two_day_final_keeps_its_days_when_rescheduled_or_postponed(app_module, client):
    login_as(client, "admin_test_user")
    day1 = (datetime.now(timezone.utc) + timedelta(days=3)).replace(hour=18, minute=0, second=0, microsecond=0)
    fmt = lambda d: d.strftime("%Y-%m-%d %H:%M:%S")
    r = client.post("/api/admin/matches", json={"startsAt": fmt(day1), "teamSize": 2, "maxPlayers": 100, "minPlayers": 1,
                                                "entryFee": 0, "title": "Serie · Finale"}).get_json()
    t = client.post(f"/api/admin/matches/{r['id']}/make-tournament",
                    json={"format": "final", "games": 6, "intervalMinutes": 35}).get_json()["tournament"]
    ids = [g["id"] for g in sorted(t["rounds"], key=lambda g: g["gameNo"])]
    for i, mins in ((3, 0), (4, 35), (5, 70)):
        assert client.post(f"/api/admin/matches/{ids[i]}/edit",
                           json={"startsAt": fmt(day1 + timedelta(days=1, minutes=mins))}).status_code == 200
    starts = lambda: [parse_iso_t(db_one(app_module, "SELECT starts_at FROM scrim_rounds WHERE id=?", i)["starts_at"]) for i in ids]
    # Start eine Stunde später + Abstand 40: beide Tage bleiben getrennt
    res = client.post(f"/api/admin/tournaments/{t['id']}", json={"startsAt": fmt(day1 + timedelta(hours=1)), "intervalMinutes": 40})
    assert res.status_code == 200, res.get_json()
    s = starts()
    assert [x - s[0] for x in s] == [timedelta(minutes=m) for m in (0, 40, 80)] + \
        [timedelta(days=1, minutes=m) for m in (0, 40, 80)]
    # Spiel 1 einzeln verschieben: Tag 2 zieht im gleichen Abstand mit, bleibt aber am nächsten Tag
    assert client.post(f"/api/admin/matches/{ids[0]}/edit", json={"startsAt": fmt(day1)}).status_code == 200
    s = starts()
    assert s[0] == day1 and s[3] == day1 + timedelta(days=1)
    # Automatische Verschiebung von Spiel 3 (kein Schlüssel) lässt Tag 2 in Ruhe
    conn = app_module.get_db()
    app_module.postpone_round_for_missing_code(conn, conn.execute("SELECT * FROM scrim_rounds WHERE id=?", (ids[2],)).fetchone())
    conn.commit(); conn.close()
    s2 = starts()
    assert s2[2] == s[2] + app_module.AUTO_POSTPONE and s2[3:] == s[3:]


def parse_iso_t(v):
    return datetime.strptime(v, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def test_client_reports_replays_off_once_per_12_hours(app_module, client):
    make_user(app_module, "ro1")
    h = _client_headers(app_module, client, "ro1")
    assert client.post("/api/client/replay-recording", headers=h, json={"recording": False}).status_code == 200
    assert client.post("/api/client/replay-recording", headers=h, json={"recording": False}).status_code == 200
    assert client.post("/api/client/replay-recording", headers=h, json={"recording": True}).status_code == 200
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='ro1' AND type='replays_off'")["c"] == 1


# ---------------------------------------------------------------------------
# Offene Qualifier: unbegrenzte Anmeldung, nur die Hauptlobby (erste 100 im Code) zählt
# ---------------------------------------------------------------------------
def _open_lobby(app_module, tid):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE tournaments SET format = 'qualifier', open_lobby = 1 WHERE id = ?", (tid,))
    conn.commit(); conn.close()


def test_open_qualifier_counts_the_first_lobby_even_if_an_overflow_lobby_has_more_registered(app_module, client, monkeypatch):
    monkeypatch.setattr(app_module, "LOBBY_CAPACITY", 1)       # mehr Angemeldete als Plätze -> Überlauf möglich
    app_module.REPLAY_MATCH_MIN_PLAYERS = 1
    players = ["p1", "p2", "p3", "p4", "p5", "p6"]
    t, ids = _live_tournament(app_module, client, players)
    _open_lobby(app_module, t["id"])
    h = {u: _client_headers(app_module, client, u) for u in players}
    # Hauptlobby (Session 5) füllt sich zuerst und beginnt zuerst -- mit vielen Zuschauern ohne Anmeldung.
    for u in ("p1", "p2"):
        _report(client, h[u], ids[0], None, session=5, started_min=-39)
    # Überlauf-Lobby (Session 8) beginnt etwas später, hat aber MEHR Angemeldete.
    for u in ("p3", "p4", "p5", "p6"):
        _report(client, h[u], ids[0], None, session=8, started_min=-37)
    res = _report(client, h["p3"], ids[0], 1, session=8, started_min=-37).get_json()
    assert res["counted"] is False and "Überlauf" in res["reason"]
    assert _report(client, h["p1"], ids[0], 2, session=5, started_min=-39).get_json()["counted"] is True
    p = _placements(app_module, ids[0])
    assert p["p1"] == 2 and p["p3"] is None
    # Replay aus der Überlauf-Lobby: abgelehnt, aber aufgehoben
    parsed8 = {"ownPlacement": 1, "totalPlayers": 4, "eliminations": _elims([(6, 3), (5, 3), (4, 3)]), "sessionId": _sid(8)}
    assert _apply(app_module, ids[0], "p3", parsed8)[0] == "no_match_found"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM parked_replays WHERE session_id=?", _sid(8))["c"] == 1
    # Mehrere Lobbys -> Admin muss bestätigen; bis dahin wird nicht abgeschlossen
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='admin_test_user' AND type='lobby_confirm'")["c"] == 1
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET finished_at = ? WHERE id = ?", (iso(timedelta(minutes=-30)), ids[0]))
    conn.commit(); conn.close()
    c = app_module.get_db()
    app_module.settle_finished_rounds_if_needed(c)
    issues = app_module.placement_issues(c, c.execute("SELECT * FROM scrim_rounds WHERE id=?", (ids[0],)).fetchone(), {"p3", "p1"})
    c.close()
    assert db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", ids[0])["status"] == "open"
    assert issues.get("p3") == "overflow_lobby"
    # Spieler sieht im Leaderboard nur die Hauptlobby (Überlauf-Spieler nur sich selbst)
    login_as(client, "admin_test_user")
    lob = client.get(f"/api/admin/matches/{ids[0]}/lobbies").get_json()
    assert lob["openLobby"] and lob["confirmNeeded"]
    assert [l["players"] for l in lob["lobbies"]] == [2, 4] and lob["lobbies"][0]["chosen"]
    # Im Stream sieht man: es war doch Session 8 -> Admin bestätigt, Replay + Meldungen werden neu übernommen
    assert client.post(f"/api/admin/matches/{ids[0]}/main-lobby", json={"sessionId": _sid(8)}).status_code == 200
    p = _placements(app_module, ids[0])
    assert p["p3"] == 1 and p["p1"] is None
    assert db_one(app_module, "SELECT replay_session_id FROM scrim_rounds WHERE id=?", ids[0])["replay_session_id"] == _sid(8)
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM round_eliminations WHERE round_id=?", ids[0])["c"] == 3
    # Bestätigt -> wird jetzt regulär abgeschlossen
    c = app_module.get_db()
    app_module.settle_finished_rounds_if_needed(c)
    c.close()
    assert db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", ids[0])["status"] == "completed"
    # p1 war am Ende NICHT in der gewerteten Lobby: kein Eintrag, kein Hinweis, keine Benachrichtigung
    login_as(client, "p1")
    d = client.get(f"/api/matches/{ids[0]}").get_json()
    assert d["myLeaderboardEntry"] is None and all(e["userId"] != "p1" for e in d["leaderboard"])
    assert any(e["userId"] == "p3" and e["placement"] == 1 for e in d["leaderboard"])
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='p1' AND type='placement_missing'")["c"] == 0
    login_as(client, "p3")
    assert client.get(f"/api/matches/{ids[0]}").get_json()["myLeaderboardEntry"]["placement"] == 1
    login_as(client, "admin_test_user")
    # Eine Lobby ist nur einem Spiel zuzuordnen
    assert client.post(f"/api/admin/matches/{ids[1]}/main-lobby", json={"sessionId": _sid(8)}).status_code == 400


def test_open_qualifier_with_a_single_lobby_needs_no_confirmation(app_module, client):
    players = ["p1", "p2", "p3"]
    t, ids = _live_tournament(app_module, client, players)
    _open_lobby(app_module, t["id"])
    h = {u: _client_headers(app_module, client, u) for u in players}
    for u in players:
        _report(client, h[u], ids[0], None, session=5, started_min=-39)
    c = app_module.get_db()
    assert not app_module.lobby_confirm_needed(c, c.execute("SELECT * FROM scrim_rounds WHERE id=?", (ids[0],)).fetchone())
    c.close()


def test_open_qualifier_single_lobby_in_code_is_automatically_the_main_lobby(app_module, client, monkeypatch):
    # Mehr Angemeldete als Plätze (Überlauf möglich), aber im Code läuft nur EINE Lobby:
    # sie ist automatisch die Hauptlobby -- keine Admin-Bestätigung, normal abschließen.
    monkeypatch.setattr(app_module, "LOBBY_CAPACITY", 1)
    app_module.REPLAY_MATCH_MIN_PLAYERS = 1
    players = ["p1", "p2", "p3", "p4"]
    t, ids = _live_tournament(app_module, client, players)
    _open_lobby(app_module, t["id"])
    h = {u: _client_headers(app_module, client, u) for u in players}
    for u in ("p1", "p2"):
        _report(client, h[u], ids[0], None, session=5, started_min=-39)
    assert _report(client, h["p1"], ids[0], 1, session=5, started_min=-39).get_json()["counted"] is True

    def game():
        c = app_module.get_db()
        row = c.execute("SELECT * FROM scrim_rounds WHERE id=?", (ids[0],)).fetchone()
        out = app_module.lobby_confirm_needed(c, row), app_module.resolve_event_sessions(c, row).get(ids[0])
        c.close()
        return out

    assert game() == (False, _sid(5))
    login_as(client, "admin_test_user")
    lob = client.get(f"/api/admin/matches/{ids[0]}/lobbies").get_json()
    assert lob["confirmNeeded"] is False and lob["lockedSessionId"] is None
    assert len(lob["lobbies"]) == 1 and lob["lobbies"][0]["chosen"] and lob["lobbies"][0]["onlyLobby"]
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE type='lobby_confirm'")["c"] == 0

    # Eine zweite Lobby taucht auf -> wieder normale Wahl mit Admin-Bestätigung
    for u in ("p3", "p4"):
        _report(client, h[u], ids[0], None, session=8, started_min=-37)
    confirm, chosen = game()
    assert confirm is True and chosen == _sid(5)
    lob = client.get(f"/api/admin/matches/{ids[0]}/lobbies").get_json()
    assert lob["confirmNeeded"] and not any(l["onlyLobby"] for l in lob["lobbies"])

    # Fällt die zweite Lobby wieder weg (z. B. Meldungen gelöscht), ist die erste wieder automatisch Hauptlobby
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("DELETE FROM client_match_sessions WHERE session_id = ?", (_sid(8),))
    conn.execute("UPDATE scrim_rounds SET finished_at = ? WHERE id = ?", (iso(timedelta(minutes=-30)), ids[0]))
    conn.commit(); conn.close()
    assert game() == (False, _sid(5))
    c = app_module.get_db()
    app_module.settle_finished_rounds_if_needed(c)
    c.close()
    assert db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", ids[0])["status"] == "completed"
    assert _placements(app_module, ids[0])["p1"] == 1


def test_open_qualifier_single_lobby_counts_even_with_few_registered_players(app_module, client, monkeypatch):
    # Einzige Lobby, aber weniger Angemeldete mit Client als die Mindestzahl für die Mehrheitswahl:
    # trotzdem die Hauptlobby (sonst würde das Spiel ohne Wertung abgeschlossen).
    monkeypatch.setattr(app_module, "LOBBY_CAPACITY", 1)
    monkeypatch.setattr(app_module, "session_min_players", lambda active: 99)
    players = ["p1", "p2", "p3"]
    t, ids = _live_tournament(app_module, client, players)
    _open_lobby(app_module, t["id"])
    h = _client_headers(app_module, client, "p1")
    _report(client, h, ids[0], None, session=5, started_min=-39)
    assert _report(client, h, ids[0], 2, session=5, started_min=-39).get_json()["counted"] is True
    assert _placements(app_module, ids[0])["p1"] == 2


def test_open_qualifier_rejects_replays_without_lobby_id_unless_they_match_the_main_lobby(app_module, client, monkeypatch):
    monkeypatch.setattr(app_module, "LOBBY_CAPACITY", 1)       # mehr Angemeldete als Plätze -> Überlauf möglich
    app_module.REPLAY_MATCH_MIN_PLAYERS = 1
    players = ["p1", "p2", "p3", "p4"]
    t, ids = _live_tournament(app_module, client, players)
    _open_lobby(app_module, t["id"])
    h = {u: _client_headers(app_module, client, u) for u in players}
    for u in players:
        _report(client, h[u], ids[0], None, session=5, started_min=-39)
    blind = {"ownPlacement": 1, "totalPlayers": 4, "eliminations": _elims([(4, 1), (3, 1), (2, 1)])}
    assert _apply(app_module, ids[0], "p1", blind)[0] == "no_match_found"
    main = dict(blind, sessionId=_sid(5))
    assert _apply(app_module, ids[0], "p1", main)[0] == "applied"
    # dasselbe Match ohne Kennung (z. B. Web-Upload) ergänzt die Hauptlobby
    assert _apply(app_module, ids[0], "p2", dict(blind, ownPlacement=2))[0] in ("applied", "nothing_written")


def test_open_qualifier_has_no_registration_limit(app_module, client):
    q = _make_format_tournament(app_module, client, "qualifier", 2, team_size=1, qualifyPerGame=1)
    g1 = q["rounds"][0]["id"]
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET max_players = 2, entry_fee = 0 WHERE tournament_id = ?", (q["id"],))
    conn.commit(); conn.close()
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/tournaments/{q['id']}", json={"openLobby": True}).status_code == 200
    for i, u in enumerate(("o1", "o2", "o3", "o4")):
        make_user(app_module, u)
        link_epic(app_module, u, _ep(300 + i))
        login_as(client, u)
        res = client.post(f"/api/matches/{g1}/join")
        assert res.status_code == 200, res.get_json()
    login_as(client, "admin_test_user")
    card = client.get(f"/api/matches/{g1}").get_json()["match"]
    assert card["tournament"]["openLobby"] is True
    # Zurück auf "begrenzt" geht nicht mehr, wenn mehr angemeldet sind als in eine Lobby passen
    res = client.post(f"/api/admin/tournaments/{q['id']}", json={"openLobby": False})
    assert res.status_code == 400


def test_open_qualifier_hides_the_code_from_already_qualified_players(app_module, client):
    t, ids = _live_tournament(app_module, client, ["p1", "p2"])
    _open_lobby(app_module, t["id"])
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO tournament_qualifications (qualifier_id, round_id, game_no, entrant, user_ids, place, created_at) "
                 "VALUES (?, ?, 1, 'u:p1', ?, 1, ?)", (t["id"], ids[0], json.dumps(["p1"]), iso(timedelta(0))))
    conn.commit(); conn.close()
    login_as(client, "p1")
    m = client.get(f"/api/matches/{ids[1]}").get_json()["match"]
    assert m["matchCode"] is None and m.get("matchCodeQualified") is True
    login_as(client, "p2")
    assert client.get(f"/api/matches/{ids[1]}").get_json()["match"]["matchCode"] == "K"


def test_open_qualifier_ignores_client_placements_without_lobby_id(app_module, client, monkeypatch):
    monkeypatch.setattr(app_module, "LOBBY_CAPACITY", 1)       # mehr Angemeldete als Plätze -> Überlauf möglich
    t, ids = _live_tournament(app_module, client, ["p1", "p2"])
    _open_lobby(app_module, t["id"])
    h = _client_headers(app_module, client, "p1")
    now = datetime.now(timezone.utc)
    res = client.post(f"/api/client/matches/{ids[0]}/report", headers=h,
                      json={"placement": 1, "matchStartedAt": (now - timedelta(minutes=38)).isoformat(), "sentAt": now.isoformat()})
    assert res.status_code == 200 and res.get_json()["counted"] is False
    assert _placements(app_module, ids[0])["p1"] is None


def test_open_qualifier_never_matches_similar_epic_names(app_module, client):
    # Überlauf-Spieler "KungFuRafi" (nur Name eingetragen) darf nie die Platzierung von
    # "KungFuRaffi" aus der Hauptlobby bekommen -- weder automatisch noch per Vorschlag.
    t, ids = _live_tournament(app_module, client, ["p1", "p2"])
    _open_lobby(app_module, t["id"])
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE epic_connections SET epic_account_id = 'pending-p2', display_name = 'KungFuRafi', verified_at = NULL "
                 "WHERE user_id = 'p2'")
    conn.commit(); conn.close()
    _roster(app_module, ids[0], [(_ep(1), "P1"), (_ep(21), "KungFuRaffi")])
    assert _epic_of(app_module, "p2") == "pending-p2"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM epic_name_suggestions WHERE user_id='p2'")["c"] == 0
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='p2' AND type IN ('epic_name_suggestion', 'epic_unmatched')")["c"] == 0
    # stattdessen: offene Zuordnung (Platz reserviert, Support klärt)
    assert db_one(app_module, "SELECT epic_id, status FROM epic_claims WHERE user_id='p2'")["status"] == "open"
    # genau derselbe Name (Epic-Namen sind eindeutig) wird weiterhin zugeordnet
    _roster(app_module, ids[0], [(_ep(1), "P1"), (_ep(21), "KungFuRaffi"), (_ep(22), "KungFuRafi")])
    assert _epic_of(app_module, "p2") == _ep(22)


def _claim_game(app_module, client):
    """Offener Solo-Qualifier, Spiel 1 vorbei: p1 gewinnt, das Epic-Konto "KungFuRaffi" (21)
    wird Zweiter, p3 Dritter, p4 Vierter. p2 hat nur "KungFuRafi" eingetragen (kein Client)."""
    app_module.REPLAY_MATCH_MIN_PLAYERS = 1
    t, ids = _live_tournament(app_module, client, ["p1", "p2", "p3", "p4"])
    _open_lobby(app_module, t["id"])
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE epic_connections SET epic_account_id = 'pending-p2', display_name = 'KungFuRafi', verified_at = NULL "
                 "WHERE user_id = 'p2'")
    conn.commit(); conn.close()
    h = {u: _client_headers(app_module, client, u) for u in ("p1", "p3", "p4")}
    for u in h:
        _report(client, h[u], ids[0], None, session=5, started_min=-39)
    parsed = {"ownPlacement": 1, "totalPlayers": 4, "eliminations": _elims([(4, 1), (3, 1), (21, 1)]), "sessionId": _sid(5)}
    assert _apply(app_module, ids[0], "p1", parsed)[0] == "applied"
    _roster(app_module, ids[0], [(_ep(1), "P1"), (_ep(3), "P3"), (_ep(4), "P4"), (_ep(21), "KungFuRaffi")])
    return t, ids


def _complete(app_module, rid):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET finished_at = ? WHERE id = ?", (iso(timedelta(minutes=-30)), rid))
    conn.commit(); conn.close()
    c = app_module.get_db()
    app_module.settle_finished_rounds_if_needed(c)
    c.close()


def _qualified(app_module, tid):
    conn = sqlite3.connect(app_module.DB_PATH)
    rows = {r[0] for r in conn.execute("SELECT entrant FROM tournament_qualifications WHERE qualifier_id = ?", (tid,))}
    conn.close()
    return rows


def test_open_qualifier_reserves_the_place_of_a_similar_epic_name_until_it_is_cleared(app_module, client):
    app_module.CLAIM_AUTO_EVERY = 10 ** 9           # manueller Ablauf: keine Tippfehler-Automatik
    app_module._claim_auto_at[0] = __import__('time').time()
    t, ids = _claim_game(app_module, client)
    claim = db_one(app_module, "SELECT * FROM epic_claims WHERE user_id='p2'")
    assert claim["epic_id"] == _ep(21) and claim["status"] == "open"
    # Platz 2 ist reserviert: p3 rückt NICHT auf
    assert _ranks(app_module, ids[0]) == {"p1": 1, "p2": 2, "p3": 3, "p4": 4}
    _complete(app_module, ids[0])
    # Finalplatz 1 vergeben, der reservierte (Platz 2) wartet -- und wird nicht an p3 weitergereicht
    assert _qualified(app_module, t["id"]) == {"u:p1"}
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='admin_test_user' AND type='epic_claim_wait'")["c"] == 1
    # Andere sehen p2 ganz normal auf Platz 2, p2 selbst sieht "ausstehend"
    login_as(client, "p3")
    lb = {e["userId"]: e for e in client.get(f"/api/matches/{ids[0]}").get_json()["leaderboard"]}
    assert lb["p2"]["placement"] == 2 and "claimId" not in lb["p2"]
    login_as(client, "p2")
    me = client.get(f"/api/matches/{ids[0]}").get_json()["myLeaderboardEntry"]
    assert me["placement"] == 2 and me["claimName"] == "KungFuRaffi" and me["claimId"] == claim["id"]
    # Admin-Übersicht listet die offene Zuordnung
    login_as(client, "admin_test_user")
    tours = {x["id"]: x for x in client.get("/api/admin/tournaments").get_json()["tournaments"]}
    assert tours[t["id"]]["epicClaims"][0]["epicName"] == "KungFuRaffi"
    # Support bestätigt: Konto gehört p2 -> Platz 2 bleibt, Finalplatz wird vergeben
    assert client.post(f"/api/admin/epic-claims/{claim['id']}", json={"decision": "confirm"}).status_code == 200
    assert _epic_of(app_module, "p2") == _ep(21)
    assert _placements(app_module, ids[0])["p2"] == 2
    assert _qualified(app_module, t["id"]) == {"u:p1", "u:p2"}


def test_open_qualifier_declined_claim_lets_the_others_move_up(app_module, client):
    app_module.CLAIM_AUTO_EVERY = 10 ** 9           # manueller Ablauf: keine Tippfehler-Automatik
    app_module._claim_auto_at[0] = __import__('time').time()
    t, ids = _claim_game(app_module, client)
    claim = db_one(app_module, "SELECT * FROM epic_claims WHERE user_id='p2'")
    _complete(app_module, ids[0])
    login_as(client, "p3")
    assert client.post(f"/api/epic/claims/{claim['id']}/decline").status_code == 404      # nur der Kandidat selbst
    login_as(client, "p2")
    assert client.post(f"/api/epic/claims/{claim['id']}/decline").status_code == 200
    # "KungFuRaffi" war ein Fremder: die Angemeldeten rücken auf, p3 bekommt den Finalplatz
    p = _placements(app_module, ids[0])
    assert p["p2"] is None and p["p3"] == 2 and p["p4"] == 3
    assert _qualified(app_module, t["id"]) == {"u:p1", "u:p3"}


def test_open_qualifier_claim_with_two_candidates_keeps_a_placeholder(app_module, client):
    t, ids = _claim_game(app_module, client)
    # p4 hat ebenfalls nur einen ähnlichen Namen eingetragen und war nicht nachweislich woanders
    make_user(app_module, "p5")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO epic_connections (user_id, epic_account_id, display_name, source) VALUES ('p5', 'pending-p5', 'KungFuRaff', 'manual')")
    for g in ids:
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'p5', 'accepted', 1)", (g,))
    conn.commit(); conn.close()
    _roster(app_module, ids[0], [(_ep(1), "P1"), (_ep(3), "P3"), (_ep(4), "P4"), (_ep(21), "KungFuRaffi")])
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM epic_claims WHERE epic_id=? AND status='open'", _ep(21))["c"] == 2
    r = _ranks(app_module, ids[0])
    assert r["p1"] == 1 and r["p3"] == 3 and r["p4"] == 4 and r["p2"] is None and r["p5"] is None
    _complete(app_module, ids[0])
    login_as(client, "p3")
    lb = client.get(f"/api/matches/{ids[0]}").get_json()["leaderboard"]
    ph = next(e for e in lb if e.get("pendingClaim"))
    assert ph["placement"] == 2 and ph["username"] == "KungFuRaffi"
    assert _qualified(app_module, t["id"]) == {"u:p1"}
    # Support ordnet p5 zu -> p5 bekommt Platz 2, p2s Anspruch fällt weg
    c5 = db_one(app_module, "SELECT id FROM epic_claims WHERE user_id='p5'")["id"]
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/epic-claims/{c5}", json={"decision": "confirm"}).status_code == 200
    assert _placements(app_module, ids[0])["p5"] == 2
    assert db_one(app_module, "SELECT status FROM epic_claims WHERE user_id='p2'")["status"] == "rejected"
    assert _qualified(app_module, t["id"]) == {"u:p1", "u:p5"}


def test_open_qualifier_claim_is_settled_by_the_sp_client(app_module, client):
    t, ids = _claim_game(app_module, client)
    _complete(app_module, ids[0])
    # Im nächsten Spiel läuft bei p2 der SP-Client: Fortnite ist mit "KungFuRaffi" angemeldet -> bestätigt
    h2 = _client_headers(app_module, client, "p2")
    assert _report(client, h2, ids[1], None, session=6, account=_ep(21), name="KungFuRaffi").status_code == 200
    assert db_one(app_module, "SELECT status FROM epic_claims WHERE user_id='p2'")["status"] == "confirmed"
    assert _epic_of(app_module, "p2") == _ep(21)
    assert _qualified(app_module, t["id"]) == {"u:p1", "u:p2"}


def test_open_qualifier_claim_falls_away_when_the_client_sees_another_account(app_module, client):
    t, ids = _claim_game(app_module, client)
    _complete(app_module, ids[0])
    h2 = _client_headers(app_module, client, "p2")
    _report(client, h2, ids[1], None, session=6, account=_ep(77), name="GanzAnders")
    assert db_one(app_module, "SELECT status FROM epic_claims WHERE user_id='p2'")["status"] == "rejected"
    assert _placements(app_module, ids[0])["p3"] == 2
    assert _qualified(app_module, t["id"]) == {"u:p1", "u:p3"}


def test_registration_opens_only_at_the_set_time(app_module, client):
    make_user(app_module, "admin_test_user")
    make_user(app_module, "ro_p")
    link_epic(app_module, "ro_p", "ab" * 16)
    login_as(client, "admin_test_user")
    start = datetime.now(timezone.utc) + timedelta(days=4)
    opens = start - timedelta(hours=48)
    fmt = lambda d: d.strftime("%Y-%m-%d %H:%M:%S")
    r = client.post("/api/admin/matches", json={"startsAt": fmt(start), "teamSize": 1, "maxPlayers": 100, "minPlayers": 1,
                                                "entryFee": 0, "registrationOpensAt": fmt(opens)}).get_json()
    login_as(client, "ro_p")
    m = client.get(f"/api/matches/{r['id']}").get_json()["match"]
    assert m["registrationNotOpen"] is True and m["registrationOpensAt"] == fmt(opens)
    res = client.post(f"/api/matches/{r['id']}/join")
    assert res.status_code == 400 and res.get_json()["code"] == "registration_not_open"
    # Start verschieben: das Anmeldefenster wandert mit (bleibt 48 Std. vorher)
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/matches/{r['id']}/edit", json={"startsAt": fmt(start + timedelta(hours=2))}).status_code == 200
    assert db_one(app_module, "SELECT registration_opens_at FROM scrim_rounds WHERE id=?", r["id"])["registration_opens_at"] == fmt(opens + timedelta(hours=2))
    # Fenster offen -> Beitritt klappt
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET registration_opens_at = ? WHERE id = ?", (fmt(datetime.now(timezone.utc) - timedelta(minutes=1)), r["id"]))
    conn.commit(); conn.close()
    login_as(client, "ro_p")
    assert client.post(f"/api/matches/{r['id']}/join").status_code == 200


def test_postponed_delete_tells_players_it_is_postponed_and_restore_brings_them_back(app_module, client):
    make_user(app_module, "admin_test_user")
    make_user(app_module, "pp1")
    link_epic(app_module, "pp1", "cd" * 16)
    rid = make_round(app_module, entry_fee=0)
    login_as(client, "pp1")
    assert client.post(f"/api/matches/{rid}/join").status_code == 200
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/matches/{rid}/delete", json={"postponed": True}).status_code == 200
    assert db_one(app_module, "SELECT title FROM notifications WHERE user_id='pp1' AND type='round_cancelled'")["title"].endswith("wird verschoben")
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_rounds WHERE id=?", rid)["c"] == 0


def test_admin_recent_users_can_be_paged(app_module, client):
    make_user(app_module, "admin_test_user")
    for i in range(14):
        make_user(app_module, f"ru{i:02d}")
    login_as(client, "admin_test_user")
    stats = client.get("/api/admin/stats").get_json()
    assert len(stats["recent"]) == 10 and stats["recentHasMore"] is True
    page = client.get("/api/admin/recent-users?offset=10&limit=25").get_json()
    assert len(page["users"]) == 5 and page["hasMore"] is False          # 15 Konten insgesamt
    assert len(stats["recent"]) + len(page["users"]) == stats["usersTotal"] == 15


def test_winner_without_kills_is_recognised_when_the_last_opponent_dies_to_the_storm(app_module, client):
    # Solo: a gewinnt ohne einen einzigen Kill -- b fällt Fallschaden zum Opfer, c stirbt zuletzt im Sturm.
    rid = _lobby_round(app_module, {"a": 1, "b": 2, "c": 3})
    parsed = {"ownPlacement": 3, "totalPlayers": 3, "eliminations": _elims([(2, None), (3, None)])}
    assert _apply(app_module, rid, "b", parsed)[0] in ("applied", "nothing_written")
    _roster(app_module, rid, [(_ep(1), "A"), (_ep(2), "B"), (_ep(3), "C")])
    assert _ranks(app_module, rid) == {"a": 1, "c": 2, "b": 3}
    # Leaderboard zeigt "Sturm/Fallschaden" statt "keine Daten"
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_participants SET placement = CASE user_id WHEN 'a' THEN 1 WHEN 'c' THEN 2 ELSE 3 END WHERE round_id = ?", (rid,))
    conn.execute("UPDATE scrim_rounds SET status = 'completed' WHERE id = ?", (rid,))
    conn.commit(); conn.close()
    login_as(client, "a")
    lb = {e["userId"]: e for e in client.get(f"/api/matches/{rid}").get_json()["leaderboard"]}
    assert lb["c"]["eliminatedByEnvironment"] is True and lb["c"]["eliminatedBy"] is None
    assert lb["a"]["eliminatedByEnvironment"] is False


def test_duo_winner_is_recognised_when_the_final_elimination_is_a_storm_death(app_module, client):
    final = _make_format_tournament(app_module, client, "final", 1)
    q = _make_format_tournament(app_module, client, "qualifier", 1, finalId=final["id"], qualifyPerGame=1)
    teams = _duos(app_module, q, ["A", "B"])
    g1 = q["rounds"][0]["id"]
    for name, n in (("A", 10), ("B", 20)):
        for k, u in enumerate(teams[name][1]):
            link_epic(app_module, u, _ep(n + k))
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?", (iso(timedelta(minutes=-30)), g1))
    conn.commit(); conn.close()
    # A10 fällt früh durch B20, A11 überlebt allein ohne Kill; B20 und B21 sterben im Sturm -> Team A gewinnt
    parsed = {"ownPlacement": 2, "totalPlayers": 4, "eliminations": _elims([(10, 20), (20, None), (21, None)])}
    c = app_module.get_db()
    c.execute("UPDATE scrim_rounds SET replay_complete = 1 WHERE id = ?", (g1,))
    c.commit(); c.close()
    _apply(app_module, g1, teams["B"][1][1], parsed)
    _roster(app_module, g1, [(_ep(10), "a1"), (_ep(11), "a2"), (_ep(20), "b1"), (_ep(21), "b2")])
    r = _ranks(app_module, g1)
    assert r[teams["A"][1][0]] == 1 and r[teams["B"][1][0]] == 2



def test_free_duo_teammate_without_epic_still_has_to_confirm(app_module, client):
    rid = make_round(app_module, team_size=2, entry_fee=0, starts_at=iso(timedelta(days=1)))
    make_user(app_module, "fe_owner"); make_user(app_module, "fe_mate")
    link_epic(app_module, "fe_owner", "fe" * 16)
    team_id = _make_duo(app_module, "fe_owner", "fe_mate", "NoEpic")
    login_as(client, "fe_owner")
    assert client.post(f"/api/matches/{rid}/join", json={"teamId": team_id}).status_code == 200
    assert db_one(app_module, "SELECT status FROM scrim_participants WHERE round_id=? AND user_id='fe_mate'", rid)["status"] == "pending"


def test_open_qualifier_overflow_lobby_replays_are_not_uploaded_once_enough_are_kept(app_module, client, monkeypatch):
    monkeypatch.setattr(app_module, "LOBBY_CAPACITY", 1)       # mehr Angemeldete als Plätze -> Überlauf möglich
    app_module.REPLAY_MATCH_MIN_PLAYERS = 1
    players = ["p1", "p2", "p3", "p4", "p5", "p6"]
    t, ids = _live_tournament(app_module, client, players)
    _open_lobby(app_module, t["id"])
    h = {u: _client_headers(app_module, client, u) for u in players}
    for u in ("p1", "p2"):
        _report(client, h[u], ids[0], None, session=5, started_min=-39)
    for u in ("p3", "p4", "p5", "p6"):
        _report(client, h[u], ids[0], None, session=8, started_min=-37)
    need = lambda u, ms: client.post(f"/api/client/matches/{ids[0]}/replay-needed", headers=h[u],
                                     json={"lengthMs": ms}).get_json()["needed"]
    assert need("p3", 600000) is True                      # noch nichts aus Lobby 8 aufgehoben
    for k, u in enumerate(("p3", "p4", "p5")):
        parsed = {"ownPlacement": 4, "totalPlayers": 4, "lengthMs": 600000 + k * 60000,
                  "eliminations": _elims([(6, 3)]), "sessionId": _sid(8)}
        _apply(app_module, ids[0], u, parsed)
    assert need("p6", 600000) is False                     # nicht länger als die aufgehobenen -> sparen
    assert need("p6", 1500000) is True                     # längeres Replay (Matchende) -> doch hochladen
    assert need("p1", 600000) is True                      # Hauptlobby: immer


# ---------------------------------------------------------------------------
# Duo-Anmeldung ohne Team: allein anmelden, Mate in der Runde einladen
# ---------------------------------------------------------------------------
def _solo_into_duo(app_module, client, users, rid=None, **kw):
    if rid is None:
        rid = make_round(app_module, team_size=2, entry_fee=0, starts_at=iso(timedelta(days=1)), **kw)
    for i, u in enumerate(users):
        make_user(app_module, u, username=u.capitalize())
        link_epic(app_module, u, f"{i + 1:02d}" * 16)
    return rid


def _invite_id(app_module, invitee):
    return db_one(app_module, "SELECT id FROM round_team_invites WHERE invitee_id=? AND status='pending'", invitee)["id"]


def test_duo_signup_alone_then_invite_mate_who_accepts(app_module, client):
    rid = _solo_into_duo(app_module, client, ["anna", "ben"])
    login_as(client, "anna")
    res = client.post(f"/api/matches/{rid}/join", json={})
    assert res.status_code == 200, res.get_json()
    team_id = res.get_json()["teamId"]
    assert client.get("/api/teams").get_json()["teams"] == []                 # Runden-Team nicht im Profil
    m = client.get(f"/api/matches/{rid}").get_json()["match"]
    assert m["myTeam"]["complete"] is False and m["teamInvites"]["roundTeam"] is True
    assert client.post(f"/api/matches/{rid}/team-invite", json={"userId": "ben"}).status_code == 200
    assert client.post(f"/api/matches/{rid}/team-invite", json={"userId": "ben"}).status_code == 400   # doppelt
    login_as(client, "ben")
    inv = client.get(f"/api/matches/{rid}").get_json()["match"]["teamInvites"]["incoming"]
    assert len(inv) == 1 and inv[0]["from"] == "Anna"
    assert client.post(f"/api/matches/{rid}/team-invites/{inv[0]['id']}/accept").status_code == 200
    rows = {r: db_one(app_module, "SELECT team_id, status FROM scrim_participants WHERE round_id=? AND user_id=?", rid, r) for r in ("anna", "ben")}
    assert rows["anna"]["team_id"] == rows["ben"]["team_id"] == team_id and rows["ben"]["status"] == "accepted"
    assert db_one(app_module, "SELECT name FROM teams WHERE id=?", team_id)["name"] == "Anna & Ben"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='anna' AND type='match_joined'")["c"] == 1
    login_as(client, "anna")
    assert client.get(f"/api/matches/{rid}").get_json()["match"]["myTeam"]["complete"] is True


def test_duo_mate_already_signed_up_alone_switches_into_the_inviting_team(app_module, client):
    rid = _solo_into_duo(app_module, client, ["anna", "ben", "cem"])
    for u in ("anna", "ben"):
        login_as(client, u)
        assert client.post(f"/api/matches/{rid}/join", json={}).status_code == 200
    # Ben hatte seinerseits schon Cem eingeladen
    assert client.post(f"/api/matches/{rid}/team-invite", json={"userId": "cem"}).status_code == 200
    login_as(client, "anna")
    # Ben ist schon allein angemeldet: er landet sofort in Annas Team, ohne extra Annehmen
    res = client.post(f"/api/matches/{rid}/team-invite", json={"userId": "ben"})
    assert res.status_code == 200 and res.get_json()["autoJoined"] is True
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='ben' AND type='match_joined'")["c"] == 1
    assert db_one(app_module, "SELECT status FROM round_team_invites WHERE invitee_id='ben'")["status"] == "accepted"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=?", rid)["c"] == 2
    assert db_one(app_module, "SELECT COUNT(DISTINCT team_id) AS c FROM scrim_participants WHERE round_id=?", rid)["c"] == 1
    # Bens alte Einladung an Cem ist mit seinem Einzel-Team verfallen
    assert db_one(app_module, "SELECT status FROM round_team_invites WHERE invitee_id='cem'")["status"] == "cancelled"


def test_duo_invite_rules_full_team_other_team_epic_and_start(app_module, client):
    rid = _solo_into_duo(app_module, client, ["anna", "ben", "cem", "dora"])
    make_user(app_module, "noepic", username="Noepic")
    login_as(client, "anna"); client.post(f"/api/matches/{rid}/join", json={})
    client.post(f"/api/matches/{rid}/team-invite", json={"userId": "ben"})
    assert client.post(f"/api/matches/{rid}/team-invite", json={"userId": "cem"}).status_code == 400   # Platz schon "eingeladen"
    login_as(client, "ben"); client.post(f"/api/matches/{rid}/team-invites/{_invite_id(app_module, 'ben')}/accept")
    # Cem + Dora bilden ein Team; Dora ist dann für Anna nicht mehr einladbar
    login_as(client, "cem"); client.post(f"/api/matches/{rid}/join", json={})
    client.post(f"/api/matches/{rid}/team-invite", json={"userId": "dora"})
    login_as(client, "dora"); client.post(f"/api/matches/{rid}/team-invites/{_invite_id(app_module, 'dora')}/accept")
    login_as(client, "cem")
    assert client.post(f"/api/matches/{rid}/team-invite", json={"userId": "anna"}).status_code == 400   # Team voll
    # Ohne Epic-Konto: Einladung geht, Annehmen erst nach Verknüpfen
    login_as(client, "dora"); client.post(f"/api/matches/{rid}/team-leave", json={})
    login_as(client, "cem")
    assert client.post(f"/api/matches/{rid}/team-invite", json={"userId": "noepic"}).status_code == 200
    login_as(client, "noepic")
    res = client.post(f"/api/matches/{rid}/team-invites/{_invite_id(app_module, 'noepic')}/accept")
    assert res.status_code == 400 and res.get_json()["code"] == "epic_not_linked"
    # Nach dem Start: nichts mehr ändern
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?", (iso(timedelta(minutes=-1)), rid))
    conn.commit(); conn.close()
    link_epic(app_module, "noepic", "ee" * 16)
    inv = db_one(app_module, "SELECT id FROM round_team_invites WHERE invitee_id='noepic'")["id"]
    # beim Start: Cem allein -> abgemeldet, seine offene Einladung ist verfallen
    assert client.post(f"/api/matches/{rid}/team-invites/{inv}/accept").status_code == 404
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=? AND user_id='cem'", rid)["c"] == 0
    login_as(client, "anna")
    assert client.post(f"/api/matches/{rid}/team-leave", json={}).status_code == 400


def test_duo_leave_kick_and_captain_handover(app_module, client):
    rid = _solo_into_duo(app_module, client, ["anna", "ben"])
    login_as(client, "anna"); client.post(f"/api/matches/{rid}/join", json={})
    client.post(f"/api/matches/{rid}/team-invite", json={"userId": "ben"})
    login_as(client, "ben"); client.post(f"/api/matches/{rid}/team-invites/{_invite_id(app_module, 'ben')}/accept")
    team_id = db_one(app_module, "SELECT team_id FROM scrim_participants WHERE round_id=? AND user_id='ben'", rid)["team_id"]
    login_as(client, "ben")
    assert client.post(f"/api/matches/{rid}/team-leave", json={"userId": "anna"}).status_code == 403    # nur Captain
    # Captain Anna geht -> Ben wird Captain und bleibt angemeldet
    login_as(client, "anna")
    assert client.post(f"/api/matches/{rid}/team-leave", json={}).status_code == 200
    assert db_one(app_module, "SELECT owner_id, name FROM teams WHERE id=?", team_id)["owner_id"] == "ben"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=?", rid)["c"] == 1
    # Letzter geht -> Runden-Team verschwindet
    login_as(client, "ben")
    assert client.post(f"/api/matches/{rid}/team-leave", json={}).status_code == 200
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM teams WHERE id=?", team_id)["c"] == 0


def test_duo_round_team_counts_for_all_tournament_games_and_search_finds_epic_name(app_module, client):
    q = _make_format_tournament(app_module, client, "qualifier", 3, qualifyPerGame=1)
    ids = [r["id"] for r in sorted(q["rounds"], key=lambda r: r["gameNo"])]
    _solo_into_duo(app_module, client, ["anna", "ben"], rid=ids[0])
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE epic_connections SET display_name = 'BenTheSniper' WHERE user_id = 'ben'")
    conn.commit(); conn.close()
    login_as(client, "anna")
    assert client.post(f"/api/matches/{ids[0]}/join", json={}).status_code == 200
    found = client.get("/api/players/search?q=sniper").get_json()["players"]
    assert [p["id"] for p in found] == ["ben"] and found[0]["epicName"] == "BenTheSniper"
    client.post(f"/api/matches/{ids[1]}/team-invite", json={"userId": "ben"})           # von Spiel 2 aus: gilt für Spiel 1
    login_as(client, "ben")
    assert client.post(f"/api/matches/{ids[2]}/team-invites/{_invite_id(app_module, 'ben')}/accept").status_code == 200
    for g in ids:
        assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=? AND status='accepted'", g)["c"] == 2


def test_duo_signed_up_alone_gets_a_mate_reminder(app_module, client):
    rid = make_round(app_module, team_size=2, entry_fee=0, starts_at=iso(timedelta(days=1)))
    _solo_into_duo(app_module, client, ["anna"], rid=rid)
    login_as(client, "anna")
    assert client.post(f"/api/matches/{rid}/join", json={}).status_code == 200
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?", (iso(timedelta(minutes=29)), rid))
    conn.commit(); conn.close()
    app_module._last_reminder_check = None
    c = app_module.get_db(); app_module.send_round_reminders_if_needed(c); c.close()
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='anna' AND title LIKE '%Mate fehlt noch'")["c"] == 1


def test_invite_suggestions_are_former_teammates(app_module, client):
    rid = _solo_into_duo(app_module, client, ["anna", "ben"])
    login_as(client, "anna"); client.post(f"/api/matches/{rid}/join", json={})
    client.post(f"/api/matches/{rid}/team-invite", json={"userId": "ben"})
    login_as(client, "ben"); client.post(f"/api/matches/{rid}/team-invites/{_invite_id(app_module, 'ben')}/accept")
    login_as(client, "anna")
    assert [p["id"] for p in client.get("/api/players/mates").get_json()["players"]] == ["ben"]


# ---------------------------------------------------------------------------
# Duo: Ein Replay, das bis zum Matchende läuft (Hochlader schaut nach dem eigenen
# Ausscheiden zu), wertet ALLE Teams -- aber nur, wenn das eindeutig belegt ist.
# ---------------------------------------------------------------------------
_THREE_DUOS = {"T1": ("a", 1, "b", 2), "T2": ("c", 3, "d", 4), "T3": ("e", 5, "f", 6)}


def _replay_done(app_module, rid):
    return db_one(app_module, "SELECT replay_complete FROM scrim_rounds WHERE id=?", rid)["replay_complete"]


def test_duo_spectator_replay_to_the_end_ranks_every_team(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    # e (T3, Platz 3) schaut bis zum Schluss zu: T3 raus, dann T2 raus durch a und b -> T1 gewinnt
    parsed = {"ownPlacement": 3, "totalPlayers": 6, "eliminations": [
        _ev(5, 3, 50), _ev(6, 4, 60), _ev(3, 1, 300), _ev(4, 2, 310)]}
    assert _apply(app_module, rid, "e", parsed)[0] == "applied"
    assert _replay_done(app_module, rid) == 1
    r = _ranks(app_module, rid)
    assert (r["a"], r["b"], r["c"], r["d"], r["e"], r["f"]) == (1, 1, 2, 2, 3, 3)


def test_duo_spectator_replay_counts_even_if_the_winning_mate_has_no_kill(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    # b (T1) macht keinen Kill und scheidet nie aus -> 2 Lebende = a + b
    parsed = {"ownPlacement": 3, "totalPlayers": 6, "eliminations": [
        _ev(5, 3, 50), _ev(6, 4, 60), _ev(3, 1, 300), _ev(4, 1, 310)]}
    assert _apply(app_module, rid, "e", parsed)[0] == "applied"
    r = _ranks(app_module, rid)
    assert (r["a"], r["b"], r["c"], r["d"], r["e"], r["f"]) == (1, 1, 2, 2, 3, 3)


def test_duo_replay_ending_before_the_match_end_ranks_only_the_uploader_team(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    # e verlässt nach dem eigenen Ausscheiden: T1 und T2 leben noch (4 Spieler)
    parsed = {"ownPlacement": 3, "totalPlayers": 6, "eliminations": [_ev(5, 3, 50), _ev(6, 1, 60)]}
    assert _apply(app_module, rid, "e", parsed)[0] == "applied"
    assert _replay_done(app_module, rid) == 0
    r = _ranks(app_module, rid)
    assert (r["e"], r["f"]) == (3, 3)                       # gilt für beide Mates
    assert all(r[u] is None for u in "abcd")


def test_duo_replay_is_not_complete_when_another_team_may_still_live(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    # 2 Lebende: a (Kill) und -- b ODER d? d schied nie aus, sein Mate c war in der Lobby
    parsed = {"ownPlacement": 3, "totalPlayers": 6, "eliminations": [
        _ev(5, 3, 50), _ev(6, 1, 60), _ev(2, 3, 200), _ev(3, 1, 300)]}
    assert _apply(app_module, rid, "e", parsed)[0] == "applied"
    assert _replay_done(app_module, rid) == 0
    assert _ranks(app_module, rid)["a"] is None


def test_duo_replay_with_a_revived_player_of_another_team_is_not_complete(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    # c (T2) stirbt bei 100, wird wiederbelebt und macht bei 200 einen Kill -> T2 lebt
    parsed = {"ownPlacement": 3, "totalPlayers": 6, "eliminations": [
        _ev(3, 1, 100), _ev(5, 3, 200), _ev(6, 1, 210), _ev(4, 1, 300)]}
    assert _apply(app_module, rid, "e", parsed)[0] == "applied"
    assert _replay_done(app_module, rid) == 0


def test_duo_proven_winners_fill_every_alive_slot_even_with_a_solo_playing_team(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    # T2 spielte nur mit c (d nie erschienen); am Ende leben genau a und b, beide mit Kill
    parsed = {"ownPlacement": 3, "totalPlayers": 5, "eliminations": [
        _ev(5, 3, 50), _ev(6, 1, 60), _ev(3, 2, 300)]}
    assert _apply(app_module, rid, "e", parsed)[0] == "applied"
    assert _replay_done(app_module, rid) == 1
    r = _ranks(app_module, rid)
    # T2 spielte allein (d kam nicht rein) -> zählt trotzdem (angemeldetes Duo, kein Fremder im Team)
    assert (r["a"], r["b"], r["c"], r["d"], r["e"], r["f"]) == (1, 1, 2, 2, 3, 3)


# ---------------------------------------------------------------------------
# Duo: Allein spielt niemand -- ohne vollständiges Team kein Code, beim Start Abmeldung
# ---------------------------------------------------------------------------
def _start_now(app_module, rid):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ?, match_code = 'K', match_code_set_at = ? WHERE id = ? OR tournament_id = "
                 "(SELECT tournament_id FROM scrim_rounds WHERE id = ?)", (iso(timedelta(seconds=-5)), iso(timedelta(minutes=-3)), rid, rid))
    conn.commit()
    conn.close()


def test_duo_player_whose_mate_left_gets_no_code_and_is_unregistered_at_start(app_module, client):
    rid = make_round(app_module, team_size=2, entry_fee=2, min_players=1, starts_at=iso(timedelta(days=1)))
    _solo_into_duo(app_module, client, ["anna", "ben", "cem", "dora"], rid=rid)
    for u in ("anna", "ben", "cem", "dora"):
        add_credits(app_module, u, 10)
    # Anna + Ben vollständig; Cem + Dora vollständig, dann verlässt Dora das Team
    for owner, mate in (("anna", "ben"), ("cem", "dora")):
        login_as(client, owner)
        assert client.post(f"/api/matches/{rid}/join", json={}).status_code == 200
        assert client.post(f"/api/matches/{rid}/team-invite", json={"userId": mate}).status_code == 200
        login_as(client, mate)
        assert client.post(f"/api/matches/{rid}/team-invites/{_invite_id(app_module, mate)}/accept").status_code == 200
    login_as(client, "dora")
    assert client.post(f"/api/matches/{rid}/team-leave").status_code == 200
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=? AND user_id='dora'", rid)["c"] == 0
    assert db_one(app_module, "SELECT credits FROM users WHERE id='dora'")["credits"] == 10       # Dora: Gebühr zurück
    # Cem bleibt angemeldet, sieht aber keinen Code, solange er allein ist
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ?, match_code = 'K', match_code_set_at = ? WHERE id = ?",
                 (iso(timedelta(minutes=1)), iso(timedelta(minutes=-3)), rid))
    conn.commit()
    conn.close()
    login_as(client, "cem")
    m = client.get(f"/api/matches/{rid}").get_json()["match"]
    assert m["matchCodeTeamIncomplete"] is True and m["matchCode"] is None
    login_as(client, "anna")
    assert client.get(f"/api/matches/{rid}").get_json()["match"]["matchCode"] == "K"
    # Start: Cem wird abgemeldet (Gebühr zurück, Hinweis), Anna + Ben bleiben
    _start_now(app_module, rid)
    client.get("/api/matches")
    left = {r["user_id"] for r in all_rows(app_module, "SELECT user_id FROM scrim_participants WHERE round_id=?", rid)}
    assert left == {"anna", "ben"}
    assert db_one(app_module, "SELECT credits FROM users WHERE id='cem'")["credits"] == 10
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='cem' AND title LIKE '%Team unvollständig%'")["c"] == 1
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM team_members tm JOIN teams t ON t.id = tm.team_id WHERE tm.user_id='cem'")["c"] == 0
    # läuft nur einmal: ein später (z. B. vom Admin) Hinzugefügter fliegt nicht wieder raus
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'cem', 'accepted', 0)", (rid,))
    conn.commit()
    conn.close()
    client.get("/api/matches")
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=? AND user_id='cem'", rid)["c"] == 1


def test_duo_tournament_keeps_incomplete_team_registered_without_code(app_module, client):
    login_as(client, "admin_test_user")
    rid = client.post("/api/admin/matches", json=dict(
        startsAt=iso(timedelta(days=2)), teamSize=2, maxPlayers=100, minPlayers=1, entryFee=0, title="Duo Cup")).get_json()["id"]
    t = client.post(f"/api/admin/matches/{rid}/make-tournament", json={"games": 2, "intervalMinutes": 35}).get_json()["tournament"]
    ids = [r["id"] for r in t["rounds"]]
    _solo_into_duo(app_module, client, ["anna", "ben", "cem"], rid=rid)
    login_as(client, "anna")
    assert client.post(f"/api/matches/{rid}/join", json={}).status_code == 200
    assert client.post(f"/api/matches/{rid}/team-invite", json={"userId": "ben"}).status_code == 200
    login_as(client, "ben")
    assert client.post(f"/api/matches/{rid}/team-invites/{_invite_id(app_module, 'ben')}/accept").status_code == 200
    login_as(client, "cem")
    assert client.post(f"/api/matches/{rid}/join", json={}).status_code == 200
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ?, match_code = 'K', match_code_set_at = ? WHERE id = ?",
                 (iso(timedelta(seconds=-5)), iso(timedelta(minutes=-3)), ids[0]))
    conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?", (iso(timedelta(minutes=30)), ids[1]))
    conn.commit()
    conn.close()
    client.get("/api/matches")
    for gid in ids:                                    # niemand fliegt raus
        users = {r["user_id"] for r in all_rows(app_module, "SELECT user_id FROM scrim_participants WHERE round_id=?", gid)}
        assert users == {"anna", "ben", "cem"}
    login_as(client, "cem")
    m = client.get(f"/api/matches/{ids[0]}").get_json()["match"]
    assert m["matchCodeTeamIncomplete"] is True and m["matchCode"] is None
    login_as(client, "anna")
    assert client.get(f"/api/matches/{ids[0]}").get_json()["match"]["matchCode"] == "K"


def _running_open_qualifier(app_module, client, players):
    """Offener Duo-Qualifier mit 3 Spielen: Spiel 1 ist gewertet, Spiel 2 läuft, Spiel 3 kommt."""
    q = _make_format_tournament(app_module, client, "qualifier", 3, team_size=2, qualifyPerGame=1)
    g = [r["id"] for r in q["rounds"]]
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/tournaments/{q['id']}", json={"openLobby": True}).status_code == 200
    _solo_into_duo(app_module, client, players, rid=g[0])
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET entry_fee = 0 WHERE tournament_id = ?", (q["id"],))
    for gid, off in zip(g, (-80, -10, 25)):
        code = f"K{gid}" if off < 0 else None          # Spiel 3 hat noch keinen Code
        conn.execute("UPDATE scrim_rounds SET starts_at = ?, match_code = ?, match_code_set_at = ? WHERE id = ?",
                     (iso(timedelta(minutes=off)), code, iso(timedelta(minutes=off - 2)) if code else None, gid))
    conn.execute("UPDATE scrim_rounds SET status = 'completed' WHERE id = ?", (g[0],))
    conn.commit()
    conn.close()
    return q, g


def test_open_qualifier_late_signup_and_mate_during_the_tournament(app_module, client):
    q, g = _running_open_qualifier(app_module, client, ["lena", "mo"])
    # Lena meldet sich an, während Spiel 2 läuft (Spiel 1 ist schon gewertet)
    login_as(client, "lena")
    card = client.get(f"/api/matches/{g[1]}").get_json()["match"]["tournament"]
    assert card["started"] is True and card["lateEntry"] is True
    res = client.post(f"/api/matches/{g[1]}/join", json={})
    assert res.status_code == 200, res.get_json()
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=? AND user_id='lena'", g[2])["c"] == 1
    m = client.get(f"/api/matches/{g[2]}").get_json()["match"]
    assert m["matchCodeTeamIncomplete"] is True                  # allein: kein Code
    # Mate einladen und annehmen -- mitten im Turnier
    assert client.post(f"/api/matches/{g[1]}/team-invite", json={"userId": "mo"}).status_code == 200
    login_as(client, "mo")
    res = client.post(f"/api/matches/{g[0]}/team-invites/{_invite_id(app_module, 'mo')}/accept")
    assert res.status_code == 200, res.get_json()
    for gid in g[1:]:
        assert db_one(app_module, "SELECT COUNT(DISTINCT team_id) AS t, COUNT(*) AS c FROM scrim_participants WHERE round_id=?", gid)["c"] == 2
    # jetzt vollständig: Code fürs nächste Spiel, das noch kommt
    login_as(client, "lena")
    m = client.get(f"/api/matches/{g[2]}").get_json()["match"]
    assert not m.get("matchCodeTeamIncomplete")
    # Abmelden/Team verlassen bleibt ab dem Start gesperrt
    assert client.post(f"/api/matches/{g[0]}/team-leave", json={}).status_code == 400


def test_late_signup_only_for_open_qualifiers_and_before_the_last_game(app_module, client):
    q, g = _running_open_qualifier(app_module, client, ["lena"])
    conn = sqlite3.connect(app_module.DB_PATH)
    # Code fürs letzte Spiel kam vor 2 Min.: Nachzügler dürfen noch rein (Lobby-Beitritt)
    conn.execute("UPDATE scrim_rounds SET starts_at = ?, match_code = 'K3', match_code_set_at = ? WHERE id = ?",
                 (iso(timedelta(minutes=-1)), iso(timedelta(minutes=-2)), g[2]))
    conn.commit()
    with app_module.app.app_context():
        c2 = app_module.get_db()
        assert app_module.late_entry_open(c2, c2.execute("SELECT * FROM scrim_rounds WHERE id = ?", (g[2],)).fetchone())
        c2.close()
    # ... aber 6 Min. nach dem Code nicht mehr
    conn.execute("UPDATE scrim_rounds SET match_code_set_at = ? WHERE id = ?", (iso(timedelta(minutes=-6)), g[2]))
    conn.commit(); conn.close()
    login_as(client, "lena")
    assert client.post(f"/api/matches/{g[2]}/join", json={}).status_code in (400, 404)    # letztes Spiel läuft schon
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/tournaments/{q['id']}", json={"openLobby": False}).status_code == 200
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?", (iso(timedelta(minutes=40)), g[2]))
    conn.commit(); conn.close()
    login_as(client, "lena")
    assert client.post(f"/api/matches/{g[1]}/join", json={}).status_code == 400            # normales Turnier: nach Start zu


def test_duo_that_lost_and_never_had_its_second_member_in_the_lobby_is_not_ranked(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    # Vollständiges Replay (Sieger a lädt hoch): b und a gewinnen; T2 komplett; von T3 nur e (f nie da)
    parsed = {"ownPlacement": 1, "totalPlayers": 5, "eliminations": [
        _ev(5, 3, 50), _ev(3, 1, 200), _ev(4, 2, 210)]}
    assert _apply(app_module, rid, "a", parsed)[0] == "applied"
    r = _ranks(app_module, rid)
    assert (r["a"], r["b"], r["c"], r["d"]) == (1, 1, 2, 2)
    # e spielte allein (f nie da) -- angemeldetes Duo, kein Fremder dabei -> wird gewertet
    assert (r["e"], r["f"]) == (3, 3)
    # Laut Lobby-Liste war aber ein nicht angemeldeter Spieler (99) mit e im Team -> nicht gewertet
    conn = sqlite3.connect(app_module.DB_PATH)
    for e, pl in ((5, 3), (99, 3), (1, 1), (2, 1), (3, 2), (4, 2)):
        conn.execute("INSERT INTO round_lobby_players (round_id, epic_id, name, source, seen_at, place) "
                     "VALUES (?, ?, 'x', 'replay', ?, ?)", (rid, _ep(e), iso(timedelta(0)), pl))
    conn.commit(); conn.close()
    r = _ranks(app_module, rid)
    assert (r["e"], r["f"]) == (None, None)

def all_rows(app_module, query, *args):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(query, args).fetchall()
    conn.close()
    return rows


def add_credits(app_module, uid, n):
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE users SET credits = credits + ? WHERE id = ?", (n, uid))
    conn.commit()
    conn.close()


def test_giftcards_from_10_euros_except_nintendo(app_module, client):
    make_user(app_module, "gc10", credits=11)
    link_epic(app_module, "gc10", "c9" + "0" * 30, verified=True)
    login_as(client, "gc10")
    cards = {c["key"]: c for c in client.get("/api/payout/options").get_json()["giftCards"]}
    assert all(10 in cards[k]["values"] for k in ("playstation", "xbox", "steam", "googleplay", "apple"))
    assert min(cards["nintendo"]["values"]) == 15
    assert client.post("/api/payout/request", json={"amountCents": 1000, "method": "giftcard", "giftBrand": "nintendo"}).status_code == 400
    res = client.post("/api/payout/request", json={"amountCents": 1000, "method": "giftcard", "giftBrand": "xbox"})
    assert res.status_code == 200 and res.get_json()["credits"] == 0


# ---------------------------------------------------------------------------
# Offener Qualifier: Überlauf-Lobbys gibt es nur, wenn mehr Code-Inhaber als Plätze da sind
# ---------------------------------------------------------------------------
def test_open_qualifier_with_one_lobby_counts_manual_replays_and_client_reports(app_module, client):
    app_module.REPLAY_MATCH_MIN_PLAYERS = 1
    players = ["p1", "p2", "p3", "p4"]
    t, ids = _live_tournament(app_module, client, players)
    _open_lobby(app_module, t["id"])
    c = app_module.get_db()
    g1 = c.execute("SELECT * FROM scrim_rounds WHERE id = ?", (ids[0],)).fetchone()
    assert app_module.overflow_possible(c, g1) is False          # 4 Angemeldete passen in eine Lobby
    c.close()
    # Web-Upload ohne Lobby-Kennung, noch kein Client-Replay da -> wird trotzdem gewertet
    blind = {"ownPlacement": 4, "totalPlayers": 4, "eliminations": _elims([(4, 1)])}
    assert _apply(app_module, ids[0], "p4", blind)[0] == "applied"
    assert _ranks(app_module, ids[0])["p4"] == 4
    # Client-Meldung ohne Kennung (alter Client) zählt auch
    h = _client_headers(app_module, client, "p3")
    now = datetime.now(timezone.utc)
    res = client.post(f"/api/client/matches/{ids[0]}/report", headers=h,
                      json={"placement": 3, "matchStartedAt": (now - timedelta(minutes=38)).isoformat(), "sentAt": now.isoformat()})
    assert res.status_code == 200 and res.get_json().get("counted") is not False


def test_open_qualifier_above_capacity_with_one_seen_lobby_takes_it_as_main_lobby(app_module, client, monkeypatch):
    # Regel: gibt es im Code nur eine Lobby, ist sie die Hauptlobby -- auch wenn mehr
    # Angemeldete als Plätze den Code haben. Der Admin kann trotzdem manuell festlegen.
    monkeypatch.setattr(app_module, "LOBBY_CAPACITY", 3)
    app_module.REPLAY_MATCH_MIN_PLAYERS = 1
    players = ["p1", "p2", "p3", "p4"]
    t, ids = _live_tournament(app_module, client, players)
    _open_lobby(app_module, t["id"])
    h = {u: _client_headers(app_module, client, u) for u in ("p3", "p4")}
    for u in ("p3", "p4"):
        _report(client, h[u], ids[0], None, session=8, started_min=-37)
    c = app_module.get_db()
    g1 = c.execute("SELECT * FROM scrim_rounds WHERE id = ?", (ids[0],)).fetchone()
    assert app_module.overflow_possible(c, g1) is True
    assert app_module.lobby_confirm_needed(c, g1) is False
    assert app_module.resolve_event_sessions(c, g1)[ids[0]] == _sid(8)
    c.close()
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE type='lobby_confirm'")["c"] == 0
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/matches/{ids[0]}/main-lobby", json={"sessionId": _sid(8)}).status_code == 200
    c = app_module.get_db()
    g1 = c.execute("SELECT * FROM scrim_rounds WHERE id = ?", (ids[0],)).fetchone()
    assert app_module.lobby_confirm_needed(c, g1) is False and g1["lobby_session_id"] == _sid(8)
    c.close()


def test_duo_partial_replay_shows_the_real_placement_and_qualifies_nobody_above_a_gap(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    # Nur T3 (Platz 20 von 50 Teams) hat ein Replay, verlässt das Match sofort
    parsed = {"ownPlacement": 20, "totalPlayers": 100, "eliminations": [_ev(5, 3, 50), _ev(6, 4, 60)]}
    assert _apply(app_module, rid, "e", parsed)[0] == "applied"
    r = _ranks(app_module, rid)
    assert (r["e"], r["f"]) == (20, 20)                 # Platz 20 -- nicht "Erster", nur weil sonst keiner bekannt ist
    assert all(r[u] is None for u in "abcd")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET finished_at = ?, starts_at = ?, match_code = COALESCE(match_code, 'K'), match_code_set_at = ? WHERE id = ?", (iso(timedelta(hours=-1)), iso(timedelta(hours=-2)), iso(timedelta(hours=-2)), rid))
    conn.commit(); conn.close()
    login_as(client, "e")
    client.get("/api/matches")
    assert db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", rid)["status"] == "completed"
    lb = client.get(f"/api/matches/{rid}").get_json()["leaderboard"]
    mine = {e["userId"]: e for e in lb}
    assert mine["e"]["placement"] == 20 and mine["f"]["placement"] == 20
    assert lb[0]["userId"] in ("e", "f")                 # steht oben, aber mit Platz 20



def test_short_replay_of_an_early_eliminated_player_counts_in_a_big_lobby(app_module, client):
    users = {f"s{i}": i + 1 for i in range(30)}
    rid = _lobby_round(app_module, users)
    # s0 scheidet als Dritter aus und verlässt sofort: nur 3 Eliminierungen, alle Angemeldete
    parsed = {"ownPlacement": 28, "totalPlayers": 30, "eliminations": _elims([(30, 5), (29, 6), (1, 7)])}
    assert _apply(app_module, rid, "s0", parsed)[0] == "applied"
    assert _ranks(app_module, rid)["s0"] == 28
    # Ein Pub-Match mit lauter Fremden bleibt abgelehnt
    pub = {"ownPlacement": 50, "totalPlayers": 100, "eliminations": _elims([(201, 202), (203, 204), (2, 205)])}
    assert _apply(app_module, rid, "s1", pub)[0] == "no_match_found"


def test_duo_whose_registered_mate_was_in_another_match_does_not_count(app_module, client):
    # a ist mit b angemeldet, spielt aber mit einem nicht angemeldeten Freund: a's Client meldet
    # die gewertete Lobby, b's Client gleichzeitig ein anderes Match. (Ohne Freund -- b kam nur
    # nicht rein -- würde a gewertet.)
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    conn = sqlite3.connect(app_module.DB_PATH)
    started = iso(timedelta(minutes=-9))
    for uid, sess in (("a", "main"), ("c", "main"), ("d", "main"), ("e", "main"), ("f", "main"), ("b", "other")):
        conn.execute("INSERT INTO client_match_sessions (event_key, user_id, session_id, playlist, started_at) "
                     "VALUES (?, ?, ?, NULL, ?)", (f"r{rid}", uid, _sid(1 if sess == "main" else 2), started))
    # a's eigenes Replay hätte Platz 3 ergeben, c/d Platz 1, e/f Platz 2
    for uid, pl in (("a", 3), ("b", 3), ("c", 1), ("d", 1), ("e", 2), ("f", 2)):
        conn.execute("UPDATE scrim_participants SET replay_placement = ? WHERE round_id = ? AND user_id = ?", (pl, rid, uid))
    conn.commit(); conn.close()
    r = _ranks(app_module, rid)
    # Ohne Lobby-Liste ist nicht feststellbar, ob a allein oder mit jemand anderem spielte -> zählt
    assert (r["a"], r["b"]) == (3, 3)
    # Lobby-Liste: a war mit einem nicht angemeldeten Freund (77) im Team -> nicht gewertet
    conn = sqlite3.connect(app_module.DB_PATH)
    for e, pl in ((1, 3), (77, 3), (3, 1), (4, 1), (5, 2), (6, 2)):
        conn.execute("INSERT INTO round_lobby_players (round_id, epic_id, name, source, seen_at, place) "
                     "VALUES (?, ?, 'x', 'replay', ?, ?)", (rid, _ep(e), iso(timedelta(0)), pl))
    conn.commit(); conn.close()
    r = _ranks(app_module, rid)
    assert (r["a"], r["b"]) == (None, None)
    assert (r["c"], r["e"]) == (1, 2)
    c = app_module.get_db()
    rr = c.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone()
    assert app_module.placement_issues(c, rr, {"a", "b"}) == {"a": "mate_missing", "b": "mate_missing"}
    c.close()
    # der Spieler sieht den Grund schon während der Runde
    login_as(client, "a")
    res = client.get(f"/api/matches/{rid}").get_json()["match"]["myResult"]
    assert res["issue"] == "mate_missing" and "beide angemeldeten Spieler" in res["issueText"]


def test_duo_with_a_name_only_member_is_not_excluded_for_a_missing_mate(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE epic_connections SET epic_account_id = 'pending-f', verified_at = NULL WHERE user_id = 'f'")
    conn.commit(); conn.close()
    # Vollständiges Replay: f kommt mit seiner (noch unbekannten) ID nicht vor -- das darf T3 nicht kosten
    parsed = {"ownPlacement": 1, "totalPlayers": 6, "eliminations": [
        _ev(5, 3, 50), _ev(77, 4, 55), _ev(3, 1, 200), _ev(4, 2, 210)]}
    assert _apply(app_module, rid, "a", parsed)[0] == "applied"
    c = app_module.get_db()
    rr = c.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone()
    assert app_module.lineup_excluded_teams(c, rr) == set()
    c.close()
    r = _ranks(app_module, rid)
    assert (r["a"], r["c"], r["e"]) == (1, 2, 3)


def test_manual_upload_result_is_shown_to_the_uploader(app_module, client):
    make_user(app_module, "mu1")
    make_user(app_module, "mu2")
    conn = sqlite3.connect(app_module.DB_PATH)
    rid = make_round(app_module)
    cur = conn.execute("INSERT INTO manual_replay_uploads (round_id, user_id, original_filename, stored_path, status, detail) "
                       "VALUES (?, 'mu1', 'a.replay', 'x/a.replay', 'no_match_found', 'Keiner der anderen angemeldeten Teilnehmer ...')", (rid,))
    uid = cur.lastrowid
    conn.commit(); conn.close()
    login_as(client, "mu1")
    r = client.get(f"/api/matches/{rid}/replay-uploads/{uid}").get_json()
    assert r["done"] is True and r["ok"] is False and r["text"].startswith("Nicht übernommen: Keiner der anderen")
    login_as(client, "mu2")                                   # fremder Upload: nicht sichtbar
    assert client.get(f"/api/matches/{rid}/replay-uploads/{uid}").status_code == 404


def test_incomplete_team_sees_why_it_was_not_scored(app_module, client):
    rid = make_round(app_module, team_size=2, entry_fee=0, starts_at=iso(timedelta(days=1)))
    _solo_into_duo(app_module, client, ["sola"], rid=rid)
    login_as(client, "sola")
    assert client.post(f"/api/matches/{rid}/join", json={}).status_code == 200
    c = app_module.get_db()
    rr = c.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone()
    assert app_module.placement_issues(c, rr, {"sola"}) == {"sola": "team_incomplete"}
    c.close()


def test_admin_can_make_a_round_free_after_signups_and_refunds_the_fee(app_module, client):
    rid = make_round(app_module, entry_fee=2, starts_at=iso(timedelta(days=3)))
    make_user(app_module, "fr_paid", credits=5)
    make_user(app_module, "fr_free", credits=0)
    for u in ("fr_paid", "fr_free"):
        link_epic(app_module, u, ("a1" if u == "fr_paid" else "b2") * 16)
        login_as(client, u)
        assert client.post(f"/api/matches/{rid}/join").status_code == 200
    assert db_one(app_module, "SELECT credits FROM users WHERE id='fr_paid'")["credits"] == 3
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/matches/{rid}/edit", json={"entryFee": 3}).status_code == 400   # erhöhen: nein
    res = client.post(f"/api/admin/matches/{rid}/edit", json={"entryFee": 0})
    assert res.status_code == 200, res.get_json()
    assert db_one(app_module, "SELECT entry_fee FROM scrim_rounds WHERE id=?", rid)["entry_fee"] == 0
    assert db_one(app_module, "SELECT credits FROM users WHERE id='fr_paid'")["credits"] == 5          # Gebühr zurück
    rows = all_rows(app_module, "SELECT user_id, entry_paid FROM scrim_participants WHERE round_id=?", rid)
    assert {r["user_id"]: r["entry_paid"] for r in rows} == {"fr_paid": 1, "fr_free": 1}
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE title LIKE '%ist jetzt gratis'")["c"] == 2


def test_code_entered_after_an_auto_postpone_starts_the_game_right_away(app_module, client):
    t, ids = _live_tournament(app_module, client, ["dl1", "dl2"])
    conn = sqlite3.connect(app_module.DB_PATH)
    # Spiel 2 wurde mangels Code um 30 Min verschoben (jetzt in 25 Min), Spiel 3 entsprechend
    conn.execute("UPDATE scrim_rounds SET match_code = NULL, match_code_set_at = NULL, postponed_count = 1, starts_at = ? WHERE id = ?",
                 (iso(timedelta(minutes=25)), ids[1]))
    conn.execute("UPDATE scrim_rounds SET match_code = NULL, starts_at = ? WHERE id = ?", (iso(timedelta(minutes=60)), ids[2]))
    conn.commit(); conn.close()
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/matches/{ids[1]}/code", json={"code": "NOW2"}).status_code == 200
    start2 = app_module.parse_iso(db_one(app_module, "SELECT starts_at FROM scrim_rounds WHERE id=?", ids[1])["starts_at"])
    start3 = app_module.parse_iso(db_one(app_module, "SELECT starts_at FROM scrim_rounds WHERE id=?", ids[2])["starts_at"])
    now = datetime.now(timezone.utc)
    assert timedelta(minutes=1) <= start2 - now <= timedelta(minutes=3)       # geht jetzt los (Code sofort sichtbar)
    assert timedelta(minutes=55) <= start3 - now <= timedelta(minutes=61)     # war schon später: bleibt
    login_as(client, "dl1")
    assert client.get(f"/api/matches/{ids[1]}").get_json()["match"]["matchCode"] == "NOW2"


def test_tournament_code_reaches_exactly_the_complete_duos_of_that_tournament(app_module, client):
    q1 = _make_format_tournament(app_module, client, "qualifier", 2, team_size=2, qualifyPerGame=1)
    q2 = _make_format_tournament(app_module, client, "qualifier", 2, team_size=2, qualifyPerGame=1)
    g1, h1 = q1["rounds"][0]["id"], q2["rounds"][0]["id"]
    _solo_into_duo(app_module, client, ["ana", "bo", "cy", "dee"], rid=g1)
    login_as(client, "ana")
    assert client.post(f"/api/matches/{g1}/join", json={}).status_code == 200
    assert client.post(f"/api/matches/{g1}/team-invite", json={"userId": "bo"}).status_code == 200
    login_as(client, "bo")
    assert client.post(f"/api/matches/{g1}/team-invites/{_invite_id(app_module, 'bo')}/accept").status_code == 200
    login_as(client, "cy")
    assert client.post(f"/api/matches/{g1}/join", json={}).status_code == 200      # allein
    conn = sqlite3.connect(app_module.DB_PATH)
    for tid in (q1["id"], q2["id"]):
        conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE tournament_id = ? AND game_no = 1", (iso(timedelta(minutes=1)), tid))
    conn.commit(); conn.close()
    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/tournaments/{q1['id']}", json={"codes": {"1": "QUALI1"}})
    assert res.status_code == 200, res.get_json()
    for u in ("ana", "bo"):
        login_as(client, u)
        assert client.get(f"/api/matches/{g1}").get_json()["match"]["matchCode"] == "QUALI1"
    login_as(client, "cy")
    m = client.get(f"/api/matches/{g1}").get_json()["match"]
    assert m["matchCode"] is None and m["matchCodeTeamIncomplete"] is True
    login_as(client, "dee")                                                       # nicht angemeldet
    assert client.get(f"/api/matches/{g1}").get_json()["match"]["matchCode"] is None
    assert db_one(app_module, "SELECT match_code FROM scrim_rounds WHERE id=?", h1)["match_code"] is None   # anderer Quali-Tag


def test_kills_from_a_partial_replay_are_marked_as_minimum(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    # Nur e lädt hoch und verlässt sofort: c hat 2 Kills, lebt aber am Ende der Aufzeichnung noch
    parsed = {"ownPlacement": 3, "totalPlayers": 6, "eliminations": [_ev(5, 3, 50), _ev(6, 3, 60)]}
    assert _apply(app_module, rid, "e", parsed)[0] == "applied"
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET finished_at = ?, starts_at = ?, match_code = COALESCE(match_code, 'K'), match_code_set_at = ? WHERE id = ?", (iso(timedelta(hours=-1)), iso(timedelta(hours=-2)), iso(timedelta(hours=-2)), rid))
    conn.commit(); conn.close()
    login_as(client, "e")
    client.get("/api/matches")
    lb = {x["userId"]: x for x in client.get(f"/api/matches/{rid}").get_json()["leaderboard"]}
    assert len(lb["c"]["kills"]) == 2 and lb["c"]["killsPartial"] is True       # "mindestens 2"
    assert lb["e"]["killsPartial"] is False                                     # ausgeschieden -> vollständig


def test_admin_sees_complete_duos_and_players_without_mate(app_module, client):
    rid = make_round(app_module, team_size=2, entry_fee=0, starts_at=iso(timedelta(days=1)))
    _solo_into_duo(app_module, client, ["k1", "k2", "k3"], rid=rid)
    login_as(client, "k1")
    client.post(f"/api/matches/{rid}/join", json={})
    client.post(f"/api/matches/{rid}/team-invite", json={"userId": "k2"})
    login_as(client, "k2")
    client.post(f"/api/matches/{rid}/team-invites/{_invite_id(app_module, 'k2')}/accept")
    login_as(client, "k3")
    client.post(f"/api/matches/{rid}/join", json={})
    login_as(client, "admin_test_user")
    m = next(x for x in client.get("/api/admin/matches").get_json()["matches"] if x["id"] == rid)
    assert (m["completeTeams"], m["completePlayers"], m["incompletePlayers"], m["playerCount"]) == (1, 2, 1, 3)


def test_main_lobby_confirmation_publishes_the_game_a_few_minutes_later(app_module, client, monkeypatch):
    monkeypatch.setattr(app_module, "LOBBY_CAPACITY", 1)
    app_module.REPLAY_MATCH_MIN_PLAYERS = 1
    players = ["p1", "p2", "p3", "p4"]
    t, ids = _live_tournament(app_module, client, players)
    _open_lobby(app_module, t["id"])
    h = {u: _client_headers(app_module, client, u) for u in players}
    for u in ("p1", "p2"):
        _report(client, h[u], ids[0], None, session=5, started_min=-39)
    for u in ("p3", "p4"):
        _report(client, h[u], ids[0], None, session=8, started_min=-37)
    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{ids[0]}/main-lobby", json={"sessionId": _sid(5)})
    assert res.status_code == 200 and res.get_json()["publishInMinutes"] == 3
    # Bestätigt mitten im Spiel: nichts wird vorzeitig abgeschlossen, aber das Live-Leaderboard ist da
    assert db_one(app_module, "SELECT finished_at FROM scrim_rounds WHERE id=?", ids[0])["finished_at"] is None
    _report(client, h["p1"], ids[0], 4, session=5, started_min=-39)
    login_as(client, "p2")
    d = client.get(f"/api/matches/{ids[0]}").get_json()
    assert d["match"]["leaderboardLive"] is True and any(e["userId"] == "p1" and e["placement"] for e in d["leaderboard"])
    # Spielende vor 4 Minuten -> nach 3 Minuten Puffer wird gewertet (nicht erst nach 15)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET finished_at = ? WHERE id = ?", (iso(timedelta(minutes=-4)), ids[0]))
    conn.commit(); conn.close()
    client.get("/api/matches")
    assert db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", ids[0])["status"] == "completed"


def test_live_leaderboard_only_lists_teams_that_are_out(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    c = app_module.get_db()
    def out():
        rr = c.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone()
        parts = c.execute("SELECT * FROM scrim_participants WHERE round_id = ?", (rid,)).fetchall()
        return app_module.finished_out_users(c, rr, parts)
    assert out() == set()
    # e verlässt das Match, während f noch lebt -> Zwischenstand, Team NICHT raus
    assert _apply(app_module, rid, "e", {"ownPlacement": 3, "totalPlayers": 6, "eliminations": [_ev(5, 3, 50)]})[0] == "applied"
    assert out() == set()
    # f stirbt auch, f lädt hoch (bis zum Team-Aus) -> T3 ist raus, die anderen leben noch
    assert _apply(app_module, rid, "f", {"ownPlacement": 3, "totalPlayers": 6,
                                         "eliminations": [_ev(5, 3, 50), _ev(6, 1, 90)]})[0] == "applied"
    assert out() == {"e", "f"}
    # c (T2) stirbt, d lebt noch und wurde nicht eliminiert -> T2 noch nicht raus
    assert _apply(app_module, rid, "c", {"ownPlacement": 2, "totalPlayers": 6,
                                         "eliminations": [_ev(5, 3, 50), _ev(6, 1, 90), _ev(3, 1, 120)]})[0] == "applied"
    assert "c" not in out() and "d" not in out()
    # Spielende bekannt -> alle
    c.execute("UPDATE scrim_rounds SET finished_at = ? WHERE id = ?", (iso(timedelta(minutes=-1)), rid)); c.commit()
    assert out() == {"a", "b", "c", "d", "e", "f"}
    c.close()


def test_admin_can_set_actual_past_start_times_and_codes(app_module, client):
    t, ids = _live_tournament(app_module, client, ["at1", "at2"])
    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/tournaments/{t['id']}/actual-times", json={"games": {
        "1": {"startsAt": iso(timedelta(minutes=-60)), "code": "AAA1"},
        "2": {"startsAt": iso(timedelta(minutes=-25)), "code": "BBB2"},
        "3": {"startsAt": iso(timedelta(minutes=10))}}})
    assert res.status_code == 200, res.get_json()
    g = {r["game_no"]: r for r in all_rows(app_module, "SELECT * FROM scrim_rounds WHERE tournament_id=?", t["id"])}
    assert g[1]["match_code"] == "AAA1" and g[2]["match_code"] == "BBB2" and g[1]["postponed_count"] == 0
    assert app_module.parse_iso(g[2]["starts_at"]) < datetime.now(timezone.utc)


def test_player_without_complete_team_never_gets_a_placement_even_with_own_replay(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT OR IGNORE INTO users (id, username) VALUES ('solo', 'solo')")
    conn.execute("INSERT OR IGNORE INTO epic_connections (user_id, epic_account_id, display_name, verified_at) VALUES ('solo', ?, 'x', CURRENT_TIMESTAMP)", (_ep(9),))
    tid = conn.execute("INSERT INTO teams (name, owner_id, size, round_scope) VALUES ('solo', 'solo', 2, ?)", (rid,)).lastrowid
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, team_id) VALUES (?, 'solo', 'accepted', 1, ?)", (rid, tid))
    conn.commit(); conn.close()
    # "solo" spielt trotzdem mit und lädt sein Replay hoch (scheidet als Zweiter aus)
    assert _apply(app_module, rid, "solo", {"ownPlacement": 4, "totalPlayers": 7,
                                            "eliminations": [_ev(5, 1, 40), _ev(6, 1, 50), _ev(9, 3, 60)]})[0] in ("applied", "nothing_written")
    assert _ranks(app_module, rid)["solo"] is None


def test_replay_without_team_stats_is_evaluated_and_admin_spectator_replay_is_complete(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    # Fortnite 44.00: keine eigene Platzierung, keine Spielerzahl -- nur Eliminierungen bis zum Ende
    parsed = {"ownPlacement": None, "totalPlayers": None, "eliminations": [
        _ev(5, 3, 50), _ev(6, 4, 60), _ev(3, 1, 300), _ev(4, 2, 310)] + [_ev(100 + i, 1, 400 + i) for i in range(8)]}
    c = app_module.get_db()
    st, _detail = app_module.apply_replay_placements(c, rid, "admin_test_user", parsed)
    c.close()
    assert st in ("applied", "nothing_written")
    assert db_one(app_module, "SELECT replay_complete FROM scrim_rounds WHERE id=?", rid)["replay_complete"] == 1
    r = _ranks(app_module, rid)
    assert (r["a"], r["c"], r["e"]) == (1, 2, 3)
    # Spieler-Upload ohne Platzierung: wird angenommen, gilt aber nicht als vollständig
    rid2, _ = _duo_lobby(app_module, {"U1": ("g", 11, "h", 12), "U2": ("i", 13, "j", 14)})
    st2 = _apply(app_module, rid2, "g", {"ownPlacement": None, "totalPlayers": None, "eliminations": [_ev(11, 13, 50), _ev(12, 14, 60)]})[0]
    assert st2 in ("applied", "nothing_written")
    assert db_one(app_module, "SELECT replay_complete FROM scrim_rounds WHERE id=?", rid2)["replay_complete"] == 0


def test_tournament_code_card_appears_on_entry_and_restart_removes_it(app_module, client):
    t, ids = _live_tournament(app_module, client, ["rs1", "rs2"])
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET match_code = NULL, match_code_set_at = NULL, starts_at = ? WHERE id = ?",
                 (iso(timedelta(minutes=70)), ids[1]))
    conn.execute("UPDATE scrim_rounds SET match_code_set_at = ? WHERE id = ?", (iso(timedelta(minutes=-30)), ids[0]))
    conn.commit(); conn.close()
    login_as(client, "rs1")
    m = client.get(f"/api/matches/{ids[0]}").get_json()["match"]
    assert m.get("matchCodeIdle") is True and m["matchCode"] is None        # Code 1 abgelaufen: keine Karte
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/matches/{ids[1]}/code", json={"code": "NEU2"}).status_code == 200
    login_as(client, "rs1")
    m = client.get(f"/api/matches/{ids[0]}").get_json()["match"]
    assert m["matchCode"] == "NEU2" and m["matchCodeGame"] == 2                # sofort sichtbar, obwohl erst in 70 Min. geplant
    assert any("Der Code ist da" in x for x in _titles(app_module, "rs1"))
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/matches/{ids[1]}/restart-game", json={"code": ""}).status_code == 200
    login_as(client, "rs1")
    m = client.get(f"/api/matches/{ids[1]}").get_json()["match"]
    assert m.get("matchCodeIdle") is True and m["matchCode"] is None
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/matches/{ids[1]}/code", json={"code": "NEU3"}).status_code == 200
    login_as(client, "rs2")
    assert client.get(f"/api/matches/{ids[1]}").get_json()["match"]["matchCode"] == "NEU3"


def test_lobby_list_with_places_maps_names_and_completes_the_match(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    conn = sqlite3.connect(app_module.DB_PATH)
    # "c" hat nur seinen Namen eingetragen (keine ID) -- wie bei manueller Epic-Eingabe
    conn.execute("UPDATE epic_connections SET epic_account_id = 'pending-charlie', verified_at = NULL, display_name = 'Charlie' WHERE user_id = 'c'")
    conn.commit(); conn.close()
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    players = [{"id": _ep(n), "name": nm, "team": tm, "place": pl, "kills": 0}
               for n, nm, tm, pl in ((1, "x1", 1, 1), (2, "x2", 1, 1), (3, "Charlie", 2, 2), (4, "x4", 2, 2),
                                     (5, "x5", 3, 3), (6, "x6", 3, 3))]
    parsed = {"ownPlacement": None, "totalPlayers": None, "lobbyPlayers": players,
              "eliminations": [_ev(5, 3, 50), _ev(6, 4, 60), _ev(3, 1, 300), _ev(4, 2, 310)]}
    c = app_module.get_db()
    st, _d = app_module.apply_replay_placements(c, rid, "p_other_uploader", parsed)
    c.close()
    assert db_one(app_module, "SELECT epic_account_id FROM epic_connections WHERE user_id='c'")["epic_account_id"] == _ep(3)
    assert db_one(app_module, "SELECT replay_complete FROM scrim_rounds WHERE id=?", rid)["replay_complete"] == 1
    r = _ranks(app_module, rid)
    assert (r["a"], r["c"], r["e"]) == (1, 2, 3)


def test_last_self_elimination_does_not_make_the_runner_up_the_winner(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    players = [{"id": _ep(n), "name": f"n{n}", "team": tm, "place": pl}
               for n, tm, pl in ((1, 1, 1), (2, 1, 1), (3, 2, 2), (4, 2, 2), (5, 3, 3), (6, 3, 3))]
    # T3 raus durch T2, dann stirbt T2 selbst im Sturm (letzte Eliminierung ohne Gegner) -> T1 gewinnt
    parsed = {"ownPlacement": None, "totalPlayers": None, "lobbyPlayers": players,
              "eliminations": [_ev(5, 3, 50), _ev(6, 4, 60), _ev(3, 3, 300), _ev(4, 4, 310)]}
    c = app_module.get_db()
    app_module.apply_replay_placements(c, rid, "admin_test_user", parsed)
    c.close()
    r = _ranks(app_module, rid)
    assert (r["a"], r["c"], r["e"]) == (1, 2, 3)


def test_admin_can_reopen_a_completed_tournament_game(app_module, client):
    t, ids = _live_tournament(app_module, client, ["ro1", "ro2"])
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET status = 'completed', completed_at = ?, finished_at = ? WHERE id = ?",
                 (iso(timedelta(minutes=-1)), iso(timedelta(minutes=-5)), ids[0]))
    conn.execute("UPDATE scrim_participants SET placement = 1 WHERE round_id = ?", (ids[0],))
    conn.commit(); conn.close()
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/matches/{ids[0]}/reopen").status_code == 200
    row = db_one(app_module, "SELECT status, completed_at FROM scrim_rounds WHERE id=?", ids[0])
    assert row["status"] == "open" and row["completed_at"] is None
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=? AND placement IS NOT NULL", ids[0])["c"] == 0
    assert client.post(f"/api/admin/matches/{ids[1]}/reopen").status_code == 400


def test_in_game_places_rank_teams_even_when_winners_appear_eliminated_at_the_end(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    players = [{"id": _ep(n), "name": f"n{n}", "team": tm, "place": pl}
               for n, tm, pl in ((1, 1, 1), (2, 1, 1), (3, 2, 2), (4, 2, 2), (5, 3, 3), (6, 3, 3))]
    # T3 raus, T2 raus, danach "scheiden" auch die Sieger T1 aus (Fortnite nach dem Sieg)
    parsed = {"ownPlacement": None, "totalPlayers": None, "lobbyPlayers": players,
              "eliminations": [_ev(5, 3, 50), _ev(6, 4, 60), _ev(3, 1, 300), _ev(4, 2, 310), _ev(1, 1, 400), _ev(2, 2, 410)]}
    c = app_module.get_db()
    app_module.apply_replay_placements(c, rid, "admin_test_user", parsed)
    c.close()
    r = _ranks(app_module, rid)
    assert (r["a"], r["b"], r["c"], r["e"]) == (1, 1, 2, 3)


def test_epic_name_key_treats_fortnite_click_letter_as_exclamation_mark(app_module):
    assert app_module.epic_name_key("zétea 19ǃ") == app_module.epic_name_key("zétea 19!")
    assert app_module.epic_name_key("ｙｏｑ") == app_module.epic_name_key("yoq")
    assert app_module.epic_name_key("Pro Gamer") != app_module.epic_name_key("ProGamer")


def test_team_whose_name_only_mate_is_missing_from_the_full_lobby_list_is_not_ranked(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    conn = sqlite3.connect(app_module.DB_PATH)
    # "d" (Team T2) hat nur seinen Namen eingetragen -- gespielt hat c aber mit einem Fremden (Epic 9)
    conn.execute("UPDATE epic_connections SET epic_account_id = 'pending-d', verified_at = NULL, display_name = 'Dee' WHERE user_id = 'd'")
    conn.commit(); conn.close()
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    players = [{"id": _ep(n), "name": f"n{n}", "team": tm, "place": pl}
               for n, tm, pl in ((1, 1, 1), (2, 1, 1), (3, 2, 2), (9, 2, 2), (5, 3, 3), (6, 3, 3))]
    parsed = {"ownPlacement": None, "totalPlayers": None, "lobbyPlayers": players,
              "eliminations": [_ev(5, 3, 50), _ev(6, 9, 60), _ev(3, 1, 300), _ev(9, 2, 310)]}
    c = app_module.get_db()
    app_module.apply_replay_placements(c, rid, "admin_test_user", parsed)
    c.close()
    r = _ranks(app_module, rid)
    # Gratisrunde: echter Team-Platz im Spiel (Platz 2 = Team mit dem Fremden bleibt frei)
    assert r["a"] == 1 and r["c"] is None and r["e"] == 3


def test_names_look_alike(app_module):
    f = app_module.names_look_alike
    assert f("LLethal7", "sunny_LLethal7") and f("DXR Noah", "DXR_Noah24") and f("Wave Levin6793", "Levin6793")
    assert not f("fabiloco_11", "Hunter21071975") and not f("Omar2014cool", "Lenotho2014")
    assert not f("AUR Slaxy 17", "AUR shxrk2012") and not f("Prime Riquex", "Prime WAHLO")    # Clan-Kürzel
    assert f("y o q", "ｙｏｑ") and f("EXD BennetGOTY", "Bennet1279")


def test_wrong_epic_name_popup_suggests_the_in_game_mate_and_rescoring_counts_the_team(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET tournament_id = 999 WHERE id = ?", (rid,))
    # "d" (Team T2) hat einen völlig falschen Namen eingetragen; gespielt hat er als "RealMate" (Epic 77)
    conn.execute("UPDATE epic_connections SET epic_account_id = 'pending-d', verified_at = NULL, display_name = 'Voll Falsch' WHERE user_id = 'd'")
    conn.commit(); conn.close()
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    players = [{"id": _ep(n), "name": nm, "team": tm, "place": pl}
               for n, nm, tm, pl in ((1, "n1", 1, 1), (2, "n2", 1, 1), (3, "n3", 2, 2), (77, "RealMate", 2, 2), (5, "n5", 3, 3), (6, "n6", 3, 3))]
    parsed = {"ownPlacement": None, "totalPlayers": None, "lobbyPlayers": players,
              "eliminations": [_ev(5, 3, 50), _ev(6, 77, 60), _ev(3, 1, 300), _ev(77, 2, 310)]}
    c = app_module.get_db()
    app_module.apply_replay_placements(c, rid, "admin_test_user", parsed)
    c.close()
    assert _ranks(app_module, rid)["c"] is None
    login_as(client, "d")
    d = client.get("/api/epic/name-check").get_json()
    assert [g["roundId"] for g in d["games"]] == [rid]
    assert "suggestions" not in d                      # kein Namensvorschlag (Missbrauch)
    r = client.post("/api/epic/name-check", json={"name": "realmate"}).get_json()
    assert r["ok"] and r["stillMissing"] == 0
    assert client.get("/api/epic/name-check").get_json()["games"] == []
    assert db_one(app_module, "SELECT display_name FROM epic_connections WHERE user_id='d'")["display_name"] == "RealMate"
    assert _ranks(app_module, rid)["c"] == 2



def test_no_name_hint_when_the_mate_played_with_someone_registered_in_another_team(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET tournament_id = 999 WHERE id = ?", (rid,))
    conn.execute("UPDATE epic_connections SET epic_account_id = 'pending-d', verified_at = NULL, display_name = 'Voll Falsch' WHERE user_id = 'd'")
    conn.commit(); conn.close()
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    # c spielt mit f (angemeldet in Team T3), e spielt allein -- c's Mate d war nicht dabei
    players = [{"id": _ep(n), "name": f"n{n}", "team": tm, "place": pl}
               for n, tm, pl in ((1, 1, 1), (2, 1, 1), (3, 2, 2), (6, 2, 2), (5, 3, 3))]
    parsed = {"ownPlacement": None, "totalPlayers": None, "lobbyPlayers": players,
              "eliminations": [_ev(5, 3, 50), _ev(3, 1, 300), _ev(6, 2, 310)]}
    c = app_module.get_db()
    app_module.apply_replay_placements(c, rid, "admin_test_user", parsed)
    c.close()
    login_as(client, "d")
    assert client.get("/api/epic/name-check").get_json()["games"] == []
    assert _ranks(app_module, rid)["c"] is None


def test_slightly_different_epic_name_is_adopted_automatically(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE epic_connections SET epic_account_id = 'pending-d', verified_at = NULL, display_name = 'LLethal7' WHERE user_id = 'd'")
    conn.commit(); conn.close()
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    players = [{"id": _ep(n), "name": nm, "team": tm, "place": pl}
               for n, nm, tm, pl in ((1, "n1", 1, 1), (2, "n2", 1, 1), (3, "n3", 2, 2), (77, "sunny_LLethal7", 2, 2), (5, "n5", 3, 3), (6, "n6", 3, 3))]
    parsed = {"ownPlacement": None, "totalPlayers": None, "lobbyPlayers": players,
              "eliminations": [_ev(5, 3, 50), _ev(6, 77, 60), _ev(3, 1, 300), _ev(77, 2, 310)]}
    c = app_module.get_db()
    app_module.apply_replay_placements(c, rid, "admin_test_user", parsed)
    c.close()
    row = db_one(app_module, "SELECT epic_account_id, display_name FROM epic_connections WHERE user_id='d'")
    assert (row["epic_account_id"], row["display_name"]) == (_ep(77), "sunny_LLethal7")
    assert _ranks(app_module, rid)["c"] == 2


def test_roster_is_read_again_while_the_first_list_lacks_placements(app_module, client):
    rid = _lobby_setup(app_module, {"lp1": "OnlyName"})
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET lobby_roster_replays = 1 WHERE id = ?", (rid,))
    conn.execute("INSERT INTO round_lobby_players (round_id, epic_id, name, source, seen_at, place) VALUES (?, ?, 'x', 'replay', ?, 40)", (rid, _ep(90), iso(timedelta(0))))
    conn.execute("INSERT INTO round_lobby_players (round_id, epic_id, name, source, seen_at, place) VALUES (?, ?, 'y', 'replay', ?, NULL)", (rid, _ep(91), iso(timedelta(0))))
    conn.commit(); conn.close()
    conn = app_module.get_db()
    assert app_module.lobby_roster_wanted(conn, rid)                     # früh ausgeschieden: weiterlesen
    conn.execute("UPDATE round_lobby_players SET place = 1 WHERE round_id = ?", (rid,))
    assert not app_module.lobby_roster_wanted(conn, rid)                 # vollständig
    conn.close()


def test_profile_name_change_days_later_rescores_completed_tournament_game(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET tournament_id = 999 WHERE id = ?", (rid,))
    conn.execute("UPDATE epic_connections SET epic_account_id = 'pending-d', verified_at = NULL, display_name = 'Voll Falsch' WHERE user_id = 'd'")
    conn.commit(); conn.close()
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    players = [{"id": _ep(n), "name": nm, "team": tm, "place": pl}
               for n, nm, tm, pl in ((1, "n1", 1, 1), (2, "n2", 1, 1), (3, "n3", 2, 2), (77, "RealMate", 2, 2), (5, "n5", 3, 3), (6, "n6", 3, 3))]
    parsed = {"ownPlacement": None, "totalPlayers": None, "lobbyPlayers": players,
              "eliminations": [_ev(5, 3, 50), _ev(6, 77, 60), _ev(3, 1, 300), _ev(77, 2, 310)]}
    c = app_module.get_db()
    app_module.apply_replay_placements(c, rid, "admin_test_user", parsed)
    c.close()
    # Spiel ist abgeschlossen, d korrigiert seinen Namen erst Tage später im Profil
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET status = 'completed', completed_at = ? WHERE id = ?", (iso(timedelta(days=-3)), rid))
    conn.execute("UPDATE scrim_participants SET placement = NULL WHERE round_id = ? AND user_id IN ('c', 'd')", (rid,))
    conn.commit(); conn.close()
    login_as(client, "d")
    assert client.post("/api/epic/manual-link", json={"displayName": "RealMate"}).status_code == 200
    assert db_one(app_module, "SELECT placement FROM scrim_participants WHERE round_id=? AND user_id='c'", rid)["placement"] == 2


def test_duo_round_counts_complete_teams_and_closes_when_full(app_module, client):
    rid = make_round(app_module, starts_at=iso(timedelta(hours=5)), entry_fee=0, min_players=1, team_size=2, max_players=4)
    for i, u in enumerate(("fa", "fb", "fc", "fd", "fe")):
        make_user(app_module, u)
        link_epic(app_module, u, _ep(600 + i))
    # fe meldet sich allein an (ohne Mate) -- belegt keinen Platz
    login_as(client, "fe")
    assert client.post(f"/api/matches/{rid}/join").status_code == 200
    login_as(client, "fa")
    assert client.post(f"/api/matches/{rid}/join").status_code == 200
    assert client.get(f"/api/matches/{rid}").get_json()["match"]["playerCount"] == 0
    def invite_and_accept(owner, mate):
        login_as(client, owner)
        r = client.post(f"/api/matches/{rid}/team-invite", json={"userId": mate})
        assert r.status_code == 200, r.get_json()
        inv = db_one(app_module, "SELECT id FROM round_team_invites WHERE round_id=? AND invitee_id=? AND status='pending'", rid, mate)["id"]
        login_as(client, mate)
        return client.post(f"/api/matches/{rid}/team-invites/{inv}/accept")
    assert invite_and_accept("fa", "fb").status_code == 200
    assert client.get(f"/api/matches/{rid}").get_json()["match"]["playerCount"] == 2
    login_as(client, "fc")
    assert client.post(f"/api/matches/{rid}/join").status_code == 200
    assert invite_and_accept("fc", "fd").status_code == 200
    # 2 vollständige Duos = 4 Plätze voll: fe (ohne Mate) wird abgemeldet, Anmeldung zu
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=? AND user_id='fe'", rid)["c"] == 0
    assert client.get(f"/api/matches/{rid}").get_json()["match"]["playerCount"] == 4
    make_user(app_module, "ff"); link_epic(app_module, "ff", _ep(990))
    login_as(client, "ff")
    assert client.post(f"/api/matches/{rid}/join").status_code == 400


def test_late_replay_upload_rescores_a_completed_tournament_game(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET tournament_id = 999, status = 'completed', completed_at = ? WHERE id = ?",
                 (iso(timedelta(hours=-1)), rid))
    conn.commit(); conn.close()
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    c = app_module.get_db()
    assert app_module.late_upload_round(c, rid) is not None
    players = [{"id": _ep(n), "name": f"n{n}", "team": tm, "place": pl}
               for n, tm, pl in ((1, 1, 1), (2, 1, 1), (3, 2, 2), (4, 2, 2), (5, 3, 3), (6, 3, 3))]
    parsed = {"ownPlacement": None, "totalPlayers": None, "lobbyPlayers": players,
              "eliminations": [_ev(5, 3, 50), _ev(6, 4, 60), _ev(3, 1, 300), _ev(4, 2, 310)]}
    st, _d = app_module.apply_replay_placements(c, rid, "admin_test_user", parsed)
    c.close()
    assert st == "applied"
    rows = {u: p for u, p in sqlite3.connect(app_module.DB_PATH).execute(
        "SELECT user_id, placement FROM scrim_participants WHERE round_id = ?", (rid,)).fetchall()}
    assert (rows["a"], rows["c"], rows["e"]) == (1, 2, 3)


def test_partial_replay_shows_in_game_places_of_teams_already_out(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    # e/f (T3) früh raus als Platz 40; T1 und T2 leben noch (kein Platz), Aufnahme endet vorher
    players = [{"id": _ep(n), "name": f"n{n}", "team": tm, "place": pl}
               for n, tm, pl in ((1, 1, None), (2, 1, None), (3, 2, None), (4, 2, None), (5, 3, 40), (6, 3, 40))]
    parsed = {"ownPlacement": None, "totalPlayers": None, "lobbyPlayers": players,
              "eliminations": [_ev(5, 3, 50), _ev(6, 4, 60)]}
    c = app_module.get_db()
    app_module.apply_replay_placements(c, rid, "admin_test_user", parsed)
    c.close()
    r = _ranks(app_module, rid)
    assert r["e"] == 40 and r["f"] == 40 and r["a"] is None and r["c"] is None


def test_saving_a_code_in_the_tournament_form_never_reschedules_a_running_tournament(app_module, client):
    t, ids = _live_tournament(app_module, client, ["sc1", "sc2"])
    conn = sqlite3.connect(app_module.DB_PATH)
    # Spiel 1 und 2 gelaufen, alter Plan von Spiel 4 liegt in der Vergangenheit
    conn.execute("UPDATE scrim_rounds SET status='completed', starts_at=? WHERE id IN (?, ?)", (iso(timedelta(hours=-3)), ids[0], ids[1]))
    conn.execute("UPDATE scrim_rounds SET starts_at=?, match_code='C3', match_code_set_at=? WHERE id=?", (iso(timedelta(minutes=-40)), iso(timedelta(minutes=-42)), ids[2]))
    conn.execute("UPDATE scrim_rounds SET starts_at=?, match_code=NULL WHERE id=?", (iso(timedelta(minutes=-10)), ids[3]))
    conn.commit(); conn.close()
    login_as(client, "admin_test_user")
    g1 = db_one(app_module, "SELECT starts_at FROM scrim_rounds WHERE id=?", ids[0])["starts_at"]
    res = client.post(f"/api/admin/tournaments/{t['id']}", json={"startsAt": g1[:16] + ":00", "intervalMinutes": 35, "codes": {"4": "C4"}})
    assert res.status_code == 200, res.get_json()
    assert db_one(app_module, "SELECT match_code FROM scrim_rounds WHERE id=?", ids[3])["match_code"] == "C4"


def test_replay_of_another_match_is_rejected_for_a_tournament_game(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET tournament_id = 999 WHERE id = ?", (rid,))
    conn.commit(); conn.close()
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    strangers = [{"id": _ep(500 + i), "name": f"pub{i}", "team": i, "place": None} for i in range(20)]
    parsed = {"ownPlacement": None, "totalPlayers": None, "lobbyPlayers": strangers,
              "eliminations": [_ev(500, 501, 50)]}
    c = app_module.get_db()
    st, detail = app_module.apply_replay_placements(c, rid, "admin_test_user", parsed)
    c.close()
    assert st == "no_match_found" and "angemeldete" in detail


def test_leaving_the_team_keeps_both_registered_and_a_new_mate_can_join(app_module, client):
    rid = make_round(app_module, starts_at=iso(timedelta(hours=5)), entry_fee=0, min_players=1, team_size=2, max_players=10)
    for i, u in enumerate(("sa", "sb", "sc")):
        make_user(app_module, u); link_epic(app_module, u, _ep(700 + i))
    def invite_and_accept(owner, mate):
        login_as(client, owner)
        assert client.post(f"/api/matches/{rid}/team-invite", json={"userId": mate}).status_code == 200
        inv = db_one(app_module, "SELECT id FROM round_team_invites WHERE round_id=? AND invitee_id=? AND status='pending'", rid, mate)["id"]
        login_as(client, mate)
        return client.post(f"/api/matches/{rid}/team-invites/{inv}/accept")
    login_as(client, "sa")
    assert client.post(f"/api/matches/{rid}/join").status_code == 200
    assert invite_and_accept("sa", "sb").status_code == 200
    login_as(client, "sb")
    assert client.post(f"/api/matches/{rid}/team-leave", json={"keep": True}).status_code == 200
    rows = {r["user_id"]: r["team_id"] for r in app_module.get_db().execute(
        "SELECT user_id, team_id FROM scrim_participants WHERE round_id = ?", (rid,)).fetchall()}
    assert set(rows) == {"sa", "sb"} and rows["sa"] != rows["sb"]
    assert invite_and_accept("sa", "sc").status_code == 200
    assert db_one(app_module, "SELECT team_id FROM scrim_participants WHERE round_id=? AND user_id='sc'", rid)["team_id"] == rows["sa"]


def test_qualifier_bonus_is_paid_once_to_everyone_who_played(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    conn = sqlite3.connect(app_module.DB_PATH)
    tid = conn.execute("INSERT INTO tournaments (title, format, prize_json, placement_json, games) VALUES ('Q', 'qualifier', '{}', '{}', 1)").lastrowid
    conn.execute("UPDATE scrim_rounds SET tournament_id = ?, game_no = 1 WHERE id = ?", (tid, rid))
    conn.commit(); conn.close()
    app_module.QUALIFIER_BONUS_FROM = "2000-01-01 00:00:00"        # Prämie für alle Teilnehmer
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    players = [{"id": _ep(n), "name": f"n{n}", "team": tm, "place": pl}
               for n, tm, pl in ((1, 1, 1), (2, 1, 1), (3, 2, 2), (4, 2, 2))]     # T3 (e, f) war nicht dabei
    parsed = {"ownPlacement": None, "totalPlayers": None, "lobbyPlayers": players,
              "eliminations": [_ev(3, 1, 300), _ev(4, 2, 310)]}
    c = app_module.get_db()
    app_module.apply_replay_placements(c, rid, "admin_test_user", parsed)
    before = {r["id"]: r["credits"] for r in c.execute("SELECT id, credits FROM users")}
    g = c.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone()
    assert app_module.grant_qualifier_bonus(c, g) == 4
    assert app_module.grant_qualifier_bonus(c, g) == 0                    # nur einmal
    after = {r["id"]: r["credits"] for r in c.execute("SELECT id, credits FROM users")}
    c.close()
    assert all(after[u] - before[u] == 2 for u in "abcd") and after["e"] == before["e"]


def test_welcome_bonus_is_paid_as_normal_tokens(app_module, client):
    make_user(app_module, "wb1"); link_epic(app_module, "wb1", _ep(880))
    for u in ("wf1", "wf2"):
        make_user(app_module, u)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE users SET referred_by = 'wb1' WHERE id IN ('wf1', 'wf2')")
    conn.commit(); conn.close()
    c = app_module.get_db()
    assert app_module.maybe_grant_welcome(c, "wb1")
    c.commit()
    row = c.execute("SELECT credits, welcome_credits, welcome_unlocked_at FROM users WHERE id='wb1'").fetchone()
    c.close()
    assert row["credits"] == 2 and row["welcome_credits"] == 0 and row["welcome_unlocked_at"]


def test_player_without_mate_gets_one_short_notice_when_the_code_comes(app_module, client):
    t, ids = _live_tournament(app_module, client, ["nm1", "nm2"])
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET team_size = 2 WHERE tournament_id = (SELECT tournament_id FROM scrim_rounds WHERE id = ?)", (ids[0],))
    conn.execute("UPDATE scrim_rounds SET match_code = NULL, match_code_set_at = NULL WHERE id IN (?, ?)", (ids[1], ids[2]))
    conn.commit(); conn.close()
    login_as(client, "admin_test_user")
    for gid, code in ((ids[1], "C2"), (ids[2], "C3")):
        assert client.post(f"/api/admin/matches/{gid}/code", json={"code": code}).status_code == 200
    n = db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='nm1' AND type='match_code_nomate'")["c"]
    assert n == 1


def test_match_detail_lists_unranked_lobby_teams_once_the_list_is_complete(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET tournament_id = 999 WHERE id = ?", (rid,))
    conn.commit(); conn.close()
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    players = [{"id": _ep(n), "name": f"n{n}", "team": tm, "place": pl}
               for n, tm, pl in ((1, 1, 1), (2, 1, 1), (3, 2, 2), (4, 2, 2), (90, 9, 3), (91, 9, 3))]
    parsed = {"ownPlacement": None, "totalPlayers": None, "lobbyPlayers": players,
              "eliminations": [_ev(90, 3, 50), _ev(91, 3, 60), _ev(3, 1, 300), _ev(4, 2, 310)]}
    c = app_module.get_db()
    app_module.apply_replay_placements(c, rid, "admin_test_user", parsed)
    c.close()
    login_as(client, "a")
    un = client.get(f"/api/matches/{rid}").get_json()["unranked"]
    assert un == [{"place": 3, "names": ["n90", "n91"], "kills": 0, "reason": "unregistered"}]


def test_free_round_lists_unregistered_lobby_players_for_grey_rows(app_module, client):
    # Gratisrunde (kein Turnier): wer im Replay steht, aber nicht angemeldet ist, kommt mit seinem Platz mit
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    players = [{"id": _ep(n), "name": f"n{n}", "team": tm, "place": pl}
               for n, tm, pl in ((1, 1, 1), (2, 1, 1), (3, 2, 2), (4, 2, 2), (90, 9, 3), (91, 9, 3))]
    parsed = {"ownPlacement": None, "totalPlayers": None, "lobbyPlayers": players,
              "eliminations": [_ev(90, 3, 50), _ev(91, 3, 60), _ev(3, 1, 300), _ev(4, 2, 310)]}
    c = app_module.get_db()
    app_module.apply_replay_placements(c, rid, "admin_test_user", parsed)
    c.close()
    login_as(client, "a")
    d = client.get(f"/api/matches/{rid}").get_json()
    assert d["realPlaces"] is True
    assert d["unranked"] == [{"place": 3, "names": ["n90", "n91"], "kills": 0, "reason": "unregistered"}]


def test_console_mate_with_psn_name_is_matched_to_the_epic_name_in_the_replay(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET tournament_id = 999 WHERE id = ?", (rid,))
    # d hat seinen PSN-Namen eingetragen; im Replay steht sein Epic-Name "messbar-Wisent" (PS5)
    conn.execute("UPDATE epic_connections SET epic_account_id = 'pending-d', verified_at = NULL, display_name = 'zaid_CR7' WHERE user_id = 'd'")
    conn.commit(); conn.close()
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    players = [{"id": _ep(n), "name": nm, "team": tm, "place": pl, "platform": pf}
               for n, nm, tm, pl, pf in ((1, "n1", 1, 1, "WIN"), (2, "n2", 1, 1, "WIN"), (3, "n3", 2, 2, "WIN"),
                                         (77, "messbar-Wisent", 2, 2, "PS5"), (5, "n5", 3, 3, "WIN"), (6, "n6", 3, 3, "WIN"))]
    parsed = {"ownPlacement": None, "totalPlayers": None, "lobbyPlayers": players,
              "eliminations": [_ev(5, 3, 50), _ev(6, 77, 60), _ev(3, 1, 300), _ev(77, 2, 310)]}
    c = app_module.get_db()
    app_module.apply_replay_placements(c, rid, "admin_test_user", parsed)
    c.close()
    assert db_one(app_module, "SELECT epic_account_id FROM epic_connections WHERE user_id='d'")["epic_account_id"] == _ep(77)
    assert _ranks(app_module, rid)["c"] == 2


def test_platform_from_replay_is_stored_and_console_name_matches(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET tournament_id = 999 WHERE id = ?", (rid,))
    # d: Epic-Name falsch, aber PSN-Name eingetragen, der genau so in der Lobby steht
    conn.execute("UPDATE epic_connections SET epic_account_id = 'pending-d', verified_at = NULL, display_name = 'Irgendwas', "
                 "console_name = 'PsnDee' WHERE user_id = 'd'")
    conn.commit(); conn.close()
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    players = [{"id": _ep(n), "name": nm, "team": tm, "place": pl, "platform": pf}
               for n, nm, tm, pl, pf in ((1, "n1", 1, 1, "PS5"), (2, "n2", 1, 1, "WIN"), (3, "n3", 2, 2, "WIN"),
                                         (77, "PsnDee", 2, 2, "WIN"), (5, "n5", 3, 3, "WIN"), (6, "n6", 3, 3, "WIN"))]
    parsed = {"ownPlacement": None, "totalPlayers": None, "lobbyPlayers": players,
              "eliminations": [_ev(5, 3, 50), _ev(6, 77, 60), _ev(3, 1, 300), _ev(77, 2, 310)]}
    c = app_module.get_db()
    app_module.apply_replay_placements(c, rid, "admin_test_user", parsed)
    c.close()
    assert db_one(app_module, "SELECT platform FROM epic_connections WHERE user_id='a'")["platform"] == "playstation"
    assert db_one(app_module, "SELECT epic_account_id FROM epic_connections WHERE user_id='d'")["epic_account_id"] == _ep(77)


def test_streamer_has_no_promo_flag_and_counts_as_trusted(app_module, client):
    make_user(app_module, "maxs", username="letsmax")
    login_as(client, "admin_test_user")
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    assert client.post("/api/admin/users/streamer", json={"username": "letsmax"}).get_json()["ok"]
    login_as(client, "maxs")
    assert client.get("/api/profile").get_json()["isStreamer"] is True
    c = app_module.get_db()
    assert app_module.is_streamer(c, "maxs")
    c.close()


def test_support_reply_archives_and_later_reply_is_an_addendum(app_module, client):
    make_user(app_module, "sp1")
    conn = sqlite3.connect(app_module.DB_PATH)
    mid = conn.execute("INSERT INTO support_messages (user_id, subject, message) VALUES ('sp1', 'Hilfe', 'Frage')").lastrowid
    conn.commit(); conn.close()
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/support/{mid}", json={"reply": "Erste Antwort"}).status_code == 200
    row = db_one(app_module, "SELECT status, reply FROM support_messages WHERE id = ?", mid)
    assert row["status"] == "answered"
    assert client.post(f"/api/admin/support/{mid}", json={"reply": "Noch was"}).status_code == 200
    row = db_one(app_module, "SELECT reply FROM support_messages WHERE id = ?", mid)
    assert "Erste Antwort" in row["reply"] and "Ergänzung" in row["reply"] and "Noch was" in row["reply"]
    assert client.get("/api/admin/balance").status_code == 200



def test_qualifier_bonus_before_cutoff_only_for_finalists(app_module, client):
    rid, _ = _duo_lobby(app_module, _THREE_DUOS)
    conn = sqlite3.connect(app_module.DB_PATH)
    tid = conn.execute("INSERT INTO tournaments (title, format, prize_json, placement_json, games) VALUES ('Q', 'qualifier', '{}', '{}', 1)").lastrowid
    conn.execute("UPDATE scrim_rounds SET tournament_id = ?, game_no = 1 WHERE id = ?", (tid, rid))
    conn.execute("INSERT INTO tournament_qualifications (qualifier_id, round_id, game_no, entrant, user_ids, place, created_at) "
                 "VALUES (?, ?, 1, 't1', '[\"a\", \"b\"]', 1, ?)", (tid, rid, iso(timedelta(0))))
    conn.commit(); conn.close()
    app_module.QUALIFIER_BONUS_FROM = "2999-01-01 00:00:00"        # Spiel liegt vor dem Stichtag
    app_module.ADMIN_USER_IDS.add("admin_test_user")
    players = [{"id": _ep(n), "name": f"n{n}", "team": tm, "place": pl}
               for n, tm, pl in ((1, 1, 1), (2, 1, 1), (3, 2, 2), (4, 2, 2))]
    c = app_module.get_db()
    app_module.apply_replay_placements(c, rid, "admin_test_user", {"ownPlacement": None, "totalPlayers": None,
                                       "lobbyPlayers": players, "eliminations": [_ev(3, 1, 300), _ev(4, 2, 310)]})
    g = c.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone()
    assert app_module.grant_qualifier_bonus(c, g) == 2               # nur a und b (Finalisten)
    c.close()


def test_qualifier_registration_carries_over_to_the_other_quali_days(app_module, client):
    final = _make_format_tournament(app_module, client, "final", 1)
    q1 = _make_format_tournament(app_module, client, "qualifier", 2, finalId=final["id"])
    q2 = _make_format_tournament(app_module, client, "qualifier", 2, finalId=final["id"])
    for q in (q1, q2):
        _open_lobby(app_module, q["id"])
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET entry_fee = 0 WHERE tournament_id IN (?, ?)", (q1["id"], q2["id"]))
    conn.commit(); conn.close()
    teams = _duos(app_module, q1, ["A", "B", "C"])
    # B ist schon im Finale (A-Mate allein nicht betroffen); C meldet sich am zweiten Tag selbst ab
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO tournament_qualifications (qualifier_id, round_id, game_no, entrant, team_id, user_ids, name, place, final_id, created_at) "
                 "VALUES (?, ?, 1, 't1', ?, ?, 'B', 1, ?, '2026-01-01 00:00:00')",
                 (q1["id"], q1["rounds"][0]["id"], teams["B"][0], json.dumps(teams["B"][1]), final["id"]))
    conn.commit(); conn.close()
    c = app_module.get_db()
    with app_module._write_lock:
        added = app_module.carry_series_registrations(c, force=True)
    c.commit()
    g1, g2 = q2["rounds"][0]["id"], q2["rounds"][1]["id"]
    rows = c.execute("SELECT user_id, team_id FROM scrim_participants WHERE round_id = ? AND status = 'accepted'", (g1,)).fetchall()
    c.close()
    by = {r["user_id"]: r["team_id"] for r in rows}
    assert added == 4 and set(by) == set(teams["A"][1] + teams["C"][1])
    # gleicher Mate wie am ersten Tag, eigenes Runden-Team, auch für Spiel 2
    assert by[teams["A"][1][0]] == by[teams["A"][1][1]] != by[teams["C"][1][0]]
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ?", g2)["c"] == 4
    # Abgemeldet bleibt abgemeldet
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("DELETE FROM scrim_participants WHERE round_id IN (?, ?) AND user_id IN (?, ?)", (g1, g2, *teams["C"][1]))
    conn.commit(); conn.close()
    c = app_module.get_db()
    with app_module._write_lock:
        assert app_module.carry_series_registrations(c, force=True) == 0
    c.commit(); c.close()
    # Eine neue Anmeldung am zweiten Tag zählt umgekehrt auch für den ersten
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ?", q1["rounds"][0]["id"])["c"] == 6


def test_tournament_games_flag_pending_results_until_the_replay_is_complete(app_module, client):
    final = _make_format_tournament(app_module, client, "final", 1)
    q = _make_format_tournament(app_module, client, "qualifier", 2, finalId=final["id"])
    g1 = q["rounds"][0]["id"]
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET status = 'completed' WHERE id = ?", (g1,))
    conn.commit(); conn.close()
    pending = lambda: {r["id"]: r["resultsPending"] for r in client.get(f"/api/tournaments/{q['id']}").get_json()["tournament"]["rounds"]}
    assert pending() == {g1: True, q["rounds"][1]["id"]: False}
    assert client.get(f"/api/matches/{g1}").get_json()["match"]["resultsPending"] is True
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/matches/{g1}/results-final", json={"final": True}).status_code == 200
    assert pending()[g1] is False
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET results_final_at = NULL, replay_complete = 1 WHERE id = ?", (g1,))
    conn.execute("INSERT INTO round_eliminations (round_id, eliminated_epic_id) VALUES (?, 'x')", (g1,))
    conn.commit(); conn.close()
    assert pending()[g1] is False


def test_admin_replay_upload_goes_to_the_chosen_game(app_module, client, monkeypatch):
    import io
    final = _make_format_tournament(app_module, client, "final", 1)
    q = _make_format_tournament(app_module, client, "qualifier", 2, finalId=final["id"])
    g2 = q["rounds"][1]["id"]
    jobs = []
    monkeypatch.setattr(app_module, "replay_is_live", lambda p: False)
    monkeypatch.setattr(app_module, "enqueue_replay", lambda *a, **k: jobs.append((a, k)))
    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{g2}/admin-replay",
                      data={"replay": (io.BytesIO(b"x" * 100), "UnsavedReplay.replay")}, content_type="multipart/form-data")
    assert res.status_code == 200, res.get_json()
    assert jobs and jobs[0][0][0] == g2 and jobs[0][1]["fixed_round"] is True
    up = client.get(f"/api/admin/replay-uploads/{res.get_json()['uploadId']}").get_json()
    assert up["roundId"] == g2 and up["status"] == "pending"
    login_as(client, "p_nobody")
    assert client.post(f"/api/admin/matches/{g2}/admin-replay").status_code in (401, 403)


def test_entering_the_next_code_ends_the_previous_game(app_module, client):
    t, ids = _live_tournament(app_module, client, ["p1", "p2", "p3"])
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ? WHERE id = ?", (iso(timedelta(minutes=-30)), ids[0]))
    conn.execute("UPDATE scrim_rounds SET match_code = 'NEXT' WHERE id = ?", (ids[1],))
    conn.commit(); conn.close()
    c = app_module.get_db()
    app_module.tournament_code_entered(c, [ids[1]])
    c.commit(); c.close()
    g1 = db_one(app_module, "SELECT status, finished_at FROM scrim_rounds WHERE id = ?", ids[0])
    assert g1["status"] == "completed" and g1["finished_at"]
    assert db_one(app_module, "SELECT status FROM scrim_rounds WHERE id = ?", ids[1])["status"] == "open"
    # noch ohne Replay: Hinweis "wird ergänzt", aber keine "Platz fehlt"-Glocke
    assert client.get(f"/api/matches/{ids[0]}").get_json()["match"]["resultsPending"] is True
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE type = 'placement_missing'")["c"] == 0


def test_team_already_qualified_on_an_earlier_day_keeps_its_spot_when_keep_double_is_on(app_module, client):
    final = _make_format_tournament(app_module, client, "final", 1)
    q1 = _make_format_tournament(app_module, client, "qualifier", 1, finalId=final["id"])
    q2 = _make_format_tournament(app_module, client, "qualifier", 2, finalId=final["id"])
    teams = _duos(app_module, q1, ["A", "B", "C", "D", "E"])
    _finish_game(app_module, q1["id"], q1["rounds"][0]["id"], {"A": 1, "B": 2}, teams)
    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/tournaments/{q2['id']}/keep-double", json={"on": True, "overrides": {"2": 3}})
    assert res.status_code == 200 and res.get_json()["overrides"] == {"2": 3}
    # Tag 2, Spiel 1: A (schon qualifiziert) gewinnt -> belegt einen der 2 Plätze, nur C kommt neu dazu
    _finish_game(app_module, q2["id"], q2["rounds"][0]["id"], {"A": 1, "C": 2, "D": 3}, teams)
    # Spiel 2: 3 Plätze
    _finish_game(app_module, q2["id"], q2["rounds"][1]["id"], {"D": 1, "E": 2, "B": 3}, teams)
    qs = client.get(f"/api/tournaments/{q2['id']}").get_json()["tournament"]["qualified"]
    shown = [(q["gameNo"], q["name"], bool(q.get("alreadyQualified"))) for q in qs]
    assert (1, "A", True) in shown and (1, "C", False) in shown and (1, "D", False) not in shown
    # Spiel 2: D, E neu; B (Tag 1) belegt den dritten Platz
    assert (2, "D", False) in shown and (2, "E", False) in shown and (2, "B", True) in shown
    finalists = sorted(x["name"] for x in client.get(f"/api/tournaments/{final['id']}").get_json()["tournament"]["qualified"])
    assert finalists == ["A", "B", "C", "D", "E"]          # niemand doppelt im Finale


def test_final_teams_cannot_be_changed_or_left(app_module, client):
    final = _make_format_tournament(app_module, client, "final", 1)
    q = _make_format_tournament(app_module, client, "qualifier", 1, finalId=final["id"])
    teams = _duos(app_module, q, ["A", "B"])
    _finish_game(app_module, q["id"], q["rounds"][0]["id"], {"A": 1, "B": 2}, teams)
    f1 = final["rounds"][0]["id"]
    a1, a2 = teams["A"][1]
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ? AND user_id IN (?, ?)", f1, a1, a2)["c"] == 2
    login_as(client, a1)
    for url, body in ((f"/api/matches/{f1}/team-leave", {"keep": True}), (f"/api/matches/{f1}/team-leave", {}),
                      (f"/api/matches/{f1}/team-leave", {"userId": a2, "keep": True}),
                      (f"/api/matches/{f1}/team-invite", {"username": "q_B_1"}),
                      (f"/api/matches/{f1}/team-withdraw", {}), (f"/api/matches/{f1}/leave", {})):
        res = client.post(url, json=body)
        assert res.status_code == 400 and "Finale" in res.get_json()["error"], (url, res.get_json())
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id = ? AND user_id IN (?, ?)", f1, a1, a2)["c"] == 2


def test_light_code_endpoint_matches_the_detail_page(app_module, client):
    t, ids = _live_tournament(app_module, client, ["p1", "p2"])
    login_as(client, "p1")
    full = client.get(f"/api/matches/{ids[1]}").get_json()["match"]
    light = client.get(f"/api/matches/{ids[1]}/code").get_json()
    for k in ("matchCode", "matchCodeAt", "matchCodeGame", "matchCodeIdle"):
        assert light.get(k) == full.get(k), k
    login_as(client, "nobody_here")
    assert client.get(f"/api/matches/{ids[1]}/code").get_json()["matchCode"] is None


def test_admin_client_follows_every_open_round_and_code_is_announced(app_module, client):
    rid = make_round(app_module, team_size=1, entry_fee=0, min_players=1, starts_at=iso(timedelta(minutes=1)))
    h = _client_headers(app_module, client, "admin_test_user")
    ids = [m["id"] for m in client.get("/api/client/matches", headers=h).get_json()["matches"]]
    assert rid in ids
    # Code eingetragen -> sichtbar (Start in 1 Min.) -> Angemeldete bekommen eine Benachrichtigung, einmal
    make_user(app_module, "cn1")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'cn1', 'accepted', 1)", (rid,))
    conn.execute("UPDATE scrim_rounds SET match_code = 'ABC', match_code_set_at = ? WHERE id = ?", (iso(timedelta(0)), rid))
    conn.commit(); conn.close()
    login_as(client, "cn1")
    client.get("/api/notifications"); client.get("/api/notifications")
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='cn1' AND type='match_code'")["c"] == 1


def test_duo_prizes_must_split_evenly(app_module, client):
    rid = make_round(app_module, team_size=2, entry_fee=0, min_players=1, starts_at=iso(timedelta(days=1)))
    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{rid}/edit", json={"prizeBreakdown": "17, 12, 8"})
    assert res.status_code == 200 and "gerade Zahlen" in res.get_json()["warning"] and "Platz 1: 17" in res.get_json()["warning"]
    res = client.post(f"/api/admin/matches/{rid}/edit", json={"prizeBreakdown": "12, 10, 8"})
    assert res.status_code == 200 and "warning" not in res.get_json()


def test_qualifier_bonus_audit_finds_and_fixes_double_payments(app_module, client):
    make_user(app_module, "qb1"); make_user(app_module, "qb2")
    c = app_module.get_db()
    for uid, n in (("qb1", 2), ("qb2", 1)):
        for _ in range(n):
            app_module.add_credits(c, uid, 2, "qualifier_bonus", "1")
    c.commit(); c.close()
    login_as(client, "admin_test_user")
    a = client.get("/api/admin/qualifier-bonus/audit").get_json()
    assert [o["userId"] for o in a["overpaid"]] == ["qb1"]
    assert client.post("/api/admin/qualifier-bonus/audit").get_json()["fixed"] == 1
    assert client.get("/api/admin/qualifier-bonus/audit").get_json()["overpaid"] == []


def test_finished_rounds_filter_keeps_old_scrims(app_module, client):
    # Die ersten 24 h stehen beendete Runden bei den offenen, danach unter "Beendete Runden" -- auch alte bleiben dort.
    fresh = make_round(app_module, starts_at=iso(timedelta(hours=-3)), status="completed")
    recent = make_round(app_module, starts_at=iso(timedelta(hours=-30)), status="completed")
    old = make_round(app_module, starts_at=iso(timedelta(days=-9)), status="completed")
    ancient = make_round(app_module, starts_at=iso(timedelta(days=-400)), status="completed")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET completed_at = ? WHERE id = ?", (iso(timedelta(hours=-2)), fresh))
    conn.execute("UPDATE scrim_rounds SET completed_at = ? WHERE id = ?", (iso(timedelta(hours=-26)), recent))
    conn.execute("UPDATE scrim_rounds SET completed_at = ? WHERE id = ?", (iso(timedelta(days=-9)), old))
    conn.execute("UPDATE scrim_rounds SET completed_at = ? WHERE id = ?", (iso(timedelta(days=-400)), ancient))
    conn.commit(); conn.close()
    ids = [m["id"] for m in client.get("/api/matches?status=completed").get_json()["matches"]]
    assert recent in ids and old in ids
    assert fresh not in ids and ancient not in ids


def test_everyone_else_gets_a_join_reminder(app_module):
    make_user(app_module, "jr_in"); make_user(app_module, "jr_out"); make_user(app_module, "jr_noepic")
    link_epic(app_module, "jr_out", "ab" * 16)
    round_id = make_round(app_module, starts_at=iso(timedelta(minutes=170)))
    _join_accepted(app_module, round_id, "jr_in")
    _run_reminders(app_module)
    titles = lambda u: [r["title"] for r in all_rows(app_module, "SELECT title FROM notifications WHERE user_id = ? AND type = 'round_join'", u)]
    assert titles("jr_out") == ["📣 Solo Money Round startet in 3 Std."]
    assert titles("jr_in") == [] and titles("jr_noepic") == []
    _run_reminders(app_module)
    assert len(titles("jr_out")) == 1                       # je Stufe nur einmal


def test_day_before_reminder_and_only_the_latest_reminder_stays(app_module):
    import pytest
    now = datetime.now(timezone.utc)
    hours = next((h for h in (23.5, 23, 20, 15, 10, 7) if app_module.berlin_date(now + timedelta(hours=h))
                  == app_module.berlin_date(now) + timedelta(days=1)), None)
    if hours is None:
        pytest.skip("kurz nach Mitternacht -- kein passender Zeitpunkt für 'morgen'")
    make_user(app_module, "db1")
    rid = make_round(app_module, starts_at=iso(timedelta(hours=hours)))
    _join_accepted(app_module, rid, "db1")
    _run_reminders(app_module)
    rows = lambda: [(r["type"], r["title"]) for r in all_rows(app_module, "SELECT type, title FROM notifications WHERE user_id = 'db1' AND link = ?", f"round:{rid}")]
    assert len(rows()) == 1 and rows()[0][0] == "round_tomorrow" and rows()[0][1].startswith("📅 Morgen um ")
    # Spieltag, 1 Std. vorher (dazwischen nicht online): nur die aktuelle Erinnerung bleibt
    _move_start(app_module, rid, 59)
    _run_reminders(app_module)
    assert rows() == [("round_reminder", "⏰ Deine Runde Solo Money Round startet in 1 Std.")]


def test_started_game_is_finished_at_the_latest_3_hours_after_start(app_module, client):
    t, ids = _live_tournament(app_module, client, ["p1", "p2"])
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET starts_at = ?, match_code = 'K' WHERE id = ?", (iso(timedelta(hours=-3, minutes=-1)), ids[0]))
    conn.commit(); conn.close()
    c = app_module.get_db(); app_module.settle_finished_rounds_if_needed(c); c.close()
    assert db_one(app_module, "SELECT status FROM scrim_rounds WHERE id = ?", ids[0])["status"] == "completed"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE type = 'placement_missing'")["c"] == 0
    login_as(client, "p1")
    assert client.get(f"/api/matches/{ids[0]}").get_json()["match"]["resultsPending"] is True


def test_keep_double_also_counts_a_team_that_already_qualified_earlier_that_day(app_module, client):
    final = _make_format_tournament(app_module, client, "final", 1)
    q = _make_format_tournament(app_module, client, "qualifier", 2, finalId=final["id"])
    teams = _duos(app_module, q, ["A", "B", "C", "D", "E"])
    login_as(client, "admin_test_user")
    client.post(f"/api/admin/tournaments/{q['id']}/keep-double", json={"on": True, "overrides": {"2": 3}})
    _finish_game(app_module, q["id"], q["rounds"][0]["id"], {"A": 1, "B": 2}, teams)
    _finish_game(app_module, q["id"], q["rounds"][1]["id"], {"A": 1, "C": 2, "D": 3, "E": 4}, teams)
    shown = [(x["gameNo"], x["name"], bool(x.get("alreadyQualified"))) for x in
             client.get(f"/api/tournaments/{q['id']}").get_json()["tournament"]["qualified"]]
    assert (2, "A", True) in shown and (2, "C", False) in shown and (2, "D", False) in shown
    assert not any(n == "E" for _, n, _ in shown)
    finalists = sorted(x["name"] for x in client.get(f"/api/tournaments/{final['id']}").get_json()["tournament"]["qualified"])
    assert finalists == ["A", "B", "C", "D"]


def test_win_popup_lists_unseen_wins_once(app_module, client):
    make_user(app_module, "wn1")
    rid = make_round(app_module, status="completed")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid, placement) VALUES (?, 'wn1', 'accepted', 1, 2)", (rid,))
    conn.commit(); conn.close()
    c = app_module.get_db(); app_module.add_round_winnings(c, "wn1", 5, 1, "match_reward", str(rid)); c.commit(); c.close()
    login_as(client, "wn1")
    d = client.get("/api/wins/unseen").get_json()
    assert [(w["place"], w["amount"]) for w in d["wins"]] == [(2, 5)]
    assert client.post("/api/wins/seen", json={"upto": d["upto"]}).status_code == 200
    assert client.get("/api/wins/unseen").get_json()["wins"] == []


def test_admin_can_strike_a_double_winner_from_one_game(app_module, client):
    final = _make_format_tournament(app_module, client, "final", 1)
    q = _make_format_tournament(app_module, client, "qualifier", 2, finalId=final["id"])
    teams = _duos(app_module, q, ["A", "B", "C", "D"])
    login_as(client, "admin_test_user")
    client.post(f"/api/admin/tournaments/{q['id']}/keep-double",
                json={"on": False, "overrides": {"1": 1, "2": 3}, "skip": {"1": teams["A"][1]}})
    _finish_game(app_module, q["id"], q["rounds"][0]["id"], {"A": 1, "B": 2}, teams)
    _finish_game(app_module, q["id"], q["rounds"][1]["id"], {"A": 1, "C": 2, "D": 3}, teams)
    got = sorted((x["gameNo"], x["name"]) for x in client.get(f"/api/tournaments/{q['id']}").get_json()["tournament"]["qualified"])
    assert got == [(1, "B"), (2, "A"), (2, "C"), (2, "D")]


def test_typo_epic_claims_are_confirmed_automatically_only_when_unambiguous(app_module, client):
    rid = make_round(app_module, starts_at=iso(timedelta(hours=-1)), status="completed")
    for uid, name in (("cl1", "ACE Araking Bää"), ("cl2", "Max Power"), ("cl3", "Max Powers")):
        make_user(app_module, uid)
        conn = sqlite3.connect(app_module.DB_PATH)
        conn.execute("INSERT OR IGNORE INTO epic_connections (user_id, epic_account_id, display_name) VALUES (?, ?, ?)",
                     (uid, "pending-" + uid, name))
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, ?, 'accepted', 1)", (rid, uid))
        conn.commit(); conn.close()
    conn = sqlite3.connect(app_module.DB_PATH)
    e1, e2 = "a" * 32, "b" * 32
    conn.execute("INSERT INTO epic_claims (round_id, epic_id, epic_name, user_id, created_at) VALUES (?, ?, 'ACE Auraking bää', 'cl1', ?)", (rid, e1, iso(timedelta(0))))
    # "Max Power" im Spiel: zwei ähnliche Kandidaten -> nicht eindeutig, bleibt beim Admin
    for uid in ("cl2", "cl3"):
        conn.execute("INSERT INTO epic_claims (round_id, epic_id, epic_name, user_id, created_at) VALUES (?, ?, 'Max Power', ?, ?)", (rid, e2, uid, iso(timedelta(0))))
    conn.commit(); conn.close()
    c = app_module.get_db()
    with app_module._write_lock:
        assert app_module.auto_confirm_typo_claims(c, force=True) == 1
    c.commit(); c.close()
    assert db_one(app_module, "SELECT epic_account_id FROM epic_connections WHERE user_id = 'cl1'")["epic_account_id"] == e1
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM epic_claims WHERE status = 'open'")["c"] == 2


def test_gain_popup_includes_bonuses_and_final_qualification(app_module, client):
    final = _make_format_tournament(app_module, client, "final", 1)
    q = _make_format_tournament(app_module, client, "qualifier", 1, finalId=final["id"])
    teams = _duos(app_module, q, ["A", "B"])
    uid = teams["A"][1][0]
    _finish_game(app_module, q["id"], q["rounds"][0]["id"], {"A": 1, "B": 2}, teams)
    c = app_module.get_db(); app_module.add_credits(c, uid, 2, "qualifier_bonus", str(q["rounds"][0]["id"])); c.commit(); c.close()
    login_as(client, uid)
    d = client.get("/api/wins/unseen").get_json()
    assert [g["kind"] for g in d["gifts"]] == ["qualifier_bonus"] and len(d["quals"]) == 1 and d["quals"][0]["place"] == 1
    client.post("/api/wins/seen", json={"upto": d["upto"], "qualUpto": d["qualUpto"]})
    d = client.get("/api/wins/unseen").get_json()
    assert d["gifts"] == [] and d["quals"] == [] and d["wins"] == []


def test_my_code_ping_returns_the_latest_code_notification(app_module, client):
    make_user(app_module, "mc1")
    login_as(client, "mc1")
    assert client.get("/api/my-code").get_json()["id"] is None
    c = app_module.get_db()
    app_module.create_notification(c, "mc1", "match_code", "🔑 Code", "x", link="round:42")
    c.commit(); c.close()
    d = client.get("/api/my-code").get_json()
    assert d["id"] and d["roundId"] == 42



def test_free_tokens_exchange_10_for_2_payable(app_module, client):
    make_user(app_module, "fx1", credits=1)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE users SET free_credits = 25 WHERE id = 'fx1'")
    conn.commit(); conn.close()
    login_as(client, "fx1")
    assert client.post("/api/shop/free-exchange", json={"packs": 3}).status_code == 400   # 30 nötig
    d = client.post("/api/shop/free-exchange", json={"packs": 2}).get_json()
    assert (d["credits"], d["freeCredits"]) == (5, 5)


def test_admin_round_notice_is_sticky_for_registered_players(app_module, client):
    make_user(app_module, "stk1")
    make_user(app_module, "stk2")
    round_id = make_round(app_module)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'stk1', 'accepted', 0)", (round_id,))
    conn.commit()
    conn.close()

    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{round_id}/notice", json={"title": "Verschoben", "body": "Morgen 21:15"})
    assert res.status_code == 200 and res.get_json()["recipients"] == 1

    login_as(client, "stk1")
    n = [n for n in client.get("/api/notifications").get_json()["notifications"] if n["title"] == "Verschoben"]
    assert len(n) == 1 and n[0]["type"] == "sticky_notice" and n[0]["popped"] is False
    login_as(client, "stk2")
    assert not any(n["title"] == "Verschoben" for n in client.get("/api/notifications").get_json()["notifications"])


def test_sticky_reminder_clears_when_round_is_over(app_module, client):
    make_user(app_module, "stk3")
    round_id = make_round(app_module)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO notifications (user_id, type, title, link) VALUES ('stk3', 'round_reminder', 'In 1 Std.', ?)",
                 (f"round:{round_id}",))
    conn.commit()
    login_as(client, "stk3")
    n = [n for n in client.get("/api/notifications").get_json()["notifications"] if n["title"] == "In 1 Std."]
    assert n[0]["popped"] is False
    conn.execute("UPDATE scrim_rounds SET status = 'completed' WHERE id = ?", (round_id,))
    conn.commit()
    conn.close()
    n = [n for n in client.get("/api/notifications").get_json()["notifications"] if n["title"] == "In 1 Std."]
    assert n[0]["popped"] is True


def test_admin_upload_token_only_for_admins_and_admin_replay(app_module, client):
    make_user(app_module, "tokuser")
    round_id = make_round(app_module)
    login_as(client, "admin_test_user")
    tok = client.post("/api/admin/upload-token").get_json()["token"]
    anon = app_module.app.test_client()
    # Gültiger Schlüssel kommt am Login vorbei (scheitert erst an der fehlenden Datei)
    res = anon.post(f"/api/admin/matches/{round_id}/admin-replay", headers={"X-Admin-Upload-Token": tok})
    assert res.status_code == 400
    res = anon.post(f"/api/admin/matches/{round_id}/admin-replay", headers={"X-Admin-Upload-Token": tok + "x"})
    assert res.status_code == 401
    res = anon.post(f"/api/admin/matches/{round_id}/admin-replay")
    assert res.status_code == 401
    login_as(client, "tokuser")
    assert client.post("/api/admin/upload-token").status_code == 403


def test_admin_round_notice_update_changes_text_in_place(app_module, client):
    make_user(app_module, "stk4")
    round_id = make_round(app_module)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'stk4', 'accepted', 0)", (round_id,))
    conn.commit()
    conn.close()
    login_as(client, "admin_test_user")
    client.post(f"/api/admin/matches/{round_id}/notice", json={"title": "Lang", "body": "sehr lang"})
    res = client.post(f"/api/admin/matches/{round_id}/notice", json={"title": "Kurz", "body": "kurz", "update": True})
    assert res.get_json()["updated"] == 1
    login_as(client, "stk4")
    titles = [n["title"] for n in client.get("/api/notifications").get_json()["notifications"] if n["type"] == "sticky_notice"]
    assert titles == ["Kurz"]


def test_earlier_final_qualifiers_lists_users_with_game_time(app_module):
    conn = app_module.get_db()
    conn.execute("INSERT INTO tournaments (id, title, games, final_id, placement_json) VALUES (9901, 'Q1', 1, 9900, '{}')")
    rid = conn.execute("INSERT INTO scrim_rounds (mode, region, starts_at, max_players, entry_fee, status, team_size) "
                       "VALUES ('Duo', 'EU', '2026-12-17 18:00:00', 100, 0, 'completed', 2)").lastrowid
    conn.execute("INSERT INTO tournament_qualifications (qualifier_id, round_id, game_no, entrant, user_ids, place, created_at) "
                 "VALUES (9901, ?, 2, 't1', '[\"eq1\", \"eq2\"]', 1, '2026-12-17 18:30:00')", (rid,))
    trow = conn.execute("SELECT * FROM tournaments WHERE id = 9901").fetchone()
    out = app_module.earlier_final_qualifiers(conn, trow)
    conn.close()
    assert out["eq1"]["startsAt"] == "2026-12-17 18:00:00" and out["eq2"]["gameNo"] == 2


def test_service_worker_and_maintenance_page_are_served(client):
    res = client.get("/sw.js")
    assert res.status_code == 200 and b"maintenancePage" in res.data
    assert res.headers["Service-Worker-Allowed"] == "/"
    res = client.get("/wartung")
    assert res.status_code == 200 and "Kurze Wartung".encode() in res.data


def test_client_tokens_report_active_by_last_contact(app_module, client):
    make_user(app_module, "ctaact")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO client_tokens (user_id, token, last_used_at) VALUES ('ctaact', 'tok_cta_active_xxxxxxxxxxxx', datetime('now', '-1 minutes'))")
    conn.commit()
    login_as(client, "ctaact")
    assert client.get("/api/client/tokens").get_json()["tokens"][0]["active"] is True
    conn.execute("UPDATE client_tokens SET last_used_at = datetime('now', '-10 minutes') WHERE user_id = 'ctaact'")
    conn.commit()
    conn.close()
    assert client.get("/api/client/tokens").get_json()["tokens"][0]["active"] is False


def test_admin_round_online_counts_registered_players_seen_recently(app_module, client):
    for u in ("onl1", "onl2", "onl3"):
        make_user(app_module, u)
    later = make_round(app_module, starts_at=iso(timedelta(hours=2)))     # normal: 3 Min.
    soon = make_round(app_module, starts_at=iso(timedelta(minutes=10)))   # LIVE: 75 s
    conn = sqlite3.connect(app_module.DB_PATH)
    for rid in (later, soon):
        for u in ("onl1", "onl2", "onl3"):
            conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, ?, 'accepted', 0)", (rid, u))
    conn.commit()
    conn.close()
    import time as _t
    app_module._last_seen_users["onl1"] = _t.time()           # gerade da
    app_module._last_seen_users["onl2"] = _t.time() - 600     # weg
    app_module._last_seen_users["onl3"] = _t.time() - 100     # vor 100 s
    login_as(client, "admin_test_user")
    data = client.get("/api/admin/matches/online").get_json()
    assert data["online"].get(str(later)) == 2 and later not in data["live"]
    assert data["online"].get(str(soon)) == 1 and soon in data["live"]
    m = {m["id"]: m for m in client.get("/api/admin/matches").get_json()["matches"]}
    assert m[soon]["onlineNow"] == 1 and m[soon]["onlineLive"] is True


def test_paid_round_registration_always_open(app_module, client):
    login_as(client, "admin_test_user")
    start = iso(timedelta(days=3))
    opens = iso(timedelta(days=2))
    paid = client.post("/api/admin/matches", json={"startsAt": start, "entryFee": 2, "registrationOpensAt": opens}).get_json()
    free = client.post("/api/admin/matches", json={"startsAt": start, "entryFee": 0, "registrationOpensAt": opens}).get_json()
    assert paid["registrationOpensAt"] is None
    assert free["registrationOpensAt"] == opens


def test_qualifier_adjust_drops_unstarted_games_and_sets_top_n(app_module, client):
    conn = app_module.get_db()
    conn.execute("INSERT INTO tournaments (id, title, games, format, qualify_per_game, placement_json) "
                 "VALUES (9950, 'Q', 4, 'qualifier', 2, '{}')")
    ids = []
    for no, status, code in ((1, 'completed', '1111'), (2, 'open', '2222'), (3, 'open', None), (4, 'open', None)):
        ids.append(conn.execute(
            "INSERT INTO scrim_rounds (mode, region, starts_at, max_players, entry_fee, status, team_size, "
            "tournament_id, game_no, match_code) VALUES ('Duo', 'EU', ?, 100, 0, ?, 2, 9950, ?, ?)",
            (iso(timedelta(minutes=no * 35)), status, no, code)).lastrowid)
    conn.commit()
    conn.close()
    login_as(client, "admin_test_user")
    # Spiel mit Code darf nicht gestrichen werden
    assert client.post("/api/admin/tournaments/9950/qualifier-adjust", json={"games": 1}).status_code == 400
    res = client.post("/api/admin/tournaments/9950/qualifier-adjust", json={"games": 3, "qualifyPerGame": 3}).get_json()
    assert res["dropped"] == [ids[3]]
    conn = app_module.get_db()
    trow = conn.execute("SELECT * FROM tournaments WHERE id = 9950").fetchone()
    assert trow["games"] == 3
    assert app_module.qualify_count(trow, 1) == 2      # schon gewertet: bleibt
    assert app_module.qualify_count(trow, 2) == 3 and app_module.qualify_count(trow, 3) == 3
    assert conn.execute("SELECT COUNT(*) FROM scrim_rounds WHERE tournament_id = 9950").fetchone()[0] == 3
    conn.close()


def test_oauth_state_survives_double_start_and_duplicate_callback(app_module):
    with app_module.app.test_request_context("/"):
        first = app_module.oauth_new_state()     # z. B. erst Discord ...
        second = app_module.oauth_new_state()    # ... dann Google (oder Chrome lädt doppelt)
        assert app_module.oauth_state_ok(first)  # der erste Rücksprung klappt trotzdem
        assert not app_module.oauth_state_ok(first)   # jeder state nur einmal
        assert app_module.oauth_state_ok(second)
        assert not app_module.oauth_state_ok("erfunden")
    app_module.oauth_remember_code("CODE1", "S1", "u1", "/?login=success")
    assert app_module.oauth_recent_code("CODE1", "S1")[0] == "u1"
    assert app_module.oauth_recent_code("CODE1", "ANDERS") is None
    assert app_module.oauth_recent_code("CODE2", "S1") is None


def test_admin_round_notice_replace_hides_older_notice(app_module, client):
    make_user(app_module, "stk5")
    round_id = make_round(app_module)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'stk5', 'accepted', 0)", (round_id,))
    conn.commit()
    conn.close()
    login_as(client, "admin_test_user")
    client.post(f"/api/admin/matches/{round_id}/notice", json={"title": "Alt", "body": "x"})
    client.post(f"/api/admin/matches/{round_id}/notice", json={"title": "Neu", "body": "y", "replace": True})
    login_as(client, "stk5")
    ns = {n["title"]: n for n in client.get("/api/notifications").get_json()["notifications"] if n["type"] == "sticky_notice"}
    assert ns["Alt"]["popped"] is True and ns["Neu"]["popped"] is False


def test_drop_empty_game_renumbers_and_appends_new_game(app_module, client):
    make_user(app_module, "dg1")
    conn = app_module.get_db()
    conn.execute("INSERT INTO tournaments (id, title, games, format, qualify_per_game, placement_json, interval_minutes) "
                 "VALUES (9960, 'Q', 3, 'qualifier', 3, '{}', 35)")
    ids = []
    for no, status, code in ((1, 'completed', None), (2, 'completed', '2222'), (3, 'open', None)):
        rid = conn.execute(
            "INSERT INTO scrim_rounds (mode, region, starts_at, max_players, entry_fee, status, team_size, "
            "tournament_id, game_no, match_code) VALUES ('Duo', 'EU', ?, 100, 0, ?, 2, 9960, ?, ?)",
            (iso(timedelta(minutes=no * 35)), status, no, code)).lastrowid
        ids.append(rid)
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'dg1', 'accepted', 0)", (rid,))
    conn.execute("INSERT INTO tournament_qualifications (qualifier_id, round_id, game_no, entrant, user_ids, place, created_at) "
                 "VALUES (9960, ?, 2, 't', '[\"x\"]', 1, '2026-12-18 18:00:00')", (ids[1],))
    conn.commit()
    conn.close()
    login_as(client, "admin_test_user")
    assert client.post("/api/admin/tournaments/9960/drop-empty-game", json={"gameNo": 2}).status_code == 400
    res = client.post("/api/admin/tournaments/9960/drop-empty-game", json={"gameNo": 1}).get_json()
    assert res["removed"] == ids[0] and res["added"]["gameNo"] == 3 and res["added"]["players"] == 1
    conn = app_module.get_db()
    nos = [(r["id"], r["game_no"]) for r in conn.execute("SELECT id, game_no FROM scrim_rounds WHERE tournament_id = 9960 ORDER BY game_no")]
    assert nos == [(ids[1], 1), (ids[2], 2), (res["added"]["id"], 3)]
    assert conn.execute("SELECT game_no FROM tournament_qualifications WHERE qualifier_id = 9960").fetchone()[0] == 1
    conn.close()


def test_tournament_follow_up_game_announced_when_previous_game_is_over(app_module, client):
    make_user(app_module, "nx1")
    conn = app_module.get_db()
    conn.execute("INSERT INTO tournaments (id, title, games, format, placement_json) VALUES (9970, 'Cup', 2, 'qualifier', '{}')")
    g1 = conn.execute("INSERT INTO scrim_rounds (mode, region, starts_at, max_players, entry_fee, status, team_size, "
                      "tournament_id, game_no, match_code, title) VALUES ('Solo', 'EU', ?, 100, 0, 'open', 1, 9970, 1, 'A', 'Cup')",
                      (iso(timedelta(minutes=-20)),)).lastrowid
    g2 = conn.execute("INSERT INTO scrim_rounds (mode, region, starts_at, max_players, entry_fee, status, team_size, "
                      "tournament_id, game_no, title) VALUES ('Solo', 'EU', ?, 100, 0, 'open', 1, 9970, 2, 'Cup')",
                      (iso(timedelta(minutes=3)),)).lastrowid
    for g in (g1, g2):
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'nx1', 'accepted', 0)", (g,))
    conn.commit()
    titles = lambda: [r["title"] for r in conn.execute("SELECT title FROM notifications WHERE user_id = 'nx1' AND link = ?", (f"round:{g2}",))]
    app_module._send_round_reminders(conn)
    assert titles() == []                     # Spiel 1 läuft noch: keine Uhrzeit-Erinnerung für Spiel 2
    conn.execute("UPDATE scrim_rounds SET finished_at = ? WHERE id = ?", (iso(timedelta(0)), g1))
    app_module._send_round_reminders(conn)
    assert titles() == ["🎮 Cup · Spiel 2 startet gleich"]
    conn.execute("UPDATE scrim_rounds SET match_code = 'B' WHERE id = ?", (g2,))
    app_module._send_round_reminders(conn)
    assert titles() == []                     # Code ist da -> Meldung erledigt
    conn.close()


def test_admin_stuck_invites_joins_solo_registered_invitees(app_module, client):
    rid = _solo_into_duo(app_module, client, ["sti1", "sti2"])
    for u in ("sti1", "sti2"):
        login_as(client, u)
        assert client.post(f"/api/matches/{rid}/join", json={}).status_code == 200
    # Alte Lage: Einladung hängt, obwohl sti2 schon allein angemeldet ist
    team1 = db_one(app_module, "SELECT team_id FROM scrim_participants WHERE round_id=? AND user_id='sti1'", rid)["team_id"]
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO round_team_invites (round_id, team_id, inviter_id, invitee_id, created_at) VALUES (?, ?, 'sti1', 'sti2', ?)",
                 (rid, team1, iso(timedelta(0))))
    conn.commit(); conn.close()
    login_as(client, "admin_test_user")
    lst = client.get("/api/admin/stuck-invites").get_json()["invites"]
    assert [(i["roundId"]) for i in lst] == [rid]
    res = client.post("/api/admin/stuck-invites").get_json()
    assert len(res["joined"]) == 1 and res["failed"] == []
    assert db_one(app_module, "SELECT COUNT(DISTINCT team_id) AS c FROM scrim_participants WHERE round_id=?", rid)["c"] == 1
    assert client.get("/api/admin/stuck-invites").get_json()["invites"] == []


def test_admin_balance_exact_token_counts_and_guthaben_cleanup(app_module, client):
    make_user(app_module, "bh1", credits=1)
    make_user(app_module, "bh2", credits=2)
    make_user(app_module, "bh3", credits=3)
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE users SET guthaben_cents = 4400 WHERE id = 'bh3'")
    conn.commit(); conn.close()
    login_as(client, "admin_test_user")
    hold = {h["label"]: h["count"] for h in client.get("/api/admin/balance").get_json()["holders"]}
    assert hold.get("1", 0) >= 1 and hold.get("2", 0) >= 1 and hold.get("3", 0) >= 1    # nicht mehr aufgerundet
    lst = client.get("/api/admin/guthaben").get_json()["holders"]
    assert any(h["userId"] == "bh3" and h["cents"] == 4400 for h in lst)
    client.post("/api/admin/guthaben", json={"userIds": ["bh3"]})
    assert db_one(app_module, "SELECT guthaben_cents FROM users WHERE id='bh3'")["guthaben_cents"] == 0
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='bh3'")["c"] == 0


def test_game_win_prize_split_between_two_winners(app_module, client):
    # Storm Split: zwei Sieger in Spiel 1 -> beide Platz 1, der Spielsieg-Preis (10) wird geteilt (je 5)
    rid, t = _make_tournament(app_module, client)
    ids = [r["id"] for r in t["rounds"]]
    login_as(client, "admin_test_user")
    client.post(f"/api/admin/tournaments/{t['id']}", json={"gameWinPrize": 10, "prizeBreakdown": "0"})
    client.post(f"/api/admin/matches/{ids[0]}/results",
                json={"placements": [{"userId": "p1", "placement": 1}, {"userId": "p2", "placement": 1}, {"userId": "p3", "placement": 3}]})
    conn = app_module.get_db()
    trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (t["id"],)).fetchone()
    _, rows = app_module.tournament_standings(conn, trow)
    conn.close()
    win = {r["userId"]: r["winPrize"] for r in rows}
    assert win["p1"] == 5 and win["p2"] == 5 and win.get("p3", 0) == 0
    # sofort nach dem Spiel ausgezahlt, mit Gewinn-Fenster
    assert db_one(app_module, "SELECT credits FROM users WHERE id='p1'")["credits"] == 5
    assert db_one(app_module, "SELECT credits FROM users WHERE id='p3'")["credits"] == 0
    login_as(client, "p1")
    w = client.get("/api/wins/unseen").get_json()["wins"]
    assert w and w[0]["amount"] == 5 and "Spiel 1" in w[0]["title"]


def test_disqualify_team_for_one_game(app_module, client):
    rid, t = _make_tournament(app_module, client)
    ids = [r["id"] for r in t["rounds"]]
    login_as(client, "admin_test_user")
    client.post(f"/api/admin/matches/{ids[0]}/results",
                json={"placements": [{"userId": "p1", "placement": 1}, {"userId": "p2", "placement": 2}, {"userId": "p3", "placement": 3}]})
    res = client.post(f"/api/admin/matches/{ids[0]}/disqualify", json={"usernames": ["p2"], "reason": "Fahrzeug benutzt"})
    assert res.status_code == 200, res.get_json()
    assert db_one(app_module, "SELECT placement, dq_reason FROM scrim_participants WHERE round_id=? AND user_id='p2'", ids[0])["placement"] is None
    # niemand rückt auf
    assert db_one(app_module, "SELECT placement FROM scrim_participants WHERE round_id=? AND user_id='p3'", ids[0])["placement"] == 3
    login_as(client, "p2")
    d = client.get(f"/api/matches/{ids[0]}").get_json()
    mine = d.get("myLeaderboardEntry") or {}
    assert "Fahrzeug benutzt" in (mine.get("issueText") or "")
    # Spielsieg aberkannt: Prämie zurück
    login_as(client, "admin_test_user")
    client.post(f"/api/admin/tournaments/{t['id']}", json={"gameWinPrize": 10})
    client.post(f"/api/admin/matches/{ids[0]}/disqualify", json={"usernames": ["p2"], "undo": True})
    client.post(f"/api/admin/matches/{ids[0]}/results",
                json={"placements": [{"userId": "p1", "placement": 1}, {"userId": "p2", "placement": 2}, {"userId": "p3", "placement": 3}]})
    assert db_one(app_module, "SELECT credits FROM users WHERE id='p1'")["credits"] == 10
    client.post(f"/api/admin/matches/{ids[0]}/disqualify", json={"usernames": ["p1"], "reason": "Verbotenes Item", "public": True})
    assert db_one(app_module, "SELECT credits FROM users WHERE id='p1'")["credits"] == 0


def test_point_factors_double_placement_points_of_chosen_games(app_module, client):
    rid, t = _make_tournament(app_module, client)
    ids = [r["id"] for r in t["rounds"]]
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/tournaments/{t['id']}/point-factors", json={"factors": {"2": 2}}).status_code == 200
    for gid in ids[:2]:
        client.post(f"/api/admin/matches/{gid}/results", json={"placements": [{"userId": "p1", "placement": 1}]})
    conn = app_module.get_db()
    trow = conn.execute("SELECT * FROM tournaments WHERE id = ?", (t["id"],)).fetchone()
    pts = {int(k): v for k, v in json.loads(trow["placement_json"]).items()}
    _, rows = app_module.tournament_standings(conn, trow)
    conn.close()
    p1 = next(r for r in rows if r["userId"] == "p1")
    assert p1["games"][1]["points"] == pts[1] and p1["games"][2]["points"] == 2 * pts[1]


def test_cancelled_round_with_players_stays_24h_then_moves_to_finished(app_module, client):
    rid = make_round(app_module, entry_fee=0)
    make_user(app_module, "c1")
    link_epic(app_module, "c1", _epic("c1"))
    login_as(client, "c1")
    assert client.post(f"/api/matches/{rid}/join").status_code == 200, client.post(f"/api/matches/{rid}/join").get_json()
    _admin_cancel(app_module, rid, "aufgrund zu wenig Spieler")
    login_as(client, "c1")
    m = next(x for x in client.get("/api/matches").get_json()["matches"] if x["id"] == rid)
    assert m["phase"] == "cancelled" and m["cancelReason"] == "aufgrund zu wenig Spieler" and m["playerCount"] == 1
    assert rid not in [x["id"] for x in client.get("/api/matches?status=completed").get_json()["matches"]]
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("UPDATE scrim_rounds SET cancelled_at = ? WHERE id = ?", (iso(timedelta(hours=-25)), rid))
    conn.commit()
    conn.close()
    assert rid not in [x["id"] for x in client.get("/api/matches").get_json()["matches"]]
    assert rid in [x["id"] for x in client.get("/api/matches?status=completed").get_json()["matches"]]


def test_cancel_label_short_in_card_full_reason_as_sticky_popup(app_module, client):
    """Absage: kurzes Stichwort für die rote Pille, der ganze Grund kommt als Pop-up,
    das stehen bleibt, bis man es selbst wegdrückt (auch wenn die Runde nicht mehr offen ist)."""
    rid = make_round(app_module, entry_fee=0)
    make_user(app_module, "cl1")
    link_epic(app_module, "cl1", _epic("cl1"))
    login_as(client, "cl1")
    assert client.post(f"/api/matches/{rid}/join").status_code == 200
    long = "Durch zu wenig Spieler müssen wir die Money Runde für Heute leider absagen. Tut uns leid"
    admin = app_module.app.test_client()
    login_as(admin, "admin_test_user")
    assert admin.post(f"/api/admin/matches/{rid}/cancel", json={"reason": long, "label": "Zu wenig Spieler"}).status_code == 200
    login_as(client, "cl1")
    m = next(x for x in client.get("/api/matches").get_json()["matches"] if x["id"] == rid)
    assert m["cancelLabel"] == "Zu wenig Spieler" and m["cancelReason"] == long
    d = client.get(f"/api/matches/{rid}").get_json()["match"]
    assert d["cancelLabel"] == "Zu wenig Spieler" and d["cancelReason"] == long
    for _ in range(2):   # zweimal abrufen: die Absage darf nicht von selbst verschwinden
        n = next(x for x in client.get("/api/notifications").get_json()["notifications"] if x["type"] == "round_cancelled")
    assert "abgesagt – Zu wenig Spieler" in n["title"] and long in n["body"] and not n["popped"]
    client.post("/api/notifications/popped", json={"ids": [n["id"]]})
    n = next(x for x in client.get("/api/notifications").get_json()["notifications"] if x["id"] == n["id"])
    assert n["popped"]


def test_cancel_label_derived_from_old_reasons():
    import app as app_mod
    f = app_mod.cancel_label_for
    assert f("Durch zu wenig Spieler müssen wir die Money Runde für Heute leider absagen. Tut uns leid") == "Zu wenig Spieler"
    assert f("aufgrund zu wenig Spieler") == "Zu wenig Spieler"
    assert f("Fortnite ist gerade down, sorry!") == "Fortnite-Störung"
    assert f("Unser Server hatte einen Fehler") == "Technische Probleme"
    assert f("Die Runde wurde vom Veranstalter abgesagt.") == "Vom Veranstalter"
    assert f("Krankheit") == "Krankheit"
    assert f(None) is None
    assert f("egal", "Eigenes Stichwort das viel zu lang ist") == "Eigenes Stichwort das "[:22]


def test_admin_balance_holders_lists_players_and_sources(app_module, client):
    make_user(app_module, "h1")
    conn = app_module.get_db()
    app_module.add_credits(conn, "h1", 3, "match_reward", "999")
    conn.commit()
    conn.close()
    login_as(client, "admin_test_user")
    d = client.get("/api/admin/balance/holders?credits=3").get_json()
    p = next(x for x in d["players"] if x["userId"] == "h1")
    assert p["credits"] == 3 and p["sources"][0]["amount"] == 3


def test_replace_member_only_in_open_games(app_module, client):
    rid, t = _make_tournament(app_module, client)
    ids = [r["id"] for r in t["rounds"]]
    make_user(app_module, "sub1")
    login_as(client, "admin_test_user")
    client.post(f"/api/admin/matches/{ids[0]}/results", json={"placements": [{"userId": "p1", "placement": 1}]})
    res = client.post(f"/api/admin/tournaments/{t['id']}/replace-member", json={"oldUsername": "p1", "newUsername": "sub1"})
    assert res.status_code == 200, res.get_json()
    assert res.get_json()["games"] == [2, 3, 4]
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=? AND user_id='p1'", ids[0])["c"] == 1
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=? AND user_id='sub1'", ids[1])["c"] == 1
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM scrim_participants WHERE round_id=? AND user_id='p1'", ids[1])["c"] == 0


def test_admin_guthaben_back_to_tokens(app_module, client):
    make_user(app_module, "g1")
    conn = app_module.get_db()
    app_module.add_guthaben_cents(conn, "g1", 801, "manual_conversion", None)
    app_module.add_credits(conn, "g1", -6, "match_reward", "4")
    conn.commit()
    conn.close()
    login_as(client, "admin_test_user")
    assert client.post("/api/admin/guthaben", json={"userIds": ["g1"], "toTokens": True}).status_code == 200
    row = db_one(app_module, "SELECT credits, guthaben_cents FROM users WHERE id='g1'")
    assert row["credits"] == 2 and row["guthaben_cents"] == 0


def test_admin_add_player_late(app_module, client):
    rid = make_round(app_module, entry_fee=0)
    make_user(app_module, "late1")
    login_as(client, "admin_test_user")
    res = client.post(f"/api/admin/matches/{rid}/add-player", json={"username": "late1"})
    assert res.status_code == 200, res.get_json()
    assert db_one(app_module, "SELECT status FROM scrim_participants WHERE round_id=? AND user_id='late1'", rid)["status"] == "accepted"


def test_cheat_report_with_video_viewable_by_admin(app_module, client):
    import io
    make_user(app_module, "rep1")
    login_as(client, "rep1")
    res = client.post("/api/reports", data={"reportedName": "x", "description": "teaming",
                                            "video": (io.BytesIO(b"\x00\x00\x00\x18ftypmp42"), "clip.mp4")},
                      content_type="multipart/form-data")
    assert res.status_code == 200, res.get_json()
    login_as(client, "admin_test_user")
    r = client.get("/api/admin/reports").get_json()["reports"][0]
    assert r["videoUrl"] and client.get(r["videoUrl"]).status_code == 200


def test_guthaben_back_to_tokens_by_player(app_module, client):
    make_user(app_module, "gb1")
    conn = app_module.get_db()
    app_module.add_guthaben_cents(conn, "gb1", 1250, "manual_conversion", None)
    conn.commit(); conn.close()
    login_as(client, "gb1")
    assert client.post("/api/shop/guthaben-to-tokens", json={"amount": 13}).status_code == 400
    d = client.post("/api/shop/guthaben-to-tokens", json={"amount": 12}).get_json()
    assert d["credits"] == 12 and d["guthabenCents"] == 50


def test_leave_paid_solo_round_refunds_tokens(app_module, client):
    rid = make_round(app_module, entry_fee=2)
    make_user(app_module, "lv1")
    link_epic(app_module, "lv1", _epic("lv1"))
    conn = app_module.get_db()
    app_module.add_credits(conn, "lv1", 5, "test", None)
    conn.commit(); conn.close()
    login_as(client, "lv1")
    assert client.post(f"/api/matches/{rid}/join").status_code == 200
    assert db_one(app_module, "SELECT credits FROM users WHERE id='lv1'")["credits"] == 3
    d = client.post(f"/api/matches/{rid}/leave").get_json()
    assert d["ok"] and d["refunded"] == 2
    assert db_one(app_module, "SELECT credits FROM users WHERE id='lv1'")["credits"] == 5


def test_foreign_match_reason_for_single_rounds(app_module):
    row = {"tournament_id": None, "team_size": 1, "match_code_set_at": "2026-12-23 18:00:16"}
    class R(dict):
        def __getitem__(self, k): return dict.get(self, k)
    r = R(row)
    from datetime import datetime, timezone
    early = datetime(2026, 12, 23, 17, 59, 52, tzinfo=timezone.utc).replace(minute=57)
    assert app_module.foreign_match_reason(r, early, None)
    assert app_module.foreign_match_reason(r, datetime(2026, 12, 23, 18, 9, tzinfo=timezone.utc), "Playlist_Habanero_Sunflower_Duos")
    assert app_module.foreign_match_reason(r, datetime(2026, 12, 23, 18, 9, tzinfo=timezone.utc), "Playlist_Showdown_CTS_Solo") is None


def test_replay_request_keeps_round_open_and_notifies(app_module, client):
    rid = make_round(app_module, entry_fee=0, starts_at=iso(timedelta(hours=-1)))
    make_user(app_module, "rq1")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'rq1', 'accepted', 1)", (rid,))
    conn.execute("UPDATE scrim_rounds SET status='completed', match_code='X', match_code_set_at=? WHERE id=?", (iso(timedelta(hours=-1)), rid))
    conn.commit(); conn.close()
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/matches/{rid}/replay-request", json={"on": True}).get_json()["notified"] == 1
    client.get("/api/matches")          # löst die automatischen Abschlüsse aus
    assert db_one(app_module, "SELECT status FROM scrim_rounds WHERE id=?", rid)["status"] == "open"
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM notifications WHERE user_id='rq1' AND type='replay_request'")["c"] == 1


def test_replay_for_completed_round_is_held_for_admin(app_module, client, monkeypatch):
    import io
    rid = make_round(app_module, entry_fee=0, starts_at=iso(timedelta(days=-2)))
    make_user(app_module, "hold1")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'hold1', 'accepted', 1)", (rid,))
    conn.execute("UPDATE scrim_rounds SET status='completed' WHERE id=?", (rid,))
    conn.commit(); conn.close()
    monkeypatch.setattr(app_module, "replay_is_live", lambda p: False)
    login_as(client, "hold1")
    res = client.post(f"/api/matches/{rid}/replay", data={"replay": (io.BytesIO(b"x" * 100), "UnsavedReplay.replay")},
                      content_type="multipart/form-data")
    assert res.status_code == 200, res.get_json()
    assert res.get_json()["held"] is True
    assert db_one(app_module, "SELECT status FROM manual_replay_uploads WHERE round_id=?", rid)["status"] == "held"


def test_replay_matches_expectation(app_module):
    exp = {"players": 3, "epicIds": ["aa", "bb"]}
    good = {"eliminations": [{"eliminated": "cc", "eliminator": "aa"}, {"eliminated": "bb", "eliminator": "aa"}]}
    assert app_module.replay_matches_expectation(good, exp)[0]
    assert not app_module.replay_matches_expectation({"eliminations": [{"eliminated": "cc", "eliminator": "aa"}]}, exp)[0]
    big = {"totalPlayers": 40, "eliminations": good["eliminations"]}
    assert not app_module.replay_matches_expectation(big, exp)[0]


def test_new_default_prize_tables_used_for_payout(app_module):
    app_module.NEW_PRIZE_DEFAULTS_FROM = "2000-01-01 00:00:00"
    free = make_round(app_module, entry_fee=0)
    paid = make_round(app_module, entry_fee=2)
    make_user(app_module, "np1")
    conn = app_module.get_db()
    for rid in (free, paid):
        conn.execute("INSERT INTO scrim_participants (round_id, user_id, status, entry_paid) VALUES (?, 'np1', 'accepted', 1)", (rid,))
    assert app_module.prize_share(conn, free, "np1", 1) == 5
    assert app_module.prize_share(conn, paid, "np1", 1) == 7
    conn.close()


def test_admin_can_edit_sent_support_reply(app_module, client):
    make_user(app_module, "su1")
    login_as(client, "su1")
    conn = sqlite3.connect(app_module.DB_PATH)
    conn.execute("INSERT INTO support_messages (user_id, subject, message, topic) VALUES ('su1', 'Frage', 'Hallo', 'general')")
    conn.commit(); mid = conn.execute("SELECT MAX(id) FROM support_messages").fetchone()[0]; conn.close()
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/support/{mid}", json={"reply": "Tippfehlr"}).status_code == 200
    d = client.post(f"/api/admin/support/{mid}", json={"editReply": "Tippfehler korrigiert"}).get_json()
    assert d["ok"] and d["notificationUpdated"]
    assert db_one(app_module, "SELECT reply FROM support_messages WHERE id=?", mid)["reply"] == "Tippfehler korrigiert"
    assert db_one(app_module, "SELECT body FROM notifications WHERE user_id='su1' AND type='support_reply'")["body"] == "Tippfehler korrigiert"


def test_admin_grant_tokens_by_username(app_module, client):
    make_user(app_module, "comp_user", username="Comp_Player")
    login_as(client, "admin_test_user")
    res = client.post("/api/admin/users/grant-tokens", json={"username": "comp_player", "amount": 2, "note": "Runden verschoben"})
    assert res.status_code == 200 and res.get_json()["amount"] == 2
    conn = app_module.get_db()
    assert app_module.get_credits(conn, "comp_user") == 2
    conn.close()
    assert client.post("/api/admin/users/grant-tokens", json={"username": "gibtsnicht", "amount": 2}).status_code == 404
    assert client.post("/api/admin/users/grant-tokens", json={"username": "comp_player", "amount": 500}).status_code == 400

    login_as(client, "comp_user")
    assert any("Entschädigung" in n["title"] for n in client.get("/api/notifications").get_json()["notifications"])
    gifts = client.get("/api/wins/unseen").get_json().get("gifts") or []
    assert any(g["kind"] == "admin_compensation" and g["amount"] == 2 for g in gifts)


def test_admin_grant_tokens_requires_admin(app_module, client):
    make_user(app_module, "comp_other", username="comp_other")
    login_as(client, "comp_other")
    res = client.post("/api/admin/users/grant-tokens", json={"username": "comp_other", "amount": 2})
    assert res.status_code in (401, 403)


# ---------------------------------------------------------------------------
# Nur noch Tokens: Auszahlung, Ablehnung, Plan-Kauf und Gratis-Tokens in allen Kombinationen
# ---------------------------------------------------------------------------

def test_paid_payout_cannot_be_rejected_and_rejected_cannot_be_approved(app_module, client):
    make_user(app_module, "tx1", credits=40)
    link_epic(app_module, "tx1", "e1" + "0" * 30, verified=True)
    login_as(client, "tx1")
    client.post("/api/payout/bank-details", json=BANK_DETAILS)
    assert client.post("/api/payout/request", json={"tokens": 10, "method": "bank"}).status_code == 200
    assert client.post("/api/payout/request", json={"tokens": 10, "method": "bank"}).status_code == 200
    a, b = [r[0] for r in sqlite3.connect(app_module.DB_PATH).execute(
        "SELECT id FROM payout_requests WHERE user_id='tx1' ORDER BY id").fetchall()]
    login_as(client, "admin_test_user")
    # a: genehmigt + ausgezahlt -> Ablehnen danach darf nichts zurückbuchen
    assert client.post(f"/api/admin/payout-requests/{a}", json={"status": "approved"}).status_code == 200
    assert client.post(f"/api/admin/payout-requests/{a}", json={"status": "paid"}).status_code == 200
    assert client.post(f"/api/admin/payout-requests/{a}", json={"status": "rejected"}).status_code == 400
    # b: abgelehnt (Tokens zurück) -> danach nicht mehr genehmigen/auszahlen
    assert client.post(f"/api/admin/payout-requests/{b}", json={"status": "rejected"}).status_code == 200
    assert client.post(f"/api/admin/payout-requests/{b}", json={"status": "approved"}).status_code == 400
    assert client.post(f"/api/admin/payout-requests/{b}", json={"status": "paid"}).status_code == 400
    assert db_one(app_module, "SELECT credits FROM users WHERE id='tx1'")["credits"] == 30   # 40 − 10 (a) − 10 (b) + 10 (b zurück)


def test_giftcard_rejection_refunds_card_value_plus_fee(app_module, client):
    make_user(app_module, "tx2", credits=30)
    link_epic(app_module, "tx2", "e2" + "0" * 30, verified=True)
    login_as(client, "tx2")
    assert client.post("/api/payout/request", json={"amountCents": 2000, "method": "giftcard", "giftBrand": "playstation"}).status_code == 200
    assert db_one(app_module, "SELECT credits FROM users WHERE id='tx2'")["credits"] == 9
    rid = db_one(app_module, "SELECT id FROM payout_requests WHERE user_id='tx2'")["id"]
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/payout-requests/{rid}", json={"status": "rejected"}).status_code == 200
    assert db_one(app_module, "SELECT credits FROM users WHERE id='tx2'")["credits"] == 30


def test_free_tokens_are_never_paid_out(app_module, client):
    make_user(app_module, "tx3", credits=3)
    sqlite3_conn = sqlite3.connect(app_module.DB_PATH)
    sqlite3_conn.execute("UPDATE users SET free_credits = 80 WHERE id='tx3'"); sqlite3_conn.commit(); sqlite3_conn.close()
    link_epic(app_module, "tx3", "e3" + "0" * 30, verified=True)
    login_as(client, "tx3")
    client.post("/api/payout/bank-details", json=BANK_DETAILS)
    assert client.post("/api/payout/request", json={"tokens": 10, "method": "bank"}).status_code == 400
    assert client.post("/api/payout/request", json={"amountCents": 1000, "method": "giftcard", "giftBrand": "xbox"}).status_code == 400
    row = db_one(app_module, "SELECT credits, free_credits FROM users WHERE id='tx3'")
    assert row["credits"] == 3 and row["free_credits"] == 80
    # 10 Gratis -> 2 auszahlbare: danach zählen nur die getauschten
    assert client.post("/api/shop/free-exchange", json={"packs": 4}).status_code == 200
    row = db_one(app_module, "SELECT credits, free_credits FROM users WHERE id='tx3'")
    assert row["credits"] == 11 and row["free_credits"] == 40
    assert client.post("/api/payout/request", json={"tokens": 11, "method": "bank"}).status_code == 200


def test_plan_purchase_is_idempotent_and_keeps_free_and_paid_tokens(app_module, client):
    make_user(app_module, "tx4", credits=5)
    c = sqlite3.connect(app_module.DB_PATH)
    c.execute("UPDATE users SET free_credits = 12 WHERE id='tx4'"); c.commit(); c.close()
    conn = app_module.get_db()
    app_module.grant_plan(conn, "tx4", "Großes Angebot", "cs_test_tx4")
    app_module.grant_plan(conn, "tx4", "Großes Angebot", "cs_test_tx4")     # Webhook + Rückkehr
    conn.commit(); conn.close()
    row = db_one(app_module, "SELECT credits, free_credits, plan_credits, snipes FROM users WHERE id='tx4'")
    assert row["credits"] == 15 and row["free_credits"] == 12 and row["plan_credits"] == 10 and row["snipes"] == 0
    assert db_one(app_module, "SELECT COUNT(*) AS c FROM user_plans WHERE user_id='tx4'")["c"] == 1


def test_plan_tokens_shrink_with_payout_and_entries_use_plan_tokens_first(app_module, client):
    make_user(app_module, "tx5", credits=0)
    conn = app_module.get_db()
    app_module.grant_plan(conn, "tx5", "Großes Angebot", "cs_test_tx5")          # +10 (Plan-Tokens)
    app_module.add_credits(conn, "tx5", 8, "tournament_reward", "t1")           # +8 Gewinn
    assert app_module.pay_entry(conn, "tx5", 2, 1) == "plan"
    conn.commit(); conn.close()
    row = db_one(app_module, "SELECT credits, plan_credits FROM users WHERE id='tx5'")
    assert row["credits"] == 16 and row["plan_credits"] == 8
    link_epic(app_module, "tx5", "e5" + "0" * 30, verified=True)
    login_as(client, "tx5")
    client.post("/api/payout/bank-details", json=BANK_DETAILS)
    assert client.post("/api/payout/request", json={"tokens": 12, "method": "bank"}).status_code == 200
    row = db_one(app_module, "SELECT credits, plan_credits FROM users WHERE id='tx5'")
    assert row["credits"] == 4 and row["plan_credits"] <= row["credits"]


def test_admin_grant_tokens_are_withdrawable(app_module, client):
    make_user(app_module, "tx6", username="tx6_name", credits=8)
    link_epic(app_module, "tx6", "e6" + "0" * 30, verified=True)
    login_as(client, "admin_test_user")
    assert client.post("/api/admin/users/grant-tokens", json={"username": "tx6_name", "amount": 2}).status_code == 200
    login_as(client, "tx6")
    client.post("/api/payout/bank-details", json=BANK_DETAILS)
    assert client.post("/api/payout/request", json={"tokens": 10, "method": "bank"}).status_code == 200


def test_payout_done_popup_with_code_sticky_notice_and_one_step(app_module, client):
    """Admin trägt den Kartencode direkt bei einer offenen Anfrage ein -> Spieler bekommt einmal
    das große Fenster (mit Code) und eine Meldung, die stehen bleibt; Wegklicken schließt beides."""
    make_user(app_module, "po1", credits=50)
    link_epic(app_module, "po1", "p1" + "0" * 30, verified=True)
    login_as(client, "po1")
    assert client.post("/api/payout/request", json={"amountCents": 2500, "method": "giftcard", "giftBrand": "playstation"}).status_code == 200
    rid = db_one(app_module, "SELECT id FROM payout_requests WHERE user_id='po1'")["id"]
    assert client.get("/api/payout/unseen").get_json()["payouts"] == []
    login_as(client, "admin_test_user")
    # zu kurzer Code -> abgelehnt; direkt aus "Ausstehend" mit Code -> erledigt
    assert client.post(f"/api/admin/payout-requests/{rid}", json={"status": "paid", "giftCode": "AB1"}).status_code == 400
    assert client.post(f"/api/admin/payout-requests/{rid}", json={"status": "paid", "giftCode": "PS12-AB34-CD56"}).status_code == 200
    assert db_one(app_module, "SELECT status FROM payout_requests WHERE id=?", rid)["status"] == "paid"
    row = next(r for r in client.get("/api/admin/payout-requests").get_json()["requests"] if r["id"] == rid)
    assert row["seenAt"] is None
    assert "payout_paid" in app_module.STICKY_NOTIF_TYPES
    login_as(client, "po1")
    po = client.get("/api/payout/unseen").get_json()["payouts"]
    assert len(po) == 1 and po[0]["giftCode"] == "PS12-AB34-CD56" and po[0]["giftLabel"] == "PlayStation Store" and po[0]["amountCents"] == 2500
    assert client.post("/api/payout/seen", json={"ids": [rid]}).status_code == 200
    assert client.get("/api/payout/unseen").get_json()["payouts"] == []
    assert db_one(app_module, "SELECT popped_at FROM notifications WHERE user_id='po1' AND type='payout_paid'")["popped_at"]
    login_as(client, "admin_test_user")
    assert next(r for r in client.get("/api/admin/payout-requests").get_json()["requests"] if r["id"] == rid)["seenAt"]


def test_bank_payout_done_popup_shows_iban_end_after_approval(app_module, client):
    make_user(app_module, "po2", credits=50)
    link_epic(app_module, "po2", "p2" + "0" * 30, verified=True)
    login_as(client, "po2")
    assert client.post("/api/payout/bank-details", json={"firstName": "Max", "lastName": "Muster", "iban": "DE89370400440532013000",
                                                        "addressLine1": "Weg 1", "postalCode": "10115", "city": "Berlin", "country": "DE"}).status_code == 200
    assert client.post("/api/payout/request", json={"amountCents": 1500}).status_code == 200
    rid = db_one(app_module, "SELECT id FROM payout_requests WHERE user_id='po2'")["id"]
    # anderer Spieler kann das Fenster nicht "wegklicken"
    make_user(app_module, "po3", credits=0)
    login_as(client, "po3")
    client.post("/api/payout/seen", json={"ids": [rid]})
    login_as(client, "admin_test_user")
    assert client.post(f"/api/admin/payout-requests/{rid}", json={"status": "paid"}).status_code == 400     # Überweisung: erst genehmigen
    assert client.post(f"/api/admin/payout-requests/{rid}", json={"status": "approved"}).status_code == 200
    assert client.get("/api/payout/unseen").get_json()["payouts"] == []
    assert client.post(f"/api/admin/payout-requests/{rid}", json={"status": "paid"}).status_code == 200
    login_as(client, "po2")
    po = client.get("/api/payout/unseen").get_json()["payouts"]
    assert len(po) == 1 and po[0]["method"] == "bank" and po[0]["ibanLast4"] == "3000" and po[0]["giftCode"] is None
    n = db_one(app_module, "SELECT title, body FROM notifications WHERE user_id='po2' AND type='payout_paid'")
    assert "überwiesen" in n["title"] and "Werktagen" in n["body"]


def test_finished_final_stays_listed_with_its_qualifier_days(app_module, client):
    """Let's Max: nach dem Turnier bleibt das Finale im Turniere-Tab -- und mit ihm die Quali-Tage der Serie
    (Rafael 2026-12-31: beim Klick aufs Turnier sollen auch die Qualifier zu sehen sein)."""
    ft, days = _series(app_module, client)
    old = (datetime.now(timezone.utc) - timedelta(days=20)).strftime("%Y-%m-%d %H:%M:%S")
    with app_module.get_db() as conn:
        conn.execute("UPDATE scrim_rounds SET status = 'completed', completed_at = ?, starts_at = ? WHERE tournament_id IS NOT NULL",
                     (old, old))
        conn.commit()
    matches = client.get("/api/matches?status=tournaments").get_json()["matches"]
    formats = [m["tournament"]["format"] for m in matches]
    assert formats.count("final") == 1 and formats.count("qualifier") == len(days) >= 1
    # Ist das Finale selbst aus der Liste gefallen, gehen auch seine Quali-Tage
    very_old = (datetime.now(timezone.utc) - timedelta(days=120)).strftime("%Y-%m-%d %H:%M:%S")
    with app_module.get_db() as conn:
        conn.execute("UPDATE scrim_rounds SET completed_at = ?, starts_at = ? WHERE tournament_id IS NOT NULL", (very_old, very_old))
        conn.commit()
    assert client.get("/api/matches?status=tournaments").get_json()["matches"] == []


def test_shared_place_split_zone_shares_prize_rounded_up(app_module, client):
    """Geteilte Zone: zwei Sieger auf Platz 1 teilen sich Platz 1 + 2 (5 + 4 = 9 -> je 5, aufgerundet);
    der Nächste ist Dritter und bekommt das Preisgeld von Platz 3."""
    login_as(client, "admin_test_user")
    r = client.post("/api/admin/matches", json={"startsAt": iso(timedelta(hours=2)), "teamSize": 1, "maxPlayers": 100,
                                                "minPlayers": 1, "entryFee": 0, "title": "Split", "prizeBreakdown": "5, 4, 3"}).get_json()
    rid = r["id"]
    for u in ("sz1", "sz2", "sz3"):
        make_user(app_module, u, credits=0)
        with app_module.get_db() as conn:
            conn.execute("INSERT INTO scrim_participants (round_id, user_id, status) VALUES (?, ?, 'accepted')", (rid, u))
            conn.commit()
    res = client.post(f"/api/admin/matches/{rid}/results", json={"placements": [
        {"userId": "sz1", "placement": 1}, {"userId": "sz2", "placement": 1}, {"userId": "sz3", "placement": 3}]})
    assert res.status_code == 200, res.get_json()
    won = {u: db_one(app_module, "SELECT credits_won FROM scrim_participants WHERE round_id = ? AND user_id = ?", rid, u)["credits_won"] for u in ("sz1", "sz2", "sz3")}
    assert won == {"sz1": 5, "sz2": 5, "sz3": 3}
    with app_module.get_db() as conn:
        assert app_module.shared_place_count(conn, conn.execute("SELECT * FROM scrim_rounds WHERE id = ?", (rid,)).fetchone(), 1) == 2
        # Drei Sieger: (5 + 4 + 3) / 3 = 4 je Spieler
        conn.execute("INSERT INTO round_lobby_players (round_id, epic_id, name, source, seen_at, place) VALUES (?, 'x1', 'A', 'replay', '2026-01-01', 1), "
                     "(?, 'x2', 'B', 'replay', '2026-01-01', 1), (?, 'x3', 'C', 'replay', '2026-01-01', 1)", (rid, rid, rid))
        conn.commit()
        assert app_module.prize_share(conn, rid, "sz1", 1) == 4
