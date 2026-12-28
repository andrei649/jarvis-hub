'use strict';
const words = {
  en: { hint: 'Paste a text here', count: (w, c, l) => `${w} words, ${c} letters, ${l} lines`, chats: n => `Chats used today: ${n}`, open: 'Open Appearance' },
  ro: { hint: 'Lipiți un text aici', count: (w, c, l) => `${w} cuvinte, ${c} litere, ${l} rânduri`, chats: n => `Conversații folosite azi: ${n}`, open: 'Deschide Aspect' },
};
let lang = 'en', chats = null;
const text = nerva.element('textarea', { rows: 8, oninput: draw });
const result = nerva.element('p', { role: 'status' });
const today = nerva.element('p', {});
const open = nerva.element('button', { type: 'button', onclick: () => nerva.navigate('appearance') });

function draw() {
  const t = words[lang], value = text.value;
  text.setAttribute('aria-label', t.hint);
  text.placeholder = t.hint;
  open.textContent = t.open;
  result.textContent = t.count((value.match(/\S+/g) || []).length, (value.match(/\p{L}/gu) || []).length, value ? value.split('\n').length : 0);
  today.textContent = chats === null ? '' : t.chats(chats);
}

nerva.root.append(text, result, today, open);
nerva.follow('language', value => { lang = value === 'ro' ? 'ro' : 'en'; draw(); });
nerva.read('chats.today').then(value => { chats = value.count; draw(); }, () => { /* turned off by the owner */ });
draw();
