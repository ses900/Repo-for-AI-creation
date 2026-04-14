# filesystem-mcp

A local-first MCP server for reading, searching, and exploring files — built with Python and FastMCP.

All operations are **sandboxed** to a configurable root directory, so your LLM can never escape it.

---

## Features

| Tool | Description |
|------|-------------|
| `fs_read_file` | Read file content with optional line range |
| `fs_list_directory` | Paginated directory listing with metadata |
| `fs_search_files` | Find files/dirs by glob pattern |
| `fs_grep` | Search text inside files with context lines |
| `fs_file_info` | File/directory metadata (size, MIME, timestamps) |
| `fs_tree` | Visual directory tree (like `tree`) |

---

## Requirements

- Python ≥ 3.10
- pip

---

## Installation

```bash
git clone https://github.com/YOUR_USERNAME/filesystem-mcp.git
cd filesystem-mcp
pip install -r requirements.txt
```

---

## Usage

### Run directly (stdio transport)

```bash
# Serve the current working directory
python server.py

# Serve a specific root directory
FS_ROOT=/home/user/projects python server.py
```

### Environment variables

| Variable | Default | Description |
|----------|---------|-------------|
| `FS_ROOT` | `.` (cwd) | Sandbox root — all paths are resolved against this |
| `FS_MAX_FILE_MB` | `10` | Max file size in MB for `fs_read_file` |
| `FS_MAX_LINES` | `5000` | Max lines returned by `fs_read_file` |
| `FS_MAX_MATCHES` | `500` | Max matches returned by `fs_grep` |
| `FS_MAX_TREE` | `500` | Max entries in `fs_tree` output |

---

## Connect to Claude Desktop

Add this to your `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "filesystem": {
      "command": "python",
      "args": ["/absolute/path/to/filesystem-mcp/server.py"],
      "env": {
        "FS_ROOT": "/absolute/path/to/your/project"
      }
    }
  }
}
```

Config file locations:
- **macOS**: `~/Library/Application Support/Claude/claude_desktop_config.json`
- **Windows**: `%APPDATA%\Claude\claude_desktop_config.json`
- **Linux**: `~/.config/Claude/claude_desktop_config.json`

---

## Connect to VS Code (Copilot / Continue)

Add to `.vscode/mcp.json` in your workspace:

```json
{
  "servers": {
    "filesystem": {
      "type": "stdio",
      "command": "python",
      "args": ["${workspaceFolder}/filesystem-mcp/server.py"],
      "env": { "FS_ROOT": "${workspaceFolder}" }
    }
  }
}
```

---

## Tool Reference

### `fs_read_file`
Read the content of a text file.

```
path          required  File path relative to FS_ROOT
start_line    optional  First line to return (1-based)
end_line      optional  Last line to return (1-based)
encoding      optional  Text encoding (default: utf-8)
```

### `fs_list_directory`
List directory contents with metadata.

```
path            optional  Directory path (default: ".")
show_hidden     optional  Include dot-files (default: false)
limit           optional  Max entries per page (default: 50)
offset          optional  Pagination offset (default: 0)
response_format optional  "markdown" or "json" (default: markdown)
```

### `fs_search_files`
Find files by name using glob patterns.

```
pattern         required  Glob pattern, e.g. "*.py", "test_*"
root            optional  Search root (default: ".")
recursive       optional  Search subdirectories (default: true)
include_dirs    optional  Include matching dirs (default: false)
limit           optional  Max results (default: 50)
response_format optional  "markdown" or "json"
```

### `fs_grep`
Search text content inside files.

```
query           required  Text to search for
root            optional  Search root (default: ".")
file_pattern    optional  Filter files, e.g. "*.py" (default: "*")
recursive       optional  Search subdirs (default: true)
case_sensitive  optional  Case-sensitive match (default: false)
context_lines   optional  Lines of context around match (default: 0)
limit           optional  Max matches (default: 50)
```

### `fs_file_info`
Get metadata for a file or directory.

```
path            required  File or directory path
response_format optional  "markdown" or "json"
```

### `fs_tree`
Display a directory tree.

```
root        optional  Root directory (default: ".")
max_depth   optional  Traversal depth 1–8 (default: 3)
show_hidden optional  Include dot-files (default: false)
dirs_only   optional  Show only directories (default: false)
```

---

## Security

- **Sandbox**: every path is resolved against `FS_ROOT`; directory traversal (`../`) is blocked.
- **Read-only**: all tools are annotated `readOnlyHint: true` — no writes, no deletes.
- **Size limits**: large files and huge result sets are capped to protect memory.
- **Binary safety**: `fs_read_file` and `fs_grep` skip binary files automatically.

---

## License

MIT
