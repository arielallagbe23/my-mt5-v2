#!/usr/bin/env python3
"""
test_rrp_guard.py — Vérifie le verrou de sécurité global RRP (rrp_guard.py) :
l'intervalle [MIN_RRP, MAX_RRP] imposé par la règle produit ("Verrou de
sécurité global RRP à 1,83", puis borne inférieure 0,80 ajoutée ensuite), le
blocage d'un RRP absent/invalide, et que record_block() trace + notifie sans
jamais le faire deux fois pour la même tentative.

Script jetable à asserts simples (même convention que test_notify.py) — pas
de framework de test dans ce projet.
"""

from rrp_guard import MIN_RRP, MAX_RRP, BLOCK_MESSAGE, guard_rrp, record_block

assert MIN_RRP == 0.80, f"MIN_RRP a changé sans mettre à jour ce test : {MIN_RRP}"
assert MAX_RRP == 1.83, f"MAX_RRP a changé sans mettre à jour ce test : {MAX_RRP}"

# --- Achat (SL < entrée < TP) : chaque RRP de la table "Tests obligatoires".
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
    result = guard_rrp(ENTRY, SL, tp)
    allowed = result is None
    assert allowed == expected_allowed, f"RRP {rrp} : attendu allowed={expected_allowed}, obtenu {allowed}"
    if not allowed:
        assert result["reason"] == BLOCK_MESSAGE
        assert result["rrpBlocked"] is True
        assert abs(result["rrp"] - rrp) < 1e-9
    print(f"[OK] RRP {rrp} -> {'autorisé' if allowed else 'bloqué'}")

# --- Vente (SL > entrée > TP), même intervalle, sens inversé. ---
sell_entry, sell_sl = 0.0, 1.0  # risque = 1.0, mêmes raisons qu'au-dessus
for rrp, expected_allowed in [(0.79, False), (0.80, True), (1.83, True), (1.831, False)]:
    tp = -rrp
    result = guard_rrp(sell_entry, sell_sl, tp)
    allowed = result is None
    assert allowed == expected_allowed, f"Vente RRP {rrp} : attendu {expected_allowed}, obtenu {allowed}"
print("[OK] Vente : bornes symétriques correctes")

# --- RRP absent ou invalide : bloqué par sécurité, pas une exception. ---
for entry, sl, tp, label in [
    (100.0, 99.0, None, "TP manquant"),
    (100.0, None, 101.0, "SL manquant"),
    (100.0, 100.0, 101.0, "SL == entrée (risque nul)"),
    ("abc", 99.0, 101.0, "entrée non numérique"),
]:
    result = guard_rrp(entry, sl, tp)
    assert result is not None, f"{label} : aurait dû être bloqué"
    assert result["rrp"] is None
    assert result["reason"] == BLOCK_MESSAGE
    print(f"[OK] {label} -> bloqué (RRP indisponible)")

# --- Pas d'arrondi avant comparaison : juste sous/au-dessus de CHAQUE borne,
# même à une distance infime. ---
epsilon = 1e-6
assert guard_rrp(ENTRY, SL, buy_tp_for_rrp(MIN_RRP - epsilon)) is not None
assert guard_rrp(ENTRY, SL, buy_tp_for_rrp(MIN_RRP + epsilon)) is None
assert guard_rrp(ENTRY, SL, buy_tp_for_rrp(MAX_RRP - epsilon)) is None
assert guard_rrp(ENTRY, SL, buy_tp_for_rrp(MAX_RRP + epsilon)) is not None
print("[OK] Comparaison sans arrondi correcte au voisinage immédiat des deux bornes")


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
assert _notify_calls[0][0] == "🛡️ mymT5V2 — Protection du capital"
assert "USDJPY H4" in _notify_calls[0][1]
assert "2.10" in _notify_calls[0][1]
assert "0,80 à 1,83" in _notify_calls[0][1]
print("[OK] record_block : trace + notification envoyées pour une nouvelle tentative")

# Même attempt_key rejoué (ex: boucle de polling qui réévalue la même tâche
# en attente) -> ni trace ni notification supplémentaires.
record_block(db, symbol="USDJPY", timeframe="H4", rrp=2.10, entry=150.0, sl=149.0, tp=152.1, mode="tache_programmee", attempt_key="task-1")
assert len(db.collection("rrp_blocked_attempts").added) == 1, "ne doit pas re-tracer la même tentative"
assert len(_notify_calls) == 1, "ne doit pas re-notifier la même tentative"
print("[OK] record_block : dédoublonné correctement pour une tentative déjà notifiée")

# Une tentative différente (nouvel attempt_key) doit, elle, repasser — y
# compris pour un blocage côté borne BASSE cette fois.
record_block(db, symbol="USDJPY", timeframe="H1", rrp=0.65, entry=151.0, sl=150.0, tp=151.65, mode="ordre_manuel", attempt_key="task-2")
assert len(db.collection("rrp_blocked_attempts").added) == 2
assert len(_notify_calls) == 2
print("[OK] record_block : une tentative différente notifie bien à nouveau (borne basse incluse)")

print("\nTous les tests du verrou RRP sont passés.")
