// 全站配色：夜色（與 3D 圓桌一致）和米白（手機版預設）兩種，可以切換。
// 做法是覆寫 Tailwind 的色階，頁面上的 class 不用改：
//   夜色：slate = 夜色中性色、sky = 珊瑚橘、indigo = 綠絨。
//   米白：同一組顏色，但色階反轉（深的變淺、淺的變深），讓原本寫給深底的文字在淺底上也看得清楚。
//   兩種配色都只用一個強調色（珊瑚橘）：紫紅色（fuchsia、purple）一律換成珊瑚橘；
//   米白模式的 indigo 換成中性色。綠（成功）、紅（危險）、黃（倒數、提醒）保留原本的意思。
// 每個頁面用 <html data-theme-default="day|night"> 指定預設；使用者切換後記在 localStorage（每種頁面分開記）。
// 必須在 Tailwind 的 script 之後、頁面內容之前載入。
(function () {
  const NIGHT = {
    slate: ["#f7f4ee", "#f5f1ea", "#ddd6e2", "#bdb6c9", "#9b93a9", "#776f86", "#565064", "#3c3649", "#2a2535", "#1e1a28", "#15131d"],
    sky: ["#fff4ef", "#ffe3d7", "#ffc4ab", "#ffa47f", "#ff8c62", "#ff7a4d", "#e9602f", "#b8401a", "#8f3215", "#6b2711", "#3d1609"],
    indigo: ["#eaf7f3", "#cdeee4", "#9edccb", "#6cc6ae", "#44ad93", "#2f9479", "#237862", "#1e5f4f", "#1a4c40", "#163f36", "#0b2420"],
  };
  // Tailwind 預設色階（50…950），米白模式要反轉使用
  const DEFAULTS = {
    emerald: ["#ecfdf5", "#d1fae5", "#a7f3d0", "#6ee7b7", "#34d399", "#10b981", "#059669", "#047857", "#065f46", "#064e3b", "#022c22"],
    rose: ["#fff1f2", "#ffe4e6", "#fecdd3", "#fda4af", "#fb7185", "#f43f5e", "#e11d48", "#be123c", "#9f1239", "#881337", "#4c0519"],
    amber: ["#fffbeb", "#fef3c7", "#fde68a", "#fcd34d", "#fbbf24", "#f59e0b", "#d97706", "#b45309", "#92400e", "#78350f", "#451a03"],
    fuchsia: ["#fdf4ff", "#fae8ff", "#f5d0fe", "#f0abfc", "#e879f9", "#d946ef", "#c026d3", "#a21caf", "#86198f", "#701a75", "#4a044e"],
    purple: ["#faf5ff", "#f3e8ff", "#e9d5ff", "#d8b4fe", "#c084fc", "#a855f7", "#9333ea", "#7e22ce", "#6b21a8", "#581c87", "#3b0764"],
    teal: ["#f0fdfa", "#ccfbf1", "#99f6e4", "#5eead4", "#2dd4bf", "#14b8a6", "#0d9488", "#0f766e", "#115e59", "#134e4a", "#042f2e"],
    orange: ["#fff7ed", "#ffedd5", "#fed7aa", "#fdba74", "#fb923c", "#f97316", "#ea580c", "#c2410c", "#9a3412", "#7c2d12", "#431407"],
  };
  // 米白模式的中性色：底色米白、卡片近白、文字深藍灰（和原本手機設計相同）
  const DAY_SLATE = ["#1d1e2c", "#2b2d42", "#3a3c52", "#4b4e63", "#5c5f73", "#7d7f8f", "#a49c90", "#d8ccba", "#eadfce", "#fffaf3", "#fff4e6"];
  const STEPS = [50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950];
  const scale = (arr) => Object.fromEntries(STEPS.map((s, i) => [s, arr[i]]));
  const flip = (arr) => [...arr].reverse();

  const page = document.documentElement.dataset.page || "page";
  const key = "spy-theme:" + page;
  let theme = document.documentElement.dataset.themeDefault || "night";
  try {
    const saved = localStorage.getItem(key);
    if (saved === "day" || saved === "night") theme = saved;
  } catch (e) {
    /* 有些瀏覽器模式不能用 localStorage，就用預設 */
  }
  document.documentElement.dataset.theme = theme;

  const coralDay = scale(flip(NIGHT.sky));
  const coralNight = scale(NIGHT.sky);
  const colors =
    theme === "day"
      ? {
          ...Object.fromEntries(Object.entries(DEFAULTS).map(([k, v]) => [k, scale(flip(v))])),
          slate: scale(DAY_SLATE),
          sky: coralDay,
          indigo: scale(DAY_SLATE),
          fuchsia: coralDay,
          purple: coralDay,
        }
      : {
          slate: scale(NIGHT.slate),
          sky: coralNight,
          indigo: scale(NIGHT.indigo),
          fuchsia: coralNight,
          purple: coralNight,
        };

  window.tailwind = window.tailwind || {};
  tailwind.config = {
    theme: {
      extend: {
        fontFamily: { sans: ['"Noto Sans TC"', "system-ui", "-apple-system", "Segoe UI", "sans-serif"] },
        colors,
      },
    },
  };

  // 切換按鈕（重新載入頁面套用新色階；WebSocket 會自動重連回原座位）
  window.addEventListener("DOMContentLoaded", () => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.id = "themeToggle";
    btn.className = "theme-toggle";
    btn.setAttribute("aria-label", theme === "day" ? "切換成夜色" : "切換成米白");
    btn.title = btn.getAttribute("aria-label");
    btn.textContent = theme === "day" ? "☾" : "☀";
    btn.addEventListener("click", () => {
      try {
        localStorage.setItem(key, theme === "day" ? "night" : "day");
      } catch (e) {
        return;
      }
      window.location.reload();
    });
    // 頁面有預留位置（手機、觀眾頁的標題列）就放進去，避免蓋住底部的輸入框和按鈕
    const slot = document.querySelector("[data-theme-slot]");
    if (slot) {
      btn.classList.add("theme-toggle-inline");
      slot.appendChild(btn);
    } else {
      document.body.appendChild(btn);
    }
  });
})();
