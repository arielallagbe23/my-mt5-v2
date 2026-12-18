import { useEffect, useState } from 'react'
import { api } from '../../lib/api'
import { formatPrice } from '../../lib/fibo'
import { formatHistoryTime } from '../../lib/positions'
import { formatPct, protectionMeta, PROTECTION_META } from '../../lib/trailing'
import { TrailingBar } from './TrailingBar'

const ACTION_LABELS = {
  moved: '✅ Succès',
  dry_run: '✅ Succès (dry-run, aucun ordre réel envoyé)',
  failed: '❌ Échec',
  no_change: '— Aucun changement',
}

function protectionLabel(value) {
  return (PROTECTION_META[value ?? 'null'] ?? PROTECTION_META['null']).label
}

function Row({ label, value }) {
  return (
    <div className="flex items-center justify-between gap-3 border-b border-white/5 py-1.5 text-sm last:border-0">
      <span className="text-slate-400">{label}</span>
      <span className="text-right font-semibold text-white">{value}</span>
    </div>
  )
}

export function TrailingDetailModal({ doc, onClose }) {
  const [history, setHistory] = useState([])

  useEffect(() => {
    api
      .trailingHistory(doc.ticket)
      .then((result) => setHistory(result.history ?? []))
      .catch(() => {})
  }, [doc.ticket])

  const meta = protectionMeta(doc)

  return (
    <>
      <button
        type="button"
        aria-label="Fermer"
        onClick={onClose}
        className="fixed inset-0 z-30 cursor-default bg-black/70"
      />
      <div className="fixed inset-x-4 top-1/2 z-40 mx-auto max-h-[85vh] w-auto max-w-lg -translate-y-1/2 overflow-y-auto rounded-sm border border-white/10 bg-slate-900 p-5 shadow-2xl shadow-black/40">
        <div className="flex items-center justify-between gap-3">
          <h2 className="text-lg font-bold text-white">🛡️ mymT5V2 — Trailing Stop</h2>
          <button
            type="button"
            onClick={onClose}
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-slate-400 hover:bg-white/10 hover:text-white"
          >
            ✕
          </button>
        </div>

        <div className="mt-4 flex flex-col gap-4">
          <section>
            <Row label="Actif" value={doc.symbol ?? '—'} />
            <Row label="Direction" value={doc.direction ?? '—'} />
            <Row label="Timeframe" value={doc.timeframe ?? '—'} />
            <Row label="Ticket" value={doc.ticket} />
            <Row
              label="Statut"
              value={
                <span className={`rounded-full px-2 py-0.5 text-xs ${meta.bg} ${meta.text}`}>{meta.label}</span>
              }
            />
          </section>

          <section>
            <p className="mb-1 text-xs font-bold tracking-[0.14em] text-slate-500 uppercase">
              Analyse de la dernière bougie
            </p>
            <Row label="Progression maximale (mèche)" value={formatPct(doc.wick_pct)} />
            <Row label="Clôture" value={formatPct(doc.close_pct)} />
            <Row label="Amplitude du rejet" value={formatPct(doc.rejection_pct)} />
            <Row label="Dernière analyse" value={formatHistoryTime(doc.last_analysis_at)} />
            <Row label="Prochaine clôture prévue" value={formatHistoryTime(doc.next_candle_close_at)} />
          </section>

          <section>
            <p className="mb-1 text-xs font-bold tracking-[0.14em] text-slate-500 uppercase">Protection</p>
            <Row label="Motif" value={doc.trigger_reason ?? '—'} />
            <Row label="Ancienne protection" value={protectionLabel(doc.previous_protection)} />
            <Row label="Nouvelle protection" value={protectionLabel(doc.current_protection)} />
            <Row label="Ancien prix SL (initial)" value={typeof doc.initial_sl === 'number' ? formatPrice(doc.initial_sl) : '—'} />
            <Row label="Nouveau prix SL (actuel)" value={typeof doc.current_sl === 'number' ? formatPrice(doc.current_sl) : '—'} />
            <Row label="Résultat" value={ACTION_LABELS[doc.action_status] ?? '—'} />
          </section>

          <section>
            <p className="mb-2 text-xs font-bold tracking-[0.14em] text-slate-500 uppercase">Niveaux</p>
            <TrailingBar doc={doc} />
          </section>

          <section>
            <p className="mb-2 text-xs font-bold tracking-[0.14em] text-slate-500 uppercase">
              Historique des décisions
            </p>
            {history.length === 0 && <p className="text-sm text-slate-400">Aucun historique pour l'instant.</p>}
            <div className="flex flex-col gap-2">
              {history.map((h, i) => (
                <div key={`${h.ts}-${i}`} className="rounded-sm border border-white/10 bg-white/5 p-2 text-xs">
                  <div className="flex items-center justify-between text-slate-500">
                    <span>{formatHistoryTime(h.ts)}</span>
                    {typeof h.wick_pct === 'number' && typeof h.close_pct === 'number' && (
                      <span>
                        mèche {formatPct(h.wick_pct)} · clôture {formatPct(h.close_pct)}
                      </span>
                    )}
                  </div>
                  <p className="mt-1 text-slate-300">{h.message}</p>
                </div>
              ))}
            </div>
          </section>
        </div>
      </div>
    </>
  )
}
