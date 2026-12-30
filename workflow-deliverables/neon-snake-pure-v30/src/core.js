export const GRID_SIZE=20;
export const BASE_INTERVAL_MS=160;
export const INTERVAL_STEP_MS=10;
export const MIN_INTERVAL_MS=70;
export const SCORE_PER_FOOD=10;
export const MAX_DIRECTION_QUEUE=2;
const OPP={up:"down",down:"up",left:"right",right:"left"};
const DIRS=["up","down","left","right"];
const clamp=(v,lo,hi)=>v<lo?lo:v>hi?hi:v;
function pickFood(snake,random){
  const occ=new Set(snake.map(s=>s.x+","+s.y));
  const free=[];
  for(let y=0;y<GRID_SIZE;y++)for(let x=0;x<GRID_SIZE;x++)if(!occ.has(x+","+y))free.push({x,y});
  const raw=typeof random==="function"?Number(random()):Math.random();
  const r=Number.isFinite(raw)?clamp(raw,0,0.999999):0;
  const p=free[Math.floor(r*free.length)]||{x:0,y:0};
  return {x:p.x,y:p.y};
}
export function createGame(options={}){
  const random=typeof (options&&options.random)==="function"?options.random:Math.random;
  const snake=[{x:10,y:10},{x:9,y:10},{x:8,y:10}];
  const game={gridSize:GRID_SIZE,snake,direction:"right",queue:[],food:null,score:0,length:snake.length,speedLevel:1,intervalMs:BASE_INTERVAL_MS,status:"ready",random};
  game.food=pickFood(game.snake,game.random);
  return game;
}
export function queueDirection(game,dir){
  if(!game||game.status!=="running"||!DIRS.includes(dir))return "ignored";
  if(!Array.isArray(game.queue))game.queue=[];
  const q=game.queue;
  const ref=q.length?q[q.length-1]:game.direction;
  if(dir===ref)return "duplicate";
  if(dir===OPP[ref])return "reversal";
  if(q.length>=MAX_DIRECTION_QUEUE)return "queue-full";
  q.push(dir);
  return "queued";
}
export function stepGame(game,dt=Infinity){
  const none={moved:false,gameOver:false};
  if(!game||game.status!=="running")return none;
  const delta=typeof dt==="number"?dt:Infinity;
  if(!(delta>=game.intervalMs))return none;
  if(Array.isArray(game.queue)&&game.queue.length)game.direction=game.queue.shift();
  const d={up:{x:0,y:-1},down:{x:0,y:1},left:{x:-1,y:0},right:{x:1,y:0}}[game.direction]||{x:1,y:0};
  const head=game.snake[0],nh={x:head.x+d.x,y:head.y+d.y};
  if(nh.x<0||nh.y<0||nh.x>=GRID_SIZE||nh.y>=GRID_SIZE){game.status="over";game.queue=[];return{moved:false,gameOver:true};}
  const limit=game.food&&nh.x===game.food.x&&nh.y===game.food.y?game.snake.length:game.snake.length-1;
  for(let i=0;i<limit;i++)if(game.snake[i].x===nh.x&&game.snake[i].y===nh.y){game.status="over";game.queue=[];return{moved:false,gameOver:true};}
  game.snake.unshift(nh);
  if(game.food&&nh.x===game.food.x&&nh.y===game.food.y){
    game.score+=SCORE_PER_FOOD;
    game.length=game.snake.length;
    game.speedLevel+=1;
    game.intervalMs=Math.max(MIN_INTERVAL_MS,game.intervalMs-INTERVAL_STEP_MS);
    game.food=pickFood(game.snake,game.random);
  }else{game.snake.pop();game.length=game.snake.length;}
  return{moved:true,gameOver:false};
}
export function togglePause(game){
  if(!game)return "ignored";
  if(game.status==="running"){game.status="paused";game.queue=[];return "paused";}
  if(game.status==="paused"){game.status="running";game.queue=[];return "running";}
  return "ignored";
}
export function resetGame(game){
  const random=game&&typeof game.random==="function"?game.random:Math.random;
  const fresh=createGame({random});
  game.gridSize=fresh.gridSize;
  game.snake=fresh.snake;
  game.direction=fresh.direction;
  game.queue=fresh.queue;
  game.food=fresh.food;
  game.score=fresh.score;
  game.length=fresh.length;
  game.speedLevel=fresh.speedLevel;
  game.intervalMs=fresh.intervalMs;
  game.status=fresh.status;
  game.random=random;
  return game;
}
export function getSnapshot(game){
  const cp=o=>JSON.parse(JSON.stringify(o));
  return{
    gridSize:game.gridSize,
    snake:game.snake.map(p=>({x:p.x,y:p.y})),
    direction:game.direction,
    queue:Array.isArray(game.queue)?game.queue.slice():[],
    food:game.food?{x:game.food.x,y:game.food.y}:null,
    score:game.score,
    length:game.length,
    speedLevel:game.speedLevel,
    intervalMs:game.intervalMs,
    status:game.status,
    random:game.random,
    cloned:cp(game.snake)
  };
}
export default {GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot};
