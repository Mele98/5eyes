function switchSbTab(t){
  var tabs=['m','r'];
  tabs.forEach(function(x){
    var tab=document.getElementById('tab-'+x);
    var panel=document.getElementById('sb-tab-'+x);
    if(tab&&panel){
      var active=x===t;
      tab.style.background=active?'rgba(201,168,76,0.15)':'none';
      tab.style.borderBottomColor=active?'var(--g4)':'transparent';
      tab.style.color=active?'var(--g3)':'rgba(255,255,255,0.35)';
      panel.style.display=active?'block':'none';
    }
  });
}
function protokolliereEreignis(){
  var typ=document.querySelector('#m-ev select');
  var datum=document.querySelector('#m-ev input[type=date]');
  var typVal=typ?typ.value:'Ereignis';
  var datVal=datum?datum.value.replace(/-/g,''):new Date().toISOString().slice(0,10).replace(/-/g,'');
  // Generate .ics file
  var ics='BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Ares//Advisory Calendar//DE\r\nBEGIN:VEVENT\r\nUID:'+datVal+'-ares\r\nDTSTAMP:'+datVal+'T080000Z\r\nDTSTART:'+datVal+'T090000Z\r\nDTEND:'+datVal+'T100000Z\r\nSUMMARY:Ares Review: '+typVal+'\r\nDESCRIPTION:Ereignis-Trigger ausgeloest. Bitte Review-Gespraesch planen.\r\nCATEGORIES:Ares,Review,Compliance\r\nPRIORITY:1\r\nEND:VEVENT\r\nEND:VCALENDAR';
  var blob=new Blob([ics],{type:'text/calendar;charset=utf-8'});
  var a=document.createElement('a');
  a.href=URL.createObjectURL(blob);
  a.download='ares_trigger_'+datVal+'.ics';
  a.click();
  cm('m-ev');
  console.log('Ereignis protokolliert. Kalender-Export (.ics) heruntergeladen – in Outlook öffnen zum Importieren.');
}
