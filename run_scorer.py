#!/usr/bin/env python3
"""独立评分工具 - 读取YSS信号, 输出评分结果, 不干预任何交易

用法:
    venv/bin/python3 run_scorer.py                  # 读取 signals.json 做基本评分
    venv/bin/python3 run_scorer.py --full SYMBOL    # 对特定币种做完整分析+评分
"""
import json, os, sys, logging
from datetime import datetime

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("scorer")

os.chdir(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ".")

from src.scorer import evaluate_signal
from config.settings import Config
from src.exchange import ExchangeClient
from core.exchange_service import ExchangeService
from src.analyzer import TechnicalAnalyzer


def load_signals(path="signals.json"):
    if not os.path.exists(path):
        logger.error("File not found: %s", path)
        return []
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, list) else []


def build_basic_analysis(signal: dict) -> dict:
    price = signal.get("price", 0) or 0
    sym = signal.get("symbol", "").replace("USDT", "")
    return {
        "_symbol": sym,
        "ema_spread_pct": 0,
        "adx": 0,
        "vol_ratio": 0,
        "regime": "RANGING",
        "regime_strength": "LOW",
        "atr_pct": 0,
        "atr_ratio": 0,
        "entry_zone": "poor",
        "trend": "SIDEWAYS",
        "current_price": price,
    }


def score_signals(signals: list) -> list:
    results = []
    for s in signals:
        sym = s.get("symbol", "?")
        ac = int(s.get("alert_count", 0) or 0)
        ys = int(s.get("score", 75) or 75)
        analysis = build_basic_analysis(s)
        sr = evaluate_signal(analysis, ac, ys, log_detail=False)
        results.append({
            "symbol": sym, "price": s.get("price", 0),
            "alert_count": ac, "yss_score": ys,
            "score": sr["score"], "action": sr["action"],
            "risk_multiplier": sr["risk_multiplier"], "vol_mode": sr["vol_mode"],
        })
    return results


def full_analysis(symbol: str):
    """对单个币种做完整技术分析+评分"""
    cfg = Config()
    ec = ExchangeClient(cfg)
    es = ExchangeService(ec)
    ta = TechnicalAnalyzer(es)
    
    import asyncio
    async def _run():
        analysis = await ta.analyze(symbol, cfg)
        if analysis.get("error"):
            print(f"分析失败: {analysis['error']}")
            return
        
        ac = 5  # 假设报警次数
        sr = evaluate_signal(analysis, ac, log_detail=True)
        print(f"\n{'='*60}")
        print(f"  完整分析结果: {symbol}")
        print(f"{'='*60}")
        for k, v in analysis.items():
            if k not in ("tp_levels",) and not k.startswith("_"):
                print(f"  {k}: {v}")
        print(f"{'='*60}")
        print(f"  评分: {sr['score']}/100  |  决策: {sr['action']}  |  乘数: {sr['risk_multiplier']}x  |  成交量模式: {sr['vol_mode']}")
        print(f"{'='*60}\n")
    
    asyncio.run(_run())


def print_table(results: list, top_n: int = 30):
    if not results:
        print("No signals")
        return
    sorted_r = sorted(results, key=lambda r: r["score"], reverse=True)
    actions = {}
    for r in sorted_r:
        actions[r["action"]] = actions.get(r["action"], 0) + 1
    print(f"\n{'='*80}")
    print(f"  评分系统输出 (独立模式, 无实盘K线)")
    print(f"  时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"  信号: {len(results)}  |  分布: {', '.join(f'{k}={v}' for k,v in sorted(actions.items()))}")
    print(f"{'='*80}")
    print(f"{'Symbol':<16} {'Score':>5} {'Action':<16} {'Mult':>4} {'Alert#':>4} {'YSS':>4} {'Price':>12}")
    print(f"{'-'*80}")
    for r in sorted_r[:top_n]:
        print(f"{r['symbol']:<16} {r['score']:>5} {r['action']:<16} {r['risk_multiplier']:>4.1f} {r['alert_count']:>4} {r['yss_score']:>4} {r['price']:>12.6f}")
    print(f"{'='*80}")
    print(f"  (前{min(top_n, len(sorted_r))}/{len(sorted_r)})  LOG ONLY  |  --full SYMBOL 获取实盘评分")



def audit_exits():
    """Execution Path Auditor: 统计每笔平仓的退出方式和盈亏"""
    from collections import Counter
    from dashboard import trade_store as ts
    import json
    
    trades = [t for t in ts.load_all() if t.get("status") == "CLOSED"]
    if not trades:
        print("No closed trades found")
        return
    
    reasons = Counter()
    pnl_by_reason = {}
    by_symbol = {}
    
    for t in trades:
        r = t.get("close_reason", "UNKNOWN")
        p = t.get("realized_pnl", 0) or 0
        sym = t.get("symbol", "??")
        reasons[r] += 1
        pnl_by_reason[r] = pnl_by_reason.get(r, 0) + p
        if sym not in by_symbol: by_symbol[sym] = []
        by_symbol[sym].append(r)
    
    total_pnl = sum(t.get("realized_pnl", 0) or 0 for t in trades)
    
    print(f"\n{'='*60}")
    print(f"  Execution Path Auditor")
    print(f"  Closed trades: {len(trades)} | Total PnL: {total_pnl:+.2f} USDT")
    print(f"{'='*60}")
    print(f"{'Exit Path':<20} {'Count':>6} {'%':>6} {'PnL':>10}")
    print(f"{'-'*60}")
    for r, c in reasons.most_common():
        p = pnl_by_reason.get(r, 0)
        print(f"{r:<20} {c:>6} {c/len(trades)*100:>5.1f}% {p:>+10.2f}")
    print(f"{'='*60}")
    
    # By symbol (top loss leaders)
    loss_symbols = [(s, sum(1 for r in rs if r == "SL_HIT"), sum(1 for r in rs if r == "TIMEOUT"), 
                     sum(1 for r in rs if r == "TIMEOUT_LOSS"), len(rs)) 
                    for s, rs in by_symbol.items()]
    loss_symbols.sort(key=lambda x: x[4], reverse=True)
    
    print(f"""\n{'='*60}
  Per-Symbol Exit Profile (top 10)
{'='*60}
{'Symbol':<16} {'Total':>5} {'SL':>5} {'Timeout':>8} {'TimeLoss':>8}
{'-'*60}""")
    for s, sl, to, tloss, total in loss_symbols[:10]:
        print(f"{s:<16} {total:>5} {sl:>5} {to:>8} {tloss:>8}")
    print(f"{'='*60}\n")

def main():
    import argparse
    parser = argparse.ArgumentParser(description="Signal Scorer (Independent)")
    parser.add_argument("--full", type=str, help="Full analysis for a symbol (e.g. BTCUSDT)")
    parser.add_argument("--recent", type=int, nargs="?", const=9, help="Score most recent N open trades"),
    parser.add_argument("--audit", action="store_true", help="Execution path audit"),
    parser.add_argument("--top", type=int, default=30, help="Show top N results")
    args = parser.parse_args()
    

    if args.recent:
        from dashboard import trade_store as ts
        from collections import Counter
        recent = [t for t in ts.load_all() if t.get("status") == "OPEN"][-args.recent:]
        if not recent:
            print("No open trades found")
            return
        print(f"\nScoring {len(recent)} recent open trades...\n")
        results = []
        for t in recent:
            sym = t.get("symbol", "")
            print(f"  Analyzing {sym}...", end=" ")
            try:
                full_analysis(sym)
                results.append(sym)
            except Exception as e:
                print(f"FAILED: {e}")
        print(f"\nDone: {len(results)}/{len(recent)} symbols analyzed")
        return

    if args.audit:
        audit_exits()
        return

    if args.full:
        full_analysis(args.full.upper())
        return
    
    signals = load_signals()
    if not signals:
        print("No signals found")
        return
    
    results = score_signals(signals)
    output = {"time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "total": len(results), "signals": results}
    with open("scores.json", "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    print_table(results, args.top)


if __name__ == "__main__":
    main()
