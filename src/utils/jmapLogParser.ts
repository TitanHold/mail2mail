export type LogLevel = 'DEBUG' | 'INFO' | 'WARN' | 'ERROR';

export interface JmapLogEvent {
  lineNumber: number;
  timestamp_utc: string;
  run_id: string;
  level: LogLevel;
  event: string;
  [key: string]: unknown;
}

export interface MalformedLine {
  lineNumber: number;
  preview: string;
  error: string;
}

export interface LatencyStats {
  count: number;
  errorCount: number;
  errorRatePct: number;
  totalMs: number;
  minMs: number;
  avgMs: number;
  p50Ms: number;
  p95Ms: number;
  maxMs: number;
}

export interface MethodLatencyStat extends LatencyStats {
  method: string;
}

export interface ApiCallPoint {
  seq: number;
  timeLabel: string;
  timestampUtc: string;
  event: 'api_call' | 'session_discovery' | 'blob_download';
  method: string;
  methods: string[];
  durationMs: number;
  httpStatus: number | null;
  ok: boolean;
  requestBytes: number;
  responseBytes: number;
  error: string | null;
}

export interface SyncProgressPoint {
  seq: number;
  timeLabel: string;
  timestampUtc: string;
  mailboxId: string;
  mailboxName: string;
  pagePosition: number;
  pageQueried: number;
  pageFetched: number;
  pageSkipped: number;
  folderFetchedTotal: number;
  serverTotalEmails: number | null;
  progressPct: number | null;
  cumulativeFetched: number;
  cumulativeSkipped: number;
  cumulativeProcessed: number;
  durationMs: number | null;
  throughputMsgPerSec: number | null;
  etaMs: number | null;
}

export type FolderSyncStatus = 'syncing' | 'completed' | 'failed';
export type FolderStatusFilter = 'all' | FolderSyncStatus;

export interface FolderProgressSummary {
  mailboxId: string;
  mailboxName: string;
  serverTotalEmails: number;
  queriedTotal: number;
  fetchedTotal: number;
  skippedTotal: number;
  remainingEmails: number;
  completionPct: number;
  durationMs: number;
  throughputMsgPerSec: number;
  etaMs: number | null;
  reconciliationErrors: number;
  status: FolderSyncStatus;
}

export interface CompletionTracking {
  totalServerMessages: number;
  processedMessages: number;
  fetchedMessages: number;
  skippedMessages: number;
  remainingMessages: number;
  overallProgressPct: number;
  fetchedPct: number;
  skippedPct: number;
  elapsedMs: number;
  avgThroughputMsgPerSec: number;
  recentThroughputMsgPerSec: number;
  estimatedRemainingMs: number | null;
  estimatedTotalDurationMs: number | null;
  estimatedFinishUtc: string | null;
  isComplete: boolean;
  completedFolders: number;
  syncingFolders: number;
  failedFolders: number;
  totalFolders: number;
}

export interface ErrorRatePoint {
  seq: number;
  timeLabel: string;
  timestampUtc: string;
  method: string;
  httpStatus: number | null;
  isError: boolean;
  rollingErrorRatePct: number;
  cumulativeErrorRatePct: number;
  apiErrorsCumulative: number;
  reconciliationErrorsCumulative: number;
}

export interface ReconciliationCodeStat {
  code: string;
  count: number;
  folders: string[];
}

export interface ReconciliationErrorItem {
  lineNumber: number;
  timestampUtc: string;
  level: LogLevel;
  code: string;
  message: string;
  mailboxId: string | null;
  mailboxName: string | null;
  emailId: string | null;
  expected: string | null;
  actual: string | null;
  details: Record<string, unknown> | null;
}

export interface HttpStatusStat {
  status: string;
  count: number;
  isError: boolean;
}

export interface SyncTotals {
  foldersScanned: number;
  messagesQueried: number;
  messagesFetched: number;
  messagesSkipped: number;
  messagesExported: number;
  blobsDownloaded: number;
  blobsFailed: number;
  checkpointSkipRatePct: number;
  totalRequestBytes: number;
  totalResponseBytes: number;
}

export interface ParsedJmapLog {
  sourceName: string;
  runId: string;
  status: 'completed' | 'completed_with_errors' | 'failed' | 'in_progress';
  accountId: string | null;
  sessionUrl: string | null;
  outputTarget: string | null;
  targetFormat: string | null;
  startedAtUtc: string | null;
  finishedAtUtc: string | null;
  durationMs: number;
  events: JmapLogEvent[];
  malformedLines: MalformedLine[];
  syncTotals: SyncTotals;
  completionTracking: CompletionTracking;
  progressTimeline: SyncProgressPoint[];
  folderSummaries: FolderProgressSummary[];
  apiTimeline: ApiCallPoint[];
  overallApiLatency: LatencyStats;
  methodLatencyStats: MethodLatencyStat[];
  availableMethods: string[];
  availableFolders: string[];
  availableEventTypes: string[];
  errorRateTimeline: ErrorRatePoint[];
  reconciliationByCode: ReconciliationCodeStat[];
  reconciliationErrors: ReconciliationErrorItem[];
  httpStatusBreakdown: HttpStatusStat[];
  overallErrorRatePct: number;
}

export function round3(val: number): number {
  return Math.round(val * 1000) / 1000;
}

export function round2(val: number): number {
  return Math.round(val * 100) / 100;
}

function normalizeLevel(raw: unknown): LogLevel {
  const up = String(raw ?? 'INFO').trim().toUpperCase();
  if (up === 'WARNING') return 'WARN';
  if (up === 'DEBUG' || up === 'INFO' || up === 'WARN' || up === 'ERROR') {
    return up;
  }
  return 'INFO';
}

function toFiniteNumber(raw: unknown, fallback = 0): number {
  if (typeof raw === 'number' && Number.isFinite(raw)) return raw;
  if (typeof raw === 'string' && raw.trim() !== '') {
    const parsed = Number(raw);
    if (Number.isFinite(parsed)) return parsed;
  }
  return fallback;
}

function toOptionalNumber(raw: unknown): number | null {
  if (raw === null || raw === undefined || raw === '') return null;
  const parsed = Number(raw);
  return Number.isFinite(parsed) ? parsed : null;
}

export function formatUtcTimeShort(iso: string): string {
  if (!iso) return '--:--:--';
  const match = iso.match(/T(\d{2}:\d{2}:\d{2})/);
  if (match) return match[1];
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 8);
  return d.toISOString().slice(11, 19);
}

export function formatDurationMs(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return '0 ms';
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const secs = ms / 1000;
  if (secs < 60) return `${secs.toFixed(2)} s`;
  const mins = Math.floor(secs / 60);
  const rem = secs - mins * 60;
  return `${mins}m ${rem.toFixed(1)}s`;
}

export function formatEtaMs(ms: number | null): string {
  if (ms === null || !Number.isFinite(ms) || ms < 0) return '—';
  if (ms === 0) return '0 s';
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const secs = ms / 1000;
  if (secs < 60) return `${secs.toFixed(1)} s`;
  const totalSecs = Math.round(secs);
  const mins = Math.floor(totalSecs / 60);
  const remSecs = totalSecs % 60;
  if (mins < 60) {
    return `${mins}m ${String(remSecs).padStart(2, '0')}s`;
  }
  const hours = Math.floor(mins / 60);
  const remMins = mins % 60;
  return `${hours}h ${String(remMins).padStart(2, '0')}m`;
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB'];
  let idx = 0;
  let val = bytes;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx += 1;
  }
  return idx === 0 ? `${Math.round(val)} B` : `${val.toFixed(val >= 100 ? 0 : 1)} ${units[idx]}`;
}

export function computeLatencyStats(samples: number[], errorCount = 0): LatencyStats {
  const valid = samples.filter((n) => typeof n === 'number' && Number.isFinite(n) && n >= 0);
  const n = valid.length;
  if (n === 0) {
    return {
      count: 0,
      errorCount,
      errorRatePct: 0,
      totalMs: 0,
      minMs: 0,
      avgMs: 0,
      p50Ms: 0,
      p95Ms: 0,
      maxMs: 0,
    };
  }
  const ordered = [...valid].sort((a, b) => a - b);
  const total = ordered.reduce((acc, v) => acc + v, 0);

  const percentile = (p: number): number => {
    if (n === 1) return ordered[0];
    const idx = (n - 1) * p;
    const lo = Math.floor(idx);
    const hi = Math.ceil(idx);
    if (lo === hi) return ordered[lo];
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (idx - lo);
  };

  return {
    count: n,
    errorCount,
    errorRatePct: round2((errorCount / n) * 100),
    totalMs: round3(total),
    minMs: round3(ordered[0]),
    avgMs: round3(total / n),
    p50Ms: round3(percentile(0.5)),
    p95Ms: round3(percentile(0.95)),
    maxMs: round3(ordered[n - 1]),
  };
}

export interface LogMetadataFallback {
  runId?: string;
  accountId?: string | null;
  sessionUrl?: string | null;
  outputTarget?: string | null;
  targetFormat?: string | null;
  status?: ParsedJmapLog['status'];
}

export function parseJmapJsonl(rawText: string, sourceName = 'jmap_sync.jsonl'): ParsedJmapLog {
  const lines = rawText.split(/\r?\n/);
  const events: JmapLogEvent[] = [];
  const malformedLines: MalformedLine[] = [];

  for (let i = 0; i < lines.length; i += 1) {
    const trimmed = lines[i].trim();
    if (!trimmed) continue;
    try {
      const parsed: unknown = JSON.parse(trimmed);
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        const obj = parsed as Record<string, unknown>;
        events.push({
          ...obj,
          lineNumber: i + 1,
          timestamp_utc: typeof obj.timestamp_utc === 'string' ? obj.timestamp_utc : '',
          run_id: typeof obj.run_id === 'string' ? obj.run_id : 'unknown-run',
          level: normalizeLevel(obj.level),
          event: typeof obj.event === 'string' ? obj.event : 'unknown',
        });
      } else {
        malformedLines.push({
          lineNumber: i + 1,
          preview: trimmed.slice(0, 120),
          error: 'Expected a JSON object per line',
        });
      }
    } catch (err) {
      malformedLines.push({
        lineNumber: i + 1,
        preview: trimmed.slice(0, 120),
        error: err instanceof Error ? err.message : 'Invalid JSON syntax',
      });
    }
  }

  return buildParsedJmapLogFromEvents(events, malformedLines, sourceName);
}

export function buildParsedJmapLogFromEvents(
  events: JmapLogEvent[],
  malformedLines: MalformedLine[],
  sourceName = 'jmap_sync.jsonl',
  fallbackMeta?: LogMetadataFallback
): ParsedJmapLog {
  let runId = fallbackMeta?.runId ?? 'unknown-run';
  let accountId: string | null = fallbackMeta?.accountId ?? null;
  let sessionUrl: string | null = fallbackMeta?.sessionUrl ?? null;
  let outputTarget: string | null = fallbackMeta?.outputTarget ?? null;
  let targetFormat: string | null = fallbackMeta?.targetFormat ?? null;
  let startedAtUtc: string | null = null;
  let finishedAtUtc: string | null = null;
  let completeEvent: JmapLogEvent | null = null;

  const progressTimeline: SyncProgressPoint[] = [];
  const apiTimeline: ApiCallPoint[] = [];
  const reconciliationErrors: ReconciliationErrorItem[] = [];

  const folderMap = new Map<string, FolderProgressSummary>();
  const completedFolderKeys = new Set<string>();
  const explicitFailedFolderKeys = new Set<string>();
  const methodSamples = new Map<string, { durations: number[]; errors: number }>();
  const apiCallDurations: number[] = [];
  let apiCallErrorCount = 0;

  let totalRequestBytes = 0;
  let totalResponseBytes = 0;
  let foldersScanned = 0;
  let messagesQueried = 0;
  let messagesFetched = 0;
  let messagesSkipped = 0;
  let blobsDownloaded = 0;
  let blobsFailed = 0;

  const httpStatusCounts = new Map<string, { count: number; isError: boolean }>();
  const eventTypeSet = new Set<string>();
  const recCodeMap = new Map<string, { count: number; folders: Set<string> }>();

  const ensureFolder = (mailboxId: string, mailboxName: string): FolderProgressSummary => {
    const key = mailboxId || mailboxName || 'unknown';
    let entry = folderMap.get(key);
    if (!entry) {
      entry = {
        mailboxId: mailboxId || key,
        mailboxName: mailboxName || key,
        serverTotalEmails: 0,
        queriedTotal: 0,
        fetchedTotal: 0,
        skippedTotal: 0,
        remainingEmails: 0,
        completionPct: 0,
        durationMs: 0,
        throughputMsgPerSec: 0,
        etaMs: null,
        reconciliationErrors: 0,
        status: 'syncing',
      };
      folderMap.set(key, entry);
    }
    if (mailboxName && entry.mailboxName === entry.mailboxId) {
      entry.mailboxName = mailboxName;
    }
    return entry;
  };

  const recordMethodSample = (method: string, durationMs: number, ok: boolean) => {
    let bucket = methodSamples.get(method);
    if (!bucket) {
      bucket = { durations: [], errors: 0 };
      methodSamples.set(method, bucket);
    }
    bucket.durations.push(durationMs);
    if (!ok) bucket.errors += 1;
  };

  const recordHttpStatus = (status: number | null, ok: boolean) => {
    const label = status !== null ? String(status) : ok ? 'OK' : 'NET_ERR';
    const isError = !ok || (status !== null && status >= 400);
    const prev = httpStatusCounts.get(label);
    if (prev) {
      prev.count += 1;
      prev.isError = prev.isError || isError;
    } else {
      httpStatusCounts.set(label, { count: 1, isError });
    }
  };

  let progressSeq = 0;
  let apiSeq = 0;

  // For rolling error rate timeline across network operations (api_call + session_discovery + blob_download)
  const errorRateTimeline: ErrorRatePoint[] = [];
  const rollingWindow: boolean[] = [];
  const ROLLING_WINDOW_SIZE = 6;
  let cumulativeNetworkErrors = 0;
  let cumulativeRecErrorsSeen = 0;

  for (const ev of events) {
    eventTypeSet.add(ev.event);
    if (runId === 'unknown-run' && ev.run_id) {
      runId = ev.run_id;
    }
    if (!startedAtUtc && ev.timestamp_utc) {
      startedAtUtc = ev.timestamp_utc;
    }
    if (ev.timestamp_utc) {
      finishedAtUtc = ev.timestamp_utc;
    }

    switch (ev.event) {
      case 'session_discovery': {
        const dur = Math.max(0, toFiniteNumber(ev.duration_ms));
        const ok = ev.ok !== false;
        const status = toOptionalNumber(ev.http_status);
        if (typeof ev.account_id === 'string' && ev.account_id) accountId = ev.account_id;
        if (typeof ev.session_url === 'string' && ev.session_url) sessionUrl = ev.session_url;

        apiSeq += 1;
        recordMethodSample('session_discovery', dur, ok);
        recordHttpStatus(status, ok);

        const point: ApiCallPoint = {
          seq: apiSeq,
          timeLabel: formatUtcTimeShort(ev.timestamp_utc),
          timestampUtc: ev.timestamp_utc,
          event: 'session_discovery',
          method: 'session_discovery',
          methods: ['session_discovery'],
          durationMs: round3(dur),
          httpStatus: status,
          ok,
          requestBytes: 0,
          responseBytes: 0,
          error: typeof ev.error === 'string' ? ev.error : null,
        };
        apiTimeline.push(point);

        if (!ok) cumulativeNetworkErrors += 1;
        rollingWindow.push(!ok);
        if (rollingWindow.length > ROLLING_WINDOW_SIZE) rollingWindow.shift();
        const rollingErrs = rollingWindow.filter(Boolean).length;
        errorRateTimeline.push({
          seq: apiSeq,
          timeLabel: point.timeLabel,
          timestampUtc: point.timestampUtc,
          method: point.method,
          httpStatus: status,
          isError: !ok,
          rollingErrorRatePct: round2((rollingErrs / rollingWindow.length) * 100),
          cumulativeErrorRatePct: round2((cumulativeNetworkErrors / apiSeq) * 100),
          apiErrorsCumulative: cumulativeNetworkErrors,
          reconciliationErrorsCumulative: cumulativeRecErrorsSeen,
        });
        break;
      }

      case 'sync_start': {
        if (typeof ev.account_id === 'string' && ev.account_id) accountId = ev.account_id;
        if (typeof ev.session_url === 'string' && ev.session_url) sessionUrl = ev.session_url;
        if (typeof ev.output === 'string' && ev.output) outputTarget = ev.output;
        if (typeof ev.target_format === 'string' && ev.target_format) targetFormat = ev.target_format;
        break;
      }

      case 'api_call': {
        const dur = Math.max(0, toFiniteNumber(ev.duration_ms));
        const ok = ev.ok !== false;
        const status = toOptionalNumber(ev.http_status);
        const reqBytes = Math.max(0, toFiniteNumber(ev.request_bytes));
        const resBytes = Math.max(0, toFiniteNumber(ev.response_bytes));
        const rawMethods = Array.isArray(ev.jmap_methods)
          ? ev.jmap_methods.map((m) => String(m))
          : [];
        const fallbackMethod = `HTTP_${String(ev.http_method ?? 'POST').toUpperCase()}`;
        const methods = rawMethods.length > 0 ? rawMethods : [fallbackMethod];
        const primaryMethod = methods[0];

        apiCallDurations.push(dur);
        if (!ok) apiCallErrorCount += 1;
        totalRequestBytes += reqBytes;
        totalResponseBytes += resBytes;

        for (const m of methods) {
          recordMethodSample(m, dur, ok);
        }
        recordHttpStatus(status, ok);

        apiSeq += 1;
        const point: ApiCallPoint = {
          seq: apiSeq,
          timeLabel: formatUtcTimeShort(ev.timestamp_utc),
          timestampUtc: ev.timestamp_utc,
          event: 'api_call',
          method: primaryMethod,
          methods,
          durationMs: round3(dur),
          httpStatus: status,
          ok,
          requestBytes: reqBytes,
          responseBytes: resBytes,
          error: typeof ev.error === 'string' ? ev.error : null,
        };
        apiTimeline.push(point);

        if (!ok) cumulativeNetworkErrors += 1;
        rollingWindow.push(!ok);
        if (rollingWindow.length > ROLLING_WINDOW_SIZE) rollingWindow.shift();
        const rollingErrs = rollingWindow.filter(Boolean).length;
        errorRateTimeline.push({
          seq: apiSeq,
          timeLabel: point.timeLabel,
          timestampUtc: point.timestampUtc,
          method: primaryMethod,
          httpStatus: status,
          isError: !ok,
          rollingErrorRatePct: round2((rollingErrs / rollingWindow.length) * 100),
          cumulativeErrorRatePct: round2((cumulativeNetworkErrors / apiSeq) * 100),
          apiErrorsCumulative: cumulativeNetworkErrors,
          reconciliationErrorsCumulative: cumulativeRecErrorsSeen,
        });
        break;
      }

      case 'blob_download': {
        const dur = Math.max(0, toFiniteNumber(ev.duration_ms));
        const ok = ev.ok !== false;
        const status = toOptionalNumber(ev.http_status);
        const sizeBytes = Math.max(0, toFiniteNumber(ev.size_bytes));
        if (ok) {
          blobsDownloaded += 1;
          totalResponseBytes += sizeBytes;
        } else {
          blobsFailed += 1;
        }
        recordMethodSample('blob_download', dur, ok);
        recordHttpStatus(status, ok);

        apiSeq += 1;
        const point: ApiCallPoint = {
          seq: apiSeq,
          timeLabel: formatUtcTimeShort(ev.timestamp_utc),
          timestampUtc: ev.timestamp_utc,
          event: 'blob_download',
          method: 'blob_download',
          methods: ['blob_download'],
          durationMs: round3(dur),
          httpStatus: status,
          ok,
          requestBytes: 0,
          responseBytes: sizeBytes,
          error: typeof ev.error === 'string' ? ev.error : null,
        };
        apiTimeline.push(point);

        if (!ok) cumulativeNetworkErrors += 1;
        rollingWindow.push(!ok);
        if (rollingWindow.length > ROLLING_WINDOW_SIZE) rollingWindow.shift();
        const rollingErrs = rollingWindow.filter(Boolean).length;
        errorRateTimeline.push({
          seq: apiSeq,
          timeLabel: point.timeLabel,
          timestampUtc: point.timestampUtc,
          method: 'blob_download',
          httpStatus: status,
          isError: !ok,
          rollingErrorRatePct: round2((rollingErrs / rollingWindow.length) * 100),
          cumulativeErrorRatePct: round2((cumulativeNetworkErrors / apiSeq) * 100),
          apiErrorsCumulative: cumulativeNetworkErrors,
          reconciliationErrorsCumulative: cumulativeRecErrorsSeen,
        });
        break;
      }

      case 'folder_sync_start': {
        foldersScanned += 1;
        const mbId = String(ev.mailbox_id ?? '');
        const mbName = String(ev.mailbox_name ?? mbId);
        const folder = ensureFolder(mbId, mbName);
        const serverTotal = toOptionalNumber(ev.server_total_emails);
        if (serverTotal !== null && serverTotal >= 0) {
          folder.serverTotalEmails = serverTotal;
        }
        break;
      }

      case 'sync_progress': {
        progressSeq += 1;
        const mbId = String(ev.mailbox_id ?? '');
        const mbName = String(ev.mailbox_name ?? mbId);
        const pageQueried = Math.max(0, toFiniteNumber(ev.page_queried));
        const pageFetched = Math.max(0, toFiniteNumber(ev.page_fetched));
        const pageSkipped = Math.max(0, toFiniteNumber(ev.page_skipped_checkpoint));
        const pagePosition = Math.max(0, toFiniteNumber(ev.page_position));
        const folderFetchedTotal = Math.max(0, toFiniteNumber(ev.folder_fetched_total));
        const serverTotal = toOptionalNumber(ev.server_total_emails);
        const dur = toOptionalNumber(ev.duration_ms);

        messagesQueried += pageQueried;
        messagesFetched += pageFetched;
        messagesSkipped += pageSkipped;

        const cumFetched = toOptionalNumber(ev.cumulative_fetched) ?? messagesFetched;
        const cumSkipped = toOptionalNumber(ev.cumulative_skipped_checkpoint) ?? messagesSkipped;
        const pct =
          toOptionalNumber(ev.progress_pct) ??
          (serverTotal && serverTotal > 0 ? round2(Math.min(100, (pagePosition / serverTotal) * 100)) : null);

        const folder = ensureFolder(mbId, mbName);
        if (serverTotal !== null && serverTotal > folder.serverTotalEmails) {
          folder.serverTotalEmails = serverTotal;
        }
        folder.queriedTotal = Math.max(folder.queriedTotal, pagePosition);
        folder.fetchedTotal = Math.max(folder.fetchedTotal, folderFetchedTotal);
        folder.skippedTotal += pageSkipped;
        if (dur !== null) folder.durationMs = round3(folder.durationMs + dur);

        const pageProcessed = pageFetched + pageSkipped;
        const loggedRate = toOptionalNumber(ev.processing_rate_msg_per_sec);
        const loggedEta = toOptionalNumber(ev.eta_ms);
        const computedRate =
          loggedRate !== null
            ? round2(loggedRate)
            : dur !== null && dur > 0 && pageProcessed > 0
              ? round2(pageProcessed / (dur / 1000))
              : null;

        let computedEta: number | null = loggedEta !== null ? round3(Math.max(0, loggedEta)) : null;
        if (computedEta === null && serverTotal !== null && serverTotal > 0) {
          const folderProcessedSoFar = folder.fetchedTotal + folder.skippedTotal;
          const folderRemaining = Math.max(0, serverTotal - Math.max(folderProcessedSoFar, pagePosition));
          if (folderRemaining === 0) {
            computedEta = 0;
          } else if (folder.durationMs > 0 && folderProcessedSoFar > 0) {
            computedEta = round3((folderRemaining / (folderProcessedSoFar / folder.durationMs)));
          }
        }

        progressTimeline.push({
          seq: progressSeq,
          timeLabel: formatUtcTimeShort(ev.timestamp_utc),
          timestampUtc: ev.timestamp_utc,
          mailboxId: mbId,
          mailboxName: mbName,
          pagePosition,
          pageQueried,
          pageFetched,
          pageSkipped,
          folderFetchedTotal,
          serverTotalEmails: serverTotal,
          progressPct: pct,
          cumulativeFetched: cumFetched,
          cumulativeSkipped: cumSkipped,
          cumulativeProcessed: cumFetched + cumSkipped,
          durationMs: dur !== null ? round3(dur) : null,
          throughputMsgPerSec: computedRate,
          etaMs: computedEta,
        });
        break;
      }

      case 'folder_sync_complete': {
        const mbId = String(ev.mailbox_id ?? '');
        const mbName = String(ev.mailbox_name ?? mbId);
        const key = mbId || mbName || 'unknown';
        const folder = ensureFolder(mbId, mbName);
        completedFolderKeys.add(key);
        if (ev.ok === false || ev.status === 'failed' || ev.status === 'error') {
          explicitFailedFolderKeys.add(key);
        }
        const serverTotal = toOptionalNumber(ev.server_total_emails);
        if (serverTotal !== null && serverTotal >= 0) {
          folder.serverTotalEmails = serverTotal;
        }
        folder.queriedTotal = Math.max(0, toFiniteNumber(ev.queried_total, folder.queriedTotal));
        folder.fetchedTotal = Math.max(0, toFiniteNumber(ev.fetched_total, folder.fetchedTotal));
        folder.skippedTotal = Math.max(
          0,
          toFiniteNumber(ev.skipped_checkpoint_total, folder.skippedTotal)
        );
        const dur = toOptionalNumber(ev.duration_ms);
        if (dur !== null) {
          folder.durationMs = round3(dur);
        }
        break;
      }

      case 'folder_sync_failed':
      case 'folder_sync_error': {
        const mbId = String(ev.mailbox_id ?? '');
        const mbName = String(ev.mailbox_name ?? mbId);
        const key = mbId || mbName || 'unknown';
        ensureFolder(mbId, mbName);
        explicitFailedFolderKeys.add(key);
        break;
      }

      case 'reconciliation_error': {
        cumulativeRecErrorsSeen += 1;
        const code = String(ev.code ?? 'UNKNOWN_ERROR');
        const message = String(ev.message ?? 'Reconciliation discrepancy detected');
        const mbId = typeof ev.mailbox_id === 'string' ? ev.mailbox_id : null;
        const mbName = typeof ev.mailbox_name === 'string' ? ev.mailbox_name : null;
        const emailId = typeof ev.email_id === 'string' ? ev.email_id : null;
        const expected = ev.expected !== undefined && ev.expected !== null ? String(ev.expected) : null;
        const actual = ev.actual !== undefined && ev.actual !== null ? String(ev.actual) : null;
        const details =
          ev.details && typeof ev.details === 'object' && !Array.isArray(ev.details)
            ? (ev.details as Record<string, unknown>)
            : null;

        reconciliationErrors.push({
          lineNumber: ev.lineNumber,
          timestampUtc: ev.timestamp_utc,
          level: ev.level,
          code,
          message,
          mailboxId: mbId,
          mailboxName: mbName,
          emailId,
          expected,
          actual,
          details,
        });

        let bucket = recCodeMap.get(code);
        if (!bucket) {
          bucket = { count: 0, folders: new Set<string>() };
          recCodeMap.set(code, bucket);
        }
        bucket.count += 1;
        if (mbName) bucket.folders.add(mbName);

        if (mbId || mbName) {
          const folder = ensureFolder(mbId ?? mbName ?? 'unknown', mbName ?? mbId ?? 'unknown');
          folder.reconciliationErrors += 1;
        }

        // Update latest errorRateTimeline point with cumulative reconciliation error count
        if (errorRateTimeline.length > 0) {
          errorRateTimeline[errorRateTimeline.length - 1].reconciliationErrorsCumulative =
            cumulativeRecErrorsSeen;
        }
        break;
      }

      case 'sync_complete': {
        completeEvent = ev;
        break;
      }

      default:
        break;
    }
  }

  // Finalize folder completion percentages, sync status, velocity, and per-folder ETA
  const folderSummaries: FolderProgressSummary[] = Array.from(folderMap.entries()).map(([key, f]) => {
    const processed = f.fetchedTotal + f.skippedTotal;
    const denom = f.serverTotalEmails > 0 ? f.serverTotalEmails : Math.max(f.queriedTotal, processed);
    const completionPct = denom > 0 ? round2(Math.min(100, (processed / denom) * 100)) : 100;

    let folderStatus: FolderSyncStatus;
    if (explicitFailedFolderKeys.has(key)) {
      folderStatus = 'failed';
    } else if (completedFolderKeys.has(key)) {
      folderStatus = f.reconciliationErrors > 0 ? 'failed' : 'completed';
    } else if (f.reconciliationErrors > 0 && processed === 0 && f.queriedTotal === 0) {
      folderStatus = 'failed';
    } else {
      folderStatus = 'syncing';
    }

    const remainingEmails =
      folderStatus === 'syncing' && f.serverTotalEmails > 0
        ? Math.max(0, f.serverTotalEmails - processed)
        : 0;
    const throughputMsgPerSec =
      f.durationMs > 0 && processed > 0 ? round2(processed / (f.durationMs / 1000)) : 0;
    const etaMs: number | null =
      folderStatus !== 'syncing'
        ? 0
        : remainingEmails === 0
          ? 0
          : throughputMsgPerSec > 0
            ? round3((remainingEmails / throughputMsgPerSec) * 1000)
            : null;

    return {
      ...f,
      remainingEmails,
      completionPct,
      throughputMsgPerSec,
      etaMs,
      status: folderStatus,
    };
  });

  // Derive exported count and sync duration from sync_complete if present
  const completeSyncProgress =
    completeEvent && typeof completeEvent.sync_progress === 'object' && completeEvent.sync_progress
      ? (completeEvent.sync_progress as Record<string, unknown>)
      : null;

  const messagesExported = completeSyncProgress
    ? Math.max(0, toFiniteNumber(completeSyncProgress.messages_exported, messagesFetched))
    : messagesFetched;

  let durationMs = 0;
  if (startedAtUtc && finishedAtUtc) {
    const startMs = Date.parse(startedAtUtc);
    const endMs = Date.parse(finishedAtUtc);
    if (Number.isFinite(startMs) && Number.isFinite(endMs) && endMs >= startMs) {
      durationMs = endMs - startMs;
    }
  }
  if (durationMs === 0 && completeEvent) {
    durationMs = Math.max(0, toFiniteNumber(completeEvent.duration_ms));
  }

  let status: ParsedJmapLog['status'] = fallbackMeta?.status ?? 'in_progress';
  if (completeEvent && typeof completeEvent.status === 'string') {
    const rawStatus = completeEvent.status;
    if (
      rawStatus === 'completed' ||
      rawStatus === 'completed_with_errors' ||
      rawStatus === 'failed'
    ) {
      status = rawStatus;
    }
  } else if (events.length > 0 && !fallbackMeta?.status) {
    status = apiCallErrorCount > 0 || reconciliationErrors.length > 0 ? 'completed_with_errors' : 'in_progress';
  }

  const overallApiLatency = computeLatencyStats(apiCallDurations, apiCallErrorCount);
  const methodLatencyStats: MethodLatencyStat[] = Array.from(methodSamples.entries())
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([method, { durations, errors }]) => ({
      method,
      ...computeLatencyStats(durations, errors),
    }));

  const reconciliationByCode: ReconciliationCodeStat[] = Array.from(recCodeMap.entries())
    .map(([code, { count, folders }]) => ({
      code,
      count,
      folders: Array.from(folders).sort(),
    }))
    .sort((a, b) => b.count - a.count || a.code.localeCompare(b.code));

  const httpStatusBreakdown: HttpStatusStat[] = Array.from(httpStatusCounts.entries())
    .map(([statusCode, info]) => ({
      status: statusCode,
      count: info.count,
      isError: info.isError,
    }))
    .sort((a, b) => a.status.localeCompare(b.status));

  const totalProcessed = messagesFetched + messagesSkipped;
  const checkpointSkipRatePct =
    totalProcessed > 0 ? round2((messagesSkipped / totalProcessed) * 100) : 0;

  const overallErrorRatePct =
    apiTimeline.length > 0 ? round2((cumulativeNetworkErrors / apiTimeline.length) * 100) : 0;

  // Compute run-level progress & time-to-completion (ETA) tracking
  const syncedFolderSum = folderSummaries.reduce((acc, f) => acc + f.serverTotalEmails, 0);
  const startEventWithExpected = events.find(
    (ev) => ev.event === 'sync_start' && toOptionalNumber(ev.total_expected_messages) !== null
  );
  const declaredExpected = startEventWithExpected
    ? toOptionalNumber(startEventWithExpected.total_expected_messages)
    : null;
  const totalServerMessages = Math.max(
    declaredExpected ?? 0,
    syncedFolderSum,
    messagesQueried,
    totalProcessed
  );

  const completedFolders = folderSummaries.filter((f) => f.status === 'completed').length;
  const syncingFolders = folderSummaries.filter((f) => f.status === 'syncing').length;
  const failedFolders = folderSummaries.filter((f) => f.status === 'failed').length;
  const isComplete = completeEvent !== null && syncingFolders === 0;

  const remainingMessages = isComplete
    ? 0
    : Math.max(0, totalServerMessages - totalProcessed);

  const overallProgressPct =
    totalServerMessages > 0
      ? round2(Math.min(100, (totalProcessed / totalServerMessages) * 100))
      : isComplete
        ? 100
        : 0;
  const fetchedPct =
    totalServerMessages > 0
      ? round2(Math.min(100, (messagesFetched / totalServerMessages) * 100))
      : 0;
  const skippedPct =
    totalServerMessages > 0
      ? round2(Math.min(100 - fetchedPct, (messagesSkipped / totalServerMessages) * 100))
      : 0;

  // Measure average velocity over wall-clock duration, with fallback to sum of checkpoint durations
  const checkpointDurSum = progressTimeline.reduce((acc, pt) => acc + (pt.durationMs ?? 0), 0);
  const effectiveElapsedMs = durationMs > 0 ? durationMs : checkpointDurSum;
  const avgThroughputMsgPerSec =
    effectiveElapsedMs > 0 && totalProcessed > 0
      ? round2(totalProcessed / (effectiveElapsedMs / 1000))
      : 0;

  // Recent velocity over the last up to 3 checkpoints using wall-clock span when available
  let recentThroughputMsgPerSec = avgThroughputMsgPerSec;
  if (progressTimeline.length >= 2) {
    const windowPts = progressTimeline.slice(-Math.min(4, progressTimeline.length));
    const firstTs = Date.parse(windowPts[0].timestampUtc);
    const lastTs = Date.parse(windowPts[windowPts.length - 1].timestampUtc);
    const windowProcessed = windowPts
      .slice(1)
      .reduce((acc, pt) => acc + pt.pageFetched + pt.pageSkipped, 0);
    if (Number.isFinite(firstTs) && Number.isFinite(lastTs) && lastTs > firstTs && windowProcessed > 0) {
      recentThroughputMsgPerSec = round2(windowProcessed / ((lastTs - firstTs) / 1000));
    }
  }

  // Blend overall & recent throughput (60% overall, 40% recent) for a stable, responsive ETA
  const blendedRate =
    avgThroughputMsgPerSec > 0 && recentThroughputMsgPerSec > 0
      ? avgThroughputMsgPerSec * 0.6 + recentThroughputMsgPerSec * 0.4
      : Math.max(avgThroughputMsgPerSec, recentThroughputMsgPerSec);

  const estimatedRemainingMs: number | null = isComplete
    ? 0
    : remainingMessages === 0
      ? 0
      : blendedRate > 0
        ? round3((remainingMessages / blendedRate) * 1000)
        : null;

  const estimatedTotalDurationMs: number | null = isComplete
    ? round3(effectiveElapsedMs)
    : estimatedRemainingMs !== null
      ? round3(effectiveElapsedMs + estimatedRemainingMs)
      : null;

  let estimatedFinishUtc: string | null = null;
  if (isComplete) {
    estimatedFinishUtc = finishedAtUtc;
  } else if (estimatedRemainingMs !== null && finishedAtUtc) {
    const baseMs = Date.parse(finishedAtUtc);
    if (Number.isFinite(baseMs)) {
      estimatedFinishUtc = new Date(baseMs + estimatedRemainingMs).toISOString();
    }
  }

  const completionTracking: CompletionTracking = {
    totalServerMessages,
    processedMessages: totalProcessed,
    fetchedMessages: messagesFetched,
    skippedMessages: messagesSkipped,
    remainingMessages,
    overallProgressPct,
    fetchedPct,
    skippedPct,
    elapsedMs: round3(effectiveElapsedMs),
    avgThroughputMsgPerSec,
    recentThroughputMsgPerSec,
    estimatedRemainingMs,
    estimatedTotalDurationMs,
    estimatedFinishUtc,
    isComplete,
    completedFolders,
    syncingFolders,
    failedFolders,
    totalFolders: folderSummaries.length,
  };

  return {
    sourceName,
    runId,
    status,
    accountId,
    sessionUrl,
    outputTarget,
    targetFormat,
    startedAtUtc,
    finishedAtUtc,
    durationMs: round3(durationMs),
    events,
    malformedLines,
    syncTotals: {
      foldersScanned: Math.max(foldersScanned, folderSummaries.length),
      messagesQueried,
      messagesFetched,
      messagesSkipped,
      messagesExported,
      blobsDownloaded,
      blobsFailed,
      checkpointSkipRatePct,
      totalRequestBytes,
      totalResponseBytes,
    },
    completionTracking,
    progressTimeline,
    folderSummaries,
    apiTimeline,
    overallApiLatency,
    methodLatencyStats,
    availableMethods: methodLatencyStats.map((m) => m.method),
    availableFolders: folderSummaries.map((f) => f.mailboxName),
    availableEventTypes: Array.from(eventTypeSet).sort(),
    errorRateTimeline,
    reconciliationByCode,
    reconciliationErrors,
    httpStatusBreakdown,
    overallErrorRatePct,
  };
}

export function filterApiTimeline(points: ApiCallPoint[], selectedMethod: string): ApiCallPoint[] {
  if (!selectedMethod || selectedMethod === 'ALL') return points;
  return points.filter((p) => p.method === selectedMethod || p.methods.includes(selectedMethod));
}

export function countFoldersByStatus(
  folders: FolderProgressSummary[]
): Record<FolderStatusFilter, number> {
  const counts: Record<FolderStatusFilter, number> = {
    all: folders.length,
    syncing: 0,
    completed: 0,
    failed: 0,
  };
  for (const folder of folders) {
    counts[folder.status] += 1;
  }
  return counts;
}

export function filterFoldersByStatus(
  folders: FolderProgressSummary[],
  statusFilter: FolderStatusFilter
): FolderProgressSummary[] {
  if (statusFilter === 'all') return folders;
  return folders.filter((folder) => folder.status === statusFilter);
}

export function filterSyncTimelineByFolders(
  timeline: SyncProgressPoint[],
  filteredFolders: FolderProgressSummary[],
  statusFilter: FolderStatusFilter
): SyncProgressPoint[] {
  if (statusFilter === 'all') return timeline;
  if (filteredFolders.length === 0) return [];

  const allowedIds = new Set(filteredFolders.map((f) => f.mailboxId).filter(Boolean));
  const allowedNames = new Set(filteredFolders.map((f) => f.mailboxName).filter(Boolean));

  let runningFetched = 0;
  let runningSkipped = 0;
  const isolated: SyncProgressPoint[] = [];

  for (const pt of timeline) {
    const matches =
      (pt.mailboxId && allowedIds.has(pt.mailboxId)) ||
      (pt.mailboxName && allowedNames.has(pt.mailboxName));
    if (!matches) continue;

    runningFetched += pt.pageFetched;
    runningSkipped += pt.pageSkipped;
    isolated.push({
      ...pt,
      cumulativeFetched: runningFetched,
      cumulativeSkipped: runningSkipped,
      cumulativeProcessed: runningFetched + runningSkipped,
    });
  }

  return isolated;
}

export type EventSearchScope = 'all' | 'message' | 'method' | 'folder';

export interface EventFilterOptions {
  level: string;
  eventType: string;
  folder: string;
  search: string;
  searchScope?: EventSearchScope;
}

export function extractEventSearchFields(ev: JmapLogEvent): {
  messageText: string;
  methodText: string;
  folderText: string;
} {
  const messageParts: string[] = [ev.event];
  const stringKeys = [
    'message',
    'error',
    'code',
    'reason',
    'summary',
    'filename',
    'email_id',
    'blob_id',
    'output',
    'target_format',
    'status',
    'account_id',
  ];
  for (const key of stringKeys) {
    const val = ev[key];
    if (typeof val === 'string' && val) {
      messageParts.push(val);
    }
  }
  if (typeof ev.http_status === 'number') {
    messageParts.push(`http ${ev.http_status}`, String(ev.http_status));
  }
  if (ev.details && typeof ev.details === 'object') {
    messageParts.push(JSON.stringify(ev.details));
  }

  const methodParts: string[] = [];
  if (Array.isArray(ev.jmap_methods)) {
    for (const m of ev.jmap_methods) {
      if (typeof m === 'string' && m) methodParts.push(m);
    }
  }
  if (typeof ev.method === 'string' && ev.method) {
    methodParts.push(ev.method);
  }
  if (typeof ev.http_method === 'string' && ev.http_method) {
    methodParts.push(ev.http_method);
  }
  if (ev.event === 'session_discovery' || ev.event === 'blob_download') {
    methodParts.push(ev.event);
  }

  const folderParts: string[] = [];
  if (typeof ev.mailbox_name === 'string' && ev.mailbox_name) {
    folderParts.push(ev.mailbox_name);
  }
  if (typeof ev.mailbox_id === 'string' && ev.mailbox_id) {
    folderParts.push(ev.mailbox_id);
  }

  return {
    messageText: messageParts.join(' ').toLowerCase(),
    methodText: methodParts.join(' ').toLowerCase(),
    folderText: folderParts.join(' ').toLowerCase(),
  };
}

export interface HighlightSegment {
  text: string;
  matched: boolean;
}

export function splitHighlightSegments(text: string, query: string): HighlightSegment[] {
  if (!text) return [];
  const tokens = Array.from(
    new Set(
      query
        .trim()
        .split(/\s+/)
        .filter((t) => t.length > 0)
    )
  ).sort((a, b) => b.length - a.length);

  if (tokens.length === 0) {
    return [{ text, matched: false }];
  }

  const escaped = tokens.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  const regex = new RegExp(`(${escaped.join('|')})`, 'gi');
  const rawParts = text.split(regex);
  const segments: HighlightSegment[] = [];

  for (let i = 0; i < rawParts.length; i += 1) {
    const part = rawParts[i];
    if (!part) continue;
    segments.push({ text: part, matched: i % 2 === 1 });
  }

  return segments.length > 0 ? segments : [{ text, matched: false }];
}

export function filterEvents(events: JmapLogEvent[], opts: EventFilterOptions): JmapLogEvent[] {
  const tokens = opts.search
    .trim()
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean);
  const scope: EventSearchScope = opts.searchScope ?? 'all';

  return events.filter((ev) => {
    if (opts.level && opts.level !== 'ALL' && ev.level !== opts.level) {
      return false;
    }
    if (opts.eventType && opts.eventType !== 'ALL' && ev.event !== opts.eventType) {
      return false;
    }
    if (opts.folder && opts.folder !== 'ALL') {
      const mb = typeof ev.mailbox_name === 'string' ? ev.mailbox_name : '';
      if (mb !== opts.folder) return false;
    }
    if (tokens.length > 0) {
      const fields = extractEventSearchFields(ev);
      let haystack = '';
      if (scope === 'message') {
        haystack = fields.messageText;
      } else if (scope === 'method') {
        haystack = fields.methodText;
      } else if (scope === 'folder') {
        haystack = fields.folderText;
      } else {
        haystack = `${fields.messageText} ${fields.methodText} ${fields.folderText}`;
      }
      if (!tokens.every((token) => haystack.includes(token))) {
        return false;
      }
    }
    return true;
  });
}

export type TimeWindowPreset = 'all' | 'first_half' | 'second_half' | 'last_quarter';

export function utcIsoToDatetimeLocal(iso: string | null): string {
  if (!iso) return '';
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return '';
  // Format YYYY-MM-DDTHH:mm:ss in UTC
  return new Date(ms).toISOString().slice(0, 19);
}

export function datetimeLocalToUtcMs(value: string, bound: 'start' | 'end'): number | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  // Support both YYYY-MM-DDTHH:mm and YYYY-MM-DDTHH:mm:ss
  const normalized =
    /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(trimmed) ? `${trimmed}:00` : trimmed;
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$/.test(normalized)) {
    const parsed = Date.parse(trimmed);
    return Number.isFinite(parsed) ? parsed : null;
  }
  const suffix = bound === 'end' ? '.999Z' : '.000Z';
  const ms = Date.parse(`${normalized}${suffix}`);
  return Number.isFinite(ms) ? ms : null;
}

export function formatUtcTimestampCompact(iso: string | null): string {
  if (!iso) return '—';
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return iso;
  return new Date(ms).toISOString().replace('T', ' ').slice(0, 19);
}

export function computeTimeWindowPreset(
  startedAtUtc: string | null,
  finishedAtUtc: string | null,
  preset: TimeWindowPreset
): { startInput: string; endInput: string } {
  if (!startedAtUtc || !finishedAtUtc) {
    return { startInput: '', endInput: '' };
  }
  const startMs = Date.parse(startedAtUtc);
  const endMs = Date.parse(finishedAtUtc);
  if (!Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs <= startMs) {
    const fallback = utcIsoToDatetimeLocal(startedAtUtc);
    return { startInput: fallback, endInput: utcIsoToDatetimeLocal(finishedAtUtc) || fallback };
  }

  const span = endMs - startMs;
  if (preset === 'all') {
    return {
      startInput: utcIsoToDatetimeLocal(startedAtUtc),
      endInput: utcIsoToDatetimeLocal(finishedAtUtc),
    };
  }
  if (preset === 'first_half') {
    const mid = new Date(Math.floor(startMs + span * 0.5)).toISOString();
    return {
      startInput: utcIsoToDatetimeLocal(startedAtUtc),
      endInput: utcIsoToDatetimeLocal(mid),
    };
  }
  if (preset === 'second_half') {
    const mid = new Date(Math.floor(startMs + span * 0.5)).toISOString();
    return {
      startInput: utcIsoToDatetimeLocal(mid),
      endInput: utcIsoToDatetimeLocal(finishedAtUtc),
    };
  }
  // last_quarter
  const q3 = new Date(Math.floor(startMs + span * 0.75)).toISOString();
  return {
    startInput: utcIsoToDatetimeLocal(q3),
    endInput: utcIsoToDatetimeLocal(finishedAtUtc),
  };
}

export function filterLogByTimeRange(
  fullLog: ParsedJmapLog,
  startUtcMs: number | null,
  endUtcMs: number | null
): ParsedJmapLog {
  if (startUtcMs === null && endUtcMs === null) {
    return fullLog;
  }
  if (startUtcMs !== null && endUtcMs !== null && startUtcMs > endUtcMs) {
    return buildParsedJmapLogFromEvents([], fullLog.malformedLines, fullLog.sourceName, {
      runId: fullLog.runId,
      accountId: fullLog.accountId,
      sessionUrl: fullLog.sessionUrl,
      outputTarget: fullLog.outputTarget,
      targetFormat: fullLog.targetFormat,
      status: fullLog.status,
    });
  }

  const filteredEvents = fullLog.events.filter((ev) => {
    const evMs = Date.parse(ev.timestamp_utc);
    if (!Number.isFinite(evMs)) return false;
    if (startUtcMs !== null && evMs < startUtcMs) return false;
    if (endUtcMs !== null && evMs > endUtcMs) return false;
    return true;
  });

  if (filteredEvents.length === fullLog.events.length) {
    return fullLog;
  }

  return buildParsedJmapLogFromEvents(filteredEvents, fullLog.malformedLines, fullLog.sourceName, {
    runId: fullLog.runId,
    accountId: fullLog.accountId,
    sessionUrl: fullLog.sessionUrl,
    outputTarget: fullLog.outputTarget,
    targetFormat: fullLog.targetFormat,
    status: fullLog.status,
  });
}

