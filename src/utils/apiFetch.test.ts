import test from 'node:test';
import assert from 'node:assert/strict';
import { API_TOKEN_STORAGE_KEY, apiFetch, resetApiFetchPromptState } from './apiFetch';

function memoryStorage() {
  const data = new Map<string, string>();
  return {
    data,
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => void data.set(k, v),
    removeItem: (k: string) => void data.delete(k),
  };
}

function fakeServer(token: string | null) {
  const seen: Array<string | null> = [];
  const fetchImpl = (async (_input: RequestInfo | URL, init?: RequestInit) => {
    const auth = new Headers(init?.headers).get('Authorization');
    seen.push(auth);
    const ok = token === null || auth === `Bearer ${token}`;
    return new Response(ok ? '{}' : '{"error":"auth"}', { status: ok ? 200 : 401 });
  }) as typeof fetch;
  return { fetchImpl, seen };
}

test('no token needed: one request, no prompt, nothing stored', async () => {
  resetApiFetchPromptState();
  const storage = memoryStorage();
  const server = fakeServer(null);
  let prompted = 0;
  const res = await apiFetch('/api/jmap-logs', undefined, {
    fetchImpl: server.fetchImpl, storage, promptForToken: () => { prompted += 1; return 'x'; },
  });
  assert.equal(res.status, 200);
  assert.equal(prompted, 0);
  assert.deepEqual(server.seen, [null]);
  assert.equal(storage.data.size, 0);
});

test('401 prompts once, retries with the token and stores it for the session', async () => {
  resetApiFetchPromptState();
  const storage = memoryStorage();
  const server = fakeServer('secret');
  let prompted = 0;
  const deps = { fetchImpl: server.fetchImpl, storage, promptForToken: () => { prompted += 1; return ' secret '; } };
  assert.equal((await apiFetch('/api/jmap-logs', undefined, deps)).status, 200);
  assert.equal(storage.data.get(API_TOKEN_STORAGE_KEY), 'secret');
  assert.equal((await apiFetch('/api/batch-queues', undefined, deps)).status, 200);
  assert.equal(prompted, 1);
  assert.deepEqual(server.seen, [null, 'Bearer secret', 'Bearer secret']);
});

test('a wrong stored token is dropped and the user is asked again', async () => {
  resetApiFetchPromptState();
  const storage = memoryStorage();
  storage.setItem(API_TOKEN_STORAGE_KEY, 'stale');
  const server = fakeServer('secret');
  const res = await apiFetch('/api/jmap-logs', undefined, {
    fetchImpl: server.fetchImpl, storage, promptForToken: () => 'secret',
  });
  assert.equal(res.status, 200);
  assert.equal(storage.data.get(API_TOKEN_STORAGE_KEY), 'secret');
});

test('after a cancelled prompt the polling dashboard is not asked again', async () => {
  resetApiFetchPromptState();
  const storage = memoryStorage();
  const server = fakeServer('secret');
  let prompted = 0;
  const deps = { fetchImpl: server.fetchImpl, storage, promptForToken: () => { prompted += 1; return null; } };
  assert.equal((await apiFetch('/api/jmap-logs', undefined, deps)).status, 401);
  assert.equal((await apiFetch('/api/jmap-logs', undefined, deps)).status, 401);
  assert.equal(prompted, 1);
});
