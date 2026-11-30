import { useEffect, useState, useCallback } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import { Tabs, Card, Input, Textarea, Button, Badge } from '../components/ui';
import { ArrowLeft, Key, RefreshCw, Trash2, AlertTriangle } from 'lucide-react';
import { getProfiles, updateProfile, issueKey, revokeKey, deleteProfile, routeTest, getRouteLog } from '../api/profiles';
import { getGraph, getEpisodes, deleteEpisode, getCommunities } from '../api/memory';
import { downloadProfileBackup } from '../api/backups';
import { KeySnippetModal } from '../components/KeySnippetModal';
import GraphViewer3D from '../components/GraphViewer3D';
import CommunityBuildControl from '../components/CommunityBuildControl';
import type { Profile, RouteLogItem } from '../api/types';
import type { Episode, Community } from '../api/memory';

export default function ProfileView() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const [profile, setProfile] = useState<Profile | null>(null);
  const [allProfiles, setAllProfiles] = useState<Profile[]>([]);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    if (!id) return;
    try {
      const profiles = await getProfiles();
      setAllProfiles(profiles);
      const found = profiles.find((p) => p.id === id);
      if (found) setProfile(found);
    } catch {
      navigate('/');
    } finally {
      setLoading(false);
    }
  }, [id, navigate]);

  useEffect(() => {
    load();
  }, [load]);

  if (loading) {
    return (
      <div className="flex items-center justify-center py-20">
        <p className="text-muted-foreground text-sm">Загрузка…</p>
      </div>
    );
  }

  if (!profile) {
    return (
      <div className="text-center py-20">
        <p className="text-muted-foreground">Профиль не найден</p>
        <Button variant="ghost" className="mt-3" onClick={() => navigate('/')}>
          Назад
        </Button>
      </div>
    );
  }

  const hasChildren = allProfiles.some((p) => p.parent_id === profile.id) || profile.parent_id;
  const familyId = profile.parent_id || profile.id;

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-3">
        <button
          onClick={() => navigate('/')}
          className="p-1 rounded hover:bg-surface text-muted-foreground"
        >
          <ArrowLeft size={18} />
        </button>
        <div className="min-w-0">
          <h1 className="text-lg font-semibold truncate">{profile.name}</h1>
          <p className="text-xs text-muted-foreground font-mono">{profile.group_id}</p>
        </div>
      </div>

      <Tabs
        tabs={[
          { id: 'overview', label: 'Обзор', content: <OverviewTab profile={profile} allProfiles={allProfiles} onUpdate={load} /> },
          { id: 'graph', label: 'Граф', content: <GraphTab groupId={profile.group_id} /> },
          { id: 'episodes', label: 'Записи', content: <EpisodesTab groupId={profile.group_id} /> },
          { id: 'communities', label: 'Темы', content: <CommunitiesTab groupId={profile.group_id} /> },
          ...(hasChildren
            ? [{ id: 'routing', label: 'Маршрутизация', content: <RoutingTab profile={profile} familyId={familyId} /> }]
            : []),
          { id: 'danger', label: 'Опасная зона', content: <DangerTab profile={profile} onDelete={() => navigate('/')} /> },
        ]}
      />
    </div>
  );
}

// Overview Tab
function OverviewTab({
  profile,
  allProfiles,
  onUpdate,
}: {
  profile: Profile;
  allProfiles: Profile[];
  onUpdate: () => void;
}) {
  const [name, setName] = useState(profile.name);
  const [description, setDescription] = useState(profile.description);
  const [parentId, setParentId] = useState(profile.parent_id || '');
  const hasChildren = allProfiles.some((p) => p.parent_id === profile.id);
  // One level: a parent can only be a top-level profile other than this one
  const parentOptions = allProfiles.filter((p) => !p.parent_id && p.id !== profile.id);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showKeyModal, setShowKeyModal] = useState(false);
  const [freshKey, setFreshKey] = useState<string | null>(null);

  const handleSave = async () => {
    setSaving(true);
    setError(null);
    try {
      await updateProfile(profile.id, {
        name: name.trim(),
        description: description.trim(),
        parent_id: parentId,
      });
      onUpdate();
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Ошибка сохранения');
    } finally {
      setSaving(false);
    }
  };

  const handleIssueKey = async () => {
    if (!window.confirm('Выпустить новый ключ? Старый ключ перестанет работать.')) return;
    try {
      const res = await issueKey(profile.id);
      setFreshKey(res.key);
      setShowKeyModal(true);
      onUpdate();
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Ошибка');
    }
  };

  const handleRevokeKey = async () => {
    if (!window.confirm('Отозвать ключ? Профиль потеряет доступ.')) return;
    try {
      await revokeKey(profile.id);
      onUpdate();
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Ошибка');
    }
  };

  return (
    <div className="space-y-4">
      <Card className="p-4 space-y-3">
        <Input label="Название" value={name} onChange={(e) => setName(e.target.value)} />
        <Textarea
          label="Описание"
          value={description}
          onChange={(e) => setDescription(e.target.value)}
        />
        <label className="block space-y-1">
          <span className="text-xs text-muted-foreground">Родительский профиль</span>
          <select
            className="w-full h-8 rounded border border-border bg-background px-2 text-sm"
            value={parentId}
            disabled={hasChildren}
            onChange={(e) => setParentId(e.target.value)}
          >
            <option value="">— нет (профиль верхнего уровня) —</option>
            {parentOptions.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
          <span className="text-xs text-muted-foreground">
            {hasChildren
              ? 'У профиля есть дочерние, поэтому он не может стать дочерним.'
              : 'Родитель читает и пишет в эту память; описание выше — инструкция для роутера.'}
          </span>
        </label>
        {error && <p className="text-sm text-error">{error}</p>}
        <Button onClick={handleSave} loading={saving} size="sm">
          Сохранить
        </Button>
      </Card>

      <Card className="p-4 space-y-3">
        <h3 className="text-sm font-semibold flex items-center gap-2">
          <Key size={14} />
          Ключ доступа
        </h3>
        <div className="flex items-center gap-2 flex-wrap">
          {profile.has_key ? (
            <>
              <Badge tone="success">{profile.key_prefix || 'ключ задан'}</Badge>
              {profile.key_created_at && (
                <span className="text-xs text-muted-foreground">
                  {new Date(profile.key_created_at).toLocaleDateString('ru-RU')}
                </span>
              )}
              <Button size="sm" variant="outline" onClick={handleIssueKey}>
                <RefreshCw size={12} />
                Выпустить новый
              </Button>
              <Button size="sm" variant="ghost" onClick={handleRevokeKey}>
                Отозвать
              </Button>
            </>
          ) : (
            <Button size="sm" onClick={handleIssueKey}>
              <Key size={12} />
              Выпустить ключ
            </Button>
          )}
          <Button size="sm" variant="ghost" onClick={() => setShowKeyModal(true)}>
            Сниппеты
          </Button>
        </div>
      </Card>

      <KeySnippetModal
        open={showKeyModal}
        onClose={() => { setShowKeyModal(false); setFreshKey(null); }}
        freshKey={freshKey}
        profileName={profile.name}
      />
    </div>
  );
}

// Graph Tab
function GraphTab({ groupId }: { groupId: string }) {
  const [graph, setGraph] = useState<{ nodes: any[]; edges: any[] } | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    getGraph(groupId, 300)
      .then((res) => {
        setGraph({
          nodes: res.nodes.map((n) => ({ ...n.data })),
          edges: res.edges.map((e) => ({ ...e.data })),
        });
      })
      .catch(() => {})
      .finally(() => setLoading(false));
  }, [groupId]);

  if (loading) return <p className="text-muted-foreground text-sm">Загрузка графа…</p>;
  if (!graph || graph.nodes.length === 0) {
    return <p className="text-muted-foreground text-sm">Нет данных графа</p>;
  }

  return (
    <div className="border border-border rounded overflow-hidden" style={{ height: 500 }}>
      <GraphViewer3D nodes={graph.nodes} edges={graph.edges} />
    </div>
  );
}

// Episodes Tab
function EpisodesTab({ groupId }: { groupId: string }) {
  const [episodes, setEpisodes] = useState<Episode[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    getEpisodes(groupId)
      .then(setEpisodes)
      .catch(() => {})
      .finally(() => setLoading(false));
  }, [groupId]);

  const handleDelete = async (uuid: string) => {
    if (!window.confirm('Удалить запись?')) return;
    try {
      await deleteEpisode(uuid);
      setEpisodes((prev) => prev.filter((e) => e.uuid !== uuid));
    } catch {}
  };

  if (loading) return <p className="text-muted-foreground text-sm">Загрузка…</p>;
  if (episodes.length === 0) return <p className="text-muted-foreground text-sm">Нет записей</p>;

  return (
    <div className="space-y-2">
      {episodes.map((ep) => (
        <Card key={ep.uuid} className="p-3">
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0 flex-1">
              <p className="text-sm text-foreground break-words line-clamp-3">{ep.content}</p>
              <div className="flex items-center gap-2 mt-1 text-xs text-muted-foreground">
                <span>{new Date(ep.created_at).toLocaleString('ru-RU')}</span>
                <span>·</span>
                <span>{ep.source}</span>
              </div>
            </div>
            <button
              onClick={() => handleDelete(ep.uuid)}
              className="p-1 text-muted-foreground hover:text-error transition-colors shrink-0"
            >
              <Trash2 size={14} />
            </button>
          </div>
        </Card>
      ))}
    </div>
  );
}

// Communities Tab
function CommunitiesTab({ groupId }: { groupId: string }) {
  const [communities, setCommunities] = useState<Community[]>([]);
  const [loading, setLoading] = useState(true);

  const load = useCallback(() => {
    getCommunities(groupId)
      .then(setCommunities)
      .catch(() => {})
      .finally(() => setLoading(false));
  }, [groupId]);

  useEffect(() => { load(); }, [load]);

  if (loading) return <p className="text-muted-foreground text-sm">Загрузка…</p>;

  return (
    <div className="space-y-3">
      <CommunityBuildControl groupId={groupId} onBuilt={load} />
      {communities.length === 0 ? (
        <p className="text-muted-foreground text-sm">Сообщества ещё не построены</p>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
          {communities.map((c) => (
            <Card key={c.uuid} className="p-3">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <p className="font-medium text-sm">{c.name || 'Без названия'}</p>
                  <p className="text-xs text-muted-foreground mt-0.5 line-clamp-3">
                    {c.summary || 'Нет сводки'}
                  </p>
                </div>
                <Badge>{c.members}</Badge>
              </div>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}

// Routing Tab
function RoutingTab({ familyId }: { profile: Profile; familyId: string }) {
  const [testText, setTestText] = useState('');
  const [testResult, setTestResult] = useState<{
    parts: { group_id: string; memory: string; text: string }[];
    fallback: string;
    ms: number;
  } | null>(null);
  const [testLoading, setTestLoading] = useState(false);
  const [log, setLog] = useState<RouteLogItem[]>([]);
  const [logLoading, setLogLoading] = useState(false);

  const handleTest = async () => {
    if (!testText.trim()) return;
    setTestLoading(true);
    try {
      const result = await routeTest(familyId, { text: testText });
      setTestResult(result);
    } catch {
      setTestResult(null);
    } finally {
      setTestLoading(false);
    }
  };

  useEffect(() => {
    setLogLoading(true);
    getRouteLog(familyId)
      .then(setLog)
      .catch(() => {})
      .finally(() => setLogLoading(false));
  }, [familyId]);

  return (
    <div className="space-y-4">
      <Card className="p-4 space-y-3">
        <h3 className="text-sm font-semibold">Тест маршрутизации</h3>
        <Textarea
          value={testText}
          onChange={(e) => setTestText(e.target.value)}
          placeholder="Введите текст для проверки маршрутизации…"
        />
        <Button size="sm" onClick={handleTest} loading={testLoading} disabled={!testText.trim()}>
          Проверить
        </Button>
        {testResult && (
          <div className="space-y-1">
            <p className="text-xs text-muted-foreground">Результат за {testResult.ms} мс:</p>
            <div className="flex flex-wrap gap-1">
              {testResult.parts.map((part, i) => (
                <Badge key={i} tone="info">
                  {part.memory}: {part.text.slice(0, 50)}
                </Badge>
              ))}
            </div>
          </div>
        )}
      </Card>

      <Card className="p-4 space-y-3">
        <h3 className="text-sm font-semibold">История маршрутизации</h3>
        {logLoading ? (
          <p className="text-muted-foreground text-sm">Загрузка…</p>
        ) : log.length === 0 ? (
          <p className="text-muted-foreground text-sm">Нет записей</p>
        ) : (
          <div className="space-y-2 max-h-96 overflow-y-auto">
            {log.map((item, i) => (
              <div key={i} className="p-2 bg-surface-elevated rounded text-xs space-y-1">
                <div className="text-muted-foreground">
                  {new Date(item.at).toLocaleString('ru-RU')} · {item.ms} мс
                </div>
                <p className="text-foreground break-words">{item.text}</p>
                <div className="flex flex-wrap gap-1">
                  {item.parts.map((p, j) => (
                    <Badge key={j} tone="default">
                      {p.memory}: {p.text.slice(0, 30)}
                    </Badge>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
}

// Danger Tab
function DangerTab({ profile, onDelete }: { profile: Profile; onDelete: () => void }) {
  const [confirmName, setConfirmName] = useState('');
  const [deleteData, setDeleteData] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleDelete = async () => {
    if (confirmName !== profile.name) return;
    setDeleting(true);
    setError(null);
    try {
      await deleteProfile(profile.id, deleteData);
      onDelete();
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Ошибка удаления');
    } finally {
      setDeleting(false);
    }
  };

  const handleBackup = async () => {
    try {
      const blob = await downloadProfileBackup(profile.group_id);
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${profile.group_id}.tar.gz`;
      a.click();
      window.URL.revokeObjectURL(url);
    } catch {}
  };

  return (
    <div className="space-y-4">
      <Card className="p-4 space-y-3 border-error/30">
        <div className="flex items-center gap-2 text-error">
          <AlertTriangle size={16} />
          <h3 className="text-sm font-semibold">Удаление профиля</h3>
        </div>
        <p className="text-sm text-muted-foreground">
          {deleteData
            ? 'Все данные профиля будут удалены. Создаётся автоматический бэкап.'
            : 'Профиль будет удалён из системы. Данные в базе останутся.'}
        </p>

        <label className="flex items-center gap-2 cursor-pointer">
          <input
            type="checkbox"
            checked={deleteData}
            onChange={(e) => setDeleteData(e.target.checked)}
            className="rounded border-border"
          />
          <span className="text-sm">Удалить данные вместе с профилем</span>
        </label>

        <div className="space-y-1">
          <label className="text-sm text-muted-foreground">
            Введите название профиля для подтверждения:
          </label>
          <Input
            value={confirmName}
            onChange={(e) => setConfirmName(e.target.value)}
            placeholder={profile.name}
          />
        </div>

        {error && <p className="text-sm text-error">{error}</p>}

        <div className="flex gap-2">
          <Button
            variant="danger"
            onClick={handleDelete}
            disabled={confirmName !== profile.name}
            loading={deleting}
          >
            <Trash2 size={14} />
            Удалить профиль
          </Button>
          <Button variant="outline" onClick={handleBackup}>
            Скачать бэкап
          </Button>
        </div>
      </Card>
    </div>
  );
}
