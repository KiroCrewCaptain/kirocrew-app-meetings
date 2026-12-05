"""A sync whose source is not an iCalendar document must fail, not empty the cache.

A web page, a sign-in page or an empty file answered the sync with zero events, so
the person saw a success notice and lost the upcoming meetings from the last good
sync. A real calendar with nothing in the window still syncs to zero.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from meetings_helpers import (  # noqa: F401
    app_fixture,
    client_for,
    enabled_fixture,
    fake_sessions_fixture,
    make_app,
    reset_module_state_fixture,
    root_fixture,
)
from meetings_routes_helpers import BASE

from backend import calendar_poller as poller
from backend import constants as k
from backend import store


def _soon() -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=2)).strftime("%Y%m%dT%H%M%SZ")


def _calendar(summary: str = "Design Review") -> str:
    return (
        "BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:evt-1\n"
        f"SUMMARY:{summary}\nDTSTART:{_soon()}\nEND:VEVENT\nEND:VCALENDAR\n"
    )


def _point_at(root: Path, source: Path, *, auto_sync: bool = False) -> None:
    store.write_config(
        {
            **store.read_config(root),
            "calendar": {
                "provider": k.CALENDAR_PROVIDER_ICS,
                "source": str(source),
                "auto_sync": auto_sync,
            },
        },
        root,
    )


async def _cached_titles(client) -> list[str]:
    body = await (await client.get(f"{BASE}/calendar")).json()
    return [event["title"] for event in body["events"]]


class TestNotACalendar:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            "<!doctype html><html><body>Sign in to continue</body></html>",
            "",
            "<html><body>Could not load your BEGIN:VCALENDAR feed</body></html>",
        ],
        ids=["web-page", "empty-file", "page-naming-the-header"],
    )
    async def test_manual_sync_fails_and_keeps_the_last_good_cache(
        self, app, root: Path, tmp_path: Path, body: str
    ):
        source = tmp_path / "cal.ics"
        source.write_text(_calendar())
        _point_at(root, source)
        async with client_for(app) as client:
            assert (await client.post(f"{BASE}/calendar/sync")).status == 200
            assert await _cached_titles(client) == ["Design Review"]

            source.write_text(body)
            resp = await client.post(f"{BASE}/calendar/sync")

            assert resp.status == 502
            assert await resp.json() == {
                "ok": False,
                "error": "calendar source is not an iCalendar document",
                "code": "calendar_sync_failed",
            }
            assert await _cached_titles(client) == ["Design Review"]

    @pytest.mark.asyncio
    async def test_background_sync_keeps_the_last_good_cache(
        self, app, root: Path, tmp_path: Path
    ):
        source = tmp_path / "cal.ics"
        source.write_text(_calendar())
        _point_at(root, source, auto_sync=True)
        async with client_for(app) as client:
            await poller.poll_once(app)
            assert await _cached_titles(client) == ["Design Review"]

            source.write_text("<html>Service Unavailable</html>")
            await poller.poll_once(app)

            assert await _cached_titles(client) == ["Design Review"]

    @pytest.mark.asyncio
    async def test_a_real_calendar_with_nothing_in_the_window_still_syncs_to_zero(
        self, app, root: Path, tmp_path: Path
    ):
        source = tmp_path / "cal.ics"
        source.write_text(_calendar())
        _point_at(root, source)
        async with client_for(app) as client:
            await client.post(f"{BASE}/calendar/sync")

            source.write_text("BEGIN:VCALENDAR\nVERSION:2.0\nEND:VCALENDAR\n")
            resp = await client.post(f"{BASE}/calendar/sync")

            assert resp.status == 200
            assert (await resp.json())["count"] == 0
            assert await _cached_titles(client) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "text",
        [
            _calendar("Standup")
            .replace("BEGIN:VCALENDAR", "begin:vcalendar")
            .replace("\n", "\r\n"),
            "\ufeff" + _calendar("Standup"),
        ],
        ids=["lowercase-crlf", "byte-order-mark"],
    )
    async def test_a_lowercase_crlf_or_bom_calendar_still_syncs(
        self, app, root: Path, tmp_path: Path, text: str
    ):
        source = tmp_path / "cal.ics"
        source.write_bytes(text.encode())
        _point_at(root, source)
        async with client_for(app) as client:
            resp = await client.post(f"{BASE}/calendar/sync")
            assert resp.status == 200
            assert (await resp.json())["count"] == text.upper().count("BEGIN:VEVENT")
