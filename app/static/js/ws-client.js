// 共用 WebSocket 封裝（指數退避自動重連 + localStorage session 管理 + 安全工具）

const SESSION_KEY_PREFIX = "undercover_session_";

export function saveSession(roomCode, data) {
  const code = String(roomCode).toUpperCase();
  const role = data?.role || "default";
  const payload = { ...data, room_code: code, saved_at: Date.now() };
  localStorage.setItem(`${SESSION_KEY_PREFIX}${code}_${role}`, JSON.stringify(payload));
  localStorage.setItem(`${SESSION_KEY_PREFIX}${code}`, JSON.stringify(payload));
  localStorage.setItem("undercover_last_session", JSON.stringify(payload));
}

export function loadSession(roomCode, preferredRole = null) {
  const code = String(roomCode).toUpperCase();
  try {
    if (preferredRole) {
      const scoped = localStorage.getItem(`${SESSION_KEY_PREFIX}${code}_${preferredRole}`);
      if (scoped) return JSON.parse(scoped);
    }
    const raw = localStorage.getItem(`${SESSION_KEY_PREFIX}${code}`);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

export function loadLastSession() {
  try {
    const raw = localStorage.getItem("undercover_last_session");
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

export function clearSession(roomCode) {
  const code = String(roomCode).toUpperCase();
  localStorage.removeItem(`${SESSION_KEY_PREFIX}${code}`);
  const last = loadLastSession();
  if (last && last.room_code === code) {
    localStorage.removeItem("undercover_last_session");
  }
}

export function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

export function normalizeWord(text) {
  return String(text ?? "")
    .replace(/[\s\u3000`~!@#$%^&*()\-_=+\[\]{}\\|;:'",.<>/?，。！？、；：「」『』（）【】《》—…～·]+/g, "")
    .toLowerCase();
}

/** 勝負文字。主持人強制結束時 winner 是空的，不能當成臥底獲勝。 */
export function winnerLabel(winner, short = false) {
  if (winner === "CIVILIAN_WIN") return short ? "平民獲勝" : "平民陣營獲勝！";
  if (winner === "UNDERCOVER_WIN") return short ? "臥底獲勝" : "臥底陣營獲勝！";
  return short ? "沒有分出勝負" : "本局提前結束，沒有分出勝負";
}

export function remainingSeconds(deadlineTs) {
  if (!deadlineTs) return null;
  return Math.max(0, Math.ceil(deadlineTs - Date.now() / 1000));
}

export const PHASE_LABELS = {
  LOBBY: "準備大廳",
  ASSIGNING: "發牌中",
  SPEAKING: "輪流發言",
  VOTING: "投票淘汰",
  TIE_BREAKING: "平票 PK 發言",
  ROUND_RESULT: "本輪結算",
  GUESS_WORD: "臥底猜詞翻盤",
  POST_GAME_GUESS_AI: "全班猜誰是 AI",
  ANALYSIS_REVEAL: "賽後揭曉復盤",
};

export class GameWSClient {
  constructor({ roomCode, token, clientType, onEvent, onStatusChange }) {
    this.roomCode = String(roomCode).toUpperCase();
    this.token = token;
    this.clientType = clientType;
    this.onEvent = onEvent;
    this.onStatusChange = onStatusChange || (() => {});
    this.ws = null;
    this.retryDelay = 1000;
    this.closedByUser = false;
    this.pingTimer = null;
  }

  connect() {
    this.closedByUser = false;
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const params = new URLSearchParams({
      token: this.token || "",
      client_type: this.clientType,
    });
    const url = `${proto}//${window.location.host}/ws/${this.roomCode}?${params.toString()}`;
    this.onStatusChange("connecting");

    const ws = new WebSocket(url);
    this.ws = ws;

    ws.onopen = () => {
      this.retryDelay = 1000;
      this.onStatusChange("connected");
      this._startPing();
    };

    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === "PONG") return;
        this.onEvent(msg);
      } catch (err) {
        console.error("WS parse error:", err);
      }
    };

    ws.onclose = (evt) => {
      this._stopPing();
      // 4003 (Unauthorized) 或 4004 (Room not found) 不再無限重連
      if (evt.code === 4000 || evt.code === 4003 || evt.code === 4004) {
        this.onStatusChange("rejected", evt.reason || `連線被拒 (${evt.code})`);
        return;
      }
      if (!this.closedByUser) {
        this.onStatusChange("reconnecting");
        setTimeout(() => this.connect(), this.retryDelay);
        this.retryDelay = Math.min(8000, this.retryDelay * 2);
      }
    };

    ws.onerror = () => {
      // onclose 會接手重連
    };
  }

  send(type, payload = {}) {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
      return false;
    }
    this.ws.send(JSON.stringify({ type, payload }));
    return true;
  }

  close() {
    this.closedByUser = true;
    this._stopPing();
    if (this.ws) this.ws.close();
  }

  _startPing() {
    this._stopPing();
    this.pingTimer = setInterval(() => {
      this.send("PING");
    }, 20000);
  }

  _stopPing() {
    if (this.pingTimer) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
  }
}
