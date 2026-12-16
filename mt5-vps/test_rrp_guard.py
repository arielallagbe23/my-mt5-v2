#!/usr/bin/env python3
"""
test_rrp_guard.py — Vérifie le verrou de sécurité global RRP (rrp_guard.py) :
les bornes imposées par la règle produit ("Verrou de sécurité global RRP à
1,83"), le blocage d'un RRP absent/invalide, et que record_block() trace +
notifie sans jamais le faire deux fois pour la même tentative.

Script jetable à asserts simples (même convention que test_notify.py) — pas
de framework de test dans ce projet.
"""

from rrp_guard import MAX_RRP, BLOCK_MESSAGE, guard_rrp, record_block

assert MAX_RRP == 1.83, f"MAX_RRP a changé sans mettre à jour ce test : {MAX_RRP}"

# --- Achat (SL < entrée < TP) : chaque RRP de la table "Tests obligatoires". ---
ENTRY = 100.0
SL = 99.0  # risque = 1.0 -> TP = entrée + RRP pour obtenir exactement ce RRP


def buy_tp_for_rrp(rrp):
    return ENTRY + rrp


for rrp, expected_allowed in [
    (1.80, True),
    (1.82, True),
    (1.83, True),
    (1.831, False),
    (1.84, False),
    (1.90, False),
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

# --- Vente (SL > entrée > TP), même limite, sens inversé. ---
sell_entry, sell_sl = 100.0, 101.0  # risque = 1.0
for rrp, expected_allowed in [(1.83, True), (1.831, False)]:
    tp = sell_entry - rrp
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

# --- Pas d'arrondi avant comparaison : un RRP juste sous la limite passe,
# juste au-dessus est bloqué, même à une distance infime. ---
epsilon = 1e-6
assert guard_rrp(ENTRY, SL, buy_tp_for_rrp(MAX_RRP - epsilon)) is None
assert guard_rrp(ENTRY, SL, buy_tp_for_rrp(MAX_RRP + epsilon)) is not None
print("[OK] Comparaison sans arrondi correcte au voisinage immédiat de la limite")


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
assert _notify_calls[0][0] == "🛡️ mymT5V2 — Je protège ton capital"
assert "USDJPY H4" in _notify_calls[0][1]
assert "2.10" in _notify_calls[0][1]
print("[OK] record_block : trace + notification envoyées pour une nouvelle tentative")

# Même attempt_key rejoué (ex: boucle de polling qui réévalue la même tâche
# en attente) -> ni trace ni notification supplémentaires.
record_block(db, symbol="USDJPY", timeframe="H4", rrp=2.10, entry=150.0, sl=149.0, tp=152.1, mode="tache_programmee", attempt_key="task-1")
assert len(db.collection("rrp_blocked_attempts").added) == 1, "ne doit pas re-tracer la même tentative"
assert len(_notify_calls) == 1, "ne doit pas re-notifier la même tentative"
print("[OK] record_block : dédoublonné correctement pour une tentative déjà notifiée")

# Une tentative différente (nouvel attempt_key) doit, elle, repasser.
record_block(db, symbol="USDJPY", timeframe="H1", rrp=1.95, entry=151.0, sl=150.0, tp=152.95, mode="ordre_manuel", attempt_key="task-2")
assert len(db.collection("rrp_blocked_attempts").added) == 2
assert len(_notify_calls) == 2
print("[OK] record_block : une tentative différente notifie bien à nouveau")

print("\nTous les tests du verrou RRP sont passés.")
