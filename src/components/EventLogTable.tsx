import { Fragment, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Copy,
} from 'lucide-react';
import { copyTextToClipboard } from '../utils/clipboard';
import {
  filterEvents,
  formatUtcTimeShort,
  splitHighlightSegments,
  type EventSearchScope,
  type JmapLogEvent,
  type LogLevel,
} from '../utils/jmapLogParser';
import {
  paginateItems,
  sortJmapEvents,
  toggleSortDirection,
  type EventPageSize,
  type EventSortColumn,
  type SortDirection,
} from '../utils/tableSorting';

interface EventLogTableProps {
  events: JmapLogEvent[];
  filteredEvents?: JmapLogEvent[];
  availableEventTypes: string[];
  availableFolders: string[];
  level?: 'ALL' | LogLevel;
  eventType?: string;
  folder?: string;
  searchQuery?: string;
  searchScope?: EventSearchScope;
  onLevelChange?: (level: 'ALL' | LogLevel) => void;
  onEventTypeChange?: (eventType: string) => void;
  onFolderChange?: (folder: string) => void;
  onResetAllFilters?: () => void;
  onClearSearch?: () => void;
}

const LEVELS: Array<'ALL' | LogLevel> = ['ALL', 'ERROR', 'WARN', 'INFO', 'DEBUG'];
const PAGE_SIZE_OPTIONS: EventPageSize[] = [25, 50, 100, 'all'];

function defaultEventSortDirection(col: EventSortColumn): SortDirection {
  return col === 'duration' || col === 'level' ? 'desc' : 'asc';
}

function levelTextClass(level: LogLevel): string {
  switch (level) {
    case 'ERROR':
      return 'text-red-700 font-semibold';
    case 'WARN':
      return 'text-amber-700 font-semibold';
    case 'DEBUG':
      return 'text-slate-500';
    default:
      return 'text-blue-700 font-medium';
  }
}

function summarizeEventContext(ev: JmapLogEvent): string {
  if (ev.event === 'reconciliation_error') {
    const code = typeof ev.code === 'string' ? ev.code : 'RECONCILIATION_ERROR';
    const msg = typeof ev.message === 'string' ? ev.message : '';
    return `${code}: ${msg}`;
  }
  if (ev.event === 'api_call') {
    const status = ev.http_status ?? (ev.ok === false ? 'ERR' : 'OK');
    const err = typeof ev.error === 'string' ? ` — ${ev.error}` : '';
    return `HTTP ${status} (${ev.http_method ?? 'POST'})${err}`;
  }
  if (ev.event === 'sync_progress') {
    const pct = typeof ev.progress_pct === 'number' ? ` (${ev.progress_pct.toFixed(0)}%)` : '';
    return `pos ${ev.page_position ?? 0} · +${ev.page_fetched ?? 0} fetched · +${ev.page_skipped_checkpoint ?? 0} skipped${pct}`;
  }
  if (ev.event === 'blob_download') {
    const fn = typeof ev.filename === 'string' ? ev.filename : String(ev.blob_id ?? '');
    const err = typeof ev.error === 'string' ? ` — ${ev.error}` : '';
    return `${fn} (HTTP ${ev.http_status ?? '?'})${err}`;
  }
  if (ev.event === 'folder_sync_complete') {
    return `Fetched ${ev.fetched_total ?? 0}, skipped ${ev.skipped_checkpoint_total ?? 0} of ${ev.server_total_emails ?? ev.queried_total ?? 0}`;
  }
  if (ev.event === 'folder_sync_start') {
    return `Server reports ${ev.server_total_emails ?? 0} emails`;
  }
  if (ev.event === 'session_discovery') {
    return `Account ${ev.account_id ?? 'unknown'} · HTTP ${ev.http_status ?? '?'}`;
  }
  if (ev.event === 'sync_complete') {
    return `Status: ${ev.status ?? 'completed'}`;
  }
  if (ev.event === 'sync_start') {
    return `Output: ${ev.output ?? 'N/A'} (${ev.target_format ?? 'unknown'})`;
  }
  return '';
}

function summarizeTarget(ev: JmapLogEvent): string {
  if (typeof ev.mailbox_name === 'string' && ev.mailbox_name) {
    return ev.mailbox_name;
  }
  if (Array.isArray(ev.jmap_methods) && ev.jmap_methods.length > 0) {
    return ev.jmap_methods.join(', ');
  }
  if (typeof ev.method === 'string' && ev.method) {
    return ev.method;
  }
  if (typeof ev.blob_id === 'string' && ev.blob_id) {
    return ev.blob_id;
  }
  return '—';
}

function HighlightedText({
  text,
  query,
  active,
}: {
  text: string;
  query: string;
  active: boolean;
}) {
  if (!active || !query.trim() || !text) {
    return <>{text}</>;
  }
  const segments = splitHighlightSegments(text, query);
  return (
    <>
      {segments.map((seg, idx) =>
        seg.matched ? (
          <mark
            key={idx}
            className="rounded-xs bg-amber-200/80 px-0.5 text-slate-950"
          >
            {seg.text}
          </mark>
        ) : (
          <Fragment key={idx}>{seg.text}</Fragment>
        )
      )}
    </>
  );
}

function SortableHeaderCell({
  label,
  column,
  activeColumn,
  direction,
  align = 'left',
  onSort,
  className = '',
}: {
  label: string;
  column: EventSortColumn;
  activeColumn: EventSortColumn;
  direction: SortDirection;
  align?: 'left' | 'right';
  onSort: (col: EventSortColumn) => void;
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

export function EventLogTable({
  events,
  filteredEvents,
  availableEventTypes,
  availableFolders,
  level: controlledLevel,
  eventType: controlledEventType,
  folder: controlledFolder,
  searchQuery = '',
  searchScope = 'all',
  onLevelChange,
  onEventTypeChange,
  onFolderChange,
  onResetAllFilters,
  onClearSearch,
}: EventLogTableProps) {
  const [internalLevel, setInternalLevel] = useState<'ALL' | LogLevel>('ALL');
  const [internalEventType, setInternalEventType] = useState<string>('ALL');
  const [internalFolder, setInternalFolder] = useState<string>('ALL');
  const [expandedLine, setExpandedLine] = useState<number | null>(null);
  const [sortColumn, setSortColumn] = useState<EventSortColumn>('line');
  const [sortDirection, setSortDirection] = useState<SortDirection>('asc');
  const [page, setPage] = useState<number>(1);
  const [pageSize, setPageSize] = useState<EventPageSize>(50);
  const [copiedLine, setCopiedLine] = useState<number | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const level = controlledLevel ?? internalLevel;
  const eventType = controlledEventType ?? internalEventType;
  const folder = controlledFolder ?? internalFolder;

  const setLevel = (next: 'ALL' | LogLevel) => {
    setPage(1);
    if (onLevelChange) onLevelChange(next);
    else setInternalLevel(next);
  };
  const setEventType = (next: string) => {
    setPage(1);
    if (onEventTypeChange) onEventTypeChange(next);
    else setInternalEventType(next);
  };
  const setFolder = (next: string) => {
    setPage(1);
    if (onFolderChange) onFolderChange(next);
    else setInternalFolder(next);
  };

  const computedFiltered = useMemo(
    () =>
      filteredEvents ??
      filterEvents(events, {
        level,
        eventType,
        folder,
        search: searchQuery,
        searchScope,
      }),
    [filteredEvents, events, level, eventType, folder, searchQuery, searchScope]
  );

  const sortedEvents = useMemo(
    () => sortJmapEvents(computedFiltered, sortColumn, sortDirection),
    [computedFiltered, sortColumn, sortDirection]
  );

  const paginated = useMemo(
    () => paginateItems(sortedEvents, page, pageSize),
    [sortedEvents, page, pageSize]
  );

  const handleSort = (col: EventSortColumn) => {
    const next = toggleSortDirection(sortColumn, sortDirection, col, defaultEventSortDirection);
    setSortColumn(next.column);
    setSortDirection(next.direction);
    setPage(1);
  };

  const handleCopyJson = async (ev: JmapLogEvent) => {
    const ok = await copyTextToClipboard(JSON.stringify(ev, null, 2));
    if (!ok) return;
    setCopiedLine(ev.lineNumber);
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
    }
    copyTimerRef.current = window.setTimeout(() => {
      setCopiedLine(null);
      copyTimerRef.current = null;
    }, 2000);
  };

  const hasSearch = searchQuery.trim().length > 0;
  const highlightMessage = hasSearch && (searchScope === 'all' || searchScope === 'message');
  const highlightTarget =
    hasSearch && (searchScope === 'all' || searchScope === 'method' || searchScope === 'folder');

  return (
    <div className="rounded-lg border border-slate-200 bg-white overflow-hidden">
      <div className="flex flex-col gap-3 border-b border-slate-200 p-4 lg:flex-row lg:items-center lg:justify-between">
        <div
          role="group"
          aria-label="Filter log level"
          className="inline-flex flex-wrap items-center gap-0.5 rounded-lg bg-slate-100 p-1 self-start"
        >
          {LEVELS.map((lvl) => {
            const active = level === lvl;
            return (
              <button
                key={lvl}
                type="button"
                onClick={() => setLevel(lvl)}
                aria-pressed={active}
                className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 ${
                  active
                    ? 'bg-white text-slate-900 shadow-xs'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                {lvl === 'ALL' ? 'All Levels' : lvl}
              </button>
            );
          })}
        </div>

        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          <select
            aria-label="Filter by event type"
            value={eventType}
            onChange={(e) => setEventType(e.target.value)}
            className="rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-mono text-slate-800 focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-600/20"
          >
            <option value="ALL">All Events</option>
            {availableEventTypes.map((et) => (
              <option key={et} value={et}>
                {et}
              </option>
            ))}
          </select>

          <select
            aria-label="Filter by mailbox folder"
            value={folder}
            onChange={(e) => setFolder(e.target.value)}
            className="rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-600/20"
          >
            <option value="ALL">All Folders</option>
            {availableFolders.map((f) => (
              <option key={f} value={f}>
                {f}
              </option>
            ))}
          </select>

          <span className="text-xs font-mono text-slate-500 tabular-nums whitespace-nowrap sm:pl-1">
            {computedFiltered.length} / {events.length} matched
          </span>
        </div>
      </div>

      {computedFiltered.length === 0 ? (
        <div className="px-6 py-12 text-center">
          <p className="text-sm font-medium text-slate-800">No matching events</p>
          <p className="mt-1 text-xs text-slate-500">
            Try clearing your level, folder, or search query to view all structured log entries.
          </p>
          <button
            type="button"
            onClick={() => {
              setPage(1);
              if (onResetAllFilters) {
                onResetAllFilters();
              } else {
                setLevel('ALL');
                setEventType('ALL');
                setFolder('ALL');
                onClearSearch?.();
              }
            }}
            className="mt-3 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 cursor-pointer"
          >
            Reset Filters
          </button>
        </div>
      ) : (
        <>
          <div className="overflow-x-auto max-h-[28rem] overflow-y-auto">
            <table className="w-full text-left text-xs border-collapse">
              <thead className="sticky top-0 z-10 bg-slate-50 border-b border-slate-200 text-slate-600">
                <tr>
                  <SortableHeaderCell
                    label="#"
                    column="line"
                    activeColumn={sortColumn}
                    direction={sortDirection}
                    onSort={handleSort}
                    className="w-12"
                  />
                  <SortableHeaderCell
                    label="Time UTC"
                    column="time"
                    activeColumn={sortColumn}
                    direction={sortDirection}
                    onSort={handleSort}
                  />
                  <SortableHeaderCell
                    label="Level"
                    column="level"
                    activeColumn={sortColumn}
                    direction={sortDirection}
                    onSort={handleSort}
                  />
                  <SortableHeaderCell
                    label="Event"
                    column="event"
                    activeColumn={sortColumn}
                    direction={sortDirection}
                    onSort={handleSort}
                  />
                  <th className="px-3 py-2.5 font-medium whitespace-nowrap">Mailbox / Method</th>
                  <SortableHeaderCell
                    label="Duration"
                    column="duration"
                    activeColumn={sortColumn}
                    direction={sortDirection}
                    align="right"
                    onSort={handleSort}
                  />
                  <th className="px-3 py-2.5 font-medium">Summary</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {paginated.items.map((ev) => {
                  const isExpanded = expandedLine === ev.lineNumber;
                  const isCopied = copiedLine === ev.lineNumber;
                  const dur =
                    typeof ev.duration_ms === 'number' ? `${ev.duration_ms.toFixed(1)} ms` : '—';
                  const rowBg =
                    ev.level === 'ERROR'
                      ? 'bg-red-50/40 hover:bg-red-50/80'
                      : ev.level === 'WARN'
                        ? 'bg-amber-50/40 hover:bg-amber-50/80'
                        : 'hover:bg-slate-50';
                  const targetText = summarizeTarget(ev);
                  const contextText = summarizeEventContext(ev);

                  return (
                    <Fragment key={ev.lineNumber}>
                      <tr
                        onClick={() => setExpandedLine(isExpanded ? null : ev.lineNumber)}
                        className={`cursor-pointer transition-colors ${rowBg}`}
                      >
                        <td className="px-3 py-2.5 font-mono text-slate-400 tabular-nums whitespace-nowrap">
                          <span className="inline-flex items-center gap-1">
                            {isExpanded ? (
                              <ChevronDown className="h-3.5 w-3.5 text-slate-500" aria-hidden="true" />
                            ) : (
                              <ChevronRight className="h-3.5 w-3.5 text-slate-400" aria-hidden="true" />
                            )}
                            {ev.lineNumber}
                          </span>
                        </td>
                        <td className="px-3 py-2.5 font-mono text-slate-600 tabular-nums whitespace-nowrap">
                          {formatUtcTimeShort(ev.timestamp_utc)}
                        </td>
                        <td className={`px-3 py-2.5 font-mono whitespace-nowrap ${levelTextClass(ev.level)}`}>
                          {ev.level}
                        </td>
                        <td className="px-3 py-2.5 font-mono text-slate-800 whitespace-nowrap">
                          <HighlightedText
                            text={ev.event}
                            query={searchQuery}
                            active={highlightMessage || (hasSearch && searchScope === 'method')}
                          />
                        </td>
                        <td className="px-3 py-2.5 font-mono text-slate-700 whitespace-nowrap">
                          <HighlightedText
                            text={targetText}
                            query={searchQuery}
                            active={highlightTarget}
                          />
                        </td>
                        <td className="px-3 py-2.5 text-right font-mono text-slate-700 tabular-nums whitespace-nowrap">
                          {dur}
                        </td>
                        <td className="px-3 py-2.5 text-slate-700 max-w-md truncate">
                          <HighlightedText
                            text={contextText}
                            query={searchQuery}
                            active={highlightMessage}
                          />
                        </td>
                      </tr>
                      {isExpanded && (
                        <tr className="bg-slate-900">
                          <td colSpan={7} className="px-4 py-3">
                            <div className="mb-2 flex items-center justify-between gap-2 border-b border-slate-800 pb-2">
                              <span className="font-mono text-[11px] text-slate-400">
                                Line #{ev.lineNumber} · {ev.event} JSON payload
                              </span>
                              <button
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  void handleCopyJson(ev);
                                }}
                                aria-label={`Copy JSON for event line ${ev.lineNumber}`}
                                className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1 text-[11px] font-medium text-slate-100 hover:bg-slate-700 transition-colors cursor-pointer whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
                              >
                                {isCopied ? (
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
                            <pre className="overflow-x-auto font-mono text-[11px] leading-relaxed text-slate-100">
                              {JSON.stringify(ev, null, 2)}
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

          <div
            aria-label="Event log pagination"
            className="flex flex-col gap-2 border-t border-slate-200 bg-slate-50/70 px-4 py-2.5 text-xs text-slate-600 sm:flex-row sm:items-center sm:justify-between"
          >
            <span className="font-mono tabular-nums">
              Showing <strong className="text-slate-900">{paginated.startIndex}</strong>–
              <strong className="text-slate-900">{paginated.endIndex}</strong> of{' '}
              <strong className="text-slate-900">{paginated.totalItems}</strong> events
            </span>

            <div className="flex flex-wrap items-center gap-3">
              <div className="inline-flex items-center gap-1.5">
                <label htmlFor="event-log-page-size" className="text-slate-500 whitespace-nowrap">
                  Rows per page
                </label>
                <select
                  id="event-log-page-size"
                  value={String(pageSize)}
                  onChange={(e) => {
                    const val = e.target.value;
                    setPageSize(val === 'all' ? 'all' : (Number(val) as 25 | 50 | 100));
                    setPage(1);
                  }}
                  className="rounded-md border border-slate-300 bg-white px-2 py-1 font-mono text-xs text-slate-800 focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-600/20"
                >
                  {PAGE_SIZE_OPTIONS.map((opt) => (
                    <option key={String(opt)} value={String(opt)}>
                      {opt === 'all' ? 'All' : opt}
                    </option>
                  ))}
                </select>
              </div>

              {pageSize !== 'all' && (
                <div className="inline-flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => setPage(Math.max(1, paginated.page - 1))}
                    disabled={paginated.page <= 1}
                    aria-label="Previous event log page"
                    className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-45 disabled:cursor-not-allowed cursor-pointer whitespace-nowrap"
                  >
                    <ChevronLeft className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>Prev</span>
                  </button>
                  <span className="px-1 font-mono tabular-nums whitespace-nowrap text-slate-700">
                    Page {paginated.page} / {paginated.totalPages}
                  </span>
                  <button
                    type="button"
                    onClick={() => setPage(Math.min(paginated.totalPages, paginated.page + 1))}
                    disabled={paginated.page >= paginated.totalPages}
                    aria-label="Next event log page"
                    className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-45 disabled:cursor-not-allowed cursor-pointer whitespace-nowrap"
                  >
                    <span>Next</span>
                    <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
                  </button>
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
