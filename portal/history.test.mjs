import test from 'node:test';
import assert from 'node:assert/strict';
import {parseChange, moduleFiles, timeline} from './history.mjs';

const record = (subject, files = []) => parseChange([
  'a'.repeat(40), '2026-12-21', subject,
  '', ...files, '',
].join('\0'));

test('link the PR, not the issue, and keep direct commits', () => {
  assert.equal(record('Fix (#42) (#110)').pr, '110');
  assert.equal(record('Merge pull request #2 from org/dev').pr, '2');
  const direct = record('Fix #42');
  assert.equal(direct.pr, undefined);
  assert.deepEqual(direct.files, []);
});

test('filter paths by whole module name and keep old names', () => {
  const c = record('Rename', ['\nconnect_memory/a', 'connect_memory_sale/b',
    'connect_hindsight/c', 'connect_crm_telnyx/d']);
  assert.deepEqual(moduleFiles(c, 'connect_hindsight'), ['connect_memory/a', 'connect_hindsight/c']);
  assert.deepEqual(moduleFiles(c, 'connect_telnyx_crm'), ['connect_crm_telnyx/d']);
  assert.deepEqual(moduleFiles(c, 'connect'), []);
});

test('commit titles stay inert in MDX', () => {
  const md = timeline([record('Fix <Widget/> {expression} [x](url)')]);
  assert.doesNotMatch(md, /<Widget|\{expression|\[x\]/);
  assert.match(md, /## 2026-12/);
});

test('keep GitHub references and omit file paths from both timelines', () => {
  const change = record('Fix (#255)', ['\nconnect/models/call.py']);
  for (const name of [undefined, 'connect']) {
    const md = timeline([change], name);
    assert.match(md, /sha="a{40}" date="2026-12-21" pr="255"/);
    assert.doesNotMatch(md, /call\.py|details/i);
  }
});
