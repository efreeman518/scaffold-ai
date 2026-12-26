# Contract Scaffolding - Phase 4

## Purpose

Generate the full solution structure, contract surface (interfaces, DTOs, entity shells), test infrastructure, and no-op DI stubs so that `dotnet build` succeeds on the entire solution - including test projects - before any real implementation begins in Phase 5.

This phase produces the compilable skeleton that enables TDD red/green cycles in Phase 5a and 5b.

## Inputs

- `.scaffold/domain-specification.yaml` (from Phase 1)
- `.scaffold/UBIQUITOUS-LANGUAGE.md` (from Phase 1)
- `.scaffold/DESIGN-DECISIONS.md` (from Phase 1)
- `.scaffold/resource-implementation.yaml` (from Phase 2)
- `.scaffold/implementation-plan.md` (from Phase 3)

## Pre-Gate

Before generating projects, verify shared base-type readiness for the configured `packageStrategy` (set in `.scaffold/resource-implementation.yaml`):

```powershell
dotnet restore
```

- If `packageStrategy: feed` or `hybrid` - fix `nuget.config` (and confirm `NUGET_AUTH_TOKEN` is set) before generating code. Do not scaffold local replacements for layers the feed provides.
- If `packageStrategy: local` or `hybrid` - confirm `packagePrefix` is set and every layer in `localPackageLayers` matches an entry in [`../support/ef-packages-reference.md`](../support/ef-packages-reference.md). These will be generated under `src/Packages/<packagePrefix>.<Layer>` as packable projects.

## Loaded Skills

- [solution-structure.md](../skills/solution-structure.md) - canonical folder layout, `.slnx`, dependency direction (and optional `src/Packages/`)
- [package-dependencies.md](../skills/package-dependencies.md) - shared base-type contracts and feed/local rules
- [placeholder-tokens.md](placeholder-tokens.md) - token substitution glossary
- [../support/ef-packages-reference.md](../support/ef-packages-reference.md) - base-type contract surface (do not regenerate into application/domain/host layers)

---

## What to Generate

### 1. Solution Structure

Follow `solution-structure.md` exactly:
- Repo-root `.slnx`, `Directory.Build.props`, `Directory.Packages.props`, `global.json`, and `nuget.config` when the selected package strategy generates it
- Production project folders under `src/`; test project folders under sibling `tests/`
- All `.csproj` files per the canonical layout
- Project references wired per the dependency direction contract
- Test projects per `testingProfile` ([../skills/testing.md](../skills/testing.md#profiles) Profiles) + capability flags (its Capability-Gated Test Tiers table). If 5d is skipped, create the architecture guard per [../support/context-tooling.md](../support/context-tooling.md).

### 2. Contracts (Per Entity)

For each entity defined in `.scaffold/resource-implementation.yaml`:

> **Aggregate classification first (GR-15).** An entity that appears under another entity's `children:` in `domain-specification.yaml` is aggregate-internal: emit at most a read-only service surface for it (`GetAsync` / `SearchAsync`) - no standalone Create/Update/Delete contracts. Writes flow through the owning root's service (`UpdateFromDto` child sync). Independent aggregates get the full surface below. Endpoint-side rule and the read-only-child carve-out: [../templates/endpoint-template.md](../templates/endpoint-template.md), [../support/vertical-slice-checklist.md](../support/vertical-slice-checklist.md).

**Shared wrappers (Application.Models - generated once at Phase 4; every contract below references them):**

```csharp
// Application.Models/DefaultRequest.cs
public record DefaultRequest<T>
{
    public required T Item { get; init; }
}

// Application.Models/DefaultResponse.cs
public record DefaultResponse<T> : IETagVersioned   // EF.Common.Contracts
{
    public DefaultResponse() { }
    public DefaultResponse(T? item) { Item = item; }
    public T? Item { get; init; }  // multi-tenant scaffolds add TenantInfo (see skills/application-layer.md BuildResponse)

    /// <summary>ETag currency: the aggregate version EF.AspNetCore's WithETag() writes as the strong ETag.</summary>
    [JsonIgnore]
    public long? ETagVersion => Item is EntityBaseDto dto ? dto.Version : null;
}
```

The wrapper member is named `Item` - service/endpoint/test templates all consume `.Item`. Do not rename it (e.g. `Data`). A child response whose ETag must be the root aggregate's version adds an `AggregateVersion` that `ETagVersion` prefers.

> **Application style first.** The contract shapes below show the `service` style (the default). For `applicationStyle: cqrs` generate command/query request records + one handler per request instead of `I{Entity}Service`; for `switch` generate both. See [Application Style Branch](#application-style-branch) at the end of this file - it is authoritative for which surface each style emits.

**Interfaces:**
```csharp
// Application.Contracts/Services/I{Entity}Service.cs
public interface I{Entity}Service
{
    Task<Result<DefaultResponse<{Entity}Dto>>> CreateAsync(DefaultRequest<{Entity}Dto> request, CancellationToken ct = default);
    Task<Result<DefaultResponse<{Entity}Dto>>> UpdateAsync(DefaultRequest<{Entity}Dto> request, long? expectedVersion, CancellationToken ct = default);
    Task<Result> DeleteAsync(Guid id, long? expectedVersion, CancellationToken ct = default);
    Task<Result<DefaultResponse<{Entity}Dto>>> GetAsync(Guid id, CancellationToken ct = default);
    Task<Result<PagedResponse<{Entity}Dto>>> SearchAsync(SearchRequest<{Entity}SearchFilter> request, CancellationToken ct = default);
}
```

**Repository contract surface.** Read `repositoryContractStyle` from `.scaffold/resource-implementation.yaml` (default `hybrid`) and classify each entity before emitting repository contracts. An interface earns its place only when it adds logic beyond `RepositoryBase` / `IRepositoryBase` (which already expose generic-method CRUD: `Create<T>`, `Delete<T>`, `GetEntityAsync<T>`, `QueryPageProjectionAsync<T,TProject>`, `SaveChangesAsync`, ...).

- **Generic-coverable** (join entities, append-only logs, simple CRUD): under `hybrid` / `generic-only`, emit **no** per-entity repository interface. The entity resolves the open-generic pair `IRepositoryTrxn<{Entity}, {Entity}Id>` / `IRepositoryQuery<{Entity}, {Entity}Id>` (typed get-by-id + list-by-predicate, plus inherited generic CRUD), registered once as open generics (see step 5).
- **Bespoke** (multi-include aggregate loads, child-collection sync via `UpdateFromDto`, paged/projected `Search`, polymorphic / hierarchy / multi-key queries): emit a per-aggregate contract. Under `hybrid` / `generic-only` it **extends** the generic pair so get/list stay inherited and only the bespoke method is added:

```csharp
// Application.Contracts/Repositories/I{Entity}RepositoryTrxn.cs  (bespoke writes only)
// Application.Contracts/Repositories/I{Entity}RepositoryQuery.cs (bespoke reads only)
public interface I{Entity}RepositoryQuery : IRepositoryQuery<{Entity}, {Entity}Id>   // hybrid / generic-only: extend the generic pair
{
    Task<PagedResponse<{Entity}Dto>> Search{Entities}Async(SearchRequest<{Entity}SearchFilter> request, CancellationToken ct = default);
}
```

A single aggregate may split: a pure-CRUD write side uses `IRepositoryTrxn<{Entity}, {Entity}Id>` while a search-bearing read side keeps a bespoke `I{Entity}RepositoryQuery`. Under `per-entity` (legacy), emit `I{Entity}RepositoryTrxn` / `I{Entity}RepositoryQuery : IRepositoryBase` for **every** entity. For `applicationStyle: cqrs`, prefer query objects / specifications under `Features/{Entity}` over adding repository query methods. The generic pair, its closed-over-context subclass, and the open-generic registration are in [../templates/repository-template.md](../templates/repository-template.md).

Derive interface signatures from the entity's properties, relationships, and operations in `.scaffold/resource-implementation.yaml`. Use shared base types from `<packagePrefix>.*` (`IRepositoryBase`, `IRepositoryTrxn<TEntity, TId>`, `IRepositoryQuery<TEntity, TId>`, `SearchRequest<T>`, `PagedResponse<T>`, etc.) - sourced from `customNugetFeeds` packages or `src/Packages/<packagePrefix>.*` projects per `packageStrategy`.

**DTOs:**
```csharp
// Application.Models/{Entity}Dto.cs
public class {Entity}Dto : IEntityBaseDto
{
    public Guid? Id { get; set; }
    // properties from resource-implementation.yaml
}

// Application.Models/{Entity}SearchFilter.cs
public class {Entity}SearchFilter
{
    public string? SearchTerm { get; set; }
    // filter-specific properties
}
```

**Enums:**
```csharp
// Domain.Shared/Enums/{Entity}Flags.cs (if defined)
```

### Integration Events

When externally published. Externally published event records belong in `Application.Contracts.Events`, not `Domain`. Generate one record per event the entity will publish across process boundaries:

```csharp
// Application.Contracts.Events/{Entity}CreatedIntegrationEvent.cs
public record {Entity}CreatedIntegrationEvent(Guid Id, Guid TenantId, /* fields safe to publish */);
```

Domain-only events (raised inside aggregates, handled in-process before integration mapping) stay in `Domain`. Do not publish `Domain` namespace events directly over transport - see [../skills/messaging.md](../skills/messaging.md) section Event Boundary Rule.

### 3. Entity Shells

Generate entity classes with the correct shape but no domain logic:

```csharp
// Domain.Model/{Entity}/{Entity}.cs
public class {Entity} : EntityBase<{Entity}Id>, ITenantEntity<TenantId>
{
    // Properties (from resource-implementation.yaml)
    public TenantId TenantId { get; init; }
    public string Name { get; private set; } = null!;
    // ... all properties

    // SHELL: Phase 5a will implement domain logic
    private {Entity}() { }

    public static DomainResult<{Entity}> Create(Guid tenantId, string name)
        => throw new NotImplementedException("Shell - implement in Phase 5a");

    public DomainResult<{Entity}> Update(string? name = null)
        => throw new NotImplementedException("Shell - implement in Phase 5a");
}
```

**Shell rules:**
- Include all properties with correct types and access modifiers
- Include private parameterless constructor (EF requirement)
- Factory `Create()` and mutation `Update()` methods throw `NotImplementedException`
- Add comment `// SHELL: Phase 5a will implement domain logic` at top of class
- Child entity shells follow the same pattern
- Do NOT implement domain rules, validation, or business logic

### 4. Test Infrastructure

**Test.Support:**
- `TestConstants.cs` - `DefaultTenantId`, `SystemUserId`
- `JsonTestOptions.cs` - shared `JsonSerializerOptions` mirroring the API host's `ConfigureHttpJsonOptions` (case-insensitive + `JsonStringEnumConverter`). Required so endpoint / E2E tests deserialize string enums consistently. See [test-templates-endpoint.md](../templates/test-templates-endpoint.md) section Shared JSON Options.
- `WebApplicationFactoryBase.cs` - thin app adapter deriving `EF.IntegrationTesting.AspNetCore.EfWebApplicationFactoryBase<TProgram, TTrxnContext, TQueryContext>` (the package owns the pooled-EF + interceptor + scoped-factory swap-out). Constrained to `DbContextBase<string, Guid?>` (the EF.Packages canonical audit/tenant shape). Both `tests/Test.Endpoints/CustomApiFactory` and `tests/Test.E2E/DbApiFactory` derive from it - see [test-templates-endpoint.md](../templates/test-templates-endpoint.md) section Shared WebApplicationFactoryBase for the adapter shape.

> **`LocalSqlSettings.cs` belongs to the AppHost, not `Test.Support`.** Generate it at `src/Host/Aspire/AppHost/LocalSqlSettings.cs`. It exposes one `SharedSaPassword` constant that the AppHost passes as the default for the lane's database password parameter (`postgres-password` by default, `sql-password` on the `Azure` lane), and `tests/Test.Aspire` imports the same symbol to set that `Parameters:*` value on its test host. The AppHost produces the parameter, so it owns the constant. Placing it in `Test.Support` would force the AppHost to reference a test project, inverting the dependency direction and breaking the build. `Test.Endpoints`, `Test.E2E`, and `Test.Integration` do not use it - they run their own in-memory or Testcontainers stores, not the AppHost SQL container.

**Test Data Builders (per entity):**
```csharp
// tests/Test.Support/Builders/{Entity}Builder.cs
public class {Entity}Builder
{
    private Guid _tenantId = TestConstants.DefaultTenantId;
    private string _name = "Test {Entity}";

    public {Entity}Builder WithTenantId(Guid tenantId) { _tenantId = tenantId; return this; }
    public {Entity}Builder WithName(string name) { _name = name; return this; }

    // SHELL: Returns null! until Phase 5a activates entity.Create()
    public {Entity} Build() => null!;
}
```

```csharp
// tests/Test.Support/Builders/{Entity}DtoBuilder.cs - fully functional
public class {Entity}DtoBuilder
{
    private Guid _id = Guid.NewGuid();
    private string _name = "Test {Entity}";

    public {Entity}DtoBuilder WithId(Guid id) { _id = id; return this; }
    public {Entity}DtoBuilder WithName(string name) { _name = name; return this; }

    public {Entity}Dto Build() => new() { Id = _id, Name = _name };
}
```

**WebApplicationFactory plumbing (generated in Phase 4, consumed by `Test.Endpoints` and `Test.E2E`):**

The shared base is the **single source of truth** for swapping the production DbContext + interceptors + pooled factories with a test-mode store. Both `Test.Endpoints` (in-memory) and `Test.E2E` (Testcontainers database) derive thin specializations. Phase 4 generates the base and the factory of each generated tier so the solution builds end-to-end before Phase 5 begins.

- `tests/Test.Support/WebApplicationFactoryBase.cs` - thin adapter over the package base `EfWebApplicationFactoryBase` (EF.IntegrationTesting), which owns descriptor removal, reflection-based context creation (bypasses `required` member enforcement), and startup-task suppression. The package's descriptor removal no-ops when a descriptor is absent: at Phase 4 the API host registers no DbContext yet, so the adapter compiles and passes through; the swap takes effect in 5b when pooled contexts + interceptors are registered. Adapter shape: [test-templates-endpoint.md](../templates/test-templates-endpoint.md) section Shared WebApplicationFactoryBase.
- `tests/Test.Endpoints/CustomApiFactory.cs` - derived factory using in-memory options, with the lane pinned and each external data plane inert and replaced by a no-op. Shape: `CustomApiFactory` in [test-templates-endpoint.md](../templates/test-templates-endpoint.md).
- `tests/Test.Support/Hosting/TestDatabaseContainer.cs` (+ `TestHostingLane`) - one database container for the resolved lane (`NonAzure` PostgreSQL unless `{APP}_LANE=Azure`), isolated empty databases, and context options through the central provider helper. Shape: [test-templates-integration.md](../templates/test-templates-integration.md) section Fixture model. Lane rule: [testing.md](../skills/testing.md) section Lane switch.
- `tests/Test.E2E/DbApiFactory.cs` + `E2EAssemblyHooks.cs` (when `Test.E2E` is generated) - derived factory on `TestDatabaseContainer`, with static `StartContainerAsync` / `StopContainerAsync` lifecycle helpers (stopped once from `[AssemblyCleanup]`). Full file shape: [test-templates-e2e.md](../templates/test-templates-e2e.md) section DbApiFactory.
- `tests/Test.Integration/Infrastructure/DbContainerFixture.cs` (when generated) + one fixture per other selected store (`RedisContainerFixture.cs`, `RabbitMqBrokerFixture.cs`, `SeaweedFsContainerFixture.cs`; `AzuriteContainerFixture.cs` on the `Azure` arm) - standalone per-store Testcontainers fixtures for the **component** tier; `DbContainerFixture` builds `{App}DbContextTrxn` / `{App}DbContextQuery` against its own container. No Aspire. Full file shapes: [test-templates-integration.md](../templates/test-templates-integration.md).
- `tests/Test.Integration/Infrastructure/IntegrationTestSetup.cs` (when generated) - `[AssemblyInitialize]` starts the resolved lane's store fixtures in parallel (each capturing `StartupError`); `[AssemblyCleanup]` disposes them.
- `tests/Test.Aspire/AspireTestHost.cs` (when generated) - lazy assembly-scoped fixture that starts the full Aspire AppHost graph (API, hosts, database, broker, and storage for the resolved lane) via `EnsureStartedAsync`, plus `tests/Test.Aspire/AspireMeshLifecycle.cs` (`[AssemblyCleanup]`). Full file shapes: [test-templates-aspire.md](../templates/test-templates-aspire.md).
- `tests/Test.Mobile/run-mobile-tests.ps1` - generated when `Test.Mobile` exists; owns Android restore/build, emulator/Appium readiness, `{APP}_MOBILE_TESTS_ENABLED=true`, `dotnet test`, and TRX output. Explicit runner lane fails fast on broken mobile prerequisites.
- `EndpointTestBase` (optional) - HTTP client helper used by endpoint test classes.

**Empty test project shells:**
- `tests/Test.Unit/` - project file with MSTest + Moq references for pure domain/application tests, no test classes yet (Phase 5a adds them)
- `tests/Test.UI/` - generated only when UI model/presentation coverage exists; references `{Project}.Uno.Core` and `{Project}.Uno.Presentation`, never `{Project}.Uno`; Phase 5c adds headless UI services, theme/catalog logic, presentation model, and MVUX state/feed tests
- `tests/Test.Integration/` (component, when generated) - project file with MSTest + `EF.IntegrationTesting` (both database container fixtures) + the lane's other store packages (default `NonAzure`: `Testcontainers`, `Testcontainers.RabbitMq`, `RabbitMQ.Client`; `Azure` arm: `Testcontainers.Azurite` + `Azure.Data.Tables`); references `Test.Support` and the Application/Infrastructure projects the tests use - **no `AppHost`, no `Aspire.Hosting.Testing`**. Contains the `Infrastructure/*ContainerFixture` + `IntegrationTestSetup` shells from above. Phase 5a populates `{Entity}RepositoryIntegrationTests`; Phase 5b populates `DomainEventPipelineTests`, `RelationalAuditLogRepositoryTests`, `RabbitMqTransportTests`. See [test-templates-integration.md](../templates/test-templates-integration.md) and, for the Phase 5b classes, [test-templates-integration-pipeline.md](../templates/test-templates-integration-pipeline.md).
- `tests/Test.Aspire/` (mesh, when generated) - project file with MSTest + `Aspire.Hosting.Testing` + `EF.IntegrationTesting` (`Azure` arm adds `Aspire.Hosting.Azure.Storage` + `Azure.Data.Tables` + `Azure.Messaging.ServiceBus`); references `AppHost`, the API host, `Test.Support`, and the Application contracts/models the HTTP payloads need. Contains the `AspireTestHost` + `AspireMeshLifecycle` shells. Phase 5b populates `OutboxMeshTests` (`ApiAuditPipelineTests`, `FunctionAuditPipelineTests` on the `Azure` arm). See [test-templates-aspire.md](../templates/test-templates-aspire.md).
- `tests/Test.Endpoints/` - project file with MSTest + `Microsoft.AspNetCore.Mvc.Testing`, derived `CustomApiFactory`, no test classes yet (Phase 5b adds endpoint contract tests via WAF)
- `tests/Test.E2E/` (when generated) - project file with MSTest + `Microsoft.AspNetCore.Mvc.Testing` + `EF.IntegrationTesting`, derived `DbApiFactory`, no test classes yet (Phase 5b adds multi-endpoint workflow tests against the lane's database - see [test-templates-e2e.md](../templates/test-templates-e2e.md))
- `tests/Test.Mutation/` - comprehensive profile project file with MSTest, references to focused target projects, and `stryker-config.json`; no test classes yet (Phase 5d adds focused mutation samples via Stryker.NET - see [test-templates-quality.md](../templates/test-templates-quality.md))

### 5. No-Op DI Stubs

For every interface, generate a no-op implementation. The example below is the `service`-style stub; for `applicationStyle: cqrs` the stubbed surface is the request handlers (one per command/query), and for `switch` it is both - see [Application Style Branch](#application-style-branch).

```csharp
// Infrastructure/{Project}.Infrastructure.Stubs/NoOp{Entity}Service.cs
public class NoOp{Entity}Service : I{Entity}Service
{
    public Task<Result<DefaultResponse<{Entity}Dto>>> CreateAsync(DefaultRequest<{Entity}Dto> request, CancellationToken ct = default)
        => Task.FromResult(Result<DefaultResponse<{Entity}Dto>>.Success(new DefaultResponse<{Entity}Dto>()));

    // ... all interface methods with safe default returns
}
```

For `cqrs` / `switch`, the equivalent stub satisfies the handler contract instead of the service contract - one per request, same safe-default shapes:

```csharp
// Infrastructure/{Project}.Infrastructure.Stubs/NoOp{Entity}CreateHandler.cs
public class NoOp{Entity}CreateHandler : IRequestHandler<Create{Entity}Command, Result<DefaultResponse<{Entity}Dto>>>
{
    public Task<Result<DefaultResponse<{Entity}Dto>>> HandleAsync(Create{Entity}Command request, CancellationToken ct = default)
        => Task.FromResult(Result<DefaultResponse<{Entity}Dto>>.Success(new DefaultResponse<{Entity}Dto>()));
}
```

**No-Op method bodies must return safe defaults - never `throw new NotImplementedException()`.** Canonical stub shapes, the safe-default table, the never-throw rule and its narrow exception, and the three required `// TODO: [CONFIGURE]` placement points: [../templates/no-op-stub-template.md](../templates/no-op-stub-template.md).

Register in `RegisterServices.cs`:
```csharp
// Bootstrapper/RegisterServices.cs
// hybrid / generic-only: register the generic pair ONCE as open generics via the closed-over-context
// subclass - serves every generic-coverable entity. The generic impl is a real package type (not a
// stub), so it needs no No-Op even at Phase 4 (it runs against the Phase-4 DbContext shells).
services.AddScoped(typeof(IRepositoryTrxn<,>), typeof({App}RepositoryTrxn<,>));
services.AddScoped(typeof(IRepositoryQuery<,>), typeof({App}RepositoryQuery<,>));

// No-op stubs for BESPOKE repositories only (replaced with real impls in Phase 5a) + per-entity
// service stubs (replaced in Phase 5b). Under per-entity style, emit repo stubs for every entity.
services.AddScoped<I{Entity}RepositoryTrxn, NoOp{Entity}RepositoryTrxn>();
services.AddScoped<I{Entity}RepositoryQuery, NoOp{Entity}RepositoryQuery>();
services.AddScoped<I{Entity}Service, NoOp{Entity}Service>();
```

### 6. DbContext Shells

```csharp
// Infrastructure.Data/{App}DbContextBase.cs
public abstract class {App}DbContextBase(DbContextOptions options) : DbContextBase<string, Guid?>(options)
{
    public DbSet<{Entity}> {Entities} { get; set; } = null!;
    // ... per entity
    // SHELL: OnModelCreating with empty configuration (Phase 5a adds EF configs)
}

// Infrastructure.Data/{App}DbContextTrxn.cs
public class {App}DbContextTrxn(DbContextOptions<{App}DbContextTrxn> options) : {App}DbContextBase(options);

// Infrastructure.Data/{App}DbContextQuery.cs
public class {App}DbContextQuery(DbContextOptions<{App}DbContextQuery> options) : {App}DbContextBase(options)
{
    // read-only context configuration (Phase 5a finalizes)
}
```

Use the auto-property form with the `null!` initializer, never the expression body `=> Set<{Entity}>()` - that returns a new `DbSet` on every access and defeats EF's internal caching. `{Entities}` is the English plural of the entity name (`Category` -> `Categories`), not `{Entity}` plus `s`. Canonical rule and the one documented exception: [data-layer-wiring.md](../patterns/data-layer-wiring.md) section DbSet Declarations.

Trxn and Query are siblings over the shared `{App}DbContextBase`; the entity model lives once in the base, derived contexts only choose tracking and connection behavior (see [data-layer-wiring.md](../patterns/data-layer-wiring.md) section DbContext OnModelCreating Order).

---

## Entity Ordering

Generate entities in dependency order: parent entities first, then children. Use the relationship graph from `.scaffold/resource-implementation.yaml` to determine ordering. An entity with no parent dependencies is generated first.

---

## Gate

```powershell
dotnet restore
dotnet build
dotnet test --filter "TestCategory=Unit|TestCategory=Endpoint"
```

When 5d is skipped, also run `dotnet test tests/Test.Architecture` and verify the code map guard is discovered and passes.

The entire solution - including all test projects - must compile successfully. `dotnet restore` must succeed against the configured private feed (with `NUGET_AUTH_TOKEN` set). At Phase 4, tests other than the code map guard are trivially-passing shells emitted alongside the contract - they must all pass (no project should fail to discover tests, fail to assembly-init, or leave the runner red). Populate external-infrastructure tests (`Integration`, `E2E`, Aspire) only when their dependency contract is wired; do not generate ignored or broadly inconclusive placeholders.

Developer reviews the scaffolded shape against the verification checklist below.

---

## Post-Gate

1. Git checkpoint (commit the contract scaffold).
2. Update `HANDOFF.md`:
   - `currentPhase: "5"`
   - `currentSubPhase: "5a"`
   - `contractsScaffolded: true`
   - Record the entity ordering used and any deviations from `.scaffold/resource-implementation.yaml`.
3. Close session.

---

## What NOT to Generate

- **No domain logic** - entity `Create()`/`Update()` methods are shells
- **No EF configurations** - `OnModelCreating` is empty (Phase 5a)
- **No repository implementations** - only interfaces + no-op stubs (Phase 5a)
- **No service implementations** - only interfaces + no-op stubs (Phase 5b)
- **No API endpoints** - endpoint classes are Phase 5b
- **No mapper implementations** - mappers are Phase 5b
- **No test methods except the code map guard when 5d is skipped (create its initial index at the same time)** - Phase 5a/5b write implementation tests

---

## Verification

- [ ] `.slnx` exists and includes all projects
- [ ] `dotnet build` succeeds from solution root
- [ ] Every entity from `.scaffold/resource-implementation.yaml` has: DTO, entity shell, builders, and a repository contract per `repositoryContractStyle` - generic-coverable entities resolve the open-generic `IRepositoryTrxn<TEntity, TId>` / `IRepositoryQuery<TEntity, TId>` (no per-entity interface); bespoke entities have a per-aggregate contract that extends the generic pair (`per-entity` style emits both interfaces for every entity)
- [ ] All no-op stubs satisfy their interfaces (no abstract/unimplemented methods)
- [ ] `tests/Test.Support/` contains `WebApplicationFactoryBase` (thin adapter over `EfWebApplicationFactoryBase`), `JsonTestOptions`, `TestConstants`, and `Builders/{Entity}Builder` shells; `LocalSqlSettings` lives in the AppHost project; unit tests are flat classes (no shared unit-test base)
- [ ] `tests/Test.Endpoints/CustomApiFactory.cs` and (where generated) `tests/Test.E2E/DbApiFactory.cs` derive from `WebApplicationFactoryBase<Program, {App}DbContextTrxn, {App}DbContextQuery>` (do not duplicate the swap-out logic)
- [ ] `tests/Test.Support/Hosting/TestDatabaseContainer.cs`, `tests/Test.Integration/Infrastructure/DbContainerFixture.cs` + the lane's other store fixtures + `IntegrationTestSetup.cs` (component) and `tests/Test.Aspire/AspireTestHost.cs` + `AspireMeshLifecycle.cs` (mesh) exist for each generated tier (even when no tests reference them yet - Phase 5 fills them)
- [ ] Test data `{Entity}DtoBuilder` returns valid DTOs
- [ ] `RegisterServices.cs` wires all no-op stubs
- [ ] No domain logic in entity shells (only `throw new NotImplementedException`)
- [ ] No local reimplementation of `<packagePrefix>.*` shared base types into application/domain/host layers (they live in feed packages or `src/Packages/<packagePrefix>.*` only)
- [ ] `dotnet restore` exits 0. For `feed`/`hybrid`: `NUGET_AUTH_TOKEN` is set and all feed-supplied `<packagePrefix>.*` packages resolve. For `local`/`hybrid`: every layer in `localPackageLayers` exists as a project under `src/Packages/<packagePrefix>.<Layer>` and is referenced via `<ProjectReference>`
- [ ] `dotnet test --filter "TestCategory=Unit|TestCategory=Endpoint"` exits 0 (Phase 4 shells must pass - no red, no aborted assemblies)
- [ ] When 5d is skipped, `dotnet test tests/Test.Architecture` discovers the code map guard and it passes
- [ ] Aspire AppHost starts cleanly: `dotnet run --project src/Host/Aspire/AppHost` reaches `Application started` for every registered resource with no exceptions in the dashboard, and both `/healthz/live` and `/healthz/ready` return 200 on every API/server host that exposes probes. UI resources without probes pass when their root URL renders without exception. Stub-mode external deps (`emulator`, `lazy-optional`, `no-op stub`, `deployment-only`) are acceptable; live cloud auth is not required.
- [ ] Developer reviews the scaffolded shape against the items above
- [ ] Token placeholders follow [placeholder-tokens.md](placeholder-tokens.md)

### Application Style Branch

Read `applicationStyle` from `.scaffold/resource-implementation.yaml` before generating Phase 4 contracts. Default is `service`.

- `service`: generate `I{Entity}Service`, service implementation stubs, and service endpoint templates.
- `cqrs`: generate command/query request records, one handler per request, `AddDecoratedRequestHandler<TRequest,TResponse,THandler>()`, CQRS endpoint templates, and custom validation decorators. Keep repository contracts shared; do not add CQRS-specific repositories unless they add domain value.
- `switch`: generate both service and CQRS endpoint templates plus `ApplicationStyle` / `ApplicationStyleResolver`; route mapping selects one endpoint set through `Application:Style` or `<APP>_APPLICATION_STYLE`.
