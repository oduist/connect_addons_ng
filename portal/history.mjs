import {execFileSync} from 'node:child_process';
import {integrations} from '../connect_book/static/src/book/catalog.js';

const git = (...args) => execFileSync('git', args, {encoding: 'utf8', maxBuffer: 64 * 1024 * 1024}).trimEnd();

export function readHistory() {
  if (git('rev-parse', '--is-shallow-repository') === 'true') {
    throw Error('Changelog requires full history. Run git fetch --unshallow origin 19.0');
  }
  const base = git('merge-base', 'HEAD', 'origin/19.0');
  const log = git('log', '--first-parent', '--diff-merges=first-parent', '--no-renames',
    '--name-only', '-z', '--format=%x1e%H%x00%cs%x00%s%x00%b%x00', base);
  return log.split('\x1e').filter(Boolean).map(parseChange);
}

// GitHub merge commits with no PR number in the subject (verified by merge SHA).
const legacyPRs = {
  '9791d9e89ceb2619dc5db95968a68f2ef8736f06': '184',
  '48327649518601c6d0ee60478ffa45aa10fffc9b': '185',
  '334baf80bb310e39caca720c26d1d0b56d3ff7b1': '151',
  '658fd00c77eb7da9729d9581e28245d0aab2dfff': '138',
  '38a769bd2a8373145da36af768cbff30ce2c739d': '136',
  'e5834330ecd7426f0cb6df456d715b1018db87ce': '135',
};

export function parseChange(record) {
  const [sha, date, subject, body, ...paths] = record.split('\0');
  if (!/^[a-f0-9]{40}$/.test(sha) || !/^\d{4}-\d{2}-\d{2}$/.test(date)) throw Error('Invalid Git record');
  const pr = subject.match(/\(#(\d+)\)$/)?.[1] ?? subject.match(/^Merge pull request #(\d+) /)?.[1] ?? legacyPRs[sha];
  const title = subject.replace(/ \(#\d+\)$/, '');
  const files = paths.filter(Boolean);
  if (files.length) files[0] = files[0].replace(/^\n/, '');
  return {sha, date, pr, title, body: body.replace(/^(Co-authored-by|Signed-off-by):.*$/gim, '').trim(),
    files};
}

export function moduleFiles(change, name) {
  const prior = integrations[name]?.legacy ?? {
    connect_hindsight: 'connect_memory',
    connect_hindsight_sale: 'connect_memory_sale',
  }[name];
  return change.files.filter(file => file.startsWith(name + '/') || (prior && file.startsWith(prior + '/')));
}

// Keep arbitrary Git text out of executable MDX. Only the title enters the search index.
const plain = text => text.replace(/[^\p{L}\p{N} ]/gu, c => '&#' + c.codePointAt(0) + ';');

export function timeline(history, name) {
  const lines = [];
  let month;
  for (const change of history) {
    if (name && !moduleFiles(change, name).length) continue;
    if (month !== change.date.slice(0, 7)) {
      month = change.date.slice(0, 7);
      lines.push('## ' + month);
    }
    lines.push('**' + plain(change.title) + '**',
      '<Change sha="' + change.sha + '" name="' + (name || '') + '" />');
  }
  return lines.join('\n\n') || 'No changes on the published branch yet.';
}
