import {
  MCP_CLI_EXAMPLES,
  MCP_PROMPTS,
  closeSheet,
  copyText,
  el,
  fetchJson,
  loadKlinePreferences,
  onboardingBanner,
  openSheet,
  pick,
  state,
  tr,
} from "./js/core.js";
import { renderCompanyView, renderWatchlistView } from "./js/views_research.js";
import { renderPortfolioView, renderTradesView } from "./js/views_trading.js";
import { renderOnboardingView } from "./js/views_onboarding.js";
import { destroyActiveTour } from "./js/guide.js";
import {
  renderHealthView,
  renderLiquidityView,
  renderLiveView,
  renderMacroView,
  renderMarketRiskView,
} from "./js/views_market.js";

const ROUTE_NAV_MAP = {
  company: "nav-company",
  watch: "nav-watch",
  portfolio: "nav-portfolio",
  trades: "nav-trades",
  "market-risk": "nav-market-risk",
  liquidity: "nav-liquidity",
  macro: "nav-macro",
  live: "nav-live",
  onboarding: "nav-onboarding",
  health: "nav-health",
};

function safeDecode(segment) {
  try {
    return decodeURIComponent(segment);
  } catch {
    return segment;
  }
}

function currentRouteParts() {
  const raw = (window.location.hash || "").replace(/^#/, "").trim();
  if (!raw) return ["portfolio"];
  return raw.split("/").map(safeDecode);
}

function navigate(path) {
  closeMobileNav();
  const clean = path.replace(/^#/, "");
  if (window.location.hash.replace(/^#/, "") === clean) {
    renderRoute();
  } else {
    window.location.hash = `#${clean}`;
  }
}

function openMobileNav() {
  const sidebar = document.getElementById("sidebar");
  const scrim = document.getElementById("scrim");
  const btn = document.getElementById("show-nav");
  sidebar.classList.add("open");
  scrim.hidden = false;
  btn.setAttribute("aria-expanded", "true");
}

function closeMobileNav() {
  const sidebar = document.getElementById("sidebar");
  const scrim = document.getElementById("scrim");
  const btn = document.getElementById("show-nav");
  sidebar.classList.remove("open");
  scrim.hidden = true;
  btn.setAttribute("aria-expanded", "false");
}

function syncChromeLabels() {
  document.documentElement.lang = state.locale;
  document.getElementById("brand-name").textContent = tr("brand");
  document.getElementById("mobile-brand").textContent = tr("brand");
  document.getElementById("nav-research-heading").textContent = tr("group_research");
  document.getElementById("nav-trading-heading").textContent = tr("group_trading");
  document.getElementById("nav-market-heading").textContent = tr("group_market");
  document.getElementById("lbl-nav-company").textContent = tr("nav_company");
  document.getElementById("lbl-nav-watch").textContent = tr("nav_watch");
  document.getElementById("lbl-nav-portfolio").textContent = tr("nav_portfolio");
  document.getElementById("lbl-nav-trades").textContent = tr("nav_trades");
  document.getElementById("lbl-nav-market-risk").textContent = tr("nav_market_risk");
  document.getElementById("lbl-nav-liquidity").textContent = tr("nav_liquidity");
  document.getElementById("lbl-nav-macro").textContent = tr("nav_macro");
  document.getElementById("lbl-nav-live").textContent = tr("nav_live");
  document.getElementById("lbl-nav-onboarding").textContent = tr("nav_onboarding");
  document.getElementById("lbl-nav-health").textContent = tr("nav_health");
  document.getElementById("lbl-mcp").textContent = tr("lbl_mcp");
  document.getElementById("btn-mcp-guide").textContent = tr("btn_mcp_guide");

  document.getElementById("loc-zh").classList.toggle("active", state.locale === "zh-CN");
  document.getElementById("loc-en").classList.toggle("active", state.locale === "en");
}

function highlightNav(pageKey) {
  for (const [key, id] of Object.entries(ROUTE_NAV_MAP)) {
    const btn = document.getElementById(id);
    if (!btn) continue;
    const active = key === pageKey;
    btn.classList.toggle("active", active);
    if (active) btn.setAttribute("aria-current", "page");
    else btn.removeAttribute("aria-current");
  }
}

function copyControl(text, label) {
  // Keep feedback inside the modal so it remains visible while the page is inert.
  const status = el("span", { class: "caption", role: "status" });
  const onclick = () => copyText(text, message => { status.textContent = message; });
  return el(
    "div",
    { class: "mcp-copy" },
    el("button", { type: "button", class: "btn btn-small", onclick }, label),
    status,
  );
}

function mcpPrompts(name, heading) {
  const prompts = MCP_PROMPTS[name];
  if (!prompts?.length) return null;
  return el(
    "section",
    { class: "mcp-block" },
    el("h3", {}, heading),
    ...prompts.map(({ zh, en }) => {
      const text = pick(zh, en);
      return el("div", { class: "mcp-prompt" }, el("code", {}, text), copyControl(text, pick("复制", "Copy")));
    }),
  );
}

function openMcpToolSheet(spec) {
  const sampleArgs = MCP_CLI_EXAMPLES[spec.name] || {};
  const cliCmd = `slopberg mcp --call ${spec.name} --args '${JSON.stringify(sampleArgs)}'`;
  openSheet(
    spec.name,
    el(
      "div",
      { class: "mcp-sheet" },
      el("div", { class: "mcp-meta" }, el("span", { class: "oss-pill mcp-ro" }, "READ-ONLY"), el("span", { class: "oss-pill" }, `privacy: ${state.meta?.privacy_mode || "research"}`)),
      el("p", { class: "mcp-summary" }, spec.description || ""),
      mcpPrompts(spec.name, pick("提问示例", "Example prompts")),
      el("div", {}, el("h3", {}, pick("CLI 单次调用示例", "CLI Invocation Example")), el("pre", { class: "oss-code" }, cliCmd), copyControl(cliCmd, tr("copy_cmd"))),
      el("div", {}, el("h3", {}, "Input Schema"), el("pre", { class: "oss-code" }, JSON.stringify(spec.inputSchema || {}, null, 2))),
      el("div", {}, el("h3", {}, "Output Schema"), el("pre", { class: "oss-code" }, JSON.stringify(spec.outputSchema || {}, null, 2))),
    ),
  );
}

function openMcpGuideSheet() {
  const snippet = JSON.stringify(
    {
      mcpServers: {
        slopberg: {
          command: "slopberg",
          args: ["mcp", "--privacy-mode", state.meta?.privacy_mode || "research"],
        },
      },
    },
    null,
    2,
  );
  openSheet(
    tr("mcp_guide_title"),
    el(
      "div",
      { class: "mcp-sheet" },
      el("p", {}, pick("Slopberg 内置零依赖 MCP 2025-06-18 只读服务端，可直接接入 Claude Desktop、Cursor、Antigravity 等客户端：", "Add Slopberg's zero-dependency MCP 2025-06-18 stdio server to any compatible client:")),
      el("pre", { class: "oss-code" }, snippet),
      el("p", { class: "caption" }, pick("也可在终端运行 slopberg mcp --list-tools 查看完整 8 工具 Schema。", "Or run `slopberg mcp --list-tools` to inspect all 8 tool schemas.")),
      el("h2", {}, pick("提问示例", "Example prompts")),
      ...state.tools.map(spec => mcpPrompts(spec.name, spec.name)),
    ),
  );
}

async function renderRoute() {
  const parts = currentRouteParts();
  if (parts[0] === "main") {
    document.getElementById("main")?.focus();
    return;
  }
  const gen = ++state.renderGeneration;
  const page = ROUTE_NAV_MAP[parts[0]] ? parts[0] : "portfolio";
  if (state.lastPage && state.lastPage !== page) {
    destroyActiveTour({ resetOpen: true });
  }
  state.lastPage = page;
  highlightNav(page);
  const bannerSlot = document.getElementById("onb-banner-slot");
  const viewRoot = document.getElementById("view-root") || document.getElementById("main");
  if (bannerSlot) {
    const banner = page !== "onboarding" ? onboardingBanner() : null;
    bannerSlot.replaceChildren(...(banner ? [banner] : []));
  }
  viewRoot.replaceChildren(el("div", { class: "loading" }, tr("loading")));

  try {
    if (page === "company") {
      const nextSym = parts[1] ? parts[1].toUpperCase() : null;
      if (nextSym && state.selectedSymbol && nextSym !== state.selectedSymbol) {
        state.companyCallQuery = "";
      }
      await renderCompanyView(viewRoot, gen, nextSym, state.companyCallQuery || "");
    } else if (page === "watch") {
      await renderWatchlistView(viewRoot, gen);
    } else if (page === "portfolio") {
      await renderPortfolioView(viewRoot, gen, parts[1] === "risk" ? "risk" : "overview");
    } else if (page === "trades") {
      await renderTradesView(viewRoot, gen, parts[1] || "pnl");
    } else if (page === "market-risk") {
      await renderMarketRiskView(viewRoot, gen);
    } else if (page === "liquidity") {
      await renderLiquidityView(viewRoot, gen);
    } else if (page === "macro") {
      await renderMacroView(viewRoot, gen);
    } else if (page === "live") {
      await renderLiveView(viewRoot, gen);
    } else if (page === "onboarding") {
      await renderOnboardingView(viewRoot, gen, parts[1] || null);
    } else {
      await renderHealthView(viewRoot, gen);
    }
  } catch (err) {
    if (gen !== state.renderGeneration) return;
    viewRoot.replaceChildren(el("section", { class: "card card-pad" }, el("p", { class: "macro-warn" }, `${pick("读取失败", "Load error")}: ${err.message}`)));
  }
}

async function loadAllInstruments() {
  const collected = [];
  let cursor = null;
  for (let i = 0; i < 20; i += 1) {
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
  state.onNavigate = navigate;
  state.onRefresh = renderRoute;
  loadKlinePreferences();

  const [metaResp, toolsResp, instruments] = await Promise.all([
    fetchJson("/api/meta"),
    fetchJson("/api/mcp/tools"),
    loadAllInstruments(),
  ]);
  state.meta = metaResp.data || {};
  state.tools = toolsResp.data?.tools || [];
  state.instruments = instruments;
  state.selectedEngine = state.meta.primary_engine || null;

  // Default to zh-CN as requested; honor explicit user toggle persisted in localStorage.
  let savedLoc = null;
  try {
    savedLoc = window.localStorage ? window.localStorage.getItem("slopberg.locale") : null;
    const dismissKey = `slopberg.onb_dismissed.${state.meta.provider_id || "demo"}`;
    state.onboardingBannerDismissed = Boolean(window.localStorage?.getItem(dismissKey));
  } catch {
    state.onboardingBannerDismissed = false;
  }
  state.locale = savedLoc === "en" || savedLoc === "zh-CN" ? savedLoc : (state.meta.ui_default_locale || "zh-CN");

  document.getElementById("meta-version").textContent = `v${state.meta.version || "0.1.0"}`;
  document.getElementById("meta-privacy").textContent = String(state.meta.privacy_mode || "research").toUpperCase();
  const watchCount = state.meta.watch_universe_count ?? instruments.length;
  document.getElementById("watch-count").textContent = String(watchCount || "");
  document.getElementById("mcp-count").textContent = String(state.tools.length || "");
  const onbSum = state.meta.onboarding_summary;
  const onbBadge = document.getElementById("onboarding-badge");
  if (onbBadge && onbSum) {
    onbBadge.textContent = onbSum.is_demo ? "DEMO" : `${onbSum.ready_count}/${onbSum.total_steps}`;
  }

  for (const btn of document.querySelectorAll(".rail-seg button")) {
    btn.addEventListener("click", () => {
      state.locale = btn.dataset.locale;
      if (window.localStorage) window.localStorage.setItem("slopberg.locale", state.locale);
      syncChromeLabels();
      renderRoute();
    });
  }

  for (const btn of document.querySelectorAll("[data-route]")) {
    btn.addEventListener("click", () => navigate(btn.dataset.route));
  }

  const mcpLinks = document.getElementById("mcp-links");
  mcpLinks.replaceChildren(
    ...state.tools.map((spec) =>
      el(
        "button",
        {
          type: "button",
          class: "rail-item",
          title: spec.description || "",
          onclick: () => {
            closeMobileNav();
            openMcpToolSheet(spec);
          },
        },
        spec.name,
      ),
    ),
  );

  document.getElementById("btn-mcp-guide").addEventListener("click", () => {
    closeMobileNav();
    openMcpGuideSheet();
  });
  document.getElementById("dismiss").addEventListener("click", closeSheet);
  document.getElementById("show-nav").addEventListener("click", openMobileNav);
  document.getElementById("scrim").addEventListener("click", closeMobileNav);
  document.getElementById("skip-link")?.addEventListener("click", (e) => {
    e.preventDefault();
    document.getElementById("main")?.focus();
  });
  window.addEventListener("hashchange", renderRoute);

  // Default landing route: #portfolio when holdings are visible, else #watch in research mode
  if (!window.location.hash || window.location.hash === "#") {
    const startRoute = state.meta.privacy_mode === "research" ? "watch" : "portfolio";
    window.history.replaceState(null, "", `#${startRoute}`);
  }

  syncChromeLabels();
  await renderRoute();
}

bootstrap();
