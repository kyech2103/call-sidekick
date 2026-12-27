/**
 * 비서가 일하는 브라우저 화면을 공유 화면으로 실시간으로 보낸다 (ego-browser nodejs 전용, stage.py가 켠다).
 *
 * 워커가 따로 할 일은 없다. 이름이 CFG.prefix로 시작하는 작업 공간을 찾아 보기만 하고, 누르거나 고치지 않는다.
 * 로그인·결제·개인정보가 보일 수 있는 화면은 그림을 아예 보내지 않는다. 데몬이 꺼지면 스스로 끝난다.
 *
 * 주의: page.cdp()를 부르면 워커가 snapshot에서 받은 요소 번호(@12)가 무효가 되어 클릭이 실패한다(직접 확인함).
 * 그래서 보는 일은 evaluate와 screenshot만 쓰고, cdp는 탭을 처음 볼 때 크기를 맞추는 한 번뿐이다.
 * CFG = { url, token, prefix } 는 stage.py가 앞에 붙인다.
 */
const fs = await import("node:fs/promises");
const os = await import("node:os");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const watching = new Set();
let alive = true;

// 주소만 봐도 남에게 보이면 안 되는 곳
const PRIVATE_URL =
  /(^|[./_-])(log-?in|sign-?in|sign-?up|auth|oauth2?|sso|accounts?|nid|join|checkout|payments?|pay|orders?|order-?(form|sheet)|my-?page|my-?(bookings?|trips?|orders?|account|info)|wallet|billing|password|verify|cert|bank|banking|ibk|kbstar|shinhan|mail|gmail|inbox|messages?|messenger|chat|drive|calendar|photos|settings|profile)(?=[./_?-]|$)/i;

async function post(space, meta, body) {
  try {
    const r = await fetch(`${CFG.url}/live/frame?token=${CFG.token}`, {
      method: "POST",
      headers: { "x-live": encodeURIComponent(JSON.stringify({ space, ...meta })), "content-type": "image/png" },
      body,
      signal: AbortSignal.timeout(5000),
    });
    if (r.status === 403 || r.status === 410) alive = false;
  } catch (e) {
    if (!/timeout/i.test(String(e))) alive = false; // 데몬이 꺼졌다
  }
}

/** 페이지 안에서 실행: 가릴 화면인지, 덮을 글자가 어디인지, 커서가 어디인지. */
function look() {
  const key = Symbol.for("sidekick-pointer");
  if (!window[key]) {
    const p = { x: -1, y: -1, clicks: 0 };
    Object.defineProperty(window, key, { value: p });
    addEventListener("mousemove", (e) => { p.x = e.clientX; p.y = e.clientY; }, { capture: true, passive: true });
    addEventListener("mousedown", (e) => { p.x = e.clientX; p.y = e.clientY; p.clicks += 1; }, { capture: true, passive: true });
  }
  const seen = (e) => { const r = e.getBoundingClientRect(); return r.width > 1 && r.height > 1 && r.bottom > 0 && r.top < innerHeight; };
  const mine = /[\w.+-]+@[\w-]+\.[a-z]{2,}|01[016789][-\s.]?\d{3,4}[-\s.]?\d{4}|\d{6}\s?-\s?[1-4]\d{6}|(?:\d{4}[\s-]){3}\d{4}/i;
  let hide = "";
  for (const i of document.querySelectorAll("input,textarea,select")) {
    const kind = `${i.autocomplete || ""} ${i.type || ""}`;
    if (/password|cc-|one-time/i.test(kind) && seen(i)) hide = "secret";
    else if (i.type !== "hidden" && i.value && seen(i) && (mine.test(i.value) || /(^|\s)(name|tel|email|street|address|postal|bday|username|family|given)/i.test(kind))) hide = "personal";
    if (hide) break;
  }
  const masks = [];
  const walk = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_TEXT);
  for (let n, k = 0; (n = walk.nextNode()) && k < 20000 && masks.length < 40; k++) {
    if (n.data.length < 6 || !mine.test(n.data)) continue;
    const range = document.createRange();
    range.selectNodeContents(n);
    for (const r of range.getClientRects()) if (r.width && r.bottom > 0 && r.top < innerHeight) masks.push([r.x, r.y, r.width, r.height].map(Math.round));
  }
  // "최근 검색", "최근 본 상품", "찜한 숙소"처럼 이 사람이 전에 무엇을 봤는지 드러나는 칸은 통째로 덮는다
  const history = /^(최근\s*(검색|본|방문|조회|이용)|이전\s*검색|검색\s*기록|내\s*(예약|여행|주문|쿠폰|찜|장소)|찜한|나의\s|recent(ly)?\s|your\s(recent|orders|trips)|continue\s(watching|searching))/i;
  for (const e of document.querySelectorAll("h1,h2,h3,h4,h5,strong,b,p,span,dt,label,div")) {
    if (e.childElementCount > 1 || e.textContent.length > 30 || !history.test(e.textContent.trim()) || !seen(e)) continue;
    let box = e.closest("section,[role=region],[role=listbox],aside,dialog");
    if (!box || box.contains(document.querySelector("main")) || box.getBoundingClientRect().height > innerHeight * 0.7) {
      box = e; // 제목 아래 목록까지 담은 가장 가까운 상자
      while (box.parentElement && box.getBoundingClientRect().height < 60) box = box.parentElement;
    }
    const r = box.getBoundingClientRect();
    if (masks.length < 60) masks.push([r.x, r.y, r.width, r.height].map(Math.round));
  }
  const frames = [...document.querySelectorAll("iframe[src]")].filter(seen).map((f) => f.src);
  const p = window[key];
  return { hide, masks, frames, url: location.href, title: document.title, sx: scrollX, sy: scrollY, w: innerWidth, h: innerHeight, x: p.x, y: p.y, clicks: p.clicks };
}

const place = (url) => { try { const u = new URL(url); return u.protocol.startsWith("http") ? u.hostname + u.pathname : ""; } catch { return ""; } };
const isPrivate = (s) => s.hide || (PRIVATE_URL.test(place(s.url)) ? "page" : "") || (s.frames.some((f) => PRIVATE_URL.test(place(f))) ? "frame" : "");

async function follow(name) {
  const sized = new Set();
  const file = `${os.tmpdir().replaceAll("\\", "/")}/sidekick-live-${name}.png`; // 한 장을 계속 덮어쓰고 끝나면 지운다
  let last = null, lastMeta = "", still = 0, misses = 0, told = 0;
  const say = async (meta, body) => { told = Date.now(); await post(name, meta, body); };
  try {
    const task = await useTaskSpace(name);
    while (alive) {
      const started = Date.now();
      try {
        const tabs = await task.tabs();
        const tab = tabs.find((t) => t.active) || tabs.at(-1);
        if (!tab) throw new Error("no tab");
        if (!sized.has(tab.targetId)) { // 공유 화면에서 글자가 읽히도록 가로로 넓은 크기로 맞춘다
          sized.add(tab.targetId);
          await tab.page.cdp("Emulation.setDeviceMetricsOverride", { width: 1280, height: 800, deviceScaleFactor: 1, mobile: false }).catch(() => {});
        }
        const before = await tab.page.evaluate(look);
        if (!place(before.url)) { await sleep(250); continue; } // 빈 탭
        const why = isPrivate(before);
        if (why) {
          if (last !== why || Date.now() - told > 2000) await say({ hidden: why });
          last = why;
          await sleep(400);
          continue;
        }
        await tab.page.screenshot({ path: file });
        const shot = await fs.readFile(file);
        const after = await tab.page.evaluate(look);
        misses = 0;
        // 찍는 사이에 페이지가 바뀌거나 움직였으면 가림 판단이 맞지 않을 수 있으니 버린다
        if (isPrivate(after) || after.url !== before.url || after.sx !== before.sx || after.sy !== before.sy) continue;
        const { url, title, x, y, clicks, w, h, masks } = after;
        const meta = JSON.stringify([x, y, clicks, url, title]);
        const changed = !Buffer.isBuffer(last) || !shot.equals(last);
        if (changed || meta !== lastMeta) {
          still = 0;
          last = shot;
          lastMeta = meta;
          await say({ url, title, x, y, clicks, w, h, masks, changed }, changed ? shot : undefined);
        } else {
          still += 1;
          if (Date.now() - told > 2000) await say({ same: true });
        }
      } catch (e) {
        if (/user_control|delegated|took over|taken over|not under|ownership/i.test(String(e))) { await say({ hidden: "user" }); break; }
        if (++misses > 12) break;
        await sleep(250);
      }
      await sleep(Math.max(20, (still > 15 ? 450 : 160) - (Date.now() - started)));
    }
  } catch {
    // 시작하자마자 닫힌 공간. 다음 목록에서 다시 본다
  }
  await fs.rm(file, { force: true }).catch(() => {});
  watching.delete(name);
}

let gone = new Set();
while (alive) {
  try {
    const spaces = (await listTaskSpaces()).filter((s) => s.name?.startsWith(CFG.prefix));
    const names = new Set(spaces.map((s) => s.name));
    for (const s of spaces) {
      if (s.ownership === "agent" && !watching.has(s.name)) { watching.add(s.name); follow(s.name); }
      if (s.ownership === "agentDelegatedToUser") await post(s.name, { hidden: "user" }); // 로그인 등을 사람이 직접 하는 중
    }
    for (const n of gone) if (!names.has(n)) await post(n, { ended: true });
    gone = names;
  } catch {
    // ego가 잠깐 답하지 않을 때
  }
  await post("", {});
  await sleep(250);
}
for (let i = 0; i < 30 && watching.size; i++) await sleep(100); // 남은 그림을 지울 때까지
process.exit(0);
