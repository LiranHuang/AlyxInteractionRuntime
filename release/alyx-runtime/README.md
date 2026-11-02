# Alyx Runtime release bundle

This directory is the public-release boundary for **Alyx Runtime**. Its planner
validates one inbound platform and one LLM integration against
`capabilities.yaml`, then renders a secret-free plan and environment template
into a caller-provided directory. The bounded instance command can subsequently
validate and run Compose only after the operator completes that external input.

It does not contact providers, log in, install packages, change systemd units,
restart services, or mutate GitHub. It also does not read current AIR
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
| NapCat | Planned | No; dry-run planning only, provision/apply rejected before Docker |

| LLM integration | Persona policy | Status | Production deployment |
| --- | --- | --- | --- |
| OpenClaw | Native persona | Implemented baseline | Yes, through AIR MCP after external platform configuration |
| Codex | Native persona | Experimental | No; Codex app-server must not be used as a production transport |
| DeepSeek harness | Native persona | Implemented | Yes, through AIR MCP after external profile configuration |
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

SnowLuma with OpenClaw or DeepSeek Harness can be provisioned. NapCat plans
remain available through the dry-run planner; instance provisioning and apply
reject NapCat with `selection_not_production_deployable` before Docker. The
PowerShell and Bash wrappers call the same Python owner and create a **new**
external directory containing operator templates; they do not start Docker,
log in, contact a provider, or write credentials.

```powershell
./release/alyx-runtime/provision-air-instance.ps1 --inbound snowluma --llm deepseek_harness --provision-instance-root D:\alyx-alpha --instance-name alyx_alpha --ingress-port 18912 --mcp-port 18911
```

Complete the generated `runtime/` files, then create the instance-owned
`secrets.env` beside `compose.env`. It is the only writable source for
`ALYX_MCP_TOKEN`, `ALYX_SNOWLUMA_WEBHOOK_TOKEN`, and
`ALYX_SNOWLUMA_API_TOKEN`; do not supply these values through the deployment
process environment. Use `scripts/air_instance_secrets.py migrate` for an
existing AIR/SnowLuma installation (with its legacy DSH token environment name
passed through `--mcp-token-env`), `project` to refresh the SnowLuma consumer
projection, and `validate` or `fingerprint` for non-secret verification. The
webhook token authenticates SnowLuma's inbound POST; the API token authenticates
AIR's outbound OneBot calls. Port A
accepts the selected account's SnowLuma events. Port B is the sole model-client
interface. Reply delivery is not a third listener: the AIR container owns a
durable outbound pump that calls the configured SnowLuma API.

## Start a completed instance

After the operator has completed the selected inbound adapter and persistent
instance Secret, one command validates that instance and runs Compose preflight,
build/start, and status checks:

```powershell
./release/alyx-runtime/provision-air-instance.ps1 --inbound snowluma --llm deepseek_harness --apply-instance-root D:\alyx-alpha
```

The Bash wrapper accepts the same arguments. This command never logs in to a
provider, obtains credentials, changes a model platform, or stops an existing AIR
instance. It rejects placeholders, missing configuration, cross-instance
mounts, a bridge identity that differs from the selected adapter account, and
every unimplemented inbound or LLM selection before Docker runs. Each instance
has its own configuration and state volumes; external model platforms only
claim tasks, bind sessions, and complete tasks through that instance's MCP.
`compose.env` also binds the SnowLuma account configuration and DSH profile
configuration by path and DSH instance ID. The same fail-closed preflight runs
before deploy, restart, and status checks; it rejects a SnowLuma token projection
that differs from `secrets.env`, an active DSH binding that does not read that
exact file/key, or any legacy `tokenEnv` on the selected instance.
