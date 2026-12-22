'use client';

import {useTheme} from 'next-themes';

export function Brand() {
  return <span className="brand">
    <img src="/icon.png" alt="" width="26" height="26"/>
    <span>Oduist <span>Connect</span></span>
  </span>;
}

export function ThemeSwitch() {
  const {setTheme, resolvedTheme} = useTheme();
  return <div className="theme-switch" role="group" aria-label="Color theme">
    {['light', 'dark'].map(theme => {
      const label = theme === 'light' ? 'Light theme' : 'Dark theme';
      return <button key={theme} aria-label={label} title={label}
        aria-pressed={resolvedTheme === theme} onClick={() => setTheme(theme)}>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor"
          strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d={theme === 'light'
            ? 'M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0 M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1'
            : 'M20.5 14A9 9 0 0 1 10 3.5 9 9 0 1 0 20.5 14Z'}/>
        </svg>
      </button>;
    })}
  </div>;
}
