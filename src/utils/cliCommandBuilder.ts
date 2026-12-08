import type { BatchMigrationTask } from './batchQueueParser';
import type { ParsedJmapLog } from './jmapLogParser';

export interface CliCommandSuggestion {
  id: string;
  label: string;
  description: string;
  command: string;
}

/**
 * POSIX-safe single-quote shell escaping that strips control characters
 * so generated local CLI commands are always copy-paste safe.
 */
export function shellQuote(raw: string): string {
  const cleaned = raw.replace(/[\r\n\0]/g, ' ').trim();
  if (!cleaned) return "''";
  if (/^[a-zA-Z0-9_./:@+-]+$/.test(cleaned)) {
    return cleaned;
  }
  return `'${cleaned.replace(/'/g, `'\\''`)}'`;
}

export function buildBatchTaskCliCommands(
  task: BatchMigrationTask,
  manifestFile?: string | null
): CliCommandSuggestion[] {
  const manifestRef = shellQuote(manifestFile?.trim() || 'batch_manifest.json');
  const sourceRef = shellQuote(task.source);
  const targetRef = shellQuote(task.target);
  const taskIdRef = shellQuote(task.id);

  const commands: CliCommandSuggestion[] = [];

  if (task.status === 'failed' || task.status === 'running') {
    commands.push({
      id: 'resume_task',
      label: task.status === 'failed' ? 'Retry Job via Batch Resume' : 'Resume Batch Queue',
      description:
        task.status === 'failed'
          ? 'Re-run only this job using the local batch checkpoint.'
          : 'Resume the batch queue from the last saved checkpoint.',
      command:
        task.status === 'failed'
          ? `mail2mail batch ${manifestRef} --only ${taskIdRef} --resume`
          : `mail2mail batch ${manifestRef} --resume`,
    });
  }

  commands.push({
    id: 'validate_target',
    label: 'Validate Target Against Source',
    description: 'Verify format compliance and reconcile message counts against the source archive.',
    command: `mail2mail validate ${targetRef} --source ${sourceRef}`,
  });

  commands.push({
    id: 'inspect_source',
    label: 'Inspect Source Format',
    description: 'Detect source container format, size, and estimated message workload.',
    command: `mail2mail inspect ${sourceRef}`,
  });

  return commands;
}

export function buildJmapLogCliCommands(
  log: ParsedJmapLog,
  logFilePath?: string | null
): CliCommandSuggestion[] {
  const logRef = shellQuote(logFilePath?.trim() || log.sourceName || 'jmap_sync.jsonl');
  const csvOut = shellQuote(
    `${(logFilePath?.trim() || log.sourceName || 'jmap_sync').replace(/\.(jsonl|log|ndjson)$/i, '')}.csv`
  );

  const commands: CliCommandSuggestion[] = [
    {
      id: 'export_csv',
      label: 'Export Telemetry Log to CSV',
      description: 'Dump all structured JSONL events directly to a formatted CSV spreadsheet.',
      command: `mail2mail jmap export ${logRef} ${csvOut}`,
    },
  ];

  if (log.reconciliationErrors.length > 0 || log.status !== 'completed') {
    commands.push({
      id: 'export_errors_csv',
      label: 'Export Errors Only to CSV',
      description: 'Filter only ERROR-level API and reconciliation failures to CSV.',
      command: `mail2mail jmap export ${logRef} jmap_errors.csv --level ERROR`,
    });

    const targetFmt = log.targetFormat === 'mbox' ? 'mbox' : 'eml';
    const outPath = targetFmt === 'mbox' ? './synced_mail.mbox.gz' : './synced_eml';
    commands.push({
      id: 'rerun_incremental',
      label: 'Re-run Incremental JMAP Sync',
      description: 'Resume JMAP sync with SQLite checkpointing and structured JSONL telemetry logging.',
      command: `mail2mail jmap --out ${outPath} --to ${targetFmt} --log-file ${logRef}`,
    });
  }

  commands.push({
    id: 'doctor',
    label: 'Run Local Toolchain Diagnostics',
    description: 'Check Python runtime, file picker backend, Outlook COM, and ETA history store.',
    command: 'mail2mail doctor',
  });

  return commands;
}
