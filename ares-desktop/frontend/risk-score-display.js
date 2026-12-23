/*
 * H285-06: Auswertung des Risikoprofils -- berechnet und wirksam getrennt.
 *
 * Nach einer Übersteuerung zeigte die Maske den übersteuerten Wert als
 * «Berechneter Score» und als «MIN aus Fähigkeit und Bereitschaft». Gespeichert
 * bleibt der berechnete Wert (final_score_x10/final_profile); die Übersteuerung
 * steht daneben (override_score_x10/override_profile). Dieses Modul leitet beide
 * Angaben getrennt ab und beschriftet sie:
 *   - berechnet = Ergebnis des Fragebogens (tieferer Wert aus Risikofähigkeit
 *                 und Risikobereitschaft)
 *   - wirksam   = übersteuertes Profil, solange eine Übersteuerung gespeichert ist
 * Die Vorschau der Maske (Live-Berechnung aus den Antworten) kennt keine
 * Übersteuerung; damit eine gespeicherte Übersteuerung dabei nicht verschwindet,
 * wird das gespeicherte Profil des aktiven Mandats mitgelesen.
 *
 * Reine Darstellung: keine Serveraufrufe, keine eigene Berechnung des Profils,
 * kein Speichern. Fragebogen, Punkte und Ablauf bleiben unverändert.
 */
(function () {
  'use strict';
  if (typeof window === 'undefined') return;
  if (window.AresRiskScoreDisplay) return;

  var UNDEFINED_PROFILE = 'Nicht definiert';

  function num(value) {
    var n = Number(value);
    return isFinite(n) ? n : 0;
  }

  function isOverridden(risk) {
    return !!risk && Number(risk.is_overridden || 0) === 1 && risk.override_score_x10 != null;
  }

  // result: Serverantwort (snake_case) ODER Vorschau der Maske (capScore/finalScore).
  // ctx.saved: gespeichertes Risikoprofil des aktiven Mandats (oder null);
  // ctx.dirty: Fragebogen hat ungespeicherte Änderungen.
  // Rückgabe: berechnet, wirksam, overridden (Übersteuerung gespeichert),
  // pending (Vorschau weicht vom gespeicherten, übersteuerten Stand ab).
  function view(result, ctx) {
    if (!result) return null;
    var saved = (ctx && ctx.saved) || null;
    if (result.capScore != null || result.willScore != null) {
      var previewScore = num(result.finalScore);
      var previewProfile = result.finalProfile || UNDEFINED_PROFILE;
      var out = {
        capScore: num(result.capScore), willScore: num(result.willScore),
        calculatedScore: previewScore, calculatedProfile: previewProfile,
        effectiveScore: previewScore, effectiveProfile: previewProfile,
        overridden: false, pending: false, saved: null
      };
      if (isOverridden(saved)) {
        out.overridden = true;
        out.saved = saved;
        out.effectiveScore = num(saved.override_score_x10);
        out.effectiveProfile = saved.override_profile || UNDEFINED_PROFILE;
        out.pending = !!(ctx && ctx.dirty) || previewScore !== num(saved.final_score_x10);
      }
      return out;
    }
    var calculatedScore = num(result.final_score_x10);
    var calculatedProfile = result.final_profile || UNDEFINED_PROFILE;
    var overridden = isOverridden(result);
    return {
      capScore: num(result.risk_capacity_score_x10), willScore: num(result.risk_willingness_score_x10),
      calculatedScore: calculatedScore, calculatedProfile: calculatedProfile,
      effectiveScore: overridden ? num(result.override_score_x10) : calculatedScore,
      effectiveProfile: overridden ? (result.override_profile || UNDEFINED_PROFILE) : calculatedProfile,
      overridden: overridden, pending: false, saved: overridden ? result : null
    };
  }

  function ten(scoreX10) {
    /* global formatRiskScoreTen */
    return formatRiskScoreTen(scoreX10) + '/10';
  }

  var MIN_NOTE = 'MIN aus Fähigkeit und Bereitschaft bestimmt die Leitplanke.';
  var MIN_RULE = 'Wichtig: Final zählt immer der tiefere Wert aus Risikofähigkeit und Risikobereitschaft. Änderungen auf der stärkeren Seite wirken erst auf den Endscore, wenn die bindende Seite ebenfalls steigt.';

  // Alle sichtbaren Texte an einer Stelle (ohne DOM; im Test direkt prüfbar).
  function texts(v, opts) {
    var cap = opts && opts.fzk ? ' FZK-Cap aktiv: max. 7.5/10.' : '';
    var calculated = v.calculatedProfile + ' (' + ten(v.calculatedScore) + ')';
    var effective = v.effectiveProfile + ' (' + ten(v.effectiveScore) + ')';
    var scores = [['Risikofähigkeit', ten(v.capScore)], ['Risikobereitschaft', ten(v.willScore)]];
    var calculatedItem = ['Berechneter Score', ten(v.calculatedScore), v.calculatedProfile];
    if (!v.overridden) {
      return {
        frameLabel: 'Finaler Rahmen', frameProfile: v.calculatedProfile, frameScore: v.calculatedScore,
        frameValue: calculated, frameNote: MIN_NOTE + cap,
        scores: scores.concat([['Finaler Score', ten(v.calculatedScore)]]),
        rule: MIN_RULE, scoreLine: [calculatedItem]
      };
    }
    if (v.pending) {
      // Ungespeicherte Vorschau neben einer gespeicherten Übersteuerung.
      return {
        frameLabel: 'Berechneter Rahmen (Vorschau)', frameProfile: v.calculatedProfile, frameScore: v.calculatedScore,
        frameValue: calculated, frameNote: MIN_NOTE + cap + ' Gespeichert und wirksam ist die Übersteuerung auf ' + effective + '.',
        scores: scores.concat([['Berechneter Score (Vorschau)', ten(v.calculatedScore)], ['Gespeicherte Übersteuerung', ten(v.effectiveScore)]]),
        rule: MIN_RULE + ' Die Vorschau ist noch nicht gespeichert; gespeichert und wirksam ist das manuell übersteuerte Profil ' + effective + '.',
        scoreLine: [['Berechneter Score (Vorschau)', ten(v.calculatedScore), v.calculatedProfile],
          ['Gespeicherte Übersteuerung', ten(v.effectiveScore), v.effectiveProfile]]
      };
    }
    return {
      frameLabel: 'Finaler Rahmen (übersteuert)', frameProfile: v.effectiveProfile, frameScore: v.effectiveScore,
      frameValue: effective,
      frameNote: 'Manuell übersteuert. Berechnet (MIN aus Fähigkeit und Bereitschaft): ' + calculated + '.' + cap,
      scores: scores.concat([['Berechneter Score', ten(v.calculatedScore)], ['Übersteuert auf', ten(v.effectiveScore)]]),
      rule: 'Wichtig: Berechnet zählt der tiefere Wert aus Risikofähigkeit und Risikobereitschaft (' + calculated + '). Wirksam ist das manuell übersteuerte Profil ' + effective + '; die Übersteuerung ist protokolliert.',
      scoreLine: [calculatedItem, ['Übersteuert auf', ten(v.effectiveScore), v.effectiveProfile]]
    };
  }

  function el(tag, style, text) {
    var node = document.createElement(tag);
    if (style) node.style.cssText = style;
    if (text != null) node.textContent = text;
    return node;
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function dots(node, scoreX10) {
    /* global riskScoreDots */
    clear(node);
    var on = riskScoreDots(scoreX10);
    for (var i = 1; i <= 5; i++) {
      var dot = document.createElement('div');
      dot.className = 'rs' + (i <= on ? ' on' : '');
      node.appendChild(dot);
    }
  }

  function context() {
    /* global strategyState, riskBelongsToMandate, riskAssessmentUiDirty, currentMandateData, currentPersona */
    var saved = (typeof strategyState !== 'undefined' && strategyState && strategyState.currentRisk) || null;
    if (saved && !(typeof riskBelongsToMandate === 'function' && riskBelongsToMandate(saved))) saved = null;
    var mandate = (typeof currentMandateData !== 'undefined' && currentMandateData) || null;
    var persona = (typeof currentPersona !== 'undefined' && currentPersona) || null;
    var type = (mandate && mandate.mandate_type) || (persona && persona.mandate_type) || '';
    return {
      saved: saved,
      dirty: typeof riskAssessmentUiDirty !== 'undefined' && !!riskAssessmentUiDirty,
      fzk: String(type).toUpperCase() === 'FZK'
    };
  }

  function description(profile) {
    /* global RISK_PROFILE_DESCRIPTIONS */
    var map = (typeof RISK_PROFILE_DESCRIPTIONS !== 'undefined' && RISK_PROFILE_DESCRIPTIONS) || {};
    return map[profile] || '';
  }

  // els: {frame: dritte Kachel (.rdim), name: #res-pname, desc: .res-d, score: Score-Zeile}
  function render(result, els) {
    var ctx = context();
    var v = view(result, ctx);
    if (!v || !els) return v;
    var t = texts(v, ctx);
    var frame = els.frame;
    if (frame) {
      frame.setAttribute('data-risk-state', !v.overridden ? 'calculated' : (v.pending ? 'preview' : 'overridden'));
      frame.querySelector('.rdl').textContent = t.frameLabel;
      dots(frame.querySelector('.rsc'), t.frameScore);
      frame.querySelector('.rval').textContent = t.frameValue;
      frame.querySelector('.rsub').textContent = t.frameNote;
    }
    if (els.name) els.name.textContent = t.frameProfile;
    if (els.desc) {
      clear(els.desc);
      els.desc.appendChild(document.createTextNode(description(t.frameProfile)));
      var line = el('div', 'margin-top:6px;font-size:12px;color:var(--n5)');
      line.id = 'risk-score-breakdown';
      t.scores.forEach(function (pair, index) {
        if (index) line.appendChild(document.createTextNode('  ·  '));
        line.appendChild(document.createTextNode(pair[0] + ': '));
        line.appendChild(el('strong', '', pair[1]));
      });
      els.desc.appendChild(line);
      var rule = el('div', 'margin-top:6px;font-size:12px;color:var(--n4)', t.rule);
      rule.id = 'risk-score-rule';
      els.desc.appendChild(rule);
    }
    if (els.score) {
      clear(els.score);
      t.scoreLine.forEach(function (part, index) {
        if (index) els.score.appendChild(document.createTextNode(' · '));
        var item = el('span', '');
        item.setAttribute('data-risk-score', index ? 'override' : 'calculated');
        item.appendChild(document.createTextNode(part[0] + ': '));
        item.appendChild(el('strong', 'color:var(--n8)', part[1]));
        item.appendChild(document.createTextNode(' '));
        item.appendChild(el('em', 'font-size:12px;color:var(--n5)', '(' + part[2] + ')'));
        els.score.appendChild(item);
      });
    }
    return v;
  }

  // Dialog «Risikoprofil überschreiben», Feld «Aktueller Score (berechnet)»:
  // immer der berechnete Wert; eine bestehende Übersteuerung steht daneben.
  function currentLabel(risk) {
    if (!risk) return '7/10 – ' + UNDEFINED_PROFILE;
    var v = view(risk, null);
    var label = ten(v.calculatedScore) + ' – ' + v.calculatedProfile;
    return v.overridden ? label + ' · übersteuert auf ' + ten(v.effectiveScore) + ' – ' + v.effectiveProfile : label;
  }

  window.AresRiskScoreDisplay = { view: view, texts: texts, render: render, currentLabel: currentLabel };
})();
