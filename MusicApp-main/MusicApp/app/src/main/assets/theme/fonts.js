/* =====================================================================
   FONTS  -  the list the app shows in Settings > Advanced settings > Fonts, and the on/off switches.
   (Which font goes where is in fonts.css; the font files are in MusicApp/app/fonts/.)
   ===================================================================== */
window.FONTS={
  cats:[
    {id:'header',  label:'Header Font',        fallback:'accent', where:'Tab names, page titles'},
    {id:'accent',  label:'Accent Font',        fallback:'default',where:'Search, Date added, counts, everything else'},
    {id:'album',   label:'Album Font',         fallback:'accent', where:'Album and playlist names'},
    {id:'song',    label:'Song Title Font',    fallback:'accent', where:'Titles of the songs'},
    {id:'artist',  label:'Artist Font',        fallback:'accent', where:'Artist names'},
    {id:'settings',label:'Settings Font',      fallback:'accent', where:'Settings, folders, pop-ups from Settings'},
    {id:'quick',   label:'Quick Options Font', fallback:'accent', where:'The + menu (Quick rename, Update albums ...)'}
  ],
  /* the ones the user switched off in the app (to compare with the fallback) */
  off:function(){try{return JSON.parse(localStorage.getItem('fontsoff')||'[]')}catch(e){return[]}},
  set:function(id,on){var o=FONTS.off().filter(function(x){return x!==id});if(!on)o.push(id);try{localStorage.setItem('fontsoff',JSON.stringify(o))}catch(e){}FONTS.apply()},
  apply:function(){var r=document.documentElement.style,o=FONTS.off();
    FONTS.cats.forEach(function(c){if(o.indexOf(c.id)>=0)r.setProperty('--font-'+c.id,'var(--font-'+c.fallback+')');else r.removeProperty('--font-'+c.id)})}
};
FONTS.apply();
