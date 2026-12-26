import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildInteractiveCliCommand,
  buildRunnableScript,
  CLI_BUILDER_PRESETS,
  createDefaultBuilderState,
  quoteForShell,
} from './interactiveCliBuilder';

test('quoteForShell handles POSIX and PowerShell special characters safely', () => {
  assert.equal(quoteForShell('./plain_file.mbox', 'posix'), './plain_file.mbox');
  assert.equal(
    quoteForShell("./Mail Archive/O'Connor.mbox", 'posix'),
    "'./Mail Archive/O'\\''Connor.mbox'"
  );
  assert.equal(quoteForShell('D:\\Mail\\Inbox.pst', 'powershell'), 'D:\\Mail\\Inbox.pst');
  assert.equal(
    quoteForShell("D:\\Mail Archive\\O'Connor.pst", 'powershell'),
    "'D:\\Mail Archive\\O''Connor.pst'"
  );
});

test('mail2mail builder generates eml, mbox, inspect, and doctor commands accurately', () => {
  const base = createDefaultBuilderState();
  base.multiline = false;
  base.mail2mail.source = './Takeout Mail/All Mail.mbox.gz';
  base.mail2mail.target = './Export EML';
  base.mail2mail.layout = 'month';
  base.mail2mail.naming = 'index';
  base.mail2mail.includeFolders = 'Inbox, Legal Hold';
  base.mail2mail.dedup = 'sha256';
  base.mail2mail.dryRun = true;

  const emlRes = buildInteractiveCliCommand(base);
  assert.equal(emlRes.hasErrors, false);
  assert.ok(emlRes.command.startsWith("mail2mail eml './Takeout Mail/All Mail.mbox.gz' './Export EML'"));
  assert.ok(emlRes.command.includes('--layout month'));
  assert.ok(emlRes.command.includes('--naming index'));
  assert.ok(emlRes.command.includes('--dedup sha256'));
  assert.ok(emlRes.command.includes('--include-folder Inbox'));
  assert.ok(emlRes.command.includes("--include-folder 'Legal Hold'"));
  assert.ok(emlRes.command.includes('--dry-run'));

  base.mail2mail.mode = 'doctor';
  base.mail2mail.asJson = true;
  const docRes = buildInteractiveCliCommand(base);
  assert.equal(docRes.command, 'mail2mail doctor --json');

  base.mail2mail.mode = 'inspect';
  base.mail2mail.source = '';
  const badInspect = buildInteractiveCliCommand(base);
  assert.equal(badInspect.hasErrors, true);
  assert.ok(badInspect.validationIssues.some((i) => i.field === 'source'));
});

test('mail2pst builder supports single-PST and multi-PST PowerShell modes with python invocation', () => {
  const state = createDefaultBuilderState();
  state.activeTool = 'mail2pst';
  state.shell = 'powershell';
  state.invocation = 'python';
  state.multiline = true;
  state.mail2pst.outputMode = 'multi';
  state.mail2pst.source = 'D:\\Mail Archive\\Export';
  state.mail2pst.outDir = 'D:\\PST Exports';
  state.mail2pst.baseName = 'Legal';
  state.mail2pst.splitByYear = true;
  state.mail2pst.splitPst = '15GB';
  state.mail2pst.overwritePst = true;

  const res = buildInteractiveCliCommand(state);
  assert.equal(res.hasErrors, false);
  assert.ok(res.command.startsWith('python mail2pst.py `'));
  assert.ok(res.command.includes("--src 'D:\\Mail Archive\\Export'"));
  assert.ok(res.command.includes("--out-dir 'D:\\PST Exports'"));
  assert.ok(res.command.includes('--base-name Legal'));
  assert.ok(res.command.includes('--split-by year'));
  assert.ok(res.command.includes('--split-pst 15GB'));
  assert.ok(res.command.includes('--overwrite-pst'));
});

test('mail2jmap builder enforces --export-log-csv requiring --log-file and supports export subcommand', () => {
  const state = createDefaultBuilderState();
  state.activeTool = 'mail2jmap';
  state.multiline = false;
  state.mail2jmap.mode = 'sync';
  state.mail2jmap.logFile = '';
  state.mail2jmap.exportLogCsv = './out.csv';

  const invalid = buildInteractiveCliCommand(state);
  assert.equal(invalid.hasErrors, true);
  assert.ok(invalid.validationIssues.some((i) => i.field === 'exportLogCsv'));
  assert.ok(invalid.envSetupLine?.includes('export MAIL2MAIL_JMAP_TOKEN='));

  state.mail2jmap.mode = 'export';
  state.mail2jmap.exportInput = 'samples/jmap_logs/fastmail_sync_with_errors.jsonl';
  state.mail2jmap.exportOutput = 'errors.csv';
  state.mail2jmap.exportLevel = 'ERROR';
  state.mail2jmap.includeRaw = true;

  const exp = buildInteractiveCliCommand(state);
  assert.equal(exp.hasErrors, false);
  assert.equal(
    exp.command,
    'mail2jmap export samples/jmap_logs/fastmail_sync_with_errors.jsonl errors.csv --level ERROR --include-raw'
  );
});

test('mail2batch builder handles run, init --scan, and export subcommands', () => {
  const state = createDefaultBuilderState();
  state.activeTool = 'mail2batch';
  state.multiline = false;
  state.invocation = 'python';

  // Run mode
  state.mail2batch.mode = 'run';
  state.mail2batch.manifest = './queue.json';
  state.mail2batch.onlyJobs = 'job-1,job-2';
  state.mail2batch.resume = true;
  state.mail2batch.validateAfter = true;
  const runRes = buildInteractiveCliCommand(state);
  assert.equal(runRes.hasErrors, false);
  assert.ok(runRes.command.startsWith('python3 mail_batch.py ./queue.json'));
  assert.ok(runRes.command.includes("--only 'job-1,job-2'"));
  assert.ok(runRes.command.includes('--resume'));
  assert.ok(runRes.command.includes('--validate-after'));

  // Init mode
  state.mail2batch.mode = 'init';
  state.mail2batch.initOutput = './new_manifest.json';
  state.mail2batch.initScanDir = './archives';
  state.mail2batch.initTargetFormat = 'mbox';
  state.mail2batch.initForce = true;
  const initRes = buildInteractiveCliCommand(state);
  assert.equal(initRes.hasErrors, false);
  assert.ok(initRes.command.includes('init ./new_manifest.json --scan ./archives --to mbox'));
  assert.ok(initRes.command.includes('--force'));

  // Export mode
  state.mail2batch.mode = 'export';
  state.mail2batch.exportInput = './batch_report.json';
  state.mail2batch.exportOutput = './failed_tasks.csv';
  state.mail2batch.exportStatus = 'failed';
  state.mail2batch.includeOptions = true;
  const expRes = buildInteractiveCliCommand(state);
  assert.equal(expRes.hasErrors, false);
  assert.ok(
    expRes.command.includes('export ./batch_report.json ./failed_tasks.csv --status failed --include-options')
  );
});

test('mail2mail_validate builder generates strict source reconciliation commands and runnable scripts', () => {
  const state = createDefaultBuilderState();
  state.activeTool = 'mail2mail_validate';
  state.multiline = false;
  state.mail2mail_validate.targetPath = './out/archive.mbox';
  state.mail2mail_validate.expectedFormat = 'mbox';
  state.mail2mail_validate.sourcePath = './src/original.olm';
  state.mail2mail_validate.strict = true;
  state.mail2mail_validate.asJson = true;

  const res = buildInteractiveCliCommand(state);
  assert.equal(res.hasErrors, false);
  assert.equal(
    res.command,
    'mail2mail_validate ./out/archive.mbox --expected-format mbox --source ./src/original.olm --strict --json'
  );

  const sh = buildRunnableScript(res, 'posix');
  assert.equal(sh.filename, 'run_mail2mail_validate.sh');
  assert.ok(sh.content.includes('#!/usr/bin/env bash'));
  assert.ok(sh.content.includes('set -euo pipefail'));

  const ps = buildRunnableScript(res, 'powershell');
  assert.equal(ps.filename, 'run_mail2mail_validate.ps1');
  assert.ok(ps.content.includes('$ErrorActionPreference = "Stop"'));
});

test('all built-in presets produce valid commands without errors', () => {
  for (const preset of CLI_BUILDER_PRESETS) {
    const base = createDefaultBuilderState();
    const configured = preset.apply(base);
    const result = buildInteractiveCliCommand(configured);
    assert.equal(
      result.hasErrors,
      false,
      `Preset ${preset.id} unexpectedly failed validation: ${JSON.stringify(result.validationIssues)}`
    );
    assert.ok(result.command.length > 0);
  }
});

test('quoteForShell escapes Unicode PowerShell single quotes and line separators', () => {
  const curly = quoteForShell("CEO\u2019s\u2018Archive\u201a\u201b's\u2028dir", 'powershell');
  assert.equal(curly, "'CEO\u2019\u2019s\u2018\u2018Archive\u201a\u201a\u201b\u201b''s dir'");
  const nel = quoteForShell('foo\u0085bar\u2029baz', 'powershell');
  assert.equal(nel, "'foo bar baz'");
});
