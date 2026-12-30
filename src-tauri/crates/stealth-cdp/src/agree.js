// Tick "I agree to the terms" when a switched-off button waits for it. Ports _AGREEMENT_CHECKBOX_JS.
(() => {
  const agree = /\b(?:accept|agree|i\s+have\s+read|license|eula|terms|confirm|acknowledge)\b/i;
  const avoid = /\b(?:captcha|robot|human|newsletter|subscribe|marketing|promotional|offers|remember\s+me)\b/i;
  const held = [...document.querySelectorAll('button, input[type=submit], input[type=button]')].some((b) => b.disabled || b.getAttribute('aria-disabled') === 'true');
  if (!held) return null;
  for (const box of document.querySelectorAll('input[type=checkbox]')) {
    if (box.checked || box.disabled || box.getBoundingClientRect().width < 1) continue;
    const text = ((box.closest('label') || (box.id && document.querySelector('label[for="' + CSS.escape(box.id) + '"]')) || box.parentElement).innerText || '').replace(/\s+/g, ' ').trim();
    if (agree.test(text) && !avoid.test(text)) { box.click(); return text.slice(0, 80); }
  }
  return null;
})()
