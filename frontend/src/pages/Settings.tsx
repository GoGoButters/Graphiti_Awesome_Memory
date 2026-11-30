import { useEffect, useState, useCallback, useRef } from 'react';
import { Card, Input, Textarea, Button, Badge, Modal } from '../components/ui';
import {
  getSettings,
  testSlot,
  saveSettings,
  restoreSettings,
  changePassword,
  getReembedStatus,
} from '../api/settings';
import { getBackups, runBackup, downloadFullBackup, restoreBackup } from '../api/backups';
import { Save, RotateCcw, CheckCircle, XCircle, Loader2, Upload, Download } from 'lucide-react';
import type { SettingsResponse, SettingSlot, SettingField } from '../api/types';

export default function Settings() {
  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [slotValues, setSlotValues] = useState<Record<string, { base_url: string; api_key: string; model: string }>>({});
  const [fieldValues, setFieldValues] = useState<Record<string, string>>({});
  const [slotTestResults, setSlotTestResults] = useState<Record<string, { ok: boolean; ms?: number; error?: string }>>({});
  const [slotTesting, setSlotTesting] = useState<Record<string, boolean>>({});
  const [checkErrors, setCheckErrors] = useState<Record<string, { ok: boolean; error?: string }>>({});
  const [reembedConfirm, setReembedConfirm] = useState(false);
  const [reembedProgress, setReembedProgress] = useState<{ status: string; done: number; total: number; stage?: string; error?: string } | null>(null);

  // Password
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmNewPassword, setConfirmNewPassword] = useState('');
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [passwordSuccess, setPasswordSuccess] = useState(false);

  // Backups
  const [backups, setBackups] = useState<{ name: string; size: number; created_at: string }[]>([]);
  const [backupRunning, setBackupRunning] = useState(false);

  const reembedPollRef = useRef<ReturnType<typeof setInterval>>();

  const loadSettings = useCallback(async () => {
    try {
      const s = await getSettings();
      setSettings(s);
      // Initialize slot values
      const sv: Record<string, { base_url: string; api_key: string; model: string }> = {};
      for (const [slotName, slot] of Object.entries(s.slots)) {
        // slot.base_url / slot.model are the names of the settings fields
        const str = (k: string) => {
          const v = s.values[k];
          return typeof v === 'string' ? v : '';
        };
        sv[slotName] = {
          base_url: str(slot.base_url),
          api_key: '',
          model: str(slot.model),
        };
      }
      setSlotValues(sv);

      // Initialize field values
      const fv: Record<string, string> = {};
      for (const field of s.fields) {
        const val = s.values[field.key];
        fv[field.key] =
          val === null || val === undefined || typeof val === 'object' ? '' : String(val);
      }
      setFieldValues(fv);

      // Reembed progress
      if (s.reembed.status === 'running') {
        setReembedProgress(s.reembed);
        startReembedPoll();
      }
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Ошибка загрузки настроек');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadSettings();
    return () => {
      if (reembedPollRef.current) clearInterval(reembedPollRef.current);
    };
  }, [loadSettings]);

  // Load backups
  useEffect(() => {
    getBackups()
      .then((res) => setBackups(res.backups))
      .catch(() => {});
  }, []);

  const startReembedPoll = () => {
    if (reembedPollRef.current) clearInterval(reembedPollRef.current);
    reembedPollRef.current = setInterval(async () => {
      try {
        const status = await getReembedStatus();
        setReembedProgress(status);
        if (status.status !== 'running') {
          if (reembedPollRef.current) clearInterval(reembedPollRef.current);
        }
      } catch {}
    }, 3000);
  };

  const handleTestSlot = async (slotName: string) => {
    if (!settings) return;
    const vals = slotValues[slotName];
    setSlotTesting((prev) => ({ ...prev, [slotName]: true }));
    try {
      const result = await testSlot({
        slot: slotName,
        base_url: vals.base_url,
        api_key: vals.api_key || '__keep__',
        model: vals.model,
      });
      setSlotTestResults((prev) => ({
        ...prev,
        [slotName]: { ok: result.ok, ms: result.ms, error: result.error },
      }));
    } catch (err: any) {
      setSlotTestResults((prev) => ({
        ...prev,
        [slotName]: { ok: false, error: err.response?.data?.error || 'Ошибка' },
      }));
    } finally {
      setSlotTesting((prev) => ({ ...prev, [slotName]: false }));
    }
  };

  const handleSave = async (reembed = false) => {
    if (!settings) return;
    setSaving(true);
    setCheckErrors({});

    const values: Record<string, string> = { ...fieldValues };
    // Include slot values
    for (const slotName of Object.keys(settings.slots)) {
      const vals = slotValues[slotName];
      const slot = settings.slots[slotName];
      values[slot.base_url] = vals.base_url;
      values[slot.api_key] = vals.api_key || '__keep__';
      values[slot.model] = vals.model;
    }

    try {
      await saveSettings(values, reembed);
      await loadSettings();
    } catch (err: any) {
      const raw = err.response?.data;
      // FastAPI wraps the error body in `detail`: a string or {message, checks, needs_reembed}
      const data = raw && typeof raw.detail === 'object' && raw.detail !== null ? raw.detail : raw;
      if (data?.needs_reembed) {
        setReembedConfirm(true);
      }
      if (data?.checks) {
        setCheckErrors(data.checks);
      }
      if (typeof data?.detail === 'string') {
        setError(data.detail);
      } else if (data?.message) {
        setError(data.message);
      }
    } finally {
      setSaving(false);
    }
  };

  const handleRestore = async () => {
    if (!window.confirm('Восстановить последнюю рабочую конфигурацию?')) return;
    try {
      await restoreSettings();
      await loadSettings();
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Ошибка');
    }
  };

  const handleChangePassword = async () => {
    setPasswordError(null);
    setPasswordSuccess(false);
    if (newPassword.length < 8) {
      setPasswordError('Пароль должен быть не менее 8 символов');
      return;
    }
    if (newPassword !== confirmNewPassword) {
      setPasswordError('Пароли не совпадают');
      return;
    }
    try {
      await changePassword({ current: currentPassword, new: newPassword });
      setPasswordSuccess(true);
      setCurrentPassword('');
      setNewPassword('');
      setConfirmNewPassword('');
    } catch (err: any) {
      setPasswordError(err.response?.data?.detail || 'Ошибка');
    }
  };

  const handleRunBackup = async () => {
    setBackupRunning(true);
    try {
      await runBackup();
      const res = await getBackups();
      setBackups(res.backups);
    } catch {}
    setBackupRunning(false);
  };

  const handleDownloadFull = async () => {
    try {
      const blob = await downloadFullBackup();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'graphiti-backup.tar.gz';
      a.click();
      window.URL.revokeObjectURL(url);
    } catch {}
  };

  const handleRestoreBackup = async (file: File) => {
    if (!window.confirm('Восстановить из бэкапа?')) return;
    try {
      await restoreBackup(file);
      alert('Восстановление завершено');
    } catch (err: any) {
      alert('Ошибка: ' + (err.response?.data?.detail || err.message));
    }
  };

  if (loading) {
    return (
      <div className="flex items-center justify-center py-20">
        <p className="text-muted-foreground text-sm">Загрузка…</p>
      </div>
    );
  }

  if (!settings) {
    return (
      <div className="text-center py-20">
        <p className="text-muted-foreground">Не удалось загрузить настройки</p>
      </div>
    );
  }

  const slotEntries = Object.entries(settings.slots);
  const fieldsByGroup: Record<string, SettingField[]> = {};
  for (const field of settings.fields) {
    if (!fieldsByGroup[field.group]) fieldsByGroup[field.group] = [];
    fieldsByGroup[field.group].push(field);
  }

  return (
    <div className="space-y-6 max-w-3xl">
      <div className="flex items-center justify-between">
        <h1 className="text-lg font-semibold">Настройки</h1>
      </div>

      {/* Reembed progress */}
      {reembedProgress && reembedProgress.status === 'running' && (
        <Card className="p-4 border-info/30 bg-info/5">
          <div className="flex items-center gap-2 mb-2">
            <Loader2 size={16} className="animate-spin text-info" />
            <span className="text-sm font-medium text-info">Пересчёт векторов…</span>
          </div>
          <div className="w-full bg-surface-elevated rounded-full h-2 overflow-hidden">
            <div
              className="bg-info h-full transition-all"
              style={{
                width: reembedProgress.total > 0
                  ? `${(reembedProgress.done / reembedProgress.total) * 100}%`
                  : '0%',
              }}
            />
          </div>
          <p className="text-xs text-muted-foreground mt-1">
            {reembedProgress.done} / {reembedProgress.total}
            {reembedProgress.stage && ` · ${reembedProgress.stage}`}
          </p>
        </Card>
      )}

      {/* Model Slots */}
      <div className="space-y-3">
        <h2 className="text-sm font-semibold text-foreground-secondary">Модели</h2>
        {slotEntries.map(([slotName, slot]) => (
          <SlotCard
            key={slotName}
            name={slotName}
            slot={slot}
            keyHint={(() => {
              const v = settings.values[slot.api_key];
              return typeof v === 'object' && v?.set ? `задан ${v.hint || ''}`.trim() : 'не задан';
            })()}
            values={slotValues[slotName]}
            onChange={(vals) => setSlotValues((prev) => ({ ...prev, [slotName]: vals }))}
            onTest={() => handleTestSlot(slotName)}
            testing={slotTesting[slotName]}
            testResult={slotTestResults[slotName]}
            checkError={checkErrors[slotName]}
          />
        ))}
      </div>

      {/* Field Groups */}
      {Object.entries(fieldsByGroup).map(([groupId, fields]) => (
        <Card key={groupId} className="p-4 space-y-3">
          <h2 className="text-sm font-semibold text-foreground-secondary">
            {settings.groups[groupId] || groupId}
          </h2>
          {fields.map((field) => (
            <FieldInput
              key={field.key}
              field={field}
              value={fieldValues[field.key] || ''}
              onChange={(v) => setFieldValues((prev) => ({ ...prev, [field.key]: v }))}
            />
          ))}
        </Card>
      ))}

      {/* Save bar */}
      <div className="sticky bottom-0 bg-background border-t border-border py-3 flex items-center gap-3">
        <Button onClick={() => handleSave(false)} loading={saving}>
          <Save size={14} />
          Сохранить
        </Button>
        <Button variant="outline" onClick={handleRestore}>
          <RotateCcw size={14} />
          Восстановить
        </Button>
        {error && <p className="text-sm text-error flex-1">{error}</p>}
      </div>

      {/* Reembed confirm modal */}
      <Modal
        open={reembedConfirm}
        onClose={() => setReembedConfirm(false)}
        title="Пересчёт векторов"
      >
        <div className="space-y-3">
          <p className="text-sm text-muted-foreground">
            Все векторы будут пересчитаны новой моделью. Поиск будет хуже до окончания пересчёта.
            Продолжить?
          </p>
          <div className="flex gap-2">
            <Button onClick={() => { setReembedConfirm(false); handleSave(true); }}>
              Да, пересчитать
            </Button>
            <Button variant="ghost" onClick={() => setReembedConfirm(false)}>
              Отмена
            </Button>
          </div>
        </div>
      </Modal>

      {/* Password section */}
      <Card className="p-4 space-y-3">
        <h2 className="text-sm font-semibold text-foreground-secondary">Пароль администратора</h2>
        <Input
          label="Текущий пароль"
          type="password"
          value={currentPassword}
          onChange={(e) => setCurrentPassword(e.target.value)}
        />
        <Input
          label="Новый пароль"
          type="password"
          value={newPassword}
          onChange={(e) => setNewPassword(e.target.value)}
        />
        <Input
          label="Подтверждение"
          type="password"
          value={confirmNewPassword}
          onChange={(e) => setConfirmNewPassword(e.target.value)}
        />
        {passwordError && <p className="text-sm text-error">{passwordError}</p>}
        {passwordSuccess && <p className="text-sm text-success">Пароль изменён</p>}
        <Button size="sm" onClick={handleChangePassword}>
          Сменить пароль
        </Button>
      </Card>

      {/* Backups section */}
      <Card className="p-4 space-y-3">
        <h2 className="text-sm font-semibold text-foreground-secondary">Бэкапы</h2>
        <div className="flex items-center gap-2 flex-wrap">
          <Button size="sm" variant="outline" onClick={handleRunBackup} loading={backupRunning}>
            Создать сейчас
          </Button>
          <Button size="sm" variant="outline" onClick={handleDownloadFull}>
            <Download size={12} />
            Скачать всё
          </Button>
          <label className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-sm font-medium rounded border border-border bg-surface hover:bg-surface-elevated cursor-pointer">
            <Upload size={12} />
            Восстановить
            <input
              type="file"
              accept=".tar.gz,.tgz"
              className="hidden"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) handleRestoreBackup(file);
                e.target.value = '';
              }}
            />
          </label>
        </div>
        {backups.length > 0 && (
          <div className="space-y-1 mt-2">
            {backups.map((b) => (
              <div key={b.name} className="flex items-center justify-between text-xs p-2 bg-surface-elevated rounded">
                <span className="font-mono truncate">{b.name}</span>
                <span className="text-muted-foreground">
                  {(b.size / 1024).toFixed(1)} КБ · {new Date(b.created_at).toLocaleDateString('ru-RU')}
                </span>
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
}

// Slot Card component
function SlotCard({
  name,
  slot,
  keyHint,
  values,
  onChange,
  onTest,
  testing,
  testResult,
  checkError,
}: {
  name: string;
  slot: SettingSlot;
  keyHint: string;
  values: { base_url: string; api_key: string; model: string };
  onChange: (v: { base_url: string; api_key: string; model: string }) => void;
  onTest: () => void;
  testing: boolean;
  testResult?: { ok: boolean; ms?: number; error?: string };
  checkError?: { ok: boolean; error?: string };
}) {
  return (
    <Card className="p-4 space-y-3">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-medium">{slot.label || name}</h3>
        <div className="flex items-center gap-2">
          {testResult && (
            testResult.ok ? (
              <Badge tone="success"><CheckCircle size={10} />{testResult.ms}мс</Badge>
            ) : (
              <Badge tone="error"><XCircle size={10} />{testResult.error || 'Ошибка'}</Badge>
            )
          )}
          {checkError && !checkError.ok && (
            <Badge tone="error">{checkError.error}</Badge>
          )}
        </div>
      </div>
      {slot.help && <p className="text-xs text-muted-foreground">{slot.help}</p>}
      <Input
        label="Base URL"
        value={values.base_url}
        onChange={(e) => onChange({ ...values, base_url: e.target.value })}
        placeholder="https://…/v1"
      />
      <Input
        label="API Key"
        type="password"
        value={values.api_key}
        onChange={(e) => onChange({ ...values, api_key: e.target.value })}
        placeholder={`${keyHint} — оставьте пустым, чтобы не менять`}
      />
      <Input
        label="Model"
        value={values.model}
        onChange={(e) => onChange({ ...values, model: e.target.value })}
        placeholder="model-name"
      />
      <Button size="sm" variant="outline" onClick={onTest} loading={testing}>
        Проверить
      </Button>
    </Card>
  );
}

// Field input component
function FieldInput({
  field,
  value,
  onChange,
}: {
  field: SettingField;
  value: string;
  onChange: (v: string) => void;
}) {
  switch (field.type) {
    case 'bool':
      return (
        <label className="flex items-center gap-2 cursor-pointer">
          <input
            type="checkbox"
            checked={value === 'true'}
            onChange={(e) => onChange(e.target.checked ? 'true' : 'false')}
            className="rounded border-border"
          />
          <span className="text-sm">{field.label}</span>
          {field.restart && (
            <span className="text-[10px] text-muted-foreground">(после перезапуска)</span>
          )}
        </label>
      );
    case 'select':
      return (
        <div className="space-y-1">
          <label className="block text-sm font-medium text-foreground-secondary">
            {field.label}
          </label>
          <select
            value={value}
            onChange={(e) => onChange(e.target.value)}
            className="w-full px-3 py-1.5 text-sm rounded border bg-background text-foreground border-border focus:border-primary focus:outline-none"
          >
            {(field.options || []).map((opt) => (
              <option key={opt} value={opt}>{opt}</option>
            ))}
          </select>
          {field.help && <p className="text-xs text-muted-foreground">{field.help}</p>}
        </div>
      );
    case 'text':
      return (
        <div className="space-y-1">
          <Textarea
            label={field.label}
            value={value}
            onChange={(e) => onChange(e.target.value)}
            help={field.help}
          />
          {field.restart && (
            <span className="text-[10px] text-muted-foreground">применится после перезапуска</span>
          )}
        </div>
      );
    default:
      return (
        <Input
          label={field.label}
          type={field.type === 'int' || field.type === 'float' ? 'number' : 'text'}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          help={field.help}
        />
      );
  }
}
