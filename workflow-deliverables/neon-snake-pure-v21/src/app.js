import {createGame, stepGame, togglePause, resetGame, GRID_SIZE} from "./core.js";
import {mountInput} from "./input.js";

const K_BEST="neon-snake-best", K_MUTE="neon-snake-mute";
const store={
  get(k,d){try{const v=localStorage.getItem(k);return v===null?d:v;}catch(e){return d;}},
  set(k,v){try{localStorage.setItem(k,v);}catch(e){}}
};

const canvas=document.getElementById("board");
const ctx=canvas.getContext("2d");
const $=id=>document.getElementById(id);
const elScore=$("score"),elBest=$("best"),elLen=$("len"),elSpeed=$("speed");
const elRecord=$("record"),elTip=$("tip"),elFinal=$("final-score");
const ovStart=$("ov-start"),ovPause=$("ov-pause"),ovOver=$("ov-over");
const btnStart=$("btn-start"),btnResume=$("btn-resume"),btnRestart=$("btn-restart");
const btnPause=$("btn-pause"),btnNew=$("btn-new"),btnMute=$("btn-mute");
const pad=$("pad");

const game=createGame();
window.__neonSnake={game};

let muted=store.get(K_MUTE,"0")==="1";
let best=Number(store.get(K_BEST,"0"))||0;
let acc=0,last=0,newRecord=false,flash=0;
let ac=null;

function audio(){if(muted)return null;try{if(!ac){const C=window.AudioContext||window.webkitAudioContext;if(!C)return null;ac=new C();}if(ac.state==="suspended")ac.resume();return ac;}catch(e){return null;}}
function tone(f1,f2,dur,type,vol){const a=audio();if(!a)return;try{const o=a.createOscillator(),g=a.createGain(),t=a.currentTime;o.type=type||"square";o.frequency.setValueAtTime(f1,t);if(f2)o.frequency.exponentialRampToValueAtTime(Math.max(1,f2),t+dur);g.gain.setValueAtTime(vol||0.08,t);g.gain.exponentialRampToValueAtTime(0.0001,t+dur);o.connect(g);g.connect(a.destination);o.start(t);o.stop(t+dur+0.02);}catch(e){}}
const sfx={
  eat(){tone(620,940,0.09,"square",0.07);},
  pause(){tone(440,260,0.12,"triangle",0.06);},
  over(){tone(420,90,0.4,"sawtooth",0.09);},
  record(){tone(660,1320,0.22,"triangle",0.07);}
};

function setMuteLabel(){if(btnMute){btnMute.textContent=muted?"🔇 音效：关":"🔊 音效：开";btnMute.setAttribute("aria-pressed",muted?"true":"false");}}
function toggleMute(){muted=!muted;store.set(K_MUTE,muted?"1":"0");setMuteLabel();if(!muted)audio();}

function syncHud(){
  if(elScore)elScore.textContent=String(game.score);
  if(elLen)elLen.textContent=String(game.length);
  if(elSpeed)elSpeed.textContent=String(game.speedLevel);
  if(elBest)elBest.textContent=String(best);
}

function syncOverlay(){
  const s=game.status;
  show(ovStart,s==="ready");
  show(ovPause,s==="paused");
  show(ovOver,s==="over");
  if(elRecord)show(elRecord,s==="over"&&newRecord);
  if(elTip)elTip.textContent=s==="running"?"方向键 / WASD / 滑动 控制 · 空格 暂停":"按空格或 P 暂停 · R 重开";
  if(elFinal&&s==="over")elFinal.textContent=String(game.score);
  document.body.setAttribute("data-status",s);
}
function show(el,on){if(!el)return;if(on){el.hidden=false;el.style.display="";el.classList.add("is-open");}else{el.hidden=true;el.style.display="none";el.classList.remove("is-open");}}

function startRun(){
  if(game.status==="ready"){
    game.queue=[];game.status="running";acc=0;last=0;
  }else if(game.status==="paused"){
    togglePause(game);
  }else if(game.status==="over"){
    resetGame(game);game.queue=[];game.status="running";acc=0;last=0;newRecord=false;
  }else{return;}
  audio();afterChange();
}
function restartRun(){resetGame(game);game.queue=[];game.status="running";acc=0;last=0;newRecord=false;audio();afterChange();}
function onPause(){if(game.status!=="running"&&game.status!=="paused")return;togglePause(game);sfx.pause();afterChange();}

function afterChange(){
  syncHud();syncOverlay();draw(performance.now());
}

function onStatus(status,prev){
  if(status==="over"){
    if(game.score>best){best=game.score;store.set(K_BEST,String(best));newRecord=true;sfx.record();}
    else newRecord=false;
    sfx.over();
  }
  if(status==="paused")sfx.pause();
  if(status==="running")acc=0;
  afterChange();
}
function onChange(info){
  if(info&&info.eaten){sfx.eat();flash=1;}
  afterChange();
}

const input=mountInput(game,{
  target:window,
  root:document.getElementById("board-area")||canvas.parentElement,
  touchRoot:pad,
  onChange:onChange,
  onStatus:onStatus
});

if(btnStart)btnStart.addEventListener("click",startRun);
if(btnResume)btnResume.addEventListener("click",()=>{if(game.status==="paused"){togglePause(game);sfx.pause();afterChange();}});
if(btnPause)btnPause.addEventListener("click",onPause);
if(btnRestart)btnRestart.addEventListener("click",restartRun);
if(btnNew)btnNew.addEventListener("click",restartRun);
if(btnMute)btnMute.addEventListener("click",toggleMute);
if(pad){
  const keys=pad.querySelectorAll("[data-dir]");
  for(const k of keys){
    k.addEventListener("click",()=>{if(game.status==="ready")startRun();});
  }
}

function loop(ts){
  if(!last)last=ts;
  const dt=Math.min(120,ts-last);last=ts;
  if(!document.hidden&&game.status==="running"){
    acc+=dt;
    const step=game.intervalMs||160;
    let guard=0;
    while(acc>=step&&game.status==="running"&&guard<4){
      acc-=step;guard++;
      const r=stepGame(game);
      if(r&&r.eaten){sfx.eat();flash=1;}
      if(game.status==="over"){onStatus("over","running");break;}
      syncHud();
    }
  }
  draw(ts);
  requestAnimationFrame(loop);
}

function draw(ts){
  if(!ctx)return;
  const W=canvas.width,H=canvas.height;
  const cell=W/GRID_SIZE;
  ctx.clearRect(0,0,W,H);
  const g=ctx.createLinearGradient(0,0,W,H);
  g.addColorStop(0,"#050b14");g.addColorStop(1,"#0a1226");
  ctx.fillStyle=g;ctx.fillRect(0,0,W,H);
  ctx.strokeStyle="rgba(80,200,255,0.08)";ctx.lineWidth=1;
  ctx.beginPath();
  for(let i=0;i<=GRID_SIZE;i++){const p=i*cell;ctx.moveTo(p+0.5,0);ctx.lineTo(p+0.5,H);ctx.moveTo(0,p+0.5);ctx.lineTo(W,p+0.5);}
  ctx.stroke();
  if(flash>0){ctx.fillStyle="rgba(120,255,220,"+(flash*0.12)+")";ctx.fillRect(0,0,W,H);}
  if(game.food&&game.food.x!=null){
    const fx=game.food.x*cell+cell/2,fy=game.food.y*cell+cell/2;
    const pulse=0.5+0.5*Math.sin(ts/220);
    const rad=cell*0.32+pulse*cell*0.08;
    const fg=ctx.createRadialGradient(fx,fy,0,fx,fy,rad*2.4);
    fg.addColorStop(0,"#ffffff");fg.addColorStop(0.35,"#ffe66d");fg.addColorStop(0.7,"rgba(255,90,180,0.7)");fg.addColorStop(1,"rgba(255,90,180,0)");
    ctx.fillStyle=fg;ctx.beginPath();ctx.arc(fx,fy,rad*2.4,0,Math.PI*2);ctx.fill();
  }
  const snake=game.snake||[],n=snake.length;
  for(let i=0;i<n;i++){
    const s=snake[i],x=s.x*cell,y=s.y*cell;
    const t=n>1?i/(n-1):0;
    const r=Math.round(60+t*0),gg=Math.round(240-t*120),b=Math.round(200+t*40);
    const head=i===0;
    ctx.shadowBlur=head?22:10;
    ctx.shadowColor=head?"rgba(120,255,220,0.9)":"rgba(60,220,255,0.5)";
    ctx.fillStyle=head?"#c8fff4":"rgb("+(r+40)+","+gg+","+b+")";
    const pad2=cell*0.08;
    roundRect(x+pad2,y+pad2,cell-pad2*2,cell-pad2*2,cell*0.28);ctx.fill();
    ctx.shadowBlur=0;
  }
  if(snake[0]){
    const h=snake[0],d=game.direction||"right";
    const hx=h.x*cell+cell/2,hy=h.y*cell+cell/2;
    const ox=d==="left"?-cell*0.16:d==="right"?cell*0.16:0;
    const oy=d==="up"?-cell*0.16:d==="down"?cell*0.16:0;
    ctx.fillStyle="#03121a";
    ctx.beginPath();ctx.arc(hx+ox-oy*0.6,hy+oy+ox*0.6,cell*0.09,0,Math.PI*2);ctx.arc(hx+ox+oy*0.6,hy+oy-ox*0.6,cell*0.09,0,Math.PI*2);ctx.fill();
  }
  ctx.save();
  ctx.globalAlpha=0.06;ctx.fillStyle="#9fe8ff";
  const off=(ts/16)%4;
  for(let y=off;y<H;y+=4){ctx.fillRect(0,y,W,1);}
  ctx.restore();
  if(game.status==="paused"){ctx.fillStyle="rgba(4,10,20,0.45)";ctx.fillRect(0,0,W,H);}
}
function roundRect(x,y,w,h,r){ctx.beginPath();ctx.moveTo(x+r,y);ctx.lineTo(x+w-r,y);ctx.quadraticCurveTo(x+w,y,x+w,y+r);ctx.lineTo(x+w,y+h-r);ctx.quadraticCurveTo(x+w,y+h,x+w-r,y+h);ctx.lineTo(x+r,y+h);ctx.quadraticCurveTo(x,y+h,x,y+h-r);ctx.lineTo(x,y+r);ctx.quadraticCurveTo(x,y,x+r,y);ctx.closePath();}

window.addEventListener("pointerdown",()=>{audio();},{once:false});
window.addEventListener("keydown",()=>{audio();},{once:false});

game.status="ready";
setMuteLabel();syncHud();syncOverlay();draw(0);
requestAnimationFrame(loop);
