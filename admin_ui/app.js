const state={
  token:sessionStorage.getItem("qqaAdminToken")||"",
  plugins:[],selected:null,filter:"all",view:"overview",pipeline:[],dispatchRequestId:0,
  preferences:{theme:"light",accent:"cyan",density:"comfortable",panels:{latency:true,recent:true}}
};
const $=id=>document.getElementById(id);
const node=(tag,className,text)=>{const el=document.createElement(tag);if(className)el.className=className;if(text!==undefined)el.textContent=String(text);return el};
const safeValue=value=>value===null||value===undefined||value===""?"—":Array.isArray(value)?value.join(", "):typeof value==="object"?JSON.stringify(value):String(value);
async function api(path,options={}){
  const headers={...(options.headers||{}),"X-QQAgent-Admin-Token":state.token};
  if(options.body)headers["Content-Type"]="application/json";
  const response=await fetch(path,{...options,headers});
  if(!response.ok){let detail=response.statusText;try{detail=(await response.json()).detail||detail}catch{}throw new Error(detail)}
  return response.json();
}
function toast(message){const el=node("div","toast",message);$("toastRegion").append(el);setTimeout(()=>el.remove(),3200)}
function resolvedTheme(theme){return theme==="system"?(matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light"):theme}
function applyPreferences(prefs){
  const normalized={
    theme:prefs.theme||"light",accent:prefs.accent||"cyan",
    density:prefs.density||(prefs.compact?"compact":"comfortable"),
    panels:{latency:prefs.panels?.latency!==false,recent:prefs.panels?.recent!==false}
  };
  state.preferences=normalized;
  document.documentElement.dataset.theme=resolvedTheme(normalized.theme);
  document.documentElement.dataset.accent=normalized.accent;
  document.documentElement.dataset.density=normalized.density;
  document.body.classList.toggle("hide-latency",!normalized.panels.latency);
  document.body.classList.toggle("hide-recent",!normalized.panels.recent);
}
function setView(name,plugin=null){
  state.view=name;
  document.querySelectorAll(".view").forEach(el=>el.classList.toggle("active",el.id==="view-"+name));
  document.querySelectorAll(".nav-item").forEach(el=>el.classList.toggle("active",el.dataset.view===name||(name==="feature"&&plugin&&el.dataset.plugin===plugin.name)));
  const titles={overview:["CONTROL PLANE","运行总览"],plugins:["PLUGIN DIRECTORY","插件管理"],pipeline:["OBSERVABILITY","消息链路"],settings:["PREFERENCES","控制台设置"]};
  const pair=name==="feature"?["PLUGIN WORKSPACE",plugin?.display_name||(plugin?.schema?.title)||plugin?.name||"插件工作台"]:titles[name];
  $("viewKicker").textContent=pair[0];$("viewTitle").textContent=pair[1];
  if(name==="feature"&&plugin)renderFeature(plugin);
}
function statusLabel(value){return value==="ok"?"正常":"异常"}
function renderStatus(status,catalog){
  const defs=[
    ["QQA Core",status.service,"统一服务 / 18910"],
    ["Worker",status.worker,"Gateway / 18916"],
    ["QQ Gateway",status.napcat,status.napcat.account_id||"未连接"],
    ["OpenClaw / QQMA",status.backend,(status.backend.mode||"—")+" · "+(status.backend.implementation||"—")]
  ];
  const grid=$("statusGrid");grid.replaceChildren();
  defs.forEach(def=>{
    const card=node("article","status-card panel"),head=node("header"),label=node("span","",def[0]),dot=node("i","status-chip "+(def[1].status==="ok"?"ok":""));
    head.append(label,dot);card.append(head,node("strong","",statusLabel(def[1].status)),node("small","",def[2]));grid.append(card);
  });
  const healthy=defs.filter(def=>def[1].status==="ok").length;
  $("overallRing").querySelector("strong").textContent=healthy+"/"+defs.length;
  $("enabledCount").textContent=catalog.summary.enabled;
  $("schemaCount").textContent=catalog.summary.schema_driven+" 个插件发布管理 schema";
  $("railHealth").className="health-dot "+(healthy===defs.length?"ok":"");
  $("railStatus").textContent=healthy===defs.length?"全部正常":healthy+"/"+defs.length+" 正常";
  $("updatedAt").textContent=new Date((status.timestamp||Date.now()/1000)*1000).toLocaleTimeString();
}
function renderLatency(data){
  const box=$("latencyChart");box.replaceChildren();
  const rows=Object.entries(data.latency_by_node||{});
  const max=Math.max(1,...rows.map(pair=>pair[1].max_ms||0));
  rows.forEach(pair=>{
    const row=node("div","latency-row"),track=node("div","latency-track"),fill=node("div","latency-fill");
    fill.style.width=Math.max(4,Math.round((pair[1].average_ms||0)/max*100))+"%";track.append(fill);
    row.append(node("strong","",pair[0]),track,node("span","",(pair[1].average_ms||0)+" ms avg"));box.append(row);
  });
  if(!rows.length)box.append(node("p","muted","暂无延迟样本。"));
}
function eventRow(row){
  const el=node("div","event-row"),dot=node("i","event-dot "+(row.status==="error"?"error":"")),copy=node("div");
  copy.append(node("strong","",row.event||"runtime_event"),node("small","",(row.node||"runtime")+(row.latency_ms==null?"":" · "+row.latency_ms+" ms")));
  el.append(dot,copy,node("time","",safeValue(row.at)));return el;
}
function renderPipeline(data){
  state.pipeline=data.pipeline||[];renderLatency(data);
  const recent=$("recentDispatches");recent.replaceChildren();state.pipeline.slice(0,6).forEach(row=>recent.append(eventRow(row)));
  if(!state.pipeline.length)recent.append(node("p","muted","暂无调度记录。"));
  const list=$("pipelineList");list.replaceChildren();
  state.pipeline.forEach(row=>{
    const el=node("div","pipeline-row "+(row.status==="error"?"error":""));
    el.append(node("span","",safeValue(row.at)),node("span","node",row.node||"runtime"),node("strong","",row.event||"event"),node("span","value",row.latency_ms==null?row.status:row.latency_ms+" ms"));list.append(el);
  });
}
function sectionName(spec){
  if(spec.section)return spec.section;
  const prefix=String(spec.key||"").split(".")[0];
  const names={scope:"群范围",economy:"经济与平衡",catalog:"目录管理",orders:"订单流程",memory:"记忆",generation:"生成服务"};
  return names[prefix]||"插件设置";
}
function createField(spec){
  const label=node("label");label.dataset.key=spec.key;label.append(node("span","",spec.label||spec.key));
  let input;
  if(spec.type==="boolean"){label.className="checkbox-field";input=document.createElement("input");input.type="checkbox";input.checked=Boolean(spec.default);label.prepend(input)}
  else if(spec.type==="select"){input=document.createElement("select");(spec.options||[]).forEach(value=>{const option=node("option","",value);option.value=value;option.selected=value===spec.default;input.append(option)});label.append(input)}
  else{input=document.createElement("input");input.type=spec.type==="number"?"number":"text";if(spec.min!==undefined)input.min=spec.min;if(spec.max!==undefined)input.max=spec.max;input.value=Array.isArray(spec.default)?spec.default.join(", "):(spec.default??"");label.append(input)}
  input.dataset.kind=spec.type||"text";return label;
}
function appendSettings(container,settings){
  container.replaceChildren();const groups=new Map();
  (settings||[]).forEach(spec=>{const name=sectionName(spec);if(!groups.has(name))groups.set(name,[]);groups.get(name).push(spec)});
  groups.forEach((specs,title)=>{const section=node("section","form-section");section.append(node("h3","",title));const grid=node("div","form-grid");specs.forEach(spec=>grid.append(createField(spec)));section.append(grid);container.append(section)});
  if(!groups.size)container.append(node("p","muted","该插件未发布可编辑字段。"));
}
function readSettings(container){
  const values={};container.querySelectorAll("label[data-key]").forEach(label=>{const input=label.querySelector("input,select"),kind=input.dataset.kind;let value=input.value;if(kind==="boolean")value=input.checked;else if(kind==="number")value=Number(value);else if(kind==="group_list"||kind==="string_list")value=value.split(",").map(x=>x.trim()).filter(Boolean);values[label.dataset.key]=value});return values;
}
function renderFacts(container,status){
  container.replaceChildren();Object.entries(status||{}).forEach(pair=>{const fact=node("div","fact");fact.append(node("span","",pair[0].replaceAll("_"," ")),node("strong","",safeValue(pair[1])));container.append(fact)});
  if(!Object.keys(status||{}).length)container.append(node("p","muted","无运行状态。"));
}
async function executeAction(plugin,action,button,params,output){
  if(action.danger&&!confirm('确认执行“'+(action.label||action.key)+'”？'))return;
  button.disabled=true;
  try{const data=await api("/admin/api/plugins/"+encodeURIComponent(plugin.name)+"/actions/"+encodeURIComponent(action.key),{method:"POST",body:JSON.stringify({params:params||{}})});toast("动作已完成");showActionResult(data.result,output)}
  catch(error){toast("动作失败："+error.message)}finally{button.disabled=false}
}
function showActionResult(result,output){const value=typeof result==="string"?result:JSON.stringify(result,null,2);if(output){output.hidden=false;output.textContent=value}toast(value.length>180?value.slice(0,180)+"…":value)}
function renderActions(container,plugin){
  container.replaceChildren();(plugin.schema?.actions||[]).forEach(action=>{
    const form=node("form","action-form"),fields=node("div","form-grid"),output=node("pre","resource-json");output.hidden=true;
    (action.fields||[]).forEach(spec=>fields.append(resourceField(spec,spec.default)));
    const button=node("button",action.danger?"danger":"",action.label||action.key);button.type="submit";
    form.append(fields,button,output);
    form.onsubmit=event=>{
      event.preventDefault();const params={};
      form.querySelectorAll("[data-key]").forEach(input=>{let value=input.value;if(input.dataset.kind==="number")value=Number(value);else if(input.dataset.kind==="boolean")value=input.checked;else if(input.dataset.kind==="group_list"||input.dataset.kind==="string_list")value=value.split(",").map(item=>item.trim()).filter(Boolean);params[input.dataset.key]=value});
      executeAction(plugin,action,button,params,output);
    };
    container.append(form);
  });
  if(!(plugin.schema?.actions||[]).length)container.append(node("span","muted","没有已发布动作。"));
}
function pluginVisible(plugin){
  const q=$("pluginSearch").value.trim().toLowerCase();
  const schema=plugin.schema||{};
  const matches=!q||[plugin.name,plugin.display_name,plugin.module,schema.title,schema.description].some(value=>String(value||"").toLowerCase().includes(q));
  return matches&&(state.filter==="all"||(state.filter==="enabled"&&plugin.enabled)||(state.filter==="schema"&&schema.settings));
}
function renderPluginCards(){
  const box=$("pluginCards");box.replaceChildren();
  state.plugins.filter(pluginVisible).forEach(plugin=>{
    const button=node("button","plugin-card panel "+(state.selected?.name===plugin.name?"active":""));button.type="button";
    const head=node("div","plugin-card-head"),copy=node("div");copy.append(node("p","kicker",plugin.module),node("h3","",plugin.display_name||plugin.schema?.title||plugin.name),node("p","",plugin.schema?.description||"未发布管理描述。"));head.append(copy,node("i","plugin-state "+(plugin.enabled?"enabled":"")));
    const foot=node("footer");foot.append(node("span","","v"+plugin.version),node("span","","priority "+plugin.priority));button.append(head,foot);button.onclick=()=>selectPlugin(plugin);box.append(button);
  });
  if(!box.children.length)box.append(node("p","muted","没有匹配的插件。"));
}
function selectPlugin(plugin){
  state.selected=plugin;renderPluginCards();$("pluginEmpty").hidden=true;$("pluginDetail").hidden=false;
  $("pluginModule").textContent=plugin.module;$("pluginTitle").textContent=plugin.display_name||plugin.schema?.title||plugin.name;$("pluginDescription").textContent=plugin.schema?.description||"未发布管理描述。";
  $("pluginBadge").textContent=plugin.enabled?"ENABLED":"DISABLED";$("pluginEnabled").value=String(plugin.enabled);$("pluginPriority").value=plugin.priority;
  renderFacts($("pluginStatus"),plugin.schema?.status||{});appendSettings($("settingsSections"),plugin.schema?.settings||[]);renderActions($("actionsPanel"),plugin);
}
async function saveSelected(event){
  event.preventDefault();if(!state.selected)return;
  const name=state.selected.name;$("saveStatus").textContent="保存中…";
  try{await api("/admin/api/plugins/"+encodeURIComponent(name),{method:"PATCH",body:JSON.stringify({enabled:$("pluginEnabled").value==="true",priority:Number($("pluginPriority").value),settings:readSettings($("settingsSections"))})});await loadAll(false);selectPlugin(state.plugins.find(item=>item.name===name));$("saveStatus").textContent="已保存并重载";toast("插件配置已更新")}
  catch(error){$("saveStatus").textContent="失败："+error.message}
}
function renderFeaturedNav(){
  const box=$("featuredNav");box.replaceChildren();
  state.plugins.filter(plugin=>plugin.schema?.page?.featured).sort((a,b)=>(a.schema.page.order||100)-(b.schema.page.order||100)).forEach(plugin=>{
    const button=node("button","nav-item");button.type="button";button.dataset.view="feature";button.dataset.plugin=plugin.name;button.append(node("span","",plugin.schema.page.icon||"◇"),document.createTextNode(plugin.schema.page.nav_label||plugin.schema.title||plugin.name));button.onclick=()=>setView("feature",plugin);box.append(button);
  });
}
function resourceField(spec,value){
  const label=node("label");label.append(node("span","",spec.label||spec.key));let input;
  if(spec.type==="select"){input=document.createElement("select");(spec.options||[]).forEach(optionValue=>{const option=node("option","",optionValue);option.value=optionValue;input.append(option)})}
  else{input=document.createElement("input");input.type=spec.type==="number"?"number":"text";if(spec.min!==undefined)input.min=spec.min}
  input.dataset.key=spec.key;input.dataset.kind=spec.type||"text";input.required=Boolean(spec.required);
  input.value=Array.isArray(value)?value.join(", "):(value??"");label.append(input);return label;
}
function readResourceForm(form,draft){
  const value={...draft};form.querySelectorAll("[data-key]").forEach(input=>{let next=input.value.trim();if(input.dataset.kind==="number")next=next===""?"":Number(next);else if(input.dataset.kind==="string_list")next=next.split(",").map(item=>item.trim()).filter(Boolean);value[input.dataset.key]=next});return value;
}
async function pluginAction(plugin,action,params={}){
  const response=await api("/admin/api/plugins/"+encodeURIComponent(plugin.name)+"/actions/"+encodeURIComponent(action),{method:"POST",body:JSON.stringify({params})});
  if(!response||response.success!==true)throw new Error("plugin_action_failed");
  return response.result;
}
async function renderResource(container,plugin,resource){
  const card=node("section","form-section resource-section");card.append(node("h3","",resource.title||resource.key||"数据"));
  const body=node("div","resource-body");body.append(node("p","muted","加载中…"));card.append(body);container.append(card);
  const reload=async()=>{
    try{
      const data=await pluginAction(plugin,resource.read_action);body.replaceChildren();
      const rows=resource.items_path?resource.items_path.split(".").reduce((value,key)=>value?.[key],data):data;
      if(!Array.isArray(rows)){body.append(node("pre","resource-json",JSON.stringify(data,null,2)));return}
      const columns=resource.columns||[],table=node("div","resource-table");
      if(columns.length){const header=node("div","resource-row resource-head");columns.forEach(column=>header.append(node("strong","",column.label||column.key)));table.append(header)}
      let draft={};
      const editor=resource.editable?node("form","resource-editor"):null;
      const drawEditor=(row={})=>{
        if(!editor)return;draft={...row};editor.replaceChildren(node("h4","",Object.keys(row).length?"编辑条目":"新增条目"));
        const grid=node("div","form-grid");(resource.fields||[]).forEach(spec=>grid.append(resourceField(spec,row[spec.key])));editor.append(grid);
        const actions=node("div","form-actions"),save=node("button","primary","保存条目"),clear=node("button","ghost","新建空白");save.type="submit";clear.type="button";clear.onclick=()=>drawEditor({});actions.append(save,clear);
        const identity=String(row[resource.identity_key]||"");if(identity&&resource.delete_action){const remove=node("button","danger","删除条目");remove.type="button";remove.onclick=async()=>{if(!confirm("确认删除 "+identity+"？"))return;try{await pluginAction(plugin,resource.delete_action,{[resource.identity_key]:identity});toast("条目已删除");await reload()}catch(error){toast("删除失败："+error.message)}};actions.append(remove)}
        editor.append(actions);
      };
      rows.slice(0,100).forEach(row=>{const item=node(resource.editable?"button":"div","resource-row");if(resource.editable){item.type="button";item.onclick=()=>drawEditor(row)}columns.forEach(column=>item.append(node("span","",safeValue(row[column.key]))));table.append(item)});
      body.append(table);if(!rows.length)body.append(node("p","muted","暂无数据。"));
      if(editor){editor.onsubmit=async event=>{event.preventDefault();try{await pluginAction(plugin,resource.save_action,readResourceForm(editor,draft));toast("条目已保存");await reload()}catch(error){toast("保存失败："+error.message)}};drawEditor({});body.append(editor)}
    }catch(error){body.replaceChildren(node("p","error","加载失败："+error.message))}
  };
  await reload();
}
function renderFeature(plugin){
  const schema=plugin.schema||{},page=schema.page||{},hero=$("featureHero");hero.replaceChildren();
  hero.append(node("p","kicker",page.eyebrow||plugin.module),node("h2","",plugin.display_name||schema.title||plugin.name),node("p","muted",schema.description||""));
  const meta=node("div","feature-meta");[plugin.enabled?"已启用":"已禁用","v"+plugin.version,"priority "+plugin.priority].forEach(value=>meta.append(node("span","",value)));hero.append(meta);
  const settings=$("featureSettings");appendSettings(settings,schema.settings||[]);
  const save=node("button","primary","保存并重载");save.type="button";save.onclick=async()=>{try{await api("/admin/api/plugins/"+encodeURIComponent(plugin.name),{method:"PATCH",body:JSON.stringify({settings:readSettings(settings)})});toast("业务配置已更新");await loadAll(false);const fresh=state.plugins.find(item=>item.name===plugin.name);setView("feature",fresh)}catch(error){toast("保存失败："+error.message)}};settings.append(save);
  (page.resources||[]).forEach(resource=>renderResource(settings,plugin,resource));
  renderFacts($("featureStatus"),schema.status||{});renderActions($("featureActions"),plugin);
}
function renderPreferences(){
  document.querySelectorAll('input[name="theme"]').forEach(input=>input.checked=input.value===state.preferences.theme);
  document.querySelectorAll('input[name="density"]').forEach(input=>input.checked=input.value===state.preferences.density);
  $("showLatency").checked=state.preferences.panels.latency;$("showRecent").checked=state.preferences.panels.recent;
  const box=$("accentChoices");box.replaceChildren();const colors={cyan:"#087f91",violet:"#7657d8",rose:"#c04e78",amber:"#a86b08",green:"#25805e"};
  Object.entries(colors).forEach(pair=>{const button=node("button","accent-choice "+(state.preferences.accent===pair[0]?"active":""));button.type="button";button.dataset.accent=pair[0];button.style.background=pair[1];button.title=pair[0];button.onclick=()=>{state.preferences.accent=pair[0];applyPreferences(state.preferences);renderPreferences()};box.append(button)});
}
async function savePreferences(event){
  event.preventDefault();const theme=document.querySelector('input[name="theme"]:checked')?.value||"light",density=document.querySelector('input[name="density"]:checked')?.value||"comfortable";
  const payload={theme,accent:state.preferences.accent,density,panels:{latency:$("showLatency").checked,recent:$("showRecent").checked}};
  try{const saved=await api("/admin/api/preferences",{method:"PUT",body:JSON.stringify(payload)});applyPreferences(saved);renderPreferences();$("preferenceStatus").textContent="已保存";toast("显示偏好已更新")}catch(error){$("preferenceStatus").textContent="失败："+error.message}
}
async function loadDispatches(){
  const requestId=++state.dispatchRequestId;
  try{const data=await api("/admin/api/dispatches");if(requestId===state.dispatchRequestId)renderPipeline(data)}
  catch(error){if(requestId!==state.dispatchRequestId)return;renderPipeline({pipeline:[],latency_by_node:{}});const recent=$("recentDispatches");recent.replaceChildren(node("p","error","流水加载失败："+error.message))}
}
async function loadAll(resetSelection=true){
  const values=await Promise.all([api("/admin/api/plugins"),api("/admin/api/runtime-status"),api("/admin/api/preferences")]);
  const catalog=values[0];state.plugins=catalog.plugins;applyPreferences(values[2]);renderStatus(values[1],catalog);renderFeaturedNav();renderPluginCards();renderPreferences();
  if(resetSelection&&state.selected){const fresh=state.plugins.find(item=>item.name===state.selected.name);if(fresh)selectPlugin(fresh)}
  void loadDispatches();
}
async function login(token){
  state.token=token;await loadAll();sessionStorage.setItem("qqaAdminToken",token);$("loginPanel").hidden=true;$("appShell").hidden=false;setView("overview");
}
document.querySelectorAll(".nav-item[data-view]").forEach(button=>{if(button.dataset.view!=="feature")button.onclick=()=>setView(button.dataset.view)});
document.querySelectorAll("[data-jump]").forEach(button=>button.onclick=()=>setView(button.dataset.jump));
$("loginForm").onsubmit=async event=>{event.preventDefault();$("loginError").textContent="";try{await login($("tokenInput").value)}catch(error){$("loginError").textContent="连接失败："+error.message}};
$("pluginForm").onsubmit=saveSelected;$("pluginSearch").oninput=renderPluginCards;
$("pluginFilters").onclick=event=>{const button=event.target.closest("button[data-filter]");if(!button)return;state.filter=button.dataset.filter;document.querySelectorAll("#pluginFilters button").forEach(el=>el.classList.toggle("active",el===button));renderPluginCards()};
$("refreshButton").onclick=()=>loadAll().then(()=>toast("状态已刷新")).catch(error=>toast(error.message));
$("logoutButton").onclick=()=>{sessionStorage.removeItem("qqaAdminToken");location.reload()};
$("preferencesForm").onsubmit=savePreferences;
matchMedia("(prefers-color-scheme: dark)").addEventListener("change",()=>{if(state.preferences.theme==="system")applyPreferences(state.preferences)});
if(state.token)login(state.token).catch(()=>{sessionStorage.removeItem("qqaAdminToken");state.token=""});
