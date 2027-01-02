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

  function wall(p){ return p.day + '.' + p.month + '.' + p.year + ', ' + p.hour + ':' + p.minute; }

  // Abstand der Ortszeit zu UTC in Minuten (Winter 60, Sommer 120).
  function offsetMinutes(d){
    var p = zurichParts(d);
    var asUtc = Date.UTC(Number(p.year), Number(p.month) - 1, Number(p.day), Number(p.hour), Number(p.minute));
    return (asUtc - Math.floor(d.getTime() / 60000) * 60000) / 60000; // beide Werte sind ganze Minuten
  }
  function offsetLabel(minutes){
    var a = Math.abs(minutes), h = Math.floor(a / 60), m = a % 60;
    return 'UTC' + (minutes < 0 ? '-' : '+') + h + (m ? ':' + (m < 10 ? '0' : '') + m : '');
  }

  // Codex H-284 Runde 2 / H-287 (Auflage P2-7): bei der Rueckstellung auf Winterzeit
  // tragen zwei UTC-Zeitpunkte dieselbe Ortszeit (02:00-02:59). Genau dann nennt die
  // Anzeige den Abstand zu UTC, sonst waeren zwei Protokollzeilen nicht unterscheidbar.
  function isRepeatedHour(d){
    var mine = wall(zurichParts(d));
    return wall(zurichParts(new Date(d.getTime() - 3600000))) === mine
      || wall(zurichParts(new Date(d.getTime() + 3600000))) === mine;
  }

  // "14.12.2026, 00:30", in der doppelten Stunde "25.10.2026, 02:30 (UTC+2)"; null = nicht lesbar.
  function dateTime(value){
    var d = parseUtc(value);
    if (!d) return null;
    var text = wall(zurichParts(d));
    return isRepeatedHour(d) ? text + ' (' + offsetLabel(offsetMinutes(d)) + ')' : text;
  }

  // Fuer Audit-Details: UTC-Zeitpunkt und Abstand, {utc:'2026-10-25T00:30:00Z', offset:'UTC+2'} oder null.
  function utcDetail(value){
    var d = parseUtc(value);
    if (!d) return null;
    return {utc: d.toISOString().replace(/\.\d{3}Z$/, 'Z'), offset: offsetLabel(offsetMinutes(d))};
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

  // pk69h (A1182e P3-9): Zuercher Kalendertag "JJJJ-MM-TT" eines Zeitpunkts
  // (Vorgabe: jetzt), nie das UTC-Datum (toISOString); null = nicht lesbar.
  function isoDay(value){
    var d = value == null ? new Date() : parseUtc(value);
    if (!d) return null;
    var p = zurichParts(d);
    return p.year + '-' + p.month + '-' + p.day;
  }

  window.AresLocalTime = {ZONE: ZONE, parseUtc: parseUtc, dateTime: dateTime, date: date, utcDetail: utcDetail,
    isoDay: isoDay};
})();
