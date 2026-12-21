// Execute the actual dashboard script with a simulated browser and no network.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const script = require('node:fs').readFileSync(0, 'utf8');
const storage = new Map([['marketScannerFirebaseToken:market-scanner-test', 'old']]);
const events = {};
const elements = {};
const requests = [];
const notices = [];
let token = 'expired';
let denied = false;
let testFailure = '';

vm.runInNewContext(script, {
    URL, AbortSignal,
    window: {
        navigator: {}, PushManager: {}, matchMedia: () => ({matches: false}),
        marketScannerPortfolioAuthenticated: true,
        addEventListener(name, fn) { events[name] = fn; },
    },
    document: {
        baseURI: 'https://ddanyro.github.io/market-scanner/',
        readyState: 'complete', visibilityState: 'visible',
        addEventListener(name, fn) { events[name] = fn; },
        getElementById: id => elements[id],
        createElement: () => ({dataset: {}, addEventListener(name, fn) { this[name] = fn; }}),
    },
    navigator: {serviceWorker: {register: async () => ({})}},
    Notification: {permission: 'granted'},
    sessionStorage: {getItem: () => 'session'},
    localStorage: {
        getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v),
        removeItem: k => storage.delete(k),
    },
    firebase: {apps: [{}], messaging: () => ({
        getToken: async () => token, deleteToken: async () => { token = 'renewed'; },
        onMessage: () => {},
    })},
    alert: text => notices.push(text),
    fetch: async (url, init) => {
        assert.equal(init.headers.Authorization, 'Bearer session');
        const action = url.split('/').pop();
        const body = JSON.parse(init.body);
        requests.push([action, body.token, body.previous]);
        if (action === 'test' && testFailure) {
            return {ok: false, json: async () => ({code: testFailure})};
        }
        const code = denied ? 'AUTH' : body.token === 'expired' ? 'UNREGISTERED' :
            {register: 'ACTIVE', test: 'ACCEPTED', unregister: 'DISABLED'}[action];
        return {ok: !denied && body.token !== 'expired', json: async () => ({code})};
    },
});

const settle = () => new Promise(resolve => setImmediate(resolve));
async function check() {
    elements.navMenu = {appendChild: el => { elements[el.id] = el; }};
    await events.load();
    await settle();
    const {buyNowPushButton: button, testBuyNowPushButton: test} = elements;
    assert.deepEqual(requests, [['register', 'expired', 'old'], ['register', 'renewed', 'old']]);
    assert.equal(button.dataset.active, 'true');
    assert.equal(test.hidden, false);
    await test.click();
    assert.equal(requests.at(-1)[0], 'test');
    assert.match(notices.pop(), /acceptat/);
    testFailure = 'TEST_FAILED';
    await test.click();
    assert.match(notices.pop(), /testul către Firebase/);
    assert.equal(button.dataset.active, 'true');
    testFailure = '';
    denied = true;
    events.visibilitychange();
    await settle();
    assert.equal(button.dataset.active, 'false');
    assert.equal(test.hidden, true);
    denied = false;
    await button.click();
    assert.equal(button.dataset.active, 'true');
    await button.click();
    assert.equal(requests.at(-1)[0], 'unregister');
    assert.equal(button.dataset.active, 'false');
    const count = requests.length;
    events.visibilitychange();
    await settle();
    assert.equal(requests.length, count);
}
check().catch(error => { console.error(error); process.exitCode = 1; });
