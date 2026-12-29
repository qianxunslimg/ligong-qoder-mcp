from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from .jobs import atomic_write_json, is_pid_alive, read_job_meta

DEFAULT_WORKTREE_ROOT = Path(
    os.environ.get("QODER_MCP_WORKTREE_ROOT", str(Path.home() / ".cache/qoder-mcp/worktrees"))
).expanduser()


async def run_simple_cmd(
    cmd: list[str],
    cwd: str | None = None,
    timeout: float = 30.0,
    *,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=cwd, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        if proc.returncode is None:
            proc.kill()
        await proc.communicate()
        if isinstance(exc, asyncio.CancelledError):
            raise
        return -1, "", f"Command timed out after {timeout}s: {cmd[0]}"
    return (
        proc.returncode if proc.returncode is not None else -1,
        stdout_b.decode("utf-8", errors="replace"),
        stderr_b.decode("utf-8", errors="replace"),
    )


async def run_simple_cmd_bytes(
    cmd: list[str],
    cwd: str | None = None,
    timeout: float = 30.0,
    *,
    stdin: bytes | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=cwd,
        env=env,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        if stdin is not None:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(stdin), timeout=timeout)
        else:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        if proc.returncode is None:
            proc.kill()
        await proc.communicate()
        if isinstance(exc, asyncio.CancelledError):
            raise
        return -1, b"", f"Command timed out after {timeout}s: {cmd[0]}".encode()
    return (
        proc.returncode if proc.returncode is not None else -1,
        stdout_b,
        stderr_b,
    )


async def _git(cwd: str, *args: str, **kwargs: Any) -> str:
    rc, out, err = await run_simple_cmd(["git", *args], cwd=cwd, **kwargs)
    if rc:
        raise RuntimeError(err.strip() or out.strip() or f"git {args[0]} failed ({rc})")
    return out.removesuffix("\n")


async def _git_bytes(cwd: str, *args: str, timeout: float = 30.0) -> bytes:
    rc, out, err = await run_simple_cmd_bytes(["git", *args], cwd=cwd, timeout=timeout)
    if rc:
        raise RuntimeError(
            err.decode("utf-8", errors="replace").strip()
            or out.decode("utf-8", errors="replace").strip()
            or f"git {args[0]} failed ({rc})"
        )
    return out


async def get_git_toplevel(path: str) -> str | None:
    rc, out, _ = await run_simple_cmd(["git", "rev-parse", "--show-toplevel"], cwd=path, timeout=10.0)
    return out.removesuffix("\n") if rc == 0 and out else None


async def get_head_commit(path: str) -> str | None:
    rc, out, _ = await run_simple_cmd(["git", "rev-parse", "--verify", "HEAD"], cwd=path, timeout=10.0)
    return out.strip() if rc == 0 and out else None


def resolve_managed_repo_dir(cwd: str) -> str:
    """Return the original repository directory when cwd is inside a managed worktree."""
    try:
        root = Path(cwd).expanduser().resolve()
    except (OSError, RuntimeError):
        return cwd
    for candidate in (root, *root.parents):
        markers = [candidate / ".ligong-worktree.json"]
        git_marker = candidate / ".git"
        try:
            if git_marker.is_file():
                gitdir_line = git_marker.read_text(encoding="utf-8", errors="replace").strip()
                if gitdir_line.startswith("gitdir:"):
                    gitdir = Path(gitdir_line.split(":", 1)[1].strip())
                    if not gitdir.is_absolute():
                        gitdir = candidate / gitdir
                    markers.append(gitdir.resolve() / "ligong.json")
        except (OSError, ValueError):
            pass
        for marker in markers:
            try:
                if not marker.is_file():
                    continue
                info = json.loads(marker.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            repo = info.get("repo") if isinstance(info, dict) else None
            if isinstance(repo, str) and repo.strip():
                return repo
    return cwd


def sanitize_slug(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", name.strip()).strip("-.")
    return slug[:48].rstrip("-.") or uuid.uuid4().hex[:8]


async def _manifest_path(wt: str) -> Path:
    admin = Path(await _git(wt, "rev-parse", "--absolute-git-dir"))
    return admin / "ligong.json"


MAX_DIRTY_FILE_COUNT = 2000
MAX_UNTRACKED_FILE_BYTES = 20 * 1024 * 1024
MAX_UNTRACKED_TOTAL_BYTES = 100 * 1024 * 1024

_IN_PROGRESS_GIT_MARKERS = (
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "rebase-merge",
    "rebase-apply",
)


def _repo_lock_path(repo_dir: str) -> Path:
    canonical = str(Path(repo_dir).expanduser().resolve())
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    lock_root = Path(
        os.environ.get(
            "QODER_MCP_REPO_LOCK_ROOT",
            str(Path.home() / ".cache/qoder-mcp/repo-locks"),
        )
    ).expanduser()
    return lock_root / f"repo-{digest}.lock"


@asynccontextmanager
async def _repo_lock(repo_dir: str) -> AsyncIterator[Path]:
    """Serialize target-repository baseline capture and landing across processes."""
    import fcntl

    lock_path = _repo_lock_path(repo_dir)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(0.02)
        try:
            yield lock_path
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _parse_porcelain_z(raw: bytes) -> list[tuple[str, str]]:
    tokens = raw.split(b"\0")
    entries: list[tuple[str, str]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token:
            continue
        status = token[:2].decode("ascii", errors="replace")
        path = os.fsdecode(token[3:]) if len(token) > 3 else ""
        entries.append((status, path))
        if "R" in status or "C" in status:
            index += 1
    return entries


def _has_hidden_index_flags(ls_files_v: str) -> bool:
    for line in ls_files_v.splitlines():
        if not line:
            continue
        tag = line[0]
        if tag.islower() or tag == "S":
            return True
    return False


async def _gitlink_entries(repo: str) -> list[tuple[str, str]]:
    rc, out, err = await run_simple_cmd_bytes(["git", "ls-files", "--stage", "-z"], cwd=repo)
    if rc:
        raise RuntimeError(
            err.decode("utf-8", errors="replace").strip()
            or f"git ls-files --stage failed ({rc})"
        )
    links: list[tuple[str, str]] = []
    for entry in out.split(b"\0"):
        if not entry:
            continue
        meta, sep, path = entry.partition(b"\t")
        if not sep:
            continue
        parts = meta.split()
        if len(parts) >= 3 and parts[0] == b"160000":
            links.append((parts[1].decode("ascii"), os.fsdecode(path)))
    return links


async def _reject_dirty_submodules(repo: str) -> None:
    for expected_sha, rel_path in await _gitlink_entries(repo):
        sub = Path(repo) / rel_path
        if not (sub / ".git").exists():
            raise ValueError(f"Target repository has an uninitialized submodule: {rel_path}")
        sub_head = await _git(str(sub), "rev-parse", "--verify", "HEAD")
        if sub_head != expected_sha:
            raise ValueError(f"Target repository has a dirty submodule: {rel_path}")
        sub_status = await _git(str(sub), "status", "--porcelain", "--untracked-files=all")
        if sub_status.strip():
            raise ValueError(f"Target repository has a dirty submodule: {rel_path}")


async def _require_ancestor(cwd: str, ancestor: str, descendant: str, message: str) -> None:
    rc, _, _ = await run_simple_cmd(
        ["git", "merge-base", "--is-ancestor", ancestor, descendant], cwd=cwd
    )
    if rc != 0:
        raise ValueError(message)


async def capture_repo_baseline(repo_dir: str) -> dict[str, Any]:
    """Capture immutable (H, B, S) identities for a target repository working tree."""
    root = await get_git_toplevel(str(Path(repo_dir).expanduser().resolve()))
    if not root:
        raise ValueError("Target directory is not a Git repository")
    repo = str(Path(root).resolve())
    async with _repo_lock(repo):
        admin = Path(await _git(repo, "rev-parse", "--absolute-git-dir"))
        if any((admin / marker).exists() for marker in _IN_PROGRESS_GIT_MARKERS):
            raise ValueError("Target repository has a Git operation in progress")
        if await _git(repo, "ls-files", "--unmerged"):
            raise ValueError("Target repository has unresolved merge conflicts")
        target = await _git(repo, "symbolic-ref", "--quiet", "HEAD")
        base_commit = await _git(repo, "rev-parse", "--verify", "HEAD")
        rc, status_raw, status_err = await run_simple_cmd_bytes(
            ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"], cwd=repo
        )
        if rc:
            raise RuntimeError(
                status_err.decode("utf-8", errors="replace").strip()
                or f"git status failed ({rc})"
            )
        entries = _parse_porcelain_z(status_raw)
        await _reject_dirty_submodules(repo)
        if not entries:
            base_tree = await _git(repo, "rev-parse", "HEAD^{tree}")
            return {
                "base_commit": base_commit,
                "base_tree": base_tree,
                "worker_base_commit": base_commit,
                "inherited_dirty": False,
                "target": target,
            }
        if len(entries) > MAX_DIRTY_FILE_COUNT:
            raise ValueError(
                f"Target repository has too many dirty files to inherit: "
                f"{len(entries)} exceeds limit {MAX_DIRTY_FILE_COUNT}"
            )
        total_untracked = 0
        for status_code, rel_path in entries:
            if status_code != "??":
                continue
            candidate = Path(repo) / rel_path
            try:
                st = os.lstat(candidate)
            except OSError as exc:
                raise ValueError(
                    f"Cannot inspect untracked path {rel_path!r}: {exc}"
                ) from exc
            if stat.S_ISDIR(st.st_mode):
                if (candidate / ".git").exists():
                    raise ValueError(
                        f"Target repository contains an embedded Git repository: {rel_path}"
                    )
                raise ValueError(
                    "Target repository contains an untracked directory that cannot be inherited: "
                    f"{rel_path}"
                )
            size = st.st_size
            if size > MAX_UNTRACKED_FILE_BYTES:
                raise ValueError(
                    f"Untracked file {rel_path!r} is too large to inherit: "
                    f"{size} bytes exceeds limit {MAX_UNTRACKED_FILE_BYTES} bytes"
                )
            total_untracked += size
            if total_untracked > MAX_UNTRACKED_TOTAL_BYTES:
                raise ValueError(
                    f"Untracked files are too large to inherit: "
                    f"{total_untracked} bytes exceeds limit {MAX_UNTRACKED_TOTAL_BYTES} bytes"
                )
        base_tree = (await snapshot(repo))["tree"]
        worker_base = await _git(
            repo,
            "commit-tree",
            base_tree,
            "-p",
            base_commit,
            "-m",
            "worktree baseline",
            env={
                **os.environ,
                "GIT_AUTHOR_NAME": "ligong",
                "GIT_AUTHOR_EMAIL": "ligong@local",
                "GIT_COMMITTER_NAME": "ligong",
                "GIT_COMMITTER_EMAIL": "ligong@local",
            },
        )
        return {
            "base_commit": base_commit,
            "base_tree": base_tree,
            "worker_base_commit": worker_base,
            "inherited_dirty": worker_base != base_commit,
            "target": target,
        }


async def create_worktree(
    repo_root: str,
    task_id: str,
    worktree_name: str | None = None,
    *,
    require_review: bool = False,
    baseline: dict[str, Any] | None = None,
) -> tuple[str, str]:
    slug = sanitize_slug(worktree_name or task_id)
    repo_root = str(Path(repo_root).resolve())
    if baseline is None:
        baseline = await capture_repo_baseline(repo_root)
    wt = (DEFAULT_WORKTREE_ROOT / sanitize_slug(Path(repo_root).name) / slug).absolute()
    wt.parent.mkdir(parents=True, exist_ok=True)
    branch = f"ligong/{slug}"
    target = await _git(repo_root, "symbolic-ref", "--quiet", "HEAD")
    baseline_target = baseline.get("target")
    if baseline_target and target != baseline_target:
        raise ValueError(f"Target branch changed. Expected {baseline_target}")
    worker_base = str(baseline["worker_base_commit"])
    await _git(repo_root, "worktree", "add", "-b", branch, str(wt), worker_base)
    path = str(wt.resolve())
    # The private Git admin directory is outside the diff and follows worktree removal.
    manifest: dict[str, Any] = {
        "repo": repo_root,
        "path": path,
        "branch": branch,
        "target": target,
        "base": baseline["base_commit"],
        "base_tree": baseline["base_tree"],
        "worker_base": worker_base,
        "inherited_dirty": bool(baseline.get("inherited_dirty")),
        "task_id": task_id,
        "created_by": task_id,
    }
    if require_review:
        manifest["review"] = None
    atomic_write_json(await _manifest_path(path), manifest)
    return path, branch


@asynccontextmanager
async def _worktree_lock(wt: str) -> AsyncIterator[Path]:
    """Serialize writers, review, merge and removal across CLI and MCP processes."""
    import fcntl

    wt = str(Path(wt).expanduser().resolve())
    if not (Path(wt) / ".git").is_file():
        raise ValueError("Expected a linked worktree root")
    manifest = await _manifest_path(wt)
    if not manifest.is_file():
        raise ValueError("Missing Ligong worktree metadata. Review the legacy worktree manually.")
    # Never lock the JSON itself: atomic replacement would change its inode.
    with manifest.with_suffix(".lock").open("a") as guard:
        try:
            fcntl.flock(guard.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Worktree is busy. Wait for the current task or stop it first.") from exc
        yield manifest


async def _identity(
    repo_dir: str, worktree_path: str, branch: str | None, *, claimant: str | None = None
) -> dict[str, Any]:
    repo = await get_git_toplevel(str(Path(repo_dir).expanduser().resolve()))
    wt = str(Path(worktree_path).expanduser().resolve())
    if not repo or wt == repo or not (Path(wt) / ".git").is_file():
        raise ValueError("Expected a separate linked worktree and its target repository")
    if await get_git_toplevel(wt) != wt:
        raise ValueError("Specify the exact worktree root")
    common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
    if Path(await _git(repo, *common)).resolve() != Path(await _git(wt, *common)).resolve():
        raise ValueError("Worktree belongs to another repository")
    manifest = await _manifest_path(wt)
    registered = Path((manifest.parent / "gitdir").read_text().removesuffix("\n")).resolve()
    actual = await _git(wt, "symbolic-ref", "--quiet", "HEAD")
    managed_prefixes = ("refs/heads/qoder/", "refs/heads/ligong/")
    if registered != Path(wt) / ".git" or not actual.startswith(managed_prefixes):
        raise ValueError("Not a registered Ligong worktree")
    actual = actual.removeprefix("refs/heads/")
    if branch is not None and actual != branch:
        raise ValueError(f"Branch mismatch: {actual} is checked out, requested {branch}")
    if not manifest.is_file():
        raise ValueError("Missing Ligong worktree metadata. Review the legacy worktree manually.")
    info = json.loads(manifest.read_text())
    if (info["repo"], info["path"], info["branch"]) != (repo, wt, actual):
        raise ValueError("Worktree does not match its original repository, path and branch")
    if "review" in info and info["task_id"] != claimant:
        owner = read_job_meta(info["task_id"])
        if owner and owner.get("status") == "running" and is_pid_alive(owner.get("pid")):
            raise ValueError(
                "Task is still running. Wait for it or stop it before merging or cleaning."
            )
    return info


@asynccontextmanager
async def claim_worktree(
    cwd: str, task_id: str, *, required: bool
) -> AsyncIterator[dict[str, Any] | None]:
    """Resolve a resume from any subdirectory before changing the task owner."""
    root = Path(cwd).resolve()
    if not required:
        for parent in (root, *root.parents):
            if (parent / ".git").exists():
                root = parent
                break
        if not (root / ".git").is_file() or not (await _manifest_path(str(root))).is_file():
            yield None
            return
    async with _worktree_lock(str(root)) as manifest:
        data = json.loads(manifest.read_text())
        await _identity(data["repo"], str(root), data["branch"], claimant=task_id)
        if required and data["task_id"] != task_id:
            raise ValueError("Task no longer owns this worktree")
        prev_review = data.get("review")
        reviewed_tree = prev_review.get("tree") if isinstance(prev_review, dict) else None
        had_review = bool(prev_review)
        data.update(task_id=task_id, review=None)
        atomic_write_json(manifest, data)
        yield {**data, "_had_review": had_review, "reviewed_tree": reviewed_tree}


async def snapshot(wt: str) -> dict[str, str]:
    """Capture the tree git add -A would commit without changing the real index."""
    if await _git(wt, "ls-files", "--unmerged"):
        raise ValueError("Resolve index conflicts before taking a review snapshot")
    admin = (await _manifest_path(wt)).parent
    with tempfile.TemporaryDirectory(dir=admin) as tmp:
        index = Path(tmp) / "index"
        # Preserve index mtime (copy2) so Git's racy-git detection matches the real index.
        shutil.copy2(admin / "index", index)
        env = dict(os.environ, GIT_INDEX_FILE=str(index))
        head = await _git(wt, "rev-parse", "--verify", "HEAD")
        await _git(wt, "add", "-A", env=env)
        tree = await _git(wt, "write-tree", env=env)
        return {"head": head, "tree": tree}


async def finish_review(wt: str, task_id: str, review: dict[str, str]) -> None:
    manifest = await _manifest_path(wt)
    data = json.loads(manifest.read_text())
    if data["task_id"] != task_id:
        raise ValueError("Another task took ownership of this worktree")
    data["review"] = review
    atomic_write_json(manifest, data)


def _format_untracked_previews(git_root: str, untracked_paths: list[str], budget: int) -> list[str]:
    sections: list[str] = []
    for rel_path in untracked_paths:
        if budget <= 0:
            break
        path = Path(git_root) / rel_path
        try:
            if path.is_symlink():
                text = "symlink -> " + os.readlink(path)
            else:
                if not stat.S_ISREG(path.lstat().st_mode) or not path.resolve().is_relative_to(
                    git_root
                ):
                    continue
                flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK
                with os.fdopen(os.open(path, flags), "rb") as fh:
                    data = fh.read(budget + 8192)
                if b"\0" in data[:8192]:
                    continue
                text = data.decode("utf-8", errors="replace")
        except OSError:
            continue
        block = f"=== New Untracked File: {rel_path} ===\n{text}"
        if len(block) > budget:
            block = block[:budget] + "\n... [truncated] ..."
        sections.append(block)
        budget -= len(block)
    return sections


async def direct_baseline(cwd: str) -> tuple[str | None, set[str]]:
    root = await get_git_toplevel(cwd)
    if not root:
        return None, set()
    rc, out, _ = await run_simple_cmd(["git", "rev-parse", "--verify", "HEAD"], cwd=root)
    if rc:
        # Unborn branch: compare against Git's empty tree.
        base = await _git(root, "hash-object", "-t", "tree", os.devnull)
    else:
        base = out.strip()
    tracked = await _git(root, "diff", "--no-renames", "--name-only", "-z", base, "--")
    new = await _git(root, "ls-files", "--others", "--exclude-standard", "-z")
    return base, set(filter(None, (tracked + new).split("\0")))


async def collect_git_changes(
    exec_cwd: str,
    max_diff_chars: int | None = 20000,
    *,
    base: str | None = None,
    tree: str | None = None,
    exclude: set[str] | None = None,
) -> tuple[str, str, str]:
    root = await get_git_toplevel(exec_cwd)
    if not root:
        if base:
            raise RuntimeError("Git worktree disappeared while collecting changes")
        return "", "", ""
    exclude = exclude or set()
    revisions = [base or "HEAD"] + ([tree] if tree else [])
    paths = ["--", *(f":(exclude,literal){name}" for name in sorted(exclude))]
    diff_args = ["--no-ext-diff", "--no-textconv", *revisions, *paths]
    diff = ("-c", "core.quotepath=false", "diff")
    status = await _git(root, *diff, "--name-status", *diff_args)
    stat_out = await _git(root, *diff, "--stat", *diff_args)
    diff_out = await _git(root, *diff, *diff_args)
    sections = [diff_out] if diff_out else []
    if not tree:
        raw = await _git(root, "ls-files", "--others", "--exclude-standard", "-z")
        untracked = [name for name in raw.split("\0") if name and name not in exclude]
        status = "\n".join(filter(None, [status, *(f"?? {f}" for f in untracked)]))
        sections.extend(
            _format_untracked_previews(
                root,
                untracked,
                (max_diff_chars if max_diff_chars is not None else 20000) - len(diff_out),
            )
        )
    combined = "\n\n".join(sections)
    if max_diff_chars is not None and len(combined) > max_diff_chars:
        combined = combined[:max_diff_chars] + f"\n\n... [truncated: limit {max_diff_chars}] ..."
    return status, stat_out, combined


async def _base_tree_for_info(wt: str, info: dict[str, Any]) -> str:
    base_tree = info.get("base_tree")
    if base_tree:
        return str(base_tree)
    return await _git(wt, "rev-parse", f"{info['base']}^{{tree}}")


async def review_worktree(
    repo_dir: str,
    worktree_path: str,
    branch: str,
    task_id: str,
) -> dict[str, Any]:
    """Refresh the exact candidate tree without modifying the index or rewriting task history."""
    async with _worktree_lock(worktree_path):
        info = await _identity(repo_dir, worktree_path, branch)
        if info["task_id"] != task_id:
            raise ValueError("Task no longer owns this worktree")
        wt = info["path"]
        worker_base = str(info.get("worker_base") or info["base"])
        await _require_ancestor(
            wt,
            worker_base,
            "HEAD",
            "Worktree HEAD no longer descends from its worker baseline",
        )
        base_tree = await _base_tree_for_info(wt, info)
        review = await snapshot(wt)
        status, stat_out, diff = await collect_git_changes(
            wt, max_diff_chars=None, base=base_tree, tree=review["tree"]
        )
        await finish_review(wt, task_id, review)
        return {
            "ok": True,
            "task_id": task_id,
            "repo_dir": info["repo"],
            "worktree_path": wt,
            "branch": branch,
            "base_commit": info["base"],
            "base_tree": base_tree,
            "worker_base": info.get("worker_base", info["base"]),
            "inherited_dirty": bool(info.get("inherited_dirty")),
            "review_head": review["head"],
            "review_tree": review["tree"],
            "git_status": status,
            "git_diff_stat": stat_out,
            "git_diff": diff,
        }


async def remove_worktree(
    repo_dir: str,
    worktree_path: str,
    branch: str | None = None,
    delete_branch: bool = False,
    force: bool = False,
    *,
    task_id: str | None = None,
) -> dict[str, Any]:
    try:
        async with _worktree_lock(worktree_path):
            return await _remove_locked(repo_dir, worktree_path, branch, delete_branch, force, task_id)
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        return {"ok": False, "worktree_path": worktree_path, "error": str(exc)}


async def _remove_locked(
    repo_dir: str,
    worktree_path: str,
    branch: str | None,
    delete_branch: bool,
    force: bool,
    task_id: str | None,
    *,
    bypass_running_check: bool = False,
) -> dict[str, Any]:
    info = await _identity(
        repo_dir,
        worktree_path,
        branch,
        claimant=task_id if bypass_running_check else None,
    )
    if task_id and info["task_id"] != task_id:
        raise ValueError("Task no longer owns this worktree")
    repo, wt, branch = info["repo"], info["path"], info["branch"]
    flags = ["--force"] if force else []
    await _git(repo, "worktree", "remove", *flags, "--", wt)
    error = None
    if delete_branch:
        try:
            await _git(repo, "branch", "-D" if force else "-d", "--", branch)
        except (OSError, RuntimeError) as exc:
            error = str(exc)
    return {
        "ok": error is None,
        "worktree_path": wt,
        "branch": branch,
        "worktree_removed": True,
        "branch_deleted": delete_branch and not error,
        "branch_error": error,
        "error": error,
    }


async def try_auto_clean_empty_worktree(
    repo_dir: str,
    worktree_path: str,
    branch: str,
    task_id: str,
) -> dict[str, Any]:
    """Remove a freshly-created worktree only when it is provably empty and clean."""
    result: dict[str, Any] = {
        "ok": False,
        "cleaned": False,
        "worktree_removed": False,
        "branch_deleted": False,
        "worktree_path": worktree_path,
        "branch": branch,
        "error": None,
        "reason": None,
    }
    try:
        async with _worktree_lock(worktree_path):
            info = await _identity(repo_dir, worktree_path, branch, claimant=task_id)
            if info["task_id"] != task_id:
                raise ValueError("Task no longer owns this worktree")
            repo, wt, actual_branch = info["repo"], info["path"], info["branch"]
            result["worktree_path"] = wt
            result["branch"] = actual_branch
            worker_base = info.get("worker_base") or info["base"]
            base_tree = await _base_tree_for_info(wt, info)
            head = await _git(wt, "rev-parse", "--verify", "HEAD")
            if head != worker_base:
                result["reason"] = "Worktree HEAD differs from its worker baseline"
                return result
            if _has_hidden_index_flags(await _git(wt, "ls-files", "-v")):
                result["reason"] = (
                    "Worktree has assume-unchanged or skip-worktree tracked files"
                )
                return result
            current = await snapshot(wt)
            if current["tree"] != base_tree:
                result["reason"] = "Worktree has changes relative to its base tree"
                return result
            status = await _git(
                wt,
                "status",
                "--porcelain",
                "--untracked-files=all",
                "--ignored=matching",
            )
            if status.strip():
                result["reason"] = "Worktree working tree or ignored files are not clean"
                return result
            removed = await _remove_locked(
                repo,
                wt,
                actual_branch,
                True,
                False,
                task_id,
                bypass_running_check=True,
            )
            worktree_removed = bool(removed.get("worktree_removed"))
            result.update(
                ok=bool(removed.get("ok")),
                cleaned=worktree_removed,
                worktree_removed=worktree_removed,
                branch_deleted=bool(removed.get("branch_deleted")),
                branch_error=removed.get("branch_error"),
                error=removed.get("error"),
            )
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        result["error"] = str(exc)
    return result


async def _cleanup_drift_reason(wt: str, expected: dict[str, str]) -> str | None:
    after = await snapshot(wt)
    if after["head"] != expected["head"] or after["tree"] != expected["tree"]:
        return "Worktree changed during merge; skipped cleanup to preserve edits"
    if _has_hidden_index_flags(await _git(wt, "ls-files", "-v")):
        return "Worktree has hidden index flags; skipped cleanup to preserve edits"
    rc, out, err = await run_simple_cmd_bytes(
        [
            "git",
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            "--ignored=matching",
            "--no-renames",
        ],
        cwd=wt,
    )
    if rc:
        raise RuntimeError(
            err.decode("utf-8", errors="replace").strip()
            or f"git status failed ({rc})"
        )
    entries = _parse_porcelain_z(out)
    if any(status == "!!" for status, _ in entries):
        return "Worktree has ignored file drift; skipped cleanup to preserve edits"
    actual_paths = {path for _, path in entries}
    head_tree = await _git(wt, "rev-parse", f"{expected['head']}^{{tree}}")
    raw = await _git_bytes(
        wt,
        "diff",
        "--no-renames",
        "--name-only",
        "-z",
        head_tree,
        expected["tree"],
    )
    expected_paths = {os.fsdecode(path) for path in raw.split(b"\0") if path}
    if actual_paths != expected_paths:
        return (
            "Worktree index or working tree has unexpected drift; "
            "skipped cleanup to preserve edits"
        )
    return None


async def _reject_gitlink_deltas(wt: str, base_tree: str, current_tree: str) -> None:
    raw = await _git(
        wt,
        "diff",
        "--raw",
        "--no-abbrev",
        "--no-ext-diff",
        "--no-textconv",
        base_tree,
        current_tree,
    )
    for line in raw.splitlines():
        if not line.startswith(":"):
            continue
        header, _, path = line.partition("\t")
        parts = header.split()
        if len(parts) < 2:
            continue
        old_mode = parts[0].lstrip(":")
        new_mode = parts[1]
        if old_mode == "160000" or new_mode == "160000":
            raise ValueError(
                "Worktree contains submodule/gitlink changes that cannot be applied: "
                f"{path or 'unknown'}"
            )


async def merge_worktree_branch(
    repo_dir: str,
    worktree_path: str,
    branch: str,
    commit_message: str | None = None,
    cleanup: bool = True,
    *,
    task_id: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "ok": False,
        "conflict": False,
        "branch": branch,
        "applied": False,
        "committed": False,
        "worktree_committed": False,
    }
    try:
        async with _worktree_lock(worktree_path):
            info = await _identity(repo_dir, worktree_path, branch)
            repo, wt = info["repo"], info["path"]
            if task_id and info["task_id"] != task_id:
                raise ValueError("Task no longer owns this worktree")
            if "review" in info and not info["review"]:
                raise ValueError(
                    "No review snapshot. Run ligong review <task_id> and inspect the diff before merging."
                )
            expected_branch = info.get("target", info.get("original_branch"))
            worker_base = str(info.get("worker_base") or info["base"])
            async with _repo_lock(repo):
                if await _git(repo, "symbolic-ref", "--quiet", "HEAD") != expected_branch:
                    raise ValueError(f"Target branch changed. Expected {expected_branch}")
                target_head = await _git(repo, "rev-parse", "--verify", "HEAD")
                admin = Path(await _git(repo, "rev-parse", "--absolute-git-dir"))
                if any(
                    (admin / marker).exists() for marker in _IN_PROGRESS_GIT_MARKERS
                ):
                    raise ValueError("Target repository already has a Git operation in progress")
                explicit_commit = bool(commit_message and commit_message.strip())
                if explicit_commit and await _git(
                    repo, "status", "--porcelain", "--untracked-files=all"
                ):
                    raise ValueError("Main repository has uncommitted changes")
                await _require_ancestor(
                    repo,
                    info["base"],
                    target_head,
                    "Target repository HEAD no longer descends from its baseline",
                )
                await _require_ancestor(
                    wt,
                    worker_base,
                    "HEAD",
                    "Worktree HEAD no longer descends from its worker baseline",
                )
                current = await snapshot(wt)
                if info.get("review", current) != current:
                    raise ValueError(
                        "Worktree changed since review. Re-run the review before merging."
                    )
                base_tree = await _base_tree_for_info(wt, info)
                if current["tree"] == base_tree:
                    result.update(
                        ok=True,
                        conflict=False,
                        applied=False,
                        committed=False,
                        worktree_committed=False,
                    )
                else:
                    await _reject_gitlink_deltas(wt, base_tree, current["tree"])
                    patch = await _git_bytes(
                        wt,
                        "diff",
                        "--binary",
                        "--full-index",
                        "--no-ext-diff",
                        "--no-textconv",
                        "--src-prefix=a/",
                        "--dst-prefix=b/",
                        "--no-color",
                        base_tree,
                        current["tree"],
                    )
                    if await _git(repo, "symbolic-ref", "--quiet", "HEAD") != expected_branch:
                        raise ValueError(f"Target branch changed. Expected {expected_branch}")
                    if await _git(repo, "rev-parse", "--verify", "HEAD") != target_head:
                        raise ValueError("Target repository HEAD changed during merge check")
                    apply_flags = ["--index"] if explicit_commit else []
                    rc, _, err = await run_simple_cmd_bytes(
                        ["git", "apply", "--check", *apply_flags], cwd=repo, stdin=patch
                    )
                    if rc:
                        result["conflict"] = True
                        raise ValueError(
                            err.decode("utf-8", errors="replace").strip()
                            or "Patch conflicts with the target working tree"
                        )
                    if await _git(repo, "rev-parse", "--verify", "HEAD") != target_head:
                        raise ValueError("Target repository HEAD changed during merge check")
                    if await _git(repo, "symbolic-ref", "--quiet", "HEAD") != expected_branch:
                        raise ValueError(f"Target branch changed. Expected {expected_branch}")
                    rc, _, err = await run_simple_cmd_bytes(
                        ["git", "apply", *apply_flags], cwd=repo, stdin=patch
                    )
                    if rc:
                        raise RuntimeError(
                            err.decode("utf-8", errors="replace").strip()
                            or f"git apply failed ({rc})"
                        )
                    result["applied"] = True
                    if explicit_commit:
                        result["staged"] = True
                        try:
                            await _git(repo, "commit", "-m", commit_message or "")
                        except (OSError, RuntimeError) as exc:
                            raise RuntimeError(
                                "Changes were staged in the target repository but git commit failed "
                                f"({exc}). The worktree was preserved. Fix the issue and commit manually, "
                                "or run `git reset` in the target repository to unstage."
                            ) from exc
                        merged_commit = await _git(repo, "rev-parse", "HEAD")
                        result.update(
                            ok=True,
                            conflict=False,
                            applied=True,
                            committed=True,
                            worktree_committed=False,
                            merged_commit=merged_commit,
                        )
                        result["staged"] = False
                    else:
                        result.update(
                            ok=True,
                            conflict=False,
                            applied=True,
                            committed=False,
                            worktree_committed=False,
                        )
                if cleanup:
                    try:
                        drift_reason = await _cleanup_drift_reason(wt, current)
                        if drift_reason:
                            result.update(
                                worktree_removed=False,
                                cleanup_skipped=True,
                                cleanup_error=drift_reason,
                            )
                        else:
                            removed = await _remove_locked(
                                repo, wt, info["branch"], True, True, info["task_id"]
                            )
                            result["worktree_removed"] = removed.get("worktree_removed", False)
                            result["branch_deleted"] = removed.get("branch_deleted", False)
                            if not removed["ok"]:
                                result["cleanup_error"] = removed.get("error")
                    except (OSError, ValueError, KeyError, RuntimeError) as exc:
                        result.update(worktree_removed=False, cleanup_error=str(exc))
    except (ValueError, OSError, RuntimeError, KeyError) as exc:
        return {**result, "error": str(exc)}

    return result
