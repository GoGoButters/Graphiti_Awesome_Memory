import { useEffect, useState, useCallback } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { getProfiles } from '../api/profiles';
import { Card, Badge, Button } from '../components/ui';
import { Plus, ChevronRight, AlertCircle } from 'lucide-react';
import type { Profile } from '../api/types';

export default function Profiles() {
  const [profiles, setProfiles] = useState<Profile[]>([]);
  const [loading, setLoading] = useState(true);
  const [configured, setConfigured] = useState<boolean | null>(null);
  const navigate = useNavigate();

  const load = useCallback(() => {
    getProfiles()
      .then((data) => {
        setProfiles(data);
        setConfigured(true);
      })
      .catch(() => setConfigured(false))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  // Build tree: top-level + children
  const topLevel = profiles.filter((p) => !p.parent_id);
  const childrenOf = (parentId: string) => profiles.filter((p) => p.parent_id === parentId);

  const formatActivity = (val: string | null) => {
    if (!val) return '—';
    const d = new Date(val);
    if (isNaN(d.getTime())) return val;
    return d.toLocaleDateString('ru-RU', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  };

  if (loading) {
    return (
      <div className="flex items-center justify-center py-20">
        <p className="text-muted-foreground text-sm">Загрузка…</p>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h1 className="text-lg font-semibold">Профили</h1>
        <Button onClick={() => navigate('/profiles/new')} size="sm">
          <Plus size={14} />
          Новый профиль
        </Button>
      </div>

      {configured === false && (
        <Card className="p-3 border-warning/30 bg-warning/5">
          <div className="flex items-center gap-2 text-sm">
            <AlertCircle size={16} className="text-warning shrink-0" />
            <p className="text-muted-foreground">
              Настройки не завершены.{' '}
              <Link to="/settings" className="text-primary underline">
                Перейти к настройкам
              </Link>
            </p>
          </div>
        </Card>
      )}

      {topLevel.length === 0 && (
        <Card className="p-8 text-center">
          <p className="text-muted-foreground text-sm">Пока нет профилей.</p>
          <Button onClick={() => navigate('/profiles/new')} className="mt-3" size="sm">
            <Plus size={14} />
            Создать первый профиль
          </Button>
        </Card>
      )}

      <div className="space-y-2">
        {topLevel.map((profile) => {
          const children = childrenOf(profile.id);
          return (
            <div key={profile.id} className="space-y-1">
              <ProfileCard
                profile={profile}
                formatActivity={formatActivity}
                onNavigate={(id) => navigate(`/profiles/${id}`)}
              />
              {children.length > 0 && (
                <div className="ml-6 pl-4 border-l border-border space-y-1">
                  {children.map((child) => (
                    <ProfileCard
                      key={child.id}
                      profile={child}
                      formatActivity={formatActivity}
                      isChild
                      onNavigate={(id) => navigate(`/profiles/${id}`)}
                    />
                  ))}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

function ProfileCard({
  profile,
  formatActivity,
  isChild = false,
  onNavigate,
}: {
  profile: Profile;
  formatActivity: (v: string | null) => string;
  isChild?: boolean;
  onNavigate: (id: string) => void;
}) {
  return (
    <Card className={`p-3 hover:bg-surface-elevated transition-colors ${isChild ? '' : ''}`}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2 flex-wrap">
            <h3 className="font-medium text-sm truncate">{profile.name}</h3>
            <Badge tone={profile.has_key ? 'success' : 'default'}>
              {profile.has_key ? profile.key_prefix || 'ключ' : 'нет ключа'}
            </Badge>
            {!isChild && (
              <Link
                to={`/profiles/new?parent=${profile.id}`}
                className="text-xs text-muted-foreground hover:text-primary"
                onClick={(e) => e.stopPropagation()}
              >
                + Дочерний
              </Link>
            )}
          </div>
          {profile.description && (
            <p className="text-xs text-muted-foreground mt-0.5 line-clamp-2">
              {profile.description}
            </p>
          )}
          <div className="flex items-center gap-3 mt-1.5 text-xs text-muted-foreground">
            <span>{profile.episodes} записей</span>
            {profile.pending > 0 && <span>{profile.pending} в очереди</span>}
            <span>{formatActivity(profile.last_activity)}</span>
            <span className="font-mono text-[10px]">{profile.group_id}</span>
          </div>
        </div>
        <button
          onClick={() => onNavigate(profile.id)}
          className="p-1 rounded hover:bg-border text-muted-foreground hover:text-foreground transition-colors shrink-0"
        >
          <ChevronRight size={16} />
        </button>
      </div>
    </Card>
  );
}
