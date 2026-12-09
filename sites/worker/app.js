'use strict';
const $ = id => document.getElementById(id);
const state = {
    kind: 'bookmark', rows: [], cats: [], category: '*', reverse: false, limit: 36, selected: new Set(), loading: false
};
const types = {
    photo: '图文', video: '视频', text: '文字', article: '文章'
};
const trashNames = {
    synced: '已取消收藏', removed_on_x: '已在 X 取消', restored: '已恢复到本地', pending: '待确认', unknown: '待核对', error: '处理失败', failed: '处理失败'
};
const node = (tag, text, cls) => {
    const el = document.createElement(tag);
    if (text != null)
        el.textContent = text;
    if (cls)
        el.className = cls;
    return el;
};
function button(label, fn, cls) {
    const b = node('button', label, cls);
    b.type = 'button';
    b.onclick = fn;
    return b;
}
function option(value, label) {
    return new Option(label, value);
}
async function api(path, body) {
    const res = await fetch(path, body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {});
    if (!res.headers.get('content-type')?.includes('application/json'))
        throw Error('登录已过期，请刷新页面。');
    const data = await res.json();
    if (!res.ok)
        throw Error(data.error || '请求失败');
    return data;
}
function category(row) {
    return state.cats.some(c => c.id === row.category_id) ? row.category_id : '';
}
function author(row) {
    return String(row.author_id || row.author_username || row.author_name || '');
}
function destinations(select, current = '') {
    select.replaceChildren(option('', '未分类'), ...state.cats.map(c => option(c.id, c.name)));
    select.value = current;
}
function imageUrl(file, url) {
    if (file && /^[a-f0-9]{64}\.(jpg|png|gif|webp|avif)$/.test(file))
        return '/media/' + file;
    try {
        const u = new URL(url);
        if (u.origin === 'https://pbs.twimg.com' && !u.username && !u.password)
            return u.href;
    }
    catch {
    }
    return '';
}
function sort(a, b) {
    if (state.kind === 'trash')
        return (b.deleted_at || '').localeCompare(a.deleted_at || '') || a.id.localeCompare(b.id);
    const rank = (a.x_bookmark_rank ?? Infinity) - (b.x_bookmark_rank ?? Infinity);
    return rank || Number(!(a.source_order > 0)) - Number(!(b.source_order > 0)) || (a.source_order || 0) - (b.source_order || 0) || (b.imported_at || '').localeCompare(a.imported_at || '') || a.id.localeCompare(b.id);
}
function filtered() {
    const q = $('query').value.trim().toLowerCase(), user = $('authors').value;
    return state.rows.filter(r => (state.category === '*' || category(r) === state.category) && (!user || author(r) === user) && (!q || [r.id, r.text, r.article_title, r.author_name, r.author_username, r.url].some(v => String(v || '').toLowerCase().includes(q))));
}
function renderFilters() {
    const counts = new Map(), people = new Map(), prev = $('authors').value;
    for (const r of state.rows) {
        const c = category(r);
        counts.set(c, (counts.get(c) || 0) + 1);
        const k = author(r);
        if (k) {
            const p = people.get(k) || { name: r.author_name || r.author_username || k, handle: r.author_username, count: 0 };
            p.count++;
            people.set(k, p);
        }
    }
    $('authors').replaceChildren(option('', '全部博主'), ...Array.from(people).sort((a, b) => b[1].count - a[1].count || a[1].name.localeCompare(b[1].name)).map(([k, p]) => option(k, p.name + (p.handle ? ' @' + p.handle : '') + ' · ' + p.count)));
    if (people.has(prev))
        $('authors').value = prev;
    $('categories').replaceChildren(...[{ id: '*', name: '全部' }, { id: '', name: '未分类' }, ...state.cats].map(c => {
        const b = button(c.name + ' ' + (c.id === '*' ? state.rows.length : counts.get(c.id) || 0), () => {
            state.category = c.id;
            resetFilter();
            renderFilters();
        });
        b.setAttribute('aria-pressed', String(c.id === state.category));
        return b;
    }));
    destinations($('dest'));
}
async function save(body) {
    try {
        await api('/api/categories', body);
        return true;
    }
    catch (e) {
        $($('dialog').open ? 'dialogStatus' : 'status').textContent = e.message;
        return false;
    }
}
function card(row) {
    const el = node('article', null, 'card'), body = node('div', null, 'body');
    if (state.kind === 'bookmark') {
        const label = node('label', null, 'pick'), check = node('input');
        check.type = 'checkbox';
        check.checked = state.selected.has(row.id);
        check.onchange = () => {
            check.checked ? state.selected.add(row.id) : state.selected.delete(row.id);
            bulk();
        };
        label.append(check, ' 选中此帖');
        el.append(label);
    }
    const cover = imageUrl(row.cover_file, row.article_cover_url || row.thumbnail_url);
    const link = 'https://x.com/i/status/' + row.id;
    if (cover) {
        const a = node('a'), img = node('img', null, 'cover');
        a.href = link;
        a.target = '_blank';
        a.rel = 'noreferrer';
        img.loading = 'lazy';
        img.alt = '帖子封面';
        img.onload = () => el.classList.toggle('wide', img.naturalWidth > img.naturalHeight);
        img.onerror = () => a.remove();
        img.src = cover;
        a.append(img);
        el.append(a);
    }
    const who = node('div', null, 'author'), key = author(row), name = row.author_name || row.author_username || '未知作者';
    const face = button('', () => {
        $('authors').value = key;
        resetFilter();
    });
    face.setAttribute('aria-label', '查看 ' + name + ' 的收藏');
    face.disabled = !key;
    const avatar = imageUrl(row.avatar_file, row.author_avatar), fallback = node('span', name.slice(0, 1), 'avatar');
    if (avatar) {
        const img = node('img', null, 'avatar');
        img.alt = '';
        img.loading = 'lazy';
        img.onerror = () => face.replaceChildren(fallback);
        img.src = avatar;
        face.append(img);
    }
    else
        face.append(fallback);
    const info = node('div');
    info.append(node('strong', name), node('small', row.author_username ? '@' + row.author_username : ''));
    who.append(face, info);
    body.append(who);
    if (row.article_title)
        body.append(node('strong', row.article_title));
    const p = node('p', row.text || '尚未保存正文', 'post');
    body.append(p);
    if ((row.text || '').length > 65 || (row.text || '').includes('\n')) {
        const expand = button('展开正文', () => {
            expand.textContent = p.classList.toggle('expanded') ? '收起正文' : '展开正文';
        }, 'text-btn');
        body.append(expand);
    }
    if (row.x_post_unavailable_reason)
        body.append(node('p', '原帖不可用 · 已保留收藏', 'warning'));
    if (state.kind === 'bookmark') {
        const d = node('details'), summary = node('summary', '分类 · ' + (state.cats.find(c => c.id === row.category_id)?.name || '未分类')), sel = node('select');
        sel.setAttribute('aria-label', '移动此帖到分类');
        destinations(sel, category(row));
        sel.onchange = async () => {
            sel.disabled = true;
            if (await save({ action: 'move', ids: [row.id], destination: sel.value || null })) {
                row.category_id = sel.value;
                renderFilters();
                render();
            }
            else {
                sel.value = category(row);
                sel.disabled = false;
            }
        };
        d.append(summary, sel);
        body.append(d);
    }
    else
        body.append(node('small', (trashNames[row.x_sync_status] || row.x_sync_status || '') + ' · ' + (row.deleted_at || '')));
    const foot = node('div', null, 'footer'), a = node('a', '在 X 查看原帖');
    a.href = link;
    a.target = '_blank';
    a.rel = 'noreferrer';
    foot.append(a, node('small', types[row.content_type] || ''));
    body.append(foot);
    el.append(body);
    return el;
}
function bulk() {
    $('bulk').hidden = !state.selected.size;
    $('selected').textContent = '已选 ' + state.selected.size + ' 条';
}
function render() {
    const rows = filtered();
    if (state.reverse)
        rows.reverse();
    $('count').textContent = state.loading ? '正在读取收藏…' : '共 ' + rows.length + ' 条';
    $('cards').replaceChildren(...rows.slice(0, state.limit).map(card));
    if (!state.loading && !rows.length)
        $('cards').append(node('p', state.rows.length ? '没有符合条件的记录。' : '暂无记录。'));
    $('more').hidden = rows.length <= state.limit;
    $('selectAll').hidden = state.kind !== 'bookmark' || !rows.length;
    bulk();
}
function resetFilter() {
    state.limit = 36;
    state.selected.clear();
    render();
}
let generation = 0;
async function load(kind) {
    const run = ++generation;
    state.kind = kind;
    state.loading = true;
    state.rows = [];
    state.selected.clear();
    state.category = '*';
    state.limit = 36;
    $('authors').value = '';
    $('query').value = '';
    $('heading').textContent = kind === 'bookmark' ? '我的收藏' : '回收站';
    $('manage').hidden = kind === 'trash';
    $('library').setAttribute('aria-pressed', String(kind === 'bookmark'));
    $('trash').setAttribute('aria-pressed', String(kind === 'trash'));
    $('status').textContent = '';
    renderFilters();
    render();
    try {
        const cats = await api('/api/categories');
        let rows = [], part, after = '';
        do {
            part = await api('/api/items?kind=' + kind + '&after=' + encodeURIComponent(after));
            if (run !== generation)
                return;
            rows.push(...part);
            after = part.at(-1)?.id || '';
        } while (part.length === 100);
        state.cats = cats;
        state.rows = rows.sort(sort);
        state.loading = false;
        renderFilters();
        render();
    }
    catch (e) {
        if (run === generation) {
            $('count').textContent = '读取失败';
            $('status').textContent = e.message;
        }
    }
}
async function refreshCategories() {
    state.cats = await api('/api/categories');
    if (!state.cats.some(c => c.id === state.category) && state.category !== '')
        state.category = '*';
    renderFilters();
    render();
    editList();
}
function editList() {
    $('editList').replaceChildren(...state.cats.map(c => {
        const wrap = node('div', null, 'edit'), input = node('input');
        input.value = c.name;
        input.maxLength = 80;
        input.setAttribute('aria-label', '分类 ' + c.name);
        const change = async (action) => {
            if (action === 'delete' && !confirm('删除「' + c.name + '」并将其中的收藏设为未分类？'))
                return;
            if (await save({ action, id: c.id, name: input.value }))
                await refreshCategories();
        };
        wrap.append(input, button('改名', () => change('rename')), button('删除', () => change('delete')));
        return wrap;
    }));
}
$('manage').onclick = () => {
    editList();
    $('dialogStatus').textContent = '';
    $('dialog').showModal();
};
$('newCategory').onsubmit = async (e) => {
    e.preventDefault();
    if (await save({ action: 'create', name: $('newName').value })) {
        $('newName').value = '';
        await refreshCategories();
    }
};
$('selectAll').onclick = () => {
    state.selected = new Set(filtered().map(r => r.id));
    render();
};
$('clear').onclick = () => {
    state.selected.clear();
    render();
};
$('move').onclick = async () => {
    const ids = [...state.selected], dest = $('dest').value || null;
    $('move').disabled = true;
    try {
        for (let i = 0; i < ids.length; i += 500) {
            const batch = ids.slice(i, i + 500);
            if (!await save({ action: 'move', ids: batch, destination: dest }))
                break;
            const done = new Set(batch);
            for (const r of state.rows)
                if (done.has(r.id)) {
                    r.category_id = dest;
                    state.selected.delete(r.id);
                }
        }
        renderFilters();
        render();
    }
    finally {
        $('move').disabled = false;
    }
};
$('library').onclick = () => load('bookmark');
$('trash').onclick = () => load('trash');
$('authors').onchange = resetFilter;
$('query').oninput = resetFilter;
$('reverse').onclick = () => {
    state.reverse = !state.reverse;
    $('reverse').setAttribute('aria-pressed', String(state.reverse));
    resetFilter();
};
$('more').onclick = () => {
    state.limit += 36;
    render();
};
$('theme').value = localStorage.getItem('theme') || 'auto';
document.documentElement.dataset.theme = $('theme').value;
$('theme').onchange = () => {
    localStorage.setItem('theme', $('theme').value);
    document.documentElement.dataset.theme = $('theme').value;
};
load('bookmark');
