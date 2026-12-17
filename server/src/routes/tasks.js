import { Router } from 'express'
import { db } from '../firebase.js'
import { requireAuth } from '../middleware/auth.js'

const router = Router()

const SCENARIOS = new Set(['buy', 'sell'])
const TIMEFRAMES = new Set(['M15', 'H1', 'H4'])
const RISK_TYPES = new Set(['percent', 'amount'])
// Le VPS, lui, n'a encore que PRICE_SYMBOL codé en dur (USDJPY) pour les
// chemins non couverts par ce chantier (ordres manuels/différés) — accepter
// ces valeurs ici ne les rend exécutables que là où tasks.py les lit (voir
// le plan multi-actifs).
const SYMBOLS = new Set(['USDJPY', 'EURJPY', 'GBPJPY'])
const MAX_RISK_PERCENT = 2 // garde-fou : jamais plus de 2% du capital risqué sur une tâche
const VPS_ID = process.env.MT5_VPS_ID ?? 'main'

function serialize(doc) {
  const data = doc.data()
  return {
    id: doc.id,
    symbol: data.symbol ?? 'USDJPY',
    scenario: data.scenario,
    scenarioId: data.scenarioId,
    fibo100: data.fibo100,
    fibo0: data.fibo0,
    timeframe: data.timeframe,
    executionTime: data.executionTime,
    priceCondition: data.priceCondition,
    supportPrice: data.supportPrice,
    risk: data.risk,
    riskType: data.riskType ?? 'percent',
    riskAmount: data.riskAmount ?? null,
    manualSl: data.manualSl ?? null,
    manualTp: data.manualTp ?? null,
    manualEntry: data.manualEntry ?? null,
    status: data.status,
    result: data.result ?? null,
    createdAt: data.createdAt,
    updatedAt: data.updatedAt,
  }
}

// account_size du compte actuellement connecté — sert de plafond au montant
// risqué en mode "amount" (même 2% max que le mode %, juste exprimé en $).
// null si le VPS n'a encore rien publié : dans ce cas on laisse passer côté
// serveur, le VPS refait ce même contrôle de façon indépendante à
// l'évaluation (voir MAX_RISK_PERCENT dans scenarios.py) et refusera la
// tâche s'il ne peut pas non plus déterminer account_size.
async function fetchAccountSize() {
  const doc = await db.collection('vps_status').doc(VPS_ID).get()
  if (!doc.exists) return null
  const data = doc.data()
  if (data.login == null) return null
  return (data.accounts ?? {})[String(data.login)]?.account_size ?? null
}

// Optionnel partout (brouillon ET tâche finalisée) : absent -> USDJPY par
// défaut (voir les routes POST/PATCH), pour ne jamais casser les tâches
// créées avant l'ajout de ce champ.
function validateSymbol(body) {
  const { symbol } = body ?? {}
  if (symbol != null && !SYMBOLS.has(symbol)) return `Symbole invalide (${[...SYMBOLS].join(', ')})`
  return null
}

function validateRiskType(body) {
  const { riskType } = body ?? {}
  if (riskType != null && !RISK_TYPES.has(riskType)) return 'Type de risque invalide (percent ou amount)'
  return null
}

async function validateRiskAmountCap(body) {
  const { riskType, riskAmount } = body ?? {}
  if (riskType !== 'amount' || typeof riskAmount !== 'number' || !Number.isFinite(riskAmount)) return null
  const accountSize = await fetchAccountSize()
  if (accountSize == null) return null
  const maxAmount = (MAX_RISK_PERCENT / 100) * accountSize
  if (riskAmount > maxAmount) {
    return `Montant risqué trop élevé (max ${maxAmount.toFixed(2)}$, soit ${MAX_RISK_PERCENT}% du capital)`
  }
  return null
}

function validateManualOverrides(body) {
  const { manualSl, manualTp, manualEntry } = body ?? {}
  for (const [label, value] of [
    ['manualSl', manualSl],
    ['manualTp', manualTp],
    ['manualEntry', manualEntry],
  ]) {
    if (value != null && (typeof value !== 'number' || !Number.isFinite(value) || value <= 0)) {
      return `Champ ${label} invalide`
    }
  }
  return null
}

function validateTaskBody(body) {
  const { scenario, fibo100, fibo0, timeframe, executionTime, priceCondition, supportPrice, risk, riskType, riskAmount } =
    body ?? {}

  if (!SCENARIOS.has(scenario)) return 'Scénario invalide (buy ou sell)'
  if (!TIMEFRAMES.has(timeframe)) return 'Timeframe invalide (M15, H1 ou H4)'
  if (typeof executionTime !== 'string' || Number.isNaN(Date.parse(executionTime))) return 'Heure d\'exécution invalide'
  for (const [label, value] of [
    ['fibo100', fibo100],
    ['fibo0', fibo0],
    ['priceCondition', priceCondition],
    ['supportPrice', supportPrice],
  ]) {
    if (typeof value !== 'number' || !Number.isFinite(value)) return `Champ ${label} invalide`
  }

  const symbolError = validateSymbol(body)
  if (symbolError) return symbolError

  const manualError = validateManualOverrides(body)
  if (manualError) return manualError

  const riskTypeError = validateRiskType(body)
  if (riskTypeError) return riskTypeError

  if (riskType === 'amount') {
    if (typeof riskAmount !== 'number' || !Number.isFinite(riskAmount) || riskAmount <= 0) {
      return 'Montant risqué invalide'
    }
  } else {
    if (typeof risk !== 'number' || !Number.isFinite(risk)) return 'Champ risk invalide'
    if (risk <= 0 || risk > MAX_RISK_PERCENT) return `Risque invalide (doit être entre 0 et ${MAX_RISK_PERCENT}%)`
  }
  return null
}

// Un brouillon peut avoir n'importe quel champ manquant (l'utilisateur n'a pas
// fini de le remplir) — on valide juste que ce qui EST rempli a le bon type,
// pour ne jamais enregistrer une valeur incohérente en base.
function validateDraftBody(body) {
  const { scenario, fibo100, fibo0, timeframe, executionTime, priceCondition, supportPrice, risk, riskType, riskAmount } =
    body ?? {}

  if (scenario != null && !SCENARIOS.has(scenario)) return 'Scénario invalide (buy ou sell)'
  if (timeframe != null && !TIMEFRAMES.has(timeframe)) return 'Timeframe invalide (M15, H1 ou H4)'
  if (executionTime != null && executionTime !== '' && Number.isNaN(Date.parse(executionTime))) {
    return 'Heure d\'exécution invalide'
  }
  for (const [label, value] of [
    ['fibo100', fibo100],
    ['fibo0', fibo0],
    ['priceCondition', priceCondition],
    ['supportPrice', supportPrice],
    ['risk', risk],
    ['riskAmount', riskAmount],
  ]) {
    if (value != null && (typeof value !== 'number' || !Number.isFinite(value))) return `Champ ${label} invalide`
  }

  const symbolError = validateSymbol(body)
  if (symbolError) return symbolError

  const manualError = validateManualOverrides(body)
  if (manualError) return manualError

  const riskTypeError = validateRiskType(body)
  if (riskTypeError) return riskTypeError

  if (typeof risk === 'number' && (risk <= 0 || risk > MAX_RISK_PERCENT)) {
    return `Risque invalide (doit être entre 0 et ${MAX_RISK_PERCENT}%)`
  }
  if (typeof riskAmount === 'number' && riskAmount <= 0) return 'Montant risqué invalide'
  return null
}

// Une tâche non exécutée (condition jamais remplie) est supprimée par la VPS et
// remplacée par un rapport dans execution_reports (voir _report_and_delete côté
// VPS). Une fois ce rapport archivé depuis la page d'accueil, on le fait
// réapparaître ici comme entrée d'historique — sinon "Archiver" le fait juste
// disparaître sans que l'utilisateur puisse jamais le retrouver.
function serializeArchivedReport(report) {
  return {
    id: report.id,
    source: 'report',
    symbol: report.symbol ?? 'USDJPY',
    scenario: report.scenario ?? null,
    scenarioId: null,
    fibo100: null,
    fibo0: null,
    timeframe: report.timeframe ?? null,
    executionTime: report.executionTime ?? null,
    priceCondition: null,
    supportPrice: null,
    risk: null,
    status: 'not_executed',
    result: null,
    reason: report.reason ?? null,
    createdAt: report.createdAt ?? null,
    updatedAt: report.createdAt ?? null,
  }
}

router.get('/', requireAuth, async (req, res) => {
  const [tasksSnapshot, reportsSnapshot] = await Promise.all([
    db.collection('tasks').where('userId', '==', req.userId).get(),
    db.collection('execution_reports').where('userId', '==', req.userId).get(),
  ])

  const tasks = tasksSnapshot.docs.map(serialize)
  const archivedReports = reportsSnapshot.docs
    .map((doc) => ({ id: doc.id, ...doc.data() }))
    .filter((r) => r.archived)
    .map(serializeArchivedReport)

  const merged = [...tasks, ...archivedReports].sort((a, b) => (a.executionTime > b.executionTime ? 1 : -1))
  res.json(merged)
})

router.get('/:id', requireAuth, async (req, res) => {
  const doc = await db.collection('tasks').doc(req.params.id).get()
  if (!doc.exists || doc.data().userId !== req.userId) {
    return res.status(404).json({ error: 'Tâche introuvable' })
  }
  res.json(serialize(doc))
})

router.post('/', requireAuth, async (req, res) => {
  const status = req.body?.status === 'draft' ? 'draft' : 'pending'
  const error = status === 'draft' ? validateDraftBody(req.body) : validateTaskBody(req.body)
  if (error) return res.status(400).json({ error })

  const capError = await validateRiskAmountCap(req.body)
  if (capError) return res.status(400).json({ error: capError })

  const {
    symbol,
    scenario,
    scenarioId,
    fibo100,
    fibo0,
    timeframe,
    executionTime,
    priceCondition,
    supportPrice,
    risk,
    riskType,
    riskAmount,
    manualSl,
    manualTp,
    manualEntry,
  } = req.body

  const now = Date.now()
  const docRef = await db.collection('tasks').add({
    userId: req.userId,
    symbol: symbol ?? 'USDJPY',
    scenario: scenario ?? null,
    scenarioId: typeof scenarioId === 'string' ? scenarioId : null,
    fibo100: fibo100 ?? null,
    fibo0: fibo0 ?? null,
    timeframe: timeframe ?? null,
    executionTime: executionTime ?? null,
    priceCondition: priceCondition ?? null,
    supportPrice: supportPrice ?? null,
    risk: risk ?? null,
    riskType: riskType ?? 'percent',
    riskAmount: riskAmount ?? null,
    manualSl: manualSl ?? null,
    manualTp: manualTp ?? null,
    manualEntry: manualEntry ?? null,
    status,
    result: null,
    createdAt: now,
    updatedAt: now,
  })

  const doc = await docRef.get()
  res.status(201).json(serialize(doc))
})

router.patch('/:id', requireAuth, async (req, res) => {
  const ref = db.collection('tasks').doc(req.params.id)
  const doc = await ref.get()
  if (!doc.exists || doc.data().userId !== req.userId) {
    return res.status(404).json({ error: 'Tâche introuvable' })
  }

  const status = req.body?.status === 'draft' ? 'draft' : 'pending'
  const merged = { ...doc.data(), ...req.body }
  const error = status === 'draft' ? validateDraftBody(merged) : validateTaskBody(merged)
  if (error) return res.status(400).json({ error })

  const capError = await validateRiskAmountCap(merged)
  if (capError) return res.status(400).json({ error: capError })

  const {
    symbol,
    scenario,
    scenarioId,
    fibo100,
    fibo0,
    timeframe,
    executionTime,
    priceCondition,
    supportPrice,
    risk,
    riskType,
    riskAmount,
    manualSl,
    manualTp,
    manualEntry,
  } = merged

  await ref.update({
    symbol: symbol ?? 'USDJPY',
    scenario: scenario ?? null,
    scenarioId: typeof scenarioId === 'string' ? scenarioId : null,
    fibo100: fibo100 ?? null,
    fibo0: fibo0 ?? null,
    timeframe: timeframe ?? null,
    executionTime: executionTime ?? null,
    priceCondition: priceCondition ?? null,
    supportPrice: supportPrice ?? null,
    risk: risk ?? null,
    riskType: riskType ?? 'percent',
    riskAmount: riskAmount ?? null,
    manualSl: manualSl ?? null,
    manualTp: manualTp ?? null,
    manualEntry: manualEntry ?? null,
    status,
    updatedAt: Date.now(),
  })

  const updated = await ref.get()
  res.json(serialize(updated))
})

router.delete('/:id', requireAuth, async (req, res) => {
  const ref = db.collection('tasks').doc(req.params.id)
  const doc = await ref.get()
  if (!doc.exists || doc.data().userId !== req.userId) {
    return res.status(404).json({ error: 'Tâche introuvable' })
  }

  await ref.delete()
  res.status(204).end()
})

export default router
