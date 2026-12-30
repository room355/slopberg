"""Pluggable data providers (Demo, Local CSV/JSON Composite, Yahoo, FRED, SEC EDGAR)."""

from .base import DataProvider, DataStatusReport, DatasetHealth, DatasetStatus
from .csv_ledger import build_portfolio_history, build_portfolio_snapshot, load_transactions_csv, reconstruct_fifo_lots
from .demo import DemoProvider, create_provider
from .fetchers import (
    FredMacroClient,
    SecEdgarClient,
    YahooPriceClient,
    parse_fred_csv,
    parse_sec_company_facts,
    parse_yahoo_chart_json,
)
from .local import LocalCompositeProvider, save_bars_json, save_fundamentals_json, save_macro_json

__all__ = [
    "DataProvider",
    "DataStatusReport",
    "DatasetHealth",
    "DatasetStatus",
    "DemoProvider",
    "FredMacroClient",
    "LocalCompositeProvider",
    "SecEdgarClient",
    "YahooPriceClient",
    "build_portfolio_history",
    "build_portfolio_snapshot",
    "create_provider",
    "load_transactions_csv",
    "parse_fred_csv",
    "parse_sec_company_facts",
    "parse_yahoo_chart_json",
    "reconstruct_fifo_lots",
    "save_bars_json",
    "save_fundamentals_json",
    "save_macro_json",
]
