import {
  copyText,
  el,
  fetchJson,
  pageBar,
  pick,
  state,
  svgEl,
  tr,
} from "./core.js";

function svgProgressBar(ready, total) {
  const pct = total > 0 ? Math.max(0, Math.min(100, Math.round((ready / total) * 100))) : 0;
  const svg = svgEl("svg", { viewBox: "0 0 420 14", role: "img", "aria-label": `${pct}%` });
  svg.appendChild(svgEl("rect", { x: 0, y: 2, width: 420, height: 10, rx: 3, fill: "#14161b", stroke: "#4d3d18" }));
  if (pct > 0) {
    svg.appendChild(
      svgEl("rect", {
        x: 1,
        y: 3,
        width: Math.max(6, Math.round((pct / 100) * 418)),
        height: 8,
        rx: 2,
        fill: pct === 100 ? "#00d97e" : "#ffb000",
      }),
    );
  }
  return svg;
}

function statusPill(st) {
  const map = {
    ready: { cls: "oss-pill-ok", zh: "已就绪", en: "READY" },
    demo: { cls: "oss-pill-warn", zh: "演示数据", en: "DEMO" },
    missing: { cls: "oss-pill-bad", zh: "待配置", en: "MISSING" },
    redacted: { cls: "oss-pill-muted", zh: "隐私隐藏", en: "REDACTED" },
  };
  const info = map[st] || map.missing;
  return el("span", { class: `oss-pill ${info.cls}` }, pick(info.zh, info.en));
}

function keyReqPill(req) {
  const map = {
    free_no_key: { cls: "oss-pill-ok", zh: "免费 · 免 API Key", en: "Free · No Key" },
    free_contact: { cls: "oss-pill-warn", zh: "免费 · 仅需声明邮箱", en: "Free · Contact Email" },
    optional_key: { cls: "oss-pill-muted", zh: "可选配置", en: "Optional" },
    local_config: { cls: "oss-pill-muted", zh: "本地配置项", en: "Local Config" },
  };
  const info = map[req] || map.optional_key;
  return el("span", { class: `oss-pill ${info.cls}` }, pick(info.zh, info.en));
}

function codeBlockWithCopy(label, code) {
  return el(
    "div",
    { class: "onb-code-block" },
    el(
      "div",
      { class: "onb-code-head" },
      el("span", {}, label),
      el(
        "button",
        {
          type: "button",
          class: "btn btn-small",
          onclick: () => copyText(code),
        },
        pick("复制", "Copy"),
      ),
    ),
    el("pre", { class: "oss-code" }, code),
  );
}

export async function renderOnboardingView(root, gen, focusStepId = null) {
  document.title = `${tr("nav_onboarding")} · ${tr("brand")}`;
  const { ok, data: doc } = await fetchJson("/api/terminal/onboarding");
  if (gen !== state.renderGeneration) return;

  if (!ok || !doc) {
    root.replaceChildren(
      pageBar(tr("nav_onboarding")),
      el("section", { class: "card card-pad" }, el("p", { class: "macro-warn" }, tr("unavailable"))),
    );
    return;
  }

  const sum = doc.summary || {};
  const allSteps = doc.steps || [];
  const envVars = doc.env_vars || [];

  // Keep sidebar badge & meta onboarding summary fresh after refresh
  if (state.meta) state.meta.onboarding_summary = sum;
  const onbBadge = document.getElementById("onboarding-badge");
  if (onbBadge) {
    onbBadge.textContent = sum.is_demo ? "DEMO" : `${sum.ready_count ?? 0}/${sum.total_steps ?? 0}`;
  }

  // If navigated via deep-link (#onboarding/<step>), reset any incompatible filter so the target card is visible
  if (focusStepId) {
    const matched = allSteps.find((s) => s.id === focusStepId);
    if (matched) {
      const visibleUnderFilter =
        state.onboardingFilter === "all"
        || (state.onboardingFilter === "todo" && (matched.status === "missing" || matched.status === "demo"))
        || matched.category === state.onboardingFilter;
      if (!visibleUnderFilter) {
        state.onboardingFilter = "all";
      }
    }
  }

  const drawOnboarding = () => {
    const page = el("div", { class: "onb-page" });
    page.appendChild(
      el(
        "header",
        { class: "heading" },
        el(
          "div",
          { class: "headcopy" },
          el("h1", { class: "page-title" }, tr("nav_onboarding")),
          el(
            "p",
            { class: "name-line" },
            sum.is_demo
              ? pick(
                  "当前运行在内置 Demo 演示数据上 · 按下面 7 步即可零痛切换为你自己的美股行情、券商仓位、SEC 财报与宏观数据。",
                  "Running on built-in Demo data · Follow the 7 steps below to connect your real market prices, broker trades, SEC filings, and macro series.",
                )
              : pick(
                  `本地真实数据模式（provider: ${doc.provider_id} · privacy: ${doc.privacy_mode}）· 下面实时列出每一类数据的接入状态与抓数命令。`,
                  `Local data mode (provider: ${doc.provider_id} · privacy: ${doc.privacy_mode}) · Live readiness and copyable sync commands below.`,
                ),
          ),
        ),
      ),
    );

    // Readiness hero strip
    const pct = sum.total_steps > 0 ? Math.round(((sum.ready_count || 0) / sum.total_steps) * 100) : 0;
    page.appendChild(
      el(
        "section",
        { class: "card card-pad onb-hero" },
        el(
          "div",
          { class: "onb-hero-top" },
          el(
            "div",
            {},
            el("h2", {}, pick("当前数据源接入体检", "Live Data Readiness Check")),
            el(
              "p",
              { class: "caption" },
              sum.is_demo
                ? pick("演示模式下全部页面可直接体验；把 --provider local --data-dir ./local/data 配好后即切为真实数据。", "Explore all 8 panels on demo data, then switch to --provider local --data-dir ./local/data.")
                : pick(`已就绪 ${sum.ready_count || 0} / ${sum.total_steps || 0} 项（${pct}%）`, `${sum.ready_count || 0} / ${sum.total_steps || 0} items ready (${pct}%)`),
            ),
          ),
          el(
            "div",
            { class: "onb-hero-badges" },
            el("span", { class: `oss-pill ${sum.is_demo ? "oss-pill-warn" : "oss-pill-ok"}` }, sum.is_demo ? "DEMO" : "LOCAL"),
            el("span", { class: "oss-pill" }, `privacy: ${doc.privacy_mode}`),
          ),
        ),
        el("div", { class: "oss-svg-box onb-progress" }, svgProgressBar(sum.ready_count || 0, sum.total_steps || 1)),
        el(
          "div",
          { class: "oss-kpis-4" },
          el("div", { class: "oss-kpi" }, el("span", {}, pick("已就绪", "Ready")), el("strong", {}, sum.ready_count ?? 0)),
          el("div", { class: "oss-kpi" }, el("span", {}, pick("演示数据", "Demo")), el("strong", {}, sum.demo_count ?? 0)),
          el("div", { class: "oss-kpi" }, el("span", {}, pick("待配置", "Missing")), el("strong", {}, sum.missing_count ?? 0)),
          el("div", { class: "oss-kpi" }, el("span", {}, pick("隐私隐藏", "Redacted")), el("strong", {}, sum.redacted_count ?? 0)),
        ),
        el(
          "div",
          { class: "onb-jump-row" },
          ...allSteps.map((s) =>
            el(
              "button",
              {
                type: "button",
                class: `btn btn-small ${focusStepId === s.id ? "primary" : ""}`,
                onclick: () => {
                  state.onboardingFilter = "all";
                  if (state.onNavigate) state.onNavigate(`onboarding/${encodeURIComponent(s.id)}`);
                },
              },
              pick(s.title_zh.split("（")[0], s.title_en.split(" (")[0]),
            ),
          ),
        ),
      ),
    );

    // AI Onboarding Skill highlight card
    const aiSkill = doc.ai_skill;
    if (aiSkill) {
      const prompts = pick(aiSkill.prompts_zh, aiSkill.prompts_en) || [];
      page.appendChild(
        el(
          "section",
          { class: "card card-pad onb-card onb-skill-card", id: "onb-step-ai-skill" },
          el(
            "div",
            { class: "onb-card-head" },
            el("h2", {}, pick(aiSkill.title_zh, aiSkill.title_en)),
            el("div", { class: "onb-pills" }, el("span", { class: "oss-pill oss-pill-ok" }, "AGENT SKILL"), el("code", { class: "onb-path" }, aiSkill.path)),
          ),
          el("p", { class: "onb-summary" }, pick(aiSkill.summary_zh, aiSkill.summary_en)),
          ...(aiSkill.install_commands || []).map((cmd) => codeBlockWithCopy(pick(cmd.label_zh, cmd.label_en), cmd.code)),
          prompts.length
            ? el(
                "div",
                { class: "onb-code-block" },
                el("div", { class: "onb-code-head" }, el("span", {}, pick("安装后直接这样对 AI 说（点右侧一键复制）", "Sample prompts once installed (click Copy)"))),
                ...prompts.map((pText) =>
                  el(
                    "div",
                    { class: "mcp-prompt" },
                    el("p", {}, pText),
                    el("button", { type: "button", class: "btn btn-small", onclick: () => copyText(pText) }, pick("复制", "Copy")),
                  ),
                ),
              )
            : null,
        ),
      );
    }

    // Filter toolbar
    const filterDefs = [
      ["all", pick("全部步骤", "All Steps")],
      ["todo", pick("待接入 / 演示", "Needs Setup / Demo")],
      ["data", pick("行情 / 财报 / 宏观", "Market, Filings & Macro")],
      ["portfolio", pick("持仓与台账", "Portfolio & CSV")],
      ["ecosystem", pick("信号插件 & AI MCP", "Plugins & MCP")],
    ];
    page.appendChild(
      el(
        "div",
        { class: "oss-toolbar" },
        el(
          "div",
          { class: "macro-filters" },
          ...filterDefs.map(([key, label]) =>
            el(
              "button",
              {
                type: "button",
                "aria-pressed": state.onboardingFilter === key ? "true" : "false",
                onclick: () => {
                  state.onboardingFilter = key;
                  drawOnboarding();
                },
              },
              label,
            ),
          ),
        ),
        el("span", { class: "caption" }, pick("严格只读：所有配置仅保存在你本机目录或环境变量中，绝不上传。", "Read-only guide: all credentials & CSV ledgers stay strictly local.")),
      ),
    );

    // Filtered step cards
    const visibleSteps = allSteps.filter((s) => {
      if (state.onboardingFilter === "all") return true;
      if (state.onboardingFilter === "todo") return s.status === "missing" || s.status === "demo";
      return s.category === state.onboardingFilter;
    });

    const stepList = el("div", { class: "onb-steps" });
    if (visibleSteps.length === 0) {
      stepList.appendChild(
        el("section", { class: "card card-pad" }, el("p", { class: "caption" }, pick("当前筛选下所有项目均已就绪！", "All items in this filter are ready!"))),
      );
    } else {
      for (const s of visibleSteps) {
        const isFocused = focusStepId && focusStepId === s.id;
        const card = el(
          "section",
          {
            class: `card card-pad onb-card ${isFocused ? "is-focused" : ""}`,
            id: `onb-step-${s.id}`,
          },
          el(
            "div",
            { class: "onb-card-head" },
            el("h2", {}, pick(s.title_zh, s.title_en)),
            el("div", { class: "onb-pills" }, statusPill(s.status), keyReqPill(s.key_requirement)),
          ),
          el("p", { class: "onb-summary" }, pick(s.summary_zh, s.summary_en)),
          el("p", { class: "caption onb-status-line" }, `${pick("当前状态", "Current status")}: ${pick(s.status_detail_zh, s.status_detail_en)}`),
          el(
            "div",
            { class: "onb-meta-row" },
            el("span", { class: "caption" }, `${pick("落盘位置", "Target")}: `),
            el("code", { class: "onb-path" }, pick(s.target_path, s.target_path_en || s.target_path) || "—"),
            el("span", { class: "caption" }, ` · ${pick("驱动页面", "Powers")}: `),
            ...(s.modules || []).map((m) =>
              el(
                "button",
                {
                  type: "button",
                  class: "onb-mod-link",
                  onclick: () => state.onNavigate && state.onNavigate(m.route),
                },
                `${pick(m.label_zh, m.label_en)} ↗`,
              ),
            ),
          ),
          ...(s.commands || []).map((cmd) => codeBlockWithCopy(pick(cmd.label_zh, cmd.label_en), pick(cmd.code, cmd.code_en || cmd.code))),
          s.template ? codeBlockWithCopy(pick(s.template.label_zh, s.template.label_en), s.template.content) : null,
        );
        stepList.appendChild(card);
      }
    }
    page.appendChild(stepList);

    // Environment variables & API keys matrix (boolean presence only — zero secret values!)
    page.appendChild(
      el(
        "section",
        { class: "card card-pad" },
        el(
          "div",
          { class: "co-card-title" },
          el("h2", {}, pick("环境变量与 API 凭证状态表（仅检测是否已设，绝不回显明文）", "Environment Variables & Credentials Check (Values Never Exposed)")),
        ),
        el(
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
                el("th", {}, pick("变量名", "Variable")),
                el("th", {}, pick("性质", "Tier")),
                el("th", {}, pick("当前状态", "Status")),
                el("th", {}, pick("用途说明", "Purpose")),
                el("th", {}, pick("示例", "Example")),
              ),
            ),
            el(
              "tbody",
              {},
              ...envVars.map((v) =>
                el(
                  "tr",
                  {},
                  el("th", { scope: "row" }, el("code", {}, v.name)),
                  el("td", {}, keyReqPill(v.requirement)),
                  el(
                    "td",
                    {},
                    el(
                      "span",
                      { class: v.configured ? "oss-pill oss-pill-ok" : "oss-pill oss-pill-muted" },
                      v.configured ? pick("已配置 ✓", "Configured ✓") : pick("未配置", "Not set"),
                    ),
                  ),
                  el("td", {}, pick(v.purpose_zh, v.purpose_en)),
                  el(
                    "td",
                    {},
                    el(
                      "div",
                      { class: "onb-env-cell" },
                      el("code", { class: "onb-path" }, v.example),
                      el(
                        "button",
                        {
                          type: "button",
                          class: "btn btn-small",
                          onclick: () => copyText(v.example),
                        },
                        pick("复制", "Copy"),
                      ),
                    ),
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );

    // Local directory map & slopberg.toml starter
    page.appendChild(
      el(
        "section",
        { class: "card card-pad" },
        el("h2", {}, pick("本地数据目录全景与 slopberg.toml 起步配置", "Local Data Directory Map & slopberg.toml Starter")),
        codeBlockWithCopy(pick("./local/data/ 目录结构约定", "./local/data/ Directory Layout"), pick(doc.data_layout, doc.data_layout_en || doc.data_layout) || ""),
        codeBlockWithCopy(pick("slopberg.toml 起步配置文件（放在项目根目录即可自动加载）", "slopberg.toml Starter Configuration"), doc.toml_starter || ""),
      ),
    );

    root.replaceChildren(pageBar(tr("nav_onboarding")), page);

    if (focusStepId) {
      const target = document.getElementById(`onb-step-${focusStepId}`);
      if (target && typeof target.scrollIntoView === "function") {
        target.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    }
  };

  drawOnboarding();
}
