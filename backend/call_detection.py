"""Which call app, if any, is in a call on this computer right now.

The signal is the microphone. Zoom opens it when a meeting connects and Slack
when a huddle does, and both close it again when the call ends, so "is Zoom or
Slack reading a microphone" answers "is a call running" without reading a
window title, a log or either app's API. An open Zoom window that is not in a
meeting holds no microphone, so it starts nothing. An app may close the
device while the person is muted, so the same read also reports which app is
playing sound (``kAudioProcessPropertyIsRunningOutput``): a call keeps playing
the other people through a mute, and the watcher (:mod:`.call_watcher`) uses
that only to keep a meeting going, never to start one.

macOS 14 and later list every process that uses Core Audio, with its bundle id
and whether it is reading input (``kAudioHardwarePropertyProcessObjectList``,
``kAudioProcessPropertyBundleID``, ``kAudioProcessPropertyIsRunningInput``,
``kAudioProcessPropertyIsRunningOutput``).
They are read through ``ctypes``, so nothing is installed or compiled, and the
read needs no microphone permission of its own. Any other system, or a macOS
without that list, reports detection as unsupported instead of guessing.

The answer is about the computer the gateway runs on. A call on another
computer, or in a browser tab, is not seen.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import sys
from collections.abc import Iterable
from dataclasses import dataclass

logger = logging.getLogger("kirocrew.app.meetings")

CALL_ZOOM = "zoom"
CALL_SLACK = "slack"

#: Bundle id prefixes per call app, checked in this order. A prefix, not an exact
#: id, because the audio can run in a helper process (``…slackmacgap.helper``).
CALL_APP_BUNDLES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (CALL_ZOOM, ("us.zoom.",)),
    (CALL_SLACK, ("com.tinyspeck.slackmacgap",)),
)

#: Text a calendar entry carries when it is a call in that app: its join link,
#: not any link to the app (a notes link to a Slack channel is not a huddle).
CALL_APP_LINK_HOSTS: dict[str, tuple[str, ...]] = {
    CALL_ZOOM: ("zoom.us/j/", "zoom.us/my/", "zoomgov.com/j/"),
    CALL_SLACK: ("slack.com/huddle",),
}

REASON_UNSUPPORTED_OS = "unsupported_os"
REASON_NO_PROCESS_LIST = "no_process_list"


@dataclass(frozen=True)
class Probe:
    """One reading: whether detection works here, and the app in a call (or ``""``).

    *call* is the app reading a microphone. *audible* is every call app reading
    a microphone or playing sound: a call keeps playing the other people while
    the person is muted, whatever the app does with the microphone, so it
    tells a mute from the end of the call. It never starts a meeting, because
    a notification sound plays too.
    """

    supported: bool
    call: str = ""
    reason: str = ""
    audible: frozenset[str] = frozenset()


def call_app_for_bundles(bundle_ids: Iterable[str]) -> str:
    """The call app whose process is among *bundle_ids*, or ``""``. Pure."""
    present = [bundle for bundle in bundle_ids if bundle]
    for app, prefixes in CALL_APP_BUNDLES:
        if any(bundle.startswith(prefixes) for bundle in present):
            return app
    return ""


def call_apps_for_bundles(bundle_ids: Iterable[str]) -> frozenset[str]:
    """Every call app with a process among *bundle_ids*. Pure."""
    present = [bundle for bundle in bundle_ids if bundle]
    return frozenset(
        app
        for app, prefixes in CALL_APP_BUNDLES
        if any(bundle.startswith(prefixes) for bundle in present)
    )


def probe() -> Probe:
    """Read which call app is using a microphone now. Never raises."""
    if sys.platform != "darwin":
        return Probe(supported=False, reason=REASON_UNSUPPORTED_OS)
    try:
        bundles = _macos_audio_bundle_ids()
    except Exception:  # a framework that changed shape must not break the loop
        logger.debug("meetings: Core Audio process read failed", exc_info=True)
        bundles = None
    if bundles is None:
        return Probe(supported=False, reason=REASON_NO_PROCESS_LIST)
    inputs, outputs = bundles
    call = call_app_for_bundles(inputs)
    return Probe(supported=True, call=call, audible=call_apps_for_bundles(inputs + outputs))


# ── macOS Core Audio ────────────────────────────────────────────────────────


def _fourcc(code: str) -> int:
    return int.from_bytes(code.encode("ascii"), "big")


_SYSTEM_OBJECT = 1
_SCOPE_GLOBAL = _fourcc("glob")
_ELEMENT_MAIN = 0
_PROCESS_OBJECT_LIST = _fourcc("prs#")
_PROCESS_BUNDLE_ID = _fourcc("pbid")
_PROCESS_IS_RUNNING_INPUT = _fourcc("piri")
_PROCESS_IS_RUNNING_OUTPUT = _fourcc("piro")
_CF_STRING_ENCODING_UTF8 = 0x08000100
_BUNDLE_ID_MAX_BYTES = 512


class _PropertyAddress(ctypes.Structure):
    _fields_ = [
        ("mSelector", ctypes.c_uint32),
        ("mScope", ctypes.c_uint32),
        ("mElement", ctypes.c_uint32),
    ]


_frameworks: tuple[ctypes.CDLL, ctypes.CDLL] | None = None


def _load_frameworks() -> tuple[ctypes.CDLL, ctypes.CDLL]:
    global _frameworks
    if _frameworks is None:
        audio = ctypes.CDLL(ctypes.util.find_library("CoreAudio"))
        cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
        address = ctypes.POINTER(_PropertyAddress)
        audio.AudioObjectGetPropertyDataSize.restype = ctypes.c_int32
        audio.AudioObjectGetPropertyDataSize.argtypes = [
            ctypes.c_uint32, address, ctypes.c_uint32, ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        audio.AudioObjectGetPropertyData.restype = ctypes.c_int32
        audio.AudioObjectGetPropertyData.argtypes = [
            ctypes.c_uint32, address, ctypes.c_uint32, ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p,
        ]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFStringGetCString.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32,
        ]
        cf.CFRelease.restype = None
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        _frameworks = (audio, cf)
    return _frameworks


def _address(selector: int) -> _PropertyAddress:
    return _PropertyAddress(selector, _SCOPE_GLOBAL, _ELEMENT_MAIN)


def _macos_audio_bundle_ids() -> tuple[list[str], list[str]] | None:
    """Bundle ids of the processes reading a microphone, and of those playing sound.

    None when the system has no process list.
    """
    audio, cf = _load_frameworks()
    address = _address(_PROCESS_OBJECT_LIST)
    size = ctypes.c_uint32(0)
    if audio.AudioObjectGetPropertyDataSize(
        _SYSTEM_OBJECT, ctypes.byref(address), 0, None, ctypes.byref(size)
    ) != 0:
        # Before macOS 14 the system object has no process list at all.
        return None
    count = size.value // ctypes.sizeof(ctypes.c_uint32)
    if count == 0:
        return [], []
    objects = (ctypes.c_uint32 * count)()
    if audio.AudioObjectGetPropertyData(
        _SYSTEM_OBJECT, ctypes.byref(address), 0, None, ctypes.byref(size), objects
    ) != 0:
        return None
    inputs: list[str] = []
    outputs: list[str] = []
    for process in objects[: size.value // ctypes.sizeof(ctypes.c_uint32)]:
        reads = _is_running(audio, process, _PROCESS_IS_RUNNING_INPUT)
        plays = _is_running(audio, process, _PROCESS_IS_RUNNING_OUTPUT)
        if not (reads or plays):
            continue
        bundle = _bundle_id(audio, cf, process)
        if not bundle:
            continue
        if reads:
            inputs.append(bundle)
        if plays:
            outputs.append(bundle)
    return inputs, outputs


def _is_running(audio: ctypes.CDLL, process: int, selector: int) -> bool:
    address = _address(selector)
    value = ctypes.c_uint32(0)
    size = ctypes.c_uint32(ctypes.sizeof(value))
    status = audio.AudioObjectGetPropertyData(
        process, ctypes.byref(address), 0, None, ctypes.byref(size), ctypes.byref(value)
    )
    return status == 0 and value.value != 0


def _bundle_id(audio: ctypes.CDLL, cf: ctypes.CDLL, process: int) -> str:
    address = _address(_PROCESS_BUNDLE_ID)
    ref = ctypes.c_void_p(None)
    size = ctypes.c_uint32(ctypes.sizeof(ref))
    status = audio.AudioObjectGetPropertyData(
        process, ctypes.byref(address), 0, None, ctypes.byref(size), ctypes.byref(ref)
    )
    if status != 0 or not ref.value:
        return ""
    try:
        buffer = ctypes.create_string_buffer(_BUNDLE_ID_MAX_BYTES)
        if not cf.CFStringGetCString(ref, buffer, _BUNDLE_ID_MAX_BYTES, _CF_STRING_ENCODING_UTF8):
            return ""
        return buffer.value.decode("utf-8", "replace")
    finally:
        # The property hands back a retained string the caller owns.
        cf.CFRelease(ref)
