import { useState } from 'react';
import { Modal, CodeBlock } from './ui';
import { buildSnippets, MCP_TOOLS_NOTE } from '../lib/snippets';
import { Key, AlertTriangle } from 'lucide-react';

interface KeySnippetModalProps {
  open: boolean;
  onClose: () => void;
  freshKey: string | null; // null = show placeholder
  profileName?: string;
}

const PLACEHOLDER_KEY = 'gm_ВАШ_КЛЮЧ';

export function KeySnippetModal({ open, onClose, freshKey, profileName }: KeySnippetModalProps) {
  const [activeSnippet, setActiveSnippet] = useState(0);
  const key = freshKey || PLACEHOLDER_KEY;
  const url = window.location.origin + '/mcp';
  const snippets = buildSnippets({ key, url });

  const snippet = snippets[activeSnippet];

  return (
    <Modal open={open} onClose={onClose} title="Ключ профиля" size="lg">
      <div className="space-y-4">
        {freshKey && (
          <div className="p-3 border border-warning/30 bg-warning/5 rounded text-sm">
            <div className="flex items-start gap-2">
              <AlertTriangle size={14} className="text-warning mt-0.5 shrink-0" />
              <div>
                <p className="font-medium text-warning">Сохраните ключ — он больше не будет показан!</p>
                <p className="text-muted-foreground text-xs mt-1">
                  Ключ для профиля «{profileName}» показан только один раз.
                </p>
              </div>
            </div>
          </div>
        )}

        {freshKey && (
          <div className="p-3 bg-surface-elevated rounded border border-border">
            <p className="text-xs text-muted-foreground mb-1">Ваш ключ:</p>
            <code className="text-sm font-mono break-all text-foreground">{freshKey}</code>
          </div>
        )}

        <div className="border-t border-border pt-4">
          <h3 className="text-sm font-semibold mb-3 flex items-center gap-2">
            <Key size={14} />
            Интеграция
          </h3>

          <div className="flex flex-wrap gap-1 mb-3">
            {snippets.map((s, i) => (
              <button
                key={s.id}
                onClick={() => setActiveSnippet(i)}
                className={`px-2 py-1 text-xs rounded border transition-colors ${
                  activeSnippet === i
                    ? 'bg-primary text-primary-foreground border-primary'
                    : 'bg-surface border-border text-muted-foreground hover:text-foreground'
                }`}
              >
                {s.title}
              </button>
            ))}
          </div>

          <CodeBlock code={snippet.code} language={snippet.language} />

          <div className="mt-3 p-2 bg-surface-elevated rounded border border-border">
            <p className="text-xs text-muted-foreground">
              <span className="font-medium text-foreground-secondary">MCP:</span>{' '}
              {MCP_TOOLS_NOTE}
            </p>
          </div>
        </div>
      </div>
    </Modal>
  );
}
