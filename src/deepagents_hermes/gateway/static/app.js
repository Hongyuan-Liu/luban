/* DeepAgents-Hermes Workbench Client */
(function () {
  'use strict';

  const MD = window.HermesMarkdown;
  const STORAGE_KEYS = {
    theme: 'dh_theme',
    token: 'dh_bearer_token',
    chats: 'dh_local_chats_v1',
    activeChat: 'dh_active_chat_v1',
  };

  const SLASH_COMMANDS = [
    { cmd: '/new', desc: '开启新上下文线程并归档当前段' },
    { cmd: '/resume', desc: '查看并恢复最近的历史会话（/resume 1 或 /resume last）' },
    { cmd: '/compress', desc: '压缩当前对话历史并切分归档' },
    { cmd: '/usage', desc: '查看当前会话与历史累计 Token 用量' },
    { cmd: '/undo', desc: '撤销上一轮对话状态' },
    { cmd: '/retry', desc: '重发刚才被撤销的问题' },
    { cmd: '/skills', desc: '列出全部可用内置与用户技能' },
    { cmd: '/stop', desc: '取消当前正在执行的轮次' },
    { cmd: '/help', desc: '显示可用斜杠命令说明' },
  ];

  const QUICK_PROMPTS = [
    {
      title: '🧠 检查当前记忆与画像',
      desc: '让 Agent 总结已保存的长期记忆与用户偏好',
      prompt: '请总结你目前记住的关于我以及当前项目的长期记忆。',
    },
    {
      title: '🛠️ 查看已装配技能',
      desc: '列出所有可用技能并说明何时触发',
      prompt: '/skills',
    },
    {
      title: '📊 查看 Token 与缓存统计',
      desc: '检查当前会话与历史归档的 Token 消耗',
      prompt: '/usage',
    },
    {
      title: '📁 分析当前工作区结构',
      desc: '调用只读工具浏览项目文件并给出架构概览',
      prompt: '请列出当前工作区的主要目录结构，并用表格简要说明各模块职责。',
    },
  ];

  const PROTOCOL_LABELS = {
    openai: 'OpenAI 兼容',
    anthropic: 'Anthropic',
    google_genai: 'Google Gemini',
  };

  const state = {
    token: localStorage.getItem(STORAGE_KEYS.token) || '',
    theme: localStorage.getItem(STORAGE_KEYS.theme) || 'dark',
    activeTab: 'memory',
    chats: loadLocalChats(),
    activeChatId: localStorage.getItem(STORAGE_KEYS.activeChat) || 'web-default',
    archivedSessions: [],
    statusData: null,
    providersData: null,
    selectedProviderId: null,
    memoryData: null,
    skillsList: [],
    isSending: false,
    abortController: null,
    slashMatches: [],
    slashIndex: 0,
  };

  if (!state.chats[state.activeChatId]) {
    state.chats[state.activeChatId] = {
      id: state.activeChatId,
      title: '默认对话',
      createdAt: Date.now(),
      messages: [],
    };
    saveLocalChats();
  }

  function loadLocalChats() {
    try {
      const parsed = JSON.parse(localStorage.getItem(STORAGE_KEYS.chats) || '{}');
      if (parsed && typeof parsed === 'object') return parsed;
    } catch (_) {}
    return {};
  }

  function saveLocalChats() {
    try {
      localStorage.setItem(STORAGE_KEYS.chats, JSON.stringify(state.chats));
      localStorage.setItem(STORAGE_KEYS.activeChat, state.activeChatId);
    } catch (_) {}
  }

  const $ = (id) => document.getElementById(id);

  // ---------- Theme & Toast & Modal ----------
  function applyTheme(theme) {
    state.theme = theme;
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem(STORAGE_KEYS.theme, theme);
    $('theme-btn').textContent = theme === 'dark' ? '☀️' : '🌙';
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

  // ---------- API Helper ----------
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

  // ---------- Sidebar (Local Chats + Archived Sessions) ----------
  function renderSidebar() {
    const container = $('session-list');
    const q = ($('sidebar-filter').value || '').trim().toLowerCase();
    container.innerHTML = '';

    const localLabel = document.createElement('div');
    localLabel.className = 'sidebar-section-label';
    localLabel.textContent = 'Web 工作台对话';
    container.appendChild(localLabel);

    const localList = Object.values(state.chats).sort((a, b) => (b.updatedAt || b.createdAt || 0) - (a.updatedAt || a.createdAt || 0));
    localList
      .filter((c) => !q || c.title.toLowerCase().includes(q) || c.id.toLowerCase().includes(q))
      .forEach((chat) => {
        const el = document.createElement('div');
        el.className = `chat-item ${chat.id === state.activeChatId ? 'active' : ''}`;
        el.innerHTML = `
          <div class="chat-item-top">
            <span class="chat-item-title">${MD.escapeHtml(chat.title)}</span>
            <span class="badge">${chat.messages.length}</span>
          </div>
          <div class="chat-item-meta">
            <span>${MD.escapeHtml(chat.id)}</span>
            <span>${fmtTime(chat.updatedAt || chat.createdAt)}</span>
          </div>
        `;
        el.onclick = () => {
          state.activeChatId = chat.id;
          saveLocalChats();
          renderSidebar();
          renderMessages();
        };
        container.appendChild(el);
      });

    if (state.archivedSessions.length > 0) {
      const archLabel = document.createElement('div');
      archLabel.className = 'sidebar-section-label';
      archLabel.textContent = '最近归档会话 (只读预览)';
      container.appendChild(archLabel);

      state.archivedSessions
        .filter((s) => !q || (s.title || '').toLowerCase().includes(q) || (s.session_id || '').toLowerCase().includes(q))
        .slice(0, 15)
        .forEach((sess) => {
          const el = document.createElement('div');
          el.className = 'chat-item';
          el.innerHTML = `
            <div class="chat-item-top">
              <span class="chat-item-title">${MD.escapeHtml(sess.title || sess.session_id)}</span>
              <span class="badge">${MD.escapeHtml(sess.source || 'cli')}</span>
            </div>
            <div class="chat-item-meta">
              <span>${sess.message_count || 0} 条消息</span>
              <span>${fmtTime(sess.started_at)}</span>
            </div>
          `;
          el.onclick = () => window.DH.openSessionTranscriptModal(sess.session_id);
          container.appendChild(el);
        });
    }
  }

  function createNewChat() {
    const shortId = Math.random().toString(36).slice(2, 8);
    const id = `web-${shortId}`;
    state.chats[id] = {
      id,
      title: `新对话 ${shortId}`,
      createdAt: Date.now(),
      updatedAt: Date.now(),
      messages: [],
    };
    state.activeChatId = id;
    saveLocalChats();
    renderSidebar();
    renderMessages();
    $('chat-input').focus();
  }

  // ---------- Center Chat Rendering ----------
  function getActiveChat() {
    return state.chats[state.activeChatId];
  }

  function renderMessages() {
    const chat = getActiveChat();
    $('active-chat-label').textContent = `${chat.title} (${chat.id})`;
    const container = $('messages');
    container.innerHTML = '';

    if (!chat.messages.length) {
      const welcome = document.createElement('div');
      welcome.className = 'welcome-card';
      welcome.innerHTML = `
        <div class="welcome-badge">DeepAgents-Hermes Workbench</div>
        <h2 class="welcome-title">今天想一起构建或探索什么？</h2>
        <p class="welcome-sub">
          支持实时 SSE 流式输出、Markdown 与代码高亮、可折叠工具调用时间线，以及右侧实时记忆 / 技能 / FTS5 归档 / 定时任务管理。
        </p>
        <div class="prompt-grid">
          ${QUICK_PROMPTS.map(
            (p, idx) => `
            <div class="prompt-card" data-pidx="${idx}">
              <div class="prompt-card-title">${MD.escapeHtml(p.title)}</div>
              <div class="prompt-card-desc">${MD.escapeHtml(p.desc)}</div>
            </div>`
          ).join('')}
        </div>
      `;
      welcome.querySelectorAll('.prompt-card').forEach((card) => {
        card.onclick = () => {
          const item = QUICK_PROMPTS[Number(card.dataset.pidx)];
          if (item) sendChatMessage(item.prompt);
        };
      });
      container.appendChild(welcome);
      return;
    }

    chat.messages.forEach((msg) => {
      container.appendChild(buildMessageRow(msg));
    });
    container.scrollTop = container.scrollHeight;
  }

  function buildMessageRow(msg) {
    const row = document.createElement('div');
    row.className = `msg-row ${msg.role}`;

    const avatar = document.createElement('div');
    avatar.className = 'msg-avatar';
    avatar.textContent = msg.role === 'user' ? '你' : msg.role === 'assistant' ? 'H' : '!';

    const col = document.createElement('div');
    col.className = 'msg-col';

    if (msg.tools && msg.tools.length) {
      const stack = document.createElement('div');
      stack.className = 'tools-stack';
      msg.tools.forEach((t) => {
        stack.appendChild(buildToolCard(t));
      });
      col.appendChild(stack);
    }

    const bubble = document.createElement('div');
    bubble.className = 'msg-bubble';
    if (msg.role === 'user') {
      bubble.textContent = msg.text || '';
    } else {
      bubble.innerHTML = MD.render(msg.text || (msg.streaming ? '' : '（空回复）'));
      if (msg.streaming) {
        const cursor = document.createElement('span');
        cursor.className = 'typing-cursor';
        bubble.appendChild(cursor);
      }
    }
    col.appendChild(bubble);

    const footer = document.createElement('div');
    footer.className = 'msg-footer';
    const timeSpan = document.createElement('span');
    timeSpan.textContent = fmtTime(msg.ts);
    footer.appendChild(timeSpan);
    if (msg.text) {
      const copyBtn = document.createElement('button');
      copyBtn.className = 'msg-copy-link';
      copyBtn.textContent = '复制内容';
      copyBtn.onclick = () => copyText(msg.text, '已复制消息内容');
      footer.appendChild(copyBtn);
    }
    col.appendChild(footer);

    row.appendChild(avatar);
    row.appendChild(col);
    return row;
  }

  function buildToolCard(tool) {
    const details = document.createElement('details');
    details.className = 'tool-card';
    const isDone = tool.status === 'done';
    const argsStr = typeof tool.args === 'string' ? tool.args : JSON.stringify(tool.args || {}, null, 2);
    const outStr = tool.result ? String(tool.result) : '';
    details.innerHTML = `
      <summary>
        <span class="tool-name">⚙ ${MD.escapeHtml(tool.name || 'tool')}</span>
        <span class="tool-badge ${isDone ? 'done' : 'running'}">${isDone ? '完成' : '执行中...'}</span>
      </summary>
      <div class="tool-body">
        <div class="form-label">参数</div>
        <pre class="tool-pre">${MD.escapeHtml(argsStr)}</pre>
        ${outStr ? `<div class="form-label">输出</div><pre class="tool-pre">${MD.escapeHtml(outStr.slice(0, 4000))}</pre>` : ''}
      </div>
    `;
    return details;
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

  // Event delegation for code block copy buttons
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

  // ---------- Sending Chat & SSE ----------
  function setSendingUI(sending) {
    state.isSending = sending;
    $('send-btn').disabled = sending;
    $('stop-btn').style.display = sending ? 'inline-flex' : 'none';
  }

  async function sendChatMessage(rawText) {
    const text = (rawText ?? $('chat-input').value).trim();
    if (!text || state.isSending) return;

    const chat = getActiveChat();
    if (!chat.messages.length && !text.startsWith('/')) {
      chat.title = text.slice(0, 22) + (text.length > 22 ? '…' : '');
    }
    chat.messages.push({ role: 'user', text, ts: Date.now() });
    chat.updatedAt = Date.now();
    $('chat-input').value = '';
    autoResizeInput();
    closeSlashMenu();

    const assistantMsg = { role: 'assistant', text: '', tools: [], ts: Date.now(), streaming: true };
    chat.messages.push(assistantMsg);
    saveLocalChats();
    renderSidebar();
    renderMessages();

    setSendingUI(true);
    const useStream = $('stream-toggle').checked;
    state.abortController = new AbortController();

    try {
      if (!useStream) {
        const data = await apiFetch('/v1/chat', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ chat_id: chat.id, text, stream: false }),
          signal: state.abortController.signal,
        });
        assistantMsg.text = data.reply || '（空回复）';
        assistantMsg.streaming = false;
        saveLocalChats();
        renderMessages();
      } else {
        const res = await fetch('/v1/chat', {
          method: 'POST',
          headers: authHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({ chat_id: chat.id, text, stream: true }),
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
          const frames = buffer.split('\n\n');
          buffer = frames.pop() || '';

          for (const frame of frames) {
            const dataLine = frame
              .split('\n')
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
            if (ev.type === 'text_delta') {
              assistantMsg.text += ev.text || '';
            } else if (ev.type === 'tool_call_start') {
              assistantMsg.tools.push({
                call_id: ev.call_id,
                name: ev.name,
                args: ev.args,
                status: 'running',
                result: '',
              });
            } else if (ev.type === 'tool_call_result') {
              const target =
                assistantMsg.tools.find((t) => ev.call_id && t.call_id === ev.call_id) ||
                [...assistantMsg.tools].reverse().find((t) => t.name === ev.name && t.status === 'running');
              if (target) {
                target.status = 'done';
                target.result = ev.content || '';
              }
            } else if (ev.type === 'status') {
              if (ev.message) toast(ev.message, 'info');
            } else if (ev.type === 'done') {
              if (!assistantMsg.text && ev.reply) {
                assistantMsg.text = ev.reply;
              }
            } else if (ev.type === 'error') {
              assistantMsg.text += `\n\n> ⚠️ 错误：${ev.error}`;
            }
          }
          renderMessages();
        }
        assistantMsg.streaming = false;
        saveLocalChats();
        renderMessages();
      }
    } catch (err) {
      assistantMsg.streaming = false;
      if (err.name === 'AbortError') {
        assistantMsg.text = assistantMsg.text || '（已停止生成）';
      } else {
        assistantMsg.text = `> ⚠️ 请求失败：${err.message}`;
        toast(`发送失败：${err.message}`, 'err');
      }
      saveLocalChats();
      renderMessages();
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

  // ---------- Slash Command Autocomplete ----------
  function getSlashCatalog() {
    const skillCmds = (state.skillsList || []).map((s) => ({
      cmd: `/${s.name}`,
      desc: `[技能] ${s.description || ''}`,
    }));
    return [...SLASH_COMMANDS, ...skillCmds];
  }

  function updateSlashMenu() {
    const val = $('chat-input').value;
    if (!val.startsWith('/') || val.includes('\n') || val.includes(' ')) {
      closeSlashMenu();
      return;
    }
    const q = val.toLowerCase();
    state.slashMatches = getSlashCatalog().filter((item) => item.cmd.toLowerCase().startsWith(q));
    state.slashIndex = 0;
    if (!state.slashMatches.length) {
      closeSlashMenu();
      return;
    }
    const menu = $('slash-menu');
    menu.innerHTML = state.slashMatches
      .map(
        (item, idx) => `
      <div class="slash-item ${idx === 0 ? 'active' : ''}" data-sidx="${idx}">
        <span class="slash-cmd">${MD.escapeHtml(item.cmd)}</span>
        <span class="slash-desc">${MD.escapeHtml(item.desc)}</span>
      </div>`
      )
      .join('');
    menu.querySelectorAll('.slash-item').forEach((el) => {
      el.onclick = () => {
        const chosen = state.slashMatches[Number(el.dataset.sidx)];
        if (chosen) {
          $('chat-input').value = chosen.cmd + ' ';
          closeSlashMenu();
          $('chat-input').focus();
        }
      };
    });
    menu.classList.add('open');
  }

  function closeSlashMenu() {
    $('slash-menu').classList.remove('open');
    state.slashMatches = [];
  }

  function autoResizeInput() {
    const ta = $('chat-input');
    ta.style.height = 'auto';
    ta.style.height = `${Math.min(ta.scrollHeight, 180)}px`;
  }

  function renderInspector() {
    if (window.DH && window.DH._renderInspector) window.DH._renderInspector();
  }

  // ---------- Data Loaders ----------
  async function loadStatus() {
    try {
      state.statusData = await apiFetch('/v1/status');
      $('status-model').textContent = state.statusData.model;
      $('status-approval').textContent = state.statusData.approval_mode;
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

  async function loadSessions() {
    try {
      const data = await apiFetch('/v1/sessions/search?limit=15');
      state.archivedSessions = data.sessions || [];
      renderSidebar();
    } catch (_) {}
  }

  async function refreshAll() {
    await Promise.all([loadStatus(), loadProviders(), loadMemory(), loadSkills(), loadSessions()]);
    renderInspector();
  }

  // ---------- Event Wiring ----------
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

    $('status-model').onclick = () => window.DH.openProviderStudioModal();
    $('model-cfg-btn').onclick = () => window.DH.openProviderStudioModal();

    $('auth-btn').onclick = () => {
      const wrap = document.createElement('div');
      wrap.className = 'form-grid';
      wrap.innerHTML = `
        <div class="form-label">若 Gateway 配置了 Bearer Token，请在此输入（仅保存在当前浏览器 localStorage）。</div>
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
    };

    $('modal-close').onclick = closeModal;
    $('modal-backdrop').onclick = (e) => {
      if (e.target === $('modal-backdrop')) closeModal();
    };

    $('new-chat-btn').onclick = createNewChat;
    $('sidebar-filter').oninput = renderSidebar;

    document.querySelectorAll('[data-slash]').forEach((btn) => {
      btn.onclick = () => sendChatMessage(btn.dataset.slash);
    });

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
      autoResizeInput();
      updateSlashMenu();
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
            closeSlashMenu();
            if (e.key === 'Enter') sendChatMessage();
          }
          return;
        }
        if (e.key === 'Escape') {
          closeSlashMenu();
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
    fmtNum,
    fmtTime,
    loadMemory,
    loadSkills,
    loadStatus,
    loadProviders,
    refreshAll,
    renderInspector: () => window.DH._renderInspector && window.DH._renderInspector(),
    openSessionTranscriptModal: (sid) => window.DH._openSessionTranscriptModal && window.DH._openSessionTranscriptModal(sid),
    openProviderStudioModal: () => window.DH._openProviderStudioModal && window.DH._openProviderStudioModal(),
    renderSystemTab: (el) => window.DH._renderSystemTab && window.DH._renderSystemTab(el),
  };

  window.addEventListener('DOMContentLoaded', () => {
    initEvents();
    renderSidebar();
    renderMessages();
    refreshAll();
  });
})();
