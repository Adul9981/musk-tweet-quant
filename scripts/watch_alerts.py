#!/usr/bin/env python3
"""Low-price and rebound watch alerts for the active Musk tweet market.

The service only sends notifications and writes an audit trail. It never places
orders or touches wallet credentials.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from musk_tgbot import (
    bj_now,
    parse_range,
    poisson_prob,
    send_tg,
)
from landing_history import update_market


GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
XTRACKER = "https://xtracker.polymarket.com"
CLOB_HISTORY_PROXY = os.environ.get(
    "MUSK_CLOB_HISTORY_PROXY",
    "https://musk-tweet-quant-rtmv.vercel.app/api/gist-data",
)
STATE_DIR = Path(os.environ.get("MUSK_ALERT_STATE_DIR", "/var/lib/musk-quant"))
STATE_FILE = STATE_DIR / "watch-state.json"
EVENTS_FILE = STATE_DIR / "watch-events.jsonl"
LOW_PRICE = float(os.environ.get("MUSK_LOW_PRICE_CENTS", "10"))
REBOUND_CENTS = float(os.environ.get("MUSK_REBOUND_CENTS", "3"))
MIN_HOURS_REMAINING = float(os.environ.get("MUSK_MIN_HOURS_REMAINING", "6"))
MAX_HOURS_REMAINING = float(os.environ.get("MUSK_MAX_HOURS_REMAINING", "72"))
ENTRY_WINDOW_HOURS = float(os.environ.get("MUSK_ENTRY_WINDOW_HOURS", "76"))
ENTRY_WINDOW_MIN_HOURS = float(os.environ.get("MUSK_ENTRY_WINDOW_MIN_HOURS", "48"))
BOUNDARY_MIN_HOURS = float(os.environ.get("MUSK_BOUNDARY_MIN_HOURS", "0.05"))
BOUNDARY_MAX_HOURS = float(os.environ.get("MUSK_BOUNDARY_MAX_HOURS", "72"))
BOUNDARY_ZONE_TWEETS = int(os.environ.get("MUSK_BOUNDARY_ZONE_TWEETS", "5"))
BOUNDARY_MAX_PRICE = float(os.environ.get("MUSK_BOUNDARY_MAX_PRICE_CENTS", "22"))
BOUNDARY_COOLDOWN_SECONDS = int(os.environ.get("MUSK_BOUNDARY_COOLDOWN_SECONDS", "21600"))
BOUNDARY_STATE_CHANGE_COOLDOWN_SECONDS = int(
    os.environ.get("MUSK_BOUNDARY_STATE_CHANGE_COOLDOWN_SECONDS", "600")
)
BOUNDARY_PRICE_DROP_COOLDOWN_SECONDS = int(
    os.environ.get("MUSK_BOUNDARY_PRICE_DROP_COOLDOWN_SECONDS", "7200")
)
REACHABILITY_MIN_HOURS = float(os.environ.get("MUSK_REACHABILITY_MIN_HOURS", "0.15"))
REACHABILITY_MAX_HOURS = float(os.environ.get("MUSK_REACHABILITY_MAX_HOURS", "72"))
REACHABILITY_BUFFER_TWEETS = int(
    os.environ.get("MUSK_REACHABILITY_BUFFER_TWEETS", "2")
)
REACHABILITY_COOLDOWN_SECONDS = int(
    os.environ.get("MUSK_REACHABILITY_COOLDOWN_SECONDS", "28800")
)
REACHABILITY_PRICE_DROP_COOLDOWN_SECONDS = int(
    os.environ.get("MUSK_REACHABILITY_PRICE_DROP_COOLDOWN_SECONDS", "7200")
)
RADAR_MIN_HOURS = float(os.environ.get("MUSK_RADAR_MIN_HOURS", "0.15"))
RADAR_MAX_HOURS = float(os.environ.get("MUSK_RADAR_MAX_HOURS", "72"))
RADAR_MAX_PRICE = float(os.environ.get("MUSK_RADAR_MAX_PRICE_CENTS", "22"))
RADAR_MIN_MODEL_PCT = float(os.environ.get("MUSK_RADAR_MIN_MODEL_PCT", "2.5"))
RADAR_MIN_VR = float(os.environ.get("MUSK_RADAR_MIN_VR", "1.15"))
RADAR_COOLDOWN_SECONDS = int(os.environ.get("MUSK_RADAR_COOLDOWN_SECONDS", "43200"))
RADAR_NEW_TOP_COOLDOWN_SECONDS = int(
    os.environ.get("MUSK_RADAR_NEW_TOP_COOLDOWN_SECONDS", "7200")
)
POLL_SECONDS = max(30, int(os.environ.get("MUSK_ALERT_POLL_SECONDS", "60")))
RANGE_ID = re.compile(r"(\d+)\s*-\s*(\d+)")
RANGE_PLUS = re.compile(r"(\d+)\s*\+")
MORPHOLOGY_NAMES = {
    "A": "全程碾压型",
    "B": "快速确立型",
    "C": "中期反超型",
    "D": "末期追赶型",
    "E": "临门一脚型",
    "F": "领先险守型",
}
MORPHOLOGY_ACTIONS = {
    "A": "领先方持续占优，关注是否仍有无追赶迹象",
    "B": "拉锯后已确立方向，重点看领先优势能否维持",
    "C": "反超正在形成，仍需后续价格或推文确认",
    "D": "末期追赶正在形成，高风险高弹性",
    "E": "长期低价后出现垂直启动，只在推文与盘口共振时成立",
    "F": "领先方遭末期急追，注意反转风险",
}
HOURLY_WEIGHTS_BJ = [
    0.0495, 0.0500, 0.0512, 0.0503, 0.0415, 0.0310,
    0.0263, 0.0335, 0.0350, 0.0295, 0.0240, 0.0256,
    0.0280, 0.0699, 0.0785, 0.0616, 0.0530, 0.0270,
    0.0183, 0.0223, 0.0347, 0.0467, 0.0603, 0.0522,
]


def fetch_json(url, timeout=20):
    request = Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
            "Accept": "application/json",
        },
    )
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def parse_json_field(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return []
    return value or []


def event_hours_remaining(end_date: str) -> float:
    try:
        end = datetime.fromisoformat(end_date.replace("Z", "+00:00"))
        return max(0.0, (end - utc_now()).total_seconds() / 3600)
    except (TypeError, ValueError):
        return 0.0


def discover_active_event():
    candidates = []
    try:
        payload = fetch_json(
            f"{GAMMA}/events?active=true&closed=false&limit=200&order=endDate&ascending=true"
        )
        for event in payload if isinstance(payload, list) else []:
            slug = str(event.get("slug") or "")
            title = str(event.get("title") or "")
            if "elon-musk-of-tweets" not in slug and "Musk # tweets" not in title:
                continue
            if event.get("closed") or event.get("archived"):
                continue
            hours = event_hours_remaining(str(event.get("endDate") or ""))
            if hours > 0:
                candidates.append((hours, event))
    except Exception:
        pass

    # Gamma's list endpoint can return 406 to some clients. Exact weekly slugs
    # are stable and remain a reliable fallback.
    if not candidates:
        today = utc_now().date()
        months = [
            "january", "february", "march", "april", "may", "june",
            "july", "august", "september", "october", "november", "december",
        ]
        for offset in range(-10, 2):
            start = today.fromordinal(today.toordinal() + offset)
            end = start.fromordinal(start.toordinal() + 7)
            slug = (
                f"elon-musk-of-tweets-{months[start.month - 1]}-{start.day}-"
                f"{months[end.month - 1]}-{end.day}-{end.year}"
            )
            try:
                payload = fetch_json(f"{GAMMA}/events?slug={slug}")
            except Exception:
                continue
            if not isinstance(payload, list) or not payload:
                continue
            event = payload[0]
            hours = event_hours_remaining(str(event.get("endDate") or ""))
            if hours > 0 and not event.get("closed"):
                candidates.append((hours, event))

    candidates.sort(key=lambda item: item[0])
    return candidates[0][1] if candidates else None


def normalize_market(event):
    start_date = str(event.get("startDate") or "")
    end_date = str(event.get("endDate") or "")
    ranges = []
    for market in event.get("markets") or []:
        if market.get("closed") or market.get("archived"):
            continue
        question = str(market.get("question") or "")
        match = RANGE_ID.search(question)
        if match:
            low, high = int(match.group(1)), int(match.group(2))
            label = f"{low}-{high}"
        else:
            match = RANGE_PLUS.search(question)
            if not match:
                continue
            low = int(match.group(1))
            high = low + 999
            label = f"{low}+"
        prices = parse_json_field(market.get("outcomePrices"))
        token_ids = parse_json_field(market.get("clobTokenIds"))
        try:
            outcome_price = round(float(prices[0]) * 100, 2)
        except (IndexError, TypeError, ValueError):
            continue
        def cents(value):
            try:
                return round(float(value) * 100, 2) if value is not None else None
            except (TypeError, ValueError):
                return None

        best_bid = cents(market.get("bestBid"))
        best_ask = cents(market.get("bestAsk"))
        last_price = cents(market.get("lastTradePrice"))
        spread_value = cents(market.get("spread"))
        change24h = cents(market.get("oneDayPriceChange"))
        price = next(
            (value for value in (best_ask, last_price, outcome_price) if value and value > 0),
            None,
        )
        if price is None:
            continue
        ranges.append(
            {
                "range": label,
                "parsed": (low, high),
                "price": price,
                "outcome_price": outcome_price,
                "best_bid": best_bid,
                "best_ask": best_ask,
                "last_price": last_price,
                "spread": spread_value,
                "change24h": change24h,
                "liquidity": float(market.get("liquidity") or 0),
                "slug": market.get("slug") or "",
                "token_id": token_ids[0] if token_ids else None,
            }
        )
    ranges.sort(key=lambda row: row["parsed"][0])
    return {
        "slug": event.get("slug") or "",
        "title": event.get("title") or "",
        "start_date": start_date,
        "end_date": end_date,
        "hours_remaining": event_hours_remaining(end_date),
        "ranges": ranges,
        "event_url": f"https://polymarket.com/event/{event.get('slug', '')}",
    }


def parse_datetime(value: str) -> datetime:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def fetch_matching_tracking(market):
    payload = fetch_json(f"{XTRACKER}/api/users/elonmusk/trackings?activeOnly=true")
    market_end = parse_datetime(market["end_date"])
    matched = []
    for tracking in payload.get("data", []):
        title = str(tracking.get("title") or "")
        if "Musk" not in title or "# tweets" not in title:
            continue
        try:
            tracking_end = parse_datetime(tracking.get("endDate"))
            delta = abs((tracking_end - market_end).total_seconds())
        except (TypeError, ValueError):
            continue
        if delta <= 3 * 3600:
            matched.append((delta, tracking))
    if not matched:
        raise RuntimeError(
            f"no xtracker period matches market end {market['end_date']}"
        )
    matched.sort(key=lambda item: item[0])
    tracking = matched[0][1]
    detail = fetch_json(
        f"{XTRACKER}/api/trackings/{tracking['id']}?includeStats=true"
    )
    data = detail.get("data") or {}
    stats = data.get("stats") or {}
    if not stats:
        raise RuntimeError("matched tracking returned no stats")
    return {
        "id": tracking["id"],
        "title": data.get("title") or tracking.get("title"),
        "start": parse_datetime(data.get("startDate") or tracking.get("startDate")),
        "end": parse_datetime(data.get("endDate") or tracking.get("endDate")),
        "stats": stats,
    }


def compute_market_mu(tracking):
    stats = tracking["stats"]
    start = tracking["start"]
    end = tracking["end"]
    now = utc_now()
    total = float(stats.get("total") or stats.get("cumulative") or 0)
    period_hours = max(1.0, (end - start).total_seconds() / 3600)
    elapsed_hours = max(1.0, min(period_hours, (now - start).total_seconds() / 3600))
    remaining_hours = max(0.0, (end - now).total_seconds() / 3600)

    hourly = []
    for point in stats.get("daily") or []:
        try:
            ts = parse_datetime(point.get("date"))
            count = float(point.get("count") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        if start <= ts <= now:
            hourly.append((ts, count))

    recent_cutoff = now.timestamp() - 24 * 3600
    recent = [(ts, count) for ts, count in hourly if ts.timestamp() >= recent_cutoff]
    recent_hours = max(
        1.0,
        min(24.0, (now - max(start, datetime.fromtimestamp(recent_cutoff, timezone.utc))).total_seconds() / 3600),
    )
    overall_per_hour = total / elapsed_hours if elapsed_hours else 0.0
    recent_per_hour = (
        sum(count for _, count in recent) / recent_hours if recent else overall_per_hour
    )
    blended_per_hour = 0.6 * recent_per_hour + 0.4 * overall_per_hour
    simple_mu = total + overall_per_hour * remaining_hours
    scenario_mu = total + blended_per_hour * remaining_hours
    now_bj = now.astimezone(ZoneInfo("Asia/Shanghai"))
    hour = now_bj.hour
    minute_fraction = (60 - now_bj.minute) / 60
    weight_sum = HOURLY_WEIGHTS_BJ[hour] * minute_fraction
    full_hours_left = max(0, int(remaining_hours) - 1)
    for offset in range(1, full_hours_left + 1):
        weight_sum += HOURLY_WEIGHTS_BJ[(hour + offset) % 24]
    overall_daily = overall_per_hour * 24
    mu = total + overall_daily * weight_sum
    blended_daily = blended_per_hour * 24
    meta = {
        "elapsed_hours": round(elapsed_hours, 2),
        "remaining_hours": round(remaining_hours, 2),
        "overall_daily": round(overall_daily, 1),
        "recent_daily": round(recent_per_hour * 24, 1),
        "blended_daily": round(blended_daily, 1),
        "baseline_mu": round(simple_mu, 1),
        "scenario_mu": round(scenario_mu, 1),
        "time_weight": round(weight_sum, 3),
        "deviation_pct": round((blended_daily - 43.4) / 43.4 * 100, 1),
        "tracking_id": tracking["id"],
        "tracking_title": tracking["title"],
    }
    stats_out = {
        **stats,
        "total": int(total),
        "hours_rem": remaining_hours,
        "days_rem": remaining_hours / 24,
        "period_id": f"{start.date().isoformat()}_{end.date().isoformat()}",
    }
    return round(mu, 1), meta, stats_out


def analyze_ranges(market, mu):
    total_probability = 0.0
    rows = []
    for row in market["ranges"]:
        probability = poisson_prob(row["parsed"][0], row["parsed"][1], mu)
        total_probability += probability
        rows.append({**row, "raw_probability": probability})
    for row in rows:
        row["model_probability"] = (
            row["raw_probability"] / total_probability * 100
            if total_probability > 0
            else 0.0
        )
        row["vr"] = (
            row["model_probability"] / row["price"] if row["price"] > 0 else 0.0
        )
    return rows


def clob_history(token_id: str, limit_minutes: int = 180):
    if not token_id:
        return []
    url = f"{CLOB}/prices-history?market={token_id}&interval=1d&fidelity=1"
    try:
        payload = fetch_json(url, timeout=8)
    except Exception:
        return []
    cutoff = utc_now().timestamp() - limit_minutes * 60
    return [
        {"ts": int(point["t"]), "price": round(float(point["p"]) * 100, 2)}
        for point in payload.get("history", [])
        if int(point.get("t", 0)) >= cutoff
    ]


def clob_hourly_history(token_id: str, hours: int = 50):
    """Fetch hourly history for the morphology classifier."""
    if not token_id:
        return []
    payload = None
    proxy_url = (
        f"{CLOB_HISTORY_PROXY}?mode=clob-history&market={token_id}"
        "&interval=1w&fidelity=60"
    )
    try:
        payload = fetch_json(proxy_url, timeout=10)
    except Exception:
        payload = None
    if not payload or not payload.get("history"):
        since = int(utc_now().timestamp() - hours * 3600)
        url = (
            f"{CLOB}/prices-history?market={token_id}&interval=1w"
            f"&fidelity=60&startTs={since}"
        )
        try:
            payload = fetch_json(url, timeout=8)
        except Exception:
            return []
    return [
        {"ts": int(point["t"]) * 1000, "price": float(point["p"])}
        for point in payload.get("history", [])
    ]


def predict_morphology(candidate_history, comparison_history):
    """Port the site's six-shape heuristic classifier to the alert service.

    The first series is the candidate being evaluated. The classifier is
    intentionally presented as a reference signal, never as a certain result.
    """
    length = min(len(candidate_history), len(comparison_history))
    if length < 4:
        return None
    green = candidate_history[-length:]
    red = comparison_history[-length:]
    g_now, r_now = green[-1], red[-1]

    green_lead = 0
    for index in range(length - 1, -1, -1):
        if green[index] > red[index]:
            green_lead += 1
        else:
            break
    red_lead = 0
    for index in range(length - 1, -1, -1):
        if red[index] > green[index]:
            red_lead += 1
        else:
            break

    crossovers = sum(
        1
        for index in range(max(0, length - 36), length - 1)
        if (green[index] > red[index]) != (green[index + 1] > red[index + 1])
    )
    red_gain_12 = r_now - red[max(0, length - 13)]
    green_gain_6 = g_now - green[max(0, length - 7)]
    green_min = min(green)
    red_max = max(red)

    scores = {
        "A": (0.4 if g_now > r_now else 0)
        + (
            0.4
            if green_lead >= min(24, length)
            else green_lead / max(length, 1) * 0.3
        )
        + (0.2 if red_gain_12 < 0.07 else 0),
        "B": (0.3 if g_now > r_now else 0)
        + (0.35 if 1 <= crossovers <= 4 else 0)
        + (0.35 if 10 <= green_lead < 40 else 0),
        "C": (0.25 if g_now > r_now else 0.1)
        + (0.3 if crossovers >= 1 else 0)
        + (0.4 if 2 <= green_lead < 24 else 0)
        + (0.05 if g_now > r_now and red_lead == 0 and green_lead < 24 else 0),
        "D": (0.25 if g_now < r_now or green_lead < 8 else 0)
        + (0.5 if green_gain_6 > 0.09 else 0.25 if green_gain_6 > 0.04 else 0)
        + (0.25 if red_lead >= 10 or red_max > 0.45 else 0),
        "E": (0.3 if g_now < r_now else 0)
        + (0.3 if red_max > 0.55 else 0)
        + (0.4 if g_now < 0.20 and green_gain_6 < 0.05 else 0),
        "F": (0.35 if g_now > r_now else 0)
        + (0.5 if red_gain_12 > 0.10 else 0.25 if red_gain_12 > 0.05 else 0)
        + (0.15 if green_lead >= 18 else 0),
    }
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    code, score = ranked[0]
    second = ranked[1][0]
    reasons = {
        "A": f"候选已连续领先 {green_lead}h，对照近12h仅上涨 {red_gain_12 * 100:.0f}%",
        "B": f"经历 {crossovers} 次拉锯后，候选已连续领先 {green_lead}h",
        "C": f"候选约 {green_lead}h 前切入领先，仍处确认窗口",
        "D": f"候选近6h上涨 {green_gain_6 * 100:.0f}%，末期追赶正在形成",
        "E": f"候选长期低位 {g_now * 100:.1f}¢，近6h尚未形成有效启动",
        "F": f"候选仍领先，但对照近12h急追 {red_gain_12 * 100:.0f}%",
    }
    return {
        "code": code,
        "name": MORPHOLOGY_NAMES[code],
        "confidence": round(min(0.92, score) * 100),
        "reason": reasons[code],
        "action": MORPHOLOGY_ACTIONS[code],
        "second": second,
        "second_name": MORPHOLOGY_NAMES[second],
        "green_min": round(green_min * 100, 2),
    }


def morphology_for_pair(primary, comparison, cache):
    """Run the morphology classifier for a candidate against a reference row."""
    if not primary or not comparison or primary["range"] == comparison["range"]:
        return None
    for key, row in (("primary", primary), ("comparison", comparison)):
        cache_key = (key, row.get("token_id"))
        if cache_key not in cache:
            cache[cache_key] = (
                clob_hourly_history(row.get("token_id"))
                if row.get("token_id")
                else []
            )
    primary_points = cache[("primary", primary.get("token_id"))]
    comparison_points = cache[("comparison", comparison.get("token_id"))]
    if not primary_points or not comparison_points:
        return None

    primary_map = {
        round(point["ts"] / 3_600_000): point["price"] for point in primary_points
    }
    comparison_map = {
        round(point["ts"] / 3_600_000): point["price"]
        for point in comparison_points
    }
    common_hours = sorted(set(primary_map) & set(comparison_map))[-48:]
    if len(common_hours) < 4:
        return None
    return predict_morphology(
        [primary_map[hour] for hour in common_hours],
        [comparison_map[hour] for hour in common_hours],
    )


def format_market_context(market, center, mu, stats, meta, rows=None):
    total = int(stats.get("total") or 0)
    overall_daily = float(meta.get("overall_daily") or 0)
    recent_daily = float(meta.get("recent_daily") or 0)
    scenario = float(meta.get("scenario_mu") or mu)
    center_range = center["range"] if center else "—"
    actual_range = row_containing_count(rows or [], total)
    actual_line = (
        f"\n当前推文实落区间：`{actual_range['range']}`（按累计 {total} 条）"
        if actual_range
        else ""
    )
    return (
        f"当前累计：{total} 条\n"
        f"当前模型落点：`{center_range}`（~{mu:.0f} 条）{actual_line}\n"
        f"近24h加速情景：~{scenario:.0f} 条\n"
        f"全程节奏：{overall_daily:.1f} 条/天 · 近24h：{recent_daily:.1f} 条/天\n"
        f"剩余：{market['hours_remaining']:.2f} 小时"
    )


def row_progress(row, total, hours_remaining):
    low, high = row["parsed"]
    if low <= total <= high:
        return "累计推文已经落在该区间内", 0.0, True
    if total < low:
        needed = low - total
        required_hourly = needed / max(hours_remaining, 0.05)
        return (
            f"还差 {needed} 条进入下沿 · 所需均速 {required_hourly:.1f} 条/小时",
            required_hourly,
            False,
        )
    return f"已越过区间上沿 {total - high:.0f} 条", 0.0, False


def format_morphology(pattern):
    if not pattern:
        return "形态参考：有效小时历史不足，暂不判断"
    return (
        f"形态参考：`{pattern['code']} · {pattern['name']}`"
        f"（{pattern['confidence']}%）\n"
        f"• {pattern['reason']}\n"
        f"• {pattern['action']}\n"
        f"• 次可能：{pattern['second']} · {pattern['second_name']}（启发式，待验证）"
    )


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    return {"period": "", "ranges": {}, "last_error": None}


def save_state(state):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def record(signal):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with EVENTS_FILE.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(signal, ensure_ascii=False) + "\n")


def cooldown_ok(row, kind, seconds):
    last = row.get(f"{kind}_sent_at")
    if not last:
        return True
    try:
        return (utc_now() - datetime.fromisoformat(last)).total_seconds() >= seconds
    except ValueError:
        return True


def history_min(history, minutes):
    cutoff = utc_now().timestamp() - minutes * 60
    values = [p for p in history if p["ts"] >= cutoff]
    if not values:
        return None
    return min(values, key=lambda point: point["price"])


def row_containing_count(rows, total):
    for row in rows:
        if row["parsed"][0] <= total <= row["parsed"][1]:
            return row
    return None


def boundary_state(row, total):
    low, high = row["parsed"]
    signed_distance = total - low
    if not (-BOUNDARY_ZONE_TWEETS <= signed_distance <= BOUNDARY_ZONE_TWEETS):
        return None
    if signed_distance < 0:
        return {
            "state": "approaching",
            "signed_distance": signed_distance,
            "tweets_away": abs(signed_distance),
            "text": f"只差 {abs(signed_distance)} 条进入下沿 {low}",
        }
    return {
        "state": "inside",
        "signed_distance": signed_distance,
        "tweets_away": 0,
        "text": (
            f"累计推文已进入该区间 {signed_distance} 条，"
            f"距下沿 {low} 仅 {signed_distance} 条缓冲"
        ),
    }


def should_alert_boundary(market, row, total, mu, boundary):
    if not boundary:
        return False
    if not (
        BOUNDARY_MIN_HOURS
        <= market["hours_remaining"]
        <= BOUNDARY_MAX_HOURS
    ):
        return False
    midpoint = sum(row["parsed"]) / 2
    model_or_value_support = (
        abs(midpoint - mu) <= 60
        or row["model_probability"] >= 1.5
        or row["vr"] >= 0.8
    )
    return bool(
        row["price"] <= BOUNDARY_MAX_PRICE
        and (boundary["state"] == "inside" or model_or_value_support)
    )


def reachability_state(row, rows, total, meta, hours_remaining, mu):
    """Estimate whether remaining time can still move count into a higher range."""
    if not (
        REACHABILITY_MIN_HOURS
        <= hours_remaining
        <= REACHABILITY_MAX_HOURS
    ):
        return None
    current_row = row_containing_count(rows, total)
    if not current_row:
        return None
    ordered = sorted(rows, key=lambda item: item["parsed"][0])
    current_index = next(
        (index for index, item in enumerate(ordered) if item["range"] == current_row["range"]),
        None,
    )
    target_index = next(
        (index for index, item in enumerate(ordered) if item["range"] == row["range"]),
        None,
    )
    if (
        current_index is None
        or target_index is None
        or target_index != current_index + 1
    ):
        return None

    target_low = row["parsed"][0]
    gap = target_low - total
    if gap <= BOUNDARY_ZONE_TWEETS:
        return None

    recent_hourly = max(float(meta.get("recent_daily") or 0) / 24, 0.1)
    overall_hourly = max(float(meta.get("overall_daily") or 0) / 24, 0.1)
    required_hourly = gap / max(hours_remaining, 0.05)
    recent_extra = recent_hourly * hours_remaining
    recent_projection = total + recent_extra
    scenario_projection = float(meta.get("scenario_mu") or mu)
    target_threshold = target_low - REACHABILITY_BUFFER_TWEETS
    recent_reaches = recent_projection >= target_threshold
    scenario_reaches = scenario_projection >= target_threshold
    return {
        "current_range": current_row["range"],
        "target_range": row["range"],
        "adjacent": True,
        "required_tweets": gap,
        "required_hourly": round(required_hourly, 2),
        "recent_hourly": round(recent_hourly, 2),
        "overall_hourly": round(overall_hourly, 2),
        "recent_extra": round(recent_extra, 1),
        "recent_projection": round(recent_projection, 1),
        "scenario_projection": round(scenario_projection, 1),
        "pace_ratio": round(required_hourly / recent_hourly, 2),
        "recent_reaches": recent_reaches,
        "scenario_reaches": scenario_reaches,
        "reachable": recent_reaches or scenario_reaches,
    }


def should_alert_reachability(row, reachability):
    return bool(
        reachability
        and reachability["reachable"]
        and row["price"] <= RADAR_MAX_PRICE
        and row["vr"] >= RADAR_MIN_VR
    )


def opportunity_score(
    row,
    total,
    meta,
    hours_remaining,
    boundary=None,
    reachability=None,
):
    midpoint = sum(row["parsed"]) / 2
    distance_penalty = 1.0
    if abs(midpoint - float(meta.get("mu") or midpoint)) > 60:
        distance_penalty = 0.55
    if abs(midpoint - float(meta.get("mu") or midpoint)) > 80:
        distance_penalty = 0.25
    in_range = row["parsed"][0] <= total <= row["parsed"][1]
    live_multiplier = 1.35 if in_range else 1.0
    if hours_remaining <= 3 and total >= row["parsed"][0] - 5:
        live_multiplier *= 1.15
    probability_term = math.sqrt(max(row["model_probability"], 0.1))
    odds_term = math.log1p(min(max(row["vr"], 0.0), 30.0))
    score = probability_term * odds_term * distance_penalty * live_multiplier
    if boundary:
        score *= 1.8 if boundary["state"] == "approaching" else 2.1
    if reachability and reachability["reachable"]:
        score *= 1.45 if reachability["adjacent"] else 1.2
    return score


def build_opportunity_candidates(rows, stats, meta, hours_remaining, mu):
    total = int(stats.get("total") or 0)
    candidates = []
    for row in rows:
        if not (0.3 <= row["price"] <= RADAR_MAX_PRICE):
            continue
        boundary = boundary_state(row, total)
        boundary_support = bool(
            boundary and row["price"] <= BOUNDARY_MAX_PRICE
        )
        reachability = reachability_state(
            row, rows, total, meta, hours_remaining, mu
        )
        reachability_support = bool(
            reachability
            and reachability["reachable"]
            and row["vr"] >= RADAR_MIN_VR
        )
        minimum_model_pct = 1.5 if hours_remaining <= 6 else RADAR_MIN_MODEL_PCT
        if (
            not boundary_support
            and not reachability_support
            and (
                row["vr"] < RADAR_MIN_VR
                or row["model_probability"] < minimum_model_pct
            )
        ):
            continue
        midpoint = sum(row["parsed"]) / 2
        in_range = row["parsed"][0] <= total <= row["parsed"][1]
        if (
            abs(midpoint - mu) > 60
            and not in_range
            and not boundary_support
            and not reachability_support
        ):
            continue
        progress_text, required_hourly, live_support = row_progress(
            row, total, hours_remaining
        )
        recent_hourly = max(float(meta.get("recent_daily") or 0) / 24, 0.5)
        candidates.append(
            {
                **row,
                "score": round(
                    opportunity_score(
                        row,
                        total,
                        {**meta, "mu": mu},
                        hours_remaining,
                        boundary,
                        reachability,
                    ),
                    4,
                ),
                "progress": progress_text,
                "required_hourly": required_hourly,
                "pace_ratio": round(required_hourly / recent_hourly, 2),
                "live_support": live_support,
                "boundary": boundary,
                "reachability": reachability,
            }
        )
    candidates.sort(
        key=lambda row: (
            -row["score"],
            -row["vr"],
            -row["model_probability"],
            row["price"],
        )
    )
    return candidates


def center_row(rows, mu):
    if not rows:
        return None
    for row in rows:
        if row["parsed"][0] <= mu <= row["parsed"][1]:
            return row
    return min(rows, key=lambda row: abs(sum(row["parsed"]) / 2 - mu))


def coverage_rows(rows, center):
    if not center:
        return []
    ordered = sorted(rows, key=lambda row: row["parsed"][0])
    index = next(
        (i for i, row in enumerate(ordered) if row["range"] == center["range"]),
        None,
    )
    if index is None:
        return [center]
    return ordered[max(0, index - 1):index + 2]


def format_coverage(rows, center):
    lines = []
    for row in coverage_rows(rows, center):
        marker = " ◀ 中心" if center and row["range"] == center["range"] else ""
        last = f" / 最后 {row['last_price']:.1f}¢" if row.get("last_price") else ""
        spread_value = f" / 价差 {row['spread']:.1f}¢" if row.get("spread") is not None else ""
        lines.append(
            f"`{row['range']}`  买价 {row['price']:.1f}¢{last}{spread_value}  "
            f"模型 {row['model_probability']:.1f}%  VR {row['vr']:.2f}{marker}"
        )
    return "\n".join(lines) if lines else "当前区间数据不足"


def format_odds_advice(rows, center):
    if not center:
        return "暂无足够盘口数据"
    ordered = coverage_rows(rows, center)
    center_vr = center["vr"]
    center_price = center["price"]
    best = max(ordered, key=lambda row: row["vr"]) if ordered else center
    lines = []
    if center_vr >= 1.2 and center_price <= 35:
        lines.append("• 中心区间价格与模型相对匹配，可作为首要观察仓。")
    elif center_vr < 1.0:
        lines.append("• 中心区间相对偏贵，不建议只因是中心就追价。")
    else:
        lines.append("• 中心区间只能算中性，等待价格回落或相邻区间更优机会。")
    if best["range"] != center["range"] and best["vr"] > center_vr + 0.15:
        lines.append(
            f"• 相邻区间 `{best['range']}` 的 VR {best['vr']:.2f}x 更高，可优先比较。"
        )
    lower = ordered[0] if ordered and ordered[0]["range"] != center["range"] else None
    if lower and lower["price"] <= 20:
        lines.append(
            f"• 下方保护候选 `{lower['range']}`：{lower['price']:.1f}¢，VR {lower['vr']:.2f}x。"
        )
    lines.append("• 先看买价、价差和盘口深度，再决定仓位；不构成自动下单指令。")
    return "\n".join(lines)


def send_entry_window(market, rows, center, mu, stats, meta):
    daily = float(meta.get("blended_daily") or 0)
    deviation = float(meta.get("deviation_pct") or 0)
    message = (
        f"🟡 *进入 T-3 建仓观察窗口 · 约 {market['hours_remaining']:.0f} 小时到期*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"期次：{market['title']}\n"
        f"当前推文：{stats.get('total', 0)} 条  预测落点：~{mu:.0f} 条\n"
        f"近24h加速情景：~{float(meta.get('scenario_mu') or mu):.0f} 条\n"
        f"近期节奏：{daily:.0f} 条/天（偏差 {deviation:+.0f}%）\n\n"
        f"🎯 *当前覆盖结构*\n{format_coverage(rows, center)}\n\n"
        f"💰 *赔率判断*\n{format_odds_advice(rows, center)}\n\n"
        "📚 *历史回测参考（近13期）*\n"
        "• T-3：±1档覆盖 54%\n"
        "• T-2：±1档覆盖 69%\n"
        "• T-1：±1档覆盖 85%\n\n"
        "💡 *提醒含义*\n"
        "• 现在适合开始关注并评估轻仓，不建议直接满仓。\n"
        "• 优先看中心区间与下方一档；若中心价格 >35¢ 且 VR<1，"
        "不要追中心，改比相邻区间。\n"
        "• 到 T-2/T-1 再根据落点和价格决定是否加仓。\n"
        "• 仅为提醒，不会自动买入。\n"
        "数据：Gamma 当前价格 + 同周期 xtracker 推文统计\n"
        f"[打开市场]({market['event_url']})"
    )
    return send_tg(message)


def send_center_drift(market, rows, center, old_center, old_mu, mu, stats, meta):
    direction = "上移" if mu >= old_mu else "下移"
    delta = mu - old_mu
    center_text = (
        f"{old_center or '—'} → {center['range']}"
        if center and old_center != center["range"]
        else center["range"] if center else "—"
    )
    message = (
        "⚠️ *落点发生变化 · 建议重新检查对应区间*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"期次：{market['title']}\n"
        f"{format_market_context(market, center, mu, stats, meta, rows)}\n"
        f"中心区间变化：{center_text}\n"
        f"预测值变化：{old_mu:.1f} → {mu:.1f} 条（{direction} {delta:+.1f}）\n"
        f"近期节奏偏差：{float(meta.get('deviation_pct') or 0):+.0f}%\n\n"
        f"📋 *更新后的关注结构*\n{format_coverage(rows, center)}\n\n"
        f"💰 *赔率判断*\n{format_odds_advice(rows, center)}\n\n"
        "历史参考：T-1 ±1档覆盖约85%，但中心单档仅约38%，"
        "因此优先检查中心上下相邻区间，不要把注意力只放在单一区间。\n\n"
        "⚠️ 这是区间变化提醒，不是自动买入指令。\n"
        "数据：Gamma 当前价格 + 同周期 xtracker 推文统计\n"
        f"[打开市场]({market['event_url']})"
    )
    return send_tg(message)


def send_snapshot(market, rows, center, mu, stats, meta):
    message = (
        "📊 *Musk 当前赔率快照*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"期次：{market['title']}\n"
        f"累计推文：{stats.get('total', 0)} 条  时间加权落点：~{mu:.0f} 条\n"
        f"近24h加速情景：~{float(meta.get('scenario_mu') or mu):.0f} 条\n"
        f"剩余：{market['hours_remaining']:.1f} 小时  中心：`{center['range']}`\n\n"
        f"🎯 *中心与相邻区间*\n{format_coverage(rows, center)}\n\n"
        f"💰 *赔率判断*\n{format_odds_advice(rows, center)}\n\n"
        "说明：买价取 Gamma bestAsk；最后价和价差会与 Polymarket 页面略有差异。\n"
        f"[打开市场]({market['event_url']})"
    )
    return send_tg(message)


def send_rebound(market, row, mu, recent_low, rows, center, stats, meta, pattern=None):
    rise = row["price"] - recent_low["price"]
    low_time = datetime.fromtimestamp(recent_low["ts"], timezone.utc).astimezone(
        timezone.utc
    )
    progress, _, _ = row_progress(
        row, int(stats.get("total") or 0), market["hours_remaining"]
    )
    message = (
        "🔔 *低价区间反弹确认 · 模型与盘口重新吻合*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"期次：{market['title']}\n"
        f"{format_market_context(market, center, mu, stats, meta, rows)}\n\n"
        f"区间：`{row['range']}`\n"
        f"当前：{row['price']:.1f}¢  近30分钟低点：{recent_low['price']:.1f}¢\n"
        f"反弹：+{rise:.1f}¢  低点时间：{low_time:%H:%M} UTC\n"
        f"模型概率：{row['model_probability']:.1f}%  VR：{row['vr']:.2f}x\n"
        f"推文进度：{progress}\n\n"
        f"{format_morphology(pattern)}\n\n"
        f"💰 *赔率判断*\n{format_odds_advice(rows, center)}\n\n"
        "⚠️ 这是关注提醒，不是自动买入。请检查盘口深度、最新推文节奏和仓位上限。\n"
        "数据：Gamma 价格 + 同周期 xtracker 计数\n"
        f"[打开市场]({market['event_url']})"
    )
    return send_tg(message)


def send_opportunity_radar(
    market,
    candidates,
    center,
    mu,
    stats,
    meta,
    rows,
    pattern=None,
):
    cards = []
    total = int(stats.get("total") or 0)
    for index, row in enumerate(candidates[:3], start=1):
        progress, required_hourly, live_support = row_progress(
            row, total, market["hours_remaining"]
        )
        live_mark = " · 累计推文已在区间内" if live_support else ""
        boundary_mark = (
            f"\n   边界信号：{row['boundary']['text']}"
            if row.get("boundary")
            else ""
        )
        reachability_mark = (
            "\n   可达性："
            + " / ".join(
                part
                for part in (
                    f"近24h推演 ~{row['reachability']['recent_projection']:.0f}"
                    if row["reachability"]["recent_reaches"]
                    else "",
                    f"加速情景 ~{row['reachability']['scenario_projection']:.0f}"
                    if row["reachability"]["scenario_reaches"]
                    else "",
                )
                if part
            )
            + f"，需 {row['reachability']['required_hourly']:.2f} 条/小时"
            if row.get("reachability") and row["reachability"]["reachable"]
            else ""
        )
        cards.append(
            f"{index}. `{row['range']}` 买价 {row['price']:.1f}¢ · "
            f"模型 {row['model_probability']:.1f}% · VR {row['vr']:.2f}x\n"
            f"   {progress}{live_mark}{boundary_mark}{reachability_mark}"
            + (
                ""
                if live_support
                else (
                    f"\n   达到下沿需 {required_hourly:.1f} 条/小时"
                    f"（近24h节奏比 {row['pace_ratio']:.2f}x）"
                )
            )
        )
    top = candidates[0]
    message = (
        "📡 *高赔率机会雷达 · 模型与盘口错位*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"期次：{market['title']}\n"
        f"{format_market_context(market, center, mu, stats, meta, rows)}\n\n"
        f"🏆 *当前优先观察*\n{chr(10).join(cards)}\n\n"
        "📐 *形态比较参考*\n"
        f"{format_morphology(pattern)}\n"
        f"对照关系：候选 `{top['range']}` vs 当前模型落点 `{center['range'] if center else '—'}`\n\n"
        "🎯 *这类提醒看什么*\n"
        "• 低价不等于机会：必须同时看模型概率、VR、所需推文速度和盘口深度。\n"
        "• “累计推文已在区间内”时，实时计数比模型更直接，但仍要防相邻区间反超。\n"
        "• 仅在新首选出现、价格明显下跌或进入关键时窗时再强提醒，避免重复刷屏。\n\n"
        "⚠️ 形态是历史启发式参考，不是确定预测；不会自动买入。\n"
        "数据：Gamma bestAsk + CLOB 小时曲线 + 同周期 xtracker 计数\n"
        f"[打开市场]({market['event_url']})"
    )
    return send_tg(message)


def send_boundary_alert(
    market,
    row,
    boundary,
    rows,
    center,
    mu,
    stats,
    meta,
    pattern=None,
):
    total = int(stats.get("total") or 0)
    actual_row = row_containing_count(rows, total)
    recent_hourly = max(float(meta.get("recent_daily") or 0) / 24, 0.1)
    eta_text = (
        f"按近24h节奏 {recent_hourly:.1f} 条/小时估算，"
        f"约 {boundary['tweets_away'] / recent_hourly * 60:.0f} 分钟跨过下沿"
        if boundary["state"] == "approaching"
        else "累计推文已经跨过下沿；只要剩余推文不回退，该区间将保持已被实际计数命中"
    )
    model_text = (
        f"模型主落点为 `{center['range']}`"
        if center
        else "模型主落点暂不可用"
    )
    gap_text = (
        f"只差 {boundary['tweets_away']} 条"
        if boundary["state"] == "approaching"
        else f"已进入 {boundary['signed_distance']} 条"
    )
    message = (
        "🚨 *落点边界强提醒 · 发推数已到区间分界*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"期次：{market['title']}\n"
        f"{format_market_context(market, center, mu, stats, meta, rows)}\n\n"
        f"当前计数所在区间：`{actual_row['range'] if actual_row else '—'}`\n"
        f"临界候选区间：`{row['range']}`\n"
        f"边界位置：{gap_text} · {boundary['text']}\n"
        f"盘口买价：{row['price']:.1f}¢（约 {100 / max(row['price'], 0.1):.1f}x）\n"
        f"模型概率：{row['model_probability']:.1f}% · VR {row['vr']:.2f}x\n"
        f"剩余时间：{market['hours_remaining']:.2f} 小时\n"
        f"跨线判断：{eta_text}\n"
        f"模型关系：{model_text}\n\n"
        f"📐 *形态比较参考*\n{format_morphology(pattern)}\n\n"
        "🎯 *为什么这是提前提醒*\n"
        "• 触发依据是模型落点和实时发推数已经靠近两档边界，不是等价格拉升后再确认。\n"
        "• 实际计数已到下沿时，它比滞后的模型概率更值得关注；若价格仍低，赔率不对称会更明显。\n"
        "• 仍需防最终推文不足或上档区间反超，尤其要核对剩余时间与近期时速。\n\n"
        f"💰 *相邻赔率*\n{format_odds_advice(rows, center)}\n\n"
        "⚠️ 这是边界观察提醒，不是自动买入指令；不会读取钱包或下单。\n"
        "数据：Gamma bestAsk + 同周期 xtracker 实时计数 + 形态小时曲线\n"
        f"[打开市场]({market['event_url']})"
    )
    return send_tg(message)


def send_reachability_alert(
    market,
    row,
    reachability,
    rows,
    center,
    mu,
    stats,
    meta,
    pattern=None,
):
    total = int(stats.get("total") or 0)
    current_row = row_containing_count(rows, total)
    projection_flags = []
    if reachability["recent_reaches"]:
        projection_flags.append(
            f"近24h节奏推演到 ~{reachability['recent_projection']:.0f} 条"
        )
    if reachability["scenario_reaches"]:
        projection_flags.append(
            f"加速情景落点 ~{reachability['scenario_projection']:.0f} 条"
        )
    adjacent_text = "上方相邻区间" if reachability["adjacent"] else "上方第二档"
    message = (
        "🎯 *剩余时间可达提醒 · 低价目标仍有跨档空间*\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"期次：{market['title']}\n"
        f"{format_market_context(market, center, mu, stats, meta, rows)}\n\n"
        f"当前位置：`{current_row['range'] if current_row else '—'}`（实际计数 {total} 条）\n"
        f"目标区间：`{row['range']}`（{adjacent_text}）\n"
        f"距目标下沿：还差 {reachability['required_tweets']} 条\n"
        f"剩余 {market['hours_remaining']:.1f} 小时："
        f"需均速 {reachability['required_hourly']:.2f} 条/小时；"
        f"近24h为 {reachability['recent_hourly']:.2f} 条/小时，"
        f"节奏比 {reachability['pace_ratio']:.2f}x\n"
        f"剩余时间推演：{'；'.join(projection_flags)}，因此仍可触及目标下沿\n\n"
        f"💰 *目标区间赔率*\n"
        f"买价 {row['price']:.1f}¢（约 {100 / max(row['price'], 0.1):.1f}x）\n"
        f"模型概率 {row['model_probability']:.1f}% · VR {row['vr']:.2f}x\n\n"
        f"📐 *形态比较参考*\n{format_morphology(pattern)}\n\n"
        "🎯 *为什么值得提前关注*\n"
        "• 当前模型和实际计数即使都在当前位置，也不代表目标区间“不可能到达”。\n"
        "• 只要剩余时间、近期时速和加速情景仍能跨过目标下沿，而市场价格明显低估它，就值得比较。\n"
        "• 这类提醒发生在价格反转之前，重点是提前识别可达性，不是等拉升后追消息。\n\n"
        f"💰 *相邻赔率*\n{format_odds_advice(rows, center)}\n\n"
        "⚠️ 需要实际发推速度达到或超过推演；这不是确定命中，也不是自动买入指令。\n"
        "数据：Gamma bestAsk + 同周期 xtracker 分钟/小时节奏 + CLOB 形态曲线\n"
        f"[打开市场]({market['event_url']})"
    )
    return send_tg(message)


def run_once(dry_run=False, verbose=False):
    event = discover_active_event()
    if not event:
        raise RuntimeError("no active Elon tweet market found")
    market = normalize_market(event)
    tracking = fetch_matching_tracking(market)
    mu, meta, stats = compute_market_mu(tracking)
    rows = analyze_ranges(market, mu)
    state = load_state()
    if state.get("period") != market["slug"]:
        state = {
            "period": market["slug"],
            "ranges": {},
            "last_error": None,
            "mu_history": [],
            "last_mu": None,
            "last_center_range": None,
            "radar_sent_at": None,
            "last_radar_top": None,
            "last_radar_price": None,
        }
    state.setdefault("mu_history", [])
    state.setdefault("ranges", {})

    center = center_row(rows, mu)
    now_ts = int(utc_now().timestamp())
    try:
        if center:
            update_market(
                market["slug"],
                market["title"],
                market["start_date"],
                market["end_date"],
                center["range"],
                mu,
                market["hours_remaining"],
            )
    except Exception as exc:
        # History publishing must never block the price/center alerts.
        print(f"[landing-history-error] {exc}", flush=True)
    state["mu_history"] = [
        point
        for point in state["mu_history"]
        if int(point.get("ts", 0)) >= now_ts - 24 * 3600
    ][-1440:]
    state["mu_history"].append({"ts": now_ts, "mu": mu})

    alerts = []
    now_text = iso(utc_now())

    if (
        ENTRY_WINDOW_MIN_HOURS <= market["hours_remaining"] <= ENTRY_WINDOW_HOURS
        and cooldown_ok(state, "entry", 30 * 86400)
    ):
        delivered = True
        if not dry_run:
            delivered = send_entry_window(market, rows, center, mu, stats, meta)
        record(
            {
                "ts": now_text,
                "kind": "entry_window",
                "market": market["slug"],
                "center_range": center["range"] if center else None,
                "mu": mu,
                "hours_remaining": round(market["hours_remaining"], 2),
                "delivered": bool(delivered),
                "dry_run": dry_run,
            }
        )
        state["entry_sent_at"] = now_text
        alerts.append(("entry_window", center, None))

    last_mu = state.get("last_mu")
    last_center = state.get("last_center_range")
    if (
        last_mu is not None
        and center is not None
        and (abs(mu - float(last_mu)) >= 20 or center["range"] != last_center)
        and cooldown_ok(state, "center_drift", 2 * 3600)
    ):
        delivered = True
        if not dry_run:
            delivered = send_center_drift(
                market,
                rows,
                center,
                last_center,
                float(last_mu),
                mu,
                stats,
                meta,
            )
        record(
            {
                "ts": now_text,
                "kind": "center_drift",
                "market": market["slug"],
                "old_center": last_center,
                "center_range": center["range"],
                "old_mu": float(last_mu),
                "mu": mu,
                "total": int(stats.get("total") or 0),
                "hours_remaining": round(market["hours_remaining"], 2),
                "delivered": bool(delivered),
                "dry_run": dry_run,
            }
        )
        state["center_drift_sent_at"] = now_text
        alerts.append(("center_drift", center, None))

    state["last_mu"] = mu
    state["last_center_range"] = center["range"] if center else None

    for row in rows:
        range_state = state["ranges"].setdefault(
            row["range"],
            {
                "history": [],
                "watch_sent_at": None,
                "rebound_sent_at": None,
                "boundary_sent_at": None,
                "boundary_last_state": None,
                "boundary_last_price": None,
                "reachability_sent_at": None,
                "reachability_last_price": None,
            },
        )
        history = range_state.setdefault("history", [])
        incoming = (
            clob_history(row["token_id"], 180)
            if row["price"] <= 25 and len(history) < 2
            else []
        )
        if incoming:
            by_ts = {int(point["ts"]): point["price"] for point in history}
            by_ts.update({int(point["ts"]): point["price"] for point in incoming})
            history = [
                {"ts": ts, "price": price}
                for ts, price in sorted(by_ts.items())
                if ts >= utc_now().timestamp() - 6 * 3600
            ]
        history.append({"ts": int(utc_now().timestamp()), "price": row["price"]})
        range_state["history"] = history[-420:]

        midpoint = sum(row["parsed"]) / 2
        within_mu_path = abs(midpoint - mu) <= 60
        eligible_time = MIN_HOURS_REMAINING <= market["hours_remaining"] <= MAX_HOURS_REMAINING

        recent_low = history_min(history, 30)
        if (
            eligible_time
            and recent_low is not None
            and recent_low["price"] <= LOW_PRICE
            and row["price"] - recent_low["price"] >= REBOUND_CENTS
            and row["model_probability"] >= 4.0
            and row["vr"] >= 1.0
            and within_mu_path
            and cooldown_ok(range_state, "rebound", 3 * 3600)
        ):
            alerts.append(("rebound", row, recent_low))
            range_state["rebound_sent_at"] = now_text

        total = int(stats.get("total") or 0)
        boundary = boundary_state(row, total)
        previous_boundary_state = range_state.get("boundary_last_state")
        previous_boundary_price = range_state.get("boundary_last_price")
        boundary_price_dropped = bool(
            previous_boundary_price
            and row["price"] <= float(previous_boundary_price) * 0.75
        )
        boundary_cooldown_ready = (
            cooldown_ok(range_state, "boundary", BOUNDARY_COOLDOWN_SECONDS)
            or (
                previous_boundary_state
                and boundary
                and previous_boundary_state != boundary["state"]
                and cooldown_ok(
                    range_state,
                    "boundary",
                    BOUNDARY_STATE_CHANGE_COOLDOWN_SECONDS,
                )
            )
            or (
                boundary_price_dropped
                and cooldown_ok(
                    range_state,
                    "boundary",
                    BOUNDARY_PRICE_DROP_COOLDOWN_SECONDS,
                )
            )
        )
        if (
            should_alert_boundary(market, row, total, mu, boundary)
            and boundary_cooldown_ready
        ):
            alerts.append(("boundary", row, boundary))
            range_state["boundary_sent_at"] = now_text
            range_state["boundary_last_state"] = boundary["state"]
            range_state["boundary_last_price"] = row["price"]

        reachability = reachability_state(
            row, rows, total, meta, market["hours_remaining"], mu
        )
        previous_reach_price = range_state.get("reachability_last_price")
        reach_price_dropped = bool(
            previous_reach_price
            and row["price"] <= float(previous_reach_price) * 0.75
        )
        reachability_cooldown_ready = (
            cooldown_ok(
                range_state,
                "reachability",
                REACHABILITY_COOLDOWN_SECONDS,
            )
            or (
                reach_price_dropped
                and cooldown_ok(
                    range_state,
                    "reachability",
                    REACHABILITY_PRICE_DROP_COOLDOWN_SECONDS,
                )
            )
        )
        if (
            should_alert_reachability(row, reachability)
            and reachability_cooldown_ready
        ):
            alerts.append(("reachability", row, reachability))
            range_state["reachability_sent_at"] = now_text
            range_state["reachability_last_price"] = row["price"]

    radar_candidates = build_opportunity_candidates(
        rows,
        stats,
        meta,
        market["hours_remaining"],
        mu,
    )
    radar_eligible = (
        RADAR_MIN_HOURS <= market["hours_remaining"] <= RADAR_MAX_HOURS
        and bool(radar_candidates)
    )
    radar_top = radar_candidates[0]["range"] if radar_candidates else None
    radar_top_price = radar_candidates[0]["price"] if radar_candidates else None
    previous_radar_price = state.get("last_radar_price")
    radar_price_dropped = bool(
        previous_radar_price
        and radar_top_price is not None
        and radar_top_price <= float(previous_radar_price) * 0.75
    )
    radar_due = bool(
        radar_eligible
        and (
            not state.get("radar_sent_at")
            or cooldown_ok(state, "radar", RADAR_COOLDOWN_SECONDS)
            or (
                (
                    state.get("last_radar_top") != radar_top
                    or radar_price_dropped
                )
                and cooldown_ok(
                    state, "radar", RADAR_NEW_TOP_COOLDOWN_SECONDS
                )
            )
        )
    )
    morphology_cache = {}
    alert_kinds = {kind for kind, _, _ in alerts}

    for kind, row, context in alerts:
        if kind in {"entry_window", "center_drift"}:
            if verbose:
                print(
                    json.dumps(
                        {
                            "kind": kind,
                            "market": market["slug"],
                            "center": row["range"] if row else None,
                            "mu": mu,
                            "hours_remaining": round(market["hours_remaining"], 2),
                            "dry_run": dry_run,
                        },
                        ensure_ascii=False,
                    )
                )
            continue
        pattern = (
            morphology_for_pair(row, center, morphology_cache) if center else None
        )
        delivered = True
        if not dry_run:
            if kind == "boundary":
                delivered = send_boundary_alert(
                    market,
                    row,
                    context,
                    rows,
                    center,
                    mu,
                    stats,
                    meta,
                    pattern,
                )
            elif kind == "reachability":
                delivered = send_reachability_alert(
                    market,
                    row,
                    context,
                    rows,
                    center,
                    mu,
                    stats,
                    meta,
                    pattern,
                )
            else:
                delivered = send_rebound(
                    market,
                    row,
                    mu,
                    context,
                    rows,
                    center,
                    stats,
                    meta,
                    pattern,
                )
        signal = {
            "ts": now_text,
            "kind": kind,
            "market": market["slug"],
            "range": row["range"],
            "price": row["price"],
            "vr": round(row["vr"], 3),
            "model_pct": round(row["model_probability"], 2),
            "total": int(stats.get("total") or 0),
            "center_range": center["range"] if center else None,
            "mu": mu,
            "hours_remaining": round(market["hours_remaining"], 2),
            "low_30m": context["price"] if kind == "rebound" else None,
            "boundary_state": context.get("state") if kind == "boundary" else None,
            "boundary_signed_distance": (
                context.get("signed_distance") if kind == "boundary" else None
            ),
            "reachability": context if kind == "reachability" else None,
            "morphology": pattern["code"] if pattern else None,
            "morphology_confidence": pattern["confidence"] if pattern else None,
            "delivered": bool(delivered),
            "dry_run": dry_run,
        }
        record(signal)
        if verbose:
            print(json.dumps(signal, ensure_ascii=False))

    if (
        radar_due
        and not ({"boundary", "reachability"} & alert_kinds)
        and radar_candidates
    ):
        top = radar_candidates[0]
        pattern = (
            morphology_for_pair(top, center, morphology_cache) if center else None
        )
        delivered = True
        if not dry_run:
            delivered = send_opportunity_radar(
                market,
                radar_candidates,
                center,
                mu,
                stats,
                meta,
                rows,
                pattern,
            )
        signal = {
            "ts": now_text,
            "kind": "opportunity_radar",
            "market": market["slug"],
            "top_range": top["range"],
            "candidates": [
                {
                    "range": candidate["range"],
                    "price": candidate["price"],
                    "model_pct": round(candidate["model_probability"], 2),
                    "vr": round(candidate["vr"], 3),
                    "score": candidate["score"],
                    "required_hourly": round(candidate["required_hourly"], 2),
                    "pace_ratio": candidate["pace_ratio"],
                    "live_support": candidate["live_support"],
                    "boundary": candidate.get("boundary"),
                    "reachability": candidate.get("reachability"),
                }
                for candidate in radar_candidates[:3]
            ],
            "total": int(stats.get("total") or 0),
            "center_range": center["range"] if center else None,
            "mu": mu,
            "hours_remaining": round(market["hours_remaining"], 2),
            "morphology": pattern["code"] if pattern else None,
            "morphology_confidence": pattern["confidence"] if pattern else None,
            "delivered": bool(delivered),
            "dry_run": dry_run,
        }
        record(signal)
        state["radar_sent_at"] = now_text
        state["last_radar_top"] = top["range"]
        state["last_radar_price"] = top["price"]
        alerts.append(("opportunity_radar", top, None))
        if verbose:
            print(json.dumps(signal, ensure_ascii=False))
    elif (
        radar_due
        and {"boundary", "reachability"} & alert_kinds
        and radar_top
    ):
        # A stronger boundary/reachability alert already carries the same data.
        state["radar_sent_at"] = now_text
        state["last_radar_top"] = radar_top
        state["last_radar_price"] = radar_top_price

    if verbose:
        print(
            f"[watch] {market['slug']} ranges={len(rows)} center={center['range'] if center else '—'} "
            f"mu={mu:.1f} hours={market['hours_remaining']:.1f} alerts={len(alerts)}"
        )
    save_state(state)
    return len(alerts)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--snapshot", action="store_true")
    argv = parser.parse_args()

    if argv.snapshot:
        event = discover_active_event()
        if not event:
            raise RuntimeError("no active Elon tweet market found")
        market = normalize_market(event)
        tracking = fetch_matching_tracking(market)
        mu, meta, stats = compute_market_mu(tracking)
        rows = analyze_ranges(market, mu)
        center = center_row(rows, mu)
        if not center:
            raise RuntimeError("cannot determine center range")
        print("sent", send_snapshot(market, rows, center, mu, stats, meta))
        return

    if argv.once:
        try:
            run_once(dry_run=argv.dry_run, verbose=argv.verbose)
        except Exception as exc:
            print(f"[watch-error] {exc}", flush=True)
            raise
        return

    failure_count = 0
    while True:
        try:
            run_once(dry_run=False, verbose=True)
            failure_count = 0
        except Exception as exc:
            failure_count += 1
            print(f"[watch-error] {iso(utc_now())} {exc}", flush=True)
            if failure_count == 3:
                send_tg(
                    "⚠️ *Musk 低价提醒服务异常*\n"
                    f"已连续失败 {failure_count} 次。\n错误：`{str(exc)[:240]}`"
                )
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
