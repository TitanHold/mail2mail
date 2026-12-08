import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import {
  formatDurationMs,
  formatEtaMs,
  type FolderProgressSummary,
  type FolderStatusFilter,
  type FolderSyncStatus,
  type SyncProgressPoint,
} from '../utils/jmapLogParser';

interface SyncProgressChartsProps {
  timeline: SyncProgressPoint[];
  folders: FolderProgressSummary[];
  activeStatus?: FolderStatusFilter;
  onResetStatusFilter?: () => void;
}

function folderStatusPresentation(status: FolderSyncStatus): {
  label: string;
  className: string;
} {
  switch (status) {
    case 'completed':
      return { label: 'Completed', className: 'text-emerald-700 font-medium' };
    case 'failed':
      return { label: 'Failed', className: 'text-red-700 font-medium' };
    default:
      return { label: 'Syncing', className: 'text-blue-700 font-medium' };
  }
}

interface ProgressTooltipPayload {
  payload?: SyncProgressPoint;
}

function SyncTimelineTooltip({
  active,
  payload,
}: {
  active?: boolean;
  payload?: ProgressTooltipPayload[];
}) {
  if (!active || !payload || payload.length === 0 || !payload[0]?.payload) return null;
  const pt = payload[0].payload;
  return (
    <div className="rounded-md border border-slate-200 bg-white px-3 py-2.5 text-xs shadow-sm">
      <div className="font-semibold text-slate-900">
        {pt.mailboxName} · Page #{pt.seq}
      </div>
      <div className="mt-0.5 font-mono text-slate-500">{pt.timeLabel} UTC</div>
      <div className="mt-2 space-y-1 border-t border-slate-100 pt-2 tabular-nums">
        <div className="flex justify-between gap-6">
          <span className="text-slate-600">Cumulative fetched</span>
          <span className="font-mono font-semibold text-blue-700">
            {pt.cumulativeFetched.toLocaleString()}
          </span>
        </div>
        <div className="flex justify-between gap-6">
          <span className="text-slate-600">Checkpoint skipped</span>
          <span className="font-mono font-semibold text-teal-700">
            {pt.cumulativeSkipped.toLocaleString()}
          </span>
        </div>
        <div className="flex justify-between gap-6">
          <span className="text-slate-600">Page delta</span>
          <span className="font-mono text-slate-800">
            +{pt.pageFetched} fetched / +{pt.pageSkipped} skipped
          </span>
        </div>
        {pt.progressPct !== null && (
          <div className="flex justify-between gap-6">
            <span className="text-slate-600">Folder progress</span>
            <span className="font-mono text-slate-800">{pt.progressPct.toFixed(1)}%</span>
          </div>
        )}
        {pt.throughputMsgPerSec !== null && (
          <div className="flex justify-between gap-6">
            <span className="text-slate-600">Throughput</span>
            <span className="font-mono text-slate-800">
              {pt.throughputMsgPerSec.toFixed(1)} msg/s
            </span>
          </div>
        )}
        {pt.etaMs !== null && pt.etaMs > 0 && (
          <div className="flex justify-between gap-6">
            <span className="text-slate-600">Folder ETA</span>
            <span className="font-mono font-semibold text-blue-700">
              ~{formatEtaMs(pt.etaMs)}
            </span>
          </div>
        )}
      </div>
    </div>
  );
}

interface FolderTooltipPayload {
  payload?: FolderProgressSummary;
}

function FolderTooltip({
  active,
  payload,
}: {
  active?: boolean;
  payload?: FolderTooltipPayload[];
}) {
  if (!active || !payload || payload.length === 0 || !payload[0]?.payload) return null;
  const f = payload[0].payload;
  const statusInfo = folderStatusPresentation(f.status);
  return (
    <div className="rounded-md border border-slate-200 bg-white px-3 py-2.5 text-xs shadow-sm">
      <div className="flex items-center justify-between gap-4">
        <span className="font-semibold text-slate-900">{f.mailboxName}</span>
        <span className={statusInfo.className}>{statusInfo.label}</span>
      </div>
      <div className="mt-2 space-y-1 border-t border-slate-100 pt-2 tabular-nums">
        <div className="flex justify-between gap-6">
          <span className="text-slate-600">Server total</span>
          <span className="font-mono text-slate-900">{f.serverTotalEmails.toLocaleString()}</span>
        </div>
        <div className="flex justify-between gap-6">
          <span className="text-slate-600">Fetched</span>
          <span className="font-mono font-semibold text-blue-700">
            {f.fetchedTotal.toLocaleString()}
          </span>
        </div>
        <div className="flex justify-between gap-6">
          <span className="text-slate-600">Checkpoint skipped</span>
          <span className="font-mono font-semibold text-teal-700">
            {f.skippedTotal.toLocaleString()}
          </span>
        </div>
        <div className="flex justify-between gap-6">
          <span className="text-slate-600">Completion</span>
          <span className="font-mono text-slate-900">{f.completionPct.toFixed(1)}%</span>
        </div>
        <div className="flex justify-between gap-6">
          <span className="text-slate-600">Duration</span>
          <span className="font-mono text-slate-700">{formatDurationMs(f.durationMs)}</span>
        </div>
        {f.throughputMsgPerSec > 0 && (
          <div className="flex justify-between gap-6">
            <span className="text-slate-600">Velocity</span>
            <span className="font-mono text-slate-700">
              {f.throughputMsgPerSec.toFixed(1)} msg/s
            </span>
          </div>
        )}
        {f.status === 'syncing' && f.etaMs !== null && (
          <div className="flex justify-between gap-6">
            <span className="text-slate-600">Est. remaining</span>
            <span className="font-mono font-semibold text-blue-700">
              ~{formatEtaMs(f.etaMs)}
            </span>
          </div>
        )}
      </div>
    </div>
  );
}

export function SyncProgressCharts({
  timeline,
  folders,
  activeStatus = 'all',
  onResetStatusFilter,
}: SyncProgressChartsProps) {
  if (activeStatus !== 'all' && folders.length === 0) {
    const statusLabel = folderStatusPresentation(activeStatus).label;
    return (
      <div className="rounded-lg border border-slate-200 bg-white px-6 py-12 text-center">
        <p className="text-sm font-semibold text-slate-900">
          No mailbox folders match the {statusLabel} status filter
        </p>
        <p className="mt-1 text-xs text-slate-500">
          Select another status filter above or view all mailbox folders in the active time window.
        </p>
        {onResetStatusFilter && (
          <button
            type="button"
            onClick={onResetStatusFilter}
            className="mt-4 rounded-md bg-slate-900 px-3.5 py-2 text-xs font-medium text-white hover:bg-slate-800 transition-colors cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
          >
            Show All Folders
          </button>
        )}
      </div>
    );
  }

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
      <div className="rounded-lg border border-slate-200 bg-white p-5 lg:col-span-7">
        <div className="mb-4 flex items-center justify-between">
          <h3 className="text-sm font-semibold text-slate-900">
            Cumulative Message Throughput
          </h3>
          <span className="text-xs text-slate-500">
            {activeStatus === 'all'
              ? 'Stacked by outcome'
              : `Isolated to ${folderStatusPresentation(activeStatus).label.toLowerCase()} folders`}
          </span>
        </div>

        {timeline.length === 0 ? (
          <div className="flex h-64 items-center justify-center text-sm text-slate-500">
            No <code className="mx-1 font-mono text-slate-700">sync_progress</code> events found for the selected folders.
          </div>
        ) : (
          <div className="h-64 w-full">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={timeline} margin={{ top: 8, right: 28, left: 4, bottom: 0 }}>
                <defs>
                  <linearGradient id="fillFetched" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%" stopColor="#2563EB" stopOpacity={0.28} />
                    <stop offset="95%" stopColor="#2563EB" stopOpacity={0.03} />
                  </linearGradient>
                  <linearGradient id="fillSkipped" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="5%" stopColor="#0D9488" stopOpacity={0.25} />
                    <stop offset="95%" stopColor="#0D9488" stopOpacity={0.03} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" vertical={false} />
                <XAxis
                  dataKey="timeLabel"
                  tick={{ fontSize: 11, fill: '#64748B', fontFamily: 'var(--font-mono)' }}
                  axisLine={{ stroke: '#CBD5E1' }}
                  tickLine={false}
                  padding={{ left: 6, right: 12 }}
                  minTickGap={28}
                />
                <YAxis
                  tick={{ fontSize: 11, fill: '#64748B', fontFamily: 'var(--font-mono)' }}
                  axisLine={false}
                  tickLine={false}
                  width={46}
                />
                <Tooltip content={<SyncTimelineTooltip />} />
                <Legend
                  wrapperStyle={{ fontSize: '12px', paddingTop: '8px' }}
                  iconType="square"
                />
                <Area
                  type="monotone"
                  dataKey="cumulativeFetched"
                  name="Fetched Messages"
                  stackId="sync"
                  stroke="#2563EB"
                  strokeWidth={2}
                  fill="url(#fillFetched)"
                  isAnimationActive={false}
                />
                <Area
                  type="monotone"
                  dataKey="cumulativeSkipped"
                  name="Checkpoint Skipped"
                  stackId="sync"
                  stroke="#0D9488"
                  strokeWidth={2}
                  fill="url(#fillSkipped)"
                  isAnimationActive={false}
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        )}
      </div>

      <div className="rounded-lg border border-slate-200 bg-white p-5 lg:col-span-5 flex flex-col">
        <div className="mb-4 flex items-center justify-between">
          <h3 className="text-sm font-semibold text-slate-900">
            Folder Completion Breakdown
          </h3>
          <span className="text-xs text-slate-500">Per mailbox</span>
        </div>

        {folders.length === 0 ? (
          <div className="flex h-64 items-center justify-center text-sm text-slate-500">
            No mailbox summary events recorded.
          </div>
        ) : (
          <>
            <div className="h-48 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={folders} margin={{ top: 4, right: 12, left: 0, bottom: 4 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" vertical={false} />
                  <XAxis
                    dataKey="mailboxName"
                    interval={0}
                    tick={{ fontSize: 10, fill: '#475569' }}
                    axisLine={{ stroke: '#CBD5E1' }}
                    tickLine={false}
                  />
                  <YAxis
                    tick={{ fontSize: 11, fill: '#64748B', fontFamily: 'var(--font-mono)' }}
                    axisLine={false}
                    tickLine={false}
                    width={40}
                  />
                  <Tooltip content={<FolderTooltip />} />
                  <Bar
                    dataKey="fetchedTotal"
                    name="Fetched"
                    stackId="mb"
                    fill="#2563EB"
                    radius={[0, 0, 0, 0]}
                    maxBarSize={36}
                    isAnimationActive={false}
                  />
                  <Bar
                    dataKey="skippedTotal"
                    name="Checkpoint Skipped"
                    stackId="mb"
                    fill="#0D9488"
                    radius={[3, 3, 0, 0]}
                    maxBarSize={36}
                    isAnimationActive={false}
                  />
                </BarChart>
              </ResponsiveContainer>
            </div>

            <div className="mt-4 overflow-x-auto border-t border-slate-100 pt-3">
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="text-slate-500">
                    <th className="pb-1.5 font-medium">Mailbox</th>
                    <th className="pb-1.5 font-medium">Status</th>
                    <th className="pb-1.5 text-right font-medium">Fetched</th>
                    <th className="pb-1.5 text-right font-medium">Skipped</th>
                    <th className="pb-1.5 text-right font-medium">Done</th>
                    <th className="pb-1.5 text-right font-medium whitespace-nowrap">ETA / Time</th>
                    <th className="pb-1.5 text-right font-medium">Errors</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 font-mono tabular-nums">
                  {folders.map((f) => {
                    const statusInfo = folderStatusPresentation(f.status);
                    const etaOrDuration =
                      f.status === 'syncing'
                        ? f.etaMs !== null
                          ? `~${formatEtaMs(f.etaMs)}`
                          : '—'
                        : formatDurationMs(f.durationMs);
                    return (
                      <tr key={f.mailboxId} className="hover:bg-slate-50">
                        <td className="py-1.5 font-sans font-medium text-slate-800 whitespace-nowrap">
                          {f.mailboxName}
                        </td>
                        <td className={`py-1.5 font-sans whitespace-nowrap ${statusInfo.className}`}>
                          {statusInfo.label}
                        </td>
                        <td className="py-1.5 text-right text-slate-700">{f.fetchedTotal}</td>
                        <td className="py-1.5 text-right text-slate-600">{f.skippedTotal}</td>
                        <td className="py-1.5 text-right text-slate-800">{f.completionPct.toFixed(0)}%</td>
                        <td
                          className={`py-1.5 text-right whitespace-nowrap ${
                            f.status === 'syncing' ? 'font-semibold text-blue-700' : 'text-slate-600'
                          }`}
                        >
                          {etaOrDuration}
                        </td>
                        <td
                          className={`py-1.5 text-right font-semibold ${
                            f.reconciliationErrors > 0 ? 'text-red-600' : 'text-emerald-600'
                          }`}
                        >
                          {f.reconciliationErrors}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
