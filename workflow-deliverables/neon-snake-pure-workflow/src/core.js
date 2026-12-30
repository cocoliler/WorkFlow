const GRID_SIZE=20,BASE_INTERVAL_MS=160,INTERVAL_STEP_MS=10,MIN_INTERVAL_MS=70,SCORE_PER_FOOD=10,MAX_DIRECTION_QUEUE=2;
const DIRS={up:{x:0,y:-1},down:{x:0,y:1},left:{x:-1,y:0},right:{x:1,y:0}};
const OPPOSITE={up:"down",down:"up",left:"right",right:"left"};
const isDir=d=>Object.prototype.hasOwnProperty.call(DIRS,d);
const clamp=(v,lo,hi)=>v<lo?lo:v>hi?hi:v;
function pickFood(snake,random){
  const occ=new Set(snake.map(s=>s.x+","+s.y)),free=[];
  for(let y=0;y<GRID_SIZE;y++)for(let x=0;x<GRID_SIZE;x++){if(!occ.has(x+","+y))free.push({x,y});}
  const raw=typeof random==="function"?Number(random()):Math.random();
  const r=Number.isFinite(raw)?clamp(raw,0,0.999999):0;
  const idx=Math.floor(r*free.length);
  return free[idx]||{x:-1,y:-1};
}
function initialSnake(){return [{x:10,y:10},{x:9,y:10},{x:8,y:10}];}
function createGame(options={}){
  const o=options&&typeof options==="object"?options:{};
  const random=typeof o.random==="function"?o.random:Math.random;
  const snake=initialSnake();
  return {gridSize:GRID_SIZE,snake,direction:"right",queue:[],food:pickFood(snake,random),score:0,length:snake.length,speedLevel:1,intervalMs:BASE_INTERVAL_MS,status:"ready",random};
}
function queueDirection(game,dir){
  if(!game||game.status!=="running")return "ignored";
  if(!isDir(dir))return "ignored";
  if(!Array.isArray(game.queue))game.queue=[];
  const ref=game.queue.length?game.queue[game.queue.length-1]:game.direction;
  if(dir===ref)return "duplicate";
  if(dir===OPPOSITE[ref])return "reversal";
  if(game.queue.length>=MAX_DIRECTION_QUEUE)return "queue-full";
  game.queue.push(dir);
  return "queued";
}
function stepGame(game,dt=Infinity){
  const res={moved:false,gameOver:false};
  if(!game||game.status!=="running")return res;
  const delta=typeof dt==="number"?dt:Infinity;
  if(!(delta>=game.intervalMs))return res;
  if(Array.isArray(game.queue)&&game.queue.length){game.direction=game.queue.shift();}
  const d=DIRS[game.direction]||DIRS.right;
  const head=game.snake[0];
  const nx=head.x+d.x,ny=head.y+d.y;
  const hitWall=nx<0||ny<0||nx>=GRID_SIZE||ny>=GRID_SIZE;
  const eats=!hitWall&&game.food&&game.food.x===nx&&game.food.y===ny;
  const body=eats?game.snake:game.snake.slice(0,-1);
  const hitSelf=!hitWall&&body.some(s=>s.x===nx&&s.y===ny);
  if(hitWall||hitSelf){game.status="over";game.queue=[];return {moved:false,gameOver:true};}
  game.snake.unshift({x:nx,y:ny});
  if(eats){
    game.score+=SCORE_PER_FOOD;
    game.length=game.snake.length;
    game.speedLevel+=1;
    game.intervalMs=Math.max(MIN_INTERVAL_MS,game.intervalMs-INTERVAL_STEP_MS);
    game.food=pickFood(game.snake,game.random);
  }else{game.snake.pop();game.length=game.snake.length;}
  res.moved=true;
  return res;
}
function togglePause(game){
  if(!game)return "ignored";
  if(game.status==="running"){game.status="paused";game.queue=[];return "paused";}
  if(game.status==="paused"){game.status="running";game.queue=[];return "running";}
  return "ignored";
}
function resetGame(game){
  if(!game)return game;
  const random=typeof game.random==="function"?game.random:Math.random;
  const snake=initialSnake();
  game.gridSize=GRID_SIZE;game.snake=snake;game.direction="right";game.queue=[];
  game.food=pickFood(snake,random);game.score=0;game.length=snake.length;
  game.speedLevel=1;game.intervalMs=BASE_INTERVAL_MS;game.status="ready";game.random=random;
  return game;
}
function getSnapshot(game){
  return {gridSize:game.gridSize,snake:game.snake.map(s=>({x:s.x,y:s.y})),direction:game.direction,queue:game.queue.slice(),food:{x:game.food.x,y:game.food.y},score:game.score,length:game.length,speedLevel:game.speedLevel,intervalMs:game.intervalMs,status:game.status,random:game.random};
}
export {GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot};
export default {GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot};
