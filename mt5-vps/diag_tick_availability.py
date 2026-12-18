"""
diag_tick_availability.py — Diagnostic LECTURE SEULE pour l'étude de
faisabilité "Shadow Trading" (section 6 de "Évolution du journal de trading
et collecte statistique permanente"). Ne fait QUE lire l'historique MT5 déjà
disponible côté broker : aucune écriture Firestore, aucun ordre, aucun appel
réseau hors MT5. À exécuter manuellement sur le VPS (ce Mac n'a pas accès à
un terminal MT5) — coller le rapport texte produit dans la conversation.

Teste, pour USDJPY/EURJPY/GBPJPY, sur des fenêtres glissantes de 1/7/30
jours se terminant maintenant :
  - copy_ticks_range (granularité tick, bid/ask) : nombre de ticks, premier
    et dernier horodatage réellement renvoyés (peut être plus court que la
    fenêtre demandée si l'historique broker ne remonte pas aussi loin).
  - copy_rates_range en M1 (bougies minute) : nombre de bougies, mêmes
    bornes réelles, pour comparer la profondeur disponible par rapport aux
    ticks.

Objectif : identifier si/depuis quand les données tick disposent d'assez de
profondeur pour envisager un moteur de simulation (Shadow Trading) plus
tard — PAS d'implémenter ce moteur ici, et aucun scénario virtuel ne doit
jamais pouvoir envoyer un ordre réel.
"""

import sys
import time
from datetime import datetime, timezone

from mt5_client import ensure_mt5
from rrp_guard import SYMBOL_RRP_RANGES

SYMBOLS = tuple(SYMBOL_RRP_RANGES.keys())
WINDOWS_DAYS = (1, 7, 30)


def _fmt_ts(ts):
    if ts is None:
        return "—"
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _check_ticks(m, symbol, since_ts, until_ts):
    ticks = m.copy_ticks_range(symbol, since_ts, until_ts, m.COPY_TICKS_ALL)
    if ticks is None or len(ticks) == 0:
        return {"count": 0, "first": None, "last": None}
    times = [int(t["time"]) for t in ticks]
    return {"count": len(ticks), "first": min(times), "last": max(times)}


def _check_m1(m, symbol, since_ts, until_ts):
    bars = m.copy_rates_range(symbol, m.TIMEFRAME_M1, since_ts, until_ts)
    if bars is None or len(bars) == 0:
        return {"count": 0, "first": None, "last": None}
    times = [int(b["time"]) for b in bars]
    return {"count": len(bars), "first": min(times), "last": max(times)}


def run():
    m = ensure_mt5()
    if m is None:
        print("ERREUR : connexion MT5 indisponible — lance ce script directement sur le VPS.")
        sys.exit(1)

    now = int(time.time())
    lines = []
    lines.append("=== Diagnostic disponibilité tick/M1 — Shadow Trading (lecture seule) ===")
    lines.append(f"Généré le {_fmt_ts(now)}\n")

    for symbol in SYMBOLS:
        info = m.symbol_info(symbol)
        if info is None or not m.symbol_select(symbol, True):
            lines.append(f"--- {symbol} : symbole introuvable/non sélectionnable sur ce compte, ignoré ---\n")
            continue

        lines.append(f"--- {symbol} ---")
        for days in WINDOWS_DAYS:
            since_ts = now - days * 86400
            ticks = _check_ticks(m, symbol, since_ts, now)
            m1 = _check_m1(m, symbol, since_ts, now)
            lines.append(f"  Fenêtre {days}j (depuis {_fmt_ts(since_ts)}) :")
            lines.append(
                f"    Ticks : {ticks['count']} reçus"
                + (f", de {_fmt_ts(ticks['first'])} à {_fmt_ts(ticks['last'])}" if ticks["count"] else "")
            )
            lines.append(
                f"    M1    : {m1['count']} bougies"
                + (f", de {_fmt_ts(m1['first'])} à {_fmt_ts(m1['last'])}" if m1["count"] else "")
            )
        lines.append("")

    report = "\n".join(lines)
    print(report)

    with open("diag_tick_availability_report.txt", "w") as f:
        f.write(report)
    print("Rapport aussi écrit dans diag_tick_availability_report.txt (local, pas Firestore).")


if __name__ == "__main__":
    run()
