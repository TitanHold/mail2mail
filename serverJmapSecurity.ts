import net from 'node:net';

export const DEFAULT_JMAP_SESSION_URL = 'https://api.fastmail.com/jmap/session';
const VALID_LOG_LEVELS = new Set(['DEBUG', 'INFO', 'WARNING', 'ERROR']);
const EVENT_NAME_RE = /^[a-zA-Z0-9_.-]{1,64}$/;
const SENSITIVE_QUERY_KEYS = new Set([
  'token',
  'access_token',
  'api_key',
  'apikey',
  'key',
  'secret',
  'password',
  'passwd',
  'auth',
  'sig',
  'signature',
]);

export interface UrlValidationOptions {
  allowLoopbackHttp?: boolean;
}

export type UrlValidationResult =
  | { ok: true; url: URL }
  | { ok: false; error: string };

function hasControlCharsOrWhitespace(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code <= 32 || code === 127) {
      return true;
    }
  }
  return false;
}

function stripIpv6Brackets(hostname: string): string {
  if (hostname.startsWith('[') && hostname.endsWith(']')) {
    return hostname.slice(1, -1);
  }
  return hostname;
}

export function isLoopbackHostname(rawHostname: string): boolean {
  const host = stripIpv6Brackets(rawHostname.toLowerCase());
  if (host === 'localhost' || host === '::1') {
    return true;
  }
  if (net.isIPv4(host)) {
    return host.startsWith('127.');
  }
  return false;
}

function isBlockedIpv4(ip: string): boolean {
  const parts = ip.split('.').map((p) => Number.parseInt(p, 10));
  if (parts.length !== 4 || parts.some((n) => Number.isNaN(n) || n < 0 || n > 255)) {
    return true;
  }
  const [a, b] = parts;
  if (a === 0) return true; // 0.0.0.0/8
  if (a === 10) return true; // 10.0.0.0/8 private
  if (a === 100 && b >= 64 && b <= 127) return true; // 100.64.0.0/10 CGNAT
  if (a === 127) return true; // 127.0.0.0/8 loopback
  if (a === 169 && b === 254) return true; // 169.254.0.0/16 link-local / metadata
  if (a === 172 && b >= 16 && b <= 31) return true; // 172.16.0.0/12 private
  if (a === 192 && b === 168) return true; // 192.168.0.0/16 private
  if (a >= 224) return true; // multicast & reserved
  return false;
}

function isBlockedIpv6(rawIp: string): boolean {
  const ip = rawIp.toLowerCase();
  if (ip === '::' || ip === '::1') return true;
  if (ip.startsWith('::ffff:')) {
    const mapped = ip.slice('::ffff:'.length);
    if (net.isIPv4(mapped)) {
      return isBlockedIpv4(mapped);
    }
  }
  const firstSegment = ip.split(':')[0] || '0';
  const firstVal = Number.parseInt(firstSegment, 16);
  if (!Number.isNaN(firstVal)) {
    // fc00::/7 (unique local)
    if ((firstVal & 0xfe00) === 0xfc00) return true;
    // fe80::/10 (link-local)
    if ((firstVal & 0xffc0) === 0xfe80) return true;
    // ff00::/8 (multicast)
    if ((firstVal & 0xff00) === 0xff00) return true;
  }
  return false;
}

export function validateUpstreamJmapUrl(
  rawUrl: string,
  options: UrlValidationOptions = {}
): UrlValidationResult {
  const trimmed = typeof rawUrl === 'string' ? rawUrl.trim() : '';
  if (!trimmed || hasControlCharsOrWhitespace(trimmed)) {
    return {
      ok: false,
      error: 'Invalid JMAP URL: must not be empty or contain whitespace/control characters.',
    };
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return { ok: false, error: 'Malformed JMAP URL.' };
  }

  if (parsed.username || parsed.password) {
    return { ok: false, error: 'JMAP URL must not embed credentials.' };
  }

  const scheme = parsed.protocol.toLowerCase();
  if (scheme !== 'https:' && scheme !== 'http:') {
    return { ok: false, error: 'Only HTTPS JMAP endpoints are permitted.' };
  }

  const host = stripIpv6Brackets(parsed.hostname.toLowerCase());
  if (!host) {
    return { ok: false, error: 'JMAP URL is missing a valid hostname.' };
  }

  const allowLoopbackHttp = Boolean(options.allowLoopbackHttp);
  const loopback = isLoopbackHostname(host);

  if (scheme === 'http:' && !(allowLoopbackHttp && loopback)) {
    return {
      ok: false,
      error: 'Refusing to send JMAP Bearer token over insecure http:// endpoint; use https://.',
    };
  }

  if (loopback) {
    if (!allowLoopbackHttp) {
      return {
        ok: false,
        error: 'Loopback JMAP endpoints are not permitted in production proxy mode.',
      };
    }
    return { ok: true, url: parsed };
  }

  if (
    host === 'metadata' ||
    host === 'metadata.google.internal' ||
    host.endsWith('.internal') ||
    host.endsWith('.local') ||
    host.endsWith('.localhost')
  ) {
    return {
      ok: false,
      error: 'Refusing to forward JMAP Bearer token to internal or metadata hostnames.',
    };
  }

  const ipType = net.isIP(host);
  if (ipType === 4 && isBlockedIpv4(host)) {
    return {
      ok: false,
      error: 'Refusing to forward JMAP Bearer token to private or link-local IP addresses.',
    };
  }
  if (ipType === 6 && isBlockedIpv6(host)) {
    return {
      ok: false,
      error: 'Refusing to forward JMAP Bearer token to private or link-local IPv6 addresses.',
    };
  }

  return { ok: true, url: parsed };
}

function effectivePort(url: URL): string {
  if (url.port) return url.port;
  return url.protocol === 'https:' ? '443' : '80';
}

export function validateSameOriginJmapUrl(
  sessionUrlStr: string,
  targetUrlStr: string,
  options: UrlValidationOptions = {}
): UrlValidationResult {
  const sessionCheck = validateUpstreamJmapUrl(sessionUrlStr, options);
  if (!sessionCheck.ok) {
    return sessionCheck;
  }
  const targetCheck = validateUpstreamJmapUrl(targetUrlStr, options);
  if (!targetCheck.ok) {
    return targetCheck;
  }

  const s = sessionCheck.url;
  const t = targetCheck.url;
  if (
    s.protocol.toLowerCase() !== t.protocol.toLowerCase() ||
    s.hostname.toLowerCase() !== t.hostname.toLowerCase() ||
    effectivePort(s) !== effectivePort(t)
  ) {
    return {
      ok: false,
      error: 'Refusing cross-origin JMAP API request that differs from configured session origin.',
    };
  }
  return { ok: true, url: t };
}

export function redactSensitiveText(text: string, extraSecrets: string[] = []): string {
  let out = text;
  // Redact Authorization Bearer values
  out = out.replace(/Bearer\s+[A-Za-z0-9._~+/=-]+/gi, 'Bearer <REDACTED>');
  // Redact sensitive URL query parameters
  out = out.replace(/([?&])([A-Za-z0-9_.-]+)=([^&#\s]+)/g, (match, prefix: string, key: string) => {
    if (SENSITIVE_QUERY_KEYS.has(key.toLowerCase())) {
      return `${prefix}${key}=<REDACTED>`;
    }
    return match;
  });
  for (const secret of extraSecrets) {
    if (secret && secret.length >= 4) {
      out = out.split(secret).join('<REDACTED>');
    }
  }
  return out;
}

export interface SanitizedTelemetryEvent {
  ts: string;
  run_id: string;
  event: string;
  level: 'DEBUG' | 'INFO' | 'WARNING' | 'ERROR';
  message?: string;
  mailbox_name?: string;
  jmap_methods?: string[];
  duration_ms?: number;
  http_status?: number;
  ok?: boolean;
  code?: string;
  error?: string;
  request_bytes?: number;
  response_bytes?: number;
  account_id?: string;
  status?: string;
}

export function sanitizeTelemetryEvent(
  raw: unknown,
  extraSecrets: string[] = []
): { ok: true; event: SanitizedTelemetryEvent } | { ok: false; error: string } {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    return { ok: false, error: 'Telemetry event must be a JSON object.' };
  }

  const obj = raw as Record<string, unknown>;
  if (typeof obj.event !== 'string' || !EVENT_NAME_RE.test(obj.event.trim())) {
    return {
      ok: false,
      error: 'Telemetry event requires a valid "event" identifier (1-64 alphanumeric/underscore chars).',
    };
  }

  const rawLevel = typeof obj.level === 'string' ? obj.level.trim().toUpperCase() : 'INFO';
  const level = (VALID_LOG_LEVELS.has(rawLevel) ? rawLevel : 'INFO') as SanitizedTelemetryEvent['level'];

  let ts = new Date().toISOString();
  if (typeof obj.ts === 'string' && obj.ts.trim()) {
    const parsedTs = Date.parse(obj.ts);
    if (!Number.isNaN(parsedTs)) {
      ts = new Date(parsedTs).toISOString();
    }
  }

  const runId =
    typeof obj.run_id === 'string' && obj.run_id.trim()
      ? redactSensitiveText(obj.run_id.trim().slice(0, 128), extraSecrets)
      : 'live-api-ingest';

  const sanitized: SanitizedTelemetryEvent = {
    ts,
    run_id: runId,
    event: obj.event.trim(),
    level,
  };

  const assignString = (
    key: 'message' | 'mailbox_name' | 'code' | 'error' | 'account_id' | 'status',
    maxLen: number
  ) => {
    const val = obj[key];
    if (typeof val === 'string' && val.trim()) {
      sanitized[key] = redactSensitiveText(val.trim().slice(0, maxLen), extraSecrets);
    }
  };

  assignString('message', 2000);
  assignString('mailbox_name', 256);
  assignString('code', 128);
  assignString('error', 2000);
  assignString('account_id', 128);
  assignString('status', 64);

  if (Array.isArray(obj.jmap_methods)) {
    const methods = obj.jmap_methods
      .filter((m): m is string => typeof m === 'string' && m.trim().length > 0)
      .slice(0, 32)
      .map((m) => redactSensitiveText(m.trim().slice(0, 128), extraSecrets));
    if (methods.length > 0) {
      sanitized.jmap_methods = methods;
    }
  }

  if (typeof obj.duration_ms === 'number' && Number.isFinite(obj.duration_ms) && obj.duration_ms >= 0) {
    sanitized.duration_ms = Math.round(obj.duration_ms * 1000) / 1000;
  }

  if (
    typeof obj.http_status === 'number' &&
    Number.isInteger(obj.http_status) &&
    obj.http_status >= 100 &&
    obj.http_status <= 599
  ) {
    sanitized.http_status = obj.http_status;
  }

  if (typeof obj.ok === 'boolean') {
    sanitized.ok = obj.ok;
  }

  if (
    typeof obj.request_bytes === 'number' &&
    Number.isFinite(obj.request_bytes) &&
    obj.request_bytes >= 0
  ) {
    sanitized.request_bytes = Math.floor(obj.request_bytes);
  }

  if (
    typeof obj.response_bytes === 'number' &&
    Number.isFinite(obj.response_bytes) &&
    obj.response_bytes >= 0
  ) {
    sanitized.response_bytes = Math.floor(obj.response_bytes);
  }

  return { ok: true, event: sanitized };
}

/** Read-only JMAP methods: RFC 8620 standard read methods and Core/echo. */
export function isReadOnlyJmapMethod(methodName: string): boolean {
  if (methodName === 'Core/echo') return true;
  const slash = methodName.indexOf('/');
  if (slash <= 0) return false;
  const verb = methodName.slice(slash + 1);
  return verb === 'get' || verb === 'query' || verb === 'changes' || verb === 'queryChanges';
}

export function validateJmapMethodCalls(
  methodCalls: unknown,
  options: { allowWrites?: boolean } = {}
):
  | { ok: true; calls: Array<[string, Record<string, unknown>, string]> }
  | { ok: false; error: string; status: 400 | 403 } {
  if (!Array.isArray(methodCalls) || methodCalls.length === 0 || methodCalls.length > 64) {
    return {
      ok: false,
      error: 'methodCalls must be a non-empty array of RFC 8620 method call tuples (max 64).',
      status: 400,
    };
  }

  const validated: Array<[string, Record<string, unknown>, string]> = [];
  for (const item of methodCalls) {
    if (!Array.isArray(item) || item.length !== 3) {
      return {
        ok: false,
        error: 'Each JMAP methodCall must be a 3-element tuple: [methodName, args, callId].',
        status: 400,
      };
    }
    const [methodName, args, callId] = item;
    if (
      typeof methodName !== 'string' ||
      !/^[A-Za-z0-9_/-]{1,64}$/.test(methodName) ||
      !args ||
      typeof args !== 'object' ||
      Array.isArray(args) ||
      typeof callId !== 'string' ||
      callId.trim().length === 0 ||
      callId.length > 64
    ) {
      return {
        ok: false,
        error: 'Invalid JMAP methodCall tuple: check method name, arguments object, and call ID.',
        status: 400,
      };
    }
    if (!options.allowWrites && !isReadOnlyJmapMethod(methodName)) {
      return {
        ok: false,
        error:
          `JMAP method ${methodName} is not allowed: the proxy is read-only. ` +
          'Set MAIL2MAIL_JMAP_ALLOW_WRITES=1 to allow methods that change mail.',
        status: 403,
      };
    }
    validated.push([methodName, args as Record<string, unknown>, callId]);
  }
  return { ok: true, calls: validated };
}
