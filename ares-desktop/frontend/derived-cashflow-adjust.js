/*
 * H-299 P3 (Owner-Test 21.12.2026): automatisch erzeugte Cashflows anpassen.
 * Nachgeladen aus desktop-api.js (Monolith-Budget unveraendert), nur
 * createElement/textContent.
 *
 *  - Abgeleitete Zeilen (⚙ AUTO) mit anpassbarem Posten (Hypothekarzins,
 *    Mietertrag, Liquiditaetszins) erhalten «Anpassen». Der Server uebernimmt
 *    den heutigen Vorschlag als eigene Cashflow-Zeile (gleicher Betrag, keine
 *    stille Aenderung); danach oeffnet der normale Cashflow-Editor fuer
 *    Betrag, Beginn und Ende. Ab dann ersetzt die Zeile den Vorschlag in allen
 *    Berechnungen (serverseitig, services/wealth_cashflows.py).
 *  - Uebernommene Zeilen (Id «auto.…») zeigen «⚙ AUTO · angepasst», den
 *    aktuellen automatischen Vorschlag und «Zurücksetzen» (loescht die
 *    Anpassung, der Vorschlag gilt wieder) statt «Löschen».
 *  - Amortisation, Vermögenssteuer-Schätzung und Vorsorgebezüge bleiben an der
 *    Quelle (Klick öffnet weiterhin die Vermögensposition).
 */
(function () {
  'use strict';
  if (typeof document === 'undefined' || typeof window === 'undefined') return;
  if (window.AresDerivedAdjust) return;

  var PREFIX = 'auto.';
  var HOSTS = [['zufluss-rows', 'Income'], ['abfluss-rows', 'Expense']];

  function byId(id) { return document.getElementById(id); }
  function el(tag, text, css) {
    var n = document.createElement(tag);
    if (text != null) n.textContent = text;
    if (css) n.style.cssText = css;
    return n;
  }
  function clientId() {
    if (typeof getActiveClientId === 'function') { try { return String(getActiveClientId() || ''); } catch (e) { /* weiter */ } }
    return (typeof currentClientId !== 'undefined' && currentClientId) ? String(currentClientId) : '';
  }
  function errText(e, fallback) { return (typeof parseApiError === 'function') ? parseApiError(e, fallback) : fallback; }
  function notify(level, message) {
    if (level === 'error' && typeof showAppError === 'function') return showAppError(message);
    if (typeof showAppNotice === 'function') return showAppNotice({ level: level, message: message });
  }
  function money(rappen, currency) {
    return typeof formatRappen === 'function' ? formatRappen(Number(rappen || 0), currency) : String(Number(rappen || 0) / 100);
  }
  function isAdjustedId(id) { return String(id || '').indexOf(PREFIX) === 0; }
  function rowLabel(row) {
    var name = row.querySelector('.cfna');
    if (!name) return '';
    var first = name.firstChild;
    return String(first && first.nodeType === 3 ? first.nodeValue : name.textContent || '').trim();
  }
  function tag(text, title) {
    var t = el('span', text, 'font-size:12px;background:rgba(201,168,76,0.18);color:var(--g4);border-radius:3px;'
      + 'padding:1px 4px;margin-left:4px;letter-spacing:0.04em;vertical-align:middle');
    t.className = 'cf-adjusted-tag';
    if (title) t.title = title;
    return t;
  }

  function decorateDerived(rows) {
    var free = rows.filter(function (r) { return r && !r.adjusted_by; });
    var used = {};
    HOSTS.forEach(function (h) {
      var host = byId(h[0]);
      if (!host) return;
      Array.prototype.forEach.call(host.querySelectorAll('.cf-row.cf-derived:not(.cf-pension-payout)'), function (row) {
        if (row.querySelector('.cf-adjust-btn')) return;
        var label = rowLabel(row);
        var match = null;
        for (var i = 0; i < free.length; i++) {
          if (!used[i] && free[i].cashflow_type === h[1] && String(free[i].label || '').trim() === label) { match = free[i]; used[i] = true; break; }
        }
        if (!match || !match.adjustable) return;
        row.setAttribute('data-derived-id', match.id);
        var slot = row.lastElementChild;
        if (!slot) return;
        slot.style.width = '';
        var btn = el('button', 'Anpassen');
        btn.type = 'button';
        btn.className = 'btn btn-sm cf-adjust-btn';
        btn.title = 'Betrag, Beginn und Ende für diesen Kunden festlegen. Der automatische Vorschlag bleibt sichtbar und lässt sich wiederherstellen.';
        btn.setAttribute('aria-label', 'Automatischen Cashflow anpassen: ' + label);
        btn.addEventListener('click', function (ev) {
          if (ev) { ev.preventDefault(); ev.stopPropagation(); }
          adopt(match.id, btn);
        });
        slot.appendChild(btn);
      });
    });
  }

  function decorateAdjusted(rows) {
    Array.prototype.forEach.call(document.querySelectorAll('.cf-row[data-cfid^="' + PREFIX + '"]'), function (row) {
      if (row.querySelector('.cf-adjusted-note')) return;
      var id = row.getAttribute('data-cfid');
      var suggestion = rows.filter(function (r) { return r && r.adjusted_by === id; })[0];
      row.classList.add('cf-adjusted');
      var name = row.querySelector('.cfna');
      if (name) name.appendChild(tag('⚙ AUTO · angepasst', 'Automatisch vorgeschlagen, für diesen Kunden angepasst'));
      var host = row.querySelector('.cfn');
      if (host) {
        var text = suggestion
          ? 'Automatischer Vorschlag: ' + money(suggestion.amount_rappen, suggestion.currency) + ' p.a. – angepasst, zählt nur einmal.'
          : 'Kein automatischer Vorschlag mehr (Vermögensposition geändert) – die Anpassung gilt weiter.';
        var note = el('div', text, 'font-size:12px;color:var(--g4);margin-top:2px');
        note.className = 'cf-adjusted-note';
        host.appendChild(note);
      }
      var del = row.querySelector('.btn-ico.d');
      if (del && del.parentNode && !row.querySelector('.cf-reset-btn')) {
        del.hidden = true;
        var reset = el('button', 'Zurücksetzen');
        reset.type = 'button';
        reset.className = 'btn btn-sm cf-reset-btn';
        reset.title = 'Anpassung löschen; der automatische Vorschlag gilt wieder.';
        reset.addEventListener('click', function (ev) {
          if (ev) { ev.preventDefault(); ev.stopPropagation(); }
          resetAdjustment(id, reset);
        });
        del.parentNode.insertBefore(reset, del);
      }
    });
  }

  async function decorate(cid) {
    if (!cid || typeof API === 'undefined') return;
    var rows;
    try { rows = await API.get('/clients/' + encodeURIComponent(cid) + '/cashflows-derived?include_adjusted=true'); }
    catch (e) { return; }
    if (cid !== clientId() || !Array.isArray(rows)) return;
    decorateDerived(rows);
    decorateAdjusted(rows);
  }

  async function adopt(derivedId, btn) {
    var cid = clientId();
    if (!cid) return;
    btn.disabled = true;
    try {
      var created = await API.post('/clients/' + encodeURIComponent(cid) + '/cashflows-derived/adjust', { derived_id: derivedId });
      if (typeof refreshCashflowsUI === 'function') await refreshCashflowsUI(cid);
      notify('success', 'Übernommen: Betrag, Beginn und Ende jetzt anpassen.');
      if (created && created.id && typeof openCashflowRowEditor === 'function') await openCashflowRowEditor(created.id);
    } catch (e) {
      btn.disabled = false;
      notify('error', errText(e, 'Der automatische Cashflow konnte nicht übernommen werden.'));
    }
  }

  async function resetAdjustment(cashflowId, btn) {
    var cid = clientId();
    if (!cid) return;
    if (typeof uiConfirm === 'function' && !(await uiConfirm('Auf den automatischen Vorschlag zurücksetzen? Die Anpassung wird gelöscht.'))) return;
    btn.disabled = true;
    try {
      await API.del('/clients/' + encodeURIComponent(cid) + '/cashflows/' + encodeURIComponent(cashflowId));
      if (typeof refreshCashflowsUI === 'function') await refreshCashflowsUI(cid);
      if (typeof markStrategyDirty === 'function') markStrategyDirty('Cashflow zurückgesetzt: Ist-Pfad aktualisiert. Soll-Allokation bei Bedarf separat aktualisieren.', false);
    } catch (e) {
      btn.disabled = false;
      notify('error', errText(e, 'Zurücksetzen fehlgeschlagen.'));
    }
  }

  function install() {
    var refresh = window.refreshCashflowsUI;
    if (typeof refresh === 'function' && !refresh.__h299p3) {
      var wrapped = async function (cid) {
        var out = await refresh.apply(this, arguments);
        try { await decorate(String(cid || clientId())); } catch (e) { /* Anzeige darf die Liste nie blockieren */ }
        return out;
      };
      wrapped.__h299p3 = true;
      window.refreshCashflowsUI = wrapped;
    }
    // Eine uebernommene Zeile ist keine Doppelerfassung: sie ersetzt den Vorschlag.
    var hints = window._cashflowDuplicateHints;
    if (typeof hints === 'function' && !hints.__h299p3) {
      var filtered = function (manualRows, derivedRows) {
        var manual = (manualRows || []).filter(function (m) { return !isAdjustedId(m && m.id); });
        return hints.call(this, manual, derivedRows);
      };
      filtered.__h299p3 = true;
      window._cashflowDuplicateHints = filtered;
    }
  }

  window.AresDerivedAdjust = { decorate: decorate, install: install };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install); else install();
  setTimeout(install, 1500);
})();
