import {createGame, stepGame, togglePause, resetGame, GRID_SIZE} from "./core.js";
import {mountInput} from "./input.js";

const CFG={grid:GRID_SIZE,cell:640/GRID_SIZE,keys:{best:"neon-snake-best",mute:"neon-snake-mute"}};
const canvas=document.getElementById("board");
const ctx=canvas?canvas.getContext("2d"):null;
const el=id=>document.getElementById(id);
const hud={score:el("score"),best:el("best"),len:el("len"),speed:el("speed")};
const btnStart=el("btn-start"),btnResume=el("btn-resume"),btnPause=el("btn-pause"),btnRestart=el("btn-restart"),btnNew=el("btn-new"),btnMute=el("btn-mute");
const ovStart=el("ov-start"),ovPause=el("ov-pause"),ovOver=el("ov-over");
const ovs=[ovStart,ovPause,ovOver];
const finalScore=el("final-score"),finalInline=el("final-score-inline"),recordEl=el("record"),tipEl=el("tip");
const pad=el("pad");
const boardArea=el("board-area")||(canvas&&canvas.parentElement);

const store={
  get(k){try{return window.localStorage.getItem(k);}catch(e){return null;}},
  set(k,v){try{window.localStorage.setItem(k,String(v));}catch(e){}}
};
function readBest(){const n=parseInt(store.get(CFG.keys.best),10);return isFinite(n)&&n>0?n:0;}

const game=createGame();
if(game&&"best" in game){game.best=readBest();}
let best=readBest(), muted=store.get(CFG.keys.mute)==="1", newRecord=false;
let flash=0, tAcc=0, lastTs=0, rafId=0, overNotified=false;

const sfx={ctx:null,init(){if(this.ctx)return;try{const AC=window.AudioContext||window.webkitAudioContext;if(AC)this.ctx=new AC();}catch(e){this.ctx=null;}},
  tone(f,dur,type,g,to){if(muted||!this.ctx)return;try{const c=this.ctx,o=c.createOscillator(),gn=c.createGain();o.type=type||"square";o.frequency.value=f;if(to)o.frequency.exponentialRampToValueAtTime(to,c.currentTime+dur);gn.gain.value=g||0.06;gn.gain.exponentialRampToValueAtTime(0.0001,c.currentTime+dur);o.connect(gn);gn.connect(c.destination);o.start();o.stop(c.currentTime+dur);}catch(e){}},
  eat(){this.tone(660,0.08,"square",0.07,990);},
  pause(){this.tone(300,0.12,"sine",0.05,220);},
  over(){this.tone(200,0.3,"sawtooth",0.07,60);},
  record(){this.tone(880,0.1,"square",0.06,1320);setTimeout(()=>this.tone(1320,0.14,"square",0.06,1760),110);}
};
function unlock(){sfx.init();if(sfx.ctx&&sfx.ctx.resume){try{sfx.ctx.resume();}catch(e){}}}

function syncMute(){
  muted=!!muted;store.set(CFG.keys.mute,muted?"1":"0");
  if(btnMute){btnMute.setAttribute("aria-pressed",String(muted));btnMute.textContent=muted?"🔇 音效关":"🔊 音效开";}
}
function showOverlay(node,on){
  if(!node)return;
  node.hidden=!on;node.classList.toggle("hidden",!on);
  node.style.display=on?"flex":"none";
}
function syncOverlay(){
  const s=game.status;
  showOverlay(ovStart,s==="ready");
  showOverlay(ovPause,s==="paused");
  showOverlay(ovOver,s==="over");
  const fs=String(game.score||0);
  if(finalScore)finalScore.textContent=fs;
  if(finalInline)finalInline.textContent=fs;
  if(recordEl){
    recordEl.hidden=!(s==="over"&&newRecord);
    recordEl.classList.toggle("hidden",!(s==="over"&&newRecord));
    recordEl.textContent="新纪录！";
  }
  if(tipEl)tipEl.textContent=s==="over"?"撞到了！按 R 或重新开始":s==="paused"?"已暂停 · 空格/P 继续":"方向键 / WASD / 滑动 / 触控键";
  document.body.classList.toggle("is-paused",s==="paused");
}
function syncHud(){
  best=Math.max(best,game.score||0);
  if(hud.score)hud.score.textContent=String(game.score);
  if(hud.best)hud.best.textContent=String(best);
  if(hud.len)hud.len.textContent=String(game.length);
  if(hud.speed)hud.speed.textContent=String(game.speedLevel);
  syncOverlay();
}
function onChange(){unlock();syncHud();}
function onStatus(kind,prev){
  if(kind==="over"||game.status==="over"){
    if(overNotified)return;overNotified=true;
    newRecord=game.score>best;
    if(newRecord){best=game.score;store.set(CFG.keys.best,best);}
    game.best=best;sfx.over();if(newRecord)setTimeout(()=>sfx.record(),160);
  }else if(game.status==="paused"){sfx.pause();}
  else if(game.status==="running"){if(prev==="paused")sfx.pause();}
  syncHud();
}
function resetTiming(){tAcc=0;lastTs=0;overNotified=false;}
function startRun(){
  unlock();
  if(game.status==="paused"){togglePause(game);}
  else if(game.status==="over"){resetGame(game);resetTiming();game.status="running";}
  else if(game.status!=="running"){game.status="running";game.queue=[];newRecord=false;resetTiming();}
  game.queue=game.queue||[];resetTiming();syncHud();
}
function restartRun(){
  unlock();resetGame(game);resetTiming();game.status="running";game.queue=[];newRecord=false;
  if("score" in game)game.score=0;if("length" in game)game.length=game.snake?game.snake.length:1;
  syncHud();
}
function pauseRun(){
  if(game.status==="running"){togglePause(game);syncHud();}
  else if(game.status==="paused"){togglePause(game);syncHud();}
}
function resumeRun(){unlock();if(game.status==="paused"){togglePause(game);syncHud();}}

if(btnStart)btnStart.addEventListener("click",startRun);
if(btnResume)btnResume.addEventListener("click",resumeRun);
if(btnPause)btnPause.addEventListener("click",pauseRun);
if(btnRestart)btnRestart.addEventListener("click",restartRun);
if(btnNew)btnNew.addEventListener("click",restartRun);
if(btnMute)btnMute.addEventListener("click",()=>{unlock();muted=!muted;syncMute();});
if(pad){pad.addEventListener("click",e=>{const b=e.target&&e.target.closest?e.target.closest("[data-dir]"):null;if(b&&game.status==="ready")startRun();});}
window.addEventListener("keydown",e=>{if(e.key==="r"||e.key==="R"){unlock();}if(e.key===" "){unlock();}});

mountInput(game,{target:window,root:boardArea,touchRoot:pad,onChange,onStatus});

function draw(t){
  if(!ctx)return;
  const W=canvas.width,H=canvas.height,c=CFG.cell,n=CFG.grid;
  const pulse=0.5+0.5*Math.sin(t/260);
  ctx.clearRect(0,0,W,H);
  const g=ctx.createLinearGradient(0,0,W,H);g.addColorStop(0,"#05080f");g.addColorStop(1,"#0b1024");ctx.fillStyle=g;ctx.fillRect(0,0,W,H);
  ctx.strokeStyle="rgba(90,200,255,0.08)";ctx.lineWidth=1;
  for(let i=0;i<=n;i++){ctx.beginPath();ctx.moveTo(i*c+0.5,0);ctx.lineTo(i*c+0.5,H);ctx.stroke();ctx.beginPath();ctx.moveTo(0,i*c+0.5);ctx.lineTo(W,i*c+0.5);ctx.stroke();}
  const f=game.food;
  if(f){const cx=(f.x+0.5)*c,cy=(f.y+0.5)*c,r=c*(0.28+0.1*pulse);
    ctx.save();ctx.shadowColor="#ff2fd0";ctx.shadowBlur=18+10*pulse;ctx.fillStyle="#ff6ae6";ctx.beginPath();ctx.arc(cx,cy,r,0,Math.PI*2);ctx.fill();ctx.restore();}
  const snake=game.snake||[];
  for(let i=snake.length-1;i>=0;i--){const s=snake[i],x=s.x*c,y=s.y*c,pad2=2;
    if(i===0){ctx.save();ctx.shadowColor="#3dffb0";ctx.shadowBlur=20;const rg=ctx.createRadialGradient(x+c/2,y+c/2,2,x+c/2,y+c/2,c*0.8);rg.addColorStop(0,"#eafff6");rg.addColorStop(0.5,"#3dffb0");rg.addColorStop(1,"rgba(61,255,176,0.15)");ctx.fillStyle=rg;roundRect(ctx,x+pad2,y+pad2,c-pad2*2,c-pad2*2,6);ctx.fill();ctx.restore();}
    else{const k=i/Math.max(1,snake.length);ctx.fillStyle="hsl("+(165+60*k)+",95%,"+(62-22*k)+"%)";ctx.globalAlpha=0.95;roundRect(ctx,x+pad2,y+pad2,c-pad2*2,c-pad2*2,5);ctx.fill();ctx.globalAlpha=1;}}
  ctx.save();ctx.globalAlpha=0.16+0.22*flash;ctx.fillStyle="#8ff6ff";for(let y=0;y<H;y+=4){ctx.fillRect(0,y,W,1);}ctx.restore();
  if(flash>0){ctx.save();ctx.globalAlpha=flash*0.35;ctx.fillStyle="#fff";ctx.fillRect(0,0,W,H);ctx.restore();}
}
function roundRect(c,x,y,w,h,r){c.beginPath();c.moveTo(x+r,y);c.arcTo(x+w,y,x+w,y+h,r);c.arcTo(x+w,y+h,x,y+h,r);c.arcTo(x,y+h,x,y,r);c.arcTo(x,y,x+w,y,r);c.closePath();}

function frame(ts){
  rafId=requestAnimationFrame(frame);
  if(!lastTs)lastTs=ts;
  let dt=ts-lastTs;lastTs=ts;
  if(dt<0)dt=0;if(dt>200)dt=200;
  if(flash>0)flash=Math.max(0,flash-dt/320);
  if(game.status==="running"){
    tAcc+=dt;
    const step=game.intervalMs;
    let guard=0;
    while(tAcc>=step&&guard<4){
      tAcc-=step;guard++;
      const prevScore=game.score,prevStatus="running";
      stepGame(game,step);
      if(game.score>prevScore){sfx.eat();flash=1;}
      if(game.status==="over"){onStatus("over",prevStatus);break;}
    }
    if(tAcc>step*4)tAcc=0;
  }else{tAcc=0;}
  syncHudFast();draw(ts);
}
let hudDirty=true;
function syncHudFast(){if(hudDirty){hudDirty=false;}if(hud.score){const s=String(game.score);if(hud.score.textContent!==s)syncHud();}}

syncMute();syncHud();showOverlay(ovStart,true);
window.__neonSnake={game,get best(){return best;},get muted(){return muted;},startRun,restartRun};
rafId=requestAnimationFrame(frame);
