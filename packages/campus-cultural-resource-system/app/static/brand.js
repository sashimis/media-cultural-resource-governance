'use strict';
const paths = {
  plus: 'M12 5v14M5 12h14',
  play: 'M8 5v14l11-7z',
  film: 'M3 5h18v14H3zM7 5v14M17 5v14M3 10h4m10 0h4M3 14h4m10 0h4',
  down: 'M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4',
  x: 'M5 5l14 14M5 19 19 5',
  replace: 'M4 11a8 8 0 1 1 2 7M4 4v7h7',
  folder: 'M3 6h6l2 2h10v11H3z',
  arrow: 'M4 12h16m-6-6 6 6-6 6',
  doc: 'M5 3h10l4 4v14H5zM9 11h6M9 15h6',
};
function ic(k) {
  return '<svg class="ico" aria-hidden="true" viewBox="0 0 24 24"><path d="' + (paths[k] || '') + '"/></svg>';
}
function btn(act, text, cls = '', id = '', extra = '') {
  return '<button type="button" data-act="' + act + '" data-id="' + html(id) + '" class="' + cls + '" ' + extra + '>' + text + '</button>';
}
function tag(label, c = '') {
  return '<span class="tag ' + c + '">' + html(label) + '</span>';
}
function art(n) {
  const palettes = [
    ['#0B1F46', '#16468C', '#D4B06A'],
    ['#0E2652', '#1F539E', '#DFC080'],
    ['#13223F', '#244A7C', '#C9A155'],
    ['#0B2149', '#194B8F', '#D4B06A'],
  ];
  const [bg, mid, acc] = palettes[Math.abs(n) % palettes.length];
  return (
    '<div class="art archArt">' +
    '<div class="archArtInner">' +
    '<div class="archArtLogos">' +
    '<img src="/static/univ_crest_white.svg" alt="">' +
    '<span class="archArtSep"></span>' +
    '<img src="/static/dept_emblem_white.svg" alt="">' +
    '</div>' +
    '<div class="archArtCopy">' +
    '<small>SCHOOL OF INTELLIGENT MEDIA ARTS · SIMA</small>' +
    '<b>智能影像与创意媒体学院<br>影像作品典藏库</b>' +
    '<span>创意驱动 · 科技赋能 · 叙事致远</span>' +
    '</div>' +
    '</div>' +
    '<svg viewBox="0 0 560 315" aria-hidden="true" preserveAspectRatio="xMidYMid slice">' +
    '<defs><linearGradient id="sg' + Math.abs(n) + '" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="' + bg + '"/><stop offset="100%" stop-color="' + mid + '"/></linearGradient></defs>' +
    '<rect width="560" height="315" fill="url(#sg' + Math.abs(n) + ')"/>' +
    '<g fill="none" stroke="' + acc + '" stroke-width="2" opacity=".75">' +
    '<path d="M24 54 V24 H54 M506 24 H536 V54 M536 261 V291 H506 M54 291 H24 V261"/>' +
    '<circle cx="432" cy="118" r="64" opacity=".28"/>' +
    '<circle cx="432" cy="118" r="42" opacity=".42"/>' +
    '</g>' +
    '<path d="M0 248 Q180 202 360 236 T560 212 V315 H0 Z" fill="#07142E" opacity=".45"/>' +
    '</svg></div>'
  );
}
