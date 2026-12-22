import {installedElements} from '../connect_book/static/src/book/catalog.js';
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
  const cards = installedElements(modules.map(m => ({
    ...m, id: m.name, requires: manifests[m.name].depends, stats: stats.get(m.name),
  })));
  return cards.map(({id, family, symbol, label, description, dependencies, pages, stats, integrations}) => ({
    name: id, family, symbol, label, description: description || manifests[id].summary,
    url: pages[0].url, stats, requires: dependencies.map(d => d.id),
    integrations: integrations.map(child => ({
      name: child.id, label: child.label, url: child.pages[0].url, stats: child.stats,
    })),
  }));
}
