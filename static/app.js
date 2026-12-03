(function(){
"use strict";
const ROLES=["Psychologist","Special Educator","Occupational Therapist","Speech Therapist","Behaviour Therapist"];
const SRC={job_board:"Job boards",careers:"School careers pages",instagram:"Instagram"};
const SITE={indeed:"Indeed",linkedin:"LinkedIn",naukri:"Naukri",careers:"Careers page",instagram:"Instagram"};
const $=id=>document.getElementById(id);
const esc=s=>String(s==null?"":s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const IST="Asia/Kolkata";
const istDay=d=>new Intl.DateTimeFormat("en-CA",{timeZone:IST}).format(d);
const fmtDay=s=>new Date(s+"T12:00:00+05:30").toLocaleDateString("en-IN",{day:"numeric",month:"short",timeZone:IST});
const fmtWhen=iso=>new Date(iso).toLocaleString("en-IN",{day:"numeric",month:"short",hour:"numeric",minute:"2-digit",timeZone:IST});

let D=null,POSTS=[],SCHOOLS=[],SCH={},CITY={};
let saved=new Set();try{saved=new Set(JSON.parse(localStorage.getItem("cj_saved2")||"[]"))}catch(e){}
const persist=()=>{try{localStorage.setItem("cj_saved2",JSON.stringify([...saved]))}catch(e){}};
const S={q:"",city:"",role:"",src:"",win:"new",school:"",stype:"",view:"list",limit:50};

function prep(p,today){
  const eff=p.posted||istDay(new Date(p.first_seen));
  p.days=Math.max(0,Math.round((Date.parse(today+"T00:00:00Z")-Date.parse(eff+"T00:00:00Z"))/864e5));
  p.eff=eff;const L=D.latest[p.city];
  p.isNew=!!(L&&!L.first&&p.run===L.id);
  const lastRun=L&&L.finished_at?Date.parse(L.finished_at):0;
  // seen again the last time its school was read (schools are read in round-robin buckets); else the city's latest run
  p.still=p.still!=null?p.still:Date.parse(p.last_seen)>=lastRun-6*3600e3;
  p.text=[p.title,p.school,p.location,p.snippet].join(" ").toLowerCase();
  return p;
}

// Any API call that comes back 401 means the sign-in has ended: go to the sign-in page and come back here after.
const toLogin=()=>{location.replace("/login?next="+encodeURIComponent(location.pathname+location.search+location.hash))};
async function api(url){
  const r=await fetch(url,{cache:"no-store",credentials:"same-origin"});
  if(r.status===401){toLogin();throw Object.assign(new Error("signed out"),{signedOut:true})}
  return r;
}

async function load(){
  try{
    const r=await api("/api/schools");
    if(!r.ok)throw new Error(r.status);
    D=await r.json();CITY=Object.fromEntries(D.cities.map(c=>[c.key,c.name]));
    const today=istDay(new Date());
    POSTS=D.posts.map(p=>prep(p,today)).sort((a,b)=>(b.isNew-a.isNew)||a.days-b.days||(b.first_seen>a.first_seen?1:-1));
    SCH=Object.fromEntries(D.schools.map(s=>[s.id,s]));
    SCHOOLS=D.schools.sort((a,b)=>a.city.localeCompare(b.city)||a.name.localeCompare(b.name));
    if(S.win==="new"&&!POSTS.some(p=>p.isNew))S.win="7";
    renderStatus();fillSchools();render();
    if(D.running.length)setTimeout(load,90000);
  }catch(e){
    if(e&&e.signedOut)return;
    console.error(e);
    $("status").innerHTML=`<div class="banner warn"><div><div class="k">Can't load postings</div><div class="t">The server didn't answer. Refresh the page in a minute.</div></div></div>`;
    $("list").innerHTML="";
  }
}

function renderStatus(){
  const L=D.latest,keys=D.cities.map(c=>c.key);
  const done=keys.filter(k=>L[k]);
  if(!done.length){
    $("lastRun").textContent=D.running.length?"collecting now…":"not yet";
    $("status").innerHTML=`<div class="banner"><div><div class="k">${D.running.length?"First collection in progress":"Waiting for the first collection"}</div><div class="t">Each city's first run also finds every school's website, careers page and Instagram, so it takes 20–40 minutes. This page refreshes itself.</div></div></div>`;
    return;
  }
  const last=done.map(k=>L[k].finished_at).sort().pop();$("lastRun").textContent=fmtWhen(last);
  const pills=keys.map(k=>{const x=L[k];
    if(!x)return `<span class="pill part">${esc(CITY[k])} · ${D.running.includes(k)?"running":"not run yet"}</span>`;
    const st=x.stats||{},probs=[];
    if(st.instagram&&st.instagram.blocked)probs.push("Instagram blocked");
    const boards=st.boards?Object.values(st.boards):[];
    if(boards.length&&boards.every(b=>!b.kept&&b.failed_searches))probs.push("job boards blocked");
    const cls=x.status==="failed"?"bad":probs.length?"part":"good";
    const rr=st.rr?`Round-robin: buckets ${rrRange(st.rr)} of ${st.rr.n}, cycle ${st.rr.cycle} · ${st.rr.schools} schools this run${st.rr.hot?" + "+st.rr.hot+" hot":""}`:"";
    const tip=[rr,st.discovery?`${st.discovery.websites} websites, ${st.discovery.careers_pages} careers pages, ${st.discovery.instagram} Instagram accounts found`:"",
      st.instagram&&st.instagram.blocked?`Instagram: ${st.instagram.blocked}`:""].filter(Boolean).join("\n");
    return `<span class="pill ${cls}" title="${esc(tip)}">${esc(CITY[k])} · ${x.new_posts} new${probs.length?" · "+probs.join(", "):""}${st.rr?` · <span class="rr">buckets ${rrRange(st.rr)}/${st.rr.n}</span>`:""}</span>`}).join("");
  const rrs=keys.filter(k=>L[k]&&L[k].stats&&L[k].stats.rr).map(k=>{const r=L[k].stats.rr;
    return `${esc(CITY[k])}: buckets ${rrRange(r)} of ${r.n}, cycle ${r.cycle} · ${r.schools} schools this run`});
  const anyIg=done.some(k=>L[k].stats&&L[k].stats.instagram&&L[k].stats.instagram.blocked);
  $("status").innerHTML=`<div class="banner ${anyIg?"soft":"ok"}"><div>
    <div class="k">Last update · ${esc(fmtWhen(last))}${D.running.length?" · "+D.running.length+" running now":""}</div>
    <div class="t">${anyIg?"Instagram turned away some of last night's checks, so a few Instagram hiring posts may be missing until the next run.":"Every city was checked in the latest update: school careers pages and job boards."}</div>
    <div class="pills">${pills}</div>${rrs.length?`<div class="t rrline">Round-robin · ${rrs.join(" · ")}</div>`:""}</div></div>`;
}

// "3–6" for consecutive buckets (1-based, as people count), "9, 1–3" when a run wraps round to the start
function rrRange(r){const b=(r.buckets||[]).map(x=>x+1);if(!b.length)return "–";
  const parts=[];let s=b[0],p=b[0];for(const x of b.slice(1)){if(x===p+1){p=x;continue}parts.push(s===p?""+s:s+"–"+p);s=p=x}
  parts.push(s===p?""+s:s+"–"+p);return parts.join(", ")}
const typeOk=s=>!S.stype||(S.stype==="CBSE"?!!s.aff_no:s.type===S.stype);
function fillSchools(){
  const cur=S.school;const list=SCHOOLS.filter(s=>!S.city||s.city===S.city);
  const counts={};POSTS.forEach(p=>{if(p.school_id)counts[p.school_id]=(counts[p.school_id]||0)+1});
  $("school").innerHTML=`<option value="">${S.city?"Every school in "+esc(CITY[S.city]):"Every school"}</option>`+
    list.map(s=>`<option value="${esc(s.id)}" ${s.id===cur?"selected":""}>${esc(s.name)}${counts[s.id]?" ("+counts[s.id]+")":""}</option>`).join("");
  if(cur&&!list.some(s=>s.id===cur))S.school="";
}

function base(ignore){
  const q=S.q.trim().toLowerCase();
  return POSTS.filter(p=>{
    if(S.view==="saved"&&!saved.has(p.id))return false;
    if(ignore!=="city"&&S.city&&p.city!==S.city)return false;
    if(ignore!=="role"&&S.role&&p.role!==S.role)return false;
    if(ignore!=="src"&&S.src&&p.source!==S.src)return false;
    if(ignore!=="win"&&S.view!=="saved"){
      if(S.win==="new"&&!p.isNew)return false;
      if(S.win==="7"&&p.days>=7)return false;
      if(S.win==="30"&&p.days>=30)return false;
    }
    if(S.school&&p.school_id!==S.school)return false;
    if(S.stype&&(S.stype==="CBSE"?!(SCH[p.school_id]&&SCH[p.school_id].aff_no):p.type!==S.stype))return false;
    if(q&&!p.text.includes(q))return false;
    return true;
  });
}

function navBtns(id,attr,field,items,src){
  $(id).innerHTML=items.map(([v,l])=>{const n=v?src.filter(p=>p[field]===v).length:src.length;
    return `<button class="${S[attr]===v?"on":""}" data-${attr}="${esc(v)}"><span class="l">${esc(l)}</span><span class="badge ghost">${n}</span></button>`}).join("");
}
function renderNav(){
  navBtns("cityNav","city","city",[["","All cities"],...D.cities.map(c=>[c.key,c.name])],base("city"));
  navBtns("roleNav","role","role",[["","All roles"],...ROLES.map(r=>[r,r])],base("role"));
  const srcs=Object.entries(SRC).filter(([k])=>k!=="instagram"||POSTS.some(p=>p.source==="instagram"));
  navBtns("srcNav","src","source",[["","Everywhere"],...srcs],base("src"));
}
function renderStats(){
  const nw=POSTS.filter(p=>p.isNew&&(!S.city||p.city===S.city));
  $("newToday").textContent=nw.length;
  $("stats").innerHTML=ROLES.map(r=>{const all=POSTS.filter(p=>p.role===r&&p.days<30&&(!S.city||p.city===S.city)).length,n=nw.filter(p=>p.role===r).length;
    return `<div class="stat ${S.role===r?"on":""}" data-role="${esc(r)}"><div class="r">${r}s</div><div class="v">${all}</div><div class="d">${n?"+"+n+" new":"no new"}</div></div>`}).join("");
  const w=base("win");
  $("cnew").textContent=w.filter(p=>p.isNew).length;$("c7").textContent=w.filter(p=>p.days<7).length;
  $("c30").textContent=w.filter(p=>p.days<30).length;$("call").textContent=w.length;
  document.querySelectorAll("#tabs button").forEach(b=>b.classList.toggle("on",S.view==="list"&&b.dataset.win===S.win));
  $("savedCount").textContent=saved.size?`(${saved.size})`:"";
  $("h1").textContent=S.city?`School job postings in ${CITY[S.city]}`:"School job postings";
}
function when(p){
  const d=p.days===0?"today":p.days===1?"yesterday":fmtDay(p.eff);
  if(p.source==="careers")return `On careers page since ${d}${p.still?"":" · no longer listed"}`;
  if(p.source==="instagram")return `Posted on Instagram ${d}`;
  return `${p.posted?"Posted":"Listed"} ${d}`;
}
function cbseLine(s){if(!s||!s.aff_no)return "";
  return `<span class="muted"> · CBSE aff. ${esc(s.aff_no)}${s.head?" · Principal: "+esc(s.head):""}</span>`}
function card(p){
  const srcs=p.sources.map((s,i)=>`<a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${i?"also ":""}${esc(SITE[s.site]||s.site)}${s.recruiter?" · via recruiter":""}</a>`).join("");
  return `<div class="card ${p.isNew?"new":""}">
    <div>
      <div class="kick">${esc(p.role)} · ${esc(p.school)} · ${esc(CITY[p.city]||p.city)}</div>
      <div class="jt">${esc(p.title)}</div>
      <div class="meta">${esc(p.location||"")}${cbseLine(SCH[p.school_id])}</div>
      ${p.snippet&&p.snippet!==p.title?`<div class="snip">${esc(p.snippet)}</div>`:""}
      <div class="chips"><span class="srcchip ${esc(p.source)}">${SRC[p.source]||esc(p.source)}</span>${p.type?`<span class="chip">${esc(p.type)}</span>`:""}${p.sources.some(s=>s.recruiter)?'<span class="chip">Via recruiter</span>':""}${p.isNew?'<span class="chip s">New</span>':""}</div>
    </div>
    <div class="side">
      <div class="src">${srcs}</div>
      <div class="when">${esc(when(p))}</div>
      <div class="acts"><button class="star ${saved.has(p.id)?"on":""}" data-save="${esc(p.id)}" aria-label="Save posting">${saved.has(p.id)?"★":"☆"}</button><a class="btn primary" href="${esc(p.url)}" target="_blank" rel="noopener noreferrer">Open ↗</a></div>
    </div></div>`;
}
const groupOf=p=>p.isNew?"New in latest update":p.days===0?"Today":p.days===1?"Yesterday":p.days<7?"Earlier this week":p.days<30?"Earlier this month":"Older";
function renderList(){
  if(S.view==="schools")return renderSchools();
  const rows=base();
  if(!rows.length){
    $("list").innerHTML=`<div class="empty">${S.view==="saved"?"Nothing saved yet. Tap ☆ on a posting to keep it here.":!POSTS.length?"No postings yet. They appear after each city's first run.":S.win==="new"?"No new postings in the latest update for these filters. Try “This week”.":"No postings match these filters."}</div>`;
    $("moreBtn").hidden=true;return}
  const counts={};rows.forEach(p=>{const g=groupOf(p);counts[g]=(counts[g]||0)+1});
  let html="",cur=null;
  rows.slice(0,S.limit).forEach(p=>{const g=groupOf(p);if(g!==cur){html+=`<div class="group">${g}<span>${counts[g]}</span></div>`;cur=g}html+=card(p)});
  $("list").innerHTML=html;$("moreBtn").hidden=rows.length<=S.limit;
}
function renderSchools(){
  const q=S.q.trim().toLowerCase();
  const list=SCHOOLS.filter(s=>(!S.city||s.city===S.city)&&typeOk(s)&&(!q||(s.name+" "+(s.area||"")).toLowerCase().includes(q)));
  const open={};POSTS.forEach(p=>{if(p.school_id&&p.days<30)open[p.school_id]=(open[p.school_id]||0)+1});
  const link=(u,l)=>`<a href="${esc(u.startsWith("http")?u:"https://"+u)}" target="_blank" rel="noopener noreferrer">${esc(l)}</a>`;
  const miss=s=>`<span class="muted">${s.checked?"not found":"checking soon"}</span>`;
  $("list").innerHTML=`<p class="lede" style="margin:0 0 12px">${list.length} schools tracked${S.city?" in "+esc(CITY[S.city]):""}. Websites and careers pages are found automatically; schools without a careers page are still covered through job boards.</p>
  <table class="sch"><thead><tr><th>School</th><th>City</th><th>Type</th><th>Website</th><th>Careers page</th><th>Instagram</th><th>Openings (30 days)</th></tr></thead><tbody>${
  list.map(s=>`<tr><td>${esc(s.name)}<div class="muted">${esc(s.area||"")}${s.district&&(s.district||"").toLowerCase()!==(s.area||"").toLowerCase()?" · "+esc(s.district):""}</div>${s.aff_no?`<div class="muted">CBSE aff. ${esc(s.aff_no)}${s.head?" · "+esc(s.head):""}</div>`:""}</td><td>${esc(CITY[s.city])}</td><td>${esc(s.type||"")}</td>
    <td>${s.website?link(s.website,s.website.replace(/^https?:\/\//,"")):miss(s)}</td>
    <td>${s.careers.length?s.careers.map((u,i)=>link(u,i?"more":"open")).join(" · "):miss(s)}</td>
    <td>${s.instagram?link("https://www.instagram.com/"+s.instagram+"/","@"+s.instagram):'<span class="muted">–</span>'}</td>
    <td>${open[s.id]?`<a href="#" data-pick="${esc(s.id)}">${open[s.id]}</a>`:'<span class="muted">0</span>'}</td></tr>`).join("")}</tbody></table>`;
  $("moreBtn").hidden=true;
}
function render(){renderNav();renderStats();renderList()}
function setView(v){S.view=v;document.querySelectorAll(".seg button").forEach(b=>b.classList.toggle("on",b.dataset.view===v));
  $("tabs").style.display=v==="list"?"":"none";$("school").style.display=v==="schools"?"none":"";}

document.addEventListener("click",e=>{
  const t=e.target.closest("[data-city],[data-role],[data-src],[data-win],[data-view],[data-save],[data-pick]");if(!t)return;
  if(t.dataset.save){const id=t.dataset.save;saved.has(id)?saved.delete(id):saved.add(id);persist();render();return}
  if(t.dataset.pick){e.preventDefault();const s=SCHOOLS.find(x=>x.id===t.dataset.pick);if(!s)return;
    S.city=s.city;S.win="30";fillSchools();S.school=s.id;$("school").value=s.id;setView("list")}
  if(t.dataset.city!==undefined){S.city=t.dataset.city;fillSchools()}
  if(t.dataset.role!==undefined)S.role=(t.classList.contains("stat")&&S.role===t.dataset.role)?"":t.dataset.role;
  if(t.dataset.src!==undefined)S.src=t.dataset.src;
  if(t.dataset.win){S.win=t.dataset.win;if(S.view!=="list")setView("list")}
  if(t.dataset.view)setView(t.dataset.view);
  S.limit=50;render();
});
$("q").addEventListener("input",e=>{S.q=e.target.value;S.limit=50;render()});
["school","stype"].forEach(k=>$(k).addEventListener("change",e=>{S[k]=e.target.value;S.limit=50;render()}));
$("moreBtn").onclick=()=>{S.limit+=50;renderList()};
$("csv").onclick=()=>{
  const q=v=>`"${String(v==null?"":v).replace(/"/g,'""')}"`;let rows;
  if(S.view==="schools"){
    rows=[["City","School","Area","District","Type","CBSE affiliation","Principal","Website","Careers pages","Instagram"],...SCHOOLS.filter(s=>!S.city||s.city===S.city).map(s=>[CITY[s.city],s.name,s.area,s.district,s.type,s.aff_no,s.head,s.website,s.careers.join(" | "),s.instagram?"https://www.instagram.com/"+s.instagram+"/":""])];
  }else{
    rows=[["City","School","School type","Role","Title","Details","Found on","Link","Posted or first seen","Still listed"],...base().map(p=>[CITY[p.city],p.school,p.type,p.role,p.title,p.snippet,SRC[p.source],p.url,p.eff,p.still?"Yes":"No"])];
  }
  const a=document.createElement("a");a.href=URL.createObjectURL(new Blob(["﻿"+rows.map(r=>r.map(q).join(",")).join("\r\n")],{type:"text/csv"}));
  a.download=`cittaa-school-jobs-${S.view==="schools"?"schools-":""}${istDay(new Date())}.csv`;document.body.appendChild(a);a.click();a.remove();
};
load();
api("/api/me").then(r=>r.ok?r.json():null).then(m=>{
  if(!m||!m.email)return;const w=$("who");const nm=m.name||m.email;
  w.innerHTML=`<span class="av" aria-hidden="true">${esc(nm.trim().charAt(0).toUpperCase())}</span><span class="nm" title="${esc(m.email)}">${esc(nm)}</span><a class="out" href="/logout">Sign out</a>`;
  w.setAttribute("aria-label","Signed in as "+nm);w.hidden=false;
}).catch(()=>{});
})();
