# Execution Gates & Validation

Single source of truth for compile/test/run checkpoints across implementation phases.

Use this file for:
- phase-by-phase validation commands,
- exit criteria,
- pre-merge quality gates.

Run-once operator setup and the Phase 3 pre-flight live in [operator-setup.md](operator-setup.md).

If another file disagrees on validation gates or commands, this file wins. Session routing and load rules remain owned by [../START-AI.md](../START-AI.md) and [../ai/SKILL.md](../ai/SKILL.md). The 1-page binding-rule index with stable `GR-NN` identifiers lives at [../GROUND-RULES.md](../GROUND-RULES.md); gates below cite the `GR-NN` they enforce.

---

## Operator Setup & Phase 3 Pre-Flight

Run-once machine/repo setup (scope selection, development tools, tracked-source validation, MCP servers) and the Phase 3 pre-flight (shared base-type / package-feed readiness, tooling verification, gate-time amendment protocol) moved to [operator-setup.md](operator-setup.md). Complete those before the Phase 4 build/test gates below run.

---

## Core Loop (Run After Each Scaffolding Sub-Phase)

Run from solution root. Default per-sub-phase loop:

```powershell
dotnet build
dotnet test --filter "TestCategory=Unit"   # or scope to current sub-phase (Endpoint, Integration, etc.)
```

A sub-phase or slice that adds or changes a repository search also runs `dotnet test tests/Test.Integration --filter "TestCategory=Integration"`: its search and paging tests run on the real database in every profile (Inconclusive without a container runtime).

Run `dotnet restore` only when one of the following is true (otherwise skip - it is wasted work):

- `Directory.Packages.props` or any `.csproj` changed since the last restore.
- Phase-boundary transition (Phase 4 -> 5a, 5a -> 5b, etc.).
- Operator forces a clean restore (e.g., feed change, lock-file corruption).

Phase-completion gates and the Pre-Merge Gate still run a full `dotnet restore` - see section Phase Gates and section Pre-Merge Gate.

Gate passes when build and the scoped test command succeed (plus any sub-phase-specific checks listed below).

**Full-solution build flakiness (WASM/browser UI):** when the solution includes a WASM/browser UI project, its build target can lock its output DLL (VBCSCompiler), so a concurrent full-solution `dotnet build` fails intermittently. Prefer building per-project, run one build of a checkout at a time, and add `--disable-build-servers` to every `dotnet` command that builds such a solution, whether listed here or in another checklist, so none leaves a server holding the DLL. `dotnet build-server shutdown` can clear a lock a server already holds, but it stops the servers of every other build on the machine too, so run it only when none is running.

**TDD note:** For Phase 5a/5b, the TDD protocol expects tests to fail (red) before implementation and pass (green) after. The core loop verifies the green state. See [../ai/tdd-protocol.md](../ai/tdd-protocol.md).

---

## Verification Evidence Rule

A gate is only as trustworthy as the evidence behind it. Apply on every phase and sub-phase:

- A gate's `Result`, a `testStatus` value, a `hostGates` value, or a `Completed` entry stays blank (or `not-started`) until the command has actually run in this session.
- Paste observed output - passing/ignored/inconclusive counts, exit code, the resource-Running line - never the output you expect. If you did not run it, it is not green.
- `dotnet test` is not green on a non-zero exit code or any aborted assembly, regardless of individual test results.
- If a command was skipped (out of scope, blocked, deferred), say so explicitly with the reason - do not leave a reader to infer it passed.
- Before changing deterministic application or test code because Test Explorer or another IDE surface reports a failure, reproduce the affected test with a fresh CLI command in the current checkout. If the CLI run passes, treat the IDE result as stale until reproduced. Use bounded repeated CLI runs when ordering or timing is suspected; do not weaken fake-client, provider-selection, or other deterministic coverage from stale IDE evidence.

This guards the most common handoff defect: a `HANDOFF.md` that reports success the session never demonstrated.

---

## Phase Gates

## 4 - Contract Scaffolding

Exit criteria:
- [ ] Solution structure matches `skills/solution-structure.md`
- [ ] Every entity from `.scaffold/resource-implementation.yaml` has: interface, DTO, entity shell, builders
- [ ] All no-op stubs satisfy their interfaces
- [ ] `RegisterServices.cs` wires all no-op stubs
- [ ] `tests/Test.Support/` contains `WebApplicationFactoryBase` (thin adapter over `EfWebApplicationFactoryBase`), `JsonTestOptions`, `TestConstants`, and `Builders/{Entity}Builder` shells; `AspireTestSecrets` exists when using Aspire; unit tests are flat classes (no shared unit-test base)
- [ ] `tests/Test.Endpoints/CustomApiFactory.cs` and (where generated) `tests/Test.E2E/DbApiFactory.cs` inherit/use the shared `WebApplicationFactoryBase` (no duplicated swap-out plumbing); for each generated tier, `tests/Test.Integration/Infrastructure/*ContainerFixture` + `IntegrationTestSetup` (component) and `tests/Test.Aspire/AspireTestHost` + `AspireMeshLifecycle` (mesh) compile
- [ ] `{Entity}DtoBuilder` returns valid DTOs
- [ ] No domain logic in entity shells (only `throw new NotImplementedException`)
- [ ] `<packagePrefix>.*` shared base types are consumed from feed packages or `src/Packages/<packagePrefix>.*` projects per `packageStrategy` - never reimplemented in application/domain/host layers
- [ ] Phase 4 scaffold structure validator passes
- [ ] **Phase 4 test shells pass:** `dotnet test --filter "TestCategory=Unit|TestCategory=Endpoint"` exits 0 (no assemblies abort in `[AssemblyInitialize]`, no shells throw)
- [ ] When 5d is skipped, the code map guard is discovered and passes: `dotnet test --project tests/Test.Architecture`

Commands:

```powershell
dotnet restore
dotnet build
dotnet test --filter "TestCategory=Unit|TestCategory=Endpoint"
```

---

## 5a - Foundation (TDD)

Exit criteria:
- [ ] Domain entities exist with real logic (shells replaced)
- [ ] Transition tests pass for each state-machine entity
- [ ] Repository tests pass: write-side in `Test.Unit`, search and paging against the real database in `Test.Integration`
- [ ] `{Entity}Builder.Build()` activated (returns valid entities)
- [ ] No-op repository stubs replaced with real implementations in `RegisterServices.cs`
- [ ] DbContext files compile with EF configurations

Commands:

```powershell
dotnet build
dotnet test --filter "TestCategory=Unit"
dotnet test tests/Test.Integration --filter "TestCategory=Integration"   # once the migration below exists: repository search and paging on the real database; Inconclusive without a container runtime
dotnet test --filter "TestCategory=LiveAI" # live provider only
```

Scaffold migration (follow the lifecycle recorded in `.scaffold/resource-implementation.yaml`; see [data-persistence-advanced.md](data-persistence-advanced.md) section Migration lifecycle and provider parity):

> **Lifecycle guard (GR-13):** Run the remove/recreate path below only when `migrationLifecycle: unreleased-resettable` is explicit and the affected environments have passed the reset/backup guard. `preserved-append-only`, `/scaffold-adopt`, and `/vertical-slice` flows never remove shared migrations; add an additive migration instead. The command must be repeated for every entry in `databaseProviders` using its provider-specific design-time factory and migration folder.

```powershell
# unreleased-resettable only: remove the current provider baseline
dotnet ef migrations remove --force `
  --project src/Infrastructure/{Project}.Infrastructure.Data `
  --startup-project src/Host/{Host}.Api

# Create a clean baseline
dotnet ef migrations add InitialCreate `
  --project src/Infrastructure/{Project}.Infrastructure.Data `
  --startup-project src/Host/{Host}.Api `
  --context {App}DbContextTrxn
```

After generation, run `dotnet ef migrations has-pending-model-changes` for every configured provider/DbContext. Multi-provider apps must prove each provider from the same model. A single green provider does not pass the gate.

## 5b - App Core + Runtime/Edge (TDD for app/API, tests-after for runtime)

Exit criteria:
- [ ] Service unit tests pass (mock-based, via Moq)
- [ ] Endpoint integration tests pass (via `CustomApiFactory` + `WebApplicationFactory`)
- [ ] `AuthenticationContractTests` pass: a request with no identity gets 401, and the fallback policy requires an authenticated user
- [ ] No-op service stubs replaced with real implementations in `RegisterServices.cs`
- [ ] API endpoint mappings added in `WebApplicationBuilderExtensions.cs`
- [ ] `DbSet<{Entity}>` exists in Trxn + Query DbContexts
- [ ] API host builds cleanly

Commands:

```powershell
dotnet build
dotnet test --filter "TestCategory=Unit|TestCategory=Endpoint"
```

### Runtime / Edge concerns (within 5b, tests-after)

Required:
- host startup path is healthy for enabled runtime concerns,
- Aspire wiring works when enabled,
- infrastructure tests written and passing (health checks, configuration loading, caching).

Runtime/Host checks (enabled features only):

### Aspire AppHost

Preflight (run before first launch - see [../skills/aspire.md](../skills/aspire.md) section Preflight):
- [ ] Docker running (`docker info` succeeds)
- [ ] No stale containers holding required ports (`docker ps`)
- [ ] `dotnet restore` on AppHost succeeds

Gate:
- [ ] `src/Host/Aspire/AppHost/AppHost.csproj` is a `Microsoft.NET.Sdk` project that references `Aspire.Hosting.AppHost` and `Aspire.Hosting.Dotnet` (no `Aspire.AppHost.Sdk`), and `AppHost.cs` registers each host by `.csproj` path
- [ ] Required Aspire CLI env vars are set before terminal `dotnet run`
- [ ] `dotnet build src/Host/Aspire/AppHost` succeeds
- [ ] `dotnet run --project src/Host/Aspire/AppHost` starts resources
- [ ] Dashboard reachable (URL from console output - do not reuse prior session URLs)
- [ ] **All registered resources reach Running with no `Error`/`Critical` log entries from project-owned categories**
- [ ] Health probes return 200 (probe command below - not a visual dashboard read): `/healthz/live` (liveness - only checks tagged `live`), `/healthz/ready` (readiness - host-critical checks tagged `ready`), and `/healthz` (operator aggregate) on every API/host project once that host declares itself ready (Aspire-registered UIs that don't expose health probes count as healthy when their root URL renders without exception). Gate readiness on `/healthz/ready` plus Aspire `WaitForResourceHealthyAsync`, not on a resource merely reaching `Running` - `Running` precedes the host accepting requests. A critical dependency outage must fail readiness while liveness stays healthy.
- [ ] Data-plane spot check: at least one backing store (SQL tables exist, Redis reachable, seed rows present) verified directly - not just via dashboard liveness
- [ ] **Stub-mode external dependencies (`emulator`, `lazy-optional`, `no-op stub`, `deployment-only`) respond without throwing** - live cloud credentials are not required for this gate

Probe command (second terminal, while the AppHost is running). This is the canonical HTTP assert for every gate below that says "returns 200" - a probe that answers non-200, or does not answer, throws:

```powershell
$ErrorActionPreference = 'Stop'
# One entry per API/server host that exposes probes. Read each base URL from THIS session's
# dashboard or console output; never reuse a prior session's port.
$targets = @('https://localhost:<api-port>')
foreach ($target in $targets) {
    foreach ($probe in '/healthz/live', '/healthz/ready', '/healthz') {
        $response = Invoke-WebRequest -Uri "$target$probe" -Method Get -TimeoutSec 30
        if ($response.StatusCode -ne 200) { throw "$target$probe returned HTTP $($response.StatusCode)." }
    }
}
Write-Output "health probes returned 200 for: $($targets -join ', ')"
```

`Invoke-WebRequest` throws on any non-2xx status under `$ErrorActionPreference = 'Stop'`, so the gate fails on its own. Add `-SkipCertificateCheck` (PowerShell 7) only when the ASP.NET development certificate is untrusted on this machine; prefer `dotnet dev-certs https --trust` and do not carry the switch into deployed smoke scripts. Readiness is proven by `/healthz/ready` answering 200, not by a resource reaching `Running`.

### Gateway

- [ ] Gateway build succeeds
- [ ] Gateway can route to API via configured cluster/service discovery

Commands:

```powershell
dotnet build
dotnet test --filter "TestCategory=Unit|TestCategory=Endpoint"
dotnet run --project src/Host/Aspire/AppHost
```

After Aspire verification, write infrastructure tests (health checks, config loading, caching) and re-run `dotnet test --filter "TestCategory=Unit|TestCategory=Endpoint"` to confirm. Do not run an unfiltered `dotnet test` here - service-level integration tests live in `Test.Integration` and are scoped to the Phase 5d quality regression.

## 5c - Optional Hosts (Tests-After)

Run only for enabled hosts.

> **Scaffold vs Complete:** Mark 5c complete only when each enabled host has a validated build AND its host-specific gate result recorded below. Build-only success is recorded as `scaffolded` or `partially-validated`, never `validated` - the handoff must reflect per-host gate status.

> **Why:** A successful compile proves project shape and references only; it does not prove trigger binding, platform toolchains, client generation, or host startup. Therefore build-only evidence cannot satisfy runtime validation for an enabled host.

> **Fan-out (optional):** hosts are the independent leaves of this phase, so 5c is where parallel workers pay off if the harness can spawn subagents. Two or more enabled hosts: see [multi-agent.md](multi-agent.md) section Worked example: Phase 5c with three enabled hosts before starting. Each host still has to clear its own gate below, and the Aspire AppHost registration pass stays serial and orchestrator-owned. Never required - sequential is the default.

Function App:

- [ ] `local.settings.json` contains required runtime keys and trigger bindings
- [ ] Azurite/dev-tunnel/ngrok started if required by triggers

```powershell
func host start --verbose
```

Uno UI:

- [ ] `uno-check` validates workloads
- [ ] Gateway/OpenAPI endpoint reachable for client generation
- [ ] Kiota client generation completes (if used)
- [ ] UI builds one selected Uno target at a time through `TargetFrameworkOverride`
- [ ] Browserwasm wrapper host builds if the Uno app is registered in Aspire

```powershell
uno-check
Remove-Item -Recurse -Force src/UI/{Project}.Uno/bin/Debug/$(LatestStableTfm)-browserwasm, src/UI/{Project}.Uno/obj/Debug/$(LatestStableTfm)-browserwasm -ErrorAction SilentlyContinue
dotnet restore src/UI/{Project}.Uno/{Project}.Uno.csproj -p:BuildAllUnoTargets=true -p:EnableUnoWasm=true
dotnet build src/UI/{Project}.Uno/{Project}.Uno.csproj -p:TargetFrameworkOverride=$(LatestStableTfm)-browserwasm -p:EnableUnoWasm=true --no-restore -m:1
dotnet build src/UI/{Project}.Uno/{Project}.Uno.csproj -p:TargetFrameworkOverride=$(LatestStableTfm)-android --no-restore -m:1
dotnet build src/UI/{Project}.Uno/{Project}.Uno.csproj -p:TargetFrameworkOverride=$(LatestStableTfm)-ios --no-restore -m:1
dotnet build src/Host/{Project}.Uno.WasmHost/{Project}.Uno.WasmHost.csproj
```

Run only the targets selected in `.scaffold/resource-implementation.yaml`. Keep platform builds serial (`-m:1`) to avoid shared `obj/` asset races: the static-web-assets race comes from building one web project twice with different global properties, and AppHost `GlobalPropertiesToRemove` plus the test projects' `AdditionalProperties` yield one instance per project. Measure on the hosted runner before parallelizing (TaskFlow measured no gain). The `BuildAllUnoTargets=true` restore is required when the project defaults to browserwasm; it prevents mobile builds from packaging a browser-only NuGet asset graph.

For Uno WASM, clean both target `bin` and target `obj` before a validation rebuild. If `WasmUI` tests are generated, run one smoke test before marking the UI validated:

```powershell
dotnet test --project tests/Test.PlaywrightUI/Test.PlaywrightUI.csproj --filter TestCategory=WasmUI
```

The `WasmUI` harness is default-on. It starts Aspire in testing mode when Docker is present and classifies `Assert.Inconclusive` versus red by the prerequisite rule ([../skills/testing.md](../skills/testing.md#never-silently-pass-applies-to-every-tier)); `{APP}_WASM_TESTS_ENABLED=false` is its opt-out, and AppHost/resource/browser startup failures are red with diagnostics.

Android target (`$(LatestStableTfm)-android`):
- [ ] Android Studio or SDK command-line tools installed with Platform-Tools, Emulator, one recent platform, and one AVD
- [ ] Android SDK path resolved (see `skills/ui-uno-platforms.md` section Android SDK Discovery)
- [ ] Android restore/build uses `dotnet restore ... -p:BuildAllUnoTargets=true` followed by `dotnet build ... -p:TargetFrameworkOverride=$(LatestStableTfm)-android --no-restore`
- [ ] `project.assets.json` contains `Uno.WinUI.Runtime.Android` for Android targets before runtime debugging starts
- [ ] `<EmbedAssembliesIntoApk>true</EmbedAssembliesIntoApk>`, `<AndroidEnableAssemblyCompression>false</AndroidEnableAssemblyCompression>`, and `.so` uncompressed file extension settings are set if manual ADB/Appium sideloading is used
- [ ] Emulator host networking uses `10.0.2.2` for local backend calls (see `skills/ui-uno-platforms.md` section Emulator Host Networking)
- [ ] MSTest/Appium mobile smoke passes when native Android UI testing is in scope: `powershell -NoProfile -File tests/Test.Mobile/run-mobile-tests.ps1`
- [ ] **Final green rule (mobile in scope):** do not declare green until the visible mobile suite passes on its own with mobile enabled (runner sets `{APP}_MOBILE_TESTS_ENABLED=true`), and then the 5d acceptance command exits 0. Two separate passing runs, in that order. This is the canonical mobile completion gate; other files point here rather than restating it.

> **Starter-library escape hatch:** If the repo currently contains only a single-TFM starter library or shell-contract scaffold instead of a real Uno multi-target app, Phase 5c for Uno must be recorded as **blocked**. `NETSDK1139` on `$(LatestStableTfm)-browserwasm` is expected in that scenario and is evidence that Uno scaffolding is still missing - not an environment glitch. Do not debug/workaround it; record the status as `blocked - Uno multi-target not yet created` and move on.

iOS target (`$(LatestStableTfm)-ios`):
- [ ] Windows compile gate status recorded
- [ ] Simulator/device UI test gate recorded as `blocked - macOS required` unless a Mac host or macOS CI runner is available

Also verify:
- Gateway/OpenAPI endpoint is reachable for client generation
- Kiota client generation completes (if used)
- the selected Uno target runs successfully

Scheduler:

- [ ] Scheduler connection string configured
- [ ] Scheduler operational tables exist (verify schema ownership - see [troubleshooting.md](troubleshooting.md) section Third-Party Operational Store Schema Triage)

```powershell
dotnet run --project src/Host/{Host}.Scheduler
```

> **AppHost/config dependency:** When the scheduler depends on AppHost-provided resources (e.g., connection strings via service discovery), either run it through AppHost or provide equivalent local connection strings (e.g., `ConnectionStrings:{DatabaseName}`) before using direct `dotnet run`. Record which path was validated in the handoff.

Blazor UI (if `includeBlazorUI: true`):

- [ ] Blazor host project builds (`dotnet build src/UI/{Project}.Blazor`)
- [ ] Gateway/OpenAPI endpoint reachable for Refit client generation
- [ ] **Standalone clean start (assert block below):** `dotnet run --project src/UI/{Project}.Blazor` reaches `Application started`, `/healthz` returns 200, the root URL returns 200 with no error lines in the startup log, and at least one entity list page loads (empty or seeded - both valid)
- [ ] **Aspire-registered clean start (when Blazor is added to AppHost):** the Blazor resource reaches Running, dashboard logs are exception-free, and a Refit call from the Blazor host through the Gateway to the API returns data (or a typed empty state) - not a console exception
- [ ] Auth path matches `AuthMode` (scaffold principal or live provider per Phase 5e)

```powershell
dotnet build src/UI/{Project}.Blazor
dotnet run --project src/UI/{Project}.Blazor
```

Standalone clean-start assert (replaces the bare `dotnet run` above when recording the gate result). It starts the host, waits for a real listening URL, and fails on a missing `Application started`, a non-200 probe, or an error in the startup log:

```powershell
$ErrorActionPreference = 'Stop'
$log = Join-Path $env:TEMP 'blazor-start.log'
$err = Join-Path $env:TEMP 'blazor-start.err.log'
$app = Start-Process dotnet -ArgumentList 'run', '--project', 'src/UI/{Project}.Blazor' `
    -RedirectStandardOutput $log -RedirectStandardError $err -PassThru -NoNewWindow
try {
    $base = $null
    foreach ($attempt in 1..30) {
        Start-Sleep -Seconds 2
        if ($app.HasExited) { throw "Blazor host exited with code $($app.ExitCode) before listening. See $log / $err." }
        if (-not (Test-Path $log)) { continue }
        $match = Select-String -Path $log -Pattern 'Now listening on:\s*(\S+)' | Select-Object -First 1
        if ($match) { $base = $match.Matches[0].Groups[1].Value.TrimEnd('/'); break }
    }
    if (-not $base) { throw "Blazor host never printed a listening URL. See $log / $err." }
    if (-not (Select-String -Path $log -Pattern 'Application started' -Quiet)) { throw 'Blazor host never reached "Application started".' }
    foreach ($route in '/healthz', '/') {
        $response = Invoke-WebRequest -Uri "$base$route" -Method Get -TimeoutSec 30
        if ($response.StatusCode -ne 200) { throw "$route returned HTTP $($response.StatusCode)." }
    }
    $errors = Select-String -Path $log, $err -Pattern 'Unhandled exception|An unhandled exception|\bfail:'
    if ($errors) { throw "Blazor startup logs contain $($errors.Count) error line(s). See $log / $err." }
    Write-Output "Blazor standalone clean start passed at $base"
}
finally {
    # cleanup only - the host may already have exited on a failure path above
    if (-not $app.HasExited) { Stop-Process -Id $app.Id -Force }
}
```

The entity-list-page criterion stays a human/browser check: it needs rendered interactive output, which the Playwright gate in Phase 5d proves (`TestCategory=PlaywrightUI`), not an HTTP status.

React UI (if `includeReactUI: true`):

- [ ] React project builds (`npm run build`) and lints (`npm run lint`) from `src/UI/{Project}.React`
- [ ] Vite proxy or runtime config points UI API calls at the Gateway, not the API host directly when Gateway is enabled
- [ ] **Standalone clean start (assert block below):** `npm run dev -- --host 127.0.0.1` serves the app shell, the configured Gateway/API base answers `/healthz/ready`, layout renders, and one API-backed page loads
- [ ] **Aspire-registered clean start:** AppHost includes `Aspire.Hosting.JavaScript`, registers the Vite app, passes `VITE_API_BASE_URL` from the Gateway endpoint (or API endpoint when Gateway is disabled), and the React resource root URL from the Aspire dashboard renders without exception
- [ ] Playwright React project uses an env-driven base URL (for example `{APP}_REACT_BASE_URL`) because Aspire may assign a dynamic Vite port

```powershell
npm ci
npm run lint
npm run build
dotnet build src/Host/Aspire/AppHost
```

Standalone clean-start assert. Run `npm run dev -- --host 127.0.0.1` in one terminal, then this in a second. It proves the dev server serves the app shell and that the base URL the UI is configured with actually answers - the two failures that otherwise surface only as a blank page:

```powershell
$ErrorActionPreference = 'Stop'
$ui = 'http://127.0.0.1:5173'          # port from the Vite banner; Aspire assigns its own
$api = $env:VITE_API_BASE_URL          # same value the UI is built/served with
if (-not $api) { throw 'VITE_API_BASE_URL is not set - the UI has no configured backend base.' }
$root = Invoke-WebRequest -Uri "$ui/" -Method Get -TimeoutSec 30
if ($root.StatusCode -ne 200 -or $root.Content -notmatch '<div id="root"') { throw 'Vite did not serve the app shell.' }
$ready = Invoke-WebRequest -Uri "$api/healthz/ready" -Method Get -TimeoutSec 30
if ($ready.StatusCode -ne 200) { throw "Configured API base $api is not ready (HTTP $($ready.StatusCode))." }
Write-Output "React standalone clean start passed: shell from $ui, backend $api ready"
```

For the Aspire-registered arm, take `$ui` from the React resource's dashboard URL for this session and `$api` from the Gateway (or API) endpoint the AppHost passed as `VITE_API_BASE_URL`. Layout rendering and one API-backed page loading are browser-level claims; the Playwright React project proves them (`TestCategory=PlaywrightUI`), the commands above prove serve and backend reachability.

Uno UI startup (post-build, in addition to the platform-target checks above):

- [ ] Fast headless UI tests pass when UI model/presentation coverage exists: `dotnet test --project tests/Test.UI/Test.UI.csproj --filter "TestCategory=UI|TestCategory=Presentation"`

- [ ] **Standalone clean start:** the selected Uno target (`$(LatestStableTfm)-browserwasm`, `-android` or `-ios`) launches or builds to the available local gate and renders the shell with no WASM load errors / no Android startup crashes / no compile failures
- [ ] **Aspire-registered clean start (when an Uno host is added to AppHost):** AppHost registers the ASP.NET Core WASM wrapper host, not the Uno SDK project; the resource reaches Running and serves its entry point without exception
- [ ] At least one entity list page loads against the Gateway/API (empty or seeded data - both valid), proving the Kiota/Refit client resolves the configured backend URL

A scaffold may declare 5c complete with `[Ignore]` UI tests for unresolved external auth/AI deps, but **not** with a UI host that throws on startup. Final acceptance owner: [final-scaffold-checklist.md](final-scaffold-checklist.md).

Notifications (if `includeNotifications: true`):

- [ ] Notification service interface registered in DI
- [ ] Channel transports declared in `.scaffold/resource-implementation.yaml` have a stub or live implementation per their `externalDependencyMode`
- [ ] Notification triggers (domain events from `notifications:` block) are wired to handlers
- [ ] Notification unit tests pass (`dotnet test --filter "TestCategory=Unit&FullyQualifiedName~Notification"`)

For deployment-only channels (e.g., real Azure Communication Services), record blocker in `HANDOFF.md`; the no-op stub is sufficient for scaffold completion.

## 5d - Quality Gates + Delivery

Unit, service, endpoint, and integration tests already exist from Phases 5a/5b/5c. Phase 5d adds quality gate tests and runs a full regression.

**New tests in this phase:**
- Architecture tests (code map guard and initial index per [context-tooling.md](context-tooling.md); EF.Testing.Architecture layering rules when enabled)
- Load tests (EF.Testing `LoadRunner`, if comprehensive profile)
- Benchmarks (BenchmarkDotNet, if comprehensive profile)
- Mutation tests (Stryker.NET, if comprehensive profile)
- E2E Playwright tests (if comprehensive profile + UI enabled)

**Also in this phase:**
- IaC (deployment definitions per `deployTargets` entry: Bicep for `ContainerApps`, `deploy/compose/` for `DockerCompose`), CI/CD pipeline YAML, Dockerfile, coverage settings

Required profile gate (full regression): every generated tier (by the profile or an explicit flag) passes, per [testing.md](../skills/testing.md#profiles).

Commands:

```powershell
dotnet test --solution .\{SolutionName}.slnx --no-build --max-parallel-test-modules 1
```

This acceptance command is deliberately unfiltered and serial: `Test.Aspire`, `Test.PlaywrightUI` and `WasmUI` share host, container and build surfaces. Required-infrastructure explicit opt-outs and Docker-unavailable preflight may be inconclusive; selected-lane startup/readiness failures remain red with diagnostics. Optional LiveAI follows [../skills/ai-integration.md](../skills/ai-integration.md) section Optional Live-Provider Classification.

Run mutation test prerequisites from repo root when the project exists:

```powershell
dotnet tool restore
dotnet test --project tests/Test.Mutation/Test.Mutation.csproj
```

Then run Stryker from `tests/Test.Mutation`:

```powershell
dotnet tool run dotnet-stryker
```

IaC (if enabled), for each declared deployment target:

```powershell
# ContainerApps (Azure lane)
az bicep build --file infra/main.bicep
# DockerCompose (NonAzure lane): render with the committed templates only
Push-Location deploy/compose
Get-Content .env.example, images.env.example | Set-Content .env
docker compose -f docker-compose.yml config -q
docker compose -f docker-compose.yml -f docker-compose.override.local.yml config -q
Remove-Item .env
Pop-Location
```

Delivery checks:
- [ ] Full test suite passes (regression - not first-time creation for unit/endpoint/integration)
- [ ] Architecture tests include the code map guard and enforce layering rules when enabled
- [ ] The IaC command for each declared deployment target succeeds *(if IaC enabled)*
- [ ] Aspire <-> IaC names/connection strings are aligned
- [ ] Every configured migration provider has a non-destructive pending-model-change/parity check
- [ ] Browser-WASM delivery uses clean published `Release` output and passes the static-host contract in [../skills/ui-uno-platforms.md](../skills/ui-uno-platforms.md) section Published Release artifact and static-host contract
- [ ] CI validates expected artifact presence, correct success/failure retention, green deployment SHA, immutable release identity, readiness order, functional smoke, and no-rebuild rollback metadata

## 5e - Integration (Auth + AI)

### Authentication Finalization (within 5e)

**Scaffold mode is the default.** Authentication finalization is complete when the app builds, tests pass, auth works with the config-driven scaffold principal, and the rows below that apply to the app pass. Which rows apply: [../skills/identity-management.md](../skills/identity-management.md) section Phase 5e by authProvider. Live identity provider setup is supplemental hardening - it does **not** block scaffold completion.

| Mode | Required |
|---|---|
| Scaffold (default) | `AuthMode` toggle present; app boots with the scaffold principal; DI registration, endpoint mapping, and client affordances select the scaffold path; anonymous `GET /auth/mode` on the host clients call reports `Scaffold`; endpoint and presentation tests pass |
| Entra code path (`authProvider` `EntraID` or `EntraExternal`; provider may still be deferred) | Entra handler selected; anonymous `GET /auth/mode` on the host clients call reports `Entra`; clients hide the development email form and expose only the Entra action; mode-matrix tests pass without requiring a live tenant; deterministic PKCE/callback/issuer/endpoint/state/origin/path/popup/token-audience tests pass; Uno browser-WASM includes `ICustomWebUi`, same-origin `login-callback.htm` using the COOP-proof `localStorage` return channel, and a plain browser `HttpClient` factory |
| Live provider (only when intentionally provisioned) | Auth provider configured with real tenant values; registration/roles/consent complete; authenticated endpoint behavior verified against live tokens; the scaffold principal cannot activate; one real interactive sign-in per enabled UI head from the published `Release` build verifies its actual browser/mobile/desktop mechanism |

Commands:

```powershell
dotnet build
dotnet test --filter "TestCategory=Endpoint"
```

If live Entra setup is not yet performed, log registration/roles/consent plus per-head published-Release interactive sign-in in `HANDOFF.md` as deployment-only dependencies and continue. Automated auth bypass or Debug-only sign-in cannot satisfy the live interactive gate.

### AI Integration (within 5e, when `includeAiServices: true`)

**Scaffold mode is the default.** AI integration is complete when AI-backed interfaces compile, resolve from DI, and tests pass with stubs or no-op implementations. Live Foundry/AI Search endpoints are deployment-only dependencies and do not block scaffold completion.

Provider contract: `AiServices:Provider` is the sole activation source and defaults to `None`; raw endpoint, deployment, and connection values only validate the selected provider. AppHost, runtime DI, status, and live-test eligibility use the same resolver. No-op is valid for non-live tests only. `Test.Aspire` checks explicit Azure selection and configuration before AppHost creation. Explicit false run flags are fast opt-outs, not prerequisites for absent optional providers. Classification owner: [../skills/ai-integration.md](../skills/ai-integration.md) section Optional Live-Provider Classification.

| Mode | Required |
|---|---|
| Scaffold (default) | AI service interfaces compile and resolve from DI; absent config sections register as no-op stubs (not throws/missing-registration); AI DI/configuration compiles |
| Live endpoints (only when provisioned) | Search service responds; agent endpoint responds; integration tests pass against live resources |

Commands:

```powershell
dotnet build
dotnet test --filter "TestCategory=Unit"
```

If live AI endpoints are not yet provisioned, log them in `HANDOFF.md` as deployment-only dependencies.

---

## Compiler-Warning Policy

`dotnet build` exits 0 is the gate. **Fix warnings at the source - never hide them.** `NoWarn`, `#pragma warning disable`, analyzer severity downgrades, and `WarningLevel` reductions are suppression, not fixes. Suppression is reserved for warnings whose root cause is outside the repo (SDK-generated code, third-party analyzers) and always requires an `.scaffold/INSTRUCTION-GAPS.md` entry with owner and rationale. `TreatWarningsAsErrors` is **off by default**; teams may opt in via `Directory.Build.props` once the codebase is warning-clean.

Restore-time vulnerability warnings (`NU1901`-`NU1904`) are fixed by version movement, never by `NoWarn` - see section Vulnerability Audit for the transitive-pin pattern.

| Blocks the gate | Does not block |
|---|---|
| `dotnet build` returns nonzero exit code | Warnings from third-party packages |
| A warning suppressed without an entry in `.scaffold/INSTRUCTION-GAPS.md` | SDK-generated code warnings (EF migrations, source generators); documented warnings with owner and target resolution date |
| A vulnerability warning silenced with `NoWarn` | A vulnerable transitive lifted by a commented direct pin (see section Vulnerability Audit) |

---

## Analyzer-Cleanliness Gate

`dotnet build` exit 0 does not prove the generated code is analyzer-clean: default-`info` diagnostics (e.g. `MSTEST0049`) never fail the build and surface only when a file is opened in the IDE. Close that loop at generation time - run an analyzer pass at **info** severity with verify-no-changes:

```powershell
dotnet format analyzers --severity info --verify-no-changes
```

Nonzero exit means the generated code is not actually clean; it just has not been opened in the IDE yet. Fix the code at the source (flow the `TestContext` token per [../skills/testing.md](../skills/testing.md) Cancellation-Token discipline; set the deliberate severity per [../skills/solution-structure.md](../skills/solution-structure.md) `.editorconfig`) - do not lower the severity to make the gate pass. Run this as part of the Phase 5d quality regression and any payload change that touches generated test code, so residual info/suggestion-level analyzer debt is a deliberate, verified decision rather than invisible default-info debt.

The info pass is the only reason for a separate format pass. Under `TreatWarningsAsErrors`, warning-severity analyzer diagnostics already fail the build, so a warn-level `dotnet format` step in CI is redundant: do not add one.

---

## Vulnerability Audit

Run after `dotnet restore`:

```powershell
dotnet list package --vulnerable --include-transitive
```

| Severity | Policy |
|---|---|
| High | Fix (upgrade the direct dependency, or lift the transitive - pattern below) **or** record in `.scaffold/INSTRUCTION-GAPS.md` as a blocked deployment dependency with owner and target resolution date |
| Moderate | Log in `.scaffold/INSTRUCTION-GAPS.md`; tracked, does not block |
| Low | Team discretion |

The audit is mandatory before pre-merge gate and as part of the Phase 5d quality regression. CI workflows must include the audit step (see [../skills/cicd.md](../skills/cicd.md)).

### Vulnerable Transitive Lift (canonical pattern)

When the vulnerable package is transitive and a fixed version exists, promote it to a direct pinned reference at the fixed version - never `NoWarn` the `NU19xx`. Both edits carry a comment so the pin is self-explaining and removable:

```xml
<!-- Directory.Packages.props -->
<!-- Temporary direct pin: lifts a vulnerable transitive (NU1903) above the version its parent
     package resolves. Remove when the parent ships a fixed dependency and the audit is clean. -->
<PackageVersion Include="{VulnerablePackage}" Version="<latest-stable>" />
```

```xml
<!-- {Project}.csproj - every project that pulls the vulnerable transitive -->
<!-- Temporary direct reference lifting a vulnerable transitive - see Directory.Packages.props. -->
<PackageReference Include="{VulnerablePackage}" />
```

Rules:
- The pin is temporary by definition: on every package-update pass, retry removing it and re-run the audit.
- The direct reference goes only into projects whose dependency graph pulls the vulnerable version (`dotnet list package --vulnerable --include-transitive` names them).
- When no fixed version exists anywhere, this pattern cannot apply - use the severity table above (gap entry with owner and target date).

---

## Pre-Merge Gate

Must pass before merge:

```powershell
dotnet restore
dotnet build .\{SolutionName}.slnx -m:1
dotnet test --solution .\{SolutionName}.slnx --no-build --max-parallel-test-modules 1
```

The scaffold branch's PR also needs a manual walk-through of [final-scaffold-checklist.md](final-scaffold-checklist.md), in the Final Scaffold Validation session (a slice PR skips it), covering: solution structure shape, no-op stub coverage, host startup smoke checks, and HANDOFF.md completeness.

If IaC is part of scope, run the IaC commands in section 5d - Quality Gates + Delivery for each declared deployment target.

---

## Failure Handling

Fix-pass budget, mechanical-cascade exception, and the code-generation vs infrastructure split are owned by [OPERATIONS.md](OPERATIONS.md) section Fail-Fast Protocol. Read it before deciding whether a second pass is allowed - the budget is not a flat one pass. This file adds only the gate-side consequences:

- Re-run the exact failing gate command after a fix pass; a different or narrower command does not clear the gate.
- Log the blocker in `HANDOFF.md` (see [HANDOFF.md template](HANDOFF.md)) and continue with non-blocked work.
- Instruction gaps: in a consumer app, append to `.scaffold/INSTRUCTION-GAPS.md`; in this instruction repository, fold the fix directly into the owning instruction file (maintainer skill `/fold-feedback`).
- Pattern reference: [../ai/SKILL.md](../ai/SKILL.md) section Non-Negotiables - pattern index for composition wiring.

---

## Mid-Session Rollback Protocol

See [OPERATIONS.md](OPERATIONS.md) section Mid-Session Rollback Protocol.

---

## Post-Scaffold Smoke Test

In the Final Scaffold Validation session (`currentSubPhase: final-validation`), load [final-scaffold-checklist.md](final-scaffold-checklist.md) and [context-tooling.md](context-tooling.md), run its Required Commands and API Smoke, complete every applicable criterion, and record results in `HANDOFF.md` section Scaffold Acceptance. This file remains the owner for per-sub-phase gates, compiler-warning policy, and vulnerability-audit policy; the final checklist composes them without a second command copy here.
