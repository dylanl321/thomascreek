(function(){if(window.__tcTable)return;window.__tcTable=1;
function rows(t){return[...t.tBodies[0].rows]}
document.addEventListener('click',e=>{const b=e.target.closest('button.sorter');if(!b)return;
const th=b.closest('th'),t=b.closest('table'),i=+b.dataset.col,dir=th.getAttribute('aria-sort')==='ascending'?-1:1;
t.querySelectorAll('th[aria-sort]').forEach(x=>x.setAttribute('aria-sort','none'));
th.setAttribute('aria-sort',dir>0?'ascending':'descending');
const val=r=>{const v=r.cells[i].dataset.v??r.cells[i].textContent;const n=parseFloat(v);return v!==''&&!isNaN(n)&&isFinite(v)?n:v.toLowerCase()};
rows(t).sort((a,b)=>{const x=val(a),y=val(b);return(x>y?1:x<y?-1:0)*dir}).forEach(r=>t.tBodies[0].appendChild(r))});
function apply(bar){const t=document.getElementById(bar.dataset.for);if(!t)return;
const q=(bar.querySelector('input').value||'').trim().toLowerCase().split(/\s+/).filter(Boolean),
on=bar.querySelector('.fchip.on'),g=on?on.dataset.group:'';let n=0;
rows(t).forEach(r=>{const ok=(!g||r.dataset.group===g)&&q.every(w=>(r.dataset.text||r.textContent.toLowerCase()).includes(w));
r.hidden=!ok;if(ok)n++});const m=t.parentElement.querySelector('.nomatch');if(m)m.hidden=n>0}
document.addEventListener('input',e=>{const bar=e.target.closest('.filters');if(bar)apply(bar)});
document.addEventListener('click',e=>{const c=e.target.closest('.fchip');if(!c)return;const bar=c.closest('.filters');
bar.querySelectorAll('.fchip').forEach(x=>x.classList.toggle('on',x===c));apply(bar)})})();
