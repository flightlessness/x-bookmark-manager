// Exercise the built Worker with SQLite transactions and an in-memory bucket.
import test from 'node:test';
import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import worker from './dist/server/index.js';
const base = 'https://archive.example';
const visitor = { 'oai-authenticated-user-id': 'fixture-owner' };
const mac = { 'X-Mac-Upload-Key': 'fixture-key' };
function setup() {
    const raw = new DatabaseSync(':memory:');
    raw.exec(readFileSync(new URL('./drizzle/0000_archive.sql', import.meta.url), 'utf8'));
    const db = { prepare(sql) {
            const stmt = raw.prepare(sql);
            let args = [];
            return {
                bind(...values) {
                    args = values;
                    return this;
                }, all() {
                    return { results: stmt.all(...args) };
                }, run() {
                    return { meta: stmt.run(...args) };
                }
            };
        }, batch(statements) {
            raw.exec('BEGIN');
            try {
                const results = statements.map(s => s.run());
                raw.exec('COMMIT');
                return results;
            }
            catch (e) {
                raw.exec('ROLLBACK');
                throw e;
            }
        } };
    const images = new Map(), bucket = {
        async put(k, body, meta) {
            images.set(k, { body, ...meta });
        }, async get(k) {
            return images.get(k);
        }, async head(k) {
            return images.get(k);
        }
    };
    return async (path, { method = 'GET', headers = {}, body } = {}) => worker.fetch(new Request(base + path, { method, headers, body }), { DB: db, BUCKET: bucket, MAC_UPLOAD_KEY: 'fixture-key' });
}
const hash = value => createHash('sha256').update(value).digest('hex');
function change(kind, id, data) {
    const payload = JSON.stringify(data);
    return {
        kind, id, payload, digest: hash(payload)
    };
}
const upload = (call, changes) => call('/api/sync/delta', { method: 'POST', headers: mac, body: JSON.stringify({ changes }) });
const edit = (call, body, origin = base) => call('/api/categories', { method: 'POST', headers: { ...visitor, Origin: origin, 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
const read = async (call, path) => (await call(path, { headers: visitor })).json();
test('private pages, data, bytes and upload endpoints require the appropriate access', async () => {
    const call = setup();
    assert.equal((await call('/')).status, 302);
    for (const path of ['/api/items', '/api/categories', '/media/nothing', '/app.js'])
        assert.equal((await call(path)).status, 401);
    assert.equal((await call('/api/sync/manifest', { headers: visitor })).status, 403);
    assert.equal((await call('/api/items', { headers: mac })).status, 401);
    assert.equal((await edit(call, { action: 'create', name: '不应写入' }, 'https://elsewhere.example')).status, 403);
    assert.deepEqual(await read(call, '/api/categories'), []);
});
test('cloud category moves, renames, deletions and explicit unassignment survive repeated Mac uploads', async () => {
    const call = setup();
    const source = [change('category', '1', { name: '文字' }), change('bookmark', '123', { text: '第一版', category_id: 1 })];
    assert.equal((await upload(call, source)).status, 200);
    await edit(call, { action: 'move', ids: ['123'], destination: '1' });
    await upload(call, [{ kind: 'category', id: '1', payload: null }]);
    assert.equal((await read(call, '/api/categories'))[0].name, '文字');
    const created = await (await edit(call, { action: 'create', name: '稍后阅读' })).json();
    assert.ok(created.id);
    assert.equal((await edit(call, { action: 'create', name: '稍后阅读' })).status, 409);
    assert.equal((await edit(call, { action: 'move', ids: ['123'], destination: created.id })).status, 200);
    const update = change('bookmark', '123', { text: '第二版', category_id: 1, x_post_unavailable_reason: 'suspended' });
    await upload(call, [update]);
    await upload(call, [update]);
    const [row] = await read(call, '/api/items');
    assert.equal(row.text, '第二版');
    assert.equal(row.category_id, created.id);
    assert.equal(row.x_post_unavailable_reason, 'suspended');
    await edit(call, { action: 'rename', id: '1', name: '笔记' });
    await upload(call, [source[0]]);
    assert.ok((await read(call, '/api/categories')).some(c => c.name === '笔记'));
    await edit(call, { action: 'move', ids: ['123'], destination: null });
    await upload(call, [update]);
    assert.equal((await read(call, '/api/items'))[0].category_id, null);
    await edit(call, { action: 'delete', id: '1' });
    await upload(call, [source[0]]);
    assert.equal((await read(call, '/api/categories')).length, 1);
    await upload(call, [change('trash', '123', { text: '回收内容', x_sync_status: 'synced' }), { kind: 'bookmark', id: '123', payload: null }]);
    assert.equal((await read(call, '/api/items')).length, 0);
    assert.equal((await read(call, '/api/items?kind=trash'))[0].text, '回收内容');
});
test('corrupt batch leaves D1 untouched and image hashes round-trip', async () => {
    const call = setup(), first = change('bookmark', '1', { text: '样本' }), bad = { ...first, id: '2', digest: 'incorrect' };
    assert.equal((await upload(call, [first, bad])).status, 400);
    assert.deepEqual(await read(call, '/api/items'), []);
    const data = Buffer.from('sample'), name = hash('fixture-url') + '.jpg', path = '/api/sync/media/' + name;
    const req = { method: 'PUT', body: data, headers: { ...mac, 'Content-Length': String(data.length), 'X-Content-SHA256': hash(data) } };
    assert.equal((await call(path, req)).status, 200);
    assert.equal((await (await call(path, { headers: mac })).json()).digest, hash(data));
    assert.deepEqual(Buffer.from(await (await call('/media/' + name, { headers: visitor })).arrayBuffer()), data);
    assert.equal((await call('/media/' + name)).status, 401);
    await upload(call, [first]);
    const proof = await (await call('/api/sync/verify', { method: 'POST', headers: mac, body: JSON.stringify({ keys: [['bookmark', '1']], media: [name] }) })).json();
    assert.deepEqual(proof, { rows: [['bookmark', '1', first.digest]], files: [[name, hash(data)]] });
});
