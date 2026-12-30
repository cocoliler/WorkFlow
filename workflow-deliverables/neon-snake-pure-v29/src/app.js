import {createGame,stepGame,togglePause,resetGame,GRID_SIZE} from "./core.js";
import {mountInput} from "./input.js";

const BEST_KEY="neon-snake-best",MUTE_KEY="neon-snake-mute";
const $=id=>document.getElementById(id);
const board=$("board"),ctx=board?board.getContext("2d"):null;
const root=$("board-area")||(board&&board.parentElement)||document.body;
const pad=$("pad"),ovStart=$("ov-start"),ovPause=$("ov-pause"),ovOver=$("ov-over");
const btnStart=$("btn-start"),btnResume=$("btn-resume"),btnPause=$("btn-pause"),btnRestart=$("btn-restart"),btnNew=$("btn-new"),btnMute=$("btn-mute");
const elScore=$("score"),elBest=$("best"),elLen=$("len"),elSpeed=$("speed"),elRecord=$("record"),elTip=$("tip"),elFinal=$("final-score"),elFinalIn=$("final-score-inline");

const store={get(k){try{return window.localStorage.getItem(k);}catch(e){return null;}},set(k,v){try{window.localStorage.setItem(k,v);}catch(e){}}};
function loadBest(){const n=parseInt(store.get(BEST_KEY)||"0",10);return Number.isFinite(n)&&n>0?n:0;}

const game=createGame();
let best=loadBest(),muted=store.get(MUTE_KEY)==="1",newRecord=false;
let flash=0,prevScore=0,lastTs=0,acc=0,endHandled=false;
window.__neonSnake={game};

const sfx=(()=>{let ac=null;function ctxA(){if(muted||typeof window.AudioContext==="undefined"&&typeof window.webkitAudioContext==="undefined")return null;try{ac=ac||new (window.AudioContext||window.webkitAudioContext)();if(ac.state==="suspended")ac.resume();return ac;}catch(e){return null;}}
function tone(f,dur,type,vol,when,slide){const a=ctxA();if(!a)return;try{const t=a.currentTime+(when||0),o=a.createOscillator(),g=a.createGain();o.type=type||"sine";o.frequency.setValueAtTime(f,t);if(slide)o.frequency.exponentialRampToValueAtTime(slide,t+dur);g.gain.setValueAtTime(0,t);g.gain.linearRampToValueAtTime(vol||0.15,t+0.01);g.gain.exponentialRampToValueAtTime(0.0001,t+dur);o.connect(g);g.connect(a.destination);o.start(t);o.stop(t+dur+0.03);}catch(e){}}
return{eat(){tone(660,0.09,"triangle",0.18,0,1320);tone(990,0.08,"sine",0.12,0.05);},pause(){tone(300,0.12,"square",0.1);},over(){tone(240,0.32,"sawtooth",0.16,0,80);},record(){tone(520,0.1,"square",0.12,0);tone(780,0.1,"square",0.12,0.09);tone(1040,0.16,"square",0.12,0.18);},'tick'(){tone(440,0.03,"sine",0.04);}};})();

function showOverlay(n,on){if(!n)return;n.hidden=!on;n.classList.toggle("hidden",!on);}
function syncMute(){if(btnMute){btnMute.setAttribute("aria-pressed",String(muted));btnMute.textContent=muted?"音效：关":"音效：开";}}
function syncOverlay(){
  const s=game.status;
  showOverlay(ovStart,s==="ready");showOverlay(ovPause,s==="paused");showOverlay(ovOver,s==="over");
  if(elFinal)elFinal.textContent=String(game.score);
  if(elFinalIn)elFinalIn.textContent=String(game.score);
  if(elRecord){elRecord.hidden=!(s==="over"&&newRecord);elRecord.classList.toggle("hidden",!(s==="over"&&newRecord));if(s==="over"&&newRecord)elRecord.textContent="新纪录！";}
  if(elTip){elTip.textContent=s==="running"?"正在游戏":s==="paused"?"已暂停":s==="over"?"本局结束":"准备开始";}
}
function syncHUD(){if(elScore)elScore.textContent=String(game.score);if(elBest)elBest.textContent=String(best);if(elLen)elLen.textContent=String(game.length);if(elSpeed)elSpeed.textContent=game.speedLevel?String(game.speedLevel):"1";}

function startRun(){
  if(game.status==="ready"){game.status="running";game.queue=[];acc=0;prevScore=game.score;endHandled=false;}
  else if(game.status==="paused"){togglePause(game);}
  else if(game.status==="over"){resetGame(game);game.status="running";game.queue=[];acc=0;newRecord=false;prevScore=game.score;endHandled=false;}
  syncHUD();syncOverlay();
}
function restartRun(){resetGame(game);game.status="running";game.queue=[];acc=0;newRecord=false;prevScore=game.score;endHandled=false;syncHUD();syncOverlay();}
function onStatus(st,prev){
  if(st==="over"){
    if(endHandled)return;endHandled=true;
    const rec=game.score>best;
    if(rec){best=game.score;store.set(BEST_KEY,String(best));}
    newRecord=rec;
    if(rec)sfx.record();else sfx.over();
    syncHUD();syncOverlay();return;
  }
  if(st==="paused")sfx.pause();
  if(st==="running"&&prev==="paused")acc=0;
  syncHUD();syncOverlay();
}

function drawBoard(t){
  if(!ctx)return;const W=board.width,cs=W/GRID_SIZE;
  ctx.clearRect(0,0,W,W);
  ctx.fillStyle="#070b16";ctx.fillRect(0,0,W,W);
  for(let y=0;y<GRID_SIZE;y++)for(let x=0;x<GRID_SIZE;x++){if((x+y)%2===0){ctx.fillStyle="rgba(40,70,130,0.10)";ctx.fillRect(x*cs,y*cs,cs,cs);}}
  ctx.strokeStyle="rgba(90,130,220,0.10)";ctx.lineWidth=1;
  for(let i=0;i<=GRID_SIZE;i++){ctx.beginPath();ctx.moveTo(i*cs,0);ctx.lineTo(i*cs,W);ctx.stroke();ctx.beginPath();ctx.moveTo(0,i*cs);ctx.lineTo(W,i*cs);ctx.stroke();}
  // food pulse
  if(game.food){const p=0.5+0.5*Math.sin(t/220);const R=cs*0.36*(0.85+0.2*p);const fx=game.food.x*cs+cs/2,fy=game.food.y*cs+cs/2;ctx.save();ctx.shadowColor="#ff2e88";ctx.shadowBlur=18+10*p;ctx.fillStyle="#ff4fa0";ctx.beginPath();ctx.arc(fx,fy,R,0,Math.PI*2);ctx.fill();ctx.fillStyle="rgba(255,255,255,"+ (0.5+0.3*p)+")";ctx.beginPath();ctx.arc(fx-R*0.3,fy-R*0.3,R*0.28,0,Math.PI*2);ctx.fill();ctx.restore();}
  // snake
  const n=game.snake?game.snake.length:0;
  for(let i=n-1;i>=0;i--){const seg=game.snake[i];const h=i/n;const x=seg.x*cs,y=seg.y*cs;const pad2=cs*0.10;const r=Math.max(3,cs*0.22);
    const g=ctx.createLinearGradient(x,y,x+cs,y+cs);
    if(i===0){g.addColorStop(0,"#8ef7ff");g.addColorStop(1,"#22c9ff");}
    else{g.addColorStop(0,"hsl("+(178-h*70)+",90%,"+(62-h*20)+"%)");g.addColorStop(1,"hsl("+(200-h*60)+",85%,"+(46-h*16)+"%)");}
    ctx.save();ctx.shadowColor=i===0?"#3ef2ff":"#1fa6e0";ctx.shadowBlur=i===0?22:9;ctx.fillStyle=g;
    roundRect(x+pad2,y+pad2,cs-pad2*2,cs-pad2*2,r);ctx.fill();ctx.restore();
    if(i===0){ctx.save();ctx.fillStyle="#04121f";const d=game.direction||"right";const ex=d==="left"?-1:d==="right"?1:0,ey=d==="up"?-1:d==="down"?1:0;const cx=x+cs/2+ex*cs*0.14,cy=y+cs/2+ey*cs*0.14;const px=-ey,py=ex;ctx.beginPath();ctx.arc(cx+px*cs*0.16,cy+py*cs*0.16,cs*0.07,0,7);ctx.arc(cx-px*cs*0.16,cy-py*cs*0.16,cs*0.07,0,7);ctx.fill();ctx.restore();}
  }
  // scanline
  const s=(t/1600)%1*W*0.9;const sg=ctx.createLinearGradient(0,s-26,0,s+26);sg.addColorStop(0,"rgba(120,200,255,0)");sg.addColorStop(0.5,"rgba(120,200,255,0.10)");sg.addColorStop(1,"rgba(120,200,255,0)");ctx.fillStyle=sg;ctx.fillRect(0,s-26,W,52);
  // flash
  if(flash>0.001){ctx.save();ctx.globalAlpha=flash*0.5;ctx.fillStyle="#7dffd0";ctx.fillRect(0,0,W,W);ctx.restore();}
}
function roundRect(x,y,w,h,r){ctx.beginPath();ctx.moveTo(x+r,y);ctx.arcTo(x+w,y,x+w,y+h,r);ctx.arcTo(x+w,y+h,x,y+h,r);ctx.arcTo(x,y+h,x,y,r);ctx.arcTo(x,y,x+w,y,r);ctx.closePath();}

const reduce=window.matchMedia&&window.matchMedia("(prefers-reduced-motion: reduce)").matches;
function frame(ts){
  if(!lastTs)lastTs=ts;let dt=ts-lastTs;lastTs=ts;if(dt>250)dt=250;
  if(game.status==="running"){
    acc+=dt;const step=game.intervalMs;
    let guard=0;
    while(acc>=step&&game.status==="running"&&guard<4){acc-=step;guard++;const ps=game.score,st=game.status;stepGame(game,step);if(game.score>ps){sfx.eat();flash=1;}if(game.status!==st){onStatus(game.status,st);}}
  } else {acc=0;}
  if(flash>0)flash=Math.max(0,flash-dt/260);
  drawBoard(ts);
  requestAnimationFrame(frame);
}

function bind(){if(btnStart)btnStart.addEventListener("click",startRun);
  if(btnResume)btnResume.addEventListener("click",()=>{if(game.status==="paused"){togglePause(game);acc=0;syncHUD();syncOverlay();}});
  if(btnPause)btnPause.addEventListener("click",()=>{if(game.status==="running"||game.status==="paused"){togglePause(game);syncHUD();syncOverlay();}});
  if(btnRestart)btnRestart.addEventListener("click",restartRun);
  if(btnNew)btnNew.addEventListener("click",restartRun);
  if(btnMute)btnMute.addEventListener("click",()=>{muted=!muted;store.set(MUTE_KEY,muted?"1":"0");syncMute();});
  // touch pad: only auto-start when ready (no direction binding here; input.js handles direction)
  if(pad){pad.querySelectorAll("[data-dir]").forEach(b=>{b.addEventListener("click",()=>{if(game.status==="ready")startRun();});});}
}

function init(){
  syncMute();syncHUD();syncOverlay();bind();
  try{mountInput(game,{target:window,root:root,touchRoot:pad,onChange(){syncHUD();syncOverlay();},onStatus(st,prev){onStatus(st,prev);}});}catch(e){}
  window.addEventListener("pointerdown",()=>{try{sfx.tick();}catch(e){}},{once:true});
  requestAnimationFrame(frame);
}
if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",init);else init();
