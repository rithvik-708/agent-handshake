"""FastAPI app: REST routes, the live WebSocket feed and the static demo UI."""

import hmac
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select

from app import approval, matching
from app.config import Settings, get_settings
from app.db import create_tables, make_engine, make_session_factory
from app.embeddings import make_embedder
from app.events import EventBus
from app.llm.client import make_llm_client
from app.metrics import compute_metrics
from app.models import Agent, Meeting, Message, Negotiation
from app.negotiation.engine import Engine
from app.safety import check_and_log_outreach
from app.schemas import Decision, StartNegotiation, public_view
from app.seeding import agent_count, seed

STATIC = Path(__file__).resolve().parent.parent / "static"
log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, llm=None, calendar=None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = make_engine(settings.database_url)
        sf = make_session_factory(engine)
        if settings.auto_create_tables:
            await create_tables(engine)
        if settings.auto_seed:
            async with sf() as s:
                if await agent_count(s) == 0:
                    await seed(s, make_embedder(settings.embed_mode), settings.founders_path)
        app.state.settings = settings
        app.state.sf = sf
        app.state.bus = EventBus(sf)
        app.state.llm = llm or make_llm_client(settings)
        app.state.calendar = calendar
        app.state.score_cache = {}
        app.state.engine = Engine(sf, app.state.llm, app.state.bus, settings)
        yield
        await engine.dispose()

    app = FastAPI(title="Agent Handshake", version="0.1.0", lifespan=lifespan)

    def st(request: Request):
        return request.app.state

    def require_token(request: Request) -> None:
        """When ACCESS_TOKEN is set, mutating endpoints need it; otherwise they stay open."""
        expected = request.app.state.settings.access_token
        if not expected:
            return
        given = request.headers.get("x-access-token") or ""
        auth = request.headers.get("authorization") or ""
        if not given and auth.lower().startswith("bearer "):
            given = auth[7:].strip()
        if not hmac.compare_digest(given.encode(), expected.encode()):
            raise HTTPException(401, "missing or invalid access token")

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.get("/agents")
    async def list_agents(request: Request):
        async with st(request).sf() as s:
            rows = (await s.execute(select(Agent).order_by(Agent.owner_name))).scalars().all()
            return [public_view(a) for a in rows]

    @app.get("/agents/{agent_id}/matches")
    async def get_matches(agent_id: str, request: Request):
        state = st(request)
        async with state.sf() as s:
            agent = await s.get(Agent, agent_id)
            if agent is None:
                raise HTTPException(404, "agent not found")
            results = await matching.find_matches(s, agent, state.llm, cache=state.score_cache)
        await state.bus.publish(
            "match_found",
            {
                "agent_id": agent_id,
                "owner_name": agent.owner_name,
                "matches": [
                    {"agent_id": r.agent["id"], "owner_name": r.agent["owner_name"], "score": r.score}
                    for r in results
                ],
            },
        )
        return [r.model_dump() for r in results]

    @app.post("/negotiations", dependencies=[Depends(require_token)])
    async def start_negotiation(body: StartNegotiation, request: Request, bg: BackgroundTasks):
        state = st(request)
        if body.agent_a == body.agent_b:
            raise HTTPException(400, "an agent cannot negotiate with itself")
        async with state.sf() as s:
            a, b = await s.get(Agent, body.agent_a), await s.get(Agent, body.agent_b)
            if a is None or b is None:
                raise HTTPException(404, "agent not found")
            if not await check_and_log_outreach(s, a.id, b.id, state.settings.rate_limit_per_hour):
                await state.bus.publish(
                    "rate_limited",
                    {
                        "agent_id": a.id,
                        "owner_name": a.owner_name,
                        "limit_per_hour": state.settings.rate_limit_per_hour,
                    },
                )
                return JSONResponse(
                    status_code=429,
                    content={
                        "detail": f"rate limit: at most "
                        f"{state.settings.rate_limit_per_hour} negotiations per hour"
                    },
                )
            neg = Negotiation(agent_a=a.id, agent_b=b.id)
            s.add(neg)
            await s.commit()
            neg_id = neg.id
        bg.add_task(state.engine.run, neg_id)
        return {"negotiation_id": neg_id, "state": "running"}

    @app.get("/negotiations/{negotiation_id}")
    async def get_negotiation(negotiation_id: str, request: Request):
        async with st(request).sf() as s:
            neg = await s.get(Negotiation, negotiation_id)
            if neg is None:
                raise HTTPException(404, "negotiation not found")
            msgs = (
                (
                    await s.execute(
                        select(Message).where(Message.negotiation_id == negotiation_id).order_by(Message.turn)
                    )
                )
                .scalars()
                .all()
            )
            approvals = await approval.get_approvals(s, negotiation_id)
            meeting = (
                await s.execute(select(Meeting).where(Meeting.negotiation_id == negotiation_id))
            ).scalar_one_or_none()
            a, b = await s.get(Agent, neg.agent_a), await s.get(Agent, neg.agent_b)
            return {
                "id": neg.id,
                "agent_a": neg.agent_a,
                "agent_b": neg.agent_b,
                "names": {a.id: a.owner_name, b.id: b.owner_name},
                "state": neg.state,
                "outcome": neg.outcome,
                "turn_count": neg.turn_count,
                "tokens_used": neg.tokens_used,
                "agreed_slot": neg.agreed_slot,
                "started_at": neg.started_at.isoformat() + "Z",
                "ended_at": neg.ended_at.isoformat() + "Z" if neg.ended_at else None,
                "transcript": [
                    {
                        "turn": m.turn,
                        "sender": m.sender,
                        "type": m.type,
                        "body": m.payload.get("body"),
                        "proposed_slots": m.payload.get("proposed_slots", []),
                        "flagged": m.flagged,
                        "flag_reason": m.flag_reason,
                    }
                    for m in msgs
                ],
                "approvals": {ap.agent_id: ap.decision for ap in approvals},
                "meeting": (
                    {"start": meeting.start, "end": meeting.end, "ics_path": meeting.ics_path}
                    if meeting
                    else None
                ),
                # mutual_opt_in fields appear only after both humans approved.
                "released": neg.released if neg.state == "booked" else None,
            }

    async def _decide(negotiation_id: str, body: Decision, request: Request, approve: bool):
        state = st(request)
        try:
            return await approval.decide(
                state.sf,
                state.bus,
                state.settings,
                negotiation_id,
                body.agent_id,
                approve,
                calendar=state.calendar,
            )
        except approval.ApprovalError as exc:
            raise HTTPException(exc.status, exc.detail) from exc

    @app.post("/negotiations/{negotiation_id}/approve", dependencies=[Depends(require_token)])
    async def approve(negotiation_id: str, body: Decision, request: Request):
        return await _decide(negotiation_id, body, request, True)

    @app.post("/negotiations/{negotiation_id}/reject", dependencies=[Depends(require_token)])
    async def reject(negotiation_id: str, body: Decision, request: Request):
        return await _decide(negotiation_id, body, request, False)

    @app.post("/demo/reset", dependencies=[Depends(require_token)])
    async def reset_demo(request: Request):
        """Reload the demo founders and wipe negotiations, meetings, events and learned
        preferences. The demo has only two two-sided pairs and negotiated pairs drop out of
        each other's matches, so a shared deployment needs a way back to a clean state."""
        state = st(request)
        async with state.sf() as s:
            n = await seed(s, make_embedder(state.settings.embed_mode), state.settings.founders_path)
        state.score_cache.clear()
        await state.bus.publish("demo_reset", {"agents": n})
        return {"ok": True, "agents": n}

    @app.get("/metrics")
    async def metrics(request: Request):
        async with st(request).sf() as s:
            return await compute_metrics(s)

    @app.get("/config")
    async def config(request: Request):
        s = st(request).settings
        return {
            "llm_mode": s.llm_mode,
            "embed_mode": s.embed_mode,
            "max_turns": s.max_turns,
            "rate_limit_per_hour": s.rate_limit_per_hour,
            "auth_required": bool(s.access_token),
        }

    @app.websocket("/ws/feed")
    async def feed(ws: WebSocket):
        bus: EventBus = ws.app.state.bus
        q = bus.subscribe()  # subscribe before accepting so no event is missed
        await ws.accept()
        try:
            for ev in reversed(await bus.recent()):
                await ws.send_json(ev | {"replay": True})
            while True:
                await ws.send_json(await q.get())
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            bus.unsubscribe(q)

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    return app


app = create_app()
