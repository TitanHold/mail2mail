import {
  formatBytes,
  formatDurationMs,
  type ParsedJmapLog,
} from '../utils/jmapLogParser';

interface KpiSummaryStripProps {
  log: ParsedJmapLog;
}

export function KpiSummaryStrip({ log }: KpiSummaryStripProps) {
  const { syncTotals, overallApiLatency, reconciliationErrors, overallErrorRatePct } = log;
  const totalProcessed = syncTotals.messagesFetched + syncTotals.messagesSkipped;
  const syncCoveragePct =
    syncTotals.messagesQueried > 0
      ? Math.min(100, (totalProcessed / syncTotals.messagesQueried) * 100)
      : 0;

  const hasErrors = overallErrorRatePct > 0 || reconciliationErrors.length > 0;

  return (
    <section
      id="overview"
      aria-label="Key JMAP synchronization metrics"
      className="grid grid-cols-1 divide-y divide-slate-200 rounded-lg border border-slate-200 bg-white sm:grid-cols-2 sm:divide-y-0 lg:grid-cols-4 lg:divide-x"
    >
      <div className="p-5 sm:border-b sm:border-r sm:border-slate-200 lg:border-b-0 lg:border-r-0">
        <p className="text-xs font-semibold uppercase tracking-wider text-slate-500">
          Messages Synced
        </p>
        <div className="mt-2 flex items-baseline gap-2">
          <span className="text-2xl font-bold tracking-tight text-slate-900 font-mono tabular-nums">
            {syncTotals.messagesFetched.toLocaleString()}
          </span>
          <span className="text-xs font-medium text-slate-500 tabular-nums">
            of {syncTotals.messagesQueried.toLocaleString()} queried
          </span>
        </div>
        <p className="mt-2 text-xs text-slate-600 tabular-nums">
          {syncTotals.messagesSkipped.toLocaleString()} skipped via checkpoint ({syncTotals.checkpointSkipRatePct.toFixed(1)}%) · {syncCoveragePct.toFixed(1)}% covered
        </p>
      </div>

      <div className="p-5 sm:border-b sm:border-slate-200 lg:border-b-0">
        <p className="text-xs font-semibold uppercase tracking-wider text-slate-500">
          API Response Time
        </p>
        <div className="mt-2 flex items-baseline gap-2">
          <span className="text-2xl font-bold tracking-tight text-slate-900 font-mono tabular-nums">
            {overallApiLatency.avgMs.toFixed(1)} ms
          </span>
          <span className="text-xs font-medium text-slate-500 font-mono tabular-nums">
            p95 {overallApiLatency.p95Ms.toFixed(0)} ms
          </span>
        </div>
        <p className="mt-2 text-xs text-slate-600 tabular-nums">
          p50 {overallApiLatency.p50Ms.toFixed(1)} ms · max {overallApiLatency.maxMs.toFixed(0)} ms · {overallApiLatency.count} API calls
        </p>
      </div>

      <div className="p-5 sm:border-r sm:border-slate-200 lg:border-r-0">
        <p className="text-xs font-semibold uppercase tracking-wider text-slate-500">
          API &amp; Blob Error Rate
        </p>
        <div className="mt-2 flex items-baseline gap-2">
          <span
            className={`text-2xl font-bold tracking-tight font-mono tabular-nums ${
              overallErrorRatePct >= 5
                ? 'text-red-600'
                : overallErrorRatePct > 0
                  ? 'text-amber-600'
                  : 'text-emerald-600'
            }`}
          >
            {overallErrorRatePct.toFixed(2)}%
          </span>
          <span className="text-xs font-medium text-slate-500 tabular-nums">
            {overallApiLatency.errorCount + syncTotals.blobsFailed} failed requests
          </span>
        </div>
        <p className="mt-2 text-xs text-slate-600 tabular-nums">
          {overallApiLatency.errorCount} HTTP API errors · {syncTotals.blobsFailed} blob download failures
        </p>
      </div>

      <div className="p-5">
        <p className="text-xs font-semibold uppercase tracking-wider text-slate-500">
          Reconciliation &amp; Transfer
        </p>
        <div className="mt-2 flex items-baseline gap-2">
          <span
            className={`text-2xl font-bold tracking-tight font-mono tabular-nums ${
              hasErrors && reconciliationErrors.length > 0 ? 'text-red-600' : 'text-emerald-600'
            }`}
          >
            {reconciliationErrors.length}
          </span>
          <span className="text-xs font-medium text-slate-500">
            reconciliation {reconciliationErrors.length === 1 ? 'error' : 'errors'}
          </span>
        </div>
        <p className="mt-2 text-xs text-slate-600 tabular-nums">
          {syncTotals.foldersScanned} folders · {formatBytes(syncTotals.totalResponseBytes)} received · {formatDurationMs(log.durationMs)}
        </p>
      </div>
    </section>
  );
}
