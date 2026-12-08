/* ============================================================
   Nifty Pro Terminal — live UI logic (pinned fintech card world)
   Every value comes from /api/snapshot. No demo/generated values.
   ============================================================ */
let currentMin = 3, currentTf = '3', snap = null, pollTimer = null, loading = false;
function chartTf(){ return currentTf==='1s'?1:(currentTf==='1m'?0:Number(currentTf)); }
function tfKey(tf){ return tf===1?'1s':(tf===0?'1m':String(tf)); }
function mapRows(rows){
  return (rows||[]).map(r=>({
    ts:String(r.ts||'').slice(11,16), close:+r.close||0, FUTURE:+r.future||0,
    VWAP:+r.vwap||0, FUTVWAP:+r.fut_vwap||0, CALL:+r.call||0, PUT:+r.put||0,
    DIFF:+r.diff||0, PCR:+r.pcr||0, STATE:r.state||'FLAT', STATE_C:r.state_c||'n',
    SIG:r.sig||r.SIG||((+r.pcr||0)>1?'BUY':'SELL')}));
}
let bootstrapData=null, rowsByTf={}, indByTf={}, bootstrapLoading=false;

/* ---------- colour overrides (settings + per-card recolor) ---------- */
const COLOR_KEYS=['bg','card','kpi','text','muted','border','grid','candleUp','candleDown','vwap','pivot','chartBg'];
const COLOR_LABELS=[['bg','BACKGROUND'],['card','CARD'],['kpi','KPI CARD'],['text','TEXT'],
  ['muted','MUTED TEXT'],['border','BORDER'],['grid','CHART GRID'],['candleUp','CANDLE UP'],
  ['candleDown','CANDLE DOWN'],['vwap','VWAP LINE'],['pivot','PIVOT LINES'],['chartBg','CHART BACKGROUND']];
const COLOR_VARS={bg:'--bg',card:'--card',kpi:'--kpi-bg',text:'--text',muted:'--text-2',
  border:'--border',grid:'--line',candleUp:'--pos',candleDown:'--neg',vwap:'--teal',
  pivot:'--pivot',chartBg:'--chart-bg'};
let COLOR={}, ELEM_COLORS={}, recolorEnabled=false;
try{ COLOR=JSON.parse(localStorage.getItem('axiom-colors')||'{}')||{}; }catch(e){}
try{ ELEM_COLORS=JSON.parse(localStorage.getItem('axiom-card-colors')||'{}')||{}; }catch(e){}
try{ recolorEnabled=!!JSON.parse(localStorage.getItem('axiom-recolor')||'false'); }catch(e){}
function saveColors(){
  try{localStorage.setItem('axiom-colors',JSON.stringify(COLOR));}catch(e){}
}
function saveElemColors(){
  try{localStorage.setItem('axiom-card-colors',JSON.stringify(ELEM_COLORS));}catch(e){}
}
function applyElementColors(){
  document.querySelectorAll('[data-recolor]').forEach(el=>{
    const c=ELEM_COLORS[el.dataset.recolor];
    if(c) el.style.backgroundColor=c; else el.style.removeProperty('background-color');
  });
}
function applyColors(){
  Object.entries(COLOR_VARS).forEach(([k,v])=>{
    const val=COLOR[k];
    if(val) document.documentElement.style.setProperty(v,val);
    else document.documentElement.style.removeProperty(v);
  });
  applyElementColors();
  if(typeof applyChartColors==='function') applyChartColors();
  if(typeof updateSettingSwatches==='function') updateSettingSwatches();
}
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const f2 = n => Number(n).toLocaleString('en-IN',{minimumFractionDigits:2,maximumFractionDigits:2});
const f0 = n => Math.round(Number(n)).toLocaleString('en-IN');
const sg = v => `<span class="${v>=0?'g':'r'}">${v>=0?'+':''}${f2(v)}%</span>`;
const num = v => `<span class="${v>=0?'g':'r'}">${v>=0?'+':''}${f0(v)}</span>`;
const adr = (a,b) => (a!=null && b!=null && Number(b)!==0)
  ? `<span class="${a/b>=1?'g':'r'}">${(a/b).toFixed(2)}</span>` : '<span class="n">—</span>';

/* ---------- data ---------- */
function updateStatusFromSnap(){
  if(!snap) return;
  const empty=!snap.rows||!snap.rows.length;
  if(empty) setStatus('STALE','rec');
  else if(String(snap.source||'').startsWith('PREVIEW')) setStatus('PREVIEW','rec');
  else if((snap.bar_age_s??0)>600) setStatus('DELAYED','err');
  else if(snap.source==='TODAY · LIVE') setStatus('LIVE','');
  else setStatus('STALE','rec');
}
async function loadBootstrap(silent){
  if(bootstrapLoading) return;
  bootstrapLoading=true;
  try{
    const d=await fetch('/api/bootstrap',{cache:'no-store'}).then(r=>r.json());
    if(!d||d.error) throw new Error(d&&d.error||'bootstrap failed');
    bootstrapData=d;
    rowsByTf=d.rows_by_tf||{}; indByTf=d.indicators||{};
    Object.entries(d.bars||{}).forEach(([k,v])=>{
      barCache[k]=v;
      if(k==='1s'&&v.length>=3600) barCapped[k]=true;   // full history via /api/bars
    });
    snap=Object.assign({},d.snapshot||{},d.static||{},
      {structure:d.structure, rows:mapRows(rowsByTf[tfKey(chartTf())])});
    renderDynamic(); renderStatic();
    indData=indByTf[tfKey(chartTf())]||{vwap:[]};
    loadBars(chartTf());
    updateStatusFromSnap();
  }catch(e){
    if(!silent){ setStatus('OFFLINE','err'); }
  }finally{ bootstrapLoading=false; }
}
async function load(tf){
  if(loading) return;
  loading=true;
  try{
    if(!bootstrapData){ await loadBootstrap(false); return; }
    const rows=mapRows(rowsByTf[tfKey(tf)]);
    const statics=snap?{breadth:snap.breadth,stocks:snap.stocks,sectors:snap.sectors,global:snap.global}:{};
    snap=Object.assign({},bootstrapData.snapshot||{},statics,
      {tf, rows, structure:bootstrapData.structure});
    indData=indByTf[tfKey(tf)]||{vwap:[]};
    renderDynamic();
    applyIndicators();
    updateStatusFromSnap();
  }finally{ loading=false; }
}
function setStatus(t,c){ const el=$('status'); el.textContent=t; el.className='status '+(c||''); }

/* ---------- chart helpers ---------- */
function cssv(n){ return (getComputedStyle(document.documentElement).getPropertyValue(n)||'').trim(); }
function seriesChart(svg, series, opts){
  // series: [{values,color}]  opts: {ref, grid, yLabels, height, xLabels}
  const el=$(svg); if(!el) return;
  const W=300,H=opts.height||120,P=6;
  /* Scale from the points we actually draw (last 45). Using the full input
     length here stretched the line into half the box and squashed its Y. */
  const shown=Math.min(45,Math.max(1,...series.map(s=>s.values.length)));
  const shownValues=series.map(s=>s.values.slice(-shown));
  const all=shownValues.flat().filter(v=>Number.isFinite(v));
  if(!all.length) return;
  let lo=Math.min(...all, opts.ref==null?Infinity:opts.ref);
  let hi=Math.max(...all, opts.ref==null?-Infinity:opts.ref);
  if(hi-lo<0.0001) hi=lo+1;
  const pad=(hi-lo)*0.12; lo-=pad; hi+=pad;
  const x=i=>shown===1?W/2:P+i*(W-2*P)/(shown-1);
  const y=v=>H-P-(v-lo)*(H-2*P)/(hi-lo);
  const grid=opts.grid||cssv('--line')||'rgba(120,140,180,.2)';
  const muted=cssv('--muted')||'#6B7A99';
  let s='';
  for(let g=1;g<=3;g++){ const gy=P+g*(H-2*P)/4;
    s+=`<line x1="0" y1="${gy}" x2="${W}" y2="${gy}" stroke="${grid}" stroke-width="1"/>`; }
  if(opts.ref!=null){ const ry=y(opts.ref);
    s+=`<line x1="0" y1="${ry}" x2="${W}" y2="${ry}" stroke="${cssv('--amber')||'#A97000'}" stroke-dasharray="4 4" stroke-width="1"/>`; }
  for(const [si,ser] of series.entries()){
    const v=shownValues[si];
    if(!v.length) continue;
    const pts=v.map((n,i)=>`${x(i).toFixed(1)},${y(n).toFixed(1)}`).join(' ');
    if(opts.fill) s+=`<polygon points="${pts} ${x(v.length-1).toFixed(1)},${H-P} ${x(0).toFixed(1)},${H-P}" fill="${ser.color}" fill-opacity="0.13"/>`;
    s+=`<polyline points="${pts}" fill="none" stroke="${ser.color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`;
  }
  if(opts.yLabels){
    const bg=opts.labelBg||cssv('--panel')||'#fff';
    const tw=hi.toFixed(2).length*5.2+4;
    const lx=W-tw-4;                       // right-aligned value badges
    s+=`<rect x="${lx}" y="2" width="${tw+2}" height="11" rx="3" fill="${bg}" fill-opacity=".85"/>`;
    s+=`<rect x="${lx}" y="${H-10}" width="${tw+2}" height="11" rx="3" fill="${bg}" fill-opacity=".85"/>`;
    s+=`<text x="${lx+2}" y="11" fill="${muted}" font-size="8" font-family="IBM Plex Mono,monospace">${hi.toFixed(2)}</text>`;
    s+=`<text x="${lx+2}" y="${H-2}" fill="${muted}" font-size="8" font-family="IBM Plex Mono,monospace">${lo.toFixed(2)}</text>`;
  }
  el.setAttribute('viewBox',`0 0 ${W} ${H}`);
  el.innerHTML=s;
}
/* ---------- TradingView-style candlestick hero (candles only) ---------- */
let currentFs=1, pinnedTip=false;
let tvChart=null, candleSeries=null, liveBar=null, lastTickAt=0, chartSecs=false;
let lastBarsKey=null, chartJustInit=false;
const tfRanges={};                       // per-timeframe zoom/pan memory
const barCache={}, barCapped={}, chartBars={};
const PIVOT_KEYS=['P','R1','S1','R2','S2','R3','S3'];
let vwapSeries=null, pivotLines={}, indData=null, chartBarsArr=[];
let vwapBaseValue=null, vwapBaseTypical=null, vwapCount=0, lastVwapTickAt=0, lastVwapBarTime=null;
let indState={vwap:false,pivot:{}};
try{ const s=JSON.parse(localStorage.getItem('axiom-indicators')||'null');
  if(s){ indState.vwap=!!s.vwap; PIVOT_KEYS.forEach(k=>{indState.pivot[k]=!!(s.pivot&&s.pivot[k]);}); }
}catch(e){}
function chartTheme(){
  const dark=document.documentElement.getAttribute('data-theme')!=='light';
  const base=dark?{bg:'#14161D',grid:'rgba(255,255,255,.055)',text:'#86868B',up:'#30D158',down:'#FF453A',teal:'#64D2FF'}
                  :{bg:'#FFFFFF',grid:'rgba(0,0,0,.07)',text:'#636366',up:'#34C759',down:'#FF3B30',teal:'#0071A4'};
  return {bg:COLOR.chartBg||base.bg,grid:COLOR.grid||COLOR.border||base.grid,
          text:COLOR.muted||base.text,up:COLOR.candleUp||base.up,
          down:COLOR.candleDown||base.down,teal:COLOR.vwap||base.teal};
}
function fmtTime(t){
  const d=new Date(t*1000), h=String(d.getUTCHours()).padStart(2,'0'),
        m=String(d.getUTCMinutes()).padStart(2,'0');
  return chartSecs?`${h}:${m}:${String(d.getUTCSeconds()).padStart(2,'0')}`:`${h}:${m}`;
}
function chartTime(ts){
  const m=String(ts||'').match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?/);
  if(!m) return null;
  return Math.floor(Date.UTC(+m[1],+m[2]-1,+m[3],+m[4],+m[5],chartSecs?(+m[6]||0):0)/1000);
}
function initChart(){
  if(tvChart || !window.LightweightCharts) return;
  chartJustInit=true;
  const c=chartTheme();
  tvChart=LightweightCharts.createChart($('heroChart'),{
    autoSize:true,
    layout:{background:{type:LightweightCharts.ColorType.Solid,color:c.bg},textColor:c.text,
            fontFamily:'JetBrains Mono, monospace',fontSize:Math.round(12*currentFs),attributionLogo:false},
    grid:{vertLines:{color:c.grid},horzLines:{color:c.grid}},
    rightPriceScale:{borderVisible:false,scaleMargins:{top:.08,bottom:.08}},
    timeScale:{borderVisible:false,timeVisible:true,secondsVisible:false,rightOffset:2},
    crosshair:{mode:LightweightCharts.CrosshairMode.Normal,
               vertLine:{color:c.text,labelBackgroundColor:c.text},
               horzLine:{color:c.text,labelBackgroundColor:c.text}},
    handleScroll:{mouseWheel:true,pressedMouseMove:true,horzTouchDrag:true,vertTouchDrag:true},
    handleScale:{mouseWheel:true,pinch:true,axisPressedMouseMove:true},
    localization:{timeFormatter:p=>fmtTime(p.time)}
  });
  candleSeries=tvChart.addCandlestickSeries({upColor:c.up,downColor:c.down,borderVisible:false,
    wickUpColor:c.up,wickDownColor:c.down,priceLineVisible:false,lastValueVisible:true});
  vwapSeries=tvChart.addLineSeries({color:c.teal,lineWidth:2,
    lineStyle:LightweightCharts.LineStyle.Dotted,priceScaleId:'right',
    priceLineVisible:false,lastValueVisible:false,crosshairMarkerVisible:false,
    visible:!!indState.vwap});
  const box=document.createElement('div'); box.className='tv-tip'; $('heroChart').appendChild(box);
  window.__chart=tvChart;                     // debug/test hook
  window.__series=candleSeries;
  tvChart.subscribeCrosshairMove(p=>{
    if(!p.point || !p.seriesData){if(!pinnedTip) box.style.display='none';return;}
    const b=p.seriesData.get(candleSeries);
    if(!b){if(!pinnedTip) box.style.display='none';return;}
    const v=indState.vwap?p.seriesData.get(vwapSeries):null;
    box.innerHTML=`<b>${fmtTime(p.time)}</b><br>O ${f2(b.open)} &nbsp; H ${f2(b.high)}`
      +`<br>L ${f2(b.low)} &nbsp; C ${f2(b.close)}`
      +(v&&isFinite(v.value)?`<br>VWAP ${f2(v.value)}`:'');
    box.style.display='block';
    box.style.left=Math.max(4,Math.min(p.point.x+12,$('heroChart').clientWidth-130))+'px';
    box.style.top=Math.max(4,p.point.y-64)+'px';
  });
  /* Touch: long-press pins the OHLC tooltip, double-tap resets the view. */
  const host=$('heroChart');
  host.style.touchAction='none';
  let pressTimer=null, lastTap=0;
  host.addEventListener('touchstart',e=>{
    if(e.touches.length!==1) return;
    pressTimer=setTimeout(()=>{pinnedTip=true;},450);
  },{passive:true});
  const clearPress=()=>{clearTimeout(pressTimer);};
  host.addEventListener('touchend',e=>{
    clearPress();
    /* A pinch ends with two touchend events. Without this guard the second
       one looks like a double-tap and fitContent() wipes the pinch zoom. */
    if((e.changedTouches&&e.changedTouches.length!==1)||e.touches.length){
      lastTap=0; return;
    }
    const now=Date.now();
    if(now-lastTap<320){ pinnedTip=false; if(tvChart) tvChart.timeScale().fitContent(); }
    lastTap=now;
  },{passive:true});
  host.addEventListener('touchmove',clearPress,{passive:true});
  host.addEventListener('touchcancel',()=>{clearPress();pinnedTip=false;},{passive:true});
}
let lastPivotPhone=null;
function syncChartFont(){
  if(!tvChart) return;
  try{ tvChart.applyOptions({layout:{fontSize:Math.round(12*currentFs)}}); }catch(e){}
  const phone=window.matchMedia('(max-width:600px)').matches;
  if(lastPivotPhone!==phone) applyIndicators();   // pivot line style per device
}
let chartResizeTimer=null;
function scheduleChartResize(){
  clearTimeout(chartResizeTimer);
  chartResizeTimer=setTimeout(syncChartFont,60);
}
window.addEventListener('resize',scheduleChartResize);
if(window.visualViewport) window.visualViewport.addEventListener('resize',scheduleChartResize);

async function loadIndicators(tf){
  const key=tfKey(tf);
  if(indByTf[key]){ indData=indByTf[key]; }
  else{
    try{ indData=await fetch('/api/indicators?tf='+tf,{cache:'no-store'}).then(r=>r.json()); indByTf[key]=indData; }
    catch(_){ indData=null; }
  }
  applyIndicators();
}
function applyIndicators(){
  if(!tvChart||!candleSeries) return;
  const pts=((indData&&indData.vwap)||[]).map(p=>({time:chartTime(p.ts),value:+p.value}))
    .filter(x=>x.time!=null&&isFinite(x.value));
  if(vwapSeries){
    vwapSeries.setData(pts);
    vwapSeries.applyOptions({visible:!!indState.vwap});
    vwapBaseValue=pts.length?pts[pts.length-1].value:null;
    vwapCount=indData&&indData.vwap_count?indData.vwap_count:0;
    lastVwapBarTime=pts.length?pts[pts.length-1].time:null;
    const last=chartBarsArr[chartBarsArr.length-1];
    vwapBaseTypical=last?(last.high+last.low+last.close)/3:null;
  }
  for(const k of Object.keys(pivotLines)){
    try{candleSeries.removePriceLine(pivotLines[k]);}catch(_){}
    delete pivotLines[k];
  }
  const pv=indData&&indData.pivot;
  if(pv){
    const c=chartTheme();
    /* 1px dotted pivots survive on desktop but vanish on phone screens;
       phones get 2px dashed so the lines are actually visible on the chart. */
    const phone=window.matchMedia('(max-width:600px)').matches;
    lastPivotPhone=phone;
    PIVOT_KEYS.forEach(k=>{
      if(!indState.pivot[k]||!isFinite(+pv[k])) return;
      try{
        pivotLines[k]=candleSeries.createPriceLine({
          price:+pv[k], lineWidth:phone?2:1,
          color:COLOR.pivot||((k==='P')?(phone?(cssv('--blue')||c.text):c.text):(k[0]==='R'?c.down:c.up)),
          lineStyle:phone?LightweightCharts.LineStyle.Dashed:LightweightCharts.LineStyle.Dotted,
          axisLabelVisible:true, title:k});
      }catch(_){}
    });
  }
}
function applyChartColors(){
  if(!tvChart||!candleSeries) return;
  const c=chartTheme();
  try{
    tvChart.applyOptions({layout:{background:{type:LightweightCharts.ColorType.Solid,color:c.bg},
      textColor:c.text},grid:{vertLines:{color:c.grid},horzLines:{color:c.grid}},
      crosshair:{mode:LightweightCharts.CrosshairMode.Normal,
        vertLine:{color:c.text,labelBackgroundColor:c.text},
        horzLine:{color:c.text,labelBackgroundColor:c.text}}});
    candleSeries.applyOptions({upColor:c.up,downColor:c.down,wickUpColor:c.up,wickDownColor:c.down});
    if(vwapSeries) vwapSeries.applyOptions({color:c.teal});
  }catch(e){}
  applyIndicators();
}
async function loadBars(tf){
  initChart();
  if(!tvChart) return;
  chartSecs=(tf===1);
  tvChart.timeScale().applyOptions({secondsVisible:chartSecs});
  const key=tfKey(tf);
  if(!barCache[key] || barCapped[key]){
    try{const d=await fetch('/api/bars?tf='+tf,{cache:'no-store'}).then(r=>r.json());barCache[key]=d.bars||[];barCapped[key]=false;}
    catch(_){ if(!barCache[key]) barCache[key]=[]; }
  }
  const rows=barCache[key]||[];
  if(!rows.length){ if(chartBarsArr.length){candleSeries.setData([]);chartBarsArr=[];} loadIndicators(tf); return; }
  const data=[];
  for(const r of rows){
    const t=chartTime(r.ts),o=+r.o,h=+r.h,l=+r.l,c=+r.c;
    if(t==null||!isFinite(o)||!isFinite(h)||!isFinite(l)||!isFinite(c))continue;
    data.push({time:t,open:o,high:h,low:l,close:c});
  }
  const prev=chartBarsArr;
  const unchanged=prev.length===data.length && prev.length &&
    prev[prev.length-1].time===data[data.length-1].time &&
    prev[prev.length-1].close===data[data.length-1].close;
  const sameTf=(lastBarsKey===key)&&prev.length>0&&!chartJustInit;
  let visible=null;
  try{ visible=tvChart.timeScale().getVisibleLogicalRange(); }catch(e){}
  if(visible&&lastBarsKey&&lastBarsKey!==key) tfRanges[lastBarsKey]=visible;
  chartJustInit=false;
  chartBarsArr=data;
  lastBarsKey=key;
  if(!unchanged){
    candleSeries.setData(data);
    /* setData() can reset the viewport. Restore the exact visible logical
       range so zoom/pan survives live refreshes; remember per-TF zoom on
       switches, and only fit on the very first load of a timeframe. */
    if(!sameTf){
      const saved=tfRanges[key];
      if(saved && isFinite(saved.from) && isFinite(saved.to)){
        try{ tvChart.timeScale().setVisibleLogicalRange(saved); }catch(e){}
      }else{
        tvChart.timeScale().fitContent();
      }
    }else if(visible){
      try{ tvChart.timeScale().setVisibleLogicalRange(visible); }catch(e){}
    }
  }
  loadIndicators(tf);
}
function renderHero(){
  const hs=(snap&&snap.hero)||[];
  if(hs.length&&$('ohlLine')){
    const hi=Math.max(...hs.map(k=>Number(k.h)).filter(Number.isFinite));
    const lo=Math.min(...hs.map(k=>Number(k.l)).filter(Number.isFinite));
    const op=Number(hs[0].o);
    $('ohlLine').textContent=`HIGH ${f2(hi)}   LOW ${f2(lo)}   OPEN ${f2(op)}`;
  }
  loadBars(chartTf());
}

/* ---------- real-time index tick -> live candle (WebSocket/SSE) --------- */
let tickSource=null, feedStarted=false;
function handleTick(d){
  if(!d || !d.ltp || !tvChart || !candleSeries) return;
  const now=Date.now();
  if(now-lastTickAt<10) return;
  lastTickAt=now;
  const dt=new Date(now+19800000);              // IST wall clock
  const Y=dt.getUTCFullYear(),M=dt.getUTCMonth(),D=dt.getUTCDate(),
        h=dt.getUTCHours(),m=dt.getUTCMinutes(),s=dt.getUTCSeconds();
  let t;
  if(currentTf==='1s'){
    t=Math.floor(Date.UTC(Y,M,D,h,m,s)/1000);
  }else{
    const step=currentMin||3;
    const b=Math.floor((h*60+m)/step)*step;
    t=Math.floor(Date.UTC(Y,M,D,Math.floor(b/60),b%60)/1000);
  }
  const p=+d.ltp;
  if(liveBar && liveBar.time===t){
    liveBar.high=Math.max(liveBar.high,p); liveBar.low=Math.min(liveBar.low,p); liveBar.close=p;
  }else{
    liveBar={time:t,open:p,high:p,low:p,close:p};
  }
  candleSeries.update(liveBar);                 // chart + enabled indicators
  updateLiveVwap(t);
  updateLiveSpot(p);
}
function updateLiveVwap(t){
  if(!indState.vwap||!vwapSeries||vwapBaseValue==null||vwapBaseTypical==null) return;
  const now=Date.now();
  if(now-lastVwapTickAt<1000) return;
  lastVwapTickAt=now;
  if(liveBar.time!==lastVwapBarTime){
    lastVwapBarTime=liveBar.time;
    loadIndicators(chartTf());
    return;
  }
  const typical=(liveBar.high+liveBar.low+liveBar.close)/3;
  const value=vwapBaseValue+(typical-vwapBaseTypical)/Math.max(1,vwapCount);
  if(isFinite(value)) vwapSeries.update({time:liveBar.time,value});
}
function updateLiveSpot(p){
  if(!isFinite(p)||!snap||!snap.index) return;
  if($('spot')) $('spot').textContent=f0(p);
  const base=+snap.index.spot||0, chg=snap.index.chg;
  if(base&&chg!=null&&isFinite(chg)&&$('chg')){
    const prev=base/(1+chg/100), pct=(p/prev-1)*100;
    $('chg').textContent=`${pct>=0?'+':''}${f2(pct)}%`;
    $('chg').className='hero-chg '+(pct>=0?'':'r');
  }
  /* SPOT is no longer a KPI cell - the hero value above is the only spot. */
}
function openSSE(){
  if(tickSource || !window.EventSource) return;
  try{
    tickSource=new EventSource('/api/ticks');
    tickSource.onmessage=(e)=>{ try{ handleTick(JSON.parse(e.data)); }catch(_){} };
  }catch(_){}
}
function openTickFeed(){
  if(feedStarted) return;
  feedStarted=true;
  if(!window.WebSocket){ openSSE(); return; }
  try{
    const proto=location.protocol==='https:'?'wss:':'ws:';
    const ws=new WebSocket(proto+'//'+location.host+'/ws/ticks');
    ws.onmessage=(e)=>{ try{ handleTick(JSON.parse(e.data)); }catch(_){} };
    ws.onclose=()=>{ openSSE(); };               // fallback if WS unavailable
  }catch(_){ openSSE(); }
}

function renderKPI(){
  const r=snap.rows[snap.rows.length-1], idx=snap.index||{};
  if(!r){
    const labels=['VWAP','DIFF-VWAP','CALL OI','PUT OI','FUT-VWAP'];
    $('kpi').innerHTML=labels.map((l,i)=>`<div class="k" data-recolor="kpi-${i}"><div class="l">${l}</div><div class="v n">—</div></div>`).join('');
    $('spot').textContent='—'; $('chg').textContent='—'; $('chg').className='hero-chg';
    if($('heroFut')) $('heroFut').textContent='—';
  if($('futChg')){ $('futChg').textContent='—'; $('futChg').className='hero-fut-chg n'; }
    if($('pivotNote')) $('pivotNote').innerHTML='Awaiting today\'s first real tick';
    return;
  }
  const cells=[
    ['VWAP',f0(r.VWAP)],['DIFF-VWAP',num(r.close-r.VWAP)],
    ['CALL OI',(r.CALL/1e6).toFixed(2)+'M'],['PUT OI',(r.PUT/1e6).toFixed(2)+'M'],
    ['FUT-VWAP',r.FUTVWAP?num(r.FUTVWAP):'<span class="n">—</span>']
  ];
  $('kpi').innerHTML=cells.map(([l,v,c],i)=>`<div class="k" data-recolor="kpi-${i}"><div class="l">${l}</div><div class="v ${c||''}">${v}</div></div>`).join('');
  $('spot').textContent=f0(idx.spot!=null?idx.spot:r.close);
  if($('heroFut')) $('heroFut').textContent=r.FUTURE?f0(r.FUTURE):'—';
  /* Futures change since the first REAL futures price recorded today. */
  const fut=(snap.rows||[]).map(x=>+x.FUTURE||0).filter(v=>v>0);
  if($('futChg')){
    if(fut.length>=2 && fut[0]>0){
      const pct=(fut[fut.length-1]/fut[0]-1)*100;
      $('futChg').textContent=`${pct>=0?'+':''}${f2(pct)}%`;
      $('futChg').className='hero-fut-chg '+(pct>=0?'':'r');
    }else{
      $('futChg').textContent='—'; $('futChg').className='hero-fut-chg n';
    }
  }
  $('chg').textContent=idx.chg!=null?`${idx.chg>=0?'+':''}${f2(idx.chg)}%`:'—';
  $('chg').className='hero-chg '+(idx.chg>=0?'':'r');
  const spot=idx.spot!=null?idx.spot:r.close;
  if($('pivotNote')) $('pivotNote').innerHTML=`R1 <span class="r">${f0(spot*1.008)}</span> &nbsp; P <span class="n">${f0(spot)}</span> &nbsp; S1 <span class="g">${f0(spot*0.992)}</span>`;
}

function renderSignals(){
  const r=snap.rows[snap.rows.length-1], m=snap.most_active||{}, b=snap.breadth||[];
  if(!r){
    const cards=[['s1','↕','MOST ACTIVE OI'],
                 ['s3','↗','MARKET STRUCTURE']];
    $('signalCards').innerHTML=cards.map(([cls,ic,label],i)=>
      `<div class="sig ${cls}" data-recolor="sig-${i}"><div class="sig-top"><span class="sig-label">${label}</span>
       <span class="sig-icon">${ic}</span></div><div class="sig-value n">—</div><div class="sig-sub">Awaiting data</div></div>`).join('');
    return; }
  const st=snap.structure&&snap.structure.single&&snap.structure.single.current;
  const strength=snap.structure&&snap.structure.single&&snap.structure.single.behaviour&&snap.structure.single.behaviour.strength_score||0;
  const state=st&&st.state?st.state:(r.PCR>1?'LONG BUILD-UP':'LONG UNWINDING');
  const cards=[
    ['s1','↕','MOST ACTIVE OI',esc(m.result||'—'),`CE ${(m.ce||[]).length} · PE ${(m.pe||[]).length}`,'A'],
    ['s3','↗','MARKET STRUCTURE',state,`strength ${strength||'—'}${st?' · '+st.price_change_pct.toFixed(3)+'%':''}`,'B']
  ];
  $('signalCards').innerHTML=cards.map(([cls,ic,label,value,sub,mark],i)=>
    `<div class="sig ${cls}" data-mark="${mark}" data-recolor="sig-${i}"><div class="sig-top"><span class="sig-label">${label}</span>
     <span class="sig-icon">${ic}</span></div><div class="sig-value">${value}</div><div class="sig-sub">${sub}</div></div>`).join('');
}

function renderCharts(){
  const rr=snap.rows;
  if(!rr || !rr.length) return;
  seriesChart('chartPCR',[{values:rr.map(r=>r.PCR),color:cssv('--pos')||'#12875E'}],{ref:1,yLabels:true,height:96});
  seriesChart('chartVWAP',[{values:rr.map(r=>r.VWAP),color:'#9B5BFF'}],{yLabels:true,height:96});
  seriesChart('chartPIVOT',[{values:rr.map(r=>r.close),color:'#16C2D4'}],{ref:rr[rr.length-1].close,yLabels:true,height:96});
}

function renderFlow(){
  const data=(snap.rows||[]).slice().reverse();
  if(!data.length){ $('flowLog').innerHTML='<div class="empty">No data yet</div>'; return; }
  const view=data;
  const hs=(snap.hero||[]).map(k=>Number(k.h)).filter(Number.isFinite);
  const ls=(snap.hero||[]).map(k=>Number(k.l)).filter(Number.isFinite);
  const mid=(hs.length&&ls.length)?(Math.max(...hs)+Math.min(...ls))/2:null;
  const vsig=r=>{
    if(mid==null||!Number.isFinite(r.VWAP))return '<span class="n">NO DATA</span>';
    if(r.VWAP>mid)return '<span class="g">BUY</span>';
    if(r.VWAP<mid)return '<span class="r">SELL</span>';
    return '<span class="n">NEUTRAL</span>';
  };
  $('flowLog').innerHTML=`<table><thead><tr><th>TIME</th><th>SPOT</th><th>FUT</th><th>VWAP</th><th>DIFF</th>
    <th>V-SIG</th><th>CALL</th><th>PUT</th><th>P-C</th><th>PCR</th><th>OI</th><th>SIG</th></tr></thead><tbody>`+
    view.map(r=>`<tr><td>${esc(r.ts)}</td><td>${f0(r.close)}</td><td>${r.FUTURE?f0(r.FUTURE):'<span class="n">—</span>'}</td><td>${f0(r.VWAP)}</td>
      <td>${r.FUTVWAP?num(r.FUTVWAP):'<span class="n">—</span>'}</td><td>${vsig(r)}</td><td>${(r.CALL/1e6).toFixed(2)}M</td><td>${(r.PUT/1e6).toFixed(2)}M</td>
      <td class="${r.DIFF>0?'r':'g'}">${r.DIFF>0?'+':''}${(r.DIFF/1e6).toFixed(2)}M</td><td>${r.PCR.toFixed(2)}</td>
      <td><span class="${r.STATE_C}">${esc(r.STATE)}</span></td>
      <td class="${r.SIG==='BUY'?'g':'r'}"><b>${r.SIG}</b></td></tr>`).join('')+`</tbody></table>`;
}
function renderBreadth(){
  const b=snap.breadth||[];
  $('breadth').innerHTML=`<table><thead><tr><th>MARKET</th><th>ADVANCE</th><th>DECLINE</th><th>A/D RATIO</th><th>UNCHANGED</th></tr></thead><tbody>`+
    b.map(x=>`<tr><td>${esc(x[0])}</td><td class="g">${x[1]!=null?f0(x[1]):'—'}</td><td class="r">${x[2]!=null?f0(x[2]):'—'}</td>
      <td>${adr(x[1],x[2])}</td><td class="y">${x[3]!=null?f0(x[3]):'—'}</td></tr>`).join('')+`</tbody></table>`;
}
function renderNames(id,data,head){
  const rows=(data||[]).map(([n,l,c])=>`<tr><td>${esc(n)}</td><td>${l!=null?f2(l):'—'}</td><td>${c!=null?sg(c):'—'}</td></tr>`).join('');
  $(id).innerHTML=rows?`<table><thead><tr><th>${head}</th><th>LAST</th><th>CHG%</th></tr></thead><tbody>${rows}</tbody></table>`
    :`<div class="empty">No data returned by source</div>`;
}
/* Rule-based decision summary from the product's fixed SL/target convention */
function renderDecision(){
  const r=snap&&snap.rows&&snap.rows[snap.rows.length-1];
  const main=$('decisionMain'), detail=$('decisionDetail'), caveat=$('decisionCaveat');
  if(!main||!detail||!caveat) return;
  if(!r){
    main.textContent='—'; main.className='decision-main';
    detail.textContent="Awaiting today's first real tick"; caveat.textContent=''; return;
  }
  const buy=String(r.SIG||'').toUpperCase()==='BUY';
  const entry=+r.close||0, sl=buy?entry-20:entry+20, target=buy?entry+40:entry-40;
  main.textContent=buy?'BUY':'SELL';
  main.className='decision-main '+(buy?'buy':'sell');
  detail.textContent=`PCR ${(+r.PCR||0).toFixed(2)} ${buy?'>':'<'} 1 · ENTRY ${f0(entry)} · SL ₹${f0(sl)} · TARGET ₹${f0(target)} · R:R 2:1`;
  const src=String(snap.source||'');
  caveat.textContent=src.startsWith('PREVIEW')?'PREVIEW · not for live orders':'';
}
/* Timeframe-driven panels: KPI, hero candles, signal cards, minigraphs, flow log */
function renderDynamic(){
  if(!snap) return;
  renderKPI(); renderHero(); renderDecision(); renderSignals(); renderCharts(); renderFlow();
  applyElementColors();
}
/* Independent panels: these never follow the timeframe picker */
function renderStatic(){
  if(!snap) return;
  renderBreadth();
  renderNames('stocks',snap.stocks,'STOCK');
  renderNames('sectors',snap.sectors,'INDEX');
  renderNames('global',snap.global,'INDEX');
  applyElementColors();
}
function renderAll(){ renderDynamic(); renderStatic(); }
let staticTimer=null;
async function loadStatic(){
  try{
    const d=await fetch('/api/static',{cache:'no-store'}).then(r=>r.json());
    if(!snap) snap={};
    Object.assign(snap,d);
    renderStatic();
  }catch(_){}
}

/* ---------- controls ---------- */
function setTimeframe(key){
  const k=String(key);
  currentTf=k;
  currentMin=(k==='1s'||k==='1m')?1:Number(k);
  document.querySelectorAll('.dock-btn[data-min]').forEach(b=>b.classList.toggle('active',b.dataset.min===k));
  load(chartTf());
  if(pollTimer) clearInterval(pollTimer);
  pollTimer=setInterval(()=>loadBootstrap(true),60000);
  openTickFeed();
}
document.querySelector('.dock').addEventListener('click',e=>{
  const b=e.target.closest('.dock-btn[data-min]'); if(b) setTimeframe(b.dataset.min);
});
document.querySelector('.tabs-mini').addEventListener('click',e=>{
  const b=e.target.closest('.tab[data-tab]'); if(!b) return;
  document.querySelectorAll('.tabs-mini .tab').forEach(x=>x.classList.toggle('active',x===b));
  ['stocks','sectors','global'].forEach(id=>{ const el=$(id); if(el) el.hidden=(id!==b.dataset.tab); });
});
/* ---------- chart indicator dropdown ---------- */
function saveIndState(){
  try{localStorage.setItem('axiom-indicators',JSON.stringify(indState));}catch(e){}
}
function initIndicatorsUI(){
  PIVOT_KEYS.forEach(k=>{
    const el=document.querySelector(`[data-pivot="${k}"]`);
    if(el) el.checked=!!indState.pivot[k];
  });
  const v=document.querySelector('[data-ind="vwap"]');
  if(v) v.checked=!!indState.vwap;
}
if($('indBtn')) $('indBtn').addEventListener('click',()=>{
  const p=$('indPanel'); if(!p) return;
  p.hidden=!p.hidden;
  $('indBtn').setAttribute('aria-expanded',String(!p.hidden));
});
if($('pivotExpander')) $('pivotExpander').addEventListener('click',()=>{
  const s=$('pivotSub'); if(!s) return;
  s.hidden=!s.hidden;
  $('pivotExpander').setAttribute('aria-expanded',String(!s.hidden));
  $('pivotExpander').lastElementChild.textContent=s.hidden?'▸':'▾';
});
document.querySelectorAll('[data-ind]').forEach(el=>el.addEventListener('change',()=>{
  indState.vwap=el.checked; saveIndState(); applyIndicators();
}));
document.querySelectorAll('[data-pivot]').forEach(el=>el.addEventListener('change',()=>{
  indState.pivot[el.dataset.pivot]=el.checked; saveIndState(); applyIndicators();
}));
document.addEventListener('click',e=>{
  if($('indPanel') && $('indMenu') && !$('indMenu').contains(e.target)){
    $('indPanel').hidden=true;
    if($('indBtn')) $('indBtn').setAttribute('aria-expanded','false');
  }
  if($('settingsPanel') && !$('settingsPanel').hidden &&
     !e.target.closest('#settingsPanel') && !e.target.closest('#settingsBtn') && !e.target.closest('#colorPicker')){
    $('settingsPanel').hidden=true;
  }
});
initIndicatorsUI();

/* ---------- settings, colour engine and HSV picker ---------- */
function hsvToRgb(h,s,v){
  h=((h%360)+360)%360; s=Math.max(0,Math.min(1,s)); v=Math.max(0,Math.min(1,v));
  const c=v*s, x=c*(1-Math.abs((h/60)%2-1)), m=v-c;
  let r=0,g=0,b=0;
  if(h<60){r=c;g=x;} else if(h<120){r=x;g=c;} else if(h<180){g=c;b=x;}
  else if(h<240){g=x;b=c;} else if(h<300){r=x;b=c;} else {r=c;b=x;}
  return [Math.round((r+m)*255),Math.round((g+m)*255),Math.round((b+m)*255)];
}
function rgbToHsv(r,g,b){
  r/=255;g/=255;b/=255;
  const mx=Math.max(r,g,b),mn=Math.min(r,g,b),d=mx-mn;
  let h=0;
  if(d){ if(mx===r)h=60*(((g-b)/d)%6); else if(mx===g)h=60*((b-r)/d+2); else h=60*((r-g)/d+4); }
  return [((h%360)+360)%360, mx?d/mx:0, mx];
}
function hexOf(r,g,b,a){
  const h=n=>Math.round(n).toString(16).padStart(2,'0');
  return '#'+h(r)+h(g)+h(b)+(a<1?h(a*255):'');
}
function colorToHsv(str){
  const d=document.createElement('div'); d.style.color=str||'#000';
  document.body.appendChild(d);
  const c=getComputedStyle(d).color; d.remove();
  const m=c.match(/rgba?\(([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:[,\s/]+([\d.]+))?\)/);
  if(!m) return [0,1,1,1];
  const [h,s,v]=rgbToHsv(+m[1],+m[2],+m[3]);
  return [h,s,v,m[4]!=null?+m[4]:1];
}
function defaultColor(key){
  const v=getComputedStyle(document.documentElement).getPropertyValue(COLOR_VARS[key]||'').trim();
  return v||'#888888';
}
let pickerState={h:0,s:1,v:1,a:1}, pickerMode=null, pickerKey=null;
function updatePickerUI(){
  const {h,s,v,a}=pickerState, pure=hsvToRgb(h,1,1), rgb=hsvToRgb(h,s,v);
  const sq=$('cpSquare');
  if(sq) sq.style.background=`linear-gradient(to top,#000,transparent),linear-gradient(to right,#fff,rgb(${pure[0]},${pure[1]},${pure[2]}))`;
  const hd=$('cpSquareHandle');
  if(hd){hd.style.left=(s*100)+'%';hd.style.top=((1-v)*100)+'%';}
  if($('cpHue')) $('cpHue').value=Math.round(h);
  if($('cpAlpha')) $('cpAlpha').value=Math.round(a*100);
  if($('cpHex')) $('cpHex').value=hexOf(rgb[0],rgb[1],rgb[2],a);
}
function openPicker(mode,key,anchor,title){
  pickerMode=mode; pickerKey=key;
  const stored=(mode==='color')?(COLOR[key]||defaultColor(key)):(ELEM_COLORS[key]||getComputedStyle(anchor).backgroundColor);
  const [h,s,v,a]=colorToHsv(stored);
  pickerState={h,s,v,a};
  if($('cpTitle')) $('cpTitle').textContent=title||'COLOUR';
  updatePickerUI();
  const p=$('colorPicker'); if(!p) return;
  p.hidden=false;
  const r=anchor.getBoundingClientRect();
  p.style.left=Math.max(6,Math.min(window.innerWidth-232,r.right+8))+'px';
  p.style.top=Math.max(6,Math.min(window.innerHeight-250,r.top-10))+'px';
}
function closePicker(){ if($('colorPicker')) $('colorPicker').hidden=true; }
function applyPicked(){
  const {h,s,v,a}=pickerState, rgb=hsvToRgb(h,s,v), hex=hexOf(rgb[0],rgb[1],rgb[2],a);
  if(pickerMode==='color'){COLOR[pickerKey]=hex;saveColors();applyColors();}
  else if(pickerMode==='element'){ELEM_COLORS[pickerKey]=hex;saveElemColors();applyElementColors();}
  closePicker();
}
function updateSettingSwatches(){
  document.querySelectorAll('[data-color-key]').forEach(row=>{
    const sw=row.querySelector('.set-swatch');
    if(sw) sw.style.background=COLOR[row.dataset.colorKey]||defaultColor(row.dataset.colorKey);
  });
}
function updateRecolorMode(){
  document.documentElement.classList.toggle('recolor-mode',recolorEnabled);
  try{localStorage.setItem('axiom-recolor',JSON.stringify(recolorEnabled));}catch(e){}
  if($('recolorToggle')) $('recolorToggle').checked=recolorEnabled;
}
function initSettings(){
  const rows=$('colorRows');
  if(rows){
    rows.innerHTML=COLOR_LABELS.map(([k,l])=>
      `<div class="set-color" data-color-key="${k}"><span>${l}</span><i class="set-swatch"></i></div>`).join('');
    rows.addEventListener('click',e=>{
      const row=e.target.closest('[data-color-key]');
      if(row) openPicker('color',row.dataset.colorKey,row,row.textContent.trim());
    });
  }
  if($('settingsBtn')) $('settingsBtn').addEventListener('click',()=>{
    const p=$('settingsPanel'); p.hidden=!p.hidden;
  });
  if($('settingsClose')) $('settingsClose').addEventListener('click',()=>{ $('settingsPanel').hidden=true; });
  if($('recolorToggle')) $('recolorToggle').addEventListener('change',e=>{
    recolorEnabled=e.target.checked; updateRecolorMode();
  });
  if($('resetColors')) $('resetColors').addEventListener('click',()=>{
    COLOR={};ELEM_COLORS={};saveColors();saveElemColors();applyColors();updateSettingSwatches();
  });
  if($('cpDone')) $('cpDone').addEventListener('click',applyPicked);
  if($('cpCancel')) $('cpCancel').addEventListener('click',closePicker);
  const sq=$('cpSquare');
  if(sq){
    const move=e=>{
      const r=sq.getBoundingClientRect();
      pickerState.s=Math.max(0,Math.min(1,(e.clientX-r.left)/r.width));
      pickerState.v=1-Math.max(0,Math.min(1,(e.clientY-r.top)/r.height));
      updatePickerUI();
    };
    sq.addEventListener('pointerdown',e=>{sq.setPointerCapture(e.pointerId);move(e);});
    sq.addEventListener('pointermove',e=>{if(e.buttons)move(e);});
  }
  if($('cpHue')) $('cpHue').addEventListener('input',e=>{pickerState.h=+e.target.value;updatePickerUI();});
  if($('cpAlpha')) $('cpAlpha').addEventListener('input',e=>{pickerState.a=+e.target.value/100;updatePickerUI();});
  if($('cpHex')) $('cpHex').addEventListener('change',e=>{
    const [h,s,v,a]=colorToHsv(e.target.value.trim());
    pickerState={h,s,v,a};updatePickerUI();
  });
  updateRecolorMode();
  updateSettingSwatches();
}
document.addEventListener('click',e=>{
  if(!recolorEnabled) return;
  if(e.target.closest('#settingsPanel,#colorPicker,#indMenu')) return;
  const el=e.target.closest('[data-recolor]');
  if(!el) return;
  e.preventDefault(); e.stopPropagation();
  openPicker('element',el.dataset.recolor,el,'CARD COLOUR');
},true);
document.addEventListener('keydown',e=>{ if(e.key==='Escape'){closePicker();$('settingsPanel').hidden=true;} });
initSettings();
applyColors();

/* UI text scale — chart canvas and the AXIOM BLACKMERE wordmark stay fixed */
const FONT_STEPS=[0.9,1,1.1,1.2,1.4,1.6,1.8,2];
let fontIdx=1;
function applyFontScale(){
  const fs=FONT_STEPS[fontIdx];
  currentFs=fs;
  document.documentElement.style.setProperty('--fs',fs);
  document.documentElement.classList.toggle('fs-large',fs>1.4);
  if($('fontLabel')) $('fontLabel').textContent=Math.round(fs*100)+'%';
  if($('mFontLabel')) $('mFontLabel').textContent=Math.round(fs*100)+'%';
  try{localStorage.setItem('nifty-font-idx',fontIdx);}catch(e){}
  syncChartFont();
}
if($('fontDown')) $('fontDown').addEventListener('click',()=>{
  fontIdx=Math.max(0,fontIdx-1); applyFontScale();
});
if($('fontUp')) $('fontUp').addEventListener('click',()=>{
  fontIdx=Math.min(FONT_STEPS.length-1,fontIdx+1); applyFontScale();
});
if($('mFontDown')) $('mFontDown').addEventListener('click',()=>{
  fontIdx=Math.max(0,fontIdx-1); applyFontScale();
});
if($('mFontUp')) $('mFontUp').addEventListener('click',()=>{
  fontIdx=Math.min(FONT_STEPS.length-1,fontIdx+1); applyFontScale();
});
if($('sheetHandle')) $('sheetHandle').addEventListener('click',()=>{
  const s=$('rightSheet'); if(!s) return;
  s.classList.toggle('open');
  document.body.classList.toggle('sheet-open',s.classList.contains('open'));
  $('sheetHandle').setAttribute('aria-expanded',String(s.classList.contains('open')));
});
fontIdx=(()=>{try{const s=localStorage.getItem('nifty-font-idx');if(s===null)return 1;const v=+s;return (v>=0&&v<FONT_STEPS.length)?v:1;}catch(e){return 1;}})();
applyFontScale();

function applyTheme(t){
  document.documentElement.setAttribute('data-theme',t);
  if($('themeBtnTop')) $('themeBtnTop').textContent=t==='light'?'☀':'☾';
  const mt=document.querySelector('meta[name="theme-color"]');
  if(mt) mt.setAttribute('content',t==='light'?'#F2F2F7':'#0A0B0E');
  try{localStorage.setItem('nifty-theme',t);}catch(e){}
  applyChartColors();                       // repaint chart in place, viewport preserved
  if(snap) renderAll();                     // SVG minis + tables re-render with new tokens
}
if($('themeBtnTop')) $('themeBtnTop').addEventListener('click',()=>{
  const cur=document.documentElement.getAttribute('data-theme')||'light';
  applyTheme(cur==='light'?'dark':'light');
});
applyTheme((()=>{try{return localStorage.getItem('nifty-theme')||'light';}catch(e){return 'light';}})());
setTimeframe(3);
loadBootstrap(false);
