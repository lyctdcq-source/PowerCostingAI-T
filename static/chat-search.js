/** 对话内搜索（WorkBuddy 式顶栏胶囊 + 高亮跳转） */
(function () {
  const MARK = 'chat-search-mark';
  const ROOT_SEL = '#chat';
  let open = false;
  let query = '';
  let marks = [];
  let index = 0;
  let debounce = 0;
  let mo = null;
  let applying = false;

  const $ = id => document.getElementById(id);

  function root() {
    return $(ROOT_SEL.slice(1));
  }

  function escRe(s) {
    return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }

  function clearMarks() {
    const r = root();
    if (!r) return;
    r.querySelectorAll(`mark.${MARK}`).forEach(mark => {
      const p = mark.parentNode;
      if (!p) return;
      while (mark.firstChild) p.insertBefore(mark.firstChild, mark);
      p.removeChild(mark);
    });
    r.normalize?.();
    marks = [];
    index = 0;
  }

  function textNodes(r) {
    const out = [];
    const walker = document.createTreeWalker(r, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        if (!node.nodeValue || !/\S/.test(node.nodeValue)) return NodeFilter.FILTER_REJECT;
        const el = node.parentElement;
        if (!el || el.closest(`mark.${MARK},script,style,textarea,input,svg,.wb-scroll-rail,#jumpToLatest`)) {
          return NodeFilter.FILTER_REJECT;
        }
        return NodeFilter.FILTER_ACCEPT;
      },
    });
    let n;
    while ((n = walker.nextNode())) out.push(n);
    return out;
  }

  function highlight(q) {
    applying = true;
    clearMarks();
    const r = root();
    if (!r || !q) {
      syncCounter();
      applying = false;
      return;
    }
    const qLower = q.toLowerCase();
    for (const node of textNodes(r)) {
      const text = node.nodeValue;
      const lower = text.toLowerCase();
      let from = 0;
      let hitAt = lower.indexOf(qLower, from);
      if (hitAt < 0) continue;
      const frag = document.createDocumentFragment();
      while (hitAt >= 0) {
        if (hitAt > from) frag.append(text.slice(from, hitAt));
        const mark = document.createElement('mark');
        mark.className = MARK;
        mark.textContent = text.slice(hitAt, hitAt + q.length);
        frag.append(mark);
        from = hitAt + q.length;
        hitAt = lower.indexOf(qLower, from);
      }
      if (from < text.length) frag.append(text.slice(from));
      node.replaceWith(frag);
    }
    marks = [...root().querySelectorAll(`mark.${MARK}`)];
    index = marks.length ? 0 : -1;
    syncCounter();
    focusCurrent(false);
    applying = false;
  }

  function syncCounter() {
    const el = $('chatSearchCount');
    if (!el) return;
    if (!query || !marks.length) {
      el.textContent = query ? '0/0' : '';
      return;
    }
    el.textContent = `${index + 1}/${marks.length}`;
  }

  function focusCurrent(smooth) {
    marks.forEach((m, i) => m.classList.toggle('chat-search-current', i === index));
    $('chatSearchPrev') && ($('chatSearchPrev').disabled = marks.length < 2);
    $('chatSearchNext') && ($('chatSearchNext').disabled = marks.length < 2);
    syncCounter();
    const cur = marks[index];
    if (!cur) return;
    const chat = root();
    if (!chat) return;
    const chatRect = chat.getBoundingClientRect();
    const markRect = cur.getBoundingClientRect();
    const top = chat.scrollTop + (markRect.top - chatRect.top) - chat.clientHeight / 2 + markRect.height / 2;
    chat.scrollTo({ top: Math.max(0, top), behavior: smooth && !matchMedia('(prefers-reduced-motion: reduce)').matches ? 'smooth' : 'instant' });
  }

  function step(delta) {
    if (!marks.length) return;
    index = (index + delta + marks.length) % marks.length;
    focusCurrent(true);
  }

  function setOpen(on) {
    open = on;
    document.body.classList.toggle('chat-search-active', on);
    const box = $('headerChatSearch');
    const toggle = $('chatSearchToggle');
    if (box) box.hidden = !on;
    if (toggle) toggle.hidden = on;
    if (on) {
      bindObserver();
      const input = $('chatSearchInput');
      if (input) {
        requestAnimationFrame(() => input.focus({ preventScroll: true }));
        if (query) input.value = query;
      }
      highlight(query);
    } else {
      unbindObserver();
      clearMarks();
      query = '';
      const input = $('chatSearchInput');
      if (input) input.value = '';
      syncCounter();
    }
  }

  function onQueryChange() {
    const input = $('chatSearchInput');
    query = (input?.value || '').trim();
    clearTimeout(debounce);
    debounce = setTimeout(() => highlight(query), 120);
  }

  function bindObserver() {
    if (mo) return;
    const r = root();
    if (!r) return;
    mo = new MutationObserver(() => {
      if (!open || !query || applying) return;
      clearTimeout(debounce);
      debounce = setTimeout(() => highlight(query), 80);
    });
    mo.observe(r, { childList: true, subtree: true, characterData: true });
  }

  function unbindObserver() {
    mo?.disconnect();
    mo = null;
  }

  function wire() {
    const toggle = $('chatSearchToggle');
    const close = $('chatSearchClose');
    const input = $('chatSearchInput');
    const prev = $('chatSearchPrev');
    const next = $('chatSearchNext');

    toggle?.addEventListener('click', () => setOpen(true));
    close?.addEventListener('click', () => setOpen(false));
    input?.addEventListener('input', onQueryChange);
    input?.addEventListener('keydown', e => {
      if (e.key === 'Enter') {
        e.preventDefault();
        step(e.shiftKey ? -1 : 1);
      } else if (e.key === 'Escape') {
        e.preventDefault();
        setOpen(false);
      }
    });
    prev?.addEventListener('click', () => step(-1));
    next?.addEventListener('click', () => step(1));

    if (toggle && window.appIcon) toggle.replaceChildren(window.appIcon('search'));
  }

  document.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'f') {
      const tag = document.activeElement?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA') return;
      e.preventDefault();
      setOpen(true);
    }
    if (e.key === 'Escape' && open && !document.querySelector('dialog[open]')) {
      e.stopPropagation();
      setOpen(false);
    }
  }, true);

  window.chatSearch = {
    syncAfterRender() {
      if (!open || !query) return;
      highlight(query);
    },
    close: () => setOpen(false),
    isOpen: () => open,
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire);
  else wire();
})();