import { CalendarRange, RotateCcw } from 'lucide-react';
import {
  formatUtcTimestampCompact,
  type TimeWindowPreset,
} from '../utils/jmapLogParser';

interface DateRangeToolbarProps {
  startInput: string;
  endInput: string;
  minInput: string;
  maxInput: string;
  activePreset: TimeWindowPreset | null;
  isFiltered: boolean;
  isInvalidRange: boolean;
  totalEvents: number;
  filteredEvents: number;
  logStartedAtUtc: string | null;
  logFinishedAtUtc: string | null;
  onStartChange: (value: string) => void;
  onEndChange: (value: string) => void;
  onSelectPreset: (preset: TimeWindowPreset) => void;
  onReset: () => void;
}

const PRESETS: Array<{ id: TimeWindowPreset; label: string }> = [
  { id: 'all', label: 'Full Range' },
  { id: 'first_half', label: 'First Half' },
  { id: 'second_half', label: 'Second Half' },
  { id: 'last_quarter', label: 'Last 25%' },
];

export function DateRangeToolbar({
  startInput,
  endInput,
  minInput,
  maxInput,
  activePreset,
  isFiltered,
  isInvalidRange,
  totalEvents,
  filteredEvents,
  logStartedAtUtc,
  logFinishedAtUtc,
  onStartChange,
  onEndChange,
  onSelectPreset,
  onReset,
}: DateRangeToolbarProps) {
  return (
    <section
      aria-label="Date and time range filter"
      className="rounded-lg border border-slate-200 bg-white px-4 py-3.5"
    >
      <div className="flex flex-col gap-3 xl:flex-row xl:items-center xl:justify-between">
        <div className="flex flex-col gap-2.5 lg:flex-row lg:items-center lg:gap-4 min-w-0">
          <div className="inline-flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-500 whitespace-nowrap shrink-0">
            <CalendarRange className="h-3.5 w-3.5 text-slate-400" aria-hidden="true" />
            <span>Time Range (UTC)</span>
          </div>

          <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:gap-3">
            <div className="flex items-center gap-2">
              <label
                htmlFor="time-range-start"
                className="text-xs font-medium text-slate-600 whitespace-nowrap"
              >
                From
              </label>
              <input
                id="time-range-start"
                type="datetime-local"
                step={1}
                value={startInput}
                min={minInput || undefined}
                max={maxInput || undefined}
                onChange={(e) => onStartChange(e.target.value)}
                aria-invalid={isInvalidRange}
                className={`w-full sm:w-auto rounded-md border bg-white px-2.5 py-1.5 text-xs font-mono tabular-nums text-slate-900 focus:outline-none focus:ring-2 ${
                  isInvalidRange
                    ? 'border-red-400 focus:border-red-600 focus:ring-red-600/20'
                    : 'border-slate-300 focus:border-blue-600 focus:ring-blue-600/20'
                }`}
              />
            </div>

            <span className="hidden sm:inline text-slate-300 select-none" aria-hidden="true">
              —
            </span>

            <div className="flex items-center gap-2">
              <label
                htmlFor="time-range-end"
                className="text-xs font-medium text-slate-600 whitespace-nowrap"
              >
                To
              </label>
              <input
                id="time-range-end"
                type="datetime-local"
                step={1}
                value={endInput}
                min={minInput || undefined}
                max={maxInput || undefined}
                onChange={(e) => onEndChange(e.target.value)}
                aria-invalid={isInvalidRange}
                className={`w-full sm:w-auto rounded-md border bg-white px-2.5 py-1.5 text-xs font-mono tabular-nums text-slate-900 focus:outline-none focus:ring-2 ${
                  isInvalidRange
                    ? 'border-red-400 focus:border-red-600 focus:ring-red-600/20'
                    : 'border-slate-300 focus:border-blue-600 focus:ring-blue-600/20'
                }`}
              />
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5 shrink-0">
          <div role="group" aria-label="Quick time range presets" className="flex flex-wrap items-center gap-1">
            {PRESETS.map((preset) => {
              const active = activePreset === preset.id;
              return (
                <button
                  key={preset.id}
                  type="button"
                  onClick={() => onSelectPreset(preset.id)}
                  aria-pressed={active}
                  className={`rounded-md px-2.5 py-1.5 text-xs font-medium transition-colors cursor-pointer whitespace-nowrap focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 ${
                    active
                      ? 'bg-slate-900 text-white'
                      : 'border border-slate-200 bg-white text-slate-700 hover:bg-slate-100'
                  }`}
                >
                  {preset.label}
                </button>
              );
            })}
          </div>

          <button
            type="button"
            onClick={onReset}
            disabled={!isFiltered}
            className="inline-flex items-center gap-1 rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 hover:text-slate-900 transition-colors cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
          >
            <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Reset</span>
          </button>
        </div>
      </div>

      <div className="mt-2.5 flex flex-col gap-1 border-t border-slate-100 pt-2.5 text-xs sm:flex-row sm:items-center sm:justify-between">
        {isInvalidRange ? (
          <p role="alert" className="font-medium text-red-600">
            Start timestamp must be earlier than or equal to end timestamp.
          </p>
        ) : (
          <p className="text-slate-600 tabular-nums">
            <span className={isFiltered ? 'font-semibold text-blue-700' : 'font-medium text-slate-700'}>
              {isFiltered ? 'Filtered window' : 'Full log span'}
            </span>
            <span className="mx-1.5 text-slate-300" aria-hidden="true">·</span>
            <span>
              Showing <strong className="font-mono text-slate-900">{filteredEvents}</strong> of{' '}
              <span className="font-mono text-slate-700">{totalEvents}</span> telemetry events
            </span>
          </p>
        )}

        <p className="font-mono text-[11px] text-slate-500 tabular-nums">
          Log span: {formatUtcTimestampCompact(logStartedAtUtc)} — {formatUtcTimestampCompact(logFinishedAtUtc)} UTC
        </p>
      </div>
    </section>
  );
}
