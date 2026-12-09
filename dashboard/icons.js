/* Line icons drawn in the app so nothing loads from third-party sites at runtime. */
(function () {
  var CLOUD = "M14 34h20a8 8 0 0 0 1-15.9A11 11 0 0 0 13.6 20 7 7 0 0 0 14 34z";
  var HIGH = '<g transform="translate(0,-7)"><path d="' + CLOUD + '"/></g>';
  var SUN = '<circle cx="24" cy="24" r="8"/><path d="M24 6v5M24 37v5M6 24h5M37 24h5M11.3 11.3l3.5 3.5M33.2 33.2l3.5 3.5M11.3 36.7l3.5-3.5M33.2 14.8l3.5-3.5"/>';
  var MOON = '<path d="M34 28.5A13 13 0 0 1 19.5 14a13 13 0 1 0 14.5 14.5z"/>';
  var SMALL_SUN = '<circle cx="15" cy="15" r="5.5"/><path d="M15 3.5v3M3.5 15h3M6.9 6.9l2.1 2.1M23.1 6.9L21 9"/>';
  var SMALL_MOON = '<path d="M21 13.5A7.5 7.5 0 0 1 12.5 5 7.5 7.5 0 1 0 21 13.5z"/>';
  var LOW = '<g transform="translate(3,3)"><path d="' + CLOUD + '"/></g>';

  var P = {
    "clear": SUN,
    "clear-night": MOON,
    "partly": SMALL_SUN + LOW,
    "partly-night": SMALL_MOON + LOW,
    "cloud": '<path d="' + CLOUD + '"/>',
    "fog": HIGH + '<path d="M10 34h28M14 40h20"/>',
    "drizzle": HIGH + '<path d="M18 33v3M24 35v3M30 33v3"/>',
    "rain": HIGH + '<path d="M18 32l-2 8M25 32l-2 8M32 32l-2 8"/>',
    "snow": HIGH + '<path d="M17 34v.5M24 37v.5M31 34v.5M20.5 41v.5M27.5 41v.5" stroke-width="3.6"/>',
    "thunder": HIGH + '<path d="M25 30l-5 7h6l-3 7"/>',

    "coat": '<path d="M18 5l-8 6v29h8M30 5l8 6v29h-8M18 5c1.5 4 10.5 4 12 0M18 40h12M18 20v20M30 20v20M24 9v31M19 5l5 7 5-7"/>',
    "jacket": '<path d="M17 8l-9 5v19h8M31 8l9 5v19h-8M17 8c1.5 4 12.5 4 14 0M16 34h16M16 18v16M32 18v16M24 12v22"/>',
    "longsleeve": '<path d="M17 8L7 13v24h6V20M31 8l10 5v24h-6V20M17 8c2 4 12 4 14 0M13 20v20h22V20"/>',
    "tshirt": '<path d="M16 8L6 14l4 7 5-3v22h18V18l5 3 4-7-10-6c-2 4-14 4-16 0z"/>',
    "hat": '<path d="M10 30a14 14 0 0 1 28 0M8 30h32v8H8zM18 30v8M30 30v8"/><circle cx="24" cy="11" r="3.5"/>',
    "scarf": '<path d="M13 9c6 5 16 5 22 0v9c-6 5-16 5-22 0zM27 21.5V41h-8V21M19 35h8"/>',
    "gloves": '<path d="M17 42V29l-6-8a3 3 0 0 1 4.8-3.6L20 23V13a8 8 0 0 1 16 0v29zM17 36h19"/>',
    "umbrella": '<path d="M6 25a18 18 0 0 1 36 0zM24 25v13a4 4 0 0 1-8 0M24 7V4"/>',
    "windbreaker": '<path d="M6 18h22a5 5 0 1 0-5-5M6 26h30a5 5 0 1 1-5 5M6 34h13"/>',
    "sunglasses": '<path d="M4 19h40M8 19v6a6.5 6.5 0 0 0 13 0v-6M27 19v6a6.5 6.5 0 0 0 13 0v-6M21 23c2-1.5 4-1.5 6 0"/>',
    "suncream": '<path d="M14 18h14v22a3 3 0 0 1-3 3h-8a3 3 0 0 1-3-3zM17 18v-7h8v7M19 11V6h4v5M14 27h14"/><circle cx="37" cy="11" r="3.5"/><path d="M37 3.5v1.5M37 17v1.5M29.5 11H31M43 11h1.5"/>',

    "wind": '<path d="M6 18h22a5 5 0 1 0-5-5M6 26h30a5 5 0 1 1-5 5M6 34h13"/>',
    "sunrise": '<path d="M6 38h36M12 31a12 12 0 0 1 24 0M24 6v10M19 11l5-5 5 5"/>',
    "sunset": '<path d="M6 38h36M12 31a12 12 0 0 1 24 0M24 6v10M19 11l5 5 5-5"/>'
  };

  window.frameIcon = function (name) {
    var body = P[name] || P.cloud;
    return '<svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="2.2" ' +
      'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + body + "</svg>";
  };
})();
