(function(){const f=document.getElementById('navfind');if(!f)return;
const cur=document.querySelector('.areas a.on');if(cur&&innerWidth<=820){const r=cur.closest('.rail');r.scrollLeft=cur.offsetLeft-r.clientWidth/2+cur.clientWidth/2}
const links=[...document.querySelectorAll('.areas a[data-find]')],none=document.querySelector('.nofind');
function run(){const q=f.value.trim().toLowerCase(),words=q.split(/\s+/).filter(Boolean);let shown=0;
document.querySelectorAll('.areas .sub').forEach(s=>s.hidden=!!q);
links.forEach(a=>{const ok=!q||words.every(w=>a.dataset.find.toLowerCase().includes(w));
a.hidden=!ok;a.classList.toggle('hit',!!q&&ok&&shown===0);if(ok)shown++});
document.querySelectorAll('.areas .group').forEach(g=>g.hidden=!!q&&!g.querySelector('a[data-find]:not([hidden])'));
none.hidden=!(q&&!shown)}
f.addEventListener('input',run);
f.addEventListener('keydown',e=>{if(e.key==='Enter'){const a=links.find(a=>!a.hidden);if(a&&f.value.trim()){e.preventDefault();location.href=a.href}}
if(e.key==='Escape'){f.value='';run();f.blur()}});
document.addEventListener('keydown',e=>{const t=e.target,typing=t&&(t.isContentEditable||/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));
if((e.key==='/'&&!typing)||(e.key.toLowerCase()==='k'&&(e.metaKey||e.ctrlKey))){e.preventDefault();f.focus();f.select()}})})();
