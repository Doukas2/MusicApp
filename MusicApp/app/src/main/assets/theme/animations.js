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
    settleMs:440,       // how long the page takes to slide into place when Animations is ON
    settleFastMs:150    // ... and when Animations is OFF (quick, but still smooth)
  },

  /* ---- SONGS SLIDING IN after you switch tab (only when Animations is on) ---- */
  rows:{
    windowMs:1500,      // only during the first 1.5 seconds after switching tab (scrolling fast in that time shows the rest sliding in too)
    staggerMs:28,       // delay between one song and the next
    maxDelayMs:420      // the delay never gets longer than this
  },

  /* ---- THE TOP BAR (tabs + search): it follows your finger while you scroll ---- */
  topbar:{
    follow:1,           // 1 = the bar moves exactly as fast as the list (2 = twice as fast, 0.5 = half as fast)
    showIfVisible:0.5,  // let go with at least this much of the bar visible and it opens fully; with less it hides
    tabBarMs:600,       // how long the top bar takes to grow / shrink when you change tab
    settleMs:110,       // how long after you stop scrolling before it finishes opening / hiding
    snapMs:220          // how long that last slide takes
  },

  /* ---- SWITCHING SONGS while the song panel is open (only when Animations is on) ---- */
  songSwitch:{
    on:true,            // false = no effect
    ms:240,             // how long it takes (quick)
    blur:6,             // how blurry the moving song gets (pixels, 0 = not blurry)
    travel:1,           // how far it moves, as a part of the panel height (1 = a full panel, 0.5 = half)
    lines:9,            // how many speed lines (0 = none)
    lineOpacity:0.5     // how visible they are (0 to 1)
  },

  /* ---- THE WELCOME POP-UP (the first time the app opens) ---- */
  welcome:{
    alwaysShow:false,   // true = show it every time the app opens (handy while you are tweaking its look)
    confetti:true,
    confettiAtMs:1000,  // the confetti starts after 1 second ...
    closeAtMs:3000      // ... and the pop-up drops away after 3 seconds
  }
};
