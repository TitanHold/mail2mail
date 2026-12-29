import { constants as fsConstants, type Dirent } from 'node:fs';
import fs from 'node:fs/promises';
import http from 'node:http';
import https from 'node:https';
import net from 'node:net';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import express from 'express';
import type { Express, NextFunction, Request, Response } from 'express';
import { rateLimit } from 'express-rate-limit';
import {
  createBearerAuth,
  type BearerAuthOptions,
} from './serverAuth';
import {
  DEFAULT_JMAP_SESSION_URL,
  redactSensitiveText,
  resolveAndValidateUpstreamJmapUrl,
  sanitizeTelemetryEvent,
  validateJmapMethodCalls,
  validateSameOriginJmapUrl,
  type ResolvedJmapAddress,
} from './serverJmapSecurity';

const PORT = Number(process.env.PORT ?? 3000);
// Loopback by default: log and batch-queue endpoints are unauthenticated only for
// loopback requests on a loopback bind host; logsAuth automatically requires Bearer
// authentication when bound to a non-loopback HOST, when MAIL2MAIL_REQUIRE_AUTH_FOR_LOGS=1,
// or when the request Host header is non-loopback.
const HOST = (process.env.HOST ?? '127.0.0.1').trim() || '127.0.0.1';
const LOOPBACK_HOSTNAMES = ['localhost', '127.0.0.1', '::1'];
const LOOPBACK_IPV4_RE = /^127\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)$/;

/** Return true for localhost, ::1, and the full IPv4 127.0.0.0/8 loopback range. */
export function isLoopbackHostname(hostname: string): boolean {
  const value = hostname.trim().toLowerCase();
  return (
    value === 'localhost' ||
    value === '::1' ||
    value === '0:0:0:0:0:0:0:1' ||
    LOOPBACK_IPV4_RE.test(value)
  );
}

/** Hostname part of a Host header, lower-cased, without port or IPv6 brackets. */
export function hostnameFromHostHeader(hostHeader: string | undefined): string | null {
  if (!hostHeader || typeof hostHeader !== 'string') return null;
  const value = hostHeader.trim().toLowerCase();
  if (!value) return null;
  if (value.startsWith('[')) {
    const end = value.indexOf(']');
    return end > 1 ? value.slice(1, end) : null;
  }
  const colon = value.indexOf(':');
  if (colon !== -1 && value.indexOf(':', colon + 1) !== -1) return value; // bare IPv6 literal
  return colon === -1 ? value : value.slice(0, colon);
}
const DEFAULT_WORKSPACE_ROOT = path.resolve(process.cwd());
export const DEFAULT_MAX_LOG_BYTES = 15 * 1024 * 1024; // 15 MB safety ceiling
const DEFAULT_LIVE_TELEMETRY_FILE = 'samples/jmap_logs/live_telemetry.jsonl';
const MAX_TELEMETRY_BATCH_EVENTS = 250;
const MAX_UPSTREAM_JMAP_BYTES = 5 * 1024 * 1024; // 5 MB safety ceiling

const IGNORED_DIRS = new Set([
  'node_modules',
  '.git',
  'dist',
  'build',
  '.playwright-cli',
  '__pycache__',
  '.venv',
  'venv',
  'tests',
  'src',
]);

const SKIPPED_JSON_NAMES = new Set([
  'package.json',
  'package-lock.json',
  'tsconfig.json',
  'metadata.json',
  'mcp.json',
]);

export interface DiscoveredLogFile {
  file: string;
  name: string;
  directory: string;
  sizeBytes: number;
  updatedAt: string;
  lineCount: number;
  runId: string | null;
  status: string | null;
}

export interface DiscoveredBatchFile {
  file: string;
  name: string;
  directory: string;
  sizeBytes: number;
  updatedAt: string;
  queueName: string;
  jobCount: number;
  status: string | null;
}

export type SafePathResult =
  | { ok: true; realPath: string; relPath: string }
  | { ok: false; status: 400 | 403 | 404; error: string };

function hasBlockedSegment(relPath: string): boolean {
  if (!relPath || relPath === '.' || relPath.startsWith('..')) {
    return true;
  }
  const segments = relPath.split(/[\\/]/).filter(Boolean);
  if (segments.length === 0) return true;

  for (let i = 0; i < segments.length; i += 1) {
    const seg = segments[i];
    if (seg === '.' || seg === '..' || seg.startsWith('.')) {
      return true;
    }
    const isDirSegment = i < segments.length - 1;
    if (isDirSegment && IGNORED_DIRS.has(seg.toLowerCase())) {
      return true;
    }
  }
  return false;
}

function normalizePlatformPath(
  targetPath: string,
  platform: NodeJS.Platform = process.platform
): string {
  const pathImpl = platform === 'win32' ? path.win32 : path.posix;
  const resolved = pathImpl.resolve(targetPath);
  return platform === 'win32' ? resolved.toLowerCase() : resolved;
}

export function isWithinDirectory(
  baseDir: string,
  candidatePath: string,
  platform: NodeJS.Platform = process.platform
): boolean {
  const pathImpl = platform === 'win32' ? path.win32 : path.posix;
  const normalizedBase = normalizePlatformPath(baseDir, platform);
  const normalizedCandidate = normalizePlatformPath(candidatePath, platform);
  const rel = pathImpl.relative(normalizedBase, normalizedCandidate);
  return (
    rel !== '' &&
    rel !== '..' &&
    !rel.startsWith('..' + pathImpl.sep) &&
    !pathImpl.isAbsolute(rel)
  );
}

export async function resolveSafeWorkspaceFile(
  workspaceRoot: string,
  requested: string
): Promise<SafePathResult> {
  const trimmed = requested.trim();
  if (!trimmed || trimmed.includes('\0')) {
    return {
      ok: false,
      status: 400,
      error: 'Missing or invalid file query parameter.',
    };
  }

  if (path.isAbsolute(trimmed)) {
    return {
      ok: false,
      status: 403,
      error: 'Access outside workspace directory is not permitted.',
    };
  }

  const normalizedRoot = path.resolve(workspaceRoot);
  const candidate = path.resolve(normalizedRoot, trimmed);
  if (!isWithinDirectory(normalizedRoot, candidate)) {
    return {
      ok: false,
      status: 403,
      error: 'Access outside workspace directory is not permitted.',
    };
  }

  const lexicalRel = path.relative(normalizedRoot, candidate);
  if (hasBlockedSegment(lexicalRel)) {
    return {
      ok: false,
      status: 403,
      error: 'Access to hidden or restricted workspace directories is not permitted.',
    };
  }

  let realRoot: string;
  try {
    realRoot = await fs.realpath(normalizedRoot);
  } catch {
    return {
      ok: false,
      status: 404,
      error: 'Workspace root is unavailable.',
    };
  }

  const rootPrefix = realRoot.endsWith(path.sep) ? realRoot : realRoot + path.sep;
  const candidateFromRealRoot = path.resolve(realRoot, lexicalRel);
  if (
    !candidateFromRealRoot.startsWith(rootPrefix) ||
    !isWithinDirectory(realRoot, candidateFromRealRoot)
  ) {
    return {
      ok: false,
      status: 403,
      error: 'Access outside workspace directory is not permitted.',
    };
  }

  let realCandidate: string;
  try {
    realCandidate = await fs.realpath(candidateFromRealRoot);
  } catch (err) {
    const code = (err as NodeJS.ErrnoException | undefined)?.code;
    if (code === 'ENOENT' || code === 'ENOTDIR') {
      return {
        ok: false,
        status: 404,
        error: 'Requested file was not found.',
      };
    }
    return {
      ok: false,
      status: 403,
      error: 'Requested file cannot be accessed.',
    };
  }

  if (!realCandidate.startsWith(rootPrefix) || !isWithinDirectory(realRoot, realCandidate)) {
    return {
      ok: false,
      status: 403,
      error: 'Access outside workspace directory is not permitted.',
    };
  }

  const realRel = path.relative(realRoot, realCandidate);
  if (hasBlockedSegment(realRel)) {
    return {
      ok: false,
      status: 403,
      error: 'Access to hidden or restricted workspace directories is not permitted.',
    };
  }

  return {
    ok: true,
    realPath: realCandidate,
    relPath: realRel.split(path.sep).join('/'),
  };
}

export function isBatchQueuePayload(parsed: unknown): boolean {
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return false;
  }
  const obj = parsed as Record<string, unknown>;
  if (!Array.isArray(obj.jobs)) {
    return false;
  }
  return obj.jobs.every((item) => Boolean(item) && typeof item === 'object' && !Array.isArray(item));
}

async function inspectJsonlHeader(
  absPath: string
): Promise<{ lineCount: number; runId: string | null; status: string | null }> {
  try {
    const raw = await fs.readFile(absPath, 'utf-8');
    const lines = raw.split(/\r?\n/).filter((l) => l.trim().length > 0);
    let runId: string | null = null;
    let status: string | null = null;
    for (const line of lines) {
      try {
        const obj = JSON.parse(line) as Record<string, unknown>;
        if (!runId && typeof obj.run_id === 'string') {
          runId = obj.run_id;
        }
        if (obj.event === 'sync_complete' && typeof obj.status === 'string') {
          status = obj.status;
        }
      } catch {
        // Skip malformed line during quick preview scan
      }
    }
    return { lineCount: lines.length, runId, status };
  } catch {
    return { lineCount: 0, runId: null, status: null };
  }
}

export async function discoverJmapLogFiles(
  workspaceRoot = DEFAULT_WORKSPACE_ROOT,
  maxLogBytes = DEFAULT_MAX_LOG_BYTES
): Promise<DiscoveredLogFile[]> {
  const results: DiscoveredLogFile[] = [];
  const normalizedRoot = path.resolve(workspaceRoot);

  const scanDir = async (dirPath: string, depth: number): Promise<void> => {
    if (depth > 3) return;
    let entries: Dirent[];
    try {
      entries = await fs.readdir(dirPath, { withFileTypes: true });
    } catch {
      return;
    }

    for (const entry of entries) {
      if (entry.name.startsWith('.')) continue;
      if (entry.isSymbolicLink()) continue;
      const fullPath = path.join(dirPath, entry.name);
      if (entry.isDirectory()) {
        if (!IGNORED_DIRS.has(entry.name.toLowerCase())) {
          await scanDir(fullPath, depth + 1);
        }
      } else if (entry.isFile() && entry.name.toLowerCase().endsWith('.jsonl')) {
        try {
          const stat = await fs.stat(fullPath);
          if (stat.size > maxLogBytes) continue;
          const relPath = path.relative(normalizedRoot, fullPath).split(path.sep).join('/');
          const meta = await inspectJsonlHeader(fullPath);
          results.push({
            file: relPath,
            name: entry.name,
            directory: path.dirname(relPath) === '.' ? '/' : path.dirname(relPath),
            sizeBytes: stat.size,
            updatedAt: stat.mtime.toISOString(),
            lineCount: meta.lineCount,
            runId: meta.runId,
            status: meta.status,
          });
        } catch {
          // Ignore unreadable file
        }
      }
    }
  };

  await scanDir(normalizedRoot, 0);

  // Prioritize error-incident log first so all three chart panels show full telemetry on initial paint
  results.sort((a, b) => {
    const score = (item: DiscoveredLogFile): number => {
      if (item.name.includes('with_errors')) return 0;
      if (item.name.includes('full_sync')) return 1;
      if (item.name.includes('incremental')) return 2;
      return 3;
    };
    const diff = score(a) - score(b);
    return diff !== 0 ? diff : a.file.localeCompare(b.file);
  });

  return results;
}

async function inspectBatchJson(
  absPath: string
): Promise<{ queueName: string; jobCount: number; status: string | null } | null> {
  try {
    const raw = await fs.readFile(absPath, 'utf-8');
    const parsed = JSON.parse(raw) as unknown;
    if (!isBatchQueuePayload(parsed)) return null;
    const obj = parsed as Record<string, unknown>;
    const jobs = obj.jobs as unknown[];
    if (jobs.length === 0) return null;
    const queueName =
      typeof obj.name === 'string' && obj.name.trim()
        ? obj.name.trim()
        : path.basename(absPath);
    const status = typeof obj.status === 'string' ? obj.status : null;
    return { queueName, jobCount: jobs.length, status };
  } catch {
    return null;
  }
}

export async function discoverBatchQueueFiles(
  workspaceRoot = DEFAULT_WORKSPACE_ROOT,
  maxLogBytes = DEFAULT_MAX_LOG_BYTES
): Promise<DiscoveredBatchFile[]> {
  const results: DiscoveredBatchFile[] = [];
  const normalizedRoot = path.resolve(workspaceRoot);

  const scanDir = async (dirPath: string, depth: number): Promise<void> => {
    if (depth > 3) return;
    let entries: Dirent[];
    try {
      entries = await fs.readdir(dirPath, { withFileTypes: true });
    } catch {
      return;
    }

    for (const entry of entries) {
      if (entry.name.startsWith('.')) continue;
      if (entry.isSymbolicLink()) continue;
      const fullPath = path.join(dirPath, entry.name);
      if (entry.isDirectory()) {
        if (!IGNORED_DIRS.has(entry.name.toLowerCase())) {
          await scanDir(fullPath, depth + 1);
        }
      } else if (
        entry.isFile() &&
        entry.name.toLowerCase().endsWith('.json') &&
        !SKIPPED_JSON_NAMES.has(entry.name.toLowerCase())
      ) {
        try {
          const stat = await fs.stat(fullPath);
          if (stat.size > maxLogBytes) continue;
          const meta = await inspectBatchJson(fullPath);
          if (!meta) continue;
          const relPath = path.relative(normalizedRoot, fullPath).split(path.sep).join('/');
          results.push({
            file: relPath,
            name: entry.name,
            directory: path.dirname(relPath) === '.' ? '/' : path.dirname(relPath),
            sizeBytes: stat.size,
            updatedAt: stat.mtime.toISOString(),
            queueName: meta.queueName,
            jobCount: meta.jobCount,
            status: meta.status,
          });
        } catch {
          // Ignore unreadable file
        }
      }
    }
  };

  await scanDir(normalizedRoot, 0);

  results.sort((a, b) => {
    const score = (item: DiscoveredBatchFile): number => {
      if (item.name.includes('queue_report')) return 0;
      if (item.name.includes('report')) return 1;
      if (item.name.includes('manifest')) return 2;
      return 3;
    };
    const diff = score(a) - score(b);
    return diff !== 0 ? diff : a.file.localeCompare(b.file);
  });

  return results;
}

async function resolveSafeTelemetryWriteTarget(
  workspaceRoot: string,
  requested: string
): Promise<SafePathResult> {
  const trimmed = requested.trim();
  if (
    !trimmed ||
    trimmed.includes('\0') ||
    trimmed.includes(':') ||
    !trimmed.toLowerCase().endsWith('.jsonl')
  ) {
    return {
      ok: false,
      status: 400,
      error: 'Telemetry target file must be a relative .jsonl workspace path.',
    };
  }
  if (path.isAbsolute(trimmed)) {
    return {
      ok: false,
      status: 403,
      error: 'Telemetry target outside workspace directory is not permitted.',
    };
  }

  const normalizedRoot = path.resolve(workspaceRoot);
  const candidate = path.resolve(normalizedRoot, trimmed);
  if (!isWithinDirectory(normalizedRoot, candidate)) {
    return {
      ok: false,
      status: 403,
      error: 'Telemetry target outside workspace directory is not permitted.',
    };
  }

  const lexicalRel = path.relative(normalizedRoot, candidate);
  if (hasBlockedSegment(lexicalRel)) {
    return {
      ok: false,
      status: 403,
      error: 'Telemetry target inside hidden or restricted directories is not permitted.',
    };
  }

  let realRoot: string;
  try {
    realRoot = await fs.realpath(normalizedRoot);
  } catch {
    return {
      ok: false,
      status: 404,
      error: 'Workspace root is unavailable.',
    };
  }

  const rootPrefix = realRoot.endsWith(path.sep) ? realRoot : realRoot + path.sep;
  const safeCandidate = path.resolve(realRoot, lexicalRel);
  if (!safeCandidate.startsWith(rootPrefix) || !isWithinDirectory(realRoot, safeCandidate)) {
    return {
      ok: false,
      status: 403,
      error: 'Telemetry target outside workspace directory is not permitted.',
    };
  }

  // Verify the nearest existing ancestor directory resolves inside realRoot (prevents symlink escape)
  let probeDir = path.dirname(safeCandidate);
  while (true) {
    if (probeDir !== realRoot && !probeDir.startsWith(rootPrefix)) {
      return {
        ok: false,
        status: 403,
        error: 'Telemetry target outside workspace directory is not permitted.',
      };
    }
    try {
      const realProbe = await fs.realpath(probeDir);
      const isSameRoot =
        normalizePlatformPath(realProbe) === normalizePlatformPath(realRoot);
      if (
        !isSameRoot &&
        (!realProbe.startsWith(rootPrefix) || !isWithinDirectory(realRoot, realProbe))
      ) {
        return {
          ok: false,
          status: 403,
          error: 'Telemetry target resolves outside workspace directory.',
        };
      }
      break;
    } catch (err) {
      const code = (err as NodeJS.ErrnoException | undefined)?.code;
      if (code !== 'ENOENT') {
        return {
          ok: false,
          status: 403,
          error: 'Telemetry target directory cannot be accessed.',
        };
      }
      const parent = path.dirname(probeDir);
      if (
        parent === probeDir ||
        (probeDir !== realRoot && !isWithinDirectory(realRoot, probeDir))
      ) {
        return {
          ok: false,
          status: 403,
          error: 'Telemetry target outside workspace directory is not permitted.',
        };
      }
      probeDir = parent;
    }
  }

  // If the file already exists, refuse symlinks and confirm realpath confinement
  try {
    const lstat = await fs.lstat(safeCandidate);
    if (lstat.isSymbolicLink() || !lstat.isFile()) {
      return {
        ok: false,
        status: 403,
        error: 'Telemetry target cannot be a symbolic link or directory.',
      };
    }
    const realFile = await fs.realpath(safeCandidate);
    if (!realFile.startsWith(rootPrefix) || !isWithinDirectory(realRoot, realFile)) {
      return {
        ok: false,
        status: 403,
        error: 'Telemetry target resolves outside workspace directory.',
      };
    }
  } catch (err) {
    const code = (err as NodeJS.ErrnoException | undefined)?.code;
    if (code !== 'ENOENT') {
      return {
        ok: false,
        status: 403,
        error: 'Telemetry target cannot be accessed.',
      };
    }
  }

  return {
    ok: true,
    realPath: safeCandidate,
    relPath: lexicalRel.split(path.sep).join('/'),
  };
}

export interface CreateAppOptions {
  workspaceRoot?: string;
  maxLogBytes?: number;
  host?: string;
  auth?: BearerAuthOptions;
  jmapToken?: string;
  jmapSessionUrl?: string;
  allowLoopbackJmapHttp?: boolean;
  /**
   * Allow JMAP methods that change data (e.g. Email/set, EmailSubmission/set).
   * Defaults to MAIL2MAIL_JMAP_ALLOW_WRITES=1; otherwise only read methods
   * ("Foo/get", "Foo/query", "Foo/changes", "Foo/queryChanges", "Core/echo") are proxied.
   */
  allowJmapWrites?: boolean;
  /**
   * Extra Host header names accepted besides localhost, 127.0.0.1 and ::1.
   * Defaults to MAIL2MAIL_ALLOWED_HOSTS (comma-separated). Other Host values are
   * refused, which blocks DNS-rebinding reads of the unauthenticated endpoints.
   */
  allowedHosts?: string[];
  /**
   * Require the API token on the log and batch-queue endpoints, which return audit data
   * (subjects, senders, recipients). Enabled automatically when MAIL2MAIL_REQUIRE_AUTH_FOR_LOGS=1,
   * when options.host / HOST is configured to a non-loopback address, or when a request's
   * Host header is not a loopback hostname (unless requireAuthForLogs === false is explicitly set).
   */
  requireAuthForLogs?: boolean;
  /**
   * Optional built static directory (e.g. `dist/`) to serve with strict CSP and nosniff headers.
   */
  distDir?: string;
}

export const STATIC_DIST_CSP = [
  "default-src 'self'",
  "script-src 'self'",
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "font-src 'self' data:",
  "connect-src 'self'",
  "object-src 'none'",
  "base-uri 'self'",
  "frame-ancestors 'none'",
  "form-action 'self'",
].join('; ');

export function mountStaticDist(app: Express, distDir: string): void {
  const staticRateLimiter = rateLimit({
    windowMs: 60_000,
    limit: 300,
    standardHeaders: 'draft-7',
    legacyHeaders: false,
    message: { error: 'Too many requests; please slow down.' },
  });
  const setStaticSecurityHeaders = (res: Response): void => {
    res.setHeader('Content-Security-Policy', STATIC_DIST_CSP);
    res.setHeader('X-Content-Type-Options', 'nosniff');
  };
  app.use((req: Request, res: Response, next: NextFunction) => {
    if (req.method === 'GET' || req.method === 'HEAD') {
      setStaticSecurityHeaders(res);
    }
    next();
  });
  app.use(
    express.static(distDir, {
      setHeaders: (res) => {
        setStaticSecurityHeaders(res);
      },
    })
  );
  app.get('/{*splat}', staticRateLimiter, (_req: Request, res: Response) => {
    setStaticSecurityHeaders(res);
    res.sendFile(path.join(distDir, 'index.html'));
  });
}

export function createApp(options: CreateAppOptions = {}): Express {
  const workspaceRoot = path.resolve(options.workspaceRoot ?? DEFAULT_WORKSPACE_ROOT);
  const maxLogBytes = options.maxLogBytes ?? DEFAULT_MAX_LOG_BYTES;
  const auth = createBearerAuth(options.auth);
  const jmapToken = (options.jmapToken ?? process.env.MAIL2MAIL_JMAP_TOKEN ?? '').trim();
  const jmapSessionUrl = (
    options.jmapSessionUrl ??
    process.env.MAIL2MAIL_JMAP_SESSION_URL ??
    DEFAULT_JMAP_SESSION_URL
  ).trim();
  const allowLoopbackJmapHttp = Boolean(options.allowLoopbackJmapHttp);
  const allowJmapWrites =
    options.allowJmapWrites ?? (process.env.MAIL2MAIL_JMAP_ALLOW_WRITES ?? '').trim() === '1';
  const redactionSecrets = [
    ...auth.getConfiguredSecretsForRedaction(),
    ...(jmapToken ? [jmapToken] : []),
  ];

  const allowedHostnames = new Set(
    [
      ...LOOPBACK_HOSTNAMES,
      ...(options.allowedHosts ??
        (process.env.MAIL2MAIL_ALLOWED_HOSTS ?? '').split(',')),
    ]
      .map((h) => hostnameFromHostHeader(h.trim()) ?? '')
      .filter(Boolean)
  );

  const rawConfiguredHost = (options.host ?? process.env.HOST ?? '').trim();
  const configuredHostname = rawConfiguredHost
    ? (hostnameFromHostHeader(rawConfiguredHost) ?? rawConfiguredHost.toLowerCase())
    : '';
  const hasNonLoopbackBindHost =
    configuredHostname !== '' && !isLoopbackHostname(configuredHostname);
  const envRequireAuthForLogs =
    (process.env.MAIL2MAIL_REQUIRE_AUTH_FOR_LOGS ?? '').trim() === '1';

  const logsAuth = (req: Request, res: Response, next: NextFunction): void => {
    if (options.requireAuthForLogs === false) {
      next();
      return;
    }
    const reqHostname = hostnameFromHostHeader(req.headers.host);
    const isNonLoopbackRequestHost =
      !reqHostname || !isLoopbackHostname(reqHostname);
    if (
      options.requireAuthForLogs === true ||
      envRequireAuthForLogs ||
      hasNonLoopbackBindHost ||
      isNonLoopbackRequestHost
    ) {
      auth.requireBearerAuth(req, res, next);
      return;
    }
    next();
  };

  const app = express();
  app.disable('x-powered-by');
  const telemetryWriteLocks = new Map<string, Promise<void>>();
  app.use((req: Request, res: Response, next) => {
    const hostname = hostnameFromHostHeader(req.headers.host);
    if (!hostname || (!isLoopbackHostname(hostname) && !allowedHostnames.has(hostname))) {
      res.status(403).json({
        error: 'Host header not allowed. Add it to MAIL2MAIL_ALLOWED_HOSTS to serve this name.',
      });
      return;
    }
    next();
  });
  app.use(express.json({ limit: '2mb' }));

  app.use('/api', (_req: Request, res: Response, next) => {
    res.setHeader('Cache-Control', 'no-store');
    res.setHeader('Pragma', 'no-cache');
    res.setHeader('X-Content-Type-Options', 'nosniff');
    next();
  });

  app.get('/health', (_req: Request, res: Response) => {
    res.json({ status: 'ok', service: 'mail2mail-jmap-visualizer' });
  });

  const apiRateLimiter = rateLimit({
    windowMs: 60_000,
    limit: 300,
    standardHeaders: 'draft-7',
    legacyHeaders: false,
    message: { error: 'Too many requests; please slow down.' },
  });

  // --- Local Read-Only Telemetry & Batch Queue Discovery ---
  app.get('/api/jmap-logs', apiRateLimiter, logsAuth, async (_req: Request, res: Response) => {
    const files = await discoverJmapLogFiles(workspaceRoot, maxLogBytes);
    res.json({ files });
  });

  app.get('/api/jmap-logs/content', apiRateLimiter, logsAuth, async (req: Request, res: Response) => {
    const requested = typeof req.query.file === 'string' ? req.query.file.trim() : '';
    if (!requested || requested.includes('\0')) {
      res.status(400).json({ error: 'Missing or invalid file query parameter.' });
      return;
    }

    const lowerRequested = requested.toLowerCase();
    if (!lowerRequested.endsWith('.jsonl') && !lowerRequested.endsWith('.log')) {
      res.status(400).json({ error: 'Only .jsonl and .log JMAP log files may be loaded.' });
      return;
    }

    const safe = await resolveSafeWorkspaceFile(workspaceRoot, requested);
    if (!safe.ok) {
      res.status(safe.status).json({ error: safe.error });
      return;
    }

    const lowerReal = safe.realPath.toLowerCase();
    if (!lowerReal.endsWith('.jsonl') && !lowerReal.endsWith('.log')) {
      res.status(400).json({ error: 'Only .jsonl and .log JMAP log files may be loaded.' });
      return;
    }

    try {
      const stat = await fs.stat(safe.realPath);
      if (!stat.isFile()) {
        res.status(404).json({ error: 'Requested log file was not found.' });
        return;
      }
      if (stat.size > maxLogBytes) {
        res.status(413).json({ error: 'Log file exceeds the 15 MB visualization limit.' });
        return;
      }
      const content = await fs.readFile(safe.realPath, 'utf-8');
      res.json({
        file: safe.relPath,
        name: path.basename(safe.realPath),
        sizeBytes: stat.size,
        updatedAt: stat.mtime.toISOString(),
        content,
      });
    } catch {
      res.status(404).json({ error: 'Requested log file could not be read.' });
    }
  });

  const telemetryRateLimiter = rateLimit({
    windowMs: 60_000,
    limit: 60,
    standardHeaders: 'draft-7',
    legacyHeaders: false,
    message: { error: 'Too many telemetry ingestion requests; please slow down.' },
  });

  app.post('/api/jmap-logs/events', telemetryRateLimiter, auth.requireBearerAuth, async (req: Request, res: Response) => {
    const body = req.body;
    if (!body || typeof body !== 'object' || Array.isArray(body)) {
      res.status(400).json({ error: 'Request body must be a JSON object.' });
      return;
    }

    const rawEvents = Array.isArray((body as Record<string, unknown>).events)
      ? ((body as Record<string, unknown>).events as unknown[])
      : [body];

    if (rawEvents.length === 0 || rawEvents.length > MAX_TELEMETRY_BATCH_EVENTS) {
      res.status(400).json({
        error: `Provide between 1 and ${MAX_TELEMETRY_BATCH_EVENTS} telemetry events per request.`,
      });
      return;
    }

    const sanitizedLines: string[] = [];
    for (const rawEv of rawEvents) {
      const checked = sanitizeTelemetryEvent(rawEv, redactionSecrets);
      if (!checked.ok) {
        res.status(400).json({ error: checked.error });
        return;
      }
      sanitizedLines.push(JSON.stringify(checked.event));
    }

    const requestedTarget =
      typeof (body as Record<string, unknown>).targetFile === 'string' &&
      ((body as Record<string, unknown>).targetFile as string).trim()
        ? ((body as Record<string, unknown>).targetFile as string).trim()
        : DEFAULT_LIVE_TELEMETRY_FILE;

    const safeTarget = await resolveSafeTelemetryWriteTarget(workspaceRoot, requestedTarget);
    if (!safeTarget.ok) {
      res.status(safeTarget.status).json({ error: safeTarget.error });
      return;
    }

    const payloadText = `${sanitizedLines.join('\n')}\n`;
    const payloadBytes = Buffer.byteLength(payloadText, 'utf-8');

    const prevLock = telemetryWriteLocks.get(safeTarget.realPath) ?? Promise.resolve();
    let releaseLock!: () => void;
    const nextLock = new Promise<void>((r) => {
      releaseLock = r;
    });
    const chained = prevLock.then(() => nextLock);
    telemetryWriteLocks.set(safeTarget.realPath, chained);

    try {
      await prevLock;
      const realRoot = await fs.realpath(workspaceRoot);
      const safeRelDir = path.dirname(safeTarget.relPath.split('/').join(path.sep));
      const targetParent = path.resolve(realRoot, safeRelDir === '.' ? '' : safeRelDir);
      const rootCmp = process.platform === 'win32' ? realRoot.toLowerCase() : realRoot;
      const parentCmp = process.platform === 'win32' ? targetParent.toLowerCase() : targetParent;
      if (parentCmp !== rootCmp && !parentCmp.startsWith(rootCmp + path.sep)) {
        res.status(403).json({ error: 'Telemetry target outside workspace directory is not permitted.' });
        return;
      }
      await fs.mkdir(targetParent, { recursive: true });
      const realParentAfterMkdir = await fs.realpath(targetParent);
      if (!isWithinDirectory(realRoot, realParentAfterMkdir)) {
        res.status(403).json({ error: 'Telemetry target outside workspace directory is not permitted.' });
        return;
      }
      const resolvedTargetFile = path.resolve(realParentAfterMkdir, path.basename(safeTarget.relPath));
      if (!isWithinDirectory(realRoot, resolvedTargetFile)) {
        res.status(403).json({ error: 'Telemetry target outside workspace directory is not permitted.' });
        return;
      }
      try {
        const preStat = await fs.lstat(resolvedTargetFile);
        if (preStat.isSymbolicLink() || !preStat.isFile()) {
          res.status(403).json({ error: 'Telemetry target cannot be a symbolic link or directory.' });
          return;
        }
      } catch (err) {
        const code = (err as NodeJS.ErrnoException | undefined)?.code;
        if (code !== 'ENOENT') {
          res.status(500).json({ error: 'Unable to inspect telemetry log target.' });
          return;
        }
      }

      const openFlags =
        fsConstants.O_WRONLY |
        fsConstants.O_CREAT |
        fsConstants.O_APPEND |
        (fsConstants.O_NOFOLLOW ?? 0);
      let handle: fs.FileHandle | null = null;
      try {
        handle = await fs.open(resolvedTargetFile, openFlags, 0o600);
        const stat = await handle.stat();
        if (!stat.isFile()) {
          res.status(403).json({ error: 'Telemetry target cannot be a symbolic link or directory.' });
          return;
        }
        if (stat.size + payloadBytes > maxLogBytes) {
          res.status(413).json({ error: 'Appending events would exceed the workspace log size ceiling.' });
          return;
        }
        await handle.write(payloadText, null, 'utf-8');
      } catch (err) {
        const code = (err as NodeJS.ErrnoException | undefined)?.code;
        if (code === 'ELOOP') {
          res.status(403).json({ error: 'Telemetry target cannot be a symbolic link or directory.' });
          return;
        }
        throw err;
      } finally {
        if (handle) {
          await handle.close();
        }
      }
      res.status(201).json({
        accepted: sanitizedLines.length,
        file: safeTarget.relPath,
      });
    } catch {
      res.status(500).json({ error: 'Failed to persist telemetry events.' });
    } finally {
      releaseLock();
      if (telemetryWriteLocks.get(safeTarget.realPath) === chained) {
        telemetryWriteLocks.delete(safeTarget.realPath);
      }
    }
  });

  // --- Local Read-Only Batch Queue Endpoints ---
  app.get('/api/batch-queues', apiRateLimiter, logsAuth, async (_req: Request, res: Response) => {
    const files = await discoverBatchQueueFiles(workspaceRoot, maxLogBytes);
    res.json({ files });
  });

  app.get('/api/batch-queues/content', apiRateLimiter, logsAuth, async (req: Request, res: Response) => {
    const requested = typeof req.query.file === 'string' ? req.query.file.trim() : '';
    if (!requested || requested.includes('\0')) {
      res.status(400).json({ error: 'Missing or invalid file query parameter.' });
      return;
    }

    if (!requested.toLowerCase().endsWith('.json')) {
      res.status(400).json({ error: 'Only .json batch queue files may be loaded.' });
      return;
    }

    if (SKIPPED_JSON_NAMES.has(path.basename(requested).toLowerCase())) {
      res.status(403).json({ error: 'Configuration JSON files cannot be loaded as batch queues.' });
      return;
    }

    const safe = await resolveSafeWorkspaceFile(workspaceRoot, requested);
    if (!safe.ok) {
      res.status(safe.status).json({ error: safe.error });
      return;
    }

    const realBase = path.basename(safe.realPath).toLowerCase();
    if (!realBase.endsWith('.json') || SKIPPED_JSON_NAMES.has(realBase)) {
      res.status(403).json({ error: 'Configuration JSON files cannot be loaded as batch queues.' });
      return;
    }

    try {
      const stat = await fs.stat(safe.realPath);
      if (!stat.isFile()) {
        res.status(404).json({ error: 'Requested batch queue file was not found.' });
        return;
      }
      if (stat.size > maxLogBytes) {
        res.status(413).json({ error: 'Batch queue file exceeds the 15 MB visualization limit.' });
        return;
      }
      const content = await fs.readFile(safe.realPath, 'utf-8');
      let parsed: unknown;
      try {
        parsed = JSON.parse(content);
      } catch {
        res.status(400).json({ error: 'Requested file is not valid JSON.' });
        return;
      }
      if (!isBatchQueuePayload(parsed)) {
        res.status(400).json({ error: 'File does not contain a valid batch queue payload.' });
        return;
      }
      res.json({
        file: safe.relPath,
        name: path.basename(safe.realPath),
        sizeBytes: stat.size,
        updatedAt: stat.mtime.toISOString(),
        content,
      });
    } catch {
      res.status(404).json({ error: 'Requested batch queue file could not be read.' });
    }
  });

  const pinnedRequest = async (
    targetUrl: URL,
    pinnedAddresses: ResolvedJmapAddress[],
    opts: { method: 'GET' | 'POST'; headers: Record<string, string>; body?: string; maxBytes: number; timeoutMs: number }
  ): Promise<{ ok: boolean; status: number; text: string }> => {
    const pinned = pinnedAddresses[0];
    if (!pinned) {
      throw new Error('No validated IP address available for upstream JMAP request.');
    }
    const isHttps = targetUrl.protocol === 'https:';
    const hostname = targetUrl.hostname.replace(/^\[|\]$/g, '');
    const port = targetUrl.port ? Number(targetUrl.port) : isHttps ? 443 : 80;
    const pathWithQuery = `${targetUrl.pathname}${targetUrl.search}`;

    const pinnedLookup = (
      _host: string,
      lookupOpts: { all?: boolean } | ((err: NodeJS.ErrnoException | null, address: string, family: number) => void),
      maybeCb?: (err: NodeJS.ErrnoException | null, address: string | Array<{ address: string; family: number }>, family?: number) => void
    ) => {
      if (typeof lookupOpts === 'function') {
        lookupOpts(null, pinned.address, pinned.family);
        return;
      }
      if (maybeCb) {
        if (lookupOpts?.all) {
          maybeCb(null, [{ address: pinned.address, family: pinned.family }]);
        } else {
          maybeCb(null, pinned.address, pinned.family);
        }
      }
    };

    const reqOptions: https.RequestOptions = {
      protocol: targetUrl.protocol,
      hostname,
      port,
      path: pathWithQuery,
      method: opts.method,
      headers: opts.body
        ? { ...opts.headers, 'Content-Length': String(Buffer.byteLength(opts.body, 'utf-8')) }
        : opts.headers,
      timeout: opts.timeoutMs,
      lookup: pinnedLookup as never,
      ...(isHttps && net.isIP(hostname) === 0 ? { servername: hostname } : {}),
    };

    return new Promise((resolve, reject) => {
      const client = isHttps ? https : http;
      const req = client.request(reqOptions, (upstreamRes) => {
        const status = upstreamRes.statusCode ?? 0;
        if (status >= 300 && status < 400) {
          upstreamRes.resume();
          reject(new Error('Upstream JMAP redirects are not permitted.'));
          return;
        }
        const chunks: Buffer[] = [];
        let total = 0;
        upstreamRes.on('data', (chunk: Buffer) => {
          total += chunk.length;
          if (total > opts.maxBytes) {
            upstreamRes.destroy(new Error(`Upstream response exceeded ${opts.maxBytes} bytes.`));
            return;
          }
          chunks.push(chunk);
        });
        upstreamRes.on('end', () => {
          resolve({
            ok: status >= 200 && status < 300,
            status,
            text: Buffer.concat(chunks).toString('utf-8'),
          });
        });
        upstreamRes.on('error', reject);
      });
      req.on('timeout', () => {
        req.destroy(new Error('Upstream JMAP request timed out.'));
      });
      req.on('error', reject);
      if (opts.body) {
        req.write(opts.body, 'utf-8');
      }
      req.end();
    });
  };

  // --- Protected Server-Side JMAP API Proxy Endpoints ---
  app.get('/api/jmap/session', apiRateLimiter, auth.requireBearerAuth, async (_req: Request, res: Response) => {
    if (!jmapToken) {
      res.status(503).json({
        error: 'Server JMAP Bearer token is not configured (set MAIL2MAIL_JMAP_TOKEN).',
      });
      return;
    }

    const checkedUrl = await resolveAndValidateUpstreamJmapUrl(jmapSessionUrl, {
      allowLoopbackHttp: allowLoopbackJmapHttp,
    });
    if (!checkedUrl.ok) {
      res.status(400).json({ error: checkedUrl.error });
      return;
    }

    try {
      const upstream = await pinnedRequest(checkedUrl.url, checkedUrl.pinnedAddresses, {
        method: 'GET',
        headers: {
          Authorization: `Bearer ${jmapToken}`,
          Accept: 'application/json',
          'User-Agent': 'mail2mail/2.3.0 (Backend JMAP Proxy)',
        },
        maxBytes: MAX_UPSTREAM_JMAP_BYTES,
        timeoutMs: 15_000,
      });

      const rawText = upstream.text;
      if (!upstream.ok) {
        res.status(upstream.status === 401 || upstream.status === 403 ? 502 : upstream.status).json({
          error: redactSensitiveText(
            `Upstream JMAP session discovery failed with HTTP ${upstream.status}.`,
            redactionSecrets
          ),
        });
        return;
      }

      const data = JSON.parse(rawText) as Record<string, unknown>;
      const discoveredApiUrl = typeof data.apiUrl === 'string' ? data.apiUrl : '';
      if (discoveredApiUrl) {
        const sameOrigin = validateSameOriginJmapUrl(checkedUrl.url.toString(), discoveredApiUrl, {
          allowLoopbackHttp: allowLoopbackJmapHttp,
        });
        if (!sameOrigin.ok) {
          res.status(502).json({ error: sameOrigin.error });
          return;
        }
      }

      res.json({
        apiUrl: discoveredApiUrl,
        primaryAccounts: data.primaryAccounts ?? {},
        accounts: data.accounts ?? {},
        capabilities: data.capabilities ?? {},
      });
    } catch (err) {
      res.status(502).json({
        error: redactSensitiveText(
          err instanceof Error ? err.message : 'Unable to reach upstream JMAP session endpoint.',
          redactionSecrets
        ),
      });
    }
  });

  app.post('/api/jmap/request', apiRateLimiter, auth.requireBearerAuth, async (req: Request, res: Response) => {
    if (!jmapToken) {
      res.status(503).json({
        error: 'Server JMAP Bearer token is not configured (set MAIL2MAIL_JMAP_TOKEN).',
      });
      return;
    }

    const body = req.body as Record<string, unknown> | undefined;
    if (!body || typeof body !== 'object' || Array.isArray(body)) {
      res.status(400).json({ error: 'Request body must be a JSON object.' });
      return;
    }

    const rawApiUrl = typeof body.apiUrl === 'string' ? body.apiUrl.trim() : '';
    if (!rawApiUrl) {
      res.status(400).json({ error: 'Target JMAP apiUrl is required.' });
      return;
    }

    const targetCheck = validateSameOriginJmapUrl(jmapSessionUrl, rawApiUrl, {
      allowLoopbackHttp: allowLoopbackJmapHttp,
    });
    if (!targetCheck.ok) {
      res.status(400).json({ error: targetCheck.error });
      return;
    }
    const resolvedTarget = await resolveAndValidateUpstreamJmapUrl(targetCheck.url.toString(), {
      allowLoopbackHttp: allowLoopbackJmapHttp,
    });
    if (!resolvedTarget.ok) {
      res.status(400).json({ error: resolvedTarget.error });
      return;
    }

    const callsCheck = validateJmapMethodCalls(body.methodCalls, { allowWrites: allowJmapWrites });
    if (!callsCheck.ok) {
      res.status(callsCheck.status).json({ error: callsCheck.error });
      return;
    }

    const usingCapabilities = Array.isArray(body.using)
      ? body.using
          .filter((u): u is string => typeof u === 'string' && u.trim().length > 0)
          .slice(0, 16)
      : ['urn:ietf:params:jmap:core', 'urn:ietf:params:jmap:mail'];

    try {
      const upstream = await pinnedRequest(resolvedTarget.url, resolvedTarget.pinnedAddresses, {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${jmapToken}`,
          'Content-Type': 'application/json',
          Accept: 'application/json',
          'User-Agent': 'mail2mail/2.3.0 (Backend JMAP Proxy)',
        },
        body: JSON.stringify({
          using: usingCapabilities,
          methodCalls: callsCheck.calls,
        }),
        maxBytes: MAX_UPSTREAM_JMAP_BYTES,
        timeoutMs: 15_000,
      });

      const rawText = upstream.text;
      if (!upstream.ok) {
        res.status(upstream.status === 401 || upstream.status === 403 ? 502 : upstream.status).json({
          error: redactSensitiveText(
            `Upstream JMAP API request failed with HTTP ${upstream.status}.`,
            redactionSecrets
          ),
        });
        return;
      }

      const parsed = JSON.parse(rawText) as unknown;
      res.json(parsed);
    } catch (err) {
      res.status(502).json({
        error: redactSensitiveText(
          err instanceof Error ? err.message : 'Unable to execute upstream JMAP API request.',
          redactionSecrets
        ),
      });
    }
  });

  if (options.distDir) {
    mountStaticDist(app, path.resolve(options.distDir));
  }

  return app;
}

async function startServer() {
  const isProd = process.env.NODE_ENV === 'production';
  const distDir = path.join(DEFAULT_WORKSPACE_ROOT, 'dist');
  const app = createApp({
    workspaceRoot: DEFAULT_WORKSPACE_ROOT,
    host: HOST,
    ...(isProd ? { distDir } : {}),
  });

  if (!isProd) {
    const { createServer: createViteServer } = await import('vite');
    const vite = await createViteServer({
      server: { middlewareMode: true, hmr: false },
      appType: 'spa',
    });
    app.use(vite.middlewares);
  }

  app.listen(PORT, HOST, () => {
    console.log(`mail2mail JMAP analytics server listening on http://${HOST.includes(':') ? `[${HOST}]` : HOST}:${PORT}`);
    const boundHostname = hostnameFromHostHeader(HOST) ?? HOST.toLowerCase();
    if (!isLoopbackHostname(boundHostname)) {
      console.warn(
        `[INFO] Listening on non-loopback address ${HOST}: Bearer authentication is automatically required for log and batch-queue endpoints.`
      );
    }
  });
}

const isMainModule =
  process.argv[1] !== undefined &&
  path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url));

if (isMainModule) {
  startServer().catch((err) => {
    console.error('Failed to start server:', err);
    process.exit(1);
  });
}
