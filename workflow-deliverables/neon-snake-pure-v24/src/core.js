export const GRID_SIZE=20;
export const BASE_INTERVAL_MS=160;
export const INTERVAL_STEP_MS=10;
export const MIN_INTERVAL_MS=70;
export const SCORE_PER_FOOD=10;
export const MAX_DIRECTION_QUEUE=2;
const DIRS={up:{x:0,y:-1},down:{x:0,y:1},left:{x:-1,y:0},right:{x:1,y:0}};
const OPP={up:'down',down:'up',left:'right',right:'left'};
const valid=d=>typeof d==='string'&&Object.prototype.hasOwnProperty.call(DIRS,d);
function pickFood(snake,random){
  const taken=new Set(snake.map(s=>s.x+','+s.y));
  const free=[];
  for(let y=0;y<GRID_SIZE;y++)for(let x=0;x<GRID_SIZE;x++){if(!taken.has(x+','+y))free.push({x,y});}
  if(!free.length)return null;
  const r=typeof random==='function'?random():0;
  let i=Math.floor(r*free.length);
  if(!Number.isFinite(i)||i<0)i=0;
  if(i>=free.length)i=free.length-1;
  return free[i];
}
const copySnake=s=>s.map(p=>({x:p.x,y:p.y}));
export function createGame(options={}){
  const random=(options&&typeof options.random==='function')?options.random:Math.random;
  const snake=[{x:10,y:10},{x:9,y:10},{x:8,y:10}];
  return {gridSize:GRID_SIZE,snake,direction:'right',queue:[],food:pickFood(snake,random),score:0,length:snake.length,speedLevel:1,intervalMs:BASE_INTERVAL_MS,status:'ready',random};
}
export function queueDirection(game,dir){
  if(!game||game.status!=='running')return 'ignored';
  if(!valid(dir))return 'ignored';
  const q=Array.isArray(game.queue)?game.queue:[];
  const ref=q.length?q[q.length-1]:game.direction;
  if(dir===ref)return 'duplicate';
  if(OPP[ref]===dir)return 'reversal';
  if(q.length>=MAX_DIRECTION_QUEUE)return 'queue-full';
  q.push(dir);
  game.queue=q;
  return 'queued';
}
export function stepGame(game,dt=Infinity){
  const delta=typeof dt==='number'?dt:Infinity;
  if(!game||game.status!=='running')return {moved:false,gameOver:false};
  if(!(delta>=game.intervalMs))return {moved:false,gameOver:false};
  if(game.queue&&game.queue.length){
    const next=game.queue.shift();
    if(valid(next))game.direction=next;
  }
  const head=game.snake[0];
  const d=DIRS[game.direction]||DIRS.right;
  const nh={x:head.x+d.x,y:head.y+d.y};
  if(nh.x<0||nh.y<0||nh.x>=GRID_SIZE||nh.y>=GRID_SIZE){
    game.status='over';
    game.queue=[];
    return {moved:false,gameOver:true};
  }
  const eating=!!game.food&&game.food.x===nh.x&&game.food.y===nh.y;
  const body=eating?game.snake:game.snake.slice(0,game.snake.length-1);
  for(const seg of body){
    if(seg.x===nh.x&&seg.y===nh.y){
      game.status='over';
      game.queue=[];
      return {moved:false,gameOver:true};
    }
  }
  game.snake=[nh].concat(eating?game.snake:game.snake.slice(0,game.snake.length-1));
  game.length=game.snake.length;
  if(eating){
    game.score+=SCORE_PER_FOOD;
    game.speedLevel+=1;
    game.intervalMs=Math.max(MIN_INTERVAL_MS,game.intervalMs-INTERVAL_STEP_MS);
    game.food=pickFood(game.snake,game.random);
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
  Object.keys(fresh).forEach(k=>{game[k]=fresh[k];});
  game.random=random;
  return game;
}
export function getSnapshot(game){
  return {
    gridSize:game.gridSize,
    snake:copySnake(game.snake||[]),
    direction:game.direction,
    queue:Array.isArray(game.queue)?game.queue.slice():[],
    food:game.food?{x:game.food.x,y:game.food.y}:null,
    score:game.score,
    length:game.length,
    speedLevel:game.speedLevel,
    intervalMs:game.intervalMs,
    status:game.status
  };
}
export default {GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot};
