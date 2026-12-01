/* ai_pages.js - small helpers for the AI pages (no library needed)
   1) Pager: add data-paginate="5" to a <table> or to any box whose children have data-page-item.
   2) The filter box remembers if it was folded (per browser). */
(function () {
    function el(tag, text, attrs) {
        var e = document.createElement(tag);
        if (text != null) { e.textContent = text; }
        Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
        return e;
    }

    function paginate(box) {
        var size = parseInt(box.getAttribute('data-paginate'), 10) || 5;
        var items = box.tagName === 'TABLE'
            ? Array.prototype.slice.call(box.tBodies[0] ? box.tBodies[0].rows : []).filter(function (r) { return !r.querySelector('.ac-empty'); })
            : Array.prototype.slice.call(box.querySelectorAll(':scope > [data-page-item]'));
        if (items.length <= size) { return; }
        var holder = box.tagName === 'TABLE' && box.parentNode.classList.contains('table-wrap') ? box.parentNode : box;
        var bar = el('div', null, {'class': 'ap-pager'});
        var info = el('span', null, {'class': 'ap-pager-info', 'aria-live': 'polite'});
        var btns = el('div', null, {'class': 'ap-pager-btns', role: 'group', 'aria-label': 'Pages'});
        bar.appendChild(info); bar.appendChild(btns);
        holder.parentNode.insertBefore(bar, holder.nextSibling);
        var pages = Math.ceil(items.length / size), current = 1;

        function render() {
            items.forEach(function (item, i) { item.hidden = !(i >= (current - 1) * size && i < current * size); });
            var from = (current - 1) * size + 1, to = Math.min(current * size, items.length);
            info.textContent = 'Showing ' + from + '-' + to + ' of ' + items.length;
            btns.textContent = '';
            var prev = el('button', 'Previous', {type: 'button'}); prev.disabled = current === 1;
            prev.onclick = function () { current -= 1; render(); };
            btns.appendChild(prev);
            for (var p = 1; p <= pages; p++) {
                (function (n) {
                    var b = el('button', String(n), {type: 'button', 'aria-label': 'Page ' + n});
                    if (n === current) { b.setAttribute('aria-current', 'page'); }
                    b.onclick = function () { current = n; render(); };
                    btns.appendChild(b);
                })(p);
            }
            var next = el('button', 'Next', {type: 'button'}); next.disabled = current === pages;
            next.onclick = function () { current += 1; render(); };
            btns.appendChild(next);
        }
        render();
    }
    document.querySelectorAll('[data-paginate]').forEach(paginate);

    var box = document.querySelector('details.ap-filters');
    if (box) {
        try {
            if (localStorage.getItem('apFiltersClosed') === '1') { box.removeAttribute('open'); }
            box.addEventListener('toggle', function () { localStorage.setItem('apFiltersClosed', box.open ? '0' : '1'); });
        } catch (e) { /* storage blocked: the box just stays open */ }
    }
})();