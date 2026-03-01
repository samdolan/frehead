interface Env {
  DB: D1Database;
  FREDHEAD_MANAGER_USER_IDS?: string;
  FREDHEAD_VOTE_WEIGHT?: string;
  FREDHEAD_PLATFORM_CUT_PCT?: string;
  FREDHEAD_ANNOUNCE_WEBHOOK_URL?: string;
  SLACK_SIGNING_SECRET?: string;
}

type SlackResponse = {
  response_type: "ephemeral" | "in_channel";
  text: string;
};

type Leader = {
  submission_id: string;
  user_id: string;
  user_name: string;
  quality_score: number;
  vote_count: number;
  total_score: number;
  created_at: string;
};

type Settlement = {
  team_id: string;
  day: string;
  timezone: string;
  closed_at: string;
  closed_by: string;
  winning_submission_id: string | null;
  winner_user_id: string | null;
  winner_user_name: string | null;
  total_pool: number;
  platform_fee: number;
  winner_payout: number;
  platform_cut_pct: number;
};

const DEFAULT_TEAM_ID = "default-team";
const DEFAULT_VOTE_WEIGHT = 8;
const DEFAULT_PLATFORM_CUT_PCT = 0.15;
const EVENT_MANAGER_KICKOFF = "manager_kickoff";
const MAX_REQUEST_AGE_SECONDS = 300;
const SLACK_VERSION_PREFIX = "v0";

class HttpError extends Error {
  status: number;

  constructor(status: number, detail: string) {
    super(detail);
    this.status = status;
  }
}

function asJson(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function slack(text: string, inChannel = false): SlackResponse {
  return {
    response_type: inChannel ? "in_channel" : "ephemeral",
    text,
  };
}

function nowIso(): string {
  return new Date().toISOString();
}

function todayUtc(): string {
  return new Date().toISOString().slice(0, 10);
}

function randomId(len = 12): string {
  return crypto.randomUUID().replaceAll("-", "").slice(0, len);
}

function parseNumericEnv(raw: string | undefined, fallback: number, min: number, max: number): number {
  const val = (raw || "").trim();
  if (!val) return fallback;
  const parsed = Number(val);
  if (!Number.isFinite(parsed) || parsed < min || parsed > max) {
    throw new HttpError(500, "Invalid numeric env value");
  }
  return parsed;
}

function managerSet(env: Env): Set<string> {
  const raw = (env.FREDHEAD_MANAGER_USER_IDS || "").trim();
  if (!raw) return new Set();
  return new Set(raw.split(",").map((x) => x.trim()).filter(Boolean));
}

function parseDate(raw: string): string {
  const d = raw.trim();
  if (!/^\d{4}-\d{2}-\d{2}$/.test(d)) {
    throw new HttpError(400, "Expected date in YYYY-MM-DD format");
  }
  if (Number.isNaN(Date.parse(`${d}T00:00:00Z`))) {
    throw new HttpError(400, "Expected date in YYYY-MM-DD format");
  }
  return d;
}

function parseDayOrToday(raw: string | null): string {
  if (!raw || !raw.trim()) return todayUtc();
  return parseDate(raw);
}

function parseAction(text: string): { action: string; args: string } {
  const clean = text.trim();
  if (!clean) return { action: "help", args: "" };
  const idx = clean.indexOf(" ");
  if (idx === -1) return { action: clean.toLowerCase(), args: "" };
  return { action: clean.slice(0, idx).toLowerCase(), args: clean.slice(idx + 1).trim() };
}

function helpText(): string {
  return [
    "FredHead commands:",
    "- kickoff (manager)",
    "- submit <prompt>",
    "- vote <submission_id>",
    "- loot <amount>",
    "- finalize (manager)",
    "- winner",
  ].join("\n");
}

function scorePrompt(textRaw: string): number {
  const text = textRaw.trim();
  if (!text) return 0;

  const lowered = text.toLowerCase();
  let score = 0;
  const length = text.length;

  if (length >= 120 && length <= 1200) score += 35;
  else if (length >= 60) score += 20;
  else score += 8;

  const keywords = ["context", "goal", "constraints", "output", "format", "steps"];
  score += Math.min(24, keywords.reduce((acc, k) => acc + (lowered.includes(k) ? 4 : 0), 0));

  if (text.includes("\n")) score += 8;
  if (/\d+\./.test(text) || text.includes("-") || text.includes("*")) score += 6;
  if (["json", "table", "schema", "markdown"].some((k) => lowered.includes(k))) score += 8;

  return Math.round(Math.min(100, score) * 100) / 100;
}

async function verifySlackSignature(request: Request, rawBody: string, env: Env): Promise<void> {
  const secret = (env.SLACK_SIGNING_SECRET || "").trim();
  if (!secret) return;

  const signature = (request.headers.get("x-slack-signature") || "").trim();
  const tsRaw = (request.headers.get("x-slack-request-timestamp") || "").trim();

  if (!signature || !tsRaw) throw new HttpError(401, "Missing Slack signature headers");

  const ts = Number.parseInt(tsRaw, 10);
  if (!Number.isFinite(ts)) throw new HttpError(401, "Invalid Slack timestamp header");

  const now = Math.floor(Date.now() / 1000);
  if (Math.abs(now - ts) > MAX_REQUEST_AGE_SECONDS) {
    throw new HttpError(401, "Stale Slack request timestamp");
  }

  const base = `${SLACK_VERSION_PREFIX}:${tsRaw}:${rawBody}`;
  const encoder = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw",
    encoder.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const digest = await crypto.subtle.sign("HMAC", key, encoder.encode(base));
  const hex = [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
  const expected = `${SLACK_VERSION_PREFIX}=${hex}`;

  if (expected !== signature) {
    throw new HttpError(401, "Invalid Slack signature");
  }
}

async function dbFirst<T>(db: D1Database, sql: string, binds: unknown[] = []): Promise<T | null> {
  return (await db.prepare(sql).bind(...binds).first<T>()) || null;
}

async function dbAll<T>(db: D1Database, sql: string, binds: unknown[] = []): Promise<T[]> {
  const result = await db.prepare(sql).bind(...binds).all<T>();
  return (result.results || []) as T[];
}

async function dbRun(db: D1Database, sql: string, binds: unknown[] = []): Promise<D1Result> {
  return db.prepare(sql).bind(...binds).run();
}

async function postAnnouncement(env: Env, text: string): Promise<void> {
  const url = (env.FREDHEAD_ANNOUNCE_WEBHOOK_URL || "").trim();
  if (!url) return;

  try {
    await fetch(url, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ text }),
    });
  } catch (err) {
    console.error("Announcement failed", err);
  }
}

async function isKickedOff(db: D1Database, teamId: string, day: string): Promise<boolean> {
  const row = await dbFirst<{ ok: number }>(
    db,
    "SELECT 1 AS ok FROM daily_events WHERE team_id = ? AND day = ? AND event_kind = ?",
    [teamId, day, EVENT_MANAGER_KICKOFF],
  );
  return !!row;
}

async function kickoffRound(db: D1Database, teamId: string, day: string): Promise<boolean> {
  const result = await dbRun(
    db,
    "INSERT OR IGNORE INTO daily_events (team_id, day, event_kind, created_at) VALUES (?, ?, ?, ?)",
    [teamId, day, EVENT_MANAGER_KICKOFF, nowIso()],
  );
  return (result.meta.changes || 0) > 0;
}

async function settlement(db: D1Database, teamId: string, day: string): Promise<Settlement | null> {
  const row = await dbFirst<Settlement>(db, "SELECT * FROM day_settlements WHERE team_id = ? AND day = ?", [teamId, day]);
  if (!row) return null;
  return {
    ...row,
    total_pool: Number(row.total_pool),
    platform_fee: Number(row.platform_fee),
    winner_payout: Number(row.winner_payout),
    platform_cut_pct: Number(row.platform_cut_pct),
  };
}

async function fundingPool(db: D1Database, teamId: string, day: string): Promise<{ total: number; count: number }> {
  const row = await dbFirst<{ total: number; count: number }>(
    db,
    "SELECT COALESCE(SUM(amount), 0.0) AS total, COUNT(*) AS count FROM funding WHERE team_id = ? AND day = ?",
    [teamId, day],
  );
  return {
    total: Math.round(Number(row?.total || 0) * 100) / 100,
    count: Number(row?.count || 0),
  };
}

async function leaderboard(db: D1Database, teamId: string, day: string, voteWeight: number): Promise<Leader[]> {
  const rows = await dbAll<{
    submission_id: string;
    user_id: string;
    user_name: string;
    quality_score: number;
    vote_count: number;
    created_at: string;
  }>(
    db,
    `SELECT
      s.submission_id,
      s.user_id,
      s.user_name,
      s.quality_score,
      COUNT(v.submission_id) AS vote_count,
      s.created_at
     FROM submissions s
     LEFT JOIN votes v ON v.team_id = s.team_id AND v.submission_id = s.submission_id
     WHERE s.team_id = ? AND s.day = ?
     GROUP BY s.submission_id, s.user_id, s.user_name, s.quality_score, s.created_at
     ORDER BY (s.quality_score + (? * COUNT(v.submission_id))) DESC, s.created_at ASC`,
    [teamId, day, voteWeight],
  );

  return rows.map((r) => {
    const quality = Number(r.quality_score);
    const votes = Number(r.vote_count);
    return {
      submission_id: r.submission_id,
      user_id: r.user_id,
      user_name: r.user_name,
      quality_score: quality,
      vote_count: votes,
      total_score: Math.round((quality + voteWeight * votes) * 100) / 100,
      created_at: r.created_at,
    };
  });
}

async function requireManager(env: Env, userId: string): Promise<void> {
  if (!userId) throw new HttpError(400, "Slack user_id is required");
  const managers = managerSet(env);
  if (managers.size === 0) return;
  if (!managers.has(userId)) {
    throw new HttpError(403, "Only configured managers can run this command");
  }
}

async function handleSlash(request: Request, env: Env): Promise<Response> {
  const rawBody = await request.text();
  await verifySlackSignature(request, rawBody, env);

  const form = new URLSearchParams(rawBody);
  const teamId = (form.get("team_id") || "").trim() || DEFAULT_TEAM_ID;
  const userId = (form.get("user_id") || "").trim();
  const userName = (form.get("user_name") || "").trim() || userId;
  const channelId = (form.get("channel_id") || "").trim() || null;

  const { action, args } = parseAction(form.get("text") || "");
  const day = todayUtc();
  const voteWeight = parseNumericEnv(env.FREDHEAD_VOTE_WEIGHT, DEFAULT_VOTE_WEIGHT, 0, 500);
  const cutPct = parseNumericEnv(env.FREDHEAD_PLATFORM_CUT_PCT, DEFAULT_PLATFORM_CUT_PCT, 0, 1);

  if (action === "help") {
    return asJson(slack(helpText()));
  }

  if (action === "kickoff") {
    await requireManager(env, userId);
    const created = await kickoffRound(env.DB, teamId, day);
    const pool = await fundingPool(env.DB, teamId, day);

    if (created) {
      await postAnnouncement(
        env,
        `FredHead round is live in ${teamId}. Submit with \`submit <prompt>\`, vote with \`vote <id>\`, and add loot with \`loot <amount>\`.`,
      );
      return asJson(slack(`Round is live. Loot pool starts at ${pool.total.toFixed(2)}.`, true));
    }

    return asJson(slack("Round is already live.", true));
  }

  if (!(await isKickedOff(env.DB, teamId, day))) {
    throw new HttpError(409, "Round has not been kicked off by a manager");
  }

  if (action === "submit") {
    if (!userId) throw new HttpError(400, "Slack user_id is required");
    if (!args.trim()) throw new HttpError(400, "Prompt text is required");
    if (await settlement(env.DB, teamId, day)) throw new HttpError(409, "Round is already finalized");

    const submissionId = randomId(12);
    const quality = scorePrompt(args);

    await dbRun(
      env.DB,
      "INSERT INTO submissions (submission_id, team_id, day, user_id, user_name, channel_id, prompt_text, quality_score, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
      [submissionId, teamId, day, userId, userName || "unknown-user", channelId, args.trim(), quality, nowIso()],
    );

    const pool = await fundingPool(env.DB, teamId, day);
    return asJson(slack(`Saved \`${submissionId}\` quality ${quality.toFixed(2)}. Loot pool ${pool.total.toFixed(2)}.`));
  }

  if (action === "vote") {
    if (!userId) throw new HttpError(400, "Slack user_id is required");
    const submissionId = args.trim();
    if (!submissionId) throw new HttpError(400, "Submission id is required in slash command text");

    const sub = await dbFirst<{ day: string }>(
      env.DB,
      "SELECT day FROM submissions WHERE team_id = ? AND submission_id = ?",
      [teamId, submissionId],
    );
    if (!sub) throw new HttpError(404, "Submission not found");
    if (await settlement(env.DB, teamId, sub.day)) throw new HttpError(409, "Round already finalized");

    const inserted = await dbRun(
      env.DB,
      "INSERT OR IGNORE INTO votes (team_id, submission_id, voter_user_id, created_at) VALUES (?, ?, ?, ?)",
      [teamId, submissionId, userId, nowIso()],
    );

    if ((inserted.meta.changes || 0) === 0) {
      return asJson(slack(`You already voted for \`${submissionId}\`.`));
    }

    return asJson(slack(`Vote recorded for \`${submissionId}\` by ${userName}.`));
  }

  if (action === "loot") {
    if (!userId) throw new HttpError(400, "Slack user_id is required");
    const amount = Number(args.trim());
    if (!Number.isFinite(amount)) throw new HttpError(400, "Loot amount must be numeric");
    if (amount <= 0) throw new HttpError(400, "Loot amount must be > 0");
    if (await settlement(env.DB, teamId, day)) throw new HttpError(409, "Round already finalized");

    await dbRun(
      env.DB,
      "INSERT INTO funding (funding_id, team_id, day, user_id, amount, created_at) VALUES (?, ?, ?, ?, ?, ?)",
      [randomId(12), teamId, day, userId, amount, nowIso()],
    );

    const pool = await fundingPool(env.DB, teamId, day);
    return asJson(
      slack(
        `Loot boost: +${amount.toFixed(2)}. Pool now ${pool.total.toFixed(2)} across ${pool.count} contributions.`,
        true,
      ),
    );
  }

  if (action === "finalize") {
    await requireManager(env, userId);
    const selectedDay = parseDayOrToday(args || null);

    let done = await settlement(env.DB, teamId, selectedDay);
    if (!done) {
      const board = await leaderboard(env.DB, teamId, selectedDay, voteWeight);
      const winner = board[0] || null;
      const pool = await fundingPool(env.DB, teamId, selectedDay);

      const platformFee = Math.round(pool.total * cutPct * 100) / 100;
      const payout = Math.round((pool.total - platformFee) * 100) / 100;

      await dbRun(
        env.DB,
        "INSERT INTO day_settlements (team_id, day, timezone, closed_at, closed_by, winning_submission_id, winner_user_id, winner_user_name, total_pool, platform_fee, winner_payout, platform_cut_pct) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
          teamId,
          selectedDay,
          "UTC",
          nowIso(),
          userId,
          winner?.submission_id || null,
          winner?.user_id || null,
          winner?.user_name || null,
          pool.total,
          platformFee,
          payout,
          cutPct,
        ],
      );

      done = await settlement(env.DB, teamId, selectedDay);
    }

    if (!done) throw new HttpError(500, "Failed to finalize round");

    await postAnnouncement(
      env,
      `FredHead round closed in ${teamId}. Winner ${done.winner_user_name || "none"}, pool ${done.total_pool.toFixed(2)}, fee ${done.platform_fee.toFixed(2)}, payout ${done.winner_payout.toFixed(2)}.`,
    );

    return asJson(
      slack(
        `Round closed. winner=${done.winner_user_name || "none"} pool=${done.total_pool.toFixed(2)} fee=${done.platform_fee.toFixed(2)} payout=${done.winner_payout.toFixed(2)}`,
        true,
      ),
    );
  }

  if (action === "winner") {
    const selectedDay = parseDayOrToday(args || null);
    const done = await settlement(env.DB, teamId, selectedDay);

    if (done) {
      return asJson(
        slack(
          `Final winner: ${done.winner_user_name || "none"} | pool=${done.total_pool.toFixed(2)} fee=${done.platform_fee.toFixed(2)} payout=${done.winner_payout.toFixed(2)}`,
          true,
        ),
      );
    }

    const board = await leaderboard(env.DB, teamId, selectedDay, voteWeight);
    const current = board[0];
    if (!current) return asJson(slack("No submissions found in this round."));

    return asJson(
      slack(
        `Current leader: ${current.user_name} (\`${current.submission_id}\`) | quality=${current.quality_score.toFixed(2)} votes=${current.vote_count} total=${current.total_score.toFixed(2)}`,
        true,
      ),
    );
  }

  return asJson(slack(helpText()));
}

async function handleLeaderboard(request: Request, env: Env): Promise<Response> {
  const url = new URL(request.url);
  const teamId = (url.searchParams.get("team_id") || "").trim() || DEFAULT_TEAM_ID;
  const day = parseDayOrToday(url.searchParams.get("day"));
  const voteWeight = parseNumericEnv(env.FREDHEAD_VOTE_WEIGHT, DEFAULT_VOTE_WEIGHT, 0, 500);
  const board = await leaderboard(env.DB, teamId, day, voteWeight);

  return asJson({
    team_id: teamId,
    day,
    winner: board[0] || null,
    submissions: board,
  });
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    try {
      const url = new URL(request.url);

      if (request.method === "GET" && url.pathname === "/healthz") {
        return asJson({ status: "ok", service: "fredhead-worker" });
      }

      if (request.method === "POST" && url.pathname === "/slack/commands") {
        return handleSlash(request, env);
      }

      if (request.method === "GET" && url.pathname === "/leaderboard") {
        return handleLeaderboard(request, env);
      }

      return asJson({ detail: "Not Found" }, 404);
    } catch (err) {
      if (err instanceof HttpError) {
        return asJson({ detail: err.message }, err.status);
      }
      console.error("Unhandled error", err);
      return asJson({ detail: "Internal Server Error" }, 500);
    }
  },
};
