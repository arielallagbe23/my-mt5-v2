import { clampPct, computeBarMarkers, formatPct } from '../../lib/trailing'
import { formatPrice } from '../../lib/fibo'

// Graphique PE (0%) -> TP (100%) : mèche + clôture de la dernière bougie,
// paliers 25/50/75/95%, SL initial (figé) et SL actuellement appliqué.
// `compact` = mini-barre des cartes (pas de labels de prix, juste les
// marqueurs) ; sinon version détaillée de la modale (labels + légende).
export function TrailingBar({ doc, compact = false }) {
  const { stageMarkers, initialSl, currentSl, wick, close } = computeBarMarkers(doc)
  const fillPct = close ? clampPct(close.pct) : 0

  return (
    <div className={compact ? 'flex flex-col gap-1' : 'flex flex-col gap-2'}>
      <div className={`relative w-full rounded-full bg-white/10 ${compact ? 'h-1.5' : 'h-2.5'}`}>
        <div
          className="absolute inset-y-0 left-0 rounded-full bg-amber-500/60"
          style={{ width: `${fillPct}%` }}
        />
        {stageMarkers.map((marker) => (
          <div
            key={marker.key}
            className="absolute top-0 bottom-0 w-px bg-black/40"
            style={{ left: `${marker.pct}%` }}
          />
        ))}
        {initialSl && (
          <div
            className="absolute -top-1 -bottom-1 w-0.5 rounded-full bg-red-400/70"
            style={{ left: `${clampPct(initialSl.pct)}%` }}
            title="SL initial"
          />
        )}
        {currentSl && (
          <div
            className="absolute -top-1 -bottom-1 w-0.5 rounded-full bg-emerald-400"
            style={{ left: `${clampPct(currentSl.pct)}%` }}
            title="SL actuel"
          />
        )}
        {wick && (
          <div
            className="absolute -top-2 h-2 w-2 -translate-x-1/2 rotate-45 bg-slate-400/80"
            style={{ left: `${clampPct(wick.pct)}%` }}
            title={`Mèche : ${formatPct(wick.pct)}`}
          />
        )}
        {close && (
          <div
            className="absolute top-1/2 h-2.5 w-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full bg-white"
            style={{ left: `${fillPct}%` }}
            title={`Clôture : ${formatPct(close.pct)}`}
          />
        )}
      </div>

      {!compact && (
        <div className="flex justify-between text-[10px] font-semibold text-slate-500">
          <span>PE {typeof doc.entry === 'number' ? formatPrice(doc.entry) : ''}</span>
          <span>25 %</span>
          <span>50 %</span>
          <span>75 %</span>
          <span>95 %</span>
          <span>TP {typeof doc.tp === 'number' ? formatPrice(doc.tp) : ''}</span>
        </div>
      )}
    </div>
  )
}
