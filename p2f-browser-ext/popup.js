const P2F_BASE = "http://127.0.0.1:8765";

const elStatus = document.getElementById("p2f-status");
const elPageTitle = document.getElementById("page-title");
const elQuestion = document.getElementById("question");
const elPobOpt = document.getElementById("pob-opt");
const elNewChat = document.getElementById("opt-newchat");
const elAutoSend = document.getElementById("opt-autosend");
const elCompareMyChar = document.getElementById("opt-compare-mychar");
const elBtn = document.getElementById("btn-send");
const elMsg = document.getElementById("msg-box");

let activeTab = null;

function showMsg(kind, text) {
  elMsg.className = "msg " + kind;
  elMsg.textContent = text;
}

function loadPrefs() {
  try {
    const nc = localStorage.getItem("p2f_ext_newchat");
    const as = localStorage.getItem("p2f_ext_autosend");
    const cm = localStorage.getItem("p2f_ext_compare_mychar");
    if (nc !== null) elNewChat.checked = nc === "1";
    if (as !== null) elAutoSend.checked = as === "1";
    if (cm !== null) elCompareMyChar.checked = cm === "1";
  } catch (e) {}
}

function savePrefs() {
  try {
    localStorage.setItem("p2f_ext_newchat", elNewChat.checked ? "1" : "0");
    localStorage.setItem("p2f_ext_autosend", elAutoSend.checked ? "1" : "0");
    localStorage.setItem("p2f_ext_compare_mychar", elCompareMyChar.checked ? "1" : "0");
  } catch (e) {}
}

elNewChat.addEventListener("change", savePrefs);
elAutoSend.addEventListener("change", savePrefs);
elCompareMyChar.addEventListener("change", savePrefs);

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

async function initPopup() {
  loadPrefs();
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  activeTab = tab || null;
  if (activeTab) {
    const isWeGame = /wegame\.com\.cn\/helper\/poe2\/.*#\/share\//i.test(activeTab.url || "");
    elPageTitle.textContent = isWeGame
      ? "WeGame 国服角色页（将自动同步为我的角色）"
      : (activeTab.title || activeTab.url || "当前页面");
    elPageTitle.title = activeTab.url || "";
    if (isWeGame) {
      elBtn.textContent = "⚡ 同步我的国服角色到 P2F 并体检优化";
    }
  } else {
    elPageTitle.textContent = "未找到活动标签页";
  }
  await checkP2F();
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
    trade_items: tradeItems.slice(0, 30),
    img_src_hints: Array.from(new Set(imgSrcHints)).slice(0, 40),
    equip_img_urls: Array.from(new Set(equipImgUrls)).slice(0, 40),
    items: items.slice(0, 30),
    skills_text: skillsText.slice(0, 4000),
    skills: [],
    candidates: Array.from(candSet).slice(0, 150),
    page_text: pageText.slice(0, 14000),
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
  if (!activeTab || !activeTab.id) {
    showMsg("err", "未获取到当前标签页，请先打开一个 poe.ninja 角色页面。");
    return;
  }
  if (/^(chrome|edge|about|chrome-extension|extension):/i.test(activeTab.url || "")) {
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

    const results = await chrome.scripting.executeScript({
      target: { tabId: activeTab.id },
      func: extractPageBuildData,
    });
    const extracted = results && results[0] ? results[0].result : null;
    if (!extracted) {
      throw new Error("未能从当前页面读取到数据");
    }

    const manualPob = (elPobOpt.value || "").trim();
    if (manualPob) {
      extracted.pob_code = manualPob;
    }
    extracted.question = (elQuestion.value || "").trim();
    extracted.new_chat = elNewChat.checked;
    extracted.auto_send = elAutoSend.checked;
    extracted.compare_my_char = elCompareMyChar.checked;

    showMsg("info", "正在推送到本地 P2F 并映射 1.0 中文图鉴…");
    const resp = await fetch(`${P2F_BASE}/api/ext_import`, {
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
      `✅ 导入成功！识别到 ${data.matched_uniques} 件暗金、${data.matched_skills} 颗技能` +
        (data.has_pob ? "（含 PoB 完整天赋树）" : "") +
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

initPopup();
