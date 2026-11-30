// All job text is inserted with textContent, never as HTML, because it can contain
// words written by a vendor or a model. The passphrase is never kept in a variable
// longer than the request, and never stored.
"use strict";

const $ = (id) => document.getElementById(id);
let activeJob = new URLSearchParams(location.search).get("job");
let composingNew = false;
let amber = false;
let busy = false;
let view = null;
const drawn = { turns: "", requests: "", overview: "", jobs: "" };
// The approver NAME only, kept in this browser for convenience. Never the passphrase.
let approver = "priya.manager";
try { approver = localStorage.getItem("approver") || approver; } catch (error) { /* private window */ }

const SUGGESTIONS = [
  ["Order the switchgear", "Get the 480 V switchgear (SWGR-480V) ordered from quote Q-12 and keep its delivery on track for energization."],
  ["Chase late submittals", "Chase every submittal more than a week late, update the log as vendors reply, and tell me which ones put the schedule at risk."],
  ["Report schedule risk", "Which pending submittals put the schedule at risk? Report only and do not contact anyone."],
];

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

const words = (text) => String(text).replaceAll("_", " ");
const statusWords = (status) => (status === "incomplete" ? "not fully carried out" : words(status));

function items(rows) {
  const list = el("ul");
  list.append(...rows.map(([main, small, tone]) => {
    const row = el("li", main, tone || "");
    if (small) row.append(el("small", small));
    return row;
  }));
  return list;
}

function card(title, note, body, open, extra) {
  const node = el("details", null, "card " + (extra || ""));
  node.open = Boolean(open);
  const head = el("summary");
  head.append(el("b", title), el("span", note));
  node.append(head, ...body);
  return node;
}

// ---- inline cards, drawn from what the server built from the agent's records ----
const CARDS = {
  plan: (c) => card("Plan", `${c.steps.length} step(s)`,
    [items(c.steps.map((s) => [words(s.name), s.outcome]))], true),
  tools: (c) => card("Tool activity", `${c.items.reduce((n, i) => n + i.count, 0)} logged call(s)`,
    [items(c.items.map((i) => [i.name, `${i.count} time(s)`]))]),
  activity: (c) => card("Progress", `${c.items.length} update(s)`,
    [items(c.items.map((i) => [i.title, `${i.detail} (${i.day})`, i.tone]))],
    c.items.some((i) => i.tone === "bad") || c.items.length <= 5),
  risk: (c) => {
    const impact = c.impact;
    let note = `${c.findings.length} finding(s)`;
    if (impact && impact.days_late !== null) {
      const cost = impact.cost ? `, sample cost ${impact.cost.currency} ${impact.cost.amount}` : ", cost unknown";
      note = `${impact.days_late} day(s) late${cost}`;
    }
    const rows = [...c.findings.map((f) => [f, "", / at risk | [1-9]\d* days late/.test(f) ? "warn" : ""]),
      ...c.unclear.map((u) => ["Not confirmed: " + u, "", "warn"])];
    return card("Risk and project impact", note, [items(rows)], false, "risk-card");
  },
  evidence: (c) => card("Evidence", `${Math.round(c.confidence * 100)}% of confidence checks passed`,
    [items(c.items.map((i) => [i.claim, i.from.join(" • ")]))]),
  summary: (c) => {
    const body = [];
    const group = (label, rows, tone) => {
      if (rows.length) body.push(el("h4", label), items(rows.map((r) => [r, "", tone])));
    };
    group("Completed and verified", c.verified, "good");
    group("Pending", c.pending, "warn");
    group("Rejected by a person, not carried out", c.rejected || [], "bad");
    group("Needs a person", c.problems, "bad");
    if (!body.length) body.push(el("p", "No actions. This job only needed analysis.", "muted"));
    const refused = (c.rejected || []).length;
    const titles = { done: "Final summary", incomplete: "Final summary: not fully carried out" };
    return card(titles[c.status] || "Summary so far",
      `${c.verified.length} verified · ${c.pending.length} pending · ` +
      (refused ? `${refused} rejected · ` : "") + `${c.problems.length} to check`,
      body, true, "summary-card");
  },
};

function message(turn) {
  const node = el("div", null, "msg " + turn.role);
  const text = el("div", null, "text");
  text.append(...turn.lines.map((line) => el("p", line)));
  node.append(text, ...turn.cards.filter((c) => CARDS[c.type]).map((c) => CARDS[c.type](c)));
  return node;
}

// Only messages that changed are redrawn, so a card the person opened stays open.
// Returns where reading should start: the newest question, else the first new message.
function renderTurns(turns) {
  const list = $("messages");
  list.querySelectorAll(".temp").forEach((node) => node.remove());
  let firstNew = null, lastQuestion = null;
  turns.forEach((turn, i) => {
    const signature = JSON.stringify(turn);
    const old = list.children[i];
    if (old && old.dataset.signature === signature) return;
    const node = message(turn);
    node.dataset.signature = signature;
    if (old) old.replaceWith(node); else list.append(node);
    firstNew = firstNew || node;
    if (turn.role === "you") lastQuestion = node;
  });
  while (list.children.length > turns.length) list.lastElementChild.remove();
  return lastQuestion || firstNew;
}

// Puts a message at the top of the chat, so the reply is read from its start.
function readFrom(node) {
  const stream = $("stream");
  stream.scrollTop += node.getBoundingClientRect().top - stream.getBoundingClientRect().top - 12;
  showJump();
}

// A button that appears while approval requests are below what is on screen.
function showJump() {
  const first = $("requests").querySelector(".request");
  const count = $("requests").querySelectorAll(".request").length;
  const below = Boolean(first) &&
    first.getBoundingClientRect().top > $("stream").getBoundingClientRect().bottom - 60;
  $("jump").hidden = !below;
  if (below) $("jump").textContent = (count === 1 ? "1 approval waiting" : `${count} approvals waiting`) + " ↓";
}

// ---- approval requests ----------------------------------------------------------
function describe(action) {
  const p = action.payload;
  if (action.kind === "place_order") {
    return `Order ${p.quantity} x ${p.item} from ${p.vendor_id} for ${p.price.currency} ${p.price.amount}, quote ${p.quote_id}.`;
  }
  if (action.kind === "send_email") return `Email ${p.to}. Subject: ${p.subject}. Message: ${p.body}`;
  return `Update the log for ${p.item}: ` + Object.entries(p.changes).map(([k, v]) => `${words(k)} = ${v}`).join("; ");
}

function requestCard(item) {
  const box = el("div", null, "request enter");
  const head = el("div", null, "head");
  head.append(el("b", "Approval needed"), el("span", item.risk, "risk " + item.risk));
  box.append(head, el("p", describe(item)));
  if (item.why) box.append(el("p", "Why: " + item.why, "why"));
  if (view.price_change && item.kind === "place_order") box.append(el("p", view.price_change, "why"));
  if (item.days_waiting) box.append(el("p", `Waiting ${item.days_waiting} simulated day(s).`, "why"));
  if (!amber) {
    box.append(el("p", "This view is read-only.", "why"));
    return box;
  }
  const form = el("form", null, "decide");
  const name = el("input");
  name.value = approver;
  name.className = "approver";
  name.oninput = () => {
    approver = name.value;
    document.querySelectorAll("input.approver").forEach((other) => { if (other !== name) other.value = name.value; });
  };
  name.setAttribute("aria-label", "Your approver name");
  const secret = el("input");
  secret.type = "password";
  secret.placeholder = "Your passphrase";
  secret.autocomplete = "off";
  secret.setAttribute("aria-label", "Your passphrase");
  const approve = el("button", "Approve", "button primary small");
  const reject = el("button", "Reject", "button outline small");
  approve.type = reject.type = "button";
  const outcome = el("p", "", "outcome");
  const decide = async (decision) => {
    if (!name.value.trim() || !secret.value) { outcome.textContent = "Enter your name and passphrase."; return; }
    const body = { job_id: view.job_id, key: item.key, decision, shown_hash: item.hash,
      name: name.value.trim(), passphrase: secret.value };
    secret.value = "";
    approve.disabled = reject.disabled = true;
    try {
      const result = await post("/api/decide", body);
      outcome.textContent = result.message;
      if (result.ok) {
        try { localStorage.setItem("approver", body.name); } catch (error) { /* private window */ }
        drawn.requests = "";
        await refresh();
        return;
      }
    } catch (error) {
      outcome.textContent = "The decision did not go through.";
    }
    approve.disabled = reject.disabled = false;
  };
  approve.onclick = () => decide("approve");
  reject.onclick = () => decide("reject");
  form.onsubmit = (event) => event.preventDefault(); // Enter never approves by accident
  form.append(name, secret, approve, reject);
  box.append(form, outcome);
  return box;
}

function drawRequests() {
  const waiting = view && view.ready ? view.pending.filter((p) => p.status === "proposed") : [];
  const quotes = view && view.ready ? view.attention.filter((a) => /received quote/i.test(a)) : [];
  const signature = JSON.stringify([amber, view && view.job_id, waiting.map((w) => [w.key, w.hash]), quotes]);
  if (signature === drawn.requests) return; // never wipe a passphrase being typed
  drawn.requests = signature;
  const wanted = new Map(waiting.map((item) => [JSON.stringify([view.job_id, item]), item]));
  const box = $("requests");
  [...box.children].forEach((node) => { if (!wanted.has(node.dataset.signature)) node.remove(); });
  const present = new Set([...box.children].map((node) => node.dataset.signature));
  wanted.forEach((item, key) => {
    if (present.has(key)) return;
    const node = requestCard(item);
    node.dataset.signature = key;
    box.append(node);
  });
  if (quotes.length && amber) {
    const note = el("div", null, "notice");
    note.append(el("p", "A received quote is holding the order. Accepting or dismissing a quote is still done in PowerShell:"),
      el("code", `cd "${view.project_dir}"; python -m entry.cli --data "${view.data_dir}" pending`));
    box.append(note);
  }
  showJump();
}

// ---- contextual job overview ----------------------------------------------------
const STATE_NAMES = { verified: "Done and checked", executed: "Done, not checked", proposed: "Waiting for approval",
  approved: "Approved, not run", verification_failed: "Failed the check", failed: "Failed", unknown: "Outcome unknown",
  executing: "In progress", rejected: "Rejected", superseded: "No longer needed" };

function jobTitle(s) {
  if (s.actions.some((a) => a.kind === "place_order")) return "Order " + s.actions.find((a) => a.kind === "place_order").item;
  const parts = s.goal.split(/\s+/);
  return parts.slice(0, 7).join(" ") + (parts.length > 7 ? "…" : "");
}

function fill(id, rows, empty) {
  $(id).replaceChildren(...rows.map(([main, small]) => {
    const row = el("li", main);
    if (small) row.append(el("small", small));
    return row;
  }));
  if (!rows.length) $(id).append(el("li", empty, "muted"));
}

function drawOverview() {
  const ready = view && view.ready;
  $("overview-body").hidden = !ready;
  if (!ready) {
    $("headline").textContent = "No job selected";
    $("goal").textContent = "Start a chat to create one.";
    $("title").textContent = "New chat";
    return;
  }
  const actions = view.actions.filter((a) => a.status !== "superseded");
  const waiting = view.pending.filter((p) => p.status === "proposed").length;
  const stuck = actions.filter((a) => ["verification_failed", "failed", "unknown"].includes(a.status)).length;
  $("headline").textContent = jobTitle(view);
  $("title").textContent = view.goal;
  $("goal").textContent = view.goal;
  $("status").textContent = statusWords(view.status);
  $("confidence").textContent = Math.round(view.confidence * 100) + "%";
  $("needs-count").textContent = waiting + stuck + view.attention.length;
  $("date").textContent = view.sim_date;
  $("stages").replaceChildren(...view.stages.map((s) => {
    const row = el("li", null, "stage " + s.state);
    row.append(el("b", s.name), el("small", s.note));
    return row;
  }));
  fill("plan", view.plan.map((p) => [words(p.operation), p.outcome]), "No plan yet.");
  fill("points", view.feed.map((f) => [f.title, `${f.day} · ${f.detail}`]), "Nothing yet.");
  const passed = view.done_criteria.filter((c) => c.passed).length;
  $("saved").textContent = `${view.log_entries} log entries. ${actions.length} action(s) in the ledger. ` +
    `${view.recovered} found already done after a restart. ${passed} of ${view.done_criteria.length} completion checks passed.`;
  fill("ledger", view.actions.map((a) => [`${words(a.kind)} · ${a.item}`,
    `${STATE_NAMES[a.status] || a.status} · ID ${a.key.slice(0, 10)}${a.receipt ? " · " + a.receipt : ""}`]), "No actions.");
  const u = view.usage;
  $("usage").textContent = u.models.includes("scripted") ? "Scripted replies; no AI calls."
    : `${u.models.join(", ") || "No model call yet"}. ${u.calls} call(s), ${u.tokens} tokens, ${u.seconds} s waiting for the AI.`;
  const query = "?job=" + encodeURIComponent(view.job_id);
  $("get-json").href = "/output/report.json" + query;
  $("get-text").href = "/output/report.md" + query;
}

// ---- talking to the server ------------------------------------------------------
async function post(path, body) {
  const reply = await fetch(path, { method: "POST", body: JSON.stringify(body),
    headers: { "Content-Type": "application/json", "X-Amber": "1" } });
  if (!reply.ok) throw new Error("refused");
  return reply.json();
}

function selectJob(jobId) {
  activeJob = jobId;
  composingNew = jobId === null;
  view = null;
  drawn.turns = drawn.requests = drawn.overview = drawn.jobs = "";
  history.replaceState(null, "", jobId ? "?job=" + encodeURIComponent(jobId) : location.pathname);
  $("messages").replaceChildren();
  $("requests").replaceChildren();
  $("ask").placeholder = jobId ? "Ask a follow-up, or say continue…" : "Describe a job…";
  $("vendor").hidden = true;
  drawOverview();
  refresh();
}

async function refreshJobs() {
  const data = await (await fetch("/api/jobs", { cache: "no-store" })).json();
  const signature = JSON.stringify([data.jobs, activeJob]);
  if (signature === drawn.jobs) return;
  drawn.jobs = signature;
  $("history").replaceChildren(...data.jobs.map((job) => {
    const row = el("li");
    const button = el("button", job.goal, job.job_id === activeJob ? "active" : "");
    button.type = "button";
    button.title = job.goal;
    button.onclick = () => selectJob(job.job_id);
    row.append(button);
    return row;
  }));
  if (!data.jobs.length) $("history").append(el("li", "No chats yet.", "fine"));
}

async function refresh() {
  if (composingNew) {
    $("welcome").hidden = $("messages").childElementCount > 0;
    $("quick").hidden = true;
    return;
  }
  const asked = activeJob;
  const query = asked ? "?job=" + encodeURIComponent(asked) : "";
  const data = await (await fetch("/api/chat" + query, { cache: "no-store" })).json();
  if (asked !== activeJob || composingNew || busy) return; // the person moved on
  view = data.view;
  if (view.ready && !activeJob) activeJob = view.job_id;
  $("welcome").hidden = data.turns.length > 0;
  $("quick").hidden = !(amber && view.ready);
  if (view.ready) $("ask").placeholder = "Ask a follow-up, or say continue…";
  const signature = JSON.stringify(data.turns);
  let start = null;
  if (signature !== drawn.turns) {
    drawn.turns = signature;
    start = renderTurns(data.turns);
  }
  drawRequests();
  if (start) readFrom(start);
  const overview = JSON.stringify(view);
  if (overview !== drawn.overview) { drawn.overview = overview; drawOverview(); }
}

async function act(path, body, mine) {
  if (busy) return;
  busy = true;
  $("send").disabled = true;
  $("welcome").hidden = true;
  if (mine) {
    const sent = message({ role: "you", lines: [mine], cards: [] });
    sent.classList.add("temp");
    $("messages").append(sent);
  }
  const waiting = message({ role: "amber", lines: ["Working on it…"], cards: [] });
  waiting.classList.add("thinking", "temp");
  $("messages").append(waiting);
  readFrom(mine ? waiting.previousElementSibling : waiting);
  try {
    const data = await post(path, body);
    busy = false;
    if (data.error) throw new Error(data.error);
    if (data.job_id && data.job_id !== activeJob) selectJob(data.job_id);
    else { drawn.turns = ""; await refresh(); }
    await refreshJobs();
  } catch (error) {
    waiting.classList.remove("thinking");
    waiting.querySelector(".text").replaceChildren(el("p", error.message === "refused"
      ? "That request was refused." : error.message || "The request did not go through."));
  }
  busy = false;
  $("send").disabled = false;
}

function send(text) {
  const job = composingNew ? null : activeJob;
  act("/api/chat/send", { job_id: job, message: text }, text);
}

async function poll() {
  try {
    if (!busy) { await refresh(); await refreshJobs(); }
    $("live").textContent = "Connected";
    $("live").classList.add("on");
  } catch (error) {
    $("live").textContent = "Disconnected";
    $("live").classList.remove("on");
  }
  setTimeout(poll, 2000);
}

async function start() {
  try { amber = (await (await fetch("/api/mode", { cache: "no-store" })).json()).amber; } catch (error) { amber = false; }
  $("composer").hidden = $("new-chat").hidden = !amber;
  $("readonly").hidden = amber;
  $("suggestions").replaceChildren(...SUGGESTIONS.map(([label, text]) => {
    const chip = el("button", label, "button small");
    chip.type = "button";
    chip.hidden = !amber;
    chip.onclick = () => { composingNew = true; $("ask").value = text; $("ask").focus(); };
    return chip;
  }));
  $("new-chat").onclick = () => selectJob(null);
  $("stream").onscroll = showJump;
  window.onresize = showJump;
  $("jump").onclick = () => {
    const first = $("requests").querySelector(".request");
    if (first) readFrom(first);
  };
  $("toggle-overview").onclick = () => $("overview").classList.toggle("open");
  $("prompt").onsubmit = (event) => {
    event.preventDefault();
    const text = $("ask").value.trim();
    if (text.length < 2 || busy) return;
    $("ask").value = "";
    send(text);
  };
  $("continue").onclick = () => send("continue");
  $("next-day").onclick = () => send("next day");
  document.querySelectorAll("[data-ask]").forEach((b) => { b.onclick = () => send(b.dataset.ask); });
  $("vendor-toggle").onclick = () => { $("vendor").hidden = !$("vendor").hidden; };
  $("vendor").onsubmit = (event) => {
    event.preventDefault();
    const sender = $("vendor-from").value.trim(), text = $("vendor-text").value.trim();
    if (!sender || !text || busy) return;
    $("vendor").hidden = true;
    $("vendor-text").value = "";
    act("/api/chat/vendor-reply", { job_id: activeJob, sender, text }, `Vendor reply from ${sender}: ${text}`);
  };
  poll();
}

start();
