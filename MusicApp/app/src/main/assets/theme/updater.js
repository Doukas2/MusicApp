/* =====================================================================
   UPDATES  -  the app looks at your GitHub repository EVERY time it opens, and installs a newer build.
   - The update screen cannot be closed or skipped (no Cancel, tapping outside does nothing, Back does nothing).
     The one exception: while you are in the Settings tab it can be closed (Later / tap outside), and it comes back
     as soon as you leave Settings.
   - It only appears when you are not busy (not renaming, editing, selecting, typing, or in a pop-up / page).
   - No internet: it waits, and checks again by itself as soon as the phone is online.
   (The checking and downloading is done by the app's engine, the installing by Android.)
   ===================================================================== */
window.UPDATER=(function(){
  var busy=false,downloading=false,pend=null,locked=false,canDismiss=false,snooze=false,waitPath='',tmr=0,retryT=0,lastCheck=0,lastTouch=0;
  function g(id){return document.getElementById(id)}
  function inApp(){return !!(window.Android&&window.Android.installApk)}
  function get(k,d){try{var v=localStorage.getItem(k);return v==null?d:v}catch(e){return d}}
  function put(k,v){try{localStorage.setItem(k,v)}catch(e){}}
  function repo(){return get('updRepo','').trim()}   /* empty = the app's own default (set by the GitHub workflow) */
  /* the access token (only needed for a PRIVATE repository) is kept by the Android app, not in the page */
  function token(){try{if(window.Android&&Android.getUpdateToken)return Android.getUpdateToken()||''}catch(e){}return get('updTok','')}
  function saveToken(t){try{if(window.Android&&Android.setUpdateToken){Android.setUpdateToken(t);return}}catch(e){}put('updTok',t)}
  function params(){return{repo:repo(),token:token()}}
  function mb(n){return n?(n/1048576).toFixed(1)+' MB':''}
  function sleep(ms){return new Promise(function(r){setTimeout(r,ms)})}
  function inSettings(){try{return tab===3&&!page}catch(e){return false}}

  /* ---- our own pop-up (the normal pop-ups can be closed by tapping outside; this one only when allowed) ---- */
  function ov(){var m=g('updmd');
    if(!m){m=document.createElement('div');m.className='md';m.id='updmd';m.style.zIndex=10000;m.innerHTML='<div class="cd" id="updcd"></div>';
      (g('ph')||document.body).appendChild(m);m.addEventListener('click',function(e){if(e.target===m&&canDismiss)hide()})}
    return m}
  function view(h,cb,dismissable){canDismiss=!!dismissable;locked=!dismissable;var m=ov();m.style.display='flex';g('updcd').innerHTML=h;if(cb)cb()}
  function hide(){var m=g('updmd');if(m)m.style.display='none';locked=false;canDismiss=false}
  function title(t){return '<div style="font-size:18px;font-weight:500">'+t+'</div>'}
  function text(t){return '<div style="color:var(--muted2);margin-top:10px;line-height:1.45">'+t+'</div>'}
  function one(label){return '<div style="display:flex;justify-content:center;margin-top:18px"><button class="bsv" id="u2" style="min-width:160px">'+label+'</button></div>'}
  function two(a,b){return '<div style="display:flex;gap:10px;margin-top:18px"><button class="bc" id="u1" style="flex:1">'+a+'</button><button class="bsv" id="u2" style="flex:1">'+b+'</button></div>'}
  function note(t){view(title('Update')+text(t)+one('OK'),function(){g('u2').onclick=hide},true)}

  /* the Android Back button must not get around the update screen */
  window.addEventListener('load',function(){var ob=window.androidBack;window.androidBack=function(){if(locked)return true;return ob?ob():false}});

  /* ---- is the person busy? (then the update waits) ---- */
  ['touchstart','pointerdown','keydown','input'].forEach(function(n){document.addEventListener(n,function(){lastTouch=Date.now()},true)});
  function shown(id){var e=g(id);return !!(e&&e.style.display&&e.style.display!=='none')}
  function idle(){
    try{if(typeof page!=='undefined'&&page)return false}catch(e){}
    try{if(typeof msOn!=='undefined'&&msOn)return false}catch(e){}
    var ids=['md','md2','mn','fp','pn','pg','bar','rb','xb','mb','eb','pk'];
    for(var i=0;i<ids.length;i++)if(shown(ids[i]))return false;
    var a=document.activeElement;if(a&&(/^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName)||a.isContentEditable))return false;
    if(Date.now()-lastTouch<2500)return false;
    return true}

  /* ---- ask the engine whether GitHub has a newer build ---- */
  async function check(manual){
    if(busy||downloading||locked)return null;busy=true;lastCheck=Date.now();
    var r=await api('/api/update_check',params());busy=false;
    if(r.error){
      if(manual)note(esc(r.error));
      else if(r.offline||/reach its server/i.test(r.error))waitForNet();
      return r}
    if(r.available){pend=r;if(manual){snooze=false;offer(true)}else schedule();return r}
    pend=null;
    if(manual){
      if(!r.known)note('The newest build on GitHub has no version number yet. It gets one the next time the workflow builds the app.');
      else toast('You have the newest version ('+(r.currentName||r.current)+')')}
    return r}

  /* no internet: try again when the phone says it is online, and every few seconds as a back-up */
  function waitForNet(){clearTimeout(retryT);retryT=setTimeout(function(){if(!pend)check(false)},8000)}
  window.addEventListener('online',function(){clearTimeout(retryT);if(!pend)setTimeout(function(){check(false)},500)});

  /* an update is known: show it as soon as the person is not busy */
  function schedule(){clearTimeout(tmr);tmr=setTimeout(tick,500)}
  function tick(){
    if(!pend||locked||downloading)return;
    if(snooze){if(inSettings()){tmr=setTimeout(tick,1500);return}snooze=false}
    if(idle())offer(false);else tmr=setTimeout(tick,1500)}

  function offer(manual){
    var r=pend;if(!r)return;var soft=manual||inSettings();
    view(title('Update available')+text('Version '+esc(r.latestName||r.latest)+' is ready. You have '+esc(r.currentName||r.current)+'.')+
      (r.size?'<div style="color:var(--muted);font-size:13px;margin-top:6px">'+mb(r.size)+'</div>':'')+(soft?two('Later','Update now'):one('Update now')),
      function(){if(soft)g('u1').onclick=function(){hide();snooze=true;schedule()};g('u2').onclick=function(){run(soft)}},soft)}

  /* ---- download, then hand it to Android ---- */
  function fail(t,soft){view(title('Update did not work')+text(esc(t))+(soft?two('Close','Try again'):one('Try again')),
    function(){if(soft)g('u1').onclick=function(){hide();snooze=true;schedule()};g('u2').onclick=function(){run(soft)}},soft)}
  async function run(soft){
    if(!inApp()){note('Updating only works inside the Re-tag app.');return}
    downloading=true;
    view(title('Downloading update')+'<div id="updtxt" style="color:var(--muted2);margin-top:10px">Starting...</div><div style="height:8px;border-radius:4px;background:var(--background);overflow:hidden;margin-top:14px"><div id="updbar" style="height:100%;width:0;background:var(--accent);transition:width .3s"></div></div>',null,false);
    var s=await api('/api/update_download',params());
    if(s.error){downloading=false;fail(s.error,soft);return}
    for(;;){
      await sleep(350);s=await api('/api/update_status',{});
      if(s.error&&!s.state){downloading=false;fail(s.error,soft);return}
      if(s.state!=='downloading')break;
      var t=g('updtxt'),b=g('updbar');
      if(t)t.textContent=s.total?mb(s.done)+' of '+mb(s.total):mb(s.done);
      if(b&&s.total)b.style.width=Math.min(100,s.done*100/s.total)+'%'}
    downloading=false;
    if(s.state!=='done'){fail(s.error||'The download failed. Check the internet connection.',soft);return}
    after(s.path,soft)}

  /* hand the file to Android. If Android first needs the "install apps" permission, wait here and carry on by itself when you come back */
  function after(path,soft){
    var res='';try{res=String(Android.installApk(path))}catch(e){res='error: '+e}
    if(res==='ok'){waitPath='';
      /* nothing to press: Android installs it (on newer phones without any question once Re-tag has installed an update itself).
         Only if nothing happens for a while - for example you closed Android's question - does a button appear. */
      view(title('Installing the update')+text('One moment. Re-tag will restart by itself.')+'<div id="updre" style="display:flex;justify-content:center;margin-top:18px"></div>',function(){
        setTimeout(function(){var h=g('updre');if(h&&g('updmd')&&g('updmd').style.display==='flex'&&/Installing/.test(g('updcd').textContent)){h.innerHTML='<button class="bsv" id="u2" style="min-width:160px">Install</button>';g('u2').onclick=function(){after(path,soft)}}},20000)},false)}
    else if(res==='permission'){waitPath=path;
      view(title('One thing first')+text('Android needs your OK once: in the screen that just opened, allow Re-tag to install apps, then press Back. The update continues by itself.')+one('Open that screen again'),function(){g('u2').onclick=function(){after(path,soft)}},false)}
    else{waitPath='';fail(res.replace(/^error:\s*/,''),soft)}}

  /* ---- Settings > Advanced settings > Updates ---- */
  function info(){return api('/api/update_status',{})}
  function section(i){
    var v=i&&i.versionName?i.versionName:'',has=!!token();
    return '<div class="sh" style="margin-top:18px">Updates</div><div class="s" style="margin:4px 0 8px">'+(v?'Installed version: '+esc(v):'Installed version: unknown')+'</div>'+
      '<button class="bt" id="updchk" style="width:100%;margin-top:8px">Check for updates now</button>'+
      '<input class="in" id="updrepo" autocomplete="off" spellcheck="false" placeholder="owner/repository" value="'+esc(repo()||(i&&i.repo)||'')+'" style="margin-top:8px">'+
      '<input class="in" id="updtok" type="password" autocomplete="off" placeholder="Access token (private repositories only)" value="'+(has?'\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022':'')+'" style="margin-top:8px">'+
      '<div class="nt">The app checks for a newer version every time it opens, and installs it for you. The repository and the token are only needed if you use a private GitHub repository (a read-only fine-grained token for just that repository).</div>'}
  function bind(root){
    var rp=root.querySelector('#updrepo'),tk=root.querySelector('#updtok'),dots=/^\u2022+$/;
    var saveRepo=function(){put('updRepo',rp.value.trim())},saveTok=function(){var v=tk.value.trim();if(!dots.test(v))saveToken(v)};
    rp.onchange=saveRepo;tk.onchange=saveTok;tk.onfocus=function(){if(dots.test(tk.value))tk.value=''};
    root.querySelector('#updchk').onclick=function(){saveRepo();saveTok();var m=g('md');if(m)m.style.display='none';check(true)}}

  /* ---- when the app opens (straight away), and when you come back to it ---- */
  function start(){
    if(inApp())check(false);
    document.addEventListener('visibilitychange',function(){
      if(document.hidden||!inApp())return;
      if(waitPath){var p=waitPath,ok=true;try{if(Android.canInstallApps)ok=!!Android.canInstallApps()}catch(e){}
        if(ok)setTimeout(function(){if(waitPath===p)after(p,false)},400);return}
      if(pend&&!locked&&!downloading){schedule();return}
      if(!busy&&!pend&&Date.now()-lastCheck>120000)check(false)})}
  window.addEventListener('load',start);
  return{check:check,info:info,section:section,bind:bind,start:start}
})();
