/* Luban Workbench Composer (Slash Autocomplete, Context Picker, Model & Security Popovers) */
(function () {
  'use strict';

  const { $, MD, state, apiFetch, toast, loadStatus, loadProviders, renderInspector } = window.DH;

  const SLASH_COMMANDS = [
    { cmd: '/init', desc: '分析当前项目并生成或更新 AGENTS.md' },
    { cmd: '/clear', desc: '清空当前上下文、开启新会话' },
    { cmd: '/new', desc: '开启新上下文线程并归档当前段' },
    { cmd: '/resume', desc: '查看并恢复最近的历史会话（/resume 1 或 /resume last）' },
    { cmd: '/compact', desc: '压缩当前对话历史并切分归档（支持聚焦说明）' },
    { cmd: '/context', desc: '查看当前上下文窗口、消息数与记忆占用拆解' },
    { cmd: '/usage', desc: '查看当前会话与历史累计 Token 与缓存命中率' },
    { cmd: '/status', desc: '查看当前工作区、模型端点、密钥与运行状态' },
    { cmd: '/memory', desc: '查看或写入长期记忆（/memory add|user <内容>）' },
    { cmd: '/undo', desc: '撤销上一轮对话状态' },
    { cmd: '/retry', desc: '重发刚才被撤销的问题' },
    { cmd: '/skills', desc: '列出全部可用内置与用户技能' },
    { cmd: '/review', desc: '调用独立只读评审器审查当前工作区变更（/review [关注点]）' },
    { cmd: '/stop', desc: '取消当前正在执行的轮次' },
    { cmd: '/help', desc: '显示可用斜杠命令说明' },
  ];

  const APPROVAL_META = {
    deny_dangerous: {
      label: '高危拦截',
      desc: '普通安全命令自动放行；检测到 rm -rf、sudo、curl | sh 等高危命令时自动拦截拒绝（推荐）。',
      cls: '',
    },
    auto_allow: {
      label: '全部放行',
      desc: '所有 Shell 命令均直接执行，不拦截高危操作（仅建议在隔离环境或信任任务中开启）。',
      cls: 'status-tag-danger',
    },
    prompt: {
      label: '人工审批',
      desc: '遇到高危命令时暂停并等待终端人工确认。',
      cls: '',
    },
  };

  const ICON_FILE_SM =
    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>';
  const ICON_FOLDER_SM =
    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>';
  const ICON_UPLOAD_SM =
    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>';

  const POPOVER_REGISTRY = [
    { key: 'context', popId: 'context-popover', btnId: 'add-context-btn' },
    { key: 'model', popId: 'model-popover', btnId: 'status-model' },
    { key: 'security', popId: 'security-popover', btnId: 'status-approval' },
  ];

  // ---------- Unified Popover Manager ----------
  function closeAllPopovers(exceptKey = null) {
    POPOVER_REGISTRY.forEach(({ key, popId, btnId }) => {
      if (key === exceptKey) return;
      const pop = $(popId);
      if (pop) pop.classList.remove('open');
      const btn = $(btnId);
      if (btn) btn.classList.remove('open');
    });
  }

  function handlePopoverOutsideClick(target) {
    POPOVER_REGISTRY.forEach(({ popId, btnId }) => {
      const pop = $(popId);
      const btn = $(btnId);
      if (pop && pop.classList.contains('open') && !pop.contains(target) && btn && !btn.contains(target)) {
        pop.classList.remove('open');
        btn.classList.remove('open');
      }
    });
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

  // ---------- Security Policy Pill & Popover ----------
  function getApprovalMeta(mode) {
    return APPROVAL_META[mode] || { label: mode || '高危拦截', desc: '', cls: '' };
  }

  function renderApprovalPill(mode) {
    const el = $('status-approval');
    if (!el) return;
    const meta = getApprovalMeta(mode);
    const labelEl = el.querySelector('.approval-label');
    if (labelEl) {
      labelEl.textContent = meta.label;
    } else {
      el.textContent = meta.label;
    }
    el.title = `Shell 安全策略：${meta.label}（点击切换）`;
    el.classList.toggle('danger', mode === 'auto_allow');
  }

  async function setApprovalMode(mode) {
    try {
      const res = await apiFetch('/v1/security', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ approval_mode: mode }),
      });
      if (state.statusData) state.statusData.approval_mode = res.approval_mode;
      renderApprovalPill(res.approval_mode);
      renderInspector();
      toast(res.message || '安全策略已更新', 'ok');
    } catch (err) {
      toast(`切换失败：${err.message}`, 'err');
    }
  }

  function toggleSecurityPopover() {
    const pop = $('security-popover');
    const btn = $('status-approval');
    if (!pop || !btn) return;
    if (pop.classList.contains('open')) {
      closeAllPopovers();
      return;
    }
    closeAllPopovers('security');

    const current = state.statusData?.approval_mode || 'deny_dangerous';
    pop.innerHTML = '';

    const listWrap = document.createElement('div');
    listWrap.className = 'model-popover-list';

    const head = document.createElement('div');
    head.className = 'model-popover-group';
    head.innerHTML = '<span>Shell 执行安全策略</span>';
    listWrap.appendChild(head);

    ['deny_dangerous', 'auto_allow'].forEach((modeKey) => {
      const meta = getApprovalMeta(modeKey);
      const isCur = current === modeKey;
      const item = document.createElement('button');
      item.type = 'button';
      item.className = `security-popover-item${isCur ? ' active' : ''}${modeKey === 'auto_allow' ? ' danger-opt' : ''}`;
      item.innerHTML = `
        <div class="security-popover-top">
          <span class="security-popover-title">${MD.escapeHtml(meta.label)}</span>
          <span class="badge ${modeKey === 'auto_allow' ? 'badge-err' : ''}">${isCur ? '当前' : modeKey === 'auto_allow' ? '谨慎' : '推荐'}</span>
        </div>
        <div class="security-popover-desc">${MD.escapeHtml(meta.desc)}</div>
      `;
      item.onclick = async (e) => {
        e.stopPropagation();
        closeAllPopovers();
        if (!isCur) {
          await setApprovalMode(modeKey);
        }
      };
      listWrap.appendChild(item);
    });

    pop.appendChild(listWrap);
    pop.classList.add('open');
    btn.classList.add('open');
  }

  // ---------- `+` Context Picker & Attached Chips ----------
  function renderAttachedContextBar() {
    const bar = $('attached-context-bar');
    if (!bar) return;
    const total = state.attachedPaths.length + state.attachedFiles.length;
    if (!total) {
      bar.style.display = 'none';
      bar.innerHTML = '';
      return;
    }
    bar.style.display = 'flex';
    bar.innerHTML = '';

    state.attachedPaths.forEach((p) => {
      const isDir = p.endsWith('/');
      const chip = document.createElement('span');
      chip.className = 'attached-chip';
      chip.innerHTML = `<span class="attached-chip-icon">${isDir ? ICON_FOLDER_SM : ICON_FILE_SM}</span><span class="attached-chip-text">${MD.escapeHtml(p)}</span><button type="button" class="attached-chip-rm" title="移除">×</button>`;
      chip.querySelector('.attached-chip-rm').onclick = () => {
        state.attachedPaths = state.attachedPaths.filter((x) => x !== p);
        renderAttachedContextBar();
      };
      bar.appendChild(chip);
    });

    state.attachedFiles.forEach((f, idx) => {
      const chip = document.createElement('span');
      chip.className = 'attached-chip uploaded';
      chip.innerHTML = `<span class="attached-chip-icon">${ICON_UPLOAD_SM}</span><span class="attached-chip-text">${MD.escapeHtml(f.name)}</span><button type="button" class="attached-chip-rm" title="移除">×</button>`;
      chip.querySelector('.attached-chip-rm').onclick = () => {
        state.attachedFiles.splice(idx, 1);
        renderAttachedContextBar();
      };
      bar.appendChild(chip);
    });
  }

  async function toggleContextPopover() {
    const pop = $('context-popover');
    const btn = $('add-context-btn');
    if (!pop || !btn) return;
    if (pop.classList.contains('open')) {
      closeAllPopovers();
      return;
    }
    closeAllPopovers('context');

    pop.innerHTML = `
      <div class="context-popover-search">
        <input id="context-search-input" class="input" type="search" placeholder="搜索工作区文件或目录..." />
      </div>
      <div id="context-files-list" class="model-popover-list">
        <div class="empty-note">加载工作区文件中...</div>
      </div>
      <div class="model-popover-foot">
        <button type="button" id="context-upload-btn" class="model-popover-manage context-upload-btn">
          ${ICON_UPLOAD_SM}<span>从本机上传文件作为上下文…</span>
        </button>
      </div>
    `;
    pop.classList.add('open');
    btn.classList.add('open');

    const searchInp = pop.querySelector('#context-search-input');
    const listEl = pop.querySelector('#context-files-list');
    pop.querySelector('#context-upload-btn').onclick = (e) => {
      e.stopPropagation();
      closeAllPopovers();
      const fileInp = $('context-file-input');
      if (fileInp) {
        fileInp.value = '';
        fileInp.click();
      }
    };

    const drawEntries = (entries) => {
      listEl.innerHTML = '';
      if (!entries.length) {
        listEl.innerHTML = '<div class="empty-note">未找到匹配的文件或目录</div>';
        return;
      }
      const head = document.createElement('div');
      head.className = 'model-popover-group';
      head.innerHTML = '<span>工作区文件与目录</span><span>点击挂载</span>';
      listEl.appendChild(head);

      entries.forEach((entry) => {
        const selected = state.attachedPaths.includes(entry.path);
        const item = document.createElement('button');
        item.type = 'button';
        item.className = `model-popover-item context-file-item${selected ? ' active' : ''}`;
        item.innerHTML = `
          <span class="context-file-left">
            <span class="context-file-icon">${entry.is_dir ? ICON_FOLDER_SM : ICON_FILE_SM}</span>
            <span class="model-popover-id">${MD.escapeHtml(entry.path)}</span>
          </span>
          ${selected ? '<span class="model-popover-check">✓</span>' : ''}
        `;
        item.onclick = (e) => {
          e.stopPropagation();
          if (state.attachedPaths.includes(entry.path)) {
            state.attachedPaths = state.attachedPaths.filter((x) => x !== entry.path);
          } else {
            if (state.attachedPaths.length >= 20) {
              toast('单次最多挂载 20 个工作区路径', 'err');
              return;
            }
            state.attachedPaths.push(entry.path);
          }
          renderAttachedContextBar();
          drawEntries(entries);
        };
        listEl.appendChild(item);
      });
    };

    const fetchAndDraw = async (q = '') => {
      try {
        const data = await apiFetch(`/v1/workspace/files?q=${encodeURIComponent(q)}&limit=50`);
        state.workspaceFilesCache = data.entries || [];
        drawEntries(state.workspaceFilesCache);
      } catch (err) {
        listEl.innerHTML = `<div class="empty-note">加载失败：${MD.escapeHtml(err.message)}</div>`;
      }
    };

    let timer = null;
    searchInp.oninput = () => {
      clearTimeout(timer);
      timer = setTimeout(() => fetchAndDraw(searchInp.value.trim()), 120);
    };
    searchInp.onclick = (e) => e.stopPropagation();
    setTimeout(() => searchInp.focus(), 20);
    await fetchAndDraw('');
  }

  function handleLocalFileUpload(files) {
    if (!files || !files.length) return;
    Array.from(files).forEach((file) => {
      if (state.attachedFiles.length >= 10) {
        toast('单次最多上传 10 个本机文件', 'err');
        return;
      }
      if (file.size > 100 * 1024) {
        toast(`${file.name} 超过 100KB 上限，已跳过`, 'err');
        return;
      }
      const reader = new FileReader();
      reader.onload = () => {
        const content = typeof reader.result === 'string' ? reader.result : '';
        state.attachedFiles.push({ name: file.name, content });
        renderAttachedContextBar();
      };
      reader.readAsText(file);
    });
  }

  // ---------- Quick Model Switcher Popover ----------
  function shortModelLabel(spec) {
    if (!spec) return '未配置模型';
    const idx = spec.indexOf(':');
    return idx >= 0 ? spec.slice(idx + 1) : spec;
  }

  async function toggleQuickModelMenu() {
    const pop = $('model-popover');
    const btn = $('status-model');
    if (!pop || !btn) return;
    if (pop.classList.contains('open')) {
      closeAllPopovers();
      return;
    }
    closeAllPopovers('model');

    if (!state.providersData) {
      await loadProviders();
    }
    const pData = state.providersData || {};
    const providers = pData.providers || [];
    const active = pData.active || {};

    pop.innerHTML = '';
    const listWrap = document.createElement('div');
    listWrap.className = 'model-popover-list';

    const readyProviders = providers
      .filter((p) => (p.models || []).length > 0 && (p.api_key_configured || !p.requires_key || p.is_active))
      .sort((a, b) => (b.is_active ? 1 : 0) - (a.is_active ? 1 : 0));

    if (!readyProviders.length) {
      listWrap.innerHTML = '<div class="empty-note">暂无已就绪的模型，请点击下方配置服务商与密钥</div>';
    } else {
      readyProviders.forEach((p) => {
        const groupHead = document.createElement('div');
        groupHead.className = 'model-popover-group';
        groupHead.innerHTML = `
          <span>${MD.escapeHtml(p.name)}</span>
          <span class="model-popover-status ready">已就绪</span>
        `;
        listWrap.appendChild(groupHead);

        (p.models || []).forEach((mid) => {
          const isCurrent = p.id === active.provider_id && mid === active.model_id;
          const item = document.createElement('button');
          item.type = 'button';
          item.className = `model-popover-item${isCurrent ? ' active' : ''}`;
          item.innerHTML = `
            <span class="model-popover-id">${MD.escapeHtml(mid)}</span>
            ${isCurrent ? '<span class="model-popover-check">✓</span>' : ''}
          `;
          item.onclick = async (e) => {
            e.stopPropagation();
            closeAllPopovers();
            if (isCurrent) return;
            try {
              const res = await apiFetch(`/v1/providers/${encodeURIComponent(p.id)}/activate`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ model_id: mid }),
              });
              state.providersData = res;
              toast(res.message || `已切换到 ${mid}`, 'ok');
              await loadStatus();
              renderInspector();
            } catch (err) {
              toast(`切换失败：${err.message}`, 'err');
            }
          };
          listWrap.appendChild(item);
        });
      });
    }

    pop.appendChild(listWrap);

    const foot = document.createElement('div');
    foot.className = 'model-popover-foot';
    const manageBtn = document.createElement('button');
    manageBtn.type = 'button';
    manageBtn.className = 'model-popover-manage';
    manageBtn.textContent = '管理服务商与密钥配置…';
    manageBtn.onclick = (e) => {
      e.stopPropagation();
      closeAllPopovers();
      window.DH.openProviderStudioModal();
    };
    foot.appendChild(manageBtn);
    pop.appendChild(foot);

    pop.classList.add('open');
    btn.classList.add('open');
  }

  Object.assign(window.DH, {
    updateSlashMenu,
    closeSlashMenu,
    autoResizeInput,
    getApprovalMeta,
    renderApprovalPill,
    setApprovalMode,
    renderAttachedContextBar,
    toggleContextPopover,
    handleLocalFileUpload,
    toggleSecurityPopover,
    toggleQuickModelMenu,
    shortModelLabel,
    closeAllPopovers,
    handlePopoverOutsideClick,
  });
})();
