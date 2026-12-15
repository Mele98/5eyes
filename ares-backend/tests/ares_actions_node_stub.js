/* H-226 B3c: fuer Node-Testharnesse, die Monolith-Funktionen ohne die Browser-
 * Module ausfuehren. Erzeugtes HTML ruft xCall() (in der App aus
 * ares-actions.js) -- hier dieselbe Erzeugung. Per NODE_OPTIONS=--require
 * (tests/conftest.py). */
if (typeof globalThis.xCall === 'undefined') {
  (function () {
    function Ref(name) { this.name = name; }
    function esc(t) {
      return t.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/'/g, '&#39;')
        .replace(/</g, '&lt;').replace(/>/g, '&gt;');
    }
    globalThis.xCall = function (name) {
      var args = [];
      for (var i = 1; i < arguments.length; i++) {
        var a = arguments[i];
        args.push(a instanceof Ref ? a.name : (a === undefined ? 'null' : JSON.stringify(a)));
      }
      return esc(name + '(' + args.join(',') + ')');
    };
    globalThis.xCall.ref = function (name) { return new Ref(name); };
  })();
}
