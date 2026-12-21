import {readHistory, timeline} from './history.mjs';
import {readFileSync, readdirSync, mkdirSync, writeFileSync, copyFileSync, rmSync, existsSync} from 'node:fs';
import {posix as path} from 'node:path';
import {parse} from 'yaml';
import {integrations} from '../connect_book/static/src/book/catalog.js';
import {elements} from './elements.mjs';

const read = file => readFileSync(file, 'utf8');
const output = (file, value) => {
  mkdirSync(path.dirname(file), {recursive: true});
  writeFileSync(file, value);
};
// Published paths stay stable when the Odoo package name changes.
const publishedFolders = new Map([
  ['connect_hindsight', 'memory'],
  ['connect_hindsight_sale', 'memory-sale'],
]);
const modules = [];
const routes = new Map();
for (const name of readdirSync('..').sort()) {
  const config = '../' + name + '/mkdocs.yml';
  if (!/^connect(_\w+)?$/.test(name) || !existsSync(config)) continue;
  const {site_name: title, nav} = parse(read(config));
  const integration = integrations[name];
  const parent = integration?.parent || name;
  const root = publishedFolders.get(parent) ?? (parent === 'connect' ? 'core' : parent.slice(8));
  const stable = publishedFolders.get(name) ?? (integration?.legacy || name).slice(8).replaceAll('_', '-');
  const folder = integration ? root + '/integrations/' + stable : root;
  const mod = {title, root, folder, name, pages: []};
  // Keep the published article URLs after folding Knowledge into ElevenLabs.
  const knowledge = name === 'connect_elevenlabs' && {
    title: 'ElevenLabs Knowledge', root, name, folder: root + '/integrations/elevenlabs-knowledge',
    pages: [], embedded: true,
  };
  function scan(entries, audience) {
    for (const entry of entries) {
      const [[label, file]] = Object.entries(entry);
      if (Array.isArray(file)) {
        const role = {'Admin Guide': 'admin', 'User Guide': 'user'}[label] ?? audience;
        scan(file, role);
        continue;
      }
      if (!/^[\w-]+(\/[\w-]+)*\.md$/.test(file)) throw Error(config + ': ' + file);
      const role = audience ?? (file.startsWith('user/') ? 'user' : 'admin');
      const slug = path.basename(file, '.md');
      const section = knowledge && file.startsWith('knowledge/') ? knowledge : mod;
      const route = [section.folder, role, slug].join('/');
      const url = '/' + route.replace(/\/index$/, '') + '/';
      const source = title + '/' + file;
      if (routes.has(source)) throw Error('Duplicate document ' + source);
      routes.set(source, url);
      section.pages.push({label, file, role, route, url, source, slug});
    }
  }
  scan(nav);
  modules.push(mod);
  if (knowledge && knowledge.pages.length) modules.push(knowledge);
}

// Translate indented MkDocs blocks, leaving fenced examples alone.
const kinds = {note: 'info', info: 'info', tip: 'idea', warning: 'warning', danger: 'error'};
function blocks(lines) {
  const result = [];
  let fence = '';
  for (let i = 0; i < lines.length;) {
    const line = lines[i++];
    const marker = line.trimStart().match(/^`{3,}|^~{3,}/)?.[0];
    if (fence || marker) {
      if (!fence) fence = marker;
      else if (line.trim() === fence) fence = '';
      result.push(line);
      continue;
    }
    const match = /^( *)(!!! (\w+)|===)(?: *"(.+)")? *$/.exec(line);
    if (!match) {
      result.push(line);
      continue;
    }
    const [, indent, token, kind, title] = match;
    function body() {
      const prefix = indent + '    ';
      const content = [];
      while (i < lines.length && (!lines[i].trim() || lines[i].startsWith(prefix))) {
        content.push(lines[i++].slice(prefix.length));
      }
      return blocks(content);
    }
    const quote = value => JSON.stringify(value);
    let jsx;
    if (token === '===') {
      const tabs = [[title, body()]];
      while (i < lines.length && lines[i].startsWith(indent + '=== "')) {
        const label = lines[i++].trim().slice(5, -1);
        tabs.push([label, body()]);
      }
      const items = quote(tabs.map(([label]) => label));
      const children = tabs.map(([label, text]) =>
        '<Tab value={' + quote(label) + '}>\n\n' + text + '\n\n</Tab>');
      jsx = '<Tabs items={' + items + '}>\n' + children.join('\n') + '\n</Tabs>';
    } else {
      const caption = title || kind[0].toUpperCase() + kind.slice(1);
      jsx = '<Callout type="' + (kinds[kind] ?? 'info') + '" title={' + quote(caption) +
        '}>\n\n' + body() + '\n\n</Callout>';
    }
    result.push(...jsx.split('\n').map(s => s ? indent + s : ''), '');
  }
  return result.join('\n');
}

function content(name, page) {
  const dir = path.join('..', name, 'docs/');
  const text = read(dir + page.file).replaceAll('\r\n', '\n')
    .replace(/^---\n.*?\n---\n/s, '').replace(/^\s*# [^\n]*\n/, '');
  const md = blocks(text.split('\n'));
  // Preserve Markdown examples, including literal example links in Book.
  return md.replace(/(`+)[^`]*?\1|\]\(([^\s)]+\.md)(#[^)]*)?\)/g, (original, code, href, hash = '') => {
    if (code) return original;
    if (/^https?:/.test(href)) return original;
    const dest = path.join(path.dirname(page.source), href);
    const url = routes.get(dest);
    if (!url) throw Error(page.source + ': unresolved page ' + dest);
    return '](' + url + hash + ')';
  }).replace(/!\[([^\]]*)\]\(([\w./-]+\.(?:png|jpe?g|gif|webp))\)/gi, (_, alt, file) => {
    const src = path.join(path.dirname(page.file), file);
    if (src.startsWith('../') || file.startsWith('/')) throw Error('Invalid image ' + file);
    const url = '/assets/' + name + '/' + src;
    mkdirSync(path.dirname('public' + url), {recursive: true});
    copyFileSync(dir + src, 'public' + url);
    return '![' + alt + '](' + url + ')';
  });
}

rmSync('generated', {recursive: true, force: true});
rmSync('public/assets', {recursive: true, force: true});
const imports = ["import {loader} from 'fumadocs-core/source';"];
const files = [];
const json = JSON.stringify;
function meta(folder, data) {
  files.push(json({type: 'meta', path: folder + '/meta.json', data}));
}
function page(slug, title, md) {
  const id = 'p' + imports.length;
  const file = slug + '.mdx';
  output('generated/' + file, md);
  imports.push('import * as ' + id + ' from ' + json('./' + file) + ';');
  files.push('{type:"page",path:' + json(file) + ',data:{title:' + json(title) +
    ',body:' + id + '.default,toc:' + id + '.toc,structuredData:' + id + '.structuredData}}');
}
const history = readHistory();
output('generated/history.json', json(Object.fromEntries(history.map(c => [c.sha, c]))));
const directory = [];
const roots = modules.filter(m => m.folder === m.root);

for (const mod of modules) {
  const isRoot = mod.folder === mod.root;
  const children = modules.filter(m => isRoot && m.root === mod.root && m !== mod);
  const order = [];
  for (const role of ['user', 'admin']) {
    const docs = mod.pages.filter(p => p.role === role);
    if (!docs.length) continue;
    order.push(role);
    meta(mod.folder + '/' + role, {
      title: role === 'user' ? 'User Guide' : 'Admin Guide',
      defaultOpen: true, pages: docs.map(d => d.slug),
    });
    for (const doc of docs) page(doc.route, doc.label, content(mod.name, doc));
  }
  if (children.length) {
    order.push('integrations');
    meta(mod.folder + '/integrations', {title: 'Integrations', pages: ['...']});
  }
  if (!roots.some(r => r.root === mod.root)) throw Error('Missing parent for ' + mod.name);
  const slug = mod.folder + '/changelog';
  const url = '/' + slug + '/';
  order.push('changelog');
  routes.set(slug, url);
  directory.push('- [' + mod.title + '](' + url + ')');
  page(slug, mod.title + ' changelog', '[All changes](/changelog/) · [Open guide](' +
    mod.pages[0].url + ')\n\n' + timeline(history, mod.name));
  meta(mod.folder, {title: mod.title, root: isRoot, pages: order});

}
routes.set('changelog.md', '/changelog/');
routes.set('highlights.md', '/highlights/');
page('changelog', 'Changelog', [
  'Engineering history of the 19.0 branch. [Monthly highlights](/highlights/)',
  '<details>\n<summary>Browse by module</summary>\n\n' + directory.sort().join('\n') + '\n\n</details>',
  timeline(history),
].join('\n\n'));
page('highlights', 'Monthly highlights', content('', {file: 'changelog.md', source: 'changelog.md'}));
output('generated/elements.json', json(elements(modules.filter(m => !m.embedded))));
output('generated/source.js', imports.join('\n') +
  '\nexport const source = loader({baseUrl:"/",source:{files:[' + files.join(',\n') + ']}});\n');
output('generated/routes.json', json([...routes.values()]));
console.log(modules.length, 'modules,', roots.length, 'sections,', routes.size, 'pages');
