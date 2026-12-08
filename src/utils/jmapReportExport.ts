import type { ParsedJmapLog } from './jmapLogParser.ts';

export type ReportFormat = 'csv' | 'pdf';

export type ReportPresetId =
  | 'executive_summary'
  | 'incident_triage'
  | 'latency_audit'
  | 'full_telemetry';

export interface ReportSectionsConfig {
  includeKpis: boolean;
  includeFolders: boolean;
  includeMethodLatency: boolean;
  includeHttpStatus: boolean;
  includeReconciliationErrors: boolean;
}

export interface ReportPreset {
  id: ReportPresetId;
  name: string;
  description: string;
  defaultFormat: ReportFormat;
  sections: ReportSectionsConfig;
}

export const ALL_REPORT_SECTIONS: ReportSectionsConfig = {
  includeKpis: true,
  includeFolders: true,
  includeMethodLatency: true,
  includeHttpStatus: true,
  includeReconciliationErrors: true,
};

export const REPORT_PRESETS: ReportPreset[] = [
  {
    id: 'executive_summary',
    name: 'Executive Summary',
    description: 'High-level KPIs, mailbox completion progress, and reconciliation summary.',
    defaultFormat: 'pdf',
    sections: {
      includeKpis: true,
      includeFolders: true,
      includeMethodLatency: false,
      includeHttpStatus: false,
      includeReconciliationErrors: true,
    },
  },
  {
    id: 'incident_triage',
    name: 'Incident & Error Triage',
    description: 'Focused diagnostics with KPIs, HTTP failure codes, and full reconciliation error audit.',
    defaultFormat: 'csv',
    sections: {
      includeKpis: true,
      includeFolders: false,
      includeMethodLatency: false,
      includeHttpStatus: true,
      includeReconciliationErrors: true,
    },
  },
  {
    id: 'latency_audit',
    name: 'API Latency Audit',
    description: 'Performance profiling with P50/Avg/P95/Max latencies per JMAP method and HTTP distribution.',
    defaultFormat: 'csv',
    sections: {
      includeKpis: true,
      includeFolders: false,
      includeMethodLatency: true,
      includeHttpStatus: true,
      includeReconciliationErrors: false,
    },
  },
  {
    id: 'full_telemetry',
    name: 'Full Telemetry Archive',
    description: 'Complete structured export including KPIs, mailboxes, latencies, HTTP codes, and errors.',
    defaultFormat: 'pdf',
    sections: { ...ALL_REPORT_SECTIONS },
  },
];

export function getReportPresetById(id: ReportPresetId): ReportPreset {
  return REPORT_PRESETS.find((p) => p.id === id) ?? REPORT_PRESETS[REPORT_PRESETS.length - 1];
}

export function matchPresetForSections(
  sections: ReportSectionsConfig,
  format?: ReportFormat
): ReportPresetId | 'custom' {
  for (const preset of REPORT_PRESETS) {
    const s = preset.sections;
    const sameSections =
      s.includeKpis === sections.includeKpis &&
      s.includeFolders === sections.includeFolders &&
      s.includeMethodLatency === sections.includeMethodLatency &&
      s.includeHttpStatus === sections.includeHttpStatus &&
      s.includeReconciliationErrors === sections.includeReconciliationErrors;
    if (sameSections && (!format || preset.defaultFormat === format)) {
      return preset.id;
    }
  }
  return 'custom';
}

export interface TelemetryExportContext {
  isTimeFiltered: boolean;
  totalEventsInLog: number;
  windowStartUtc: string | null;
  windowEndUtc: string | null;
  selectedMethod?: string;
  generatedAtUtc?: string;
  presetId?: ReportPresetId | 'custom';
  sections?: ReportSectionsConfig;
}

const FORMULA_PREFIX_RE = /^[=+\-@\t\r]/;

export function escapeCsvCell(value: string | number | boolean | null | undefined): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'number' || typeof value === 'boolean') {
    return String(value);
  }
  let text = String(value);
  // Neutralize spreadsheet formula injection on untrusted string fields
  if (FORMULA_PREFIX_RE.test(text)) {
    text = `'${text}`;
  }
  if (/[",\r\n]/.test(text)) {
    return `"${text.replace(/"/g, '""')}"`;
  }
  return text;
}

function csvRow(cells: Array<string | number | boolean | null | undefined>): string {
  return cells.map(escapeCsvCell).join(',');
}

export function buildExportFilename(
  log: ParsedJmapLog,
  format: ReportFormat,
  isTimeFiltered: boolean,
  presetId?: ReportPresetId | 'custom'
): string {
  const baseSlug = (log.runId || log.sourceName || 'jmap-telemetry')
    .replace(/\.[^.]+$/, '')
    .replace(/[^a-zA-Z0-9_-]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 48);
  const presetSlug = presetId ? `-${presetId.replace(/_/g, '-')}` : '';
  const scopeSuffix = isTimeFiltered ? '-filtered' : '-full';
  return `mail2mail-jmap-summary${presetSlug}-${baseSlug || 'run'}${scopeSuffix}.${format}`;
}

export function buildTelemetrySummaryCsv(
  log: ParsedJmapLog,
  context: TelemetryExportContext
): string {
  const generatedAt = context.generatedAtUtc ?? new Date().toISOString();
  const windowStart = context.windowStartUtc ?? log.startedAtUtc;
  const windowEnd = context.windowEndUtc ?? log.finishedAtUtc;
  const sections: ReportSectionsConfig = context.sections ?? ALL_REPORT_SECTIONS;
  const presetLabel = context.presetId ?? 'full_telemetry';
  const lines: string[] = [];

  lines.push(csvRow(['SECTION', 'KEY', 'VALUE']));
  lines.push(csvRow(['METADATA', 'report_title', 'mail2mail JMAP Telemetry Analytics Summary']));
  lines.push(csvRow(['METADATA', 'report_preset', presetLabel]));
  lines.push(csvRow(['METADATA', 'generated_at_utc', generatedAt]));
  lines.push(csvRow(['METADATA', 'source_file', log.sourceName]));
  lines.push(csvRow(['METADATA', 'run_id', log.runId]));
  lines.push(csvRow(['METADATA', 'status', log.status]));
  lines.push(csvRow(['METADATA', 'account_id', log.accountId ?? '']));
  lines.push(csvRow(['METADATA', 'target_format', log.targetFormat ?? '']));
  lines.push(csvRow(['METADATA', 'time_filter_active', context.isTimeFiltered]));
  lines.push(csvRow(['METADATA', 'window_start_utc', windowStart ?? '']));
  lines.push(csvRow(['METADATA', 'window_end_utc', windowEnd ?? '']));
  lines.push(csvRow(['METADATA', 'filtered_events', log.events.length]));
  lines.push(csvRow(['METADATA', 'total_events_in_log', context.totalEventsInLog]));
  if (context.selectedMethod && context.selectedMethod !== 'ALL') {
    lines.push(csvRow(['METADATA', 'selected_method_filter', context.selectedMethod]));
  }

  if (sections.includeKpis) {
    lines.push('');
    lines.push(csvRow(['SECTION', 'METRIC', 'VALUE']));
    lines.push(csvRow(['KPI_SUMMARY', 'folders_scanned', log.syncTotals.foldersScanned]));
    lines.push(csvRow(['KPI_SUMMARY', 'messages_queried', log.syncTotals.messagesQueried]));
    lines.push(csvRow(['KPI_SUMMARY', 'messages_fetched', log.syncTotals.messagesFetched]));
    lines.push(csvRow(['KPI_SUMMARY', 'messages_skipped_checkpoint', log.syncTotals.messagesSkipped]));
    lines.push(csvRow(['KPI_SUMMARY', 'checkpoint_skip_rate_pct', log.syncTotals.checkpointSkipRatePct]));
    lines.push(csvRow(['KPI_SUMMARY', 'messages_exported', log.syncTotals.messagesExported]));
    lines.push(csvRow(['KPI_SUMMARY', 'blobs_downloaded', log.syncTotals.blobsDownloaded]));
    lines.push(csvRow(['KPI_SUMMARY', 'blobs_failed', log.syncTotals.blobsFailed]));
    lines.push(csvRow(['KPI_SUMMARY', 'total_request_bytes', log.syncTotals.totalRequestBytes]));
    lines.push(csvRow(['KPI_SUMMARY', 'total_response_bytes', log.syncTotals.totalResponseBytes]));
    lines.push(csvRow(['KPI_SUMMARY', 'window_duration_ms', log.durationMs]));
    lines.push(csvRow(['KPI_SUMMARY', 'overall_progress_pct', log.completionTracking.overallProgressPct]));
    lines.push(csvRow(['KPI_SUMMARY', 'remaining_messages', log.completionTracking.remainingMessages]));
    lines.push(
      csvRow(['KPI_SUMMARY', 'avg_throughput_msg_per_sec', log.completionTracking.avgThroughputMsgPerSec])
    );
    lines.push(
      csvRow([
        'KPI_SUMMARY',
        'estimated_remaining_ms',
        log.completionTracking.estimatedRemainingMs ?? '',
      ])
    );
    lines.push(csvRow(['KPI_SUMMARY', 'api_calls', log.overallApiLatency.count]));
    lines.push(csvRow(['KPI_SUMMARY', 'api_errors', log.overallApiLatency.errorCount]));
    lines.push(csvRow(['KPI_SUMMARY', 'overall_error_rate_pct', log.overallErrorRatePct]));
    lines.push(csvRow(['KPI_SUMMARY', 'api_latency_min_ms', log.overallApiLatency.minMs]));
    lines.push(csvRow(['KPI_SUMMARY', 'api_latency_avg_ms', log.overallApiLatency.avgMs]));
    lines.push(csvRow(['KPI_SUMMARY', 'api_latency_p50_ms', log.overallApiLatency.p50Ms]));
    lines.push(csvRow(['KPI_SUMMARY', 'api_latency_p95_ms', log.overallApiLatency.p95Ms]));
    lines.push(csvRow(['KPI_SUMMARY', 'api_latency_max_ms', log.overallApiLatency.maxMs]));
    lines.push(csvRow(['KPI_SUMMARY', 'reconciliation_error_count', log.reconciliationErrors.length]));
  }

  if (sections.includeFolders) {
    lines.push('');
    lines.push(
      csvRow([
        'FOLDER_BREAKDOWN',
        'mailbox_id',
        'mailbox_name',
        'server_total_emails',
        'queried_total',
        'fetched_total',
        'skipped_total',
        'completion_pct',
        'duration_ms',
        'reconciliation_errors',
      ])
    );
    for (const folder of log.folderSummaries) {
      lines.push(
        csvRow([
          'FOLDER',
          folder.mailboxId,
          folder.mailboxName,
          folder.serverTotalEmails,
          folder.queriedTotal,
          folder.fetchedTotal,
          folder.skippedTotal,
          folder.completionPct,
          folder.durationMs,
          folder.reconciliationErrors,
        ])
      );
    }
  }

  if (sections.includeMethodLatency) {
    lines.push('');
    lines.push(
      csvRow([
        'API_METHOD_LATENCY',
        'method',
        'calls',
        'errors',
        'error_rate_pct',
        'min_ms',
        'avg_ms',
        'p50_ms',
        'p95_ms',
        'max_ms',
      ])
    );
    for (const method of log.methodLatencyStats) {
      lines.push(
        csvRow([
          'METHOD',
          method.method,
          method.count,
          method.errorCount,
          method.errorRatePct,
          method.minMs,
          method.avgMs,
          method.p50Ms,
          method.p95Ms,
          method.maxMs,
        ])
      );
    }
  }

  if (sections.includeHttpStatus) {
    lines.push('');
    lines.push(csvRow(['HTTP_STATUS_DISTRIBUTION', 'http_status', 'count', 'is_error']));
    for (const status of log.httpStatusBreakdown) {
      lines.push(csvRow(['HTTP_STATUS', status.status, status.count, status.isError]));
    }
  }

  if (sections.includeReconciliationErrors) {
    lines.push('');
    lines.push(
      csvRow([
        'RECONCILIATION_ERRORS',
        'line_number',
        'timestamp_utc',
        'level',
        'code',
        'mailbox_name',
        'email_id',
        'expected',
        'actual',
        'message',
      ])
    );
    for (const err of log.reconciliationErrors) {
      lines.push(
        csvRow([
          'RECONCILIATION_ERROR',
          err.lineNumber,
          err.timestampUtc,
          err.level,
          err.code,
          err.mailboxName ?? '',
          err.emailId ?? '',
          err.expected ?? '',
          err.actual ?? '',
          err.message,
        ])
      );
    }
  }

  return `${lines.join('\r\n')}\r\n`;
}

export function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.style.display = 'none';
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function exportTelemetryReport(
  log: ParsedJmapLog,
  context: TelemetryExportContext,
  format: ReportFormat
): Promise<string> {
  const filename = buildExportFilename(log, format, context.isTimeFiltered, context.presetId);
  if (format === 'csv') {
    const csvText = buildTelemetrySummaryCsv(log, context);
    const blob = new Blob([csvText], { type: 'text/csv;charset=utf-8' });
    triggerBlobDownload(blob, filename);
    return filename;
  }

  const { buildTelemetrySummaryPdfBytes } = await import('./jmapPdfExport.ts');
  const pdfBytes = buildTelemetrySummaryPdfBytes(log, context);
  const blob = new Blob([pdfBytes.slice()], { type: 'application/pdf' });
  triggerBlobDownload(blob, filename);
  return filename;
}
