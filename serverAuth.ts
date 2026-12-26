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

const COMPARE_KEY = crypto.randomBytes(32);

export function constantTimeEqual(a: string, b: string): boolean {
  // Keyed HMAC with a per-process random key avoids unkeyed hash alerts and hides token length.
  const digestA = crypto.createHmac('sha256', COMPARE_KEY).update(a, 'utf8').digest();
  const digestB = crypto.createHmac('sha256', COMPARE_KEY).update(b, 'utf8').digest();
  return crypto.timingSafeEqual(digestA, digestB);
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
