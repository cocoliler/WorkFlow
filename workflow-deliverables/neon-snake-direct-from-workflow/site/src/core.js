export const GRID_SIZE=20,BASE_INTERVAL_MS=160,INTERVAL_STEP_MS=10,MIN_INTERVAL_MS=70,SCORE_PER_FOOD=10,MAX_DIRECTION_QUEUE=2;
const DIRS={up:[0,-1],down:[0,1],left:[-1,0],right:[1,0]};
const OPP={up:"down",down:"up",left:"right",right:"left"};
const isDir=d=>Object.prototype.hasOwnProperty.call(DIRS,d);
const clamp=(v,a,b)=>Math.min(b,Math.max(a,v));
function pickFood(snake,random=Math.random,s=GRID_SIZE){
  const occ=new Set();for(const p of snake)occ.add(p.x+","+p.y);
  const free=[];for(let y=0;y<s;y++)for(let x=0;x<s;x++)if(!occ.has(x+","+y))free.push({x,y});
  if(!free.length)return {x:0,y:0};
  const raw=typeof random==="function"?Number(random()):Math.random();
  const r=Number.isFinite(raw)?clamp(raw,0,0.999999):0;
  return {...free[Math.min(free.length-1,Math.floor(r*free.length))]};
}
export function createGame(options={}){
  const o=options||{},random=typeof o.random==="function"?o.random:Math.random;
  const s=GRID_SIZE,snake=[{x:10,y:10},{x:9,y:10},{x:8,y:10}];
  return {gridSize:s,snake,direction:"right",queue:[],food:pickFood(snake,random,s),score:0,length:snake.length,speedLevel:1,intervalMs:BASE_INTERVAL_MS,status:"ready",random};
}
export function queueDirection(game,dir){
  if(!game)return "ignored";
  if(game.status!=="running")return "ignored";
  if(!isDir(dir))return "ignored";
  if(!Array.isArray(game.queue))game.queue=[];
  const ref=game.queue.length?game.queue[game.queue.length-1]:game.direction;
  if(dir===ref)return "duplicate";
  if(dir===OPP[ref])return "reversal";
  if(game.queue.length>=MAX_DIRECTION_QUEUE)return "queue-full";
  game.queue.push(dir);
  return "queued";
}
export function stepGame(game,dt=Infinity){
  const no={moved:false,gameOver:false};
  if(!game)return no;
  const delta=typeof dt==="number"?dt:Infinity;
  if(game.status!=="running"||!(delta>=game.intervalMs))return no;
  let nd=DIRS[game.direction]?game.direction:"right";
  if(game.queue.length)nd=game.queue.shift()||nd;
  game.direction=nd;
  const d=DIRS[nd],head=game.snake[0],nx=head.x+d[0],ny=head.y+d[1],s=game.gridSize;
  const hitWall=nx<0||ny<0||nx>=s||ny>=s;
  const food=game.food||{x:-1,y:-1};
  const eats=nx===food.x&&ny===food.y;
  const body=eats?game.snake:game.snake.slice(0,-1);
  const hitSelf=body.some(p=>p.x===nx&&p.y===ny);
  if(hitWall||hitSelf){game.status="over";game.queue=[];return {moved:false,gameOver:true};}
  const nh={x:nx,y:ny};
  if(eats){
    game.snake.unshift(nh);
    game.score=game.score+SCORE_PER_FOOD;
    game.length=game.snake.length;
    game.speedLevel=game.speedLevel+1;
    game.intervalMs=Math.max(MIN_INTERVAL_MS,game.intervalMs-INTERVAL_STEP_MS);
    game.food=pickFood(game.snake,game.random,s);
  }else{
    game.snake.pop();
    game.snake.unshift(nh);
    game.length=game.snake.length;
  }
  return {moved:true,gameOver:false,ate:eats};
}
export function togglePause(game){
  if(!game)return "ignored";
  if(game.status==="running"){game.status="paused";game.queue=[];return "paused";}
  if(game.status==="paused"){game.status="running";return "resumed";}
  return "ignored";
}
export function resetGame(game){
  const fresh=createGame({random:game&&typeof game.random==="function"?game.random:Math.random});
  Object.assign(game,fresh);
  return game;
}
export function getSnapshot(game){
  const o=game||{},snake=o.snake||[],q=Array.isArray(o.queue)?o.queue.slice():[],food=o.food||{x:0,y:0};
  return {gridSize:o.gridSize,snake:snake.map(p=>({x:p.x,y:p.y})),direction:o.direction,queue:q,food:{x:food.x,y:food.y},score:o.score,length:o.length,speedLevel:o.speedLevel,intervalMs:o.intervalMs,status:o.status};
}
const api={GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot};
export default api;
