import type {
  BatchMigrationTask,
  BatchStatusFilter,
  ParsedBatchQueue,
} from './batchQueueParser.ts';
import { escapeCsvCell, triggerBlobDownload } from './jmapReportExport.ts';

/**
 * Matches mail_csv_export.py BATCH_QUEUE_CSV_COLUMNS for 1:1 parity
 * between `mail2batch export` CLI output and browser CSV downloads.
 */
export const BATCH_QUEUE_CSV_COLUMNS = [
  'index',
  'queue_name',
  'queue_status',
  'concurrency',
  'job_id',
  'job_name',
  'target_format',
  'source',
  'target',
  'status',
  'raw_status',
  'enabled',
  'depends_on',
  'messages_processed',
  'messages_total',
  'progress_pct',
  'duration_sec',
  'eta_sec',
  'exit_code',
  'dry_run',
  'started_at_utc',
  'finished_at_utc',
  'validation_valid',
  'validation_status',
  'validation_errors',
  'validation_warnings',
  'reason',
  'error',
] as const;

function csvRow(cells: Array<string | number | boolean | null | undefined>): string {
  return cells.map(escapeCsvCell).join(',');
}

export function buildBatchQueueCsvFilename(
  queue: ParsedBatchQueue,
  statusFilter: BatchStatusFilter
): string {
  const baseSlug = (queue.name || queue.sourceName || 'batch-queue')
    .replace(/\.[^.]+$/, '')
    .replace(/[^a-zA-Z0-9_-]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .toLowerCase()
    .slice(0, 48);
  const scopeSlug = statusFilter === 'all' ? 'all' : statusFilter;
  return `mail2mail-batch-queue-${baseSlug || 'queue'}-${scopeSlug}.csv`;
}

export function buildBatchQueueCsv(
  queue: ParsedBatchQueue,
  tasks: BatchMigrationTask[]
): string {
  const lines: string[] = [csvRow([...BATCH_QUEUE_CSV_COLUMNS])];

  for (let idx = 0; idx < tasks.length; idx += 1) {
    const task = tasks[idx];
    const progressPct =
      task.progressPct !== null && Number.isFinite(task.progressPct)
        ? Math.round(task.progressPct * 100) / 100
        : '';
    const durationSec =
      task.durationSec !== null && Number.isFinite(task.durationSec)
        ? Math.round(task.durationSec * 100) / 100
        : '';
    const etaSec =
      task.etaSec !== null && Number.isFinite(task.etaSec)
        ? Math.round(task.etaSec * 100) / 100
        : '';

    lines.push(
      csvRow([
        idx + 1,
        queue.name,
        queue.status,
        queue.concurrency,
        task.id,
        task.name,
        task.targetFormat,
        task.source,
        task.target,
        task.status,
        task.rawStatus,
        true,
        task.dependsOn.join('; '),
        task.messagesProcessed ?? '',
        task.messagesTotal ?? '',
        progressPct,
        durationSec,
        etaSec,
        task.exitCode ?? '',
        '',
        task.startedAtUtc ?? '',
        task.finishedAtUtc ?? '',
        task.validation ? task.validation.valid : '',
        task.validation ? task.validation.status : '',
        task.validation ? task.validation.errorCount : '',
        task.validation ? task.validation.warningCount : '',
        task.reason ?? '',
        task.error ?? '',
      ])
    );
  }

  return `${lines.join('\r\n')}\r\n`;
}

export function exportBatchQueueCsv(
  queue: ParsedBatchQueue,
  tasks: BatchMigrationTask[],
  statusFilter: BatchStatusFilter
): string {
  const filename = buildBatchQueueCsvFilename(queue, statusFilter);
  const csvText = buildBatchQueueCsv(queue, tasks);
  const blob = new Blob([csvText], { type: 'text/csv;charset=utf-8' });
  triggerBlobDownload(blob, filename);
  return filename;
}
