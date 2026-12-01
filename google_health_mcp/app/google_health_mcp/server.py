"""Google Health MCP server.

Read-only access to your own Google Health API data (Fitbit and Pixel Watch:
activity, heart, sleep, body measurements) for Claude and other MCP clients.

Usage:
    google-health-mcp auth     # one-off browser sign-in, stores a refresh token
    google-health-mcp          # run the server over stdio (Claude Desktop / Code)
    google-health-mcp --http   # run over Streamable HTTP on 127.0.0.1:8000
"""

from __future__ import annotations

import datetime as dt
import os
import re
import sys
from pathlib import Path
from typing import Any, Literal

import httpx
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from mcp.server.mcpserver import MCPServer

API = "https://health.googleapis.com/v4/users/me"

# Read-only scopes only. Add *.writeonly scopes here if you ever want write tools.
SCOPES = [
    "https://www.googleapis.com/auth/googlehealth.activity_and_fitness.readonly",
    "https://www.googleapis.com/auth/googlehealth.health_metrics_and_measurements.readonly",
    "https://www.googleapis.com/auth/googlehealth.sleep.readonly",
]

CONFIG_DIR = Path(os.environ.get("GOOGLE_HEALTH_MCP_DIR", Path.home() / ".google-health-mcp"))
CLIENT_SECRET = CONFIG_DIR / "client_secret.json"
TOKEN_FILE = CONFIG_DIR / "token.json"
REAUTH_HINT = os.environ.get(
    "GOOGLE_HEALTH_MCP_REAUTH_HINT", "Run `google-health-mcp auth`"
)

# data type id -> how list() filters it
#   interval: {type}.interval.civil_start_time
#   sample:   {type}.sample_time.civil_time
#   daily:    {type}.date
#   session:  {type}.interval.civil_start_time
#   sleep:    sleep.interval.civil_end_time (sleep is filtered by when it ended)
DATA_TYPES: dict[str, tuple[str, str]] = {
    # Activity & fitness
    "steps": ("interval", "Step counts"),
    "distance": ("interval", "Distance travelled"),
    "floors": ("interval", "Floors climbed"),
    "altitude": ("interval", "Altitude gained"),
    "total-calories": ("interval", "Total calories burned"),
    "active-minutes": ("interval", "Active minutes"),
    "active-zone-minutes": ("interval", "Active Zone Minutes"),
    "activity-level": ("interval", "Activity level (sedentary/light/moderate/vigorous)"),
    "sedentary-period": ("interval", "Sedentary periods"),
    "run-vo2-max": ("sample", "Running VO2 max estimate"),
    "exercise": ("session", "Logged/auto-detected exercise sessions"),
    # Heart & health metrics
    "heart-rate": ("sample", "Heart rate samples (intraday, high volume)"),
    "heart-rate-variability": ("sample", "HRV samples"),
    "oxygen-saturation": ("sample", "SpO2 samples"),
    "daily-resting-heart-rate": ("daily", "Daily resting heart rate"),
    "daily-heart-rate-variability": ("daily", "Daily HRV"),
    "daily-oxygen-saturation": ("daily", "Daily SpO2"),
    "daily-respiratory-rate": ("daily", "Daily breathing rate"),
    "weight": ("sample", "Body weight"),
    "body-fat": ("sample", "Body fat percentage"),
    # Sleep
    "sleep": ("sleep", "Sleep sessions with stages"),
}

# Types accepted by dailyRollUp, and those limited to 14-day ranges.
ROLLUP_TYPES = {
    "steps", "floors", "heart-rate", "daily-resting-heart-rate",
    "daily-heart-rate-variability", "weight", "altitude", "distance", "body-fat",
    "total-calories", "active-zone-minutes", "sedentary-period", "run-vo2-max",
    "calories-in-heart-rate-zone", "activity-level", "time-in-heart-rate-zone",
    "active-minutes", "core-body-temperature", "active-energy-burned",
}
ROLLUP_14_DAY = {"calories-in-heart-rate-zone", "heart-rate", "active-minutes", "total-calories"}

SOURCES = {
    "all": "users/me/dataSourceFamilies/all-sources",
    "wearables": "users/me/dataSourceFamilies/google-wearables",
    "google": "users/me/dataSourceFamilies/google-sources",
}
Source = Literal["all", "wearables", "google"]

def _app_version() -> str:
    """Single source of truth: the `version:` line of the app's config.yaml.

    The Dockerfile copies config.yaml next to the code; running from a checkout,
    it is two directories up."""
    here = Path(__file__).resolve()
    for candidate in (here.parents[1] / "config.yaml", here.parents[2] / "config.yaml"):
        try:
            m = re.search(r'^version:\s*"?([^"\s]+)"?', candidate.read_text(), re.M)
            if m:
                return m.group(1)
        except OSError:
            continue
    return "dev"


APP_VERSION = _app_version()

mcp = MCPServer(
    "google-health",
    version=APP_VERSION,
    instructions=(
        "Read-only access to the user's Google Health data (Fitbit / Pixel Watch). "
        "Dates are the user's local calendar dates (YYYY-MM-DD); end dates are exclusive. "
        "Prefer daily_rollup or day_summary over list_data_points for anything longer "
        "than a day, as raw heart-rate data is very high volume."
    ),
)


# --------------------------------------------------------------------------- auth

def write_private(path: Path, text: str) -> None:
    """Write a file readable only by this process's user (mode 0600), atomically.

    Re-applies 0600 even if an existing or restored file had broader permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _load_credentials() -> Credentials:
    if not TOKEN_FILE.exists():
        raise RuntimeError(
            f"Not signed in to Google Health. {REAUTH_HINT}."
        )
    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
    if not creds.valid:
        try:
            creds.refresh(Request())
        except RefreshError as exc:
            raise RuntimeError(
                "Google refused the stored refresh token (OAuth apps in 'Testing' "
                f"status expire them after 7 days). {REAUTH_HINT}."
            ) from exc
        write_private(TOKEN_FILE, creds.to_json())
    return creds


def run_auth_flow() -> None:
    from google_auth_oauthlib.flow import InstalledAppFlow

    if not CLIENT_SECRET.exists():
        sys.exit(
            f"Put your OAuth 'Desktop app' client JSON at {CLIENT_SECRET} first "
            "(Google Cloud Console > APIs & Services > Credentials)."
        )
    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET), SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    write_private(TOKEN_FILE, creds.to_json())
    print(f"Signed in. Token saved to {TOKEN_FILE}")


# --------------------------------------------------------------------------- http

async def _call(method: str, path: str, *, params: dict | None = None, body: dict | None = None) -> dict:
    creds = _load_credentials()
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.request(
            method,
            f"{API}/{path}",
            params=params,
            json=body,
            headers={"Authorization": f"Bearer {creds.token}"},
        )
    if resp.status_code >= 400:
        raise RuntimeError(f"Google Health API {resp.status_code}: {resp.text[:800]}")
    return resp.json() if resp.content else {}


# --------------------------------------------------------------------------- helpers

def _date(value: str) -> dt.date:
    try:
        return dt.date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"Expected YYYY-MM-DD, got {value!r}") from exc


def _range(start_date: str, end_date: str | None) -> tuple[dt.date, dt.date]:
    start = _date(start_date)
    end = _date(end_date) if end_date else start + dt.timedelta(days=1)
    if end <= start:
        raise ValueError("end_date must be after start_date (end is exclusive).")
    return start, end


def _clamp(value: int, upper: int) -> int:
    """Bound a caller-supplied result size to 1..upper."""
    try:
        return max(1, min(int(value), upper))
    except (TypeError, ValueError):
        return min(50, upper)


def _camel(kebab: str) -> str:
    first, *rest = kebab.split("-")
    return first + "".join(p.capitalize() for p in rest)


def _civil(d: dt.date) -> dict:
    return {"date": {"year": d.year, "month": d.month, "day": d.day}}


def _civil_to_str(civil: dict | None) -> str | None:
    if not civil or "date" not in civil:
        return None
    d = civil["date"]
    return f"{d['year']:04d}-{d['month']:02d}-{d['day']:02d}"


def build_filter(data_type: str, start: dt.date, end: dt.date) -> str:
    kind = DATA_TYPES[data_type][0]
    # The API expects snake_case field names in filters (e.g. daily_resting_heart_rate.date),
    # despite camelCase examples in Google's reference docs. Verified live 30 Nov 2026.
    name = data_type.replace("-", "_")
    field = {
        "interval": f"{name}.interval.civil_start_time",
        "session": f"{name}.interval.civil_start_time",
        "sample": f"{name}.sample_time.civil_time",
        "daily": f"{name}.date",
        "sleep": "sleep.interval.civil_end_time",
    }[kind]
    return f'{field} >= "{start.isoformat()}" AND {field} < "{end.isoformat()}"'


def _check_type(data_type: str, allowed: set[str] | dict) -> None:
    if data_type not in allowed:
        raise ValueError(f"Unsupported data type {data_type!r}. Options: {', '.join(sorted(allowed))}")


async def _list(data_type: str, start: dt.date, end: dt.date, *, source: Source | None,
                max_points: int, filter_override: str | None = None) -> dict:
    params: dict[str, Any] = {"filter": filter_override or build_filter(data_type, start, end)}
    # Sleep cannot be filtered by data source family.
    if source and data_type != "sleep":
        params["dataSourceFamily"] = SOURCES[source]
    points: list[dict] = []
    truncated = False
    while True:
        page = await _call("GET", f"dataTypes/{data_type}/dataPoints", params=params)
        points.extend(page.get("dataPoints", []))
        token = page.get("nextPageToken")
        if len(points) >= max_points:
            truncated = bool(token) or len(points) > max_points
            points = points[:max_points]
            break
        if not token:
            break
        params["pageToken"] = token
    return {
        "data_type": data_type,
        "range": [start.isoformat(), end.isoformat()],
        "count": len(points),
        "truncated": truncated,
        "data_points": points,  # newest first, as returned by the API
    }



# --------------------------------------------------------------------------- one device per day
#
# Google keeps every device's records. With two devices (e.g. a watch and a band) it
# returns two sleep sessions and two resting-HR/HRV values per day, and its "main sleep"
# flag can sit on either device, or both. To stay consistent, everything here keeps ONE
# record per day by this rule:
#   1. the preferred device (GOOGLE_HEALTH_PREFERRED_DEVICE / app option preferred_device)
#      whenever it recorded that day;
#   2. otherwise the device that recorded the most days in the requested range;
#   3. otherwise whatever exists that day.
# Sleep then takes that device's longest session ending that day.

def preferred_device_setting() -> str | None:
    value = os.environ.get("GOOGLE_HEALTH_PREFERRED_DEVICE", "").strip()
    return value or None


def _device(point: dict) -> str | None:
    return ((point.get("dataSource") or {}).get("device") or {}).get("displayName")


def _payload(point: dict) -> dict:
    """The data-type-specific part of a data point (e.g. point['sleep'])."""
    return next((v for k, v in point.items() if k not in ("name", "dataSource") and isinstance(v, dict)), {})


def _offset_seconds(value: str | None) -> int:
    try:
        return int(float(str(value or "0s").rstrip("s")))
    except ValueError:
        return 0


def _point_day(point: dict) -> str | None:
    """The local calendar day a point belongs to: its date, or the day a sleep ended."""
    payload = _payload(point)
    if isinstance(payload.get("date"), dict):
        d = payload["date"]
        return f"{d['year']:04d}-{d['month']:02d}-{d['day']:02d}"
    interval = payload.get("interval") or {}
    end = interval.get("endTime")
    if end:
        t = dt.datetime.fromisoformat(end.replace("Z", "+00:00"))
        t += dt.timedelta(seconds=_offset_seconds(interval.get("endUtcOffset")))
        return t.date().isoformat()
    return None


def _sleep_minutes(point: dict) -> int:
    try:
        return int((_payload(point).get("summary") or {}).get("minutesAsleep") or 0)
    except ValueError:
        return 0


def effective_device(points: list[dict], preferred: str | None = None) -> str | None:
    """Rule 1 or 2: the configured device if present, else the device covering most days."""
    preferred = preferred or preferred_device_setting()
    devices = {_device(p) for p in points if _device(p)}
    if preferred and preferred in devices:
        return preferred
    days: dict[str, set] = {}
    mains: dict[str, int] = {}
    for p in points:
        d = _device(p)
        if d:
            days.setdefault(d, set()).add(_point_day(p))
            mains[d] = mains.get(d, 0) + bool((_payload(p).get("metadata") or {}).get("mainSleep"))
    if not days:
        return None
    return max(sorted(days), key=lambda d: (len(days[d]), mains.get(d, 0)))


def one_per_day(points: list[dict], preferred: str | None = None) -> tuple[list[dict], str | None]:
    """Keep one record per local day (newest day first). Returns (points, device rule used)."""
    device = effective_device(points, preferred)
    by_day: dict[str, list[dict]] = {}
    for p in points:
        by_day.setdefault(_point_day(p) or "", []).append(p)
    kept = []
    for day in sorted(by_day, reverse=True):
        candidates = [p for p in by_day[day] if _device(p) == device] or by_day[day]
        kept.append(max(candidates, key=lambda p: (
            _sleep_minutes(p), bool((_payload(p).get("metadata") or {}).get("mainSleep")))))
    return kept, device


def _compact_sleep(point: dict) -> dict:
    s = _payload(point)
    summary = s.get("summary") or {}
    return {
        "night_ending": _point_day(point),
        "device": _device(point),
        "start": (s.get("interval") or {}).get("startTime"),
        "end": (s.get("interval") or {}).get("endTime"),
        "type": s.get("type"),
        "minutes_asleep": summary.get("minutesAsleep"),
        "minutes_awake": summary.get("minutesAwake"),
        "minutes_in_sleep_period": summary.get("minutesInSleepPeriod"),
        "minutes_to_fall_asleep": summary.get("minutesToFallAsleep"),
        "stages": {x.get("type", "").lower(): {"minutes": x.get("minutes"), "count": x.get("count")}
                   for x in summary.get("stagesSummary", [])},
        "short_awakenings": len(s.get("shortAwakenings", [])),
    }


def _daily_values(point: dict) -> dict:
    """Flatten a daily point to {field: number}, dropping the date."""
    out = {}
    for k, v in _payload(point).items():
        if k == "date" or isinstance(v, (dict, list)):
            continue
        try:
            out[k] = float(v) if isinstance(v, str) else v
        except ValueError:
            out[k] = v
    return out


def _device_note(device: str | None, others: set[str]) -> dict:
    note: dict[str, Any] = {"device_used": device}
    if others - {device}:
        note["other_devices_ignored"] = sorted(others - {device})
    if not preferred_device_setting() and len(others | {device}) > 1:
        note["tip"] = ("Two devices recorded data; set the app option preferred_device "
                       "so every day uses the same one.")
    return note


# --------------------------------------------------------------------------- tools

@mcp.tool()
def list_data_types() -> dict:
    """List the data types this server knows, what they hold and whether daily_rollup supports them."""
    return {
        name: {"description": desc, "kind": kind,
               "rollup": "raw daily values" if kind == "daily" else (name in ROLLUP_TYPES)}
        for name, (kind, desc) in DATA_TYPES.items()
    }


@mcp.tool()
async def daily_rollup(
    data_type: str,
    start_date: str,
    end_date: str | None = None,
    window_days: int = 1,
    source: Source = "all",
) -> dict:
    """Daily (or N-day) aggregates for a data type, e.g. steps per day, distance per week.

    Args:
        data_type: e.g. steps, distance, active-zone-minutes, total-calories, weight,
            heart-rate, daily-resting-heart-rate, daily-heart-rate-variability.
            Daily types return one value per day from one device (see preferred_device),
            or the average/min/max per window when window_days > 1.
        start_date: first local date, YYYY-MM-DD (inclusive).
        end_date: last local date, YYYY-MM-DD (exclusive). Defaults to start_date + 1 day.
        window_days: bucket size in days (1 = per day, 7 = per week).
        source: all (default), wearables (watch/tracker only) or google (first-party incl. manual).
    """
    daily_kinds = {n for n, (k, _) in DATA_TYPES.items() if k == "daily"}
    _check_type(data_type, ROLLUP_TYPES | daily_kinds)
    start, end = _range(start_date, end_date)
    if window_days < 1:
        raise ValueError("window_days must be at least 1.")
    if data_type in daily_kinds:
        return await _daily_rollup_from_points(data_type, start, end, window_days)
    max_span = 14 if data_type in ROLLUP_14_DAY else 90
    if window_days > max_span:
        raise ValueError(f"window_days can be at most {max_span} for {data_type}.")
    # Each API call covers at most max_span days; keep chunks a whole number of
    # windows so every bucket start stays aligned.
    chunk = (max_span // window_days) * window_days

    buckets: list[dict] = []
    cursor = start
    while cursor < end:
        chunk_end = min(cursor + dt.timedelta(days=chunk), end)
        body: dict[str, Any] = {
            "range": {"start": _civil(cursor), "end": _civil(chunk_end)},
            "windowSizeDays": window_days,
            "dataSourceFamily": SOURCES[source],
        }
        while True:
            page = await _call("POST", f"dataTypes/{data_type}/dataPoints:dailyRollUp", body=body)
            for p in page.get("rollupDataPoints", []):
                value = {k: v for k, v in p.items() if k not in ("civilStartTime", "civilEndTime")}
                buckets.append({
                    "start": _civil_to_str(p.get("civilStartTime")),
                    "end": _civil_to_str(p.get("civilEndTime")),
                    **value,
                })
            token = page.get("nextPageToken")
            if not token:
                break
            body["pageToken"] = token
        body.pop("pageToken", None)
        cursor = chunk_end

    buckets.sort(key=lambda b: b["start"] or "")
    return {
        "data_type": data_type,
        "window_days": window_days,
        "note": "Buckets with no on-wrist or manual data are omitted.",
        "buckets": buckets,
    }


async def _daily_rollup_from_points(data_type: str, start: dt.date, end: dt.date, window_days: int) -> dict:
    """Google's dailyRollUp doesn't serve the daily-summary types reliably, so build the
    buckets from the raw daily points (one device per day)."""
    raw = await _list(data_type, start, end, source=None, max_points=10_000)
    points, device = one_per_day(raw["data_points"])
    by_day = {_point_day(p): _daily_values(p) for p in points}
    buckets: list[dict] = []
    cursor = start
    while cursor < end:
        w_end = min(cursor + dt.timedelta(days=window_days), end)
        days = [(cursor + dt.timedelta(days=i)).isoformat() for i in range((w_end - cursor).days)]
        values = [by_day[d] for d in days if d in by_day]
        if values:
            if window_days == 1:
                bucket = dict(values[0])
            else:
                bucket = {"days_with_data": len(values)}
                for key in sorted({k for v in values for k in v}):
                    nums = [v[key] for v in values if isinstance(v.get(key), (int, float))]
                    if nums:
                        bucket[f"{key}_avg"] = round(sum(nums) / len(nums), 2)
                        bucket[f"{key}_min"] = min(nums)
                        bucket[f"{key}_max"] = max(nums)
            buckets.append({"start": cursor.isoformat(), "end": w_end.isoformat(), **bucket})
        cursor = w_end
    return {
        "data_type": data_type,
        "window_days": window_days,
        **_device_note(device, {_device(p) for p in raw["data_points"] if _device(p)}),
        "note": "Built from daily values; days with no data are omitted.",
        "buckets": buckets,
    }


@mcp.tool()
async def list_data_points(
    data_type: str,
    start_date: str,
    end_date: str | None = None,
    source: Source | None = None,
    max_points: int = 200,
    filter: str | None = None,
    all_devices: bool = False,
) -> dict:
    """Raw data points for a data type between two local dates (newest first).

    Use for detail (individual weigh-ins, HRV readings, intraday heart rate for a short
    window). For trends over days or weeks use daily_rollup instead.

    Args:
        data_type: see list_data_types.
        start_date: YYYY-MM-DD (inclusive). end_date: YYYY-MM-DD (exclusive, default +1 day).
        source: optional all / wearables / google (ignored for sleep).
        max_points: cap on returned points to protect the context window (default 200).
        all_devices: for sleep and daily types, return every device's records instead of
            one per day (see preferred_device).
        filter: optional raw AIP-160 filter that replaces the generated one,
            e.g. 'heartRate.sample_time.civil_time >= "2026-11-29T18:00:00"'.
    """
    _check_type(data_type, DATA_TYPES)
    start, end = _range(start_date, end_date)
    result = await _list(data_type, start, end, source=source,
                         max_points=_clamp(max_points, 10_000), filter_override=filter)
    if not all_devices and DATA_TYPES[data_type][0] in ("daily", "sleep"):
        devices = {_device(p) for p in result["data_points"] if _device(p)}
        result["data_points"], device = one_per_day(result["data_points"])
        result["count"] = len(result["data_points"])
        result.update(_device_note(device, devices))
    return result


@mcp.tool()
async def get_sleep(
    start_date: str,
    end_date: str | None = None,
    detail: bool = False,
    all_devices: bool = False,
) -> dict:
    """Sleep for the nights that ENDED on the given local date(s): one session per night.

    For "last night" pass today's date: the session that ended this morning. With two
    devices, every night comes from the same device (the preferred_device setting, else
    the one that recorded most nights), falling back to the other only on nights the
    preferred one missed.

    Args:
        detail: include the minute-by-minute stages and short awakenings.
        all_devices: return every device's sessions and naps instead.
    """
    start, end = _range(start_date, end_date)
    result = await _list("sleep", start, end, source=None, max_points=100)
    raw = result["data_points"]
    if all_devices:
        points = raw
    else:
        points, device = one_per_day(raw)
        result.update(_device_note(device, {_device(p) for p in raw if _device(p)}))
    result["data_points"] = points if detail else [_compact_sleep(p) for p in points]
    result["count"] = len(points)
    return result


@mcp.tool()
async def list_exercises(start_date: str, end_date: str | None = None, max_points: int = 50) -> dict:
    """Exercise sessions (runs, walks, workouts) started between two local dates (max 500)."""
    start, end = _range(start_date, end_date)
    return await _list("exercise", start, end, source=None, max_points=_clamp(max_points, 500))


@mcp.tool()
async def day_summary(date: str) -> dict:
    """One-call overview of a single local date: steps, distance, calories, Active Zone
    Minutes, resting heart rate, HRV and the sleep that ended that morning.

    Sleep, resting heart rate and HRV all come from ONE device (the preferred_device
    setting, else the device that recorded the sleep). Activity totals come from Google's
    own daily roll-up, which already combines devices."""
    day = _date(date)
    nxt = day + dt.timedelta(days=1)
    out: dict[str, Any] = {"date": day.isoformat()}

    async def safe(key: str, coro):
        try:
            out[key] = await coro
        except Exception as exc:  # one failing type shouldn't sink the summary
            out[key] = {"error": str(exc)}

    for t in ("steps", "distance", "total-calories", "active-zone-minutes"):
        await safe(t, daily_rollup(t, day.isoformat(), nxt.isoformat()))
    for t in ("sleep", "daily-resting-heart-rate", "daily-heart-rate-variability"):
        await safe(t, _list(t, day, nxt, source=None, max_points=20))

    for t in ("steps", "distance", "total-calories", "active-zone-minutes"):
        if isinstance(out.get(t), dict) and "buckets" in out[t]:
            b = out[t]["buckets"]
            out[t] = {k: v for k, v in b[0].items() if k not in ("start", "end")} if b else None

    devices: set[str] = set()
    preferred = preferred_device_setting()
    if isinstance(out.get("sleep"), dict) and "data_points" in out["sleep"]:
        pts = out["sleep"]["data_points"]
        devices |= {d for d in map(_device, pts) if d}
        kept, used = one_per_day(pts, preferred)
        preferred = preferred or used
        out["sleep"] = _compact_sleep(kept[0]) if kept else None

    for t in ("daily-resting-heart-rate", "daily-heart-rate-variability"):
        if isinstance(out.get(t), dict) and "data_points" in out[t]:
            pts = out[t]["data_points"]
            devices |= {d for d in map(_device, pts) if d}
            kept, used = one_per_day(pts, preferred)
            out[t] = {"device": _device(kept[0]), **_daily_values(kept[0])} if kept else None

    out.update(_device_note(preferred, devices))
    return out


@mcp.tool()
async def list_devices(days: int = 14) -> dict:
    """Devices that recorded sleep or resting heart rate recently, how many days each
    covered, and which one the app uses (set preferred_device to fix the choice)."""
    days = _clamp(days, 90)
    end = dt.date.today() + dt.timedelta(days=1)
    start = end - dt.timedelta(days=days)
    coverage: dict[str, set] = {}
    for t in ("sleep", "daily-resting-heart-rate"):
        try:
            pts = (await _list(t, start, end, source=None, max_points=1000))["data_points"]
        except Exception:
            continue
        for p in pts:
            if _device(p):
                coverage.setdefault(_device(p), set()).add(_point_day(p))
    return {
        "range": [start.isoformat(), end.isoformat()],
        "devices": {d: {"days_recorded": len(v)} for d, v in sorted(coverage.items())},
        "preferred_device_setting": preferred_device_setting(),
        "note": "Set the app option preferred_device to one of these names to always use it.",
    }


# --------------------------------------------------------------------------- entry

def main() -> None:
    args = sys.argv[1:]
    if args[:1] == ["auth"]:
        run_auth_flow()
    elif "--http" in args:
        mcp.run(
            transport="streamable-http",
            host=os.environ.get("HOST", "127.0.0.1"),
            port=int(os.environ.get("PORT", "8000")),
        )
    else:
        mcp.run()  # stdio


if __name__ == "__main__":
    main()
