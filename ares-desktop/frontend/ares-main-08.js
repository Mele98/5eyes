function _sollistOptions(){
  return {
    responsive:true,maintainAspectRatio:false,
    interaction:{mode:'index',intersect:false},
    plugins:{
      legend:{display:true,position:'top',labels:{font:{size:11},boxWidth:12,padding:8}},
      tooltip:{mode:'index',intersect:false,backgroundColor:'rgba(15,23,42,0.94)',titleFont:{size:12,weight:'600'},bodyFont:{size:12},padding:10,
        callbacks:{label:function(ctx){var l=ctx&&ctx.dataset&&ctx.dataset.label?ctx.dataset.label+': ':'';return l+formatRappen(Math.round(Number(ctx&&ctx.raw||0)*100000));}}}
    },
    elements:{point:{radius:0,hoverRadius:5,hitRadius:26}},
    scales:{
      x:{grid:{display:false},ticks:{font:{size:10},color:chartAxisColor()}},
      y:{grid:{color:chartGridColor()},ticks:{font:{size:10},color:chartAxisColor(),callback:function(v){var n=Number(v)||0;if(n===0)return '0';var a=Math.abs(n),sg=n<0?'\u2212':'';if(a>=1000){var m=a/1000;return sg+(m===Math.round(m)?String(Math.round(m)):m.toFixed(1))+' Mio.';}return sg+Math.round(a)+'k';}}}
    }
  };
}
function _cloneDatasets(src){
  return (Array.isArray(src)?src:[]).map(function(ds){
    var c=Object.assign({},ds);
    if(Array.isArray(ds.data))c.data=ds.data.slice();
    return c;
  });
}
function openSollIstCompare(){
  if(!(typeof charts!=='undefined'&&charts&&charts.opt&&charts.aaCurrent)){
    try{ if(typeof showAppNotice==='function') showAppNotice('Bitte zuerst die Anlagestrategie berechnen.',{title:'Noch keine Strategie'}); }catch(e){}
    return;
  }
  try{ om('m-sollist'); }catch(e){}
  // Layout abwarten, damit die Canvas echte Dimensionen haben (sonst 0x0 -> kein Hover).
  setTimeout(_renderSollIstCompare,40);
}
function _renderSollIstCompare(){
  try{
    if(charts.sollistSoll){try{charts.sollistSoll.destroy();}catch(e){}charts.sollistSoll=null;}
    if(charts.sollistIst){try{charts.sollistIst.destroy();}catch(e){}charts.sollistIst=null;}
    var lblO=(charts.opt.data&&charts.opt.data.labels)||[];
    var lblA=(charts.aaCurrent.data&&charts.aaCurrent.data.labels)||[];
    var labels=(lblA.length>=lblO.length?lblA:lblO).slice();
    var sollDs=_cloneDatasets(charts.opt.data.datasets);
    var istDs=_cloneDatasets(charts.aaCurrent.data.datasets);
    // 2026-06-15 FIX: Die X-Achse (labels) muss MINDESTENS so lang sein wie die
    // längste gezeichnete Datenreihe — sonst endet die Achse vor der Kurve
    // (Bug: Achse bis 2036, Linie bis 2066). Labels sind Jahre -> fortschreiben.
    var _maxLen=labels.length;
    [sollDs,istDs].forEach(function(dss){dss.forEach(function(d){if(Array.isArray(d.data))_maxLen=Math.max(_maxLen,d.data.length);});});
    if(labels.length<_maxLen){
      var _ly=parseInt(String(labels[labels.length-1]||'').slice(0,4),10);
      if(!isFinite(_ly)) _ly=(new Date().getFullYear())+labels.length-1;
      while(labels.length<_maxLen){ _ly+=1; labels.push(String(_ly)); }
    }
    var vals=[];
    [sollDs,istDs].forEach(function(dss){dss.forEach(function(d){(d.data||[]).forEach(function(v){var n=Number(v);if(isFinite(n))vals.push(n);});});});
    var axisCfg=null;
    if(vals.length){
      axisCfg=_projAxisConfig(arrMin(vals), arrMax(vals));
    }
    var elS=document.getElementById('ch-sollist-soll'), elI=document.getElementById('ch-sollist-ist');
    if(!elS||!elI)return;
    var optS=_sollistOptions(); if(axisCfg){optS.scales.y.type=axisCfg.type;optS.scales.y.min=axisCfg.min;optS.scales.y.max=axisCfg.max;}
    var optI=_sollistOptions(); if(axisCfg){optI.scales.y.type=axisCfg.type;optI.scales.y.min=axisCfg.min;optI.scales.y.max=axisCfg.max;}
    charts.sollistSoll=new Chart(elS.getContext('2d'),{type:'line',data:{labels:labels.slice(),datasets:sollDs},options:optS});
    charts.sollistIst=new Chart(elI.getContext('2d'),{type:'line',data:{labels:labels.slice(),datasets:istDs},options:optI});
    _wireSollIstHover();
    // 2026-06-14 (#97): Differenz der Median-Endwerte am Horizont anzeigen
    // (Mittleres Szenario SOLL − IST). Werte in k-CHF -> ×1000 für CHF.
    // AA-UX-NUMBERS-001: neutral dargestellt -- Differenz zweier Mediane, kein
    // Median der Differenz und keine Garantie.
    try{
      var _mainLast=function(dss){
        var d=(dss||[]).filter(function(x){return x&&x.scenarioKey==='p50';})[0]||(dss||[])[0];
        var arr=(d&&d.data)||[]; for(var i=arr.length-1;i>=0;i--){var n=Number(arr[i]);if(isFinite(n))return n;} return null;
      };
      var sMain=_mainLast(sollDs), iMain=_mainLast(istDs);
      var box=document.getElementById('m-sollist-delta');
      if(box&&sMain!=null&&iMain!=null){
        var deltaRappen=Math.round((sMain-iMain)*100000);
        var hLabel=labels.length?projectionEndOfYearText(labels[labels.length-1]):'Horizont';
        box.style.display='';
        box.style.color='var(--n7)';
        box.style.background='var(--bg)';
        box.innerHTML='Differenz der Median-Endwerte SOLL − IST bis '+escapeHtml(hLabel)+': '+formatSignedRappen(deltaRappen)+' (Modellrechnung: Differenz zweier Mediane, nicht der Median der Differenz; keine Garantie)';
      } else if(box){ box.style.display='none'; }
      // Roadmap #105: aria-label mit dem tatsaechlichen Endwert (mittleres Szenario)
      // fuellen -- ein statisches Label kann den Zahlenwert nicht abbilden.
      var _fmtEndK=function(k){return k==null?null:formatRappen(Math.round(k*100000));};
      var _sEndFmt=_fmtEndK(sMain), _iEndFmt=_fmtEndK(iMain);
      if(elS)elS.setAttribute('aria-label','SOLL-Strategie: Vermögensentwicklung mit Günstiges Szenario (P90), Mittleres Szenario (Median) und Ungünstiges Szenario (P10)'+(_sEndFmt?('. Mittleres Szenario (Median) Endwert '+hLabel+': '+_sEndFmt):''));
      if(elI)elI.setAttribute('aria-label','IST heutiger Mix: Vermögensentwicklung mit Günstiges Szenario (P90), Mittleres Szenario (Median) und Ungünstiges Szenario (P10)'+(_iEndFmt?('. Mittleres Szenario (Median) Endwert '+hLabel+': '+_iEndFmt):''));
    }catch(_d){}
    // Roadmap #105: sr-only Tabellen-Fallback -- gleiche Kurven-Daten als
    // semantische Tabelle (Jahr x Szenario) fuer Screenreader-Nutzer.
    try{
      var _fillSollIstTable=function(theadId,tbodyEl,lbls,dss){
        var thead=document.getElementById(theadId);
        if(thead)thead.innerHTML='<th scope="col">Jahr</th>'+(dss||[]).map(function(d){return '<th scope="col">'+escapeHtml(String((d&&d.label)||''))+'</th>';}).join('');
        if(!tbodyEl)return;
        var rows=(lbls||[]).map(function(lbl,i){
          var cells=(dss||[]).map(function(d){var v=(d&&d.data&&d.data[i]!=null)?Number(d.data[i]):null;return '<td>'+(v!=null&&isFinite(v)?escapeHtml(formatRappen(Math.round(v*100000))):'–')+'</td>';}).join('');
          return '<tr><td>'+escapeHtml(String(lbl))+'</td>'+cells+'</tr>';
        });
        tbodyEl.innerHTML=rows.join('');
      };
      _fillSollIstTable('ch-sollist-soll-thead',document.querySelector('#ch-sollist-soll-table tbody'),labels,sollDs);
      _fillSollIstTable('ch-sollist-ist-thead',document.querySelector('#ch-sollist-ist-table tbody'),labels,istDs);
    }catch(_t){}
  }catch(e){ console.warn('sollist compare:',e); }
}
function closeSollIstCompare(){
  try{cm('m-sollist');}catch(e){}
  if(typeof charts!=='undefined'&&charts){
    if(charts.sollistSoll){try{charts.sollistSoll.destroy();}catch(e){}charts.sollistSoll=null;}
    if(charts.sollistIst){try{charts.sollistIst.destroy();}catch(e){}charts.sollistIst=null;}
  }
}
// 2026-06-15 (#104): Beide Vergleichsgrafiken als EIN PNG-Bild fürs Kunden-
// gespräch exportieren (SOLL links, IST rechts, Titel + Mehrwert-Banner oben).
function exportSollIstComparePng(){
  try{
    var cs=charts&&charts.sollistSoll&&charts.sollistSoll.canvas;
    var ci=charts&&charts.sollistIst&&charts.sollistIst.canvas;
    if(!cs||!ci){ try{uiAlert({level:'warn',message:'Bitte zuerst die Vergleichsgrafik öffnen.'});}catch(_){ } return; }
    var pad=24, gap=24, headH=66, labH=26;
    var w=cs.width+ci.width+pad*2+gap;
    var h=Math.max(cs.height,ci.height)+headH+labH+pad;
    var out=document.createElement('canvas'); out.width=w; out.height=h;
    var ctx=out.getContext('2d');
    ctx.fillStyle='#ffffff'; ctx.fillRect(0,0,w,h);
    var name=(typeof currentPersona!=='undefined'&&currentPersona)?((currentPersona.first_name||currentPersona.name||'')+' '+(currentPersona.last_name||'')).trim():'';
    ctx.textBaseline='alphabetic';
    ctx.fillStyle='#0f172a'; ctx.font='bold 22px Arial';
    ctx.fillText('Vermögensentwicklung: SOLL vs. IST'+(name?(' — '+name):''), pad, 32);
    var dbox=document.getElementById('m-sollist-delta');
    if(dbox&&dbox.style.display!=='none'&&(dbox.textContent||'').trim()){
      ctx.fillStyle='#334155'; ctx.font='600 14px Arial';
      ctx.fillText(dbox.textContent.trim(), pad, 54);
    }
    ctx.font='bold 14px Arial';
    ctx.fillStyle=sollColor(null,true); ctx.fillText('SOLL — optimierte Strategie', pad, headH+16);
    ctx.fillStyle='#475569'; ctx.fillText('IST — heutiger Mix', pad+cs.width+gap, headH+16);
    var y=headH+labH;
    ctx.drawImage(cs, pad, y);
    ctx.drawImage(ci, pad+cs.width+gap, y);
    var a=document.createElement('a');
    a.download='SOLL-IST-Vergleich'+(name?('-'+name.replace(/\s+/g,'_')):'')+'.png';
    a.href=out.toDataURL('image/png');
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
  }catch(e){ try{uiAlert({level:'error',message:'Export fehlgeschlagen: '+(e&&e.message||e)});}catch(_){ } }
}
function _wireSollIstHover(){
  try{
    var a=charts.sollistSoll&&charts.sollistSoll.canvas, b=charts.sollistIst&&charts.sollistIst.canvas;
    if(!a||!b)return;
    if(!a.__sollistWired){
      a.__sollistWired=true;
      a.addEventListener('mousemove',function(e){__syncSiblingHover(charts.sollistSoll,charts.sollistIst,e);});
      a.addEventListener('mouseleave',function(){__clearSiblingHover(charts.sollistIst);});
    }
    if(!b.__sollistWired){
      b.__sollistWired=true;
      b.addEventListener('mousemove',function(e){__syncSiblingHover(charts.sollistIst,charts.sollistSoll,e);});
      b.addEventListener('mouseleave',function(){__clearSiblingHover(charts.sollistSoll);});
    }
  }catch(e){}
}
