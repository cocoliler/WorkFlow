export const GRID_SIZE=20;
export const BASE_INTERVAL_MS=160;
export const INTERVAL_STEP_MS=10;
export const MIN_INTERVAL_MS=70;
export const SCORE_PER_FOOD=10;
export const MAX_DIRECTION_QUEUE=2;
const DIRS={up:{x:0,y:-1},down:{x:0,y:1},left:{x:-1,y:0},right:{x:1,y:0}};
const OPP={up:'down',down:'up',left:'right',right:'left'};
const clamp=(v,a,b)=>v<a?a:v>b?b:v;
function pickFood(snake,random){
  const occ=new Set(snake.map(s=>s.x+','+s.y));
  const free=[];
  for(let y=0;y<GRID_SIZE;y++)for(let x=0;x<GRID_SIZE;x++){if(!occ.has(x+','+y))free.push({x,y});}
  const raw=typeof random==='function'?Number(random()):Math.random();
  const r=Number.isFinite(raw)?clamp(raw,0,0.999999):0;
  const f=free[Math.floor(r*free.length)]||{x:0,y:0};
  return {x:f.x,y:f.y};
}
export function createGame(options={}){
  const random=typeof options.random==='function'?options.random:Math.random;
  const snake=[{x:10,y:10},{x:9,y:10},{x:8,y:10}];
  return {gridSize:GRID_SIZE,snake,direction:'right',queue:[],food:pickFood(snake,random),score:0,length:3,speedLevel:1,intervalMs:BASE_INTERVAL_MS,status:'ready',random};
}
export function queueDirection(game,dir){
  if(!game||game.status!=='running')return 'ignored';
  if(!(dir in DIRS))return 'ignored';
  const ref=game.queue.length?game.queue[game.queue.length-1]:game.direction;
  if(dir===ref)return 'duplicate';
  if(dir===OPP[ref])return 'reversal';
  if(game.queue.length>=MAX_DIRECTION_QUEUE)return 'queue-full';
  game.queue.push(dir);
  return 'queued';
}
export function stepGame(game,dt=Infinity){
  const delta=typeof dt==='number'?dt:Infinity;
  if(!game||game.status!=='running'||!(delta>=game.intervalMs))return {moved:false,gameOver:false};
  if(game.queue.length)game.direction=game.queue.shift();
  const d=DIRS[game.direction]||DIRS.right;
  const head=game.snake[0];
  const nx=head.x+d.x,ny=head.y+d.y;
  const eating=game.food&&nx===game.food.x&&ny===game.food.y;
  const body=eating?game.snake:game.snake.slice(0,-1);
  if(nx<0||ny<0||nx>=GRID_SIZE||ny>=GRID_SIZE||body.some(s=>s.x===nx&&s.y===ny)){
    game.status='over';game.queue=[];game.length=game.snake.length;
    return {moved:false,gameOver:true};
  }
  game.snake.unshift({x:nx,y:ny});
  if(eating){
    game.score+=SCORE_PER_FOOD;
    game.length=game.snake.length;
    game.speedLevel+=1;
    game.intervalMs=Math.max(MIN_INTERVAL_MS,game.intervalMs-INTERVAL_STEP_MS);
    game.food=pickFood(game.snake,game.random);
  }else{
    game.snake.pop();
    game.length=game.snake.length;
  }
  return {moved:true,gameOver:false};
}
export function togglePause(game){
  if(!game)return 'ignored';
  if(game.status==='running'){game.status='paused';game.queue=[];return 'paused';}
  if(game.status==='paused'){game.status='running';game.queue=[];return 'running';}
  return 'ignored';
}
export function resetGame(game){
  if(!game)return game;
  const random=typeof game.random==='function'?game.random:Math.random;
  const fresh=createGame({random});
  Object.assign(game,fresh);
  game.random=random;
  return game;
}
export function getSnapshot(game){
  return {gridSize:game.gridSize,snake:game.snake.map(s=>({x:s.x,y:s.y})),direction:game.direction,queue:game.queue.slice(),food:game.food?{x:game.food.x,y:game.food.y}:null,score:game.score,length:game.length,speedLevel:game.speedLevel,intervalMs:game.intervalMs,status:game.status};
}
const core={GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot};
export default core;
