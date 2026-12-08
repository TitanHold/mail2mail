import { useEffect, useRef } from 'react';
import { Search, X } from 'lucide-react';
import type { EventSearchScope } from '../utils/jmapLogParser';

interface EventLogSearchBarProps {
  query: string;
  scope: EventSearchScope;
  totalCount: number;
  matchedCount: number;
  hasAdditionalFilters?: boolean;
  onQueryChange: (value: string) => void;
  onScopeChange: (scope: EventSearchScope) => void;
  onClear: () => void;
}

const SCOPES: Array<{ id: EventSearchScope; label: string; placeholder: string }> = [
  {
    id: 'all',
    label: 'All Fields',
    placeholder:
      'Filter events by message content, method name (e.g. Email/get), or folder (e.g. Legal Hold)...',
  },
  {
    id: 'message',
    label: 'Message',
    placeholder:
      'Filter by log message, error text, status code, or filename (e.g. Gateway Timeout, 504)...',
  },
  {
    id: 'method',
    label: 'Method',
    placeholder:
      'Filter by JMAP or HTTP method name (e.g. Email/get, Email/query, blob_download)...',
  },
  {
    id: 'folder',
    label: 'Folder',
    placeholder: 'Filter by mailbox folder name or ID (e.g. Inbox, Legal Hold, Archive)...',
  },
];

export function EventLogSearchBar({
  query,
  scope,
  totalCount,
  matchedCount,
  hasAdditionalFilters = false,
  onQueryChange,
  onScopeChange,
  onClear,
}: EventLogSearchBarProps) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const hasQuery = query.trim().length > 0;
  const activeScopeMeta = SCOPES.find((s) => s.id === scope) ?? SCOPES[0];

  useEffect(() => {
    const handleGlobalKeyDown = (e: KeyboardEvent) => {
      if (e.key !== '/' || e.metaKey || e.ctrlKey || e.altKey) return;
      if (document.querySelector('[role="dialog"]')) return;
      const target = e.target as HTMLElement | null;
      const tag = target?.tagName?.toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select' || target?.isContentEditable) {
        return;
      }
      e.preventDefault();
      inputRef.current?.focus();
    };
    window.addEventListener('keydown', handleGlobalKeyDown);
    return () => window.removeEventListener('keydown', handleGlobalKeyDown);
  }, []);

  return (
    <div
      role="search"
      aria-label="Search telemetry events"
      className="rounded-lg border border-slate-200 bg-white px-4 py-3"
    >
      <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
        <div className="relative flex-1 min-w-0">
          <label htmlFor="event-log-search-input" className="sr-only">
            Search telemetry events by message content, JMAP method name, or folder
          </label>
          <Search
            className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400"
            aria-hidden="true"
          />
          <input
            ref={inputRef}
            id="event-log-search-input"
            type="search"
            value={query}
            onChange={(e) => onQueryChange(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Escape') {
                if (hasQuery) {
                  onClear();
                } else {
                  inputRef.current?.blur();
                }
              }
            }}
            placeholder={activeScopeMeta.placeholder}
            className="w-full rounded-md border border-slate-300 bg-slate-50/70 py-2 pl-9 pr-9 text-sm text-slate-900 placeholder:text-slate-400 focus:border-blue-600 focus:bg-white focus:outline-none focus:ring-2 focus:ring-blue-600/20 [&::-webkit-search-cancel-button]:hidden"
          />
          {hasQuery ? (
            <button
              type="button"
              onClick={() => {
                onClear();
                inputRef.current?.focus();
              }}
              aria-label="Clear event search"
              className="absolute right-2.5 top-1/2 -translate-y-1/2 rounded-xs p-1 text-slate-400 hover:bg-slate-200/70 hover:text-slate-700 cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
            >
              <X className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          ) : (
            <kbd
              aria-hidden="true"
              className="pointer-events-none absolute right-3 top-1/2 hidden -translate-y-1/2 rounded-xs border border-slate-200 bg-white px-1.5 py-0.5 font-mono text-[10px] text-slate-400 sm:inline-block"
            >
              /
            </kbd>
          )}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 lg:justify-end shrink-0">
          <div
            role="group"
            aria-label="Search target field"
            className="inline-flex items-center gap-0.5 rounded-lg bg-slate-100 p-1"
          >
            {SCOPES.map((item) => {
              const active = scope === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => onScopeChange(item.id)}
                  aria-pressed={active}
                  className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 ${
                    active
                      ? 'bg-white text-slate-900 shadow-xs'
                      : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  {item.label}
                </button>
              );
            })}
          </div>

          <span
            aria-live="polite"
            className="text-xs font-mono text-slate-500 tabular-nums whitespace-nowrap"
          >
            {hasQuery || hasAdditionalFilters ? (
              <>
                <strong className="text-slate-900">{matchedCount}</strong> / {totalCount} matches
              </>
            ) : (
              <>{totalCount} events</>
            )}
          </span>
        </div>
      </div>
    </div>
  );
}
