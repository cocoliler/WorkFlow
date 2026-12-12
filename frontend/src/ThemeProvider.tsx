import { createContext, useContext, useState, type ReactNode } from 'react';

type Theme = 'dark' | 'light';
const themeKey = 'design-room.workbench-theme';
const ThemeContext = createContext<{ theme: Theme; changeTheme: (theme: Theme) => void } | null>(null);

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [theme, setTheme] = useState<Theme>(() => {
    try { return localStorage.getItem(themeKey) === 'light' ? 'light' : 'dark'; }
    catch { return 'dark'; }
  });
  function changeTheme(next: Theme) {
    setTheme(next);
    try { localStorage.setItem(themeKey, next); } catch { /* Keep the preference in this tab. */ }
  }
  return <ThemeContext.Provider value={{ theme, changeTheme }}>{children}</ThemeContext.Provider>;
}

export function useTheme() {
  const theme = useContext(ThemeContext);
  if (!theme) throw new Error('ThemeProvider is required.');
  return theme;
}
