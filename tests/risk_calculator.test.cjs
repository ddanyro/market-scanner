const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync(require.resolve('../risk_calculator.js'), 'utf8');
const calculate = vm.runInNewContext(source + '\nriskPosition');

test('100 EUR budget and whole shares', () => {
    for (const [distance, amount] of [[2,5000], [4,2500], [5,2000], [8,1200]]) {
        const result = calculate(100, 100, 100-distance, 1);
        assert.equal(result.percent, distance);
        assert.equal(result.limit, 10000 / distance);
        assert.equal(result.investment, amount);
        assert.equal(result.units, amount/100);
        assert.ok(result.loss <= 100);
    }
});

test('decimal boundaries, FX, and insufficient risk budget', () => {
    assert.equal(calculate(10, '1,1', '1.0', 1).units, 100);
    const usd = calculate(100, 100, 96, 0.9);
    assert.equal(usd.units, 27);
    assert.equal(usd.loss, 97.2);
    assert.equal(usd.investment, 2430);
    assert.equal(calculate(100, '5,0245', '4,9995', 0.2).units, 20000);
    assert.equal(calculate(1, 100, 96, 1).units, 0);
});

test('invalid long levels and missing FX produce no size', () => {
    for (const v of ['', null, '0', '-1', 'NaN', 'Infinity', '1,2.3', '1e3']) {
        assert.ok(calculate(v, 10, 9, 1).error);
        assert.ok(calculate(100, 10, v, 1).error);
    }
    assert.ok(calculate(100, 10, 10, 1).error);
    assert.ok(calculate(100, 10, 12, 1).error);
    assert.ok(calculate(100, 10, 9, null).error);
});

test('swing risk uses the exact fraction of the original budget', () => {
    assert.equal(calculate(100, 100, 95, 1, .5).units, 10);
    const result = calculate(100, 100, 95, 1, .375);
    assert.equal(result.allocated, 37.5);
    assert.equal(result.units, 7);
    assert.equal(result.loss, 35);
});
