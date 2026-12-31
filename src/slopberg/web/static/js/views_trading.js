import {
  allocationColor,
  svgAllocationDonut,
  svgAnnualReturnsChart,
  svgDualLineChart,
  svgSingleYearCurve,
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
  privacyBanner,
  renderEngineDrawer,
  renderSignalCard,
  state,
  svgEl,
  tr,
} from "./core.js";
import { createGuideTrigger, wrapWithGuide } from "./guide.js";

function betaMetric(label, value, days) {
  return el("div", {},
    el("dt", {}, label, Number.isFinite(days) && el("small", {}, pick(` · ${days} 天`, ` · ${days}d`))),
    el("dd", {}, fmtNum(value)),
  );
}

function betaAsymmetry(upside, downside) {
  if (!Number.isFinite(upside) || !Number.isFinite(downside)) return null;
  const watch = downside >= upside + 0.15;
  const note = watch
    ? pick("下行波动有放大风险", "Downside amplification risk")
    : downside <= upside - 0.10
      ? pick("下行敏感度较低", "Lower downside sensitivity")
      : pick("上下行敏感度均衡", "Balanced sensitivity");
  return el("p", { class: "beta-asymmetry", "data-severity": watch ? "watch" : "info" }, note);
}

function structureBadge(note) {
  return el("span", { class: `oss-pill ${note.severity === "watch" ? "oss-pill-warn" : "oss-pill-muted"}` },
    pick(note.badge_zh, note.badge_en),
  );
}

export async function renderPortfolioView(root, gen, activeTab = "overview") {
  document.title = `${activeTab === "risk" ? tr("tab_pf_risk") : tr("nav_portfolio")} · ${tr("brand")}`;
  const qs = new URLSearchParams();
  if (state.selectedEngine) qs.set("engine_id", state.selectedEngine);
  const { ok, status, data: doc } = await fetchJson(`/api/terminal/portfolio?${qs.toString()}`);
  if (gen !== state.renderGeneration) return;

  const nodes = [pageBar(tr("nav_portfolio"))];
  if (status === 403 || doc?.status === "permission_denied") {
    nodes.push(
      el("header", { class: "heading" }, el("h1", { class: "page-title" }, tr("nav_portfolio"))),
      privacyBanner(doc),
    );
    root.replaceChildren(...nodes);
    return;
  }

  if (!ok || !doc || ["error", "invalid_arguments", "unavailable"].includes(doc.status)) {
    nodes.push(el("section", { class: "card card-pad" }, el("p", { class: "macro-warn" }, (doc?.warnings || [tr("unavailable")]).join(" "))));
    root.replaceChildren(...nodes);
    return;
  }

  const ov = doc.overview || {};
  const rm = doc.risk_metrics || {};
  const history = doc.history || [];
  const positions = ov.positions || [];
  const riskRev = doc.risk_review || {};
  const attn = riskRev.attention_count || 0;

  const pfGuideCardId = activeTab === "risk" ? "guide-portfolio-risk" : "guide-portfolio";
  const page = el("div", { class: "portfolio-page" });
  page.appendChild(
    el(
      "header",
      { class: "heading" },
      el(
        "div",
        { class: "headcopy" },
        el("h1", { class: "page-title" }, tr("nav_portfolio")),
        el(
          "p",
          { class: "name-line" },
          `${pick("截止交易日", "As of")} ${doc.as_of || "—"} · ${pick("隐私级别", "Privacy")} ${doc.privacy_mode} · ${pick("风险复核引擎", "Risk Engine")} ${doc.engine_id}`,
        ),
      ),
      createGuideTrigger(pfGuideCardId),
    ),
  );

  // Authentic portfolio tabs: 持仓总览 | 风险与盘后复核
  page.appendChild(
    el(
      "nav",
      { class: "pf-tabs", "aria-label": pick("持仓视图切换", "Portfolio Tabs") },
      el(
        "a",
        {
          href: "#portfolio",
          "aria-current": activeTab === "overview" ? "page" : null,
          onclick: (e) => {
            e.preventDefault();
            if (state.onNavigate) state.onNavigate("portfolio");
          },
        },
        tr("tab_pf_overview"),
      ),
      el(
        "a",
        {
          href: "#portfolio/risk",
          "aria-current": activeTab === "risk" ? "page" : null,
          onclick: (e) => {
            e.preventDefault();
            if (state.onNavigate) state.onNavigate("portfolio/risk");
          },
        },
        tr("tab_pf_risk"),
        attn > 0 ? el("span", { class: "pf-tab-badge" }, attn) : null,
      ),
    ),
  );

  if (activeTab === "risk") {
    const evals = riskRev.evaluations || [];
    page.appendChild(
      el(
        "section",
        { class: "card holding-risk", "data-guide-target": "pf-risk-cards" },
        el(
          "div",
          { class: "co-card-title", "data-guide-target": "pf-risk-engine" },
          el("h2", {}, tr("tab_pf_risk")),
          renderEngineDrawer({ showShadow: false }),
        ),
        el("p", { class: "caption oss-risk-hint" }, pick("对当前持仓标的执行可插拔 SignalEngine 的减仓/风控侧复核；点右上角可切换已安装的信号引擎插件。", "Evaluates held positions via the active SignalEngine (trim/risk side); click the engine pill to switch plugins.")),
        evals.length
          ? el("div", { class: "oss-signal-grid" }, ...evals.map(renderSignalCard))
          : el("p", { class: "risk-empty" }, pick("当前持仓暂无风险复核评估。", "No risk evaluations for current holdings.")),
      ),
    );
    const guidedRisk = wrapWithGuide(page, {
      storageKey: "portfolio-risk",
      cardId: pfGuideCardId,
      labelZh: "持仓风险引导",
      labelEn: "Risk Review Guide",
      steps: [
        {
          nameZh: "切换引擎",
          nameEn: "Engine",
          target: "pf-risk-engine",
          titleZh: "点击右上角胶囊按需切换风控信号引擎",
          titleEn: "Switch SignalEngine plugins via the top-right pill",
          lookZh: "风险复核完全由当前选中的 SignalEngine 减仓/风控（trim）侧驱动，点右上角胶囊可热切其他内置或自定义插件。",
          lookEn: "Post-close risk review runs the trim/risk side of the selected SignalEngine plugin; open the pill to swap plugins anytime.",
          readZh: `当前引擎：${riskRev.engine_id || state.selectedEngine || "—"}，发现 ${attn} 项需关注标的。`,
          readEn: `Active engine: ${riskRev.engine_id || state.selectedEngine || "—"} with ${attn} holding(s) flagged.`,
          whyZh: "把风控逻辑做成可插拔引擎，避免把单一策略写死在持仓页面里。",
          whyEn: "Pluggable engines let you compare different risk frameworks against your exact current holdings.",
        },
        {
          nameZh: "复核卡片",
          nameEn: "Cards",
          target: "pf-risk-cards",
          titleZh: "优先处理高严重度「可执行」与「观察」持仓",
          titleEn: "Triage actionable and watch holdings first",
          lookZh: "绿框为可执行减仓/风控信号，琥珀框为观察预警；点击标的代码可直接跳去公司研究复核 K 线与财报。",
          lookEn: "Green borders indicate actionable trim/risk triggers and amber borders indicate watch alerts; click any symbol to review K-line & filings.",
          readZh: `共复核 ${evals.length} 只当前持仓标的，其中需重点关注 ${attn} 只。`,
          readEn: `Evaluated ${evals.length} held positions; ${attn} require attention.`,
          whyZh: "收盘后按严重度自上而下复核，把注意力集中在真正出现趋势破位、过热或基本面转弱的仓位上。",
          whyEn: "Triaging by severity post-close keeps focus on actual breakdowns, overheating, or fundamental deterioration.",
        },
      ],
    });
    nodes.push(guidedRisk);
    root.replaceChildren(...nodes);
    return;
  }

  // Overview KPI strip
  const latestPt = history.length ? history[history.length - 1] : null;
  page.appendChild(
    el(
      "section",
      { class: "card cost-summary-card", "data-guide-target": "pf-kpi" },
      el(
        "div",
        { class: "cost-summary-head" },
        el("h2", {}, pick("组合资产与盈亏总览", "Portfolio Value & Cumulative Return")),
        el("span", {}, `${ov.currency || "USD"} · ${ov.position_count ?? positions.length} ${pick("个持仓", "holdings")}`),
      ),
      el(
        "div",
        { class: "cost-kpis" },
        el("div", { class: "cost-kpi" }, el("span", {}, pick("组合总市值", "Total Market Value")), el("strong", {}, fmtMoney(ov.total_value, ov.currency))),
        el("div", { class: "cost-kpi" }, el("span", {}, pick("累计浮盈亏", "Unrealized P&L")), el("strong", { class: (ov.unrealized_pnl || 0) >= 0 ? "pnl-pos" : "pnl-neg" }, fmtMoney(ov.unrealized_pnl, ov.currency))),
        el("div", { class: "cost-kpi" }, el("span", {}, pick("区间累计收益（NAV）", "Cumulative Return")), el("strong", { class: (latestPt?.cumulative_return_pct || 0) >= 0 ? "pnl-pos" : "pnl-neg" }, latestPt ? fmtSigned(latestPt.cumulative_return_pct, 2, "%") : "—")),
        el("div", { class: "cost-kpi" }, el("span", {}, pick("基准 SPY 同期收益", "SPY Benchmark")), el("strong", {}, latestPt?.benchmark_cumulative_return_pct != null ? fmtSigned(latestPt.benchmark_cumulative_return_pct, 2, "%") : "—")),
      ),
    ),
  );

  // Authentic Beta + Allocation Donut two-column grid (default per-holding breakdown like personal Slopberg)
  const acEntries = Object.entries(ov.asset_class_weights || {}).sort((a, b) => b[1] - a[1]);
  const holdingSource = [...positions]
    .filter((p) => Number.isFinite(p.weight) && p.weight > 0)
    .sort((a, b) => b.weight - a.weight);
  const buildHoldingEntries = () => {
    if (holdingSource.length <= 12) {
      return holdingSource.map((p) => [p.symbol, p.weight]);
    }
    const top = holdingSource.slice(0, 11).map((p) => [p.symbol, p.weight]);
    const restWt = holdingSource.slice(11).reduce((s, p) => s + p.weight, 0);
    if (restWt > 0) top.push([pick("其他", "Other"), restWt]);
    return top;
  };
  const holdingEntries = buildHoldingEntries();
  const canSplitHoldings = holdingEntries.length > 0;
  let allocMode = canSplitHoldings ? (state.portfolioAllocMode || "holding") : "asset_class";
  let activeSeg = -1;

  const betaCard = el(
    "section",
    { class: "card beta-card" },
    el("h2", {}, pick("组合 Beta", "Portfolio Beta"), el("span", {}, "vs SPY")),
    el("strong", { class: "beta-figure" }, rm.beta_vs_benchmark != null ? fmtNum(rm.beta_vs_benchmark, 2) : "—"),
    el("p", {}, pick("基于可观测历史日收益序列计算", "Estimated from causal daily return series")),
    el(
      "dl",
      {},
      betaMetric("63D Beta", rm.beta_rolling_63d),
      betaMetric("252D Beta", rm.beta_rolling_252d),
      betaMetric(pick("上行 Beta", "Upside Beta"), rm.upside_beta, rm.upside_days),
      betaMetric(pick("下行 Beta", "Downside Beta"), rm.downside_beta, rm.downside_days),
      betaMetric(pick("夏普比率", "Sharpe Ratio"), rm.sharpe_ratio),
      betaMetric(pick("索提诺比率", "Sortino Ratio"), rm.sortino_ratio),
      el("div", {}, el("dt", {}, pick("最大回撤", "Max Drawdown")), el("dd", { class: "pnl-neg" }, rm.max_drawdown != null ? fmtPct(rm.max_drawdown, false, 2) : "—")),
    ),
    betaAsymmetry(rm.upside_beta, rm.downside_beta),
  );

  const allocCard = el("section", { class: "card allocation-card" });
  const drawAlloc = () => {
    const isHolding = allocMode === "holding" && canSplitHoldings;
    const entries = isHolding
      ? holdingEntries
      : acEntries.map(([code, wt]) => [labelAsset(code), wt]);
    const activeEntry = activeSeg >= 0 && activeSeg < entries.length ? entries[activeSeg] : null;
    const centerMain = activeEntry ? fmtPct(activeEntry[1], false, 1) : `${positions.length || entries.length}`;
    const centerSub = activeEntry
      ? activeEntry[0]
      : isHolding
        ? pick("持仓标的", "Positions")
        : pick("资产大类", "Asset Classes");

    const toggleSegment = (idx) => {
      activeSeg = activeSeg === idx ? -1 : idx;
      drawAlloc();
    };

    const modeSwitcher = canSplitHoldings
      ? el(
          "div",
          { class: "alloc-mode-tabs", role: "group", "aria-label": pick("配置维度", "Allocation Mode") },
          el(
            "button",
            {
              type: "button",
              class: "btn btn-small",
              "aria-pressed": String(isHolding),
              onclick: () => {
                allocMode = "holding";
                state.portfolioAllocMode = "holding";
                activeSeg = -1;
                drawAlloc();
              },
            },
            pick("按标的", "By Holding"),
          ),
          el(
            "button",
            {
              type: "button",
              class: "btn btn-small",
              "aria-pressed": String(!isHolding),
              onclick: () => {
                allocMode = "asset_class";
                state.portfolioAllocMode = "asset_class";
                activeSeg = -1;
                drawAlloc();
              },
            },
            pick("按大类", "By Class"),
          ),
        )
      : null;

    allocCard.replaceChildren(
      el(
        "div",
        { class: "alloc-head" },
        el("h2", {}, isHolding ? pick("持仓标的权重分布", "Holding Allocation") : pick("资产大类配置", "Asset-Class Allocation")),
        modeSwitcher,
      ),
      el(
        "div",
        { class: "allocation-layout" },
        svgAllocationDonut(entries, centerMain, centerSub, { activeIndex: activeSeg, onSelect: toggleSegment }),
        el(
          "div",
          { class: "allocation-legend" },
          ...entries.map(([label, wt], idx) => {
            const color = allocationColor(idx);
            const swatch = svgEl(
              "svg",
              { width: 10, height: 10, viewBox: "0 0 10 10", "aria-hidden": "true" },
              svgEl("rect", { width: 10, height: 10, rx: 2, fill: color }),
            );
            return el(
              "button",
              {
                type: "button",
                class: "allocation-key",
                "data-segment": String(idx),
                "aria-pressed": String(activeSeg === idx),
                onclick: () => toggleSegment(idx),
              },
              el("span", { class: "allocation-swatch" }, swatch),
              el("span", {}, label),
              el("b", {}, fmtPct(wt, false, 1)),
            );
          }),
        ),
      ),
    );
  };
  drawAlloc();
  page.appendChild(el("div", { class: "portfolio-grid", "data-guide-target": "pf-beta-alloc" }, betaCard, allocCard));

  // NAV vs SPY cumulative return chart
  if (history.length >= 2) {
    page.appendChild(
      el(
        "section",
        { class: "card cost-summary-card", "data-guide-target": "pf-nav" },
        el(
          "div",
          { class: "cost-summary-head" },
          el("h2", {}, pick("组合累计收益曲线（琥珀）vs 基准 SPY（浅蓝虚线）", "Cumulative Return: Portfolio (Amber) vs SPY (Dashed Blue)")),
          el("span", {}, `${history[0].as_of} → ${history[history.length - 1].as_of}`),
        ),
        el(
          "div",
          { class: "portfolio-research oss-svg-box" },
          svgDualLineChart(history, {
            keyA: "cumulative_return_pct",
            keyB: "benchmark_cumulative_return_pct",
            dateKey: "as_of",
            unit: "%",
          }),
        ),
      ),
    );
  }

  // Risk & Drawdown Quality card (using Treasury risk-free rate!)
  if (rm.status === "available") {
    const recText =
      rm.max_drawdown >= 0
        ? pick("区间无回撤", "No drawdown in period")
        : rm.recovered
          ? `${pick("已于", "Recovered on")} ${rm.recovered_date || rm.trough_date} ${pick("修复", "")}`.trim()
          : pick("截至期末尚未修复", "Unrecovered as of period end");
    page.appendChild(
      el(
        "section",
        { class: "card cost-summary-card", "data-guide-target": "pf-risk-quality" },
        el("div", { class: "cost-summary-head" }, el("h2", {}, pick("风险收益质量与最大回撤", "Risk-Adjusted Quality & Max Drawdown"))),
        el(
          "div",
          { class: "portfolio-research" },
          el("p", { class: "caption" }, `${pick("日收益样本", "Samples")} ${rm.observations} · ${rm.period_start} → ${rm.period_end}`),
          el(
            "dl",
            { class: "macro-facts" },
            el("div", {}, el("dt", {}, pick("年化波动率", "Annualized Volatility")), el("dd", {}, fmtPct(rm.annualized_volatility))),
            el("div", {}, el("dt", {}, pick("年化收益", "Annualized Return")), el("dd", {}, fmtPct(rm.annualized_return))),
            el("div", {}, el("dt", {}, pick("夏普比率", "Sharpe")), el("dd", {}, fmtNum(rm.sharpe_ratio, 2))),
            el("div", {}, el("dt", {}, pick("最大回撤", "Max Drawdown")), el("dd", { class: "pnl-neg" }, fmtPct(rm.max_drawdown))),
          ),
          el("p", {}, `${pick("无风险利率", "Risk-Free Rate")}: ${fmtPct(rm.risk_free_rate_used)}（${pick(rm.risk_free_label || rm.risk_free_source, rm.risk_free_label_en || rm.risk_free_source)}）`),
          el("p", {}, `${pick("最大回撤区间", "Drawdown Window")}: ${rm.peak_date} → ${rm.trough_date}（${recText}）`),
        ),
      ),
    );
  }

  // Sector & Cycle Bucket Exposure card
  const sectorEntries = Object.entries(ov.sector_weights || {}).sort((a, b) => b[1] - a[1]);
  const cycleEntries = Object.entries(doc.cycle_weights || {}).sort((a, b) => b[1] - a[1]);
  page.appendChild(
    el(
      "section",
      { class: "card cost-summary-card" },
      el("div", { class: "cost-summary-head" }, el("h2", {}, pick("板块权重与周期暴露", "Sector Weights & Cycle Exposure"))),
      el(
        "div",
        { class: "portfolio-research" },
        el(
          "div",
          { class: "portfolio-exposures" },
          el(
            "div",
            {},
            el("h3", {}, pick("GICS 板块权重", "Sector Weights")),
            el("ul", {}, ...sectorEntries.map(([sec, w]) => el("li", {}, el("span", {}, sec), el("b", {}, fmtPct(w, false, 1))))),
          ),
          el(
            "div",
            {},
            el("h3", {}, pick("周期暴露", "Cycle Buckets")),
            el("ul", {}, ...cycleEntries.map(([bk, w]) => el("li", {}, el("span", {}, labelCycle(bk)), el("b", {}, fmtPct(w, false, 1))))),
          ),
        ),
      ),
    ),
  );

  if (doc.structure_notes?.length) {
    page.appendChild(el("section", { class: "card cost-summary-card pf-structure-notes" },
      el("div", { class: "cost-summary-head" }, el("h2", {}, pick("ETF 结构风险提示", "ETF Structure Risks"))),
      el("div", { class: "portfolio-research" },
        el("ul", { class: "bond-exposures" }, ...doc.structure_notes.map(note =>
          el("li", {},
            el("b", {}, `${note.symbol} · ${fmtPct(note.weight, false, 1)}`),
            structureBadge(note),
            el("span", {}, el("strong", {}, pick(note.title_zh, note.title_en)), " · ", pick(note.detail_zh, note.detail_en)),
          ),
        )),
      ),
    ));
  }

  // Holdings table with inline SVG valuation band
  const personal = doc.privacy_mode === "personal";
  page.appendChild(
    el(
      "section",
      { class: "card holdings-card", "data-guide-target": "pf-holdings" },
      el(
        "div",
        { class: "holdings-heading" },
        el("h2", {}, pick("持仓明细", "Holdings")),
        el("p", {}, `${positions.length} ${pick("只标的", "positions")} · ${pick("点击代码进入公司研究", "Click ticker for Company Research")}`),
      ),
      el(
        "div",
        { class: "holdings-scroll" },
        el(
          "table",
          {},
          el(
            "thead",
            {},
            el(
              "tr",
              {},
              el("th", {}, pick("标的", "Ticker")),
              el("th", {}, pick("资产类别", "Asset Class")),
              el("th", {}, pick("权重", "Weight")),
              el("th", {}, pick("现价", "Price")),
              personal && [
                el("th", {}, pick("数量", "Qty")),
                el("th", {}, pick("持仓均价", "Avg Cost")),
                el("th", {}, pick("持仓成本", "Cost Basis")),
                el("th", {}, pick("市值", "Market Value")),
                el("th", {}, pick("未实现盈亏", "Unrealized P&L")),
              ],
              el("th", {}, pick("估值区间", "Valuation Band")),
            ),
          ),
          el(
            "tbody",
            {},
            ...positions.map((p) => {
              const v = p.valuation;
              const barClose = p.latest_bar?.available ? p.latest_bar.close : p.market_price;
              const pnlCls = p.unrealized_pnl > 0 ? "pnl-pos" : p.unrealized_pnl < 0 ? "pnl-neg" : "";
              return el(
                "tr",
                {},
                el(
                  "th",
                  { scope: "row" },
                  el(
                    "button",
                    {
                      type: "button",
                      class: "trade-ticker-btn",
                      onclick: () => {
                        if (state.onNavigate) state.onNavigate(`company/${encodeURIComponent(p.symbol)}`);
                      },
                    },
                    p.symbol,
                  ),
                ),
                el("td", {}, labelAsset(p.asset_class), p.structure_badge && structureBadge(p.structure_badge)),
                el("td", {}, fmtPct(p.weight, false, 1)),
                el("td", {}, fmtNum(barClose, 2)),
                personal && [
                  el("td", {}, fmtNum(p.quantity, 4)),
                  el("td", {}, fmtMoney(p.average_cost, ov.currency)),
                  el("td", {}, fmtMoney(p.cost_basis, ov.currency)),
                  el("td", {}, fmtMoney(p.market_value, ov.currency)),
                  el("td", { class: pnlCls }, fmtMoney(p.unrealized_pnl, ov.currency)),
                ],
                el(
                  "td",
                  {},
                  v?.available
                    ? el("div", {}, el("small", {}, `PE ${fmtNum(v.pe_ttm, 1)}x · ${fmtNum(v.pe_percentile_3y, 0)}%`), svgValuationRangeBar(v.fair_value_low, v.fair_value_high, barClose))
                    : "—",
                ),
              );
            }),
          ),
        ),
      ),
    ),
  );

  const guidedPf = wrapWithGuide(page, {
    storageKey: "portfolio",
    cardId: pfGuideCardId,
    labelZh: "持仓总览引导",
    labelEn: "Portfolio Guide",
    steps: [
      {
        nameZh: "收益总览",
        nameEn: "KPIs",
        target: "pf-kpi",
        titleZh: "先看组合市值、现金流 NAV 与基准对比",
        titleEn: "Check total value, cash-flow NAV & SPY benchmark",
        lookZh: "顶部汇总当前持仓市值、未实现浮盈以及扣除出入金干扰后的累计净值收益，并与同期 SPY 基准对照。",
        lookEn: "Summarizes market value, unrealized P&L, and cash-flow-adjusted cumulative return against SPY.",
        readZh: `共 ${positions.length} 只持仓，NAV 收益 ${latestPt ? fmtSigned(latestPt.cumulative_return_pct, 2, "%") : "—"} vs SPY ${latestPt?.benchmark_cumulative_return_pct != null ? fmtSigned(latestPt.benchmark_cumulative_return_pct, 2, "%") : "—"}。`,
        readEn: `${positions.length} holdings; NAV return ${latestPt ? fmtSigned(latestPt.cumulative_return_pct, 2, "%") : "—"} vs SPY ${latestPt?.benchmark_cumulative_return_pct != null ? fmtSigned(latestPt.benchmark_cumulative_return_pct, 2, "%") : "—"}.`,
        whyZh: "用现金流调整后的 NAV 对比 SPY，才能判断选股与择时本身有没有跑赢大盘，而不被加仓金额误导。",
        whyEn: "Cash-flow-adjusted NAV isolates true investment alpha from deposit/withdrawal timing.",
      },
      {
        nameZh: "Beta配置",
        nameEn: "Beta & Mix",
        target: "pf-beta-alloc",
        titleZh: "审视组合 Beta 弹性与大类资产结构",
        titleEn: "Inspect portfolio Beta and asset-class mix",
        lookZh: "左侧显示相对 SPY 的实际历史 Beta、夏普与最大回撤；右侧环图按有效日期目录拆出个股、债券、商品与现金权重。",
        lookEn: "Left shows causal Beta, Sharpe, and max drawdown vs SPY; right donut breaks down equities, bonds, commodities, and cash.",
        readZh: `组合 Beta ${rm.beta_vs_benchmark != null ? fmtNum(rm.beta_vs_benchmark, 2) : "—"}，最大回撤 ${rm.max_drawdown != null ? fmtPct(rm.max_drawdown, false, 2) : "—"}。`,
        readEn: `Portfolio Beta ${rm.beta_vs_benchmark != null ? fmtNum(rm.beta_vs_benchmark, 2) : "—"}, max drawdown ${rm.max_drawdown != null ? fmtPct(rm.max_drawdown, false, 2) : "—"}.`,
        whyZh: "Beta 过高且现金/美债缓冲偏低时，大盘回调会放大账户波动；先定结构再挑个股。",
        whyEn: "High Beta with thin bond/cash cushion amplifies equity drawdowns; verify structure before sizing single names.",
      },
      {
        nameZh: "回撤质量",
        nameEn: "Risk Quality",
        target: rm.status === "available" ? "pf-risk-quality" : "pf-nav",
        titleZh: "结合美债无风险利率评估风险调整后收益",
        titleEn: "Evaluate Treasury-anchored Sharpe, Sortino & drawdown recovery",
        lookZh: "夏普与索提诺比率自动挂钩最近可观测的美债无风险收益率（非硬编码 0%），并标注最大回撤起止区间与是否已修复。",
        lookEn: "Sharpe and Sortino anchor to the latest observable US Treasury yield rather than 0%, alongside peak-to-trough recovery status.",
        readZh: rm.status === "available"
          ? `夏普 ${fmtNum(rm.sharpe_ratio, 2)}，无风险利率 ${fmtPct(rm.risk_free_rate_used)}（${rm.risk_free_source}）。`
          : "历史样本满 20 个交易日后自动解锁完整风险质量指标。",
        readEn: rm.status === "available"
          ? `Sharpe ${fmtNum(rm.sharpe_ratio, 2)} using risk-free rate ${fmtPct(rm.risk_free_rate_used)} (${rm.risk_free_source}).`
          : "Full risk-quality metrics unlock after 20+ trading sessions.",
        whyZh: "在高利率环境下拿无风险美债作基准，才能看清组合承担额外波动是否换来了足够超额收益。",
        whyEn: "Benchmarking excess returns against live Treasury yields reveals whether volatility is genuinely compensated.",
      },
      {
        nameZh: "持仓估值",
        nameEn: "Holdings",
        target: "pf-holdings",
        titleZh: "逐只检查权重、盈亏与估值区间，点击直达研究",
        titleEn: "Scan weights, P&L & valuation bands; click any ticker",
        lookZh: "表格展示单只标的的权重、现价、市值与估值分位条；点击代码直接跳公司研究，或切上方「风险与盘后复核」做收盘风控扫描。",
        lookEn: "Table lists weight, close, value, and valuation range bar; click any ticker for Company Research or open the Risk Review tab above.",
        readZh: `当前展示 ${positions.length} 只持仓，盘后风控引擎有 ${attn} 项待关注提醒。`,
        readEn: `${positions.length} positions listed; ${attn} item(s) flagged in Post-Close Risk Review.`,
        whyZh: "把权重与估值分位放在同一行，能快速识别“仓位很重但估值已处高位”的隐性集中风险。",
        whyEn: "Seeing weight next to valuation percentile immediately surfaces heavy positions trading near stretched multiples.",
      },
    ],
  });

  nodes.push(guidedPf);
  root.replaceChildren(...nodes);
}

function symbolLink(row) {
  return el("a", { class: "trade-ticker-btn", href: `#company/${encodeURIComponent(row.symbol)}` }, row.symbol);
}

function signedValue(value, suffix = "%") {
  const color = value > 0 ? "pnl-pos" : value < 0 ? "pnl-neg" : "";
  return el("span", { class: color }, fmtSigned(value, 2, suffix));
}

// Keep the compact table labels in sync with the full-width column headings.
function reviewTable(columns, rows, emptyText) {
  if (!rows.length) return el("p", { class: "trade-empty" }, emptyText);
  return el("div", { class: "trade-review-scroll", tabindex: "0" },
    el("table", { class: "review-table trade-executions" },
      el("thead", {}, el("tr", {},
        ...columns.map(([label, , cls]) => el("th", { class: cls, scope: "col" }, label)),
      )),
      el("tbody", {}, ...rows.map(row => el("tr", {},
        ...columns.map(([label, render, cls], i) => el(i ? "td" : "th", {
          class: cls, "data-label": label, scope: i ? null : "row",
        }, render(row))),
      ))),
    ),
  );
}

function fmtSignedMoneyNode(value, currency = "USD") {
  if (!Number.isFinite(value)) return el("span", {}, "—");
  const cls = value > 0 ? "pnl-pos" : value < 0 ? "pnl-neg" : "";
  const sign = value > 0 ? "+" : value < 0 ? "-" : "";
  return el("span", { class: cls }, `${sign}${fmtMoney(Math.abs(value), currency)}`);
}

function fmtPpNode(current, prior) {
  if (!Number.isFinite(current) || !Number.isFinite(prior)) return null;
  const pp = current - prior;
  const cls = pp > 0 ? "pnl-pos" : pp < 0 ? "pnl-neg" : "";
  return el("span", { class: cls }, `${fmtSigned(pp, 2, " pp")}`);
}

function renderSingleYearPnlCard(doc, personal, onYearSelected = null) {
  const curves = doc.yearly_curves || {};
  const years = Object.keys(curves).sort();
  if (!years.length) return null;

  let activeYear = state.tradesPnlYear && curves[state.tradesPnlYear] ? state.tradesPnlYear : years[years.length - 1];
  const validMetrics = personal
    ? ["ytd_return_pct", "ytd_total_pnl", "unrealized_pnl", "ytd_realized_pnl"]
    : ["ytd_return_pct"];
  let metric = validMetrics.includes(state.tradesPnlMetric) ? state.tradesPnlMetric : "ytd_return_pct";
  let unrealizedUnit = state.tradesPnlUnit === "ratio" ? "ratio" : "amount";
  let comparePrior = state.tradesPnlComparePrior !== false;

  const section = el("section", {
    id: "trade-pnl",
    class: "trade-review",
    "data-guide-target": "tr-yearly-daily",
  });

  const metricLabels = {
    ytd_return_pct: pick("YTD 回报率 (%)", "YTD Return (%)"),
    ytd_total_pnl: pick("YTD 总盈亏", "YTD Total P&L"),
    unrealized_pnl: pick("账面浮盈亏", "Unrealized P&L"),
    ytd_realized_pnl: pick("YTD 已实现盈亏", "YTD Realized P&L"),
  };

  const draw = () => {
    const curRows = curves[activeYear] || [];
    const priorYear = String(Number(activeYear) - 1);
    const priorRows = curves[priorYear] || [];
    const hasPrior = priorRows.length >= 2;
    const latest = curRows.length ? curRows[curRows.length - 1] : null;
    const canToggleUnit = personal && metric === "unrealized_pnl" && curRows.some((r) => Number.isFinite(r.unrealized_return_pct));
    const field = canToggleUnit && unrealizedUnit === "ratio" ? "unrealized_return_pct" : metric;
    const isRatio = field === "ytd_return_pct" || field === "unrealized_return_pct";
    const activeLabel = field === "unrealized_return_pct"
      ? pick("账面收益率", "Unrealized Return")
      : metricLabels[metric];

    // Calendar-day aligned prior row for KPI comparison
    let latestPrior = null;
    if (hasPrior && latest) {
      const mmdd = latest.mmdd || String(latest.date || "").slice(5);
      for (const pr of priorRows) {
        if ((pr.mmdd || String(pr.date || "").slice(5)) <= mmdd) latestPrior = pr;
      }
    }

    const yoyCompare = (key, ratioMode) => {
      if (!comparePrior || !latestPrior || !latest) return null;
      const curV = latest[key];
      const preV = latestPrior[key];
      if (!Number.isFinite(curV) || !Number.isFinite(preV)) return null;
      return el(
        "small",
        {},
        `${pick("较", "vs")} ${latestPrior.date} `,
        ratioMode ? fmtPpNode(curV, preV) : fmtSignedMoneyNode(curV - preV, "USD"),
      );
    };

    // Peak tracker matching personal pnl-chart.js
    const peakKey = personal && curRows.some((r) => Number.isFinite(r.ytd_total_pnl))
      ? "ytd_total_pnl"
      : "ytd_return_pct";
    let peakRow = null;
    for (const r of curRows) {
      if (Number.isFinite(r[peakKey]) && (!peakRow || r[peakKey] > peakRow[peakKey])) peakRow = r;
    }

    const kpiStrip = personal
      ? el(
          "div",
          { class: "pnl-kpis" },
          el(
            "article",
            {},
            el("span", {}, pick("YTD 总盈亏", "YTD Total P&L")),
            el("strong", {}, fmtSignedMoneyNode(latest?.ytd_total_pnl, "USD")),
            yoyCompare("ytd_total_pnl", false),
          ),
          el(
            "article",
            {},
            el("span", {}, pick("当前账面浮盈亏", "Unrealized P&L")),
            el("strong", {}, fmtSignedMoneyNode(latest?.unrealized_pnl, "USD")),
            el(
              "small",
              {},
              Number.isFinite(latest?.unrealized_return_pct)
                ? `${pick("账面收益率", "Return")} ${fmtSigned(latest.unrealized_return_pct, 2, "%")}`
                : "",
              comparePrior && latestPrior && Number.isFinite(latest?.unrealized_pnl) && Number.isFinite(latestPrior?.unrealized_pnl)
                ? [Number.isFinite(latest?.unrealized_return_pct) ? " · " : "", `${pick("较", "vs")} ${latestPrior.date} `, fmtSignedMoneyNode(latest.unrealized_pnl - latestPrior.unrealized_pnl, "USD")]
                : null,
            ),
          ),
          el(
            "article",
            {},
            el("span", {}, pick("YTD 已实现盈亏", "YTD Realized P&L")),
            el("strong", {}, fmtSignedMoneyNode(latest?.ytd_realized_pnl, "USD")),
            yoyCompare("ytd_realized_pnl", false),
          ),
          el(
            "article",
            {},
            el("span", {}, pick("年内盈亏峰值", "YTD Peak P&L")),
            el(
              "strong",
              {},
              peakKey === "ytd_total_pnl"
                ? fmtSignedMoneyNode(peakRow?.ytd_total_pnl, "USD")
                : signedValue(peakRow?.ytd_return_pct),
            ),
            el("small", {}, peakRow?.date || "—"),
          ),
        )
      : el(
          "div",
          { class: "pnl-kpis" },
          el(
            "article",
            {},
            el("span", {}, `${activeYear} ${pick("YTD 回报率 (TWR)", "YTD Return (TWR)")}`),
            el("strong", {}, signedValue(latest?.ytd_return_pct)),
            yoyCompare("ytd_return_pct", true),
          ),
          el(
            "article",
            {},
            el("span", {}, `${activeYear} SPY ${pick("同期", "Benchmark")}`),
            el("strong", {}, signedValue(latest?.benchmark_ytd_return_pct)),
            Number.isFinite(latest?.ytd_return_pct) && Number.isFinite(latest?.benchmark_ytd_return_pct)
              ? el("small", {}, pick("超额 ", "Excess "), fmtPpNode(latest.ytd_return_pct, latest.benchmark_ytd_return_pct))
              : null,
          ),
          el(
            "article",
            {},
            el("span", {}, pick("年内收益率峰值", "YTD Peak Return")),
            el("strong", {}, signedValue(peakRow?.ytd_return_pct)),
            el("small", {}, peakRow?.date || "—"),
          ),
          el(
            "article",
            {},
            el("span", {}, pick("统计交易日", "Sessions")),
            el("strong", {}, String(curRows.length)),
            el("small", {}, curRows.length ? `${curRows[0].date} → ${latest?.date}` : "—"),
          ),
        );

    const readout = el("output", { class: "pnl-readout" });
    let slider = null;
    let chartSvg = null;

    const inspectIndex = (rawIdx) => {
      if (!chartSvg || !chartSvg.scrubRows?.length) return;
      const idx = chartSvg.setScrubIndex(rawIdx);
      const row = chartSvg.scrubRows[idx];
      const pRow = chartSvg.alignedPriorRows?.[idx] || null;
      if (slider) {
        slider.value = String(idx);
        slider.setAttribute("aria-valuetext", `${row.date} ${activeLabel}`);
      }
      const valNode = isRatio
        ? signedValue(row[field])
        : fmtSignedMoneyNode(row[field], "USD");
      const parts = [
        el("strong", {}, `${pick("日期", "Date")} ${row.date} · ${activeLabel} `, valNode),
      ];
      if (personal) {
        parts.push(
          el("span", {}, `${pick("YTD 总盈亏", "Total")} `, fmtSignedMoneyNode(row.ytd_total_pnl, "USD")),
          el("span", {}, `${pick("账面浮盈亏", "Unrealized")} `, fmtSignedMoneyNode(row.unrealized_pnl, "USD")),
          el("span", {}, `${pick("已实现盈亏", "Realized")} `, fmtSignedMoneyNode(row.ytd_realized_pnl, "USD")),
        );
      } else if (Number.isFinite(row.benchmark_ytd_return_pct)) {
        parts.push(el("span", {}, `SPY `, signedValue(row.benchmark_ytd_return_pct)));
      }
      if (comparePrior && hasPrior) {
        if (pRow && Number.isFinite(pRow[field])) {
          const pVal = isRatio ? signedValue(pRow[field]) : fmtSignedMoneyNode(pRow[field], "USD");
          const delta = isRatio
            ? fmtPpNode(row[field], pRow[field])
            : fmtSignedMoneyNode(row[field] - pRow[field], "USD");
          parts.push(el("span", {}, `${pick("对比", "vs")} ${pRow.date} `, pVal, "（YoY ", delta, "）"));
        } else {
          parts.push(el("span", {}, `${pick("对比", "vs")} ${priorYear} ${pick("同日", "same-day")} —`));
        }
      }
      readout.replaceChildren(...parts);
    };

    chartSvg = svgSingleYearCurve(curRows, priorRows, {
      valueKey: field,
      unit: isRatio ? "%" : "$",
      showPrior: comparePrior && hasPrior,
      yearLabel: activeYear,
      priorLabel: priorYear,
      onInspect: inspectIndex,
    });

    const scrubCount = chartSvg.scrubRows?.length || 0;
    if (scrubCount >= 2) {
      slider = el("input", {
        type: "range",
        "aria-label": pick("按交易日查看盈亏", "Inspect daily P&L by session"),
        min: "0",
        max: String(scrubCount - 1),
        step: "1",
        value: String(scrubCount - 1),
        oninput: () => inspectIndex(Number(slider.value)),
      });
      inspectIndex(scrubCount - 1);
    }

    const availableMetrics = personal
      ? validMetrics.filter((k) => k === "ytd_return_pct" || curRows.some((r) => Number.isFinite(r[k])))
      : ["ytd_return_pct"];

    section.replaceChildren(
      el(
        "header",
        { class: "trade-review-head" },
        el("h2", {}, `${pick("组合盈亏 · 单年逐日曲线", "Portfolio P&L · Daily Curve")} · ${activeYear}`),
        el(
          "div",
          { class: "trade-filters", role: "group", "aria-label": pick("选择年份", "Select year") },
          ...years.map((yr) =>
            el(
              "button",
              {
                type: "button",
                class: "btn btn-small",
                "aria-pressed": String(yr === activeYear),
                onclick: () => {
                  activeYear = yr;
                  state.tradesPnlYear = yr;
                  draw();
                },
              },
              yr,
            ),
          ),
        ),
      ),
      kpiStrip,
      el(
        "div",
        { class: "pnl-controls" },
        el(
          "div",
          { class: "trade-filters", role: "group", "aria-label": pick("盈亏指标", "Metric") },
          ...availableMetrics.map((key) =>
            el(
              "button",
              {
                type: "button",
                class: "btn btn-small",
                "aria-pressed": String(metric === key),
                onclick: () => {
                  metric = key;
                  state.tradesPnlMetric = key;
                  draw();
                },
              },
              metricLabels[key],
            ),
          ),
        ),
        canToggleUnit
          ? el(
              "div",
              { class: "trade-filters", role: "group", "aria-label": pick("盈亏单位", "Unit") },
              ...[["amount", pick("金额 ($)", "Amount ($)")], ["ratio", pick("收益率 (%)", "Return (%)")]].map(([u, label]) =>
                el(
                  "button",
                  {
                    type: "button",
                    class: "btn btn-small",
                    "aria-pressed": String(unrealizedUnit === u),
                    onclick: () => {
                      unrealizedUnit = u;
                      state.tradesPnlUnit = u;
                      draw();
                    },
                  },
                  label,
                ),
              ),
            )
          : null,
        hasPrior
          ? el(
              "button",
              {
                type: "button",
                class: "btn btn-small",
                "data-compare": "toggle",
                "aria-pressed": String(comparePrior),
                onclick: () => {
                  comparePrior = !comparePrior;
                  state.tradesPnlComparePrior = comparePrior;
                  draw();
                },
              },
              pick(`对比 ${priorYear} 同日 (YoY)`, `Overlay ${priorYear} (YoY)`),
            )
          : null,
      ),
      el(
        "div",
        { class: "portfolio-research" },
        el("div", { class: "pnl-stage" }, chartSvg),
        slider,
      ),
      scrubCount >= 2 ? readout : null,
      el(
        "footer",
        { class: "trade-review-help" },
        pick(
          "悬停曲线或拖动滑块可逐日对照当年与去年同日数据（FIFO 口径，不含分红利息）。",
          "Hover the curve or drag the slider to inspect daily FIFO values against the same calendar day last year.",
        ),
      ),
    );
  };

  if (typeof onYearSelected === "function") {
    onYearSelected((yr) => {
      const key = String(yr);
      if (!curves[key]) return;
      activeYear = key;
      state.tradesPnlYear = key;
      draw();
      section.scrollIntoView?.({ behavior: "smooth", block: "start" });
    });
  }

  draw();
  return section;
}

function renderTradePnl(doc, personal) {
  const summary = doc.summary || {};
  const history = doc.history || [];
  const annual = doc.annual_returns || [];
  const portfolio = summary.cumulative_return_pct;
  const benchmark = summary.benchmark_cumulative_return_pct;
  const excess = Number.isFinite(portfolio) && Number.isFinite(benchmark) ? portfolio - benchmark : null;
  const kpis = [
    [pick("组合累计收益", "Portfolio Return"), fmtSigned(portfolio, 2, "%")],
    [pick("基准 SPY 收益", "Benchmark SPY"), fmtSigned(benchmark, 2, "%")],
    ...(personal ? [
      [pick("成交笔数（买 / 卖）", "Trades (Buy/Sell)"), `${summary.transaction_count ?? 0} (${summary.buy_count ?? 0}/${summary.sell_count ?? 0})`],
      [pick("决策记录", "Decisions"), summary.decision_count ?? 0],
    ] : [
      [pick("超额收益", "Excess vs SPY"), fmtSigned(excess, 2, "%")],
      [pick("交易日", "Trading Days"), history.length],
    ]),
  ];
  let selectCurveYear = null;
  const singleYearCard = renderSingleYearPnlCard(doc, personal, (fn) => {
    selectCurveYear = fn;
  });
  return el("div", {},
    el("div", { class: "oss-kpis-4", "data-guide-target": "tr-kpi" },
      ...kpis.map(([label, value]) => el("div", { class: "oss-kpi" }, el("span", {}, label), el("strong", {}, value))),
    ),
    el("section", { class: "card cost-summary-card" },
      el("div", { class: "cost-summary-head" },
        el("h2", {}, pick("现金流调整净值收益 vs SPY", "Cash-Flow-Adjusted NAV vs SPY")),
        el("span", {}, pick("组合为琥珀色实线，SPY 为蓝色虚线", "Portfolio in amber, SPY in dashed blue")),
      ),
      el("div", { class: "portfolio-research oss-svg-box" }, svgDualLineChart(history, {
        keyA: "cumulative_return_pct", keyB: "benchmark_cumulative_return_pct", dateKey: "as_of", unit: "%",
      })),
    ),
    singleYearCard,
    el("section", { class: "trade-review", "data-guide-target": "tr-annual" },
      el("div", { class: "trade-review-head" }, el("h2", {}, pick("年度时间加权收益 vs SPY", "Annual Return vs SPY"))),
      annual.length > 0 && el("div", { class: "portfolio-research oss-svg-box" }, svgAnnualReturnsChart(annual)),
      reviewTable([
        [pick("年份", "Year"), row => selectCurveYear
          ? el("button", { type: "button", class: "btn btn-small", onclick: () => selectCurveYear(row.year) }, String(row.year))
          : row.year],
        [pick("组合", "Portfolio TWR"), row => signedValue(row.portfolio_return_pct), "trade-number"],
        ["SPY", row => signedValue(row.benchmark_return_pct), "trade-number"],
        [pick("超额收益", "Excess"), row => signedValue(row.excess_pct), "trade-number"],
        [pick("交易日", "Trading Days"), row => row.trading_days, "trade-number"],
      ], annual, pick("暂无年度收益记录。", "No annual returns available.")),
    ),
    personal && el("section", { class: "trade-review" },
      el("div", { class: "trade-review-head" }, el("h2", {}, pick("分标的已实现盈亏（FIFO）", "Realized P&L by Symbol (FIFO)"))),
      reviewTable([
        [pick("标的", "Symbol"), symbolLink],
        [pick("买入 / 卖出笔数", "Buys / Sells"), row => `${row.buy_count} / ${row.sell_count}`, "trade-number"],
        [pick("买入量", "Bought"), row => fmtNum(row.buy_qty, 4), "trade-number"],
        [pick("卖出量", "Sold"), row => fmtNum(row.sell_qty, 4), "trade-number"],
        [pick("剩余量", "Remaining"), row => fmtNum(row.remaining_qty, 4), "trade-number"],
        [pick("已售成本", "Cost Basis"), row => fmtNum(row.realized_cost), "trade-number"],
        [pick("净收入", "Net Proceeds"), row => fmtNum(row.realized_proceeds), "trade-number"],
        [pick("总费用", "Total Fees"), row => fmtNum(row.total_fees), "trade-number"],
        [pick("已实现盈亏", "Realized P&L"), row => signedValue(row.realized_pnl, ""), "trade-number"],
        [pick("收益率", "Return"), row => signedValue(row.realized_pnl_pct), "trade-number"],
        [pick("状态", "Status"), row => row.status === "open" ? pick("持仓", "Open") : pick("已清仓", "Closed")],
      ], doc.realized_by_symbol || [], pick("暂无成交记录。", "No executed transactions.")),
    ),
  );
}

function sideLabel(side) {
  return {
    all: pick("全部", "All"),
    buy: pick("买入", "Buy"),
    sell: pick("卖出", "Sell"),
    trim: pick("减仓", "Trim"),
    dividend: pick("分红", "Dividend"),
    deposit: pick("入金", "Deposit"),
    withdrawal: pick("出金", "Withdrawal"),
  }[side] || side;
}

function sideBadge(side) {
  const color = side === "buy" ? "buy" : side === "sell" || side === "trim" ? "sell" : "";
  return el("span", { class: `trade-side ${color}` }, sideLabel(side));
}

function sideFilters(exitSide, onChange) {
  const buttons = ["all", "buy", exitSide].map(side => el("button", {
    type: "button", class: "btn btn-small", "aria-pressed": String(side === "all"),
    onclick: event => {
      for (const button of buttons) button.setAttribute("aria-pressed", String(button === event.currentTarget));
      onChange(side);
    },
  }, sideLabel(side)));
  return el("div", { class: "trade-filters", role: "group", "aria-label": pick("方向", "Side") }, ...buttons);
}

function timingColumn(days, showExcess) {
  const key = `d${days}`;
  return [`+${days}D`, row => [
    signedValue(row.forward?.[`${key}_pct`]),
    showExcess && el("small", {}, "vs SPY ", signedValue(row.forward?.[`${key}_excess_pct`])),
  ], "trade-number"];
}

export function renderDecisions(decisions, { singleSymbol = false } = {}) {
  const columns = [
    [pick("日期", "Date"), row => row.as_of],
    ...(singleSymbol ? [] : [[pick("标的", "Symbol"), symbolLink]]),
    [pick("方向", "Side"), row => sideBadge(row.side)],
    [pick("引擎", "Engine"), row => row.engine_id || "—"],
    [pick("决策", "Decision"), row => el("span", { class: "oss-pill" }, row.decision)],
    timingColumn(5, singleSymbol), timingColumn(20, true), timingColumn(60, singleSymbol),
    [pick("说明", "Note"), row => row.note || "—", "trade-note"],
  ];
  const results = el("div");
  const count = el("span", { role: "status" });
  function update(side) {
    const rows = side === "all" ? decisions : decisions.filter(row => row.side === side);
    count.textContent = `${rows.length} ${pick("条记录", "entries")}`;
    results.replaceChildren(reviewTable(columns, rows, pick("暂无匹配的决策记录。", "No matching decisions.")));
  }
  update("all");
  return el("section", { class: "trade-review", "data-guide-target": "tr-decisions" },
    el("div", { class: "trade-review-head" }, el("h2", {}, pick("决策日志", "Decision Journal")), count),
    sideFilters("trim", update),
    el("p", { class: "trade-review-help" },
      pick("以决策日或之后首个交易日的收盘价为起点。减仓后下跌记为正收益，缺少后续行情时显示 —。",
        "Returns start at the first close on or after the decision. A drop after a trim counts as a gain. A dash means data is unavailable."),
    ),
    results,
  );
}

function renderAttribution(summary) {
  return el("section", { class: "oss-kpis-4 trade-attribution", "data-guide-target": "tr-attribution" },
    ...[5, 20, 60].map(days => {
      const stats = summary?.[`d${days}`];
      return el("div", { class: "oss-kpi" },
        el("span", {}, `+${days}D ${pick("胜率", "Win Rate")} · n=${stats?.sample_count ?? 0}`),
        el("strong", {}, fmtPct(stats?.win_rate_pct, true)),
        el("small", {}, pick("平均超额收益 vs SPY ", "Avg Excess vs SPY "), signedValue(stats?.avg_excess_pct)),
      );
    }),
  );
}

export function renderRecords(transactions, { singleSymbol = false } = {}) {
  const columns = [
    [pick("交易日", "Date"), row => row.trade_date],
    ...(singleSymbol ? [] : [[pick("标的", "Symbol"), symbolLink]]),
    [pick("方向", "Side"), row => sideBadge(row.action)],
    [pick("数量", "Qty"), row => fmtNum(row.quantity, 4), "trade-number"],
    [pick("成交价", "Price"), row => fmtMoney(row.price, row.currency), "trade-number"],
    [pick("费用", "Fees"), row => fmtMoney(row.fees, row.currency), "trade-number"],
    ...[5, 20, 60].map(days => timingColumn(days, true)),
    [pick("备注", "Note"), row => row.note || "—", "trade-note"],
  ];
  const pageSize = 25;
  let page = 1;
  let side = "all";
  let filtered = transactions;
  const results = el("div");
  const count = el("span", { role: "status" });
  const counter = el("span", { "aria-live": "polite" });
  const prev = el("button", { type: "button", class: "btn btn-small", onclick: () => showPage(page - 1) }, pick("上一页", "Previous"));
  const next = el("button", { type: "button", class: "btn btn-small", onclick: () => showPage(page + 1) }, pick("下一页", "Next"));

  function showPage(number) {
    const pages = Math.max(1, Math.ceil(filtered.length / pageSize));
    page = Math.max(1, Math.min(number, pages));
    const offset = (page - 1) * pageSize;
    results.replaceChildren(reviewTable(columns, filtered.slice(offset, offset + pageSize),
      pick("暂无匹配的成交记录。", "No matching records.")));
    counter.textContent = `${page} / ${pages}`;
    prev.disabled = page === 1;
    next.disabled = page === pages;
  }

  function filterRecords() {
    const query = (search.value || "").trim().toLowerCase();
    filtered = transactions.filter(tx =>
      (side === "all" || tx.action === side)
      && (!query || (!singleSymbol && tx.symbol.toLowerCase().includes(query)) || tx.note?.toLowerCase().includes(query)));
    count.textContent = `${filtered.length} / ${transactions.length} ${pick("笔成交", "records")}`;
    showPage(1);
  }

  const filters = sideFilters("sell", value => { side = value; filterRecords(); });
  const prompt = singleSymbol ? pick("搜索备注", "Search notes") : pick("搜索标的或备注", "Search symbol or note");
  const search = el("input", { type: "search", placeholder: prompt, "aria-label": prompt, oninput: filterRecords });
  filters.appendChild(search);
  filterRecords();

  return el("section", { class: "trade-review", "data-guide-target": "tr-ledger" },
    el("div", { class: "trade-review-head" }, el("h2", {}, pick("成交明细（FIFO）", "Execution Ledger (FIFO)")), count),
    filters,
    el("p", { class: "trade-review-help" },
      pick("筛选只影响下表。各列依次显示成交后的择时收益和相对 SPY 的超额收益。卖出后下跌记为正收益，缺少行情时显示 —。",
        "Filters apply to the table only. Each horizon shows the timing return and excess vs SPY. A drop after a sale counts as a gain. A dash means data is unavailable."),
    ),
    results,
    el("div", { class: "trade-pagination" }, prev, counter, next),
  );
}

function csvSetup() {
  return el("details", { class: "trade-review trade-setup", "data-guide-target": "tr-csv" },
    el("summary", {}, pick("接入本地券商 CSV 账本", "Connect a Local Broker CSV")),
    el("p", { class: "caption" },
      pick("将成交记录整理为以下格式，保存到 ./local/data/trades.csv。用 --provider local --data-dir ./local/data --privacy-mode personal 启动终端。",
        "Save your executions in this format at ./local/data/trades.csv and start the terminal with --provider local --data-dir ./local/data --privacy-mode personal."),
    ),
    el("pre", { class: "oss-code" }, "trade_date,symbol,action,quantity,price,fees,currency,note\n2026-01-05,AAPL,buy,10,192.50,0,USD,Initial entry"),
    el("a", { class: "btn btn-small", href: "#onboarding/portfolio" }, pick("打开完整接入向导 →", "Open Import Guide →")),
  );
}

function tradeGuideSteps(doc, personal) {
  const steps = [{
    nameZh: "盈亏", nameEn: "P&L", tab: "pnl", target: "tr-kpi",
    titleZh: "对比组合和 SPY 的累计收益",
    titleEn: "Compare cumulative returns with SPY",
    lookZh: "净值曲线扣除了出入金影响。下方年度表按年复合每日收益，交易日数显示各年覆盖的时间范围。",
    lookEn: "The NAV curve adjusts for cash flows. Annual returns compound the daily returns in each year. Check the trading-day count for partial years.",
    readZh: `组合累计收益 ${fmtSigned(doc.summary?.cumulative_return_pct, 2, "%")}。`,
    readEn: `Portfolio return ${fmtSigned(doc.summary?.cumulative_return_pct, 2, "%")}.`,
  }];
  if (!personal) {
    steps.push({
      nameZh: "年度", nameEn: "Annual", tab: "pnl", target: "tr-annual",
      titleZh: "核对每年的超额收益",
      titleEn: "Review annual excess returns",
      lookZh: "超额收益等于组合收益减去 SPY 收益。缺少基准行情时显示 —。分标的盈亏、决策和成交明细仅供 personal 模式查看。",
      lookEn: "Excess is the portfolio return minus SPY. A dash indicates missing data. Per-symbol results, decisions and fills require personal mode.",
    });
    return steps;
  }
  return steps.concat([
    {
      nameZh: "决策", nameEn: "Decisions", tab: "decisions", target: "tr-decisions",
      titleZh: "对照当时的决策说明与后续表现",
      titleEn: "Compare your reasoning with later returns",
      lookZh: "按买入或减仓筛选决策。点击标的可查看公司研究。减仓后股价下跌时，择时收益为正。",
      lookEn: "Filter by Buy or Trim. Open a ticker for Company Research. A price drop after a trim gives a positive timing return.",
    },
    {
      nameZh: "择时", nameEn: "Timing", tab: "records", target: "tr-attribution",
      titleZh: "查看成交后各时段的胜率与平均超额收益",
      titleEn: "Check win rates and excess vs SPY",
      lookZh: "每个时段只计入已有后续行情的成交。n 为该时段的样本数，胜率为择时收益为正的比例。",
      lookEn: "Each horizon counts only fills with an observed return. The sample size is n. The win rate is the share of positive timing returns.",
    },
    {
      nameZh: "明细", nameEn: "Records", tab: "records", target: "tr-ledger",
      titleZh: "按标的或备注查找成交",
      titleEn: "Search for an execution",
      lookZh: "搜索可结合买卖方向筛选。卖出后股价下跌记为正收益。按先进先出法计算的实际盈亏见组合盈亏页。",
      lookEn: "Combine a symbol or note with a side filter. A drop after a sale gives a positive timing return. See Portfolio P&L for realized gains using FIFO.",
    },
    {
      nameZh: "接入", nameEn: "CSV", tab: "records", target: "tr-csv",
      titleZh: "接入本地成交记录",
      titleEn: "Connect a local ledger",
      lookZh: "展开下方说明查看 CSV 模板和完整接入向导。终端只读，本地更新 trades.csv 后即可重新加载。",
      lookEn: "Expand the CSV instructions for a template and the import guide. The terminal reads your local trades.csv file.",
    },
  ]);
}

export async function renderTradesView(root, gen, tabFromRoute = "pnl") {
  document.title = `${tr("nav_trades")} · ${tr("brand")}`;
  const { ok, status, data: doc } = await fetchJson("/api/terminal/trades");
  if (gen !== state.renderGeneration) return;

  const tabs = [
    ["pnl", pick("组合盈亏", "Portfolio P&L")],
    ["decisions", pick("我的决策", "Decisions")],
    ["records", pick("成交记录", "Records")],
  ];
  state.tradesTab = tabs.some(([key]) => key === tabFromRoute) ? tabFromRoute : "pnl";

  const nodes = [pageBar(tr("nav_trades"))];
  if (status === 403 || doc?.status === "permission_denied") {
    nodes.push(
      el("header", { class: "heading" }, el("h1", { class: "page-title" }, tr("nav_trades"))),
      privacyBanner(doc),
    );
    root.replaceChildren(...nodes);
    return;
  }

  if (!ok || !doc) {
    nodes.push(el("section", { class: "card card-pad" }, el("p", { class: "macro-warn" }, tr("unavailable"))));
    root.replaceChildren(...nodes);
    return;
  }

  const personal = doc.privacy_mode === "personal" && doc.ledger_status !== "redacted_analytics";
  // The three panels share one response. A guide step replaces the current URL.
  function activateTab(tab, fromGuide = true) {
    if (tab === state.tradesTab) return;
    state.tradesTab = tab;
    const url = `#trades/${tab}`;
    if (fromGuide) window.history?.replaceState?.(null, "", url);
    else window.history?.pushState?.(null, "", url);
    draw();
  }

  function draw() {
    const page = el("div", { class: "trades-page" },
      el("header", { class: "heading" },
        el("div", { class: "headcopy" },
          el("h1", { class: "page-title" }, tr("nav_trades")),
          el("p", { class: "name-line" }, `${pick("截止", "As of")} ${doc.as_of || "—"} · ${pick("隐私级别", "Privacy")} ${doc.privacy_mode}`),
        ),
        createGuideTrigger("guide-trades"),
      ),
      el("nav", { class: "pf-tabs trade-tabs", "aria-label": tr("nav_trades") },
        ...tabs.map(([key, label]) => el("a", {
          href: `#trades/${key}`,
          "aria-current": state.tradesTab === key ? "page" : null,
          onclick: event => {
            if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            activateTab(key, false);
          },
        }, label)),
      ),
      doc.truncated && el("p", { class: "trade-warning", role: "status" },
        pick("部分记录未加载，汇总数据可能不完整。", "Incomplete data. Totals reflect only the records loaded.")),
    );

    if (state.tradesTab === "pnl") page.appendChild(renderTradePnl(doc, personal));
    if (!personal) {
      page.appendChild(el("p", { class: "trade-banner", "data-guide-target": "tr-privacy" },
        pick("分标的盈亏、决策和成交记录仅在本机 personal 模式下可见。", "Per-symbol P&L, decisions and records require --privacy-mode personal."),
      ));
    } else if (state.tradesTab === "decisions") {
      page.appendChild(renderDecisions(doc.decisions || []));
    } else if (state.tradesTab === "records") {
      page.append(renderAttribution(doc.attribution_summary), renderRecords(doc.transactions || []), csvSetup());
    }

    const guided = wrapWithGuide(page, {
      storageKey: "trades", cardId: "guide-trades",
      labelZh: "交易台账引导", labelEn: "Trade Ledger Guide",
      activeTab: state.tradesTab, activateTab, steps: tradeGuideSteps(doc, personal),
    });
    root.replaceChildren(...nodes, guided);
  }

  draw();
}
