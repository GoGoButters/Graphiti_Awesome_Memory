import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { setup } from '../api/setup';
import { Input, Button, Card } from '../components/ui';
import { Shield, Key } from 'lucide-react';

export default function Setup() {
  const [token, setToken] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const navigate = useNavigate();

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);

    if (password.length < 8) {
      setError('Пароль должен быть не менее 8 символов');
      return;
    }
    if (password !== confirm) {
      setError('Пароли не совпадают');
      return;
    }

    setLoading(true);
    try {
      const res = await setup({ token, password });
      localStorage.setItem('token', res.access_token);
      navigate('/settings');
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Ошибка установки');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center p-4">
      <Card className="w-full max-w-md p-6 space-y-4">
        <div className="text-center">
          <div className="inline-flex items-center justify-center w-10 h-10 rounded-full bg-primary/10 text-primary mb-3">
            <Shield size={20} />
          </div>
          <h1 className="text-lg font-semibold">Первичная настройка</h1>
          <p className="text-sm text-muted-foreground mt-1">
            Создайте пароль администратора для graphiti-memory
          </p>
        </div>

        <div className="p-3 bg-info/5 border border-info/20 rounded text-sm">
          <div className="flex items-start gap-2">
            <Key size={14} className="text-info mt-0.5 shrink-0" />
            <p className="text-muted-foreground">
              Токен установки напечатан в логах контейнера:{' '}
              <code className="font-mono text-xs bg-surface-elevated px-1 py-0.5 rounded">
                docker logs graphiti | grep 'SETUP TOKEN'
              </code>
            </p>
          </div>
        </div>

        <form onSubmit={handleSubmit} className="space-y-3">
          <Input
            label="Токен установки"
            value={token}
            onChange={(e) => setToken(e.target.value)}
            placeholder="gm_setup_..."
            autoFocus
            required
          />
          <Input
            label="Пароль"
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder="Минимум 8 символов"
            required
          />
          <Input
            label="Подтверждение пароля"
            type="password"
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            placeholder="Повторите пароль"
            required
          />
          {error && (
            <p className="text-sm text-error">{error}</p>
          )}
          <Button type="submit" className="w-full" loading={loading}>
            Создать пароль
          </Button>
        </form>
      </Card>
    </div>
  );
}
