/* =====================================================================
   UPDATES  -  the app looks at your GitHub repository when it opens, and offers a newer build.
   (The GitHub workflow publishes every build as the release "latest" with its version number in the notes;
    the checking and downloading is done by the app's engine, the installing by Android.)
   Settings are in Settings > Advanced settings > Updates.
   ===================================================================== */
window.UPDATER=(function(){
  var busy=false,last=0,askedFor=0;
  function inApp(){return !!(window.Android&&window.Android.installApk)}
  function get(k,d){try{var v=localStorage.getItem(k);return v==null?d:v}catch(e){return d}}
  function put(k,v){try{localStorage.setItem(k,v)}catch(e){}}
  function repo(){return get('updRepo','').trim()}   /* empty = the app's own default (UPD_REPO in the engine) */
  function auto(){return get('updAuto','1')!=='0'}
  /* the access token (only needed for a private repository) is kept by the Android app, not in the page */
  function token(){try{if(window.Android&&Android.getUpdateToken)return Android.getUpdateToken()||''}catch(e){}return get('updTok','')}
  function saveToken(t){try{if(window.Android&&Android.setUpdateToken){Android.setUpdateToken(t);return}}catch(e){}put('updTok',t)}
  function params(){return{repo:repo(),token:token()}}
  function mb(n){return n?(n/1048576).toFixed(1)+' MB':''}
  function sleep(ms){return new Promise(function(r){setTimeout(r,ms)})}
  function shut(){md.style.display='none'}
  function isOpen(){return md.style.display==='flex'}
  function show(h,cb){pop(h,cb)}
  function title(t){return '<div style="font-size:18px;font-weight:500">'+t+'</div>'}
  function text(t){return '<div style="color:var(--muted2);margin-top:10px;line-height:1.45">'+t+'</div>'}
  function one(label){return '<div style="display:flex;justify-content:center;margin-top:18px"><button class="bsv" id="u2" style="min-width:140px">'+label+'</button></div>'}
  function two(a,b){return '<div style="display:flex;gap:10px;margin-top:18px"><button class="bc" id="u1" style="flex:1">'+a+'</button><button class="bsv" id="u2" style="flex:1">'+b+'</button></div>'}
  function note(t){show(title('Update')+text(t)+one('OK'),function(){$('u2').onclick=shut})}

  /* ---- ask the engine whether GitHub has a newer build ---- */
  async function check(manual){
    if(busy)return null;busy=true;last=Date.now();
    var r=await api('/api/update_check',params());busy=false;
    if(r.error){if(manual)note(esc(r.error));return r}
    if(r.available){r.again=!!manual;offer(r);return r}
    if(manual){
      if(!r.known)note('The newest build on GitHub has no version number yet. It gets one the next time the workflow builds the app.');
      else toast('You have the newest version ('+(r.currentName||r.current)+')')
    }
    return r}

  function offer(r){
    if(askedFor===r.latest&&!r.again)return;
    if(isOpen()){toast('Update available: Settings > Advanced settings > Updates');return}
    show(title('Update available')+text('Version '+esc(r.latestName||r.latest)+' is ready. You have '+esc(r.currentName||r.current)+'.')+
      (r.size?'<div style="color:var(--muted);font-size:13px;margin-top:6px">'+mb(r.size)+'</div>':'')+two('Later','Update now'),
      function(){$('u1').onclick=function(){askedFor=r.latest;shut()};$('u2').onclick=function(){run()}})}

  /* ---- download, then hand it to Android ---- */
  function fail(t){show(title('Update did not work')+text(esc(t))+one('Close'),function(){$('u2').onclick=shut})}
  async function run(){
    if(!inApp()){note('Updating only works inside the Re-tag app.');return}
    show(title('Downloading update')+'<div id="updtxt" style="color:var(--muted2);margin-top:10px">Starting...</div><div style="height:8px;border-radius:4px;background:var(--background);overflow:hidden;margin-top:14px"><div id="updbar" style="height:100%;width:0;background:var(--accent);transition:width .3s"></div></div>');
    var s=await api('/api/update_download',params());
    if(s.error){fail(s.error);return}
    for(;;){
      await sleep(350);s=await api('/api/update_status',{});
      if(s.error&&!s.state){fail(s.error);return}
      if(s.state!=='downloading')break;
      var t=$('updtxt'),b=$('updbar');
      if(t)t.textContent=s.total?mb(s.done)+' of '+mb(s.total):mb(s.done);
      if(b&&s.total)b.style.width=Math.min(100,s.done*100/s.total)+'%'}
    if(s.state!=='done'){fail(s.error||'The download failed.');return}
    var res='';try{res=String(Android.installApk(s.path))}catch(e){res='error: '+e}
    if(res==='ok')show(title('Almost done')+text('Android will now ask you to confirm the update. When it has installed, open Re-tag again.')+one('OK'),function(){$('u2').onclick=shut});
    else if(res==='permission')show(title('One thing first')+text('Android needs your OK once: in the screen that just opened, allow Re-tag to install apps, press Back, then tap Update now again.')+one('OK'),function(){$('u2').onclick=shut});
    else fail(res.replace(/^error:\s*/,''))}

  /* ---- Settings > Advanced settings > Updates ---- */
  function info(){return api('/api/update_status',{})}
  function section(i){
    var v=i&&i.versionName?i.versionName:'',has=!!token(),on=auto();
    return '<div class="sh" style="margin-top:18px">Updates</div><div class="s" style="margin:4px 0 8px">'+(v?'Installed version: '+esc(v):'Installed version: unknown')+'</div>'+
      '<div class="ck'+(on?' on':'')+'" data-upd="auto"><div class="bx">'+(on?CHK:'')+'</div>Check for updates when the app opens</div>'+
      '<button class="bt" id="updchk" style="width:100%;margin-top:8px">Check for updates now</button>'+
      '<input class="in" id="updrepo" autocomplete="off" spellcheck="false" placeholder="owner/repository" value="'+esc(repo()||(i&&i.repo)||'')+'" style="margin-top:8px">'+
      '<input class="in" id="updtok" type="password" autocomplete="off" placeholder="Access token (private repositories only)" value="'+(has?'\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022':'')+'" style="margin-top:8px">'+
      '<div class="nt">The app looks at the newest build in your GitHub repository (the release called latest). A token is only needed if the repository is private: on GitHub make a read-only fine-grained token for just that repository. It stays inside the app.</div>'}
  function bind(root){
    var c=root.querySelector('[data-upd=auto]'),rp=root.querySelector('#updrepo'),tk=root.querySelector('#updtok'),dots=/^\u2022+$/;
    c.onclick=function(){var on=!c.classList.contains('on');put('updAuto',on?'1':'0');c.classList.toggle('on',on);c.querySelector('.bx').innerHTML=on?CHK:''};
    var saveRepo=function(){put('updRepo',rp.value.trim())},saveTok=function(){var v=tk.value.trim();if(!dots.test(v))saveToken(v)};
    rp.onchange=saveRepo;tk.onchange=saveTok;tk.onfocus=function(){if(dots.test(tk.value))tk.value=''};
    root.querySelector('#updchk').onclick=function(){saveRepo();saveTok();shut();check(true)}}

  /* ---- when the app opens (and when you come back to it after a while) ---- */
  function start(){
    if(inApp()&&auto()){var tries=0,go=function(){if(isOpen()&&tries++<20){setTimeout(go,3000);return}check(false)};setTimeout(go,2500)}
    document.addEventListener('visibilitychange',function(){if(!document.hidden&&inApp()&&auto()&&!busy&&Date.now()-last>30*60000)check(false)})}
  window.addEventListener('load',start);
  return{check:check,info:info,section:section,bind:bind,start:start}
})();
