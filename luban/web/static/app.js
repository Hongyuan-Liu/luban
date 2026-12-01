/* Luban (鲁班) Workbench Core Client (State, API, Chat Stream, Bootstrap) */
(function () {
  'use strict';

  const MD = window.LubanMarkdown;
  const STORAGE_KEYS = {
    theme: 'dh_theme_agy',
    token: 'dh_bearer_token',
    activeChat: 'dh_active_chat_v2',
  };

  const ICON_SUN =
    '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/></svg>';
  const ICON_MOON =
    '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>';

  function makeDraftId() {
    return `web-${Math.random().toString(36).slice(2, 10)}`;
  }

  let state = null;

  function makeDraftChat(id = makeDraftId(), workspaceDir = '') {
    return {
      id,
      title: '新对话',
      source: 'web',
      startedAt: Date.now(),
      updatedAt: Date.now(),
      messageCount: 0,
      persisted: false,
      archived: false,
      loaded: true,
      workspaceDir: workspaceDir || (state && state.activeWorkspace) || '',
      messages: [],
    };
  }

  const initialDraft = makeDraftChat(localStorage.getItem(STORAGE_KEYS.activeChat) || makeDraftId());

  state = {
    token: localStorage.getItem(STORAGE_KEYS.token) || '',
    theme: localStorage.getItem(STORAGE_KEYS.theme) || 'light',
    activeTab: 'memory',
    chats: { [initialDraft.id]: initialDraft },
    activeChatId: initialDraft.id,
    workspaces: [],
    activeWorkspace: '',
    collapsedWorkspaces: {},
    statusData: null,
    providersData: null,
    selectedProviderId: null,
    memoryData: null,
    skillsList: [],
    isSending: false,
    abortController: null,
    slashMatches: [],
    slashIndex: 0,
    attachedPaths: [],
    attachedFiles: [],
    workspaceFilesCache: [],
  };

  function saveActiveChatId() {
    try {
      localStorage.setItem(STORAGE_KEYS.activeChat, state.activeChatId);
    } catch (_) {}
  }

  const $ = (id) => document.getElementById(id);

  // ---------- Theme & Toast & Modal ----------
  function applyTheme(theme) {
    state.theme = theme;
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem(STORAGE_KEYS.theme, theme);
    $('theme-btn').innerHTML = theme === 'dark' ? ICON_SUN : ICON_MOON;
  }

  function toast(message, type = 'info') {
    const el = document.createElement('div');
    el.className = `toast ${type}`;
    el.textContent = message;
    $('toast-container').appendChild(el);
    setTimeout(() => el.remove(), 3200);
  }

  function openModal({ title, bodyEl, footerButtons = [], wide = false }) {
    const dialog = $('modal-backdrop').querySelector('.modal');
    dialog.classList.toggle('modal-wide', Boolean(wide));
    $('modal-title').textContent = title;
    const body = $('modal-body');
    body.innerHTML = '';
    if (typeof bodyEl === 'string') {
      body.innerHTML = bodyEl;
    } else if (bodyEl) {
      body.appendChild(bodyEl);
    }
    const foot = $('modal-foot');
    foot.innerHTML = '';
    footerButtons.forEach((btnCfg) => {
      const btn = document.createElement('button');
      btn.className = `btn ${btnCfg.cls || ''}`;
      btn.textContent = btnCfg.label;
      btn.onclick = btnCfg.onClick;
      foot.appendChild(btn);
    });
    $('modal-backdrop').classList.add('open');
  }

  function closeModal() {
    $('modal-backdrop').classList.remove('open');
  }

  // ---------- API Helper & Formatters ----------
  function authHeaders(extra = {}) {
    const h = { ...extra };
    if (state.token.trim()) {
      h['Authorization'] = `Bearer ${state.token.trim()}`;
    }
    return h;
  }

  async function apiFetch(url, options = {}) {
    const res = await fetch(url, {
      ...options,
      headers: authHeaders(options.headers || {}),
    });
    const text = await res.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch (_) {
      data = { detail: text };
    }
    if (!res.ok) {
      const msg = data.detail || `HTTP ${res.status}`;
      if (res.status === 401) {
        updateConnPill(false, '未鉴权 (401)');
      }
      throw new Error(msg);
    }
    updateConnPill(true, '已连接');
    return data;
  }

  function updateConnPill(ok, text) {
    const pill = $('status-conn');
    pill.innerHTML = `<span class="pill-dot ${ok ? '' : 'err'}"></span><span>${MD.escapeHtml(text)}</span>`;
  }

  function fmtNum(n) {
    const num = Number(n || 0);
    if (num >= 1_000_000) return `${(num / 1_000_000).toFixed(2)}M`;
    if (num >= 1_000) return `${(num / 1_000).toFixed(1)}k`;
    return String(num);
  }

  function fmtTime(ts) {
    if (!ts) return '';
    try {
      const d = typeof ts === 'number' ? new Date(ts) : new Date(ts);
      if (Number.isNaN(d.getTime())) return String(ts);
      return d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
    } catch (_) {
      return '';
    }
  }

  const STOP_REASON_LABELS = {
    circuit_breaker: '已熔断',
    max_iterations: '步数上限',
    timeout: '已超时',
    cancelled: '已停止',
  };

  function fmtLatency(ms) {
    const val = Number(ms || 0);
    if (val <= 0) return '';
    if (val < 1000) return `${Math.round(val)}ms`;
    return `${(val / 1000).toFixed(1)}s`;
  }

  function tsToMs(ts) {
    if (!ts) return 0;
    if (typeof ts === 'number') return ts;
    const ms = Date.parse(ts);
    return Number.isNaN(ms) ? 0 : ms;
  }

  // ---------- Center Chat Rendering ----------
  function getActiveChat() {
    return window.DH.ensureActiveChat();
  }

  function getTimeGreeting() {
    const h = new Date().getHours();
    if (h < 6) return '夜深了';
    if (h < 12) return '早上好';
    if (h < 18) return '下午好';
    return '晚上好';
  }

  function renderMessages() {
    const chat = getActiveChat();
    $('active-chat-label').textContent = chat.title || '新对话';
    const container = $('messages');
    container.innerHTML = '';

    if (!chat.messages.length) {
      const welcome = document.createElement('div');
      welcome.className = 'welcome-card';
      welcome.innerHTML = `
        <img class="welcome-logo" src="/static/logo.png?v=39" alt="Luban" width="64" height="64" />
        <h2 class="welcome-title">${getTimeGreeting()}，今天想一起打造什么？</h2>
        <p class="welcome-sub">输入消息开始对话，或输入 <code>/</code> 呼出命令与技能</p>
      `;
      container.appendChild(welcome);
      return;
    }

    chat.messages.forEach((msg) => {
      container.appendChild(buildMessageRow(msg));
    });
    container.scrollTop = container.scrollHeight;
  }

  function buildMessageRow(msg, { animate = false } = {}) {
    const row = document.createElement('div');
    row.className = `msg-row ${msg.role}${animate ? ' msg-enter' : ''}`;

    const avatar = document.createElement('div');
    avatar.className = 'msg-avatar';
    if (msg.role === 'assistant') {
      avatar.innerHTML = '<img class="msg-avatar-logo" src="/static/logo.png?v=39" alt="Luban" width="28" height="28" />';
    } else {
      avatar.textContent = msg.role === 'user' ? '你' : '!';
    }

    const col = document.createElement('div');
    col.className = 'msg-col';

    row.appendChild(avatar);
    row.appendChild(col);
    syncMessageColumn(col, msg);
    return row;
  }

  function syncMessageColumn(col, msg) {
    if (msg.role === 'user') {
      if (msg.attachments && msg.attachments.length) {
        let attWrap = col.querySelector(':scope > .msg-attachments');
        if (!attWrap) {
          attWrap = document.createElement('div');
          attWrap.className = 'msg-attachments';
          col.insertBefore(attWrap, col.firstChild);
        }
        attWrap.innerHTML = msg.attachments
          .map((label) => `<span class="msg-att-chip">${MD.escapeHtml(label)}</span>`)
          .join('');
      }
      let bubble = col.querySelector(':scope > .msg-bubble');
      if (!bubble) {
        bubble = document.createElement('div');
        bubble.className = 'msg-bubble';
        col.appendChild(bubble);
      }
      bubble.textContent = msg.text || '';
      syncMessageFooter(col, msg);
      return;
    }

    if (msg.tools && msg.tools.length) {
      let stack = col.querySelector(':scope > .tools-stack');
      if (!stack) {
        stack = document.createElement('div');
        stack.className = 'tools-stack';
        col.insertBefore(stack, col.firstChild);
      }
      msg.tools.forEach((t, idx) => {
        let card = stack.children[idx];
        if (!card) {
          card = buildToolCard(t);
          stack.appendChild(card);
        } else {
          updateToolCard(card, t);
        }
      });
    }

    const hasText = Boolean(msg.text && msg.text.length > 0);
    const existingThinking = col.querySelector(':scope > .thinking-indicator');
    let bubble = col.querySelector(':scope > .msg-bubble');

    if (msg.streaming && !hasText) {
      if (bubble) bubble.remove();
      if (!msg.tools || !msg.tools.length) {
        if (!existingThinking) {
          const thinking = document.createElement('div');
          thinking.className = 'thinking-indicator';
          thinking.innerHTML =
            '<span class="thinking-dots"><span></span><span></span><span></span></span><span>思考中…</span>';
          col.appendChild(thinking);
        }
      } else if (existingThinking) {
        existingThinking.remove();
      }
    } else if (hasText || !msg.tools || !msg.tools.length) {
      if (existingThinking) existingThinking.remove();
      if (!bubble) {
        bubble = document.createElement('div');
        bubble.className = 'msg-bubble';
        const footer = col.querySelector(':scope > .msg-footer');
        col.insertBefore(bubble, footer || null);
      }
      const renderedHtml = MD.render(msg.text || '（空回复）');
      if (
        bubble.dataset.renderedText !== (msg.text || '') ||
        Boolean(msg.streaming) !== (bubble.dataset.streaming === '1')
      ) {
        bubble.innerHTML = renderedHtml + (msg.streaming ? '<span class="typing-cursor"></span>' : '');
        bubble.dataset.renderedText = msg.text || '';
        bubble.dataset.streaming = msg.streaming ? '1' : '0';
      }
    }

    syncMessageFooter(col, msg);
  }

  function syncMessageFooter(col, msg) {
    const existingFooter = col.querySelector(':scope > .msg-footer');
    if (msg.streaming) {
      if (existingFooter) existingFooter.remove();
      return;
    }
    if (existingFooter) return;
    const footer = document.createElement('div');
    footer.className = 'msg-footer';
    const timeSpan = document.createElement('span');
    timeSpan.textContent = fmtTime(msg.ts);
    footer.appendChild(timeSpan);
    if (msg.latencyMs > 0) {
      const latSpan = document.createElement('span');
      latSpan.textContent = fmtLatency(msg.latencyMs);
      footer.appendChild(latSpan);
    }
    const stopLabel = STOP_REASON_LABELS[msg.stopReason];
    if (stopLabel) {
      const stopSpan = document.createElement('span');
      stopSpan.textContent = stopLabel;
      footer.appendChild(stopSpan);
    }
    if (msg.text) {
      const copyBtn = document.createElement('button');
      copyBtn.className = 'msg-copy-link';
      copyBtn.textContent = '复制内容';
      copyBtn.onclick = () => copyText(msg.text, '已复制消息内容');
      footer.appendChild(copyBtn);
    }
    col.appendChild(footer);
  }

  function buildToolCard(tool) {
    const details = document.createElement('details');
    details.className = 'tool-card';
    updateToolCard(details, tool);
    return details;
  }

  function updateToolCard(details, tool) {
    const isDone = tool.status === 'done';
    const argsStr = typeof tool.args === 'string' ? tool.args : JSON.stringify(tool.args || {}, null, 2);
    const outStr = tool.result ? String(tool.result) : '';
    const sig = `${tool.name}|${tool.status}|${outStr.length}`;
    if (details.dataset.sig === sig) return;
    details.dataset.sig = sig;
    const wasOpen = details.open;
    details.innerHTML = `
      <summary>
        <span class="tool-name">⚙ ${MD.escapeHtml(tool.name || 'tool')}</span>
        <span class="tool-badge ${isDone ? 'done' : 'running'}">${isDone ? '完成' : '执行中...'}</span>
      </summary>
      <div class="tool-body">
        ${argsStr && argsStr !== '{}' ? `<div class="form-label">参数</div><pre class="tool-pre">${MD.escapeHtml(argsStr)}</pre>` : ''}
        ${outStr ? `<div class="form-label">输出</div><pre class="tool-pre">${MD.escapeHtml(outStr.slice(0, 4000))}</pre>` : ''}
      </div>
    `;
    details.open = wasOpen;
  }

  function scrollMessagesIfNearBottom(force = false) {
    const container = $('messages');
    if (!container) return;
    const gap = container.scrollHeight - container.scrollTop - container.clientHeight;
    if (force || gap < 140) {
      container.scrollTop = container.scrollHeight;
    }
  }

  async function copyText(text, okMsg = '已复制到剪贴板') {
    try {
      await navigator.clipboard.writeText(text);
      toast(okMsg, 'ok');
    } catch (_) {
      const ta = document.createElement('textarea');
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
      toast(okMsg, 'ok');
    }
  }

  document.addEventListener('click', (e) => {
    const btn = e.target.closest('.md-copy-btn');
    if (!btn) return;
    const raw = decodeURIComponent(btn.dataset.copy || '');
    copyText(raw, '代码已复制');
    btn.textContent = '已复制 ✓';
    setTimeout(() => {
      btn.textContent = '复制';
    }, 1500);
  });

  // ---------- Sending Chat & Smooth Zero-Flicker SSE ----------
  function setSendingUI(sending) {
    state.isSending = sending;
    $('send-btn').disabled = sending;
    $('stop-btn').style.display = sending ? 'inline-flex' : 'none';
  }

  async function sendChatMessage(rawText) {
    const text = (rawText ?? $('chat-input').value).trim();
    if (!text || state.isSending) return;

    const chat = getActiveChat();
    const wasEmpty = chat.messages.length === 0;
    if (wasEmpty && !text.startsWith('/')) {
      chat.title = text.slice(0, 24) + (text.length > 24 ? '…' : '');
      $('active-chat-label').textContent = chat.title;
    }
    const reqContextPaths = [...state.attachedPaths];
    const reqAttachedFiles = state.attachedFiles.map((f) => ({ name: f.name, content: f.content }));
    const attachmentLabels = [
      ...reqContextPaths.map((p) => (p.endsWith('/') ? `📁 ${p}` : `📄 ${p}`)),
      ...reqAttachedFiles.map((f) => `📎 ${f.name}`),
    ];
    if (reqContextPaths.length || reqAttachedFiles.length) {
      state.attachedPaths = [];
      state.attachedFiles = [];
      window.DH.renderAttachedContextBar();
    }

    const userMsg = { role: 'user', text, attachments: attachmentLabels, ts: Date.now() };
    const assistantMsg = { role: 'assistant', text: '', tools: [], ts: Date.now(), streaming: true };
    chat.messages.push(userMsg, assistantMsg);
    chat.updatedAt = Date.now();
    chat.messageCount = chat.messages.length;

    $('chat-input').value = '';
    window.DH.autoResizeInput();
    window.DH.closeSlashMenu();
    window.DH.renderSidebar();

    const container = $('messages');
    const welcome = container.querySelector('.welcome-card');
    if (welcome) welcome.remove();
    container.appendChild(buildMessageRow(userMsg, { animate: true }));
    const assistantRow = buildMessageRow(assistantMsg, { animate: true });
    const assistantCol = assistantRow.querySelector('.msg-col');
    container.appendChild(assistantRow);
    scrollMessagesIfNearBottom(true);

    setSendingUI(true);
    state.abortController = new AbortController();

    let rafPending = false;
    const scheduleAssistantPatch = () => {
      if (rafPending) return;
      rafPending = true;
      const run = () => {
        rafPending = false;
        syncMessageColumn(assistantCol, assistantMsg);
        scrollMessagesIfNearBottom(false);
      };
      if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(run);
      } else {
        run();
      }
    };

    try {
      const res = await fetch('/v1/chat', {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({
          chat_id: chat.id,
          text,
          stream: true,
          context_paths: reqContextPaths,
          attached_files: reqAttachedFiles,
          workspace_dir: chat.workspaceDir || state.activeWorkspace || undefined,
        }),
        signal: state.abortController.signal,
      });
      if (!res.ok) {
        const errText = await res.text();
        throw new Error(errText || `HTTP ${res.status}`);
      }
      updateConnPill(true, '已连接');

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const frames = buffer.split(/\r?\n\r?\n/);
        buffer = frames.pop() || '';

        let changed = false;
        for (const frame of frames) {
          const lines = frame.split(/\r?\n/);
          const eventLine = lines.find((l) => l.startsWith('event:'));
          const eventName = eventLine ? eventLine.slice(6).trim() : '';
          const dataLine = lines
            .filter((l) => l.startsWith('data:'))
            .map((l) => l.slice(5).trim())
            .join('\n');
          if (!dataLine) continue;
          let ev;
          try {
            ev = JSON.parse(dataLine);
          } catch (_) {
            continue;
          }
          const evType = eventName || ev.type || '';
          if (evType === 'delta' || evType === 'text_delta') {
            assistantMsg.text += ev.text || '';
            changed = true;
          } else if (evType === 'tool_start' || evType === 'tool_call_start') {
            assistantMsg.tools.push({
              call_id: ev.call_id,
              name: ev.name,
              args: ev.args,
              status: 'running',
              result: '',
            });
            changed = true;
          } else if (evType === 'tool_result' || evType === 'tool_call_result') {
            const target =
              assistantMsg.tools.find((t) => ev.call_id && t.call_id === ev.call_id) ||
              [...assistantMsg.tools].reverse().find((t) => t.name === ev.name && t.status === 'running');
            if (target) {
              target.status = 'done';
              target.result = ev.content || '';
              changed = true;
            }
          } else if (evType === 'status') {
            if (ev.message) toast(ev.message, 'info');
          } else if (evType === 'done') {
            const finalText = ev.text || ev.reply || '';
            const isGuardStop =
              ev.stop_reason === 'circuit_breaker' ||
              ev.stop_reason === 'max_iterations' ||
              ev.stop_reason === 'timeout';
            if (finalText) {
              if (!assistantMsg.text) {
                assistantMsg.text = finalText;
                changed = true;
              } else if (isGuardStop && !assistantMsg.text.includes(finalText)) {
                assistantMsg.text += `\n\n${finalText}`;
                changed = true;
              }
            }
            if (typeof ev.latency_ms === 'number' && ev.latency_ms > 0) {
              assistantMsg.latencyMs = ev.latency_ms;
            }
            if (ev.stop_reason) {
              assistantMsg.stopReason = ev.stop_reason;
            }
            if (typeof ev.tool_calls === 'number') {
              assistantMsg.toolCalls = ev.tool_calls;
            }
          } else if (evType === 'error') {
            const errMsg = ev.error || '未知错误';
            if (!assistantMsg.text.includes(errMsg)) {
              assistantMsg.text += `\n\n> ⚠️ 错误：${errMsg}`;
              changed = true;
            }
          }
        }
        if (changed) {
          scheduleAssistantPatch();
        }
      }
      assistantMsg.streaming = false;
      chat.persisted = true;
      syncMessageColumn(assistantCol, assistantMsg);
      scrollMessagesIfNearBottom(false);
    } catch (err) {
      assistantMsg.streaming = false;
      if (err.name === 'AbortError') {
        assistantMsg.text = assistantMsg.text || '（已停止生成）';
        if (!assistantMsg.stopReason) assistantMsg.stopReason = 'cancelled';
      } else {
        assistantMsg.text = `> ⚠️ 请求失败：${err.message}`;
        toast(`发送失败：${err.message}`, 'err');
      }
      syncMessageColumn(assistantCol, assistantMsg);
      scrollMessagesIfNearBottom(true);
    } finally {
      state.abortController = null;
      setSendingUI(false);
      refreshAll();
    }
  }

  async function stopActiveTurn() {
    const chat = getActiveChat();
    if (state.abortController) {
      state.abortController.abort();
    }
    try {
      await apiFetch('/v1/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ chat_id: chat.id, text: '/stop', stream: false }),
      });
      toast('已发送停止请求', 'info');
    } catch (_) {}
  }

  // ---------- Data Loaders & Auth ----------
  function renderInspector() {
    if (window.DH && window.DH._renderInspector) window.DH._renderInspector();
  }

  async function loadStatus() {
    try {
      state.statusData = await apiFetch('/v1/status');
      const modelBtn = $('status-model');
      const fullSpec = state.statusData.model || '';
      const labelEl = modelBtn.querySelector('.model-selector-label');
      const shortLabel = window.DH.shortModelLabel(fullSpec);
      if (labelEl) {
        labelEl.textContent = shortLabel;
      } else {
        modelBtn.textContent = shortLabel;
      }
      modelBtn.title = `当前模型：${fullSpec}（点击快速切换）`;
      window.DH.renderApprovalPill(state.statusData.approval_mode);
      const u = state.statusData.usage || {};
      $('status-usage').textContent = `in ${fmtNum(u.input_tokens)} / out ${fmtNum(u.output_tokens)}`;
    } catch (_) {}
  }

  async function loadProviders() {
    try {
      state.providersData = await apiFetch('/v1/providers');
    } catch (_) {}
  }

  async function loadMemory() {
    try {
      state.memoryData = await apiFetch('/v1/memory');
    } catch (_) {}
  }

  async function loadSkills() {
    try {
      const data = await apiFetch('/v1/skills');
      state.skillsList = data.skills || [];
    } catch (_) {}
  }

  function workspaceBasename(pathStr) {
    if (!pathStr) return '';
    const cleaned = String(pathStr).replace(/[\\/]+$/, '');
    const parts = cleaned.split(/[\\/]/);
    return parts[parts.length - 1] || cleaned;
  }

  function updateActiveWorkspaceLabel() {
    const el = $('active-workspace-label');
    if (!el) return;
    const active = state.activeWorkspace || '';
    if (!active) {
      el.style.display = 'none';
      return;
    }
    const ws = (state.workspaces || []).find((w) => w.path === active);
    const name = (ws && ws.name) || workspaceBasename(active);
    el.style.display = 'inline-flex';
    el.title = `当前工作目录：${active}（点击打开或切换项目）`;
    el.innerHTML = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg><span>${MD.escapeHtml(name)}</span>`;
  }

  async function loadWorkspaces() {
    try {
      const data = await apiFetch('/v1/workspaces');
      state.workspaces = data.workspaces || [];
      state.activeWorkspace = data.active || '';
      Object.values(state.chats).forEach((c) => {
        if (!c.persisted && !c.workspaceDir && state.activeWorkspace) {
          c.workspaceDir = state.activeWorkspace;
        }
      });
      updateActiveWorkspaceLabel();
    } catch (_) {}
  }

  async function switchWorkspace(path, { silent = false } = {}) {
    if (!path) return false;
    try {
      const data = await apiFetch('/v1/workspaces/active', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path }),
      });
      state.workspaces = data.workspaces || state.workspaces;
      state.activeWorkspace = data.active || path;
      state.workspaceFilesCache = [];
      state.attachedPaths = [];
      if (window.DH.renderAttachedContextBar) {
        window.DH.renderAttachedContextBar();
      }
      updateActiveWorkspaceLabel();
      await loadStatus();
      if (window.DH.renderSidebar) {
        window.DH.renderSidebar();
      }
      if (!silent) {
        toast(`已切换项目：${workspaceBasename(state.activeWorkspace)}`, 'ok');
      }
      return true;
    } catch (err) {
      toast(`切换项目失败：${err.message}`, 'err');
      return false;
    }
  }

  async function refreshAll() {
    await loadWorkspaces();
    await Promise.all([
      loadStatus(),
      loadProviders(),
      loadMemory(),
      loadSkills(),
      window.DH.loadThreads(),
    ]);
    renderInspector();
  }

  function openAuthModal() {
    const wrap = document.createElement('div');
    wrap.className = 'form-grid';
    wrap.innerHTML = `
      <div class="form-label">若服务端设置了 LUBAN_WEB_TOKEN，请在此输入（仅保存在当前浏览器 localStorage）。</div>
      <input id="modal-token-input" class="input" type="password" placeholder="留空表示无鉴权" />
    `;
    const inp = wrap.querySelector('#modal-token-input');
    inp.value = state.token;
    openModal({
      title: '配置 Gateway Bearer Token',
      bodyEl: wrap,
      footerButtons: [
        { label: '取消', onClick: closeModal },
        {
          label: '保存并重新连接',
          cls: 'btn-primary',
          onClick: async () => {
            state.token = inp.value.trim();
            localStorage.setItem(STORAGE_KEYS.token, state.token);
            closeModal();
            await refreshAll();
            toast('Token 已更新', 'ok');
          },
        },
      ],
    });
  }

  // ---------- Event Wiring & Bootstrap ----------
  function initEvents() {
    applyTheme(state.theme);

    $('theme-btn').onclick = () => applyTheme(state.theme === 'dark' ? 'light' : 'dark');
    $('refresh-all-btn').onclick = async () => {
      await refreshAll();
      toast('面板已刷新', 'ok');
    };

    $('toggle-left-btn').onclick = () => {
      $('workspace').classList.toggle('hide-left');
      $('toggle-left-btn').classList.toggle('active');
    };
    $('toggle-right-btn').onclick = () => {
      $('workspace').classList.toggle('hide-right');
      $('toggle-right-btn').classList.toggle('active');
    };

    $('add-context-btn').onclick = (e) => {
      e.stopPropagation();
      window.DH.toggleContextPopover();
    };
    const fileInp = $('context-file-input');
    if (fileInp) {
      fileInp.onchange = () => window.DH.handleLocalFileUpload(fileInp.files);
    }
    $('status-model').onclick = (e) => {
      e.stopPropagation();
      window.DH.toggleQuickModelMenu();
    };
    $('model-cfg-btn').onclick = () => window.DH.openProviderStudioModal();
    $('status-approval').onclick = (e) => {
      e.stopPropagation();
      window.DH.toggleSecurityPopover();
    };

    document.addEventListener('click', (e) => {
      window.DH.handleSidebarOutsideClick(e.target);
      window.DH.handlePopoverOutsideClick(e.target);
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        window.DH.closeChatContextMenu();
        window.DH.closeAllPopovers();
      }
    });

    $('modal-close').onclick = closeModal;
    $('modal-backdrop').onclick = (e) => {
      if (e.target === $('modal-backdrop')) closeModal();
    };

    $('new-chat-btn').onclick = () => window.DH.createNewChat();
    $('sidebar-filter').oninput = () => window.DH.renderSidebar();
    const wsLabel = $('active-workspace-label');
    if (wsLabel) {
      wsLabel.onclick = () => {
        if (window.DH.openFolderPickerModal) window.DH.openFolderPickerModal();
      };
    }

    document.querySelectorAll('.tab').forEach((tab) => {
      tab.onclick = () => {
        document.querySelectorAll('.tab').forEach((t) => t.classList.remove('active'));
        tab.classList.add('active');
        state.activeTab = tab.dataset.tab;
        renderInspector();
      };
    });

    $('send-btn').onclick = () => sendChatMessage();
    $('stop-btn').onclick = stopActiveTurn;

    const input = $('chat-input');
    input.addEventListener('input', () => {
      window.DH.autoResizeInput();
      window.DH.updateSlashMenu();
    });
    input.addEventListener('keydown', (e) => {
      if (state.slashMatches.length) {
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          e.preventDefault();
          const dir = e.key === 'ArrowDown' ? 1 : -1;
          state.slashIndex = (state.slashIndex + dir + state.slashMatches.length) % state.slashMatches.length;
          $('slash-menu').querySelectorAll('.slash-item').forEach((el, idx) => {
            el.classList.toggle('active', idx === state.slashIndex);
          });
          return;
        }
        if (e.key === 'Tab' || (e.key === 'Enter' && !e.shiftKey)) {
          e.preventDefault();
          const chosen = state.slashMatches[state.slashIndex];
          if (chosen) {
            input.value = chosen.cmd + (e.key === 'Tab' ? ' ' : '');
            window.DH.closeSlashMenu();
            if (e.key === 'Enter') sendChatMessage();
          }
          return;
        }
        if (e.key === 'Escape') {
          window.DH.closeSlashMenu();
          return;
        }
      }
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        sendChatMessage();
      }
    });
  }

  window.DH = {
    $,
    MD,
    state,
    apiFetch,
    toast,
    openModal,
    closeModal,
    makeDraftChat,
    saveActiveChatId,
    tsToMs,
    openAuthModal,
    fmtNum,
    fmtTime,
    renderMessages,
    loadMemory,
    loadSkills,
    loadStatus,
    loadProviders,
    loadWorkspaces,
    switchWorkspace,
    updateActiveWorkspaceLabel,
    workspaceBasename,
    refreshAll,
    renderInspector: () => window.DH._renderInspector && window.DH._renderInspector(),
    openSessionTranscriptModal: (sid) =>
      window.DH._openSessionTranscriptModal && window.DH._openSessionTranscriptModal(sid),
    openProviderStudioModal: () =>
      window.DH._openProviderStudioModal && window.DH._openProviderStudioModal(),
    renderSystemTab: (el) => window.DH._renderSystemTab && window.DH._renderSystemTab(el),
  };

  window.addEventListener('DOMContentLoaded', () => {
    initEvents();
    window.DH.renderSidebar();
    renderMessages();
    refreshAll();
  });
})();
