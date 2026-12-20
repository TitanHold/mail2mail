# R3: Review of `mail_batch.py`

Scope: `mail_batch.py` (1,886 lines) as of `main` at `0f88882` (9 December 2026). The
questions from the roadmap: resume after a crash, running twice, concurrent runs, and
partial failure. Line numbers below refer to `main` at `0f88882` unless marked "(this
branch)".

Method: read the scheduler (`run_batch`, `_execute_single_job`, `_load_checkpoint`), then
drove `run_batch` with a fake job runner (replacing `_execute_single_job`) to observe the
checkpoint bookkeeping, and ran real batches on `samples/mbox/sample_mailbox.mbox` to
observe what a re-run does to the output. The fake-runner scenarios are now tests in
`tests/test_batch_resume.py`.

## How resume works

`run_batch` keeps one JSON checkpoint (`checkpoint` in the manifest, or `--checkpoint`).
Each job that succeeds is written into `completed_jobs` by id, through
`atomic_write_json` (temp file, fsync, `os.replace`), so a crash never leaves a torn
checkpoint. With `--resume`, jobs whose entry says `succeeded` are reported as
`skipped_completed` and not run. Nothing is recorded when a job starts or fails.

## Summary

| ID | Finding | Severity | Status |
| --- | --- | --- | --- |
| 1 | A job that failed or crashed on a re-run kept its old `succeeded` entry; `--resume` then skipped it | High | Fixed here |
| 2 | Jobs that finished while an interruption drained were never checkpointed | Medium | Fixed here |
| 3 | A run without `--resume`, or with `--only`/`--skip`, erased other jobs' entries | Medium | Fixed here |
| 4 | `--resume` skipped a job even when its source or target had changed in the manifest | Medium | Fixed here |
| 5 | An unreadable checkpoint was silently ignored on `--resume` | Low | Fixed here (warning) |
| 6 | Re-running a job into an existing EML directory or append-mode mbox duplicates messages | High | R3c |
| 7 | Two batch processes on the same checkpoint lose each other's entries; nothing prevents concurrent runs | Medium | Fixed in R3a |
| 8 | Two jobs in one manifest may share a target and run at the same time | Medium | R3b |
| 9 | SIGTERM to the batch does not reach running child jobs; the drain waits up to `timeout_sec` | Medium | R3d (not run) |
| 10 | Partial jobs (exit 3) count as plain successes in the summary, exit code and resume | Low | Fixed in R3e |

## 1. Stale `succeeded` after a failed or crashed re-run (High, fixed)

Without `--resume`, `completed_from_ckpt` started empty (line 892) and the checkpoint was
only written when a job succeeded (lines 1128-1137). If a re-run of a job failed, or the
process was killed while the job was rewriting its target, the file on disk still held the
previous run's `succeeded` entry.

Observed (fake runner): run 1, job `a` succeeds, checkpoint `['a']`; run 2 without
`--resume`, `a` fails, checkpoint still `['a']`; run 3 with `--resume`, `a` is
`skipped_completed`. A target that run 2 left half-written would be trusted.

Fix: the job's entry is removed (and the checkpoint saved) when the job is submitted,
before its target is touched (`_record_job_started`, this branch). Test:
`test_failed_rerun_without_resume_clears_stale_success`.

## 2. Jobs finishing during an interruption were not checkpointed (Medium, fixed)

After Ctrl+C or SIGTERM, the loop stops submitting and waits for in-flight jobs (line
1157 onward). That drain loop counted successes but never called `_save_ckpt_locked`.

Observed (fake runner that requests a stop while job `a` runs): `a` reported `succeeded`,
`b` `interrupted`, no checkpoint file written; `--resume` ran `a` again. With an EML or
append-mode target that duplicates every message (finding 6).

Fix: the drain loop records successes like the main loop (`_record_job_succeeded`, this
branch). Test: `test_job_finishing_during_interrupt_is_checkpointed`.

## 3. Runs without `--resume` erased the checkpoint (Medium, fixed)

Because the checkpoint was only loaded with `--resume` (line 892), any other run that
completed a job rewrote the file with only that run's jobs.

Observed: run 1, `a` and `b` succeed; run 2 `--only b`, checkpoint becomes `['b']`;
run 3 `--resume` runs `a` again.

Fix: the checkpoint is always loaded to preserve entries; it is still only used for
skipping when `--resume` is given. Together with finding 1 the file now means "the last
known good state of each job". Test: `test_only_run_keeps_other_jobs_in_checkpoint`.

## 4. `--resume` ignored manifest edits (Medium, fixed)

Line 974 skipped a job if its id had a `succeeded` entry, regardless of what the job now
converts. The entry recorded `target` but it was never compared.

Observed: run with `a -> out1`; change the manifest to `a -> out2`; `--resume` reports
`a` as `skipped_completed` and `out2` is never produced.

Fix: entries now also record `source`; a job is skipped only if the recorded target (and
source, when recorded) match the current job. Checkpoints written before this change have
no `source` and still resume on target alone. Options (filters, dedup, layout) are still
not compared; changing those and resuming keeps the old output. Tests:
`test_resume_reruns_job_whose_target_changed`,
`test_resume_reruns_job_whose_source_changed`,
`test_resume_accepts_checkpoint_without_source_field`.

## 5. Unreadable checkpoint silently ignored (Low, fixed as a warning)

`_load_checkpoint` (lines 676-686) caught every exception and returned an empty
checkpoint, so `--resume` with a damaged or hand-edited file re-ran every job without a
word. The atomic write makes a torn file unlikely, but not a hand edit or a wrong path.

Fix: a warning naming the file and the parse error goes to stderr; the run still starts
over. Refusing to run would be stricter; left as is to avoid blocking a batch on a file
the user can delete. Test: `test_unreadable_checkpoint_warns`.

## 6. Re-running a job duplicates output (High, R3c)

Not a scheduler bug, but it is what makes findings 1-3 costly. Observed with real batches
on the sample mbox (3 messages), running the same manifest twice without `--resume`:

| Target | After run 1 | After run 2 |
| --- | --- | --- |
| EML directory | 3 files | 6 files (new random suffixes, e.g. `...__6aca5fdd66b4.eml` and `...__aae24917e5c7.eml`) |
| `.mbox` | 3 messages | 3 messages (overwritten) |
| `.mbox` with `append: true` | 3 messages | 6 messages |

The same happens when a job crashes part-way and is resumed: the messages it already wrote
are written again. Making re-runs idempotent belongs in the converters (`mail2eml.py`
naming, `mail2mbox.py --append`), so it is listed as R3c.

Fixed in R3c: both converters skip a message whose exact output is already in the target
(EML: a file with the same bytes in the destination directory; mbox `--append`: an entry with
the same payload). Overwrite-mode mbox was already idempotent. Tests:
`tests/test_idempotent_reruns.py`.

## 7. Concurrent batch runs (Medium, R3a)

There is no lock on the checkpoint, the report or the targets. Each `run_batch` keeps its
own in-memory `completed_jobs` and writes the whole dict, so the last writer wins.

Observed: two `run_batch` calls in parallel threads on one checkpoint, one with
`--only a1,a2` and one with `--only b1`; all three jobs succeeded, the checkpoint holds
`['a1', 'a2']`. Two processes on the same manifest would also convert the same targets at
once. The `pst_lock` (line 750) serialises PST jobs only within one process.

Fixed in R3a: a live run takes an exclusive OS lock on `<checkpoint>.lock`; a second run
on the same checkpoint stops with exit code 2 before reading the checkpoint or starting a
job. Dry runs and runs without a checkpoint take no lock, so two runs with different
checkpoints (or none) can still write the same targets.

## 8. Shared targets within one manifest (Medium, R3b)

`normalize_and_validate_manifest` accepts two jobs with the same target (observed: two
jobs writing `same.mbox` validate cleanly). With `concurrency > 1` and no `depends_on`
between them, both converters write the file at the same time. Several jobs appending to
one mbox is a legitimate use, so the fix is to require a dependency chain between jobs
that share a target rather than to forbid it.

Fixed in R3b: validation now rejects two enabled jobs whose targets resolve to the same
path unless one depends on the other, directly or through other jobs. Disabled jobs are
ignored. Overlapping but different paths (an EML directory and a file inside it) are not
checked.

## 9. Interruption does not reach child jobs (Medium, R3d, read only)

Jobs run through `subprocess.run(..., timeout=timeout_sec)` (lines 739-744). The batch
installs its own SIGINT/SIGTERM handlers and then waits for in-flight jobs. A terminal
Ctrl+C reaches the children through the process group, but a SIGTERM sent to the batch
process (a service manager, `kill`) does not: the children keep converting and the drain
waits for them, up to `timeout_sec` (default 3,600 s) each. A second signal calls
`os._exit(130)` and orphans them. Observed by reading only; not run.

## 10. Partial jobs look like full successes (Low, R3e)

Exit code 3 from a converter (some messages FAILED or DEGRADED, F5) makes the job
`succeeded` with `partial: true` (line 791). The batch summary has no partial count,
`mail2mail batch` exits 0 (lines 1881-1882), and `--resume` never retries the job. This
matches the comment at lines 789-790 and `tests/test_exit_codes.py`, so it is a design choice,
but it means a batch run hides the F5 signal unless the report is read job by job.

Fixed in R3e: the summary has a `partial` count and the text report shows
`Partial=N` and a `SUCCEEDED-PARTIAL` badge. `mail2mail batch` exits 3 when no job failed
but at least one was partial, unless `--allow-partial` is passed; failure (1) and
interruption (130) take precedence. The checkpoint records `partial`, and `--resume` still
skips a partial job (a re-run would repeat the same failures; R3c has since made
idempotent re-runs safe for identical messages) and reports it with `partial: true` and
exit code 3, so a resumed run keeps the signal.

## Not reviewed

ETA prediction (`BatchEtaPredictor`, covered by R5), the `init` and `export` subcommands,
and option-to-CLI mapping in `build_job_command` beyond the resume-related flags.
