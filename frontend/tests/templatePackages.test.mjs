import assert from 'node:assert/strict';
import test from 'node:test';
import {
  initialTemplateValues, selectedTemplateBindings,
  templateCompatibilityProblem, templateKey, templateSelectionProblem,
} from '../src/execution/templatePackages.ts';

const pack = {
  template_id: 'static-web/single-page',
  version: '2.0.0',
  manifest_hash: 'sha256:' + 'a'.repeat(64),
  schema_version: 'template-pack/v2',
  kind: ['scaffold', 'verification'],
  description: 'static web',
  compatibility: { languages: [], capabilities: [], artifact_formats: [] },
  workflow: { stages: [], roles: [], verification_profile_refs: [] },
  files: [],
  documents: [],
  variables: {
    product_name: {
      type: 'text', source: 'binding', required: true, max_length: 120,
    },
    entry_path: {
      type: 'path', source: 'binding', required: true, default: 'index.html',
    },
    manifest_hash: {
      type: 'text', source: 'release', required: true,
    },
  },
};

test('template binding defaults are local and release values are never sent by the browser', () => {
  const key = templateKey(pack);
  const selections = {
    [key]: { selected: true, variables: initialTemplateValues(pack) },
  };
  assert.deepEqual(initialTemplateValues(pack), { entry_path: 'index.html' });
  assert.match(templateSelectionProblem([pack], selections), /product_name/);
  selections[key].variables.product_name = 'Demo';
  assert.equal(templateSelectionProblem([pack], selections), '');
  assert.deepEqual(selectedTemplateBindings([pack], selections), [{
    template_id: 'static-web/single-page',
    version: '2.0.0',
    variables: { entry_path: 'index.html', product_name: 'Demo' },
  }]);
});

test('template compatibility requires at least one declared language, capability and format', () => {
  const compatible = {
    ...pack,
    compatibility: {
      languages: ['html', 'javascript'],
      capabilities: ['engineering.implementation'],
      artifact_formats: ['bundle/json'],
    },
  };
  assert.equal(templateCompatibilityProblem(compatible, {
    languages: ['python', 'javascript'],
    capabilities: ['engineering.implementation'],
    artifact_formats: ['bundle/json'],
  }), '');
  assert.match(templateCompatibilityProblem(compatible, {
    languages: ['python'],
    capabilities: ['engineering.implementation'],
    artifact_formats: ['bundle/json'],
  }), /语言/);
});

test('template validation rejects unsafe paths and malformed JSON before binding', () => {
  const key = templateKey(pack);
  const selections = {
    [key]: {
      selected: true,
      variables: { product_name: 'Demo', entry_path: '../outside.html' },
    },
  };
  assert.match(templateSelectionProblem([pack], selections), /相对路径/);
  const jsonPack = {
    ...pack,
    template_id: 'example/json',
    variables: { config: { type: 'json', source: 'binding', required: true } },
  };
  const jsonSelections = {
    [templateKey(jsonPack)]: { selected: true, variables: { config: '{' } },
  };
  assert.match(templateSelectionProblem([jsonPack], jsonSelections), /JSON/);
});
