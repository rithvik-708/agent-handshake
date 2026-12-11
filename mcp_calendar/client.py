"""MCP client used by the app to call the calendar server over stdio."""

import asyncio
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent


class CalendarError(Exception):
    pass


async def _call(title: str, start: str, end: str, attendees: list[str], meetings_dir: str) -> str:
    env = dict(os.environ)
    env["MEETINGS_DIR"] = str(Path(meetings_dir).resolve())
    env["PYTHONPATH"] = str(ROOT)
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "mcp_calendar.server"], env=env, cwd=str(ROOT)
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(
                "create_meeting",
                {"title": title, "start": start, "end": end, "attendees": attendees},
            )
    if getattr(result, "isError", False) or getattr(result, "is_error", False):
        raise CalendarError(str(result))
    texts = [c.text for c in getattr(result, "content", []) if getattr(c, "type", "") == "text"]
    if not texts:
        raise CalendarError(f"unexpected tool result: {result!r}")
    return texts[0]


def _run_in_fresh_loop(coro_factory):
    # Subprocesses need a Proactor loop on Windows; uvicorn may run a Selector loop, so the
    # MCP client gets its own loop in a worker thread.
    loop = asyncio.ProactorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro_factory())
    finally:
        loop.close()


async def create_meeting(
    title: str, start: str, end: str, attendees: list[str], meetings_dir: str = "meetings"
) -> str:
    return await asyncio.to_thread(
        _run_in_fresh_loop, lambda: _call(title, start, end, attendees, meetings_dir)
    )
