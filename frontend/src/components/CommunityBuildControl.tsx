import { useCallback, useEffect, useRef, useState } from 'react';
import { getCommunityStatus, buildCommunities } from '../api/memory';
import { Button, Badge } from './ui';

interface Props {
  groupId: string;
  variant?: 'dark' | 'light';
  onBuilt?: () => void;
}

const formatDate = (value?: string | null) => {
  if (!value) return '';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
};

export default function CommunityBuildControl({ groupId, variant = 'light', onBuilt }: Props) {
  const [status, setStatus] = useState<{
    status: string;
    error?: string | null;
    built?: number;
    last_built_at?: string | null;
  } | null>(null);
  const lastStatus = useRef<string | undefined>();
  const onBuiltRef = useRef(onBuilt);
  onBuiltRef.current = onBuilt;

  const loadStatus = useCallback(() => {
    return getCommunityStatus(groupId)
      .then((res) => {
        if (lastStatus.current === 'running' && res.status === 'done') {
          onBuiltRef.current?.();
        }
        lastStatus.current = res.status;
        setStatus(res);
      })
      .catch(() => undefined);
  }, [groupId]);

  useEffect(() => {
    loadStatus();
  }, [loadStatus]);

  useEffect(() => {
    if (status?.status !== 'running') return;
    const timer = window.setInterval(loadStatus, 5000);
    return () => window.clearInterval(timer);
  }, [status?.status, loadStatus]);

  const handleBuild = () => {
    const confirmed = window.confirm(
      'Построение сообществ сгруппирует сущности в тематические кластеры и запросит у LLM сводку для каждого. ' +
      'Для большого графа это сотни запросов и может занять от нескольких минут до часа. Продолжить?'
    );
    if (!confirmed) return;
    buildCommunities(groupId)
      .then(() => {
        lastStatus.current = 'running';
        setStatus((prev) => ({ ...(prev || {}), status: 'running', error: null }));
      })
      .catch((err) =>
        setStatus((prev) => ({
          ...(prev || {}),
          status: 'error',
          error: err?.response?.data?.detail || err?.message,
        }))
      );
  };

  const running = status?.status === 'running';
  const built = status?.built || 0;

  return (
    <div className="flex items-center gap-2 flex-wrap">
      <Button onClick={handleBuild} disabled={running || !status} variant={variant === 'dark' ? 'primary' : 'primary'}>
        {running ? 'Строим…' : built > 0 ? 'Перестроить' : 'Построить'}
      </Button>
      {running && <Badge tone="info">Идёт построение…</Badge>}
      {status?.status === 'error' && (
        <Badge tone="error">{status.error || 'Ошибка'}</Badge>
      )}
      {!running && built > 0 && (
        <span className="text-xs text-muted-foreground">
          {built} сообществ · {formatDate(status?.last_built_at)}
        </span>
      )}
      {!running && !built && status && (
        <span className="text-xs text-muted-foreground">Ещё не построены</span>
      )}
    </div>
  );
}
