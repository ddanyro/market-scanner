const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

test('progress and result use separate paths and minimal diagnostic fields', async () => {
  const calls = [];
  let listener;
  const noop = {addListener() {}};
  const chrome = {
    action: {onClicked: noop},
    runtime: {onInstalled: noop, onStartup: noop, onMessage: {addListener(fn) {listener = fn;}}}
  };
  vm.runInNewContext(fs.readFileSync('tradeville_bridge/service_worker.js', 'utf8'), {
    chrome, Headers, AbortSignal, fetch: async (url, options) => {
      calls.push({url, body: JSON.parse(options.body)});
      return {ok: true};
    },
  });
  const send = type => new Promise(resolve => listener({
    type, jobId: 'example', token: 'fixture', seq: 2, account: 1, stage: 'portof',
    ok: true, snapshot: {sample: true}
  }, {tab: {url: 'https://portal.tradeville.ro/'}}, resolve));
  assert.ok((await send('TRADEVILLE_BRIDGE_PROGRESS')).ok);
  assert.ok((await send('TRADEVILLE_BRIDGE_RESULT')).ok);
  assert.ok(calls[0].url.endsWith('/v1/jobs/example/progress'));
  assert.deepEqual(calls[0].body, {token:'fixture', seq:2, account:1, stage:'portof'});
  assert.ok(calls[1].url.endsWith('/v1/jobs/example/result'));
  assert.deepEqual(calls[1].body.snapshot, {sample:true});
});
