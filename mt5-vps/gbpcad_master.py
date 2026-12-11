#!/usr/bin/env python3
"""
gbpcad_master.py — Process autonome pour un compte dédié à GBPCAD, totalement
détaché du pipeline USDJPY (mt5_status.py / tasks.py / mirror_follower.py) :
aucun import de ces fichiers, aucune collection Firestore partagée avec eux
(sauf vps_status, déjà une collection générique multi-comptes — main/account2/
account3 y ont chacun leur propre doc, en ajouter un ici ne touche à aucune
donnée USDJPY existante). Connecté à SON PROPRE terminal MT5, jamais celui de
MASTER ni d'un suppléant.

Étape 1 (ce fichier, pour l'instant) : connexion MT5 + heartbeat de statut
uniquement, pour valider que le compte/terminal sont bien reliés avant d'y
brancher la logique de tâches (prochaine étape, pas encore faite — ce process
n'évalue et n'exécute encore aucune tâche).

À lancer comme un process à part entière (`python gbpcad_master.py`), connecté
à un terminal MT5 dédié (jamais le même que MASTER ou un suppléant USDJPY —
un terminal ne peut être connecté qu'à un compte à la fois).

Config dédiée (fichiers locaux dans ce même dossier, jamais commités — même
régime que cron_secret.txt/follower_terminal_path.txt) :
  gbpcad_id.txt            — identifiant Firestore de ce compte (défaut "gbpcad")
  gbpcad_terminal_path.txt — chemin complet vers le terminal64.exe de CE compte (obligatoire)
  gbpcad_dry_run.txt       — "true" (défaut) ou "false" — indépendant du DRY_RUN des autres comptes

Pré-requis Firestore (comme pour les autres comptes) :
  vps_status/{gbpcad_id}.accounts.{login}.account_size — maintenu à la main
  dans Firestore, jamais écrit par ce script.
"""

import os
import sys
import time
import traceback

from mt5_client import ensure_mt5

# Windows ouvre souvent la console avec l'ancien codepage (cp1252) — voir la
# même note dans mt5_status.py/mirror_follower.py pour le détail.
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

_DIR = os.path.dirname(os.path.abspath(__file__))


def _read(name, default=None):
    path = os.path.join(_DIR, name)
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8-sig") as f:
        return f.read().strip()


# Variable d'env prioritaire sur le fichier local — même raison que
# mirror_follower.py : permet de lancer plusieurs instances distinctes depuis
# run_all.py sans qu'elles se marchent dessus.
GBPCAD_ID = os.environ.get("GBPCAD_ID") or _read("gbpcad_id.txt") or "gbpcad"
TERMINAL_PATH = os.environ.get("GBPCAD_TERMINAL_PATH") or _read("gbpcad_terminal_path.txt")
DRY_RUN = (os.environ.get("GBPCAD_DRY_RUN") or _read("gbpcad_dry_run.txt") or "true").strip().lower() != "false"
POLL_INTERVAL = float(os.environ.get("POLL_INTERVAL", "10"))
SA_PATH = os.path.join(_DIR, "service-account.json")

SYMBOL = "GBPCAD"

STATUS_HEARTBEAT_SECONDS = 60
_last_published_status = None
_last_published_status_ts = 0


def _publish_own_status(db, m):
    """Même logique que _publish_own_status dans mirror_follower.py : n'écrit
    que si login/online a changé, ou au moins toutes les
    STATUS_HEARTBEAT_SECONDS — pas à chaque tour de boucle (~10s)."""
    global _last_published_status, _last_published_status_ts
    ai = m.account_info()
    if ai is None:
        return

    current = {"login": ai.login, "online": True}
    now = time.time()
    if current == _last_published_status and (now - _last_published_status_ts) < STATUS_HEARTBEAT_SECONDS:
        return

    db.collection("vps_status").document(GBPCAD_ID).set({
        **current,
        "vps_id": GBPCAD_ID,
        "equity": ai.equity,
        "currency": ai.currency,
        "server": ai.server,
        "ts": int(now),
    }, merge=True)
    _last_published_status = current
    _last_published_status_ts = now


def run(db):
    m = ensure_mt5(path=TERMINAL_PATH)
    if m is None:
        print("[GBPCAD] MT5 indisponible, réessai au prochain tour")
        return
    m.symbol_select(SYMBOL, True)
    _publish_own_status(db, m)


if __name__ == "__main__":
    from google.cloud import firestore

    if not TERMINAL_PATH:
        raise SystemExit(
            "[ERREUR] gbpcad_terminal_path.txt manquant — chemin complet vers le "
            "terminal64.exe de ce compte requis."
        )
    if not os.path.exists(SA_PATH):
        raise SystemExit(f"[ERREUR] {SA_PATH} introuvable.")

    db = firestore.Client.from_service_account_json(SA_PATH)
    print(f"[BOOT] GBPCAD_ID={GBPCAD_ID} | terminal={TERMINAL_PATH} | dry_run={DRY_RUN} | poll={POLL_INTERVAL}s")

    while True:
        try:
            run(db)
        except Exception:
            print("[LOOP] erreur :")
            traceback.print_exc()
        time.sleep(POLL_INTERVAL)
