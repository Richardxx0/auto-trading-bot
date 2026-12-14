# Changelog

All notable changes to this project are documented in this file.

## [v2.1.1] - 2026-12-14

### Repository & Code Quality
- Added MIT `LICENSE`.
- Fixed a stray UTF-8 BOM (`U+FEFF`) syntax error in `dashboard/app.py`.
- Removed temporary debug/deployment scripts and committed runtime logs from repository history.
- Fixed README header, cleaned `.env.example` and `CHANGELOG.md` UTF-8 encoding issues, and deduplicated `.gitignore`.

## [2026-07-07] - Scoring System & Margin Mode

- Replaced rigid entry filters with unified scoring system (`src/scorer.py`, `src/signal_handler.py`).
- Fixed SCORE-POWER second path execution, `vol_ratio` bypass handling, and isolated/cross margin mode configuration.
- Improved PnL tracking across live positions and dashboard views.

## [2026-07-04] - V2.1.1 Replacement Scoring & Stop Order Lifecycle

### 1. Position Replacement Scoring (V2.1.1)
- Added normalized replacement scoring (`0–10`) with 3-tier decision logic and observability logs (`src/position_replacement.py`).
- Introduced `tanh` score mapping, hysteresis threshold, and winner-protection guards so profitable positions are protected from premature replacement.
- Added `alert_count` fallback score when detailed score components are unavailable.
- Controlled via `.env` (`ENABLE_POSITION_REPLACEMENT=true`, cooldown/daily limit/min age parameters).

### 2. Stop Order Lifecycle & ccxt Compatibility (`src/exchange.py`)
- Fixed `cancel_all_stop_loss` / `cancel_all_take_profits` order detection: `ccxt` normalizes Binance `STOP_MARKET` orders to `type="market"` while keeping `triggerPrice` / `stopPrice`. Updated detection to inspect `triggerPrice` / `stopPrice` to prevent orphaned stop orders and Binance `-4045` max-stop-order errors.
- Added automatic stop-loss cleanup before opening new positions (`open_long_market` / `open_long_limit`) and after closing positions (`close_position_full`).
- Removed fixed take-profit orders so trailing stop serves as the unified exit mechanism.

### 3. Transactional Initialization Guard (`src/signal_handler.py`)
- Added `_ready` initialization guard and `_require_ready()` check before handling Telegram or Web signals.
- Wrapped dependent service initialization (`RiskManager`, `TechnicalAnalyzer`, `PositionService`, `PositionReplacementManager`) to fail cleanly with `RuntimeError` on partial setup.

### 4. Python 3.9 Compatibility & Logging
- Replaced Python 3.10+ union syntax (`X | None`) with `Optional[X]` across `src/`, `core/`, `config/`, and `dashboard/`.
- Lowered `[TRAIL SKIP]` log verbosity in `src/position_monitor.py` from `INFO` to `DEBUG`.
