// The protected portfolio replaces this section on each refresh.
function initSwingV2(root) {
    if (!root) return;
    const market = root.querySelector('select');
    if (!market) return;
    function showMarket() {
        for (const item of root.querySelectorAll('[data-context]')) {
            item.hidden = market.value !== '' && item.dataset.context !== market.value;
            if (item.hidden && item.open) item.open = false;
        }
        for (const headline of root.querySelectorAll('.v2-intro')) {
            headline.hidden = headline.dataset.scope !== market.value;
        }
    }
    market.addEventListener('change', showMarket);
    showMarket();
    if (!root.querySelector('.v2-tools')) return;
    const rows = Array.from(root.querySelectorAll('.v2-item'));
    const filters = root.querySelector('.v2-filters');
    const search = root.querySelector('input[type="search"]');
    const more = root.querySelector('[data-more]');
    const less = root.querySelector('[data-less]');
    const count = root.querySelector('[aria-live]');
    const retail = root.classList.contains('v2-etfs');
    const pageSize = 5;
    let limit = pageSize;
    const normalize = s => s.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
    const terms = rows.map(row => normalize(row.dataset.search));

    function render() {
        const group = filters.querySelector('[aria-pressed="true"]').dataset.filter;
        const query = normalize(search.value.trim());
        let total = 0;
        const counts = {all: 0};
        rows.forEach((row, i) => {
            const key = row.dataset.group;
            const matches = (!market.value || market.value === row.dataset.market) && terms[i].includes(query);
            if (matches) {
                counts.all++;
                counts[key] = (counts[key] || 0) + 1;
            }
            const included = matches && (group === 'all' || key === group);
            if (included) total++;
            row.hidden = !included || total > limit;
            if (row.hidden) row.open = false;
        });
        for (const button of filters.children) {
            button.querySelector('span').textContent = counts[button.dataset.filter] || 0;
        }
        root.querySelector('.v2-head').hidden = total === 0;
        root.querySelector('.v2-empty').hidden = total !== 0;
        count.textContent = total === 1 ? (retail ? 'Un instrument' : 'Un scenariu')
            : total ? Math.min(limit, total) + ' din ' + total + (retail ? ' instrumente' : ' scenarii') : '';
        less.hidden = limit <= pageSize;
        more.hidden = limit >= total;
        if (!more.hidden) more.textContent = 'Arată încă ' + Math.min(pageSize, total - limit);
    }

    function select(button) {
        for (const item of filters.children) item.setAttribute('aria-pressed', String(item === button));
        limit = pageSize;
        render();
    }
    filters.addEventListener('click', event => {
        const button = event.target.closest('[data-filter]');
        if (button) select(button);
    });
    const initial = filters.querySelector('[aria-pressed="true"]');
    function searchAll() {
        select(search.value.trim() || market.value ? filters.querySelector('[data-filter="all"]') : initial);
    }
    search.addEventListener('input', searchAll);
    market.addEventListener('change', searchAll);
    more.addEventListener('click', () => {
        limit += pageSize;
        render();
    });
    less.addEventListener('click', () => {
        limit = pageSize;
        render();
        filters.querySelector('[aria-pressed="true"]').focus();
    });
    render();
}
