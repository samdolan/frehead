CREATE TABLE IF NOT EXISTS submissions (
  submission_id TEXT PRIMARY KEY,
  team_id TEXT NOT NULL,
  day TEXT NOT NULL,
  user_id TEXT NOT NULL,
  user_name TEXT NOT NULL,
  channel_id TEXT,
  prompt_text TEXT NOT NULL,
  quality_score REAL NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS votes (
  team_id TEXT NOT NULL,
  submission_id TEXT NOT NULL,
  voter_user_id TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (team_id, submission_id, voter_user_id)
);

CREATE TABLE IF NOT EXISTS funding (
  funding_id TEXT PRIMARY KEY,
  team_id TEXT NOT NULL,
  day TEXT NOT NULL,
  user_id TEXT NOT NULL,
  amount REAL NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS day_settlements (
  team_id TEXT NOT NULL,
  day TEXT NOT NULL,
  timezone TEXT NOT NULL,
  closed_at TEXT NOT NULL,
  closed_by TEXT NOT NULL,
  winning_submission_id TEXT,
  winner_user_id TEXT,
  winner_user_name TEXT,
  total_pool REAL NOT NULL,
  platform_fee REAL NOT NULL,
  winner_payout REAL NOT NULL,
  platform_cut_pct REAL NOT NULL,
  PRIMARY KEY (team_id, day)
);

CREATE TABLE IF NOT EXISTS daily_events (
  team_id TEXT NOT NULL,
  day TEXT NOT NULL,
  event_kind TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (team_id, day, event_kind)
);

CREATE INDEX IF NOT EXISTS idx_submissions_team_day ON submissions(team_id, day);
CREATE INDEX IF NOT EXISTS idx_votes_submission ON votes(team_id, submission_id);
CREATE INDEX IF NOT EXISTS idx_funding_team_day ON funding(team_id, day);
