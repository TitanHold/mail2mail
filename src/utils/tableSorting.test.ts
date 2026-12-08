import test from 'node:test';
import assert from 'node:assert/strict';
import type { BatchMigrationTask } from './batchQueueParser';
import type { JmapLogEvent } from './jmapLogParser';
import {
  paginateItems,
  sortBatchTasks,
  sortJmapEvents,
  toggleSortDirection,
} from './tableSorting';

const SAMPLE_EVENTS: JmapLogEvent[] = [
  {
    lineNumber: 1,
    timestamp_utc: '2026-12-08T14:00:00.000Z',
    run_id: 'r1',
    level: 'INFO',
    event: 'sync_start',
  },
  {
    lineNumber: 2,
    timestamp_utc: '2026-12-08T14:00:02.000Z',
    run_id: 'r1',
    level: 'ERROR',
    event: 'api_call',
    duration_ms: 420.5,
  },
  {
    lineNumber: 3,
    timestamp_utc: '2026-12-08T14:00:01.000Z',
    run_id: 'r1',
    level: 'WARN',
    event: 'blob_download',
    duration_ms: 95.0,
  },
];

test('sortJmapEvents sorts by duration with missing values always last', () => {
  const desc = sortJmapEvents(SAMPLE_EVENTS, 'duration', 'desc');
  assert.deepEqual(
    desc.map((e) => e.lineNumber),
    [2, 3, 1]
  );

  const asc = sortJmapEvents(SAMPLE_EVENTS, 'duration', 'asc');
  assert.deepEqual(
    asc.map((e) => e.lineNumber),
    [3, 2, 1]
  );
});

test('sortJmapEvents sorts by level severity and timestamp deterministically', () => {
  const byLevelDesc = sortJmapEvents(SAMPLE_EVENTS, 'level', 'desc');
  assert.deepEqual(
    byLevelDesc.map((e) => e.level),
    ['ERROR', 'WARN', 'INFO']
  );

  const byTimeAsc = sortJmapEvents(SAMPLE_EVENTS, 'time', 'asc');
  assert.deepEqual(
    byTimeAsc.map((e) => e.lineNumber),
    [1, 3, 2]
  );
});

test('paginateItems clamps out-of-range pages and supports all mode', () => {
  const items = Array.from({ length: 62 }, (_, i) => i + 1);
  const p1 = paginateItems(items, 1, 25);
  assert.equal(p1.page, 1);
  assert.equal(p1.totalPages, 3);
  assert.equal(p1.startIndex, 1);
  assert.equal(p1.endIndex, 25);
  assert.equal(p1.items.length, 25);

  const clamped = paginateItems(items, 99, 25);
  assert.equal(clamped.page, 3);
  assert.equal(clamped.startIndex, 51);
  assert.equal(clamped.endIndex, 62);
  assert.equal(clamped.items.length, 12);

  const all = paginateItems(items, 2, 'all');
  assert.equal(all.page, 1);
  assert.equal(all.totalPages, 1);
  assert.equal(all.items.length, 62);

  const empty = paginateItems([], 2, 50);
  assert.equal(empty.totalItems, 0);
  assert.equal(empty.startIndex, 0);
  assert.equal(empty.page, 1);
});

test('sortBatchTasks orders by status, progress, and duration', () => {
  const tasks: BatchMigrationTask[] = [
    {
      id: 't1',
      name: 'Beta Archive',
      source: 'b.mbox',
      target: 'b_eml',
      targetFormat: 'eml',
      status: 'completed',
      rawStatus: 'succeeded',
      exitCode: 0,
      startedAtUtc: '2026-12-08T14:00:00Z',
      finishedAtUtc: '2026-12-08T14:00:15Z',
      durationSec: 15.2,
      etaSec: 0,
      progressPct: 100,
      messagesProcessed: 100,
      messagesTotal: 100,
      dependsOn: [],
      error: null,
      reason: null,
      validation: null,
    },
    {
      id: 't2',
      name: 'Alpha Archive',
      source: 'a.mbox',
      target: 'a.pst',
      targetFormat: 'pst',
      status: 'running',
      rawStatus: 'running',
      exitCode: null,
      startedAtUtc: '2026-12-08T14:00:10Z',
      finishedAtUtc: null,
      durationSec: 42.0,
      etaSec: 20,
      progressPct: 60,
      messagesProcessed: 60,
      messagesTotal: 100,
      dependsOn: [],
      error: null,
      reason: null,
      validation: null,
    },
    {
      id: 't3',
      name: 'Gamma Archive',
      source: 'g.mbox',
      target: 'g.mbox.gz',
      targetFormat: 'mbox',
      status: 'failed',
      rawStatus: 'failed',
      exitCode: 1,
      startedAtUtc: '2026-12-08T14:00:05Z',
      finishedAtUtc: '2026-12-08T14:00:08Z',
      durationSec: null,
      etaSec: null,
      progressPct: 12,
      messagesProcessed: 12,
      messagesTotal: 100,
      dependsOn: [],
      error: 'I/O error',
      reason: null,
      validation: null,
    },
  ];

  assert.deepEqual(
    sortBatchTasks(tasks, 'name', 'asc').map((t) => t.id),
    ['t2', 't1', 't3']
  );
  assert.deepEqual(
    sortBatchTasks(tasks, 'status', 'asc').map((t) => t.id),
    ['t2', 't3', 't1']
  );
  assert.deepEqual(
    sortBatchTasks(tasks, 'duration', 'desc').map((t) => t.id),
    ['t2', 't1', 't3']
  );
});

test('toggleSortDirection flips same column and respects default direction on column switch', () => {
  assert.deepEqual(toggleSortDirection('line', 'asc', 'line'), {
    column: 'line',
    direction: 'desc',
  });
  assert.deepEqual(
    toggleSortDirection('line', 'asc', 'duration', (c) => (c === 'duration' ? 'desc' : 'asc')),
    { column: 'duration', direction: 'desc' }
  );
});
