import dns from 'node:dns/promises';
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

function normalizeHostname(rawHostname: string): string {
  return stripIpv6Brackets(rawHostname.trim().toLowerCase()).replace(/\.+$/, '');
}

export function isLoopbackHostname(rawHostname: string): boolean {
  const host = normalizeHostname(rawHostname);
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

function parseIpv6Bytes(rawIp: string): Uint8Array | null {
  const ip = rawIp.trim().toLowerCase().split('%')[0] ?? '';
  if (!ip) return null;

  // Handle optional embedded IPv4 suffix (e.g. ::ffff:127.0.0.1)
  let normalized = ip;
  const lastColon = ip.lastIndexOf(':');
  if (lastColon !== -1 && ip.slice(lastColon + 1).includes('.')) {
    const v4Part = ip.slice(lastColon + 1);
    if (net.isIPv4(v4Part) === false) return null;
    const octets = v4Part.split('.').map((p) => Number.parseInt(p, 10));
    if (octets.length !== 4 || octets.some((o) => Number.isNaN(o) || o < 0 || o > 255)) return null;
    const hi = ((octets[0]! << 8) | octets[1]!).toString(16);
    const lo = ((octets[2]! << 8) | octets[3]!).toString(16);
    normalized = `${ip.slice(0, lastColon)}:${hi}:${lo}`;
  }

  const halves = normalized.split('::');
  if (halves.length > 2) return null;
  const left = halves[0] ? halves[0].split(':') : [];
  const right = halves.length === 2 && halves[1] ? halves[1].split(':') : [];
  const missing = halves.length === 2 ? 8 - (left.length + right.length) : 0;
  if (halves.length === 1 && left.length !== 8) return null;
  if (missing < 0) return null;

  const groups = [...left, ...Array<string>(missing).fill('0'), ...right];
  if (groups.length !== 8) return null;

  const out = new Uint8Array(16);
  for (let i = 0; i < 8; i++) {
    const g = groups[i]!;
    if (!/^[0-9a-f]{1,4}$/.test(g)) return null;
    const val = Number.parseInt(g, 16);
    out[i * 2] = (val >> 8) & 0xff;
    out[i * 2 + 1] = val & 0xff;
  }
  return out;
}

function ipv4FromTail(bytes: Uint8Array): string {
  return `${bytes[12]}.${bytes[13]}.${bytes[14]}.${bytes[15]}`;
}

function isBlockedIpv6(rawIp: string): boolean {
  const bytes = parseIpv6Bytes(rawIp);
  if (!bytes) return true; // fail closed on unparseable IPv6 literals

  const isZeroPrefix = (len: number) => {
    for (let i = 0; i < len; i++) {
      if (bytes[i] !== 0) return false;
    }
    return true;
  };

  // :: (unspecified) and ::1 (loopback)
  if (isZeroPrefix(15) && (bytes[15] === 0 || bytes[15] === 1)) return true;
  // ::ffff:0:0/96 (IPv4-mapped IPv6, both dotted-quad and WHATWG hex normalized form)
  if (isZeroPrefix(10) && bytes[10] === 0xff && bytes[11] === 0xff) {
    return isBlockedIpv4(ipv4FromTail(bytes));
  }
  // ::ffff:0:0:0/96 (RFC 2765 IPv4-translated)
  if (isZeroPrefix(8) && bytes[8] === 0xff && bytes[9] === 0xff && bytes[10] === 0 && bytes[11] === 0) {
    return isBlockedIpv4(ipv4FromTail(bytes));
  }
  // ::/96 (deprecated IPv4-compatible)
  if (isZeroPrefix(12)) {
    return isBlockedIpv4(ipv4FromTail(bytes));
  }
  // 64:ff9b::/96 (RFC 6052 NAT64 well-known prefix) and 64:ff9b:1::/48 (RFC 8215 local-use NAT64)
  if (bytes[0] === 0x00 && bytes[1] === 0x64 && bytes[2] === 0xff && bytes[3] === 0x9b) {
    if (bytes[4] === 0 && bytes[5] === 1) return true;
    if (bytes[4] === 0 && bytes[5] === 0 && bytes[6] === 0 && bytes[7] === 0 && bytes[8] === 0 && bytes[9] === 0 && bytes[10] === 0 && bytes[11] === 0) {
      return isBlockedIpv4(ipv4FromTail(bytes));
    }
  }
  // 100::/64 (RFC 6666 discard-only)
  if (bytes[0] === 0x01 && bytes[1] === 0x00 && bytes[2] === 0 && bytes[3] === 0 && bytes[4] === 0 && bytes[5] === 0 && bytes[6] === 0 && bytes[7] === 0) {
    return true;
  }
  // 2001:0000::/32 (RFC 4380 Teredo)
  if (bytes[0] === 0x20 && bytes[1] === 0x01 && bytes[2] === 0x00 && bytes[3] === 0x00) return true;
  // 2001:0002::/48 (RFC 5180 benchmarking)
  if (
    bytes[0] === 0x20 &&
    bytes[1] === 0x01 &&
    bytes[2] === 0x00 &&
    bytes[3] === 0x02 &&
    bytes[4] === 0x00 &&
    bytes[5] === 0x00
  ) {
    return true;
  }
  // 2001:10::/28 and 2001:20::/28 (ORCHID / ORCHIDv2)
  if (
    bytes[0] === 0x20 &&
    bytes[1] === 0x01 &&
    bytes[2] === 0x00 &&
    ((bytes[3]! & 0xf0) === 0x10 || (bytes[3]! & 0xf0) === 0x20)
  ) {
    return true;
  }
  // 2001:db8::/32 (RFC 3849 documentation)
  if (bytes[0] === 0x20 && bytes[1] === 0x01 && bytes[2] === 0x0d && bytes[3] === 0xb8) return true;
  // 2002::/16 (RFC 3056 6to4)
  if (bytes[0] === 0x20 && bytes[1] === 0x02) return true;
  // fc00::/7 (unique local)
  if ((bytes[0]! & 0xfe) === 0xfc) return true;
  // fe80::/10 (link-local)
  if (bytes[0] === 0xfe && (bytes[1]! & 0xc0) === 0x80) return true;
  // fec0::/10 (deprecated site-local)
  if (bytes[0] === 0xfe && (bytes[1]! & 0xc0) === 0xc0) return true;
  // ff00::/8 (multicast)
  if (bytes[0] === 0xff) return true;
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

  const host = normalizeHostname(parsed.hostname);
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

export type DnsLookupFn = (host: string) => Promise<Array<{ address: string; family: number }>>;

export type ResolvedJmapAddress = { address: string; family: number };

export type ResolvedUrlValidationResult =
  | { ok: true; url: URL; pinnedAddresses: ResolvedJmapAddress[] }
  | { ok: false; error: string };

export async function resolveAndValidateUpstreamJmapUrl(
  rawUrl: string,
  options: UrlValidationOptions & { lookup?: DnsLookupFn } = {}
): Promise<ResolvedUrlValidationResult> {
  const lexical = validateUpstreamJmapUrl(rawUrl, options);
  if (!lexical.ok) {
    return lexical;
  }
  const host = normalizeHostname(lexical.url.hostname);
  const ipLiteralFamily = net.isIP(host);
  if (ipLiteralFamily !== 0) {
    return {
      ok: true,
      url: lexical.url,
      pinnedAddresses: [{ address: host, family: ipLiteralFamily }],
    };
  }
  if (isLoopbackHostname(host) && options.allowLoopbackHttp) {
    return {
      ok: true,
      url: lexical.url,
      pinnedAddresses: [{ address: '127.0.0.1', family: 4 }],
    };
  }
  const lookupFn: DnsLookupFn =
    options.lookup ?? ((h: string) => dns.lookup(h, { all: true, verbatim: true }));
  let records: Array<{ address: string; family: number }>;
  try {
    records = await lookupFn(host);
  } catch {
    return {
      ok: false,
      error: 'Unable to resolve upstream JMAP hostname.',
    };
  }
  if (!records || records.length === 0) {
    return {
      ok: false,
      error: 'Upstream JMAP hostname resolved to zero addresses.',
    };
  }
  const pinnedAddresses: ResolvedJmapAddress[] = [];
  for (const rec of records) {
    const addr = stripIpv6Brackets(rec.address.trim().toLowerCase());
    const ipType = net.isIP(addr);
    if (ipType === 4 && isBlockedIpv4(addr)) {
      return {
        ok: false,
        error: 'Refusing to forward JMAP Bearer token to hostname resolving to private, loopback, or link-local IPv4.',
      };
    }
    if (ipType === 6 && isBlockedIpv6(addr)) {
      return {
        ok: false,
        error: 'Refusing to forward JMAP Bearer token to hostname resolving to private, loopback, or link-local IPv6.',
      };
    }
    if (ipType === 0) {
      return {
        ok: false,
        error: 'Upstream JMAP hostname resolved to an unrecognized address.',
      };
    }
    pinnedAddresses.push({ address: addr, family: ipType });
  }
  return { ok: true, url: lexical.url, pinnedAddresses };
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
    normalizeHostname(s.hostname) !== normalizeHostname(t.hostname) ||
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
  // Redact Authorization Bearer values (any non-whitespace token characters)
  out = out.replace(/Bearer\s+\S+/gi, 'Bearer <REDACTED>');
  // Redact sensitive URL query parameters
  out = out.replace(/([?&])([A-Za-z0-9_.-]+)=([^&#\s]+)/g, (match, prefix: string, key: string) => {
    if (SENSITIVE_QUERY_KEYS.has(key.toLowerCase())) {
      return `${prefix}${key}=<REDACTED>`;
    }
    return match;
  });
  for (const secret of extraSecrets) {
    if (secret) {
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
