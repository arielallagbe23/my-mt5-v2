import { useEffect, useMemo, useState } from 'react'
import { api } from '../lib/api'
import { PAGE } from '../lib/layout'
import { JournalHeader } from '../components/journal/JournalHeader'
import { NetPnlCard } from '../components/journal/NetPnlCard'
import { KpiGrid } from '../components/journal/KpiGrid'
import { PerformanceCard } from '../components/journal/PerformanceCard'
import { ResultsBreakdownCard } from '../components/journal/ResultsBreakdownCard'
import { TradingCalendarCard } from '../components/journal/TradingCalendarCard'
import { BestWorstStreakCard } from '../components/journal/BestWorstStreakCard'
import { MonthlyPnlCard } from '../components/journal/MonthlyPnlCard'
import { QuarterlyPnlTable } from '../components/journal/QuarterlyPnlTable'
import { QuarterlyLineChart } from '../components/journal/QuarterlyLineChart'
import { TransactionsTable } from '../components/journal/TransactionsTable'
import {
  computeKpis,
  computeStreak,
  computeBreakdown,
  computeMonthly,
  computeQuarterly,
  computeDailyNet,
  computeCurve,
  computeTodayNet,
  exportCsv,
  exportHtml,
} from '../components/journal/journalStats'
import { parseTradeHistoryCsv } from '../components/journal/importCsv'

const PAGE_SIZE = 10

export function JournalPage() {
  const [trades, setTrades] = useState(null)
  const [loading, setLoading] = useState(true)
  const [syncing, setSyncing] = useState(false)
  const [error, setError] = useState('')
  const [page, setPage] = useState(1)
  const [accountSize, setAccountSize] = useState(null)
  const [importing, setImporting] = useState(false)
  const [importResult, setImportResult] = useState('')
  const [exporting, setExporting] = useState(false)

  function load() {
    setError('')
    api
      .trades()
      .then((data) => setTrades(data.trades))
      .catch(() => setError('Impossible de charger le journal'))
      .finally(() => setLoading(false))
  }

  useEffect(() => {
    load()
    api
      .accountStatus()
      .then((data) => {
        const size = data.accounts?.[String(data.login)]?.account_size
        if (typeof size === 'number') setAccountSize(size)
      })
      .catch(() => {})
  }, [])

  async function handleSync() {
    setSyncing(true)
    setError('')
    try {
      await api.syncTrades()
      await new Promise((resolve) => setTimeout(resolve, 12000))
      await api.trades().then((data) => setTrades(data.trades))
    } catch {
      setError('Synchronisation impossible')
    } finally {
      setSyncing(false)
    }
  }

  async function handleImportFile(file) {
    setImporting(true)
    setImportResult('')
    setError('')
    try {
      const text = await file.text()
      const { trades: parsed, skipped: unparsed } = parseTradeHistoryCsv(text)
      if (parsed.length === 0) {
        setError("Aucun trade valide trouvé dans ce fichier — vérifie que c'est bien un export d'historique MT5.")
        return
      }
      const { imported, skipped } = await api.importTrades(parsed)
      setImportResult(
        `${imported} trade${imported > 1 ? 's' : ''} importé${imported > 1 ? 's' : ''}` +
          (skipped > 0 ? `, ${skipped} déjà présent${skipped > 1 ? 's' : ''} (ignoré${skipped > 1 ? 's' : ''})` : '') +
          (unparsed > 0 ? `, ${unparsed} ligne${unparsed > 1 ? 's' : ''} illisible${unparsed > 1 ? 's' : ''}` : ''),
      )
      load()
    } catch (err) {
      setError(err.message || "Échec de l'import")
    } finally {
      setImporting(false)
    }
  }

  // Instantanés Phase 1 (trailing_levels) pour enrichir un export — une seule
  // fois, au clic, jamais en continu : un fetch borné et déclenché par
  // l'utilisateur, pas un nouveau polling. Absent pour un trade (ancien, ou
  // ordre manuel sans tâche) -> simplement pas de clé dans la map, colonnes
  // vides dans l'export (jamais une estimation déguisée en donnée réelle).
  async function fetchSnapshots(forTrades) {
    const entries = await Promise.all(
      forTrades.map(async (t) => [String(t.positionId), await api.trailingSnapshot(t.positionId)]),
    )
    const map = {}
    for (const [ticket, snapshot] of entries) {
      if (snapshot) map[ticket] = snapshot
    }
    return map
  }

  async function handleExportCsv() {
    if (!trades || trades.length === 0) return
    setExporting(true)
    try {
      const snapshots = await fetchSnapshots(trades)
      exportCsv(trades, snapshots, accountSize)
    } finally {
      setExporting(false)
    }
  }

  async function handleExportHtml() {
    if (!trades || trades.length === 0) return
    setExporting(true)
    try {
      const snapshots = await fetchSnapshots(trades)
      exportHtml(trades, snapshots, accountSize)
    } finally {
      setExporting(false)
    }
  }

  const kpis = useMemo(() => (trades ? computeKpis(trades) : null), [trades])
  const streak = useMemo(() => (trades ? computeStreak(trades) : null), [trades])
  const todayNet = useMemo(() => (trades ? computeTodayNet(trades) : null), [trades])
  const breakdown = useMemo(() => (trades ? computeBreakdown(trades, accountSize) : null), [trades, accountSize])
  const dailyNet = useMemo(() => (trades ? computeDailyNet(trades) : new Map()), [trades])
  const monthly = useMemo(() => (trades ? computeMonthly(trades) : []), [trades])
  const quarterly = useMemo(() => (trades ? computeQuarterly(trades) : []), [trades])
  const currentMonthKey = `${new Date().getFullYear()}-${String(new Date().getMonth() + 1).padStart(2, '0')}`
  const currentMonthNet = monthly.find(([key]) => key === currentMonthKey)?.[1] ?? null
  const currentMonthR = currentMonthNet != null && kpis?.riskUnit ? currentMonthNet / kpis.riskUnit : null
  const dollarCurve = useMemo(() => (trades ? computeCurve(trades) : []), [trades])
  // Le % est toujours rapporté au capital de base FIXE (account_size), jamais
  // à l'équité live — même règle que le sizing des tâches (risk_sizing_strategy).
  // Tant que account_size n'est pas encore chargé, on retombe sur les dollars.
  const curveUnit = accountSize ? 'pct' : 'usd'
  const curve = useMemo(
    () => (accountSize ? dollarCurve.map((v) => (v / accountSize) * 100) : dollarCurve),
    [dollarCurve, accountSize],
  )

  // Même courbe, mais sur le trimestre en cours uniquement — mise en avant à
  // la place de la courbe globale (déplacée tout en bas), pour ne pas ouvrir
  // le Journal sur le chiffre le plus flatteur. Un seul mois était trop
  // court pour être lisible.
  const now = new Date()
  const currentYear = now.getFullYear()
  const currentQuarter = Math.floor(now.getMonth() / 3) // 0-3
  const currentQuarterLabel = `T${currentQuarter + 1} ${currentYear}`
  const currentQuarterTrades = useMemo(
    () =>
      (trades ?? []).filter((t) => {
        const d = new Date(t.closeTime * 1000)
        return d.getFullYear() === currentYear && Math.floor(d.getMonth() / 3) === currentQuarter
      }),
    [trades, currentYear, currentQuarter],
  )
  const quarterlyNet = currentQuarterTrades.reduce((sum, t) => sum + t.net, 0)
  const quarterlyDollarCurve = useMemo(() => computeCurve(currentQuarterTrades), [currentQuarterTrades])
  const quarterlyCurve = useMemo(
    () => (accountSize ? quarterlyDollarCurve.map((v) => (v / accountSize) * 100) : quarterlyDollarCurve),
    [quarterlyDollarCurve, accountSize],
  )
  const quarterlyPerformancePercent = accountSize ? (quarterlyNet / accountSize) * 100 : null

  // Même logique que le trimestre, mais sur l'année civile entière — pour
  // la performance annuelle affichée dans KpiGrid.
  const currentYearTrades = useMemo(
    () => (trades ?? []).filter((t) => new Date(t.closeTime * 1000).getFullYear() === currentYear),
    [trades, currentYear],
  )
  const yearlyNet = currentYearTrades.reduce((sum, t) => sum + t.net, 0)
  const yearlyPerformancePercent = accountSize ? (yearlyNet / accountSize) * 100 : null

  const totalPages = trades ? Math.max(1, Math.ceil(trades.length / PAGE_SIZE)) : 1
  const pageTrades = trades ? trades.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE) : []

  return (
    <div className={`${PAGE} lg:mx-0 lg:max-w-none -mt-3`}>
      <JournalHeader
        tradesCount={trades?.length ?? null}
        onExportCsv={handleExportCsv}
        onExportHtml={handleExportHtml}
        exportDisabled={!trades || trades.length === 0 || exporting}
        onSync={handleSync}
        syncing={syncing}
        onImportFile={handleImportFile}
        importing={importing}
      />

      {error && <p className="text-sm text-red-400">{error}</p>}
      {importResult && <p className="text-sm text-emerald-400">{importResult}</p>}
      {loading && <p className="text-sm text-slate-400">Chargement...</p>}
      {!loading && trades && trades.length === 0 && (
        <p className="text-sm text-slate-400">
          Aucun trade enregistré pour le moment. Appuie sur "Actualiser" pour importer ton historique MT5.
        </p>
      )}

      {kpis && trades.length > 0 && (
        <div className="flex flex-col gap-3">
          {/* Ligne 1 : chiffre clé + best/worst empilés (1/4, même hauteur que la grille) + paliers R (3/4) */}
          <div className="flex flex-col gap-3 lg:flex-row lg:gap-4">
            <div className="flex flex-col gap-3 lg:w-[calc(25%-0.5rem)]">
              <NetPnlCard netTotal={kpis.netTotal} />
              <BestWorstStreakCard kpis={kpis} streak={streak} todayNet={todayNet} accountSize={accountSize} />
            </div>
            <div className="lg:w-[calc(75%-0.5rem)]">
              <KpiGrid
                kpis={kpis}
                currentMonthR={currentMonthR}
                quarterlyPerformancePercent={quarterlyPerformancePercent}
                yearlyPerformancePercent={yearlyPerformancePercent}
                currentQuarterLabel={currentQuarterLabel}
                currentYear={currentYear}
              />
            </div>
          </div>

          {/* Ligne 2 : courbe du trimestre (2/3, la plus mise en avant) + répartition (1/3) */}
          <div className="flex flex-col gap-3 lg:flex-row lg:gap-4">
            <div className="lg:w-[calc(66.667%-0.5rem)]">
              <PerformanceCard
                netTotal={quarterlyNet}
                curve={quarterlyCurve}
                unit={curveUnit}
                accountSize={accountSize}
                title={`Courbe de performance — ${currentQuarterLabel}`}
              />
            </div>
            <div className="lg:w-[calc(33.333%-0.5rem)]">
              <ResultsBreakdownCard breakdown={breakdown} />
            </div>
          </div>

          {/* Ligne 3 : calendrier (1/4) + P&L mensuel (3/4) */}
          <div className="flex flex-col gap-3 lg:flex-row lg:gap-4">
            <div className="lg:w-[calc(25%-0.5rem)]">
              <TradingCalendarCard dailyNet={dailyNet} />
            </div>
            <div className="lg:w-[calc(75%-0.5rem)]">
              <MonthlyPnlCard monthly={monthly} />
            </div>
          </div>

          {/* Ligne 3.5 : historique du P&L par trimestre (tableau) + courbe. Grid plutôt que flex :
              avec height: auto sur les deux cartes, le stretch par défaut de CSS grid prend la
              hauteur de contenu du tableau (généralement la plus grande) comme référence et étire
              la courbe dessus — pas besoin de h-full ni de mesurer quoi que ce soit à la main. */}
          {/* grid-cols-[1fr_3fr] plutôt que col-span sur un wrapper : les deux composants
              restent des grid items DIRECTS (nécessaire pour que height:auto + stretch
              par défaut de la grille continue de caler la courbe sur le tableau). */}
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-[1fr_5fr] lg:gap-4">
            <QuarterlyPnlTable quarterly={quarterly} unit={curveUnit} accountSize={accountSize} />
            <QuarterlyLineChart quarterly={quarterly} unit={curveUnit} accountSize={accountSize} />
          </div>

          {/* Ligne 4 : tableau des transactions, pleine largeur (a besoin de place) */}
          <div className="w-full">
            <TransactionsTable
              trades={trades}
              pageTrades={pageTrades}
              page={page}
              totalPages={totalPages}
              onPrevPage={() => setPage((p) => Math.max(1, p - 1))}
              onNextPage={() => setPage((p) => Math.min(totalPages, p + 1))}
              accountSize={accountSize}
              riskUnit={kpis.riskUnit}
            />
          </div>

          {/* Ligne 5 : courbe globale en clôture, pleine largeur */}
          <div className="w-full">
            <PerformanceCard
              netTotal={kpis.netTotal}
              curve={curve}
              unit={curveUnit}
              accountSize={accountSize}
              title="Courbe de performance — globale"
            />
          </div>
        </div>
      )}
    </div>
  )
}
