import {
  allocationColor,
  svgAllocationDonut,
  svgDualLineChart,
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

  // Authentic Beta + Allocation Donut two-column grid
  const acEntries = Object.entries(ov.asset_class_weights || {}).sort((a, b) => b[1] - a[1]);
  const betaCard = el(
    "section",
    { class: "card beta-card" },
    el("h2", {}, pick("组合 Beta", "Portfolio Beta"), el("span", {}, "vs SPY")),
    el("strong", { class: "beta-figure" }, rm.beta_vs_benchmark != null ? fmtNum(rm.beta_vs_benchmark, 2) : "—"),
    el("p", {}, pick("基于可观测历史日收益序列计算", "Estimated from causal daily return series")),
    el(
      "dl",
      {},
      el("div", {}, el("dt", {}, pick("夏普比率", "Sharpe Ratio")), el("dd", {}, rm.sharpe_ratio != null ? fmtNum(rm.sharpe_ratio, 2) : "—")),
      el("div", {}, el("dt", {}, pick("索提诺比率", "Sortino Ratio")), el("dd", {}, rm.sortino_ratio != null ? fmtNum(rm.sortino_ratio, 2) : "—")),
      el("div", {}, el("dt", {}, pick("最大回撤", "Max Drawdown")), el("dd", { class: "pnl-neg" }, rm.max_drawdown != null ? fmtPct(rm.max_drawdown, false, 2) : "—")),
    ),
  );

  const allocCard = el(
    "section",
    { class: "card allocation-card" },
    el("h2", {}, pick("资产大类配置", "Asset-Class Allocation")),
    el(
      "div",
      { class: "allocation-layout" },
      svgAllocationDonut(acEntries, `${positions.length}`, pick("持仓标的", "Positions")),
      el(
        "div",
        { class: "allocation-legend" },
        ...acEntries.map(([code, wt], idx) => {
          const color = allocationColor(idx);
          const swatch = svgEl(
            "svg",
            { width: 10, height: 10, viewBox: "0 0 10 10", "aria-hidden": "true" },
            svgEl("rect", { width: 10, height: 10, rx: 2, fill: color }),
          );
          return el(
            "div",
            { class: "allocation-key" },
            el("span", { class: "allocation-swatch" }, swatch),
            el("span", {}, labelAsset(code)),
            el("b", {}, fmtPct(wt, false, 1)),
          );
        }),
      ),
    ),
  );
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
                        state.selectedSymbol = p.symbol;
                        if (state.onNavigate) state.onNavigate(`company/${encodeURIComponent(p.symbol)}`);
                      },
                    },
                    p.symbol,
                  ),
                ),
                el("td", {}, labelAsset(p.asset_class)),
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

export async function renderTradesView(root, gen) {
  document.title = `${tr("nav_trades")} · ${tr("brand")}`;
  const { ok, status, data: doc } = await fetchJson("/api/terminal/trades");
  if (gen !== state.renderGeneration) return;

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

  const sum = doc.summary || {};
  const history = doc.history || [];
  const txs = doc.transactions || [];
  const decisions = doc.decisions || [];

  const page = el("div", { class: "trades-page" });
  page.appendChild(
    el(
      "header",
      { class: "heading" },
      el(
        "div",
        { class: "headcopy" },
        el("h1", { class: "page-title" }, tr("nav_trades")),
        el("p", { class: "name-line" }, `${pick("截止", "As of")} ${doc.as_of || "—"} · ${pick("隐私级别", "Privacy")} ${doc.privacy_mode} · ${pick("只读安全台账", "Read-Only PIT Ledger")}`),
      ),
      createGuideTrigger("guide-trades"),
    ),
    el(
      "div",
      { class: "oss-kpis-4", "data-guide-target": "tr-kpi" },
      el("div", { class: "oss-kpi" }, el("span", {}, pick("组合累计收益", "Portfolio Return")), el("strong", {}, sum.cumulative_return_pct != null ? fmtSigned(sum.cumulative_return_pct, 2, "%") : "—")),
      el("div", { class: "oss-kpi" }, el("span", {}, pick("基准 SPY 收益", "Benchmark SPY")), el("strong", {}, sum.benchmark_cumulative_return_pct != null ? fmtSigned(sum.benchmark_cumulative_return_pct, 2, "%") : "—")),
      el("div", { class: "oss-kpi" }, el("span", {}, pick("成交笔数（买 / 卖）", "Executed Trades")), el("strong", {}, sum.transaction_count != null ? `${sum.transaction_count} (${sum.buy_count}/${sum.sell_count})` : tr("redacted"))),
      el("div", { class: "oss-kpi" }, el("span", {}, pick("信号决策记录", "Decision Journal")), el("strong", {}, sum.decision_count != null ? sum.decision_count : tr("redacted"))),
    ),
  );

  if (history.length >= 2) {
    page.appendChild(
      el(
        "section",
        { class: "card cost-summary-card" },
        el("div", { class: "cost-summary-head" }, el("h2", {}, pick("组合盈亏与净值曲线（现金流调整 NAV）", "Cash-Flow-Adjusted NAV & P&L Curve"))),
        el("div", { class: "portfolio-research oss-svg-box" }, svgDualLineChart(history, { keyA: "cumulative_return_pct", keyB: "benchmark_cumulative_return_pct", dateKey: "as_of", unit: "%" })),
      ),
    );
  }

  if (doc.ledger_status === "redacted_analytics") {
    page.appendChild(
      el(
        "div",
        { class: "trade-banner" },
        pick("当前为 analytics 隐私级别，已隐藏成交明细与决策记录；使用 --privacy-mode personal 可查看完整台账。", "Transactions and private decisions require --privacy-mode personal."),
      ),
    );
  } else {
    page.appendChild(
      el(
        "section",
        { class: "trade-review", "data-guide-target": "tr-ledger" },
        el("div", { class: "trade-review-head" }, el("h2", {}, pick("历史成交台账（FIFO 严格时序）", "Executed Trade Ledger (Strict PIT FIFO)")), el("span", {}, `${txs.length} ${pick("笔", "rows")}`)),
        txs.length
          ? el(
              "div",
              { class: "trade-review-scroll" },
              el(
                "table",
                { class: "review-table" },
                el(
                  "thead",
                  {},
                  el(
                    "tr",
                    {},
                    el("th", {}, pick("交易日", "Date")),
                    el("th", {}, pick("标的", "Symbol")),
                    el("th", {}, pick("方向", "Side")),
                    el("th", { class: "trade-number" }, pick("数量", "Qty")),
                    el("th", { class: "trade-number" }, pick("成交价", "Price")),
                    el("th", { class: "trade-number" }, pick("费用", "Fees")),
                    el("th", {}, pick("备注", "Note")),
                  ),
                ),
                el(
                  "tbody",
                  {},
                  ...txs.map((tx) =>
                    el(
                      "tr",
                      {},
                      el("td", { "data-label": pick("交易日", "Date") }, tx.trade_date),
                      el(
                        "th",
                        { scope: "row", "data-label": pick("标的", "Symbol") },
                        el(
                          "button",
                          {
                            type: "button",
                            class: "trade-ticker-btn",
                            onclick: () => {
                              state.selectedSymbol = tx.symbol;
                              if (state.onNavigate) state.onNavigate(`company/${encodeURIComponent(tx.symbol)}`);
                            },
                          },
                          tx.symbol,
                        ),
                      ),
                      el("td", { "data-label": pick("方向", "Side") }, el("span", { class: `trade-side ${tx.action === "buy" ? "buy" : "sell"}` }, tx.action === "buy" ? pick("买入", "BUY") : pick("卖出", "SELL"))),
                      el("td", { class: "trade-number", "data-label": pick("数量", "Qty") }, fmtNum(tx.quantity, 4)),
                      el("td", { class: "trade-number", "data-label": pick("成交价", "Price") }, fmtMoney(tx.price, tx.currency)),
                      el("td", { class: "trade-number", "data-label": pick("费用", "Fees") }, fmtMoney(tx.fees, tx.currency)),
                      el("td", { "data-label": pick("备注", "Note") }, tx.note || "—"),
                    ),
                  ),
                ),
              ),
            )
          : el("p", { class: "trade-empty" }, pick("暂无成交记录。", "No executed transactions.")),
      ),
    );

    if (decisions.length > 0) {
      page.appendChild(
        el(
          "section",
          { class: "trade-review" },
          el("div", { class: "trade-review-head" }, el("h2", {}, pick("交易前决策复盘记录", "Signal Decision Journal")), el("span", {}, `${decisions.length} ${pick("条", "entries")}`)),
          el(
            "div",
            { class: "trade-review-scroll" },
            el(
              "table",
              { class: "review-table" },
              el("thead", {}, el("tr", {}, el("th", {}, pick("日期", "Session")), el("th", {}, pick("标的", "Symbol")), el("th", {}, pick("方向", "Side")), el("th", {}, pick("引擎", "Engine")), el("th", {}, pick("决策", "Decision")), el("th", {}, pick("说明", "Note")))),
              el(
                "tbody",
                {},
                ...decisions.map((d) =>
                  el(
                    "tr",
                    {},
                    el("td", { "data-label": pick("日期", "Session") }, d.as_of),
                    el("th", { scope: "row", "data-label": pick("标的", "Symbol") }, d.symbol),
                    el("td", { "data-label": pick("方向", "Side") }, d.side),
                    el("td", { "data-label": pick("引擎", "Engine") }, d.engine_id || "—"),
                    el("td", { "data-label": pick("决策", "Decision") }, el("span", { class: "oss-pill" }, d.decision)),
                    el("td", { "data-label": pick("说明", "Note") }, d.note || "—"),
                  ),
                ),
              ),
            ),
          ),
        ),
      );
    }
  }

  // Local CSV ledger reference (replaces mutating web import with transparent local-first CSV guide)
  page.appendChild(
    el(
      "section",
      { class: "card card-pad", "data-guide-target": "tr-csv" },
      el(
        "div",
        { class: "co-card-title" },
        el("h2", {}, pick("接入本地券商 CSV 账本（只读安全架构）", "Connect Local Broker CSV Ledger")),
        el(
          "button",
          {
            type: "button",
            class: "btn btn-small",
            onclick: () => state.onNavigate && state.onNavigate("onboarding/portfolio"),
          },
          pick("打开完整导入向导 →", "Open Import Guide →"),
        ),
      ),
      el("p", { class: "caption" }, pick("将任意券商导出的成交 CSV 放入 gitignore 保护目录 ./local/data/trades.csv，并用 --provider local --data-dir ./local/data 启动即可自动重建 FIFO 持仓与现金流净值。", "Place your CSV at ./local/data/trades.csv and start with --provider local --data-dir ./local/data.")),
      el("pre", { class: "oss-code" }, "trade_date,symbol,action,quantity,price,fees,currency,note\n2026-01-05,AAPL,buy,10,192.50,0,USD,Initial entry"),
    ),
  );

  const guidedTr = wrapWithGuide(page, {
    storageKey: "trades",
    cardId: "guide-trades",
    labelZh: "交易台账引导",
    labelEn: "Trade Ledger Guide",
    steps: [
      {
        nameZh: "净值总览",
        nameEn: "NAV",
        target: "tr-kpi",
        titleZh: "先核对区间累计收益、成交笔数与决策记录",
        titleEn: "Check cumulative NAV return and execution totals",
        lookZh: "顶部汇总全量成交后的组合收益、基准 SPY 收益、买卖总笔数与交易前决策记录条数。",
        lookEn: "Top tiles summarize portfolio return vs SPY, total buy/sell executions, and pre-trade decision journal counts.",
        readZh: `累计收益 ${sum.cumulative_return_pct != null ? fmtSigned(sum.cumulative_return_pct, 2, "%") : "—"}，成交 ${sum.transaction_count ?? tr("redacted")} 笔。`,
        readEn: `Cumulative return ${sum.cumulative_return_pct != null ? fmtSigned(sum.cumulative_return_pct, 2, "%") : "—"}; ${sum.transaction_count ?? tr("redacted")} executed trades.`,
        whyZh: "严格按时间顺序用 FIFO 重算每一笔持仓成本，避免手工记账漏算部分减仓后的真实成本基数。",
        whyEn: "Strict chronological FIFO accounting prevents cost-basis drift after partial trims and re-entries.",
      },
      {
        nameZh: "成交复盘",
        nameEn: "Ledger",
        target: doc.ledger_status === "redacted_analytics" ? "tr-csv" : "tr-ledger",
        titleZh: "对照成交明细与交易前决策记录做复盘",
        titleEn: "Audit FIFO fills alongside pre-trade decisions",
        lookZh: "在 personal 模式下可按倒序浏览全部成交与交易前决策日志，点代码可跳回公司研究回看当时的 K 线与信号。",
        lookEn: "In personal mode, review full FIFO executions and decision logs in reverse chronological order; click tickers to jump to Company Research.",
        readZh: doc.ledger_status === "redacted_analytics"
          ? "当前为 analytics 脱敏档位，单笔成交已隐藏。"
          : `共加载 ${txs.length} 笔成交与 ${decisions.length} 条决策复盘记录。`,
        readEn: doc.ledger_status === "redacted_analytics"
          ? "Individual fills are hidden under analytics privacy mode."
          : `${txs.length} executed trades and ${decisions.length} decision entries loaded.`,
        whyZh: "记录买入/减仓前的初始逻辑，事后复盘才分得清是判断正确还是运气。",
        whyEn: "Logging pre-trade reasoning separates repeatable thesis edge from luck during post-mortems.",
      },
      {
        nameZh: "CSV 接入",
        nameEn: "CSV Setup",
        target: "tr-csv",
        titleZh: "本地只读架构：把券商 CSV 放进 ./local/data/",
        titleEn: "Local-first CSV import with zero web mutations",
        lookZh: "终端本身严格只读（禁止网页写入修改账本）；更新仓位只需把券商导出的 CSV 写入 ./local/data/trades.csv，或让 AI 用 slopberg-onboard Skill 帮你转换。",
        lookEn: "The web terminal is strictly read-only; update positions by placing ./local/data/trades.csv or letting an AI convert your broker CSV with the slopberg-onboard skill.",
        readZh: "点卡片右上角「打开完整导入向导」可复制模板与 AI 提示词。",
        readEn: "Click 'Open Import Guide' to copy the CSV template and AI onboarding prompts.",
        whyZh: "把写权限完全留在你本地文件系统，避免浏览器或 MCP 误写财务账本。",
        whyEn: "Keeping writes strictly on your local filesystem prevents accidental browser or MCP ledger corruption.",
      },
    ],
  });

  nodes.push(guidedTr);
  root.replaceChildren(...nodes);
}
