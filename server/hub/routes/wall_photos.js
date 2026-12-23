// Pictures are made tablet-sized (and lose their location) in the browser, one at a time; without this script the form
// sends them as they are.
(function(){const f=document.getElementById('wpform'),say=document.getElementById('wpsay');
f.addEventListener('submit',async ev=>{ev.preventDefault();const files=[...f.photo.files];let ok=0,why='';
for(const file of files){say.textContent='Adding '+(ok+1)+' of '+files.length+'…';let blob=file;
try{const b=await createImageBitmap(file,{imageOrientation:'from-image'});const k=Math.min(1,1920/Math.max(b.width,b.height));
const c=document.createElement('canvas');c.width=Math.round(b.width*k);c.height=Math.round(b.height*k);
c.getContext('2d').drawImage(b,0,0,c.width,c.height);b.close();
blob=await new Promise(r=>c.toBlob(r,'image/jpeg',.86))||file}catch(e){}
const d=new FormData();d.append('csrf',f.csrf.value);d.append('photo',blob,'photo.jpg');
try{const r=await fetch(f.action,{method:'POST',body:d,headers:{Accept:'application/json'}});
const j=await r.json();if(r.ok&&!j.error)ok++;else why=j.error||(j.detail&&j.detail.message)||'The hub said no'}
catch(e){why="The hub didn't answer"}}
if(why){say.textContent=ok+' added. '+why}else{location.hash='photos';location.reload()}})})();
