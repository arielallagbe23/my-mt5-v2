import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { PAGE, PAGE_TITLE } from '../lib/layout'
import { formatHistoryTime } from '../lib/positions'
import { formatPct, protectionMeta } from '../lib/trailing'
import { TrailingBar } from '../components/trailing/TrailingBar'
import { TrailingDetailModal } from '../components/trailing/TrailingDetailModal'

const POLL_MS = 12000

const ACTION_LINES = {
  moved: '✅ SL déplacé avec succès',
  dry_run: '✅ SL déplacé avec succès (dry-run)',
  failed: '❌ Échec du déplacement du SL',
  no_change: null, // rien de spécial à afficher, la protection suffit
}

export function TrailingStopPage() {
  const [positions, setPositions] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [filter, setFilter] = useState('open')
  const [selectedTicket, setSelectedTicket] = useState(null)

  function load() {
    api
      .trailingList()
      .then((result) => {
        setPositions(result.positions ?? [])
        setError('')
      })
      .catch(() => setError('Impossible de charger le suivi du trailing stop'))
      .finally(() => setLoading(false))
  }

  useEffect(() => {
    load()
    const id = setInterval(load, POLL_MS)
    return () => clearInterval(id)
  }, [])

  const visible = positions.filter((p) => (filter === 'open' ? !p.closed : p.closed))
  const selected = positions.find((p) => String(p.ticket) === String(selectedTicket)) ?? null

  return (
    <div className={`${PAGE} lg:mx-0 lg:max-w-3xl`}>
      <div className="flex items-center justify-between gap-3">
        <h1 className={PAGE_TITLE}>Suivi du trailing stop</h1>
        <button
          type="button"
          onClick={load}
          disabled={loading}
          className="min-h-9 shrink-0 rounded-full bg-amber-500/15 px-4 text-sm font-semibold text-amber-300 disabled:opacity-60"
        >
          {loading ? 'Actualisation...' : 'Actualiser'}
        </button>
      </div>
      <p className="text-sm text-slate-400">
        Pourquoi le robot a (ou n'a pas) déplacé le SL, position par position, USDJPY/EURJPY/GBPJPY.
      </p>

      {error && <p className="text-sm text-red-400">{error}</p>}

      <div className="flex gap-2">
        {[
          { key: 'open', label: 'Ouvertes' },
          { key: 'closed', label: 'Clôturées' },
        ].map((tab) => (
          <button
            key={tab.key}
            type="button"
            onClick={() => setFilter(tab.key)}
            className={`min-h-9 rounded-full px-4 text-sm font-semibold ${
              filter === tab.key ? 'bg-amber-500/15 text-amber-300' : 'border border-white/10 text-slate-400'
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {!loading && visible.length === 0 && (
        <p className="text-sm text-slate-400">
          {filter === 'open' ? 'Aucune position suivie actuellement.' : 'Aucune position clôturée pour le moment.'}
        </p>
      )}

      <div className="flex flex-col gap-3">
        {visible.map((p) => {
          const meta = protectionMeta(p)
          const actionLine = ACTION_LINES[p.action_status]
          return (
            <button
              key={p.ticket}
              type="button"
              onClick={() => setSelectedTicket(p.ticket)}
              className="flex flex-col gap-2 rounded-sm border border-white/10 bg-white/5 p-4 text-left"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-2 text-sm font-semibold text-white">
                  🛡️ {p.symbol ?? '—'}
                  <span
                    className={`rounded-full px-2 py-0.5 text-xs font-semibold ${
                      p.direction === 'SELL' ? 'bg-red-500/15 text-red-300' : 'bg-emerald-500/15 text-emerald-300'
                    }`}
                  >
                    {p.direction ?? '—'}
                  </span>
                  <span className="text-xs text-slate-500">{p.timeframe ?? '—'}</span>
                </span>
                <span className={`h-2.5 w-2.5 rounded-full ${meta.dot}`} />
              </div>

              <div className="grid grid-cols-2 gap-2 text-xs">
                <div className="flex flex-col items-center gap-0.5 rounded-sm bg-white/5 p-2 text-center">
                  <span className="font-semibold tracking-wide text-slate-500 uppercase">Progression max.</span>
                  <span className="text-sm font-semibold text-white">{formatPct(p.wick_pct)}</span>
                </div>
                <div className="flex flex-col items-center gap-0.5 rounded-sm bg-white/5 p-2 text-center">
                  <span className="font-semibold tracking-wide text-slate-500 uppercase">Clôture</span>
                  <span className="text-sm font-semibold text-white">{formatPct(p.close_pct)}</span>
                </div>
              </div>

              <TrailingBar doc={p} compact />

              <div className="flex items-center justify-between gap-2 text-xs">
                <span className={`rounded-full px-2 py-0.5 font-semibold ${meta.bg} ${meta.text}`}>
                  🔒 {meta.label}
                </span>
                {actionLine && <span className="text-slate-300">{actionLine}</span>}
              </div>

              <div className="flex items-center justify-between text-xs text-slate-500">
                <span>Dernier bilan : {formatHistoryTime(p.last_analysis_at)}</span>
                <span>›</span>
              </div>
            </button>
          )
        })}
      </div>

      {selected && <TrailingDetailModal doc={selected} onClose={() => setSelectedTicket(null)} />}
    </div>
  )
}
