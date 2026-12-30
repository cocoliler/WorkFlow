export const GRID_SIZE=20;
export const BASE_INTERVAL_MS=160;
export const INTERVAL_STEP_MS=10;
export const MIN_INTERVAL_MS=70;
export const SCORE_PER_FOOD=10;
export const MAX_DIRECTION_QUEUE=2;
const DIRS={up:{x:0,y:-1},down:{x:0,y:1},left:{x:-1,y:0},right:{x:1,y:0}};
const OPP={up:"down",down:"up",left:"right",right:"left"};
function pickFood(snake,random){
  const occ=new Set(snake.map(s=>s.x+","+s.y));
  const free=[];
  for(let y=0;y<GRID_SIZE;y++)for(let x=0;x<GRID_SIZE;x++){const k=x+","+y;if(!occ.has(k))free.push({x,y});}
  if(!free.length)return null;
  let r=Math.floor((Number.isFinite(random)?random():0)*free.length);
  r=Math.max(0,Math.min(free.length-1,r));
  return {...free[r]};
}
export function createGame(options={}){
  const random=typeof options.random==="function"?options.random:Math.random;
  const snake=[{x:10,y:10},{x:9,y:10},{x:8,y:10}];
  const game={gridSize:GRID_SIZE,snake,direction:"right",queue:[],food:null,score:0,length:snake.length,speedLevel:1,intervalMs:BASE_INTERVAL_MS,status:"ready",random};
  game.food=pickFood(game.snake,game.random);
  return game;
}
export function queueDirection(game,dir){
  const g=game||{};
  if(g.status!=="running")return "ignored";
  if(!DIRS[dir])return "ignored";
  const q=g.queue||[];
  const ref=q.length?q[q.length-1]:g.direction;
  if(dir===ref)return "duplicate";
  if(OPP[ref]===dir)return "reversal";
  if(q.length>=MAX_DIRECTION_QUEUE)return "queue-full";
  q.push(dir);
  g.queue=q;
  return "queued";
}
export function stepGame(game,dt=Infinity){
  const g=game;
  const delta=typeof dt==="number"?dt:Infinity;
  if(!g||g.status!=="running"||!(delta>=g.intervalMs))return {moved:false,gameOver:false};
  const q=g.queue||[];
  if(q.length){g.direction=q.shift();g.queue=q;}
  const d=DIRS[g.direction]||DIRS.right;
  const head=g.snake[0];
  const next={x:head.x+d.x,y:head.y+d.y};
  const eats=g.food&&next.x===g.food.x&&next.y===g.food.y;
  if(next.x<0||next.y<0||next.x>=GRID_SIZE||next.y>=GRID_SIZE){
    g.status="over";g.queue=[];return {moved:false,gameOver:true};
  }
  const body=g.snake;
  const limit=eats?body.length:body.length-1;
  for(let i=0;i<limit;i++){
    if(body[i].x===next.x&&body[i].y===next.y){g.status="over";g.queue=[];return {moved:false,gameOver:true};}
  }
  body.unshift(next);
  if(eats){
    g.score=(g.score||0)+SCORE_PER_FOOD;
    g.length=body.length;
    g.speedLevel=(g.speedLevel||0)+1;
    g.intervalMs=Math.max(MIN_INTERVAL_MS,g.intervalMs-INTERVAL_STEP_MS);
    g.food=pickFood(g.snake,g.random);
  }else{
    body.pop();
  }
  return {moved:true,gameOver:false};
}
export function togglePause(game){
  const g=game;
  if(!g)return "ignored";
  if(g.status==="running"){g.status="paused";g.queue=[];return "paused";}
  if(g.status==="paused"){g.status="running";g.queue=[];return "resumed";}
  return "ignored";
}
export function resetGame(game){
  const g=game;
  if(!g)return null;
  const random=typeof g.random==="function"?g.random:Math.random;
  const snake=[{x:10,y:10},{x:9,y:10},{x:8,y:10}];
  g.gridSize=GRID_SIZE;g.snake=snake;g.direction="right";g.queue=[];g.score=0;g.length=snake.length;g.speedLevel=1;g.intervalMs=BASE_INTERVAL_MS;g.status="ready";g.random=random;
  g.food=pickFood(g.snake,g.random);
  return g;
}
export function getSnapshot(game){
  const g=game||{};
  return {
    gridSize:g.gridSize===undefined?GRID_SIZE:g.gridSize,
    snake:(g.snake||[]).map(s=>({x:s.x,y:s.y})),
    direction:g.direction,
    queue:(g.queue||[]).slice(),
    food:g.food?{x:g.food.x,y:g.food.y}:null,
    score:g.score,
    length:g.length,
    speedLevel:g.speedLevel,
    intervalMs:g.intervalMs,
    status:g.status
  };
}
export default {GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot};
