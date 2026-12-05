# Third-Party Notices

This repository includes software derived from third-party projects. The
following notice applies to the files identified below.

## AlphaSift

- Project: AlphaSift
- Source: https://github.com/ZhuLinsen/alphasift
- Referenced revision: `9f522747caafd3c0b1ddb7e14d5cf44c8580b6cf`
- License: Apache License 2.0
- Included and modified files: `src/services/screening/**/*.py` and
  `src/services/screening/strategies/*.yaml`
- License copy: `src/services/screening/LICENSE`

The included code has been modified and integrated into
`daily_stock_analysis`. Per-file headers identify the source revision and
modification status.

## Volume SuperTrend AI (Expo)

- Author and copyright holder: Zeiierman
- Original: [Volume SuperTrend AI (Expo) on TradingView](https://www.tradingview.com/script/eTgP2ymK-Volume-SuperTrend-AI-Expo/)
- Adapted file: `src/services/volume_supertrend.py`
- License: [Creative Commons Attribution-NonCommercial-ShareAlike 4.0 International](https://creativecommons.org/licenses/by-nc-sa/4.0/)

The Python adaptation converts the supplied Pine Script's price bands and
distance-weighted KNN to daily OHLCV processing. It separates a band direction
change from a KNN trend start and a KNN-confirmed signal. It resets after missing
exchange sessions or invalid candles and waits for a fully formed KNN lookback
instead of treating missing warmup values as training labels. The original
Pine Script, color controls, chart shapes, and alerts are not bundled.

The adaptation is available under CC BY-NC-SA 4.0. That license requires
attribution when sharing, permits noncommercial use, and applies the same
license when sharing adaptations. The repository's MIT license applies to
the rest of the repository according to the other applicable notices.
