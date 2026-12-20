const $ = (id) => document.getElementById(id);

// Helpers puros vivem em app-core.js (carregado antes deste arquivo):
// formatViews → "visualizações" em pt-BR; isYouTubeUrl valida youtube.com /
// youtu.be; qualityLabel rotula áudio como MP3.
const {
  formatUploadDate,
  formatViews,
  errorMessage,
  isYouTubeUrl,
  normalizeYouTubeUrl,
  qualityLabel,
  sortByQuality,
} = window.YTApp;

// Texto de ajuda padrão do seletor de qualidade (restaurado quando há itens).
const QUALITY_HINT_DEFAULT = $("quality-hint").textContent;

function showStatus(text, isError = false) {
  const status = $("status");
  status.textContent = text || "";
  status.classList.toggle("is-error", !!isError);
}

function showDownloadStatus(text, isError = false) {
  const status = $("download-status");
  status.textContent = text || "";
  status.classList.toggle("is-error", !!isError);
}

// Estado do download em andamento (frame oculto no desktop).
let downloadSeq = 0;
let downloadTimer = null;
let downloadPending = false;

// Hero centralizado → topo: o bloco inicial ocupa a altura da viewport
// (texto + busca centralizados verticalmente); após a primeira busca ele
// recolhe para o topo e o card aparece abaixo. O CSS governa min-height
// e visibilidade via #hero:not([data-docked="1"]) / [data-docked="1"].
function dockHero() {
  const hero = $("hero");
  if (!hero) return;
  hero.dataset.docked = "1";
}

// Volta o hero ao tamanho cheio (usado quando a busca falha e não há card).
function undockHero() {
  const hero = $("hero");
  if (!hero) return;
  delete hero.dataset.docked;
}

// Alterna o card de resultado entre skeleton (carregando) e conteúdo real.
function setResultLoading(loading) {
  const result = $("result");
  const skeleton = $("result-skeleton");
  const content = $("result-content");
  if (!result || !skeleton || !content) return;
  if (loading) {
    result.classList.remove("hidden");
    result.setAttribute("aria-busy", "true");
  } else {
    result.removeAttribute("aria-busy");
  }
  skeleton.classList.toggle("hidden", !loading);
  content.classList.toggle("hidden", loading);
}

// Invalida qualquer download pendente (seq/timer) e restaura o botão.
// Não remove o iframe #dl-frame: removê-lo pode abortar o download em curso.
function resetDownloadUi() {
  downloadSeq += 1;
  if (downloadTimer) {
    clearTimeout(downloadTimer);
    downloadTimer = null;
  }
  downloadPending = false;
  const btn = $("download-btn");
  if (btn) {
    btn.removeAttribute("aria-busy");
    btn.textContent = "Baixar";
  }
}

function hideResult() {
  setResultLoading(false);
  resetDownloadUi();
  $("result").classList.add("hidden");
}

// Busca /api/info e devolve o JSON validado. Erros de rede, HTTP e payload
// inválido viram Error com mensagem pronta para exibir na UI.
async function requestInfo(raw) {
  let r;
  try {
    r = await fetch(`/api/info?url=${encodeURIComponent(raw)}`);
  } catch (e) {
    throw new Error("Sem conexão com o servidor. Verifique se o app está rodando e tente novamente.");
  }
  const data = await r.json().catch(() => null);
  if (!r.ok) {
    const err = new Error(errorMessage(data));
    err.status = r.status;
    err.retryAfter = r.headers && typeof r.headers.get === "function" ? r.headers.get("Retry-After") : null;
    throw err;
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    throw new Error("Resposta inválida do servidor. Tente novamente.");
  }
  return data;
}

async function fetchInfo() {
  // Guard de concorrência: evita dois fetches simultâneos (Enter repetido)
  // enquanto o primeiro request ainda está em andamento.
  const btn = $("fetch-btn");
  if (btn.disabled) return;
  const input = $("url-input");
  const raw = normalizeYouTubeUrl(input.value);
  if (raw !== input.value) input.value = raw;

  // Validação antes de esconder o resultado anterior ou limpar o status.
  if (!raw) {
    showStatus("Cole um link do YouTube.", true);
    input.setAttribute("aria-invalid", "true");
    input.focus();
    return;
  }
  if (!isYouTubeUrl(raw)) {
    showStatus("Esse link não parece ser do YouTube. Cole um endereço youtube.com ou youtu.be.", true);
    input.setAttribute("aria-invalid", "true");
    input.focus();
    return;
  }

  dockHero();
  setResultLoading(true);
  input.removeAttribute("aria-invalid");

  const defaultLabel = "Buscar";
  btn.disabled = true;
  btn.setAttribute("aria-busy", "true");
  btn.textContent = "Buscando…";
  showStatus("Buscando informações…");

  try {
    const data = await requestInfo(raw);
    showStatus("");
    input.removeAttribute("aria-invalid");
    try {
      render(data, raw);
    } catch (e) {
      console.error(e);
      hideResult();
      undockHero();
      showStatus("Não foi possível exibir o resultado. Tente novamente.", true);
      return;
    }
  } catch (e) {
    hideResult();
    undockHero();
    if (e && e.status === 429 && e.retryAfter) {
      showStatus(`Muitas requisições. Tente novamente em ${e.retryAfter} s.`, true);
      input.focus();
      return;
    }
    showStatus((e && e.message) || "Não foi possível buscar as informações. Tente novamente.", true);
    input.focus();
  } finally {
    btn.disabled = false;
    btn.removeAttribute("aria-busy");
    btn.textContent = defaultLabel;
  }
}

// Estado da seleção atual: formatos do último /api/info + tipo escolhido.
let cachedFormats = [];
let cachedUrl = "";
let currentType = "video";

// Tipo escolhido no select ("audio" ou "video"), normalizado.
function selectedType() {
  return $("type-select").value === "audio" ? "audio" : "video";
}

// Cria uma <option> com rótulo via textContent (não innerHTML): os
// metadados vêm do yt-dlp (resolution/format_note/ext) e não podem
// injetar HTML no DOM.
function addOption(select, value, label) {
  const opt = document.createElement("option");
  opt.value = value;
  opt.textContent = label;
  select.appendChild(opt);
}

// Mostra o selo de recomendada só quando a primeira opção (melhor
// qualidade) está selecionada; esconde quando o usuário escolhe outra faixa.
function syncQualityBadge() {
  const select = $("quality-select");
  const badge = $("quality-badge");
  if (!badge) return;
  badge.classList.toggle("hidden", !(select.value && select.selectedIndex === 0));
}

// Preenche o select único de qualidade com os formatos do tipo atual,
// ordenados da melhor para a pior qualidade.
function fillQuality() {
  const select = $("quality-select");
  const btn = $("download-btn");
  const hint = $("quality-hint");
  select.innerHTML = "";
  const items = cachedFormats
    .filter((f) => (currentType === "video" ? f.kind === "video" && f.ext === "mp4" : f.kind === "audio"))
    .sort((a, b) => sortByQuality(a, b, currentType));
  btn.disabled = !items.length || downloadPending;
  if (!items.length) {
    addOption(select, "", currentType === "video" ? "Sem vídeo MP4" : "Sem áudio");
    select.disabled = true;
    hint.textContent = currentType === "video"
      ? "Nenhum MP4 disponível para este vídeo — tente Áudio (MP3)."
      : "Nenhum áudio disponível — tente Vídeo.";
  } else {
    select.disabled = false;
    items.forEach((item, i) => {
      // Primeira opção = melhor qualidade → estrela no início do rótulo.
      addOption(select, item.format_id, (i === 0 ? "★ " : "") + qualityLabel(item, currentType));
    });
    hint.textContent = QUALITY_HINT_DEFAULT;
  }
  syncQualityBadge();
}

// Badge de estatística no padrão do Design System (section 3 — Badges):
// pill arredondado com ícone Lucide rose e texto neutro. O canal usa a
// variante de destaque (borda/fundo rose). Texto via textContent (dado yt-dlp).
function statItem(icon, text, accent = false) {
  const span = document.createElement("span");
  span.className = accent
    ? "inline-flex items-center gap-1.5 px-3 py-1 rounded-full border border-[#ff005e]/20 bg-[#ff005e]/5 text-xs font-medium text-[#be123c] dark:text-[#ff005e] min-w-0 max-w-full"
    : "inline-flex items-center gap-1.5 px-3 py-1 rounded-full border border-neutral-200 dark:border-white/10 bg-white dark:bg-neutral-900 text-xs font-medium text-neutral-700 dark:text-neutral-300 min-w-0 max-w-full";
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("width", "14");
  svg.setAttribute("height", "14");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", `${accent ? "" : "text-[#be123c] dark:text-[#ff005e] "}shrink-0`);
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#${icon}`);
  svg.appendChild(use);
  span.appendChild(svg);
  const t = document.createElement("span");
  t.className = "min-w-0 break-words";
  t.textContent = text;
  span.appendChild(t);
  return span;
}

// Bloco de informações do vídeo em Badges (DS section 3):
// canal em destaque + duração/views/data como pills neutras.
function renderMeta(info) {
  const meta = $("meta");
  meta.innerHTML = "";
  meta.className = "mt-3 flex flex-wrap gap-2";
  if (info.channel && info.channel !== "—") meta.appendChild(statItem("i-user", info.channel, true));
  if (info.duration_str) meta.appendChild(statItem("i-clock", info.duration_str));
  const views = formatViews(info.views);
  if (views) meta.appendChild(statItem("i-eye", views));
  const date = formatUploadDate(info.upload_date);
  if (date) meta.appendChild(statItem("i-calendar", date));
}

function render(info, url) {
  resetDownloadUi();
  dockHero();
  setResultLoading(false);
  showDownloadStatus("");
  const thumb = $("thumb");
  const fallback = $("thumb-fallback");
  thumb.classList.remove("hidden");
  fallback.classList.add("hidden");
  const videoTitle = info.title || "";
  thumb.alt = videoTitle ? "Miniatura: " + videoTitle : "Miniatura do vídeo";
  const showFallback = () => {
    thumb.classList.add("hidden");
    fallback.classList.remove("hidden");
  };
  // I2: só https (defesa em profundidade; resto já usa textContent).
  if (/^https:/.test(info.thumbnail || "")) {
    thumb.onerror = showFallback;
    thumb.src = info.thumbnail;
  } else {
    thumb.onerror = null;
    thumb.removeAttribute("src");
    showFallback();
  }
  $("title").textContent = videoTitle;
  renderMeta(info);
  cachedFormats = info.formats || [];
  cachedUrl = url;
  currentType = selectedType();
  fillQuality();

  $("download-btn").onclick = startDownload;
  $("result").classList.remove("hidden");

  const heading = $("title");
  heading.setAttribute("tabindex", "-1");
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  $("result").scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
  heading.focus({ preventScroll: true });
}

function startDownload() {
  const btn = $("download-btn");
  const formatId = $("quality-select").value;
  if (!formatId || btn.disabled) return;
  downloadPending = true;
  const audioOnly = currentType === "audio";
  const url = `/api/download?url=${encodeURIComponent(cachedUrl)}&format_id=${encodeURIComponent(formatId)}&audio_only=${audioOnly}`;

  showDownloadStatus("");
  const seq = ++downloadSeq;
  if (downloadTimer) {
    clearTimeout(downloadTimer);
    downloadTimer = null;
  }
  btn.disabled = true;
  btn.setAttribute("aria-busy", "true");
  btn.textContent = "Preparando download…";

  function finish(fromLoad) {
    if (seq !== downloadSeq) return;
    if (downloadTimer) {
      clearTimeout(downloadTimer);
      downloadTimer = null;
    }
    downloadPending = false;
    const b = $("download-btn");
    b.disabled = !$("quality-select").value;
    b.removeAttribute("aria-busy");
    b.textContent = "Baixar";
    if (!fromLoad) {
      showDownloadStatus("Download solicitado — acompanhe a barra de downloads do navegador.");
    }
  }

  const coarse = window.matchMedia("(pointer: coarse)").matches;
  if (coarse) {
    // Toque: nova aba dispara o download sem tirar a UI da tela.
    const a = document.createElement("a");
    a.href = url;
    a.target = "_blank";
    a.rel = "noopener";
    document.body.appendChild(a);
    a.click();
    a.remove();
    downloadTimer = setTimeout(() => finish(false), 1500);
    return;
  }

  // Desktop: iframe oculto same-origin. Erros JSON viram status na própria UI;
  // o arquivo (Content-Disposition: attachment) baixa sem navegar.
  const old = document.getElementById("dl-frame");
  if (old) old.remove();
  const frame = document.createElement("iframe");
  frame.id = "dl-frame";
  frame.name = "dl-frame";
  frame.hidden = true;
  frame.setAttribute("aria-hidden", "true");
  frame.onload = () => {
    let payload = "";
    try {
      const doc = frame.contentDocument;
      payload = (doc && doc.body && doc.body.innerText) || "";
    } catch (e) {
      payload = "";
    }
    payload = payload.trim();
    if (payload) {
      let parsed = null;
      try {
        parsed = JSON.parse(payload);
      } catch (e) {
        parsed = null;
      }
      showDownloadStatus(errorMessage(parsed, "Não foi possível iniciar o download. Tente novamente."), true);
    }
    finish(true);
  };
  frame.src = url;
  document.body.appendChild(frame);
  // Attachment bem-sucedido não dispara onload no iframe; restaura o botão
  // (8 s) sem remover o frame (removê-lo pode abortar o download em
  // andamento). Erros que chegarem depois ainda aparecem no status.
  downloadTimer = setTimeout(() => finish(false), 8000);
}

$("search-form").addEventListener("submit", (e) => {
  e.preventDefault();
  fetchInfo();
});

$("type-select").addEventListener("change", () => {
  currentType = selectedType();
  fillQuality();
});

$("quality-select").addEventListener("change", syncQualityBadge);
