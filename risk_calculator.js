// Embedded in the authenticated detail window. No requests or order submission.
// Eight decimal places keep exact boundaries when rounding to whole units.
function riskDecimal(raw) {
    const text = String(raw ?? '').trim().replace(',', '.');
    if (!/^(?:[0-9]{1,12}(?:\.[0-9]{0,8})?|\.[0-9]{1,8})$/.test(text)) return 0n;
    const [whole, fraction = ''] = text.split('.');
    return BigInt(whole || '0') * 100000000n + BigInt(fraction.padEnd(8, '0'));
}

function riskPosition(budget, entry, stop, rate, exposure = 1) {
    const scale = 100000000n;
    const [base, e, s, fx, factor] = [budget, entry, stop, rate, exposure].map(riskDecimal);
    const b = base * factor / scale;
    if (!fx) return {error: 'Cursul de conversie în EUR nu este disponibil.'};
    if (!b || !e || !s) return {error: 'Introdu valori pozitive, fără separatori de mii. Poți folosi virgula sau punctul zecimal.'};
    if (s >= e) return {error: 'Stopul trebuie să fie sub prețul de intrare pentru o poziție long.'};
    const distance = e - s;
    const units = b * scale / (distance * fx);
    if (units > BigInt(Number.MAX_SAFE_INTEGER)) return {error: 'Cantitate prea mare. Verifică valorile introduse.'};
    const amount = Number(units * e) / Number(scale);
    return {
        allocated: Number(b) / Number(scale),
        units: Number(units),
        percent: 100 * Number(distance) / Number(e),
        amount,
        limit: Number(b * e) / Number(distance * scale),
        investment: Number(units * e * fx) / Number(scale * scale),
        loss: Number(units * distance * fx) / Number(scale * scale)
    };
}

function mountRiskCalculator(detail) {
    const root = document.getElementById('risk-calculator');
    if (!root) return;
    const defaults = detail.riskCalculator;
    const code = defaults.currency || detail.currency;
    const key = 'market-scanner-risk-budget-eur-v1';
    root.innerHTML = `
        <style>
        #risk-calculator{margin:16px 0;min-width:0}
        #risk-calculator .risk-heading{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
        #risk-calculator h2{margin:0;font-size:19px}
        #risk-calculator button{cursor:pointer;border:1px solid #dad5fd;border-radius:9px;padding:8px 12px;background:#f6f5ff;color:#5140b6;font-weight:650}
        #risk-calculator .risk-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin:14px 0}
        #risk-calculator label,#risk-calculator .risk-results span{display:block;color:#475569;font-size:13px;font-weight:600}
        #risk-calculator input{display:block;margin-top:6px;width:100%;padding:11px;border:1px solid #cbd5e1;border-radius:9px;background:white;color:#172033;font:inherit;font-weight:600;font-size:16px}
        #risk-calculator :focus-visible{outline:3px solid #7760f9;outline-offset:2px}
        #risk-calculator .risk-results{grid-template-columns:repeat(4,minmax(0,1fr));padding:14px;border-radius:12px;background:#f3f2ff}
        #risk-calculator output{display:block;margin-top:6px;font-size:clamp(17px,2vw,23px);font-weight:750;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
        #risk-calculator small{display:block;font-size:12px;line-height:1.55;color:#526079}
        #risk-calculator [role=status]{color:#a33816;font-size:14px;margin-bottom:8px}
        @media(max-width:680px){
            #risk-calculator .risk-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
            #risk-calculator label:first-child{grid-column:1/-1}
        }
        </style>
        <div class="risk-heading"><h2>Calculator de risc</h2><button type="button">Restabilește prețurile</button></div>
        <small id="risk-source"></small>
        <div class="risk-grid">
          <label>Buget de risc (EUR)<input id="risk-budget" inputmode="decimal" autocomplete="off" value="100"></label>
          <label>Intrare (<span class="risk-code"></span>)<input id="risk-entry" inputmode="decimal" autocomplete="off"></label>
          <label>Stop loss (<span class="risk-code"></span>)<input id="risk-stop" inputmode="decimal" autocomplete="off"></label>
        </div>
        <div class="risk-grid risk-results" aria-live="polite" aria-atomic="true">
          <div><span>Distanță până la stop</span><output id="risk-percent"></output></div>
          <div><span>Unități întregi</span><output id="risk-units"></output></div>
          <div><span>Investiție</span><output id="risk-investment"></output><small id="risk-native"></small></div>
          <div><span>Pierdere la stop</span><output id="risk-loss"></output></div>
        </div>
        <div role="status"></div>
        <small id="risk-limit"></small>
        <small id="risk-rate"></small>
        <small>Simulare pentru o poziție nouă, fără limite de cash sau comisioane. Execuția sub stop poate mări pierderea. Calculatorul nu trimite ordine.</small>
        <small id="risk-preference"></small>`;
    const get = id => root.querySelector('#risk-' + id);
    const budget = get('budget'), entry = get('entry'), stop = get('stop');
    const format = (value, digits) => value.toLocaleString('ro-RO', {
        minimumFractionDigits: digits, maximumFractionDigits: digits
    });
    const money = value => format(value, 2) + ' EUR';
    root.querySelectorAll('.risk-code').forEach(el => el.textContent = code);
    get('source').textContent = defaults.source;
    if (defaults.rate && code !== 'EUR') get('rate').textContent = '1 ' + code + ' = ' + format(defaults.rate, 8) + ' EUR';
    try {
        const saved = localStorage.getItem(key);
        if (saved && riskDecimal(saved) > 0n) budget.value = saved;
        get('preference').textContent = 'Bugetul se păstrează în acest browser.';
    } catch {
        get('preference').textContent = 'Salvarea locală este indisponibilă.';
    }
    function update() {
        const result = riskPosition(budget.value, entry.value, stop.value, defaults.rate, defaults.exposure);
        if (defaults.exposure) {
            get('source').textContent = defaults.source + ' · ' + format(defaults.exposure * 100, 1)
                + '% din bugetul de risc' + (result.error ? '' : ' = ' + money(result.allocated));
        }
        get('percent').textContent = result.error ? '—' : format(result.percent, 2) + '%';
        get('units').textContent = result.error ? '—' : format(result.units, 0);
        get('investment').textContent = result.error ? '—' : money(result.investment);
        get('limit').textContent = result.error ? '' : 'Plafon teoretic înainte de rotunjirea cantității · ' + money(result.limit);
        get('native').textContent = result.error || code === 'EUR' ? '' : format(result.amount, 2) + ' ' + code;
        get('loss').textContent = result.error ? '—' : money(result.loss);
        root.querySelector('[role=status]').textContent = result.error ||
            (result.units === 0 ? 'Bugetul nu acoperă riscul unei singure unități.' : '');
    }
    function restore() {
        entry.value = String(defaults.entry ?? '').replace('.', ',');
        stop.value = String(defaults.stop ?? '').replace('.', ',');
        update();
    }
    root.addEventListener('input', event => {
        if (event.target === budget && riskDecimal(budget.value) > 0n) {
            try { localStorage.setItem(key, budget.value.trim()); }
            catch { get('preference').textContent = 'Bugetul nu a putut fi salvat în browser.'; }
        }
        update();
    });
    root.querySelector('button').addEventListener('click', restore);
    restore();
}
