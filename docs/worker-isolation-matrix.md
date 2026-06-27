# Worker Isolation Matrix

WebArchiver worker isolation is a local-process and database-role boundary. It
is not an OS/container sandbox.

| Boundary | Current Coverage | Notes |
|---|---|---|
| Process | Trial execution can run in a subprocess with timeout and stdout/stderr/result-file size limits | Parent process kills the process group on timeout where supported |
| DB role | Optional trial DB role isolation uses `WEBARCHIVER_TRIAL_DATABASE_URL` | Preflight redacts the URL and can probe schema create/drop permissions |
| DB schema | Trial work can run inside isolated trial schemas | Trial schema DDL is disposable; production DDL remains review/env-gated |
| Environment | Trial subprocess receives a bounded env allowlist | Secrets outside the allowlist are not forwarded intentionally |
| Filesystem | Generated/site package paths are validated by loader and agent lease rules | This is path discipline, not kernel-level filesystem isolation |
| Network | Capture/network policy can route or block browser subrequests | There is no global outbound network sandbox |
| Outer sandbox provider | `WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER=none` is the only supported value | `container`, `bubblewrap`, and unknown values fail closed; no OS/container backend is hidden behind `none` |
| CPU/time | Worker subprocess and process pool calls use configured timeouts | CPU quotas are timeout-based, not cgroup-based |
| Memory | Worker config exposes memory limit values | Memory enforcement is best-effort and platform-dependent |

## Operator Checks

Use:

```bash
python3 -m webarchiver.main worker-preflight --check-db
```

The report verifies:

- trial DB role isolation is enabled when expected
- trial DB URL is configured and redacted in output
- trial DB role name is configured when provided
- PostgreSQL schema create/drop permissions work when `--check-db` is set

If stronger isolation is required, add an OS/container sandbox as a separate
runtime boundary instead of stretching the current local-process contract.
That future boundary must define filesystem mounts, network egress, resource
quotas, and image/provisioning ownership explicitly before it is enabled.
