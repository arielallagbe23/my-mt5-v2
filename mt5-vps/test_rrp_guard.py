#!/usr/bin/env python3
"""
test_rrp_guard.py — Vérifie le verrou de sécurité RRP par actif (rrp_guard.py) :
l'intervalle propre à chaque symbole (SYMBOL_RRP_RANGES), le blocage d'un RRP
absent/invalide ou d'un symbole non configuré, et que record_block() trace +
notifie sans jamais le faire deux fois pour la même tentative.

Script jetable à asserts simples (même convention que test_notify.py) — pas
de framework de test dans ce projet.
"""

from rrp_guard import SYMBOL_RRP_RANGES, guard_rrp, record_block

assert SYMBOL_RRP_RANGES["USDJPY"] == (0.80, 1.83), f"USDJPY a changé sans mettre à jour ce test : {SYMBOL_RRP_RANGES['USDJPY']}"
assert SYMBOL_RRP_RANGES["EURJPY"] == (0.80, 1.83), f"EURJPY a changé sans mettre à jour ce test : {SYMBOL_RRP_RANGES['EURJPY']}"
assert SYMBOL_RRP_RANGES["GBPJPY"] == (0.80, 1.71), f"GBPJPY a changé sans mettre à jour ce test : {SYMBOL_RRP_RANGES['GBPJPY']}"

# --- Achat (SL < entrée < TP) : chaque RRP de la table, pour chaque actif.
# Entrée = 0.0 et risque = 1.0 (SL = -1.0) pour que TP = RRP EXACTEMENT, sans
# aucune erreur d'arrondi flottant d'addition/soustraction à reconstruire —
# sinon un couple (entrée, SL, TP) réaliste (ex: 100.0 + 0.80) peut retomber
# à 0.7999999999999972 après soustraction et fausser le test, pas le verrou
# lui-même (voir compute_rrp, qui ne fait qu'une division sur les valeurs
# données telles quelles). ---
ENTRY = 0.0
SL = -1.0  # risque = 1.0 -> TP = RRP exactement


def buy_tp_for_rrp(rrp):
    return rrp


# USDJPY et EURJPY partagent le même intervalle (0,80-1,83) — même table.
for symbol in ("USDJPY", "EURJPY"):
    for rrp, expected_allowed in [
        (0.50, False),
        (0.79, False),
        (0.799, False),
        (0.80, True),
        (0.90, True),
        (1.00, True),
        (1.50, True),
        (1.83, True),
        (1.831, False),
        (1.84, False),
        (2.00, False),
    ]:
        tp = buy_tp_for_rrp(rrp)
        result = guard_rrp(ENTRY, SL, tp, symbol=symbol)
        allowed = result is None
        assert allowed == expected_allowed, f"{symbol} RRP {rrp} : attendu allowed={expected_allowed}, obtenu {allowed}"
        if not allowed:
            assert result["rrpBlocked"] is True
            assert abs(result["rrp"] - rrp) < 1e-9
        print(f"[OK] {symbol} RRP {rrp} -> {'autorisé' if allowed else 'bloqué'}")

# GBPJPY : même borne basse (0,80), mais borne haute différente (1,71 au
# lieu de 1,83) — 1,75 est autorisé pour USDJPY/EURJPY mais bloqué ici.
for rrp, expected_allowed in [
    (0.50, False),
    (0.79, False),
    (0.80, True),
    (1.00, True),
    (1.71, True),
    (1.711, False),
    (1.75, False),
    (1.83, False),
    (2.00, False),
]:
    tp = buy_tp_for_rrp(rrp)
    result = guard_rrp(ENTRY, SL, tp, symbol="GBPJPY")
    allowed = result is None
    assert allowed == expected_allowed, f"GBPJPY RRP {rrp} : attendu allowed={expected_allowed}, obtenu {allowed}"
    print(f"[OK] GBPJPY RRP {rrp} -> {'autorisé' if allowed else 'bloqué'}")

# --- Vente (SL > entrée > TP), même intervalle, sens inversé. ---
sell_entry, sell_sl = 0.0, 1.0  # risque = 1.0, mêmes raisons qu'au-dessus
for symbol, rrp, expected_allowed in [
    ("USDJPY", 0.79, False),
    ("USDJPY", 0.80, True),
    ("USDJPY", 1.83, True),
    ("USDJPY", 1.831, False),
    ("GBPJPY", 1.71, True),
    ("GBPJPY", 1.75, False),
]:
    tp = -rrp
    result = guard_rrp(sell_entry, sell_sl, tp, symbol=symbol)
    allowed = result is None
    assert allowed == expected_allowed, f"Vente {symbol} RRP {rrp} : attendu {expected_allowed}, obtenu {allowed}"
print("[OK] Vente : bornes symétriques correctes, par actif")

# --- RRP absent ou invalide : bloqué par sécurité, pas une exception. ---
for entry, sl, tp, label in [
    (100.0, 99.0, None, "TP manquant"),
    (100.0, None, 101.0, "SL manquant"),
    (100.0, 100.0, 101.0, "SL == entrée (risque nul)"),
    ("abc", 99.0, 101.0, "entrée non numérique"),
]:
    result = guard_rrp(entry, sl, tp, symbol="USDJPY")
    assert result is not None, f"{label} : aurait dû être bloqué"
    assert result["rrp"] is None
    print(f"[OK] {label} -> bloqué (RRP indisponible)")

# --- Symbole absent de SYMBOL_RRP_RANGES (y compris non précisé) : bloqué,
# pas d'approximation silencieuse avec un range jamais validé pour lui. ---
for symbol in (None, "XAUUSD", "AUDUSD"):
    result = guard_rrp(ENTRY, SL, 1.00, symbol=symbol)
    assert result is not None, f"symbole {symbol} non configuré aurait dû être bloqué"
    assert result["rrpBlocked"] is True
print("[OK] Symbole non configuré -> bloqué (aucun range par défaut)")

# --- Pas d'arrondi avant comparaison : juste sous/au-dessus de CHAQUE borne,
# même à une distance infime (vérifié sur GBPJPY, bornes différentes de USDJPY). ---
epsilon = 1e-6
min_rrp, max_rrp = SYMBOL_RRP_RANGES["GBPJPY"]
assert guard_rrp(ENTRY, SL, buy_tp_for_rrp(min_rrp - epsilon), symbol="GBPJPY") is not None
assert guard_rrp(ENTRY, SL, buy_tp_for_rrp(min_rrp + epsilon), symbol="GBPJPY") is None
assert guard_rrp(ENTRY, SL, buy_tp_for_rrp(max_rrp - epsilon), symbol="GBPJPY") is None
assert guard_rrp(ENTRY, SL, buy_tp_for_rrp(max_rrp + epsilon), symbol="GBPJPY") is not None
print("[OK] Comparaison sans arrondi correcte au voisinage immédiat des deux bornes (GBPJPY)")


# --- record_block() : trace Firestore + notification, dédoublonnée par
# attempt_key — sans toucher au vrai Firestore ni au vrai pipeline de notif
# (mock minimal, comme le reste du projet teste ses fonctions pures). ---
class _FakeCollection:
    def __init__(self):
        self.added = []

    def add(self, data):
        self.added.append(data)


class _FakeDb:
    def __init__(self):
        self._collections = {}

    def collection(self, name):
        return self._collections.setdefault(name, _FakeCollection())


_notify_calls = []


def _fake_notify(title, body):
    _notify_calls.append((title, body))
    return True


import rrp_guard as _rrp_guard_module

_rrp_guard_module.notify = _fake_notify

db = _FakeDb()
record_block(db, symbol="USDJPY", timeframe="H4", rrp=2.10, entry=150.0, sl=149.0, tp=152.1, mode="tache_programmee", attempt_key="task-1")
assert len(db.collection("rrp_blocked_attempts").added) == 1
assert len(_notify_calls) == 1
assert _notify_calls[0][0] == "USDJPY — Position refusée"
assert "RRP demandé : 2,10" in _notify_calls[0][1]
assert "0,80 – 1,83" in _notify_calls[0][1]
print("[OK] record_block : trace + notification envoyées pour une nouvelle tentative (USDJPY)")

# Même attempt_key rejoué (ex: boucle de polling qui réévalue la même tâche
# en attente) -> ni trace ni notification supplémentaires.
record_block(db, symbol="USDJPY", timeframe="H4", rrp=2.10, entry=150.0, sl=149.0, tp=152.1, mode="tache_programmee", attempt_key="task-1")
assert len(db.collection("rrp_blocked_attempts").added) == 1, "ne doit pas re-tracer la même tentative"
assert len(_notify_calls) == 1, "ne doit pas re-notifier la même tentative"
print("[OK] record_block : dédoublonné correctement pour une tentative déjà notifiée")

# Une tentative différente (nouvel attempt_key) doit, elle, repasser — sur
# GBPJPY cette fois, avec son propre range dans le texte de notification.
record_block(db, symbol="GBPJPY", timeframe="H1", rrp=1.95, entry=151.0, sl=150.0, tp=152.95, mode="ordre_manuel", attempt_key="task-2")
assert len(db.collection("rrp_blocked_attempts").added) == 2
assert len(_notify_calls) == 2
assert _notify_calls[1][0] == "GBPJPY — Position refusée"
assert "RRP demandé : 1,95" in _notify_calls[1][1]
assert "0,80 – 1,71" in _notify_calls[1][1]
print("[OK] record_block : une tentative différente notifie bien à nouveau, avec le range propre à GBPJPY")

print("\nTous les tests du verrou RRP sont passés.")
