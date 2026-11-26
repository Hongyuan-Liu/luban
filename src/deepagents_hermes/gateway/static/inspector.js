/* DeepAgents-Hermes Right Inspector (Memory, Skills, Transcript Modal) */
(function () {
  'use strict';
  const { $, MD, state, apiFetch, toast, openModal, closeModal, fmtTime, loadMemory, loadSkills } = window.DH;

  // ---------- Right Inspector Rendering ----------
  function renderInspector() {
    const body = $('inspector-body');
    body.innerHTML = '';
    if (state.activeTab === 'memory') renderMemoryTab(body);
    else if (state.activeTab === 'skills') renderSkillsTab(body);
    else if (state.activeTab === 'system') window.DH.renderSystemTab(body);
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


  window.DH._renderInspector = renderInspector;
  window.DH._openSessionTranscriptModal = openSessionTranscriptModal;
})();
