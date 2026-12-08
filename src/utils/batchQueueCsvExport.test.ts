import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {
  filterBatchTasksByStatus,
  parseBatchQueueJson,
  type BatchMigrationTask,
  type ParsedBatchQueue,
} from './batchQueueParser.ts';
import {
  BATCH_QUEUE_CSV_COLUMNS,
  buildBatchQueueCsv,
  buildBatchQueueCsvFilename,
} from './batchQueueCsvExport.ts';

describe('Batch queue CSV export', () => {
  it('matches the 28-column mail2batch export header schema and exports real sample queue rows', () => {
    const samplePath = path.resolve(
      process.cwd(),
      'samples/batch/sample_batch_queue_report.json'
    );
    const parsed = parseBatchQueueJson(
      fs.readFileSync(samplePath, 'utf-8'),
      'sample_batch_queue_report.json'
    );

    const csv = buildBatchQueueCsv(parsed, parsed.tasks);
    const lines = csv.trimEnd().split('\r\n');

    assert.equal(lines[0], BATCH_QUEUE_CSV_COLUMNS.join(','));
    assert.equal(BATCH_QUEUE_CSV_COLUMNS.length, 28);
    assert.equal(lines.length, parsed.tasks.length + 1);

    const failedOnly = filterBatchTasksByStatus(parsed.tasks, 'failed');
    const failedCsv = buildBatchQueueCsv(parsed, failedOnly);
    const failedLines = failedCsv.trimEnd().split('\r\n');
    assert.equal(failedLines.length, failedOnly.length + 1);
  });

  it('neutralizes spreadsheet formula prefixes and escapes commas/quotes', () => {
    const queue: ParsedBatchQueue = {
      name: '=HYPERLINK("http://evil")',
      sourceName: 'custom.json',
      manifest: null,
      status: 'running',
      concurrency: 2,
      onError: 'continue',
      durationSec: null,
      initialEtaSec: 45,
      calibrationFactor: 1.0,
      tasks: [],
    };
    const task: BatchMigrationTask = {
      id: 'job-1',
      name: '+SUM(A1:A5)',
      source: 'inbox,archive.mbox',
      target: 'out/"quoted".eml',
      targetFormat: 'eml',
      rawStatus: 'failed',
      status: 'failed',
      durationSec: 12.345,
      messagesProcessed: 50,
      messagesTotal: 100,
      progressPct: 50,
      etaSec: 0,
      dependsOn: ['job-0'],
      error: '@CMD|calc',
      reason: null,
      exitCode: 1,
      startedAtUtc: '2026-12-08T10:00:00Z',
      finishedAtUtc: '2026-12-08T10:00:12Z',
      validation: {
        valid: false,
        status: 'FAIL',
        detectedFormat: 'eml',
        errorCount: 2,
        warningCount: 1,
      },
    };

    const csv = buildBatchQueueCsv(queue, [task]);
    assert.ok(csv.includes(`"'=HYPERLINK(""http://evil"")"`));
    assert.ok(csv.includes("'+SUM(A1:A5)"));
    assert.ok(csv.includes('"inbox,archive.mbox"'));
    assert.ok(csv.includes('"out/""quoted"".eml"'));
    assert.ok(csv.includes("'@CMD|calc"));
  });

  it('generates clean deterministic filenames scoped by active status filter', () => {
    const queue: ParsedBatchQueue = {
      name: 'Q4 Enterprise Migration / EMEA',
      sourceName: 'q4.json',
      manifest: null,
      status: 'running',
      concurrency: 4,
      onError: 'continue',
      durationSec: null,
      initialEtaSec: null,
      calibrationFactor: null,
      tasks: [],
    };
    assert.equal(
      buildBatchQueueCsvFilename(queue, 'all'),
      'mail2mail-batch-queue-q4-enterprise-migration-emea-all.csv'
    );
    assert.equal(
      buildBatchQueueCsvFilename(queue, 'failed'),
      'mail2mail-batch-queue-q4-enterprise-migration-emea-failed.csv'
    );
  });
});
