"""Human approval. Nothing is booked, and no private field is released, until both humans
approve."""

from sqlalchemy import select

from app.memory import apply_decision
from app.models import Agent, Approval, Meeting, Negotiation, utcnow


class ApprovalError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


async def create_pending(session, neg: Negotiation) -> None:
    for agent_id in (neg.agent_a, neg.agent_b):
        session.add(Approval(negotiation_id=neg.id, agent_id=agent_id, decision="pending"))


async def get_approvals(session, negotiation_id: str) -> list[Approval]:
    rows = await session.execute(select(Approval).where(Approval.negotiation_id == negotiation_id))
    return list(rows.scalars())


async def decide(
    session_factory, bus, settings, negotiation_id: str, agent_id: str, approve: bool, calendar=None
) -> dict:
    if calendar is None:
        from mcp_calendar.client import create_meeting as calendar

    async with session_factory() as session:
        neg = await session.get(Negotiation, negotiation_id)
        if neg is None:
            raise ApprovalError(404, "negotiation not found")
        if agent_id not in (neg.agent_a, neg.agent_b):
            raise ApprovalError(403, "agent is not part of this negotiation")
        if neg.state != "awaiting_approval":
            raise ApprovalError(409, f"negotiation is {neg.state}, not awaiting approval")
        approvals = {ap.agent_id: ap for ap in await get_approvals(session, negotiation_id)}
        mine = approvals[agent_id]
        if mine.decision != "pending":
            raise ApprovalError(409, f"already decided: {mine.decision}")

        me = await session.get(Agent, agent_id)
        other = await session.get(Agent, neg.agent_b if agent_id == neg.agent_a else neg.agent_a)
        mine.decision = "approve" if approve else "reject"
        mine.decided_at = utcnow()
        apply_decision(me, other, approve)  # memory update

        if not approve:
            neg.state = "rejected"
            await session.commit()
            await bus.publish(
                "proposal_rejected",
                {"negotiation_id": negotiation_id, "by": agent_id, "by_name": me.owner_name},
            )
            return {"state": neg.state}

        if not all(ap.decision == "approve" for ap in approvals.values()):
            await session.commit()
            return {
                "state": neg.state,
                "waiting_for": [aid for aid, ap in approvals.items() if ap.decision == "pending"],
            }

        # Both approved: release mutual_opt_in fields, then book through MCP.
        a = me if me.id == neg.agent_a else other
        b = other if a is me else me
        neg.released = {
            a.id: {"owner_name": b.owner_name, "contact_email": b.contact_email},
            b.id: {"owner_name": a.owner_name, "contact_email": a.contact_email},
        }
        start, end = neg.agreed_slot.split("/")
        title = f"{a.owner_name} x {b.owner_name} (Agent Handshake)"
        attendees = [e for e in (a.contact_email, b.contact_email) if e]
        ics_path = await calendar(title, start, end, attendees, settings.meetings_dir)
        meeting = Meeting(negotiation_id=neg.id, start=start, end=end, ics_path=ics_path)
        session.add(meeting)
        neg.state = "booked"
        await session.commit()
        await bus.publish(
            "meeting_booked",
            {
                "negotiation_id": negotiation_id,
                "start": start,
                "end": end,
                "ics_path": ics_path,
                "names": [a.owner_name, b.owner_name],
            },
        )
        return {"state": neg.state, "ics_path": ics_path}
