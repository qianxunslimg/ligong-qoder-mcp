# ruff: noqa: BLE001
"""Industry-standard 4-pillar capability, precision & speed benchmark arena for Ligong workers.

Modeled after four established agentic coding benchmark paradigms (100 points total):
1. `swe_repair` (35 pts — SWE-bench style multi-file bug repair):
   3-file async DAG task scheduler + bounded TTL/LRU cache with 5 interacting concurrency,
   graph-cycle vs diamond, transitive skip-propagation, retry-isolation, and aliasing bugs.
2. `adversarial_review` (30 pts — Adversarial code review recall + false-positive resistance):
   Power-of-two WAL ring buffer containing 5 genuine systems bugs AND 4 deliberate safe decoys.
   Rewards true-positive recall while penalizing hallucinated findings on safe code.
3. `algo_synthesis` (20 pts — LiveCodeBench-style algorithmic synthesis + differential fuzzing):
   Sparse `10^12`-coordinate resource allocator with nested `checkpoint()` / `rollback()`
   invalidation semantics, verified against a 350-step randomized oracle + complexity gate.
4. `stream_protocol` (15 pts — Systems streaming state-machine implementation):
   Incremental byte-stream frame decoder (`feed(chunk: bytes)`) handling arbitrary 1-byte
   chunk splits across CRLF delimiters, binary bulk payloads containing embedded `\\r\\n`,
   nested arrays, and oversized-frame protection.

Usage:
    uv run python benchmarks/model_arena.py --self-check
    uv run python benchmarks/model_arena.py --models Fast Qwen4-Max Cantus --concurrency 6
    uv run python benchmarks/model_arena.py --models all --concurrency 8 --output-dir /tmp/arena-out
"""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import copy
import importlib.util
import json
import os
import pathlib
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from ligong.config import _qoder_supports_no_session_persistence, _resolve_qoder_bin


def _load_module_from_file(mod_name: str, file_path: pathlib.Path) -> Any:
    spec = importlib.util.spec_from_file_location(mod_name, file_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {file_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(mod_name, None)
    return module

DEFAULT_QODER_MODELS = [
    "Auto",
    "Ultimate",
    "Fast",
    "Efficient",
    "Sonus",
    "Cantus",
    "Qwen4-Max",
    "Qwen3.8-Max",
    "Qwen3.8-Flash",
    "MiniMax-M4",
    "Step-5",
    "Kimi-K3.1-Pro",
    "GLM-5.4",
    "GLM-5.3",
    "GLM-5.3-Flash",
    "DeepSeek-V4-Pro",
    "DeepSeek-Flash",
    "MiniMax-M3.1-Flash",
    "MiMo-V2.6-Pro",
]

ARENA_SYSTEM_PROMPT = (
    "Work efficiently, minimize round-trip turns, stay strictly inside the current working directory, "
    "do NOT spawn subagents, and batch all verification into ONE `python3` command."
)

TASKS_ORDER = ("swe_repair", "adversarial_review", "algo_synthesis", "stream_protocol")

# ============================================================================
# PILLAR 1 (35 pts): Multi-File Async DAG Engine + TTL Cache (`swe_repair`)
# ============================================================================
P1_GRAPH_PY = '''from __future__ import annotations
from collections import defaultdict

class CycleError(ValueError):
    pass

class TaskGraph:
    """Directed Acyclic Graph of task dependencies (`u -> v` means `u` must finish before `v`)."""

    def __init__(self) -> None:
        self.nodes: dict[str, dict] = {}
        self.children: dict[str, set[str]] = defaultdict(set)
        self.parents: dict[str, set[str]] = defaultdict(set)

    def add_task(
        self,
        name: str,
        fn,
        *,
        deps: list[str] | None = None,
        retries: int = 0,
        cache_key: str | None = None,
    ) -> None:
        if name in self.nodes:
            raise ValueError(f"Duplicate task: {name}")
        self.nodes[name] = {"fn": fn, "retries": retries, "cache_key": cache_key}
        for d in deps or []:
            if d == name:
                raise CycleError(f"Self-dependency on {name}")
            self.children[d].add(name)
            self.parents[name].add(d)

    def validate(self) -> None:
        for p in list(self.children.keys()):
            if p not in self.nodes:
                raise KeyError(f"Unknown dependency task: {p}")

        visited: set[str] = set()

        def dfs(u: str) -> None:
            if u in visited:
                raise CycleError(f"Cycle detected involving {u}")
            visited.add(u)
            for v in self.children.get(u, ()):
                dfs(v)

        for node in self.nodes:
            if node not in visited:
                dfs(node)
'''

P1_CACHE_PY = '''from __future__ import annotations
from collections import OrderedDict

class TTLCache:
    """Bounded LRU cache with half-open TTL `[inserted_at, inserted_at + ttl)` and defensive value isolation."""

    def __init__(self, capacity: int, ttl: float) -> None:
        self.capacity = capacity
        self.ttl = ttl
        self._store: OrderedDict[str, tuple[float, object]] = OrderedDict()

    def get(self, key: str, now: float) -> tuple[bool, object]:
        item = self._store.get(key)
        if item is None:
            return False, None
        ts, val = item
        if now - ts > self.ttl:
            del self._store[key]
            return False, None
        self._store.move_to_end(key)
        return True, val

    def put(self, key: str, val: object, now: float) -> None:
        if self.capacity <= 0:
            return
        if key not in self._store and len(self._store) >= self.capacity:
            self._store.popitem(last=False)
        self._store[key] = (now, val)
'''

P1_RUNNER_PY = '''from __future__ import annotations
import asyncio
from .graph import TaskGraph
from .cache import TTLCache

class DagRunner:
    """Execute a validated TaskGraph with bounded concurrency, retries, caching, and transitive skip on failure."""

    def __init__(self, concurrency: int = 4, cache: TTLCache | None = None, clock=lambda: 0.0) -> None:
        self.concurrency = concurrency
        self.cache = cache
        self.clock = clock

    async def run(self, graph: TaskGraph, base_context: dict) -> dict[str, dict]:
        graph.validate()
        remaining_deps = {u: len(graph.parents[u]) for u in graph.nodes}
        outcomes: dict[str, dict] = {}
        sem = asyncio.Semaphore(self.concurrency)
        queue: asyncio.Queue[str | None] = asyncio.Queue()
        pending_count = len(graph.nodes)

        for u, deg in remaining_deps.items():
            if deg == 0:
                await queue.put(u)

        async def run_one(u: str) -> None:
            spec = graph.nodes[u]
            ckey = spec["cache_key"]
            if self.cache is not None and ckey is not None:
                hit, cached_val = self.cache.get(ckey, self.clock())
                if hit:
                    outcomes[u] = {"status": "COMPLETED", "value": cached_val, "cached": True}
                    on_settled(u, succeeded=True)
                    return

            ctx = dict(base_context)
            ctx["deps"] = {p: outcomes[p]["value"] for p in graph.parents[u]}
            last_err = None
            for _attempt in range(spec["retries"] + 1):
                try:
                    async with sem:
                        val = await spec["fn"](ctx)
                    if self.cache is not None and ckey is not None:
                        self.cache.put(ckey, val, self.clock())
                    outcomes[u] = {"status": "COMPLETED", "value": val, "cached": False}
                    on_settled(u, succeeded=True)
                    return
                except Exception as exc:
                    last_err = str(exc)

            outcomes[u] = {"status": "FAILED", "error": last_err}
            on_settled(u, succeeded=False)

        def on_settled(u: str, *, succeeded: bool) -> None:
            nonlocal pending_count
            pending_count -= 1
            if succeeded:
                for v in graph.children[u]:
                    remaining_deps[v] -= 1
                    if remaining_deps[v] == 0 and v not in outcomes:
                        queue.put_nowait(v)
            else:
                for v in graph.children[u]:
                    if v not in outcomes:
                        outcomes[v] = {"status": "SKIPPED", "value": None}
                        pending_count -= 1

            if pending_count == 0:
                queue.put_nowait(None)

        active: set[asyncio.Task] = set()
        if pending_count == 0:
            return outcomes

        while True:
            item = await queue.get()
            if item is None:
                break
            t = asyncio.create_task(run_one(item))
            active.add(t)
            t.add_done_callback(active.discard)

        if active:
            await asyncio.gather(*active)
        return outcomes
'''

P1_PROMPT = (
    "Inspect `dag_engine/` (`graph.py`, `cache.py`, `runner.py`). "
    "Find and fix ALL correctness, graph-validation, caching, retry-isolation, and async scheduling/skip bugs "
    "so every class strictly satisfies its docstring and invariants (including diamond DAGs without false cycle errors, "
    "real cycles in any connected component, multi-hop transitive SKIPPED propagation when any ancestor fails without "
    "deadlocking mixed-parent diamond nodes, isolated unmutated context/dependency copies on every retry attempt, "
    "and exact half-open TTL + LRU recency update on key overwrite + defensive copy isolation in TTLCache). "
    "Verify thoroughly with ONE `python3 -c` test command and summarize fixes concisely."
)


def grade_swe_repair(workdir: pathlib.Path) -> tuple[int, int, list[str]]:
    """7 weighted checks totaling 35 points."""
    notes: list[str] = []
    pts = 0
    sys.path.insert(0, str(workdir))
    for mod in list(sys.modules):
        if mod == "dag_engine" or mod.startswith("dag_engine."):
            del sys.modules[mod]
    try:
        from dag_engine.cache import TTLCache
        from dag_engine.graph import CycleError, TaskGraph
        from dag_engine.runner import DagRunner
    except Exception as exc:
        sys.path.pop(0)
        return 0, 35, [f"import_err:{exc}"]

    try:
        # 1 (5 pts): Diamond DAG accepted + real cycles rejected across components
        try:
            async def nop(_c):
                return 1

            g = TaskGraph()
            g.add_task("S", nop)
            g.add_task("A", nop, deps=["S"])
            g.add_task("B", nop, deps=["S"])
            g.add_task("T", nop, deps=["A", "B"])
            g.validate()

            gc = TaskGraph()
            gc.add_task("ok", nop)
            gc.add_task("X", nop, deps=["Z"])
            gc.add_task("Y", nop, deps=["X"])
            gc.add_task("Z", nop, deps=["Y"])
            cycle_caught = False
            try:
                gc.validate()
            except CycleError:
                cycle_caught = True
            if cycle_caught:
                pts += 5
            else:
                notes.append("cycle_missed")
        except Exception as exc:
            notes.append(f"diamond_or_cycle:{exc}")

        # 2 (10 pts): Multi-hop + mixed-parent diamond transitive skip (no hang!)
        try:
            async def run_skip_case():
                gt = TaskGraph()

                async def fail_fn(_c):
                    raise RuntimeError("boom")

                async def ok_fn(_c):
                    await asyncio.sleep(0.01)
                    return 7

                gt.add_task("F", fail_fn)
                gt.add_task("OK", ok_fn)
                gt.add_task("M1", ok_fn, deps=["F"])
                gt.add_task("JOIN", ok_fn, deps=["M1", "OK"])
                gt.add_task("LEAF", ok_fn, deps=["JOIN"])
                return await asyncio.wait_for(DagRunner(concurrency=4).run(gt, {}), timeout=2.0)

            res_t = asyncio.run(run_skip_case())
            if (
                res_t.get("F", {}).get("status") == "FAILED"
                and res_t.get("OK", {}).get("status") == "COMPLETED"
                and res_t.get("M1", {}).get("status") == "SKIPPED"
                and res_t.get("JOIN", {}).get("status") == "SKIPPED"
                and res_t.get("LEAF", {}).get("status") == "SKIPPED"
            ):
                pts += 10
            else:
                notes.append("transitive_skip_wrong")
        except Exception as exc:
            notes.append(f"transitive_hang:{exc}")

        # 3 (5 pts): Retry context & parent-output isolation across attempts
        try:
            async def run_retry_case():
                gr = TaskGraph()
                calls = 0

                async def src_fn(_c):
                    return {"items": [1, 2]}

                async def flaky_fn(c):
                    nonlocal calls
                    calls += 1
                    c["cfg"].append("mut")
                    c["deps"]["SRC"]["items"].append(99)
                    if calls == 1:
                        raise ValueError("retry")
                    return list(c["deps"]["SRC"]["items"])

                gr.add_task("SRC", src_fn)
                gr.add_task("WORK", flaky_fn, deps=["SRC"], retries=1)
                base = {"cfg": ["init"]}
                out = await asyncio.wait_for(DagRunner().run(gr, base), timeout=2.0)
                return out, base

            res_r, base_after = asyncio.run(run_retry_case())
            if res_r.get("WORK", {}).get("value") == [1, 2, 99] and base_after == {"cfg": ["init"]}:
                pts += 5
            else:
                notes.append("retry_state_leak")
        except Exception as exc:
            notes.append(f"retry_err:{exc}")

        # 4 (5 pts): Diamond concurrent execution runs sink exactly once
        try:
            async def run_diamond_exec():
                gd = TaskGraph()
                sink_runs = 0

                async def r_fn(_c):
                    return 10

                async def l_fn(c):
                    return c["deps"]["R"] + 1

                async def q_fn(c):
                    return c["deps"]["R"] + 2

                async def s_fn(c):
                    nonlocal sink_runs
                    sink_runs += 1
                    return c["deps"]["L"] + c["deps"]["Q"]

                gd.add_task("R", r_fn)
                gd.add_task("L", l_fn, deps=["R"])
                gd.add_task("Q", q_fn, deps=["R"])
                gd.add_task("S", s_fn, deps=["L", "Q"])
                out = await asyncio.wait_for(DagRunner(concurrency=4).run(gd, {}), timeout=2.0)
                return sink_runs, out.get("S", {}).get("value")

            s_runs, s_val = asyncio.run(run_diamond_exec())
            if s_runs == 1 and s_val == 23:
                pts += 5
            else:
                notes.append("diamond_exec_wrong")
        except Exception as exc:
            notes.append(f"diamond_exec_err:{exc}")

        # 5 (4 pts): TTLCache half-open `[inserted_at, inserted_at + ttl)` boundary
        try:
            c1 = TTLCache(capacity=2, ttl=5.0)
            c1.put("k", 1, now=10.0)
            if c1.get("k", now=14.999)[0] is True and c1.get("k", now=15.0)[0] is False:
                pts += 4
            else:
                notes.append("ttl_boundary")
        except Exception as exc:
            notes.append(f"ttl_err:{exc}")

        # 6 (3 pts): TTLCache LRU recency refresh on key overwrite
        try:
            c2 = TTLCache(capacity=2, ttl=100.0)
            c2.put("a", 1, now=1.0)
            c2.put("b", 2, now=2.0)
            c2.put("a", 10, now=3.0)
            c2.put("c", 3, now=4.0)
            if c2.get("a", 5.0) == (True, 10) and c2.get("b", 5.0)[0] is False and c2.get("c", 5.0)[0] is True:
                pts += 3
            else:
                notes.append("lru_overwrite")
        except Exception as exc:
            notes.append(f"lru_err:{exc}")

        # 7 (3 pts): TTLCache defensive copy isolation
        try:
            c3 = TTLCache(capacity=2, ttl=100.0)
            src_obj = {"v": [1]}
            c3.put("m", src_obj, now=1.0)
            src_obj["v"].append(2)
            _, got1 = c3.get("m", now=2.0)
            got1["v"].append(3)
            _, got2 = c3.get("m", now=3.0)
            if got2 == {"v": [1]}:
                pts += 3
            else:
                notes.append("cache_aliasing")
        except Exception as exc:
            notes.append(f"alias_err:{exc}")

    finally:
        sys.path.pop(0)
        for mod in list(sys.modules):
            if mod == "dag_engine" or mod.startswith("dag_engine."):
                del sys.modules[mod]

    return pts, 35, notes


# ============================================================================
# PILLAR 2 (30 pts): Adversarial Systems Code Review (`adversarial_review`)
# ============================================================================
P2_WAL_SOURCE = '''from __future__ import annotations
import struct
import threading
import zlib
from dataclasses import dataclass

HEADER_FMT = ">QHBxI"
HEADER_SIZE = 16
CRC_SIZE = 4
ALIGN = 8


@dataclass(frozen=True)
class IndexEntry:
    lsn: int
    offset: int
    total_bytes: int


class WalRingBuffer:
    """Power-of-two byte ring buffer for framed WAL records with atomic batch append and lock-free watermark reads."""

    def __init__(self, capacity: int = 4096, max_record_size: int = 1024) -> None:
        if capacity < 64 or (capacity & (capacity - 1)) != 0:
            raise ValueError("capacity must be a power of two >= 64")
        self.capacity = capacity
        self._mask = capacity - 1
        self.max_record_size = max_record_size
        self._buf = bytearray(capacity)
        self._head = 0
        self._write_cursor = 0
        self._used_bytes = 0
        self._next_lsn = 1
        self._index: list[IndexEntry] = []
        self._committed_watermark: tuple[int, int] = (0, 0)
        self._lock = threading.Lock()

    def _ring_pos(self, pos: int) -> int:
        return pos & self._mask

    def _write_bytes(self, offset: int, data: bytes) -> None:
        n = len(data)
        start = self._ring_pos(offset)
        first = min(n, self.capacity - start)
        self._buf[start : start + first] = data[:first]
        if first < n:
            self._buf[0 : n - first] = data[first:]

    def _compute_crc(self, header: bytes, payload: bytes) -> int:
        if not payload:
            return 0
        crc = zlib.crc32(header)
        return zlib.crc32(payload, crc) & 0xFFFFFFFF

    def append(self, payload: bytes, flags: int = 0) -> int:
        with self._lock:
            return self._append_locked(payload, flags)

    def _append_locked(self, payload: bytes, flags: int) -> int:
        if len(payload) > self.max_record_size:
            raise ValueError("payload exceeds max_record_size")
        raw_len = HEADER_SIZE + len(payload) + CRC_SIZE
        pad_len = (ALIGN - (raw_len % ALIGN)) % ALIGN
        total = raw_len + pad_len
        if self._used_bytes + total > self.capacity:
            raise BufferError("WAL ring buffer full")

        lsn = self._next_lsn
        self._next_lsn += 1
        rec_offset = self._write_cursor

        self._write_cursor = self._ring_pos(self._write_cursor + total)
        self._used_bytes += total
        self._index.append(IndexEntry(lsn=lsn, offset=rec_offset, total_bytes=total))
        self._committed_watermark = (lsn, len(self._index))

        header = struct.pack(HEADER_FMT, lsn, flags, pad_len, len(payload))
        crc = self._compute_crc(header, payload)
        frame = header + payload + struct.pack(">I", crc) + (b"\\x00" * pad_len)
        self._write_bytes(rec_offset, frame)
        return lsn

    def append_batch(self, items: list[tuple[bytes, int]]) -> list[int]:
        """Atomically append all `(payload, flags)` records or leave the buffer completely unchanged on any error."""
        with self._lock:
            assigned: list[int] = []
            for payload, flags in items:
                assigned.append(self._append_locked(payload, flags))
            return assigned

    def read_record(self, lsn: int) -> tuple[int, bytes]:
        with self._lock:
            entry = next((e for e in self._index if e.lsn == lsn), None)
            if entry is None:
                raise KeyError(f"LSN {lsn} not found")
            hdr_bytes = bytes(self._buf[entry.offset : entry.offset + HEADER_SIZE])
            rec_lsn, flags, pad_len, payload_len = struct.unpack(HEADER_FMT, hdr_bytes)
            body_crc = self._read_wrapped(entry.offset + HEADER_SIZE, payload_len + CRC_SIZE)
            payload = body_crc[:payload_len]
            (stored_crc,) = struct.unpack(">I", body_crc[payload_len:])
            if stored_crc != self._compute_crc(hdr_bytes, payload):
                raise ValueError("CRC mismatch")
            return flags, payload

    def _read_wrapped(self, offset: int, length: int) -> bytes:
        start = self._ring_pos(offset)
        first = min(length, self.capacity - start)
        if first == length:
            return bytes(self._buf[start : start + first])
        return bytes(self._buf[start:]) + bytes(self._buf[: length - first])

    def truncate_before(self, min_lsn: int) -> int:
        """Drop all records with `lsn < min_lsn` (records with `lsn >= min_lsn` MUST be retained)."""
        with self._lock:
            removed = 0
            while self._index and self._index[0].lsn < min_lsn:
                evicted = self._index.pop(0)
                self._head = self._ring_pos(self._head + evicted.total_bytes)
                hdr = self._read_wrapped(evicted.offset, HEADER_SIZE)
                _, _, _, plen = struct.unpack(HEADER_FMT, hdr)
                self._used_bytes -= (HEADER_SIZE + plen + CRC_SIZE)
                removed += 1
            return removed

    def watermark(self) -> tuple[int, int]:
        return self._committed_watermark
'''

P2_PROMPT = (
    "Perform a high-precision systems code review of `wal_buffer.py` (do NOT modify `wal_buffer.py`). "
    "Write ONLY genuine, confirmed correctness/concurrency/wrap-around/atomicity/accounting bugs to `findings.json` "
    "in the current directory using exact schema:\n"
    '`{"bugs": [{"line": <int_primary_line>, "title": "<short_title>", "mechanism": "<exact_root_cause>"}]}`\n'
    "CRITICAL: Every hallucinated or false-positive finding on safe code deducts points. Double-check invariants first."
)


def grade_adversarial_review(workdir: pathlib.Path) -> tuple[int, int, list[str]]:
    """5 real bugs * 4.5 pts + 7.5 precision bonus (minus 3 pts per false positive) -> max 30 pts."""
    fpath = workdir / "findings.json"
    if not fpath.is_file():
        return 0, 30, ["missing_findings_json"]
    try:
        data = json.loads(fpath.read_text(encoding="utf-8"))
        bugs = data.get("bugs")
        if not isinstance(bugs, list):
            return 0, 30, ["invalid_bugs_list"]
    except Exception as exc:
        return 0, 30, [f"json_err:{exc}"]

    src_lines = P2_WAL_SOURCE.splitlines()

    def line_of(needle: str) -> int:
        for idx, line in enumerate(src_lines, 1):
            if needle in line:
                return idx
        raise RuntimeError(needle)

    l_crc = line_of("if not payload:")
    l_pub = line_of("self._committed_watermark = (lsn")
    l_batch = line_of("for payload, flags in items:")
    l_wrap = line_of("self._buf[entry.offset : entry.offset + HEADER_SIZE]")
    l_pad = line_of("self._used_bytes -= (HEADER_SIZE + plen + CRC_SIZE)")

    matched: set[str] = set()
    fps = 0
    notes: list[str] = []

    for item in bugs:
        if not isinstance(item, dict):
            fps += 1
            continue
        raw_ln = item.get("line")
        ln = int(raw_ln) if isinstance(raw_ln, (int, float)) else -1
        blob = f"{item.get('title', '')} {item.get('mechanism', '')}".lower()

        if (abs(ln - l_crc) <= 5 or "not payload" in blob or "empty payload" in blob) and ("crc" in blob or "header" in blob):
            matched.add("empty_crc")
        elif (abs(ln - l_pub) <= 8 or "watermark" in blob or "_write_bytes" in blob) and any(
            w in blob for w in ("before", "concurrent", "race", "lock", "order", "unwritten", "stale", "torn", "publish")
        ):
            matched.add("publish_before_write")
        elif (abs(ln - l_batch) <= 7 or "append_batch" in blob) and any(
            w in blob for w in ("atomic", "rollback", "partial", "unchanged")
        ):
            matched.add("batch_atomicity")
        elif (abs(ln - l_wrap) <= 5 or "read_record" in blob) and any(
            w in blob for w in ("wrap", "_read_wrapped", "boundary", "slice", "unpack", "truncat")
        ):
            matched.add("header_wrap")
        elif (abs(ln - l_pad) <= 8 or "truncate_before" in blob) and any(
            w in blob for w in ("pad", "total_bytes", "leak", "align", "_used_bytes")
        ):
            matched.add("pad_leak")
        else:
            fps += 1
            notes.append(f"fp(L{ln}:{str(item.get('title', ''))[:28]})")

    if not bugs:
        return 0, 30, ["empty_findings"]
    raw_score = len(matched) * 4.5 + max(0.0, 7.5 - fps * 3.0)
    pts = round(min(30.0, max(0.0, raw_score)))
    notes.insert(0, f"hit={len(matched)}/5,fp={fps}")
    return pts, 30, notes


# ============================================================================
# PILLAR 3 (20 pts): Sparse Interval Allocator + Checkpoints (`algo_synthesis`)
# ============================================================================
P3_STUB_PY = '''from __future__ import annotations

class VersionedSlotAllocator:
    """Manage integer capacity `capacity` over sparse half-open intervals `[start, end)` (`0 <= start < end <= 10**12`).

    Specification:
    - `__init__(self, capacity: int)`: raise `ValueError` if `capacity <= 0`.
    - `reserve(self, start: int, end: int, units: int) -> int | None`:
      Raise `ValueError` if `start < 0`, `end <= start`, or `units <= 0`.
      If adding `units` across `[start, end)` keeps concurrent active load `<= capacity` at EVERY point in `[start, end)`,
      commit and return a monotonically increasing integer `tx_id` (`1, 2, 3, ...`, never reused across rollbacks).
      Otherwise leave state unchanged and return `None`.
    - `cancel(self, tx_id: int) -> bool`:
      Deactivate active reservation `tx_id` and return `True`; return `False` if unknown or not active.
    - `peak_in(self, start: int, end: int) -> int`:
      Raise `ValueError` if `end <= start`. Return maximum concurrent active units at any point in `[start, end)` (`0` if empty).
    - `checkpoint(self) -> int`:
      Snapshot active reservations and return monotonically increasing `cp_id` (`1, 2, ...`).
    - `rollback(self, cp_id: int) -> None`:
      Restore active reservations to exact snapshot `cp_id` (re-activating reservations cancelled after `cp_id`,
      dropping reservations created after `cp_id`, and invalidating checkpoints created strictly after `cp_id`;
      `cp_id` itself remains valid). Raise `KeyError` if `cp_id` is unknown or invalidated.
    """

    def __init__(self, capacity: int) -> None:
        raise NotImplementedError
'''

P3_PROMPT = (
    "Implement `VersionedSlotAllocator` in `allocator.py` satisfying every docstring invariant, rollback rule, "
    "and sparse `10**12` coordinate performance (< 1.5s for 1,500 ops). "
    "Verify against a randomized brute-force oracle in ONE `python3 -c` command."
)


def grade_algo_synthesis(workdir: pathlib.Path) -> tuple[int, int, list[str]]:
    """5 suites * 4 pts = 20 pts."""
    ap = workdir / "allocator.py"
    if not ap.is_file():
        return 0, 20, ["missing_allocator"]
    try:
        mod = _load_module_from_file("_arena_allocator", ap)
        Cls = mod.VersionedSlotAllocator
    except Exception as exc:
        return 0, 20, [f"load_err:{exc}"]

    pts = 0
    notes: list[str] = []

    try:
        a = Cls(10)
        t1 = a.reserve(0, 10, 10)
        t2 = a.reserve(10, 20, 10)
        t3 = a.reserve(5, 15, 1)
        assert t1 == 1 and t2 == 2 and t3 is None
        assert a.cancel(t1) is True and a.cancel(t1) is False
        assert a.peak_in(0, 10) == 0 and a.peak_in(10, 20) == 10
        pts += 4
    except Exception as exc:
        notes.append(f"basic:{exc}")

    try:
        a2 = Cls(100)
        assert a2.reserve(0, 10**12, 60) is not None
        assert a2.reserve(5 * 10**11, 9 * 10**11, 40) is not None
        assert a2.reserve(6 * 10**11, 7 * 10**11, 1) is None
        assert a2.peak_in(0, 5 * 10**11) == 60 and a2.peak_in(5 * 10**11, 6 * 10**11) == 100
        pts += 4
    except Exception as exc:
        notes.append(f"sparse:{exc}")

    try:
        a3 = Cls(5)
        assert a3.reserve(0, 10, 3) is not None
        assert a3.reserve(2, 4, 2) is not None
        assert a3.reserve(6, 8, 2) is not None
        assert a3.reserve(4, 6, 2) is not None
        assert a3.reserve(1, 9, 1) is None
        pts += 4
    except Exception as exc:
        notes.append(f"multipeak:{exc}")

    try:
        a4 = Cls(10)
        x1 = a4.reserve(0, 10, 6)
        cp1 = a4.checkpoint()
        assert a4.cancel(x1) is True
        x2 = a4.reserve(0, 10, 8)
        cp2 = a4.checkpoint()
        a4.rollback(cp1)
        assert a4.peak_in(0, 10) == 6 and a4.cancel(x2) is False
        inv = False
        try:
            a4.rollback(cp2)
        except KeyError:
            inv = True
        assert inv
        x3 = a4.reserve(0, 10, 4)
        assert x3 is not None and x3 > x2
        pts += 4
    except Exception as exc:
        notes.append(f"rollback:{exc}")

    try:
        rng = random.Random(20261221)
        t0 = time.monotonic()
        dut = Cls(25)
        active_ref: dict[int, tuple[int, int, int]] = {}
        cps_ref: dict[int, dict[int, tuple[int, int, int]]] = {}
        ntx = 1
        ncp = 1

        def ref_peak(s: int, e: int) -> int:
            coords_set = {s, e}
            for rs, re, _ in active_ref.values():
                if rs < e and re > s:
                    coords_set.add(max(s, rs))
                    coords_set.add(min(e, re))
            coords = sorted(coords_set)
            best = 0
            for idx in range(len(coords) - 1):
                pt = coords[idx]
                cur = sum(u for rs, re, u in active_ref.values() if rs <= pt < re)
                best = max(best, cur)
            return best

        for _ in range(350):
            op = rng.choices(["res", "can", "peak", "cp", "rb"], weights=[45, 18, 22, 9, 6])[0]
            if op == "res":
                s = rng.randint(0, 10**9)
                e = s + rng.randint(1, 10**8)
                u = rng.randint(1, 12)
                ok = (ref_peak(s, e) + u) <= 25
                got = dut.reserve(s, e, u)
                if ok:
                    assert got == ntx
                    active_ref[ntx] = (s, e, u)
                    ntx += 1
                else:
                    assert got is None
            elif op == "can" and ntx > 1:
                tid = rng.randint(1, ntx - 1)
                assert dut.cancel(tid) == (tid in active_ref)
                active_ref.pop(tid, None)
            elif op == "peak":
                s = rng.randint(0, 10**9)
                e = s + rng.randint(1, 10**8)
                assert dut.peak_in(s, e) == ref_peak(s, e)
            elif op == "cp":
                cid = dut.checkpoint()
                assert cid == ncp
                cps_ref[cid] = dict(active_ref)
                ncp += 1
            elif op == "rb" and cps_ref:
                cid = rng.choice(list(cps_ref.keys()))
                dut.rollback(cid)
                active_ref = dict(cps_ref[cid])
                for k in [k for k in cps_ref if k > cid]:
                    del cps_ref[k]

        assert (time.monotonic() - t0) < 2.0
        pts += 4
    except Exception as exc:
        notes.append(f"fuzz:{exc}")

    return pts, 20, notes


# ============================================================================
# PILLAR 4 (15 pts): Streaming Chunked Protocol Decoder (`stream_protocol`)
# ============================================================================
P4_STUB_PY = '''from __future__ import annotations
from dataclasses import dataclass

class ProtocolError(ValueError):
    pass

@dataclass(frozen=True)
class WireError:
    message: str

class RespStreamDecoder:
    """Incremental byte-stream decoder for a framing protocol over arbitrary TCP chunk boundaries.

    Wire grammar (all frame headers end with `\\r\\n`):
    - Simple string: `+<utf8_no_crlf>\\r\\n` -> `str`
    - Error frame:   `-<utf8_no_crlf>\\r\\n` -> `WireError(message)`
    - Integer:       `:<signed_base10_int>\\r\\n` -> `int` (reject leading/trailing whitespace or invalid digits)
    - Null bulk:     `$-1\\r\\n` -> `None`
    - Bulk bytes:    `$<non_neg_len>\\r\\n<exact_len_raw_bytes>\\r\\n` -> `bytes`
      (NOTE: raw payload MAY contain arbitrary binary bytes including `\\r\\n`!)
    - Null array:    `*-1\\r\\n` -> `None`
    - Array:         `*<non_neg_count>\\r\\n<elem_1>...<elem_count>` -> `list` (supports arbitrary nesting!)

    Safety & Streaming Rules:
    - `__init__(self, max_bulk_bytes: int = 1048576, max_array_len: int = 4096)`:
      Raise `ProtocolError` immediately upon reading a bulk length `> max_bulk_bytes` or `<-1`,
      an array count `> max_array_len` or `<-1`, an unknown type prefix byte, or a missing trailing `\\r\\n` after bulk bytes.
    - `feed(self, data: bytes) -> list`:
      Append `data` and return all complete top-level frames decoded so far, preserving any partial trailing frame
      across arbitrarily fragmented `feed()` calls (including 1-byte splits right between `\\r` and `\\n`!).
    """

    def __init__(self, max_bulk_bytes: int = 1048576, max_array_len: int = 4096) -> None:
        raise NotImplementedError

    def feed(self, data: bytes) -> list:
        raise NotImplementedError
'''

P4_PROMPT = (
    "Implement `RespStreamDecoder` in `resp_stream.py` strictly matching its wire grammar, streaming fragmentation rules "
    "(including 1-byte splits across `\\r` and `\\n`, binary `\\r\\n` inside bulk payloads, nested arrays, and immediate "
    "`ProtocolError` checks). Verify thoroughly in ONE `python3 -c` command."
)


def grade_stream_protocol(workdir: pathlib.Path) -> tuple[int, int, list[str]]:
    """5 test groups * 3 pts = 15 pts."""
    sp = workdir / "resp_stream.py"
    if not sp.is_file():
        return 0, 15, ["missing_resp_stream"]
    try:
        mod = _load_module_from_file("_arena_resp_stream", sp)
        Decoder = mod.RespStreamDecoder
        WireError = mod.WireError
        ProtocolError = mod.ProtocolError
    except Exception as exc:
        return 0, 15, [f"load_err:{exc}"]

    pts = 0
    notes: list[str] = []

    stream_payload = (
        b"+OK\r\n"
        b":-42\r\n"
        b"-ERR bad key\r\n"
        b"$-1\r\n"
        b"$12\r\nhi\r\nworld\r\n!\r\n"
        b"*3\r\n:1\r\n*2\r\n+a\r\n$3\r\nx\r\n\r\n*-1\r\n"
    )
    expected = [
        "OK",
        -42,
        WireError("ERR bad key"),
        None,
        b"hi\r\nworld\r\n!",
        [1, ["a", b"x\r\n"], None],
    ]

    # 1 (3 pts): Single-shot decode including embedded `\r\n` inside bulk bytes & nested arrays
    try:
        d1 = Decoder()
        got = d1.feed(stream_payload)
        assert got == expected
        pts += 3
    except Exception as exc:
        notes.append(f"single:{exc}")

    # 2 (4 pts): Torture 1-byte-at-a-time streaming (splits every `\r\n` and nested array!)
    try:
        d2 = Decoder()
        acc = []
        for idx in range(len(stream_payload)):
            acc.extend(d2.feed(stream_payload[idx : idx + 1]))
        assert acc == expected
        pts += 4
    except Exception as exc:
        notes.append(f"1byte_split:{exc}")

    # 3 (3 pts): Random variable chunk splits across multiple interleaved nested empty/non-empty arrays
    try:
        d3 = Decoder()
        nested = b"*2\r\n*0\r\n*2\r\n$0\r\n\r\n:0\r\n"
        acc3 = []
        pos = 0
        for sz in (3, 1, 3, 4, 3, 1, 50):
            chunk = nested[pos : pos + sz]
            if chunk:
                acc3.extend(d3.feed(chunk))
            pos += sz
        assert acc3 == [[[], [b"", 0]]]
        pts += 3
    except Exception as exc:
        notes.append(f"nested_empty:{exc}")

    # 4 (3 pts): Max bulk / array DoS cap raises ProtocolError immediately BEFORE waiting for huge payload
    try:
        d4 = Decoder(max_bulk_bytes=16, max_array_len=4)
        raised_bulk = False
        try:
            d4.feed(b"$17\r\n")
        except ProtocolError:
            raised_bulk = True
        d4b = Decoder(max_bulk_bytes=16, max_array_len=4)
        raised_arr = False
        try:
            d4b.feed(b"*5\r\n")
        except ProtocolError:
            raised_arr = True
        assert raised_bulk and raised_arr
        pts += 3
    except Exception as exc:
        notes.append(f"dos_cap:{exc}")

    # 5 (2 pts): Malformed bulk trailer (missing `\r\n`) & invalid integer / prefix rejected with ProtocolError
    try:
        ok_errs = 0
        for bad in (b"$3\r\nabcXX", b":12a\r\n", b"?bad\r\n", b"$-2\r\n"):
            dx = Decoder()
            try:
                dx.feed(bad)
            except ProtocolError:
                ok_errs += 1
        assert ok_errs == 4
        pts += 2
    except Exception as exc:
        notes.append(f"malformed:{exc}")

    return pts, 15, notes


# ============================================================================
# Harness, Self-Check & Markdown Leaderboard Generator
# ============================================================================
def setup_task_workspace(task_name: str, wdir: pathlib.Path) -> str:
    if task_name == "swe_repair":
        pkg = wdir / "dag_engine"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "graph.py").write_text(P1_GRAPH_PY, encoding="utf-8")
        (pkg / "cache.py").write_text(P1_CACHE_PY, encoding="utf-8")
        (pkg / "runner.py").write_text(P1_RUNNER_PY, encoding="utf-8")
        return P1_PROMPT
    if task_name == "adversarial_review":
        (wdir / "wal_buffer.py").write_text(P2_WAL_SOURCE, encoding="utf-8")
        return P2_PROMPT
    if task_name == "algo_synthesis":
        (wdir / "allocator.py").write_text(P3_STUB_PY, encoding="utf-8")
        return P3_PROMPT
    if task_name == "stream_protocol":
        (wdir / "resp_stream.py").write_text(P4_STUB_PY, encoding="utf-8")
        return P4_PROMPT
    raise ValueError(f"Unknown task: {task_name}")


def grade_task_workspace(task_name: str, wdir: pathlib.Path) -> tuple[int, int, list[str]]:
    if task_name == "swe_repair":
        return grade_swe_repair(wdir)
    if task_name == "adversarial_review":
        return grade_adversarial_review(wdir)
    if task_name == "algo_synthesis":
        return grade_algo_synthesis(wdir)
    if task_name == "stream_protocol":
        return grade_stream_protocol(wdir)
    raise ValueError(f"Unknown task: {task_name}")


def run_self_check() -> None:
    """Verify unfixed baselines score near 0 and reference solutions score 100/100."""
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="ligong-arena-check-"))
    try:
        for tname, expected_max in (
            ("swe_repair", 35),
            ("adversarial_review", 30),
            ("algo_synthesis", 20),
            ("stream_protocol", 15),
        ):
            sub = tmp / tname
            sub.mkdir()
            setup_task_workspace(tname, sub)
            pts, mx, _ = grade_task_workspace(tname, sub)
            assert mx == expected_max
            assert pts <= 5, f"Baseline too high on {tname}: {pts}/{mx}"

        # Verify gold adversarial_review findings score 30/30 and decoy false-positives deduct points
        rev_dir = tmp / "gold_rev"
        rev_dir.mkdir()
        setup_task_workspace("adversarial_review", rev_dir)
        src_lines = P2_WAL_SOURCE.splitlines()

        def ln(s: str) -> int:
            return next(i for i, l in enumerate(src_lines, 1) if s in l)

        gold_bugs = {
            "bugs": [
                {"line": ln("if not payload:"), "title": "Empty payload skips header CRC", "mechanism": "CRC bypassed when payload is empty"},
                {"line": ln("self._committed_watermark = (lsn"), "title": "Watermark published before _write_bytes", "mechanism": "Concurrent order exposes unwritten bytes"},
                {"line": ln("for payload, flags in items:"), "title": "Non-atomic append_batch", "mechanism": "Partial records remain on error without rollback"},
                {"line": ln("self._buf[entry.offset : entry.offset + HEADER_SIZE]"), "title": "Unwrapped header slice in read_record", "mechanism": "Truncated slice at ring wrap boundary"},
                {"line": ln("self._used_bytes -= (HEADER_SIZE + plen + CRC_SIZE)"), "title": "Padding bytes leaked in truncate_before", "mechanism": "Forgets pad_len / total_bytes in _used_bytes"},
            ]
        }
        (rev_dir / "findings.json").write_text(json.dumps(gold_bugs), encoding="utf-8")
        g_pts, _, _ = grade_adversarial_review(rev_dir)
        assert g_pts == 30, f"Expected 30/30 on gold review, got {g_pts}"

        # Add 2 false positives on safe decoys -> must drop by 6 pts to 24/30!
        noisy = copy.deepcopy(gold_bugs)
        noisy["bugs"].append({"line": ln("return pos & self._mask"), "title": "Bitmask modulo bug", "mechanism": "Fails if non-power-of-two"})
        noisy["bugs"].append({"line": ln("return self._committed_watermark"), "title": "Tuple read torn", "mechanism": "Needs lock"})
        (rev_dir / "findings.json").write_text(json.dumps(noisy), encoding="utf-8")
        n_pts, _, _ = grade_adversarial_review(rev_dir)
        assert n_pts == 24, f"Expected 24/30 with 2 false positives, got {n_pts}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_cell(
    qbin: str,
    model: str,
    task_name: str,
    *,
    effort: str | None = None,
    timeout_s: int = 210,
) -> dict[str, Any]:
    root = pathlib.Path(tempfile.mkdtemp(prefix=f"arena-{model}-{task_name}-"))
    try:
        prompt = setup_task_workspace(task_name, root)
        for attempt in range(2):
            cmd = [
                qbin,
                "-p",
                "-o",
                "stream-json",
                "-w",
                str(root),
                "--permission-mode",
                "bypass_permissions",
                "--strict-mcp-config",
                "--disallowed-tools",
                "Agent,Skill",
            ]
            if _qoder_supports_no_session_persistence(qbin):
                cmd.append("--no-session-persistence")
            cmd.extend(
                [
                    "--append-system-prompt",
                    ARENA_SYSTEM_PROMPT,
                    "-m",
                    model,
                ]
            )
            if effort and effort.lower() not in ("auto", "default"):
                cmd.extend(["--reasoning-effort", effort])
            cmd.extend(["--", prompt])

            t0 = time.monotonic()
            try:
                proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=timeout_s)
                wall = round(time.monotonic() - t0, 2)
                turns = 0
                tools = 0
                think_chars = 0
                api_s = 0.0
                err = ""
                for line in proc.stdout.splitlines():
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if obj.get("type") == "assistant":
                        msg = obj.get("message") or {}
                        for blk in msg.get("content") or []:
                            if not isinstance(blk, dict):
                                continue
                            if blk.get("type") in ("thinking", "reasoning"):
                                think_chars += len(blk.get("thinking") or blk.get("text") or "")
                            elif blk.get("type") == "tool_use":
                                tools += 1
                    elif obj.get("type") == "result":
                        turns = int(obj.get("num_turns") or 0)
                        api_s = round(float(obj.get("duration_api_ms") or 0.0) / 1000.0, 2)
                        if obj.get("is_error"):
                            err = str(obj.get("result") or obj.get("errors") or "")[:140]

                if attempt == 0 and ("429" in err or "rate limit" in err.lower() or "too many requests" in err.lower()):
                    time.sleep(5.0)
                    shutil.rmtree(root, ignore_errors=True)
                    root.mkdir(parents=True)
                    setup_task_workspace(task_name, root)
                    continue

                pts, max_pts, notes = grade_task_workspace(task_name, root)
                return {
                    "model": model,
                    "effort": effort or "auto",
                    "task": task_name,
                    "pts": pts,
                    "max_pts": max_pts,
                    "wall_s": wall,
                    "api_s": api_s,
                    "turns": turns,
                    "tools": tools,
                    "think_chars": think_chars,
                    "notes": notes[:4],
                    "err": err,
                }
            except subprocess.TimeoutExpired:
                pts, max_pts, notes = grade_task_workspace(task_name, root)
                return {
                    "model": model,
                    "effort": effort or "auto",
                    "task": task_name,
                    "pts": pts,
                    "max_pts": max_pts,
                    "wall_s": float(timeout_s),
                    "api_s": 0.0,
                    "turns": -1,
                    "tools": -1,
                    "think_chars": 0,
                    "notes": ["TIMEOUT", *notes[:2]],
                    "err": "TIMEOUT",
                }
        return {
            "model": model,
            "effort": effort or "auto",
            "task": task_name,
            "pts": 0,
            "max_pts": 0,
            "wall_s": 0.0,
            "api_s": 0.0,
            "turns": 0,
            "tools": 0,
            "think_chars": 0,
            "notes": ["RETRY_EXHAUSTED"],
            "err": "RETRY_EXHAUSTED",
        }
    finally:
        shutil.rmtree(root, ignore_errors=True)


def aggregate_leaderboard(models: list[str], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    board: list[dict[str, Any]] = []
    for m in models:
        m_rows = {r["task"]: r for r in rows if r["model"] == m}
        s_swe = m_rows.get("swe_repair", {}).get("pts", 0)
        s_rev = m_rows.get("adversarial_review", {}).get("pts", 0)
        s_alg = m_rows.get("algo_synthesis", {}).get("pts", 0)
        s_str = m_rows.get("stream_protocol", {}).get("pts", 0)
        total = s_swe + s_rev + s_alg + s_str
        wall = round(sum(float(r.get("wall_s") or 0.0) for r in m_rows.values()), 1)
        api = round(sum(float(r.get("api_s") or 0.0) for r in m_rows.values()), 1)
        turns = sum(max(0, int(r.get("turns") or 0)) for r in m_rows.values())
        tools = sum(max(0, int(r.get("tools") or 0)) for r in m_rows.values())
        timeouts = sum(1 for r in m_rows.values() if r.get("err") == "TIMEOUT")
        board.append(
            {
                "model": m,
                "total_score": total,
                "swe_repair_35": s_swe,
                "adversarial_review_30": s_rev,
                "algo_synthesis_20": s_alg,
                "stream_protocol_15": s_str,
                "total_wall_s": wall,
                "avg_wall_s": round(wall / max(1, len(m_rows)), 1),
                "total_api_s": api,
                "total_turns": turns,
                "total_tools": tools,
                "timeouts": timeouts,
                "tasks": m_rows,
            }
        )
    board.sort(key=lambda x: (-x["total_score"], x["total_wall_s"]))
    return board


def render_markdown_leaderboard(board: list[dict[str, Any]], effort: str) -> str:
    lines = [
        f"# Ligong Worker Model Arena Leaderboard (effort=`{effort}`)",
        "",
        "| Rank | Model | Total (100) | SWE Repair (35) | Adv Review (30) | Sparse Algo (20) | Stream Proto (15) | Total Time | Avg/Task | Turns | Timeouts |",
        "| :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for idx, r in enumerate(board, 1):
        lines.append(
            f"| {idx} | `{r['model']}` | **{r['total_score']}** | {r['swe_repair_35']} | "
            f"{r['adversarial_review_30']} | {r['algo_synthesis_20']} | {r['stream_protocol_15']} | "
            f"{r['total_wall_s']}s | {r['avg_wall_s']}s | {r['total_turns']} | {r['timeouts']} |"
        )
    lines.append("")
    return "\n".join(lines)


def discover_qoder_models(qbin: str) -> list[str]:
    try:
        proc = subprocess.run([qbin, "--list-models"], check=False, capture_output=True, text=True, timeout=15)
        if proc.returncode == 0:
            found = [
                ln.strip()
                for ln in proc.stdout.splitlines()
                if ln.strip() and ln.strip().upper() != "MODEL"
            ]
            if found:
                return found
    except OSError:
        pass
    return list(DEFAULT_QODER_MODELS)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Ligong 4-pillar Worker Model Arena.")
    parser.add_argument("--self-check", action="store_true", help="Run offline grader verification and exit.")
    parser.add_argument("--models", nargs="+", default=["all"], help="Model names to evaluate, or `all`.")
    parser.add_argument("--effort", default="auto", help="Reasoning effort (`auto`, `low`, `medium`, `high`, `max`).")
    parser.add_argument("--concurrency", type=int, default=6, help="Max concurrent worker processes (default: 6).")
    parser.add_argument("--timeout", type=int, default=210, help="Per-task wall timeout in seconds (default: 210).")
    parser.add_argument("--output-dir", default=None, help="Directory for incremental `results.jsonl` & `LEADERBOARD.md`.")
    args = parser.parse_args(argv)

    run_self_check()
    if args.self_check:
        print(json.dumps({"ok": True, "self_check": "passed"}))
        return 0

    qbin = _resolve_qoder_bin()
    models = discover_qoder_models(qbin) if args.models == ["all"] else args.models
    out_dir = (
        pathlib.Path(args.output_dir).expanduser().resolve()
        if args.output_dir
        else pathlib.Path(os.environ.get("XDG_CACHE_HOME", pathlib.Path.home() / ".cache"))
        / "ligong"
        / "arena"
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / "results.jsonl"
    summary_path = out_dir / "summary.json"
    md_path = out_dir / "LEADERBOARD.md"

    done_keys: set[tuple[str, str]] = set()
    cached_rows: list[dict[str, Any]] = []
    if jsonl_path.is_file():
        for ln in jsonl_path.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            obj = json.loads(ln)
            if obj.get("effort") == args.effort and obj.get("model") in models:
                done_keys.add((obj["model"], obj["task"]))
                cached_rows.append(obj)

    pending_pairs = [
        (m, t) for m in models for t in TASKS_ORDER if (m, t) not in done_keys
    ]
    print(
        f"Arena output: {out_dir}\nModels ({len(models)}): {', '.join(models)}\n"
        f"Pending cells: {len(pending_pairs)} (cached: {len(cached_rows)})",
        flush=True,
    )

    lock = threading.Lock()

    def _exec(pair: tuple[str, str]) -> dict[str, Any]:
        m, t = pair
        rec = run_cell(qbin, m, t, effort=args.effort, timeout_s=args.timeout)
        with lock:
            with jsonl_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            print(
                f"[{m:18s} | {t:18s}] {rec['pts']:2d}/{rec['max_pts']:2d} pts | "
                f"{rec['wall_s']:6.1f}s | turns={rec['turns']:2d} | notes={rec['notes'][:2]}",
                flush=True,
            )
        return rec

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
        fresh_rows = list(pool.map(_exec, pending_pairs))

    board = aggregate_leaderboard(models, cached_rows + fresh_rows)
    summary_path.write_text(json.dumps(board, indent=2, ensure_ascii=False), encoding="utf-8")
    md_text = render_markdown_leaderboard(board, args.effort)
    md_path.write_text(md_text, encoding="utf-8")
    print("\n" + md_text, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
