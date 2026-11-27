/* Luban Workbench Left Sidebar (Conversations, Context Menu, Thread Sync) */
(function () {
  'use strict';

  const {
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
  } = window.DH;

  const ICON_DOTS_V =
    '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="5" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="12" cy="19" r="1.8"/></svg>';
  const ICON_EDIT =
    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/></svg>';
  const ICON_ARCHIVE =
    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="21 8 21 21 3 21 3 8"/><rect x="1" y="3" width="22" height="5"/><line x1="10" y1="12" x2="14" y2="12"/></svg>';
  const ICON_TRASH =
    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>';

  let activeChatMenuEl = null;
  let activeChatMenuId = null;

  function ensureActiveChat() {
    if (!state.chats[state.activeChatId]) {
      const existing = Object.values(state.chats).sort(
        (a, b) => tsToMs(b.updatedAt || b.startedAt) - tsToMs(a.updatedAt || a.startedAt)
      );
      if (existing.length > 0) {
        state.activeChatId = existing[0].id;
      } else {
        const draft = makeDraftChat();
        state.chats[draft.id] = draft;
        state.activeChatId = draft.id;
      }
      saveActiveChatId();
    }
    return state.chats[state.activeChatId];
  }

  function closeChatContextMenu() {
    if (activeChatMenuEl) {
      activeChatMenuEl.remove();
      activeChatMenuEl = null;
    }
    if (activeChatMenuId) {
      document.querySelectorAll('.chat-item.menu-open').forEach((n) => n.classList.remove('menu-open'));
      activeChatMenuId = null;
    }
  }

  function handleOutsideClick(target) {
    if (activeChatMenuEl && !activeChatMenuEl.contains(target)) {
      closeChatContextMenu();
    }
  }

  function openChatContextMenu(chat, anchorBtn, itemEl) {
    const alreadySame = activeChatMenuId === chat.id;
    closeChatContextMenu();
    if (alreadySame) return;

    activeChatMenuId = chat.id;
    itemEl.classList.add('menu-open');

    const menu = document.createElement('div');
    menu.className = 'chat-context-menu';

    const addAction = ({ icon, label, danger = false, disabled = false, title = '', onClick }) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `chat-menu-item${danger ? ' danger' : ''}${disabled ? ' disabled' : ''}`;
      if (title) btn.title = title;
      btn.innerHTML = `<span class="chat-menu-icon">${icon}</span><span>${MD.escapeHtml(label)}</span>`;
      btn.onclick = (e) => {
        e.stopPropagation();
        closeChatContextMenu();
        onClick();
      };
      menu.appendChild(btn);
    };

    addAction({
      icon: ICON_EDIT,
      label: '重命名',
      onClick: () => openRenameConversationModal(chat.id),
    });

    addAction({
      icon: ICON_ARCHIVE,
      label: chat.archived ? '取消归档' : '归档对话',
      disabled: !chat.persisted,
      title: chat.persisted ? '' : '发送首条消息后即可归档',
      onClick: () => {
        if (!chat.persisted) {
          toast('空对话发送首条消息后即可归档', 'info');
          return;
        }
        toggleArchiveConversation(chat.id);
      },
    });

    const sep = document.createElement('div');
    sep.className = 'chat-menu-sep';
    menu.appendChild(sep);

    addAction({
      icon: ICON_TRASH,
      label: '删除对话',
      danger: true,
      onClick: () => confirmDeleteConversation(chat.id),
    });

    document.body.appendChild(menu);
    activeChatMenuEl = menu;

    const rect = anchorBtn.getBoundingClientRect
      ? anchorBtn.getBoundingClientRect()
      : { right: 220, bottom: 120, top: 100 };
    const menuWidth = 152;
    const menuHeight = 124;
    const left = Math.min(Math.max(8, rect.right - menuWidth), (window.innerWidth || 1200) - menuWidth - 10);
    const top =
      rect.bottom + menuHeight + 12 > (window.innerHeight || 800)
        ? Math.max(8, rect.top - menuHeight - 6)
        : rect.bottom + 6;
    menu.style.left = `${left}px`;
    menu.style.top = `${top}px`;
  }

  function buildChatSidebarItem(chat) {
    const el = document.createElement('div');
    el.className = `chat-item ${chat.id === state.activeChatId ? 'active' : ''}`;
    el.title = chat.title || '新对话';
    el.innerHTML = `
      <span class="chat-item-title">${MD.escapeHtml(chat.title || '新对话')}</span>
      <button type="button" class="chat-more-btn" title="更多操作" aria-label="更多操作">${ICON_DOTS_V}</button>
    `;
    const moreBtn = el.querySelector('.chat-more-btn');
    if (moreBtn) {
      moreBtn.onclick = (e) => {
        e.stopPropagation();
        openChatContextMenu(chat, moreBtn, el);
      };
    }
    el.onclick = () => selectConversation(chat.id);
    return el;
  }

  function renderSidebar() {
    closeChatContextMenu();
    const container = $('session-list');
    const q = ($('sidebar-filter').value || '').trim().toLowerCase();
    container.innerHTML = '';

    const list = Object.values(state.chats).sort((a, b) => {
      if (!a.persisted && b.persisted) return -1;
      if (a.persisted && !b.persisted) return 1;
      return tsToMs(b.updatedAt || b.startedAt) - tsToMs(a.updatedAt || a.startedAt);
    });

    const filtered = list.filter(
      (c) =>
        !q ||
        (c.title || '').toLowerCase().includes(q) ||
        (c.id || '').toLowerCase().includes(q)
    );

    const activeList = filtered.filter((c) => !c.archived);
    const archivedList = filtered.filter((c) => c.archived);

    const label = document.createElement('div');
    label.className = 'sidebar-section-label';
    label.textContent = '对话';
    container.appendChild(label);

    if (!activeList.length && !archivedList.length) {
      const empty = document.createElement('div');
      empty.className = 'empty-note';
      empty.textContent = q ? '未找到匹配的对话' : '暂无对话';
      container.appendChild(empty);
      return;
    }

    if (!activeList.length) {
      const empty = document.createElement('div');
      empty.className = 'empty-note';
      empty.textContent = '暂无活跃对话';
      container.appendChild(empty);
    } else {
      activeList.forEach((chat) => {
        container.appendChild(buildChatSidebarItem(chat));
      });
    }

    if (archivedList.length > 0) {
      const archDetails = document.createElement('details');
      archDetails.className = 'archived-group';
      if (q || archivedList.some((c) => c.id === state.activeChatId)) {
        archDetails.open = true;
      }
      const summary = document.createElement('summary');
      summary.className = 'archived-summary';
      summary.innerHTML = `<span>已归档</span><span class="chat-item-count">${archivedList.length}</span>`;
      archDetails.appendChild(summary);
      const archWrap = document.createElement('div');
      archWrap.className = 'archived-list';
      archivedList.forEach((chat) => {
        archWrap.appendChild(buildChatSidebarItem(chat));
      });
      archDetails.appendChild(archWrap);
      container.appendChild(archDetails);
    }
  }

  function openRenameConversationModal(chatId) {
    const chat = state.chats[chatId];
    if (!chat) return;
    const wrap = document.createElement('div');
    wrap.className = 'form-grid';
    wrap.innerHTML = `
      <label class="form-label">输入新的对话标题</label>
      <input id="rename-chat-input" class="input" type="text" maxlength="120" placeholder="例如：重构认证模块" />
    `;
    const inp = wrap.querySelector('#rename-chat-input');
    inp.value = chat.title || '';
    const doSave = async () => {
      const nextTitle = inp.value.trim();
      if (!nextTitle) return toast('标题不能为空', 'err');
      if (chat.persisted) {
        try {
          await apiFetch(`/v1/threads/${encodeURIComponent(chatId)}`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ title: nextTitle }),
          });
        } catch (err) {
          toast(`重命名失败：${err.message}`, 'err');
          return;
        }
      }
      chat.title = nextTitle;
      if (state.activeChatId === chatId) {
        $('active-chat-label').textContent = nextTitle;
      }
      closeModal();
      renderSidebar();
      toast('已重命名对话', 'ok');
    };
    inp.onkeydown = (e) => {
      if (e.key === 'Enter') doSave();
    };
    openModal({
      title: '重命名对话',
      bodyEl: wrap,
      footerButtons: [
        { label: '取消', onClick: closeModal },
        { label: '保存', cls: 'btn-primary', onClick: doSave },
      ],
    });
    setTimeout(() => {
      inp.focus();
      if (inp.select) inp.select();
    }, 30);
  }

  async function toggleArchiveConversation(chatId) {
    const chat = state.chats[chatId];
    if (!chat || !chat.persisted) return;
    const targetArchived = !chat.archived;
    try {
      await apiFetch(`/v1/threads/${encodeURIComponent(chatId)}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ archived: targetArchived }),
      });
      chat.archived = targetArchived;
      renderSidebar();
      toast(targetArchived ? '已归档该对话' : '已移出归档', 'ok');
    } catch (err) {
      toast(`操作失败：${err.message}`, 'err');
    }
  }

  function confirmDeleteConversation(chatId) {
    const chat = state.chats[chatId];
    if (!chat) return;
    if (state.isSending && state.activeChatId === chatId) {
      toast('正在生成中，请先停止后再删除', 'err');
      return;
    }
    const wrap = document.createElement('div');
    wrap.className = 'form-grid';
    wrap.innerHTML = `
      <div class="entry-text">确定要永久删除对话 <strong>「${MD.escapeHtml(chat.title || chat.id)}」</strong> 吗？</div>
      <div class="form-label" style="color:var(--text-muted);">删除后该会话的历史记录与全文检索索引将被清空，无法恢复。</div>
    `;
    openModal({
      title: '删除对话',
      bodyEl: wrap,
      footerButtons: [
        { label: '取消', onClick: closeModal },
        {
          label: '确认删除',
          cls: 'btn-danger',
          onClick: async () => {
            closeModal();
            await deleteConversation(chatId);
          },
        },
      ],
    });
  }

  async function selectConversation(chatId) {
    if (state.isSending) {
      toast('请先等待当前回复完成或点击停止', 'info');
      return;
    }
    const chat = state.chats[chatId];
    if (!chat) return;
    state.activeChatId = chatId;
    saveActiveChatId();
    renderSidebar();

    if (chat.persisted && !chat.loaded) {
      await loadThreadMessages(chatId);
    }
    window.DH.renderMessages();
  }

  async function loadThreadMessages(threadId) {
    const chat = state.chats[threadId];
    if (!chat) return;
    try {
      const data = await apiFetch(`/v1/threads/${encodeURIComponent(threadId)}`);
      const msgs = [];
      (data.messages || []).forEach((m) => {
        if (m.role === 'user') {
          msgs.push({ role: 'user', text: m.content || '', ts: m.created_at });
        } else if (m.role === 'assistant') {
          msgs.push({ role: 'assistant', text: m.content || '', tools: [], ts: m.created_at, streaming: false });
        } else if (m.role === 'tool' && msgs.length && msgs[msgs.length - 1].role === 'assistant') {
          msgs[msgs.length - 1].tools.push({
            name: m.tool_name || 'tool',
            args: '',
            status: 'done',
            result: m.content || '',
          });
        }
      });
      chat.messages = msgs;
      chat.messageCount = msgs.length;
      if (data.thread?.title) chat.title = data.thread.title;
      chat.loaded = true;
    } catch (err) {
      toast(`加载会话失败：${err.message}`, 'err');
    }
  }

  async function deleteConversation(chatId) {
    if (state.isSending && state.activeChatId === chatId) {
      toast('正在生成中，请先停止后再删除', 'err');
      return;
    }
    const chat = state.chats[chatId];
    if (!chat) return;
    if (chat.persisted) {
      try {
        await apiFetch(`/v1/threads/${encodeURIComponent(chatId)}`, { method: 'DELETE' });
      } catch (err) {
        toast(`删除失败：${err.message}`, 'err');
        return;
      }
    }
    delete state.chats[chatId];
    if (state.activeChatId === chatId) {
      ensureActiveChat();
      const next = state.chats[state.activeChatId];
      if (next.persisted && !next.loaded) {
        await loadThreadMessages(next.id);
      }
    }
    renderSidebar();
    window.DH.renderMessages();
    toast('已删除对话', 'ok');
  }

  function createNewChat() {
    if (state.isSending) {
      toast('请先等待当前回复完成或点击停止', 'info');
      return;
    }
    const existingDraft = Object.values(state.chats).find((c) => !c.persisted && !c.messages.length);
    if (existingDraft) {
      state.activeChatId = existingDraft.id;
      saveActiveChatId();
      renderSidebar();
      window.DH.renderMessages();
      $('chat-input').focus();
      return;
    }
    const draft = makeDraftChat();
    state.chats[draft.id] = draft;
    state.activeChatId = draft.id;
    saveActiveChatId();
    renderSidebar();
    window.DH.renderMessages();
    $('chat-input').focus();
  }

  async function loadThreads() {
    try {
      const data = await apiFetch('/v1/threads?limit=50');
      const remoteThreads = data.threads || [];
      const seen = new Set();

      remoteThreads.forEach((t) => {
        seen.add(t.thread_id);
        const existing = state.chats[t.thread_id];
        if (existing) {
          existing.persisted = true;
          existing.archived = Boolean(t.archived);
          existing.source = t.source || existing.source;
          existing.startedAt = t.started_at || existing.startedAt;
          if (t.title) existing.title = t.title;
          existing.messageCount = t.message_count || existing.messageCount;
        } else {
          state.chats[t.thread_id] = {
            id: t.thread_id,
            title: t.title || t.thread_id,
            source: t.source || 'web',
            startedAt: t.started_at,
            updatedAt: t.started_at,
            messageCount: t.message_count || 0,
            persisted: true,
            archived: Boolean(t.archived),
            loaded: false,
            messages: [],
          };
        }
      });

      Object.keys(state.chats).forEach((cid) => {
        if (state.chats[cid].persisted && !seen.has(cid)) {
          delete state.chats[cid];
        }
      });

      const active = ensureActiveChat();
      if (active.persisted && !active.loaded && !state.isSending) {
        await loadThreadMessages(active.id);
        window.DH.renderMessages();
      }
      renderSidebar();
    } catch (err) {
      if (String(err.message || '').includes('Not Found') || String(err.message || '').includes('404')) {
        toast('后端进程为旧版本，请重启 luban web 以启用会话加载/归档/删除', 'err');
      }
    }
  }

  Object.assign(window.DH, {
    ensureActiveChat,
    closeChatContextMenu,
    handleSidebarOutsideClick: handleOutsideClick,
    renderSidebar,
    createNewChat,
    loadThreads,
    loadThreadMessages,
  });
})();
