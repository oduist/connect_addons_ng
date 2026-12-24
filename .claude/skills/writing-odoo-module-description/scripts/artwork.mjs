// Run from the repository root after npm ci in portal/.
import {execFileSync} from 'node:child_process';
import {createRequire} from 'node:module';
import {existsSync, mkdirSync, readFileSync, readdirSync, writeFileSync} from 'node:fs';
import {join, resolve} from 'node:path';
import {pathToFileURL} from 'node:url';

const root = process.cwd();
const portal = pathToFileURL(resolve('portal/package.json'));
const sharp = createRequire(portal)('sharp');
const {sourceStats} = await import(new URL('source-stats.mjs', portal));
const {families, integrations} = await import(new URL('../connect_book/static/src/book/catalog.js', portal));
const cards = JSON.parse(readFileSync(new URL('banners.json', import.meta.url)));
const palette = {
  core: ['Core', '#aa3047', '#ff99a0'],
  providers: ['Provider', '#1d55af', '#82c3ff'],
  agents: ['AI agent', '#6638b9', '#c8a9ff'],
  apps: ['Odoo apps', '#066658', '#7ce6c6'],
  memory: ['Memory', '#94500b', '#ffd97c'],
};
const elements = new Map();
for (const [family, entries] of Object.entries(families)) {
  for (const [key, symbol] of entries) {
    elements.set(key === 'connect' ? key : 'connect_' + key, {family, symbol});
  }
}

function identity(id) {
  if (elements.has(id)) return elements.get(id);
  const parent = integrations[id]?.parent || cards[id]?.parent;
  if (!parent || !elements.has(parent)) throw Error('Missing Alchemy parent for ' + id);
  const {family, symbol} = elements.get(parent);
  const suffix = cards[id].symbol;
  if (!suffix) throw Error('Missing integration symbol for ' + id);
  return {family, symbol: symbol + '+' + suffix};
}

const xml = s => String(s).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
const text = (x, y, size, content, fill = 'white', weight = 400, anchor = 'start') =>
  `<text x="${x}" y="${y}" text-anchor="${anchor}" font-family="Arial,sans-serif" font-weight="${weight}" font-size="${size}" fill="${fill}">${xml(content)}</text>`;

function artwork(id, stats, banner) {
  const {family, symbol} = identity(id);
  const [label, ink, glow] = palette[family];
  const {title, lines} = cards[id];
  const count = stats.lines.toLocaleString('en-US') + ' lines of code';
  const w = banner ? 1440 : 820;
  const h = banner ? 720 : 753;
  const tilt = [...id].reduce((n, c) => n + c.charCodeAt(0), 0) % 60;
  const orbits = [0, 60, 120].map((angle, i) => `
    <g transform="rotate(${angle + tilt})">
      <ellipse rx="107" ry="38" stroke="${glow}" stroke-opacity=".86"/>
      <ellipse rx="113" ry="41" stroke="${glow}" stroke-opacity=".26"/>
      <circle cx="${i === 1 ? -91 : 91}" cy="-20" r="6.5" fill="url(#electron)"/>
      <circle cx="${i === 1 ? 76 : -76}" cy="27" r="2" fill="white"/>
    </g>`).join('');
  const header = banner ? `
    ${text(85, 188, 32, 'O D U I S T   C O N N E C T', glow, 700)}
    ${text(80, 359, Math.min(148, Math.floor(1020 / title.length)), title, 'white', 700)}
    ${lines.map((line, i) => text(88, 464 + i * 58, 44, line, '#d4e5ff')).join('')}
    ${text(1040, 681, 30, count, '#e0edff', 400, 'middle')}` : `
    ${text(42, 66, 27, (symbol.includes('+') ? 'Integration' : label).toUpperCase(), glow, 700)}
    ${text(778, 66, 30, count, 'white', 400, 'end')}
    <rect y="658" width="820" height="95" fill="#080f21" opacity=".58"/>
    <path d="M0 658H820" stroke="#ffffff" stroke-opacity=".2"/>
    ${['Python', 'XML', 'JS'].map((lang, i) => text([158, 424, 666][i], 716, 32,
      stats[lang.toLowerCase()] + ' ' + lang, glow, 700, 'middle')).join('')}`;
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}">
    <defs>
      <radialGradient id="sky" cx="${banner ? '72%' : '50%'}" cy="48%" r="56%">
        <stop stop-color="${ink}"/><stop offset="1" stop-color="#0b1124"/>
      </radialGradient>
      <pattern id="dots" width="24" height="24" patternUnits="userSpaceOnUse">
        <circle cx="12" cy="12" r="1.25" fill="white" opacity=".17"/>
      </pattern>
      <radialGradient id="electron" cx="30%" cy="24%" r="80%">
        <stop stop-color="white"/><stop offset=".45" stop-color="${glow}"/><stop offset="1" stop-color="${ink}"/>
      </radialGradient>
      <radialGradient id="core" cx="32%" cy="18%" r="82%">
        <stop stop-color="${glow}"/><stop offset=".83" stop-color="${ink}"/><stop offset="1" stop-color="#171633"/>
      </radialGradient>
    </defs>
    <rect width="100%" height="100%" fill="url(#sky)"/>
    <rect width="100%" height="100%" fill="url(#dots)"/>
    <g transform="translate(${banner ? '1040 335' : '410 364'}) scale(2.5)" fill="none">
      <circle r="99" stroke="white" stroke-opacity=".36" stroke-dasharray="1 6"/>
      <circle r="76" stroke="white" stroke-opacity=".12"/>
      ${orbits}
      <circle r="46" fill="#171633" stroke="${glow}" stroke-opacity=".4"/>
      <circle r="42" fill="url(#core)" stroke="white" stroke-opacity=".35"/>
      ${text(0, symbol.length > 3 ? 6 : 12, symbol.length > 3 ? 19 : symbol.length > 2 ? 31 : 37, symbol, 'white', 700, 'middle')}
    </g>
    ${header}
  </svg>`;
}

const requested = process.argv.slice(2);
if (!requested.length) throw Error('Specify technical module names or --all');
const all = requested.length === 1 && requested[0] === '--all';
const ids = all ? readdirSync(root).filter(id =>
  /^connect(_[a-z0-9]+)*$/.test(id) && existsSync(join(id, '__manifest__.py'))
) : requested;
for (const id of ids) {
  if (!/^connect(_[a-z0-9]+)*$/.test(id)) throw Error('Unknown module ' + id);
}
const manifests = JSON.parse(execFileSync('python3', ['-c', `
import ast, json, pathlib, sys
print(json.dumps([ast.literal_eval((pathlib.Path(name) / '__manifest__.py').read_text(encoding='utf-8')) for name in sys.argv[1:]]))
`, ...ids]));
const targets = ids.filter((id, index) => {
  const manifest = manifests[index];
  if (manifest.category === 'Hidden' || manifest.installable === false) {
    if (!all) throw Error('Hidden module ' + id);
    return false;
  }
  if (!Object.hasOwn(cards, id)) throw Error('Add banner copy for ' + id);
  identity(id);
  const license = readFileSync(join(id, 'LICENSE'), 'utf8').replace(/\s+/g, ' ');
  if (!license.startsWith('Business Source License 1.1') ||
      !license.includes('remains visible in the user interface') ||
      !license.includes('requires a separate commercial license')) {
    throw Error('Review license and production terms for ' + id);
  }
  return true;
});

const stats = sourceStats(targets, root);
for (const id of targets) {
  const manifest = manifests[ids.indexOf(id)];
  const dir = join(id, 'static/description');
  mkdirSync(dir, {recursive: true});
  const counts = stats.get(id);
  const path = join(dir, 'index.html');
  if (existsSync(path)) {
    const original = readFileSync(path, 'utf8');
    const lines = counts.lines.toLocaleString('en-US');
    const updated = original.replace(
      /(<img src="alchemy\.png" alt="[^"]*?)[0-9,]+ lines of code in \d+ Python, \d+ XML and \d+ JavaScript files\./,
      (_, intro) => intro + lines + ' lines of code in ' + counts.python + ' Python, ' +
        counts.xml + ' XML and ' + counts.js + ' JavaScript files.'
    );
    if (original !== updated) writeFileSync(path, updated);
  }
  for (const name of ['alchemy', 'banner']) {
    const svg = artwork(id, counts, name === 'banner');
    const png = await sharp(Buffer.from(svg)).png({palette: true, colours: 256, dither: 0}).toBuffer();
    writeFileSync(join(dir, name + '.png'), png);
  }
  console.log(id, manifest.version, counts.lines, counts.python, counts.xml, counts.js);
}
