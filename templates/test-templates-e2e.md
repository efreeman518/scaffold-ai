# Test Templates - E2E Workflow (Phase 5b, tests-after)

| | |
|---|---|
| **Generates** | `tests/Test.E2E/DbApiFactory.cs`, `tests/Test.E2E/E2EAssemblyHooks.cs`, `tests/Test.E2E/{Entity}WorkflowTests.cs`; consumes `TestDatabaseContainer` from `tests/Test.Support/Hosting`, `DockerRuntimePreflight` (EF.Testing) and `ContainerFixture<T>` (EF.IntegrationTesting) |
| **Requires** | [test-templates-endpoint](test-templates-endpoint.md) (for the shared `WebApplicationFactoryBase`), [../skills/testing.md](../skills/testing.md) section Lane switch, `TestHostingLane` and `TestDatabaseContainer` as [test-templates-integration](test-templates-integration.md) generates them, a real database via Testcontainers |
| **Phase** | Generated in Phase 4 (factory shell) and filled in during Phase 5b once services + endpoints are green |
| **Protocol** | Tests-after. Unit + Endpoint tests in `Test.Endpoints` already pin per-endpoint behavior; E2E validates multi-endpoint **workflows** against the real database - paging plans, FK constraints, projection translation, owned-type round-trip, and child-aggregate lifecycles. |

## Why E2E exists separately

| Tier | Backing store | What only this tier catches |
|---|---|---|
| `Test.Endpoints` (InMemory) | EF InMemory provider | Per-endpoint contract: status code, response shape, validation. **Misses:** projection plans, shadow properties, FK constraints, owned-type column flattening, raw SQL paging behavior. |
| `Test.E2E` (Testcontainers) | The lane's real database (PostgreSQL by default) | Multi-endpoint workflows (create -> search -> update -> delete), paginated search across distinct pages, projection round-trip, child-aggregate FK behavior. |

Mesh and component tiers: [../skills/testing.md](../skills/testing.md) section Harness Tiers (Critical). Rule of thumb: if the workflow spans **two or more endpoints** and the assertion depends on **real EF translation** (paging, projection, owned types, FK behavior), it belongs in `Test.E2E`. Single-endpoint contract checks belong in `Test.Endpoints`.

---

## DbApiFactory

### File: `tests/Test.E2E/DbApiFactory.cs`

The database is a real Testcontainer on the resolved lane; every other external data plane gets an inert endpoint and a no-op replacement. The default lane also starts a Redis container so the cache, the rate limiter and the Data Protection key ring share one real connection, as in production.

```csharp
using EF.IntegrationTesting.Testcontainers;
using EF.Testing.Processes;
using Microsoft.AspNetCore.Hosting;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.DependencyInjection.Extensions;
using {Project}.Hosting;
using {Project}.Infrastructure.Data;
using Test.Support;
using Test.Support.Hosting;
using Testcontainers.Redis;

namespace Test.E2E;

/// <summary>
/// Real-database WebApplicationFactory on the lane's provider (PostgreSQL unless {APP}_LANE=Azure).
/// Exercises HTTP -> endpoint -> application -> EF -> database for multi-endpoint workflows.
/// </summary>
public sealed class DbApiFactory : WebApplicationFactoryBase<Program, {App}DbContextTrxn, {App}DbContextQuery>
{
    private static readonly HostingLaneSettings Lane = TestHostingLane.Current;
    private static readonly TestDatabaseContainer Db = new(TestHostingLane.DatabaseProvider);
    private static readonly ContainerFixture<RedisContainer>? Redis = Lane.IsNonAzure
        ? new(() => new RedisBuilder(ContainerImages.Redis).Build())
        : null;
    private static readonly SemaphoreSlim Gate = new(1, 1);

    public static string? DockerUnavailableReason { get; private set; }
    public static Exception? StartupError { get; private set; }

    /// <summary>Idempotent: every workflow class calls it; the first call starts the shared containers.</summary>
    public static async Task StartContainerAsync(CancellationToken ct)
    {
        await Gate.WaitAsync(ct);
        try
        {
            if (Db.IsStarted || DockerUnavailableReason is not null || StartupError is not null) return;

            DockerUnavailableReason = await DockerRuntimePreflight.GetUnavailableReasonAsync(TimeSpan.FromSeconds(10), ct);
            if (DockerUnavailableReason is not null) return;

            // The package fixtures record a failed start instead of throwing it.
            await Db.StartAsync(ct);
            if (Redis is not null) await Redis.StartAsync(ct);
            StartupError = Db.StartupError ?? Redis?.StartupError;
        }
        finally { Gate.Release(); }
    }

    /// <summary>Called once from [AssemblyCleanup]: a disposed Testcontainer cannot restart for a later class.</summary>
    public static async Task StopContainerAsync()
    {
        // Each fixture disposes only a container it started; a second dispose is a no-op.
        try { if (Redis is not null) await Redis.DisposeAsync(); }
        finally { await Db.DisposeAsync(); }
    }

    protected override string ConnectionString => Db.ConnectionString;

    // The package base routes both contexts through this override; they share one schema and history table.
    protected override DbContextOptions BuildOptionsFor<TContext>(string connectionString) =>
        Db.BuildOptions<TContext>(connectionString);

    // Program reads the lane while registering providers, so these are host settings, not only app config.
    protected override IReadOnlyDictionary<string, string?> HostSettings => LaneSettings();

    protected override void ConfigureWebHost(IWebHostBuilder builder)
    {
        base.ConfigureWebHost(builder);
        builder.ConfigureServices(services =>
        {
            services.RemoveAll<IObjectStorageRepository>();
            services.AddSingleton<IObjectStorageRepository, NoOpObjectStorageRepository>();
        });
    }

    private static Dictionary<string, string?> LaneSettings() => new()
    {
        ["Hosting:Lane"] = "NonAzure",
        ["ConnectionStrings:Redis1"] = Redis!.Container.GetConnectionString(),
        // Inert endpoints: registration validates them; the data planes are replaced above.
        ["Storage:S3:ServiceUrl"] = "http://127.0.0.1:1",
        ["Storage:S3:AccessKeyId"] = Convert.ToHexString(System.Security.Cryptography.RandomNumberGenerator.GetBytes(10)),
        ["Storage:S3:SecretAccessKey"] = Convert.ToHexString(System.Security.Cryptography.RandomNumberGenerator.GetBytes(20)),
        ["Messaging:RabbitMq:ConnectionString"] = "amqp://{app}:{app}@127.0.0.1:1/"
    };
}
```

> **Azure arm:** no Redis container. `LaneSettings()` returns `Hosting:Lane=Azure` plus inert `ConnectionStrings:BlobStorage1`, `TableStorage1`, `CosmosDb1`, `DataProtectionKeysFileUrl`, and `ServiceBus1:fullyQualifiedNamespace` values, and `ConfigureServices` also replaces the Azure Table audit sink and the Cosmos read model with their no-ops.

### File: `tests/Test.E2E/E2EAssemblyHooks.cs`

```csharp
namespace Test.E2E;

/// <summary>Stops the shared containers once, after every workflow class has run.</summary>
[TestClass]
public static class E2EAssemblyHooks
{
    [AssemblyCleanup]
    public static Task AssemblyCleanup() => DbApiFactory.StopContainerAsync();
}
```

---

## File: `tests/Test.E2E/{Entity}WorkflowTests.cs`

```csharp
using System.Net;
using System.Net.Http.Json;
using System.Text.Json;
using EF.Common.Contracts;
using EF.Testing.Http;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.DependencyInjection;
using {Project}.Application.Models;
using {Project}.Domain.Shared.Enums;
using Test.Support;

namespace Test.E2E;

/// <summary>
/// Multi-endpoint workflow tests over the full HTTP->Endpoint->Service->EF->database stack: {Entity}
/// CRUD round-trips, server-side paged search across distinct pages, and child-aggregate
/// ({ChildEntity}) lifecycles.
/// Database tier (WebApplicationFactory + Testcontainers via DbApiFactory): a real database is required
/// for paging plans, FK constraints applied by EF migrations, and projection behavior - InMemory
/// (Test.Endpoints tier) would silently mask these. The Aspire tier is unnecessary because only
/// one backing service (the database) participates.
/// </summary>
[TestClass]
[TestCategory("E2E")]
public class {Entity}WorkflowTests
{
    private static DbApiFactory _factory = null!;
    private static readonly JsonSerializerOptions _json = JsonTestOptions.Default;

    public TestContext TestContext { get; set; } = null!;

    [ClassInitialize]
    public static async Task ClassInit(TestContext context)
    {
        await DbApiFactory.StartContainerAsync(context.CancellationToken);
        if (DbApiFactory.DockerUnavailableReason is not null || DbApiFactory.StartupError is not null)
            return;

        _factory = new DbApiFactory();

        // Apply EF migrations against the real database container
        using var scope = _factory.Services.CreateScope();
        var db = scope.ServiceProvider.GetRequiredService<{App}DbContextTrxn>();
        await db.Database.MigrateAsync(context.CancellationToken);
    }

    /// <summary>Classifies Docker unavailability separately from a container startup failure.</summary>
    [TestInitialize]
    public void TestSetup()
    {
        if (DbApiFactory.DockerUnavailableReason is not null)
            Assert.Inconclusive(DbApiFactory.DockerUnavailableReason);

        if (DbApiFactory.StartupError is not null)
            Assert.Fail($"Database container startup failed after Docker preflight succeeded:{Environment.NewLine}{DbApiFactory.StartupError}");
    }

    // The containers outlive this class; E2EAssemblyHooks stops them once.
    [ClassCleanup]
    public static void ClassCleanup() => _factory?.Dispose();

    private HttpClient CreateClient() => _factory.CreateClient();

    // -- Full CRUD round-trip ----------------------------------

    [TestMethod]
    public async Task {Entity}_FullCrudCycle_AgainstRealSql()
    {
        var ct = TestContext.CancellationToken;
        using var client = CreateClient();

        // CREATE
        var dto = new {Entity}Dto { Name = "E2E {Entity}", /* ... */ };
        var createResp = await client.PostAsJsonAsync("/api/{entities}",
            new DefaultRequest<{Entity}Dto> { Item = dto }, ct);
        Assert.AreEqual(HttpStatusCode.Created, createResp.StatusCode,
            $"Create failed: {await createResp.Content.ReadAsStringAsync(ct)}");
        var created = (await createResp.Content.ReadFromJsonAsync<DefaultResponse<{Entity}Dto>>(_json, ct))!.Item;
        Assert.IsNotNull(created);
        var id = created.Id!.Value;

        // READ
        var getResp = await client.GetAsync($"/api/{entities}/{id}", ct);
        Assert.AreEqual(HttpStatusCode.OK, getResp.StatusCode);
        var fetched = (await getResp.Content.ReadFromJsonAsync<DefaultResponse<{Entity}Dto>>(_json, ct))!.Item;
        Assert.AreEqual("E2E {Entity}", fetched!.Name);

        // UPDATE - EF.Testing ConcurrencyHttpExtensions: echo the strong ETag from the GET as If-Match.
        var updateDto = new {Entity}Dto { Id = id, Name = "E2E {Entity} Updated", /* ... */ };
        var putResp = await client.PutAsJsonWithIfMatchAsync($"/api/{entities}/{id}",
            new DefaultRequest<{Entity}Dto> { Item = updateDto }, getResp.GetETagValue() is { } tag ? ConcurrencyHttpExtensions.FormatStrongETag(tag) : null,
            _json, ct);
        Assert.AreEqual(HttpStatusCode.OK, putResp.StatusCode,
            $"Update failed: {await putResp.Content.ReadAsStringAsync(ct)}");

        // DELETE with the version the update returned
        var updated = (await putResp.Content.ReadFromJsonAsync<DefaultResponse<{Entity}Dto>>(_json, ct))!.Item!;
        var delResp = await client.DeleteWithIfMatchAsync($"/api/{entities}/{id}",
            ConcurrencyHttpExtensions.FormatStrongETag(updated.Version!.Value), ct);
        Assert.AreEqual(HttpStatusCode.NoContent, delResp.StatusCode);

        // VERIFY DELETED
        var verifyResp = await client.GetAsync($"/api/{entities}/{id}", ct);
        Assert.AreEqual(HttpStatusCode.NotFound, verifyResp.StatusCode);
    }

    // -- Search round-trip -------------------------------------

    [TestMethod]
    public async Task {Entity}_Search_ReturnsResults_AgainstRealSql()
    {
        var ct = TestContext.CancellationToken;
        using var client = CreateClient();

        var marker = $"Searchable E2E {Guid.NewGuid():N}";
        await client.PostAsJsonAsync("/api/{entities}",
            new DefaultRequest<{Entity}Dto> { Item = new {Entity}Dto { Name = $"{marker} Item" } }, ct);

        var searchReq = new SearchRequest<{Entity}SearchFilter>
        {
            PageIndex = 1,
            PageSize = 50,
            Filter = new {Entity}SearchFilter { SearchTerm = marker }
        };
        var searchResp = await client.PostAsJsonAsync("/api/{entities}/search", searchReq, ct);
        Assert.AreEqual(HttpStatusCode.OK, searchResp.StatusCode);

        using var document = await JsonDocument.ParseAsync(await searchResp.Content.ReadAsStreamAsync(ct), cancellationToken: ct);
        var total = document.RootElement.GetProperty("total").GetInt32();
        Assert.IsGreaterThanOrEqualTo(total, 1, $"Expected at least 1 result, got {total}");
    }

    // -- Distinct-page pagination (critical: catches PageIndex 0/1 off-by-one bugs) --

    [TestMethod]
    public async Task {Entity}_Search_PaginatesDistinctPages_AgainstRealSql()
    {
        var ct = TestContext.CancellationToken;
        using var client = CreateClient();

        var marker = $"Paged Search E2E {Guid.NewGuid():N}";
        foreach (var suffix in new[] { "01", "02" })
        {
            var dto = new {Entity}Dto { Name = $"{marker} {suffix}" };
            var resp = await client.PostAsJsonAsync("/api/{entities}",
                new DefaultRequest<{Entity}Dto> { Item = dto }, ct);
            Assert.AreEqual(HttpStatusCode.Created, resp.StatusCode,
                $"Seed create failed: {await resp.Content.ReadAsStringAsync(ct)}");
        }

        async Task<(int Total, List<string> Names)> SearchPageAsync(int pageIndex)
        {
            var request = new SearchRequest<{Entity}SearchFilter>
            {
                PageIndex = pageIndex,
                PageSize = 1,
                Filter = new {Entity}SearchFilter { SearchTerm = marker }
            };
            var response = await client.PostAsJsonAsync("/api/{entities}/search", request, ct);
            Assert.AreEqual(HttpStatusCode.OK, response.StatusCode);

            using var document = await JsonDocument.ParseAsync(await response.Content.ReadAsStreamAsync(ct), cancellationToken: ct);
            var root = document.RootElement;
            var names = root.GetProperty("data")
                .EnumerateArray()
                .Select(item => item.GetProperty("name").GetString())
                .Where(n => !string.IsNullOrWhiteSpace(n))
                .Cast<string>()
                .ToList();
            return (root.GetProperty("total").GetInt32(), names);
        }

        var firstPage = await SearchPageAsync(1);
        var secondPage = await SearchPageAsync(2);

        Assert.AreEqual(2, firstPage.Total);
        Assert.AreEqual(2, secondPage.Total);
        Assert.HasCount(1, firstPage.Names);
        Assert.HasCount(1, secondPage.Names);
        CollectionAssert.AreEquivalent(
            new[] { $"{marker} 01", $"{marker} 02" },
            new[] { firstPage.Names[0], secondPage.Names[0] });
    }

    // -- Child aggregate lifecycle (generate only when entity has children) ----------

    [TestMethod]
    public async Task {ChildEntity}_CrudCycle_AgainstRealSql()
    {
        var ct = TestContext.CancellationToken;
        using var client = CreateClient();

        // Create parent
        var parentResp = await client.PostAsJsonAsync("/api/{entities}",
            new DefaultRequest<{Entity}Dto> { Item = new {Entity}Dto { Name = "Parent for {ChildEntity}" } }, ct);
        var parentId = (await parentResp.Content.ReadFromJsonAsync<DefaultResponse<{Entity}Dto>>(_json, ct))!.Item!.Id!.Value;

        // Create child
        var childDto = new {ChildEntity}Dto { /* ... */ {Entity}Id = parentId };
        var createResp = await client.PostAsJsonAsync("/api/{child-entities}",
            new DefaultRequest<{ChildEntity}Dto> { Item = childDto }, ct);
        Assert.AreEqual(HttpStatusCode.Created, createResp.StatusCode);
        var created = (await createResp.Content.ReadFromJsonAsync<DefaultResponse<{ChildEntity}Dto>>(_json, ct))!.Item;

        // Delete child
        var delResp = await client.DeleteAsync($"/api/{child-entities}/{created!.Id}", ct);
        Assert.AreEqual(HttpStatusCode.NoContent, delResp.StatusCode);
    }
}
```

---

## E2E test coverage matrix

| Scenario | Generate when |
|---|---|
| `{PrimaryWorkflow}_EndToEnd_AgainstRealSql` | **Always - at least one.** The app's primary domain journey: the multi-step business workflow that strings several endpoints together (create parent -> add children/state transitions -> the action the app exists to perform -> verify outcome), not isolated CRUD. This is the one test that proves the app actually does its job. See section Primary domain-journey E2E. |
| `{Entity}_FullCrudCycle_AgainstRealSql` | Every entity exposed via API endpoints. |
| `{Entity}_Search_ReturnsResults_AgainstRealSql` | Every entity with a search endpoint. |
| `{Entity}_Search_PaginatesDistinctPages_AgainstRealSql` | Every search endpoint - the cheapest catch for `PageIndex` off-by-one bugs and projection drift across pages. |
| `{ChildEntity}_CrudCycle_AgainstRealSql` | Entity has child collections exposed via dedicated endpoints. |
| `{Entity}_ConcurrentUpdates_OptimisticConcurrencyEnforced` | High-contention domains (inventory, reservations, balances). Optional. |

---

## Primary domain-journey E2E

Rich CRUD/health smoke proves the plumbing; it does not prove the app does its job. Generate at least
one journey test that walks the primary business workflow end to end through the real API/gateway against
the real database - the path a real user takes from nothing to the outcome the app exists to produce.

Shape (one class, sequential steps, real database):

```csharp
[TestMethod]
public async Task {PrimaryWorkflow}_EndToEnd_AgainstRealSql()
{
    using var client = CreateClient();

    // 1. Create the parent aggregate via the same endpoint the UI calls.
    var parent = await CreateAsync(client, NewParentDto());
    // 2. Drive the business steps that make this app what it is (children, state transitions, the action).
    await AddChildAsync(client, parent.Id, NewChildDto());
    await TransitionAsync(client, parent.Id, "{NextState}");
    // 3. Assert the OUTCOME, not just 200s - the projected/derived state the workflow is supposed to yield.
    var result = await GetAsync(client, parent.Id);
    Assert.AreEqual("{ExpectedOutcome}", result.Status);
}
```

Rules:
- Drive **writes through the API/gateway**, not the browser - see [ui-blazor-forms.md](../skills/ui-blazor-forms.md) and the *Prefer the API/gateway path for write assertions* note below.
- If the workflow invokes an AI agent, run it deterministically via the scripted-agent switch so the journey is offline and repeatable - see [ai-integration.md](../skills/ai-integration.md) section Deterministic agents for tests.
- Seed through the API when it can create the rows the test acts on (reference pattern). When it cannot (user/tenant FK chain), use the shared `DbAggregateSeeder` ([test-templates-endpoint.md](test-templates-endpoint.md) section DbAggregateSeeder) - never inline per-test inserts.

---

## Critical patterns

### Apply migrations once per class init
Migrations are applied in `[ClassInitialize]` against the live container. A class that skips them never sees the FK / projection drift the tier is meant to catch.

### Shared containers, one teardown
`StartContainerAsync` is static, gated, and idempotent: the bounded `DockerRuntimePreflight` runs once, then the database (and Redis on the default lane) starts; later calls return at once, so no reference counting. A disposed Testcontainer cannot restart, so class cleanup disposes only its factory and the containers stop once in `E2EAssemblyHooks.[AssemblyCleanup]`. `[ClassInitialize]` returns early after a preflight or startup failure so discovery continues; `[TestInitialize]` marks only `DockerUnavailableReason` inconclusive and fails a captured `StartupError` with the full exception.

### JSON and request wrappers
Deserialize with `JsonTestOptions.Default` ([test-templates-endpoint.md](test-templates-endpoint.md) section Shared JSON Options) so string enums round-trip. Every endpoint contract uses `DefaultRequest<T>` for the body and `DefaultResponse<T>` for the response; direct DTO POSTs fail validation.

### Prefer the API/gateway path for write assertions
Assert writes by calling the API/gateway directly (the `DbApiFactory` client), not by driving the
Blazor UI. A browser-driven write adds two failure modes unrelated to the behavior under test: a MudBlazor
dialog + the Refit client's standard resilience handler can return 400 before the request leaves the client (the
same payload sent direct-to-gateway succeeds), and `@bind-Value` commits on blur so a programmatic fill
can submit stale/empty values (see [troubleshooting.md](../support/troubleshooting.md) and
[ui-blazor-forms.md](../skills/ui-blazor-forms.md)). Reserve browser-driven steps for render and
interaction checks; prove create/update/delete through the API.

---

## Verification

- [ ] `Test.E2E` references `Microsoft.AspNetCore.Mvc.Testing` + `EF.IntegrationTesting`; the database container comes from `TestDatabaseContainer` on the resolved lane.
- [ ] `DbApiFactory` derives from `WebApplicationFactoryBase<Program, {App}DbContextTrxn, {App}DbContextQuery>` - does **not** reimplement the swap-out logic.
- [ ] Lane settings are host settings; every non-database data plane has an inert endpoint and a no-op replacement; containers stop once from `[AssemblyCleanup]`.
- [ ] Every workflow class applies migrations in `[ClassInitialize]` and classifies preflight versus startup failure in `[TestInitialize]`.
- [ ] Every test in `Test.E2E` carries `[TestCategory("E2E")]`.
- [ ] Distinct-page pagination test exists for every searchable entity.
- [ ] Class-level `<summary>` declares the database tier and why a lighter / heavier tier is wrong for this scope.
- [ ] No `Test.E2E` test asserts on seeded counts that depend on shared state - each test seeds its own marker.

---

**TaskFlow proof (local):**
- `../scaffold-proof/tests/Test.E2E/DbApiFactory.cs`
- `../scaffold-proof/tests/Test.E2E/E2EAssemblyHooks.cs`
- `../scaffold-proof/tests/Test.E2E/TaskItemCrudE2ETests.cs`

**TaskFlow proof (remote fallback):**
<https://github.com/efreeman518/scaffold-proof/tree/main/tests/Test.E2E>
