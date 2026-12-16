"""
rrp_guard.py — Verrou de sécurité GLOBAL sur le ratio récompense/risque
(RRP) : aucune position dont le RRP initial sort de l'intervalle
[MIN_RRP, MAX_RRP] ne doit jamais atteindre MT5, quel que soit le mécanisme
qui la déclenche (tâche programmée Buy/Sell 1-4, ordre manuel, ordre
différé/programmé, ajustement d'un ordre en attente, API). Décision de
gestion du risque de l'utilisateur ("Verrou de sécurité global RRP à 1,83",
puis borne inférieure 0,80 ajoutée ensuite), pas un simple garde-fou
technique — donc un seul point de vérité ici plutôt qu'une constante
dupliquée dans chaque module appelant.

guard_rrp() est une fonction PURE (aucun accès Firestore/réseau) : elle est
appelée aussi bien depuis des fonctions profondes sans accès à `db`
(buy_1..4/sell_1..4, scenario_shared) que depuis les handlers on-demand —
record_block() est le seul endroit qui écrit la trace Firestore et envoie la
notification dédiée, appelé par l'appelant une fois qu'il a confirmé le
blocage et a accès à `db`.

Chaque point d'entrée qui construit un ordre doit appeler guard_rrp() DEUX
fois : une à la construction de l'ordre (dès que entrée/SL/TP sont connus)
et une seconde juste avant l'order_send() effectif — défense en profondeur,
pour qu'aucun chemin de code (présent ou futur) ne puisse livrer un ordre
hors-limite à MT5 même en cas de bug entre les deux étapes.

Mirroring (mirror_follower.py) et trailing stop (trailing_stop.py) ne
passent PAS par ce verrou : ils ne prennent jamais de décision d'entrée
indépendante — le suppléant recopie tel quel le SL/TP déjà validé du
compte principal, et le trailing stop ne fait que sécuriser une position
déjà ouverte (son TP ne change jamais) — la règle "ne pas bloquer la
clôture/sécurisation des positions existantes" les exempte explicitement.
"""

import time

from notify import notify

MIN_RRP = 0.80  # borne basse — un RRP trop faible n'est pas non plus
# autorisé, même décision de gestion du risque que MAX_RRP (voir plus bas).
MAX_RRP = 1.83  # décision de gestion du risque de l'utilisateur — voir le
# docstring du module. Observations de backtesting Kondo V2 sur les RRP
# élevés en USDJPY H4 ; l'intervalle est appliqué globalement même si sa
# pertinence statistique sur d'autres actifs/timeframes reste à valider.

BLOCK_MESSAGE = (
    "🛡️ Je ne suis pas programmé pour prendre cette position. Son RRP est en dehors de "
    "notre intervalle de sécurité autorisé (0,80 à 1,83)."
)


def compute_rrp(entry_price, sl, tp):
    """RRP = distance(entrée, TP) / distance(entrée, SL), SANS arrondi.
    Retourne None si une valeur manque, n'est pas numérique, ou si SL ==
    entrée (risque nul, ratio indéfini) — un RRP absent est traité comme un
    RRP invalide par guard_rrp(), pas comme un cas à part."""
    try:
        entry_price = float(entry_price)
        sl = float(sl)
        tp = float(tp)
    except (TypeError, ValueError):
        return None
    risk = abs(entry_price - sl)
    if risk == 0:
        return None
    return abs(tp - entry_price) / risk


def guard_rrp(entry_price, sl, tp):
    """Vérifie le verrou RRP ∈ [MIN_RRP, MAX_RRP] (bornes incluses). Retourne
    None si la position est autorisée, sinon un dict de rejet — même forme
    que l'ancien check_max_rrp() de scenario_shared (pour ne rien changer
    aux appelants historiques Buy/Sell 1-4) : {"matched": False, "reason":
    ..., plus "rrpBlocked": True et le détail (rrp/entry/sl/tp) pour la
    trace et la notification appelées ensuite par record_block()."""
    rrp = compute_rrp(entry_price, sl, tp)
    if rrp is not None and MIN_RRP <= rrp <= MAX_RRP:
        return None
    return {
        "matched": False,
        "reason": BLOCK_MESSAGE,
        "rrpBlocked": True,
        "rrp": rrp,
        "entry": entry_price,
        "sl": sl,
        "tp": tp,
    }


# Clés de tentative déjà notifiées — en mémoire seulement (même principe que
# _spread_wait_started dans tasks.py) : un redémarrage du process renvoie au
# pire une notification en double, sans conséquence réelle. Sert à respecter
# "éviter les notifications répétitives pour une même tentative" quand un
# même ordre/tâche est réévalué plusieurs fois (boucle de polling, attente
# de spread...) avant d'être définitivement abandonné.
_notified_attempts = set()


def record_block(db, *, symbol, timeframe, rrp, entry, sl, tp, mode, attempt_key=None):
    """Trace la tentative bloquée (collection rrp_blocked_attempts, pour de
    futures analyses statistiques dans Kondo V2) ET envoie la notification
    personnelle dédiée. À appeler une seule fois par tentative réelle —
    `attempt_key` (ex: id de tâche/ordre) déduplique les réévaluations
    répétées du même blocage par la boucle de polling."""
    if attempt_key is not None:
        if attempt_key in _notified_attempts:
            return
        _notified_attempts.add(attempt_key)

    db.collection("rrp_blocked_attempts").add({
        "ts": int(time.time() * 1000),
        "symbol": symbol,
        "timeframe": timeframe,
        "rrp": rrp,
        "entry": entry,
        "sl": sl,
        "tp": tp,
        "mode": mode,
    })

    rrp_label = f"{rrp:.2f}" if isinstance(rrp, (int, float)) else "indisponible"
    asset_label = f"{symbol or '—'} {timeframe}" if timeframe else (symbol or "—")

    notify(
        "🛡️ mymT5V2 — Protection du capital",
        f"Je ne suis pas programmé pour prendre cette position sur {asset_label}. Son RRP de {rrp_label} se "
        "situe en dehors de notre intervalle autorisé de 0,80 à 1,83.\n\n"
        "Cette configuration ne respecte pas les règles de discipline que nous avons définies à partir de nos "
        "analyses de backtesting dans Kondo V2.\n\n"
        "Je préfère protéger ton capital et attendre une opportunité conforme.",
    )
