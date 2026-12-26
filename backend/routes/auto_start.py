"""Starting a meeting with a call — what the call watcher sees.

``GET  …/auto-start``            whether calls are detected here, and the call seen
``POST …/auto-start/heartbeat``  the same, and marks a Meetings page as open

The watcher (:mod:`..call_watcher`) starts a meeting only while a page has
checked in recently, because the page holds the microphone. Both routes are the
machine owner's alone: the reading says whether their microphone is in use, and
only their page may start a meeting, so only it counts.
"""

from __future__ import annotations

from aiohttp import web

from .. import call_watcher


async def handle_get_auto_start(request: web.Request) -> web.Response:
    return web.json_response(call_watcher.status())


async def handle_auto_start_heartbeat(request: web.Request) -> web.Response:
    call_watcher.note_client()
    return web.json_response(call_watcher.status())
