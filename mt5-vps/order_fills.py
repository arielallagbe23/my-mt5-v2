"""
order_fills.py — Détecte quand un ordre différé se transforme en position
ouverte (déclenché), notifie, et active automatiquement le suivi trailing
stop dessus si rien ne le suit déjà. Capture aussi, pour TOUTE position
nouvellement vue (différée OU au marché immédiat), un instantané immuable
de ses paramètres d'ouverture pour le Journal statistique (Phase 1 — voir
"Évolution du journal de trading et collecte statistique permanente").
Seule responsabilité de ce module : suivre le passage ordre -> position, à
chaque tour de boucle (aucun nouveau polling — même tour ~10s que le reste).
"""

import time

from config import VPS_ID
from mt5_client import ensure_mt5
from notify import notify
from position_shared import POSITION_TYPE_NAMES, resolve_timeframe
from rrp_guard import SYMBOL_RRP_RANGES, compute_rrp
from scenario_shared import resolve_risk_amount
from tasks import _account_size
from trailing_stop import TASK_COMMENT_PREFIX, TRAILING_ENGINE_VERSION

# Timeframe appliqué automatiquement à une position tout juste déclenchée
# quand rien ne la suit déjà (ni une tâche — comment "task-{id}" — ni une
# activation manuelle antérieure via managed_positions) — H4 choisi car
# c'est le timeframe utilisé la plupart du temps (différent du défaut H1 du
# bouton "Activer" côté app, OrdersPage.jsx, qui reste inchangé).
AUTO_TRAILING_TIMEFRAME = "H4"

# État en mémoire (pas en Firestore, pour ne rien coûter en lecture/écriture)
# du dernier ensemble de tickets d'ordres différés connu. None = pas encore
# initialisé (premier tour depuis le démarrage du script).
_last_pending_tickets = None

# Même principe, mais sur les POSITIONS ouvertes (pas les ordres en attente)
# — sert uniquement à décider si ça vaut la peine de vérifier Firestore pour
# l'instantané d'ouverture (Phase 1) ; l'immutabilité réelle est garantie par
# la lecture de `trailing_levels/{ticket}` elle-même (voir _snapshot_open),
# pas par ce cache mémoire qui est vidé à chaque redémarrage du VPS.
_last_position_tickets = None


def _task_id_from_comment(comment):
    """Même convention que trailing_stop.py (_task_timeframe) : commentaire
    MT5 "task-{id}" posé par tasks.py à la création de l'ordre, ou None si
    la position ne vient pas d'une tâche mymt5."""
    if not comment or not comment.startswith(TASK_COMMENT_PREFIX):
        return None
    return comment[len(TASK_COMMENT_PREFIX):]


def _snapshot_open(db, m, pos):
    """Instantané IMMUABLE des paramètres d'ouverture d'UNE position —
    écrit une seule fois (voir la garde anti-doublon dans
    _capture_open_snapshots), jamais réécrit ensuite, même après un
    redémarrage du VPS ou un déplacement de SL par le trailing stop.

    Écrit volontairement dans `trailing_levels/{ticket}` (pas une nouvelle
    collection) : ce qui décide si une position est réellement SUIVIE par
    le trailing stop est resolve_timeframe() (tâche ou managed_positions),
    JAMAIS l'existence d'un doc trailing_levels — donc cet instantané est
    totalement inerte pour le moteur réel sur une position qui ne serait
    pas suivie (check_trailing_stop continue de l'ignorer exactement comme
    avant). Ça permet de capturer 100% des positions, suivies ou non, sans
    toucher à une seule ligne de la logique de déclenchement."""
    task_id = _task_id_from_comment(pos.comment)
    task = None
    if task_id:
        task_doc = db.collection("tasks").document(task_id).get()
        task = task_doc.to_dict() if task_doc.exists else None

    account_info = m.account_info()
    account_size = _account_size(db, account_info.login) if account_info else None
    risk_amount = resolve_risk_amount(task, account_size) if task else None
    rrp_range = SYMBOL_RRP_RANGES.get(pos.symbol)
    symbol_info = m.symbol_info(pos.symbol)
    result = (task or {}).get("result") or {}

    snapshot = {
        "position_id": pos.ticket,
        "account_id": VPS_ID,
        "task_id": task_id,
        "symbol": pos.symbol,
        "direction": "BUY" if pos.type == 0 else "SELL",
        "timeframe": resolve_timeframe(db, pos.ticket, pos.comment),
        "entry_price": pos.price_open,
        "initial_sl": pos.sl,
        "initial_tp": pos.tp,
        "volume": pos.volume,
        "initial_rrp": compute_rrp(pos.price_open, pos.sl, pos.tp),
        "rrp_min": rrp_range[0] if rrp_range else None,
        "rrp_max": rrp_range[1] if rrp_range else None,
        "initial_balance": account_info.balance if account_info else None,
        "initial_equity": account_info.equity if account_info else None,
        "account_size_at_open": account_size,
        "initial_risk_amount": risk_amount,
        "initial_risk_pct": (risk_amount / account_size * 100) if (risk_amount and account_size) else None,
        "entry_spread": symbol_info.spread if symbol_info else None,
        "engine_version": TRAILING_ENGINE_VERSION,
        "opened_at": int(time.time()),
        # Paramètres DEMANDÉS avant exécution (issus de la tâche d'origine,
        # voir tasks.py/finish_buy_order/finish_sell_order), à comparer aux
        # valeurs réellement EXÉCUTÉES ci-dessus — None si ordre manuel sans
        # tâche (jamais inventé).
        "requested_entry": result.get("entry"),
        "requested_sl": result.get("sl"),
        "requested_tp": result.get("tp"),
        "requested_lot": result.get("lot"),
    }
    db.collection("trailing_levels").document(str(pos.ticket)).set(snapshot, merge=True)
    print(f"[FILL] ticket {pos.ticket} : instantané d'ouverture capturé (Journal statistique)")


def _capture_open_snapshots(db, positions):
    """Diffe les positions ouvertes actuelles contre le tour précédent —
    TOUTE position nouvellement vue (différée déclenchée OU au marché
    immédiat, peu importe le chemin) reçoit son instantané Phase 1, une
    seule fois. Garde anti-doublon en Firestore (pas seulement en mémoire) :
    protège d'un redémarrage du VPS qui viderait _last_position_tickets et
    ferait réapparaître une position déjà ouverte comme "nouvelle"."""
    global _last_position_tickets

    current_tickets = {p.ticket for p in positions}
    if _last_position_tickets is None:
        # Premier tour : ne rien capturer pour les positions déjà ouvertes
        # avant le démarrage du script — on ne connaît pas leur VRAIE heure
        # d'exécution ni leur contexte de marché d'origine, et "ne jamais
        # inventer une donnée historique manquante" prime sur la complétude.
        _last_position_tickets = current_tickets
        return

    new_tickets = current_tickets - _last_position_tickets
    if new_tickets:
        m = ensure_mt5()
        if m is not None:
            positions_by_ticket = {p.ticket: p for p in positions}
            for ticket in new_tickets:
                pos = positions_by_ticket.get(ticket)
                if pos is None:
                    continue
                existing = db.collection("trailing_levels").document(str(ticket)).get()
                if existing.exists and "initial_rrp" in existing.to_dict():
                    continue  # déjà capturé (ex: redétecté après un redémarrage)
                _snapshot_open(db, m, pos)

    _last_position_tickets = current_tickets


def check_order_fills(db):
    """Compare les ordres différés actuels à ceux du tour précédent. Un
    ticket qui disparaît des ordres différés ET apparaît dans les positions
    ouvertes vient d'être déclenché -> notification. S'il disparaît sans
    devenir une position, c'est qu'il a été annulé/a expiré côté MT5 -> pas
    de notification (ce n'est pas ce qui nous intéresse ici)."""
    global _last_pending_tickets

    m = ensure_mt5()
    if m is None:
        return

    # Pas de filtre symbol= : le ticket fait le tri, pas le symbole.
    orders = m.orders_get() or ()
    current_tickets = {o.ticket for o in orders}
    # Toujours relu ici (pas seulement quand un ordre différé disparaît) :
    # sert aussi à _capture_open_snapshots, qui doit voir un ordre au marché
    # immédiat tout juste exécuté — celui-ci n'apparaît JAMAIS dans
    # orders_get() (jamais "en attente"), contrairement à un ordre différé.
    positions = m.positions_get() or ()

    if _last_pending_tickets is None:
        # Premier tour : on mémorise l'état sans notifier, pour ne pas
        # envoyer une rafale de notifications sur des ordres qui existaient
        # déjà avant que le script démarre.
        _last_pending_tickets = current_tickets
        _capture_open_snapshots(db, positions)
        return

    filled_tickets = _last_pending_tickets - current_tickets
    if filled_tickets:
        positions_by_ticket = {p.ticket: p for p in positions}

        for ticket in filled_tickets:
            pos = positions_by_ticket.get(ticket)
            if pos is None:
                continue  # annulé/expiré, pas déclenché — rien à notifier

            side = POSITION_TYPE_NAMES.get(pos.type, str(pos.type))
            notify(
                "mymt5 — ordre déclenché",
                f"{pos.symbol} {side} @ {pos.price_open} vient de s'ouvrir (ticket {ticket})",
            )
            print(f"[FILL] ticket {ticket} déclenché : {pos.symbol} {side} @ {pos.price_open}")

            # Suivi trailing stop automatique : si cette position n'est déjà
            # suivie ni par une tâche (comment "task-{id}") ni par une
            # activation manuelle antérieure, on l'active nous-mêmes — plus
            # besoin de cliquer "Activer" après coup pour un ordre différé
            # (manuel ou programmé) qui vient de se déclencher.
            if resolve_timeframe(db, ticket, pos.comment) is None:
                db.collection("managed_positions").document(str(ticket)).set({
                    "timeframe": AUTO_TRAILING_TIMEFRAME,
                    "activatedAt": int(time.time() * 1000),
                })
                print(f"[FILL] ticket {ticket} : suivi trailing stop activé automatiquement ({AUTO_TRAILING_TIMEFRAME})")

    _last_pending_tickets = current_tickets
    _capture_open_snapshots(db, positions)
