import {execFileSync} from 'node:child_process';
import {readdirSync, statSync} from 'node:fs';
import {devNull} from 'node:os';
import {extname, join} from 'node:path';
import {fileURLToPath} from 'node:url';

const cloc = fileURLToPath(import.meta.resolve('cloc'));
const languages = new Map([
  ['.py', 'python'], ['.xml', 'xml'], ['.js', 'js'], ['.mjs', 'js'], ['.cjs', 'js'],
]);
const excluded = new Set(['deploy', 'docs', 'vendor', 'node_modules', 'static/lib', 'static/src/lib']);

function* sources(root, module, dir = '') {
  for (const entry of readdirSync(join(root, module, dir), {withFileTypes: true})) {
    const name = entry.name;
    if (name.startsWith('.') || excluded.has(name)) continue;
    const path = dir ? dir + '/' + name : name;
    if (entry.isDirectory() && !excluded.has(path)) {
      yield* sources(root, module, path);
    } else if (entry.isFile() && languages.has(extname(name)) && !name.includes('.min.')) {
      yield module + '/' + path;
    }
  }
}

export function sourceStats(names, root = '..') {
  const stats = new Map(names.map(name => [name, {lines: 0, python: 0, xml: 0, js: 0}]));
  const files = names.flatMap(name => [...sources(root, name)]);
  if (!files.length) return stats;

  // One pass over all addons. Identical files still belong to each shipping module.
  const report = JSON.parse(execFileSync('perl', [
    cloc, '--config=' + devNull, '--by-file', '--json', '--quiet', '--skip-uniqueness', '--list-file=-',
  ], {cwd: root, input: files.join('\n') + '\n', encoding: 'utf8', maxBuffer: 16 * 1024 * 1024}));
  for (const file of files) {
    const counts = stats.get(file.split('/')[0]);
    counts[languages.get(extname(file))]++;
    const lines = report[file]?.code;
    // cloc omits empty files. Fail on other omissions instead of publishing a partial total.
    if (lines === undefined && statSync(join(root, file)).size > 0) {
      throw Error('Missing source line count for ' + file);
    }
    counts.lines += lines ?? 0;
  }
  return stats;
}
