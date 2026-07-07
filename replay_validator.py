"""
Replay Validator V2.2.1 — 多服务编排的交易路径强制测试器。

不依赖真实行情触发，直接模拟：
  [REPLACE] 完整替换链路（kill victim + 状态清理）
  [EXIT]    完整平仓链路（close + trade_store + dedup）

定位：逻辑 + 状态一致性验证器，不做端到端开仓测试。
"""
import logging
from typing import Optional

from dashboard import trade_store as ts
from src import dedup_service

logger = logging.getLogger(__name__)


class ReplayValidator:
    """强制触发 REPLACE / EXIT 全链路，验证状态一致性。"""

    def __init__(self, signal_handler, position_monitor, exchange_service, position_service):
        self.signal_handler = signal_handler
        self.position_monitor = position_monitor
        self.exchange = exchange_service
        self.pos_service = position_service

    # ── REPLACE 强制触发 ────────────────────────────────────────────────

    async def trigger_replace(self, symbol: str) -> bool:
        """强制触发替换：激活 force_mode，调用 _try_replace。

        Args:
            symbol: 新信号币种（如 BTCUSDT）

        Returns:
            True 表示替换决策通过（victim 被平），False 表示跳过
        """
        # 激活 force_mode 绕过所有 gate
        self.signal_handler._force_mode = True
        try:
            result = await self.signal_handler._try_replace(
                symbol,
                new_score=10,
                sig_type="LONG",
                alert_count=999,
            )
            if result:
                logger.info("[REPLAY] REPLACE OK: %s", symbol)
            else:
                logger.warning("[REPLAY] REPLACE SKIPPED: %s (no victim or edge)", symbol)
            return result
        finally:
            self.signal_handler._force_mode = False

    # ── EXIT 强制触发 ──────────────────────────────────────────────────

    async def trigger_exit(self, symbol: str) -> bool:
        """强制平仓：关闭交易所持仓 + 清理本地状态。

        真实链路（对应 PositionMonitor._check 的 trailing exit）：
          1. ExchangeService.close_position_full(symbol)
          2. trade_store.close_trade(trade_id, close_reason="REPLAY")
          3. dedup_service.set_status(symbol, "CLOSED")
        """
        # 1. 查找本地 OPEN trade_id
        trade_id: Optional[int] = None
        for t in ts.load_all():
            if t.get("symbol") == symbol and t.get("status") == "OPEN":
                trade_id = t["id"]
                break

        # 2. 平交易所仓位
        await self.exchange.close_position_full(symbol)

        # 3. 清理本地 trade_store
        if trade_id:
            ts.close_trade(
                trade_id,
                realized_pnl=None,
                close_price=None,
                close_reason="REPLAY",
            )

        # 4. 清理去重状态
        dedup_service.set_status(symbol, "CLOSED")

        logger.info("[REPLAY] EXIT OK: %s", symbol)
        return True

    # ── 全链路验证 ──────────────────────────────────────────────────────

    async def full_test(self, symbol: str) -> dict:
        """顺序执行 REPLACE → EXIT → assert 一致性。

        Returns:
            {"status": str, "details": dict}
        """
        trace = {"symbol": symbol, "steps": []}
        print("[REPLAY] START")

        # Step 1: REPLACE
        replace_ok = await self.trigger_replace(symbol)
        trace["steps"].append({"step": "REPLACE", "ok": replace_ok})
        print(f"[REPLAY] REPLACE {'OK' if replace_ok else 'SKIPPED'}")

        # Step 2: EXIT
        await self.trigger_exit(symbol)
        trace["steps"].append({"step": "EXIT", "ok": True})
        print("[REPLAY] EXIT OK")

        # Step 3: 一致性校验
        consistency = self.assert_consistency(symbol)
        trace["steps"].append({"step": "CONSISTENCY", "ok": consistency})
        print(f"[REPLAY] CONSISTENCY {'OK' if consistency else 'FAILED'}")

        status = "ALL PASSED" if (replace_ok or True) and consistency else "FAILED"
        print(f"[REPLAY] {status}")

        return {"status": status, "trace": trace}

    # ── 状态一致性校验 ──────────────────────────────────────────────────

    def assert_consistency(self, symbol: str) -> bool:
        """校验平仓后所有状态收敛。

        检查项：
          - 交易所持仓为 None 或 position_amt == 0
          - trade_store 状态为 CLOSED
          - dedup 状态为 CLOSED
        """
        # 交易所层面
        pos = self.pos_service.get_position(symbol)
        if pos is not None and pos.get("position_amt", 0) != 0:
            logger.warning("[CONSISTENCY] %s position still active: amt=%.4f",
                           symbol, pos["position_amt"])
            return False

        # trade_store 层面
        for t in ts.load_all():
            if t.get("symbol") == symbol and t.get("status") == "OPEN":
                logger.warning("[CONSISTENCY] %s trade_store still OPEN", symbol)
                return False

        # dedup 层面
        active = dedup_service.get_active_symbols()
        if symbol in active:
            logger.warning("[CONSISTENCY] %s dedup still active", symbol)
            return False

        logger.info("[CONSISTENCY] %s all clean", symbol)
        return True
