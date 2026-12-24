// H-283 UX-05: Risikoseite bei schmaler Inhaltsflaeche vollstaendig sichtbar.
//
// Fragebogen und Auswertung standen in einem zweispaltigen Raster (.g2,
// 1fr 1fr). Beide Spalten hatten eine grosse Mindestbreite (Kopfzeilen der
// Kennzahl-Kacheln, Knopfzeile "Profil ueberschreiben"); bei 1024 px lief die
// rechte Spalte aus der Inhaltsflaeche (main.content scrollt intern, die
// Dokumentbreite blieb 1024). Nur fuer die Risikoseite:
//
// * Fragebogen und Auswertung umbrechen: reicht die Inhaltsbreite nicht fuer
//   zwei Spalten von je mindestens 500 px, steht die Auswertung unter dem
//   Fragebogen; ein Sprunglink "Zur Auswertung" erscheint nur dann.
// * Kennzahl-Kacheln, Ergebnisfelder, Knopfzeile und Tabellenzellen brechen um;
//   lange Profilbezeichnungen brechen notfalls im Wort. Keine Schriftverkleinerung.
//
// Reine Darstellung: keine API-Aufrufe, keine Fachlogik, keine HTML-Einfuegestelle.
(function () {
  'use strict';
  if (typeof document === 'undefined' || typeof window === 'undefined') return;

  var MIN_COLUMN_PX = 500;
  var CSS = ''
    + '#page-rp .rp-split{display:flex;flex-wrap:wrap;gap:12px;align-items:flex-start}'
    + '#page-rp .rp-split>*{flex:1 1 ' + MIN_COLUMN_PX + 'px;min-width:0;max-width:100%}'
    + '#page-rp .rp-split table{max-width:100%}'
    + '#page-rp .rp-split th,#page-rp .rp-split td{overflow-wrap:anywhere}'
    + '#rp-evaluation-card .rdg{grid-template-columns:repeat(auto-fit,minmax(min(100%,190px),1fr))}'
    + '#rp-evaluation-card .rdim,#rp-evaluation-card .resbox{min-width:0}'
    + '#rp-evaluation-card .rdl,#rp-evaluation-card .rval,#rp-evaluation-card .res-p,#rp-evaluation-card .res-d,'
    + '#rp-evaluation-card .res-t{overflow-wrap:anywhere}'
    + '#rp-evaluation-card .resbox>div[style*="justify-content"]{flex-wrap:wrap;gap:8px}'
    + '#rp-eval-jump{display:none;font-size:12px;margin-left:8px;text-decoration:none}'
    + '#page-rp .rp-split.rp-stacked #rp-eval-jump{display:inline-block}'
    + '#rp-evaluation-card:focus{outline:2px solid var(--g4);outline-offset:2px}';

  function byId(id) { return document.getElementById(id); }

  function ensureStyle() {
    if (byId('rp-layout-style')) return;
    var style = document.createElement('style');
    style.id = 'rp-layout-style';
    style.textContent = CSS;
    (document.head || document.documentElement).appendChild(style);
  }

  function split() {
    var q = byId('rp-questionnaire-card');
    var grid = q && q.closest ? q.closest('.g2') : null;
    return grid && grid.children.length >= 2 ? grid : null;
  }

  function evaluationCard(grid) {
    var card = byId('rp-evaluation-card');
    if (card) return card;
    card = grid.children[1].querySelector('.card');
    if (card) {
      card.id = 'rp-evaluation-card';
      card.setAttribute('tabindex', '-1');
      card.setAttribute('aria-label', 'Auswertung');
    }
    return card;
  }

  function jumpToEvaluation(ev) {
    if (ev) ev.preventDefault();
    var card = byId('rp-evaluation-card');
    if (!card) return;
    try { card.scrollIntoView({ block: 'start' }); } catch (e) { card.scrollIntoView(); }
    try { card.focus({ preventScroll: true }); } catch (e) { card.focus(); }
  }

  function ensureJumpLink() {
    if (byId('rp-eval-jump')) return;
    var head = byId('rp-questionnaire-card').querySelector('.chd');
    if (!head) return;
    var link = document.createElement('a');
    link.id = 'rp-eval-jump';
    link.href = '#rp-evaluation-card';
    link.className = 'btn btn-sm';
    link.textContent = 'Zur Auswertung ↓';
    link.addEventListener('click', jumpToEvaluation);
    head.appendChild(link);
  }

  // Tastatur: die feste Schrittleiste (.cnav, sticky unten) verdeckt sonst ein
  // per Tab erreichtes Element am unteren Rand; nach dem Fokus-Scrollen des
  // Browsers um die Ueberdeckung nachscrollen.
  function keepFocusVisible(ev) {
    var target = ev.target;
    var page = byId('page-rp');
    if (!page || !target || !page.contains(target)) return;
    var nav = page.querySelector(':scope > .cnav');
    var main = page.closest ? page.closest('main.content') : null;
    if (!nav || !main || nav.contains(target)) return;
    setTimeout(function () {
      var r = target.getBoundingClientRect(), n = nav.getBoundingClientRect();
      var overlap = r.bottom - n.top;
      if (overlap > 0 && n.height) main.scrollTop += overlap + 8;
    }, 0);
  }

  // Untereinander, sobald die Auswertung nicht mehr neben dem Fragebogen steht.
  function syncStacked() {
    var grid = split();
    if (!grid) return;
    var a = grid.children[0], b = grid.children[1];
    var stacked = b.getBoundingClientRect().top > a.getBoundingClientRect().top + 1;
    grid.classList.toggle('rp-stacked', stacked);
  }

  function mount() {
    var grid = split();
    if (!grid) return false;
    ensureStyle();
    grid.classList.add('rp-split');
    evaluationCard(grid);
    ensureJumpLink();
    syncStacked();
    document.addEventListener('focusin', keepFocusVisible);
    if (typeof ResizeObserver === 'function') {
      new ResizeObserver(function () { syncStacked(); }).observe(grid);
    } else {
      window.addEventListener('resize', syncStacked);
    }
    return true;
  }

  window.AresRiskPageLayout = { MIN_COLUMN_PX: MIN_COLUMN_PX, sync: syncStacked, jump: jumpToEvaluation };

  function start() { if (!mount()) setTimeout(mount, 500); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
