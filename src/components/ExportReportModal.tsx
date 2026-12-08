import { useEffect, useState } from 'react';
import { Download, FileSpreadsheet, FileText, X } from 'lucide-react';
import {
  formatUtcTimestampCompact,
  type ParsedJmapLog,
} from '../utils/jmapLogParser';
import {
  buildExportFilename,
  getReportPresetById,
  matchPresetForSections,
  REPORT_PRESETS,
  type ReportFormat,
  type ReportPresetId,
  type ReportSectionsConfig,
} from '../utils/jmapReportExport';

interface ExportReportModalProps {
  open: boolean;
  log: ParsedJmapLog;
  totalEventsInLog: number;
  isTimeFiltered: boolean;
  windowStartUtc: string | null;
  windowEndUtc: string | null;
  onClose: () => void;
  onConfirmExport: (options: {
    format: ReportFormat;
    presetId: ReportPresetId | 'custom';
    sections: ReportSectionsConfig;
  }) => Promise<void> | void;
}

const SECTION_ITEMS: Array<{
  key: keyof ReportSectionsConfig;
  label: string;
  hint: string;
}> = [
  {
    key: 'includeKpis',
    label: 'Executive KPI Summary',
    hint: 'Synced counts, checkpoint skip rate, latency percentiles, and error totals',
  },
  {
    key: 'includeFolders',
    label: 'Mailbox Sync Progress',
    hint: 'Per-folder fetched, skipped, completion %, and duration breakdown',
  },
  {
    key: 'includeMethodLatency',
    label: 'API Method Latency Table',
    hint: 'P50, average, P95, max latency, and error rate per JMAP method',
  },
  {
    key: 'includeHttpStatus',
    label: 'HTTP Status Distribution',
    hint: 'Counts of HTTP 2xx, 4xx, and 5xx responses across network operations',
  },
  {
    key: 'includeReconciliationErrors',
    label: 'Reconciliation Error Audit',
    hint: 'Detailed mismatch codes, affected mailboxes, expected vs. actual values',
  },
];

export function ExportReportModal({
  open,
  log,
  totalEventsInLog,
  isTimeFiltered,
  windowStartUtc,
  windowEndUtc,
  onClose,
  onConfirmExport,
}: ExportReportModalProps) {
  const defaultPreset = getReportPresetById('executive_summary');
  const [selectedPresetId, setSelectedPresetId] = useState<ReportPresetId | 'custom'>(
    defaultPreset.id
  );
  const [format, setFormat] = useState<ReportFormat>(defaultPreset.defaultFormat);
  const [sections, setSections] = useState<ReportSectionsConfig>({
    ...defaultPreset.sections,
  });
  const [exporting, setExporting] = useState<boolean>(false);
  const [exportError, setExportError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        onClose();
      }
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const selectedCount = Object.values(sections).filter(Boolean).length;
  const previewFilename = buildExportFilename(log, format, isTimeFiltered, selectedPresetId);

  const handleSelectPreset = (presetId: ReportPresetId) => {
    const preset = getReportPresetById(presetId);
    setSelectedPresetId(preset.id);
    setFormat(preset.defaultFormat);
    setSections({ ...preset.sections });
  };

  const handleToggleSection = (key: keyof ReportSectionsConfig) => {
    const nextSections: ReportSectionsConfig = {
      ...sections,
      [key]: !sections[key],
    };
    setSections(nextSections);
    setSelectedPresetId(matchPresetForSections(nextSections, format));
  };

  const handleFormatChange = (nextFormat: ReportFormat) => {
    setFormat(nextFormat);
    setSelectedPresetId(matchPresetForSections(sections, nextFormat));
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (selectedCount === 0 || exporting) return;
    setExporting(true);
    setExportError(null);
    try {
      await onConfirmExport({
        format,
        presetId: selectedPresetId,
        sections,
      });
      onClose();
    } catch (err) {
      setExportError(
        err instanceof Error ? err.message : 'Unable to generate telemetry report.'
      );
    } finally {
      setExporting(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="export-modal-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4 overflow-y-auto"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) {
          onClose();
        }
      }}
    >
      <div className="my-auto w-full max-w-2xl rounded-lg border border-slate-200 bg-white shadow-xl">
        <div className="flex items-start justify-between gap-4 border-b border-slate-200 px-5 py-4">
          <div>
            <h2 id="export-modal-title" className="text-base font-semibold text-slate-900">
              Export Telemetry Report
            </h2>
            <p className="mt-0.5 text-xs text-slate-500">
              Choose a quick report preset or customize included telemetry sections before downloading.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close export modal"
            className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-900 cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="p-5 space-y-5">
          {/* Active Scope Summary */}
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-xs">
            <span className="text-slate-700 tabular-nums">
              <strong className={isTimeFiltered ? 'text-blue-700' : 'text-slate-900'}>
                {isTimeFiltered ? 'Filtered time window' : 'Full log span'}
              </strong>
              <span className="mx-1.5 text-slate-300" aria-hidden="true">·</span>
              <span className="font-mono">{log.events.length}</span> of{' '}
              <span className="font-mono">{totalEventsInLog}</span> events
            </span>
            <span className="font-mono text-[11px] text-slate-500 tabular-nums">
              {formatUtcTimestampCompact(windowStartUtc ?? log.startedAtUtc)} —{' '}
              {formatUtcTimestampCompact(windowEndUtc ?? log.finishedAtUtc)} UTC
            </span>
          </div>

          {/* Preset Configuration Selector */}
          <div>
            <div className="mb-2 flex items-center justify-between">
              <span className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                Report Preset
              </span>
              <span className="text-xs font-mono text-slate-500">
                {selectedPresetId === 'custom' ? 'Custom configuration' : getReportPresetById(selectedPresetId).name}
              </span>
            </div>

            <div
              role="radiogroup"
              aria-label="Telemetry report presets"
              className="grid grid-cols-1 gap-2 sm:grid-cols-2"
            >
              {REPORT_PRESETS.map((preset) => {
                const isSelected = selectedPresetId === preset.id;
                return (
                  <button
                    key={preset.id}
                    type="button"
                    role="radio"
                    aria-checked={isSelected}
                    onClick={() => handleSelectPreset(preset.id)}
                    className={`rounded-md border p-3 text-left transition-colors cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 ${
                      isSelected
                        ? 'border-slate-900 bg-slate-900 text-white'
                        : 'border-slate-200 bg-white text-slate-900 hover:border-slate-300 hover:bg-slate-50'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold">{preset.name}</span>
                      <span
                        className={`font-mono text-[10px] uppercase ${
                          isSelected ? 'text-slate-300' : 'text-slate-500'
                        }`}
                      >
                        {preset.defaultFormat}
                      </span>
                    </div>
                    <p
                      className={`mt-1 text-[11px] leading-snug ${
                        isSelected ? 'text-slate-300' : 'text-slate-500'
                      }`}
                    >
                      {preset.description}
                    </p>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Format Selector */}
          <div>
            <span className="mb-2 block text-xs font-semibold uppercase tracking-wider text-slate-500">
              Output Format
            </span>
            <div role="group" aria-label="Export output format" className="grid grid-cols-2 gap-2">
              <button
                type="button"
                aria-pressed={format === 'pdf'}
                onClick={() => handleFormatChange('pdf')}
                className={`flex items-center justify-center gap-2 rounded-md border px-3 py-2 text-xs font-medium transition-colors cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 ${
                  format === 'pdf'
                    ? 'border-slate-900 bg-slate-900 text-white'
                    : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                }`}
              >
                <FileText className="h-3.5 w-3.5" aria-hidden="true" />
                <span>PDF Report (.pdf)</span>
              </button>

              <button
                type="button"
                aria-pressed={format === 'csv'}
                onClick={() => handleFormatChange('csv')}
                className={`flex items-center justify-center gap-2 rounded-md border px-3 py-2 text-xs font-medium transition-colors cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 ${
                  format === 'csv'
                    ? 'border-slate-900 bg-slate-900 text-white'
                    : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                }`}
              >
                <FileSpreadsheet className="h-3.5 w-3.5" aria-hidden="true" />
                <span>CSV Spreadsheet (.csv)</span>
              </button>
            </div>
          </div>

          {/* Included Sections */}
          <div>
            <div className="mb-2 flex items-center justify-between">
              <span className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                Included Sections
              </span>
              <span className="text-xs font-mono text-slate-500 tabular-nums">
                {selectedCount} of {SECTION_ITEMS.length} selected
              </span>
            </div>

            <div className="divide-y divide-slate-100 rounded-md border border-slate-200">
              {SECTION_ITEMS.map((item) => (
                <label
                  key={item.key}
                  className="flex items-start gap-3 px-3.5 py-2.5 hover:bg-slate-50 cursor-pointer"
                >
                  <input
                    type="checkbox"
                    checked={sections[item.key]}
                    onChange={() => handleToggleSection(item.key)}
                    className="mt-0.5 h-3.5 w-3.5 rounded-xs border-slate-300 text-slate-900 focus:ring-blue-600"
                  />
                  <span className="min-w-0">
                    <span className="block text-xs font-medium text-slate-900">{item.label}</span>
                    <span className="block text-[11px] text-slate-500">{item.hint}</span>
                  </span>
                </label>
              ))}
            </div>

            {selectedCount === 0 && (
              <p role="alert" className="mt-2 text-xs font-medium text-red-600">
                Select at least one telemetry section to generate a report.
              </p>
            )}
          </div>

          {/* Filename Preview & Actions */}
          <div className="flex flex-col gap-3 border-t border-slate-200 pt-4 sm:flex-row sm:items-center sm:justify-between">
            <div className="min-w-0">
              <span className="block text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                Output Filename
              </span>
              <span className="block truncate font-mono text-xs text-slate-700" title={previewFilename}>
                {previewFilename}
              </span>
            </div>

            {exportError && (
              <p role="alert" className="text-xs font-medium text-red-600">
                {exportError}
              </p>
            )}

            <div className="flex items-center justify-end gap-2 shrink-0">
              <button
                type="button"
                onClick={onClose}
                disabled={exporting}
                className="rounded-md border border-slate-300 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50 cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={selectedCount === 0 || exporting}
                className="inline-flex items-center gap-1.5 rounded-md bg-slate-900 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-45 disabled:cursor-not-allowed cursor-pointer"
              >
                <Download className="h-3.5 w-3.5" aria-hidden="true" />
                <span>
                  {exporting ? `Generating ${format.toUpperCase()}…` : `Download ${format.toUpperCase()}`}
                </span>
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
