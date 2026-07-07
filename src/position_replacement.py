"""??????? ?? ??????????????????????

???
  - ???????victim?
  - ???????edge?
  - ????/????
  - Shadow Mode ??
"""
import json
import logging
import os as _os
import time
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)


class PositionReplacementManager:
    """????????"""

    def __init__(self, config):
        self._cfg = config
        self._state_path = Path(__file__).resolve().parent.parent / "data" / "replacement_state.json"
        self._stats_path = Path(__file__).resolve().parent.parent / "data" / "replacement_stats.json"
        self._state = self._load_state()
        self._stats = self._load_stats()

    # ?? ???? ??????????????????????????????????

    def find_victim(self, positions: list, trades: list) -> tuple:
        """???????????
        
        Args:
            positions: Binance PositionRisk ??
            trades: trades.json ? OPEN ????
        
        Returns:
            (victim_dict, priority, reason) ? (None, 0, "")
        """
        if not positions or not trades:
            return None, 0, ""

        trade_map = {t["symbol"]: t for t in trades}
        now_ts = time.time()
        candidates = []

        for p in positions:
            sym = p.get("symbol", "")
            qty = abs(float(p.get("position_amt", 0) or 0))
            if qty < 0.001:
                continue
            mark = float(p.get("mark_price", 0) or 0)
            notional = qty * mark
            if notional < 1:
                continue
            pnl_pct = p["unrealized_pnl"] / notional if notional > 0 else 0

            # ???????????
            t = trade_map.get(sym, {})
            entry_score = t.get("entry_score", 0)
            ot = t.get("open_time", "")
            hold_h = 0
            if ot:
                try:
                    hold_h = (now_ts - datetime.strptime(ot, "%Y-%m-%d %H:%M:%S").timestamp()) / 3600
                except:
                    pass

            # ????
            hold_min = hold_h * 60
            if hold_min < self._cfg.min_position_age_minutes:
                continue
            if pnl_pct >= self._cfg.trailing_trigger_pct:
                continue

            # ???
            if pnl_pct <= -0.02:
                priority = 100
                reason = "loss"
            elif hold_h >= 12 and pnl_pct < 0.02:
                priority = 80
                reason = "timeout12h"
            elif hold_h >= 24 and pnl_pct < 0.05:
                priority = 60
                reason = "timeout24h"
            elif hold_h >= 3 and pnl_pct < 0.01:
                priority = 40
                reason = "light"
            else:
                priority = 0
                reason = ""

            if priority > 0:
                candidates.append((priority, reason, sym, pnl_pct, hold_h, entry_score, p))

        if not candidates:
            return None, 0, ""

        # ????????
        candidates.sort(key=lambda x: -x[0])
        best = candidates[0]
        return best[6], best[0], best[1]  # (pos_dict, priority, reason)

    def should_replace(self, new_score: float, victim_entry_score: float) -> tuple:
        """?????????
        
        Returns:
            (should_replace_bool, edge)
        """
        edge = new_score - victim_entry_score
        if edge >= self._cfg.replace_threshold:
            return True, edge
        return False, edge

    def check_cooldown(self) -> bool:
        """??????????"""
        last = self._state.get("last_replace_time", 0)
        elapsed = time.time() - last
        cooldown = self._cfg.replace_cooldown_minutes * 60
        return elapsed >= cooldown

    def check_daily_limit(self) -> tuple:
        """?????????
        
        Returns:
            (can_replace_bool, today_count)
        """
        today = datetime.now().strftime("%Y-%m-%d")
        if self._state.get("replace_count_date") != today:
            self._state["replace_count_date"] = today
            self._state["replace_count_today"] = 0
        limit = self._cfg.max_replacements_per_day
        return self._state["replace_count_today"] < limit, self._state["replace_count_today"]

    def record_replacement(self) -> None:
        """???????"""
        self._state["last_replace_time"] = time.time()
        self._state["replace_count_date"] = datetime.now().strftime("%Y-%m-%d")
        self._state["replace_count_today"] = self._state.get("replace_count_today", 0) + 1
        self._save_state()

    def record_would_replace(self, new_sym: str, new_score: int,
                              victim_sym: str, victim_score: int,
                              edge: int, priority: int, reason: str) -> None:
        """Shadow Mode: ???? WouldReplace ???"""
        self._stats["date"] = datetime.now().strftime("%Y-%m-%d")
        self._stats["would_replace"] = self._stats.get("would_replace", 0) + 1
        self._stats["reason_counter"] = self._stats.get("reason_counter", {})
        self._stats["reason_counter"][reason] = self._stats["reason_counter"].get(reason, 0) + 1
        # Edge ??
        dist = self._stats.get("edge_distribution", {})
        if edge < 5:
            dist["<5"] = dist.get("<5", 0) + 1
        elif edge < 10:
            dist["5-10"] = dist.get("5-10", 0) + 1
        elif edge < 20:
            dist["10-20"] = dist.get("10-20", 0) + 1
        else:
            dist[">20"] = dist.get(">20", 0) + 1
        self._stats["edge_distribution"] = dist
        self._save_stats()

    def record_skip_replace(self, reason: str) -> None:
        """Shadow Mode: ???? SkipReplace ???"""
        self._stats["skip_replace"] = self._stats.get("skip_replace", 0) + 1
        self._stats["skip_reason"] = reason
        self._save_stats()

    # ?? ?????? ?????????????????????????????

    def _load_state(self) -> dict:
        path = self._state_path
        if not path.exists():
            return {"last_replace_time": 0, "replace_count_date": "", "replace_count_today": 0}
        try:
            with open(str(path), "r", encoding="utf-8") as f:
                return json.load(f)
        except:
            return {}

    def _save_state(self) -> None:
        path = self._state_path
        try:
            _os.makedirs(str(path.parent), exist_ok=True)
            with open(str(path), "w", encoding="utf-8") as f:
                json.dump(self._state, f, ensure_ascii=False, indent=2)
        except Exception as exc:
            logger.warning("[REPLACE] ??????: %s", exc)

    def _load_stats(self) -> dict:
        path = self._stats_path
        if not path.exists():
            return {}
        try:
            with open(str(path), "r", encoding="utf-8") as f:
                return json.load(f)
        except:
            return {}

    def _save_stats(self) -> None:
        path = self._stats_path
        try:
            _os.makedirs(str(path.parent), exist_ok=True)
            with open(str(path), "w", encoding="utf-8") as f:
                json.dump(self._stats, f, ensure_ascii=False, indent=2)
        except Exception as exc:
            logger.warning("[REPLACE] ??????: %s", exc)
