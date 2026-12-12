// 動物頭像：和 3D 圓桌用同一套對應。
// 座位 = 玩家 seat_index 的排名（伺服器從 1 開始編號），依序對應下面 6 種動物，超過 6 人就循環。
export const ANIMALS = ["pig", "panda", "frog", "fox", "chick", "elephant"];
export const ANIMAL_LABELS = { pig: "小豬", panda: "熊貓", frog: "青蛙", fox: "狐狸", chick: "小雞", elephant: "小象" };

export function animalOf(state, playerId) {
  const players = state?.players || [];
  // 伺服器有分配角色（或大廳裡本人選的角色）就用它，沒有才照座位順序
  const own = players.find((p) => p.id === playerId)?.avatar;
  if (ANIMALS.includes(own)) return own;
  if (!players.length || players.some((p) => p.seat_index == null)) return null;
  const order = [...players].sort((a, b) => a.seat_index - b.seat_index);
  const rank = order.findIndex((p) => p.id === playerId);
  return rank < 0 ? null : ANIMALS[rank % ANIMALS.length];
}

// 回傳 <img> 的 HTML；還沒分配座位（例如匿名大廳）時回傳空字串
export function avatarHtml(state, playerId, sizeClass = "w-5 h-5") {
  const animal = animalOf(state, playerId);
  if (!animal) return "";
  return `<img src="/static/stage3d/avatars/${animal}.png" alt="" class="${sizeClass} rounded-full bg-white/70 object-contain shrink-0" />`;
}
