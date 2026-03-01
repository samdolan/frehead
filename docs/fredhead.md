# FredHead Prompt Rewards

This is a separate FastAPI service for manager-led Slack prompt game rounds.

## Run

```bash
uv run uvicorn app.fredhead.main:app --reload --port 8010
```

## Slack Command Endpoints

- `POST /slack/commands`
  - Form fields: `team_id`, `user_id`, `user_name`, `channel_id`, `text`
  - Command text examples:
    - `kickoff` or `kickoff Asia/Kolkata` (manager only)
    - `set-tz Asia/Kolkata` (manager only)
    - `submit <prompt>`
    - `vote <submission_id>`
    - `loot <amount>`
    - `finalize` (manager only)
    - `winner`
    - `leaderboard`
    - `challenge` (round status + top players)
    - `profile`
- `GET /leaderboard?day=YYYY-MM-DD` (optional day for backoffice views)
- `GET /slack/install` (OAuth start)
- `GET /slack/oauth/callback` (OAuth callback)

## Environment Variables

- `FREDHEAD_DB_PATH` (default: `/tmp/fredhead.sqlite3`)
- `FREDHEAD_VOTE_WEIGHT` (default: `8.0`)
- `FREDHEAD_DEFAULT_TIMEZONE` (default: `Asia/Kolkata`)
- `FREDHEAD_PLATFORM_CUT_PCT` (default: `0.15`)
- `FREDHEAD_MANAGER_USER_IDS` (optional comma-separated fallback managers)
- `FREDHEAD_ADMIN_KEY` (optional for admin endpoints)
- `SLACK_SIGNING_SECRET` (optional; enforces signature validation)
- `SLACK_CLIENT_ID`, `SLACK_CLIENT_SECRET` (for OAuth install flow)
- `SLACK_OAUTH_REDIRECT_URI` (optional OAuth callback override)
- `SLACK_BOT_SCOPES` (optional, default `commands,chat:write,incoming-webhook`)

Loot-pool nudge controls:

- `FREDHEAD_REMINDER_ENABLED` (default: `true`)
- `FREDHEAD_REMINDER_WEEKDAYS` (default: `0,2,4` for Mon/Wed/Fri)
- `FREDHEAD_REMINDER_HOUR_LOCAL` (default: `11`)
- `FREDHEAD_REMINDER_POOL_TARGET` (default: `100`)
- `FREDHEAD_REMINDER_POLL_SECONDS` (default: `900`)
