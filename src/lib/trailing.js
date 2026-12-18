// Aide d'affichage pour le tableau de bord "Suivi du Trailing Stop"
// (TrailingStopPage.jsx / TrailingDetailModal.jsx). Les documents
// trailing_levels/{ticket} sont écrits par mt5-vps/trailing_stop.py — les
// champs utilisés ici (symbol/direction/current_protection/wick_pct/...)
// peuvent être absents sur les positions suivies avant ce chantier :
// chaque helper tolère leur absence (repli explicite), jamais une valeur
// inventée.

export const PROTECTION_META = {
  null: { label: 'SL initial', dot: 'bg-red-400', text: 'text-red-300', bg: 'bg-red-500/15' },
  0: { label: 'Break Even', dot: 'bg-emerald-400', text: 'text-emerald-300', bg: 'bg-emerald-500/15' },
  25: { label: 'Protection 25 %', dot: 'bg-sky-400', text: 'text-sky-300', bg: 'bg-sky-500/15' },
  50: { label: 'Protection 50 %', dot: 'bg-purple-400', text: 'text-purple-300', bg: 'bg-purple-500/15' },
}

const CLOSED_META = { label: 'Terminée', dot: 'bg-slate-400', text: 'text-slate-300', bg: 'bg-white/5' }
const FAILED_META = { label: 'Attention', dot: 'bg-amber-400', text: 'text-amber-300', bg: 'bg-amber-500/15' }

// Priorité : clôturée > échec d'un déplacement récent > protection
// réellement en place — jamais l'inverse, sinon une position clôturée
// pourrait encore afficher "Attention" indéfiniment.
export function protectionMeta(doc) {
  if (doc.closed) return CLOSED_META
  if (doc.action_status === 'failed') return FAILED_META
  const key = doc.current_protection ?? null
  return PROTECTION_META[key] ?? PROTECTION_META[null]
}

export function formatPct(value) {
  return typeof value === 'number' ? `${value.toFixed(2).replace('.', ',')} %` : '—'
}

function pricePct(price, entry, tp) {
  if (typeof price !== 'number' || typeof entry !== 'number' || typeof tp !== 'number' || tp === entry) return null
  return ((price - entry) / (tp - entry)) * 100
}

// Marqueurs du graphique (PE 0% -> TP 100%), même orientation pour BUY et
// SELL : la direction est déjà encodée dans le signe du calcul % côté VPS
// (_price_to_pct), donc l'ordre des paliers affichés ne change jamais —
// seuls les prix réels en label diffèrent.
export function computeBarMarkers(doc) {
  const { entry, tp } = doc
  const stageMarkers = [
    { key: 'entry', pct: 0, label: 'PE', price: entry },
    { key: '25', pct: 25, label: '25 %' },
    { key: '50', pct: 50, label: '50 %' },
    { key: '75', pct: 75, label: '75 %' },
    { key: '95', pct: 95, label: '95 %' },
    { key: 'tp', pct: 100, label: 'TP', price: tp },
  ]
  const initialSlPct = pricePct(doc.initial_sl, entry, tp)
  const currentSlPct = pricePct(doc.current_sl, entry, tp)
  return {
    stageMarkers,
    initialSl: initialSlPct != null ? { pct: initialSlPct, price: doc.initial_sl } : null,
    currentSl: currentSlPct != null ? { pct: currentSlPct, price: doc.current_sl } : null,
    wick: typeof doc.wick_pct === 'number' ? { pct: doc.wick_pct } : null,
    close: typeof doc.close_pct === 'number' ? { pct: doc.close_pct } : null,
  }
}

// Clampe une position de graphique dans [0,100] pour le placement visuel —
// la mèche peut légitimement dépasser (ex: rejet à 110%), on garde alors la
// vraie valeur dans le texte mais on épingle le marqueur au bord.
export function clampPct(pct) {
  return Math.max(0, Math.min(100, pct))
}
