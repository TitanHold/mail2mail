import { parseBatchQueueJson, type ParsedBatchQueue } from './batchQueueParser';
import { parseJmapJsonl, type ParsedJmapLog } from './jmapLogParser';

export type DroppedLocalFileResult =
  | {
      kind: 'jmap_log';
      fileName: string;
      parsedLog: ParsedJmapLog;
    }
  | {
      kind: 'batch_queue';
      fileName: string;
      parsedBatchQueue: ParsedBatchQueue;
    }
  | {
      kind: 'error';
      fileName: string;
      message: string;
    };

/**
 * Classifies and parses a local dropped file into either a structured JMAP JSONL log
 * or a mail_batch.py JSON manifest/report.
 */
export function classifyDroppedLocalFile(
  fileName: string,
  content: string
): DroppedLocalFileResult {
  const lower = fileName.trim().toLowerCase();
  const trimmed = content.trim();

  if (!trimmed) {
    return {
      kind: 'error',
      fileName,
      message: `"${fileName}" is empty. Drop a structured JMAP .jsonl log or a mail_batch.py .json manifest/report.`,
    };
  }

  const isJsonExt = lower.endsWith('.json');
  const isJsonlLikeExt =
    lower.endsWith('.jsonl') || lower.endsWith('.log') || lower.endsWith('.ndjson') || lower.endsWith('.txt');

  // For .json files, try batch queue parsing first; fall back to JMAP JSONL if single/multi-line events.
  if (isJsonExt) {
    const parsedBatch = parseBatchQueueJson(content, fileName);
    if (parsedBatch.tasks.length > 0) {
      return {
        kind: 'batch_queue',
        fileName,
        parsedBatchQueue: parsedBatch,
      };
    }

    const parsedLog = parseJmapJsonl(content, fileName);
    if (parsedLog.events.length > 0) {
      return {
        kind: 'jmap_log',
        fileName,
        parsedLog,
      };
    }

    return {
      kind: 'error',
      fileName,
      message: `"${fileName}" is not a valid batch conversion queue JSON (expected jobs/results array) or JMAP JSONL telemetry log.`,
    };
  }

  // For .jsonl / .log / unknown extensions, try JMAP JSONL first, then batch queue JSON.
  if (isJsonlLikeExt || !isJsonExt) {
    const parsedLog = parseJmapJsonl(content, fileName);
    if (parsedLog.events.length > 0) {
      return {
        kind: 'jmap_log',
        fileName,
        parsedLog,
      };
    }

    const parsedBatch = parseBatchQueueJson(content, fileName);
    if (parsedBatch.tasks.length > 0) {
      return {
        kind: 'batch_queue',
        fileName,
        parsedBatchQueue: parsedBatch,
      };
    }
  }

  return {
    kind: 'error',
    fileName,
    message: `Unsupported file "${fileName}". Drop a structured JMAP telemetry .jsonl/.log file or a mail_batch.py .json queue/report.`,
  };
}
