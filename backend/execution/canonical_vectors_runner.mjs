import { readFile, stat } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { resolve, sep } from 'node:path';
import { pathToFileURL } from 'node:url';

const [configName] = process.argv.slice(2);
if (!configName) {
  process.stderr.write('canonical vector config is required');
  process.exit(2);
}

const root = resolve(process.cwd());
const config = JSON.parse(await readFile(resolve(root, configName), 'utf8'));

function subsetEqual(actual, expected) {
  if (Array.isArray(expected)) {
    return Array.isArray(actual) && actual.length === expected.length
      && expected.every((value, index) => subsetEqual(actual[index], value));
  }
  if (expected && typeof expected === 'object') {
    return actual && typeof actual === 'object' && !Array.isArray(actual)
      && Object.entries(expected).every(([key, value]) => subsetEqual(actual[key], value));
  }
  return Object.is(actual, expected);
}

function capture(result, path) {
  if (!path || path === 'result') return result;
  let value = result;
  for (const part of path.split('.').slice(1)) value = value?.[part];
  return value;
}

function setPath(references, path, value) {
  const parts = path.split('.');
  const rootName = parts.shift();
  if (!rootName) throw new Error('empty set path');
  if (!parts.length) {
    references[rootName] = value;
    return;
  }
  let target = references[rootName];
  if (!target || typeof target !== 'object') throw new Error(`missing reference ${rootName}`);
  for (const part of parts.slice(0, -1)) {
    target = target?.[part];
    if (!target || typeof target !== 'object') throw new Error(`missing set path ${path}`);
  }
  target[parts.at(-1)] = value;
}

async function loadApi(target) {
  const relative = target.replaceAll('\\', '/');
  const absolute = resolve(root, ...relative.split('/'));
  if (!absolute.startsWith(root + sep)) throw new Error('target path escapes workspace');
  if (!(await stat(absolute)).isFile()) throw new Error('target file not found');
  const require = createRequire(import.meta.url);
  try {
    return require(absolute);
  } catch (commonJsError) {
    try {
      return await import(pathToFileURL(absolute).href);
    } catch {
      throw commonJsError;
    }
  }
}

const results = [];
for (const binding of config.bindings || []) {
  const profile = binding.profile || {};
  const cases = profile.cases || [];
  let passed = 0;
  let error = '';
  try {
    const api = await loadApi(binding.target_path);
    for (const vectorCase of cases) {
      const references = {};
      for (const [index, step] of (vectorCase.steps || []).entries()) {
        if (step.set) {
          setPath(references, step.set, structuredClone(step.value));
          continue;
        }
        const fn = api[step.call];
        if (typeof fn !== 'function') throw new Error(`${vectorCase.id}:${index} missing callable ${step.call}`);
        const args = (step.args || []).map(value => (
          typeof value === 'string' && value.startsWith('$') ? references[value.slice(1)] : value
        ));
        const result = await fn(...args);
        if (step.save) references[step.save] = capture(result, step.capture || 'result');
        if ('expect' in step && !subsetEqual(result, step.expect)) {
          throw new Error(`${vectorCase.id}:${index} expected ${JSON.stringify(step.expect)}`);
        }
      }
      passed += 1;
    }
  } catch (caught) {
    error = (caught instanceof Error ? caught.message : 'canonical vector failed').slice(0, 800);
  }
  results.push({
    profile_id: binding.profile_id,
    status: !error && passed === cases.length ? 'PASS' : 'FAIL',
    passed,
    total: cases.length,
    error,
  });
}
process.stdout.write(JSON.stringify({ results }));
