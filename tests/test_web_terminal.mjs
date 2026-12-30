// Exercise real terminal views and event handlers without a browser dependency.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { MCP_PROMPTS, state } from "../src/slopberg/web/static/js/core.js";
import { renderLiquidityView, renderLiveView, renderMacroView } from "../src/slopberg/web/static/js/views_market.js";
import { renderCompanyView } from "../src/slopberg/web/static/js/views_research.js";
import { renderPortfolioView } from "../src/slopberg/web/static/js/views_trading.js";

class Element extends EventTarget {
  constructor(tag) {
    super();
    this.tag = tag;
  }
  children = [];
  attrs = {};
  classList = Object.assign(new Set(), {
    toggle(name, on) { if (on) this.add(name); else this.delete(name); },
    remove(name) { this.delete(name); },
  });
  set className(names) { names.split(/\s+/).forEach(name => this.classList.add(name)); }
  get textContent() { return this.children.map(child => child.textContent ?? child).join(""); }
  set textContent(value) { this.replaceChildren(value); }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return this.attrs[name] ?? null; }
  removeAttribute(name) { delete this.attrs[name]; }
  append(...children) { this.children.push(...children); }
  appendChild(child) { this.append(child); return child; }
  replaceChildren(...children) { this.children = children; }
  click() { this.dispatchEvent(new Event("click")); }
  querySelectorAll(selector) {
    const attr = selector.match(/^\[([\w-]+)(?:="([^"]+)")?\]$/);
    return this.children.filter(c => c instanceof Element).flatMap(c => {
      const match = attr ? attr[1] in c.attrs && (attr[2] == null || attr[2] === c.attrs[attr[1]])
        : selector.startsWith(".") ? c.classList.has(selector.slice(1)) : c.tag === selector;
      return [...(match ? [c] : []), ...c.querySelectorAll(selector)];
    });
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0]; }
}

globalThis.document = Object.assign(new Element("document"), {
  createElement: tag => new Element(tag),
  createElementNS: (_, tag) => new Element(tag),
  createTextNode: text => text,
});
globalThis.window = new EventTarget();
const root = new Element("main");
let payload;
globalThis.fetch = async () => ({ ok: true, status: 200, text: async () => JSON.stringify(payload) });

state.locale = "en";
const position = { symbol: "AAA", quantity: 1.2345, average_cost: 20, cost_basis: 24.69 };
for (const mode of ["personal", "analytics"]) {
  payload = { privacy_mode: mode, overview: { currency: "EUR", positions: [position] } };
  await renderPortfolioView(root, state.renderGeneration);
  const [head, row] = root.querySelector("table").querySelectorAll("tr");
  const labels = head.children.map(cell => cell.textContent);
  assert.equal(labels.length, row.children.length);
  if (mode === "analytics") assert.doesNotMatch(row.textContent, /redacted/);
  for (const [label, value] of [["Qty", "1.2345"], ["Avg Cost", "EUR 20.00"], ["Cost Basis", "EUR 24.69"]]) {
    if (mode === "personal") assert.equal(row.children[labels.indexOf(label)]?.textContent, value);
    else assert.ok(!labels.includes(label) && !row.textContent.includes(value));
  }
}

function click(container, label) {
  const button = container.querySelectorAll("button").find(b => b.textContent === label);
  assert.ok(button, `Missing button ${label}`);
  button.click();
}

payload = { sessions: [{
  statement_baseline: { zh: "维持利率", en: "Rates unchanged" },
  recap: { zh: "保持耐心", en: "Be patient" },
  signals: [
    { topic: "labor", stance: "dovish", summary_en: "Hiring cooled" },
    { topic: "labor", stance: "two_sided", summary_en: "Balanced" },
    { topic: "rates_path", stance: "hawkish", summary_en: "Rates held high" },
  ],
}] };
await renderLiveView(root, state.renderGeneration);
assert.match(root.textContent, /Written Statement Baseline.*Rates unchanged/);
assert.match(root.textContent, /Post-Meeting Recap.*Be patient/);
click(root, "Labor");
click(root, "Hawkish");
assert.equal(root.querySelectorAll(".live-sig").length, 0);
assert.match(root.textContent, /No signals match/);
click(root, "Dovish");
assert.equal(root.querySelectorAll(".live-sig").length, 1);
assert.match(root.querySelector(".live-sig").textContent, /Hiring cooled/);
click(root, "Two-Sided");
assert.match(root.querySelector(".live-sig").textContent, /Balanced/);
click(root, "All Stances");
assert.equal(root.querySelectorAll(".live-sig").length, 2);
click(root, "All Topics");
assert.equal(root.querySelectorAll(".live-sig").length, 3);
state.locale = "zh-CN";
await renderLiveView(root, state.renderGeneration);
assert.match(root.textContent, /14:00 书面声明基线维持利率.*会后总评保持耐心/);
state.locale = "en";

function checkSpotlight(target) {
  assert.equal(root.querySelector("[data-guide-card]").hidden, false);
  const highlighted = root.querySelectorAll(".lg-highlight");
  assert.equal(highlighted.length, 1);
  assert.equal(highlighted[0].getAttribute("data-guide-target"), target);
}

payload = { balance_sheet: [{ item_en: "Reserves", level_b: 3500 }], rules: [{ status: "watch" }] };
await renderLiquidityView(root, state.renderGeneration);
assert.match(root.textContent, /3,500/);
assert.ok(!root.querySelector(".lq-assessment"));
click(root, "Guide");
checkSpotlight("lq-balance");
click(root, "Next →");
checkSpotlight("lq-rules");
click(root, "Done");
payload.forward_weeks = [{ week: "W1", base_b: 5, cum_base_b: 5 }];
await renderLiquidityView(root, state.renderGeneration);
click(root, "Guide");
checkSpotlight("lq-forward");
click(root, "Next →");
checkSpotlight("lq-balance");

state.companyTab = "calls";
payload = { symbol: "AAA" };
await renderCompanyView(root, state.renderGeneration, "AAA");
click(root, "Guide");
checkSpotlight("co-header");
for (const target of ["co-kline", "co-signals", "co-fundamentals", "co-calls"]) {
  click(root, "Next →");
  checkSpotlight(target);
}
click(root, "Close ×");
state.companyTab = "overview";
await renderCompanyView(root, state.renderGeneration, "AAA");
root.querySelector("[data-guide-start]").click();
checkSpotlight("co-calls");

const elements = new Map();
function byId(id) {
  if (!elements.has(id)) elements.set(id, new Element("div"));
  return elements.get(id);
}
document.getElementById = byId;
document.documentElement = new Element("html");
byId("sheet").showModal = () => { byId("sheet").open = true; };
const body = byId("sheet-body");
payload = {
  groups: [{ items: [{ series_id: "CPI_YOY", value: 3.33, date: "2025-04-01", derived_from: "CPIAUCSL" }] }],
  series_history: { CPI_YOY: [{ date: "2025-01-01", value: 2.5 }, { date: "2025-04-01", value: 3.33 }] },
};
await renderMacroView(root, state.renderGeneration);
root.querySelector(".macro-pin-card").click();
assert.match(body.querySelector("svg").textContent, /2025-01-01.*2025-04-01/);

// Open both MCP dialogs through the same controls as the application.
const names = JSON.parse(readFileSync(0, "utf8"));
for (const alias of ["get_earnings_calls", "list_signal_engines"]) {
  assert.ok(MCP_PROMPTS[alias].length >= 2 && MCP_PROMPTS[alias].every(p => p.zh && p.en));
}
window.location = { hash: "#live" };
globalThis.fetch = async url => {
  const data = url === "/api/mcp/tools" ? { tools: names.map(name => ({ name })) } : {};
  return { ok: true, status: 200, text: async () => JSON.stringify(data) };
};
await import("../src/slopberg/web/static/app.js");
await new Promise(resolve => setImmediate(resolve));
const copies = [];
Object.defineProperty(globalThis, "navigator", { value: { clipboard: { writeText: text => copies.push(text) } } });
for (const locale of ["zh-CN", "en"]) {
  state.locale = locale;
  byId("btn-mcp-guide").click();
  const guideText = body.textContent;
  for (const name of names) {
    click(byId("mcp-links"), name);
    const prompts = body.querySelectorAll(".mcp-prompt");
    assert.ok(prompts.length >= 2 && prompts.length <= 3, name);
    for (const prompt of prompts) {
      const text = prompt.querySelector("code").textContent;
      assert.equal(/[\u4e00-\u9fff]/.test(text), locale === "zh-CN");
      assert.ok(guideText.includes(text));
      prompt.querySelector("button").click();
      assert.equal(copies.at(-1), text);
    }
  }
}
delete navigator.clipboard;
byId("btn-mcp-guide").click();
const example = body.querySelector(".mcp-prompt");
example.querySelector("button").click();
assert.match(example.textContent, /Select and copy/);
navigator.clipboard = { writeText: async () => { throw new Error("denied"); } };
const denied = body.querySelectorAll(".mcp-prompt")[1];
denied.querySelector("button").click();
await new Promise(resolve => setImmediate(resolve));
assert.match(denied.textContent, /Select and copy/);
