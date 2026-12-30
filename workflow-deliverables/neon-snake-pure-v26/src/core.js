export const GRID_SIZE=20;
export const BASE_INTERVAL_MS=160;
export const INTERVAL_STEP_MS=10;
export const MIN_INTERVAL_MS=70;
export const SCORE_PER_FOOD=10;
export const MAX_DIRECTION_QUEUE=2;
const DIRS={up:{x:0,y:-1},down:{x:0,y:1},left:{x:-1,y:0},right:{x:1,y:0}};
const OPPOSITE={up:"down",down:"up",left:"right",right:"left"};
const INIT_SNAKE=[[10,10],[9,10],[8,10]];

function emptyCells(snake){
  const taken=new Set(snake.map(c=>c.x+","+c.y));
  const cells=[];
  for(let y=0;y<GRID_SIZE;y++)for(let x=0;x<GRID_SIZE;x++)if(!taken.has(x+","+y))cells.push({x,y});
  return cells;
}

function placeFood(snake,random){
  const cells=emptyCells(snake);
  const r=typeof random==="function"?random():0;
  const n=typeof r==="number"&&r>=0&&r<1?r:0;
  return cells[Math.floor(n*cells.length)]||{x:0,y:0};
}

export function createGame(options={}){
  const random=typeof options.random==="function"?options.random:Math.random;
  const snake=INIT_SNAKE.map(([x,y])=>({x,y}));
  return {gridSize:GRID_SIZE,snake,direction:"right",queue:[],food:placeFood(snake,random),score:0,length:snake.length,speedLevel:1,intervalMs:BASE_INTERVAL_MS,status:"ready",random};
}

export function queueDirection(game,dir){
  if(!game||game.status!=="running")return "ignored";
  if(!Object.prototype.hasOwnProperty.call(DIRS,dir))return "ignored";
  const q=game.queue;
  const ref=q.length>0?q[q.length-1]:game.direction;
  if(dir===ref)return "duplicate";
  if(dir===OPPOSITE[ref])return "reversal";
  if(q.length>=MAX_DIRECTION_QUEUE)return "queue-full";
  q.push(dir);
  return "queued";
}

export function stepGame(game,dt=Infinity){
  const blocked={moved:false,gameOver:false};
  if(!game||game.status!=="running")return blocked;
  const delta=typeof dt==="number"?dt:Infinity;
  if(!(delta>=game.intervalMs))return blocked;
  if(game.queue.length>0)game.direction=game.queue.shift();
  const d=DIRS[game.direction];
  const head={x:game.snake[0].x+d.x,y:game.snake[0].y+d.y};
  const ate=game.food&&head.x===game.food.x&&head.y===game.food.y;
  const body=ate?game.snake:game.snake.slice(0,-1);
  const hitWall=head.x<0||head.y<0||head.x>=game.gridSize||head.y>=game.gridSize;
  const hitSelf=body.some(c=>c.x===head.x&&c.y===head.y);
  if(hitWall||hitSelf){game.status="over";game.queue=[];return {moved:false,gameOver:true};}
  if(ate){
    game.snake=[head,...game.snake];
    game.score+=SCORE_PER_FOOD;
    game.length=game.snake.length;
    game.speedLevel+=1;
    game.intervalMs=Math.max(MIN_INTERVAL_MS,game.intervalMs-INTERVAL_STEP_MS);
    game.food=placeFood(game.snake,game.random);
  }else{
    game.snake=[head,...game.snake.slice(0,-1)];
    game.length=game.snake.length;
  }
  return {moved:true,gameOver:false};
}

export function togglePause(game){
  if(!game)return "ignored";
  if(game.status==="running"){game.status="paused";game.queue=[];return "paused";}
  if(game.status==="paused"){game.status="running";game.queue=[];return "running";}
  return "ignored";
}

export function resetGame(game){
  if(!game)return game;
  const fresh=createGame({random:game.random});
  for(const k of Object.keys(game))if(!(k in fresh))delete game[k];
  Object.assign(game,fresh);
  return game;
}

export function getSnapshot(game){
  return {
    gridSize:game.gridSize,
    snake:game.snake.map(c=>({x:c.x,y:c.y})),
    direction:game.direction,
    queue:game.queue.slice(),
    food:game.food?{x:game.food.x,y:game.food.y}:null,
    score:game.score,
    length:game.length,
    speedLevel:game.speedLevel,
    intervalMs:game.intervalMs,
    status:game.status
  };
}

export default {
  GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,
  createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot
};
