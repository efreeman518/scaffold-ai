#!/usr/bin/env python3
"""
Clean agent scratch under the repo-root `.tmp/` (stdlib only).

Applies the rules in support/multi-agent.md section Agent Scratch:

- `.tmp/worktrees/*`: a registered worktree is removed only when the session names it
  with --worktree (a session owns only the worktrees it created), it has no uncommitted
  or untracked changes, AND its work is merged - HEAD is an ancestor of the base branch,
  or `gh` reports a PR merged into that base whose head commit is HEAD (squash merges). Never forces.
  Merged worktrees nobody named, locked worktrees and unregistered directories are
  reported, not touched: a fresh worktree another session just created is also an
  ancestor of the base. A worktree whose directory is gone needs the same merge check
  before its registration goes, which can be all that keeps a detached commit; a run without
  --worktree removes such registrations too. Registrations outside `.tmp/worktrees/` are not touched.
- With --worktree, only the named worktrees are handled: nothing below runs, no other worktree is
  looked up, and one that has to stay makes `--apply` exit 1. A name that is not registered always exits 1.
- `.tmp/sessions/*` (a run without --worktree): removed when nothing inside changed for --session-days days, and only
  once no worktree remains under `.tmp/worktrees/` (open work may still need its logs).
- `.tmp/golden-path-runs/*` (maintainer repo, a run without --worktree): keep the newest --keep-runs reports and
  delete each pruned run's recorded `workboard-gp-*` workspace with it, only when that
  workspace sits inside the system temp folder or `.tmp/` and no kept run references it.

Dry run by default; pass --apply to act. Run it after the merge is verified, not while
workers are still running.

Usage:
    python scripts/clean-tmp.py [--apply]
    python scripts/clean-tmp.py --apply --worktree .tmp/worktrees/<slug>-<suffix>
    python scripts/clean-tmp.py --apply --base origin/main --worktree <path> --worktree <path>
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True  # No __pycache__ inside an installed payload.
from network_commands import redact, run, run_with_retry  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

WORKSPACE_LINE = re.compile(r"^- workspace: (.+)$", re.MULTILINE)
GOLDEN_WORKSPACE_PREFIX = "workboard-gp-"


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace"
    )


def main_checkout(start: Path) -> Path:
    """Resolve the main checkout even when invoked from inside a worktree."""
    proc = git(start, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if proc.returncode != 0:
        raise SystemExit(f"[fail] not inside a git repository: {start}\n{proc.stderr.strip()}")
    return Path(proc.stdout.strip()).resolve().parent


def resolve_base(root: Path, explicit: str | None) -> str:
    if explicit:
        if git(root, "rev-parse", "--verify", "--quiet", f"{explicit}^{{commit}}").returncode != 0:
            raise SystemExit(f"[fail] --base {explicit} does not resolve to a commit")
        return explicit
    proc = git(root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if proc.returncode != 0 or not proc.stdout.strip():
        raise SystemExit(
            "[fail] cannot resolve the default branch (origin/HEAD unset); pass --base <ref> "
            "or run `git remote set-head origin --auto`"
        )
    return proc.stdout.strip()


def list_worktrees(root: Path) -> list[dict[str, str]]:
    proc = git(root, "worktree", "list", "--porcelain")
    if proc.returncode != 0:
        raise SystemExit(f"[fail] git worktree list failed: {proc.stderr.strip()}")
    entries: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if not line:
            if current:
                entries.append(current)
                current = {}
            continue
        key, _, value = line.partition(" ")
        current[key] = value
    if current:
        entries.append(current)
    return entries


def is_under(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
    except ValueError:
        return False
    return True


def base_pull_target(root: Path, ref: str) -> tuple[str, str | None] | None:
    """The branch a ref names, as GitHub knows it, and the URL of its remote; None when that is unknown.

    A local branch stands for its own remote copy, else for its upstream. With at most one remote there is no URL: gh finds that repository
    itself, also through an SSH host alias, which it cannot do for a URL it is given.
    """
    full = git(root, "rev-parse", "--symbolic-full-name", ref).stdout.strip()
    match = re.match(r"refs/(?:heads|remotes/([^/]+))/(.+)$", full)
    if not match:
        return None
    remote, branch = match.groups()
    if not remote:
        # "." is a local upstream; an upstream of another name can be just the branch this one was cut from.
        remote = git(root, "config", f"branch.{branch}.remote").stdout.strip().removeprefix(".")
        own_copy = f"refs/remotes/{remote}/{branch}"
        if remote and git(root, "rev-parse", "--verify", "--quiet", own_copy).returncode != 0:
            branch = git(root, "config", f"branch.{branch}.merge").stdout.strip().removeprefix("refs/heads/") or branch
    remotes = git(root, "remote").stdout.split()
    if remote and remote not in remotes:
        return None
    if len(remotes) < 2:
        return branch, None
    return (branch, redact(git(root, "remote", "get-url", remote).stdout.strip())) if remote else None


def merged_reason(root: Path, head: str, branch: str | None, base: str, use_gh: bool) -> str | None:
    if git(root, "merge-base", "--is-ancestor", head, base).returncode == 0:
        return f"ancestor of {base}"
    target = base_pull_target(root, base)
    if not (use_gh and branch and target and shutil.which("gh")):
        return None
    base_branch, url = target
    proc = run_with_retry(lambda cmd: run(cmd, cwd=str(root)), [
        "gh", "pr", "list", "--head", branch, "--base", base_branch, "--state", "merged",
        "--json", "headRefOid", "--limit", "20", *(["--repo", url] if url else [])])
    if proc.returncode != 0:
        print(f"  [warn] gh pr list failed for {branch}; treating as unmerged: {redact(proc.stderr.strip())}")
        return None
    if any(pr.get("headRefOid") == head for pr in json.loads(proc.stdout or "[]")):
        return "merged PR head (squash/rebase merge)"
    return None


def path_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def named_worktrees(root: Path, named: list[Path], known: set[str]) -> tuple[set[str], list[Path]]:
    """Match each --worktree, relative to the main checkout or else the current directory; returns (matched, unknown)."""
    matched: set[str] = set()
    unknown: list[Path] = []
    for path in named:
        key = next((k for k in (path_key(root / path), path_key(path)) if k in known), None)
        if key:
            matched.add(key)
        else:
            unknown.append(path)
    return matched, unknown


def clean_worktrees(root: Path, base: str, apply: bool, use_gh: bool, named: list[Path]) -> tuple[int, int]:
    """Returns (failures, worktrees still present under .tmp/worktrees; only a run that names none counts them)."""
    scratch = root / ".tmp" / "worktrees"
    failures = 0
    remaining = 0
    entries = [e for e in list_worktrees(root) if is_under(Path(e["worktree"]), scratch)]
    registered = {path_key(Path(e["worktree"])) for e in entries}
    owned, unknown = named_worktrees(root, named, registered)
    for path in unknown:
        print(f"  [fail]  {path} is not a registered worktree under {scratch}")
        failures += 1
    for entry in entries:
        path = Path(entry["worktree"])
        if named and path_key(path) not in owned:
            continue  # Another session's: not looked up, not touched.
        rel = path.resolve().relative_to(root).as_posix()
        missing = "prunable" in entry and not path.exists()
        kept = reason = None
        if "locked" in entry:
            kept = "locked"
        elif "prunable" in entry and not missing:
            kept = "its .git file is missing; inspect it by hand"
        else:
            status = None if missing else git(path, "status", "--porcelain")
            if status and status.returncode != 0:
                kept = f"git status failed: {status.stderr.strip()}"
            elif status and status.stdout.strip():
                kept = "uncommitted or untracked changes"
            else:
                branch = entry.get("branch", "").removeprefix("refs/heads/") or None
                reason = merged_reason(root, entry["HEAD"], branch, base, use_gh)
                if not reason:
                    kept = f"not merged into {base}"
                elif not named and not missing:
                    kept = f"{reason}, but not named with --worktree; its session cleans it up"
        if missing and not kept:
            reason = f"directory missing, {reason}"
        else:
            remaining += 1
        if kept:
            print(f"  [keep]  {rel} ({kept})")
            if named and apply:
                failures += 1
            continue
        if not apply:
            print(f"  [would remove] {rel} ({reason})")
            continue
        removed = git(root, "worktree", "remove", str(path))
        if removed.returncode != 0:
            print(f"  [fail]  {rel}: {removed.stderr.strip()}")
            failures += 1
        else:
            print(f"  [removed] {rel} ({reason})")
    if named:
        return failures, remaining
    if scratch.is_dir():
        for child in sorted(scratch.iterdir()):
            if child.is_dir() and path_key(child) not in registered:
                remaining += 1
                print(f"  [keep]  {child.relative_to(root).as_posix()} (not a registered worktree; inspect and delete by hand)")
    return failures, remaining


def _make_writable_and_retry(func, path, _exc) -> None:
    # Git object files are read-only on Windows; rmtree cannot unlink them otherwise.
    os.chmod(path, stat.S_IWRITE)
    func(path)


def remove_tree(path: Path) -> None:
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_make_writable_and_retry)
    else:
        shutil.rmtree(path, onerror=_make_writable_and_retry)


def newest_mtime(path: Path) -> float:
    return max((p.stat().st_mtime for p in path.rglob("*")), default=path.stat().st_mtime)


def clean_sessions(root: Path, days: int, apply: bool, open_worktrees: int) -> int:
    base = root / ".tmp" / "sessions"
    if not base.is_dir():
        return 0
    if open_worktrees:
        # Sessions are not linked to worktrees, so any open worktree may still need its logs and handoff.
        print(f"  [keep]  all sessions ({open_worktrees} worktree(s) still present under .tmp/worktrees)")
        return 0
    cutoff = time.time() - days * 86400
    failures = 0
    for child in sorted(p for p in base.iterdir() if p.is_dir()):
        rel = child.relative_to(root).as_posix()
        if newest_mtime(child) >= cutoff:
            print(f"  [keep]  {rel} (changed within {days} day(s))")
            continue
        if not apply:
            print(f"  [would remove] {rel}")
            continue
        try:
            remove_tree(child)
            print(f"  [removed] {rel}")
        except OSError as exc:
            print(f"  [fail]  {rel}: {exc}")
            failures += 1
    return failures


def recorded_workspace(run_dir: Path, root: Path) -> Path | None:
    """The run's workspace, only when it is a `workboard-gp-*` dir inside the system temp folder or .tmp/."""
    report = run_dir / "report.md"
    if not report.is_file():
        return None
    match = WORKSPACE_LINE.search(report.read_text(encoding="utf-8"))
    if not match:
        return None
    workspace = Path(match.group(1).strip())
    if not (workspace.name.startswith(GOLDEN_WORKSPACE_PREFIX) and workspace.is_dir()):
        return None
    allowed = (Path(tempfile.gettempdir()), root / ".tmp")
    return workspace if any(is_under(workspace, parent) for parent in allowed) else None


def clean_golden_path_runs(root: Path, keep: int, apply: bool) -> int:
    base = root / ".tmp" / "golden-path-runs"
    if not base.is_dir():
        return 0
    runs = sorted((p for p in base.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)
    failures = 0
    # Resumed runs share a workspace; one still referenced by a kept run must survive.
    handled = {os.path.normcase(str(w.resolve())) for w in (recorded_workspace(r, root) for r in runs[:keep]) if w}
    for run in runs[:keep]:
        print(f"  [keep]  {run.relative_to(root).as_posix()} (newest {keep})")
    for run in runs[keep:]:
        targets = [run]
        workspace = recorded_workspace(run, root)
        if workspace and os.path.normcase(str(workspace.resolve())) not in handled:
            handled.add(os.path.normcase(str(workspace.resolve())))
            targets.append(workspace)
        for target in targets:
            label = target.resolve().relative_to(root).as_posix() if is_under(target, root) else str(target)
            if not apply:
                print(f"  [would remove] {label}")
                continue
            try:
                remove_tree(target)
                print(f"  [removed] {label}")
            except OSError as exc:
                print(f"  [fail]  {label}: {exc}")
                failures += 1
    return failures


def non_negative(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError(f"must be >= 0, got {number}")
    return number


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Clean agent scratch under the repo-root .tmp/ (dry run by default).")
    p.add_argument("--apply", action="store_true", help="act; without it only report")
    p.add_argument("--root", type=Path, default=Path.cwd(), help="any path inside the repo; default cwd")
    p.add_argument("--base", default=None, help="merge base ref; default origin/HEAD")
    p.add_argument("--no-gh", action="store_true", help="skip the gh merged-PR check (squash merges then stay)")
    p.add_argument("--session-days", type=non_negative, default=7)
    p.add_argument("--keep-runs", type=non_negative, default=5)
    p.add_argument(
        "--worktree", type=Path, action="append", default=[],
        help="a worktree under .tmp/worktrees this session created; repeatable. Handles only these, and no session or golden-path cleanup",
    )
    args = p.parse_args(argv)

    root = main_checkout(args.root)
    base = resolve_base(root, args.base)
    mode = "apply" if args.apply else "dry run"
    print(f"== clean-tmp ({mode}) root={root} base={base} ==")
    if not args.no_gh and not base_pull_target(root, base):
        print(f"[warn] {base} names no branch of a known remote, so squash-merged work cannot be recognized; pass --base <remote>/<branch>")
    print("worktrees:")
    failures, open_worktrees = clean_worktrees(root, base, args.apply, use_gh=not args.no_gh, named=args.worktree)
    if not args.worktree:
        print("sessions:")
        failures += clean_sessions(root, args.session_days, args.apply, open_worktrees)
        print("golden-path runs:")
        failures += clean_golden_path_runs(root, args.keep_runs, args.apply)
    if failures:
        print(f"[fail] {failures} item(s) not removed")
        return 1
    print("[ok] done" if args.apply else "[ok] dry run complete; re-run with --apply to act")
    return 0


if __name__ == "__main__":
    sys.exit(main())
