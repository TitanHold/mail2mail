import { useMemo } from 'react';
import {
  Area,
  Bar,
  BarChart,
  CartesianGrid,
  ComposedChart,
  Legend,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import {
  computeLatencyStats,
  filterApiTimeline,
  formatBytes,
  type ApiCallPoint,
  type MethodLatencyStat,
} from '../utils/jmapLogParser';

interface ApiLatencyChartsProps {
  timeline: ApiCallPoint[];
  methodStats: MethodLatencyStat[];
  availableMethods: string[];
  selectedMethod: string;
  onSelectMethod: (method: string) => void;
}

interface ApiTooltipPayload {
  payload?: ApiCallPoint;
}

function ApiLatencyTooltip({
  active,
  payload,
}: {
  active?: boolean;
  payload?: ApiTooltipPayload[];
}) {
  if (!active || !payload || payload.length === 0 || !payload[0]?.payload) return null;
  const pt = payload[0].payload;
  return (
    <div className="rounded-md border border-slate-200 bg-white px-3 py-2.5 text-xs shadow-sm max-w-xs">
      <div className="flex items-center justify-between gap-4">
        <span className="font-mono font-semibold text-slate-900">{pt.method}</span>
        <span
          className={`font-mono font-semibold ${pt.ok ? 'text-emerald-700' : 'text-red-600'}`}
        >
          HTTP {pt.httpStatus ?? (pt.ok ? 'OK' : 'ERR')}
        </span>
      </div>
      <div className="mt-0.5 font-mono text-slate-500">
        Request #{pt.seq} · {pt.timeLabel} UTC
      </div>
      <div className="mt-2 space-y-1 border-t border-slate-100 pt-2 tabular-nums">
        <div className="flex justify-between gap-6">
          <span className="text-slate-600">Response time</span>
          <span className="font-mono font-semibold text-slate-900">
            {pt.durationMs.toFixed(1)} ms
          </span>
        </div>
        {pt.responseBytes > 0 && (
          <div className="flex justify-between gap-6">
            <span className="text-slate-600">Response payload</span>
            <span className="font-mono text-slate-700">{formatBytes(pt.responseBytes)}</span>
          </div>
        )}
        {pt.error && (
          <div className="mt-1 rounded-xs bg-red-50 px-2 py-1 text-red-700 break-words">
            {pt.error}
          </div>
        )}
      </div>
    </div>
  );
}

interface MethodTooltipPayload {
  payload?: MethodLatencyStat;
}

function MethodStatsTooltip({
  active,
  payload,
}: {
  active?: boolean;
  payload?: MethodTooltipPayload[];
}) {
  if (!active || !payload || payload.length === 0 || !payload[0]?.payload) return null;
  const stat = payload[0].payload;
  return (
    <div className="rounded-md border border-slate-200 bg-white px-3 py-2.5 text-xs shadow-sm">
      <div className="font-mono font-semibold text-slate-900">{stat.method}</div>
      <div className="mt-2 space-y-1 border-t border-slate-100 pt-2 font-mono tabular-nums">
        <div className="flex justify-between gap-6">
          <span className="font-sans text-slate-600">Calls</span>
          <span className="text-slate-900">{stat.count}</span>
        </div>
        <div className="flex justify-between gap-6">
          <span className="font-sans text-slate-600">P50 (Median)</span>
          <span className="text-teal-700 font-semibold">{stat.p50Ms.toFixed(1)} ms</span>
        </div>
        <div className="flex justify-between gap-6">
          <span className="font-sans text-slate-600">Average</span>
          <span className="text-blue-700 font-semibold">{stat.avgMs.toFixed(1)} ms</span>
        </div>
        <div className="flex justify-between gap-6">
          <span className="font-sans text-slate-600">P95</span>
          <span className="text-amber-700 font-semibold">{stat.p95Ms.toFixed(1)} ms</span>
        </div>
        <div className="flex justify-between gap-6">
          <span className="font-sans text-slate-600">Max</span>
          <span className="text-slate-900">{stat.maxMs.toFixed(1)} ms</span>
        </div>
        <div className="flex justify-between gap-6">
          <span className="font-sans text-slate-600">Error rate</span>
          <span className={stat.errorCount > 0 ? 'text-red-600 font-semibold' : 'text-emerald-700'}>
            {stat.errorRatePct.toFixed(1)}% ({stat.errorCount})
          </span>
        </div>
      </div>
    </div>
  );
}

interface CustomDotProps {
  cx?: number;
  cy?: number;
  payload?: ApiCallPoint;
}

function LatencyDot({ cx, cy, payload }: CustomDotProps) {
  if (cx === undefined || cy === undefined || !payload) return null;
  if (!payload.ok) {
    return (
      <circle
        cx={cx}
        cy={cy}
        r={5}
        fill="#DC2626"
        stroke="#FFFFFF"
        strokeWidth={1.5}
      />
    );
  }
  return <circle cx={cx} cy={cy} r={2.5} fill="#2563EB" />;
}

export function ApiLatencyCharts({
  timeline,
  methodStats,
  availableMethods,
  selectedMethod,
  onSelectMethod,
}: ApiLatencyChartsProps) {
  const filteredTimeline = useMemo(
    () => filterApiTimeline(timeline, selectedMethod),
    [timeline, selectedMethod]
  );

  const filteredStats = useMemo(
    () =>
      computeLatencyStats(
        filteredTimeline.map((p) => p.durationMs),
        filteredTimeline.filter((p) => !p.ok).length
      ),
    [filteredTimeline]
  );

  const filterChoices = ['ALL', ...availableMethods];

  return (
    <section id="api-latency" aria-labelledby="api-latency-heading" className="scroll-mt-20">
      <div className="mb-3 flex flex-col gap-3 lg:flex-row lg:items-end lg:justify-between">
        <div>
          <h2 id="api-latency-heading" className="text-base font-semibold text-slate-900">
            API Response Times
          </h2>
          <p className="text-xs text-slate-500">
            Request-level JMAP latency in milliseconds with failed HTTP calls highlighted in crimson and per-method percentile comparisons.
          </p>
        </div>

        <div
          role="group"
          aria-label="Filter API latency by JMAP method"
          className="flex flex-wrap items-center gap-1 lg:flex-nowrap shrink-0"
        >
          {filterChoices.map((method) => {
            const active = selectedMethod === method;
            return (
              <button
                key={method}
                type="button"
                onClick={() => onSelectMethod(method)}
                aria-pressed={active}
                className={`rounded-md px-2 py-1 text-xs font-medium transition-colors cursor-pointer whitespace-nowrap focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 ${
                  active
                    ? 'bg-slate-900 text-white'
                    : 'border border-slate-200 bg-white text-slate-700 hover:bg-slate-100'
                }`}
              >
                {method === 'ALL' ? 'All Methods' : method}
              </button>
            );
          })}
        </div>
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <div className="rounded-lg border border-slate-200 bg-white p-5 lg:col-span-7">
          <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-slate-900">
              Response Latency Timeline
              {selectedMethod !== 'ALL' ? ` · ${selectedMethod}` : ''}
            </h3>
            <div className="flex items-center gap-3 text-xs font-mono text-slate-600 tabular-nums">
              <span>avg {filteredStats.avgMs.toFixed(1)} ms</span>
              <span className="text-slate-300">·</span>
              <span className="text-amber-700 font-medium">p95 {filteredStats.p95Ms.toFixed(0)} ms</span>
              <span className="text-slate-300">·</span>
              <span>{filteredStats.count} reqs</span>
            </div>
          </div>

          {filteredTimeline.length === 0 ? (
            <div className="flex h-64 items-center justify-center text-sm text-slate-500">
              No API timing records match the selected method filter.
            </div>
          ) : (
            <div className="h-64 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <ComposedChart
                  data={filteredTimeline}
                  margin={{ top: 18, right: 28, left: 4, bottom: 0 }}
                >
                  <defs>
                    <linearGradient id="fillLatency" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="5%" stopColor="#2563EB" stopOpacity={0.22} />
                      <stop offset="95%" stopColor="#2563EB" stopOpacity={0.02} />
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
                    unit="ms"
                    width={54}
                  />
                  <Tooltip content={<ApiLatencyTooltip />} />
                  <ReferenceLine
                    y={filteredStats.p95Ms}
                    stroke="#D97706"
                    strokeDasharray="4 4"
                    strokeWidth={1.5}
                    label={{
                      value: `P95 ${Math.round(filteredStats.p95Ms)}ms`,
                      position: 'top',
                      fill: '#B45309',
                      fontSize: 10,
                      fontFamily: 'var(--font-mono)',
                    }}
                  />
                  <Area
                    type="monotone"
                    dataKey="durationMs"
                    name="Response Time (ms)"
                    stroke="#2563EB"
                    strokeWidth={2}
                    fill="url(#fillLatency)"
                    dot={<LatencyDot />}
                    activeDot={{ r: 5, fill: '#1D4ED8', stroke: '#FFFFFF', strokeWidth: 2 }}
                    isAnimationActive={false}
                  />
                </ComposedChart>
              </ResponsiveContainer>
            </div>
          )}

          <div className="mt-3 flex flex-wrap items-center gap-4 border-t border-slate-100 pt-2.5 text-xs text-slate-500">
            <span className="inline-flex items-center gap-1.5">
              <span className="inline-block h-2.5 w-2.5 rounded-full bg-blue-600" aria-hidden="true" />
              <span>HTTP 2xx success</span>
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="inline-block h-2.5 w-2.5 rounded-full bg-red-600" aria-hidden="true" />
              <span>HTTP error / timeout</span>
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="inline-block w-4 border-t-2 border-dashed border-amber-600" aria-hidden="true" />
              <span>P95 threshold</span>
            </span>
          </div>
        </div>

        <div className="rounded-lg border border-slate-200 bg-white p-5 lg:col-span-5 flex flex-col">
          <div className="mb-4 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-900">
              Latency by JMAP Method
            </h3>
            <span className="text-xs text-slate-500">P50 / Avg / P95 (ms)</span>
          </div>

          {methodStats.length === 0 ? (
            <div className="flex h-64 items-center justify-center text-sm text-slate-500">
              No method latency statistics available.
            </div>
          ) : (
            <>
              <div className="h-52 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={methodStats} margin={{ top: 4, right: 10, left: 16, bottom: 6 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" vertical={false} />
                    <XAxis
                      dataKey="method"
                      tick={{ fontSize: 10, fill: '#475569', fontFamily: 'var(--font-mono)' }}
                      axisLine={{ stroke: '#CBD5E1' }}
                      tickLine={false}
                      interval={0}
                      angle={-18}
                      textAnchor="end"
                      height={48}
                    />
                    <YAxis
                      tick={{ fontSize: 11, fill: '#64748B', fontFamily: 'var(--font-mono)' }}
                      axisLine={false}
                      tickLine={false}
                      width={42}
                    />
                    <Tooltip content={<MethodStatsTooltip />} />
                    <Legend wrapperStyle={{ fontSize: '11px' }} iconType="square" />
                    <Bar dataKey="p50Ms" name="P50" fill="#0D9488" maxBarSize={18} isAnimationActive={false} />
                    <Bar dataKey="avgMs" name="Avg" fill="#2563EB" maxBarSize={18} isAnimationActive={false} />
                    <Bar dataKey="p95Ms" name="P95" fill="#D97706" maxBarSize={18} isAnimationActive={false} />
                  </BarChart>
                </ResponsiveContainer>
              </div>

              <div className="mt-3 overflow-x-auto border-t border-slate-100 pt-3">
                <table className="w-full text-left text-xs">
                  <thead>
                    <tr className="text-slate-500">
                      <th className="pb-1.5 font-medium">Method</th>
                      <th className="pb-1.5 text-right font-medium">Calls</th>
                      <th className="pb-1.5 text-right font-medium">Avg</th>
                      <th className="pb-1.5 text-right font-medium">P95</th>
                      <th className="pb-1.5 text-right font-medium">Err %</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 font-mono tabular-nums">
                    {methodStats.map((m) => (
                      <tr
                        key={m.method}
                        onClick={() =>
                          onSelectMethod(selectedMethod === m.method ? 'ALL' : m.method)
                        }
                        className={`cursor-pointer transition-colors ${
                          selectedMethod === m.method ? 'bg-blue-50/70' : 'hover:bg-slate-50'
                        }`}
                      >
                        <td className="py-1.5 font-medium text-slate-800">{m.method}</td>
                        <td className="py-1.5 text-right text-slate-600">{m.count}</td>
                        <td className="py-1.5 text-right text-slate-700">{m.avgMs.toFixed(0)}ms</td>
                        <td className="py-1.5 text-right text-slate-900">{m.p95Ms.toFixed(0)}ms</td>
                        <td
                          className={`py-1.5 text-right font-semibold ${
                            m.errorCount > 0 ? 'text-red-600' : 'text-emerald-600'
                          }`}
                        >
                          {m.errorRatePct.toFixed(1)}%
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </div>
      </div>
    </section>
  );
}
