'use client';

import {useEffect, useId, useRef, useState} from 'react';
import {Brand, ThemeSwitch} from './branding';
import {useSearchContext} from 'fumadocs-ui/contexts/search';

function describeSource({lines, python, xml, js}) {
  return `${lines} lines of code · Files by language · Python ${python} · XML ${xml} · JS ${js}`;
}

const labels = {
  all: 'All modules', core: 'Core', providers: 'Providers', agents: 'AI agents',
  apps: 'Odoo apps', memory: 'Memory',
};
const paths = {
  search: 'M20 20l-5-5 M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0',
  pause: 'M8 5v14M16 5v14',
  play: 'M7 4v16l12-8Z',
  arrow: 'M5 12h14m-6-6 6 6-6 6',
  external: 'M6 18 18 6M7 6h11v11',
  back: 'm14 6-6 6 6 6',
  next: 'm10 6 6 6-6 6',
  core: 'm12 3 10 5-10 5L2 8Z M2 12l10 5 10-5M2 16l10 5 10-5',
  providers: 'M3 10v4m4-8v12m5-15v18m5-15v12m4-8v4',
  agents: 'M10 3Q10 12 2 13q8 0 8 9 0-9 8-9-8-1-8-10ZM19 2v6m-3-3h6',
  apps: 'M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z',
  memory: 'M4 6a8 3 0 1 0 16 0 8 3 0 1 0-16 0M4 6v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0',
  info: 'M12 11v5m0-9v.5M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0',
};

function Icon({name}) {
  return <svg className="glyph" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d={paths[name]} />
  </svg>;
}

function Masthead() {
  const {setOpenSearch, hotKey} = useSearchContext();
  return <header className="mast"><div className="wrap">
    <a href="/"><Brand/></a>
    <button className="lookup" aria-label="Search documentation" onClick={() => setOpenSearch(true)}>
      <Icon name="search" /><span>Search documentation</span>
      <kbd>{hotKey.map((key, i) => <span key={i}>{key.display}</span>)}</kbd>
    </button>
    <a className="repo" href="https://github.com/oduist/connect_addons_ng">GitHub <Icon name="external" /></a>
    <ThemeSwitch/>
  </div></header>;
}

// A fixed projection keeps the orbital paths crisp at any display density.
function Atom({symbol, position}) {
  const id = useId();
  return <div className="atom" aria-hidden="true">
    <svg viewBox="-160 -110 320 220" fill="none">
      <defs>
        <radialGradient id={id + "-electron"} cx="30%" cy="24%" r="80%">
          <stop stopColor="white" /><stop offset=".45" stopColor="var(--glow)" />
          <stop offset="1" stopColor="var(--ink)" />
        </radialGradient>
        <radialGradient id={id + "-nucleus"} cx="32%" cy="18%" r="82%">
          <stop stopColor="var(--glow)" /><stop offset=".83" stopColor="var(--ink)" />
          <stop offset="1" stopColor="#171633" />
        </radialGradient>
      </defs>
      <circle r="99" stroke="#fff" strokeOpacity=".36" strokeDasharray="1 6" />
      <circle r="76" stroke="#fff" strokeOpacity=".12" />
      <g className="shells" style={{transform: 'rotate(' + position * 13 + 'deg)'}}>
        {[-56, 4, 64].map((angle, i) => <g key={angle} transform={'rotate(' + angle + ')'}>
          <ellipse rx="107" ry="38" stroke="var(--glow)" strokeOpacity=".86"/>
          <ellipse rx="113" ry="41" stroke="var(--glow)" strokeOpacity=".23"/>
          <circle cx={i === 1 ? -91 : 91} cy="-20" r="6.5" fill={'url(#' + id + '-electron)'} />
          <circle cx={i === 1 ? 76 : -76} cy="27" r="2" fill="white" />
        </g>)}
      </g>
      <circle r="46" fill="#171633" stroke="var(--glow)" strokeOpacity=".4"/>
      <circle r="42" fill={'url(#' + id + '-nucleus)'}/>
      <circle r="41.5" stroke="white" strokeOpacity=".3"/>
      <text fill="white" textAnchor="middle" y="12" fontSize={symbol.length > 2 ? 31 : 37} fontWeight="700">{symbol}</text>
    </svg>
  </div>;
}

function Inspector({mod, modules, cycle}) {
  const {lines, python, xml, js} = mod.stats;
  const dependencies = modules.filter(m => mod.requires.includes(m.name));
  return <aside className="specimen" data-family={mod.family} aria-label="Module preview">
    <div className="sky">
      <div className="marker"><Icon name={mod.family}/>{labels[mod.family]}</div>
      <span className="loc">{lines} lines of code</span>
      <Atom symbol={mod.symbol} position={modules.indexOf(mod) + 1} />
      <div className="file-counts">
        <span>Files</span>
        <span><strong>{python}</strong> Python</span>
        <span><strong>{xml}</strong> XML</span>
        <span><strong>{js}</strong> JS</span>
      </div>
    </div>
    <div className="details">
      <h2 aria-live="polite">{mod.label}</h2>
      <code>{mod.name}</code>
      <p>{mod.description}</p>
      {mod.integrations.length > 0 && <div className="requires bridges">
        <span>Integrations</span>
        {mod.integrations.map(child =>
          <a key={child.name} href={child.url} title={child.stats.lines + ' lines of code'}>{child.label}</a>)}
      </div>}
      <div className="requires">
        <span>Connect dependencies</span>
        {dependencies.length ? dependencies.map(m =>
          <a href={m.url} key={m.name}>{m.label}</a>) : <span>None</span>}
      </div>
      <div className="guide-actions">
        <a href={mod.url}>Open guide <Icon name="arrow"/></a>
        <button aria-label="Previous module" onClick={() => cycle(-1)}><Icon name="back"/></button>
        <button aria-label="Next module" onClick={() => cycle(1)}><Icon name="next"/></button>
      </div>
    </div>
  </aside>;
}

export function PeriodicTable({modules}) {
  const [filter, setFilter] = useState('all');
  const [current, setCurrent] = useState('connect_telnyx');
  const timer = useRef();
  const dialog = useRef();
  const grid = useRef();
  const [paused, setPaused] = useState(false);

  // The glint only decorates visible labels. It never changes the user's preview.
  useEffect(() => {
    if (paused) return;
    const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
    const cells = [...grid.current.children].filter(cell => !cell.inert);
    let cursor = 0;
    let active;
    let timerId;
    function advance() {
      active?.removeAttribute('data-shine');
      for (let i = 0; i < cells.length; i++) {
        const cell = cells[cursor++ % cells.length];
        const {top, bottom} = cell.getBoundingClientRect();
        if (top < 0 || bottom > window.innerHeight) continue;
        active = cell;
        active.setAttribute('data-shine', '');
        break;
      }
    }
    function stop() {
      clearInterval(timerId);
      active?.removeAttribute('data-shine');
    }
    function sync() {
      stop();
      if (motion.matches || document.hidden) return;
      advance();
      timerId = setInterval(advance, 2400);
    }
    sync();
    motion.addEventListener('change', sync);
    document.addEventListener('visibilitychange', sync);
    return () => {
      stop();
      motion.removeEventListener('change', sync);
      document.removeEventListener('visibilitychange', sync);
    };
  }, [filter, paused]);

  useEffect(() => () => clearTimeout(timer.current), []);
  const visible = modules.filter(m => filter === 'all' || filter === m.family);
  const selected = visible.find(m => m.name === current) ?? visible[0];

  function choose(name) {
    clearTimeout(timer.current);
    setCurrent(name);
  }
  function cycle(step) {
    choose(visible[(visible.indexOf(selected) + step + visible.length) % visible.length].name);
  }
  function filterBy(key) {
    const next = key === filter ? 'all' : key;
    setFilter(next);
    choose(modules.find(m => next === 'all' || m.family === next).name);
  }
  const categories = Object.entries(labels).filter(([key]) =>
    key === 'all' || modules.some(m => m.family === key));
  const preview = <Inspector mod={selected} modules={modules} cycle={cycle}/>;
  return <div className="elements">
    <Masthead />
    <main className="wrap">
      <div className="intro">
        <div>
          <h1>Connect <span>Alchemy</span></h1>
          <p>{modules.length} modules · {modules.reduce((sum, mod) => sum + mod.integrations.length, 0)} integrations</p>
        </div>
        <nav aria-label="Start here">
          <a href="/changelog/">Changelog <Icon name="arrow"/></a>
          <a href="/core/user/getting-started/">Make your first call <Icon name="arrow"/></a>
          <a href="/core/admin/installation/">Set up Connect <Icon name="arrow"/></a>
        </nav>
      </div>
      <div className="controls">
        <div className="legend" role="group" aria-label="Filter modules">
          {categories.map(([key, title]) =>
            <button key={key} data-family={key} aria-pressed={filter === key}
              onClick={() => filterBy(key)}>
              {key !== 'all' && <i/>}{title}
              <small>{key === 'all' ? modules.length : modules.filter(m => m.family === key).length}</small>
            </button>)}
        </div>
        <button className="motion" onClick={() => setPaused(!paused)}
          aria-label={paused ? 'Resume shimmer' : 'Pause shimmer'}
          title={paused ? 'Resume shimmer' : 'Pause shimmer'}>
          <Icon name={paused ? 'play' : 'pause'}/>
        </button>
      </div>
      <div className="atlas">
        <div ref={grid} className="grid-elements" aria-label="Connect modules" role="list">
          {modules.map(mod => {
            const dim = filter !== 'all' && filter !== mod.family;
            return <div key={mod.name} role="listitem" data-family={mod.family} inert={dim}
              data-current={mod === selected} data-required={selected.requires.includes(mod.name)}
              onPointerEnter={ev => {
                if (ev.pointerType === 'mouse' && window.matchMedia('(hover: hover)').matches) {
                  timer.current = setTimeout(() => choose(mod.name), 140);
                }
              }}
              onPointerLeave={() => clearTimeout(timer.current)}>
              <a className="element" href={mod.url} aria-label={mod.label} aria-description={describeSource(mod.stats)}
                onFocus={() => choose(mod.name)}>
                <span className="loc" title={describeSource(mod.stats)}>{mod.stats.lines}</span>
                <Icon name={mod.family}/>
                <b>{mod.symbol}</b>
                <span className="module-name">{mod.label}</span>
              </a>
              <button className={mod.integrations.length ? "inspect more" : "inspect"} aria-label={'Preview ' + mod.label}
                onClick={() => {choose(mod.name); dialog.current.showModal();}}>{mod.integrations.length ? "+" + mod.integrations.length : <Icon name="info"/>}</button>
            </div>;
          })}
        </div>
        <div className="desktop-preview">{preview}</div>
      </div>
      <dialog ref={dialog} aria-label="Module preview" onClick={e => {
        if (e.target === dialog.current) dialog.current.close();
      }}>
        {preview}
        <button className="close" onClick={() => dialog.current.close()}>Close</button>
      </dialog>
    </main>
  </div>;
}
