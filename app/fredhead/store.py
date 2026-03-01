import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any
from uuid import uuid4

from app.fredhead.models import (
    DayFundingSummary,
    DaySettlement,
    SubmissionRecord,
    TeamSettings,
)


class FredHeadStore:
    def __init__(self, db_path: Path, vote_weight: float) -> None:
        self._db_path = db_path
        self._vote_weight = vote_weight
        self._lock = Lock()
        self._initialize()

    def _initialize(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                """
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
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS votes (
                    team_id TEXT NOT NULL,
                    submission_id TEXT NOT NULL,
                    voter_user_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (team_id, submission_id, voter_user_id),
                    FOREIGN KEY (submission_id) REFERENCES submissions(submission_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS funding (
                    funding_id TEXT PRIMARY KEY,
                    team_id TEXT NOT NULL,
                    day TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    amount REAL NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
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
                    PRIMARY KEY (team_id, day),
                    FOREIGN KEY (winning_submission_id) REFERENCES submissions(submission_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS daily_events (
                    team_id TEXT NOT NULL,
                    day TEXT NOT NULL,
                    event_kind TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (team_id, day, event_kind)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS team_settings (
                    team_id TEXT PRIMARY KEY,
                    timezone TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS team_installs (
                    team_id TEXT PRIMARY KEY,
                    team_name TEXT,
                    access_token TEXT NOT NULL,
                    scope TEXT,
                    bot_user_id TEXT,
                    installed_by_user_id TEXT NOT NULL,
                    installed_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS team_managers (
                    team_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    added_at TEXT NOT NULL,
                    PRIMARY KEY (team_id, user_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_stats (
                    team_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    user_name TEXT NOT NULL,
                    points INTEGER NOT NULL,
                    streak INTEGER NOT NULL,
                    last_submission_day TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (team_id, user_id)
                )
                """
            )
            conn.commit()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self._db_path))
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def list_team_ids(self) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT team_id FROM team_settings
                UNION
                SELECT team_id FROM submissions
                UNION
                SELECT team_id FROM team_installs
                """
            ).fetchall()
        return [row["team_id"] for row in rows]

    def get_team_timezone(self, team_id: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT timezone FROM team_settings WHERE team_id = ?",
                (team_id,),
            ).fetchone()
        if row is None:
            return None
        return str(row["timezone"])

    def set_team_timezone(self, *, team_id: str, timezone_name: str) -> TeamSettings:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO team_settings (team_id, timezone, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(team_id) DO UPDATE
                        SET timezone = excluded.timezone,
                            updated_at = excluded.updated_at
                    """,
                    (team_id, timezone_name, now),
                )
                conn.commit()
        return TeamSettings(
            team_id=team_id,
            timezone=timezone_name,
            updated_at=datetime.fromisoformat(now),
        )

    def upsert_team_install(
        self,
        *,
        team_id: str,
        team_name: str | None,
        access_token: str,
        scope: str | None,
        bot_user_id: str | None,
        installed_by_user_id: str,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO team_installs (
                        team_id, team_name, access_token, scope, bot_user_id, installed_by_user_id, installed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(team_id) DO UPDATE
                        SET team_name = excluded.team_name,
                            access_token = excluded.access_token,
                            scope = excluded.scope,
                            bot_user_id = excluded.bot_user_id,
                            installed_by_user_id = excluded.installed_by_user_id,
                            installed_at = excluded.installed_at
                    """,
                    (
                        team_id,
                        team_name,
                        access_token,
                        scope,
                        bot_user_id,
                        installed_by_user_id,
                        now,
                    ),
                )
                conn.commit()
        return {
            "team_id": team_id,
            "team_name": team_name,
            "scope": scope,
            "bot_user_id": bot_user_id,
            "installed_by_user_id": installed_by_user_id,
            "installed_at": now,
        }

    def add_team_manager(self, *, team_id: str, user_id: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO team_managers (team_id, user_id, added_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(team_id, user_id) DO NOTHING
                    """,
                    (team_id, user_id, now),
                )
                conn.commit()

    def list_team_managers(self, *, team_id: str) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT user_id FROM team_managers WHERE team_id = ? ORDER BY added_at ASC",
                (team_id,),
            ).fetchall()
        return [str(row["user_id"]) for row in rows]

    def is_team_manager(self, *, team_id: str, user_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM team_managers WHERE team_id = ? AND user_id = ?",
                (team_id, user_id),
            ).fetchone()
        return row is not None

    def create_submission(
        self,
        *,
        team_id: str,
        day: str,
        user_id: str,
        user_name: str,
        channel_id: str | None,
        prompt_text: str,
        quality_score: float,
    ) -> SubmissionRecord:
        now = datetime.now(timezone.utc)
        submission_id = uuid4().hex[:12]
        with self._lock:
            with self._connect() as conn:
                if self._settlement_row(conn, team_id=team_id, day=day) is not None:
                    raise ValueError("day_closed")
                conn.execute(
                    """
                    INSERT INTO submissions (
                        submission_id, team_id, day, user_id, user_name, channel_id, prompt_text, quality_score, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        submission_id,
                        team_id,
                        day,
                        user_id,
                        user_name,
                        channel_id,
                        prompt_text,
                        quality_score,
                        now.isoformat(),
                    ),
                )
                self._award_points_for_submission(
                    conn=conn,
                    team_id=team_id,
                    user_id=user_id,
                    user_name=user_name,
                    day=day,
                )
                conn.commit()
        return SubmissionRecord(
            submission_id=submission_id,
            team_id=team_id,
            day=day,
            user_id=user_id,
            user_name=user_name,
            channel_id=channel_id,
            prompt_text=prompt_text,
            quality_score=quality_score,
            vote_count=0,
            composite_score=quality_score,
            created_at=now,
        )

    def record_vote(
        self,
        *,
        team_id: str,
        submission_id: str,
        voter_user_id: str,
    ) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            with self._connect() as conn:
                cursor = conn.execute(
                    "SELECT submission_id, day, user_id FROM submissions WHERE submission_id = ? AND team_id = ?",
                    (submission_id, team_id),
                )
                submission_row = cursor.fetchone()
                if submission_row is None:
                    raise KeyError("submission_not_found")
                day = str(submission_row["day"])
                if self._settlement_row(conn, team_id=team_id, day=day) is not None:
                    raise ValueError("day_closed")

                existing = conn.execute(
                    "SELECT 1 FROM votes WHERE team_id = ? AND submission_id = ? AND voter_user_id = ?",
                    (team_id, submission_id, voter_user_id),
                ).fetchone()
                if existing is not None:
                    return False

                conn.execute(
                    "INSERT INTO votes (team_id, submission_id, voter_user_id, created_at) VALUES (?, ?, ?, ?)",
                    (team_id, submission_id, voter_user_id, now),
                )
                self._increment_points(
                    conn=conn,
                    team_id=team_id,
                    user_id=voter_user_id,
                    user_name=voter_user_id,
                    points=2,
                )
                conn.commit()
                return True

    def add_funding(
        self,
        *,
        team_id: str,
        day: str,
        user_id: str,
        amount: float,
    ) -> DayFundingSummary:
        if amount <= 0:
            raise ValueError("amount_must_be_positive")
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            with self._connect() as conn:
                if self._settlement_row(conn, team_id=team_id, day=day) is not None:
                    raise ValueError("day_closed")
                conn.execute(
                    "INSERT INTO funding (funding_id, team_id, day, user_id, amount, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (uuid4().hex[:12], team_id, day, user_id, amount, now),
                )
                bonus_points = max(1, int(round(amount * 2)))
                self._increment_points(
                    conn=conn,
                    team_id=team_id,
                    user_id=user_id,
                    user_name=user_id,
                    points=bonus_points,
                )
                conn.commit()
                return self._funding_summary(conn, team_id=team_id, day=day)

    def funding_summary(self, *, team_id: str, day: str) -> DayFundingSummary:
        with self._connect() as conn:
            return self._funding_summary(conn, team_id=team_id, day=day)

    def settlement_for_day(self, *, team_id: str, day: str) -> DaySettlement | None:
        with self._connect() as conn:
            row = self._settlement_row(conn, team_id=team_id, day=day)
            if row is None:
                return None
            return self._to_settlement(row)

    def close_day(
        self,
        *,
        team_id: str,
        day: str,
        timezone_name: str,
        closed_by: str,
        platform_cut_pct: float,
    ) -> DaySettlement:
        if platform_cut_pct < 0 or platform_cut_pct > 1:
            raise ValueError("platform_cut_pct_out_of_range")

        with self._lock:
            with self._connect() as conn:
                if self._settlement_row(conn, team_id=team_id, day=day) is not None:
                    raise ValueError("day_closed")

                winner_row = self._top_submission_row(conn, team_id=team_id, day=day)
                funding = self._funding_summary(conn, team_id=team_id, day=day)

                total_pool = funding.total_pool
                platform_fee = round(total_pool * platform_cut_pct, 2)
                winner_payout = round(total_pool - platform_fee, 2)
                closed_at = datetime.now(timezone.utc).isoformat()

                conn.execute(
                    """
                    INSERT INTO day_settlements (
                        team_id, day, timezone, closed_at, closed_by, winning_submission_id, winner_user_id,
                        winner_user_name, total_pool, platform_fee, winner_payout, platform_cut_pct
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        team_id,
                        day,
                        timezone_name,
                        closed_at,
                        closed_by,
                        winner_row["submission_id"] if winner_row else None,
                        winner_row["user_id"] if winner_row else None,
                        winner_row["user_name"] if winner_row else None,
                        total_pool,
                        platform_fee,
                        winner_payout,
                        platform_cut_pct,
                    ),
                )
                if winner_row is not None:
                    self._increment_points(
                        conn=conn,
                        team_id=team_id,
                        user_id=str(winner_row["user_id"]),
                        user_name=str(winner_row["user_name"]),
                        points=50,
                    )
                conn.commit()
                row = self._settlement_row(conn, team_id=team_id, day=day)
                assert row is not None
                return self._to_settlement(row)

    def record_daily_event(self, *, team_id: str, day: str, event_kind: str) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            with self._connect() as conn:
                existing = conn.execute(
                    "SELECT 1 FROM daily_events WHERE team_id = ? AND day = ? AND event_kind = ?",
                    (team_id, day, event_kind),
                ).fetchone()
                if existing is not None:
                    return False
                conn.execute(
                    "INSERT INTO daily_events (team_id, day, event_kind, created_at) VALUES (?, ?, ?, ?)",
                    (team_id, day, event_kind, now),
                )
                conn.commit()
                return True

    def has_daily_event(self, *, team_id: str, day: str, event_kind: str) -> bool:
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT 1 FROM daily_events WHERE team_id = ? AND day = ? AND event_kind = ?",
                (team_id, day, event_kind),
            ).fetchone()
        return existing is not None

    def list_submissions(self, *, team_id: str, day: str) -> list[SubmissionRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    s.submission_id,
                    s.team_id,
                    s.day,
                    s.user_id,
                    s.user_name,
                    s.channel_id,
                    s.prompt_text,
                    s.quality_score,
                    s.created_at,
                    COUNT(v.submission_id) AS vote_count
                FROM submissions s
                LEFT JOIN votes v ON v.submission_id = s.submission_id AND v.team_id = s.team_id
                WHERE s.day = ? AND s.team_id = ?
                GROUP BY
                    s.submission_id, s.team_id, s.day, s.user_id, s.user_name, s.channel_id,
                    s.prompt_text, s.quality_score, s.created_at
                ORDER BY
                    (s.quality_score + (? * COUNT(v.submission_id))) DESC,
                    s.created_at ASC
                """,
                (day, team_id, self._vote_weight),
            ).fetchall()
        return [self._to_submission_record(row) for row in rows]

    def winner_for_day(self, *, team_id: str, day: str) -> SubmissionRecord | None:
        submissions = self.list_submissions(team_id=team_id, day=day)
        if not submissions:
            return None
        return submissions[0]

    def user_stats(self, *, team_id: str, user_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM user_stats WHERE team_id = ? AND user_id = ?",
                (team_id, user_id),
            ).fetchone()
        if row is None:
            return None
        return dict(row)

    def top_users(self, *, team_id: str, limit: int = 5) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT user_id, user_name, points, streak
                FROM user_stats
                WHERE team_id = ?
                ORDER BY points DESC, updated_at ASC
                LIMIT ?
                """,
                (team_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def _settlement_row(
        self, conn: sqlite3.Connection, *, team_id: str, day: str
    ) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM day_settlements WHERE team_id = ? AND day = ?",
            (team_id, day),
        ).fetchone()

    def _funding_summary(
        self, conn: sqlite3.Connection, *, team_id: str, day: str
    ) -> DayFundingSummary:
        row = conn.execute(
            """
            SELECT
                COALESCE(SUM(amount), 0.0) AS total_pool,
                COUNT(*) AS contributions
            FROM funding
            WHERE team_id = ? AND day = ?
            """,
            (team_id, day),
        ).fetchone()
        return DayFundingSummary(
            team_id=team_id,
            day=day,
            total_pool=round(float(row["total_pool"]), 2),
            contributions=int(row["contributions"]),
        )

    def _top_submission_row(
        self, conn: sqlite3.Connection, *, team_id: str, day: str
    ) -> sqlite3.Row | None:
        return conn.execute(
            """
            SELECT
                s.submission_id,
                s.user_id,
                s.user_name,
                s.quality_score,
                COUNT(v.submission_id) AS vote_count,
                s.created_at
            FROM submissions s
            LEFT JOIN votes v ON v.submission_id = s.submission_id AND v.team_id = s.team_id
            WHERE s.day = ? AND s.team_id = ?
            GROUP BY s.submission_id, s.user_id, s.user_name, s.quality_score, s.created_at
            ORDER BY
                (s.quality_score + (? * COUNT(v.submission_id))) DESC,
                s.created_at ASC
            LIMIT 1
            """,
            (day, team_id, self._vote_weight),
        ).fetchone()

    def _award_points_for_submission(
        self,
        *,
        conn: sqlite3.Connection,
        team_id: str,
        user_id: str,
        user_name: str,
        day: str,
    ) -> None:
        row = conn.execute(
            "SELECT points, streak, last_submission_day FROM user_stats WHERE team_id = ? AND user_id = ?",
            (team_id, user_id),
        ).fetchone()
        now = datetime.now(timezone.utc).isoformat()
        if row is None:
            conn.execute(
                """
                INSERT INTO user_stats (
                    team_id, user_id, user_name, points, streak, last_submission_day, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (team_id, user_id, user_name, 10, 1, day, now),
            )
            return

        current_points = int(row["points"])
        streak = int(row["streak"])
        last_day = row["last_submission_day"]
        if last_day is None:
            next_streak = 1
        else:
            try:
                previous_day = datetime.fromisoformat(f"{last_day}T00:00:00+00:00").date()
                current_day = datetime.fromisoformat(f"{day}T00:00:00+00:00").date()
                delta = (current_day - previous_day).days
            except ValueError:
                delta = 0
            if delta == 1:
                next_streak = streak + 1
            elif delta == 0:
                next_streak = streak
            else:
                next_streak = 1

        streak_bonus = 3 if next_streak > 1 else 0
        conn.execute(
            """
            UPDATE user_stats
            SET user_name = ?, points = ?, streak = ?, last_submission_day = ?, updated_at = ?
            WHERE team_id = ? AND user_id = ?
            """,
            (
                user_name,
                current_points + 10 + streak_bonus,
                next_streak,
                day,
                now,
                team_id,
                user_id,
            ),
        )

    def _increment_points(
        self,
        *,
        conn: sqlite3.Connection,
        team_id: str,
        user_id: str,
        user_name: str,
        points: int,
    ) -> None:
        row = conn.execute(
            "SELECT points, streak, last_submission_day FROM user_stats WHERE team_id = ? AND user_id = ?",
            (team_id, user_id),
        ).fetchone()
        now = datetime.now(timezone.utc).isoformat()
        if row is None:
            conn.execute(
                """
                INSERT INTO user_stats (
                    team_id, user_id, user_name, points, streak, last_submission_day, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (team_id, user_id, user_name, points, 0, None, now),
            )
            return

        conn.execute(
            """
            UPDATE user_stats
            SET user_name = ?, points = ?, updated_at = ?
            WHERE team_id = ? AND user_id = ?
            """,
            (
                user_name,
                int(row["points"]) + points,
                now,
                team_id,
                user_id,
            ),
        )

    def _to_submission_record(self, row: sqlite3.Row) -> SubmissionRecord:
        row_data: dict[str, Any] = dict(row)
        vote_count = int(row_data["vote_count"])
        quality_score = float(row_data["quality_score"])
        composite = round(quality_score + self._vote_weight * vote_count, 2)
        return SubmissionRecord(
            submission_id=row_data["submission_id"],
            team_id=row_data["team_id"],
            day=row_data["day"],
            user_id=row_data["user_id"],
            user_name=row_data["user_name"],
            channel_id=row_data["channel_id"],
            prompt_text=row_data["prompt_text"],
            quality_score=quality_score,
            vote_count=vote_count,
            composite_score=composite,
            created_at=datetime.fromisoformat(row_data["created_at"]),
        )

    def _to_settlement(self, row: sqlite3.Row) -> DaySettlement:
        row_data: dict[str, Any] = dict(row)
        return DaySettlement(
            team_id=row_data["team_id"],
            day=row_data["day"],
            timezone=row_data["timezone"],
            closed_at=datetime.fromisoformat(row_data["closed_at"]),
            closed_by=row_data["closed_by"],
            winning_submission_id=row_data["winning_submission_id"],
            winner_user_id=row_data["winner_user_id"],
            winner_user_name=row_data["winner_user_name"],
            total_pool=round(float(row_data["total_pool"]), 2),
            platform_fee=round(float(row_data["platform_fee"]), 2),
            winner_payout=round(float(row_data["winner_payout"]), 2),
            platform_cut_pct=float(row_data["platform_cut_pct"]),
        )
