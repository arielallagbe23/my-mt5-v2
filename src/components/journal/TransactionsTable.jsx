import { Fragment, useEffect, useState } from 'react'
import { api } from '../../lib/api'
import {
  classifyOutcome,
  computeRealPerformancePct,
  computeRealR,
  formatDate,
  formatR,
  formatSignedPct,
  formatVolume,
  money,
} from './journalStats'

function formatPrice(value) {
  return typeof value === 'number' ? value.toFixed(3) : '—'
}

function formatHistoryTime(ts) {
  return typeof ts === 'number' ? new Date(ts * 1000).toLocaleString('fr-FR', { dateStyle: 'short', timeStyle: 'short' }) : '—'
}

// Raison de clôture MT5 (DEAL_REASON, stocké tel quel dans trades.py) —
// CLIENT/MOBILE/WEB = fermée à la main depuis un terminal MT5, EXPERT =
// fermée par un script/API, SL/TP/STOP_OUT = déclenchement automatique.
// IMPORT = trade importé par CSV, MT5 ne fournit pas cette info dans
// l'export d'historique.
const REASON_LABELS = {
  TP: { label: 'TP touché', manual: false },
  SL: { label: 'SL touché', manual: false },
  STOP_OUT: { label: 'Stop out (marge insuffisante)', manual: false },
  CLIENT: { label: 'Fermée manuellement (terminal)', manual: true },
  MOBILE: { label: 'Fermée manuellement (mobile)', manual: true },
  WEB: { label: 'Fermée manuellement (web)', manual: true },
  EXPERT: { label: 'Fermée automatiquement (bot/EA)', manual: false },
  IMPORT: { label: 'Import CSV — raison de clôture inconnue', manual: null },
}

// EXPERT est ambigu : ça couvre aussi bien le bouton "Fermer en urgence"
// (une vraie décision de TA part, juste passée par l'app plutôt que le
// terminal — voir le commentaire "manual-close" posé par
// _handle_close_position_request dans on_demand.py) que la fermeture
// automatique d'un miroir suppléant (comment "mirror-close", voir
// _close_mirror dans mirror_follower.py). On affine avec le commentaire de
// l'ordre plutôt que de tout mettre dans le même sac "bot/EA".
const EXPERT_COMMENT_LABELS = {
  'manual-close': { label: 'Fermée manuellement (depuis l’app)', manual: true },
  'mirror-close': { label: 'Fermée automatiquement (suivi du compte principal)', manual: false },
}

// Codes de déclenchement structurés (Phase 3, trailing_stop.py._trigger_code)
// — rejouent les mêmes bornes 48/73/93% déjà en place, juste étiquetés pour
// l'affichage. NO_ACTION / MANUAL_MODIFICATION n'ont pas besoin de label
// dédié (filtrés avant affichage côté historique texte).
const TRIGGER_CODE_LABELS = {
  WICK_48_BE: 'Mèche 48% → SL au break-even',
  WICK_73_BE: 'Mèche 73% → SL au break-even',
  WICK_93_SL25: 'Mèche 93% → SL à 25% du trajet',
  WICK_93_SL50: 'Mèche 93% → SL à 50% du trajet',
  CLOSE_50_BE: 'Clôture ≥ 50% → SL au break-even',
  CLOSE_75_SL25: 'Clôture ≥ 75% → SL à 25% du trajet',
  CLOSE_95_SL50: 'Clôture ≥ 95% → SL à 50% du trajet',
  MANUAL_MODIFICATION: 'Modification manuelle du SL (hors moteur)',
}

// Étiquette "réel" (donnée mesurée depuis l'instantané Phase 1) vs "estimé"
// (repli sur l'heuristique existante) — jamais confondues visuellement, pour
// respecter la consigne "ne jamais présenter une estimation comme réelle".
function DataBadge({ real }) {
  return (
    <span
      className={`ml-1.5 rounded-full px-1.5 py-[1px] text-[8px] font-bold tracking-wide uppercase ${
        real ? 'bg-emerald-500/15 text-emerald-400' : 'bg-amber-500/15 text-amber-400'
      }`}
    >
      {real ? 'réel' : 'estimé'}
    </span>
  )
}

function Field({ label, value, badge }) {
  return (
    <p className="flex items-baseline justify-between gap-2">
      <span className="text-slate-500">{label}</span>
      <span className="text-right font-semibold text-slate-200">
        {value}
        {badge !== undefined && <DataBadge real={badge} />}
      </span>
    </p>
  )
}

function ClosureReason({ reason, comment }) {
  const info = (reason === 'EXPERT' && EXPERT_COMMENT_LABELS[comment]) || REASON_LABELS[reason]
  if (!info) return null
  return (
    <p className={`mt-1 border-t border-white/10 pt-2 text-xs font-semibold ${info.manual ? 'text-amber-400' : 'text-slate-400'}`}>
      Conclusion : {info.label}
    </p>
  )
}

function TradeRecap({ trade, accountSize, riskUnit }) {
  const ticket = trade.positionId
  const [history, setHistory] = useState(null)
  const [snapshot, setSnapshot] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    setHistory(null)
    setSnapshot(null)
    setError('')
    api
      .trailingHistory(ticket)
      .then((result) => setHistory(result.history ?? []))
      .catch(() => setError('Récapitulatif indisponible'))
    api.trailingSnapshot(ticket).then(setSnapshot)
  }, [ticket])

  const classification = classifyOutcome(trade, accountSize)
  const realR = computeRealR(trade, snapshot)
  const realPerf = computeRealPerformancePct(trade, snapshot)
  const estimatedR = riskUnit ? trade.net / riskUnit : null
  const estimatedPerf = accountSize ? (trade.net / accountSize) * 100 : null
  const rValue = realR ?? estimatedR
  const perfValue = realPerf ?? estimatedPerf
  const fees = trade.swap + trade.commission

  return (
    <div className="flex flex-col gap-3">
      {/* 📋 Configuration initiale — instantané Phase 1, immuable, absent pour
          les trades antérieurs à cette fonctionnalité ou les ordres manuels
          sans tâche (jamais reconstitué après coup). */}
      <section>
        <p className="mb-1 text-[10px] font-bold tracking-[0.14em] text-slate-500 uppercase">📋 Configuration initiale</p>
        {snapshot === null && <p className="text-slate-500">Instantané d'ouverture indisponible pour ce trade.</p>}
        {snapshot && (
          <div className="grid grid-cols-2 gap-x-4">
            <Field label="RRP initial" value={typeof snapshot.initial_rrp === 'number' ? snapshot.initial_rrp.toFixed(2) : '—'} badge={true} />
            <Field
              label="Risque initial"
              value={
                typeof snapshot.initial_risk_amount === 'number'
                  ? `${money(snapshot.initial_risk_amount)}${typeof snapshot.initial_risk_pct === 'number' ? ` (${snapshot.initial_risk_pct.toFixed(2)}%)` : ''}`
                  : '—'
              }
              badge={true}
            />
            <Field label="Capital de référence" value={typeof snapshot.account_size_at_open === 'number' ? money(snapshot.account_size_at_open) : '—'} badge={true} />
            <Field label="SL / TP initiaux" value={`${formatPrice(snapshot.initial_sl)} / ${formatPrice(snapshot.initial_tp)}`} badge={true} />
            <Field label="Spread à l'entrée" value={typeof snapshot.entry_spread === 'number' ? `${snapshot.entry_spread} pts` : '—'} badge={true} />
            <Field label="Version du moteur" value={snapshot.engine_version ?? '—'} badge={true} />
          </div>
        )}
      </section>

      {/* 📊 Comportement de la position — MFE/MAE (Phase 3, cumulés tour par
          tour sur le doc parent trailing_levels/{ticket}), jamais inventés
          si la position n'a jamais été suivie. */}
      <section>
        <p className="mb-1 text-[10px] font-bold tracking-[0.14em] text-slate-500 uppercase">📊 Comportement de la position</p>
        {snapshot && (typeof snapshot.mfe_pct === 'number' || typeof snapshot.mae_pct === 'number') ? (
          <div className="grid grid-cols-2 gap-x-4">
            <Field label="Progression max favorable (MFE)" value={typeof snapshot.mfe_pct === 'number' ? `${snapshot.mfe_pct.toFixed(1)}%` : '—'} badge={true} />
            <Field label="Retracement max défavorable (MAE)" value={typeof snapshot.mae_pct === 'number' ? `${snapshot.mae_pct.toFixed(1)}%` : '—'} badge={true} />
            <Field label="Bougies suivies" value={typeof snapshot.candle_count === 'number' ? String(snapshot.candle_count) : '—'} badge={true} />
            <Field label="Unité de temps" value={snapshot.timeframe ?? '—'} badge={true} />
          </div>
        ) : (
          <p className="text-slate-500">Aucune donnée d'observation (position jamais suivie par le trailing stop, ou trade antérieur).</p>
        )}
      </section>

      {/* 🛡️ Gestion du trailing stop — historique chronologique déjà écrit à
          chaque bougie (trailing_levels/history), enrichi du code de
          déclenchement structuré quand disponible, sans toucher au texte
          déjà affiché. */}
      <section>
        <p className="mb-1 text-[10px] font-bold tracking-[0.14em] text-slate-500 uppercase">🛡️ Gestion du trailing stop</p>
        <div className="flex flex-col gap-1.5">
          {error && <p className="text-red-400">{error}</p>}
          {!error && history === null && <p className="text-slate-500">Chargement...</p>}
          {!error && history !== null && history.length === 0 && (
            <p className="text-slate-500">Aucun suivi trailing stop enregistré pour cette position.</p>
          )}
          {!error &&
            history?.map((h, i) => {
              const isSlMove = h.message?.includes('SL est passé')
              const triggerLabel = h.trigger_code && TRIGGER_CODE_LABELS[h.trigger_code]
              return (
                <p key={`${h.ts}-${i}`} className={isSlMove ? 'text-amber-300' : 'text-slate-400'}>
                  <span className="text-slate-500">{formatHistoryTime(h.ts)}</span> — {h.message}
                  {triggerLabel && <span className="text-slate-500"> ({triggerLabel})</span>}
                </p>
              )
            })}
        </div>
        <ClosureReason reason={trade.reason} comment={trade.comment} />
      </section>

      {/* 💰 Résultat financier — brut/frais/net déjà distincts en base (pas de
          double comptage du spread), R et performance % réels quand
          l'instantané existe, sinon repli clairement marqué "estimé". */}
      <section>
        <p className="mb-1 text-[10px] font-bold tracking-[0.14em] text-slate-500 uppercase">💰 Résultat financier</p>
        <div className="grid grid-cols-2 gap-x-4">
          <Field label="Brut" value={money(trade.profit)} />
          <Field label="Frais (swap + commission)" value={money(-Math.abs(fees))} />
          <Field label="Net" value={money(trade.net)} />
          <Field label="Classification" value={classification.label} />
          <Field label="R" value={rValue !== null ? formatR(rValue) : '—'} badge={realR !== null ? true : estimatedR !== null ? false : undefined} />
          <Field label="Performance" value={perfValue !== null ? formatSignedPct(perfValue) : '—'} badge={realPerf !== null ? true : estimatedPerf !== null ? false : undefined} />
        </div>
      </section>
    </div>
  )
}

export function TransactionsTable({ trades, pageTrades, page, totalPages, onPrevPage, onNextPage, accountSize, riskUnit }) {
  const [expandedTicket, setExpandedTicket] = useState(null)

  return (
    <div className="rounded-sm border border-white/10 bg-white/5 p-3">
      <div className="mb-2 flex items-center justify-between">
        <p className="text-xs font-bold tracking-[0.14em] text-slate-400 uppercase">Transactions</p>
        <span className="text-xs text-slate-500">{trades.length} au total</span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-left text-[10px]">
          <thead>
            <tr className="text-slate-500">
              <th className="pb-2 pr-1.5 font-normal">Date</th>
              <th className="pb-2 pr-1.5 font-normal">Type</th>
              <th className="pb-2 pr-1.5 font-normal">Vol.</th>
              <th className="pb-2 pr-1.5 font-normal">Prix</th>
              <th className="pb-2 font-normal">P&amp;L</th>
            </tr>
          </thead>
          <tbody>
            {pageTrades.map((t) => {
              const expanded = expandedTicket === t.positionId
              return (
                <Fragment key={t.positionId}>
                  <tr
                    onClick={() => setExpandedTicket(expanded ? null : t.positionId)}
                    className="cursor-pointer border-t border-white/5"
                  >
                    <td className="py-2 pr-1.5 whitespace-nowrap text-slate-400">{formatDate(t.closeTime)}</td>
                    <td
                      className={`py-2 pr-1.5 whitespace-nowrap font-semibold ${t.type === 'Sell' ? 'text-red-400' : 'text-emerald-400'}`}
                    >
                      {t.type === 'Sell' ? 'SELL' : 'BUY'}
                    </td>
                    <td className="py-2 pr-1.5 whitespace-nowrap text-slate-300">{formatVolume(t.volume)}</td>
                    <td className="py-2 pr-1.5 whitespace-nowrap text-slate-300">{formatPrice(t.priceClose)}</td>
                    <td className={`py-2 whitespace-nowrap font-semibold ${t.net >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                      {money(t.net)}
                    </td>
                  </tr>
                  {expanded && (
                    <tr className="border-t border-white/5 bg-white/5">
                      <td colSpan={5} className="p-3">
                        <p className="mb-2 text-[10px] font-bold tracking-[0.14em] text-slate-500 uppercase">
                          Récapitulatif — ticket {t.positionId}
                        </p>
                        <TradeRecap trade={t} accountSize={accountSize} riskUnit={riskUnit} />
                      </td>
                    </tr>
                  )}
                </Fragment>
              )
            })}
          </tbody>
        </table>
      </div>
      {totalPages > 1 && (
        <div className="mt-3 flex items-center justify-between">
          <button
            type="button"
            onClick={onPrevPage}
            disabled={page === 1}
            className="min-h-8 rounded-full border border-white/10 px-3 text-xs font-semibold text-white disabled:opacity-40"
          >
            ← Préc.
          </button>
          <span className="text-xs text-slate-500">
            {page} / {totalPages}
          </span>
          <button
            type="button"
            onClick={onNextPage}
            disabled={page === totalPages}
            className="min-h-8 rounded-full border border-white/10 px-3 text-xs font-semibold text-white disabled:opacity-40"
          >
            Suiv. →
          </button>
        </div>
      )}
    </div>
  )
}
