import {
  GameWSClient,
  PHASE_LABELS,
  escapeHtml,
  loadSession,
} from "/static/js/ws-client.js";
import { avatarHtml } from "/static/js/avatars.js";

const rootEl = document.querySelector("[data-room-code]");
const roomCode = rootEl.dataset.roomCode;
const session = loadSession(roomCode, "spectator");

if (!session || session.role !== "spectator" || !session.session_token) {
  window.location.href = `/?room=${roomCode}`;
}

const els = {
  connDot: document.getElementById("connDot"),
  specHeaderSub: document.getElementById("specHeaderSub"),
  phaseBadge: document.getElementById("phaseBadge"),
  toastBar: document.getElementById("toastBar"),
  mainScroll: document.getElementById("mainScroll"),
  playerChips: document.getElementById("playerChips"),
  speechWall: document.getElementById("speechWall"),
  typingBanner: document.getElementById("typingBanner"),
  typingText: document.getElementById("typingText"),
  revealSection: document.getElementById("revealSection"),
  guessPanel: document.getElementById("guessPanel"),
  guessTitle: document.getElementById("guessTitle"),
  guessCountLabel: document.getElementById("guessCountLabel"),
  guessButtonsGrid: document.getElementById("guessButtonsGrid"),
  submitGuessBtn: document.getElementById("submitGuessBtn"),
};

let state = null;
let selectedIds = new Set();
let toastTimer = null;
let typingClearTimer = null;
let lastSpeakerId = null;
let lastPhase = null;
let lockedRoundNum = null;
let editingLockedRound = false;
let submittedFinalLocally = false;

function clearTypingBanner() {
  clearTimeout(typingClearTimer);
  typingClearTimer = null;
  els.typingBanner.classList.add("hidden");
}

function showToast(msg, isError = false) {
  els.toastBar.textContent = msg;
  els.toastBar.className = isError
    ? "shrink-0 mx-4 mt-2 px-3.5 py-2 rounded-xl bg-rose-500/20 border border-rose-400/40 text-rose-200 text-xs font-semibold"
    : "shrink-0 mx-4 mt-2 px-3.5 py-2 rounded-xl bg-emerald-500/20 border border-emerald-400/40 text-emerald-200 text-xs font-semibold";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => els.toastBar.classList.add("hidden"), 3500);
}

function render() {
  if (!state) return;
  const aliveCount = state.players.filter((p) => p.is_alive).length;
  if (state.phase === "LOBBY" && state.lobby_anonymized) {
    const maxHumans = state.config_public?.max_human_slots ?? state.config_public?.total_players ?? state.players.length;
    els.specHeaderSub.textContent = `${session.nickname} · 已就緒 ${state.players.length}/${maxHumans} · 觀眾 ${state.spectator_count} 人`;
  } else {
    els.specHeaderSub.textContent = `${session.nickname} · 存活 ${aliveCount}/${state.players.length} · 觀眾 ${state.spectator_count} 人`;
  }
  els.phaseBadge.textContent =
    state.round_num > 0
      ? `第 ${state.round_num} 輪 · ${PHASE_LABELS[state.phase] || state.phase}`
      : PHASE_LABELS[state.phase] || state.phase;

  els.playerChips.innerHTML = state.players
    .map((p) => {
      const cls = !p.is_alive
        ? "bg-slate-900/40 border-slate-800 text-slate-500 line-through"
        : p.id === state.current_speaker_id
          ? "bg-sky-500/20 border-sky-400 text-sky-200 speaker-highlight"
          : "bg-slate-900 border-slate-800 text-slate-300";
      return `<span class="pl-1 pr-2.5 py-0.5 rounded-full border text-xs font-bold inline-flex items-center gap-1 ${cls}">${avatarHtml(state, p.id)}${escapeHtml(p.nickname)}</span>`;
    })
    .join("");

  if (state.phase === "ANALYSIS_REVEAL" && state.reveal) {
    els.guessPanel.classList.add("hidden");
    els.revealSection.classList.remove("hidden");
    const rev = state.reveal;
    const myRes = rev.turing_stats?.voter_results?.find((v) => v.guesser_id === session.player_id);
    const board = rev.turing_stats?.leaderboard || [];
    const myRow = board.find((r) => r.guesser_id === session.player_id);
    const rankLine = myRow
      ? `<div class="text-sm font-bold text-amber-200">猜 AI 排行榜第 ${myRow.rank} 名（共 ${board.length} 人）・${myRow.score} 分${myRow.round_points ? `，其中每輪直覺 +${myRow.round_points}` : ""}</div>`
      : "";
    const boardHtml = board.length
      ? `<div class="rounded-2xl bg-slate-900 border border-slate-800 p-3 space-y-1.5">
          <div class="text-xs font-bold text-slate-400">猜 AI 排行榜（最終猜中一位 10 分、全中 +10；每輪標中一位 2 分）</div>
          ${board
            .slice(0, 5)
            .map(
              (r) => `<div class="flex items-center justify-between text-sm ${r.guesser_id === session.player_id ? "font-black text-amber-200" : "text-slate-200"}">
                <span class="truncate">${r.rank}. ${escapeHtml(r.guesser_nickname)}${r.guesser_type === "spectator" ? "" : "（場上玩家）"}</span>
                <span class="font-mono font-bold shrink-0 ml-2">${r.score}</span>
              </div>`
            )
            .join("")}
        </div>`
      : "";
    const reasonLine = rev.win_reason
      ? `<div class="text-xs font-semibold text-amber-200">${escapeHtml(rev.win_reason)}</div>`
      : "";
    els.revealSection.innerHTML = `
      <div class="rounded-2xl bg-sky-500/10 border border-sky-400/50 p-4 text-center space-y-1">
        <div class="text-xs font-bold text-sky-300">${rev.winner === "CIVILIAN_WIN" ? "平民獲勝" : "臥底獲勝"}</div>
        ${reasonLine}
        <div class="text-sm font-bold text-white">平民詞「${escapeHtml(rev.word_pair?.civilian)}」 vs 臥底詞「${escapeHtml(rev.word_pair?.undercover)}」</div>
        ${myRes ? `<div class="text-xl font-black text-emerald-300 pt-1">你猜中了 ${myRes.correct_count} / ${rev.turing_stats.ai_count} 位 AI！</div>` : ""}
        ${rankLine}
      </div>
      ${boardHtml}
      <div class="space-y-2">
        ${rev.players
          .map(
            (p) => `
          <div class="rounded-2xl p-3 border ${p.is_ai ? "bg-fuchsia-500/15 border-fuchsia-400/50" : "bg-slate-900 border-slate-800"} flex items-center justify-between">
            <span class="font-bold text-sm">${escapeHtml(p.nickname)} <span class="text-xs text-slate-400 font-normal">(${escapeHtml(p.word || "")})</span></span>
            <span class="text-xs font-bold px-2 py-0.5 rounded-full ${p.is_ai ? "bg-fuchsia-500/30 text-fuchsia-200" : "bg-slate-800 text-slate-300"}">${p.is_ai ? "AI" : "真人"} · ${p.role === "undercover" ? "臥底" : "平民"}</span>
          </div>`
          )
          .join("")}
      </div>
    `;
    return;
  }

  els.revealSection.classList.add("hidden");

  if (!state.speeches.length) {
    if (state.phase === "LOBBY" && state.lobby_anonymized) {
      els.speechWall.innerHTML = `<div class="text-center text-xs text-slate-400 py-10">等待開局中（目前已有 ${state.players.length} 位參戰者就緒，開局後公開全員名單）</div>`;
    } else {
      els.speechWall.innerHTML = `<div class="text-center text-xs text-slate-500 py-10">等待玩家發言（觀眾端不顯示詞彙，一起來抓誰是 AI！）</div>`;
    }
  } else {
    els.speechWall.innerHTML = state.speeches
      .map(
        (sp) => `
        <div class="rounded-2xl p-3 bg-slate-900 border border-slate-800">
          <div class="text-[11px] font-bold text-sky-300 mb-0.5 flex items-center gap-1.5">${avatarHtml(state, sp.player_id, "w-6 h-6")}第 ${sp.round_num} 輪 · ${escapeHtml(sp.nickname)}${sp.is_tie_break ? " (PK)" : ""}</div>
          <div class="text-sm text-white">${escapeHtml(sp.content)}</div>
        </div>`
      )
      .join("");
    els.mainScroll.scrollTop = els.mainScroll.scrollHeight;
  }

  // 互動猜 AI 面板（送出後自動收合選項介面，避免擋住畫面或重複誤觸）
  const canLiveGuess = ["SPEAKING", "VOTING", "TIE_BREAKING", "ROUND_RESULT"].includes(state.phase);
  const isFinalVote = state.phase === "POST_GAME_GUESS_AI";
  els.guessPanel.classList.toggle("hidden", !canLiveGuess && !isFinalVote);

  if (canLiveGuess || isFinalVote) {
    const aiNeed = state.ai_count ?? 0;
    const maxPick = aiNeed > 0 ? Math.min(aiNeed, state.players.length) : 0;
    const alreadyFinal = Boolean(state.me?.has_submitted_ai_guess) || submittedFinalLocally;
    const pickedNames = Array.from(selectedIds)
      .map((pid) => state.players.find((p) => p.id === pid)?.nickname || pid)
      .join("、");

    // 1) 最終投票已完成：隱藏選單按鈕，只顯示簡潔確認條
    if (isFinalVote && alreadyFinal) {
      els.guessTitle.textContent = "已完成全班最終投票！";
      els.guessCountLabel.textContent = pickedNames ? `已投：${pickedNames}` : "已送出";
      els.guessButtonsGrid.classList.add("hidden");
      els.submitGuessBtn.classList.add("hidden");
      return;
    }

    // 2) 對局中本輪已鎖定直覺標記且非編輯狀態：收合選單並附「修改」按鈕
    if (canLiveGuess && lockedRoundNum === state.round_num && !editingLockedRound) {
      els.guessTitle.textContent = `第 ${state.round_num} 輪已標記：${pickedNames || "（無）"}`;
      els.guessCountLabel.innerHTML = `<button type="button" id="editRoundGuessBtn" class="px-2 py-0.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-sky-300 font-bold">修改</button>`;
      els.guessButtonsGrid.classList.add("hidden");
      els.submitGuessBtn.classList.add("hidden");
      const editBtn = document.getElementById("editRoundGuessBtn");
      if (editBtn) {
        editBtn.onclick = () => {
          editingLockedRound = true;
          render();
        };
      }
      return;
    }

    // 3) 展開選擇介面
    els.guessButtonsGrid.classList.remove("hidden");
    els.submitGuessBtn.classList.remove("hidden");
    els.guessTitle.textContent = isFinalVote
      ? "全班最終投票：哪幾位是 AI？"
      : `第 ${state.round_num} 輪直覺標記：目前懷疑誰是 AI？`;
    els.guessCountLabel.textContent = `已選 ${selectedIds.size} / ${maxPick}`;

    els.guessButtonsGrid.innerHTML = state.players
      .map((p) => {
        const picked = selectedIds.has(p.id);
        return `
          <button type="button" data-pid="${escapeHtml(p.id)}" class="spec-pick-btn py-2 px-2 rounded-xl border text-xs font-bold truncate transition ${picked ? "border-fuchsia-400 bg-fuchsia-500/25 text-white" : "border-slate-800 bg-slate-950 text-slate-300"}">
            ${escapeHtml(p.nickname)}
          </button>`;
      })
      .join("");

    els.guessButtonsGrid.querySelectorAll(".spec-pick-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const pid = btn.dataset.pid;
        if (selectedIds.has(pid)) selectedIds.delete(pid);
        else if (selectedIds.size < maxPick) selectedIds.add(pid);
        render();
      });
    });

    els.submitGuessBtn.disabled = isFinalVote
      ? maxPick > 0 && selectedIds.size < maxPick
      : maxPick > 0 && selectedIds.size === 0;
    els.submitGuessBtn.textContent = isFinalVote ? "送出全班最終投票" : "記錄本輪直覺猜測";
  }
}

els.submitGuessBtn.addEventListener("click", () => {
  if (!state) return;
  const isFinal = state.phase === "POST_GAME_GUESS_AI";
  const aiNeed = state.ai_count ?? 0;
  const requiredFinal = aiNeed > 0 ? Math.min(aiNeed, state.players.length) : 0;
  if (isFinal && requiredFinal > 0 && selectedIds.size < requiredFinal) {
    showToast(`請選滿 ${requiredFinal} 位你認為是 AI 的玩家`, true);
    return;
  }
  const sent = wsClient.send("SUBMIT_AI_GUESS", {
    suspected_ai_ids: Array.from(selectedIds),
    round_num: state.round_num,
    is_final: isFinal,
  });
  if (!sent) {
    showToast("連線中斷，尚未送出，請稍後重試", true);
    return;
  }
  if (isFinal) {
    submittedFinalLocally = true;
  } else {
    lockedRoundNum = state.round_num;
    editingLockedRound = false;
  }
  showToast(isFinal ? "已送出最終投票！" : `已記錄第 ${state.round_num} 輪直覺猜測`);
  render();
});

const wsClient = new GameWSClient({
  roomCode,
  token: session?.session_token || "",
  clientType: "spectator",
  onStatusChange(status, reason) {
    if (status === "connected") {
      els.connDot.className = "w-2.5 h-2.5 rounded-full bg-emerald-400";
    } else if (status === "rejected") {
      els.connDot.className = "w-2.5 h-2.5 rounded-full bg-rose-500";
      showToast(reason || "連線被拒絕", true);
    } else {
      els.connDot.className = "w-2.5 h-2.5 rounded-full bg-amber-400 animate-pulse";
    }
  },
  onEvent(msg) {
    if (msg.type === "FULL_STATE_SYNC") {
      const prevRound = state?.round_num;
      state = msg.payload;
      if (state.phase !== lastPhase || state.current_speaker_id !== lastSpeakerId) {
        clearTypingBanner();
        lastPhase = state.phase;
        lastSpeakerId = state.current_speaker_id;
      }
      if (state.phase === "LOBBY") {
        selectedIds.clear();
        lockedRoundNum = null;
        editingLockedRound = false;
        submittedFinalLocally = false;
      } else if (prevRound !== state.round_num) {
        editingLockedRound = false;
      }
      render();
    } else if (msg.type === "PLAYER_TYPING") {
      els.typingText.textContent = `${msg.payload.nickname} 正在輸入中`;
      els.typingBanner.classList.remove("hidden");
      clearTimeout(typingClearTimer);
      typingClearTimer = setTimeout(() => {
        els.typingBanner.classList.add("hidden");
      }, 10000);
    } else if (msg.type === "SPEECH_ADDED") {
      clearTypingBanner();
    } else if (msg.type === "REVEAL_DATA") {
      if (state) {
        state.phase = "ANALYSIS_REVEAL";
        state.reveal = msg.payload;
        render();
      }
    } else if (msg.type === "ERROR") {
      showToast(msg.payload.message || "操作失敗", true);
    }
  },
});

wsClient.connect();
