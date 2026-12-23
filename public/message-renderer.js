/* Content-aware chat renderer.
 *
 * Turns a plain reply into blocks: headings, prose, lists, option cards,
 * order summaries, tables, code, callouts, progress steps and questions with
 * suggestion chips. It reads patterns, never fixed reply text, so any new
 * wording renders well. Mixed replies work because each line is classified
 * on its own before the blocks are built.
 */
(() => {
  'use strict';

  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[c]);

  // ---------------------------------------------------------------- inline
  function inline(text) {
    let out = '';
    for (const part of String(text ?? '').split(/(`[^`\n]+`)/g)) {
      if (part.length > 2 && part[0] === '`' && part[part.length - 1] === '`') {
        out += `<code class="inline-code">${esc(part.slice(1, -1))}</code>`;
        continue;
      }
      let h = esc(part);
      h = h.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
      h = h.replace(/(^|[\s(])\*([^*\n]+)\*(?=$|[\s.,!?:;)])/g, '$1<em>$2</em>');
      h = h.replace(/\[([^\]\n]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
      h = h.replace(/(₹\s?[\d,]+(?:\.\d+)?)/g, '<span class="amt">$1</span>');
      h = h.replace(/&quot;([^&<>\n]{1,40})&quot;/g, '<span class="msg-quote">$1</span>');
      out += h;
    }
    return out;
  }

  // ------------------------------------------------------------------ regex
  const RE = {
    fence: /^\s*```([\w+#.-]*)\s*$/,
    heading: /^(#{1,6})\s+(.+?)\s*$/,
    hr: /^\s*([-*_])(?:\s*\1){2,}\s*$/,
    quote: /^\s*>\s?(.*)$/,
    bullet: /^\s*[•·*+-]\s+(.+)$/,
    num: /^\s*(\d{1,3})[.)]\s+(.+)$/,
    table: /^\s*\|(.+)\|\s*$/,
    item: /^(.*?)\s*[x×]\s*(\d+)\s*[—–-]\s*₹\s*([\d,]+)\s*$/i,
    total: /subtotal\s*₹\s*([\d,]+)\s*\+\s*delivery\s*₹\s*([\d,]+)\s*=\s*total\s*₹\s*([\d,]+)/i,
    from: /^from\s+(.+?)\s*(?:\(([^)]*)\))?\s*$/i,
    note: /^(?:note|warning|heads up)\s*:\s*(.+)$/i,
    progress: /^progress\s*:\s*(.+)$/i,
    orderDone: /^order\s+\S+\s+(?:is|was)\s+(placed|cancell?ed|confirmed)/i,
    eta: /(\d{1,3})\s*min/i,
    option: /^(.*?)\s+[—–]\s*₹\s*([\d,]+)\s*(?:[—–]\s*(.+))?$/,
    diet: /^(veg|vegan|non[- ]veg|nonveg|egg|jain)$/i,
    spice: /^spice\s*(\d)\s*\/?5?/i,
    rating: /^(?:rating|★|star)\s*([\d.]+)/i,
    danger: /^(?:i\s+)?(?:could not|cannot|can't|sorry|error|unable)\b/i,
  };

  // ------------------------------------------------------------------ parse
  function parse(text) {
    const lines = String(text ?? '').replace(/\r\n?/g, '\n').split('\n');
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) { i += 1; continue; }
      let m;
      if ((m = RE.fence.exec(line))) {
        const lang = m[1] || 'code';
        const code = [];
        i += 1;
        while (i < lines.length && !RE.fence.test(lines[i])) { code.push(lines[i]); i += 1; }
        i += 1;
        out.push({ t: 'code', lang, code: code.join('\n') });
        continue;
      }
      if ((m = RE.heading.exec(line))) {
        out.push({ t: 'h', level: Math.min(4, m[1].length), text: m[2] });
        i += 1;
        continue;
      }
      if (RE.hr.test(line)) { out.push({ t: 'hr' }); i += 1; continue; }
      if (RE.table.test(line)) {
        const rows = [];
        while (i < lines.length && RE.table.test(lines[i])) { rows.push(lines[i]); i += 1; }
        out.push(tableBlock(rows));
        continue;
      }
      if ((m = RE.quote.exec(line))) {
        const quote = [];
        while (i < lines.length && RE.quote.test(lines[i])) { quote.push(RE.quote.exec(lines[i])[1]); i += 1; }
        out.push({ t: 'quote', text: quote.join(' ') });
        continue;
      }
      if ((m = RE.bullet.exec(line))) {
        const items = [];
        while (i < lines.length && RE.bullet.test(lines[i])) { items.push(RE.bullet.exec(lines[i])[1]); i += 1; }
        out.push({ t: 'ul', items });
        continue;
      }
      if ((m = RE.num.exec(line))) {
        const items = [];
        while (i < lines.length && RE.num.exec(lines[i])) {
          const hit = RE.num.exec(lines[i]);
          items.push({ n: hit[1], text: hit[2] });
          i += 1;
        }
        out.push({ t: 'ol', items });
        continue;
      }
      const para = [];
      while (i < lines.length && lines[i].trim() && !blockStart(lines[i])) { para.push(lines[i]); i += 1; }
      out.push({ t: 'p', lines: para });
    }
    return out;
  }

  // A line that opens its own block, so a prose run must stop before it.
  function blockStart(line) {
    return RE.fence.test(line) || RE.heading.test(line) || RE.hr.test(line)
      || RE.table.test(line) || RE.quote.test(line) || RE.bullet.test(line) || RE.num.test(line);
  }

  function tableBlock(rows) {
    const cells = rows.map((r) => r.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim()));
    const sepIdx = cells.findIndex((r) => r.length && r.every((c) => /^:?-{2,}:?$/.test(c)));
    return {
      t: 'table',
      head: sepIdx === 0 || sepIdx === 1 ? cells[0] : null,
      align: sepIdx >= 0 ? cells[sepIdx].map((c) => (c.startsWith(':') && c.endsWith(':') ? 'center' : c.endsWith(':') ? 'right' : 'left')) : [],
      body: cells.slice(sepIdx >= 0 ? sepIdx + 1 : 0),
    };
  }

  function optionCard(item) {
    const m = RE.option.exec(item.text);
    if (!m) return null;
    const name = m[1].trim();
    if (!name || name.length > 90) return null;
    const parts = (m[3] || '').split(/\s*[—–·,]\s*/).filter(Boolean);
    const card = { n: item.n, name, price: m[2], restaurant: '', eta: '', diet: '', spice: '', rating: '' };
    for (const p of parts) {
      let hit;
      if ((hit = RE.eta.exec(p)) && /min/i.test(p)) card.eta = hit[1];
      else if (RE.diet.test(p)) card.diet = p;
      else if ((hit = RE.spice.exec(p))) card.spice = hit[1];
      else if ((hit = RE.rating.exec(p))) card.rating = hit[1];
      else if (!card.restaurant) card.restaurant = p;
    }
    return card;
  }

  // Split a paragraph into readable blocks. Each line is inspected alone, so a
  // reply can mix prose, a warning and a question.
  function segments(lines) {
    const out = [];
    let buf = [];
    const flush = () => {
      if (!buf.length) return;
      const text = buf.join(' ').replace(/\s+/g, ' ').trim();
      buf = [];
      if (!text) return;
      const asks = /\?/.test(text) && (text.trim().endsWith('?') || /(reply|answer|say|confirm|shall i|would you|do you|want me)/i.test(text));
      out.push(asks ? { t: 'question', text } : { t: 'p', text });
    };
    for (const rawLine of lines) {
      const line = rawLine.trim();
      if (!line) continue;
      let m;
      if ((m = RE.note.exec(line))) { flush(); out.push({ t: 'callout', tone: 'warn', text: m[1] }); continue; }
      if ((m = RE.progress.exec(line))) {
        flush();
        const steps = m[1].split(/\s*(?:→|->)\s*/).map((s) => s.replace(/\..*$/, '').trim()).filter(Boolean);
        out.push({ t: 'progress', steps });
        continue;
      }
      if ((m = RE.orderDone.exec(line))) {
        flush();
        out.push({ t: 'callout', tone: /cancel/i.test(m[1]) ? 'info' : 'success', text: line });
        continue;
      }
      if ((m = RE.total.exec(line))) {
        flush();
        out.push({ t: 'totals', subtotal: m[1], delivery: m[2], total: m[3] });
        continue;
      }
      if (RE.danger.test(line)) { flush(); out.push({ t: 'callout', tone: 'danger', text: line }); continue; }
      // A question line stands alone, even when it follows a plain statement
      // with no blank line in between.
      if (/\?/.test(line) && line.length < 400
        && (/\?\s*$/.test(line) || /\b(reply|answer|confirm|shall i|would you|do you|want me)\b/i.test(line))) {
        flush();
        out.push({ t: 'question', text: line });
        continue;
      }
      buf.push(line);
    }
    flush();
    return out;
  }

  function extractOrder(lines) {
    const res = { restaurant: '', city: '', eta: '', totals: null, warnings: [], rest: [] };
    for (const line of lines) {
      let m;
      if ((m = RE.total.exec(line))) { res.totals = { subtotal: m[1], delivery: m[2], total: m[3] }; continue; }
      if ((m = RE.from.exec(line)) && /eta|min|closed/i.test(m[2] || '')) {
        const bits = (m[2] || '').split(',').map((s) => s.trim()).filter(Boolean);
        res.restaurant = m[1].trim();
        res.city = bits.find((b) => !/eta|min|closed/i.test(b)) || '';
        const eta = RE.eta.exec(m[2] || '');
        if (eta) res.eta = eta[1];
        continue;
      }
      if ((m = RE.note.exec(line))) { res.warnings.push(m[1]); continue; }
      if (RE.total.test(line)) continue;
      res.rest.push(line);
    }
    return res;
  }

  function compose(text) {
    const raw = parse(text);
    const out = [];
    for (let i = 0; i < raw.length; i += 1) {
      const b = raw[i];
      const next = raw[i + 1];
      if (b.t === 'ul' && next && next.t === 'p' && next.lines.some((l) => RE.total.test(l))) {
        const items = b.items.map((it) => {
          const m = RE.item.exec(it);
          return m ? { name: m[1].trim(), qty: m[2], price: m[3] } : null;
        });
        if (items.length && items.every(Boolean)) {
          out.push({ t: 'order', items, ...extractOrder(next.lines) });
          i += 1;
          continue;
        }
      }
      if (b.t === 'p') { out.push(...segments(b.lines)); continue; }
      out.push(b);
    }
    return out;
  }

  // ---------------------------------------------------------------- render
  function chipsFrom(text) {
    const out = [];
    const re = /"([^"\n]{1,28})"/g;
    let m;
    while ((m = re.exec(String(text)))) {
      const word = m[1].trim();
      if (word && word.split(/\s+/).length <= 6 && !/^https?:/i.test(word)
        && !out.some((x) => x.toLowerCase() === word.toLowerCase())) out.push(word);
    }
    return out.slice(0, 4).map((word) => ({ word, label: word.charAt(0).toUpperCase() + word.slice(1) }));
  }

  const TOKENS = /(\/\/[^\n]*|#[^\n]*|\/\*[\s\S]*?\*\/|--[^\n]*)|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)|(\b\d+(?:\.\d+)?\b)|(\b(?:async|await|break|case|catch|class|const|continue|def|default|delete|do|elif|else|except|export|extends|false|finally|for|from|function|if|import|in|is|lambda|let|new|None|null|of|pass|print|raise|return|self|static|super|switch|this|throw|true|try|typeof|var|while|with|yield)\b)/g;

  function highlight(code) {
    let out = '';
    let last = 0;
    let m;
    TOKENS.lastIndex = 0;
    while ((m = TOKENS.exec(code))) {
      out += esc(code.slice(last, m.index));
      const cls = m[1] ? 'tok-com' : m[2] ? 'tok-str' : m[3] ? 'tok-num' : 'tok-key';
      out += `<span class="${cls}">${esc(m[0])}</span>`;
      last = m.index + m[0].length;
    }
    return out + esc(code.slice(last));
  }

  function calloutIcon(tone) {
    return tone === 'success' ? '✓' : tone === 'info' ? 'i' : '!';
  }

  function blockHTML(b, opts) {
    switch (b.t) {
      case 'h': {
        const tag = b.level <= 2 ? 'h3' : 'h4';
        return `<${tag}>${inline(b.text)}</${tag}>`;
      }
      case 'hr':
        return '<hr class="msg-rule" />';
      case 'p':
        return `<p>${inline(b.text)}</p>`;
      case 'quote':
        return `<blockquote>${inline(b.text)}</blockquote>`;
      case 'code':
        return `<div class="code-block"><div class="code-head"><span>${esc(b.lang)}</span>`
          + '<button class="code-copy" type="button">Copy</button></div>'
          + `<pre><code>${highlight(b.code)}</code></pre></div>`;
      case 'table': {
        const head = b.head ? `<thead><tr>${b.head.map((c, i) => `<th${b.align[i] ? ` style="text-align:${b.align[i]}"` : ''}>${inline(c)}</th>`).join('')}</tr></thead>` : '';
        const body = b.body.map((row) => `<tr>${row.map((c, i) => `<td${b.align[i] ? ` style="text-align:${b.align[i]}"` : ''}>${inline(c)}</td>`).join('')}</tr>`).join('');
        return `<div class="tbl-wrap"><table>${head}<tbody>${body}</tbody></table></div>`;
      }
      case 'ul': {
        const pricey = b.items.filter((it) => /[—–]\s*₹/.test(it)).length >= 2;
        if (pricey) {
          return '<ul class="price-list">' + b.items.map((it) => {
            const m = /^(.*?)\s*[—–]\s*(₹\s*[\d,]+)\s*$/.exec(it);
            if (!m) return `<li><span class="pl-label">${inline(it)}</span></li>`;
            return `<li><span class="pl-label">${inline(m[1])}</span><span class="pl-price">${esc(m[2])}</span></li>`;
          }).join('') + '</ul>';
        }
        return `<ul>${b.items.map((it) => `<li>${inline(it)}</li>`).join('')}</ul>`;
      }
      case 'ol': {
        const cards = opts.interactive !== false ? b.items.map(optionCard) : null;
        if (cards && cards.length && cards.every(Boolean)) {
          return '<div class="opt-grid">' + cards.map((c) => {
            const pills = [];
            if (c.diet) pills.push(`<span class="pill ${/non/i.test(c.diet) ? 'nonveg' : /egg/i.test(c.diet) ? 'egg' : 'veg'}">${esc(c.diet)}</span>`);
            if (c.spice) pills.push(`<span class="pill">Spice ${esc(c.spice)}/5</span>`);
            if (c.rating) pills.push(`<span class="pill star">★ ${esc(c.rating)}</span>`);
            const sub = [c.restaurant, c.eta ? `${c.eta} min` : ''].filter(Boolean).map(esc).join(' · ');
            return `<button class="opt-card" type="button" data-send="${esc(c.n)}">`
              + `<span class="opt-index">${esc(c.n)}</span>`
              + `<span class="opt-main"><span class="opt-name">${inline(c.name)}</span>`
              + (sub ? `<span class="opt-sub">${sub}</span>` : '')
              + (pills.length ? `<span class="opt-pills">${pills.join('')}</span>` : '')
              + '</span>'
              + `<span class="opt-price">₹${esc(c.price)}</span></button>`;
          }).join('') + '</div>';
        }
        return `<ol${b.items.length && b.items[0].n !== '1' ? ` start="${esc(b.items[0].n)}"` : ''}>${b.items.map((it) => `<li>${inline(it.text)}</li>`).join('')}</ol>`;
      }
      case 'order': {
        const rows = b.items.map((it) => `<div class="oc-item"><span class="oc-qty">${esc(it.qty)}×</span>`
          + `<span class="oc-name">${esc(it.name)}</span><span class="oc-price">₹${esc(it.price)}</span></div>`).join('');
        const totals = b.totals ? `<div class="oc-totals">`
          + `<div class="oc-row"><span>Subtotal</span><span>₹${esc(b.totals.subtotal)}</span></div>`
          + `<div class="oc-row"><span>Delivery</span><span>₹${esc(b.totals.delivery)}</span></div>`
          + `<div class="oc-row oc-grand"><span>Total</span><span>₹${esc(b.totals.total)}</span></div></div>` : '';
        return `<div class="order-card"><div class="oc-head"><span class="oc-kicker">Order</span>`
          + (b.eta ? `<span class="oc-eta">${esc(b.eta)} min</span>` : '') + '</div>'
          + (b.restaurant ? `<div class="oc-rest">${esc(b.restaurant)}${b.city ? ` · ${esc(b.city)}` : ''}</div>` : '')
          + `<div class="oc-items">${rows}</div>${totals}</div>`
          + (b.warnings.length ? b.warnings.map((w) => `<div class="callout warn"><span class="callout-icon">!</span><div>${inline(w)}</div></div>`).join('') : '')
          + (b.rest.length ? segments(b.rest).map((seg) => blockHTML(seg, opts)).join('') : '');
      }
      case 'totals':
        return `<div class="order-card"><div class="oc-totals">`
          + `<div class="oc-row"><span>Subtotal</span><span>₹${esc(b.subtotal)}</span></div>`
          + `<div class="oc-row"><span>Delivery</span><span>₹${esc(b.delivery)}</span></div>`
          + `<div class="oc-row oc-grand"><span>Total</span><span>₹${esc(b.total)}</span></div></div></div>`;
      case 'progress': {
        const steps = b.steps.map((s, i) => {
          const last = i === b.steps.length - 1;
          return `<div class="step${last ? ' current' : ' reached done'}"><span class="dot"></span>`
            + `<div><div class="label">${esc(s.replace(/_/g, ' ').toLowerCase())}</div></div></div>`;
        }).join('');
        return `<div class="msg-progress"><div class="oc-kicker">Progress</div><div class="steps">${steps}</div></div>`;
      }
      case 'callout':
        return `<div class="callout ${esc(b.tone)}"><span class="callout-icon">${calloutIcon(b.tone)}</span><div>${inline(b.text)}</div></div>`;
      case 'question': {
        const chips = opts.interactive === false ? [] : chipsFrom(b.text);
        return `<div class="msg-question"><p>${inline(b.text)}</p>`
          + (chips.length ? `<div class="msg-chips">${chips.map((c) => `<button class="msg-chip" type="button" data-send="${esc(c.word)}">${esc(c.label)}</button>`).join('')}</div>` : '')
          + '</div>';
      }
      default:
        return '';
    }
  }

  function render(target, text, opts = {}) {
    if (!target) return 0;
    const options = { interactive: opts.interactive !== false };
    const blocks = compose(text);
    target.innerHTML = blocks.map((b) => blockHTML(b, options)).join('');
    target.classList.toggle('is-empty', !String(text ?? '').trim());
    return blocks.length;
  }

  function typing() {
    return '<span class="typing" aria-label="Genie is typing"><span></span><span></span><span></span></span>';
  }

  // One delegated listener serves every code block on the page.
  document.addEventListener('click', (e) => {
    const btn = e.target.closest('.code-copy');
    if (!btn) return;
    const block = btn.closest('.code-block');
    const code = block && block.querySelector('code');
    if (!code) return;
    const done = () => {
      const old = btn.textContent;
      btn.textContent = 'Copied';
      setTimeout(() => { btn.textContent = old === 'Copied' ? 'Copy' : old; }, 1400);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(code.textContent).then(done).catch(() => {});
    } else {
      const range = document.createRange();
      range.selectNodeContents(code);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
      try { document.execCommand('copy'); done(); } catch { /* ignore */ }
    }
  });

  window.GenieRender = { render, typing, inline };
})();
