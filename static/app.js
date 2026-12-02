(function(){
"use strict";
const ROLES=["Psychologist","Special Educator","Occupational Therapist","Speech Therapist","Behaviour Therapist"];
const SITE_LABEL={linkedin:"LinkedIn",indeed:"Indeed",naukri:"Naukri",google:"Google Jobs"};
const SITES=Object.keys(SITE_LABEL);
const $=id=>document.getElementById(id);
const esc=s=>String(s==null?"":s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const IST="Asia/Kolkata";
const istDay=d=>new Intl.DateTimeFormat("en-CA",{timeZone:IST}).format(d); // YYYY-MM-DD
const fmtDay=s=>new Date(s+"T12:00:00+05:30").toLocaleDateString("en-IN",{day:"numeric",month:"short",timeZone:IST});
const fmtWhen=iso=>new Date(iso).toLocaleString("en-IN",{day:"numeric",month:"short",hour:"numeric",minute:"2-digit",timeZone:IST});

let JOBS=[],LATEST=null,RUNNING=false;
let saved=new Set();try{saved=new Set(JSON.parse(localStorage.getItem("cj_saved")||"[]"))}catch(e){}
const persist=()=>{try{localStorage.setItem("cj_saved",JSON.stringify([...saved]))}catch(e){}};
const S={q:"",role:"",src:"",win:"new",state:"",city:"",mode:"",exp:"",view:"list",limit:50};

function expMin(s){if(!s)return null;const m=String(s).match(/(\d+)/);return m?+m[1]:(/fresher/i.test(s)?0:null)}
function salary(j){
  if(j.smin==null&&j.smax==null)return "";
  const cur=(j.scur||"INR").toUpperCase(), sym=cur==="INR"?"₹":cur+" ";
  const iv=(j.sint||"yearly").toLowerCase();
  if(cur==="INR"&&iv==="yearly"){const l=v=>v==null?null:(v/1e5).toFixed(v>=1e6?0:1).replace(/\.0$/,"");
    const a=l(j.smin),b=l(j.smax);return `₹${a&&b&&a!==b?a+"–"+b:(a||b)} LPA`}
  const n=v=>v==null?null:Math.round(v).toLocaleString("en-IN");const a=n(j.smin),b=n(j.smax);
  const per={monthly:"/month",weekly:"/week",daily:"/day",hourly:"/hour",yearly:"/year"}[iv]||"";
  return `${sym}${a&&b&&a!==b?a+"–"+b:(a||b)}${per}`;
}
function prep(j,today){
  const eff=j.posted||istDay(new Date(j.first_seen));
  const days=Math.max(0,Math.round((Date.parse(today+"T00:00:00Z")-Date.parse(eff+"T00:00:00Z"))/864e5));
  j.eff=eff;j.days=days;j.isNew=!!(LATEST&&!LATEST.backfill&&j.run===LATEST.id);
  j.siteKeys=j.sources.map(s=>s.site);j.emin=expMin(j.exp);j.sal=salary(j);
  j.text=[j.title,j.company,j.city,j.state,j.location].join(" ").toLowerCase();
  return j;
}

async function load(){
  try{
    const r=await fetch("/api/jobs",{cache:"no-store"});
    if(r.status===401){location.href="/login?next=/";return}
    if(!r.ok)throw new Error(r.status);
    const d=await r.json();LATEST=d.latest_run;RUNNING=d.running;
    const today=istDay(new Date());
    JOBS=d.jobs.map(j=>prep(j,today)).sort((a,b)=>(b.isNew-a.isNew)||a.days-b.days||(b.first_seen>a.first_seen?1:-1));
    if(!LATEST||!LATEST.new_jobs||LATEST.backfill){if(S.win==="new"&&!JOBS.some(j=>j.isNew))S.win="7"}
    fillStates();fillCities();renderStatus();render();
    if(RUNNING)setTimeout(load,60000);
  }catch(e){
    $("status").innerHTML=`<div class="banner warn"><div><div class="k">Can't load postings</div><div class="t">The server didn't answer. Refresh the page in a minute.</div></div></div>`;
    $("list").innerHTML="";
  }
}

function renderStatus(){
  if(!LATEST){
    $("lastRun").textContent=RUNNING?"collecting now…":"not yet";
    $("status").innerHTML=`<div class="banner"><div><div class="k">${RUNNING?"First collection in progress":"Waiting for the first collection"}</div><div class="t">${RUNNING?"Postings from the last 30 days are being gathered. This takes 15–30 minutes; the page refreshes itself.":"The first run starts after deployment; postings appear here when it finishes."}</div></div></div>`;
    return;
  }
  $("lastRun").textContent=fmtWhen(LATEST.finished_at||LATEST.started_at);
  const st=LATEST.stats||{};
  const pills=SITES.map(s=>{const x=st[s];if(!x)return "";
    const bad=x.kept===0&&(x.failed_searches>0||x.found===0), part=!bad&&x.failed_searches>0;
    return `<span class="pill ${bad?"bad":part?"part":"good"}" title="${esc((x.errors||[]).join("\n"))}">${SITE_LABEL[s]} · ${bad?(x.failed_searches?"blocked":"none found"):x.kept+" postings"}${part?" (some searches failed)":""}</span>`}).join("");
  const anyBad=SITES.some(s=>st[s]&&st[s].kept===0);
  $("status").innerHTML=`<div class="banner ${LATEST.status==="failed"?"warn":anyBad?"soft":"ok"}"><div>
    <div class="k">Last update · ${esc(fmtWhen(LATEST.finished_at||LATEST.started_at))}${LATEST.backfill?" · first fill, last 30 days":""}${RUNNING?" · update running now":""}</div>
    <div class="t">${LATEST.status==="failed"?"Last night's collection found nothing; the sites may have blocked it. It tries again tonight.":`${LATEST.new_jobs} new posting${LATEST.new_jobs===1?"":"s"} added${LATEST.seen_jobs?`; ${LATEST.seen_jobs} already listed were seen again`:""}.`}${anyBad&&LATEST.status!=="failed"?" Some sites returned nothing this time, so a few postings may be missing until the next run.":""}</div>
    <div class="pills">${pills}</div></div></div>`;
}

function fillStates(){
  const cur=$("state").value;const states=[...new Set(JOBS.map(j=>j.state).filter(Boolean))].sort();
  $("state").innerHTML=`<option value="">Every state</option>`+states.map(s=>`<option ${s===cur?"selected":""}>${esc(s)}</option>`).join("");
}

function fillCities(){
  const counts={};
  JOBS.forEach(j=>{if(j.city&&(!S.state||j.state===S.state))counts[j.city]=(counts[j.city]||0)+1});
  const cities=Object.keys(counts).sort((a,b)=>a.localeCompare(b));
  if(S.city&&!counts[S.city])S.city="";
  $("city").innerHTML=`<option value="">${S.state?"Every city in "+esc(S.state):"Every city"}</option>`+
    cities.map(c=>`<option value="${esc(c)}" ${c===S.city?"selected":""}>${esc(c)} (${counts[c]})</option>`).join("");
}

function base(ignore){
  const q=S.q.trim().toLowerCase();
  return JOBS.filter(j=>{
    if(S.view==="saved"&&!saved.has(j.id))return false;
    if(ignore!=="role"&&S.role&&j.role!==S.role)return false;
    if(ignore!=="src"&&S.src&&!j.siteKeys.includes(S.src))return false;
    if(ignore!=="win"&&S.view!=="saved"){
      if(S.win==="new"&&!j.isNew)return false;
      if(S.win==="7"&&j.days>=7)return false;
      if(S.win==="30"&&j.days>=30)return false;
    }
    if(S.state&&j.state!==S.state)return false;
    if(S.city&&j.city!==S.city)return false;
    if(S.mode==="remote"&&!j.remote)return false;
    if(S.mode==="onsite"&&j.remote)return false;
    if(S.exp!==""){const e=j.emin;if(e==null)return false;
      if(S.exp==="0"&&e>1)return false;if(S.exp==="2"&&(e<2||e>4))return false;if(S.exp==="5"&&e<5)return false}
    if(q&&!j.text.includes(q))return false;
    return true;
  });
}

function renderNav(){
  const fr=base("role");
  $("roleNav").innerHTML=[["","All roles"],...ROLES.map(r=>[r,r])].map(([v,l])=>{const n=v?fr.filter(j=>j.role===v).length:fr.length;
    return `<button class="${S.role===v?"on":""}" data-role="${esc(v)}"><span class="l">${l}</span><span class="badge ${S.role===v?"":"ghost"}">${n}</span></button>`}).join("");
  const fs=base("src");
  $("srcNav").innerHTML=[["","Every source"],...SITES.map(s=>[s,SITE_LABEL[s]])].map(([v,l])=>{const n=v?fs.filter(j=>j.siteKeys.includes(v)).length:fs.length;
    return `<button class="${S.src===v?"on":""}" data-src="${esc(v)}"><span class="l">${l}</span><span class="badge ghost">${n}</span></button>`}).join("");
}
function renderStats(){
  const nw=JOBS.filter(j=>j.isNew);
  $("newToday").textContent=nw.length;
  $("stats").innerHTML=ROLES.map(r=>{const all=JOBS.filter(j=>j.role===r&&j.days<30).length,n=nw.filter(j=>j.role===r).length;
    return `<div class="stat ${S.role===r?"on":""}" data-role="${esc(r)}"><div class="r">${r}s</div><div class="v">${all}</div><div class="d">${n?"+"+n+" new":"no new"}</div></div>`}).join("");
  const w=base("win");
  $("cnew").textContent=w.filter(j=>j.isNew).length;$("c7").textContent=w.filter(j=>j.days<7).length;
  $("c30").textContent=w.filter(j=>j.days<30).length;$("call").textContent=w.length;
  document.querySelectorAll("#tabs button").forEach(b=>b.classList.toggle("on",S.view!=="saved"&&b.dataset.win===S.win));
  $("savedCount").textContent=saved.size?`(${saved.size})`:"";
}
function when(j){
  if(!j.posted)return `Listed ${j.days===0?"today":j.days===1?"yesterday":fmtDay(j.eff)}`;
  return `Posted ${j.days===0?"today":j.days===1?"yesterday":fmtDay(j.eff)}`;
}
function card(j){
  const loc=[j.city,j.state].filter(Boolean).join(", ")||j.location||"India";
  const srcs=j.sources.map((s,i)=>`<a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${i?"also ":""}${esc(SITE_LABEL[s.site]||s.site)}</a>`).join("");
  return `<div class="card ${j.isNew?"new":""}">
    <div>
      <div class="kick">${esc(j.role)} · ${esc(loc)}</div>
      <div class="jt">${esc(j.title)}</div>
      <div class="meta">${esc(j.company||"Organisation not listed")}</div>
      <div class="chips">${j.type?`<span class="chip p">${esc(j.type.replace(/(^|, )\w/g,m=>m.toUpperCase()))}</span>`:""}${j.remote?'<span class="chip">Remote</span>':""}${j.exp?`<span class="chip">${esc(j.exp)}</span>`:""}${j.sal?`<span class="chip t">${esc(j.sal)}</span>`:""}${j.isNew?'<span class="chip s">New</span>':""}</div>
    </div>
    <div class="side">
      <div class="src">${srcs}</div>
      <div class="when">${when(j)}</div>
      <div class="acts"><button class="star ${saved.has(j.id)?"on":""}" data-save="${esc(j.id)}" title="Save" aria-label="Save posting">${saved.has(j.id)?"★":"☆"}</button><a class="btn primary" href="${esc(j.url)}" target="_blank" rel="noopener noreferrer">Open posting ↗</a></div>
    </div></div>`;
}
function groupOf(j){return j.isNew?"New in latest update":j.days===0?"Today":j.days===1?"Yesterday":j.days<7?"Earlier this week":j.days<30?"Earlier this month":"Older"}
function renderList(){
  const rows=base();
  if(!rows.length){
    $("list").innerHTML=`<div class="empty">${S.view==="saved"?"Nothing saved yet. Tap ☆ on a posting to keep it here.":!JOBS.length?"No postings yet.":S.win==="new"?"No new postings in the latest update for these filters. Try “This week”.":"No postings match these filters."}</div>`;
    $("moreBtn").hidden=true;return}
  const counts={};rows.forEach(j=>{const g=groupOf(j);counts[g]=(counts[g]||0)+1});
  let html="",cur=null;
  rows.slice(0,S.limit).forEach(j=>{const g=groupOf(j);if(g!==cur){html+=`<div class="group">${g}<span>${counts[g]}</span></div>`;cur=g}html+=card(j)});
  $("list").innerHTML=html;$("moreBtn").hidden=rows.length<=S.limit;
}
function render(){renderNav();renderStats();renderList()}

document.addEventListener("click",e=>{
  const t=e.target.closest("[data-role],[data-src],[data-win],[data-view],[data-save]");if(!t)return;
  if(t.dataset.save){const id=t.dataset.save;saved.has(id)?saved.delete(id):saved.add(id);persist();render();return}
  if(t.dataset.role!==undefined)S.role=(t.classList.contains("stat")&&S.role===t.dataset.role)?"":t.dataset.role;
  if(t.dataset.src!==undefined)S.src=t.dataset.src;
  if(t.dataset.win){S.win=t.dataset.win;if(S.view==="saved"){S.view="list";document.querySelectorAll(".seg button").forEach(b=>b.classList.toggle("on",b.dataset.view==="list"))}}
  if(t.dataset.view){S.view=t.dataset.view;document.querySelectorAll(".seg button").forEach(b=>b.classList.toggle("on",b===t))}
  S.limit=50;render();
});
$("q").addEventListener("input",e=>{S.q=e.target.value;S.limit=50;render()});
["state","city","mode","exp"].forEach(k=>$(k).addEventListener("change",e=>{S[k]=e.target.value;
  if(k==="state"){S.city="";fillCities()}
  if(k==="city"&&S.city&&!S.state){const j=JOBS.find(x=>x.city===S.city);if(j&&j.state){S.state=j.state;$("state").value=j.state;fillCities()}}
  S.limit=50;render()}));
$("moreBtn").onclick=()=>{S.limit+=50;renderList()};
$("csv").onclick=()=>{
  const rows=base();const head=["Role","Title","Organisation","City","State","Location","Remote","Job type","Experience","Salary","Posted","First listed","Link","Also on"];
  const q=v=>`"${String(v==null?"":v).replace(/"/g,'""')}"`;
  const csv=[head,...rows.map(j=>[j.role,j.title,j.company,j.city,j.state,j.location,j.remote?"Yes":"",j.type,j.exp,j.sal,j.posted,istDay(new Date(j.first_seen)),j.url,j.sources.slice(1).map(s=>SITE_LABEL[s.site]+": "+s.url).join(" | ")])].map(r=>r.map(q).join(",")).join("\r\n");
  const a=document.createElement("a");a.href=URL.createObjectURL(new Blob(["﻿"+csv],{type:"text/csv"}));
  a.download=`cittaa-jobs-${istDay(new Date())}.csv`;document.body.appendChild(a);a.click();a.remove();
};
load();
fetch("/api/me",{cache:"no-store"}).then(r=>r.ok?r.json():null).then(m=>{
  if(!m||!m.email)return;const w=$("who");
  w.innerHTML=`<span class="nm">${esc(m.name||m.email)}</span><a href="/logout">Sign out</a>`;w.hidden=false;
}).catch(()=>{});
})();
