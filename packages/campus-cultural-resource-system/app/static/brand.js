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
    ['#183c39', '#45786f', '#f3ca8f'],
    ['#1d3549', '#52738c', '#e6cba6'],
    ['#2e2836', '#765e73', '#f0c9a8'],
    ['#1d3d33', '#4c7c66', '#e9da9e'],
  ];
  const [bg, mid, acc] = palettes[Math.abs(n) % palettes.length];
  return (
    '<div class="art"><svg viewBox="0 0 560 315" aria-hidden="true" preserveAspectRatio="xMidYMid slice">' +
    '<rect width="560" height="315" fill="' + bg + '"/>' +
    '<circle cx="430" cy="95" r="56" fill="' + acc + '" opacity=".85"/>' +
    '<path d="M0 215 Q160 155 320 205 T560 185 V315 H0 Z" fill="' + mid + '" opacity=".8"/>' +
    '<polygon points="255,125 325,160 255,195" fill="#fff" opacity=".88"/>' +
    '</svg></div>'
  );
}
