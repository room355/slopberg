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
  labelAsset,
  labelCycle,
  pageBar,
  pick,
  renderEngineDrawer,
  renderSignalCard,
  state,
  tr,
} from "./core.js";

export async function renderWatchlistView(root, gen) {
  document.title = `${tr("nav_watch")} · ${tr("brand")}`;
  const qs = new URLSearchParams({
    side: state.sideFilter,
    actionable_only: String(state.actionableOnly),
    include_comparisons: String(state.includeCompare),
  });
  if (state.selectedEngine) qs.set("engine_id", state.selectedEngine);
  const { ok, data: env } = await fetchJson(`/api/signals?${qs.toString()}`);
  if (gen !== state.renderGeneration) return;

  const nodes = [pageBar(tr("nav_watch"))];
  if (!ok || !env || ["error", "invalid_arguments", "unavailable"].includes(env.status)) {
    nodes.push(el("section", { class: "card card-pad" }, el("p", { class: "macro-warn" }, (env?.warnings || [tr("unavailable")]).join(" "))));
    root.replaceChildren(...nodes);
    return;
  }

  const payload = env.data || {};
  const sum = payload.summary || {};

  nodes.push(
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
          `${pick("截止交易日", "As of")} ${env.as_of || "—"} · ${pick("主引擎", "Engine")} ${payload.primary_engine_id || state.selectedEngine || "—"} · ${pick("隐私级别", "Privacy")} ${env.privacy_mode}`,
        ),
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
  );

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

  nodes.push(
    el(
      "div",
      { class: "oss-toolbar" },
      el(
        "div",
        { class: "oss-search-row" },
        sideSel,
        el("label", { class: "rail-check" }, actChk, tr("filter_actionable")),
      ),
      renderEngineDrawer({ showShadow: true }),
    ),
  );

  const rows = payload.primary || [];
  if (rows.length === 0) {
    nodes.push(el("section", { class: "card card-pad" }, el("p", { class: "caption" }, pick("当前筛选条件下暂无信号。", "No matching signal evaluations."))));
  } else {
    nodes.push(el("div", { class: "oss-signal-grid" }, ...rows.map(renderSignalCard)));
  }

  const comps = payload.comparisons || {};
  const compIds = Object.keys(comps);
  if (state.includeCompare && compIds.length > 0) {
    for (const cid of compIds) {
      const cRows = comps[cid] || [];
      if (!cRows.length) continue;
      nodes.push(
        el(
          "section",
          { class: "card card-pad" },
          el("h2", { class: "page-title" }, `${tr("shadow_title")} · ${cid}`),
          el("div", { class: "oss-signal-grid" }, ...cRows.map(renderSignalCard)),
        ),
      );
    }
  }

  root.replaceChildren(...nodes);
}

export async function renderCompanyView(root, gen, symbolFromRoute = null, callQuery = "") {
  if (symbolFromRoute) {
    const nextSym = symbolFromRoute.toUpperCase();
    if (state.selectedSymbol && state.selectedSymbol !== nextSym) {
      state.companyCallQuery = "";
    }
    state.selectedSymbol = nextSym;
  }
  state.companyCallQuery = callQuery || "";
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

  const qs = new URLSearchParams({ include_comparisons: String(state.includeCompare), bars_limit: "140" });
  if (state.selectedEngine) qs.set("engine_id", state.selectedEngine);
  if (callQuery) qs.set("call_query", callQuery);
  const { ok, data: doc } = await fetchJson(`/api/terminal/company/${encodeURIComponent(sym)}?${qs.toString()}`);
  if (gen !== state.renderGeneration) return;

  if (!ok || !doc || ["error", "invalid_arguments", "unavailable"].includes(doc.status)) {
    nodes.push(el("section", { class: "card card-pad" }, el("p", { class: "macro-warn" }, (doc?.warnings || [tr("unavailable")]).join(" "))));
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

  // Instrument switcher bar
  const drawCompany = () => {
    const symSel = el(
      "select",
      {
        onchange: (e) => {
          state.selectedSymbol = e.target.value;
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
      ),
    );

    // Sticky company summary header + tabs
    const headerCard = el(
      "div",
      { class: "co-header" },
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

    const tabDefs = [
      ["overview", tr("tab_co_overview")],
      ["kline", tr("tab_co_kline")],
      ["fundamentals", tr("tab_co_fund")],
      ["calls", tr("tab_co_calls")],
    ];
    const tabsBar = el(
      "nav",
      { id: "co-tabs", "aria-label": pick("公司研究面板", "Company Tabs") },
      ...tabDefs.map(([key, label]) =>
        el(
          "a",
          {
            href: `#company/${encodeURIComponent(sym)}`,
            "aria-current": state.companyTab === key ? "page" : null,
            onclick: (e) => {
              e.preventDefault();
              state.companyTab = key;
              drawCompany();
            },
          },
          label,
        ),
      ),
    );
    headerCard.appendChild(tabsBar);
    wrap.appendChild(headerCard);

    // Tab body
    if (state.companyTab === "overview" || state.companyTab === "kline") {
      wrap.appendChild(
        el(
          "section",
          { class: "card card-pad" },
          el(
            "div",
            { class: "co-card-title" },
            el("h2", {}, pick("交互式日线 K 线与均线结构（SMA20 / SMA50 / SMA200）", "Daily OHLCV K-Line & Moving Averages")),
            el(
              "span",
              { class: "caption" },
              `SMA20 ${fmtNum(ind.sma20, 2)} · SMA50 ${fmtNum(ind.sma50, 2)} · SMA200 ${fmtNum(ind.sma200, 2)} · RSI(14) ${fmtNum(ind.rsi14, 1)}`,
            ),
          ),
          el("div", { class: "oss-svg-box" }, svgCandlestickKline(bars)),
        ),
      );
    }

    if (state.companyTab === "overview") {
      const sigSection = el(
        "section",
        { class: "card card-pad" },
        el(
          "div",
          { class: "co-card-title" },
          el("h2", {}, `${pick("动态多因子买卖信号", "Dynamic Signal Evaluation")} · ${sigs.primary_engine_id || state.selectedEngine || "—"}`),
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

    if (state.companyTab === "overview" || state.companyTab === "fundamentals") {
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
          { class: "card card-pad" },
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

    if (state.companyTab === "overview" || state.companyTab === "calls") {
      const searchInput = el("input", {
        type: "search",
        value: callQuery,
        placeholder: pick("输入关键词检索过去 4 季财报会议，如 margin / guidance…", "Search earnings call transcripts (e.g. margin, guidance)…"),
      });
      const searchForm = el(
        "form",
        {
          class: "oss-search-row",
          onsubmit: (e) => {
            e.preventDefault();
            state.companyTab = "calls";
            const q = searchInput.value.trim();
            state.companyCallQuery = q;
            const nextGen = ++state.renderGeneration;
            renderCompanyView(root, nextGen, sym, q);
          },
        },
        searchInput,
        el("button", { class: "btn", type: "submit" }, pick("检索", "Search")),
        callQuery
          ? el(
              "button",
              {
                class: "btn",
                type: "button",
                onclick: () => {
                  state.companyCallQuery = "";
                  const nextGen = ++state.renderGeneration;
                  renderCompanyView(root, nextGen, sym, "");
                },
              },
              pick("重置", "Reset"),
            )
          : null,
      );

      const quarters = calls.quarters || [];
      const excerpts = calls.excerpts || [];
      const searchErr = calls.search_error || null;
      wrap.appendChild(
        el(
          "section",
          { class: "card card-pad" },
          el(
            "div",
            { class: "co-card-title" },
            el("h2", {}, pick("财报电话会检索（PIT 证据库）", "Earnings Call Evidence & Search")),
            el("span", { class: "caption" }, `${pick("已覆盖季度", "Quarters")}: ${quarters.map((q) => q.period).join(" / ") || "—"}`),
          ),
          searchForm,
          searchErr ? el("p", { class: "macro-warn" }, `${pick("检索失败", "Search error")}: ${searchErr}`) : null,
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
                      el("span", { class: "live-speaker-tag is-chair" }, `${item.period || ""} · ${item.speaker || "Speaker"} (${item.section || ""})`),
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
                  el("button", { type: "button", class: "btn btn-small", onclick: () => state.onNavigate && state.onNavigate("onboarding/earnings_calls") }, pick("查看电话会 JSON 导入指引 →", "How to import call transcripts →")),
                )
              : null,
        ),
      );
    }

    root.replaceChildren(pageBar(tr("nav_company")), wrap);
  };

  drawCompany();
}
