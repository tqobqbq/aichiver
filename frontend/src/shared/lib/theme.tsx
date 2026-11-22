import { useEffect, useState } from 'react';

type Theme = 'light' | 'dark';

export const useTheme = () => {
  const [theme, setTheme] = useState<Theme>(() => document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light');
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    window.localStorage.setItem('aichiver-theme', theme);
  }, [theme]);
  return { theme, toggleTheme: () => setTheme((current) => current === 'light' ? 'dark' : 'light') };
};
