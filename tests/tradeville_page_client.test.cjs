const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

async function collect(failDetails = false, etfSymbols, emptyChart = false) {
  const sent = [], progress = [];
  let listener, finish;
  const done = new Promise(resolve => { finish = resolve; });
  const window = {
    location: {origin: 'https://portal.tradeville.ro'},
    localStorage: {getItem: key => JSON.stringify(key === 'usersitoken'
      ? {coduser: 'fixture', idp: 'fixture'} : {persoana: 'A'})},
    addEventListener: (_, fn) => { listener = fn; },
    postMessage: data => data.type === "SYNC_PROGRESS" ? progress.push(data) : finish(data),
  };
  class Socket {
    constructor() { this.handlers = {}; this.person = 'A'; }
    addEventListener(type, fn) {
      this.handlers[type] = fn;
      if (type === 'open') queueMicrotask(fn);
    }
    send(raw) {
      const req = JSON.parse(raw);
      if (req.cmd === 'persoana') this.person = req.persoana;
      sent.push({person: this.person, ...req});
      let data = [];
      if (req.cmd === 'persoana') data = [{persoana:'A',nume:'Personal'}, {persoana:'B',nume:'Company'}];
      if (req.cmd === 'portof') data = [{simbol:'TVBETETF',sold:10}];
      if (req.cmd === 'ordineActive') data = [{idord:'C1',simbol:'TVBETETF',csauv:'V',tipord:'P',cant:-10,pret:0}];
      if (req.cmd === 'ordine') data = [{idord:'C1',simbol:'TVBETETF',obs:this.person === 'A' ? 'P<54' : 'P<55'}];
      if (req.cmd === 'activit') data = [{simbol:'TVBETETF',op:'cump',cant:10,data:'2026-09-01T00:00:00Z'}];
      if (req.cmd === 'graf_pers_brut') data = [{data:'2026-10-08',nav:100}];
      if (req.cmd === 'graficdata' && !emptyChart) data = [{data:'2026-12-30',deschide:10,maxim:12,minim:9,last:11,volum:25,extra:'private'}];
      const fail = failDetails && req.cmd === 'ordine';
      queueMicrotask(() => this.handlers.message({data:JSON.stringify({cmd:req.cmd,prm:req.prm,OK:fail?0:1,err:fail?'unavailable':null,data})}));
    }
    close() {}
  }
  const context = vm.createContext({window, document:{cookie:'legatura=fixture'},
    WebSocket:Socket, Date, Intl, setTimeout, clearTimeout});
  vm.runInContext(fs.readFileSync('tradeville_bridge/page_ws_client.js','utf8'), context);
  listener({source:window,origin:window.location.origin,data:{
    source:'market-scanner-tradeville-extension-v2',type:'SYNC',etfSymbols,historyStart:'2025-09-16'}});
  return {result:await done,sent,progress};
}

test('reads order details and complete activity under the correct account', async () => {
  const {result,sent} = await collect();
  assert.equal(result.ok,true);
  assert.equal(result.snapshot.accounts[0].order_details[0].obs,'P<54');
  assert.equal(result.snapshot.accounts[1].order_details[0].obs,'P<55');
  assert.equal(result.snapshot.accounts[0].transactions[0].op,'cump');
  assert.ok(result.snapshot.accounts.every(a => a.account_info.length === 0));
  assert.ok(!sent.some(request => request.cmd === 'infocont'));
  const activity = sent.filter(x=>x.cmd === 'activit');
  assert.equal(activity.length,2);
  assert.equal(activity[0].prm.opt,'toate');
  assert.equal(activity[0].prm.d1,'2025-09-16');
  assert.deepEqual([...new Set(sent.map(x=>x.cmd))].sort(),
    ['activit','cursbnr','get_Sume_inDecontare','graf_pers_brut','login','ordine','ordineActive','persoana','portof'].sort());
});

test('optional detail failure preserves positions and reports missing enrichment', async () => {
  const {result} = await collect(true);
  assert.equal(result.ok,true);
  assert.equal(result.snapshot.accounts[0].portfolio[0].sold,10);
  assert.equal(result.snapshot.accounts[0].order_details.length,0);
  assert.ok(result.snapshot.accounts[0].enrichment_errors.length > 0);
});

test('progress reports ordered stages for both accounts without financial data', async () => {
  const {progress} = await collect();
  assert.deepEqual(progress.map(p => p.seq), progress.map((_, i) => i + 1));
  assert.equal(progress[0].stage, 'page');
  assert.equal(progress.at(-1).stage, 'delivery');
  for (const account of [1, 2]) {
    assert.deepEqual(progress.filter(p => p.account === account).map(p => p.stage),
      ['persoana', 'portof', 'ordineActive', 'get_Sume_inDecontare',
       'ordine', 'activit', 'graf_pers_brut', 'complete']);
  }
  assert.ok(progress.every(p => !p.snapshot && !p.token && !p.person));
});

test('ETF jobs never request accounts, positions or orders', async () => {
  const {result,sent} = await collect(false, ['DE.BTCE', 'DE.W1TB', 'DE.BTCE']);
  assert.equal(result.ok, true);
  assert.deepEqual(sent.map(x=>x.cmd), ['login','persoana','graficdata','graficdata']);
  assert.equal(result.snapshot.charts[1].symbol, 'DE.W1TB');
  assert.equal(result.snapshot.charts[0].bars[0].volum, 25);
  assert.equal(result.snapshot.charts[0].bars[0].extra, undefined);
  assert.equal(result.snapshot.accounts, undefined);
});
test('ETF bridge rejects invalid identifiers', async () => {
  const {result,sent} = await collect(false, ['DE.X&foo']);
  assert.equal(result.ok, false);
  assert.ok(!sent.some(x=>x.cmd==='graficdata'));
});

test('tagged successful empty BVB charts are distinct from failures', async () => {
  const {result} = await collect(false, ['DTG','CICE'], true);
  assert.equal(result.snapshot.charts.length, 2);
  assert.ok(result.snapshot.charts.every(chart => chart.no_history === true && !chart.error));
});

test('accepts numeric prefixes on BVB without accepting arbitrary identifiers', async () => {
  const {result, sent} = await collect(false, ['4RT', '2P']);
  assert.equal(result.ok, true);
  assert.deepEqual(sent.filter(x => x.cmd === 'graficdata').map(x => x.prm.simbol), ['4RT', '2P']);
  assert.equal((await collect(false, ['300750'])).result.ok, false);
});
