# Contributing to `mail2mail`

Thank you for your interest in contributing to **`mail2mail`**!

---

## Development Setup

1. Clone the repository:
   ```bash
   git clone https://github.com/TitanHold/mail2mail.git
   cd mail2mail
   ```
2. Install in editable mode:
   ```bash
   pip install -e .
   ```
   *(Note: `mail2eml`, `mail2mbox`, and `mail_formats` use only the Python 3.10+ standard library; `pywin32` and Classic Microsoft Outlook on Windows are only required for `.pst` input/output).*

---

## Running the Test Suite

Before submitting a pull request, run the full automated test suite from the repository root:

```bash
python -m unittest discover -s tests -v
bun run lint
bun run test:ui-logic
bun run build
```

All tests in `tests/` run on Windows and Linux (using automatic COM/MAPI stubs when `pywin32` is not installed).

---

## Guidelines for Pull Requests

1. **RFC & Specification Compliance**:
   - Check [`docs/rfc_compliance/`](docs/rfc_compliance/README.md) when modifying header parsing, MIME body/attachment handling, `mboxrd` quoting, IMAP Modified UTF-7, or MAPI properties.
   - Real-world mail archives often contain malformed headers or non-standard encodings; always use [`safe_get_header`](mail_formats.py) / [`safe_get_all_headers`](mail_formats.py) and guard against parser exceptions so a single corrupted message never aborts a multi-gigabyte migration.
2. **Streaming & Memory Efficiency**:
   - Keep mailbox readers streaming ($O(1)$ memory per message) so multi-gigabyte `.mbox`, `.mbox.gz`, and `.pst` archives can be processed without loading the entire archive into RAM.
3. **Tests & Documentation**:
   - Add unit tests in `tests/` for any new format or bug fix, and update `README.md` / `docs/rfc_compliance/` as appropriate.

---

## Python & TypeScript Verification Standards

`mail2mail` aligns with the organization multi-language quality standard in [`TitanHold/.github/docs/LANGUAGE_STANDARDS.md`](https://github.com/TitanHold/.github/blob/main/docs/LANGUAGE_STANDARDS.md) and the companion wiki page [`wiki/Cross-Engine-Compatibility-and-Checkpoints.md`](wiki/Cross-Engine-Compatibility-and-Checkpoints.md):

- **Python Conversion Engine (`pyproject.toml`, Python 3.10–3.13):**
  - *Enforced CI Baseline:* Runs across an `ubuntu-latest` + `windows-latest` × Python `3.10`–`3.13` matrix verifying `python -m py_compile` across all modules, editable `--no-deps` installation, `python -m pytest -v` (using automatic COM/MAPI stubs when `pywin32` is unavailable), and `mail2mail --help` CLI entry-point smoke checks.
  - *Wave 1–3 Hardening:* Standardize `[tool.ruff]` (`ruff check` + `ruff format --check`) and `[tool.mypy]` (`strict = true`), add deterministic `uv.lock` + `pip-audit` dependency auditing, and expand `hypothesis` property-based tests for MIME, MBOX, Modified UTF-7, and checkpoint parsers.
- **TypeScript Web UI & Server (React 19, Vite 8, Express 5):**
  - *Enforced CI Baseline:* `tsconfig.json` enforces `strict: true`, `noUnusedLocals: true`, `noUnusedParameters: true`, and `noFallthroughCasesInSwitch: true`; CI runs `bun install --frozen-lockfile --ignore-scripts`, `bun audit --audit-level=high`, `tsc --noEmit` (`bun run lint`), `bun run test:ui-logic` (including Host-header and auth checks), and `vite build` (`bun run build`).
  - *Wave 2 Hardening:* Enable `noUncheckedIndexedAccess: true` and `verbatimModuleSyntax: true` in `tsconfig.json`, and adopt **Biome** (or Oxlint + **ESLint** flat config with `typescript-eslint` `recommendedTypeChecked`) to catch floating promises, unsafe `any` flows, and React hook defects.
- **Workflow & Mirror Hygiene:**
  - Pin all GitHub Actions to full 40-character commit SHAs with minimal `permissions: contents: read`, maintain CodeQL (`python`, `javascript-typescript`, `actions`), roll out `zizmor` (`zizmorcore/zizmor-action`), and keep `wiki/*.md` byte-for-byte synced with `mail2mail.wiki`.
