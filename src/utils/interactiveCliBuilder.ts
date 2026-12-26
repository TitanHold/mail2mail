import { shellQuote } from './cliCommandBuilder';

export type CliToolId =
  | 'mail2mail'
  | 'mail2pst'
  | 'mail2jmap'
  | 'mail2batch'
  | 'mail2mail_validate';

export type ShellDialect = 'posix' | 'powershell';
export type InvocationStyle = 'installed' | 'python';

export interface ActiveWorkspacePaths {
  jmapLogFile?: string | null;
  batchQueueFile?: string | null;
}

export interface Mail2MailConfig {
  mode: 'eml' | 'mbox' | 'inspect' | 'doctor';
  source: string;
  target: string;
  layout: 'folder' | 'year' | 'month' | 'flat';
  naming: 'subject' | 'index';
  splitSize: string;
  dedup: 'none' | 'auto' | 'message-id' | 'sha256';
  since: string;
  until: string;
  includeFolders: string;
  excludeFolders: string;
  stateFile: string;
  auditLog: string;
  errorLog: string;
  logFile: string;
  resume: boolean;
  append: boolean;
  includeDeleted: boolean;
  noGmailLabels: boolean;
  dryRun: boolean;
  asJson: boolean;
  verbosity: 'normal' | 'verbose' | 'quiet';
}

export interface Mail2PstConfig {
  outputMode: 'single' | 'multi';
  source: string;
  outPst: string;
  outDir: string;
  baseName: string;
  splitByYear: boolean;
  splits: string;
  splitPst: string;
  pstRoot: string;
  flatten: boolean;
  overwritePst: boolean;
  flushEvery: string;
  dedup: 'none' | 'auto' | 'message-id' | 'sha256';
  since: string;
  until: string;
  includeFolders: string;
  excludeFolders: string;
  stateFile: string;
  auditLog: string;
  errorLog: string;
  resume: boolean;
  includeDeleted: boolean;
  noGmailLabels: boolean;
  dryRun: boolean;
  verbosity: 'normal' | 'verbose' | 'quiet';
}

export interface Mail2JmapConfig {
  mode: 'sync' | 'export';
  // Sync options
  sessionUrl: string;
  tokenMode: 'env' | 'inline';
  inlineToken: string;
  outPath: string;
  folders: string;
  checkpoint: string;
  maxPerFolder: string;
  logFile: string;
  exportLogCsv: string;
  logSummary: string;
  logLevel: 'DEBUG' | 'INFO' | 'WARN' | 'ERROR';
  noProgress: boolean;
  quiet: boolean;
  // Export options
  exportInput: string;
  exportOutput: string;
  exportLevel: 'ALL' | 'DEBUG' | 'INFO' | 'WARN' | 'ERROR';
  exportEventType: string;
  exportFolder: string;
  exportMethod: string;
  exportSearch: string;
  exportSince: string;
  exportUntil: string;
  includeRaw: boolean;
  asJson: boolean;
}

export interface Mail2BatchConfig {
  mode: 'run' | 'init' | 'export';
  // Run options
  manifest: string;
  concurrency: string;
  onError: '' | 'continue' | 'stop';
  onlyJobs: string;
  skipJobs: string;
  checkpoint: string;
  resume: boolean;
  report: string;
  exportCsv: string;
  validateOnly: boolean;
  validateAfter: boolean;
  dryRun: boolean;
  asJson: boolean;
  quiet: boolean;
  // Init options
  initOutput: string;
  initScanDir: string;
  initTargetFormat: 'eml' | 'mbox' | 'pst';
  initOutDir: string;
  initName: string;
  initConcurrency: string;
  initOnError: 'continue' | 'stop';
  initNoValidateAfter: boolean;
  initForce: boolean;
  // Export options
  exportInput: string;
  exportOutput: string;
  exportStatus: 'all' | 'running' | 'completed' | 'failed';
  exportFormat: 'all' | 'eml' | 'mbox' | 'pst';
  includeOptions: boolean;
}

export interface Mail2ValidateConfig {
  targetPath: string;
  expectedFormat:
    | 'auto'
    | 'mbox'
    | 'eml'
    | 'eml_tree'
    | 'pst'
    | 'msg'
    | 'olm'
    | 'maildir'
    | 'emlx'
    | 'jmap';
  sourcePath: string;
  strict: boolean;
  includeDeleted: boolean;
  maxIssues: string;
  asJson: boolean;
  noProgress: boolean;
  quiet: boolean;
}

export interface InteractiveCliBuilderState {
  activeTool: CliToolId;
  shell: ShellDialect;
  invocation: InvocationStyle;
  multiline: boolean;
  mail2mail: Mail2MailConfig;
  mail2pst: Mail2PstConfig;
  mail2jmap: Mail2JmapConfig;
  mail2batch: Mail2BatchConfig;
  mail2mail_validate: Mail2ValidateConfig;
}

export interface CliValidationIssue {
  field: string;
  severity: 'error' | 'warning';
  message: string;
}

export interface CliFlagExplanation {
  flag: string;
  detail: string;
}

export interface BuiltCliCommandResult {
  tool: CliToolId;
  command: string;
  singleLineCommand: string;
  envSetupLine: string | null;
  tokens: string[];
  validationIssues: CliValidationIssue[];
  hasErrors: boolean;
  flagExplanations: CliFlagExplanation[];
}

export interface CliToolMetadata {
  id: CliToolId;
  label: string;
  pythonScript: string;
  shortDesc: string;
  platformNote: string;
}

export interface CliPreset {
  id: string;
  tool: CliToolId;
  label: string;
  description: string;
  apply: (state: InteractiveCliBuilderState) => InteractiveCliBuilderState;
}

export const CLI_TOOLS_METADATA: readonly CliToolMetadata[] = [
  {
    id: 'mail2mail',
    label: 'mail2mail',
    pythonScript: 'mail2mail.py',
    shortDesc: 'Unified converter (EML / MBOX), mailbox inspector & workstation doctor',
    platformNote: 'Cross-platform (macOS, Linux, Windows)',
  },
  {
    id: 'mail2pst',
    label: 'mail2pst',
    pythonScript: 'mail2pst.py',
    shortDesc: 'Import any mailbox archive into single or split Outlook .pst files',
    platformNote: 'Windows + Classic Outlook COM',
  },
  {
    id: 'mail2jmap',
    label: 'mail2jmap',
    pythonScript: 'mail2jmap.py',
    shortDesc: 'Sync RFC 8620/8621 JMAP mailboxes & export telemetry logs to CSV',
    platformNote: 'Cross-platform (Fastmail / JMAP)',
  },
  {
    id: 'mail2batch',
    label: 'mail2batch',
    pythonScript: 'mail_batch.py',
    shortDesc: 'Scaffold, execute, resume, and export multi-job JSON conversion queues',
    platformNote: 'Cross-platform (JSON v1.0 manifests)',
  },
  {
    id: 'mail2mail_validate',
    label: 'mail2mail_validate',
    pythonScript: 'mail_validate.py',
    shortDesc: 'Verify RFC/MS-PST spec compliance & reconcile against original source',
    platformNote: 'Cross-platform (Stdlib verifier)',
  },
] as const;

export const DEFAULT_FASTMAIL_SESSION_URL = 'https://api.fastmail.com/jmap/session';

export function createDefaultBuilderState(
  workspace?: ActiveWorkspacePaths
): InteractiveCliBuilderState {
  const activeLog = workspace?.jmapLogFile?.trim() || 'samples/jmap_logs/fastmail_sync_with_errors.jsonl';
  const activeBatch =
    workspace?.batchQueueFile?.trim() || 'samples/batch/sample_batch_queue_report.json';

  return {
    activeTool: 'mail2mail',
    shell: 'posix',
    invocation: 'installed',
    multiline: true,
    mail2mail: {
      mode: 'eml',
      source: './archives/company_mail.mbox.gz',
      target: './export_eml',
      layout: 'folder',
      naming: 'subject',
      splitSize: '',
      dedup: 'auto',
      since: '',
      until: '',
      includeFolders: '',
      excludeFolders: '',
      stateFile: '',
      auditLog: './logs/migration_audit.csv',
      errorLog: '',
      logFile: '',
      resume: false,
      append: false,
      includeDeleted: false,
      noGmailLabels: false,
      dryRun: false,
      asJson: false,
      verbosity: 'normal',
    },
    mail2pst: {
      outputMode: 'single',
      source: './export_eml',
      outPst: './pst_exports/Archive_2026.pst',
      outDir: './pst_exports',
      baseName: 'mailbox',
      splitByYear: false,
      splits: '',
      splitPst: '15GB',
      pstRoot: '',
      flatten: false,
      overwritePst: false,
      flushEvery: '5000',
      dedup: 'auto',
      since: '',
      until: '',
      includeFolders: '',
      excludeFolders: '',
      stateFile: '',
      auditLog: './logs/pst_audit.csv',
      errorLog: '',
      resume: false,
      includeDeleted: false,
      noGmailLabels: false,
      dryRun: false,
      verbosity: 'normal',
    },
    mail2jmap: {
      mode: 'sync',
      sessionUrl: DEFAULT_FASTMAIL_SESSION_URL,
      tokenMode: 'env',
      inlineToken: '',
      outPath: './synced_mail.mbox.gz',
      folders: 'Inbox,Sent,Archive',
      checkpoint: './jmap_checkpoint.json',
      maxPerFolder: '',
      logFile: './jmap_sync.jsonl',
      exportLogCsv: '',
      logSummary: '',
      logLevel: 'INFO',
      noProgress: false,
      quiet: false,
      exportInput: activeLog,
      exportOutput: activeLog.replace(/\.(jsonl|log|ndjson)$/i, '.csv'),
      exportLevel: 'ALL',
      exportEventType: '',
      exportFolder: '',
      exportMethod: '',
      exportSearch: '',
      exportSince: '',
      exportUntil: '',
      includeRaw: false,
      asJson: false,
    },
    mail2batch: {
      mode: 'run',
      manifest: activeBatch,
      concurrency: '2',
      onError: 'continue',
      onlyJobs: '',
      skipJobs: '',
      checkpoint: './batch_checkpoint.json',
      resume: false,
      report: './batch_report.json',
      exportCsv: '',
      validateOnly: false,
      validateAfter: true,
      dryRun: false,
      asJson: false,
      quiet: false,
      initOutput: './batch_manifest.json',
      initScanDir: './archives',
      initTargetFormat: 'eml',
      initOutDir: './batch_out',
      initName: 'Q4 Mailbox Migration',
      initConcurrency: '2',
      initOnError: 'continue',
      initNoValidateAfter: false,
      initForce: false,
      exportInput: activeBatch,
      exportOutput: activeBatch.replace(/\.json$/i, '.csv'),
      exportStatus: 'all',
      exportFormat: 'all',
      includeOptions: false,
    },
    mail2mail_validate: {
      targetPath: './export_eml',
      expectedFormat: 'auto',
      sourcePath: './archives/company_mail.mbox.gz',
      strict: true,
      includeDeleted: false,
      maxIssues: '200',
      asJson: false,
      noProgress: false,
      quiet: false,
    },
  };
}

/**
 * Quote a single shell argument for either POSIX (bash/zsh) or Windows PowerShell.
 */
export function quoteForShell(raw: string, shell: ShellDialect): string {
  const cleaned = raw.replace(/[\r\n\0\u0085\u2028\u2029]/g, ' ').trim();
  if (!cleaned) return "''";
  if (shell === 'posix') {
    return shellQuote(cleaned);
  }
  // PowerShell safe quoting: unquoted only for simple path/flag tokens without special chars
  if (/^[a-zA-Z0-9_./:\\@+-]+$/.test(cleaned)) {
    return cleaned;
  }
  // Double ASCII ' and Unicode curly single quotes U+2018-U+201B treated as delimiters by PowerShell 5.1.
  return `'${cleaned.replace(/['\u2018\u2019\u201a\u201b]/g, '$&$&')}'`;
}

function splitCommaList(raw: string): string[] {
  return raw
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean);
}

function parsePositiveInt(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (!/^\d+$/.test(trimmed)) return NaN;
  return Number.parseInt(trimmed, 10);
}

function getBaseCommandTokens(tool: CliToolId, invocation: InvocationStyle, shell: ShellDialect): string[] {
  if (invocation === 'installed') {
    return [tool];
  }
  const meta = CLI_TOOLS_METADATA.find((m) => m.id === tool);
  const pyBin = shell === 'powershell' ? 'python' : 'python3';
  return [pyBin, meta ? meta.pythonScript : `${tool}.py`];
}

function formatTokenLines(
  tokens: string[],
  multiline: boolean,
  shell: ShellDialect
): { formatted: string; singleLine: string } {
  const singleLine = tokens.join(' ');
  if (!multiline || tokens.length <= 4) {
    return { formatted: singleLine, singleLine };
  }

  const continuation = shell === 'powershell' ? ' `' : ' \\';
  const lines: string[] = [];
  let current: string[] = [];

  for (let i = 0; i < tokens.length; i += 1) {
    const tok = tokens[i];
    const isFlag = tok.startsWith('-');
    if (isFlag && current.length > 0) {
      lines.push(current.join(' '));
      current = [tok];
    } else {
      current.push(tok);
    }
  }
  if (current.length > 0) {
    lines.push(current.join(' '));
  }

  if (lines.length <= 1) {
    return { formatted: singleLine, singleLine };
  }

  const formatted = lines
    .map((line, index) => {
      const prefix = index === 0 ? '' : '  ';
      const suffix = index < lines.length - 1 ? continuation : '';
      return `${prefix}${line}${suffix}`;
    })
    .join('\n');

  return { formatted, singleLine };
}

export function buildInteractiveCliCommand(
  state: InteractiveCliBuilderState
): BuiltCliCommandResult {
  const { activeTool, shell, invocation, multiline } = state;
  const q = (val: string) => quoteForShell(val, shell);
  const tokens: string[] = getBaseCommandTokens(activeTool, invocation, shell);
  const validationIssues: CliValidationIssue[] = [];
  const flagExplanations: CliFlagExplanation[] = [];
  let envSetupLine: string | null = null;

  const pushFlag = (flag: string, detail: string, value?: string) => {
    tokens.push(flag);
    if (value !== undefined) {
      tokens.push(q(value));
    }
    flagExplanations.push({ flag, detail });
  };

  if (activeTool === 'mail2mail') {
    const cfg = state.mail2mail;
    tokens.push(cfg.mode);

    if (cfg.mode === 'doctor') {
      flagExplanations.push({
        flag: 'doctor',
        detail: 'Check local Python runtime, Outlook COM, file picker, and ETA history store.',
      });
      if (cfg.asJson) {
        pushFlag('--json', 'Print workstation diagnostics as structured JSON.');
      }
    } else if (cfg.mode === 'inspect') {
      flagExplanations.push({
        flag: 'inspect',
        detail: 'Detect source mailbox format, specification, size, and estimated message count.',
      });
      if (!cfg.source.trim()) {
        validationIssues.push({
          field: 'source',
          severity: 'error',
          message: 'Source mailbox path is required for `mail2mail inspect`.',
        });
      } else {
        tokens.push(q(cfg.source));
      }
      if (cfg.asJson) {
        pushFlag('--json', 'Output inspection results as machine-readable JSON.');
      }
    } else {
      // eml or mbox
      flagExplanations.push({
        flag: cfg.mode,
        detail:
          cfg.mode === 'eml'
            ? 'Convert source archive into RFC 5322 .eml directory hierarchy.'
            : 'Convert source archive into standard mboxrd .mbox (or .mbox.gz/.bz2/.xz) file(s).',
      });

      if (!cfg.source.trim()) {
        validationIssues.push({
          field: 'source',
          severity: 'error',
          message: 'Source mail file, directory, or archive path is required.',
        });
      } else {
        tokens.push(q(cfg.source));
      }

      if (!cfg.dryRun && !cfg.target.trim()) {
        validationIssues.push({
          field: 'target',
          severity: 'error',
          message:
            cfg.mode === 'eml'
              ? 'Destination .eml directory path is required (unless --dry-run is enabled).'
              : 'Destination .mbox file or output directory path is required (unless --dry-run is enabled).',
        });
      } else if (cfg.target.trim()) {
        tokens.push(q(cfg.target));
      }

      if (cfg.layout !== 'folder') {
        pushFlag('--layout', `Organize output using "${cfg.layout}" hierarchy.`, cfg.layout);
      }
      if (cfg.mode === 'eml' && cfg.naming !== 'subject') {
        pushFlag('--naming', 'Name .eml files with sequential numeric indices (000001.eml).', cfg.naming);
      }
      if (cfg.splitSize.trim()) {
        pushFlag(
          '--split-size',
          `Rotate output container into __part2 once size reaches ${cfg.splitSize.trim()}.`,
          cfg.splitSize
        );
      }
      if (cfg.dedup !== 'none') {
        pushFlag('--dedup', `Deduplicate messages using "${cfg.dedup}" strategy.`, cfg.dedup);
      }
      if (cfg.since.trim()) {
        pushFlag('--since', `Include only messages on or after ${cfg.since.trim()}.`, cfg.since);
      }
      if (cfg.until.trim()) {
        pushFlag('--until', `Include only messages on or before ${cfg.until.trim()}.`, cfg.until);
      }
      for (const folder of splitCommaList(cfg.includeFolders)) {
        pushFlag('--include-folder', `Restrict export to folders matching "${folder}".`, folder);
      }
      for (const folder of splitCommaList(cfg.excludeFolders)) {
        pushFlag('--exclude-folder', `Skip folders matching "${folder}".`, folder);
      }
      if (cfg.stateFile.trim()) {
        pushFlag('--state-file', 'Track migrated messages in persistent delta state DB.', cfg.stateFile);
      }
      if (cfg.auditLog.trim()) {
        pushFlag('--audit-log', 'Write per-message reconciliation audit manifest.', cfg.auditLog);
      }
      if (cfg.errorLog.trim()) {
        pushFlag('--error-log', 'Write structured failure report (.jsonl).', cfg.errorLog);
      }
      if (cfg.logFile.trim()) {
        pushFlag('--log-file', 'Persist operational log messages to disk.', cfg.logFile);
      }
      if (cfg.resume) {
        pushFlag('--resume', 'Skip messages already recorded as SUCCESS in audit manifest.');
        if (!cfg.auditLog.trim()) {
          validationIssues.push({
            field: 'auditLog',
            severity: 'warning',
            message: '--resume works best when paired with --audit-log pointing to the previous run manifest.',
          });
        }
      }
      if (cfg.mode === 'mbox' && cfg.append) {
        pushFlag('--append', 'Append converted messages to existing .mbox file(s).');
      }
      if (cfg.includeDeleted) {
        pushFlag('--include-deleted', 'Include messages marked expunged or deleted.');
      }
      if (cfg.noGmailLabels) {
        pushFlag('--no-gmail-labels', 'Disable automatic Google Takeout X-Gmail-Labels folder splitting.');
      }
      if (cfg.dryRun) {
        pushFlag('--dry-run', 'Run pre-flight inspection without writing output files.');
      }
      if (cfg.verbosity === 'verbose') {
        pushFlag('--verbose', 'Enable verbose diagnostic logging.');
      } else if (cfg.verbosity === 'quiet') {
        pushFlag('--quiet', 'Suppress progress bars and show only summary and errors.');
      }
    }
  } else if (activeTool === 'mail2pst') {
    const cfg = state.mail2pst;
    if (!cfg.source.trim()) {
      validationIssues.push({
        field: 'source',
        severity: 'error',
        message: 'Source mailbox file or directory path is required.',
      });
    } else {
      pushFlag('--src', 'Source mail directory, mailbox file, or archive.', cfg.source);
    }

    if (cfg.outputMode === 'single') {
      if (!cfg.dryRun && !cfg.outPst.trim()) {
        validationIssues.push({
          field: 'outPst',
          severity: 'error',
          message: 'Output .pst file path is required in Single-PST mode.',
        });
      } else if (cfg.outPst.trim()) {
        pushFlag('--out', 'Single target Microsoft Outlook .pst file path.', cfg.outPst);
      }
    } else {
      if (!cfg.dryRun && !cfg.outDir.trim()) {
        validationIssues.push({
          field: 'outDir',
          severity: 'error',
          message: 'Output directory (--out-dir) is required in Multi-PST Split mode.',
        });
      } else if (cfg.outDir.trim()) {
        pushFlag('--out-dir', 'Directory for generated split/rotated .pst files.', cfg.outDir);
      }
      if (cfg.baseName.trim() && cfg.baseName.trim() !== 'emails') {
        pushFlag('--base-name', 'Filename prefix for rotated PST volumes.', cfg.baseName);
      }
      if (cfg.splitByYear) {
        pushFlag('--split-by', 'Create one PST archive per message year.', 'year');
      }
      const splitsNum = parsePositiveInt(cfg.splits);
      if (splitsNum !== null) {
        if (Number.isNaN(splitsNum) || splitsNum < 2) {
          validationIssues.push({
            field: 'splits',
            severity: 'error',
            message: '--splits must be a whole number >= 2.',
          });
        } else {
          pushFlag('--splits', `Evenly balance messages into ${splitsNum} PST volumes by byte size.`, String(splitsNum));
        }
      }
      if (cfg.splitByYear && splitsNum !== null && !Number.isNaN(splitsNum)) {
        validationIssues.push({
          field: 'splits',
          severity: 'warning',
          message: 'Choose either --split-by year or --splits N (avoid combining both split strategies).',
        });
      }
      if (cfg.splitPst.trim()) {
        pushFlag('--split-pst', `Rotate to next PST part at ${cfg.splitPst.trim()} per file.`, cfg.splitPst);
      }
    }

    if (cfg.pstRoot.trim()) {
      pushFlag('--pst-root', 'Top-level folder name inside each generated PST.', cfg.pstRoot);
    }
    if (cfg.flatten) {
      pushFlag('--flatten', 'Import all messages into a single PST folder without subfolders.');
    }
    if (cfg.overwritePst) {
      pushFlag('--overwrite-pst', 'Overwrite existing destination .pst files if present.');
    }
    const flushNum = parsePositiveInt(cfg.flushEvery);
    if (flushNum !== null && flushNum !== 5000) {
      if (Number.isNaN(flushNum) || flushNum < 0) {
        validationIssues.push({
          field: 'flushEvery',
          severity: 'error',
          message: '--flush-every must be a non-negative integer (0 disables COM detach/reattach).',
        });
      } else {
        pushFlag('--flush-every', 'Detach and reattach PST every N messages to release Outlook COM memory.', String(flushNum));
      }
    }
    if (cfg.dedup !== 'none') {
      pushFlag('--dedup', `Deduplicate messages using "${cfg.dedup}" strategy.`, cfg.dedup);
    }
    if (cfg.since.trim()) {
      pushFlag('--since', `Import messages on or after ${cfg.since.trim()}.`, cfg.since);
    }
    if (cfg.until.trim()) {
      pushFlag('--until', `Import messages on or before ${cfg.until.trim()}.`, cfg.until);
    }
    for (const folder of splitCommaList(cfg.includeFolders)) {
      pushFlag('--include-folder', `Restrict PST import to folders matching "${folder}".`, folder);
    }
    for (const folder of splitCommaList(cfg.excludeFolders)) {
      pushFlag('--exclude-folder', `Exclude folders matching "${folder}".`, folder);
    }
    if (cfg.stateFile.trim()) {
      pushFlag('--state-file', 'Persistent SQLite/JSONL state database for delta cutover sync.', cfg.stateFile);
    }
    if (cfg.auditLog.trim()) {
      pushFlag('--audit-log', 'Structured audit manifest (.csv or .jsonl).', cfg.auditLog);
    }
    if (cfg.errorLog.trim()) {
      pushFlag('--error-log', 'Structured failure report (.jsonl).', cfg.errorLog);
    }
    if (cfg.resume) {
      pushFlag('--resume', 'Skip messages already recorded as SUCCESS in audit log.');
    }
    if (cfg.includeDeleted) {
      pushFlag('--include-deleted', 'Include deleted/expunged messages.');
    }
    if (cfg.noGmailLabels) {
      pushFlag('--no-gmail-labels', 'Disable automatic Google Takeout X-Gmail-Labels reconstruction.');
    }
    if (cfg.dryRun) {
      pushFlag('--dry-run', 'Preview source workload without opening Outlook COM or modifying PST.');
    }
    if (cfg.verbosity === 'verbose') {
      pushFlag('--verbose', 'Enable verbose diagnostic logging.');
    } else if (cfg.verbosity === 'quiet') {
      pushFlag('--quiet', 'Suppress progress bars, showing only summary and errors.');
    }
  } else if (activeTool === 'mail2jmap') {
    const cfg = state.mail2jmap;
    if (cfg.mode === 'sync') {
      if (cfg.tokenMode === 'env') {
        envSetupLine =
          shell === 'powershell'
            ? "$env:MAIL2MAIL_JMAP_TOKEN = 'fmu1-your-fastmail-token'"
            : "export MAIL2MAIL_JMAP_TOKEN='fmu1-your-fastmail-token'";
        flagExplanations.push({
          flag: 'MAIL2MAIL_JMAP_TOKEN',
          detail: 'Reads JMAP Bearer token from environment variable (keeps secrets out of shell history).',
        });
      } else {
        const tokVal = cfg.inlineToken.trim() || 'fmu1-your-fastmail-token';
        pushFlag('--token', 'Pass JMAP API Bearer token directly on the command line.', tokVal);
        validationIssues.push({
          field: 'inlineToken',
          severity: 'warning',
          message: 'Prefer MAIL2MAIL_JMAP_TOKEN env var over --token so API credentials are not stored in shell history.',
        });
      }

      if (cfg.sessionUrl.trim() && cfg.sessionUrl.trim() !== DEFAULT_FASTMAIL_SESSION_URL) {
        pushFlag('--session-url', 'Custom RFC 8620 JMAP session discovery URL.', cfg.sessionUrl);
      }

      if (!cfg.outPath.trim()) {
        validationIssues.push({
          field: 'outPath',
          severity: 'error',
          message: 'Output path (--out) is required (.pst, .mbox/.mbox.gz, or directory for .eml).',
        });
      } else {
        pushFlag('--out', 'Target mailbox path (.pst, .mbox/.mbox.gz, or directory for .eml).', cfg.outPath);
      }

      if (cfg.folders.trim()) {
        pushFlag('--folders', 'Comma-separated list of JMAP mailbox folder names to sync.', cfg.folders);
      }
      if (cfg.checkpoint.trim()) {
        pushFlag('--checkpoint', 'JSON checkpoint file for incremental delta synchronization and resume.', cfg.checkpoint);
      }
      const maxPerFolderNum = parsePositiveInt(cfg.maxPerFolder);
      if (maxPerFolderNum !== null) {
        if (Number.isNaN(maxPerFolderNum) || maxPerFolderNum < 1) {
          validationIssues.push({
            field: 'maxPerFolder',
            severity: 'error',
            message: '--max-per-folder must be a positive integer.',
          });
        } else {
          pushFlag('--max-per-folder', `Cap retrieval at ${maxPerFolderNum} messages per folder.`, String(maxPerFolderNum));
        }
      }
      if (cfg.logFile.trim()) {
        pushFlag('--log-file', 'Write structured JSONL telemetry log for this local viewer.', cfg.logFile);
      }
      if (cfg.exportLogCsv.trim()) {
        if (!cfg.logFile.trim()) {
          validationIssues.push({
            field: 'exportLogCsv',
            severity: 'error',
            message: '--export-log-csv requires --log-file to capture structured telemetry records.',
          });
        }
        pushFlag('--export-log-csv', 'Automatically dump telemetry log to CSV after sync finishes.', cfg.exportLogCsv);
      }
      if (cfg.logSummary.trim()) {
        pushFlag('--log-summary', 'Write final structured JMAP JSON summary report.', cfg.logSummary);
      }
      if (cfg.logLevel !== 'INFO') {
        pushFlag('--log-level', `Minimum telemetry severity level written to --log-file (${cfg.logLevel}).`, cfg.logLevel);
      }
      if (cfg.noProgress) {
        pushFlag('--no-progress', 'Disable live terminal progress bar and ETA output.');
      }
      if (cfg.quiet) {
        pushFlag('--quiet', 'Suppress progress and informational output, showing only errors.');
      }
    } else {
      // mail2jmap export
      tokens.push('export');
      flagExplanations.push({
        flag: 'export',
        detail: 'Dump a structured JMAP telemetry .jsonl file directly to formatted CSV.',
      });

      if (!cfg.exportInput.trim()) {
        validationIssues.push({
          field: 'exportInput',
          severity: 'error',
          message: 'Input JMAP telemetry .jsonl file path is required.',
        });
      } else {
        tokens.push(q(cfg.exportInput));
      }
      if (cfg.exportOutput.trim()) {
        tokens.push(q(cfg.exportOutput));
      }
      if (cfg.exportLevel !== 'ALL') {
        pushFlag('--level', `Filter exported events to ${cfg.exportLevel} severity.`, cfg.exportLevel);
      }
      if (cfg.exportEventType.trim()) {
        pushFlag('--event', 'Filter by event type(s) (comma-separated).', cfg.exportEventType);
      }
      if (cfg.exportFolder.trim()) {
        pushFlag('--folder', 'Filter by mailbox folder name or ID substring.', cfg.exportFolder);
      }
      if (cfg.exportMethod.trim()) {
        pushFlag('--method', 'Filter by JMAP or HTTP method (e.g. Email/get).', cfg.exportMethod);
      }
      if (cfg.exportSearch.trim()) {
        pushFlag('--search', 'Case-insensitive substring search across message, error, and code fields.', cfg.exportSearch);
      }
      if (cfg.exportSince.trim()) {
        pushFlag('--since', 'Include events at or after ISO-8601 UTC timestamp.', cfg.exportSince);
      }
      if (cfg.exportUntil.trim()) {
        pushFlag('--until', 'Include events at or before ISO-8601 UTC timestamp.', cfg.exportUntil);
      }
      if (cfg.includeRaw) {
        pushFlag('--include-raw', 'Include a raw_json column containing each original JSONL record.');
      }
      if (cfg.asJson) {
        pushFlag('--json', 'Print structured JSON export summary.');
      }
      if (cfg.quiet) {
        pushFlag('--quiet', 'Suppress human-readable export confirmation message.');
      }
    }
  } else if (activeTool === 'mail2batch') {
    const cfg = state.mail2batch;
    if (cfg.mode === 'run') {
      if (!cfg.manifest.trim()) {
        validationIssues.push({
          field: 'manifest',
          severity: 'error',
          message: 'JSON batch manifest file path is required.',
        });
      } else {
        tokens.push(q(cfg.manifest));
      }

      const concNum = parsePositiveInt(cfg.concurrency);
      if (concNum !== null) {
        if (Number.isNaN(concNum) || concNum < 1) {
          validationIssues.push({
            field: 'concurrency',
            severity: 'error',
            message: '--concurrency must be a positive integer (>= 1).',
          });
        } else {
          pushFlag('--concurrency', `Run up to ${concNum} independent batch jobs in parallel.`, String(concNum));
        }
      }
      if (cfg.onError) {
        pushFlag('--on-error', `Override manifest error policy to "${cfg.onError}".`, cfg.onError);
      }
      if (cfg.onlyJobs.trim()) {
        pushFlag('--only', 'Execute only these comma-separated job IDs.', cfg.onlyJobs);
      }
      if (cfg.skipJobs.trim()) {
        pushFlag('--skip', 'Skip these comma-separated job IDs.', cfg.skipJobs);
      }
      if (cfg.checkpoint.trim()) {
        pushFlag('--checkpoint', 'Save per-job batch progress to checkpoint file.', cfg.checkpoint);
      }
      if (cfg.resume) {
        pushFlag('--resume', 'Resume from checkpoint, skipping jobs already marked succeeded.');
        if (!cfg.checkpoint.trim()) {
          validationIssues.push({
            field: 'checkpoint',
            severity: 'warning',
            message: '--resume uses --checkpoint (or the manifest default checkpoint path) to skip completed jobs.',
          });
        }
      }
      if (cfg.report.trim()) {
        pushFlag('--report', 'Write full JSON execution report compatible with this dashboard.', cfg.report);
      }
      if (cfg.exportCsv.trim()) {
        pushFlag('--export-csv', 'Dump completed batch queue report directly to CSV.', cfg.exportCsv);
      }
      if (cfg.validateOnly) {
        pushFlag('--validate-only', 'Validate manifest schema, dependencies, and source paths without running jobs.');
      }
      if (cfg.validateAfter) {
        pushFlag('--validate-after', 'Run mail2mail_validate with source reconciliation after every converted job.');
      }
      if (cfg.dryRun) {
        pushFlag('--dry-run', 'Preview queued jobs without writing output files.');
      }
      if (cfg.asJson) {
        pushFlag('--json', 'Print structured JSON batch report to stdout.');
      }
      if (cfg.quiet) {
        pushFlag('--quiet', 'Suppress live progress output.');
      }
    } else if (cfg.mode === 'init') {
      tokens.push('init');
      flagExplanations.push({
        flag: 'init',
        detail: 'Generate a valid v1.0 JSON batch conversion manifest.',
      });

      if (!cfg.initOutput.trim()) {
        validationIssues.push({
          field: 'initOutput',
          severity: 'error',
          message: 'Destination manifest output path is required.',
        });
      } else {
        tokens.push(q(cfg.initOutput));
      }
      if (cfg.initScanDir.trim()) {
        pushFlag('--scan', 'Auto-scan local directory for supported mailbox files/folders.', cfg.initScanDir);
      }
      if (cfg.initTargetFormat !== 'eml') {
        pushFlag('--to', `Set generated job target format to "${cfg.initTargetFormat}".`, cfg.initTargetFormat);
      }
      if (cfg.initOutDir.trim()) {
        pushFlag('--out-dir', 'Base output directory for generated conversion targets.', cfg.initOutDir);
      }
      if (cfg.initName.trim()) {
        pushFlag('--name', 'Human-readable batch name stored in the manifest.', cfg.initName);
      }
      const initConc = parsePositiveInt(cfg.initConcurrency);
      if (initConc !== null && initConc !== 2) {
        if (Number.isNaN(initConc) || initConc < 1) {
          validationIssues.push({
            field: 'initConcurrency',
            severity: 'error',
            message: '--concurrency must be a positive integer (>= 1).',
          });
        } else {
          pushFlag('--concurrency', `Store default worker concurrency of ${initConc}.`, String(initConc));
        }
      }
      if (cfg.initOnError !== 'continue') {
        pushFlag('--on-error', 'Store fail-fast "stop" error policy in manifest.', cfg.initOnError);
      }
      if (cfg.initNoValidateAfter) {
        pushFlag('--no-validate-after', 'Disable default post-conversion validation in generated manifest.');
      }
      if (cfg.initForce) {
        pushFlag('--force', 'Overwrite destination manifest file if it already exists.');
      }
      if (cfg.asJson) {
        pushFlag('--json', 'Print generated manifest summary as JSON.');
      }
    } else {
      // mail2batch export
      tokens.push('export');
      flagExplanations.push({
        flag: 'export',
        detail: 'Dump a batch execution report or manifest JSON directly to formatted CSV.',
      });
      if (!cfg.exportInput.trim()) {
        validationIssues.push({
          field: 'exportInput',
          severity: 'error',
          message: 'Input batch report or manifest .json path is required.',
        });
      } else {
        tokens.push(q(cfg.exportInput));
      }
      if (cfg.exportOutput.trim()) {
        tokens.push(q(cfg.exportOutput));
      }
      if (cfg.exportStatus !== 'all') {
        pushFlag('--status', `Filter exported tasks to "${cfg.exportStatus}" status.`, cfg.exportStatus);
      }
      if (cfg.exportFormat !== 'all') {
        pushFlag('--format', `Filter exported tasks to "${cfg.exportFormat}" target format.`, cfg.exportFormat);
      }
      if (cfg.includeOptions) {
        pushFlag('--include-options', 'Include an options_json column with per-job conversion options.');
      }
      if (cfg.asJson) {
        pushFlag('--json', 'Print structured JSON export summary.');
      }
      if (cfg.quiet) {
        pushFlag('--quiet', 'Suppress human-readable export confirmation message.');
      }
    }
  } else if (activeTool === 'mail2mail_validate') {
    const cfg = state.mail2mail_validate;
    if (!cfg.targetPath.trim()) {
      validationIssues.push({
        field: 'targetPath',
        severity: 'error',
        message: 'Target mailbox file or directory path is required.',
      });
    } else {
      tokens.push(q(cfg.targetPath));
    }

    if (cfg.expectedFormat !== 'auto') {
      pushFlag('--expected-format', `Assert container matches "${cfg.expectedFormat}" format.`, cfg.expectedFormat);
    }
    if (cfg.sourcePath.trim()) {
      pushFlag(
        '--source',
        'Reconcile message counts, headers, and attachments against original source.',
        cfg.sourcePath
      );
    }
    if (cfg.strict) {
      pushFlag('--strict', 'Enable strict RFC 5322/4155 compliance checks (mandatory From/Date, strict envelopes).');
    }
    if (cfg.includeDeleted) {
      pushFlag('--include-deleted', 'Include deleted/expunged messages during source reconciliation.');
    }
    const maxIssNum = parsePositiveInt(cfg.maxIssues);
    if (maxIssNum !== null && maxIssNum !== 200) {
      if (Number.isNaN(maxIssNum) || maxIssNum < 1) {
        validationIssues.push({
          field: 'maxIssues',
          severity: 'error',
          message: '--max-issues must be a positive integer.',
        });
      } else {
        pushFlag('--max-issues', `List up to ${maxIssNum} individual validation issues.`, String(maxIssNum));
      }
    }
    if (cfg.asJson) {
      pushFlag('--json', 'Print structured JSON validation report.');
    }
    if (cfg.noProgress) {
      pushFlag('--no-progress', 'Disable live CLI progress bar and ETA output.');
    }
    if (cfg.quiet) {
      pushFlag('--quiet', 'Suppress live progress output.');
    }
  }

  const { formatted, singleLine } = formatTokenLines(tokens, multiline, shell);
  const fullCommand = envSetupLine ? `${envSetupLine}\n${formatted}` : formatted;
  const fullSingleLine = envSetupLine ? `${envSetupLine}\n${singleLine}` : singleLine;

  return {
    tool: activeTool,
    command: fullCommand,
    singleLineCommand: fullSingleLine,
    envSetupLine,
    tokens,
    validationIssues,
    hasErrors: validationIssues.some((issue) => issue.severity === 'error'),
    flagExplanations,
  };
}

export function buildRunnableScript(
  result: BuiltCliCommandResult,
  shell: ShellDialect
): { filename: string; content: string; mimeType: string } {
  if (shell === 'powershell') {
    const content = [
      `# Generated locally by mail2mail CLI Command Builder (${result.tool})`,
      '$ErrorActionPreference = "Stop"',
      '',
      result.command,
      '',
    ].join('\r\n');
    return {
      filename: `run_${result.tool}.ps1`,
      content,
      mimeType: 'text/plain;charset=utf-8',
    };
  }

  const content = [
    '#!/usr/bin/env bash',
    `# Generated locally by mail2mail CLI Command Builder (${result.tool})`,
    'set -euo pipefail',
    '',
    result.command,
    '',
  ].join('\n');
  return {
    filename: `run_${result.tool}.sh`,
    content,
    mimeType: 'text/x-shellscript;charset=utf-8',
  };
}

export const CLI_BUILDER_PRESETS: readonly CliPreset[] = [
  {
    id: 'mail2mail_takeout_eml',
    tool: 'mail2mail',
    label: 'Takeout MBOX → EML (Dedup + Audit)',
    description: 'Convert compressed Google Takeout MBOX into monthly EML folders with deduplication.',
    apply: (s) => ({
      ...s,
      activeTool: 'mail2mail',
      mail2mail: {
        ...s.mail2mail,
        mode: 'eml',
        source: './takeout/All mail Including Spam and Trash.mbox.gz',
        target: './export_eml',
        layout: 'month',
        naming: 'subject',
        dedup: 'auto',
        auditLog: './logs/takeout_audit.csv',
        dryRun: false,
      },
    }),
  },
  {
    id: 'mail2mail_inspect_archive',
    tool: 'mail2mail',
    label: 'Inspect Mailbox Format (JSON)',
    description: 'Sniff format specification, size, and estimated message count without writing files.',
    apply: (s) => ({
      ...s,
      activeTool: 'mail2mail',
      mail2mail: {
        ...s.mail2mail,
        mode: 'inspect',
        source: './archives/company_mail.mbox.gz',
        asJson: true,
      },
    }),
  },
  {
    id: 'mail2pst_yearly_split',
    tool: 'mail2pst',
    label: 'Yearly Split PST (15 GB Cap)',
    description: 'Split large archive into one PST per year with 15 GB part rotation and COM flushing.',
    apply: (s) => ({
      ...s,
      activeTool: 'mail2pst',
      shell: 'powershell',
      mail2pst: {
        ...s.mail2pst,
        outputMode: 'multi',
        source: 'D:\\Mail\\Export_EML',
        outDir: 'D:\\PST_Exports',
        baseName: 'Executive_Archive',
        splitByYear: true,
        splits: '',
        splitPst: '15GB',
        dedup: 'auto',
        flushEvery: '5000',
        auditLog: 'D:\\PST_Exports\\pst_audit.csv',
        dryRun: false,
      },
    }),
  },
  {
    id: 'mail2pst_dry_run',
    tool: 'mail2pst',
    label: 'Pre-Flight Dry Run',
    description: 'Inspect source volume and date filters before launching Outlook COM import.',
    apply: (s) => ({
      ...s,
      activeTool: 'mail2pst',
      mail2pst: {
        ...s.mail2pst,
        outputMode: 'single',
        source: './archives/legal_hold_2026.mbox',
        outPst: './pst_exports/Legal_Hold_2026.pst',
        dryRun: true,
      },
    }),
  },
  {
    id: 'mail2jmap_fastmail_sync',
    tool: 'mail2jmap',
    label: 'Fastmail Sync + Telemetry Log',
    description: 'Incremental JMAP sync with checkpointing, structured JSONL telemetry, and CSV dump.',
    apply: (s) => ({
      ...s,
      activeTool: 'mail2jmap',
      mail2jmap: {
        ...s.mail2jmap,
        mode: 'sync',
        sessionUrl: DEFAULT_FASTMAIL_SESSION_URL,
        tokenMode: 'env',
        outPath: './synced_mail.mbox.gz',
        folders: 'Inbox,Sent,Archive',
        checkpoint: './jmap_checkpoint.json',
        logFile: './logs/fastmail_sync.jsonl',
        exportLogCsv: './logs/fastmail_sync.csv',
        logLevel: 'INFO',
      },
    }),
  },
  {
    id: 'mail2jmap_export_errors',
    tool: 'mail2jmap',
    label: 'Export ERROR Events to CSV',
    description: 'Extract only ERROR-level API and reconciliation records from a telemetry log.',
    apply: (s) => ({
      ...s,
      activeTool: 'mail2jmap',
      mail2jmap: {
        ...s.mail2jmap,
        mode: 'export',
        exportLevel: 'ERROR',
        exportOutput: './jmap_errors.csv',
        includeRaw: true,
      },
    }),
  },
  {
    id: 'mail2batch_resume_queue',
    tool: 'mail2batch',
    label: 'Resume Queue + Post-Validation',
    description: 'Resume a batch manifest from checkpoint, validate each target, and export CSV report.',
    apply: (s) => ({
      ...s,
      activeTool: 'mail2batch',
      mail2batch: {
        ...s.mail2batch,
        mode: 'run',
        concurrency: '2',
        onError: 'continue',
        checkpoint: './batch_checkpoint.json',
        resume: true,
        validateAfter: true,
        validateOnly: false,
        dryRun: false,
        report: './batch_report.json',
        exportCsv: './batch_report.csv',
      },
    }),
  },
  {
    id: 'mail2batch_scan_init',
    tool: 'mail2batch',
    label: 'Auto-Scan Directory → Manifest',
    description: 'Scan a local archives folder and generate a validated v1.0 batch manifest.',
    apply: (s) => ({
      ...s,
      activeTool: 'mail2batch',
      mail2batch: {
        ...s.mail2batch,
        mode: 'init',
        initOutput: './migration_manifest.json',
        initScanDir: './archives',
        initTargetFormat: 'eml',
        initOutDir: './batch_out',
        initConcurrency: '2',
        initOnError: 'continue',
        initForce: true,
      },
    }),
  },
  {
    id: 'mail2validate_strict_reconcile',
    tool: 'mail2mail_validate',
    label: 'Strict Format + Source Reconcile',
    description: 'Verify RFC compliance and compare counts, headers, and attachments against source.',
    apply: (s) => ({
      ...s,
      activeTool: 'mail2mail_validate',
      mail2mail_validate: {
        ...s.mail2mail_validate,
        expectedFormat: 'auto',
        strict: true,
        asJson: false,
        includeDeleted: false,
        maxIssues: '200',
      },
    }),
  },
  {
    id: 'mail2validate_ci_json',
    tool: 'mail2mail_validate',
    label: 'JSON Audit Report (Headless)',
    description: 'Emit machine-readable validation JSON with progress bars suppressed.',
    apply: (s) => ({
      ...s,
      activeTool: 'mail2mail_validate',
      mail2mail_validate: {
        ...s.mail2mail_validate,
        strict: true,
        asJson: true,
        noProgress: true,
      },
    }),
  },
];
