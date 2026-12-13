/**
 * P2-7 (H-284): Zeitpunkte in Ortszeit anzeigen (Europe/Zurich, Sommerzeit korrekt).
 *
 * Der Server speichert UTC (ISO mit "Z" oder, aelter, ohne Zonenangabe). Die
 * Anzeige rechnete bisher mit der Zone des Rechners bzw. schnitt den UTC-Text ab
 * (2026-12-13T23:30Z erschien als 13.12. statt 14.12., 10:00Z als 10:00 statt
 * 11:00). Hier: immer Europe/Zurich, unabhaengig von der Rechnerzone; ein reines
 * Kalenderdatum (JJJJ-MM-TT) bleibt unveraendert.
 */
(function(){
  'use strict';
  var ZONE = 'Europe/Zurich';
  var NAIVE = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)$/;
  var DATE_ONLY = /^(\d{4})-(\d{2})-(\d{2})$/;
  var formatter = null;

  function parseUtc(value){
    if (value == null || value === '') return null;
    if (value instanceof Date) return isNaN(value.getTime()) ? null : value;
    var text = String(value).trim();
    var m = NAIVE.exec(text);
    if (m) text = m[1] + 'T' + m[2] + 'Z';
    else if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(text)) return null;
    var d = new Date(text);
    return isNaN(d.getTime()) ? null : d;
  }

  function zurichParts(d){
    if (!formatter) {
      formatter = new Intl.DateTimeFormat('de-CH', {timeZone: ZONE, year: 'numeric', month: '2-digit',
        day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
    }
    var out = {};
    formatter.formatToParts(d).forEach(function(p){ out[p.type] = p.value; });
    return out;
  }

  // "14.12.2026, 00:30" oder null (nicht lesbar).
  function dateTime(value){
    var d = parseUtc(value);
    if (!d) return null;
    var p = zurichParts(d);
    return p.day + '.' + p.month + '.' + p.year + ', ' + p.hour + ':' + p.minute;
  }

  // "14.12.2026" oder null; ein reines Kalenderdatum wird nicht verschoben.
  function date(value){
    var m = DATE_ONLY.exec(String(value == null ? '' : value).trim());
    if (m) return m[3] + '.' + m[2] + '.' + m[1];
    var d = parseUtc(value);
    if (!d) return null;
    var p = zurichParts(d);
    return p.day + '.' + p.month + '.' + p.year;
  }

  window.AresLocalTime = {ZONE: ZONE, parseUtc: parseUtc, dateTime: dateTime, date: date};
})();
