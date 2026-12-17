"""
tasks.py — Scan et exécution des tâches de trading dues (le cœur de
l'automatisation). C'est la seule partie du VPS qui agit de son propre chef,
sans qu'on le lui demande — tout le reste (on_demand.py) ne fait que répondre.

Publie aussi un signal (task_signals/{taskId}, voir _publish_task_signal) dès
qu'une condition de tâche est remplie — pour le multi-actifs, où un compte
suppléant peut vouloir trader un symbole que MASTER lui-même ne trade jamais
(donc rien à mirroiter côté mirror_publish.py/mirror_follower.py, qui ne
copient qu'une position déjà ouverte sur MASTER).
"""

import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from google.cloud.firestore_v1.base_query import FieldFilter

from config import DRY_RUN, MAGIC, PRICE_SYMBOL, VPS_ID
from mt5_client import ensure_mt5
from notify import notify
from rrp_guard import guard_rrp, record_block
from scenarios import evaluate_task

# Spread (ask - bid) au-delà duquel on attend plutôt que d'agir — un spread
# anormalement large (typiquement au rollover, vers 23h) signale des
# conditions de marché instables. 0.005 = ~0.5 pip sur USDJPY.
MAX_SPREAD = 0.005
SPREAD_WAIT_TIMEOUT_SECONDS = 60 * 60

# task_id -> horodatage UTC du premier tour où la condition était remplie
# mais le spread trop large — pour abandonner après SPREAD_WAIT_TIMEOUT_SECONDS
# plutôt que d'attendre indéfiniment. En mémoire seulement (comme les autres
# suivis de ce type dans le projet) : un redémarrage du process relance
# simplement le délai, sans conséquence réelle.
_spread_wait_started = {}


def _account_size(db, login):
    """Lit le capital de référence fixe (PAS l'équité live) depuis
    vps_status/{VPS_ID}.accounts.{login}.account_size — un champ maintenu
    manuellement dans Firestore, jamais écrit par ce script.

    `login` doit venir de la connexion MT5 LIVE (m.account_info().login),
    jamais du champ vps_status/{VPS_ID}.login mis en cache — ce dernier
    n'est réécrit que sur demande ponctuelle de l'app (status_request) et
    peut rester périmé un moment après un changement de compte/terminal,
    ce qui a déjà fait planter le calcul du lot (login introuvable dans
    accounts -> account_size manquant -> lot None)."""
    doc = db.collection("vps_status").document(VPS_ID).get()
    if not doc.exists:
        return None
    data = doc.to_dict()
    entry = (data.get("accounts") or {}).get(str(login)) or {}
    return entry.get("account_size")


def _publish_task_signal(db, task_id, symbol, result):
    """Publie un signal de déclenchement de tâche (symbole + entrée/SL/TP),
    indépendamment de ce que MASTER fait ensuite sur son propre compte
    (DRY_RUN, échec d'ordre, marché fermé...) — mécanisme de diffusion
    DIRECTE aux comptes qui suivent cette paire, à ne pas confondre avec le
    miroir USDJPY (mirror_publish.py) qui copie une position DÉJÀ OUVERTE
    sur MASTER : ici, MASTER peut très bien ne jamais trader lui-même ce
    symbole.

    Le lot n'est PAS inclus : chaque compte le recalculera avec SA propre
    stratégie de risque le moment venu (même principe que
    compute_follower_lot_by_strategy côté miroir). set() sur l'ID de la
    tâche est idempotent — republier le même contenu si ce tour est
    retenté (ex: attente de spread) n'a aucun effet de bord.

    Côté consommateur (mirror_follower.py, _execute_task_signal) : lit
    task_signals, vérifie account_settings/{vpsId}.symbols.{symbol}.enabled
    avant d'exécuter quoi que ce soit — même garde-fou appliqué ici même à
    MASTER, voir _symbol_enabled plus bas."""
    db.collection("task_signals").document(task_id).set({
        "taskId": task_id,
        "symbol": symbol,
        "orderType": result["orderType"],
        "entry": result["entry"],
        "sl": result["sl"],
        "tp": result["tp"],
        "ts": int(time.time() * 1000),
    })


def _symbol_enabled(db, vps_id, symbol):
    """Un symbole autre que PRICE_SYMBOL (USDJPY, toujours activé — legacy,
    pas de case à cocher) n'est tradé sur CE compte que si
    account_settings/{vps_id}.symbols.{symbol}.enabled est explicitement à
    true (opt-in, voir Mes comptes) — MASTER n'est pas un cas à part :
    appliqué ici même à VPS_ID, pour que MASTER n'ouvre pas de position sur
    un symbole qu'il n'a pas lui-même activé, même s'il reste celui qui
    évalue la condition et publie le signal pour les comptes qui, eux,
    l'ont activé. Équivalent Python de resolveSymbolSettings
    (server/src/routes/account.js), dupliqué côté suppléant dans
    mirror_follower.py (_resolve_symbol_settings) — processus séparés, pas
    de module Firestore partagé."""
    if symbol == PRICE_SYMBOL:
        return True
    doc = db.collection("account_settings").document(vps_id).get()
    if not doc.exists:
        return False
    return bool((doc.to_dict().get("symbols") or {}).get(symbol, {}).get("enabled", False))


def _report_and_delete(db, ref, task_id, task, reason, now_ms, skip_notify=False):
    """Une tâche dont l'heure est passée mais dont la condition n'a pas été
    remplie n'a plus d'utilité à rester dans "tasks" — plutôt que de
    l'accumuler pour que l'utilisateur la supprime lui-même, on écrit un
    petit rapport (execution_reports) et on supprime la tâche.

    skip_notify=True quand l'appelant a déjà envoyé SA propre notification
    pour cette même tentative (ex: record_block() du verrou RRP) — pour ne
    jamais en envoyer deux pour un seul événement."""
    db.collection("execution_reports").add({
        "userId": task.get("userId"),
        "taskId": task_id,
        "symbol": task.get("symbol") or PRICE_SYMBOL,
        "scenario": task.get("scenario"),
        "timeframe": task.get("timeframe"),
        "executionTime": task.get("executionTime"),
        "reason": reason,
        "archived": False,
        "createdAt": now_ms,
    })
    if not skip_notify:
        notify(
            "mymt5 — position non ouverte",
            f"{task.get('scenario')} {task.get('timeframe')} : condition non remplie ({reason})",
        )
    ref.delete()


def check_due_tasks(db):
    """Scanne les tâches Firestore encore en attente (status "pending") et
    exécute celles dont l'heure est passée. Une fois traitée (dry-run ou réel),
    _execute_task change le status ("dry_run_done"/"done") donc une tâche ne
    ressort plus de cette requête au tour suivant — pas besoin de dédoublonnage
    explicite ici.

    Note timing : `executionTime` est saisi via un sélecteur datetime-local côté
    app, donc sans fuseau horaire — cette chaîne "naïve" représente l'heure
    locale de Paris telle que vue par l'utilisateur (pas UTC). On la rend
    explicite en lui assignant Europe/Paris avant de comparer à l'heure réelle.
    """
    now_utc = datetime.now(timezone.utc)

    for doc in db.collection("tasks").where(filter=FieldFilter("status", "==", "pending")).stream():
        task = doc.to_dict()
        exec_raw = task.get("executionTime")
        if not exec_raw:
            continue

        try:
            exec_dt = datetime.fromisoformat(exec_raw)
        except ValueError:
            continue

        if exec_dt.tzinfo is None:
            # Saisi via le sélecteur datetime-local de l'app : heure de Paris,
            # sans indicateur de fuseau.
            exec_dt = exec_dt.replace(tzinfo=ZoneInfo("Europe/Paris"))
        target_dt = exec_dt.astimezone(timezone.utc)

        if now_utc < target_dt:
            continue  # pas encore l'heure

        _execute_task(db, doc.reference, doc.id, task, target_dt)


def _execute_task(db, ref, task_id, task, target_dt):
    """Exécute une tâche due : récupère la bougie de référence via MT5, évalue
    le scénario, puis notifie (DRY_RUN) ou place réellement l'ordre.

    Le statut passe à "done" JUSTE AVANT d'appeler order_send() (pas après) :
    si le process plantait entre l'envoi de l'ordre et l'écriture Firestore,
    la tâche resterait "pending" et serait retentée au tour suivant — donc
    potentiellement exécutée une deuxième fois pour de vrai. En marquant
    "done" d'abord, une éventuelle erreur après order_send() ne fait perdre
    que le ticket/l'erreur dans le résultat (mineur, visible dans les logs),
    jamais un doublon d'ordre réel.
    """
    m = ensure_mt5()
    if m is None:
        print(f"[TASK] {task_id} : MT5 indisponible, réessai au prochain tour")
        return

    # Symbole propre à CETTE tâche (EURJPY/GBPJPY en plus de USDJPY) ; repli
    # sur PRICE_SYMBOL pour les tâches créées avant l'ajout de ce champ.
    symbol = task.get("symbol") or PRICE_SYMBOL
    timeframe = task.get("timeframe", "H1")
    tf_map = {"M15": m.TIMEFRAME_M15, "H1": m.TIMEFRAME_H1, "H4": m.TIMEFRAME_H4}
    tf = tf_map.get(timeframe, m.TIMEFRAME_H1)
    tf_minutes = {"M15": 15, "H1": 60, "H4": 240}.get(timeframe, 60)
    m.symbol_select(symbol, True)

    # --- 1a. Bougie qui SE TERMINE à l'heure fixée (ex: 23h-3h si target_dt=3h) :
    # son close (condition commune) et son low (Fibo 2 / golden zone). Même
    # logique que check_candle_request dans on_demand.py (voir son commentaire
    # sur pourquoi une plage plutôt qu'un point précis). ---
    closing_range_from = target_dt - timedelta(minutes=tf_minutes * 3)
    closing_range_to = target_dt - timedelta(seconds=1)
    closing_rates = m.copy_rates_range(symbol, tf, closing_range_from, closing_range_to)
    if closing_rates is None or len(closing_rates) == 0:
        # On NE marque PAS la tâche "done" ici : elle reste "pending" et sera
        # retentée au prochain tour de boucle (~10s), au cas où MT5 n'a
        # simplement pas encore la donnée.
        print(f"[TASK] {task_id} : bougie de clôture introuvable, réessai au prochain tour")
        return
    closing_bar = closing_rates[-1]

    # --- 1b. Bougie qui COMMENCE à l'heure fixée (celle qui vient tout juste
    # de s'ouvrir) : son open (pour savoir où se situer dans la golden zone).
    # C'est une bougie DIFFÉRENTE de la précédente — pas juste son propre champ
    # "open".
    #
    # ATTENTION (bug corrigé) : on cherchait avant une bougie dont l'heure de
    # DÉBUT est exactement target_dt (copy_rates_range(target_dt, maintenant)).
    # Si target_dt ne tombe pas pile sur une frontière de la grille MT5 réelle
    # (décalage broker/DST), cette recherche ne trouve JAMAIS rien et la tâche
    # boucle indéfiniment (jusqu'à une pleine période de la timeframe, ex: 4h
    # en H4). Fix : on demande directement à MT5 la bougie courante par
    # POSITION (0 = la plus récente, potentiellement encore en formation) —
    # immunisé contre tout problème d'alignement de date, même logique que le
    # bug de frontière de bougie déjà corrigé pour la bougie de clôture. ---
    opening_rates = m.copy_rates_from_pos(symbol, tf, 0, 1)
    if opening_rates is None or len(opening_rates) == 0:
        print(f"[TASK] {task_id} : bougie d'ouverture introuvable, réessai au prochain tour")
        return
    opening_bar = opening_rates[0]

    # Garde-fou : si la bougie "courante" a démarré AVANT target_dt (marché
    # fermé depuis, pas encore de nouveau tick...), ce n'est pas encore la
    # bonne bougie — on retente au tour suivant plutôt que d'utiliser une
    # bougie périmée.
    if int(opening_bar["time"]) < int(target_dt.timestamp()):
        print(f"[TASK] {task_id} : bougie d'ouverture pas encore démarrée, réessai au prochain tour")
        return

    # lot_rate : taux JPY->USD utilisé par compute_lot_size (voir son
    # docstring) pour convertir la perte en devise du compte — PAS le close
    # de la paire tradée, sauf si c'est justement USDJPY (même chose par
    # construction). Pour EURJPY/GBPJPY, diviser par leur propre taux
    # donnerait une perte en EUR/GBP, pas en USD : il faut toujours le taux
    # USDJPY pour cette conversion, peu importe l'actif réellement tradé.
    if symbol == PRICE_SYMBOL:
        lot_rate = float(closing_bar["close"])
    else:
        lot_rate_tick = m.symbol_info_tick(PRICE_SYMBOL)
        lot_rate = float(lot_rate_tick.bid) if lot_rate_tick is not None else None

    candle = {
        "open": float(opening_bar["open"]),
        "close": float(closing_bar["close"]),
        "low": float(closing_bar["low"]),
        "high": float(closing_bar["high"]),
        "lot_rate": lot_rate,
    }

    # --- 2. Évaluation : est-ce que la condition du scénario est remplie ? ---
    account_size = _account_size(db, m.account_info().login)
    result = evaluate_task(task, candle, account_size)
    now_ms = int(time.time() * 1000)

    # --- Verrou RRP global (rrp_guard.py) : check de CONSTRUCTION. Buy/Sell
    # 1-4 l'ont déjà appliqué dans evaluate_task() ; ici on trace la
    # tentative + notifie (une seule fois par tâche, voir record_block) dès
    # qu'on la détecte, avant même de savoir si on est en DRY_RUN ou en réel.
    if result.get("rrpBlocked"):
        record_block(
            db,
            symbol=symbol,
            timeframe=timeframe,
            rrp=result.get("rrp"),
            entry=result.get("entry"),
            sl=result.get("sl"),
            tp=result.get("tp"),
            mode="tache_programmee",
            attempt_key=task_id,
        )

    # --- 2b. Condition remplie : on attend un spread correct avant d'agir,
    # en DRY_RUN comme en réel (pour que la simulation reflète fidèlement ce
    # qui se passerait réellement) — un spread anormalement large (typiquement
    # au rollover, vers 23h) n'est pas un bon moment pour entrer, même sur un
    # ordre différé. Ne fait rien ce tour-ci si trop large : la tâche reste
    # "pending" et sera retentée au tour suivant (~10s), jusqu'à
    # SPREAD_WAIT_TIMEOUT_SECONDS avant d'abandonner.
    if result["matched"]:
        tick = m.symbol_info_tick(symbol)
        spread = round(tick.ask - tick.bid, 5) if tick is not None else None
        if spread is None or spread > MAX_SPREAD:
            started = _spread_wait_started.setdefault(task_id, datetime.now(timezone.utc))
            waited_seconds = (datetime.now(timezone.utc) - started).total_seconds()
            if waited_seconds < SPREAD_WAIT_TIMEOUT_SECONDS:
                print(
                    f"[TASK] {task_id} : spread trop large ({spread}), en attente depuis "
                    f"{waited_seconds / 60:.1f} min, réessai au prochain tour"
                )
                return
            _spread_wait_started.pop(task_id, None)
            reason = f"spread resté au-dessus de {MAX_SPREAD} pendant plus de {SPREAD_WAIT_TIMEOUT_SECONDS // 60} min"
            _report_and_delete(db, ref, task_id, task, reason, now_ms)
            print(f"[TASK] {task_id} : abandon, {reason}")
            return
        _spread_wait_started.pop(task_id, None)
        _publish_task_signal(db, task_id, symbol, result)

        # Garde-fou multi-actifs : MASTER n'ouvre PAS de position sur son
        # propre compte si lui-même n'a pas activé ce symbole (voir
        # _symbol_enabled) — le signal ci-dessus a déjà été publié pour les
        # comptes qui, eux, l'ont activé, donc rien n'est perdu. USDJPY
        # n'est jamais concerné (toujours activé, comportement inchangé).
        if not _symbol_enabled(db, VPS_ID, symbol):
            notify(
                "mymt5 — signal diffusé",
                f"{symbol} {result['orderType']} @ {result['entry']} : MASTER n'a pas activé cette paire, "
                "aucune position ouverte sur ce compte (signal transmis aux comptes concernés)",
            )
            ref.update({
                "status": "dry_run_done" if DRY_RUN else "done",
                "result": result,
                "updatedAt": now_ms,
            })
            print(f"[TASK] {task_id} : signal publié pour {symbol}, MASTER n'a pas activé cette paire")
            return

    # --- 3a. Mode simulation (DRY_RUN, activé par défaut) : on notifie ce qui
    # AURAIT été fait, mais order_send n'est jamais appelé. ---
    if DRY_RUN:
        if result["matched"]:
            body = (
                f"[DRY-RUN] {result['orderType']} @ {result['entry']} "
                f"SL {result['sl']} TP {result['tp']} lot {result['lot']}"
            )
            notify("mymt5 — tâche évaluée (dry-run)", body)
            ref.update({"status": "dry_run_done", "result": result, "updatedAt": now_ms})
            print(f"[TASK] {task_id} (dry-run) : {result}")
        else:
            _report_and_delete(db, ref, task_id, task, result["reason"], now_ms, skip_notify=result.get("rrpBlocked", False))
            print(f"[TASK] {task_id} (dry-run) : non exécutée, rapport écrit ({result['reason']})")
        return

    # --- 3b. Mode réel : condition non remplie -> rien à envoyer à MT5, rapport + suppression ---
    if not result["matched"]:
        _report_and_delete(db, ref, task_id, task, result["reason"], now_ms, skip_notify=result.get("rrpBlocked", False))
        print(f"[TASK] {task_id} : non exécutée, rapport écrit ({result['reason']})")
        return

    # --- 3c. Mode réel : condition remplie -> on construit et envoie l'ordre MT5 ---
    info = m.symbol_info(symbol)
    if info is None:
        result["error"] = f"Symbole inconnu : {symbol}"
        ref.update({"status": "done", "result": result, "updatedAt": now_ms})
        notify("mymt5 — échec", result["error"])
        return

    order_type = m.ORDER_TYPE_SELL_LIMIT if result["orderType"] == "Sell Limit" else m.ORDER_TYPE_BUY_LIMIT
    request = {
        "action": m.TRADE_ACTION_PENDING,  # ordre en attente (Limit), pas un ordre au marché
        "symbol": symbol,
        "volume": float(result["lot"]),
        "type": order_type,
        "price": float(result["entry"]),
        "sl": float(result["sl"]),
        "tp": float(result["tp"]),
        "deviation": 20,
        "magic": MAGIC,  # identifiant pour repérer les ordres passés par ce script dans MT5
        "comment": f"task-{task_id}"[:28],  # commentaire MT5 limité à 28 caractères
        "type_time": m.ORDER_TIME_GTC,  # l'ordre reste actif jusqu'à annulation explicite
        "type_filling": m.ORDER_FILLING_RETURN,  # mode de remplissage requis pour un ordre en attente
    }

    # --- Verrou RRP global : seconde vérification, JUSTE AVANT l'envoi réel
    # (défense en profondeur — ne devrait normalement jamais se déclencher
    # puisque le check de construction, ci-dessus, a déjà filtré ce cas).
    preexec_block = guard_rrp(result["entry"], result["sl"], result["tp"], symbol=symbol)
    if preexec_block:
        record_block(
            db,
            symbol=symbol,
            timeframe=timeframe,
            rrp=preexec_block.get("rrp"),
            entry=result["entry"],
            sl=result["sl"],
            tp=result["tp"],
            mode="tache_programmee",
            attempt_key=f"{task_id}-preexec",
        )
        _report_and_delete(db, ref, task_id, task, preexec_block["reason"], now_ms, skip_notify=True)
        print(f"[TASK] {task_id} : bloqué par le verrou RRP juste avant l'envoi (défense en profondeur)")
        return

    # Marqué "done" AVANT l'envoi réel — voir la note dans la docstring.
    ref.update({"status": "done", "result": result, "updatedAt": now_ms})

    res = m.order_send(request)
    if res is not None and res.retcode == m.TRADE_RETCODE_MARKET_CLOSED:
        # Marché fermé (rollover ~23h, weekend...) : aucun ordre n'a été placé
        # (order_send a été rejeté, pas de risque de doublon), donc on annule
        # le marquage "done" fait plus haut et on retente au tour suivant.
        # Pas de timeout d'abandon ici contrairement au spread : c'est un ordre
        # en attente (Limit), pas urgent, et la fermeture est temporaire par
        # nature (le marché rouvre toujours) — pas de raison de renoncer.
        ref.update({"status": "pending", "result": None, "updatedAt": int(time.time() * 1000)})
        print(f"[TASK] {task_id} : marché fermé, réessai au prochain tour")
        return
    if res is None or res.retcode != m.TRADE_RETCODE_DONE:
        error = str(m.last_error()) if res is None else res.comment
        result["error"] = error
        notify("mymt5 — échec d'ordre", f"{result['orderType']} : {error}")
        print(f"[TASK] {task_id} : échec ordre : {error}")
    else:
        result["ticket"] = res.order
        notify(
            "mymt5 — ordre placé",
            f"{result['orderType']} @ {result['entry']} lot {result['lot']} (ticket {res.order})",
        )
        print(f"[TASK] {task_id} : ordre placé, ticket={res.order}")

    ref.update({"result": result, "updatedAt": int(time.time() * 1000)})
