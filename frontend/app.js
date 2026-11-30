// Frontend behaviour for the page. Plain JS, no framework.
// Every figure shown comes from the API (computed in Python); this file only displays it.
"use strict";

// Starting budget for a student in Milan (euros per month). Rough estimates; the user edits them.
const BUDGET_DEFAULTS = [
  ["Rent", "520"],          // a room in a shared flat
  ["Groceries", "250"],
  ["Eating out", "100"],
  ["Transport", "80"],      // monthly public transport pass
  ["Subscriptions", "60"],
  ["Shopping", "100"],
  ["Other", "200"],
];

const $ = (id) => document.getElementById(id);

function el(tag, props = {}, text = "") {
  const node = document.createElement(tag);
  Object.assign(node, props);
  if (text !== "") node.textContent = text; // textContent only: statement text is untrusted
  return node;
}

function euros(text) {
  // Display only, for text written by the AI: the currency code, before or after, becomes "12.50 €".
  return text
    .replace(/\bEUR\b\s?(-?\d(?:[\d.,]*\d)?)/g, "$1 \u20ac")
    .replace(/(\d)\s?EUR\b/g, "$1 \u20ac")
    .replace(/\bEUR\b/g, "\u20ac");
}

function setStatus(message, isError = false) {
  const status = $("status");
  status.textContent = message;
  status.classList.toggle("error", isError);
}

async function post(url, body) {
  return request(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

async function get(url) {
  return request(url, { method: "GET" });
}

async function request(url, options) {
  let response;
  try {
    response = await fetch(url, options);
  } catch (e) {
    throw new Error("Could not reach the server. Is it running?");
  }
  let data = null;
  try {
    data = await response.json();
  } catch (e) {
    /* not JSON */
  }
  if (!response.ok) {
    const detail = data && (data.error || (typeof data.detail === "string" ? data.detail : null));
    throw new Error(detail || `The server returned an error (${response.status}).`);
  }
  return data;
}

// ---- budget form -----------------------------------------------------------

function buildBudgetForm() {
  const box = $("budget-fields");
  for (const [category, value] of BUDGET_DEFAULTS) {
    const wrap = el("div");
    const id = "budget-" + category.replace(/\W+/g, "-");
    const label = el("label", { htmlFor: id }, category);
    const input = el("input", { id, type: "number", min: "0", step: "0.01", value, required: true });
    input.dataset.category = category;
    wrap.append(label, input);
    box.append(wrap);
  }
}

function readBudget() {
  const budget = {};
  for (const input of document.querySelectorAll("#budget-fields input")) {
    const value = input.value.trim();
    if (value === "") throw new Error(`Enter a budget for ${input.dataset.category} (0 if none).`);
    budget[input.dataset.category] = value; // sent as text; the server parses it exactly
  }
  return budget;
}

// ---- rendering -------------------------------------------------------------

function signed(value) {
  // Display only: show "+" in front of positive variances. No arithmetic.
  return value.startsWith("-") || value === "0.00" ? value : "+" + value;
}

function fmt2(value) {
  // Display only: pad an API amount to two decimals ("600" -> "600.00", "-40" -> "-40.00").
  // String work, no arithmetic; anything else (e.g. more than two decimals) is shown unchanged.
  const m = /^(-?\d+)(?:\.(\d+))?$/.exec(String(value));
  if (!m) return String(value);
  const decimals = m[2] || "";
  return decimals.length >= 2 ? m[0] : `${m[1]}.${decimals.padEnd(2, "0")}`;
}

// ---- chart: budget vs actual (plain SVG; the only maths is geometry) -------

const SVG_NS = "http://www.w3.org/2000/svg";
const CHART = { width: 420, left: 8, right: 396, rowHeight: 46, barY: 22, barHeight: 12, radius: 4,
                tickTop: 18, tickHeight: 20 };

function svgEl(tag, attrs = {}, text = "") {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
  if (text !== "") node.textContent = text;
  return node;
}

function chartNumber(text) {
  // For positions only: the labels always print the API's own strings.
  const n = Number(text);
  return Number.isFinite(n) && n > 0 ? n : 0;
}

function round2(n) {
  return Math.round(n * 100) / 100;
}

function barPath(x, y, w, h, radius) {
  // Square at the baseline (left), rounded at the data end (right).
  const r = Math.min(radius, w, h / 2);
  return `M${round2(x)} ${y}h${round2(w - r)}a${r} ${r} 0 0 1 ${r} ${r}v${h - 2 * r}` +
         `a${r} ${r} 0 0 1 ${-r} ${r}h${-round2(w - r)}z`;
}

function renderChart(rows) {
  const c = CHART;
  const plotWidth = c.right - c.left;
  const largest = Math.max(0, ...rows.flatMap((r) => [chartNumber(r.actual), chartNumber(r.budget)])) || 1;
  const xAt = (amount) => c.left + (plotWidth * chartNumber(amount)) / largest;
  const height = rows.length * c.rowHeight;

  const svg = svgEl("svg", {
    viewBox: `0 0 ${c.width} ${height}`,
    role: "img",
    "aria-label": "Bar chart of actual spending against budget for each category. The table above has the same figures.",
  });
  svg.append(svgEl("line", { class: "chart-baseline", x1: c.left, x2: c.left, y1: 0, y2: height }));

  rows.forEach((r, i) => {
    const y = i * c.rowHeight;
    const g = svgEl("g", { class: "chart-row" });
    g.append(svgEl("title", {},
      `${r.category}: actual ${fmt2(r.actual)}, budget ${fmt2(r.budget)}, variance ${signed(fmt2(r.variance))}, ` +
      (r.over_budget ? "over budget" : "within budget")));
    g.append(svgEl("rect", { class: "chart-hit", x: 0, y, width: c.width, height: c.rowHeight }));
    g.append(svgEl("text", { class: "chart-category", x: c.left, y: y + 14 }, r.category));
    const amounts = `${fmt2(r.actual)} / ${fmt2(r.budget)}` +
      (r.over_budget ? ` (${signed(fmt2(r.variance))} over)` : "");
    g.append(svgEl("text", { class: "chart-amounts", x: c.right, y: y + 14, "text-anchor": "end" }, amounts));

    const barWidth = xAt(r.actual) - c.left;
    if (barWidth > 0) {
      g.append(svgEl("path", {
        class: r.over_budget ? "bar-over" : "bar-under",
        d: barPath(c.left, y + c.barY, barWidth, c.barHeight, c.radius),
      }));
    }
    const tickX = round2(xAt(r.budget));
    const tick = { x1: tickX, x2: tickX, y1: y + c.tickTop, y2: y + c.tickTop + c.tickHeight };
    g.append(svgEl("line", { class: "tick-halo", ...tick }));
    g.append(svgEl("line", { class: "tick", ...tick }));
    svg.append(g);
  });
  $("chart").replaceChildren(svg);
}
// ---- end chart ---------------------------------------------------------------

function renderResults(data) {
  const rows = $("rows");
  rows.replaceChildren();
  for (const r of data.rows) {
    const tr = el("tr");
    if (r.over_budget) tr.classList.add("over");
    const variance = el("td", { className: "num variance" }, signed(fmt2(r.variance)));
    if (r.over_budget) variance.append(el("span", { className: "over-label" }, "over"));
    tr.append(
      el("th", { scope: "row" }, r.category),
      el("td", { className: "num" }, fmt2(r.actual)),
      el("td", { className: "num" }, fmt2(r.budget)),
      variance,
    );
    rows.append(tr);
  }

  renderChart(data.rows);

  const summary = $("summary");
  summary.replaceChildren();
  const add = (label, value, extra = "") => {
    const dt = el("dt", {}, label);
    const dd = el("dd", {}, value);
    if (extra === "savings") {
      dt.className = "savings-label";
      dd.className = "savings-value" + (value.startsWith("-") ? " negative" : "");
    }
    summary.append(dt, dd);
  };
  add("Income", data.income);
  add("Transferred to your own accounts (not counted)", data.transfers);
  add("Savings (income minus spending)", data.savings, "savings");
  $("results").hidden = false;
}

function renderReview(data) {
  const nr = data.needs_review;
  const list = $("review-list");
  list.replaceChildren();
  $("review").hidden = false;
  if (nr.items.length === 0) {
    $("review-intro").textContent = "Nothing to review.";
    return;
  }
  $("review-intro").textContent =
    `${plural(nr.items.length, "transaction")}, ${nr.spend} \u20ac in total`;
  for (const item of nr.items) {
    const li = el("li", { className: "review-item" });
    const what = el("div", { className: "what" });
    what.append(
      el("div", { className: "when" }, item.date),
      el("div", {}, `${item.description} — ${item.amount}`),
    );

    const select = el("select", { id: "cat-" + item.id });
    select.setAttribute("aria-label", `Category for ${item.description}`);
    select.append(el("option", { value: "" }, "Choose a category…"));
    for (const c of data.assignable_categories) select.append(el("option", { value: c }, c));
    const button = el("button", { type: "button", disabled: true }, "Assign");
    select.addEventListener("change", () => { button.disabled = select.value === ""; });
    button.addEventListener("click", () => assign(item.id, select.value, button));

    const controls = el("div", { className: "controls" });
    controls.append(select, button);
    li.append(what, controls);
    list.append(li);
  }
}

// ---- memory: saved budget and running savings (kept by the server in a local file) ----

function plural(n, word) {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

function renderMemory(memory) {
  // The "Your data" strip: only shown when something is saved.
  const saved = memory.budget !== null || memory.months > 0;
  $("memory-strip").hidden = !saved;
  if (!saved) return;
  $("memory-text").textContent = memory.months > 0
    ? `Remembered on this computer: your budget and ${plural(memory.months, "month")} of savings.`
    : "Remembered on this computer: your budget.";
}

function renderSaved(memory) {
  const line = $("saved-so-far");
  line.replaceChildren();
  const amount = el("span", { className: memory.saved_so_far.startsWith("-") ? "negative" : "" },
                    `${fmt2(memory.saved_so_far)} \u20ac`);
  line.append("Saved so far: ", amount, ` over ${plural(memory.months, "month")}`);
}

function fillBudget(budget) {
  for (const input of document.querySelectorAll("#budget-fields input")) {
    const value = budget && budget[input.dataset.category];
    if (value !== undefined && value !== null) input.value = value;
  }
}

async function loadMemory() {
  try {
    const memory = await get("/api/memory");
    if (memory.budget) fillBudget(memory.budget);   // saved budget, still editable
    renderMemory(memory);
  } catch (e) {
    /* no saved data to show: the page works without it */
  }
}

async function resetData() {
  if (!window.confirm("Delete your saved budget and savings? This also clears the results on screen.")) return;
  try {
    const memory = await post("/api/reset", {});
    for (const input of document.querySelectorAll("#budget-fields input")) {
      input.value = BUDGET_DEFAULTS.find(([category]) => category === input.dataset.category)[1];
    }
    for (const id of ["results", "coach", "review"]) $(id).hidden = true;
    $("coach-detail").close();
    resetChat();
    renderMemory(memory);
    setStatus("Your saved data was deleted.");
  } catch (e) {
    setStatus(e.message, true);
  }
}

function render(data) {
  renderResults(data);
  renderReview(data);
  renderSaved(data.memory);
  renderMemory(data.memory);
  hasAnalysis = true;
}

// ---- preview: what is sent to the AI ---------------------------------------

let previewToken = 0; // ignore answers for a file the user has already replaced

let previewShowAll = false; // by default only the rows where something was masked

function showPreviewRows() {
  const rows = [...$("preview-rows").children];
  for (const tr of rows) tr.hidden = !previewShowAll && !tr.classList.contains("masked");
  $("preview-table").hidden = rows.every((tr) => tr.hidden);
  const masked = rows.filter((tr) => tr.classList.contains("masked")).length;
  const toggle = $("preview-toggle");
  toggle.hidden = masked === rows.length; // nothing more to show
  toggle.textContent = previewShowAll ? "Show masked only" : `Show all ${rows.length}`;
  toggle.setAttribute("aria-expanded", String(previewShowAll));
}

function togglePreview() {
  previewShowAll = !previewShowAll;
  showPreviewRows();
}

function renderPreview(data) {
  const rows = $("preview-rows");
  rows.replaceChildren();
  for (const r of data.rows) {
    const tr = el("tr");
    if (r.masked) tr.classList.add("masked");
    const sent = el("td", { className: "sent" }, r.sent);
    if (r.masked) sent.append(el("span", { className: "masked-label" }, "masked"));
    tr.append(el("td", {}, r.original), sent);
    rows.append(tr);
  }
  $("preview-summary").textContent =
    data.masked_count === 0
      ? `${data.rows.length} descriptions. Nothing needed masking.`
      : `${data.rows.length} descriptions; personal data was masked in ${data.masked_count} of them.`;
  previewShowAll = false; // every new file starts with the masked rows only
  showPreviewRows();
  $("preview").hidden = false;
}

async function onFileChosen() {
  const token = ++previewToken;
  const button = $("analyse-btn");
  button.disabled = true;
  $("preview").hidden = true;
  const file = $("file").files[0];
  if (!file) return setStatus("");
  setStatus("Checking what would be sent to the AI\u2026");
  try {
    const data = await post("/api/preview", { csv: await file.text() });
    if (token !== previewToken) return;
    renderPreview(data);
    button.disabled = false;
    setStatus("Ready to analyse.");
  } catch (e) {
    if (token === previewToken) setStatus(e.message, true);
  }
}

// ---- actions ---------------------------------------------------------------

async function analyse(event) {
  event.preventDefault();
  const file = $("file").files[0];
  if (!file) return setStatus("Choose a CSV file first.", true);
  const button = $("analyse-btn");
  button.disabled = true;
  setStatus("Categorising your transactions, then asking your Coach\u2026");
  try {
    const budget = readBudget();
    const csv = await file.text();
    const data = await post("/api/analyse", { csv, budget });
    render(data);
    chatMemory.clear(); // another statement: its predecessor's turns are no longer sent
    noteDataChange("New analysis. The AI no longer sees the messages above.");
    renderCoach(data.coach); // only a new analysis brings new tips
    setStatus(`Done: ${data.transaction_count} transactions analysed.`);
  } catch (e) {
    setStatus(e.message, true);
  } finally {
    button.disabled = false;
  }
}

async function assign(id, category, button) {
  button.disabled = true;
  setStatus("Updating…");
  try {
    const data = await post("/api/review", { id, category });
    render(data);
    noteDataChange("You reviewed a transaction. Answers above used the earlier figures.");
    if (!$("coach").hidden) $("coach-stale").hidden = false;
    setStatus("Updated.");
  } catch (e) {
    setStatus(e.message, true);
    button.disabled = false;
  }
}

// ---- the number check, shown as a badge -------------------------------------

function badge(ok, detail) {
  // The tooltip says what "verified" means, or which figures failed the check.
  return el("span", { className: ok ? "badge ok" : "badge unverified", title: detail },
            ok ? "✓ verified" : "⚠ unverified numbers");
}

function unverifiedDetail(numbers) {
  return `Not found in your data: ${numbers.join(", ")}`;
}

const VERIFIED_DETAIL = "Every number appears in the agent's tool results";

// ---- the Coach -------------------------------------------------------------

const VERDICTS = {
  "doing well": { label: "Doing well", css: "verdict-good" },
  "watch": { label: "Watch", css: "verdict-watch" },
  "over": { label: "Over", css: "verdict-over" },
};

function flag(item) {
  // A warning on the item itself; the one "verified" badge belongs to the whole section.
  return item.unverified_numbers.length > 0
    ? badge(false, unverifiedDetail(item.unverified_numbers)) : null;
}

function sectionBadge(coach) {
  if (coach.unverified_numbers.length > 0) return badge(false, unverifiedDetail(coach.unverified_numbers));
  const checked = coach.numbers_checked > 0 || coach.cards.some((c) => c.ideas.length > 0);
  return checked ? badge(true, VERIFIED_DETAIL) : null; // nothing from the AI: no badge
}

function savingText(idea) {
  // The figures come from Python (challenge_saving), never from the AI's text.
  return `One ${idea.unit} less a month saves ${idea.saving} \u20ac, about ${idea.per_year} \u20ac a year.`;
}

function figures(card) {
  return `${fmt2(card.actual)} \u20ac of ${fmt2(card.budget)} \u20ac`;
}

function progressBar(card) {
  // Geometry only: the share of the budget used, capped at a full bar.
  const spent = chartNumber(card.actual);
  const budget = chartNumber(card.budget);
  const share = budget > 0 ? Math.min(1, spent / budget) : (spent > 0 ? 1 : 0);
  const bar = el("span", { className: "card-bar" });
  bar.setAttribute("aria-hidden", "true"); // the figures above say the same
  const fill = el("span", { className: "card-fill" });
  fill.style.width = `${round2(share * 100)}%`;
  bar.append(fill);
  return bar;
}

function coachCard(card) {
  const verdict = VERDICTS[card.verdict];
  const button = el("button", { type: "button", className: `coach-card ${verdict.css}` });
  button.setAttribute("aria-haspopup", "dialog");
  // spans only: a button may not contain paragraphs or headings
  const top = el("span", { className: "card-top" });
  top.append(el("span", { className: "card-title" }, card.category),
             el("span", { className: "verdict-label" }, verdict.label));
  button.append(top, el("span", { className: "card-figures" }, figures(card)), progressBar(card));
  if (card.analysis) button.append(el("span", { className: "card-line" }, euros(card.analysis)));
  const warning = flag(card);
  if (warning) button.append(warning);
  button.addEventListener("click", () => openDetail(card));
  const li = el("li");
  li.append(button);
  return li;
}

function openDetail(card) {
  const verdict = VERDICTS[card.verdict];
  $("detail-title").textContent = card.category;
  $("detail-status").className = `detail-status ${verdict.css}`;
  $("detail-status").textContent = `${verdict.label}: ${figures(card)}`;

  const merchants = card.merchants.map((g) => {
    const li = el("li");
    li.append(el("span", {}, `${g.merchant}: ${plural(g.count, g.unit)}`),
              el("span", { className: "num" }, `${g.total} \u20ac`));
    return li;
  });
  if (merchants.length === 0) merchants.push(el("li", {}, "No spending in this category."));
  $("detail-merchants").replaceChildren(...merchants);

  const ideas = card.ideas.map((idea) => {
    const li = el("li");
    li.append(el("p", {}, euros(idea.action)),
              el("p", { className: "saving" }, `${idea.merchant}. ${savingText(idea)}`));
    const warning = flag(idea);
    if (warning) li.append(warning);
    return li;
  });
  if (ideas.length === 0) {
    ideas.push(el("li", {}, "No saving ideas to show. Only repeat merchants where one purchase " +
                            "fewer saves at least 5 \u20ac a month are suggested."));
  }
  $("detail-ideas").replaceChildren(...ideas);
  $("detail-caveat").hidden = card.ideas.length === 0;
  $("coach-detail").showModal();
}

function renderCoach(coach) {
  $("coach-stale").hidden = true;
  $("coach-error").hidden = !coach.error;
  $("coach-error").textContent = coach.error || "";
  const check = sectionBadge(coach);
  $("coach-check").replaceChildren(...(check ? [check] : []));
  const summary = $("coach-summary");
  summary.replaceChildren();
  summary.hidden = !coach.summary;
  if (coach.summary) {
    for (const [label, line] of [["Doing well", coach.summary.good], ["Main fix", coach.summary.fix]]) {
      const p = el("p");
      p.append(el("strong", {}, `${label}: `), euros(line));
      summary.append(p);
    }
    const warning = flag(coach.summary);
    if (warning) summary.append(warning);
  }
  $("coach-cards").replaceChildren(...coach.cards.map(coachCard));
  $("coach").hidden = false;
}

// ---- chat bubble: questions to the agent -------------------------------------

const NOT_ANALYSED = "Analyse a statement first: upload your CSV and click Analyse, then ask me again.";
let hasAnalysis = false;   // true once this page shows an analysis
let asking = false;        // one question at a time
let chatGeneration = 0;    // bumped by a reset, so a late answer is dropped

// ---- chat memory (no page code: the tests run this block on its own) ----
// This page's finished turns, sent with each question. Never stored; a reload forgets them.
const MAX_HISTORY_TURNS = 6;
const chatMemory = {
  turns: [],
  version: 0, // bumped by clear(), so an answer asked before it is not remembered
  history() { return this.turns.slice(); },
  add(question, answer, version) {
    if (version !== this.version) return;
    this.turns = this.turns.concat([{ question, answer }]).slice(-MAX_HISTORY_TURNS);
  },
  clear() {
    this.turns = [];
    this.version += 1;
  },
};
// ---- end chat memory ----

function setChatOpen(open) {
  $("chat-panel").hidden = !open;
  $("chat-toggle").setAttribute("aria-expanded", String(open));
  if (open) $("question").focus();
  else $("chat-toggle").focus();
}

function scrollChatTo(node) {
  // Show the start of the newest exchange, so a long answer is read from the top.
  const box = $("chat-scroll");
  box.scrollTop += node.getBoundingClientRect().top - box.getBoundingClientRect().top;
}

function addExchange(question) {
  const exchange = el("div", { className: "exchange" });
  const reply = el("div", { className: "msg agent" });
  exchange.append(el("p", { className: "msg user" }, question), reply);
  $("chat-log").append(exchange);
  return { exchange, reply };
}

function noteDataChange(message) {
  const log = $("chat-log");
  if (!log.lastElementChild || log.lastElementChild.classList.contains("chat-note")) return;
  log.append(el("p", { className: "chat-note" }, message));
}

function clearChat() {
  // "New chat": forget the conversation, keep the analysis.
  chatMemory.clear();
  chatGeneration += 1;
  asking = false;
  $("ask-btn").disabled = false;
  $("chat-log").replaceChildren();
  $("question").value = "";
}

function resetChat() {
  // The saved data was deleted: the conversation quotes it, so it goes too.
  clearChat();
  hasAnalysis = false;
}

function modelText(data) {
  // What the AI itself wrote: the server puts its own warning in a first paragraph.
  const [, ...rest] = data.answer.split("\n\n");
  return data.warning && rest.length > 0 ? rest.join("\n\n") : data.answer;
}

function showAnswer(reply, data) {
  const answer = modelText(data); // the badge replaces the server's warning
  const parts = [el("p", { className: "answer" }, euros(answer))];
  if (data.unverified_numbers.length > 0) {
    parts.push(badge(false, unverifiedDetail(data.unverified_numbers)));
  } else if (data.finished && data.numbers_checked > 0) {
    parts.push(badge(true, VERIFIED_DETAIL)); // no badge when there was nothing to check
  }
  reply.replaceChildren(...parts);
}

async function ask(event) {
  event.preventDefault();
  const question = $("question").value.trim();
  if (!question || asking) return;
  const { exchange, reply } = addExchange(question);
  if (!hasAnalysis) {
    reply.textContent = NOT_ANALYSED; // nothing is sent; the question stays in the box
    scrollChatTo(exchange);
    return;
  }
  const generation = chatGeneration;
  const memoryVersion = chatMemory.version;
  asking = true;
  $("ask-btn").disabled = true;
  $("question").value = "";
  reply.textContent = "Thinking\u2026";
  scrollChatTo(exchange);
  try {
    const data = await post("/api/ask", { question, history: chatMemory.history() });
    if (generation !== chatGeneration) return;
    showAnswer(reply, data);
    if (data.finished) chatMemory.add(question, modelText(data), memoryVersion);
  } catch (e) {
    if (generation !== chatGeneration) return;
    reply.classList.add("failed");
    reply.textContent = e.message;
    if (!$("question").value) $("question").value = question; // easy to send again
  }
  asking = false;
  $("ask-btn").disabled = false;
  scrollChatTo(exchange);
}

for (const button of document.querySelectorAll(".example")) {
  button.addEventListener("click", () => {
    $("question").value = button.textContent;
    $("question").focus();
  });
}
$("detail-close").addEventListener("click", () => $("coach-detail").close());
$("chat-toggle").addEventListener("click", () => setChatOpen($("chat-panel").hidden));
$("chat-close").addEventListener("click", () => setChatOpen(false));
$("new-chat").addEventListener("click", () => {
  clearChat();
  $("question").focus();
});
$("chat-panel").addEventListener("keydown", (event) => {
  if (event.key === "Escape") setChatOpen(false);
});

buildBudgetForm();
loadMemory();
$("reset-btn").addEventListener("click", resetData);
$("file").addEventListener("change", onFileChosen);
$("preview-toggle").addEventListener("click", togglePreview);
$("budget-form").addEventListener("submit", analyse);
$("ask-form").addEventListener("submit", ask);
