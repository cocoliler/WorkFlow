export const GRID_SIZE=20, BASE_INTERVAL_MS=160, INTERVAL_STEP_MS=10, MIN_INTERVAL_MS=70, SCORE_PER_FOOD=10, MAX_DIRECTION_QUEUE=2;
const DIRS={up:{x:0,y:-1},down:{x:0,y:1},left:{x:-1,y:0},right:{x:1,y:0}};
const OPP={up:"down",down:"up",left:"right",right:"left"};
const isDir=(d)=>typeof d==="string" && Object.prototype.hasOwnProperty.call(DIRS,d);
const eq=(a,b)=>a.x===b.x && a.y===b.y;
function pickFood(game){
  const used=new Set(game.snake.map((s)=>s.x+","+s.y));
  const free=[];
  for(let y=0;y<GRID_SIZE;y++){for(let x=0;x<GRID_SIZE;x++){if(!used.has(x+","+y))free.push({x,y});}}
  if(!free.length)return null;
  const r=typeof game.random==="function"?game.random():Math.random();
  return free[Math.max(0,Math.min(free.length-1,Math.floor((r||0)*free.length)))];
}
export function createGame(random=Math.random){
  const game={gridSize:GRID_SIZE,snake:[{x:10,y:10},{x:9,y:10},{x:8,y:10}],direction:"right",queue:[],food:null,score:0,length:3,speedLevel:1,intervalMs:BASE_INTERVAL_MS,status:"ready",gameOver:false,random};
  game.food=pickFood(game);
  return game;
}
export function queueDirection(game,dir){
  if(!game || !isDir(dir))return "ignored";
  if(game.status!=="running")return "ignored";
  const q=game.queue;
  const ref=q.length? q[q.length-1] : game.direction;
  if(dir===ref)return "duplicate";
  if(dir===OPP[ref])return "reversal";
  if(q.length>=MAX_DIRECTION_QUEUE)return "queue-full";
  q.push(dir);
  return "queued";
}
export function stepGame(game,dt=Infinity){
  if(!game || game.status!=="running")return {moved:false,gameOver:game?game.status==="over":false};
  if(!(dt>=game.intervalMs))return {moved:false,gameOver:false};
  if(game.queue.length)game.direction=game.queue.shift();
  const d=DIRS[game.direction], head=game.snake[0];
  const next={x:head.x+d.x,y:head.y+d.y};
  if(next.x<0||next.y<0||next.x>=GRID_SIZE||next.y>=GRID_SIZE){game.status="over";game.queue=[];game.gameOver=true;return {moved:false,gameOver:true};}
  const growing=eq(next,game.food);
  const body=growing?game.snake:game.snake.slice(0,-1);
  for(const seg of body){if(eq(seg,next)){game.status="over";game.queue=[];game.gameOver=true;return {moved:false,gameOver:true};}}
  game.snake.unshift(next);
  if(growing){
    game.score+=SCORE_PER_FOOD;
    game.length=game.snake.length;
    game.speedLevel=game.speedLevel+1;
    game.intervalMs=Math.max(MIN_INTERVAL_MS,game.intervalMs-INTERVAL_STEP_MS);
    game.food=pickFood(game);
  }else game.snake.pop();
  return {moved:true,gameOver:false};
}
export function togglePause(game){
  if(!game || typeof game!=="object")return "ignored";
  if(game.status==="running"){game.status="paused";game.queue=[];return "paused";}
  if(game.status==="paused"){game.status="running";game.queue=[];return "running";}
  return game.status;
}
export function resetGame(game,random){
  const r=random||(game && typeof game.random==="function"?game.random:Math.random);
  const fresh=createGame(r);
  if(game && typeof game==="object"){
    for(const k in fresh){game[k]=fresh[k];}
    return game;
  }
  return fresh;
}
export function getSnapshot(game){
  return {gridSize:game.gridSize,snake:game.snake.map((s)=>({x:s.x,y:s.y})),direction:game.direction,queue:game.queue.slice(),food:game.food?{x:game.food.x,y:game.food.y}:null,score:game.score,length:game.length,speedLevel:game.speedLevel,intervalMs:game.intervalMs,status:game.status,gameOver:!!game.gameOver};
}
export default {GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot};