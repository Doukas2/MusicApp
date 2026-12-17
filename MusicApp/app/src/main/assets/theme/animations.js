/* =====================================================================
   ANIMATION NUMBERS  -  change a number, rebuild, done.
   (The animations themselves are in animations.css; pop-up looks are in popups.css.)
   ===================================================================== */
window.ANIM={

  /* ---- SWIPING BETWEEN TABS (always on, even when Animations is switched off) ---- */
  swipe:{
    startAt:0.8,        // the page that is leaving starts to shrink + fade when it is 80% of the way out
    scale:0.95,         // ... and ends at 95% of its size ...
    opacity:0.8,        // ... and 80% opacity (the page that arrives goes the other way, 95% -> 100%)
    commitAt:0.33,      // let go after dragging this far (33% of the screen width) and the tab changes
    flickSpeed:0.45,    // ... or flick faster than this (pixels per millisecond) and the tab changes
    edgeResistance:0.3, // on the first / last tab the page only follows the finger this much (0 = not at all)
    lockDistance:10,    // pixels the finger must travel before the app decides "sideways" or "down"
    settleMs:340,       // how long the page takes to slide into place when Animations is ON
    settleFastMs:150    // ... and when Animations is OFF (quick, but still smooth)
  },

  /* ---- SONGS SLIDING IN after you switch tab (only when Animations is on) ---- */
  rows:{
    windowMs:1500,      // only during the first 1.5 seconds after switching tab (scrolling fast in that time shows the rest sliding in too)
    staggerMs:28,       // delay between one song and the next
    maxDelayMs:420      // the delay never gets longer than this
  },

  /* ---- THE TOP BAR (tabs + search) hiding while you scroll down, coming back when you scroll up ---- */
  topbar:{
    hideAfter:24,       // scroll down this many pixels (in one go) and the bar slides away
    showAfter:12,       // scroll up this many pixels and it slides back (smaller = comes back faster)
    minScroll:60,       // the bar never hides while you are within the first 60 pixels of the list
    lockMs:220          // the bar ignores scrolling for this long while it is moving (keeps it from flickering)
  },

  /* ---- SWITCHING SONGS while the song panel is open (only when Animations is on) ---- */
  songSwitch:{
    on:true,            // false = no effect
    ms:300,             // how long it takes (quick)
    blur:6,             // how blurry the moving song gets (pixels, 0 = not blurry)
    travel:1            // how far it moves, as a part of the panel height (1 = a full panel, 0.5 = half)
  },

  /* ---- THE WELCOME POP-UP (the first time the app opens) ---- */
  welcome:{
    alwaysShow:false,   // true = show it every time the app opens (handy while you are tweaking its look)
    confetti:true,
    confettiAtMs:1000,  // the confetti starts after 1 second ...
    closeAtMs:3000      // ... and the pop-up drops away after 3 seconds
  }
};
