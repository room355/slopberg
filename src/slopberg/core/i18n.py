"""Minimal English-first i18n helper supporting optional Simplified Chinese UI labels."""

from __future__ import annotations

SUPPORTED_LOCALES = ("en", "zh-CN")

_CATALOG: dict[str, dict[str, str]] = {
    "en": {
        "signal_board_title": "Slopberg Signal Board",
        "portfolio_breakdown": "Portfolio Asset-Class Breakdown",
        "primary_engine": "Primary Engine",
        "shadow_engines": "Shadow Comparison Engines",
        "privacy_mode": "Privacy Mode",
        "no_positions_in_mode": "Portfolio holdings redacted under privacy mode",
        "side_buy": "BUY / WATCH",
        "side_trim": "TRIM / RISK",
    },
    "zh-CN": {
        "signal_board_title": "Slopberg 信号看板",
        "portfolio_breakdown": "组合资产类别分布",
        "primary_engine": "主信号引擎",
        "shadow_engines": "影子对比引擎",
        "privacy_mode": "隐私级别",
        "no_positions_in_mode": "当前隐私级别已隐藏持仓明细",
        "side_buy": "买点 / 观察",
        "side_trim": "减仓 / 风控",
    },
}


def normalize_locale(locale: str | None) -> str:
    if not locale:
        return "en"
    raw = locale.strip()
    if raw.lower() in ("zh", "zh-cn", "zh_cn", "zh-hans"):
        return "zh-CN"
    return "en"


def t(key: str, *, locale: str = "en") -> str:
    lang = normalize_locale(locale)
    return _CATALOG.get(lang, _CATALOG["en"]).get(key, _CATALOG["en"].get(key, key))
