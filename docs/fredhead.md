# FredHead API (Minimal)

## Routes

- `GET /healthz`
- `POST /slack/commands`
- `GET /leaderboard?team_id=<id>&day=YYYY-MM-DD`

## Slash Command Fields

`POST /slack/commands` is Slack form-encoded with:

- `team_id`
- `user_id`
- `user_name`
- `channel_id`
- `text`

## Supported Commands

- `kickoff` (manager)
- `submit <prompt>`
- `vote <submission_id>`
- `loot <amount>`
- `finalize` (manager)
- `winner`

## Environment

- `FREDHEAD_MANAGER_USER_IDS` (comma-separated manager Slack user IDs)
- `FREDHEAD_VOTE_WEIGHT` (default: `8`)
- `FREDHEAD_PLATFORM_CUT_PCT` (default: `0.15`)
- `FREDHEAD_ANNOUNCE_WEBHOOK_URL` (optional)
- `SLACK_SIGNING_SECRET` (recommended)
