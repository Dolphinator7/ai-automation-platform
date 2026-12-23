const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const typescript = require('typescript');

test('fetch adds session credentials only for the configured API origin', async () => {
  const source = fs.readFileSync(path.join(__dirname, '..', 'lib', 'api.ts'), 'utf8');
  const code = typescript.transpileModule(source, {
    compilerOptions: {
      module: typescript.ModuleKind.CommonJS,
      target: typescript.ScriptTarget.ES2022,
    },
  }).outputText;
  const calls = [];
  const window = {
    location: { href: 'https://console.example/' },
    localStorage: { getItem: () => 'test-organisation' },
    fetch: (input, init) => {
      calls.push({ input, init });
      return Promise.resolve({ ok: true });
    },
  };
  const context = {
    window,
    document: { cookie: 'atlas_csrf=test-csrf' },
    process: {
      env: {
        NEXT_PUBLIC_API_BASE_URL: 'https://api.example.com',
        NEXT_PUBLIC_AUTH_MODE: 'production',
      },
    },
    URL,
    Headers,
    Request: class Request {},
    exports: {},
  };
  vm.runInNewContext(code, context, { filename: 'lib/api.ts' });

  const hostileInit = { method: 'POST' };
  await window.fetch('https://api.example.com.attacker.invalid/collect', hostileInit);
  assert.strictEqual(calls[0].init, hostileInit);

  await window.fetch('https://api.example.com/api/v1/workflows', { method: 'POST' });
  const headers = new Headers(calls[1].init.headers);
  assert.equal(calls[1].init.credentials, 'include');
  assert.equal(headers.get('X-CSRF-Token'), 'test-csrf');
  assert.equal(headers.get('X-Organisation-ID'), 'test-organisation');
});

test('fetch strips legacy identity headers outside development and test', async () => {
  const source = fs.readFileSync(path.join(__dirname, '..', 'lib', 'api.ts'), 'utf8');
  const code = typescript.transpileModule(source, {
    compilerOptions: {
      module: typescript.ModuleKind.CommonJS,
      target: typescript.ScriptTarget.ES2022,
    },
  }).outputText;
  const calls = [];
  const window = {
    location: { href: 'https://console.example/' },
    localStorage: { getItem: () => 'test-organisation' },
    fetch: (input, init) => {
      calls.push({ input, init });
      return Promise.resolve({ ok: true });
    },
  };
  const context = {
    window,
    document: { cookie: 'atlas_csrf=test-csrf' },
    process: { env: { NEXT_PUBLIC_API_BASE_URL: 'https://api.example.com', NEXT_PUBLIC_AUTH_MODE: 'staging' } },
    URL,
    Headers,
    Request: class Request {},
    exports: {},
  };
  vm.runInNewContext(code, context, { filename: 'lib/api.ts' });

  await window.fetch('https://api.example.com/api/v1/approvals', {
    headers: { 'X-Tenant-ID': 'legacy-tenant', 'X-Actor-ID': 'legacy-actor' },
  });
  const headers = new Headers(calls[0].init.headers);
  assert.equal(headers.has('X-Tenant-ID'), false);
  assert.equal(headers.has('X-Actor-ID'), false);
  assert.equal(headers.get('X-Organisation-ID'), 'test-organisation');
  assert.equal(calls[0].init.credentials, 'include');
});
