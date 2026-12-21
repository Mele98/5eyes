function openForcePasswordChange(){ try{ om('m-force-pw'); }catch(e){} var n=document.getElementById('fpw-new'); if(n)n.focus(); }
async function doForcePasswordChange(){
  var nEl=document.getElementById('fpw-new'), cEl=document.getElementById('fpw-confirm'), msg=document.getElementById('fpw-msg');
  var n=String((nEl&&nEl.value)||''), c=String((cEl&&cEl.value)||'');
  if(n.length<10){ if(msg){msg.style.color='var(--neg)';msg.textContent='Mindestens 10 Zeichen.';} return; }
  if(n!==c){ if(msg){msg.style.color='var(--neg)';msg.textContent='Passwörter stimmen nicht überein.';} return; }
  if(!currentUser||!currentUser.id){ if(msg){msg.textContent='Kein aktiver Benutzer.';} return; }
  try{
    await API.fetch('/users/'+encodeURIComponent(currentUser.id)+'/password',{method:'PUT',body:JSON.stringify({new_password:n})});
    if(currentUser) currentUser.must_change_password=0;
    try{cm('m-force-pw');}catch(e){}
    try{ if(typeof showAppSuccess==='function') showAppSuccess('Passwort gesetzt.',{title:'Erledigt'}); }catch(e){}
  }catch(e){ if(msg){msg.style.color='var(--neg)';msg.textContent=String(e.detail||e.message||'Fehler');} }
}
