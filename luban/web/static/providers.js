/* DeepAgents-Hermes Cherry Studio-style Provider & Model Manager + System Tab */
(function () {
  'use strict';
  const { $, MD, state, apiFetch, toast, openModal, closeModal, fmtNum, loadStatus, loadProviders, refreshAll, renderInspector } = window.DH;

  const PROTOCOL_LABELS = {
    openai: 'OpenAI 兼容',
    anthropic: 'Anthropic',
    google_genai: 'Google Gemini',
  };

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

    const getProviders = () => state.providersData?.providers || [];
    const getActive = () => state.providersData?.active || {};

    let addingCustom = getProviders().length === 0;
    let fetchedResult = null;
    let confirmingDeleteId = null;

    const ICON_DOTS_V = '<svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="5" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="12" cy="19" r="1.8"/></svg>';
    const ICON_TRASH = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>';

    if (!state.selectedProviderId) {
      const act = getActive();
      state.selectedProviderId = act.provider_id || getProviders()[0]?.id || null;
    }

    const renderStudio = () => {
      const providers = getProviders();
      const active = getActive();
      if (!providers.length) addingCustom = true;

      // Left provider rail (Clean ghost row `+ 添加模型服务` at top, matching AGY sidebar)
      rail.innerHTML = '<div class="provider-rail-head"></div><div class="provider-rail-list"></div>';
      const addBtn = document.createElement('button');
      addBtn.type = 'button';
      addBtn.className = `provider-add-btn ${addingCustom ? 'active' : ''}`;
      addBtn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg><span>添加模型服务</span>';
      addBtn.onclick = () => {
        addingCustom = true;
        fetchedResult = null;
        renderStudio();
      };
      rail.querySelector('.provider-rail-head').appendChild(addBtn);

      const railList = rail.querySelector('.provider-rail-list');
      if (!providers.length) {
        railList.innerHTML = '<div class="empty-note">尚未添加模型服务<br/>在右侧新建即可使用</div>';
      }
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
          confirmingDeleteId = null;
          state.selectedProviderId = p.id;
          renderStudio();
        };
        railList.appendChild(item);
      });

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
        addingCustom = true;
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
        <div class="entry-text inspector-strong">${MD.escapeHtml(active.model_id || state.statusData?.model || '-')}</div>
        ${active.base_url ? `<div class="inspector-subtext inspector-path">${MD.escapeHtml(active.base_url)}</div>` : ''}
      </div>
      <div class="form-row">
        <select id="quick-model-select" class="select" style="flex:1;"></select>
        <button id="open-provider-studio-btn" class="btn" style="white-space:nowrap;">管理</button>
      </div>
    `;
    const sel = modelCard.querySelector('#quick-model-select');
    providers.forEach((p) => {
      if (!p.models?.length) return;
      if (!p.api_key_configured && p.requires_key && !p.is_active) return;
      const group = document.createElement('optgroup');
      group.label = p.name;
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
      <div class="entry-item"><div class="form-label">工作区路径</div><div class="entry-text inspector-path">${MD.escapeHtml(st.workspace || '-')}</div></div>
      <div class="entry-item">
        <div class="form-label">Shell 安全策略</div>
        <select id="sys-approval-select" class="select">
          <option value="deny_dangerous" ${st.approval_mode === 'deny_dangerous' ? 'selected' : ''}>高危拦截（推荐：拦截危险命令）</option>
          <option value="auto_allow" ${st.approval_mode === 'auto_allow' ? 'selected' : ''}>全部放行（谨慎：自动允许全部命令）</option>
        </select>
      </div>
      <div class="entry-item">
        <div class="form-label">已启用 Toolsets</div>
        <div class="chip-list">${(st.enabled_toolsets || []).map((t) => `<span class="chip">${MD.escapeHtml(t)}</span>`).join('')}</div>
      </div>
    `;
    cfgCard.querySelector('#sys-approval-select').onchange = async (e) => {
      await window.DH.setApprovalMode(e.target.value);
    };
    container.appendChild(cfgCard);

    const authCard = document.createElement('div');
    authCard.className = 'card';
    const hasToken = Boolean((state.token || '').trim());
    authCard.innerHTML = `
      <div class="card-head">
        <span class="card-title">访问鉴权 (Bearer Token)</span>
        <button type="button" id="sys-auth-btn" class="btn btn-sm">${hasToken ? '已配置 · 修改' : '配置'}</button>
      </div>
      <div class="inspector-subtext">
        仅在局域网或服务器启动（--host 0.0.0.0）并启用服务端鉴权时需要；纯本机使用保持留空即可。
      </div>
    `;
    authCard.querySelector('#sys-auth-btn').onclick = () => window.DH.openAuthModal();
    container.appendChild(authCard);
  }


  window.DH._openProviderStudioModal = openProviderStudioModal;
  window.DH._renderSystemTab = renderSystemTab;
})();
