import { Fragment, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Copy,
  Loader2,
  Terminal,
  XCircle,
} from 'lucide-react';
import {
  formatBatchDuration,
  type BatchMigrationTask,
  type BatchStatusFilter,
  type BatchTaskStatus,
} from '../utils/batchQueueParser';
import { buildBatchTaskCliCommands } from '../utils/cliCommandBuilder';
import { copyTextToClipboard } from '../utils/clipboard';
import {
  sortBatchTasks,
  toggleSortDirection,
  type BatchSortColumn,
  type SortDirection,
} from '../utils/tableSorting';

interface BatchConversionQueueTableProps {
  tasks: BatchMigrationTask[];
  totalCount: number;
  activeStatus: BatchStatusFilter;
  manifestFile?: string | null;
  onResetStatusFilter: () => void;
}

function defaultBatchSortDirection(col: BatchSortColumn): SortDirection {
  return col === 'duration' || col === 'progress' ? 'desc' : 'asc';
}

function StatusCell({ status }: { status: BatchTaskStatus }) {
  if (status === 'running') {
    return (
      <span className="inline-flex items-center gap-1.5 font-medium text-blue-700 whitespace-nowrap">
        <Loader2 className="h-3.5 w-3.5 animate-spin shrink-0" aria-hidden="true" />
        <span>Running</span>
      </span>
    );
  }
  if (status === 'completed') {
    return (
      <span className="inline-flex items-center gap-1.5 font-medium text-emerald-700 whitespace-nowrap">
        <CheckCircle2 className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        <span>Completed</span>
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1.5 font-semibold text-red-700 whitespace-nowrap">
      <XCircle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
      <span>Failed</span>
    </span>
  );
}

function summarizeDetails(task: BatchMigrationTask): string {
  if (task.error) return task.error;
  if (task.validation) {
    const warnSuffix =
      task.validation.warningCount > 0
        ? ` · ${task.validation.warningCount} warning${task.validation.warningCount === 1 ? '' : 's'}`
        : '';
    return `Validation ${task.validation.status}${warnSuffix}`;
  }
  if (task.status === 'running' && task.etaSec !== null && task.etaSec > 0) {
    return `ETA ~${formatBatchDuration(task.etaSec)}`;
  }
  if (task.dependsOn.length > 0) {
    return `After ${task.dependsOn.join(', ')}`;
  }
  if (task.reason) return task.reason;
  return '—';
}

function SortableBatchHeader({
  label,
  column,
  activeColumn,
  direction,
  align = 'left',
  onSort,
  className = '',
}: {
  label: string;
  column: BatchSortColumn;
  activeColumn: BatchSortColumn;
  direction: SortDirection;
  align?: 'left' | 'right';
  onSort: (col: BatchSortColumn) => void;
  className?: string;
}) {
  const isActive = activeColumn === column;
  const ariaSort = isActive ? (direction === 'asc' ? 'ascending' : 'descending') : 'none';
  return (
    <th
      aria-sort={ariaSort}
      className={`px-3 py-2.5 font-medium whitespace-nowrap ${align === 'right' ? 'text-right' : 'text-left'} ${className}`}
    >
      <button
        type="button"
        onClick={() => onSort(column)}
        className={`inline-flex items-center gap-1 font-medium transition-colors cursor-pointer focus:outline-none focus-visible:underline ${
          isActive ? 'text-slate-900' : 'text-slate-600 hover:text-slate-900'
        } ${align === 'right' ? 'flex-row-reverse' : ''}`}
      >
        <span>{label}</span>
        {isActive ? (
          direction === 'asc' ? (
            <ArrowUp className="h-3 w-3 text-blue-700 shrink-0" aria-hidden="true" />
          ) : (
            <ArrowDown className="h-3 w-3 text-blue-700 shrink-0" aria-hidden="true" />
          )
        ) : (
          <ArrowUpDown className="h-3 w-3 text-slate-400 shrink-0" aria-hidden="true" />
        )}
      </button>
    </th>
  );
}

export function BatchConversionQueueTable({
  tasks,
  totalCount,
  activeStatus,
  manifestFile,
  onResetStatusFilter,
}: BatchConversionQueueTableProps) {
  const [expandedTaskId, setExpandedTaskId] = useState<string | null>(null);
  const [sortColumn, setSortColumn] = useState<BatchSortColumn>('order');
  const [sortDirection, setSortDirection] = useState<SortDirection>('asc');
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const sortedTasks = useMemo(
    () => sortBatchTasks(tasks, sortColumn, sortDirection),
    [tasks, sortColumn, sortDirection]
  );

  const handleSort = (col: BatchSortColumn) => {
    const next = toggleSortDirection(sortColumn, sortDirection, col, defaultBatchSortDirection);
    setSortColumn(next.column);
    setSortDirection(next.direction);
  };

  const handleCopyValue = async (key: string, value: string) => {
    const ok = await copyTextToClipboard(value);
    if (!ok) return;
    setCopiedKey(key);
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
    }
    copyTimerRef.current = window.setTimeout(() => {
      setCopiedKey(null);
      copyTimerRef.current = null;
    }, 2000);
  };

  if (tasks.length === 0) {
    const label =
      activeStatus === 'all' ? 'migration' : `${activeStatus} migration`;
    return (
      <div className="rounded-lg border border-slate-200 bg-white px-6 py-12 text-center">
        <p className="text-sm font-medium text-slate-800">
          No {label} tasks found
        </p>
        <p className="mt-1 text-xs text-slate-500">
          {activeStatus !== 'all'
            ? `None of the ${totalCount} queued jobs are currently in the "${activeStatus}" state.`
            : 'Load a batch manifest or execution report JSON generated by mail_batch.py to inspect queued conversions.'}
        </p>
        {activeStatus !== 'all' && (
          <button
            type="button"
            onClick={onResetStatusFilter}
            className="mt-3 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 cursor-pointer"
          >
            Show All Tasks
          </button>
        )}
      </div>
    );
  }

  return (
    <div className="rounded-lg border border-slate-200 bg-white overflow-hidden">
      <div className="overflow-x-auto max-h-[26rem] overflow-y-auto">
        <table className="w-full text-left text-xs border-collapse">
          <thead className="sticky top-0 z-10 bg-slate-50 border-b border-slate-200 text-slate-600">
            <tr>
              <SortableBatchHeader
                label="#"
                column="order"
                activeColumn={sortColumn}
                direction={sortDirection}
                onSort={handleSort}
                className="w-12"
              />
              <SortableBatchHeader
                label="Migration Task"
                column="name"
                activeColumn={sortColumn}
                direction={sortDirection}
                onSort={handleSort}
              />
              <SortableBatchHeader
                label="Format"
                column="format"
                activeColumn={sortColumn}
                direction={sortDirection}
                onSort={handleSort}
              />
              <th className="px-3 py-2.5 font-medium whitespace-nowrap">Source → Target</th>
              <SortableBatchHeader
                label="Status"
                column="status"
                activeColumn={sortColumn}
                direction={sortDirection}
                onSort={handleSort}
              />
              <SortableBatchHeader
                label="Progress"
                column="progress"
                activeColumn={sortColumn}
                direction={sortDirection}
                onSort={handleSort}
              />
              <SortableBatchHeader
                label="Duration"
                column="duration"
                activeColumn={sortColumn}
                direction={sortDirection}
                align="right"
                onSort={handleSort}
              />
              <th className="px-3 py-2.5 font-medium">Details</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {sortedTasks.map((task, idx) => {
              const isExpanded = expandedTaskId === task.id;
              const rowBg =
                task.status === 'failed'
                  ? 'bg-red-50/40 hover:bg-red-50/80'
                  : task.status === 'running'
                    ? 'bg-blue-50/30 hover:bg-blue-50/70'
                    : 'hover:bg-slate-50';

              const barColor =
                task.status === 'failed'
                  ? 'bg-red-500'
                  : task.status === 'running'
                    ? 'bg-blue-600'
                    : 'bg-emerald-600';

              const cliSuggestions = isExpanded
                ? buildBatchTaskCliCommands(task, manifestFile)
                : [];
              const jsonCopyKey = `json:${task.id}`;

              return (
                <Fragment key={task.id}>
                  <tr
                    onClick={() => setExpandedTaskId(isExpanded ? null : task.id)}
                    className={`cursor-pointer transition-colors ${rowBg}`}
                  >
                    <td className="px-3 py-2.5 font-mono text-slate-400 tabular-nums whitespace-nowrap">
                      <span className="inline-flex items-center gap-1">
                        {isExpanded ? (
                          <ChevronDown className="h-3.5 w-3.5 text-slate-500" aria-hidden="true" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5 text-slate-400" aria-hidden="true" />
                        )}
                        {idx + 1}
                      </span>
                    </td>
                    <td className="px-3 py-2.5 whitespace-nowrap">
                      <div className="font-medium text-slate-900">{task.name}</div>
                      <div className="font-mono text-[11px] text-slate-500">{task.id}</div>
                    </td>
                    <td className="px-3 py-2.5 font-mono font-medium uppercase text-slate-700 whitespace-nowrap">
                      {task.targetFormat}
                    </td>
                    <td className="px-3 py-2.5 font-mono text-[11px] text-slate-600">
                      <span
                        className="block max-w-[12rem] truncate"
                        title={`${task.source} → ${task.target}`}
                      >
                        {task.source} → {task.target}
                      </span>
                    </td>
                    <td className="px-3 py-2.5 whitespace-nowrap">
                      <StatusCell status={task.status} />
                    </td>
                    <td className="px-3 py-2.5 whitespace-nowrap">
                      {task.progressPct !== null ? (
                        <div className="w-28 space-y-1">
                          <div className="flex items-center justify-between gap-2 font-mono text-[11px] tabular-nums text-slate-600">
                            <span>
                              {task.messagesProcessed !== null && task.messagesTotal !== null
                                ? `${task.messagesProcessed.toLocaleString()}/${task.messagesTotal.toLocaleString()}`
                                : `${task.progressPct.toFixed(0)}%`}
                            </span>
                            <span>{task.progressPct.toFixed(0)}%</span>
                          </div>
                          <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-200">
                            <div
                              className={`h-full rounded-full ${barColor}`}
                              style={{ width: `${Math.min(100, Math.max(0, task.progressPct))}%` }}
                            />
                          </div>
                        </div>
                      ) : (
                        <span className="font-mono text-[11px] text-slate-400">Queued</span>
                      )}
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono text-slate-700 tabular-nums whitespace-nowrap">
                      {formatBatchDuration(task.durationSec)}
                    </td>
                    <td className="px-3 py-2.5 text-slate-700">
                      <span
                        className="block max-w-[11.5rem] truncate"
                        title={summarizeDetails(task)}
                      >
                        {summarizeDetails(task)}
                      </span>
                    </td>
                  </tr>
                  {isExpanded && (
                    <tr className="bg-slate-900">
                      <td colSpan={8} className="max-w-0 px-4 py-3.5 space-y-3">
                        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-2">
                          <span className="inline-flex items-center gap-1.5 font-mono text-[11px] text-slate-300">
                            <Terminal className="h-3.5 w-3.5 text-slate-400" aria-hidden="true" />
                            <span>Local CLI Actions &amp; Task Payload ({task.id})</span>
                          </span>
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              void handleCopyValue(jsonCopyKey, JSON.stringify(task, null, 2));
                            }}
                            aria-label={`Copy JSON for batch task ${task.id}`}
                            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1 text-[11px] font-medium text-slate-100 hover:bg-slate-700 transition-colors cursor-pointer whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
                          >
                            {copiedKey === jsonCopyKey ? (
                              <>
                                <Check className="h-3 w-3 text-emerald-400" aria-hidden="true" />
                                <span className="text-emerald-300">Copied JSON</span>
                              </>
                            ) : (
                              <>
                                <Copy className="h-3 w-3 text-slate-300" aria-hidden="true" />
                                <span>Copy JSON</span>
                              </>
                            )}
                          </button>
                        </div>

                        <div className="grid grid-cols-1 gap-2 lg:grid-cols-3">
                          {cliSuggestions.map((item) => {
                            const cmdKey = `cmd:${task.id}:${item.id}`;
                            const isCmdCopied = copiedKey === cmdKey;
                            return (
                              <div
                                key={item.id}
                                className="min-w-0 rounded-md border border-slate-800 bg-slate-950/70 p-2.5 space-y-1.5"
                              >
                                <div className="flex items-center justify-between gap-2">
                                  <span className="text-[11px] font-medium text-slate-200 truncate">
                                    {item.label}
                                  </span>
                                  <button
                                    type="button"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      void handleCopyValue(cmdKey, item.command);
                                    }}
                                    aria-label={`Copy CLI command: ${item.label}`}
                                    className="inline-flex items-center gap-1 rounded-xs border border-slate-700 bg-slate-800 px-2 py-0.5 text-[10px] font-medium text-slate-200 hover:bg-slate-700 transition-colors cursor-pointer whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
                                  >
                                    {isCmdCopied ? (
                                      <>
                                        <Check className="h-3 w-3 text-emerald-400" aria-hidden="true" />
                                        <span className="text-emerald-300">Copied</span>
                                      </>
                                    ) : (
                                      <>
                                        <Copy className="h-3 w-3 text-slate-400" aria-hidden="true" />
                                        <span>Copy CLI</span>
                                      </>
                                    )}
                                  </button>
                                </div>
                                <code className="block overflow-x-auto whitespace-nowrap font-mono text-[11px] text-sky-300">
                                  {item.command}
                                </code>
                              </div>
                            );
                          })}
                        </div>

                        <pre className="overflow-x-auto font-mono text-[11px] leading-relaxed text-slate-100">
                          {JSON.stringify(task, null, 2)}
                        </pre>
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
