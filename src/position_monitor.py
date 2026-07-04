from typing import Optional
"""
Position Monitor ? trailing stop state machine with peak tracking.

Logic:
  ?? < 6%   ? ???? -2%?????????????
  ?? >= 6%  ? ???entry ? 1.002?
  ?? >= 10% ? ?? Trailing?peak_mark ? (1 - callback_pct)?
  ?????? 4h ? -3% ? TIMEOUT_LOSS, 8h ? TIMEOUT
  ?????????
"""
import asyncio
import json
import os as _os
import time
import logging
from datetime import datetime
from pathlib import Path

from dashboard import event_log as el
from core.exchange_service import ExchangeService
from dashboard import trade_store as ts
from src.position_service import PositionService
from src.trade_constants import CloseReason
from src import dedup_service

logger = logging.getLogger(__name__)

EPS = 1e-8  # ??????


class PositionMonitor:
    def __init__(self, exchange_service, config, position_service=None):
        self._exch_service = exchange_service
        self._exch = exchange_service._exch
        self._cfg = config
        self._pos_service = position_service or PositionService(self._exch)
        self._running = False
        self._checking = False
        self._last_health_count: int = -1

        # ? Trailing ?? ?
        self._peak_prices: dict[str, float] = {}       # ???? mark_price
        self._current_sl: dict[str, float] = {}         # ?????????
        self._sl_stage: dict[str, int] = {}             # 0=??, 1=???
        self._exit_pending: dict[str, int] = {}          # ???????
        self._peak_prices_dirty: bool = False            # ?????
        self._last_peak_flush: float = 0                 # ??????
        self._recovery_complete: bool = False
        self._reconciling: bool = False
        self._last_reconcile_time: float = 0             # ????????

    # ?? ???? ??????????????????????????????????

    async def start(self):
        self._running = True
        interval = self._cfg.position_monitor_interval

        t0 = time.time()
        await self._sync_position_state()
        dur = time.time() - t0
        self._recovery_complete = True
        logger.info(
            "[RECOVERY COMPLETE] Positions=%d PeakState=%d Stops=%d Duration=%.1fs",
            len(self._pos_service.get_open_positions()),
            len(self._peak_prices),
            len(self._current_sl),
            dur,
        )

        logger.info("PosMon started (%ds interval)", interval)
        while self._running:
            try:
                await self._check()
            except Exception as exc:
                logger.exception("PosMon error: " + str(exc))
                        # ????????????
            rc_interval = getattr(self._cfg, "position_reconcile_interval", 60)
            if time.time() - self._last_reconcile_time >= rc_interval:
                try:
                    self._reconcile_position_limit()
                    self._last_reconcile_time = time.time()
                except Exception as exc:
                    logger.warning("[RECONCILE] ??????: %s", exc)
            await asyncio.sleep(interval)

    def stop(self):
        self._running = False

    # ?? ????? ???????????????????????????????

    def _load_peak_state(self) -> None:
        path = self._peak_state_path()
        if not path.exists():
            return
        try:
            with open(str(path), "r", encoding="utf-8") as f:
                data = json.load(f)
            symbols = data.get("symbols", {})
            for sym, state in symbols.items():
                pp = state.get("peak_price", 0)
                if pp > 0:
                    self._peak_prices[sym] = pp
        except Exception as exc:
            logger.warning("Failed to load peak state: %s", exc)

    def _save_peak_state(self) -> None:
        symbols = {}
        for sym, pp in self._peak_prices.items():
            if pp > 0:
                symbols[sym] = {"peak_price": pp}
        data = {
            "version": 1,
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "symbols": symbols,
        }
        path = self._peak_state_path()
        tmp = str(path) + ".tmp"
        try:
            _os.makedirs(str(path.parent), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            _os.replace(tmp, str(path))
        except Exception as exc:
            logger.warning("Failed to save peak state: %s", exc)

    def _peak_state_path(self) -> Path:
        base = Path(__file__).resolve().parent.parent
        return base / self._cfg.peak_state_file

    def _try_flush_peak_state(self, peak_increase_pct: float) -> None:
        if not self._peak_prices_dirty:
            return
        now = time.time()
        if (now - self._last_peak_flush >= 60) or (peak_increase_pct >= 0.05):
            self._save_peak_state()
            self._last_peak_flush = now
            self._peak_prices_dirty = False

    # ?? ???? ?????????????????????????????????

    async def _sync_position_state(self) -> None:
        """???????/??/????"""
        self._load_peak_state()

        try:
            positions = self._pos_service.get_open_positions()
            position_map = {p["symbol"]: p for p in positions}
        except Exception as exc:
            logger.error("[RECOVERY] Fetch positions failed: %s", exc)
            return

        # ??????????
        try:
            open_orders = self._exch._exch.fetch_open_orders() if hasattr(self._exch, "_exch") else []
        except Exception as exc:
            logger.warning("[RECOVERY] Fetch open orders failed: %s", exc)
            open_orders = []

        # ? symbol ???????
        stop_prices: dict[str, list[float]] = {}
        for o in open_orders:
            sym = o.get("symbol", "")
            if o.get("type") == "STOP_MARKET" and o.get("side") == "SELL":
                sp = float(o.get("stopPrice", 0) or 0)
                if sp > 0:
                    stop_prices.setdefault(sym, []).append(sp)

        # ????????????????
        stale = [sym for sym in list(self._peak_prices.keys()) if sym not in position_map]
        for sym in stale:
            del self._peak_prices[sym]
        if stale:
            self._peak_prices_dirty = True

        # ????
        for sym, pos in position_map.items():
            mark = float(pos.get("mark_price", 0) or 0)
            entry = float(pos.get("entry_price", 0) or 0)
            if mark <= 0 or entry <= 0:
                continue

            # ????
            if sym not in self._peak_prices:
                self._peak_prices[sym] = mark
                self._peak_prices_dirty = True
            else:
                # ????????????
                self._peak_prices[sym] = max(self._peak_prices[sym], mark)

            # ?? stage
            profit = (mark - entry) / entry
            self._sl_stage[sym] = 1 if profit >= 0.06 else 0

            # ?? _current_sl
            sym_stops = stop_prices.get(sym, [])
            if sym_stops:
                self._current_sl[sym] = max(sym_stops)

        # ????????????? ? ?????? -2%
        for sym in list(position_map.keys()):
            if sym in self._current_sl and self._current_sl[sym] > 0:
                continue
            pos = position_map[sym]
            entry = float(pos.get("entry_price", 0) or 0)
            cur_qty = abs(float(pos.get("position_amt", 0) or 0))
            if entry <= 0 or cur_qty <= 0:
                continue
            sl_price = entry * (1.0 - self._cfg.stop_loss_pct)
            try:
                q = float(await self._exch_service.amount_to_precision(sym, cur_qty))
                p = self._round_price(sym, sl_price)
                oid = await self._exch_service.place_stop_loss_order(sym, q, p)
                if oid:
                    self._current_sl[sym] = sl_price
                    logger.info("[RECOVERY] %s ????: fixed -2%% stop at %.8f", sym, sl_price)
            except Exception as exc:
                logger.warning("[RECOVERY] %s ??????: %s", sym, exc)
            # TODO: future ? stage-aware rebuild (check pnl to decide breakeven/trailing sl)

        # ??????
        for sym in list(position_map.keys()):
            peak = self._peak_prices.get(sym, 0)
            if peak <= 0:
                continue
            mark = float(position_map[sym].get("mark_price", 0) or 0)
            trail_sl = peak * (1.0 - self._cfg.trailing_callback_pct)
            if trail_sl > 0 and mark < trail_sl:
                self._exit_pending[sym] = 1
                logger.info("[RECOVERY] %s ???trail, pending exit (mark=%.6f trail=%.6f)",
                            sym, mark, trail_sl)

        if self._peak_prices_dirty:
            self._save_peak_state()
            self._last_peak_flush = time.time()
            self._peak_prices_dirty = False

    # ?? ?????? ?????????????????????????????

    def _update_peak_price(self, symbol: str, mark: float) -> tuple[bool, float]:
        old = self._peak_prices.get(symbol, 0)
        if mark > old:
            inc = 0.0 if old <= 0 else (mark - old) / old
            self._peak_prices[symbol] = mark
            self._peak_prices_dirty = True
            return True, inc
        return False, 0.0

    def _compute_trailing_sl(self, symbol: str) -> Optional[float]:
        peak = self._peak_prices.get(symbol, 0)
        if peak <= 0:
            return None
        return peak * (1.0 - self._cfg.trailing_callback_pct)

    # ?? ????? ????????????????????????????????

    def _reconcile_position_limit(self) -> None:
        """????????????????????????????"""
        if self._reconciling:
            return
        self._reconciling = True
        try:
            positions = self._pos_service.get_open_positions()
            if len(positions) <= self._cfg.max_open_positions:
                return
            logger.info("[RECONCILE] ?? %d > %d, ????",
                        len(positions), self._cfg.max_open_positions)
            from datetime import datetime
            now_ts = time.time()
            trades_map = {t["symbol"]: t for t in ts.load_all() if t.get("status") == "OPEN"}
            candidates = []
            for p in positions:
                sym = p["symbol"]
                entry = trades_map.get(sym, {}).get("entry_price", 0) or float(p.get("entry_price", 0) or 0)
                mark = float(p.get("mark_price", 0) or 0)
                qty = abs(float(p.get("position_amt", 0) or 0))
                if qty < 0.001:
                    continue
                notional = qty * mark
                pnl_pct = p["unrealized_pnl"] / notional if notional > 0 else 0
                ot = trades_map.get(sym, {}).get("open_time", "")
                hold_h = 0
                if ot:
                    try:
                        hold_h = (now_ts - datetime.strptime(ot, "%Y-%m-%d %H:%M:%S").timestamp()) / 3600
                    except:
                        pass
                candidates.append((sym, pnl_pct, hold_h, p))
            if not candidates:
                return
            # ???pnl?????????????
            candidates.sort(key=lambda x: (x[1], -x[2]))
            victim_sym = candidates[0][0]
            victim_pos = candidates[0][3]
            logger.info("[RECONCILE] ?? %s pnl=%.2f%% hold=%.1fh",
                        victim_sym, candidates[0][1] * 100, candidates[0][2])
            self._exch.close_position_full(victim_sym)
            trade_entry = trades_map.get(victim_sym)
            if trade_entry:
                ts.close_trade(trade_entry["id"], realized_pnl=None, close_price=None,
                               close_reason=CloseReason.SYNC)
                dedup_service.set_status(victim_sym, "CLOSED")
            logger.info("[RECONCILE] %s ????????", victim_sym)
        except Exception as exc:
            logger.warning("[RECONCILE] ????: %s", exc)
        finally:
            self._reconciling = False

    async def _check(self):
        if not self._recovery_complete:
            return
        if self._checking:
            return
        self._checking = True
        try:
            def _fetch():
                return self._pos_service.get_open_positions()
            positions = await self._exch_service.run(
                _fetch, timeout=self._exch_service.TIMEOUTS["position"])
        except Exception as exc:
            logger.warning("Fetch positions failed: " + str(exc))
            return
        finally:
            self._checking = False

        trades = [t for t in ts.load_all() if t.get("status") == "OPEN"]
        trade_map = {t["symbol"]: t for t in trades}

        for pos in positions:
            symbol = pos.get("symbol", "")
            cur_qty = abs(float(pos.get("position_amt", 0) or 0))
            mark = float(pos.get("mark_price", 0) or 0)
            if abs(cur_qty) < 0.001 or mark <= 0:
                continue
            trade = trade_map.get(symbol)
            if not trade:
                continue
            entry = trade.get("entry_price", 0) or float(pos.get("entry_price", 0) or 0)
            if entry <= 0:
                continue

            current_profit = (mark - entry) / entry

            # ?? 1. ????????? ??
            stage = self._sl_stage.get(symbol, 0)
            if current_profit >= 0.06 and stage < 1:
                new_sl = entry * 1.002
                await self._update_sl(symbol, abs(cur_qty), new_sl, current_profit)
                self._sl_stage[symbol] = 1
                logger.info("[BREAK-EVEN] %s profit+%.1f%% -> SL at breakeven+0.2%%",
                            symbol, current_profit * 100)

            # ?? 2. Trailing ???????? ??
            if current_profit >= self._cfg.trailing_trigger_pct:
                changed, inc = self._update_peak_price(symbol, mark)

                trail_sl = self._compute_trailing_sl(symbol)
                if trail_sl and trail_sl > 0:
                    breakeven_sl = entry * 1.002 if self._sl_stage.get(symbol, 0) >= 1 else 0
                    current = self._current_sl.get(symbol, 0)
                    effective_sl = max(current, breakeven_sl, trail_sl)

                    should_update = False
                    if current <= 0:
                        should_update = True
                    elif effective_sl > current * (1.0 + self._cfg.trailing_update_threshold) + EPS:
                        should_update = True

                    if should_update:
                        await self._update_sl(symbol, abs(cur_qty), effective_sl, current_profit)
                        self._current_sl[symbol] = effective_sl
                    else:
                        logger.debug(
                            "[TRAIL SKIP] %s NewSL=%.8f CurrentSL=%.8f Diff=%.2f%% < Threshold=%.1f%%",
                            symbol, effective_sl, current,
                            (effective_sl / current - 1) * 100 if current > 0 else 0,
                            self._cfg.trailing_update_threshold * 100,
                        )

                if changed:
                    self._try_flush_peak_state(inc)

            # ?? 3. ????? ??
            trail_sl = self._compute_trailing_sl(symbol)
            if trail_sl and trail_sl > 0 and mark < trail_sl:
                cnt = self._exit_pending.get(symbol, 0) + 1
                self._exit_pending[symbol] = cnt
                if cnt >= 2:
                    try:
                        self._exch.close_position_full(symbol)
                        ts.close_trade(trade["id"], realized_pnl=None, close_price=None,
                                       close_reason=CloseReason.SYNC)
                        dedup_service.set_status(symbol, "CLOSED")
                        logger.info("[RECOVERY EXIT] %s Peak=%.8f TrailSL=%.8f Mark=%.8f Drawdown=%.1f%%",
                                    symbol, self._peak_prices.get(symbol, 0),
                                    trail_sl, mark,
                                    (1 - mark / self._peak_prices.get(symbol, 1)) * 100)
                        el.write("Trailing Exit", symbol,
                                 "Peak=%.4f TrailSL=%.4f Drawdown=%.1f%%" % (
                                     self._peak_prices.get(symbol, 0), trail_sl,
                                     (1 - mark / self._peak_prices.get(symbol, 1)) * 100))
                    except Exception as e:
                        logger.warning("[EXIT] %s ????: %s", symbol, e)
            else:
                self._exit_pending.pop(symbol, None)

        # ?? ?????????????? ?????????????
        cur = len(positions)
        if cur != self._last_health_count:
            logger.info("[HEALTH] ????: %d/%d", cur, self._cfg.max_open_positions)
            self._last_health_count = cur

        now_t = time.time()
        pos_by_sym = {p["symbol"]: p for p in positions}

        for t in trades:
            sym = t.get("symbol", "")
            if not sym:
                continue
            ot = t.get("open_time", "")
            if not ot:
                continue
            try:
                hold_h = (now_t - datetime.strptime(ot, "%Y-%m-%d %H:%M:%S").timestamp()) / 3600
            except:
                continue

            p = pos_by_sym.get(sym)
            if not p:
                continue
            notional = abs(p["position_amt"]) * p["mark_price"]
            if notional < 1:
                continue
            pnl_pct = p["unrealized_pnl"] / notional

            # ???????
            if pnl_pct >= 0:
                continue

            reason = None
            if hold_h >= self._cfg.health_timeout_loss_hours and pnl_pct <= self._cfg.health_timeout_loss_pct:
                reason = CloseReason.TIMEOUT_LOSS
            elif hold_h >= self._cfg.health_timeout_hours:
                reason = CloseReason.TIMEOUT

            if not reason:
                continue
            try:
                self._exch.close_position_full(sym)
                ts.close_trade(t["id"], realized_pnl=None, close_price=None, close_reason=reason)
                dedup_service.set_status(sym, "CLOSED")
                logger.info("[HEALTH] %s: %s ??? (%.1fh, %.2f%%)",
                            reason, sym, hold_h, pnl_pct * 100)
                el.write("????", sym, "%s %.1fh %.2f%%%%" % (reason, hold_h, pnl_pct * 100))
            except Exception as e:
                logger.warning("[HEALTH] %s ??????????: %s", sym, e)

        if self._pos_service:
            try:
                self._pos_service.sync_positions()
            except Exception as exc:
                logger.warning("sync_positions failed: " + str(exc))

    # ?? ???? ?????????????????????????????????

    async def _update_sl(self, symbol, qty, new_sl, pnl_pct):
        try:
            current = self._current_sl.get(symbol, 0)
            if new_sl <= current + EPS:
                return

            await self._exch_service.cancel_all_stop_loss(symbol)
            q = float(await self._exch_service.amount_to_precision(symbol, qty))
            p = self._round_price(symbol, new_sl)
            oid = await self._exch_service.place_stop_loss_order(symbol, q, p)
            if oid:
                self._current_sl[symbol] = new_sl
                logger.info("[TRAIL UPDATE] %s Peak=%.8f NewSL=%.8f Profit=%.1f%%",
                            symbol, self._peak_prices.get(symbol, 0), new_sl, pnl_pct * 100)
        except Exception as exc:
            logger.error("Update SL failed " + symbol + ": " + str(exc))

    def _round_price(self, symbol, price):
        try:
            return float(self._exch._exch.price_to_precision(symbol, price))
        except:
            return round(price, 4)
