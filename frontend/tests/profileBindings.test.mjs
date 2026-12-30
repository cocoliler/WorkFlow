import assert from 'node:assert/strict';
import test from 'node:test';
import {
  canonicalProfileProblem, profileBindings, profileTargetProblem,
} from '../src/execution/profileBindings.ts';

test('host profile targets stay inside the frozen artifact tree and match their runner', () => {
  assert.equal(profileTargetProblem('game-core.js', 'canonical'), null);
  assert.equal(profileTargetProblem('docs\\index.html', 'browser'), null);
  assert.match(profileTargetProblem('../game-core.js', 'canonical'), /相对路径/);
  assert.match(profileTargetProblem('C:/game-core.js', 'canonical'), /相对路径/);
  assert.match(profileTargetProblem('game-core.py', 'canonical'), /JavaScript/);
  assert.match(profileTargetProblem('index.js', 'browser'), /HTML/);
});

test('selected profiles serialize normalized host bindings and reject a language mismatch', () => {
  assert.deepEqual(profileBindings(
    { 'snake-core-v1': 'dist\\game-core.js' }, 'canonical',
  ), [{ profile_id: 'snake-core-v1', target_path: 'dist/game-core.js' }]);
  assert.deepEqual(profileBindings(
    { 'snake-web-v1': 'public/index.html' }, 'browser',
  ), [{ profile_id: 'snake-web-v1', entry_path: 'public/index.html' }]);
  assert.match(canonicalProfileProblem('javascript', 'python'), /javascript/);
  assert.equal(canonicalProfileProblem('javascript', 'javascript'), null);
});
