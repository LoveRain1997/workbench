/* 分辨率档位（2026-11-28）：图片/视频各自的官方口径计算 + 友好标签。
 *
 * 视频口径 = vendor ResolutionSelector（1 MP = 1024²）：
 *   total = mp * 1024 * 1024; scale = sqrt(total / (w_ratio * h_ratio));
 *   width = round(w_ratio * scale / multiple) * multiple  （plan 内 multiple=32）
 * 图片口径 = h3_shared/profile.size_from_ratio（1 MP = 10^6，官方比例表缩放 + 32 对齐）。
 * 两者对同一 MP 数值输出略有差异——这是各自引擎的真实行为，如实分开计算。
 */

export const MP_OPTIONS = [0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.98, 1.0, 1.2, 1.5, 1.8, 2.0, 3.0, 4.0]
export const VIDEO_ASPECTS = ['1:1', '2:3', '3:2', '3:4', '4:3', '9:16', '16:9', '21:9']

const snap32 = v => Math.round(v / 32) * 32

function ratioPair(ratio) {
  const m = String(ratio || '').split(':').map(Number)
  if (m.length === 2 && m[0] > 0 && m[1] > 0) return m
  return [1, 1]
}

export function videoSize(ratio, mp) {
  const [a, b] = ratioPair(ratio)
  const scale = Math.sqrt((mp * 1024 * 1024) / (a * b))
  return [snap32(a * scale), snap32(b * scale)]
}

export function imgSize(ratio, mp) {
  const [a, b] = ratioPair(ratio)
  const scale = Math.sqrt((mp * 1_000_000) / (a * b))
  return [snap32(a * scale), snap32(b * scale)]
}

/* 档位友好标签："1.0 MP · 1376×768"（ratio 决定尺寸；mp 非法时只显示 MP） */
export function mpLabel(mp, ratio, kind = 'video') {
  const mpv = Number(mp)
  if (!mpv || mpv <= 0) return ''
  const [w, h] = (kind === 'image' ? imgSize : videoSize)(ratio, mpv)
  return `${mpv} MP · ${w}×${h}`
}
