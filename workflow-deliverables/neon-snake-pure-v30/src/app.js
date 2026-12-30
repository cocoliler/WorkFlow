import {createGame,stepGame,togglePause,resetGame,GRID_SIZE} from "./core.js";
import {mountInput} from "./input.js";

const KEY_BEST="neon-snake-best",KEY_MUTE="neon-snake-mute";
const $=(id)=>document.getElementById(id);
const canvas=$("board");
const ctx=canvas?canvas.getContext("2d"):null;
const elScore=$("score"),elBest=$("best"),elLen=$("len"),elSpeed=$("speed"),elRecord=$("record"),elTip=$("tip"),elFinal=$("final-score"),elFinalInline=$("final-score-inline");
const ovStart=$("ov-start"),ovPause=$("ov-pause"),ovOver=$("ov-over");
const btnStart=$("btn-start"),btnResume=$("btn-resume"),btnRestart=$("btn-restart"),btnPause=$("btn-pause"),btnNew=$("btn-new"),btnMute=$("btn-mute");
const pad=$("pad");

function lsGet(k){try{return localStorage.getItem(k);}catch(e){return null;}}
function lsSet(k,v){try{localStorage.setItem(k,v);}catch(e){}}

let best=0,muted=false,newRecord=false,flash=0,acc=0,lastTs=0,running=false;
const game=createGame();
window.__neonSnake={game};

/* ---------- 音效（Web Audio 合成） ---------- */
let ac=null;
function unlockAudio(){if(muted)return;try{if(!ac){const C=window.AudioContext||window.webkitAudioContext;if(C)ac=new C();}if(ac&&ac.state==="suspended")ac.resume();}catch(e){ac=null;}}
function tone(freq,dur,type,gain,when){if(muted||!ac)return;try{const t=(when||0)+ac.currentTime;const o=ac.createOscillator(),g=ac.createGain();o.type=type||"square";o.frequency.setValueAtTime(freq,t);g.gain.setValueAtTime(0,t);g.gain.linearRampToValueAtTime(gain||0.12,t+0.01);g.gain.exponentialRampToValueAtTime(0.0008,t+dur);o.connect(g);g.connect(ac.destination);o.start(t);o.stop(t+dur+0.02);}catch(e){}}
const sfx={
  eat(){tone(660,0.09,"square",0.11,0);tone(990,0.11,"square",0.09,0.07);},
  pause(){tone(420,0.14,"triangle",0.1,0);},
  over(){tone(330,0.16,"sawtooth",0.1,0);tone(220,0.22,"sawtooth",0.09,0.14);tone(150,0.3,"sawtooth",0.08,0.3);},
  record(){tone(660,0.1,"square",0.1,0);tone(880,0.1,"square",0.1,0.1);tone(1180,0.22,"square",0.11,0.2);}
};

/* ---------- HUD / overlay ---------- */
function syncMute(){
  if(!btnMute)return;
  btnMute.setAttribute("aria-pressed",String(muted));
  btnMute.textContent=muted?"🔇 静音":"🔊 音效";
}
function showOverlay(node,on){
  if(!node)return;
  node.hidden=!on;
  node.classList.toggle("hidden",!on);
  node.style.display=on?"flex":"none";
}
function syncOverlay(){
  showOverlay(ovStart,game.status==="ready");
  showOverlay(ovPause,game.status==="paused");
  showOverlay(ovOver,game.status==="over");
  const s=String(game.score);
  if(elFinal)elFinal.textContent=s;
  if(elFinalInline)elFinalInline.textContent=s;
  if(elRecord){
    const show=game.status==="over"&&newRecord;
    elRecord.hidden=!show;
    elRecord.classList.toggle("hidden",!show);
    elRecord.textContent=show?"新纪录！":"";
  }
  if(elTip){
    elTip.textContent=game.status==="ready"?"按开始或方向键出发":game.status==="paused"?"已暂停 · 空格 / P 继续":game.status==="over"?"按 R 或重新开始再来一局":(newRecord?"新纪录！继续吃":"保持冷静，别撞墙");
  }
}
function syncHUD(){
  if(elScore)elScore.textContent=String(game.score);
  if(elBest)elBest.textContent=String(best);
  if(elLen)elLen.textContent=String(game.length);
  if(elSpeed)elSpeed.textContent=String(game.speedLevel);
}

/* ---------- 状态控制 ---------- */
function afterChange(){
  if(game.score>best){best=game.score;lsSet(KEY_BEST,String(best));}
  if(game.status!=="over"){newRecord=false;}
  syncHUD();syncOverlay();
}
function resetClock(){acc=0;lastTs=0;}
function startRun(){
  unlockAudio();
  if(game.status==="ready"){game.status="running";game.queue=[];newRecord=false;resetClock();}
  else if(game.status==="paused"){togglePause(game);resetClock();}
  else if(game.status==="over"){resetGame(game);game.status="running";game.queue=[];newRecord=false;resetClock();}
  afterChange();
}
function restartRun(){
  unlockAudio();
  resetGame(game);
  game.status="running";
  game.queue=[];
  newRecord=false;flash=0;resetClock();
  afterChange();
}
function pauseRun(){
  unlockAudio();
  if(game.status==="running"){togglePause(game);newRecord=false;resetClock();afterChange();}
}
function muteToggle(){
  muted=!muted;lsSet(KEY_MUTE,muted?"1":"0");syncMute();
  if(!muted)unlockAudio();
}

/* ---------- 输入回调 ---------- */
function onChange(){
  if(game.status==="ready"){startRun();return;}
  if(game.status==="paused"){return;}
  afterChange();
}
function onStatus(status,prev){
  if(status==="paused"){unlockAudio();sfx.pause();}
  if(status==="running"){resetClock();}
  if(status==="over"){
    const rec=game.score>best;
    if(rec){best=game.score;lsSet(KEY_BEST,String(best));}
    newRecord=rec;
    if(rec){sfx.record();}else{sfx.over();}
  }
  if(status!=="over"){newRecord=false;}
  afterChange();
}

/* ---------- 渲染 ---------- */
const BODY_GRAD=["#6ef2ff","#57d0ff","#7f8bff","#b06bff","#ff6ec7","#ff9f5a"];
function cellPx(){return canvas?canvas.width/GRID_SIZE:32;}
function draw(ts){
  if(!ctx||!canvas)return;
  const gs=GRID_SIZE,n=cellPx(),W=canvas.width,H=canvas.height;
  ctx.clearRect(0,0,W,H);
  ctx.fillStyle="#080b1f";
  ctx.fillRect(0,0,W,H);
  // 棋盘
  for(let y=0;y<gs;y++)for(let x=0;x<gs;x++){
    ctx.fillStyle=((x+y)%2===0)?"rgba(60,90,180,0.10)":"rgba(20,30,80,0.20)";
    ctx.fillRect(x*n,y*n,n,n);
  }
  ctx.strokeStyle="rgba(110,242,255,0.06)";
  ctx.lineWidth=1;
  for(let i=1;i<gs;i++){
    ctx.beginPath();ctx.moveTo(i*n,0);ctx.lineTo(i*n,H);ctx.stroke();
    ctx.beginPath();ctx.moveTo(0,i*n);ctx.lineTo(W,i*n);ctx.stroke();
  }
  // 食物脉动
  if(game.food){
    const t=Date.now()/1000;
    const r=n*0.4*(1+0.14*Math.sin(t*6));
    const fx=game.food.x*n+n/2,fy=game.food.y*n+n/2;
    ctx.save();
    ctx.shadowColor="#ff5fa2";ctx.shadowBlur=24;
    const rg=ctx.createRadialGradient(fx,fy,1,fx,fy,r);
    rg.addColorStop(0,"#fff2fa");rg.addColorStop(0.5,"#ff7ec7");rg.addColorStop(1,"#ff2f86");
    ctx.fillStyle=rg;
    ctx.beginPath();ctx.arc(fx,fy,r,0,Math.PI*2);ctx.fill();
    ctx.restore();
  }
  // 蛇
  const snake=game.snake||[];
  for(let i=snake.length-1;i>=0;i--){
    const s=snake[i];
    const px=s.x*n+n/2,py=s.y*n+n/2;
    const isHead=i===0;
    const pad=isHead?n*0.06:n*0.12;
    const col=BODY_GRAD[i%BODY_GRAD.length];
    ctx.save();
    if(isHead){ctx.shadowColor="#8bfaff";ctx.shadowBlur=26;}
    else{ctx.shadowColor=col;ctx.shadowBlur=10;}
    ctx.fillStyle=isHead?"#c9fbff":col;
    const rr=n*0.26;
    roundRect(ctx,s.x*n+pad,s.y*n+pad,n-pad*2,n-pad*2,isHead?rr:rr*0.8);
    ctx.fill();
    // 高光
    ctx.shadowBlur=0;
    ctx.fillStyle="rgba(255,255,255,0.28)";
    roundRect(ctx,s.x*n+pad+n*0.12,s.y*n+pad+n*0.12,n*0.28,n*0.28,n*0.1);
    ctx.fill();
    if(isHead){
      // 眼睛
      ctx.fillStyle="#04121a";
      const ex=n*0.22,ey=n*0.24,er=Math.max(1.6,n*0.07);
      const d=game.direction;
      const dx=d==="left"?-1:d==="right"?1:0, dy=d==="up"?-1:d==="down"?1:0;
      const bxp=px+dx*n*0.16,byp=py+dy*n*0.16;
      let e1x=bxp-dy*ex*0.6,e1y=byp-dx*ex*0.6;
      let e2x=bxp+dy*ex*0.6,e2y=byp+dx*ex*0.6;
      if(dx===0){e1x=bxp-ex*0.7;e2x=bxp+ex*0.7;}
      else{e1y=byp-ex*0.7;e2y=byp+ex*0.7;}
      ctx.beginPath();ctx.arc(e1x,e1y,er,0,Math.PI*2);ctx.fill();
      ctx.beginPath();ctx.arc(e2x,e2y,er,0,Math.PI*2);ctx.fill();
    }
    ctx.restore();
  }
  // 扫描线
  const sy=(ts*0.06)%H;
  const lg=ctx.createLinearGradient(0,sy-60,0,sy+60);
  lg.addColorStop(0,"rgba(110,242,255,0)");lg.addColorStop(0.5,"rgba(110,242,255,0.10)");lg.addColorStop(1,"rgba(110,242,255,0)");
  ctx.fillStyle=lg;ctx.fillRect(0,sy-60,W,120);
  // 进食闪光
  if(flash>0){
    ctx.fillStyle="rgba(255,126,199,"+(0.28*flash).toFixed(3)+")";
    ctx.fillRect(0,0,W,H);
  }
}
function roundRect(c,x,y,w,h,r){
  r=Math.min(r,w/2,h/2);
  c.beginPath();
  c.moveTo(x+r,y);
  c.arcTo(x+w,y,x+w,y+h,r);
  c.arcTo(x+w,y+h,x,y+h,r);
  c.arcTo(x,y+h,x,y,r);
  c.arcTo(x,y,x+w,y,r);
  c.closePath();
}

/* ---------- 主循环（毫秒） ---------- */
function frame(ts){
  if(!lastTs)lastTs=ts;
  let dt=ts-lastTs;
  lastTs=ts;
  if(dt<0)dt=0;
  if(dt>400)dt=400; // 限幅避免隧道
  if(flash>0)flash=Math.max(0,flash-dt/260);
  if(game.status==="running"){
    acc+=dt;
    let guard=0;
    while(acc>=game.intervalMs&&guard<5){
      const step=game.intervalMs;
      acc-=step;
      guard++;
      const prevScore=game.score;
      const prevStatus="running";
      stepGame(game,step);
      if(game.score>prevScore){sfx.eat();flash=1;}
      if(game.status==="over"&&prevStatus==="running"){
        onStatus("over",prevStatus);
        break;
      }
    }
  }else{
    acc=0;
  }
  draw(ts);
  requestAnimationFrame(frame);
}

/* ---------- 初始化 ---------- */
function init(){
  // 恢复持久化
  const bRaw=lsGet(KEY_BEST);
  const bNum=bRaw?parseInt(bRaw,10):0;
  best=(isFinite(bNum)&&bNum>0)?bNum:0;
  muted=lsGet(KEY_MUTE)==="1";
  syncMute();

  // 按钮
  if(btnStart)btnStart.addEventListener("click",()=>{startRun();});
  if(btnResume)btnResume.addEventListener("click",()=>{if(game.status==="paused"){togglePause(game);resetClock();afterChange();}});
  if(btnPause)btnPause.addEventListener("click",()=>{pauseRun();});
  if(btnRestart)btnRestart.addEventListener("click",()=>{restartRun();});
  if(btnNew)btnNew.addEventListener("click",()=>{restartRun();});
  if(btnMute)btnMute.addEventListener("click",()=>{muteToggle();});

  // 输入：方向/暂停/重开/滑动/触控全部由 input.js 处理
  try{
    mountInput(game,{
      target:window,
      root:$("board-area")||(canvas&&canvas.parentElement)||document.body,
      touchRoot:pad,
      onChange:onChange,
      onStatus:onStatus
    });
  }catch(e){/* 输入模块容错 */}

  // 触摸键 ready 自动开局：仅额外绑定一个只调用 startRun 的 click（不重复入队转向）
  if(pad){
    pad.querySelectorAll("[data-dir]").forEach((btn)=>{
      btn.addEventListener("click",()=>{if(game.status==="ready")startRun();});
    });
  }

  afterChange();
  requestAnimationFrame(frame);
}

if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",init);
else init();
