# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Strategy version control on top of git — promote / rollback / list.

The trading *engine* is never forked: a **strategy** (its ``config/strategy.yaml`` + any signal
code) is just a git branch, and the deployed live strategy is whatever the ``live`` branch points
at. Promotion moves ``live`` to a verified commit and **archives the outgoing live version under a
name you choose** (an annotated git tag), so a past live strategy is always recoverable by that name.

This module only orchestrates git (via subprocess) + records an audit line; it never touches the
trading code. The live process runs from a separate ``git worktree`` checked out on ``live`` (Phase 3),
which promote/rollback refresh best-effort.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LIVE_BRANCH = "live"
PROMOTIONS_LOG = REPO_ROOT / "promotions.log"


class GitError(RuntimeError):
    pass


def _git(*args: str, check: bool = True) -> str:
    """Run a git command in the repo root; return stdout (stripped)."""
    proc = subprocess.run(["git", *args], cwd=REPO_ROOT,
                          capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)}\n{proc.stderr.strip()}")
    return proc.stdout.strip()


def _rev(ref: str) -> str | None:
    """Full commit hash for a ref, or None if it doesn't resolve."""
    out = subprocess.run(["git", "rev-parse", "--verify", "--quiet", ref],
                         cwd=REPO_ROOT, capture_output=True, text=True)
    return out.stdout.strip() or None


def _ref_exists(ref: str) -> bool:
    return _rev(ref) is not None


def current_branch() -> str:
    return _git("rev-parse", "--abbrev-ref", "HEAD")


def is_clean() -> bool:
    """True when the working tree has no uncommitted tracked changes."""
    return _git("status", "--porcelain") == ""


def _now_stamp() -> str:
    """UTC timestamp without relying on Date.now-style calls being available."""
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _latest_backtest_run(cfg) -> str:
    """Best-effort: the latest recorded backtest run id (evidence a strategy was verified)."""
    try:
        from .recorder import DB_FILE
        from .store import Store
        runs = Store(Path(cfg.reports.dir) / DB_FILE).runs()
        return str(runs[0].get("id")) if runs else "-"
    except Exception:
        return "-"


def _live_worktree() -> Path | None:
    """The path of a git worktree checked out on the ``live`` branch, if one is registered."""
    try:
        out = _git("worktree", "list", "--porcelain")
    except GitError:
        return None
    path = None
    for line in out.splitlines():
        if line.startswith("worktree "):
            path = line[len("worktree "):].strip()
        elif line.startswith("branch ") and line.endswith(f"/{LIVE_BRANCH}") and path:
            return Path(path)
    return None


def _refresh_live_worktree() -> str | None:
    """Point the live worktree at the current ``live`` tip (best-effort). Returns its path or None."""
    wt = _live_worktree()
    if wt is None:
        return None
    try:
        _git("-C", str(wt), "reset", "--hard", LIVE_BRANCH)
        return str(wt)
    except GitError:
        return None


# ----- commands ---------------------------------------------------------------

def promote(cfg, name: str, from_ref: str | None = None, notes: str | None = None) -> None:
    """Replace the live strategy with a verified one, archiving the outgoing live under ``name``.

    Steps: (1) resolve the verified commit (``from_ref`` or current HEAD; must be committed);
    (2) if a ``live`` branch exists, tag its current commit ``name`` (the recoverable archive);
    (3) move ``live`` to the verified commit; (4) refresh the live worktree; (5) log + print.
    """
    if not is_clean():
        raise GitError("working tree has uncommitted changes — commit the strategy first, "
                       "then promote (the verified commit is what goes live).")
    target = from_ref or "HEAD"
    target_sha = _rev(target)
    if target_sha is None:
        raise GitError(f"--from ref does not resolve: {target}")

    archived = None
    live_sha = _rev(LIVE_BRANCH)
    if live_sha is None:
        print(f"[promote] no existing '{LIVE_BRANCH}' branch yet — nothing to archive; "
              f"creating it at {target_sha[:9]}.")
    elif live_sha == target_sha:
        raise GitError(f"'{LIVE_BRANCH}' is already at {target_sha[:9]} — nothing to promote.")
    else:
        run_id = _latest_backtest_run(cfg)
        msg = (f"archive of live before promotion\n\n"
               f"archived_commit: {live_sha}\npromoted_to: {target_sha}\n"
               f"verified_by_backtest_run: {run_id}\nat: {_now_stamp()}\n"
               f"notes: {notes or '-'}\n")
        if _ref_exists(f"refs/tags/{name}"):
            raise GitError(f"archive name '{name}' already exists as a tag — pick another name.")
        _git("tag", "-a", name, live_sha, "-m", msg)
        archived = name

    # Move (or create) the live branch to the verified commit.
    _git("branch", "-f", LIVE_BRANCH, target_sha)
    wt = _refresh_live_worktree()

    _append_log(f"{_now_stamp()}  promote  from={target[:20]}({target_sha[:9]})  "
                f"live<-{target_sha[:9]}  archived={archived or '(none)'}  notes={notes or '-'}")

    print(f"[promote] live -> {target_sha[:9]} ({target})")
    if archived:
        print(f"[promote] archived previous live as tag '{archived}'  "
              f"(recover: python -m src.main rollback --to {archived})")
    print(f"[promote] live worktree: {wt or '(none registered — create with '
          f'`git worktree add ../trader-live live`)'}")


def rollback(cfg, to: str) -> None:
    """Point ``live`` back at a named archive tag (or any ref) and refresh the live worktree."""
    sha = _rev(to)
    if sha is None:
        raise GitError(f"ref/archive not found: {to}  (see: python -m src.main strategy --list)")
    _git("branch", "-f", LIVE_BRANCH, sha)
    wt = _refresh_live_worktree()
    _append_log(f"{_now_stamp()}  rollback  live<-{sha[:9]}({to})")
    print(f"[rollback] live -> {sha[:9]} ({to})")
    print(f"[rollback] live worktree: {wt or '(none registered)'}")


def list_versions() -> None:
    """Show strategy branches, the live pointer, and archive tags (date + subject)."""
    live_sha = _rev(LIVE_BRANCH)
    print("Strategy branches:")
    branches = _git("for-each-ref", "--sort=-committerdate",
                    "--format=%(refname:short)\t%(committerdate:short)\t%(objectname:short)",
                    "refs/heads/").splitlines()
    for b in branches:
        parts = b.split("\t")
        short = parts[0]
        mark = "  <- live" if short == LIVE_BRANCH else ""
        print(f"  {short:<28} {parts[1]:<12} {parts[2]}{mark}")
    print(f"\nlive -> {live_sha[:9] if live_sha else '(unset)'}\n")
    print("Archive tags (recoverable via `rollback --to <name>`):")
    tags = _git("for-each-ref", "--sort=-creatordate",
                "--format=%(refname:short)\t%(creatordate:short)\t%(contents:subject)",
                "refs/tags/").splitlines()
    if not tags:
        print("  (none yet)")
    for t in tags:
        parts = (t.split("\t") + ["", ""])[:3]
        print(f"  {parts[0]:<28} {parts[1]:<12} {parts[2]}")


def new_strategy(name: str, base: str = "main") -> None:
    """Create a new strategy branch off ``base`` (differs only in strategy.yaml + signal code)."""
    branch = name if name.startswith("strategy/") else f"strategy/{name}"
    if _ref_exists(f"refs/heads/{branch}"):
        raise GitError(f"branch already exists: {branch}")
    _git("branch", branch, base)
    print(f"[strategy] created {branch} off {base}")
    print(f"  run it in its own dir:  git worktree add ../wt-{name} {branch}")


def _append_log(line: str) -> None:
    try:
        with open(PROMOTIONS_LOG, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass
