import { Router } from 'express'
import { db } from '../firebase.js'
import { requireAuth } from '../middleware/auth.js'

const router = Router()

const MANAGEABLE_TIMEFRAMES = new Set(['H1', 'H4'])

router.post('/request', requireAuth, async (req, res) => {
  await db.collection('commands').doc('positions_request').set({
    status: 'pending',
    ts: Date.now(),
  })
  res.status(202).json({ requested: true })
})

router.get('/', requireAuth, async (req, res) => {
  const doc = await db.collection('positions').doc('main').get()
  if (!doc.exists) {
    return res.status(503).json({ error: 'Indisponible' })
  }

  const data = doc.data()
  const positions = data.positions ?? []

  const managedSnapshot = await db.collection('managed_positions').get()
  const managedTimeframeByTicket = new Map(managedSnapshot.docs.map((d) => [d.id, d.data().timeframe]))

  // Une position ouverte par une tâche mymt5 (commentaire MT5 "task-{id}")
  // est suivie (trailing stop + rapport) via le timeframe de SA tâche —
  // jamais via managed_positions (réservé à l'activation manuelle). Même
  // résolution que resolve_timeframe côté VPS (position_shared.py), pour
  // que le badge affiché à l'app corresponde exactement à ce qui tourne
  // réellement là-bas.
  const taskIdByTicket = new Map(
    positions
      .filter((p) => p.comment?.startsWith('task-'))
      .map((p) => [p.ticket, p.comment.slice('task-'.length)]),
  )
  const taskTimeframeById = new Map()
  if (taskIdByTicket.size > 0) {
    const entries = [...taskIdByTicket.values()]
    const taskDocs = await Promise.all(entries.map((id) => db.collection('tasks').doc(id).get()))
    taskDocs.forEach((taskDoc, i) => {
      if (taskDoc.exists) taskTimeframeById.set(entries[i], taskDoc.data().timeframe)
    })
  }

  res.json({
    orders: data.orders ?? [],
    positions: positions.map((p) => {
      // Même ordre de résolution que resolve_timeframe côté VPS
      // (position_shared.py) : la tâche d'origine d'abord, l'activation
      // manuelle en repli SEULEMENT si la tâche n'a rien donné (doc
      // supprimé, champ timeframe absent) — jamais l'inverse, sinon un clic
      // sur "Activer" pour une position issue d'une tâche n'a aucun effet
      // visible ici.
      const taskId = taskIdByTicket.get(p.ticket)
      const resolved = (taskId ? taskTimeframeById.get(taskId) : undefined) ?? managedTimeframeByTicket.get(String(p.ticket))
      return {
        ...p,
        managedTimeframe: MANAGEABLE_TIMEFRAMES.has(resolved) ? resolved : null,
      }
    }),
    ts: data.ts ?? null,
  })
})

// Active le suivi (trailing stop + rapport) côté VPS. Sert de solution de
// repli pour resolve_timeframe (position_shared.py) : essayée dès que la
// tâche d'origine ne donne rien (position ouverte hors mymt5, tâche
// supprimée, timeframe manquant sur la tâche...) — utile même pour une
// position issue d'une tâche si le badge affiche "Suivi inactif".
router.post('/:ticket/activate-monitoring', requireAuth, async (req, res) => {
  const { timeframe } = req.body ?? {}
  if (!MANAGEABLE_TIMEFRAMES.has(timeframe)) {
    return res.status(400).json({ error: 'Timeframe invalide (H1 ou H4)' })
  }

  await db.collection('managed_positions').doc(req.params.ticket).set({
    timeframe,
    activatedAt: Date.now(),
  })
  res.status(201).json({ ticket: req.params.ticket, timeframe })
})

// Ferme une position au marché depuis l'app (bouton "urgence") — le VPS lit
// commands/close_position_request et envoie l'ordre de clôture réel (ou le
// simule en DRY_RUN, comme le reste).
router.post('/:ticket/close', requireAuth, async (req, res) => {
  const ticket = Number(req.params.ticket)
  if (!Number.isInteger(ticket)) {
    return res.status(400).json({ error: 'Ticket invalide' })
  }

  await db.collection('commands').doc('close_position_request').set({
    status: 'pending',
    ticket,
    ts: Date.now(),
  })
  res.status(202).json({ requested: true })
})

router.get('/close/result', requireAuth, async (req, res) => {
  const doc = await db.collection('close_position_results').doc('main').get()
  if (!doc.exists) {
    return res.status(503).json({ error: 'Indisponible' })
  }
  res.json(doc.data())
})

// Ajuste un ordre différé déjà placé (prix d'entrée, SL, TP) — le VPS
// l'annule et en replace un nouveau avec un lot recalculé pour préserver le
// risque déjà alloué (voir _handle_adjust_order_request, on_demand.py).
router.post('/:ticket/adjust', requireAuth, async (req, res) => {
  const ticket = Number(req.params.ticket)
  if (!Number.isInteger(ticket)) {
    return res.status(400).json({ error: 'Ticket invalide' })
  }

  const { entry, sl, tp } = req.body ?? {}
  if (!Number.isFinite(entry) || !Number.isFinite(sl)) {
    return res.status(400).json({ error: 'Entrée et SL requis' })
  }

  await db.collection('commands').doc('adjust_order_request').set({
    status: 'pending',
    ticket,
    entry,
    sl,
    tp: Number.isFinite(tp) ? tp : null,
    ts: Date.now(),
  })
  res.status(202).json({ requested: true })
})

router.get('/adjust/result', requireAuth, async (req, res) => {
  const doc = await db.collection('adjust_order_results').doc('main').get()
  if (!doc.exists) {
    return res.status(503).json({ error: 'Indisponible' })
  }
  res.json(doc.data())
})

// Tableau de bord "Suivi du Trailing Stop" : TOUS les documents
// trailing_levels (positions encore suivies ET déjà clôturées — le filtre
// Ouvertes/Clôturées se fait côté frontend, même principe que le filtre
// positions/orders dans OrdersPage.jsx). symbol/direction/timeframe sont
// maintenant stockés sur le doc lui-même (trailing_stop.py), donc une
// position clôturée reste affichable sans interroger MT5 (positions_get()
// ne renvoie plus rien une fois la position fermée).
router.get('/trailing', requireAuth, async (req, res) => {
  const snapshot = await db.collection('trailing_levels').get()
  res.json({ positions: snapshot.docs.map((d) => ({ ticket: d.id, ...d.data() })) })
})

// Instantané d'ouverture + agrégats d'observation (MFE/MAE, nombre de
// bougies, RRP/risque initiaux...) d'UNE position — le doc PARENT de
// trailing_levels/{ticket} (pas la sous-collection history). Capturé une
// seule fois à l'ouverture par order_fills.py (Journal statistique,
// "Évolution du journal de trading"), jamais réécrit ensuite. Absent (404)
// pour un trade antérieur à ce chantier — le frontend doit traiter ça comme
// "donnée indisponible", jamais comme une erreur bloquante.
router.get('/:ticket/trailing-snapshot', requireAuth, async (req, res) => {
  const doc = await db.collection('trailing_levels').doc(req.params.ticket).get()
  if (!doc.exists) {
    return res.status(404).json({ error: 'Aucun instantané pour ce ticket' })
  }
  res.json({ ticket: doc.id, ...doc.data() })
})

// Historique de suivi (trailing stop + rapport) d'une position, écrit par
// trailing_stop.py à chaque nouvelle bougie H1/H4 (mt5-vps/trailing_levels/
// {ticket}/history) — les 20 derniers messages, du plus ancien au plus
// récent.
router.get('/:ticket/trailing-history', requireAuth, async (req, res) => {
  const snapshot = await db
    .collection('trailing_levels')
    .doc(req.params.ticket)
    .collection('history')
    .orderBy('ts', 'desc')
    .limit(20)
    .get()

  res.json({ history: snapshot.docs.map((d) => d.data()).reverse() })
})

export default router
