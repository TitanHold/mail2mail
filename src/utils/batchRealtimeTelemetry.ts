import type {
  BatchMigrationTask,
  BatchStatusFilter,
  BatchTaskStatus,
  ParsedBatchQueue,
} from './batchQueueParser';

export interface BatchTaskSeriesMeta {
  taskId: string;
  name: string;
  shortName: string;
  targetFormat: string;
  status: BatchTaskStatus;
  color: string;
  etaKey: string;
  throughputKey: string;
  currentEtaSec: number | null;
  currentThroughputMsgPerSec: number;
  avgThroughputMsgPerSec: number;
  peakThroughputMsgPerSec: number;
  progressPct: number;
  messagesProcessed: number;
  messagesTotal: number;
}

export interface BatchChartPoint {
  tick: number;
  elapsedSec: number;
  timeLabel: string;
  aggregateEtaSec: number;
  aggregateThroughputMsgPerSec: number;
  [seriesKey: string]: number | string | null;
}

export interface BatchRealtimeState {
  queueName: string;
  concurrency: number;
  tasks: BatchMigrationTask[];
  history: BatchChartPoint[];
  seriesMeta: BatchTaskSeriesMeta[];
  tickCount: number;
  elapsedLiveSec: number;
  aggregateEtaSec: number;
  aggregateThroughputMsgPerSec: number;
  hasActiveTasks: boolean;
}

const TASK_SERIES_PALETTE = [
  '#2563EB', // Cobalt Blue
  '#0D9488', // Deep Teal
  '#D97706', // Amber
  '#7C3AED', // Muted Violet
  '#0284C7', // Cerulean
  '#059669', // Emerald
  '#C026D3', // Plum
  '#475569', // Slate
];

const FAILED_TASK_COLOR = '#DC2626';
const MAX_HISTORY_POINTS = 40;
const SEED_POINT_COUNT = 10;
const SEED_STEP_SEC = 3;

export function makeEtaKey(taskId: string): string {
  return `eta__${taskId}`;
}

export function makeThroughputKey(taskId: string): string {
  return `tp__${taskId}`;
}

function hashString(input: string): number {
  let h = 2166136261;
  for (let i = 0; i < input.length; i += 1) {
    h ^= input.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return Math.abs(h >>> 0);
}

function round1(value: number): number {
  return Math.round(value * 10) / 10;
}

function shortenTaskName(name: string, id: string): string {
  const candidate = name.trim() || id;
  if (candidate.length <= 24) return candidate;
  return `${candidate.slice(0, 21).trimEnd()}…`;
}

function defaultFormatThroughput(format: string): number {
  const f = format.toLowerCase();
  if (f === 'pst') return 16.5;
  if (f === 'mbox') return 28.0;
  return 44.0;
}

function defaultTaskTotalMessages(task: BatchMigrationTask): number {
  if (task.messagesTotal !== null && task.messagesTotal > 0) {
    return task.messagesTotal;
  }
  if (task.messagesProcessed !== null && task.messagesProcessed > 0) {
    return task.status === 'completed' ? task.messagesProcessed : Math.round(task.messagesProcessed * 1.5);
  }
  const h = hashString(task.id);
  return 320 + (h % 5) * 140;
}

export function estimateTaskBaselineThroughput(task: BatchMigrationTask): number {
  if (
    task.messagesProcessed !== null &&
    task.messagesProcessed > 0 &&
    task.durationSec !== null &&
    task.durationSec > 0
  ) {
    return round1(task.messagesProcessed / task.durationSec);
  }
  if (
    task.status === 'running' &&
    task.etaSec !== null &&
    task.etaSec > 0 &&
    task.messagesTotal !== null &&
    task.messagesTotal > 0
  ) {
    const remaining = Math.max(1, task.messagesTotal - (task.messagesProcessed ?? 0));
    return round1(remaining / task.etaSec);
  }
  if (task.status === 'failed' && (task.messagesProcessed ?? 0) === 0) {
    return 0;
  }
  return defaultFormatThroughput(task.targetFormat);
}

/**
 * Deterministic throughput wave simulating realistic I/O and MIME parsing variance (±8%)
 * without using Math.random(), keeping charts and unit tests 100% reproducible.
 */
function deterministicWaveFactor(taskId: string, stepIndex: number): number {
  const phase = (hashString(taskId) % 360) * (Math.PI / 180);
  const primary = Math.sin(stepIndex * 0.55 + phase) * 0.065;
  const secondary = Math.cos(stepIndex * 0.27 + phase * 1.7) * 0.03;
  return Math.max(0.75, 1 + primary + secondary);
}

export function formatElapsedTimeLabel(offsetSec: number): string {
  const sign = offsetSec < 0 ? '-' : '+';
  const abs = Math.round(Math.abs(offsetSec));
  const mins = Math.floor(abs / 60);
  const secs = abs % 60;
  if (offsetSec === 0) return '0:00';
  return `${sign}${mins}:${String(secs).padStart(2, '0')}`;
}

export function computeAggregateQueueEtaSec(
  tasks: BatchMigrationTask[],
  concurrency: number
): number {
  const activeEtas = tasks
    .filter((t) => t.status === 'running')
    .map((t) => (t.etaSec !== null && Number.isFinite(t.etaSec) ? Math.max(0, t.etaSec) : 0));

  if (activeEtas.length === 0) return 0;

  const workers = Math.max(1, concurrency);
  if (activeEtas.length <= workers) {
    return round1(Math.max(...activeEtas));
  }
  const sum = activeEtas.reduce((acc, v) => acc + v, 0);
  return round1(Math.max(Math.max(...activeEtas), sum / workers));
}

function hydrateTaskForRealtime(task: BatchMigrationTask): BatchMigrationTask {
  const total = defaultTaskTotalMessages(task);
  if (task.status === 'completed') {
    const processed = task.messagesProcessed ?? total;
    return {
      ...task,
      messagesProcessed: processed,
      messagesTotal: Math.max(total, processed),
      progressPct: 100,
      etaSec: 0,
    };
  }
  if (task.status === 'failed') {
    const processed = task.messagesProcessed ?? 0;
    const pct = total > 0 ? round1(Math.min(100, (processed / total) * 100)) : 0;
    return {
      ...task,
      messagesProcessed: processed,
      messagesTotal: total,
      progressPct: task.progressPct ?? pct,
      etaSec: 0,
    };
  }

  // Running / queued task
  const processed = task.messagesProcessed ?? 0;
  const remaining = Math.max(0, total - processed);
  const baselineRate = Math.max(1, estimateTaskBaselineThroughput(task));
  const etaSec =
    task.etaSec !== null && task.etaSec > 0
      ? round1(task.etaSec)
      : round1(remaining / baselineRate);
  const pct = total > 0 ? round1(Math.min(100, (processed / total) * 100)) : 0;

  return {
    ...task,
    messagesProcessed: processed,
    messagesTotal: total,
    durationSec: task.durationSec ?? 0,
    progressPct: task.progressPct ?? pct,
    etaSec,
  };
}

function buildSeriesMeta(
  tasks: BatchMigrationTask[],
  history: BatchChartPoint[]
): BatchTaskSeriesMeta[] {
  const latest = history[history.length - 1];
  let paletteIdx = 0;

  return tasks.map((task) => {
    const etaKey = makeEtaKey(task.id);
    const throughputKey = makeThroughputKey(task.id);
    const color =
      task.status === 'failed'
        ? FAILED_TASK_COLOR
        : TASK_SERIES_PALETTE[paletteIdx++ % TASK_SERIES_PALETTE.length];

    const tpSamples: number[] = [];
    for (const pt of history) {
      const val = pt[throughputKey];
      if (typeof val === 'number' && Number.isFinite(val) && val > 0) {
        tpSamples.push(val);
      }
    }

    const latestTpRaw = latest ? latest[throughputKey] : 0;
    const currentThroughput =
      typeof latestTpRaw === 'number' && Number.isFinite(latestTpRaw)
        ? round1(latestTpRaw)
        : 0;
    const avgThroughput =
      tpSamples.length > 0
        ? round1(tpSamples.reduce((a, b) => a + b, 0) / tpSamples.length)
        : estimateTaskBaselineThroughput(task);
    const peakThroughput =
      tpSamples.length > 0 ? round1(Math.max(...tpSamples)) : avgThroughput;

    const total = task.messagesTotal ?? 0;
    const processed = task.messagesProcessed ?? 0;
    const pct =
      task.progressPct !== null
        ? task.progressPct
        : total > 0
          ? round1((processed / total) * 100)
          : 0;

    return {
      taskId: task.id,
      name: task.name,
      shortName: shortenTaskName(task.name, task.id),
      targetFormat: task.targetFormat,
      status: task.status,
      color,
      etaKey,
      throughputKey,
      currentEtaSec: task.status === 'running' ? task.etaSec ?? 0 : 0,
      currentThroughputMsgPerSec: currentThroughput,
      avgThroughputMsgPerSec: avgThroughput,
      peakThroughputMsgPerSec: peakThroughput,
      progressPct: pct,
      messagesProcessed: processed,
      messagesTotal: total,
    };
  });
}

export function createInitialBatchRealtimeState(
  queue: ParsedBatchQueue
): BatchRealtimeState {
  const tasks = queue.tasks.map(hydrateTaskForRealtime);
  const concurrency = Math.max(1, queue.concurrency);
  const history: BatchChartPoint[] = [];

  for (let i = 0; i < SEED_POINT_COUNT; i += 1) {
    const stepsBeforeNow = SEED_POINT_COUNT - 1 - i;
    const offsetSec = -stepsBeforeNow * SEED_STEP_SEC;
    const point: BatchChartPoint = {
      tick: i,
      elapsedSec: offsetSec,
      timeLabel: formatElapsedTimeLabel(offsetSec),
      aggregateEtaSec: 0,
      aggregateThroughputMsgPerSec: 0,
    };

    const runningEtasAtPoint: number[] = [];
    let aggThroughput = 0;

    for (const task of tasks) {
      const etaKey = makeEtaKey(task.id);
      const tpKey = makeThroughputKey(task.id);
      const baseRate = estimateTaskBaselineThroughput(task);
      const wave = deterministicWaveFactor(task.id, i);

      if (task.status === 'running') {
        const currentEta = task.etaSec ?? 0;
        const pastEta = round1(currentEta + stepsBeforeNow * SEED_STEP_SEC);
        const tp = round1(baseRate * wave);
        point[etaKey] = pastEta;
        point[tpKey] = tp;
        runningEtasAtPoint.push(pastEta);
        aggThroughput += tp;
      } else if (task.status === 'completed') {
        // Show historical throughput across early lead-in window and taper to 0 once done
        const activeUntilIndex = Math.max(
          2,
          Math.min(SEED_POINT_COUNT - 2, Math.round((task.durationSec ?? 10) / 3))
        );
        const tp = i <= activeUntilIndex ? round1(baseRate * wave) : 0;
        point[etaKey] = 0;
        point[tpKey] = tp;
        aggThroughput += tp;
      } else {
        // Failed task: ran briefly if it processed messages, then dropped to 0 on error
        const processed = task.messagesProcessed ?? 0;
        const failedAtIndex = Math.max(1, Math.min(SEED_POINT_COUNT - 3, Math.round((task.durationSec ?? 6) / 3)));
        const tp = processed > 0 && i < failedAtIndex ? round1(baseRate * wave) : 0;
        point[etaKey] = null;
        point[tpKey] = tp;
        aggThroughput += tp;
      }
    }

    if (runningEtasAtPoint.length === 0) {
      point.aggregateEtaSec = 0;
    } else if (runningEtasAtPoint.length <= concurrency) {
      point.aggregateEtaSec = round1(Math.max(...runningEtasAtPoint));
    } else {
      const sum = runningEtasAtPoint.reduce((a, b) => a + b, 0);
      point.aggregateEtaSec = round1(Math.max(Math.max(...runningEtasAtPoint), sum / concurrency));
    }
    point.aggregateThroughputMsgPerSec = round1(aggThroughput);

    history.push(point);
  }

  const seriesMeta = buildSeriesMeta(tasks, history);
  const latest = history[history.length - 1];
  const hasActiveTasks = tasks.some((t) => t.status === 'running');

  return {
    queueName: queue.name,
    concurrency,
    tasks,
    history,
    seriesMeta,
    tickCount: SEED_POINT_COUNT - 1,
    elapsedLiveSec: 0,
    aggregateEtaSec: latest ? latest.aggregateEtaSec : 0,
    aggregateThroughputMsgPerSec: latest ? latest.aggregateThroughputMsgPerSec : 0,
    hasActiveTasks,
  };
}

export function advanceBatchRealtimeState(
  state: BatchRealtimeState,
  deltaSec = 1
): BatchRealtimeState {
  if (!state.hasActiveTasks || deltaSec <= 0) {
    return state;
  }

  const nextTick = state.tickCount + 1;
  const nextElapsedLiveSec = round1(state.elapsedLiveSec + deltaSec);

  const nextPoint: BatchChartPoint = {
    tick: nextTick,
    elapsedSec: nextElapsedLiveSec,
    timeLabel: formatElapsedTimeLabel(nextElapsedLiveSec),
    aggregateEtaSec: 0,
    aggregateThroughputMsgPerSec: 0,
  };

  let aggThroughput = 0;

  const nextTasks: BatchMigrationTask[] = state.tasks.map((task) => {
    const etaKey = makeEtaKey(task.id);
    const tpKey = makeThroughputKey(task.id);

    if (task.status !== 'running') {
      nextPoint[etaKey] = task.status === 'completed' ? 0 : null;
      nextPoint[tpKey] = 0;
      return task;
    }

    const total = Math.max(1, task.messagesTotal ?? defaultTaskTotalMessages(task));
    const currentProcessed = task.messagesProcessed ?? 0;
    const remainingBefore = Math.max(0, total - currentProcessed);
    const currentEta = Math.max(0, task.etaSec ?? 0);

    // Derive target rate from remaining messages & ETA so countdown aligns tightly with throughput
    const impliedRate =
      currentEta > 0.25 && remainingBefore > 0
        ? remainingBefore / currentEta
        : estimateTaskBaselineThroughput(task);
    const wave = deterministicWaveFactor(task.id, nextTick);
    const instantaneousRate = round1(Math.max(0.5, impliedRate * wave));

    const msgsDelta = instantaneousRate * deltaSec;
    const nextProcessed = Math.min(total, Math.round(currentProcessed + msgsDelta));
    const remainingAfter = Math.max(0, total - nextProcessed);
    const nextDurationSec = round1((task.durationSec ?? 0) + deltaSec);

    if (remainingAfter <= 0 || currentEta <= deltaSec) {
      nextPoint[etaKey] = 0;
      nextPoint[tpKey] = instantaneousRate;
      aggThroughput += instantaneousRate;
      return {
        ...task,
        status: 'completed',
        rawStatus: 'succeeded',
        messagesProcessed: total,
        messagesTotal: total,
        progressPct: 100,
        durationSec: nextDurationSec,
        etaSec: 0,
        exitCode: 0,
      };
    }

    const nextEtaSec = round1(Math.max(0.1, remainingAfter / Math.max(0.5, impliedRate)));
    const nextPct = round1(Math.min(99.9, (nextProcessed / total) * 100));

    nextPoint[etaKey] = nextEtaSec;
    nextPoint[tpKey] = instantaneousRate;
    aggThroughput += instantaneousRate;

    return {
      ...task,
      messagesProcessed: nextProcessed,
      messagesTotal: total,
      progressPct: nextPct,
      durationSec: nextDurationSec,
      etaSec: nextEtaSec,
    };
  });

  const nextAggregateEta = computeAggregateQueueEtaSec(nextTasks, state.concurrency);
  nextPoint.aggregateEtaSec = nextAggregateEta;
  nextPoint.aggregateThroughputMsgPerSec = round1(aggThroughput);

  const nextHistory = [...state.history, nextPoint].slice(-MAX_HISTORY_POINTS);
  const nextSeriesMeta = buildSeriesMeta(nextTasks, nextHistory);
  const hasActiveTasks = nextTasks.some((t) => t.status === 'running');

  return {
    ...state,
    tasks: nextTasks,
    history: nextHistory,
    seriesMeta: nextSeriesMeta,
    tickCount: nextTick,
    elapsedLiveSec: nextElapsedLiveSec,
    aggregateEtaSec: nextAggregateEta,
    aggregateThroughputMsgPerSec: nextPoint.aggregateThroughputMsgPerSec,
    hasActiveTasks,
  };
}

export function filterBatchSeriesByStatus(
  seriesMeta: BatchTaskSeriesMeta[],
  statusFilter: BatchStatusFilter
): BatchTaskSeriesMeta[] {
  if (statusFilter === 'all') return seriesMeta;
  return seriesMeta.filter((s) => s.status === statusFilter);
}
