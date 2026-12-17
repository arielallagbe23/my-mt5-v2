"""
buy_1.py — Sous-cas Achat 1 : l'open de la bougie qui vient de s'ouvrir est
en dessous (ou à) la borne basse de la golden zone. Le routeur
(scenarios.py) a déjà vérifié cette position avant d'appeler cette
fonction — elle ne fait que construire l'ordre.
"""

from config import PRICE_SYMBOL
from rrp_guard import guard_rrp
from scenario_shared import (
    apply_manual_entry,
    apply_manual_override,
    compute_lot_size,
    fibo_price,
    resolve_risk_amount,
)


def evaluate_buy_1(task, candle, account_size):
    """Entrée = "prix support/résistance intéressant" saisi à la main sur la
    tâche (PAS calculé depuis la golden zone, contrairement à Buy 2/3/4),
    sauf si "Point d'entrée" (task["manualEntry"]) est renseigné — il prend
    alors le dessus, comme pour SL/TP.
    SL = niveau -0,05% du Fibo 1, TP = niveau 58,8% du Fibo 1 — mêmes niveaux
    numériques que Sell 1, mais qui donnent un SL en dessous et un TP au
    dessus grâce à la saisie non-inversée du Fibo 1 pour un achat.
    """
    fibo100 = task["fibo100"]
    fibo0 = task["fibo0"]

    sl = fibo_price(fibo100, fibo0, -0.05)  # niveau -0,05% du Fibo 1 -> stop loss
    tp = fibo_price(fibo100, fibo0, 0.588)  # niveau 58,8% du Fibo 1 -> take profit
    sl, tp = apply_manual_override(task, sl, tp)
    entry_price = apply_manual_entry(task, task["supportPrice"])

    # --- Garde-fou de sécurité : un Buy Limit n'a de sens que si SL < Entrée < TP. ---
    if not (sl < entry_price < tp):
        return {
            "matched": False,
            "reason": f"Ordre incohérent (SL {sl} / Entrée {entry_price} / TP {tp})",
        }

    rrp_rejection = guard_rrp(entry_price, sl, tp, symbol=task.get("symbol") or PRICE_SYMBOL)
    if rrp_rejection:
        return rrp_rejection

    risk_amount = resolve_risk_amount(task, account_size)
    lot = compute_lot_size(risk_amount, entry_price, sl, candle["lot_rate"])

    return {
        "matched": True,
        "orderType": "Buy Limit",
        "entry": entry_price,
        "sl": sl,
        "tp": tp,
        "lot": lot,
    }
