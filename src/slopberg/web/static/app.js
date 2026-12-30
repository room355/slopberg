const I18N = {
  en: {
    nav_signals: "Signals",
    nav_portfolio: "Portfolio",
    nav_company: "Company",
    nav_market: "Market & Macro",
    nav_health: "Data Health",
    lbl_engine: "Signal Engine",
    lbl_shadow: "Show shadow comparisons",
    lbl_locale: "Language",
    lbl_mcp: "MCP Tools (Read-Only)",
    btn_refresh: "Refresh",
    btn_close: "Close",
    title_signals: "Signal Board",
    title_portfolio: "Portfolio Overview",
    title_company: "Company Research",
    title_market: "Market Risk & Macro",
    title_health: "Data & Engine Health",
    kpi_actionable: "Actionable",
    kpi_vetoed: "Veto-Blocked",
    kpi_watch: "Watch",
    kpi_quiet: "Quiet / N/A",
    kpi_positions: "Positions",
    kpi_currency: "Currency",
    kpi_total_value: "Total Value",
    kpi_unrealized_pnl: "Unrealized P&L",
    filter_all: "All Sides",
    filter_buy: "Buy / Entry",
    filter_trim: "Trim / Risk",
    filter_actionable: "Actionable only",
    shadow_section: "Shadow Engine Comparisons (non-notifying)",
    ladder_label: "Severity Ladder",
    no_signals: "No signal evaluations match the current filter.",
    unavailable_banner: "Data is unavailable for this view.",
    privacy_redacted: "Portfolio data is hidden under the active server privacy mode.",
    privacy_hint: "Start the server on localhost with --privacy-mode analytics (weights only) or personal (full values) to enable this view.",
    select_symbol: "Select Instrument",
    price_chart: "Price History (Daily Close)",
    valuation_card: "Valuation & Fair Value Range",
    fundamentals_card: "Point-in-Time Fundamentals",
    calls_card: "Earnings Call Quarters",
    signals_card: "Dynamic Signal Evaluation",
    asset_weights: "Asset-Class Allocation",
    holdings_table: "Holdings",
    nav_chart: "Portfolio NAV History",
    market_breadth: "Market Breadth",
    macro_table: "Macro Series (Latest PIT Observations)",
    datasets_card: "Datasets",
    engines_card: "Registered Signal Engines",
    col_symbol: "Symbol",
    col_asset_class: "Asset Class",
    col_sector: "Sector",
    col_weight: "Weight",
    col_market_value: "Market Value",
    col_pnl: "Unrealized P&L",
    col_period_end: "Period End",
    col_type: "Type",
    col_rev_yoy: "Rev YoY",
    col_fcf_yoy: "FCF YoY",
    col_eps: "Diluted EPS",
    col_filing_ref: "Filing Ref",
    col_quarter: "Quarter",
    col_event_time: "Event Time",
    col_turns: "Turns",
    col_series: "Series",
    col_obs_date: "Observation Date",
    col_value: "Value",
    col_unit: "Unit",
    col_dataset: "Dataset",
    col_status: "Status",
    col_reason: "Reason",
    col_as_of: "As Of",
    col_records: "Records",
    col_detail: "Detail",
    col_engine_id: "Engine ID",
    col_version: "Version",
    col_sides: "Sides",
    col_min_bars: "Min Bars",
    col_source: "Source",
    redacted_val: "redacted",
    no_instruments: "No instruments available.",
    no_market: "No market risk or macro observations loaded yet.",
    provider_prefix: "provider",
    mcp_cli_example: "CLI Invocation Example",
    mcp_input_schema: "Input Schema",
    mcp_output_schema: "Output Schema",
    copy_btn: "Copy CLI Command",
    copied: "Copied",
    loading: "Loading…",
  },
  "zh-CN": {
    nav_signals: "信号看板",
    nav_portfolio: "组合概览",
    nav_company: "公司研究",
    nav_market: "市场与宏观",
    nav_health: "数据状态",
    lbl_engine: "主信号引擎",
    lbl_shadow: "显示影子对比引擎",
    lbl_locale: "界面语言",
    lbl_mcp: "MCP 工具（只读）",
    btn_refresh: "刷新",
    btn_close: "关闭",
    title_signals: "策略信号看板",
    title_portfolio: "组合与资产分布",
    title_company: "个股基本面与信号",
    title_market: "市场风险与宏观",
    title_health: "数据源与引擎健康",
    kpi_actionable: "可执行信号",
    kpi_vetoed: "已熔断",
    kpi_watch: "观察名单",
    kpi_quiet: "静默 / 不适用",
    kpi_positions: "持仓数量",
    kpi_currency: "结算币种",
    kpi_total_value: "组合总市值",
    kpi_unrealized_pnl: "未实现盈亏",
    filter_all: "全部方向",
    filter_buy: "买入 / 关注",
    filter_trim: "减仓 / 风控",
    filter_actionable: "仅看可执行",
    shadow_section: "影子对比引擎（不触发通知）",
    ladder_label: "信号强度阶梯",
    no_signals: "当前筛选条件下暂无信号评估。",
    unavailable_banner: "当前视图数据暂不可用。",
    privacy_redacted: "当前服务端隐私级别已隐藏持仓数据。",
    privacy_hint: "如需查看组合权重或金额，请在本机使用 --privacy-mode analytics 或 personal 重启服务。",
    select_symbol: "选择标的",
    price_chart: "日线收盘走势",
    valuation_card: "估值与合理区间",
    fundamentals_card: "历史时点基本面",
    calls_card: "财报电话会季度",
    signals_card: "动态多因子信号",
    asset_weights: "资产大类配置",
    holdings_table: "持仓明细",
    nav_chart: "组合净值曲线",
    market_breadth: "市场宽度",
    macro_table: "宏观序列（最新 PIT 观测）",
    datasets_card: "数据集健康状态",
    engines_card: "已注册信号引擎",
    col_symbol: "标的",
    col_asset_class: "资产类别",
    col_sector: "行业",
    col_weight: "权重",
    col_market_value: "市值",
    col_pnl: "未实现盈亏",
    col_period_end: "报告期末",
    col_type: "周期",
    col_rev_yoy: "营收同比",
    col_fcf_yoy: "自由现金流同比",
    col_eps: "稀释 EPS",
    col_filing_ref: "申报编号",
    col_quarter: "季度",
    col_event_time: "会议时间",
    col_turns: "发言段数",
    col_series: "序列 ID",
    col_obs_date: "观测日期",
    col_value: "数值",
    col_unit: "单位",
    col_dataset: "数据集",
    col_status: "状态",
    col_reason: "原因代码",
    col_as_of: "截止日期",
    col_records: "记录数",
    col_detail: "说明",
    col_engine_id: "引擎 ID",
    col_version: "版本",
    col_sides: "方向",
    col_min_bars: "最少 K 线",
    col_source: "来源",
    redacted_val: "已脱敏",
    no_instruments: "暂无可用标的。",
    no_market: "暂未加载市场风险或宏观观测数据。",
    provider_prefix: "数据源",
    mcp_cli_example: "CLI 调用示例",
    mcp_input_schema: "输入 Schema",
    mcp_output_schema: "输出 Schema",
    copy_btn: "复制 CLI 命令",
    copied: "已复制",
    loading: "读取中…",
  },
};

const MCP_CLI_EXAMPLES = {
  get_data_status: {},
  list_instruments: { limit: 50 },
  get_time_series: { dataset: "prices", symbols: ["AAPL"], interval: "1d", limit: 60 },
  get_fundamentals: { symbols: ["AAPL"], period_type: "quarterly", periods: 4 },
  get_portfolio: { view: "overview" },
  get_research: { view: "scan" },
  get_earnings_call_evidence: { mode: "catalog" },
  get_events: { event_types: ["signals"] },
};

const state = {
  view: "signals",
  locale: "en",
  meta: null,
  tools: [],
  instruments: [],
  selectedEngine: null,
  includeCompare: true,
  sideFilter: "all",
  actionableOnly: false,
  selectedSymbol: null,
  renderGeneration: 0,
};

function tr(key) {
  const dict = I18N[state.locale] || I18N.en;
  return dict[key] || I18N.en[key] || key;
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined) continue;
    if (k === "class") node.className = v;
    else if (k === "onclick") node.addEventListener("click", v);
    else if (k === "onchange") node.addEventListener("change", v);
    else node.setAttribute(k, String(v));
  }
  for (const child of children) {
    if (child === null || child === undefined) continue;
    if (typeof child === "string" || typeof child === "number") {
      node.appendChild(document.createTextNode(String(child)));
    } else {
      node.appendChild(child);
    }
  }
  return node;
}

async function fetchJson(url) {
  const resp = await fetch(url, { headers: { Accept: "application/json" } });
  const text = await resp.text();
  try {
    return { ok: resp.ok, status: resp.status, data: JSON.parse(text) };
  } catch {
    return {
      ok: false,
      status: resp.status,
      data: {
        status: "error",
        reason_code: `HTTP_${resp.status}`,
        warnings: [resp.statusText || "Server returned non-JSON response."],
        data: null,
      },
    };
  }
}

function isErrorEnvelope(ok, env) {
  return !ok || !env || ["error", "invalid_arguments", "unavailable", "permission_denied"].includes(env.status);
}

function renderStatusBanner(env) {
  const warnings = Array.isArray(env && env.warnings) && env.warnings.length > 0 ? env.warnings.join(" ") : tr("unavailable_banner");
  const code = (env && env.reason_code) || "UNAVAILABLE";
  return el(
    "div",
    { class: "banner-box" },
    el("div", {}, `[${code}] ${warnings}`),
  );
}

function fmtNum(val, digits = 2, suffix = "") {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  return `${Number(val).toLocaleString(undefined, { maximumFractionDigits: digits, minimumFractionDigits: 0 })}${suffix}`;
}

function fmtPct(ratio, alreadyPct = false) {
  if (ratio === null || ratio === undefined) return "—";
  const num = alreadyPct ? Number(ratio) : Number(ratio) * 100;
  return `${num.toFixed(2)}%`;
}

function renderSvgLineChart(points, valueKey, dateKey, strokeColor = "#f5a623") {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 640 180");
  svg.setAttribute("class", "chart-svg");
  const valid = points.filter((p) => typeof p[valueKey] === "number");
  if (valid.length < 2) {
    const txt = document.createElementNS(ns, "text");
    txt.setAttribute("x", "16");
    txt.setAttribute("y", "90");
    txt.setAttribute("fill", "#8b98ab");
    txt.textContent = "Insufficient time-series points.";
    svg.appendChild(txt);
    return svg;
  }
  const vals = valid.map((p) => p[valueKey]);
  const minV = Math.min(...vals);
  const maxV = Math.max(...vals);
  const span = maxV - minV || 1;
  const padL = 54;
  const padR = 16;
  const padT = 14;
  const padB = 26;
  const w = 640 - padL - padR;
  const h = 180 - padT - padB;

  for (const frac of [0, 0.5, 1]) {
    const y = padT + h * (1 - frac);
    const grid = document.createElementNS(ns, "line");
    grid.setAttribute("x1", String(padL));
    grid.setAttribute("x2", String(padL + w));
    grid.setAttribute("y1", String(y));
    grid.setAttribute("y2", String(y));
    grid.setAttribute("stroke", "#252e3b");
    grid.setAttribute("stroke-dasharray", "3 3");
    svg.appendChild(grid);

    const lbl = document.createElementNS(ns, "text");
    lbl.setAttribute("x", "4");
    lbl.setAttribute("y", String(y + 4));
    lbl.setAttribute("fill", "#8b98ab");
    lbl.setAttribute("font-size", "10");
    lbl.setAttribute("font-family", "monospace");
    lbl.textContent = (minV + span * frac).toFixed(2);
    svg.appendChild(lbl);
  }

  const coords = valid.map((p, i) => {
    const x = padL + (i / (valid.length - 1)) * w;
    const y = padT + (1 - (p[valueKey] - minV) / span) * h;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  const poly = document.createElementNS(ns, "polyline");
  poly.setAttribute("fill", "none");
  poly.setAttribute("stroke", strokeColor);
  poly.setAttribute("stroke-width", "2");
  poly.setAttribute("points", coords.join(" "));
  svg.appendChild(poly);

  for (const [idx, anchor] of [[0, "start"], [valid.length - 1, "end"]]) {
    const x = idx === 0 ? padL : padL + w;
    const lbl = document.createElementNS(ns, "text");
    lbl.setAttribute("x", String(x));
    lbl.setAttribute("y", "174");
    lbl.setAttribute("text-anchor", anchor);
    lbl.setAttribute("fill", "#8b98ab");
    lbl.setAttribute("font-size", "10");
    lbl.setAttribute("font-family", "monospace");
    lbl.textContent = valid[idx][dateKey] || "";
    svg.appendChild(lbl);
  }
  return svg;
}

function renderSignalCard(ev) {
  const hasVeto = Array.isArray(ev.vetoes) && ev.vetoes.some((v) => v.blocks_action);
  const tierClass = hasVeto
    ? "tier-veto"
    : ev.action_tier === "actionable"
      ? "tier-actionable"
      : ev.action_tier === "watch"
        ? "tier-watch"
        : "";
  const tierPillClass = hasVeto
    ? "pill-red"
    : ev.action_tier === "actionable"
      ? "pill-green"
      : ev.action_tier === "watch"
        ? "pill-amber"
        : "pill-muted";

  const head = el(
    "div",
    { class: "signal-head" },
    el(
      "div",
      {},
      el(
        "button",
        {
          class: "sym-link",
          onclick: () => {
            state.selectedSymbol = ev.symbol;
            switchView("company");
          },
        },
        ev.symbol,
      ),
      " ",
      el("span", { class: "pill pill-blue" }, ev.side.toUpperCase()),
      " ",
      el("span", { class: "pill pill-muted" }, `r=${ev.severity_rank}`),
    ),
    el("span", { class: `pill ${tierPillClass}` }, hasVeto ? "VETO" : ev.action_tier.toUpperCase()),
  );

  const children = [
    head,
    el("div", { class: "signal-summary" }, `${ev.label} — ${ev.summary}`),
  ];

  if (ev.guidance) {
    children.push(el("div", { class: "signal-guidance" }, ev.guidance));
  }

  if (Array.isArray(ev.vetoes) && ev.vetoes.length > 0) {
    const vetoLines = ev.vetoes.map((v) => `[${v.code}] ${v.label}: ${v.reason}`).join(" | ");
    children.push(el("div", { class: "veto-banner" }, vetoLines));
  }

  if (Array.isArray(ev.factors) && ev.factors.length > 0) {
    const chips = ev.factors.map((f) => {
      const valStr = f.value === null || f.value === undefined ? f.state : `${f.value}${f.unit ? " " + f.unit : ""}`;
      return el(
        "span",
        { class: `factor-chip factor-${f.state}`, title: f.explanation || "" },
        `${f.label}: ${valStr}`,
      );
    });
    children.push(el("div", { class: "factor-list" }, ...chips));
  }

  if (Array.isArray(ev.ladder) && ev.ladder.length > 0) {
    const list = el(
      "div",
      { class: "signal-guidance" },
      ...ev.ladder.map((step) => el("div", {}, `r=${step.rank} [${step.status}] ${step.label}: ${step.condition}`)),
    );
    children.push(el("details", { class: "ladder-box" }, el("summary", {}, `${tr("ladder_label")} (${ev.ladder.length})`), list));
  }

  return el("article", { class: `signal-card ${tierClass}` }, ...children);
}

function updateChromeLabels() {
  document.documentElement.lang = state.locale;
  document.getElementById("nav-signals").textContent = tr("nav_signals");
  document.getElementById("nav-portfolio").textContent = tr("nav_portfolio");
  document.getElementById("nav-company").textContent = tr("nav_company");
  document.getElementById("nav-market").textContent = tr("nav_market");
  document.getElementById("nav-health").textContent = tr("nav_health");
  document.getElementById("lbl-engine").textContent = tr("lbl_engine");
  document.getElementById("lbl-shadow").textContent = tr("lbl_shadow");
  document.getElementById("lbl-locale").textContent = tr("lbl_locale");
  document.getElementById("lbl-mcp").textContent = tr("lbl_mcp");
  document.getElementById("btn-refresh").textContent = tr("btn_refresh");
  document.getElementById("mcp-modal-close").textContent = tr("btn_close");
  if (state.meta) {
    document.getElementById("provider-badge").textContent = `${tr("provider_prefix")}: ${state.meta.provider_id}`;
  }
  for (const btn of document.querySelectorAll(".seg-btn")) {
    btn.classList.toggle("active", btn.dataset.locale === state.locale);
  }
}

async function renderSignalsView(root, gen) {
  document.getElementById("view-title").textContent = tr("title_signals");
  const qs = new URLSearchParams({
    side: state.sideFilter,
    actionable_only: String(state.actionableOnly),
    include_comparisons: String(state.includeCompare),
  });
  if (state.selectedEngine) qs.set("engine_id", state.selectedEngine);
  const { ok, data: env } = await fetchJson(`/api/signals?${qs.toString()}`);
  if (gen !== state.renderGeneration) return;

  if (isErrorEnvelope(ok, env)) {
    document.getElementById("view-subtitle").textContent = `${env.reason_code || "ERROR"} · privacy ${env.privacy_mode || "—"}`;
    root.replaceChildren(renderStatusBanner(env));
    return;
  }

  const payload = env.data || {};
  const sum = payload.summary || {};
  document.getElementById("view-subtitle").textContent =
    `as_of ${env.as_of || "—"} · engine ${payload.primary_engine_id || state.selectedEngine || "—"} · privacy ${env.privacy_mode}`;

  root.replaceChildren(
    el(
      "div",
      { class: "kpi-grid" },
      el("div", { class: "card" }, el("div", { class: "card-title" }, tr("kpi_actionable")), el("div", { class: "kpi-value" }, sum.actionable_count ?? 0)),
      el("div", { class: "card" }, el("div", { class: "card-title" }, tr("kpi_vetoed")), el("div", { class: "kpi-value" }, sum.vetoed_actionable_count ?? 0)),
      el("div", { class: "card" }, el("div", { class: "card-title" }, tr("kpi_watch")), el("div", { class: "kpi-value" }, sum.watch_count ?? 0)),
      el("div", { class: "card" }, el("div", { class: "card-title" }, tr("kpi_quiet")), el("div", { class: "kpi-value" }, sum.quiet_count ?? 0)),
    ),
  );

  const sideSelect = el(
    "select",
    {
      class: "select-input",
      onchange: (e) => {
        state.sideFilter = e.target.value;
        renderCurrentView();
      },
    },
    el("option", { value: "all" }, tr("filter_all")),
    el("option", { value: "buy" }, tr("filter_buy")),
    el("option", { value: "trim" }, tr("filter_trim")),
  );
  sideSelect.value = state.sideFilter;
  sideSelect.style.width = "160px";

  const actCheck = el("input", {
    type: "checkbox",
    onchange: (e) => {
      state.actionableOnly = e.target.checked;
      renderCurrentView();
    },
  });
  actCheck.checked = state.actionableOnly;

  root.appendChild(
    el("div", { class: "filter-bar" }, sideSelect, el("label", { class: "toggle-row" }, actCheck, tr("filter_actionable"))),
  );

  const rows = payload.primary || [];
  if (rows.length === 0) {
    root.appendChild(el("div", { class: "card" }, tr("no_signals")));
  } else {
    root.appendChild(el("div", { class: "signal-grid" }, ...rows.map(renderSignalCard)));
  }

  const comps = payload.comparisons || {};
  const compIds = Object.keys(comps);
  if (state.includeCompare && compIds.length > 0) {
    root.appendChild(el("div", { class: "card-title" }, tr("shadow_section")));
    for (const cid of compIds) {
      const cRows = comps[cid] || [];
      root.appendChild(
        el(
          "div",
          { class: "card" },
          el("div", { class: "card-title" }, `${cid} (${cRows.length})`),
          el("div", { class: "signal-grid" }, ...cRows.map(renderSignalCard)),
        ),
      );
    }
  }
}

async function renderPortfolioView(root, gen) {
  document.getElementById("view-title").textContent = tr("title_portfolio");
  const { ok, status, data: env } = await fetchJson("/api/portfolio?view=overview");
  if (gen !== state.renderGeneration) return;
  document.getElementById("view-subtitle").textContent = `as_of ${env.as_of || "—"} · privacy ${env.privacy_mode || "—"}`;

  if (status === 403 || env.status === "permission_denied") {
    root.replaceChildren(
      el(
        "div",
        { class: "banner-box" },
        el("div", {}, tr("privacy_redacted")),
        el("div", { class: "signal-guidance" }, tr("privacy_hint")),
      ),
    );
    return;
  }

  if (isErrorEnvelope(ok, env) || env.status === "empty") {
    root.replaceChildren(renderStatusBanner(env));
    return;
  }

  const d = env.data || {};
  const histResp = await fetchJson("/api/portfolio?view=history&limit=250");
  if (gen !== state.renderGeneration) return;
  const histPoints = (histResp.ok && histResp.data && histResp.data.data && histResp.data.data.points) || [];

  const kpis = [
    el("div", { class: "card" }, el("div", { class: "card-title" }, tr("kpi_positions")), el("div", { class: "kpi-value" }, d.position_count ?? 0)),
    el("div", { class: "card" }, el("div", { class: "card-title" }, tr("kpi_currency")), el("div", { class: "kpi-value" }, d.currency || "USD")),
  ];
  if (d.total_value !== null && d.total_value !== undefined) {
    kpis.push(el("div", { class: "card" }, el("div", { class: "card-title" }, tr("kpi_total_value")), el("div", { class: "kpi-value" }, `$${fmtNum(d.total_value, 2)}`)));
    kpis.push(el("div", { class: "card" }, el("div", { class: "card-title" }, tr("kpi_unrealized_pnl")), el("div", { class: "kpi-value" }, `$${fmtNum(d.unrealized_pnl, 2)}`)));
  }

  const frag = [el("div", { class: "kpi-grid" }, ...kpis)];
  if (histPoints.length >= 2) {
    frag.push(
      el(
        "div",
        { class: "card" },
        el("div", { class: "card-title" }, tr("nav_chart")),
        el("div", { class: "chart-wrap" }, renderSvgLineChart(histPoints, "nav_index", "as_of", "#3ddc97")),
      ),
    );
  }

  const acWeights = d.asset_class_weights || {};
  const acTable = el(
    "table",
    { class: "data-table" },
    el("thead", {}, el("tr", {}, el("th", {}, tr("col_asset_class")), el("th", { class: "num" }, tr("col_weight")))),
    el(
      "tbody",
      {},
      ...Object.entries(acWeights)
        .sort((a, b) => b[1] - a[1])
        .map(([k, v]) => el("tr", {}, el("td", {}, k), el("td", { class: "num" }, fmtPct(v)))),
    ),
  );
  frag.push(el("div", { class: "card" }, el("div", { class: "card-title" }, tr("asset_weights")), acTable));

  const positions = d.positions || [];
  if (positions.length > 0) {
    const posTable = el(
      "table",
      { class: "data-table" },
      el(
        "thead",
        {},
        el(
          "tr",
          {},
          el("th", {}, tr("col_symbol")),
          el("th", {}, tr("col_asset_class")),
          el("th", {}, tr("col_sector")),
          el("th", { class: "num" }, tr("col_weight")),
          el("th", { class: "num" }, tr("col_market_value")),
          el("th", { class: "num" }, tr("col_pnl")),
        ),
      ),
      el(
        "tbody",
        {},
        ...positions.map((p) =>
          el(
            "tr",
            {},
            el(
              "td",
              {},
              el(
                "button",
                {
                  class: "sym-link",
                  onclick: () => {
                    state.selectedSymbol = p.symbol;
                    switchView("company");
                  },
                },
                p.symbol,
              ),
            ),
            el("td", {}, p.asset_class),
            el("td", {}, p.sector),
            el("td", { class: "num" }, fmtPct(p.weight)),
            el("td", { class: "num" }, p.market_value != null ? `$${fmtNum(p.market_value, 2)}` : tr("redacted_val")),
            el("td", { class: "num" }, p.unrealized_pnl != null ? `$${fmtNum(p.unrealized_pnl, 2)}` : tr("redacted_val")),
          ),
        ),
      ),
    );
    frag.push(el("div", { class: "card" }, el("div", { class: "card-title" }, tr("holdings_table")), posTable));
  }

  root.replaceChildren(...frag);
}

async function renderCompanyView(root, gen) {
  document.getElementById("view-title").textContent = tr("title_company");
  if (!state.selectedSymbol && state.instruments.length > 0) {
    const firstNonCash = state.instruments.find((i) => i.asset_class !== "cash_equivalent") || state.instruments[0];
    state.selectedSymbol = firstNonCash.symbol;
  }
  if (!state.selectedSymbol) {
    root.replaceChildren(el("div", { class: "card" }, tr("no_instruments")));
    return;
  }

  const picker = el(
    "select",
    {
      class: "select-input",
      onchange: (e) => {
        state.selectedSymbol = e.target.value;
        renderCurrentView();
      },
    },
    ...state.instruments.map((inst) => el("option", { value: inst.symbol }, `${inst.symbol} · ${inst.name} (${inst.asset_class})`)),
  );
  picker.value = state.selectedSymbol;
  picker.style.maxWidth = "380px";

  const qs = new URLSearchParams({ include_comparisons: String(state.includeCompare) });
  if (state.selectedEngine) qs.set("engine_id", state.selectedEngine);
  const { ok, data: bundle } = await fetchJson(`/api/ticker/${encodeURIComponent(state.selectedSymbol)}?${qs.toString()}`);
  if (gen !== state.renderGeneration) return;

  if (isErrorEnvelope(ok, bundle)) {
    root.replaceChildren(
      el("div", { class: "filter-bar" }, el("span", { class: "sidebar-label" }, tr("select_symbol")), picker),
      renderStatusBanner(bundle),
    );
    return;
  }

  const rData = (bundle.research && bundle.research.data) || {};
  const inst = rData.instrument || {};
  const latestBar = rData.latest_bar || {};
  const val = rData.valuation || {};
  const pricePts = (bundle.prices && bundle.prices.data && bundle.prices.data.points) || [];
  const fundRows = (bundle.fundamentals && bundle.fundamentals.data && bundle.fundamentals.data.records) || [];
  const callQuarters = (bundle.earnings_calls && bundle.earnings_calls.data && bundle.earnings_calls.data.quarters) || [];
  const evals = (rData.signals && rData.signals.evaluations) || [];
  const comparisons = (rData.signals && rData.signals.comparisons) || {};

  document.getElementById("view-subtitle").textContent =
    `${state.selectedSymbol} · ${inst.sector || "—"} · ${inst.asset_class || "—"} · as_of ${bundle.as_of || "—"}`;

  const nodes = [
    el("div", { class: "filter-bar" }, el("span", { class: "sidebar-label" }, tr("select_symbol")), picker),
    el(
      "div",
      { class: "card" },
      el("div", { class: "card-title" }, `${tr("price_chart")} — Close: ${latestBar.available ? fmtNum(latestBar.close, 2) : "—"}`),
      el("div", { class: "chart-wrap" }, renderSvgLineChart(pricePts, "close", "date", "#f5a623")),
    ),
  ];

  if (val.available) {
    const valBlock = el(
      "div",
      { class: "card" },
      el("div", { class: "card-title" }, tr("valuation_card")),
      el(
        "div",
        { class: "kpi-grid" },
        el("div", {}, el("div", { class: "card-title" }, "P/E (TTM)"), el("div", { class: "kpi-value" }, fmtNum(val.pe_ttm, 1, "x"))),
        el("div", {}, el("div", { class: "card-title" }, "3Y P/E Pct"), el("div", { class: "kpi-value" }, fmtNum(val.pe_percentile_3y, 0, "%"))),
        el("div", {}, el("div", { class: "card-title" }, "Fair Value Range"), el("div", { class: "kpi-value" }, `${fmtNum(val.fair_value_low, 0)}–${fmtNum(val.fair_value_high, 0)}`)),
      ),
    );
    if (latestBar.available && val.fair_value_low != null && val.fair_value_high > val.fair_value_low) {
      const pos = Math.max(0, Math.min(100, ((latestBar.close - val.fair_value_low) / (val.fair_value_high - val.fair_value_low)) * 100));
      const marker = el("div", { class: "range-marker" });
      marker.style.left = `calc(${pos.toFixed(1)}% - 2px)`;
      valBlock.appendChild(el("div", { class: "range-bar" }, marker));
    }
    nodes.push(valBlock);
  }

  nodes.push(
    el(
      "div",
      { class: "card" },
      el("div", { class: "card-title" }, `${tr("signals_card")} (${(rData.signals && rData.signals.primary_engine_id) || "—"})`),
      evals.length ? el("div", { class: "signal-grid" }, ...evals.map(renderSignalCard)) : el("div", {}, tr("no_signals")),
    ),
  );

  const compIds = Object.keys(comparisons);
  if (state.includeCompare && compIds.length > 0) {
    for (const cid of compIds) {
      const cRows = comparisons[cid] || [];
      if (cRows.length === 0) continue;
      nodes.push(
        el(
          "div",
          { class: "card" },
          el("div", { class: "card-title" }, `${tr("shadow_section")}: ${cid}`),
          el("div", { class: "signal-grid" }, ...cRows.map(renderSignalCard)),
        ),
      );
    }
  }

  if (fundRows.length > 0) {
    nodes.push(
      el(
        "div",
        { class: "card" },
        el("div", { class: "card-title" }, tr("fundamentals_card")),
        el(
          "table",
          { class: "data-table" },
          el(
            "thead",
            {},
            el(
              "tr",
              {},
              el("th", {}, tr("col_period_end")),
              el("th", {}, tr("col_type")),
              el("th", { class: "num" }, tr("col_rev_yoy")),
              el("th", { class: "num" }, tr("col_fcf_yoy")),
              el("th", { class: "num" }, tr("col_eps")),
              el("th", {}, tr("col_filing_ref")),
            ),
          ),
          el(
            "tbody",
            {},
            ...fundRows.map((f) =>
              el(
                "tr",
                {},
                el("td", {}, f.period_end),
                el("td", {}, f.period_type),
                el("td", { class: "num" }, fmtPct(f.revenue_yoy_pct, true)),
                el("td", { class: "num" }, fmtPct(f.fcf_yoy_pct, true)),
                el("td", { class: "num" }, fmtNum(f.diluted_eps, 2)),
                el("td", {}, f.filing_ref || "—"),
              ),
            ),
          ),
        ),
      ),
    );
  }

  if (callQuarters.length > 0) {
    nodes.push(
      el(
        "div",
        { class: "card" },
        el("div", { class: "card-title" }, tr("calls_card")),
        el(
          "table",
          { class: "data-table" },
          el("thead", {}, el("tr", {}, el("th", {}, tr("col_quarter")), el("th", {}, tr("col_event_time")), el("th", { class: "num" }, tr("col_turns")))),
          el(
            "tbody",
            {},
            ...callQuarters.map((q) => el("tr", {}, el("td", {}, q.period), el("td", {}, q.event_time), el("td", { class: "num" }, q.turn_count))),
          ),
        ),
      ),
    );
  }

  root.replaceChildren(...nodes);
}

async function renderMarketView(root, gen) {
  document.getElementById("view-title").textContent = tr("title_market");
  const { ok, data: bundle } = await fetchJson("/api/market");
  if (gen !== state.renderGeneration) return;

  if (isErrorEnvelope(ok, bundle)) {
    root.replaceChildren(renderStatusBanner(bundle));
    return;
  }

  const mData = (bundle.market && bundle.market.data) || {};
  document.getElementById("view-subtitle").textContent = `as_of ${bundle.as_of || "—"} · privacy ${bundle.privacy_mode}`;

  const nodes = [];
  if (mData.vix) {
    nodes.push(
      el(
        "div",
        { class: "kpi-grid" },
        el("div", { class: "card" }, el("div", { class: "card-title" }, "VIX"), el("div", { class: "kpi-value" }, fmtNum(mData.vix.vix, 2))),
        el("div", { class: "card" }, el("div", { class: "card-title" }, "VIX3M"), el("div", { class: "kpi-value" }, fmtNum(mData.vix.vix3m, 2))),
        el("div", { class: "card" }, el("div", { class: "card-title" }, "Term Ratio"), el("div", { class: "kpi-value" }, fmtNum(mData.vix.vix_term_ratio, 3))),
        el("div", { class: "card" }, el("div", { class: "card-title" }, "Regime"), el("div", { class: "kpi-value" }, mData.vix.regime || "—")),
      ),
    );
  }
  if (mData.breadth) {
    nodes.push(
      el(
        "div",
        { class: "card" },
        el("div", { class: "card-title" }, tr("market_breadth")),
        el(
          "div",
          { class: "kpi-grid" },
          el("div", {}, el("div", { class: "card-title" }, "SPX > SMA50"), el("div", { class: "kpi-value" }, fmtNum(mData.breadth.spx_above_sma50_pct, 1, "%"))),
          el("div", {}, el("div", { class: "card-title" }, "SPX > SMA200"), el("div", { class: "kpi-value" }, fmtNum(mData.breadth.spx_above_sma200_pct, 1, "%"))),
          el("div", {}, el("div", { class: "card-title" }, "NDX > SMA50"), el("div", { class: "kpi-value" }, fmtNum(mData.breadth.ndx_above_sma50_pct, 1, "%"))),
          el("div", {}, el("div", { class: "card-title" }, "NDX > SMA200"), el("div", { class: "kpi-value" }, fmtNum(mData.breadth.ndx_above_sma200_pct, 1, "%"))),
        ),
      ),
    );
  }

  const allMacro = { ...(mData.macro_rates || {}), ...(mData.macro_indicators || {}) };
  const macroEntries = Object.entries(allMacro);
  if (macroEntries.length > 0) {
    nodes.push(
      el(
        "div",
        { class: "card" },
        el("div", { class: "card-title" }, tr("macro_table")),
        el(
          "table",
          { class: "data-table" },
          el("thead", {}, el("tr", {}, el("th", {}, tr("col_series")), el("th", {}, tr("col_obs_date")), el("th", { class: "num" }, tr("col_value")), el("th", {}, tr("col_unit")))),
          el(
            "tbody",
            {},
            ...macroEntries.map(([sid, pt]) =>
              el("tr", {}, el("td", {}, sid), el("td", {}, pt.observation_date), el("td", { class: "num" }, fmtNum(pt.value, 3)), el("td", {}, pt.unit || "")),
            ),
          ),
        ),
      ),
    );
  }

  if (nodes.length === 0) {
    nodes.push(el("div", { class: "card" }, tr("no_market")));
  }
  root.replaceChildren(...nodes);
}

async function renderHealthView(root, gen) {
  document.getElementById("view-title").textContent = tr("title_health");
  const { ok, data: env } = await fetchJson("/api/health");
  if (gen !== state.renderGeneration) return;

  if (isErrorEnvelope(ok, env)) {
    root.replaceChildren(renderStatusBanner(env));
    return;
  }

  const d = env.data || {};
  const datasets = Object.values(d.datasets || {});
  const engines = (d.signals && d.signals.engines) || [];
  document.getElementById("view-subtitle").textContent = `${tr("provider_prefix")} ${d.provider_id || "—"} · privacy ${env.privacy_mode}`;

  const dsTable = el(
    "table",
    { class: "data-table" },
    el("thead", {}, el("tr", {}, el("th", {}, tr("col_dataset")), el("th", {}, tr("col_status")), el("th", {}, tr("col_reason")), el("th", {}, tr("col_as_of")), el("th", { class: "num" }, tr("col_records")), el("th", {}, tr("col_detail")))),
    el(
      "tbody",
      {},
      ...datasets.map((ds) =>
        el(
          "tr",
          {},
          el("td", {}, ds.dataset),
          el("td", {}, el("span", { class: ds.status === "ready" ? "pill pill-green" : "pill pill-amber" }, ds.status)),
          el("td", {}, ds.reason_code),
          el("td", {}, ds.as_of || "—"),
          el("td", { class: "num" }, ds.record_count ?? 0),
          el("td", {}, ds.detail || ""),
        ),
      ),
    ),
  );

  const engTable = el(
    "table",
    { class: "data-table" },
    el("thead", {}, el("tr", {}, el("th", {}, tr("col_engine_id")), el("th", {}, tr("col_version")), el("th", {}, tr("col_sides")), el("th", { class: "num" }, tr("col_min_bars")), el("th", {}, tr("col_source")))),
    el(
      "tbody",
      {},
      ...engines.map((e) =>
        el(
          "tr",
          {},
          el("td", {}, e.engine_id),
          el("td", {}, e.version),
          el("td", {}, (e.sides || []).join(", ")),
          el("td", { class: "num" }, e.min_bars),
          el("td", {}, e.source || "builtin"),
        ),
      ),
    ),
  );

  root.replaceChildren(
    el("div", { class: "card" }, el("div", { class: "card-title" }, tr("datasets_card")), dsTable),
    el("div", { class: "card" }, el("div", { class: "card-title" }, tr("engines_card")), engTable),
  );
}

function openMcpToolModal(spec) {
  const modal = document.getElementById("mcp-modal");
  document.getElementById("mcp-modal-title").textContent = spec.name;
  const sampleArgs = MCP_CLI_EXAMPLES[spec.name] || {};
  const cliCmd = `slopberg mcp --call ${spec.name} --args '${JSON.stringify(sampleArgs)}'`;
  const copyBtn = el("button", {
    class: "action-btn",
    onclick: async () => {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(cliCmd);
        copyBtn.textContent = tr("copied");
        setTimeout(() => {
          copyBtn.textContent = tr("copy_btn");
        }, 1200);
      }
    },
  }, tr("copy_btn"));

  const body = document.getElementById("mcp-modal-body");
  body.replaceChildren(
    el("p", {}, spec.description || ""),
    el("div", { class: "sidebar-label" }, tr("mcp_cli_example")),
    el("pre", { class: "code-block" }, cliCmd),
    copyBtn,
    el("div", { class: "sidebar-label" }, tr("mcp_input_schema")),
    el("pre", { class: "code-block" }, JSON.stringify(spec.inputSchema || {}, null, 2)),
    el("div", { class: "sidebar-label" }, tr("mcp_output_schema")),
    el("pre", { class: "code-block" }, JSON.stringify(spec.outputSchema || {}, null, 2)),
  );
  modal.classList.remove("hidden");
}

function closeMcpModal() {
  document.getElementById("mcp-modal").classList.add("hidden");
}

function switchView(view) {
  state.view = view;
  for (const btn of document.querySelectorAll(".nav-btn")) {
    btn.classList.toggle("active", btn.dataset.view === view);
  }
  renderCurrentView();
}

async function renderCurrentView() {
  const gen = ++state.renderGeneration;
  const root = document.getElementById("content");
  root.replaceChildren(el("div", { class: "card" }, tr("loading")));
  try {
    if (state.view === "signals") await renderSignalsView(root, gen);
    else if (state.view === "portfolio") await renderPortfolioView(root, gen);
    else if (state.view === "company") await renderCompanyView(root, gen);
    else if (state.view === "market") await renderMarketView(root, gen);
    else await renderHealthView(root, gen);
  } catch (err) {
    if (gen !== state.renderGeneration) return;
    root.replaceChildren(el("div", { class: "veto-banner" }, `Error loading view: ${err.message}`));
  }
}

async function loadAllInstruments() {
  const collected = [];
  let cursor = null;
  for (let page = 0; page < 20; page += 1) {
    const qs = new URLSearchParams({ limit: "100" });
    if (cursor) qs.set("cursor", cursor);
    const { ok, data: env } = await fetchJson(`/api/instruments?${qs.toString()}`);
    if (!ok || !env || !env.data || !Array.isArray(env.data.items)) break;
    collected.push(...env.data.items);
    cursor = env.next_cursor;
    if (!cursor) break;
  }
  return collected;
}

async function bootstrap() {
  const [metaResp, toolsResp, instruments] = await Promise.all([
    fetchJson("/api/meta"),
    fetchJson("/api/mcp/tools"),
    loadAllInstruments(),
  ]);
  state.meta = metaResp.data || {};
  state.tools = (toolsResp.data && toolsResp.data.tools) || [];
  state.instruments = instruments;

  const savedLocale = window.localStorage ? window.localStorage.getItem("slopberg.locale") : null;
  state.locale = savedLocale === "zh-CN" || savedLocale === "en" ? savedLocale : (state.meta.locale || "en");
  state.selectedEngine = state.meta.primary_engine;

  document.getElementById("meta-version").textContent = `v${state.meta.version || "0.1"}`;
  document.getElementById("meta-privacy").textContent = String(state.meta.privacy_mode || "research").toUpperCase();

  const engineSel = document.getElementById("engine-select");
  engineSel.replaceChildren(
    ...(state.meta.engines || []).map((e) => el("option", { value: e.engine_id }, `${e.engine_id} (v${e.version})`)),
  );
  engineSel.value = state.selectedEngine || "";
  engineSel.addEventListener("change", (e) => {
    state.selectedEngine = e.target.value;
    renderCurrentView();
  });

  document.getElementById("toggle-compare").addEventListener("change", (e) => {
    state.includeCompare = e.target.checked;
    renderCurrentView();
  });

  const mcpList = document.getElementById("mcp-tool-list");
  mcpList.replaceChildren(
    ...state.tools.map((spec) =>
      el("button", { class: "mcp-tool-btn", title: spec.description || "", onclick: () => openMcpToolModal(spec) }, spec.name),
    ),
  );

  for (const btn of document.querySelectorAll(".nav-btn")) {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  }
  for (const btn of document.querySelectorAll(".seg-btn")) {
    btn.addEventListener("click", () => {
      state.locale = btn.dataset.locale;
      if (window.localStorage) window.localStorage.setItem("slopberg.locale", state.locale);
      updateChromeLabels();
      renderCurrentView();
    });
  }
  document.getElementById("btn-refresh").addEventListener("click", () => renderCurrentView());
  document.getElementById("mcp-modal-close").addEventListener("click", closeMcpModal);
  document.getElementById("mcp-modal-backdrop").addEventListener("click", closeMcpModal);

  updateChromeLabels();
  await renderCurrentView();
}

bootstrap();
