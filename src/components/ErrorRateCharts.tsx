import { CheckCircle2 } from 'lucide-react';
import {
  Area,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ComposedChart,
  Legend,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import type {
  ErrorRatePoint,
  HttpStatusStat,
  ReconciliationCodeStat,
} from '../utils/jmapLogParser';

interface ErrorRateChartsProps {
  errorRateTimeline: ErrorRatePoint[];
  reconciliationByCode: ReconciliationCodeStat[];
  httpStatusBreakdown: HttpStatusStat[];
  overallErrorRatePct: number;
  totalReconciliationErrors: number;
}

interface ErrorRateTooltipPayload {
  payload?: ErrorRatePoint;
}

function ErrorRateTooltip({
  active,
  payload,
}: {
  active?: boolean;
  payload?: ErrorRateTooltipPayload[];
}) {
  if (!active || !payload || payload.length === 0 || !payload[0]?.payload) return null;
  const pt = payload[0].payload;
  return (
    <div className="rounded-md border border-slate-200 bg-white px-3 py-2.5 text-xs shadow-sm">
      <div className="flex items-center justify-between gap-4">
        <span className="font-mono font-semibold text-slate-900">
          Req #{pt.seq} · {pt.method}
        </span>
        <span className={`font-mono font-semibold ${pt.isError ? 'text-red-600' : 'text-emerald-700'}`}>
          HTTP {pt.httpStatus ?? (pt.isError ? 'ERR' : 'OK')}
        </span>
      </div>
      <div className="mt-0.5 font-mono text-slate-500">{pt.timeLabel} UTC</div>
      <div className="mt-2 space-y-1 border-t border-slate-100 pt-2 font-mono tabular-nums">
        <div className="flex justify-between gap-6">
          <span className="font-sans text-slate-600">Rolling error rate (6-req)</span>
          <span className="font-semibold text-red-600">{pt.rollingErrorRatePct.toFixed(1)}%</span>
        </div>
        <div className="flex justify-between gap-6">
          <span className="font-sans text-slate-600">Cumulative error rate</span>
          <span className="font-semibold text-amber-700">{pt.cumulativeErrorRatePct.toFixed(1)}%</span>
        </div>
        <div className="flex justify-between gap-6">
          <span className="font-sans text-slate-600">Cumulative API errors</span>
          <span className="text-slate-800">{pt.apiErrorsCumulative}</span>
        </div>
        <div className="flex justify-between gap-6">
          <span className="font-sans text-slate-600">Cumulative reconciliation errors</span>
          <span className="font-semibold text-slate-900">{pt.reconciliationErrorsCumulative}</span>
        </div>
      </div>
    </div>
  );
}

interface RecTooltipPayload {
  payload?: ReconciliationCodeStat;
}

function ReconciliationCodeTooltip({
  active,
  payload,
}: {
  active?: boolean;
  payload?: RecTooltipPayload[];
}) {
  if (!active || !payload || payload.length === 0 || !payload[0]?.payload) return null;
  const item = payload[0].payload;
  return (
    <div className="rounded-md border border-slate-200 bg-white px-3 py-2.5 text-xs shadow-sm max-w-xs">
      <div className="font-mono font-semibold text-slate-900">{item.code}</div>
      <div className="mt-1.5 space-y-1 tabular-nums">
        <div className="flex justify-between gap-6">
          <span className="text-slate-600">Occurrences</span>
          <span className="font-mono font-semibold text-red-600">{item.count}</span>
        </div>
        {item.folders.length > 0 && (
          <div className="text-slate-600">
            Mailboxes: <span className="text-slate-900 font-medium">{item.folders.join(', ')}</span>
          </div>
        )}
      </div>
    </div>
  );
}

const REC_BAR_COLORS = ['#DC2626', '#EA580C', '#D97706', '#B91C1C', '#9A3412'];

export function ErrorRateCharts({
  errorRateTimeline,
  reconciliationByCode,
  httpStatusBreakdown,
  overallErrorRatePct,
  totalReconciliationErrors,
}: ErrorRateChartsProps) {
  const totalHttpRequests = httpStatusBreakdown.reduce((sum, s) => sum + s.count, 0);

  return (
    <section id="error-rates" aria-labelledby="error-rates-heading" className="scroll-mt-20">
      <div className="mb-3 flex flex-col gap-1 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h2 id="error-rates-heading" className="text-base font-semibold text-slate-900">
            Error Rates &amp; Reconciliation Integrity
          </h2>
          <p className="text-xs text-slate-500">
            Rolling network error percentages (HTTP 4xx/5xx &amp; failed blobs) paired with JMAP reconciliation discrepancies by error code.
          </p>
        </div>
        <span className="text-xs font-mono text-slate-500 tabular-nums">
          {overallErrorRatePct.toFixed(2)}% overall error rate · {totalReconciliationErrors} reconciliation alerts
        </span>
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <div className="rounded-lg border border-slate-200 bg-white p-5 lg:col-span-7">
          <div className="mb-4 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-900">
              Error Rate &amp; Reconciliation Trend
            </h3>
            <span className="text-xs text-slate-500">Rolling 6-call window vs. cumulative</span>
          </div>

          {errorRateTimeline.length === 0 ? (
            <div className="flex h-64 items-center justify-center text-sm text-slate-500">
              No API or blob network operations recorded in this log.
            </div>
          ) : (
            <div className="h-64 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <ComposedChart
                  data={errorRateTimeline}
                  margin={{ top: 8, right: 12, left: 0, bottom: 0 }}
                >
                  <defs>
                    <linearGradient id="fillErrorRate" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="5%" stopColor="#DC2626" stopOpacity={0.22} />
                      <stop offset="95%" stopColor="#DC2626" stopOpacity={0.02} />
                    </linearGradient>
                  </defs>
                  <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" vertical={false} />
                  <XAxis
                    dataKey="timeLabel"
                    tick={{ fontSize: 11, fill: '#64748B', fontFamily: 'var(--font-mono)' }}
                    axisLine={{ stroke: '#CBD5E1' }}
                    tickLine={false}
                    padding={{ left: 6, right: 10 }}
                    minTickGap={28}
                  />
                  <YAxis
                    yAxisId="pct"
                    domain={[0, (dataMax: number) => Math.max(25, Math.ceil(dataMax / 10) * 10)]}
                    tick={{ fontSize: 11, fill: '#64748B', fontFamily: 'var(--font-mono)' }}
                    axisLine={false}
                    tickLine={false}
                    unit="%"
                    width={46}
                  />
                  <YAxis
                    yAxisId="count"
                    orientation="right"
                    allowDecimals={false}
                    domain={[0, (dataMax: number) => Math.max(2, dataMax + 1)]}
                    tick={{ fontSize: 11, fill: '#475569', fontFamily: 'var(--font-mono)' }}
                    axisLine={false}
                    tickLine={false}
                    width={32}
                  />
                  <Tooltip content={<ErrorRateTooltip />} />
                  <Legend wrapperStyle={{ fontSize: '12px', paddingTop: '8px' }} iconType="square" />
                  <Area
                    yAxisId="pct"
                    type="monotone"
                    dataKey="rollingErrorRatePct"
                    name="Rolling Error Rate (%)"
                    stroke="#DC2626"
                    strokeWidth={2}
                    fill="url(#fillErrorRate)"
                    isAnimationActive={false}
                  />
                  <Line
                    yAxisId="pct"
                    type="monotone"
                    dataKey="cumulativeErrorRatePct"
                    name="Cumulative Error Rate (%)"
                    stroke="#D97706"
                    strokeWidth={2}
                    dot={false}
                    isAnimationActive={false}
                  />
                  <Line
                    yAxisId="count"
                    type="stepAfter"
                    dataKey="reconciliationErrorsCumulative"
                    name="Reconciliation Errors (count)"
                    stroke="#0F172A"
                    strokeWidth={2}
                    strokeDasharray="4 3"
                    dot={false}
                    isAnimationActive={false}
                  />
                </ComposedChart>
              </ResponsiveContainer>
            </div>
          )}

          {httpStatusBreakdown.length > 0 && (
            <div className="mt-4 border-t border-slate-100 pt-3">
              <div className="mb-2 flex items-center justify-between text-xs">
                <span className="font-medium text-slate-700">HTTP Status Distribution</span>
                <span className="font-mono text-slate-500 tabular-nums">
                  {totalHttpRequests} network calls
                </span>
              </div>
              <div className="flex h-2 w-full overflow-hidden rounded-xs bg-slate-100">
                {httpStatusBreakdown.map((item) => {
                  const pct = totalHttpRequests > 0 ? (item.count / totalHttpRequests) * 100 : 0;
                  return (
                    <div
                      key={item.status}
                      style={{ width: `${pct}%` }}
                      title={`HTTP ${item.status}: ${item.count} (${pct.toFixed(1)}%)`}
                      className={item.isError ? 'bg-red-500' : 'bg-emerald-500'}
                    />
                  );
                })}
              </div>
              <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs font-mono tabular-nums">
                {httpStatusBreakdown.map((item) => (
                  <span
                    key={item.status}
                    className={item.isError ? 'text-red-700 font-medium' : 'text-slate-600'}
                  >
                    HTTP {item.status}: {item.count}
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>

        <div className="rounded-lg border border-slate-200 bg-white p-5 lg:col-span-5 flex flex-col">
          <div className="mb-4 flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-900">
              Reconciliation Errors by Code
            </h3>
            <span className="text-xs font-mono text-slate-500 tabular-nums">
              {reconciliationByCode.length} code{reconciliationByCode.length === 1 ? '' : 's'}
            </span>
          </div>

          {reconciliationByCode.length === 0 ? (
            <div className="flex flex-1 flex-col items-center justify-center rounded-md border border-emerald-200 bg-emerald-50/50 p-6 text-center min-h-64">
              <CheckCircle2 className="h-8 w-8 text-emerald-600" aria-hidden="true" />
              <p className="mt-3 text-sm font-semibold text-emerald-900">
                Zero Reconciliation Discrepancies
              </p>
              <p className="mt-1 max-w-xs text-xs text-emerald-800">
                Every queried JMAP message ID, attachment blob, folder count, and exported archive total reconciled cleanly.
              </p>
            </div>
          ) : (
            <>
              <div className="h-52 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart
                    data={reconciliationByCode}
                    layout="vertical"
                    margin={{ top: 4, right: 16, left: 2, bottom: 4 }}
                  >
                    <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" horizontal={false} />
                    <XAxis
                      type="number"
                      allowDecimals={false}
                      tick={{ fontSize: 11, fill: '#64748B', fontFamily: 'var(--font-mono)' }}
                      axisLine={{ stroke: '#CBD5E1' }}
                      tickLine={false}
                    />
                    <YAxis
                      type="category"
                      dataKey="code"
                      width={154}
                      tick={{ fontSize: 9.5, fill: '#334155', fontFamily: 'var(--font-mono)' }}
                      axisLine={false}
                      tickLine={false}
                    />
                    <Tooltip content={<ReconciliationCodeTooltip />} />
                    <Bar dataKey="count" name="Occurrences" radius={[0, 3, 3, 0]} maxBarSize={22} isAnimationActive={false}>
                      {reconciliationByCode.map((entry, idx) => (
                        <Cell
                          key={entry.code}
                          fill={REC_BAR_COLORS[idx % REC_BAR_COLORS.length]}
                        />
                      ))}
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              </div>

              <div className="mt-3 border-t border-slate-100 pt-3 space-y-2">
                {reconciliationByCode.map((item) => (
                  <div
                    key={item.code}
                    className="flex items-center justify-between gap-3 text-xs"
                  >
                    <div className="min-w-0">
                      <span className="font-mono font-medium text-slate-800 block truncate">
                        {item.code}
                      </span>
                      {item.folders.length > 0 && (
                        <span className="text-slate-500">
                          {item.folders.join(' · ')}
                        </span>
                      )}
                    </div>
                    <span className="font-mono font-semibold text-red-600 tabular-nums shrink-0">
                      {item.count}
                    </span>
                  </div>
                ))}
              </div>
            </>
          )}
        </div>
      </div>
    </section>
  );
}
