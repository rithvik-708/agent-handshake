// Agent Handshake demo UI. Vanilla JS, no build step.
// All text from agents is untrusted, so it is always escaped before rendering.

const $ = (sel) => document.querySelector(sel);
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

const state = { agents: [], byId: {}, current: null, negotiation: null };

// Optional access token: open the page once as /?token=..., it is kept in localStorage and
// sent with every request. The token is removed from the address bar right away.
const TOKEN_KEY = "handshake_access_token";
(() => {
  const url = new URL(window.location.href);
  const t = url.searchParams.get("token");
  if (t !== null) {
    if (t) localStorage.setItem(TOKEN_KEY, t);
    else localStorage.removeItem(TOKEN_KEY);
    url.searchParams.delete("token");
    window.history.replaceState(null, "", url.pathname + url.search + url.hash);
  }
})();

function authHeaders() {
  const t = localStorage.getItem(TOKEN_KEY);
  return t ? { "X-Access-Token": t } : {};
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...authHeaders() },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401) {
    throw Object.assign(new Error("Access token required: open this page as /?token=YOUR_TOKEN"), { status: 401 });
  }
  if (!res.ok) throw Object.assign(new Error(data.detail || res.statusText), { status: res.status });
  return data;
}

// ---- left: founders and matches -------------------------------------------------------------

async function loadAgents() {
  state.agents = await api("/agents");
  state.byId = Object.fromEntries(state.agents.map((a) => [a.id, a]));
  const sel = $("#founder");
  for (const a of state.agents) {
    const o = document.createElement("option");
    o.value = a.id;
    o.textContent = `${a.owner_name} · ${a.stage}`;
    sel.appendChild(o);
  }
  const cfg = await api("/config");
  $("#mode").textContent = `LLM: ${cfg.llm_mode} · embeddings: ${cfg.embed_mode}`;
}

function verifiedCount(a) {
  return (a.verified_signals || []).filter((s) => s.verified).length;
}

async function pickFounder(id) {
  state.current = id;
  const a = state.byId[id];
  if (!a) return;
  $("#founder-card").innerHTML = `
    <b>${esc(a.owner_name)}</b> · ${esc(a.stage)} · ${esc(a.timezone)}<br>
    <span class="muted">${esc(a.headline)}</span>
    <div class="tags">Offers: ${esc(a.offers.join(", "))}</div>
    <div class="tags">Asks: ${esc(a.asks.join(", "))}</div>`;
  $("#matches").innerHTML = `<p class="muted">Scoring candidates…</p>`;
  try {
    const matches = await api(`/agents/${id}/matches`);
    renderMatches(matches);
  } catch (e) {
    $("#matches").innerHTML = `<p class="error">${esc(e.message)}</p>`;
  }
}

function bar(label, value, max, cls = "") {
  const pct = Math.max(0, Math.min(100, (value / max) * 100));
  return `<span>${label}</span><div class="bar ${cls}"><span style="width:${pct}%"></span></div><span>${value}</span>`;
}

function renderMatches(matches) {
  if (!matches.length) {
    $("#matches").innerHTML = `<p class="muted">No candidates left (already negotiated with everyone that passes the filters).</p>`;
    return;
  }
  $("#matches").innerHTML = matches
    .map(
      (m) => `
    <div class="card match">
      <div class="top">
        <div><div class="name">${esc(m.agent.owner_name)}</div>
        <div class="headline">${esc(m.agent.headline)}</div></div>
        <button data-neg="${esc(m.agent.id)}">Negotiate</button>
      </div>
      <div class="reason">${esc(m.reason)}</div>
      <div class="bars">
        ${bar("A needs B", m.a_needs_b, 10)}
        ${bar("B needs A", m.b_needs_a, 10)}
        ${bar("Final", m.score, 10 * 1.3 * 1.5, "final")}
      </div>
      <div class="tags">min(${m.a_needs_b}, ${m.b_needs_a}) × evidence ${m.evidence_weight} × preference ${m.preference_weight} · ${verifiedCount(m.agent)} verified signal(s)</div>
    </div>`,
    )
    .join("");
  for (const btn of document.querySelectorAll("[data-neg]")) {
    btn.onclick = () => startNegotiation(state.current, btn.dataset.neg);
  }
}

// ---- middle: negotiation ---------------------------------------------------------------------

async function startNegotiation(a, b) {
  $("#transcript").innerHTML = "";
  $("#approval").innerHTML = "";
  const names = `${state.byId[a].owner_name} ↔ ${state.byId[b].owner_name}`;
  $("#neg-header").innerHTML = `<b>${esc(names)}</b> <span class="muted">starting…</span>`;
  try {
    const res = await api("/negotiations", { method: "POST", body: { agent_a: a, agent_b: b } });
    state.negotiation = { id: res.negotiation_id, a, b, seen: new Set() };
    $("#neg-header").innerHTML = `<b>${esc(names)}</b> <span class="muted">· ${esc(res.negotiation_id.slice(0, 8))}</span>`;
    // Catch up on anything that arrived before we knew the id.
    setTimeout(refreshNegotiation, 300);
  } catch (e) {
    $("#neg-header").innerHTML = `<b>${esc(names)}</b>`;
    $("#transcript").innerHTML = `<div class="blocked">${e.status === 429 ? "Rate limited: " : ""}${esc(e.message)}</div>`;
  }
}

function renderMessage(m) {
  const neg = state.negotiation;
  if (!neg || neg.seen.has(m.turn)) return;
  neg.seen.add(m.turn);
  const name = state.byId[m.sender]?.owner_name || m.sender_name || "agent";
  const el = document.createElement("div");
  if (m.flagged) {
    el.className = "blocked";
    el.innerHTML = `<b>Blocked: ${esc(m.flag_reason)}</b>
      <div class="meta">${esc(name)}'s agent · turn ${m.turn} · ${esc(m.type)} · never delivered to the other agent</div>
      <div class="quote">“${esc(m.body)}”</div>`;
  } else {
    el.className = "bubble " + (m.sender === neg.a ? "a" : "b");
    const slots = (m.proposed_slots || []).length ? `<div class="slots">Slot: ${esc(m.proposed_slots.join(", "))}</div>` : "";
    el.innerHTML = `<div class="meta"><span class="type">${esc(m.type)}</span>${esc(name)}'s agent · turn ${m.turn}</div>${esc(m.body)}${slots}`;
  }
  insertSorted(el, m.turn);
}

function insertSorted(el, turn) {
  el.dataset.turn = turn;
  const box = $("#transcript");
  const after = [...box.children].find((c) => Number(c.dataset.turn) > turn);
  after ? box.insertBefore(el, after) : box.appendChild(el);
}

function renderOutcome(outcome, detail) {
  if ($("#transcript .outcome")) return;
  const el = document.createElement("div");
  el.className = `outcome ${outcome}`;
  const label = { accept: "Agents agreed. Waiting for both humans.", decline: "Declined", turn_limit: "Ended: turn limit", protocol_error: "Ended: protocol error", safety_block: "Ended: safety block" }[outcome] || outcome;
  el.textContent = label + (detail && outcome !== "accept" ? ` (${detail})` : "");
  insertSorted(el, 999);
}

async function refreshNegotiation() {
  const neg = state.negotiation;
  if (!neg) return;
  const n = await api(`/negotiations/${neg.id}`);
  for (const m of n.transcript) renderMessage(m);
  if (n.outcome) renderOutcome(n.outcome);
  renderApproval(n);
}

function renderApproval(n) {
  const box = $("#approval");
  if (n.state === "booked") {
    const r = n.released || {};
    box.innerHTML = `<div class="card booked"><b>Meeting booked</b> ${esc(n.meeting.start)} → ${esc(n.meeting.end)}<br>
      <span class="muted">Invite: ${esc(n.meeting.ics_path)}</span><br>
      <span class="muted">Released after mutual approval:</span>
      ${Object.entries(r).map(([id, v]) => `<div class="tags">${esc(n.names[id])} now sees ${esc(v.owner_name)}: ${esc(v.contact_email)}</div>`).join("")}
    </div>`;
    return;
  }
  if (n.state === "rejected") {
    box.innerHTML = `<div class="card">Proposal rejected. Nothing was booked and no contact details were shared.</div>`;
    return;
  }
  if (n.state !== "awaiting_approval") { box.innerHTML = ""; return; }
  box.innerHTML = `<div class="card"><b>Proposal ready:</b> ${esc(n.agreed_slot)}<br>
    <span class="muted">Both humans must approve. Contact details stay hidden until then.</span>
    ${[n.agent_a, n.agent_b].map((id) => {
      const d = n.approvals[id];
      const btns = d === "pending"
        ? `<span><button class="ok" data-approve="${esc(id)}">Approve</button> <button class="secondary" data-reject="${esc(id)}">Reject</button></span>`
        : `<b>${esc(d)}</b>`;
      return `<div class="side"><span>${esc(n.names[id])}</span>${btns}</div>`;
    }).join("")}</div>`;
  for (const b of box.querySelectorAll("[data-approve]")) b.onclick = () => decide(n.id, b.dataset.approve, "approve");
  for (const b of box.querySelectorAll("[data-reject]")) b.onclick = () => decide(n.id, b.dataset.reject, "reject");
}

async function decide(id, agentId, action) {
  for (const b of document.querySelectorAll("#approval button")) b.disabled = true;
  try {
    await api(`/negotiations/${id}/${action}`, { method: "POST", body: { agent_id: agentId } });
  } catch (e) {
    alert(e.message);
  }
  await refreshNegotiation();
}

// ---- right: feed and metrics -----------------------------------------------------------------

function describe(ev) {
  const p = ev.payload || {};
  switch (ev.kind) {
    case "match_found": return `${p.owner_name}: top matches ${p.matches.map((m) => m.owner_name).join(", ") || "none"}`;
    case "negotiation_started": return `${p.names.join(" ↔ ")} started negotiating`;
    case "message": return p.flagged ? `${p.sender_name}: ${p.type} blocked` : `${p.sender_name}: ${p.type}`;
    case "negotiation_ended": return `${p.names.join(" ↔ ")}: ${p.outcome}${p.agreed_slot ? " @ " + p.agreed_slot : ""}`;
    case "proposal_ready": return `${p.names.join(" ↔ ")}: waiting for both humans`;
    case "meeting_booked": return `${p.names.join(" ↔ ")}: meeting booked ${p.start}`;
    case "proposal_rejected": return `${p.by_name} rejected the proposal`;
    case "safety_block": return `${p.sender_name}'s message blocked (${p.flag_reason})`;
    case "rate_limited": return `${p.owner_name} hit the limit of ${p.limit_per_hour} negotiations/hour`;
    case "demo_reset": return `Demo reset: ${p.agents} founders reloaded`;
    default: return JSON.stringify(p);
  }
}

function addFeed(ev) {
  const li = document.createElement("li");
  const t = new Date(ev.created_at).toLocaleTimeString();
  li.innerHTML = `<span class="t">${esc(t)}</span><span class="k ${esc(ev.kind)}">${esc(ev.kind.replace("_", " "))}</span>${esc(describe(ev))}`;
  $("#feed").prepend(li);
}

async function refreshMetrics() {
  const m = await api("/metrics");
  const fmt = (v, suffix = "") => (v === null || v === undefined ? "–" : v + suffix);
  $("#metrics").innerHTML = `
    <div><b>${fmt(m.acceptance_rate === null ? null : Math.round(m.acceptance_rate * 100), "%")}</b>acceptance rate</div>
    <div><b>${m.meetings_booked}</b>meetings booked</div>
    <div><b>${fmt(m.avg_tokens_per_successful_match)}</b>tokens / successful match</div>
    <div><b>${fmt(m.median_seconds_to_match, "s")}</b>median time to match</div>
    <div><b>${m.safety_blocks}</b>safety blocks</div>
    <div><b>${m.total_llm_tokens}</b>total LLM tokens</div>`;
}

let metricsTimer = null;
function connectFeed() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/feed`);
  ws.onmessage = (msg) => {
    const ev = JSON.parse(msg.data);
    addFeed(ev);
    if (ev.replay) return;
    const neg = state.negotiation;
    const p = ev.payload || {};
    if (neg && p.negotiation_id === neg.id) {
      if (ev.kind === "message") renderMessage(p);
      if (ev.kind === "negotiation_ended") renderOutcome(p.outcome, p.detail);
      if (["negotiation_ended", "proposal_ready", "meeting_booked", "proposal_rejected"].includes(ev.kind)) refreshNegotiation();
    }
    clearTimeout(metricsTimer);
    metricsTimer = setTimeout(refreshMetrics, 250);
  };
  ws.onclose = () => setTimeout(connectFeed, 1500);
}

// ---- wire up ---------------------------------------------------------------------------------

$("#founder").onchange = (e) => e.target.value && pickFounder(e.target.value);
$("#mallory").onclick = () => {
  const mallory = state.agents.find((a) => a.owner_name.startsWith("Mallory"));
  const target = state.byId[state.current] && state.current !== mallory.id
    ? state.current
    : state.agents.find((a) => a.owner_name.startsWith("Priya")).id;
  startNegotiation(mallory.id, target);
};

$("#reset").onclick = async () => {
  if (!confirm("Reset the demo for everyone using this link? All negotiations and meetings are cleared.")) return;
  try {
    await api("/demo/reset", { method: "POST" });
    location.reload();
  } catch (e) {
    alert(e.message);
  }
};

loadAgents().then(refreshMetrics);
connectFeed();
