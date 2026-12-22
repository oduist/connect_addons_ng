import {readFileSync, existsSync} from 'node:fs';
import {load} from 'cheerio';

const routes = JSON.parse(readFileSync('generated/routes.json'));
const errors = new Set();
const documents = new Map();
for (const url of ['/', ...routes]) {
  const html = readFileSync('out' + url + 'index.html', 'utf8');
  const $ = load(html);
  if (!$('h1').length) errors.add(url + ' missing heading');
  if (!$('link[rel="icon"][href="/icon.png"]').length || !$('.brand img[src="/icon.png"]').length) {
    errors.add(url + ' missing Oduist icon');
  }
  if (!$('.theme-switch button[aria-label="Light theme"]').length ||
      !$('.theme-switch button[aria-label="Dark theme"]').length) {
    errors.add(url + ' missing theme switch');
  }
  documents.set(url, $);
}
const modules = JSON.parse(readFileSync('generated/elements.json'));
const home = documents.get('/');
if (!home('a[href="/changelog/"]').length || !documents.get('/changelog/')?.('h2').length) {
  errors.add('Missing changelog link or release history');
}
for (const mod of modules.flatMap(m => [m, ...m.integrations])) {
  const url = mod.url.replace(/\/(admin|user)\/.*$/, '/changelog/');
  if (!documents.has(url)) errors.add('Missing module history for ' + mod.name);
}
const tiles = home('.grid-elements a.element');
if (!modules.length || tiles.length !== modules.length) errors.add('Incorrect module count');
for (const key of ['name', 'symbol', 'url']) {
  if (new Set(modules.map(m => m[key])).size !== modules.length) errors.add('Duplicate module ' + key);
}
for (const [i, mod] of modules.entries()) {
  const tile = tiles.eq(i);
  for (const child of mod.integrations) {
    if (!routes.includes(child.url) || modules.some(m => m.name === child.name)) {
      errors.add('Incorrect integration ' + child.name);
    }
  }
  if (!Number.isInteger(mod.stats.lines) || mod.stats.lines <= 0 ||
      tile.find('.loc').text() !== String(mod.stats.lines) ||
      !['python', 'xml', 'js'].every(key => Number.isInteger(mod.stats[key]) && mod.stats[key] >= 0)) {
    errors.add('Incorrect source counts for ' + mod.name);
  }
  if (tile.attr('href') !== mod.url || tile.find('b').text() !== mod.symbol ||
      tile.find('.module-name').text() !== mod.label || !routes.includes(mod.url)) {
    errors.add('Incorrect module link for ' + mod.name);
  }
}
for (const [url, $] of documents) {
  if (url.endsWith('/changelog/') && $('.change details, .change ul, .change a[href$="/files"]').length) {
    errors.add(url + ' contains inline change details');
  }
  for (const el of $('a[href],img[src]')) {
    const href = $(el).attr('href') ?? $(el).attr('src');
    const target = new URL(href, 'https://connect.docs.oduist.com' + url);
    if (target.host !== 'connect.docs.oduist.com') continue;
    const dest = documents.get(target.pathname.replace(/\/?$/, '/'));
    const id = decodeURIComponent(target.hash.slice(1));
    if (el.name === 'img' ? !existsSync('out' + target.pathname) :
        !dest || (id && !dest('[id]').toArray().some(node => node.attribs.id === id))) {
      errors.add(url + ' → ' + href);
    }
  }
}
const search = readFileSync('out/search.json', 'utf8');
JSON.parse(search);
if (!search.includes('"/changelog"')) errors.add('Changelog missing from search');
if (errors.size) throw Error([...errors].join('\n'));
console.log('Verified module table, pages, links, anchors, images and search export:', documents.size);
