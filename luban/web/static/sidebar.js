/* Luban Workbench Left Sidebar (AGY Project Folder Tree, Conversations, Folder Picker) */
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
  const ICON_PLUS =
    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>';
  const ICON_CHEVRON =
    '<svg class="ws-chevron" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>';
  const ICON_FOLDER =
    '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>';
  const ICON_FOLDER_OPEN =
    '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 19a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4l2 3h9a2 2 0 0 1 2 2v1"/><path d="M3 11h18l-2 8H5l-2-8z"/></svg>';
  const ICON_EDIT =
    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/></svg>';
  const ICON_ARCHIVE =
    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="21 8 21 21 3 21 3 8"/><rect x="1" y="3" width="22" height="5"/><line x1="10" y1="12" x2="14" y2="12"/></svg>';
  const ICON_TRASH =
    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>';
  const ICON_CHECK =
    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>';
  const ICON_COPY =
    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
  const ICON_UP =
    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="18 15 12 9 6 15"/></svg>';
  const ICON_HOME =
    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M3 9l9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><polyline points="9 22 9 12 15 12 15 22"/></svg>';

  let activeMenuEl = null;
  let activeMenuKey = null;

  function ensureActiveChat() {
    if (!state.chats[state.activeChatId]) {
      const existing = Object.values(state.chats).sort(
        (a, b) => tsToMs(b.updatedAt || b.startedAt) - tsToMs(a.updatedAt || a.startedAt)
      );
      if (existing.length > 0) {
        state.activeChatId = existing[0].id;
      } else {
        const draft = makeDraftChat(undefined, state.activeWorkspace);
        state.chats[draft.id] = draft;
        state.activeChatId = draft.id;
      }
      saveActiveChatId();
    }
    return state.chats[state.activeChatId];
  }

  function closeChatContextMenu() {
    if (activeMenuEl) {
      activeMenuEl.remove();
      activeMenuEl = null;
    }
    if (activeMenuKey) {
      document
        .querySelectorAll('.chat-item.menu-open, .ws-header.menu-open')
        .forEach((n) => n.classList.remove('menu-open'));
      activeMenuKey = null;
    }
  }

  function handleOutsideClick(target) {
    if (activeMenuEl && !activeMenuEl.contains(target)) {
      closeChatContextMenu();
    }
  }

  function positionMenu(menu, anchorBtn, estHeight = 132) {
    const rect = anchorBtn.getBoundingClientRect
      ? anchorBtn.getBoundingClientRect()
      : { right: 220, bottom: 120, top: 100 };
    const menuWidth = 158;
    const left = Math.min(
      Math.max(8, rect.right - menuWidth),
      (window.innerWidth || 1200) - menuWidth - 10
    );
    const top =
      rect.bottom + estHeight + 12 > (window.innerHeight || 800)
        ? Math.max(8, rect.top - estHeight - 6)
        : rect.bottom + 6;
    menu.style.left = `${left}px`;
    menu.style.top = `${top}px`;
  }

  function openContextMenu(menuKey, anchorBtn, ownerEl, items) {
    const alreadySame = activeMenuKey === menuKey;
    closeChatContextMenu();
    if (alreadySame) return;

    activeMenuKey = menuKey;
    ownerEl.classList.add('menu-open');

    const menu = document.createElement('div');
    menu.className = 'chat-context-menu';

    items.forEach((item) => {
      if (item.sep) {
        const sep = document.createElement('div');
        sep.className = 'chat-menu-sep';
        menu.appendChild(sep);
        return;
      }
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `chat-menu-item${item.danger ? ' danger' : ''}${item.disabled ? ' disabled' : ''}`;
      if (item.title) btn.title = item.title;
      btn.innerHTML = `<span class="chat-menu-icon">${item.icon || ''}</span><span>${MD.escapeHtml(item.label)}</span>`;
      btn.onclick = (e) => {
        e.stopPropagation();
        closeChatContextMenu();
        item.onClick();
      };
      menu.appendChild(btn);
    });

    document.body.appendChild(menu);
    activeMenuEl = menu;
    positionMenu(menu, anchorBtn, items.length * 34 + 16);
  }

  function openChatContextMenu(chat, anchorBtn, itemEl) {
    openContextMenu(`chat:${chat.id}`, anchorBtn, itemEl, [
      {
        icon: ICON_EDIT,
        label: '重命名',
        onClick: () => openRenameConversationModal(chat.id),
      },
      {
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
      },
      { sep: true },
      {
        icon: ICON_TRASH,
        label: '删除对话',
        danger: true,
        onClick: () => confirmDeleteConversation(chat.id),
      },
    ]);
  }

  function openWorkspaceContextMenu(ws, anchorBtn, headerEl) {
    const isActive = ws.path === state.activeWorkspace;
    const canRemove = !isActive && (state.workspaces || []).length > 1;
    const actions = [
      {
        icon: ICON_PLUS,
        label: '在此项目新建对话',
        onClick: () => createNewChat(ws.path),
      },
    ];
    if (!isActive) {
      actions.push({
        icon: ICON_CHECK,
        label: '设为当前项目',
        onClick: async () => {
          await window.DH.switchWorkspace(ws.path);
        },
      });
    }
    actions.push({
      icon: ICON_COPY,
      label: '复制目录路径',
      onClick: async () => {
        try {
          await navigator.clipboard.writeText(ws.path);
          toast('已复制目录路径', 'ok');
        } catch (_) {
          toast(ws.path, 'info');
        }
      },
    });
    if (canRemove) {
      actions.push({ sep: true });
      actions.push({
        icon: ICON_TRASH,
        label: '从列表移除',
        danger: true,
        onClick: () => removeWorkspace(ws.path),
      });
    }
    openContextMenu(`ws:${ws.path}`, anchorBtn, headerEl, actions);
  }

  async function removeWorkspace(wsPath) {
    try {
      const data = await apiFetch(`/v1/workspaces?path=${encodeURIComponent(wsPath)}`, {
        method: 'DELETE',
      });
      state.workspaces = data.workspaces || [];
      state.activeWorkspace = data.active || state.activeWorkspace;
      delete state.collapsedWorkspaces[wsPath];
      window.DH.updateActiveWorkspaceLabel();
      renderSidebar();
      toast('已从项目列表移除（本地文件不受影响）', 'ok');
    } catch (err) {
      toast(`移除失败：${err.message}`, 'err');
    }
  }

  function buildChatSidebarItem(chat, nested = false) {
    const el = document.createElement('div');
    el.className = `chat-item${nested ? ' chat-item-nested' : ''}${chat.id === state.activeChatId ? ' active' : ''}`;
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

    const allChats = Object.values(state.chats).sort((a, b) => {
      if (!a.persisted && b.persisted) return -1;
      if (a.persisted && !b.persisted) return 1;
      return tsToMs(b.updatedAt || b.startedAt) - tsToMs(a.updatedAt || a.startedAt);
    });

    const activeChats = allChats.filter((c) => !c.archived);
    const archivedChats = allChats.filter((c) => c.archived);

    // Projects section header
    const secHead = document.createElement('div');
    secHead.className = 'sidebar-section-head';
    secHead.innerHTML = `
      <span class="sidebar-section-label">项目</span>
      <button type="button" id="open-workspace-btn" class="sidebar-section-btn" title="打开本地项目目录">
        ${ICON_PLUS}<span>打开项目</span>
      </button>
    `;
    const openWsBtn = secHead.querySelector('#open-workspace-btn');
    if (openWsBtn) {
      openWsBtn.onclick = () => openFolderPickerModal();
    }
    container.appendChild(secHead);

    const workspaces = state.workspaces || [];
    const wsPathSet = new Set(workspaces.map((w) => w.path));

    // Bucket active chats by workspace path
    const chatsByWs = new Map();
    const unassignedChats = [];
    activeChats.forEach((chat) => {
      const wsPath = chat.workspaceDir || '';
      if (wsPath && wsPathSet.has(wsPath)) {
        if (!chatsByWs.has(wsPath)) chatsByWs.set(wsPath, []);
        chatsByWs.get(wsPath).push(chat);
      } else {
        unassignedChats.push(chat);
      }
    });

    let renderedGroups = 0;

    workspaces.forEach((ws) => {
      const isActiveWs = ws.path === state.activeWorkspace;
      const wsChats = chatsByWs.get(ws.path) || [];
      const wsNameMatches =
        !q ||
        (ws.name || '').toLowerCase().includes(q) ||
        (ws.path || '').toLowerCase().includes(q);
      const matchingChats = q
        ? wsChats.filter(
            (c) =>
              (c.title || '').toLowerCase().includes(q) ||
              (c.id || '').toLowerCase().includes(q)
          )
        : wsChats;

      if (q && !wsNameMatches && matchingChats.length === 0) {
        return;
      }

      renderedGroups += 1;
      const displayChats = q && !wsNameMatches ? matchingChats : wsChats;
      const hasActiveChat = displayChats.some((c) => c.id === state.activeChatId);
      const defaultCollapsed = !isActiveWs && !hasActiveChat;
      const isCollapsed = q
        ? false
        : ws.path in state.collapsedWorkspaces
          ? Boolean(state.collapsedWorkspaces[ws.path])
          : defaultCollapsed;

      const groupEl = document.createElement('div');
      groupEl.className = `ws-group${isCollapsed ? ' collapsed' : ''}${isActiveWs ? ' is-active' : ''}`;

      const header = document.createElement('div');
      header.className = `ws-header${isActiveWs ? ' active' : ''}`;
      header.title = ws.path;
      header.innerHTML = `
        <span class="ws-toggle" aria-hidden="true">${ICON_CHEVRON}</span>
        <span class="ws-folder-icon">${isActiveWs ? ICON_FOLDER_OPEN : ICON_FOLDER}</span>
        <span class="ws-name">${MD.escapeHtml(ws.name || ws.path)}</span>
        <span class="ws-actions">
          <button type="button" class="ws-act-btn ws-new-chat-btn" title="在此项目新建对话" aria-label="在此项目新建对话">${ICON_PLUS}</button>
          <button type="button" class="ws-act-btn ws-more-btn" title="项目操作" aria-label="项目操作">${ICON_DOTS_V}</button>
        </span>
      `;

      header.onclick = async () => {
        if (!isActiveWs) {
          state.collapsedWorkspaces[ws.path] = false;
          await window.DH.switchWorkspace(ws.path);
          return;
        }
        state.collapsedWorkspaces[ws.path] = !isCollapsed;
        renderSidebar();
      };

      const newBtn = header.querySelector('.ws-new-chat-btn');
      if (newBtn) {
        newBtn.onclick = (e) => {
          e.stopPropagation();
          createNewChat(ws.path);
        };
      }
      const moreBtn = header.querySelector('.ws-more-btn');
      if (moreBtn) {
        moreBtn.onclick = (e) => {
          e.stopPropagation();
          openWorkspaceContextMenu(ws, moreBtn, header);
        };
      }

      groupEl.appendChild(header);

      if (!isCollapsed) {
        const listWrap = document.createElement('div');
        listWrap.className = 'ws-chats';
        if (displayChats.length === 0) {
          const emptyHint = document.createElement('div');
          emptyHint.className = 'ws-empty-hint';
          emptyHint.textContent = '暂无对话';
          listWrap.appendChild(emptyHint);
        } else {
          displayChats.forEach((chat) => {
            listWrap.appendChild(buildChatSidebarItem(chat, true));
          });
        }
        groupEl.appendChild(listWrap);
      }

      container.appendChild(groupEl);
    });

    // Legacy / unassigned conversations (e.g. created before workspace support)
    const filteredUnassigned = unassignedChats.filter(
      (c) =>
        !q ||
        (c.title || '').toLowerCase().includes(q) ||
        (c.id || '').toLowerCase().includes(q)
    );
    if (filteredUnassigned.length > 0) {
      renderedGroups += 1;
      const otherDetails = document.createElement('details');
      otherDetails.className = 'archived-group other-chats-group';
      if (q || filteredUnassigned.some((c) => c.id === state.activeChatId) || workspaces.length === 0) {
        otherDetails.open = true;
      }
      const summary = document.createElement('summary');
      summary.className = 'archived-summary';
      summary.innerHTML = `<span>其他对话</span><span class="chat-item-count">${filteredUnassigned.length}</span>`;
      otherDetails.appendChild(summary);
      const wrap = document.createElement('div');
      wrap.className = 'archived-list';
      filteredUnassigned.forEach((chat) => wrap.appendChild(buildChatSidebarItem(chat, false)));
      otherDetails.appendChild(wrap);
      container.appendChild(otherDetails);
    }

    const filteredArchived = archivedChats.filter(
      (c) =>
        !q ||
        (c.title || '').toLowerCase().includes(q) ||
        (c.id || '').toLowerCase().includes(q)
    );
    if (filteredArchived.length > 0) {
      renderedGroups += 1;
      const archDetails = document.createElement('details');
      archDetails.className = 'archived-group';
      if (q || filteredArchived.some((c) => c.id === state.activeChatId)) {
        archDetails.open = true;
      }
      const summary = document.createElement('summary');
      summary.className = 'archived-summary';
      summary.innerHTML = `<span>已归档</span><span class="chat-item-count">${filteredArchived.length}</span>`;
      archDetails.appendChild(summary);
      const archWrap = document.createElement('div');
      archWrap.className = 'archived-list';
      filteredArchived.forEach((chat) => {
        archWrap.appendChild(buildChatSidebarItem(chat, false));
      });
      archDetails.appendChild(archWrap);
      container.appendChild(archDetails);
    }

    if (renderedGroups === 0) {
      const empty = document.createElement('div');
      empty.className = 'empty-note';
      empty.textContent = q ? '未找到匹配的项目或对话' : '暂无项目';
      container.appendChild(empty);
    }
  }

  // ---------- Local Folder Picker Modal ----------
  function openFolderPickerModal() {
    let currentBrowsePath = state.activeWorkspace || '';

    const wrap = document.createElement('div');
    wrap.className = 'folder-picker';
    wrap.innerHTML = `
      <div class="folder-picker-bar">
        <input id="fp-path-input" class="input" type="text" placeholder="输入或粘贴本地项目绝对路径..." />
        <button type="button" id="fp-go-btn" class="btn btn-sm">前往</button>
      </div>
      <div class="folder-picker-nav">
        <button type="button" id="fp-up-btn" class="btn btn-sm" title="上级目录">${ICON_UP}<span>上级</span></button>
        <button type="button" id="fp-home-btn" class="btn btn-sm" title="主目录">${ICON_HOME}<span>主目录</span></button>
        <span id="fp-current-label" class="folder-picker-current"></span>
      </div>
      <div id="fp-list" class="folder-picker-list">
        <div class="empty-note">加载目录中...</div>
      </div>
    `;

    const pathInput = wrap.querySelector('#fp-path-input');
    const goBtn = wrap.querySelector('#fp-go-btn');
    const upBtn = wrap.querySelector('#fp-up-btn');
    const homeBtn = wrap.querySelector('#fp-home-btn');
    const currentLabel = wrap.querySelector('#fp-current-label');
    const listEl = wrap.querySelector('#fp-list');

    let parentPath = null;
    let homePath = null;

    async function browse(targetPath) {
      listEl.innerHTML = '<div class="empty-note">加载中...</div>';
      try {
        const qs = targetPath ? `?path=${encodeURIComponent(targetPath)}` : '';
        const data = await apiFetch(`/v1/fs/browse${qs}`);
        currentBrowsePath = data.current || '';
        parentPath = data.parent || null;
        homePath = data.home || null;
        pathInput.value = currentBrowsePath;
        currentLabel.textContent = currentBrowsePath;
        currentLabel.title = currentBrowsePath;
        upBtn.disabled = !parentPath;

        const entries = data.entries || [];
        listEl.innerHTML = '';
        if (!entries.length) {
          listEl.innerHTML = '<div class="empty-note">当前目录下没有子文件夹</div>';
          return;
        }
        entries.forEach((entry) => {
          const row = document.createElement('button');
          row.type = 'button';
          row.className = 'folder-picker-item';
          row.title = entry.path;
          row.innerHTML = `<span class="fp-icon">${ICON_FOLDER}</span><span class="fp-name">${MD.escapeHtml(entry.name)}</span>`;
          row.onclick = () => browse(entry.path);
          listEl.appendChild(row);
        });
      } catch (err) {
        listEl.innerHTML = `<div class="empty-note">${MD.escapeHtml(err.message || '无法读取目录')}</div>`;
      }
    }

    goBtn.onclick = () => browse(pathInput.value.trim());
    pathInput.onkeydown = (e) => {
      if (e.key === 'Enter') browse(pathInput.value.trim());
    };
    upBtn.onclick = () => {
      if (parentPath) browse(parentPath);
    };
    homeBtn.onclick = () => browse(homePath || '');

    async function confirmOpen() {
      const target = pathInput.value.trim() || currentBrowsePath;
      if (!target) {
        toast('请输入有效的目录路径', 'err');
        return;
      }
      try {
        const data = await apiFetch('/v1/workspaces', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ path: target, activate: true }),
        });
        state.workspaces = data.workspaces || [];
        state.activeWorkspace = data.active || target;
        state.collapsedWorkspaces[state.activeWorkspace] = false;
        state.workspaceFilesCache = [];
        state.attachedPaths = [];
        if (window.DH.renderAttachedContextBar) {
          window.DH.renderAttachedContextBar();
        }
        window.DH.updateActiveWorkspaceLabel();
        closeModal();
        await createNewChat(state.activeWorkspace, { skipSwitch: true });
        await window.DH.loadStatus();
        toast(`已打开项目：${window.DH.workspaceBasename(state.activeWorkspace)}`, 'ok');
      } catch (err) {
        toast(`打开项目失败：${err.message}`, 'err');
      }
    }

    openModal({
      title: '打开项目目录',
      bodyEl: wrap,
      footerButtons: [
        { label: '取消', onClick: closeModal },
        { label: '打开此目录', cls: 'btn-primary', onClick: confirmOpen },
      ],
    });

    browse(currentBrowsePath);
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

    if (chat.workspaceDir && chat.workspaceDir !== state.activeWorkspace) {
      state.collapsedWorkspaces[chat.workspaceDir] = false;
      await window.DH.switchWorkspace(chat.workspaceDir, { silent: true });
    } else {
      renderSidebar();
    }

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
      if (data.thread?.workspace_dir) chat.workspaceDir = data.thread.workspace_dir;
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

  async function createNewChat(targetWorkspaceDir = '', { skipSwitch = false } = {}) {
    if (state.isSending) {
      toast('请先等待当前回复完成或点击停止', 'info');
      return;
    }
    const wsDir = targetWorkspaceDir || state.activeWorkspace || '';
    if (!skipSwitch && wsDir && wsDir !== state.activeWorkspace) {
      const ok = await window.DH.switchWorkspace(wsDir, { silent: true });
      if (!ok) return;
    }
    if (wsDir) {
      state.collapsedWorkspaces[wsDir] = false;
    }

    const existingDraft = Object.values(state.chats).find(
      (c) => !c.persisted && !c.messages.length && (c.workspaceDir || '') === wsDir
    );
    if (existingDraft) {
      state.activeChatId = existingDraft.id;
      saveActiveChatId();
      renderSidebar();
      window.DH.renderMessages();
      $('chat-input').focus();
      return;
    }
    const draft = makeDraftChat(undefined, wsDir);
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
          if (t.workspace_dir) existing.workspaceDir = t.workspace_dir;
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
            workspaceDir: t.workspace_dir || '',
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
    openFolderPickerModal,
  });
})();
