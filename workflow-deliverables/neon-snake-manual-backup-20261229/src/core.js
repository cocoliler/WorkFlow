// 霓虹贪吃蛇纯规则核心（无 DOM，可 Node.js 独立测试）
export const GRID_SIZE=20,BASE_INTERVAL_MS=160,INTERVAL_STEP_MS=10,MIN_INTERVAL_MS=70,SCORE_PER_FOOD=10,MAX_DIRECTION_QUEUE=2;
export const DIRECTIONS={up:{x:0,y:-1},down:{x:0,y:1},left:{x:-1,y:0},right:{x:1,y:0}};
export const OPPOSITE={up:'down',down:'up',left:'right',right:'left'};
export const STATUS={ready:'ready',running:'running',paused:'paused',over:'over'};
export const isPlainDirection=d=>typeof d==='string'&&Object.hasOwn(DIRECTIONS,d);
function pickFood(snake,random){
  const occ=new Set(snake.map(s=>s.x+','+s.y)),free=[];
  for(let y=0;y<GRID_SIZE;y++)for(let x=0;x<GRID_SIZE;x++)if(!occ.has(x+','+y))free.push({x,y});
  if(!free.length)return null;
  const r=typeof random==='function'?random():0,v=Number.isFinite(r)?r:0;
  return{...free[Math.min(free.length-1,Math.max(0,Math.floor(v*free.length)))]};
}
function initialSnake(){const x=Math.floor(GRID_SIZE/2),y=Math.floor(GRID_SIZE/2);return[0,1,2].map(i=>({x:x-i,y}));}
export function createGame(options={}){
  const random=typeof options.random==='function'?options.random:Math.random;
  const snake=initialSnake();
  return{gridSize:GRID_SIZE,snake,direction:'right',queue:[],food:pickFood(snake,random),score:0,length:snake.length,speedLevel:1,intervalMs:BASE_INTERVAL_MS,status:'ready',random};
}
export function getEffectiveDirection(g){return g.queue.length?g.queue[g.queue.length-1]:g.direction;}
// 统一方向意图接口：与当前生效方向(队尾)比较，同向忽略、直接反向拒绝、满队列丢最新
export function queueDirection(g,d){
  const q=g?g.queue.slice():[];
  if(!g||g.status!=='running')return{accepted:false,reason:'not-running',queue:q};
  if(!isPlainDirection(d))return{accepted:false,reason:'invalid',queue:q};
  const ref=getEffectiveDirection(g);
  if(d===ref)return{accepted:false,reason:'duplicate',queue:q};
  if(OPPOSITE[ref]===d)return{accepted:false,reason:'reversal',queue:q};
  if(g.queue.length>=MAX_DIRECTION_QUEUE)return{accepted:false,reason:'queue-full',queue:q};
  g.queue.push(d);
  return{accepted:true,reason:'queued',queue:g.queue.slice()};
}
// 一个移动节拍：最多消费 1 条转向并前进一步
 export function stepGame(g){
  if(!g||g.status!=='running')return{moved:false,ate:false,speedUp:false,gameOver:!!g&&g.status==='over'};
  if(g.queue.length)g.direction=g.queue.shift();
  const d=DIRECTIONS[g.direction],h=g.snake[0],next={x:h.x+d.x,y:h.y+d.y};
  const wall=next.x<0||next.y<0||next.x>=g.gridSize||next.y>=g.gridSize;
  const grow=!!g.food&&next.x===g.food.x&&next.y===g.food.y;
  const limit=grow?g.snake.length:g.snake.length-1;
  let self=false;
  for(let i=0;i<limit;i++)if(g.snake[i].x===next.x&&g.snake[i].y===next.y){self=true;break;}
  if(wall||self){g.status='over';g.queue=[];return{moved:false,ate:false,speedUp:false,gameOver:true};}
  g.snake.unshift(next);
  let ate=false,speedUp=false;
  if(grow){
    ate=true;g.score+=SCORE_PER_FOOD;g.length=g.snake.length;g.speedLevel+=1;
    const ni=Math.max(MIN_INTERVAL_MS,g.intervalMs-INTERVAL_STEP_MS);
    speedUp=ni!==g.intervalMs;g.intervalMs=ni;g.food=pickFood(g.snake,g.random);
  }else g.snake.pop();
  return{moved:true,ate,speedUp,gameOver:false};
}
// 暂停/继续均清空待执行队列
export function togglePause(g){
  if(!g)return g;
  if(g.status==='running'){g.status='paused';g.queue=[];}
  else if(g.status==='paused'){g.status='running';g.queue=[];}
  return g;
}
// 重新开始：重置全部状态并清空队列（沿用注入的 random）
export function resetGame(g){
  const random=g&&typeof g.random==='function'?g.random:Math.random;
  const fresh=createGame({random});
  if(!g||typeof g!=='object')return fresh;
  for(const k of Object.keys(g))delete g[k];
  Object.assign(g,fresh);
  return g;
}
export function getSnapshot(g){
  return{gridSize:g.gridSize,snake:g.snake.map(s=>({x:s.x,y:s.y})),direction:g.direction,queue:g.queue.slice(),food:g.food?{x:g.food.x,y:g.food.y}:null,score:g.score,length:g.snake.length,speedLevel:g.speedLevel,intervalMs:g.intervalMs,status:g.status};
}
