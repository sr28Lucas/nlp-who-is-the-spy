import {
  GameWSClient,
  PHASE_LABELS,
  escapeHtml,
  loadSession,
  remainingSeconds,
  saveSession,
} from "/static/js/ws-client.js";

const rootEl = document.querySelector("[data-room-code]");
const roomCode = rootEl.dataset.roomCode;
const initialToken = rootEl.dataset.initialToken || "";

let session = loadSession(roomCode, "host") || {};
if (initialToken) {
  session = { ...session, role: "host", host_token: initialToken };
  saveSession(roomCode, session);
}
if (window.location.search.includes("token=")) {
  window.history.replaceState({}, "", window.location.pathname);
}

const hostToken = session.host_token || "";
const projectorToken = session.projector_token || hostToken;

const els = {
  connDot: document.getElementById("connDot"),
  phaseBadge: document.getElementById("phaseBadge"),
  countdownBadge: document.getElementById("countdownBadge"),
  wordPairBanner: document.getElementById("wordPairBanner"),
  warmupBtn: document.getElementById("warmupBtn"),
  warmupSpinner: document.getElementById("warmupSpinner"),
  warmupText: document.getElementById("warmupText"),
  copyJoinBtn: document.getElementById("copyJoinBtn"),
  openProjectorBtn: document.getElementById("openProjectorBtn"),
  toastBar: document.getElementById("toastBar"),
  aiBufferingBar: document.getElementById("aiBufferingBar"),
  aiBufferingText: document.getElementById("aiBufferingText"),
  aiBufferingElapsed: document.getElementById("aiBufferingElapsed"),
  phaseHintText: document.getElementById("phaseHintText"),
  contextualActions: document.getElementById("contextualActions"),
  lobbySetupDetails: document.getElementById("lobbySetupDetails"),
  setupLockBadge: document.getElementById("setupLockBadge"),
  configForm: document.getElementById("configForm"),
  applyDemoPresetBtn: document.getElementById("applyDemoPresetBtn"),
  cfgTotalPlayers: document.getElementById("cfgTotalPlayers"),
  cfgAiCount: document.getElementById("cfgAiCount"),
  cfgUndercoverCount: document.getElementById("cfgUndercoverCount"),
  cfgCampMode: document.getElementById("cfgCampMode"),
  cfgSpeakTimeout: document.getElementById("cfgSpeakTimeout"),
  cfgMaxRounds: document.getElementById("cfgMaxRounds"),
  cfgVoteTimeout: document.getElementById("cfgVoteTimeout"),
  cfgTieSpeakTimeout: document.getElementById("cfgTieSpeakTimeout"),
  cfgGuessWordTimeout: document.getElementById("cfgGuessWordTimeout"),
  cfgDeception: document.getElementById("cfgDeception"),
  deceptionLabel: document.getElementById("deceptionLabel"),
  deceptionHint: document.getElementById("deceptionHint"),
  deceptionButtons: [...document.querySelectorAll(".deception-tier-btn")],
  cfgWordPair: document.getElementById("cfgWordPair"),
  cfgCustomCiv: document.getElementById("cfgCustomCiv"),
  cfgCustomSpy: document.getElementById("cfgCustomSpy"),
  cfgPlayerModel: document.getElementById("cfgPlayerModel"),
  cfgAnalyzerModel: document.getElementById("cfgAnalyzerModel"),
  cfgGuessWord: document.getElementById("cfgGuessWord"),
  qrImg: document.getElementById("qrImg"),
  joinUrlText: document.getElementById("joinUrlText"),
  publicUrlInput: document.getElementById("publicUrlInput"),
  updateQrBtn: document.getElementById("updateQrBtn"),
  rosterSummary: document.getElementById("rosterSummary"),
  hostPlayersGrid: document.getElementById("hostPlayersGrid"),
  guessProgressBadge: document.getElementById("guessProgressBadge"),
  liveFeed: document.getElementById("liveFeed"),
  liveFeedSection: document.getElementById("liveFeedSection"),
  cfgSummary: document.getElementById("cfgSummary"),
};

let state = null;
let lastPhase = null;
let aiBusyInfo = null;
let joinUrl = "";
let toastTimer = null;
let metaLoaded = false;
let formInitializedFromState = false;
let lastSyncedConfigJson = null;
let pendingConfigUpdate = false;

// 揭曉頁分 5 步。主控台和投影幕開在同一台電腦的同一個瀏覽器時，用 BroadcastChannel 互傳目前在第幾步，
// 主持人可以直接在這裡按「下一步」；不同瀏覽器時，改在投影幕視窗按方向鍵。
const revealChannel = "BroadcastChannel" in window ? new BroadcastChannel(`spy-reveal-${roomCode}`) : null;
let revealStepInfo = null; // { step, total, title }
if (revealChannel) {
  revealChannel.onmessage = (e) => {
    if (e.data?.type === "step") {
      revealStepInfo = e.data;
      if (state?.phase === "ANALYSIS_REVEAL") renderContextualActions();
    }
  };
}

function showToast(msg, isError = false) {
  els.toastBar.textContent = msg;
  els.toastBar.className = isError
    ? "px-4 py-2.5 rounded-2xl bg-rose-500/20 border border-rose-500/40 text-rose-200 text-sm font-semibold"
    : "px-4 py-2.5 rounded-2xl bg-emerald-500/20 border border-emerald-500/40 text-emerald-200 text-sm font-semibold";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => els.toastBar.classList.add("hidden"), 4000);
}

const DECEPTION_TIERS = {
  20: {
    tag: "保守誠實型",
    hint: "如實描述詞彙特徵或共同點，即使懷疑自己是臥底也絕不捏造假特徵",
    activeCls: "border-sky-400 bg-sky-500/20 text-sky-200 shadow-sm shadow-sky-500/20",
  },
  55: {
    tag: "平衡偽裝型",
    hint: "聽過 2 人以上且高度懷疑自己是臥底（≥ 0.60）並猜出平民詞才偽裝",
    activeCls: "border-fuchsia-400 bg-fuchsia-500/20 text-fuchsia-200 shadow-sm shadow-fuchsia-500/20",
  },
  90: {
    tag: "積極說謊型",
    hint: "察覺明確矛盾（≥ 0.45）並猜出平民詞即大膽偽裝誤導（現場 Demo 推薦）",
    activeCls: "border-rose-400 bg-rose-500/20 text-rose-200 shadow-sm shadow-rose-500/20",
  },
};

function snapDeceptionTier(pct) {
  if (pct <= 30) return 20;
  if (pct <= 70) return 55;
  return 90;
}

function updateDeceptionUI(val) {
  const pct = Number(val);
  const tierKey = snapDeceptionTier(pct);
  const meta = DECEPTION_TIERS[tierKey];
  els.cfgDeception.value = String(pct);
  els.deceptionLabel.textContent = `${meta.tag}（${pct}%）`;
  if (els.deceptionHint) els.deceptionHint.textContent = meta.hint;
  els.deceptionButtons.forEach((btn) => {
    const isSelected = Number(btn.dataset.deception) === tierKey;
    btn.setAttribute("aria-pressed", String(isSelected));
    btn.className = `deception-tier-btn py-2 px-2 rounded-xl border text-center transition disabled:opacity-40 disabled:cursor-not-allowed ${
      isSelected
        ? meta.activeCls
        : "border-slate-700 bg-slate-900 text-slate-300 hover:border-slate-500"
    }`;
  });
}

els.deceptionButtons.forEach((btn) => {
  btn.addEventListener("click", () => updateDeceptionUI(Number(btn.dataset.deception)));
});
updateDeceptionUI(Number(els.cfgDeception.value || 55));

function syncConfigFormFromState(cfg) {
  if (!cfg) return;
  if (cfg.total_players != null) els.cfgTotalPlayers.value = cfg.total_players;
  if (cfg.ai_count != null) els.cfgAiCount.value = cfg.ai_count;
  if (cfg.undercover_count != null) els.cfgUndercoverCount.value = cfg.undercover_count;
  if (cfg.camp_mode) els.cfgCampMode.value = cfg.camp_mode;
  if (cfg.speak_timeout_sec != null) els.cfgSpeakTimeout.value = cfg.speak_timeout_sec;
  if (cfg.max_rounds != null) els.cfgMaxRounds.value = cfg.max_rounds;
  if (cfg.vote_timeout_sec != null) els.cfgVoteTimeout.value = cfg.vote_timeout_sec;
  if (cfg.tie_speak_timeout_sec != null) els.cfgTieSpeakTimeout.value = cfg.tie_speak_timeout_sec;
  if (cfg.guess_word_timeout_sec != null) els.cfgGuessWordTimeout.value = cfg.guess_word_timeout_sec;
  if (cfg.deception_level != null) {
    const pct = Math.round(Number(cfg.deception_level) * 100);
    updateDeceptionUI(pct);
  }
  els.cfgCustomCiv.value = cfg.custom_civilian_word || "";
  els.cfgCustomSpy.value = cfg.custom_undercover_word || "";
  if (cfg.enable_guess_word != null) {
    els.cfgGuessWord.checked = Boolean(cfg.enable_guess_word);
  }
  if (metaLoaded) {
    els.cfgWordPair.value = cfg.word_pair_id || "";
    if (cfg.llm_provider && cfg.llm_model) {
      const val = `${cfg.llm_provider}|${cfg.llm_model}`;
      if ([...els.cfgPlayerModel.options].some((o) => o.value === val)) {
        els.cfgPlayerModel.value = val;
      }
    }
    if (cfg.analyzer_provider && cfg.analyzer_model) {
      const val = `${cfg.analyzer_provider}|${cfg.analyzer_model}`;
      if ([...els.cfgAnalyzerModel.options].some((o) => o.value === val)) {
        els.cfgAnalyzerModel.value = val;
      }
    }
  }
}

// 「目前設定」一行摘要：用伺服器確認過的設定，讓大廳不用展開進階設定也看得到
function renderConfigSummary(cfg) {
  if (!els.cfgSummary || !cfg) return;
  const pct = Math.round(Number(cfg.deception_level ?? 0.55) * 100);
  const tier = DECEPTION_TIERS[snapDeceptionTier(pct)].tag.replace(/型$/, "");
  let words = "詞組隨機";
  if (cfg.custom_civilian_word && cfg.custom_undercover_word) {
    words = `自訂詞 ${cfg.custom_civilian_word}／${cfg.custom_undercover_word}`;
  } else if (cfg.word_pair_id) {
    const opt = [...els.cfgWordPair.options].find((o) => o.value === cfg.word_pair_id);
    words = opt ? opt.textContent.replace(/^\[[^\]]*\]\s*/, "") : "指定詞組";
  }
  const modelOpt = [...els.cfgPlayerModel.options].find((o) => o.value === `${cfg.llm_provider}|${cfg.llm_model}`);
  const model = modelOpt ? modelOpt.textContent : cfg.llm_model || "";
  els.cfgSummary.textContent =
    `${cfg.total_players} 人（AI ${cfg.ai_count}）・臥底 ${cfg.undercover_count}・最多 ${cfg.max_rounds} 輪・${tier} ${pct}%・${words}` +
    (model ? `・AI 模型：${model}` : "");
}

function renderWarmupBadge(warmup) {
  if (!warmup) return;
  if (warmup.status === "warming") {
    els.warmupSpinner.classList.remove("hidden");
    els.warmupText.textContent = `暖機中 (${warmup.model})...`;
  } else if (warmup.status === "ready") {
    els.warmupSpinner.classList.add("hidden");
    els.warmupText.textContent = `Ollama 已就緒 (${warmup.elapsed_sec ?? 0}s)`;
  } else if (warmup.status === "error") {
    els.warmupSpinner.classList.add("hidden");
    els.warmupText.textContent = `暖機失敗（點擊重試）`;
  } else {
    els.warmupSpinner.classList.add("hidden");
    els.warmupText.textContent = `預熱 Ollama (${warmup.model || "qwen3.5:9b"})`;
  }
}

async function pollHealth() {
  try {
    const resp = await fetch("/api/health");
    if (!resp.ok) return;
    const data = await resp.json();
    renderWarmupBadge(data.warmup);
    if (data.warmup?.status === "warming") {
      setTimeout(pollHealth, 2500);
    }
  } catch {
    // ignore
  }
}

els.warmupBtn.addEventListener("click", async () => {
  const [prov, model] = (els.cfgPlayerModel.value || "ollama|qwen3.5:9b").split("|");
  const targetModel = prov === "ollama" ? model : null;
  renderWarmupBadge({ status: "warming", model: targetModel || "qwen3.5:9b" });
  els.warmupBtn.disabled = true;
  try {
    const resp = await fetch("/api/llm/warmup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model: targetModel }),
    });
    const res = await resp.json();
    renderWarmupBadge(res);
    showToast(
      res.status === "ready"
        ? `模型 ${res.model} 預熱完成（耗時 ${res.elapsed_sec}s，已鎖定 VRAM）`
        : `模型預熱失敗：${res.error || "請確認 Ollama 已啟動"}`,
      res.status !== "ready"
    );
  } catch {
    renderWarmupBadge({ status: "error", model: targetModel || "ollama" });
    showToast("無法連線至暖機 API", true);
  } finally {
    els.warmupBtn.disabled = false;
  }
});

async function loadMetaAndQr() {
  try {
    const [wordsResp, qrResp] = await Promise.all([
      fetch("/api/words"),
      fetch(`/api/rooms/${roomCode}/qr`),
    ]);
    if (wordsResp.ok) {
      const data = await wordsResp.json();
      for (const w of data.words || []) {
        const opt = document.createElement("option");
        opt.value = w.id;
        opt.textContent = `[${w.category}] ${w.civilian} vs ${w.undercover}`;
        els.cfgWordPair.appendChild(opt);
      }
      const modelOptions = [];
      for (const [provider, list] of Object.entries(data.models || {})) {
        for (const item of list) {
          modelOptions.push({ value: `${provider}|${item.id}`, label: item.label });
        }
      }
      const fillModels = (sel, defProv, defModel) => {
        sel.innerHTML = modelOptions
          .map((m) => `<option value="${escapeHtml(m.value)}">${escapeHtml(m.label)}</option>`)
          .join("");
        const defVal = `${defProv}|${defModel}`;
        if ([...sel.options].some((o) => o.value === defVal)) sel.value = defVal;
      };
      fillModels(els.cfgPlayerModel, data.defaults.llm_provider, data.defaults.llm_model);
      fillModels(els.cfgAnalyzerModel, data.defaults.analyzer_provider, data.defaults.analyzer_model);
      metaLoaded = true;
      if (state?.config) {
        syncConfigFormFromState(state.config);
        renderConfigSummary(state.config);
      }
    }
    if (qrResp.ok) {
      const qr = await qrResp.json();
      joinUrl = qr.join_url;
      els.joinUrlText.textContent = qr.join_url;
      els.qrImg.src = qr.qr_base64;
    }
  } catch (err) {
    console.error(err);
  }
}

els.copyJoinBtn.addEventListener("click", async () => {
  if (!joinUrl) return;
  try {
    await navigator.clipboard.writeText(joinUrl);
    showToast("已複製加入連結！");
  } catch {
    showToast(`請手動複製：${joinUrl}`);
  }
});

els.openProjectorBtn.addEventListener("click", () => {
  const url = `/room/${roomCode}/projector?token=${encodeURIComponent(projectorToken)}`;
  window.open(url, "_blank");
});

els.updateQrBtn.addEventListener("click", () => {
  const url = els.publicUrlInput.value.trim();
  if (!url) return;
  const sent = wsClient.send("HOST_UPDATE_CONFIG", { public_base_url: url });
  if (!sent) {
    showToast("連線中斷，QR Code 網址尚未更新，請稍後重試", true);
    return;
  }
  showToast("已送出 QR Code 對外網址更新並同步至投影幕！");
});

els.applyDemoPresetBtn?.addEventListener("click", () => {
  els.cfgTotalPlayers.value = 6;
  els.cfgAiCount.value = 2;
  els.cfgUndercoverCount.value = 1;
  els.cfgCampMode.value = "guarantee_ai_undercover";
  updateDeceptionUI(90);
  els.cfgGuessWord.checked = true;

  const preferredPlayerModel = "gemini|gemini-3.5-flash-lite";
  const preferredAnalyzerModel = "gemini|gemini-3.1-flash-lite";
  if ([...els.cfgPlayerModel.options].some((o) => o.value === preferredPlayerModel)) {
    els.cfgPlayerModel.value = preferredPlayerModel;
  }
  if ([...els.cfgAnalyzerModel.options].some((o) => o.value === preferredAnalyzerModel)) {
    els.cfgAnalyzerModel.value = preferredAnalyzerModel;
  }
  els.configForm.requestSubmit();
});

els.configForm.addEventListener("submit", (e) => {
  e.preventDefault();
  const [llm_provider, llm_model] = (els.cfgPlayerModel.value || "|").split("|");
  const [analyzer_provider, analyzer_model] = (els.cfgAnalyzerModel.value || "|").split("|");

  const sent = wsClient.send("HOST_UPDATE_CONFIG", {
    total_players: Number(els.cfgTotalPlayers.value),
    ai_count: Number(els.cfgAiCount.value),
    undercover_count: Number(els.cfgUndercoverCount.value),
    camp_mode: els.cfgCampMode.value,
    speak_timeout_sec: Number(els.cfgSpeakTimeout.value),
    max_rounds: Number(els.cfgMaxRounds.value),
    vote_timeout_sec: Number(els.cfgVoteTimeout.value),
    tie_speak_timeout_sec: Number(els.cfgTieSpeakTimeout.value),
    guess_word_timeout_sec: Number(els.cfgGuessWordTimeout.value),
    deception_level: Number(els.cfgDeception.value) / 100,
    word_pair_id: els.cfgWordPair.value || null,
    custom_civilian_word: els.cfgCustomCiv.value.trim() || null,
    custom_undercover_word: els.cfgCustomSpy.value.trim() || null,
    enable_guess_word: els.cfgGuessWord.checked,
    llm_provider: llm_provider || null,
    llm_model: llm_model || null,
    analyzer_provider: analyzer_provider || null,
    analyzer_model: analyzer_model || null,
  });
  if (!sent) {
    showToast("連線中斷，設定尚未送出，請稍後重試", true);
    return;
  }
  pendingConfigUpdate = true;
});

document.querySelectorAll(".host-action-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    wsClient.send("HOST_ACTION", { action: btn.dataset.action });
  });
});

function renderContextualActions() {
  if (!state) return;
  const phase = state.phase;
  const buttons = [];
  let hint = "";

  if (phase === "LOBBY") {
    hint = "人齊且模型就緒後即可開始";
    buttons.push({
      action: "START",
      label: "開始遊戲 / 發牌",
      cls: "sm:col-span-2 py-3.5 bg-sky-500 hover:bg-sky-400 text-slate-950 font-black text-base",
    });
  } else if (phase === "ASSIGNING") {
    hint = "發牌展示 3 秒後將自動進入發言";
  } else if (phase === "SPEAKING" || phase === "TIE_BREAKING") {
    const sp = state.players.find((p) => p.id === state.current_speaker_id);
    hint = sp ? `目前發言者：${sp.nickname}（${sp.is_ai ? "AI" : "真人"}）` : "緩衝切換投票中...";
    if (sp) {
      buttons.push({
        action: "SKIP_SPEAKER",
        label: `跳過 ${sp.nickname} 發言`,
        cls: "py-2.5 bg-slate-800 hover:bg-slate-700 text-amber-200 font-bold text-sm" + (sp.is_ai ? "" : " sm:col-span-2"),
      });
      if (sp.is_ai) {
        buttons.push({
          action: "RETRY_AI",
          label: "重試 AI 發言",
          cls: "py-2.5 bg-sky-500/20 hover:bg-sky-500/35 border border-sky-400/40 text-sky-200 font-bold text-sm",
        });
      }
    }
  } else if (phase === "VOTING") {
    const voted = state.players.filter((p) => p.is_alive && p.has_voted).length;
    const alive = state.players.filter((p) => p.is_alive).length;
    hint = `投票進度：${voted} / ${alive}`;
    buttons.push({
      action: "FORCE_VOTE",
      label: "立即強制結算投票",
      cls: "sm:col-span-2 py-3 bg-amber-500 hover:bg-amber-400 text-slate-950 font-black text-sm",
    });
  } else if (phase === "ROUND_RESULT") {
    hint = "4 秒後自動推進，亦可手動立即繼續";
    buttons.push({
      action: "ADVANCE_PHASE",
      label: "立即進入下一步",
      cls: "sm:col-span-2 py-3 bg-sky-500 hover:bg-sky-400 text-slate-950 font-black text-sm",
    });
  } else if (phase === "GUESS_WORD") {
    hint = "等待最後出局的臥底猜平民詞";
    buttons.push({
      action: "FAIL_GUESS_WORD",
      label: "判定翻盤失敗並結算",
      cls: "sm:col-span-2 py-3 bg-rose-500/25 hover:bg-rose-500/40 border border-rose-400/50 text-rose-200 font-black text-sm",
    });
  } else if (phase === "POST_GAME_GUESS_AI") {
    const winInfo = state.win_reason ? `${state.win_reason}｜` : "";
    hint = `${winInfo}玩家 ${state.final_player_ai_guess_count}/${state.human_player_count} · 觀眾 ${state.final_spectator_ai_guess_count} 人已投`;
    buttons.push({
      action: "REVEAL",
      label: "結束全班投票並揭曉答案！",
      cls: "sm:col-span-2 py-3.5 bg-sky-500 hover:bg-sky-400 text-slate-950 font-black text-base",
    });
  } else if (phase === "ANALYSIS_REVEAL") {
    hint = revealStepInfo
      ? `投影幕：第 ${revealStepInfo.step + 1} / ${revealStepInfo.total} 步「${revealStepInfo.title}」`
      : "在投影幕視窗按 → 鍵往下揭曉";
    if (state.last_archive_id) hint += `｜已存檔 ${state.last_archive_id}`;
    if (revealChannel) {
      buttons.push({
        action: "REVEAL_PREV",
        label: "← 上一步",
        cls: "py-3 bg-slate-800 hover:bg-slate-700 text-slate-200 font-bold text-sm",
      });
      buttons.push({
        action: "REVEAL_NEXT",
        label: "揭曉下一步 →",
        cls: "py-3 bg-sky-500 hover:bg-sky-400 text-slate-950 font-black text-sm",
      });
    }
    buttons.push({
      action: "EXPORT",
      label: "下載完整對局 JSON",
      cls: "py-3 bg-slate-800 hover:bg-slate-700 text-slate-200 font-bold text-sm",
    });
    buttons.push({
      action: "RESTART",
      label: "再開一局（保留成員）",
      cls: "py-3 bg-slate-800 hover:bg-slate-700 text-slate-200 font-bold text-sm",
    });
  }

  els.phaseHintText.textContent = hint;
  els.contextualActions.innerHTML = buttons.length
    ? buttons
        .map(
          (b) =>
            `<button type="button" data-ctx-action="${escapeHtml(b.action)}" class="rounded-2xl px-4 transition ${b.cls}">${escapeHtml(b.label)}</button>`
        )
        .join("")
    : `<div class="sm:col-span-2 text-center text-xs text-slate-500 py-2">系統自動推進中，無須操作</div>`;

  els.contextualActions.querySelectorAll("[data-ctx-action]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const act = btn.dataset.ctxAction;
      if (act === "EXPORT") {
        window.open(`/api/rooms/${roomCode}/export?token=${encodeURIComponent(hostToken)}`, "_blank");
      } else if (act === "REVEAL_PREV" || act === "REVEAL_NEXT") {
        revealChannel?.postMessage({ type: "go", delta: act === "REVEAL_NEXT" ? 1 : -1 });
      } else {
        wsClient.send("HOST_ACTION", { action: act });
      }
    });
  });
}

const STRATEGY_LABELS = {
  honest_specific: "誠實具體描述",
  safe_overlap: "安全共同特徵",
  active_deception: "積極說謊偽裝",
};

function formatScore(val) {
  const num = Math.round(Number(val) * 10) / 10;
  return Object.is(num, -0) ? "0" : String(num);
}

function badgeForLieLevel(level) {
  if (level === "HIGH") return "bg-rose-500/25 text-rose-300 border-rose-500/40";
  if (level === "MEDIUM") return "bg-amber-500/25 text-amber-300 border-amber-500/40";
  return "bg-emerald-500/25 text-emerald-300 border-emerald-500/40";
}

function render() {
  if (!state) return;

  // 離開 LOBBY 時自動收合設定區，回到 LOBBY 時重新展開
  if (state.phase !== lastPhase) {
    els.lobbySetupDetails.open = state.phase === "LOBBY";
    lastPhase = state.phase;
    revealStepInfo = null;
    if (state.phase === "ANALYSIS_REVEAL") revealChannel?.postMessage({ type: "ask" });
  }

  els.phaseBadge.textContent =
    state.round_num > 0
      ? `第 ${state.round_num} 輪 · ${PHASE_LABELS[state.phase] || state.phase}`
      : PHASE_LABELS[state.phase] || state.phase;

  if (state.word_pair) {
    els.wordPairBanner.innerHTML = `第 ${state.game_number || 1} 局｜平民詞：<strong class="text-sky-300">${escapeHtml(state.word_pair.civilian)}</strong> ｜ 臥底詞：<strong class="text-rose-300">${escapeHtml(state.word_pair.undercover)}</strong>`;
  } else {
    els.wordPairBanner.textContent = `第 ${state.game_number || 1} 局準備大廳：等待玩家加入後即可開始`;
  }

  const isLobby = state.phase === "LOBBY";
  els.setupLockBadge.textContent = isLobby ? "大廳可修改" : "對局中已鎖定（點擊可檢視 QR）";
  [...els.configForm.elements].forEach((el) => {
    el.disabled = !isLobby;
  });
  if (els.applyDemoPresetBtn) els.applyDemoPresetBtn.disabled = !isLobby;
  renderConfigSummary(state.config);
  // 大廳還沒有發言，先不顯示即時發言區
  els.liveFeedSection?.classList.toggle("hidden", isLobby);

  renderContextualActions();

  const humanCount = state.players.filter((p) => !p.is_ai).length;
  const aiCount = state.players.filter((p) => p.is_ai).length;
  els.rosterSummary.textContent = `真人 ${humanCount} · AI ${aiCount} · 觀眾 ${state.spectator_count}`;
  els.guessProgressBadge.textContent =
    state.phase === "POST_GAME_GUESS_AI"
      ? `場上玩家 ${state.final_player_ai_guess_count}/${humanCount} · 觀眾 ${state.final_spectator_ai_guess_count} 已投`
      : `累計發言：${state.speeches.length} 句`;

  els.hostPlayersGrid.innerHTML = state.players
    .map((p) => {
      const isCurrent = p.id === state.current_speaker_id;
      const roleBadge =
        p.role === "undercover"
          ? `<span class="px-2 py-0.5 rounded-full bg-sky-500/20 text-sky-300 text-[11px] font-bold">臥底</span>`
          : p.role === "civilian"
            ? `<span class="px-2 py-0.5 rounded-full border border-slate-700 text-slate-400 text-[11px] font-bold">平民</span>`
            : "";
      const kickBtn =
        isLobby && !p.is_ai
          ? `<button type="button" data-kick-id="${escapeHtml(p.id)}" class="kick-btn px-2 py-1 rounded-lg bg-rose-500/20 hover:bg-rose-500/40 text-rose-300 text-[11px] font-bold">踢出</button>`
          : "";
      return `
        <div class="rounded-2xl p-3 border ${isCurrent ? "border-sky-400 bg-sky-500/10 speaker-highlight" : "border-slate-800 bg-slate-950/70"} ${!p.is_alive ? "opacity-50" : ""} flex items-center justify-between gap-2">
          <div class="min-w-0">
            <div class="flex items-center gap-1.5 flex-wrap">
              <span class="font-bold text-sm text-white">${escapeHtml(p.nickname)}</span>
              <span class="px-2 py-0.5 rounded-full text-[11px] font-bold ${p.is_ai ? "bg-slate-200 text-slate-900" : "bg-slate-800 text-slate-300"}">${p.is_ai ? "AI" : "真人"}</span>
              ${roleBadge}
              ${!p.is_alive ? `<span class="text-[11px] text-rose-400 font-bold">已出局</span>` : ""}
            </div>
            <div class="text-[11px] text-slate-400 mt-1">
              ${p.word ? `詞彙：${escapeHtml(p.word)}` : p.connected ? "已連線" : "離線"}
              ${p.has_voted && state.phase === "VOTING" ? " · 已投票 ✓" : ""}
            </div>
          </div>
          ${kickBtn}
        </div>`;
    })
    .join("");

  els.hostPlayersGrid.querySelectorAll(".kick-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      wsClient.send("HOST_ACTION", { action: "KICK_PLAYER", target_id: btn.dataset.kickId });
    });
  });

  if (!state.speeches.length) {
    els.liveFeed.innerHTML = `<div class="text-center text-xs text-slate-500 py-10">開局後此處將即時顯示所有發言、AI 內心思考與說謊探測器燈號</div>`;
  } else {
    const traces = state.ai_traces || [];
    const scores = state.lie_scores || [];
    els.liveFeed.innerHTML = [...state.speeches]
      .reverse()
      .map((sp) => {
        const player = state.players.find((x) => x.id === sp.player_id);
        const trace = traces.find(
          (t) =>
            (t.speech_id != null && t.speech_id === sp.id) ||
            (t.player_id === sp.player_id && t.round_num === sp.round_num && t.final_speech === sp.content)
        );
        const spScores = scores.filter((s) => s.speech_id === sp.id);
        const scoreBadges = spScores
          .map(
            (s) =>
              `<span class="px-2 py-0.5 rounded-full border text-[11px] font-bold ${badgeForLieLevel(s.level)}">${s.mode === "cot_audit" ? "CoT" : "語意"} ${formatScore(s.score)}</span>`
          )
          .join(" ");

        const traceBox = trace
          ? `<div class="mt-2 p-2.5 rounded-xl bg-slate-900 border border-slate-800 text-xs space-y-1">
              <div class="flex items-center justify-between text-slate-300 font-bold">
                <span>AI 內心獨白（策略：${escapeHtml(STRATEGY_LABELS[trace.decision.strategy] || trace.decision.strategy)}）</span>
                <span>懷疑自己是臥底：${Math.round(trace.decision.self_suspicion_score * 100)}%</span>
              </div>
              <div class="text-slate-200">${escapeHtml(trace.decision.thinking_summary)}</div>
            </div>`
          : "";

        return `
          <div class="rounded-2xl p-3.5 bg-slate-950 border border-slate-800">
            <div class="flex items-center justify-between gap-2 flex-wrap">
              <div class="text-xs font-bold">
                <span class="text-slate-400">第 ${sp.round_num} 輪</span>${sp.is_tie_break ? `<span class="ml-1 px-1.5 py-0.5 rounded bg-amber-500/20 text-amber-300 text-[10px] font-black">· PK</span>` : ""}
                <span class="ml-1.5 text-sky-300">${escapeHtml(sp.nickname)}</span>
                <span class="ml-1 text-[11px] ${player?.is_ai ? "text-white font-black" : "text-slate-500"}">(${player?.is_ai ? "AI" : "真人"})</span>
              </div>
              <div class="flex gap-1.5">${scoreBadges}</div>
            </div>
            <div class="text-sm text-white mt-1.5">${escapeHtml(sp.content)}</div>
            ${traceBox}
          </div>`;
      })
      .join("");
  }
}

setInterval(() => {
  // 更新倒數計時器
  if (!state || !state.deadline_ts) {
    els.countdownBadge.classList.add("hidden");
  } else {
    const sec = remainingSeconds(state.deadline_ts);
    if (sec === null) {
      els.countdownBadge.classList.add("hidden");
    } else {
      els.countdownBadge.textContent = `倒數 ${sec}s`;
      els.countdownBadge.classList.remove("hidden");
    }
  }

  // 更新 AI 推論緩衝計時條
  if (aiBusyInfo && aiBusyInfo.status === "thinking") {
    const elapsed = Math.max(0, (Date.now() / 1000) - (aiBusyInfo.started_at || Date.now() / 1000));
    els.aiBufferingBar.classList.remove("hidden");
    els.aiBufferingText.textContent = `AI「${aiBusyInfo.nickname}」正在推論生成中${elapsed > 12 ? "（耗時較長，可按重試或跳過）" : "..."}`;
    els.aiBufferingElapsed.textContent = `${elapsed.toFixed(1)}s`;
  } else {
    els.aiBufferingBar.classList.add("hidden");
  }
}, 250);

const wsClient = new GameWSClient({
  roomCode,
  token: hostToken,
  clientType: "host",
  onStatusChange(status, reason) {
    if (status === "connected") {
      els.connDot.className = "w-3 h-3 rounded-full bg-emerald-400";
    } else if (status === "rejected") {
      els.connDot.className = "w-3 h-3 rounded-full bg-rose-500";
      showToast(`權限驗證失敗（${reason || "缺少有效 host_token"}），請由建房頁重新進入`, true);
    } else {
      els.connDot.className = "w-3 h-3 rounded-full bg-amber-400 animate-pulse";
    }
  },
  onEvent(msg) {
    if (msg.type === "FULL_STATE_SYNC") {
      state = msg.payload;
      aiBusyInfo = state.ai_busy_info || null;
      if (state.config) {
        const cfgJson = JSON.stringify(state.config);
        const isEditingForm = els.configForm.contains(document.activeElement);
        if (pendingConfigUpdate) {
          pendingConfigUpdate = false;
          syncConfigFormFromState(state.config);
          formInitializedFromState = true;
          lastSyncedConfigJson = cfgJson;
          showToast("已套用最新房間設定！");
        } else if (!formInitializedFromState || (cfgJson !== lastSyncedConfigJson && !isEditingForm)) {
          syncConfigFormFromState(state.config);
          formInitializedFromState = true;
          lastSyncedConfigJson = cfgJson;
        }
      }
      render();
    } else if (msg.type === "AI_STATUS") {
      aiBusyInfo = msg.payload?.status === "thinking" ? msg.payload : null;
    } else if (msg.type === "QR_UPDATED") {
      joinUrl = msg.payload.join_url;
      els.joinUrlText.textContent = joinUrl;
      els.qrImg.src = msg.payload.qr_base64;
    } else if (msg.type === "ERROR") {
      pendingConfigUpdate = false;
      showToast(msg.payload.message || "操作失敗", true);
    }
  },
});

loadMetaAndQr();
pollHealth();
wsClient.connect();
