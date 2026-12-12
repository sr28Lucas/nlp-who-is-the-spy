import {
  GameWSClient,
  PHASE_LABELS,
  escapeHtml,
  loadSession,
  normalizeWord,
  remainingSeconds,
} from "/static/js/ws-client.js";
import { avatarHtml } from "/static/js/avatars.js";

const rootEl = document.querySelector("[data-room-code]");
const roomCode = rootEl.dataset.roomCode;
const session = loadSession(roomCode, "player");

if (!session || session.role !== "player" || !session.session_token) {
  window.location.href = `/?room=${roomCode}`;
}

const els = {
  connDot: document.getElementById("connDot"),
  roundBadge: document.getElementById("roundBadge"),
  myNicknameBar: document.getElementById("myNicknameBar"),
  wordCardBtn: document.getElementById("wordCardBtn"),
  myWordText: document.getElementById("myWordText"),
  toastBar: document.getElementById("toastBar"),
  statusBanner: document.getElementById("statusBanner"),
  statusText: document.getElementById("statusText"),
  countdownBadge: document.getElementById("countdownBadge"),
  mainScroll: document.getElementById("mainScroll"),
  lobbyView: document.getElementById("lobbyView"),
  lobbySubtext: document.getElementById("lobbySubtext"),
  lobbyPlayersGrid: document.getElementById("lobbyPlayersGrid"),
  gameView: document.getElementById("gameView"),
  playerChips: document.getElementById("playerChips"),
  speechTimeline: document.getElementById("speechTimeline"),
  typingBanner: document.getElementById("typingBanner"),
  typingText: document.getElementById("typingText"),
  roundResultCard: document.getElementById("roundResultCard"),
  guessAiView: document.getElementById("guessAiView"),
  winnerBannerGuessAi: document.getElementById("winnerBannerGuessAi"),
  guessAiHint: document.getElementById("guessAiHint"),
  guessAiCards: document.getElementById("guessAiCards"),
  submitAiGuessBtn: document.getElementById("submitAiGuessBtn"),
  revealView: document.getElementById("revealView"),
  revealSummaryCard: document.getElementById("revealSummaryCard"),
  revealPlayersList: document.getElementById("revealPlayersList"),
  speechForm: document.getElementById("speechForm"),
  speechInput: document.getElementById("speechInput"),
  speechSendBtn: document.getElementById("speechSendBtn"),
  wordWarning: document.getElementById("wordWarning"),
  voteDock: document.getElementById("voteDock"),
  voteDockTitle: document.getElementById("voteDockTitle"),
  voteButtonsGrid: document.getElementById("voteButtonsGrid"),
  waitingDock: document.getElementById("waitingDock"),
  guessWordModal: document.getElementById("guessWordModal"),
  guessWordForm: document.getElementById("guessWordForm"),
  guessWordInput: document.getElementById("guessWordInput"),
  guessWordTimer: document.getElementById("guessWordTimer"),
};

let state = null;
let myWord = null;
let wordBlurred = false;
let selectedAiIds = new Set();
let toastTimer = null;
let typingClearTimer = null;
let typingBannerMode = "none"; // "none" | "typing" | "buffering"
let lastTypingEventAt = 0;
let lastTypingSentAt = 0;
let turnStartedAt = Date.now();
let lastSpeakerId = null;

function resetTypingBanner() {
  clearTimeout(typingClearTimer);
  typingClearTimer = null;
  typingBannerMode = "none";
  lastTypingEventAt = 0;
  els.typingBanner.classList.add("hidden");
}

function showToast(msg, isError = true) {
  els.toastBar.textContent = msg;
  els.toastBar.className = isError
    ? "shrink-0 mx-4 mt-2 px-3.5 py-2 rounded-xl bg-rose-500/20 border border-rose-500/40 text-rose-200 text-xs font-semibold"
    : "shrink-0 mx-4 mt-2 px-3.5 py-2 rounded-xl bg-emerald-500/20 border border-emerald-500/40 text-emerald-200 text-xs font-semibold";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => els.toastBar.classList.add("hidden"), 4000);
}

els.wordCardBtn.addEventListener("click", () => {
  wordBlurred = !wordBlurred;
  els.myWordText.classList.toggle("word-blurred", wordBlurred);
});

function checkOwnWordClientSide() {
  const val = els.speechInput.value.trim();
  const forbidden = myWord && normalizeWord(myWord) && normalizeWord(val).includes(normalizeWord(myWord));
  els.wordWarning.classList.toggle("hidden", !forbidden);
  const canSend =
    Boolean(val) &&
    !forbidden &&
    state &&
    (state.phase === "SPEAKING" || state.phase === "TIE_BREAKING") &&
    state.current_speaker_id === session.player_id;
  els.speechSendBtn.disabled = !canSend;
}

els.speechInput.addEventListener("input", () => {
  checkOwnWordClientSide();
  const val = els.speechInput.value.trim();
  const isMyTurn =
    state &&
    (state.phase === "SPEAKING" || state.phase === "TIE_BREAKING") &&
    state.current_speaker_id === session.player_id;
  if (val && isMyTurn) {
    const now = Date.now();
    if (now - lastTypingSentAt >= 2500) {
      if (wsClient.send("TYPING", {})) {
        lastTypingSentAt = now;
      }
    }
  }
});

function findPlayerName(pid) {
  const p = state?.players?.find((x) => x.id === pid);
  return p ? p.nickname : pid;
}

function render() {
  if (!state) return;
  const me = state.me || {};
  if (me.my_word) myWord = me.my_word;

  els.myNicknameBar.textContent = `${me.nickname || session.nickname}${me.is_alive === false ? "（已出局）" : ""}`;
  els.myWordText.textContent = myWord || "等待發牌";
  els.myWordText.classList.toggle("word-blurred", wordBlurred);

  const phaseText = PHASE_LABELS[state.phase] || state.phase;
  els.roundBadge.textContent = state.round_num > 0 ? `第 ${state.round_num} 輪 · ${phaseText}` : phaseText;

  if (state.current_speaker_id !== lastSpeakerId) {
    if (lastSpeakerId === session.player_id) {
      els.speechInput.value = "";
    }
    lastSpeakerId = state.current_speaker_id;
    turnStartedAt = Date.now();
    lastTypingSentAt = 0;
    resetTypingBanner();
  } else if (
    state.phase !== "SPEAKING" &&
    state.phase !== "TIE_BREAKING" &&
    typingBannerMode !== "none"
  ) {
    resetTypingBanner();
  }

  // 切換主視圖
  els.lobbyView.classList.toggle("hidden", state.phase !== "LOBBY");
  const inGame = ["ASSIGNING", "SPEAKING", "VOTING", "TIE_BREAKING", "ROUND_RESULT", "GUESS_WORD"].includes(state.phase);
  els.gameView.classList.toggle("hidden", !inGame);
  els.guessAiView.classList.toggle("hidden", state.phase !== "POST_GAME_GUESS_AI");
  els.revealView.classList.toggle("hidden", state.phase !== "ANALYSIS_REVEAL");

  // 狀態橫幅
  if (inGame) {
    els.statusBanner.classList.remove("hidden");
    if (state.phase === "ASSIGNING") {
      els.statusText.textContent = "詞彙已發放！請先看右上角你的詞彙";
    } else if (state.phase === "SPEAKING" || state.phase === "TIE_BREAKING") {
      const spName = state.current_speaker_id ? findPlayerName(state.current_speaker_id) : "";
      const isMe = state.current_speaker_id === session.player_id;
      const pkPrefix = state.phase === "TIE_BREAKING" ? "【平票 PK】" : "";
      // 兩人交棒的空檔 current_speaker_id 是 null，不要顯示「等待 null 發言中」
      els.statusText.textContent = isMe
        ? `${pkPrefix}輪到你發言了！`
        : spName ? `${pkPrefix}等待 ${spName} 發言中...` : `${pkPrefix}換下一位發言中...`;
    } else if (state.phase === "VOTING") {
      els.statusText.textContent = state.is_tie_break_vote ? "平票重投！請在平票候選人中選出臥底" : "發言結束！請投票選出最可疑的臥底";
    } else if (state.phase === "ROUND_RESULT") {
      els.statusText.textContent = "本輪投票結果揭曉";
    } else if (state.phase === "GUESS_WORD") {
      const gName = findPlayerName(state.guessing_player_id);
      els.statusText.textContent = `最後一名臥底（${gName}）正在嘗試猜詞翻盤...`;
    }
  } else {
    els.statusBanner.classList.add("hidden");
  }

  // 1. LOBBY
  if (state.phase === "LOBBY") {
    if (state.lobby_anonymized) {
      const maxHumans = state.config_public.max_human_slots ?? state.config_public.total_players;
      els.lobbySubtext.textContent = `已就緒 ${state.players.length} / ${maxHumans} 位參戰者（開局後隨機混入 AI 並揭曉全員名單）｜觀眾 ${state.spectator_count} 人`;
    } else {
      els.lobbySubtext.textContent = `場上席次 ${state.players.length} / ${state.config_public.total_players} 人｜觀眾 ${state.spectator_count} 人`;
    }
    els.lobbyPlayersGrid.innerHTML = state.players
      .map(
        (p) => `
        <div class="rounded-2xl bg-slate-900 border ${p.id === session.player_id ? "border-sky-400 bg-sky-500/10" : "border-slate-800"} p-3 flex items-center gap-2.5">
          ${avatarHtml(state, p.id, "w-9 h-9") || `<div class="w-9 h-9 rounded-xl bg-indigo-500/30 text-indigo-200 font-black flex items-center justify-center text-sm">
            ${escapeHtml(p.nickname.slice(0, 1))}
          </div>`}
          <div class="min-w-0">
            <div class="font-bold text-sm truncate">${escapeHtml(p.nickname)}${p.id === session.player_id ? " (你)" : ""}</div>
            <div class="text-[11px] ${p.connected ? "text-emerald-400" : "text-slate-500"}">${p.connected ? "已就緒" : "離線"}</div>
          </div>
        </div>`
      )
      .join("");
  }

  // 2. GAME VIEW
  if (inGame) {
    els.playerChips.innerHTML = state.players
      .map((p) => {
        const isCurrent = p.id === state.current_speaker_id;
        const isMe = p.id === session.player_id;
        const cls = !p.is_alive
          ? "bg-slate-900/50 border-slate-800 text-slate-500 line-through"
          : isCurrent
            ? "bg-sky-500/20 border-sky-400 text-sky-200 speaker-highlight"
            : isMe
              ? "bg-indigo-500/20 border-indigo-400/60 text-indigo-200"
              : "bg-slate-900 border-slate-800 text-slate-300";
        return `<span class="pl-1 pr-2.5 py-0.5 rounded-full border text-xs font-bold inline-flex items-center gap-1 ${cls}">
          ${avatarHtml(state, p.id)}${escapeHtml(p.nickname)}${p.has_voted && state.phase === "VOTING" ? " ✓" : ""}
        </span>`;
      })
      .join("");

    // 依回合渲染發言時間軸
    if (!state.speeches.length) {
      els.speechTimeline.innerHTML = `<div class="text-center text-xs text-slate-500 py-8">等待第一位玩家發言...</div>`;
    } else {
      let lastRound = null;
      const html = [];
      for (const sp of state.speeches) {
        if (sp.round_num !== lastRound) {
          lastRound = sp.round_num;
          html.push(`<div class="text-center text-[11px] font-bold text-slate-500 py-1">— 第 ${sp.round_num} 輪 —</div>`);
        }
        const isMe = sp.player_id === session.player_id;
        html.push(`
          <div class="rounded-2xl p-3 border ${isMe ? "bg-indigo-600/20 border-indigo-400/50 ml-6" : "bg-slate-900 border-slate-800 mr-6"}">
            <div class="flex items-center justify-between text-[11px] mb-1">
              <span class="font-bold inline-flex items-center gap-1.5 ${isMe ? "text-indigo-300" : "text-sky-300"}">
                ${avatarHtml(state, sp.player_id, "w-6 h-6")}${escapeHtml(sp.nickname)}${isMe ? " (你)" : ""}${sp.is_tie_break ? " · PK" : ""}
              </span>
            </div>
            <div class="text-sm text-white leading-relaxed">${escapeHtml(sp.content)}</div>
          </div>
        `);
      }
      els.speechTimeline.innerHTML = html.join("");
      els.mainScroll.scrollTop = els.mainScroll.scrollHeight;
    }

    // 本輪投票結果卡片
    if (state.phase === "ROUND_RESULT" && state.last_round_result) {
      const rr = state.last_round_result;
      els.roundResultCard.classList.remove("hidden");
      const votersByTarget = rr.voters_by_target || {};
      const voteCounts = rr.vote_counts || {};
      const voteEntries = Object.entries(votersByTarget)
        .filter(([, voters]) => Array.isArray(voters) && voters.length > 0)
        .sort((a, b) => (voteCounts[b[0]] ?? b[1].length) - (voteCounts[a[0]] ?? a[1].length));
      const voteBreakdownHtml = voteEntries.length
        ? `<div class="pt-2 mt-2 border-t border-indigo-400/25 space-y-1 text-xs text-slate-300">
            <div class="font-bold text-indigo-300">本輪票型明細</div>
            ${voteEntries
              .map(([targetId, voters]) => {
                const count = voteCounts[targetId] ?? voters.length;
                const voterNames = voters.map((vid) => findPlayerName(vid)).join("、");
                return `<div class="leading-relaxed"><span class="font-bold text-white">${escapeHtml(findPlayerName(targetId))}</span>（${count} 票）：${escapeHtml(voterNames)}</div>`;
              })
              .join("")}
          </div>`
        : "";
      if (rr.eliminated_player_id) {
        const spyBadge = rr.eliminated_is_undercover
          ? `<span class="text-rose-300 font-black">是臥底！</span>`
          : `<span class="text-sky-300 font-black">不是臥底（是平民）</span>`;
        els.roundResultCard.innerHTML = `
          <div class="text-base font-black text-white">出局玩家：${escapeHtml(rr.eliminated_nickname)}</div>
          <div class="text-sm text-slate-300">身分揭曉：${spyBadge}</div>
          ${voteBreakdownHtml}
        `;
      } else {
        els.roundResultCard.innerHTML = `
          <div class="text-base font-black text-amber-300">${escapeHtml(rr.no_elimination_reason || "本輪無人出局")}</div>
          ${voteBreakdownHtml}
        `;
      }
    } else {
      els.roundResultCard.classList.add("hidden");
    }
  }

  // 3. 底部操作區切換
  const isMySpeakTurn =
    (state.phase === "SPEAKING" || state.phase === "TIE_BREAKING") &&
    state.current_speaker_id === session.player_id &&
    me.is_alive;

  els.speechForm.classList.toggle("hidden", !isMySpeakTurn);
  const showVote = state.phase === "VOTING" && me.is_alive && !me.has_voted;
  els.voteDock.classList.toggle("hidden", !showVote);
  els.waitingDock.classList.toggle("hidden", isMySpeakTurn || showVote);

  if (isMySpeakTurn) {
    checkOwnWordClientSide();
    if (document.activeElement !== els.speechInput) {
      els.speechInput.focus();
    }
  } else if (showVote) {
    const validTargets = me.valid_vote_targets || [];
    els.voteDockTitle.textContent = state.is_tie_break_vote
      ? "平票重投：只能投給平票候選人"
      : "投票階段：點選你最懷疑的臥底";
    els.voteButtonsGrid.innerHTML = validTargets
      .map(
        (pid) => `
        <button type="button" data-vote-id="${escapeHtml(pid)}" class="vote-target-btn py-3 px-3 rounded-2xl bg-slate-800 hover:bg-rose-500/20 border border-slate-700 hover:border-rose-400 text-white font-bold text-sm active:scale-95 transition">
          投給 ${escapeHtml(findPlayerName(pid))}
        </button>`
      )
      .join("");
    els.voteButtonsGrid.querySelectorAll(".vote-target-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!wsClient.send("SUBMIT_VOTE", { target_id: btn.dataset.voteId })) {
          showToast("連線中斷，投票尚未送出，請稍後重試");
        }
      });
    });
  } else {
    if (state.phase === "VOTING" && me.has_voted) {
      els.waitingDock.textContent = "已完成投票，等待其他存活玩家...";
    } else if (me.is_alive === false && inGame) {
      els.waitingDock.textContent = "你已出局，可持續觀戰等待賽後猜 AI！";
    } else if (state.phase === "SPEAKING" || state.phase === "TIE_BREAKING") {
      els.waitingDock.textContent = state.current_speaker_id
        ? `等待 ${findPlayerName(state.current_speaker_id)} 發言中...`
        : "換下一位發言中...";
    } else {
      els.waitingDock.textContent = PHASE_LABELS[state.phase] || "等待中...";
    }
  }

  // 4. 猜詞翻盤彈窗（僅剛出局臥底可見）
  const showGuessModal =
    state.phase === "GUESS_WORD" && state.guessing_player_id === session.player_id;
  els.guessWordModal.classList.toggle("hidden", !showGuessModal);

  // 5. 賽後猜 AI 視圖（送出後自動隱藏選擇卡片與送出按鈕，只留精簡確認）
  if (state.phase === "POST_GAME_GUESS_AI") {
    const winnerText = state.winner === "CIVILIAN_WIN" ? "平民陣營獲勝！" : "臥底陣營獲勝！";
    const reasonSuffix = state.win_reason ? `（${state.win_reason}）` : "";
    els.winnerBannerGuessAi.textContent = `勝負已分：${winnerText}${reasonSuffix}`;
    const aiNeed = state.ai_count || 0;
    const selectablePlayers = state.players.filter((p) => p.id !== session.player_id);
    const requiredPicks = aiNeed > 0 ? Math.min(aiNeed, selectablePlayers.length) : 0;
    const submitted = Boolean(me.has_submitted_ai_guess);
    els.guessAiHint.textContent = submitted
      ? "你已完成最終投票！請看大螢幕等待主持人揭曉答案"
      : requiredPicks > 0
        ? `請選出你認為是 AI 的 ${requiredPicks} 位玩家（已選 ${selectedAiIds.size} / ${requiredPicks}）`
        : "本局無 AI 玩家，可直接送出";

    els.guessAiCards.classList.toggle("hidden", submitted);
    els.submitAiGuessBtn.classList.toggle("hidden", submitted);

    if (!submitted) {
      els.guessAiCards.innerHTML = selectablePlayers
        .map((p) => {
          const picked = selectedAiIds.has(p.id);
          return `
            <button type="button" data-ai-id="${escapeHtml(p.id)}" class="ai-pick-btn p-3.5 rounded-2xl border-2 text-left transition ${picked ? "border-fuchsia-400 bg-fuchsia-500/20 text-white" : "border-slate-800 bg-slate-900 text-slate-300"}">
              <div class="font-bold text-sm">${escapeHtml(p.nickname)}</div>
              <div class="text-[11px] mt-0.5 ${picked ? "text-fuchsia-300" : "text-slate-500"}">${picked ? "已勾選為 AI" : "點擊選擇"}</div>
            </button>`;
        })
        .join("");

      els.guessAiCards.querySelectorAll(".ai-pick-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const pid = btn.dataset.aiId;
          if (selectedAiIds.has(pid)) {
            selectedAiIds.delete(pid);
          } else if (selectedAiIds.size < requiredPicks) {
            selectedAiIds.add(pid);
          }
          render();
        });
      });

      els.submitAiGuessBtn.disabled = requiredPicks > 0 && selectedAiIds.size < requiredPicks;
      els.submitAiGuessBtn.textContent = "送出我的猜測";
    }
  }

  // 6. 賽後揭曉視圖
  if (state.phase === "ANALYSIS_REVEAL" && state.reveal) {
    const rev = state.reveal;
    const myRes = rev.turing_stats?.voter_results?.find((v) => v.guesser_id === session.player_id);
    const scoreLine = myRes
      ? `<div class="text-lg font-black text-emerald-300">你猜中了 ${myRes.correct_count} / ${rev.turing_stats.ai_count} 位 AI！</div>`
      : "";
    const wordsLine = rev.word_pair
      ? `平民詞「${escapeHtml(rev.word_pair.civilian)}」 vs 臥底詞「${escapeHtml(rev.word_pair.undercover)}」`
      : "";
    const reasonLine = rev.win_reason
      ? `<div class="text-xs text-amber-200 font-semibold">${escapeHtml(rev.win_reason)}</div>`
      : "";
    els.revealSummaryCard.innerHTML = `
      <div class="text-xs font-bold text-sky-300">${rev.winner === "CIVILIAN_WIN" ? "平民獲勝" : "臥底獲勝"}</div>
      ${reasonLine}
      <div class="text-base font-bold text-white">${wordsLine}</div>
      ${scoreLine}
    `;
    els.revealPlayersList.innerHTML = rev.players
      .map(
        (p) => `
        <div class="rounded-2xl p-3 border ${p.is_ai ? "bg-fuchsia-500/15 border-fuchsia-400/50" : "bg-slate-900 border-slate-800"} flex items-center justify-between">
          <div>
            <span class="font-bold text-sm text-white">${escapeHtml(p.nickname)}</span>
            <span class="ml-2 text-xs text-slate-400">${escapeHtml(p.word || "")}</span>
          </div>
          <div class="flex gap-1.5 text-xs font-bold">
            <span class="px-2 py-0.5 rounded-full ${p.is_ai ? "bg-fuchsia-500/30 text-fuchsia-200" : "bg-slate-800 text-slate-300"}">${p.is_ai ? "AI" : "真人"}</span>
            <span class="px-2 py-0.5 rounded-full ${p.role === "undercover" ? "bg-rose-500/30 text-rose-200" : "bg-sky-500/20 text-sky-200"}">${p.role === "undercover" ? "臥底" : "平民"}</span>
          </div>
        </div>`
      )
      .join("");
  }
}

els.speechForm.addEventListener("submit", (e) => {
  e.preventDefault();
  const content = els.speechInput.value.trim();
  if (!content) return;
  const sent = wsClient.send("SUBMIT_SPEECH", { content });
  if (!sent) {
    showToast("連線中斷，發言尚未送出，請稍後重試");
    return;
  }
  checkOwnWordClientSide();
});

els.guessWordForm.addEventListener("submit", (e) => {
  e.preventDefault();
  const guess = els.guessWordInput.value.trim();
  if (!guess) return;
  const sent = wsClient.send("SUBMIT_GUESS_WORD", { guess });
  if (!sent) {
    showToast("連線中斷，猜詞尚未送出，請稍後重試");
    return;
  }
  els.guessWordInput.value = "";
});

els.submitAiGuessBtn.addEventListener("click", () => {
  if (!state) return;
  const aiNeed = state.ai_count || 0;
  const selectableCount = state.players.filter((p) => p.id !== session.player_id).length;
  const requiredPicks = aiNeed > 0 ? Math.min(aiNeed, selectableCount) : 0;
  if (requiredPicks > 0 && selectedAiIds.size < requiredPicks) {
    showToast(`請選滿 ${requiredPicks} 位你認為是 AI 的玩家`);
    return;
  }
  const sent = wsClient.send("SUBMIT_AI_GUESS", {
    suspected_ai_ids: Array.from(selectedAiIds),
    is_final: true,
  });
  if (!sent) {
    showToast("連線中斷，猜測尚未送出，請稍後重試");
    return;
  }
  showToast("已送出你的猜測！", false);
});

// 每秒更新倒數計時器與串流緩衝提示（不暴露誰是 AI）
setInterval(() => {
  if (!state || !state.deadline_ts) {
    els.countdownBadge.classList.add("hidden");
  } else {
    const sec = remainingSeconds(state.deadline_ts);
    if (sec === null) {
      els.countdownBadge.classList.add("hidden");
    } else {
      els.countdownBadge.textContent = `${sec}s`;
      els.countdownBadge.classList.remove("hidden");
      if (state.phase === "GUESS_WORD") {
        els.guessWordTimer.textContent = `${sec}s`;
      }
    }
  }

  if (
    state &&
    (state.phase === "SPEAKING" || state.phase === "TIE_BREAKING") &&
    state.current_speaker_id &&
    state.current_speaker_id !== session.player_id
  ) {
    const now = Date.now();
    if (
      now - turnStartedAt > 5000 &&
      now - lastTypingEventAt > 4000 &&
      typingBannerMode !== "buffering"
    ) {
      typingBannerMode = "buffering";
      els.typingBanner.classList.remove("hidden");
      els.typingText.innerHTML = `<span class="stream-spinner mr-1.5 align-middle"></span>${escapeHtml(findPlayerName(state.current_speaker_id))} 思考緩衝中`;
    }
  } else if (typingBannerMode === "buffering") {
    resetTypingBanner();
  }
}, 500);

const wsClient = new GameWSClient({
  roomCode,
  token: session?.session_token || "",
  clientType: "player",
  onStatusChange(status, reason) {
    if (status === "connected") {
      els.connDot.className = "w-2.5 h-2.5 rounded-full bg-emerald-400 shrink-0";
    } else if (status === "rejected") {
      els.connDot.className = "w-2.5 h-2.5 rounded-full bg-rose-500 shrink-0";
      showToast(reason || "無法連入房間，請重新加入");
    } else {
      els.connDot.className = "w-2.5 h-2.5 rounded-full bg-amber-400 animate-pulse shrink-0";
    }
  },
  onEvent(msg) {
    if (msg.type === "FULL_STATE_SYNC") {
      state = msg.payload;
      if (state.phase === "LOBBY") {
        myWord = null;
        selectedAiIds.clear();
        els.speechInput.value = "";
      }
      render();
    } else if (msg.type === "YOUR_WORD") {
      myWord = msg.payload.word;
      render();
    } else if (msg.type === "PLAYER_TYPING") {
      if (msg.payload?.player_id === session.player_id) return;
      lastTypingEventAt = Date.now();
      typingBannerMode = "typing";
      els.typingText.textContent = `${msg.payload.nickname} 正在輸入中`;
      els.typingBanner.classList.remove("hidden");
      clearTimeout(typingClearTimer);
      typingClearTimer = setTimeout(() => {
        if (typingBannerMode === "typing") {
          typingBannerMode = "none";
          els.typingBanner.classList.add("hidden");
        }
      }, 10000);
    } else if (msg.type === "SPEECH_ADDED") {
      resetTypingBanner();
      if (msg.payload?.player_id === session.player_id) {
        els.speechInput.value = "";
        checkOwnWordClientSide();
      }
    } else if (msg.type === "SPEECH_REJECTED") {
      showToast(msg.payload.reason || "發言違規，請修改後重送");
    } else if (msg.type === "REVEAL_DATA") {
      if (state) {
        state.phase = "ANALYSIS_REVEAL";
        state.reveal = msg.payload;
        render();
      }
    } else if (msg.type === "ERROR") {
      showToast(msg.payload.message || "操作失敗");
    }
  },
});

wsClient.connect();
