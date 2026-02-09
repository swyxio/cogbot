#!/usr/bin/env python3
"""
Slack Daily Digest — dumps all messages within a time window as JSON.

Uses `agent-slack` CLI under the hood.  Iterates over every configured
workspace, searches for messages in the date range, and post-filters by
exact Unix timestamp so you get precise datetime boundaries.

Usage:
    python3 slack_daily_digest.py                          # last 24 h → stdout + file
    python3 slack_daily_digest.py --since 12h              # last 12 hours
    python3 slack_daily_digest.py --since 3d               # last 3 days
    python3 slack_daily_digest.py --since 1w               # last 1 week
    python3 slack_daily_digest.py --since 90m              # last 90 minutes
    python3 slack_daily_digest.py --start "2026-02-08T10:00" --end "2026-02-09T10:00"
    python3 slack_daily_digest.py --workspaces "https://internal-aie.slack.com" "https://smolai.slack.com"
    python3 slack_daily_digest.py --output /tmp/digest.json
    python3 slack_daily_digest.py --limit 200              # more results per workspace
    python3 slack_daily_digest.py --concurrency 20         # parallel agent-slack calls
    python3 slack_daily_digest.py -v                        # verbose/debug logging
"""

import argparse
import asyncio
import json
import logging
import re
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# ── Logging ──
log = logging.getLogger("slack_digest")

# ── Default workspace subset (edit this list to change which workspaces are scanned) ──
DEFAULT_WORKSPACES = [
    "https://internal-aie.slack.com",
    # "https://aidotengineer.slack.com",
]


# ── Concurrency / profiling globals ──
_semaphore: asyncio.Semaphore | None = None
_timings: dict[str, list[float]] = defaultdict(list)


def _init_concurrency(max_concurrent: int) -> None:
    global _semaphore
    _semaphore = asyncio.Semaphore(max_concurrent)
    log.info("Concurrency limit: %d parallel agent-slack calls", max_concurrent)


def _record(label: str, elapsed: float) -> None:
    _timings[label].append(elapsed)


def print_profile_summary() -> None:
    """Print a timing summary to stderr."""
    if not _timings:
        return
    log.info("── Performance Profile ──")
    for label in sorted(_timings):
        times = _timings[label]
        total = sum(times)
        count = len(times)
        avg = total / count if count else 0
        log.info(
            "  %-35s  calls=%-4d  total=%6.1fs  avg=%5.2fs  min=%5.2fs  max=%5.2fs",
            label, count, total, avg, min(times), max(times),
        )


async def run_agent_slack(args: list[str], timeout: int = 60) -> dict | list | None:
    """Run an agent-slack subcommand and return parsed JSON (or None on failure).

    Rate-limited by the global semaphore.
    """
    cmd = ["agent-slack"] + args
    label = f"agent-slack {args[0]}" if args else "agent-slack"
    t0 = time.monotonic()
    async with _semaphore:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(), timeout=timeout,
            )
            elapsed = time.monotonic() - t0
            _record(label, elapsed)
            stdout = stdout_bytes.decode().strip()
            if not stdout:
                return None
            return json.loads(stdout)
        except asyncio.TimeoutError:
            elapsed = time.monotonic() - t0
            _record(label, elapsed)
            log.warning("  ⚠  timeout after %.1fs (%s)", elapsed, " ".join(cmd[:5]))
            try:
                proc.kill()
            except Exception:
                pass
            return None
        except (json.JSONDecodeError, FileNotFoundError) as exc:
            elapsed = time.monotonic() - t0
            _record(label, elapsed)
            log.warning("  ⚠  agent-slack error (%s): %s", " ".join(cmd[:5]), exc)
            return None


async def get_workspaces() -> list[dict]:
    """Return the list of workspace dicts from `agent-slack auth whoami`."""
    data = await run_agent_slack(["auth", "whoami"])
    if data and "workspaces" in data:
        return data["workspaces"]
    return []


async def get_user_by_id(workspace_url: str, user_id: str) -> str | None:
    """Fetch a single user by ID and return their display name."""
    args = ["user", "get", user_id, "--workspace", workspace_url]
    data = await run_agent_slack(args, timeout=30)
    if data:
        return data.get("display_name") or data.get("real_name") or data.get("name")
    return None


async def get_users(workspace_url: str) -> tuple[dict[str, str], list[str]]:
    """Fetch user list for a workspace.

    Returns:
        (id_to_display_name, slack_usernames) — the display-name map used
        elsewhere *and* the list of Slack usernames (``name`` field) needed
        for ``from:@name`` search queries.
    """
    args = ["user", "list", "--workspace", workspace_url, "--limit", "500"]
    data = await run_agent_slack(args, timeout=120)
    mapping: dict[str, str] = {}
    usernames: list[str] = []
    skipped = 0
    if data and "users" in data:
        for user in data["users"]:
            uid = user.get("id", "")
            # Prefer display_name, fall back to real_name, then name
            display = user.get("display_name") or user.get("real_name") or user.get("name") or uid
            if uid:
                mapping[uid] = display
            # Skip deactivated, bot, and restricted (guest) accounts for search
            if user.get("deleted", False) or user.get("is_bot", False):
                skipped += 1
                continue
            # Collect the Slack "name" (login handle) for search queries
            slack_name = user.get("name", "")
            if slack_name and slack_name != "slackbot":
                usernames.append(slack_name)
    if skipped:
        log.info("    ⏭  Skipped %d inactive/bot users", skipped)
    return mapping, usernames


def get_local_tz() -> ZoneInfo:
    """Get the local timezone."""
    try:
        tz_name = time.tzname[0]
        # Common mappings for abbreviated names
        tz_map = {
            "PST": "America/Los_Angeles",
            "PDT": "America/Los_Angeles",
            "EST": "America/New_York",
            "EDT": "America/New_York",
            "CST": "America/Chicago",
            "CDT": "America/Chicago",
            "MST": "America/Denver",
            "MDT": "America/Denver",
        }
        return ZoneInfo(tz_map.get(tz_name, "America/Los_Angeles"))
    except Exception:
        return ZoneInfo("America/Los_Angeles")


def replace_user_mentions(text: str, user_map: dict[str, str]) -> str:
    """Replace @U... user ID mentions with display names.
    
    Matches patterns like @U08M7MNCBM0 and replaces with @DisplayName.
    """
    def _replace(match: re.Match) -> str:
        uid = match.group(1)
        name = user_map.get(uid)
        if name:
            return f"@{name}"
        return match.group(0)  # Keep original if not found
    
    return re.sub(r"@(U[A-Z0-9]+)", _replace, text)


def format_human_datetime(epoch: float, local_tz: ZoneInfo) -> str:
    """Format a timestamp as human-readable relative time like 'yesterday 5pm' or '3:30am today'."""
    dt = datetime.fromtimestamp(epoch, tz=local_tz)
    now = datetime.now(local_tz)
    today = now.date()
    msg_date = dt.date()
    
    # Format time portion
    hour = dt.hour
    minute = dt.minute
    if minute == 0:
        time_str = dt.strftime("%I%p").lstrip("0").lower()  # e.g. "5pm"
    else:
        time_str = dt.strftime("%I:%M%p").lstrip("0").lower()  # e.g. "3:30am"
    
    # Determine date portion
    if msg_date == today:
        return f"{time_str} today"
    elif msg_date == today - timedelta(days=1):
        return f"yday {time_str}"
    elif 0 < (today - msg_date).days < 7:
        day_name = dt.strftime("%A").lower()  # e.g. "monday"
        return f"{day_name} {time_str}"
    else:
        return dt.strftime("%b %d %I:%M%p").replace(" 0", " ").lower()  # e.g. "jan 15 3:30pm"


async def search_workspace(
    workspace_url: str,
    after_date: str,
    before_date: str,
    limit: int = 100,
    slack_usernames: list[str] | None = None,
) -> list[dict]:
    """Search a single workspace for messages in the date range.

    We run a ``from:@name`` query for every workspace member (which
    returns all of that person's messages regardless of content) **plus**
    ``has:link`` / ``has:file`` catch-all queries (excluding Devin bot)
    to pick up Slack Connect / external users not in the member list.
    Results are deduplicated by message ts.

    Per-user and catch-all searches run in parallel, rate-limited by
    the global semaphore.
    """
    seen_ts: set[str] = set()
    all_msgs: list[dict] = []
    _lock = asyncio.Lock()

    base_args = [
        "--workspace", workspace_url,
        "--after", after_date,
        "--before", before_date,
        "--limit", str(limit),
        "--max-content-chars", "-1",
    ]

    async def _search_one(query: str) -> None:
        args = ["search", "messages", query] + base_args
        data = await run_agent_slack(args, timeout=90)
        if data and "messages" in data:
            async with _lock:
                for m in data["messages"]:
                    ts = m.get("ts")
                    if ts and ts not in seen_ts:
                        seen_ts.add(ts)
                        all_msgs.append(m)

    tasks: list[asyncio.Task] = []

    # 1) Per-user searches — from:@name returns all messages by that user
    if slack_usernames:
        log.info("    Queuing %d per-user searches in parallel…", len(slack_usernames))
        for uname in slack_usernames:
            tasks.append(asyncio.create_task(
                _search_one(f"from:@{uname}"),
                name=f"user:@{uname}",
            ))

    # 2) Broad catch-all queries to pick up Slack Connect / external
    #    users that don't appear in the workspace member list.
    #    We exclude Devin (bot) which otherwise dominates these results.
    for query in ["has:link -from:devin", "has:file -from:devin"]:
        tasks.append(asyncio.create_task(
            _search_one(query),
            name=f"broad:{query}",
        ))

    # Run all searches concurrently (semaphore gates actual parallelism)
    t0 = time.monotonic()
    done_count = 0
    total_tasks = len(tasks)
    for coro in asyncio.as_completed(tasks):
        await coro
        done_count += 1
        if done_count % 10 == 0 or done_count == total_tasks:
            log.info("    search progress: %d/%d done (%.1fs, %d msgs)",
                     done_count, total_tasks, time.monotonic() - t0, len(all_msgs))

    elapsed = time.monotonic() - t0
    _record("search_workspace", elapsed)
    log.info("    ✓ search complete: %d unique messages in %.1fs", len(all_msgs), elapsed)
    return all_msgs


def ts_to_epoch(ts_str: str) -> float:
    """Convert a Slack ts like '1770617001.032399' to a float epoch."""
    return float(ts_str)


def filter_by_timestamp(
    messages: list[dict],
    start_epoch: float,
    end_epoch: float,
) -> list[dict]:
    """Keep only messages whose ts falls within [start_epoch, end_epoch)."""
    out = []
    for msg in messages:
        ts = msg.get("ts")
        if ts is None:
            continue
        epoch = ts_to_epoch(ts)
        if start_epoch <= epoch < end_epoch:
            out.append(msg)
    return out


def parse_duration(s: str) -> timedelta:
    """Parse a shorthand duration string like '12h', '3d', '1w', '30m' into a timedelta.

    Supported suffixes:
        m  = minutes
        h  = hours
        d  = days
        w  = weeks
    Examples: '12h', '3d', '1w', '90m', '2w'
    """
    m = re.fullmatch(r"(\d+)\s*([mhdw])", s.strip().lower())
    if not m:
        raise ValueError(
            f"Invalid duration: {s!r}. Use a number + suffix: m(inutes), h(ours), d(ays), w(eeks). E.g. 12h, 3d, 1w"
        )
    value = int(m.group(1))
    unit = m.group(2)
    if unit == "m":
        return timedelta(minutes=value)
    if unit == "h":
        return timedelta(hours=value)
    if unit == "d":
        return timedelta(days=value)
    if unit == "w":
        return timedelta(weeks=value)
    raise ValueError(f"Unknown unit: {unit}")


def parse_datetime(s: str) -> datetime:
    """Parse a user-supplied datetime string (flexible formats)."""
    for fmt in (
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise ValueError(f"Cannot parse datetime: {s!r}")


async def group_messages_by_thread(
    messages: list[dict],
    user_map: dict[str, str],
    local_tz: ZoneInfo,
    workspace_url: str,
) -> list[dict]:
    """Group messages by thread_ts, compute thread name, start/end times.

    Unknown user IDs are resolved in parallel via get_user_by_id.
    
    Output format is optimized for readability:
    - Single-message threads use compact {time, username: text} format
    - Multi-message threads include full messages array
    - User @mentions in text are replaced with display names
    - Redundant fields (thread_id, end_time when same as start) are omitted
    """
    threads: dict[str, list[dict]] = defaultdict(list)
    
    for msg in messages:
        # thread_ts identifies the thread; if absent, use ts (standalone message)
        thread_id = msg.get("thread_ts") or msg.get("ts", "0")
        threads[thread_id].append(msg)

    # Collect unknown user IDs from messages AND from @mentions in text
    unknown_uids: set[str] = set()
    uid_pattern = re.compile(r"@(U[A-Z0-9]+)")
    for thread_msgs in threads.values():
        for msg in thread_msgs:
            author = msg.get("author", {})
            user_id = author.get("user_id", "") if isinstance(author, dict) else msg.get("user", "")
            if user_id and user_id not in user_map:
                unknown_uids.add(user_id)
            # Also find @mentions in text
            text = msg.get("content", "") or msg.get("text", "")
            for match in uid_pattern.findall(text):
                if match not in user_map:
                    unknown_uids.add(match)

    # Fetch unknown users in parallel
    if unknown_uids:
        log.info("    Resolving %d unknown user IDs in parallel…", len(unknown_uids))
        t0 = time.monotonic()

        async def _fetch_user(uid: str) -> tuple[str, str | None]:
            name = await get_user_by_id(workspace_url, uid)
            return uid, name

        results = await asyncio.gather(*[_fetch_user(uid) for uid in unknown_uids])
        for uid, name in results:
            if name:
                user_map[uid] = name
        log.info("    ✓ Resolved %d/%d users in %.1fs",
                 sum(1 for _, n in results if n), len(unknown_uids), time.monotonic() - t0)

    result = []
    for thread_id, thread_msgs in threads.items():
        # Sort messages within thread by ts
        thread_msgs.sort(key=lambda m: float(m.get("ts", "0")))
        
        first_msg = thread_msgs[0]
        start_ts = float(thread_msgs[0].get("ts", "0"))
        end_ts = float(thread_msgs[-1].get("ts", "0"))
        
        # Get channel info
        channel = first_msg.get("channel_name") or first_msg.get("channel")
        
        # Build messages with resolved usernames and @mentions
        processed_msgs = []
        for msg in thread_msgs:
            author = msg.get("author", {})
            user_id = author.get("user_id", "") if isinstance(author, dict) else msg.get("user", "")
            username = user_map.get(user_id, user_id or "(unknown)")
            text = msg.get("content", "") or msg.get("text", "")
            # Replace @U... mentions with display names
            text = replace_user_mentions(text, user_map)
            processed_msgs.append({"username": username, "text": text})
        
        # Compact format for single-message threads: "username": "text | time"
        if len(thread_msgs) == 1:
            username = processed_msgs[0]["username"]
            text = processed_msgs[0]["text"]
            time_str = format_human_datetime(start_ts, local_tz)
            # Append time with delimiter, channel in parens if present
            suffix = f" | {time_str}"
            if channel:
                suffix += f" ({channel})"
            thread_entry = {username: text + suffix}
        else:
            # Multi-message thread: include thread_name and full messages
            first_text = processed_msgs[0]["text"]
            thread_name = first_text[:80]
            if len(first_text) > 80:
                thread_name += "…"
            if not thread_name:
                thread_name = "(no text)"
            
            thread_entry = {
                "thread_name": thread_name,
                "start_time": format_human_datetime(start_ts, local_tz),
                "end_time": format_human_datetime(end_ts, local_tz),
                "message_count": len(thread_msgs),
                "messages": processed_msgs,
            }
            if channel:
                thread_entry["channel"] = channel
        
        result.append((start_ts, thread_entry))  # Keep ts for sorting
    
    # Sort threads by start time, then strip the sort key
    result.sort(key=lambda t: t[0])
    return [entry for _, entry in result]


async def build_digest(
    start_dt: datetime,
    end_dt: datetime,
    workspace_urls: list[str] | None = None,
    limit: int = 100,
) -> dict:
    """Build the full digest dict across workspaces.

    Workspaces are processed in parallel.
    """
    t0_total = time.monotonic()

    all_ws = await get_workspaces()
    if not all_ws:
        log.error("No workspaces found. Run `agent-slack auth whoami` to check.")
        sys.exit(1)

    # Filter to requested workspaces if specified
    if workspace_urls:
        url_set = set(workspace_urls)
        all_ws = [w for w in all_ws if w.get("workspace_url") in url_set]
        if not all_ws:
            log.error("None of the specified workspaces found: %s", workspace_urls)
            sys.exit(1)

    start_epoch = start_dt.timestamp()
    end_epoch = end_dt.timestamp()

    # Date strings for the CLI (expand by 1 day on each side for safety)
    after_date = (start_dt - timedelta(days=1)).strftime("%Y-%m-%d")
    before_date = (end_dt + timedelta(days=1)).strftime("%Y-%m-%d")
    
    local_tz = get_local_tz()

    digest = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "time_range": {
            "start": start_dt.isoformat(),
            "end": end_dt.isoformat(),
        },
        "local_timezone": str(local_tz),
        "workspaces": [],
        "total_messages": 0,
        "total_threads": 0,
    }

    async def _process_workspace(ws: dict) -> dict:
        url = ws.get("workspace_url", "")
        name = ws.get("workspace_name", url)
        t0 = time.monotonic()

        log.info("  [%s] Fetching users…", name)
        user_map, slack_usernames = await get_users(url)
        log.info("  [%s] Found %d users, %d searchable. Searching…",
                 name, len(user_map), len(slack_usernames))

        raw_msgs = await search_workspace(
            url,
            after_date,
            before_date,
            limit=limit,
            slack_usernames=slack_usernames,
        )
        filtered = filter_by_timestamp(raw_msgs, start_epoch, end_epoch)

        # Sort by timestamp ascending
        filtered.sort(key=lambda m: float(m.get("ts", "0")))

        # Group messages by thread with human-readable times
        threads = await group_messages_by_thread(filtered, user_map, local_tz, url)

        elapsed = time.monotonic() - t0
        log.info("  [%s] ✓ %d messages, %d threads in %.1fs", name, len(filtered), len(threads), elapsed)
        _record("workspace_total", elapsed)

        return {
            "workspace_url": url,
            "workspace_name": name,
            "thread_count": len(threads),
            "message_count": len(filtered),
            "threads": threads,
        }

    # Process all workspaces in parallel
    log.info("Processing %d workspace(s) in parallel…", len(all_ws))
    ws_entries = await asyncio.gather(*[_process_workspace(ws) for ws in all_ws])

    for ws_entry in ws_entries:
        digest["workspaces"].append(ws_entry)
        digest["total_messages"] += ws_entry["message_count"]
        digest["total_threads"] += ws_entry["thread_count"]

    # Sort workspaces by message count descending
    digest["workspaces"].sort(key=lambda w: w["message_count"], reverse=True)

    total_elapsed = time.monotonic() - t0_total
    log.info("── Total digest build time: %.1fs ──", total_elapsed)
    _record("build_digest_total", total_elapsed)

    return digest


async def async_main():
    parser = argparse.ArgumentParser(
        description="Dump Slack messages from all workspaces within a time window as JSON."
    )
    parser.add_argument(
        "--since",
        type=str,
        default=None,
        help="Lookback duration shorthand. E.g. 12h, 3d, 1w, 90m. Overrides --start.",
    )
    parser.add_argument(
        "--start",
        type=str,
        default=None,
        help="Start datetime (ISO-ish). Default: now − 24 h. E.g. 2026-02-08T10:00",
    )
    parser.add_argument(
        "--end",
        type=str,
        default=None,
        help="End datetime (ISO-ish). Default: now. E.g. 2026-02-09T10:00",
    )
    parser.add_argument(
        "--workspaces",
        nargs="*",
        default=None,
        help="Workspace URLs to include (default: DEFAULT_WORKSPACES list). E.g. https://internal-aie.slack.com",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        dest="all_workspaces",
        help="Scan ALL configured workspaces (overrides --workspaces and DEFAULT_WORKSPACES).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Max messages per workspace search (default: 100).",
    )
    parser.add_argument(
        "--output",
        type=str,
        default=None,
        help="Output JSON file path. Default: auto-named file in outputs/.",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=10,
        help="Max parallel agent-slack subprocess calls (default: 10).",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Enable debug-level logging.",
    )

    args = parser.parse_args()

    # ── Configure logging ──
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-5s %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stderr,
    )

    _init_concurrency(args.concurrency)

    now = datetime.now(timezone.utc)
    end_dt = parse_datetime(args.end) if args.end else now
    if args.since:
        start_dt = end_dt - parse_duration(args.since)
    elif args.start:
        start_dt = parse_datetime(args.start)
    else:
        start_dt = end_dt - timedelta(hours=24)

    log.info("Slack Daily Digest: %s → %s", start_dt.isoformat(), end_dt.isoformat())

    if args.all_workspaces:
        ws_urls = None  # None = all
    elif args.workspaces is not None:
        ws_urls = args.workspaces
    else:
        ws_urls = DEFAULT_WORKSPACES

    digest = await build_digest(start_dt, end_dt, workspace_urls=ws_urls, limit=args.limit)

    # Determine output path
    if args.output:
        out_path = Path(args.output)
    else:
        # Build descriptive filename: channels + time range
        ws_names = [w["workspace_name"] for w in digest.get("workspaces", [])]
        ws_slug = "_".join(sorted(ws_names)) if ws_names else "all"
        end_stamp = end_dt.strftime("%Y%m%d_%H%M")
        script_dir = Path(__file__).resolve().parent
        out_dir = script_dir / "outputs"
        out_dir.mkdir(exist_ok=True)
        out_path = out_dir / f"slack_digest_{ws_slug}_{end_stamp}.json"

    out_path.write_text(json.dumps(digest, indent=2, ensure_ascii=False) + "\n")
    log.info("✅ Wrote %d messages (%d threads) to %s",
             digest["total_messages"], digest["total_threads"], out_path.resolve())

    print_profile_summary()

    # Also print to stdout for piping
    print(json.dumps(digest, indent=2, ensure_ascii=False))


def main():
    asyncio.run(async_main())


if __name__ == "__main__":
    main()
