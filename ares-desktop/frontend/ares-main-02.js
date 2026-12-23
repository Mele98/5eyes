(function(){
  // Same-origin (Browser-Hosting) -> "/" liefert das Health-JSON. In Electron
  // (file://) schlaegt der Fetch fehl -> Banner bleibt aus (Tier-1 lokal).
  try{
    fetch('/',{cache:'no-store'}).then(function(r){return r.json();}).then(function(d){
      if(d && d.allow_real_client_data===false){
        var b=document.getElementById('phase0-banner'); if(b)b.style.display='block';
        try{document.body.style.paddingTop='22px';}catch(e){}
      }
    }).catch(function(){});
  }catch(e){}
})();
