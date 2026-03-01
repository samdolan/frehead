# FredHead

Simple Slack prompt game on Cloudflare Workers + D1.

## What It Does

One slash command endpoint with core commands:

- `kickoff` (manager)
- `submit <prompt>`
- `vote <submission_id>`
- `loot <amount>`
- `finalize` (manager)
- `winner`

## Tech

- Worker runtime: `src/index.ts`
- DB schema: `migrations/0001_init.sql`
- Config: `wrangler.toml`

## Setup

1. Install deps:

```bash
npm install
```

2. Create D1 DB:

```bash
npx wrangler d1 create fredhead
```

3. Put returned `database_id` into [`wrangler.toml`](/Users/sdolan/Development/fredhead/wrangler.toml).

4. Apply migration:

```bash
npx wrangler d1 migrations apply fredhead --remote
```

5. Set secrets:

```bash
npx wrangler secret put SLACK_SIGNING_SECRET
npx wrangler secret put FREDHEAD_MANAGER_USER_IDS
```

6. Deploy:

```bash
npm run deploy
```

## Slack

Set slash command request URL to:

- `https://<your-worker-domain>/slack/commands`

## Endpoints

- `GET /healthz`
- `POST /slack/commands`
- `GET /leaderboard?team_id=<id>&day=YYYY-MM-DD`
