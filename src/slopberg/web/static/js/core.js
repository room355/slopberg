export const I18N = {
  "zh-CN": {
    brand: "糊博终端",
    workspace: "工作台",
    refresh: "刷新",
    loading: "正在读取工作台…",
    group_research: "个股研究",
    group_trading: "我的交易",
    group_market: "市场环境",
    nav_company: "公司研究",
    nav_watch: "观察名单",
    nav_portfolio: "我的持仓",
    nav_trades: "交易台账",
    nav_market_risk: "市场风险",
    nav_liquidity: "流动性监控",
    nav_macro: "宏观监控",
    nav_live: "联储直播",
    nav_onboarding: "接入向导",
    nav_health: "数据与引擎状态",
    lbl_engine: "买卖信号引擎",
    lbl_shadow: "显示影子对比引擎",
    lbl_mcp: "MCP 工具",
    btn_mcp_guide: "用法",
    tab_pf_overview: "持仓总览",
    tab_pf_risk: "风险与盘后复核",
    tab_co_overview: "总览",
    tab_co_kline: "K 线与技术面",
    tab_co_fund: "基本面与财报会议",
    tab_co_calls: "基本面与财报会议",
    tab_co_ledger: "台账",
    tab_lq_forward: "资金前瞻",
    tab_lq_funding: "融资压力",
    tab_lq_balance: "准备金与缓冲",
    tab_lq_settlements: "结算前瞻",
    tab_lq_policy: "政策与操作",
    tab_lq_rules: "规则提醒",
    tab_lq_coverage: "覆盖与来源",
    filter_all: "全部方向",
    filter_buy: "买入 / 关注",
    filter_trim: "减仓 / 风控",
    filter_actionable: "仅看可执行",
    kpi_actionable: "可执行信号",
    kpi_vetoed: "熔断拦截",
    kpi_watch: "观察信号",
    kpi_quiet: "静默 / 不适用",
    shadow_title: "影子对比引擎（不触发告警）",
    ladder_label: "信号强度阶梯",
    redacted: "已脱敏",
    privacy_blocked_title: "当前隐私模式已隐藏持仓与交易明细",
    privacy_blocked_hint: "如需查看组合权重或完整金额，请在本机使用 --privacy-mode analytics 或 personal 启动 slopberg serve。",
    mcp_guide_title: "MCP 只读接入指南（8 工具）",
    copy_cmd: "复制 CLI 命令",
    copied: "已复制",
    unavailable: "当前视图数据暂不可用。",
  },
  en: {
    brand: "Slopberg",
    workspace: "Workspace",
    refresh: "Refresh",
    loading: "Loading workspace…",
    group_research: "Research",
    group_trading: "Trading",
    group_market: "Market",
    nav_company: "Company",
    nav_watch: "Watchlist",
    nav_portfolio: "Portfolio",
    nav_trades: "Trade Ledger",
    nav_market_risk: "Market Risk",
    nav_liquidity: "Liquidity",
    nav_macro: "Macro",
    nav_live: "Fed Live",
    nav_onboarding: "Setup Guide",
    nav_health: "Data & Engines",
    lbl_engine: "Signal Engine",
    lbl_shadow: "Shadow comparisons",
    lbl_mcp: "MCP Tools",
    btn_mcp_guide: "Guide",
    tab_pf_overview: "Overview",
    tab_pf_risk: "Risk & Post-Close",
    tab_co_overview: "Overview",
    tab_co_kline: "K-Line & Tech",
    tab_co_fund: "Fundamentals & Calls",
    tab_co_calls: "Fundamentals & Calls",
    tab_co_ledger: "Ledger",
    tab_lq_forward: "8W Forward",
    tab_lq_funding: "Funding Stress",
    tab_lq_balance: "Funding & Reserves",
    tab_lq_settlements: "Settlements",
    tab_lq_policy: "Policy & Ops",
    tab_lq_rules: "Rule Alerts",
    tab_lq_coverage: "Coverage & Sources",
    filter_all: "All Sides",
    filter_buy: "Buy / Entry",
    filter_trim: "Trim / Risk",
    filter_actionable: "Actionable only",
    kpi_actionable: "Actionable",
    kpi_vetoed: "Veto-Blocked",
    kpi_watch: "Watch",
    kpi_quiet: "Quiet / N/A",
    shadow_title: "Shadow Engine Comparisons (Non-Notifying)",
    ladder_label: "Severity Ladder",
    redacted: "redacted",
    privacy_blocked_title: "Portfolio & ledger details are hidden under the active server privacy mode.",
    privacy_blocked_hint: "Start slopberg serve on localhost with --privacy-mode analytics (weights & NAV) or personal (full values).",
    mcp_guide_title: "Read-Only MCP Integration Guide (8 Tools)",
    copy_cmd: "Copy CLI Command",
    copied: "Copied",
    unavailable: "Data is unavailable for this view.",
  },
};

export const MCP_CLI_EXAMPLES = {
  get_data_status: {},
  list_instruments: { limit: 50 },
  get_time_series: { dataset: "prices", symbols: ["AAPL"], interval: "1d", limit: 60 },
  get_fundamentals: { symbols: ["AAPL"], period_type: "quarterly", periods: 4 },
  get_portfolio: { view: "overview" },
  get_research: { view: "scan" },
  get_earnings_call_evidence: { mode: "catalog" },
  get_events: { event_types: ["signals"] },
};

const earningsPrompts = [
  { zh: "列出 AAPL 有记录的财报电话会季度。", en: "Which quarters have archived AAPL earnings calls?" },
  { zh: "在 AAPL 最近四季电话会中搜索 margin，列出原话和发言人。", en: "Find mentions of margin in AAPL’s last four calls and quote each speaker." },
];
const enginePrompts = [
  { zh: "列出已安装的信号引擎及版本。", en: "List installed signal engines and their versions." },
  { zh: "当前主引擎和对比引擎分别是什么？", en: "Which engines are configured for primary and comparison signals?" },
];

export const MCP_PROMPTS = {
  get_portfolio: [
    { zh: "按权重列出组合前五大持仓。", en: "Show my five largest holdings by weight." },
    { zh: "比较过去一个月组合与 SPY 的收益。", en: "Compare my portfolio return with SPY over the past month." },
  ],
  get_research: [
    { zh: "汇总 AAPL 的最新估值和信号。", en: "Summarize AAPL’s latest valuation and signals." },
    { zh: "扫描观察名单，列出可执行的减仓信号。", en: "Scan my watchlist for actionable trim signals." },
  ],
  get_time_series: [
    { zh: "列出 SPY 最近十个交易日的收盘价和成交量。", en: "Show SPY closes and volumes for the last ten sessions." },
    { zh: "按月列出过去一年的美国失业率。", en: "Show monthly US unemployment rates for the past year." },
  ],
  get_fundamentals: [
    { zh: "列出 AAPL 最近四季的营收和自由现金流。", en: "Show AAPL revenue and free cash flow for the last four quarters." },
    { zh: "比较 AAPL 与 MSFT 最近一季的净利润。", en: "Compare the latest quarterly net income of AAPL and MSFT." },
  ],
  get_earnings_calls: earningsPrompts,
  list_instruments: [
    { zh: "列出可查询的股票 ETF。", en: "List available equity ETFs." },
    { zh: "哪些科技股有财务数据？", en: "Which technology stocks have financial statements available?" },
  ],
  list_signal_engines: enginePrompts,
  // The current server exposes engine discovery through data status and archives as evidence.
  get_data_status: [
    { zh: "检查各数据集的最新日期，列出缺失的数据。", en: "Check each dataset’s latest date and flag missing data." },
    ...enginePrompts,
  ],
  get_earnings_call_evidence: earningsPrompts,
  get_events: [
    { zh: "列出 AAPL 最近的买入信号及触发日期。", en: "List recent AAPL buy signals and their dates." },
    { zh: "过去一周有哪些可执行的减仓信号？", en: "Which actionable trim signals appeared in the past week?" },
  ],
};

export const CYCLE_LABELS = {
  growth_tech: { "zh-CN": "成长科技", en: "Growth Tech" },
  cyclical: { "zh-CN": "顺周期", en: "Cyclical" },
  defensive: { "zh-CN": "防御板块", en: "Defensive" },
  financial_rate_sensitive: { "zh-CN": "金融利率敏感", en: "Financial / Rate-Sensitive" },
  broad_market: { "zh-CN": "大盘宽基", en: "Broad Market" },
  non_equity: { "zh-CN": "非权益资产", en: "Non-Equity" },
  unclassified: { "zh-CN": "未分类", en: "Unclassified" },
};

export const ASSET_LABELS = {
  equity: { "zh-CN": "个股", en: "Equity" },
  equity_etf: { "zh-CN": "股票 ETF", en: "Equity ETF" },
  bond_etf: { "zh-CN": "美债/债券 ETF", en: "Bond ETF" },
  commodity_etf: { "zh-CN": "大宗商品 ETF", en: "Commodity ETF" },
  cash_equivalent: { "zh-CN": "现金等价物", en: "Cash Equivalent" },
  crypto: { "zh-CN": "加密资产", en: "Crypto" },
  other: { "zh-CN": "其他", en: "Other" },
};

const KLINE_DEFAULTS = {
  klineWindow: 140,
  klineSma20: true,
  klineSma50: true,
  klineSma200: true,
  klineShowCost: true,
};

export const state = {
  locale: "zh-CN",
  meta: null,
  tools: [],
  instruments: [],
  selectedEngine: null,
  includeCompare: true,
  sideFilter: "all",
  actionableOnly: false,
  watchSearch: "",
  portfolioAllocMode: "holding",
  tradesPnlYear: null,
  tradesPnlMetric: "ytd_return_pct",
  tradesPnlComparePrior: true,
  selectedSymbol: null,
  companyTab: "overview",
  companyCallQuery: "",
  companyCallQuarter: "",
  companyCallSection: "",
  ...KLINE_DEFAULTS,
  tradesTab: "pnl",
  mrVixWindow: 63,
  mrSectorHorizon: "20d",
  liquidityScenario: "base",
  liquidityShowCum: true,
  liquidityWeekIdx: 0,
  liquidityTab: "forward",
  liquidityForwardHorizon: "short",
  liquidityFundingWindow: 60,
  liquidityFundingMode: "auto",
  liquidityFundingDay: null,
  liquidityFundingHelp: null,
  liquidityWedDate: null,
  liquidityDtsDate: null,
  liquiditySettlementHorizon: 30,
  liquiditySettleDate: null,
  liquidityCalcGoal: null,
  liquidityCalcAssets: "0",
  liquidityCalcOther: "0",
  macroCalTier: "all",
  macroCalStatus: "upcoming",
  liveSessionIdx: 0,
  liveTopic: "all",
  liveStance: "all",
  liveShowEn: true,
  onboardingFilter: "all",
  onboardingBannerDismissed: false,
  lastPage: null,
  renderGeneration: 0,
  onNavigate: null,
  onRefresh: null,
};

export function loadKlinePreferences() {
  try {
    const saved = JSON.parse(window.localStorage?.getItem("slopberg.kline") || "null");
    if (!saved) return;
    for (const key of Object.keys(KLINE_DEFAULTS)) {
      const valid = key === "klineWindow"
        ? [0, 30, 90, 140, 252].includes(saved[key])
        : typeof saved[key] === "boolean";
      if (valid) state[key] = saved[key];
    }
  } catch {
    // Missing or malformed preferences leave the in-memory defaults intact.
  }
}

export function saveKlinePreferences() {
  try {
    const fields = Object.keys(KLINE_DEFAULTS);
    window.localStorage?.setItem("slopberg.kline", JSON.stringify(state, fields));
  } catch {
    // Storage may be disabled. The controls still work for this session.
  }
}

export function isZh() {
  return state.locale === "zh-CN";
}

export function tr(key) {
  const dict = I18N[state.locale] || I18N["zh-CN"];
  return dict[key] || I18N["zh-CN"][key] || key;
}

export function pick(zhText, enText) {
  return isZh() ? zhText : (enText ?? zhText);
}

export function labelAsset(code) {
  return ASSET_LABELS[code]?.[state.locale] || code || "—";
}

export function labelCycle(code) {
  return CYCLE_LABELS[code]?.[state.locale] || code || "—";
}

export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "onclick") node.addEventListener("click", v);
    else if (k === "onchange") node.addEventListener("change", v);
    else if (k === "oninput") node.addEventListener("input", v);
    else if (k === "onsubmit") node.addEventListener("submit", v);
    else if (v === true) node.setAttribute(k, "");
    else node.setAttribute(k, String(v));
  }
  for (const child of children) {
    if (child === null || child === undefined || child === false) continue;
    if (Array.isArray(child)) {
      for (const c of child) {
        if (c !== null && c !== undefined && c !== false) {
          node.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
        }
      }
    } else if (typeof child === "string" || typeof child === "number") {
      node.appendChild(document.createTextNode(String(child)));
    } else {
      node.appendChild(child);
    }
  }
  return node;
}

export function svgEl(tag, attrs = {}, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined) continue;
    node.setAttribute(k, String(v));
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

export async function fetchJson(url) {
  const resp = await fetch(url, { cache: "no-store", headers: { Accept: "application/json" } });
  const text = await resp.text();
  try {
    return { ok: resp.ok, status: resp.status, data: JSON.parse(text) };
  } catch {
    return {
      ok: false,
      status: resp.status,
      data: { status: "error", reason_code: `HTTP_${resp.status}`, warnings: [resp.statusText || "Server error"] },
    };
  }
}

export function fmtNum(val, digits = 2, suffix = "") {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return "—";
  return `${Number(val).toLocaleString("en-US", { maximumFractionDigits: digits, minimumFractionDigits: digits > 0 ? Math.min(digits, 2) : 0 })}${suffix}`;
}

export function fmtSigned(val, digits = 2, suffix = "") {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return "—";
  const n = Number(val);
  const sign = n > 0 ? "+" : "";
  return `${sign}${n.toFixed(digits)}${suffix}`;
}

export function fmtPct(ratio, alreadyPct = false, digits = 2) {
  if (ratio === null || ratio === undefined || !Number.isFinite(Number(ratio))) return "—";
  const v = alreadyPct ? Number(ratio) : Number(ratio) * 100;
  return `${v.toFixed(digits)}%`;
}

export function fmtMoney(val, currency = "USD") {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return tr("redacted");
  const sym = currency === "USD" ? "$" : `${currency} `;
  const n = Number(val);
  const abs = Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return n < 0 ? `-${sym}${abs}` : `${sym}${abs}`;
}

export function notice(msg) {
  const box = document.getElementById("message");
  if (!box) return;
  box.textContent = msg;
  box.classList.add("show");
  clearTimeout(notice._t);
  notice._t = setTimeout(() => {
    box.classList.remove("show");
    box.textContent = "";
  }, 2400);
}

export async function copyText(text, feedback = notice) {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      feedback(tr("copied"));
      return;
    }
  } catch {
    // Fallback below if clipboard permission is restricted
  }
  feedback(pick("请手动选中文字并复制。", "Select and copy the text manually."));
}

export function onboardingBanner() {
  const sum = state.meta?.onboarding_summary;
  if (!sum || !sum.banner_needed || state.onboardingBannerDismissed) return null;
  const headline = sum.is_demo
    ? pick(
        "当前正在浏览内置演示数据（Demo）· 想接入自己的券商持仓、SEC 财报和实时行情？",
        "Viewing built-in Demo data · Ready to connect your broker CSV, SEC filings, and live prices?",
      )
    : pick(
        `本地模式尚有 ${sum.missing_count} 项数据源待接入（已就绪 ${sum.ready_count}/${sum.total_steps}）`,
        `${sum.missing_count} local dataset(s) still need setup (${sum.ready_count}/${sum.total_steps} ready)`,
      );
  return el(
    "div",
    { class: "whats-new-banner", role: "region", "aria-label": tr("nav_onboarding") },
    el("span", { class: "whats-new-dot", "aria-hidden": "true" }),
    el("span", { class: "whats-new-headline" }, headline),
    el(
      "button",
      {
        type: "button",
        class: "whats-new-link",
        onclick: () => state.onNavigate && state.onNavigate("onboarding"),
      },
      pick("打开接入向导 →", "Open Setup Guide →"),
    ),
    el(
      "button",
      {
        type: "button",
        class: "whats-new-dismiss",
        "aria-label": pick("关闭引导条", "Dismiss banner"),
        onclick: () => {
          state.onboardingBannerDismissed = true;
          try {
            const key = `slopberg.onb_dismissed.${state.meta?.provider_id || "demo"}`;
            window.localStorage?.setItem(key, "1");
          } catch {
            // Ignore restricted storage
          }
          if (state.onRefresh) state.onRefresh();
        },
      },
      "×",
    ),
  );
}

export function openSheet(title, ...nodes) {
  const dialog = document.getElementById("sheet");
  document.getElementById("sheet-title").textContent = title;
  const body = document.getElementById("sheet-body");
  body.replaceChildren(...nodes);
  if (!dialog.open) dialog.showModal();
}

export function closeSheet() {
  const dialog = document.getElementById("sheet");
  if (dialog && dialog.open) dialog.close();
}

export function pageBar(sectionTitle) {
  return el(
    "div",
    { class: "pagebar" },
    el(
      "div",
      { class: "crumb" },
      el("span", {}, tr("workspace")),
      el("span", { class: "sep" }, "/"),
      el("strong", {}, sectionTitle),
    ),
    el(
      "button",
      { class: "btn", type: "button", onclick: () => state.onRefresh && state.onRefresh() },
      tr("refresh"),
    ),
  );
}

export function privacyBanner(env) {
  return el(
    "section",
    { class: "card card-pad" },
    el("p", { class: "macro-warn" }, tr("privacy_blocked_title")),
    el("p", { class: "caption" }, tr("privacy_blocked_hint")),
    env?.reason_code ? el("p", { class: "caption" }, `reason_code: ${env.reason_code} · privacy_mode: ${env.privacy_mode}`) : null,
  );
}

export function renderEngineDrawer({ showShadow = false } = {}) {
  const engines = state.meta?.engines || [];
  const activeId = state.selectedEngine || state.meta?.primary_engine || "—";
  const engSel = el(
    "select",
    {
      "aria-label": tr("lbl_engine"),
      onchange: (e) => {
        state.selectedEngine = e.target.value;
        if (state.onRefresh) state.onRefresh();
      },
    },
    ...engines.map((e) => el("option", { value: e.engine_id }, `${e.engine_id} (v${e.version})`)),
  );
  engSel.value = activeId;

  const controls = [
    el("label", { class: "oss-engine-field" }, el("span", {}, tr("lbl_engine")), engSel),
  ];

  if (showShadow) {
    const cmpChk = el("input", {
      type: "checkbox",
      onchange: (e) => {
        state.includeCompare = e.target.checked;
        if (state.onRefresh) state.onRefresh();
      },
    });
    cmpChk.checked = state.includeCompare;
    controls.push(el("label", { class: "rail-check" }, cmpChk, tr("lbl_shadow")));
  }

  return el(
    "details",
    { class: "oss-engine-drawer" },
    el(
      "summary",
      {},
      el("span", { class: "oss-pill" }, `${pick("信号引擎", "Engine")}: ${activeId} ▾`),
    ),
    el("div", { class: "oss-engine-body oss-search-row" }, ...controls),
  );
}

export function renderSignalCard(ev) {
  const hasVeto = Array.isArray(ev.vetoes) && ev.vetoes.some((v) => v.blocks_action);
  const cls = hasVeto
    ? "is-veto"
    : ev.action_tier === "actionable"
      ? "is-actionable"
      : ev.action_tier === "watch"
        ? "is-watch"
        : "";
  const pillCls = hasVeto
    ? "oss-pill-bad"
    : ev.action_tier === "actionable"
      ? "oss-pill-ok"
      : ev.action_tier === "watch"
        ? "oss-pill-warn"
        : "oss-pill-muted";

  const sideLbl = ev.side === "buy" ? pick("买入", "BUY") : pick("减仓", "TRIM");
  const tierLbl = hasVeto
    ? pick("熔断", "VETO")
    : ev.action_tier === "actionable"
      ? pick("可执行", "ACTIONABLE")
      : ev.action_tier === "watch"
        ? pick("观察", "WATCH")
        : pick("静默", "QUIET");

  const nodes = [
    el(
      "div",
      { class: "oss-signal-head" },
      el(
        "div",
        {},
        el(
          "button",
          {
            type: "button",
            class: "oss-sym-btn",
            onclick: () => {
              if (state.onNavigate) state.onNavigate(`company/${encodeURIComponent(ev.symbol)}`);
            },
          },
          ev.symbol,
        ),
        " ",
        el("span", { class: "oss-pill" }, sideLbl),
        " ",
        el("span", { class: "oss-pill oss-pill-muted" }, `r=${ev.severity_rank}`),
      ),
      el("span", { class: `oss-pill ${pillCls}` }, tierLbl),
    ),
    el("div", {}, el("strong", {}, ev.label), " — ", ev.summary),
  ];

  if (ev.guidance) {
    nodes.push(el("p", { class: "caption" }, ev.guidance));
  }

  if (Array.isArray(ev.vetoes) && ev.vetoes.length > 0) {
    nodes.push(
      el(
        "div",
        { class: "oss-veto-box" },
        ev.vetoes.map((v) => `[${v.code}] ${v.label}: ${v.reason}`).join(" · "),
      ),
    );
  }

  if (Array.isArray(ev.factors) && ev.factors.length > 0) {
    nodes.push(
      el(
        "div",
        { class: "oss-factors" },
        ...ev.factors.map((f) => {
          const valStr = f.value === null || f.value === undefined ? f.state : `${f.value}${f.unit ? " " + f.unit : ""}`;
          return el(
            "span",
            { class: `oss-factor is-${f.state}`, title: f.explanation || "" },
            `${f.label}: ${valStr}`,
          );
        }),
      ),
    );
  }

  if (Array.isArray(ev.ladder) && ev.ladder.length > 0) {
    nodes.push(
      el(
        "details",
        {},
        el("summary", { class: "caption" }, `${tr("ladder_label")} (${ev.ladder.length})`),
        el(
          "div",
          { class: "caption" },
          ...ev.ladder.map((s) => el("div", {}, `r=${s.rank} [${s.status}] ${s.label} — ${s.condition}`)),
        ),
      ),
    );
  }

  return el("article", { class: `oss-signal-card ${cls}` }, ...nodes);
}
