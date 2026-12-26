# Code Map and Context Tooling

## Code map

Create and track `docs/code-map/` after implementation exists. `README.md` is a one-page index mapping questions or topics to files. Keep one Markdown file per topic: areas of the domain, hosts, UI, data and storage, jobs and messaging, tests, and what was deliberately not built. A small app can start with just the index and split topics as they grow.

Each topic records:

- Where things live (file paths and symbols, never line numbers) and entry points.
- What must change together, and traps that are not obvious from the code.
- Rules and the class that owns each rule.

Name the class to read; omit restatements of code, history, exhaustive exception lists and counts. Aim far below the upper limit of 30 KB (30,720 bytes) per file.

`.scaffold/DESIGN-DECISIONS.md` says why, `.scaffold/UBIQUITOUS-LANGUAGE.md` defines terms, the technical design in `docs/tech-design.html` explains the design, and the code map says where. Keep each distinct.

Check every statement against the code when writing it. If the map and code disagree, the code wins. A PR adding, moving or removing anything the map describes updates the map in that PR.

Put every repo-relative file path or bare file name in an inline code span, so the guard checks it; other code spans are not checked. Use ordinary inline Markdown links for file links (relative to the map file, percent-encode spaces, no fragments or titles). The index links directly to every topic file. Keep the folder flat.

Add the guard in [../templates/test-templates-quality.md](../templates/test-templates-quality.md) section Code Map Guard to the app's architecture test project, regardless of testing profile. If the project does not exist, create a minimal MSTest architecture project in the solution with this guard and EF.Testing for repository-root discovery. Include the project in the fast CI tier when CI is generated. Run the guard whenever creating or updating the map.

## Optional-tool contract

The scaffold never installs, enables, or requires RTK or another context optimizer. An operator/global instruction may require one and wins when present, but generated-project build, test, GitHub, and delivery commands must also work when every optional tool is absent. Setup helpers must preserve the primary command's exit code and diagnostics; never swallow a build/test/GitHub failure because optional setup failed.
