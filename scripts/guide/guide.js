"use strict";
const data = null /*DATA*/;
const byId = id => document.getElementById(id);
const viewer = byId("viewer");
const query = byId("search");
const element = (tag, text) => {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = text;
  return el;
};
let lang = 0, showIndex = false, cursor = 0, visible = [];
const tr = (english, chinese) => lang ? chinese : english;
const numbered = n => String(n).padStart(2, "0");

function render() {
  document.documentElement.lang = tr("en", "zh-CN");
  document.title = tr("Visual guide", "离线图解") + " · Autonomous Hive";
  byId("language").lang = tr("zh-CN", "en");
  byId("language").textContent = tr("中文", "English");
  byId("version").textContent = "v" + data.version;
  byId("eyebrow").textContent = tr("OFFLINE VISUAL GUIDE", "离线图解");
  byId("headline").textContent = tr("Follow a decision through the hive.", "从一个目标，追到一份报告。");
  byId("intro").textContent = tr(
    "Select any screenshot to enlarge it. The first two show a simulation. The rest use a local installation and scripted examples.",
    "点击任意图片可放大。前两张展示离线模拟，其余来自本地安装和脚本演练。");
  byId("screens").textContent = tr("Screenshots", "界面实拍") + " · " + data.shots.length;
  byId("index").textContent = tr("Features", "功能索引") + " · " + data.features.length;
  byId("screens").setAttribute("aria-pressed", String(!showIndex));
  byId("index").setAttribute("aria-pressed", String(showIndex));
  query.placeholder = showIndex ? tr("Search by feature or file", "搜索功能或代码路径") : tr("Search screenshots", "搜索图片与说明");
  query.setAttribute("aria-label", query.placeholder);
  byId("clear").textContent = tr("Clear search", "清空搜索");
  byId("footer").textContent = tr("All images and descriptions are included in this file.", "图片和说明都保存在这份文件中。");
  const target = byId("content");
  target.replaceChildren();
  const words = query.value.trim().toLowerCase().split(/\s+/);
  const items = showIndex ? data.features : data.shots;
  visible = items.filter(item => {
    const text = [...item.name, ...item.text, ...item.group, ...(item.refs?.flat() || [])].join(" ").toLowerCase();
    return words.every(word => text.includes(word));
  });
  byId("clear").hidden = !query.value;
  byId("total").textContent = visible.length ? tr(`Showing ${visible.length} of ${items.length}`, `显示 ${visible.length} / ${items.length}`)
    : tr("No matches. Try a different keyword.", "没有匹配项，请换一个关键词。");
  let group, section;
  visible.forEach((item, i) => {
    if (item.group[lang] !== group) {
      group = item.group[lang];
      section = element("div");
      section.className = showIndex ? "index" : "gallery";
      target.append(element("h2", group), section);
    }
    const card = element(showIndex ? "article" : "button");
    if (!showIndex) {
      const frame = element("span"), img = element("img");
      frame.className = "photo";
      img.loading = "lazy";
      img.alt = "";
      img.src = item.image;
      frame.append(img);
      card.append(frame);
      card.addEventListener("click", () => openShot(i));
    }
    const body = element("span");
    body.className = "copy";
    body.append(element("small", numbered(items.indexOf(item) + 1)), element("strong", item.name[lang]), element("span", item.text[lang]));
    if (showIndex) {
      const files = element("span");
      files.className = "refs";
      for (const ref of item.refs[lang]) files.append(element("code", ref));
      body.append(files);
    }
    card.append(body);
    section.append(card);
  });
}
function zoom(large) {
  const frame = byId("stage");
  frame.classList.toggle("large", large);
  byId("zoom").setAttribute("aria-pressed", String(large));
  byId("zoom").textContent = large ? tr("Fit", "适应窗口") : tr("Zoom", "放大");
  frame.scrollTo(0, 0);
}

function openShot(i) {
  if (showIndex || !visible.length) return;
  cursor = (i + visible.length) % visible.length;
  const shot = visible[cursor];
  byId("position").textContent = numbered(cursor + 1) + " / " + numbered(visible.length);
  byId("image").src = shot.image;
  byId("image").alt = shot.name[lang];
  byId("caption").querySelector("h2").textContent = shot.name[lang];
  byId("caption").querySelector("p").textContent = shot.text[lang];
  byId("close").textContent = tr("Close", "关闭");
  byId("prev").setAttribute("aria-label", tr("Previous image", "上一张"));
  byId("next").setAttribute("aria-label", tr("Next image", "下一张"));
  byId("next").disabled = byId("prev").disabled = visible.length === 1;
  zoom(false);
  if (!viewer.open) viewer.showModal();
}

byId("prev").onclick = () => openShot(cursor - 1);
byId("next").onclick = () => openShot(cursor + 1);
byId("close").onclick = () => viewer.close();
byId("zoom").onclick = () => zoom(!byId("stage").classList.contains("large"));
viewer.onkeydown = event => {
  if (!["ArrowLeft", "ArrowRight"].includes(event.key) || byId("stage").classList.contains("large")) return;
  event.preventDefault();
  openShot(cursor + (event.key === "ArrowLeft" ? -1 : 1));
};
byId("language").onclick = () => { lang = 1 - lang; render(); };
byId("screens").onclick = () => { showIndex = false; query.value = ""; render(); };
byId("index").onclick = () => { showIndex = true; query.value = ""; render(); };
byId("clear").onclick = () => { query.value = ""; render(); query.focus(); };
query.oninput = render;
render();
