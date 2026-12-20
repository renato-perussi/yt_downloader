/* Helpers puros do frontend (sem DOM). UMD: browser → window.YTApp; Node → module.exports. */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (typeof window !== "undefined") window.YTApp = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  // Formata número com casas fixas e separador decimal pt-BR ("6,9").
  function fmtDecimal(value, digits) {
    return Number(value).toFixed(digits).replace(".", ",");
  }

  // Tamanho aproximado em pt-BR ("~6,9 MB"). O backend usa filesize_approx,
  // então o "~" deixa claro que é estimativa.
  function fmtSize(n) {
    if (!n) return "—";
    const mb = n / 1048576;
    const s = mb >= 1000 ? `${fmtDecimal(mb / 1024, 2)} GB` : `${fmtDecimal(mb, 1)} MB`;
    return `~${s}`;
  }

  // "20180124" → "24/01/2018". Formato cru do yt-dlp, ilegível na UI.
  function formatUploadDate(yyyymmdd) {
    const m = String(yyyymmdd || "").match(/^(\d{4})(\d{2})(\d{2})$/);
    if (!m) return "";
    return `${m[3]}/${m[2]}/${m[1]}`;
  }

  // Views em pt-BR compacto: "6,1 mi de visualizações". Ausente/vazio → "".
  function formatViews(views) {
    if (views === null || views === undefined || views === "") return "";
    const v = Number(views);
    if (!Number.isFinite(v)) return "";
    if (v >= 1000000) return `${fmtDecimal(v / 1000000, 1)} mi de visualizações`;
    if (v >= 1000) return `${fmtDecimal(v / 1000, 1)} mil visualizações`;
    if (v === 1) return "1 visualização";
    return `${v.toLocaleString("pt-BR")} visualizações`;
  }

  // Normaliza o "detail" do FastAPI: string (4xx do domínio), lista de
  // objetos (422 de validação) ou ausente (body não-JSON) → sempre texto.
  function errorMessage(data, fallback = "Falha ao buscar") {
    const detail = data && data.detail;
    if (typeof detail === "string" && detail) return detail;
    if (Array.isArray(detail)) {
      const msgs = detail.map((item) => item && item.msg).filter(Boolean);
      if (msgs.length) return msgs.join(" · ");
    }
    return fallback;
  }

  // Validação no cliente espelhando o backend (validate_youtube_url):
  // http(s), hosts do YouTube, watch?v= / shorts / embed / youtu.be com id.
  const YOUTUBE_HOSTS = ["youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be"];
  const YOUTUBE_SHORT_HOSTS = ["youtu.be", "www.youtu.be"];

  function isYouTubeUrl(raw) {
    let u;
    try {
      u = new URL(raw);
    } catch (e) {
      return false;
    }
    if (u.protocol !== "http:" && u.protocol !== "https:") return false;
    const host = u.hostname.toLowerCase();
    if (!YOUTUBE_HOSTS.includes(host)) return false;
    const path = u.pathname;
    if (YOUTUBE_SHORT_HOSTS.includes(host)) {
      return path.replace(/^\/+|\/+$/g, "").length >= 3;
    }
    if (path === "/watch") {
      const v = u.searchParams.get("v");
      return !!(v && v.trim());
    }
    if (path.startsWith("/shorts/") && path.split("/")[2]) return true;
    if (path.startsWith("/embed/") && path.split("/")[2]) return true;
    return false;
  }

  // Aceita link colado sem esquema (ex.: "youtube.com/watch?v=...").
  function normalizeYouTubeUrl(raw) {
    const trimmed = String(raw == null ? "" : raw).trim();
    if (/^https?:\/\//i.test(trimmed)) return trimmed;
    const candidate = `https://${trimmed}`;
    return isYouTubeUrl(candidate) ? candidate : trimmed;
  }

  // Altura em px a partir de "1920x1080", "1280×720" ou "720p". Sem altura → -1.
  // Vídeos verticais (Shorts, "2160x3840") usam o lado menor para o rótulo/ordem.
  function parseHeight(res) {
    if (!res) return -1;
    const wh = String(res).match(/(\d+)\s*[x×]\s*(\d+)/);
    if (wh) return Math.min(parseInt(wh[1], 10), parseInt(wh[2], 10));
    const p = String(res).match(/(\d+)\s*p/i);
    if (p) return parseInt(p[1], 10);
    return -1;
  }

  // Melhor qualidade primeiro: vídeo por altura desc, áudio por bitrate desc.
  // Sem tamanho/bitrate conhecido vai para o fim, nunca para o topo.
  function sortByQuality(a, b, type) {
    if (type === "video") {
      const dh = parseHeight(b.resolution) - parseHeight(a.resolution);
      if (dh !== 0) return dh;
    } else {
      const da = (b.abr || -1) - (a.abr || -1);
      if (da !== 0) return da;
    }
    return (b.filesize || -1) - (a.filesize || -1);
  }

  function videoQualityName(f) {
    const h = parseHeight(f.resolution);
    if (h === 2160) return "2160p 4K";
    if (h === 1440) return "1440p QHD";
    if (h === 1080) return "1080p Full HD";
    if (h === 720) return "720p HD";
    if (h > 0) return `${h}p`;
    return f.resolution || "?";
  }

  function audioTierLabel(abr) {
    const v = Number(abr) || 0;
    if (v >= 120) return "Alta";
    if (v >= 60) return "Média";
    return "Baixa";
  }

  function qualityLabel(f, type) {
    if (type === "video") {
      return `${videoQualityName(f)} · ${(f.ext || "mp4").toUpperCase()} · ${fmtSize(f.filesize)}`;
    }
    // O backend transcodifica todo áudio para MP3 via ffmpeg
    // (yt-dlp ignora --extract-audio com saída em stdout), então o
    // rótulo mostra a faixa agrupada — o formato que chega no download.
    // Agrupamento aprovado: Alta/Média/Baixa (1 por faixa, sem-info oculto).
    return `${audioTierLabel(f.abr)} · MP3 · ${fmtSize(f.filesize)}`;
  }

  return {
    fmtDecimal,
    fmtSize,
    formatUploadDate,
    formatViews,
    errorMessage,
    isYouTubeUrl,
    normalizeYouTubeUrl,
    parseHeight,
    videoQualityName,
    audioTierLabel,
    qualityLabel,
    sortByQuality,
  };
});
