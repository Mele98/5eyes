function openForcePasswordChange(){ try{ om('m-force-pw'); }catch(e){} var n=document.getElementById('fpw-new'); if(n)n.focus(); }
async function doForcePasswordChange(){
  var nEl=document.getElementById('fpw-new'), cEl=document.getElementById('fpw-confirm'), msg=document.getElementById('fpw-msg');
  var n=String((nEl&&nEl.value)||''), c=String((cEl&&cEl.value)||'');
  function fail(t){ if(msg){msg.style.color='var(--neg)';msg.textContent=t;} }
  if(n.length<10) return fail('Mindestens 10 Zeichen.');
  if(n!==c) return fail('Passwörter stimmen nicht überein.');
  if(!currentUser||!currentUser.id) return fail('Kein aktiver Benutzer.');
  try{ await API.fetch('/users/'+encodeURIComponent(currentUser.id)+'/password',{method:'PUT',body:JSON.stringify({new_password:n})}); }
  catch(e){ return fail(String(e.detail||e.message||'Fehler')); }
  currentUser.must_change_password=0;
  try{cm('m-force-pw'); if(typeof showAppSuccess==='function') showAppSuccess('Passwort gesetzt.',{title:'Erledigt'});}catch(e){}
  try{ await initApp(); }catch(e){ console.error('[ares] init:',e); } try{ await enforce2faGate(); }catch(e){} // K-47
}
