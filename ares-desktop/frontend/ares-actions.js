/**
 * H-226 B3c (AC-37): Ereignis-Verteiler statt Inline-Handlern.
 *
 * Die Oberflaeche hatte ``onclick="..."`` u. ae. -- das verlangt in der
 * Content-Security-Policy ``script-src 'unsafe-inline'``. Stattdessen traegt
 * ein Element ``data-on-<ereignis>`` mit einer JSON-Liste von Schritten, die
 * dieser Verteiler ohne ``eval`` ausfuehrt:
 *
 *   data-on-click='[["om","m-ne"]]'                 -> om('m-ne')
 *   data-on-click='[["$stop"],["toggle",["$this"]]]' -> event.stopPropagation(); toggle(this)
 *   data-on-keydown='[["$key","Enter"],["doLogin"]]' -> if (event.key==='Enter') doLogin()
 *
 * Schritte: ``[name, ...args]`` ruft die globale Funktion ``name`` (nur aus
 * der Positivliste ALLOWED); Argumente sind JSON-Werte, dazu die Platzhalter
 * "$this", "$event", "$value", "$checked" und ["$attr", "<name>"].
 * Steuer-Schritte: "$stop", "$prevent", "$key", "$closeDetails",
 * "$toggleClass". Ein Fehler in einem Schritt bricht nur diese Kette ab.
 *
 * Wie bei Inline-Handlern laeuft die Kette am Element selbst und in
 * aufsteigender Reihenfolge an seinen Vorfahren, bis "$stop" greift;
 * nicht-bubblende Ereignisse (blur, focus, toggle) nur am Ziel.
 */
(function(){
  'use strict';

  var BUBBLING = ['click', 'change', 'input', 'keydown', 'keyup', 'submit'];
  var TARGET_ONLY = ['blur', 'focus', 'toggle'];
  // Positivliste der aufrufbaren globalen Funktionen (H-226 B3c). Gepflegt durch
  // tests/test_h226_b3c_csp.py: jeder Name aus einem data-on-*-Attribut steht
  // hier und ist im Frontend als Funktion definiert.
  var ALLOWED = {};
  (window.ARES_ACTIONS_ALLOWED || []).forEach(function(n){ ALLOWED[n] = true; });

  function resolve(name){
    if (!ALLOWED[name]) return null;
    var parts = name.split('.'), ctx = window, fn = window;
    for (var i = 0; i < parts.length; i++) {
      ctx = fn;
      fn = fn == null ? undefined : fn[parts[i]];
    }
    if (typeof fn === 'function') return {fn: fn, ctx: parts.length > 1 ? ctx : window};
    // Top-Level-Funktionsdeklarationen klassischer Skripte liegen auf window;
    // let/const-Funktionen nicht -- die Positivliste nennt nur Deklarationen.
    return null;
  }

  function argValue(arg, el, ev){
    if (arg === '$this') return el;
    if (arg === '$event') return ev;
    if (arg === '$value') return el.value;
    if (arg === '$checked') return el.checked;
    if (Array.isArray(arg) && arg[0] === '$attr') return el.getAttribute(String(arg[1]));
    return arg;
  }

  // Rueckgabe: true = weitere Vorfahren nicht mehr ausfuehren ($stop).
  function runSteps(el, type, ev){
    var raw = el.getAttribute('data-on-' + type);
    var steps;
    try { steps = JSON.parse(raw); } catch (e) { return false; }
    if (!Array.isArray(steps)) return false;
    var stopped = false;
    for (var i = 0; i < steps.length; i++) {
      var step = steps[i];
      if (!Array.isArray(step) || typeof step[0] !== 'string') return stopped;
      var name = step[0];
      if (name === '$stop') { ev.stopPropagation(); stopped = true; continue; }
      if (name === '$prevent') { ev.preventDefault(); continue; }
      if (name === '$key') { if (ev.key !== step[1]) return stopped; continue; }
      if (name === '$closeDetails') {
        var details = el.closest('details');
        if (details) details.removeAttribute('open');
        continue;
      }
      if (name === '$toggleClass') { el.classList.toggle(String(step[1])); continue; }
      var target = resolve(name);
      if (!target) {
        if (window.console) console.warn('[ares-actions] nicht erlaubt oder unbekannt:', name);
        return stopped;
      }
      var args = [];
      for (var j = 1; j < step.length; j++) args.push(argValue(step[j], el, ev));
      try {
        var result = target.fn.apply(target.ctx, args);
        if (result && typeof result.catch === 'function') {
          result.catch(function(err){ if (window.console) console.error(err); });
        }
      } catch (err) {
        if (window.console) console.error(err);
        return stopped;
      }
    }
    return stopped;
  }

  function onBubbling(ev){
    var type = ev.type;
    for (var el = ev.target; el && el.nodeType === 1; el = el.parentElement) {
      if (el.hasAttribute('data-on-' + type)) {
        if (runSteps(el, type, ev)) break;
      }
    }
  }

  function onTargetOnly(ev){
    var el = ev.target;
    if (el && el.nodeType === 1 && el.hasAttribute('data-on-' + ev.type)) runSteps(el, ev.type, ev);
  }

  BUBBLING.forEach(function(type){ document.addEventListener(type, onBubbling, false); });
  TARGET_ONLY.forEach(function(type){ document.addEventListener(type, onTargetOnly, true); });

  window.AresActions = {
    allow: function(names){ (names || []).forEach(function(n){ ALLOWED[n] = true; }); },
    // Fuer erzeugtes HTML: Attributwert (HTML-escaped JSON) einer Schrittliste.
    attr: function(steps){
      return JSON.stringify(steps).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/'/g, '&#39;')
        .replace(/</g, '&lt;').replace(/>/g, '&gt;');
    },
    call: function(name){
      var step = [name];
      for (var i = 1; i < arguments.length; i++) step.push(arguments[i]);
      return window.AresActions.attr([step]);
    }
  };
})();
