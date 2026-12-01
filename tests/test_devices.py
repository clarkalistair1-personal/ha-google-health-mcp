"""One device per day: built from the real pattern of 24–26 Nov 2026, where a Pixel Watch
and a Fitbit both recorded every night and Google's mainSleep flag moved between them."""
import asyncio

import pytest


def sleep(device, start, end, minutes, main):
    return {"dataSource": {"device": {"displayName": device}},
            "sleep": {"interval": {"startTime": start, "endTime": end, "endUtcOffset": "0s"},
                      "metadata": {"mainSleep": main} if main else {},
                      "summary": {"minutesAsleep": str(minutes), "stagesSummary": []}}}


NIGHTS = [
    sleep("Pixel Watch 4", "2026-11-25T23:02:00Z", "2026-11-26T05:57:00Z", 393, False),
    sleep("Fitbit Air", "2026-11-25T22:55:00Z", "2026-11-26T05:53:00Z", 400, True),
    sleep("Fitbit Air", "2026-11-24T22:36:00Z", "2026-11-25T07:14:00Z", 502, True),
    sleep("Pixel Watch 4", "2026-11-24T22:37:00Z", "2026-11-25T07:13:00Z", 504, False),
    sleep("Fitbit Air", "2026-11-23T22:12:00Z", "2026-11-24T06:52:00Z", 508, True),   # both main
    sleep("Pixel Watch 4", "2026-11-23T22:06:00Z", "2026-11-24T06:51:00Z", 509, True),
    sleep("Pixel Watch 4", "2026-11-22T22:30:00Z", "2026-11-23T07:01:00Z", 488, True),  # watch only
]


def rhr(device, day, bpm):
    y, m, d = map(int, day.split("-"))
    return {"dataSource": {"device": {"displayName": device}},
            "dailyRestingHeartRate": {"date": {"year": y, "month": m, "day": d}, "beatsPerMinute": str(bpm)}}


@pytest.fixture
def server(app_env, monkeypatch):
    from google_health_mcp import server
    monkeypatch.delenv("GOOGLE_HEALTH_PREFERRED_DEVICE", raising=False)
    return server


def test_one_session_per_night_from_preferred_device(server, monkeypatch):
    monkeypatch.setenv("GOOGLE_HEALTH_PREFERRED_DEVICE", "Pixel Watch 4")
    kept, device = server.one_per_day(NIGHTS)
    assert device == "Pixel Watch 4"
    assert [server._point_day(p) for p in kept] == ["2026-11-26", "2026-11-25", "2026-11-24", "2026-11-23"]
    assert {server._device(p) for p in kept} == {"Pixel Watch 4"}


def test_falls_back_to_other_device_only_on_missing_days(server, monkeypatch):
    monkeypatch.setenv("GOOGLE_HEALTH_PREFERRED_DEVICE", "Fitbit Air")
    kept, _ = server.one_per_day(NIGHTS)
    by_day = {server._point_day(p): server._device(p) for p in kept}
    assert by_day["2026-11-23"] == "Pixel Watch 4"          # the Air didn't record this night
    assert {by_day[d] for d in ("2026-11-24", "2026-11-25", "2026-11-26")} == {"Fitbit Air"}


def test_without_setting_one_device_is_used_consistently(server):
    kept, device = server.one_per_day(NIGHTS)
    covered = {server._point_day(p) for p in NIGHTS if server._device(p) == device}
    assert device == "Pixel Watch 4"                        # recorded the most nights
    assert all(server._device(p) == device for p in kept if server._point_day(p) in covered)
    assert len(kept) == 4


def test_local_offset_decides_the_night(server):
    late = sleep("Pixel Watch 4", "2026-06-01T21:00:00Z", "2026-06-01T23:30:00Z", 150, True)
    late["sleep"]["interval"]["endUtcOffset"] = "3600s"     # 00:30 BST on 2 June
    assert server._point_day(late) == "2026-06-02"


def test_get_sleep_returns_one_night_each(server, monkeypatch):
    monkeypatch.setenv("GOOGLE_HEALTH_PREFERRED_DEVICE", "Pixel Watch 4")

    async def fake_list(*a, **k):
        return {"data_type": "sleep", "count": len(NIGHTS), "data_points": list(NIGHTS)}
    monkeypatch.setattr(server, "_list", fake_list)
    r = asyncio.run(server.get_sleep("2026-11-23", "2026-11-27"))
    assert r["count"] == 4 and r["device_used"] == "Pixel Watch 4"
    assert r["other_devices_ignored"] == ["Fitbit Air"]
    assert asyncio.run(server.get_sleep("2026-11-23", "2026-11-27", all_devices=True))["count"] == 7


def test_daily_rollup_uses_daily_values_one_device(server, monkeypatch):
    monkeypatch.setenv("GOOGLE_HEALTH_PREFERRED_DEVICE", "Pixel Watch 4")
    pts = [rhr("Pixel Watch 4", "2026-11-24", 66), rhr("Fitbit Air", "2026-11-24", 68),
           rhr("Fitbit Air", "2026-11-25", 70), rhr("Pixel Watch 4", "2026-11-26", 64)]

    async def fake_list(*a, **k):
        return {"data_points": list(pts)}

    async def must_not_call(*a, **k):
        raise AssertionError("daily types must not use Google's dailyRollUp")
    monkeypatch.setattr(server, "_list", fake_list)
    monkeypatch.setattr(server, "_call", must_not_call)

    daily = asyncio.run(server.daily_rollup("daily-resting-heart-rate", "2026-11-24", "2026-11-27"))
    assert [(b["start"], b["beatsPerMinute"]) for b in daily["buckets"]] == [
        ("2026-11-24", 66.0), ("2026-11-25", 70.0), ("2026-11-26", 64.0)]

    weekly = asyncio.run(server.daily_rollup("daily-resting-heart-rate", "2026-11-24", "2026-11-27", window_days=7))
    b = weekly["buckets"][0]
    assert (b["days_with_data"], b["beatsPerMinute_min"], b["beatsPerMinute_max"]) == (3, 64.0, 70.0)
    assert b["beatsPerMinute_avg"] == pytest.approx(66.67)


def test_list_data_types_reports_daily_rollup(server):
    assert server.list_data_types()["daily-resting-heart-rate"]["rollup"] == "raw daily values"
