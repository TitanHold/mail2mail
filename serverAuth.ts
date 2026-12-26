import crypto from 'node:crypto';
import type { NextFunction, Request, Response } from 'express';

export interface BearerAuthOptions {
  apiToken?: string;
}

function hasControlCharsOrWhitespace(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code <= 32 || code === 127) {
      return true;
    }
  }
  return false;
}

export function constantTimeEqual(a: string, b: string): boolean {
  // High-entropy Bearer API token comparison using constant-time byte compare (no password hash needed).
  const bufA = Buffer.from(a, 'utf8');
  const bufB = Buffer.from(b, 'utf8');
  const maxLen = Math.max(bufA.length, bufB.length, 1);
  const paddedA = Buffer.alloc(maxLen);
  const paddedB = Buffer.alloc(maxLen);
  bufA.copy(paddedA);
  bufB.copy(paddedB);
  const bytesEqual = crypto.timingSafeEqual(paddedA, paddedB);
  return bytesEqual && bufA.length === bufB.length;
}

export function extractBearerToken(headerValue: string | undefined): string | null {
  if (!headerValue || typeof headerValue !== 'string') {
    return null;
  }
  const match = /^Bearer[ \t]+([^\s]+)$/i.exec(headerValue.trim());
  if (!match) {
    return null;
  }
  const token = match[1];
  if (!token || hasControlCharsOrWhitespace(token)) {
    return null;
  }
  return token;
}

export function createBearerAuth(options: BearerAuthOptions = {}) {
  const configuredToken = (options.apiToken ?? process.env.MAIL2MAIL_API_TOKEN ?? '').trim();

  function verifyBearerToken(token: string): { ok: true } | { ok: false; status: 401 | 503; reason: string } {
    if (!configuredToken) {
      return {
        ok: false,
        status: 503,
        reason: 'Backend Bearer authentication token is not configured (set MAIL2MAIL_API_TOKEN).',
      };
    }
    if (!token || hasControlCharsOrWhitespace(token)) {
      return { ok: false, status: 401, reason: 'Malformed Bearer token.' };
    }
    if (!constantTimeEqual(token, configuredToken)) {
      return { ok: false, status: 401, reason: 'Invalid Bearer authentication token.' };
    }
    return { ok: true };
  }

  function requireBearerAuth(req: Request, res: Response, next: NextFunction): void {
    res.setHeader('Cache-Control', 'no-store');
    res.setHeader('Pragma', 'no-cache');

    if (!configuredToken) {
      res.status(503).json({
        error: 'Backend Bearer authentication token is not configured (set MAIL2MAIL_API_TOKEN).',
      });
      return;
    }

    const token = extractBearerToken(req.headers.authorization);
    if (!token) {
      res.setHeader('WWW-Authenticate', 'Bearer realm="mail2mail"');
      res.status(401).json({ error: 'Bearer authentication token is required.' });
      return;
    }

    const verified = verifyBearerToken(token);
    if (!verified.ok) {
      if (verified.status === 401) {
        res.setHeader('WWW-Authenticate', 'Bearer realm="mail2mail", error="invalid_token"');
      }
      res.status(verified.status).json({ error: verified.reason });
      return;
    }

    next();
  }

  return {
    isConfigured: Boolean(configuredToken),
    verifyBearerToken,
    requireBearerAuth,
    getConfiguredSecretsForRedaction: (): string[] => (configuredToken ? [configuredToken] : []),
  };
}

export type BearerAuth = ReturnType<typeof createBearerAuth>;
