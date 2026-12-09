/**
 * fetch() for the dashboard's /api endpoints.
 *
 * When the server is started with MAIL2MAIL_REQUIRE_AUTH_FOR_LOGS=1, the log and
 * batch-queue endpoints need the API token (MAIL2MAIL_API_TOKEN). On a 401 this asks
 * for it once, keeps it in sessionStorage for this browser tab only, and retries.
 * Without that setting the server answers 200 and no token is ever requested.
 */

export const API_TOKEN_STORAGE_KEY = 'mail2mail.apiToken';

export interface ApiFetchDeps {
  fetchImpl?: typeof fetch;
  storage?: Pick<Storage, 'getItem' | 'setItem' | 'removeItem'> | null;
  promptForToken?: () => string | null;
}

function defaultStorage(): ApiFetchDeps['storage'] {
  try {
    return typeof window !== 'undefined' ? window.sessionStorage : null;
  } catch {
    return null;
  }
}

function defaultPrompt(): string | null {
  if (typeof window === 'undefined' || typeof window.prompt !== 'function') return null;
  return window.prompt(
    'This mail2mail server requires its API token (MAIL2MAIL_API_TOKEN) to show logs. Enter it to continue:'
  );
}

function withToken(init: RequestInit | undefined, token: string | null): RequestInit {
  if (!token) return init ?? {};
  const headers = new Headers(init?.headers);
  headers.set('Authorization', `Bearer ${token}`);
  return { ...init, headers };
}

export async function apiFetch(
  input: string,
  init?: RequestInit,
  deps: ApiFetchDeps = {}
): Promise<Response> {
  const fetchImpl = deps.fetchImpl ?? fetch;
  const storage = deps.storage === undefined ? defaultStorage() : deps.storage;
  const promptForToken = deps.promptForToken ?? defaultPrompt;

  const stored = storage?.getItem(API_TOKEN_STORAGE_KEY) ?? null;
  const first = await fetchImpl(input, withToken(init, stored));
  if (first.status !== 401) return first;

  // Another request may have stored a token while this one was in flight.
  const current = storage?.getItem(API_TOKEN_STORAGE_KEY) ?? null;
  if (current && current !== stored) {
    return fetchImpl(input, withToken(init, current));
  }
  if (stored) storage?.removeItem(API_TOKEN_STORAGE_KEY);
  // The dashboard polls; after one cancelled prompt, stop asking until the page reloads.
  if (promptDeclined) return first;
  const entered = (promptForToken() ?? '').trim();
  if (!entered) {
    promptDeclined = true;
    return first;
  }
  const retry = await fetchImpl(input, withToken(init, entered));
  if (retry.ok) storage?.setItem(API_TOKEN_STORAGE_KEY, entered);
  return retry;
}

let promptDeclined = false;

/** Test hook: forget a cancelled prompt. */
export function resetApiFetchPromptState(): void {
  promptDeclined = false;
}
