import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Check,
  ClipboardPaste,
  Copy,
  Download,
  FileText,
  Radio,
  RefreshCw,
  Terminal,
} from 'lucide-react';
import type { DiscoveredLogFile } from '../types/api';
import { buildJmapLogCliCommands } from '../utils/cliCommandBuilder';
import { copyTextToClipboard } from '../utils/clipboard';
import { formatBytes, formatDurationMs, type ParsedJmapLog } from '../utils/jmapLogParser';
import type { ReportFormat } from '../utils/jmapReportExport';

export type WatchIntervalSec = 0 | 2 | 3 | 5;

interface LogSourceBarProps {
  availableFiles: DiscoveredLogFile[];
  selectedFile: string;
  customSourceLabel: string | null;
  parsedLog: ParsedJmapLog | null;
  loading: boolean;
  canExport: boolean;
  lastExportedFormat: ReportFormat | null;
  watchIntervalSec: WatchIntervalSec;
  canWatchWorkspace: boolean;
  lastSyncedAt: string | null;
  onWatchIntervalChange: (intervalSec: WatchIntervalSec) => void;
  onSelectFile: (filePath: string) => void;
  onRefresh: () => void;
  onOpenPasteModal: () => void;
  onOpenExportModal: () => void;
}

function statusLabel(status: ParsedJmapLog['status']): { text: string; className: string } {
  switch (status) {
    case 'completed':
      return { text: 'Completed Clean', className: 'text-emerald-700 font-semibold' };
    case 'completed_with_errors':
      return { text: 'Completed With Errors', className: 'text-amber-700 font-semibold' };
    case 'failed':
      return { text: 'Sync Failed', className: 'text-red-700 font-semibold' };
    default:
      return { text: 'In Progress', className: 'text-blue-700 font-semibold' };
  }
}

export function LogSourceBar({
  availableFiles,
  selectedFile,
  customSourceLabel,
  parsedLog,
  loading,
  canExport,
  lastExportedFormat,
  watchIntervalSec,
  canWatchWorkspace,
  lastSyncedAt,
  onWatchIntervalChange,
  onSelectFile,
  onRefresh,
  onOpenPasteModal,
  onOpenExportModal,
}: LogSourceBarProps) {
  const [cliPanelOpen, setCliPanelOpen] = useState(false);
  const [copiedCmdId, setCopiedCmdId] = useState<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const statusInfo = parsedLog ? statusLabel(parsedLog.status) : null;
  const cliCommands = useMemo(() => {
    if (!parsedLog) return [];
    return buildJmapLogCliCommands(parsedLog, customSourceLabel ? parsedLog.sourceName : selectedFile);
  }, [parsedLog, customSourceLabel, selectedFile]);

  const handleCopyCommand = async (id: string, command: string) => {
    const ok = await copyTextToClipboard(command);
    if (!ok) return;
    setCopiedCmdId(id);
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
    }
    copyTimerRef.current = window.setTimeout(() => {
      setCopiedCmdId(null);
      copyTimerRef.current = null;
    }, 2000);
  };

  return (
    <section
      aria-label="Structured JMAP log source controls"
      className="border-b border-slate-200 bg-white"
    >
      <div className="mx-auto max-w-7xl px-4 py-4 sm:px-6 lg:px-8">
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:gap-3 min-w-0 lg:flex-1">
            <label
              htmlFor="jmap-log-selector"
              className="inline-flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-500 whitespace-nowrap shrink-0"
            >
              <FileText className="h-3.5 w-3.5 text-slate-400" aria-hidden="true" />
              <span>Log Source</span>
            </label>

            <select
              id="jmap-log-selector"
              value={customSourceLabel ? '__custom__' : selectedFile}
              onChange={(e) => {
                if (e.target.value !== '__custom__') {
                  onSelectFile(e.target.value);
                }
              }}
              disabled={loading || availableFiles.length === 0}
              className="w-full sm:w-80 lg:w-full lg:max-w-md rounded-md border border-slate-300 bg-white px-3 py-1.5 text-sm font-mono text-slate-900 focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-600/20 disabled:bg-slate-100 disabled:text-slate-500"
            >
              {customSourceLabel && (
                <option value="__custom__">Local snapshot: {customSourceLabel}</option>
              )}
              {availableFiles.map((f) => (
                <option key={f.file} value={f.file}>
                  {f.name} ({f.lineCount} events · {formatBytes(f.sizeBytes)})
                </option>
              ))}
              {availableFiles.length === 0 && !customSourceLabel && (
                <option value="">No .jsonl files found in workspace</option>
              )}
            </select>
          </div>

          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <div className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs text-slate-700">
              <Radio
                className={`h-3.5 w-3.5 shrink-0 ${
                  watchIntervalSec > 0 && canWatchWorkspace ? 'text-emerald-600' : 'text-slate-400'
                }`}
                aria-hidden="true"
              />
              <label
                htmlFor="watch-file-selector"
                className="font-medium text-slate-600 whitespace-nowrap"
              >
                Watch File
              </label>
              <select
                id="watch-file-selector"
                aria-label="Local file watch polling interval"
                value={String(watchIntervalSec)}
                disabled={!canWatchWorkspace}
                title={
                  canWatchWorkspace
                    ? 'Poll active local workspace files for live CLI updates'
                    : 'Watch File is available for workspace files (paused for pasted or dropped snapshots)'
                }
                onChange={(e) =>
                  onWatchIntervalChange(Number(e.target.value) as WatchIntervalSec)
                }
                className="bg-transparent font-mono text-xs font-semibold text-slate-900 focus:outline-none disabled:text-slate-400 cursor-pointer disabled:cursor-not-allowed"
              >
                <option value="0">Off</option>
                <option value="2">2s</option>
                <option value="3">3s</option>
                <option value="5">5s</option>
              </select>
            </div>

            {parsedLog && (
              <button
                type="button"
                onClick={() => setCliPanelOpen((prev) => !prev)}
                aria-expanded={cliPanelOpen}
                className={`inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs font-medium transition-colors cursor-pointer whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 ${
                  cliPanelOpen
                    ? 'border-slate-900 bg-slate-900 text-white'
                    : 'border-slate-300 bg-white text-slate-700 hover:bg-slate-50 hover:text-slate-900'
                }`}
              >
                <Terminal className="h-3.5 w-3.5" aria-hidden="true" />
                <span>CLI Commands</span>
              </button>
            )}

            <button
              type="button"
              onClick={onOpenExportModal}
              disabled={loading || !canExport}
              className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 hover:text-slate-900 transition-colors cursor-pointer whitespace-nowrap shrink-0 disabled:opacity-50 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
            >
              {lastExportedFormat ? (
                <>
                  <Check className="h-3.5 w-3.5 text-emerald-600" aria-hidden="true" />
                  <span className="text-emerald-700">
                    Exported {lastExportedFormat.toUpperCase()}
                  </span>
                </>
              ) : (
                <>
                  <Download className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>Export Report</span>
                </>
              )}
            </button>

            <button
              type="button"
              onClick={onOpenPasteModal}
              className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 hover:text-slate-900 transition-colors cursor-pointer whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
            >
              <ClipboardPaste className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Paste JSONL</span>
            </button>

            <button
              type="button"
              onClick={onRefresh}
              disabled={loading}
              className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 hover:text-slate-900 transition-colors cursor-pointer whitespace-nowrap shrink-0 disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
              <span>Refresh</span>
            </button>
          </div>
        </div>

        {parsedLog && (
          <div className="mt-3 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-slate-600">
            {statusInfo && <span className={statusInfo.className}>{statusInfo.text}</span>}
            <span className="text-slate-300" aria-hidden="true">·</span>
            <span className="font-mono text-slate-700">Run {parsedLog.runId}</span>
            {parsedLog.accountId && (
              <>
                <span className="text-slate-300" aria-hidden="true">·</span>
                <span className="font-mono">Account {parsedLog.accountId}</span>
              </>
            )}
            {parsedLog.targetFormat && (
              <>
                <span className="text-slate-300" aria-hidden="true">·</span>
                <span className="uppercase font-medium">{parsedLog.targetFormat}</span>
              </>
            )}
            <span className="text-slate-300" aria-hidden="true">·</span>
            <span className="tabular-nums">{parsedLog.events.length} structured events</span>
            <span className="text-slate-300" aria-hidden="true">·</span>
            <span className="tabular-nums">Duration {formatDurationMs(parsedLog.durationMs)}</span>
            {watchIntervalSec > 0 && canWatchWorkspace && (
              <>
                <span className="text-slate-300" aria-hidden="true">·</span>
                <span
                  data-testid="watch-file-status"
                  className="font-mono text-emerald-700 tabular-nums"
                >
                  Watching every {watchIntervalSec}s
                  {lastSyncedAt ? ` (Updated ${lastSyncedAt} UTC)` : ''}
                </span>
              </>
            )}
            {parsedLog.malformedLines.length > 0 && (
              <>
                <span className="text-slate-300" aria-hidden="true">·</span>
                <span className="font-medium text-amber-700 tabular-nums">
                  {parsedLog.malformedLines.length} malformed line{parsedLog.malformedLines.length === 1 ? '' : 's'} skipped
                </span>
              </>
            )}
          </div>
        )}

        {cliPanelOpen && parsedLog && cliCommands.length > 0 && (
          <div
            aria-label="Local CLI recovery and export commands"
            className="mt-3 rounded-lg border border-slate-200 bg-slate-50 p-3.5"
          >
            <div className="mb-2.5 flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between sm:gap-2">
              <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                <span className="text-xs font-semibold text-slate-900">
                  Local CLI Commands for This Log
                </span>
                <span className="text-slate-300 hidden sm:inline" aria-hidden="true">
                  ·
                </span>
                <span className="text-[11px] text-slate-500">
                  Drop any .jsonl or .json file anywhere to inspect
                </span>
              </div>
              <a
                href="#cli-builder"
                onClick={() => setCliPanelOpen(false)}
                className="text-xs font-medium text-blue-700 hover:text-blue-900 hover:underline whitespace-nowrap shrink-0"
              >
                Open Interactive CLI Builder →
              </a>
            </div>
            <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
              {cliCommands.map((item) => {
                const isCopied = copiedCmdId === item.id;
                return (
                  <div
                    key={item.id}
                    className="rounded-md border border-slate-200 bg-white p-2.5 space-y-1.5"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-medium text-slate-900 truncate">
                        {item.label}
                      </span>
                      <button
                        type="button"
                        onClick={() => void handleCopyCommand(item.id, item.command)}
                        aria-label={`Copy command: ${item.label}`}
                        className="inline-flex items-center gap-1 rounded-xs border border-slate-300 bg-white px-2 py-0.5 text-[11px] font-medium text-slate-700 hover:bg-slate-50 cursor-pointer whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
                      >
                        {isCopied ? (
                          <>
                            <Check className="h-3 w-3 text-emerald-600" aria-hidden="true" />
                            <span className="text-emerald-700">Copied</span>
                          </>
                        ) : (
                          <>
                            <Copy className="h-3 w-3 text-slate-500" aria-hidden="true" />
                            <span>Copy</span>
                          </>
                        )}
                      </button>
                    </div>
                    <p className="text-[11px] text-slate-500">{item.description}</p>
                    <code className="block overflow-x-auto whitespace-nowrap rounded-xs bg-slate-900 px-2.5 py-1.5 font-mono text-[11px] text-slate-100">
                      {item.command}
                    </code>
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
