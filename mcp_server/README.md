# Graphiti MCP Server

MCP server for Graphiti episodic memory platform.

## Installation

```bash
pip install -r requirements.txt
```

## Usage

### stdio mode (default)
```bash
python graphiti_mcp.py
```

### HTTP server mode
```bash
python graphiti_mcp.py --server
```

## Environment Variables

- `GRAPHITI_API_BASE_URL` - Adapter API URL (default: http://localhost:8000)
- `GRAPHITI_API_KEY` - API key (default: adapter-secret-api-key)
- `GRAPHITI_PROFILE` - `full` (default) or `code`
- `GRAPHITI_USER_ID` - pin every operation to one scope (required for `code`)

## Tools

Profile `full`:

| Tool | Description |
|------|-------------|
| `graphiti_append_memory` | Add memory to user's knowledge graph |
| `graphiti_query_memory` | Semantic search across user memories (facts + related topics) |
| `graphiti_recall_context` | Topics + facts formatted as conversation context |
| `graphiti_get_profile` | Overview of the user's memory grouped by topic (communities) |
| `graphiti_get_episodes` | Get user episode history |
| `graphiti_delete_file` | Delete file data |
| `graphiti_get_user_stats` | Get user statistics |

Profile `code` (scope pinned, no deletes):

| Tool | Description |
|------|-------------|
| `code_recall` | "Темы" (matching communities) + "Факты" for a query |
| `code_topics` | Overview of the whole scope by topic |
| `code_append_request` / `code_append_result` / `code_append_project` | Typed writes |

Topics are community summaries maintained by the adapter (nightly incremental
update with the fast model, see the main README).

## Docker

```bash
docker build -t graphiti-mcp mcp_server/
docker run -p 8000:8000 -e GRAPHITI_API_BASE_URL=http://adapter:8000 graphiti-mcp
```
