import {
  svgCandlestickKline,
  svgValuationRangeBar,
} from "./charts.js";
import {
  el,
  fetchJson,
  fmtMoney,
  fmtNum,
  fmtPct,
  fmtSigned,
  labelAsset,
  labelCycle,
  pageBar,
  pick,
  renderEngineDrawer,
  renderSignalCard,
  saveKlinePreferences,
  state,
  tr,
} from "./core.js";
import { createGuideTrigger, wrapWithGuide } from "./guide.js";
import { renderDecisions, renderRecords } from "./views_trading.js";

function signalStatePill(stateKey) {
  const map = {
    actionable: ["oss-pill oss-pill-ok", pick("可执行", "Actionable")],
    watch: ["oss-pill oss-pill-warn", pick("观察", "Watch")],
    vetoed_actionable: ["oss-pill oss-pill-bad", pick("熔断拦截", "Vetoed")],
    quiet: ["oss-pill oss-pill-muted", pick("静默", "Quiet")],
  };
  const [cls, label] = map[stateKey] || map.quiet;
  return el("span", { class: cls }, label);
}

export async function renderWatchlistView(root, gen) {
  document.title = `${tr("nav_watch")} · ${tr("brand")}`;
  const qs = new URLSearchParams({
    side: state.sideFilter,
    actionable_only: String(state.actionableOnly),
    include_comparisons: String(state.includeCompare),
  });
  if (state.selectedEngine) qs.set("engine_id", state.selectedEngine);
  const { ok, data: env } = await fetchJson(`/api/terminal/watchlist?${qs.toString()}`);
  if (gen !== state.renderGeneration) return;

  const nodes = [pageBar(tr("nav_watch"))];
  if (!ok || !env || ["error", "invalid_arguments", "unavailable"].includes(env.status)) {
    nodes.push(el("section", { class: "card card-pad" }, el("p", { class: "macro-warn" }, (env?.warnings || [tr("unavailable")]).join(" "))));
    root.replaceChildren(...nodes);
    return;
  }

  // Support both enriched /api/terminal/watchlist and legacy /api/signals envelope shapes
  const payload = env.data || env;
  const sum = payload.summary || {};
  const rows = payload.primary || [];
  const activeEng = payload.primary_engine_id || state.selectedEngine || "—";
  const rawItems = Array.isArray(payload.items) && payload.items.length
    ? payload.items
    : rows.map((r) => ({
        symbol: r.symbol,
        name: r.symbol,
        asset_class: "equity",
        sector: null,
        latest_close: null,
        ret_1d_pct: null,
        ret_20d_pct: null,
        pe_ttm: null,
        pe_percentile_3y: null,
        signal_state: r.state || "quiet",
        signal_side: r.side,
        signal_summary: r.summary,
        signal_summary_zh: r.summary_zh,
      }));

  const board = el("div", { class: "stack" });
  board.appendChild(
    el(
      "header",
      { class: "heading" },
      el(
        "div",
        { class: "headcopy" },
        el("h1", { class: "page-title" }, tr("nav_watch")),
        el(
          "p",
          { class: "name-line" },
          `${rawItems.length} ${pick("个标的 · 按信号状态排序", "symbols · sorted by signal")} · ${pick("截止", "As of")} ${env.as_of || "—"}`,
        ),
      ),
      createGuideTrigger("guide-watch"),
    ),
  );

  // Personal-style primary ticker list card with live search + filters
  const searchInput = el("input", {
    type: "search",
    class: "search",
    placeholder: pick("搜索代码、名称或板块", "Search symbol, name or sector"),
    "aria-label": pick("搜索代码或名称", "Search symbol or name"),
    value: state.watchSearch || "",
  });
  const sideSel = el(
    "select",
    {
      onchange: (e) => {
        state.sideFilter = e.target.value;
        if (state.onRefresh) state.onRefresh();
      },
    },
    el("option", { value: "all" }, tr("filter_all")),
    el("option", { value: "buy" }, tr("filter_buy")),
    el("option", { value: "trim" }, tr("filter_trim")),
  );
  sideSel.value = state.sideFilter;

  const actChk = el("input", {
    type: "checkbox",
    onchange: (e) => {
      state.actionableOnly = e.target.checked;
      if (state.onRefresh) state.onRefresh();
    },
  });
  actChk.checked = state.actionableOnly;

  const tableHost = el("div", { class: "mr-table-scroll" });
  const renderTickerTable = () => {
    const q = (state.watchSearch || "").trim().toLowerCase();
    const visible = q
      ? rawItems.filter((it) =>
          `${it.symbol || ""} ${it.name || ""} ${it.sector || ""}`.toLowerCase().includes(q),
        )
      : rawItems;
    if (!visible.length) {
      tableHost.replaceChildren(el("p", { class: "caption" }, pick("当前筛选条件下暂无标的。", "No matching watchlist symbols.")));
      return;
    }
    tableHost.replaceChildren(
      el(
        "table",
        {},
        el(
          "thead",
          {},
          el(
            "tr",
            {},
            el("th", {}, pick("标的", "Symbol")),
            el("th", {}, pick("类别 / 板块", "Class / Sector")),
            el("th", {}, pick("最新收盘", "Close")),
            el("th", {}, "1D"),
            el("th", {}, "20D"),
            el("th", {}, pick("估值 P/E", "P/E (3Y%)")),
            el("th", {}, pick("信号状态", "Signal")),
            el("th", {}, pick("操作", "Action")),
          ),
        ),
        el(
          "tbody",
          {},
          ...visible.map((it) => {
            const c1 = it.ret_1d_pct > 0 ? "pnl-pos" : it.ret_1d_pct < 0 ? "pnl-neg" : "";
            const c20 = it.ret_20d_pct > 0 ? "pnl-pos" : it.ret_20d_pct < 0 ? "pnl-neg" : "";
            const summary = pick(it.signal_summary_zh || it.signal_summary || "", it.signal_summary || "");
            return el(
              "tr",
              {},
              el(
                "th",
                { scope: "row" },
                el("a", { class: "trade-ticker-btn", href: `#company/${encodeURIComponent(it.symbol)}` }, it.symbol),
                it.name && it.name !== it.symbol ? el("small", { class: "caption" }, ` ${it.name}`) : null,
              ),
              el("td", {}, `${labelAsset(it.asset_class)}${it.sector ? ` · ${it.sector}` : ""}`),
              el("td", {}, it.latest_close != null ? fmtNum(it.latest_close, 2) : "—"),
              el("td", { class: c1 }, it.ret_1d_pct != null ? fmtSigned(it.ret_1d_pct, 2, "%") : "—"),
              el("td", { class: c20 }, it.ret_20d_pct != null ? fmtSigned(it.ret_20d_pct, 2, "%") : "—"),
              el(
                "td",
                {},
                it.pe_ttm != null
                  ? `${fmtNum(it.pe_ttm, 1, "x")}${it.pe_percentile_3y != null ? ` (${fmtNum(it.pe_percentile_3y, 0, "%")})` : ""}`
                  : "—",
              ),
              el("td", {}, signalStatePill(it.signal_state), summary ? el("small", { class: "caption" }, ` ${summary.slice(0, 48)}`) : null),
              el("td", {}, el("a", { class: "btn btn-small", href: `#company/${encodeURIComponent(it.symbol)}` }, pick("研究 →", "Research →"))),
            );
          }),
        ),
      ),
    );
  };
  searchInput.addEventListener("input", () => {
    state.watchSearch = searchInput.value;
    renderTickerTable();
  });
  renderTickerTable();

  board.appendChild(
    el(
      "section",
      { class: "card card-pad", "data-guide-target": "watch-cards" },
      el(
        "div",
        { class: "oss-toolbar", "data-guide-target": "watch-toolbar" },
        el(
          "div",
          { class: "oss-search-row" },
          searchInput,
          sideSel,
          el("label", { class: "rail-check" }, actChk, tr("filter_actionable")),
        ),
        renderEngineDrawer({ showShadow: true }),
      ),
      tableHost,
    ),
  );

  // Collapsible signal engine & scan breakdown card at the bottom (like personal scan-engine-card)
  const engineDetails = el(
    "details",
    { class: "card card-pad", "data-guide-target": "watch-kpi" },
    el(
      "summary",
      { class: "co-card-title" },
      el("strong", {}, `${pick("买卖信号引擎与扫描明细", "Signal Engine & Scan Details")} · ${activeEng}`),
      el(
        "span",
        { class: "caption" },
        `${tr("kpi_actionable")} ${sum.actionable_count ?? 0} · ${tr("kpi_watch")} ${sum.watch_count ?? 0} · ${tr("kpi_vetoed")} ${sum.vetoed_actionable_count ?? 0} · ${tr("kpi_quiet")} ${sum.quiet_count ?? 0}`,
      ),
    ),
    el(
      "div",
      { class: "oss-kpis-4" },
      el("div", { class: "oss-kpi" }, el("span", {}, tr("kpi_actionable")), el("strong", {}, sum.actionable_count ?? 0)),
      el("div", { class: "oss-kpi" }, el("span", {}, tr("kpi_vetoed")), el("strong", {}, sum.vetoed_actionable_count ?? 0)),
      el("div", { class: "oss-kpi" }, el("span", {}, tr("kpi_watch")), el("strong", {}, sum.watch_count ?? 0)),
      el("div", { class: "oss-kpi" }, el("span", {}, tr("kpi_quiet")), el("strong", {}, sum.quiet_count ?? 0)),
    ),
    rows.length
      ? el("div", { class: "oss-signal-grid" }, ...rows.map(renderSignalCard))
      : el("p", { class: "caption" }, pick("当前筛选条件下暂无信号评估卡片。", "No matching signal evaluations.")),
  );

  const comps = payload.comparisons || {};
  const compIds = Object.keys(comps);
  if (state.includeCompare && compIds.length > 0) {
    for (const cid of compIds) {
      const cRows = comps[cid] || [];
      if (!cRows.length) continue;
      engineDetails.appendChild(
        el(
          "div",
          { class: "stack" },
          el("h3", {}, `${tr("shadow_title")} · ${cid}`),
          el("div", { class: "oss-signal-grid" }, ...cRows.map(renderSignalCard)),
        ),
      );
    }
  }
  board.appendChild(engineDetails);

  const guided = wrapWithGuide(board, {
    storageKey: "watch",
    cardId: "guide-watch",
    labelZh: "观察名单引导",
    labelEn: "Watchlist Guide",
    steps: [
      {
        nameZh: "标的清单",
        nameEn: "Tickers",
        target: "watch-cards",
        titleZh: "按信号优先级浏览全部观察标的",
        titleEn: "Scan all watchlist tickers ranked by signal priority",
        lookZh: "主表按「可执行 → 观察 → 熔断 → 静默」排序，一行内展示收盘价、1D/20D 涨跌、P/E 分位与信号状态；点击代码直达公司研究。",
        lookEn: "Tickers rank from actionable to quiet with close, 1D/20D moves, P/E percentile, and signal pill; click any symbol for Company Research.",
        readZh: `当前共跟踪 ${rawItems.length} 个标的，主引擎 ${activeEng} 标记可执行 ${sum.actionable_count ?? 0} 个、观察 ${sum.watch_count ?? 0} 个。`,
        readEn: `Tracking ${rawItems.length} symbols; ${activeEng} flags ${sum.actionable_count ?? 0} actionable and ${sum.watch_count ?? 0} watch.`,
        whyZh: "把价格动量、估值分位和信号状态并排展示，能先做全局筛选再挑重点标的进入深度复盘。",
        whyEn: "Viewing momentum, valuation, and signals side by side helps triage before deep-diving individual tickers.",
      },
      {
        nameZh: "筛选与引擎",
        nameEn: "Filters",
        target: "watch-toolbar",
        titleZh: "按代码/方向筛选，或热切信号插件",
        titleEn: "Search symbols, filter side, or switch SignalEngine plugins",
        lookZh: "左侧支持即时搜索代码/名称/板块并筛选买入/减仓或仅可执行；右侧「信号引擎」胶囊可热切插件或开启影子对比。",
        lookEn: "Search symbols/sectors and filter buy/trim on the left; switch plugins or shadow engines via the Engine pill on the right.",
        readZh: `当前筛选：方向=${state.sideFilter}，仅可执行=${state.actionableOnly ? "是" : "否"}，影子对比=${state.includeCompare ? "开" : "关"}。`,
        readEn: `Active filter: side=${state.sideFilter}, actionableOnly=${state.actionableOnly}, shadow=${state.includeCompare}.`,
        whyZh: "策略逻辑与终端完全解耦，影子对比引擎只展示不发通知，方便你并行验证新策略。",
        whyEn: "Signal logic is decoupled from the terminal; shadow engines evaluate in parallel without firing alerts.",
      },
      {
        nameZh: "扫描明细",
        nameEn: "Scan Details",
        target: "watch-kpi",
        titleZh: "展开查看四档统计与因子拆解卡片",
        titleEn: "Expand for 4-tier counts and full factor cards",
        lookZh: "底部折叠卡汇总可执行、观察、熔断与静默计数，展开即可逐项核对规则因子读数、熔断原因与强度阶梯。",
        lookEn: "Expand the bottom card to inspect 4-tier counts, factor chips, veto reasons, and severity ladders.",
        readZh: `可执行 ${sum.actionable_count ?? 0}、熔断 ${sum.vetoed_actionable_count ?? 0}、观察 ${sum.watch_count ?? 0}、静默 ${sum.quiet_count ?? 0}。`,
        readEn: `Actionable ${sum.actionable_count ?? 0}, vetoed ${sum.vetoed_actionable_count ?? 0}, watch ${sum.watch_count ?? 0}, quiet ${sum.quiet_count ?? 0}.`,
        whyZh: "所有输入在进入引擎前已做严格 PIT 过滤，确保卡片里的结论绝不含未来数据。",
        whyEn: "Every input is strictly PIT-filtered before reaching the engine, guaranteeing zero look-ahead bias.",
      },
    ],
  });

  root.replaceChildren(pageBar(tr("nav_watch")), guided);
}

function renderCompanyLedger(doc) {
  const panel = el("section", {
    class: "trades-page co-ledger", "data-guide-target": "co-ledger", "aria-label": tr("tab_co_ledger"),
  });
  const ledger = doc.ledger;
  if (doc.privacy_mode !== "personal" || ledger?.status === "redacted") {
    panel.appendChild(el("p", { class: "trade-banner" },
      pick("单只标的的成交、已实现盈亏和决策日志仅在本机 personal 隐私模式下可见。",
        "Trades, realized P&L and decisions are private. Use personal mode on this computer to view the ledger.")));
    return panel;
  }
  if (ledger?.status !== "ok") {
    panel.appendChild(el("p", { class: "trade-warning" },
      pick("未能加载完整台账，暂时无法显示。", "The complete ledger could not be loaded.")));
    return panel;
  }
  const { transactions = [], decisions = [], summary } = ledger;
  if (!transactions.length && !decisions.length) {
    panel.appendChild(el("p", { class: "card card-pad caption" },
      pick("该标的暂无成交记录或决策。", "No trades or decisions for this symbol.")));
    return panel;
  }
  if (transactions.length) {
    const currency = transactions[0].currency || doc.research?.instrument?.currency;
    const kpis = [
      [pick("买入 / 卖出笔数", "Buys / Sells"), `${summary.buy_count} / ${summary.sell_count}`],
      [pick("当前持股", "Shares Held"), fmtNum(summary.remaining_qty, 4),
        pick("持仓均价 ", "Avg Cost ") + (summary.average_cost == null ? "—" : fmtMoney(summary.average_cost, currency))],
      [pick("已实现盈亏", "Realized P&L"), fmtMoney(summary.realized_pnl, currency)],
      [pick("累计费用", "Total Fees"), fmtMoney(summary.total_fees, currency)],
    ];
    panel.append(
      el("div", { class: "oss-kpis-4" }, ...kpis.map(([label, value, detail]) =>
        el("div", { class: "oss-kpi" }, el("span", {}, label), el("strong", {}, value), detail && el("small", {}, detail)),
      )),
      renderRecords(transactions, { singleSymbol: true }),
    );
  } else {
    panel.appendChild(el("p", { class: "caption" }, pick("该标的暂无成交记录。", "No trades for this symbol.")));
  }
  panel.appendChild(renderDecisions(decisions, { singleSymbol: true }));
  return panel;
}

function renderKlineCard(bars, avgCost) {
  const plot = el("div", { class: "oss-svg-box" });
  const readout = el("div", { class: "k-readout" });
  const values = {};
  for (const [key, label] of [
    ["date", pick("日期", "Date")], ["open", pick("开 O", "Open")], ["high", pick("高 H", "High")],
    ["low", pick("低 L", "Low")], ["close", pick("收 C", "Close")], ["change", pick("日涨跌", "Day")],
    ["volume", pick("成交量 Vol", "Vol")], ["sma20", "SMA20"], ["sma50", "SMA50"],
    ["sma200", "SMA200"], ["rsi14", "RSI(14)"],
  ]) {
    values[key] = el("strong");
    readout.appendChild(el("span", { "data-field": key }, `${label} `, values[key]));
  }
  function readBar(bar = {}, prev) {
    const change = prev?.close > 0 && Number.isFinite(bar.close) ? (bar.close / prev.close - 1) * 100 : null;
    values.date.textContent = bar.date || "—";
    values.change.textContent = fmtSigned(change, 2, "%");
    values.change.classList.toggle("up", change > 0);
    values.change.classList.toggle("down", change < 0);
    values.volume.textContent = fmtNum(bar.volume, 0);
    values.rsi14.textContent = fmtNum(bar.rsi14, 1);
    for (const key of ["open", "high", "low", "close", "sma20", "sma50", "sma200"]) {
      values[key].textContent = fmtNum(bar[key]);
    }
  }

  const ranges = el("div", { class: "k-range", role: "group", "aria-label": pick("显示区间", "Window") });
  const buttons = new Map();
  const count = el("span", { class: "caption" });
  for (const [days, label] of [[30, "30D"], [90, "90D"], [252, "1Y"], [0, pick("全部", "All")]]) {
    const button = el("button", {
      type: "button",
      onclick: () => {
        state.klineWindow = days;
        saveKlinePreferences();
        draw();
      },
    }, label);
    buttons.set(days, button);
    ranges.appendChild(button);
  }
  const overlays = el("div", { class: "k-indicators", role: "group", "aria-label": pick("叠加指标", "Overlays") });
  if (state.companyTab === "kline") {
    const indicators = [
      ["klineSma20", "SMA20", "sma20"],
      ["klineSma50", "SMA50", "sma50"],
      ["klineSma200", "SMA200", "sma200"],
    ];
    if (avgCost !== null) indicators.push(["klineShowCost", pick("持仓成本线", "Avg Cost"), "cost"]);
    for (const [key, label, field] of indicators) {
      const button = el("button", {
        type: "button", "data-field": field, "aria-pressed": String(state[key]),
        onclick: () => {
          state[key] = !state[key];
          button.setAttribute("aria-pressed", String(state[key]));
          saveKlinePreferences();
          draw();
        },
      }, label);
      overlays.appendChild(button);
    }
  }
  let width = 820;
  function draw() {
    for (const [days, button] of buttons) button.setAttribute("aria-pressed", String(state.klineWindow === days));
    count.textContent = `${Math.min(state.klineWindow || bars.length, bars.length)}D`;
    readBar(bars.at(-1), bars.at(-2));
    plot.replaceChildren(svgCandlestickKline(bars, {
      width, windowDays: state.klineWindow,
      showSma20: state.klineSma20, showSma50: state.klineSma50, showSma200: state.klineSma200,
      avgCost, showAvgCost: state.klineShowCost, onHoverBar: readBar,
    }));
  }
  draw();
  // Reflow the plot on small screens instead of shrinking the axis text.
  if (typeof ResizeObserver !== "undefined") {
    const observer = new ResizeObserver(() => {
      if (!plot.isConnected) return observer.disconnect();
      const next = Math.min(820, plot.clientWidth);
      if (next && next !== width) {
        width = next;
        draw();
      }
    });
    observer.observe(plot);
  }
  return el(
    "section",
    { class: "card card-pad kline-card", "data-guide-target": "co-kline" },
    el("div", { class: "co-card-title" },
      el("h2", {}, pick("日线 K 线图", "Daily K-Line"), " · ", count),
      ranges,
      overlays,
    ),
    readout,
    plot,
  );
}

function callSectionLabel(section) {
  if (section === "prepared_remarks") return pick("管理层发言", "Prepared Remarks");
  if (section === "Q&A" || section === "qa") return pick("问答环节", "Q&A");
  if (section === "operator") return pick("主持人", "Operator");
  return section;
}

function callFilterForm(calls, apply) {
  const query = el("input", {
    type: "search", name: "call_query", maxlength: 120,
    "aria-label": pick("电话会关键词", "Call keywords"),
    placeholder: pick("检索电话会关键词，如 margin、guidance…", "Search calls for margin, guidance…"),
  });
  const submit = () => apply(query.value.trim(), quarter.value, section.value);
  const quarter = el("select", { name: "call_quarter", "aria-label": pick("季度选择", "Quarter"), onchange: submit },
    el("option", { value: "" }, pick("全部季度", "All Quarters")),
    ...(calls.quarters || []).slice().reverse().map(q => el("option", { value: q.period }, q.period)),
  );
  const section = el("select", { name: "call_section", "aria-label": pick("分段筛选", "Section"), onchange: submit },
    el("option", { value: "" }, pick("全部分段", "All Sections")),
    el("option", { value: "prepared_remarks" }, callSectionLabel("prepared_remarks")),
    el("option", { value: "qa" }, callSectionLabel("qa")),
    calls.available_sections?.includes("operator") ? el("option", { value: "operator" }, callSectionLabel("operator")) : null,
  );
  query.value = calls.active_filters?.query ?? state.companyCallQuery;
  quarter.value = calls.active_filters?.quarter ?? state.companyCallQuarter;
  section.value = calls.active_filters?.section ?? state.companyCallSection;
  return el(
    "form",
    { class: "oss-search-row co-call-filters", onsubmit: (e) => { e.preventDefault(); submit(); } },
    quarter, section, query,
    el("button", { class: "btn", type: "submit" }, pick("检索", "Search")),
    query.value || quarter.value || section.value
      ? el("button", { class: "btn", type: "button", onclick: () => apply("", "", "") }, pick("重置", "Reset"))
      : null,
  );
}

export async function renderCompanyView(root, gen, symbolFromRoute = null) {
  if (symbolFromRoute) {
    const nextSym = symbolFromRoute.toUpperCase();
    if (state.selectedSymbol && state.selectedSymbol !== nextSym) {
      state.companyCallQuery = "";
      state.companyCallQuarter = "";
      state.companyCallSection = "";
    }
    state.selectedSymbol = nextSym;
  }
  if (!state.selectedSymbol && state.instruments.length > 0) {
    const firstEq = state.instruments.find((i) => i.asset_class !== "cash_equivalent") || state.instruments[0];
    state.selectedSymbol = firstEq.symbol;
  }
  const sym = state.selectedSymbol;
  document.title = `${sym || tr("nav_company")} · ${tr("brand")}`;

  const nodes = [pageBar(tr("nav_company"))];
  if (!sym) {
    nodes.push(el("section", { class: "card card-pad" }, pick("暂无可用标的。", "No instruments available.")));
    root.replaceChildren(...nodes);
    return;
  }

  const qs = new URLSearchParams({ include_comparisons: String(state.includeCompare), bars_limit: "260" });
  if (state.selectedEngine) qs.set("engine_id", state.selectedEngine);
  if (state.companyCallQuery) qs.set("call_query", state.companyCallQuery);
  if (state.companyCallQuarter) qs.set("call_quarter", state.companyCallQuarter);
  if (state.companyCallSection) qs.set("call_section", state.companyCallSection);
  const { ok, data: doc } = await fetchJson(`/api/terminal/company/${encodeURIComponent(sym)}?${qs.toString()}`);
  if (gen !== state.renderGeneration) return;

  function applyCallFilters(query = "", quarter = "", section = "") {
    state.companyTab = "calls";
    state.companyCallQuery = query;
    state.companyCallQuarter = quarter;
    state.companyCallSection = section;
    renderCompanyView(root, ++state.renderGeneration, sym);
  }

  if (!ok || !doc || ["error", "invalid_arguments", "unavailable"].includes(doc.status)) {
    nodes.push(el("section", { class: "card card-pad" },
      el("p", { class: "macro-warn", role: "alert" }, (doc?.warnings || [tr("unavailable")]).join(" ")),
      doc?.reason_code === "INVALID_QUERY" && el("button", {
        class: "btn", type: "button", onclick: () => applyCallFilters(),
      }, pick("重置", "Reset")),
    ));
    root.replaceChildren(...nodes);
    return;
  }

  const research = doc.research || {};
  const inst = research.instrument || {};
  const latestBar = research.latest_bar || {};
  const val = research.valuation || {};
  const pos = research.position || {};
  const kline = doc.kline || {};
  const bars = kline.bars || [];
  const ind = kline.latest_indicators || {};
  const fundamentals = doc.fundamentals || [];
  const calls = doc.earnings_calls || {};
  const sigs = research.signals || {};
  const evals = sigs.evaluations || [];
  const comparisons = sigs.comparisons || {};

  const activateTab = (key) => {
    state.companyTab = key;
    drawCompany();
  };

  // Instrument switcher bar
  const drawCompany = () => {
    const symSel = el(
      "select",
      {
        onchange: (e) => {
          if (state.onNavigate) state.onNavigate(`company/${encodeURIComponent(e.target.value)}`);
        },
      },
      ...state.instruments.map((item) =>
        el("option", { value: item.symbol }, `${item.symbol} · ${item.name || item.symbol} (${labelAsset(item.asset_class)})`),
      ),
    );
    symSel.value = sym;

    const wrap = el("div", { id: "co-workspace" });
    wrap.appendChild(
      el(
        "div",
        { class: "co-switcher" },
        el("label", {}, pick("切换标的", "Symbol")),
        symSel,
        createGuideTrigger("guide-company"),
      ),
    );

    // Sticky company summary header + tabs
    const headerCard = el(
      "div",
      { class: "co-header", "data-guide-target": "co-header" },
      el(
        "div",
        { class: "co-summary" },
        el(
          "div",
          { class: "co-identity" },
          el(
            "div",
            {},
            el("h1", {}, inst.symbol || sym),
            el("span", { class: "oss-pill" }, labelAsset(inst.asset_class)),
            el("span", { class: "oss-pill oss-pill-muted" }, inst.sector || "—"),
            el("span", { class: "oss-pill oss-pill-muted" }, labelCycle(inst.cycle_bucket)),
          ),
          el("p", {}, `${inst.name || sym} · ${pick("截止", "As of")} ${doc.as_of || "—"}`),
        ),
        el(
          "div",
          { class: "market-quote" },
          el("span", { class: "quote-label" }, pick("最新收盘", "Close")),
          el("strong", { class: "quote-value" }, latestBar.available ? fmtNum(latestBar.close, 2) : "—"),
          el("span", { class: "quote-info" }, latestBar.available ? `${latestBar.date} · RSI(14) ${fmtNum(ind.rsi14, 1)}` : "—"),
        ),
        el(
          "div",
          { id: "co-position" },
          pos.available
            ? `${pick("当前持仓权重", "Weight")} ${fmtPct(pos.weight)} · ${pick("市值", "Value")} ${fmtMoney(pos.market_value, pos.currency || inst.currency || "USD")}`
            : pos.reason_code === "REDACTED_BY_PRIVACY_MODE"
              ? pick("持仓明细按当前隐私级别隐藏", "Position hidden by privacy mode")
              : pick("当前未持仓", "Not held"),
        ),
      ),
    );

    // Align with personal Slopberg's 4-tab structure: Overview / K-Line & Tech / Fundamentals & Calls / Ledger
    const isFundamentalsTab = state.companyTab === "fundamentals" || state.companyTab === "calls";
    const tabDefs = [
      ["overview", tr("tab_co_overview")],
      ["kline", tr("tab_co_kline")],
      ["fundamentals", tr("tab_co_fund")],
      ["ledger", tr("tab_co_ledger")],
    ];
    const tabsBar = el(
      "nav",
      { id: "co-tabs", "aria-label": pick("公司研究面板", "Company Tabs") },
      ...tabDefs.map(([key, label]) =>
        el(
          "a",
          {
            href: `#company/${encodeURIComponent(sym)}`,
            "aria-current": (state.companyTab === key || (key === "fundamentals" && isFundamentalsTab)) ? "page" : null,
            onclick: (e) => {
              e.preventDefault();
              activateTab(key);
            },
          },
          label,
        ),
      ),
    );
    headerCard.appendChild(tabsBar);
    wrap.appendChild(headerCard);

    // Tab body
    if (state.companyTab === "ledger") {
      wrap.appendChild(renderCompanyLedger(doc));
    }

    if (state.companyTab === "overview" || state.companyTab === "kline") {
      const avgCost = doc.privacy_mode === "personal" && Number.isFinite(pos.average_cost) && pos.average_cost > 0
        ? pos.average_cost : null;
      wrap.appendChild(renderKlineCard(bars, avgCost));
    }

    if (state.companyTab === "kline" && bars.length) {
      const latest = bars[bars.length - 1];
      const closes = bars.map((b) => Number(b.close)).filter(Number.isFinite);
      const hi52 = closes.length ? Math.max(...closes.slice(-252)) : null;
      const lo52 = closes.length ? Math.min(...closes.slice(-252)) : null;
      const dist200 = Number.isFinite(latest.close) && Number.isFinite(ind.sma200) && ind.sma200 > 0
        ? ((latest.close / ind.sma200) - 1) * 100 : null;
      const distHi = Number.isFinite(latest.close) && hi52 > 0 ? ((latest.close / hi52) - 1) * 100 : null;
      wrap.appendChild(
        el(
          "section",
          { class: "card card-pad" },
          el("div", { class: "co-card-title" }, el("h2", {}, pick("技术结构指标", "Technical Structure Summary"))),
          el(
            "dl",
            { class: "macro-facts" },
            el("div", {}, el("dt", {}, "SMA20 / SMA50"), el("dd", {}, `${fmtNum(ind.sma20, 2)} / ${fmtNum(ind.sma50, 2)}`)),
            el("div", {}, el("dt", {}, "SMA200"), el("dd", {}, `${fmtNum(ind.sma200, 2)}${dist200 != null ? ` (${fmtSigned(dist200, 1, "%")})` : ""}`)),
            el("div", {}, el("dt", {}, "Wilder RSI(14)"), el("dd", {}, fmtNum(ind.rsi14, 1))),
            el("div", {}, el("dt", {}, pick("52 周高 / 低", "52W High / Low")), el("dd", {}, `${fmtNum(hi52, 2)} / ${fmtNum(lo52, 2)}${distHi != null ? ` (${fmtSigned(distHi, 1, "%")})` : ""}`)),
          ),
        ),
      );
    }

    if (state.companyTab === "overview") {
      const sigSection = el(
        "section",
        { class: "card card-pad", "data-guide-target": "co-signals" },
        el(
          "div",
          { class: "co-card-title" },
          el("h2", {}, `${pick("趋势与规则信号摘要", "Trend & Rule Signal Summary")} · ${sigs.primary_engine_id || state.selectedEngine || "—"}`),
        ),
        evals.length ? el("div", { class: "oss-signal-grid" }, ...evals.map(renderSignalCard)) : el("p", { class: "caption" }, pick("暂无信号评估。", "No signal evaluation.")),
      );
      wrap.appendChild(sigSection);

      const compIds = Object.keys(comparisons);
      if (state.includeCompare && compIds.length > 0) {
        for (const cid of compIds) {
          const cRows = comparisons[cid] || [];
          if (!cRows.length) continue;
          wrap.appendChild(
            el(
              "section",
              { class: "card card-pad" },
              el("div", { class: "co-card-title" }, el("h2", {}, `${tr("shadow_title")} · ${cid}`)),
              el("div", { class: "oss-signal-grid" }, ...cRows.map(renderSignalCard)),
            ),
          );
        }
      }
    }

    if (state.companyTab === "overview" || isFundamentalsTab) {
      if (val.available) {
        wrap.appendChild(
          el(
            "section",
            { class: "card card-pad" },
            el("div", { class: "co-card-title" }, el("h2", {}, pick("估值区间与历史分位", "Valuation Band & Percentile"))),
            el(
              "dl",
              { class: "macro-facts" },
              el("div", {}, el("dt", {}, "P/E (TTM)"), el("dd", {}, fmtNum(val.pe_ttm, 1, "x"))),
              el("div", {}, el("dt", {}, pick("3 年估值分位", "3Y P/E Percentile")), el("dd", {}, fmtNum(val.pe_percentile_3y, 1, "%"))),
              el("div", {}, el("dt", {}, pick("合理估值下沿 / 基准 / 上沿", "Fair Value Low / Base / High")), el("dd", {}, `${fmtNum(val.fair_value_low, 0)} / ${fmtNum(val.fair_value_base, 0)} / ${fmtNum(val.fair_value_high, 0)}`)),
              el("div", {}, el("dt", {}, pick("估值口径", "Method")), el("dd", {}, val.method || "composite")),
            ),
            el("div", { class: "oss-svg-box" }, svgValuationRangeBar(val.fair_value_low, val.fair_value_high, latestBar.close)),
          ),
        );
      }

      wrap.appendChild(
        el(
          "section",
          { class: "card card-pad", "data-guide-target": "co-fundamentals" },
          el("div", { class: "co-card-title" }, el("h2", {}, pick("历史时点财务（严格按申报日 PIT 过滤）", "Point-in-Time Fundamentals (Filing-Date Causal)"))),
          fundamentals.length
            ? el(
                "div",
                { class: "mr-table-scroll" },
                el(
                  "table",
                  {},
                  el(
                    "thead",
                    {},
                    el(
                      "tr",
                      {},
                      el("th", {}, pick("报告期末", "Period End")),
                      el("th", {}, pick("周期", "Type")),
                      el("th", {}, pick("营收同比", "Rev YoY")),
                      el("th", {}, pick("自由现金流同比", "FCF YoY")),
                      el("th", {}, pick("自由现金流", "FCF")),
                      el("th", {}, pick("稀释 EPS", "Diluted EPS")),
                      el("th", {}, pick("申报编号", "Filing Ref")),
                    ),
                  ),
                  el(
                    "tbody",
                    {},
                    ...fundamentals.map((f) =>
                      el(
                        "tr",
                        {},
                        el("th", { scope: "row" }, f.period_end),
                        el("td", {}, f.period_type),
                        el("td", {}, fmtPct(f.revenue_yoy_pct, true, 1)),
                        el("td", {}, fmtPct(f.fcf_yoy_pct, true, 1)),
                        el("td", {}, fmtNum(f.free_cash_flow, 1)),
                        el("td", {}, fmtNum(f.diluted_eps, 2)),
                        el("td", {}, f.filing_ref || "—"),
                      ),
                    ),
                  ),
                ),
              )
            : el(
                "div",
                { class: "onb-empty-cta" },
                el("p", { class: "caption" }, pick("该标的暂无财务报表记录（非个股 ETF 属正常情况）。", "No fundamental filings loaded for this instrument.")),
                el("button", { type: "button", class: "btn btn-small", onclick: () => state.onNavigate && state.onNavigate("onboarding/fundamentals") }, pick("查看 SEC 财报抓取指引 →", "How to sync SEC filings →")),
              ),
        ),
      );
    }

    if (state.companyTab === "overview" || isFundamentalsTab) {
      const quarters = calls.quarters || [];
      const excerpts = calls.excerpts || [];
      const searchErr = calls.search_error || null;
      wrap.appendChild(
        el(
          "section",
          { class: "card card-pad", "data-guide-target": "co-calls" },
          el(
            "div",
            { class: "co-card-title" },
            el("h2", {}, pick("财报电话会检索（PIT 证据库）", "Earnings Call Evidence & Search")),
            el("span", { class: "caption" }, `${pick("已覆盖季度", "Quarters")}: ${quarters.length}`),
          ),
          callFilterForm(calls, applyCallFilters),
          calls.total_count > excerpts.length
            ? el("p", { class: "caption" }, pick(
                `共 ${calls.total_count} 段，显示最近 ${excerpts.length} 段。选择季度查看该季全部匹配记录。`,
                `Showing the latest ${excerpts.length} of ${calls.total_count} turns. Choose a quarter to view all matches for it.`,
              ))
            : null,
          searchErr ? el("p", { class: "macro-warn" }, pick("暂时无法加载电话会记录。", "Call transcripts are currently unavailable.")) : null,
          !searchErr && excerpts.length
            ? el(
                "div",
                {},
                ...excerpts.map((item) =>
                  el(
                    "article",
                    { class: "live-seg is-chair" },
                    el(
                      "div",
                      { class: "live-seg-meta" },
                      el("span", { class: "live-speaker-tag is-chair" },
                        [item.period, item.speaker, item.role, callSectionLabel(item.section)].filter(Boolean).join(" · ")),
                      item.matched_terms?.length ? el("span", { class: "oss-pill oss-pill-warn" }, `${pick("命中", "Matched")}: ${item.matched_terms.join(", ")}`) : null,
                    ),
                    el("p", { class: "live-seg-en" }, item.text || ""),
                  ),
                ),
              )
            : !searchErr
              ? el(
                  "div",
                  { class: "onb-empty-cta" },
                  el("p", { class: "caption" }, pick("暂无匹配的电话会记录。", "No matching earnings call excerpts.")),
                  quarters.length ? null : el("button", {
                    type: "button", class: "btn btn-small",
                    onclick: () => state.onNavigate && state.onNavigate("onboarding/earnings_calls"),
                  }, pick("查看电话会 JSON 导入指引 →", "How to import call transcripts →")),
                )
              : null,
        ),
      );
    }

    const guidedCo = wrapWithGuide(wrap, {
      storageKey: "company",
      cardId: "guide-company",
      labelZh: "公司研究引导",
      labelEn: "Company Guide",
      activeTab: state.companyTab,
      activateTab,
      steps: [
        {
          nameZh: "标的概览",
          nameEn: "Header",
          tab: "overview",
          target: "co-header",
          titleZh: "核对标的分类、最新收盘与当前持仓",
          titleEn: "Check asset classification, close price & position",
          lookZh: "顶部显示资产类别、板块、周期暴露、最新收盘价与持仓权重。下方标签可切换概览、K 线、财务估值、财报会议和台账。",
          lookEn: "The sticky summary combines asset class, sector, cycle bucket, latest close, and your holding weight, with instant sub-tabs below.",
          readZh: `${inst.symbol || sym} 最新收盘 ${latestBar.available ? fmtNum(latestBar.close, 2) : "—"}，Wilder RSI(14) ${fmtNum(ind.rsi14, 1)}。`,
          readEn: `${inst.symbol || sym} latest close ${latestBar.available ? fmtNum(latestBar.close, 2) : "—"}, Wilder RSI(14) ${fmtNum(ind.rsi14, 1)}.`,
          whyZh: "先确认资产类型（个股 / ETF / 现金等价物），避免把权益估值或财报逻辑误用到债券或现金 ETF 上。",
          whyEn: "Confirming asset class first prevents applying equity valuation or filing rules to bond or cash ETFs.",
        },
        {
          nameZh: "K 线结构",
          nameEn: "K-Line",
          tab: "kline",
          target: "co-kline",
          titleZh: "观察日线 K 线与 SMA20/50/200 均线排列",
          titleEn: "Inspect OHLCV candlesticks and SMA20/50/200",
          lookZh: "切换显示区间和均线。悬停、轻触或用方向键选择交易日，上方会显示当日价格、涨跌幅、成交量及 Wilder RSI(14)。",
          lookEn: "Choose a window and moving averages. Hover, tap or use the arrow keys to inspect daily prices, change, volume and Wilder RSI(14).",
          readZh: `SMA20 ${fmtNum(ind.sma20, 2)} · SMA50 ${fmtNum(ind.sma50, 2)} · SMA200 ${fmtNum(ind.sma200, 2)}。`,
          readEn: `SMA20 ${fmtNum(ind.sma20, 2)} · SMA50 ${fmtNum(ind.sma50, 2)} · SMA200 ${fmtNum(ind.sma200, 2)}.`,
          whyZh: "200 日均线决定长期趋势方向，Wilder RSI(14) 帮助识别短期超买（≥70）或超卖（≤30）区间。",
          whyEn: "SMA200 anchors the primary trend while Wilder RSI(14) flags short-term overbought (≥70) or oversold (≤30) stretches.",
        },
        {
          nameZh: "动态信号",
          nameEn: "Signals",
          tab: "overview",
          target: "co-signals",
          titleZh: "交叉核对主引擎与影子引擎的买卖评估",
          titleEn: "Review primary and shadow buy/trim signal evaluations",
          lookZh: "展示当前活跃 SignalEngine 对该标的买入与减仓两侧的因子拆解与熔断状态。",
          lookEn: "Shows buy and trim factor breakdowns plus veto status from the active SignalEngine and any shadow engines.",
          readZh: `当前已输出 ${evals.length} 条主引擎（${sigs.primary_engine_id || state.selectedEngine || "—"}）评估。`,
          readEn: `${evals.length} primary evaluations from ${sigs.primary_engine_id || state.selectedEngine || "—"}.`,
          whyZh: "把规则信号与价格结构、基本面并列阅读，比单看涨跌更容易避免情绪化追高或杀跌。",
          whyEn: "Reading deterministic signals alongside price structure and fundamentals prevents emotional chasing.",
        },
        {
          nameZh: "财报",
          nameEn: "Filings",
          tab: "fundamentals",
          target: "co-fundamentals",
          titleZh: "核对当时已披露的财务数据",
          titleEn: "Review filings available as of the selected date",
          lookZh: "财务表按实际申报日过滤。对比不同报告期的营收与自由现金流增速。",
          lookEn: "The table uses actual filing dates. Compare revenue and free cash flow growth across reporting periods.",
          readZh: `已载入 ${fundamentals.length} 期财务数据。`,
          readEn: `${fundamentals.length} reporting periods loaded.`,
        },
        {
          nameZh: "电话会",
          nameEn: "Calls",
          tab: "calls",
          target: "co-calls",
          titleZh: "检索财报电话会原文",
          titleEn: "Search earnings call transcripts",
          lookZh: "选择季度，分别查看管理层发言和问答环节。也可输入关键词，跨季度比较同一话题。",
          lookEn: "Choose a quarter to read prepared remarks or Q&A. Add a keyword to follow a topic across quarters.",
          readZh: `覆盖 ${(calls.quarters || []).length} 季财报电话会。`,
          readEn: `${(calls.quarters || []).length} quarters of earnings calls loaded.`,
        },
        {
          nameZh: "台账",
          nameEn: "Ledger",
          tab: "ledger",
          target: "co-ledger",
          titleZh: "复盘单只标的的成交与决策",
          titleEn: "Review this symbol’s trades and decisions",
          lookZh: "在 personal 模式下，核对先进先出法计算的持仓成本与已实现盈亏，再对照决策日志查看成交后各期相对 SPY 的表现。",
          lookEn: "In personal mode, check FIFO cost and realized P&L, then compare the journal with each trade’s returns against SPY.",
        },
      ],
    });

    root.replaceChildren(pageBar(tr("nav_company")), guidedCo);
  };

  drawCompany();
}
