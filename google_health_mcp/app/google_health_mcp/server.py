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



# --------------------------------------------------------------------------- de-duplication

def _device(point: dict) -> str | None:
    return ((point.get("dataSource") or {}).get("device") or {}).get("displayName")


def _payload(point: dict) -> dict:
    """The data-type-specific part of a data point (e.g. point['sleep'])."""
    return next((v for k, v in point.items() if k not in ("name", "dataSource") and isinstance(v, dict)), {})


def _main_sleeps(points: list[dict]) -> list[dict]:
    """Keep only the sessions Google marks as main sleep; fall back to all if none are."""
    main = [p for p in points if (_payload(p).get("metadata") or {}).get("mainSleep")]
    return main or points


def _compact_sleep(point: dict) -> dict:
    s = _payload(point)
    summary = s.get("summary") or {}
    return {
        "device": _device(point),
        "start": (s.get("interval") or {}).get("startTime"),
        "end": (s.get("interval") or {}).get("endTime"),
        "type": s.get("type"),
        "main_sleep": bool((s.get("metadata") or {}).get("mainSleep")),
        "minutes_asleep": summary.get("minutesAsleep"),
        "minutes_awake": summary.get("minutesAwake"),
        "minutes_in_sleep_period": summary.get("minutesInSleepPeriod"),
        "minutes_to_fall_asleep": summary.get("minutesToFallAsleep"),
        "stages": {x.get("type", "").lower(): {"minutes": x.get("minutes"), "count": x.get("count")}
                   for x in summary.get("stagesSummary", [])},
        "short_awakenings": len(s.get("shortAwakenings", [])),
    }


def _pick_device(points: list[dict], preferred: str | None) -> list[dict]:
    """When several devices recorded the same thing, keep the preferred device's points."""
    if preferred and any(_device(p) == preferred for p in points):
        return [p for p in points if _device(p) == preferred]
    first = _device(points[0]) if points else None
    return [p for p in points if _device(p) == first]


# --------------------------------------------------------------------------- tools

@mcp.tool()
def list_data_types() -> dict:
    """List the data types this server knows, what they hold and whether daily_rollup supports them."""
    return {
        name: {"description": desc, "kind": kind, "rollup": name in ROLLUP_TYPES}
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
            heart-rate, daily-resting-heart-rate (returns personal range).
        start_date: first local date, YYYY-MM-DD (inclusive).
        end_date: last local date, YYYY-MM-DD (exclusive). Defaults to start_date + 1 day.
        window_days: bucket size in days (1 = per day, 7 = per week).
        source: all (default), wearables (watch/tracker only) or google (first-party incl. manual).
    """
    _check_type(data_type, ROLLUP_TYPES)
    start, end = _range(start_date, end_date)
    if window_days < 1:
        raise ValueError("window_days must be at least 1.")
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


@mcp.tool()
async def list_data_points(
    data_type: str,
    start_date: str,
    end_date: str | None = None,
    source: Source | None = None,
    max_points: int = 200,
    filter: str | None = None,
) -> dict:
    """Raw data points for a data type between two local dates (newest first).

    Use for detail (individual weigh-ins, HRV readings, intraday heart rate for a short
    window). For trends over days or weeks use daily_rollup instead.

    Args:
        data_type: see list_data_types.
        start_date: YYYY-MM-DD (inclusive). end_date: YYYY-MM-DD (exclusive, default +1 day).
        source: optional all / wearables / google (ignored for sleep).
        max_points: cap on returned points to protect the context window (default 200).
        filter: optional raw AIP-160 filter that replaces the generated one,
            e.g. 'heartRate.sample_time.civil_time >= "2026-11-29T18:00:00"'.
    """
    _check_type(data_type, DATA_TYPES)
    start, end = _range(start_date, end_date)
    return await _list(data_type, start, end, source=source,
                       max_points=_clamp(max_points, 10_000), filter_override=filter)


@mcp.tool()
async def get_sleep(
    start_date: str,
    end_date: str | None = None,
    detail: bool = False,
    all_devices: bool = False,
) -> dict:
    """Sleep sessions that ENDED on the given local date(s).

    For "last night" pass today's date: the session that ended this morning.
    By default returns one session per night (Google's main sleep, so a watch and a
    band recording the same night aren't both returned) with stage totals only.

    Args:
        detail: include the minute-by-minute stages and short awakenings.
        all_devices: return every device's session and naps, not just main sleep.
    """
    start, end = _range(start_date, end_date)
    result = await _list("sleep", start, end, source=None, max_points=100)
    points = result["data_points"] if all_devices else _main_sleeps(result["data_points"])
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
    Minutes, resting heart rate, HRV and the main sleep that ended that morning.

    Where two devices recorded the same night (e.g. a watch and a band), the device
    that recorded the main sleep is used for sleep, resting heart rate and HRV.
    Activity totals come from Google's own daily roll-up across devices."""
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
        await safe(t, _list(t, day, nxt, source=None, max_points=10))

    # Flatten rollups to just the values.
    for t in ("steps", "distance", "total-calories", "active-zone-minutes"):
        if isinstance(out.get(t), dict) and "buckets" in out[t]:
            b = out[t]["buckets"]
            out[t] = {k: v for k, v in b[0].items() if k not in ("start", "end")} if b else None

    # Sleep: main sleep only, compacted. Its device becomes the preferred device.
    preferred = None
    devices: set[str] = set()
    if isinstance(out.get("sleep"), dict) and "data_points" in out["sleep"]:
        pts = out["sleep"]["data_points"]
        devices |= {d for d in map(_device, pts) if d}
        main = _main_sleeps(pts)
        main = _pick_device(main, None)  # if several devices still claim main sleep
        preferred = _device(main[0]) if main else None
        out["sleep"] = [_compact_sleep(p) for p in main] or None

    for t in ("daily-resting-heart-rate", "daily-heart-rate-variability"):
        if isinstance(out.get(t), dict) and "data_points" in out[t]:
            pts = out[t]["data_points"]
            devices |= {d for d in map(_device, pts) if d}
            chosen = _pick_device(pts, preferred)
            out[t] = ({"device": _device(chosen[0]), **{k: v for k, v in _payload(chosen[0]).items() if k != "date"}}
                      if chosen else None)

    out["device_used"] = preferred
    other = sorted(devices - {preferred}) if preferred else []
    if other:
        out["other_devices_ignored"] = other
    return out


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
