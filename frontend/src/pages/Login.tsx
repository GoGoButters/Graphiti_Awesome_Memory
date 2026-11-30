import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { login } from '../api/setup';
import { Input, Button, Card } from '../components/ui';
import { Lock } from 'lucide-react';

export default function Login() {
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const navigate = useNavigate();

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const res = await login(password);
      localStorage.setItem('token', res.access_token);
      navigate('/');
    } catch (err: any) {
      const status = err.response?.status;
      if (status === 409) {
        navigate('/setup');
        return;
      }
      if (status === 429) {
        setError('Слишком много попыток. Подождите.');
      } else if (status === 401) {
        setError('Неверный пароль');
      } else {
        setError(err.response?.data?.detail || 'Ошибка входа');
      }
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center p-4">
      <Card className="w-full max-w-sm p-6 space-y-4">
        <div className="text-center">
          <div className="inline-flex items-center justify-center w-10 h-10 rounded-full bg-primary/10 text-primary mb-3">
            <Lock size={20} />
          </div>
          <h1 className="text-lg font-semibold">graphiti-memory</h1>
          <p className="text-sm text-muted-foreground mt-1">Введите пароль администратора</p>
        </div>
        <form onSubmit={handleSubmit} className="space-y-3">
          <Input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder="Пароль"
            autoFocus
            error={error || undefined}
          />
          <Button type="submit" className="w-full" loading={loading}>
            Войти
          </Button>
        </form>
      </Card>
    </div>
  );
}
