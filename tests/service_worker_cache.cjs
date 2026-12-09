const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

test('activation removes only obsolete Prism caches', async () => {
  const handlers = {};
  const names = new Set(['prism-workbench-v0', 'prism-shell-v0', 'prism-v0', 'other-product-cache']);
  let installed;
  global.self = {
    addEventListener: (name, callback) => { handlers[name] = callback; },
    skipWaiting() {},
    clients: { claim() {} },
  };
  global.caches = {
    async open(name) {
      installed = name;
      names.add(name);
      return { async addAll() {} };
    },
    async keys() { return [...names]; },
    async delete(name) { return names.delete(name); },
  };
  require('../static/sw.js');
  function dispatch(name) {
    let pending;
    handlers[name]({ waitUntil(promise) { pending = promise; } });
    return pending;
  }
  await dispatch('install');
  await dispatch('activate');
  assert.deepEqual(names, new Set(['other-product-cache', installed]));
});

function notificationWorker(windows = []) {
  const handlers = {};
  const shown = [];
  const opened = [];
  const source = fs.readFileSync(require.resolve('../static/sw.js'), 'utf8');
  vm.runInNewContext(source, {
    URL,
    self: {
      location: { origin: 'https://example.com' },
      addEventListener(name, handle) { handlers[name] = handle; },
      registration: { async showNotification(title, options) { shown.push({ title, ...options }); } },
      clients: {
        async matchAll(options) {
          assert.equal(options.type, 'window');
          assert.equal(options.includeUncontrolled, true);
          return windows;
        },
        async openWindow(url) { opened.push(url); },
      },
    },
  });
  function dispatch(name, event) {
    let pending;
    handlers[name]({ ...event, waitUntil(promise) { pending = promise; } });
    return pending;
  }
  return { dispatch, shown, opened };
}

test('push displays the encrypted message fields and a safe navigation target', async () => {
  const { dispatch, shown } = notificationWorker();
  const url = '/prism?mode=radar';
  await dispatch('push', { data: { json: () => ({ title: '雷达', subtitle: 'T0', body: '消息', tag: 'test', url }) } });
  assert.equal(shown[0].title, '雷达');
  assert.equal(shown[0].body, 'T0\n消息');
  assert.equal(shown[0].tag, 'test');
  assert.equal(shown[0].icon, '/static/icons/pwa-192.png');
  assert.equal(shown[0].data.url, url);
  await dispatch('push', { data: { json() { throw new SyntaxError(); } } });
  assert.equal(shown[1].title, 'Prism');
  assert.equal(shown[1].data.url, '/prism');
});

test('notification click focuses a workbench and posts relative navigation', async () => {
  let closed = false;
  let focused = false;
  let message;
  const { dispatch, opened } = notificationWorker([{
    url: 'https://example.com/futures',
    postMessage(value) { message = value; },
    async focus() { focused = true; return this; },
  }]);
  await dispatch('notificationclick', {
    notification: { data: { url: '/prism?mode=intel' }, close() { closed = true; } },
  });
  assert.equal(closed, true);
  assert.equal(focused, true);
  assert.deepEqual({ ...message }, { type: 'PRISM_PUSH_NAVIGATE', url: '/prism?mode=intel' });
  assert.deepEqual(opened, []);
});

test('notification click opens a safe workbench when no client is available', async () => {
  const { dispatch, opened } = notificationWorker();
  for (const url of ['/futures', 'https://example.net/', '//example.net/', '/\\example.net/', '/..//example.net/']) {
    await dispatch('notificationclick', { notification: { data: { url }, close() {} } });
  }
  assert.deepEqual(opened, ['/futures', '/prism', '/prism', '/prism', '/prism']);
});
