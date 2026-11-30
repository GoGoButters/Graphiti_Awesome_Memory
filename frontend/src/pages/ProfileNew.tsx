import { useEffect, useState, useCallback } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { createProfile, getPresets, routeTest } from '../api/profiles';
import { Input, Textarea, Button, Card, Badge } from '../components/ui';
import { KeySnippetModal } from '../components/KeySnippetModal';
import { ArrowLeft, Route, Sparkles } from 'lucide-react';
import type { Preset } from '../api/types';

export default function ProfileNew() {
  const [searchParams] = useSearchParams();
  const parentId = searchParams.get('parent') || null;
  const navigate = useNavigate();

  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [presets, setPresets] = useState<Preset[]>([]);
  const [selectedPreset, setSelectedPreset] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [freshKey, setFreshKey] = useState<string | null>(null);
  const [profileName, setProfileName] = useState('');

  // Route test state
  const [testText, setTestText] = useState('');
  const [testResult, setTestResult] = useState<{
    parts: { group_id: string; memory: string; text: string }[];
    fallback: string;
    ms: number;
  } | null>(null);
  const [testLoading, setTestLoading] = useState(false);

  useEffect(() => {
    if (parentId) {
      getPresets().then(setPresets).catch(() => {});
    }
  }, [parentId]);

  const handlePresetSelect = (preset: Preset) => {
    setSelectedPreset(preset.id);
    setName(preset.name);
    setDescription(preset.description);
  };

  const handleRouteTest = useCallback(async () => {
    if (!parentId || !testText.trim()) return;
    setTestLoading(true);
    try {
      const result = await routeTest(parentId, {
        text: testText,
        descriptions: { __new__: description },
        draft_name: name || 'новый профиль',
      });
      setTestResult(result);
    } catch (err: any) {
      setTestResult(null);
    } finally {
      setTestLoading(false);
    }
  }, [parentId, testText, description, name]);

  const handleCreate = async () => {
    if (!name.trim()) {
      setError('Введите название');
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const res = await createProfile({
        name: name.trim(),
        description: description.trim(),
        parent_id: parentId || undefined,
        preset: selectedPreset || undefined,
      });
      setFreshKey(res.key);
      setProfileName(res.profile.name);
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Ошибка создания профиля');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="space-y-4 max-w-2xl">
      <div className="flex items-center gap-3">
        <button
          onClick={() => navigate(-1)}
          className="p-1 rounded hover:bg-surface text-muted-foreground"
        >
          <ArrowLeft size={18} />
        </button>
        <h1 className="text-lg font-semibold">
          {parentId ? 'Новый дочерний профиль' : 'Новый профиль'}
        </h1>
      </div>

      {/* Preset picker for children */}
      {parentId && presets.length > 0 && (
        <div className="space-y-2">
          <p className="text-sm text-muted-foreground">
            Выберите шаблон или заполните вручную:
          </p>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            {presets.map((preset) => (
              <button
                key={preset.id}
                onClick={() => handlePresetSelect(preset)}
                className={`text-left p-3 rounded border transition-colors ${
                  selectedPreset === preset.id
                    ? 'border-primary bg-primary/5'
                    : 'border-border bg-surface hover:bg-surface-elevated'
                }`}
              >
                <p className="font-medium text-sm">{preset.name}</p>
                <p className="text-xs text-muted-foreground mt-0.5">
                  для: {preset.agents}
                </p>
              </button>
            ))}
          </div>
        </div>
      )}

      <Card className="p-4 space-y-3">
        <Input
          label="Название"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="Например: Рабочие задачи"
          required
        />
        <Textarea
          label="Описание"
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          placeholder={
            parentId
              ? 'Опишите, что хранится здесь и что НЕ относится — это инструкция для роутера'
              : 'Краткое описание профиля'
          }
          help={
            parentId
              ? 'Описание используется роутером для определения, куда направлять новые записи.'
              : undefined
          }
        />

        {/* Route test panel for children */}
        {parentId && (
          <div className="pt-2 border-t border-border space-y-3">
            <div className="flex items-center gap-2">
              <Route size={14} className="text-muted-foreground" />
              <span className="text-sm font-medium">Проверка маршрутизации</span>
            </div>
            <Textarea
              value={testText}
              onChange={(e) => setTestText(e.target.value)}
              placeholder="Введите пример текста для проверки маршрутизации…"
              className="min-h-[60px]"
            />
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                variant="outline"
                onClick={handleRouteTest}
                disabled={!testText.trim() || testLoading}
                loading={testLoading}
              >
                <Sparkles size={12} />
                Проверить
              </Button>
            </div>
            {testResult && (
              <div className="space-y-1">
                <p className="text-xs text-muted-foreground">
                  Результат за {testResult.ms} мс:
                </p>
                <div className="flex flex-wrap gap-1">
                  {testResult.parts.map((part, i) => (
                    <Badge key={i} tone="info">
                      {part.memory}: {part.text.slice(0, 40)}
                      {part.text.length > 40 ? '…' : ''}
                    </Badge>
                  ))}
                </div>
                {testResult.fallback && (
                  <p className="text-xs text-warning">
                    Fallback: {testResult.fallback}
                  </p>
                )}
              </div>
            )}
          </div>
        )}

        {error && <p className="text-sm text-error">{error}</p>}

        <div className="flex gap-2 pt-2">
          <Button onClick={handleCreate} loading={loading}>
            Создать профиль
          </Button>
          <Button variant="ghost" onClick={() => navigate(-1)}>
            Отмена
          </Button>
        </div>
      </Card>

      <KeySnippetModal
        open={!!freshKey}
        onClose={() => {
          setFreshKey(null);
          navigate('/');
        }}
        freshKey={freshKey}
        profileName={profileName}
      />
    </div>
  );
}
