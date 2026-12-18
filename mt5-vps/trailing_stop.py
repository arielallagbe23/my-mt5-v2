import time

from google.cloud.firestore_v1.base_query import FieldFilter

from config import DRY_RUN, PRICE_SYMBOL
from mt5_client import ensure_mt5
from notify import notify

# ============================================================
# 1. ASSOCIATION À LA TÂCHE — le trailing stop est associé DE FACTO à une
#    tâche programmée : une position n'est gérée ici que si elle vient
#    d'une tâche mymt5 (commentaire MT5 "task-{id}"), jamais une position
#    ouverte manuellement.
# ============================================================

TASK_COMMENT_PREFIX = "task-"
ELIGIBLE_TIMEFRAMES = ("H1", "H4")


def _task_timeframe(db, comment):
    """Timeframe (H1/H4) de la tâche à l'origine de la position, ou None si
    la position ne vient pas d'une tâche (ou que la tâche a disparu)."""
    if not comment or not comment.startswith(TASK_COMMENT_PREFIX):
        return None
    task_id = comment[len(TASK_COMMENT_PREFIX):]
    doc = db.collection("tasks").document(task_id).get()
    if not doc.exists:
        return None
    return doc.to_dict().get("timeframe")


def _resolve_timeframe(db, ticket, comment):
    """Timeframe à utiliser pour CETTE position : la tâche d'origine en
    priorité, sinon l'activation manuelle depuis l'accueil
    (managed_positions/{ticket}, écrite par le bouton "Activer" sur une
    position ouverte hors mymt5). Sans ce repli, une position "activée"
    affiche "Suivi actif" côté app (server/src/routes/positions.js résout
    déjà les deux) mais n'est en réalité suivie par rien ici — même
    résolution des deux côtés, pour que le badge ne mente jamais."""
    timeframe = _task_timeframe(db, comment)
    if timeframe:
        return timeframe
    doc = db.collection("managed_positions").document(str(ticket)).get()
    return doc.to_dict().get("timeframe") if doc.exists else None


# ============================================================
# 2. OUVERTURE DE LA POSITION — dès qu'elle est ouverte, on a besoin de son
#    point d'entrée et de son TP pour tout ce qui suit.
# ============================================================


def _entry_and_tp(m, ticket):
    """Dès que la position est ouverte : son point d'entrée et son TP."""
    positions = m.positions_get(ticket=ticket) or ()
    if not positions:
        return None, None
    pos = positions[0]
    return pos.price_open, pos.tp


# ============================================================
# 3. PALIERS — prix aux niveaux 25/50/75/95% du chemin PE (0%) -> TP (100%),
#    calculés une fois à l'ouverture et stockés en base pour servir de
#    référence à chaque nouvelle bougie (survit à un redémarrage du VPS).
#    "closed" = la position a fini par disparaître (voir section 8).
#    "applied" : ANCIEN champ (palier de clôture le plus avancé déjà traité,
#    -1 = aucun) — conservé uniquement pour migrer les documents créés avant
#    la matrice mèche/clôture (section 5) ; la protection réellement en place
#    est désormais "current_protection", écrit à chaque bougie.
# ============================================================

STAGE_PCTS = [25, 50, 75, 95]

# Palier de clôture -> protection (0=BE/25/50). Ne sert plus QUE pour
# _sl_price (traduire une protection en prix réel) et pour migrer les
# anciens documents via _protection_from_applied (section 5) — la décision
# de déplacer le SL ne compare plus jamais un "palier de clôture" à ce dict,
# voir _target_protection_from_matrix.
SL_TARGET = {50: 0, 75: 25, 95: 50}

# Identifiant de la génération du moteur de décision (_target_protection_from_
# matrix) — snapshotté UNE SEULE FOIS à l'ouverture de chaque position (voir
# order_fills.py) pour pouvoir comparer les performances entre deux versions
# du moteur dans le Journal statistique. À changer manuellement le jour où
# _target_protection_from_matrix change de logique (pas ses seuils internes
# au jour le jour — seulement un vrai changement de génération).
TRAILING_ENGINE_VERSION = "matrix_v1_wick_close"


def _compute_levels(entry, tp):
    """Prix aux paliers 25/50/75/95% du chemin PE (0%) -> TP (100%),
    arrondis à 3 décimales comme les prix affichés sur le marché (USDJPY)."""
    return {pct: round(entry + (tp - entry) * (pct / 100), 3) for pct in STAGE_PCTS}


def _price_to_pct(price, entry, tp):
    """Inverse de _compute_levels : à quel % du chemin PE (0%) -> TP (100%) se
    trouve CE prix, en continu (pas juste le palier bucket 25/50/75/95). Sert
    à la fois au tableau de bord ET à la matrice décisionnelle mèche/clôture
    (section 5) — plus une simple donnée d'affichage depuis que la mèche
    participe au déclenchement réel."""
    distance = tp - entry
    if not distance:
        return None
    return ((price - entry) / distance) * 100


PROTECTION_LABELS = {None: "SL initial", 0: "BE", 25: "25 %", 50: "50 %"}


def _protection_label(value):
    return PROTECTION_LABELS.get(value, f"{value} %")


def _sl_price(entry, levels, sl_pct):
    """Prix réel correspondant à un palier de SL_TARGET : 0 -> entry (BE),
    25 -> levels[25], etc. — jamais un pourcentage abstrait, toujours un
    prix qu'order_send peut recevoir tel quel."""
    return entry if sl_pct == 0 else levels[sl_pct]


def _store_levels(db, ticket, entry, tp, levels, sl, symbol, direction, timeframe):
    """Stocké en base (Firestore, pas juste en mémoire) pour survivre à un
    redémarrage du VPS et servir de référence à chaque nouvelle bougie.
    `sl` (le SL de la position au moment où on la voit pour la première
    fois) sert de référence pour détecter une modification manuelle plus
    tard (voir _check_sl_drift, section 11) — sans ça, on n'a aucune base
    de comparaison tant que le trailing n'a pas encore bougé le SL une
    première fois.

    `initial_sl` est une copie figée de ce même SL de départ, jamais
    réécrite ensuite (contrairement à `current_sl`, mis à jour à chaque
    déplacement réel) — sert à afficher le "SL initial" dans le graphique du
    tableau de bord sans le perdre une fois le SL bougé. `symbol`/
    `direction`/`timeframe` permettent d'afficher une carte même pour une
    position déjà clôturée, sans dépendre de MT5 (positions_get() ne renvoie
    plus rien une fois la position fermée)."""
    db.collection("trailing_levels").document(str(ticket)).set({
        "entry": entry,
        "tp": tp,
        "levels": {str(pct): price for pct, price in levels.items()},
        "applied": -1,
        "closed": False,
        "current_sl": sl,
        "initial_sl": sl,
        "symbol": symbol,
        "direction": direction,
        "timeframe": timeframe,
    })


def _get_tracked(db, ticket):
    """Relit ce qui a été stocké par _store_levels — None si cette position
    n'a encore jamais été vue (premier passage)."""
    doc = db.collection("trailing_levels").document(str(ticket)).get()
    return doc.to_dict() if doc.exists else None


def _update_current_sl(db, ticket, sl):
    """Met à jour la référence du SL "connu du bot" — appelé uniquement
    après un order_send réel réussi (jamais en DRY_RUN, où le SL réel ne
    bouge pas), pour que _check_sl_drift compare toujours à la bonne
    valeur de référence."""
    db.collection("trailing_levels").document(str(ticket)).update({"current_sl": sl})


# ============================================================
# 4. BOUGIE — à chaque nouvelle bougie H1/H4 (selon le timeframe résolu en
#    section 1), on va chercher celle qui vient de CLÔTURER.
# ============================================================

_TF_CONSTANTS = {"H1": "TIMEFRAME_H1", "H4": "TIMEFRAME_H4"}


def _current_candle_time(m, timeframe):
    """Heure d'ouverture de la bougie EN COURS (pas encore clôturée) — sert
    uniquement à détecter qu'une nouvelle bougie vient de s'ouvrir."""
    tf_constant = getattr(m, _TF_CONSTANTS[timeframe])
    rates = m.copy_rates_from_pos(PRICE_SYMBOL, tf_constant, 0, 1)
    if rates is None or len(rates) == 0:
        return None
    return int(rates[0]["time"])


def _last_closed_candle(m, timeframe, symbol=PRICE_SYMBOL):
    """La dernière bougie H1/H4 CLÔTURÉE — jamais celle en cours de
    formation. Ex : position activée à 10h55, palier suivant à 11h ou 12h
    (selon heure hiver/été) -> on veut la bougie 07h-11h (ou -12h), pas
    celle qui vient tout juste de s'ouvrir.

    Position 1 (pas 0) demandée directement à MT5 = la bougie juste avant
    celle en cours — on ne calcule aucune heure nous-mêmes, donc aucun
    risque de décalage été/hiver ou broker.

    `symbol` : le close utilisé pour trailer une position doit venir de SA
    PROPRE paire (EURJPY/GBPJPY ont chacune leur propre prix), pas
    forcément PRICE_SYMBOL — voir check_trailing_stop, qui appelle ceci une
    fois par symbole distinct réellement en position, pas une fois pour
    tous."""
    tf_constant = getattr(m, _TF_CONSTANTS[timeframe])
    rates = m.copy_rates_from_pos(symbol, tf_constant, 1, 1)
    if rates is None or len(rates) == 0:
        return None
    return rates[0]


# ============================================================
# 5. MATRICE DÉCISIONNELLE — mèche (wick) ET clôture décident ENSEMBLE de la
#    protection cible, pas la clôture seule. La clôture fixe le palier ; une
#    mèche suffisamment profonde (rejet) peut faire "sauter" la protection
#    en avance À L'INTÉRIEUR de ce palier, sans attendre que la clôture
#    elle-même atteigne le palier suivant.
# ============================================================


def _protection_rank(value):
    """Ordonne None (aucune protection, SL initial) < 0 (BE) < 25 < 50 —
    sert à ne JAMAIS reculer une protection déjà en place (voir
    _max_protection), même si la bougie courante, prise isolément, en
    suggérerait une plus faible."""
    return -1 if value is None else value


def _max_protection(a, b):
    """La protection la plus élevée entre deux candidats — jamais un recul,
    quelle que soit la bougie la plus récente."""
    return a if _protection_rank(a) >= _protection_rank(b) else b


def _target_protection_from_matrix(close_pct, wick_pct):
    """Matrice décisionnelle obligatoire (mèche + clôture) :

    Clôture      | Mèche   | Protection cible
    < 0%         | —       | Aucun changement
    0 à <25%     | <48%    | Aucun changement
    0 à <25%     | >=48%   | BE
    25 à <50%    | <73%    | Aucun changement
    25 à <50%    | >=73%   | BE
    50 à <75%    | <93%    | BE
    50 à <75%    | >=93%   | 25%
    75 à <95%    | <93%    | 25%
    75 à <95%    | >=93%   | 50%
    >=95%        | —       | 50%

    Ne retourne QUE le candidat proposé par CETTE bougie — combiné ensuite
    via _max_protection avec la protection déjà en place (jamais de recul
    ici, ni dans cette fonction ni ailleurs). BUY : wick_pct vient du HIGH
    de la bougie ; SELL : du LOW (déjà résolu par l'appelant, voir
    _process_position) — cette fonction est agnostique au sens de la
    position, elle ne reçoit que des % déjà orientés."""
    if close_pct is None or wick_pct is None or close_pct < 0:
        return None
    if close_pct < 25:
        return 0 if wick_pct >= 48 else None
    if close_pct < 50:
        return 0 if wick_pct >= 73 else None
    if close_pct < 75:
        return 25 if wick_pct >= 93 else 0
    if close_pct < 95:
        return 50 if wick_pct >= 93 else 25
    return 50


def _trigger_reason(close_pct, wick_pct, is_new_stage, new_protection):
    """Motif lisible affiché dans les cartes/l'historique (cahier des
    charges : "afficher le véritable motif de déplacement") — reflète
    EXACTEMENT ce que la matrice a utilisé pour décider (mèche ET clôture),
    jamais juste "palier atteint"."""
    if close_pct is None or wick_pct is None:
        return "donnée indisponible"
    if close_pct < 0:
        return "clôture négative — aucun changement"
    if is_new_stage:
        return f"mèche {wick_pct:.0f}% / clôture {close_pct:.0f}% → {_protection_label(new_protection)}"
    return f"mèche {wick_pct:.0f}% / clôture {close_pct:.0f}% — seuil non atteint"


# Codes structurés (statistiques) qui rejouent EXACTEMENT les mêmes bornes
# que _target_protection_from_matrix (48/73/93 — aucune condition nouvelle
# ni modifiée ici). Complète _trigger_reason (texte libre), ne le remplace
# pas. "MANUAL_MODIFICATION" n'est jamais retourné par cette fonction — posé
# séparément par _check_sl_drift, seul autre endroit qui peut faire bouger
# la protection connue en dehors de ce calcul.
def _trigger_code(close_pct, wick_pct, is_new_stage, new_protection):
    if not is_new_stage:
        return "NO_ACTION"
    if close_pct is None or wick_pct is None or close_pct < 0:
        return "NO_ACTION"
    if close_pct < 25:
        return "WICK_48_BE"
    if close_pct < 50:
        return "WICK_73_BE"
    if close_pct < 75:
        return "WICK_93_SL25" if wick_pct >= 93 else "CLOSE_50_BE"
    if close_pct < 95:
        return "WICK_93_SL50" if wick_pct >= 93 else "CLOSE_75_SL25"
    return "CLOSE_95_SL50"


def _post_execution_extremes(m, symbol, since_ts, until_ts):
    """Prix extrêmes (max puis min) réellement atteints entre `since_ts`
    (ouverture de la position, jamais avant) et `until_ts` (clôture de la
    bougie) — nécessaire uniquement pour la toute première bougie suivie,
    qui peut avoir commencé AVANT l'exécution de la position (ex : bougie
    H4 7h-11h, position ouverte à 9h : tout mouvement entre 7h et 9h doit
    être ignoré, mais un mouvement à 10h — APRÈS l'exécution — doit compter
    normalement). Granularité maximale (ticks) quand MT5 les fournit encore
    pour cette période, repli sur les bougies M1 sinon — toujours bien plus
    précis qu'une bougie H1/H4 entière. Un seul appel MT5 (pas deux) pour
    servir à la fois la mèche favorable (_post_execution_wick) ET
    l'excursion défavorable (MAE) de cette même bougie. Retourne (None,
    None) si ni les ticks ni les M1 ne renvoient rien (historique broker
    trop court) : l'appelant retombe alors sur la bougie H1/H4 complète, un
    pis-aller rare plutôt qu'un crash."""
    ticks = m.copy_ticks_range(symbol, since_ts, until_ts, m.COPY_TICKS_ALL)
    if ticks is not None and len(ticks):
        prices = [float(t["bid"]) for t in ticks if t["bid"]]
        if prices:
            return max(prices), min(prices)

    bars = m.copy_rates_range(symbol, m.TIMEFRAME_M1, since_ts, until_ts)
    if bars is not None and len(bars):
        return max(float(b["high"]) for b in bars), min(float(b["low"]) for b in bars)

    return None, None


def _protection_from_applied(applied):
    """Repli de migration : un document trailing_levels créé AVANT ce
    chantier n'a pas encore de champ "current_protection" — on dérive sa
    protection déjà en place à partir de l'ancien champ "applied" (palier de
    clôture), une seule fois, le temps que "current_protection" prenne le
    relais dès la prochaine bougie analysée."""
    return SL_TARGET.get(applied)


# ============================================================
# 6. MESSAGE DU RAPPORT — zone (entre quels prix se situe le close) + action
#    (rien fait / SL déplacé / alerte 95%), assemblés en un seul message.
# ============================================================


STAGE_LABELS = {-1: "SL", 0: "PE", 25: "25%", 50: "50%", 75: "75%", 95: "95%"}


def _describe_zone(close, sl, entry, levels, is_buy):
    """Entre quels paliers (SL/PE/25%/50%/75%/95%) se situe le close, pour
    le message du rapport — des repères plutôt que des prix bruts, plus
    lisibles d'un coup d'œil que "compris entre 159.024 et 159.094"."""
    bounds = [(-1, sl), (0, entry)] + [(pct, levels[pct]) for pct in STAGE_PCTS]
    for (lo_pct, lo), (hi_pct, hi) in zip(bounds, bounds[1:]):
        low, high = (lo, hi) if is_buy else (hi, lo)
        if low <= close <= high:
            return f"prix entre {STAGE_LABELS[lo_pct]} et {STAGE_LABELS[hi_pct]}"
    if (is_buy and close < sl) or (not is_buy and close > sl):
        return "prix au-delà du SL"
    return f"prix au-delà de {STAGE_LABELS[bounds[-1][0]]}"


def _stage_action(new_protection, is_new_stage, outcome):
    """Ce qu'il faut faire CETTE bougie, sous forme de texte d'action à
    coller après la description de zone. `is_new_stage` = False -> rien à
    faire (protection déjà en place au moins aussi élevée, voir
    _max_protection dans _process_position).

    `outcome` (voir _move_sl) dit ce qui s'est RÉELLEMENT passé — le texte ne
    doit jamais annoncer un déplacement qui n'a pas eu lieu. Avant ce
    correctif, ce texte était construit (et notifié) AVANT même d'avoir
    tenté le déplacement réel : une notif pouvait annoncer "le SL est passé
    à X%" alors que l'ordre avait échoué ou que DRY_RUN l'avait simplement
    simulé — symptôme observé : SL resté inchangé malgré la notif, obligeant
    à le déplacer à la main."""
    if not is_new_stage:
        return "rien n'a été fait"

    label = _protection_label(new_protection)
    if outcome == "moved":
        return f"le SL est passé à {label}"
    if outcome == "dry_run":
        return f"le SL serait passé à {label} (dry-run, aucun ordre réel envoyé)"
    return f"ÉCHEC du déplacement du SL à {label} — à faire à la main"  # "failed"


def _build_message(close, sl, entry, levels, is_buy, new_protection, is_new_stage, outcome):
    """Assemble le message complet : zone + action."""
    zone = _describe_zone(close, sl, entry, levels, is_buy)
    action = _stage_action(new_protection, is_new_stage, outcome)
    return f"{zone}, {action}"


# ============================================================
# 7. HISTORIQUE — chaque message est horodaté et persisté sur la position,
#    consultable même si une notification push a été manquée.
# ============================================================


def _log_report(db, ticket, message, ts, analysis=None):
    """Historique chronologique de suivi pour CETTE position, horodaté à
    chaque nouvelle bougie — consultable même si une notification push a
    été manquée (voir le problème du rapport de 11h). `analysis` (optionnel) :
    champs structurés du tableau de bord (wick_pct/close_pct/rejection_pct/
    previous_protection/current_protection) — absents pour les entrées plus
    anciennes ou pour les messages hors analyse de bougie (ex: clôture
    détectée, dérive du SL), le frontend doit tolérer leur absence."""
    entry = {"message": message, "ts": ts}
    if analysis:
        entry.update(analysis)
    db.collection("trailing_levels").document(str(ticket)).collection("history").add(entry)


# ============================================================
# 8. POSITION FERMÉE — détectée à CHAQUE tour de boucle (~10s, pas lié aux
#    bougies — sinon jusqu'à 4h avant qu'on remarque une clôture H4), sur
#    toutes les positions suivies encore marquées "closed": False.
# ============================================================


def _close_reason_message(m, ticket):
    """TP hit / SL hit + résultat net en $, quand la position a disparu —
    déterminé via le DEAL_REASON du deal de clôture (réutilise
    _deals_to_trade de trades.py, la même logique fiable que le reste du
    projet), jamais une estimation par le prix (peu fiable avec le
    slippage/spread). Message unique pour cette position — voir
    alerte_me_by_level.py, qui saute les positions suivies ici pour ne pas
    notifier deux fois la même clôture."""
    from trades import _deals_to_trade

    deals = m.history_deals_get(position=ticket) or ()
    trade = _deals_to_trade(m, ticket, deals)
    if trade is None:
        return None
    reason = trade["reason"]
    net = trade["net"]
    sign = "+" if net >= 0 else ""
    label = "TP hit" if reason == "TP" else "SL hit" if reason == "SL" else f"position fermée ({reason})"
    return f"{label} — {sign}{net:.2f}$"


def _check_closed(db, m, tracked_docs):
    """Diff entre les positions suivies (trailing_levels, closed=False) et
    les positions MT5 actuellement ouvertes — log le message final et
    marque "closed" (jamais supprimé, pour garder l'historique lisible).
    `tracked_docs` vient de check_trailing_stop, qui ne fait qu'UNE seule
    requête Firestore par tour (partagée avec _check_sl_drift — voir
    l'incident 429 Quota exceeded, causé par cette même requête exécutée en
    double, sans le moindre garde-fou, à chaque tour de boucle ~10s)."""
    # Pas de filtre symbol= : le ticket (clé Firestore) fait le tri, pas le
    # symbole — une position suivie sur n'importe quel symbole est détectée.
    open_tickets = {p.ticket for p in (m.positions_get() or ())}
    for doc in tracked_docs:
        ticket = int(doc.id)
        if ticket in open_tickets:
            continue
        message = _close_reason_message(m, ticket)
        if message:
            _log_report(db, ticket, message, int(time.time()))
            notify(f"mymt5 — position {ticket} fermée", message)
        doc.reference.update({"closed": True})


# ============================================================
# 9. DÉPLACEMENT RÉEL DU SL — respecte DRY_RUN comme le reste du VPS.
# ============================================================


def _push_message(symbol, direction, timeframe, previous_protection, current_protection, outcome):
    """Texte COURT envoyé en notification push — le détail (zone exacte,
    %, historique complet) reste dans l'app (tableau de bord Trailing
    Stop), jamais dans la notif elle-même. `_build_message` (plus bas,
    inchangé) reste la version longue stockée dans trailing_levels/history
    pour l'app."""
    header = f"🛡️ {symbol} • {direction} • {timeframe}"
    prev_label = _protection_label(previous_protection)
    curr_label = _protection_label(current_protection)
    if outcome == "failed":
        return f"⚠️ {symbol} • {direction} • {timeframe}\nÉchec du déplacement du SL."
    if outcome == "moved":
        return f"{header}\nSL déplacé de {prev_label} à {curr_label} ✅"
    if outcome == "dry_run":
        return f"{header}\nSL déplacé de {prev_label} à {curr_label} (simulation)"
    return f"{header}\nProtection maintenue à {curr_label}."


def _stage95_alert_message(symbol, timeframe):
    """Alerte DISTINCTE envoyée en plus de _push_message quand le palier 95%
    vient d'être atteint — avant ce découpage, ce rappel était juste ajouté
    en fin du message long (_stage_action) ; désormais la notif principale
    reste courte, donc un second envoi séparé porte ce rappel important."""
    return f"🎯 {symbol} • {timeframe}\nClôture à 95 % atteinte. Connecte-toi pour vérifier ta position."


def _move_sl(m, ticket, symbol, tp, sl_price):
    """Renvoie "moved" / "dry_run" / "failed" — jamais un simple booléen, pour
    que l'appelant (_process_position) puisse distinguer une vraie réussite
    d'une simulation DRY_RUN ou d'un échec réel, et construire un message
    qui reflète ce qui s'est VRAIMENT passé plutôt que de le supposer.

    Ne passe PAS par rrp_guard.guard_rrp() : `tp` ne bouge jamais ici (il est
    repassé tel quel), seul le SL est resserré pour sécuriser une position
    DÉJÀ ouverte — "ne pas bloquer la sécurisation des positions existantes"
    exempte explicitement ce cas du verrou RRP global."""
    if DRY_RUN:
        print(f"[TRAILING] (dry-run) ticket {ticket} : SL aurait été déplacé à {sl_price:.3f}")
        return "dry_run"

    res = m.order_send({
        "action": m.TRADE_ACTION_SLTP,
        "position": ticket,
        "symbol": symbol,
        "sl": sl_price,
        "tp": tp,
    })
    if res is None or res.retcode != m.TRADE_RETCODE_DONE:
        error = str(m.last_error()) if res is None else res.comment
        print(f"[TRAILING] ticket {ticket} : échec déplacement SL à {sl_price:.3f} : {error}")
        return "failed"

    print(f"[TRAILING] ticket {ticket} : SL déplacé à {sl_price:.3f}")
    return "moved"


# ============================================================
# 11. DÉRIVE DU SL — détecte, à CHAQUE tour de boucle (pas lié aux bougies),
#    un SL qui a changé sans passer par _move_sl : modifié à la main
#    depuis MT5, ou par un autre EA. Le trailing stop ne "sait" que ce
#    qu'IL a fait — sans ce contrôle, un ajustement manuel est invisible.
# ============================================================

SL_DRIFT_TOLERANCE = 0.001  # marge d'arrondi broker, pas un vrai changement en dessous


def _check_sl_drift(db, m, tracked_docs):
    """`tracked_docs` : voir _check_closed — même requête partagée, pas
    refaite ici."""
    open_positions = {p.ticket: p for p in (m.positions_get() or ())}
    for doc in tracked_docs:
        ticket = int(doc.id)
        pos = open_positions.get(ticket)
        if pos is None:
            continue  # fermée entre-temps, _check_closed s'en charge

        data = doc.to_dict()
        expected_sl = data.get("current_sl")
        if expected_sl is None or abs(pos.sl - expected_sl) <= SL_DRIFT_TOLERANCE:
            continue

        message = f"SL modifié manuellement : {expected_sl:.3f} → {pos.sl:.3f}"
        _log_report(db, ticket, message, int(time.time()), analysis={"trigger_code": "MANUAL_MODIFICATION"})
        notify(f"mymt5 — SL modifié à la main (ticket {ticket})", message)
        print(f"[TRAILING] ticket {ticket} : {message}")
        doc.reference.update({"current_sl": pos.sl})


# ============================================================
# 12. ORCHESTRATION — point d'entrée appelé depuis mt5_status.py.
# ============================================================

_last_processed_candle_time = {}


TIMEFRAME_SECONDS = {"H1": 3600, "H4": 14400}


def _process_position(db, m, pos, candle, timeframe, next_candle_close_at):
    """Une position suivie, à la clôture d'UNE bougie de son timeframe :
    calcule/relit ses niveaux, détermine la protection cible via la matrice
    mèche+clôture (_target_protection_from_matrix, section 5), rapporte, et
    déplace le SL si cette protection est PLUS ÉLEVÉE que celle déjà en
    place (jamais un recul — voir _max_protection).

    `candle` : la bougie clôturée complète (close/high/low), pas juste son
    close — la mèche (high pour un achat, low pour une vente) participe
    DIRECTEMENT à la décision de déplacement du SL, pas seulement à
    l'affichage (changement de règle explicitement demandé par
    l'utilisateur, voir le cahier des charges "Extension du Trailing
    Stop" — matrice décisionnelle obligatoire)."""
    ticket = pos.ticket
    close = float(candle["close"])
    tracked = _get_tracked(db, ticket)
    is_buy = pos.type == 0  # POSITION_TYPE_BUY
    direction = "BUY" if is_buy else "SELL"

    is_first_candle = tracked is None
    if is_first_candle:
        entry, tp = pos.price_open, pos.tp
        if not tp:
            return  # pas de TP défini, rien à trailer ni à rapporter
        levels = _compute_levels(entry, tp)
        _store_levels(db, ticket, entry, tp, levels, pos.sl, pos.symbol, direction, timeframe)
        previous_protection = None
        stage95_already_alerted = False
    else:
        entry = tracked["entry"]
        tp = tracked["tp"]
        levels = {int(pct): price for pct, price in tracked["levels"].items()}
        previous_protection = (
            tracked["current_protection"]
            if "current_protection" in tracked
            else _protection_from_applied(tracked.get("applied", -1))
        )
        stage95_already_alerted = bool(tracked.get("stage95_alerted"))

    # Mèche (rejet) ET clôture décident ENSEMBLE de la protection — voir
    # _target_protection_from_matrix (section 5). BUY : high de la bougie ;
    # SELL : low — le point le plus favorable réellement atteint, pas
    # seulement là où le prix a fini par clôturer.
    #
    # Première bougie suivie : elle peut avoir commencé AVANT l'exécution de
    # la position (ouverte en cours de bougie, ex: bougie H4 7h-11h, position
    # ouverte à 9h) — toute mèche antérieure à l'exécution doit être ignorée,
    # mais celle survenue APRÈS (ex: à 10h) doit compter normalement. On ne
    # peut donc pas se contenter du high/low de toute la bougie ni l'ignorer
    # en bloc : on va chercher le prix le plus favorable réellement atteint
    # depuis l'ouverture de la position (_post_execution_wick, ticks ou M1).
    close_pct = _price_to_pct(close, entry, tp)
    candle_open = int(candle["time"])
    candle_close = candle_open + TIMEFRAME_SECONDS[timeframe]
    if is_first_candle:
        since_ts = max(int(pos.time), candle_open)
        high_extreme, low_extreme = _post_execution_extremes(m, pos.symbol, since_ts, candle_close)
        favorable_extreme = high_extreme if is_buy else low_extreme
        adverse_extreme = low_extreme if is_buy else high_extreme
        # Ni ticks ni M1 disponibles pour confirmer ce qui s'est passé APRÈS
        # l'exécution (historique broker trop court) -> repli prudent, comme
        # avant ce correctif : on ignore la mèche/l'excursion entière (equivaut
        # à ne compter QUE la clôture) plutôt que de risquer de compter un
        # mouvement antérieur à l'exécution qu'on ne peut pas vérifier.
        wick_pct = _price_to_pct(favorable_extreme, entry, tp) if favorable_extreme is not None else close_pct
        candle_mae_pct = _price_to_pct(adverse_extreme, entry, tp) if adverse_extreme is not None else close_pct
    else:
        wick_extreme = float(candle["high"]) if is_buy else float(candle["low"])
        adverse_extreme = float(candle["low"]) if is_buy else float(candle["high"])
        wick_pct = _price_to_pct(wick_extreme, entry, tp)
        candle_mae_pct = _price_to_pct(adverse_extreme, entry, tp)

    rejection_pct = (wick_pct - close_pct) if (wick_pct is not None and close_pct is not None) else None

    # MFE/MAE (excursions favorable/défavorable MAXIMALES sur toute la durée
    # suivie, pas juste cette bougie) — données d'observation pures pour le
    # Journal statistique, ne participent à AUCUNE décision de déplacement du
    # SL (seule _target_protection_from_matrix décide, inchangée). Cumulées
    # sur le doc parent, mises à jour sur l'écriture déjà existante ci-dessous
    # (zéro écriture Firestore supplémentaire).
    mfe_pct = tracked.get("mfe_pct") if tracked else None
    if wick_pct is not None:
        mfe_pct = wick_pct if mfe_pct is None else max(mfe_pct, wick_pct)
    mae_pct = tracked.get("mae_pct") if tracked else None
    if candle_mae_pct is not None:
        mae_pct = candle_mae_pct if mae_pct is None else min(mae_pct, candle_mae_pct)

    # Numéro de bougie depuis l'ouverture (1 = la toute première analysée) —
    # stocké pour éviter de recompter l'historique à chaque lecture.
    candle_index = (tracked.get("candle_count", 0) if tracked else 0) + 1

    candidate = _target_protection_from_matrix(close_pct, wick_pct)
    new_protection = _max_protection(previous_protection, candidate)
    is_new_stage = _protection_rank(new_protection) > _protection_rank(previous_protection)

    # Le déplacement réel du SL est tenté AVANT de construire/notifier le
    # message — jamais après. Avant ce correctif, le message était envoyé
    # en supposant que le déplacement allait réussir, pendant que la
    # tentative réelle n'avait lieu qu'ensuite : une notif pouvait annoncer
    # "le SL est passé à X%" alors que l'ordre venait d'échouer (ou que
    # DRY_RUN l'avait juste simulé), sans que rien n'ait réellement bougé.
    outcome = None
    if is_new_stage:
        sl_price = _sl_price(entry, levels, new_protection)
        outcome = _move_sl(m, ticket, pos.symbol, tp, sl_price)
        if outcome == "moved":
            _update_current_sl(db, ticket, sl_price)

    # Un échec réel (ordre rejeté) ne doit PAS faire avancer la protection
    # connue : sans ce garde-fou, le système abandonnerait silencieusement
    # et ne retenterait plus jamais ce palier, alors que c'est justement
    # celui qui protège la position. Une simulation DRY_RUN, elle, doit
    # progresser normalement — c'est le comportement attendu de ce mode.
    current_protection = new_protection if (is_new_stage and outcome != "failed") else previous_protection
    target_protection = new_protection if is_new_stage else None

    trigger_reason = _trigger_reason(close_pct, wick_pct, is_new_stage, new_protection)
    trigger_code = _trigger_code(close_pct, wick_pct, is_new_stage, new_protection)
    action_status = outcome if is_new_stage else "no_change"
    stage95_now = close_pct is not None and close_pct >= 95

    analysis = {
        "wick_pct": wick_pct,
        "close_pct": close_pct,
        "rejection_pct": rejection_pct,
        "mfe_pct": mfe_pct,
        "mae_pct": mae_pct,
        "candle_count": candle_index,
        "candle_time": candle_open,
        "candle_open": float(candle["open"]),
        "candle_high": float(candle["high"]),
        "candle_low": float(candle["low"]),
        "candle_close": close,
        "previous_protection": previous_protection,
        "target_protection": target_protection,
        "current_protection": current_protection,
        "trigger_reason": trigger_reason,
        "trigger_code": trigger_code,
        "action_status": action_status,
        "last_analysis_at": int(time.time()),
        "next_candle_close_at": next_candle_close_at,
        "stage95_alerted": stage95_already_alerted or stage95_now,
    }
    db.collection("trailing_levels").document(str(ticket)).update(analysis)

    message = _build_message(close, pos.sl, entry, levels, is_buy, new_protection, is_new_stage, outcome)
    _log_report(db, ticket, message, int(time.time()), analysis=analysis)
    notify(
        f"mymt5 — suivi position {ticket}",
        _push_message(pos.symbol, direction, timeframe, previous_protection, current_protection, outcome),
    )
    # Alerte distincte, UNE SEULE fois (jamais répétée bougie après bougie) —
    # dès que la clôture atteint 95%, quelle que soit la protection déjà en
    # place (elle peut l'avoir été bien avant, via un rejet à mèche élevée).
    if stage95_now and not stage95_already_alerted:
        notify(f"mymt5 — palier 95% ({ticket})", _stage95_alert_message(pos.symbol, timeframe))
    print(f"[TRAILING] ticket {ticket} : {message}")


def check_trailing_stop(db):
    """Point d'entrée appelé depuis la boucle de mt5_status.py. Détecte les
    positions fermées et un SL modifié en dehors du bot à chaque tour
    (~10s), et — une fois par nouvelle bougie H1/H4 — rapporte + trail
    chaque position suivie de ce timeframe."""
    m = ensure_mt5()
    if m is None:
        return

    tracked_docs = list(db.collection("trailing_levels").where(filter=FieldFilter("closed", "==", False)).stream())
    _check_closed(db, m, tracked_docs)
    _check_sl_drift(db, m, tracked_docs)

    for timeframe in ELIGIBLE_TIMEFRAMES:
        # Aucune horloge consultée ici, ni système ni broker : on compare
        # juste l'heure d'ouverture de la bougie courante à la dernière
        # valeur vue. Dès qu'elle change, une nouvelle bougie vient de
        # s'ouvrir — donc position 1 (_last_closed_candle) est déjà
        # complète par construction, pas de délai de sécurité à calculer.
        # Immunisé par nature contre tout décalage de fuseau/broker (voir
        # le bug corrigé juste avant ce commentaire).
        current_time = _current_candle_time(m, timeframe)
        if current_time is None:
            continue
        if _last_processed_candle_time.get(timeframe) == current_time:
            continue  # déjà traité pour cette bougie

        _last_processed_candle_time[timeframe] = current_time
        next_candle_close_at = current_time + TIMEFRAME_SECONDS[timeframe]

        # Une bougie par symbole DISTINCT réellement en position à ce
        # timeframe (pas une par position) — EURJPY/GBPJPY ont chacune leur
        # propre close, jamais celui de PRICE_SYMBOL. Pas de filtre symbol=
        # sur positions_get() : le ticket (clé Firestore) fait le tri, pas
        # le symbole — une position suivie sur n'importe quel symbole est
        # détectée.
        candles_by_symbol = {}
        for pos in m.positions_get() or ():
            if _resolve_timeframe(db, pos.ticket, pos.comment) != timeframe:
                continue
            if pos.symbol not in candles_by_symbol:
                candles_by_symbol[pos.symbol] = _last_closed_candle(m, timeframe, pos.symbol)
            candle = candles_by_symbol.get(pos.symbol)
            if candle is None:
                continue
            _process_position(db, m, pos, candle, timeframe, next_candle_close_at)
