import { jsPDF } from 'jspdf';
import {
  formatBytes,
  formatDurationMs,
  formatUtcTimestampCompact,
  type ParsedJmapLog,
} from './jmapLogParser.ts';
import {
  ALL_REPORT_SECTIONS,
  getReportPresetById,
  type ReportSectionsConfig,
  type TelemetryExportContext,
} from './jmapReportExport.ts';

interface PdfTableColumn {
  label: string;
  width: number;
  align?: 'left' | 'right';
}

export function buildTelemetrySummaryPdfBytes(
  log: ParsedJmapLog,
  context: TelemetryExportContext
): Uint8Array {
  const doc = new jsPDF({
    orientation: 'portrait',
    unit: 'pt',
    format: 'letter',
    compress: false,
  });

  const pageWidth = doc.internal.pageSize.getWidth();
  const pageHeight = doc.internal.pageSize.getHeight();
  const margin = 40;
  const contentWidth = pageWidth - margin * 2;
  const bottomLimit = pageHeight - 48;

  let y = margin;

  const ensureSpace = (neededHeight: number) => {
    if (y + neededHeight > bottomLimit) {
      doc.addPage();
      y = margin;
    }
  };

  const drawSectionHeading = (title: string, subtitle?: string) => {
    ensureSpace(34);
    doc.setFont('helvetica', 'bold');
    doc.setFontSize(11);
    doc.setTextColor(15, 23, 42);
    doc.text(title, margin, y);
    if (subtitle) {
      doc.setFont('helvetica', 'normal');
      doc.setFontSize(8.5);
      doc.setTextColor(100, 116, 139);
      doc.text(subtitle, pageWidth - margin, y, { align: 'right' });
    }
    y += 6;
    doc.setDrawColor(226, 232, 240);
    doc.setLineWidth(0.75);
    doc.line(margin, y, pageWidth - margin, y);
    y += 14;
  };

  const drawTable = (columns: PdfTableColumn[], rows: string[][]) => {
    const headerHeight = 20;
    const rowHeight = 18;

    const renderHeader = () => {
      ensureSpace(headerHeight + rowHeight);
      doc.setFillColor(248, 250, 252);
      doc.rect(margin, y - 12, contentWidth, headerHeight, 'F');
      doc.setDrawColor(226, 232, 240);
      doc.line(margin, y + 8, pageWidth - margin, y + 8);
      doc.setFont('helvetica', 'bold');
      doc.setFontSize(8);
      doc.setTextColor(71, 85, 105);

      let x = margin + 4;
      for (const col of columns) {
        if (col.align === 'right') {
          doc.text(col.label, x + col.width - 8, y, { align: 'right' });
        } else {
          doc.text(col.label, x, y);
        }
        x += col.width;
      }
      y += headerHeight;
    };

    renderHeader();

    doc.setFont('courier', 'normal');
    doc.setFontSize(8);

    for (let r = 0; r < rows.length; r += 1) {
      if (y + rowHeight > bottomLimit) {
        doc.addPage();
        y = margin + 10;
        renderHeader();
        doc.setFont('courier', 'normal');
        doc.setFontSize(8);
      }
      const row = rows[r];
      doc.setTextColor(30, 41, 59);
      let x = margin + 4;
      for (let c = 0; c < columns.length; c += 1) {
        const col = columns[c];
        const rawText = row[c] ?? '';
        const maxChars = Math.max(6, Math.floor((col.width - 8) / 4.8));
        const text = rawText.length > maxChars ? `${rawText.slice(0, maxChars - 1)}...` : rawText;
        if (col.align === 'right') {
          doc.text(text, x + col.width - 8, y, { align: 'right' });
        } else {
          doc.text(text, x, y);
        }
        x += col.width;
      }
      doc.setDrawColor(241, 245, 249);
      doc.line(margin, y + 5, pageWidth - margin, y + 5);
      y += rowHeight;
    }

    y += 10;
  };

  // Title Banner
  doc.setFillColor(15, 23, 42);
  doc.rect(0, 0, pageWidth, 64, 'F');
  doc.setFont('helvetica', 'bold');
  doc.setFontSize(15);
  doc.setTextColor(255, 255, 255);
  doc.text('mail2mail — JMAP Telemetry Analytics Summary', margin, 30);

  doc.setFont('helvetica', 'normal');
  doc.setFontSize(8.5);
  doc.setTextColor(203, 213, 225);
  const generatedLabel = formatUtcTimestampCompact(context.generatedAtUtc ?? new Date().toISOString());
  doc.text(`Generated ${generatedLabel} UTC`, margin, 48);
  doc.text(`Run ${log.runId}`, pageWidth - margin, 48, { align: 'right' });

  y = 84;

  const sections: ReportSectionsConfig = context.sections ?? ALL_REPORT_SECTIONS;
  const presetName =
    context.presetId === 'custom'
      ? 'Custom Configuration'
      : context.presetId
        ? getReportPresetById(context.presetId).name
        : 'Full Telemetry Archive';

  // Report Scope Metadata Strip
  const windowStart = formatUtcTimestampCompact(context.windowStartUtc ?? log.startedAtUtc);
  const windowEnd = formatUtcTimestampCompact(context.windowEndUtc ?? log.finishedAtUtc);
  const scopeText = context.isTimeFiltered
    ? `Filtered Time Window: ${windowStart} to ${windowEnd} UTC (${log.events.length} of ${context.totalEventsInLog} events)`
    : `Full Log Span: ${windowStart} to ${windowEnd} UTC (${log.events.length} events)`;

  doc.setFillColor(248, 250, 252);
  doc.setDrawColor(226, 232, 240);
  doc.roundedRect(margin, y - 12, contentWidth, 42, 4, 4, 'FD');

  doc.setFont('helvetica', 'bold');
  doc.setFontSize(8.5);
  doc.setTextColor(15, 23, 42);
  doc.text(scopeText, margin + 10, y + 2);

  doc.setFont('helvetica', 'normal');
  doc.setFontSize(8);
  doc.setTextColor(71, 85, 105);
  const metaDetails = [
    `Preset: ${presetName}`,
    `Source: ${log.sourceName}`,
    `Status: ${log.status}`,
    log.accountId ? `Account: ${log.accountId}` : null,
    log.targetFormat ? `Format: ${log.targetFormat.toUpperCase()}` : null,
  ]
    .filter(Boolean)
    .join('  |  ');
  doc.text(metaDetails, margin + 10, y + 18);

  y += 48;

  // KPI Grid (4 boxes)
  if (sections.includeKpis) {
    drawSectionHeading('Executive KPI Summary');
    const kpiGap = 8;
    const kpiWidth = (contentWidth - kpiGap * 3) / 4;
    const kpiHeight = 56;
    const kpis = [
      {
        label: 'MESSAGES SYNCED',
        value: log.syncTotals.messagesFetched.toLocaleString(),
        sub: `of ${log.syncTotals.messagesQueried.toLocaleString()} queried (${log.syncTotals.messagesSkipped} skipped)`,
      },
      {
        label: 'API RESPONSE TIME',
        value: `${log.overallApiLatency.avgMs.toFixed(1)} ms`,
        sub: `p50 ${log.overallApiLatency.p50Ms.toFixed(0)}ms · p95 ${log.overallApiLatency.p95Ms.toFixed(0)}ms`,
      },
      {
        label: 'API & BLOB ERROR RATE',
        value: `${log.overallErrorRatePct.toFixed(2)}%`,
        sub: `${log.overallApiLatency.errorCount} API · ${log.syncTotals.blobsFailed} blob fails`,
      },
      {
        label: 'RECONCILIATION',
        value: `${log.reconciliationErrors.length} errors`,
        sub: `${formatBytes(log.syncTotals.totalResponseBytes)} · ${formatDurationMs(log.durationMs)}`,
      },
    ];

    for (let i = 0; i < kpis.length; i += 1) {
      const x = margin + i * (kpiWidth + kpiGap);
      doc.setDrawColor(226, 232, 240);
      doc.setFillColor(255, 255, 255);
      doc.roundedRect(x, y - 8, kpiWidth, kpiHeight, 3, 3, 'FD');

      doc.setFont('helvetica', 'bold');
      doc.setFontSize(7);
      doc.setTextColor(100, 116, 139);
      doc.text(kpis[i].label, x + 8, y + 5);

      doc.setFont('courier', 'bold');
      doc.setFontSize(13);
      doc.setTextColor(15, 23, 42);
      doc.text(kpis[i].value, x + 8, y + 24);

      doc.setFont('helvetica', 'normal');
      doc.setFontSize(7.2);
      doc.setTextColor(71, 85, 105);
      doc.text(kpis[i].sub, x + 8, y + 39);
    }
    y += kpiHeight + 16;
  }

  // Mailbox Sync Progress Table
  if (sections.includeFolders) {
    drawSectionHeading(
      'Mailbox Sync Progress',
      `${log.folderSummaries.length} mailbox${log.folderSummaries.length === 1 ? '' : 'es'}`
    );
    if (log.folderSummaries.length === 0) {
      doc.setFont('helvetica', 'normal');
      doc.setFontSize(8.5);
      doc.setTextColor(100, 116, 139);
      doc.text('No mailbox progress events recorded in this time window.', margin, y);
      y += 20;
    } else {
      drawTable(
        [
          { label: 'Mailbox', width: 132 },
          { label: 'Server', width: 64, align: 'right' },
          { label: 'Fetched', width: 68, align: 'right' },
          { label: 'Skipped', width: 68, align: 'right' },
          { label: 'Done', width: 58, align: 'right' },
          { label: 'Duration', width: 82, align: 'right' },
          { label: 'Errors', width: 60, align: 'right' },
        ],
        log.folderSummaries.map((f) => [
          f.mailboxName,
          String(f.serverTotalEmails),
          String(f.fetchedTotal),
          String(f.skippedTotal),
          `${f.completionPct.toFixed(0)}%`,
          formatDurationMs(f.durationMs),
          String(f.reconciliationErrors),
        ])
      );
    }
  }

  // API Latency by Method Table
  if (sections.includeMethodLatency) {
    drawSectionHeading(
      'API Latency by JMAP Method',
      `${log.overallApiLatency.count} API calls`
    );
    if (log.methodLatencyStats.length === 0) {
      doc.setFont('helvetica', 'normal');
      doc.setFontSize(8.5);
      doc.setTextColor(100, 116, 139);
      doc.text('No API timing events recorded in this time window.', margin, y);
      y += 20;
    } else {
      drawTable(
        [
          { label: 'JMAP Method', width: 148 },
          { label: 'Calls', width: 52, align: 'right' },
          { label: 'P50', width: 66, align: 'right' },
          { label: 'Avg', width: 66, align: 'right' },
          { label: 'P95', width: 66, align: 'right' },
          { label: 'Max', width: 66, align: 'right' },
          { label: 'Err %', width: 68, align: 'right' },
        ],
        log.methodLatencyStats.map((m) => [
          m.method,
          String(m.count),
          `${m.p50Ms.toFixed(1)}ms`,
          `${m.avgMs.toFixed(1)}ms`,
          `${m.p95Ms.toFixed(1)}ms`,
          `${m.maxMs.toFixed(1)}ms`,
          `${m.errorRatePct.toFixed(1)}%`,
        ])
      );
    }
  }

  // Standalone HTTP Status Distribution when Reconciliation Errors section is omitted
  if (sections.includeHttpStatus && !sections.includeReconciliationErrors) {
    drawSectionHeading(
      'HTTP Status Distribution',
      `${log.httpStatusBreakdown.length} distinct status code${log.httpStatusBreakdown.length === 1 ? '' : 's'}`
    );
    if (log.httpStatusBreakdown.length === 0) {
      doc.setFont('helvetica', 'normal');
      doc.setFontSize(8.5);
      doc.setTextColor(100, 116, 139);
      doc.text('No HTTP status codes recorded in this time window.', margin, y);
      y += 20;
    } else {
      drawTable(
        [
          { label: 'HTTP Status', width: 160 },
          { label: 'Responses', width: 120, align: 'right' },
          { label: 'Classification', width: 252 },
        ],
        log.httpStatusBreakdown.map((s) => [
          `HTTP ${s.status}`,
          String(s.count),
          s.isError ? 'Error Response' : 'Success',
        ])
      );
    }
  }

  // Reconciliation Errors Section
  if (sections.includeReconciliationErrors) {
    drawSectionHeading(
      'Reconciliation Integrity & Error Breakdown',
      `${log.reconciliationErrors.length} reconciliation alert${log.reconciliationErrors.length === 1 ? '' : 's'}`
    );

    if (sections.includeHttpStatus && log.httpStatusBreakdown.length > 0) {
      ensureSpace(22);
      doc.setFont('helvetica', 'normal');
      doc.setFontSize(8);
      doc.setTextColor(71, 85, 105);
      const httpSummary = log.httpStatusBreakdown
        .map((s) => `HTTP ${s.status}: ${s.count}`)
        .join('   |   ');
      doc.text(`HTTP Status Distribution — ${httpSummary}`, margin, y);
      y += 18;
    }

    if (log.reconciliationErrors.length === 0) {
      ensureSpace(24);
      doc.setFont('helvetica', 'bold');
      doc.setFontSize(8.5);
      doc.setTextColor(22, 163, 74);
      doc.text(
        'Zero reconciliation discrepancies detected in the selected time window.',
        margin,
        y
      );
      y += 18;
    } else {
      drawTable(
        [
          { label: 'Time UTC', width: 64 },
          { label: 'Code', width: 146 },
          { label: 'Mailbox', width: 84 },
          { label: 'Message', width: 238 },
        ],
        log.reconciliationErrors.map((err) => [
          err.timestampUtc.slice(11, 19) || '—',
          err.code,
          err.mailboxName ?? '—',
          err.message,
        ])
      );
    }
  }

  // Footers with page numbering
  const totalPages = doc.getNumberOfPages();
  for (let p = 1; p <= totalPages; p += 1) {
    doc.setPage(p);
    doc.setDrawColor(226, 232, 240);
    doc.line(margin, pageHeight - 32, pageWidth - margin, pageHeight - 32);
    doc.setFont('helvetica', 'normal');
    doc.setFontSize(7.5);
    doc.setTextColor(100, 116, 139);
    doc.text('mail2mail JMAP Telemetry Report', margin, pageHeight - 19);
    doc.text(`Page ${p} of ${totalPages}`, pageWidth - margin, pageHeight - 19, {
      align: 'right',
    });
  }

  const buffer: ArrayBuffer = doc.output('arraybuffer');
  return new Uint8Array(buffer);
}
