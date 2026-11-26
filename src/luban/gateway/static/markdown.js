/* Zero-dependency XSS-safe Markdown & lightweight code syntax renderer. */
(function (global) {
  'use strict';

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function highlightCode(code, lang) {
    const safe = escapeHtml(code);
    const l = (lang || '').toLowerCase();
    if (!l || l === 'text' || l === 'txt' || l === 'plain') return safe;

    // Tokenize comments and strings first so keywords inside them are untouched.
    const tokens = [];
    const stash = (cls, text) => {
      const idx = tokens.length;
      tokens.push(`<span class="tok-${cls}">${text}</span>`);
      return `\x00T${idx}\x00`;
    };

    let out = safe;
    // Comments
    if (['py', 'python', 'bash', 'sh', 'zsh', 'yaml', 'yml', 'toml'].includes(l)) {
      out = out.replace(/(^|\s)(#[^\n]*)/gm, (_, pre, c) => pre + stash('cm', c));
    } else {
      out = out.replace(/(\/\/[^\n]*|\/\*[\s\S]*?\*\/)/g, (m) => stash('cm', m));
    }
    // Strings
    out = out.replace(/(&quot;(?:\\.|[^&]|&(?!quot;))*?&quot;|&#39;(?:\\.|[^&]|&(?!#39;))*?&#39;|`[^`]*`)/g, (m) =>
      stash('str', m)
    );
    // Numbers
    out = out.replace(/\b(\d+(?:\.\d+)?)\b/g, '<span class="tok-num">$1</span>');
    // Keywords
    const kwMap = {
      py: 'def|class|return|import|from|as|if|elif|else|for|while|try|except|finally|with|async|await|yield|pass|break|continue|lambda|True|False|None|in|is|not|and|or|raise',
      js: 'function|const|let|var|return|import|export|from|default|if|else|for|while|try|catch|finally|async|await|class|new|this|true|false|null|undefined|typeof|switch|case|break',
      bash: 'if|then|else|elif|fi|for|in|do|done|while|case|esac|export|local|return|echo|cd|ls|rm|mkdir|grep|curl|python|pytest',
      sql: 'SELECT|FROM|WHERE|INSERT|INTO|VALUES|UPDATE|SET|DELETE|CREATE|TABLE|INDEX|JOIN|LEFT|INNER|ON|ORDER|BY|GROUP|LIMIT|AND|OR|NOT|NULL|AS|DISTINCT|MATCH',
      json: 'true|false|null',
    };
    let kw = kwMap.js;
    if (['py', 'python'].includes(l)) kw = kwMap.py;
    else if (['bash', 'sh', 'zsh', 'shell'].includes(l)) kw = kwMap.bash;
    else if (l === 'sql') kw = kwMap.sql;
    else if (l === 'json') kw = kwMap.json;

    const flags = l === 'sql' ? 'gi' : 'g';
    out = out.replace(new RegExp(`\\b(${kw})\\b`, flags), '<span class="tok-kw">$1</span>');

    return out.replace(/\x00T(\d+)\x00/g, (_, idx) => tokens[Number(idx)]);
  }

  function renderInline(text) {
    const codeSpans = [];
    let s = escapeHtml(text);

    // Inline code
    s = s.replace(/`([^`]+)`/g, (_, code) => {
      const idx = codeSpans.length;
      codeSpans.push(`<code class="md-inline-code">${code}</code>`);
      return `\x00C${idx}\x00`;
    });

    // Links [label](url) - allow only http/https/mailto
    s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+|mailto:[^\s)]+)\)/g, (_, label, url) => {
      return `<a href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>`;
    });

    // Bold, italic, strikethrough
    s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/__([^_]+)__/g, '<strong>$1</strong>');
    s = s.replace(/(^|[^\w])\*([^*\n]+)\*(?!\w)/g, '$1<em>$2</em>');
    s = s.replace(/~~([^~]+)~~/g, '<del>$1</del>');

    return s.replace(/\x00C(\d+)\x00/g, (_, idx) => codeSpans[Number(idx)]);
  }

  function renderMarkdown(raw) {
    if (!raw) return '';
    const src = String(raw).replace(/\r\n/g, '\n');

    // Extract fenced code blocks first
    const codeBlocks = [];
    const withPlaceholders = src.replace(/```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```/g, (_, lang, body) => {
      const idx = codeBlocks.length;
      const trimmed = body.replace(/\n$/, '');
      const langLabel = lang || 'text';
      const highlighted = highlightCode(trimmed, langLabel);
      const rawEncoded = encodeURIComponent(trimmed);
      codeBlocks.push(
        `<div class="md-code-wrap">` +
          `<div class="md-code-head">` +
            `<span class="md-code-lang">${escapeHtml(langLabel)}</span>` +
            `<button type="button" class="md-copy-btn" data-copy="${rawEncoded}">复制</button>` +
          `</div>` +
          `<pre class="md-pre"><code>${highlighted}</code></pre>` +
        `</div>`
      );
      return `\n\x00BLOCK${idx}\x00\n`;
    });

    const lines = withPlaceholders.split('\n');
    const html = [];
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];

      if (!line.trim()) {
        i++;
        continue;
      }

      const blockMatch = line.trim().match(/^\x00BLOCK(\d+)\x00$/);
      if (blockMatch) {
        html.push(codeBlocks[Number(blockMatch[1])]);
        i++;
        continue;
      }

      // Headings
      const hMatch = line.match(/^(#{1,6})\s+(.+)$/);
      if (hMatch) {
        const lvl = hMatch[1].length;
        html.push(`<h${lvl} class="md-h md-h${lvl}">${renderInline(hMatch[2].trim())}</h${lvl}>`);
        i++;
        continue;
      }

      // Horizontal rule
      if (/^(\*{3,}|-{3,}|_{3,})\s*$/.test(line.trim())) {
        html.push('<hr class="md-hr" />');
        i++;
        continue;
      }

      // Blockquote
      if (line.trim().startsWith('>')) {
        const quoteLines = [];
        while (i < lines.length && lines[i].trim().startsWith('>')) {
          quoteLines.push(lines[i].replace(/^\s*>\s?/, ''));
          i++;
        }
        html.push(`<blockquote class="md-quote">${quoteLines.map(renderInline).join('<br/>')}</blockquote>`);
        continue;
      }

      // Markdown Table
      if (
        line.includes('|') &&
        i + 1 < lines.length &&
        /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])
      ) {
        const parseRow = (r) =>
          r
            .trim()
            .replace(/^\|/, '')
            .replace(/\|$/, '')
            .split('|')
            .map((c) => c.trim());
        const headers = parseRow(line);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].includes('|') && lines[i].trim()) {
          rows.push(parseRow(lines[i]));
          i++;
        }
        const thead = `<thead><tr>${headers.map((h) => `<th>${renderInline(h)}</th>`).join('')}</tr></thead>`;
        const tbody = `<tbody>${rows
          .map((r) => `<tr>${r.map((c) => `<td>${renderInline(c)}</td>`).join('')}</tr>`)
          .join('')}</tbody>`;
        html.push(`<div class="md-table-wrap"><table class="md-table">${thead}${tbody}</table></div>`);
        continue;
      }

      // Unordered list
      if (/^\s*[-*+]\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
          const itemText = lines[i].replace(/^\s*[-*+]\s+/, '');
          const taskMatch = itemText.match(/^\[( |x|X)\]\s+(.*)$/);
          if (taskMatch) {
            const checked = taskMatch[1].toLowerCase() === 'x' ? 'checked' : '';
            items.push(`<li class="md-task"><input type="checkbox" disabled ${checked}/> ${renderInline(taskMatch[2])}</li>`);
          } else {
            items.push(`<li>${renderInline(itemText)}</li>`);
          }
          i++;
        }
        html.push(`<ul class="md-list">${items.join('')}</ul>`);
        continue;
      }

      // Ordered list
      if (/^\s*\d+\.\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
          items.push(`<li>${renderInline(lines[i].replace(/^\s*\d+\.\s+/, ''))}</li>`);
          i++;
        }
        html.push(`<ol class="md-list">${items.join('')}</ol>`);
        continue;
      }

      // Paragraph
      const para = [];
      while (
        i < lines.length &&
        lines[i].trim() &&
        !/^\x00BLOCK\d+\x00$/.test(lines[i].trim()) &&
        !/^(#{1,6}\s+|>\s?|[-*+]\s+|\d+\.\s+|(\*{3,}|-{3,}|_{3,})\s*$)/.test(lines[i].trim())
      ) {
        para.push(renderInline(lines[i]));
        i++;
      }
      html.push(`<p class="md-p">${para.join('<br/>')}</p>`);
    }

    return html.join('\n');
  }

  global.HermesMarkdown = { render: renderMarkdown, escapeHtml };
})(window);
