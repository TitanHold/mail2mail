import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {
  computeTimeWindowPreset,
  datetimeLocalToUtcMs,
  filterLogByTimeRange,
  parseJmapJsonl,
} from './jmapLogParser.ts';
import {
  buildExportFilename,
  buildTelemetrySummaryCsv,
  escapeCsvCell,
  getReportPresetById,
  matchPresetForSections,
  REPORT_PRESETS,
} from './jmapReportExport.ts';
import { buildTelemetrySummaryPdfBytes } from './jmapPdfExport.ts';

describe('Report preset configuration', () => {
  it('matches built-in presets by sections and format and falls back to custom when modified', () => {
    assert.equal(REPORT_PRESETS.length, 4);

    for (const preset of REPORT_PRESETS) {
      assert.equal(
        matchPresetForSections(preset.sections, preset.defaultFormat),
        preset.id
      );
    }

    const exec = getReportPresetById('executive_summary');
    // Changing output format from PDF to CSV makes it a custom configuration
    assert.equal(matchPresetForSections(exec.sections, 'csv'), 'custom');
    // Toggling any section checkbox makes it custom
    assert.equal(
      matchPresetForSections(
        { ...exec.sections, includeMethodLatency: true },
        exec.defaultFormat
      ),
      'custom'
    );
  });

  it('includes preset slugs in generated export filenames', () => {
    const filePath = path.resolve(process.cwd(), 'samples/jmap_logs/fastmail_sync_with_errors.jsonl');
    const parsed = parseJmapJsonl(fs.readFileSync(filePath, 'utf-8'), 'fastmail_sync_with_errors.jsonl');

    assert.equal(
      buildExportFilename(parsed, 'csv', false, 'incident_triage'),
      'mail2mail-jmap-summary-incident-triage-jmap-fastmail-20261208-002-full.csv'
    );
    assert.equal(
      buildExportFilename(parsed, 'pdf', true, 'executive_summary'),
      'mail2mail-jmap-summary-executive-summary-jmap-fastmail-20261208-002-filtered.pdf'
    );
    assert.equal(
      buildExportFilename(parsed, 'pdf', false, 'custom'),
      'mail2mail-jmap-summary-custom-jmap-fastmail-20261208-002-full.pdf'
    );
  });
});

describe('CSV report export', () => {
  it('escapes quotes, commas, newlines, and spreadsheet formula prefixes', () => {
    assert.equal(escapeCsvCell('plain'), 'plain');
    assert.equal(escapeCsvCell('a,b'), '"a,b"');
    assert.equal(escapeCsvCell('say "hi"'), '"say ""hi"""');
    assert.equal(escapeCsvCell('=CMD()'), "'=CMD()");
    assert.equal(escapeCsvCell('+1+2'), "'+1+2");
    assert.equal(escapeCsvCell(-42), '-42');
    assert.equal(escapeCsvCell(null), '');
  });

  it('generates sanitized deterministic filenames for full and filtered exports', () => {
    const filePath = path.resolve(process.cwd(), 'samples/jmap_logs/fastmail_sync_with_errors.jsonl');
    const parsed = parseJmapJsonl(fs.readFileSync(filePath, 'utf-8'), 'fastmail_sync_with_errors.jsonl');

    assert.equal(
      buildExportFilename(parsed, 'csv', false),
      'mail2mail-jmap-summary-jmap-fastmail-20261208-002-full.csv'
    );
    assert.equal(
      buildExportFilename(parsed, 'pdf', true),
      'mail2mail-jmap-summary-jmap-fastmail-20261208-002-filtered.pdf'
    );
  });

  it('exports filtered KPI, folder, latency, HTTP status, and reconciliation sections to CSV', () => {
    const filePath = path.resolve(process.cwd(), 'samples/jmap_logs/fastmail_sync_with_errors.jsonl');
    const fullLog = parseJmapJsonl(fs.readFileSync(filePath, 'utf-8'), 'fastmail_sync_with_errors.jsonl');

    const preset = computeTimeWindowPreset(fullLog.startedAtUtc, fullLog.finishedAtUtc, 'second_half');
    const filtered = filterLogByTimeRange(
      fullLog,
      datetimeLocalToUtcMs(preset.startInput, 'start'),
      datetimeLocalToUtcMs(preset.endInput, 'end')
    );

    const csv = buildTelemetrySummaryCsv(filtered, {
      isTimeFiltered: true,
      totalEventsInLog: fullLog.events.length,
      windowStartUtc: `${preset.startInput}.000Z`,
      windowEndUtc: `${preset.endInput}.999Z`,
      generatedAtUtc: '2026-12-08T18:30:00.000Z',
    });

    assert.ok(csv.includes('METADATA,time_filter_active,true'));
    assert.ok(csv.includes(`METADATA,filtered_events,${filtered.events.length}`));
    assert.ok(csv.includes(`METADATA,total_events_in_log,${fullLog.events.length}`));
    assert.ok(csv.includes(`KPI_SUMMARY,messages_fetched,${filtered.syncTotals.messagesFetched}`));
    assert.ok(csv.includes('FOLDER_BREAKDOWN,mailbox_id,mailbox_name'));
    assert.ok(csv.includes('API_METHOD_LATENCY,method,calls'));
    assert.ok(csv.includes('RECONCILIATION_ERRORS,line_number,timestamp_utc'));
    assert.ok(csv.includes('EXPORT_COUNT_MISMATCH'));
  });

  it('omits deselected sections when exporting with the Incident & Error Triage preset', () => {
    const filePath = path.resolve(process.cwd(), 'samples/jmap_logs/fastmail_sync_with_errors.jsonl');
    const errLog = parseJmapJsonl(fs.readFileSync(filePath, 'utf-8'), 'fastmail_sync_with_errors.jsonl');
    const triagePreset = getReportPresetById('incident_triage');

    const csv = buildTelemetrySummaryCsv(errLog, {
      isTimeFiltered: false,
      totalEventsInLog: errLog.events.length,
      windowStartUtc: errLog.startedAtUtc,
      windowEndUtc: errLog.finishedAtUtc,
      generatedAtUtc: '2026-12-08T18:30:00.000Z',
      presetId: triagePreset.id,
      sections: triagePreset.sections,
    });

    assert.ok(csv.includes('METADATA,report_preset,incident_triage'));
    assert.ok(csv.includes('KPI_SUMMARY,messages_fetched,'));
    assert.ok(csv.includes('HTTP_STATUS_DISTRIBUTION,http_status,count,is_error'));
    assert.ok(csv.includes('RECONCILIATION_ERRORS,line_number,timestamp_utc'));
    assert.ok(!csv.includes('FOLDER_BREAKDOWN,mailbox_id,mailbox_name'));
    assert.ok(!csv.includes('API_METHOD_LATENCY,method,calls'));
  });
});

describe('PDF report export', () => {
  it('generates a valid PDF binary for both error-incident and clean JMAP sync logs', () => {
    const errPath = path.resolve(process.cwd(), 'samples/jmap_logs/fastmail_sync_with_errors.jsonl');
    const errLog = parseJmapJsonl(fs.readFileSync(errPath, 'utf-8'), 'fastmail_sync_with_errors.jsonl');

    const pdfBytes = buildTelemetrySummaryPdfBytes(errLog, {
      isTimeFiltered: true,
      totalEventsInLog: errLog.events.length,
      windowStartUtc: errLog.startedAtUtc,
      windowEndUtc: errLog.finishedAtUtc,
      generatedAtUtc: '2026-12-08T18:30:00.000Z',
    });

    assert.ok(pdfBytes instanceof Uint8Array);
    assert.ok(pdfBytes.byteLength > 2000);
    const asciiText = Buffer.from(pdfBytes).toString('latin1');
    assert.ok(asciiText.startsWith('%PDF-1.'), 'Expected valid PDF header');
    assert.ok(asciiText.includes('mail2mail'));
    assert.ok(asciiText.includes('Executive KPI Summary'));
    assert.ok(asciiText.includes('ATTACHMENT_BLOB_MISSING'));

    // Also verify clean run with 0 reconciliation errors
    const cleanPath = path.resolve(process.cwd(), 'samples/jmap_logs/fastmail_full_sync_clean.jsonl');
    const cleanLog = parseJmapJsonl(fs.readFileSync(cleanPath, 'utf-8'), 'fastmail_full_sync_clean.jsonl');
    const cleanPdfBytes = buildTelemetrySummaryPdfBytes(cleanLog, {
      isTimeFiltered: false,
      totalEventsInLog: cleanLog.events.length,
      windowStartUtc: cleanLog.startedAtUtc,
      windowEndUtc: cleanLog.finishedAtUtc,
    });
    const cleanAscii = Buffer.from(cleanPdfBytes).toString('latin1');
    assert.ok(cleanAscii.startsWith('%PDF-1.'));
    assert.ok(cleanAscii.includes('Zero reconciliation discrepancies'));
  });

  it('respects preset sections in PDF reports (API Latency Audit and Executive Summary)', () => {
    const errPath = path.resolve(process.cwd(), 'samples/jmap_logs/fastmail_sync_with_errors.jsonl');
    const errLog = parseJmapJsonl(fs.readFileSync(errPath, 'utf-8'), 'fastmail_sync_with_errors.jsonl');

    const latencyPreset = getReportPresetById('latency_audit');
    const latencyPdf = Buffer.from(
      buildTelemetrySummaryPdfBytes(errLog, {
        isTimeFiltered: false,
        totalEventsInLog: errLog.events.length,
        windowStartUtc: errLog.startedAtUtc,
        windowEndUtc: errLog.finishedAtUtc,
        presetId: latencyPreset.id,
        sections: latencyPreset.sections,
      })
    ).toString('latin1');

    assert.ok(latencyPdf.includes('Preset: API Latency Audit'));
    assert.ok(latencyPdf.includes('Executive KPI Summary'));
    assert.ok(latencyPdf.includes('API Latency by JMAP Method'));
    assert.ok(latencyPdf.includes('HTTP Status Distribution'));
    assert.ok(!latencyPdf.includes('Mailbox Sync Progress'));
    assert.ok(!latencyPdf.includes('Reconciliation Integrity'));

    const execPreset = getReportPresetById('executive_summary');
    const execPdf = Buffer.from(
      buildTelemetrySummaryPdfBytes(errLog, {
        isTimeFiltered: false,
        totalEventsInLog: errLog.events.length,
        windowStartUtc: errLog.startedAtUtc,
        windowEndUtc: errLog.finishedAtUtc,
        presetId: execPreset.id,
        sections: execPreset.sections,
      })
    ).toString('latin1');

    assert.ok(execPdf.includes('Preset: Executive Summary'));
    assert.ok(execPdf.includes('Executive KPI Summary'));
    assert.ok(execPdf.includes('Mailbox Sync Progress'));
    assert.ok(execPdf.includes('Reconciliation Integrity'));
    assert.ok(!execPdf.includes('API Latency by JMAP Method'));
    assert.ok(!execPdf.includes('HTTP Status Distribution'));
  });
});
