const P2F_BASE = "http://127.0.0.1:8765";
const P2V_BASE = "http://127.0.0.1:8766";
const CN_TRADE_URL = "https://poe.game.qq.com/trade2/search/poe2";

const elStatus = document.getElementById("p2f-status");
const elP2VStatus = document.getElementById("p2v-status");
const elPageTitle = document.getElementById("page-title");
const elQuestion = document.getElementById("question");
const elPobOpt = document.getElementById("pob-opt");
const elBudgetOpt = document.getElementById("budget-opt");
const elBudgetChips = document.getElementById("budget-chips");
const elNewChat = document.getElementById("opt-newchat");
const elAutoSend = document.getElementById("opt-autosend");
const elCompareMyChar = document.getElementById("opt-compare-mychar");
const elBtn = document.getElementById("btn-send");
const elBtnCookie = document.getElementById("btn-sync-cookie");
const elMsg = document.getElementById("msg-box");

const wgLink = document.getElementById("wegame-link");
const wgMine = document.getElementById("wegame-mine");
const wgPage = /^https?:\/\/(?:www\.)?wegame\.com\.cn\/helper\/poe2\/(?:\?[^#]*)?#\/share\//i;
wgLink.oninput = () => { wgMine.checked=false; updateBudgetUI(); };
wgMine.onchange = updateBudgetUI;
let activeTab = null;
const slotNames = ["主手武器","副手","头盔","胸甲","手套","鞋子","项链","左戒","右戒","腰带","珠宝","武器组2主手","武器组2副手","武器组3主手","武器组3副手"];
const purchaseDepth = document.getElementById("purchase-depth");
purchaseDepth.value = localStorage.getItem("p2f_purchase_depth") || "";
purchaseDepth.onchange = () => localStorage.setItem("p2f_purchase_depth", purchaseDepth.value);
const purchaseGoal = document.getElementById("purchase-goal");
purchaseGoal.value = localStorage.getItem("p2f_purchase_goal") || "";
purchaseGoal.onchange = () => localStorage.setItem("p2f_purchase_goal", purchaseGoal.value);
let buySlots = null;
try {
  const stored = JSON.parse(localStorage.getItem("p2f_buy_slots") || "null");
  if (Array.isArray(stored)) buySlots = slotNames.filter(s => stored.includes(s));
} catch {}
const scopeGrid = document.getElementById("scope-slots");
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
  for (const box of scopeGrid.querySelectorAll("input")) box.checked = !!slots?.includes(box.value);
  document.getElementById("scope-title").textContent = "采购范围 · " +
    (slots === null ? "跟随 P2F" : slots.join(" / ") || "按构筑全部");
  localStorage.setItem("p2f_buy_slots",JSON.stringify(slots));
}
scopeGrid.onchange = () => updateScope(Array.from(scopeGrid.querySelectorAll("input:checked"),x=>x.value));
document.getElementById("scope-all").onclick = () => updateScope([]);
document.getElementById("scope-follow").onclick = () => updateScope(null);
updateScope(buySlots);

const prefList = document.getElementById("pref-list");
const prefSearch = document.getElementById("pref-search");
const prefResults = document.getElementById("pref-results");
let preferences = null, prefSeq = 0, prefTimer;
try {
  const saved = JSON.parse(localStorage.getItem("p2f_preferences") || "null");
  if (Array.isArray(saved)) preferences = saved.filter(r=>typeof r?.text==="string" && typeof r.id==="string").slice(0,12);
} catch {}
function savePrefs() {
  localStorage.setItem("p2f_preferences", JSON.stringify(preferences));
  document.getElementById("pref-title").textContent = "词条偏好 · " +
    (preferences === null ? "跟随 P2F" : preferences.length+" / 12");
}
function drawPrefs() {
  savePrefs();
  prefList.replaceChildren();
  for (const row of preferences || []) {
    const line = document.createElement("div");
    const title = document.createElement("strong");
    title.textContent = row.source+" · "+row.text;
    const slot = document.createElement("select");
    slot.add(new Option("自动分配", ""));
    for (const name of slotNames) slot.add(new Option(name,name));
    slot.value = row.slot;
    slot.onchange = () => { row.slot = slot.value; savePrefs(); };
    line.append(title,slot);
    for (const key of row.text.includes("#") ? ["min","count"] : ["count"]) {
      const input = document.createElement("input");
      input.type = "number";
      input.value = row[key] ?? "";
      input.placeholder = "最低值";
      input.setAttribute("aria-label", key==="min" ? "最低值" : "期望件数");
      if (key==="min") input.step = "any";
      else { input.required = true; input.min = 1; input.max = 20; }
      input.oninput = () => { row[key] = input.value==="" ? null : Number(input.value); savePrefs(); };
      line.append(input);
    }
    const remove = document.createElement("button");
    remove.textContent = "删除";
    remove.onclick = () => { preferences = preferences.filter(r=>r!==row); drawPrefs(); };
    line.append("件",remove);
    prefList.append(line);
  }
}
document.getElementById("pref-clear").onclick = () => { preferences=[]; drawPrefs(); };
document.getElementById("pref-follow").onclick = () => { preferences=null; drawPrefs(); };
prefSearch.oninput = () => {
  const query = prefSearch.value.trim(), seq = ++prefSeq;
  clearTimeout(prefTimer);
  prefResults.replaceChildren();
  if (!query) return;
  prefTimer = setTimeout(async () => {
    try {
      const res = await fetch(P2F_BASE+"/api/purchase", {
        method:"POST",headers:{"Content-Type":"application/json","X-P2F-Panel":"1"},
        body:JSON.stringify({action:"stats",query})
      });
      const data = await res.json();
      if (seq!==prefSeq) return;
      if (!res.ok || !data.rows) throw Error(data.error);
      if (!data.rows.length) prefResults.textContent = "未匹配到市集词条";
      for (const row of data.rows) {
        const button = document.createElement("button");
        button.textContent = row.source+" · "+row.text;
        button.onclick = () => {
          if (preferences?.length>=12) { prefResults.textContent="最多添加 12 条"; return; }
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

function showMsg(kind, text) {
  elMsg.className = "msg " + kind;
  elMsg.textContent = text;
}

function updateBudgetUI() {
  if (!elBudgetOpt) return;
  const val = (elBudgetOpt.value || "").trim();
  if (elBudgetChips) {
    for (const ch of elBudgetChips.querySelectorAll(".bchip")) {
      ch.classList.toggle("active", (ch.getAttribute("data-val") || "") === val);
    }
  }
  const wg = !!wgLink.value.trim();
  document.getElementById("wegame-options").hidden = !wg;
  elPobOpt.disabled = wg;
  elCompareMyChar.disabled = wg && wgMine.checked;
  if (wg) {
    elBtn.textContent = wgMine.checked ? "同步我的国服角色并体检" :
      "导入 WeGame 目标并生成方案" + (val ? " · " + val + " 采购" : "");
  } else {
    elBtn.textContent = val
      ? `⚡ 一键导入：BD 拆解 → 权重 → ${val} 采购单`
      : "⚡ 一键提取前端数据并发送到 P2F（仅拆解 BD）";
  }
}

function loadPrefs() {
  try {
    const nc = localStorage.getItem("p2f_ext_newchat");
    const as = localStorage.getItem("p2f_ext_autosend");
    const cm = localStorage.getItem("p2f_ext_compare_mychar");
    const bg = localStorage.getItem("p2f_ext_budget");
    if (nc !== null) elNewChat.checked = nc === "1";
    if (as !== null) elAutoSend.checked = as === "1";
    if (cm !== null) elCompareMyChar.checked = cm === "1";
    if (bg !== null && elBudgetOpt) elBudgetOpt.value = bg;
  } catch (e) {}
  updateBudgetUI();
}

function savePrefs() {
  try {
    localStorage.setItem("p2f_ext_newchat", elNewChat.checked ? "1" : "0");
    localStorage.setItem("p2f_ext_autosend", elAutoSend.checked ? "1" : "0");
    localStorage.setItem("p2f_ext_compare_mychar", elCompareMyChar.checked ? "1" : "0");
    if (elBudgetOpt) localStorage.setItem("p2f_ext_budget", (elBudgetOpt.value || "").trim());
  } catch (e) {}
  updateBudgetUI();
}

elNewChat.addEventListener("change", savePrefs);
elAutoSend.addEventListener("change", savePrefs);
elCompareMyChar.addEventListener("change", savePrefs);
if (elBudgetOpt) elBudgetOpt.addEventListener("input", savePrefs);
if (elBudgetChips) {
  elBudgetChips.addEventListener("click", (ev) => {
    const t = ev.target && ev.target.closest ? ev.target.closest(".bchip") : null;
    if (!t || !elBudgetOpt) return;
    elBudgetOpt.value = t.getAttribute("data-val") || "";
    savePrefs();
  });
}

async function checkP2F() {
  try {
    const resp = await fetch(`${P2F_BASE}/api/ext_ping`, { cache: "no-store" });
    if (resp.ok) {
      const data = await resp.json();
      if (data && data.ok) {
        elStatus.textContent = "● P2F 已连接";
        elStatus.className = "status ok";
        return true;
      }
    }
  } catch (e) {}
  elStatus.textContent = "○ P2F 未启动";
  elStatus.className = "status err";
  return false;
}

async function checkP2V() {
  try {
    const resp = await fetch(`${P2V_BASE}/api/ping`, { cache: "no-store" });
    if (resp.ok) {
      const data = await resp.json();
      if (data && data.ok) {
        elP2VStatus.textContent = "● P2V 已连接";
        elP2VStatus.className = "status ok";
        return true;
      }
    }
  } catch (e) {}
  elP2VStatus.textContent = "○ P2V 未启动";
  elP2VStatus.className = "status err";
  return false;
}

async function initPopup() {
  loadPrefs();
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  activeTab = tab || null;
  if (activeTab) {
    const u = activeTab.url || "";
    const isWeGame = wgPage.test(u);
    const isCnTrade = /poe\.game\.qq\.com/i.test(u);
    elPageTitle.textContent = isWeGame
      ? "WeGame 国服分享页（默认导入为目标 BD）"
      : isCnTrade
        ? "国服 PoE2 官网市集（可直接点下方绿色按钮同步 Cookie）"
        : (activeTab.title || u || "当前页面");
    elPageTitle.title = u;
    if (isWeGame && !wgLink.value.trim()) wgLink.value = u;
    updateBudgetUI();
    if (isCnTrade && elBtnCookie) {
      elBtnCookie.classList.add("highlight");
    }
  } else {
    elPageTitle.textContent = "未找到活动标签页";
  }
  await Promise.all([checkP2F(), checkP2V()]);
}

/**
 * 注入到当前页面中执行的前端数据提取函数（纯读取当前页面已渲染 DOM，不发任何外部爬虫请求）。
 */
function extractPageBuildData() {
  const url = location.href;
  const title = document.title || "";

  // 1. 检查页面输入框/文本框是否已经带有 PoB 分享码或 pobb.in 链接
  let pobCode = "";
  const pobRe = /e[JNA][A-Za-z0-9\-_+=/]{80,}/;
  const pobUrlRe = /https?:\/\/[^\s]*(?:pobb\.in\/[A-Za-z0-9_\-]+|poe\.ninja\/(?:poe2\/)?pob\/[A-Za-z0-9_\-]+)/i;
  for (const el of document.querySelectorAll("input, textarea")) {
    const v = (el.value || el.getAttribute("value") || "").trim();
    if (!v) continue;
    const m = v.match(pobRe) || v.match(pobUrlRe);
    if (m) {
      pobCode = m[0];
      break;
    }
  }
  if (!pobCode) {
    for (const a of document.querySelectorAll("a[href]")) {
      const href = a.href || "";
      if (pobUrlRe.test(href)) {
        pobCode = href;
        break;
      }
    }
  }

  // 2. 从所有 Trade 链接 (?q=JSON) 提取精确的暗金/装备名与底材（可 100% 抓出 PoB 丢失的 1.0 新暗金如 Oro's Sacrifice！）
  const tradeItems = [];
  const seenTrade = new Set();
  for (const a of document.querySelectorAll("a[href*='trade']")) {
    try {
      const u = new URL(a.href);
      const qRaw = u.searchParams.get("q");
      if (!qRaw) continue;
      const qObj = JSON.parse(qRaw);
      const qry = qObj && qObj.query ? qObj.query : qObj;
      const nm = (qry && qry.name ? (typeof qry.name === "string" ? qry.name : qry.name.option || "") : "").trim();
      const tp = (qry && qry.type ? (typeof qry.type === "string" ? qry.type : qry.type.option || "") : "").trim();
      const label = nm && tp ? `${nm} (${tp})` : (nm || tp);
      if (label && !seenTrade.has(label.toLowerCase())) {
        seenTrade.add(label.toLowerCase());
        tradeItems.push({ name: nm, type: tp, label });
      }
    } catch (e) {}
  }

  // 3. 收集页面中所有有意义的图鉴候选词（img alt / title / aria-label / Trade 链接物品名）
  const candSet = new Set();
  const addCand = (raw) => {
    const s = (raw || "").replace(/\s+/g, " ").trim();
    if (!s || s.length < 3 || s.length > 65) return;
    if (/^(icon|image|logo|avatar|poe\.ninja|copy|close|menu|search|filter|arrow|trade)$/i.test(s)) return;
    candSet.add(s);
  };
  for (const ti of tradeItems) {
    if (ti.name) addCand(ti.name);
    if (ti.type) addCand(ti.type);
  }

  const rootEl = document.querySelector("main") || document.body;
  for (const img of rootEl.querySelectorAll("img[alt], img[title]")) {
    addCand(img.getAttribute("alt"));
    addCand(img.getAttribute("title"));
  }
  // 同时扫描装备区及页面图片 URL，保留完整 CDN 路径（用于后端解码 web.poecdn.com/gen/image/<base64>/ 提取暗金原名！）
  const imgSrcHints = [];
  const equipImgUrls = [];
  for (const img of rootEl.querySelectorAll("img[src]")) {
    const src = img.getAttribute("src") || "";
    if (/gen\/image\/|unique|items|weapons|armours|jewels|flasks|poecdn|announcements/i.test(src)) {
      if (src.length <= 600) equipImgUrls.push(src);
      const fname = src.split("?")[0].split("/").pop() || "";
      if (fname && fname.length >= 5) imgSrcHints.push(fname);
    }
  }
  for (const el of rootEl.querySelectorAll("[title], [aria-label]")) {
    if (el.tagName === "IMG") continue;
    addCand(el.getAttribute("title"));
    addCand(el.getAttribute("aria-label"));
  }

  // 4. 精准提取 Skills 与 Equipment 区块的原始文本与结构
  const items = [];
  const seenItemKey = new Set();
  for (const ti of tradeItems) {
    const k = (ti.name || ti.label).toLowerCase();
    if (!seenItemKey.has(k)) {
      seenItemKey.add(k);
      items.push(ti.name || ti.label);
    }
  }

  const headings = Array.from(rootEl.querySelectorAll("h1, h2, h3, h4, h5, section header, div[class*='header'], div[class*='title']"));
  const findSectionByHeading = (re) => {
    for (const h of headings) {
      const txt = (h.textContent || "").trim();
      if (txt.length <= 32 && re.test(txt)) {
        let box = h.closest("section, article") || h.parentElement;
        if (box && box.textContent.trim().length < txt.length + 10 && box.parentElement) {
          box = box.parentElement;
        }
        if (box) return box;
      }
    }
    return null;
  };

  const skillsSec = findSectionByHeading(/^skills?$/i);
  const skillsText = skillsSec ? (skillsSec.innerText || "").trim() : "";

  const equipSec = findSectionByHeading(/^(equipment|items|gear)$/i);
  if (equipSec) {
    for (const im of equipSec.querySelectorAll("img[alt], img[title]")) {
      const nm = (im.getAttribute("alt") || im.getAttribute("title") || "").trim();
      if (nm && nm.length >= 3 && nm.length <= 65 && !seenItemKey.has(nm.toLowerCase())) {
        seenItemKey.add(nm.toLowerCase());
        items.push(nm);
      }
    }
  }

  // 5. 提取主区域可见文本（供后端解析面板、升华说明与完整技能区）
  const pageText = (rootEl.innerText || document.body.innerText || "").trim();

  return {
    url,
    title,
    pob_code: pobCode,
    trade_items: tradeItems,
    img_src_hints: Array.from(new Set(imgSrcHints)).slice(0, 40),
    equip_img_urls: Array.from(new Set(equipImgUrls)).slice(0, 40),
    items: items,
    skills_text: skillsText,
    skills: [],
    candidates: Array.from(candSet),
    page_text: pageText,
  };
}

async function focusOrOpenP2F() {
  const tabs = await chrome.tabs.query({
    url: [`${P2F_BASE}/*`, "http://localhost:8765/*"],
  });
  if (tabs && tabs.length > 0) {
    const t = tabs[0];
    await chrome.tabs.update(t.id, { active: true });
    if (t.windowId !== undefined) {
      await chrome.windows.update(t.windowId, { focused: true });
    }
  } else {
    await chrome.tabs.create({ url: `${P2F_BASE}/` });
  }
}

elBtn.addEventListener("click", async () => {
  const link = wgLink.value.trim();
  const mine = wgMine.checked;
  if (!link && activeTab && wgPage.test(activeTab.url || "")) {
    showMsg("err", "请填写 WeGame 分享链接或分享码。"); return;
  }
  if (!link && (!activeTab || !activeTab.id)) {
    showMsg("err", "未获取到当前标签页，请先打开一个 poe.ninja 角色页面。");
    return;
  }
  if (!link && /^(chrome|edge|about|chrome-extension|extension):/i.test(activeTab.url || "")) {
    showMsg("err", "当前是浏览器内置页面，请切换到 poe.ninja 等构筑网页后再点此按钮。");
    return;
  }

  elBtn.disabled = true;
  showMsg("info", "正在读取当前网页前端数据…");

  try {
    const p2fUp = await checkP2F();
    if (!p2fUp) {
      showMsg("err", "未检测到本地 P2F 服务（127.0.0.1:8765）。请先双击桌面「PoE2 Foundry」图标启动后再试。");
      elBtn.disabled = false;
      return;
    }

    let extracted;
    if (link) {
      extracted = {url:link, wegame_mode:mine ? "mine" : "target"};
    } else {
      const results = await chrome.scripting.executeScript({
        target: { tabId: activeTab.id }, func: extractPageBuildData,
      });
      extracted = results?.[0]?.result;
      if (!extracted) throw new Error("未能从当前页面读取到数据");
      const manualPob = elPobOpt.value.trim();
      if (manualPob) {
        extracted.pob_code = manualPob;
        extracted.manual_pob = true;
      }
    }
    const rawQuestion = (elQuestion.value || "").trim();
    const budgetVal = elBudgetOpt ? (elBudgetOpt.value || "").trim() : "";
    if (budgetVal) {
      const baseQ = rawQuestion || "请深度拆解这套 BD 的核心机制、主输出技能与辅助连线逻辑、关键暗金/装备协同、升华与天赋路线，并给出成型优先级与避坑建议";
      extracted.question = `${baseQ}；并在拆解完成后直接按总预算【${budgetVal}】执行权重拆解与国服实盘比价，在交互面板展示采购结果，聊天不要列清单。`;
      if (purchaseDepth.value) extracted.search_depth = purchaseDepth.value;
      if (purchaseGoal.value) {
        extracted.optimization_goal = purchaseGoal.value;
        extracted.question += " 采购方向采用"+purchaseGoal.selectedOptions[0].text+"。";
      }
      if (preferences !== null) {
        if (![...prefList.querySelectorAll("input")].every(el=>el.reportValidity())) return;
        extracted.preferences = preferences.map(({id,slot,min,count})=>({id,slot,min,count}));
      }
      if (buySlots !== null) {
        extracted.buy_slots = buySlots;
        if (buySlots.length) extracted.question += " 允许按需采购"+buySlots.join("、")+"，范围内可保留现穿或空位，其他保留现穿。";
      }
    } else {
      extracted.question = rawQuestion;
    }
    extracted.budget = budgetVal;
    extracted.new_chat = elNewChat.checked;
    extracted.auto_send = elAutoSend.checked;
    extracted.compare_my_char = !(link && mine) && elCompareMyChar.checked;

    showMsg("info", "正在推送到本地 P2F 并映射 1.0 中文图鉴…");
    const resp = await fetch(`${P2F_BASE}/api/${link && !mine ? "ext_wegame_target" : "ext_import"}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(extracted),
    });
    const data = await resp.json();
    if (!resp.ok || !data.ok) {
      throw new Error((data && data.error) || `HTTP ${resp.status}`);
    }

    showMsg(
      "ok",
      `✅ ${data.summary || "导入成功"}！识别到 ${data.matched_uniques} 件暗金、${data.matched_skills} 组技能` +
        (data.has_pob ? "（含 PoB 完整天赋树）" : "") +
        (data.ninja_snapshot ? "，已保存原始文档" : "") +
        "，正在切到 P2F…"
    );
    setTimeout(() => {
      focusOrOpenP2F().then(() => window.close());
    }, 450);
  } catch (err) {
    showMsg("err", "导入失败：" + (err && err.message ? err.message : String(err)));
    elBtn.disabled = false;
  }
});

async function readCnTradeCookieHeader() {
  if (!chrome.cookies || !chrome.cookies.getAll) {
    throw new Error("当前扩展缺少 cookies 权限，请先在浏览器扩展管理页点一次「重新加载(刷新)」按钮。");
  }
  const [urlCookies, hostCookies] = await Promise.all([
    chrome.cookies.getAll({ url: CN_TRADE_URL }),
    chrome.cookies.getAll({ domain: "poe.game.qq.com" }),
  ]);
  const byName = new Map();
  // 先放泛域 cookie，再用精确主机 cookie 覆盖同名项，避免取到旧值
  for (const c of [...urlCookies, ...hostCookies]) {
    if (!c || !c.name || !c.value) continue;
    const isExact = (c.domain || "").replace(/^\./, "").toLowerCase() === "poe.game.qq.com";
    const prev = byName.get(c.name);
    if (!prev || isExact) {
      byName.set(c.name, c.value);
    }
  }
  const names = Array.from(byName.keys());
  const hasSess = byName.has("POESESSID");
  const header = names.map((k) => `${k}=${byName.get(k)}`).join("; ");
  return { header, count: names.length, hasSess };
}

if (elBtnCookie) {
  elBtnCookie.addEventListener("click", async () => {
    elBtnCookie.disabled = true;
    showMsg("info", "正在读取浏览器中的国服官网市集 Cookie…");
    try {
      const { header, count, hasSess } = await readCnTradeCookieHeader();
      if (!header || !hasSess) {
        showMsg(
          "err",
          "未检测到国服市集登录态（缺少 POESESSID）。已为你打开国服官网市集页，请用 QQ/微信扫码登录成功后再点一次此按钮！"
        );
        await chrome.tabs.create({ url: CN_TRADE_URL });
        elBtnCookie.disabled = false;
        return;
      }

      const p2vUp = await checkP2V();
      if (!p2vUp) {
        showMsg(
          "err",
          "已读到有效 Cookie（含 POESESSID），但本地 P2V (127.0.0.1:8766) 未启动。请先双击桌面「PoE2 Vault 鉴宝阁」后再点此按钮。"
        );
        elBtnCookie.disabled = false;
        return;
      }

      showMsg("info", `已读取 ${count} 项 Cookie（含 POESESSID），正在同步到 P2V & P2F…`);
      const saveResp = await fetch(`${P2V_BASE}/api/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ poe_cn: { cookie: header } }),
      });
      const saveData = await saveResp.json();
      if (!saveResp.ok || !saveData.ok) {
        throw new Error((saveData && saveData.error) || `保存失败 HTTP ${saveResp.status}`);
      }

      showMsg("info", "Cookie 已写入，正在实测国服市集登录态是否有效…");
      const testResp = await fetch(`${P2V_BASE}/api/test_trade`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      const testData = await testResp.json();
      if (testData && testData.ok && testData.auth_ok) {
        showMsg(
          "ok",
          `✅ 同步并校验通过！（${count} 项 Cookie 已写入 P2V & P2F）${testData.message || ""}`
        );
      } else if (testData && testData.ok && testData.auth_ok === false) {
        showMsg(
          "err",
          `⚠️ Cookie 已同步，但国服返回登录态已失效：${testData.message || ""} 请在官网市集重新扫码登录后再同步一次。`
        );
      } else {
        showMsg("ok", `✅ Cookie 已写入 P2V & P2F（${count} 项）。${(testData && testData.message) || ""}`);
      }
    } catch (err) {
      showMsg("err", "同步失败：" + (err && err.message ? err.message : String(err)));
    } finally {
      elBtnCookie.disabled = false;
    }
  });
}

initPopup();
