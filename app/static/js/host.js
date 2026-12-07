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

let session = loadSession(roomCode) || {};
if (initialToken) {
  session = { ...session, role: "host", host_token: initialToken };
  saveSession(roomCode, session);
}

const hostToken = session.host_token || "";
const projectorToken = session.projector_token || hostToken;

const els = {
  connDot: document.getElementById("connDot"),
  phaseBadge: document.getElementById("phaseBadge"),
  countdownBadge: document.getElementById("countdownBadge"),
  wordPairBanner: document.getElementById("wordPairBanner"),
  copyJoinBtn: document.getElementById("copyJoinBtn"),
  openProjectorBtn: document.getElementById("openProjectorBtn"),
  toastBar: document.getElementById("toastBar"),
  configForm: document.getElementById("configForm"),
  cfgTotalPlayers: document.getElementById("cfgTotalPlayers"),
  cfgAiCount: document.getElementById("cfgAiCount"),
  cfgUndercoverCount: document.getElementById("cfgUndercoverCount"),
  cfgCampMode: document.getElementById("cfgCampMode"),
  cfgSpeakTimeout: document.getElementById("cfgSpeakTimeout"),
  cfgDeception: document.getElementById("cfgDeception"),
  deceptionLabel: document.getElementById("deceptionLabel"),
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
};

let state = null;
let joinUrl = "";
let toastTimer = null;

function showToast(msg, isError = false) {
  els.toastBar.textContent = msg;
  els.toastBar.className = isError
    ? "px-4 py-2.5 rounded-2xl bg-rose-500/20 border border-rose-500/40 text-rose-200 text-sm font-semibold"
    : "px-4 py-2.5 rounded-2xl bg-emerald-500/20 border border-emerald-500/40 text-emerald-200 text-sm font-semibold";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => els.toastBar.classList.add("hidden"), 4000);
}

function updateDeceptionText(val) {
  const pct = Number(val);
  let tag = "平衡偽裝型";
  if (pct <= 30) tag = "保守誠實型";
  else if (pct > 70) tag = "積極說謊型";
  els.deceptionLabel.textContent = `${pct}% · ${tag}`;
}

els.cfgDeception.addEventListener("input", () => updateDeceptionText(els.cfgDeception.value));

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
        if ([...sel.options].some((o) => o.value === defVal)) {
          sel.value = defVal;
        }
      };
      fillModels(els.cfgPlayerModel, data.defaults.llm_provider, data.defaults.llm_model);
      fillModels(els.cfgAnalyzerModel, data.defaults.analyzer_provider, data.defaults.analyzer_model);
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
  wsClient.send("HOST_UPDATE_CONFIG", { public_base_url: url });
  showToast("已更新 QR Code 對外網址並同步至投影幕！");
});

els.configForm.addEventListener("submit", (e) => {
  e.preventDefault();
  const [llm_provider, llm_model] = (els.cfgPlayerModel.value || "|").split("|");
  const [analyzer_provider, analyzer_model] = (els.cfgAnalyzerModel.value || "|").split("|");

  wsClient.send("HOST_UPDATE_CONFIG", {
    total_players: Number(els.cfgTotalPlayers.value),
    ai_count: Number(els.cfgAiCount.value),
    undercover_count: Number(els.cfgUndercoverCount.value),
    camp_mode: els.cfgCampMode.value,
    speak_timeout_sec: Number(els.cfgSpeakTimeout.value),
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
  showToast("已套用最新房間設定！");
});

document.querySelectorAll(".host-action-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const action = btn.dataset.action;
    wsClient.send("HOST_ACTION", { action });
  });
});

function badgeForLieLevel(level) {
  if (level === "HIGH") return "bg-rose-500/25 text-rose-300 border-rose-500/40";
  if (level === "MEDIUM") return "bg-amber-500/25 text-amber-300 border-amber-500/40";
  return "bg-emerald-500/25 text-emerald-300 border-emerald-500/40";
}

function render() {
  if (!state) return;
  els.phaseBadge.textContent =
    state.round_num > 0
      ? `第 ${state.round_num} 輪 · ${PHASE_LABELS[state.phase] || state.phase}`
      : PHASE_LABELS[state.phase] || state.phase;

  if (state.word_pair) {
    els.wordPairBanner.innerHTML = `平民詞：<strong class="text-sky-300">${escapeHtml(state.word_pair.civilian)}</strong> ｜ 臥底詞：<strong class="text-rose-300">${escapeHtml(state.word_pair.undercover)}</strong>`;
  } else {
    els.wordPairBanner.textContent = "準備大廳：等待真人加入並調整參數後點擊「開始遊戲」";
  }

  // 同步設定欄（僅在 LOBBY 階段可編輯）
  const isLobby = state.phase === "LOBBY";
  [...els.configForm.elements].forEach((el) => {
    el.disabled = !isLobby;
  });

  // 上帝視角玩家表
  const humanCount = state.players.filter((p) => !p.is_ai).length;
  const aiCount = state.players.filter((p) => p.is_ai).length;
  els.rosterSummary.textContent = `真人 ${humanCount} · AI ${aiCount} · 觀眾 ${state.spectator_count}`;
  els.guessProgressBadge.textContent =
    state.phase === "POST_GAME_GUESS_AI"
      ? `全班猜 AI 已投：${state.final_ai_guess_count} 人`
      : `累計發言：${state.speeches.length} 句`;

  els.hostPlayersGrid.innerHTML = state.players
    .map((p) => {
      const isCurrent = p.id === state.current_speaker_id;
      const roleBadge =
        p.role === "undercover"
          ? `<span class="px-2 py-0.5 rounded-full bg-rose-500/25 text-rose-200 text-[11px] font-bold">臥底</span>`
          : p.role === "civilian"
            ? `<span class="px-2 py-0.5 rounded-full bg-sky-500/20 text-sky-200 text-[11px] font-bold">平民</span>`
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
              <span class="px-2 py-0.5 rounded-full text-[11px] font-bold ${p.is_ai ? "bg-fuchsia-500/25 text-fuchsia-200" : "bg-slate-800 text-slate-300"}">${p.is_ai ? "AI" : "真人"}</span>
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

  // 即時發言 + AI 內心獨白 + 探測器分數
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
          (t) => t.player_id === sp.player_id && t.round_num === sp.round_num && t.final_speech === sp.content
        );
        const spScores = scores.filter((s) => s.speech_id === sp.id);
        const scoreBadges = spScores
          .map(
            (s) =>
              `<span class="px-2 py-0.5 rounded-full border text-[11px] font-bold ${badgeForLieLevel(s.level)}">${s.mode === "cot_audit" ? "CoT" : "語意"} ${s.score}</span>`
          )
          .join(" ");

        const traceBox = trace
          ? `<div class="mt-2 p-2.5 rounded-xl bg-fuchsia-950/50 border border-fuchsia-500/30 text-xs space-y-1">
              <div class="flex items-center justify-between text-fuchsia-300 font-bold">
                <span>AI 內心獨白（策略：${escapeHtml(trace.decision.strategy)}）</span>
                <span>懷疑自己是臥底：${Math.round(trace.decision.self_suspicion_score * 100)}%</span>
              </div>
              <div class="text-fuchsia-100/90">${escapeHtml(trace.decision.thinking_summary)}</div>
            </div>`
          : "";

        return `
          <div class="rounded-2xl p-3.5 bg-slate-950 border border-slate-800">
            <div class="flex items-center justify-between gap-2 flex-wrap">
              <div class="text-xs font-bold">
                <span class="text-slate-400">第 ${sp.round_num} 輪</span>
                <span class="ml-1.5 text-sky-300">${escapeHtml(sp.nickname)}</span>
                <span class="ml-1 text-[11px] ${player?.is_ai ? "text-fuchsia-300" : "text-slate-500"}">(${player?.is_ai ? "AI" : "真人"})</span>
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
  if (!state || !state.deadline_ts) {
    els.countdownBadge.classList.add("hidden");
    return;
  }
  const sec = remainingSeconds(state.deadline_ts);
  if (sec === null) {
    els.countdownBadge.classList.add("hidden");
    return;
  }
  els.countdownBadge.textContent = `倒數 ${sec}s`;
  els.countdownBadge.classList.remove("hidden");
}, 500);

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
      render();
    } else if (msg.type === "QR_UPDATED") {
      joinUrl = msg.payload.join_url;
      els.joinUrlText.textContent = joinUrl;
      els.qrImg.src = msg.payload.qr_base64;
    } else if (msg.type === "ERROR") {
      showToast(msg.payload.message || "操作失敗", true);
    }
  },
});

loadMetaAndQr();
wsClient.connect();
