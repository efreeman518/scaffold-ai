# Code Map and Context Tooling

## Code map

Track `docs/code-map/` with the guard. `README.md` maps questions or topics to files in one page. Split growing topics into Markdown files: domain, hosts, UI, storage, jobs, messaging, tests and non-goals. A small app can start with the index.

Each topic records:

- Where things live (file paths and symbols, never line numbers) and entry points.
- What must change together, and traps that are not obvious from the code.
- Rules and the class that owns each rule.

Name the class to read; omit restatements of code, history, exhaustive exception lists and counts. Aim far below the upper limit of 30 KB (30,720 bytes) per file.

`.scaffold/DESIGN-DECISIONS.md` says why, `.scaffold/UBIQUITOUS-LANGUAGE.md` defines terms, the technical design in `docs/tech-design.html` explains the design, and the code map says where. Keep each distinct.

Check every statement against the code when writing it. If the map and code disagree, the code wins. A PR adding, moving or removing anything the map describes updates the map in that PR.

Use ordinary inline Markdown links for any file or folder (relative to the map file, percent-encode spaces and nested parentheses, no fragments or titles). Inline code spans are checked for Dockerfile, common dotfiles (.editorconfig, .gitignore, .gitattributes, .gitmodules, .dockerignore, .npmrc and .runsettings), and extensions .cs, .csproj, .sln, .slnx, .razor, .cshtml, .xaml, .ts, .tsx, .js, .css, .html, .json, .yml, .yaml, .md, .ps1, .py, .sh, .sql, .props, .targets, .bicep, .config, .runsettings, .mmd and .svg (case-sensitive extension matching, excluding extension-only spans and globs). Use Markdown links for other dotfiles. Rooted paths are errors. Use exact repository-relative paths with forward slashes, or bare names unique in the repository. Spaces and punctuation in names are supported. Absolute URLs are ignored. The guard walks the tree, excluding directories named bin, obj, node_modules, .git, .tmp, TestResults and .vs, and directory symlinks. Ignored files outside those directories can cause local ambiguity for bare names; use repository-relative paths to resolve it. At least one file reference must be checked. The index links directly to every topic file. Keep the folder flat.

Add the guard in [../templates/test-templates-quality.md](../templates/test-templates-quality.md) section Code Map Guard. Create it during Phase 5d, or when creating test projects if 5d is skipped, together with a short `docs/code-map/README.md` indexing the topics known by then and referencing at least one existing file. If the architecture project does not exist, create a minimal MSTest architecture project in the solution. The guard needs no private package; reuse an existing repository-root helper if available. Complete the map at final validation (or create it with the guard during adoption), and run the guard whenever creating or updating it: `dotnet test --project tests/Test.Architecture` (verify the test was discovered and passed). Include the project in the fast CI tier when CI is generated, including PRs changing docs/code-map/**. Final validation verifies that wiring when CI exists. Deletions or renames outside the CI trigger paths are caught on the next CI run.

## Optional-tool contract

The scaffold never installs, enables, or requires RTK or another context optimizer. An operator/global instruction may require one and wins when present, but generated-project build, test, GitHub, and delivery commands must also work when every optional tool is absent. Setup helpers must preserve the primary command's exit code and diagnostics; never swallow a build/test/GitHub failure because optional setup failed.
