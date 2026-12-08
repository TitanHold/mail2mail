import type { ReactNode } from 'react';
import {
  DEFAULT_FASTMAIL_SESSION_URL,
  type Mail2BatchConfig,
  type Mail2JmapConfig,
  type Mail2MailConfig,
  type Mail2PstConfig,
  type Mail2ValidateConfig,
} from '../utils/interactiveCliBuilder';

const INPUT_CLASS =
  'w-full rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-mono text-slate-900 placeholder:text-slate-400 focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-600/20';

const SELECT_CLASS =
  'w-full rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-900 focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-600/20';

function Field({
  id,
  label,
  hint,
  required,
  children,
}: {
  id: string;
  label: string;
  hint?: string;
  required?: boolean;
  children: ReactNode;
}) {
  return (
    <div className="space-y-1">
      <label htmlFor={id} className="block text-xs font-medium text-slate-700">
        <span>{label}</span>
        {required && (
          <span className="ml-1 text-red-600" aria-hidden="true">
            *
          </span>
        )}
      </label>
      {children}
      {hint && <p className="text-[11px] text-slate-500">{hint}</p>}
    </div>
  );
}

function ToggleCheckbox({
  id,
  checked,
  label,
  onChange,
}: {
  id: string;
  checked: boolean;
  label: string;
  onChange: (next: boolean) => void;
}) {
  return (
    <label
      htmlFor={id}
      className="inline-flex items-center gap-2 text-xs text-slate-700 cursor-pointer select-none min-h-[28px]"
    >
      <input
        id={id}
        type="checkbox"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
        className="h-3.5 w-3.5 rounded-xs border-slate-300 text-slate-900 focus:ring-2 focus:ring-blue-600 cursor-pointer"
      />
      <span>{label}</span>
    </label>
  );
}

function SubModeBar<T extends string>({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: readonly { value: T; label: string }[];
  value: T;
  onChange: (next: T) => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-2 pb-4">
      <span className="text-xs font-medium text-slate-500">{label}</span>
      <div
        role="group"
        aria-label={label}
        className="inline-flex flex-wrap items-center gap-1 rounded-md bg-slate-100 p-1"
      >
        {options.map((opt) => {
          const active = opt.value === value;
          return (
            <button
              key={opt.value}
              type="button"
              onClick={() => onChange(opt.value)}
              aria-pressed={active}
              className={`rounded-sm px-2.5 py-1 text-xs font-medium transition-colors whitespace-nowrap shrink-0 cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 ${
                active
                  ? 'bg-white text-slate-900 shadow-xs'
                  : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              {opt.label}
            </button>
          );
        })}
      </div>
    </div>
  );
}

export function Mail2MailForm({
  config,
  onChange,
}: {
  config: Mail2MailConfig;
  onChange: (patch: Partial<Mail2MailConfig>) => void;
}) {
  return (
    <div className="divide-y divide-slate-100">
      <SubModeBar
        label="Subcommand"
        value={config.mode}
        onChange={(mode) => onChange({ mode })}
        options={[
          { value: 'eml', label: 'Convert to EML' },
          { value: 'mbox', label: 'Convert to MBOX' },
          { value: 'inspect', label: 'Inspect Format' },
          { value: 'doctor', label: 'Workstation Doctor' },
        ]}
      />

      {config.mode === 'doctor' ? (
        <div className="py-4 space-y-3">
          <p className="text-xs text-slate-600">
            Audits the local Python runtime, native OS file picker backend, Outlook COM availability, and ETA history store.
          </p>
          <ToggleCheckbox
            id="m2m-doctor-json"
            checked={config.asJson}
            label="Output structured JSON (--json)"
            onChange={(asJson) => onChange({ asJson })}
          />
        </div>
      ) : config.mode === 'inspect' ? (
        <div className="py-4 space-y-4">
          <Field
            id="m2m-inspect-source"
            label="Mailbox File or Directory Path"
            hint="Supports .mbox/.mbox.gz, Maildir, .emlx, .olm, .msg, .pst, .zip/.tar archives, and JMAP JSON."
            required
          >
            <input
              id="m2m-inspect-source"
              type="text"
              value={config.source}
              onChange={(e) => onChange({ source: e.target.value })}
              placeholder="./archives/company_mail.mbox.gz"
              className={INPUT_CLASS}
            />
          </Field>
          <ToggleCheckbox
            id="m2m-inspect-json"
            checked={config.asJson}
            label="Output machine-readable JSON (--json)"
            onChange={(asJson) => onChange({ asJson })}
          />
        </div>
      ) : (
        <>
          <div className="py-4 space-y-4">
            <h3 className="text-xs font-semibold text-slate-900">Paths &amp; Organization</h3>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field
                id="m2m-source"
                label="Source Archive or Directory"
                hint="MBOX, Maildir, Thunderbird, .olm, .msg, .pst, .eml, or compressed archive."
                required
              >
                <input
                  id="m2m-source"
                  type="text"
                  value={config.source}
                  onChange={(e) => onChange({ source: e.target.value })}
                  placeholder="./archives/company_mail.mbox.gz"
                  className={INPUT_CLASS}
                />
              </Field>
              <Field
                id="m2m-target"
                label={config.mode === 'eml' ? 'Destination EML Directory' : 'Destination MBOX Path'}
                hint={
                  config.mode === 'eml'
                    ? 'Directory where .eml tree will be written.'
                    : 'Single .mbox/.mbox.gz file or output directory.'
                }
                required={!config.dryRun}
              >
                <input
                  id="m2m-target"
                  type="text"
                  value={config.target}
                  onChange={(e) => onChange({ target: e.target.value })}
                  placeholder={config.mode === 'eml' ? './export_eml' : './export/all_mail.mbox.gz'}
                  className={INPUT_CLASS}
                />
              </Field>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <Field id="m2m-layout" label="Folder Layout (--layout)">
                <select
                  id="m2m-layout"
                  value={config.layout}
                  onChange={(e) =>
                    onChange({ layout: e.target.value as Mail2MailConfig['layout'] })
                  }
                  className={SELECT_CLASS}
                >
                  <option value="folder">folder (1:1 hierarchy)</option>
                  <option value="year">year (YYYY)</option>
                  <option value="month">month (YYYY/MM)</option>
                  <option value="flat">flat (single folder)</option>
                </select>
              </Field>

              {config.mode === 'eml' ? (
                <Field id="m2m-naming" label="EML Filename (--naming)">
                  <select
                    id="m2m-naming"
                    value={config.naming}
                    onChange={(e) =>
                      onChange({ naming: e.target.value as Mail2MailConfig['naming'] })
                    }
                    className={SELECT_CLASS}
                  >
                    <option value="subject">subject (&lt;subj&gt;__hash.eml)</option>
                    <option value="index">index (000001.eml)</option>
                  </select>
                </Field>
              ) : (
                <Field id="m2m-split-size" label="Split Size (--split-size)">
                  <input
                    id="m2m-split-size"
                    type="text"
                    value={config.splitSize}
                    onChange={(e) => onChange({ splitSize: e.target.value })}
                    placeholder="e.g. 20GB or 500MB"
                    className={INPUT_CLASS}
                  />
                </Field>
              )}

              <Field id="m2m-dedup" label="Deduplication (--dedup)">
                <select
                  id="m2m-dedup"
                  value={config.dedup}
                  onChange={(e) =>
                    onChange({ dedup: e.target.value as Mail2MailConfig['dedup'] })
                  }
                  className={SELECT_CLASS}
                >
                  <option value="none">none (disabled)</option>
                  <option value="auto">auto (Message-ID + hash)</option>
                  <option value="message-id">message-id</option>
                  <option value="sha256">sha256 (content hash)</option>
                </select>
              </Field>
            </div>

            {config.mode === 'eml' && (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Field
                  id="m2m-eml-split-size"
                  label="Max Directory Size (--split-size)"
                  hint="Optional size cap per folder (e.g. 10GB, 500MB) before rolling to __part2."
                >
                  <input
                    id="m2m-eml-split-size"
                    type="text"
                    value={config.splitSize}
                    onChange={(e) => onChange({ splitSize: e.target.value })}
                    placeholder="10GB"
                    className={INPUT_CLASS}
                  />
                </Field>
                <Field id="m2m-verbosity" label="Logging Verbosity">
                  <select
                    id="m2m-verbosity"
                    value={config.verbosity}
                    onChange={(e) =>
                      onChange({ verbosity: e.target.value as Mail2MailConfig['verbosity'] })
                    }
                    className={SELECT_CLASS}
                  >
                    <option value="normal">Standard progress &amp; summary</option>
                    <option value="verbose">Verbose (--verbose)</option>
                    <option value="quiet">Quiet summary only (--quiet)</option>
                  </select>
                </Field>
              </div>
            )}
          </div>

          <div className="py-4 space-y-4">
            <h3 className="text-xs font-semibold text-slate-900">Date &amp; Folder Filters</h3>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field id="m2m-since" label="Messages Since (--since)" hint="ISO date e.g. 2024-01-01">
                <input
                  id="m2m-since"
                  type="text"
                  value={config.since}
                  onChange={(e) => onChange({ since: e.target.value })}
                  placeholder="2024-01-01"
                  className={INPUT_CLASS}
                />
              </Field>
              <Field id="m2m-until" label="Messages Until (--until)" hint="ISO date e.g. 2026-12-31">
                <input
                  id="m2m-until"
                  type="text"
                  value={config.until}
                  onChange={(e) => onChange({ until: e.target.value })}
                  placeholder="2026-12-31"
                  className={INPUT_CLASS}
                />
              </Field>
              <Field
                id="m2m-include-folders"
                label="Include Folders (--include-folder)"
                hint="Comma-separated folder names or globs."
              >
                <input
                  id="m2m-include-folders"
                  type="text"
                  value={config.includeFolders}
                  onChange={(e) => onChange({ includeFolders: e.target.value })}
                  placeholder="Inbox, Legal Hold*"
                  className={INPUT_CLASS}
                />
              </Field>
              <Field
                id="m2m-exclude-folders"
                label="Exclude Folders (--exclude-folder)"
                hint="Comma-separated folder names or globs."
              >
                <input
                  id="m2m-exclude-folders"
                  type="text"
                  value={config.excludeFolders}
                  onChange={(e) => onChange({ excludeFolders: e.target.value })}
                  placeholder="Spam, Trash"
                  className={INPUT_CLASS}
                />
              </Field>
            </div>
          </div>

          <div className="py-4 space-y-4">
            <h3 className="text-xs font-semibold text-slate-900">Audit, State &amp; Flags</h3>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field id="m2m-audit-log" label="Audit Manifest (--audit-log)">
                <input
                  id="m2m-audit-log"
                  type="text"
                  value={config.auditLog}
                  onChange={(e) => onChange({ auditLog: e.target.value })}
                  placeholder="./logs/migration_audit.csv"
                  className={INPUT_CLASS}
                />
              </Field>
              <Field id="m2m-state-file" label="Delta State DB (--state-file)">
                <input
                  id="m2m-state-file"
                  type="text"
                  value={config.stateFile}
                  onChange={(e) => onChange({ stateFile: e.target.value })}
                  placeholder="./state/migration.sqlite"
                  className={INPUT_CLASS}
                />
              </Field>
              <Field id="m2m-error-log" label="Error Report (--error-log)">
                <input
                  id="m2m-error-log"
                  type="text"
                  value={config.errorLog}
                  onChange={(e) => onChange({ errorLog: e.target.value })}
                  placeholder="./logs/errors.jsonl"
                  className={INPUT_CLASS}
                />
              </Field>
              <Field id="m2m-log-file" label="Operational Log (--log-file)">
                <input
                  id="m2m-log-file"
                  type="text"
                  value={config.logFile}
                  onChange={(e) => onChange({ logFile: e.target.value })}
                  placeholder="./logs/mail2mail.log"
                  className={INPUT_CLASS}
                />
              </Field>
            </div>

            <div className="flex flex-wrap gap-x-5 gap-y-2 pt-1">
              <ToggleCheckbox
                id="m2m-dry-run"
                checked={config.dryRun}
                label="Dry run preview (--dry-run)"
                onChange={(dryRun) => onChange({ dryRun })}
              />
              <ToggleCheckbox
                id="m2m-resume"
                checked={config.resume}
                label="Resume from audit (--resume)"
                onChange={(resume) => onChange({ resume })}
              />
              {config.mode === 'mbox' && (
                <ToggleCheckbox
                  id="m2m-append"
                  checked={config.append}
                  label="Append to existing MBOX (--append)"
                  onChange={(append) => onChange({ append })}
                />
              )}
              <ToggleCheckbox
                id="m2m-include-deleted"
                checked={config.includeDeleted}
                label="Include deleted (--include-deleted)"
                onChange={(includeDeleted) => onChange({ includeDeleted })}
              />
              <ToggleCheckbox
                id="m2m-no-gmail-labels"
                checked={config.noGmailLabels}
                label="Disable Gmail label split (--no-gmail-labels)"
                onChange={(noGmailLabels) => onChange({ noGmailLabels })}
              />
            </div>
          </div>
        </>
      )}
    </div>
  );
}

export function Mail2PstForm({
  config,
  onChange,
}: {
  config: Mail2PstConfig;
  onChange: (patch: Partial<Mail2PstConfig>) => void;
}) {
  return (
    <div className="divide-y divide-slate-100">
      <SubModeBar
        label="Output Mode"
        value={config.outputMode}
        onChange={(outputMode) => onChange({ outputMode })}
        options={[
          { value: 'single', label: 'Single .pst File' },
          { value: 'multi', label: 'Multi-PST Split / Rotate' },
        ]}
      />

      <div className="py-4 space-y-4">
        <h3 className="text-xs font-semibold text-slate-900">Source &amp; PST Destination</h3>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field id="pst-source" label="Source Mailbox Path (--src)" required>
            <input
              id="pst-source"
              type="text"
              value={config.source}
              onChange={(e) => onChange({ source: e.target.value })}
              placeholder="D:\\Mail\\Export_EML"
              className={INPUT_CLASS}
            />
          </Field>

          {config.outputMode === 'single' ? (
            <Field id="pst-out" label="Output PST File (--out)" required={!config.dryRun}>
              <input
                id="pst-out"
                type="text"
                value={config.outPst}
                onChange={(e) => onChange({ outPst: e.target.value })}
                placeholder="D:\\PST_Exports\\Archive_2026.pst"
                className={INPUT_CLASS}
              />
            </Field>
          ) : (
            <Field id="pst-out-dir" label="Output Directory (--out-dir)" required={!config.dryRun}>
              <input
                id="pst-out-dir"
                type="text"
                value={config.outDir}
                onChange={(e) => onChange({ outDir: e.target.value })}
                placeholder="D:\\PST_Exports"
                className={INPUT_CLASS}
              />
            </Field>
          )}
        </div>

        {config.outputMode === 'multi' && (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <Field id="pst-base-name" label="Base Name (--base-name)">
              <input
                id="pst-base-name"
                type="text"
                value={config.baseName}
                onChange={(e) => onChange({ baseName: e.target.value })}
                placeholder="emails"
                className={INPUT_CLASS}
              />
            </Field>
            <Field id="pst-split-pst" label="Rotate Size (--split-pst)" hint="e.g. 15GB, 20GB, 500MB">
              <input
                id="pst-split-pst"
                type="text"
                value={config.splitPst}
                onChange={(e) => onChange({ splitPst: e.target.value })}
                placeholder="15GB"
                className={INPUT_CLASS}
              />
            </Field>
            <Field id="pst-splits" label="Even Splits (--splits)" hint="Optional N balanced PSTs">
              <input
                id="pst-splits"
                type="text"
                inputMode="numeric"
                value={config.splits}
                onChange={(e) => onChange({ splits: e.target.value })}
                placeholder="e.g. 4"
                className={INPUT_CLASS}
              />
            </Field>
          </div>
        )}

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <Field id="pst-root" label="Root Folder (--pst-root)">
            <input
              id="pst-root"
              type="text"
              value={config.pstRoot}
              onChange={(e) => onChange({ pstRoot: e.target.value })}
              placeholder="Imported Mail"
              className={INPUT_CLASS}
            />
          </Field>
          <Field id="pst-dedup" label="Deduplication (--dedup)">
            <select
              id="pst-dedup"
              value={config.dedup}
              onChange={(e) =>
                onChange({ dedup: e.target.value as Mail2PstConfig['dedup'] })
              }
              className={SELECT_CLASS}
            >
              <option value="none">none</option>
              <option value="auto">auto</option>
              <option value="message-id">message-id</option>
              <option value="sha256">sha256</option>
            </select>
          </Field>
          <Field id="pst-flush" label="COM Flush Interval (--flush-every)" hint="Default 5000 (0=off)">
            <input
              id="pst-flush"
              type="text"
              inputMode="numeric"
              value={config.flushEvery}
              onChange={(e) => onChange({ flushEvery: e.target.value })}
              placeholder="5000"
              className={INPUT_CLASS}
            />
          </Field>
        </div>
      </div>

      <div className="py-4 space-y-4">
        <h3 className="text-xs font-semibold text-slate-900">Filtering, Audit &amp; Outlook Options</h3>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field id="pst-since" label="Messages Since (--since)">
            <input
              id="pst-since"
              type="text"
              value={config.since}
              onChange={(e) => onChange({ since: e.target.value })}
              placeholder="2023-01-01"
              className={INPUT_CLASS}
            />
          </Field>
          <Field id="pst-until" label="Messages Until (--until)">
            <input
              id="pst-until"
              type="text"
              value={config.until}
              onChange={(e) => onChange({ until: e.target.value })}
              placeholder="2026-12-31"
              className={INPUT_CLASS}
            />
          </Field>
          <Field id="pst-include-folders" label="Include Folders (--include-folder)">
            <input
              id="pst-include-folders"
              type="text"
              value={config.includeFolders}
              onChange={(e) => onChange({ includeFolders: e.target.value })}
              placeholder="Inbox, Archive"
              className={INPUT_CLASS}
            />
          </Field>
          <Field id="pst-audit-log" label="Audit Manifest (--audit-log)">
            <input
              id="pst-audit-log"
              type="text"
              value={config.auditLog}
              onChange={(e) => onChange({ auditLog: e.target.value })}
              placeholder="./logs/pst_audit.csv"
              className={INPUT_CLASS}
            />
          </Field>
        </div>

        <div className="flex flex-wrap gap-x-5 gap-y-2 pt-1">
          {config.outputMode === 'multi' && (
            <ToggleCheckbox
              id="pst-split-by-year"
              checked={config.splitByYear}
              label="Split by year (--split-by year)"
              onChange={(splitByYear) => onChange({ splitByYear })}
            />
          )}
          <ToggleCheckbox
            id="pst-overwrite"
            checked={config.overwritePst}
            label="Overwrite existing PST (--overwrite-pst)"
            onChange={(overwritePst) => onChange({ overwritePst })}
          />
          <ToggleCheckbox
            id="pst-flatten"
            checked={config.flatten}
            label="Flatten subfolders (--flatten)"
            onChange={(flatten) => onChange({ flatten })}
          />
          <ToggleCheckbox
            id="pst-resume"
            checked={config.resume}
            label="Resume (--resume)"
            onChange={(resume) => onChange({ resume })}
          />
          <ToggleCheckbox
            id="pst-dry-run"
            checked={config.dryRun}
            label="Dry run (--dry-run)"
            onChange={(dryRun) => onChange({ dryRun })}
          />
          <ToggleCheckbox
            id="pst-no-gmail"
            checked={config.noGmailLabels}
            label="Disable Gmail labels (--no-gmail-labels)"
            onChange={(noGmailLabels) => onChange({ noGmailLabels })}
          />
        </div>
      </div>
    </div>
  );
}

export function Mail2JmapForm({
  config,
  onChange,
}: {
  config: Mail2JmapConfig;
  onChange: (patch: Partial<Mail2JmapConfig>) => void;
}) {
  return (
    <div className="divide-y divide-slate-100">
      <SubModeBar
        label="Operation"
        value={config.mode}
        onChange={(mode) => onChange({ mode })}
        options={[
          { value: 'sync', label: 'Sync JMAP Server' },
          { value: 'export', label: 'Export Telemetry Log → CSV' },
        ]}
      />

      {config.mode === 'sync' ? (
        <>
          <div className="py-4 space-y-4">
            <h3 className="text-xs font-semibold text-slate-900">Server, Auth &amp; Output</h3>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field
                id="jmap-session-url"
                label="JMAP Session URL (--session-url)"
                hint="Omitted automatically when using Fastmail default."
              >
                <input
                  id="jmap-session-url"
                  type="text"
                  value={config.sessionUrl}
                  onChange={(e) => onChange({ sessionUrl: e.target.value })}
                  placeholder={DEFAULT_FASTMAIL_SESSION_URL}
                  className={INPUT_CLASS}
                />
              </Field>
              <Field
                id="jmap-out"
                label="Output Path (--out)"
                hint=".pst, .mbox/.mbox.gz, or folder for .eml."
                required
              >
                <input
                  id="jmap-out"
                  type="text"
                  value={config.outPath}
                  onChange={(e) => onChange({ outPath: e.target.value })}
                  placeholder="./synced_mail.mbox.gz"
                  className={INPUT_CLASS}
                />
              </Field>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field id="jmap-token-mode" label="Bearer Token Strategy">
                <select
                  id="jmap-token-mode"
                  value={config.tokenMode}
                  onChange={(e) =>
                    onChange({ tokenMode: e.target.value as Mail2JmapConfig['tokenMode'] })
                  }
                  className={SELECT_CLASS}
                >
                  <option value="env">Environment variable MAIL2MAIL_JMAP_TOKEN (Recommended)</option>
                  <option value="inline">Inline --token flag</option>
                </select>
              </Field>
              {config.tokenMode === 'inline' ? (
                <Field
                  id="jmap-inline-token"
                  label="Token Placeholder (--token)"
                  hint="Never commit real tokens to scripts."
                >
                  <input
                    id="jmap-inline-token"
                    type="text"
                    value={config.inlineToken}
                    onChange={(e) => onChange({ inlineToken: e.target.value })}
                    placeholder="fmu1-your-fastmail-token"
                    className={INPUT_CLASS}
                  />
                </Field>
              ) : (
                <Field id="jmap-folders" label="Folders (--folders)" hint="Comma-separated mailbox names.">
                  <input
                    id="jmap-folders"
                    type="text"
                    value={config.folders}
                    onChange={(e) => onChange({ folders: e.target.value })}
                    placeholder="Inbox,Sent,Archive"
                    className={INPUT_CLASS}
                  />
                </Field>
              )}
            </div>

            {config.tokenMode === 'inline' && (
              <Field id="jmap-folders-inline" label="Folders (--folders)" hint="Comma-separated mailbox names.">
                <input
                  id="jmap-folders-inline"
                  type="text"
                  value={config.folders}
                  onChange={(e) => onChange({ folders: e.target.value })}
                  placeholder="Inbox,Sent,Archive"
                  className={INPUT_CLASS}
                />
              </Field>
            )}
          </div>

          <div className="py-4 space-y-4">
            <h3 className="text-xs font-semibold text-slate-900">Checkpointing &amp; Telemetry</h3>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field id="jmap-checkpoint" label="Checkpoint JSON (--checkpoint)">
                <input
                  id="jmap-checkpoint"
                  type="text"
                  value={config.checkpoint}
                  onChange={(e) => onChange({ checkpoint: e.target.value })}
                  placeholder="./jmap_checkpoint.json"
                  className={INPUT_CLASS}
                />
              </Field>
              <Field id="jmap-max-per-folder" label="Max Messages/Folder (--max-per-folder)">
                <input
                  id="jmap-max-per-folder"
                  type="text"
                  inputMode="numeric"
                  value={config.maxPerFolder}
                  onChange={(e) => onChange({ maxPerFolder: e.target.value })}
                  placeholder="Unlimited"
                  className={INPUT_CLASS}
                />
              </Field>
              <Field
                id="jmap-log-file"
                label="Structured JSONL Log (--log-file)"
                hint="Load this file in the telemetry viewer above."
              >
                <input
                  id="jmap-log-file"
                  type="text"
                  value={config.logFile}
                  onChange={(e) => onChange({ logFile: e.target.value })}
                  placeholder="./jmap_sync.jsonl"
                  className={INPUT_CLASS}
                />
              </Field>
              <Field
                id="jmap-export-log-csv"
                label="Auto Export CSV (--export-log-csv)"
                hint="Requires --log-file to be set."
              >
                <input
                  id="jmap-export-log-csv"
                  type="text"
                  value={config.exportLogCsv}
                  onChange={(e) => onChange({ exportLogCsv: e.target.value })}
                  placeholder="./jmap_sync.csv"
                  className={INPUT_CLASS}
                />
              </Field>
              <Field id="jmap-log-summary" label="JSON Summary (--log-summary)">
                <input
                  id="jmap-log-summary"
                  type="text"
                  value={config.logSummary}
                  onChange={(e) => onChange({ logSummary: e.target.value })}
                  placeholder="./jmap_summary.json"
                  className={INPUT_CLASS}
                />
              </Field>
              <Field id="jmap-log-level" label="Log Level (--log-level)">
                <select
                  id="jmap-log-level"
                  value={config.logLevel}
                  onChange={(e) =>
                    onChange({ logLevel: e.target.value as Mail2JmapConfig['logLevel'] })
                  }
                  className={SELECT_CLASS}
                >
                  <option value="DEBUG">DEBUG</option>
                  <option value="INFO">INFO (default)</option>
                  <option value="WARN">WARN</option>
                  <option value="ERROR">ERROR</option>
                </select>
              </Field>
            </div>

            <div className="flex flex-wrap gap-x-5 gap-y-2 pt-1">
              <ToggleCheckbox
                id="jmap-no-progress"
                checked={config.noProgress}
                label="Disable progress bar (--no-progress)"
                onChange={(noProgress) => onChange({ noProgress })}
              />
              <ToggleCheckbox
                id="jmap-quiet"
                checked={config.quiet}
                label="Quiet mode (--quiet)"
                onChange={(quiet) => onChange({ quiet })}
              />
            </div>
          </div>
        </>
      ) : (
        <div className="py-4 space-y-4">
          <h3 className="text-xs font-semibold text-slate-900">Telemetry CSV Export Filters</h3>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Field id="jmap-exp-in" label="Input JSONL Telemetry File" required>
              <input
                id="jmap-exp-in"
                type="text"
                value={config.exportInput}
                onChange={(e) => onChange({ exportInput: e.target.value })}
                placeholder="samples/jmap_logs/fastmail_sync_with_errors.jsonl"
                className={INPUT_CLASS}
              />
            </Field>
            <Field id="jmap-exp-out" label="Output CSV File" hint="Leave blank for <input>.csv or use '-' for stdout.">
              <input
                id="jmap-exp-out"
                type="text"
                value={config.exportOutput}
                onChange={(e) => onChange({ exportOutput: e.target.value })}
                placeholder="./telemetry_export.csv"
                className={INPUT_CLASS}
              />
            </Field>
            <Field id="jmap-exp-level" label="Severity Filter (--level)">
              <select
                id="jmap-exp-level"
                value={config.exportLevel}
                onChange={(e) =>
                  onChange({ exportLevel: e.target.value as Mail2JmapConfig['exportLevel'] })
                }
                className={SELECT_CLASS}
              >
                <option value="ALL">All levels</option>
                <option value="ERROR">ERROR</option>
                <option value="WARN">WARN</option>
                <option value="INFO">INFO</option>
                <option value="DEBUG">DEBUG</option>
              </select>
            </Field>
            <Field id="jmap-exp-event" label="Event Type (--event)" hint="e.g. api_call,reconciliation_error">
              <input
                id="jmap-exp-event"
                type="text"
                value={config.exportEventType}
                onChange={(e) => onChange({ exportEventType: e.target.value })}
                placeholder="api_call,reconciliation_error"
                className={INPUT_CLASS}
              />
            </Field>
            <Field id="jmap-exp-folder" label="Folder Filter (--folder)">
              <input
                id="jmap-exp-folder"
                type="text"
                value={config.exportFolder}
                onChange={(e) => onChange({ exportFolder: e.target.value })}
                placeholder="Legal Hold"
                className={INPUT_CLASS}
              />
            </Field>
            <Field id="jmap-exp-method" label="JMAP Method (--method)">
              <input
                id="jmap-exp-method"
                type="text"
                value={config.exportMethod}
                onChange={(e) => onChange({ exportMethod: e.target.value })}
                placeholder="Email/get"
                className={INPUT_CLASS}
              />
            </Field>
            <Field id="jmap-exp-search" label="Search Substring (--search)">
              <input
                id="jmap-exp-search"
                type="text"
                value={config.exportSearch}
                onChange={(e) => onChange({ exportSearch: e.target.value })}
                placeholder="timeout"
                className={INPUT_CLASS}
              />
            </Field>
            <Field id="jmap-exp-since" label="Since UTC (--since)">
              <input
                id="jmap-exp-since"
                type="text"
                value={config.exportSince}
                onChange={(e) => onChange({ exportSince: e.target.value })}
                placeholder="2026-12-08T16:15:00Z"
                className={INPUT_CLASS}
              />
            </Field>
          </div>
          <div className="flex flex-wrap gap-x-5 gap-y-2 pt-1">
            <ToggleCheckbox
              id="jmap-exp-raw"
              checked={config.includeRaw}
              label="Include raw_json column (--include-raw)"
              onChange={(includeRaw) => onChange({ includeRaw })}
            />
            <ToggleCheckbox
              id="jmap-exp-json"
              checked={config.asJson}
              label="JSON summary (--json)"
              onChange={(asJson) => onChange({ asJson })}
            />
            <ToggleCheckbox
              id="jmap-exp-quiet"
              checked={config.quiet}
              label="Quiet (--quiet)"
              onChange={(quiet) => onChange({ quiet })}
            />
          </div>
        </div>
      )}
    </div>
  );
}

export function Mail2BatchForm({
  config,
  onChange,
}: {
  config: Mail2BatchConfig;
  onChange: (patch: Partial<Mail2BatchConfig>) => void;
}) {
  return (
    <div className="divide-y divide-slate-100">
      <SubModeBar
        label="Subcommand"
        value={config.mode}
        onChange={(mode) => onChange({ mode })}
        options={[
          { value: 'run', label: 'Run Queue' },
          { value: 'init', label: 'Init Manifest' },
          { value: 'export', label: 'Export Queue → CSV' },
        ]}
      />

      {config.mode === 'run' ? (
        <>
          <div className="py-4 space-y-4">
            <h3 className="text-xs font-semibold text-slate-900">Manifest &amp; Concurrency</h3>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field id="batch-manifest" label="Batch Manifest JSON" required>
                <input
                  id="batch-manifest"
                  type="text"
                  value={config.manifest}
                  onChange={(e) => onChange({ manifest: e.target.value })}
                  placeholder="./batch_manifest.json"
                  className={INPUT_CLASS}
                />
              </Field>
              <div className="grid grid-cols-2 gap-3">
                <Field id="batch-concurrency" label="Workers (--concurrency)">
                  <input
                    id="batch-concurrency"
                    type="text"
                    inputMode="numeric"
                    value={config.concurrency}
                    onChange={(e) => onChange({ concurrency: e.target.value })}
                    placeholder="2"
                    className={INPUT_CLASS}
                  />
                </Field>
                <Field id="batch-on-error" label="On Error (--on-error)">
                  <select
                    id="batch-on-error"
                    value={config.onError}
                    onChange={(e) =>
                      onChange({ onError: e.target.value as Mail2BatchConfig['onError'] })
                    }
                    className={SELECT_CLASS}
                  >
                    <option value="">Manifest default</option>
                    <option value="continue">continue</option>
                    <option value="stop">stop (fail-fast)</option>
                  </select>
                </Field>
              </div>
              <Field id="batch-only" label="Only Job IDs (--only)" hint="Comma-separated job IDs.">
                <input
                  id="batch-only"
                  type="text"
                  value={config.onlyJobs}
                  onChange={(e) => onChange({ onlyJobs: e.target.value })}
                  placeholder="legacy-olm-to-mbox,legal-hold-pst"
                  className={INPUT_CLASS}
                />
              </Field>
              <Field id="batch-skip" label="Skip Job IDs (--skip)" hint="Comma-separated job IDs.">
                <input
                  id="batch-skip"
                  type="text"
                  value={config.skipJobs}
                  onChange={(e) => onChange({ skipJobs: e.target.value })}
                  placeholder="optional-archive"
                  className={INPUT_CLASS}
                />
              </Field>
            </div>
          </div>

          <div className="py-4 space-y-4">
            <h3 className="text-xs font-semibold text-slate-900">Checkpointing, Reports &amp; Verification</h3>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <Field id="batch-checkpoint" label="Checkpoint (--checkpoint)">
                <input
                  id="batch-checkpoint"
                  type="text"
                  value={config.checkpoint}
                  onChange={(e) => onChange({ checkpoint: e.target.value })}
                  placeholder="./batch_checkpoint.json"
                  className={INPUT_CLASS}
                />
              </Field>
              <Field id="batch-report" label="JSON Report (--report)">
                <input
                  id="batch-report"
                  type="text"
                  value={config.report}
                  onChange={(e) => onChange({ report: e.target.value })}
                  placeholder="./batch_report.json"
                  className={INPUT_CLASS}
                />
              </Field>
              <Field id="batch-export-csv" label="Auto CSV (--export-csv)">
                <input
                  id="batch-export-csv"
                  type="text"
                  value={config.exportCsv}
                  onChange={(e) => onChange({ exportCsv: e.target.value })}
                  placeholder="./batch_report.csv"
                  className={INPUT_CLASS}
                />
              </Field>
            </div>

            <div className="flex flex-wrap gap-x-5 gap-y-2 pt-1">
              <ToggleCheckbox
                id="batch-resume"
                checked={config.resume}
                label="Resume checkpoint (--resume)"
                onChange={(resume) => onChange({ resume })}
              />
              <ToggleCheckbox
                id="batch-validate-after"
                checked={config.validateAfter}
                label="Validate after each job (--validate-after)"
                onChange={(validateAfter) => onChange({ validateAfter })}
              />
              <ToggleCheckbox
                id="batch-validate-only"
                checked={config.validateOnly}
                label="Validate manifest only (--validate-only)"
                onChange={(validateOnly) => onChange({ validateOnly })}
              />
              <ToggleCheckbox
                id="batch-dry-run"
                checked={config.dryRun}
                label="Dry run (--dry-run)"
                onChange={(dryRun) => onChange({ dryRun })}
              />
              <ToggleCheckbox
                id="batch-json"
                checked={config.asJson}
                label="Print JSON (--json)"
                onChange={(asJson) => onChange({ asJson })}
              />
              <ToggleCheckbox
                id="batch-quiet"
                checked={config.quiet}
                label="Quiet (--quiet)"
                onChange={(quiet) => onChange({ quiet })}
              />
            </div>
          </div>
        </>
      ) : config.mode === 'init' ? (
        <div className="py-4 space-y-4">
          <h3 className="text-xs font-semibold text-slate-900">Scaffold v1.0 Batch Manifest</h3>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Field id="batch-init-out" label="Destination Manifest Path" required>
              <input
                id="batch-init-out"
                type="text"
                value={config.initOutput}
                onChange={(e) => onChange({ initOutput: e.target.value })}
                placeholder="./batch_manifest.json"
                className={INPUT_CLASS}
              />
            </Field>
            <Field
              id="batch-init-scan"
              label="Auto-Scan Folder (--scan)"
              hint="Leave blank for a starter template, or provide a directory to discover archives."
            >
              <input
                id="batch-init-scan"
                type="text"
                value={config.initScanDir}
                onChange={(e) => onChange({ initScanDir: e.target.value })}
                placeholder="./archives"
                className={INPUT_CLASS}
              />
            </Field>
            <Field id="batch-init-to" label="Target Format (--to)">
              <select
                id="batch-init-to"
                value={config.initTargetFormat}
                onChange={(e) =>
                  onChange({
                    initTargetFormat: e.target.value as Mail2BatchConfig['initTargetFormat'],
                  })
                }
                className={SELECT_CLASS}
              >
                <option value="eml">eml (directory tree)</option>
                <option value="mbox">mbox (standard mboxrd)</option>
                <option value="pst">pst (Windows Outlook PST)</option>
              </select>
            </Field>
            <Field id="batch-init-out-dir" label="Base Output Directory (--out-dir)">
              <input
                id="batch-init-out-dir"
                type="text"
                value={config.initOutDir}
                onChange={(e) => onChange({ initOutDir: e.target.value })}
                placeholder="./batch_out"
                className={INPUT_CLASS}
              />
            </Field>
            <Field id="batch-init-name" label="Batch Name (--name)">
              <input
                id="batch-init-name"
                type="text"
                value={config.initName}
                onChange={(e) => onChange({ initName: e.target.value })}
                placeholder="Q4 Mailbox Migration"
                className={INPUT_CLASS}
              />
            </Field>
            <div className="grid grid-cols-2 gap-3">
              <Field id="batch-init-conc" label="Concurrency">
                <input
                  id="batch-init-conc"
                  type="text"
                  inputMode="numeric"
                  value={config.initConcurrency}
                  onChange={(e) => onChange({ initConcurrency: e.target.value })}
                  placeholder="2"
                  className={INPUT_CLASS}
                />
              </Field>
              <Field id="batch-init-err" label="On Error">
                <select
                  id="batch-init-err"
                  value={config.initOnError}
                  onChange={(e) =>
                    onChange({
                      initOnError: e.target.value as Mail2BatchConfig['initOnError'],
                    })
                  }
                  className={SELECT_CLASS}
                >
                  <option value="continue">continue</option>
                  <option value="stop">stop</option>
                </select>
              </Field>
            </div>
          </div>

          <div className="flex flex-wrap gap-x-5 gap-y-2 pt-1">
            <ToggleCheckbox
              id="batch-init-force"
              checked={config.initForce}
              label="Overwrite existing manifest (--force)"
              onChange={(initForce) => onChange({ initForce })}
            />
            <ToggleCheckbox
              id="batch-init-noval"
              checked={config.initNoValidateAfter}
              label="Disable default validation (--no-validate-after)"
              onChange={(initNoValidateAfter) => onChange({ initNoValidateAfter })}
            />
            <ToggleCheckbox
              id="batch-init-json"
              checked={config.asJson}
              label="JSON summary (--json)"
              onChange={(asJson) => onChange({ asJson })}
            />
          </div>
        </div>
      ) : (
        <div className="py-4 space-y-4">
          <h3 className="text-xs font-semibold text-slate-900">Batch Queue CSV Export</h3>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Field id="batch-exp-in" label="Input Queue / Report JSON" required>
              <input
                id="batch-exp-in"
                type="text"
                value={config.exportInput}
                onChange={(e) => onChange({ exportInput: e.target.value })}
                placeholder="samples/batch/sample_batch_queue_report.json"
                className={INPUT_CLASS}
              />
            </Field>
            <Field id="batch-exp-out" label="Output CSV Path" hint="Leave blank for <input>.csv or '-' for stdout.">
              <input
                id="batch-exp-out"
                type="text"
                value={config.exportOutput}
                onChange={(e) => onChange({ exportOutput: e.target.value })}
                placeholder="./batch_queue.csv"
                className={INPUT_CLASS}
              />
            </Field>
            <Field id="batch-exp-status" label="Status Filter (--status)">
              <select
                id="batch-exp-status"
                value={config.exportStatus}
                onChange={(e) =>
                  onChange({
                    exportStatus: e.target.value as Mail2BatchConfig['exportStatus'],
                  })
                }
                className={SELECT_CLASS}
              >
                <option value="all">all</option>
                <option value="running">running</option>
                <option value="completed">completed</option>
                <option value="failed">failed</option>
              </select>
            </Field>
            <Field id="batch-exp-fmt" label="Format Filter (--format)">
              <select
                id="batch-exp-fmt"
                value={config.exportFormat}
                onChange={(e) =>
                  onChange({
                    exportFormat: e.target.value as Mail2BatchConfig['exportFormat'],
                  })
                }
                className={SELECT_CLASS}
              >
                <option value="all">all</option>
                <option value="eml">eml</option>
                <option value="mbox">mbox</option>
                <option value="pst">pst</option>
              </select>
            </Field>
          </div>
          <div className="flex flex-wrap gap-x-5 gap-y-2 pt-1">
            <ToggleCheckbox
              id="batch-exp-opts"
              checked={config.includeOptions}
              label="Include options_json (--include-options)"
              onChange={(includeOptions) => onChange({ includeOptions })}
            />
            <ToggleCheckbox
              id="batch-exp-json"
              checked={config.asJson}
              label="JSON summary (--json)"
              onChange={(asJson) => onChange({ asJson })}
            />
            <ToggleCheckbox
              id="batch-exp-quiet"
              checked={config.quiet}
              label="Quiet (--quiet)"
              onChange={(quiet) => onChange({ quiet })}
            />
          </div>
        </div>
      )}
    </div>
  );
}

export function Mail2ValidateForm({
  config,
  onChange,
}: {
  config: Mail2ValidateConfig;
  onChange: (patch: Partial<Mail2ValidateConfig>) => void;
}) {
  return (
    <div className="divide-y divide-slate-100">
      <div className="pb-4 space-y-4">
        <h3 className="text-xs font-semibold text-slate-900">Target Archive &amp; Source Reconciliation</h3>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field
            id="val-target"
            label="Converted Target Path"
            hint="File or directory to verify against format specification."
            required
          >
            <input
              id="val-target"
              type="text"
              value={config.targetPath}
              onChange={(e) => onChange({ targetPath: e.target.value })}
              placeholder="./export_eml"
              className={INPUT_CLASS}
            />
          </Field>
          <Field
            id="val-source"
            label="Original Source Path (--source)"
            hint="Optional: reconciles counts, headers, and attachment parity."
          >
            <input
              id="val-source"
              type="text"
              value={config.sourcePath}
              onChange={(e) => onChange({ sourcePath: e.target.value })}
              placeholder="./archives/company_mail.mbox.gz"
              className={INPUT_CLASS}
            />
          </Field>
          <Field id="val-format" label="Expected Format (--expected-format)">
            <select
              id="val-format"
              value={config.expectedFormat}
              onChange={(e) =>
                onChange({
                  expectedFormat: e.target.value as Mail2ValidateConfig['expectedFormat'],
                })
              }
              className={SELECT_CLASS}
            >
              <option value="auto">Auto-detect format</option>
              <option value="eml_tree">eml_tree (EML directory)</option>
              <option value="eml">eml (single RFC 5322 file)</option>
              <option value="mbox">mbox (RFC 4155 / mboxrd)</option>
              <option value="pst">pst (MS-PST)</option>
              <option value="maildir">maildir (Maildir / Maildir++)</option>
              <option value="olm">olm (Outlook for Mac)</option>
              <option value="msg">msg (MS-CFB / OXMSG)</option>
              <option value="emlx">emlx (Apple Mail)</option>
              <option value="jmap">jmap (RFC 8620/8621 JSON)</option>
            </select>
          </Field>
          <Field id="val-max-issues" label="Max Listed Issues (--max-issues)" hint="Default 200.">
            <input
              id="val-max-issues"
              type="text"
              inputMode="numeric"
              value={config.maxIssues}
              onChange={(e) => onChange({ maxIssues: e.target.value })}
              placeholder="200"
              className={INPUT_CLASS}
            />
          </Field>
        </div>
      </div>

      <div className="py-4 space-y-3">
        <h3 className="text-xs font-semibold text-slate-900">Compliance &amp; Output Options</h3>
        <div className="flex flex-wrap gap-x-5 gap-y-2">
          <ToggleCheckbox
            id="val-strict"
            checked={config.strict}
            label="Strict RFC checks (--strict)"
            onChange={(strict) => onChange({ strict })}
          />
          <ToggleCheckbox
            id="val-deleted"
            checked={config.includeDeleted}
            label="Include deleted in reconciliation (--include-deleted)"
            onChange={(includeDeleted) => onChange({ includeDeleted })}
          />
          <ToggleCheckbox
            id="val-json"
            checked={config.asJson}
            label="Structured JSON report (--json)"
            onChange={(asJson) => onChange({ asJson })}
          />
          <ToggleCheckbox
            id="val-no-progress"
            checked={config.noProgress}
            label="Disable progress bar (--no-progress)"
            onChange={(noProgress) => onChange({ noProgress })}
          />
          <ToggleCheckbox
            id="val-quiet"
            checked={config.quiet}
            label="Quiet (--quiet)"
            onChange={(quiet) => onChange({ quiet })}
          />
        </div>
      </div>
    </div>
  );
}
