import test from 'node:test';
import assert from 'node:assert/strict';
import { classifyDroppedLocalFile } from './localFileDrop';

test('classifyDroppedLocalFile detects structured JMAP JSONL files', () => {
  const jsonl = [
    JSON.stringify({
      timestamp_utc: '2026-12-08T14:00:00.000Z',
      run_id: 'jmap-drop-1',
      level: 'INFO',
      event: 'sync_start',
      account_id: 'acc-1',
      target_format: 'eml',
    }),
    JSON.stringify({
      timestamp_utc: '2026-12-08T14:00:01.000Z',
      run_id: 'jmap-drop-1',
      level: 'INFO',
      event: 'api_call',
      http_method: 'POST',
      jmap_methods: ['Email/query'],
      http_status: 200,
      duration_ms: 85.4,
      ok: true,
    }),
  ].join('\n');

  const result = classifyDroppedLocalFile('live_sync.jsonl', jsonl);
  assert.equal(result.kind, 'jmap_log');
  if (result.kind === 'jmap_log') {
    assert.equal(result.parsedLog.events.length, 2);
    assert.equal(result.parsedLog.runId, 'jmap-drop-1');
  }
});

test('classifyDroppedLocalFile detects batch queue JSON reports and manifests', () => {
  const batchJson = JSON.stringify({
    name: 'Offline Migration Queue',
    concurrency: 2,
    jobs: [
      {
        id: 'job_1',
        name: 'Inbox MBOX',
        source: './inbox.mbox',
        target: './out/inbox_eml',
        target_format: 'eml',
        status: 'succeeded',
        duration_sec: 12.4,
      },
    ],
  });

  const result = classifyDroppedLocalFile('batch_report.json', batchJson);
  assert.equal(result.kind, 'batch_queue');
  if (result.kind === 'batch_queue') {
    assert.equal(result.parsedBatchQueue.name, 'Offline Migration Queue');
    assert.equal(result.parsedBatchQueue.tasks.length, 1);
  }
});

test('classifyDroppedLocalFile returns clear error on empty or unsupported files', () => {
  const emptyRes = classifyDroppedLocalFile('empty.jsonl', '   \n ');
  assert.equal(emptyRes.kind, 'error');

  const invalidRes = classifyDroppedLocalFile('notes.txt', 'just plain notes without json');
  assert.equal(invalidRes.kind, 'error');
});
