export type BatchTaskStatus = 'running' | 'completed' | 'failed';
export type BatchStatusFilter = 'all' | BatchTaskStatus;

export interface BatchTaskValidation {
  valid: boolean;
  status: string;
  detectedFormat: string | null;
  errorCount: number;
  warningCount: number;
}

export interface BatchMigrationTask {
  id: string;
  name: string;
  source: string;
  target: string;
  targetFormat: string;
  rawStatus: string;
  status: BatchTaskStatus;
  durationSec: number | null;
  messagesProcessed: number | null;
  messagesTotal: number | null;
  progressPct: number | null;
  etaSec: number | null;
  dependsOn: string[];
  error: string | null;
  reason: string | null;
  exitCode: number | null;
  startedAtUtc: string | null;
  finishedAtUtc: string | null;
  validation: BatchTaskValidation | null;
}

export interface ParsedBatchQueue {
  name: string;
  sourceName: string;
  manifest: string | null;
  status: string;
  concurrency: number;
  onError: string;
  durationSec: number | null;
  initialEtaSec: number | null;
  calibrationFactor: number | null;
  tasks: BatchMigrationTask[];
}

function toOptionalFiniteNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (typeof value === 'string' && value.trim() !== '') {
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

function toOptionalString(value: unknown): string | null {
  return typeof value === 'string' && value.trim().length > 0 ? value.trim() : null;
}

export function classifyBatchTaskStatus(rawStatus: unknown): BatchTaskStatus {
  const norm = typeof rawStatus === 'string' ? rawStatus.trim().toLowerCase() : '';
  if (
    norm === 'succeeded' ||
    norm === 'completed' ||
    norm === 'done' ||
    norm === 'success' ||
    norm === 'skipped_completed'
  ) {
    return 'completed';
  }
  if (
    norm === 'failed' ||
    norm === 'error' ||
    norm === 'aborted' ||
    norm === 'interrupted' ||
    norm === 'timeout'
  ) {
    return 'failed';
  }
  return 'running';
}

function inferTargetFormat(target: string, explicit: unknown): string {
  if (typeof explicit === 'string' && explicit.trim()) {
    return explicit.trim().toLowerCase();
  }
  const low = target.toLowerCase();
  if (low.endsWith('.pst')) return 'pst';
  if (low.endsWith('.mbox') || low.endsWith('.mbox.gz') || low.endsWith('.mbox.bz2') || low.endsWith('.mbox.xz')) {
    return 'mbox';
  }
  return 'eml';
}

export function parseBatchQueueJson(rawJson: string, sourceName = 'batch_queue.json'): ParsedBatchQueue {
  let parsed: unknown;
  try {
    parsed = JSON.parse(rawJson);
  } catch {
    return {
      name: sourceName,
      sourceName,
      manifest: null,
      status: 'invalid',
      concurrency: 1,
      onError: 'continue',
      durationSec: null,
      initialEtaSec: null,
      calibrationFactor: null,
      tasks: [],
    };
  }

  const root: Record<string, unknown> = Array.isArray(parsed)
    ? { jobs: parsed }
    : parsed && typeof parsed === 'object'
      ? (parsed as Record<string, unknown>)
      : {};

  const rawJobs = Array.isArray(root.jobs) ? root.jobs : [];
  const tasks: BatchMigrationTask[] = [];

  for (let i = 0; i < rawJobs.length; i += 1) {
    const entry = rawJobs[i];
    if (!entry || typeof entry !== 'object') continue;
    const obj = entry as Record<string, unknown>;

    const id = toOptionalString(obj.id) ?? `job-${String(i + 1).padStart(3, '0')}`;
    const name = toOptionalString(obj.name) ?? id;
    const source = toOptionalString(obj.source) ?? toOptionalString(obj.src) ?? '—';
    const target =
      toOptionalString(obj.target) ??
      toOptionalString(obj.destination) ??
      toOptionalString(obj.out) ??
      '—';
    const targetFormat = inferTargetFormat(target, obj.target_format ?? obj.format);

    const rawStatus = toOptionalString(obj.status) ?? 'running';
    const status = classifyBatchTaskStatus(rawStatus);
    const durationSec = toOptionalFiniteNumber(obj.duration_sec);
    const messagesProcessed = toOptionalFiniteNumber(obj.messages_processed);
    const messagesTotal = toOptionalFiniteNumber(obj.messages_total);

    let progressPct: number | null = null;
    if (status === 'completed') {
      progressPct = 100;
    } else if (messagesProcessed !== null && messagesTotal !== null && messagesTotal > 0) {
      progressPct = Math.min(100, Math.max(0, Math.round((messagesProcessed / messagesTotal) * 1000) / 10));
    }

    const etaSec = status === 'running' ? toOptionalFiniteNumber(obj.eta_sec) : 0;
    const rawDeps = obj.depends_on;
    const dependsOn: string[] = Array.isArray(rawDeps)
      ? rawDeps.filter((d): d is string => typeof d === 'string' && d.trim().length > 0)
      : typeof rawDeps === 'string' && rawDeps.trim()
        ? [rawDeps.trim()]
        : [];

    let validation: BatchTaskValidation | null = null;
    if (obj.validation && typeof obj.validation === 'object') {
      const v = obj.validation as Record<string, unknown>;
      validation = {
        valid: Boolean(v.valid),
        status: toOptionalString(v.status) ?? (v.valid ? 'PASS' : 'FAIL'),
        detectedFormat: toOptionalString(v.detected_format),
        errorCount: toOptionalFiniteNumber(v.error_count) ?? 0,
        warningCount: toOptionalFiniteNumber(v.warning_count) ?? 0,
      };
    }

    tasks.push({
      id,
      name,
      source,
      target,
      targetFormat,
      rawStatus,
      status,
      durationSec,
      messagesProcessed,
      messagesTotal,
      progressPct,
      etaSec,
      dependsOn,
      error: toOptionalString(obj.error),
      reason: toOptionalString(obj.reason),
      exitCode: toOptionalFiniteNumber(obj.exit_code),
      startedAtUtc: toOptionalString(obj.started_at_utc),
      finishedAtUtc: toOptionalString(obj.finished_at_utc),
      validation,
    });
  }

  const pe =
    root.predictive_eta && typeof root.predictive_eta === 'object'
      ? (root.predictive_eta as Record<string, unknown>)
      : null;

  return {
    name: toOptionalString(root.name) ?? sourceName,
    sourceName,
    manifest: toOptionalString(root.manifest),
    status: toOptionalString(root.status) ?? (tasks.some((t) => t.status === 'running') ? 'running' : 'completed'),
    concurrency: Math.max(1, Math.floor(toOptionalFiniteNumber(root.concurrency) ?? 1)),
    onError: toOptionalString(root.on_error) ?? 'continue',
    durationSec: toOptionalFiniteNumber(root.duration_sec),
    initialEtaSec: pe ? toOptionalFiniteNumber(pe.initial_eta_sec) : null,
    calibrationFactor: pe ? toOptionalFiniteNumber(pe.final_calibration_factor) : null,
    tasks,
  };
}

export function countBatchTasksByStatus(
  tasks: BatchMigrationTask[]
): Record<BatchStatusFilter, number> {
  const counts: Record<BatchStatusFilter, number> = {
    all: tasks.length,
    running: 0,
    completed: 0,
    failed: 0,
  };
  for (const task of tasks) {
    counts[task.status] += 1;
  }
  return counts;
}

export function filterBatchTasksByStatus(
  tasks: BatchMigrationTask[],
  filter: BatchStatusFilter
): BatchMigrationTask[] {
  if (filter === 'all') return tasks;
  return tasks.filter((task) => task.status === filter);
}

export function formatBatchDuration(sec: number | null): string {
  if (sec === null || !Number.isFinite(sec) || sec < 0) return '—';
  if (sec < 60) return `${sec.toFixed(1)}s`;
  const mins = Math.floor(sec / 60);
  const rem = Math.round(sec % 60);
  return `${mins}m ${String(rem).padStart(2, '0')}s`;
}
