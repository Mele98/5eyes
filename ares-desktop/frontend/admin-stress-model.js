/**
 * Stress-Modellreihe Obligationen Schweiz (h357b, Codex C-H357-04) --
 * Administration > Datenpipeline, nur lesend.
 *
 * Eigenes Modul neben dem Monolithen: legt beim DOMContentLoaded das Panel
 * #admin-mdata-stress-model vor #admin-mdata-meta an und laedt nach jedem
 * loadMarketDataStatus() den Freigabestand (GET /admin/stress-model). Ohne
 * Freigabe zeigt es die Diagnose mit «nicht freigegeben»; Kundenkanaele zeigen
 * den Wert nie. Texte kommen vom Server; nur textContent/createElement.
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
    head.textContent = String(view.label || '') + (view.reason ? ' (' + String(view.reason) + ')' : '');
    box.appendChild(head);
    line(box, 'Version ' + String(view.model_version || '—') + ' · Hash ' + String(view.model_sha256 || '—'));
    if (view.release) {
      line(box, 'Gremium ' + String(view.release.committee) + ' · Entscheid ' + String(view.release.decided_on) +
        ' · ' + String(view.release.decision_reference));
    }
    if (view.model_error) line(box, String(view.model_error));
    var cal = view.calibration;
    if (cal) {
      line(box, 'Kalibrierung ' + cal.years[0] + '–' + cal.years[cal.years.length - 1] + ': max. ' +
        cal.max_abs_deviation_bps + ' bp (' + cal.max_abs_deviation_year + '), mittlere absolute Abweichung ' + cal.mean_abs_deviation_bps +
        ' bp, Bias ' + cal.bias_bps + ' bp; Grenzen ' + cal.year_limit_bps + ' / ' + cal.mae_limit_bps + ' bp');
    }
    (view.windows || []).forEach(function(w){
      line(box, String(w.start) + ' bis ' + String(w.end) + ': ' + Number(w.model_bps) + ' bp' +
        (view.released ? '' : ' (nicht freigegeben)'));
    });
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
    label.textContent = 'Stress-Modellreihe Obligationen Schweiz (nur lesend)';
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
