(function(){
"use strict";
const ROLES=["Psychologist","Special Educator","Occupational Therapist","Speech Therapist","Behaviour Therapist"];
const SRC={careers:"Careers page",instagram:"Instagram",job_board:"Job board",recruiter:"Via recruiter"};
const SITE={indeed:"Indeed",linkedin:"LinkedIn",naukri:"Naukri",careers:"Careers page",instagram:"Instagram"};
const STATUSES=["new","contacted","meeting","won","lost"];
const STATUS_L={new:"New",contacted:"Contacted",meeting:"Meeting",won:"Won",lost:"Lost"};
const PAGE=40;
const $=id=>document.getElementById(id);
const esc=s=>String(s==null?"":s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const IST="Asia/Kolkata";
const istDay=d=>new Intl.DateTimeFormat("en-CA",{timeZone:IST}).format(d);
const fmtDay=s=>new Date(s+"T12:00:00+05:30").toLocaleDateString("en-IN",{day:"numeric",month:"short",timeZone:IST});
const fmtWhen=iso=>new Date(iso).toLocaleString("en-IN",{day:"numeric",month:"short",hour:"numeric",minute:"2-digit",timeZone:IST});
const nf=n=>Number(n||0).toLocaleString("en-IN");
const title=s=>String(s||"").toLowerCase().replace(/\b([a-z])/g,m=>m.toUpperCase());
const initials=n=>String(n||"?").trim().split(/[\s@.]+/).filter(Boolean).slice(0,2).map(w=>w[0].toUpperCase()).join("")||"?";
function ago(iso){const h=(Date.now()-Date.parse(iso))/36e5;
  if(h<1)return "just now";if(h<24)return Math.round(h)+"h ago";const d=Math.round(h/24);return d===1?"yesterday":d+" days ago"}
const ICON={
  ext:'<svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M8 4H5a1 1 0 00-1 1v10a1 1 0 001 1h10a1 1 0 001-1v-3M11 4h5v5M16 4l-7 7" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  globe:'<svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><circle cx="10" cy="10" r="7" stroke="currentColor" stroke-width="1.6"/><path d="M3 10h14M10 3c2 2.2 2.8 4.5 2.8 7s-.8 4.8-2.8 7c-2-2.2-2.8-4.5-2.8-7S8 5.2 10 3z" stroke="currentColor" stroke-width="1.6"/></svg>',
  copy:'<svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><rect x="7" y="7" width="9" height="9" rx="2" stroke="currentColor" stroke-width="1.6"/><path d="M13 7V5a1 1 0 00-1-1H5a1 1 0 00-1 1v7a1 1 0 001 1h2" stroke="currentColor" stroke-width="1.6"/></svg>',
  flag:'<svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M5 17V4m0 0h9l-2 3.5L14 11H5" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  ok:'<svg class="ic" viewBox="0 0 20 20" fill="none" aria-hidden="true"><circle cx="10" cy="10" r="8" stroke="currentColor" stroke-width="1.7"/><path d="M6.5 10.2l2.3 2.3 4.7-4.8" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  warn:'<svg class="ic" viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M10 3l8 14H2L10 3z" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/><path d="M10 8v4m0 2.5v.1" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>',
  search:'<svg viewBox="0 0 24 24" width="20" height="20" fill="none" aria-hidden="true"><circle cx="11" cy="11" r="6.5" stroke="currentColor" stroke-width="1.8"/><path d="M16 16l4 4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>',
  x:'<svg viewBox="0 0 20 20" width="12" height="12" fill="none" aria-hidden="true"><path d="M5 5l10 10M15 5L5 15" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>'};

let D=null,POSTS=[],CITY={},CLAIMS=new Map(),ME=null,MYNAME="";
let IS_ADMIN=false,ADMIN_CITIES=[],ADMIN_OWNER=[];const RUNNING=new Set();
let ONB=new Map(),ONB_ON=false;   // won leads onboarded to portal.cittaa.in (app/onboarding.py)
const PREF_KEY="sl_prefs_v2";
const S={view:"leads",segment:"school",q:"",city:"",district:"",role:"",src:"",status:"",win:"all",unclaimed:false,sort:"new",school:"",schoolName:"",limit:PAGE};
try{Object.assign(S,JSON.parse(localStorage.getItem(PREF_KEY)||"{}"))}catch(e){}
S.q="";S.school="";S.schoolName="";S.limit=PAGE;
if(S.segment!=="university")S.segment="school";
if(S.sort!=="priority")S.sort="new";
if(S.pv!==2){S.win="all";S.pv=2}  // one-time: retire the old 7-day default so no still-open lead stays hidden
if(!["today","7","30","all"].includes(S.win))S.win="all";
if(S.view==="admin")S.view="leads";  // admin is confirmed per session via /api/me, not restored blind
const savePrefs=()=>{try{localStorage.setItem(PREF_KEY,JSON.stringify({pv:2,view:S.view,segment:S.segment,city:S.city,role:S.role,win:S.win,unclaimed:S.unclaimed,sort:S.sort}))}catch(e){}};
const SEG_L=()=>S.segment==="university"?"universities":"schools";
const segWord=n=>S.segment==="university"?(n===1?"institution":"institutions"):(n===1?"school":"schools");
const segc=c=>S.segment==="university"?(c.uni||{total:0,checked:0,read:0,websites:0,careers:0,instagram:0,cbse:0}):c;
const SCHOOL_DTYPES=[["","Every type"],["K-12","K-12"],["International","International"],["Special","Special"],["CBSE","CBSE affiliated"]];
const UNI_DTYPES=[["","Every type"],["University","University"],["College","College"]];

// Any API call that comes back 401 means the sign-in has ended: go to the sign-in page and come back here after.
const toLogin=()=>{location.replace("/login?next="+encodeURIComponent(location.pathname+location.search+location.hash))};
async function api(url,opts){
  const r=await fetch(url,Object.assign({cache:"no-store",credentials:"same-origin"},opts||{}));
  if(r.status===401){toLogin();throw Object.assign(new Error("signed out"),{signedOut:true})}
  return r;
}
let toastT=0;
function toast(msg){const t=$("toast");t.textContent=msg;t.classList.add("on");clearTimeout(toastT);toastT=setTimeout(()=>t.classList.remove("on"),2600)}

// ---------- data ----------
function prep(p,today,now){
  p.hours=Math.max(0,(now-Date.parse(p.first_seen))/36e5);
  p.day=istDay(new Date(p.first_seen));
  p.isToday=p.day===today;
  p.days=Math.floor(p.hours/24);
  const L=D.latest[p.city],lastRun=L&&L.finished_at?Date.parse(L.finished_at):0;
  // seen again the last time its school was read (schools are read in round-robin buckets); else the city's latest run
  p.still=p.still!=null?p.still:Date.parse(p.last_seen)>=lastRun-6*3600e3;
  p.recruiter=(p.sources||[]).some(s=>s.recruiter);
  p.dkey=(p.district||"").toUpperCase();
  p.text=[p.title,p.school,p.location,p.snippet,p.district,p.role,CITY[p.city]].join(" ").toLowerCase();
  return p;
}
async function load(silent){
  try{
    const [r,c,o]=await Promise.all([api("/api/schools"),api("/api/claims"),api("/api/onboarding").catch(()=>null)]);
    if(!r.ok)throw new Error(r.status);
    if(o&&o.ok){const j=await o.json();ONB=new Map(j.onboarded.map(x=>[x.post_id,x]));ONB_ON=!!j.enabled}
    D=await r.json();CITY=Object.fromEntries(D.cities.map(x=>[x.key,x.name]));
    if(c.ok)setClaims(await c.json());
    const today=istDay(new Date()),now=Date.now();
    POSTS=D.posts.map(p=>prep(p,today,now)).sort((a,b)=>a.hours-b.hours);
    if(S.city&&!CITY[S.city])S.city="";
    fillSelects();render();
  }catch(e){
    if(e&&e.signedOut)return;
    console.error(e);
    if(silent)return;
    $("banner").innerHTML=`<div class="banner bad" role="alert">${ICON.warn}<div><b>Can't load leads.</b> <span class="t">The server didn't answer. Refresh the page in a minute.</span></div></div>`;
    $("list").innerHTML="";$("kpis").innerHTML="";$("cities").innerHTML="";
  }
}
function setClaims(body){
  CLAIMS=new Map(body.claims.map(c=>[c.post_id,c]));ME=(body.me||"").toLowerCase();
}
const claimOf=p=>CLAIMS.get(p.id);
const isMine=c=>!!c&&(c.email||"").toLowerCase()===ME;
function schoolClaim(p){ // someone else already working another lead at the same school
  if(!p.school_id)return null;
  for(const q of POSTS){if(q.school_id===p.school_id&&q.id!==p.id){const c=CLAIMS.get(q.id);if(c&&!isMine(c)&&c.status!=="lost")return c}}
  return null;
}

// ---------- health ----------
function cityHealth(k){
  const x=D.latest[k];
  if(D.running.includes(k))return {cls:"run",label:"Running now"};
  if(!x)return {cls:"idle",label:"Not run yet"};
  if(x.status==="failed")return {cls:"bad",label:"Failed"};
  if(x.finished_at&&Date.now()-Date.parse(x.finished_at)>26*36e5)return {cls:"warn",label:"Overdue"};
  const st=x.stats||{},boards=st.boards?Object.values(st.boards):[];
  if(x.status==="partial"||(st.instagram&&st.instagram.blocked)||(boards.length&&boards.every(b=>!b.kept&&b.failed_searches)))return {cls:"warn",label:"Partial"};
  return {cls:"ok",label:"Healthy"};
}
function renderHealth(){
  const keys=D.cities.map(c=>c.key),hs=keys.map(k=>[k,cityHealth(k)]);
  const bad=hs.filter(([,h])=>h.cls==="bad"),warn=hs.filter(([,h])=>h.cls==="warn"),idle=hs.filter(([,h])=>h.cls==="idle");
  const fin=keys.map(k=>D.latest[k]&&D.latest[k].finished_at).filter(Boolean).sort().pop();
  const cls=bad.length?"bad":warn.length?"warn":D.running.length?"run":idle.length===keys.length?"":"ok";
  $("hdot").className="hdot "+cls;
  $("hlbl").textContent=fin?"Updated "+fmtWhen(fin):D.running.length?"Collecting now…":"No runs yet";
  $("health").title=bad.length?"Some regions need attention":warn.length?"Some regions ran partly":"All regions healthy";
  const list=a=>a.map(([k,h])=>`${esc(CITY[k])} (${h.label.toLowerCase()})`).join(", ");
  let html;
  if(!fin&&!D.running.length)html=`<div class="banner">${ICON.ok}<div><b>Waiting for the first nightly run.</b> <span class="t">Each region is checked at 11:30 PM IST. Leads appear here automatically.</span></div></div>`;
  else if(bad.length||warn.length)html=`<div class="banner ${bad.length?"bad":"warn"}" role="status">${ICON.warn}<div><b>${bad.length?"Action needed":"Partly covered"}:</b> <span class="t">${list([...bad,...warn])}. Other regions ran normally${fin?"; last update "+esc(fmtWhen(fin)):""}.</span></div></div>`;
  else html=`<div class="banner ok" role="status">${ICON.ok}<div><b>All systems healthy.</b> <span class="t">Every region ran in the last 26 hours${idle.length?` (${idle.length} not started yet)`:""}${D.running.length?`, ${D.running.length} running now`:""}. Last update ${esc(fmtWhen(fin))}.</span></div></div>`;
  $("banner").innerHTML=html;
}

// ---------- overview ----------
function scoped(){return POSTS.filter(p=>(!S.city||p.city===S.city)&&(p.segment||"school")===S.segment)}
function renderKpis(){
  const el=$("kpis");
  if(S.view==="mine"){
    const mine=POSTS.filter(p=>isMine(claimOf(p)));
    el.innerHTML=STATUSES.map(s=>{const n=mine.filter(p=>claimOf(p).status===s).length;
      return `<button class="kpi ${s==="won"?"accent":""} ${s==="lost"?"wide":""}" data-kstatus="${s}" aria-pressed="${S.status===s}"><span class="l"><span class="status ${s}">${STATUS_L[s]}</span></span><span class="v num">${n}</span><span class="d">${s==="new"?"Claimed, not yet contacted":s==="contacted"?"Waiting on the school":s==="meeting"?"Meeting booked":s==="won"?"Placements agreed":"Closed without a deal"}</span></button>`}).join("");
    return;
  }
  const P=scoped(),cs=D.cities.filter(c=>!S.city||c.key===S.city);
  const today=P.filter(p=>p.isToday),week=P.filter(p=>p.days<7);
  const open=P.filter(p=>p.days<30&&p.still!==false),openU=open.filter(p=>!claimOf(p));
  const tot=cs.reduce((a,c)=>a+segc(c).total,0),chk=cs.reduce((a,c)=>a+segc(c).checked,0);
  const rr=cs.filter(c=>c.rr),bd=rr.reduce((a,c)=>a+c.rr.done,0),bn=rr.reduce((a,c)=>a+c.rr.n,0);
  const pct=(a,b)=>b?Math.round(100*a/b):0;
  const schoolsWeek=new Set(week.map(p=>p.school_id||p.school)).size;
  const mine=POSTS.filter(p=>isMine(claimOf(p))&&!["won","lost"].includes(claimOf(p).status)).length;
  el.innerHTML=`
    <button class="kpi accent" data-kwin="today" aria-pressed="${S.win==="today"&&!S.unclaimed}"><span class="l">New today</span><span class="v num">${today.length}</span><span class="d">${today.filter(p=>!claimOf(p)).length} not yet claimed</span></button>
    <button class="kpi" data-kwin="7" aria-pressed="${S.win==="7"&&!S.unclaimed}"><span class="l">This week</span><span class="v num">${week.length}</span><span class="d">at ${schoolsWeek} ${segWord(schoolsWeek)}</span></button>
    <button class="kpi" data-kunclaimed="1" aria-pressed="${S.unclaimed}"><span class="l">Open &amp; unclaimed</span><span class="v num">${openU.length}</span><span class="d">of ${open.length} open · <b>${mine}</b> in your pipeline</span></button>
    <div class="kpi static"><span class="l">${S.segment==="university"?"Universities covered":"Schools covered"}</span><span class="v num">${nf(chk)}<small>/ ${nf(tot)}</small></span><div class="meter" role="img" aria-label="${pct(chk,tot)} percent checked"><i style="width:${pct(chk,tot)}%"></i></div><span class="d">${pct(chk,tot)}% checked at least once</span></div>
    <div class="kpi static wide"><span class="l">Cycle progress</span><span class="v num">${bn?pct(bd,bn):0}<small>%</small></span><div class="meter" role="img" aria-label="${pct(bd,bn)} percent of this cycle done"><i style="width:${pct(bd,bn)}%"></i></div><span class="d">${bn?`${bd} of ${bn} buckets in the current cycle`:"Starts with the first run"}</span></div>`;
}
function renderCities(){
  const rows=D.cities.map(c=>{
    const h=cityHealth(c.key),L=D.latest[c.key],r=c.rr;
    const pc=r?Math.round(100*r.done/r.n):0;
    const track=r?(r.n<=48?`<span class="track">${Array.from({length:r.n},(_,i)=>`<i class="${i<r.done?"on":""}"></i>`).join("")}</span>`
      :`<span class="track cont"><i style="width:${pc}%"></i></span>`):`<span class="track cont"></span>`;
    const label=r?`${c.name}: ${r.done} of ${r.n} buckets done in cycle ${r.cycle}`:`${c.name}: not started`;
    return `<button class="crow" data-city="${esc(c.key)}" aria-pressed="${S.city===c.key}" aria-label="${esc(label)}. ${esc(h.label)}. Show ${esc(c.name)} leads">
      <span class="cn">${esc(c.name)}<small>${nf(segc(c).total)} ${SEG_L()}</small></span>
      <span class="bar barcol">${track}<span class="pc num">${r?pc+"%":"–"}</span></span>
      <span class="m cov">${r?`<b>${r.done}/${r.n}</b> buckets · cycle ${r.cycle}`:"No cycle yet"}<br>${nf(segc(c).checked)} of ${nf(segc(c).total)} checked</span>
      <span class="m runcol">${L&&L.finished_at?`<b>${esc(ago(L.finished_at))}</b><br>${esc(fmtWhen(L.finished_at))}`:"–"}</span>
      <span class="st ${h.cls}">${esc(h.label)}</span></button>`}).join("");
  $("cities").innerHTML=`<div class="crow head" aria-hidden="true"><span>Region</span><span>Cycle coverage</span><span>Progress</span><span class="runcol">Last run</span><span>Health</span></div>`+rows;
  const n=D.cities.reduce((a,c)=>a+segc(c).total,0);
  $("covSub").textContent=`${nf(n)} ${SEG_L()} across ${D.cities.length} regions, read in round-robin buckets every night`;
}

// ---------- trends ----------
const DAYMS=864e5;
const dayDate=s=>new Date(s+"T12:00:00+05:30");
function hbarRow(label,n,max,cls){
  const w=Math.max(4,Math.round(100*n/Math.max(1,max)));
  return `<div class="hbar-row" title="${esc(label+": "+n)}"><span class="hbar-l">${esc(label)}</span><span class="hbar-track"><i class="hbar-fill ${cls?esc(cls):""}" style="width:${w}%"></i></span><span class="hbar-v num">${nf(n)}</span></div>`;
}
function renderTrends(){
  const P=scoped(),today=dayDate(istDay(new Date()));
  const recent=[];
  for(const p of P){const da=Math.round((today-dayDate(p.day))/DAYMS);if(da>=0&&da<56)recent.push({p,da})}
  $("trSub").textContent=`Last 8 weeks · ${SEG_L()}${S.city?" · "+(CITY[S.city]||""):""}`;
  if(!recent.length){
    $("charts").innerHTML=`<div class="chart wide"><div class="chart-empty">No openings found in the last 8 weeks yet. Trends build up as the nightly runs collect leads.</div></div>`;return;
  }
  const wk=Array(8).fill(0);
  recent.forEach(({da})=>{const b=Math.floor(da/7);if(b<8)wk[b]++});
  const wkMax=Math.max(1,...wk),wbars=[];
  for(let b=7;b>=0;b--){
    const start=new Date(today-(b*7+6)*DAYMS);
    const lbl=start.toLocaleDateString("en-IN",{day:"numeric",month:"short",timeZone:IST});
    wbars.push(`<div class="wbar ${b===0?"cur":""}" title="${esc(wk[b]+" new · week of "+lbl)}"><span class="wv num">${wk[b]||""}</span><i style="height:${Math.round(100*wk[b]/wkMax)}%"></i><span class="wl">${esc(lbl)}</span></div>`);
  }
  const srcOrder=["careers","instagram","job_board","recruiter"],srcCount={};
  recent.forEach(({p})=>{const k=p.recruiter?"recruiter":p.source;srcCount[k]=(srcCount[k]||0)+1});
  const srcMax=Math.max(1,...srcOrder.map(k=>srcCount[k]||0));
  const srcBars=srcOrder.filter(k=>srcCount[k]).map(k=>hbarRow(SRC[k]||k,srcCount[k],srcMax,k)).join("")||'<div class="chart-empty">None in this window</div>';
  const roleCount={};recent.forEach(({p})=>{if(p.role)roleCount[p.role]=(roleCount[p.role]||0)+1});
  const roleMax=Math.max(1,...ROLES.map(r=>roleCount[r]||0));
  const roleBars=ROLES.filter(r=>roleCount[r]).map(r=>hbarRow(r,roleCount[r],roleMax)).join("")||'<div class="chart-empty">None in this window</div>';
  $("charts").innerHTML=`
    <div class="chart wide"><h3>New openings<span class="csub">Per week, last 8 weeks</span></h3><div class="wbars">${wbars.join("")}</div></div>
    <div class="chart"><h3>By source<span class="csub">Where we found them</span></h3><div class="hbars">${srcBars}</div></div>
    <div class="chart"><h3>By role<span class="csub">Which roles are hiring</span></h3><div class="hbars">${roleBars}</div></div>`;
}
function priorityScore(p){
  let s=0;
  if(p.hours<24)s+=50;else if(p.hours<72)s+=32;else if(p.days<7)s+=16;else if(p.days<30)s+=6;
  if(!claimOf(p))s+=25;
  if(p.still!==false)s+=10;
  if(p.source==="careers")s+=8;else if(p.source==="instagram")s+=4;
  if(!p.recruiter)s+=6;
  if(p.website)s+=4;
  return s;
}

// ---------- filters ----------
function opt(v,l,cur){return `<option value="${esc(v)}" ${v===cur?"selected":""}>${esc(l)}</option>`}
function fillSelects(){
  const P=POSTS.filter(p=>(p.segment||"school")===S.segment);
  $("fCity").innerHTML=opt("","All regions",S.city)+D.cities.map(c=>opt(c.key,`${c.name} (${P.filter(p=>p.city===c.key).length})`,S.city)).join("");
  const ds={};P.filter(p=>(!S.city||p.city===S.city)&&p.dkey).forEach(p=>ds[p.dkey]=(ds[p.dkey]||0)+1);
  if(S.district&&!ds[S.district])S.district="";
  $("fDistrict").innerHTML=opt("",S.city?"All districts":"All districts",S.district)+Object.keys(ds).sort().map(d=>opt(d,`${title(d)} (${ds[d]})`,S.district)).join("");
  $("fRole").innerHTML=opt("","All roles",S.role)+ROLES.map(r=>opt(r,r,S.role)).join("");
  $("fSrc").innerHTML=opt("","All sources",S.src)+Object.entries(SRC).map(([k,l])=>opt(k,l,S.src)).join("");
  $("fStatus").innerHTML=opt("","Any owner",S.status)+opt("mine","Claimed by me",S.status)+opt("claimed","Claimed by anyone",S.status)+STATUSES.map(s=>opt(s,"Status: "+STATUS_L[s],S.status)).join("");
  $("unclaimed").checked=!!S.unclaimed;
  $("dCity").innerHTML=opt("","All regions",DS.city)+D.cities.map(c=>opt(c.key,`${c.name} (${nf(segc(c).total)})`,DS.city)).join("");
  $("cCity").innerHTML=opt("","All regions",CS.city)+D.cities.map(c=>opt(c.key,`${c.name} (${nf(segc(c).total)})`,CS.city)).join("");
  fillDType();
}
function fillDType(){
  const L=S.segment==="university"?UNI_DTYPES:SCHOOL_DTYPES;
  $("dType").innerHTML=L.map(([v,l])=>opt(v,l,DS.type)).join("");
}
function match(p,ignore){
  if(S.view!=="mine"&&(p.segment||"school")!==S.segment)return false;
  if(S.school&&p.school_id!==S.school)return false;
  if(S.city&&p.city!==S.city)return false;
  if(S.district&&p.dkey!==S.district)return false;
  if(S.role&&p.role!==S.role)return false;
  if(S.src&&(S.src==="recruiter"?!p.recruiter:p.source!==S.src))return false;
  const c=claimOf(p);
  if(S.view==="mine"){if(!isMine(c))return false}
  else{
    if(ignore!=="win"){if(S.win==="today"&&!p.isToday)return false;if(S.win==="7"&&p.days>=7)return false;if(S.win==="30"&&p.days>=30)return false}
    if(S.unclaimed&&c)return false;
  }
  if(S.status==="mine"&&!isMine(c))return false;
  if(S.status==="claimed"&&!c)return false;
  if(STATUSES.includes(S.status)&&(!c||c.status!==S.status))return false;
  const q=S.q.trim().toLowerCase();
  if(q&&!q.split(/\s+/).every(w=>p.text.includes(w)))return false;
  return true;
}

// ---------- leads ----------
function fresh(p){
  const h=p.hours,cls=h<24?"hot":h<72?"warm":"";
  const [v,u]=h<1?["<1","hour"]:h<48?[Math.floor(h),"hours"]:[Math.floor(h/24),"days"];
  return `<div class="fresh ${cls}" title="First seen ${esc(fmtWhen(p.first_seen))}" aria-label="First seen ${v} ${u} ago"><b>${v}</b><span>${h<48?(v===1?"hr":"hrs"):(v===1?"day":"days")}</span></div>`;
}
function summary(p){
  const where=[p.district?title(p.district):"",CITY[p.city]].filter(Boolean).join(", ");
  return `${p.school}${where?" ("+where+")":""} is hiring a ${p.role}: ${p.title}\n${p.url}${p.website?"\nSchool website: "+(p.website.startsWith("http")?p.website:"https://"+p.website):""}`;
}
function ownerBlock(p){
  const c=claimOf(p);
  if(!c)return `<button class="btn" data-claim="${esc(p.id)}" type="button">${ICON.flag}Claim</button>`;
  if(isMine(c))return `<div class="owner"><span class="av sm" aria-hidden="true">${esc(initials(c.name||c.email))}</span><b>You</b>
    <label class="sr" for="st-${esc(p.id)}">Status</label><select class="input stsel" id="st-${esc(p.id)}" data-status="${esc(p.id)}">${STATUSES.map(s=>opt(s,STATUS_L[s],c.status)).join("")}</select>
    <button class="btn sm ghost" data-edit="${esc(p.id)}" type="button">${c.note?"Edit note":"Add note"}</button></div>${c.note?`<div class="note">“${esc(c.note)}”</div>`:""}${portalBlock(p,c)}`;
  return `<div class="owner"><span class="av sm" aria-hidden="true">${esc(initials(c.name||c.email))}</span><span>Claimed by <b>${esc(c.name||c.email)}</b></span><span class="status ${esc(c.status)}">${esc(STATUS_L[c.status]||c.status)}</span></div>${c.note?`<div class="note">“${esc(c.note)}”</div>`:""}${portalBlock(p,c)}`;
}
// A won lead: its portal workspace once onboarded, or (admins) the button that onboards it.
function portalBlock(p,c){
  const o=ONB.get(p.id);
  if(o)return `<div class="owner"><a class="chip won" href="${esc(o.url)}" target="_blank" rel="noopener noreferrer" title="Onboarded ${esc(fmtWhen(o.onboarded_at))} by ${esc(o.onboarded_by)}">On portal ↗</a><button class="btn sm ghost" data-onbstatus="${esc(p.id)}" type="button">Programme status</button>${IS_ADMIN&&!o.welcome_sent_at?`<button class="btn sm ghost" data-onbwelcome="${esc(p.id)}" type="button">Send welcome email</button>`:""}</div>`;
  if(c&&c.status==="won"&&IS_ADMIN&&ONB_ON)return `<div class="owner"><button class="btn sm primary" data-onboard="${esc(p.id)}" type="button">Onboard to portal</button></div>`;
  return "";
}
function card(p){
  const c=claimOf(p),other=!c&&schoolClaim(p);
  const href=u=>u.startsWith("http")?u:"https://"+u;
  const sites=(p.sources||[]).filter(s=>(SITE[s.site]||s.site)!==SRC[p.source]).map(s=>`<a class="chip muted" href="${esc(s.url)}" target="_blank" rel="noopener noreferrer" aria-label="Open on ${esc(SITE[s.site]||s.site)}">${esc(SITE[s.site]||s.site)} ↗</a>`).join("");
  const meta=[p.district?esc(title(p.district)):"",esc(CITY[p.city]||p.city),p.type?esc(p.type):"",p.aff_no?`CBSE ${esc(p.aff_no)}`:""].filter(Boolean).join('<span class="dotsep"> · </span>');
  const posted=p.posted?`Posted ${p.posted===istDay(new Date())?"today":esc(fmtDay(p.posted))}`:`Found ${esc(fmtWhen(p.first_seen))}`;
  return `<article class="lead ${isMine(c)?"mine":""}" aria-label="${esc(p.role)} at ${esc(p.school)}">
    ${fresh(p)}
    <div class="lbody">
      <div class="kick">${esc(p.role)}</div>
      <h3 class="school">${esc(p.school)}</h3>
      <div class="jt">${esc(p.title)}</div>
      <div class="meta">${meta}${p.head?`<span class="dotsep"> · </span>Principal: ${esc(p.head)}`:""}</div>
      ${p.snippet&&p.snippet!==p.title?`<div class="snip">${esc(p.snippet)}</div>`:""}
      <div class="chips"><span class="chip ${esc(p.source)}">${esc(SRC[p.source]||p.source)}</span>${p.recruiter?'<span class="chip recruiter">Via recruiter</span>':""}${sites}<span class="chip muted">${posted}</span>${p.still===false?'<span class="chip muted">No longer listed</span>':""}</div>
      ${other?`<div class="warnline">${esc(other.name||other.email)} is already working this school (${esc(STATUS_L[other.status]||other.status)})</div>`:""}
    </div>
    <div class="lside">
      ${ownerBlock(p)}
      <div class="acts">
        <a class="btn primary" href="${esc(p.url)}" target="_blank" rel="noopener noreferrer">${ICON.ext}Open posting</a>
        ${p.website?`<a class="btn" href="${esc(href(p.website))}" target="_blank" rel="noopener noreferrer">${ICON.globe}Website</a>`:""}
        <button class="btn" data-copy="${esc(p.id)}" type="button" aria-label="Copy a short summary of this lead">${ICON.copy}Copy</button>
      </div>
    </div></article>`;
}
function groupOf(p){
  if(S.view==="mine")return STATUS_L[claimOf(p).status]||"Other";
  return p.isToday?"New today":p.days<7?"This week":"Earlier";
}
function emptyState(){
  if(S.view==="mine")return empty("Your pipeline is empty","Claim a lead from the Leads view so the team knows you're on it. It will be tracked here with its status.","Browse leads","leads");
  if(!POSTS.length)return empty("No leads yet","Leads appear after each region's first nightly run. This page refreshes itself.");
  if(S.win==="today")return empty("No new leads today yet","Tonight's run reads the next buckets of schools at 11:30 PM IST. Meanwhile, work this week's leads.","Show this week","win7");
  return empty("No leads match these filters","Try a wider time range, another district, or clear the search.","Clear filters","clear");
}
function empty(h,p,btn,act){return `<div class="empty"><span class="ic">${ICON.search}</span><h3>${esc(h)}</h3><p>${esc(p)}</p>${btn?`<button class="btn primary" data-empty="${act}" type="button">${esc(btn)}</button>`:""}</div>`}
function renderList(){
  const rows=POSTS.filter(p=>match(p));
  if(S.view==="mine")rows.sort((a,b)=>STATUSES.indexOf(claimOf(a).status)-STATUSES.indexOf(claimOf(b).status)||a.hours-b.hours);
  else if(S.sort==="priority")rows.sort((a,b)=>priorityScore(b)-priorityScore(a)||a.hours-b.hours);
  const w=POSTS.filter(p=>match(p,"win"));
  $("cToday").textContent=w.filter(p=>p.isToday).length;$("c7").textContent=w.filter(p=>p.days<7).length;
  $("c30").textContent=w.filter(p=>p.days<30).length;$("cAll").textContent=w.length;
  document.querySelectorAll("#tabs button").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.win===S.win)));
  const schools=new Set(rows.map(p=>p.school_id||p.school)).size;
  const hiddenByWin=(S.view!=="mine"&&S.win!=="all")?Math.max(0,w.length-rows.length):0;
  $("result").innerHTML=rows.length?`${nf(rows.length)} lead${rows.length===1?"":"s"} at ${nf(schools)} ${segWord(schools)}`
    +(hiddenByWin?` · <button type="button" class="showall" data-winall="1">${nf(hiddenByWin)} more still open — show all</button>`:""):"";
  $("schoolChip").innerHTML=S.school?`<span class="fchip">${esc(S.schoolName||"One school")}<button type="button" data-clearschool aria-label="Show every school">${ICON.x}</button></span>`:"";
  if(!rows.length){$("list").innerHTML=emptyState();$("moreBtn").hidden=true;return}
  let html="";
  if(S.view!=="mine"&&S.sort==="priority"){
    html=`<h2 class="group">Priority order<span class="n">${nf(rows.length)}</span></h2>`+rows.slice(0,S.limit).map(card).join("");
  }else{
    const counts={};rows.forEach(p=>{const g=groupOf(p);counts[g]=(counts[g]||0)+1});
    let cur=null;
    rows.slice(0,S.limit).forEach(p=>{const g=groupOf(p);if(g!==cur){html+=`<h2 class="group">${esc(g)}<span class="n">${counts[g]}</span></h2>`;cur=g}html+=card(p)});
  }
  $("list").innerHTML=html;
  $("moreBtn").hidden=rows.length<=S.limit;$("moreBtn").textContent=`Show more leads (${nf(rows.length-S.limit)} left)`;
}
function renderHead(){
  const c=S.city?CITY[S.city]:"",uni=S.segment==="university";
  const mine=POSTS.filter(p=>{const x=claimOf(p);return isMine(x)&&!["won","lost"].includes(x.status)}).length;
  $("mineCount").textContent=mine;$("mineCount").hidden=!mine;
  document.querySelectorAll(".views button").forEach(b=>{if(b.dataset.view===S.view)b.setAttribute("aria-current","page");else b.removeAttribute("aria-current")});
  if(S.view==="admin"){$("eyebrow").textContent="Admin";$("h1").textContent="Admin";
    $("lede").textContent="Run a city's collection on demand, and manage who can sign in to Schools Leads.";}
  else if(S.view==="mine"){$("eyebrow").textContent="My pipeline";$("h1").textContent=MYNAME?`${MYNAME.split(" ")[0]}'s leads`:"My leads";
    $("lede").textContent="Leads you've claimed, by status. Keep the status current so nobody else on the team calls the same school.";}
  else if(S.view==="schools"){$("eyebrow").textContent="Directory";$("h1").textContent=uni?"Universities we track":"Schools we track";
    $("lede").textContent=uni?"Every university and college in the round-robin, from our curated list. Those with recent openings come first.":"Every school in the round-robin, from our list and the CBSE affiliated-schools directory. Schools with recent openings come first.";}
  else if(S.view==="contacts"){$("eyebrow").textContent="Call sheet";$("h1").textContent="Contacts & call list";
    $("lede").textContent=uni?"Phone and email for each university and college, with its current openings, gathered from the institution's website. Those with openings and a phone come first. Draft outreach from any row — nothing is sent until you send it.":"Phone and email for each school, with its current openings, gathered from the CBSE directory and the school's website. Schools with openings and a phone come first. Draft outreach from any row — nothing is sent until you send it.";}
  else{$("eyebrow").textContent=c?`Lead desk · ${c}`:"Lead desk";$("h1").textContent=uni?(c?`University hiring leads in ${c}`:"University hiring leads"):(c?`School hiring leads in ${c}`:"School hiring leads");
    $("lede").textContent=uni?"Universities and colleges hiring psychologists, special educators, occupational, speech and behaviour therapists, found on their websites, Instagram and job boards. Newest first.":"Schools hiring psychologists, special educators, occupational, speech and behaviour therapists, found on careers pages, Instagram and job boards. Newest first.";}
}
function render(){
  if(!D)return;
  const v=S.view,desk=v==="leads"||v==="mine";
  $("leads").hidden=!desk;$("dirSec").hidden=v!=="schools";$("contactsSec").hidden=v!=="contacts";
  $("adminSec").hidden=v!=="admin";
  $("overviewSec").hidden=false;
  const segShown=v!=="mine"&&v!=="admin";
  $("segTabs").hidden=!segShown;
  if(segShown)document.querySelectorAll("#segTabs button").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.seg===S.segment)));
  $("kpis").hidden=!desk;document.querySelector(".overview").hidden=v!=="leads";
  $("trends").hidden=v!=="leads";
  $("tabs").hidden=v==="mine";$("unclaimed").closest(".toggle").hidden=v==="mine";
  $("sortSel").closest(".sortwrap").hidden=v==="mine";$("sortSel").value=S.sort;
  renderHead();
  if(v==="admin"){loadAdmin();return}
  if(v==="schools"){loadDir();return}
  if(v==="contacts"){loadContacts();return}
  renderHealth();renderKpis();if(v==="leads"){renderCities();renderTrends()}renderList();
}
function setView(v){S.view=v;S.limit=PAGE;if(v!=="leads")S.status=S.status==="mine"?"":S.status;savePrefs();fillSelects();render();window.scrollTo({top:0})}
function setSegment(seg){
  if(S.segment===seg)return;
  S.segment=seg;S.district="";S.school="";S.schoolName="";S.limit=PAGE;
  DS.district="";DS.type="";DS.page=1;CS.district="";CS.page=1;
  savePrefs();fillSelects();render();window.scrollTo({top:0});
}

// ---------- claims ----------
async function postClaim(body){
  const r=await api("/api/claims",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
  const j=await r.json().catch(()=>({}));
  if(r.status===409){if(j.claim)CLAIMS.set(j.claim.post_id,j.claim);toast(j.error||"Someone else has this lead");render();return null}
  if(!r.ok){toast(j.detail||"Couldn't save. Try again.");return null}
  if(j.released)CLAIMS.delete(body.post_id);else if(j.claim)CLAIMS.set(j.claim.post_id,j.claim);
  render();return j;
}
let dlgPost=null;
function openDialog(id){
  const p=POSTS.find(x=>x.id===id),c=claimOf(p);if(!p||!c)return;dlgPost=id;
  $("dlgSub").textContent=`${p.role} · ${p.school}`;$("dlgStatus").value=c.status;$("dlgNote").value=c.note||"";
  $("dlg").showModal();$("dlgNote").focus();
}
$("dlg").addEventListener("close",async()=>{
  const v=$("dlg").returnValue,id=dlgPost;dlgPost=null;if(!id)return;
  if(v==="save"){if(await postClaim({post_id:id,status:$("dlgStatus").value,note:$("dlgNote").value}))toast("Lead updated")}
  if(v==="release"){if(await postClaim({post_id:id,release:true}))toast("Lead released to the team")}
});
async function copyText(t){
  try{await navigator.clipboard.writeText(t);return true}catch(e){
    const a=document.createElement("textarea");a.value=t;a.setAttribute("readonly","");a.style.position="fixed";a.style.opacity="0";document.body.appendChild(a);a.select();
    let ok=false;try{ok=document.execCommand("copy")}catch(_){}a.remove();return ok}
}

// ---------- directory (server-paged) ----------
const DS={city:"",district:"",type:"",q:"",page:1};let dirSeq=0,dirT=0;
function dirParams(extra){const u=new URLSearchParams();u.set("segment",S.segment);for(const k of ["city","district","type","q"])if(DS[k])u.set(k,DS[k]);
  Object.entries(extra||{}).forEach(([k,v])=>u.set(k,v));return u.toString()}
async function loadDir(){
  const seq=++dirSeq;
  $("dcsv").href="/api/schools/directory?"+dirParams({csv:"true"});
  if(!$("dir").querySelector("table"))$("dir").innerHTML='<div class="sk sk-row"></div>'.repeat(6);
  else $("dir").setAttribute("aria-busy","true");
  try{
    const r=await api("/api/schools/directory?"+dirParams({page:DS.page}));if(!r.ok)throw new Error(r.status);
    const j=await r.json();if(seq!==dirSeq)return;renderDir(j);
  }catch(e){if(e&&e.signedOut)return;$("dir").innerHTML=empty("Can't load the directory","The server didn't answer. Try again in a minute.")}
  finally{$("dir").removeAttribute("aria-busy")}
}
function renderDir(j){
  if(DS.city){$("dDistrict").innerHTML=opt("","All districts",DS.district)+j.districts.map(d=>opt(d.name,`${title(d.name)} (${nf(d.schools)})`,DS.district)).join("");$("dDistrict").disabled=false}
  else{$("dDistrict").innerHTML=opt("","Pick a region for districts","");$("dDistrict").disabled=true}
  if(!j.schools.length){$("dir").innerHTML=empty("No schools match","Try another district, type or search.");return}
  const link=(u,l)=>`<a href="${esc(u.startsWith("http")?u:"https://"+u)}" target="_blank" rel="noopener noreferrer">${esc(l)}</a>`;
  const miss=s=>`<span class="muted">${s.checked?"Not found":"Checking soon"}</span>`;
  const from=(j.page-1)*j.per_page+1,to=from+j.schools.length-1;
  $("dir").innerHTML=`<table class="sch"><thead><tr><th>School</th><th>Region</th><th>Type</th><th>Website</th><th>Careers page</th><th>Instagram</th><th>Openings (30 days)</th></tr></thead><tbody>${
    j.schools.map(s=>`<tr><td><div class="nm">${esc(s.name)}</div><div class="muted">${esc([s.area,s.district&&(s.district||"").toLowerCase()!==(s.area||"").toLowerCase()?title(s.district):""].filter(Boolean).join(" · "))}</div>${s.aff_no?`<div class="muted">CBSE ${esc(s.aff_no)}${s.head?" · "+esc(s.head):""}</div>`:""}</td>
      <td data-l="Region">${esc(CITY[s.city]||s.city)}</td><td data-l="Type">${esc(s.type||"–")}</td>
      <td data-l="Website">${s.website?link(s.website,s.website.replace(/^https?:\/\/(www\.)?/,"").replace(/\/$/,"")):miss(s)}</td>
      <td data-l="Careers">${s.careers.length?s.careers.map((u,i)=>link(u,i?"more":"Open")).join(" · "):miss(s)}</td>
      <td data-l="Instagram">${s.instagram?link("https://www.instagram.com/"+s.instagram+"/","@"+s.instagram):'<span class="muted">–</span>'}</td>
      <td data-l="Openings">${s.open?`<button class="openbtn" data-pick="${esc(s.id)}" data-pickname="${esc(s.name)}" data-pickcity="${esc(s.city)}" type="button">${s.open} open</button>`:'<span class="muted">0</span>'}</td></tr>`).join("")}</tbody></table>
    <div class="pager"><span class="num">${nf(from)}–${nf(to)} of ${nf(j.total)} schools</span><span class="pg">
      <button class="btn sm" data-page="${j.page-1}" type="button" ${j.page<=1?"disabled":""}>Previous</button>
      <span class="num">Page ${j.page} of ${nf(j.pages)}</span>
      <button class="btn sm" data-page="${j.page+1}" type="button" ${j.page>=j.pages?"disabled":""}>Next</button></span></div>`;
}

// ---------- call sheet (server-paged) ----------
const CS={city:"",district:"",have:"",q:"",page:1};let conSeq=0,conT=0;
function conParams(extra){const u=new URLSearchParams();u.set("segment",S.segment);for(const k of ["city","district","have","q"])if(CS[k])u.set(k,CS[k]);
  Object.entries(extra||{}).forEach(([k,v])=>u.set(k,v));return u.toString()}
async function loadContacts(){
  const seq=++conSeq;
  $("ccsv").href="/api/contacts?"+conParams({csv:"true"});
  if(!$("contacts").querySelector("table"))$("contacts").innerHTML='<div class="sk sk-row"></div>'.repeat(6);
  else $("contacts").setAttribute("aria-busy","true");
  try{
    const r=await api("/api/contacts?"+conParams({page:CS.page}));if(!r.ok)throw new Error(r.status);
    const j=await r.json();if(seq!==conSeq)return;renderContacts(j);
  }catch(e){if(e&&e.signedOut)return;$("contacts").innerHTML=empty("Can't load the call sheet","The server didn't answer. Try again in a minute.")}
  finally{$("contacts").removeAttribute("aria-busy")}
}
function renderContacts(j){
  if(CS.city){$("cDistrict").innerHTML=opt("","All districts",CS.district)+(j.districts||[]).map(d=>opt(d.name,`${title(d.name)} (${nf(d.schools)})`,CS.district)).join("");$("cDistrict").disabled=false}
  else{$("cDistrict").innerHTML=opt("","Pick a region for districts","");$("cDistrict").disabled=true}
  if(!j.schools.length){$("contacts").innerHTML=empty("No schools match","Contacts fill in city by city as the nightly run reads each school. Try another filter, or check back after tonight's run.");return}
  const tel=p=>`<a href="tel:${esc(p.replace(/\s/g,""))}">${esc(p)}</a>`;
  const mail=e=>`<a href="mailto:${esc(e)}">${esc(e)}</a>`;
  const dash='<span class="muted">—</span>';
  const from=(j.page-1)*j.per_page+1,to=from+j.schools.length-1;
  $("contacts").innerHTML=`<table class="sch"><thead><tr><th>School</th><th>Principal</th><th>Phone</th><th>Email</th><th>Openings</th><th></th></tr></thead><tbody>${
    j.schools.map(s=>`<tr><td><div class="nm">${esc(s.name)}</div><div class="muted">${esc([CITY[s.city]||s.city,s.district?title(s.district):s.area].filter(Boolean).join(" · "))}</div>${s.contact_source?`<div class="csrc">via ${esc(s.contact_source==="both"?"CBSE + site":s.contact_source)}</div>`:""}</td>
      <td data-l="Principal">${s.head?esc(s.head):dash}</td>
      <td data-l="Phone"><div class="ct-contact">${s.phone.length?s.phone.map(tel).join(""):dash}</div></td>
      <td data-l="Email"><div class="ct-contact">${s.email.length?s.email.map(mail).join(""):dash}</div></td>
      <td data-l="Openings">${s.open_roles.length?`<div class="ct-roles">${s.open_roles.map(r=>`<span class="rolechip">${esc(r)}</span>`).join("")}</div>`:(s.open?`<span class="rolechip">${s.open} open</span>`:dash)}</td>
      <td data-l=""><button class="btn sm" data-draft="${esc(s.id)}" data-draftname="${esc(s.name)}" type="button">Draft outreach</button></td></tr>`).join("")}</tbody></table>
    <div class="pager"><span class="num">${nf(from)}–${nf(to)} of ${nf(j.total)} schools · ${nf(j.reachable)} with a phone or email</span><span class="pg">
      <button class="btn sm" data-cpage="${j.page-1}" type="button" ${j.page<=1?"disabled":""}>Previous</button>
      <span class="num">Page ${j.page} of ${nf(j.pages)}</span>
      <button class="btn sm" data-cpage="${j.page+1}" type="button" ${j.page>=j.pages?"disabled":""}>Next</button></span></div>`;
}

// ---------- outreach drafts ----------
function draftBlock(title,d,extra){
  const subj=d.subject?`<p class="subj">Subject: <b>${esc(d.subject)}</b></p>`:"";
  return `<div class="odraft"><div class="dh"><h3>${esc(title)}</h3><button class="btn ghost sm" data-ocopy="${esc(extra)}" type="button">${ICON.copy}Copy</button></div>${subj}<pre>${esc(d.text)}</pre></div>`;
}
let oDrafts={};
async function openOutreach(id,name){
  oDrafts={};
  $("oSub").textContent=name||"";
  $("oNote").innerHTML=`${ICON.warn}<span>These are drafts. Review and send them yourself — nothing is sent from here.</span>`;
  $("oBody").innerHTML='<div class="sk sk-row"></div>'.repeat(3);
  $("odlg").showModal();
  try{
    const r=await api("/api/outreach?school_id="+encodeURIComponent(id));if(!r.ok)throw new Error(r.status);
    const j=await r.json();
    oDrafts={intro:j.intro.subject+"\n\n"+j.intro.text,follow:j.follow_up.subject+"\n\n"+j.follow_up.text,call:j.call_script};
    const to=[j.school.phone.length?"☎ "+j.school.phone.join(", "):"",j.school.email.length?"✉ "+j.school.email.join(", "):""].filter(Boolean).join("   ");
    $("oBody").innerHTML=(to?`<p class="ct-note">${esc(to)}</p>`:"")+
      draftBlock("Intro email",j.intro,"intro")+
      draftBlock("Follow-up email",j.follow_up,"follow")+
      draftBlock("Phone call script",{text:j.call_script},"call");
  }catch(e){if(e&&e.signedOut)return;$("oBody").innerHTML=empty("Couldn't load drafts","The server didn't answer. Close this and try again.")}
}
$("oClose").onclick=()=>$("odlg").close();
$("odlg").addEventListener("click",e=>{if(e.target===$("odlg"))$("odlg").close()});

// ---------- admin ----------
function renderRunCities(){
  const cities=ADMIN_CITIES.length?ADMIN_CITIES:(D?D.cities.map(c=>({key:c.key,name:c.name})):[]);
  $("runCities").innerHTML=cities.map(c=>{
    const on=RUNNING.has(c.key);
    return `<div class="runcity ${on?"on":""}"><span>${esc(c.name)}<small>${on?"starting…":"ready"}</small></span>
      <button class="btn" data-runcity="${esc(c.key)}" ${on?"disabled":""} type="button">Run now</button></div>`}).join("");
}
function renderTeam(members){
  const owner=new Set((ADMIN_OWNER||[]).map(e=>e.toLowerCase()));
  const rows=(members||[]).map(m=>{
    const isOwner=owner.has((m.email||"").toLowerCase());
    const actions=isOwner?'<span class="muted">Owner</span>':
      `<button class="btn sm ghost" data-toggleadmin="${esc(m.email)}" data-mkadmin="${m.is_admin?"":"1"}" data-mname="${esc(m.name)}" type="button">${m.is_admin?"Revoke admin":"Make admin"}</button>
       <button class="btn sm ghost" data-removemember="${esc(m.email)}" data-mname="${esc(m.name)}" type="button">Remove</button>`;
    return `<tr><td><div class="nm">${esc(m.name)}</div><div class="muted">${esc(m.email)}</div></td>
      <td data-l="Role">${m.is_admin?'<span class="rolepill">Admin</span>':'<span class="muted">Member</span>'}</td>
      <td data-l="">${actions}</td></tr>`}).join("");
  $("teamTable").innerHTML=`<table class="sch"><thead><tr><th>Member</th><th>Role</th><th></th></tr></thead><tbody>${rows}</tbody></table>`;
}
async function loadAdmin(){
  renderRunCities();
  $("teamTable").innerHTML='<div class="sk sk-row"></div><div class="sk sk-row"></div>';
  try{
    const r=await api("/api/team");if(!r.ok)throw new Error(r.status);
    const j=await r.json();ADMIN_OWNER=j.owner||[];renderTeam(j.members);
  }catch(e){if(e&&e.signedOut)return;$("teamTable").innerHTML=empty("Can't load the team","The server didn't answer. Try again in a minute.")}
}
async function adminPost(url,body,okMsg){
  try{
    const r=await api(url,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    const j=await r.json().catch(()=>({}));
    if(!r.ok){toast(j.detail||"Couldn't save. Try again.");return false}
    if(j.members)renderTeam(j.members);
    toast(okMsg);return true;
  }catch(e){if(e&&e.signedOut)return false;toast("Couldn't save. Try again.");return false}
}

// ---------- events ----------
document.addEventListener("click",async e=>{
  const t=e.target.closest("[data-view],[data-seg],[data-win],[data-city],[data-kwin],[data-kunclaimed],[data-kstatus],[data-claim],[data-edit],[data-copy],[data-pick],[data-page],[data-cpage],[data-draft],[data-ocopy],[data-empty],[data-winall],[data-clearschool],[data-runcity],[data-removemember],[data-toggleadmin],[data-onboard],[data-onbstatus],[data-onbwelcome]");if(!t)return;
  const d=t.dataset;
  if(d.view){setView(d.view);return}
  if(d.seg){setSegment(d.seg);return}
  if(d.runcity){const city=d.runcity;t.disabled=true;
    try{const r=await api("/api/run/city",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({city})});
      const j=await r.json().catch(()=>({}));
      if(r.ok&&j.started){RUNNING.add(city);toast(`Started ${CITY[city]||city}. Leads update as it runs.`)}
      else toast(j.reason||j.detail||"Couldn't start the run")}
    catch(_){toast("Couldn't start the run")}
    renderRunCities();return}
  if(d.removemember){if(!await adminPost("/api/team/remove",{email:d.removemember},`Removed ${d.mname||d.removemember}`))return;return}
  if(d.toggleadmin){const mk=d.mkadmin==="1";
    if(!await adminPost("/api/team",{email:d.toggleadmin,name:d.mname||"",admin:mk},mk?"Made admin":"Admin revoked"))return;return}
  if(d.claim){t.disabled=true;if(await postClaim({post_id:d.claim}))toast("Claimed. The team will see it's yours.");t.disabled=false;return}
  if(d.edit){openDialog(d.edit);return}
  if(d.onboard){openOnboard(d.onboard);return}
  if(d.onbstatus){t.disabled=true;try{const r=await api(`/api/onboarding/${encodeURIComponent(d.onbstatus)}/status`);const j=await r.json().catch(()=>({}));
      if(!r.ok)toast(j.error||j.detail||"Couldn't reach the portal");
      else{const x=j.portal||{};toast(`${x.name||"School"}: principal ${x.principal_signed_in?"has signed in":"has not signed in yet"} · ${nf(x.reports_filed||0)} report${x.reports_filed===1?"":"s"} filed${x.last_report_at?", latest "+fmtWhen(x.last_report_at):""}`)}}
    catch(_){toast("Couldn't reach the portal")}t.disabled=false;return}
  if(d.onbwelcome){const o=ONB.get(d.onbwelcome);if(!o||!confirmSend(o))return;t.disabled=true;
    try{const r=await api(`/api/onboarding/${encodeURIComponent(d.onbwelcome)}/welcome`,{method:"POST"});const j=await r.json().catch(()=>({}));
      if(r.ok&&j.onboarding){ONB.set(d.onbwelcome,j.onboarding);toast(j.email&&j.email.sent?"Welcome email sent to the principal":"The portal could not send the email");render()}
      else toast(j.error||j.detail||"Couldn't send the welcome email")}
    catch(_){toast("Couldn't send the welcome email")}t.disabled=false;return}
  if(d.copy){const p=POSTS.find(x=>x.id===d.copy);if(p&&await copyText(summary(p)))toast("Summary copied for WhatsApp or email");else toast("Couldn't copy");return}
  if(d.page){DS.page=+d.page;loadDir();$("dirSec").scrollIntoView({block:"start"});return}
  if(d.cpage){CS.page=+d.cpage;loadContacts();$("contactsSec").scrollIntoView({block:"start"});return}
  if(d.draft){openOutreach(d.draft,d.draftname);return}
  if(d.ocopy){const txt=oDrafts[d.ocopy];if(txt&&await copyText(txt))toast("Draft copied to clipboard");else toast("Couldn't copy");return}
  if(d.pick){S.school=d.pick;S.schoolName=d.pickname;S.city=d.pickcity;S.district="";S.win="all";S.unclaimed=false;S.status="";setView("leads");return}
  if(d.clearschool!==undefined){S.school="";S.schoolName=""}
  if(d.city!==undefined){S.city=S.city===d.city?"":d.city;S.district="";fillSelects()}
  if(d.win)S.win=d.win;
  if(d.winall)S.win="all";
  if(d.kwin){S.win=d.kwin;S.unclaimed=false;$("unclaimed").checked=false}
  if(d.kunclaimed){S.unclaimed=!S.unclaimed;if(S.unclaimed&&(S.win==="today"||S.win==="7"))S.win="30";$("unclaimed").checked=S.unclaimed}
  if(d.kstatus){S.status=S.status===d.kstatus?"":d.kstatus;fillSelects()}
  if(d.empty){if(d.empty==="leads"){setView("leads");return}if(d.empty==="win7")S.win="7";
    if(d.empty==="clear"){Object.assign(S,{q:"",district:"",role:"",src:"",status:"",unclaimed:false,school:"",schoolName:"",win:"all"});$("q").value="";fillSelects()}}
  S.limit=PAGE;savePrefs();render();
});
document.addEventListener("change",async e=>{
  const t=e.target;
  if(t.dataset.status){const r=await postClaim({post_id:t.dataset.status,status:t.value});if(r)toast("Status: "+STATUS_L[t.value]);return}
  const map={fCity:"city",fDistrict:"district",fRole:"role",fSrc:"src",fStatus:"status"};
  if(map[t.id]){S[map[t.id]]=t.value;if(t.id==="fCity"){S.district="";fillSelects()}S.limit=PAGE;savePrefs();render();return}
  if(t.id==="unclaimed"){S.unclaimed=t.checked;S.limit=PAGE;savePrefs();render();return}
  if(t.id==="sortSel"){S.sort=t.value;S.limit=PAGE;savePrefs();renderList();return}
  if(t.id==="dCity"){DS.city=t.value;DS.district="";DS.page=1;loadDir();return}
  if(t.id==="dDistrict"){DS.district=t.value;DS.page=1;loadDir();return}
  if(t.id==="dType"){DS.type=t.value;DS.page=1;loadDir();return}
  if(t.id==="cCity"){CS.city=t.value;CS.district="";CS.page=1;loadContacts();return}
  if(t.id==="cDistrict"){CS.district=t.value;CS.page=1;loadContacts();return}
  if(t.id==="cHave"){CS.have=t.value;CS.page=1;loadContacts();return}
});
let qT=0;
$("q").addEventListener("input",e=>{clearTimeout(qT);qT=setTimeout(()=>{S.q=e.target.value;S.limit=PAGE;renderList()},120)});
$("dq").addEventListener("input",e=>{clearTimeout(dirT);dirT=setTimeout(()=>{DS.q=e.target.value.trim();DS.page=1;loadDir()},250)});
$("cq").addEventListener("input",e=>{clearTimeout(conT);conT=setTimeout(()=>{CS.q=e.target.value.trim();CS.page=1;loadContacts()},250)});
$("addMember").addEventListener("submit",async e=>{
  e.preventDefault();
  const email=$("amEmail").value.trim(),name=$("amName").value.trim(),admin=$("amAdmin").checked;
  if(!email)return;
  if(await adminPost("/api/team",{email,name,admin},`Added ${name||email}`)){$("amEmail").value="";$("amName").value="";$("amAdmin").checked=false}
});
$("moreBtn").onclick=()=>{S.limit+=PAGE;renderList()};
document.addEventListener("keydown",e=>{
  if(e.key==="/"&&!/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName)&&!$("dlg").open&&!$("odlg").open){e.preventDefault();(S.view==="schools"?$("dq"):S.view==="contacts"?$("cq"):$("q")).focus()}
});
$("csv").onclick=()=>{
  const q=v=>`"${String(v==null?"":v).replace(/"/g,'""')}"`;
  const rows=[["Found","City","District","School","School type","CBSE affiliation","Role","Title","Source","Link","School website","Posted","Still listed","Claimed by","Status","Note"],
    ...POSTS.filter(p=>match(p)).map(p=>{const c=claimOf(p)||{};return [p.day,CITY[p.city],title(p.district),p.school,p.type,p.aff_no,p.role,p.title,SRC[p.source]+(p.recruiter?" (via recruiter)":""),p.url,p.website,p.posted,p.still?"Yes":"No",c.name||"",c.status||"",c.note||""]})];
  const a=document.createElement("a");a.href=URL.createObjectURL(new Blob(["﻿"+rows.map(r=>r.map(q).join(",")).join("\r\n")],{type:"text/csv"}));
  a.download=`cittaa-school-leads-${istDay(new Date())}.csv`;document.body.appendChild(a);a.click();a.remove();
};

// ---------- onboarding a won school to portal.cittaa.in ----------
let obPost=null;
function confirmSend(o){return window.confirm(`Email the principal of ${o.school} their portal sign-in now?`)}
function openOnboard(id){
  const p=POSTS.find(x=>x.id===id);if(!p)return;obPost=id;
  $("obSub").textContent=`${p.school} · ${CITY[p.city]||p.city}`;
  $("obName").value=p.school||"";$("obSlug").value="";$("obPName").value=p.head||"";$("obPEmail").value="";$("obPackage").value="";$("obWelcome").checked=false;
  $("obErr").textContent="";$("obdlg").showModal();$("obPEmail").focus();
}
$("obForm").addEventListener("submit",async e=>{
  if(e.submitter&&e.submitter.value==="cancel"){obPost=null;return}
  e.preventDefault();const id=obPost;if(!id)return;
  const btn=$("obGo");btn.disabled=true;$("obErr").textContent="";
  const body={post_id:id,name:$("obName").value.trim(),slug:$("obSlug").value.trim().toLowerCase(),principal_name:$("obPName").value.trim(),
    principal_email:$("obPEmail").value.trim(),package:$("obPackage").value,send_welcome:$("obWelcome").checked};
  try{
    const r=await api("/api/onboarding",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    const j=await r.json().catch(()=>({}));
    if(r.ok&&j.onboarding){ONB.set(id,j.onboarding);obPost=null;$("obdlg").close();render();
      toast(j.created?`Onboarded: ${j.onboarding.url.replace("https://","")}${body.send_welcome?" · welcome email sent":""}`:"Already on the portal")}
    else{$("obErr").textContent=(j.error||j.detail||"The portal did not accept this.")+(j.slug?" Choose another portal address.":"");if(j.slug)$("obSlug").focus()}
  }catch(_){$("obErr").textContent="Couldn't reach the server. Try again."}
  btn.disabled=false;
});

load();
setInterval(()=>{if(!document.hidden&&!$("dlg").open&&!$("obdlg").open)load(true)},120000);
api("/api/me").then(r=>r.ok?r.json():null).then(m=>{
  if(!m||!m.email)return;const w=$("who");const nm=m.name||m.email;MYNAME=m.name||"";
  w.innerHTML=`<span class="av" aria-hidden="true">${esc(initials(nm))}</span><span class="nm" title="${esc(m.email)}">${esc(nm)}</span><a class="out" href="/logout">Sign out</a>`;
  w.setAttribute("aria-label","Signed in as "+nm);w.hidden=false;
  IS_ADMIN=!!m.is_admin;ADMIN_CITIES=m.cities||[];
  $("adminNav").hidden=!IS_ADMIN;
  if(!IS_ADMIN&&S.view==="admin")setView("leads");
  if(S.view==="mine")renderHead();
  if(D&&IS_ADMIN&&ONB_ON)render();   // show the Onboard button on won leads
}).catch(()=>{});
})();

