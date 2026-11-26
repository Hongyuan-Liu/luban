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
    cronJobs: [],
    sessionQuery: '',
    sessionSearchResult: null,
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
          el.onclick = () => openSessionTranscriptModal(sess.session_id);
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

  // ---------- Right Inspector Rendering ----------
  function renderInspector() {
    const body = $('inspector-body');
    body.innerHTML = '';
    if (state.activeTab === 'memory') renderMemoryTab(body);
    else if (state.activeTab === 'skills') renderSkillsTab(body);
    else if (state.activeTab === 'sessions') renderSessionsTab(body);
    else if (state.activeTab === 'cron') renderCronTab(body);
    else if (state.activeTab === 'system') renderSystemTab(body);
  }

  function renderMemoryTab(container) {
    const mem = state.memoryData;
    if (!mem) {
      container.innerHTML = '<div class="empty-note">加载记忆中...</div>';
      return;
    }

    // Add memory form card
    const addCard = document.createElement('div');
    addCard.className = 'card';
    addCard.innerHTML = `
      <div class="card-head">
        <span class="card-title">＋ 新增长期记忆</span>
        <span class="badge ${mem.enabled ? 'badge-user' : 'badge-warn'}">${mem.enabled ? '已启用' : '已关闭'}</span>
      </div>
      <div class="form-grid">
        <div class="form-row">
          <select id="mem-add-target" class="select" style="width:130px;">
            <option value="memory">MEMORY.md</option>
            <option value="user">USER.md</option>
          </select>
          <button id="mem-add-submit" class="btn btn-primary" style="flex:1;">写入记忆</button>
        </div>
        <textarea id="mem-add-content" class="textarea" rows="2" placeholder="输入简洁的事实、偏好或环境约定（经过安全扫描与文件锁保护）..."></textarea>
      </div>
    `;
    container.appendChild(addCard);
    addCard.querySelector('#mem-add-submit').onclick = async () => {
      const target = addCard.querySelector('#mem-add-target').value;
      const content = addCard.querySelector('#mem-add-content').value.trim();
      if (!content) return toast('请输入记忆内容', 'err');
      try {
        state.memoryData = await apiFetch('/v1/memory', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ target, content }),
        });
        toast('记忆已保存', 'ok');
        renderInspector();
      } catch (err) {
        toast(`写入失败：${err.message}`, 'err');
      }
    };

    // Sections for MEMORY.md & USER.md
    [
      { key: 'memory', label: 'MEMORY.md（项目与环境笔记）', data: mem.memory },
      { key: 'user', label: 'USER.md（用户画像与偏好）', data: mem.user },
    ].forEach(({ key, label, data }) => {
      const pct = data.char_limit ? Math.min(100, Math.round((data.char_count / data.char_limit) * 100)) : 0;
      const fillCls = pct >= 90 ? 'err' : pct >= 70 ? 'warn' : '';
      const card = document.createElement('div');
      card.className = 'card';
      card.innerHTML = `
        <div class="card-head">
          <span class="card-title">${label}</span>
          <span class="badge">${data.char_count} / ${data.char_limit} 字符 (${pct}%)</span>
        </div>
        <div class="progress-track"><div class="progress-fill ${fillCls}" style="width:${pct}%"></div></div>
      `;

      if (!data.entries.length) {
        const empty = document.createElement('div');
        empty.className = 'empty-note';
        empty.textContent = '暂无记忆条目';
        card.appendChild(empty);
      } else {
        data.entries.forEach((entry) => {
          const item = document.createElement('div');
          item.className = 'entry-item';
          item.innerHTML = `
            <div class="entry-text">${MD.escapeHtml(entry)}</div>
            <div class="entry-actions">
              <button class="btn btn-sm" data-act="edit">编辑</button>
              <button class="btn btn-danger btn-sm" data-act="del">删除</button>
            </div>
          `;
          item.querySelector('[data-act="edit"]').onclick = () => openEditMemoryModal(key, entry);
          item.querySelector('[data-act="del"]').onclick = async () => {
            try {
              state.memoryData = await apiFetch('/v1/memory', {
                method: 'DELETE',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ target: key, old_text: entry }),
              });
              toast('已删除记忆条目', 'ok');
              renderInspector();
            } catch (err) {
              toast(`删除失败：${err.message}`, 'err');
            }
          };
          card.appendChild(item);
        });
      }
      container.appendChild(card);
    });
  }

  function openEditMemoryModal(target, oldEntry) {
    const wrap = document.createElement('div');
    wrap.className = 'form-grid';
    wrap.innerHTML = `
      <div class="form-label">目标文件：${target === 'memory' ? 'MEMORY.md' : 'USER.md'}</div>
      <textarea id="edit-mem-ta" class="textarea" rows="5"></textarea>
    `;
    const ta = wrap.querySelector('#edit-mem-ta');
    ta.value = oldEntry;
    openModal({
      title: '编辑记忆条目',
      bodyEl: wrap,
      footerButtons: [
        { label: '取消', onClick: closeModal },
        {
          label: '保存修改',
          cls: 'btn-primary',
          onClick: async () => {
            const content = ta.value.trim();
            if (!content) return toast('内容不能为空', 'err');
            try {
              state.memoryData = await apiFetch('/v1/memory', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ target, old_text: oldEntry, content }),
              });
              closeModal();
              toast('记忆已更新', 'ok');
              renderInspector();
            } catch (err) {
              toast(`更新失败：${err.message}`, 'err');
            }
          },
        },
      ],
    });
  }

  function renderSkillsTab(container) {
    const head = document.createElement('div');
    head.className = 'form-row';
    head.innerHTML = `
      <input id="skill-filter" class="input" type="search" placeholder="筛选技能名称或描述..." />
      <button id="new-skill-btn" class="btn btn-primary" style="white-space:nowrap;">＋ 新建</button>
    `;
    container.appendChild(head);
    head.querySelector('#new-skill-btn').onclick = () => openCreateSkillModal();

    const listWrap = document.createElement('div');
    listWrap.className = 'form-grid';
    container.appendChild(listWrap);

    const drawList = () => {
      const q = (head.querySelector('#skill-filter').value || '').trim().toLowerCase();
      listWrap.innerHTML = '';
      const filtered = (state.skillsList || []).filter(
        (s) => !q || s.name.toLowerCase().includes(q) || (s.description || '').toLowerCase().includes(q)
      );
      if (!filtered.length) {
        listWrap.innerHTML = '<div class="empty-note">未找到匹配的技能</div>';
        return;
      }
      filtered.forEach((s) => {
        const card = document.createElement('div');
        card.className = 'card';
        card.innerHTML = `
          <div class="card-head">
            <span class="card-title" style="font-family:var(--font-mono);">${MD.escapeHtml(s.name)}</span>
            <span class="badge ${s.source === 'user' ? 'badge-user' : 'badge-builtin'}">${s.source === 'user' ? '用户' : '内置'}</span>
          </div>
          <div class="entry-text" style="color:var(--text-dim);">${MD.escapeHtml(s.description || '无描述')}</div>
          <div class="entry-actions">
            <button class="btn btn-sm" data-act="use">在对话中使用</button>
            <button class="btn btn-sm" data-act="edit">查看 / 编辑</button>
            ${s.source === 'user' ? '<button class="btn btn-danger btn-sm" data-act="del">删除</button>' : ''}
          </div>
        `;
        card.querySelector('[data-act="use"]').onclick = () => {
          $('chat-input').value = `/${s.name} `;
          $('chat-input').focus();
          toast(`已填入 /${s.name}`, 'info');
        };
        card.querySelector('[data-act="edit"]').onclick = () => openEditSkillModal(s.name);
        const delBtn = card.querySelector('[data-act="del"]');
        if (delBtn) {
          delBtn.onclick = async () => {
            try {
              await apiFetch(`/v1/skills/${encodeURIComponent(s.name)}`, { method: 'DELETE' });
              toast(`已删除技能 ${s.name}`, 'ok');
              await loadSkills();
              renderInspector();
            } catch (err) {
              toast(`删除失败：${err.message}`, 'err');
            }
          };
        }
        listWrap.appendChild(card);
      });
    };

    head.querySelector('#skill-filter').oninput = drawList;
    drawList();
  }

  function openCreateSkillModal() {
    const wrap = document.createElement('div');
    wrap.className = 'form-grid';
    wrap.innerHTML = `
      <label class="form-label">技能名称（小写字母、数字、短横线）</label>
      <input id="new-skill-name" class="input" placeholder="例如：code-review-checklist" />
      <label class="form-label">SKILL.md 内容（必须包含 YAML frontmatter）</label>
      <textarea id="new-skill-body" class="textarea" rows="12" style="font-family:var(--font-mono);font-size:12.5px;"></textarea>
    `;
    const nameInput = wrap.querySelector('#new-skill-name');
    const bodyInput = wrap.querySelector('#new-skill-body');
    const template = (n) =>
      `---\nname: ${n || 'my-skill'}\ndescription: 一句话说明该技能何时触发以及做什么。\n---\n\n# 技能指令\n\n1. 第一步...\n2. 第二步...\n`;
    bodyInput.value = template('my-skill');
    nameInput.oninput = () => {
      const val = nameInput.value.trim();
      if (val) {
        bodyInput.value = bodyInput.value.replace(/^name:\s*.*$/m, `name: ${val}`);
      }
    };
    openModal({
      title: '新建用户技能',
      bodyEl: wrap,
      footerButtons: [
        { label: '取消', onClick: closeModal },
        {
          label: '创建技能',
          cls: 'btn-primary',
          onClick: async () => {
            const name = nameInput.value.trim();
            const content = bodyInput.value;
            if (!name) return toast('请输入技能名称', 'err');
            try {
              await apiFetch('/v1/skills', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ name, content }),
              });
              closeModal();
              toast(`已创建技能 ${name}`, 'ok');
              await loadSkills();
              renderInspector();
            } catch (err) {
              toast(`创建失败：${err.message}`, 'err');
            }
          },
        },
      ],
    });
  }

  async function openEditSkillModal(name) {
    try {
      const detail = await apiFetch(`/v1/skills/${encodeURIComponent(name)}`);
      const wrap = document.createElement('div');
      wrap.className = 'form-grid';
      wrap.innerHTML = `
        <div class="form-row" style="justify-content:space-between;">
          <span class="badge ${detail.source === 'user' ? 'badge-user' : 'badge-builtin'}">来源：${detail.source === 'user' ? '用户目录' : '内置技能（保存将生成用户覆盖版）'}</span>
        </div>
        <textarea id="edit-skill-body" class="textarea" rows="16" style="font-family:var(--font-mono);font-size:12.5px;"></textarea>
      `;
      const ta = wrap.querySelector('#edit-skill-body');
      ta.value = detail.content || '';
      openModal({
        title: `技能：${name}`,
        bodyEl: wrap,
        footerButtons: [
          { label: '关闭', onClick: closeModal },
          {
            label: '保存 SKILL.md',
            cls: 'btn-primary',
            onClick: async () => {
              try {
                await apiFetch(`/v1/skills/${encodeURIComponent(name)}`, {
                  method: 'PUT',
                  headers: { 'Content-Type': 'application/json' },
                  body: JSON.stringify({ content: ta.value }),
                });
                closeModal();
                toast(`已保存技能 ${name}`, 'ok');
                await loadSkills();
                renderInspector();
              } catch (err) {
                toast(`保存失败：${err.message}`, 'err');
              }
            },
          },
        ],
      });
    } catch (err) {
      toast(`加载技能失败：${err.message}`, 'err');
    }
  }

  function renderSessionsTab(container) {
    const searchRow = document.createElement('div');
    searchRow.className = 'form-row';
    searchRow.innerHTML = `
      <input id="fts-query" class="input" type="search" placeholder="SQLite FTS5 全文检索历史对话..." value="${MD.escapeHtml(state.sessionQuery)}" />
      <button id="fts-go" class="btn btn-primary" style="white-space:nowrap;">检索</button>
    `;
    container.appendChild(searchRow);

    const runSearch = async () => {
      state.sessionQuery = searchRow.querySelector('#fts-query').value.trim();
      try {
        state.sessionSearchResult = await apiFetch(
          `/v1/sessions/search?q=${encodeURIComponent(state.sessionQuery)}&limit=15`
        );
        renderInspector();
      } catch (err) {
        toast(`检索失败：${err.message}`, 'err');
      }
    };
    searchRow.querySelector('#fts-go').onclick = runSearch;
    searchRow.querySelector('#fts-query').onkeydown = (e) => {
      if (e.key === 'Enter') runSearch();
    };

    const res = state.sessionSearchResult;
    if (!res) {
      container.innerHTML += '<div class="empty-note">输入关键词进行 FTS5 全文检索，或留空浏览最近归档会话。</div>';
      return;
    }

    const items = res.mode === 'discover' ? res.hits || [] : res.sessions || [];
    if (!items.length) {
      const empty = document.createElement('div');
      empty.className = 'empty-note';
      empty.textContent = '未找到匹配的会话记录';
      container.appendChild(empty);
      return;
    }

    items.forEach((item) => {
      const card = document.createElement('div');
      card.className = 'card';
      card.style.cursor = 'pointer';
      card.innerHTML = `
        <div class="card-head">
          <span class="card-title">${MD.escapeHtml(item.title || item.session_id)}</span>
          <span class="badge">${MD.escapeHtml(item.source || 'session')}</span>
        </div>
        <div class="entry-text" style="color:var(--text-dim);">${MD.escapeHtml(
          item.snippet || `消息数：${item.message_count || 0} · 线程：${item.thread_id || ''}`
        )}</div>
      `;
      card.onclick = () => openSessionTranscriptModal(item.session_id);
      container.appendChild(card);
    });
  }

  async function openSessionTranscriptModal(sessionId) {
    try {
      const data = await apiFetch(`/v1/sessions/${encodeURIComponent(sessionId)}`);
      const wrap = document.createElement('div');
      wrap.className = 'form-grid';
      const meta = document.createElement('div');
      meta.className = 'chip-list';
      meta.innerHTML = `
        <span class="chip">session: ${MD.escapeHtml(data.session.session_id)}</span>
        <span class="chip">source: ${MD.escapeHtml(data.session.source)}</span>
        <span class="chip">model: ${MD.escapeHtml(data.session.model || '-')}</span>
      `;
      wrap.appendChild(meta);

      (data.messages || []).forEach((m) => {
        const item = document.createElement('div');
        item.className = 'entry-item';
        item.innerHTML = `
          <div class="card-head">
            <span class="badge ${m.role === 'user' ? 'badge-builtin' : 'badge-user'}">${MD.escapeHtml(m.role)}</span>
            <span style="font-size:11px;color:var(--text-muted);">${fmtTime(m.created_at)}</span>
          </div>
          <div class="entry-text">${MD.render(m.content || '')}</div>
        `;
        wrap.appendChild(item);
      });

      openModal({
        title: `归档会话详情：${data.session.title || sessionId}`,
        bodyEl: wrap,
        footerButtons: [{ label: '关闭', cls: 'btn-primary', onClick: closeModal }],
      });
    } catch (err) {
      toast(`加载归档失败：${err.message}`, 'err');
    }
  }

  function renderCronTab(container) {
    const addCard = document.createElement('div');
    addCard.className = 'card';
    addCard.innerHTML = `
      <div class="card-head"><span class="card-title">＋ 新建定时任务</span></div>
      <div class="form-grid">
        <div class="form-row">
          <input id="cron-name" class="input" placeholder="任务名称（如：每日简报）" />
          <input id="cron-sched" class="input" placeholder="Cron 表达式（如 0 9 * * *）" style="font-family:var(--font-mono);" />
        </div>
        <div class="chip-list">
          <button type="button" class="btn btn-sm" data-preset="0 * * * *">每小时</button>
          <button type="button" class="btn btn-sm" data-preset="0 9 * * *">每天 09:00</button>
          <button type="button" class="btn btn-sm" data-preset="0 9 * * 1">每周一 09:00</button>
        </div>
        <textarea id="cron-prompt" class="textarea" rows="2" placeholder="定时触发时发给 Agent 的提示词..."></textarea>
        <button id="cron-create-btn" class="btn btn-primary">创建定时任务</button>
      </div>
    `;
    addCard.querySelectorAll('[data-preset]').forEach((b) => {
      b.onclick = () => {
        addCard.querySelector('#cron-sched').value = b.dataset.preset;
      };
    });
    addCard.querySelector('#cron-create-btn').onclick = async () => {
      const name = addCard.querySelector('#cron-name').value.trim();
      const schedule = addCard.querySelector('#cron-sched').value.trim();
      const prompt = addCard.querySelector('#cron-prompt').value.trim();
      if (!name || !schedule || !prompt) return toast('请完整填写名称、表达式和提示词', 'err');
      try {
        await apiFetch('/v1/cron', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name, schedule, prompt }),
        });
        toast('定时任务已创建', 'ok');
        await loadCron();
        renderInspector();
      } catch (err) {
        toast(`创建失败：${err.message}`, 'err');
      }
    };
    container.appendChild(addCard);

    if (!state.cronJobs.length) {
      const empty = document.createElement('div');
      empty.className = 'empty-note';
      empty.textContent = '暂无定时任务';
      container.appendChild(empty);
      return;
    }

    state.cronJobs.forEach((job) => {
      const card = document.createElement('div');
      card.className = 'card';
      card.innerHTML = `
        <div class="card-head">
          <span class="card-title">${MD.escapeHtml(job.name)}</span>
          <span class="badge ${job.enabled ? 'badge-user' : 'badge-warn'}">${job.enabled ? '运行中' : '已暂停'}</span>
        </div>
        <div class="chip-list">
          <span class="chip">${MD.escapeHtml(job.schedule)}</span>
          <span class="chip">target: ${MD.escapeHtml(job.delivery_target || 'local')}</span>
          ${job.last_status ? `<span class="chip">last: ${MD.escapeHtml(job.last_status)}</span>` : ''}
        </div>
        <div class="entry-text" style="color:var(--text-dim);">${MD.escapeHtml(job.prompt)}</div>
        <div class="entry-actions">
          <button class="btn btn-sm" data-act="toggle">${job.enabled ? '暂停' : '启用'}</button>
          <button class="btn btn-danger btn-sm" data-act="del">删除</button>
        </div>
      `;
      card.querySelector('[data-act="toggle"]').onclick = async () => {
        try {
          await apiFetch(`/v1/cron/${encodeURIComponent(job.id)}`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ enabled: !job.enabled }),
          });
          toast(job.enabled ? '任务已暂停' : '任务已启用', 'ok');
          await loadCron();
          renderInspector();
        } catch (err) {
          toast(`操作失败：${err.message}`, 'err');
        }
      };
      card.querySelector('[data-act="del"]').onclick = async () => {
        try {
          await apiFetch(`/v1/cron/${encodeURIComponent(job.id)}`, { method: 'DELETE' });
          toast('任务已删除', 'ok');
          await loadCron();
          renderInspector();
        } catch (err) {
          toast(`删除失败：${err.message}`, 'err');
        }
      };
      container.appendChild(card);
    });
  }

  // ---------- Cherry Studio-style Provider & Model Manager ----------
  async function openProviderStudioModal() {
    if (!state.providersData) {
      await loadProviders();
    }
    const studio = document.createElement('div');
    studio.className = 'provider-studio';
    const rail = document.createElement('div');
    rail.className = 'provider-rail';
    const detail = document.createElement('div');
    detail.className = 'provider-detail';
    studio.appendChild(rail);
    studio.appendChild(detail);

    let addingCustom = false;
    let fetchedResult = null;

    const getProviders = () => state.providersData?.providers || [];
    const getActive = () => state.providersData?.active || {};

    if (!state.selectedProviderId) {
      const act = getActive();
      state.selectedProviderId = act.provider_id || getProviders()[0]?.id || null;
    }

    const renderStudio = () => {
      const providers = getProviders();
      const active = getActive();

      // Left provider rail
      rail.innerHTML = '<div class="provider-rail-list"></div><div class="provider-rail-foot"></div>';
      const railList = rail.querySelector('.provider-rail-list');
      providers.forEach((p) => {
        const item = document.createElement('div');
        item.className = `provider-item ${!addingCustom && p.id === state.selectedProviderId ? 'selected' : ''}`;
        const isReady = p.api_key_configured || !p.requires_key;
        item.innerHTML = `
          <div class="provider-item-left">
            <span class="provider-dot ${isReady ? 'ready' : ''}" title="${isReady ? '已配置' : '未配置密钥'}"></span>
            <span class="provider-name">${MD.escapeHtml(p.name)}</span>
          </div>
          ${p.is_active ? '<span class="badge badge-user">当前</span>' : `<span class="badge">${(p.models || []).length}</span>`}
        `;
        item.onclick = () => {
          addingCustom = false;
          fetchedResult = null;
          state.selectedProviderId = p.id;
          renderStudio();
        };
        railList.appendChild(item);
      });

      const addBtn = document.createElement('button');
      addBtn.className = 'btn btn-primary';
      addBtn.style.width = '100%';
      addBtn.textContent = '＋ 添加自定义服务商';
      addBtn.onclick = () => {
        addingCustom = true;
        fetchedResult = null;
        renderStudio();
      };
      rail.querySelector('.provider-rail-foot').appendChild(addBtn);

      // Right detail pane
      detail.innerHTML = '';
      if (addingCustom) {
        renderAddCustomProviderPane(detail, async (newId) => {
          addingCustom = false;
          state.selectedProviderId = newId;
          renderStudio();
          renderInspector();
        });
        return;
      }

      const p = providers.find((x) => x.id === state.selectedProviderId) || providers[0];
      if (!p) {
        detail.innerHTML = '<div class="empty-note">暂无服务商配置</div>';
        return;
      }

      // Header
      const head = document.createElement('div');
      head.className = 'card-head';
      head.innerHTML = `
        <div style="display:flex;align-items:center;gap:8px;">
          <span style="font-size:16px;font-weight:700;">${MD.escapeHtml(p.name)}</span>
          <span class="badge badge-builtin">${MD.escapeHtml(PROTOCOL_LABELS[p.protocol] || p.protocol)}</span>
          ${p.is_active ? '<span class="badge badge-user">当前使用中</span>' : ''}
        </div>
        ${!p.builtin ? '<button type="button" class="btn btn-danger btn-sm" data-act="del-provider">删除服务商</button>' : ''}
      `;
      const delProvBtn = head.querySelector('[data-act="del-provider"]');
      if (delProvBtn) {
        delProvBtn.onclick = async () => {
          try {
            state.providersData = await apiFetch(`/v1/providers/${encodeURIComponent(p.id)}`, { method: 'DELETE' });
            state.selectedProviderId = getProviders()[0]?.id || null;
            toast(`已删除服务商 ${p.name}`, 'ok');
            renderStudio();
            renderInspector();
          } catch (err) {
            toast(`删除失败：${err.message}`, 'err');
          }
        };
      }
      detail.appendChild(head);

      // Credentials & Base URL
      const credSec = document.createElement('div');
      credSec.className = 'provider-section';
      credSec.innerHTML = `
        <div class="form-row" style="justify-content:space-between;">
          <label class="form-label">API 密钥${p.requires_key ? '' : '（本地服务通常可选）'}</label>
          <span class="badge ${p.api_key_configured ? 'badge-user' : 'badge-warn'}">${p.api_key_configured ? '已配置 ✓' : '未配置'}</span>
        </div>
        <input data-f="api_key" class="input" type="password" autocomplete="new-password" placeholder="${p.api_key_configured ? '已安全保存在 .env，留空保持不变；输入新密钥可覆盖' : '粘贴 API Key（将自动以 0600 权限存入 .env）'}" />
        <label class="form-label">API 地址（Base URL）</label>
        <input data-f="base_url" class="input" style="font-family:var(--font-mono);" placeholder="留空使用官方默认地址" />
        <div class="form-row" style="margin-top:2px;">
          <button type="button" data-act="save-provider" class="btn btn-primary">保存配置</button>
          <button type="button" data-act="fetch-models" class="btn">🔍 检测并拉取模型</button>
        </div>
      `;
      const fKey = credSec.querySelector('[data-f="api_key"]');
      const fBase = credSec.querySelector('[data-f="base_url"]');
      fBase.value = p.base_url || '';

      credSec.querySelector('[data-act="save-provider"]').onclick = async () => {
        try {
          state.providersData = await apiFetch(`/v1/providers/${encodeURIComponent(p.id)}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              base_url: fBase.value.trim(),
              api_key: fKey.value.trim() || null,
            }),
          });
          fKey.value = '';
          toast(`已保存 ${p.name} 配置`, 'ok');
          renderStudio();
          renderInspector();
        } catch (err) {
          toast(`保存失败：${err.message}`, 'err');
        }
      };

      const fetchBtn = credSec.querySelector('[data-act="fetch-models"]');
      fetchBtn.onclick = async () => {
        fetchBtn.disabled = true;
        fetchBtn.textContent = '检测中...';
        try {
          const res = await apiFetch(`/v1/providers/${encodeURIComponent(p.id)}/fetch-models`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              base_url: fBase.value.trim(),
              api_key: fKey.value.trim() || null,
            }),
          });
          fetchedResult = res;
          toast(`连通成功（${res.latency_ms}ms），发现 ${res.count} 个模型`, 'ok');
          renderStudio();
        } catch (err) {
          toast(err.message, 'err');
        } finally {
          fetchBtn.disabled = false;
          fetchBtn.textContent = '🔍 检测并拉取模型';
        }
      };
      detail.appendChild(credSec);

      // Fetched remote models picker (if available)
      if (fetchedResult && fetchedResult.models?.length) {
        const fetchedBox = document.createElement('div');
        fetchedBox.className = 'fetched-box';
        const existingSet = new Set(p.models || []);
        const newOnes = fetchedResult.models.filter((m) => !existingSet.has(m));
        fetchedBox.innerHTML = `
          <div class="card-head">
            <span class="form-label">远端发现 ${fetchedResult.count} 个模型（${fetchedResult.latency_ms}ms），点击添加：</span>
            ${newOnes.length ? '<button type="button" class="btn btn-sm" data-act="add-all">全部添加</button>' : '<span class="badge badge-user">已全部添加</span>'}
          </div>
          <div class="fetched-chips"></div>
        `;
        const chipsWrap = fetchedBox.querySelector('.fetched-chips');
        fetchedResult.models.slice(0, 60).forEach((mid) => {
          const already = existingSet.has(mid);
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = `btn btn-sm ${already ? '' : 'btn-primary'}`;
          btn.disabled = already;
          btn.textContent = already ? `${mid} ✓` : `＋ ${mid}`;
          btn.onclick = async () => {
            await saveProviderModels(p, [...(p.models || []), mid]);
            renderStudio();
          };
          chipsWrap.appendChild(btn);
        });
        const addAllBtn = fetchedBox.querySelector('[data-act="add-all"]');
        if (addAllBtn) {
          addAllBtn.onclick = async () => {
            await saveProviderModels(p, [...(p.models || []), ...newOnes]);
            renderStudio();
          };
        }
        detail.appendChild(fetchedBox);
      }

      // Advanced params (collapsed by default)
      const adv = document.createElement('details');
      adv.className = 'advanced-box';
      adv.innerHTML = `
        <summary>高级生成参数（Temperature / Max Tokens / Reasoning / Fallbacks）</summary>
        <div class="form-grid" style="margin-top:10px;">
          <div class="form-row">
            <div style="flex:1;">
              <label class="form-label">Temperature</label>
              <input data-adv="temperature" class="input" type="number" min="0" max="2" step="0.1" placeholder="默认" />
            </div>
            <div style="flex:1;">
              <label class="form-label">Max Tokens</label>
              <input data-adv="max_tokens" class="input" type="number" min="1" step="1" placeholder="默认" />
            </div>
            <div style="flex:1;">
              <label class="form-label">Reasoning</label>
              <select data-adv="reasoning_effort" class="select">
                <option value="">默认</option>
                <option value="low">low</option>
                <option value="medium">medium</option>
                <option value="high">high</option>
              </select>
            </div>
          </div>
          <label class="form-label">备用模型 Fallbacks（逗号分隔，如 openai:mimo-v2.6-flash）</label>
          <input data-adv="fallbacks" class="input" style="font-family:var(--font-mono);" placeholder="留空表示不启用" />
        </div>
      `;
      const advTemp = adv.querySelector('[data-adv="temperature"]');
      const advMax = adv.querySelector('[data-adv="max_tokens"]');
      const advReason = adv.querySelector('[data-adv="reasoning_effort"]');
      const advFallbacks = adv.querySelector('[data-adv="fallbacks"]');
      advTemp.value = active.temperature !== null && active.temperature !== undefined ? String(active.temperature) : '';
      advMax.value = active.max_tokens !== null && active.max_tokens !== undefined ? String(active.max_tokens) : '';
      advReason.value = active.reasoning_effort || '';
      advFallbacks.value = (active.fallbacks || []).join(', ');

      const getAdvParams = () => ({
        temperature: advTemp.value.trim() !== '' ? Number(advTemp.value) : null,
        max_tokens: advMax.value.trim() !== '' ? Number(advMax.value) : null,
        reasoning_effort: advReason.value.trim() || null,
        fallbacks: advFallbacks.value
          .split(/[,\n]/)
          .map((s) => s.trim())
          .filter(Boolean),
      });

      // Models list
      const modelSec = document.createElement('div');
      modelSec.className = 'provider-section';
      modelSec.innerHTML = `<label class="form-label">模型列表（点击「启用」立即热切换）</label><div class="model-list"></div>`;
      const mList = modelSec.querySelector('.model-list');
      (p.models || []).forEach((mid) => {
        const isCurrent = p.is_active && active.model_id === mid;
        const row = document.createElement('div');
        row.className = `model-row ${isCurrent ? 'active' : ''}`;
        row.innerHTML = `
          <span class="model-row-id">${MD.escapeHtml(mid)}</span>
          <div class="model-row-actions">
            ${isCurrent ? '<span class="badge badge-user">使用中 ✓</span>' : '<button type="button" class="btn btn-primary btn-sm" data-act="use">启用</button>'}
            <button type="button" class="btn btn-sm" data-act="rm" title="移除模型">✕</button>
          </div>
        `;
        const useBtn = row.querySelector('[data-act="use"]');
        if (useBtn) {
          useBtn.onclick = async () => {
            useBtn.disabled = true;
            useBtn.textContent = '切换中...';
            try {
              // Persist any unsaved base_url / api_key edits first
              if (fKey.value.trim() || fBase.value.trim() !== (p.base_url || '')) {
                await apiFetch(`/v1/providers/${encodeURIComponent(p.id)}`, {
                  method: 'PUT',
                  headers: { 'Content-Type': 'application/json' },
                  body: JSON.stringify({
                    base_url: fBase.value.trim(),
                    api_key: fKey.value.trim() || null,
                  }),
                });
                fKey.value = '';
              }
              const res = await apiFetch(`/v1/providers/${encodeURIComponent(p.id)}/activate`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ model_id: mid, ...getAdvParams() }),
              });
              state.providersData = res;
              toast(res.message || `已切换到 ${mid}`, 'ok');
              await loadStatus();
              renderStudio();
              renderInspector();
            } catch (err) {
              toast(err.message, 'err');
              useBtn.disabled = false;
              useBtn.textContent = '启用';
            }
          };
        }
        row.querySelector('[data-act="rm"]').onclick = async () => {
          const next = (p.models || []).filter((x) => x !== mid);
          await saveProviderModels(p, next);
          renderStudio();
        };
        mList.appendChild(row);
      });

      const addModelRow = document.createElement('div');
      addModelRow.className = 'form-row';
      addModelRow.innerHTML = `
        <input data-f="new_model" class="input" style="font-family:var(--font-mono);" placeholder="手动输入模型 ID（如 gpt-4.1 / qwen-max）" />
        <button type="button" data-act="add-model" class="btn" style="white-space:nowrap;">＋ 添加</button>
      `;
      const doAddModel = async () => {
        const val = addModelRow.querySelector('[data-f="new_model"]').value.trim();
        if (!val) return;
        await saveProviderModels(p, [...(p.models || []), val]);
        renderStudio();
      };
      addModelRow.querySelector('[data-act="add-model"]').onclick = doAddModel;
      addModelRow.querySelector('[data-f="new_model"]').onkeydown = (e) => {
        if (e.key === 'Enter') doAddModel();
      };
      modelSec.appendChild(addModelRow);

      detail.appendChild(modelSec);
      detail.appendChild(adv);
    };

    renderStudio();
    openModal({
      title: '模型服务商配置',
      bodyEl: studio,
      wide: true,
      footerButtons: [{ label: '完成', cls: 'btn-primary', onClick: closeModal }],
    });
  }

  async function saveProviderModels(provider, models) {
    try {
      state.providersData = await apiFetch(`/v1/providers/${encodeURIComponent(provider.id)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ models }),
      });
    } catch (err) {
      toast(`更新模型列表失败：${err.message}`, 'err');
    }
  }

  function renderAddCustomProviderPane(container, onCreated) {
    container.innerHTML = `
      <div style="font-size:16px;font-weight:700;">添加自定义服务商</div>
      <div class="form-grid">
        <label class="form-label">服务商名称</label>
        <input data-c="name" class="input" placeholder="例如：OpenRouter / SiliconFlow / 公司中转" />
        <label class="form-label">API 协议类型</label>
        <select data-c="protocol" class="select">
          <option value="openai">OpenAI 兼容（绝大多数中转/国产模型）</option>
          <option value="anthropic">Anthropic 协议</option>
          <option value="google_genai">Google Gemini 协议</option>
        </select>
        <label class="form-label">API 地址（Base URL）</label>
        <input data-c="base_url" class="input" style="font-family:var(--font-mono);" placeholder="https://openrouter.ai/api/v1" />
        <label class="form-label">API 密钥（可选，自动安全写入 .env）</label>
        <input data-c="api_key" class="input" type="password" autocomplete="new-password" placeholder="粘贴 API Key" />
        <label class="form-label">初始模型列表（逗号分隔，可稍后再拉取）</label>
        <input data-c="models" class="input" style="font-family:var(--font-mono);" placeholder="例如：deepseek/deepseek-r1, openai/gpt-4o" />
        <button type="button" data-act="create-prov" class="btn btn-primary" style="margin-top:4px;">创建服务商</button>
      </div>
    `;
    container.querySelector('[data-act="create-prov"]').onclick = async () => {
      const name = container.querySelector('[data-c="name"]').value.trim();
      const protocol = container.querySelector('[data-c="protocol"]').value;
      const base_url = container.querySelector('[data-c="base_url"]').value.trim();
      const api_key = container.querySelector('[data-c="api_key"]').value.trim() || null;
      const models = container
        .querySelector('[data-c="models"]')
        .value.split(/[,\n]/)
        .map((s) => s.trim())
        .filter(Boolean);
      if (!name) return toast('请输入服务商名称', 'err');
      try {
        const res = await apiFetch('/v1/providers', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name, protocol, base_url, api_key, models }),
        });
        state.providersData = res;
        toast(`已添加服务商 ${name}`, 'ok');
        await onCreated(res.provider_id);
      } catch (err) {
        toast(`创建失败：${err.message}`, 'err');
      }
    };
  }

  function renderSystemTab(container) {
    const pData = state.providersData;
    const active = pData?.active || {};
    const providers = pData?.providers || [];
    const activeProv = providers.find((p) => p.id === active.provider_id);

    const modelCard = document.createElement('div');
    modelCard.className = 'card';
    modelCard.innerHTML = `
      <div class="card-head">
        <span class="card-title">当前模型</span>
        <span class="badge ${active.api_key_configured ? 'badge-user' : 'badge-warn'}">${active.api_key_configured ? '密钥已就绪 ✓' : '未配置密钥'}</span>
      </div>
      <div class="entry-item">
        <div class="form-label">${MD.escapeHtml(activeProv ? activeProv.name : '当前端点')}</div>
        <div class="entry-text" style="font-family:var(--font-mono);font-weight:600;">${MD.escapeHtml(active.model_id || state.statusData?.model || '-')}</div>
        ${active.base_url ? `<div style="font-size:11px;color:var(--text-muted);font-family:var(--font-mono);">${MD.escapeHtml(active.base_url)}</div>` : ''}
      </div>
      <div class="form-row">
        <select id="quick-model-select" class="select" style="flex:1;"></select>
        <button id="open-provider-studio-btn" class="btn btn-primary" style="white-space:nowrap;">⚙ 管理</button>
      </div>
    `;
    const sel = modelCard.querySelector('#quick-model-select');
    providers.forEach((p) => {
      if (!p.models?.length) return;
      const group = document.createElement('optgroup');
      group.label = `${p.name}${p.api_key_configured || !p.requires_key ? '' : ' (未配密钥)'}`;
      p.models.forEach((mid) => {
        const opt = document.createElement('option');
        opt.value = `${p.id}::${mid}`;
        opt.textContent = mid;
        if (p.id === active.provider_id && mid === active.model_id) opt.selected = true;
        group.appendChild(opt);
      });
      sel.appendChild(group);
    });
    sel.onchange = async () => {
      const [pid, mid] = sel.value.split('::');
      if (!pid || !mid) return;
      try {
        const res = await apiFetch(`/v1/providers/${encodeURIComponent(pid)}/activate`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ model_id: mid }),
        });
        state.providersData = res;
        toast(res.message || `已切换到 ${mid}`, 'ok');
        await refreshAll();
      } catch (err) {
        toast(err.message, 'err');
        renderInspector();
      }
    };
    modelCard.querySelector('#open-provider-studio-btn').onclick = openProviderStudioModal;
    container.appendChild(modelCard);

    const st = state.statusData;
    if (!st) return;
    const u = st.usage || {};
    const statsCard = document.createElement('div');
    statsCard.className = 'card';
    statsCard.innerHTML = `
      <div class="card-head"><span class="card-title">累计用量统计</span><span class="badge">${u.session_count || 0} 个归档段</span></div>
      <div class="stat-grid">
        <div class="stat-box"><div class="stat-label">输入 Tokens</div><div class="stat-val">${fmtNum(u.input_tokens)}</div></div>
        <div class="stat-box"><div class="stat-label">输出 Tokens</div><div class="stat-val">${fmtNum(u.output_tokens)}</div></div>
        <div class="stat-box"><div class="stat-label">缓存命中 Tokens</div><div class="stat-val">${fmtNum(u.cache_read_tokens)}</div></div>
        <div class="stat-box"><div class="stat-label">工具调用次数</div><div class="stat-val">${fmtNum(u.tool_call_count)}</div></div>
      </div>
    `;
    container.appendChild(statsCard);

    const cfgCard = document.createElement('div');
    cfgCard.className = 'card';
    cfgCard.innerHTML = `
      <div class="card-head"><span class="card-title">运行时信息</span></div>
      <div class="entry-item"><div class="form-label">工作区路径</div><div class="entry-text" style="font-family:var(--font-mono);">${MD.escapeHtml(st.workspace || '-')}</div></div>
      <div class="entry-item"><div class="form-label">安全审批策略</div><div class="entry-text">${MD.escapeHtml(st.approval_mode)} · Webhook 隔离：${st.webhook_enabled ? '已启用' : '未启用'}</div></div>
      <div class="entry-item">
        <div class="form-label">已启用 Toolsets</div>
        <div class="chip-list">${(st.enabled_toolsets || []).map((t) => `<span class="chip">${MD.escapeHtml(t)}</span>`).join('')}</div>
      </div>
    `;
    container.appendChild(cfgCard);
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

  async function loadCron() {
    try {
      const data = await apiFetch('/v1/cron');
      state.cronJobs = data.jobs || [];
    } catch (_) {}
  }

  async function loadSessions() {
    try {
      const data = await apiFetch('/v1/sessions/search?limit=15');
      state.archivedSessions = data.sessions || [];
      if (!state.sessionSearchResult) {
        state.sessionSearchResult = data;
      }
      renderSidebar();
    } catch (_) {}
  }

  async function refreshAll() {
    await Promise.all([loadStatus(), loadProviders(), loadMemory(), loadSkills(), loadCron(), loadSessions()]);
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

    $('status-model').onclick = openProviderStudioModal;
    $('model-cfg-btn').onclick = openProviderStudioModal;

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

  initEvents();
  renderSidebar();
  renderMessages();
  refreshAll();
})();
