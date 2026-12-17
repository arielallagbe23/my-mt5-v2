"""
scenario_shared.py — Fonctions pures utilisées par tous les scénarios (taille
de position, interpolation Fibonacci). Aucune fonction ici ne touche à MT5 ou
Firestore, ce qui les rend faciles à tester isolément.
"""

from config import CONTRACT_SIZE, FEE_BUFFER, PRICE_SYMBOL
from rrp_guard import guard_rrp


def compute_lot_size(risk_amount, entry_price, sl_price, current_price):
    """Calcule la taille de position (en lots) pour risquer exactement `risk_amount`
    (dans la devise du compte) si le prix va de `entry_price` jusqu'à `sl_price`.

    `current_price` doit être un taux de conversion JPY -> devise du compte
    (USD), PAS forcément le prix de la paire tradée : pour USDJPY les deux
    sont la même chose par construction, mais pour une autre paire cotée en
    JPY (EURJPY, GBPJPY...) c'est le taux USDJPY qui doit être passé ici — le
    taux de la paire elle-même donnerait une perte en EUR/GBP, pas en USD.
    Voir tasks.py (candle["lot_rate"]) et mirror_follower.py
    (compute_follower_lot_by_strategy) pour où cette conversion est choisie.

    Port direct de l'ancien src/lib/scenarios/shared.js computeLotSize (supprimé —
    ce fichier est maintenant la seule implémentation vivante, à garder cohérente
    si la formule change un jour).

    Formule, en 3 étapes :
      1. `distance` = écart de prix entre l'entrée et le SL (toujours positif, peu
         importe le sens achat/vente).
      2. `risk_per_lot` = perte en devise du compte SI on tradait 1 lot entier et que
         le prix touchait le SL. Pour une paire cotée en JPY (comme USDJPY) avec un
         compte en USD :
           perte_JPY = distance × CONTRACT_SIZE
           perte_USD = perte_JPY ÷ current_price   (conversion JPY → USD au cours actuel)
         D'où : risk_per_lot = (distance × CONTRACT_SIZE) / current_price
      3. `lots` = combien de lots pour que la perte totale (si le SL est touché) égale
         exactement `risk_amount` : lots = risk_amount / risk_per_lot
         On réduit ensuite de 5% (FEE_BUFFER) pour ne pas dépasser le risque prévu une
         fois les commissions et le spread pris en compte.

    Le résultat est arrondi au centième de lot, avec un plancher de 0,01 (taille
    minimale tradable) — même si ça peut faire dépasser légèrement le risque visé sur
    de très petits comptes, c'est un choix assumé (voir mémoire risk-sizing-strategy).

    Retourne None si une donnée manque (risk_amount/distance/current_price nul ou 0).
    """
    distance = abs(entry_price - sl_price)
    if not risk_amount or not distance or not current_price:
        return None

    risk_per_lot = (distance * CONTRACT_SIZE) / current_price
    if not risk_per_lot:
        return None

    lots = (risk_amount / risk_per_lot) * (1 - FEE_BUFFER)
    return max(0.01, round(lots, 2))


def invert_lot_size(lot, entry_price, sl_price, current_price):
    """Inverse de compute_lot_size : combien un lot déjà posé risque
    actuellement (en devise du compte), à distance(entry, sl) et prix
    courant donnés. Sert à retrouver le risque alloué à un ordre existant
    sans avoir besoin de connaître son risk% d'origine (ni le prix live au
    moment du placement, perdu depuis) — voir _handle_adjust_order_request
    (on_demand.py) : on utilise le MÊME current_price des deux côtés
    (inversion puis recalcul), donc le buffer et la conversion de devise
    s'annulent correctement, peu importe le prix live réel au moment du
    placement d'origine.

    Retourne None si une donnée manque (lot/distance/current_price nul ou 0).
    """
    distance = abs(entry_price - sl_price)
    if not lot or not distance or not current_price:
        return None

    risk_per_lot = (distance * CONTRACT_SIZE) / current_price
    return (lot / (1 - FEE_BUFFER)) * risk_per_lot


# Port direct de src/lib/riskTiers.js (RISK_STRATEGY_PRESETS, computeGrowthPercent,
# computeAutoRisk) — à garder cohérent si les paliers changent un jour côté app.
# Utilisé par mirror_follower.py pour que chaque suppléant recalcule son propre
# lot selon SA stratégie de risque (account_settings/{vpsId}.riskStrategy),
# plutôt qu'un simple prorata sur la taille de compte par rapport au principal.
RISK_STRATEGY_PRESETS = {
    "strategy-1": {"tiers": [], "cap_risk": 0.5},
    "strategy-2": {
        "tiers": [{"threshold": 3.05, "risk": 0.5}, {"threshold": 7.05, "risk": 1}],
        "cap_risk": 2,
    },
    "strategy-3": {
        "tiers": [
            {"threshold": 2.05, "risk": 0.5},
            {"threshold": 3.05, "risk": 1},
            {"threshold": 4.05, "risk": 2},
        ],
        "cap_risk": 3,
    },
    "strategy-4": {"tiers": [{"threshold": 1.05, "risk": 0.5}], "cap_risk": 1},
    "strategy-5": {"tiers": [], "cap_risk": 1},
    "strategy-6": {"tiers": [], "cap_risk": 2},
}


def compute_growth_percent(equity, account_size):
    """Croissance de l'équité live par rapport au capital de référence FIXE
    (account_size, jamais l'équité elle-même comme base — voir mémoire
    risk_sizing_strategy)."""
    if equity is None or not account_size:
        return None
    return ((equity - account_size) / account_size) * 100


def compute_auto_risk(growth_percent, tiers, cap_risk):
    """Même règle que computeAutoRisk (riskTiers.js) : paliers ascendants,
    chaque palier réclame la croissance <= son seuil, sauf le dernier avant
    le plafond qui est strict (<) — pile au seuil, c'est déjà le plafond."""
    if growth_percent is None:
        return None
    sorted_tiers = sorted(tiers or [], key=lambda t: t["threshold"])
    for i, tier in enumerate(sorted_tiers):
        is_last = i == len(sorted_tiers) - 1
        if is_last:
            if growth_percent < tier["threshold"]:
                return tier["risk"]
        elif growth_percent <= tier["threshold"]:
            return tier["risk"]
    return cap_risk


def fibo_price(hi, lo, level):
    """Prix correspondant à un niveau de retracement Fibonacci entre `lo` (0%) et
    `hi` (100%). Ex: level=0.236 -> prix à 23,6% en remontant de lo vers hi. Les
    niveaux hors [0, 1] (ex: -0.05, 1.0 utilisés ailleurs) sont valides aussi,
    c'est juste une interpolation (ou extrapolation) linéaire."""
    return lo + (hi - lo) * level


def golden_zone(fibo100, fibo0, fibo2_bound):
    """Golden zone (entre les niveaux 23,6% du Fibo 1 et du Fibo 2) + SL1/TP1,
    partagés par tous les scénarios basés sur la golden zone (Sell/Buy 2/3/4 —
    les scénarios "1" ont leur propre entrée/SL manuels).

    Fibo 2 : 100% = fibo0 (le 0% du Fibo 1), 0% = `fibo2_bound` — le **low** de
    la bougie de clôture pour un scénario de vente, le **high** pour un achat.

    Retourne (borne_basse, milieu, borne_haute, sl1, tp1). Ces mêmes niveaux
    numériques (0,236 / 0,8 / 0,588) donnent automatiquement le bon prix dans
    le bon sens pour l'achat comme pour la vente, grâce à la convention de
    saisie du Fibo 1 (inversée pour une vente, normale pour un achat).
    """
    fibo1_236 = fibo_price(fibo100, fibo0, 0.236)
    fibo2_236 = fibo_price(fibo0, fibo2_bound, 0.236)

    low = min(fibo1_236, fibo2_236)
    high = max(fibo1_236, fibo2_236)
    mid = (low + high) / 2

    sl1 = fibo_price(fibo0, fibo2_bound, 0.8)  # niveau 80% du Fibo 2
    tp1 = fibo_price(fibo100, fibo0, 0.588)  # niveau 58,8% du Fibo 1

    return low, mid, high, sl1, tp1


def apply_manual_override(task, sl, tp):
    """Le SL et/ou le TP calculés par le scénario auto-détecté peuvent être
    remplacés par une valeur fixée à la main sur la tâche (page Gestion
    tâche — boutons SL1/SL2/TP1/TP2 pour préremplir, ou saisie libre).
    L'entrée reste toujours celle du scénario ; seuls SL/TP changent, et
    uniquement ceux effectivement renseignés (task["manualSl"]/["manualTp"],
    None sinon)."""
    manual_sl = task.get("manualSl")
    manual_tp = task.get("manualTp")
    if isinstance(manual_sl, (int, float)):
        sl = manual_sl
    if isinstance(manual_tp, (int, float)):
        tp = manual_tp
    return sl, tp


def apply_manual_entry(task, entry_price):
    """Le point d'entrée calculé par le scénario auto-détecté (borne de la
    golden zone pour les scénarios 2/3/4, "prix support/résistance
    intéressant" pour les scénarios 1) peut être remplacé par une valeur
    fixée à la main sur la tâche (champ "Point d'entrée" — optionnel, sinon
    calculé automatiquement à l'exécution comme SL/TP). Même mécanique que
    apply_manual_override, appliquée à l'entrée plutôt qu'au SL/TP."""
    manual_entry = task.get("manualEntry")
    if isinstance(manual_entry, (int, float)):
        return manual_entry
    return entry_price


def resolve_risk_amount(task, account_size):
    """Montant réellement risqué sur cette tâche, en $ — deux façons de le
    saisir à la création, mutuellement exclusives (riskType) :
      - "amount" : task["riskAmount"] directement, un montant fixe choisi à
        la main (moins le FEE_BUFFER de compute_lot_size, comme le reste).
      - "percent" (par défaut, comportement historique) : task["risk"]% du
        capital de référence FIXE (account_size, jamais l'équité live —
        voir risk_sizing_strategy).
    Utilisée par Buy/Sell 1 (entrée manuelle) ET finish_buy_order/
    finish_sell_order (Buy/Sell 2/3/4) — un seul endroit pour cette
    décision, avant ce fix elle était dupliquée 4 fois."""
    if task.get("riskType") == "amount":
        return task.get("riskAmount")
    return (task["risk"] / 100) * account_size if account_size else None


def finish_sell_order(entry_price, sl, tp, lot_rate, task, account_size):
    """Vérifie l'ordre SL > Entrée > TP et le verrou RRP global (guard_rrp,
    rrp_guard.py), calcule le lot, et construit le résultat "matched".
    Partagé par Sell 2/3/4 (Sell 1 a sa propre logique d'entrée manuelle,
    donc son propre code équivalent).

    `lot_rate` : taux JPY->USD à utiliser pour compute_lot_size (voir son
    docstring) — PAS forcément le close de la paire tradée, voir
    candle["lot_rate"] dans tasks.py."""
    entry_price = apply_manual_entry(task, entry_price)
    sl, tp = apply_manual_override(task, sl, tp)
    if not (sl > entry_price > tp):
        return {
            "matched": False,
            "reason": f"Ordre incohérent (SL {sl} / Entrée {entry_price} / TP {tp})",
        }

    rrp_rejection = guard_rrp(entry_price, sl, tp, symbol=task.get("symbol") or PRICE_SYMBOL)
    if rrp_rejection:
        return rrp_rejection

    risk_amount = resolve_risk_amount(task, account_size)
    lot = compute_lot_size(risk_amount, entry_price, sl, lot_rate)

    return {
        "matched": True,
        "orderType": "Sell Limit",
        "entry": entry_price,
        "sl": sl,
        "tp": tp,
        "lot": lot,
    }


def finish_buy_order(entry_price, sl, tp, lot_rate, task, account_size):
    """Équivalent de finish_sell_order pour un achat : vérifie SL < Entrée <
    TP (ordre inversé par rapport à la vente) et le verrou RRP global
    (guard_rrp, rrp_guard.py), calcule le lot, construit le résultat
    "matched". Partagé par Buy 2/3/4.

    `lot_rate` : voir finish_sell_order."""
    entry_price = apply_manual_entry(task, entry_price)
    sl, tp = apply_manual_override(task, sl, tp)
    if not (sl < entry_price < tp):
        return {
            "matched": False,
            "reason": f"Ordre incohérent (SL {sl} / Entrée {entry_price} / TP {tp})",
        }

    rrp_rejection = guard_rrp(entry_price, sl, tp, symbol=task.get("symbol") or PRICE_SYMBOL)
    if rrp_rejection:
        return rrp_rejection

    risk_amount = resolve_risk_amount(task, account_size)
    lot = compute_lot_size(risk_amount, entry_price, sl, lot_rate)

    return {
        "matched": True,
        "orderType": "Buy Limit",
        "entry": entry_price,
        "sl": sl,
        "tp": tp,
        "lot": lot,
    }
