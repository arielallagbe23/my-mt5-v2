// Calculs purs et formatteurs partagés par les cartes du Journal, à partir de
// la liste des trades (déjà triée closeTime desc par l'API).

export function money(value) {
  if (typeof value !== 'number') return '—'
  const sign = value > 0 ? '+' : ''
  return `${sign}${value.toFixed(2)} $`
}

export function pct(value) {
  return typeof value === 'number' ? `${value.toFixed(1)}%` : '—'
}

export function formatSignedPct(value) {
  return typeof value === 'number' ? `${value >= 0 ? '+' : ''}${value.toFixed(2)}%` : '—'
}

export function formatVolume(value) {
  return typeof value === 'number' ? value.toFixed(2) : '—'
}

export function formatDate(ts) {
  if (typeof ts !== 'number') return '—'
  return new Date(ts * 1000).toLocaleString('fr-FR', { day: '2-digit', month: '2-digit', year: '2-digit', hour: '2-digit', minute: '2-digit' })
}

export function formatAxisValue(value, unit) {
  return unit === 'pct' ? formatSignedPct(value) : money(value)
}

export function formatR(value) {
  return typeof value === 'number' ? `${value >= 0 ? '+' : ''}${value.toFixed(2)} R` : '—'
}

export function formatQuarterLabel(key) {
  const [year, quarter] = key.split('-Q')
  return `T${quarter} ${year.slice(2)}`
}

export function computeKpis(trades) {
  const total = trades.length
  const wins = trades.filter((t) => t.net > 0)
  const losses = trades.filter((t) => t.net < 0)
  const netTotal = trades.reduce((sum, t) => sum + t.net, 0)
  const grossWin = wins.reduce((sum, t) => sum + t.net, 0)
  const grossLoss = Math.abs(losses.reduce((sum, t) => sum + t.net, 0))
  const avgLoss = losses.length ? -grossLoss / losses.length : null

  // 1R = la perte moyenne observée (en valeur absolue) — pas de risque
  // déclaré à l'entrée stocké par trade, donc on prend comme unité de
  // référence ce qui a été RÉELLEMENT perdu en moyenne sur un trade perdant.
  // Un même 1R sert de référence stable pour le R global ET chaque mois
  // (voir riskUnit plus bas), pour rester comparable d'un mois à l'autre.
  const riskUnit = avgLoss ? Math.abs(avgLoss) : null
  const avgWin = wins.length ? grossWin / wins.length : null

  // Espérance : combien on gagne EN MOYENNE par trade, gagnants et perdants
  // confondus — (taux de réussite × gain moyen) - (taux d'échec × perte
  // moyenne). La métrique qui dit si le système est rentable sur la durée,
  // indépendamment du win rate seul.
  const expectancy = total ? (wins.length / total) * (avgWin ?? 0) - (losses.length / total) * (riskUnit ?? 0) : null

  return {
    total,
    netTotal,
    winRate: total ? (wins.length / total) * 100 : null,
    winCount: wins.length,
    profitFactor: grossLoss ? grossWin / grossLoss : null,
    avgWin,
    avgLoss,
    riskUnit,
    rTotal: riskUnit ? netTotal / riskUnit : null,
    expectancy,
    best: trades.reduce((m, t) => (m === null || t.net > m.net ? t : m), null),
    worst: trades.reduce((m, t) => (m === null || t.net < m.net ? t : m), null),
  }
}

export function computeTodayNet(trades) {
  const now = new Date()
  const startOfDay = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime() / 1000
  return trades.reduce((sum, t) => (t.closeTime >= startOfDay ? sum + t.net : sum), 0)
}

export function computeStreak(trades) {
  // trades est trié du plus récent au plus ancien
  if (trades.length === 0) return null
  const isWin = trades[0].net > 0
  let count = 0
  for (const t of trades) {
    if (t.net > 0 === isWin) count++
    else break
  }
  return { isWin, count }
}

// Un trade dont le net (en % du capital de référence) reste dans cette
// bande autour de 0 est un BE (SL déplacé au breakeven par le trailing
// stop, touché sans gain ni perte significative) — ni un vrai TP, ni un
// vrai SL, peu importe ce que dit le champ `reason` de MT5 (peu fiable :
// une clôture manuelle ou via l'app tague CLIENT/EXPERT même quand elle a
// lieu pile au niveau du SL/TP).
const BE_BAND_PCT = 0.03

export function computeBreakdown(trades, accountSize) {
  let tp = 0
  let sl = 0
  let be = 0
  for (const t of trades) {
    const pct = accountSize ? (t.net / accountSize) * 100 : null
    if (pct !== null && Math.abs(pct) <= BE_BAND_PCT) be++
    else if (t.net >= 0) tp++
    else sl++
  }
  return { tp, sl, be, total: trades.length }
}

// Phase 2 (Journal statistique) — motif TECHNIQUE de sortie (reason MT5,
// fiable) distinct du résultat financier net : un SL technique peut avoir
// fini en bénéfice (trailing stop déjà au-delà de l'entrée) ou pile à
// l'équilibre après frais — jamais confondu avec un "vrai" TP/SL. Ne
// dépend d'AUCUN instantané d'ouverture : fonctionne pour tous les trades,
// anciens compris.
export function classifyOutcome(trade, accountSize) {
  const reason = trade.reason
  const pct = accountSize ? (trade.net / accountSize) * 100 : null
  const isBe = pct !== null && Math.abs(pct) <= BE_BAND_PCT

  if (reason === 'TP') return { code: 'TP', label: 'TP' }
  if (reason === 'SL' || reason === 'STOP_OUT') {
    if (isBe) return { code: 'BE', label: 'Break-even (frais compris)' }
    if (trade.net > 0) return { code: 'SL_TO_PROFIT', label: 'SL → bénéfice (protégé par le trailing stop)' }
    return { code: 'SL', label: 'SL initial' }
  }
  if (reason === 'CLIENT' || reason === 'MOBILE' || reason === 'WEB') {
    return { code: 'MANUAL', label: 'Clôture manuelle' }
  }
  if (reason === 'EXPERT') return { code: 'EXPERT', label: 'Clôture automatique (bot/EA)' }
  return { code: 'OTHER', label: reason || 'Motif inconnu' }
}

// R RÉEL = résultat net / risque monétaire RÉELLEMENT engagé à l'ouverture
// (snapshot Phase 1, trailing_levels/{ticket}.initial_risk_amount) — jamais
// une moyenne rétroactive des pertes du tableau affiché (l'ancien riskUnit,
// qui change selon les filtres/la pagination). Retourne null quand ce trade
// n'a pas d'instantané (trade antérieur à ce chantier, ou ordre manuel sans
// tâche) — l'appelant doit alors retomber sur l'estimation existante et
// l'étiqueter clairement comme telle, jamais comme un R réel.
export function computeRealR(trade, snapshot) {
  const riskAmount = snapshot?.initial_risk_amount
  if (typeof riskAmount !== 'number' || !riskAmount) return null
  return trade.net / riskAmount
}

// Performance % RÉELLE = net / capital de référence AU MOMENT DE
// L'OUVERTURE (account_size_at_open du snapshot), pas le capital actuel —
// deux trades identiques ouverts à des moments où le capital différait
// doivent garder chacun leur propre référence, sans quoi une performance
// passée change rétroactivement quand le capital de référence est mis à
// jour. Retourne null si l'instantané est absent (repli sur le capital
// actuel, comme avant ce chantier).
export function computeRealPerformancePct(trade, snapshot) {
  const accountSizeAtOpen = snapshot?.account_size_at_open
  if (typeof accountSizeAtOpen !== 'number' || !accountSizeAtOpen) return null
  return (trade.net / accountSizeAtOpen) * 100
}

export function computeMonthly(trades) {
  const byMonth = new Map()
  for (const t of trades) {
    const d = new Date(t.closeTime * 1000)
    const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
    byMonth.set(key, (byMonth.get(key) ?? 0) + t.net)
  }
  return [...byMonth.entries()].sort(([a], [b]) => a.localeCompare(b))
}

export function computeQuarterly(trades) {
  const byQuarter = new Map()
  for (const t of trades) {
    const d = new Date(t.closeTime * 1000)
    const key = `${d.getFullYear()}-Q${Math.floor(d.getMonth() / 3) + 1}`
    byQuarter.set(key, (byQuarter.get(key) ?? 0) + t.net)
  }
  return [...byQuarter.entries()].sort(([a], [b]) => a.localeCompare(b))
}

export function computeDailyNet(trades) {
  const byDay = new Map()
  for (const t of trades) {
    const d = new Date(t.closeTime * 1000)
    const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
    byDay.set(key, (byDay.get(key) ?? 0) + t.net)
  }
  return byDay
}

export function computeCurve(trades) {
  const chronological = [...trades].sort((a, b) => a.closeTime - b.closeTime)
  let cumulative = 0
  return chronological.map((t) => {
    cumulative += t.net
    return cumulative
  })
}

function shareOrDownload(content, mimeType, filename) {
  const blob = new Blob([content], { type: mimeType })
  const file = new File([blob], filename, { type: mimeType })

  if (navigator.canShare?.({ files: [file] })) {
    navigator.share({ files: [file], title: 'Journal mymt5' }).catch(() => {})
    return
  }
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}

// `snapshots` (optionnel) : map ticket (string) -> doc trailing_levels, pour
// enrichir l'export avec les données Phase 1/2 (RRP initial, risque initial,
// R réel, performance réelle, classification) quand disponibles — jamais
// inventées pour un trade qui n'a pas d'instantané (colonnes vides, pas
// estimées, dans l'export : contrairement à l'affichage, un export sert de
// référence figée, donc aucune valeur "estimée" n'y est mélangée avec les
// valeurs réelles sans distinction explicite).
export function exportCsv(trades, snapshots = {}, accountSize = null) {
  const header =
    'Date,Symbole,Type,Volume,PrixOuverture,PrixCloture,Profit,Swap,Commission,Net,Raison,' +
    'Classification,RRPInitial,RisqueInitial($),RisqueInitial(%),R_reel,Performance_reelle(%)\n'
  const rows = trades
    .map((t) => {
      const snapshot = snapshots[String(t.positionId)]
      const classification = classifyOutcome(t, accountSize)
      const rReal = computeRealR(t, snapshot)
      const perfReal = computeRealPerformancePct(t, snapshot)
      return [
        new Date(t.closeTime * 1000).toLocaleString('fr-FR'),
        t.symbol,
        t.type,
        t.volume,
        t.priceOpen,
        t.priceClose,
        t.profit.toFixed(2),
        t.swap.toFixed(2),
        t.commission.toFixed(2),
        t.net.toFixed(2),
        t.reason,
        classification.label,
        snapshot?.initial_rrp?.toFixed(2) ?? '',
        snapshot?.initial_risk_amount?.toFixed(2) ?? '',
        snapshot?.initial_risk_pct?.toFixed(2) ?? '',
        rReal !== null ? rReal.toFixed(2) : '',
        perfReal !== null ? perfReal.toFixed(2) : '',
      ].join(',')
    })
    .join('\n')
  shareOrDownload(header + rows, 'text/csv', 'journal.csv')
}

export function exportHtml(trades, snapshots = {}, accountSize = null) {
  const netTotal = trades.reduce((sum, t) => sum + t.net, 0)
  const rows = trades
    .map((t) => {
      const netClass = t.net >= 0 ? 'pos' : 'neg'
      const snapshot = snapshots[String(t.positionId)]
      const classification = classifyOutcome(t, accountSize)
      const rReal = computeRealR(t, snapshot)
      const perfReal = computeRealPerformancePct(t, snapshot)
      return `<tr>
        <td>${new Date(t.closeTime * 1000).toLocaleString('fr-FR')}</td>
        <td>${t.symbol}</td>
        <td>${t.type}</td>
        <td>${formatVolume(t.volume)}</td>
        <td>${t.priceOpen}</td>
        <td>${t.priceClose}</td>
        <td>${t.profit.toFixed(2)}</td>
        <td>${t.swap.toFixed(2)}</td>
        <td>${t.commission.toFixed(2)}</td>
        <td class="${netClass}">${money(t.net)}</td>
        <td>${t.reason}</td>
        <td>${classification.label}</td>
        <td>${snapshot?.initial_rrp?.toFixed(2) ?? '—'}</td>
        <td>${rReal !== null ? formatR(rReal) : '—'}</td>
        <td>${perfReal !== null ? formatSignedPct(perfReal) : '—'}</td>
      </tr>`
    })
    .join('')

  const html = `<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="UTF-8" />
<title>Journal mymt5</title>
<style>
  body { font-family: -apple-system, system-ui, sans-serif; background: #0b0f1a; color: #e2e8f0; padding: 24px; }
  h1 { font-size: 20px; margin-bottom: 4px; }
  p.meta { color: #94a3b8; font-size: 13px; margin-top: 0; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 16px; }
  th, td { padding: 8px 10px; text-align: left; border-bottom: 1px solid #1e293b; white-space: nowrap; }
  th { color: #94a3b8; text-transform: uppercase; font-size: 11px; letter-spacing: 0.05em; }
  td.pos { color: #60a5fa; font-weight: 600; }
  td.neg { color: #f87171; font-weight: 600; }
</style>
</head>
<body>
  <h1>Journal mymt5</h1>
  <p class="meta">${trades.length} trades · Net total : ${money(netTotal)} · généré le ${new Date().toLocaleString('fr-FR')}</p>
  <table>
    <thead>
      <tr>
        <th>Date</th><th>Symbole</th><th>Type</th><th>Volume</th><th>Prix ouv.</th><th>Prix clôt.</th>
        <th>Profit</th><th>Swap</th><th>Commission</th><th>Net</th><th>Raison</th>
        <th>Classification</th><th>RRP initial</th><th>R réel</th><th>Performance réelle</th>
      </tr>
    </thead>
    <tbody>${rows}</tbody>
  </table>
</body>
</html>`

  shareOrDownload(html, 'text/html', 'journal.html')
}
