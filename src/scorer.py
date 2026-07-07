import logging
logger = logging.getLogger(__name__)

def evaluate_signal(analysis, alert_count, yss_score=75, log_detail=True):
    ema = analysis.get("ema_spread_pct", 0) or 0
    adx = analysis.get("adx", 0) or 0
    if ema < 0.5: ts = 5
    elif ema < 3: ts = 20
    elif ema < 8: ts = 30
    elif ema < 15: ts = 20
    else: ts = 10
    if 20 <= adx <= 45: ab = 0
    elif 15 <= adx < 20 or 45 < adx <= 55: ab = -3
    else: ab = -6
    trend_score = max(0, ts + ab)
    vol = analysis.get("vol_ratio", 0) or 0
    vol_score = min(vol / 1.5, 1.5) * 20
    reg = analysis.get("regime", "RANGING")
    st = analysis.get("regime_strength", "LOW")
    rm = {"TRENDING": 15, "RANGING": 10, "CHOP": 5}
    sm = {"HIGH": 5, "MED": 3, "LOW": 0}
    reg_score = rm.get(reg, 5) + sm.get(st, 0)
    ap = analysis.get("atr_pct", 0) or 0
    ar = analysis.get("atr_ratio", 0) or 0
    if ap < 0.3: ac = 2
    elif ap < 1: ac = 5
    elif ap < 5: ac = 8
    elif ap < 10: ac = 5
    else: ac = 2
    if 0.5 <= ar <= 1.5: a_bonus = 2
    elif ar > 0: a_bonus = 0
    else: a_bonus = -1
    atr_score = max(0, ac + a_bonus)
    alert_score = min(30 + (alert_count - 1) * 8, 80) * 0.1
    ez = analysis.get("entry_zone", "poor")
    em = {"good": 10, "medium": 6, "poor": 3}
    entry_score = em.get(ez, 3)
    total = max(0, min(100, round(trend_score + vol_score + reg_score + atr_score + alert_score + entry_score)))
    if total >= 80: action, mul, vm = "EXECUTE_FULL", 1.2, "relaxed"
    elif total >= 60: action, mul, vm = "EXECUTE_NORMAL", 1.0, "normal"
    elif total >= 40: action, mul, vm = "REDUCE", 0.5, "normal"
    else: action, mul, vm = "SKIP", 0.0, "strict"
    if log_detail:
        sym = analysis.get("_symbol", "") or ""
        logger.info("[SCORE] %-12s total=%3d action=%-15s trend=%-5.1f vol=%-5.1f regime=%d atr=%d alert=%-4.1f entry=%d | ema=%.1f%% adx=%.1f vol_r=%.2f alert#=%d",
            sym, total, action, trend_score, vol_score, reg_score, atr_score, alert_score, entry_score,
            ema, adx, vol, alert_count)
    return {"score": total, "action": action, "risk_multiplier": mul, "vol_mode": vm}