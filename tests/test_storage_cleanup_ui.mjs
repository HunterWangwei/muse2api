import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const updater = readFileSync(new URL('../web/js/updater.js', import.meta.url), 'utf8');
const start = updater.indexOf('async function runStorageCleanup(){');
const end = updater.indexOf('function fmtUptime', start);
assert.ok(start >= 0 && end > start);

const controls = {
  btnStorageCleanup: { disabled: false },
  storageCleanupIncludeMedia: { checked: false, disabled: false },
};
const calls = [], prompts = [], notices = [];
let proceed = false;
let count = 1;
let failures = 0;
let removalFailures = 0;
let refreshes = 0;
const ctxt = vm.createContext({
  $: k => controls[k], LANG: 'en',
  api: async (path, opts) => {
    calls.push([path, opts?.method || 'GET']);
    if (path.includes('/preview')) return {
      include_media: path.endsWith('true'), media_retention_days: 15,
      eligible_temp: count, eligible_media: path.endsWith('true') ? count : 0,
      eligible_thumbs: 0, failures,
    };
    return { removed_temp: 1, removed_media: 1, removed_thumbs: 0, failures: removalFailures };
  },
  confirm: prompt => { prompts.push(prompt); return proceed; },
  toast: (msg, status) => notices.push([msg, status]),
  loadStatus: () => { refreshes++; },
  loadMedia: () => { refreshes++; },
});
vm.runInContext(updater.slice(start, end), ctxt);
const run = () => vm.runInContext('runStorageCleanup()', ctxt);

await run();
assert.deepEqual(calls, [['/admin/storage/cleanup/preview?include_media=false', 'GET']]);
assert.match(prompts.at(-1), /originals will not be deleted/i);
assert.equal(refreshes, 0);

calls.length = 0;
proceed = true;
removalFailures = 2;
controls.storageCleanupIncludeMedia.checked = true;
await run();
assert.deepEqual(calls, [
  ['/admin/storage/cleanup/preview?include_media=true', 'GET'],
  ['/admin/storage/cleanup?include_media=true', 'POST'],
]);
assert.match(prompts.at(-1), /15 days may be permanently deleted/);
assert.equal(refreshes, 2);
assert.equal(notices.at(-1)[1], 'warn');

calls.length = 0;
failures = 1;
await run();
assert.equal(calls.length, 1);
assert.match(notices.at(-1)[0], /no cleanup was run/);
calls.length = 0;
failures = count = 0;
await run();
assert.equal(calls.length, 1);
assert.match(notices.at(-1)[0], /No eligible storage items/);
assert.ok(!controls.btnStorageCleanup.disabled && !controls.storageCleanupIncludeMedia.disabled);
console.log('PASS: storage preview, cancellation, original-file opt-in, partial failure, and empty scan');
