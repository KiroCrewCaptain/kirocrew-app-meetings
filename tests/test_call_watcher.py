"""Starting a meeting with a Zoom call or a Slack huddle.

What is pinned here, in order: which process counts as a call; that a reading
off macOS (or on a macOS without the process list) says unsupported instead of
guessing; the watcher's decisions (when it starts, when it ends, what it leaves
alone); which calendar entry a call belongs to; and the whole path through the
loop body, from a call to an active meeting and back to an ended one.

The loop body (``watch_once``) is driven directly with the probe patched, so
nothing waits on wall-clock time. On macOS the real Core Audio read runs too.
"""

from __future__ import annotations

import platform
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from meetings_helpers import (  # noqa: F401
    app_fixture,
    client_for,
    enabled_fixture,
    fake_sessions_fixture,
    reset_module_state_fixture,
    root_fixture,
)

from backend import call_detection as calls
from backend import call_watcher as watcher
from backend import constants as k
from backend import store
from backend.routes import _common

BASE = k.API_BASE


@pytest.fixture(autouse=True)
def _fresh_watcher():
    watcher._state = watcher.WatchState()
    watcher._client_seen_at = 0.0
    watcher._last_probe = calls.Probe(supported=False, reason="not_checked")
    yield
    watcher._state = watcher.WatchState()
    watcher._client_seen_at = 0.0


# ── which process is a call ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("bundles", "expected"),
    [
        (["us.zoom.xos"], calls.CALL_ZOOM),
        (["com.tinyspeck.slackmacgap"], calls.CALL_SLACK),
        # Slack's audio runs in its helper process.
        (["com.tinyspeck.slackmacgap.helper"], calls.CALL_SLACK),
        (["com.google.Chrome", "dev.kiro.crew"], ""),
        ([], ""),
        (["com.tinyspeck.slackmacgap.helper", "us.zoom.xos"], calls.CALL_ZOOM),
        # A prefix of the bundle id, not a substring of it.
        (["com.example.us.zoom.clone"], ""),
    ],
)
def test_call_app_for_bundles(bundles: list[str], expected: str) -> None:
    assert calls.call_app_for_bundles(bundles) == expected


def test_probe_is_unsupported_off_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(calls.sys, "platform", "linux")
    assert calls.probe() == calls.Probe(supported=False, reason=calls.REASON_UNSUPPORTED_OS)


def test_probe_without_the_process_list_is_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(calls.sys, "platform", "darwin")
    monkeypatch.setattr(calls, "_macos_audio_bundle_ids", lambda: None)
    assert calls.probe() == calls.Probe(supported=False, reason=calls.REASON_NO_PROCESS_LIST)


def test_probe_survives_a_failing_framework_read(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> list[str]:
        raise OSError("dlopen failed")

    monkeypatch.setattr(calls.sys, "platform", "darwin")
    monkeypatch.setattr(calls, "_macos_audio_bundle_ids", broken)
    assert calls.probe().supported is False


def test_probe_names_the_app_reading_the_microphone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(calls.sys, "platform", "darwin")
    monkeypatch.setattr(calls, "_macos_audio_bundle_ids", lambda: (["us.zoom.xos"], []))
    assert calls.probe() == calls.Probe(
        supported=True, call=calls.CALL_ZOOM, audible=frozenset({calls.CALL_ZOOM})
    )


def test_probe_reports_a_call_app_playing_sound_with_the_microphone_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(calls.sys, "platform", "darwin")
    monkeypatch.setattr(
        calls, "_macos_audio_bundle_ids", lambda: ([], ["com.tinyspeck.slackmacgap.helper"])
    )
    assert calls.probe() == calls.Probe(supported=True, call="", audible=frozenset({calls.CALL_SLACK}))


def _macos_major() -> int:
    release = platform.mac_ver()[0]
    return int(release.split(".")[0]) if release else 0


@pytest.mark.skipif(sys.platform != "darwin", reason="reads the real Core Audio framework")
def test_probe_reads_the_real_core_audio_process_list() -> None:
    """The ctypes read against the real framework: no crash, and a list on macOS 14+."""
    bundles = calls._macos_audio_bundle_ids()
    if _macos_major() >= 14:
        assert isinstance(bundles, tuple)
        assert all(isinstance(bundle, str) for group in bundles for bundle in group)
        assert calls.probe().supported is True
    else:
        assert bundles is None


# ── the decisions ───────────────────────────────────────────────────────────


class _Sim:
    """A watcher state fed one reading per tick of a manual clock."""

    def __init__(self) -> None:
        self.state = watcher.WatchState()
        self.now = 1000.0

    def feed(self, call: str, ticks: int, **kwargs) -> list[watcher.Decision]:
        defaults = {"live_meeting_id": "", "client_present": True}
        out = []
        for _ in range(ticks):
            self.now += k.AUTO_START_TICK_SECS
            out.append(watcher.step(self.state, call=call, now=self.now, **{**defaults, **kwargs}))
        return out

    def feed_for(self, call: str, secs: float, **kwargs) -> list[watcher.Decision]:
        return self.feed(call, int(secs // k.AUTO_START_TICK_SECS), **kwargs)

    def start(self, app: str = calls.CALL_ZOOM, meeting: str = "m1") -> None:
        assert self.feed(app, k.AUTO_START_CONFIRM_TICKS)[-1].action == watcher.ACTION_START
        self.state.meeting_id, self.state.meeting_app = meeting, app


def _actions(decisions: list[watcher.Decision]) -> list[str]:
    return [d.action for d in decisions if d.action]


GRACE = k.AUTO_START_END_GRACE_SECS


def test_a_call_starts_once_it_has_been_seen_long_enough() -> None:
    sim = _Sim()
    decisions = sim.feed(calls.CALL_ZOOM, k.AUTO_START_CONFIRM_TICKS + 3)
    actions = [d.action for d in decisions]
    assert actions[: k.AUTO_START_CONFIRM_TICKS - 1] == [watcher.ACTION_NONE] * (
        k.AUTO_START_CONFIRM_TICKS - 1
    )
    assert actions[k.AUTO_START_CONFIRM_TICKS - 1] == watcher.ACTION_START
    assert decisions[k.AUTO_START_CONFIRM_TICKS - 1].app == calls.CALL_ZOOM
    assert actions.count(watcher.ACTION_START) == 1


def test_no_call_never_starts_anything() -> None:
    """An open Zoom window that is not in a meeting holds no microphone: no reading names it."""
    assert _actions(_Sim().feed("", 500)) == []


def test_a_microphone_blip_shorter_than_the_confirm_window_starts_nothing() -> None:
    sim = _Sim()
    for _ in range(5):
        sim.feed(calls.CALL_ZOOM, k.AUTO_START_CONFIRM_TICKS - 1)
        sim.feed("", 1)
    assert sim.state.handled is False


def test_no_start_without_an_open_meetings_page_until_one_opens() -> None:
    sim = _Sim()
    assert _actions(sim.feed(calls.CALL_SLACK, 5, client_present=False)) == []
    assert sim.feed(calls.CALL_SLACK, 1)[0].action == watcher.ACTION_START


def test_a_meeting_already_live_is_left_alone_for_the_whole_call() -> None:
    sim = _Sim()
    sim.feed(calls.CALL_ZOOM, 5, live_meeting_id="mine")
    # The person ends their own meeting mid-call: this call still starts nothing.
    assert _actions(sim.feed(calls.CALL_ZOOM, 5)) == []
    # Nor is the person's meeting ended when the call goes.
    assert _actions(sim.feed_for("", GRACE + 10, live_meeting_id="mine")) == []


def test_the_call_ending_ends_the_meeting_after_the_grace() -> None:
    sim = _Sim()
    sim.start()
    before = sim.feed_for("", GRACE - k.AUTO_START_TICK_SECS, live_meeting_id="m1")
    assert _actions(before) == []
    after = sim.feed("", 2, live_meeting_id="m1")
    assert watcher.Decision(watcher.ACTION_STOP, meeting_id="m1") in after
    assert sim.state.meeting_id == ""


@pytest.mark.parametrize("mute_secs", [21, 90, GRACE - 4])
def test_a_mute_that_closes_the_microphone_keeps_one_meeting(mute_secs: int) -> None:
    """An app that releases the microphone while muted must not split the call."""
    sim = _Sim()
    sim.start(calls.CALL_SLACK)
    decisions = []
    for _ in range(3):
        decisions += sim.feed(calls.CALL_SLACK, 30, live_meeting_id="m1")
        decisions += sim.feed_for("", mute_secs, live_meeting_id="m1")
    decisions += sim.feed(calls.CALL_SLACK, 30, live_meeting_id="m1")
    assert _actions(decisions) == []
    assert sim.state.meeting_id == "m1"


@pytest.mark.parametrize("mute_secs", [GRACE + 60, 45 * 60])
def test_a_long_mute_with_the_call_still_playing_keeps_one_meeting(mute_secs: int) -> None:
    """Muted (or listen-only) for longer than the grace: the call's sound keeps it."""
    sim = _Sim()
    sim.start(calls.CALL_ZOOM)
    kept = sim.feed_for("", mute_secs, live_meeting_id="m1", audible=frozenset({calls.CALL_ZOOM}))
    back = sim.feed(calls.CALL_ZOOM, 5, live_meeting_id="m1", audible=frozenset({calls.CALL_ZOOM}))
    assert _actions(kept + back) == []
    assert sim.state.meeting_id == "m1"


def test_sound_from_the_call_app_keeps_a_meeting_only_up_to_the_cap() -> None:
    sim = _Sim()
    sim.start(calls.CALL_ZOOM)
    decisions = sim.feed_for(
        "", k.AUTO_START_MAX_MUTED_SECS + GRACE + 10, live_meeting_id="m1", audible=frozenset({calls.CALL_ZOOM})
    )
    assert _actions(decisions) == [watcher.ACTION_STOP]


def test_sound_from_another_app_does_not_keep_the_meeting() -> None:
    sim = _Sim()
    sim.start(calls.CALL_ZOOM)
    decisions = sim.feed_for("", GRACE + 4, live_meeting_id="m1", audible=frozenset({calls.CALL_SLACK}))
    assert _actions(decisions) == [watcher.ACTION_STOP]


def test_sound_alone_never_starts_a_meeting() -> None:
    assert _actions(_Sim().feed("", 50, audible=frozenset({calls.CALL_SLACK}))) == []


def test_notification_sounds_after_the_call_do_not_keep_the_meeting() -> None:
    sim = _Sim()
    sim.start(calls.CALL_SLACK)
    slack = frozenset({calls.CALL_SLACK})
    decisions = []
    for _ in range(10):
        decisions += sim.feed_for("", 60, live_meeting_id="m1")
        decisions += sim.feed("", 1, live_meeting_id="m1", audible=slack)
    assert watcher.Decision(watcher.ACTION_STOP, meeting_id="m1") in decisions


def test_a_muted_huddle_is_kept_while_zoom_also_plays_sound() -> None:
    sim = _Sim()
    sim.start(calls.CALL_SLACK)
    both = frozenset({calls.CALL_ZOOM, calls.CALL_SLACK})
    assert _actions(sim.feed_for("", GRACE + 60, live_meeting_id="m1", audible=both)) == []
    assert sim.state.meeting_id == "m1"


def test_a_long_mute_after_the_person_ended_the_meeting_starts_nothing_new() -> None:
    sim = _Sim()
    sim.start(calls.CALL_ZOOM)
    zoom = frozenset({calls.CALL_ZOOM})
    sim.feed(calls.CALL_ZOOM, 3)  # the person ended it: no live meeting
    decisions = sim.feed_for("", GRACE + 60, audible=zoom)
    decisions += sim.feed(calls.CALL_ZOOM, 5)
    assert _actions(decisions) == []


def test_a_huddle_after_a_zoom_call_whose_meeting_the_person_ended_gets_a_meeting() -> None:
    sim = _Sim()
    sim.start(calls.CALL_ZOOM)
    sim.feed(calls.CALL_ZOOM, 3)  # the person ended it mid-call
    sim.feed("", 30)
    huddle = sim.feed(calls.CALL_SLACK, k.AUTO_START_CONFIRM_TICKS)
    assert huddle[-1] == watcher.Decision(watcher.ACTION_START, app=calls.CALL_SLACK)


def test_a_pause_in_the_call_sound_during_a_mute_keeps_the_meeting() -> None:
    sim = _Sim()
    sim.start(calls.CALL_SLACK)
    slack = frozenset({calls.CALL_SLACK})
    decisions = []
    for _ in range(20):
        decisions += sim.feed_for("", 60, live_meeting_id="m1", audible=slack)
        decisions += sim.feed_for("", 20, live_meeting_id="m1")
    assert _actions(decisions) == []


def test_a_clock_set_back_does_not_stretch_the_rejoin_window() -> None:
    sim = _Sim()
    sim.start(calls.CALL_ZOOM)
    sim.feed_for("", GRACE + 4, live_meeting_id="m1")
    sim.now -= 3600
    sim.feed_for("", k.AUTO_START_REJOIN_SECS + 4)
    late = sim.feed(calls.CALL_ZOOM, k.AUTO_START_CONFIRM_TICKS)
    assert late[-1] == watcher.Decision(watcher.ACTION_START, app=calls.CALL_ZOOM)


def test_a_clock_set_back_does_not_stretch_the_grace() -> None:
    sim = _Sim()
    sim.start(calls.CALL_ZOOM)
    sim.feed("", 1, live_meeting_id="m1")
    sim.now -= 3600
    decisions = sim.feed_for("", GRACE + 4, live_meeting_id="m1")
    assert _actions(decisions) == [watcher.ACTION_STOP]


def test_a_mute_past_the_grace_reopens_the_same_meeting() -> None:
    sim = _Sim()
    sim.start(calls.CALL_SLACK)
    stop = sim.feed_for("", GRACE + 4, live_meeting_id="m1")
    assert _actions(stop) == [watcher.ACTION_STOP]
    back = sim.feed(calls.CALL_SLACK, k.AUTO_START_CONFIRM_TICKS)
    assert back[-1] == watcher.Decision(watcher.ACTION_START, app=calls.CALL_SLACK, meeting_id="m1")


def test_a_call_of_the_other_app_ends_the_meeting_at_once_and_starts_its_own() -> None:
    sim = _Sim()
    sim.start(calls.CALL_ZOOM)
    sim.feed_for("", 40, live_meeting_id="m1")
    switch = sim.feed(calls.CALL_SLACK, k.AUTO_START_CONFIRM_TICKS, live_meeting_id="m1")
    assert switch[-1] == watcher.Decision(watcher.ACTION_STOP, meeting_id="m1")
    new = sim.feed(calls.CALL_SLACK, k.AUTO_START_CONFIRM_TICKS)
    assert new[-1] == watcher.Decision(watcher.ACTION_START, app=calls.CALL_SLACK)


def test_returning_into_another_calendar_meeting_switches_to_it() -> None:
    sim = _Sim()
    sim.start(calls.CALL_ZOOM, meeting="standup")
    sim.feed_for("", k.AUTO_START_SWITCH_GAP_SECS + 4, live_meeting_id="standup")
    assert watcher.returning_after_gap(sim.state, call=calls.CALL_ZOOM, now=sim.now + 2)
    # The caller computes the target only on the first reading back.
    back = sim.feed(calls.CALL_ZOOM, 1, live_meeting_id="standup", switch_to="design")
    back += sim.feed(calls.CALL_ZOOM, k.AUTO_START_CONFIRM_TICKS - 1, live_meeting_id="standup")
    assert back[-1] == watcher.Decision(watcher.ACTION_STOP, meeting_id="standup")
    new = sim.feed(calls.CALL_ZOOM, k.AUTO_START_CONFIRM_TICKS)
    # A new meeting, never a rejoin of the one just left.
    assert new[-1] == watcher.Decision(watcher.ACTION_START, app=calls.CALL_ZOOM)


def test_a_short_gap_is_not_checked_against_the_calendar() -> None:
    sim = _Sim()
    sim.start(calls.CALL_ZOOM)
    sim.feed_for("", k.AUTO_START_SWITCH_GAP_SECS - 4, live_meeting_id="m1")
    assert not watcher.returning_after_gap(sim.state, call=calls.CALL_ZOOM, now=sim.now + 2)


def test_a_meeting_the_person_ended_is_not_restarted_in_the_same_call() -> None:
    sim = _Sim()
    sim.start()
    assert _actions(sim.feed(calls.CALL_ZOOM, 10)) == []
    assert sim.state.meeting_id == ""
    # And the call's end stops nothing: the meeting is no longer the watcher's.
    assert _actions(sim.feed_for("", GRACE + 10)) == []


def test_a_later_call_starts_a_new_meeting() -> None:
    sim = _Sim()
    sim.start()
    sim.feed_for("", GRACE + 4, live_meeting_id="m1")
    sim.feed_for("", k.AUTO_START_REJOIN_SECS + 4)
    late = sim.feed(calls.CALL_ZOOM, k.AUTO_START_CONFIRM_TICKS)
    assert late[-1] == watcher.Decision(watcher.ACTION_START, app=calls.CALL_ZOOM)


# ── which calendar entry a call belongs to ─────────────────────────────────

_NOW = datetime(2026, 12, 10, 16, 2, tzinfo=timezone.utc)


def _event(event_id: str, start_min: int, end_min: int, *, location: str = "", description: str = ""):
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    return {
        "event_id": event_id,
        "title": event_id.title(),
        "start": (_NOW + timedelta(minutes=start_min)).strftime(stamp),
        "end": (_NOW + timedelta(minutes=end_min)).strftime(stamp),
        "all_day": False,
        "location": location,
        "description": description,
    }


def test_calendar_entry_needs_the_apps_join_link() -> None:
    events = [
        _event("standup", -2, 28, location="Room 4"),
        _event("design", -2, 28, description="Join: https://example.zoom.us/j/123"),
    ]
    assert watcher.calendar_entry_for_call(events, calls.CALL_ZOOM, now=_NOW)["event_id"] == "design"
    assert watcher.calendar_entry_for_call(events, calls.CALL_SLACK, now=_NOW) is None


def test_calendar_entry_prefers_the_one_starting_nearest_now() -> None:
    link = "https://example.zoom.us/j/1"
    events = [
        _event("early", -40, 20, location=link),
        _event("ontime", -1, 29, location=link),
        _event("next", 8, 38, location=link),
    ]
    assert watcher.calendar_entry_for_call(events, calls.CALL_ZOOM, now=_NOW)["event_id"] == "ontime"


def test_calendar_entry_prefers_a_meeting_under_way_over_the_next_one() -> None:
    link = "https://example.zoom.us/j/1"
    events = [_event("overrun", -30, 5, location=link), _event("next", 8, 38, location=link)]
    assert watcher.calendar_entry_for_call(events, calls.CALL_ZOOM, now=_NOW)["event_id"] == "overrun"


def test_a_link_to_the_app_that_is_not_a_join_link_does_not_count() -> None:
    events = [
        _event("offsite", -2, 28, description="Notes: https://acme.slack.com/archives/C1"),
        _event("webinar", -2, 28, description="Recording: https://zoom.us/rec/share/x"),
    ]
    assert watcher.calendar_entry_for_call(events, calls.CALL_SLACK, now=_NOW) is None
    assert watcher.calendar_entry_for_call(events, calls.CALL_ZOOM, now=_NOW) is None
    huddle = [_event("pairing", -1, 29, location="https://acme.slack.com/huddle/T1/C2")]
    assert watcher.calendar_entry_for_call(huddle, calls.CALL_SLACK, now=_NOW)["event_id"] == "pairing"


def test_calendar_entry_ignores_ended_and_far_off_entries() -> None:
    link = "https://example.zoom.us/j/1"
    events = [
        _event("over", -60, -1, location=link),
        _event("tonight", k.AUTO_START_CALENDAR_LEAD_MINUTES + 1, 90, location=link),
    ]
    assert watcher.calendar_entry_for_call(events, calls.CALL_ZOOM, now=_NOW) is None


# ── the loop body, end to end ───────────────────────────────────────────────


def _enable(root: Path) -> None:
    config = store.read_config(root)
    config["auto_start_calls"] = True
    store.write_config(config, root)


def _probe_returns(
    monkeypatch: pytest.MonkeyPatch, call: str, audible: frozenset[str] | None = None
) -> None:
    if audible is None:
        audible = frozenset({call}) if call else frozenset()
    probe = calls.Probe(supported=True, call=call, audible=audible)
    monkeypatch.setattr(calls, "probe", lambda: probe)


class _Clock:
    """The watcher's wall clock, advanced by hand; starts at the real time."""

    def __init__(self) -> None:
        self.value = time.time()

    def time(self) -> float:
        return self.value


@pytest.fixture(name="clock", autouse=True)
def clock_fixture(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(watcher, "time", clock)
    return clock


async def _ticks(app, n: int) -> list[watcher.Decision]:
    out = []
    for _ in range(n):
        watcher.time.value += k.AUTO_START_TICK_SECS
        out.append(await watcher.watch_once(app))
    return out


async def _ticks_for(app, secs: float) -> list[watcher.Decision]:
    return await _ticks(app, int(secs // k.AUTO_START_TICK_SECS) + 1)


@pytest.mark.asyncio
async def test_off_by_default_starts_nothing(app, root: Path, fake_sessions, monkeypatch) -> None:
    _probe_returns(monkeypatch, calls.CALL_ZOOM)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS + 2)
    assert _common.ACTIVE.get() is None
    assert store.list_meetings(root) == []
    assert watcher.status()["reason"] == watcher.REASON_OFF


@pytest.mark.asyncio
async def test_an_ad_hoc_call_starts_and_ends_its_own_meeting(
    app, root: Path, fake_sessions, monkeypatch
) -> None:
    _enable(root)
    _probe_returns(monkeypatch, calls.CALL_SLACK)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS)

    session = _common.ACTIVE.get()
    assert session is not None
    meeting_id = session.meeting_id
    assert meeting_id.startswith("slack-")
    meta = store.read_meeting_meta(meeting_id, root)
    assert meta["status"] == k.STATUS_ACTIVE
    assert meta["title"] == "Slack huddle"
    assert watcher.status() == {
        "supported": True,
        "reason": "",
        "call": calls.CALL_SLACK,
        "meeting_id": meeting_id,
    }

    _probe_returns(monkeypatch, "")
    await _ticks_for(app, k.AUTO_START_END_GRACE_SECS)
    assert _common.ACTIVE.get() is None
    assert store.read_meeting_meta(meeting_id, root)["status"] == k.STATUS_ENDED
    assert watcher.status()["meeting_id"] == ""


@pytest.mark.asyncio
async def test_a_scheduled_zoom_call_starts_its_calendar_meeting(
    app, root: Path, fake_sessions, monkeypatch
) -> None:
    _enable(root)
    _cache_zoom_entry(root, "evt:weekly-sync", "Weekly sync")
    _probe_returns(monkeypatch, calls.CALL_ZOOM)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS)

    session = _common.ACTIVE.get()
    assert session is not None and session.meeting_id == "evt_weekly-sync"
    meta = store.read_meeting_meta("evt_weekly-sync", root)
    assert meta["status"] == k.STATUS_ACTIVE
    assert meta["title"] == "Weekly sync"


def _cache_zoom_entry(root: Path, event_id: str, title: str) -> None:
    now = datetime.now(timezone.utc)
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    store.write_calendar_cache(
        [
            {
                "event_id": event_id,
                "title": title,
                "start": (now - timedelta(minutes=1)).strftime(stamp),
                "end": (now + timedelta(minutes=29)).strftime(stamp),
                "all_day": False,
                "location": "https://example.zoom.us/j/42",
                "description": "",
            }
        ],
        root,
    )


@pytest.mark.asyncio
async def test_a_calendar_meeting_under_review_gets_a_meeting_of_its_own(
    app, root: Path, fake_sessions, monkeypatch
) -> None:
    _enable(root)
    _cache_zoom_entry(root, "standup", "Standup")
    async with client_for(app) as client:
        await client.post(f"{BASE}/meetings/standup/init", json={})
        await client.post(f"{BASE}/meetings/standup/start", json={})
        await client.post(f"{BASE}/meetings/standup/status", json={"status": k.STATUS_REVIEWING})
    # Its live session is gone (a gateway restart), the review is still the person's.
    _common.ACTIVE.clear()
    _probe_returns(monkeypatch, calls.CALL_ZOOM)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS)
    assert store.read_meeting_meta("standup", root)["status"] == k.STATUS_REVIEWING
    assert _common.ACTIVE.get().meeting_id.startswith("zoom-")


@pytest.mark.asyncio
async def test_a_calendar_meeting_the_person_ended_is_not_reopened_by_a_later_call(
    app, root: Path, fake_sessions, monkeypatch
) -> None:
    _enable(root)
    _cache_zoom_entry(root, "planning", "Planning")
    async with client_for(app) as client:
        await client.post(f"{BASE}/meetings/planning/init", json={})
        await client.post(f"{BASE}/meetings/planning/start", json={})
        await client.post(f"{BASE}/meetings/planning/stop", json={})
    _probe_returns(monkeypatch, calls.CALL_ZOOM)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS)
    assert store.read_meeting_meta("planning", root)["status"] == k.STATUS_ENDED
    assert _common.ACTIVE.get().meeting_id.startswith("zoom-")


@pytest.mark.asyncio
async def test_a_reopened_meeting_keeps_its_muted_agents_and_preset(
    app, root: Path, fake_sessions, monkeypatch
) -> None:
    _enable(root)
    _probe_returns(monkeypatch, calls.CALL_SLACK)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS)
    meeting_id = _common.ACTIVE.get().meeting_id
    async with client_for(app) as client:
        resp = await client.post(
            f"{BASE}/meetings/{meeting_id}/mute", json={"agent_id": "sketch-artist", "muted": True}
        )
        assert resp.status == 200
    with store.meta_transaction():
        meta = store.read_meeting_meta(meeting_id, root)
        meta["preset"] = "standup"
        store.write_meeting_meta(meeting_id, meta, root)
    _probe_returns(monkeypatch, "")
    await _ticks_for(app, k.AUTO_START_END_GRACE_SECS)
    assert store.read_meeting_meta(meeting_id, root)["status"] == k.STATUS_ENDED
    _probe_returns(monkeypatch, calls.CALL_SLACK)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS)
    meta = store.read_meeting_meta(meeting_id, root)
    assert meta["status"] == k.STATUS_ACTIVE
    assert meta["muted_agents"] == ["sketch-artist"]
    assert meta["preset"] == "standup"


def _cache_entries(root: Path, *entries: tuple[str, int, int]) -> None:
    """Calendar entries ``(event_id, start_min, end_min)`` relative to the watcher's clock."""
    now = datetime.fromtimestamp(watcher.time.value, timezone.utc)
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    store.write_calendar_cache(
        [
            {
                "event_id": event_id,
                "title": event_id.title(),
                "start": (now + timedelta(minutes=start)).strftime(stamp),
                "end": (now + timedelta(minutes=end)).strftime(stamp),
                "all_day": False,
                "location": f"https://example.zoom.us/j/{event_id}",
                "description": "",
            }
            for event_id, start, end in entries
        ],
        root,
    )


@pytest.fixture(name="real_now")
def real_now_fixture(monkeypatch: pytest.MonkeyPatch, clock) -> None:
    """The calendar code reads datetime.now(): keep it on the watcher's clock."""

    class _Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(clock.value, tz)

    monkeypatch.setattr(watcher, "datetime", _Now)


@pytest.mark.asyncio
async def test_a_mute_in_an_ad_hoc_call_is_not_a_switch_into_an_ended_calendar_meeting(
    app, root: Path, fake_sessions, monkeypatch, real_now
) -> None:
    _enable(root)
    _cache_entries(root, ("planning", -20, 40))
    async with client_for(app) as client:
        await client.post(f"{BASE}/meetings/planning/init", json={})
        await client.post(f"{BASE}/meetings/planning/start", json={})
        await client.post(f"{BASE}/meetings/planning/stop", json={})
    _probe_returns(monkeypatch, calls.CALL_ZOOM)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS)
    ad_hoc = _common.ACTIVE.get().meeting_id
    assert ad_hoc.startswith("zoom-")
    _probe_returns(monkeypatch, "", audible=frozenset())
    await _ticks_for(app, 40)
    _probe_returns(monkeypatch, calls.CALL_ZOOM)
    watcher.note_client()
    decisions = await _ticks(app, 5)
    assert [d.action for d in decisions if d.action] == []
    assert _common.ACTIVE.get().meeting_id == ad_hoc


@pytest.mark.asyncio
async def test_a_mute_during_an_overrun_stays_in_the_meeting_it_is_in(
    app, root: Path, fake_sessions, monkeypatch, real_now
) -> None:
    _enable(root)
    _cache_entries(root, ("a-sync", -1, 30), ("b-sync", 31, 90))
    _probe_returns(monkeypatch, calls.CALL_ZOOM)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS)
    assert _common.ACTIVE.get().meeting_id == "a-sync"
    # 35 minutes on: A's slot is over, B's is under way, the call is still A's.
    await _ticks_for(app, 35 * 60)
    _probe_returns(monkeypatch, "", audible=frozenset())
    await _ticks_for(app, 40)
    _probe_returns(monkeypatch, calls.CALL_ZOOM)
    watcher.note_client()
    decisions = await _ticks(app, 5)
    assert [d.action for d in decisions if d.action] == []
    assert _common.ACTIVE.get().meeting_id == "a-sync"


@pytest.mark.asyncio
async def test_a_rejoin_into_a_meeting_that_began_during_the_silence_switches(
    app, root: Path, fake_sessions, monkeypatch, real_now
) -> None:
    _enable(root)
    _cache_entries(root, ("a-sync", -1, 30), ("b-sync", 31, 90))
    _probe_returns(monkeypatch, calls.CALL_ZOOM)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS)
    await _ticks_for(app, 30 * 60)
    # Left A at its end, joined B a minute after B began.
    _probe_returns(monkeypatch, "", audible=frozenset())
    await _ticks_for(app, 120)
    _probe_returns(monkeypatch, calls.CALL_ZOOM)
    watcher.note_client()
    await _ticks(app, 2 * k.AUTO_START_CONFIRM_TICKS)
    assert store.read_meeting_meta("a-sync", root)["status"] == k.STATUS_ENDED
    assert _common.ACTIVE.get().meeting_id == "b-sync"


@pytest.mark.asyncio
async def test_a_deleted_meeting_is_not_recreated_by_its_call_coming_back(
    app, root: Path, fake_sessions, monkeypatch, real_now
) -> None:
    _enable(root)
    _probe_returns(monkeypatch, calls.CALL_SLACK)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS)
    first = _common.ACTIVE.get().meeting_id
    _probe_returns(monkeypatch, "")
    await _ticks_for(app, k.AUTO_START_END_GRACE_SECS)
    async with client_for(app) as client:
        assert (await client.delete(f"{BASE}/meetings/{first}")).status == 204
    watcher.time.value += 1
    _probe_returns(monkeypatch, calls.CALL_SLACK)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS)
    assert _common.ACTIVE.get().meeting_id != first
    assert store.read_meeting_meta(first, root) is None


@pytest.mark.asyncio
async def test_the_meeting_is_published_only_once_it_reads_active(
    app, root: Path, fake_sessions, monkeypatch
) -> None:
    """The page opens what the heartbeat names: an idle meeting there would never be polled."""
    _enable(root)
    seen: list[str] = []
    real_begin = watcher.meeting_lifecycle._begin_meeting

    def begin(meeting_id, *args):
        seen.append(watcher.status()["meeting_id"])
        return real_begin(meeting_id, *args)

    monkeypatch.setattr(watcher.meeting_lifecycle, "_begin_meeting", begin)
    _probe_returns(monkeypatch, calls.CALL_ZOOM)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS)
    assert seen == [""]
    assert watcher.status()["meeting_id"] == _common.ACTIVE.get().meeting_id


@pytest.mark.asyncio
async def test_a_refused_start_owns_nothing(app, root: Path, fake_sessions, monkeypatch) -> None:
    _enable(root)
    _probe_returns(monkeypatch, calls.CALL_ZOOM)
    watcher.note_client()
    monkeypatch.setattr(watcher, "_live_meeting_id", lambda: "")
    async with client_for(app) as client:
        await client.post(f"{BASE}/meetings/other/init", json={})
        assert (await client.post(f"{BASE}/meetings/other/start", json={})).status == 200
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS)
    assert _common.ACTIVE.get().meeting_id == "other"
    assert watcher.status()["meeting_id"] == ""


@pytest.mark.asyncio
async def test_a_call_that_comes_back_reopens_its_ended_meeting(
    app, root: Path, fake_sessions, monkeypatch
) -> None:
    _enable(root)
    _probe_returns(monkeypatch, calls.CALL_SLACK)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS)
    first = _common.ACTIVE.get().meeting_id
    _probe_returns(monkeypatch, "")
    await _ticks_for(app, k.AUTO_START_END_GRACE_SECS)
    assert store.read_meeting_meta(first, root)["status"] == k.STATUS_ENDED
    _probe_returns(monkeypatch, calls.CALL_SLACK)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS)
    assert _common.ACTIVE.get().meeting_id == first
    assert store.read_meeting_meta(first, root)["status"] == k.STATUS_ACTIVE
    assert len(store.list_meetings(root)) == 1


@pytest.mark.asyncio
async def test_a_two_minute_mute_keeps_the_meeting_recording(
    app, root: Path, fake_sessions, monkeypatch
) -> None:
    _enable(root)
    _probe_returns(monkeypatch, calls.CALL_SLACK)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS)
    meeting_id = _common.ACTIVE.get().meeting_id
    _probe_returns(monkeypatch, "")
    await _ticks_for(app, 120)
    _probe_returns(monkeypatch, calls.CALL_SLACK)
    await _ticks(app, 5)
    assert _common.ACTIVE.get().meeting_id == meeting_id
    assert store.read_meeting_meta(meeting_id, root)["status"] == k.STATUS_ACTIVE
    assert len(store.list_meetings(root)) == 1


@pytest.mark.asyncio
async def test_rejoining_into_the_next_calendar_meeting_moves_to_it(
    app, root: Path, fake_sessions, monkeypatch
) -> None:
    _enable(root)
    _probe_returns(monkeypatch, calls.CALL_ZOOM)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS)
    first = _common.ACTIVE.get().meeting_id
    assert first.startswith("zoom-")
    _probe_returns(monkeypatch, "")
    await _ticks_for(app, k.AUTO_START_SWITCH_GAP_SECS + 10)
    _cache_zoom_entry(root, "design-review", "Design review")
    _probe_returns(monkeypatch, calls.CALL_ZOOM)
    watcher.note_client()
    await _ticks(app, 2 * k.AUTO_START_CONFIRM_TICKS)
    assert store.read_meeting_meta(first, root)["status"] == k.STATUS_ENDED
    assert _common.ACTIVE.get().meeting_id == "design-review"


@pytest.mark.asyncio
async def test_a_meeting_the_person_started_is_never_ended_by_the_watcher(
    app, root: Path, fake_sessions, monkeypatch
) -> None:
    _enable(root)
    async with client_for(app) as client:
        await client.post(f"{BASE}/meetings/mine/init", json={})
        assert (await client.post(f"{BASE}/meetings/mine/start", json={})).status == 200
    _probe_returns(monkeypatch, calls.CALL_ZOOM)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS + 1)
    _probe_returns(monkeypatch, "")
    await _ticks_for(app, k.AUTO_START_END_GRACE_SECS)
    assert _common.ACTIVE.get().meeting_id == "mine"
    assert store.read_meeting_meta("mine", root)["status"] == k.STATUS_ACTIVE
    assert [m["event_id"] for m in store.list_meetings(root)] == ["mine"]


@pytest.mark.asyncio
async def test_a_meeting_under_review_is_left_to_the_person(
    app, root: Path, fake_sessions, monkeypatch
) -> None:
    _enable(root)
    _probe_returns(monkeypatch, calls.CALL_ZOOM)
    watcher.note_client()
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS)
    meeting_id = _common.ACTIVE.get().meeting_id
    async with client_for(app) as client:
        resp = await client.post(
            f"{BASE}/meetings/{meeting_id}/status", json={"status": k.STATUS_REVIEWING}
        )
        assert resp.status == 200
    _probe_returns(monkeypatch, "")
    await _ticks_for(app, k.AUTO_START_END_GRACE_SECS)
    assert store.read_meeting_meta(meeting_id, root)["status"] == k.STATUS_REVIEWING


@pytest.mark.asyncio
async def test_the_heartbeat_marks_a_page_open_and_reports_the_reading(
    app, root: Path, fake_sessions, monkeypatch
) -> None:
    _enable(root)
    _probe_returns(monkeypatch, calls.CALL_ZOOM)
    await _ticks(app, k.AUTO_START_CONFIRM_TICKS + 1)
    assert _common.ACTIVE.get() is None, "no page open: nothing would hold the microphone"

    async with client_for(app) as client:
        resp = await client.post(f"{BASE}/auto-start/heartbeat")
        assert resp.status == 200
        assert (await resp.json())["call"] == calls.CALL_ZOOM
        await _ticks(app, 1)
        status = await (await client.get(f"{BASE}/auto-start")).json()
    assert status["meeting_id"] == _common.ACTIVE.get().meeting_id


@pytest.mark.asyncio
async def test_the_loop_runs_with_the_app_and_stops_with_it(
    app, root: Path, fake_sessions, monkeypatch
) -> None:
    _enable(root)
    _probe_returns(monkeypatch, calls.CALL_ZOOM)
    watcher.note_client()
    real_sleep = watcher.asyncio.sleep
    monkeypatch.setattr(watcher.asyncio, "sleep", lambda _secs: real_sleep(0))
    await watcher.start_watcher(app)
    await watcher.start_watcher(app)  # idempotent
    try:
        for _ in range(200):
            if _common.ACTIVE.get() is not None:
                break
            await real_sleep(0.01)
        assert _common.ACTIVE.get() is not None
    finally:
        await watcher.stop_watcher(app)
    assert watcher._task is None
    assert watcher.status()["meeting_id"] == ""


def test_the_setting_round_trips_and_defaults_off(root: Path) -> None:
    assert store.read_config(root)["auto_start_calls"] is False


@pytest.mark.asyncio
async def test_the_settings_route_saves_the_switch(app, root: Path) -> None:
    async with client_for(app) as client:
        config = (await (await client.get(f"{BASE}/settings")).json())["config"]
        resp = await client.put(f"{BASE}/settings", json={"config": {**config, "auto_start_calls": True}})
        assert resp.status == 200
    assert store.read_config(root)["auto_start_calls"] is True
