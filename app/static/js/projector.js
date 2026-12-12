import {
  GameWSClient,
  PHASE_LABELS,
  escapeHtml,
  loadSession,
  remainingSeconds,
  saveSession,
  winnerLabel,
} from "/static/js/ws-client.js";
import { avatarHtml } from "/static/js/avatars.js";

const rootEl = document.querySelector("[data-room-code]");
const roomCode = rootEl.dataset.roomCode;
const initialToken = rootEl.dataset.initialToken || "";
// 遊戲中預設顯示 3D 圓桌；網址加 ?stage=2d 改用原本的 2D 玩家狀態牆。
const pageParams = new URLSearchParams(window.location.search);
const use2dStage = pageParams.get("stage") === "2d";
// ?q=low 關掉 3D 的環境光遮蔽，給效能較弱的電腦用。
const stageQuality = pageParams.get("q") === "low" ? "&q=low" : "";
const savedSession =
  loadSession(roomCode, "projector") ||
  loadSession(roomCode, "host") ||
  loadSession(roomCode) ||
  {};
const projectorToken = initialToken || savedSession.projector_token || savedSession.host_token || "";
if (initialToken) {
  saveSession(roomCode, {
    role: "projector",
    projector_token: initialToken,
  });
}
if (window.location.search.includes("token=")) {
  window.history.replaceState({}, "", window.location.pathname);
}

const els = {
  phaseBadge: document.getElementById("phaseBadge"),
  spectatorBadge: document.getElementById("spectatorBadge"),
  countdownBadge: document.getElementById("countdownBadge"),
  lobbySection: document.getElementById("lobbySection"),
  qrImg: document.getElementById("qrImg"),
  joinUrlText: document.getElementById("joinUrlText"),
  lobbyCount: document.getElementById("lobbyCount"),
  lobbyPlayersGrid: document.getElementById("lobbyPlayersGrid"),
  gameSection: document.getElementById("gameSection"),
  gameStatusTitle: document.getElementById("gameStatusTitle"),
  gameStatusSub: document.getElementById("gameStatusSub"),
  gamePlayersList: document.getElementById("gamePlayersList"),
  speechStream: document.getElementById("speechStream"),
  typingBanner: document.getElementById("typingBanner"),
  typingText: document.getElementById("typingText"),
  roundResultBanner: document.getElementById("roundResultBanner"),
  guessAiSection: document.getElementById("guessAiSection"),
  guessAiWinnerBadge: document.getElementById("guessAiWinnerBadge"),
  guessAiVoteCounter: document.getElementById("guessAiVoteCounter"),
  guessAiSplitCounter: document.getElementById("guessAiSplitCounter"),
  revealSection: document.getElementById("revealSection"),
  revealHeaderCard: document.getElementById("revealHeaderCard"),
  revealIdentityRow: document.getElementById("revealIdentityRow"),
  aiTabs: document.getElementById("aiTabs"),
  aiThinkingTimeline: document.getElementById("aiThinkingTimeline"),
  turingRateBadge: document.getElementById("turingRateBadge"),
  lieLightsRow: document.getElementById("lieLightsRow"),
  lieDetailBox: document.getElementById("lieDetailBox"),
  revealStepper: document.getElementById("revealStepper"),
  revealPrevBtn: document.getElementById("revealPrevBtn"),
  revealNextBtn: document.getElementById("revealNextBtn"),
  revealCounter: document.getElementById("revealCounter"),
};

const isDay = document.documentElement.dataset.theme === "day";

// ---------- 揭曉頁分 5 步 ----------
const REVEAL_STEPS = ["誰贏了", "真實身分", "全班猜 AI", "AI 的想法", "測謊分數"];
let revealStep = 0;
// 主控台和投影幕在同一個瀏覽器時，用 BroadcastChannel 讓主控台也能按「下一步」
const revealChannel = "BroadcastChannel" in window ? new BroadcastChannel(`spy-reveal-${roomCode}`) : null;

function announceRevealStep() {
  revealChannel?.postMessage({ type: "step", step: revealStep, total: REVEAL_STEPS.length, title: REVEAL_STEPS[revealStep] });
}

function showRevealStep(i) {
  const prev = revealStep;
  revealStep = Math.max(0, Math.min(REVEAL_STEPS.length - 1, i));
  document.querySelectorAll("[data-reveal-step]").forEach((el) => {
    el.classList.toggle("hidden", Number(el.dataset.revealStep) !== revealStep);
  });
  els.revealStepper.innerHTML = REVEAL_STEPS.map(
    (t, j) =>
      `<li class="px-3 py-1 rounded-full ${j === revealStep ? "bg-sky-500 text-slate-950" : j < revealStep ? "bg-slate-800 text-slate-300" : "text-slate-500"}">${j + 1} ${t}</li>`
  ).join("");
  els.revealCounter.textContent = `${revealStep + 1} / ${REVEAL_STEPS.length}`;
  els.revealPrevBtn.disabled = revealStep === 0;
  els.revealNextBtn.disabled = revealStep === REVEAL_STEPS.length - 1;
  if (revealStep === 1 && prev !== 1) {
    // 身分卡一張張翻開：重新觸發動畫
    els.revealIdentityRow.querySelectorAll(".reveal-card").forEach((card) => {
      card.classList.remove("reveal-pop");
      void card.offsetWidth;
      card.classList.add("reveal-pop");
    });
  }
  if (revealStep === 2 && turingChartInstance) {
    requestAnimationFrame(() => {
      turingChartInstance.resize();
      turingChartInstance.update("none");
    });
  }
  announceRevealStep();
}

els.revealPrevBtn?.addEventListener("click", () => showRevealStep(revealStep - 1));
els.revealNextBtn?.addEventListener("click", () => showRevealStep(revealStep + 1));
window.addEventListener("keydown", (e) => {
  if (state?.phase !== "ANALYSIS_REVEAL" || e.target.closest?.("input, textarea, select")) return;
  if (["ArrowRight", "PageDown", " "].includes(e.key)) {
    e.preventDefault();
    showRevealStep(revealStep + 1);
  } else if (["ArrowLeft", "PageUp"].includes(e.key)) {
    e.preventDefault();
    showRevealStep(revealStep - 1);
  }
});
if (revealChannel) {
  revealChannel.onmessage = (e) => {
    if (state?.phase !== "ANALYSIS_REVEAL") return;
    if (e.data?.type === "go") showRevealStep(revealStep + (e.data.delta || 0));
    else if (e.data?.type === "ask") announceRevealStep();
  };
}

let state = null;
const stage3d = {
  frame: document.getElementById("stage3dFrame"),
  wrap: document.getElementById("stage3dWrap"),
  revealSlot: document.getElementById("revealStageSlot"),
  seats: 0,
  ready: false,
};

if (use2dStage) {
  stage3d.wrap?.classList.add("hidden");
  document.getElementById("players2dCol")?.classList.remove("hidden");
  document.getElementById("speechCol")?.classList.replace("lg:col-span-4", "lg:col-span-8");
}

// 揭曉時把 3D 圓桌搬進揭曉頁第 1 步（勝方戴皇冠），其他階段放回遊戲區。
// iframe 換位置會自己重新載入，載好後會再送一次 spy-stage-ready。
function placeStage3d() {
  if (use2dStage || !stage3d.wrap || !stage3d.revealSlot) return;
  const inReveal = state.phase === "ANALYSIS_REVEAL";
  const home = inReveal ? stage3d.revealSlot : els.gameSection;
  if (stage3d.wrap.parentElement === home) return;
  home.prepend(stage3d.wrap);
  stage3d.ready = false;
  stage3d.wrap.classList.toggle("h-[75vh]", !inReveal);
  stage3d.wrap.classList.toggle("h-[52vh]", inReveal);
  els.revealHeaderCard?.classList.toggle("p-10", !inReveal);
  els.revealHeaderCard?.classList.toggle("p-6", inReveal);
}

// 3D 圓桌在 iframe 裡，只負責畫面：這裡把 FULL_STATE_SYNC 的公開狀態轉送過去。
function syncStage3d() {
  if (use2dStage || !state || !stage3d.frame) return;
  placeStage3d();
  const n = state.config_public?.total_players || state.players.length || 6;
  // 每個座位的角色由伺服器在開局時分配；角色換了就要重新載入舞台的模型
  const avatars = [...state.players]
    .sort((a, b) => (a.seat_index ?? 0) - (b.seat_index ?? 0))
    .map((p) => p.avatar || "");
  const avatarKey = avatars.some(Boolean) ? avatars.join(",") : "";
  if (n !== stage3d.seats || avatarKey !== stage3d.avatarKey) {
    stage3d.seats = n;
    stage3d.avatarKey = avatarKey;
    stage3d.ready = false;
    stage3d.frame.src = `/static/stage3d/stage.html?embed=1&n=${n}${avatarKey ? `&a=${avatarKey}` : ""}${stageQuality}`;
    return;
  }
  if (stage3d.ready) {
    stage3d.frame.contentWindow.postMessage({ type: "spy-state", state }, window.location.origin);
  }
}

window.addEventListener("message", (e) => {
  if (e.origin !== window.location.origin || e.source !== stage3d.frame?.contentWindow) return;
  if (e.data?.type === "spy-stage-ready") {
    stage3d.ready = true;
    syncStage3d();
  }
});
let selectedAiTabId = null;
let selectedTuringScope = "all";
let selectedLiePlayerId = null;
let lastRenderedRevealKey = null;
let turingChartInstance = null;
let turnStartedAt = Date.now();
let lastSpeakerId = null;
let typingClearTimer = null;
let typingBannerMode = "none"; // "none" | "typing" | "buffering"
let lastTypingEventAt = 0;

function resetTypingBanner() {
  clearTimeout(typingClearTimer);
  typingClearTimer = null;
  typingBannerMode = "none";
  lastTypingEventAt = 0;
  els.typingBanner.classList.add("hidden");
}

async function fetchQr() {
  try {
    const resp = await fetch(`/api/rooms/${roomCode}/qr`);
    if (!resp.ok) return;
    const qr = await resp.json();
    els.qrImg.src = qr.qr_base64;
    els.joinUrlText.textContent = qr.join_url;
  } catch {
    // ignore
  }
}

function findName(pid) {
  const p = state?.players?.find((x) => x.id === pid);
  return p ? p.nickname : pid;
}

const STRATEGY_LABELS = {
  active_deception: "積極說謊偽裝",
  safe_overlap: "安全共同特徵",
  honest_specific: "誠實具體描述",
};

function renderAiThinkingPanel(rev) {
  const aiPlayers = rev.players.filter((p) => p.is_ai);
  if (aiPlayers.length && !aiPlayers.some((p) => p.id === selectedAiTabId)) {
    selectedAiTabId = aiPlayers[0].id;
  }

  els.aiTabs.innerHTML = aiPlayers
    .map(
      (p) => `
      <button type="button" data-ai-tab="${escapeHtml(p.id)}" class="ai-tab-btn inline-flex items-center gap-2 px-4 py-2 rounded-xl text-base font-black transition ${p.id === selectedAiTabId ? "bg-sky-500 text-slate-950" : "bg-slate-800 text-slate-300 hover:bg-slate-700"}">
        ${avatarHtml(state, p.id, "w-7 h-7")}${escapeHtml(p.nickname)}（${p.role === "undercover" ? "臥底" : "平民"}）
      </button>`
    )
    .join("");

  els.aiTabs.querySelectorAll(".ai-tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      selectedAiTabId = btn.dataset.aiTab;
      renderAiThinkingPanel(rev);
    });
  });

  const activeTraces = (rev.ai_traces || []).filter((t) => t.player_id === selectedAiTabId);
  if (!activeTraces.length) {
    els.aiThinkingTimeline.innerHTML = `<div class="text-slate-500 text-center py-8">此 AI 尚無思考鏈紀錄</div>`;
  } else {
    els.aiThinkingTimeline.innerHTML = activeTraces
      .map((t) => {
        const isDeceptive = t.decision.strategy === "active_deception";
        const strategyLabel = STRATEGY_LABELS[t.decision.strategy] || t.decision.strategy;
        const pkTag = t.is_tie_break ? " · PK" : "";
        return `
          <div class="rounded-3xl p-5 border-2 ${isDeceptive ? "bg-sky-500/10 border-sky-400" : "bg-slate-900 border-slate-800"} space-y-3">
            <div class="flex flex-wrap items-center justify-between gap-2 text-base">
              <span class="font-black ${isDeceptive ? "text-sky-300" : "text-slate-300"}">第 ${t.round_num} 輪${pkTag} · ${escapeHtml(strategyLabel)}</span>
              <span class="text-slate-400">懷疑自己是臥底 <strong class="text-white">${Math.round(t.decision.self_suspicion_score * 100)}%</strong></span>
            </div>
            <div class="text-xl text-slate-200 leading-relaxed">${escapeHtml(t.decision.thinking_summary)}</div>
            <div class="text-xl font-black text-white">說出口：「${escapeHtml(t.final_speech)}」</div>
          </div>`;
      })
      .join("");
  }
}

// 猜 AI 排行榜（場上真人和觀眾一起排）
function renderGuessLeaderboard(rev) {
  const el = document.getElementById("guessLeaderboard");
  if (!el) return;
  const board = rev.turing_stats?.leaderboard || [];
  if (!board.length) {
    el.innerHTML = `<li class="text-slate-500 text-base">這一局沒有人參加猜 AI。</li>`;
    return;
  }
  const medal = { 1: "🥇", 2: "🥈", 3: "🥉" };
  el.innerHTML = board
    .slice(0, 10)
    .map((r) => {
      const notes = [];
      if (r.final_voted) notes.push(r.perfect ? "最終全中" : `最終猜中 ${r.final_correct} 位`);
      else notes.push("沒有投最終票");
      if (r.round_points) notes.push(`每輪直覺 +${r.round_points}`);
      if (r.first_hit_round != null) notes.push(`第 ${r.first_hit_round} 輪就標中`);
      return `<li class="flex items-center gap-3 rounded-2xl px-3 py-2 border ${r.rank === 1 ? "bg-amber-500/15 border-amber-400/60" : "bg-slate-950/60 border-slate-800"}">
        <span class="w-9 text-center text-2xl font-black text-slate-300">${medal[r.rank] || r.rank}</span>
        <span class="flex-1 min-w-0">
          <span class="block text-lg font-black text-white truncate">${escapeHtml(r.guesser_nickname)}
            <span class="text-xs font-bold text-slate-400">${r.guesser_type === "spectator" ? "觀眾" : "場上玩家"}</span></span>
          <span class="block text-sm text-slate-400 truncate">${notes.join("・")}</span>
        </span>
        <span class="text-2xl font-black font-mono text-amber-300">${r.score}</span>
      </li>`;
    })
    .join("");
}

function renderTuringChartPanel(rev) {
  renderGuessLeaderboard(rev);
  const stats = rev.turing_stats || {
    total_voters: 0,
    perfect_match_rate: 0,
    player_suspicion_rates: [],
    players_only: { total_voters: 0, perfect_match_rate: 0, player_suspicion_rates: [] },
    spectators_only: { total_voters: 0, perfect_match_rate: 0, player_suspicion_rates: [] },
  };
  const pOnly = stats.players_only || { total_voters: 0, perfect_match_rate: 0, player_suspicion_rates: [] };
  const sOnly = stats.spectators_only || { total_voters: 0, perfect_match_rate: 0, player_suspicion_rates: [] };

  els.turingRateBadge.textContent =
    `${stats.total_voters} 人投票，全部猜對的比例 ${stats.perfect_match_rate}%（場上玩家 ${pOnly.perfect_match_rate}%、觀眾 ${sOnly.perfect_match_rate}%）`;

  document.querySelectorAll(".turing-scope-btn").forEach((btn) => {
    const active = btn.dataset.turingScope === selectedTuringScope;
    btn.className = active
      ? "turing-scope-btn px-3 py-1.5 rounded-lg bg-sky-500 text-slate-950"
      : "turing-scope-btn px-3 py-1.5 rounded-lg bg-slate-800 text-slate-300 hover:bg-slate-700";
    btn.onclick = () => {
      selectedTuringScope = btn.dataset.turingScope;
      renderTuringChartPanel(rev);
    };
  });

  const activeGroup =
    selectedTuringScope === "players"
      ? pOnly
      : selectedTuringScope === "spectators"
        ? sOnly
        : stats;
  const rates = activeGroup.player_suspicion_rates || [];
  if (typeof window.Chart !== "undefined" && rates.length) {
    requestAnimationFrame(() => {
      const canvas = document.getElementById("turingChart");
      if (!canvas) return;
      const ctx = canvas.getContext("2d");
      if (turingChartInstance) turingChartInstance.destroy();
      turingChartInstance = new window.Chart(ctx, {
        type: "bar",
        data: {
          labels: rates.map((r) => `${r.nickname}${r.is_ai ? " (AI)" : ""}`),
          datasets: [
            {
              label: "被懷疑是 AI 比例 (%)",
              data: rates.map((r) => r.rate),
              backgroundColor: rates.map((r) => (r.is_ai ? "#ff7a4d" : isDay ? "#cdbfa9" : "#565064")),
              borderRadius: 8,
            },
          ],
        },
        options: {
          indexAxis: "y",
          responsive: true,
          maintainAspectRatio: false,
          animation: false,
          plugins: {
            legend: { display: false },
          },
          scales: {
            x: {
              min: 0,
              max: 100,
              ticks: { color: isDay ? "#5c5f73" : "#bdb6c9", font: { size: 14 }, callback: (v) => `${v}%` },
              grid: { color: isDay ? "rgba(43,45,66,0.08)" : "rgba(189,182,201,0.15)" },
            },
            y: {
              ticks: { color: isDay ? "#2b2d42" : "#f5f1ea", font: { size: 18, weight: "bold" } },
              grid: { display: false },
            },
          },
        },
      });
    });
  }
}

window.addEventListener("resize", () => {
  if (turingChartInstance) {
    turingChartInstance.resize();
    turingChartInstance.update("none");
  }
});

function formatScore(val) {
  const num = Math.round(Number(val) * 10) / 10;
  return Object.is(num, -0) ? "0" : String(num);
}

function renderLieDetail(rev, pid) {
  selectedLiePlayerId = pid;
  els.lieLightsRow.querySelectorAll(".lie-light-btn").forEach((btn) => {
    const active = btn.dataset.liePid === pid;
    btn.className = active
      ? "lie-light-btn flex flex-col items-center gap-2 p-3 rounded-2xl bg-sky-500/10 border-2 border-sky-400 transition"
      : "lie-light-btn flex flex-col items-center gap-2 p-3 rounded-2xl bg-slate-900 hover:bg-slate-800 border-2 border-slate-800 transition";
  });

  const allScores = rev.lie_scores || [];
  const allSpeeches = rev.speeches || state?.speeches || [];
  const p = rev.players.find((x) => x.id === pid);
  const pScores = allScores.filter((s) => s.player_id === pid);
  if (!pScores.length) {
    els.lieDetailBox.innerHTML = `<strong class="text-white">${escapeHtml(p?.nickname)}</strong> 本局尚無說謊探測器評分紀錄。`;
    return;
  }

  const groups = new Map();
  for (const s of pScores) {
    const key = s.speech_id != null ? `sp_${s.speech_id}` : `rd_${s.round_num}`;
    if (!groups.has(key)) {
      groups.set(key, {
        speech_id: s.speech_id,
        round_num: s.round_num,
        speech_only: null,
        cot_audit: null,
        others: [],
      });
    }
    const g = groups.get(key);
    if (s.mode === "speech_only") g.speech_only = s;
    else if (s.mode === "cot_audit") g.cot_audit = s;
    else g.others.push(s);
  }

  const renderScoreCard = (s, label, accentCls) => `
    <div class="rounded-xl bg-slate-950/60 border border-slate-800 p-3 space-y-1 text-sm">
      <div class="flex items-center justify-between gap-2">
        <span class="font-bold ${accentCls}">${label}</span>
        <strong class="text-white">${formatScore(s.score)} 分</strong>
      </div>
      <div class="text-xs text-slate-400">
        矛盾 ${formatScore(s.contradiction_score)} / 漂移 ${formatScore(s.drift_score)}${s.cot_gap_score !== null && s.cot_gap_score !== undefined ? ` / 表裡落差 ${formatScore(s.cot_gap_score)}` : ""}
      </div>
      <div class="text-slate-300 leading-relaxed">${escapeHtml(s.explanation)}</div>
    </div>`;

  const groupCards = Array.from(groups.values())
    .map((g) => {
      const sp =
        (g.speech_id != null ? allSpeeches.find((x) => x.id === g.speech_id) : null) ||
        allSpeeches.find((x) => x.player_id === pid && x.round_num === g.round_num);
      const pkTag = sp?.is_tie_break ? " · PK" : "";
      const snippetHtml = sp?.content
        ? `<div class="text-base text-white font-bold truncate">「${escapeHtml(sp.content)}」</div>`
        : "";

      if (p?.is_ai && g.speech_only && g.cot_audit) {
        const rawDelta = Math.round((Number(g.cot_audit.score) - Number(g.speech_only.score)) * 10) / 10;
        const cleanDelta = Object.is(rawDelta, -0) ? 0 : rawDelta;
        const deltaText = cleanDelta >= 0 ? `+${cleanDelta}` : `${cleanDelta}`;
        return `
          <div class="rounded-2xl bg-slate-950/40 border border-slate-800 p-3.5 space-y-2">
            <div class="flex flex-wrap items-center justify-between gap-2 text-sm">
              <span class="font-black text-slate-300">第 ${g.round_num} 輪${pkTag}</span>
              <span class="text-slate-400">讀了想法之後 ${deltaText} 分</span>
            </div>
            ${snippetHtml}
            <div class="grid grid-cols-1 md:grid-cols-2 gap-2">
              ${renderScoreCard(g.speech_only, "評審 A（看詞）", "text-slate-300")}
              ${renderScoreCard(g.cot_audit, "評審 B（讀想法）", "text-sky-300")}
            </div>
          </div>`;
      }

      const items = [g.speech_only, g.cot_audit, ...g.others].filter(Boolean);
      return `
        <div class="rounded-2xl bg-slate-950/40 border border-slate-800 p-3.5 space-y-2">
          <div class="font-black text-sm text-slate-300">第 ${g.round_num} 輪${pkTag}</div>
          ${snippetHtml}
          <div class="space-y-1.5">
            ${items
              .map((s) =>
                renderScoreCard(
                  s,
                  s.mode === "cot_audit" ? "評審 B（讀想法）" : "評審 A（看詞）",
                  s.mode === "cot_audit" ? "text-sky-300" : "text-slate-300"
                )
              )
              .join("")}
          </div>
        </div>`;
    })
    .join("");

  els.lieDetailBox.innerHTML = `
    <div class="flex items-center gap-2 font-black text-xl text-white mb-3">${avatarHtml(state, p?.id, "w-8 h-8")}${escapeHtml(p?.nickname)}<span class="text-base font-bold text-slate-400">${p?.is_ai ? "AI：評審 A 和評審 B 都有打分數" : "真人：只有評審 A"}</span></div>
    <div class="grid grid-cols-1 xl:grid-cols-2 gap-3 max-h-[46vh] overflow-y-auto pr-1">${groupCards}</div>
  `;
}

function renderLieLightsRow(rev) {
  const allScores = rev.lie_scores || [];
  els.lieLightsRow.innerHTML = rev.players
    .map((p) => {
      const pScores = allScores.filter((s) => s.player_id === p.id);
      const preferred = p.is_ai
        ? pScores.filter((s) => s.mode === "cot_audit")
        : pScores.filter((s) => s.mode === "speech_only");
      const pool = preferred.length ? preferred : pScores;
      const peak = pool.reduce((best, cur) => (!best || cur.score > best.score ? cur : best), null);
      const level = peak ? peak.level : "LOW";
      const label = level === "HIGH" ? "高" : level === "MEDIUM" ? "中" : "低";
      const lightCls =
        level === "HIGH"
          ? "lie-light-high"
          : level === "MEDIUM"
            ? "lie-light-medium"
            : "lie-light-low";
      return `
        <button type="button" data-lie-pid="${escapeHtml(p.id)}" class="lie-light-btn flex flex-col items-center gap-2 p-3 rounded-2xl bg-slate-900 hover:bg-slate-800 border-2 border-slate-800 transition">
          <div class="w-14 h-14 rounded-full ${lightCls} flex items-center justify-center font-black text-slate-950 text-lg">
            ${label}
          </div>
          <div class="text-base font-bold text-white truncate max-w-full">${escapeHtml(p.nickname)}</div>
          <div class="text-sm text-slate-400">${peak ? `${formatScore(peak.score)} 分` : "無紀錄"}</div>
        </button>`;
    })
    .join("");

  els.lieLightsRow.querySelectorAll(".lie-light-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      renderLieDetail(rev, btn.dataset.liePid);
    });
  });

  if (!rev.players.some((p) => p.id === selectedLiePlayerId)) {
    const defaultPlayer = rev.players.find((p) => p.is_ai) || rev.players[0];
    selectedLiePlayerId = defaultPlayer ? defaultPlayer.id : null;
  }
  if (selectedLiePlayerId) {
    renderLieDetail(rev, selectedLiePlayerId);
  }
}

function renderReveal(rev) {
  const revealKey = `${rev.archive_id || ""}|${(rev.ai_traces || []).length}|${(rev.lie_scores || []).length}|${rev.turing_stats?.total_voters || 0}|${rev.winner || ""}|${rev.post_game_summary ? 1 : 0}`;
  if (revealKey === lastRenderedRevealKey) return;
  lastRenderedRevealKey = revealKey;

  const winnerText = winnerLabel(rev.winner);
  const winReasonHtml = rev.win_reason
    ? `<div class="text-xl text-slate-300">${escapeHtml(rev.win_reason)}</div>`
    : "";
  const wordsHtml = rev.word_pair
    ? `<div class="flex flex-wrap justify-center gap-4">
         <div class="rounded-2xl bg-slate-950/50 border border-slate-800 px-8 py-4"><div class="text-lg text-slate-400">平民詞</div><div class="text-5xl font-black text-white mt-1">${escapeHtml(rev.word_pair.civilian)}</div></div>
         <div class="rounded-2xl bg-sky-500/10 border-2 border-sky-400 px-8 py-4"><div class="text-lg text-sky-300">臥底詞</div><div class="text-5xl font-black text-white mt-1">${escapeHtml(rev.word_pair.undercover)}</div></div>
       </div>`
    : "";
  const mvp = rev.post_game_summary?.mvp_nickname
    ? `<div class="text-lg text-slate-300 mt-1">MVP：<strong class="text-white">${escapeHtml(rev.post_game_summary.mvp_nickname)}</strong>${rev.post_game_summary.mvp_reason ? ` — ${escapeHtml(rev.post_game_summary.mvp_reason)}` : ""}</div>`
    : "";
  const summaryHtml = rev.post_game_summary
    ? `<div class="pt-5 border-t border-slate-800 text-lg text-slate-300 leading-relaxed max-w-3xl mx-auto">${escapeHtml(rev.post_game_summary.overview)}${mvp}</div>`
    : "";

  els.revealHeaderCard.innerHTML = `
    <div class="${rev.winner ? "text-6xl" : "text-4xl"} font-black ${rev.winner === "UNDERCOVER_WIN" ? "text-sky-500" : "text-white"}">${winnerText}</div>
    ${winReasonHtml}
    ${wordsHtml}
    ${summaryHtml}
  `;

  // 1. 身分翻牌列
  els.revealIdentityRow.innerHTML = rev.players
    .map((p, i) => {
      const cardCls = p.is_ai ? "bg-sky-500/10 border-sky-400" : "bg-slate-900 border-slate-800";
      return `
        <div class="reveal-card reveal-pop rounded-3xl border-2 ${cardCls} p-5 text-center space-y-3 opacity-0" style="animation-delay:${i * 0.35}s">
          <div class="flex justify-center">${avatarHtml(state, p.id, "w-20 h-20")}</div>
          <div class="text-2xl font-black text-white truncate">${escapeHtml(p.nickname)}</div>
          <div class="flex justify-center gap-1.5">
            <span class="px-3 py-0.5 rounded-full text-base font-black ${p.is_ai ? "bg-sky-500 text-slate-950" : "bg-slate-800 text-slate-300"}">${p.is_ai ? "AI" : "真人"}</span>
            <span class="px-3 py-0.5 rounded-full text-base font-bold ${p.role === "undercover" ? "border-2 border-sky-400 text-sky-300" : "border-2 border-slate-700 text-slate-400"}">${p.role === "undercover" ? "臥底" : "平民"}</span>
          </div>
          <div class="text-lg text-slate-300">${escapeHtml(p.word || "")}</div>
        </div>`;
    })
    .join("");

  // 2. AI 逐輪內心想法 Tabs
  renderAiThinkingPanel(rev);

  // 3. Chart.js 圖靈測試得票率圖表
  renderTuringChartPanel(rev);

  // 4. 說謊探測器燈號列與明細
  renderLieLightsRow(rev);
}

function render() {
  if (!state) return;
  els.spectatorBadge.textContent = `觀眾 ${state.spectator_count} 人`;
  els.phaseBadge.textContent =
    state.round_num > 0
      ? `第 ${state.round_num} 輪 · ${PHASE_LABELS[state.phase] || state.phase}`
      : PHASE_LABELS[state.phase] || state.phase;

  els.lobbySection.classList.toggle("hidden", state.phase !== "LOBBY");
  const inGame = ["ASSIGNING", "SPEAKING", "VOTING", "TIE_BREAKING", "ROUND_RESULT", "GUESS_WORD"].includes(state.phase);
  els.gameSection.classList.toggle("hidden", !inGame);
  els.guessAiSection.classList.toggle("hidden", state.phase !== "POST_GAME_GUESS_AI");
  els.revealSection.classList.toggle("hidden", state.phase !== "ANALYSIS_REVEAL");

  if (state.phase !== "ANALYSIS_REVEAL") {
    lastRenderedRevealKey = null;
    selectedLiePlayerId = null;
    revealStep = 0;
  }

  if (state.phase === "LOBBY") {
    if (state.lobby_anonymized) {
      const maxHumans = state.config_public.max_human_slots ?? state.config_public.total_players;
      const aiSeats = Math.max(0, state.config_public.total_players - maxHumans);
      els.lobbyCount.textContent = `真人 ${state.players.length} / ${maxHumans}` + (aiSeats ? `・開局時加入 ${aiSeats} 位 AI` : "");
      if (!state.players.length) {
        els.lobbyPlayersGrid.innerHTML = `
          <div class="col-span-full rounded-3xl bg-slate-900/70 border border-dashed border-slate-700 p-10 text-center space-y-2">
            <div class="text-2xl font-black text-sky-300">掃描左側 QR Code 加入戰局！</div>
            <div class="text-base text-slate-400">參戰者報名完成後，開局將隨機混入 AI 並揭曉全員名單</div>
          </div>`;
      } else {
        els.lobbyPlayersGrid.innerHTML = state.players
          .map(
            (p, idx) => `
            <div class="rounded-3xl bg-slate-900 border border-slate-800 p-5 flex items-center gap-4">
              <div class="w-14 h-14 rounded-2xl bg-sky-500/20 text-sky-200 font-black text-2xl flex items-center justify-center shrink-0">
                #${idx + 1}
              </div>
              <div class="min-w-0">
                <div class="text-xl font-black text-white truncate">${escapeHtml(p.nickname)}</div>
                <div class="text-sm text-slate-400">開局後洗牌揭曉暱稱</div>
              </div>
            </div>`
          )
          .join("");
      }
    } else {
      els.lobbyCount.textContent = `${state.players.length} / ${state.config_public.total_players} 人`;
      els.lobbyPlayersGrid.innerHTML = state.players
        .map(
          (p) => `
          <div class="rounded-3xl bg-slate-900 border border-slate-800 p-5 flex items-center gap-4">
            <div class="w-14 h-14 rounded-2xl bg-sky-500/20 text-sky-200 font-black text-2xl flex items-center justify-center">
              ${escapeHtml(p.nickname.slice(0, 1))}
            </div>
            <div class="min-w-0">
              <div class="text-xl font-black text-white truncate">${escapeHtml(p.nickname)}</div>
              <div class="text-sm ${p.connected ? "text-emerald-400" : "text-slate-500"}">${p.connected ? "已就緒" : "離線"}</div>
            </div>
          </div>`
        )
        .join("");
    }
  }

  if (inGame) {
    if (state.phase === "SPEAKING" || state.phase === "TIE_BREAKING") {
      els.gameStatusTitle.textContent = state.phase === "TIE_BREAKING" ? "平票 PK 辯解！" : "輪流描述詞彙";
      els.gameStatusSub.textContent = `目前輪到：${findName(state.current_speaker_id)}`;
    } else if (state.phase === "VOTING") {
      const voted = state.players.filter((p) => p.is_alive && p.has_voted).length;
      const alive = state.players.filter((p) => p.is_alive).length;
      els.gameStatusTitle.textContent = state.is_tie_break_vote ? "平票重投進行中" : "全員投票抓臥底";
      els.gameStatusSub.textContent = `投票進度：${voted} / ${alive} 人已完成`;
    } else if (state.phase === "GUESS_WORD") {
      els.gameStatusTitle.textContent = "最後翻盤機會！";
      els.gameStatusSub.textContent = `${findName(state.guessing_player_id)} 正在猜測平民詞彙...`;
    } else {
      els.gameStatusTitle.textContent = PHASE_LABELS[state.phase] || state.phase;
      els.gameStatusSub.textContent = "";
    }

    els.gamePlayersList.innerHTML = state.players
      .map((p) => {
        const isCurrent = p.id === state.current_speaker_id;
        return `
          <div class="rounded-2xl px-4 py-3 border flex items-center justify-between ${!p.is_alive ? "bg-slate-900/40 border-slate-800/60 opacity-45" : isCurrent ? "bg-sky-500/15 border-sky-400 speaker-highlight" : "bg-slate-900 border-slate-800"}">
            <div class="text-xl font-black ${!p.is_alive ? "line-through text-slate-500" : "text-white"}">${escapeHtml(p.nickname)}</div>
            <div class="text-sm font-bold ${isCurrent ? "text-sky-300" : "text-slate-400"}">
              ${!p.is_alive ? "已出局" : isCurrent ? "發言中..." : state.phase === "VOTING" && p.has_voted ? "已投票 ✓" : "存活"}
            </div>
          </div>`;
      })
      .join("");

    els.speechStream.innerHTML = state.speeches.length
      ? state.speeches
          .map(
            (sp) => `
          <div class="rounded-2xl p-4 bg-slate-950 border border-slate-800">
            <div class="text-sm font-bold text-sky-400 mb-1 flex items-center gap-2">${avatarHtml(state, sp.player_id, "w-7 h-7")}第 ${sp.round_num} 輪 · ${escapeHtml(sp.nickname)}${sp.is_tie_break ? " (PK)" : ""}</div>
            <div class="text-2xl font-bold text-white leading-snug">${escapeHtml(sp.content)}</div>
          </div>`
          )
          .join("")
      : `<div class="text-center text-xl text-slate-500 py-16">等待第一位玩家發言...</div>`;
    els.speechStream.scrollTop = els.speechStream.scrollHeight;

    if (state.phase === "ROUND_RESULT" && state.last_round_result) {
      const rr = state.last_round_result;
      els.roundResultBanner.classList.remove("hidden");
      const votersByTarget = rr.voters_by_target || {};
      const voteCounts = rr.vote_counts || {};
      const voteEntries = Object.entries(votersByTarget)
        .filter(([, voters]) => Array.isArray(voters) && voters.length > 0)
        .sort((a, b) => (voteCounts[b[0]] ?? b[1].length) - (voteCounts[a[0]] ?? a[1].length));
      const voteBadgesHtml = voteEntries.length
        ? `<div class="flex flex-wrap justify-center gap-2.5 pt-3">
            ${voteEntries
              .map(([targetId, voters]) => {
                const count = voteCounts[targetId] ?? voters.length;
                const voterNames = voters.map((vid) => findName(vid)).join("、");
                return `<div class="px-4 py-1.5 rounded-2xl bg-slate-950/75 border border-slate-700/80 text-base text-slate-200">
                  <span class="font-black text-white">${escapeHtml(findName(targetId))}</span>
                  <span class="text-amber-300 font-black ml-1">${count} 票</span>
                  <span class="text-slate-400 text-sm ml-1.5">← ${escapeHtml(voterNames)}</span>
                </div>`;
              })
              .join("")}
          </div>`
        : "";
      els.roundResultBanner.innerHTML = rr.eliminated_player_id
        ? `<div class="text-3xl font-black text-white">${escapeHtml(rr.eliminated_nickname)} 出局！</div>
           <div class="text-xl font-bold ${rr.eliminated_is_undercover ? "text-rose-300" : "text-sky-300"}">${rr.eliminated_is_undercover ? "他是臥底！" : "他不是臥底（是平民）"}</div>
           ${voteBadgesHtml}`
        : `<div class="text-2xl font-black text-amber-300">${escapeHtml(rr.no_elimination_reason || "本輪無人出局")}</div>
           ${voteBadgesHtml}`;
    } else {
      els.roundResultBanner.classList.add("hidden");
    }
  }

  if (state.current_speaker_id !== lastSpeakerId) {
    lastSpeakerId = state.current_speaker_id;
    turnStartedAt = Date.now();
    resetTypingBanner();
  } else if (
    state.phase !== "SPEAKING" &&
    state.phase !== "TIE_BREAKING" &&
    typingBannerMode !== "none"
  ) {
    resetTypingBanner();
  }

  if (state.phase === "POST_GAME_GUESS_AI") {
    const winLabel = state.winner ? `本局勝負：${winnerLabel(state.winner)}` : winnerLabel(state.winner);
    els.guessAiWinnerBadge.textContent = state.win_reason
      ? `${winLabel}（${state.win_reason}）`
      : winLabel;
    els.guessAiVoteCounter.textContent = `${state.final_ai_guess_count} 人已送出`;
    if (els.guessAiSplitCounter) {
      els.guessAiSplitCounter.textContent = `場上真人玩家 ${state.final_player_ai_guess_count || 0} / ${state.human_player_count || 0} 人 ｜ 場外觀眾 ${state.final_spectator_ai_guess_count || 0} 人`;
    }
  }

  if (state.phase === "ANALYSIS_REVEAL" && state.reveal) {
    const firstTime = lastRenderedRevealKey === null;
    renderReveal(state.reveal);
    if (firstTime) showRevealStep(revealStep);
  }
  syncStage3d();
}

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
    }
  }

  // 發言超過 5 秒尚未送出時，顯示類影片串流緩衝提示（對真人與 AI 一視同仁，不暴露身分）
  if (
    state &&
    (state.phase === "SPEAKING" || state.phase === "TIE_BREAKING") &&
    state.current_speaker_id
  ) {
    const now = Date.now();
    if (
      now - turnStartedAt > 5000 &&
      now - lastTypingEventAt > 4000 &&
      typingBannerMode !== "buffering"
    ) {
      typingBannerMode = "buffering";
      els.typingBanner.classList.remove("hidden");
      els.typingText.innerHTML = `<span class="stream-spinner mr-2 align-middle"></span>${escapeHtml(findName(state.current_speaker_id))} 訊號同步／思考緩衝中`;
    }
  } else if (typingBannerMode === "buffering") {
    resetTypingBanner();
  }
}, 500);

const wsClient = new GameWSClient({
  roomCode,
  token: projectorToken,
  clientType: "projector",
  onStatusChange(status, reason) {
    // 房間不存在或驗證失敗時不會再重連，要讓主持人知道投影幕停住了
    if (status === "rejected") els.phaseBadge.textContent = reason || "無法連入房間";
  },
  onEvent(msg) {
    if (msg.type === "FULL_STATE_SYNC") {
      state = msg.payload;
      render();
    } else if (msg.type === "QR_UPDATED") {
      els.qrImg.src = msg.payload.qr_base64;
      els.joinUrlText.textContent = msg.payload.join_url;
    } else if (msg.type === "PLAYER_TYPING") {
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
    } else if (msg.type === "REVEAL_DATA") {
      if (state) {
        state.phase = "ANALYSIS_REVEAL";
        state.reveal = msg.payload;
        render();
      }
    }
  },
});

fetchQr();
wsClient.connect();
