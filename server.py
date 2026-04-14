"""
Filesystem MCP Server
A local-first MCP server for reading, searching, and exploring files.
All operations are sandboxed to a configurable root directory.
"""

import json
import os
import fnmatch
import mimetypes
import stat
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Optional, List

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field, field_validator, ConfigDict

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# Sandbox root: set FS_ROOT env var, or defaults to current working directory.
# All paths are resolved and validated against this root.
FS_ROOT = Path(os.environ.get("FS_ROOT", ".")).resolve()

# Safety limits (override via env vars)
MAX_FILE_SIZE_MB = int(os.environ.get("FS_MAX_FILE_MB", "10"))
MAX_READ_LINES   = int(os.environ.get("FS_MAX_LINES",   "5000"))
MAX_GREP_MATCHES = int(os.environ.get("FS_MAX_MATCHES", "500"))
MAX_TREE_ENTRIES = int(os.environ.get("FS_MAX_TREE",    "500"))

# ---------------------------------------------------------------------------
# Server initialisation
# ---------------------------------------------------------------------------

mcp = FastMCP(
    "filesystem_mcp",
    instructions=(
        f"Filesystem tools sandboxed to: {FS_ROOT}. "
        "Use fs_list_directory or fs_tree to explore, fs_read_file to read, "
        "fs_search_files to find by name, fs_grep to search content, "
        "fs_file_info to inspect metadata."
    ),
)

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

class ResponseFormat(str, Enum):
    MARKDOWN = "markdown"
    JSON     = "json"


def _resolve(raw: str) -> Path:
    """Resolve *raw* against FS_ROOT and guard against directory traversal."""
    # Treat absolute paths as relative to FS_ROOT
    p = Path(raw.lstrip("/\\"))
    resolved = (FS_ROOT / p).resolve()
    if not str(resolved).startswith(str(FS_ROOT)):
        raise ValueError(
            f"Path '{raw}' escapes the sandbox root '{FS_ROOT}'. "
            "Use paths relative to the root directory."
        )
    return resolved


def _rel(path: Path) -> str:
    """Return a display path relative to FS_ROOT."""
    try:
        return str(path.relative_to(FS_ROOT))
    except ValueError:
        return str(path)


def _fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def _fmt_time(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _is_text(path: Path, sample_size: int = 8192) -> bool:
    """Heuristic: True when the file looks like text."""
    mime, _ = mimetypes.guess_type(str(path))
    if mime and not mime.startswith("text"):
        return False
    try:
        with open(path, "rb") as fh:
            chunk = fh.read(sample_size)
        chunk.decode("utf-8")
        return True
    except (UnicodeDecodeError, OSError):
        return False


def _file_info_dict(path: Path) -> dict:
    s = path.stat()
    return {
        "path":       _rel(path),
        "name":       path.name,
        "type":       "directory" if path.is_dir() else "file",
        "size_bytes": s.st_size if path.is_file() else None,
        "size_human": _fmt_size(s.st_size) if path.is_file() else None,
        "modified":   _fmt_time(s.st_mtime),
        "created":    _fmt_time(s.st_ctime),
        "permissions": oct(stat.S_IMODE(s.st_mode)),
        "is_text":    _is_text(path) if path.is_file() else None,
    }

# ---------------------------------------------------------------------------
# Tool: fs_read_file
# ---------------------------------------------------------------------------

class ReadFileInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    path: str = Field(
        ...,
        description="File path relative to the sandbox root (e.g. 'src/main.py', 'README.md')",
        min_length=1,
    )
    start_line: Optional[int] = Field(
        default=None,
        description="First line to return (1-based, inclusive). Omit to start at the beginning.",
        ge=1,
    )
    end_line: Optional[int] = Field(
        default=None,
        description="Last line to return (1-based, inclusive). Omit to read to end of file.",
        ge=1,
    )
    encoding: str = Field(
        default="utf-8",
        description="File encoding (default: 'utf-8'). Try 'latin-1' for legacy files.",
    )

    @field_validator("end_line")
    @classmethod
    def end_after_start(cls, v: Optional[int], info) -> Optional[int]:
        start = info.data.get("start_line")
        if v is not None and start is not None and v < start:
            raise ValueError("end_line must be >= start_line")
        return v


@mcp.tool(
    name="fs_read_file",
    annotations={
        "title": "Read File",
        "readOnlyHint":    True,
        "destructiveHint": False,
        "idempotentHint":  True,
        "openWorldHint":   False,
    },
)
async def fs_read_file(params: ReadFileInput) -> str:
    """Read the content of a text file, with optional line range selection.

    Returns the raw file content as a string. Large files are subject to the
    MAX_READ_LINES and MAX_FILE_SIZE_MB limits configured on the server.

    Args:
        params (ReadFileInput):
            - path (str): File path relative to the sandbox root.
            - start_line (Optional[int]): First line (1-based). Default: 1.
            - end_line (Optional[int]): Last line (1-based). Default: end of file.
            - encoding (str): Text encoding. Default: 'utf-8'.

    Returns:
        str: File content, prefixed with a header showing path and line range.
    """
    try:
        resolved = _resolve(params.path)
    except ValueError as e:
        return f"Error: {e}"

    if not resolved.exists():
        return f"Error: File '{params.path}' not found. Use fs_list_directory to browse available files."
    if not resolved.is_file():
        return f"Error: '{params.path}' is a directory. Use fs_list_directory to list its contents."
    if not _is_text(resolved):
        return (
            f"Error: '{params.path}' appears to be a binary file and cannot be read as text. "
            "Use fs_file_info to inspect its metadata."
        )

    size_mb = resolved.stat().st_size / (1024 * 1024)
    if size_mb > MAX_FILE_SIZE_MB:
        return (
            f"Error: File is {size_mb:.1f} MB, exceeding the {MAX_FILE_SIZE_MB} MB limit. "
            "Use start_line/end_line to read a specific section."
        )

    try:
        with open(resolved, encoding=params.encoding, errors="replace") as fh:
            lines = fh.readlines()
    except OSError as e:
        return f"Error reading file: {e}"

    total_lines = len(lines)
    start = (params.start_line or 1) - 1          # convert to 0-based
    end   = min(params.end_line or total_lines, total_lines)

    if start >= total_lines:
        return f"Error: start_line {params.start_line} exceeds file length ({total_lines} lines)."

    slice_lines = lines[start:end]
    if len(slice_lines) > MAX_READ_LINES:
        slice_lines = slice_lines[:MAX_READ_LINES]
        truncated = f"\n[Truncated at {MAX_READ_LINES} lines. Use start_line/end_line to page.]"
    else:
        truncated = ""

    header = (
        f"# {_rel(resolved)}\n"
        f"Lines {start + 1}–{start + len(slice_lines)} of {total_lines}\n\n"
    )
    return header + "".join(slice_lines) + truncated


# ---------------------------------------------------------------------------
# Tool: fs_list_directory
# ---------------------------------------------------------------------------

class ListDirInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    path: str = Field(
        default=".",
        description="Directory path relative to the sandbox root. Defaults to '.' (root).",
    )
    show_hidden: bool = Field(
        default=False,
        description="Include hidden files and directories (names starting with '.').",
    )
    limit: int = Field(
        default=50,
        description="Maximum number of entries to return per page.",
        ge=1, le=200,
    )
    offset: int = Field(
        default=0,
        description="Number of entries to skip for pagination.",
        ge=0,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format: 'markdown' (human-readable) or 'json' (machine-readable).",
    )


@mcp.tool(
    name="fs_list_directory",
    annotations={
        "title": "List Directory",
        "readOnlyHint":    True,
        "destructiveHint": False,
        "idempotentHint":  True,
        "openWorldHint":   False,
    },
)
async def fs_list_directory(params: ListDirInput) -> str:
    """List the contents of a directory with file metadata and pagination.

    Returns entries sorted: directories first, then files, both alphabetically.

    Args:
        params (ListDirInput):
            - path (str): Directory path relative to the sandbox root.
            - show_hidden (bool): Include dot-files. Default: False.
            - limit (int): Max entries per page (1–200). Default: 50.
            - offset (int): Pagination offset. Default: 0.
            - response_format (str): 'markdown' or 'json'. Default: 'markdown'.

    Returns:
        str: Directory listing with name, type, size, and last-modified date.
    """
    try:
        resolved = _resolve(params.path)
    except ValueError as e:
        return f"Error: {e}"

    if not resolved.exists():
        return f"Error: Directory '{params.path}' not found."
    if not resolved.is_dir():
        return f"Error: '{params.path}' is a file. Use fs_read_file to read it."

    try:
        all_entries = list(resolved.iterdir())
    except PermissionError:
        return f"Error: Permission denied reading '{params.path}'."

    if not params.show_hidden:
        all_entries = [e for e in all_entries if not e.name.startswith(".")]

    # Sort: dirs first, then files, both A-Z
    all_entries.sort(key=lambda e: (0 if e.is_dir() else 1, e.name.lower()))

    total = len(all_entries)
    page  = all_entries[params.offset : params.offset + params.limit]
    has_more    = total > params.offset + len(page)
    next_offset = params.offset + len(page) if has_more else None

    entries_data = []
    for entry in page:
        try:
            entries_data.append(_file_info_dict(entry))
        except OSError:
            entries_data.append({"path": _rel(entry), "name": entry.name, "type": "unknown"})

    if params.response_format == ResponseFormat.JSON:
        return json.dumps({
            "directory":   _rel(resolved),
            "total":       total,
            "count":       len(entries_data),
            "offset":      params.offset,
            "has_more":    has_more,
            "next_offset": next_offset,
            "entries":     entries_data,
        }, indent=2)

    # Markdown output
    lines = [f"## 📁 {_rel(resolved) or '.'}\n",
             f"*{total} entries – showing {params.offset + 1}–{params.offset + len(entries_data)}*\n",
             f"| Name | Type | Size | Modified |",
             f"|------|------|------|----------|"]
    for e in entries_data:
        icon = "📁" if e["type"] == "directory" else "📄"
        size = e.get("size_human") or "—"
        lines.append(f"| {icon} `{e['name']}` | {e['type']} | {size} | {e.get('modified','—')} |")
    if has_more:
        lines.append(f"\n*More entries available. Use offset={next_offset} to continue.*")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Tool: fs_search_files
# ---------------------------------------------------------------------------

class SearchFilesInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    pattern: str = Field(
        ...,
        description="Glob pattern to match file/directory names (e.g. '*.py', 'test_*', 'README*').",
        min_length=1,
    )
    root: str = Field(
        default=".",
        description="Directory to search in (relative to sandbox root). Defaults to '.'.",
    )
    recursive: bool = Field(
        default=True,
        description="Search subdirectories recursively. Default: True.",
    )
    include_dirs: bool = Field(
        default=False,
        description="Include matching directories in results. Default: False (files only).",
    )
    limit: int = Field(
        default=50,
        description="Maximum number of results to return.",
        ge=1, le=500,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format: 'markdown' or 'json'.",
    )


@mcp.tool(
    name="fs_search_files",
    annotations={
        "title": "Search Files by Name",
        "readOnlyHint":    True,
        "destructiveHint": False,
        "idempotentHint":  True,
        "openWorldHint":   False,
    },
)
async def fs_search_files(params: SearchFilesInput) -> str:
    """Find files and/or directories whose names match a glob pattern.

    Supports wildcards: '*' (any chars), '?' (single char), '[abc]' (char sets).

    Args:
        params (SearchFilesInput):
            - pattern (str): Glob pattern, e.g. '*.py', 'test_*', '*.{md,txt}'.
            - root (str): Search root relative to sandbox. Default: '.'.
            - recursive (bool): Search subdirectories. Default: True.
            - include_dirs (bool): Include matching directories. Default: False.
            - limit (int): Max results (1–500). Default: 50.
            - response_format (str): 'markdown' or 'json'.

    Returns:
        str: List of matching paths with metadata.
    """
    try:
        resolved_root = _resolve(params.root)
    except ValueError as e:
        return f"Error: {e}"

    if not resolved_root.is_dir():
        return f"Error: '{params.root}' is not a directory."

    matches = []
    try:
        iterator = resolved_root.rglob(params.pattern) if params.recursive else resolved_root.glob(params.pattern)
        for entry in iterator:
            if entry.is_dir() and not params.include_dirs:
                continue
            matches.append(entry)
            if len(matches) >= params.limit:
                break
    except (OSError, PermissionError) as e:
        return f"Error during search: {e}"

    if not matches:
        return (
            f"No files matching `{params.pattern}` found under `{_rel(resolved_root) or '.'}`.\n"
            "Try a broader pattern like `*keyword*`, or check the root path."
        )

    truncated = len(matches) >= params.limit

    if params.response_format == ResponseFormat.JSON:
        results = []
        for m in matches:
            try:
                results.append(_file_info_dict(m))
            except OSError:
                results.append({"path": _rel(m), "name": m.name})
        return json.dumps({
            "pattern":   params.pattern,
            "root":      _rel(resolved_root) or ".",
            "count":     len(results),
            "truncated": truncated,
            "results":   results,
        }, indent=2)

    lines = [
        f"## 🔍 Search: `{params.pattern}` in `{_rel(resolved_root) or '.'}`",
        f"*{len(matches)} result(s){' (limit reached — refine your pattern)' if truncated else ''}*\n",
    ]
    for m in matches:
        icon = "📁" if m.is_dir() else "📄"
        try:
            s = m.stat()
            meta = f"  _{_fmt_size(s.st_size)}, {_fmt_time(s.st_mtime)}_" if m.is_file() else ""
        except OSError:
            meta = ""
        lines.append(f"- {icon} `{_rel(m)}`{meta}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Tool: fs_grep
# ---------------------------------------------------------------------------

class GrepInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    query: str = Field(
        ...,
        description="Text string to search for inside files.",
        min_length=1,
    )
    root: str = Field(
        default=".",
        description="Directory to search in (relative to sandbox root). Defaults to '.'.",
    )
    file_pattern: str = Field(
        default="*",
        description="Glob pattern to filter which files to search (e.g. '*.py', '*.md'). Default: '*' (all text files).",
    )
    recursive: bool = Field(
        default=True,
        description="Search subdirectories recursively. Default: True.",
    )
    case_sensitive: bool = Field(
        default=False,
        description="Case-sensitive matching. Default: False.",
    )
    context_lines: int = Field(
        default=0,
        description="Number of lines of context to show before and after each match (0–5).",
        ge=0, le=5,
    )
    limit: int = Field(
        default=50,
        description="Maximum number of matches to return.",
        ge=1, le=500,
    )


@mcp.tool(
    name="fs_grep",
    annotations={
        "title": "Search File Contents",
        "readOnlyHint":    True,
        "destructiveHint": False,
        "idempotentHint":  True,
        "openWorldHint":   False,
    },
)
async def fs_grep(params: GrepInput) -> str:
    """Search for a text string inside files and return matching lines with context.

    Only searches text files; binary files are automatically skipped.

    Args:
        params (GrepInput):
            - query (str): Text to search for.
            - root (str): Search root relative to sandbox. Default: '.'.
            - file_pattern (str): Glob to select files (e.g. '*.py'). Default: '*'.
            - recursive (bool): Search subdirectories. Default: True.
            - case_sensitive (bool): Case-sensitive matching. Default: False.
            - context_lines (int): Lines of context around each match (0–5). Default: 0.
            - limit (int): Max matches returned (1–500). Default: 50.

    Returns:
        str: Matching lines grouped by file, with line numbers and optional context.
    """
    try:
        resolved_root = _resolve(params.root)
    except ValueError as e:
        return f"Error: {e}"

    if not resolved_root.is_dir():
        return f"Error: '{params.root}' is not a directory."

    needle = params.query if params.case_sensitive else params.query.lower()

    # Collect candidate files
    try:
        iterator = resolved_root.rglob(params.file_pattern) if params.recursive else resolved_root.glob(params.file_pattern)
        candidates = [p for p in iterator if p.is_file()]
    except OSError as e:
        return f"Error collecting files: {e}"

    results: dict[str, list[str]] = {}  # rel_path -> formatted lines
    total_matches = 0
    files_searched = 0
    limit_hit = False

    for file_path in candidates:
        if not _is_text(file_path):
            continue
        size_mb = file_path.stat().st_size / (1024 * 1024)
        if size_mb > MAX_FILE_SIZE_MB:
            continue
        try:
            with open(file_path, encoding="utf-8", errors="replace") as fh:
                raw_lines = fh.readlines()
        except OSError:
            continue

        files_searched += 1
        file_matches: list[str] = []

        for i, line in enumerate(raw_lines):
            haystack = line if params.case_sensitive else line.lower()
            if needle in haystack:
                start_ctx = max(0, i - params.context_lines)
                end_ctx   = min(len(raw_lines), i + params.context_lines + 1)
                for j in range(start_ctx, end_ctx):
                    marker = ">" if j == i else " "
                    file_matches.append(f"  {marker} {j + 1:4d} | {raw_lines[j].rstrip()}")
                if params.context_lines:
                    file_matches.append("  ···")
                total_matches += 1
                if total_matches >= params.limit:
                    limit_hit = True
                    break
        if file_matches:
            results[_rel(file_path)] = file_matches
        if limit_hit:
            break

    if not results:
        return (
            f"No matches for `{params.query}` in `{_rel(resolved_root) or '.'}`"
            f" ({files_searched} file(s) searched).\n"
            "Tip: check spelling, or use case_sensitive=False."
        )

    lines = [
        f"## 🔎 Grep: `{params.query}` in `{_rel(resolved_root) or '.'}`",
        f"*{total_matches} match(es) across {len(results)} file(s)"
        f"{' — limit reached' if limit_hit else ''}*\n",
    ]
    for rel, match_lines in results.items():
        lines.append(f"### 📄 `{rel}`")
        lines.extend(match_lines)
        lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Tool: fs_file_info
# ---------------------------------------------------------------------------

class FileInfoInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    path: str = Field(
        ...,
        description="Path to a file or directory (relative to sandbox root).",
        min_length=1,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format: 'markdown' or 'json'.",
    )


@mcp.tool(
    name="fs_file_info",
    annotations={
        "title": "File / Directory Metadata",
        "readOnlyHint":    True,
        "destructiveHint": False,
        "idempotentHint":  True,
        "openWorldHint":   False,
    },
)
async def fs_file_info(params: FileInfoInput) -> str:
    """Return detailed metadata for a file or directory.

    Includes: name, type, size, permissions, modification/creation timestamps,
    MIME type, and whether the file is human-readable text.

    Args:
        params (FileInfoInput):
            - path (str): File or directory path relative to sandbox root.
            - response_format (str): 'markdown' or 'json'. Default: 'markdown'.

    Returns:
        str: Metadata report for the given path.
    """
    try:
        resolved = _resolve(params.path)
    except ValueError as e:
        return f"Error: {e}"

    if not resolved.exists():
        return f"Error: '{params.path}' does not exist. Use fs_list_directory to browse."

    try:
        info = _file_info_dict(resolved)
    except OSError as e:
        return f"Error reading metadata: {e}"

    mime, encoding = mimetypes.guess_type(str(resolved))
    info["mime_type"] = mime or "unknown"
    info["text_encoding"] = encoding

    if params.response_format == ResponseFormat.JSON:
        return json.dumps(info, indent=2)

    icon = "📁" if info["type"] == "directory" else "📄"
    lines = [
        f"## {icon} `{info['name']}`",
        f"**Full path**: `{info['path']}`",
        f"**Type**: {info['type']}",
    ]
    if info["type"] == "file":
        lines += [
            f"**Size**: {info['size_human']} ({info['size_bytes']:,} bytes)",
            f"**MIME type**: {info['mime_type']}",
            f"**Text file**: {'Yes' if info.get('is_text') else 'No (binary)'}",
        ]
    lines += [
        f"**Modified**: {info['modified']}",
        f"**Created**: {info['created']}",
        f"**Permissions**: {info['permissions']}",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Tool: fs_tree
# ---------------------------------------------------------------------------

class TreeInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    root: str = Field(
        default=".",
        description="Root directory for the tree (relative to sandbox root). Default: '.'.",
    )
    max_depth: int = Field(
        default=3,
        description="Maximum depth to traverse (1–8). Default: 3.",
        ge=1, le=8,
    )
    show_hidden: bool = Field(
        default=False,
        description="Include hidden entries (dot-files). Default: False.",
    )
    dirs_only: bool = Field(
        default=False,
        description="Show only directories (omit files). Default: False.",
    )


@mcp.tool(
    name="fs_tree",
    annotations={
        "title": "Directory Tree",
        "readOnlyHint":    True,
        "destructiveHint": False,
        "idempotentHint":  True,
        "openWorldHint":   False,
    },
)
async def fs_tree(params: TreeInput) -> str:
    """Display a visual directory tree, like the Unix `tree` command.

    Useful for getting a quick overview of a project's structure. Output is
    capped at MAX_TREE_ENTRIES to protect against enormous directory trees.

    Args:
        params (TreeInput):
            - root (str): Root path relative to sandbox. Default: '.'.
            - max_depth (int): How deep to traverse (1–8). Default: 3.
            - show_hidden (bool): Include dot-files. Default: False.
            - dirs_only (bool): Omit files, show directories only. Default: False.

    Returns:
        str: ASCII/Unicode directory tree with entry counts.
    """
    try:
        resolved_root = _resolve(params.root)
    except ValueError as e:
        return f"Error: {e}"

    if not resolved_root.is_dir():
        return f"Error: '{params.root}' is not a directory."

    lines = [f"📁 {_rel(resolved_root) or '.'}"]
    entry_count = 0

    def _walk(path: Path, prefix: str, depth: int) -> None:
        nonlocal entry_count
        if depth > params.max_depth or entry_count >= MAX_TREE_ENTRIES:
            return
        try:
            children = sorted(path.iterdir(), key=lambda e: (0 if e.is_dir() else 1, e.name.lower()))
        except PermissionError:
            lines.append(f"{prefix}└── [permission denied]")
            return

        if not params.show_hidden:
            children = [c for c in children if not c.name.startswith(".")]
        if params.dirs_only:
            children = [c for c in children if c.is_dir()]

        for i, child in enumerate(children):
            if entry_count >= MAX_TREE_ENTRIES:
                lines.append(f"{prefix}└── … (limit of {MAX_TREE_ENTRIES} entries reached)")
                return
            is_last   = (i == len(children) - 1)
            connector = "└── " if is_last else "├── "
            icon      = "📁 " if child.is_dir() else "   "
            lines.append(f"{prefix}{connector}{icon}{child.name}")
            entry_count += 1
            if child.is_dir():
                extension = "    " if is_last else "│   "
                _walk(child, prefix + extension, depth + 1)

    _walk(resolved_root, "", 1)

    summary = f"\n*{entry_count} entr{'y' if entry_count == 1 else 'ies'} shown"
    if entry_count >= MAX_TREE_ENTRIES:
        summary += f" (limit reached — lower max_depth or use fs_list_directory)"
    summary += "*"
    lines.append(summary)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys
    print(f"Starting filesystem_mcp  |  root: {FS_ROOT}", file=sys.stderr)
    mcp.run()  # stdio transport — perfect for local use
