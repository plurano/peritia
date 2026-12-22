#!/usr/bin/env python3
"""Collect a normalized GitHub repository traffic and growth snapshot."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
WINDOW_DAYS = 14
MAX_STAR_PAGES = 100
GH_TIMEOUT_SECONDS = 60
REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
STAR_QUERY = """
query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    stargazers(last: 100, before: $cursor) {
      totalCount
      pageInfo { hasPreviousPage startCursor }
      edges { starredAt }
    }
  }
}
"""


class GitHubError(RuntimeError):
    """Raised when a required GitHub request fails."""


def run_gh_process(args: list[str]) -> subprocess.CompletedProcess[str]:
    """Return the completed gh process or raise GitHubError if it times out."""
    gh = shutil.which("gh")
    if gh is None:
        raise FileNotFoundError("gh")
    try:
        return subprocess.run(
            [gh, *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitHubError(f"gh gave no answer within {GH_TIMEOUT_SECONDS} seconds") from exc


def run_gh(args: list[str]) -> Any:
    """Return decoded JSON or raise GitHubError on timeout, command failure, or invalid JSON."""
    result = run_gh_process(args)
    if result.returncode != 0:
        message = result.stderr.strip() or result.stdout.strip() or "unknown gh error"
        raise GitHubError(message)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise GitHubError(f"gh returned invalid JSON: {exc}") from exc


def api(endpoint: str) -> Any:
    """Return the decoded GitHub API response or raise GitHubError if the request fails."""
    return run_gh(["api", endpoint])


def optional_api(endpoint: str, warnings: list[str], label: str) -> Any | None:
    """Return the API response or record a labeled warning and return None on GitHubError."""
    try:
        return api(endpoint)
    except GitHubError as exc:
        warnings.append(f"{label} unavailable: {exc}")
        return None


def detect_repository() -> str:
    """Return the checkout's owner and repository name or raise GitHubError if detection fails."""
    result = run_gh_process(
        ["repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"]
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise GitHubError(
            "Could not detect a repository. Pass OWNER/REPO or run inside a GitHub checkout."
        )
    return result.stdout.strip()


def iso_day(value: str) -> str:
    """Return the ISO calendar date or raise ValueError for an invalid timestamp."""
    return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()


def normalize_daily(
    entries: list[dict[str, Any]] | None,
    start: datetime,
    end: datetime,
) -> list[dict[str, Any]]:
    """Return daily counts and uniques for the inclusive window, filling gaps with zeros."""
    by_day: dict[str, dict[str, int]] = {}
    for entry in entries or []:
        day = iso_day(str(entry["timestamp"]))
        if day < start.date().isoformat() or day > end.date().isoformat():
            continue
        by_day[day] = {
            "count": int(entry.get("count", 0)),
            "uniques": int(entry.get("uniques", 0)),
        }
    return [
        {
            "date": (start + timedelta(days=offset)).date().isoformat(),
            **by_day.get(
                (start + timedelta(days=offset)).date().isoformat(),
                {"count": 0, "uniques": 0},
            ),
        }
        for offset in range((end.date() - start.date()).days + 1)
    ]


def complete_count_series(
    counts: Counter[str],
    start: datetime,
    end: datetime,
) -> list[dict[str, Any]]:
    """Return a count for each day from start through end, using zero for missing days."""
    return [
        {
            "date": (start + timedelta(days=offset)).date().isoformat(),
            "count": counts[(start + timedelta(days=offset)).date().isoformat()],
        }
        for offset in range((end.date() - start.date()).days + 1)
    ]


def comparison(daily: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare the last two seven-day totals or report fewer than 14 days of data."""
    values = [int(item.get("count", 0)) for item in daily]
    if len(values) < 14:
        return {
            "status": "insufficient_data",
            "available_days": len(values),
        }
    recent = sum(values[-7:])
    previous = sum(values[-14:-7])
    delta = recent - previous
    delta_pct = None if previous == 0 else round(delta / previous * 100, 1)
    return {
        "status": "available",
        "recent_7d": recent,
        "previous_7d": previous,
        "delta": delta,
        "delta_pct": delta_pct,
    }


def peak(daily: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the first day with the highest count or None for an empty series."""
    if not daily:
        return None
    return max(daily, key=lambda item: int(item.get("count", 0)))


def star_page(owner: str, name: str, cursor: str | None) -> dict[str, Any]:
    """Fetch a page of stargazers before the cursor or the latest page if no cursor is set."""
    args = [
        "api",
        "graphql",
        "-f",
        f"query={STAR_QUERY}",
        "-f",
        f"owner={owner}",
        "-f",
        f"name={name}",
    ]
    if cursor:
        args.extend(["-f", f"cursor={cursor}"])
    return run_gh(args)["data"]["repository"]["stargazers"]


def count_star_edges(
    edges: list[dict[str, Any]],
    counts: Counter[str],
    start: datetime,
    end: datetime,
) -> datetime | None:
    """Count the stars inside the window and return the oldest star of the page."""
    oldest: datetime | None = None
    for edge in edges:
        starred_at = datetime.fromisoformat(edge["starredAt"].replace("Z", "+00:00"))
        oldest = starred_at if oldest is None else min(oldest, starred_at)
        if start <= starred_at < end + timedelta(days=1):
            counts[starred_at.date().isoformat()] += 1
    return oldest


def collect_recent_stars(
    owner: str,
    name: str,
    start: datetime,
    end: datetime,
    warnings: list[str],
) -> tuple[int | None, list[dict[str, Any]], str]:
    """Return total stars, daily additions, and status, warning on errors or truncation."""
    cursor: str | None = None
    total_count: int | None = None
    counts: Counter[str] = Counter()
    status = "available"

    try:
        for page_count in range(1, MAX_STAR_PAGES + 1):
            connection = star_page(owner, name, cursor)
            total_count = int(connection["totalCount"])
            oldest = count_star_edges(connection.get("edges") or [], counts, start, end)

            page_info = connection["pageInfo"]
            if not page_info.get("hasPreviousPage"):
                break
            if oldest is not None and oldest < start:
                break
            if page_count == MAX_STAR_PAGES:
                warnings.append(
                    f"star event history truncated after {MAX_STAR_PAGES} pages"
                )
                status = "incomplete"
                break
            cursor = page_info.get("startCursor")
            if not cursor:
                break
    except (GitHubError, KeyError, TypeError, ValueError) as exc:
        warnings.append(f"star event history unavailable: {exc}")
        if total_count is None:
            return None, [], "unavailable"
        return total_count, complete_count_series(counts, start, end), "incomplete"

    return total_count, complete_count_series(counts, start, end), status


def traffic_block(
    payload: dict[str, Any] | None,
    start: datetime,
    end: datetime,
) -> dict[str, Any] | None:
    """Return traffic totals, daily figures, comparison, and peak or None for absent data."""
    if payload is None:
        return None
    daily = normalize_daily(
        payload.get("views") or payload.get("clones"),
        start,
        end,
    )
    return {
        "count": int(payload.get("count", 0)),
        "uniques": int(payload.get("uniques", 0)),
        "daily": daily,
        "comparison": comparison(daily),
        "peak": peak(daily),
    }


def resolve_window(
    views: dict[str, Any] | None,
    clones: dict[str, Any] | None,
    generated_at: datetime,
) -> tuple[datetime, datetime, str]:
    """Return UTC bounds and their source, using the last 14 days if traffic dates are absent."""
    dates: list[datetime] = []
    for payload in (views, clones):
        if payload is None:
            continue
        for entry in payload.get("views") or payload.get("clones") or []:
            dates.append(
                datetime.fromisoformat(str(entry["timestamp"]).replace("Z", "+00:00"))
            )
    if dates:
        start_date = min(value.date() for value in dates)
        end_date = max(value.date() for value in dates)
        source = "github_traffic"
    else:
        end_date = generated_at.date()
        start_date = end_date - timedelta(days=WINDOW_DAYS - 1)
        source = "generated_fallback"
    return (
        datetime.combine(start_date, datetime.min.time(), tzinfo=timezone.utc),
        datetime.combine(end_date, datetime.min.time(), tzinfo=timezone.utc),
        source,
    )


def traffic_access(values: list[Any | None]) -> str:
    """Classify traffic access as available, incomplete, or unavailable by response count."""
    available_count = sum(value is not None for value in values)
    if available_count == len(values):
        return "available"
    return "unavailable" if available_count == 0 else "incomplete"


def repository_block(metadata: dict[str, Any]) -> dict[str, Any]:
    """Map GitHub metadata to snapshot fields and default missing topics to an empty list."""
    return {
        "name_with_owner": metadata["full_name"],
        "url": metadata["html_url"],
        "description": metadata.get("description"),
        "visibility": metadata.get("visibility"),
        "default_branch": metadata.get("default_branch"),
        "created_at": metadata.get("created_at"),
        "updated_at": metadata.get("updated_at"),
        "pushed_at": metadata.get("pushed_at"),
        "primary_language": metadata.get("language"),
        "topics": metadata.get("topics") or [],
    }


def community_block(
    metadata: dict[str, Any], latest_release: dict[str, Any] | None
) -> dict[str, Any]:
    """Return community counts and details of the latest release if available."""
    return {
        "forks": int(metadata.get("forks_count", 0)),
        "watchers": int(metadata.get("subscribers_count", 0)),
        "open_issues_and_pull_requests": int(metadata.get("open_issues_count", 0)),
        "latest_release": (
            {
                "tag": latest_release.get("tag_name"),
                "name": latest_release.get("name"),
                "published_at": latest_release.get("published_at"),
                "url": latest_release.get("html_url"),
            }
            if latest_release
            else None
        ),
    }


def build_snapshot(repository: str) -> dict[str, Any]:
    """Return a snapshot with optional metrics or raise GitHubError if the metadata call fails."""
    owner, name = repository.split("/", 1)
    warnings: list[str] = []
    generated_at = datetime.now(timezone.utc)
    metadata = api(f"repos/{repository}")
    views = optional_api(f"repos/{repository}/traffic/views", warnings, "traffic views")
    clones = optional_api(f"repos/{repository}/traffic/clones", warnings, "traffic clones")
    referrers = optional_api(
        f"repos/{repository}/traffic/popular/referrers", warnings, "popular referrers"
    )
    paths = optional_api(
        f"repos/{repository}/traffic/popular/paths", warnings, "popular paths"
    )
    start, end, window_source = resolve_window(views, clones, generated_at)

    try:
        latest_release = api(f"repos/{repository}/releases/latest")
    except GitHubError as exc:
        if "(HTTP 404)" not in str(exc):
            warnings.append(f"latest release unavailable: {exc}")
        latest_release = None

    graph_total, star_daily, star_status = collect_recent_stars(
        owner, name, start, end, warnings
    )
    current_stars = int(metadata.get("stargazers_count", 0))
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": generated_at.isoformat(),
        "window": {
            "days": (end.date() - start.date()).days + 1,
            "start_utc": start.date().isoformat(),
            "end_utc": end.date().isoformat(),
            "source": window_source,
        },
        "repository": repository_block(metadata),
        "access": {
            "traffic": {"status": traffic_access([views, clones, referrers, paths])},
            "star_events": {
                "status": star_status,
            },
        },
        "traffic": {
            "views": traffic_block(views, start, end),
            "clones": traffic_block(clones, start, end),
            "popular_referrers": referrers,
            "popular_paths": paths,
        },
        "stars": {
            "current": current_stars,
            "graphql_total": graph_total,
            "window_additions": sum(item["count"] for item in star_daily),
            "daily": star_daily,
            "comparison": comparison(star_daily) if star_daily else None,
            "peak": peak(star_daily),
        },
        "community": community_block(metadata, latest_release),
        "warnings": warnings,
    }


def parse_args() -> argparse.Namespace:
    """Parse the optional repository, output path, and compact JSON flag."""
    parser = argparse.ArgumentParser(
        description="Collect a GitHub repository traffic and growth snapshot."
    )
    parser.add_argument(
        "repository",
        nargs="?",
        help="Repository in OWNER/REPO form; defaults to the current checkout.",
    )
    parser.add_argument("--output", type=Path, help="Write JSON to this path.")
    parser.add_argument("--compact", action="store_true", help="Emit compact JSON.")
    return parser.parse_args()


def write_snapshot(path: Path, content: str) -> None:
    """Replace the output with a new private file, so earlier readers keep only the old one.

    A symlink is refused only as the output file itself; linked parent folders are followed.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise OSError(f"refusing symlink output: {path}")
    if path.exists() and not path.is_file():
        raise OSError(f"refusing output that is not a regular file: {path}")
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)  # mode 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(content)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def main() -> int:
    """Write the snapshot as JSON and return the exit code for the collection attempt."""
    args = parse_args()
    try:
        repository = args.repository or detect_repository()
        if not REPO_PATTERN.fullmatch(repository):
            print("error: repository must use OWNER/REPO format", file=sys.stderr)
            return 2

        snapshot = build_snapshot(repository)
    except FileNotFoundError:
        print("error: GitHub CLI 'gh' is required", file=sys.stderr)
        return 2
    except GitHubError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    indent = None if args.compact else 2
    content = json.dumps(snapshot, ensure_ascii=False, indent=indent) + "\n"
    if args.output:
        try:
            write_snapshot(args.output, content)
        except OSError as exc:
            print(f"error: cannot write snapshot: {exc}", file=sys.stderr)
            return 2
        print(args.output)
    else:
        print(content, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
