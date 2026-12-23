/* Twiggy Genie web client: auth, streaming chat, tool trace, live cart, live order tracking. */
(() => {
  const $ = (sel) => document.querySelector(sel);
  const state = {
    token: localStorage.getItem('twiggy_token') || '',
    user: null,
    sessionId: localStorage.getItem('twiggy_session') || '',
    sending: false,
    lastCart: null,
    orders: [],
    orderTab: 'tracking',
    orderStream: null,
    trackedOrderId: null,
    stickBottom: true,
    listening: false,
  };

  function esc(s) {
    return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
  }

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      ...opts,
      headers: {
        'Content-Type': 'application/json',
        ...(state.token ? { Authorization: `Bearer ${state.token}` } : {}),
        ...(opts.headers || {}),
      },
    });
    let data = null;
    try { data = await res.json(); } catch { /* ignore */ }
    if (!res.ok) throw new Error((data && (data.message || data.error)) || `Request failed (${res.status})`);
    return data;
  }

  // -------------------------------------------------------------------------
  // Voice input (English only). Records audio and transcribes it on the server
  // with a local model, so it works without a cloud speech service.
  // -------------------------------------------------------------------------
  const hasMic = !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia);

  function updateMicUI() {
    const btn = $('#mic-btn');
    if (!btn) return;
    btn.classList.toggle('listening', state.listening);
    btn.textContent = state.listening ? '\u23F9' : '\uD83C\uDF99';
    btn.title = state.listening ? 'Stop recording' : 'Speak your order';
  }

  let mediaStream = null;
  let audioContext = null;
  let processor = null;
  let sourceNode = null;
  let pcmChunks = [];
  let recordingTimer = null;

  async function startRecording() {
    if (!hasMic) { alert('Microphone is not supported in this browser.'); return; }
    try { mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
    catch (e) { alert('Microphone access is blocked or unavailable.'); return; }
    audioContext = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: 16000 });
    sourceNode = audioContext.createMediaStreamSource(mediaStream);
    processor = audioContext.createScriptProcessor(4096, 1, 1);
    pcmChunks = [];
    processor.onaudioprocess = (e) => {
      const input = e.inputBuffer.getChannelData(0);
      const int16 = new Int16Array(input.length);
      for (let i = 0; i < input.length; i += 1) {
        let s = Math.max(-1, Math.min(1, input[i]));
        int16[i] = s < 0 ? s * 0x8000 : s * 0x7FFF;
      }
      pcmChunks.push(int16);
    };
    sourceNode.connect(processor);
    processor.connect(audioContext.destination);
    state.listening = true;
    updateMicUI();
    recordingTimer = setTimeout(stopRecording, 10000);
  }

  async function stopRecording() {
    if (!state.listening) return;
    if (recordingTimer) { clearTimeout(recordingTimer); recordingTimer = null; }
    state.listening = false;
    updateMicUI();
    if (processor) { try { processor.disconnect(); } catch (e) { /* ignore */ } }
    if (sourceNode) { try { sourceNode.disconnect(); } catch (e) { /* ignore */ } }
    if (mediaStream) { mediaStream.getTracks().forEach((t) => t.stop()); }
    if (audioContext) { try { await audioContext.close(); } catch (e) { /* ignore */ } }
    processor = null; sourceNode = null; mediaStream = null; audioContext = null;

    let total = 0;
    for (const c of pcmChunks) total += c.length;
    if (total === 0) { alert('No audio captured. Try again.'); return; }
    const pcm = new Int16Array(total);
    let off = 0;
    for (const c of pcmChunks) { pcm.set(c, off); off += c.length; }
    pcmChunks = [];

    try {
      const res = await fetch('/api/transcribe', {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream', Authorization: `Bearer ${state.token}` },
        body: pcm.buffer,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || data.error || `Failed (${res.status})`);
      const text = String(data.text || '').trim();
      if (text) {
        const input = $('#chat-input');
        if (input) input.value = text;
        if (input) input.value = '';
        sendMessage(text);
      } else {
        alert('No speech detected. Try again and speak clearly.');
      }
    } catch (e) {
      alert('Transcription failed: ' + e.message);
    }
  }

  function toggleMic() {
    if (state.listening) stopRecording();
    else startRecording();
  }


  // -------------------------------------------------------------------------
  // Auth
  // -------------------------------------------------------------------------
  function showAuth() {
    $('#auth-view').classList.remove('hidden');
    $('#app-view').classList.add('hidden');
  }

  function showApp() {
    $('#auth-view').classList.add('hidden');
    $('#app-view').classList.remove('hidden');
    const p = state.user.profile;
    renderProfileChip(state.user.name, p);
    renderSuggestions();
  }

  // Quick-start buttons built from the user profile: diet, budget, allergens and city.
  const DIET_WORDS = {
    veg: { label: 'Veg', word: 'vegetarian' },
    jain: { label: 'Jain', word: 'jain' },
    eggetarian: { label: 'Egg', word: 'eggetarian' },
    nonveg: { label: 'Non-veg', word: 'non-vegetarian' },
  };
  const ALLERGEN_WORDS = {
    peanut: 'peanut', tree_nut: 'tree nuts', dairy: 'dairy', gluten: 'gluten',
    soy: 'soy', egg: 'egg', shellfish: 'shellfish',
  };

  const PROFILE_ICONS = {
    diet: '<svg class="profile-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 4c-8 0-14 6-14 14 0 1.1.1 2.2.4 3.2 3.8-1.7 7.4-4.5 10-8.4 1.7-2.4 3-5.2 3.6-8.8z"/><path d="M6 18c4-4 8-8 14-14"/></svg>',
    location: '<svg class="profile-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 21s-6-4.35-6-10a6 6 0 1 1 12 0c0 5.65-6 10-6 10z"/><circle cx="12" cy="11" r="2.5"/></svg>',
    budget: '<svg class="profile-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M9 8h6M9 12h6M10 8c2 0 3 1 3 3s-1 3-3 3l3 4"/></svg>',
    allergy: '<svg class="profile-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>',
  };

  function renderProfileChip(name, p) {
    const diet = DIET_WORDS[p.diet] || { label: String(p.diet || '').replace(/^./, (c) => c.toUpperCase()) };
    const budget = Number(p.budget) || 0;
    const no = (p.allergens || []).map((a) => ALLERGEN_WORDS[a] || String(a).replace(/_/g, ' '));
    const allergenLabel = no.length ? `No ${no.join(', ')}` : 'No restrictions';
    const allergenClass = no.length ? 'allergy' : 'none';
    const el = $('#user-chip');
    if (!el) return;
    el.innerHTML = `
      <div class="profile-top">
        <span class="profile-name">${esc(name)}</span>
        <span class="profile-active"><span class="active-dot"></span>Active</span>
      </div>
      <div class="profile-tags">
        <span class="profile-tag diet">${PROFILE_ICONS.diet}<span>${esc(diet.label)}</span></span>
        <span class="profile-tag location">${PROFILE_ICONS.location}<span>${esc(p.city)}</span></span>
        <span class="profile-tag budget">${PROFILE_ICONS.budget}<span>₹${esc(budget)}</span></span>
        <span class="profile-tag ${allergenClass}">${PROFILE_ICONS.allergy}<span>${esc(allergenLabel)}</span></span>
      </div>
    `;
  }

  // Greeting from the profile: diet, city, budget and allergens.
  function greet() {
    const p = state.user.profile;
    const diet = DIET_WORDS[p.diet] || DIET_WORDS.veg;
    const budget = Number(p.budget) || 500;
    const no = (p.allergens || []).map((a) => ALLERGEN_WORDS[a] || String(a).replace(/_/g, ' '));
    const noText = no.length ? ` with no ${no.join(' and no ')}` : '';
    const greetText = `Hi! I am Genie. I can show restaurants, open a menu, or place an order. What would you like to eat? I will look for ${diet.word} dishes in ${p.city} under ₹${budget}${noText}.`;
    addMessage('assistant', greetText);
  }

  function renderSuggestions() {
    const box = $('#suggestions');
    if (!box || !state.user) return;
    const p = state.user.profile;
    const diet = DIET_WORDS[p.diet] || DIET_WORDS.veg;
    const budget = Number(p.budget) || 500;
    const no = (p.allergens || []).map((a) => ALLERGEN_WORDS[a] || String(a).replace(/_/g, ' '));
    const safe = no.length ? ` with no ${no.join(' and no ')}` : '';
    const chips = [
      { label: `${diet.label} under ₹${budget}`, text: `show me ${diet.word} options under ₹${budget}${safe}` },
    ];
    if (no.length) {
      chips.push({ label: `No ${no.join(', ')}`, text: `show me ${diet.word} options with no ${no.join(' and no ')}` });
    }
    chips.push({
      label: `Chinese in ${p.city}`,
      text: `show me chinese ${diet.word} options in ${p.city} under ₹${budget}${safe}`,
    });
    if (p.diet === 'nonveg') {
      chips.push({ label: 'Chicken biryani for two', text: `chicken biryani for two${safe}` });
    } else {
      chips.push({ label: 'Healthy snacks', text: `show me some healthy snacks${safe}` });
    }
    chips.push({ label: 'Track my order', text: 'where is my order' });
    chips.push({ label: 'Cancel order', text: 'cancel my order' });
    box.innerHTML = '';
    for (const c of chips) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.dataset.text = c.text;
      btn.textContent = c.label;
      box.appendChild(btn);
    }
  }

  $('#tab-login').addEventListener('click', () => {
    $('#tab-login').classList.add('active'); $('#tab-signup').classList.remove('active');
    $('#login-form').classList.remove('hidden'); $('#signup-form').classList.add('hidden');
  });
  $('#tab-signup').addEventListener('click', () => {
    $('#tab-signup').classList.add('active'); $('#tab-login').classList.remove('active');
    $('#signup-form').classList.remove('hidden'); $('#login-form').classList.add('hidden');
  });

  $('#login-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    $('#login-error').textContent = '';
    const fd = new FormData(e.target);
    try {
      const out = await api('/api/auth/login', { method: 'POST', body: JSON.stringify({ email: fd.get('email'), password: fd.get('password') }) });
      await onLoggedIn(out);
    } catch (err) {
      $('#login-error').textContent = err.message;
    }
  });

  $('#signup-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    $('#signup-error').textContent = '';
    const fd = new FormData(e.target);
    const body = {
      name: fd.get('name'),
      email: fd.get('email'),
      password: fd.get('password'),
      city: fd.get('city'),
      diet: fd.get('diet'),
      address: fd.get('address'),
      budget: Number(fd.get('budget')) || 500,
      allergens: fd.getAll('allergens'),
    };
    try {
      const out = await api('/api/auth/signup', { method: 'POST', body: JSON.stringify(body) });
      await onLoggedIn(out);
    } catch (err) {
      $('#signup-error').textContent = err.message;
    }
  });

  async function onLoggedIn(out) {
    state.token = out.token;
    state.user = out.user;
    localStorage.setItem('twiggy_token', state.token);
    showApp();
    // A fresh login starts an empty chat, so greet from the saved profile.
    messagesEl.innerHTML = '';
    greet();
    await refreshCart();
    await refreshOrders();
  }

  $('#logout-btn').addEventListener('click', () => {
    state.token = ''; state.user = null; state.sessionId = '';
    localStorage.removeItem('twiggy_token'); localStorage.removeItem('twiggy_session');
    if (state.orderStream) state.orderStream.close();
    showAuth();
  });

  // -------------------------------------------------------------------------
  // Profile modal
  // -------------------------------------------------------------------------
  $('#profile-btn').addEventListener('click', () => {
    const f = $('#profile-form');
    const p = state.user.profile;
    f.name.value = state.user.name || '';
    f.city.value = p.city;
    f.diet.value = p.diet;
    f.address.value = p.address || '';
    f.budget.value = p.budget;
    f.querySelectorAll('input[name="allergens"]').forEach((cb) => { cb.checked = p.allergens.includes(cb.value); });
    $('#profile-saved').textContent = '';
    $('#profile-modal').classList.remove('hidden');
  });
  $('#profile-close').addEventListener('click', () => $('#profile-modal').classList.add('hidden'));
  $('#profile-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const f = e.target;
    const body = {
      name: f.name.value,
      city: f.city.value,
      diet: f.diet.value,
      address: f.address.value,
      budget: Number(f.budget.value) || 500,
      allergens: [...f.querySelectorAll('input[name="allergens"]:checked')].map((cb) => cb.value),
    };
    try {
      const out = await api('/api/me', { method: 'PUT', body: JSON.stringify(body) });
      state.user = out.user;
      showApp();
      $('#profile-saved').textContent = 'Saved.';
      // A profile change starts a fresh chat so old options (for example from
      // another city or diet) are not reused.
      state.sessionId = '';
      localStorage.removeItem('twiggy_session');
      messagesEl.innerHTML = '';
      greet();
      await refreshCart();
      await refreshOrders();
      const me = await api('/api/me');
      if (me.usual) addMessage('assistant', `Welcome back! Your usual is ${me.usual.name} from ${me.usual.restaurant_name}. Say "my usual" to order it again.`);
    } catch (err) {
      $('#profile-saved').textContent = err.message;
      $('#profile-saved').style.color = 'var(--red)';
    }
  });

  // -------------------------------------------------------------------------
  // Chat + streaming
  // -------------------------------------------------------------------------
  const messagesEl = $('#messages');

  // Replies are plain text. message-renderer.js turns them into blocks that
  // suit their content: prose, lists, tickets, tables, code, questions.
  function paint(el, text, interactive) {
    if (window.GenieRender) window.GenieRender.render(el, text || '', { interactive });
    else el.textContent = text || '';
  }

  function addMessage(role, text, opts = {}) {
    const wrap = document.createElement('div');
    wrap.className = `msg ${role}`;
    if (role === 'assistant') {
      const avatar = document.createElement('div');
      avatar.className = 'msg-avatar';
      avatar.setAttribute('aria-hidden', 'true');
      avatar.textContent = 'G';
      wrap.appendChild(avatar);
    }
    const body = document.createElement('div');
    body.className = 'msg-body';
    const bubble = document.createElement('div');
    bubble.className = 'bubble';
    if (opts.streaming) {
      bubble.classList.add('streaming');
      bubble.innerHTML = window.GenieRender ? window.GenieRender.typing() : '…';
    } else {
      paint(bubble, text, role === 'assistant');
    }
    body.appendChild(bubble);
    wrap.appendChild(body);
    messagesEl.appendChild(wrap);
    state.stickBottom = true;
    messagesEl.scrollTop = messagesEl.scrollHeight;
    return { wrap, bubble, body };
  }

  // Follow new content only while the user is at the bottom. If the user scrolls
  // up to read older messages, new tool calls or reply chunks do not pull them back.
  messagesEl.addEventListener('scroll', () => {
    state.stickBottom = messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight < 40;
  });

  function scrollDown() {
    if (!state.stickBottom) return;
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function makeTrace(container, name, args) {
    let details = container.querySelector('details.trace');
    if (!details) {
      details = document.createElement('details');
      details.className = 'trace';
      details.open = true;
      const summary = document.createElement('summary');
      summary.textContent = 'Tool calls';
      const list = document.createElement('div');
      list.className = 'trace-list';
      details.appendChild(summary); details.appendChild(list);
      container.appendChild(details);
    }
    const item = document.createElement('div');
    item.className = 'trace-item';
    item.innerHTML = `<div class="t-head"><span class="dot"></span><span>${esc(name)}</span><span class="t-status" style="font-weight:400;color:var(--muted)">running…</span></div><pre>${esc(JSON.stringify(args || {}))}</pre>`;
    details.querySelector('.trace-list').appendChild(item);
    scrollDown();
    return item;
  }

  function finishTrace(item, ok, data) {
    if (!item) return;
    if (!ok) item.classList.add('fail');
    item.querySelector('.t-status').textContent = ok ? 'ok' : 'error';
    const pre = item.querySelector('pre');
    pre.textContent = JSON.stringify(data, null, 1).slice(0, 1600);
  }

  async function sendMessage(text) {
    if (state.sending || !text.trim()) return;
    state.sending = true;
    $('#send-btn').disabled = true;
    addMessage('user', text);
    const { bubble, body } = addMessage('assistant', '', { streaming: true });
    const statusLine = document.createElement('div');
    statusLine.className = 'status-line';
    body.appendChild(statusLine);
    const traceByName = {};
    let rawReply = '';
    let frame = 0;
    // Render at most once per frame while text streams in.
    const paintReply = () => {
      frame = 0;
      if (!rawReply) {
        bubble.innerHTML = window.GenieRender ? window.GenieRender.typing() : '…';
      } else {
        paint(bubble, rawReply, true);
      }
      scrollDown();
    };
    const schedulePaint = () => { if (!frame) frame = requestAnimationFrame(paintReply); };

    try {
      const res = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${state.token}` },
        body: JSON.stringify({ message: text, session_id: state.sessionId || undefined, stream: true }),
      });
      if (!res.ok || !res.body) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.message || `Chat failed (${res.status})`);
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      let currentEvent = 'message';
      let dataLines = [];
      const handleEvent = (event, data) => {
        if (event === 'delta') {
          if (!rawReply) statusLine.textContent = '';
          rawReply += data.text || '';
          schedulePaint();
        } else if (event === 'tool_call') {
          statusLine.textContent = `Calling ${data.name}…`;
          traceByName[data.name] = makeTrace(body, data.name, data.args);
        } else if (event === 'tool_result') {
          finishTrace(traceByName[data.name], data.ok, data.ok ? data.result : { error: data.error });
        } else if (event === 'status') {
          statusLine.textContent = data.engine && data.engine.startsWith('llm') ? `Engine: ${data.engine}` : data.engine === 'rules-fallback' ? 'LLM unavailable — using built-in planner' : '';
        } else if (event === 'preview') {
          renderCartFromPreview(data);
        } else if (event === 'cart') {
          renderCart(data);
        } else if (event === 'order') {
          // Refresh from the server so the cart panel and order cards match real state.
          refreshCart();
          if (!isTerminal(data)) setOrderTab('tracking');
          refreshOrders();
        } else if (event === 'done') {
          if (data.session_id) { state.sessionId = data.session_id; localStorage.setItem('twiggy_session', data.session_id); }
          rawReply = rawReply || data.reply || '';
          if (frame) { cancelAnimationFrame(frame); frame = 0; }
          paintReply();
          bubble.classList.remove('streaming');
          statusLine.textContent = '';
          // keep the trace visible but collapsed after the turn
          const det = body.querySelector('details.trace');
          if (det) { det.open = false; const n = det.querySelectorAll('.trace-item').length; det.querySelector('summary').textContent = `Tool calls (${n})`; }
        } else if (event === 'error') {
          rawReply = data.message || 'Something went wrong.';
          if (frame) { cancelAnimationFrame(frame); frame = 0; }
          paintReply();
          bubble.classList.remove('streaming');
        }
      };
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buffer.indexOf('\n\n')) !== -1) {
          const raw = buffer.slice(0, idx);
          buffer = buffer.slice(idx + 2);
          dataLines = [];
          currentEvent = 'message';
          for (const line of raw.split('\n')) {
            if (line.startsWith('event:')) currentEvent = line.slice(6).trim();
            else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim());
          }
          if (dataLines.length) {
            try { handleEvent(currentEvent, JSON.parse(dataLines.join('\n'))); } catch (e) { console.warn('bad event', e, raw); }
          }
        }
      }
    } catch (err) {
      rawReply = `Error: ${err.message}`;
      if (frame) { cancelAnimationFrame(frame); frame = 0; }
      paintReply();
      bubble.classList.remove('streaming');
      statusLine.textContent = '';
    } finally {
      state.sending = false;
      $('#send-btn').disabled = false;
      scrollDown();
      await refreshCart();
    }
  }

  const micBtn = $('#mic-btn');
  if (micBtn) {
    if (!hasMic) micBtn.classList.add('hidden');
    else micBtn.addEventListener('click', toggleMic);
  }
  updateMicUI();

  $('#chat-form').addEventListener('submit', (e) => {
    e.preventDefault();
    const input = $('#chat-input');
    const text = input.value.trim();
    if (!text) return;
    input.value = '';
    sendMessage(text);
  });

  $('#suggestions').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-text]');
    if (btn) sendMessage(btn.dataset.text);
  });

  // Chips and option cards inside a reply send their own short answer.
  messagesEl.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-send]');
    if (!btn || state.sending) return;
    e.preventDefault();
    const text = btn.getAttribute('data-send');
    if (text) sendMessage(text);
  });

  // -------------------------------------------------------------------------
  // Cart panel
  // -------------------------------------------------------------------------
  async function refreshCart() {
    try {
      const cart = await api('/api/cart');
      renderCart(cart);
    } catch { /* ignore */ }
  }

  function itemTags(it) {
    const cls = it.veg_type === 'veg' ? 'veg' : it.veg_type === 'egg' ? 'egg' : 'nonveg';
    const label = it.veg_type === 'veg' ? 'veg' : it.veg_type === 'egg' ? 'egg' : 'non-veg';
    return `<span class="tag ${cls}">${label}</span>`;
  }

  function renderCart(cart) {
    if (!cart) return;
    state.lastCart = cart;
    const badge = $('#cart-badge');
    const body = $('#cart-body');
    badge.textContent = cart.item_count || 0;
    if (!cart.items || cart.items.length === 0) {
      body.innerHTML = '<p class="muted">Your cart is empty. Ask Genie to add something.</p>';
      return;
    }
    const items = cart.items.map((it) => `
      <div class="cart-item">
        <div>
          <div class="name">${esc(it.name)}${itemTags(it)}</div>
          <div class="meta">${it.quantity} × ₹${it.unit_price}${it.spice_level ? ` · spice ${it.spice_level}/5` : ''}</div>
        </div>
        <div><strong>₹${it.line_total}</strong></div>
      </div>`).join('');
    const warnings = (cart.warnings || []).map((w) => `<div class="warn ${w.code === 'RESTAURANT_CLOSED' || w.code === 'HIGH_VALUE' ? 'danger' : ''}">${esc(w.message)}</div>`).join('');
    body.innerHTML = `
      ${cart.restaurant ? `<div class="cart-restaurant">From <strong>${esc(cart.restaurant.name)}</strong> · ETA ${cart.restaurant.eta_minutes} min${cart.restaurant.is_open ? '' : ' · CLOSED'}</div>` : ''}
      ${items}
      <div class="totals">
        <div class="row-line"><span>Subtotal</span><span>₹${cart.subtotal}</span></div>
        <div class="row-line"><span>Delivery fee</span><span>₹${cart.delivery_fee}</span></div>
        <div class="row-line grand"><span>Total</span><span>₹${cart.total}</span></div>
      </div>
      ${warnings}`;
  }

  function renderCartFromPreview(p) {
    const cart = {
      restaurant: p.restaurant,
      items: p.items,
      item_count: (p.items || []).reduce((s, i) => s + i.quantity, 0),
      subtotal: p.subtotal,
      delivery_fee: p.delivery_fee,
      total: p.total,
      warnings: p.warnings || [],
    };
    if (p.requires_extra_confirmation) {
      cart.warnings = [...cart.warnings, { code: 'HIGH_VALUE', message: `Total ₹${p.total} is above ₹${p.high_value_limit || 2000}. Extra confirmation needed.` }];
    }
    renderCart(cart);
  }

  // -------------------------------------------------------------------------
  // Order tracking (SSE)
  // -------------------------------------------------------------------------
  const STATUS_LABELS = {
    PLACED: 'Order placed',
    ACCEPTED: 'Restaurant accepted',
    PREPARING: 'Preparing your food',
    OUT_FOR_DELIVERY: 'Out for delivery',
    DELIVERED: 'Delivered',
    CANCELLED: 'Cancelled',
  };

  function isTerminal(order) {
    return !order || order.status === 'DELIVERED' || order.status === 'CANCELLED';
  }

  function pickActiveOrder(orders) {
    for (let i = orders.length - 1; i >= 0; i -= 1) {
      if (!isTerminal(orders[i])) return orders[i];
    }
    return null;
  }

  function setOrderTab(tab) {
    state.orderTab = tab;
    $('#order-tab-tracking').classList.toggle('active', tab === 'tracking');
    $('#order-tab-history').classList.toggle('active', tab === 'history');
    $('#order-body').classList.toggle('hidden', tab !== 'tracking');
    $('#order-history-body').classList.toggle('hidden', tab !== 'history');
  }

  function renderTracking(order) {
    if (!order) {
      $('#order-body').innerHTML = '<p class="muted">No active order. Place an order to see live status here.</p>';
      return;
    }
    renderOrder(order);
  }

  function renderHistory(orders) {
    const body = $('#order-history-body');
    if (!body) return;
    if (!orders || !orders.length) {
      body.innerHTML = '<p class="muted">No past orders yet.</p>';
      return;
    }
    body.innerHTML = orders.slice().reverse().map((o) => {
      const label = STATUS_LABELS[o.status] || o.status;
      const cls = o.status === 'CANCELLED' ? 'cancelled' : o.status === 'DELIVERED' ? 'delivered' : '';
      const items = (o.items || []).map((i) => `${esc(i.name)} ×${i.quantity}`).join(', ');
      const when = o.placed_at ? new Date(o.placed_at).toLocaleString([], { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }) : '';
      return `
        <div class="history-item">
          <div class="history-head">
            <span class="order-title">${esc(o.order_id)}</span>
            <span class="status-pill ${cls}">${esc(label)}</span>
          </div>
          <div class="order-meta">${items}<br/>${esc(o.restaurant.name)} · Total ₹${o.total} · ${when}</div>
        </div>`;
    }).join('');
  }

  async function refreshOrders() {
    let orders = [];
    try {
      const out = await api('/api/orders');
      orders = out.orders || [];
    } catch {
      orders = state.orders || [];
    }
    state.orders = orders;
    const active = pickActiveOrder(orders);
    renderTracking(active);
    renderHistory(orders.filter((o) => !active || o.order_id !== active.order_id));
    if (active) {
      if (state.trackedOrderId !== active.order_id || !state.orderStream) trackOrder(active.order_id);
    } else {
      if (state.orderStream) { state.orderStream.close(); state.orderStream = null; }
      state.trackedOrderId = null;
    }
  }

  function renderOrder(order) {
    const body = $('#order-body');
    if (!order) return;
    const cancelled = order.status === 'CANCELLED';
    const currentIdx = cancelled ? -1 : order.timeline.findIndex((s) => s.status === order.status);
    const steps = order.timeline.map((s, i) => {
      const reached = s.reached;
      const current = !cancelled && i === currentIdx;
      const cls = reached ? (current ? 'reached current' : 'reached done') : '';
      const time = reached && s.at ? new Date(s.at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '';
      return `<div class="step ${cls}"><span class="dot"></span><div><div class="label">${STATUS_LABELS[s.status] || s.status}</div><div class="time">${time}</div></div></div>`;
    }).join('');
    const items = (order.items || []).map((i) => `${esc(i.name)} ×${i.quantity}`).join(', ');
    body.innerHTML = `
      <div class="order-title">${esc(order.order_id)} ${cancelled ? '<span class="cancelled">· CANCELLED</span>' : ''}</div>
      <div class="order-meta">${items}<br/>${esc(order.restaurant.name)} · Total ₹${order.total} · ETA ~${order.eta_minutes} min</div>
      ${cancelled ? '' : `<div class="steps">${steps}</div>`}
      ${order.cancellable && !cancelled ? `<div style="margin-top:10px"><button class="ghost" id="cancel-order-btn" type="button">Cancel order</button></div>` : ''}`;
    const btn = $('#cancel-order-btn');
    if (btn) btn.addEventListener('click', async () => {
      try {
        const out = await api(`/api/orders/${encodeURIComponent(order.order_id)}/cancel`, { method: 'POST', body: JSON.stringify({ reason: 'Cancelled from Genie app' }) });
        await refreshCart();
        await refreshOrders();
        addMessage('assistant', `Order ${out.order.order_id} is cancelled.`);
      } catch (err) {
        addMessage('assistant', `Could not cancel: ${err.message}`);
      }
    });
  }

  function trackOrder(orderId) {
    if (state.orderStream) state.orderStream.close();
    state.trackedOrderId = orderId;
    const es = new EventSource(`/api/orders/${encodeURIComponent(orderId)}/stream?token=${encodeURIComponent(state.token)}`);
    state.orderStream = es;
    es.addEventListener('order', (e) => {
      try {
        const o = JSON.parse(e.data);
        if (isTerminal(o)) refreshOrders();
        else renderOrder(o);
      } catch { /* ignore */ }
    });
    es.onerror = () => { /* browser reconnects automatically */ };
  }

  $('#order-tab-tracking').addEventListener('click', () => setOrderTab('tracking'));
  $('#order-tab-history').addEventListener('click', () => { setOrderTab('history'); refreshOrders(); });

  // -------------------------------------------------------------------------
  // Boot
  // -------------------------------------------------------------------------
  async function boot() {
    if (!state.token) { showAuth(); return; }
    try {
      const me = await api('/api/me');
      state.user = me.user;
      showApp();
      messagesEl.innerHTML = '';
      greet();
      await refreshCart();
      await refreshOrders();
      if (me.usual) addMessage('assistant', `Welcome back! Your usual is ${me.usual.name} from ${me.usual.restaurant_name}. Say "my usual" to order it again.`);
    } catch {
      state.token = '';
      localStorage.removeItem('twiggy_token');
      showAuth();
    }
  }

  boot();
})();
