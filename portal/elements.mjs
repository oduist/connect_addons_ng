import {families} from '../connect_book/static/src/book/catalog.js';
import {sourceStats} from './source-stats.mjs';
import {execFileSync} from 'node:child_process';

export function elements(modules) {
  const names = modules.map(m => m.name);
  const stats = sourceStats(names);
  // Read literal manifest data without importing Odoo or executing addon code.
  const manifests = JSON.parse(execFileSync('python3', ['-c', `
import ast, json, pathlib, sys
data = {}
for name in sys.argv[1:]:
    path = pathlib.Path('..') / name / '__manifest__.py'
    manifest = ast.literal_eval(path.read_text(encoding='utf-8'))
    data[name] = {key: manifest.get(key) for key in ('depends', 'summary')}
print(json.dumps(data))
`, ...names], {encoding: 'utf8'}));
  const pending = new Map(modules.map(m => [m.name, m]));
  const result = [];
  function add(name, family, symbol, label, description) {
    const mod = pending.get(name);
    if (!mod) return;
    pending.delete(name);
    const requires = (manifests[name].depends ?? []).filter(d => Object.hasOwn(manifests, d));
    result.push({name, family, symbol, label, description, requires, stats: stats.get(name),
      url: mod.pages[0].url});
  }
  for (const [family, entries] of Object.entries(families)) {
    for (const [key, ...fields] of entries) {
      add(key === 'connect' ? key : 'connect_' + key, family, ...fields);
    }
  }
  for (const {name, title} of pending.values()) {
    add(name, 'apps', 'M' + (result.length + 1), title, manifests[name].summary || title);
  }
  return result;
}
