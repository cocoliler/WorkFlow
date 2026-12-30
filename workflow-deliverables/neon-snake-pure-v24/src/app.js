import {createGame, stepGame, togglePause, resetGame, GRID_SIZE} from "./core.js";
import {mountInput} from "./input.js";

const BEST_KEY = "neon-snake-best";
const MUTE_KEY = "neon-snake-mute";
const $ = (id) => document.getElementById(id);

function loadNum(k, d){ try{ const v = localStorage.getItem(k); if(v===null||v==="") return d; const n = parseInt(v,10); return Number.isFinite(n)?n:d; }catch(e){ return d; } }
function loadMute(){ try{ const v = localStorage.getItem(MUTE_KEY); return v==="1"; }catch(e){ return false; } }
function saveNum(k, v){ try{ localStorage.setItem(k, String(v)); }catch(e){} }
function saveMute(m){ try{ localStorage.setItem(MUTE_KEY, m?"1":"0"); }catch(e){} }

const canvas = $("board");
const ctx = canvas.getContext("2d");
const boardArea = $("board-area") || canvas.parentElement;

document.documentElement.style.setProperty("--grid", GRID_SIZE);

let best = loadNum(BEST_KEY, 0);
let muted = loadMute();
let game = createGame();
let accumulator = 0;
let lastTs = 0;
let lastStatus = game.status;
let flash = 0;
let newRecord = false;

const el = {
  score: $("score"), best: $("best"), len: $("len"), speed: $("speed"),
  record: $("record"), tip: $("tip"), final: $("final-score"), finalInline: $("final-score-inline"),
  ovStart: $("ov-start"), ovPause: $("ov-pause"), ovOver: $("ov-over"),
  btnStart: $("btn-start"), btnResume: $("btn-resume"), btnRestart: $("btn-restart"),
  btnPause: $("btn-pause"), btnNew: $("btn-new"), btnMute: $("btn-mute"), pad: $("pad")
};

const AudioCtx = window.AudioContext || window.webkitAudioContext;
let audioCtx = null;
function ensureAudio(){ if(muted || !AudioCtx) return; if(!audioCtx){ try{ audioCtx = new AudioCtx(); }catch(e){ audioCtx = null; } } if(audioCtx && audioCtx.state === "suspended"){ try{ audioCtx.resume(); }catch(e){} } }
function tone(freq, dur, type, startGain){ if(muted || !audioCtx) return; try{ const t = audioCtx.currentTime; const osc = audioCtx.createOscillator(); const g = audioCtx.createGain(); osc.type = type||"square"; osc.frequency.setValueAtTime(freq, t); g.gain.setValueAtTime(startGain||0.12, t); g.gain.exponentialRampToValueAtTime(0.0001, t+dur); osc.connect(g); g.connect(audioCtx.destination); osc.start(t); osc.stop(t+dur+0.02); }catch(e){} }
function sndEat(){ ensureAudio(); tone(660,0.09,"square",0.14); setTimeout(()=>tone(880,0.1,"square",0.12),60); }
function sndPause(){ ensureAudio(); tone(330,0.1,"sine",0.1); }
function sndOver(){ ensureAudio(); tone(300,0.18,"sawtooth",0.13); setTimeout(()=>tone(200,0.22,"sawtooth",0.12),140); }
function sndRecord(){ ensureAudio(); tone(784,0.1,"triangle",0.14); setTimeout(()=>tone(1047,0.14,"triangle",0.13),100); }

function setText(node, v){ if(node && node.textContent !== v) node.textContent = v; }
function showOverlay(node, on){ if(!node) return; const cur = node.hidden === false && getComputedStyle(node).display !== "none"; if(on && node.hidden){ node.hidden = false; } else if(!on && !node.hidden){ node.hidden = true; } }

function setTip(){ if(!el.tip) return; if(game.status==="running") setText(el.tip, "方向键 / WASD 或滑动控制方向"); else if(game.status==="paused") setText(el.tip, "按 空格 或 P 继续"); else if(game.status==="over") setText(el.tip, "按 R 重新开始"); else setText(el.tip, "按 开始 或任意方向键开局"); }

function syncHud(){
  setText(el.score, String(game.score));
  setText(el.best, String(Math.max(best, game.score)));
  setText(el.len, String(game.length));
  setText(el.speed, String(game.speedLevel));
  if(el.final) setText(el.final, String(game.score));
  if(el.finalInline) setText(el.finalInline, String(game.score));
  if(el.btnMute) setText(el.btnMute, muted ? "音效: 关" : "音效: 开");
  setTip();
}

function syncOverlay(){
  showOverlay(el.ovStart, game.status === "ready");
  showOverlay(el.ovPause, game.status === "paused");
  showOverlay(el.ovOver, game.status === "over");
  if(el.record){
    if(game.status === "over" && newRecord){ el.record.hidden = false; setText(el.record, "新纪录！"); }
    else { el.record.hidden = true; }
  }
}

function afterStatus(prev){
  if(game.status === "paused" && prev !== "paused") sndPause();
  if(game.status !== "over") newRecord = false;
  syncHud(); syncOverlay();
}

function onChange(){ afterStatus(lastStatus); lastStatus = game.status; }
function onStatus(type, prevStatus){
  if(type === "over" && prevStatus === "running"){
    const rec = game.score > best;
    if(rec){ best = game.score; saveNum(BEST_KEY, best); }
    newRecord = rec;
    sndOver();
    if(rec) sndRecord();
  }
  afterStatus(prevStatus);
  lastStatus = game.status;
}

function startRun(){
  if(game.status === "paused"){ togglePause(game); }
  else if(game.status === "over"){ resetGame(game); game.status = "running"; game.queue = []; }
  else if(game.status === "ready"){ game.status = "running"; game.queue = []; game.score = 0; game.length = game.snake ? game.snake.length : 1; }
  accumulator = 0;
  lastStatus = game.status;
  ensureAudio();
  syncHud(); syncOverlay();
}
function restartRun(){
  resetGame(game);
  game.status = "running";
  game.queue = [];
  accumulator = 0; newRecord = false; lastStatus = game.status;
  ensureAudio();
  syncHud(); syncOverlay();
}

if(el.btnStart) el.btnStart.addEventListener("click", startRun);
if(el.btnResume) el.btnResume.addEventListener("click", () => { if(game.status === "paused") togglePause(game); afterStatus("paused"); });
if(el.btnPause) el.btnPause.addEventListener("click", () => { if(game.status === "running" || game.status === "paused"){ togglePause(game); afterStatus(game.status); } });
if(el.btnRestart) el.btnRestart.addEventListener("click", restartRun);
if(el.btnNew) el.btnNew.addEventListener("click", restartRun);
if(el.btnMute) el.btnMute.addEventListener("click", () => { muted = !muted; saveMute(muted); if(!muted) ensureAudio(); syncHud(); });
if(el.pad){
  el.pad.addEventListener("click", (e) => {
    const b = e.target.closest && e.target.closest("[data-dir]");
    if(b && game.status === "ready") startRun();
  });
}

mountInput(game, { target: window, root: boardArea, touchRoot: el.pad, onChange, onStatus });

function step(now){
  const dt = lastTs ? Math.min(now - lastTs, 250) : 0;
  lastTs = now;
  if(game.status === "running"){
    accumulator += dt;
    const stepMs = game.intervalMs || 160;
    let guard = 0;
    while(accumulator >= stepMs && guard < 4){
      accumulator -= stepMs; guard++;
      const prevStatus = game.status;
      const prevScore = game.score;
      stepGame(game, stepMs);
      if(game.score > prevScore){ flash = 1; sndEat(); syncHud(); }
      if(game.status === "over"){
        if(prevStatus === "running") onStatus("over", prevStatus);
        break;
      } else if(game.status !== prevStatus){ onChange(); }
    }
    if(guard >= 4) accumulator = 0;
  } else {
    accumulator = 0;
  }
  if(flash > 0) flash = Math.max(0, flash - dt / 260);
  syncHud();
  draw(now);
  requestAnimationFrame(step);
}

function roundRect(x,y,w,h,r){ ctx.beginPath(); ctx.moveTo(x+r,y); ctx.arcTo(x+w,y,x+w,y+h,r); ctx.arcTo(x+w,y+h,x,y+h,r); ctx.arcTo(x,y+h,x,y,r); ctx.arcTo(x,y,x+w,y,r); ctx.closePath(); }

function draw(now){
  const W = canvas.width, H = canvas.height;
  const cell = W / GRID_SIZE;
  ctx.clearRect(0,0,W,H);
  ctx.fillStyle = "#070b16"; ctx.fillRect(0,0,W,H);
  ctx.strokeStyle = "rgba(45,90,160,0.16)"; ctx.lineWidth = 1;
  for(let i=0;i<=GRID_SIZE;i++){ const p = Math.round(i*cell)+0.5; ctx.beginPath(); ctx.moveTo(p,0); ctx.lineTo(p,H); ctx.moveTo(0,p); ctx.lineTo(W,p); ctx.stroke(); }

  const t = now ? now/1000 : 0;
  const pulse = 0.55 + 0.45*Math.sin(t*5);
  if(game.food && game.food.x >= 0){
    const fx = game.food.x*cell + cell/2, fy = game.food.y*cell + cell/2, r = cell*0.36;
    ctx.save(); ctx.shadowColor = "#ff2fb0"; ctx.shadowBlur = 16 + 10*pulse;
    const grad = ctx.createRadialGradient(fx,fy,1,fx,fy,r);
    grad.addColorStop(0,"#fff"); grad.addColorStop(0.4,"#ff5fd0"); grad.addColorStop(1,"#c1147f");
    ctx.fillStyle = grad; ctx.beginPath(); ctx.arc(fx,fy,r*(0.8+0.25*pulse),0,Math.PI*2); ctx.fill();
    ctx.restore();
  }

  const snake = game.snake || [], n = snake.length;
  for(let i=n-1;i>=0;i--){
    const sx = snake[i].x*cell, sy = snake[i].y*cell;
    const m = cell*0.08, sz = cell - m*2;
    if(i === 0){
      ctx.save(); ctx.shadowColor = "#39f6ff"; ctx.shadowBlur = 22;
      const g = ctx.createLinearGradient(sx,sy,sx+cell,sy+cell);
      g.addColorStop(0,"#b9fbff"); g.addColorStop(1,"#22e6ff");
      ctx.fillStyle = g; roundRect(sx+m,sy+m,sz,sz,cell*0.28); ctx.fill();
      ctx.restore();
    } else {
      const k = n>1 ? i/(n-1) : 0;
      const r = Math.round(40 + k*80), gg = Math.round(230 - k*130), b = Math.round(255 - k*40);
      ctx.save(); ctx.shadowColor = "rgba(40,200,255,0.5)"; ctx.shadowBlur = 10;
      ctx.fillStyle = `rgb(${r},${gg},${b})`; roundRect(sx+m,sy+m,sz,sz,cell*0.24); ctx.fill();
      ctx.restore();
    }
  }

  if(flash > 0.01){
    ctx.save(); ctx.globalAlpha = flash*0.5; ctx.strokeStyle = "#9dfbff"; ctx.lineWidth = 6;
    ctx.strokeRect(0,0,W,H); ctx.restore();
  }

  ctx.save(); ctx.globalAlpha = 0.06; ctx.fillStyle = "#cfe9ff";
  const off = Math.floor((t*60) % 4);
  for(let y=off; y<H; y+=4){ ctx.fillRect(0,y,W,1); }
  ctx.restore();
}

syncHud();
syncOverlay();
window.__neonSnake = { game, getInput: undefined };
Object.defineProperty(window.__neonSnake, "input", { get: () => undefined });
requestAnimationFrame((ts) => { lastTs = ts; requestAnimationFrame(step); });
