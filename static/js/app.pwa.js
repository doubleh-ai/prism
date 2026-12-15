(function () {
  'use strict';

  var isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  var standaloneMode = window.matchMedia('(display-mode: standalone)');
  var installPrompt = null;
  var installed = false;
  // A restricted browsing context can expose the property but deny access.
  var workerContainer = null;
  try { workerContainer = navigator.serviceWorker; } catch (_) {}
  var registrationPromise = null;
  var publicKeyPromise = null;
  var preparingSubscription = null;
  var preparedSubscription = null;
  var preparationFailed = false;
  var webPushStatus = null;
  var localDevice = null;
  var statusRevision = 0;

  function isStandalone() {
    return navigator.standalone === true || standaloneMode.matches;
  }

  function pushAvailable() {
    return !!(window.isSecureContext && workerContainer && window.PushManager &&
      window.Notification && (!isIOS || isStandalone()));
  }

  function changed() {
    window.dispatchEvent(new Event('prism:pwa-change'));
  }

  function register() {
    if (!workerContainer || typeof workerContainer.register !== 'function') return Promise.reject(new Error('service_worker_unavailable'));
    if (!registrationPromise) {
      registrationPromise = Promise.resolve().then(function () {
        return workerContainer.register('/static/sw.js', { scope: '/', updateViaCache: 'none' });
      })
        .catch(function (error) {
          registrationPromise = null;
          throw error;
        });
    }
    return registrationPromise;
  }

  async function activeRegistration() {
    var registration = await register();
    if (registration.active) return registration;
    var timeout;
    try {
      return await Promise.race([
        workerContainer.ready,
        new Promise(function (_, reject) {
          timeout = setTimeout(function () { reject(new Error('service_worker_inactive')); }, 8000);
        })
      ]);
    } finally {
      clearTimeout(timeout);
    }
  }

  function deviceLabel() {
    var ua = navigator.userAgent;
    var os = isIOS ? (/iPhone/.test(ua) ? 'iPhone' : 'iPad') :
      /Android/.test(ua) ? 'Android' : /Windows/.test(ua) ? 'Windows' :
      /Macintosh/.test(ua) ? 'Mac' : /Linux/.test(ua) ? 'Linux' : '本机';
    var browser = /Edg(?:A|iOS)?\//.test(ua) ? 'Edge' : /Firefox\/|FxiOS\//.test(ua) ? 'Firefox' :
      /Chrome\/|CriOS\//.test(ua) ? 'Chrome' : /Safari\//.test(ua) ? 'Safari' : '浏览器';
    return os + ' · ' + (isStandalone() ? 'Prism' : browser);
  }

  async function request(path, method, body) {
    var options = { method: method || 'GET', credentials: 'same-origin', cache: 'no-store' };
    options.headers = { 'X-Requested-With': 'XMLHttpRequest' };
    if (method && method !== 'GET') {
      var badge = document.getElementById('futuresUserBadge');
      var owner = (window.App && window.App.user) || (badge && badge.textContent.trim());
      if (owner) options.headers['X-Prism-Account'] = owner;
    }
    if (body !== undefined) {
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(body);
    }
    var url = '/api/web-push/' + path;
    var response = await (window.App && window.App.api ? window.App.api(url, options) : fetch(url, options));
    var data = await response.json().catch(function () { return {}; });
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'web_push_api_error');
    return data;
  }

  function applicationServerKey() {
    if (!publicKeyPromise) {
      publicKeyPromise = request('vapid-public-key').then(function (data) {
        var bytes = atob(data.public_key.replace(/-/g, '+').replace(/_/g, '/'));
        return Uint8Array.from(bytes, function (ch) { return ch.charCodeAt(0); });
      }).catch(function (error) {
        publicKeyPromise = null;
        throw error;
      });
    }
    return publicKeyPromise;
  }

  function prepareSubscription() {
    if (!pushAvailable() || preparedSubscription) return Promise.resolve(!!preparedSubscription);
    if (!preparingSubscription) {
      preparationFailed = false;
      preparingSubscription = Promise.all([activeRegistration(), applicationServerKey()])
        .then(async function ([registration, key]) {
          preparedSubscription = {
            registration: registration,
            key: key,
            subscription: await registration.pushManager.getSubscription()
          };
          return true;
        })
        .catch(function () {
          preparationFailed = true;
          return false;
        })
        .finally(function () {
          preparingSubscription = null;
          changed();
        });
    }
    return preparingSubscription;
  }

  async function getEndpointId(subscription) {
    var bytes = new TextEncoder().encode(subscription.endpoint);
    var digest = await crypto.subtle.digest('SHA-256', bytes);
    return Array.from(new Uint8Array(digest).slice(0, 12), function (value) {
      return value.toString(16).padStart(2, '0');
    }).join('');
  }

  async function setStatus(status) {
    var revision = ++statusRevision;
    var device = null;
    var subscription;
    if (pushAvailable()) {
      try {
        var registration = await register();
        subscription = await registration.pushManager.getSubscription();
        if (subscription) {
          var endpointId = await getEndpointId(subscription);
          device = status.subscriptions.find(function (sub) { return sub.endpoint_id === endpointId; }) || null;
        }
      } catch (error) {
        // Existing subscriptions can still be managed if the browser cannot read its own.
      }
    }
    if (revision === statusRevision) {
      webPushStatus = status;
      localDevice = device;
      if (preparedSubscription && subscription !== undefined) preparedSubscription.subscription = subscription;
      changed();
    }
  }

  async function refresh() {
    await setStatus(await request('status'));
  }

  async function updateDevice(id, preferences) {
    await request('preferences', 'PUT', Object.assign({ subscription_id: id }, preferences));
    await refresh();
  }

  async function toggleLocal() {
    if (!pushAvailable()) throw new Error('push_unavailable');
    if (localDevice && localDevice.enabled) {
      await updateDevice(localDevice.id, { enabled: false });
      return '已关闭本机推送';
    }
    var prepared = preparedSubscription;
    if (!prepared) throw new Error('service_worker_inactive');
    if (Notification.permission === 'denied') throw new Error('notification_permission_denied');
    var existing = prepared.subscription;
    var subscription = existing;
    if (!subscription || Notification.permission !== 'granted') {
      // The native permission prompt depends on the original click on Apple devices.
      try {
        subscription = await prepared.registration.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: prepared.key
        });
      } catch (error) {
        if (Notification.permission === 'denied' || error.name === 'NotAllowedError') {
          throw new Error('notification_permission_denied');
        }
        throw error;
      }
      prepared.subscription = subscription;
    }
    if (localDevice && existing && subscription.endpoint === existing.endpoint) {
      await updateDevice(localDevice.id, { enabled: true });
    } else {
      var data = subscription.toJSON();
      await request('subscribe', 'POST', { endpoint: data.endpoint, keys: data.keys, device_label: deviceLabel() });
      await refresh();
    }
    return '已开启本机推送';
  }

  async function unsubscribeLocal() {
    var registration = await register();
    var subscription = await registration.pushManager.getSubscription();
    if (subscription) await subscription.unsubscribe();
    if (preparedSubscription) preparedSubscription.subscription = null;
  }

  async function deleteDevice(id) {
    var isLocal = !!(localDevice && localDevice.id === id);
    await request('subscriptions/' + encodeURIComponent(id), 'DELETE');
    var message = '已移除设备';
    if (isLocal) {
      try {
        await unsubscribeLocal();
      } catch (error) {
        message = '已在账号中移除设备。浏览器订阅清理失败。';
      }
    }
    await refresh();
    return message;
  }

  async function testDevice(id) {
    var result = await request('test', 'POST', { subscription_id: id });
    var expired = /^expired_(404|410)$/.test(result.status);
    if (expired && localDevice && localDevice.id === id) {
      try { await unsubscribeLocal(); } catch (error) {}
    }
    await refresh();
    if (result.ok) return '测试通知已被推送服务接收，请查看设备通知。';
    if (expired) return '此设备的订阅已过期，已移除。请在该设备上重新开启推送。';
    return '测试通知发送失败，请稍后再试。';
  }

  async function install() {
    if (!installPrompt) return '';
    var prompt = installPrompt;
    installPrompt = null;
    try {
      await prompt.prompt();
      var choice = await prompt.userChoice;
      if (installed) return 'Prism 已安装，可从应用入口打开。';
      return choice.outcome === 'accepted' ? '已确认安装。完成后可从应用入口打开 Prism。' : '';
    } finally {
      changed();
    }
  }

  window.addEventListener('beforeinstallprompt', function (event) {
    event.preventDefault();
    installPrompt = event;
    changed();
  });
  window.addEventListener('appinstalled', function () {
    installPrompt = null;
    installed = true;
    changed();
  });
  if (standaloneMode.addEventListener) standaloneMode.addEventListener('change', changed);
  else if (standaloneMode.addListener) standaloneMode.addListener(changed);

  if (workerContainer) {
    workerContainer.addEventListener('message', function (event) {
      var data = event.data;
      if (!data || data.type !== 'PRISM_PUSH_NAVIGATE' || typeof data.url !== 'string' ||
          !data.url.startsWith('/') || data.url.startsWith('//') || /[\\\u0000-\u0020]/.test(data.url)) return;
      var url = new URL(data.url, window.location.origin);
      if (url.origin !== window.location.origin) return;
      if (window.App && window.App.navigateInternalUrl && window.App.navigateInternalUrl(url.href)) return;
      if (url.href !== window.location.href) window.location.assign(url.href);
    });
    register().catch(function () {});
  }

  window.PrismPWA = {
    register: register,
    state: function () {
      return {
        isIOS: isIOS,
        isStandalone: isStandalone(),
        isInstalled: installed || isStandalone(),
        canInstall: !!installPrompt,
        canPush: pushAvailable(),
        subscriptionReady: !!preparedSubscription,
        preparationFailed: preparationFailed,
        permission: window.Notification ? Notification.permission : 'unsupported',
        status: webPushStatus,
        localDevice: localDevice
      };
    },
    install: install,
    prepareSubscription: prepareSubscription,
    setStatus: setStatus,
    refresh: refresh,
    toggleLocal: toggleLocal,
    updateDevice: updateDevice,
    deleteDevice: deleteDevice,
    testDevice: testDevice
  };
}());
