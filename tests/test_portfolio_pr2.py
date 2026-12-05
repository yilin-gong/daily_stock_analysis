# -*- coding: utf-8 -*-
"""PR2 tests for portfolio CSV import, risk thresholds and FX stale fallback."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pandas as pd
from fastapi.testclient import TestClient
from sqlalchemy import event

try:
    import litellm  # noqa: F401
except ModuleNotFoundError:
    sys.modules["litellm"] = MagicMock()

import src.auth as auth
from api.app import create_app
from src.config import Config
from src.services.decision_signal_service import DecisionSignalService
from src.services.portfolio_import_service import PortfolioImportService
from src.services.portfolio_risk_service import PortfolioRiskService
from src.services.portfolio_sectors import UsSector, get_us_portfolio_sectors
from src.services.portfolio_service import PortfolioBusyError, PortfolioService
from src.services.portfolio_signal_service import PortfolioSignalService
from src.storage import DatabaseManager


def _reset_auth_globals() -> None:
    auth._auth_enabled = None
    auth._session_secret = None
    auth._password_hash_salt = None
    auth._password_hash_stored = None
    auth._rate_limit = {}


class PortfolioPr2TestCase(unittest.TestCase):
    """End-to-end style tests for PR2 import, dedup, risk and fx behavior."""

    def setUp(self) -> None:
        _reset_auth_globals()
        self.temp_dir = tempfile.TemporaryDirectory()
        data_dir = Path(self.temp_dir.name)
        self.env_path = data_dir / ".env"
        self.db_path = data_dir / "portfolio_pr2_test.db"
        self.env_path.write_text(
            "\n".join(
                [
                    "STOCK_LIST=600519",
                    "GEMINI_API_KEY=test",
                    "ADMIN_AUTH_ENABLED=false",
                    "PORTFOLIO_RISK_CONCENTRATION_ALERT_PCT=70.0",
                    "PORTFOLIO_RISK_DRAWDOWN_ALERT_PCT=10.0",
                    "PORTFOLIO_RISK_STOP_LOSS_ALERT_PCT=25.0",
                    "PORTFOLIO_RISK_STOP_LOSS_NEAR_RATIO=0.8",
                    "PORTFOLIO_RISK_LOOKBACK_DAYS=365",
                    f"DATABASE_PATH={self.db_path}",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        os.environ["ENV_FILE"] = str(self.env_path)
        os.environ["DATABASE_PATH"] = str(self.db_path)
        Config.reset_instance()
        DatabaseManager.reset_instance()

        self.db = DatabaseManager.get_instance()
        self.service = PortfolioService()
        self.import_service = PortfolioImportService(portfolio_service=self.service)
        self.risk_service = PortfolioRiskService(portfolio_service=self.service)
        self._board_fetch_patcher = patch.object(PortfolioRiskService, "_fetch_belong_boards", return_value=[])
        self._board_fetch_patcher.start()
        self.client = TestClient(create_app(static_dir=data_dir / "empty-static"))

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        Config.reset_instance()
        os.environ.pop("ENV_FILE", None)
        os.environ.pop("DATABASE_PATH", None)
        self._board_fetch_patcher.stop()
        self.temp_dir.cleanup()

    def _save_close(self, symbol: str, on_date: date, close: float) -> None:
        df = pd.DataFrame(
            [
                {
                    "date": on_date,
                    "open": close,
                    "high": close,
                    "low": close,
                    "close": close,
                    "volume": 1.0,
                    "amount": close,
                    "pct_chg": 0.0,
                }
            ]
        )
        self.db.save_daily_data(df, code=symbol, data_source="portfolio-pr2-test")

    def _create_position(self, account_id: int, symbol: str, price: float = 100.0, *, market: str = "cn") -> None:
        self.service.record_trade(
            account_id=account_id,
            symbol=symbol,
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=10,
            price=price,
            market=market,
            currency="CNY" if market == "cn" else "USD",
        )
        self._save_close(symbol, date(2026, 1, 1), price)

    def _create_signal(self, symbol: str, action: str, **overrides) -> dict:
        payload = {
            "stock_code": symbol,
            "stock_name": symbol,
            "market": "cn",
            "source_type": "manual",
            "trace_id": f"signal-{symbol}-{action}-{len(overrides)}",
            "trigger_source": "api",
            "action": action,
            "reason": f"{symbol} {action} reason",
            "status": "active",
            "_created_at_override": "2026-01-01T01:00:00Z",
        }
        payload.update(overrides)
        return DecisionSignalService().create_signal(payload)["item"]

    @staticmethod
    def _csv_bytes(with_trade_uid: bool = True) -> bytes:
        if with_trade_uid:
            csv_text = (
                "成交日期,证券代码,买卖标志,成交数量,成交均价,成交编号,手续费,印花税\n"
                "2026-01-02,600519,买入,10,100,HT-001,1,0\n"
            )
        else:
            csv_text = (
                "成交日期,证券代码,买卖标志,成交数量,成交均价,手续费,印花税\n"
                "2026-01-02,600519,买入,10,100,1,0\n"
            )
        return csv_text.encode("utf-8")

    def test_import_dedup_trade_uid_and_hash(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]

        parsed_uid = self.import_service.parse_trade_csv(broker="huatai", content=self._csv_bytes(with_trade_uid=True))
        first_uid = self.import_service.commit_trade_records(
            account_id=aid,
            broker="huatai",
            records=parsed_uid["records"],
        )
        second_uid = self.import_service.commit_trade_records(
            account_id=aid,
            broker="huatai",
            records=parsed_uid["records"],
        )
        self.assertEqual(first_uid["inserted_count"], 1)
        self.assertEqual(second_uid["duplicate_count"], 1)

        parsed_hash = self.import_service.parse_trade_csv(
            broker="huatai",
            content=self._csv_bytes(with_trade_uid=False),
        )
        first_hash = self.import_service.commit_trade_records(
            account_id=aid,
            broker="huatai",
            records=parsed_hash["records"],
        )
        second_hash = self.import_service.commit_trade_records(
            account_id=aid,
            broker="huatai",
            records=parsed_hash["records"],
        )
        self.assertEqual(first_hash["inserted_count"], 0)
        self.assertEqual(first_hash["duplicate_count"], 1)
        self.assertEqual(second_hash["inserted_count"], 0)

    def test_import_side_parser_avoids_false_sell_match(self) -> None:
        csv_text = (
            "成交日期,证券代码,买卖标志,成交数量,成交均价,成交编号\n"
            "2026-01-02,600519,Asset Transfer,10,100,HT-002\n"
        )
        parsed = self.import_service.parse_trade_csv(
            broker="huatai",
            content=csv_text.encode("utf-8"),
        )
        self.assertEqual(parsed["record_count"], 0)

    def test_import_supported_broker_registry(self) -> None:
        items = self.import_service.list_supported_brokers()
        broker_map = {item["broker"]: item for item in items}
        self.assertIn("huatai", broker_map)
        self.assertIn("citic", broker_map)
        self.assertIn("cmb", broker_map)
        self.assertIn("zhongxin", broker_map["citic"]["aliases"])
        self.assertIn("zhaoshang", broker_map["cmb"]["aliases"])

    def test_import_preserves_leading_zero_symbol(self) -> None:
        csv_text = (
            "成交日期,证券代码,买卖标志,成交数量,成交均价,成交编号\n"
            "2026-01-02,000001,买入,10,100,HT-003\n"
        )
        parsed = self.import_service.parse_trade_csv(
            broker="huatai",
            content=csv_text.encode("utf-8"),
        )
        self.assertEqual(parsed["record_count"], 1)
        self.assertEqual(parsed["records"][0]["symbol"], "000001")

    def test_import_dry_run_counts_in_file_duplicates(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        csv_text = (
            "成交日期,证券代码,买卖标志,成交数量,成交均价,成交编号,手续费,印花税\n"
            "2026-01-02,600519,买入,10,100,HT-004,1,0\n"
            "2026-01-02,600519,买入,10,100,HT-004,1,0\n"
        )
        parsed = self.import_service.parse_trade_csv(
            broker="huatai",
            content=csv_text.encode("utf-8"),
        )
        result = self.import_service.commit_trade_records(
            account_id=aid,
            broker="huatai",
            records=parsed["records"],
            dry_run=True,
        )
        self.assertEqual(result["record_count"], 2)
        self.assertEqual(result["inserted_count"], 1)
        self.assertEqual(result["duplicate_count"], 1)

    def test_import_allows_identical_split_fills_without_trade_uid(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        csv_text = (
            "成交日期,证券代码,买卖标志,成交数量,成交均价,手续费,印花税\n"
            "2026-01-02,600519,买入,10,100,1,0\n"
            "2026-01-02,600519,买入,10,100,1,0\n"
        )
        parsed = self.import_service.parse_trade_csv(
            broker="huatai",
            content=csv_text.encode("utf-8"),
        )
        self.assertEqual(parsed["record_count"], 2)
        self.assertEqual(len({item["dedup_hash"] for item in parsed["records"]}), 2)

        first_commit = self.import_service.commit_trade_records(
            account_id=aid,
            broker="huatai",
            records=parsed["records"],
        )
        second_commit = self.import_service.commit_trade_records(
            account_id=aid,
            broker="huatai",
            records=parsed["records"],
        )

        self.assertEqual(first_commit["inserted_count"], 2)
        self.assertEqual(first_commit["duplicate_count"], 0)
        self.assertEqual(second_commit["inserted_count"], 0)
        self.assertEqual(second_commit["duplicate_count"], 2)

    def test_import_oversell_counts_failed_not_duplicate(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=10,
            price=100,
            market="cn",
            currency="CNY",
        )

        result = self.import_service.commit_trade_records(
            account_id=aid,
            broker="huatai",
            records=[
                {
                    "trade_date": "2026-01-02",
                    "symbol": "600519",
                    "side": "sell",
                    "quantity": 20,
                    "price": 90,
                    "fee": 0.0,
                    "tax": 0.0,
                    "trade_uid": "HT-SELL-001",
                    "dedup_hash": "oversell-hash-001",
                    "market": "cn",
                    "currency": "CNY",
                }
            ],
        )

        self.assertEqual(result["inserted_count"], 0)
        self.assertEqual(result["duplicate_count"], 0)
        self.assertEqual(result["failed_count"], 1)
        self.assertEqual(len(result["errors"]), 1)

    def test_import_busy_counts_failed_not_duplicate(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]

        with patch.object(
            self.import_service.portfolio_service,
            "record_trade",
            side_effect=PortfolioBusyError("Portfolio ledger is busy; please retry shortly."),
        ):
            result = self.import_service.commit_trade_records(
                account_id=aid,
                broker="huatai",
                records=[
                    {
                        "trade_date": "2026-01-02",
                        "symbol": "600519",
                        "side": "buy",
                        "quantity": 10,
                        "price": 90,
                        "fee": 0.0,
                        "tax": 0.0,
                        "trade_uid": "HT-BUSY-001",
                        "dedup_hash": "busy-hash-001",
                        "market": "cn",
                        "currency": "CNY",
                    }
                ],
            )

        self.assertEqual(result["inserted_count"], 0)
        self.assertEqual(result["duplicate_count"], 0)
        self.assertEqual(result["failed_count"], 1)
        self.assertIn("portfolio_busy", result["errors"][0])

    def test_risk_threshold_boundary(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=20000,
            currency="CNY",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=100,
            price=100,
            market="cn",
            currency="CNY",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="000001",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=100,
            price=20,
            market="cn",
            currency="CNY",
        )

        self._save_close("600519", date(2026, 1, 1), 100.0)
        self._save_close("000001", date(2026, 1, 1), 20.0)
        self.service.get_portfolio_snapshot(account_id=aid, as_of=date(2026, 1, 1), cost_method="fifo")

        self._save_close("600519", date(2026, 1, 2), 70.0)
        self._save_close("000001", date(2026, 1, 2), 20.0)
        report = self.risk_service.get_risk_report(account_id=aid, as_of=date(2026, 1, 2), cost_method="fifo")

        self.assertTrue(report["concentration"]["alert"])
        self.assertTrue(report["drawdown"]["alert"])
        self.assertTrue(report["stop_loss"]["near_alert"])
        self.assertGreaterEqual(report["stop_loss"]["triggered_count"], 1)
        self.assertAlmostEqual(report["thresholds"]["drawdown_alert_pct"], 10.0, places=6)

    def test_risk_drawdown_backfills_snapshot_window_on_first_call(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=20000,
            currency="CNY",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=100,
            price=100,
            market="cn",
            currency="CNY",
        )
        self._save_close("600519", date(2026, 1, 1), 100.0)
        self._save_close("600519", date(2026, 1, 2), 70.0)

        report = self.risk_service.get_risk_report(account_id=aid, as_of=date(2026, 1, 2), cost_method="fifo")
        self.assertGreaterEqual(report["drawdown"]["series_points"], 2)
        self.assertGreater(report["drawdown"]["max_drawdown_pct"], 10.0)
        self.assertTrue(report["drawdown"]["alert"])

    def test_concentration_preserves_positive_exposure_with_rounded_zero_weight(self) -> None:
        risk = PortfolioRiskService()
        snapshot = {"total_market_value": 10_000_001, "accounts": [{
            "base_currency": "CNY", "market": "cn", "positions": [
                {"symbol": "600519", "market_value_base": 10_000_000, "valuation_currency": "CNY"},
                {"symbol": "000001", "market_value_base": 1, "valuation_currency": "CNY"},
            ],
        }]}
        concentration = risk._build_concentration(snapshot, 30, as_of_date=date(2026, 1, 1))
        with patch.object(risk, "_resolve_primary_sector", side_effect=["白酒", "银行"]):
            sectors = risk._build_sector_concentration(snapshot, 30, as_of_date=date(2026, 1, 1))
        for block, rows_key in ((concentration, "top_positions"), (sectors, "top_sectors")):
            self.assertEqual(block["top_weight_pct"], 100)
            self.assertEqual([row["weight_pct"] for row in block[rows_key]], [100, 0])
            self.assertEqual(block[rows_key][1]["market_value_base"], 1)
            self.assertTrue(block["alert"])

    def test_concentration_uses_cny_normalized_exposure(self) -> None:
        cn_account = self.service.create_account(name="CN", broker="Demo", market="cn", base_currency="CNY")
        us_account = self.service.create_account(name="US", broker="Demo", market="us", base_currency="USD")
        cn_id = cn_account["id"]
        us_id = us_account["id"]

        self.service.record_cash_ledger(
            account_id=cn_id,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=1000.0,
            currency="CNY",
        )
        self.service.record_trade(
            account_id=cn_id,
            symbol="600519",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=10,
            price=100,
            market="cn",
            currency="CNY",
        )

        self.service.record_cash_ledger(
            account_id=us_id,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=100.0,
            currency="USD",
        )
        self.service.record_trade(
            account_id=us_id,
            symbol="AAPL",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=1,
            price=100,
            market="us",
            currency="USD",
        )
        self._save_close("600519", date(2026, 1, 2), 100.0)
        self._save_close("AAPL", date(2026, 1, 2), 100.0)
        self.service.repo.save_fx_rate(
            from_currency="USD",
            to_currency="CNY",
            rate_date=date(2026, 1, 1),
            rate=7.0,
            source="manual",
            is_stale=False,
        )
        self.service.get_portfolio_snapshot(as_of=date(2026, 1, 2), cost_method="fifo")

        report = self.risk_service.get_risk_report(as_of=date(2026, 1, 2), cost_method="fifo")
        positions = {item["symbol"]: item for item in report["concentration"]["top_positions"]}
        self.assertIn("AAPL", positions)
        self.assertAlmostEqual(positions["AAPL"]["market_value_base"], 700.0, places=6)

    @patch("src.services.portfolio_risk_service.get_us_portfolio_sectors", return_value={"AAPL": UsSector("missing")})
    def test_sector_concentration_keeps_missing_us_sector_unclassified(self, _mock_sectors) -> None:
        us_account = self.service.create_account(name="US", broker="Demo", market="us", base_currency="USD")
        us_id = us_account["id"]
        self.service.record_cash_ledger(
            account_id=us_id,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=100.0,
            currency="USD",
        )
        self.service.record_trade(
            account_id=us_id,
            symbol="AAPL",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=1,
            price=100,
            market="us",
            currency="USD",
        )
        self._save_close("AAPL", date(2026, 1, 2), 100.0)
        report = self.risk_service.get_risk_report(account_id=us_id, as_of=date(2026, 1, 2), cost_method="fifo")
        self.assertIn("sector_concentration", report)
        sectors = report["sector_concentration"]["top_sectors"]
        self.assertTrue(len(sectors) >= 1)
        self.assertEqual(sectors[0]["sector"], "UNCLASSIFIED")

    @patch("src.services.portfolio_risk_service.get_us_portfolio_sectors", return_value={
        "AAPL": UsSector("available", "Technology"),
        "MSFT": UsSector("available", "Technology"),
        "SOXX": UsSector("unsupported"),
    })
    def test_sector_concentration_includes_us_with_explicit_fund_gap(self, mock_sectors) -> None:
        report = self.risk_service._build_sector_concentration(
            {"total_market_value": 500.0, "currency": "USD", "accounts": [{
                "market": "us", "base_currency": "USD", "positions": [
                    {"symbol": "AAPL", "market_value_base": 100.0},
                    {"symbol": "MSFT", "market_value_base": 100.0},
                    {"symbol": "SOXX", "market_value_base": 300.0},
                ],
            }]}, 35.0, as_of_date=date(2026, 1, 5),
        )

        mock_sectors.assert_called_once_with(["AAPL", "MSFT", "SOXX"])
        self.assertEqual(report["coverage"]["classified_count"], 2)
        self.assertEqual(report["coverage"]["unsupported_count"], 1)
        self.assertEqual(report["sources"], ["yfinance"])
        self.assertEqual(report["classified_market_value_pct"], 40.0)
        self.assertEqual([(row["sector"], row["weight_pct"]) for row in report["top_sectors"]], [
            ("UNCLASSIFIED", 60.0), ("Technology", 40.0),
        ])
        self.assertFalse(report["alert"])
        self.assertFalse(report["top_sectors"][0]["is_alert"])

    @patch("yfinance.Ticker")
    def test_us_sector_profiles_validate_identity_and_coalesce_share_class(self, mock_ticker) -> None:
        mock_ticker.return_value.get_info.return_value = {
            "symbol": "BRK-B", "quoteType": "EQUITY", "sector": "Financial Services",
        }
        expected = UsSector("available", "Financial Services")
        self.assertEqual(get_us_portfolio_sectors(["BRK.B", "BRK-B", "BRK.B.US"]), {
            "BRK.B": expected, "BRK-B": expected, "BRK.B.US": expected,
        })
        self.assertEqual(get_us_portfolio_sectors(["BRK-B"]), {"BRK-B": expected})
        mock_ticker.assert_called_once_with("BRK-B")
        self.assertEqual(get_us_portfolio_sectors(["WRONG"]), {"WRONG": UsSector("missing")})

    def test_stop_loss_skips_invalid_stale_and_incomparable_prices(self) -> None:
        report = self.risk_service._build_stop_loss(
            {"accounts": [{"positions": [
                {"symbol": "MISSING", "avg_cost": 100, "last_price": 0, "price_available": False},
                {"symbol": "STALE", "avg_cost": 100, "last_price": 80, "price_stale": True},
                {"symbol": "INVALID", "avg_cost": 100, "last_price": float("nan")},
                {"symbol": "FX", "avg_cost": 100, "last_price": 35, "currency": "CNY", "price_currency": "USD"},
                {"symbol": "LOSS", "avg_cost": 100, "last_price": 85, "currency": "USD", "price_currency": "USD"},
            ]}]},
            {"stop_loss_alert_pct": 10, "stop_loss_near_ratio": 0.8},
        )
        self.assertEqual(report["triggered_count"], 1)
        self.assertEqual(report["evaluated_count"], 1)
        self.assertEqual(report["unavailable_count"], 4)
        self.assertEqual(report["items"][0]["symbol"], "LOSS")
        self.assertEqual(report["items"][0]["loss_pct"], 15.0)

    @patch.object(PortfolioRiskService, "_fetch_belong_boards", return_value=[{"name": "白酒", "type": "行业"}])
    def test_sector_concentration_cn_board_mapping(self, _mock_fetch) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=10000.0,
            currency="CNY",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=100,
            price=100,
            market="cn",
            currency="CNY",
        )
        self._save_close("600519", date(2026, 1, 1), 100.0)
        report = self.risk_service.get_risk_report(account_id=aid, as_of=date(2026, 1, 1), cost_method="fifo")
        sectors = report["sector_concentration"]["top_sectors"]
        self.assertTrue(len(sectors) >= 1)
        self.assertEqual(sectors[0]["sector"], "白酒")

    def test_risk_report_aggregates_active_defensive_decision_signals_for_holdings(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=100000.0,
            currency="CNY",
        )
        for symbol in ("SH600519", "300750", "000001", "000002", "000003"):
            self._create_position(aid, symbol)

        self._create_signal("600519.SH", "sell")
        self._create_signal("300750", "reduce")
        self._create_signal("000001", "alert")
        self._create_signal("000002", "buy")
        self._create_signal("000003", "watch")
        self._create_signal("002000", "sell")
        self._create_signal("600519", "alert", status="expired", trace_id="expired-alert-600519",
                            _created_at_override="2026-01-02T01:00:00Z")

        report = self.risk_service.get_risk_report(account_id=aid, as_of=date(2026, 1, 1), cost_method="fifo")

        block = report["decision_signal_risk"]
        self.assertTrue(block["available"])
        self.assertEqual(block["total"], 3)
        self.assertEqual(block["actions"], {"sell": 1, "reduce": 1, "alert": 1})
        symbols = {item["symbol"] for item in block["items"]}
        self.assertEqual(symbols, {"SH600519", "300750", "000001"})
        signal_actions = {item["symbol"]: item["signal"]["action"] for item in block["items"]}
        self.assertNotIn("000002", signal_actions)
        self.assertNotIn("000003", signal_actions)
        self.assertNotIn("002000", signal_actions)
        self.assertEqual(signal_actions["SH600519"], "sell")
        self.assertEqual(signal_actions["300750"], "reduce")
        self.assertEqual(signal_actions["000001"], "alert")

    def test_risk_report_uses_requested_snapshot_for_decision_signal_filters(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=100000.0,
            currency="CNY",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="600519",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=10,
            price=100,
            market="cn",
            currency="CNY",
        )
        self._save_close("600519", date(2026, 1, 1), 100.0)
        self._save_close("600519", date(2026, 1, 2), 100.0)
        self.service.record_trade(
            account_id=aid,
            symbol="000001",
            trade_date=date(2026, 1, 2),
            side="buy",
            quantity=10,
            price=20,
            market="cn",
            currency="CNY",
        )
        self._save_close("000001", date(2026, 1, 2), 20.0)
        self._create_signal("000001", "sell")

        original = self.risk_service.portfolio_signal_service.latest
        with patch.object(
            self.risk_service.portfolio_signal_service,
            "latest",
            wraps=original,
        ) as spy:
            report = self.risk_service.get_risk_report(
                account_id=aid,
                as_of=date(2026, 1, 2),
                cost_method="fifo",
            )

        block = report["decision_signal_risk"]
        self.assertTrue(block["available"])
        self.assertEqual(block["total"], 1)
        self.assertEqual(block["items"][0]["symbol"], "000001")
        self.assertEqual(block["items"][0]["signal"]["action"], "sell")
        spy.assert_called_once_with({("cn", "000001"), ("cn", "600519")}, as_of=date(2026, 1, 2))

    def test_risk_report_decision_signal_fail_open(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=10000.0,
            currency="CNY",
        )
        self._create_position(aid, "600519")

        with patch.object(PortfolioSignalService, "latest", side_effect=RuntimeError("decision signal unavailable")):
            report = self.risk_service.get_risk_report(account_id=aid, as_of=date(2026, 1, 1), cost_method="fifo")

        self.assertFalse(report["decision_signal_risk"]["available"])
        self.assertEqual(report["decision_signal_risk"]["total"], 0)
        self.assertEqual(report["decision_signal_risk"]["items"], [])

    def test_latest_watch_replaces_old_sell_only_for_valuations_after_watch(self) -> None:
        aid = self.service.create_account(name="Main", broker=None, market="cn", base_currency="CNY")["id"]
        self._create_position(aid, "600519")
        sell = self._create_signal("600519", "sell")
        self._create_signal("600519", "watch", _created_at_override="2026-01-02T07:00:00Z")

        past = self.client.get("/api/v1/portfolio/risk", params={"account_id": aid, "as_of": "2026-01-01"})
        after_watch = self.client.get("/api/v1/portfolio/risk", params={"account_id": aid, "as_of": "2026-01-02"})

        self.assertEqual(past.status_code, 200)
        self.assertEqual(after_watch.status_code, 200)
        self.assertEqual(past.json()["decision_signal_risk"]["items"][0]["signal"]["id"], sell["id"])
        self.assertEqual(after_watch.json()["decision_signal_risk"]["total"], 0)

    def test_unknown_legacy_action_unavailable_instead_of_reusing_older_sell(self) -> None:
        aid = self.service.create_account(name="Main", broker=None, market="cn", base_currency="CNY")["id"]
        self._create_position(aid, "600519")
        self._create_signal("600519", "sell")
        self.risk_service.portfolio_signal_service.repo.create({
            "stock_code": "600519", "market": "cn", "source_type": "manual", "trigger_source": "fixture",
            "action": "old_unknown", "status": "active", "created_at": datetime(2026, 1, 1, 2, tzinfo=timezone.utc),
        })
        params = {"account_id": aid, "as_of": "2026-01-01"}

        snapshot = self.client.get("/api/v1/portfolio/snapshot", params=params)
        risk = self.client.get("/api/v1/portfolio/risk", params=params)

        self.assertEqual(snapshot.status_code, 200)
        self.assertEqual(risk.status_code, 200)
        position = snapshot.json()["accounts"][0]["positions"][0]
        self.assertEqual(position["decision_signal_state"], "unavailable")
        self.assertIsNone(position["decision_signal"])
        self.assertFalse(risk.json()["decision_signal_risk"]["available"])

    def test_us_explicit_market_today_and_implicit_today_at_utc_midnight(self) -> None:
        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 1, 6, 2, tzinfo=timezone.utc).astimezone(tz)

        self._create_signal("AAPL", "reduce", market="us", _created_at_override="2026-01-06T01:00:00Z")
        self._create_signal("600519", "watch", _created_at_override="2026-01-05T08:00:00Z")
        resolver = self.risk_service.portfolio_signal_service
        identities = {("us", "AAPL"), ("cn", "600519")}

        with patch("src.services.portfolio_signal_service.datetime", FrozenDatetime):
            explicit = resolver.latest(identities, as_of=date(2026, 1, 5))
            implicit = resolver.latest(identities, as_of=None)

        self.assertEqual(explicit[("us", "AAPL")].state, "active")
        self.assertEqual(explicit[("cn", "600519")].state, "historical")
        self.assertEqual({signal.state for signal in implicit.values()}, {"active"})

    def test_large_portfolio_uses_bounded_latest_signal_queries(self) -> None:
        self._create_signal("AAPL", "reduce", market="us")
        self._create_signal("ZZZZ", "watch", market="us")
        counts = []

        def inspect_query(_conn, _cursor, statement, params, _context, _executemany):
            if "row_number()" in statement:
                counts.append(len(params))

        event.listen(self.db._engine, "before_cursor_execute", inspect_query)
        self.addCleanup(event.remove, self.db._engine, "before_cursor_execute", inspect_query)
        identities = {("us", "AAPL"), ("us", "ZZZZ")} | {("us", f"TEST{code}") for code in range(820)}
        latest = self.risk_service.portfolio_signal_service.latest(identities, as_of=None)

        self.assertEqual(set(latest), {("us", "AAPL"), ("us", "ZZZZ")})
        self.assertGreater(len(counts), 1)
        self.assertLess(max(counts), 999)

    def test_portfolio_risk_endpoint_returns_defensive_decision_signals(self) -> None:
        account = self.service.create_account(name="Main", broker="Demo", market="cn", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=10000.0,
            currency="CNY",
        )
        self._create_position(aid, "600519")
        self._create_signal("600519", "sell")

        response = self.client.get(
            "/api/v1/portfolio/risk",
            params={"account_id": aid, "as_of": "2026-01-01", "cost_method": "fifo"},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("decision_signal_risk", payload)
        self.assertEqual(payload["decision_signal_risk"]["total"], 1)
        self.assertEqual(payload["decision_signal_risk"]["items"][0]["signal"]["action"], "sell")

    def test_snapshot_does_not_trigger_online_fx_refresh(self) -> None:
        account = self.service.create_account(name="US", broker="Demo", market="us", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=1000.0,
            currency="USD",
        )
        self.service.record_trade(
            account_id=aid,
            symbol="AAPL",
            trade_date=date(2026, 1, 1),
            side="buy",
            quantity=1,
            price=100,
            market="us",
            currency="USD",
        )
        self._save_close("AAPL", date(2026, 1, 1), 100.0)
        self.service.repo.save_fx_rate(
            from_currency="USD",
            to_currency="CNY",
            rate_date=date(2026, 1, 1),
            rate=7.0,
            source="manual",
            is_stale=False,
        )

        with patch.object(PortfolioService, "_fetch_fx_rate_from_yfinance", side_effect=AssertionError("should not call")):
            self.service.get_portfolio_snapshot(account_id=aid, as_of=date(2026, 1, 1), cost_method="fifo")

    def test_fx_refresh_fallback_keeps_actual_quote_date(self) -> None:
        account = self.service.create_account(name="US", broker="Demo", market="us", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=1000.0,
            currency="USD",
        )
        self.service.repo.save_fx_rate(
            from_currency="USD",
            to_currency="CNY",
            rate_date=date(2026, 1, 1),
            rate=7.0,
            source="manual",
            is_stale=False,
        )

        with patch.object(PortfolioService, "_fetch_fx_rate_from_yfinance", return_value=None):
            summary = self.service.refresh_fx_rates(account_id=aid, as_of=date(2026, 1, 2))

        self.assertEqual(summary["pair_count"], 1)
        self.assertEqual(summary["updated_count"], 0)
        self.assertEqual(summary["stale_count"], 1)
        latest = self.service.repo.get_latest_fx_rate(
            from_currency="USD",
            to_currency="CNY",
            as_of=date(2026, 1, 2),
        )
        self.assertIsNotNone(latest)
        self.assertEqual(latest.rate_date, date(2026, 1, 1))
        self.assertFalse(bool(latest.is_stale))
        self.assertAlmostEqual(float(latest.rate), 7.0, places=6)

    def test_fx_conversion_marks_old_vendor_rates_and_prefers_fresh_inverse(self) -> None:
        repo = self.service.repo
        query_date = date(2026, 1, 5)
        repo.save_fx_rate(from_currency="USD", to_currency="CNY", rate_date=date(2024, 1, 5),
                          rate=7, source="yfinance", is_stale=False)
        args = dict(amount=100, from_currency="USD", to_currency="CNY", as_of_date=query_date)
        self.assertEqual(self.service.convert_amount(**args), (700.0, True, "direct_rate"))
        repo.save_fx_rate(from_currency="CNY", to_currency="USD", rate_date=date(2026, 1, 2),
                          rate=0.125, source="yfinance", is_stale=False)
        repo.save_fx_rate(from_currency="USD", to_currency="CNY", rate_date=date(2026, 1, 6),
                          rate=10, source="yfinance", is_stale=False)
        self.assertEqual(self.service.convert_amount(**args), (800.0, False, "inverse_rate"))

    def test_fx_refresh_uses_actual_quote_day_from_vendor(self) -> None:
        account_id = self.service.create_account(name="FX", broker=None, market="us", base_currency="CNY")["id"]
        self.service.record_cash_ledger(account_id=account_id, event_date=date(2026, 1, 2), direction="in",
                                        amount=100, currency="USD")
        sample = pd.DataFrame({"Close": [7.1, 8.0]}, index=pd.to_datetime(["2026-01-02", "2026-01-06"]))
        with patch("src.services.portfolio_service.yf") as provider:
            provider.Ticker.return_value.history.return_value = sample
            result = self.service.refresh_fx_rates(account_id=account_id, as_of=date(2026, 1, 5))
        saved = self.service.repo.get_latest_fx_rate(from_currency="USD", to_currency="CNY", as_of=date(2026, 1, 5))
        self.assertEqual(result["updated_count"], 1)
        self.assertEqual(saved.rate_date, date(2026, 1, 2))
        self.assertAlmostEqual(saved.rate, 7.1)

    def test_fx_refresh_disabled_returns_real_pair_count_without_fetching(self) -> None:
        account = self.service.create_account(name="US", broker="Demo", market="us", base_currency="CNY")
        aid = account["id"]
        self.service.record_cash_ledger(
            account_id=aid,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=1000.0,
            currency="USD",
        )

        disabled_config = SimpleNamespace(portfolio_fx_update_enabled=False)
        with patch("src.services.portfolio_service.get_config", return_value=disabled_config) as get_config_mock, patch.object(
            PortfolioService,
            "_fetch_fx_rate_from_yfinance",
            side_effect=AssertionError("should not call"),
        ), patch.object(self.service.repo, "save_fx_rate", wraps=self.service.repo.save_fx_rate) as save_fx_rate_mock:
            summary = self.service.refresh_fx_rates(account_id=aid, as_of=date(2026, 1, 2))

        self.assertFalse(summary["refresh_enabled"])
        self.assertEqual(summary["disabled_reason"], "portfolio_fx_update_disabled")
        self.assertEqual(summary["pair_count"], 1)
        self.assertEqual(summary["updated_count"], 0)
        self.assertEqual(summary["stale_count"], 0)
        self.assertEqual(summary["error_count"], 0)
        get_config_mock.assert_called_once()
        save_fx_rate_mock.assert_not_called()

    def test_historical_get_preserves_and_uses_verified_saved_close(self) -> None:
        from src.services.portfolio_market_quotes import UsPortfolioPrice

        day = date(2026, 1, 5)
        account_id = self.service.create_account(name="Historical", broker=None, market="us", base_currency="USD")["id"]
        self.service.record_cash_ledger(account_id=account_id, event_date=day, direction="in", amount=1000, currency="USD")
        self.service.record_trade(account_id=account_id, trade_date=day, symbol="AAPL", side="buy",
                                  quantity=1, price=100, market="us", currency="USD")
        self.service.get_portfolio_snapshot(
            account_id=account_id, as_of=day, snapshot_only=True,
            historical_us_prices={"AAPL": UsPortfolioPrice(99, day, "history_close", "yfinance", False)},
        )
        args = dict(account_id=account_id, snapshot_date=day, cost_method="fifo")
        before = self.service.repo.get_daily_snapshot(**args)

        response = self.client.get("/api/v1/portfolio/snapshot", params={"account_id": account_id, "as_of": day.isoformat()})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["total_equity"], 999)
        after = self.service.repo.get_daily_snapshot(**args)
        self.assertEqual(after.payload, before.payload)
        self.assertEqual(after.updated_at, before.updated_at)

    def test_concentration_alert_waits_for_complete_pricing(self) -> None:
        account_id = self.service.create_account(name="Risk", broker=None, market="cn", base_currency="CNY")["id"]
        day = date(2026, 1, 5)
        symbols = ("600519", "000001", "600000", "601318")
        for symbol in symbols:
            self.service.record_trade(account_id=account_id, trade_date=day, symbol=symbol, side="buy",
                                      quantity=1, price=100, market="cn", currency="CNY")
        self._save_close(symbols[0], day, 100)
        partial = self.risk_service.get_risk_report(account_id=account_id, as_of=day)["concentration"]
        self.assertEqual(partial["top_weight_pct"], 100)
        self.assertFalse(partial["alert"])
        self.assertFalse(partial["top_positions"][0]["is_alert"])
        self.assertFalse(partial["coverage_complete"])
        self.assertEqual(partial["unavailable_reason"], "incomplete_valuation")

        for symbol in symbols[1:]:
            self._save_close(symbol, day, 100)
        complete = self.risk_service.get_risk_report(account_id=account_id, as_of=day)["concentration"]
        self.assertEqual(complete["top_weight_pct"], 25)
        self.assertFalse(complete["alert"])
        self.assertTrue(complete["coverage_complete"])

    def test_fx_refresh_disabled_skips_invalid_currency_rows(self) -> None:
        account = self.service.create_account(name="US", broker="Demo", market="us", base_currency="CNY")
        aid = account["id"]

        disabled_config = SimpleNamespace(portfolio_fx_update_enabled=False)
        invalid_row = SimpleNamespace(currency="")
        valid_row = SimpleNamespace(currency="USD")
        with patch("src.services.portfolio_service.get_config", return_value=disabled_config), patch.object(
            self.service.repo,
            "list_trades",
            return_value=[invalid_row, valid_row],
        ), patch.object(
            self.service.repo,
            "list_cash_ledger",
            return_value=[],
        ), patch.object(
            PortfolioService,
            "_fetch_fx_rate_from_yfinance",
            side_effect=AssertionError("should not call"),
        ):
            summary = self.service.refresh_fx_rates(account_id=aid, as_of=date(2026, 1, 2))

        self.assertFalse(summary["refresh_enabled"])
        self.assertEqual(summary["pair_count"], 1)
        self.assertEqual(summary["updated_count"], 0)
        self.assertEqual(summary["stale_count"], 0)
        self.assertEqual(summary["error_count"], 0)

    def test_fx_refresh_endpoint_returns_disabled_status_fields(self) -> None:
        account = self.service.create_account(name="US", broker="Demo", market="us", base_currency="CNY")
        account_id = account["id"]
        self.service.record_cash_ledger(
            account_id=account_id,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=1000.0,
            currency="USD",
        )

        disabled_config = SimpleNamespace(portfolio_fx_update_enabled=False)
        with patch("src.services.portfolio_service.get_config", return_value=disabled_config), patch.object(
            PortfolioService,
            "_fetch_fx_rate_from_yfinance",
            side_effect=AssertionError("should not call"),
        ):
            response = self.client.post(
                "/api/v1/portfolio/fx/refresh",
                params={"account_id": account_id, "as_of": "2026-01-02"},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload["refresh_enabled"])
        self.assertEqual(payload["disabled_reason"], "portfolio_fx_update_disabled")
        self.assertEqual(payload["pair_count"], 1)
        self.assertEqual(payload["updated_count"], 0)
        self.assertEqual(payload["stale_count"], 0)
        self.assertEqual(payload["error_count"], 0)

    def test_fx_refresh_endpoint_returns_enabled_status_fields(self) -> None:
        account = self.service.create_account(name="US", broker="Demo", market="us", base_currency="CNY")
        account_id = account["id"]
        self.service.record_cash_ledger(
            account_id=account_id,
            event_date=date(2026, 1, 1),
            direction="in",
            amount=1000.0,
            currency="USD",
        )

        with patch.object(PortfolioService, "_fetch_fx_rate_from_yfinance", return_value=None):
            response = self.client.post(
                "/api/v1/portfolio/fx/refresh",
                params={"account_id": account_id, "as_of": "2026-01-02"},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["refresh_enabled"])
        self.assertIsNone(payload["disabled_reason"])
        self.assertEqual(payload["pair_count"], 1)
        self.assertEqual(payload["updated_count"], 0)
        self.assertEqual(payload["stale_count"], 0)
        self.assertEqual(payload["error_count"], 1)

    def test_import_and_risk_endpoints(self) -> None:
        create_resp = self.client.post(
            "/api/v1/portfolio/accounts",
            json={"name": "Main", "broker": "Demo", "market": "cn", "base_currency": "CNY"},
        )
        self.assertEqual(create_resp.status_code, 200)
        account_id = create_resp.json()["id"]

        import_resp = self.client.post(
            "/api/v1/portfolio/imports/csv/commit",
            data={"account_id": str(account_id), "broker": "huatai", "dry_run": "false"},
            files={"file": ("huatai.csv", self._csv_bytes(with_trade_uid=True), "text/csv")},
        )
        self.assertEqual(import_resp.status_code, 200)
        self.assertEqual(import_resp.json()["inserted_count"], 1)

        self._save_close("600519", date(2026, 1, 2), 95.0)
        self.service.get_portfolio_snapshot(account_id=account_id, as_of=date(2026, 1, 2), cost_method="fifo")
        risk_resp = self.client.get(
            "/api/v1/portfolio/risk",
            params={"account_id": account_id, "as_of": "2026-01-02", "cost_method": "fifo"},
        )
        self.assertEqual(risk_resp.status_code, 200)
        payload = risk_resp.json()
        self.assertEqual(payload["cost_method"], "fifo")
        self.assertIn("concentration", payload)
        self.assertIn("sector_concentration", payload)
        self.assertIn("drawdown", payload)
        self.assertIn("stop_loss", payload)


class PortfolioRiskBoardCacheTestCase(unittest.TestCase):
    """Sector lookups should not hit the rate-limited provider on every risk request."""

    def setUp(self) -> None:
        PortfolioRiskService.clear_belong_boards_cache_for_tests()
        self.addCleanup(PortfolioRiskService.clear_belong_boards_cache_for_tests)

    @staticmethod
    def _new_service(manager: MagicMock) -> PortfolioRiskService:
        portfolio_service = MagicMock()
        portfolio_service.convert_amount.side_effect = lambda *, amount, **_kwargs: (amount, False, "")
        service = PortfolioRiskService(
            repo=MagicMock(),
            portfolio_service=portfolio_service,
            decision_signal_service=MagicMock(),
            config=SimpleNamespace(),
        )
        service._data_manager = manager
        return service

    @staticmethod
    def _snapshot() -> dict:
        return {
            "total_market_value": 300.0,
            "accounts": [
                {
                    "market": "cn",
                    "base_currency": "CNY",
                    "positions": [
                        {"symbol": "600519", "market": "cn", "market_value_base": 200.0},
                        {"symbol": "600036", "market": "cn", "market_value_base": 100.0},
                    ],
                }
            ],
        }

    def test_sector_lookups_are_reused_by_later_requests(self) -> None:
        boards = {
            "600519": [{"name": "白酒", "type": "行业"}],
            "600036": [{"name": "银行", "type": "行业"}],
        }
        manager = MagicMock()
        manager.get_belong_boards.side_effect = lambda symbol: [dict(item) for item in boards[symbol]]

        # The risk endpoint builds a new service for every request.
        results = [
            self._new_service(manager)._build_sector_concentration(
                self._snapshot(), 50.0, as_of_date=date(2026, 1, 1)
            )
            for _ in range(2)
        ]

        for result in results:
            self.assertEqual([row["sector"] for row in result["top_sectors"]], ["白酒", "银行"])
            self.assertEqual(result["coverage"]["classified_count"], 2)
        self.assertEqual(manager.get_belong_boards.call_count, 2)

    def test_empty_belong_boards_are_not_cached(self) -> None:
        manager = MagicMock()
        manager.get_belong_boards.side_effect = [[], [{"name": "白酒", "type": "行业"}]]

        self.assertEqual(self._new_service(manager)._fetch_belong_boards("600519"), [])
        self.assertEqual(
            self._new_service(manager)._fetch_belong_boards("600519"),
            [{"name": "白酒", "type": "行业"}],
        )
        self.assertEqual(manager.get_belong_boards.call_count, 2)

    def test_expired_belong_boards_are_fetched_again(self) -> None:
        manager = MagicMock()
        manager.get_belong_boards.side_effect = [
            [{"name": "白酒", "type": "行业"}],
            [{"name": "饮料制造", "type": "行业"}],
        ]

        with patch.object(PortfolioRiskService, "_BELONG_BOARDS_CACHE_TTL_SECONDS", -1):
            self._new_service(manager)._fetch_belong_boards("600519")
            boards = self._new_service(manager)._fetch_belong_boards("600519")

        self.assertEqual(boards, [{"name": "饮料制造", "type": "行业"}])
        self.assertEqual(manager.get_belong_boards.call_count, 2)

    def test_failed_lookup_through_data_manager_is_retried(self) -> None:
        from data_provider.base import DataFetcherManager

        class _FlakyBoardFetcher:
            name = "FlakyBoardFetcher"
            priority = 1

            def __init__(self) -> None:
                self.calls = 0

            def get_belong_board(self, stock_code: str) -> pd.DataFrame:
                self.calls += 1
                if self.calls == 1:
                    raise ConnectionError("upstream timeout")
                return pd.DataFrame({"板块名称": ["白酒"], "板块代码": ["BK0896"], "板块类型": ["行业"]})

        fetcher = _FlakyBoardFetcher()
        manager = DataFetcherManager(fetchers=[fetcher])

        # The manager turns the provider error into an empty list; that must not be cached.
        self.assertEqual(self._new_service(manager)._fetch_belong_boards("600519"), [])
        retried = self._new_service(manager)._fetch_belong_boards("600519")
        cached = self._new_service(manager)._fetch_belong_boards("600519")

        self.assertEqual([board["name"] for board in retried], ["白酒"])
        self.assertEqual(cached, retried)
        self.assertEqual(fetcher.calls, 2)

    def test_changing_returned_boards_does_not_change_the_cache(self) -> None:
        manager = MagicMock()
        manager.get_belong_boards.return_value = [{"name": "白酒", "type": "行业"}]

        first = self._new_service(manager)._fetch_belong_boards("600519")
        first[0]["name"] = "changed by caller"
        first.append({"name": "extra", "type": "行业"})
        hit = self._new_service(manager)._fetch_belong_boards("600519")
        hit[0]["name"] = "changed again"
        again = self._new_service(manager)._fetch_belong_boards("600519")

        self.assertEqual(again, [{"name": "白酒", "type": "行业"}])
        self.assertEqual(manager.get_belong_boards.call_count, 1)


if __name__ == "__main__":
    unittest.main()
