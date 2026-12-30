// Make one control ready to be pressed and say where. Advert networks lay an empty box over download buttons, whose
// press opens an advert: such boxes are switched off. Anything else on top means that a real press would miss.
((index, id, text) => {
  const el = (window.__controls || [])[index];
  if (!el || !el.isConnected) return { gone: true };
  el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
  if (el.target === '_blank') el.target = '_self';
  const r = el.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
  let advert = '', covered = '';
  for (const hit of document.elementsFromPoint(x, y)) {
    if (hit === el || el.contains(hit) || hit.contains(el) || (el.id && hit.closest && hit.closest('label[for="' + CSS.escape(el.id) + '"]'))) break;
    const s = getComputedStyle(hit), box = hit.getBoundingClientRect();
    const plain = !hit.children.length && !(hit.textContent || '').trim() && !/^(?:html|body|iframe|img|canvas|video|button|input|label|svg)$/i.test(hit.tagName);
    const elsewhere = x < box.left || x > box.right || y < box.top || y > box.bottom; // drawn by a closed shadow root
    const onTop = /fixed|absolute/.test(s.position) && parseInt(s.zIndex) >= 1000000;
    if ((plain && (elsewhere || onTop)) || (onTop && !hit.querySelector('button, form, input, download-countdown'))) {
      advert = advert || hit.outerHTML.slice(0, 120);
      hit.style.setProperty('display', 'none', 'important');
    } else covered = covered || hit.outerHTML.slice(0, 120);
  }
  return { x: r.x, y: r.y, width: r.width, height: r.height, advert, covered };
})
