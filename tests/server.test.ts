import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import type { AddressInfo } from 'node:net';
import { createApp, type CreateAppOptions } from '../server';
import { createBearerAuth } from '../serverAuth';
import {
  isReadOnlyJmapMethod,
  redactSensitiveText,
  resolveAndValidateUpstreamJmapUrl,
  validateJmapMethodCalls,
  validateUpstreamJmapUrl,
} from '../serverJmapSecurity';

interface TestFixture {
  baseUrl: string;
  workspaceDir: string;
  outsideDir: string;
  apiToken: string;
  authHeaders: Record<string, string>;
  escapeLogRelPath: string;
  escapeQueueRelPath: string;
  close: () => Promise<void>;
}

async function createServerFixture(
  overrides: Partial<CreateAppOptions> = {}
): Promise<TestFixture> {
  const maxLogBytes = overrides.maxLogBytes ?? 4096;
  const apiToken = overrides.auth?.apiToken ?? 'm2m-local-cli-bearer-token-999';

  const tempRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'mail2mail-server-test-'));
  const workspaceDir = path.join(tempRoot, 'workspace');
  const outsideDir = path.join(tempRoot, 'outside');

  await fs.mkdir(path.join(workspaceDir, 'samples'), { recursive: true });
  await fs.mkdir(path.join(workspaceDir, '.git'), { recursive: true });
  await fs.mkdir(path.join(workspaceDir, 'src'), { recursive: true });
  await fs.mkdir(outsideDir, { recursive: true });

  // Valid JMAP log file
  const validLog = [
    JSON.stringify({
      ts: '2026-03-01T10:00:00Z',
      run_id: 'run-alpha',
      event: 'sync_start',
      level: 'INFO',
    }),
    JSON.stringify({
      ts: '2026-03-01T10:00:05Z',
      run_id: 'run-alpha',
      event: 'sync_complete',
      status: 'completed',
      level: 'INFO',
    }),
  ].join('\n');
  await fs.writeFile(path.join(workspaceDir, 'samples', 'jmap_with_errors.jsonl'), validLog, 'utf-8');

  // Oversize log file
  await fs.writeFile(
    path.join(workspaceDir, 'samples', 'oversize.jsonl'),
    'x'.repeat(maxLogBytes + 128),
    'utf-8'
  );

  // Valid batch queue file
  const validQueue = JSON.stringify({
    name: 'Test Migration Queue',
    status: 'completed',
    jobs: [
      { id: 'job-1', source: 'inbox.mbox', target: 'inbox.eml', status: 'completed' },
    ],
  });
  await fs.writeFile(path.join(workspaceDir, 'samples', 'batch_queue_report.json'), validQueue, 'utf-8');

  // Non-queue arbitrary JSON file
  await fs.writeFile(
    path.join(workspaceDir, 'samples', 'arbitrary.json'),
    JSON.stringify({ hello: 'world', notAQueue: true }),
    'utf-8'
  );

  // Config JSON file in workspace root
  await fs.writeFile(
    path.join(workspaceDir, 'package.json'),
    JSON.stringify({ name: 'secret-config', jobs: [{ id: 'fake' }] }),
    'utf-8'
  );

  // Hidden directory and ignored directory files
  await fs.writeFile(path.join(workspaceDir, '.git', 'hidden.jsonl'), validLog, 'utf-8');
  await fs.writeFile(path.join(workspaceDir, 'src', 'ignored.jsonl'), validLog, 'utf-8');

  // Outside files + symlinks escaping workspace (fall back to NTFS junction on non-elevated Windows)
  await fs.writeFile(path.join(outsideDir, 'escape.jsonl'), '{"secret":true}\n', 'utf-8');
  await fs.writeFile(path.join(outsideDir, 'escape.json'), validQueue, 'utf-8');
  let escapeLogRelPath = 'samples/symlink_escape.jsonl';
  let escapeQueueRelPath = 'samples/symlink_escape.json';
  try {
    await fs.symlink(
      path.join(outsideDir, 'escape.jsonl'),
      path.join(workspaceDir, 'samples', 'symlink_escape.jsonl')
    );
    await fs.symlink(
      path.join(outsideDir, 'escape.json'),
      path.join(workspaceDir, 'samples', 'symlink_escape.json')
    );
  } catch (err) {
    const code = (err as NodeJS.ErrnoException | undefined)?.code;
    if (process.platform === 'win32' && code === 'EPERM') {
      await fs.symlink(
        outsideDir,
        path.join(workspaceDir, 'samples', 'junction_escape'),
        'junction'
      );
      escapeLogRelPath = 'samples/junction_escape/escape.jsonl';
      escapeQueueRelPath = 'samples/junction_escape/escape.json';
    } else {
      throw err;
    }
  }

  const app = createApp({
    workspaceRoot: workspaceDir,
    maxLogBytes,
    ...overrides,
    auth: {
      apiToken: overrides.auth && 'apiToken' in overrides.auth ? overrides.auth.apiToken : apiToken,
    },
  });
  const server = await new Promise<ReturnType<typeof app.listen>>((resolve) => {
    const s = app.listen(0, '127.0.0.1', () => resolve(s));
  });
  const addr = server.address() as AddressInfo;

  return {
    baseUrl: `http://127.0.0.1:${addr.port}`,
    workspaceDir,
    outsideDir,
    apiToken,
    authHeaders: { Authorization: `Bearer ${apiToken}` },
    escapeLogRelPath,
    escapeQueueRelPath,
    close: async () => {
      await new Promise<void>((resolve, reject) => {
        server.close((err) => (err ? reject(err) : resolve()));
      });
      await fs.rm(tempRoot, { recursive: true, force: true });
    },
  };
}

test('GET /health returns ok status', async () => {
  const fixture = await createServerFixture();
  try {
    const res = await fetch(`${fixture.baseUrl}/health`);
    assert.equal(res.status, 200);
    const body = (await res.json()) as { status: string; service: string };
    assert.equal(body.status, 'ok');
    assert.equal(body.service, 'mail2mail-jmap-visualizer');
  } finally {
    await fixture.close();
  }
});

test('Telemetry ingestion and JMAP API routes enforce Bearer authentication and fail closed when unconfigured', async () => {
  const fixture = await createServerFixture();
  try {
    const protectedEndpoints = [
      { method: 'POST', path: '/api/jmap-logs/events' },
      { method: 'GET', path: '/api/jmap/session' },
      { method: 'POST', path: '/api/jmap/request' },
    ];

    for (const ep of protectedEndpoints) {
      // Missing header -> 401
      const res = await fetch(`${fixture.baseUrl}${ep.path}`, { method: ep.method });
      assert.equal(res.status, 401, `${ep.method} ${ep.path} must require Bearer auth`);
      assert.match(res.headers.get('www-authenticate') ?? '', /^Bearer/i);
      assert.equal(res.headers.get('cache-control'), 'no-store');
    }

    // Wrong Bearer token -> 401
    const badTokRes = await fetch(`${fixture.baseUrl}/api/jmap-logs/events`, {
      method: 'POST',
      headers: { Authorization: 'Bearer wrong-token-value', 'Content-Type': 'application/json' },
      body: JSON.stringify({ event: 'api_call' }),
    });
    assert.equal(badTokRes.status, 401);

    // Non-Bearer scheme -> 401
    const basicRes = await fetch(`${fixture.baseUrl}/api/jmap/session`, {
      headers: { Authorization: `Basic ${Buffer.from('admin:pass').toString('base64')}` },
    });
    assert.equal(basicRes.status, 401);

    // Query parameter token must NEVER be accepted -> 401
    const queryTokRes = await fetch(
      `${fixture.baseUrl}/api/jmap/session?token=${encodeURIComponent(fixture.apiToken)}`
    );
    assert.equal(queryTokRes.status, 401);
  } finally {
    await fixture.close();
  }

  // Fails closed with 503 when MAIL2MAIL_API_TOKEN is not configured
  const unconfigured = await createServerFixture({ auth: { apiToken: '' } });
  try {
    const res = await fetch(`${unconfigured.baseUrl}/api/jmap-logs/events`, {
      method: 'POST',
      headers: { Authorization: 'Bearer anything', 'Content-Type': 'application/json' },
      body: JSON.stringify({ event: 'api_call' }),
    });
    assert.equal(res.status, 503);
  } finally {
    await unconfigured.close();
  }
});

test('Bearer auth helper rejects empty, whitespace, and control-character tokens', () => {
  const auth = createBearerAuth({ apiToken: 'valid-secret-token' });
  assert.equal(auth.verifyBearerToken('valid-secret-token').ok, true);
  assert.equal(auth.verifyBearerToken('').ok, false);
  assert.equal(auth.verifyBearerToken('valid-secret-token\r\n').ok, false);
  assert.equal(auth.verifyBearerToken('wrong-secret-token').ok, false);
});

test('GET /api/jmap-logs discovers local workspace logs directly without a web login wall', async () => {
  const fixture = await createServerFixture();
  try {
    const res = await fetch(`${fixture.baseUrl}/api/jmap-logs`);
    assert.equal(res.status, 200);
    const body = (await res.json()) as { files: Array<{ file: string; runId: string | null }> };
    assert.equal(body.files.length, 1);
    assert.equal(body.files[0].file, 'samples/jmap_with_errors.jsonl');
    assert.equal(body.files[0].runId, 'run-alpha');
  } finally {
    await fixture.close();
  }
});

test('GET /api/jmap-logs/content enforces confinement, symlinks, hidden dirs, extensions, size, and 404', async () => {
  const fixture = await createServerFixture();
  try {
    // Valid log
    const okRes = await fetch(
      `${fixture.baseUrl}/api/jmap-logs/content?file=samples/jmap_with_errors.jsonl`
    );
    assert.equal(okRes.status, 200);
    const okBody = (await okRes.json()) as { file: string; content: string };
    assert.equal(okBody.file, 'samples/jmap_with_errors.jsonl');
    assert.match(okBody.content, /run-alpha/);

    // Symlink escaping workspace -> 403
    const symRes = await fetch(
      `${fixture.baseUrl}/api/jmap-logs/content?file=${fixture.escapeLogRelPath}`
    );
    assert.equal(symRes.status, 403);

    // Lexical traversal -> 403
    const travRes = await fetch(
      `${fixture.baseUrl}/api/jmap-logs/content?file=../outside/escape.jsonl`
    );
    assert.equal(travRes.status, 403);

    // Hidden directory -> 403
    const hiddenRes = await fetch(
      `${fixture.baseUrl}/api/jmap-logs/content?file=.git/hidden.jsonl`
    );
    assert.equal(hiddenRes.status, 403);

    // Ignored directory -> 403
    const ignoredRes = await fetch(
      `${fixture.baseUrl}/api/jmap-logs/content?file=src/ignored.jsonl`
    );
    assert.equal(ignoredRes.status, 403);

    // Disallowed extension -> 400
    const badExtRes = await fetch(
      `${fixture.baseUrl}/api/jmap-logs/content?file=package.json`
    );
    assert.equal(badExtRes.status, 400);

    // Missing file -> 404
    const missingRes = await fetch(
      `${fixture.baseUrl}/api/jmap-logs/content?file=samples/does_not_exist.jsonl`
    );
    assert.equal(missingRes.status, 404);

    // Oversize file -> 413
    const bigRes = await fetch(
      `${fixture.baseUrl}/api/jmap-logs/content?file=samples/oversize.jsonl`
    );
    assert.equal(bigRes.status, 413);
  } finally {
    await fixture.close();
  }
});

test('POST /api/jmap-logs/events persists validated telemetry, redacts Bearer secrets, and enforces path confinement', async () => {
  const fixture = await createServerFixture();
  try {
    const ingestRes = await fetch(`${fixture.baseUrl}/api/jmap-logs/events`, {
      method: 'POST',
      headers: {
        ...fixture.authHeaders,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        targetFile: 'samples/live_ingested.jsonl',
        events: [
          {
            event: 'api_call',
            level: 'INFO',
            run_id: 'run-live-1',
            jmap_methods: ['Mailbox/get'],
            duration_ms: 42.5,
            http_status: 200,
            ok: true,
            message: `Authorization: Bearer super-secret-value-12345 https://api.fastmail.com?token=leaked999 ${fixture.apiToken}`,
          },
        ],
      }),
    });
    assert.equal(ingestRes.status, 201);
    const ingestBody = (await ingestRes.json()) as { accepted: number; file: string };
    assert.equal(ingestBody.accepted, 1);
    assert.equal(ingestBody.file, 'samples/live_ingested.jsonl');

    // Read back locally and ensure secrets were redacted
    const readRes = await fetch(
      `${fixture.baseUrl}/api/jmap-logs/content?file=samples/live_ingested.jsonl`
    );
    assert.equal(readRes.status, 200);
    const readBody = (await readRes.json()) as { content: string };
    assert.doesNotMatch(readBody.content, /super-secret-value-12345/);
    assert.doesNotMatch(readBody.content, /leaked999/);
    assert.doesNotMatch(readBody.content, new RegExp(fixture.apiToken));
    assert.match(readBody.content, /Bearer <REDACTED>/);
    assert.match(readBody.content, /token=<REDACTED>/);

    // Reject path traversal & symlink target writes
    const travWrite = await fetch(`${fixture.baseUrl}/api/jmap-logs/events`, {
      method: 'POST',
      headers: { ...fixture.authHeaders, 'Content-Type': 'application/json' },
      body: JSON.stringify({ targetFile: '../outside/pwn.jsonl', events: [{ event: 'api_call' }] }),
    });
    assert.equal(travWrite.status, 403);

    const symWrite = await fetch(`${fixture.baseUrl}/api/jmap-logs/events`, {
      method: 'POST',
      headers: { ...fixture.authHeaders, 'Content-Type': 'application/json' },
      body: JSON.stringify({
        targetFile: fixture.escapeLogRelPath,
        events: [{ event: 'api_call' }],
      }),
    });
    assert.equal(symWrite.status, 403);
  } finally {
    await fixture.close();
  }
});

test('GET /api/batch-queues & /content validate batch queue schema and block config/symlink files', async () => {
  const fixture = await createServerFixture();
  try {
    const listRes = await fetch(`${fixture.baseUrl}/api/batch-queues`);
    assert.equal(listRes.status, 200);
    const listBody = (await listRes.json()) as { files: Array<{ file: string; jobCount: number }> };
    assert.equal(listBody.files.length, 1);
    assert.equal(listBody.files[0].file, 'samples/batch_queue_report.json');
    assert.equal(listBody.files[0].jobCount, 1);

    // Valid batch queue
    const okRes = await fetch(
      `${fixture.baseUrl}/api/batch-queues/content?file=samples/batch_queue_report.json`
    );
    assert.equal(okRes.status, 200);
    const okBody = (await okRes.json()) as { file: string; content: string };
    assert.equal(okBody.file, 'samples/batch_queue_report.json');
    assert.match(okBody.content, /Test Migration Queue/);

    // Config JSON (package.json) blocked -> 403
    const pkgRes = await fetch(`${fixture.baseUrl}/api/batch-queues/content?file=package.json`);
    assert.equal(pkgRes.status, 403);

    // Arbitrary non-queue JSON rejected -> 400
    const arbRes = await fetch(
      `${fixture.baseUrl}/api/batch-queues/content?file=samples/arbitrary.json`
    );
    assert.equal(arbRes.status, 400);

    // Symlink escaping workspace -> 403
    const symRes = await fetch(
      `${fixture.baseUrl}/api/batch-queues/content?file=${fixture.escapeQueueRelPath}`
    );
    assert.equal(symRes.status, 403);

    // Wrong extension -> 400
    const extRes = await fetch(
      `${fixture.baseUrl}/api/batch-queues/content?file=samples/jmap_with_errors.jsonl`
    );
    assert.equal(extRes.status, 400);
  } finally {
    await fixture.close();
  }
});

test('Upstream JMAP URL validator blocks plaintext HTTP, private IPs, metadata hosts, and loopback by default', () => {
  const blockedUrls = [
    'http://api.fastmail.com/jmap/session',
    'https://169.254.169.254/latest/meta-data',
    'https://10.0.0.5/jmap/session',
    'https://172.16.0.1/jmap/session',
    'https://192.168.1.10/jmap/session',
    'https://127.0.0.1/jmap/session',
    'https://[::1]/jmap/session',
    'https://[::ffff:127.0.0.1]/jmap/session',
    'https://[::ffff:169.254.169.254]/latest/meta-data',
    'https://[::ffff:10.0.0.5]/jmap/session',
    'https://[::ffff:0:127.0.0.1]/jmap/session',
    'https://[64:ff9b::127.0.0.1]/jmap/session',
    'https://[64:ff9b::169.254.169.254]/latest/meta-data',
    'https://127.0.0.1./jmap/session',
    'https://169.254.169.254./latest/meta-data',
    'https://localhost./jmap/session',
    'https://metadata.google.internal./computeMetadata/v1/',
    'https://metadata.google.internal/computeMetadata/v1/',
    'https://user:pass@api.fastmail.com/jmap/session',
    'file:///etc/passwd',
  ];
  for (const url of blockedUrls) {
    assert.equal(validateUpstreamJmapUrl(url).ok, false, `Expected ${url} to be blocked`);
  }
  assert.equal(validateUpstreamJmapUrl('https://api.fastmail.com/jmap/session').ok, true);
});

test('DNS-resolved SSRF guard rejects hostnames resolving to private/loopback IPs and redactSensitiveText scrubs short & punctuated tokens', async () => {
  const rebindV4 = await resolveAndValidateUpstreamJmapUrl('https://rebind.example.com/jmap/session', {
    lookup: async () => [{ address: '169.254.169.254', family: 4 }],
  });
  assert.equal(rebindV4.ok, false);

  const rebindV6 = await resolveAndValidateUpstreamJmapUrl('https://rebind6.example.com/jmap/session', {
    lookup: async () => [{ address: '::ffff:127.0.0.1', family: 6 }],
  });
  assert.equal(rebindV6.ok, false);

  const publicOk = await resolveAndValidateUpstreamJmapUrl('https://api.fastmail.com/jmap/session', {
    lookup: async () => [{ address: '103.168.172.37', family: 4 }],
  });
  assert.equal(publicOk.ok, true);

  assert.equal(
    redactSensitiveText('Authorization: Bearer tok!@#secret?x=1', ['ab']),
    'Authorization: Bearer <REDACTED>'
  );
  assert.equal(redactSensitiveText('err: ab leaked', ['ab']), 'err: <REDACTED> leaked');
});

test('JMAP API proxy injects server-side Bearer token, blocks cross-origin calls, and never leaks upstream token', async () => {
  const observedAuthHeaders: string[] = [];
  const upstreamJmapSecret = 'fmu1-server-only-jmap-secret-xyz';

  const mockJmapServer = http.createServer((req, res) => {
    observedAuthHeaders.push(req.headers.authorization ?? '');
    if (req.url === '/jmap/session' && req.method === 'GET') {
      const addr = mockJmapServer.address() as AddressInfo;
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(
        JSON.stringify({
          apiUrl: `http://127.0.0.1:${addr.port}/jmap/api`,
          primaryAccounts: { 'urn:ietf:params:jmap:mail': 'acc-proxy-1' },
          accounts: { 'acc-proxy-1': { name: 'ops@example.com' } },
          capabilities: { 'urn:ietf:params:jmap:core': {} },
        })
      );
      return;
    }
    if (req.url === '/jmap/api' && req.method === 'POST') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(
        JSON.stringify({
          using: ['urn:ietf:params:jmap:core', 'urn:ietf:params:jmap:mail'],
          methodResponses: [['Mailbox/get', { accountId: 'acc-proxy-1', list: [] }, 'm0']],
        })
      );
      return;
    }
    res.writeHead(404);
    res.end();
  });

  await new Promise<void>((resolve) => mockJmapServer.listen(0, '127.0.0.1', () => resolve()));
  const mockPort = (mockJmapServer.address() as AddressInfo).port;
  const sessionUrl = `http://127.0.0.1:${mockPort}/jmap/session`;
  const apiUrl = `http://127.0.0.1:${mockPort}/jmap/api`;

  const fixture = await createServerFixture({
    jmapToken: upstreamJmapSecret,
    jmapSessionUrl: sessionUrl,
    allowLoopbackJmapHttp: true,
  });

  try {
    // Session discovery via authenticated proxy
    const sessRes = await fetch(`${fixture.baseUrl}/api/jmap/session`, {
      headers: fixture.authHeaders,
    });
    assert.equal(sessRes.status, 200);
    const sessText = await sessRes.text();
    assert.doesNotMatch(sessText, new RegExp(upstreamJmapSecret));
    const sessBody = JSON.parse(sessText) as { apiUrl: string };
    assert.equal(sessBody.apiUrl, apiUrl);

    // JMAP API method call via authenticated proxy
    const reqRes = await fetch(`${fixture.baseUrl}/api/jmap/request`, {
      method: 'POST',
      headers: { ...fixture.authHeaders, 'Content-Type': 'application/json' },
      body: JSON.stringify({
        apiUrl,
        methodCalls: [['Mailbox/get', { accountId: 'acc-proxy-1', ids: null }, 'm0']],
      }),
    });
    assert.equal(reqRes.status, 200);
    const reqBody = (await reqRes.json()) as { methodResponses: unknown[] };
    assert.equal(reqBody.methodResponses.length, 1);

    // Write methods are refused (403) by default and never reach the upstream server
    for (const write of ['Email/set', 'EmailSubmission/set', 'Mailbox/set', 'Email/import']) {
      const writeRes = await fetch(`${fixture.baseUrl}/api/jmap/request`, {
        method: 'POST',
        headers: { ...fixture.authHeaders, 'Content-Type': 'application/json' },
        body: JSON.stringify({
          apiUrl,
          methodCalls: [
            ['Mailbox/get', { accountId: 'acc-proxy-1', ids: null }, 'm0'],
            [write, { accountId: 'acc-proxy-1', destroy: ['e1'] }, 'w1'],
          ],
        }),
      });
      assert.equal(writeRes.status, 403, `${write} should be refused`);
      assert.match(((await writeRes.json()) as { error: string }).error, /read-only/);
    }

    // Cross-origin apiUrl must be rejected (400) without sending JMAP token
    const crossRes = await fetch(`${fixture.baseUrl}/api/jmap/request`, {
      method: 'POST',
      headers: { ...fixture.authHeaders, 'Content-Type': 'application/json' },
      body: JSON.stringify({
        apiUrl: 'https://evil.example.com/jmap/api',
        methodCalls: [['Mailbox/get', { accountId: 'acc-proxy-1', ids: null }, 'm0']],
      }),
    });
    assert.equal(crossRes.status, 400);

    // Confirm upstream received the server-side Bearer token on both valid calls
    assert.deepEqual(observedAuthHeaders, [
      `Bearer ${upstreamJmapSecret}`,
      `Bearer ${upstreamJmapSecret}`,
    ]);
  } finally {
    await fixture.close();
    await new Promise<void>((resolve, reject) => {
      mockJmapServer.close((err) => (err ? reject(err) : resolve()));
    });
  }
});

function getWithHost(
  baseUrl: string,
  pathName: string,
  hostHeader: string,
  extraHeaders: Record<string, string> = {}
): Promise<{ status: number; body: string }> {
  const url = new URL(pathName, baseUrl);
  return new Promise((resolve, reject) => {
    const req = http.request(
      {
        hostname: url.hostname,
        port: url.port,
        path: url.pathname + url.search,
        method: 'GET',
        headers: { ...extraHeaders, Host: hostHeader },
      },
      (res) => {
        let body = '';
        res.setEncoding('utf8');
        res.on('data', (chunk) => (body += chunk));
        res.on('end', () => resolve({ status: res.statusCode ?? 0, body }));
      }
    );
    req.on('error', reject);
    req.end();
  });
}

test('foreign Host headers are refused (DNS rebinding protection)', async () => {
  const fixture = await createServerFixture();
  try {
    for (const host of ['attacker.example', 'attacker.example:3000', '192.168.1.20:3000']) {
      const res = await getWithHost(fixture.baseUrl, '/api/jmap-logs', host);
      assert.equal(res.status, 403, `Host ${JSON.stringify(host)} should be refused`);
      assert.doesNotMatch(res.body, /\.jsonl/);
    }
    for (const host of ['localhost:3000', '127.0.0.1', '[::1]:3000', 'LOCALHOST']) {
      const res = await getWithHost(fixture.baseUrl, '/api/jmap-logs', host);
      assert.equal(res.status, 200, `Host ${JSON.stringify(host)} should be accepted`);
    }
  } finally {
    await fixture.close();
  }
});

test('allowedHosts adds extra accepted Host names', async () => {
  const fixture = await createServerFixture({ allowedHosts: ['mail2mail.lan'] });
  try {
    assert.equal((await getWithHost(fixture.baseUrl, '/health', 'mail2mail.lan:3000')).status, 200);
    assert.equal((await getWithHost(fixture.baseUrl, '/health', 'other.lan')).status, 403);
  } finally {
    await fixture.close();
  }
});

test('hostnameFromHostHeader strips ports and IPv6 brackets', async () => {
  const { hostnameFromHostHeader } = await import('../server');
  assert.equal(hostnameFromHostHeader('Example.COM:8080'), 'example.com');
  assert.equal(hostnameFromHostHeader('[::1]:3000'), '::1');
  assert.equal(hostnameFromHostHeader('127.0.0.1'), '127.0.0.1');
  assert.equal(hostnameFromHostHeader('::1'), '::1');
  assert.equal(hostnameFromHostHeader(''), null);
  assert.equal(hostnameFromHostHeader(undefined), null);
});

test('JMAP method allowlist: read methods only unless writes are enabled', () => {
  for (const m of ['Mailbox/get', 'Email/query', 'Email/changes', 'Email/queryChanges', 'Thread/get', 'Core/echo']) {
    assert.equal(isReadOnlyJmapMethod(m), true, m);
  }
  for (const m of ['Email/set', 'Email/copy', 'Email/import', 'EmailSubmission/set', 'Email/parse', 'get', '/get']) {
    assert.equal(isReadOnlyJmapMethod(m), false, m);
  }
  const call = [['Email/set', { accountId: 'a', destroy: ['e1'] }, 'c1']];
  const refused = validateJmapMethodCalls(call);
  assert.equal(refused.ok, false);
  if (!refused.ok) assert.equal(refused.status, 403);
  assert.equal(validateJmapMethodCalls(call, { allowWrites: true }).ok, true);
});

test('requireAuthForLogs puts the log and batch-queue endpoints behind the API token', async () => {
  const fixture = await createServerFixture({ requireAuthForLogs: true });
  try {
    const paths = [
      '/api/jmap-logs',
      '/api/jmap-logs/content?file=samples/jmap_with_errors.jsonl',
      '/api/batch-queues',
      '/api/batch-queues/content?file=samples/batch_queue_report.json',
    ];
    for (const p of paths) {
      const anon = await fetch(`${fixture.baseUrl}${p}`);
      assert.equal(anon.status, 401, `${p} without a token`);
      const authed = await fetch(`${fixture.baseUrl}${p}`, { headers: fixture.authHeaders });
      assert.equal(authed.status, 200, `${p} with the token`);
    }
    assert.equal((await fetch(`${fixture.baseUrl}/health`)).status, 200);
  } finally {
    await fixture.close();
  }
});

test('MAIL2MAIL_REQUIRE_AUTH_FOR_LOGS=1 enables the same protection', async () => {
  const previous = process.env.MAIL2MAIL_REQUIRE_AUTH_FOR_LOGS;
  process.env.MAIL2MAIL_REQUIRE_AUTH_FOR_LOGS = '1';
  const fixture = await createServerFixture();
  try {
    assert.equal((await fetch(`${fixture.baseUrl}/api/jmap-logs`)).status, 401);
  } finally {
    await fixture.close();
    if (previous === undefined) delete process.env.MAIL2MAIL_REQUIRE_AUTH_FOR_LOGS;
    else process.env.MAIL2MAIL_REQUIRE_AUTH_FOR_LOGS = previous;
  }
});

test('non-loopback bind host or non-loopback Host header auto-enables log auth unless requireAuthForLogs === false', async () => {
  // 1. Non-loopback options.host requires Bearer token even on loopback request Host
  const boundLan = await createServerFixture({ host: '0.0.0.0' });
  try {
    assert.equal((await fetch(`${boundLan.baseUrl}/api/jmap-logs`)).status, 401);
    assert.equal((await fetch(`${boundLan.baseUrl}/api/batch-queues`)).status, 401);
    assert.equal(
      (await fetch(`${boundLan.baseUrl}/api/jmap-logs`, { headers: boundLan.authHeaders })).status,
      200
    );
  } finally {
    await boundLan.close();
  }

  // 2. Non-loopback process.env.HOST also auto-enables log auth
  const prevHost = process.env.HOST;
  process.env.HOST = '192.168.1.50';
  const envLan = await createServerFixture();
  try {
    assert.equal((await fetch(`${envLan.baseUrl}/api/jmap-logs`)).status, 401);
    assert.equal(
      (await fetch(`${envLan.baseUrl}/api/jmap-logs`, { headers: envLan.authHeaders })).status,
      200
    );
  } finally {
    await envLan.close();
    if (prevHost === undefined) delete process.env.HOST;
    else process.env.HOST = prevHost;
  }

  // 3. Loopback bind host with an allowed custom Host header requires Bearer auth for custom Host,
  //    while keeping loopback Host headers unauthenticated
  const customHost = await createServerFixture({ allowedHosts: ['mail2mail.lan'] });
  try {
    assert.equal((await getWithHost(customHost.baseUrl, '/api/jmap-logs', 'localhost:3000')).status, 200);
    assert.equal((await getWithHost(customHost.baseUrl, '/api/jmap-logs', 'mail2mail.lan:3000')).status, 401);
    assert.equal((await getWithHost(customHost.baseUrl, '/api/batch-queues', 'mail2mail.lan:3000')).status, 401);
    assert.equal(
      (
        await getWithHost(
          customHost.baseUrl,
          '/api/jmap-logs',
          'mail2mail.lan:3000',
          customHost.authHeaders
        )
      ).status,
      200
    );
  } finally {
    await customHost.close();
  }

  // 4. Explicit requireAuthForLogs: false overrides auto-enforcement for unit tests
  const explicitOff = await createServerFixture({
    host: '0.0.0.0',
    allowedHosts: ['mail2mail.lan'],
    requireAuthForLogs: false,
  });
  try {
    assert.equal((await getWithHost(explicitOff.baseUrl, '/api/jmap-logs', 'mail2mail.lan:3000')).status, 200);
  } finally {
    await explicitOff.close();
  }
});

test('isWithinDirectory normalizes win32 casing/UNC shares and blocks traversal/sibling/root escapes', async () => {
  const { isWithinDirectory } = await import('../server');

  // Windows drive-letter, directory, and UNC share casing normalization & confinement
  assert.equal(isWithinDirectory('C:\\workspace', 'c:\\workspace\\samples\\foo.jsonl', 'win32'), true);
  assert.equal(isWithinDirectory('C:\\Workspace', 'c:\\workspace\\samples\\foo.jsonl', 'win32'), true);
  assert.equal(isWithinDirectory('c:\\Workspace\\SubDir', 'C:\\workspace\\subdir\\samples\\foo.jsonl', 'win32'), true);
  assert.equal(isWithinDirectory('c:\\workspace', 'C:\\workspace\\foo.jsonl', 'win32'), true);
  assert.equal(isWithinDirectory('C:\\workspace', 'c:\\workspace', 'win32'), false);
  assert.equal(isWithinDirectory('C:\\workspace', 'C:\\workspace2\\foo.jsonl', 'win32'), false);
  assert.equal(isWithinDirectory('C:\\workspace', 'c:\\workspace\\..\\outside\\foo.jsonl', 'win32'), false);
  assert.equal(isWithinDirectory('C:\\workspace', 'D:\\workspace\\foo.jsonl', 'win32'), false);
  assert.equal(isWithinDirectory('C:\\Workspace', 'c:\\', 'win32'), false);
  assert.equal(isWithinDirectory('C:\\Workspace', 'c:\\workspace\\..notes.jsonl', 'win32'), true);
  assert.equal(isWithinDirectory('\\\\Server\\Share', '\\\\server\\share\\samples\\foo.jsonl', 'win32'), true);
  assert.equal(isWithinDirectory('\\\\Server\\Share', '\\\\server\\share', 'win32'), false);
  assert.equal(isWithinDirectory('\\\\Server\\Share', '\\\\server\\other\\foo.jsonl', 'win32'), false);

  // POSIX confinement
  assert.equal(isWithinDirectory('/srv/workspace', '/srv/workspace/samples/foo.jsonl', 'linux'), true);
  assert.equal(isWithinDirectory('/srv/workspace', '/srv/workspace/..notes.jsonl', 'linux'), true);
  assert.equal(isWithinDirectory('/srv/workspace', '/srv/workspace', 'linux'), false);
  assert.equal(isWithinDirectory('/srv/workspace', '/srv', 'linux'), false);
  assert.equal(isWithinDirectory('/srv/workspace', '/srv/workspace2/foo.jsonl', 'linux'), false);
  assert.equal(isWithinDirectory('/srv/workspace', '/srv/workspace/../outside/foo.jsonl', 'linux'), false);
});

test('mixed-case IGNORED_DIRS (SRC, Tests, Node_Modules) are excluded from discovery and blocked from read/write', async () => {
  const tempRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'mail2mail-mixed-case-test-'));
  const workspaceDir = path.join(tempRoot, 'workspace');
  const apiToken = 'mixed-case-test-token';
  const authHeaders = { Authorization: `Bearer ${apiToken}`, 'Content-Type': 'application/json' };

  await fs.mkdir(path.join(workspaceDir, 'samples'), { recursive: true });
  for (const dir of ['SRC', 'Tests', 'Node_Modules']) {
    await fs.mkdir(path.join(workspaceDir, dir), { recursive: true });
  }

  const validLog = JSON.stringify({
    ts: '2026-03-01T10:00:00Z',
    run_id: 'run-mixed',
    event: 'sync_start',
    level: 'INFO',
  });
  const validQueue = JSON.stringify({
    name: 'Mixed Case Queue',
    status: 'completed',
    jobs: [{ id: 'j1', source: 'in.mbox', target: 'out.eml', status: 'completed' }],
  });

  await fs.writeFile(path.join(workspaceDir, 'samples', 'valid.jsonl'), validLog, 'utf-8');
  await fs.writeFile(path.join(workspaceDir, 'samples', 'valid_queue.json'), validQueue, 'utf-8');
  for (const dir of ['SRC', 'Tests', 'Node_Modules']) {
    await fs.writeFile(path.join(workspaceDir, dir, 'ignored.jsonl'), validLog, 'utf-8');
    await fs.writeFile(path.join(workspaceDir, dir, 'ignored_queue.json'), validQueue, 'utf-8');
  }

  const app = createApp({
    workspaceRoot: workspaceDir,
    auth: { apiToken },
  });
  const server = await new Promise<ReturnType<typeof app.listen>>((resolve) => {
    const s = app.listen(0, '127.0.0.1', () => resolve(s));
  });
  const addr = server.address() as AddressInfo;
  const baseUrl = `http://127.0.0.1:${addr.port}`;

  try {
    const logsRes = await fetch(`${baseUrl}/api/jmap-logs`);
    assert.equal(logsRes.status, 200);
    const logsBody = (await logsRes.json()) as { files: Array<{ file: string }> };
    assert.deepEqual(
      logsBody.files.map((f) => f.file),
      ['samples/valid.jsonl']
    );

    const queuesRes = await fetch(`${baseUrl}/api/batch-queues`);
    assert.equal(queuesRes.status, 200);
    const queuesBody = (await queuesRes.json()) as { files: Array<{ file: string }> };
    assert.deepEqual(
      queuesBody.files.map((f) => f.file),
      ['samples/valid_queue.json']
    );

    for (const dir of ['SRC', 'Tests', 'Node_Modules']) {
      const readLog = await fetch(`${baseUrl}/api/jmap-logs/content?file=${dir}/ignored.jsonl`);
      assert.equal(readLog.status, 403, `${dir}/ignored.jsonl read should be 403`);

      const readSlashLog = await fetch(
        `${baseUrl}/api/jmap-logs/content?file=${encodeURIComponent(`${dir}\\ignored.jsonl`)}`
      );
      assert.equal(readSlashLog.status, 403, `${dir}\\ignored.jsonl read should be 403`);

      const readQueue = await fetch(
        `${baseUrl}/api/batch-queues/content?file=${dir}/ignored_queue.json`
      );
      assert.equal(readQueue.status, 403, `${dir}/ignored_queue.json read should be 403`);

      const writeLog = await fetch(`${baseUrl}/api/jmap-logs/events`, {
        method: 'POST',
        headers: authHeaders,
        body: JSON.stringify({
          targetFile: `${dir}/pwn.jsonl`,
          events: [{ event: 'api_call' }],
        }),
      });
      assert.equal(writeLog.status, 403, `${dir}/pwn.jsonl write should be 403`);
    }
  } finally {
    await new Promise<void>((resolve, reject) => {
      server.close((err) => (err ? reject(err) : resolve()));
    });
    await fs.rm(tempRoot, { recursive: true, force: true });
  }
});

test('SSRF validator blocks 6to4, Teredo, benchmarking, ORCHID, docs, and site-local IPv6 plus ADS telemetry paths', async () => {
  const { resolveAndValidateUpstreamJmapUrl } = await import('../serverJmapSecurity');
  const blockedIpv6 = [
    '2002:a9fe:a9fe::1',
    '2001::1',
    '2001:2::1',
    '2001:10::1',
    '2001:20::1',
    '2001:db8::1',
    'fec0::1',
    '64:ff9b:1::1',
  ];
  for (const addr of blockedIpv6) {
    const res = await resolveAndValidateUpstreamJmapUrl('https://jmap.example.test/.well-known/jmap', {
      lookup: async () => [{ address: addr, family: 6 }],
    });
    assert.equal(res.ok, false, `expected ${addr} to be blocked`);
  }

  const okRes = await resolveAndValidateUpstreamJmapUrl('https://jmap.example.test/.well-known/jmap', {
    lookup: async () => [{ address: '1.1.1.1', family: 4 }],
  });
  assert.equal(okRes.ok, true);
  if (okRes.ok) {
    assert.deepEqual(okRes.pinnedAddresses, [{ address: '1.1.1.1', family: 4 }]);
  }

  const tempRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'mail2mail-ads-'));
  const apiToken = 'test-ads-token-1234567890';
  const app = createApp({ workspaceRoot: tempRoot, auth: { apiToken } });
  const server = await new Promise<ReturnType<typeof app.listen>>((resolve) => {
    const s = app.listen(0, '127.0.0.1', () => resolve(s));
  });
  const addr = server.address() as AddressInfo;
  const baseUrl = `http://127.0.0.1:${addr.port}`;
  try {
    const res = await fetch(`${baseUrl}/api/jmap-logs/events`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${apiToken}`,
      },
      body: JSON.stringify({
        targetFile: 'samples/jmap_logs/legit.jsonl:hidden.jsonl',
        events: [{ event: 'api_call' }],
      }),
    });
    assert.equal(res.status, 400);
  } finally {
    await new Promise<void>((resolve, reject) => {
      server.close((err) => (err ? reject(err) : resolve()));
    });
    await fs.rm(tempRoot, { recursive: true, force: true });
  }
});

test('static dist/ and SPA fallback responses include strict Content-Security-Policy and X-Content-Type-Options: nosniff', async () => {
  const { STATIC_DIST_CSP } = await import('../server');
  const tempRoot = await fs.mkdtemp(path.join(os.tmpdir(), 'mail2mail-static-csp-'));
  const distDir = path.join(tempRoot, 'dist');
  const assetsDir = path.join(distDir, 'assets');
  await fs.mkdir(assetsDir, { recursive: true });
  await fs.writeFile(
    path.join(distDir, 'index.html'),
    '<!doctype html><html><body><div id="root"></div><script type="module" src="/assets/app.js"></script></body></html>',
    'utf-8'
  );
  await fs.writeFile(path.join(assetsDir, 'app.js'), 'console.log("ok");\n', 'utf-8');

  const app = createApp({ workspaceRoot: tempRoot, distDir });
  const server = await new Promise<ReturnType<typeof app.listen>>((resolve) => {
    const s = app.listen(0, '127.0.0.1', () => resolve(s));
  });
  const addr = server.address() as AddressInfo;
  const baseUrl = `http://127.0.0.1:${addr.port}`;

  try {
    for (const reqPath of ['/', '/assets/app.js', '/dashboard/errors']) {
      const res = await fetch(`${baseUrl}${reqPath}`);
      assert.equal(res.status, 200, `GET ${reqPath} should return 200`);
      assert.equal(res.headers.get('content-security-policy'), STATIC_DIST_CSP);
      assert.equal(res.headers.get('x-content-type-options'), 'nosniff');

      const headRes = await fetch(`${baseUrl}${reqPath}`, { method: 'HEAD' });
      assert.equal(headRes.status, 200, `HEAD ${reqPath} should return 200`);
      assert.equal(headRes.headers.get('content-security-policy'), STATIC_DIST_CSP);
      assert.equal(headRes.headers.get('x-content-type-options'), 'nosniff');
    }

    const healthRes = await fetch(`${baseUrl}/health`);
    assert.equal(healthRes.status, 200);
  } finally {
    await new Promise<void>((resolve, reject) => {
      server.close((err) => (err ? reject(err) : resolve()));
    });
    await fs.rm(tempRoot, { recursive: true, force: true });
  }
});
