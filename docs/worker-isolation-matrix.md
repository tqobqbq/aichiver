# Worker Isolation Matrix

WebArchiver worker isolation is a local-process and database-role boundary. It
is not an OS/container sandbox.

| Boundary | Current Coverage | Notes |
|---|---|---|
| Process | `WorkerExecutionService.execute_trial_capture()` runs in a subprocess with a timeout; stdout is discarded, stderr is redacted/bounded when read, and the result file is bounded and validated | Parent process kills the process group on timeout where supported; this worker boundary is not automatically used by every trial/API path |
| DB role | Optional trial DB role isolation uses `WEBARCHIVER_TRIAL_DATABASE_URL` | Preflight redacts the URL and can probe schema create/drop permissions; it reports but does not verify `trial_db_role_name` against `current_user` |
| DB schema | Trial work can run inside isolated trial schemas | Trial schema DDL is disposable; production DDL remains review/env-gated |
| Environment | Trial subprocess receives a bounded env allowlist | Secrets outside the allowlist are not forwarded intentionally |
| Filesystem | Generated/site package paths are validated by loader and agent lease rules | This is path discipline, not kernel-level filesystem isolation |
| Network | Capture/network policy can route or block browser subrequests | There is no global outbound network sandbox |
| Outer sandbox provider | `WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER=none` is the only supported value | `container`, `bubblewrap`, and unknown values fail closed; no OS/container backend is hidden behind `none` |
| CPU/time | Worker subprocess and process pool calls use configured timeouts | CPU quotas are timeout-based, not cgroup-based |
| Memory | Worker subprocess applies a configured address-space limit with `RLIMIT_AS` | Enforcement is best-effort and platform-dependent |

## Operator Checks

Use:

```bash
python3 -m webarchiver.main worker-preflight --check-db
```

The report verifies:

- whether trial DB role isolation is enabled
- trial DB URL is configured and redacted in output
- whether a trial DB role name was configured, plus its configured value; this is not compared with the database `current_user`
- PostgreSQL schema create/drop permissions under the configured trial URL when `--check-db` is set

If stronger isolation is required, add an OS/container sandbox as a separate
runtime boundary instead of stretching the current local-process contract.
That future boundary must define filesystem mounts, network egress, resource
quotas, and image/provisioning ownership explicitly before it is enabled.
