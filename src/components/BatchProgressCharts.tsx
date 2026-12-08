import { useMemo } from 'react';
import { Pause, Play, RotateCcw } from 'lucide-react';
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import {
  formatBatchDuration,
  type BatchStatusFilter,
} from '../utils/batchQueueParser';
import {
  filterBatchSeriesByStatus,
  formatElapsedTimeLabel,
  type BatchChartPoint,
  type BatchRealtimeState,
  type BatchTaskSeriesMeta,
} from '../utils/batchRealtimeTelemetry';

export type PlaybackSpeed = 1 | 2 | 5;

interface BatchProgressChartsProps {
  state: BatchRealtimeState;
  activeStatus: BatchStatusFilter;
  selectedTaskId: string;
  isLive: boolean;
  speed: PlaybackSpeed;
  onToggleLive: () => void;
  onChangeSpeed: (speed: PlaybackSpeed) => void;
  onResetStream: () => void;
  onSelectTaskId: (taskId: string) => void;
  onSelectStatusFilter: (status: BatchStatusFilter) => void;
}

interface ChartTooltipItem {
  payload?: BatchChartPoint;
}

function EtaCountdownTooltip({
  active,
  payload,
  series,
}: {
  active?: boolean;
  payload?: ChartTooltipItem[];
  series: BatchTaskSeriesMeta[];
}) {
  if (!active || !payload || payload.length === 0 || !payload[0]?.payload) return null;
  const pt = payload[0].payload;

  return (
    <div className="rounded-md border border-slate-200 bg-white px-3 py-2.5 text-xs shadow-sm">
      <div className="flex items-center justify-between gap-4">
        <span className="font-semibold text-slate-900">ETA Countdown</span>
        <span className="font-mono text-slate-500 tabular-nums">{pt.timeLabel}</span>
      </div>
      <div className="mt-2 space-y-1.5 border-t border-slate-100 pt-2 tabular-nums">
        <div className="flex items-center justify-between gap-6">
          <span className="font-medium text-slate-700">Queue ETA</span>
          <span className="font-mono font-semibold text-slate-900">
            {pt.aggregateEtaSec > 0 ? formatBatchDuration(pt.aggregateEtaSec) : '0.0s'}
          </span>
        </div>
        {series.map((s) => {
          const val = pt[s.etaKey];
          const numVal = typeof val === 'number' && Number.isFinite(val) ? val : null;
          return (
            <div key={s.taskId} className="flex items-center justify-between gap-6">
              <span className="inline-flex items-center gap-1.5 text-slate-600">
                <span
                  className="inline-block h-2 w-2 rounded-xs shrink-0"
                  style={{ backgroundColor: s.color }}
                  aria-hidden="true"
                />
                <span className="truncate max-w-[11rem]">{s.shortName}</span>
              </span>
              <span className="font-mono font-medium text-slate-800">
                {numVal !== null ? formatBatchDuration(numVal) : '—'}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function ThroughputTooltip({
  active,
  payload,
  series,
}: {
  active?: boolean;
  payload?: ChartTooltipItem[];
  series: BatchTaskSeriesMeta[];
}) {
  if (!active || !payload || payload.length === 0 || !payload[0]?.payload) return null;
  const pt = payload[0].payload;

  const ranked = [...series]
    .map((s) => {
      const raw = pt[s.throughputKey];
      const val = typeof raw === 'number' && Number.isFinite(raw) ? raw : 0;
      return { meta: s, rate: val };
    })
    .sort((a, b) => b.rate - a.rate);

  return (
    <div className="rounded-md border border-slate-200 bg-white px-3 py-2.5 text-xs shadow-sm">
      <div className="flex items-center justify-between gap-4">
        <span className="font-semibold text-slate-900">Conversion Throughput</span>
        <span className="font-mono text-slate-500 tabular-nums">{pt.timeLabel}</span>
      </div>
      <div className="mt-2 space-y-1.5 border-t border-slate-100 pt-2 tabular-nums">
        <div className="flex items-center justify-between gap-6">
          <span className="font-medium text-slate-700">Combined</span>
          <span className="font-mono font-semibold text-slate-900">
            {pt.aggregateThroughputMsgPerSec.toFixed(1)} msg/s
          </span>
        </div>
        {ranked.map(({ meta, rate }) => (
          <div key={meta.taskId} className="flex items-center justify-between gap-6">
            <span className="inline-flex items-center gap-1.5 text-slate-600">
              <span
                className="inline-block h-2 w-2 rounded-xs shrink-0"
                style={{ backgroundColor: meta.color }}
                aria-hidden="true"
              />
              <span className="truncate max-w-[11rem]">{meta.shortName}</span>
            </span>
            <span className="font-mono text-slate-800">{rate.toFixed(1)} msg/s</span>
          </div>
        ))}
      </div>
    </div>
  );
}

function statusTextPresentation(status: BatchTaskSeriesMeta['status']): {
  label: string;
  className: string;
} {
  if (status === 'running') return { label: 'Running', className: 'text-blue-700 font-medium' };
  if (status === 'completed') return { label: 'Completed', className: 'text-emerald-700 font-medium' };
  return { label: 'Failed', className: 'text-red-700 font-medium' };
}

const SPEED_OPTIONS: PlaybackSpeed[] = [1, 2, 5];

export function BatchProgressCharts({
  state,
  activeStatus,
  selectedTaskId,
  isLive,
  speed,
  onToggleLive,
  onChangeSpeed,
  onResetStream,
  onSelectTaskId,
  onSelectStatusFilter,
}: BatchProgressChartsProps) {
  const statusFilteredSeries = useMemo(() => {
    const filtered = filterBatchSeriesByStatus(state.seriesMeta, activeStatus);
    const rank: Record<BatchTaskSeriesMeta['status'], number> = {
      running: 0,
      completed: 1,
      failed: 2,
    };
    return [...filtered].sort((a, b) => rank[a.status] - rank[b.status]);
  }, [state.seriesMeta, activeStatus]);

  const effectiveSelectedTaskId = useMemo(() => {
    if (selectedTaskId === 'ALL') return 'ALL';
    return statusFilteredSeries.some((s) => s.taskId === selectedTaskId)
      ? selectedTaskId
      : 'ALL';
  }, [selectedTaskId, statusFilteredSeries]);

  const visibleThroughputSeries = useMemo(() => {
    if (effectiveSelectedTaskId === 'ALL') return statusFilteredSeries;
    return statusFilteredSeries.filter((s) => s.taskId === effectiveSelectedTaskId);
  }, [statusFilteredSeries, effectiveSelectedTaskId]);

  const etaSeries = useMemo(() => {
    return visibleThroughputSeries.filter((s) => {
      if (s.status === 'running') return true;
      return state.history.some((pt) => {
        const val = pt[s.etaKey];
        return typeof val === 'number' && val > 0;
      });
    });
  }, [visibleThroughputSeries, state.history]);

  const runningCount = useMemo(
    () => state.seriesMeta.filter((s) => s.status === 'running').length,
    [state.seriesMeta]
  );

  const queueTotals = useMemo(() => {
    let processed = 0;
    let total = 0;
    for (const s of state.seriesMeta) {
      processed += s.messagesProcessed;
      total += s.messagesTotal;
    }
    const pct = total > 0 ? Math.min(100, (processed / total) * 100) : 0;
    return { processed, total, pct };
  }, [state.seriesMeta]);

  const isActivelyStreaming = isLive && state.hasActiveTasks;

  return (
    <div data-testid="batch-progress-charts" className="space-y-4">
      {/* Replay simulation controls & aggregate ETA bar */}
      <div className="rounded-lg border border-slate-200 bg-white px-4 py-3">
        <div className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-600 tabular-nums">
            <span
              data-testid="batch-replay-mode-label"
              className={`font-semibold whitespace-nowrap ${
                !state.hasActiveTasks
                  ? 'text-emerald-700'
                  : isActivelyStreaming
                    ? 'text-amber-700'
                    : 'text-slate-700'
              }`}
            >
              {!state.hasActiveTasks
                ? 'Replay Complete'
                : isLive
                  ? 'Replay Simulation'
                  : 'Replay Paused'}
            </span>
            <span aria-hidden="true" className="text-slate-300">·</span>
            <span className="whitespace-nowrap">
              Queue ETA{' '}
              <strong
                data-testid="batch-queue-eta-readout"
                className="font-mono font-semibold text-slate-900"
              >
                {state.aggregateEtaSec > 0 ? formatBatchDuration(state.aggregateEtaSec) : '0.0s'}
              </strong>
            </span>
            <span aria-hidden="true" className="text-slate-300">·</span>
            <span className="whitespace-nowrap">
              Throughput{' '}
              <strong
                data-testid="batch-queue-throughput-readout"
                className="font-mono font-semibold text-slate-900"
              >
                {state.aggregateThroughputMsgPerSec.toFixed(1)} msg/s
              </strong>
            </span>
            <span aria-hidden="true" className="text-slate-300">·</span>
            <span className="font-mono text-slate-600 whitespace-nowrap">
              {runningCount} active · +{state.elapsedLiveSec.toFixed(0)}s replay
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={onToggleLive}
              disabled={!state.hasActiveTasks}
              aria-label={isLive ? 'Pause batch replay simulation' : 'Resume batch replay simulation'}
              className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-800 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50 transition-colors cursor-pointer whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
            >
              {isLive && state.hasActiveTasks ? (
                <>
                  <Pause className="h-3.5 w-3.5 text-slate-600" aria-hidden="true" />
                  <span>Pause Replay</span>
                </>
              ) : (
                <>
                  <Play className="h-3.5 w-3.5 text-blue-700" aria-hidden="true" />
                  <span>Resume Replay</span>
                </>
              )}
            </button>

            <div
              role="group"
              aria-label="Replay simulation speed"
              className="inline-flex items-center rounded-md border border-slate-200 bg-slate-100 p-0.5 shrink-0"
            >
              {SPEED_OPTIONS.map((opt) => {
                const active = speed === opt;
                return (
                  <button
                    key={opt}
                    type="button"
                    onClick={() => onChangeSpeed(opt)}
                    aria-pressed={active}
                    className={`rounded-sm px-2 py-1 font-mono text-xs font-medium transition-colors cursor-pointer whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 ${
                      active
                        ? 'bg-white text-slate-900 shadow-xs'
                        : 'text-slate-600 hover:text-slate-900'
                    }`}
                  >
                    {opt}×
                  </button>
                );
              })}
            </div>

            <button
              type="button"
              onClick={onResetStream}
              aria-label="Reset batch replay simulation timeline"
              className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 hover:text-slate-900 transition-colors cursor-pointer whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
            >
              <RotateCcw className="h-3.5 w-3.5 text-slate-500" aria-hidden="true" />
              <span>Reset Replay</span>
            </button>
          </div>
        </div>
        <p className="mt-2 border-t border-slate-100 pt-2 text-[11px] text-slate-500">
          Replay Mode projects ETA countdowns and per-task throughput from the loaded queue snapshot. Enable <strong className="font-medium text-slate-700">Watch File</strong> in the source bar to poll live local disk changes.
        </p>
      </div>

      {/* Dual Recharts visualization grid */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12 items-stretch">
        {/* Left Chart: Batch Task ETA Countdowns */}
        <div className="rounded-lg border border-slate-200 bg-white p-5 lg:col-span-6 flex flex-col">
          <div className="mb-4 flex items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-slate-900">
                Batch Task ETA Countdown
              </h3>
              <p className="text-xs text-slate-500">
                Remaining time-to-completion per active migration task
              </p>
            </div>
            <span className="font-mono text-xs text-slate-500 whitespace-nowrap shrink-0">
              Seconds (s)
            </span>
          </div>

          {etaSeries.length === 0 ? (
            <div className="flex flex-1 flex-col items-center justify-center rounded-md border border-dashed border-slate-200 bg-slate-50/60 px-4 py-12 text-center">
              <p className="text-sm font-medium text-slate-800">
                No active ETA countdowns for the current selection
              </p>
              <p className="mt-1 max-w-xs text-xs text-slate-500">
                {activeStatus !== 'all' && activeStatus !== 'running'
                  ? `Tasks in the "${activeStatus}" filter have already ended with 0s remaining.`
                  : 'All queued tasks have completed or halted.'}
              </p>
              <div className="mt-4 flex items-center gap-2">
                {activeStatus !== 'running' && runningCount > 0 && (
                  <button
                    type="button"
                    onClick={() => onSelectStatusFilter('running')}
                    className="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 cursor-pointer whitespace-nowrap"
                  >
                    View Running Tasks ({runningCount})
                  </button>
                )}
                {!state.hasActiveTasks && (
                  <button
                    type="button"
                    onClick={onResetStream}
                    className="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 cursor-pointer whitespace-nowrap"
                  >
                    Replay Countdown
                  </button>
                )}
              </div>
            </div>
          ) : (
            <div className="flex flex-1 flex-col justify-between gap-4">
              <div className="h-64 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <ComposedChart
                    data={state.history}
                    margin={{ top: 8, right: 16, left: 0, bottom: 0 }}
                  >
                    <defs>
                      {etaSeries.map((s) => (
                        <linearGradient
                          key={s.taskId}
                          id={`etaFill_${s.taskId.replace(/[^a-zA-Z0-9_-]/g, '_')}`}
                          x1="0"
                          y1="0"
                          x2="0"
                          y2="1"
                        >
                          <stop offset="5%" stopColor={s.color} stopOpacity={0.22} />
                          <stop offset="95%" stopColor={s.color} stopOpacity={0.02} />
                        </linearGradient>
                      ))}
                    </defs>
                    <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" vertical={false} />
                    <XAxis
                      type="number"
                      dataKey="elapsedSec"
                      domain={['dataMin', 'dataMax']}
                      tickFormatter={(v: number) => formatElapsedTimeLabel(v)}
                      tick={{ fontSize: 11, fill: '#64748B', fontFamily: 'var(--font-mono)' }}
                      axisLine={{ stroke: '#CBD5E1' }}
                      tickLine={false}
                      minTickGap={28}
                    />
                    <YAxis
                      tick={{ fontSize: 11, fill: '#64748B', fontFamily: 'var(--font-mono)' }}
                      axisLine={false}
                      tickLine={false}
                      width={44}
                      tickFormatter={(v: number) => `${Math.round(v)}s`}
                    />
                    <Tooltip content={<EtaCountdownTooltip series={etaSeries} />} />
                    <Legend
                      wrapperStyle={{ fontSize: '12px', paddingTop: '8px' }}
                      iconType="plainline"
                    />
                    {etaSeries.map((s) => (
                      <Area
                        key={s.taskId}
                        type="monotone"
                        dataKey={s.etaKey}
                        name={s.shortName}
                        stroke={s.color}
                        strokeWidth={2}
                        fill={`url(#etaFill_${s.taskId.replace(/[^a-zA-Z0-9_-]/g, '_')})`}
                        connectNulls
                        isAnimationActive={false}
                      />
                    ))}
                    {etaSeries.length > 1 && effectiveSelectedTaskId === 'ALL' && (
                      <Line
                        type="monotone"
                        dataKey="aggregateEtaSec"
                        name="Queue ETA"
                        stroke="#0F172A"
                        strokeWidth={1.75}
                        strokeDasharray="4 4"
                        dot={false}
                        isAnimationActive={false}
                      />
                    )}
                  </ComposedChart>
                </ResponsiveContainer>
              </div>

              <div className="border-t border-slate-100 pt-3 space-y-3">
                {etaSeries.map((s) => (
                  <div key={s.taskId} className="space-y-1.5 text-xs tabular-nums">
                    <div className="flex items-center justify-between gap-3">
                      <div className="flex items-center gap-2 min-w-0">
                        <span
                          className="h-2.5 w-2.5 rounded-xs shrink-0"
                          style={{ backgroundColor: s.color }}
                          aria-hidden="true"
                        />
                        <span className="font-medium text-slate-800 truncate">{s.name}</span>
                        <span className="font-mono text-[11px] uppercase text-slate-400 shrink-0">
                          {s.targetFormat}
                        </span>
                      </div>
                      <div className="flex items-center gap-3 font-mono shrink-0">
                        <span className="text-slate-500">
                          {s.messagesProcessed.toLocaleString()}/{s.messagesTotal.toLocaleString()} ({s.progressPct.toFixed(0)}%)
                        </span>
                        <span
                          className={`font-semibold min-w-[3.75rem] text-right ${
                            s.status === 'running' ? 'text-blue-700' : 'text-emerald-700'
                          }`}
                        >
                          {s.status === 'running'
                            ? `-${formatBatchDuration(s.currentEtaSec)}`
                            : 'Done'}
                        </span>
                      </div>
                    </div>
                    <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-100">
                      <div
                        className="h-full rounded-full transition-all duration-300"
                        style={{
                          width: `${Math.min(100, Math.max(0, s.progressPct))}%`,
                          backgroundColor: s.color,
                        }}
                      />
                    </div>
                  </div>
                ))}

                <div className="flex items-center justify-between border-t border-slate-100 pt-2.5 text-xs text-slate-600 tabular-nums">
                  <span>
                    Overall queue progress ·{' '}
                    <span className="font-mono text-slate-800">
                      {queueTotals.processed.toLocaleString()} / {queueTotals.total.toLocaleString()} msgs
                    </span>
                  </span>
                  <span className="font-mono font-semibold text-slate-900">
                    {queueTotals.pct.toFixed(1)}%
                  </span>
                </div>
              </div>
            </div>
          )}
        </div>

        {/* Right Chart: Individual Conversion Throughput Over Time */}
        <div className="rounded-lg border border-slate-200 bg-white p-5 lg:col-span-6 flex flex-col">
          <div className="mb-4 flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <h3 className="text-sm font-semibold text-slate-900">
                Individual Conversion Throughput
              </h3>
              <p className="text-xs text-slate-500">
                Per-task message velocity (msg/s) · click any task below to isolate
              </p>
            </div>

            <select
              aria-label="Isolate individual batch conversion task"
              value={effectiveSelectedTaskId}
              onChange={(e) => onSelectTaskId(e.target.value)}
              className="rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-mono text-slate-800 focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-600/20 max-w-[14rem]"
            >
              <option value="ALL">All visible tasks ({statusFilteredSeries.length})</option>
              {statusFilteredSeries.map((s) => (
                <option key={s.taskId} value={s.taskId}>
                  {s.shortName}
                </option>
              ))}
            </select>
          </div>

          {visibleThroughputSeries.length === 0 ? (
            <div className="flex flex-1 flex-col items-center justify-center rounded-md border border-dashed border-slate-200 bg-slate-50/60 px-4 py-12 text-center">
              <p className="text-sm font-medium text-slate-800">
                No tasks match the active status filter
              </p>
              <button
                type="button"
                onClick={() => onSelectStatusFilter('all')}
                className="mt-3 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 cursor-pointer"
              >
                Show All Tasks
              </button>
            </div>
          ) : (
            <>
              <div className="h-64 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart
                    data={state.history}
                    margin={{ top: 8, right: 16, left: 0, bottom: 0 }}
                  >
                    <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" vertical={false} />
                    <XAxis
                      type="number"
                      dataKey="elapsedSec"
                      domain={['dataMin', 'dataMax']}
                      tickFormatter={(v: number) => formatElapsedTimeLabel(v)}
                      tick={{ fontSize: 11, fill: '#64748B', fontFamily: 'var(--font-mono)' }}
                      axisLine={{ stroke: '#CBD5E1' }}
                      tickLine={false}
                      minTickGap={28}
                    />
                    <YAxis
                      tick={{ fontSize: 11, fill: '#64748B', fontFamily: 'var(--font-mono)' }}
                      axisLine={false}
                      tickLine={false}
                      width={46}
                      tickFormatter={(v: number) => `${Math.round(v)}`}
                    />
                    <Tooltip content={<ThroughputTooltip series={visibleThroughputSeries} />} />
                    {visibleThroughputSeries.map((s) => (
                      <Line
                        key={s.taskId}
                        type="monotone"
                        dataKey={s.throughputKey}
                        name={s.shortName}
                        stroke={s.color}
                        strokeWidth={s.status === 'running' ? 2.25 : 1.5}
                        strokeDasharray={s.status === 'failed' ? '3 3' : undefined}
                        dot={false}
                        activeDot={{ r: 4 }}
                        isAnimationActive={false}
                      />
                    ))}
                  </LineChart>
                </ResponsiveContainer>
              </div>

              <div className="mt-4 max-h-48 overflow-y-auto overflow-x-auto border-t border-slate-100 pt-3">
                <table className="w-full text-left text-xs">
                  <thead>
                    <tr className="text-slate-500">
                      <th className="pb-1.5 font-medium">Task</th>
                      <th className="pb-1.5 font-medium">Status</th>
                      <th className="pb-1.5 text-right font-medium whitespace-nowrap">Live Rate</th>
                      <th className="pb-1.5 text-right font-medium whitespace-nowrap">Avg Rate</th>
                      <th className="pb-1.5 text-right font-medium whitespace-nowrap">Peak</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 font-mono tabular-nums">
                    {statusFilteredSeries.map((s) => {
                      const statusInfo = statusTextPresentation(s.status);
                      const isSelected = effectiveSelectedTaskId === s.taskId;
                      return (
                        <tr
                          key={s.taskId}
                          className={isSelected ? 'bg-blue-50/60' : 'hover:bg-slate-50'}
                        >
                          <td className="py-1.5 pr-2 font-sans">
                            <button
                              type="button"
                              onClick={() =>
                                onSelectTaskId(isSelected ? 'ALL' : s.taskId)
                              }
                              aria-pressed={isSelected}
                              className="inline-flex items-center gap-1.5 text-left font-medium text-slate-800 hover:text-blue-700 cursor-pointer focus:outline-none focus-visible:underline"
                            >
                              <span
                                className="h-2 w-2 rounded-xs shrink-0"
                                style={{ backgroundColor: s.color }}
                                aria-hidden="true"
                              />
                              <span className="truncate max-w-[11rem]">{s.shortName}</span>
                            </button>
                          </td>
                          <td className={`py-1.5 font-sans whitespace-nowrap ${statusInfo.className}`}>
                            {statusInfo.label}
                          </td>
                          <td className="py-1.5 text-right text-slate-900 whitespace-nowrap">
                            {s.currentThroughputMsgPerSec.toFixed(1)} msg/s
                          </td>
                          <td className="py-1.5 text-right text-slate-600 whitespace-nowrap">
                            {s.avgThroughputMsgPerSec.toFixed(1)}
                          </td>
                          <td className="py-1.5 text-right text-slate-600 whitespace-nowrap">
                            {s.peakThroughputMsgPerSec.toFixed(1)}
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
    </div>
  );
}
