"""A tiny MCP server with one tool, `create_meeting`, that writes an .ics file.

Run over stdio: `python -m mcp_calendar.server`. Swapping in a real Google Calendar MCP server
is the production path; the app only depends on the tool name and its arguments.
"""

import os
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path

from mcp.server.mcpserver import MCPServer

server = MCPServer("agent-handshake-calendar")


def _ics_time(ts: str) -> str:
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(UTC)
    return dt.strftime("%Y%m%dT%H%M%SZ")


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def build_ics(title: str, start: str, end: str, attendees: list[str], uid: str) -> str:
    now = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//agent-handshake//mcp-calendar//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:REQUEST",
        "BEGIN:VEVENT",
        f"UID:{uid}@agent-handshake",
        f"DTSTAMP:{now}",
        f"DTSTART:{_ics_time(start)}",
        f"DTEND:{_ics_time(end)}",
        f"SUMMARY:{_escape(title)}",
    ]
    lines += [f"ATTENDEE;RSVP=TRUE:mailto:{a}" for a in attendees]
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(lines) + "\r\n"


def write_meeting(title: str, start: str, end: str, attendees: list[str]) -> str:
    out_dir = Path(os.environ.get("MEETINGS_DIR", "meetings")).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    uid = str(uuid.uuid4())
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "meeting"
    path = out_dir / f"{slug}-{uid[:8]}.ics"
    path.write_text(build_ics(title, start, end, attendees, uid), encoding="utf-8", newline="")
    return str(path)


@server.tool()
def create_meeting(title: str, start: str, end: str, attendees: list[str]) -> str:
    """Create a calendar invite. start/end are ISO-8601 UTC times. Returns the .ics path."""
    return write_meeting(title, start, end, attendees)


if __name__ == "__main__":
    server.run("stdio")
