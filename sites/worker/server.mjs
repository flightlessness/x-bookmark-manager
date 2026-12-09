const kinds = new Set(['bookmark', 'trash', 'category', 'author', 'account', 'group', 'member']);
const imageType = {
    jpg: 'image/jpeg', png: 'image/png', webp: 'image/webp', gif: 'image/gif', avif: 'image/avif'
};
const imageName = /^[a-f0-9]{64}\.(jpg|png|webp|gif|avif)$/;
const headers = { 'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer' };
const json = (data, status = 200) => Response.json(data, { status, headers });
const error = (message, status = 400) => json({ error: message }, status);
async function digest(input) {
    return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', input)), b => b.toString(16).padStart(2, '0')).join('');
}
async function service(request, env, path, query) {
    if (!env.MAC_UPLOAD_KEY || request.headers.get('X-Mac-Upload-Key') !== env.MAC_UPLOAD_KEY)
        return error('需要 Mac 上传凭证', 403);
    const db = env.DB;
    if (path === '/api/sync/manifest' && request.method === 'GET') {
        const after = Number(query.get('after') || 0);
        if (!Number.isSafeInteger(after) || after < 0)
            return error('游标无效');
        const { results } = await db.prepare('SELECT rowid AS cursor, kind, id, digest FROM records WHERE rowid>? ORDER BY rowid LIMIT 500').bind(after).all();
        return json({ rows: results });
    }
    if (path === '/api/sync/verify' && request.method === 'POST') {
        const { keys, media } = await request.json();
        if (!Array.isArray(keys) || keys.length > 40 || !Array.isArray(media) || media.length > 2)
            return error('样本数量无效');
        const rows = [];
        for (const [kind, id] of keys) {
            const row = await db.prepare('SELECT payload FROM records WHERE kind=? AND id=?').bind(kind, id).all();
            const payload = row.results[0]?.payload;
            rows.push([kind, id, payload ? await digest(new TextEncoder().encode(payload)) : null]);
        }
        const files = [];
        for (const name of media) {
            if (!imageName.test(name))
                return error('图片名称无效');
            const object = await env.BUCKET.get(name);
            files.push([name, object ? await digest(await new Response(object.body).arrayBuffer()) : null]);
        }
        return json({ rows, files });
    }
    if (path === '/api/sync/delta' && request.method === 'POST') {
        const { changes } = await request.json();
        if (!Array.isArray(changes) || !changes.length || changes.length > 40)
            return error('批次数量无效');
        const statements = [];
        for (const change of changes) {
            const { kind, id, payload } = change;
            if (!kinds.has(kind) || typeof id !== 'string' || !id.length || id.length > 320)
                return error('记录无效');
            if (payload === null) {
                statements.push(db.prepare('DELETE FROM records WHERE kind=? AND id=?').bind(kind, id));
            }
            else {
                if (typeof payload !== 'string' || !payload.startsWith('{') || payload.length > 750000)
                    return error('数据无效');
                const hash = await digest(new TextEncoder().encode(payload));
                if (hash !== change.digest)
                    return error('内容校验失败');
                statements.push(db.prepare('INSERT INTO records(kind,id,payload,digest) VALUES(?,?,?,?) ON CONFLICT(kind,id) DO UPDATE SET payload=excluded.payload,digest=excluded.digest').bind(kind, id, payload, hash));
            }
        }
        await db.batch(statements);
        return json({ saved: changes.length });
    }
    const key = path.slice('/api/sync/media/'.length);
    if (path.startsWith('/api/sync/media/') && imageName.test(key)) {
        if (request.method === 'GET') {
            const object = await env.BUCKET.head(key);
            return json({ digest: object?.customMetadata?.sha256 || null });
        }
        if (request.method === 'PUT') {
            const size = Number(request.headers.get('content-length'));
            if (!(size > 0 && size <= 24 * 1024 * 1024))
                return error('文件大小无效', 413);
            const bytes = await request.arrayBuffer();
            const hash = await digest(bytes);
            if (hash !== request.headers.get('X-Content-SHA256'))
                return error('图片校验失败');
            await env.BUCKET.put(key, bytes, { httpMetadata: { contentType: imageType[key.split('.').pop()] }, customMetadata: { sha256: hash } });
            return json({ digest: hash });
        }
    }
    return error('接口不存在', 404);
}
async function editCategory(request, db) {
    const { action, id, name, destination, ids } = await request.json();
    if (action === 'move') {
        if (!Array.isArray(ids) || ids.length < 1 || ids.length > 1000 || !ids.every(i => typeof i === 'string' && /^\d+$/.test(i)))
            return error('收藏编号无效');
        const pin = db.prepare(`INSERT OR IGNORE INTO category_edits(id,name)
      SELECT id,name FROM categories WHERE id=?`).bind(destination);
        const move = db.prepare(`INSERT INTO assignments(tweet_id,category_id)
      SELECT r.id, ?1 FROM records r WHERE r.kind='bookmark' AND r.id IN (SELECT value FROM json_each(?2))
      AND (?1 IS NULL OR EXISTS(SELECT 1 FROM categories WHERE id=?1))
      ON CONFLICT(tweet_id) DO UPDATE SET category_id=excluded.category_id`).bind(destination, JSON.stringify(ids));
        const [, result] = await db.batch([pin, move]);
        if (!result.meta.changes)
            return error('收藏或分类已变更，请刷新', 409);
        return json({ ok: true });
    }
    if (!['create', 'rename', 'delete'].includes(action))
        return error('分类操作无效');
    const key = action === 'create' ? 'cloud-' + crypto.randomUUID() : id;
    if (typeof key !== 'string' || !key)
        return error('请选择分类');
    const label = action === 'delete' ? null : String(name ?? '').trim().normalize('NFKC');
    if (action !== 'delete' && (!label || label.length > 80))
        return error('请输入 1 至 80 个字符的名称');
    const result = await db.prepare(`INSERT INTO category_edits(id,name)
    SELECT ?1,?2 WHERE (?3='create' OR EXISTS(SELECT 1 FROM categories WHERE id=?1))
    AND NOT EXISTS(SELECT 1 FROM categories WHERE lower(name)=lower(?2) AND id<>?1)
    ON CONFLICT(id) DO UPDATE SET name=excluded.name`).bind(key, label, action).run();
    return result.meta.changes ? json({ ok: true, id: key }) : error('分类已变更或名称重复', 409);
}
async function route(request, env) {
    const url = new URL(request.url), path = url.pathname;
    // Publicly reachable Workers return 204 here. The private Sites gateway must intercept anonymous probes.
    if (path === '/api/access-probe')
        return new Response(null, { status: 204, headers });
    if (path.startsWith('/api/sync/'))
        return service(request, env, path, url.searchParams);
    if (!request.headers.get('oai-authenticated-user-id')) {
        if (path === '/' && request.method === 'GET')
            return Response.redirect(url.origin + '/signin-with-chatgpt?return_to=%2F', 302);
        return error('请使用站点所有者账号登录', 401);
    }
    if (path === '/api/categories' && request.method === 'POST') {
        if (request.headers.get('Origin') !== url.origin || !request.headers.get('content-type')?.startsWith('application/json'))
            return error('请求来源无效', 403);
        return editCategory(request, env.DB);
    }
    if (request.method !== 'GET')
        return error('请求方法无效', 405);
    if (path === '/api/categories')
        return json((await env.DB.prepare('SELECT id,name FROM categories ORDER BY name COLLATE NOCASE,id').all()).results);
    if (path === '/api/items') {
        const kind = url.searchParams.get('kind') || 'bookmark';
        if (!['bookmark', 'trash'].includes(kind))
            return error('列表类型无效');
        const after = url.searchParams.get('after') || '';
        const { results } = await env.DB.prepare(`SELECT r.id,r.payload,
      CASE WHEN a.tweet_id IS NULL THEN CAST(json_extract(r.payload,'$.category_id') AS TEXT) ELSE a.category_id END AS category_id
      FROM records r LEFT JOIN assignments a ON a.tweet_id=r.id WHERE r.kind=? AND r.id>? ORDER BY r.id LIMIT 100`).bind(kind, after).all();
        return json(results.map(r => ({ ...JSON.parse(r.payload), id: r.id, category_id: r.category_id })));
    }
    if (path.startsWith('/media/')) {
        const name = path.slice(7);
        if (!imageName.test(name))
            return error('图片不存在', 404);
        const obj = await env.BUCKET.get(name);
        return obj ? new Response(obj.body, { headers: { ...headers, 'Content-Type': imageType[name.split('.').pop()] } }) : error('图片不存在', 404);
    }
    const name = { '/': 'index.html', '/app.js': 'app.js', '/style.css': 'style.css' }[path];
    if (!name)
        return error('页面不存在', 404);
    return new Response(assets[name], { headers: { ...headers, 'Content-Type': ({ 'index.html': 'text/html', 'app.js': 'text/javascript', 'style.css': 'text/css' })[name] + '; charset=utf-8',
            'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' https://pbs.twimg.com; object-src 'none'; base-uri 'none'; form-action 'self'" } });
}
export default { async fetch(request, env) {
        try {
            return await route(request, env);
        }
        catch (err) {
            return err instanceof SyntaxError ? error('数据格式无效') : error('读取或保存失败，请重试', 500);
        }
    } };
