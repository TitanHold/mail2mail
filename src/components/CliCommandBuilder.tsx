import { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  Check,
  Copy,
  Download,
  FolderSync,
  RotateCcw,
  Terminal,
} from 'lucide-react';
import { copyTextToClipboard } from '../utils/clipboard';
import {
  buildInteractiveCliCommand,
  buildRunnableScript,
  CLI_BUILDER_PRESETS,
  CLI_TOOLS_METADATA,
  createDefaultBuilderState,
  type ActiveWorkspacePaths,
  type CliToolId,
  type InteractiveCliBuilderState,
  type InvocationStyle,
  type ShellDialect,
} from '../utils/interactiveCliBuilder';
import {
  Mail2BatchForm,
  Mail2JmapForm,
  Mail2MailForm,
  Mail2PstForm,
  Mail2ValidateForm,
} from './CliToolForms';

interface CliCommandBuilderProps {
  workspacePaths?: ActiveWorkspacePaths;
}

export function CliCommandBuilder({ workspacePaths }: CliCommandBuilderProps) {
  const [state, setState] = useState<InteractiveCliBuilderState>(() =>
    createDefaultBuilderState(workspacePaths)
  );
  const [copied, setCopied] = useState(false);
  const [downloaded, setDownloaded] = useState(false);
  const copyTimerRef = useRef<number | null>(null);
  const downloadTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
      if (downloadTimerRef.current !== null) window.clearTimeout(downloadTimerRef.current);
    };
  }, []);

  const built = useMemo(() => buildInteractiveCliCommand(state), [state]);
  const activeMeta = useMemo(
    () => CLI_TOOLS_METADATA.find((item) => item.id === state.activeTool) ?? CLI_TOOLS_METADATA[0],
    [state.activeTool]
  );
  const toolPresets = useMemo(
    () => CLI_BUILDER_PRESETS.filter((preset) => preset.tool === state.activeTool),
    [state.activeTool]
  );

  const hasWorkspaceSyncPaths = Boolean(
    workspacePaths?.jmapLogFile?.trim() || workspacePaths?.batchQueueFile?.trim()
  );

  const handleSelectTool = (tool: CliToolId) => {
    setState((prev) => ({ ...prev, activeTool: tool }));
  };

  const handleApplyWorkspacePaths = () => {
    const logPath = workspacePaths?.jmapLogFile?.trim();
    const batchPath = workspacePaths?.batchQueueFile?.trim();
    setState((prev) => ({
      ...prev,
      mail2jmap: logPath
        ? {
            ...prev.mail2jmap,
            logFile: logPath,
            exportInput: logPath,
            exportOutput: logPath.replace(/\.(jsonl|log|ndjson)$/i, '.csv'),
          }
        : prev.mail2jmap,
      mail2batch: batchPath
        ? {
            ...prev.mail2batch,
            manifest: batchPath,
            exportInput: batchPath,
            exportOutput: batchPath.replace(/\.json$/i, '.csv'),
          }
        : prev.mail2batch,
    }));
  };

  const handleResetTool = () => {
    const fresh = createDefaultBuilderState(workspacePaths);
    setState((prev) => ({
      ...prev,
      [prev.activeTool]: fresh[prev.activeTool],
    }));
  };

  const handleCopyCommand = async () => {
    const ok = await copyTextToClipboard(built.command);
    if (!ok) return;
    setCopied(true);
    if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
    copyTimerRef.current = window.setTimeout(() => {
      setCopied(false);
      copyTimerRef.current = null;
    }, 2000);
  };

  const handleDownloadScript = () => {
    const script = buildRunnableScript(built, state.shell);
    const blob = new Blob([script.content], { type: script.mimeType });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = script.filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);

    setDownloaded(true);
    if (downloadTimerRef.current !== null) window.clearTimeout(downloadTimerRef.current);
    downloadTimerRef.current = window.setTimeout(() => {
      setDownloaded(false);
      downloadTimerRef.current = null;
    }, 2200);
  };

  const errorIssues = built.validationIssues.filter((i) => i.severity === 'error');
  const warningIssues = built.validationIssues.filter((i) => i.severity === 'warning');

  return (
    <section
      id="cli-builder"
      aria-labelledby="cli-builder-heading"
      className="scroll-mt-20 space-y-4"
    >
      <div className="flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h2 id="cli-builder-heading" className="text-base font-semibold text-slate-900">
            Interactive CLI Command Builder
          </h2>
          <p className="text-xs text-slate-500">
            Configure parameters and generate ready-to-run local shell commands for{' '}
            <code className="font-mono text-slate-700">mail2mail</code>,{' '}
            <code className="font-mono text-slate-700">mail2pst</code>,{' '}
            <code className="font-mono text-slate-700">mail2jmap</code>,{' '}
            <code className="font-mono text-slate-700">mail2batch</code>, and{' '}
            <code className="font-mono text-slate-700">mail2mail_validate</code>.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 shrink-0">
          {hasWorkspaceSyncPaths && (
            <button
              type="button"
              onClick={handleApplyWorkspacePaths}
              className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 hover:text-slate-900 transition-colors cursor-pointer whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
            >
              <FolderSync className="h-3.5 w-3.5 text-slate-500" aria-hidden="true" />
              <span>Use Active Workspace Paths</span>
            </button>
          )}
          <button
            type="button"
            onClick={handleResetTool}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 hover:text-slate-900 transition-colors cursor-pointer whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
          >
            <RotateCcw className="h-3.5 w-3.5 text-slate-500" aria-hidden="true" />
            <span>Reset Tool</span>
          </button>
        </div>
      </div>

      <div className="rounded-lg border border-slate-200 bg-white overflow-x-clip">
        {/* Tool selector tabs */}
        <div className="rounded-t-lg border-b border-slate-200 bg-slate-50/70 px-4 pt-3">
          <div
            role="tablist"
            aria-label="Select mail2mail CLI executable"
            className="flex items-center gap-1 overflow-x-auto"
          >
            {CLI_TOOLS_METADATA.map((tool) => {
              const active = tool.id === state.activeTool;
              return (
                <button
                  key={tool.id}
                  id={`cli-tab-${tool.id}`}
                  role="tab"
                  type="button"
                  aria-selected={active}
                  aria-controls={`cli-panel-${tool.id}`}
                  onClick={() => handleSelectTool(tool.id)}
                  className={`border-b-2 px-3.5 py-2 font-mono text-xs font-medium transition-colors whitespace-nowrap shrink-0 cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 ${
                    active
                      ? 'border-slate-900 bg-white text-slate-900 rounded-t-md'
                      : 'border-transparent text-slate-600 hover:text-slate-900 hover:bg-white/60 rounded-t-md'
                  }`}
                >
                  {tool.label}
                </button>
              );
            })}
          </div>
        </div>

        {/* Active tool metadata & presets strip */}
        <div className="border-b border-slate-200 px-4 py-3 sm:px-5 flex flex-col gap-2.5 lg:flex-row lg:items-center lg:justify-between">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs">
              <span className="font-medium text-slate-900">{activeMeta.shortDesc}</span>
              <span className="text-slate-300" aria-hidden="true">
                ·
              </span>
              <span className="text-slate-500">{activeMeta.platformNote}</span>
              <span className="text-slate-300" aria-hidden="true">
                ·
              </span>
              <span className="font-mono text-slate-500">{activeMeta.pythonScript}</span>
            </div>
          </div>

          {toolPresets.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 shrink-0">
              <span className="text-[11px] font-medium text-slate-500 mr-0.5">Presets:</span>
              {toolPresets.map((preset) => (
                <button
                  key={preset.id}
                  type="button"
                  title={preset.description}
                  onClick={() => setState((prev) => preset.apply(prev))}
                  className="rounded-md border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:border-slate-300 hover:bg-slate-100 hover:text-slate-900 transition-colors cursor-pointer whitespace-nowrap shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
                >
                  {preset.label}
                </button>
              ))}
            </div>
          )}
        </div>

        {/* 12-column form + live terminal preview */}
        <div
          id={`cli-panel-${state.activeTool}`}
          role="tabpanel"
          aria-labelledby={`cli-tab-${state.activeTool}`}
          className="grid grid-cols-1 lg:grid-cols-12 divide-y lg:divide-y-0 lg:divide-x divide-slate-200"
        >
          {/* Left 7 columns: parameter configuration form */}
          <div className="lg:col-span-7 p-4 sm:p-5">
            {state.activeTool === 'mail2mail' && (
              <Mail2MailForm
                config={state.mail2mail}
                onChange={(patch) =>
                  setState((prev) => ({
                    ...prev,
                    mail2mail: { ...prev.mail2mail, ...patch },
                  }))
                }
              />
            )}
            {state.activeTool === 'mail2pst' && (
              <Mail2PstForm
                config={state.mail2pst}
                onChange={(patch) =>
                  setState((prev) => ({
                    ...prev,
                    mail2pst: { ...prev.mail2pst, ...patch },
                  }))
                }
              />
            )}
            {state.activeTool === 'mail2jmap' && (
              <Mail2JmapForm
                config={state.mail2jmap}
                onChange={(patch) =>
                  setState((prev) => ({
                    ...prev,
                    mail2jmap: { ...prev.mail2jmap, ...patch },
                  }))
                }
              />
            )}
            {state.activeTool === 'mail2batch' && (
              <Mail2BatchForm
                config={state.mail2batch}
                onChange={(patch) =>
                  setState((prev) => ({
                    ...prev,
                    mail2batch: { ...prev.mail2batch, ...patch },
                  }))
                }
              />
            )}
            {state.activeTool === 'mail2mail_validate' && (
              <Mail2ValidateForm
                config={state.mail2mail_validate}
                onChange={(patch) =>
                  setState((prev) => ({
                    ...prev,
                    mail2mail_validate: { ...prev.mail2mail_validate, ...patch },
                  }))
                }
              />
            )}
          </div>

          {/* Right 5 columns: live shell command preview + validation + flag breakdown */}
          <div className="lg:col-span-5 bg-slate-50/50 p-4 sm:p-5">
            <div className="lg:sticky lg:top-20 space-y-4">
              {/* Shell dialect, invocation, and formatting controls */}
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <div
                    role="group"
                    aria-label="Shell syntax"
                    className="inline-flex rounded-md border border-slate-200 bg-white p-0.5"
                  >
                    {(
                      [
                        { id: 'posix', label: 'POSIX' },
                        { id: 'powershell', label: 'PowerShell' },
                      ] as const satisfies readonly { id: ShellDialect; label: string }[]
                    ).map((opt) => (
                      <button
                        key={opt.id}
                        type="button"
                        aria-pressed={state.shell === opt.id}
                        onClick={() => setState((prev) => ({ ...prev, shell: opt.id }))}
                        className={`rounded-xs px-2 py-1 text-[11px] font-medium transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                          state.shell === opt.id
                            ? 'bg-slate-900 text-white'
                            : 'text-slate-600 hover:text-slate-900'
                        }`}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>

                  <div
                    role="group"
                    aria-label="CLI invocation style"
                    className="inline-flex rounded-md border border-slate-200 bg-white p-0.5"
                  >
                    {(
                      [
                        { id: 'installed', label: 'CLI' },
                        { id: 'python', label: 'python' },
                      ] as const satisfies readonly { id: InvocationStyle; label: string }[]
                    ).map((opt) => (
                      <button
                        key={opt.id}
                        type="button"
                        aria-pressed={state.invocation === opt.id}
                        onClick={() => setState((prev) => ({ ...prev, invocation: opt.id }))}
                        className={`rounded-xs px-2 py-1 font-mono text-[11px] font-medium transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                          state.invocation === opt.id
                            ? 'bg-slate-900 text-white'
                            : 'text-slate-600 hover:text-slate-900'
                        }`}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>
                </div>

                <button
                  type="button"
                  aria-pressed={state.multiline}
                  onClick={() => setState((prev) => ({ ...prev, multiline: !prev.multiline }))}
                  className="rounded-md border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100 transition-colors cursor-pointer whitespace-nowrap shrink-0"
                >
                  {state.multiline ? 'Multi-line' : 'Single-line'}
                </button>
              </div>

              {/* Validation alerts */}
              {errorIssues.length > 0 && (
                <div
                  role="alert"
                  className="rounded-md border border-red-200 bg-red-50 px-3 py-2.5 text-xs text-red-800 space-y-1"
                >
                  <div className="flex items-center gap-1.5 font-semibold text-red-900">
                    <AlertCircle className="h-3.5 w-3.5 shrink-0 text-red-600" aria-hidden="true" />
                    <span>
                      {errorIssues.length} required parameter{errorIssues.length === 1 ? '' : 's'} incomplete
                    </span>
                  </div>
                  <ul className="list-disc pl-5 space-y-0.5 text-[11px] text-red-700">
                    {errorIssues.map((issue, idx) => (
                      <li key={`${issue.field}-${idx}`}>{issue.message}</li>
                    ))}
                  </ul>
                </div>
              )}

              {warningIssues.length > 0 && (
                <div className="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900 space-y-1">
                  <div className="flex items-center gap-1.5 font-medium text-amber-900">
                    <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-600" aria-hidden="true" />
                    <span>Advisory</span>
                  </div>
                  <ul className="list-disc pl-5 space-y-0.5 text-[11px] text-amber-800">
                    {warningIssues.map((issue, idx) => (
                      <li key={`${issue.field}-${idx}`}>{issue.message}</li>
                    ))}
                  </ul>
                </div>
              )}

              {/* Dark terminal preview */}
              <div className="rounded-lg border border-slate-800 bg-slate-900 overflow-hidden">
                <div className="flex items-center justify-between gap-2 border-b border-slate-800 px-3.5 py-2 text-[11px] text-slate-400">
                  <span className="inline-flex items-center gap-1.5 font-mono truncate">
                    <Terminal className="h-3.5 w-3.5 text-slate-400 shrink-0" aria-hidden="true" />
                    <span className="text-slate-200">{built.tool}</span>
                    <span aria-hidden="true">·</span>
                    <span>{state.shell === 'powershell' ? 'PowerShell' : 'bash / zsh'}</span>
                  </span>
                  <span className="font-mono tabular-nums shrink-0">
                    {built.flagExplanations.length} option{built.flagExplanations.length === 1 ? '' : 's'}
                  </span>
                </div>

                <pre
                  data-testid="cli-builder-output"
                  className="overflow-x-auto p-3.5 font-mono text-xs leading-relaxed text-sky-200 select-all"
                >
                  <code>{built.command}</code>
                </pre>

                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800 bg-slate-950/60 px-3.5 py-2.5">
                  <button
                    type="button"
                    disabled={built.hasErrors}
                    onClick={() => void handleCopyCommand()}
                    className="inline-flex items-center gap-1.5 rounded-md bg-white px-3 py-1.5 text-xs font-medium text-slate-900 hover:bg-slate-100 transition-colors cursor-pointer whitespace-nowrap shrink-0 disabled:opacity-45 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
                  >
                    {copied ? (
                      <>
                        <Check className="h-3.5 w-3.5 text-emerald-600" aria-hidden="true" />
                        <span className="text-emerald-700">Copied Command</span>
                      </>
                    ) : (
                      <>
                        <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                        <span>Copy Command</span>
                      </>
                    )}
                  </button>

                  <button
                    type="button"
                    disabled={built.hasErrors}
                    onClick={handleDownloadScript}
                    className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-100 hover:bg-slate-700 transition-colors cursor-pointer whitespace-nowrap shrink-0 disabled:opacity-45 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
                  >
                    {downloaded ? (
                      <>
                        <Check className="h-3.5 w-3.5 text-emerald-400" aria-hidden="true" />
                        <span className="text-emerald-300">
                          Saved {state.shell === 'powershell' ? '.ps1' : '.sh'}
                        </span>
                      </>
                    ) : (
                      <>
                        <Download className="h-3.5 w-3.5" aria-hidden="true" />
                        <span>Download {state.shell === 'powershell' ? '.ps1' : '.sh'}</span>
                      </>
                    )}
                  </button>
                </div>
              </div>

              {/* Active flags audit list */}
              {built.flagExplanations.length > 0 && (
                <div className="space-y-2 pt-1">
                  <h3 className="text-xs font-semibold text-slate-900">Active Options Breakdown</h3>
                  <dl className="divide-y divide-slate-200/80 border-t border-b border-slate-200/80">
                    {built.flagExplanations.map((item, idx) => (
                      <div
                        key={`${item.flag}-${idx}`}
                        className="py-1.5 flex items-baseline gap-2.5 text-[11px]"
                      >
                        <dt className="font-mono font-medium text-slate-900 shrink-0">
                          {item.flag}
                        </dt>
                        <dd className="text-slate-600 leading-snug">{item.detail}</dd>
                      </div>
                    ))}
                  </dl>
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
