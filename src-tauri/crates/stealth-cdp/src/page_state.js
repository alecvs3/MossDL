// One look at the page: everything the solver decides on, in a single round trip. Runs in an isolated world, where
// the controls found here stay available to the press that follows (window.__controls).
((selectors, linkPattern) => {
  const seen = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const st = getComputedStyle(el), r = el.getBoundingClientRect();
    return st.display !== 'none' && st.visibility !== 'hidden' && parseFloat(st.opacity || '1') > 0.1 && r.width > 2 && r.height > 2;
  };
  // Turnstile itself can be out of sight, but one in a closed dialog has not started.
  const rendered = (el) => !!el && el.getClientRects().length > 0;
  const label = (el) => ((el.innerText || '').trim() || (typeof el.value === 'string' && el.value) || el.getAttribute('aria-label') || el.title || '')
    .replace(/[\u200b-\u200d\ufeff\xad]/g, '').replace(/\s+/g, ' ').trim().slice(0, 80);
  const first = (el) => ((el.innerText || '').trim().split('\n')[0] || label(el)).trim();
  const whole = (v) => (v && /^\d{1,5}$/.test(v.trim()) ? parseInt(v, 10) : 0);
  const out = { ready: document.readyState, title: document.title || '', url: location.href };

  const answers = [...document.querySelectorAll('[name="cf-turnstile-response"]')];
  const filled = answers.map((a) => (a.value || '').trim()).find((v) => v.length > 10);
  out.token = filled || null;
  const boxes = [...document.querySelectorAll('.cf-turnstile, iframe[src*="challenges.cloudflare.com"]')];
  out.widget = boxes.length ? boxes.some(rendered) : answers.some((a) => rendered(a.parentElement));
  const other = [...document.querySelectorAll('.g-recaptcha, .h-captcha, iframe[src*="recaptcha/api2/anchor"], iframe[src*="recaptcha/enterprise/anchor"], iframe[src*="hcaptcha.com"]')]
    .find((el) => seen(el) && (el.getAttribute('data-size') || '') !== 'invisible' && !/size=invisible/.test(el.getAttribute('src') || ''));
  const answered = [...document.querySelectorAll('[name="g-recaptcha-response"], [name="h-captcha-response"]')].some((el) => el.value);
  out.other_captcha = !other || answered ? null : /h-?captcha/.test(other.className + (other.getAttribute('src') || '')) ? 'hcaptcha' : 'recaptcha';

  // A countdown the visitor sees, or that a component declares.
  out.timer = null;
  const comp = document.querySelector('download-countdown');
  const clock = comp || [...document.querySelectorAll('[data-timer], [data-countdown], [data-wait], [data-seconds], #countdown, #timer, .countdown, .timer, #seconds, #dl_countdown, .seconds')].find(seen);
  if (clock) {
    const text = (clock.innerText || '').trim(), long = text.match(/^\D{0,40}?(?:(\d{1,2}):)?(\d{1,2}):(\d{2})\b/), number = text.match(/(\d{1,5})/);
    let s = long ? (+(long[1] || 0)) * 3600 + (+long[2]) * 60 + (+long[3]) : number ? +number[1] : 0, source = 'html_text';
    for (const a of s ? [] : [':countdown', 'countdown', 'data-timer', 'data-countdown', 'data-wait', 'data-seconds']) {
      if ((s = whole(clock.getAttribute(a)))) { source = comp ? 'vue_prop' : 'data_attribute'; break; }
    }
    if (s > 0) out.timer = { seconds: s, source };
  }

  const dl = document.querySelector('#download-link[href]');
  out.link = dl && /^https?:/.test(dl.href) && !/^\s*#/.test(dl.getAttribute('href')) ? dl.href : null;
  // A signed storage address that says "save this" is the file, whatever the button is called.
  if (!out.link) out.link = [...document.querySelectorAll('a[href*="response-content-disposition=attachment"]')].filter(seen).map((a) => a.href)[0] || null;
  if (!out.link && linkPattern) {
    const rx = new RegExp(linkPattern, 'i');
    const hit = [...document.querySelectorAll('a[href], video[src], source[src]')].map((a) => a.href || a.src).find((h) => typeof h === 'string' && rx.test(h));
    out.link = hit || null;
  }

  // "Come back later", written on the button itself.
  const later = document.querySelector('[data-wait-seconds]');
  out.site_wait = later ? whole(later.getAttribute('data-wait-seconds')) : 0;

  // The controls the provider named, best selector first, then what any visitor would press.
  window.__controls = [];
  out.controls = [];
  const add = (el, rank) => {
    if (window.__controls.includes(el) || window.__controls.length >= 12) return;
    if (el.getAttribute('aria-current')) return; // leads to where we are
    const text = label(el);
    if (/\b(?:premium|vip|sign ?up|register|log ?in|subscribe)\b/i.test(text)) return;
    window.__controls.push(el);
    out.controls.push({
      index: window.__controls.length - 1, rank, tag: el.tagName.toLowerCase(), id: el.id || '', text, visible: seen(el),
      disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true' || /(?:^|\s)disabled(?:\s|$)/.test(el.getAttribute('class') || ''),
      href: typeof el.href === 'string' ? el.getAttribute('href') || '' : '',
    });
  };
  if (selectors) {
    let parts = selectors.split(',').map((s) => s.trim()).filter(Boolean);
    try { parts.forEach((p) => document.querySelector(p)); } catch (_) { parts = [selectors]; }
    parts.forEach((p, i) => { try { document.querySelectorAll(p).forEach((el) => add(el, i)); } catch (_) {} });
    // What sends an answered check is in the check's own form, whatever it is called.
    const form = filled && answers.map((a) => a.closest('form')).find(Boolean);
    if (form) form.querySelectorAll('button, input[type=submit], a.btn, a[onclick*="submit"]').forEach((el) => add(el, 40));
    for (const el of document.querySelectorAll('button, input[type=submit], input[type=button], a[role=button], a.btn, a[class*="btn"], a[class*="button"]')) {
      if (!el.closest('nav, header, footer, aside') && /^(?:(?:free|slow|start|create|get|direct|regular)\s+)?(?:download|link)\b(?:\s+(?:now|file|here|link|\/\s*view\s+now))?$|^(?:click|tap|press)\s+(?:here\s+)?to\s+download\b|^(?:continue|proceed|start)\b/i.test(first(el))) add(el, 50);
    }
  }
  // The page is still making the link.
  out.busy = [...document.querySelectorAll('a, button, #download-link')].some((el) => seen(el) && /^(?:generating|preparing|creating|processing|loading|please wait)\b/i.test(label(el)));
  const body = document.body ? document.body.innerText || '' : '';
  out.text = body.slice(0, 6000);
  out.sig = [out.url, document.querySelectorAll('a[href], button, input, form').length, body.length >> 5, out.controls.map((c) => c.text + +c.visible + +c.disabled).join()].join('|');
  return out;
})
