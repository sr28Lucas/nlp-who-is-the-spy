// 全站配色：與 3D 圓桌一致（夜色底、珊瑚橘強調、綠絨點綴）。
// 做法是覆寫 Tailwind 的 slate / sky / indigo 色階，頁面上的 class 不用改。
// 必須在 Tailwind 的 script 之後載入。
window.tailwind = window.tailwind || {};
tailwind.config = {
  theme: {
    extend: {
      fontFamily: {
        sans: ['"Noto Sans TC"', "system-ui", "-apple-system", "Segoe UI", "sans-serif"],
      },
      colors: {
        // 夜色中性色（原本的冷灰藍 slate）
        slate: {
          50: "#f7f4ee", 100: "#f5f1ea", 200: "#ddd6e2", 300: "#bdb6c9", 400: "#9b93a9",
          500: "#776f86", 600: "#565064", 700: "#3c3649", 800: "#2a2535", 900: "#1e1a28", 950: "#15131d",
        },
        // 強調色：珊瑚橘（原本的 sky）
        sky: {
          50: "#fff4ef", 100: "#ffe3d7", 200: "#ffc4ab", 300: "#ffa47f", 400: "#ff8c62", 500: "#ff7a4d",
          600: "#e9602f", 700: "#b8401a", 800: "#8f3215", 900: "#6b2711", 950: "#3d1609",
        },
        // 次要色：綠絨（原本的 indigo）
        indigo: {
          50: "#eaf7f3", 100: "#cdeee4", 200: "#9edccb", 300: "#6cc6ae", 400: "#44ad93", 500: "#2f9479",
          600: "#237862", 700: "#1e5f4f", 800: "#1a4c40", 900: "#163f36", 950: "#0b2420",
        },
      },
    },
  },
};
