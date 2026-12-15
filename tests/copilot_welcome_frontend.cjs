/* The shipped Agent welcome paths, with a DOM fixture that tracks node replacement. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function shippedUi() {
  const store = new Map();
  const context = {
    App: { msgs: [], hasFeature: () => true },
    document: {
      readyState: 'loading',
      documentElement: { dataset: {} },
      getElementById: id => store.get(id) || null,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener() {},
    },
    addEventListener() {},
  };
  context.window = context;
  vm.createContext(context);
  for (const script of ['agent-settings.js', 'copilot.shared.js', 'app.copilot.js', 'futures-copilot.js']) {
    vm.runInContext(fs.readFileSync('static/js/' + script, 'utf8'), context, { filename: script });
  }
  return { context, store };
}

function welcomeList() {
  const list = {
    mounts: 0,
    querySelector(selector) { return this.firstElementChild?.querySelector(selector); },
    querySelectorAll(selector) { return this.firstElementChild?.starters.querySelectorAll(selector) || []; },
    set innerHTML(markup) {
      this.mounts++;
      const label = { textContent: markup.match(/class="cp-welcome__ctx".*?<span>(.*?)<\/span>/)[1] };
      const starters = {
        writes: 0,
        querySelectorAll() { return this.buttons; },
        set innerHTML(value) {
          this.writes++;
          this.buttons = Array.from(value.matchAll(/data-(?:f?cp)-starter=/g), () => ({}));
        },
      };
      starters.innerHTML = markup;
      const welcome = {
        label,
        starters,
        dataset: {},
        classList: { contains: name => name === 'cp-welcome' },
        querySelector(selector) {
          return {
            '.cp-cross-module-card': this.card,
            '.cp-welcome__ctx span': label,
            '.cp-starter-list': starters,
            '.cp-welcome__err': this.error,
          }[selector];
        },
        insertAdjacentHTML(position, value) {
          assert.equal(position, 'beforeend');
          const message = { textContent: value.match(/<span>(.*?)<\/span>/)[1] };
          this.error = { querySelector: () => message, remove: () => { this.error = null; } };
        },
      };
      function cardFrom(value) {
        const pills = Array.from(value.matchAll(/class="cp-module-pill( is-current)?" data-agent-module="([^"]+)"/g),
          ([, active, module]) => {
            const attrs = new Map(active ? [['aria-current', 'true']] : []);
            let current = Boolean(active);
            return {
              dataset: { agentModule: module },
              classList: { contains: () => current, toggle: (name, on) => { current = on; } },
              getAttribute: name => attrs.get(name) ?? null,
              hasAttribute: name => attrs.has(name),
              setAttribute: (name, val) => attrs.set(name, val),
              removeAttribute: name => attrs.delete(name),
            };
          });
        return {
          querySelectorAll: () => pills,
          addEventListener() {},
          insertAdjacentHTML(position, html) {
            assert.equal(position, 'afterend');
            welcome.card = cardFrom(html);
          },
          remove() { if (welcome.card === this) welcome.card = null; },
        };
      }
      welcome.card = cardFrom(markup);
      this.firstElementChild = welcome;
    },
  };
  return list;
}

const { context, store } = shippedUi();
const app = context.App;
const market = welcomeList();
store.set('msgList', market);
app.showWelcome();
const welcome = market.firstElementChild;
const card = welcome.card;
const quotePill = card.querySelectorAll().find(pill => pill.dataset.agentModule === 'quote');
const lhbPill = card.querySelectorAll().find(pill => pill.dataset.agentModule === 'lhb');
const marketStarter = welcome.starters.buttons[0];
app.showWelcome();
assert.equal(welcome.starters.buttons[0], marketStarter, 'an identical context preserves starter buttons and handlers');
app._mode = 'lhb';
app._refreshCopilotContextBar();
assert.equal(market.firstElementChild, welcome);
assert.equal(welcome.card, card);
assert.equal(market.mounts, 1);
assert.equal(quotePill.classList.contains('is-current'), false);
assert.equal(quotePill.getAttribute('aria-current'), null);
assert.equal(lhbPill.classList.contains('is-current'), true);
assert.equal(lhbPill.getAttribute('aria-current'), 'true');
assert.match(welcome.label.textContent, /已感知视口 · 盘后龙虎榜/);
assert.notEqual(welcome.starters.buttons[0], marketStarter);
const input = { focus() {} };
store.set('input', input);
welcome.starters.buttons[0].onclick();
assert.match(input.value, /龙虎榜/);
app.hasFeature = key => key !== 'quant_screener';
app._refreshCopilotContextBar();
assert.equal(market.firstElementChild, welcome);
assert.notEqual(welcome.card, card, 'changed feature gates replace only the module card');
assert.equal(welcome.card.querySelectorAll().some(pill => pill.dataset.agentModule === 'screener'), false);
app._capabilityError = '能力清单暂时无法读取';
app.showWelcome();
const error = welcome.error;
app.showWelcome();
assert.equal(welcome.error, error);
app._capabilityError = '能力清单读取超时';
app.showWelcome();
assert.equal(welcome.error, error);
assert.equal(error.querySelector('span').textContent, '能力清单读取超时');
app._capabilityError = '';
app.showWelcome();
assert.equal(welcome.error, null);

const futures = welcomeList();
store.set('futuresCopilotMsgs', futures);
const futuresCopilot = context.PrismFuturesCopilot;
futuresCopilot.setContext({ symbol: 'RB', name: '螺纹钢', summary: '分位待读取' });
const futuresWelcome = futures.firstElementChild;
const futuresCard = futuresWelcome.card;
const futuresStarter = futuresWelcome.starters.buttons[0];
futuresCopilot.setContext({ symbol: 'RB', name: '螺纹钢', summary: '分位已同步' });
assert.equal(futures.firstElementChild, futuresWelcome);
assert.equal(futuresWelcome.card, futuresCard);
assert.equal(futuresWelcome.starters.buttons[0], futuresStarter);
assert.match(futuresWelcome.label.textContent, /螺纹钢 RB · 分位已同步/);
futuresCopilot.setContext({ symbol: 'CU', name: '铜' });
assert.equal(futures.firstElementChild, futuresWelcome);
assert.equal(futuresWelcome.card, futuresCard);
assert.notEqual(futuresWelcome.starters.buttons[0], futuresStarter);
assert.equal(futures.mounts, 1);
console.log('copilot welcome ok: equities and futures preserve mounted context');
