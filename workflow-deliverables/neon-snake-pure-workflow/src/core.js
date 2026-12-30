export const GRID_SIZE=20;
export const BASE_INTERVAL_MS=160;
export const INTERVAL_STEP_MS=10;
export const MIN_INTERVAL_MS=70;
export const SCORE_PER_FOOD=10;
export const MAX_DIRECTION_QUEUE=2;
const START_SNAKE=[{x:10,y:10},{x:9,y:10},{x:8,y:10}];
const DIRS={up:{x:0,y:-1},down:{x:0,y:1},left:{x:-1,y:0},right:{x:1,y:0}};
const OPPOSITE={up:'down',down:'up',left:'right',right:'left'};
function clamp(v,a,b){return v<a?a:(v>b?b:v);}
function cloneSnake(snake){return snake.map(s=>({x:s.x,y:s.y}));}
function pickFood(snake,random){
  const occ=new Set(snake.map(s=>s.x+","+s.y));
  const free=[];
  for(let y=0;y<GRID_SIZE;y++){for(let x=0;x<GRID_SIZE;x++){if(!occ.has(x+","+y))free.push({x,y});}}
  const raw=typeof random==="function"?Number(random()):Math.random();
  const r=Number.isFinite(raw)?clamp(raw,0,0.999999):0;
  return free[Math.floor(r*free.length)];
}
export function createGame(options={}){
  const o=options||{};
  const random=typeof o.random==="function"?o.random:Math.random;
  const game={gridSize:GRID_SIZE,snake:cloneSnake(START_SNAKE),direction:'right',queue:[],food:null,score:0,length:START_SNAKE.length,speedLevel:1,intervalMs:BASE_INTERVAL_MS,status:'ready',random};
  game.food=pickFood(game.snake,game.random);
  return game;
}
export function queueDirection(game,dir){
  if(!game||game.status!=='running')return 'ignored';
  if(!Object.prototype.hasOwnProperty.call(DIRS,dir))return 'ignored';
  const ref=game.queue.length>0?game.queue[game.queue.length-1]:game.direction;
  if(dir===ref)return 'duplicate';
  if(dir===OPPOSITE[ref])return 'reversal';
  if(game.queue.length>=MAX_DIRECTION_QUEUE)return 'queue-full';
  game.queue.push(dir);
  return 'queued';
}
export function stepGame(game,dt=Infinity){
  const NO={moved:false,gameOver:false};
  if(!game||game.status!=='running')return {moved:false,gameOver:false};
  const delta=typeof dt==='number'?dt:Infinity;
  if(!(delta>=game.intervalMs))return {moved:false,gameOver:false};
  if(game.queue.length>0)game.direction=game.queue.shift();
  const d=DIRS[game.direction];
  const head=game.snake[0];
  const nx=head.x+d.x,ny=head.y+d.y;
  if(nx<0||ny<0||nx>=GRID_SIZE||ny>=GRID_SIZE){
    game.status='over';game.queue=[];
    return {moved:false,gameOver:true};
  }
  const eating=!!game.food&&nx===game.food.x&&ny===game.food.y;
  const bodyLimit=eating?game.snake.length:game.snake.length-1;
  for(let i=0;i<bodyLimit;i++){
    const s=game.snake[i];
    if(s.x===nx&&s.y===ny){
      game.status='over';game.queue=[];
      return {moved:false,gameOver:true};
    }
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
  const random=game.random;
  game.gridSize=GRID_SIZE;
  game.snake=cloneSnake(START_SNAKE);
  game.direction='right';
  game.queue=[];
  game.score=0;
  game.length=START_SNAKE.length;
  game.speedLevel=1;
  game.intervalMs=BASE_INTERVAL_MS;
  game.status='ready';
  game.random=random;
  game.food=pickFood(game.snake,game.random);
  return game;
}
export function getSnapshot(game){
  return {gridSize:game.gridSize,snake:cloneSnake(game.snake),direction:game.direction,queue:game.queue.slice(),food:game.food?{x:game.food.x,y:game.food.y}:null,score:game.score,length:game.length,speedLevel:game.speedLevel,intervalMs:game.intervalMs,status:game.status};
}
const core={GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot};
export default core;
