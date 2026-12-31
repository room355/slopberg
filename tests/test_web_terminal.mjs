// Exercise real terminal views and event handlers without a browser dependency.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { svgAnnualReturnsChart, svgAreaLineChart, svgCandlestickKline, svgDualLineChart } from "../src/slopberg/web/static/js/charts.js";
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
let payload, requestUrl;
globalThis.fetch = async url => {
  requestUrl = url;
  if (payload?.status === "invalid_arguments") return { ok: false, status: 400, text: async () => JSON.stringify(payload) };
  return { ok: true, status: 200, text: async () => JSON.stringify(payload) };
};

state.locale = "en";
const annualChart = svgAnnualReturnsChart([
  { year: 2024, portfolio_return_pct: 12, benchmark_return_pct: 5 },
  { year: 2025, portfolio_return_pct: -6, benchmark_return_pct: null },
  { year: 2026, portfolio_return_pct: 0, benchmark_return_pct: -2 },
]);
assert.match(annualChart.textContent, /Portfolio.*SPY/);
assert.match(annualChart.textContent, /\+12\.0%.*\+5\.0%.*-6\.0%.*—.*0\.0%.*-2\.0%/);
const annualBars = annualChart.querySelectorAll("rect");
assert.deepEqual(annualBars.map(bar => bar.getAttribute("fill")), ["#00d97e", "#38bdf8", "#ff6b6b", "#ffb000", "#38bdf8"]);
const baseline = Number(annualChart.querySelector("line").getAttribute("y1"));
assert.equal(Number(annualBars[0].getAttribute("y")) + Number(annualBars[0].getAttribute("height")), baseline);
assert.equal(Number(annualBars[2].getAttribute("y")), baseline);
assert.ok(Number(annualBars[2].getAttribute("height")) > 0);
assert.doesNotMatch(svgAnnualReturnsChart([]).textContent, /NaN|Infinity/);

// A gap in benchmark coverage must also be a gap on the NAV plot.
const nav = svgDualLineChart(
  [0, 5, null, null, -8, -2].map((spy, i) => ({ spy, portfolio: i, date: String(2020 + i) })),
  { keyA: "portfolio", keyB: "spy", dateKey: "date" },
);
assert.deepEqual(nav.querySelectorAll("polyline").map(line => line.getAttribute("points").split(" ").length), [6, 2, 2]);

// A missing comparison leaves a gap. Isolated observations remain visible as dots.
const spreadChart = svgAreaLineChart(
  [null, 2, 3, null, 0, null, -1, 2, null].map((value, i) => ({ value, date: `day-${i}` })),
  { zeroLine: true },
);
assert.match(spreadChart.textContent, /day-1.*day-7/);
assert.equal(spreadChart.querySelectorAll('[fill="none"]').length, 2);
assert.equal(spreadChart.querySelectorAll("circle").length, 1);
assert.equal(spreadChart.querySelector("circle").getAttribute("cy"), spreadChart.querySelector("[stroke-dasharray]").getAttribute("y1"));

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

payload = {
  privacy_mode: "analytics",
  risk_metrics: {
    beta_rolling_63d: 0.85, beta_rolling_252d: 1.21,
    upside_beta: 1, upside_days: 138, downside_days: 114,
    sharpe_ratio: 0.75, sortino_ratio: 0.93, max_drawdown: -0.1,
  },
};
for (const [downside, expected] of [
  [0.90, "Lower downside sensitivity"], [1.15, "Downside amplification risk"],
  [1.02, "Balanced sensitivity"], [null, undefined],
]) {
  payload.risk_metrics.downside_beta = downside;
  await renderPortfolioView(root, state.renderGeneration);
  const card = root.querySelector(".beta-card");
  assert.deepEqual(card.querySelectorAll("dt").map(dt => dt.textContent), [
    "63D Beta", "252D Beta", "Upside Beta · 138d", "Downside Beta · 114d",
    "Sharpe Ratio", "Sortino Ratio", "Max Drawdown",
  ]);
  assert.deepEqual(card.querySelectorAll("dd").map(dd => dd.textContent), [
    "0.85", "1.21", "1.00", downside?.toFixed(2) ?? "—", "0.75", "0.93", "-10.00%",
  ]);
  assert.equal(card.querySelector(".beta-asymmetry")?.textContent, expected);
}

assert.ok(!root.querySelector(".pf-structure-notes"));
const leverageBadge = { kind: "leveraged_etf", badge_zh: "杠杆损耗", badge_en: "Leveraged" };
const durationBadge = { kind: "bond_duration", badge_zh: "短久期", badge_en: "Short duration" };
payload.overview = { positions: [
  { symbol: "TQQQ", asset_class: "equity_etf", weight: 0.15, structure_badge: leverageBadge },
  { symbol: "SGOV", asset_class: "bond_etf", weight: 0.05, structure_badge: durationBadge },
  position,
] };
payload.structure_notes = [
  { ...leverageBadge, symbol: "TQQQ", weight: 0.15, severity: "watch",
    title_en: "Daily reset", detail_en: "Volatility drag", title_zh: "每日重置", detail_zh: "波动损耗" },
  { ...durationBadge, symbol: "SGOV", weight: 0.05, severity: "info",
    title_en: "T-bills", detail_en: "Minimal duration", title_zh: "短期国债", detail_zh: "久期较短" },
];
await renderPortfolioView(root, state.renderGeneration);
const notes = root.querySelector(".pf-structure-notes");
assert.match(notes.textContent, /TQQQ.*15\.0%.*Daily reset.*Volatility drag.*SGOV.*5\.0%.*T-bills.*Minimal duration/);
assert.equal(notes.querySelectorAll(".oss-pill-warn").length, 1);
const holdings = root.querySelector(".holdings-card");
assert.match(holdings.textContent, /Equity ETF.*Leveraged.*Bond ETF.*Short duration/);
assert.equal(holdings.querySelectorAll(".oss-pill").length, 2);
state.locale = "zh-CN";
payload.risk_metrics.downside_beta = 1.25;
await renderPortfolioView(root, state.renderGeneration);
assert.match(root.querySelector(".beta-card").textContent, /上行 Beta.*下行 Beta.*放大风险/);
assert.match(root.querySelector(".pf-structure-notes").textContent, /每日重置.*波动损耗.*短期国债.*久期较短/);
assert.match(root.querySelector(".holdings-card").textContent, /杠杆损耗.*短久期/);
payload.structure_notes = [];
await renderPortfolioView(root, state.renderGeneration);
assert.ok(!root.querySelector(".pf-structure-notes"));
state.locale = "en";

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
click(root, "Next →");
click(root, "Done");

const funding = {
  sofr_pct: 4.36, effr_pct: 4.32, iorb_pct: 4.4, sofr_effr_bp: 4, srf_usage_b: 0,
  series: Array.from({ length: 120 }, (_, i) => ({
    date: new Date(Date.UTC(2026, 0, 1 + i)).toISOString().slice(0, 10),
    sofr_effr_bp: 1 + (i % 4),
  })),
};
payload = { as_of: "2026-04-30", source: "local", funding };
await renderLiquidityView(root, state.renderGeneration);
const liquidityTabs = () => root.querySelector(".lq-tabs");
assert.equal(liquidityTabs().textContent, "Funding Stress");
assert.equal(liquidityTabs().querySelector('[aria-pressed="true"]').textContent, "Funding Stress");
const fundingPanel = root.querySelector('[data-guide-target="lq-funding"]');
assert.match(fundingPanel.textContent, /SOFR4\.36%.*EFFR4\.32%.*IORB4\.40%.*SOFR − EFFR\+4\.0 bp.*SRF Usage\$0\.0B/);
assert.equal(fundingPanel.querySelector('[aria-pressed="true"]').textContent, "60D");
assert.match(fundingPanel.textContent, /60 sessions/);
for (const [period, start] of [["20D", "2026-04-11"], ["120D", "2026-01-01"], ["60D", "2026-03-02"]]) {
  click(fundingPanel, period);
  assert.equal(fundingPanel.querySelector('[aria-pressed="true"]').textContent, period);
  const plot = fundingPanel.querySelector("svg");
  assert.ok(plot.textContent.includes(start) && plot.textContent.includes("2026-04-30"));
  assert.match(plot.textContent, /0\.00/);
  assert.ok(plot.querySelector('[stroke-dasharray]'));
}
assert.equal(root.querySelectorAll("[style]").length, 0);

const settlements = [
  ["2026-04-29", 99, 1, 98],
  ["2026-05-14", 10, 8, 2],
  ["2026-05-30", 18, 10, 8],
  ["2026-06-29", 20, 35, -15],
  ["2026-07-29", 15, 10, 5],
  ["2026-07-30", 88, 11, 77],
].map(([date, gross_issuance_b, maturities_b, net_settlement_b]) => ({
  date, gross_issuance_b, maturities_b, net_settlement_b, security_type: "Bill", note_en: "Bill rollover",
}));
payload = { as_of: "2026-04-30", source: "local", settlements };
await renderLiquidityView(root, state.renderGeneration);
assert.equal(liquidityTabs().textContent, "Settlements");
assert.equal(liquidityTabs().querySelector('[aria-pressed="true"]').textContent, "Settlements");
const settlementPanel = root.querySelector('[data-guide-target="lq-settlements"]');
assert.equal(settlementPanel.querySelector('[aria-pressed="true"]').textContent, "30D");
assert.match(settlementPanel.querySelector("tbody").textContent, /2026-05-14Bill10\.08\.0\+2\.0Bill rollover/);
const settlementTotals = () => settlementPanel.querySelectorAll("b").map(b => b.textContent);
assert.deepEqual(settlementTotals(), ["28.0", "18.0", "+10.0", "-10.0"]);
for (const [period, count, cashImpact] of [["14D", 1, "-2.0"], ["60D", 3, "+5.0"], ["90D", 4, "0.0"], ["30D", 2, "-10.0"]]) {
  click(settlementPanel, period);
  assert.equal(settlementPanel.querySelector('[aria-pressed="true"]').textContent, period);
  const rows = settlementPanel.querySelector("tbody").children;
  assert.equal(rows.length, count);
  assert.equal(rows.at(-1).children[0].textContent, settlements[count].date);
  assert.equal(settlementTotals().at(-1), cashImpact);
}
assert.equal(root.querySelectorAll("[style]").length, 0);
payload.settlements = [{ date: "2026-05-31", security_type: "Coupon", gross_issuance_b: 80 }];
await renderLiquidityView(root, state.renderGeneration);
assert.match(root.textContent, /No settlements/);
click(root, "60D");
assert.match(root.querySelector("tbody").textContent, /Coupon80\.0——/);
assert.deepEqual(root.querySelector(".lq-kpis").querySelectorAll("b").map(b => b.textContent), ["80.0", "—", "—", "—"]);

payload = {
  ...payload, funding, settlements,
  summary: { tga_b: 750, on_rrp_b: 65, reserves_b: 3500, sofr_effr_bp: 4 },
  forward_weeks: Array.from({ length: 8 }, (_, i) => ({ week: `W${i + 1}`, base_b: 5, cum_base_b: 5 * (i + 1) })),
  anchors: { tga_start_b: 750, targets: [{ label: "Target", value_b: 700 }] },
  balance_sheet: [{ item_en: "Reserves", level_b: 3500 }],
  rules: [{ status: "watch" }],
};
await renderLiquidityView(root, state.renderGeneration);
const tabLabels = ["8W Forward", "Funding Stress", "Funding & Reserves", "Settlements", "Rule Alerts"];
assert.deepEqual(liquidityTabs().children.map(b => b.textContent), tabLabels);
click(liquidityTabs(), "Funding Stress");
assert.ok(root.querySelector('[data-guide-target="lq-funding"]'));
click(liquidityTabs(), "Settlements");
assert.ok(root.querySelector('[data-guide-target="lq-settlements"]'));
click(root, "Guide");
checkSpotlight("lq-overview");
assert.equal(root.querySelector(".lg-progress").children.length, 7);
for (const [target, tab] of [["forward", 0], ["calc", 0], ["funding", 1], ["balance", 2], ["settlements", 3], ["rules", 4]]) {
  click(root, "Next →");
  checkSpotlight(`lq-${target}`);
  assert.equal(liquidityTabs().querySelector('[aria-pressed="true"]').textContent, tabLabels[tab]);
}
click(root, "Done");
state.locale = "zh-CN";
payload = { ...payload, funding: { sofr_effr_bp: 0 } };
await renderLiquidityView(root, state.renderGeneration);
click(liquidityTabs(), "融资压力");
assert.match(root.textContent, /SOFR − EFFR0\.0 bp.*SRF 用量—/);
assert.match(root.textContent, /暂无足够观测点/);
click(liquidityTabs(), "结算前瞻");
assert.match(root.textContent, /净现金影响.*净结算/);
state.locale = "en";

payload = { symbol: "AAA", earnings_calls: {
  quarters: [{ period: "2026Q2" }, { period: "2026Q3" }],
  available_sections: ["prepared_remarks", "qa"],
  excerpts: [{ period: "2026Q3", speaker: "CFO", section: "Q&A", text: "Margin expanded." }],
} };
await renderCompanyView(root, state.renderGeneration, "AAA");
const callForm = () => root.querySelector('[data-guide-target="co-calls"]').querySelector("form");
const callParams = () => new URL(requestUrl, "http://localhost").searchParams;
const callChange = async (name, value) => {
  const control = callForm().querySelector('[name="' + name + '"]');
  control.value = value;
  control.dispatchEvent(new Event("change"));
  await new Promise(resolve => setImmediate(resolve));
};
assert.match(callForm().textContent, /All Quarters.*2026Q3.*All Sections.*Prepared Remarks.*Q&A/);
await callChange("call_quarter", "2026Q3");
assert.equal(state.companyTab, "calls");
assert.equal(callParams().get("call_quarter"), "2026Q3");
assert.equal(callParams().has("call_query"), false);
await callChange("call_section", "qa");
assert.equal(callParams().get("call_section"), "qa");
assert.equal(callParams().get("call_quarter"), "2026Q3");
assert.equal(callParams().has("call_query"), false);
callForm().querySelector("input").value = " margin ";
callForm().dispatchEvent(new Event("submit"));
await new Promise(resolve => setImmediate(resolve));
assert.equal(callParams().get("call_query"), "margin");
assert.equal(callParams().get("call_quarter"), "2026Q3");
assert.equal(callParams().get("call_section"), "qa");
assert.match(root.textContent, /CFO.*Q&A.*Margin expanded/);
click(callForm(), "Reset");
await new Promise(resolve => setImmediate(resolve));
assert.doesNotMatch(requestUrl, /call_/);
const beforeRejectedQuery = payload;
payload = { status: "invalid_arguments", reason_code: "INVALID_QUERY", warnings: ["Invalid search"] };
callForm().querySelector("input").value = '" "';
callForm().dispatchEvent(new Event("submit"));
await new Promise(resolve => setImmediate(resolve));
assert.match(root.textContent, /Invalid search/);
payload = beforeRejectedQuery;
click(root, "Reset");
await new Promise(resolve => setImmediate(resolve));
assert.doesNotMatch(requestUrl, /call_/);
callForm().querySelector("input").value = "margin";
await callChange("call_quarter", "2026Q2");
await callChange("call_section", "prepared_remarks");
assert.equal(callParams().get("call_query"), "margin");
state.onNavigate = route => renderCompanyView(root, ++state.renderGeneration, route.split("/")[1]);
const companySwitcher = root.querySelector(".co-switcher").querySelector("select");
companySwitcher.value = "BBB";
companySwitcher.dispatchEvent(new Event("change"));
await new Promise(resolve => setImmediate(resolve));
assert.match(requestUrl, /company\/BBB/);
assert.doesNotMatch(requestUrl, /call_/);
assert.deepEqual([state.companyCallQuery, state.companyCallQuarter, state.companyCallSection], ["", "", ""]);
state.onNavigate = null;
state.locale = "zh-CN";
payload.earnings_calls.excerpts = [];
payload.earnings_calls.active_filters = { query: "", quarter: "2026Q3", section: "qa" };
await renderCompanyView(root, state.renderGeneration, "AAA");
assert.match(callForm().textContent, /全部季度.*全部分段.*管理层发言.*问答环节/);
assert.deepEqual(callForm().querySelectorAll("select").map(s => s.value), ["2026Q3", "qa"]);
assert.match(root.textContent, /暂无匹配的电话会记录/);
assert.doesNotMatch(root.textContent, /电话会 JSON 导入指引/);
state.locale = "en";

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
click(root, "Next →");
checkSpotlight("co-ledger");
assert.equal(state.companyTab, "ledger");
assert.equal(root.querySelector('[id="co-tabs"]').querySelector('[aria-current="page"]').textContent, "Ledger");
click(root, "Done");

const bars = Array.from({ length: 260 }, (_, i) => ({
  date: new Date(Date.UTC(2025, 0, 1 + i)).toISOString().slice(0, 10),
  open: i + 99, high: i + 102, low: i + 97, close: i + 100, volume: 10000 + i,
  sma20: i + 90, sma50: i + 80, sma200: i + 60, rsi14: 55.5,
}));
const legacyChart = svgCandlestickKline(bars);
assert.ok(legacyChart.textContent.includes(bars.at(-140).date));
assert.equal(legacyChart.querySelectorAll("polyline").length, 3);
const phoneChart = svgCandlestickKline(bars, { width: 320, windowDays: 0 });
assert.equal(phoneChart.getAttribute("viewBox"), "0 0 320 310");
assert.equal(phoneChart.querySelector('[role="slider"]').getAttribute("aria-valuemax"), "260");
assert.ok(phoneChart.textContent.includes(bars[0].date) && phoneChart.textContent.includes(bars.at(-1).date));
assert.ok(!phoneChart.textContent.includes(bars[130].date));
const shortChart = svgCandlestickKline(bars, {
  windowDays: 30, showSma50: false, avgCost: 1234, showAvgCost: true,
});
assert.ok(shortChart.textContent.includes(bars.at(-30).date));
assert.equal(shortChart.querySelectorAll("polyline").length, 2);
assert.match(shortChart.textContent, /Avg 1234\.00/);
const costLine = shortChart.querySelector('[stroke="#ffd166"]');
assert.ok(costLine.getAttribute("stroke-dasharray"));
assert.ok(Number(costLine.getAttribute("y1")) > 0);

function moveAcross(chart, type, fraction) {
  const hit = chart.querySelector('[role="slider"]');
  hit.getBoundingClientRect = () => ({ left: 44, width: 380 });
  const clientX = 44 + fraction * 380;
  const coords = type === "touchmove" ? { touches: [{ clientX }] } : { clientX };
  hit.dispatchEvent(Object.assign(new Event(type), coords));
}

let hovered;
const interactive = svgCandlestickKline(bars, {
  windowDays: 30,
  onHoverBar: (bar, prev) => { hovered = [bar, prev]; },
});
const guides = interactive.querySelector('[visibility="hidden"]');
assert.ok(guides);
moveAcross(interactive, "pointermove", 0);
assert.equal(guides.getAttribute("visibility"), "visible");
assert.deepEqual(hovered, [bars.at(-30), bars.at(-31)]);
const [vertical, horizontal] = guides.querySelectorAll("line");
const dot = guides.querySelector("circle");
assert.equal(dot.getAttribute("cx"), vertical.getAttribute("x1"));
assert.equal(dot.getAttribute("cy"), horizontal.getAttribute("y1"));
assert.ok(guides.querySelector("rect"));
moveAcross(interactive, "touchmove", 0.5);
assert.deepEqual(hovered, [bars.at(-15), bars.at(-16)]);
moveAcross(interactive, "click", 1);
assert.deepEqual(hovered, [bars.at(-1), bars.at(-2)]);
const chartSlider = interactive.querySelector('[role="slider"]');
chartSlider.dispatchEvent(Object.assign(new Event("keydown"), { key: "ArrowLeft" }));
assert.deepEqual(hovered, [bars.at(-2), bars.at(-3)]);
chartSlider.dispatchEvent(new Event("mouseleave"));
assert.equal(guides.getAttribute("visibility"), "hidden");
assert.deepEqual(hovered, [bars.at(-1), bars.at(-2)]);
chartSlider.dispatchEvent(new Event("focus"));
assert.equal(guides.getAttribute("visibility"), "visible");
chartSlider.dispatchEvent(Object.assign(new Event("keydown"), { key: "Home" }));
assert.deepEqual(hovered, [bars.at(-30), bars.at(-31)]);
chartSlider.dispatchEvent(new Event("blur"));
assert.equal(guides.getAttribute("visibility"), "hidden");

state.companyTab = "overview";
const klinePrefs = new Map();
window.localStorage = { setItem: (key, value) => klinePrefs.set(key, value) };
payload = { symbol: "AAA", privacy_mode: "personal", kline: { bars }, research: { position } };
await renderCompanyView(root, state.renderGeneration, "AAA");
assert.match(requestUrl, /bars_limit=260/);
assert.ok(!root.querySelectorAll("button").some(b => b.textContent === "SMA20"));
assert.match(root.querySelector(".k-readout").textContent, /Close 359\.00.*Vol 10,259.*RSI\(14\) 55\.5/);
click(root, "30D");
moveAcross(root, "mousemove", 0);
const readout = root.querySelector(".k-readout");
assert.ok(readout.textContent.includes(bars.at(-30).date));
assert.match(readout.textContent, /Open 329\.00.*High 332\.00.*Low 327\.00.*Close 330\.00.*\+0\.30%.*Vol 10,230/);
assert.match(readout.textContent, /SMA20 320\.00.*SMA50 310\.00.*SMA200 290\.00/);
root.querySelector('[role="slider"]').dispatchEvent(new Event("mouseleave"));
assert.ok(readout.textContent.includes(bars.at(-1).date));

root.querySelectorAll("a").find(link => link.textContent === "K-Line & Tech").click();
const klineCard = root.querySelector('[data-guide-target="co-kline"]');
for (const [label, days] of [["30D", 30], ["90D", 90], ["1Y", 252], ["All", 260]]) {
  click(klineCard, label);
  const control = klineCard.querySelectorAll("button").find(b => b.textContent === label);
  assert.equal(control.getAttribute("aria-pressed"), "true");
  assert.equal(klineCard.querySelector('[role="slider"]').getAttribute("aria-valuemax"), String(days));
  assert.ok(klineCard.querySelector("svg").textContent.includes(bars.at(-days).date));
}
moveAcross(klineCard, "mousemove", 0);
assert.match(klineCard.querySelector(".k-readout").textContent, /Day —/);
for (const [i, label] of ["SMA20", "SMA50", "SMA200"].entries()) {
  click(klineCard, label);
  const toggle = klineCard.querySelectorAll("button").find(b => b.textContent === label);
  assert.equal(toggle.getAttribute("aria-pressed"), "false");
  assert.equal(klineCard.querySelectorAll("polyline").length, 2 - i);
}
assert.match(klineCard.querySelector("svg").textContent, /Avg 20\.00/);
const lowCost = klineCard.querySelector('[stroke="#ffd166"]');
const chartHeight = Number(klineCard.querySelector("svg").getAttribute("viewBox").split(" ").at(-1));
assert.ok(Number(lowCost.getAttribute("y1")) < chartHeight);
click(klineCard, "Avg Cost");
assert.doesNotMatch(klineCard.querySelector("svg").textContent, /Avg/);
assert.deepEqual(JSON.parse(klinePrefs.get("slopberg.kline")), {
  klineWindow: 0, klineSma20: false, klineSma50: false, klineSma200: false, klineShowCost: false,
});
click(klineCard, "Avg Cost");
assert.match(klineCard.querySelector("svg").textContent, /Avg 20\.00/);
delete window.localStorage;
for (const [mode, cost] of [["research", 20], ["analytics", 20], ["personal", 0], ["personal", -1], ["personal", "20"]]) {
  payload.privacy_mode = mode;
  payload.research.position = { ...position, average_cost: cost };
  await renderCompanyView(root, state.renderGeneration, "AAA");
  assert.doesNotMatch(root.querySelector('[data-guide-target="co-kline"]').textContent, /Avg/);
}

// The company tab must stay private even if stale private rows reach a non-personal view.
const companyLedger = {
  status: "ok", reason_code: "OK",
  summary: { buy_count: 3, sell_count: 1, remaining_qty: 4.5, average_cost: 21, realized_pnl: -123, total_fees: 7 },
  transactions: [{
    symbol: "AAA", action: "sell", trade_date: "2025-02-04", price: 30, quantity: 1, fees: 2, currency: "EUR",
    forward: { d5_pct: 7, d5_excess_pct: 5, d20_pct: -4 }, note: "Private sale",
  }],
  decisions: [{
    symbol: "AAA", side: "trim", as_of: "2025-02-03", decision: "plan", engine_id: "trend",
    forward: { d5_pct: 12, d5_excess_pct: 9 }, note: "Private plan",
  }],
};
state.companyTab = "overview";
payload = { symbol: "AAA", privacy_mode: "personal", ledger: companyLedger };
await renderCompanyView(root, state.renderGeneration, "AAA");
const companyTabs = root.querySelector('[id="co-tabs"]').querySelectorAll("a");
assert.equal(companyTabs.length, 4);
assert.deepEqual(companyTabs.map(a => a.textContent), ["Overview", "K-Line & Tech", "Fundamentals & Calls", "Ledger"]);
assert.doesNotMatch(root.textContent, /Private sale/);
companyTabs.at(-1).click();
const ledgerPanel = root.querySelector('[data-guide-target="co-ledger"]');
assert.match(ledgerPanel.querySelector(".oss-kpis-4").textContent, /3 \/ 1.*4\.50.*EUR 21\.00.*-EUR 123\.00.*EUR 7\.00/);
const [executions, journal] = ledgerPanel.querySelectorAll("table");
assert.match(executions.querySelector("thead").textContent, /\+5D\+20D\+60D/);
assert.match(executions.querySelector("tbody").textContent, /Sell.*\+7\.00%.*vs SPY \+5\.00%.*-4\.00%.*—.*Private sale/);
assert.match(journal.querySelector("tbody").textContent, /Trim.*trend.*plan.*\+12\.00%.*vs SPY \+9\.00%.*Private plan/);
for (const mode of ["research", "analytics"]) {
  payload.privacy_mode = mode;
  await renderCompanyView(root, state.renderGeneration, "AAA");
  const blocked = root.querySelector('[data-guide-target="co-ledger"]');
  assert.match(blocked.textContent, /personal/);
  assert.doesNotMatch(blocked.textContent, /Private|\d/);
  assert.ok(!blocked.querySelector("table") && !blocked.querySelector(".oss-kpi"));
}
payload = { symbol: "AAA", privacy_mode: "personal", ledger: { ...companyLedger, transactions: [], decisions: [] } };
await renderCompanyView(root, state.renderGeneration, "AAA");
assert.match(root.textContent, /No trades or decisions/);
assert.ok(!root.querySelector("table"));
payload.ledger.decisions = companyLedger.decisions;
state.locale = "zh-CN";
await renderCompanyView(root, state.renderGeneration, "AAA");
assert.equal(root.querySelector('[id="co-tabs"]').querySelector('[aria-current="page"]').textContent, "台账");
assert.match(root.textContent, /暂无成交记录.*决策日志.*Private plan/);
state.locale = "en";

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

// Ranges are calendar windows anchored to the newest observation, even across gaps.
const priceHistory = Array.from({ length: 84 }, (_, i) => ({
  date: new Date(Date.UTC(2019, i, 1)).toISOString().slice(0, 10), value: 100 + i,
})).filter(p => p.date !== "2025-02-01");
payload = {
  groups: [{ items: [{ series_id: "CPIAUCSL", label_en: "Price index", ...priceHistory.at(-1) }] }],
  series_history: { CPIAUCSL: priceHistory },
};
await renderMacroView(root, state.renderGeneration);
root.querySelector(".macro-pin-card").click();
const historyStats = () => body.querySelectorAll("dd").map(dd => dd.textContent);
for (const [range, start, min] of [
  ["1Y", "2025-01-01", "172.00"], ["3Y", "2023-01-01", "148.00"],
  ["5Y", "2021-01-01", "124.00"], ["All", "2019-01-01", "100.00"],
]) {
  click(body, range);
  assert.deepEqual(historyStats(), ["183.00", min, "183.00"]);
  assert.ok(body.querySelector("svg").textContent.includes(start));
  assert.match(body.querySelector("svg").textContent, /2025-12-01/);
  assert.ok(body.querySelectorAll('[aria-pressed="true"]').some(b => b.textContent === range));
}
// A short window must still use comparison months outside the visible chart.
click(body, "1Y");
click(body, "YoY%");
assert.deepEqual(historyStats(), ["7.02%", "7.02%", "7.50%"]);
assert.match(body.querySelector("svg").textContent, /2025-01-01.*2025-12-01/);
click(body, "MoM%");
assert.deepEqual(historyStats(), ["0.55%", "0.55%", "1.16%"]);
click(body, "Raw");
assert.deepEqual(historyStats(), ["183.00", "172.00", "183.00"]);

// Exact month matching ignores day-of-month. Missing, zero and negative bases have no ratio.
async function openSeries(series_id, unit, values) {
  const dates = ["2023-01-31", "2023-02-28", "2023-04-30", "2024-01-01", "2024-02-01", "2024-03-01", "2024-04-01"];
  const points = values.map((value, i) => ({ value, date: dates[i] }));
  payload = {
    groups: [{ items: [{ series_id, unit, ...points.at(-1) }] }],
    series_history: { [series_id]: points },
  };
  await renderMacroView(root, state.renderGeneration);
  root.querySelector(".macro-pin-card").click();
}
await openSeries("CPIAUCSL", "", [100, 0, -5, 110, 110, 121, 121]);
click(body, "YoY%");
assert.deepEqual(historyStats(), ["—", "10.00%", "10.00%"]);
click(body, "MoM%");
assert.deepEqual(historyStats(), ["0.00%", "-100.00%", "10.00%"]);
assert.doesNotMatch(body.textContent, /NaN|Infinity/);

for (const [id, unit] of [["T10Y2Y", ""], ["DGS10", "%"], ["UNRATE", ""], ["CPI_YOY", ""], ["CUSTOM", "pp"]]) {
  await openSeries(id, unit, [-0.5, 0, -0.3, 0.1, -0.2, -0.1, 0.2]);
  click(body, "YoY%");
  assert.deepEqual(historyStats(), ["0.50 pp", "-0.20 pp", "0.60 pp"]);
  assert.match(body.querySelector("svg").textContent, /2024-01-01.*2024-04-01/);
  click(body, "MoM%");
  assert.deepEqual(historyStats(), ["0.30 pp", "-0.30 pp", "0.50 pp"]);
  assert.doesNotMatch(body.textContent, /NaN|Infinity/);
}

const released = {
  tier: 1, status: "released_complete", name_en: "Inflation release", name_zh: "通胀数据",
  scheduled_date_et: "2025-03-12", time_et: "08:30 ET", reference_period: "2025-02",
  prior: "3.0%", consensus: "2.9%", actual: "2.8%", surprise: "-0.1 pp", revision: "No revision",
  summary_en: "Core inflation eased.", summary_zh: "核心通胀放缓。", series_id: "CPI_YOY",
  rates_reaction_bp: { dgs2_bp: -4, dgs10_bp: 1.5 },
};
// Even if stale realized fields reach the view, an unreleased event may never display them.
const upcoming = {
  ...released, name_en: "Next inflation release", status: "awaiting_release",
  scheduled_date_et: "2025-04-10", time_et: "08:30", reference_period: "2025-03",
  summary_en: "March price update.", prior: 0,
};
payload = {
  as_of: "2025-03-13", calendar: [released, upcoming], hero: { latest_tier1: released, next_tier1: upcoming },
  series_history: { CPI_YOY: [{ date: "2025-01-01", value: 3 }, { date: "2025-02-01", value: 2.8 }] },
};
await renderMacroView(root, state.renderGeneration);
const eventRow = () => root.querySelector(".macro-row");
function verifyUpcoming() {
  assert.match(byId("sheet-title").textContent, /Next inflation release/);
  assert.match(body.textContent, /Tier-1.*Awaiting release.*2025-04-10 08:30 ET.*2025-03.*Prior0.*Consensus2\.9%/);
  assert.match(body.textContent, /March price update/);
  assert.doesNotMatch(body.textContent, /Actual|2\.8%|Surprise|Revision|reaction|\bbp\b/);
  assert.match(body.querySelector("svg").textContent, /2025-01-01.*2025-02-01/);
}
function verifyReleased() {
  assert.match(byId("sheet-title").textContent, /Inflation release/);
  assert.match(body.textContent, /Tier-1.*Released.*2025-03-12 08:30 ET.*2025-02.*Prior3\.0%.*Consensus2\.9%/);
  assert.match(body.textContent, /Actual2\.8%.*Surprise-0\.1 pp.*RevisionNo revision/);
  assert.match(body.textContent, /2Y-4\.00 bp.*10Y\+1\.50 bp.*Core inflation eased.*CPI_YOY/);
  assert.match(body.querySelector("svg").textContent, /2025-01-01.*2025-02-01/);
  assert.doesNotMatch(body.textContent, /ET ET/);
  assert.equal(body.querySelectorAll("[style]").length, 0);
}
assert.equal(eventRow().tag, "button");
assert.doesNotMatch(eventRow().textContent, /2\.8%/);
eventRow().click();
verifyUpcoming();
click(root, "Released");
eventRow().click();
verifyReleased();
const heroes = root.querySelector(".macro-hero").querySelectorAll("button");
assert.equal(heroes.length, 2);
heroes[0].click();
verifyUpcoming();
heroes[1].click();
verifyReleased();

state.locale = "zh-CN";
payload = { ...payload, hero: { latest_tier1: released }, series_history: {} };
await renderMacroView(root, state.renderGeneration);
assert.equal(root.querySelector(".macro-hero").querySelectorAll("button").length, 1);
eventRow().click();
assert.match(byId("sheet-title").textContent, /事件详情.*通胀数据/);
assert.match(body.textContent, /已公布.*市场预期.*核心通胀放缓/);
assert.ok(!body.querySelector("svg"));
state.locale = "en";

// Open both MCP dialogs through the same controls as the application.
const names = JSON.parse(readFileSync(0, "utf8"));
for (const alias of ["get_earnings_calls", "list_signal_engines"]) {
  assert.ok(MCP_PROMPTS[alias].length >= 2 && MCP_PROMPTS[alias].every(p => p.zh && p.en));
}
window.location = { hash: "#live" };
// Restore only known display settings on boot, including the zero-valued All window.
state.klineWindow = 140;
state.klineSma20 = true;
state.klineSma50 = true;
window.localStorage = {
  getItem: key => key === "slopberg.kline" ? JSON.stringify({
    klineWindow: 0, klineSma20: false, klineSma50: "false", tradesTab: "records",
  }) : null,
};
globalThis.fetch = async url => {
  const data = url === "/api/mcp/tools" ? { tools: names.map(name => ({ name })) } : {};
  return { ok: true, status: 200, text: async () => JSON.stringify(data) };
};
await import("../src/slopberg/web/static/app.js");
await new Promise(resolve => setImmediate(resolve));
assert.equal(state.klineWindow, 0);
assert.equal(state.klineSma20, false);
assert.equal(state.klineSma50, true);
assert.equal(state.tradesTab, "pnl");
delete window.localStorage;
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

// Exercise ledger deep links, tab clicks and guide navigation through the app router.
const ledger = byId("view-root");
window.history = {
  pushState(_, __, hash) { window.location.hash = hash; },
  replaceState(_, __, hash) { window.location.hash = hash; },
};
globalThis.fetch = async url => {
  assert.equal(url, "/api/terminal/trades");
  return { ok: true, status: 200, text: async () => JSON.stringify(payload) };
};
async function openLedger(hash) {
  window.location.hash = hash;
  window.dispatchEvent(new Event("hashchange"));
  await new Promise(resolve => setImmediate(resolve));
}
function checkLedgerTab(tab) {
  assert.equal(state.tradesTab, tab);
  const active = ledger.querySelector(".trade-tabs").querySelectorAll('[aria-current="page"]');
  assert.deepEqual(active.map(link => link.getAttribute("href")), [`#trades/${tab}`]);
}

payload = { privacy_mode: "personal" };
await openLedger("#trades");
checkLedgerTab("pnl");
for (const tab of ["records", "decisions", "pnl"]) {
  await openLedger(`#trades/${tab}`);
  checkLedgerTab(tab);
}
ledger.querySelector('[href="#trades/records"]').click();
checkLedgerTab("records");
assert.equal(window.location.hash, "#trades/records");
await openLedger("#trades");
checkLedgerTab("pnl");

payload = {
  privacy_mode: "personal", ledger_status: "ready",
  summary: { cumulative_return_pct: 4.5, benchmark_cumulative_return_pct: 6, transaction_count: 26, buy_count: 25, sell_count: 1, decision_count: 2 },
  history: [
    { as_of: "2024-12-31", cumulative_return_pct: 10, benchmark_cumulative_return_pct: null },
    { as_of: "2025-01-02", cumulative_return_pct: 4.5, benchmark_cumulative_return_pct: 6 },
  ],
  annual_returns: [
    { year: 2024, portfolio_return_pct: 10, benchmark_return_pct: null, excess_pct: null, trading_days: 1 },
    { year: 2025, portfolio_return_pct: -5, benchmark_return_pct: null, excess_pct: null, trading_days: 1 },
  ],
  realized_by_symbol: [{
    symbol: "ALPHA", buy_count: 1, sell_count: 1, buy_qty: 3, sell_qty: 2, remaining_qty: 1,
    realized_cost: 100, realized_proceeds: 112, realized_pnl: 12, realized_pnl_pct: 12, total_fees: 1, status: "open",
  }],
};
await openLedger("#trades/pnl");
assert.equal(ledger.querySelectorAll(".oss-kpi").length, 4);
assert.equal(ledger.querySelectorAll(".oss-svg-box").length, 2);
const [annualTable, realizedTable] = ledger.querySelectorAll("table");
assert.match(annualTable.textContent, /2024.*\+10\.00%.*—.*2025.*-5\.00%/);
assert.match(realizedTable.textContent, /ALPHA.*\+12\.00%/);
assert.equal(realizedTable.querySelector("a").getAttribute("href"), "#company/ALPHA");
payload.privacy_mode = "analytics";
await openLedger("#trades/pnl");
assert.equal(ledger.querySelectorAll("table").length, 1);
assert.doesNotMatch(ledger.textContent, /ALPHA|25\/1/);
assert.match(ledger.textContent, /personal/);
payload.privacy_mode = "personal";

payload.decisions = [
  { as_of: "2024-04-02", symbol: "ALPHA", side: "trim", engine_id: "trend", decision: "plan", note: "Reduce position",
    forward: { d5_pct: 7, d20_pct: -4, d20_excess_pct: -3, d60_pct: null } },
  { as_of: "2024-04-01", symbol: "BETA", side: "buy", engine_id: "value", decision: "watch", note: "Value idea",
    forward: { d5_pct: -2, d20_pct: 6, d20_excess_pct: 1, d60_pct: 15 } },
];
await openLedger("#trades/decisions");
assert.equal(ledger.querySelector("tbody").children.length, 2);
assert.match(ledger.querySelector("thead").textContent, /DateSymbolSideEngineDecision\+5D\+20D\+60DNote/);
click(ledger, "Trim");
assert.equal(ledger.querySelector("tbody").children.length, 1);
assert.match(ledger.querySelector("tbody").textContent, /ALPHA.*trend.*plan.*\+7\.00%.*-4\.00%.*—.*Reduce position/);
assert.equal(ledger.querySelector("tbody").querySelector("a").getAttribute("href"), "#company/ALPHA");
click(ledger, "Buy");
assert.match(ledger.querySelector("tbody").textContent, /BETA.*\+15\.00%/);
assert.doesNotMatch(ledger.querySelector("tbody").textContent, /ALPHA/);
click(ledger, "All");
assert.equal(ledger.querySelector("tbody").children.length, 2);

payload.transactions = Array.from({ length: 26 }, (_, index) => ({
  trade_date: `2024-01-${String(26 - index).padStart(2, "0")}`,
  symbol: index === 25 ? "BETA" : "ALPHA", action: index ? "buy" : "sell", quantity: 1,
  price: 50, currency: "USD", fees: 0.25, note: index ? "Entry" : "Take profit",
  forward: { d5_pct: index < 13 ? 7 : -2, d5_excess_pct: index < 13 ? 5 : -3,
    d20_pct: index === 25 ? 9 : null, d20_excess_pct: index === 25 ? 7 : null, d60_pct: null, d60_excess_pct: null },
}));
payload.attribution_summary = {
  d5: { sample_count: 26, win_rate_pct: 50, avg_excess_pct: 1 },
  d20: { sample_count: 1, win_rate_pct: 100, avg_excess_pct: 7 },
  d60: { sample_count: 0, win_rate_pct: null, avg_excess_pct: null },
};
await openLedger("#trades/records");
const attribution = ledger.querySelector('[data-guide-target="tr-attribution"]');
assert.match(attribution.textContent, /\+5D.*50\.00%.*\+1\.00%.*\+20D.*100\.00%.*\+7\.00%.*\+60D.*—/);
assert.match(ledger.querySelector("tbody").textContent, /\+7\.00%.*vs SPY \+5\.00%.*Take profit/);
assert.equal(ledger.querySelector("tbody").children.length, 25);
const pager = ledger.querySelector(".trade-pagination");
assert.match(pager.textContent, /1 \/ 2/);
click(pager, "Next");
assert.equal(ledger.querySelector("tbody").children.length, 1);
assert.match(ledger.querySelector("tbody").textContent, /BETA.*\+9\.00%.*vs SPY \+7\.00%/);
assert.match(pager.textContent, /2 \/ 2/);
click(pager, "Previous");
assert.equal(ledger.querySelector("tbody").children.length, 25);
click(pager, "Next");
const search = ledger.querySelector('[type="search"]');
function searchLedger(value) {
  search.value = value;
  search.dispatchEvent(new Event("input"));
  assert.equal(ledger.querySelector('[type="search"]'), search);
}
searchLedger(" PROFIT ");
assert.match(ledger.querySelector("tbody").textContent, /Take profit/);
assert.match(pager.textContent, /1 \/ 1/);
click(ledger, "Buy");
assert.match(ledger.textContent, /No matching records/);
searchLedger("beTa");
assert.equal(ledger.querySelector("tbody").children.length, 1);
assert.match(ledger.querySelector("tbody").textContent, /BETA/);
searchLedger("");
assert.equal(ledger.querySelector("tbody").children.length, 25);
click(ledger, "Sell");
assert.equal(ledger.querySelector("tbody").children.length, 1);
click(ledger, "All");
assert.match(pager.textContent, /1 \/ 2/);
assert.match(ledger.querySelector("details").textContent, /trades\.csv/);
assert.equal(ledger.querySelector("details").getAttribute("open"), null);
payload.privacy_mode = "analytics";
for (const tab of ["records", "decisions"]) {
  await openLedger(`#trades/${tab}`);
  assert.ok(!ledger.querySelector("table"));
  assert.doesNotMatch(ledger.textContent, /ALPHA|BETA|profit|idea|50\.00%/);
  assert.match(ledger.textContent, /personal/);
}
payload.privacy_mode = "personal";
await openLedger("#trades/records");
function checkLedgerStep(tab, target) {
  checkLedgerTab(tab);
  assert.equal(window.location.hash, `#trades/${tab}`);
  assert.equal(ledger.querySelector("[data-guide-card]").hidden, false);
  const markers = ledger.querySelectorAll(".lg-highlight");
  assert.equal(markers.length, 1);
  assert.equal(markers[0].getAttribute("data-guide-target"), target);
}
click(ledger, "Guide");
checkLedgerStep("pnl", "tr-kpi");
click(ledger, "Next →");
checkLedgerStep("decisions", "tr-decisions");
click(ledger, "Next →");
checkLedgerStep("records", "tr-attribution");
click(ledger, "← Back");
checkLedgerStep("decisions", "tr-decisions");
ledger.querySelector('[href="#trades/records"]').click();
checkLedgerStep("records", "tr-attribution");
click(ledger, "Next →");
checkLedgerStep("records", "tr-ledger");
click(ledger, "Next →");
checkLedgerStep("records", "tr-csv");
click(ledger, "Done");
assert.equal(ledger.querySelector("[data-guide-card]").hidden, true);

payload = {
  privacy_mode: "personal", truncated: true,
  transactions: [{ trade_date: "2025-04-02", symbol: "ABCD", action: "dividend", quantity: 1, price: 0, fees: 0 }],
};
await openLedger("#trades/records");
assert.match(ledger.textContent, /Incomplete data/);
assert.match(ledger.querySelector("tbody").textContent, /Dividend/);
assert.doesNotMatch(ledger.querySelector("tbody").textContent, /Sell/);
delete payload.privacy_mode;
await openLedger("#trades/records");
assert.doesNotMatch(ledger.textContent, /ABCD/);
await openLedger("#trades/invalid");
checkLedgerTab("pnl");
payload = { privacy_mode: "research", status: "permission_denied" };
await openLedger("#trades/decisions");
assert.equal(state.tradesTab, "decisions");
assert.ok(!ledger.querySelector(".trade-tabs"));

// Market-risk window changes must use the history already loaded by the router.
const risk = byId("view-root");
let riskRequests = 0;
globalThis.fetch = async url => {
  assert.equal(url, "/api/terminal/market-risk");
  riskRequests++;
  return { ok: true, status: 200, text: async () => JSON.stringify(payload) };
};
async function openRisk() {
  window.location.hash = "#market-risk";
  window.dispatchEvent(new Event("hashchange"));
  await new Promise(resolve => setImmediate(resolve));
}
payload = {
  vix: { series: bars.slice(-126).map(({ date }, i) => ({ date, vix: 15 + i / 25, ratio: i === 123 ? null : 0.85 + i / 700 })) },
};
await openRisk();
const vixCard = risk.querySelector('[data-guide-target="mr-vix"]');
assert.equal(vixCard.querySelector('[aria-pressed="true"]').textContent, "63D");
for (const sessions of [21, 126, 63]) {
  click(vixCard, `${sessions}D`);
  assert.equal(state.mrVixWindow, sessions);
  assert.equal(vixCard.querySelector('[aria-pressed="true"]').textContent, `${sessions}D`);
  const chart = vixCard.querySelector("svg");
  assert.ok(chart.textContent.includes(bars.at(-sessions).date) && chart.textContent.includes(bars.at(-1).date));
  // Keep the two ratio segments separated across the missing observation.
  assert.deepEqual(chart.querySelectorAll("polyline").map(line => line.getAttribute("points").split(" ").length),
    [sessions, sessions - 3, 2]);
}
assert.equal(riskRequests, 1);

const creditCard = () => risk.querySelector('[data-guide-target="mr-credit"]');
assert.match(creditCard().textContent, /BAMLH0A0HYM2.*BAMLC0A0CM.*NFCI.*market_risk\.json/);
assert.ok(creditCard().querySelector(".mr-tone-muted"));
payload.credit = {
  hy_oas_bp: 549.99, ig_oas_bp: 126, move_index: 109.8, nfci: -0.17,
  tone: "watch", summary_en: "Watch", summary_zh: "观察",
};
await openRisk();
assert.match(creditCard().textContent, /Credit Spreads & Financial Conditions.*HY OAS.*549\.99 bp.*IG OAS.*126 bp.*MOVE Index.*109\.8.*NFCI.*-0\.17/);
assert.match(creditCard().querySelector(".mr-tone-watch").textContent, /Watch/);
assert.doesNotMatch(creditCard().textContent, /market_risk\.json/);
click(risk, "Guide");
click(risk, "Credit");
assert.ok(creditCard().classList.has("lg-highlight"));
assert.match(risk.querySelector(".lg-reading").textContent, /HY OAS 549\.99 bp/);
click(risk, "Close ×");

const sectorCard = () => risk.querySelector('[data-guide-target="mr-sectors"]');
assert.match(sectorCard().textContent, /SPY.*market_risk\.json/);
assert.ok(!sectorCard().querySelector("rect"));
payload.sectors = [
  { symbol: "XLK", name_en: "Tech", name_zh: "科技", ret_5d_pct: 0.8, ret_20d_pct: 4.2, ret_60d_pct: 3,
    excess_5d_pct: -0.5, excess_20d_pct: 2, excess_60d_pct: -1 },
  { symbol: "XLF", name_en: "Financials", name_zh: "金融", ret_5d_pct: 2.3, ret_20d_pct: 1.2, ret_60d_pct: 4,
    excess_5d_pct: 1, excess_20d_pct: -1, excess_60d_pct: 0 },
  { symbol: "XLV", name_en: "Health Care", name_zh: "医疗", ret_5d_pct: 1.8, excess_5d_pct: 0.5, excess_20d_pct: null },
];
await openRisk();
const sectorRequests = riskRequests;
assert.equal(sectorCard().querySelector('[aria-pressed="true"]').textContent, "20D");
const sectorPlot = sectorCard().querySelector("svg");
assert.match(sectorPlot.textContent, /0%.*XLK.*Tech.*\+2\.00%.*XLF.*Financials.*-1\.00%.*XLV.*Health Care.*—/);
assert.equal(risk.querySelectorAll("[style]").length, 0);
const sectorBars = sectorPlot.querySelectorAll("rect");
assert.deepEqual(sectorBars.map(bar => bar.getAttribute("fill")), ["#00d97e", "#ff6b6b"]);
const center = Number(sectorPlot.querySelector("line").getAttribute("x1"));
assert.equal(Number(sectorBars[0].getAttribute("x")), center);
assert.equal(Number(sectorBars[1].getAttribute("x")) + Number(sectorBars[1].getAttribute("width")), center);
assert.equal(Number(sectorBars[0].getAttribute("width")), 2 * Number(sectorBars[1].getAttribute("width")));
for (const [horizon, symbols, leader] of [
  ["5d", ["XLF", "XLV", "XLK"], "+1.00%"],
  ["60d", ["XLF", "XLK", "XLV"], "0.00%"],
  ["20d", ["XLK", "XLF", "XLV"], "+2.00%"],
]) {
  click(sectorCard(), horizon.toUpperCase());
  assert.equal(state.mrSectorHorizon, horizon);
  assert.equal(sectorCard().querySelector('[aria-pressed="true"]').textContent, horizon.toUpperCase());
  const rows = sectorCard().querySelector("tbody").children;
  assert.deepEqual(rows.map(row => row.children[0].textContent.slice(0, 3)), symbols);
  assert.equal(rows[0].children.at(-1).textContent, leader);
  assert.ok(sectorCard().querySelector("svg").textContent.includes(leader));
}
assert.equal(riskRequests, sectorRequests);
assert.match(sectorCard().querySelector("tbody").textContent, /XLK.*\+0\.80%.*\+4\.20%.*\+3\.00%.*\+2\.00%/);
risk.querySelector("[data-guide-start]").click();
click(risk, "Next →");
assert.ok(sectorCard().classList.has("lg-highlight"));
click(risk, "Done");
state.locale = "zh-CN";
await openRisk();
assert.match(creditCard().textContent, /信用利差与金融条件.*观察/);
assert.match(sectorCard().textContent, /11 板块相对强弱（vs SPY）.*科技.*金融.*医疗.*相对 SPY 超额/);

// Batch 1 parity tests: per-holding allocation donut + toggle, single-year daily curve, and watchlist ticker list.
state.locale = "en";
const { renderWatchlistView } = await import("../src/slopberg/web/static/js/views_research.js");

payload = {
  privacy_mode: "personal",
  as_of: "2025-12-31",
  overview: {
    currency: "USD", total_value: 100000, unrealized_pnl: 12000, position_count: 2,
    asset_class_weights: { equity: 0.65, equity_etf: 0.35 },
    positions: [
      { symbol: "NVDA", name: "NVIDIA", asset_class: "equity", weight: 0.65, market_value: 65000, close: 150, average_cost: 120 },
      { symbol: "SPY", name: "SPDR S&P 500", asset_class: "equity_etf", weight: 0.35, market_value: 35000, close: 580, average_cost: 520 },
    ],
  },
  risk_metrics: { status: "available", observations: 252, beta_vs_benchmark: 1.15 },
  history: [],
  holding_risk: { attention_count: 0, evaluations: [] },
};
globalThis.fetch = async () => ({ ok: true, status: 200, text: async () => JSON.stringify(payload) });
state.portfolioAllocMode = "holding";
await renderPortfolioView(root, ++state.renderGeneration, "overview");
assert.match(root.querySelector(".allocation-card").textContent, /Holding Allocation.*NVDA65\.0%.*SPY35\.0%/);
click(root.querySelector(".allocation-card"), "By Class");
assert.match(root.querySelector(".allocation-card").textContent, /Asset-Class Allocation.*Equity65\.0%.*Equity ETF35\.0%/);
click(root.querySelector(".allocation-card"), "By Holding");
assert.equal(root.querySelectorAll("[style]").length, 0);

payload = {
  status: "ok", as_of: "2025-12-31", privacy_mode: "research", primary_engine_id: "ma_trend",
  summary: { actionable_count: 1, watch_count: 0, vetoed_actionable_count: 0, quiet_count: 1 },
  items: [
    { symbol: "NVDA", name: "NVIDIA", asset_class: "equity", sector: "Technology", latest_close: 150, ret_1d_pct: 2.1, ret_20d_pct: 9.5, pe_ttm: 42, pe_percentile_3y: 55, signal_state: "actionable", signal_summary: "Trend breakout" },
    { symbol: "TLT", name: "20Y Treasury", asset_class: "bond_etf", sector: null, latest_close: 90, ret_1d_pct: -0.4, ret_20d_pct: -1.2, pe_ttm: null, pe_percentile_3y: null, signal_state: "quiet", signal_summary: "Quiet" },
  ],
  primary: [],
};
await renderWatchlistView(root, ++state.renderGeneration);
assert.match(root.querySelector('[data-guide-target="watch-cards"]').textContent, /NVDA.*NVIDIA.*150\.00.*\+2\.10%.*Actionable/);
assert.ok(root.querySelector("details"));
assert.equal(root.querySelectorAll("[style]").length, 0);

// Full 7-tab Liquidity Monitor parity test (4W overview, multi-mode funding, Wednesday recon, Net Liquidity, DTS, Policy + FOMC diff, Coverage, 0 inline styles).
state.locale = "zh-CN";
state.liquidityTab = "forward";
payload = {
  status: "ok", as_of: "2026-12-30", source: "local",
  summary: { regime: "watch", regime_label_zh: "观察 · 缓冲偏薄", regime_label_en: "Watch", headline_zh: "ON RRP 偏低", headline_en: "Low RRP", tga_b: 913.9, on_rrp_b: 0.6, reserves_b: 2950.4, sofr_effr_bp: 7.0 },
  overview_4w: {
    regime_zh: "边际偏紧", regime_en: "Marginally Tight", tone: "watch",
    sentence_zh: "准备金四周均值上升，担保融资利差先降后升。", sentence_en: "4W reserves rose, spreads firmed.",
    review_condition_zh: "若持续扩大则升级警戒。", review_condition_en: "Escalate if persistent.",
    funding_tile: { as_of: "2026-12-29", tone: "watch", path_bp: [3.0, 0.0, 3.0, 6.0], path_label_zh: "20 日 · 每 5 日中位", path_label_en: "20D", effr_prev_bp: -1.0, effr_recent_bp: -1.0, basis_prev_bp: 4.0, basis_recent_bp: 7.0, srf_prev_b: 1.0, srf_recent_b: 0.0 },
    reserves_tile: { as_of: "2026-12-23", tone: "calm", avg4_b: 2961.0, delta4_b: 2.4, delta4_pct: 0.08, wow_bars: [{ date: "2026-12-16", change_b: 3.4 }, { date: "2026-12-23", change_b: -45.3 }], cum4_b: -13.3, latest_wed_date: "2026-12-23", latest_wed_change_b: -45.3 },
    buffer_tile: { span: "11-25–12-23", tone: "watch", driver_zh: "财政释放 51.0B", driver_en: "TGA release 51.0B", walcl_4w_b: 26.0, tga_4w_b: 51.0, rrp_4w_b: -1.1, residual_4w_b: -89.2, opposed: true, combined_as_of: "2026-12-23", combined_b: 2951.8, rrp_as_of: "2026-12-30", rrp_b: 0.6, note_zh: "逆回购余额低", note_en: "Low RRP" },
    forward_tile: { span: "12-28–01-22", tone: "calm", sum4_b: 2.8, week1_b: 46.8, tightest_week: "W3", tightest_start: "2027-01-11", tightest_b: -83.4, sum8_b: 8.3 },
  },
  forward_weeks: Array.from({ length: 8 }, (_, i) => ({ week: `W${i + 1}`, start_date: `2027-01-${String(1 + i * 3).padStart(2, "0")}`, end_date: `2027-01-${String(3 + i * 3).padStart(2, "0")}`, base_b: i === 2 ? -83.4 : 12.0, tight_b: -40, loose_b: 50, tax_spend_b: 10, debt_net_b: 2, cum_base_b: 12 * (i + 1), note: "常规周" })),
  anchors: { tga_start_b: 913.9, targets: [{ label: "基准", value_b: 913.9 }] },
  funding: {
    sofr_pct: 4.21, effr_pct: 4.14, iorb_pct: 4.15, sofr_effr_bp: 7.0, sofr_iorb_bp: 6.0, effr_iorb_bp: -1.0, sofr_p99_bp: 15.0, sofr_tail_bp: 9.0, srf_usage_b: 0.0, srf_7d_b: 0.0, srf_30d_b: 1.2, srf_active: false, target_low_pct: 4.0, target_high_pct: 4.25,
    compare_5d: {
      previous: { count: 5, start: "2026-12-15", end: "2026-12-21", sofr_bp: 3.0, effr_bp: -1.0, basis_bp: 4.0, sofr_peak_bp: 5.0, srf_total_b: 1.0, sofr_p99_bp: 10.0, sofr_tail_bp: 7.0, srf_days: 1, sofr_watch_days: 1 },
      recent: { count: 5, start: "2026-12-22", end: "2026-12-29", sofr_bp: 6.0, effr_bp: -1.0, basis_bp: 7.0, sofr_peak_bp: 8.0, srf_total_b: 0.0, sofr_p99_bp: 15.0, sofr_tail_bp: 9.0, srf_days: 0, sofr_watch_days: 4 },
      baseline: { count: 60, start: "2026-09-25", end: "2026-12-14", sofr_p25_bp: 0.0, sofr_bp: 2.0, sofr_p75_bp: 4.0, effr_p25_bp: -1.0, effr_bp: -1.0, effr_p75_bp: 0.0 },
    },
    persistent_basis: { status: "watch", prior_median_bp: 4.0, recent_median_bp: 7.0, both_positive: true, rrp_b: 0.6, rrp_date: "2026-12-30" },
    segments: { latest: { date: "2026-12-29", tgcr_pct: 4.19, tgcr_p99: 4.23, tgcr_volume_b: 1281, bgcr_pct: 4.19, bgcr_p99: 4.25, bgcr_volume_b: 1308, sofr_pct: 4.21, sofr_p99: 4.30, sofr_volume_b: 3277, sofr_bgcr_bp: 2.0, bgcr_tgcr_bp: 0.0, tgcr_iorb_bp: 4.0 }, history: [{ date: "2026-12-29", sofr_bgcr_bp: 2.0, bgcr_tgcr_bp: 0.0, tgcr_iorb_bp: 4.0 }] },
    transmission: [{ series_id: "DFII10", label_zh: "10 年实际利率", label_en: "10Y Real", is_rate: true, prior_date: "2026-12-22", prior_value: 2.85, date: "2026-12-30", value: 2.90, delta: 5.0, delta_unit: "bp" }],
    series: [{ date: "2026-12-29", sofr_pct: 4.21, effr_pct: 4.14, iorb_pct: 4.15, sofr_effr_bp: 7.0, sofr_iorb_bp: 6.0, effr_iorb_bp: -1.0, sofr_p99_bp: 15.0, sofr_tail_bp: 9.0, sofr_p1: 4.16, sofr_p25: 4.19, sofr_p75: 4.27, sofr_p99: 4.30, sofr_volume_b: 3277, srf_b: 0.0, tga_b: 913.9 }],
  },
  balance_sheet: [{ item_zh: "存款机构准备金余额", item_en: "Reserves", level_b: 2950.4, wow_b: -45.3, role: "measured" }],
  reserves_detail: {
    history: [{ date: "2026-12-23", prior_date: "2026-12-16", current: { walcl: 6758.1, tga: 900.4, rrp: 1.4, reserves: 2950.4 }, prior: { walcl: 6740.0, tga: 880.0, rrp: 2.0, reserves: 2995.7 }, contribution: { walcl: 18.1, tga: -20.4, rrp: 0.6, proxy: -1.7, residual: -43.6, reserves: -45.3 }, opposed: false }],
    weekly_avg: { as_of: "2026-12-23", value_b: 2950.4, wow_b: -45.3, avg4_b: 2961.0, prior4_b: 2958.6, delta4_b: 2.4, delta4_pct: 0.08, delta13_b: -120.0 },
    combined_buffer: { as_of: "2026-12-23", value_b: 2951.8, reserves_b: 2950.4, rrp_b: 1.4, delta_1w_b: -45.9, rrp_low: true },
    tga_target_b: 913.9, tga_target_gap_b: 0.0,
    core_components: [{ code: "WALCL", label_zh: "美联储总资产", label_en: "Fed Assets", as_of: "2026-12-23", value_b: 6758.1, d7_b: 18.1, d7_pct: 0.3, d30_b: 26.0, d30_pct: 0.4, d90_b: -40.0, d90_pct: -0.6 }],
    net_liquidity: { weekly_aligned: { date: "2026-12-23", value_b: 5856.3, walcl_date: "2026-12-23", tga_date: "2026-12-23", rrp_date: "2026-12-23" }, latest_carry_forward: { as_of: "2026-12-30", value_b: 5843.6, walcl_lag_days: 7, walcl_date: "2026-12-23", tga_date: "2026-12-29", rrp_date: "2026-12-30" }, history: [{ date: "2026-12-16", value_b: 5858.0 }, { date: "2026-12-23", value_b: 5856.3 }] },
    dts_ledger: [{ date: "2026-12-29", opening_b: 947.56, deposits_b: 295.60, withdrawals_b: 329.21, closing_b: 913.95, delta_b: -33.61, residual_b: 0.0 }],
  },
  settlements: [{ date: "2027-01-05", security_type: "Bill", gross_issuance_b: 95.0, maturities_b: 82.0, net_settlement_b: 13.0, note_zh: "短债滚动", note_en: "Bill rollover" }],
  policy: {
    implementation: { as_of: "2026-12-29", target_low_pct: 4.0, target_high_pct: 4.25, iorb_pct: 4.15, sofr_pct: 4.21, effr_pct: 4.14, on_rrp_b: 0.6, source_url: "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm" },
    soma: { as_of: "2026-12-23", components: [{ code: "SOMA_TOTAL", label_zh: "合计", label_en: "Total", value_b: 6373.7, as_of: "2026-12-23", d30_b: -16.3, d30_pct: -0.3, d90_b: -46.3, d90_pct: -0.7 }] },
    fed_treasury_ops: { accepted_30d_b: 4.2, latest_accepted_b: 4.2, latest_date: "2026-12-21", recent_results: [{ operation_date: "2026-12-21", settlement_date: "2026-12-22", operation_type: "Outright Bill Purchase", maturity_range: "2027-01-21 – 2027-04-15", submitted_b: 41.36, accepted_b: 4.20 }] },
    stock_structure: { as_of: "2026-11-30", bills_share_pct: 23.41, coupons_share_pct: 67.73, bills_band_position: "above", components: [{ code: "TSY_MSPD_BILLS", label_zh: "短债 Bills", label_en: "Bills", value_b: 7608.6, share_pct: 23.41, as_of: "2026-11-30" }] },
    buybacks: { accepted_30d_b: 6.0, latest_accepted_b: 6.0, latest_date: "2026-12-22", recent_results: [{ operation_date: "2026-12-22", settlement_date: "2026-12-23", operation_type: "Liquidity Support", security_type: "Nominal Coupons", maturity_bucket: "10Y to 20Y", max_par_b: 6.0, offered_b: 74.1, accepted_b: 6.0 }] },
    fomc_diff: { prev_meeting: "2026-10-28", curr_meeting: "2026-12-09", paragraphs: [{ status: "added", text: "Target range lowered." }] },
  },
  rules: [{ code: "ON_RRP_LOW", status: "watch", target_tab: "balance", label_zh: "ON RRP 缓冲垫", label_en: "ON RRP Buffer", value: "$0.6B", detail_zh: "低于 $50B", detail_en: "Below $50B", threshold_zh: "< $50B", threshold_en: "< $50B" }],
  coverage: { stats: { common_rate_days: 81, reconciled_weeks: 12, settlement_rows: 1 }, feeds: [{ id: "nyfed_sofr", name_zh: "纽约联储 SOFR", name_en: "NY Fed SOFR", status: "ok", count: 81, latest_date: "2026-12-29", url: "https://markets.newyorkfed.org/" }] },
};
await renderLiquidityView(root, ++state.renderGeneration);
assert.deepEqual(
  root.querySelector(".lq-tabs").children.map(b => b.textContent),
  ["资金前瞻", "融资压力", "准备金与缓冲", "结算前瞻", "政策与操作", "规则提醒", "覆盖与来源"],
);
assert.match(root.querySelector(".lq-assessment").textContent, /近四周流动性总览.*边际偏紧.*融资价格.*银行准备金.*资金来源与缓冲.*未来四周/);
for (const tabName of ["融资压力", "准备金与缓冲", "结算前瞻", "政策与操作", "规则提醒", "覆盖与来源"]) {
  click(root.querySelector(".lq-tabs"), tabName);
  assert.equal(root.querySelectorAll("[style]").length, 0);
}
click(root.querySelector(".lq-tabs"), "政策与操作");
assert.match(root.textContent, /SOMA 证券持仓.*FOMC 声明段落对比.*Target range lowered\..*MSPD Table 1.*高于区间.*财政部国债买回/);
click(root.querySelector(".lq-tabs"), "规则提醒");
click(root, "查看证据 →");
assert.equal(root.querySelector(".lq-tabs").querySelector('[aria-pressed="true"]').textContent, "准备金与缓冲");
assert.match(root.textContent, /周三余额核账.*Net Liquidity.*财政部现金日账/);
state.locale = "en";
