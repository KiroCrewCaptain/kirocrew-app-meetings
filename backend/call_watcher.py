"""Start a meeting when a Zoom call or a Slack huddle starts, and end it after.

Off unless ``auto_start_calls`` is on in Settings. Then one loop, started with
the app's ``on_startup`` hook beside the calendar poller, reads
:func:`.call_detection.probe` every few seconds:

* When a call has been seen for :data:`~.constants.AUTO_START_CONFIRM_TICKS`
  readings in a row, nothing is live, and the Meetings page checked in within
  :data:`~.constants.AUTO_START_CLIENT_TTL_SECS`, it starts a meeting: the
  calendar entry under way (or about to start) whose text carries that app's
  join link, else a new meeting named after the app. The page sees the started
  meeting on its next check-in, opens it, and its microphone follows the
  meeting's status as it does for a press of **Start**.
* When that call has been gone, microphone and sound, for
  :data:`~.constants.AUTO_START_END_GRACE_SECS`, it ends the meeting it
  started. An app may close the microphone while the person is muted, but a
  call keeps playing the other people, so sound from the owned meeting's app
  keeps the meeting (for at most :data:`~.constants.AUTO_START_MAX_MUTED_SECS`
  after the microphone was last open). The window title would also tell a call
  from a mute, but macOS gives another app's window titles only with the Screen
  Recording permission, and Slack and Zoom run (and keep helper processes) when
  no call is on. A call of the other app ends the meeting at
  once, and so does the same app coming back after a silence into a calendar
  meeting under way that is not this one. A call of the same app that comes
  back within :data:`~.constants.AUTO_START_REJOIN_SECS` of the end reopens
  that meeting.

What it will not do: start a meeting while another one is live, start one again
in the same call after the person ended it, end a meeting the person started
themselves, or end one the person has moved to review. It starts nothing while
no Meetings page is open, because the page holds the microphone.

The decisions are :func:`step`, a pure function over :class:`WatchState`; the
loop only reads the probe, the live meeting and the clock, and acts on them.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from . import call_detection as calls
from . import constants as k
from . import store
from .calendar_poller import _parse_stamp, due_events
from .routes import _common, meeting_lifecycle

logger = logging.getLogger("kirocrew.app.meetings")

ACTION_NONE = ""
ACTION_START = "start"
ACTION_STOP = "stop"

#: The probe reason while the setting is off: the microphone is not read at all.
REASON_OFF = "off"

_AD_HOC_TITLES = {calls.CALL_ZOOM: "Zoom call", calls.CALL_SLACK: "Slack huddle"}


@dataclass
class WatchState:
    """What the watcher remembers between readings."""

    seen: int = 0
    #: When the call was last seen to go away (wall clock), or 0 while it is on.
    missing_since: float = 0.0
    #: When the owned meeting's app last read the microphone.
    mic_seen_at: float = 0.0
    #: This call has already had its meeting (or was left to a live one), and its app.
    handled: bool = False
    handled_app: str = ""
    #: The meeting the watcher started and still owns, and the call app behind it.
    meeting_id: str = ""
    meeting_app: str = ""
    #: The last meeting it ended, for a call that comes back soon after.
    ended_id: str = ""
    ended_app: str = ""
    ended_at: float = 0.0
    #: The calendar meeting a returning call belongs to, until the call is confirmed.
    switch_to: str = ""


@dataclass(frozen=True)
class Decision:
    action: str = ACTION_NONE
    app: str = ""
    #: For a stop, the meeting to end; for a start, an ended meeting to reopen, or "".
    meeting_id: str = ""


def returning_after_gap(state: WatchState, *, call: str, now: float) -> bool:
    """Whether this reading is the owned meeting's app back after a long silence. Pure.

    That is either the end of a mute or a join into the next call, so the
    caller checks the calendar before :func:`step` keeps the meeting going.
    """
    return bool(
        call
        and state.meeting_id
        and call == state.meeting_app
        and state.missing_since
        and now - state.missing_since >= k.AUTO_START_SWITCH_GAP_SECS
    )


def step(
    state: WatchState,
    *,
    call: str,
    now: float,
    live_meeting_id: str,
    client_present: bool,
    switch_to: str = "",
    audible: frozenset[str] = frozenset(),
) -> Decision:
    """Fold one reading into *state* and say what to do. Pure apart from *state*.

    *call* is the app in a call (``""`` for none), *live_meeting_id* the meeting
    live now (``""`` for none) and *client_present* whether a Meetings page
    checked in recently. *now* is the wall clock in seconds: a monotonic clock
    stops while a Mac sleeps, and a call that ended before the lid closed must
    not keep its meeting open after it opens. *switch_to* names a calendar
    meeting the returning call belongs to that is not the owned one (see
    :func:`returning_after_gap`). *audible* is the app reading a microphone or
    playing sound.

    The handled call counts as still on while its app keeps playing sound
    without a break since the microphone closed, for up to
    :data:`~.constants.AUTO_START_MAX_MUTED_SECS` after it last read the
    microphone: a call plays the other people through a mute, whatever the app
    does with the microphone. Once the call has gone fully silent for longer
    than :data:`~.constants.AUTO_START_SOUND_BREAK_SECS`, only the microphone
    brings it back, so a notification sound after the call does not. The meeting ends once the call has been gone, mic
    and sound, for :data:`~.constants.AUTO_START_END_GRACE_SECS`. A call of the
    other app, or a *switch_to*, ends it at once and lets the next reading start
    the new one.
    """
    # A wall clock set back must not stretch a wait by the size of the jump.
    state.missing_since = min(state.missing_since, now)
    state.mic_seen_at = min(state.mic_seen_at, now)
    state.ended_at = min(state.ended_at, now)
    if call and call == state.handled_app:
        state.mic_seen_at = now
    sound_unbroken = (
        not state.missing_since or now - state.missing_since <= k.AUTO_START_SOUND_BREAK_SECS
    )
    kept = bool(
        not call
        and state.handled
        and state.handled_app in audible
        and sound_unbroken
        and now - state.mic_seen_at < k.AUTO_START_MAX_MUTED_SECS
    )
    if kept:
        state.seen = 0
        state.missing_since = 0.0
    elif call:
        state.seen += 1
        state.missing_since = 0.0
        if switch_to:
            state.switch_to = switch_to
    else:
        state.seen = 0
        state.switch_to = ""
        if not state.missing_since:
            state.missing_since = now

    if state.meeting_id and live_meeting_id != state.meeting_id:
        # Ended, closed or reviewed by the person: theirs from here on, and this
        # call does not start another.
        state.meeting_id = ""
        state.meeting_app = ""

    if state.meeting_id and call and state.seen >= k.AUTO_START_CONFIRM_TICKS and (
        call != state.meeting_app or state.switch_to
    ):
        ended = state.meeting_id
        if state.switch_to:
            # A different meeting: the one just left is not a call coming back.
            state.ended_id, state.ended_app = "", ""
        else:
            state.ended_id, state.ended_app, state.ended_at = ended, state.meeting_app, now
        state.meeting_id, state.meeting_app = "", ""
        state.handled, state.handled_app = False, ""
        state.seen = 0
        state.switch_to = ""
        return Decision(ACTION_STOP, meeting_id=ended)

    already_handled = state.handled and call == state.handled_app
    if call and not already_handled and state.seen >= k.AUTO_START_CONFIRM_TICKS:
        if live_meeting_id:
            state.handled, state.handled_app = True, call
            state.mic_seen_at = now
            return Decision()
        if not client_present:
            return Decision()
        state.handled, state.handled_app = True, call
        state.mic_seen_at = now
        rejoin = ""
        if (
            state.ended_id
            and state.ended_app == call
            and now - state.ended_at <= k.AUTO_START_REJOIN_SECS
        ):
            rejoin = state.ended_id
        return Decision(ACTION_START, app=call, meeting_id=rejoin)

    if not call and state.missing_since and now - state.missing_since >= k.AUTO_START_END_GRACE_SECS:
        state.handled, state.handled_app = False, ""
        if state.meeting_id:
            ended = state.meeting_id
            state.ended_id, state.ended_app, state.ended_at = ended, state.meeting_app, now
            state.meeting_id = ""
            state.meeting_app = ""
            return Decision(ACTION_STOP, meeting_id=ended)
    return Decision()


def calendar_entry_for_call(
    events: list[dict[str, Any]], app: str, *, now: datetime
) -> dict[str, Any] | None:
    """The calendar entry a call in *app* belongs to, or None. Pure.

    An entry under way or starting within
    :data:`~.constants.AUTO_START_CALENDAR_LEAD_MINUTES` whose location or
    description carries that app's join link. An entry under way wins over one
    about to start (a call during a meeting that overruns is still that
    meeting), and among those the one starting nearest *now*. An entry with no
    such link is never picked, so a huddle during an in-person meeting starts
    its own meeting.
    """
    hosts = calls.CALL_APP_LINK_HOSTS.get(app, ())
    best: tuple[tuple[bool, float], dict[str, Any]] | None = None
    for event in due_events(events, now=now, lead_minutes=k.AUTO_START_CALENDAR_LEAD_MINUTES):
        text = f"{event.get('location') or ''}\n{event.get('description') or ''}".lower()
        if not any(host in text for host in hosts):
            continue
        start = _parse_stamp(event.get("start"))
        if start is None:
            continue
        rank = (start > now, abs((start - now).total_seconds()))
        if best is None or rank < best[0]:
            best = (rank, event)
    return best[1] if best else None


# ── the loop ────────────────────────────────────────────────────────────────

_task: asyncio.Task[None] | None = None
_state = WatchState()
_last_probe = calls.Probe(supported=False, reason="not_checked")
_client_seen_at = 0.0


def note_client() -> None:
    """A Meetings page checked in (the heartbeat route)."""
    global _client_seen_at
    _client_seen_at = time.time()


def status() -> dict[str, Any]:
    """The last reading, for the page: support, the call seen, the meeting started."""
    return {
        "supported": _last_probe.supported,
        "reason": _last_probe.reason,
        "call": _last_probe.call,
        "meeting_id": _state.meeting_id,
    }


async def start_watcher(app: Any) -> None:
    """Launch the loop. Idempotent. *app* carries the test data-root seam, as for the poller."""
    global _task
    if _task is not None and not _task.done():
        return
    _task = asyncio.create_task(_loop(app), name="meetings-call-watch")


async def stop_watcher(app: Any = None) -> None:
    """Cancel the loop and forget its state (the app's ``on_shutdown`` hook)."""
    global _task, _state
    task = _task
    _task = None
    _state = WatchState()
    if task is None or task.done():
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:  # pragma: no cover — defensive
        logger.debug("meetings: call watcher shutdown raised", exc_info=True)


async def _loop(app: Any) -> None:
    while True:
        try:
            off = _last_probe.reason == REASON_OFF
            await asyncio.sleep(k.AUTO_START_OFF_RECHECK_SECS if off else k.AUTO_START_TICK_SECS)
            await watch_once(app)
        except asyncio.CancelledError:
            break
        except Exception:  # one bad reading must not end the loop
            logger.warning("meetings: call watch tick failed", exc_info=True)


def _live_meeting_id() -> str:
    session = _common.ACTIVE.get()
    if session is None or session.expired or session.abandoned:
        return ""
    return session.meeting_id


async def watch_once(app: Any) -> Decision:
    """One reading and whatever it calls for. Public so tests drive it without sleeps."""
    global _last_probe, _state
    root = app.get("_meetings_data_root")
    config = await asyncio.to_thread(store.read_config, root)
    if config.get("auto_start_calls") is not True:
        _state = WatchState()
        _last_probe = calls.Probe(supported=False, reason=REASON_OFF)
        return Decision()
    _last_probe = await asyncio.to_thread(calls.probe)
    live = _live_meeting_id()
    owned = _state.meeting_id
    if owned and live == owned and await _is_reviewing(owned, root):
        # Under review: the person is closing it, so it is no longer the call's.
        live = ""
    now = time.time()
    switch_to = ""
    if returning_after_gap(_state, call=_last_probe.call, now=now):
        switch_to = await _other_calendar_meeting(
            _state.meeting_id, _last_probe.call, root, silence_began=_state.missing_since
        )
    decision = step(
        _state,
        call=_last_probe.call,
        now=now,
        live_meeting_id=live,
        client_present=0 <= now - _client_seen_at <= k.AUTO_START_CLIENT_TTL_SECS,
        switch_to=switch_to,
        audible=_last_probe.audible,
    )
    if decision.action == ACTION_START:
        await _start_for_call(decision, config, root)
    elif decision.action == ACTION_STOP:
        response = await meeting_lifecycle.stop_meeting(decision.meeting_id, root)
        _common.audit(
            "meetings.auto_stop",
            decision.meeting_id,
            outcome="ok" if response.status == 200 else "error",
        )
    return decision


async def _other_calendar_meeting(
    owned: str, app: str, root: Any, *, silence_began: float
) -> str:
    """The calendar meeting a call in *app* rejoined into, when it is not *owned*; else "".

    Only a meeting that began after the silence did, give or take
    :data:`~.constants.AUTO_START_SWITCH_SLACK_SECS`: leaving A at 11:00 and
    joining B at 11:01 is a switch, while a mute during A's overrun into B's
    slot, or during a call joined before B began, is not. And only a meeting the
    start would accept (new or still idle), so a switch never lands on an ad
    hoc meeting of its own.
    """
    events = await asyncio.to_thread(store.read_calendar_cache, root)
    now = datetime.now(timezone.utc)
    entry = calendar_entry_for_call(events, app, now=now)
    if entry is None:
        return ""
    start = _parse_stamp(entry.get("start"))
    if start is None or start > now:
        # Not begun yet: the person is still in the call they were in.
        return ""
    if start.timestamp() < silence_began - k.AUTO_START_SWITCH_SLACK_SECS:
        return ""
    try:
        meeting_id = store.safe_meeting_id(str(entry.get("event_id") or ""))
    except store.MeetingsPathError:
        return ""
    if meeting_id == owned or not await _never_started(meeting_id, root):
        return ""
    return meeting_id


async def _never_started(meeting_id: str, root: Any) -> bool:
    """Whether *meeting_id* is new, or pre-created and still ``idle``."""
    meta = await asyncio.to_thread(store.read_meeting_meta, meeting_id, root)
    return meta is None or str(meta.get("status") or k.STATUS_IDLE) == k.STATUS_IDLE


async def _may_start(meeting_id: str, root: Any) -> bool:
    """Whether *meeting_id*, the meeting a returning call rejoins, still exists and may restart."""
    meta = await asyncio.to_thread(store.read_meeting_meta, meeting_id, root)
    if meta is None:
        # Deleted since the watcher ended it.
        return False
    status = str(meta.get("status") or k.STATUS_IDLE)
    return k.STATUS_ACTIVE in k.ALLOWED_TRANSITIONS.get(status, ())


async def _is_reviewing(meeting_id: str, root: Any) -> bool:
    meta = await asyncio.to_thread(store.read_meeting_meta, meeting_id, root)
    return bool(meta) and meta.get("status") == k.STATUS_REVIEWING


async def _start_for_call(decision: Decision, config: dict[str, Any], root: Any) -> None:
    """Create and start the meeting for a call, and own it unless the start is refused.

    The id is published (:func:`status`) as soon as the meeting reads ``active``
    on disk, not when the start answers: that comes only once every agent is
    initialized, tens of seconds later, and the page must open the meeting, and
    its microphone, while the server holds what is said meanwhile. Published any
    earlier, the page could read the meeting still ``idle`` and never poll it.
    """
    meeting_id, title = decision.meeting_id, ""
    if meeting_id and not await _may_start(meeting_id, root):
        meeting_id = ""
    if not meeting_id:
        events = await asyncio.to_thread(store.read_calendar_cache, root)
        now = datetime.now(timezone.utc)
        entry = calendar_entry_for_call(events, decision.app, now=now)
        if entry is not None:
            try:
                meeting_id = store.safe_meeting_id(str(entry.get("event_id") or ""))
                title = str(entry.get("title") or "")[: k.MAX_TITLE_LEN]
            except store.MeetingsPathError:
                meeting_id = ""
            if meeting_id and not await _never_started(meeting_id, root):
                # Started before, whether still under review or ended by the
                # person: theirs, so this call records into a meeting of its own.
                meeting_id = ""
        if not meeting_id:
            meeting_id = f"{decision.app}-{now.strftime('%Y-%m-%dT%H_%M_%SZ')}"
            title = _AD_HOC_TITLES.get(decision.app, "Call")
    async with meeting_lifecycle.START_LOCK:
        meta = await asyncio.to_thread(
            meeting_lifecycle.init_meeting_blocking, meeting_id, title or "Meeting", {}, root
        )

    def _own() -> None:
        _state.meeting_id, _state.meeting_app = meeting_id, decision.app

    response = await meeting_lifecycle.start_meeting(
        meeting_id,
        title="",
        # What the meeting already holds wins, as for a press of Start: a reopened
        # meeting keeps its preset and the agents the person muted.
        preset="" if meta.get("preset") else str(config.get("default_preset") or ""),
        agents_enabled=None,
        muted=[str(agent) for agent in meta.get("muted_agents") or []],
        is_restart=meta.get("status") == k.STATUS_ENDED,
        root=root,
        on_active=_own,
    )
    ok = response.status == 200
    _common.audit("meetings.auto_start", meeting_id, outcome="ok" if ok else "denied")
    if not ok and _state.meeting_id == meeting_id:
        _state.meeting_id, _state.meeting_app = "", ""
