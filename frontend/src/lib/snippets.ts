export interface SnippetConfig {
  key: string; // The actual API key or placeholder
  url: string; // The MCP/REST base URL
}

export interface Snippet {
  id: string;
  title: string;
  language: string;
  code: string;
}

export function buildSnippets(config: SnippetConfig): Snippet[] {
  const { key, url } = config;
  const mcpUrl = url;
  const restUrl = url.replace(/\/mcp\/?$/, '') + '/v1';

  return [
    {
      id: 'hermes',
      title: 'Hermes Agent',
      language: 'yaml',
      code: `# ~/.hermes/config.yaml
mcp_servers:
  graphiti-memory:
    url: "${mcpUrl}"
    headers:
      Authorization: "Bearer \${GRAPHITI_MEMORY_KEY}"

# ~/.hermes/.env
GRAPHITI_MEMORY_KEY=${key}

# Затем в чате:
# /reload-mcp`,
    },
    {
      id: 'opencode',
      title: 'opencode',
      language: 'json',
      code: JSON.stringify(
        {
          $schema: 'https://opencode.ai/config.json',
          mcp: {
            'graphiti-memory': {
              type: 'remote',
              url: mcpUrl,
              enabled: true,
              headers: {
                Authorization: `Bearer ${key}`,
              },
            },
          },
        },
        null,
        2
      ),
    },
    {
      id: 'claude-code',
      title: 'Claude Code',
      language: 'bash',
      code: `claude mcp add --transport http graphiti-memory ${mcpUrl} --header "Authorization: Bearer ${key}"`,
    },
    {
      id: 'codex',
      title: 'Codex',
      language: 'toml',
      code: `# ~/.codex/config.toml
[mcp_servers.graphiti-memory]
url = "${mcpUrl}"
bearer_token_env_var = "GRAPHITI_MEMORY_KEY"

# В окружении:
export GRAPHITI_MEMORY_KEY=${key}`,
    },
    {
      id: 'cursor',
      title: 'Cursor',
      language: 'json',
      code: JSON.stringify(
        {
          mcpServers: {
            'graphiti-memory': {
              url: mcpUrl,
              headers: {
                Authorization: `Bearer ${key}`,
              },
            },
          },
        },
        null,
        2
      ),
    },
    {
      id: 'vscode',
      title: 'VS Code',
      language: 'json',
      code: JSON.stringify(
        {
          servers: {
            'graphiti-memory': {
              type: 'http',
              url: mcpUrl,
              headers: {
                Authorization: `Bearer ${key}`,
              },
            },
          },
        },
        null,
        2
      ),
    },
    {
      id: 'gemini',
      title: 'Gemini CLI',
      language: 'json',
      code: JSON.stringify(
        {
          mcpServers: {
            'graphiti-memory': {
              httpUrl: mcpUrl,
              headers: {
                Authorization: `Bearer ${key}`,
              },
            },
          },
        },
        null,
        2
      ),
    },
    {
      id: 'windsurf',
      title: 'Windsurf',
      language: 'json',
      code: JSON.stringify(
        {
          mcpServers: {
            'graphiti-memory': {
              serverUrl: mcpUrl,
              headers: {
                Authorization: `Bearer ${key}`,
              },
            },
          },
        },
        null,
        2
      ),
    },
    {
      id: 'claude-desktop',
      title: 'Claude Desktop',
      language: 'json',
      code: JSON.stringify(
        {
          mcpServers: {
            'graphiti-memory': {
              command: 'npx',
              args: buildClaudeDesktopArgs(mcpUrl),
              env: {
                GRAPHITI_AUTH: `Bearer ${key}`,
              },
            },
          },
        },
        null,
        2
      ),
    },
    {
      id: 'rest',
      title: 'REST API',
      language: 'bash',
      code: `# Записать память
curl -X POST ${restUrl}/memory \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"text": "Важная информация"}'

# Поиск
curl -X POST ${restUrl}/search \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{"query": "что помнишь?", "limit": 8}'

# Активность
curl ${restUrl}/activity?days=3 \\
  -H "Authorization: Bearer ${key}"`,
    },
  ];
}

function buildClaudeDesktopArgs(mcpUrl: string): string[] {
  const args = ['-y', 'mcp-remote', mcpUrl, '--header', 'Authorization:${GRAPHITI_AUTH}'];
  try {
    const u = new URL(mcpUrl);
    if (u.protocol === 'http:' && !['localhost', '127.0.0.1'].includes(u.hostname)) {
      args.push('--allow-http');
    }
  } catch {
    // ignore
  }
  return args;
}

export const MCP_TOOLS_NOTE = `Инструменты MCP: memory_recall, memory_save, memory_activity, memory_overview`;
