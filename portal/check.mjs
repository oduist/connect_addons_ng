import {readFileSync, existsSync} from 'node:fs';
import {load} from 'cheerio';

const routes = JSON.parse(readFileSync('generated/routes.json'));
const errors = new Set();
const documents = new Map();
for (const url of ['/', ...routes]) {
  const html = readFileSync('out' + url + 'index.html', 'utf8');
  const $ = load(html);
  if (!$('h1').length) errors.add(url + ' missing heading');
  documents.set(url, $);
}
for (const [url, $] of documents) {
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
JSON.parse(readFileSync('out/search.json', 'utf8'));
if (errors.size) throw Error([...errors].join('\n'));
console.log('Verified pages, links, anchors, images and search export:', documents.size);
