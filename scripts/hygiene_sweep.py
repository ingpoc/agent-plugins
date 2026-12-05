#!/usr/bin/env python3
"""Classify and retire old worktrees, branches and extra clones.

`hygiene sweep` is a dry run unless `--apply`. One row per item:

    repo, kind (worktree|branch|clone), path/name, class, age, action

Classes: merged (ancestor of the default branch, or patch-equivalent via
`git cherry`), superseded (every path the branch changed has since changed
on the default branch), unmerged, misplaced (outside the approved worktree
roots), protected (`[protected]` in the manifest, or a repo named in
`[exceptions].checkouts` or `[exceptions].local_only`). Anything newer than
`--older-than` (commit time or file mtime) is class `recent` and is kept.

`--only` and `--exclude` (each repeatable, a path or a branch name) limit
the rows. They apply to a dry run and to `--apply`. `--apply` removes merged,
superseded, and misplaced items that the filters leave in. A misplaced item
goes only when it is clean, or already merged or superseded, unless
`--include-unmerged` is set (that flag also allows unmerged items). Each
removal writes a verified git bundle, a `git diff HEAD` patch when the tree
is dirty, and a tar of untracked files under `<archive>/git-bundles/<YYYYMMDD>/`.
Worktree and clone directories move to `~/.Trash` with `mv`. Then
`git worktree prune` and a local branch delete. Merged and superseded
branches are also deleted on Origin and GitHub remotes, after the bundle
verifies. The default branch, canonical checkouts, and repos named in the
manifest are never removed.

Exit 0 when nothing needs a person. Exit 2 when an unmerged item names its
owner bot by branch prefix and must be reported. Exit 3 when Guru has to
decide (no owner prefix, open-PR state unknown, locked, or archive/delete
failed).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import hygiene
import hygiene_map

PUBLIC_FIELDS = ("repo", "kind", "path", "class", "age", "action")
OWNER_PREFIXES = (
    "codex", "cursor", "claude", "grokbot", "grok", "t3", "goal",
    "acu", "efficient", "opencode",
)
DEFAULT_NAMES = ("main", "master")
PR_LIST_LIMIT = 200
DURATION = re.compile(r"^(\d+)([dhm]?)$", re.IGNORECASE)


class SweepError(RuntimeError):
    pass


def parse_older_than(text: str) -> float:
    """Return the window in seconds. Bare numbers are days."""
    match = DURATION.fullmatch(text.strip())
    if not match:
        raise SweepError(f"bad --older-than {text!r} (use 7d, 12h, 30m, or a number of days)")
    count = int(match.group(1))
    unit = (match.group(2) or "d").lower()
    scale = {"d": 86400, "h": 3600, "m": 60}[unit]
    return float(count * scale)


def format_age(seconds: float) -> str:
    return f"{max(0.0, seconds) / 86400:.1f}d"


def format_row(row: dict) -> str:
    return "\t".join(str(row[key]) for key in PUBLIC_FIELDS)


def owner_bot(branch: str) -> str:
    head, sep, _rest = branch.partition("/")
    if sep and head in OWNER_PREFIXES:
        return head
    return ""


def run(cmd: list[str], cwd: Path | None = None, timeout: int = 60) -> subprocess.CompletedProcess | None:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        return subprocess.run(
            cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True,
            timeout=timeout, check=False, env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def git(repo: Path, *args: str, timeout: int = 60) -> subprocess.CompletedProcess | None:
    return run(["git", "-C", str(repo), *args], timeout=timeout)


def _ok(proc: subprocess.CompletedProcess | None) -> bool:
    return proc is not None and proc.returncode == 0


def discover_clones(m: dict) -> list[Path]:
    """Clones the map scans, plus checkout_root, worktree_root and `<checkout>/.wt`."""
    scan = dict(m.get("scan") or {})
    roots = [str(x) for x in scan.get("roots") or []]
    paths = m.get("paths") or {}
    for key in ("checkout_root", "worktree_root"):
        value = paths.get(key)
        if value and value not in roots:
            roots.append(str(value))
    checkout = paths.get("checkout_root")
    if checkout:
        dot_wt = str(Path(os.path.expanduser(str(checkout))) / ".wt")
        if dot_wt not in roots:
            roots.append(dot_wt)
    scan["roots"] = roots
    scan.setdefault("depth", 4)
    return hygiene.scan_clones({"scan": scan})


def default_branch(repo: Path) -> str:
    for name in DEFAULT_NAMES:
        proc = git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{name}")
        if proc is not None and proc.returncode == 0:
            return name
    proc = git(repo, "symbolic-ref", "--short", "HEAD")
    if _ok(proc) and proc.stdout.strip():
        return proc.stdout.strip()
    return "main"


def commit_time(repo: Path, rev: str) -> float | None:
    proc = git(repo, "log", "-1", "--format=%ct", rev)
    if not _ok(proc):
        return None
    try:
        return float(proc.stdout.strip())
    except ValueError:
        return None


def newest_mtime(path: Path) -> float:
    """Newest mtime in the tree. Skips `.git` and does not follow symlinks."""
    newest = 0.0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            st = os.lstat(current)
        except OSError:
            continue
        newest = max(newest, st.st_mtime)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            continue
        try:
            names = os.listdir(current)
        except OSError:
            continue
        for name in names:
            if name == ".git":
                continue
            stack.append(current / name)
    return newest


def dirty_paths(path: Path) -> tuple[list[str], list[str]] | None:
    """Tracked-dirty and untracked paths. None when status cannot be read."""
    proc = git(path, "status", "--porcelain", "--untracked-files=normal")
    if not _ok(proc):
        return None
    tracked, untracked = [], []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        name = line[3:] if len(line) > 3 else line
        if " -> " in name:
            name = name.split(" -> ", 1)[1]
        if line.startswith("??"):
            untracked.append(name.strip())
        else:
            tracked.append(name.strip())
    return tracked, untracked


def is_ancestor(repo: Path, rev: str, main: str) -> bool | None:
    proc = git(repo, "merge-base", "--is-ancestor", rev, main)
    if proc is None:
        return None
    if proc.returncode == 0:
        return True
    if proc.returncode == 1:
        return False
    return None


def patch_equivalent(repo: Path, rev: str, main: str) -> bool:
    proc = git(repo, "cherry", main, rev)
    if not _ok(proc):
        return False
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    return all(line.startswith("-") for line in lines)


def is_superseded(repo: Path, rev: str, main: str) -> bool:
    base = git(repo, "merge-base", main, rev)
    if not _ok(base):
        return False
    base_sha = base.stdout.strip()
    if not base_sha:
        return False
    branch = git(repo, "diff", "--name-only", base_sha, rev)
    main_diff = git(repo, "diff", "--name-only", base_sha, main)
    if not _ok(branch) or not _ok(main_diff):
        return False
    touched = {line for line in branch.stdout.splitlines() if line.strip()}
    if not touched:
        return False
    moved = {line for line in main_diff.stdout.splitlines() if line.strip()}
    return touched <= moved


def git_class(repo: Path, rev: str, main: str) -> tuple[str, bool, bool]:
    """(class, merged, known). known is False when ancestry could not be read."""
    ancestor = is_ancestor(repo, rev, main)
    if ancestor is None:
        return "unmerged", False, False
    if ancestor or patch_equivalent(repo, rev, main):
        return "merged", True, True
    if is_superseded(repo, rev, main):
        return "superseded", False, True
    return "unmerged", False, True


def protected(m: dict, path: Path | None, branch: str) -> bool:
    table = m.get("protected") or {}
    names = table.get("branches") or []
    if branch and branch in names:
        return True
    if path is None:
        return False
    for raw in table.get("paths") or []:
        root = hygiene.expand(str(raw))
        if path == root or root in path.parents:
            return True
    return False


def misplaced_path(path: Path, m: dict) -> bool:
    exceptions = m.get("exceptions") or {}
    exact = {hygiene.expand(str(x)) for x in exceptions.get("worktrees") or []}
    if path in exact:
        return False
    return hygiene_map.placement(path, m) == "outside"


def canonical_checkout(clone: Path, m: dict) -> bool:
    raw = (m.get("paths") or {}).get("checkout_root")
    if not raw:
        return False
    root = hygiene.expand(str(raw))
    return clone.resolve().parent == root


def _local_only_repos(m: dict) -> set[Path]:
    """Checkout paths named by `[exceptions].local_only` entries."""
    named: set[Path] = set()
    for entry in (m.get("exceptions") or {}).get("local_only") or []:
        repo = entry.get("repo") if isinstance(entry, dict) else None
        if isinstance(repo, str) and repo.strip():
            named.add(hygiene.expand(repo))
    return named


def excepted_checkout(clone: Path, m: dict) -> bool:
    """True when the manifest names this checkout and it must not be deleted.

    `[exceptions].checkouts` and each `[exceptions].local_only` `repo` are the
    named set. Children of `checkout_root` are canonical via `canonical_checkout`.
    """
    try:
        resolved = clone.resolve()
    except OSError:
        return False
    raw = (m.get("exceptions") or {}).get("checkouts") or []
    named = {hygiene.expand(str(x)) for x in raw}
    named |= _local_only_repos(m)
    return resolved in named


def _mark_named(item: Item) -> None:
    """A manifest-named repo is protected, including under --include-unmerged."""
    item.class_ = "protected"
    item.action = "keep-protected"
    item.reason = "named in machine.toml"
    item.git_merged = False
    item.delete_branch = False


def worktree_entries(clone: Path) -> list[dict]:
    proc = git(clone, "worktree", "list", "--porcelain")
    if not _ok(proc):
        return []
    entries: list[dict] = []
    cur: dict = {}
    for line in proc.stdout.splitlines() + [""]:
        if not line.strip():
            if cur:
                entries.append(cur)
            cur = {}
            continue
        key, _, val = line.partition(" ")
        cur[key] = val
    return [entry for entry in entries if not entry.get("bare")]


def local_branches(clone: Path) -> list[str]:
    proc = git(clone, "for-each-ref", "--format=%(refname:short)", "refs/heads")
    if not _ok(proc):
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


@dataclass
class Item:
    repo: str
    kind: str
    path: str
    class_: str
    age_s: float
    action: str
    owner: str
    clone: Path
    branch: str
    worktree: Path | None
    git_merged: bool
    dirty: bool
    delete_branch: bool
    reason: str = ""
    extra_worktrees: list[Path] = field(default_factory=list)

    def row(self) -> dict:
        return {
            "repo": self.repo,
            "kind": self.kind,
            "path": self.path,
            "class": self.class_,
            "age": format_age(self.age_s),
            "action": self.action,
            "owner": self.owner,
            "reason": self.reason,
        }


def _layer_class(git_name: str, *, is_protected: bool, recent: bool, misplaced: bool) -> str:
    if is_protected:
        return "protected"
    if recent:
        return "recent"
    if git_name in ("merged", "superseded"):
        return git_name
    if misplaced:
        return "misplaced"
    return "unmerged"


def _action_for(class_: str, *, dirty: bool, open_pr: bool, pr_unknown: bool,
                locked: bool, include_unmerged: bool, known: bool) -> str:
    if not known and class_ not in ("protected", "recent"):
        return "keep-unknown"
    if class_ == "protected":
        return "keep-protected"
    if class_ == "recent":
        return "keep-recent"
    if open_pr:
        return "keep-open-pr"
    if locked:
        return "keep-locked"
    if class_ in ("merged", "superseded"):
        deletable = True
    elif class_ == "misplaced":
        deletable = (not dirty) or include_unmerged
        if not deletable:
            return "keep-dirty"
    elif class_ == "unmerged":
        deletable = include_unmerged
        if not deletable:
            return "keep-unmerged"
    else:
        deletable = False
    if deletable and pr_unknown:
        return "keep-pr-unknown"
    if deletable:
        return "would-delete"
    return "keep"


def _age(now: float, when: float | None, path: Path | None) -> float:
    stamps = [stamp for stamp in (when,) if stamp]
    if path is not None and path.exists():
        stamps.append(newest_mtime(path))
    if not stamps:
        return 0.0
    return max(0.0, now - max(stamps))


def _make_item(*, repo: str, kind: str, path: str, clone: Path, branch: str,
               worktree: Path | None, now: float, window: float, m: dict,
               open_prs: set[str] | None, include_unmerged: bool, locked: bool,
               rev: str, place_path: Path | None) -> Item | None:
    main = default_branch(clone)
    if branch == main or (not branch and rev == main):
        return None
    git_name, git_merged, known = git_class(clone, rev, main)
    when = commit_time(clone, rev)
    age_s = _age(now, when, worktree if kind != "branch" else None)
    recent = age_s < window
    is_protected = protected(m, place_path, branch)
    misplaced = bool(place_path and kind != "branch" and misplaced_path(place_path, m))
    class_ = _layer_class(git_name, is_protected=is_protected, recent=recent, misplaced=misplaced)
    pr_unknown = open_prs is None
    open_pr = bool(branch) and open_prs is not None and branch in open_prs
    dirty = False
    if worktree is not None and worktree.exists() and kind != "branch":
        found = dirty_paths(worktree)
        dirty = True if found is None else bool(found[0] or found[1])
        if found is None:
            known = False
    action = _action_for(
        class_, dirty=dirty, open_pr=open_pr, pr_unknown=pr_unknown, locked=locked,
        include_unmerged=include_unmerged, known=known,
    )
    return Item(
        repo=repo, kind=kind, path=path, class_=class_, age_s=age_s, action=action,
        owner=owner_bot(branch), clone=clone, branch=branch, worktree=worktree,
        git_merged=git_merged and branch not in DEFAULT_NAMES,
        dirty=dirty, delete_branch=bool(branch) and branch not in DEFAULT_NAMES and kind != "clone",
    )


def classify_repo(clone: Path, m: dict, *, now: float, window: float,
                  open_prs: set[str] | None, include_unmerged: bool) -> list[Item]:
    repo = clone.name
    main = default_branch(clone)
    checked: dict[str, Path] = {}
    items: list[Item] = []
    linked: list[Path] = []
    for entry in worktree_entries(clone):
        raw = entry.get("worktree") or ""
        if not raw:
            continue
        path = Path(raw)
        try:
            if path.resolve() == clone.resolve():
                continue
        except OSError:
            continue
        if not path.is_dir():
            continue
        branch = str(entry.get("branch") or "").removeprefix("refs/heads/")
        if "detached" in entry:
            branch = ""
        locked = "locked" in entry
        rev = branch or str(entry.get("HEAD") or "HEAD")
        if branch:
            checked[branch] = path
        item = _make_item(
            repo=repo, kind="worktree", path=str(path.resolve()), clone=clone, branch=branch,
            worktree=path.resolve(), now=now, window=window, m=m, open_prs=open_prs,
            include_unmerged=include_unmerged, locked=locked, rev=rev, place_path=path.resolve(),
        )
        if item is not None:
            items.append(item)
            linked.append(path.resolve())
    head = git(clone, "rev-parse", "--abbrev-ref", "HEAD")
    head_name = head.stdout.strip() if _ok(head) else ""
    if head_name and head_name != "HEAD":
        # Checked out here (canonical or this extra clone). One row, not a second branch row.
        checked.setdefault(head_name, clone)
    for branch in local_branches(clone):
        if branch == main or branch in checked:
            continue
        item = _make_item(
            repo=repo, kind="branch", path=branch, clone=clone, branch=branch, worktree=None,
            now=now, window=window, m=m, open_prs=open_prs, include_unmerged=include_unmerged,
            locked=False, rev=branch, place_path=None,
        )
        if item is not None:
            items.append(item)
    if canonical_checkout(clone, m):
        return items
    named = excepted_checkout(clone, m)
    rev = "HEAD" if not head_name or head_name == "HEAD" else head_name
    clone_item = _make_item(
        repo=repo, kind="clone", path=str(clone.resolve()), clone=clone,
        branch="" if rev == "HEAD" else rev, worktree=clone.resolve(), now=now, window=window,
        m=m, open_prs=open_prs, include_unmerged=include_unmerged, locked=False, rev=rev,
        place_path=clone.resolve(),
    )
    if clone_item is None:
        # HEAD is the default branch. The directory is still an extra clone.
        when = commit_time(clone, "HEAD")
        age_s = _age(now, when, clone)
        recent = age_s < window
        is_protected = protected(m, clone.resolve(), "")
        misplaced = misplaced_path(clone.resolve(), m)
        found = dirty_paths(clone)
        dirty = True if found is None else bool(found[0] or found[1])
        git_name = "merged"
        class_ = _layer_class(git_name, is_protected=is_protected, recent=recent, misplaced=misplaced)
        pr_unknown = open_prs is None
        # A default-branch checkout is an open PR only when some other branch of
        # this clone is. Those branches have their own rows and block deletion below.
        action = _action_for(
            class_, dirty=dirty, open_pr=False, pr_unknown=pr_unknown, locked=False,
            include_unmerged=include_unmerged, known=found is not None,
        )
        clone_item = Item(
            repo=repo, kind="clone", path=str(clone.resolve()), class_=class_, age_s=age_s,
            action=action, owner="", clone=clone, branch="", worktree=clone.resolve(),
            git_merged=False, dirty=dirty, delete_branch=False,
        )
    held = [item for item in items if item.action != "would-delete"]
    if held and clone_item.action == "would-delete":
        clone_item.action = "keep"
        clone_item.reason = "holds work that stays"
    if named:
        _mark_named(clone_item)
    clone_item.extra_worktrees = linked
    items.append(clone_item)
    return items


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_") or "ref"


def _bundle(repo: Path, rev: str, dest: Path) -> None:
    if dest.is_file():
        verified = git(repo, "bundle", "verify", str(dest), timeout=120)
        if _ok(verified):
            return
    dest.parent.mkdir(parents=True, exist_ok=True)
    created = git(repo, "bundle", "create", str(dest), rev, timeout=120)
    if not _ok(created):
        detail = (created.stderr.strip() if created else "bundle create failed")
        raise SweepError(detail[:300])
    verified = git(repo, "bundle", "verify", str(dest), timeout=120)
    if not _ok(verified):
        raise SweepError("git bundle verify failed")


def _archive_dirty(worktree: Path, stem: Path) -> None:
    found = dirty_paths(worktree)
    if not found:
        return
    tracked, untracked = found
    if tracked:
        diff = git(worktree, "diff", "HEAD")
        if not _ok(diff):
            raise SweepError("git diff HEAD failed")
        stem.with_suffix(".patch").write_text(diff.stdout)
    if untracked:
        archive = stem.parent / f"{stem.name}-untracked.tar"
        with tarfile.open(archive, "w") as tar:
            for rel in untracked:
                target = worktree / rel
                if target.exists():
                    tar.add(target, arcname=rel, recursive=True)


def move_to_trash(src: Path, trash: Path) -> Path:
    trash.mkdir(parents=True, exist_ok=True)
    dest = trash / src.name
    n = 0
    while dest.exists():
        n += 1
        dest = trash / f"{src.name}-{n}"
    proc = run(["mv", str(src), str(dest)], timeout=120)
    if not _ok(proc):
        detail = proc.stderr.strip() if proc else "mv failed"
        raise SweepError(detail[:300] or "mv failed")
    return dest


def delete_local_branch(repo: Path, branch: str) -> None:
    if branch in DEFAULT_NAMES:
        return
    proc = git(repo, "branch", "-D", branch)
    if _ok(proc):
        return
    detail = (proc.stderr if proc else "") + (proc.stdout if proc else "")
    if "not found" in detail:
        return
    raise SweepError(detail.strip()[:300] or f"could not delete {branch}")


def delete_remote_branch(repo: Path, branch: str) -> str | None:
    """Delete `branch` on Origin and GitHub remotes. Empty string when there is nothing to do."""
    if branch in DEFAULT_NAMES:
        return None
    proc = git(repo, "config", "--get-regexp", r"^remote\..*\.url$")
    if proc is None:
        return "could not read remotes"
    if proc.returncode == 1:
        return None
    if proc.returncode != 0:
        return "could not read remotes"
    errors = []
    for line in proc.stdout.splitlines():
        key, _, url = line.partition(" ")
        name = key[len("remote."):-len(".url")] if key.startswith("remote.") else ""
        if not name or not url:
            continue
        parsed = forge_slug(url.strip())
        if parsed is None:
            continue
        listed = git(repo, "ls-remote", "--heads", name, f"refs/heads/{branch}", timeout=30)
        if not _ok(listed):
            errors.append(f"{name}: could not list heads")
            continue
        if not listed.stdout.strip():
            continue
        deleted = git(repo, "push", name, "--delete", branch, timeout=60)
        if _ok(deleted):
            continue
        detail = ((deleted.stderr if deleted else "") + (deleted.stdout if deleted else "")).strip()
        if "remote ref does not exist" in detail:
            continue
        errors.append(f"{name}: {detail[:160]}")
    return "; ".join(errors) or None


def forge_slug(url: str) -> tuple[str, str] | None:
    """('origin'|'github', 'owner/repo') for a remote URL this sweep knows."""
    text = url.strip().rstrip("/")
    if text.endswith(".git"):
        text = text[:-4]
    host = ""
    path = ""
    matched = re.match(r"git@([^:]+):(.+)$", text)
    if matched:
        host, path = matched.group(1), matched.group(2)
    else:
        matched = re.match(r"(?:ssh|https?)://(?:[^@/]+@)?([^/]+)/(.+)$", text)
        if not matched:
            return None
        host, path = matched.group(1), matched.group(2)
    parts = [part for part in path.split("/") if part]
    host = host.lower()
    if host.endswith("github.com") and len(parts) >= 2:
        return "github", f"{parts[0]}/{parts[1]}"
    if "cursor.com" in host:
        if parts and parts[0] == "codebase":
            parts = parts[1:]
        if len(parts) >= 2:
            return "origin", f"{parts[0]}/{parts[1]}"
    return None


def _branches_from_json(text: str) -> set[str] | None:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    rows = data
    if isinstance(data, dict):
        for key in ("items", "changes", "pullRequests", "data"):
            if isinstance(data.get(key), list):
                rows = data[key]
                break
        else:
            return None
    if not isinstance(rows, list):
        return None
    found: set[str] = set()
    for row in rows:
        if isinstance(row, str) and row:
            found.add(row.removeprefix("refs/heads/"))
            continue
        if not isinstance(row, dict):
            continue
        for key in ("headRefName", "headRef", "headBranch", "branch"):
            value = row.get(key)
            if isinstance(value, str) and value:
                found.add(value.removeprefix("refs/heads/"))
                break
    return found


def _list_prs(cmd: list[str]) -> set[str] | None:
    proc = run(cmd, timeout=60)
    if not _ok(proc):
        return None
    found = _branches_from_json(proc.stdout)
    if found is None:
        return None
    if len(found) >= PR_LIST_LIMIT:
        return None
    return found


def live_open_prs(repo: Path) -> set[str] | None:
    """Open or draft PR heads for this clone's Origin and GitHub remotes.

    None when a forge remote exists but its list could not be read (fail closed).
    An empty set when the clone has no Origin or GitHub remote.
    """
    proc = git(repo, "config", "--get-regexp", r"^remote\..*\.url$")
    if proc is None or proc.returncode != 0:
        return set()
    origin_slug = github_slug = None
    for line in proc.stdout.splitlines():
        _key, _, url = line.partition(" ")
        parsed = forge_slug(url.strip()) if url else None
        if parsed is None:
            continue
        forge, slug = parsed
        if forge == "origin" and origin_slug is None:
            origin_slug = slug
        elif forge == "github" and github_slug is None:
            github_slug = slug
    found: set[str] = set()
    if origin_slug:
        if shutil.which("origin") is None:
            return None
        for state in ("open", "draft"):
            listed = _list_prs([
                "origin", "pr", "list", "-R", origin_slug, "--state", state,
                "--json", "headRef", "--limit", str(PR_LIST_LIMIT),
            ])
            if listed is None:
                return None
            found |= listed
    if github_slug:
        if shutil.which("gh") is None:
            return None
        listed = _list_prs([
            "gh", "pr", "list", "-R", github_slug, "--state", "open",
            "--json", "headRefName", "--limit", str(PR_LIST_LIMIT),
        ])
        if listed is None:
            return None
        found |= listed
    return found


def _archive_item(item: Item, day_dir: Path) -> None:
    sha = git(item.clone, "rev-parse", "--verify", item.branch or "HEAD")
    if not _ok(sha):
        raise SweepError("could not resolve head")
    short = sha.stdout.strip()[:12]
    label = _safe(item.branch or item.kind)
    if item.kind == "clone":
        dest = day_dir / f"{_safe(item.repo)}-clone-{short}.bundle"
        _bundle(item.clone, "--all", dest)
    else:
        dest = day_dir / f"{_safe(item.repo)}-{label}-{short}.bundle"
        _bundle(item.clone, item.branch or "HEAD", dest)
    if item.dirty and item.worktree is not None:
        _archive_dirty(item.worktree, dest.with_suffix(""))
    for extra in item.extra_worktrees:
        if extra.exists():
            found = dirty_paths(extra)
            if found and (found[0] or found[1]):
                _archive_dirty(extra, day_dir / f"{_safe(item.repo)}-{_safe(extra.name)}-{short}")


def _retires_remote(item: Item) -> bool:
    """Merged and superseded branches leave the remotes after the bundle verifies."""
    if not item.branch or item.branch in DEFAULT_NAMES:
        return False
    return item.git_merged or item.class_ == "superseded"


def apply_item(item: Item, *, day_dir: Path, trash: Path,
               remote_delete) -> None:
    if item.action != "would-delete":
        return
    try:
        _archive_item(item, day_dir)
        if _retires_remote(item):
            err = remote_delete(item.clone, item.branch)
            if err:
                raise SweepError(err)
        if item.kind == "clone":
            for extra in item.extra_worktrees:
                if extra.exists():
                    move_to_trash(extra, trash)
            if item.worktree and item.worktree.exists():
                move_to_trash(item.worktree, trash)
        elif item.kind == "worktree" and item.worktree and item.worktree.exists():
            move_to_trash(item.worktree, trash)
            pruned = git(item.clone, "worktree", "prune")
            if not _ok(pruned):
                raise SweepError("git worktree prune failed")
        if item.delete_branch and item.kind != "clone":
            delete_local_branch(item.clone, item.branch)
        item.action = "deleted"
    except (SweepError, OSError) as exc:
        item.action = "failed"
        item.reason = str(exc)[:300]


def decide_exit(items: list[Item]) -> tuple[int, list[str], list[str]]:
    owners: list[str] = []
    guru: list[str] = []
    for item in items:
        if item.action in ("failed", "keep-pr-unknown", "keep-locked", "keep-unknown"):
            guru.append(f"{item.path} ({item.action}{': ' + item.reason if item.reason else ''})")
        report = item.action in ("keep-unmerged", "keep-dirty")
        if report and item.owner:
            owners.append(item.owner)
        elif report:
            guru.append(f"{item.branch or item.path} (unmerged, no owner prefix)")
    owners = sorted(set(owners))
    if guru:
        return 3, owners, guru
    if owners:
        return 2, owners, []
    return 0, [], []


@dataclass
class SweepResult:
    exit_code: int
    rows: list[dict]
    owners: list[str]
    guru: list[str]
    record: Path | None = None

    def plain(self) -> str:
        return "".join(format_row(row) + "\n" for row in self.rows)

    def json_text(self) -> str:
        payload = [{key: row[key] for key in PUBLIC_FIELDS} for row in self.rows]
        return json.dumps(payload, indent=2) + "\n"


def selector_matches(item: Item, token: str) -> bool:
    """True when `token` is this item's branch name or its path."""
    text = token.strip()
    if text.endswith("/") and len(text) > 1:
        text = text[:-1]
    if not text:
        return False
    if item.branch and text.removeprefix("refs/heads/") == item.branch:
        return True
    if text == item.path:
        return True
    if item.kind == "branch":
        return False
    if "/" not in text and "\\" not in text and Path(item.path).name == text:
        return True
    try:
        wanted = hygiene.expand(text)
    except OSError:
        return False
    try:
        if Path(item.path).resolve() == wanted:
            return True
    except OSError:
        pass
    if item.worktree is not None:
        try:
            return item.worktree.resolve() == wanted
        except OSError:
            return False
    return False


def item_selected(item: Item, only: list[str], exclude: list[str]) -> bool:
    """`--exclude` wins. Empty `--only` leaves every item that is not excluded."""
    if only and not any(selector_matches(item, token) for token in only):
        return False
    if any(selector_matches(item, token) for token in exclude):
        return False
    return True


def _selectors(values: list[str] | None) -> list[str]:
    return [token.strip() for token in (values or []) if token and token.strip()]


def sweep(m: dict, *, older_than: str = "7d", apply: bool = False,
          include_unmerged: bool = False, now: float | None = None,
          trash_dir: Path | None = None, record_path: Path | None = None,
          open_pr_query=None, remote_delete=None,
          only: list[str] | None = None, exclude: list[str] | None = None) -> SweepResult:
    """Classify, and when `apply` is set, retire eligible items. Dry run by default.

    `only` and `exclude` are paths or branch names. They limit the rows in a
    dry run and the items `--apply` retires. A token in both lists excludes.
    """
    only_sel = _selectors(only)
    exclude_sel = _selectors(exclude)
    window = parse_older_than(older_than)
    now = time.time() if now is None else now
    trash = trash_dir or (Path.home() / ".Trash")
    query = open_pr_query if open_pr_query is not None else live_open_prs
    deleter = remote_delete if remote_delete is not None else delete_remote_branch
    pr_cache: dict[Path, set[str] | None] = {}

    def cached(clone: Path) -> set[str] | None:
        key = clone.resolve()
        if key not in pr_cache:
            pr_cache[key] = query(clone)
        return pr_cache[key]

    items: list[Item] = []
    for clone in discover_clones(m):
        items.extend(classify_repo(
            clone, m, now=now, window=window, open_prs=cached(clone),
            include_unmerged=include_unmerged,
        ))
    items.sort(key=lambda item: (item.repo, {"worktree": 0, "branch": 1, "clone": 2}.get(item.kind, 9), item.path))
    if only_sel or exclude_sel:
        items = [item for item in items if item_selected(item, only_sel, exclude_sel)]
    if apply:
        archive = hygiene.expand(str((m.get("paths") or {}).get("archive") or ""))
        if not str((m.get("paths") or {}).get("archive") or ""):
            for item in items:
                if item.action == "would-delete":
                    item.action = "failed"
                    item.reason = "manifest paths.archive is not set"
        else:
            day = time.strftime("%Y%m%d", time.localtime(now))
            day_dir = archive / "git-bundles" / day
            for item in sorted(items, key=lambda it: {"worktree": 0, "branch": 1, "clone": 2}.get(it.kind, 9)):
                apply_item(item, day_dir=day_dir, trash=trash, remote_delete=deleter)
    exit_code, owners, guru = decide_exit(items)
    rows = [item.row() for item in items]
    record = None
    if record_path is not None:
        record_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "ran_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)),
            "older_than": older_than,
            "apply": apply,
            "include_unmerged": include_unmerged,
            "only": only_sel,
            "exclude": exclude_sel,
            "exit": exit_code,
            "owners": owners,
            "guru": guru,
            "rows": rows,
        }
        record_path.write_text(json.dumps(payload, indent=2) + "\n")
        record = record_path
    return SweepResult(exit_code=exit_code, rows=rows, owners=owners, guru=guru, record=record)
