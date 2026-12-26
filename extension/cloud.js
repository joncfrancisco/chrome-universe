// Optional: copies the snapshot to your own private S3 bucket, so your other computer can read it.
// Off until a bucket and key are entered in the popup. Talks only to that bucket, never to the game.
(() => {
  const OBJECT = 'prun-snapshot.json';
  const bytes = x => new TextEncoder().encode(x);
  const hex = buffer => [...new Uint8Array(buffer)].map(x => x.toString(16).padStart(2, '0')).join('');
  const sha256 = async text => hex(await crypto.subtle.digest('SHA-256', bytes(text)));
  async function hmac(key, text) {
    const k = await crypto.subtle.importKey('raw', key, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
    return crypto.subtle.sign('HMAC', k, bytes(text));
  }

  // AWS Signature Version 4, for one object with no query string.
  async function sign({ bucket, region, keyId, secret }, method, body, now = new Date()) {
    const host = `${bucket}.s3.${region}.amazonaws.com`;
    const time = now.toISOString().replace(/[-:]|\.\d+/g, '');
    const scope = `${time.slice(0, 8)}/${region}/s3/aws4_request`;
    const hash = await sha256(body);
    const names = 'host;x-amz-content-sha256;x-amz-date';
    const request = `${method}\n/${OBJECT}\n\nhost:${host}\nx-amz-content-sha256:${hash}\nx-amz-date:${time}\n\n${names}\n${hash}`;
    let key = bytes('AWS4' + secret);
    for (const part of scope.split('/')) key = await hmac(key, part);
    const signature = hex(await hmac(key, `AWS4-HMAC-SHA256\n${time}\n${scope}\n${await sha256(request)}`));
    return {
      url: `https://${host}/${OBJECT}`,
      headers: {
        'x-amz-content-sha256': hash,
        'x-amz-date': time,
        Authorization: `AWS4-HMAC-SHA256 Credential=${keyId}/${scope}, SignedHeaders=${names}, Signature=${signature}`,
      },
    };
  }

  async function send(settings, method, body = '') {
    const { url, headers } = await sign(settings, method, body);
    const response = await fetch(url, { method, headers, body: method === 'PUT' ? body : undefined, cache: 'no-store' });
    const text = await response.text();
    if (response.ok) return text;
    throw Object.assign(new Error(text.match(/<Code>(\w+)</)?.[1] ?? `HTTP ${response.status}`), { refused: response.status < 500 });
  }

  // Result goes to storage as `cloudLog`: { at, updatedAt, error, retry }.
  async function upload({ late = false } = {}) {
    const { cloud, snapshot: saved } = await chrome.storage.local.get(['cloud', 'snapshot']);
    if (!cloud || !Object.keys(saved?.sites ?? {}).length) return;
    const { replaceStores, ...snapshot } = saved;
    const log = { at: Date.now(), updatedAt: snapshot.updatedAt, error: null, retry: false };
    try {
      // A late retry must not replace newer data the other computer saved in the meantime.
      const there = late ? JSON.parse(await send(cloud, 'GET').catch(e => (e.refused ? '{}' : Promise.reject(e)))) : {};
      if (!(there.updatedAt > snapshot.updatedAt)) {
        await send(cloud, 'PUT', JSON.stringify({ ...snapshot, exportedAt: Date.now() }));
      }
    } catch (e) {
      log.error = String(e.message ?? e);
      log.retry = !e.refused;
    }
    await chrome.storage.local.set({ cloudLog: log });
  }

  globalThis.PrunCloud = { sign, upload };
})();
