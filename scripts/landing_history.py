#!/usr/bin/env python3
"""Build the server-side landing-range history used by the website.

The public payload contains 30-minute samples, observed center transitions and
derived statistics. It intentionally does not expose raw Telegram messages or
other alert-service state.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable


STATE_DIR = Path(os.environ.get("MUSK_ALERT_STATE_DIR", "/var/lib/musk-quant"))
HISTORY_FILE = STATE_DIR / "landing-history.json"
EVENTS_FILE = STATE_DIR / "watch-events.jsonl"
SAMPLE_SECONDS = int(os.environ.get("MUSK_LANDING_SAMPLE_SECONDS", "1800"))
KEEP_MARKETS = 4

WATCH_LINE = re.compile(
    r"^(?P<ts>\S+)\s+.*?\[watch\]\s+(?P<slug>\S+)\s+"
    r".*?\bcenter=(?P<range>\S+)\s+mu=(?P<mu>[0-9.]+)\s+"
    r"hours=(?P<hours>[0-9.]+)"
)


def parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def epoch_ms(value: datetime) -> int:
    return int(value.timestamp() * 1000)


def read_history() -> dict:
    try:
        payload = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def write_history(history: dict) -> None:
    history["version"] = 1
    history["sampleMinutes"] = SAMPLE_SECONDS // 60
    history["source"] = "musk-alert-server"
    history.setdefault("markets", {})

    # Nginx exposes this read-only state file at /musk-landing.json.
    encoded = json.dumps(history, ensure_ascii=False, separators=(",", ":"))
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = HISTORY_FILE.with_suffix(f"{HISTORY_FILE.suffix}.tmp")
    temporary.write_text(encoded, encoding="utf-8")
    os.replace(temporary, HISTORY_FILE)
    os.chmod(HISTORY_FILE, 0o644)


def read_center_alerts(slug: str) -> list[dict]:
    alerts: list[dict] = []
    try:
        lines = EVENTS_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return alerts
    for line in lines:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("kind") == "center_drift" and row.get("market") == slug:
            alerts.append(row)
    return alerts


def normalize_point(
    timestamp: datetime,
    range_name: str,
    center: float | None,
    hours_remaining: float | None = None,
) -> dict | None:
    if not range_name or range_name == "—":
        return None
    return {
        "ts": epoch_ms(timestamp),
        "range": range_name,
        "center": round(float(center), 2) if center is not None else None,
        "hoursRemaining": (
            round(float(hours_remaining), 2) if hours_remaining is not None else None
        ),
    }


def collect_journal_points(
    slug: str,
    coverage_start: str | None = None,
    coverage_end: str | None = None,
) -> list[dict]:
    """Recover minute-level center observations from the alert service journal."""
    command = [
        "journalctl",
        "-u",
        "musk-alert",
        "--no-pager",
        "-o",
        "short-iso",
    ]
    if coverage_start:
        command.extend(["--since", coverage_start])
    if coverage_end:
        command.extend(["--until", coverage_end])

    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    points_by_minute: dict[int, dict] = {}
    assert process.stdout is not None
    for line in process.stdout:
        match = WATCH_LINE.search(line)
        if not match or match.group("slug") != slug:
            continue
        point = normalize_point(
            parse_iso(match.group("ts")),
            match.group("range"),
            float(match.group("mu")),
            float(match.group("hours")),
        )
        if point:
            points_by_minute[point["ts"] // 60_000] = point
    process.wait()
    if process.returncode != 0:
        raise RuntimeError(f"journalctl exited with {process.returncode}")
    return [points_by_minute[key] for key in sorted(points_by_minute)]


def collapse_samples(points: Iterable[dict], interval_ms: int) -> list[dict]:
    by_bucket: dict[int, dict] = {}
    for point in sorted(points, key=lambda item: item["ts"]):
        bucket = point["ts"] // interval_ms
        by_bucket[bucket] = {
            "ts": point["ts"],
            "range": point["range"],
            "center": point.get("center"),
            "hoursRemaining": point.get("hoursRemaining"),
        }
    return [by_bucket[key] for key in sorted(by_bucket)]


def extract_transitions(points: list[dict]) -> list[dict]:
    transitions: list[dict] = []
    previous: dict | None = None
    for point in points:
        if previous is None:
            previous = point
            continue
        if point["range"] == previous["range"]:
            previous = point
            continue
        gap_minutes = round((point["ts"] - previous["ts"]) / 60_000, 1)
        transitions.append(
            {
                "ts": point["ts"],
                "from": previous["range"],
                "to": point["range"],
                "fromCenter": previous.get("center"),
                "toCenter": point.get("center"),
                "hoursRemaining": point.get("hoursRemaining"),
                "gapMinutes": gap_minutes,
            }
        )
        previous = point
    return transitions


def annotate_alerts(market: dict) -> None:
    alerts = read_center_alerts(market["slug"])
    for transition in market.get("transitions", []):
        match = None
        for alert in alerts:
            try:
                alert_ts = epoch_ms(parse_iso(alert["ts"]))
            except (KeyError, ValueError):
                continue
            if (
                alert.get("center_range") == transition["to"]
                and abs(alert_ts - transition["ts"]) <= 10 * 60_000
            ):
                match = alert
                break
        transition["alerted"] = bool(match)
        if match:
            transition["hoursRemaining"] = match.get("hoursRemaining")

    market["alerts"] = [
        {
            "ts": epoch_ms(parse_iso(alert["ts"])),
            "range": alert.get("center_range"),
            "center": alert.get("mu"),
            "hoursRemaining": alert.get("hoursRemaining"),
        }
        for alert in alerts
        if alert.get("ts")
    ]


def summarize(market: dict, coverage_end_ms: int | None = None) -> dict:
    samples = sorted(market.get("samples", []), key=lambda item: item["ts"])
    transitions = sorted(
        market.get("transitions", []), key=lambda item: item["ts"]
    )
    if not samples:
        market["summary"] = {"totalSamples": 0, "totalTransitions": 0}
        market["ranges"] = []
        return market

    coverage_start = samples[0]["ts"]
    coverage_end = max(
        coverage_end_ms or 0,
        samples[-1]["ts"],
        *(point["ts"] for point in transitions),
    )
    if coverage_end <= coverage_start:
        coverage_end = coverage_start + 1

    # Samples and transitions form the complete piecewise-constant state list.
    state_points: list[tuple[int, str, str]] = [
        (point["ts"], point["range"], "sample") for point in samples
    ]
    state_points.extend(
        (point["ts"], point["to"], "transition") for point in transitions
    )
    state_points.sort(key=lambda item: (item[0], 0 if item[2] == "transition" else 1))

    combined: list[tuple[int, str]] = []
    for timestamp, range_name, _ in state_points:
        if combined and combined[-1][1] == range_name:
            continue
        combined.append((timestamp, range_name))

    stats: dict[str, dict] = {}
    for index, (timestamp, range_name) in enumerate(combined):
        next_timestamp = (
            combined[index + 1][0] if index + 1 < len(combined) else coverage_end
        )
        duration = max(0, next_timestamp - timestamp)
        row = stats.setdefault(
            range_name,
            {
                "range": range_name,
                "sampleCount": 0,
                "sampleShare": 0.0,
                "dwellMs": 0,
                "dwellShare": 0.0,
                "episodes": 0,
                "longestStayMs": 0,
                "firstSeen": timestamp,
                "lastSeen": timestamp,
            },
        )
        row["dwellMs"] += duration
        row["episodes"] += 1
        row["longestStayMs"] = max(row["longestStayMs"], duration)
        row["lastSeen"] = max(row["lastSeen"], next_timestamp)

    total_dwell = max(1, coverage_end - coverage_start)
    total_samples = len(samples)
    for point in samples:
        row = stats.setdefault(
            point["range"],
            {
                "range": point["range"],
                "sampleCount": 0,
                "sampleShare": 0.0,
                "dwellMs": 0,
                "dwellShare": 0.0,
                "episodes": 0,
                "longestStayMs": 0,
                "firstSeen": point["ts"],
                "lastSeen": point["ts"],
            },
        )
        row["sampleCount"] += 1
        row["firstSeen"] = min(row["firstSeen"], point["ts"])
        row["lastSeen"] = max(row["lastSeen"], point["ts"])

    rows: list[dict] = []
    for row in stats.values():
        row["sampleShare"] = (
            round(row["sampleCount"] / total_samples * 100, 1)
            if total_samples
            else 0.0
        )
        row["dwellShare"] = round(row["dwellMs"] / total_dwell * 100, 1)
        rows.append(row)
    rows.sort(key=lambda row: (-row["dwellMs"], -row["sampleCount"], row["range"]))

    latest = samples[-1]
    market["coverageStart"] = coverage_start
    market["coverageEnd"] = coverage_end
    market["ranges"] = rows
    market["latest"] = latest
    market["summary"] = {
        "totalSamples": total_samples,
        "totalTransitions": len(transitions),
        "coverageMs": coverage_end - coverage_start,
        "expectedSamples": max(1, (coverage_end - coverage_start) // (SAMPLE_SECONDS * 1000) + 1),
        "coverageRatio": round(
            total_samples
            / max(1, (coverage_end - coverage_start) // (SAMPLE_SECONDS * 1000) + 1),
            3,
        ),
    }
    return market


def merge_and_write(market: dict) -> dict:
    history = read_history()
    markets = history.setdefault("markets", {})
    markets[market["slug"]] = market
    for old_slug, _ in sorted(
        markets.items(),
        key=lambda item: item[1].get("coverageEnd", 0),
        reverse=True,
    )[KEEP_MARKETS:]:
        markets.pop(old_slug, None)
    history["updatedAt"] = epoch_ms(datetime.now(timezone.utc))
    write_history(history)
    return history


def backfill_market(
    slug: str,
    title: str,
    start_date: str,
    end_date: str,
    coverage_start: str | None = None,
    coverage_end: str | None = None,
) -> dict:
    points = collect_journal_points(slug, coverage_start, coverage_end)
    if not points:
        raise RuntimeError(f"no journal observations found for {slug}")
    samples = collapse_samples(points, SAMPLE_SECONDS * 1000)
    transitions = extract_transitions(points)
    market = {
        "slug": slug,
        "title": title,
        "startDate": start_date,
        "endDate": end_date,
        "samples": samples,
        "transitions": transitions,
        "current": points[-1],
    }
    annotate_alerts(market)
    summarize(market, points[-1]["ts"])
    merge_and_write(market)
    return market


def update_market(
    slug: str,
    title: str,
    start_date: str,
    end_date: str,
    range_name: str,
    center: float,
    hours_remaining: float,
    now: datetime | None = None,
) -> bool:
    """Append the current server observation when a sample or change is due."""
    if not range_name or range_name == "—":
        return False
    now = now or datetime.now(timezone.utc)
    point = normalize_point(now, range_name, center, hours_remaining)
    if not point:
        return False

    history = read_history()
    markets = history.setdefault("markets", {})
    market = markets.get(slug)
    if not market:
        market = {
            "slug": slug,
            "title": title,
            "startDate": start_date,
            "endDate": end_date,
            "samples": [],
            "transitions": [],
        }

    samples = market.setdefault("samples", [])
    transitions = market.setdefault("transitions", [])
    changed = False
    last_sample = samples[-1] if samples else None
    state_events = [
        (point["ts"], point["range"], point.get("center")) for point in samples
    ]
    state_events.extend(
        (point["ts"], point["to"], point.get("toCenter"))
        for point in transitions
    )
    last_state = max(state_events, key=lambda item: item[0]) if state_events else None
    last_range = last_state[1] if last_state else None

    if last_state and range_name != last_range:
        transitions.append(
            {
                "ts": point["ts"],
                "from": last_range,
                "to": range_name,
                "fromCenter": last_state[2],
                "toCenter": point["center"],
                "hoursRemaining": point["hoursRemaining"],
                "gapMinutes": round((point["ts"] - last_state[0]) / 60_000, 1),
            }
        )
        changed = True

    sample_bucket_changed = (
        not last_sample
        or last_sample["ts"] // (SAMPLE_SECONDS * 1000)
        != point["ts"] // (SAMPLE_SECONDS * 1000)
    )
    if sample_bucket_changed:
        samples.append(
            {
                "ts": point["ts"],
                "range": range_name,
                "center": point["center"],
                "hoursRemaining": point["hoursRemaining"],
            }
        )
        changed = True

    market["current"] = point
    if not changed and market.get("current", {}).get("range") == range_name:
        # Do not rewrite the public JSON on unchanged one-minute polls.
        return False

    market["samples"] = samples
    market["transitions"] = transitions
    annotate_alerts(market)
    summarize(market, point["ts"])
    merge_and_write(market)
    return True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--backfill", action="store_true")
    parser.add_argument("--market", required=True)
    parser.add_argument("--title", default="")
    parser.add_argument("--start-date", default="")
    parser.add_argument("--end-date", default="")
    parser.add_argument("--coverage-start")
    parser.add_argument("--coverage-end")
    args = parser.parse_args()

    if not args.backfill:
        raise SystemExit("only --backfill is supported from the CLI")
    market = backfill_market(
        args.market,
        args.title,
        args.start_date,
        args.end_date,
        args.coverage_start,
        args.coverage_end,
    )
    print(
        json.dumps(
            {
                "market": market["slug"],
                "samples": len(market["samples"]),
                "transitions": len(market["transitions"]),
                "coverage": [
                    market["coverageStart"],
                    market["coverageEnd"],
                ],
                "ranges": market["ranges"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
