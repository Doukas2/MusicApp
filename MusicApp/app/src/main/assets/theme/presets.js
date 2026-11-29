/* Color presets. Pick in Settings > Appearance.  Blue + Dark = theme.css as it is.
   To add a color: add a line to COLORS (hue of the dark base, accent hue/sat/light). */
(function(){
var COLORS={
  red   :{dot:'#ff4d5a',h:355,a:[355,90,62]},
  orange:{dot:'#ff8a3d',h:25,a:[26,100,58]},
  yellow:{dot:'#ffd23f',h:45,a:[46,100,58]},
  green :{dot:'#3ddc84',h:150,a:[148,62,50]},
  teal  :{dot:'#2ec5c5',h:182,a:[182,70,48]},
  blue  :{dot:'#38a0ff',h:220,a:[208,100,61]},
  purple:{dot:'#a66bff',h:270,a:[268,95,70]},
  pink  :{dot:'#ff5fa2',h:330,a:[333,100,68]},
  gold  :{dot:'#d4af37'}
};
var GOLD={
  dark :{background:'#0d0c09',top:'#1c1810',menu:'#1c1810',search:'#221d11','search-text':'#b9a878',tabs:'#9b9078',active:'#fff6d6',accent:'#d4af37','on-accent':'#1a1405',icons:'#e6d9b0',downloaded:'#f4ecd6','not-downloaded':'#6f664f',divider:'#4d4430',minus:'#4d4430',text:'#f4ecd6',text2:'#e6d9b0',muted:'#9b9078',muted2:'#b8ad90',card:'#15130d',panel:'#17140e',tile:'#272115',border:'#2e2819',separator:'#3b3320',outline:'#6b5f3f'},
  light:{background:'#fffdf6',top:'#f6efd8',menu:'#f8f2de',search:'#efe5c4','search-text':'#6e6445',tabs:'#7a6e4a',active:'#241d0a',accent:'#a67c00','on-accent':'#ffffff',icons:'#5a4a14',downloaded:'#241d0a','not-downloaded':'#a69b78',divider:'#b5a672',minus:'#b5a672',text:'#241d0a',text2:'#4a3d12',muted:'#6e6445',muted2:'#574d33',card:'#f4eed9',panel:'#fffaf0',tile:'#e9dfc0',border:'#ddd0aa',separator:'#d3c597',outline:'#a8995f'}
};
function hsl(h,s,l){return 'hsl('+h+' '+s+'% '+l+'%)'}
function build(id,mode){
  if(id=='gold')return GOLD[mode];
  var c=COLORS[id],h=c.h,a=c.a,L=mode=='light';
  var acc=hsl(a[0],a[1],L?Math.max(a[2]-14,34):a[2]);
  var onAcc=(L?a[2]-14:a[2])>=55?hsl(h,80,10):'#ffffff';
  if(!L)return {background:hsl(h,25,11),top:hsl(h,25,18),menu:hsl(h,25,18),search:hsl(h,40,18),'search-text':hsl(h,28,64),tabs:hsl(h,14,59),active:'#ffffff',accent:acc,'on-accent':onAcc,icons:hsl(h,25,86),downloaded:hsl(h,30,94),'not-downloaded':hsl(h,12,49),divider:hsl(h,18,36),minus:hsl(h,18,36),text:hsl(h,30,94),text2:hsl(h,25,86),muted:hsl(h,14,59),muted2:hsl(h,14,70),card:hsl(h,26,15),panel:hsl(h,26,16),tile:hsl(h,22,21),border:hsl(h,22,22),separator:hsl(h,20,28),outline:hsl(h,15,40)};
  return {background:hsl(h,30,99),top:hsl(h,26,95),menu:hsl(h,26,96),search:hsl(h,30,91),'search-text':hsl(h,14,38),tabs:hsl(h,10,45),active:hsl(h,30,12),accent:acc,'on-accent':onAcc,icons:hsl(h,20,30),downloaded:hsl(h,30,12),'not-downloaded':hsl(h,8,62),divider:hsl(h,14,62),minus:hsl(h,14,62),text:hsl(h,30,12),text2:hsl(h,20,25),muted:hsl(h,10,40),muted2:hsl(h,10,34),card:hsl(h,25,96),panel:'#ffffff',tile:hsl(h,20,91),border:hsl(h,18,84),separator:hsl(h,16,80),outline:hsl(h,12,62)};
}
var KEYS=['background','top','menu','search','search-text','tabs','active','accent','on-accent','icons','downloaded','not-downloaded','divider','minus','text','text2','muted','muted2','card','panel','tile','border','separator','outline'];
function ls(k,d){try{return localStorage.getItem(k)||d}catch(e){return d}}
function sv(k,v){try{localStorage.setItem(k,v)}catch(e){}}
var T={
  colors:COLORS,
  mode:function(){return ls('tmode','dark')},
  color:function(){return ls('tcol','blue')},
  anim:function(){return ls('tanim','1')=='1'},
  apply:function(){
    var r=document.documentElement.style,m=T.mode(),c=T.color();if(!COLORS[c])c='blue';
    KEYS.forEach(function(k){r.removeProperty('--'+k)});
    if(!(c=='blue'&&m=='dark')){var p=build(c,m);KEYS.forEach(function(k){if(p[k])r.setProperty('--'+k,p[k])})}
    r.colorScheme=m;
    var mt=document.querySelector('meta[name=theme-color]');if(mt)mt.content=getComputedStyle(document.documentElement).getPropertyValue('--background').trim()||'#151a23';
    if(document.body)document.body.classList.toggle('fun',T.anim());
  },
  click:function(k,v){if(k=='mode')sv('tmode',T.mode()=='dark'?'light':'dark');else if(k=='col')sv('tcol',v);else if(k=='anim')sv('tanim',T.anim()?'0':'1');T.apply()},
  html:function(){
    var c=T.color(),chk=function(on){return '<span class="dot'+(on?' on':'')+'" style="width:22px;height:22px;box-shadow:none;border:2px solid var(--accent);background:'+(on?'var(--accent)':'transparent')+'"></span>'};
    var h='<div class="sh">Appearance</div>'+
      '<div class="sw" data-th="mode"><span style="flex:1">Light theme</span>'+chk(T.mode()=='light')+'</div>'+
      '<div style="height:16px"></div><div class="dots">'+
      Object.keys(COLORS).map(function(k){return '<div class="dot'+(c==k?' on':'')+'" data-th="col" data-v="'+k+'" style="background:'+COLORS[k].dot+'"></div>'}).join('')+
      '</div><div class="sw" data-th="anim" style="margin-top:16px"><span style="flex:1">Animations</span>'+chk(T.anim())+'</div>';
    return h;
  }
};
window.THEME=T;T.apply();
document.addEventListener('DOMContentLoaded',function(){T.apply()});
})();
