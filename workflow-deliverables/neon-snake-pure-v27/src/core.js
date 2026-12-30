export const GRID_SIZE=20;
export const BASE_INTERVAL_MS=160;
export const INTERVAL_STEP_MS=10;
export const MIN_INTERVAL_MS=70;
export const SCORE_PER_FOOD=10;
export const MAX_DIRECTION_QUEUE=2;
const VECS={up:{x:0,y:-1},down:{x:0,y:1},left:{x:-1,y:0},right:{x:1,y:0}};
const OPP={up:'down',down:'up',left:'right',right:'left'};
const rnd=r=>(typeof r==='function'?r:Math.random)();
function pickFood(e){
  const free=[];
  for(let y=0;y<GRID_SIZE;y++)for(let x=0;x<GRID_SIZE;x++)if(!e.includes(x+','+y))free.push({x,y});
  const i=Math.min(free.length-1,Math.max(0,Math.floor(rnd(e.random)*free.length)));
  return free[i]||null;
}
export function createGame(options={}){
  const game={gridSize:GRID_SIZE,snake:[{x:10,y:10},{x:9,y:10},{x:8,y:10}],direction:'right',queue:[],food:null,score:0,length:3,speedLevel:1,intervalMs:BASE_INTERVAL_MS,status:'ready',random:typeof options.random==='function'?options.random:Math.random};
  game.food=pickFood(game);
  return game;
}
export function queueDirection(game,dir){
  if(!game||game.status!=='running'||!VECS[dir])return 'ignored';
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
  if(game.queue.length){const n=game.queue.shift();if(VECS[n])game.direction=n;}
  const v=VECS[game.direction],head=game.snake[0],nx=head.x+v.x,ny=head.y+v.y;
  const eating=!!game.food&&nx===game.food.x&&ny===game.food.y;
  const body=eating?game.snake:game.snake.slice(0,-1);
  const skipTail=!eating;
  if(nx<0||ny<0||nx>=GRID_SIZE||ny>=GRID_SIZE||body.some((s,i)=>!(skipTail&&i===game.snake.length-1)&&s.x===nx&&s.y===ny)){
    game.snake=game.snake.slice();
    game.queue=[];
    game.status='over';
    return {moved:false,gameOver:true};
  }
  const ns=[{x:nx,y:ny}];
  if(eating){for(const s of game.snake)ns.push({x:s.x,y:s.y});}else{for(let i=0;i<game.snake.length-1;i++)ns.push({x:game.snake[i].x,y:game.snake[i].y});}
  game.snake=ns;
  if(eating){
    game.score+=SCORE_PER_FOOD;
    game.length=game.snake.length;
    game.speedLevel+=1;
    game.intervalMs=Math.max(MIN_INTERVAL_MS,game.intervalMs-INTERVAL_STEP_MS);
    game.food=pickFood(game);
  }else{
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
  const fresh=createGame({random:game&&game.random});
  game.gridSize=fresh.gridSize;game.snake=fresh.snake;game.direction=fresh.direction;game.queue=fresh.queue;game.food=fresh.food;game.score=fresh.score;game.length=fresh.length;game.speedLevel=fresh.speedLevel;game.intervalMs=fresh.intervalMs;game.status=fresh.status;
  return game;
}
export function getSnapshot(game){
  const clone=v=>{if(Array.isArray(v))return v.map(clone);if(v&&typeof v==='object'){const o={};for(const k in v)o[k]=k==='random'?v[k]:clone(v[k]);return o;}return v;};
  return clone(game);
}
const core={GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot};
export default core;
