# Snowflake validation run

The validation workflow makes exactly one Snowflake connection attempt. It does not retry a failed login or 2FA prompt.

1. Use the existing ignored `snowflake_config.json` file (or copy `snowflake_config.example.json` to that name).
2. For the approved username/password connection, use `"authenticator": "snowflake"` and keep the password only in this ignored local file. Snowflake will send the Duo approval challenge during login. Do not paste credentials into a notebook, source file, or chat.
3. From PowerShell in this folder, run:

```powershell
.\run_v2_validation.ps1
```

The script executes the validation notebook, freezes the extracted source tables under `frozen_snapshots\validation-current`, and writes audit outputs under `outputs\validation-current`. If login or 2FA fails, the command exits and leaves the error visible; it does not loop.

The first real run may remain blocked on V1-relative acceptance and the V1 parity gate. After an authorized owner supplies expected V1 metrics produced from that exact frozen snapshot, save them as `v1_expected_metrics.local.json` (including the exact manifest `snapshot_hash`; required keys are shown in `v1_expected_metrics.example.json`) and rerun without Snowflake:

```powershell
.\run_v2_validation.ps1 -InputMode SNAPSHOT -V1ExpectedMetricsPath .\v1_expected_metrics.local.json
```

To validate an already frozen snapshot without Snowflake or 2FA:

```powershell
.\run_v2_validation.ps1 -InputMode SNAPSHOT
```

For a test-only synthetic run:

```powershell
.\run_v2_validation.ps1 -InputMode SYNTHETIC
```

Environment variables with names such as `SNOWFLAKE_USER` and `SNOWFLAKE_ACCOUNT` override matching JSON fields. Do not paste credentials into either notebook, source code, shell history, or the example file.
