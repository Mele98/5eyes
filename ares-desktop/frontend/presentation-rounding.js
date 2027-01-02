// G7 -- gemeinsamer Rundungsformatter (Policy "ares-rounding/1") fuer die
// Classic-App. Eigenstaendiges Modul (STANDALONE_FRONTEND_MODULES), klassisches
// Skript ohne Abhaengigkeiten; global als window.AresRounding, in Node via
// module.exports (Vertragstests).
//
// Derselbe Vertrag ist in ares-backend/core/presentation_rounding.py (PDF)
// und reporting/src/lib/presentationRounding.ts (React) umgesetzt; alle drei
// lesen in ihren Tests denselben Golden-Vektor
// ares-backend/core/presentation_rounding_golden.json.
//
// Kurzfassung: exakte Dezimalarithmetik (BigInt), ROUND_HALF_UP symmetrisch
// (+12.25 -> +12.3, -12.25 -> -12.3), kein toFixed/Math.round auf Anzeige-
// werten; Zahlen werden ueber String(n) (kuerzeste Round-trip-Darstellung)
// gelesen. Auf 0 gerundete Werte ohne Vorzeichen. Apostroph U+0027 als
// Tausendertrennung. Keine Angabe -> U+2014, 0 bleibt 0. Typografie "screen"
// (App): Minus U+2212, U+00A0 vor "%"; "plain" (PDF): "-" und U+0020.
// Summenerhaltung: Largest Remainder, Gleichstand in Eingabereihenfolge
// (= kanonische Reihenfolge des Aufrufers).
(function (root, factory) {
  var api = factory();
  if (typeof module === 'object' && module && module.exports) module.exports = api;
  if (root) root.AresRounding = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';
  var POLICY_VERSION = 'ares-rounding/1';
  var NO_VALUE = '—';
  var CANONICAL_ASSET_CLASS_ORDER = ['equities', 'bonds', 'real_estate', 'alternatives', 'liquidity'];
  var TYPO = {
    plain: { minus: '-', pctSep: ' ' },
    screen: { minus: '−', pctSep: ' ' }
  };
  var CURRENCY_EXPONENTS = { CHF: 2, EUR: 2, USD: 2, GBP: 2, SEK: 2, NOK: 2, DKK: 2, CAD: 2, AUD: 2, JPY: 0 };
  var NUM_RE = /^([+-]?)(\d*)(?:\.(\d*))?(?:e([+-]?\d+))?$/i;
  var TEN = BigInt(10);
  var ZERO = BigInt(0);
  var ONE = BigInt(1);
  var TWO = BigInt(2);

  function glyphs(t) {
    var g = TYPO[t || 'screen'];
    if (!g) throw new Error('unbekannte Typografie: ' + t);
    return g;
  }
  function pow10(n) { var r = ONE; for (var i = 0; i < n; i++) r *= TEN; return r; }

  // Wert -> {neg, coef(BigInt >= 0), exp} oder null (= keine Angabe).
  function toDecimal(value) {
    if (value === null || value === undefined || typeof value === 'boolean') return null;
    if (typeof value === 'bigint') return { neg: value < ZERO, coef: value < ZERO ? -value : value, exp: 0 };
    var s;
    if (typeof value === 'number') {
      if (!isFinite(value)) return null;
      s = String(value);
    } else if (typeof value === 'string') {
      s = value.trim();
      if (!s) return null;
    } else if (value && typeof value === 'object' && typeof value.coef === 'bigint') {
      return value;
    } else {
      var n = Number(value);
      if (!isFinite(n)) return null;
      s = String(n);
    }
    var m = NUM_RE.exec(s);
    if (!m || (m[2] === '' && (m[3] === undefined || m[3] === ''))) return null;
    var frac = m[3] || '';
    var coef = BigInt((m[2] || '0') + frac);
    return { neg: m[1] === '-' && coef !== ZERO, coef: coef, exp: (m[4] ? parseInt(m[4], 10) : 0) - frac.length };
  }
  function scale(d, k) { return { neg: d.neg, coef: d.coef, exp: d.exp + k }; }

  // Half-up (vom Nullpunkt weg) auf `decimals` -> {neg, units} mit Wert units*10^-decimals.
  function roundUnits(d, decimals) {
    var shift = d.exp + decimals, units;
    if (shift >= 0) units = d.coef * pow10(shift);
    else {
      var p = pow10(-shift), q = d.coef / p, r = d.coef % p;
      units = (TWO * r >= p) ? q + ONE : q;
    }
    return { neg: d.neg && units !== ZERO, units: units };
  }
  function group(intDigits) { return intDigits.replace(/\B(?=(\d{3})+(?!\d))/g, "'"); }
  function digits(units, decimals) {
    var s = units.toString();
    if (decimals <= 0) return group(s);
    while (s.length <= decimals) s = '0' + s;
    return group(s.slice(0, s.length - decimals)) + '.' + s.slice(s.length - decimals);
  }
  function dec(v) { return v == null ? 0 : Number(v); }

  function formatDecimal(value, decimals, opts) {
    opts = opts || {};
    var d = toDecimal(value);
    if (!d) return NO_VALUE;
    var n = dec(decimals), r = roundUnits(d, n), body = digits(r.units, n);
    if (r.neg) return glyphs(opts.typography).minus + body;
    if (opts.signed && r.units !== ZERO) return '+' + body;
    return body;
  }
  function formatPercent(valuePct, decimals, opts) {
    opts = opts || {};
    var core = formatDecimal(valuePct, decimals == null ? 1 : decimals, opts);
    return core === NO_VALUE ? core : core + glyphs(opts.typography).pctSep + '%';
  }
  function formatPercentBps(bps, decimals, opts) {
    var d = toDecimal(bps);
    if (!d) return NO_VALUE;
    return formatPercent(scale(d, -2), decimals == null ? 1 : decimals, opts);
  }
  // H-318b A2/A4: Differenz zweier Quoten in Prozentpunkten (EINE Einheit, = PDF/React);
  // ppDifference: aus den ANGEZEIGTEN Quoten, damit die Zeile aufgeht.
  function formatPpBps(bps, decimals, opts) {
    var d = toDecimal(bps), n = decimals == null ? 1 : decimals;
    if (!d) return NO_VALUE;
    var t = opts && opts.typography;
    return formatDecimal(scale(d, -2), n, { typography: t, signed: true }) + glyphs(t).pctSep + 'Pp';
  }
  function formatPpDifferenceBps(aBps, bBps, decimals, opts) {
    var a = toDecimal(aBps), b = toDecimal(bBps), n = decimals == null ? 1 : decimals;
    if (!a || !b) return NO_VALUE;
    var ra = roundUnits(scale(a, -2), n), rb = roundUnits(scale(b, -2), n);
    var diff = (ra.neg ? -ra.units : ra.units) - (rb.neg ? -rb.units : rb.units);
    return formatPpBps({ neg: diff < ZERO, coef: diff < ZERO ? -diff : diff, exp: 2 - n }, n, opts);
  }
  // mcq4 (N1/N5): Spiegel von core.presentation_rounding._probability_units,
  // probability_bps/probability_pct/format_probability. DIREKT aus dem exakten p
  // (BigInt-Dezimalform), HALF_UP ohne Zwischenrundung; 0 < p < 1 geklemmt.
  function belowOne(d) { return d.exp < 0 && d.coef < pow10(-d.exp); }
  function probabilityUnits(p, digits) {
    var d = toDecimal(p);
    if (!d) return null;
    if (d.neg || d.coef === ZERO) return 0;
    var full = Math.pow(10, digits);
    if (!belowOne(d)) return full;
    var units = Number(roundUnits(scale(d, digits), 0).units);
    return Math.min(full - 1, Math.max(1, units));
  }
  function probabilityBps(p) { return probabilityUnits(p, 4); }
  function probabilityPct(p) { return probabilityUnits(p, 2); }
  // H-318c P2-5 (Bankpraxis): eine Wahrscheinlichkeit zeigt nie 100 % bzw. 0 %,
  // ausser exakt: >= 99.5 -> "> 99 %", ]0, 0.5] -> "< 1 %" (exakt, ohne Float-Vergleich).
  function formatProbabilityPct(valuePct, opts) {
    var d = toDecimal(valuePct);
    var sep = glyphs((opts || {}).typography).pctSep;
    if (d && !d.neg && d.coef !== ZERO) {
      var shift = d.exp + 1, whole, rest = false;
      if (shift >= 0) whole = d.coef * pow10(shift);
      else { var q = pow10(-shift); whole = d.coef / q; rest = d.coef % q !== ZERO; }
      var t995 = BigInt(995), t1000 = BigInt(1000), t5 = BigInt(5);
      if (whole >= t995 && whole < t1000) return '>' + sep + '99' + sep + '%';
      if (whole < t5 || (whole === t5 && !rest)) return '<' + sep + '1' + sep + '%';
    }
    return formatPercent(d || valuePct, 0, opts);
  }
  // DIE Anzeige einer Wahrscheinlichkeit 0..1 (= format_probability).
  function formatProbability(p, opts) {
    var d = toDecimal(p);
    if (!d) return NO_VALUE;
    if (d.neg || d.coef === ZERO) return formatProbabilityPct(0, opts);
    if (!belowOne(d)) return formatProbabilityPct(100, opts);
    return formatProbabilityPct(scale(d, 2), opts);
  }
  function currencyExponent(currency) {
    var c = String(currency || '').toUpperCase().trim();
    if (!(c in CURRENCY_EXPONENTS)) throw new Error('Minor-Unit-Exponent unbekannt: ' + currency);
    return CURRENCY_EXPONENTS[c];
  }
  // N-894-01: Ares speichert alle *_rappen-Felder mit Faktor 100 (auch JPY);
  // gelesen wird immer mit STORAGE_EXPONENT, angezeigt hoechstens mit den
  // ISO-Nachkommastellen (displayDecimals, JPY 0).
  var STORAGE_EXPONENT = 2;
  function displayDecimals(currency) { return minorExponent(currency); }
  function requireInt(v, what) {
    var n = v;
    if (typeof v === 'string') {
      if (!/^[+-]?\d+(\.0*)?$/.test(v.trim())) throw new Error(what + ': Ganzzahl erwartet');
      n = Number(v.trim());
    }
    if (typeof n !== 'number' || !isFinite(n) || Math.floor(n) !== n) throw new Error(what + ': Ganzzahl erwartet');
    return n;
  }
  function formatStoredAmount(rappen, currency, decimals, opts) {
    var unit = unitOf(currency);
    var shown = Math.min(decimals == null ? 0 : Number(decimals), displayDecimals(unit));
    return formatMoneyMinor(rappen, unit, STORAGE_EXPONENT, shown, opts);
  }
  function minorExponent(currency) {
    var c = String(currency || '').toUpperCase().trim();
    return c in CURRENCY_EXPONENTS ? CURRENCY_EXPONENTS[c] : 2;
  }
  function unitOf(currency) {
    var c = String(currency || '').toUpperCase().trim();
    if (!c) throw new Error('Währung ist Pflicht');
    return c;
  }
  function formatMoneyMinor(minor, currency, exponent, decimals, opts) {
    var unit = unitOf(currency), d = toDecimal(minor);
    if (!d) return NO_VALUE;
    var shown = decimals == null ? Number(exponent) : Number(decimals);
    return unit + ' ' + formatDecimal(scale(d, -Number(exponent)), shown, opts);
  }
  function formatSignedMoneyMinor(minor, currency, exponent, decimals, opts) {
    var unit = unitOf(currency), d = toDecimal(minor);
    if (!d) return NO_VALUE;
    var shown = decimals == null ? Number(exponent) : Number(decimals);
    var r = roundUnits(scale(d, -Number(exponent)), shown), body = digits(r.units, shown);
    if (r.units === ZERO) return unit + ' ' + body;
    return (r.neg ? glyphs(opts && opts.typography).minus : '+') + unit + ' ' + body;
  }
  function absGreaterEqualMillion(d) {
    // |d| >= 1'000'000 exakt.
    var shift = d.exp - 6;
    if (shift >= 0) return d.coef !== ZERO;
    return d.coef >= pow10(-shift);
  }
  function formatCompactAmount(major, opts) {
    var d = toDecimal(major);
    if (!d) return NO_VALUE;
    if (absGreaterEqualMillion(d)) return formatDecimal(scale(d, -6), 2, opts) + ' Mio.';
    return formatDecimal(d, 0, opts);
  }
  function formatMoneyCompactMinor(minor, currency, exponent, opts) {
    var unit = String(currency || '').toUpperCase().trim(), d = toDecimal(minor);
    if (!d) return NO_VALUE;
    return unit + ' ' + formatCompactAmount(scale(d, -Number(exponent)), opts);
  }

  // Largest Remainder. values: Werte in bps (>= 0); decimals: Prozent-Nachkommastellen;
  // targetDisplay: optionale Gruppensumme in Prozent (z. B. angezeigter Klassenwert).
  // Rueckgabe: Anzeigeeinheiten (BigInt) je Wert, Einheit = 10^-decimals Prozent.
  function apportionUnits(values, decimals, targetUnits) {
    var ds = (values || []).map(function (v) {
      var d = toDecimal(v);
      if (!d) throw new Error('Apportionierung braucht Werte');
      if (d.neg) throw new Error('Apportionierung nur für nicht-negative Gewichte');
      return scale(d, decimals - 2); // in Anzeigeeinheiten
    });
    var e = 0;
    ds.forEach(function (d) { if (d.exp < e) e = d.exp; });
    var p = pow10(-e), ints = ds.map(function (d) { return d.coef * pow10(d.exp - e); });
    var units = ints.map(function (v) { return v / p; });
    var rems = ints.map(function (v) { return v % p; });
    var sum = ints.reduce(function (a, b) { return a + b; }, ZERO);
    var target = targetUnits;
    if (target == null) target = roundUnits({ neg: false, coef: sum, exp: e }, 0).units;
    target = BigInt(target);
    var missing = target - units.reduce(function (a, b) { return a + b; }, ZERO);
    var withRem = rems.filter(function (r) { return r !== ZERO; }).length;
    if (missing < ZERO || missing > BigInt(withRem)) throw new Error('Ziel der Apportionierung unvereinbar');
    var order = units.map(function (_, i) { return i; }).sort(function (a, b) {
      if (rems[a] !== rems[b]) return rems[a] > rems[b] ? -1 : 1;
      return a - b;
    });
    for (var k = 0; BigInt(k) < missing; k++) units[order[k]] += ONE;
    return units;
  }
  function targetUnitsFromDisplay(targetDisplay, decimals) {
    if (targetDisplay == null) return null;
    var d = toDecimal(targetDisplay);
    if (!d) throw new Error('targetDisplay fehlt');
    return roundUnits(d, decimals).units;
  }
  function unitsToDecimal(u, decimals) { return { neg: false, coef: u, exp: -decimals }; }
  // -> Prozentwerte als Dezimalstrings ("33.4"), Summe erhalten.
  function apportionPercentBps(values, decimals, opts) {
    var n = decimals == null ? 1 : decimals;
    opts = opts || {};
    var units = apportionUnits(values, n, targetUnitsFromDisplay(opts.targetDisplay, n));
    return units.map(function (u) { return digits(u, n).replace(/'/g, ''); });
  }
  function formatApportionedPercentBps(values, decimals, opts) {
    var n = decimals == null ? 1 : decimals;
    opts = opts || {};
    var units = apportionUnits(values, n, targetUnitsFromDisplay(opts.targetDisplay, n));
    return units.map(function (u) { return formatPercent(unitsToDecimal(u, n), n, opts); });
  }
  // Betraege der Soll-Darstellung in ganzen Einheiten (identisch zu presentation_amounts
  // in core/presentation_rounding.py): Beratungsvermoegen/Strategiebasis Half-up,
  // Reserve = Differenz, Klassen = Largest Remainder der Basis nach Gewicht
  // (Gleichstand: groesseres Gewicht, dann Engine-Schluessel, dann Position).
  var ASSET_KEYS = { aktien: 'equities', equities: 'equities', obligationen: 'bonds', anleihen: 'bonds', bonds: 'bonds',
    immobilien: 'real_estate', real_estate: 'real_estate', 'real estate': 'real_estate', alternative: 'alternatives',
    alternativen: 'alternatives', alternatives: 'alternatives', liquiditaet: 'liquidity', 'liquidität': 'liquidity', liquidity: 'liquidity' };
  function assetClassKey(label) {
    var raw = String(label == null ? '' : label).trim();
    return ASSET_KEYS[raw.toLowerCase()] || raw;
  }
  function wholeUnits(minor, exponent) {
    var d = toDecimal(minor);
    if (!d) return ZERO;
    var r = roundUnits(scale(d, -Number(exponent == null ? 2 : exponent)), 0);
    return r.neg ? -r.units : r.units;
  }
  function splitLargestRemainder(total, weights, labels) {
    var clean = weights.map(function (w) { return BigInt(Math.max(0, requireInt(w, 'Gewicht'))); });
    var sum = clean.reduce(function (a, b) { return a + b; }, ZERO);
    total = BigInt(total);
    if (sum <= ZERO || total <= ZERO) return clean.map(function () { return ZERO; });
    var floors = clean.map(function (w) { return total * w / sum; });
    var rems = clean.map(function (w) { return total * w % sum; });
    var order = clean.map(function (_, i) { return i; }).sort(function (a, b) {
      if (rems[a] !== rems[b]) return rems[a] > rems[b] ? -1 : 1;
      if (clean[a] !== clean[b]) return clean[a] > clean[b] ? -1 : 1;
      var la = String(labels[a]), lb = String(labels[b]);
      if (la !== lb) return la < lb ? -1 : 1;
      return a - b;
    });
    var missing = total - floors.reduce(function (a, b) { return a + b; }, ZERO);
    for (var k = 0; BigInt(k) < missing; k++) floors[order[k]] += ONE;
    return floors;
  }
  function presentationAmounts(advisoryMinor, baseMinor, weights, labels, exponent) {
    var e = exponent == null ? STORAGE_EXPONENT : Number(exponent);
    var adv = Math.max(0, requireInt(advisoryMinor, 'Beratungsvermoegen'));
    var baseRaw = baseMinor == null ? adv : Math.max(0, requireInt(baseMinor, 'Strategiebasis'));
    var base = wholeUnits(Math.min(baseRaw, adv), e), advisory = wholeUnits(adv, e);
    var keys = (labels || []).map(assetClassKey);
    var buckets = base > ZERO ? splitLargestRemainder(base, weights || [], keys) : keys.map(function () { return ZERO; });
    var reserve = advisory - base;
    return { advisory: Number(advisory), base: Number(base), reserve: Number(reserve > ZERO ? reserve : ZERO),
      buckets: buckets.map(function (u) { return Number(u); }) };
  }
  function canonicalRank(key) {
    var i = CANONICAL_ASSET_CLASS_ORDER.indexOf(String(key || ''));
    return i < 0 ? CANONICAL_ASSET_CLASS_ORDER.length : i;
  }
  // N-894-02: Soll-Anteile einer Bucket-Liste ({asset_class,target_weight_bps})
  // gemeinsam apportionieren (kanonische Gleichstandsregel) -> Map asset_class ->
  // Anzeige (auch unter dem Engine-Schluessel). Gleiche Regel wie
  // allocation_pct_texts (PDF) und aaChartPrepare.
  function bucketPctMap(buckets, opts) {
    var list = (buckets || []).map(function (b, i) { return { b: b, i: i }; }).filter(function (x) {
      return x.b && Number(x.b.target_weight_bps) > 0;
    }).sort(function (x, y) {
      return (canonicalRank(assetClassKey(x.b.asset_class)) - canonicalRank(assetClassKey(y.b.asset_class))) || (x.i - y.i);
    });
    var out = {};
    if (!list.length) return out;
    var shown = formatApportionedPercentBps(list.map(function (x) { return Math.round(Number(x.b.target_weight_bps)); }), 1, opts);
    list.forEach(function (x, k) {
      out[String(x.b.asset_class)] = shown[k];
      out[assetClassKey(x.b.asset_class)] = shown[k];
    });
    return out;
  }
  // Unterklassen (Name -> bps, gleiche Namen summiert) auf den angezeigten
  // Klassenwert apportionieren; Rest "ohne Unterklasse" zuletzt, nicht ausgegeben.
  // Identisch zu apportion_sub_bps (Python).
  function subPctMap(classDisplay, subs, classBps, opts) {
    var agg = {};
    (subs || []).forEach(function (s) {
      var n = String(s && s.name != null ? s.name : ''), v = Math.round(Number(s && s.bps) || 0);
      if (n && v > 0) agg[n] = (agg[n] || 0) + v;
    });
    var names = Object.keys(agg).sort(function (a, b) { return a < b ? -1 : (a > b ? 1 : 0); });
    var out = {};
    if (!names.length) return out;
    var values = names.map(function (n) { return agg[n]; });
    var total = values.reduce(function (a, b) { return a + b; }, 0), klass = Math.round(Number(classBps) || 0);
    var target = null;
    if (total <= klass) {
      if (total < klass) values.push(klass - total);
      target = String(classDisplay || '').replace(/[^0-9.]/g, '');
    }
    var shown = formatApportionedPercentBps(values, 1, { typography: opts && opts.typography, targetDisplay: target });
    names.forEach(function (n, k) { out[n] = shown[k]; });
    return out;
  }
  // Anzeigeeinheiten (Zehntelprozent) je Klasse, gemeinsam apportioniert.
  function bucketUnitsMap(buckets) {
    var list = (buckets || []).map(function (b, i) { return { b: b, i: i }; }).filter(function (x) {
      return x.b && Number(x.b.target_weight_bps) > 0;
    }).sort(function (x, y) {
      return (canonicalRank(assetClassKey(x.b.asset_class)) - canonicalRank(assetClassKey(y.b.asset_class))) || (x.i - y.i);
    });
    var out = {};
    if (!list.length) return out;
    var units = apportionUnits(list.map(function (x) { return Math.round(Number(x.b.target_weight_bps)); }), 1, null);
    list.forEach(function (x, k) { out[assetClassKey(x.b.asset_class)] = Number(units[k]); });
    return out;
  }
  // Review-Zeile "IST x → SOLL y · Delta z": IST und SOLL je ueber alle Zeilen
  // apportioniert (wie Legende/PDF), Delta = Differenz der ANGEZEIGTEN Werte, damit
  // die Zeile in sich stimmt (Rohwert-Delta bleibt fachlich fuer Band-Pruefungen).
  // rows: [{assetKey|assetClass, currentWeightBps, targetWeightBps}].
  function istSollText(rows, key, opts) {
    var k = assetClassKey(key), ist = bucketUnitsMap((rows || []).map(function (r) {
      return { asset_class: r.assetKey || r.assetClass, target_weight_bps: r.currentWeightBps };
    })), soll = bucketUnitsMap((rows || []).map(function (r) {
      return { asset_class: r.assetKey || r.assetClass, target_weight_bps: r.targetWeightBps };
    }));
    var i = ist[k] || 0, s = soll[k] || 0, sc = function (u) { return { neg: u < 0, coef: BigInt(Math.abs(u)), exp: -1 }; };
    return 'IST ' + formatPercent(sc(i), 1, opts) + ' \u2192 SOLL ' + formatPercent(sc(s), 1, opts)
      + ' \u00b7 Delta ' + formatPpBps((i - s) * 10, 1, opts);
  }
  function presentationArtifact(raw, unit, display) {
    return { raw: raw, unit: unit, policy_version: POLICY_VERSION, display: display };
  }
  // Golden-Fall ausfuehren (gleiche Funktionsnamen wie Python/TS).
  function runCase(fn, args, typography) {
    var o = { typography: typography };
    switch (fn) {
      case 'number': return formatDecimal(args[0], args.length > 1 ? args[1] : 0, o);
      case 'signed_number': return formatDecimal(args[0], args.length > 1 ? args[1] : 0, { typography: typography, signed: true });
      case 'percent_bps': return formatPercentBps(args[0], args.length > 1 ? args[1] : 1, o);
      case 'signed_percent_bps': return formatPercentBps(args[0], args.length > 1 ? args[1] : 1, { typography: typography, signed: true });
      case 'pp_bps': return formatPpBps(args[0], args.length > 1 ? args[1] : 1, o);
      case 'pp_difference_bps': return formatPpDifferenceBps(args[0], args[1], args.length > 2 ? args[2] : 1, o);
      case 'percent': return formatPercent(args[0], args.length > 1 ? args[1] : 1, o);
      case 'probability_pct': return formatProbabilityPct(args[0], o);
      case 'probability': return formatProbability(args[0], o);
      case 'probability_units': return [String(probabilityPct(args[0])), String(probabilityBps(args[0]))];
      case 'money_minor': return formatMoneyMinor(args[0], args[1], args[2], args.length > 3 ? args[3] : null, o);
      case 'signed_money_minor': return formatSignedMoneyMinor(args[0], args[1], args[2], args.length > 3 ? args[3] : null, o);
      case 'money_compact_minor': return formatMoneyCompactMinor(args[0], args[1], args[2], o);
      case 'apportion_percent_bps': return formatApportionedPercentBps(args[0], args[1], { typography: typography, targetDisplay: args.length > 2 ? args[2] : null });
      case 'stored_amount': return formatStoredAmount(args[0], args[1], args.length > 2 ? args[2] : 0, o);
      case 'presentation_amounts': {
        var pa = presentationAmounts(args[0], args[1], args[2], args[3], args.length > 4 ? args[4] : 2);
        return [String(pa.advisory), String(pa.base), String(pa.reserve)].concat(pa.buckets.map(String));
      }
      case 'apportioned_sum': {
        var n = args.length > 1 ? args[1] : 1;
        var u = apportionUnits(args[0], n, null).reduce(function (a, b) { return a + b; }, ZERO);
        return formatPercent(unitsToDecimal(u, n), n, o);
      }
      default: throw new Error('unbekannte Golden-Funktion ' + fn);
    }
  }

  // H-375 F1 (mcq): Anzeige an die Praezision der Simulation (Policy
  // ares-mc-precision/1, Python core/mc_precision.py, Golden
  // core/mc_precision_golden.json). Rechenwerte bleiben ungerundet.
  function roundToStepMinor(value, step) {
    var v = Number(value || 0), s = Number(step || 0);
    if (!(s > 1)) return v;
    var sign = v < 0 ? -1 : 1;
    return sign * Math.floor((Math.abs(v) * 2 + s) / (2 * s)) * s;
  }
  var MC_SERIES = /^(target|current|total_target|total_current)_p(\d+)_series_rappen$/;
  var mcViews = typeof WeakMap === 'function' ? new WeakMap() : null;
  // Faecher-Reihen gerundet; jede Reihe traegt ihren Aufbrauch-Eintrag
  // (aresDepletion: Spalte und nicht sicher unterscheidbare Nachbarspalte).
  function mcDisplayView(mc) {
    var prec = mc && mc.display_precision;
    if (!prec) return mc;
    if (mcViews && mcViews.has(mc)) return mcViews.get(mc);
    var out = {};
    Object.keys(mc).forEach(function (key) {
      var m = MC_SERIES.exec(key), v = mc[key];
      // mcq2 (A1212 A3): VaR, CVaR, Volatilitaet, Drawdown >= 2 SE (Python display_kpi_bps).
      var kpiStep = prec.kpi_steps_bps && prec.kpi_steps_bps[key];
      if (kpiStep && typeof v === 'number') { out[key] = roundToStepMinor(v, kpiStep); return; }
      if (!m || !Array.isArray(v)) { out[key] = v; return; }
      var steps = (prec[m[1] + '_fan_steps_rappen'] || {})['p' + m[2]] || [];
      var rounded = v.map(function (x, c) { return roundToStepMinor(x, steps[c] || 0); });
      var dep = (prec[m[1] + '_depletion_columns'] || {})['p' + m[2]] || null;
      Object.defineProperty(rounded, 'aresDepletion', { value: dep, enumerable: false });
      out[key] = rounded;
    });
    if (mcViews) mcViews.set(mc, out);
    return out;
  }
  // mcq2 (A1212 A7): Tooltip-Betrag eines Faecher-Punkts in Rappen -- Zahl aus der
  // gerundeten Reihe (aresDisplay, Tausender), gezeichnet wird ungerundet (ctx.raw).
  function mcTooltipRappen(ds, ctx) {
    var i = ctx && ctx.dataIndex, shown = ds && ds.aresDisplay && ds.aresDisplay[i] != null ? ds.aresDisplay[i] : (ctx && ctx.raw);
    return Math.round(Number(shown || 0) * 100000);
  }
  function keepDepletion(from, to) {
    if (from && from.aresDepletion && Array.isArray(to)) Object.defineProperty(to, 'aresDepletion', { value: from.aresDepletion, enumerable: false });
    return to;
  }
  // Erste Spalte strikt unter null, Jahr wie die Faecher-Achse (Spalte c =
  // Ende Jahr label[c]-1); «2051/2052», wenn die Simulation das Jahr nicht
  // sicher vom Nachbarjahr unterscheidet.
  function mcDepletionYear(labels, series) {
    var axis = function (i) { var y = labels && labels[i] != null ? String(labels[i]).slice(0, 4) : null; return y && i ? String(y - 1) : y; };
    var entry = series && series.aresDepletion;
    // mcq2 (A1212 A4/A5): Spalte und unsicherer Bereich aus der ungerundeten
    // Simulation (Python core.depletion_display._precision_entry); ab drei
    // Jahren «JJJJ..JJJJ» (Text «zwischen JJJJ und JJJJ»).
    if (entry && isInt(entry.column) && isInt(entry.first) && isInt(entry.last) && entry.first <= entry.column && entry.column <= entry.last) {
      var y0 = axis(entry.first), y1 = axis(entry.last), yc = axis(entry.column);
      if (!yc) return null;
      // mcq3 (B4): Bereich am Horizont offen -> nur die belegte Untergrenze («nach JJJJ»,
      // Python core.depletion_display.depletion_span_text).
      if (entry.open_end === true) { var ya = axis(Math.max(0, entry.first - 1)); if (ya) return '>' + ya; }
      if (y0 && y1 && y0 !== y1) return Number(y1) - Number(y0) >= 2 ? y0 + '..' + y1 : y0 + '/' + y1;
      return yc;
    }
    for (var i = 0; i < (series || []).length; i++) {
      if (Number(series[i]) < 0) {
        var dep = series.aresDepletion, year = axis(i);
        if (year && dep && dep.column === i && dep.alt != null) {
          var other = axis(dep.alt);
          if (other && other !== year) return [year, other].sort().join('/');
        }
        return year;
      }
    }
    return null;
  }
  function isInt(v) { return typeof v === 'number' && isFinite(v) && Math.floor(v) === v; }
  function mcSpanText(year) {
    var y = String(year), k = y.indexOf('..');
    if (y.charAt(0) === '>') return 'nach ' + y.slice(1);
    if (k > 0) return 'zwischen ' + y.slice(0, k) + ' und ' + y.slice(k + 2);
    return y.indexOf('/') > 0 ? 'um ' + y : null;
  }
  function mcDepletionWhen(year) {
    return mcSpanText(year) || 'bis Ende ' + year;
  }
  function mcGapWhen(year) {
    return mcSpanText(year) || 'ab ' + year;
  }
  return {
    POLICY_VERSION: POLICY_VERSION,
    NO_VALUE: NO_VALUE,
    CANONICAL_ASSET_CLASS_ORDER: CANONICAL_ASSET_CLASS_ORDER.slice(),
    CURRENCY_EXPONENTS: CURRENCY_EXPONENTS,
    toDecimal: toDecimal,
    formatDecimal: formatDecimal,
    formatPercent: formatPercent,
    formatPercentBps: formatPercentBps,
    probabilityBps: probabilityBps,
    probabilityPct: probabilityPct,
    formatProbabilityPct: formatProbabilityPct,
    formatProbability: formatProbability,
    formatPpBps: formatPpBps,
    formatPpDifferenceBps: formatPpDifferenceBps,
    currencyExponent: currencyExponent,
    minorExponent: minorExponent,
    STORAGE_EXPONENT: STORAGE_EXPONENT,
    displayDecimals: displayDecimals,
    formatStoredAmount: formatStoredAmount,
    formatMoneyMinor: formatMoneyMinor,
    formatSignedMoneyMinor: formatSignedMoneyMinor,
    formatCompactAmount: formatCompactAmount,
    formatMoneyCompactMinor: formatMoneyCompactMinor,
    apportionUnits: apportionUnits,
    apportionPercentBps: apportionPercentBps,
    formatApportionedPercentBps: formatApportionedPercentBps,
    canonicalRank: canonicalRank,
    assetClassKey: assetClassKey,
    presentationAmounts: presentationAmounts,
    bucketPctMap: bucketPctMap,
    bucketUnitsMap: bucketUnitsMap,
    istSollText: istSollText,
    subPctMap: subPctMap,
    presentationArtifact: presentationArtifact,
    roundToStepMinor: roundToStepMinor,
    mcDisplayView: mcDisplayView,
    keepDepletion: keepDepletion,
    mcTooltipRappen: mcTooltipRappen,
    mcDepletionYear: mcDepletionYear,
    mcGapWhen: mcGapWhen,
    mcDepletionWhen: mcDepletionWhen,
    runCase: runCase
  };
});
