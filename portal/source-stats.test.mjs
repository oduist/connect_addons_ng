import assert from 'node:assert/strict';
import {mkdirSync, mkdtempSync, renameSync, rmSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {dirname, join} from 'node:path';
import test from 'node:test';
import {sourceStats} from './source-stats.mjs';

test('counts module source independently and follows additions, edits, moves and removals', t => {
  const root = mkdtempSync(join(tmpdir(), 'connect-stats-'));
  t.after(() => rmSync(root, {recursive: true, force: true}));
  function put(file, content) {
    mkdirSync(dirname(join(root, file)), {recursive: true});
    writeFileSync(join(root, file), content);
  }
  const modules = ['connect', 'connect_test'];
  const read = () => sourceStats(modules, root);
  for (const name of modules) put(name + '/models/a.py', '# comment\n\nx = 1\n');
  put('connect/__init__.py', '');
  put('connect/views/a.xml', '<!-- note -->\n<odoo/>\n');
  put('connect/static/src/a.js', '// note\nlet a = 1;\n');
  put('connect/tests/a.mjs', 'let a = 2;\n');
  for (const dir of ['deploy', 'docs', 'static/lib', 'static/src/lib', 'vendor', 'node_modules']) {
    put('connect/' + dir + '/sdk.js', 'let sdk = true;\n');
  }
  put('connect/static/src/sdk.min.js', 'let sdk = true;\n');
  const first = read();
  assert.deepEqual(first.get('connect'), {lines: 4, python: 2, xml: 1, js: 2});
  assert.deepEqual(first.get('connect_test'), {lines: 1, python: 1, xml: 0, js: 0});
  put('connect/models/a.py', 'x = 1\ny = 2\n');
  put('connect_test/extra.cjs', 'let b = 2;\n');
  renameSync(join(root, 'connect/views/a.xml'), join(root, 'connect_test/a.xml'));
  rmSync(join(root, 'connect/tests/a.mjs'));
  const next = read();
  assert.deepEqual(next.get('connect'), {lines: 3, python: 2, xml: 0, js: 1});
  assert.deepEqual(next.get('connect_test'), {lines: 3, python: 1, xml: 1, js: 1});
});
