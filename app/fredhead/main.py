import asyncio
import contextlib
import json
import logging
import os
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import FastAPI, Header, HTTPException
from fastapi import Request as FastAPIRequest
from fastapi.responses import RedirectResponse

from app.fredhead.models import (
    DaySettlement,
    LeaderboardResponse,
    SlackCommandResponse,
)
from app.fredhead.scoring import score_prompt
from app.fredhead.security import verify_slack_signature
from app.fredhead.store import FredHeadStore

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = Path("/tmp/fredhead.sqlite3")
DEFAULT_TEAM_ID = "default-team"
DEFAULT_TIMEZONE = "Asia/Kolkata"
DEFAULT_VOTE_WEIGHT = 8.0
DEFAULT_PLATFORM_CUT_PCT = 0.15
DEFAULT_OAUTH_SCOPES = "commands,chat:write,incoming-webhook"
ADMIN_HEADER = "x-admin-key"
SLACK_OAUTH_AUTHORIZE_URL = "https://slack.com/oauth/v2/authorize"
SLACK_OAUTH_ACCESS_URL = "https://slack.com/api/oauth.v2.access"
EVENT_MANAGER_KICKOFF = "manager_kickoff"
EVENT_SETTLEMENT_ANNOUNCE = "settlement_announce"
EVENT_MANAGER_LOOT_NUDGE = "manager_loot_nudge"
DEFAULT_REMINDER_HOUR_LOCAL = 11
DEFAULT_REMINDER_POLL_SECONDS = 900
DEFAULT_REMINDER_WEEKDAYS = {0, 2, 4}  # Monday, Wednesday, Friday
DEFAULT_REMINDER_POOL_TARGET = 100.0


def _env_float(name: str, default: float, *, min_value: float, max_value: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        parsed = float(raw)
    except ValueError as exc:
        raise RuntimeError(f"Invalid {name} value {raw!r}: expected number") from exc
    if parsed < min_value or parsed > max_value:
        raise RuntimeError(
            f"Invalid {name} value {raw!r}: expected in [{min_value}, {max_value}]"
        )
    return parsed


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "y", "on"}


def _env_int(name: str, default: int, *, min_value: int, max_value: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        parsed = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"Invalid {name} value {raw!r}: expected integer") from exc
    if parsed < min_value or parsed > max_value:
        raise RuntimeError(
            f"Invalid {name} value {raw!r}: expected in [{min_value}, {max_value}]"
        )
    return parsed


def _admin_key() -> str:
    return os.getenv("FREDHEAD_ADMIN_KEY", "").strip()


def _manager_user_ids() -> set[str]:
    manager_raw = os.getenv("FREDHEAD_MANAGER_USER_IDS", "").strip()
    if manager_raw:
        return {item.strip() for item in manager_raw.split(",") if item.strip()}
    legacy_admin_raw = os.getenv("FREDHEAD_ADMIN_USER_IDS", "").strip()
    return {item.strip() for item in legacy_admin_raw.split(",") if item.strip()}


def _env_vote_weight() -> float:
    return _env_float(
        "FREDHEAD_VOTE_WEIGHT",
        DEFAULT_VOTE_WEIGHT,
        min_value=0.0,
        max_value=500.0,
    )


def _env_platform_cut_pct() -> float:
    return _env_float(
        "FREDHEAD_PLATFORM_CUT_PCT",
        DEFAULT_PLATFORM_CUT_PCT,
        min_value=0.0,
        max_value=1.0,
    )


def _env_reminder_enabled() -> bool:
    return _env_bool("FREDHEAD_REMINDER_ENABLED", True)


def _env_reminder_hour_local() -> int:
    return _env_int(
        "FREDHEAD_REMINDER_HOUR_LOCAL",
        DEFAULT_REMINDER_HOUR_LOCAL,
        min_value=0,
        max_value=23,
    )


def _env_reminder_poll_seconds() -> int:
    return _env_int(
        "FREDHEAD_REMINDER_POLL_SECONDS",
        DEFAULT_REMINDER_POLL_SECONDS,
        min_value=60,
        max_value=86400,
    )


def _env_reminder_weekdays() -> set[int]:
    raw = os.getenv("FREDHEAD_REMINDER_WEEKDAYS", "").strip()
    if not raw:
        return set(DEFAULT_REMINDER_WEEKDAYS)
    parsed: set[int] = set()
    for item in raw.split(","):
        part = item.strip()
        if not part:
            continue
        try:
            weekday = int(part)
        except ValueError as exc:
            raise RuntimeError(
                f"Invalid FREDHEAD_REMINDER_WEEKDAYS item {part!r}; expected integers 0-6"
            ) from exc
        if weekday < 0 or weekday > 6:
            raise RuntimeError(
                f"Invalid FREDHEAD_REMINDER_WEEKDAYS item {weekday}; expected integers 0-6"
            )
        parsed.add(weekday)
    return parsed


def _env_reminder_pool_target() -> float:
    return _env_float(
        "FREDHEAD_REMINDER_POOL_TARGET",
        DEFAULT_REMINDER_POOL_TARGET,
        min_value=0.0,
        max_value=1_000_000.0,
    )


def _validate_timezone(timezone_name: str) -> str:
    try:
        ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise HTTPException(status_code=400, detail=f"Unknown timezone: {timezone_name}") from exc
    return timezone_name


def _env_default_timezone() -> str:
    raw = os.getenv("FREDHEAD_DEFAULT_TIMEZONE", DEFAULT_TIMEZONE).strip() or DEFAULT_TIMEZONE
    return _validate_timezone(raw)


def _oauth_scopes() -> str:
    raw = os.getenv("SLACK_BOT_SCOPES", "").strip()
    return raw or DEFAULT_OAUTH_SCOPES


def _oauth_redirect_uri() -> str:
    return os.getenv("SLACK_OAUTH_REDIRECT_URI", "").strip()


def _oauth_client_id() -> str:
    return os.getenv("SLACK_CLIENT_ID", "").strip()


def _oauth_client_secret() -> str:
    return os.getenv("SLACK_CLIENT_SECRET", "").strip()


def _parse_slack_command(raw_body: bytes) -> dict[str, str]:
    parsed = parse_qs(raw_body.decode("utf-8"), keep_blank_values=True)
    return {key: values[0] if values else "" for key, values in parsed.items()}


def _split_action_and_args(raw_text: str) -> tuple[str, str]:
    text = raw_text.strip()
    if not text:
        return "help", ""
    parts = text.split(maxsplit=1)
    if len(parts) == 1:
        return parts[0].lower(), ""
    return parts[0].lower(), parts[1].strip()


def _team_id(command: dict[str, str]) -> str:
    return command.get("team_id", "").strip() or DEFAULT_TEAM_ID


def _parse_day_or_default(raw_day: str | None, timezone_name: str) -> str:
    if raw_day is None or not raw_day.strip():
        now = datetime.now(timezone.utc)
        return now.astimezone(ZoneInfo(timezone_name)).date().isoformat()
    try:
        return date.fromisoformat(raw_day.strip()).isoformat()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Expected date in YYYY-MM-DD format") from exc


def _format_help() -> str:
    return (
        "FredHead game commands:\n"
        "- kickoff [IANA timezone] (manager)\n"
        "- set-tz <IANA timezone> (manager)\n"
        "- submit <prompt>\n"
        "- vote <submission_id>\n"
        "- loot <amount>\n"
        "- finalize (manager)\n"
        "- winner\n"
        "- leaderboard\n"
        "- profile"
    )


def _post_announcement(text: str) -> None:
    webhook_url = os.getenv("FREDHEAD_ANNOUNCE_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return
    payload = json.dumps({"text": text}).encode("utf-8")
    request = Request(
        webhook_url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=10):  # noqa: S310
            return
    except OSError as exc:
        logger.warning("Failed to post announcement webhook: %s", exc)


def _oauth_exchange(code: str) -> dict[str, str]:
    client_id = _oauth_client_id()
    client_secret = _oauth_client_secret()
    redirect_uri = _oauth_redirect_uri()
    if not client_id or not client_secret:
        raise HTTPException(status_code=503, detail="Slack OAuth is not configured")

    payload = {
        "client_id": client_id,
        "client_secret": client_secret,
        "code": code,
    }
    if redirect_uri:
        payload["redirect_uri"] = redirect_uri

    body = urlencode(payload).encode("utf-8")
    request = Request(
        SLACK_OAUTH_ACCESS_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=15) as response:  # noqa: S310
            raw = response.read().decode("utf-8")
    except OSError as exc:
        raise HTTPException(status_code=502, detail="Slack OAuth exchange failed") from exc

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=502, detail="Invalid Slack OAuth response") from exc

    if not isinstance(parsed, dict) or not parsed.get("ok"):
        error_message = (
            parsed.get("error", "unknown_oauth_error")
            if isinstance(parsed, dict)
            else "unknown_oauth_error"
        )
        raise HTTPException(status_code=400, detail=f"Slack OAuth error: {error_message}")

    team = parsed.get("team", {}) if isinstance(parsed.get("team"), dict) else {}
    authed_user = (
        parsed.get("authed_user", {})
        if isinstance(parsed.get("authed_user"), dict)
        else {}
    )

    team_id = str(team.get("id", "")).strip()
    installed_by_user_id = str(authed_user.get("id", "")).strip()
    access_token = str(parsed.get("access_token", "")).strip()
    if not team_id or not installed_by_user_id or not access_token:
        raise HTTPException(status_code=502, detail="Slack OAuth response missing required fields")

    return {
        "team_id": team_id,
        "team_name": str(team.get("name") or "").strip() or None,
        "access_token": access_token,
        "scope": str(parsed.get("scope") or "").strip() or None,
        "bot_user_id": str(parsed.get("bot_user_id") or "").strip() or None,
        "installed_by_user_id": installed_by_user_id,
    }


def create_app(db_path: Path | None = None) -> FastAPI:
    resolved_db = db_path or Path(os.getenv("FREDHEAD_DB_PATH", str(DEFAULT_DB_PATH)))
    store = FredHeadStore(db_path=resolved_db, vote_weight=_env_vote_weight())

    app = FastAPI(
        title="FredHead Prompt Rewards",
        description="Slack system for manager-led daily prompt challenges and loot pools",
        version="0.3.0",
    )
    app.state.reminder_task = None

    def _slack_response(text: str, *, in_channel: bool = False) -> SlackCommandResponse:
        return SlackCommandResponse(
            response_type="in_channel" if in_channel else "ephemeral",
            text=text,
        )

    def _team_timezone(team_id: str) -> str:
        configured = store.get_team_timezone(team_id)
        if not configured:
            return _env_default_timezone()
        return _validate_timezone(configured)

    def _manager_mentions(team_id: str) -> str:
        manager_ids = store.list_team_managers(team_id=team_id)
        if not manager_ids:
            manager_ids = sorted(_manager_user_ids())
        if not manager_ids:
            return "Managers"
        return " ".join(f"<@{user_id}>" for user_id in manager_ids)

    def _current_team_day(team_id: str) -> tuple[str, str]:
        timezone_name = _team_timezone(team_id)
        now = datetime.now(timezone.utc)
        day = now.astimezone(ZoneInfo(timezone_name)).date().isoformat()
        return day, timezone_name

    def _is_manager(team_id: str, user_id: str) -> bool:
        if user_id in _manager_user_ids():
            return True
        return store.is_team_manager(team_id=team_id, user_id=user_id)

    def _assert_manager(team_id: str, user_id: str) -> None:
        if not _is_manager(team_id, user_id):
            raise HTTPException(
                status_code=403,
                detail="Only team managers can run this command",
            )

    def _assert_kicked_off(team_id: str, day: str) -> None:
        if store.has_daily_event(team_id=team_id, day=day, event_kind=EVENT_MANAGER_KICKOFF):
            return
        raise HTTPException(
            status_code=409,
            detail="Round has not been kicked off by a manager",
        )

    def _handle_kickoff(command: dict[str, str], raw_timezone: str) -> SlackCommandResponse:
        team_id = _team_id(command)
        user_id = command.get("user_id", "").strip()
        if not user_id:
            raise HTTPException(status_code=400, detail="Slack user_id is required")
        _assert_manager(team_id, user_id)

        timezone_name = _team_timezone(team_id)
        if raw_timezone.strip():
            timezone_name = _validate_timezone(raw_timezone.strip())
            store.set_team_timezone(team_id=team_id, timezone_name=timezone_name)

        day = _parse_day_or_default(None, timezone_name)
        created = store.record_daily_event(
            team_id=team_id, day=day, event_kind=EVENT_MANAGER_KICKOFF
        )
        pool = store.funding_summary(team_id=team_id, day=day).total_pool
        if created:
            _post_announcement(
                f"FredHead round is live in {team_id}. Submit with `submit <prompt>`, "
                "vote with `vote <id>`, and boost loot with `loot <amount>`."
            )
            return _slack_response(
                in_channel=True,
                text=f"Round is live. Loot pool starts at {pool:.2f}.",
            )
        return _slack_response(
            text="Round is already live.",
            in_channel=True,
        )

    def _handle_set_tz(command: dict[str, str], raw_timezone: str) -> SlackCommandResponse:
        team_id = _team_id(command)
        user_id = command.get("user_id", "").strip()
        if not user_id:
            raise HTTPException(status_code=400, detail="Slack user_id is required")
        _assert_manager(team_id, user_id)
        timezone_name = _validate_timezone(raw_timezone.strip())
        store.set_team_timezone(team_id=team_id, timezone_name=timezone_name)
        return _slack_response(
            in_channel=True,
            text=f"Team timezone set to {timezone_name}.",
        )

    def _handle_submit(command: dict[str, str], prompt_text: str) -> SlackCommandResponse:
        team_id = _team_id(command)
        day, _ = _current_team_day(team_id)
        _assert_kicked_off(team_id, day)

        user_id = command.get("user_id", "").strip()
        user_name = command.get("user_name", "").strip() or user_id or "unknown-user"
        if not user_id:
            raise HTTPException(status_code=400, detail="Slack user_id is required")
        if not prompt_text.strip():
            raise HTTPException(status_code=400, detail="Prompt text is required")

        try:
            submission = store.create_submission(
                team_id=team_id,
                day=day,
                user_id=user_id,
                user_name=user_name,
                channel_id=command.get("channel_id", "").strip() or None,
                prompt_text=prompt_text.strip(),
                quality_score=score_prompt(prompt_text),
            )
        except ValueError as exc:
            if str(exc) == "day_closed":
                raise HTTPException(
                    status_code=409,
                    detail="Round is already finalized",
                ) from exc
            raise

        profile = store.user_stats(team_id=team_id, user_id=user_id) or {}
        pool = store.funding_summary(team_id=team_id, day=day).total_pool
        return _slack_response(
            text=(
                f"Saved `{submission.submission_id}` quality {submission.quality_score:.2f}. "
                f"XP {int(profile.get('points', 0))}, streak {int(profile.get('streak', 1))}. "
                f"Loot pool {pool:.2f}."
            )
        )

    def _handle_vote(command: dict[str, str], submission_id: str) -> SlackCommandResponse:
        team_id = _team_id(command)
        voter_user_id = command.get("user_id", "").strip()
        voter_user_name = command.get("user_name", "").strip() or voter_user_id
        if not voter_user_id:
            raise HTTPException(status_code=400, detail="Slack user_id is required")
        if not submission_id.strip():
            raise HTTPException(
                status_code=400,
                detail="Submission id is required in slash command text",
            )

        try:
            inserted = store.record_vote(
                team_id=team_id,
                submission_id=submission_id.strip(),
                voter_user_id=voter_user_id,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Submission not found") from exc
        except ValueError as exc:
            if str(exc) == "day_closed":
                raise HTTPException(status_code=409, detail="Round already finalized") from exc
            raise

        if not inserted:
            return _slack_response(text=f"You already voted for `{submission_id.strip()}`.")

        profile = store.user_stats(team_id=team_id, user_id=voter_user_id) or {}
        return _slack_response(
            text=(
                f"Vote recorded for `{submission_id.strip()}` by {voter_user_name}. "
                f"XP {int(profile.get('points', 0))}."
            )
        )

    def _handle_loot(command: dict[str, str], raw_amount: str) -> SlackCommandResponse:
        team_id = _team_id(command)
        day, _ = _current_team_day(team_id)
        _assert_kicked_off(team_id, day)

        user_id = command.get("user_id", "").strip()
        if not user_id:
            raise HTTPException(status_code=400, detail="Slack user_id is required")

        try:
            amount = float(raw_amount.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Loot amount must be numeric") from exc

        try:
            summary = store.add_funding(team_id=team_id, day=day, user_id=user_id, amount=amount)
        except ValueError as exc:
            reason = str(exc)
            if reason == "day_closed":
                raise HTTPException(status_code=409, detail="Round already finalized") from exc
            if reason == "amount_must_be_positive":
                raise HTTPException(status_code=400, detail="Loot amount must be > 0") from exc
            raise

        profile = store.user_stats(team_id=team_id, user_id=user_id) or {}
        return _slack_response(
            in_channel=True,
            text=(
                f"Loot boost: +{amount:.2f}. Pool now {summary.total_pool:.2f} "
                f"across {summary.contributions} contributions. "
                f"XP {int(profile.get('points', 0))}."
            ),
        )

    def _handle_finalize(command: dict[str, str], raw_day: str) -> SlackCommandResponse:
        team_id = _team_id(command)
        user_id = command.get("user_id", "").strip()
        if not user_id:
            raise HTTPException(status_code=400, detail="Slack user_id is required")
        _assert_manager(team_id, user_id)

        timezone_name = _team_timezone(team_id)
        selected_day = _parse_day_or_default(raw_day or None, timezone_name)
        existing = store.settlement_for_day(team_id=team_id, day=selected_day)
        if existing is not None:
            settlement = existing
        else:
            settlement = store.close_day(
                team_id=team_id,
                day=selected_day,
                timezone_name=timezone_name,
                closed_by=user_id,
                platform_cut_pct=_env_platform_cut_pct(),
            )
            store.record_daily_event(
                team_id=team_id,
                day=selected_day,
                event_kind=EVENT_SETTLEMENT_ANNOUNCE,
            )
            _post_announcement(
                f"FredHead round closed in {team_id}. Winner {settlement.winner_user_name or 'none'}, "
                f"pool {settlement.total_pool:.2f}, fee {settlement.platform_fee:.2f}, "
                f"payout {settlement.winner_payout:.2f}."
            )

        return _slack_response(
            in_channel=True,
            text=(
                "Round closed. "
                f"winner={settlement.winner_user_name or 'none'} "
                f"pool={settlement.total_pool:.2f} fee={settlement.platform_fee:.2f} "
                f"payout={settlement.winner_payout:.2f}"
            ),
        )

    def _handle_winner(command: dict[str, str], raw_day: str | None) -> SlackCommandResponse:
        team_id = _team_id(command)
        timezone_name = _team_timezone(team_id)
        selected_day = _parse_day_or_default(raw_day, timezone_name)
        settlement = store.settlement_for_day(team_id=team_id, day=selected_day)
        if settlement is not None:
            return _slack_response(
                in_channel=True,
                text=(
                    f"Final winner: {settlement.winner_user_name or 'none'} | "
                    f"pool={settlement.total_pool:.2f} fee={settlement.platform_fee:.2f} "
                    f"payout={settlement.winner_payout:.2f}"
                ),
            )

        winner = store.winner_for_day(team_id=team_id, day=selected_day)
        if winner is None:
            return _slack_response(text="No submissions found in this round.")
        return _slack_response(
            in_channel=True,
            text=(
                f"Current leader: {winner.user_name} (`{winner.submission_id}`) | "
                f"quality={winner.quality_score:.2f} votes={winner.vote_count} "
                f"total={winner.composite_score:.2f}"
            ),
        )

    def _handle_leaderboard(command: dict[str, str], raw_day: str | None) -> SlackCommandResponse:
        team_id = _team_id(command)
        timezone_name = _team_timezone(team_id)
        selected_day = _parse_day_or_default(raw_day, timezone_name)
        submissions = store.list_submissions(team_id=team_id, day=selected_day)
        if not submissions:
            return _slack_response(text="No submissions in this round.")
        lines = [
            f"{index + 1}. {item.user_name} `{item.submission_id}` | q={item.quality_score:.2f} v={item.vote_count} total={item.composite_score:.2f}"
            for index, item in enumerate(submissions[:10])
        ]
        return _slack_response(
            in_channel=True,
            text="Leaderboard snapshot\n" + "\n".join(lines),
        )

    def _handle_profile(command: dict[str, str]) -> SlackCommandResponse:
        team_id = _team_id(command)
        user_id = command.get("user_id", "").strip()
        if not user_id:
            raise HTTPException(status_code=400, detail="Slack user_id is required")
        stats = store.user_stats(team_id=team_id, user_id=user_id)
        if stats is None:
            return _slack_response(text="No profile yet. Submit a prompt to start earning points.")
        return _slack_response(
            text=(
                f"Profile {stats['user_name']}: points={stats['points']} "
                f"streak={stats['streak']} last_round={stats['last_submission_day'] or 'n/a'}"
            )
        )

    def _handle_challenge(command: dict[str, str]) -> SlackCommandResponse:
        team_id = _team_id(command)
        day, _ = _current_team_day(team_id)
        kicked_off = store.has_daily_event(
            team_id=team_id,
            day=day,
            event_kind=EVENT_MANAGER_KICKOFF,
        )
        pool = store.funding_summary(team_id=team_id, day=day).total_pool
        top_users = store.top_users(team_id=team_id, limit=3)
        board = "\n".join(
            f"{idx + 1}. {item['user_name']} {item['points']} pts (streak {item['streak']})"
            for idx, item in enumerate(top_users)
        )
        board_text = board or "No points yet."
        if not kicked_off:
            return _slack_response(
                in_channel=True,
                text=(
                    "Round is not live yet. A manager must run `kickoff` first.\n"
                    f"Top players:\n{board_text}"
                ),
            )
        return _slack_response(
            in_channel=True,
            text=(
                "Round live. Submit with `submit <prompt>`, "
                f"vote with `vote <id>`, add loot with `loot <amount>`. Pool {pool:.2f}.\n"
                f"Top players:\n{board_text}"
            ),
        )

    async def _reminder_loop() -> None:
        weekdays = _env_reminder_weekdays()
        reminder_hour = _env_reminder_hour_local()
        poll_seconds = _env_reminder_poll_seconds()
        pool_target = _env_reminder_pool_target()

        while True:
            try:
                team_ids = store.list_team_ids() or [DEFAULT_TEAM_ID]
                now_utc = datetime.now(timezone.utc)
                for team_id in team_ids:
                    timezone_name = _team_timezone(team_id)
                    local_now = now_utc.astimezone(ZoneInfo(timezone_name))
                    if local_now.weekday() not in weekdays or local_now.hour < reminder_hour:
                        continue

                    day = local_now.date().isoformat()
                    kicked_off = store.has_daily_event(
                        team_id=team_id,
                        day=day,
                        event_kind=EVENT_MANAGER_KICKOFF,
                    )
                    if not kicked_off:
                        continue

                    already_nudged = store.has_daily_event(
                        team_id=team_id,
                        day=day,
                        event_kind=EVENT_MANAGER_LOOT_NUDGE,
                    )
                    if already_nudged:
                        continue

                    pool = store.funding_summary(team_id=team_id, day=day).total_pool
                    if pool >= pool_target:
                        continue

                    mentions = _manager_mentions(team_id)
                    _post_announcement(
                        f"{mentions} bounty push reminder in {team_id}: pool is {pool:.2f}, "
                        f"target is {pool_target:.2f}. Nudge the team to add loot with `loot <amount>`."
                    )
                    store.record_daily_event(
                        team_id=team_id,
                        day=day,
                        event_kind=EVENT_MANAGER_LOOT_NUDGE,
                    )
            except Exception as exc:
                logger.error("FredHead reminder loop error: %s", exc)
            await asyncio.sleep(poll_seconds)

    async def _dispatch_slack_command(request: FastAPIRequest) -> SlackCommandResponse:
        raw_body = await request.body()
        verify_slack_signature(request, raw_body)
        command = _parse_slack_command(raw_body)
        action, args = _split_action_and_args(command.get("text", ""))

        if action == "help":
            return _slack_response(text=_format_help())
        if action == "kickoff":
            return _handle_kickoff(command, args)
        if action == "set-tz":
            return _handle_set_tz(command, args)
        if action == "submit":
            return _handle_submit(command, args)
        if action == "vote":
            return _handle_vote(command, args)
        if action in {"loot", "fund"}:
            return _handle_loot(command, args)
        if action == "finalize":
            return _handle_finalize(command, args)
        if action in {"winner", "results"}:
            return _handle_winner(command, args or None)
        if action in {"leaderboard", "board"}:
            return _handle_leaderboard(command, args or None)
        if action in {"challenge", "daily"}:
            return _handle_challenge(command)
        if action == "profile":
            return _handle_profile(command)
        return _slack_response(text=_format_help())

    def _require_admin(admin_header_value: str | None) -> None:
        expected = _admin_key()
        if not expected:
            raise HTTPException(status_code=503, detail="Admin API key is not configured")
        if (admin_header_value or "").strip() != expected:
            raise HTTPException(status_code=401, detail="Invalid admin API key")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "fredhead"}

    @app.on_event("startup")
    async def startup_background_tasks() -> None:
        if _env_reminder_enabled():
            app.state.reminder_task = asyncio.create_task(_reminder_loop())

    @app.on_event("shutdown")
    async def shutdown_background_tasks() -> None:
        task = getattr(app.state, "reminder_task", None)
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    @app.get("/slack/install")
    def slack_install() -> RedirectResponse:
        client_id = _oauth_client_id()
        if not client_id:
            raise HTTPException(status_code=503, detail="Slack OAuth is not configured")
        query = {
            "client_id": client_id,
            "scope": _oauth_scopes(),
        }
        redirect_uri = _oauth_redirect_uri()
        if redirect_uri:
            query["redirect_uri"] = redirect_uri
        return RedirectResponse(url=f"{SLACK_OAUTH_AUTHORIZE_URL}?{urlencode(query)}")

    @app.get("/slack/oauth/callback")
    def slack_oauth_callback(code: str) -> dict[str, str]:
        exchange = _oauth_exchange(code)
        store.upsert_team_install(
            team_id=exchange["team_id"],
            team_name=exchange["team_name"],
            access_token=exchange["access_token"],
            scope=exchange["scope"],
            bot_user_id=exchange["bot_user_id"],
            installed_by_user_id=exchange["installed_by_user_id"],
        )
        store.add_team_manager(
            team_id=exchange["team_id"],
            user_id=exchange["installed_by_user_id"],
        )
        if store.get_team_timezone(exchange["team_id"]) is None:
            store.set_team_timezone(
                team_id=exchange["team_id"],
                timezone_name=_env_default_timezone(),
            )
        return {
            "status": "installed",
            "team_id": exchange["team_id"],
            "team_name": exchange["team_name"] or "",
            "manager_user_id": exchange["installed_by_user_id"],
        }

    @app.post("/slack/commands", response_model=SlackCommandResponse)
    async def slack_commands(request: FastAPIRequest) -> SlackCommandResponse:
        return await _dispatch_slack_command(request)

    @app.post("/slack/commands/submit", response_model=SlackCommandResponse)
    async def submit_prompt(request: FastAPIRequest) -> SlackCommandResponse:
        raw_body = await request.body()
        verify_slack_signature(request, raw_body)
        command = _parse_slack_command(raw_body)
        return _handle_submit(command, command.get("text", ""))

    @app.post("/slack/commands/vote", response_model=SlackCommandResponse)
    async def vote_prompt(request: FastAPIRequest) -> SlackCommandResponse:
        raw_body = await request.body()
        verify_slack_signature(request, raw_body)
        command = _parse_slack_command(raw_body)
        return _handle_vote(command, command.get("text", ""))

    @app.post("/slack/commands/winner", response_model=SlackCommandResponse)
    async def winner_prompt(request: FastAPIRequest) -> SlackCommandResponse:
        raw_body = await request.body()
        verify_slack_signature(request, raw_body)
        command = _parse_slack_command(raw_body)
        return _handle_winner(command, command.get("text"))

    @app.get("/leaderboard", response_model=LeaderboardResponse)
    def leaderboard(day: str | None = None, team_id: str | None = None) -> LeaderboardResponse:
        resolved_team_id = (team_id or "").strip() or DEFAULT_TEAM_ID
        timezone_name = _team_timezone(resolved_team_id)
        selected_day = _parse_day_or_default(day, timezone_name)
        submissions = store.list_submissions(team_id=resolved_team_id, day=selected_day)
        winner = submissions[0] if submissions else None
        return LeaderboardResponse(
            team_id=resolved_team_id,
            timezone=timezone_name,
            day=selected_day,
            winner=winner,
            submissions=submissions,
        )

    @app.post("/admin/teams/{team_id}/managers/{user_id}")
    def add_manager(
        team_id: str,
        user_id: str,
        admin_key: str | None = Header(default=None, alias=ADMIN_HEADER),
    ) -> dict[str, str]:
        _require_admin(admin_key)
        resolved_team = team_id.strip() or DEFAULT_TEAM_ID
        resolved_user = user_id.strip()
        if not resolved_user:
            raise HTTPException(status_code=400, detail="user_id is required")
        store.add_team_manager(team_id=resolved_team, user_id=resolved_user)
        return {"team_id": resolved_team, "manager_user_id": resolved_user}

    @app.post("/admin/teams/{team_id}/timezone")
    def set_team_timezone(
        team_id: str,
        timezone_name: str,
        admin_key: str | None = Header(default=None, alias=ADMIN_HEADER),
    ) -> dict[str, str]:
        _require_admin(admin_key)
        validated_timezone = _validate_timezone(timezone_name.strip())
        settings = store.set_team_timezone(
            team_id=team_id.strip() or DEFAULT_TEAM_ID,
            timezone_name=validated_timezone,
        )
        return {"team_id": settings.team_id, "timezone": settings.timezone}

    @app.post("/admin/teams/{team_id}/days/{day}/finalize", response_model=DaySettlement)
    def admin_finalize_day(
        team_id: str,
        day: str,
        closed_by: str = "admin",
        platform_cut_pct: float | None = None,
        admin_key: str | None = Header(default=None, alias=ADMIN_HEADER),
    ) -> DaySettlement:
        _require_admin(admin_key)
        resolved_team = team_id.strip() or DEFAULT_TEAM_ID
        timezone_name = _team_timezone(resolved_team)
        resolved_day = date.fromisoformat(day).isoformat()
        cut_pct = _env_platform_cut_pct() if platform_cut_pct is None else platform_cut_pct
        return store.close_day(
            team_id=resolved_team,
            day=resolved_day,
            timezone_name=timezone_name,
            closed_by=closed_by,
            platform_cut_pct=cut_pct,
        )

    @app.get("/admin/teams/{team_id}/days/{day}/settlement", response_model=DaySettlement)
    def admin_get_settlement(
        team_id: str,
        day: str,
        admin_key: str | None = Header(default=None, alias=ADMIN_HEADER),
    ) -> DaySettlement:
        _require_admin(admin_key)
        resolved_team = team_id.strip() or DEFAULT_TEAM_ID
        resolved_day = date.fromisoformat(day).isoformat()
        settlement = store.settlement_for_day(team_id=resolved_team, day=resolved_day)
        if settlement is None:
            raise HTTPException(status_code=404, detail="Settlement not found")
        return settlement

    return app


app = create_app()
