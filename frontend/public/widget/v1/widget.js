/*!
 * Sanad website widget loader v1. Install before </body>:
 *   <script src="https://YOUR-SANAD-HOST/widget/v1/widget.js" data-widget-id="w_..." defer></script>
 * Optional: data-color="#0e7490" data-position="right|left" data-lang="en|ar".
 * The widget ID is public; this file never contains or receives a secret.
 *
 * Optional identified visitors (EXT-09.C, enabled per widget in the dashboard): your server signs a
 * short-lived assertion for the logged-in customer with your verification issuer secret, and the page
 * provides it before or after this script loads:
 *   window.SanadIdentity = "eyJ...";                       // or
 *   window.SanadIdentity = function () { return fetch('/sanad/identity').then(function (r) { return r.text(); }); };
 * Put it on every page where the customer is logged in, and call SanadWidget.signOut() when the customer logs out:
 * the next person on the same device must not find the chat. Never put the issuer secret in the page.
 *
 * Visitors keep their conversation from page to page in the same browser tab, for a day at most (EXT-09.D). The
 * conversation stays inside the iframe, where this page cannot read it; this page's sessionStorage holds only the
 * flags open, waiting (for the support team), unread and forget.
 */
(function () {
  'use strict';
  var script = document.currentScript;
  if (!script || window.SanadWidget) return; // duplicate installs are ignored
  var widgetId = script.getAttribute('data-widget-id') || '';
  if (!/^w_[A-Za-z0-9_-]{2,80}$/.test(widgetId)) {
    if (window.console) console.warn('[Sanad] missing or invalid data-widget-id');
    return;
  }
  var origin;
  try { origin = new URL(script.src, location.href).origin; } catch (e) { return; }
  var lang = script.getAttribute('data-lang') === 'ar' ? 'ar' : 'en';
  var color = /^#[0-9a-fA-F]{6}$/.test(script.getAttribute('data-color') || '') ? script.getAttribute('data-color') : '#0e7490';
  var side = script.getAttribute('data-position') === 'left' ? 'left' : 'right';
  var labels = lang === 'ar'
    ? { open: 'افتح محادثة الدعم', unread: 'افتح محادثة الدعم، لديك رد جديد', close: 'أغلق محادثة الدعم', title: 'مساعد الدعم' }
    : { open: 'Open support chat', unread: 'Open support chat, you have a new reply', close: 'Close support chat', title: 'Support assistant' };

  var store = 'sanad:' + widgetId;
  var flags = {};
  function recall() {
    try { flags = JSON.parse(sessionStorage.getItem(store)); } catch (e) { flags = null; /* blocked or damaged */ }
    if (!flags || typeof flags !== 'object') flags = {};
  }
  function remember(name, on) {
    if (!flags[name] === !on) return; // so a visitor who never opens the bubble has nothing stored
    if (on) flags[name] = 1; else delete flags[name];
    try { sessionStorage.setItem(store, JSON.stringify(flags)); } catch (e) { /* blocked: this page only */ }
  }

  var host = document.createElement('div');
  host.setAttribute('data-sanad-widget', '');
  // Shadow root isolates the launcher from the host page's CSS. It is not a security boundary:
  // nothing secret lives in the host page; the chat runs in the cross-origin iframe.
  var shadow = host.attachShadow({ mode: 'open' });
  var style = document.createElement('style');
  style.textContent =
    ':host{all:initial}' +
    '.launcher{position:fixed;bottom:20px;z-index:2147483000;width:56px;height:56px;border:0;border-radius:50%;cursor:pointer;' +
    'display:grid;place-items:center;color:#fff;box-shadow:0 10px 30px -8px rgba(15,23,42,.45);transition:transform .15s}' +
    '.launcher:hover{transform:scale(1.05)}.launcher:focus-visible{outline:3px solid #fff;outline-offset:2px;box-shadow:0 0 0 6px rgba(15,23,42,.6)}' +
    '.launcher svg{width:26px;height:26px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}' +
    '.unread .launcher::after{content:"";position:absolute;top:0;right:0;width:14px;height:14px;border:2px solid #fff;border-radius:50%;background:#dc2626}' +
    '.frame{position:fixed;bottom:88px;z-index:2147483000;width:min(380px,calc(100vw - 32px));height:min(560px,calc(100vh - 112px));' +
    'border:0;border-radius:16px;background:#fff;box-shadow:0 24px 60px -12px rgba(15,23,42,.45);color-scheme:light}' +
    '.frame[hidden]{display:none}' +
    '.side-right .launcher{right:20px}.side-left .launcher{left:20px}.side-right .frame{right:16px}.side-left .frame{left:16px}' +
    '@media (max-width:480px){.side-right .frame,.side-left .frame{inset:0;width:100vw;height:100dvh;border-radius:0}.open .launcher{display:none}}' +
    '@media (prefers-reduced-motion:reduce){.launcher{transition:none}}';
  var wrap = document.createElement('div');
  var button = document.createElement('button');
  button.type = 'button';
  button.className = 'launcher';
  button.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5h16v11H9l-5 4z"/></svg>';
  var frame, loaded, ready, isOpen;
  function newFrame() {
    if (frame) frame.remove();
    frame = document.createElement('iframe');
    frame.className = 'frame';
    frame.title = labels.title;
    frame.hidden = true;
    frame.setAttribute('sandbox', 'allow-scripts allow-same-origin allow-forms');
    frame.setAttribute('referrerpolicy', 'no-referrer');
    frame.setAttribute('allow', '');
    wrap.insertBefore(frame, button);
    loaded = ready = isOpen = false;
  }

  function place() {
    button.style.background = color;
    wrap.className = 'side-' + side + (isOpen ? ' open' : flags.unread ? ' unread' : '');
    button.setAttribute('aria-expanded', String(isOpen));
    button.setAttribute('aria-label', isOpen ? labels.close : flags.unread ? labels.unread : labels.open);
  }

  var JWS = /^[A-Za-z0-9_-]{2,1024}\.[A-Za-z0-9_-]{2,2048}\.[A-Za-z0-9_-]{2,1024}$/;
  function sendIdentity() {
    // Asked by the iframe only when the widget is configured for identified visitors.
    var provider = window.SanadIdentity;
    function answer(value) {
      value = typeof value === 'string' ? value.trim() : '';
      send(JWS.test(value) ? { type: 'SANAD_IDENTITY', v: 1, assertion: value } : { type: 'SANAD_NO_IDENTITY', v: 1 });
    }
    new Promise(function (resolve) { resolve(typeof provider === 'function' ? provider() : provider); })
      .then(answer, function () { answer(''); });  // no identity: the visitor stays anonymous
  }

  function send(message) {
    if (ready && frame.contentWindow) frame.contentWindow.postMessage(message, origin);
  }
  // auto: a page change, not a click, opens ('open') or only loads ('waiting') the chat.
  function load(auto) {
    if (loaded) return;
    loaded = true;
    frame.src = origin + '/embed.html?widget=' + encodeURIComponent(widgetId) + '&lang=' + lang + (auto ? '&auto=' + auto : '');
  }
  function setOpen(open, auto) {
    if (open) load(auto);
    frame.hidden = !open;
    isOpen = open;
    remember('open', open);
    if (open) remember('unread', false);
    place();
    if (auto) return; // leave the focus where the new page put it
    if (open) { try { frame.focus(); } catch (e) { /* ignore */ } } else { button.focus(); }
  }

  window.addEventListener('message', function (event) {
    // Accept only our own iframe, from the exact embed origin, with a known message shape.
    if (event.source !== frame.contentWindow || event.origin !== origin) return;
    var data = event.data;
    if (!data || typeof data !== 'object' || data.v !== 1) return;
    if (data.type === 'SANAD_READY' && !ready) {
      ready = true;
      if (flags.forget) send({ type: 'SANAD_SIGN_OUT', v: 1 }); // signed out on an earlier page: before the chat can reopen
      send({ type: 'SANAD_INIT', v: 1 });
    } else if (data.type === 'SANAD_IDENTITY_REQUEST' && ready) {
      sendIdentity();
    } else if (data.type === 'SANAD_CLOSE') {
      setOpen(false);
    } else if (data.type === 'SANAD_THEME') {
      if (/^#[0-9a-fA-F]{6}$/.test(data.primary_color)) color = data.primary_color;
      if (data.position === 'left' || data.position === 'right') side = data.position;
      place();
    } else if (data.type === 'SANAD_STATE') {
      remember('waiting', data.waiting === true);
    } else if (data.type === 'SANAD_UNREAD' && !isOpen) {
      remember('unread', true);
      place();
    } else if (data.type === 'SANAD_SIGNED_OUT') {
      remember('forget', false);
    }
  });
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape' && !frame.hidden) setOpen(false);
  });
  button.addEventListener('click', function () { setOpen(frame.hidden); });

  wrap.appendChild(button);
  shadow.appendChild(style);
  shadow.appendChild(wrap);
  (document.body || document.documentElement).appendChild(host);

  // On every page: reopen the chat the visitor left open (not on a phone, where it would cover the new page), or keep
  // listening quietly for the support team's reply.
  function begin() {
    recall();
    newFrame();
    place();
    if (flags.open && !(window.matchMedia && matchMedia('(max-width:480px)').matches)) setOpen(true, 'open');
    else {
      remember('open', false);
      if (flags.waiting) load('waiting');
    }
  }
  begin();
  window.addEventListener('pageshow', function (event) {
    // The Back button can restore this page as it was left. The chat may have moved on since, or its customer may have
    // signed out, so what the bubble was showing is dropped and it starts again as on any page.
    if (event.persisted && host.isConnected) begin();
  });

  window.SanadWidget = Object.freeze({
    open: function () { setOpen(true); },
    close: function () { if (!frame.hidden) setOpen(false); },
    signOut: function () {
      try { delete window.SanadIdentity; } catch (e) { window.SanadIdentity = undefined; }
      flags = {};
      remember('forget', true); // the page often navigates away before the chat hears this; the next page repeats it
      place();
      send({ type: 'SANAD_SIGN_OUT', v: 1 });
    },
    destroy: function () { host.remove(); try { delete window.SanadWidget; } catch (e) { window.SanadWidget = undefined; } }
  });
})();
