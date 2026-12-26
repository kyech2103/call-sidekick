/**
 * 네이버 지도 고마찰 작업 통합 헬퍼 (ego-browser nodejs 전용).
 *
 * 커맨드 파일은 URL 쿼리(?cmd=<encoded_path>) 우선, 없으면 ~/.call-sidekick/naver_map_cmd.json:
 * - search: { action: "search", query, space?, page? }
 * - save:   { action: "save", folder, queries: [...], createFolder?: true, regionHint?, space?, page? }
 * - route:  { action: "route", stops: [2..7개], mode?: "car"|"walk"|"bike", regionHint?, space?, page? }
 * - folder: { action: "folder", url, space?, page? }
 */
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const cmdParam = new URL(import.meta.url).searchParams.get("cmd");
const CMD_PATH = cmdParam ? decodeURIComponent(cmdParam) : path.join(os.homedir(), ".call-sidekick", "naver_map_cmd.json");
const cmd = JSON.parse(fs.readFileSync(CMD_PATH, "utf-8"));

const SPACE = cmd.space || "call-sidekick";
const PAGE_LABEL = cmd.page || "p1";

const entry = (await listTaskSpaces()).find((s) => s.name === SPACE);
const task = !entry
  ? await createTaskSpace(SPACE)
  : entry.ownership === "user"
    ? await claimTaskSpace(entry.name)
    : entry.ownership === "agentDelegatedToUser"
      ? await takeOverTaskSpace(entry.name)
      : await useTaskSpace(entry.name);

const page = task.page(PAGE_LABEL);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const cleanText = (s) => String(s || "").replace(/\s+/g, " ").trim();

async function waitForSearchLoaded(timeoutMs = 7000) {
  const deadline = Date.now() + timeoutMs;
  let snap = "";
  while (Date.now() < deadline) {
    snap = await page.snapshot();
    if (snap.includes("#bookmark]")) return snap;
    const sm = snap.match(/iframe "Naver Place Search" \[ref=(\d+)/);
    if (sm && !snap.includes('name="loading"')) {
      const sub = await page.snapshot({ scope: "subtree", root: `@${sm[1]}` });
      if (/button \[ref=\d+|anchor \[ref=\d+/.test(sub)) return snap;
    }
    await sleep(350);
  }
  return snap;
}

async function waitForDialog(timeoutMs = 4000, scope = undefined) {
  const loops = Math.ceil(timeoutMs / 400);
  let snap = "";
  for (let i = 0; i < loops; i++) {
    snap = await page.snapshot(scope ? { scope } : undefined);
    if (snap.includes('dialog "장소 저장"')) return snap;
    await sleep(400);
  }
  return snap;
}

async function createFolderInDialog(folderName) {
  // 실측 검증: "새 리스트 추가" 폼은 dialog 하단에 펼쳐지므로 full_page 스냅샷으로 ref를 찾는다.
  const pre = await page.snapshot({ scope: "full_page" });
  const newBtn =
    pre.match(/button \[ref=(\d+),[^\]]*name="새 리스트 만들기"\]/) ||
    pre.match(/button \[ref=(\d+)[^\]]*\]\s*\n(?:[^\n]*\n){0,3}\s*text "새 리스트 만들기"/);
  if (!newBtn) {
    console.log("CREATE_FOLDER_ERR: NO_NEW_LIST_BUTTON");
    return false;
  }
  await page.click(`@${newBtn[1]}`);

  let formSnap = "";
  let nameRef = null;
  for (let i = 0; i < 10; i++) {
    await sleep(350);
    formSnap = await page.snapshot({ scope: "full_page" });
    const m = formSnap.match(/textbox "새 리스트명" \[ref=(\d+)/);
    if (m) {
      nameRef = m[1];
      break;
    }
  }
  if (!nameRef) {
    console.log("CREATE_FOLDER_ERR: NO_NAME_TEXTBOX");
    return false;
  }

  await page.click(`@${nameRef}`);
  await page.keyboard.paste(folderName);
  await sleep(300);

  const afterIdx = formSnap.indexOf("새 리스트 추가");
  const section = afterIdx >= 0 ? formSnap.slice(afterIdx) : formSnap;
  const doneBtn =
    section.match(/button \[ref=(\d+),[^\]]*name="완료"\]/) ||
    section.match(/button \[ref=(\d+)[^\]]*\]\s*\n\s*text "완료"/);
  if (!doneBtn) {
    console.log("CREATE_FOLDER_ERR: NO_DONE_BUTTON");
    return false;
  }
  await page.click(`@${doneBtn[1]}`);

  const escaped = folderName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const folderRe = new RegExp(`checkbox "${escaped}" \\[ref=\\d+`);
  for (let i = 0; i < 10; i++) {
    await sleep(400);
    const checkSnap = await page.snapshot({ scope: "full_page" });
    if (folderRe.test(checkSnap)) return true;
  }
  console.log("CREATE_FOLDER_ERR: FOLDER_DID_NOT_APPEAR_AFTER_DONE");
  return false;
}

async function pickSearchResult(snap, regionHint = "") {
  const m = snap.match(/iframe "Naver Place Search" \[ref=(\d+)/);
  if (!m) return null;
  const sub = await page.snapshot({ scope: "subtree", root: `@${m[1]}` });
  const lines = sub.split("\n");
  const candidates = [];
  for (let i = 0; i < lines.length; i++) {
    const bm = lines[i].match(/(?:button|anchor) \[ref=(\d+)/);
    if (bm) {
      const ctx = cleanText(lines.slice(i, i + 6).join(" "));
      if (ctx.length > 0 && !/이전|다음|닫기|더보기|필터/.test(ctx)) {
        candidates.push({ ref: bm[1], ctx });
      }
    }
  }
  if (!candidates.length) return null;
  if (regionHint) {
    const hit = candidates.find((c) => c.ctx.includes(regionHint));
    if (hit) return hit;
  }
  return candidates[0];
}

async function saveCurrentPlaceToFolder(folderName, allowCreate = false, regionHint = "") {
  let snap = await page.snapshot();
  if (!snap.includes('dialog "장소 저장"')) {
    if (!snap.includes("#bookmark]") && snap.includes('iframe "Naver Place Search"')) {
      const picked = await pickSearchResult(snap, regionHint);
      if (picked) {
        await page.click(`@${picked.ref}`);
        await sleep(1400);
        snap = await waitForSearchLoaded(5000);
      }
    }
    const bm = snap.match(/button \[ref=(\d+),[^\]]*#bookmark\]/);
    if (!bm) {
      console.log("NO_BOOKMARK_BTN");
      return false;
    }
    await page.click(`@${bm[1]}`);
    snap = await waitForDialog(4500, "full_page");
  } else {
    snap = await page.snapshot({ scope: "full_page" });
  }

  if (!snap.includes('dialog "장소 저장"')) {
    console.log("NO_SAVE_DIALOG");
    return false;
  }

  const findFolder = (s) => {
    const diagStart = s.indexOf('dialog "장소 저장"');
    if (diagStart < 0) return null;
    const lines = s.slice(diagStart).split("\n");
    const escaped = folderName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const re = new RegExp(`checkbox "${escaped}" \\[ref=(\\d+)`);
    for (let i = 0; i < lines.length; i++) {
      const m = lines[i].match(re);
      if (m) {
        const nextChunk = lines.slice(i, i + 6).join("\n");
        const checked = lines[i].includes("checked") || nextChunk.includes('name="별명"');
        return { ref: m[1], checked };
      }
    }
    return null;
  };

  let folder = findFolder(snap);
  if (!folder && allowCreate) {
    const created = await createFolderInDialog(folderName);
    if (created) {
      snap = await waitForDialog(3500, "full_page");
      folder = findFolder(snap);
    }
  }
  if (!folder) {
    console.log("FOLDER_NOT_FOUND:", folderName);
    return false;
  }

  if (!folder.checked) {
    await page.click(`@${folder.ref}`);
    await sleep(500);
    snap = await page.snapshot({ scope: "full_page" });
  }

  const diag2 = snap.slice(snap.indexOf('dialog "장소 저장"'));
  const saveMatch = diag2.match(/button \[ref=(\d+)[^\]]*\]\s*\n\s*text "저장"/);
  if (!saveMatch) {
    console.log("NO_SAVE_SUBMIT_BTN");
    return false;
  }
  try {
    await page.click(`@${saveMatch[1]}`);
    await sleep(900);
  } catch (e) {
    if (String(e.message).includes("disabled")) {
      const closeM = diag2.match(/button \[ref=(\d+)\]\s*\n\s*image "닫기"/);
      if (closeM) await page.click(`@${closeM[1]}`).catch(() => {});
      console.log("ALREADY_SAVED_IN_FOLDER:", folderName);
      return true;
    }
    throw e;
  }

  const verifySnap = await page.snapshot();
  const closed = !verifySnap.includes('dialog "장소 저장"');
  console.log("CLICKED_SAVE_REF:", saveMatch[1], "DIALOG_CLOSED:", closed);
  return closed;
}

async function plotRoute(stops, mode = "car", regionHint = "") {
  if (!Array.isArray(stops) || stops.length < 2) {
    throw new Error("stops must have at least 2 places");
  }
  if (stops.length > 7) {
    throw new Error(`MAX_7_STOPS_PER_ROUTE: got ${stops.length}. Split by day (max 7 per route).`);
  }
  if (!["car", "walk", "bike"].includes(mode)) {
    throw new Error(`Invalid mode "${mode}". Use car, walk, or bike (transit does not support waypoints).`);
  }

  await page.goto(`https://map.naver.com/p/directions/-/-/-/${mode}`);
  await page.waitForSelector("input.input_search", { timeout: 10000 });

  for (let i = 0; i < stops.length - 2; i++) {
    await page.click('loc=role:button[name="경유지"]');
    await sleep(250);
  }

  const picked = [];
  for (let i = 0; i < stops.length; i++) {
    const sel = `css=input.input_search >> nth=${i}`;
    await page.click(sel);
    await page.keyboard.press("ControlOrMeta+a");
    await page.keyboard.press("Backspace");
    await page.keyboard.paste(stops[i]);
    await sleep(350);
    await page.keyboard.press("Enter");
    await page.waitForSelector("loc=role:option >> nth=0", { timeout: 7000 });
    await sleep(400);

    // 검색 후보 최대 8개를 읽어 지역 힌트(regionHint)로 동명이인 지점 오선택 방지
    const options = await page.evaluate(() => {
      return [...document.querySelectorAll('[role="option"], [role="listbox"] > li')]
        .slice(0, 8)
        .map((el, idx) => ({
          idx,
          text: (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim().slice(0, 140),
        }));
    });

    let pickedIdx = 0;
    if (regionHint && options.length > 0) {
      const hit = options.find((o) => o.text.includes(regionHint));
      if (hit) pickedIdx = hit.idx;
    }
    const matchedText = options[pickedIdx]?.text || "";
    picked.push({ query: stops[i], idx: pickedIdx, matched: matchedText });
    console.log(`PICKED[${i}]: query="${stops[i]}" -> idx=${pickedIdx} matched="${matchedText}"`);

    const roleBtn = i === 0 ? "출발" : i === stops.length - 1 ? "도착" : null;
    if (roleBtn && pickedIdx === 0) {
      try {
        await page.click(`loc=role:button[name="${roleBtn}"] >> nth=0`, { timeout: 1800 });
      } catch {
        await page.click(`loc=role:option >> nth=${pickedIdx}`);
      }
    } else {
      await page.click(`loc=role:option >> nth=${pickedIdx}`);
    }
    await sleep(450);
  }

  await page.click('loc=role:button[name="길찾기"]');
  await sleep(2800);

  const summary = await page.evaluate(() => {
    const text = document.body.innerText || "";
    const lines = text.split("\n").map((s) => s.replace(/\s+/g, " ").trim()).filter(Boolean);
    const idx = lines.findIndex((l) => /최적|실시간 추천|추천|최단|큰길/.test(l));
    return idx >= 0 ? lines.slice(idx, idx + 8).join(" | ") : "";
  });
  const url = await page.url();
  console.log("ROUTE_SUMMARY:", summary);
  console.log("FINAL_URL:", url);
  console.log("ROUTE_RESULT_JSON:", JSON.stringify({ mode, regionHint, picked, summary, url }));
}

if (cmd.action === "search") {
  await page.goto(`https://map.naver.com/p/search/${encodeURIComponent(cmd.query)}`);
  await waitForSearchLoaded(7000);
  console.log("SEARCHED:", cmd.query, "TITLE:", await page.title(), "URL:", await page.url());
} else if (cmd.action === "save") {
  const folder = cmd.folder;
  if (!folder) throw new Error("folder is required for save");
  const queries = cmd.queries || ["__CURRENT__"];
  const regionHint = cmd.regionHint || "";
  const results = [];
  for (const q of queries) {
    if (q !== "__CURRENT__") {
      await page.goto(`https://map.naver.com/p/search/${encodeURIComponent(q)}`);
      await waitForSearchLoaded(7000);
    }
    const ok = await saveCurrentPlaceToFolder(folder, Boolean(cmd.createFolder), regionHint);
    const title = await page.title();
    results.push({ query: q, ok, title });
    console.log("ITEM:", q, "SAVED_VERIFIED:", ok, "TITLE:", title);
  }
  console.log("SAVED_RESULT_JSON:", JSON.stringify({ folder, regionHint, results }));
} else if (cmd.action === "route") {
  await plotRoute(cmd.stops, cmd.mode || "car", cmd.regionHint || "");
} else if (cmd.action === "folder") {
  await page.goto(cmd.url);
  await sleep(1500);
  console.log("OPENED_FOLDER:", await page.title(), "URL:", await page.url());
} else {
  throw new Error(`Unknown action: ${cmd.action}`);
}
