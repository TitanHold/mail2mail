import {
  formatDurationMs,
  formatEtaMs,
  formatUtcTimeShort,
  type CompletionTracking,
  type ParsedJmapLog,
} from '../utils/jmapLogParser';

interface CompletionProgressBannerProps {
  tracking: CompletionTracking;
  runStatus: ParsedJmapLog['status'];
}

function getProgressHeadlineStatus(
  tracking: CompletionTracking,
  runStatus: ParsedJmapLog['status']
): { text: string; className: string } {
  if (!tracking.isComplete) {
    return {
      text: 'In Progress — Estimating Time to Completion',
      className: 'text-blue-700 font-semibold',
    };
  }
  if (runStatus === 'failed') {
    return { text: 'Sync Stopped With Failure', className: 'text-red-700 font-semibold' };
  }
  if (runStatus === 'completed_with_errors' || tracking.failedFolders > 0) {
    return { text: 'Completed With Errors', className: 'text-amber-700 font-semibold' };
  }
  return { text: 'Sync Complete', className: 'text-emerald-700 font-semibold' };
}

export function CompletionProgressBanner({
  tracking,
  runStatus,
}: CompletionProgressBannerProps) {
  const statusInfo = getProgressHeadlineStatus(tracking, runStatus);
  const remainingPct = Math.max(
    0,
    Math.round((100 - tracking.fetchedPct - tracking.skippedPct) * 100) / 100
  );

  const etaHeadline = tracking.isComplete
    ? '0 s (Complete)'
    : tracking.estimatedRemainingMs !== null
      ? `~${formatEtaMs(tracking.estimatedRemainingMs)}`
      : 'Calculating';

  const etaSubtext = tracking.isComplete
    ? tracking.estimatedFinishUtc
      ? `Finished ${formatUtcTimeShort(tracking.estimatedFinishUtc)} UTC`
      : 'All target folders finalized'
    : tracking.estimatedFinishUtc
      ? `Est. finish ${formatUtcTimeShort(tracking.estimatedFinishUtc)} UTC`
      : 'Waiting for throughput samples';

  const folderBreakdownParts: string[] = [];
  if (tracking.syncingFolders > 0) {
    folderBreakdownParts.push(`${tracking.syncingFolders} syncing`);
  }
  if (tracking.completedFolders > 0) {
    folderBreakdownParts.push(`${tracking.completedFolders} clean`);
  }
  if (tracking.failedFolders > 0) {
    folderBreakdownParts.push(`${tracking.failedFolders} with errors`);
  }
  const folderSubtext =
    folderBreakdownParts.length > 0
      ? folderBreakdownParts.join(' · ')
      : `${tracking.totalFolders} folders tracked`;

  return (
    <div
      aria-label="Sync progress and time to completion tracking"
      className="rounded-lg border border-slate-200 bg-white p-5"
    >
      <div className="flex flex-col gap-2 sm:flex-row sm:items-baseline sm:justify-between">
        <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
          <h3 className="text-sm font-semibold text-slate-900">
            Progress &amp; Time to Completion
          </h3>
          <span className="hidden sm:inline text-slate-300" aria-hidden="true">
            ·
          </span>
          <span className={`text-xs ${statusInfo.className}`}>{statusInfo.text}</span>
        </div>

        <div className="flex items-baseline gap-2 tabular-nums">
          <span className="text-lg font-bold tracking-tight text-slate-900 font-mono">
            {tracking.overallProgressPct.toFixed(1)}%
          </span>
          <span className="text-xs text-slate-500 font-mono">
            {tracking.processedMessages.toLocaleString()} /{' '}
            {tracking.totalServerMessages.toLocaleString()} messages
          </span>
        </div>
      </div>

      {/* Stacked Linear Progress Bar */}
      <div className="mt-3">
        <div
          role="progressbar"
          aria-label="Overall JMAP sync completion percentage"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={Math.round(tracking.overallProgressPct)}
          className="flex h-2.5 w-full overflow-hidden rounded-xs bg-slate-100"
        >
          {tracking.fetchedPct > 0 && (
            <div
              className="h-full bg-blue-600 transition-all duration-200"
              style={{ width: `${tracking.fetchedPct}%` }}
            />
          )}
          {tracking.skippedPct > 0 && (
            <div
              className="h-full bg-teal-600 transition-all duration-200"
              style={{ width: `${tracking.skippedPct}%` }}
            />
          )}
        </div>

        <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-slate-500 tabular-nums">
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block h-2 w-2 rounded-xs bg-blue-600" aria-hidden="true" />
            <span>
              Fetched <strong className="font-mono text-slate-700">{tracking.fetchedMessages.toLocaleString()}</strong> ({tracking.fetchedPct.toFixed(1)}%)
            </span>
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block h-2 w-2 rounded-xs bg-teal-600" aria-hidden="true" />
            <span>
              Checkpoint skipped <strong className="font-mono text-slate-700">{tracking.skippedMessages.toLocaleString()}</strong> ({tracking.skippedPct.toFixed(1)}%)
            </span>
          </span>
          {remainingPct > 0 && (
            <span className="inline-flex items-center gap-1.5">
              <span className="inline-block h-2 w-2 rounded-xs bg-slate-200" aria-hidden="true" />
              <span>
                Unprocessed{' '}
                <strong className="font-mono text-slate-700">
                  {Math.max(0, tracking.totalServerMessages - tracking.processedMessages).toLocaleString()}
                </strong>{' '}
                ({remainingPct.toFixed(1)}%)
              </span>
            </span>
          )}
        </div>
      </div>

      {/* 4-Column ETA & Velocity Metrics */}
      <div className="mt-4 grid grid-cols-2 gap-4 border-t border-slate-100 pt-3.5 sm:grid-cols-4">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
            Time to Completion
          </p>
          <p
            className={`mt-1 text-base font-bold font-mono tabular-nums ${
              tracking.isComplete ? 'text-emerald-700' : 'text-blue-700'
            }`}
          >
            {etaHeadline}
          </p>
          <p className="mt-0.5 text-[11px] text-slate-500 font-mono tabular-nums">
            {etaSubtext}
          </p>
        </div>

        <div>
          <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
            Sync Velocity
          </p>
          <p className="mt-1 text-base font-bold text-slate-900 font-mono tabular-nums">
            {tracking.avgThroughputMsgPerSec.toFixed(1)} msg/s
          </p>
          <p className="mt-0.5 text-[11px] text-slate-500 font-mono tabular-nums">
            Recent {tracking.recentThroughputMsgPerSec.toFixed(1)} msg/s
          </p>
        </div>

        <div>
          <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
            Elapsed / Est. Total
          </p>
          <p className="mt-1 text-base font-bold text-slate-900 font-mono tabular-nums">
            {formatDurationMs(tracking.elapsedMs)}
          </p>
          <p className="mt-0.5 text-[11px] text-slate-500 font-mono tabular-nums">
            {tracking.isComplete
              ? 'Final elapsed duration'
              : tracking.estimatedTotalDurationMs !== null
                ? `of ~${formatEtaMs(tracking.estimatedTotalDurationMs)} est. total`
                : 'Estimating total span'}
          </p>
        </div>

        <div>
          <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
            Remaining Workload
          </p>
          <p className="mt-1 text-base font-bold text-slate-900 font-mono tabular-nums">
            {tracking.remainingMessages.toLocaleString()} msgs
          </p>
          <p className="mt-0.5 text-[11px] text-slate-500 tabular-nums">
            {folderSubtext}
          </p>
        </div>
      </div>
    </div>
  );
}
