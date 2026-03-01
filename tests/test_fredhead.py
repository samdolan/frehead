from fastapi.testclient import TestClient

from app.fredhead.main import create_app


def _slash_command(
    client: TestClient,
    *,
    text: str,
    team_id: str = "T_DEMO",
    user_id: str = "U_DEMO",
    user_name: str = "demo-user",
    channel_id: str = "C_DEMO",
):
    return client.post(
        "/slack/commands",
        data={
            "team_id": team_id,
            "user_id": user_id,
            "user_name": user_name,
            "channel_id": channel_id,
            "text": text,
        },
    )


def test_submit_requires_manager_kickoff(tmp_path, monkeypatch):
    monkeypatch.delenv("SLACK_SIGNING_SECRET", raising=False)
    monkeypatch.setenv("FREDHEAD_REMINDER_ENABLED", "false")
    monkeypatch.setenv("FREDHEAD_MANAGER_USER_IDS", "U_MANAGER")
    app = create_app(db_path=tmp_path / "fredhead_submit_requires_kickoff.sqlite3")
    client = TestClient(app)

    response = _slash_command(client, text="submit Prompt body", user_id="U_A")
    assert response.status_code == 409
    assert "not been kicked off" in response.json()["detail"]


def test_manager_kickoff_then_submit_loot_and_profile(tmp_path, monkeypatch):
    monkeypatch.delenv("SLACK_SIGNING_SECRET", raising=False)
    monkeypatch.setenv("FREDHEAD_REMINDER_ENABLED", "false")
    monkeypatch.setenv("FREDHEAD_MANAGER_USER_IDS", "U_MANAGER")
    app = create_app(db_path=tmp_path / "fredhead_manager_kickoff.sqlite3")
    client = TestClient(app)

    kickoff = _slash_command(client, text="kickoff", user_id="U_MANAGER")
    assert kickoff.status_code == 200
    assert "Round is live" in kickoff.json()["text"]

    submit = _slash_command(
        client,
        text="submit Context: x Goal: y Output: JSON",
        user_id="U_PROMPTER",
        user_name="prompter",
    )
    assert submit.status_code == 200
    assert "Saved `" in submit.json()["text"]

    loot = _slash_command(client, text="loot 25", user_id="U_BACKER")
    assert loot.status_code == 200
    assert "Loot boost: +25.00" in loot.json()["text"]

    profile = _slash_command(client, text="profile", user_id="U_PROMPTER")
    assert profile.status_code == 200
    assert "points=" in profile.json()["text"]


def test_non_manager_cannot_kickoff_or_finalize(tmp_path, monkeypatch):
    monkeypatch.delenv("SLACK_SIGNING_SECRET", raising=False)
    monkeypatch.setenv("FREDHEAD_REMINDER_ENABLED", "false")
    monkeypatch.setenv("FREDHEAD_MANAGER_USER_IDS", "U_MANAGER")
    app = create_app(db_path=tmp_path / "fredhead_non_manager.sqlite3")
    client = TestClient(app)

    kickoff = _slash_command(client, text="kickoff", user_id="U_NOT_MANAGER")
    assert kickoff.status_code == 403
    assert "Only team managers" in kickoff.json()["detail"]

    finalize = _slash_command(client, text="finalize", user_id="U_NOT_MANAGER")
    assert finalize.status_code == 403
    assert "Only team managers" in finalize.json()["detail"]


def test_finalize_closes_day_and_blocks_new_submissions(tmp_path, monkeypatch):
    monkeypatch.delenv("SLACK_SIGNING_SECRET", raising=False)
    monkeypatch.setenv("FREDHEAD_REMINDER_ENABLED", "false")
    monkeypatch.setenv("FREDHEAD_MANAGER_USER_IDS", "U_MANAGER")
    monkeypatch.setenv("FREDHEAD_PLATFORM_CUT_PCT", "0.20")
    app = create_app(db_path=tmp_path / "fredhead_finalize.sqlite3")
    client = TestClient(app)

    assert _slash_command(client, text="kickoff", user_id="U_MANAGER").status_code == 200
    assert (
        _slash_command(
            client,
            text="submit Context Goal Constraints Output JSON",
            user_id="U_PROMPTER",
        ).status_code
        == 200
    )
    assert _slash_command(client, text="loot 30", user_id="U_BACKER").status_code == 200

    finalize = _slash_command(client, text="finalize", user_id="U_MANAGER")
    assert finalize.status_code == 200
    assert "Round closed" in finalize.json()["text"]
    assert "fee=" in finalize.json()["text"]
    assert "payout=" in finalize.json()["text"]

    submit_after = _slash_command(
        client,
        text="submit another prompt",
        user_id="U_PROMPTER",
    )
    assert submit_after.status_code == 409
    assert "already finalized" in submit_after.json()["detail"]


def test_manager_can_set_team_timezone(tmp_path, monkeypatch):
    monkeypatch.delenv("SLACK_SIGNING_SECRET", raising=False)
    monkeypatch.setenv("FREDHEAD_REMINDER_ENABLED", "false")
    monkeypatch.setenv("FREDHEAD_MANAGER_USER_IDS", "U_MANAGER")
    app = create_app(db_path=tmp_path / "fredhead_timezone.sqlite3")
    client = TestClient(app)

    response = _slash_command(
        client,
        text="set-tz America/New_York",
        user_id="U_MANAGER",
        team_id="T_TZ",
    )
    assert response.status_code == 200
    assert "America/New_York" in response.json()["text"]

    leaderboard = client.get("/leaderboard", params={"team_id": "T_TZ"})
    assert leaderboard.status_code == 200
    assert leaderboard.json()["timezone"] == "America/New_York"


def test_oauth_install_endpoint_requires_config(tmp_path, monkeypatch):
    monkeypatch.delenv("SLACK_CLIENT_ID", raising=False)
    monkeypatch.delenv("SLACK_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("SLACK_OAUTH_REDIRECT_URI", raising=False)
    monkeypatch.setenv("FREDHEAD_REMINDER_ENABLED", "false")
    app = create_app(db_path=tmp_path / "fredhead_oauth_requires_config.sqlite3")
    client = TestClient(app)

    response = client.get("/slack/install")
    assert response.status_code == 503
    assert "not configured" in response.json()["detail"]


def test_admin_can_add_manager_for_team(tmp_path, monkeypatch):
    monkeypatch.delenv("SLACK_SIGNING_SECRET", raising=False)
    monkeypatch.setenv("FREDHEAD_REMINDER_ENABLED", "false")
    monkeypatch.setenv("FREDHEAD_MANAGER_USER_IDS", "")
    monkeypatch.setenv("FREDHEAD_ADMIN_KEY", "secret-admin")
    app = create_app(db_path=tmp_path / "fredhead_admin_manager.sqlite3")
    client = TestClient(app)

    add_manager = client.post(
        "/admin/teams/T_ADMIN/managers/U_NEW_MANAGER",
        headers={"x-admin-key": "secret-admin"},
    )
    assert add_manager.status_code == 200

    kickoff = _slash_command(
        client,
        text="kickoff",
        team_id="T_ADMIN",
        user_id="U_NEW_MANAGER",
    )
    assert kickoff.status_code == 200
    assert "Round is live" in kickoff.json()["text"]
