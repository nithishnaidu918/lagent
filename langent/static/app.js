"use strict";
const $ = id => document.getElementById(id);
const profile = localStorage.getItem("langent.profile") || crypto.randomUUID();
localStorage.setItem("langent.profile", profile);
let cid = localStorage.getItem("langent.conversation"), snapshot = null, config = null;
let epoch = 0, pending = null, sending = false, polling = false, lastJSON = "";
const elem = (tag, cls, txt) => { const x = document.createElement(tag); if (cls) x.className=cls; if (txt !== undefined) x.textContent=txt; return x; };
const clear = node => node.replaceChildren();
function empty(parent, text) { parent.append(elem("p","empty",text)); }
async function request(path, options={}) {
  const ctl = new AbortController(), timer = setTimeout(()=>ctl.abort(),5000);
  try {
    const res=await fetch(path, {...options,signal:ctl.signal,headers:{"Content-Type":"application/json"}});
    if(!res.ok){const err=new Error("HTTP "+res.status);err.status=res.status;throw err;}
    return await res.json();
  } finally { clearTimeout(timer); }
}
function connectivity(ok) {
  $("connection").className="connection "+(ok?"online":"offline");
  $("connection").replaceChildren(elem("i",""),document.createTextNode(ok?"Connected":"Disconnected"));
  $("connectionAlert").hidden=ok;
  $("connectionAlert").textContent=ok?"":"Connection lost. Existing server-side actions may still be running; reconnect to check their state.";
}
function tab(name) {
  for(const item of ["chat","memory","audit"]) $(item+"Tab").hidden=item!==name;
  document.querySelectorAll(".nav").forEach(x=>x.classList.toggle("active",x.dataset.tab===name));
  $("pageTitle").textContent={chat:"Conversation",memory:"Saved memory",audit:"Action audit"}[name];
}
document.querySelectorAll(".nav").forEach(x=>x.onclick=()=>tab(x.dataset.tab));
function badge(status){return elem("span","badge "+status,status);}
function card(container,title,detail,status){
  const wrap=elem("div","card");
  wrap.append(elem("div","card-title",title));
  if(detail)wrap.append(elem("div","card-detail",detail));
  if(status)wrap.append(badge(status));
  container.append(wrap);return wrap;
}
function welcome(chat){
  const box=elem("div","welcome");
  box.append(elem("h2","","What would you like to do?"),elem("p","","Talk with Langent, schedule a reminder, or teach it something to remember. You can change your mind even while it’s responding."));
  const examples=elem("div","examples");
  ["Remind me to call Rahul at 6 PM","Remember my name is Nithish","Explain how an AI agent works","Actually, make that 7 PM"].forEach(text=>{
    const button=elem("button","example",text);
    button.onclick=()=>{$("input").value=text;$("input").focus();};
    examples.append(button);
  });
  box.append(examples);chat.append(box);
}
function render(s) {
  snapshot=s;
  const seqKey="langent.seq."+cid;
  if(s.client_seq>Number(localStorage.getItem(seqKey)||0))localStorage.setItem(seqKey,s.client_seq);
  $("revision").textContent="Revision "+s.revision;
  const active=s.turns.find(t=>t.status==="generating"&&t.revision===s.revision);
  $("generation").textContent=active?"Generating · new messages interrupt":"Ready";
  $("stop").disabled=!active||sending;
  $("send").disabled=sending;
  const chat=$("chat"), nearBottom=chat.scrollHeight-chat.scrollTop-chat.clientHeight<150;
  clear(chat);
  if (!s.turns.length) welcome(chat);
  s.turns.forEach(t=>{
    const turn=elem("article","turn");
    turn.append(elem("div","user-msg",t.user_text));
    const am=elem("div","assistant-msg"), body=elem("div","assistant-body"),meta=elem("div","assistant-meta");
    meta.append(elem("strong","","Langent"));
    if (t.route)meta.append(elem("span","",t.route));
    meta.append(elem("span","",t.status==="superseded"?"Interrupted":t.status));
    if(t.latency_ms!==null)meta.append(elem("span","",(t.latency_ms/1000).toFixed(2)+"s"));
    const text=t.status==="superseded"||t.status==="interrupted"?"Response discarded — newer instructions take priority.":t.response||(t.status==="generating"?"Thinking…":"");
    body.append(meta,elem("div","response "+t.status+(t.status==="generating"&&!t.response?" thinking":""),text));
    am.append(elem("div","avatar","L"),body);turn.append(am);chat.append(turn);
  });
  if(nearBottom||active)chat.scrollTop=chat.scrollHeight;
  for(const name of ["reminders","auditReminders"]){
    const target=$(name);clear(target);
    if(!s.reminders.length)empty(target,"No reminders yet.");
    s.reminders.forEach(r=>card(target,r.task,r.display,r.status));
  }
  const latest=$("latestAction"),audit=$("auditList");clear(latest);clear(audit);
  if(!s.actions.length){empty(latest,"No actions requested.");empty(audit,"No actions in this conversation.");}
  s.actions.forEach((a,i)=>{
    const data=JSON.parse(a.payload);
    const detail="Revision "+a.revision+" · "+(data.display||"Cancellation")+" · "+a.id.slice(0,8);
    card(audit,a.task,detail,a.status);
    if(i===0)card(latest,a.task,detail,a.status);
  });
  const mem=$("memoryList"),preview=$("memoryPreview");clear(mem);clear(preview);
  if(!s.facts.length){empty(mem,"No persistent facts saved.");empty(preview,"Nothing saved yet.");}
  s.facts.forEach(f=>{
    card(mem,f.key.charAt(0).toUpperCase()+f.key.slice(1),f.value+" · version "+f.version);
    const r=elem("div","memory-row");r.append(elem("strong","",f.key),elem("span","",f.value));preview.append(r);
  });
}
async function refresh(){
  if(polling||sending||!cid)return;
  polling=true;
  const observed=epoch,conversation=cid;
  try{
    const s=await request("/api/conversations/"+cid+"?profile="+profile);
    if(observed!==epoch||conversation!==cid)return;
    connectivity(true);
    if(snapshot&&s.revision<snapshot.revision)return;
    const raw=JSON.stringify(s);if(raw!==lastJSON){lastJSON=raw;render(s);}
  }catch(err){if(observed===epoch)connectivity(false);}
  finally{polling=false;}
}
async function newConversation(){
  if(sending)return;
  sending=true;epoch++;$("send").disabled=true;$("stop").disabled=true;
  try{
    const r=await request("/api/conversations",{method:"POST",body:JSON.stringify({profile})});
    cid=r.conversation;localStorage.setItem("langent.conversation",cid);
    pending=null;$("retryNotice").hidden=true;snapshot=null;lastJSON="";clear($("chat"));tab("chat");connectivity(true);
  }catch(err){connectivity(false);}
  finally{sending=false;$("send").disabled=false;await refresh();}
}
$("newChat").onclick=newConversation;
async function deliver(body, retry=false){
  if(sending||!cid)return;
  sending=true;epoch++;$("send").disabled=true;$("stop").disabled=true;
  pending=body;$("retryNotice").hidden=true;
  try{
    await request("/api/conversations/"+cid+"/messages",{method:"POST",body:JSON.stringify(body)});
    connectivity(true);pending=null;
  }catch(err){
    if(err.status && err.status<500){pending=null;$("input").value=body.text;$("generation").textContent="Message rejected ("+err.status+")";}
    else {$("retryNotice").hidden=false;connectivity(false);}
  }finally{sending=false;$("send").disabled=false;await refresh();}
}
$("composer").onsubmit=e=>{
  e.preventDefault();const text=$("input").value.trim();
  if(!text||sending)return;
  const seqKey="langent.seq."+cid,client_seq=Math.max(Number(localStorage.getItem(seqKey)||0),snapshot?.client_seq||0)+1;
  localStorage.setItem(seqKey,client_seq);
  $("input").value="";deliver({profile,request_id:crypto.randomUUID(),text,allow_cloud:$("cloud").checked,client_seq});
};
$("input").onkeydown=e=>{if(e.key==="Enter"&&!e.shiftKey){e.preventDefault();$("composer").requestSubmit();}};
$("retry").onclick=()=>{if(pending)deliver(pending,true);};
$("stop").onclick=async()=>{
  if(!snapshot||sending)return;
  sending=true;epoch++;$("stop").disabled=true;
  try{await request("/api/conversations/"+cid+"/stop",{method:"POST",body:JSON.stringify({profile,revision:snapshot.revision})});connectivity(true);}
  catch{connectivity(false);}finally{sending=false;await refresh();}
};
async function init(){
  try{
    config=await request("/api/config");
    $("modelName").textContent=config.simulation?"Offline simulation":config.local_model+(config.cloud_configured?" + "+config.cloud_model:" · local");
    $("simulation").hidden=!config.simulation;$("cloud").disabled=!config.cloud_configured;
    if(cid){try{const s=await request("/api/conversations/"+cid+"?profile="+profile);render(s);}catch(err){if(err.status===404)cid=null;else throw err;}}
    if(!cid)await newConversation();
    connectivity(true);
  }catch{connectivity(false);}
}
init();setInterval(refresh,300);
