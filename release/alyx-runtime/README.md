# Alyx Runtime release bundle

This directory is the public-release boundary for **Alyx Runtime**. Its planner
validates one inbound platform and one LLM integration against
`capabilities.yaml`, then renders a secret-free plan and environment template
into a caller-provided directory. The bounded instance command can subsequently
validate and run Compose only after the operator completes that external input.

It does not contact providers, log in, install packages, change systemd units,
restart services, or mutate GitHub. It also does not read current QQAgent
production configuration.

Each plan renders one secret-free, path-neutral **external runtime root** with
exactly these files:

- `alyx-runtime.runtime-config.yaml`
- `alyx-runtime.bridge.yaml`
- the selected adapter file: `snowluma.yaml` or `napcat.yaml`
- `plugins.yaml`

`ALYX_RUNTIME_ROOT` is the only AIR application-configuration authority. The
operator must complete all four files with instance-local adapter credentials,
identity, explicit ACL policy, plugin manifest and state policy before startup.
The generated files deliberately contain no production account, token, group
scope or state. They are a validated operator template, not proof that a
provider account is configured or that deployment has occurred.

## Capability status

| Inbound | Status | Production deployment |
| --- | --- | --- |
| SnowLuma | Implemented | Yes, with OpenClaw after the external account configuration is completed |
| NapCat | Implemented | Yes, with OpenClaw after the external OneBot configuration is completed |

| LLM integration | Persona policy | Status | Production deployment |
| --- | --- | --- | --- |
| OpenClaw | Native persona | Implemented baseline | Yes, after the production installer slice is implemented |
| Codex | Native persona | Experimental | No; Codex app-server must not be used as a production transport |
| DeepSeek harness | Injected persona | Planned | No |
| WorkBuddy | Native persona | Planned | No |
| Generic API | Injected persona | Planned | No |

An injected-persona adapter must persist the user-selected persona document at
the rendered `ALYX_RUNTIME_PERSONA_PATH` and attach it to every provider
request. Native-persona integrations own that lifecycle themselves, so the
runtime must not inject a second persona.

## Dry-run plan

```bash
python release/alyx-runtime/alyx_release.py \
  --inbound snowluma \
  --llm openclaw \
  --output-root /tmp/alyx-runtime-plan
```

For planning an API-backed path with a custom persona location:

```bash
python release/alyx-runtime/alyx_release.py \
  --inbound napcat \
  --llm generic_api \
  --persona-path state/persona/assistant.md \
  --output-root /tmp/alyx-runtime-plan
```

The second command is a planning artifact, not deployment: the plan records
the required integration work and refuses `--mode deploy` until the selected
capabilities have real adapters and acceptance evidence.

## Provision one external instance

The implemented `snowluma + openclaw` and `napcat + openclaw` pairs can be
provisioned. The
PowerShell and Bash wrappers call the same Python owner and create a **new**
external directory containing operator templates; they do not start Docker,
log in, contact a provider, or write credentials.

```powershell
./release/alyx-runtime/provision-air-instance.ps1 --inbound snowluma --llm openclaw --provision-instance-root D:\alyx-alpha --instance-name alyx_alpha --air-port 18910
```

Complete the generated `runtime/` files, OpenClaw configuration, and
`compose.env` outside Git before following the Docker guide manually.

## Start a completed instance

After the operator has completed the selected inbound adapter and OpenClaw
Gateway configuration, one command validates that instance and runs Compose preflight,
build/start, and status checks:

```powershell
./release/alyx-runtime/provision-air-instance.ps1 --inbound snowluma --llm openclaw --apply-instance-root D:\alyx-alpha
```

The Bash wrapper accepts the same arguments. This command never logs in to a
provider, obtains credentials, changes a Gateway, or stops an existing AIR
instance. It rejects placeholders, missing configuration, cross-instance
mounts, a bridge identity that differs from the selected adapter account, and
every unimplemented inbound or LLM selection before Docker runs. Its worker
session key must remain the configured supported agent's `main` key; per-instance
isolation is provided by the separately operated Gateway/state domain, not by
inventing an incompatible session-key format.
