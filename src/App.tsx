import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertCircle, Check, Download, FileUp, Upload, X } from 'lucide-react';
import { ApiLatencyCharts } from './components/ApiLatencyCharts';
import { BatchConversionQueueTable } from './components/BatchConversionQueueTable';
import { BatchProgressCharts, type PlaybackSpeed } from './components/BatchProgressCharts';
import { BatchStatusFilterBar } from './components/BatchStatusFilterBar';
import { CliCommandBuilder } from './components/CliCommandBuilder';
import { CompletionProgressBanner } from './components/CompletionProgressBanner';
import { DateRangeToolbar } from './components/DateRangeToolbar';
import { ErrorRateCharts } from './components/ErrorRateCharts';
import { EventLogSearchBar } from './components/EventLogSearchBar';
import { EventLogTable } from './components/EventLogTable';
import { ExportReportModal } from './components/ExportReportModal';
import { FolderStatusFilterBar } from './components/FolderStatusFilterBar';
import { KpiSummaryStrip } from './components/KpiSummaryStrip';
import { LogSourceBar, type WatchIntervalSec } from './components/LogSourceBar';
import { PasteLogModal } from './components/PasteLogModal';
import { SectionErrorBoundary } from './components/SectionErrorBoundary';
import { SyncProgressCharts } from './components/SyncProgressCharts';
import { TopBar } from './components/TopBar';
import type {
  BatchContentResponse,
  DiscoveredBatchFile,
  DiscoveredLogFile,
  LogContentResponse,
} from './types/api';
import {
  countBatchTasksByStatus,
  filterBatchTasksByStatus,
  formatBatchDuration,
  parseBatchQueueJson,
  type BatchStatusFilter,
  type ParsedBatchQueue,
} from './utils/batchQueueParser';
import {
  advanceBatchRealtimeState,
  createInitialBatchRealtimeState,
  type BatchRealtimeState,
} from './utils/batchRealtimeTelemetry';
import { exportBatchQueueCsv } from './utils/batchQueueCsvExport';
import {
  computeTimeWindowPreset,
  countFoldersByStatus,
  datetimeLocalToUtcMs,
  filterEvents,
  filterFoldersByStatus,
  filterLogByTimeRange,
  filterSyncTimelineByFolders,
  formatUtcTimeShort,
  parseJmapJsonl,
  utcIsoToDatetimeLocal,
  type EventSearchScope,
  type FolderStatusFilter,
  type LogLevel,
  type ParsedJmapLog,
  type TimeWindowPreset,
} from './utils/jmapLogParser';
import {
  exportTelemetryReport,
  type ReportFormat,
  type ReportPresetId,
  type ReportSectionsConfig,
} from './utils/jmapReportExport';
import { classifyDroppedLocalFile } from './utils/localFileDrop';
import { apiFetch } from './utils/apiFetch';

export function App() {
  const [availableFiles, setAvailableFiles] = useState<DiscoveredLogFile[]>([]);
  const [selectedFile, setSelectedFile] = useState<string>('');
  const [customSourceLabel, setCustomSourceLabel] = useState<string | null>(null);
  const [parsedLog, setParsedLog] = useState<ParsedJmapLog | null>(null);
  const [selectedMethod, setSelectedMethod] = useState<string>('ALL');
  const [folderStatusFilter, setFolderStatusFilter] = useState<FolderStatusFilter>('all');
  const [eventSearchQuery, setEventSearchQuery] = useState<string>('');
  const [eventSearchScope, setEventSearchScope] = useState<EventSearchScope>('all');
  const [eventLevelFilter, setEventLevelFilter] = useState<'ALL' | LogLevel>('ALL');
  const [eventTypeFilter, setEventTypeFilter] = useState<string>('ALL');
  const [eventFolderFilter, setEventFolderFilter] = useState<string>('ALL');
  const [startInput, setStartInput] = useState<string>('');
  const [endInput, setEndInput] = useState<string>('');
  const [activePreset, setActivePreset] = useState<TimeWindowPreset | null>('all');
  const [loading, setLoading] = useState<boolean>(true);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [pasteModalOpen, setPasteModalOpen] = useState<boolean>(false);
  const [exportModalOpen, setExportModalOpen] = useState<boolean>(false);
  const [lastExportedFormat, setLastExportedFormat] = useState<ReportFormat | null>(null);

  const [availableBatchFiles, setAvailableBatchFiles] = useState<DiscoveredBatchFile[]>([]);
  const [selectedBatchFile, setSelectedBatchFile] = useState<string>('');
  const [parsedBatchQueue, setParsedBatchQueue] = useState<ParsedBatchQueue | null>(null);
  const [batchRealtimeState, setBatchRealtimeState] = useState<BatchRealtimeState | null>(null);
  const [batchStatusFilter, setBatchStatusFilter] = useState<BatchStatusFilter>('all');
  const [selectedBatchTaskId, setSelectedBatchTaskId] = useState<string>('ALL');
  const [batchStreamLive, setBatchStreamLive] = useState<boolean>(true);
  const [batchStreamSpeed, setBatchStreamSpeed] = useState<PlaybackSpeed>(1);
  const [batchError, setBatchError] = useState<string | null>(null);
  const [batchCsvExported, setBatchCsvExported] = useState<boolean>(false);
  const [watchIntervalSec, setWatchIntervalSec] = useState<WatchIntervalSec>(0);
  const [lastSyncedAt, setLastSyncedAt] = useState<string | null>(null);
  const [dragActive, setDragActive] = useState<boolean>(false);
  const [dropBanner, setDropBanner] = useState<{ kind: 'success' | 'error'; text: string } | null>(
    null
  );

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const batchFileInputRef = useRef<HTMLInputElement | null>(null);
  const exportNoticeTimerRef = useRef<number | null>(null);
  const batchCsvTimerRef = useRef<number | null>(null);
  const dropBannerTimerRef = useRef<number | null>(null);
  const dragDepthRef = useRef<number>(0);
  const lastLogRawRef = useRef<string | null>(null);
  const lastBatchRawRef = useRef<string | null>(null);

  useEffect(() => {
    return () => {
      if (exportNoticeTimerRef.current !== null) {
        window.clearTimeout(exportNoticeTimerRef.current);
      }
      if (batchCsvTimerRef.current !== null) {
        window.clearTimeout(batchCsvTimerRef.current);
      }
      if (dropBannerTimerRef.current !== null) {
        window.clearTimeout(dropBannerTimerRef.current);
      }
    };
  }, []);

  const showDropBanner = useCallback((kind: 'success' | 'error', text: string) => {
    setDropBanner({ kind, text });
    if (dropBannerTimerRef.current !== null) {
      window.clearTimeout(dropBannerTimerRef.current);
    }
    dropBannerTimerRef.current = window.setTimeout(() => {
      setDropBanner(null);
      dropBannerTimerRef.current = null;
    }, 5000);
  }, []);

  const initializeRangeForLog = useCallback((log: ParsedJmapLog | null) => {
    if (!log) {
      setStartInput('');
      setEndInput('');
      setActivePreset('all');
      return;
    }
    setStartInput(utcIsoToDatetimeLocal(log.startedAtUtc));
    setEndInput(utcIsoToDatetimeLocal(log.finishedAtUtc));
    setActivePreset('all');
  }, []);

  const loadLogFromServer = useCallback(
    async (relPath: string) => {
      setLoading(true);
      setErrorMessage(null);
      try {
        const res = await apiFetch(`/api/jmap-logs/content?file=${encodeURIComponent(relPath)}`);
        if (!res.ok) {
          const body = (await res.json().catch(() => ({}))) as { error?: string };
          throw new Error(body.error ?? `Failed to load log file (HTTP ${res.status})`);
        }
        const data = (await res.json()) as LogContentResponse;
        lastLogRawRef.current = data.content;
        const parsed = parseJmapJsonl(data.content, data.name);
        if (parsed.events.length === 0) {
          setErrorMessage(
            `No valid structured JMAP JSONL events were found in "${data.name}".`
          );
        }
        setParsedLog(parsed);
        initializeRangeForLog(parsed);
        setSelectedFile(data.file);
        setCustomSourceLabel(null);
        setLastSyncedAt(formatUtcTimeShort(new Date().toISOString()));
        setSelectedMethod('ALL');
        setFolderStatusFilter('all');
        setEventSearchQuery('');
        setEventSearchScope('all');
        setEventLevelFilter('ALL');
        setEventTypeFilter('ALL');
        setEventFolderFilter('ALL');
      } catch (err) {
        setErrorMessage(err instanceof Error ? err.message : 'Unable to read JMAP log file.');
        setParsedLog(null);
        initializeRangeForLog(null);
      } finally {
        setLoading(false);
      }
    },
    [initializeRangeForLog]
  );

  const discoverAndLoad = useCallback(
    async (preferFile?: string) => {
      setLoading(true);
      setErrorMessage(null);
      try {
        const res = await apiFetch('/api/jmap-logs');
        if (!res.ok) {
          throw new Error(`Failed to list workspace JMAP logs (HTTP ${res.status})`);
        }
        const data = (await res.json()) as { files: DiscoveredLogFile[] };
        const files = data.files ?? [];
        setAvailableFiles(files);

        const target =
          preferFile && files.some((f) => f.file === preferFile)
            ? preferFile
            : files[0]?.file ?? '';

        if (target) {
          await loadLogFromServer(target);
        } else {
          setParsedLog(null);
          initializeRangeForLog(null);
          setLoading(false);
        }
      } catch (err) {
        setErrorMessage(
          err instanceof Error ? err.message : 'Unable to discover workspace JMAP log files.'
        );
        setLoading(false);
      }
    },
    [loadLogFromServer, initializeRangeForLog]
  );

  const loadBatchQueueFromServer = useCallback(async (relPath: string) => {
    setBatchError(null);
    try {
      const res = await apiFetch(`/api/batch-queues/content?file=${encodeURIComponent(relPath)}`);
      if (!res.ok) {
        const body = (await res.json().catch(() => ({}))) as { error?: string };
        throw new Error(body.error ?? `Failed to load batch queue (HTTP ${res.status})`);
      }
      const data = (await res.json()) as BatchContentResponse;
      lastBatchRawRef.current = data.content;
      const parsed = parseBatchQueueJson(data.content, data.name);
      setParsedBatchQueue(parsed);
      setBatchRealtimeState(createInitialBatchRealtimeState(parsed));
      setSelectedBatchFile(data.file);
      setBatchStatusFilter('all');
      setSelectedBatchTaskId('ALL');
      setBatchStreamLive(true);
    } catch (err) {
      setBatchError(err instanceof Error ? err.message : 'Unable to load batch conversion queue.');
    }
  }, []);

  const discoverAndLoadBatchQueues = useCallback(async () => {
    try {
      const res = await apiFetch('/api/batch-queues');
      if (!res.ok) return;
      const data = (await res.json()) as { files: DiscoveredBatchFile[] };
      const files = data.files ?? [];
      setAvailableBatchFiles(files);
      if (files[0]?.file) {
        await loadBatchQueueFromServer(files[0].file);
      }
    } catch {
      // Optional workspace batch files; fail silently if unavailable
    }
  }, [loadBatchQueueFromServer]);

  useEffect(() => {
    void discoverAndLoad();
    void discoverAndLoadBatchQueues();
  }, [discoverAndLoad, discoverAndLoadBatchQueues]);

  const handleBatchFileSelected = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      const content = typeof reader.result === 'string' ? reader.result : '';
      const parsed = parseBatchQueueJson(content, file.name);
      if (parsed.tasks.length === 0) {
        setBatchError(`No valid batch conversion jobs were found in "${file.name}".`);
      } else {
        setBatchError(null);
        setParsedBatchQueue(parsed);
        setBatchRealtimeState(createInitialBatchRealtimeState(parsed));
        setSelectedBatchFile('');
        setBatchStatusFilter('all');
        setSelectedBatchTaskId('ALL');
        setBatchStreamLive(true);
      }
    };
    reader.onerror = () => {
      setBatchError(`Could not read "${file.name}".`);
    };
    reader.readAsText(file);
    e.target.value = '';
  };

  const handleLoadRawText = useCallback(
    (rawText: string, sourceName: string) => {
      setErrorMessage(null);
      setWatchIntervalSec(0);
      lastLogRawRef.current = rawText;
      const parsed = parseJmapJsonl(rawText, sourceName);
      if (parsed.events.length === 0) {
        setErrorMessage(
          `No valid structured JMAP JSONL events could be parsed from "${sourceName}". Ensure each line is a JSON object emitted by jmap_logger.py.`
        );
        setParsedLog(null);
        initializeRangeForLog(null);
        setCustomSourceLabel(sourceName);
        return;
      }
      setParsedLog(parsed);
      initializeRangeForLog(parsed);
      setCustomSourceLabel(sourceName);
      setSelectedMethod('ALL');
      setFolderStatusFilter('all');
      setEventSearchQuery('');
      setEventSearchScope('all');
      setEventLevelFilter('ALL');
      setEventTypeFilter('ALL');
      setEventFolderFilter('ALL');
    },
    [initializeRangeForLog]
  );

  const canWatchWorkspace = Boolean((!customSourceLabel && selectedFile) || selectedBatchFile);

  const silentWatchPoll = useCallback(async () => {
    let refreshedAny = false;

    if (!customSourceLabel && selectedFile) {
      try {
        const res = await apiFetch(`/api/jmap-logs/content?file=${encodeURIComponent(selectedFile)}`);
        if (res.ok) {
          const data = (await res.json()) as LogContentResponse;
          refreshedAny = true;
          if (data.content !== lastLogRawRef.current) {
            lastLogRawRef.current = data.content;
            const parsed = parseJmapJsonl(data.content, data.name);
            if (parsed.events.length > 0) {
              setParsedLog(parsed);
              if (activePreset === 'all') {
                setStartInput(utcIsoToDatetimeLocal(parsed.startedAtUtc));
                setEndInput(utcIsoToDatetimeLocal(parsed.finishedAtUtc));
              }
            }
          }
        }
      } catch {
        // Ignore transient local polling errors
      }
    }

    if (selectedBatchFile) {
      try {
        const res = await apiFetch(
          `/api/batch-queues/content?file=${encodeURIComponent(selectedBatchFile)}`
        );
        if (res.ok) {
          const data = (await res.json()) as BatchContentResponse;
          refreshedAny = true;
          if (data.content !== lastBatchRawRef.current) {
            lastBatchRawRef.current = data.content;
            const parsed = parseBatchQueueJson(data.content, data.name);
            if (parsed.tasks.length > 0) {
              setParsedBatchQueue(parsed);
              setBatchRealtimeState(createInitialBatchRealtimeState(parsed));
            }
          }
        }
      } catch {
        // Ignore transient local polling errors
      }
    }

    if (refreshedAny) {
      setLastSyncedAt(formatUtcTimeShort(new Date().toISOString()));
    }
  }, [customSourceLabel, selectedFile, selectedBatchFile, activePreset]);

  useEffect(() => {
    if (watchIntervalSec <= 0 || !canWatchWorkspace) return;
    const timer = window.setInterval(() => {
      void silentWatchPoll();
    }, watchIntervalSec * 1000);
    return () => window.clearInterval(timer);
  }, [watchIntervalSec, canWatchWorkspace, silentWatchPoll]);

  const handleDroppedFile = useCallback(
    (file: File) => {
      const reader = new FileReader();
      reader.onload = () => {
        const content = typeof reader.result === 'string' ? reader.result : '';
        const classified = classifyDroppedLocalFile(file.name, content);
        if (classified.kind === 'jmap_log') {
          setErrorMessage(null);
          setWatchIntervalSec(0);
          lastLogRawRef.current = content;
          setParsedLog(classified.parsedLog);
          initializeRangeForLog(classified.parsedLog);
          setCustomSourceLabel(classified.fileName);
          setSelectedMethod('ALL');
          setFolderStatusFilter('all');
          setEventSearchQuery('');
          setEventSearchScope('all');
          setEventLevelFilter('ALL');
          setEventTypeFilter('ALL');
          setEventFolderFilter('ALL');
          showDropBanner(
            'success',
            `Loaded JMAP telemetry log "${classified.fileName}" (${classified.parsedLog.events.length} events).`
          );
        } else if (classified.kind === 'batch_queue') {
          setBatchError(null);
          lastBatchRawRef.current = content;
          setParsedBatchQueue(classified.parsedBatchQueue);
          setBatchRealtimeState(createInitialBatchRealtimeState(classified.parsedBatchQueue));
          setSelectedBatchFile('');
          setBatchStatusFilter('all');
          setSelectedBatchTaskId('ALL');
          setBatchStreamLive(true);
          showDropBanner(
            'success',
            `Loaded batch conversion queue "${classified.fileName}" (${classified.parsedBatchQueue.tasks.length} jobs).`
          );
          document.getElementById('batch-queue')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
        } else {
          showDropBanner('error', classified.message);
        }
      };
      reader.onerror = () => {
        showDropBanner('error', `Could not read local file "${file.name}".`);
      };
      reader.readAsText(file);
    },
    [initializeRangeForLog, showDropBanner]
  );

  useEffect(() => {
    const hasFiles = (e: DragEvent) =>
      Array.from(e.dataTransfer?.types ?? []).includes('Files');

    const handleDragEnter = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      dragDepthRef.current += 1;
      setDragActive(true);
    };

    const handleDragOver = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      if (e.dataTransfer) {
        e.dataTransfer.dropEffect = 'copy';
      }
    };

    const handleDragLeave = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
      if (dragDepthRef.current === 0) {
        setDragActive(false);
      }
    };

    const handleDrop = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      dragDepthRef.current = 0;
      setDragActive(false);
      const file = e.dataTransfer?.files?.[0];
      if (file) {
        handleDroppedFile(file);
      }
    };

    window.addEventListener('dragenter', handleDragEnter);
    window.addEventListener('dragover', handleDragOver);
    window.addEventListener('dragleave', handleDragLeave);
    window.addEventListener('drop', handleDrop);
    return () => {
      window.removeEventListener('dragenter', handleDragEnter);
      window.removeEventListener('dragover', handleDragOver);
      window.removeEventListener('dragleave', handleDragLeave);
      window.removeEventListener('drop', handleDrop);
    };
  }, [handleDroppedFile]);

  const handleFileSelected = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      const content = typeof reader.result === 'string' ? reader.result : '';
      handleLoadRawText(content, file.name);
    };
    reader.onerror = () => {
      setErrorMessage(`Could not read "${file.name}".`);
    };
    reader.readAsText(file);
    e.target.value = '';
  };

  const defaultStartInput = useMemo(
    () => (parsedLog ? utcIsoToDatetimeLocal(parsedLog.startedAtUtc) : ''),
    [parsedLog]
  );
  const defaultEndInput = useMemo(
    () => (parsedLog ? utcIsoToDatetimeLocal(parsedLog.finishedAtUtc) : ''),
    [parsedLog]
  );

  const startUtcMs = useMemo(() => datetimeLocalToUtcMs(startInput, 'start'), [startInput]);
  const endUtcMs = useMemo(() => datetimeLocalToUtcMs(endInput, 'end'), [endInput]);

  const isInvalidRange =
    startUtcMs !== null && endUtcMs !== null && startUtcMs > endUtcMs;

  const isTimeFiltered = Boolean(
    parsedLog &&
      ((startInput !== '' && startInput !== defaultStartInput) ||
        (endInput !== '' && endInput !== defaultEndInput))
  );

  const activeLog = useMemo(() => {
    if (!parsedLog) return null;
    if (!isTimeFiltered && !isInvalidRange) return parsedLog;
    return filterLogByTimeRange(parsedLog, startUtcMs, endUtcMs);
  }, [parsedLog, isTimeFiltered, isInvalidRange, startUtcMs, endUtcMs]);

  const effectiveSelectedMethod = useMemo(() => {
    if (!activeLog || selectedMethod === 'ALL') return 'ALL';
    return activeLog.availableMethods.includes(selectedMethod) ? selectedMethod : 'ALL';
  }, [activeLog, selectedMethod]);

  const folderStatusCounts = useMemo(
    () => countFoldersByStatus(activeLog?.folderSummaries ?? []),
    [activeLog]
  );

  const filteredFolders = useMemo(
    () => filterFoldersByStatus(activeLog?.folderSummaries ?? [], folderStatusFilter),
    [activeLog, folderStatusFilter]
  );

  const filteredProgressTimeline = useMemo(
    () =>
      filterSyncTimelineByFolders(
        activeLog?.progressTimeline ?? [],
        filteredFolders,
        folderStatusFilter
      ),
    [activeLog, filteredFolders, folderStatusFilter]
  );

  const hasActiveBatchTasks = batchRealtimeState?.hasActiveTasks ?? false;

  useEffect(() => {
    if (!batchStreamLive || !hasActiveBatchTasks) return;
    const timer = window.setInterval(() => {
      setBatchRealtimeState((prev) =>
        prev ? advanceBatchRealtimeState(prev, batchStreamSpeed) : prev
      );
    }, 1000);
    return () => window.clearInterval(timer);
  }, [batchStreamLive, hasActiveBatchTasks, batchStreamSpeed]);

  const handleResetBatchStream = useCallback(() => {
    if (!parsedBatchQueue) return;
    setBatchRealtimeState(createInitialBatchRealtimeState(parsedBatchQueue));
    setBatchStreamLive(true);
  }, [parsedBatchQueue]);

  const liveBatchTasks = useMemo(
    () => batchRealtimeState?.tasks ?? parsedBatchQueue?.tasks ?? [],
    [batchRealtimeState, parsedBatchQueue]
  );

  const batchStatusCounts = useMemo(
    () => countBatchTasksByStatus(liveBatchTasks),
    [liveBatchTasks]
  );

  const filteredBatchTasks = useMemo(
    () => filterBatchTasksByStatus(liveBatchTasks, batchStatusFilter),
    [liveBatchTasks, batchStatusFilter]
  );

  const effectiveEventTypeFilter = useMemo(() => {
    if (!activeLog || eventTypeFilter === 'ALL') return 'ALL';
    return activeLog.availableEventTypes.includes(eventTypeFilter) ? eventTypeFilter : 'ALL';
  }, [activeLog, eventTypeFilter]);

  const effectiveEventFolderFilter = useMemo(() => {
    if (!activeLog || eventFolderFilter === 'ALL') return 'ALL';
    return activeLog.availableFolders.includes(eventFolderFilter) ? eventFolderFilter : 'ALL';
  }, [activeLog, eventFolderFilter]);

  const filteredLogEvents = useMemo(() => {
    if (!activeLog) return [];
    return filterEvents(activeLog.events, {
      level: eventLevelFilter,
      eventType: effectiveEventTypeFilter,
      folder: effectiveEventFolderFilter,
      search: eventSearchQuery,
      searchScope: eventSearchScope,
    });
  }, [
    activeLog,
    eventLevelFilter,
    effectiveEventTypeFilter,
    effectiveEventFolderFilter,
    eventSearchQuery,
    eventSearchScope,
  ]);

  const hasAdditionalEventFilters =
    eventLevelFilter !== 'ALL' ||
    effectiveEventTypeFilter !== 'ALL' ||
    effectiveEventFolderFilter !== 'ALL';

  const handleResetAllEventFilters = useCallback(() => {
    setEventSearchQuery('');
    setEventSearchScope('all');
    setEventLevelFilter('ALL');
    setEventTypeFilter('ALL');
    setEventFolderFilter('ALL');
  }, []);

  const handleStartInputChange = (value: string) => {
    setStartInput(value);
    setActivePreset(null);
  };

  const handleEndInputChange = (value: string) => {
    setEndInput(value);
    setActivePreset(null);
  };

  const handleSelectPreset = (preset: TimeWindowPreset) => {
    if (!parsedLog) return;
    const next = computeTimeWindowPreset(parsedLog.startedAtUtc, parsedLog.finishedAtUtc, preset);
    setStartInput(next.startInput);
    setEndInput(next.endInput);
    setActivePreset(preset);
  };

  const handleResetTimeRange = () => {
    initializeRangeForLog(parsedLog);
  };

  const windowStartUtc = useMemo(
    () =>
      startUtcMs !== null
        ? new Date(startUtcMs).toISOString()
        : activeLog?.startedAtUtc ?? null,
    [startUtcMs, activeLog]
  );

  const windowEndUtc = useMemo(
    () =>
      endUtcMs !== null
        ? new Date(endUtcMs).toISOString()
        : activeLog?.finishedAtUtc ?? null,
    [endUtcMs, activeLog]
  );

  const handleExportReport = useCallback(
    async (options: {
      format: ReportFormat;
      presetId: ReportPresetId | 'custom';
      sections: ReportSectionsConfig;
    }) => {
      if (!parsedLog || !activeLog || activeLog.events.length === 0) return;

      await exportTelemetryReport(
        activeLog,
        {
          isTimeFiltered,
          totalEventsInLog: parsedLog.events.length,
          windowStartUtc,
          windowEndUtc,
          selectedMethod: effectiveSelectedMethod,
          presetId: options.presetId,
          sections: options.sections,
        },
        options.format
      );

      setLastExportedFormat(options.format);
      if (exportNoticeTimerRef.current !== null) {
        window.clearTimeout(exportNoticeTimerRef.current);
      }
      exportNoticeTimerRef.current = window.setTimeout(() => {
        setLastExportedFormat(null);
        exportNoticeTimerRef.current = null;
      }, 2800);
    },
    [parsedLog, activeLog, isTimeFiltered, windowStartUtc, windowEndUtc, effectiveSelectedMethod]
  );

  const handleExportBatchQueueCsv = useCallback(() => {
    if (!parsedBatchQueue || filteredBatchTasks.length === 0) return;
    exportBatchQueueCsv(parsedBatchQueue, filteredBatchTasks, batchStatusFilter);
    setBatchCsvExported(true);
    if (batchCsvTimerRef.current !== null) {
      window.clearTimeout(batchCsvTimerRef.current);
    }
    batchCsvTimerRef.current = window.setTimeout(() => {
      setBatchCsvExported(false);
      batchCsvTimerRef.current = null;
    }, 2500);
  }, [parsedBatchQueue, filteredBatchTasks, batchStatusFilter]);

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <input
        ref={fileInputRef}
        type="file"
        accept=".jsonl,.log,.txt,application/json"
        onChange={handleFileSelected}
        className="hidden"
        aria-hidden="true"
      />
      <input
        ref={batchFileInputRef}
        type="file"
        accept=".json,application/json"
        onChange={handleBatchFileSelected}
        className="hidden"
        aria-hidden="true"
      />

      <TopBar onUploadClick={() => fileInputRef.current?.click()} />

      <LogSourceBar
        availableFiles={availableFiles}
        selectedFile={selectedFile}
        customSourceLabel={customSourceLabel}
        parsedLog={parsedLog}
        loading={loading}
        canExport={Boolean(activeLog && activeLog.events.length > 0)}
        lastExportedFormat={lastExportedFormat}
        watchIntervalSec={watchIntervalSec}
        canWatchWorkspace={canWatchWorkspace}
        lastSyncedAt={lastSyncedAt}
        onWatchIntervalChange={(intervalSec) => {
          setWatchIntervalSec(intervalSec);
          if (intervalSec > 0) {
            void silentWatchPoll();
          }
        }}
        onSelectFile={(filePath) => void loadLogFromServer(filePath)}
        onRefresh={() => void discoverAndLoad(selectedFile || undefined)}
        onOpenPasteModal={() => setPasteModalOpen(true)}
        onOpenExportModal={() => setExportModalOpen(true)}
      />

      {dragActive && (
        <div
          role="region"
          aria-label="Drop local log or batch queue file"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 p-6 backdrop-blur-[1px]"
        >
          <div className="w-full max-w-lg rounded-xl border-2 border-dashed border-blue-500 bg-white px-8 py-12 text-center shadow-xl">
            <FileUp className="mx-auto h-10 w-10 text-blue-600" aria-hidden="true" />
            <p className="mt-4 text-base font-semibold text-slate-900">
              Drop Local Telemetry Log or Batch Queue
            </p>
            <p className="mt-1.5 text-xs text-slate-600">
              Supports <code className="font-mono text-slate-800">.jsonl</code> /{' '}
              <code className="font-mono text-slate-800">.log</code> JMAP sync logs and{' '}
              <code className="font-mono text-slate-800">.json</code> batch manifests or reports — parsed 100% locally.
            </p>
          </div>
        </div>
      )}

      <main className="mx-auto max-w-7xl px-4 py-6 sm:px-6 lg:px-8 space-y-8">
        {dropBanner && (
          <div
            role={dropBanner.kind === 'error' ? 'alert' : 'status'}
            className={`flex items-center justify-between gap-3 rounded-lg border px-4 py-2.5 text-xs ${
              dropBanner.kind === 'error'
                ? 'border-red-200 bg-red-50 text-red-800'
                : 'border-emerald-200 bg-emerald-50 text-emerald-900'
            }`}
          >
            <span className="font-medium">{dropBanner.text}</span>
            <button
              type="button"
              onClick={() => setDropBanner(null)}
              aria-label="Dismiss notification"
              className="rounded-xs p-1 hover:bg-black/5 cursor-pointer shrink-0"
            >
              <X className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          </div>
        )}

        {errorMessage && (
          <div
            role="alert"
            className="flex items-start gap-3 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-red-600" aria-hidden="true" />
            <div>
              <p className="font-semibold">Unable to parse log data</p>
              <p className="mt-0.5 text-xs text-red-700">{errorMessage}</p>
            </div>
          </div>
        )}

        {loading && !parsedLog ? (
          <div className="space-y-6" aria-busy="true" aria-label="Loading JMAP telemetry">
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
              {[0, 1, 2, 3].map((i) => (
                <div
                  key={i}
                  className="h-28 rounded-lg border border-slate-200 bg-white p-5 animate-pulse"
                >
                  <div className="h-3 w-24 rounded-xs bg-slate-200" />
                  <div className="mt-4 h-7 w-32 rounded-xs bg-slate-200" />
                  <div className="mt-3 h-3 w-44 rounded-xs bg-slate-100" />
                </div>
              ))}
            </div>
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
              <div className="h-80 rounded-lg border border-slate-200 bg-white lg:col-span-7 animate-pulse" />
              <div className="h-80 rounded-lg border border-slate-200 bg-white lg:col-span-5 animate-pulse" />
            </div>
          </div>
        ) : !parsedLog || !activeLog ? (
          <div className="rounded-lg border border-slate-200 bg-white px-6 py-16 text-center">
            <h1 className="text-lg font-semibold text-slate-900">
              Load a Structured JMAP Log File
            </h1>
            <p className="mx-auto mt-2 max-w-md text-sm text-slate-600">
              Select a <code className="font-mono text-slate-800">.jsonl</code> file generated by{' '}
              <code className="font-mono text-slate-800">mail2jmap.py --log-file</code> to visualize sync progress, API response latencies, and reconciliation error rates.
            </p>
            <div className="mt-6 flex items-center justify-center gap-3">
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                className="inline-flex items-center gap-2 rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 cursor-pointer"
              >
                <Upload className="h-4 w-4" aria-hidden="true" />
                <span>Load Log File</span>
              </button>
              <button
                type="button"
                onClick={() => setPasteModalOpen(true)}
                className="rounded-md border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 cursor-pointer"
              >
                Paste JSONL
              </button>
            </div>
          </div>
        ) : (
          <>
            <div className="space-y-4">
              <DateRangeToolbar
                startInput={startInput}
                endInput={endInput}
                minInput={defaultStartInput}
                maxInput={defaultEndInput}
                activePreset={activePreset}
                isFiltered={isTimeFiltered}
                isInvalidRange={isInvalidRange}
                totalEvents={parsedLog.events.length}
                filteredEvents={activeLog.events.length}
                logStartedAtUtc={parsedLog.startedAtUtc}
                logFinishedAtUtc={parsedLog.finishedAtUtc}
                onStartChange={handleStartInputChange}
                onEndChange={handleEndInputChange}
                onSelectPreset={handleSelectPreset}
                onReset={handleResetTimeRange}
              />

              <KpiSummaryStrip log={activeLog} />
            </div>

            {activeLog.events.length === 0 ? (
              <div className="rounded-lg border border-slate-200 bg-white px-6 py-12 text-center">
                <p className="text-sm font-semibold text-slate-900">
                  No telemetry events fall within the selected time range
                </p>
                <p className="mt-1 text-xs text-slate-500">
                  Adjust the start or end UTC timestamps above, or reset to the full log span.
                </p>
                <button
                  type="button"
                  onClick={handleResetTimeRange}
                  className="mt-4 rounded-md bg-slate-900 px-3.5 py-2 text-xs font-medium text-white hover:bg-slate-800 cursor-pointer"
                >
                  Reset Time Range
                </button>
              </div>
            ) : (
              <>
                <SectionErrorBoundary sectionName="JMAP Sync Progress">
                  <section
                    id="sync-progress"
                    aria-labelledby="sync-progress-heading"
                    className="scroll-mt-20 space-y-3"
                  >
                    <div className="flex flex-col gap-1 sm:flex-row sm:items-end sm:justify-between">
                      <div>
                        <h2 id="sync-progress-heading" className="text-base font-semibold text-slate-900">
                          JMAP Sync Progress
                        </h2>
                        <p className="text-xs text-slate-500">
                          Cumulative messages fetched vs. skipped via SQLite WAL checkpoints across paginated mailbox scans.
                        </p>
                      </div>
                      <span className="text-xs font-mono text-slate-500 tabular-nums">
                        {filteredProgressTimeline.length} progress checkpoints · {filteredFolders.length}
                        {folderStatusFilter !== 'all'
                          ? ` of ${activeLog.folderSummaries.length}`
                          : ''}{' '}
                        mailboxes
                      </span>
                    </div>

                    <CompletionProgressBanner
                      tracking={activeLog.completionTracking}
                      runStatus={activeLog.status}
                    />

                    <FolderStatusFilterBar
                      activeStatus={folderStatusFilter}
                      counts={folderStatusCounts}
                      onSelectStatus={setFolderStatusFilter}
                    />

                    <SyncProgressCharts
                      timeline={filteredProgressTimeline}
                      folders={filteredFolders}
                      activeStatus={folderStatusFilter}
                      onResetStatusFilter={() => setFolderStatusFilter('all')}
                    />
                  </section>
                </SectionErrorBoundary>

                <SectionErrorBoundary sectionName="API Latency">
                  <ApiLatencyCharts
                    timeline={activeLog.apiTimeline}
                    methodStats={activeLog.methodLatencyStats}
                    availableMethods={activeLog.availableMethods}
                    selectedMethod={effectiveSelectedMethod}
                    onSelectMethod={setSelectedMethod}
                  />
                </SectionErrorBoundary>

                <SectionErrorBoundary sectionName="Error Rates">
                  <ErrorRateCharts
                    errorRateTimeline={activeLog.errorRateTimeline}
                    reconciliationByCode={activeLog.reconciliationByCode}
                    httpStatusBreakdown={activeLog.httpStatusBreakdown}
                    overallErrorRatePct={activeLog.overallErrorRatePct}
                    totalReconciliationErrors={activeLog.reconciliationErrors.length}
                  />
                </SectionErrorBoundary>

                <SectionErrorBoundary sectionName="Batch Conversion Queue">
                  <section
                    id="batch-queue"
                    aria-labelledby="batch-queue-heading"
                    className="scroll-mt-20 space-y-3"
                  >
                    <div className="flex flex-col gap-2 lg:flex-row lg:items-end lg:justify-between">
                      <div>
                        <h2 id="batch-queue-heading" className="text-base font-semibold text-slate-900">
                          Batch Conversion Queue
                        </h2>
                        <p className="text-xs text-slate-500">
                          {parsedBatchQueue ? (
                            <>
                              <span className="font-medium text-slate-700">{parsedBatchQueue.name}</span>
                              <span aria-hidden="true"> · </span>
                              <span className="font-mono tabular-nums">
                                concurrency={parsedBatchQueue.concurrency}
                              </span>
                              {parsedBatchQueue.initialEtaSec !== null && (
                                <>
                                  <span aria-hidden="true"> · </span>
                                  <span className="font-mono tabular-nums">
                                    initial ETA {formatBatchDuration(parsedBatchQueue.initialEtaSec)}
                                  </span>
                                </>
                              )}
                            </>
                          ) : (
                            <>
                              Queued multi-format migrations tracked by{' '}
                              <code className="font-mono text-slate-700">mail_batch.py</code>.
                            </>
                          )}
                        </p>
                      </div>

                      <div className="flex flex-wrap items-center gap-2 shrink-0">
                        {availableBatchFiles.length > 0 && (
                          <select
                            aria-label="Select batch conversion queue file"
                            value={selectedBatchFile}
                            onChange={(e) => {
                              if (e.target.value) {
                                void loadBatchQueueFromServer(e.target.value);
                              }
                            }}
                            className="rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-mono text-slate-800 focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-600/20"
                          >
                            {!selectedBatchFile && parsedBatchQueue && (
                              <option value="">{parsedBatchQueue.sourceName} (local)</option>
                            )}
                            {availableBatchFiles.map((bf) => (
                              <option key={bf.file} value={bf.file}>
                                {bf.name} ({bf.jobCount} jobs)
                              </option>
                            ))}
                          </select>
                        )}
                        <button
                          type="button"
                          onClick={() => batchFileInputRef.current?.click()}
                          className="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 hover:text-slate-900 transition-colors cursor-pointer whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
                        >
                          Load Queue JSON
                        </button>
                        <button
                          type="button"
                          onClick={handleExportBatchQueueCsv}
                          disabled={!parsedBatchQueue || filteredBatchTasks.length === 0}
                          className={`inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs font-medium transition-colors whitespace-nowrap shrink-0 cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 ${
                            batchCsvExported
                              ? 'border-emerald-300 bg-emerald-50 text-emerald-700'
                              : 'border-slate-300 bg-white text-slate-700 hover:bg-slate-50 hover:text-slate-900'
                          }`}
                        >
                          {batchCsvExported ? (
                            <>
                              <Check className="h-3.5 w-3.5" aria-hidden="true" />
                              <span>Exported CSV</span>
                            </>
                          ) : (
                            <>
                              <Download className="h-3.5 w-3.5" aria-hidden="true" />
                              <span>Export Queue CSV</span>
                            </>
                          )}
                        </button>
                      </div>
                    </div>

                    {batchError && (
                      <div
                        role="alert"
                        className="rounded-lg border border-red-200 bg-red-50 px-4 py-2.5 text-xs text-red-700"
                      >
                        {batchError}
                      </div>
                    )}

                    <BatchStatusFilterBar
                      activeStatus={batchStatusFilter}
                      counts={batchStatusCounts}
                      onSelectStatus={setBatchStatusFilter}
                    />

                    {batchRealtimeState && batchRealtimeState.tasks.length > 0 && (
                      <BatchProgressCharts
                        state={batchRealtimeState}
                        activeStatus={batchStatusFilter}
                        selectedTaskId={selectedBatchTaskId}
                        isLive={batchStreamLive}
                        speed={batchStreamSpeed}
                        onToggleLive={() => setBatchStreamLive((prev) => !prev)}
                        onChangeSpeed={setBatchStreamSpeed}
                        onResetStream={handleResetBatchStream}
                        onSelectTaskId={setSelectedBatchTaskId}
                        onSelectStatusFilter={setBatchStatusFilter}
                      />
                    )}

                    <BatchConversionQueueTable
                      tasks={filteredBatchTasks}
                      totalCount={batchStatusCounts.all}
                      activeStatus={batchStatusFilter}
                      manifestFile={selectedBatchFile || parsedBatchQueue?.sourceName || null}
                      onResetStatusFilter={() => setBatchStatusFilter('all')}
                    />
                  </section>
                </SectionErrorBoundary>

                <SectionErrorBoundary sectionName="Structured Event Log">
                  <section id="event-log" aria-labelledby="event-log-heading" className="scroll-mt-20 space-y-3">
                    <div className="flex flex-col gap-1 sm:flex-row sm:items-end sm:justify-between">
                      <div>
                        <h2 id="event-log-heading" className="text-base font-semibold text-slate-900">
                          Structured Event &amp; Reconciliation Log
                        </h2>
                        <p className="text-xs text-slate-500">
                          Inspect raw JSONL records emitted by{' '}
                          <code className="font-mono text-slate-700">jmap_logger.py</code>. Click any row to view its structured payload.
                        </p>
                      </div>
                    </div>

                    <EventLogSearchBar
                      query={eventSearchQuery}
                      scope={eventSearchScope}
                      totalCount={activeLog.events.length}
                      matchedCount={filteredLogEvents.length}
                      hasAdditionalFilters={hasAdditionalEventFilters}
                      onQueryChange={setEventSearchQuery}
                      onScopeChange={setEventSearchScope}
                      onClear={() => setEventSearchQuery('')}
                    />

                    <EventLogTable
                      events={activeLog.events}
                      filteredEvents={filteredLogEvents}
                      availableEventTypes={activeLog.availableEventTypes}
                      availableFolders={activeLog.availableFolders}
                      level={eventLevelFilter}
                      eventType={effectiveEventTypeFilter}
                      folder={effectiveEventFolderFilter}
                      searchQuery={eventSearchQuery}
                      searchScope={eventSearchScope}
                      onLevelChange={setEventLevelFilter}
                      onEventTypeChange={setEventTypeFilter}
                      onFolderChange={setEventFolderFilter}
                      onResetAllFilters={handleResetAllEventFilters}
                      onClearSearch={() => setEventSearchQuery('')}
                    />
                  </section>
                </SectionErrorBoundary>
              </>
            )}
          </>
        )}

        <SectionErrorBoundary sectionName="CLI Command Builder">
          <CliCommandBuilder
            workspacePaths={{
              jmapLogFile: customSourceLabel ? parsedLog?.sourceName ?? null : selectedFile || null,
              batchQueueFile: selectedBatchFile || parsedBatchQueue?.sourceName || null,
            }}
          />
        </SectionErrorBoundary>
      </main>

      <PasteLogModal
        open={pasteModalOpen}
        onClose={() => setPasteModalOpen(false)}
        onLoadRawText={handleLoadRawText}
      />

      {parsedLog && activeLog && (
        <ExportReportModal
          open={exportModalOpen}
          log={activeLog}
          totalEventsInLog={parsedLog.events.length}
          isTimeFiltered={isTimeFiltered}
          windowStartUtc={windowStartUtc}
          windowEndUtc={windowEndUtc}
          onClose={() => setExportModalOpen(false)}
          onConfirmExport={handleExportReport}
        />
      )}
    </div>
  );
}

export default App;
