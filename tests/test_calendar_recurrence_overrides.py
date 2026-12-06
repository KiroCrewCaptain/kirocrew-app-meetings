"""An edited occurrence of a recurring event is its own meeting, not its series'.

A calendar export writes one VEVENT per edited occurrence of a recurring event,
all sharing the series' UID and told apart by RECURRENCE-ID. The meeting id came
from the UID alone, so two edited occurrences got ONE id: the list showed one of
them, and the poller pre-created one meeting directory for both.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from meetings_helpers import (  # noqa: F401
    enabled_fixture,
    make_app,
    reset_module_state_fixture,
    root_fixture,
)

from backend import calendar_poller as poller
from backend import constants as k
from backend import store
from backend.providers import calendar as cal


def _stamp(delta: timedelta) -> str:
    return (datetime.now(timezone.utc) + delta).strftime("%Y%m%dT%H%M%SZ")


def _override(uid: str, summary: str, start: timedelta, recurrence_id: timedelta | None) -> str:
    rid = "" if recurrence_id is None else f"RECURRENCE-ID:{_stamp(recurrence_id)}\n"
    return (
        f"BEGIN:VEVENT\nUID:{uid}\n{rid}SUMMARY:{summary}\n"
        f"DTSTART:{_stamp(start)}\nDTEND:{_stamp(start + timedelta(minutes=30))}\nEND:VEVENT\n"
    )


def _calendar(*events: str) -> str:
    return "BEGIN:VCALENDAR\n" + "".join(events) + "END:VCALENDAR\n"


def test_two_edited_occurrences_of_one_series_get_distinct_ids():
    ics = _calendar(
        _override("standup", "Standup (moved)", timedelta(days=1, hours=2), timedelta(days=1)),
        _override("standup", "Standup (moved)", timedelta(days=2, hours=2), timedelta(days=2)),
    )
    events = cal.parse_ics(ics)
    assert len(events) == ics.count("BEGIN:VEVENT")
    assert len({e.event_id for e in events}) == len(events)


def test_an_edited_occurrence_does_not_share_the_series_master_id():
    ics = _calendar(
        _override("standup", "Standup", timedelta(hours=1), None),
        _override("standup", "Standup (moved)", timedelta(days=1, hours=2), timedelta(days=1)),
    )
    events = cal.parse_ics(ics)
    assert len(events) == ics.count("BEGIN:VEVENT")
    assert len({e.event_id for e in events}) == len(events)


def test_a_plain_uid_cannot_spell_an_edited_occurrence_id():
    """A UID that looks like `<series uid><separator><epoch>` is still its own event."""
    rid = _stamp(timedelta(days=1))
    start = _stamp(timedelta(days=1, hours=2))
    (edited,) = cal.parse_ics(
        _calendar(
            f"BEGIN:VEVENT\nUID:standup\nRECURRENCE-ID:{rid}\nSUMMARY:Moved\n"
            f"DTSTART:{start}\nEND:VEVENT\n"
        )
    )
    epoch = int(cal._parse_dt(rid, "").timestamp())
    lookalikes = [f"standup#{epoch}", f"standup_{epoch}", f"standup-{epoch}"]
    ics = _calendar(*(_override(uid, "Plain", timedelta(hours=1), None) for uid in lookalikes))
    plain = cal.parse_ics(ics)
    assert len(plain) == len(lookalikes)
    assert edited.event_id not in {e.event_id for e in plain}


def test_an_event_without_a_recurrence_id_keeps_its_uid_only_id():
    ics = _calendar(_override("evt-1", "One-off", timedelta(hours=1), None))
    (event,) = cal.parse_ics(ics)
    assert event.event_id == cal._event_id_for("evt-1")


def test_the_same_edited_occurrence_keeps_one_id_across_syncs_and_spellings():
    # Noon UTC is never inside a Berlin clock change, so the local spelling is exact.
    day = (datetime.now(timezone.utc) + timedelta(days=1)).replace(
        hour=12, minute=0, second=0, microsecond=0
    )
    utc = day.strftime("%Y%m%dT%H%M%SZ")
    start = (day + timedelta(hours=1)).strftime("%Y%m%dT%H%M%SZ")

    def ics(recurrence_id_line: str) -> str:
        return _calendar(
            f"BEGIN:VEVENT\nUID:standup\n{recurrence_id_line}\nSUMMARY:S\nDTSTART:{start}\nEND:VEVENT\n"
        )

    first = cal.parse_ics(ics(f"RECURRENCE-ID:{utc}"))
    again = cal.parse_ics(ics(f"RECURRENCE-ID:{utc}"))
    other_spelling = cal.parse_ics(ics(f"RECURRENCE-ID;TZID=UTC:{utc[:-1]}"))
    berlin = day.astimezone(ZoneInfo("Europe/Berlin")).strftime("%Y%m%dT%H%M%S")
    other_zone = cal.parse_ics(ics(f"RECURRENCE-ID;TZID=Europe/Berlin:{berlin}"))
    ids = {e[0].event_id for e in (first, again, other_spelling, other_zone)}
    assert len(ids) == 1


def test_an_unreadable_recurrence_id_still_keeps_the_occurrence_apart():
    ics = _calendar(
        _override("standup", "Standup", timedelta(hours=1), None),
        f"BEGIN:VEVENT\nUID:standup\nRECURRENCE-ID:not-a-date\nSUMMARY:Moved\n"
        f"DTSTART:{_stamp(timedelta(days=1))}\nEND:VEVENT\n",
    )
    events = cal.parse_ics(ics)
    assert len(events) == ics.count("BEGIN:VEVENT")
    assert len({e.event_id for e in events}) == len(events)
    # The next sync gives the same occurrence the same id.
    assert [e.event_id for e in cal.parse_ics(ics)] == [e.event_id for e in events]


@pytest.mark.asyncio
async def test_the_poller_prepares_each_edited_occurrence_that_is_under_way(
    root: Path, enabled, tmp_path: Path
):
    """Yesterday's edited occurrence must not stand in for today's."""
    ics = tmp_path / "cal.ics"
    ics.write_text(
        _calendar(
            _override("standup", "Standup", timedelta(hours=-23), timedelta(hours=-23)),
            # Started five minutes ago and still running: a late poll must prepare it.
            _override("standup", "Standup (moved)", timedelta(minutes=-5), timedelta(hours=1)),
        )
    )
    config = store.read_config(root)
    config["calendar"] = {
        **config["calendar"],
        "provider": k.CALENDAR_PROVIDER_ICS,
        "source": str(ics),
    }
    store.write_config(config, root)

    events = cal.parse_ics(ics.read_text())
    # Yesterday's occurrence already has its meeting.
    (yesterday,) = [e for e in events if e.title == "Standup"]
    store_dir = store.meetings_root(root)
    from backend.routes import meeting_lifecycle

    meeting_lifecycle.init_meeting_blocking(yesterday.event_id, "Standup", {}, root)

    await poller.poll_once(make_app(root))

    made = {p.name for p in store_dir.iterdir() if p.is_dir()}
    assert made == {e.event_id for e in events}
    assert len(made) == len(events)
