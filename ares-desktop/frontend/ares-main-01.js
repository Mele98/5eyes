// Roadmap #74: Dark-Mode-Praeferenz SOFORT setzen, bevor irgendetwas gerendert
// wird -- so weit oben wie moeglich in <body>, damit kein Hell/Dunkel-
// Flackern (FOUC) beim Start auftritt. Persistenz-Key und Logik siehe
// THEME_STORAGE_KEY/applyTheme() weiter unten; dieses Inline-Script dupliziert
// bewusst nur das Minimum (Storage-Key lesen + Attribut setzen), damit es
// synchron und ohne Warten auf den Rest des Skripts laeuft.
(function(){
  try{
    var v=localStorage.getItem('ares.theme');
    if(v==='dark'||v==='light')document.documentElement.dataset.theme=v;
  }catch(e){}
})();
// HUD-Polish (2026-08-02): analog zum Dark-Mode-Vorbild oben -- die
// Presentation-Mode-Praeferenz (Wealthmanagement/Consulting-"Maske") wird
// ebenfalls SOFORT gesetzt, damit data-wm-only-Elemente nicht erst sichtbar
// aufblitzen und dann verschwinden. Persistenz-Key/Logik siehe
// PRESENTATION_MODE_STORAGE_KEY/applyPresentationMode() weiter unten.
(function(){
  try{
    var v=localStorage.getItem('ares.presentation_mode');
    if(v==='consulting'||v==='wealthmanagement')document.documentElement.dataset.presentationMode=v;
  }catch(e){}
})();
