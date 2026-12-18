(() => {
  const $ = id => document.getElementById('bd-'+id);
  const body = $('body'), esc = escHtml;
  const labels = {expert:'专家方案',target:'目标 BD',mine:'我的角色',purchase:'采购',compare:'对比报告'};
  let kind, sheet, serial=0, pending='', filter=0;
  const visible=()=>document.getElementById('view-bd').classList.contains('active');
  const arr=v=>Array.isArray(v)?v:[];
  const chip=v=>v?`<span class="bd-chip">${esc(v)}</span>`:'';
  const number=v=>Number.isFinite(Number(v))?Math.round(Number(v)).toLocaleString('zh-CN'):esc(v);
  const icon=(x,fallback)=>`<span class="bd-icon">${x.icon?`<img loading="lazy" alt="" src="${escAttr(x.icon)}">`:esc(fallback)}</span>`;
  const list=items=>arr(items).map(x=>`<div>${esc(x)}</div>`).join('');
  const simLabel=d=>d.simulation?['PoB '+d.simulation.version,d.simulation.skill,'武器组 1',d.simulation.inferred?'剧情奖励推断':'默认剧情配置'].filter(Boolean).join(' · '):'';
  const empty=text=>`<div class="bd-empty">${esc(text)}</div>`;

  let base='mine',reference='target',share='',cached=null;
  function form(){
    body.innerHTML='<div class="cmp-form"><div><small>比较基准</small>'+
      ['mine','purchase'].map(x=>`<button data-base="${x}" aria-pressed="${base===x}">${labels[x]}</button>`).join('')+
      '</div><div><small>参照来源</small>'+
      [['target','已导入目标'],['share','国服分享']].map(([x,n])=>`<button data-ref="${x}" aria-pressed="${reference===x}">${n}</button>`).join('')+'</div>'+
      (reference==='share'?'<form id="bd-share"><input required maxlength="2048" autocomplete="off" aria-label="国服分享链接或分享码" placeholder="粘贴 WeGame 分享链接或分享码"><button class="btn">对比</button><button type="button" class="btn" id="bd-share-plan">导入并出方案</button></form><small>只读取公开角色，不覆盖自己的档案。</small>':
      '<small>'+(context().marker?'使用当前对话的导入快照':'使用最近导入的目标 BD')+'</small>')+'</div><div id="bd-report"></div>';
    if($('share')){
      const input=$('share').querySelector('input');
      input.value=share;
      input.oninput=()=>{share=input.value.trim();cached=null;++serial;$('report').innerHTML=''};
      $('share').onsubmit=e=>{e.preventDefault();compare(true)};
    }
    body.scrollTop=0;
  }
  async function compare(force=false){
    const c=context(),token=++serial;
    if(reference==='share'&&(!share||(!force&&!cached))){if(share)$('report').innerHTML=empty('点击对比，读取国服分享。');return;}
    const args={kind:'compare',base,reference,character:useCurrentBinding?'':c.character,marker:c.marker,share:reference==='share'?share:''};
    const key=JSON.stringify(args);
    if(reference==='share'&&!force&&cached?.key!==key){$('report').innerHTML=empty('基准已变更，请重新对比。');return;}
    if(!force&&cached?.key===key){$('report').innerHTML=cached.html;return}
    $('report').innerHTML=empty('正在用 PoB 计算现穿角色并对齐数据…');
    try{
      const res=await fetch('/api/bd',{method:'POST',headers:{'Content-Type':'application/json','X-P2F-Panel':'1'},body:key});
      const data=await res.json();
      if(token!==serial)return;
      if(!res.ok||!data.report)throw Error(data.error||'报告生成失败');
      const html=report(data.report);
      cached={key,html};
      $('report').innerHTML=html;
    }catch(e){if(token===serial)$('report').innerHTML=empty(e.message)}
  }
  function report(r){
    const sides=[r.left,r.right],t=r.tree;
    const pair=(a,b)=>`<div class="cmp-pair"><div>${a}</div><div>${b}</div></div>`;
    const title=(x,i)=>`<small>${i?'参照':'基准'} · ${esc(x.source)}</small><h3>${esc(x.title||'角色')} ${chip(x.level?'Lv. '+x.level:'')}</h3>${esc(simLabel(x)||x.subtitle||'')}`;
    const fmt=(x,name)=>x==null?'—':number(x)+(name.endsWith('抗')?'%':'');
    const metric=m=>`<tr><td>${esc(m.name)}</td><td>${fmt(m.left,m.name)}</td><td>${fmt(m.right,m.name)}</td>
      <td class="${m.delta>0?'plus':m.delta<0?'minus':''}">${m.delta==null?'—':(m.delta>0?'+':'')+number(m.delta)+(m.name.endsWith('抗')?' pp':'')}${m.percent==null?'':' ('+(m.percent>0?'+':'')+m.percent+'%)'}</td></tr>`;
    const missing='<small>未提供</small>';
    const details=x=>[...arr(x.notes),x.warning,...Object.entries(x.conditions||{}).map(([k,v])=>k+' · '+v),
      ...arr(x.ingame_dps).map(v=>'游戏技能 '+v.skill+' · '+v.dps)].filter(Boolean);
    const equipment=x=>x?gear(x):missing;
    const skill=(g,i)=>g?`<small>${esc([sides[i].main&&String(g.number)===String(sides[i].main)?'主技能':'',g.enabled===false?'停用':'',g.count!=null?g.count+' 孔':'',arr(g.weapon_sets).length?'武器组 '+g.weapon_sets.join('/'):'武器组未提供'].filter(Boolean).join(' · '))}</small><div class="bd-gems">${arr(g.gems).map(gem).join('')||esc(g.label||g.source||'未提供')}</div>`:missing;
    const tree=t?`<p>共同节点 ${t.common}　仅基准 ${t.left}　仅参照 ${t.right}</p>`+t.rows.map(([k,a,b])=>
      `<h4>${esc(k)}${['基石','大点','升华'].includes(k)?' · 各自独有':''}</h4>`+pair(...[a,b].map(v=>v?list(v)||'—':missing))).join(''):missing;
    return `<div class="bd-hero">${pair(...sides.map(title))}<div class="bd-muted">${list(r.notes)}</div></div>
      <div class="bd-nav">${['面板','装备','技能','天赋'].map((x,i)=>'<button data-jump="cmp'+i+'">'+x+'</button>').join('')}</div>
      <h3 id="bd-cmp0">面板差异</h3>
      <table><thead><tr><th>指标</th><th>基准</th><th>参照</th><th>参照 − 基准</th></tr></thead><tbody>${r.metrics.map(metric).join('')}</tbody></table>
      <small>抗性差值单位为百分点（pp）。— 表示缺少数据或不可比。两份国服快照按同版 PoB 默认条件比较 EHP，主技能相同时计算 DPS 差值。外部 PoB 导出只列原值。游戏技能伤害只对比同一技能。面板差异不等于换装收益。</small>
      <details><summary>计算条件与游戏技能伤害</summary>${pair(...sides.map(x=>list(details(x))||missing))}</details>
      <h3 id="bd-cmp1">装备与镶嵌</h3><small>左侧为基准，右侧为参照。展开查看词缀与加工。</small>
      ${r.gear.map(row=>pair(...row.map(equipment))).join('')}
      <h3 id="bd-cmp2">技能与辅助</h3><small>按主动技能配对。未识别的孔位不算空孔。</small>
      ${r.skills.map(row=>pair(...row.map(skill))).join('')}
      <h3 id="bd-cmp3">天赋与升华</h3>${tree}`;
  }
  function context(){
    const messages=[...(getActiveConv()?.messages||[])];
    if(pending) messages.push({role:'user',content:pending});
    let marker='', character='', draft=null, latest='';
    for(const m of messages){
      if(m.role==='user'||m.bdRefs){
        const tags=String(m.bdRefs||m.content).match(/<!--P2F-(?:PoB|Ninja|WeGame):[0-9a-f]+-->/g);
        const who=String(m.bdRefs||m.content).match(/<!--P2F-Character:([0-9a-f]{24})-->/);
        if(tags||who){ draft=null; latest=tags?'target':'mine'; }
        if(String(m.bdRefs||m.content).includes('<!--P2F-Self:')) marker='';
        if(tags) marker=tags.join('');
        if(who) character=who[1];
      }
      if(m.bdPlan){draft=m.bdPlan;latest='expert';}
    }
    return {marker,character,draft,latest};
  }
  async function load(next){
    const c=context(), token=++serial;
    kind=next||kind||c.latest||'mine';
    filter=0;
    $('sources').innerHTML=Object.entries(labels).filter(([k])=>k!=='expert'||c.draft).map(([k,v])=>
      `<button data-kind="${k}" aria-pressed="${kind===k}">${k==='target'&&!c.marker?'最近目标':v}</button>`).join('');
    if(next)wgForm.hidden=true;
    displayPane();
    if(!$('shop').hidden)return;
    if(kind==='compare'){form();return compare()}
    body.innerHTML=empty(kind==='mine'?'正在用 PoB 计算现穿角色…':'正在读取构筑…');
    try{
      const res=await fetch('/api/bd',{method:'POST',headers:{'Content-Type':'application/json','X-P2F-Panel':'1'},
        body:JSON.stringify({kind,marker:c.marker,character:useCurrentBinding?'':c.character,draft:kind==='expert'?c.draft:null})});
      const data=await res.json();
      if(token!==serial) return;
      if(!res.ok) throw Error(data.error);
      sheet=data.sheet;
      if(!sheet){
        body.innerHTML=empty(({target:c.marker?'该对话的目标快照缺失，请重新导入。':'可从 WeGame、忍者网导入构筑，或在对话中发送 PoB 码。',mine:'请在设置中心的「我的国服角色」中绑定 WeGame 分享链接。',purchase:'暂无可展示的采购方案，请先在采购面板生成或确认方案。'})[kind]||'暂无方案。');
        return;
      }
      render();
      body.scrollTop=0;
    }catch(e){if(token===serial)body.innerHTML=empty(e.message||'读取失败，请刷新重试。');}
  }
  function header(d){
    const s=d.stats;
    const stats=[['DPS',s.CombinedDPS??s.TotalDPS],['EHP',s.TotalEHP],['生命',s.Life??s.生命],['护甲',s.Armour??s.护甲],['能量护盾',s.EnergyShield],['魔力',s.Mana??s.魔力],['精魂',s.Spirit??s.精魂],['剩余精魂',s.SpiritUnreserved]].filter(x=>x[1]!=null);
    const res=['Fire','Cold','Lightning','Chaos'].map(k=>s[k+'Resist']);
    const meta=[['火 / 冰 / 电 / 混',s['抗性(火/冰/电/混)']||(res.some(x=>x!=null)?res.map(x=>x==null?'—':number(x)+'%').join(' / '):'')],['力 / 敏 / 智',s['属性(力/敏/智)']||[s.Str,s.Dex,s.Int].filter(Boolean).join(' / ')]].filter(x=>x[1]);
    const main=d.groups.find(g=>d.main&&String(g.number)===String(d.main));
    return `<div class="bd-hero"><div class="bd-head"><small>${esc(d.source)}</small>${chip(d.level?'Lv. '+d.level:'')}</div>
      <h2>${esc(d.title||'构筑方案')}</h2><div class="bd-muted">${esc([d.subtitle,main?.gems[0]?.name&&'主技能 · '+main.gems[0].name,d.summary,simLabel(d)].filter(Boolean).join('　'))}</div>
      ${stats.length?`<div class="bd-stats">${stats.map(([k,v])=>`<div><small>${k}</small><b>${number(v)}</b></div>`).join('')}</div>`:''}
      ${meta.length?`<div class="bd-meta">${meta.map(([k,v])=>`<span><small>${k}</small>　${esc(v)}</span>`).join('')}</div>`:''}</div>`;
  }
  function oilDetails(oil){
    if(!oil)return '';
    const cost=oil.existing?'已附魔':oil.suggested?'建议 · 未计价':(oil.cost/10)+' E · 已计入总预算';
    const rows=oil.emotions_full.map((name,i)=>'<div>'+esc(name)+(oil.prices?'　'+esc(oil.prices[i])+' E':'')+'</div>').join('');
    return '<div class="bd-oil"><em>项链涂油 · '+esc(oil.name)+'　'+esc(cost)+'</em>'+list(oil.stats)+rows+
      (oil.prices?'<small>报价 '+esc(oil.board||'时间未知')+'<br>仅涂油变化　DPS '+esc(oil.direct_dps)+'%　EHP '+esc(oil.direct_ehp)+'%<br>相对无新增涂油整套方案　DPS '+esc(oil.dps)+'%　EHP '+esc(oil.ehp)+'%</small>':'')+'</div>';
  }
  function gear(x){
    const existing=arr(x.socketed_items).map(v=>typeof v==='object'?v?.name:v).filter(Boolean);
    const changes=arr(x.placements);
    const kept=existing.slice();
    for(const r of changes)if(r.old&&kept.includes(r.old))kept.splice(kept.indexOf(r.old),1);
    const runes=[...kept,...arr(x.runes)];
    const actions=changes.map(r=>[r.action,r.old?r.old+' → '+r.name:r.name,r.unit!=null?r.unit/10+' E':'',r.effect].filter(Boolean).join(' · '));
    if(x.finish)actions.push(x.finish.material+' × '+x.finish.count+' · '+x.finish.cost/10+' E · '+(x.finish.gain?'生命上限 +'+x.finish.gain:'品质提升至 20%'));
    const drilled=changes.filter(r=>r.action==='打孔').length;
    const sockets=Array.isArray(x.sockets)?x.sockets.length:x.sockets;
    const count=sockets==null?'':((x.socket_kind==='jewel'?'宝石孔 ':'孔位 ')+sockets+(drilled?' → '+(Number(sockets)+drilled):''));
    const flags=[x.item_quality!=null?'品质 +'+x.item_quality+'%':'',x.corrupted?'已腐化':'',
      x.mirrored?'已镜像':'',x.sanctified?'已圣化':''].filter(Boolean);
    const meta=[x.ilvl?'物等 '+x.ilvl:'',count].filter(Boolean);
    if(x.corrupted===false)meta.push(x.corruption_reported===false?'腐化状态未返回':'未腐化');
    if(x.item_quality==null&&x.corruption_reported!=null)meta.push('品质未返回');
    if(x.slot==='项链'&&!x.anoint&&x.corruption_reported!=null)
      meta.push(arr(x.enchant_mods).length?'附魔未匹配到涂油天赋':'未返回涂油信息');
    const title=x.name||x.base_type||'未识别装备';
    const slot=String(x.slot||'').replace(/^Weapon ([12]) Jewel Socket (\d+)$/,(_,hand,i)=>
      (hand==='1'?'主手':'副手')+' · 珠宝孔 '+i);
    if(changes.length)meta.push('按方案镶嵌');
    if(existing.length&&changes.length)actions.unshift('原镶嵌 · '+existing.join(' / '));
    return `<details><summary>${icon(x,(x.slot||'装')[0])}<div class="bd-item ${String(x.rarity).toLowerCase()==='unique'?'unique':''}">
      <small>${esc(slot)} ${chip(x.status)}</small><strong>${esc(title.split(' (')[0])}</strong>
      ${flags.map(chip).join('')}${x.finish?chip(x.finish.material+' × '+x.finish.count):''}${x.anoint?chip((x.anoint.existing?'已有涂油 · ':'方案涂油 · ')+x.anoint.name):''}${runes.length?chip(runes.join(' · ')):''}</div></summary>
      <div class="bd-detail"><small>${esc([title,...meta].join(' · '))}</small>${list(x.props)}${list(x.mods)}
      ${oilDetails(x.anoint)}<small>${esc(x.oil_note)}</small>${list(actions)}${runes.length?`<em>镶嵌 · ${esc(runes.join(' / '))}</em>`:''}</div></details>`;
  }
  function gem(x,i){
    const tag=x.slug?'button':'span';
    const desc=[x.level?'Lv.'+x.level:'',Number(x.quality)?'+'+x.quality+'%':'',x.confirmed?'用户确认':'',x.enabled===false?'停用':''].filter(Boolean).join(' ');
    return `<${tag} class="${i?'':'bd-main'} ${x.enabled===false?'off':''}" ${x.slug?`data-gem="${escAttr(x.slug)}"`:''}>
      ${icon(x,i||'主')}${esc(x.name)}${desc?`<small>${esc(desc)}</small>`:''}</${tag}>`;
  }
  function groups(){
    const rows=sheet.groups.filter(g=>!filter||arr(g.weapon_sets).map(Number).includes(filter));
    $('groups').innerHTML=rows.map(g=>{
      const main=sheet.main&&String(sheet.main)===String(g.number);
      const meta=[g.number?'技能组 '+g.number:'',arr(g.weapon_sets).length?'武器组 '+g.weapon_sets.join('/'):'',g.count!=null?g.count+' 孔':'',g.cost,g.enabled===false?'已停用':''].filter(Boolean);
      return `<div class="bd-group ${main?'main':''}"><div class="bd-head"><small>${esc(meta.join(' · '))}</small>${chip(main?'主技能':'')}</div>
        <div class="bd-gems">${g.gems.map(gem).join('')||esc(g.label||g.source||'未导出宝石')}</div></div>`;
    }).join('')||empty('该武器组未导出技能。');
    body.querySelectorAll('[data-set]').forEach(b=>b.setAttribute('aria-pressed',Number(b.dataset.set)===filter));
  }
  function render(){
    const t=sheet.tree;
    const gearSets=[['装备',[]],['珠宝',[]],['药剂与咒符',[]]];
    for(const x of sheet.gear) gearSets[/Jewel|珠宝/.test(x.slot)?1:/药剂|咒符/.test(x.slot)?2:0][1].push(x);
    const sets=[...new Set(sheet.groups.flatMap(g=>arr(g.weapon_sets)).map(Number))].filter(n=>[1,2,3].includes(n)).sort();
    const conditions=Object.entries(sheet.conditions||{}).map(([k,v])=>k+' · '+v);
    const notes=[...sheet.notes,...conditions];
    const choices=arr(t.asc_choices).map(x=>[x.parent_name,x.choice].filter(Boolean).join(' → ')).filter(Boolean);
    const info=sheet.augmentInfo;
    const banner=(sheet.warning?'<div class="bd-warning">'+esc(sheet.warning)+'</div>':'')+(info?'<div class="bd-aug">装备增幅器 · '+esc(info.cost)+' E　<small>已计入总价 · 报价 '+esc(info.time||'时间未知')+'</small></div>':'');
    body.innerHTML=header(sheet)+banner+`<nav class="bd-nav">${['装备','技能','天赋','说明'].map((x,i)=>`<button data-jump="${i}">${x}</button>`).join('')}</nav>
      <div id="bd-0">${gearSets.filter(x=>x[1].length).map(([label,items])=>`<h3>${label} <small>· ${items.length}</small></h3><div class="bd-grid">${items.map(gear).join('')}</div>`).join('')||empty('未提供装备。')}</div>
      <div id="bd-1"><h3>技能连线 <small>· ${sheet.groups.length} 组</small></h3>
      ${sets.length?`<div class="bd-filter"><button data-set="0">全部</button>${sets.map(n=>`<button data-set="${n}">武器组 ${n}</button>`).join('')}</div>`:''}
      <div id="bd-groups"></div></div>
      <div id="bd-2"><div class="bd-head"><h3>天赋与升华 <small>${t.node_ids?.length?'· '+t.node_ids.length+' 个节点':''}</small></h3>
      ${t.node_ids?.length&&window.p2fShowPurchaseTree?'<button class="btn" id="bd-tree">在天赋树中查看 ↗</button>':''}</div>
      <div class="bd-muted">${list(choices)}</div>
      ${[['升华',t.ascendancy_nodes],['基石',t.keystones],['大点',t.notables]].filter(x=>x[1]?.length).map(([label,items])=>`<small>${label}</small><div class="bd-passive">${items.map(x=>`<details><summary>${esc(x.name||x)}</summary><div class="bd-detail">${list(x.stats)||'无额外说明'}</div></details>`).join('')}</div>`).join('')}
      ${!t.node_ids?.length&&!t.notables?.length?'<small>尚无可用的天赋配置</small>':''}</div>
      <h3 id="bd-3">方案说明</h3><div class="bd-muted">${esc(sheet.source)} · ${kind==='target'?'技能只展示导出记录，未推断总孔数。':kind==='expert'?'建议需在 PoB 中复核。':'按该快照展示。'}${list(notes)}</div>`;
    groups();
  }
  const slotNames = ["主手武器","副手","头盔","胸甲","手套","鞋子","项链","左戒","右戒","腰带","珠宝","武器组2主手","武器组2副手","武器组3主手","武器组3副手"];
  const purchaseDepth = $("purchase-depth");
  purchaseDepth.value = localStorage.getItem("p2f_bd_purchase_depth") || "";
  purchaseDepth.onchange = () => localStorage.setItem("p2f_bd_purchase_depth", purchaseDepth.value);
  const purchaseGoal = $("purchase-goal");
  purchaseGoal.value = localStorage.getItem("p2f_bd_purchase_goal") || "";
  purchaseGoal.onchange = () => localStorage.setItem("p2f_bd_purchase_goal", purchaseGoal.value);
  let buySlots = null, defaults = {};
  try {
    const stored = JSON.parse(localStorage.getItem("p2f_bd_buy_slots") || "null");
    if (Array.isArray(stored)) buySlots = slotNames.filter(s => stored.includes(s));
  } catch {}
  const scopeGrid = $("scope-slots");
  for (const name of slotNames) {
    const label = document.createElement("label");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.value = name;
    label.append(box, name);
    scopeGrid.append(label);
  }
  function updateScope(slots) {
    buySlots = slots;
    for (const box of scopeGrid.querySelectorAll("input")) box.checked = !!(slots??defaults.scope)?.includes(box.value);
    $("scope-title").textContent = "采购范围 · " +
      (slots === null ? "跟随 P2F · "+(defaults.scope?.join(" / ")||"按构筑全部") : slots.join(" / ") || "按构筑全部");
    localStorage.setItem("p2f_bd_buy_slots",JSON.stringify(slots));
  }
  scopeGrid.onchange = () => updateScope(Array.from(scopeGrid.querySelectorAll("input:checked"),x=>x.value));
  $("scope-all").onclick = () => updateScope([]);
  $("scope-follow").onclick = () => updateScope(null);
  updateScope(buySlots);

  const prefList = $("pref-list");
  const prefSearch = $("pref-search");
  const prefResults = $("pref-results");
  let preferences = null, prefSeq = 0, prefTimer;
  try {
    const saved = JSON.parse(localStorage.getItem("p2f_bd_preferences") || "null");
    if (Array.isArray(saved)) preferences = saved.filter(r=>typeof r?.text==="string" && typeof r.id==="string").slice(0,12);
  } catch {}
  function savePrefs() {
    localStorage.setItem("p2f_bd_preferences", JSON.stringify(preferences));
    $("pref-title").textContent = "词条偏好 · " +
      (preferences === null ? "跟随 P2F · "+(defaults.nextPreferences?.length||0)+" / 12" : preferences.length+" / 12");
  }
  function drawPrefs() {
    savePrefs();
    prefList.replaceChildren();
    const rows = preferences ?? structuredClone(defaults.nextPreferences || []);
    for (const row of rows) {
      const line = document.createElement("div");
      const title = document.createElement("strong");
      title.textContent = row.source+" · "+row.text;
      const slot = document.createElement("select");
      slot.add(new Option("自动分配", ""));
      for (const name of slotNames) slot.add(new Option(name,name));
      slot.value = row.slot;
      slot.onchange = () => { preferences=rows; row.slot = slot.value; savePrefs(); };
      line.append(title,slot);
      for (const key of row.text.includes("#") ? ["min","count"] : ["count"]) {
        const input = document.createElement("input");
        input.type = "number";
        input.value = row[key] ?? "";
        input.placeholder = "最低值";
        input.setAttribute("aria-label", key==="min" ? "最低值" : "期望件数");
        if (key==="min") input.step = "any";
        else { input.required = true; input.min = 1; input.max = 20; }
        input.oninput = () => { preferences=rows; row[key] = input.value==="" ? null : Number(input.value); savePrefs(); };
        line.append(input);
      }
      const remove = document.createElement("button");
      remove.type="button"; remove.textContent = "删除";
      remove.onclick = () => { preferences = rows.filter(r=>r!==row); drawPrefs(); };
      line.append("件",remove);
      prefList.append(line);
    }
  }
  $("pref-clear").onclick = () => { preferences=[]; drawPrefs(); };
  $("pref-follow").onclick = () => { preferences=null; drawPrefs(); };
  prefSearch.oninput = () => {
    const query = prefSearch.value.trim(), seq = ++prefSeq;
    clearTimeout(prefTimer);
    prefResults.replaceChildren();
    if (!query) return;
    prefTimer = setTimeout(async () => {
      try {
        const res = await fetch("/api/purchase", {
          method:"POST",headers:{"Content-Type":"application/json","X-P2F-Panel":"1"},
          body:JSON.stringify({action:"stats",query})
        });
        const data = await res.json();
        if (seq!==prefSeq) return;
        if (!res.ok || !data.rows) throw Error(data.error);
        if (!data.rows.length) prefResults.textContent = "未匹配到市集词条";
        for (const row of data.rows) {
          const button = document.createElement("button");
          button.type="button"; button.textContent = row.source+" · "+row.text;
          button.onclick = () => {
            preferences ??= structuredClone(defaults.nextPreferences || []);
            if (preferences.length>=12) { prefResults.textContent="最多添加 12 条"; return; }
            preferences = [...(preferences || []), {...row,slot:"",min:null,count:1}];
            drawPrefs();
            prefResults.replaceChildren();
            prefSearch.value="";
            prefSearch.focus();
          };
          prefResults.append(button);
        }
      } catch { if (seq===prefSeq) prefResults.textContent="无法读取词条，请检查本地 P2F 服务。"; }
    },180);
  };
  drawPrefs();

  const wgForm=$('wegame'), wgButton=$('import'), bind=$('bind'), fields=wgForm.elements;
  let useCurrentBinding=false, shopMode='plan', writing=false, characterSeq=0;
  function displayPane(){
    const importing=!wgForm.hidden, shopping=!importing&&kind==='purchase';
    $('shop-nav').hidden=!shopping;
    $('shop').hidden=!shopping||shopMode!=='plan';
    body.hidden=importing||!$('shop').hidden;
    for(const b of $('shop-nav').children)b.setAttribute('aria-pressed',b.dataset.mode===shopMode);
    for(const b of $('sources').children)b.setAttribute('aria-pressed',!importing&&b.dataset.kind===kind);
    wgButton.setAttribute('aria-expanded',importing);
    wgButton.setAttribute('aria-pressed',importing);
  }
  $('shop-nav').onclick=e=>{
    if(!e.target.dataset.mode)return;
    shopMode=e.target.dataset.mode;
    load('purchase');
  };
  async function request(path,payload){
    const r=await fetch('/api/'+path,{method:'POST',headers:{'Content-Type':'application/json','X-P2F-Panel':'1'},body:JSON.stringify(payload)});
    const data=await r.json();
    if(!r.ok||!data.ok)throw Error(data.error||'请求失败');
    return data;
  }
  async function refreshCharacter(action='status'){
    if(writing)return;
    const seq=++characterSeq, msg=$('bind-status'), save=bind.querySelector('[type=submit]');
    if(action!=='status'){
      writing=true;
      save.disabled=bind.elements.url.disabled=$('resync').disabled=true;
      msg.textContent='正在同步角色…';
    }
    try{
      const data=await request('wegame_mine',{action,url:action==='save'?bind.elements.url.value.trim():undefined});
      if(seq!==characterSeq)return;
      const c=data.character;
      const name=data.bound?[c.name,c.class,c.level&&'Lv.'+c.level].filter(Boolean).join(' · '):'未绑定';
      $('bound').textContent=name;
      $('mine-info').textContent=data.bound?[name,c.league,c.fetched_at&&'上次同步 '+c.fetched_at].filter(Boolean).join(' · '):name;
      fields.compare.disabled=!data.bound;
      if(!data.bound)fields.compare.checked=false;
      $('resync').disabled=!data.can_refresh;
      msg.textContent=writing?'已同步角色。':'';
      if(writing){
        if(action==='save')bind.reset();
        useCurrentBinding=true;
        cached=null;
        if(visible()&&wgForm.hidden&&(kind==='mine'||kind==='compare'))load();
      }
    }catch(err){
      msg.textContent=err.message;
      if(!writing)$('bound').textContent='读取失败，请检查设置';
      if(writing)$('resync').disabled=fields.compare.disabled;
    }finally{
      if(seq===characterSeq)writing=save.disabled=bind.elements.url.disabled=false;
    }
  }
  bind.onsubmit=e=>{e.preventDefault();refreshCharacter('save')};
  $('resync').onclick=()=>refreshCharacter('refresh');
  $('settings').onclick=()=>{openSettings(true);switchSettingsPane('character')};
  const trade=$('trade');
  async function tradeSettings(action='status'){
    const status=$('trade-status'), {cookie,league}=trade.elements;
    const payload=action==='save'?{action,cookie:cookie.value,league:league.value.trim()}:{action};
    if(action==='clear'&&!confirm('清除 P2F 本机保存的市集 Cookie？'))return;
    cookie.value='';
    const controls=Array.from(trade.elements);
    controls.forEach(el=>el.disabled=true);
    status.textContent='正在读取市集设置…';
    let clearable=false;
    try{
      const data=await request('trade_settings',payload);
      league.value=data.league;
      clearable=data.local&&data.configured;
      status.textContent=(data.local?'P2F 本机配置':'共享配置')+' · '+(data.configured?'已配置，未验证登录状态':'未配置 Cookie');
    }catch(err){status.textContent=err.message}
    finally{controls.forEach(el=>el.disabled=false);$('trade-clear').disabled=!clearable}
  }
  trade.onsubmit=e=>{e.preventDefault();tradeSettings('save')};
  $('trade-clear').onclick=()=>tradeSettings('clear');
  function updateMode(){
    const hasTarget=!!fields.url.value.trim();
    $('mode').textContent=hasTarget?'参考构筑 · 分析 WeGame 目标角色':'自身优化 · 使用已绑定的国服角色';
    $('compare-option').hidden=$('supplement').hidden=!hasTarget;
  }
  fields.url.oninput=updateMode;
  async function loadDefaults(){
    try{
      const res=await fetch('/api/purchase');
      if(!res.ok)return;
      defaults=await res.json();
      for(const [select,val] of [[purchaseGoal,defaults.preference],[purchaseDepth,defaults.nextDepth]]){
        const label=Array.from(select.options).find(o=>o.value&&o.value===val)?.textContent;
        if(label)select.options[0].textContent='跟随 P2F · '+label;
      }
      if(buySlots===null)updateScope(null);
      if(preferences===null)drawPrefs();
    }catch{}
  }
  function showImport(open){
    wgForm.hidden=!open;
    displayPane();
    if(open){refreshCharacter();updateMode();loadDefaults();fields.url.focus()}
  }
  wgButton.onclick=()=>showImport(wgForm.hidden);
  for(const val of ['','200E','2D','2D（除主手外）','5D','10D','25D','50D','100D','150D','200D']){
    const b=document.createElement('button');
    b.type='button';b.textContent=val||'仅分析';b.dataset.val=val;
    b.onclick=()=>{fields.budget.value=val;updateBudget()};
    $('chips').append(b);
  }
  function updateBudget(){
    const value=fields.budget.value.trim();
    wgForm.noValidate=!value;
    $('options-hint').textContent=value?'将按以下条件查价，允许保留现穿或空位。':'可提前配置采购条件。预算留空时只分析，不查价。';
    for(const b of $('chips').children)b.setAttribute('aria-pressed',b.dataset.val===value);
    $('start').textContent=fields.auto_send.checked?(value?'生成方案并查价':'生成 BD 方案'):'导入聊天草稿';
  }
  fields.budget.oninput=fields.auto_send.onchange=updateBudget;
  updateBudget();
  prefSearch.onkeydown=e=>{if(e.key==='Enter')e.preventDefault()};
  wgForm.onsubmit=async e=>{
    e.preventDefault();
    const status=$('plan-status'), btn=$('start');
    if(btn.disabled)return;
    if(typeof window.p2fApplyWeGameTarget!=='function'){
      status.textContent='请用 start_full.bat 启动插件版。';return;
    }
    const occupied=()=>isBusy||document.getElementById('chat-input').value.trim();
    if(occupied()){status.textContent='请先等待当前分析结束并清空聊天草稿。';return}
    const payload={url:fields.url.value.trim(),budget:fields.budget.value.trim(),question:fields.question.value.trim(),
      compare_my_char:!!fields.url.value.trim()&&fields.compare.checked,pob_code:fields.url.value.trim()?fields.pob_code.value.trim():"",
      new_chat:fields.new_chat.checked,auto_send:fields.auto_send.checked};
    if(payload.budget){
      Object.assign(payload,{optimization_goal:purchaseGoal.value||null,search_depth:purchaseDepth.value||null,buy_slots:buySlots,preferences});
      if(purchaseGoal.value)payload.question+=' 采购方向采用'+purchaseGoal.selectedOptions[0].textContent+'。';
      if(buySlots?.length)payload.question+=' 允许按需采购'+buySlots.join('、')+'，范围内可保留现穿或空位，其他保留现穿。';
    }
    btn.disabled=true;status.textContent=(!payload.url||payload.compare_my_char||payload.budget)?'正在同步角色并校验装备、技能和天赋…':'正在读取目标构筑…';
    try{
      const data=await request('wegame_target',payload);
      if(occupied())throw Error('聊天已切换，请清空草稿后重试。');
      cached=null;
      showImport(false);
      window.p2fApplyWeGameTarget(data.item);
      refreshCharacter();
      fields.pob_code.value='';
      status.textContent='';
    }catch(err){status.textContent=err.message}
    finally{btn.disabled=false}
  };
  $('sources').onclick=e=>{if(e.target.dataset.kind)load(e.target.dataset.kind)};
  $('reload').onclick=()=>{
    if(!wgForm.hidden)return refreshCharacter();
    if(kind==='purchase'&&shopMode==='plan')return window.p2fRefreshPurchase?.();
    cached=null;if(kind==='compare'){form();compare(true)}else load()};
  body.onclick=e=>{
    const b=e.target.closest('button');if(!b)return;
    if(b.id==='bd-share-plan'){
      if(fields.url.value.trim()!==share)fields.pob_code.value='';
      wgForm.elements.url.value=share;
      wgForm.elements.compare.checked=base==='mine';
      showImport(true);return;
    }
    if(b.dataset.base||b.dataset.ref){
      base=b.dataset.base||base;reference=b.dataset.ref||reference;form();compare(!!b.dataset.base);return;
    }
    const {jump,set,gem}=b.dataset;
    if(jump) $(jump).scrollIntoView({block:'start'});
    if(set){filter=Number(set);groups();}
    if(gem) openSkillDetail(gem);
    if(b.id==='bd-tree') window.p2fShowPurchaseTree(sheet.tree);
  };
  window.bdPanel={
    load,refreshCharacter,tradeSettings,
    openPurchase(){
      wgForm.hidden=true;kind='purchase';shopMode='plan';
      switchLeftTab('bd');
      if(window.innerWidth<=960)switchMobilePane('atlas');
    },
    purchaseChanged(){if(base==='purchase'){cached=null;if(visible()&&kind==='compare')load();}if(visible()&&kind==='purchase')load();},
    reset(){useCurrentBinding=false;share='';cached=null;base='mine';reference='target';pending='';kind=null;serial++;if(visible())load();},
    imported(text){wgForm.hidden=true;pending=text;kind=null;switchLeftTab('bd');},
    afterReply(data,text){
      pending='';
      if(data.bd_plan||data.bd_refs||/<!--P2F-(PoB|Ninja|Character|WeGame):/.test(text)){
        kind=null;
        switchLeftTab('bd');
        if(window.innerWidth<=960) switchMobilePane('atlas');
      }
      else if(visible())load();
    }
  };
})();