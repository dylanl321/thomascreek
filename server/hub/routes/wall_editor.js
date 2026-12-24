// The screen editor of the Wall tablets page (hub/routes/wall_editor.py puts it in the page with its data in W).
(function(){
const D=W.doc,$=id=>document.getElementById(id),canvas=$('wecanvas'),side=$('weside');
D.pages=D.pages||[];D.layout=D.layout||[];
let at=0,sel=-1,dirty=false;
const el=(n,p,...kids)=>{const x=document.createElement(n);for(const k in p||{}){if(k==='on')for(const e in p.on)x.addEventListener(e,p.on[e]);
else if(k in x&&k!=='list')x[k]=p[k];else x.setAttribute(k,p[k])}for(const c of kids)if(c!=null)x.append(c);return x};
const idle=()=>at==='idle';
const part=()=>idle()?D.idle:at===0?D:D.pages[at-1];
const theme=()=>(W.themes[D.theme]||Object.values(W.themes)[0]).colors;
const touch=()=>{dirty=true};
window.addEventListener('beforeunload',e=>{if(dirty)e.preventDefault()});

// -- the picture of the screen
function hex(c,a){const n=parseInt(c.slice(1,7),16);return'rgba('+(n>>16)+','+(n>>8&255)+','+(n&255)+','+a+')'}
function behind(){const b=part().background||(idle()?D.background:at!==0&&D.background)||null,c=theme();
canvas.style.backgroundImage='none';canvas.style.backgroundColor=c.bg;if(!b)return null;
const veil='linear-gradient(rgba(0,0,0,'+(b.dim||0)+'),rgba(0,0,0,'+(b.dim||0)+'))';let img='';
if(b.kind==='color')canvas.style.backgroundColor=b.colors[0];
if(b.kind==='gradient')img='linear-gradient('+(b.angle==null?160:b.angle)+'deg,'+(b.colors.length>1?b.colors:[b.colors[0],b.colors[0]]).join(',')+')';
if(b.kind==='sky')img='linear-gradient(180deg,#2f6ea8,#8dbbd9 70%,#d9e6e8)';
if(b.kind==='house'&&W.scene)img='url('+W.path+'/scene/'+W.scene.split('/').pop()+')';
if(b.kind==='photo'||b.kind==='album'){const id=(b.photos||[])[0]||W.photos[0];if(id)img='url('+W.path+'/photo/'+id+')'}
canvas.style.backgroundImage=img?veil+','+img:veil;return b}
function clash(l){const seen={},bad=new Set();l.forEach((t,i)=>{for(let x=t.x;x<t.x+t.w;x++)for(let y=t.y;y<t.y+t.h;y++){
const k=x+','+y;if(k in seen){bad.add(i);bad.add(seen[k])}else seen[k]=i}});return bad}
function draw(){const b=behind(),c=theme(),l=part().layout,bad=clash(l);canvas.style.aspectRatio=(W.cols*106)+'/'+(W.rows*100);
canvas.replaceChildren();l.forEach((t,i)=>{const bare=t.params&&t.params.bare;const d=el('div',{className:'t'+(i===sel?' on':'')+(bad.has(i)?' bad':''),
tabIndex:0,role:'button','aria-label':W.tiles[t.tile]},el('div',{},W.tiles[t.tile]||t.tile),el('span',{className:'g'}));
d.style.cssText='left:'+t.x*100/W.cols+'%;top:'+t.y*100/W.rows+'%;width:'+t.w*100/W.cols+'%;height:'+t.h*100/W.rows+'%';
d.firstChild.style.background=bare?'rgba(127,127,127,.18)':hex(c.surface,b?(b.glass==null?.75:b.glass):1);d.firstChild.style.color=bare&&b?'#fff':c.text;
d.lastChild.style.color=c.accent;d.addEventListener('pointerdown',e=>grab(e,i));
d.addEventListener('keydown',e=>{if(e.key==='Enter'){sel=i;draw();panel()}
const m={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]}[e.key];if(m){e.preventDefault();sel=i;
const q=e.shiftKey?{w:t.w+m[0],h:t.h+m[1]}:{x:t.x+m[0],y:t.y+m[1]};place(t,q);draw();canvas.children[i].focus()}});
canvas.append(d)});
$('webad').textContent=bad.size?'Two tiles overlap. Move one before you save.':''}
function place(t,q){const n={...t,...q};n.w=Math.max(1,Math.min(W.cols,n.w));n.h=Math.max(1,Math.min(W.rows,n.h));
if('w'in q){n.w=Math.min(n.w,W.cols-n.x);n.h=Math.min(n.h,W.rows-n.y)}
n.x=Math.max(0,Math.min(W.cols-n.w,n.x));n.y=Math.max(0,Math.min(W.rows-n.h,n.y));Object.assign(t,n);touch()}
function grab(e,i){e.preventDefault();const t=part().layout[i],r=canvas.getBoundingClientRect(),cw=r.width/W.cols,ch=r.height/W.rows,
size=e.target.className==='g',s={...t},X=e.clientX,Y=e.clientY;const other=sel!==i;sel=i;
const move=m=>{const dx=Math.round((m.clientX-X)/cw),dy=Math.round((m.clientY-Y)/ch);
const q=size?{w:s.w+dx,h:s.h+dy}:{x:s.x+dx,y:s.y+dy};const was=JSON.stringify(t);if(!dx&&!dy&&was===JSON.stringify(s))return;
place(t,q);if(JSON.stringify(t)!==was)draw()};
const up=()=>{removeEventListener('pointermove',move);removeEventListener('pointerup',up);removeEventListener('pointercancel',up);draw();if(other)panel()};
addEventListener('pointermove',move);addEventListener('pointerup',up);addEventListener('pointercancel',up)}
function add(kind){const l=part().layout,used=new Set();l.forEach(t=>{for(let x=t.x;x<t.x+t.w;x++)for(let y=t.y;y<t.y+t.h;y++)used.add(x+','+y)});
const want=W.sizes[kind]||[4,2];const tries=[];for(let h=Math.min(want[1],W.rows);h>0;h--)for(let w=Math.min(want[0],W.cols);w>1;w--)tries.push([w,h]);
tries.sort((a,b)=>b[0]*b[1]-a[0]*a[1]);
for(const [w,h] of tries)for(let y=0;y+h<=W.rows;y++)for(let x=0;x+w<=W.cols;x++){let free=true;
for(let a=x;a<x+w&&free;a++)for(let b=y;b<y+h&&free;b++)if(used.has(a+','+b))free=false;
if(free){const t={tile:kind,x,y,w,h};if(idle())t.params={bare:true};l.push(t);sel=l.length-1;touch();draw();panel();return}}
$('webad').textContent='No room left on this page. Make a tile smaller, or add a page.'}

// -- fields
const row=(label,input)=>el('label',{},label+' ',input);
const check=(label,on,fn)=>el('label',{className:'weck'},el('input',{type:'checkbox',checked:!!on,on:{change:e=>{fn(e.target.checked);touch()}}}),label);
function pick(map,cur,fn,first){const s=el('select',{on:{change:e=>{fn(e.target.value);touch()}}});if(first!=null)s.append(el('option',{value:''},first));
for(const k in map)s.append(el('option',{value:k},map[k]));s.value=cur==null?'':cur;return s}
const text=(cur,fn,p)=>el('input',{value:cur==null?'':cur,...p,on:{input:e=>{fn(e.target.value);touch()}}});
const slide=(label,cur,lo,hi,step,fn)=>{const o=el('span',{className:'dim'},String(cur));return el('label',{},label+' ',o,
el('input',{type:'range',min:lo,max:hi,step,value:cur,style:'width:100%',on:{input:e=>{o.textContent=e.target.value;fn(+e.target.value);touch();draw()}}}))};
function fotos(cur,fn,one){if(!W.photos.length)return el('p',{className:'dim'},'Add photos further down this page first.');
const box=el('div',{className:'wefoto'});const chosen=new Set(cur||[]);W.photos.forEach(id=>box.append(el('label',{},
el('img',{src:W.path+'/photo/'+id,alt:'',loading:'lazy'}),el('input',{type:one?'radio':'checkbox',name:'wefoto'+(one?1:2),checked:chosen.has(id),'aria-label':'Use this photo',
on:{change:e=>{if(one){chosen.clear();chosen.add(id)}else e.target.checked?chosen.add(id):chosen.delete(id);fn([...chosen]);touch();draw()}}}))));return box}

function background(p,none){const box=el('div');const again=()=>{touch();draw();box.replaceWith(background(p,none))};const b=p.background;
box.append(row('Behind the tiles',pick(W.backgrounds,b&&b.kind,v=>{if(!v)delete p.background;else{const c=theme();
p.background={kind:v,motion:b&&b.motion||'none',dim:b&&b.dim||(v==='photo'||v==='album'?.25:0),glass:b&&b.glass!=null?b.glass:.6,
...(v==='color'?{colors:[b&&b.colors?b.colors[0]:c.bg.slice(0,7)]}:{}),...(v==='gradient'?{colors:b&&b.colors&&b.colors.length>1?b.colors:[c.bg.slice(0,7),'#14424a'],angle:160}:{}),
...(v==='photo'?{photos:W.photos.slice(0,1)}:{}),...(v==='album'?{photos:[],every_s:30}:{})}}again()},none)));
const ready=el('p');for(const n in W.presets)ready.append(el('button',{type:'button',className:'ghost2',style:'margin:0 6px 6px 0',on:{click:()=>{p.background=JSON.parse(JSON.stringify(W.presets[n]));again()}}},n));
box.append(el('details',{open:!b},el('summary',{},'Ready-made'),ready));if(!b)return box;
if(b.colors){const cs=el('p');b.colors.forEach((c,i)=>cs.append(el('input',{type:'color',value:c.slice(0,7),'aria-label':'Colour '+(i+1),on:{input:e=>{b.colors[i]=e.target.value;touch();draw()}}})));
if(b.kind==='gradient'){if(b.colors.length<4)cs.append(el('button',{type:'button',className:'ghost2',on:{click:()=>{b.colors.push('#c9805a');again()}}},'Add a colour'));
if(b.colors.length>2)cs.append(el('button',{type:'button',className:'ghost2',on:{click:()=>{b.colors.pop();again()}}},'Fewer'))}box.append(cs);
if(b.kind==='gradient')box.append(slide('Direction',b.angle==null?160:b.angle,0,360,5,v=>b.angle=v))}
if(b.kind==='photo')box.append(fotos(b.photos,v=>b.photos=v,true));
if(b.kind==='album')box.append(el('p',{className:'dim'},'Tick the ones to show. None ticked shows every photo, new ones too.'),fotos(b.photos,v=>b.photos=v),
row('Seconds per photo',text(b.every_s,v=>b.every_s=+v||30,{type:'number',min:5,max:3600})));
box.append(row('Moving over it',pick(W.motions,b.motion||'none',v=>b.motion=v)),slide('Darker',b.dim||0,0,.9,.05,v=>b.dim=v),
slide('Blur',b.blur||0,0,25,1,v=>b.blur=v),slide('How solid the tiles are',b.glass==null?.75:b.glass,0,1,.05,v=>b.glass=v));return box}

function option(t,o){const [key,label,kind,choices]=o,p=t.params=t.params||{};const set=v=>{if(v===''||v==null||v===false||Array.isArray(v)&&!v.length)delete p[key];else p[key]=v};
if(kind==='select')return row(label,pick(choices,p[key]==null?Object.keys(choices)[0]:p[key],set));
if(kind==='room'){const m={};W.rooms.forEach(r=>m[r[0]]=r[1]);if(p[key]&&!(p[key]in m)){const hit=W.rooms.find(r=>r[1]===p[key]);if(hit)p[key]=hit[0];else m[p[key]]=p[key]}
return row(label,pick(m,p[key],set,"The tablet's own room"))}
if(kind==='check')return check(label,p[key],set);
if(kind==='area')return row(label,el('textarea',{rows:4,maxLength:500,value:p[key]||'',on:{input:e=>{set(e.target.value);touch()}}}));
if(kind==='photos')return el('div',{},el('p',{className:'dim'},label),fotos(p[key],set));
if(kind==='cameras'){const box=el('div',{},el('p',{className:'dim'},label+' (none: all)'));const cur=new Set((p[key]||[]).map(String));
W.cameras.forEach(c=>box.append(check(c[1],cur.has(c[0])||cur.has(c[1]),on=>{cur.delete(c[1]);on?cur.add(c[0]):cur.delete(c[0]);set([...cur])})));return box}
return row(label,text(p[key],v=>set(kind==='number'&&v!==''?+v:v),{type:kind==='number'?'number':kind==='date'?'date':'text'}))}

function tilePanel(){const l=part().layout,t=l[sel],box=el('div',{},el('h3',{},W.tiles[t.tile]));if(W.about[t.tile])box.append(el('p',{className:'dim'},W.about[t.tile]));
(W.options[t.tile]||[]).forEach(o=>box.append(option(t,o)));
if(W.cards.includes(t.tile)&&t.tile!=='days_until')box.append(option(t,['title','Title (empty: its own)','text']));
t.params=t.params||{};box.append(check('No box around it',t.params.bare,on=>{if(on)t.params.bare=true;else delete t.params.bare;draw()}));
const raw=el('textarea',{rows:3,value:JSON.stringify(t.params),on:{change:e=>{try{t.params=JSON.parse(e.target.value||'{}');e.target.setCustomValidity('');touch();draw()}
catch(x){e.target.setCustomValidity('Not valid JSON');e.target.reportValidity()}}}});
box.append(el('details',{},el('summary',{},'All settings'),raw),el('p',{},el('button',{type:'button',className:'ghost',on:{click:()=>{l.splice(sel,1);sel=-1;touch();draw();panel()}}},'Remove this tile'),' ',
el('button',{type:'button',className:'ghost2',on:{click:()=>{sel=-1;draw();panel()}}},'Done with it')));return box}

async function arrange(){const i=D.idle;const q=new URLSearchParams({style:i.style,shows:(i.shows||[]).join(','),face:i.face||'digital',cols:W.cols,rows:W.rows});
try{const r=await fetch(W.path+'/compose?'+q);if(!r.ok)throw 0;i.layout=(await r.json()).layout;sel=-1;touch();draw();if(idle())panel()}catch(e){$('wesay').textContent="The hub didn't answer. Try again."}}
function idlePanel(){const i=D.idle,box=el('div',{},el('h3',{},'Screensaver'),el('p',{className:'dim'},'Shows when nobody has touched the tablet for a while. Pick a look and what is on it, then move things around if you like.'));
box.append(row('Look',pick(W.styles,i.style,v=>{if(v){i.style=v;i.shows=i.shows||['heads_up','weather'];arrange()}else delete i.style},'As it is now')),
row('Clock',pick(W.faces,i.face||'digital',v=>{i.face=v;const c=i.layout.find(t=>t.tile==='clock');if(c)c.params={...c.params,face:v}})));
const set=el('fieldset',{},el('legend',{},'What it shows'));for(const k in W.shows)set.append(check(W.shows[k]+(k==='heads_up'?' (weather warnings, doors left open; only when there are any)':''),
i.layout.some(t=>t.tile===k),on=>{const s=new Set(i.layout.map(t=>t.tile).filter(x=>x in W.shows));on?s.add(k):s.delete(k);i.shows=[...s];i.style=i.style||'clock';arrange()}));
if(i.style==='photo')set.append(el('p',{className:'dim'},'The photo frame has room for two besides the heads up.'));
if(i.through_day)set.replaceChildren(el('legend',{},'What it shows'),el('p',{className:'dim'},'The hub picks for the hour: coats and the calendar in the morning, dinner and bedtimes later on.'));
box.append(check('Follow the time of day',i.through_day,on=>{if(on){i.through_day=true;i.style=i.style||'clock'}else delete i.through_day;panel()}));
box.append(set,row('At night',pick(W.atNight,i.at_night||(i.style?'clock':'same'),v=>i.at_night=v)),row('After seconds without a touch',text(i.after_s,v=>i.after_s=+v||90,{type:'number',min:15,max:3600})),
slide('Dim',i.dim||0,0,.9,.05,v=>i.dim=v),el('h3',{},'Its background'),background(i,'Same as the first page'),
el('p',{},el('button',{type:'button',className:'ghost',on:{click:()=>{delete D.idle;at=0;sel=-1;touch();tabs();draw();panel()}}},'No screensaver')));return box}
function pagePanel(){const p=part(),box=el('div');
box.append(el('h3',{},at===0?'First page':'Page '+(at+1)),row('Page name',text(at===0?D.page_name:p.name,v=>{if(at===0)D.page_name=v;else p.name=v;tabs()},{maxLength:30,placeholder:at===0?'Home':''})),
row('Its emoji on the tablet',text(at===0?D.page_icon:p.icon,v=>{if(at===0)D.page_icon=v;else p.icon=v},{maxLength:8})));
box.append(background(p,at===0?"The theme's own":'Same as the first page'));
if(at>0)box.append(el('p',{},el('button',{type:'button',className:'ghost2',on:{click:()=>{if(at>1){const x=D.pages.splice(at-1,1)[0];D.pages.splice(at-2,0,x);at--;touch();tabs();draw();panel()}}}},'Move it left'),' ',
el('button',{type:'button',className:'ghost',on:{click:()=>{D.pages.splice(at-1,1);at=0;sel=-1;touch();tabs();draw();panel()}}},'Remove this page')));
if(at===0){const n=D.night||{},themes={};for(const k in W.themes)themes[k]=W.themes[k].name;const rooms={};W.rooms.forEach(r=>rooms[r[0]]=r[1]);if(D.room&&!(D.room in rooms)){const hit=W.rooms.find(r=>r[1].toLowerCase()===D.room.toLowerCase());if(hit)D.room=hit[0];else rooms[D.room]=D.room}
const night=()=>{if(n.from&&n.to)D.night={from:n.from,to:n.to,brightness:n.brightness||.15};else delete D.night};
box.append(el('h3',{},'The whole screen'),row('Name',text(D.name,v=>D.name=v,{maxLength:60})),row('Room',pick(rooms,D.room,v=>D.room=v||null,'Any room')),
row('Theme',pick(themes,D.theme,v=>{D.theme=v;draw()})),el('h3',{},'Night'),row('From',text(n.from,v=>{n.from=v;night()},{type:'time'})),row('To',text(n.to,v=>{n.to=v;night()},{type:'time'})),
slide('Brightness at night',n.brightness||.15,.01,1,.01,v=>{n.brightness=v;night()}))}return box}
function panel(){side.replaceChildren(sel>=0&&part().layout[sel]?tilePanel():idle()?idlePanel():pagePanel())}

function tabs(){const go=n=>()=>{at=n;sel=-1;tabs();draw();panel()},b=(label,n)=>el('button',{type:'button',className:'ghost2','aria-pressed':String(at===n),on:{click:go(n)}},label);
$('wetabs').replaceChildren(b(D.page_name||'Home',0),...D.pages.map((p,i)=>b(p.name||'Page '+(i+2),i+1)),
...(D.pages.length+1<W.maxPages?[el('button',{type:'button',className:'ghost2',on:{click:()=>{D.pages.push({name:'Page '+(D.pages.length+2),layout:[]});touch();go(D.pages.length)()}}},'+ Page')]:[]),
el('button',{type:'button',className:'ghost2','aria-pressed':String(idle()),on:{click:()=>{if(!D.idle){D.idle={after_s:90,dim:0,style:'clock',shows:['heads_up','weather'],face:'digital',layout:[]};arrange()}go('idle')()}}},'Screensaver'))}
W.groups.forEach(([name,ks])=>{const box=el('div',{},el('h4',{},name));ks.forEach(k=>box.append(el('button',{type:'button',className:'ghost2',title:W.about[k]||'',on:{click:()=>add(k)}},W.tiles[k])));$('wepal').append(box)});

async function save(id){const say=$('wesay');const empty=D.pages.findIndex(p=>!p.layout.length);if(empty>=0){say.textContent='“'+(D.pages[empty].name||'A page')+'” has no tiles. Add one or remove the page.';return}
if(id.startsWith('-')||!/^[a-z0-9][a-z0-9_-]{0,39}$/.test(id)){say.textContent='An id is small letters, digits, - or _.';return}
[D,...D.pages,...(D.idle?[D.idle]:[])].forEach(p=>p.layout.forEach(t=>{if(t.params&&!Object.keys(t.params).length)delete t.params}));
say.textContent='Saving…';const f=new FormData();f.append('csrf',W.csrf);f.append('id',W.id);f.append('new_id',id);f.append('doc',JSON.stringify(D));
try{const r=await fetch(W.path+'/save',{method:'POST',body:f});const j=await r.json();
if(j.url&&id!==W.id){dirty=false;location.href=j.url}else if(j.message){dirty=false;say.textContent=j.message}
else say.textContent='Not saved: '+(j.error||(j.detail&&j.detail.message)||(j.error&&j.error.message)||'the hub said no')}catch(e){say.textContent="Not saved: the hub didn't answer. Try again."}}
$('wesave').addEventListener('click',()=>save(W.id));$('wesaveas').addEventListener('click',()=>save($('wecopy').value.trim()));
tabs();draw();panel();
})();
