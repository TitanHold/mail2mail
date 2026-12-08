import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {
  classifyBatchTaskStatus,
  countBatchTasksByStatus,
  filterBatchTasksByStatus,
  formatBatchDuration,
  parseBatchQueueJson,
} from './batchQueueParser.ts';

describe('batch conversion queue parsing and status filtering', () => {
  it('classifies raw batch job statuses into running, completed, and failed buckets', () => {
    assert.equal(classifyBatchTaskStatus('running'), 'running');
    assert.equal(classifyBatchTaskStatus('in_progress'), 'running');
    assert.equal(classifyBatchTaskStatus('queued'), 'running');
    assert.equal(classifyBatchTaskStatus('succeeded'), 'completed');
    assert.equal(classifyBatchTaskStatus('completed'), 'completed');
    assert.equal(classifyBatchTaskStatus('skipped_completed'), 'completed');
    assert.equal(classifyBatchTaskStatus('failed'), 'failed');
    assert.equal(classifyBatchTaskStatus('aborted'), 'failed');
    assert.equal(classifyBatchTaskStatus('interrupted'), 'failed');
  });

  it('parses the bundled batch queue report and isolates running, completed, and failed tasks', () => {
    const filePath = path.resolve(process.cwd(), 'samples/batch/sample_batch_queue_report.json');
    const queue = parseBatchQueueJson(fs.readFileSync(filePath, 'utf-8'), 'sample_batch_queue_report.json');

    assert.equal(queue.name, 'Q4 Multi-Mailbox Enterprise Migration');
    assert.equal(queue.concurrency, 2);
    assert.equal(queue.tasks.length, 8);

    const counts = countBatchTasksByStatus(queue.tasks);
    assert.deepEqual(counts, {
      all: 8,
      running: 2,
      completed: 4,
      failed: 2,
    });

    const running = filterBatchTasksByStatus(queue.tasks, 'running');
    assert.deepEqual(
      running.map((t) => t.id),
      ['legal-hold-pst', 'finance-maildir-mbox']
    );
    assert.ok(running.every((t) => t.etaSec !== null && t.etaSec > 0));

    const completed = filterBatchTasksByStatus(queue.tasks, 'completed');
    assert.equal(completed.length, 4);
    assert.ok(completed.every((t) => t.progressPct === 100));

    const failed = filterBatchTasksByStatus(queue.tasks, 'failed');
    assert.deepEqual(
      failed.map((t) => t.id),
      ['legacy-olm-to-mbox', 'pst-corrupt-import']
    );
    assert.ok(failed.every((t) => Boolean(t.error)));

    const all = filterBatchTasksByStatus(queue.tasks, 'all');
    assert.equal(all.length, 8);
  });

  it('parses manifest-only batch files and handles invalid JSON safely', () => {
    const manifestPath = path.resolve(process.cwd(), 'samples/batch/sample_batch_manifest.json');
    const manifestQueue = parseBatchQueueJson(
      fs.readFileSync(manifestPath, 'utf-8'),
      'sample_batch_manifest.json'
    );
    assert.equal(manifestQueue.tasks.length, 3);
    assert.deepEqual(countBatchTasksByStatus(manifestQueue.tasks), {
      all: 3,
      running: 3,
      completed: 0,
      failed: 0,
    });

    const broken = parseBatchQueueJson('{not valid json', 'broken.json');
    assert.equal(broken.tasks.length, 0);
    assert.equal(broken.status, 'invalid');
    assert.equal(formatBatchDuration(84.6), '1m 25s');
    assert.equal(formatBatchDuration(12.34), '12.3s');
    assert.equal(formatBatchDuration(null), '—');
  });
});
