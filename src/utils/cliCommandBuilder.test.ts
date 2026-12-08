import test from 'node:test';
import assert from 'node:assert/strict';
import type { BatchMigrationTask } from './batchQueueParser';
import { parseJmapJsonl } from './jmapLogParser';
import {
  buildBatchTaskCliCommands,
  buildJmapLogCliCommands,
  shellQuote,
} from './cliCommandBuilder';

test('shellQuote leaves clean tokens unquoted and safely quotes spaces or quotes', () => {
  assert.equal(shellQuote('logs/jmap_sync.jsonl'), 'logs/jmap_sync.jsonl');
  assert.equal(shellQuote("My Mail/Bob's Archive.mbox"), "'My Mail/Bob'\\''s Archive.mbox'");
  assert.equal(shellQuote('line1\nline2'), "'line1 line2'");
});

test('buildBatchTaskCliCommands builds resume, validate, and inspect commands for failed tasks', () => {
  const failedTask: BatchMigrationTask = {
    id: 'legal_hold_2025',
    name: 'Legal Hold 2025',
    source: './archives/Legal Hold.mbox',
    target: './out/Legal Hold.mbox.gz',
    targetFormat: 'mbox',
    status: 'failed',
    rawStatus: 'failed',
    exitCode: 1,
    startedAtUtc: '2026-12-08T14:00:00Z',
    finishedAtUtc: '2026-12-08T14:00:04Z',
    durationSec: 4.5,
    etaSec: null,
    progressPct: 35,
    messagesProcessed: 35,
    messagesTotal: 100,
    dependsOn: [],
    error: 'Disk full',
    reason: null,
    validation: null,
  };

  const cmds = buildBatchTaskCliCommands(failedTask, 'manifests/q4 batch.json');
  assert.equal(cmds.length, 3);
  assert.equal(
    cmds[0].command,
    "mail2mail batch 'manifests/q4 batch.json' --only legal_hold_2025 --resume"
  );
  assert.equal(
    cmds[1].command,
    "mail2mail validate './out/Legal Hold.mbox.gz' --source './archives/Legal Hold.mbox'"
  );
  assert.equal(cmds[2].command, "mail2mail inspect './archives/Legal Hold.mbox'");
});

test('buildJmapLogCliCommands uses verified --log-file flag and includes error export on failures', () => {
  const raw = [
    JSON.stringify({
      timestamp_utc: '2026-12-08T14:00:00.000Z',
      run_id: 'jmap-err-1',
      level: 'INFO',
      event: 'sync_start',
      target_format: 'mbox',
    }),
    JSON.stringify({
      timestamp_utc: '2026-12-08T14:00:02.000Z',
      run_id: 'jmap-err-1',
      level: 'ERROR',
      event: 'reconciliation_error',
      code: 'COUNT_MISMATCH',
      message: 'Missing 2 messages',
    }),
  ].join('\n');

  const log = parseJmapJsonl(raw, 'sample_sync.jsonl');
  const cmds = buildJmapLogCliCommands(log, 'logs/sample_sync.jsonl');
  assert.ok(cmds.some((c) => c.command === 'mail2mail jmap export logs/sample_sync.jsonl logs/sample_sync.csv'));
  assert.ok(cmds.some((c) => c.command.includes('--level ERROR')));
  assert.ok(cmds.some((c) => c.command.includes('--log-file logs/sample_sync.jsonl')));
  assert.ok(cmds.every((c) => !c.command.includes('--jmap-log-file')));
});
