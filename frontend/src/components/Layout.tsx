import { Link, useLocation } from 'react-router-dom';
import ThemeToggle from './ThemeToggle';
import GitHubButton from './GitHubButton';
import { Settings, Home } from 'lucide-react';

interface LayoutProps {
  children: React.ReactNode;
}

export default function Layout({ children }: LayoutProps) {
  const location = useLocation();
  const isLogin = location.pathname === '/login';
  const isSetup = location.pathname === '/setup';

  if (isLogin || isSetup) {
    return (
      <div className="min-h-screen bg-background text-foreground">
        {children}
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-background text-foreground">
      <header className="sticky top-0 z-30 bg-background/80 backdrop-blur-sm border-b border-border">
        <div className="max-w-6xl mx-auto px-4 h-12 flex items-center justify-between gap-4">
          <div className="flex items-center gap-4">
            <Link to="/" className="font-semibold text-sm text-foreground flex items-center gap-2">
              <Home size={16} className="text-primary" />
              <span>graphiti-memory</span>
            </Link>
            <nav className="flex items-center gap-1">
              <Link
                to="/settings"
                className={`flex items-center gap-1 px-2 py-1 text-xs rounded transition-colors ${
                  location.pathname.startsWith('/settings')
                    ? 'bg-surface text-foreground'
                    : 'text-muted-foreground hover:text-foreground hover:bg-surface'
                }`}
              >
                <Settings size={12} />
                <span className="hidden sm:inline">Настройки</span>
              </Link>
            </nav>
          </div>
          <div className="flex items-center gap-2">
            <GitHubButton />
            <ThemeToggle />
          </div>
        </div>
      </header>
      <main className="max-w-6xl mx-auto px-4 py-6">{children}</main>
    </div>
  );
}
