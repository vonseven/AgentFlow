"""原子文件读写、双指纹快照、路径安全约束与并发锁工具（纯标准库）。"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import json
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any, Iterator

from .errors import IntegrityError, SimLabError, StateError, ensure

TEXT_EXTENSIONS = frozenset(
    {
        ".md",
        ".txt",
        ".json",
        ".yaml",
        ".yml",
        ".html",
        ".htm",
        ".css",
        ".js",
        ".ts",
        ".py",
        ".csv",
        ".xml",
        ".svg",
        ".ini",
        ".toml",
    }
)


def utc_now_iso() -> str:
    """返回带本地时区偏移的标准 ISO-8601 时间戳（精确到秒）。"""
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def parse_iso_timestamp(value: str) -> datetime.datetime:
    """严格解析 ISO-8601 时间戳，用于跨时区/跨日比较。"""
    try:
        dt = datetime.datetime.fromisoformat(value)
    except Exception as exc:
        raise IntegrityError("INVALID_TIMESTAMP", f"无效时间格式：{value}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt


def canonical_json_bytes(data: Any) -> bytes:
    """规范化 JSON 字节序列（用于稳定摘要计算）。"""
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def sha256_data(data: Any) -> str:
    return sha256_bytes(canonical_json_bytes(data))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def read_text_utf8(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def read_json(path: Path) -> Any:
    ensure(path.is_file(), "FILE_NOT_FOUND", f"缺少 JSON 文件：{path}")
    try:
        return json.loads(read_text_utf8(path))
    except json.JSONDecodeError as exc:
        raise IntegrityError("INVALID_JSON", f"JSON 解析失败：{path}（{exc}）") from exc


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """原子落盘：先写同目录临时文件并 fsync，再原子替换，防止半写损坏。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


def atomic_write_text(path: Path, text: str, *, newline: str = "\n") -> None:
    """统一以 UTF-8 + 指定换行原子写入文本（默认纯 LF）。"""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if newline != "\n":
        normalized = normalized.replace("\n", newline)
    atomic_write_bytes(path, normalized.encode("utf-8"))


def atomic_write_json(path: Path, data: Any) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(path, text, newline="\n")


def safe_resolve_under(root: Path, rel_or_path: str | Path) -> Path:
    """校验目标路径严格位于 root 内部且不经由符号链接/目录联接越界。"""
    root_real = root.resolve()
    candidate = Path(rel_or_path)
    if not candidate.is_absolute():
        candidate = root_real / candidate
    # 逐段检查现有前缀是否有 symlink/junction
    cur = root_real
    try:
        rel_parts = candidate.relative_to(root_real).parts
    except ValueError as exc:
        raise IntegrityError("PATH_OUT_OF_BOUNDS", f"路径越界：{rel_or_path} 不在 {root_real} 内") from exc
    for part in rel_parts:
        cur = cur / part
        if cur.exists() and (cur.is_symlink() or (hasattr(cur, "is_junction") and cur.is_junction())):
            raise IntegrityError("FORBIDDEN_LINK", f"禁止通过符号链接或目录联接访问：{cur}")
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root_real)
    except ValueError as exc:
        raise IntegrityError("PATH_OUT_OF_BOUNDS", f"解析后路径越界：{resolved} 不在 {root_real} 内") from exc
    return resolved


def fingerprint_file(path: Path, *, treat_as_text: bool | None = None) -> dict[str, Any]:
    """计算文件双指纹：原始字节 SHA-256 永远保留；有效 UTF-8 文本附加规范化 LF 指纹与换行统计。"""
    ensure(path.is_file(), "FILE_NOT_FOUND", f"目标文件不存在：{path}")
    raw = path.read_bytes()
    raw_sha = sha256_bytes(raw)
    info: dict[str, Any] = {
        "raw_sha256": raw_sha,
        "size_bytes": len(raw),
        "is_text": False,
        "canonical_sha256": None,
        "has_bom": raw.startswith(b"\xef\xbb\xbf"),
        "crlf_count": 0,
        "lf_only_count": 0,
    }
    should_check_text = treat_as_text if treat_as_text is not None else (path.suffix.lower() in TEXT_EXTENSIONS)
    if should_check_text and b"\x00" not in raw:
        try:
            decoded = raw.decode("utf-8")
            crlf = decoded.count("\r\n")
            lf_only = decoded.count("\n") - crlf
            canonical = decoded.replace("\r\n", "\n").replace("\r", "\n")
            info["is_text"] = True
            info["canonical_sha256"] = sha256_bytes(canonical.encode("utf-8"))
            info["crlf_count"] = crlf
            info["lf_only_count"] = lf_only
        except UnicodeDecodeError:
            info["is_text"] = False
    return info


def compare_fingerprints(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    allow_lf_equivalence: bool = False,
) -> dict[str, Any]:
    """比较前后双指纹，区分：无变化 / 仅换行漂移 / 真实内容变化。

    严禁把仅换行漂移当作真实业务修改，也严禁在严格模式下静默放行换行变化。
    """
    raw_same = before.get("raw_sha256") == after.get("raw_sha256")
    if raw_same:
        return {"status": "identical", "raw_changed": False, "content_changed": False, "eol_only": False}

    both_text = bool(before.get("is_text")) and bool(after.get("is_text"))
    bom_same = before.get("has_bom") == after.get("has_bom")
    canonical_same = (
        both_text
        and bom_same
        and before.get("canonical_sha256") is not None
        and before.get("canonical_sha256") == after.get("canonical_sha256")
    )
    if canonical_same:
        return {
            "status": "eol_drift_allowed" if allow_lf_equivalence else "eol_drift_blocked",
            "raw_changed": True,
            "content_changed": False,
            "eol_only": True,
            "before_crlf": before.get("crlf_count", 0),
            "after_crlf": after.get("crlf_count", 0),
            "before_raw_sha256": before.get("raw_sha256"),
            "after_raw_sha256": after.get("raw_sha256"),
        }
    return {
        "status": "content_changed",
        "raw_changed": True,
        "content_changed": True,
        "eol_only": False,
        "before_raw_sha256": before.get("raw_sha256"),
        "after_raw_sha256": after.get("raw_sha256"),
    }


def snapshot_directory(
    root: Path,
    *,
    ignore_names: set[str] | None = None,
    ignore_prefixes: tuple[str, ...] = (),
) -> dict[str, dict[str, Any]]:
    """递归采集目录文件双指纹树（拒绝符号链接与目录联接）。"""
    ignored = ignore_names or {"__pycache__", ".git", ".venv"}
    result: dict[str, dict[str, Any]] = {}
    if not root.exists():
        return result
    root_real = root.resolve()
    for item in sorted(root_real.rglob("*")):
        rel = item.relative_to(root_real).as_posix()
        parts = item.relative_to(root_real).parts
        if any(p in ignored for p in parts):
            continue
        if any(rel == pref or rel.startswith(pref + "/") for pref in ignore_prefixes):
            continue
        if item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
            raise IntegrityError("FORBIDDEN_LINK", f"隔离目录禁止符号链接或目录联接：{rel}")
        if item.is_file():
            result[rel] = fingerprint_file(item)
    return dict(sorted(result.items()))


@contextlib.contextmanager
def run_exclusive_lock(lock_path: Path, owner: str) -> Iterator[None]:
    """基于原子创建文件（O_CREAT | O_EXCL）的轻量单写入者锁，防止并发双写。"""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    token = f"{owner}|{os.getpid()}|{uuid.uuid4().hex[:8]}|{utc_now_iso()}"
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        existing = ""
        with contextlib.suppress(OSError):
            existing = lock_path.read_text(encoding="utf-8", errors="replace").strip()
        raise StateError(
            "LOCK_BUSY",
            f"控制区正在被其他写入操作占用：{lock_path}（持有者：{existing or '未知'}）",
            details={"lock_path": str(lock_path), "holder": existing},
        ) from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token + "\n")
        yield
    finally:
        with contextlib.suppress(OSError):
            lock_path.unlink()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"
