import { Filter, RotateCcw } from 'lucide-react';
import type { FolderStatusFilter } from '../utils/jmapLogParser';

interface FolderStatusFilterBarProps {
  activeStatus: FolderStatusFilter;
  counts: Record<FolderStatusFilter, number>;
  onSelectStatus: (status: FolderStatusFilter) => void;
}

const STATUS_OPTIONS: Array<{
  id: FolderStatusFilter;
  label: string;
  activeClass: string;
}> = [
  {
    id: 'all',
    label: 'All',
    activeClass: 'bg-slate-900 text-white border-slate-900',
  },
  {
    id: 'syncing',
    label: 'Syncing',
    activeClass: 'bg-blue-700 text-white border-blue-700',
  },
  {
    id: 'completed',
    label: 'Completed',
    activeClass: 'bg-emerald-700 text-white border-emerald-700',
  },
  {
    id: 'failed',
    label: 'Failed',
    activeClass: 'bg-red-700 text-white border-red-700',
  },
];

export function FolderStatusFilterBar({
  activeStatus,
  counts,
  onSelectStatus,
}: FolderStatusFilterBarProps) {
  const isFiltered = activeStatus !== 'all';
  const visibleCount = counts[activeStatus];

  return (
    <div
      aria-label="Mailbox folder status filter"
      className="rounded-lg border border-slate-200 bg-white px-4 py-3"
    >
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:gap-3 min-w-0">
          <div className="inline-flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-500 whitespace-nowrap shrink-0">
            <Filter className="h-3.5 w-3.5 text-slate-400" aria-hidden="true" />
            <span>Folder Status</span>
          </div>

          <div
            role="group"
            aria-label="Filter mailbox folders by sync status"
            className="flex flex-wrap items-center gap-1.5"
          >
            {STATUS_OPTIONS.map((option) => {
              const active = activeStatus === option.id;
              const count = counts[option.id];
              return (
                <button
                  key={option.id}
                  type="button"
                  onClick={() => onSelectStatus(option.id)}
                  aria-pressed={active}
                  className={`inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs font-medium transition-colors cursor-pointer whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 ${
                    active
                      ? option.activeClass
                      : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-100 hover:text-slate-900'
                  }`}
                >
                  <span>{option.label}</span>
                  <span
                    className={`font-mono tabular-nums ${
                      active ? 'text-white/85' : 'text-slate-500'
                    }`}
                  >
                    ({count})
                  </span>
                </button>
              );
            })}
          </div>
        </div>

        <div className="flex items-center justify-between gap-3 sm:justify-end shrink-0">
          <span className="text-xs text-slate-600 tabular-nums whitespace-nowrap">
            {isFiltered ? (
              <>
                Showing <strong className="font-mono text-slate-900">{visibleCount}</strong> of{' '}
                <span className="font-mono text-slate-700">{counts.all}</span> mailboxes
              </>
            ) : (
              <>
                All <span className="font-mono text-slate-800">{counts.all}</span> mailboxes included
              </>
            )}
          </span>

          {isFiltered && (
            <button
              type="button"
              onClick={() => onSelectStatus('all')}
              className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 hover:text-slate-900 transition-colors cursor-pointer whitespace-nowrap focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
            >
              <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Reset</span>
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
