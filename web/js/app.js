// Page start: load the vehicle profile, find out whether the helper is there, and run the
// two views. With no helper (the page opened as plain files) only replay is active.
import { loadVehicle } from './vehicle.js';
import { LiveView } from './live.js';
import { ReplayView } from './replay.js';
import { $, setChip, setText } from './ui.js';

/** The link to the helper: status and commands over HTTP, samples over server-sent events. */
class Helper {
  constructor() {
    this.present = false;
    this.handlers = {};
  }

  async probe() {
    try {
      const res = await fetch('api/status', { cache: 'no-store' });
      const body = res.ok ? await res.json() : null;
      this.present = !!(body && body.status);
      this.first = body;
    } catch (e) {
      this.present = false;
    }
    return this.present;
  }

  on(event, fn) {
    (this.handlers[event] = this.handlers[event] || []).push(fn);
  }

  _emit(event, data) {
    for (const fn of this.handlers[event] || []) fn(data);
  }

  listen() {
    const es = new EventSource('api/events');
    for (const name of ['status', 'samples', 'download', 'files', 'ack', 'recording', 'pad', 'radio']) {
      es.addEventListener(name, (e) => this._emit(name, JSON.parse(e.data)));
    }
    // "ended": the helper closes the stream of a page that fell behind. The close that follows is expected, not a
    // helper that stopped. A stream can also close with no "ended" (the page stopped reading and a write timed out):
    // the page shows "reconnecting" at once, then says the helper stopped only if it does not answer and the stream
    // has not come back meanwhile. The browser reconnects by itself either way.
    let ended = false;
    es.addEventListener('ended', (e) => {
      ended = true;
      this._emit('reconnecting', JSON.parse(e.data));
    });
    es.onerror = async () => {
      if (ended) {
        ended = false;
        return;
      }
      this._emit('reconnecting', { message: 'The event stream closed. Reconnecting.' });
      let up = false;
      try {
        up = (await fetch('api/status', { cache: 'no-store' })).ok;
      } catch (e) {
        up = false;
      }
      if (!up && es.readyState !== EventSource.OPEN) this._emit('lost');
    };
  }

  async get(path) {
    const res = await fetch(path.replace(/^\//, ''), { cache: 'no-store' });
    if (!res.ok) throw new Error(String(res.status));
    return res.json();
  }

  async post(path, body) {
    try {
      const res = await fetch(path.replace(/^\//, ''), {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Ares': '1' }, body: JSON.stringify(body || {}),
      });
      return await res.json();
    } catch (e) {
      return { ok: false, message: 'The helper did not answer.' };
    }
  }
}

async function main() {
  const helper = new Helper();
  const [vehicle] = await Promise.all([loadVehicle(), helper.probe()]);
  setText($('vehicle-name'), `${vehicle.name} · ${vehicle.profile.board}`);

  const views = {};
  let current = null;
  const show = (name) => {
    if (!views[name]) name = 'replay';
    current = name;
    for (const key of ['live', 'replay']) {
      $('view-' + key).hidden = key !== name;
      $('tab-' + key).setAttribute('aria-selected', String(key === name));
    }
    if (location.hash !== '#' + name) history.replaceState(null, '', '#' + name);
  };

  views.replay = new ReplayView(vehicle, helper);
  views.live = new LiveView(vehicle, helper, (name) => {
    show('replay');
    views.replay.refreshSaved();
    views.replay.openSaved(name);
  });
  if (helper.present) {
    helper.listen();
  } else {
    setChip($('link-chip'), 'off', 'No helper: replay only');
  }
  for (const key of ['live', 'replay']) $('tab-' + key).addEventListener('click', () => show(key));
  window.addEventListener('hashchange', () => show(location.hash.slice(1)));
  const wanted = location.hash.slice(1);
  show(wanted === 'live' || wanted === 'replay' ? wanted : helper.present ? 'live' : 'replay');

  const loop = (now) => {
    views[current].frame(now);
    requestAnimationFrame(loop);
  };
  requestAnimationFrame(loop);
  window.ares = views; // for the browser console
}

main().catch((e) => {
  const box = document.createElement('div');
  box.className = 'card notice';
  box.textContent = 'The page could not start: ' + e.message;
  document.querySelector('main').prepend(box);
});
