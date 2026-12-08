import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { parseBatchQueueJson } from './batchQueueParser.ts';
import {
  advanceBatchRealtimeState,
  computeAggregateQueueEtaSec,
  createInitialBatchRealtimeState,
  filterBatchSeriesByStatus,
  formatElapsedTimeLabel,
  makeEtaKey,
  makeThroughputKey,
} from './batchRealtimeTelemetry.ts';

describe('real-time batch task ETA countdown and throughput telemetry', () => {
  const sampleReportPath = path.resolve(
    process.cwd(),
    'samples/batch/sample_batch_queue_report.json'
  );
  const sampleQueue = parseBatchQueueJson(
    fs.readFileSync(sampleReportPath, 'utf-8'),
    'sample_batch_queue_report.json'
  );

  it('seeds deterministic historical ETA and throughput series from the bundled batch report', () => {
    const stateA = createInitialBatchRealtimeState(sampleQueue);
    const stateB = createInitialBatchRealtimeState(sampleQueue);

    assert.equal(stateA.history.length, 10);
    assert.equal(stateA.hasActiveTasks, true);
    assert.equal(stateA.seriesMeta.length, 8);
    assert.deepEqual(stateA.history, stateB.history);

    // Aggregate ETA respects concurrency=2 with 2 running tasks (max of 23.4s and 24.8s)
    assert.equal(stateA.aggregateEtaSec, 24.8);
    assert.ok(stateA.aggregateThroughputMsgPerSec > 20);

    // First point in lead-in has higher ETA than latest point (countdown slope)
    const legalEtaKey = makeEtaKey('legal-hold-pst');
    const firstLegalEta = stateA.history[0][legalEtaKey] as number;
    const latestLegalEta = stateA.history[stateA.history.length - 1][legalEtaKey] as number;
    assert.ok(firstLegalEta > latestLegalEta);
    assert.equal(latestLegalEta, 23.4);

    // Individual throughput keys are populated with realistic positive values for running tasks
    const financeTpKey = makeThroughputKey('finance-maildir-mbox');
    assert.ok((stateA.history[stateA.history.length - 1][financeTpKey] as number) > 10);
  });

  it('counts down running task ETAs, increments progress, and completes tasks at 0s', () => {
    let state = createInitialBatchRealtimeState(sampleQueue);
    const initialEta = state.aggregateEtaSec;

    state = advanceBatchRealtimeState(state, 5);
    assert.equal(state.elapsedLiveSec, 5);
    assert.equal(state.history.length, 11);
    assert.ok(state.aggregateEtaSec < initialEta);

    const legalAfter5s = state.tasks.find((t) => t.id === 'legal-hold-pst');
    assert.ok(legalAfter5s);
    assert.ok((legalAfter5s.messagesProcessed ?? 0) > 640);
    assert.ok((legalAfter5s.etaSec ?? 99) < 23.4);

    // Advance enough seconds to complete all active tasks
    for (let i = 0; i < 10; i += 1) {
      state = advanceBatchRealtimeState(state, 5);
    }

    assert.equal(state.hasActiveTasks, false);
    assert.equal(state.aggregateEtaSec, 0);
    const completedCount = state.tasks.filter((t) => t.status === 'completed').length;
    assert.equal(completedCount, 6); // 4 originally completed + 2 running finished

    // Advancing once all tasks are finished is a safe no-op
    const frozen = advanceBatchRealtimeState(state, 2);
    assert.strictEqual(frozen, state);
  });

  it('filters series metadata by task status and formats elapsed labels cleanly', () => {
    const state = createInitialBatchRealtimeState(sampleQueue);
    assert.equal(filterBatchSeriesByStatus(state.seriesMeta, 'all').length, 8);
    assert.equal(filterBatchSeriesByStatus(state.seriesMeta, 'running').length, 2);
    assert.equal(filterBatchSeriesByStatus(state.seriesMeta, 'completed').length, 4);
    assert.equal(filterBatchSeriesByStatus(state.seriesMeta, 'failed').length, 2);

    assert.equal(formatElapsedTimeLabel(-27), '-0:27');
    assert.equal(formatElapsedTimeLabel(0), '0:00');
    assert.equal(formatElapsedTimeLabel(65), '+1:05');

    // Concurrency math when queued tasks exceed workers
    const eta = computeAggregateQueueEtaSec(
      [
        { ...sampleQueue.tasks[1], id: 'a', status: 'running', etaSec: 20 },
        { ...sampleQueue.tasks[1], id: 'b', status: 'running', etaSec: 20 },
        { ...sampleQueue.tasks[1], id: 'c', status: 'running', etaSec: 20 },
      ],
      2
    );
    assert.equal(eta, 30);
  });
});
