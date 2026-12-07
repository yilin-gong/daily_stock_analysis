from types import SimpleNamespace

import pytest

from src.utils.sniper_points import extract_sniper_points, parse_sniper_value


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (172, 172.0),
        (172.25, 172.25),
        ("+1.72e2", 172.0),
        ("＄１７２．２５", 172.25),
        ("Stop-loss: $172.00, max 5% risk", 172.0),
        ("USD 172.00, R/R 1:2", 172.0),
        ("Stop-loss: $172.00, current price $180.00", 172.0),
        ("Current price: A$ 50, stop-loss: A$ 48", 48.0),
        ("HK$380.50, stop 4%", 380.5),
        ("¥1,480.00, 乖离率<3%", 1480.0),
        ("$1,204.50", 1204.5),
        ("$420，止损5%", 420.0),
        ("USD1,234.50–1,250.00", 1250.0),
        ("$170 - $172", 172.0),
        ("108.00至110.00元（前期高点阻力）", 110.0),
        ("102.10-103.00（MA5附近）", 103.0),
        ("93.40下方（MA20支撑）", 93.4),
        ("止损位：48（现价：¥ 50）", 48.0),
        ("172.00（参考前低165元）", 172.0),
        ("止损位：跌破前低（48元），分2批退出", 48.0),
        ("止损位：跌破前低（48元），回调3后执行", 48.0),
        ("Stop-loss: below prior low ($48.50), exit in 2 tranches", 48.5),
        ("Stop-loss: ($48)", 48.0),
        ("Pullback to MA20, 185.50", 185.5),
        ("回踩MA20 - 12.50元", 12.5),
        ("MA20: 185.50", 185.5),
        ("MA20（$180.00）", 180.0),
        ("T+1: 25.50", 25.5),
        ("Take profit when RSI rises above 70 and price reaches $60", 60.0),
        ("Ideal buy: $.50", 0.5),
        ("Stop loss: if price falls below 50¢", 0.5),
        ("Take profit: A$10/12, sell in two tranches", 12.0),
    ],
)
def test_valid_price_formats_keep_real_report_levels(raw, expected):
    assert parse_sniper_value(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        True, False, 0, -1, float("nan"), float("inf"), float("-inf"), 10**500,
        None, [], {"estimate": 20}, "NaN", "Infinity", "$1e500", "$-5", "−$25", "-170-172",
        "max 5% risk", "最大回撤５％", "Drawdown 2-5%", "不超过百分之2至5",
        "盈亏比 1:3", "Risk/Reward 1:2.5", "R/R 1/2", "2:1", "2/1",
        "MA5 / MA10 / MA20 / MA60 / RSI14", "MA20-25", "T+1",
        "RSI(14) < 30", "RSI 14: 70", "RSI 超过 70", "MACD histogram 0.37", "乖离率<3",
        "MACD(12,26,9) < 0", "MACD (12, 26, 9) 死叉", "BOLL (20,2)",
        "仓位最多 2", "position size 50", "position sizing: $500", "减持 20 股", "分2批退出",
        "当前价 $180 至 $185", "Wait for a setup (Current price: $180)",
        "€12,50", "$12,50",
        "2026-12-07", "12/07/2026", "2026年12月7号", "N/A (RSI14)",
    ],
)
def test_non_price_values_do_not_become_report_levels(raw):
    assert parse_sniper_value(raw) is None


def test_extract_report_levels_for_storage_and_signal_consumers():
    result = SimpleNamespace(
        dashboard={"battle_plan": {"sniper_points": {
            "ideal_buy": "USD 170-172 (MA20 support)",
            "secondary_buy": "仓位最多 2",
            "stop_loss": "跌破前低（$168.50），分2批退出",
            "take_profit": "仅当 RSI(14) < 30，看盈亏比 1:3",
        }}}
    )

    assert extract_sniper_points(result) == {
        "ideal_buy": 172.0,
        "secondary_buy": None,
        "stop_loss": 168.5,
        "take_profit": None,
    }
