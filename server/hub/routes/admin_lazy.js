(function(){if(window.__tcLazy)return;window.__tcLazy=1;
function load(d){fetch(d.dataset.src,{credentials:'same-origin'}).then(r=>{if(!r.ok)throw new Error(r.status);return r.text()})
.then(t=>{d.innerHTML=t;d.removeAttribute('aria-busy');d.querySelectorAll('script').forEach(s=>{const n=document.createElement('script');n.textContent=s.textContent;s.replaceWith(n)})})
.catch(()=>{d.removeAttribute('aria-busy');d.innerHTML="<div class='state failed'><span class=sicon>■</span><b>This part didn't load.</b><a class='btn light small' href=#>Try again</a></div>";
d.querySelector('a').addEventListener('click',e=>{e.preventDefault();d.setAttribute('aria-busy','true');load(d)})})}
function all(){document.querySelectorAll('.lazy[aria-busy]').forEach(load)}
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',all);else all()})();
