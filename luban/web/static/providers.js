/* DeepAgents-Hermes Cherry Studio-style Provider & Model Manager + System Tab */
(function () {
  'use strict';
  const { $, MD, state, apiFetch, toast, openModal, closeModal, fmtNum, loadStatus, loadProviders, refreshAll, renderInspector } = window.DH;

  const PROTOCOL_LABELS = {
    openai: 'OpenAI 兼容',
    anthropic: 'Anthropic',
    google_genai: 'Google Gemini',
  };

  // ---------- Unified Settings Center (Models, Memory & Learning, Runtime & Security, MCP, System & Auth) ----------
  async function openProviderStudioModal(initialSection = null) {
    const [, cfgRes, mcpRes] = await Promise.all([
      state.providersData ? Promise.resolve() : loadProviders(),
      apiFetch('/v1/config').catch(() => null),
      apiFetch('/v1/mcp').catch(() => null),
    ]);
    let configData = cfgRes;
    let mcpData = mcpRes;

    const studio = document.createElement('div');
    studio.className = 'provider-studio';
    const rail = document.createElement('div');
    rail.className = 'provider-rail';
    const detail = document.createElement('div');
    detail.className = 'provider-detail';
    studio.appendChild(rail);
    studio.appendChild(detail);

    const getProviders = () => state.providersData?.providers || [];
    const getActive = () => state.providersData?.active || {};

    // activeSection: 'provider' | 'add-provider' | 'memory' | 'runtime' | 'system'
    let activeSection = initialSection || (getProviders().length === 0 ? 'add-provider' : 'provider');
    let fetchedResult = null;
    let confirmingDeleteId = null;

    const ICON_DOTS_V = '<svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="5" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="12" cy="19" r="1.8"/></svg>';
    const ICON_TRASH = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>';

    if (!state.selectedProviderId) {
      const act = getActive();
      state.selectedProviderId = act.provider_id || getProviders()[0]?.id || null;
    }

    const GENERAL_NAV = [
      { id: 'memory', label: '记忆与学习' },
      { id: 'runtime', label: '运行与安全' },
      { id: 'mcp', label: 'MCP 服务' },
      { id: 'system', label: '系统与鉴权' },
    ];

    const renderStudio = () => {
      const providers = getProviders();
      const active = getActive();
      if (activeSection === 'provider' && !providers.length) activeSection = 'add-provider';

      // Left navigation rail: Model Services (with inline `+` action) + General Settings
      rail.innerHTML = '<div class="provider-rail-list" style="padding-top:8px;"></div>';
      const railList = rail.querySelector('.provider-rail-list');

      const modelHead = document.createElement('div');
      modelHead.className = 'settings-rail-head';
      modelHead.innerHTML = `
        <span class="settings-rail-label" style="padding:0;">模型服务</span>
        <button type="button" class="settings-rail-add ${activeSection === 'add-provider' ? 'active' : ''}" title="添加模型服务" aria-label="添加模型服务">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>
        </button>
      `;
      modelHead.querySelector('.settings-rail-add').onclick = () => {
        activeSection = 'add-provider';
        fetchedResult = null;
        confirmingDeleteId = null;
        renderStudio();
      };
      railList.appendChild(modelHead);

      if (!providers.length) {
        const emptyAdd = document.createElement('button');
        emptyAdd.type = 'button';
        emptyAdd.className = `provider-add-btn ${activeSection === 'add-provider' ? 'active' : ''}`;
        emptyAdd.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg><span>添加模型服务</span>';
        emptyAdd.onclick = () => {
          activeSection = 'add-provider';
          fetchedResult = null;
          confirmingDeleteId = null;
          renderStudio();
        };
        railList.appendChild(emptyAdd);
      }
      providers.forEach((p) => {
        const item = document.createElement('div');
        item.className = `provider-item ${activeSection === 'provider' && p.id === state.selectedProviderId ? 'selected' : ''}`;
        const isReady = p.api_key_configured || !p.requires_key;
        item.innerHTML = `
          <div class="provider-item-left">
            <span class="provider-dot ${isReady ? 'ready' : ''}" title="${isReady ? '已配置' : '未配置密钥'}"></span>
            <span class="provider-name">${MD.escapeHtml(p.name)}</span>
          </div>
          ${p.is_active ? '<span class="badge badge-user">当前</span>' : `<span class="badge">${(p.models || []).length}</span>`}
        `;
        item.onclick = () => {
          activeSection = 'provider';
          fetchedResult = null;
          confirmingDeleteId = null;
          state.selectedProviderId = p.id;
          renderStudio();
        };
        railList.appendChild(item);
      });

      const sep = document.createElement('div');
      sep.className = 'settings-rail-sep';
      railList.appendChild(sep);

      const genLabel = document.createElement('div');
      genLabel.className = 'settings-rail-label';
      genLabel.textContent = '通用设置';
      railList.appendChild(genLabel);

      GENERAL_NAV.forEach((nav) => {
        const item = document.createElement('div');
        item.className = `provider-item ${activeSection === nav.id ? 'selected' : ''}`;
        item.innerHTML = `<span class="provider-name">${MD.escapeHtml(nav.label)}</span>`;
        item.onclick = () => {
          activeSection = nav.id;
          fetchedResult = null;
          confirmingDeleteId = null;
          renderStudio();
        };
        railList.appendChild(item);
      });

      // Right detail pane
      detail.innerHTML = '';
      if (activeSection === 'memory') {
        renderMemorySettingsPane(detail, configData, (nextCfg) => {
          configData = nextCfg;
        });
        return;
      }
      if (activeSection === 'runtime') {
        renderRuntimeSettingsPane(detail, configData, (nextCfg) => {
          configData = nextCfg;
        });
        return;
      }
      if (activeSection === 'mcp') {
        renderMcpSettingsPane(detail, mcpData, (nextMcp) => {
          mcpData = nextMcp;
        });
        return;
      }
      if (activeSection === 'system') {
        renderSystemSettingsPane(detail, configData);
        return;
      }
      if (activeSection === 'add-provider') {
        renderAddCustomProviderPane(detail, async (newId) => {
          activeSection = 'provider';
          state.selectedProviderId = newId;
          renderStudio();
          renderInspector();
        });
        return;
      }

      const p = providers.find((x) => x.id === state.selectedProviderId) || providers[0];
      if (!p) {
        activeSection = 'add-provider';
        renderStudio();
        return;
      }

      // Header with `⋮` overflow menu
      const head = document.createElement('div');
      head.className = 'card-head';
      head.innerHTML = `
        <div style="display:flex;align-items:center;gap:8px;min-width:0;">
          <span class="provider-pane-title">${MD.escapeHtml(p.name)}</span>
          <span class="badge badge-builtin">${MD.escapeHtml(PROTOCOL_LABELS[p.protocol] || p.protocol)}</span>
          ${p.is_active ? '<span class="badge badge-user">当前使用中</span>' : ''}
        </div>
        <div class="provider-more-wrap">
          <button type="button" class="icon-btn provider-more-btn" data-act="more-provider" title="更多操作" aria-label="更多操作">${ICON_DOTS_V}</button>
          <div class="provider-action-menu" data-menu="provider">
            <button type="button" class="chat-menu-item danger" data-act="req-del-provider">
              <span class="chat-menu-icon">${ICON_TRASH}</span>
              <span>删除此模型服务</span>
            </button>
          </div>
        </div>
      `;
      const moreBtn = head.querySelector('[data-act="more-provider"]');
      const actionMenu = head.querySelector('[data-menu="provider"]');
      if (moreBtn && actionMenu) {
        moreBtn.onclick = (e) => {
          e.stopPropagation();
          actionMenu.classList.toggle('open');
        };
        const closeMenuOnce = (e) => {
          if (!actionMenu.contains(e.target) && e.target !== moreBtn) {
            actionMenu.classList.remove('open');
          }
        };
        detail.onclick = closeMenuOnce;
        head.querySelector('[data-act="req-del-provider"]').onclick = (e) => {
          e.stopPropagation();
          actionMenu.classList.remove('open');
          confirmingDeleteId = p.id;
          renderStudio();
        };
      }
      detail.appendChild(head);

      if (confirmingDeleteId === p.id) {
        const confirmBar = document.createElement('div');
        confirmBar.className = 'inline-confirm-bar';
        confirmBar.innerHTML = `
          <span class="inline-confirm-text">确定要删除模型服务 <strong>「${MD.escapeHtml(p.name)}」</strong> 吗？</span>
          <div class="inline-confirm-actions">
            <button type="button" class="btn btn-sm" data-act="cancel-del">取消</button>
            <button type="button" class="btn btn-danger btn-sm" data-act="confirm-del">确认删除</button>
          </div>
        `;
        confirmBar.querySelector('[data-act="cancel-del"]').onclick = () => {
          confirmingDeleteId = null;
          renderStudio();
        };
        confirmBar.querySelector('[data-act="confirm-del"]').onclick = async () => {
          try {
            state.providersData = await apiFetch(`/v1/providers/${encodeURIComponent(p.id)}`, { method: 'DELETE' });
            confirmingDeleteId = null;
            state.selectedProviderId = getProviders()[0]?.id || null;
            toast(`已删除 ${p.name}`, 'ok');
            renderStudio();
            renderInspector();
          } catch (err) {
            toast(`删除失败：${err.message}`, 'err');
          }
        };
        detail.appendChild(confirmBar);
      }

      // Credentials, Protocol & Base URL
      const credSec = document.createElement('div');
      credSec.className = 'provider-section';
      credSec.innerHTML = `
        <div class="form-row">
          <div style="flex:1;">
            <label class="form-label">服务名称</label>
            <input data-f="name" class="input" placeholder="如：OpenAI / Claude / 中转站" />
          </div>
          <div style="width:170px;">
            <label class="form-label">接口协议风格</label>
            <select data-f="protocol" class="select">
              <option value="openai">OpenAI 兼容</option>
              <option value="anthropic">Anthropic</option>
              <option value="google_genai">Google Gemini</option>
            </select>
          </div>
        </div>
        <div class="provider-field">
          <div class="form-row" style="justify-content:space-between;">
            <label class="form-label">API 密钥（本地服务如 Ollama 可留空）</label>
            <span class="badge ${p.api_key_configured ? 'badge-user' : 'badge-warn'}">${p.api_key_configured ? '已配置' : '未配置'}</span>
          </div>
          <input data-f="api_key" class="input" type="password" autocomplete="new-password" placeholder="${p.api_key_configured ? '已安全保存在 .env，留空保持不变；输入新密钥可覆盖' : '粘贴 API Key（自动以 0600 权限存入 .env）'}" />
        </div>
        <div class="provider-field">
          <label class="form-label">API 地址（Base URL）</label>
          <input data-f="base_url" class="input" placeholder="留空使用对应协议的官方默认地址" />
        </div>
        <div class="form-row" style="margin-top:2px;">
          <button type="button" data-act="save-provider" class="btn btn-primary">保存</button>
          <button type="button" data-act="fetch-models" class="btn">拉取模型</button>
        </div>
      `;
      const fName = credSec.querySelector('[data-f="name"]');
      const fProto = credSec.querySelector('[data-f="protocol"]');
      const fKey = credSec.querySelector('[data-f="api_key"]');
      const fBase = credSec.querySelector('[data-f="base_url"]');
      fName.value = p.name || '';
      fProto.value = p.protocol || 'openai';
      fBase.value = p.base_url || '';

      credSec.querySelector('[data-act="save-provider"]').onclick = async () => {
        try {
          state.providersData = await apiFetch(`/v1/providers/${encodeURIComponent(p.id)}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              name: fName.value.trim() || p.name,
              protocol: fProto.value,
              base_url: fBase.value.trim(),
              api_key: fKey.value.trim() || null,
            }),
          });
          fKey.value = '';
          toast(`已保存 ${fName.value.trim() || p.name} 配置`, 'ok');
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
              protocol: fProto.value,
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
          fetchBtn.textContent = '拉取模型';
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
          btn.className = 'fetched-chip';
          btn.disabled = already;
          btn.textContent = already ? `${mid} ✓` : `+ ${mid}`;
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
          <input data-adv="fallbacks" class="input" placeholder="留空表示不启用" />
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
            ${isCurrent ? '<span class="badge badge-user">使用中</span>' : '<button type="button" class="btn btn-sm model-row-btn" data-act="use">启用</button>'}
            <button type="button" class="model-row-rm" data-act="rm" title="移除模型">✕</button>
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
        <input data-f="new_model" class="input" placeholder="手动输入模型 ID（如 gpt-4.1 / qwen-max）" />
        <button type="button" data-act="add-model" class="btn" style="white-space:nowrap;">添加</button>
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
      title: '设置',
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
      <div class="provider-pane-title">添加模型服务</div>
      <div class="form-grid" style="gap:10px;">
        <div class="provider-field">
          <label class="form-label">服务名称</label>
          <input data-c="name" class="input" placeholder="例如：OpenRouter / SiliconFlow / 公司中转" />
        </div>
        <div class="provider-field">
          <label class="form-label">API 协议类型</label>
          <select data-c="protocol" class="select">
            <option value="openai">OpenAI 兼容（绝大多数中转/国产模型）</option>
            <option value="anthropic">Anthropic 协议</option>
            <option value="google_genai">Google Gemini 协议</option>
          </select>
        </div>
        <div class="provider-field">
          <label class="form-label">API 地址（Base URL）</label>
          <input data-c="base_url" class="input" placeholder="https://openrouter.ai/api/v1" />
        </div>
        <div class="provider-field">
          <label class="form-label">API 密钥（可选，自动安全写入 .env）</label>
          <input data-c="api_key" class="input" type="password" autocomplete="new-password" placeholder="粘贴 API Key" />
        </div>
        <div class="provider-field">
          <label class="form-label">初始模型列表（逗号分隔，可稍后再拉取）</label>
          <input data-c="models" class="input" placeholder="例如：deepseek/deepseek-r1, openai/gpt-4o" />
        </div>
        <div class="form-row" style="margin-top:4px;">
          <button type="button" data-act="create-prov" class="btn btn-primary">创建</button>
        </div>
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

  // ---------- General Settings Panes ----------
  function renderMemorySettingsPane(container, cfg, onSaved) {
    if (!cfg) {
      container.innerHTML = '<div class="empty-note">无法加载配置，请确认后端已重启至最新版本。</div>';
      return;
    }
    const m = cfg.memory || {};
    container.innerHTML = `
      <div class="provider-pane-title">记忆与学习</div>
      <div class="setting-list">
        <div class="setting-row">
          <div class="setting-info">
            <span class="setting-title">启用长期记忆</span>
            <span class="setting-desc">每个新会话首轮冻结加载 MEMORY.md 与 USER.md，守住 Prompt Cache。</span>
          </div>
          <div class="setting-control">
            <label class="setting-toggle">
              <input type="checkbox" data-cfg="memory.enabled" ${m.enabled !== false ? 'checked' : ''} />
              <span class="setting-toggle-track"></span>
            </label>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <span class="setting-title">MEMORY.md 字符上限</span>
            <span class="setting-desc">项目与环境笔记的硬性预算（默认 2200）。</span>
          </div>
          <div class="setting-control">
            <input type="number" class="input" data-cfg="memory.memory_char_limit" min="200" max="50000" step="100" value="${Number(m.memory_char_limit ?? 2200)}" />
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <span class="setting-title">USER.md 字符上限</span>
            <span class="setting-desc">用户画像与个人偏好的硬性预算（默认 1375）。</span>
          </div>
          <div class="setting-control">
            <input type="number" class="input" data-cfg="memory.user_char_limit" min="200" max="50000" step="100" value="${Number(m.user_char_limit ?? 1375)}" />
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <span class="setting-title">学习反思提醒（Learning Nudge）</span>
            <span class="setting-desc">达到阈值后在下轮对话瞬态提醒模型沉淀用户偏好与项目经验（零额外调用、不破缓存）。</span>
          </div>
          <div class="setting-control">
            <label class="setting-toggle">
              <input type="checkbox" data-cfg="memory.learning_nudge_enabled" ${m.learning_nudge_enabled !== false ? 'checked' : ''} />
              <span class="setting-toggle-track"></span>
            </label>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <span class="setting-title">反思触发间隔（轮数）</span>
            <span class="setting-desc">距离上次写入记忆/技能经过多少轮后允许提醒（默认 3）。</span>
          </div>
          <div class="setting-control">
            <input type="number" class="input" data-cfg="memory.learning_nudge_interval_turns" min="1" max="50" step="1" value="${Number(m.learning_nudge_interval_turns ?? 3)}" />
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <span class="setting-title">最少工具调用次数</span>
            <span class="setting-desc">窗口内累计工具调用达到该值时触发（设为 0 则纯聊天也会按轮数触发）。</span>
          </div>
          <div class="setting-control">
            <input type="number" class="input" data-cfg="memory.learning_nudge_min_tool_calls" min="0" max="100" step="1" value="${Number(m.learning_nudge_min_tool_calls ?? 5)}" />
          </div>
        </div>
      </div>
      <div class="form-row" style="margin-top:4px;">
        <button type="button" class="btn btn-primary" data-act="save-mem-cfg">保存</button>
      </div>
    `;

    container.querySelector('[data-act="save-mem-cfg"]').onclick = async () => {
      const payload = {
        memory: {
          enabled: container.querySelector('[data-cfg="memory.enabled"]').checked,
          memory_char_limit: Number(container.querySelector('[data-cfg="memory.memory_char_limit"]').value),
          user_char_limit: Number(container.querySelector('[data-cfg="memory.user_char_limit"]').value),
          learning_nudge_enabled: container.querySelector('[data-cfg="memory.learning_nudge_enabled"]').checked,
          learning_nudge_interval_turns: Number(container.querySelector('[data-cfg="memory.learning_nudge_interval_turns"]').value),
          learning_nudge_min_tool_calls: Number(container.querySelector('[data-cfg="memory.learning_nudge_min_tool_calls"]').value),
        },
      };
      try {
        const res = await apiFetch('/v1/config', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        onSaved(res);
        toast(res.message || '设置已保存', 'ok');
        await refreshAll();
      } catch (err) {
        toast(`保存失败：${err.message}`, 'err');
      }
    };
  }

  function renderRuntimeSettingsPane(container, cfg, onSaved) {
    if (!cfg) {
      container.innerHTML = '<div class="empty-note">无法加载配置，请确认后端已重启至最新版本。</div>';
      return;
    }
    const sec = cfg.security || {};
    const ctx = cfg.context || {};
    const ts = cfg.toolsets || {};
    const sk = cfg.skills || {};
    const loop = cfg.loop || {};
    const mode = sec.approval_mode === 'auto_allow' ? 'auto_allow' : 'deny_dangerous';

    container.innerHTML = `
      <div class="provider-pane-title">运行与安全</div>
      <div class="setting-list">
        <div class="setting-row">
          <div class="setting-info">
            <span class="setting-title">Shell 执行安全策略</span>
            <span class="setting-desc">保存后立即生效并写入 config.yaml；也可随时在底部输入栏临时切换。</span>
          </div>
          <div class="setting-control">
            <select class="select" data-cfg="security.approval_mode">
              <option value="deny_dangerous" ${mode === 'deny_dangerous' ? 'selected' : ''}>高危拦截（推荐）</option>
              <option value="auto_allow" ${mode === 'auto_allow' ? 'selected' : ''}>全部放行（谨慎）</option>
            </select>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <span class="setting-title">启用子代理委派（Subagents）</span>
            <span class="setting-desc">允许拆分子任务并行研究；纯本地编码场景关闭可提速。</span>
          </div>
          <div class="setting-control">
            <label class="setting-toggle">
              <input type="checkbox" data-cfg="toolsets.subagents_enabled" ${ts.subagents_enabled !== false ? 'checked' : ''} />
              <span class="setting-toggle-track"></span>
            </label>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <span class="setting-title">技能安全扫描</span>
            <span class="setting-desc">Agent 创建或修改 SKILL.md 时自动执行威胁扫描并在命中时回滚。</span>
          </div>
          <div class="setting-control">
            <label class="setting-toggle">
              <input type="checkbox" data-cfg="skills.guard_agent_created" ${sk.guard_agent_created !== false ? 'checked' : ''} />
              <span class="setting-toggle-track"></span>
            </label>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <span class="setting-title">Shell 命令超时（秒）</span>
            <span class="setting-desc">单条 Shell 命令最大执行时长（默认 120 秒）。</span>
          </div>
          <div class="setting-control">
            <input type="number" class="input" data-cfg="shell_timeout" min="5" max="1800" step="5" value="${Number(cfg.shell_timeout ?? 120)}" />
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <span class="setting-title">自动上下文压缩阈值</span>
            <span class="setting-desc">上下文窗口占用达到该比例时触发自动摘要压缩（0.2 ~ 0.95，默认 0.5）。</span>
          </div>
          <div class="setting-control">
            <input type="number" class="input" data-cfg="context.auto_compact_threshold" min="0.2" max="0.95" step="0.05" value="${Number(ctx.auto_compact_threshold ?? 0.5)}" />
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <span class="setting-title">单文件上下文上限（字符）</span>
            <span class="setting-desc">工作区上下文文件读取的最大字符数（默认 20000）。</span>
          </div>
          <div class="setting-control">
            <input type="number" class="input" data-cfg="context.max_file_chars" min="1000" max="200000" step="1000" value="${Number(ctx.max_file_chars ?? 20000)}" />
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <span class="setting-title">单轮最大步数</span>
            <span class="setting-desc">单轮对话最多执行的模型与工具推理步数（默认 30）。</span>
          </div>
          <div class="setting-control">
            <input type="number" class="input" data-cfg="loop.max_iterations" min="1" max="200" step="1" value="${Number(loop.max_iterations ?? 30)}" />
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <span class="setting-title">单轮超时（秒）</span>
            <span class="setting-desc">单轮对话最长运行时间预算，不含人工审批等待（默认 300）。</span>
          </div>
          <div class="setting-control">
            <input type="number" class="input" data-cfg="loop.max_turn_seconds" min="10" max="3600" step="10" value="${Number(loop.max_turn_seconds ?? 300)}" />
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-info">
            <span class="setting-title">连续失败熔断次数</span>
            <span class="setting-desc">工具连续调用失败达到该次数后自动熔断并停止本轮（默认 3）。</span>
          </div>
          <div class="setting-control">
            <input type="number" class="input" data-cfg="loop.max_consecutive_tool_failures" min="1" max="20" step="1" value="${Number(loop.max_consecutive_tool_failures ?? 3)}" />
          </div>
        </div>
      </div>
      <div class="form-row" style="margin-top:4px;">
        <button type="button" class="btn btn-primary" data-act="save-runtime-cfg">保存</button>
      </div>
    `;

    container.querySelector('[data-act="save-runtime-cfg"]').onclick = async () => {
      const payload = {
        security: {
          approval_mode: container.querySelector('[data-cfg="security.approval_mode"]').value,
        },
        toolsets: {
          subagents_enabled: container.querySelector('[data-cfg="toolsets.subagents_enabled"]').checked,
        },
        skills: {
          guard_agent_created: container.querySelector('[data-cfg="skills.guard_agent_created"]').checked,
        },
        shell_timeout: Number(container.querySelector('[data-cfg="shell_timeout"]').value),
        context: {
          auto_compact_threshold: Number(container.querySelector('[data-cfg="context.auto_compact_threshold"]').value),
          max_file_chars: Number(container.querySelector('[data-cfg="context.max_file_chars"]').value),
        },
        loop: {
          max_iterations: Number(container.querySelector('[data-cfg="loop.max_iterations"]').value),
          max_turn_seconds: Number(container.querySelector('[data-cfg="loop.max_turn_seconds"]').value),
          max_consecutive_tool_failures: Number(
            container.querySelector('[data-cfg="loop.max_consecutive_tool_failures"]').value
          ),
        },
      };
      try {
        const res = await apiFetch('/v1/config', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        onSaved(res);
        toast(res.message || '设置已保存', 'ok');
        await refreshAll();
      } catch (err) {
        toast(`保存失败：${err.message}`, 'err');
      }
    };
  }

  function renderMcpSettingsPane(container, initialMcp, onUpdated) {
    let mcp = initialMcp;
    let editing = null; // null | { isNew: boolean, server: {...} }
    let testResult = null;
    let confirmingDelName = null;

    const parseKvLines = (raw, sep) => {
      const out = {};
      (raw || '')
        .split('\n')
        .map((l) => l.trim())
        .filter(Boolean)
        .forEach((line) => {
          const idx = line.indexOf(sep);
          if (idx > 0) {
            const k = line.slice(0, idx).trim();
            const v = line.slice(idx + sep.length).trim();
            if (k) out[k] = v;
          }
        });
      return out;
    };

    const fmtKvLines = (obj, sep) =>
      Object.entries(obj || {})
        .map(([k, v]) => `${k}${sep}${v}`)
        .join('\n');

    const draw = () => {
      container.innerHTML = '';
      if (!mcp) {
        container.innerHTML = '<div class="empty-note">无法加载 MCP 配置，请确认后端已重启至最新版本。</div>';
        return;
      }

      const head = document.createElement('div');
      head.className = 'card-head';
      head.innerHTML = `
        <div style="display:flex;align-items:center;gap:8px;">
          <span class="provider-pane-title">MCP 服务</span>
          <span class="badge">${(mcp.loaded_tools || []).length} 个已加载工具</span>
        </div>
        ${editing ? '' : '<button type="button" class="btn" data-act="new-mcp">添加</button>'}
      `;
      const newBtn = head.querySelector('[data-act="new-mcp"]');
      if (newBtn) {
        newBtn.onclick = () => {
          editing = {
            isNew: true,
            server: {
              name: '',
              transport: 'stdio',
              command: 'npx',
              args: [],
              env: {},
              url: '',
              headers: {},
              enabled: true,
            },
          };
          testResult = null;
          confirmingDelName = null;
          draw();
        };
      }
      container.appendChild(head);

      // Inline add/edit form
      if (editing) {
        const s = editing.server;
        const form = document.createElement('div');
        form.className = 'provider-section';
        form.innerHTML = `
          <div class="form-row">
            <div class="provider-field" style="flex:1;">
              <label class="form-label">服务名称（字母/数字/短横线）</label>
              <input data-m="name" class="input" ${editing.isNew ? '' : 'disabled'} placeholder="例如：filesystem / github / docs" />
            </div>
            <div class="provider-field" style="width:165px;">
              <label class="form-label">传输协议</label>
              <select data-m="transport" class="select">
                <option value="stdio">stdio（本地子进程）</option>
                <option value="streamable_http">streamable_http</option>
                <option value="sse">sse</option>
              </select>
            </div>
          </div>
          <div data-m-box="stdio" class="form-grid" style="gap:10px;">
            <div class="provider-field">
              <label class="form-label">启动命令（Command）</label>
              <input data-m="command" class="input" placeholder="例如：npx 或 uvx 或 python" />
            </div>
            <div class="provider-field">
              <label class="form-label">启动参数（每行一个参数）</label>
              <textarea data-m="args" class="textarea" rows="3" placeholder="-y&#10;@modelcontextprotocol/server-filesystem&#10;/path/to/dir"></textarea>
            </div>
            <div class="provider-field">
              <label class="form-label">环境变量（可选，每行 KEY=VALUE）</label>
              <textarea data-m="env" class="textarea" rows="2" placeholder="API_KEY=xxx"></textarea>
            </div>
          </div>
          <div data-m-box="http" class="form-grid" style="gap:10px;display:none;">
            <div class="provider-field">
              <label class="form-label">服务地址（URL）</label>
              <input data-m="url" class="input" placeholder="https://example.com/mcp" />
            </div>
            <div class="provider-field">
              <label class="form-label">请求头（可选，每行 Key: Value）</label>
              <textarea data-m="headers" class="textarea" rows="2" placeholder="Authorization: Bearer xxx"></textarea>
            </div>
          </div>
          <div class="setting-row" style="padding:6px 0;border-bottom:none;">
            <span class="setting-title">启用此 MCP 服务</span>
            <label class="setting-toggle">
              <input type="checkbox" data-m="enabled" ${s.enabled !== false ? 'checked' : ''} />
              <span class="setting-toggle-track"></span>
            </label>
          </div>
          <div class="form-row">
            <button type="button" class="btn btn-primary" data-act="save-mcp">保存</button>
            <button type="button" class="btn" data-act="test-mcp-form">测试连通性</button>
            <button type="button" class="btn" data-act="cancel-mcp">取消</button>
          </div>
        `;

        const fName = form.querySelector('[data-m="name"]');
        const fTrans = form.querySelector('[data-m="transport"]');
        const fCmd = form.querySelector('[data-m="command"]');
        const fArgs = form.querySelector('[data-m="args"]');
        const fEnv = form.querySelector('[data-m="env"]');
        const fUrl = form.querySelector('[data-m="url"]');
        const fHeaders = form.querySelector('[data-m="headers"]');
        const fEnabled = form.querySelector('[data-m="enabled"]');
        const boxStdio = form.querySelector('[data-m-box="stdio"]');
        const boxHttp = form.querySelector('[data-m-box="http"]');

        fName.value = s.name || '';
        fTrans.value = s.transport || 'stdio';
        fCmd.value = s.command || '';
        fArgs.value = (s.args || []).join('\n');
        fEnv.value = fmtKvLines(s.env, '=');
        fUrl.value = s.url || '';
        fHeaders.value = fmtKvLines(s.headers, ': ');

        const syncTransportUI = () => {
          const isStdio = fTrans.value === 'stdio';
          boxStdio.style.display = isStdio ? 'flex' : 'none';
          boxHttp.style.display = isStdio ? 'none' : 'flex';
        };
        fTrans.onchange = syncTransportUI;
        syncTransportUI();

        const collectPayload = () => ({
          transport: fTrans.value,
          command: fCmd.value.trim() || null,
          args: fArgs.value
            .split('\n')
            .map((a) => a.trim())
            .filter(Boolean),
          env: parseKvLines(fEnv.value, '='),
          url: fUrl.value.trim() || null,
          headers: parseKvLines(fHeaders.value, ':'),
          enabled: fEnabled.checked,
        });

        form.querySelector('[data-act="cancel-mcp"]').onclick = () => {
          editing = null;
          testResult = null;
          draw();
        };

        const testFormBtn = form.querySelector('[data-act="test-mcp-form"]');
        testFormBtn.onclick = async () => {
          const srvName = fName.value.trim() || 'preview';
          testFormBtn.disabled = true;
          testFormBtn.textContent = '测试中...';
          try {
            const res = await apiFetch(`/v1/mcp/${encodeURIComponent(srvName)}/test`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(collectPayload()),
            });
            testResult = res;
            toast(`连通成功（${res.latency_ms}ms），发现 ${res.count} 个工具`, 'ok');
            draw();
          } catch (err) {
            toast(err.message, 'err');
            testFormBtn.disabled = false;
            testFormBtn.textContent = '测试连通性';
          }
        };

        form.querySelector('[data-act="save-mcp"]').onclick = async () => {
          const srvName = fName.value.trim();
          if (!srvName) return toast('请输入 MCP 服务名称', 'err');
          try {
            const res = await apiFetch(`/v1/mcp/${encodeURIComponent(srvName)}`, {
              method: 'PUT',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(collectPayload()),
            });
            mcp = res;
            onUpdated(res);
            editing = null;
            testResult = null;
            toast(res.warning || res.message || 'MCP 服务已保存', res.warning ? 'info' : 'ok');
            await refreshAll();
            draw();
          } catch (err) {
            toast(`保存失败：${err.message}`, 'err');
          }
        };

        container.appendChild(form);
      }

      // Test result tools preview
      if (testResult) {
        const resBox = document.createElement('div');
        resBox.className = 'fetched-box';
        resBox.innerHTML = `
          <div class="card-head">
            <span class="form-label" style="margin:0;">${MD.escapeHtml(testResult.name)} 发现 ${testResult.count} 个工具（${testResult.latency_ms}ms）</span>
            <button type="button" class="btn btn-sm" data-act="close-mcp-test">收起</button>
          </div>
          <div class="chip-list">
            ${(testResult.tools || []).map((t) => `<span class="chip" title="${MD.escapeHtml(t.description || '')}">${MD.escapeHtml(t.name)}</span>`).join('') || '<span class="setting-desc">未暴露任何工具</span>'}
          </div>
        `;
        resBox.querySelector('[data-act="close-mcp-test"]').onclick = () => {
          testResult = null;
          draw();
        };
        container.appendChild(resBox);
      }

      // Existing MCP servers list
      const servers = mcp.servers || [];
      if (!servers.length && !editing) {
        const empty = document.createElement('div');
        empty.className = 'empty-note';
        empty.textContent = '尚未配置外部 MCP 服务，点击右上角「添加」接入本地 stdio 或远程 HTTP/SSE 服务。';
        container.appendChild(empty);
        return;
      }

      if (servers.length) {
        const list = document.createElement('div');
        list.className = 'setting-list';
        servers.forEach((srv) => {
          const row = document.createElement('div');
          row.className = 'setting-row';
          const endpoint =
            srv.transport === 'stdio'
              ? [srv.command, ...(srv.args || [])].filter(Boolean).join(' ')
              : srv.url || '-';
          row.innerHTML = `
            <div class="setting-info" style="flex:1;">
              <div style="display:flex;align-items:center;gap:7px;">
                <span class="provider-dot ${srv.enabled ? 'ready' : ''}"></span>
                <span class="setting-title">${MD.escapeHtml(srv.name)}</span>
                <span class="badge">${MD.escapeHtml(srv.transport)}</span>
              </div>
              <span class="setting-desc" style="word-break:break-all;">${MD.escapeHtml(endpoint)}</span>
            </div>
            <div class="setting-control">
              <label class="setting-toggle" title="${srv.enabled ? '已启用' : '已停用'}">
                <input type="checkbox" data-act="toggle" ${srv.enabled ? 'checked' : ''} />
                <span class="setting-toggle-track"></span>
              </label>
              <button type="button" class="btn btn-sm model-row-btn" data-act="test">测试</button>
              <button type="button" class="btn btn-sm model-row-btn" data-act="edit">编辑</button>
              <button type="button" class="model-row-rm" data-act="del" title="删除">✕</button>
            </div>
          `;

          row.querySelector('[data-act="toggle"]').onchange = async (e) => {
            try {
              const res = await apiFetch(`/v1/mcp/${encodeURIComponent(srv.name)}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                  transport: srv.transport,
                  command: srv.command,
                  args: srv.args || [],
                  env: srv.env || {},
                  url: srv.url,
                  headers: srv.headers || {},
                  enabled: e.target.checked,
                }),
              });
              mcp = res;
              onUpdated(res);
              toast(res.warning || (e.target.checked ? `已启用 ${srv.name}` : `已停用 ${srv.name}`), res.warning ? 'info' : 'ok');
              await refreshAll();
              draw();
            } catch (err) {
              toast(`切换失败：${err.message}`, 'err');
              draw();
            }
          };

          const tBtn = row.querySelector('[data-act="test"]');
          tBtn.onclick = async () => {
            tBtn.disabled = true;
            tBtn.textContent = '测试中...';
            try {
              const res = await apiFetch(`/v1/mcp/${encodeURIComponent(srv.name)}/test`, { method: 'POST' });
              testResult = res;
              toast(`连通成功（${res.latency_ms}ms），发现 ${res.count} 个工具`, 'ok');
              draw();
            } catch (err) {
              toast(err.message, 'err');
              tBtn.disabled = false;
              tBtn.textContent = '测试';
            }
          };

          row.querySelector('[data-act="edit"]').onclick = () => {
            editing = { isNew: false, server: { ...srv } };
            testResult = null;
            confirmingDelName = null;
            draw();
          };

          row.querySelector('[data-act="del"]').onclick = () => {
            confirmingDelName = srv.name;
            draw();
          };

          list.appendChild(row);

          if (confirmingDelName === srv.name) {
            const bar = document.createElement('div');
            bar.className = 'inline-confirm-bar';
            bar.style.margin = '4px 0 8px';
            bar.innerHTML = `
              <span class="inline-confirm-text">确定删除 MCP 服务 <strong>「${MD.escapeHtml(srv.name)}」</strong> 吗？</span>
              <div class="inline-confirm-actions">
                <button type="button" class="btn btn-sm" data-act="cancel-del">取消</button>
                <button type="button" class="btn btn-danger btn-sm" data-act="confirm-del">确认删除</button>
              </div>
            `;
            bar.querySelector('[data-act="cancel-del"]').onclick = () => {
              confirmingDelName = null;
              draw();
            };
            bar.querySelector('[data-act="confirm-del"]').onclick = async () => {
              try {
                const res = await apiFetch(`/v1/mcp/${encodeURIComponent(srv.name)}`, { method: 'DELETE' });
                mcp = res;
                onUpdated(res);
                confirmingDelName = null;
                toast(res.message || `已删除 ${srv.name}`, 'ok');
                await refreshAll();
                draw();
              } catch (err) {
                toast(`删除失败：${err.message}`, 'err');
              }
            };
            list.appendChild(bar);
          }
        });
        container.appendChild(list);
      }
    };

    draw();
  }

  function renderSystemSettingsPane(container, cfg) {
    const st = state.statusData || {};
    const u = st.usage || {};
    const toolsets = st.enabled_toolsets || cfg?.toolsets?.enabled || [];

    container.innerHTML = `
      <div class="provider-pane-title">系统与鉴权</div>
      <div class="provider-section">
        <div class="provider-field">
          <label class="form-label">访问鉴权（Gateway Bearer Token）</label>
          <div class="form-row">
            <input data-sys="token" class="input" type="password" autocomplete="new-password" placeholder="仅局域网或开启服务端鉴权时填写，本机留空即可" />
            <button type="button" class="btn btn-primary" data-act="save-token" style="white-space:nowrap;">保存</button>
          </div>
        </div>
      </div>
      <div class="provider-section">
        <div class="card-head">
          <span class="setting-title">累计用量统计</span>
          <span class="badge">${u.session_count || 0} 个归档段</span>
        </div>
        <div class="stat-grid">
          <div class="stat-box"><div class="stat-label">输入 Tokens</div><div class="stat-val">${fmtNum(u.input_tokens)}</div></div>
          <div class="stat-box"><div class="stat-label">输出 Tokens</div><div class="stat-val">${fmtNum(u.output_tokens)}</div></div>
          <div class="stat-box"><div class="stat-label">缓存命中 Tokens</div><div class="stat-val">${fmtNum(u.cache_read_tokens)}</div></div>
          <div class="stat-box"><div class="stat-label">工具调用次数</div><div class="stat-val">${fmtNum(u.tool_call_count)}</div></div>
        </div>
      </div>
      <div class="provider-section">
        <div class="setting-list">
          <div class="setting-row">
            <div class="setting-info">
              <span class="setting-title">当前工作区路径</span>
              <span class="setting-kv-val">${MD.escapeHtml(st.workspace || '-')}</span>
            </div>
          </div>
          <div class="setting-row">
            <div class="setting-info">
              <span class="setting-title">配置文件路径</span>
              <span class="setting-kv-val">${MD.escapeHtml(cfg?.config_path || '~/.luban/config.yaml')}</span>
            </div>
          </div>
          <div class="setting-row">
            <div class="setting-info">
              <span class="setting-title">已启用 Toolsets</span>
              <div class="chip-list" style="margin-top:4px;">${toolsets.map((t) => `<span class="chip">${MD.escapeHtml(t)}</span>`).join('') || '<span class="setting-desc">-</span>'}</div>
            </div>
          </div>
        </div>
      </div>
    `;

    const tokenInp = container.querySelector('[data-sys="token"]');
    tokenInp.value = state.token || '';
    container.querySelector('[data-act="save-token"]').onclick = async () => {
      state.token = tokenInp.value.trim();
      try {
        localStorage.setItem('dh_bearer_token', state.token);
      } catch (_) {}
      await refreshAll();
      toast(state.token ? 'Token 已更新并重新连接' : '已清空 Token', 'ok');
    };
  }

  window.DH._openProviderStudioModal = openProviderStudioModal;
})();
