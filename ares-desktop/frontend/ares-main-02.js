(function(){
  // Same-origin (Browser-Hosting) -> "/" liefert das Health-JSON. In Electron
  // (file://) schlaegt der Fetch fehl -> Banner bleibt aus (Tier-1 lokal).
  try{
    fetch('/',{cache:'no-store'}).then(function(r){return r.json();}).then(function(d){
      if(d && d.allow_real_client_data===false){
        document.documentElement.classList.add('phase0-test-on');
      }
    }).catch(function(){});
  }catch(e){}
})();
