// 霓虹贪吃蛇输入层：键盘/WASD、触控按钮与 pointer 滑动统一进入方向意图接口
import{queueDirection,stepGame,togglePause,resetGame}from'./core.js';

export const SWIPE_MIN=24,SWIPE_RATIO=1.5;

// 位移至少 24px 且主轴 >= 1.5*次轴时取较大分量方向，否则返回 null
export function classifySwipe(dx,dy){
  const ax=Math.abs(Number(dx)||0),ay=Math.abs(Number(dy)||0);
  if(ax+ay<SWIPE_MIN)return null;
  if(Math.max(ax,ay)<SWIPE_RATIO*Math.min(ax,ay))return null;
  if(ax>ay)return dx>0?'right':'left';
  if(ay>ax)return dy>0?'down':'up';
  return null;
}

const KEY_DIR={ArrowUp:'up',ArrowRight:'right',ArrowDown:'down',ArrowLeft:'left',w:'up',W:'up',a:'left',A:'left',s:'down',S:'down',d:'right',D:'right'};
const PAUSE_KEYS=new Set([' ','Spacebar','p','P']);
const STEP_MS=16;

// 固定节拍调度器：每节拍至多一次推进；pause/over/reset 清空旧计时并重置累计
export function createTickScheduler({onTick,now=()=>Date.now(),setTimer=(fn,ms)=>setInterval(fn,ms),clearTimer=id=>clearInterval(id),frameMs=STEP_MS}={}){
  let acc=0,timerId=null,last=null,stopped=true;
  const reset=()=>{acc=0;last=now();};
  const halt=()=>{if(timerId!==null){clearTimer(timerId);timerId=null;}stopped=true;reset();};
  const fire=()=>{const t=now();if(last===null)last=t;acc+=Math.max(0,t-last);last=t;if(acc<frameMs)return null;acc=0;return typeof onTick==='function'?onTick():null;};
  const start=()=>{if(timerId!==null)return;reset();stopped=false;timerId=setTimer(fire,frameMs);};
  return{
    start,
    pause:halt,
    resume:start,
    stop:halt,
    tick:fire,
    // 供测试直接注入时间推进
    advance(ms){last=now();acc+=Math.max(0,Number(ms)||0);return acc;},
    get running(){return!stopped&&timerId!==null;},
    get pending(){return acc;},
    get frameMs(){return frameMs;}
  };
}

// 统一方向意图入口：键盘/触控/滑动共用，按事件到达顺序送入 core
export function createIntent(){let lastDir=null;return{dispatch(d){lastDir=typeof d==='string'?d:null;return this.onDirection(d);},get last(){return lastDir;},onDirection(){return{accepted:false,reason:'unbound'};}};}

function dirFromTouchBtn(el){
  const v=(el&&(el.dataset&&el.dataset.dir))||(el&&el.getAttribute&&el.getAttribute('data-dir'))||'';
  const d=String(v).toLowerCase();
  if(d==='up'||d==='down'||d==='left'||d==='right')return d;
  return KEY_DIR[d]||null;
}

export function mountInput(game,{target,root,touchRoot,onChange,onStatus}={}){
  const win=target&&target.addEventListener?target:(typeof window!=='undefined'?window:null);
  const doc=root&&root.addEventListener?root:(typeof document!=='undefined'?document:null);
  const scope=touchRoot&&touchRoot.addEventListener?touchRoot:doc;
  let swipe=null; // 同一手势只上报一次
  let swipeLock=false;

  const intent=d=>{
    if(!d)return{accepted:false,reason:'invalid'};
    const r=queueDirection(game,d);
    if(typeof onChange==='function')onChange(r,d);
    return r;
  };
  const setStatus=()=>{if(typeof onStatus==='function')onStatus(game.status);};

  const onKeyDown=e=>{
    if(!e)return;
    if(e.repeat)return; // 长按 repeat 忽略
    const k=e.key;
    if(PAUSE_KEYS.has(k)){
      if(e.preventDefault)e.preventDefault();
      if(game.status==='running'||game.status==='paused'){togglePause(game);setStatus();}
      else if(game.status==='ready'){game.status='running';setStatus();}
      return;
    }
    if(k==='r'||k==='R'){
      if(e.preventDefault)e.preventDefault();
      resetGame(game);setStatus();return;
    }
    const d=KEY_DIR[k];
    if(d){if(e.preventDefault)e.preventDefault();intent(d);}
  };

  const onTouchBtn=e=>{
    const d=dirFromTouchBtn(e&&e.currentTarget?e.currentTarget:(e&&e.target));
    if(!d)return;
    if(e&&e.preventDefault)e.preventDefault();
    intent(d);
  };

  const onPointerDown=e=>{if(!e)return;swipe={id:e.pointerId,x:e.clientX,y:e.clientY};swipeLock=false;};
  const onPointerMove=e=>{
    if(!swipe||e.pointerId!==undefined&&swipe.id!==e.pointerId)return;
    if(swipeLock)return;
    const dir=classifySwipe(e.clientX-swipe.x,e.clientY-swipe.y);
    if(!dir)return;
    swipeLock=true; // 同一手势只上报一次
    intent(dir);
  };
  const onPointerUp=()=>{swipe=null;swipeLock=false;};

  if(win)win.addEventListener('keydown',onKeyDown);
  if(scope){
    const btns=typeof scope.querySelectorAll==='function'?scope.querySelectorAll('[data-dir]'):[];
    for(const b of btns)b.addEventListener('click',onTouchBtn);
    scope.addEventListener('pointerdown',onPointerDown);
    scope.addEventListener('pointermove',onPointerMove);
    scope.addEventListener('pointerup',onPointerUp);
    scope.addEventListener('pointercancel',onPointerUp);
  }

  return{
    intent,
    handleKey:onKeyDown,
    handleTouchButton:onTouchBtn,
    pointerDown:onPointerDown,
    pointerMove:onPointerMove,
    pointerUp:onPointerUp,
    destroy(){
      if(win)win.removeEventListener('keydown',onKeyDown);
      if(scope){
        scope.removeEventListener('pointerdown',onPointerDown);
        scope.removeEventListener('pointermove',onPointerMove);
        scope.removeEventListener('pointerup',onPointerUp);
        scope.removeEventListener('pointercancel',onPointerUp);
      }
    }
  };
}

export default mountInput;
