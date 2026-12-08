import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {
  computeLatencyStats,
  computeTimeWindowPreset,
  countFoldersByStatus,
  datetimeLocalToUtcMs,
  filterApiTimeline,
  filterEvents,
  filterFoldersByStatus,
  filterLogByTimeRange,
  filterSyncTimelineByFolders,
  formatBytes,
  formatDurationMs,
  formatEtaMs,
  parseJmapJsonl,
  splitHighlightSegments,
  utcIsoToDatetimeLocal,
} from './jmapLogParser.ts';

describe('computeLatencyStats', () => {
  it('computes accurate linear-interpolated percentiles matching jmap_logger.py', () => {
    const stats = computeLatencyStats([100, 200, 300, 400, 500], 1);
    assert.equal(stats.count, 5);
    assert.equal(stats.errorCount, 1);
    assert.equal(stats.errorRatePct, 20);
    assert.equal(stats.minMs, 100);
    assert.equal(stats.avgMs, 300);
    assert.equal(stats.p50Ms, 300);
    assert.equal(stats.p95Ms, 480);
    assert.equal(stats.maxMs, 500);
  });

  it('handles empty samples cleanly', () => {
    const stats = computeLatencyStats([], 0);
    assert.equal(stats.count, 0);
    assert.equal(stats.avgMs, 0);
    assert.equal(stats.p95Ms, 0);
    assert.equal(stats.errorRatePct, 0);
  });
});

describe('parseJmapJsonl', () => {
  it('parses the bundled clean Fastmail JMAP log file accurately', () => {
    const filePath = path.resolve(process.cwd(), 'samples/jmap_logs/fastmail_full_sync_clean.jsonl');
    const raw = fs.readFileSync(filePath, 'utf-8');
    const parsed = parseJmapJsonl(raw, 'fastmail_full_sync_clean.jsonl');

    assert.equal(parsed.malformedLines.length, 0);
    assert.equal(parsed.status, 'completed');
    assert.equal(parsed.runId, 'jmap-fastmail-20261208-001');
    assert.equal(parsed.folderSummaries.length, 4);
    assert.equal(parsed.syncTotals.messagesQueried, 1450);
    assert.equal(parsed.syncTotals.messagesFetched, 1110);
    assert.equal(parsed.syncTotals.messagesSkipped, 340);
    assert.equal(parsed.syncTotals.messagesExported, 1110);
    assert.equal(parsed.overallApiLatency.count, 31);
    assert.equal(parsed.overallApiLatency.errorCount, 0);
    assert.equal(parsed.overallErrorRatePct, 0);
    assert.equal(parsed.reconciliationErrors.length, 0);
    assert.ok(parsed.methodLatencyStats.some((m) => m.method === 'Email/get'));
    assert.ok(parsed.methodLatencyStats.some((m) => m.method === 'Email/query'));
    assert.ok(parsed.methodLatencyStats.some((m) => m.method === 'Mailbox/get'));
    assert.ok(parsed.methodLatencyStats.some((m) => m.method === 'blob_download'));
  });

  it('parses the bundled error-incident JMAP log with API error rates and reconciliation breakdowns', () => {
    const filePath = path.resolve(process.cwd(), 'samples/jmap_logs/fastmail_sync_with_errors.jsonl');
    const raw = fs.readFileSync(filePath, 'utf-8');
    const parsed = parseJmapJsonl(raw, 'fastmail_sync_with_errors.jsonl');

    assert.equal(parsed.malformedLines.length, 0);
    assert.equal(parsed.status, 'completed_with_errors');
    assert.equal(parsed.overallApiLatency.count, 29);
    assert.equal(parsed.overallApiLatency.errorCount, 4);
    assert.equal(parsed.reconciliationErrors.length, 8);
    assert.ok(parsed.overallErrorRatePct > 10);
    assert.ok(parsed.errorRateTimeline.length >= 29);

    const codeMap = new Map(parsed.reconciliationByCode.map((c) => [c.code, c.count]));
    assert.equal(codeMap.get('EMAIL_QUERY_GET_MISMATCH'), 2);
    assert.equal(codeMap.get('ATTACHMENT_BLOB_MISSING'), 2);
    assert.equal(codeMap.get('METHOD_ERROR_RESPONSE'), 2);
    assert.equal(codeMap.get('FOLDER_COUNT_MISMATCH'), 1);
    assert.equal(codeMap.get('EXPORT_COUNT_MISMATCH'), 1);

    // Ensure rolling error rate stays bounded [0, 100]
    for (const pt of parsed.errorRateTimeline) {
      assert.ok(pt.rollingErrorRatePct >= 0 && pt.rollingErrorRatePct <= 100);
      assert.ok(pt.cumulativeErrorRatePct >= 0 && pt.cumulativeErrorRatePct <= 100);
    }
  });

  it('captures malformed lines without crashing and preserves valid records', () => {
    const mixed = [
      '{"timestamp_utc":"2026-12-08T10:00:00.000Z","run_id":"r1","level":"INFO","event":"api_call","http_method":"POST","jmap_methods":["Email/query"],"http_status":200,"duration_ms":85.5,"ok":true}',
      'not-valid-json-line',
      '[1, 2, 3]',
      '{"timestamp_utc":"2026-12-08T10:00:01.000Z","run_id":"r1","level":"ERROR","event":"reconciliation_error","code":"FOLDER_COUNT_MISMATCH","message":"Count drift","mailbox_name":"Inbox"}',
    ].join('\n');

    const parsed = parseJmapJsonl(mixed, 'mixed.jsonl');
    assert.equal(parsed.events.length, 2);
    assert.equal(parsed.malformedLines.length, 2);
    assert.equal(parsed.malformedLines[0].lineNumber, 2);
    assert.equal(parsed.malformedLines[1].lineNumber, 3);
    assert.equal(parsed.reconciliationErrors.length, 1);
  });
});

describe('filters and formatters', () => {
  it('filters API timeline by method and events by level/folder/search', () => {
    const filePath = path.resolve(process.cwd(), 'samples/jmap_logs/fastmail_sync_with_errors.jsonl');
    const parsed = parseJmapJsonl(fs.readFileSync(filePath, 'utf-8'));

    const emailGetOnly = filterApiTimeline(parsed.apiTimeline, 'Email/get');
    assert.ok(emailGetOnly.length > 0);
    assert.ok(emailGetOnly.every((p) => p.method === 'Email/get'));

    const legalErrors = filterEvents(parsed.events, {
      level: 'ERROR',
      eventType: 'reconciliation_error',
      folder: 'Legal Hold',
      search: 'blob',
    });
    assert.equal(legalErrors.length, 1);
    assert.equal(legalErrors[0].code, 'ATTACHMENT_BLOB_MISSING');
  });

  it('formats durations and byte counts cleanly', () => {
    assert.equal(formatDurationMs(420), '420 ms');
    assert.equal(formatDurationMs(2450), '2.45 s');
    assert.equal(formatDurationMs(125000), '2m 5.0s');
    assert.equal(formatBytes(512), '512 B');
    assert.equal(formatBytes(2048), '2.0 KB');
    assert.equal(formatBytes(1048576 * 3.5), '3.5 MB');
  });
});

describe('timestamp range filtering', () => {
  it('converts UTC ISO strings to datetime-local format and parses inclusive start/end bounds', () => {
    assert.equal(utcIsoToDatetimeLocal('2026-12-08T16:15:05.420Z'), '2026-12-08T16:15:05');
    assert.equal(utcIsoToDatetimeLocal(null), '');

    const startMs = datetimeLocalToUtcMs('2026-12-08T16:15:05', 'start');
    const endMs = datetimeLocalToUtcMs('2026-12-08T16:15:05', 'end');
    assert.equal(startMs, Date.parse('2026-12-08T16:15:05.000Z'));
    assert.equal(endMs, Date.parse('2026-12-08T16:15:05.999Z'));
    assert.equal(datetimeLocalToUtcMs('', 'start'), null);
  });

  it('filters parsed JMAP logs by timestamp window and recomputes KPI, latency, and error metrics', () => {
    const filePath = path.resolve(process.cwd(), 'samples/jmap_logs/fastmail_sync_with_errors.jsonl');
    const fullLog = parseJmapJsonl(fs.readFileSync(filePath, 'utf-8'), 'fastmail_sync_with_errors.jsonl');

    // Full range preserves every event
    const allPreset = computeTimeWindowPreset(fullLog.startedAtUtc, fullLog.finishedAtUtc, 'all');
    const allFiltered = filterLogByTimeRange(
      fullLog,
      datetimeLocalToUtcMs(allPreset.startInput, 'start'),
      datetimeLocalToUtcMs(allPreset.endInput, 'end')
    );
    assert.equal(allFiltered.events.length, fullLog.events.length);

    // Second half slices events and recalculates metrics cleanly while keeping metadata
    const secondHalf = computeTimeWindowPreset(fullLog.startedAtUtc, fullLog.finishedAtUtc, 'second_half');
    const slice = filterLogByTimeRange(
      fullLog,
      datetimeLocalToUtcMs(secondHalf.startInput, 'start'),
      datetimeLocalToUtcMs(secondHalf.endInput, 'end')
    );
    assert.ok(slice.events.length > 0 && slice.events.length < fullLog.events.length);
    assert.equal(slice.runId, fullLog.runId);
    assert.equal(slice.accountId, fullLog.accountId);
    assert.ok(slice.overallApiLatency.count < fullLog.overallApiLatency.count);
    assert.ok(slice.syncTotals.messagesFetched < fullLog.syncTotals.messagesFetched);

    // Inverted range (start > end) yields zero events safely
    const inverted = filterLogByTimeRange(
      fullLog,
      Date.parse('2026-12-08T16:15:30.000Z'),
      Date.parse('2026-12-08T16:15:10.000Z')
    );
    assert.equal(inverted.events.length, 0);
    assert.equal(inverted.overallApiLatency.count, 0);
  });

  it('filters telemetry events in real time by message content, method name, or folder scope', () => {
    const filePath = path.resolve(process.cwd(), 'samples/jmap_logs/fastmail_sync_with_errors.jsonl');
    const log = parseJmapJsonl(fs.readFileSync(filePath, 'utf-8'));

    // Method scope matches JMAP method calls
    const byMethod = filterEvents(log.events, {
      level: 'ALL',
      eventType: 'ALL',
      folder: 'ALL',
      search: 'Email/get',
      searchScope: 'method',
    });
    assert.equal(byMethod.length, 15);
    assert.ok(byMethod.every((ev) => ev.event === 'api_call'));

    // Folder scope isolates mailbox_name / mailbox_id matches
    const byFolder = filterEvents(log.events, {
      level: 'ALL',
      eventType: 'ALL',
      folder: 'ALL',
      search: 'Legal Hold',
      searchScope: 'folder',
    });
    assert.ok(byFolder.length > 0);
    assert.ok(byFolder.every((ev) => ev.mailbox_name === 'Legal Hold'));

    // Method query in folder scope yields 0 matches
    const wrongScope = filterEvents(log.events, {
      level: 'ALL',
      eventType: 'ALL',
      folder: 'ALL',
      search: 'Email/get',
      searchScope: 'folder',
    });
    assert.equal(wrongScope.length, 0);

    // Message content scope matches reconciliation & HTTP error descriptions
    const byMessage = filterEvents(log.events, {
      level: 'ALL',
      eventType: 'ALL',
      folder: 'ALL',
      search: 'Gateway Timeout',
      searchScope: 'message',
    });
    assert.equal(byMessage.length, 1);
    assert.equal(byMessage[0].http_status, 504);

    // Multi-token search across all fields combines folder + message content
    const multiToken = filterEvents(log.events, {
      level: 'ALL',
      eventType: 'ALL',
      folder: 'ALL',
      search: 'Legal Hold 410',
      searchScope: 'all',
    });
    assert.equal(multiToken.length, 1);
    assert.equal(multiToken[0].code, 'ATTACHMENT_BLOB_MISSING');
  });

  it('splits highlight segments safely for multi-token queries with regex characters', () => {
    assert.deepEqual(splitHighlightSegments('HTTP 504 (POST) — Gateway Timeout', ''), [
      { text: 'HTTP 504 (POST) — Gateway Timeout', matched: false },
    ]);

    const segs = splitHighlightSegments('Email/get, Email/query', 'email/get query');
    assert.deepEqual(segs, [
      { text: 'Email/get', matched: true },
      { text: ', Email/', matched: false },
      { text: 'query', matched: true },
    ]);

    const escaped = splitHighlightSegments('HTTP 503 [retryable]', '[retryable]');
    assert.deepEqual(escaped, [
      { text: 'HTTP 503 ', matched: false },
      { text: '[retryable]', matched: true },
    ]);
  });
});

describe('folder sync status classification and filtering', () => {
  it('classifies completed and failed folders accurately on bundled error and clean logs', () => {
    const errPath = path.resolve(process.cwd(), 'samples/jmap_logs/fastmail_sync_with_errors.jsonl');
    const errLog = parseJmapJsonl(fs.readFileSync(errPath, 'utf-8'));

    const errCounts = countFoldersByStatus(errLog.folderSummaries);
    assert.deepEqual(errCounts, { all: 4, syncing: 0, completed: 1, failed: 3 });

    const completedOnly = filterFoldersByStatus(errLog.folderSummaries, 'completed');
    assert.deepEqual(
      completedOnly.map((f) => f.mailboxName),
      ['Archive']
    );

    const failedOnly = filterFoldersByStatus(errLog.folderSummaries, 'failed');
    assert.deepEqual(
      failedOnly.map((f) => f.mailboxName),
      ['Inbox', 'Legal Hold', 'Support Queue']
    );

    // Isolating timeline to completed folders recalculates cumulative throughput accurately
    const archiveTimeline = filterSyncTimelineByFolders(
      errLog.progressTimeline,
      completedOnly,
      'completed'
    );
    assert.equal(archiveTimeline.length, 2);
    assert.ok(archiveTimeline.every((pt) => pt.mailboxName === 'Archive'));
    assert.equal(archiveTimeline[0].cumulativeFetched, 84);
    assert.equal(archiveTimeline[1].cumulativeFetched, 168);
    assert.equal(archiveTimeline[1].cumulativeSkipped, 32);

    const cleanPath = path.resolve(process.cwd(), 'samples/jmap_logs/fastmail_full_sync_clean.jsonl');
    const cleanLog = parseJmapJsonl(fs.readFileSync(cleanPath, 'utf-8'));
    assert.deepEqual(countFoldersByStatus(cleanLog.folderSummaries), {
      all: 4,
      syncing: 0,
      completed: 4,
      failed: 0,
    });
  });

  it('classifies mid-sync folders as syncing and explicit folder_sync_failed events as failed', () => {
    const errPath = path.resolve(process.cwd(), 'samples/jmap_logs/fastmail_sync_with_errors.jsonl');
    const errLog = parseJmapJsonl(fs.readFileSync(errPath, 'utf-8'));

    // First half stops midway through Legal Hold (before folder_sync_complete)
    const firstHalf = computeTimeWindowPreset(errLog.startedAtUtc, errLog.finishedAtUtc, 'first_half');
    const slice = filterLogByTimeRange(
      errLog,
      datetimeLocalToUtcMs(firstHalf.startInput, 'start'),
      datetimeLocalToUtcMs(firstHalf.endInput, 'end')
    );

    const counts = countFoldersByStatus(slice.folderSummaries);
    assert.equal(counts.syncing, 1);
    assert.equal(counts.failed, 1);
    assert.deepEqual(
      filterFoldersByStatus(slice.folderSummaries, 'syncing').map((f) => f.mailboxName),
      ['Legal Hold']
    );

    // Explicit folder_sync_failed event marks folder as failed even without reconciliation_error
    const synthetic = [
      '{"timestamp_utc":"2026-12-08T10:00:00.000Z","run_id":"r2","level":"INFO","event":"folder_sync_start","mailbox_id":"m1","mailbox_name":"Inbox","server_total_emails":100}',
      '{"timestamp_utc":"2026-12-08T10:00:01.000Z","run_id":"r2","level":"INFO","event":"sync_progress","mailbox_id":"m1","mailbox_name":"Inbox","page_position":50,"page_queried":50,"page_fetched":50,"page_skipped_checkpoint":0,"folder_fetched_total":50,"server_total_emails":100}',
      '{"timestamp_utc":"2026-12-08T10:00:02.000Z","run_id":"r2","level":"ERROR","event":"folder_sync_failed","mailbox_id":"m2","mailbox_name":"BrokenBox","error":"503 Service Unavailable"}',
      '{"timestamp_utc":"2026-12-08T10:00:03.000Z","run_id":"r2","level":"INFO","event":"folder_sync_complete","mailbox_id":"m3","mailbox_name":"Archive","queried_total":10,"fetched_total":10,"skipped_checkpoint_total":0,"server_total_emails":10,"duration_ms":200}',
    ].join('\n');

    const parsed = parseJmapJsonl(synthetic, 'synthetic.jsonl');
    assert.deepEqual(countFoldersByStatus(parsed.folderSummaries), {
      all: 3,
      syncing: 1,
      completed: 1,
      failed: 1,
    });
    assert.deepEqual(
      filterFoldersByStatus(parsed.folderSummaries, 'syncing').map((f) => f.mailboxName),
      ['Inbox']
    );
    assert.deepEqual(
      filterFoldersByStatus(parsed.folderSummaries, 'failed').map((f) => f.mailboxName),
      ['BrokenBox']
    );
    assert.deepEqual(
      filterFoldersByStatus(parsed.folderSummaries, 'completed').map((f) => f.mailboxName),
      ['Archive']
    );
  });
});

describe('progress and time-to-completion tracking', () => {
  it('formats ETA values across milliseconds, seconds, minutes, and hours', () => {
    assert.equal(formatEtaMs(null), '—');
    assert.equal(formatEtaMs(0), '0 s');
    assert.equal(formatEtaMs(500), '500 ms');
    assert.equal(formatEtaMs(14_600), '14.6 s');
    assert.equal(formatEtaMs(125_000), '2m 05s');
    assert.equal(formatEtaMs(3_720_000), '1h 02m');
  });

  it('tracks completed progress and zero remaining ETA on finished bundled runs', () => {
    const cleanPath = path.resolve(process.cwd(), 'samples/jmap_logs/fastmail_full_sync_clean.jsonl');
    const cleanLog = parseJmapJsonl(fs.readFileSync(cleanPath, 'utf-8'));

    assert.equal(cleanLog.completionTracking.isComplete, true);
    assert.equal(cleanLog.completionTracking.overallProgressPct, 100);
    assert.equal(cleanLog.completionTracking.remainingMessages, 0);
    assert.equal(cleanLog.completionTracking.estimatedRemainingMs, 0);
    assert.ok(cleanLog.completionTracking.avgThroughputMsgPerSec > 0);
    assert.equal(cleanLog.completionTracking.estimatedFinishUtc, cleanLog.finishedAtUtc);

    const errPath = path.resolve(process.cwd(), 'samples/jmap_logs/fastmail_sync_with_errors.jsonl');
    const errLog = parseJmapJsonl(fs.readFileSync(errPath, 'utf-8'));

    assert.equal(errLog.completionTracking.isComplete, true);
    assert.equal(errLog.completionTracking.estimatedRemainingMs, 0);
    assert.ok(errLog.completionTracking.overallProgressPct > 95 && errLog.completionTracking.overallProgressPct < 100);
    assert.ok(errLog.completionTracking.avgThroughputMsgPerSec > 0);
  });

  it('estimates remaining time, throughput, and projected finish UTC for in-progress time-sliced runs', () => {
    const errPath = path.resolve(process.cwd(), 'samples/jmap_logs/fastmail_sync_with_errors.jsonl');
    const errLog = parseJmapJsonl(fs.readFileSync(errPath, 'utf-8'));

    const firstHalf = computeTimeWindowPreset(errLog.startedAtUtc, errLog.finishedAtUtc, 'first_half');
    const slice = filterLogByTimeRange(
      errLog,
      datetimeLocalToUtcMs(firstHalf.startInput, 'start'),
      datetimeLocalToUtcMs(firstHalf.endInput, 'end')
    );

    const t = slice.completionTracking;
    assert.equal(t.isComplete, false);
    assert.equal(t.syncingFolders, 1);
    assert.ok(t.overallProgressPct > 0 && t.overallProgressPct < 100);
    assert.ok(t.remainingMessages > 0);
    assert.ok(t.avgThroughputMsgPerSec > 0);
    assert.ok(t.estimatedRemainingMs !== null && t.estimatedRemainingMs > 0);
    assert.ok(t.estimatedTotalDurationMs !== null && t.estimatedTotalDurationMs > t.elapsedMs);
    assert.ok(t.estimatedFinishUtc !== null);
    assert.ok(Date.parse(t.estimatedFinishUtc!) > Date.parse(slice.finishedAtUtc!));

    const legalHold = slice.folderSummaries.find((f) => f.mailboxName === 'Legal Hold');
    assert.ok(legalHold);
    assert.equal(legalHold.status, 'syncing');
    assert.ok(legalHold.remainingEmails > 0);
    assert.ok(legalHold.throughputMsgPerSec > 0);
    assert.ok(legalHold.etaMs !== null && legalHold.etaMs > 0);
  });

  it('honors explicit total_expected_messages and eta_ms emitted by jmap_logger.py', () => {
    const synthetic = [
      '{"timestamp_utc":"2026-12-08T10:00:00.000Z","run_id":"eta-1","level":"INFO","event":"sync_start","total_expected_messages":1000}',
      '{"timestamp_utc":"2026-12-08T10:00:00.100Z","run_id":"eta-1","level":"INFO","event":"folder_sync_start","mailbox_id":"m1","mailbox_name":"Inbox","server_total_emails":400}',
      '{"timestamp_utc":"2026-12-08T10:00:10.000Z","run_id":"eta-1","level":"INFO","event":"sync_progress","mailbox_id":"m1","mailbox_name":"Inbox","page_position":200,"page_queried":200,"page_fetched":180,"page_skipped_checkpoint":20,"folder_fetched_total":180,"server_total_emails":400,"processing_rate_msg_per_sec":20.0,"eta_ms":40000}',
    ].join('\n');

    const parsed = parseJmapJsonl(synthetic, 'synthetic-eta.jsonl');
    assert.equal(parsed.completionTracking.isComplete, false);
    assert.equal(parsed.completionTracking.totalServerMessages, 1000);
    assert.equal(parsed.completionTracking.processedMessages, 200);
    assert.equal(parsed.completionTracking.remainingMessages, 800);
    assert.equal(parsed.completionTracking.overallProgressPct, 20);
    assert.ok(parsed.completionTracking.estimatedRemainingMs !== null && parsed.completionTracking.estimatedRemainingMs > 0);
    assert.equal(parsed.progressTimeline[0].throughputMsgPerSec, 20);
    assert.equal(parsed.progressTimeline[0].etaMs, 40000);
  });
});


