import {queueDirection, togglePause, resetGame} from "./core.js";
export const SWIPE_MIN = 24;
export const SWIPE_RATIO = 1.5;
const KEY_DIRS = {ArrowUp:"up",ArrowDown:"down",ArrowLeft:"left",ArrowRight:"right",w:"up",s:"down",a:"left",d:"right",W:"up",S:"down",A:"left",D:"right"};
const DIRS = {up:1,down:1,left:1,right:1};
export function classifySwipe(dx,dy){const ax=Math.abs(dx),ay=Math.abs(dy);if(ax+ay<SWIPE_MIN)return null;if(Math.max(ax,ay)<SWIPE_RATIO*Math.min(ax,ay))return null;if(ax>=ay)return dx>0?"right":"left";return dy>0?"down":"up";}
export function createTickScheduler(getInterval){let timer=null,running=false;const read=typeof getInterval==="function"?getInterval:()=>getInterval;function clear(){if(timer!==null){clearTimeout(timer);timer=null;}}function arm(){clear();const ms=Number(read());timer=setTimeout(()=>{timer=null;if(running)arm();},Number.isFinite(ms)&&ms>0?ms:0);}return{start(){if(running)return;running=true;arm();},stop(){running=false;clear();},reset(){if(running)arm();},isRunning(){return running;}};}
export function mountInput(game,options={}){const target=options.target||(typeof window!=="undefined"?window:null);const root=options.root||null;const touchRoot=options.touchRoot||null;const onChange=typeof options.onChange==="function"?options.onChange:()=>{};const onStatus=typeof options.onStatus==="function"?options.onStatus:()=>{};if(!target||typeof target.addEventListener!=="function"){return{handleKey(){},handleTouchButton(){},pointerDown(){},pointerMove(){},pointerUp(){},destroy(){}};}
function submit(dir){if(!DIRS[dir])return null;if(typeof game.queueDirection==="function")game.queueDirection(dir);else queueDirection(game,dir);return dir;}
function handleKey(e){if(!e||e.repeat)return;const k=e.key;const d=KEY_DIRS[k];if(d){if(e.preventDefault)e.preventDefault();const n=game.queue?game.queue.length:-1;const r=submit(d);if(r&&game.queue&&game.queue.length!==n)onChange(d);return;}if(k===" "||k==="Spacebar"||k==="p"||k==="P"){if(e.preventDefault)e.preventDefault();const p=game.status;if(typeof game.togglePause==="function")game.togglePause();else togglePause(game);if(game.status!==p)onStatus(game.status);return;}if(k==="r"||k==="R"){if(e.preventDefault)e.preventDefault();const p=game.status;if(typeof game.resetGame==="function")game.resetGame();else resetGame(game);if(game.status!==p)onStatus(game.status);}}
function handleTouchButton(dir){const d=typeof dir==="string"?dir:(dir&&dir.currentTarget&&dir.currentTarget.dataset?dir.currentTarget.dataset.dir:null);const r=submit(d);if(r)onChange(r);return r;}
let activeId=null,startX=0,startY=0,fired=false,tracking=false;
function movePoint(id,x,y){if(!tracking||fired)return;if(id!==activeId)return;const dir=classifySwipe(x-startX,y-startY);if(!dir)return;fired=true;const r=submit(dir);if(r)onChange(r);}
function pointerDown(e){if(!e)return;activeId=e.pointerId===undefined?"mouse":e.pointerId;startX=e.clientX||0;startY=e.clientY||0;fired=false;tracking=true;const t=e.target;if(t&&typeof t.setPointerCapture==="function"&&e.pointerId!==undefined){try{t.setPointerCapture(e.pointerId);}catch(err){}}}
function pointerMove(e){if(!e)return;movePoint(e.pointerId===undefined?"mouse":e.pointerId,e.clientX||0,e.clientY||0);}
function pointerUp(e){if(!e)return;const id=e.pointerId===undefined?"mouse":e.pointerId;if(activeId!==null&&id!==activeId)return;tracking=false;fired=false;activeId=null;}
const cleanup=[];function on(node,type,fn,opts){if(!node||typeof node.addEventListener!=="function")return;node.addEventListener(type,fn,opts);cleanup.push(()=>node.removeEventListener(type,fn,opts));}
on(target,"keydown",handleKey);
if(root){on(root,"pointerdown",pointerDown);on(root,"pointermove",pointerMove);on(root,"pointerup",pointerUp);on(root,"pointercancel",pointerUp);}
if(touchRoot&&typeof touchRoot.querySelectorAll==="function"){const btns=touchRoot.querySelectorAll("[data-dir]");Array.prototype.forEach.call(btns,b=>on(b,"click",ev=>{if(ev&&ev.preventDefault)ev.preventDefault();handleTouchButton(b.dataset.dir);}));}
return{handleKey,handleTouchButton,pointerDown,pointerMove,pointerUp,destroy(){while(cleanup.length){try{cleanup.pop()();}catch(err){}}}};
}
