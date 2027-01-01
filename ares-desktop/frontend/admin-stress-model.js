/**
 * Stress-Modellreihe Obligationen Schweiz (h357b, Codex C-H357-04) --
 * Administration > Datenpipeline.
 *
 * Eigenes Modul neben dem Monolithen: legt beim DOMContentLoaded das Panel
 * #admin-mdata-stress-model vor #admin-mdata-meta an und laedt nach jedem
 * loadMarketDataStatus() den Freigabestand (GET /admin/stress-model). Ohne
 * Freigabe zeigt es die Diagnose mit «nicht freigegeben»; Kundenkanaele zeigen
 * den Wert nie. Texte kommen vom Server; nur textContent/createElement.
 * A1210-02 (H-380): Antrag, Freigabe/Ablehnung durch eine zweite Person und
 * Widerruf als Datensatz (POST /admin/stress-model/releases...); der Server
 * prueft Benutzer-ID, Rolle, Datum und die fixierten Punkte.
 * A1210-10: Rundungsunsicherheit der Referenz (+-5 bp) je Jahr und beim MAE.
 */
(function(){
  'use strict';

  function line(box, text){
    var d = document.createElement('div');
    d.className = 'admin-metric-meta';
    d.textContent = text;
    box.appendChild(d);
  }

  function renderStressModelStatus(view){
    var box = document.getElementById('admin-mdata-stress-model');
    if (!box) return;
    box.textContent = '';
    if (!view) { box.textContent = '—'; return; }
    var head = document.createElement('div');
    // H-389 (A1210b-04): nicht freigebbar -> der Grund der Regel (Server), nicht «kein Datensatz».
    var why = view.releasable === false && view.not_releasable_reason ? view.not_releasable_reason : view.reason;
    head.textContent = String(view.label || '') + (why ? ' (' + String(why) + ')' : '');
    box.appendChild(head);
    line(box, 'Version ' + String(view.model_version || '—') + ' · Hash ' + String(view.model_sha256 || '—'));
    if (view.release) {
      line(box, 'Gremium ' + String(view.release.committee) + ' · Entscheid ' + String(view.release.decided_on) +
        ' · ' + String(view.release.decision_reference) + ' · Antrag Benutzer ' + String(view.release.created_by) +
        ' (' + String(view.release.created_by_role) + '), Entscheid Benutzer ' + String(view.release.decided_by || '—') +
        ' (' + String(view.release.decided_by_role || '—') + ')');
      if (view.release.status === 'released') action(box, 'Freigabe widerrufen', function(){ revoke(view.release.id); });
    }
    if (view.model_error) line(box, String(view.model_error));
    var val = view.validation;
    if (val) line(box, 'Prüfzeitraum ' + (val.years || []).join(', ') + ': ' + (val.passes ? 'bestanden' : String(val.reason || 'nicht bestanden')));
    var cal = view.calibration;
    if (cal) {
      line(box, 'Kalibrierung ' + cal.years[0] + '–' + cal.years[cal.years.length - 1] + ': max. ' +
        cal.max_abs_deviation_bps + ' bp (' + cal.max_abs_deviation_year + '), mittlere absolute Abweichung ' + cal.mean_abs_deviation_bps +
        ' bp, Bias ' + cal.bias_bps + ' bp; Grenzen ' + cal.year_limit_bps + ' / ' + cal.mae_limit_bps + ' bp');
      // A1210-10: Referenz auf 0.1 % gerundet -- je Wert +-5 bp.
      line(box, 'Rundung der Referenz ±' + cal.reference_rounding_bps + ' bp: max. Abweichung ' +
        cal.max_abs_deviation_interval_bps[0] + ' bis ' + cal.max_abs_deviation_interval_bps[1] + ' bp, mittlere absolute Abweichung ' +
        cal.mean_abs_deviation_interval_bps[0] + ' bis ' + cal.mean_abs_deviation_interval_bps[1] + ' bp');
      (cal.rows || []).forEach(function(r){
        line(box, r.year + ': Modell ' + r.model_bps + ' bp, Index ' + r.index_bps + ' bp, Abweichung ' + r.deviation_bps +
          ' bp (' + r.deviation_interval_bps[0] + ' bis ' + r.deviation_interval_bps[1] + ' bp)');
      });
    }
    (view.windows || []).forEach(function(w){
      line(box, String(w.start) + ' bis ' + String(w.end) + ': ' + Number(w.model_bps) + ' bp' +
        (view.released ? '' : ' (nicht freigegeben)'));
    });
    (view.pending || []).forEach(function(p){
      line(box, 'Offener Antrag ' + String(p.id) + ': Gremium ' + String(p.committee) + ', Entscheid ' + String(p.decided_on) +
        ', Antrag Benutzer ' + String(p.created_by) + ' (' + String(p.created_by_role) + ')');
      action(box, 'Freigeben', function(){ decide(p.id, true); });
      action(box, 'Ablehnen', function(){ decide(p.id, false); });
    });
    var proposal = view.proposal;
    // A1210b-04: Antrag nur fuer eine freigebbare Fassung (dieselbe Regel wie der Server).
    if (proposal && proposal.terms && view.releasable !== false && !view.released && !(view.pending || []).length) proposeForm(box, proposal.terms);
    else if (proposal && proposal.error) line(box, String(proposal.error));
  }

  function action(box, text, onClick){
    var b = document.createElement('button');
    b.type = 'button';
    b.className = 'btn btn-secondary btn-sm';
    b.textContent = text;
    b.addEventListener('click', onClick);
    box.appendChild(b);
  }

  function field(box, labelText){
    var l = document.createElement('label');
    l.className = 'admin-metric-meta';
    l.style.display = 'block';
    l.textContent = labelText + ' ';
    var i = document.createElement('input');
    i.type = 'text';
    l.appendChild(i);
    box.appendChild(l);
    return i;
  }

  function proposeForm(box, terms){
    line(box, 'Antrag auf Freigabe (eine zweite Person gibt frei):');
    var committee = field(box, 'Gremium');
    var decidedOn = field(box, 'Entscheiddatum (JJJJ-MM-TT)');
    var reference = field(box, 'Protokoll-Referenz');
    action(box, 'Antrag stellen', function(){
      act(API.post('/admin/stress-model/releases', {committee: committee.value, decided_on: decidedOn.value,
        decision_reference: reference.value, terms: terms}));
    });
  }

  function report(message){
    var box = document.getElementById('admin-mdata-stress-model');
    if (box && message) line(box, String(message));
  }

  async function act(promise){
    try { await promise; await loadStressModelStatus(); }
    catch (err) { report(err && (err.detail || err.message) || 'Aktion fehlgeschlagen'); }
  }

  function decide(id, approve){
    act(API.post('/admin/stress-model/releases/' + encodeURIComponent(id) + '/decision', {approve: approve}));
  }

  async function revoke(id){
    var reason = await uiPrompt({title: 'Freigabe widerrufen', message: 'Grund des Widerrufs:', required: true});
    if (!reason) return;
    act(API.post('/admin/stress-model/releases/' + encodeURIComponent(id) + '/revocation', {reason: reason}));
  }

  async function loadStressModelStatus(){
    try { renderStressModelStatus(await API.get('/admin/stress-model')); }
    catch (err) { renderStressModelStatus(null); }
  }

  function mountPanel(){
    var meta = document.getElementById('admin-mdata-meta');
    if (!meta || document.getElementById('admin-mdata-stress-model')) return;
    var panel = document.createElement('div');
    panel.className = 'admin-metric-panel';
    var label = document.createElement('div');
    label.className = 'admin-metric-label';
    label.textContent = 'Stress-Modellreihe Obligationen Schweiz';
    var value = document.createElement('div');
    value.id = 'admin-mdata-stress-model';
    value.className = 'admin-metric-value';
    value.textContent = '—';
    panel.appendChild(label);
    panel.appendChild(value);
    meta.parentNode.insertBefore(panel, meta);
  }

  function hookMarketDataStatus(){
    var original = window.loadMarketDataStatus;
    if (typeof original !== 'function' || original.aresStressModelHook) return;
    var hooked = async function(){
      var result = await original.apply(this, arguments);
      await loadStressModelStatus();
      return result;
    };
    hooked.aresStressModelHook = true;
    window.loadMarketDataStatus = hooked;
  }

  function init(){ mountPanel(); hookMarketDataStatus(); }

  window.renderStressModelStatus = renderStressModelStatus;
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
